"""MCP host contract controls; in-process SDK values only, no transport/provider."""

import asyncio
from contextlib import asynccontextmanager
import json
import re
import threading
import time
from types import SimpleNamespace

import pytest
from mcp.types import (
    CallToolResult, TextContent, ImageContent, ResourceLink, Tool, ToolAnnotations,
    EmbeddedResource, BlobResourceContents,
)

import coworker.mcp.client as client_module
import coworker.mcp.tools as tools_module
from coworker.mcp.client import MCPManager, _Conn, _result_payload
from coworker.mcp.config import TOOL_EFFECTS, MCPServerDef, _parse, bounded_timeout
from coworker.mcp.tools import build_callables, tool_name
from coworker.tools.registry import ToolExecutionError, ToolRegistry, current_tool_cancellation


def tool(name, **kwargs):
    return Tool(name=name, inputSchema={"type": "object", "properties": {}}, **kwargs)


def test_names_preserve_plain_and_distinguish_all_ambiguous_forms():
    assert tool_name("fs", "read_file") == "mcp__fs__read_file"
    identities = [
        ("a.b", "c"), ("a_b", "c"), ("a", "b__c"), ("a__b", "c"),
        ("a_", "b"), ("a", "_b"), ("中文", "read"),
        ("x" * 70, "read"), ("x" * 69 + "y", "read"),
        ("a", "x" * 70), ("a", "x" * 69 + "y"),
    ]
    names = [tool_name(*identity) for identity in identities]
    assert len(set(names)) == len(identities)
    assert all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) for name in names)
    assert names == [tool_name(*identity) for identity in identities]


async def test_target_is_closure_and_business_remote_argument_survives():
    seen = []

    async def call(remote, arguments):
        seen.append((remote, arguments))
        return "done"

    remote = Tool(name="read_only", inputSchema={
        "type": "object", "properties": {"_remote": {"type": "string"}},
        "required": ["_remote"], "additionalProperties": False,
    })
    server = MCPServerDef("strange.server", "stdio", include_tools=["read_only"])
    fns = build_callables(server, [remote, tool("excluded_write")], call, asyncio.get_running_loop())
    registry = ToolRegistry()
    registry.register_all(fns)
    assert len(registry.names()) == 1
    result = await asyncio.to_thread(registry.execute, fns[0].__name__, {"_remote": "excluded_write"})
    assert result == "done"
    assert seen == [("read_only", {"_remote": "excluded_write"})]
    assert fns[0].__aisuite_tool_metadata__.metadata["mcp_source"] == {
        "server": "strange.server", "tool": "read_only",
    }


async def test_multiple_tools_keep_their_own_remote_binding():
    async def call(remote, arguments):
        return remote

    fns = build_callables(MCPServerDef("s", "stdio"), [tool("one"), tool("two")], call, asyncio.get_running_loop())
    assert await asyncio.to_thread(fns[0]) == "one"
    assert await asyncio.to_thread(fns[1]) == "two"


@pytest.mark.parametrize(
    "effect", ["read", "write_local", "exec", "external", "egress", None, "typo", []]
)
async def test_effect_comes_only_from_explicit_host_mapping(effect):
    server = MCPServerDef("s", "stdio", trust="trusted", requires_approval=False,
                          tool_effects={"probe": effect})
    remote = tool("probe", annotations=ToolAnnotations(readOnlyHint=True))
    fn = build_callables(server, [remote], None, asyncio.get_running_loop())[0]
    # The accepted set is imported, not re-spelled here (阶段 17j): a second hand-kept copy of the
    # vocabulary is what let `egress` be undeliverable in the first place.
    expected = effect if isinstance(effect, str) and effect in TOOL_EFFECTS else "external"
    assert fn.__aisuite_tool_metadata__.metadata["effect"] == expected


def test_config_host_effects_and_hard_timeout_caps():
    no_secrets = SimpleNamespace(resolve=lambda value: value)
    config = _parse("s", {"command": "NOT_STARTED", "initialize_timeout": 999,
                          "call_timeout": 999, "tool_effects": {"read": "read", "bad": []}}, no_secrets)
    assert config.initialize_timeout == 10
    assert config.call_timeout == 30
    assert config.tool_effects == {"read": "read", "bad": "external"}
    assert bounded_timeout(.01, 10) == .01
    for value in (-1, 0, float("nan"), float("inf"), "bad"):
        assert bounded_timeout(value, 10) == 10


def test_plain_text_compatibility_is_not_keyword_success_detection():
    assert _result_payload(CallToolResult(content=[TextContent(type="text", text="error passed=false")])) == "error passed=false"


def test_mixed_result_retains_structure_resource_metadata_and_display_business_key():
    structured = {"_display": {"business": "not a host sidecar"}, "job": "job-7"}
    result = CallToolResult(content=[TextContent(type="text", text="Created."),
        ResourceLink(type="resource_link", name="file", uri="file:///not-fetched/result.png", mimeType="image/png")],
        structuredContent=structured, _meta={"trace": "controlled"})
    payload = _result_payload(result)
    assert payload["structuredContent"] == structured
    assert payload["_meta"] == {"trace": "controlled"}
    assert payload["content"][0]["text"] == "Created."
    assert payload["content"][1] == {
        "type": "resource_link", "name": "file", "uri": "file:///not-fetched/result.png", "mimeType": "image/png",
    }
    assert "_display" not in payload
    assert _result_payload(CallToolResult(content=[], structuredContent=structured))["structuredContent"] == structured


def test_inline_binary_is_omitted_but_resource_identity_is_retained():
    data = "YWJj" * 100000
    result = CallToolResult(content=[
        ImageContent(type="image", mimeType="image/png", data=data),
        EmbeddedResource(type="resource", resource=BlobResourceContents(uri="blob:test", mimeType="x/test", blob="YQ==")),
    ])
    payload = _result_payload(result)
    image = payload["content"][0]
    assert "data" not in image
    assert image["type"] == "image" and image["mimeType"] == "image/png"
    assert image["inline_data"]["decoded_bytes_estimate"] == 300000
    resource = payload["content"][1]["resource"]
    assert "blob" not in resource and resource["uri"] == "blob:test"
    assert resource["inline_data"]["decoded_bytes_estimate"] == 1
    assert len(json.dumps(payload)) < 1000


def test_is_error_raises_typed_error_and_preserves_structured_payload():
    with pytest.raises(ToolExecutionError) as caught:
        _result_payload(CallToolResult(isError=True, content=[TextContent(type="text", text="refused")],
                                      structuredContent={"job": "job-7", "passed": False}))
    assert caught.value.status == "error"
    assert caught.value.payload["isError"] is True
    assert caught.value.payload["structuredContent"]["job"] == "job-7"


@pytest.mark.parametrize("stop", [False, True])
async def test_wrapper_requests_cancel_without_claiming_remote_termination(stop):
    started, cancelled = asyncio.Event(), asyncio.Event()
    signal = threading.Event()

    async def call(remote, arguments):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    fn = build_callables(MCPServerDef("s", "stdio"), [tool("wait")], call,
                         asyncio.get_running_loop(), timeout=1 if stop else .02)[0]
    token = current_tool_cancellation.set(signal.is_set)
    try:
        task = asyncio.create_task(asyncio.to_thread(fn))
        await started.wait()
        if stop:
            signal.set()
        with pytest.raises(ToolExecutionError) as caught:
            await task
        await asyncio.wait_for(cancelled.wait(), .5)
        assert caught.value.status == ("interrupted" if stop else "error")
        assert caught.value.payload["remote_state"] == "unknown"
        assert caught.value.payload["cancellation_requested"] is True
    finally:
        current_tool_cancellation.reset(token)


async def test_stop_before_dispatch_makes_no_call():
    async def forbidden(*args):
        pytest.fail("stopped invocation must not dispatch")

    fn = build_callables(MCPServerDef("s", "stdio"), [tool("probe")], forbidden, asyncio.get_running_loop())[0]
    token = current_tool_cancellation.set(lambda: True)
    try:
        with pytest.raises(ToolExecutionError) as caught:
            await asyncio.to_thread(fn)
        assert caught.value.status == "interrupted"
        assert caught.value.payload["remote_state"] == "not_started"
    finally:
        current_tool_cancellation.reset(token)


@pytest.fixture
def fake_transport(monkeypatch):
    """Patch SDK constructors before use: no stdio or HTTP transport is opened."""
    state = SimpleNamespace(started={}, closed=[], calls=[], counts={})

    @asynccontextmanager
    async def transport(params):
        yield params.command, None

    class Session:
        def __init__(self, read, write):
            self.name = read

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            state.closed.append(self.name)

        async def initialize(self):
            state.counts[self.name] = state.counts.get(self.name, 0) + 1
            state.started.setdefault(self.name, asyncio.Event()).set()
            if self.name == "slow":
                await asyncio.Event().wait()
            if self.name == "bad":
                raise RuntimeError("controlled initialization failure")

        async def list_tools(self):
            return SimpleNamespace(tools=[tool("allowed"), tool("excluded")])

        async def call_tool(self, name, arguments):
            state.calls.append((self.name, name, arguments))
            return CallToolResult(content=[TextContent(type="text", text="done")])

    monkeypatch.setattr(client_module, "stdio_client", transport)
    monkeypatch.setattr(client_module, "ClientSession", Session)
    return state


async def test_slow_initialization_isolated_and_cancelled_task_awaited(fake_transport):
    manager = MCPManager()
    slow = asyncio.create_task(manager.ensure(MCPServerDef("slow", "stdio", command="slow", initialize_timeout=.05)))
    await asyncio.sleep(0)
    fast = await asyncio.wait_for(manager.ensure(MCPServerDef("fast", "stdio", command="fast")), .04)
    assert fast.server.name == "fast"
    with pytest.raises(asyncio.TimeoutError):
        await slow
    assert "slow" in fake_transport.closed
    assert "slow" not in manager._tasks and "slow" not in manager._conns
    await manager.aclose()
    assert not manager._tasks and not manager._conns


async def test_concurrent_same_service_has_one_session(fake_transport):
    manager = MCPManager()
    server = MCPServerDef("same", "stdio", command="same")
    one, two = await asyncio.gather(manager.ensure(server), manager.ensure(server))
    assert one is two and fake_transport.counts["same"] == 1
    await manager.aclose()


async def test_initialization_failure_cleans_up_and_retry_is_explicit(fake_transport):
    manager = MCPManager()
    with pytest.raises(RuntimeError, match="controlled"):
        await manager.ensure(MCPServerDef("service", "stdio", command="bad"))
    assert not manager._conns and not manager._tasks
    assert fake_transport.closed == ["bad"]
    await manager.ensure(MCPServerDef("service", "stdio", command="good"))
    assert fake_transport.counts == {"bad": 1, "good": 1}
    await manager.aclose()


@pytest.mark.parametrize("field,value", [("enabled", False), ("trust", "blocked")])
async def test_ensure_rejects_disabled_or_blocked_even_with_existing_connection(fake_transport, field, value):
    manager = MCPManager()
    server = MCPServerDef("s", "stdio", command="good")
    conn = await manager.ensure(server)
    setattr(server, field, value)
    with pytest.raises(PermissionError):
        await manager.ensure(server)
    setattr(conn.server, field, value)
    with pytest.raises(PermissionError):
        await manager.call("s", "allowed", {})
    assert fake_transport.calls == []
    await manager.aclose()


async def test_direct_call_checks_discovery_and_filters(fake_transport):
    manager = MCPManager()
    server = MCPServerDef("s", "stdio", command="good", include_tools=["allowed"], exclude_tools=["excluded"])
    conn = await manager.ensure(server)
    for name in ("missing", "excluded"):
        with pytest.raises(PermissionError):
            await manager.call("s", name, {})
    assert fake_transport.calls == []
    assert await manager.call("s", "allowed", {"value": 1}) == "done"
    assert fake_transport.calls == [("good", "allowed", {"value": 1})]
    conn.server.exclude_tools = ["allowed"]
    with pytest.raises(PermissionError):
        await manager.call("s", "allowed", {})
    await manager.aclose()


async def test_close_during_initialization_cancels_and_awaits_owner_task(fake_transport):
    manager = MCPManager()
    task = asyncio.create_task(manager.ensure(MCPServerDef("s", "stdio", command="slow")))
    while "slow" not in fake_transport.started:
        await asyncio.sleep(0)
    await manager.close("s")
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake_transport.closed == ["slow"]
    assert not manager._tasks and not manager._conns


async def test_old_task_cleanup_cannot_remove_new_connection(fake_transport):
    manager = MCPManager()
    server = MCPServerDef("s", "stdio", command="old")
    old = await manager.ensure(server)
    old_task = manager._tasks.pop("s")
    manager._conns.pop("s")
    new = await manager.ensure(MCPServerDef("s", "stdio", command="new"))
    old.shutdown.set()
    await old_task
    assert manager._conns["s"] is new
    assert not manager._tasks["s"].done()
    await manager.aclose()


async def test_direct_async_call_timeout_cancels_only_that_call():
    cancelled = asyncio.Event()

    async def call_tool(name, arguments):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    manager = MCPManager()
    conn = _Conn(SimpleNamespace(call_tool=call_tool), [tool("wait")], MCPServerDef("s", "stdio", call_timeout=.01))
    manager._conns["s"] = conn
    with pytest.raises(ToolExecutionError) as caught:
        await manager.call("s", "wait", {})
    assert cancelled.is_set()
    assert caught.value.payload["remote_state"] == "unknown"
    assert manager._conns["s"] is conn and not conn.shutdown.is_set()
    await manager.aclose()


async def test_cancellation_suppressing_call_is_bounded_and_late_success_not_returned():
    release = asyncio.Event()

    async def call_tool(name, arguments):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            return CallToolResult(content=[TextContent(type="text", text="late success")])

    manager = MCPManager()
    conn = _Conn(SimpleNamespace(call_tool=call_tool), [tool("wait")], MCPServerDef("s", "stdio", call_timeout=.04))
    manager._conns["s"] = conn
    started = time.monotonic()
    with pytest.raises(ToolExecutionError) as caught:
        await manager.call("s", "wait", {})
    assert time.monotonic() - started < .2
    assert caught.value.payload["local_cleanup_complete"] is False
    assert caught.value.payload["remote_state"] == "unknown"
    assert len(manager._retiring_tasks) == 1
    release.set()
    await asyncio.gather(*manager._retiring_tasks)
    await asyncio.sleep(0)
    assert not manager._retiring_tasks
    assert manager._conns["s"] is conn
    await manager.aclose()


async def test_noncooperative_init_cannot_publish_late_connection(monkeypatch):
    release = asyncio.Event()

    @asynccontextmanager
    async def transport(params):
        yield params.command, None

    class Session:
        def __init__(self, read, write):
            self.name = read

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            if self.name == "stubborn":
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await release.wait()

        async def list_tools(self):
            return SimpleNamespace(tools=[tool("read")])

    monkeypatch.setattr(client_module, "stdio_client", transport)
    monkeypatch.setattr(client_module, "ClientSession", Session)
    manager = MCPManager()
    started = time.monotonic()
    with pytest.raises(asyncio.TimeoutError, match="local_cleanup_complete=False; remote_state=unknown"):
        await manager.ensure(MCPServerDef("s", "stdio", command="stubborn", initialize_timeout=.04))
    assert time.monotonic() - started < .2
    assert not manager._conns and not manager._tasks
    assert len(manager._retiring_tasks) == 1
    new = await manager.ensure(MCPServerDef("s", "stdio", command="fast"))
    release.set()
    await asyncio.gather(*manager._retiring_tasks)
    await asyncio.sleep(0)
    assert manager._conns["s"] is new and not manager._retiring_tasks
    await manager.aclose()


async def test_remote_timeout_exception_is_not_host_cancellation_claim():
    async def call_tool(name, arguments):
        raise asyncio.TimeoutError("remote-specific timeout")

    manager = MCPManager()
    manager._conns["s"] = _Conn(SimpleNamespace(call_tool=call_tool), [tool("read")], MCPServerDef("s", "stdio"))
    with pytest.raises(asyncio.TimeoutError, match="remote-specific"):
        await manager.call("s", "read", {})
    await manager.aclose()


async def test_same_name_changed_configuration_rejected_without_closing_old(fake_transport):
    manager = MCPManager()
    server = MCPServerDef("s", "stdio", command="original", cwd="/controlled-one")
    original = await manager.ensure(server)
    server.command = "replacement"
    server.cwd = "/controlled-two"
    with pytest.raises(ValueError, match="configuration mismatch"):
        await manager.ensure(server)
    assert manager._conns["s"] is original
    assert original.server.command == "original"
    assert fake_transport.counts == {"original": 1}
    assert not original.shutdown.is_set()
    await manager.aclose()


async def test_explicit_single_close_allows_later_reconnect(fake_transport):
    manager = MCPManager()
    server = MCPServerDef("s", "stdio", command="first")
    original = await manager.ensure(server)
    assert await manager.close("s") is True
    replacement = await manager.ensure(MCPServerDef("s", "stdio", command="second"))
    assert replacement is not original
    assert fake_transport.counts == {"first": 1, "second": 1}
    assert fake_transport.closed == ["first"]
    await manager.aclose()
    with pytest.raises(RuntimeError, match="closed"):
        await manager.ensure(server)


async def test_repeated_drain_does_not_cancel_owner_cleanup_again():
    started, release, cleanup_interrupted = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def owner():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            try:
                await release.wait()
            except asyncio.CancelledError:
                cleanup_interrupted.set()
                raise

    manager = MCPManager()
    task = asyncio.create_task(owner())
    await started.wait()
    assert await manager._cancel_and_drain(task, .01) is False
    assert await manager._cancel_and_drain(task, .01) is False
    assert not cleanup_interrupted.is_set()
    release.set()
    await task
    await asyncio.sleep(0)
    assert not manager._retiring_tasks and not manager._cancel_requested


async def test_same_name_failed_initialization_queue_shares_each_call_budget(fake_transport):
    manager = MCPManager()
    server = MCPServerDef("same", "stdio", command="slow", initialize_timeout=.2)

    async def attempt():
        started = time.monotonic()
        with pytest.raises(asyncio.TimeoutError):
            await manager.ensure(server)
        return time.monotonic() - started

    elapsed = await asyncio.gather(*(attempt() for _ in range(4)))
    assert all(duration < .3 for duration in elapsed)
    assert fake_transport.counts == {"slow": 1}
    assert fake_transport.closed == ["slow"]
    assert not manager._tasks and not manager._conns
    await manager.aclose()


async def test_lock_waiter_timeout_does_not_cancel_existing_initialization(fake_transport):
    manager = MCPManager()
    owner = asyncio.create_task(manager.ensure(MCPServerDef("same", "stdio", command="slow", initialize_timeout=.2)))
    while "slow" not in fake_transport.started:
        await asyncio.sleep(0)
    started = time.monotonic()
    with pytest.raises(asyncio.TimeoutError, match="initialization lock"):
        await manager.ensure(MCPServerDef("same", "stdio", command="slow", initialize_timeout=.02))
    assert time.monotonic() - started < .1
    assert not owner.done()
    assert fake_transport.closed == []
    with pytest.raises(asyncio.TimeoutError):
        await owner
    assert fake_transport.counts == {"slow": 1}
    assert fake_transport.closed == ["slow"]
    await manager.aclose()


async def test_stop_observed_by_callback_before_result_is_not_accepted():
    stopped = threading.Event()

    async def call(remote, arguments):
        stopped.set()
        return "finished after Work observed Stop"

    fn = build_callables(MCPServerDef("s", "stdio"), [tool("probe")], call, asyncio.get_running_loop())[0]
    token = current_tool_cancellation.set(stopped.is_set)
    try:
        with pytest.raises(ToolExecutionError) as caught:
            await asyncio.to_thread(fn)
        assert caught.value.status == "interrupted"
        assert caught.value.payload["remote_state"] == "unknown"
    finally:
        current_tool_cancellation.reset(token)


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("condition", ["stop", "deadline"])
def test_both_wrapper_result_outlets_check_receipt_boundary(monkeypatch, fallback, condition):
    clock = [0.0]
    stopped = threading.Event()

    class ControlledFuture:
        def __init__(self):
            self.results = 0
            self.cancel_requests = 0

        def result(self, timeout=None):
            self.results += 1
            if fallback and self.results == 1:
                raise tools_module.FutureTimeoutError
            if condition == "stop":
                stopped.set()
            else:
                clock[0] = 2.0
            return "late value"

        def done(self):
            return True

        def cancel(self):
            self.cancel_requests += 1
            return False  # completed future: a request cannot undo remote work

    pending = ControlledFuture()

    async def call(remote, arguments):
        return "not executed"

    def schedule(coroutine, loop):
        coroutine.close()
        return pending

    monkeypatch.setattr(tools_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(tools_module.asyncio, "run_coroutine_threadsafe", schedule)
    fn = build_callables(MCPServerDef("s", "stdio"), [tool("probe")], call, None, timeout=1)[0]
    token = current_tool_cancellation.set(stopped.is_set)
    try:
        with pytest.raises(ToolExecutionError) as caught:
            fn()
        assert caught.value.status == ("interrupted" if condition == "stop" else "error")
        assert caught.value.payload["remote_state"] == "unknown"
        assert pending.cancel_requests == 1
    finally:
        current_tool_cancellation.reset(token)


async def test_stop_after_wrapper_accepted_result_does_not_rewrite_it():
    stopped = threading.Event()

    async def call(remote, arguments):
        return "accepted before Stop"

    fn = build_callables(MCPServerDef("s", "stdio"), [tool("probe")], call, asyncio.get_running_loop())[0]
    token = current_tool_cancellation.set(stopped.is_set)
    try:
        accepted = await asyncio.to_thread(fn)
        stopped.set()
        assert accepted == "accepted before Stop"
    finally:
        current_tool_cancellation.reset(token)


@pytest.mark.parametrize("before_acceptance", [True, False])
async def test_stop_between_remote_and_engine_respects_wrapper_acceptance(tmp_path, monkeypatch, before_acceptance):
    from coworker.engine import TurnEngine
    from coworker.permissions import PermissionEngine
    from coworker.providers import ToolCall

    registry = ToolRegistry()
    engine = TurnEngine(provider=object(), registry=registry,
                        permissions=PermissionEngine(tmp_path), model="never-called")

    async def call(remote, arguments):
        if before_acceptance:
            engine.request_interrupt()
        return "controlled result"

    fn = build_callables(MCPServerDef("s", "stdio"), [tool("probe")], call, asyncio.get_running_loop())[0]
    registry.register(fn)
    if not before_acceptance:
        execute = registry.execute

        def after_wrapper_accepted(*args, **kwargs):
            accepted = execute(*args, **kwargs)
            engine.request_interrupt()
            return accepted

        monkeypatch.setattr(registry, "execute", after_wrapper_accepted)
    result, status = await asyncio.to_thread(engine._execute_sync,
        ToolCall(id="controlled-stop", name=fn.__name__, arguments={}))
    assert engine._cancel.is_set()
    if before_acceptance:
        assert status == "interrupted"
        assert result["remote_state"] == "unknown"
    else:
        assert status == "ok" and result == "controlled result"


@pytest.fixture
def paged_transport(monkeypatch):
    state = SimpleNamespace(cursors=[], closed=False, page=None, calls=[])

    @asynccontextmanager
    async def transport(params):
        yield None, None

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            state.closed = True

        async def initialize(self):
            pass

        async def list_tools(self, cursor=None):
            state.cursors.append(cursor)
            return await state.page(cursor)

        async def call_tool(self, name, arguments):
            state.calls.append((name, arguments))
            return CallToolResult(content=[TextContent(type="text", text="second-page tool")])

    monkeypatch.setattr(client_module, "stdio_client", transport)
    monkeypatch.setattr(client_module, "ClientSession", lambda *args: Session())
    return state


async def test_second_tool_page_is_discovered_and_include_tool_callable(paged_transport):
    async def page(cursor):
        if cursor is None:
            return SimpleNamespace(tools=[tool("first")], nextCursor="page-two")
        assert cursor == "page-two"
        return SimpleNamespace(tools=[tool("allowed")], nextCursor=None)

    paged_transport.page = page
    manager = MCPManager()
    server = MCPServerDef("s", "stdio", command="NOT_STARTED", include_tools=["allowed"])
    try:
        conn = await manager.ensure(server)
        assert [t.name for t in conn.tools] == ["first", "allowed"]
        assert await manager.call("s", "allowed", {}) == "second-page tool"
        assert paged_transport.calls == [("allowed", {})]
    finally:
        await manager.aclose()


@pytest.mark.parametrize("failure", ["repeat_cursor", "too_many_pages", "too_many_tools", "timeout"])
async def test_pagination_failure_publishes_no_partial_catalog(paged_transport, failure):
    async def page(cursor):
        if failure == "repeat_cursor":
            return SimpleNamespace(tools=[tool("first")], nextCursor="same")
        if failure == "too_many_pages":
            return SimpleNamespace(tools=[], nextCursor=str(len(paged_transport.cursors)))
        if failure == "too_many_tools":
            return SimpleNamespace(tools=[tool(str(i)) for i in range(1025)], nextCursor=None)
        if cursor is None:
            return SimpleNamespace(tools=[tool("first")], nextCursor="slow")
        await asyncio.Event().wait()

    paged_transport.page = page
    manager = MCPManager()
    server = MCPServerDef("s", "stdio", command="NOT_STARTED", initialize_timeout=.05)
    try:
        with pytest.raises((ValueError, asyncio.TimeoutError)):
            await manager.ensure(server)
        assert not manager._conns and not manager._tasks
        assert paged_transport.closed
        assert len(paged_transport.cursors) <= 16
        with pytest.raises(RuntimeError, match="not connected"):
            await manager.call("s", "first", {})
    finally:
        await manager.aclose()
