"""Provider-visible spill retrieval through public turns, without a real model.

Default manager construction exercises the production catalog and CodeMode
selection. The stub only calls a tool whose schema was actually sent to it;
the legacy failure is a missing schema, not a missing new helper/API.
"""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from copy import deepcopy
import json
import re

import pytest

from coworker.config import Config
from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server.manager import SessionManager
from coworker.tools import ToolRegistry
from coworker.tools.spill import SPILL_READ_MAX_CHARS, spill_tools


READER = "read_tool_output"
SID = "spill-discovery"


def _schemas(request):
    return {item["function"]["name"]: item for item in request["tools"]}


def _tool(name, arguments, call_id):
    return AssistantTurn(tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
                         finish_reason="tool_calls")


def _locator(text):
    match = re.search(r"spill:[0-9a-f]{16}", text)
    assert match is not None, "expected the real spill note or its saved locator"
    return match.group(0)


class RecordingProvider(ProviderClient):
    def __init__(self, reply=None):
        self.requests = []
        self.reply = reply

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        request = {"messages": deepcopy(messages), "tools": deepcopy(tools or [])}
        self.requests.append(request)
        if self.reply is None:
            return AssistantTurn(text="Done.", finish_reason="stop")
        return self.reply(request, len(self.requests))


class SpillReader(RecordingProvider):
    """Read a real file, then follow only an actually advertised retrieval tool."""

    def __init__(self, *, resume=False, stop_after_spill=False):
        super().__init__(self.next_turn)
        self.resume = resume
        self.stop_after_spill = stop_after_spill
        self.phase = "start"
        self.locator = None
        self.pages = []
        self.missing_schema_requests = []

    def next_turn(self, request, number):
        if self.phase == "start":
            if not self.resume:
                self.phase = "locate"
                return _tool("read_file", {"path": "material.txt"}, "read-source")
            # This reference was produced and persisted by the earlier real turn.
            saved = [m["content"] for m in request["messages"]
                     if m.get("role") == "assistant"
                     and str(m.get("content", "")).startswith("Saved locator: ")]
            assert saved, "cold run must receive the prior saved assistant reference"
            self.locator = _locator(saved[-1])

        start = 0
        if self.phase in {"locate", "page"}:
            result = next(m for m in reversed(request["messages"]) if m.get("role") == "tool")
            if self.phase == "locate":
                self.locator = _locator(result["content"])
                if self.stop_after_spill:
                    return AssistantTurn(text="Saved locator: " + self.locator, finish_reason="stop")
            else:
                page = json.loads(result["content"])
                assert "error" not in page and page["locator"] == self.locator
                self.pages.append(page)
                if not page["has_more"]:
                    return AssistantTurn(text="Done.", finish_reason="stop")
                start = page["next_start"]

        if READER not in _schemas(request):
            self.missing_schema_requests.append(number)
            return AssistantTurn(text="Retrieval schema is unavailable.", finish_reason="stop")
        self.phase = "page"
        return _tool(READER, {"locator": self.locator, "start": start},
                     "retrieve-page-" + str(len(self.pages) + 1))


def _run(engine, message="Read the complete material."):
    async def collect():
        return [event async for event in engine.run(message)]

    async def bounded():
        return await asyncio.wait_for(collect(), 10)

    return asyncio.run(bounded())


def _assert_no_tool_failures(events, approvals):
    assert approvals == []
    assert not any(event.type in {EventType.ERROR, EventType.INTERRUPTED,
                                  EventType.PERMISSION_REQUIRED} for event in events)
    finished = [event.data for event in events if event.type is EventType.TOOL_FINISHED]
    assert all(item["status"] == "ok" for item in finished)
    return [item["name"] for item in finished]


@pytest.fixture
def managed(tmp_path):
    # conftest isolates machine state and the wall vault; the provider is supplied
    # before manager construction. No external model or service is started.
    opened = {}  # Only managers and engines constructed by this fixture.
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def make(provider, **settings):
        if settings:
            config = workspace / ".coworker" / "config.toml"
            config.parent.mkdir(exist_ok=True)
            config.write_text("".join(f"{key} = {json.dumps(value)}\n"
                                      for key, value in settings.items()))
        manager = SessionManager(workspace=workspace, data_dir=tmp_path / "state",
                                 model="stub-model", provider=provider)
        opened[manager] = None  # Retain its stores if engine construction raises.
        engine = manager.get_engine(SID, agent="cowork", workspace=str(workspace))
        opened[manager] = engine
        engine.compaction_settings = lambda: {"enabled": False}
        approvals = []

        async def deny_unexpected(request):
            approvals.append(request.tool_name)
            return ApprovalOutcome.DENY

        engine.approver = deny_unexpected
        return manager, engine, approvals, workspace

    def close(manager):
        engine = opened.pop(manager)
        # Only this known engine and its manager stores are owned here. All
        # callbacks run even if aclose or an earlier close raises. Audit close
        # also covers aclose failing early;
        # its SQLite connection tolerates the normal-path repeated close.
        with ExitStack() as stores:
            stores.callback(manager.memory_store.close)
            stores.callback(manager.task_store.close)
            stores.callback(manager.session_store.close)
            stores.callback(manager.audit_store.close)
            if engine is not None:
                stores.callback(engine.executor.close)
            asyncio.run(manager.aclose())

    yield make, close
    for manager in list(opened):
        close(manager)


def _material(kind):
    if kind == "spill":
        text = "".join(f"row {i:04d} : 保留原文 abcdefghijklmnop\n" for i in range(800))
    else:
        # More than 2000 lines selects the production truncation/locator path.
        text = "".join(f"row {i:04d} 原文\n" for i in range(2200))
    assert SPILL_READ_MAX_CHARS < len(text) < SPILL_READ_MAX_CHARS * 2
    return text


@pytest.mark.parametrize("kind", ["spill", "truncate"])
def test_default_codemode_spill_has_schema_on_next_request_and_two_inline_pages(managed, record_property, kind):
    make, _close = managed
    client = SpillReader()
    _manager, engine, approvals, workspace = make(client)
    assert engine.tool_loading == Config().tool_loading == "codemode"
    assert engine.tool_spill_root is not None and engine._turn_tool_loads == set()
    original_schemas = deepcopy(engine.registry.schemas())
    body = _material(kind)
    (workspace / "material.txt").write_text(body, encoding="utf-8")

    events = _run(engine)

    # The old engine stops in the stub here because it did not advertise the
    # reader. This asserts the real provider argument, not the registry alone.
    assert READER in _schemas(client.requests[1]), "spill note names a tool missing from the next provider request"
    assert client.missing_schema_requests == []
    assert len(client.requests) == 4 and len(client.pages) == 2
    assert "".join(page["text"] for page in client.pages) == body
    assert [page["start"] for page in client.pages] == [0, SPILL_READ_MAX_CHARS]
    assert client.pages[0]["has_more"] and not client.pages[1]["has_more"]
    assert _assert_no_tool_failures(events, approvals) == ["read_file", READER, READER]
    assert engine.registry.schemas() == original_schemas and engine._turn_tool_loads == set()
    assert (workspace / "material.txt").read_text(encoding="utf-8") == body
    source_result = next(m for m in engine.messages if m.get("tool_call_id") == "read-source")
    assert source_result.get("_spill" if kind == "spill" else "_truncated")
    retrieval_results = [m for m in engine.messages
                         if str(m.get("tool_call_id", "")).startswith("retrieve-page-")]
    assert len(retrieval_results) == 2
    assert all(not m.get("_spill") and not m.get("_truncated") for m in retrieval_results)
    for request in client.requests:
        names = [item["function"]["name"] for item in request["tools"]]
        assert names.count(READER) == 1
        assert _schemas(request)[READER] == engine.registry.get(READER).schema
        assert "spawn_subagent" not in _schemas(request)
        assert request["tools"] == client.requests[0]["tools"]
    # Measurable canonical JSON size, not provider-billed tokens or HTTP bytes.
    schema_bytes = len(json.dumps(_schemas(client.requests[1])[READER],
                                 ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    record_property("retrieval_schema_compact_json_bytes", schema_bytes)
    record_property("provider_schema_count", len(client.requests[1]["tools"]))


def test_cold_manager_first_request_can_retrieve_existing_spill_without_search(managed):
    make, close = managed
    first = SpillReader(stop_after_spill=True)
    manager, engine, approvals, workspace = make(first)
    body = _material("spill")
    (workspace / "material.txt").write_text(body, encoding="utf-8")
    initial_events = _run(engine)
    assert _assert_no_tool_failures(initial_events, approvals) == ["read_file"]
    assert first.locator is not None
    manager.persist_session(SID)
    close(manager)

    client = SpillReader(resume=True)
    reopened, cold, cold_approvals, _workspace = make(client)
    assert cold is not engine and reopened.session_store.load(SID) is not None
    assert cold.tool_loading == "codemode" and cold._turn_tool_loads == set()
    events = _run(cold, "Continue reading the saved material.")

    assert READER in _schemas(client.requests[0]), "cold first request omitted the existing spill reader"
    assert client.missing_schema_requests == [] and len(client.requests) == 3
    assert client.locator == first.locator
    assert "".join(page["text"] for page in client.pages) == body
    assert _assert_no_tool_failures(events, cold_approvals) == [READER, READER]
    assert cold._turn_tool_loads == set()
    assert (workspace / "material.txt").read_text(encoding="utf-8") == body


def test_both_spill_layers_off_keep_original_inline_and_do_not_advertise_reader(managed):
    make, _close = managed

    def reply(_request, number):
        if number == 1:
            return _tool("read_file", {"path": "material.txt"}, "read-source")
        return AssistantTurn(text="Done.", finish_reason="stop")

    client = RecordingProvider(reply)
    _manager, engine, approvals, workspace = make(client, tool_output_spill=False, truncate_layer=False)
    body = _material("spill")
    (workspace / "material.txt").write_text(body, encoding="utf-8")
    events = _run(engine)

    assert engine.tool_spill_root is None and engine.registry.get(READER) is None
    assert len(client.requests) == 2
    assert all(READER not in _schemas(request) for request in client.requests)
    result = next(m for m in reversed(client.requests[1]["messages"]) if m.get("role") == "tool")
    assert result["content"] == body
    assert _assert_no_tool_failures(events, approvals) == ["read_file"]


@pytest.mark.parametrize("registered,enabled", [(False, True), (True, False)])
def test_promotion_requires_both_a_spill_root_and_a_registered_reader(tmp_path, registered, enabled):
    registry = ToolRegistry()
    root = tmp_path / "spill"
    if registered:
        registry.register_all(spill_tools(root))
    client = RecordingProvider()
    engine = TurnEngine(provider=client, registry=registry,
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model="stub-model", tool_loading=Config().tool_loading,
                        tool_spill_root=root if enabled else None)
    engine.compaction_settings = lambda: {"enabled": False}
    _run(engine, "No tool work is needed.")

    assert len(client.requests) == 1
    assert READER not in _schemas(client.requests[0])
    assert bool(registry.get(READER)) is registered


def test_reader_already_selected_and_loaded_is_only_declared_once(managed):
    make, _close = managed
    client = RecordingProvider()
    _manager, engine, _approvals, _workspace = make(client)
    engine._directory_chosen = (*engine._directory_chosen, READER)
    engine._turn_tool_loads.add(READER)
    _run(engine, "No tool work is needed.")

    names = [item["function"]["name"] for item in client.requests[0]["tools"]]
    assert names.count(READER) == 1
    assert _schemas(client.requests[0])[READER] == engine.registry.get(READER).schema


def test_eager_still_sends_the_unchanged_registry_schemas(managed):
    make, _close = managed
    client = RecordingProvider()
    _manager, engine, _approvals, _workspace = make(client, tool_loading="eager", stable_prefix=False)
    expected = deepcopy(engine.registry.schemas())
    _run(engine, "No tool work is needed.")

    assert client.requests[0]["tools"] == expected
    assert engine.registry.schemas() == expected
