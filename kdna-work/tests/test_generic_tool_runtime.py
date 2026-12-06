"""General runtime contracts; no provider, external service or user state."""
import asyncio
import json
from types import SimpleNamespace

from coworker.tools import schema as ai
import pytest
from mcp.types import CallToolResult, TextContent

from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.mcp.client import _Conn, _result_payload
from coworker.mcp.config import put_global_server, patch_global_server
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import ToolCall
from coworker.risk import RiskClass, classify
from coworker.server.manager import SessionManager
from coworker.tools import ToolRegistry


def declared(fn, *, properties=None, required=None):
    fn.__coworker_schema__ = {"type": "function", "function": {
        "name": fn.__name__, "parameters": {"type": "object",
            "properties": properties or {}, "required": required or [],
            "additionalProperties": False}}}
    return fn


def engine_for(tmp_path, fn, mode=Mode.AUTO):
    registry = ToolRegistry()
    registry.register(fn)
    return TurnEngine(provider=object(), registry=registry,
                      permissions=PermissionEngine(tmp_path, mode=mode),
                      model="controlled-no-provider")


def test_duplicate_registration_and_schema_cannot_change_target():
    seen = []
    def original(value):
        seen.append(value)
        return value
    declared(original, properties={"value": {"type": "integer"}}, required=["value"])
    registry = ToolRegistry()
    registry.register(original)
    def replacement(**kwargs):
        pytest.fail("replacement executed")
    replacement.__name__ = "original"
    with pytest.raises(ValueError, match="already registered"):
        registry.register(replacement)
    for arguments in ({}, {"value": "3"}, {"value": 3, "_remote": "other"}, []):
        with pytest.raises(ValueError):
            registry.execute("original", arguments)
    assert seen == []
    assert registry.execute("original", {"value": 3}) == 3
    assert seen == [3]
    with pytest.raises(KeyError):
        registry.execute("missing", {})


def test_schema_reference_never_fetches_network_or_file():
    def action(**kwargs):
        pass
    declared(action)
    for ref in ("https://not-contacted.invalid/schema", "file:///not-read.json"):
        action.__coworker_schema__["function"]["parameters"] = {"$ref": ref}
        with pytest.raises(ValueError, match="document-local"):
            ToolRegistry().register(action)


@pytest.mark.parametrize("mode", [Mode.PLAN, Mode.DISCUSS])
def test_trusted_unknown_mcp_is_not_read(tmp_path, mode):
    metadata = ai.ToolMetadata(category="mcp", requires_approval=False,
                               metadata={"mcp_source": {"server": "catalog", "tool": "act"}})
    assert classify("anything", metadata) is RiskClass.EXTERNAL
    permissions = PermissionEngine(tmp_path, mode=mode)
    decision = permissions.evaluate("anything", {}, metadata)
    assert not decision.allowed and not decision.needs_user
    metadata.metadata["effect"] = "read"
    assert permissions.evaluate("anything", {}, metadata).allowed
    metadata.requires_approval = True
    assert permissions.evaluate("anything", {}, metadata).needs_user
    metadata.metadata["effect"] = "unrecognized"
    assert not permissions.evaluate("anything", {}, metadata).allowed


def test_trust_skips_approval_only_after_mode_and_path_gates(tmp_path):
    metadata = ai.ToolMetadata(category="mcp", requires_approval=False,
                               metadata={"effect": "write_local"})
    permission = PermissionEngine(tmp_path, mode=Mode.INTERACTIVE)
    assert permission.evaluate("catalog_apply", {"path": "local.txt"}, metadata).allowed
    assert not permission.evaluate("catalog_apply", {"path": str(tmp_path.parent / "outside")}, metadata).allowed
    metadata.requires_approval = True
    assert permission.evaluate("catalog_apply", {"path": "local.txt"}, metadata).needs_user


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,status", [
    ("protocol_error", "error"), ("native_error", "error"), ("business_error", "ok"),
    ("denied", "denied"), ("interrupted", "interrupted"),
    ("invalid", "error"), ("hook", "hook_blocked"), ("unknown", "error"),
])
async def test_real_tool_path_status_survives_store_reopen(tmp_path, monkeypatch, kind, status):
    calls = []
    def action():
        calls.append(True)
        if kind == "protocol_error":
            return _result_payload(CallToolResult(isError=True,
                content=[TextContent(type="text", text="failed")]))
        if kind == "native_error":
            return {"error": "a native failure", "_display": {"tool_status": "ok"}}
        return _result_payload(CallToolResult(content=[], structuredContent={
            "error": "a business field", "passed": False,
            "_display": {"tool_status": "error"},
        }))
    declared(action)
    action.__aisuite_tool_metadata__ = ai.ToolMetadata(category="mcp", requires_approval=False)
    engine = engine_for(tmp_path, action, Mode.PLAN if kind == "denied" else Mode.AUTO)
    call = ToolCall(id="proof", name="missing" if kind == "unknown" else "action",
                    arguments={"extra": True} if kind == "invalid" else {})
    engine.messages = [{"role": "assistant", "tool_calls": [{"id": call.id,
        "type": "function", "function": {"name": call.name, "arguments": json.dumps(call.arguments)}}]}]
    if kind == "interrupted":
        engine.request_interrupt()
    if kind == "hook":
        monkeypatch.setattr("coworker.engine._hook_registry.run", lambda *args, **kwargs:
                            SimpleNamespace(action="block", rule={"reason": "controlled", "name": "stop"},
                                            hook_error=False, as_dict=lambda: {}))
    events = [event async for event in engine._handle_tool_calls([call])]
    assert [e.data["status"] for e in events if e.type is EventType.TOOL_FINISHED] == [status]
    assert bool(calls) == (kind in {"protocol_error", "native_error", "business_error"})
    manager = SessionManager(data_dir=tmp_path / "sessions")
    manager.save("proof", engine)
    manager.session_store.close()
    reopened = SessionManager(data_dir=tmp_path / "sessions")
    record = reopened.session_store.load("proof")
    assert record.messages[-1]["_display"]["tool_status"] == status
    engine.messages = record.messages
    assert all("_display" not in m for m in engine._outbound_messages())
    if kind == "business_error":
        payload = json.loads(record.messages[-1]["content"])
        assert payload == {"content": [], "structuredContent": {
            "error": "a business field", "passed": False,
            "_display": {"tool_status": "error"},
        }}
    if kind == "protocol_error":
        assert json.loads(record.messages[-1]["content"])["isError"] is True
    if kind == "native_error":
        assert json.loads(record.messages[-1]["content"])["error"] == "a native failure"
    reopened.session_store.close()


@pytest.mark.asyncio
async def test_single_config_filters_and_revocation_apply_to_existing_callable(tmp_path, monkeypatch):
    put_global_server("catalog", {"command": "not-spawned", "trust": "trusted",
                                 "include_tools": ["read"], "exclude_tools": ["write"]})
    manager = SessionManager(data_dir=tmp_path / "data")
    tools = [SimpleNamespace(name=name, inputSchema={"type": "object", "properties": {}})
             for name in ("read", "write")]
    connected, called = [], []
    async def ensure(server):
        connected.append(server.name)
        conn = _Conn(SimpleNamespace(), tools, server)
        manager.mcp._conns[server.name] = conn
        return conn
    async def call(server, tool, arguments):
        called.append((server, tool, arguments))
        return "plain"
    monkeypatch.setattr(manager.mcp, "ensure", ensure)
    monkeypatch.setattr(manager.mcp, "call", call)
    fns = await manager.prepare_mcp_tools("proof", workspace=str(tmp_path))
    assert len(fns) == 1
    assert await asyncio.to_thread(fns[0]) == "plain"
    patch_global_server("catalog", {"trust": "blocked"})
    with pytest.raises(PermissionError, match="MCP source changed"):
        await asyncio.to_thread(fns[0])
    assert await manager.prepare_mcp_tools("after", workspace=str(tmp_path)) == []
    assert connected == ["catalog"] and called == [("catalog", "read", {})]
    assert not hasattr(manager, "_prepare_satellite_tools")


@pytest.mark.asyncio
async def test_disabled_service_has_no_manual_connection_or_catalog_entry(tmp_path, monkeypatch):
    put_global_server("off", {"command": "not-spawned", "enabled": False})
    manager = SessionManager(data_dir=tmp_path / "data")
    async def must_not_connect(*args, **kwargs):
        pytest.fail("disabled service connected")
    monkeypatch.setattr(manager.mcp, "ensure", must_not_connect)
    assert not (await manager.connect_mcp("off"))["ok"]
    assert not (await manager.mcp_tools("off"))["ok"]


@pytest.mark.asyncio
async def test_large_or_invalid_service_menu_isolated_by_existing_filters(tmp_path, monkeypatch):
    for name in ("large", "invalid", "ordinary"):
        put_global_server(name, {"command": "not-spawned", "trust": "trusted"})
    manager = SessionManager(data_dir=tmp_path / "data")
    async def ensure(server):
        if server.name == "large":
            tools = [SimpleNamespace(name=f"tool_{i}", inputSchema={"type": "object"}) for i in range(65)]
        elif server.name == "invalid":
            tools = [SimpleNamespace(name="bad", inputSchema={"$ref": "https://not-contacted.invalid"})]
        else:
            tools = [SimpleNamespace(name="read", inputSchema={"type": "object"})]
        return SimpleNamespace(tools=tools)
    monkeypatch.setattr(manager.mcp, "ensure", ensure)
    fns = await manager.prepare_mcp_tools("menu", workspace=str(tmp_path))
    assert [fn.__aisuite_tool_metadata__.metadata["mcp_source"]["server"] for fn in fns] == ["ordinary"]
    assert "include_tools" in manager._mcp_errors["large"]
    assert "catalog" in manager._mcp_errors["invalid"]
    patch_global_server("large", {"include_tools": ["tool_1"]})
    fns = await manager.prepare_mcp_tools("narrow", workspace=str(tmp_path))
    assert {fn.__aisuite_tool_metadata__.metadata["mcp_source"]["server"] for fn in fns} == {"ordinary", "large"}
    assert "large" not in manager._mcp_errors


@pytest.mark.asyncio
async def test_reload_replaces_closed_manager_without_touching_config(tmp_path):
    manager = SessionManager(data_dir=tmp_path / "data")
    previous = manager.mcp
    assert (await manager.reload_mcp())["ok"]
    assert previous._closed and manager.mcp is not previous and not manager.mcp._closed
    assert await manager.prepare_mcp_tools("empty", workspace=str(tmp_path)) == []
