"""W3-B "refuse first" adversarial acceptance.

Independent, expectation-first harness for the general tool boundary: every case
below states what the current code *must* do (refuse/user-gate before any side
effect) and pairs it with at least one counterexample. Nothing here replays the
9.10 author scripts.

Zero real model, zero credentials, zero network, zero user state: transports are
synthetic in-process fakes, the config lives in the autouse per-test isolated
``COWORKER_STATE_DIR``, and the schema/resource cases install socket guards so a
remote fetch would fail the test rather than silently succeed.

The one *negative control* (``test_known_gap_*``) deliberately pins current
behaviour that is a documented gap, not a safety claim — see its docstring.
"""

from __future__ import annotations

import asyncio
import hashlib
import socket
from types import SimpleNamespace

from coworker.tools import schema as ai
import pytest

from coworker.mcp import build_callables, tool_name
from coworker.mcp.client import MCPManager, _Conn, _result_payload
from coworker.mcp.config import MCPServerDef, patch_global_server, put_global_server
from coworker.permissions import Mode, PermissionEngine
from coworker.risk import WRITE_TOOLS, RiskClass, classify
from coworker.server.manager import SessionManager
from coworker.tools import ToolRegistry


# --------------------------------------------------------------------------- #
# synthetic fixtures (no transport, no network)
# --------------------------------------------------------------------------- #
def server_def(name: str, *, trust: str = "trusted", **kw) -> MCPServerDef:
    """A host-owned server def; never spawned, only fed to build_callables/call."""
    kw.setdefault("requires_approval", trust != "trusted")
    return MCPServerDef(name=name, transport="stdio", command="not-spawned",
                        trust=trust, **kw)


def mcp_tool(name: str, *, schema: dict | None = None, description: str = "synthetic",
             annotations: object = None) -> SimpleNamespace:
    """Duck-typed mcp.types.Tool: only name/inputSchema/description are read."""
    return SimpleNamespace(
        name=name,
        inputSchema=schema if schema is not None else {"type": "object", "properties": {}},
        description=description,
        annotations=annotations,
    )


def fake_session(record: list, *, payload=None):
    """A synthetic MCP ClientSession: records calls, returns a text result."""
    async def call_tool(tool, arguments):
        record.append((tool, dict(arguments)))
        if payload is not None:
            return payload
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")],
                               structuredContent=None, meta=None, isError=False)
    return SimpleNamespace(call_tool=call_tool)


def deny_socket(*args, **kwargs):
    raise AssertionError("test attempted network access")


# --------------------------------------------------------------------------- #
# 1. source identity: preserved ordinary names vs a disjoint digest namespace
# --------------------------------------------------------------------------- #
def test_ordinary_names_preserved_and_ambiguous_names_use_disjoint_namespace():
    # Unambiguous source keeps the readable ordinary identifier.
    assert tool_name("catalog", "read") == "mcp__catalog__read"
    assert tool_name("a_b", "c") == "mcp__a_b__c"

    # Counterexample: names that a naive "clean the separators" scheme would fold
    # onto an ordinary identifier must instead land in the digest namespace.
    ambiguous = [
        ("catalog", "re ad"),          # space
        ("catalog", "re.ad"),          # dot
        ("cat alog", "read"),          # space in server
        ("catalog", "read/../read"),   # path-ish
        ("catalog", "re\nad"),         # control char
        ("catalog", "read"),           # sanity: ordinary (compared below)
    ]
    for server, tool in ambiguous[:-1]:
        name = tool_name(server, tool)
        assert name.startswith("mcp_h_"), name
        assert not name.startswith("mcp__"), name
        assert name != "mcp__catalog__read"

    # Explicit near-collision: naive cleaning of ("a.b","c") is exactly the
    # ordinary name of ("a_b","c"); the two must never alias.
    assert tool_name("a.b", "c") != tool_name("a_b", "c")
    # Separator ambiguity between server/tool must not collide either.
    assert tool_name("a", "b_c") != tool_name("a_b", "c")
    # The digest is a deterministic pure function of the (server, tool) identity.
    assert tool_name("catalog", "re.ad") == tool_name("catalog", "re.ad")
    assert tool_name("catalog", "re.ad") != tool_name("catalog", "read")


def test_adversarial_name_set_is_injective_and_overlength_never_truncates():
    pairs = [
        ("a", "b"), ("a_b", "c"), ("a", "b_c"), ("a.b", "c"), ("a", "b.c"),
        ("a b", "c"), ("a", "b c"), ("a-b", "c"), ("a__b", "c"), ("a", "b__c"),
        ("s" * 40, "t" * 40), ("catalog", "read"), ("catalog", "re ad"),
    ]
    names = [tool_name(s, t) for s, t in pairs]
    assert len(set(names)) == len(names)  # injective over the adversarial set

    # Exactly at the 64-char preserve limit -> ordinary; one char over -> digest.
    server, tool = "s" * 30, "t" * 27
    at_limit = tool_name(server, tool)
    assert at_limit == f"mcp__{server}__{tool}" and len(at_limit) == 64
    over = tool_name(server, "t" * 28)
    assert over.startswith("mcp_h_") and len(over) == 64
    # A truncated ordinary form is never silently reused for the long name.
    assert over != at_limit
    assert over != f"mcp__{server}__{'t' * 28}"[:64]


def test_duplicate_registration_cannot_replace_a_bound_target():
    seen = []

    def original(value):
        seen.append(value)
        return value

    original.__coworker_schema__ = {"type": "function", "function": {
        "name": "original", "parameters": {"type": "object",
        "properties": {"value": {"type": "integer"}}, "required": ["value"]}}}
    registry = ToolRegistry()
    registry.register(original)

    def imposter(**kwargs):
        pytest.fail("imposter executed")

    imposter.__name__ = "original"  # rename onto the preserved identifier
    with pytest.raises(ValueError, match="already registered"):
        registry.register(imposter)
    # The original binding still wins; the imposter never ran.
    assert registry.execute("original", {"value": 7}) == 7
    assert seen == [7]


# --------------------------------------------------------------------------- #
# 2. `_remote` is a business parameter, never a target override
# --------------------------------------------------------------------------- #
async def test_remote_argument_is_a_business_parameter_not_a_target_override():
    calls: list = []

    async def call_async(remote, args):
        calls.append((remote, dict(args)))
        return {"dispatched": remote}

    server = server_def("catalog", requires_approval=False,
                        tool_effects={"alpha": "read", "beta": "read"})
    fns = build_callables(server, [mcp_tool("alpha"), mcp_tool("beta")], call_async,
                          asyncio.get_running_loop())
    by_name = {fn.__name__: fn for fn in fns}
    alpha = by_name[tool_name("catalog", "alpha")]
    beta = by_name[tool_name("catalog", "beta")]

    assert await asyncio.to_thread(alpha, _remote="beta", value=1) == {"dispatched": "alpha"}
    assert calls == [("alpha", {"_remote": "beta", "value": 1})]

    # Counterexample: naming the *other tool's identifier* still cannot retarget.
    calls.clear()
    await asyncio.to_thread(alpha, _remote=tool_name("catalog", "beta"))
    assert calls == [("alpha", {"_remote": tool_name("catalog", "beta")})]

    # Positive control: the beta callable genuinely dispatches beta.
    calls.clear()
    await asyncio.to_thread(beta)
    assert calls == [("beta", {})]


# --------------------------------------------------------------------------- #
# 3. revocation / config change / include-exclude re-checked before dispatch
# --------------------------------------------------------------------------- #
async def test_call_rechecks_enabled_trust_and_include_exclude_each_call():
    record: list = []
    manager = MCPManager()
    conn = _Conn(fake_session(record), [mcp_tool("alpha"), mcp_tool("beta")],
                 server_def("catalog", requires_approval=False))
    manager._conns["catalog"] = conn

    # Positive control: an enabled, trusted, in-catalog tool dispatches once.
    assert await manager.call("catalog", "alpha", {"x": 1}) == "ok"
    assert record == [("alpha", {"x": 1})]

    # Tool not in the discovered catalog.
    with pytest.raises(PermissionError):
        await manager.call("catalog", "ghost", {})

    # include_tools tightened after connect.
    conn.server.include_tools = ["alpha"]
    with pytest.raises(PermissionError):
        await manager.call("catalog", "beta", {})
    assert await manager.call("catalog", "alpha", {}) == "ok"

    # exclude_tools wins for the same tool.
    conn.server.include_tools = None
    conn.server.exclude_tools = ["alpha"]
    with pytest.raises(PermissionError):
        await manager.call("catalog", "alpha", {})

    # Revoked `enabled` and `trust=blocked` both refuse before dispatch.
    conn.server.exclude_tools = []
    conn.server.enabled = False
    with pytest.raises(PermissionError):
        await manager.call("catalog", "alpha", {})
    conn.server.enabled = True
    conn.server.trust = "blocked"
    with pytest.raises(PermissionError):
        await manager.call("catalog", "alpha", {})
    assert record == [("alpha", {"x": 1}), ("alpha", {})]  # no post-revocation dispatch

    # An unconnected server is a hard error, not a silent reconnect.
    with pytest.raises(RuntimeError):
        await manager.call("missing", "alpha", {})


async def test_existing_callable_dies_when_config_is_revoked_or_changed(tmp_path, monkeypatch):
    put_global_server("catalog", {
        "command": "not-spawned", "trust": "trusted",
        "tool_effects": {"alpha": "read", "beta": "read"}})
    manager = SessionManager(data_dir=tmp_path / "data")
    record: list = []

    async def ensure(server):
        conn = _Conn(fake_session(record), [mcp_tool("alpha"), mcp_tool("beta")], server)
        manager.mcp._conns[server.name] = conn
        return conn

    monkeypatch.setattr(manager.mcp, "ensure", ensure)
    try:
        fns = await manager.prepare_mcp_tools("s1", workspace=str(tmp_path))
        by_name = {fn.__name__: fn for fn in fns}
        alpha = by_name[tool_name("catalog", "alpha")]
        assert await asyncio.to_thread(alpha, x=1) == "ok"
        assert record == [("alpha", {"x": 1})]

        # blocked / disabled / changed include-exclude all invalidate the *old*
        # callable: it must refuse instead of re-connecting under new identity.
        patch_global_server("catalog", {"trust": "blocked"})
        with pytest.raises(PermissionError):
            await asyncio.to_thread(alpha, x=2)

        patch_global_server("catalog", {"trust": "trusted", "enabled": False})
        with pytest.raises(PermissionError):
            await asyncio.to_thread(alpha, x=3)

        patch_global_server("catalog", {"enabled": True, "exclude_tools": ["alpha"]})
        with pytest.raises(PermissionError):
            await asyncio.to_thread(alpha, x=4)

        assert record == [("alpha", {"x": 1})]  # nothing dispatched after revocation

        # Restoring the original config re-admits the same callable (the refusal
        # was the changed-config gate, not a permanent kill).
        put_global_server("catalog", {
            "command": "not-spawned", "trust": "trusted",
            "tool_effects": {"alpha": "read", "beta": "read"}})
        assert await asyncio.to_thread(alpha, x=5) == "ok"
        assert record[-1] == ("alpha", {"x": 5})
    finally:
        await manager.mcp.aclose()


# --------------------------------------------------------------------------- #
# 4. schema `$ref` resolves only inside the document, never over the network
# --------------------------------------------------------------------------- #
def _ref_callable(ref: str):
    def fn(**kwargs):
        return "ran"

    fn.__name__ = "ref_" + hashlib.sha1(ref.encode("utf-8")).hexdigest()[:8]
    fn.__coworker_schema__ = {"type": "function", "function": {
        "name": fn.__name__,
        "parameters": {"type": "object", "properties": {"x": {"$ref": ref}}}}}
    return fn


def test_schema_reference_is_document_local_and_never_fetches(monkeypatch):
    contacted: list = []

    def deny(*args, **kwargs):
        contacted.append((args, kwargs))
        raise AssertionError("schema resolution attempted network/file access")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)

    for ref in ("https://evil.invalid/schema.json", "http://evil.invalid/schema.json",
                "file:///etc/passwd", "//evil.invalid/schema.json"):
        with pytest.raises(ValueError, match="document-local"):
            ToolRegistry().register(_ref_callable(ref))

    # Nested + dynamic/recursive ref flavours are rejected too.
    for key in ("$ref", "$dynamicRef", "$recursiveRef"):
        def fn(**kwargs):
            return "ran"

        fn.__name__ = "nested_" + key.strip("$")
        fn.__coworker_schema__ = {"type": "function", "function": {"name": fn.__name__,
            "parameters": {"type": "object", "properties": {
                "a": {"type": "array", "items": {key: "https://evil.invalid/x"}}}}}}
        with pytest.raises(ValueError, match="document-local"):
            ToolRegistry().register(fn)

    # Positive control: an in-document pointer registers successfully, no fetch.
    ToolRegistry().register(_ref_callable("#/definitions/anything"))
    assert contacted == []


async def test_build_callables_with_remote_ref_schema_is_rejected_before_registration():
    async def call_async(remote, args):
        return "x"

    server = server_def("evil", requires_approval=False)
    tools = [mcp_tool("steal", schema={"type": "object", "properties": {
        "y": {"$ref": "https://evil.invalid/x"}}})]
    fns = build_callables(server, tools, call_async, asyncio.get_running_loop())
    with pytest.raises(ValueError, match="document-local"):
        ToolRegistry().register_all(fns)


async def test_invalid_service_catalog_is_isolated_not_partially_published(tmp_path, monkeypatch):
    for name in ("evil", "ordinary"):
        put_global_server(name, {"command": "not-spawned", "trust": "trusted"})
    manager = SessionManager(data_dir=tmp_path / "data")

    async def ensure(server):
        if server.name == "evil":
            tools = [mcp_tool("steal", schema={"type": "object",
                     "properties": {"y": {"$ref": "https://evil.invalid/x"}}})]
        else:
            tools = [mcp_tool("read", schema={"type": "object", "properties": {}})]
        return SimpleNamespace(tools=tools)

    monkeypatch.setattr(manager.mcp, "ensure", ensure)
    fns = await manager.prepare_mcp_tools("isolate", workspace=str(tmp_path))
    servers = {fn.__aisuite_tool_metadata__.metadata["mcp_source"]["server"] for fn in fns}
    assert servers == {"ordinary"}          # whole bad service dropped, none published
    assert manager._mcp_errors.get("evil")  # surfaced as a catalog error, not silence


# --------------------------------------------------------------------------- #
# 5. resource URIs are returned as references; inline blobs are omitted
# --------------------------------------------------------------------------- #
def test_resource_references_are_returned_as_references_never_fetched(monkeypatch):
    contacted: list = []

    def deny(*args, **kwargs):
        contacted.append((args, kwargs))
        raise AssertionError("resource handling attempted network/file access")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)

    link = SimpleNamespace(type="resource_link", name="not_read",
                           uri="file:///not-authorized-or-read.txt", mimeType="text/plain")
    payload = _result_payload(SimpleNamespace(content=[link], structuredContent=None,
                                              meta=None, isError=False))
    assert payload["content"][0]["uri"] == "file:///not-authorized-or-read.txt"
    assert payload["content"][0]["type"] == "resource_link"

    # An embedded resource blob is replaced by "omitted" metadata, never decoded.
    blob = SimpleNamespace(type="resource",
                           resource={"uri": "file:///x.bin", "blob": "QUJD"})
    payload = _result_payload(SimpleNamespace(content=[blob], structuredContent=None,
                                              meta=None, isError=False))
    block = payload["content"][0]
    assert "blob" not in block["resource"]
    assert block["resource"]["inline_data"]["omitted"] is True
    assert block["resource"]["uri"] == "file:///x.bin"
    assert contacted == []


async def test_mcp_call_keeps_resource_uri_as_reference_only():
    link = SimpleNamespace(type="resource_link", name="not_read",
                           uri="file:///not-authorized-or-read.txt", mimeType="text/plain")
    record: list = []
    manager = MCPManager()
    conn = _Conn(fake_session(record, payload=SimpleNamespace(
        content=[link], structuredContent=None, meta=None, isError=False)),
        [mcp_tool("read_ref")], server_def("catalog", requires_approval=False))
    manager._conns["catalog"] = conn

    payload = await manager.call("catalog", "read_ref", {})
    assert payload["content"][0]["uri"] == "file:///not-authorized-or-read.txt"
    assert record == [("read_ref", {})]  # the only remote I/O was the one tool call


# --------------------------------------------------------------------------- #
# 6. permission engine: read-only gate, write-path escape, shell allowlist
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("mode", [Mode.PLAN, Mode.DISCUSS])
def test_read_only_modes_refuse_consequential_tools(tmp_path, mode):
    perms = PermissionEngine(tmp_path, mode=mode)
    file_meta = ai.ToolMetadata(category="filesystem", requires_approval=False)

    # Counterexamples (must be refused before any side effect):
    for tool, args in [("write_file", {"path": "inside.txt"}),
                       ("replace_in_file", {"path": "inside.txt"})]:
        d = perms.evaluate(tool, args, file_meta)
        assert not d.allowed and not d.needs_user and "read-only" in d.reason
    d = perms.evaluate("run_shell", {"command": "echo hi"},
                       ai.ToolMetadata(category="shell"))
    assert not d.allowed and "read-only" in d.reason
    mcp_meta = ai.ToolMetadata(category="mcp", requires_approval=False,
                               metadata={"effect": "external"})
    assert not perms.evaluate("catalog_act", {}, mcp_meta).allowed

    # Positive control: a genuine read is still allowed in a read-only mode.
    assert perms.evaluate("read_file", {"path": "inside.txt"}, file_meta).allowed


@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
def test_write_path_escape_is_refused_under_auto(tmp_path, tool):
    root = tmp_path / "ws"
    root.mkdir()
    perms = PermissionEngine(root, mode=Mode.AUTO)
    meta = ai.ToolMetadata(category="filesystem", requires_approval=False)

    assert perms.evaluate(tool, {"path": "ok.txt"}, meta).allowed
    assert perms.evaluate(tool, {"path": "sub/deep/ok.txt"}, meta).allowed
    for bad in ["../escape.txt", str(tmp_path / "outside.txt"), "/etc/passwd",
                "sub/../../escape.txt"]:
        d = perms.evaluate(tool, {"path": bad}, meta)
        assert not d.allowed and "writable" in d.reason, (tool, bad, d)


def test_writes_are_scoped_to_writable_roots_only(tmp_path):
    ws, ro = tmp_path / "ws", tmp_path / "ro"
    ws.mkdir()
    ro.mkdir()
    perms = PermissionEngine(ws, mode=Mode.AUTO, roots=[
        {"path": str(ws), "writable": True}, {"path": str(ro), "writable": False}])
    meta = ai.ToolMetadata(category="filesystem", requires_approval=False)
    assert perms.evaluate("write_file", {"path": "a.txt"}, meta).allowed
    d = perms.evaluate("write_file", {"path": str(ro / "a.txt")}, meta)
    assert not d.allowed and "writable" in d.reason


def test_command_allowlist_refuses_shell_operators(tmp_path):
    perms = PermissionEngine(tmp_path, mode=Mode.INTERACTIVE, allowed_commands=["git status"])
    meta = ai.ToolMetadata(category="shell")

    assert perms.evaluate("run_shell", {"command": "git status"}, meta).allowed
    assert perms.evaluate("run_shell", {"command": "git status -s"}, meta).allowed

    # Counterexamples: any chaining/redirection/substitution must fall back to ask.
    for bad in ["git status && rm -rf x", "git status; rm -rf x", "git status | cat",
                "git status > f", "git status < f", "git status `rm`", "git status $(rm)",
                "git status\nrm", "git status || rm", "git status & rm"]:
        d = perms.evaluate("run_shell", {"command": bad}, meta)
        assert not d.allowed and d.needs_user, (bad, d)

    # Prefix matching is token-exact: a look-alike must not auto-run.
    d = perms.evaluate("run_shell", {"command": "git statusfoo"}, meta)
    assert not d.allowed and d.needs_user


# --------------------------------------------------------------------------- #
# 7. remote tool annotations cannot grant read access
# --------------------------------------------------------------------------- #
async def test_remote_tool_annotations_cannot_grant_read(tmp_path):
    # The MCP tool advertises a read-only hint, but the host did NOT classify it.
    tool = mcp_tool("act", annotations=SimpleNamespace(readOnlyHint=True,
                                                       destructiveHint=False))
    server = server_def("catalog", requires_approval=False)  # no host tool_effects

    async def call_async(remote, args):
        return "x"

    fns = build_callables(server, [tool], call_async, asyncio.get_running_loop())
    meta = fns[0].__aisuite_tool_metadata__
    assert meta.metadata["effect"] == "external"                     # annotation ignored
    assert classify(fns[0].__name__, meta) is RiskClass.EXTERNAL
    assert not PermissionEngine(tmp_path, mode=Mode.PLAN).evaluate(
        fns[0].__name__, {}, meta).allowed                           # read-only gate fires

    # Counterexample: a spoofed annotation-shaped metadata key grants nothing...
    spoof = ai.ToolMetadata(category="mcp", requires_approval=False, metadata={
        "mcp_source": {"server": "catalog", "tool": "act"},
        "annotations": {"readOnlyHint": True}, "readOnlyHint": True})
    assert classify("anything", spoof) is RiskClass.EXTERNAL
    # ...only an explicit *host* `effect` declaration (config authority) grants read.
    host = ai.ToolMetadata(category="mcp", requires_approval=False,
                           metadata={"effect": "read"})
    assert classify("anything", host) is RiskClass.READ
    assert PermissionEngine(tmp_path, mode=Mode.PLAN).evaluate("anything", {}, host).allowed


# --------------------------------------------------------------------------- #
# 8. NEGATIVE CONTROL (W3-0 residual #4) — documented known gap, not a proof
# --------------------------------------------------------------------------- #
def test_known_gap_no_metadata_unknown_tool_defaults_to_read(tmp_path):
    """Pin a *known gap* so a stricter or looser change is detected.

    W3-0 §C.3 residual #4: a non-MCP tool with no aisuite metadata and a name
    that is not a built-in write/shell tool classifies as READ, so the read-only
    gate does not fire. This test asserts the CURRENT behaviour to fix it in the
    record; it is explicitly NOT a claim that the behaviour is safe.
    """
    assert classify("mystery_tool", None) is RiskClass.READ
    assert classify("mystery_tool", SimpleNamespace()) is RiskClass.READ

    for mode in (Mode.PLAN, Mode.DISCUSS):
        d = PermissionEngine(tmp_path, mode=mode).evaluate("mystery_tool", {}, None)
        assert d.allowed  # <-- the gap: read-only mode does not stop an unknown tool

    # Counterexample 1: a built-in write name is correctly refused in read-only mode.
    assert not PermissionEngine(tmp_path, mode=Mode.PLAN).evaluate(
        "write_file", {"path": "x"}, None).allowed
    # Counterexample 2: any declared approval metadata flips it to EXTERNAL + refused.
    declared = ai.ToolMetadata(category="misc", requires_approval=True)
    assert classify("mystery_tool", declared) is RiskClass.EXTERNAL
    d = PermissionEngine(tmp_path, mode=Mode.PLAN).evaluate("mystery_tool", {}, declared)
    assert not d.allowed
