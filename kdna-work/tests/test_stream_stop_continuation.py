"""A stopped stream cannot restart when the same engine begins its next turn.

The public run API, actual executor queues, router and local usage ledger are used.
All providers are in-memory stubs; no SDK, credential, network or tool is invoked.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import threading

import pytest

from coworker import usage
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import (
    AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter, StreamChunk,
)
from coworker.providers.base import TokenUsage
from coworker.tools import ToolRegistry


FIRST = "Request A: preserve the original material."
SECOND = "Request B: continue with the revised requirement."
ANSWER_A = "stopped request A answer"
ANSWER_B = "current request B answer"
SID = "stream-stop-continuation"
WAIT = 5


class ObservedExecutor(ThreadPoolExecutor):
    """Observe submission without changing when or how the real worker runs."""

    def __init__(self, max_workers, submitted):
        super().__init__(max_workers=max_workers)
        self.submitted = submitted

    def submit(self, fn, /, *args, **kwargs):
        future = super().submit(fn, *args, **kwargs)
        if getattr(fn, "__name__", "") == "produce":
            self.submitted.put_nowait(future)
        return future


class ControlledStream(ProviderClient):
    def __init__(self, *, paused_first_chunk=None):
        self.paused_first_chunk = paused_first_chunk
        self.calls = []
        self.closed = []
        self.after_first_a_chunk = False
        self.release_a = threading.Event()
        self.loop = None
        self.entered_a = None

    def complete(self, **kwargs):  # pragma: no cover
        raise AssertionError("This test must use the stream API")

    def capabilities(self, model):
        return ModelCapabilities()

    def stream(self, *, model, messages, tools=None, **settings):
        request = next(m["content"] for m in reversed(messages) if m.get("role") == "user")
        assert request in {FIRST, SECOND}
        self.calls.append({"request": request, "messages": deepcopy(messages),
                           "tools": deepcopy(tools)})
        try:
            if request == FIRST and self.paused_first_chunk is not None:
                self.loop.call_soon_threadsafe(self.entered_a.set)
                assert self.release_a.wait(WAIT), "first request gate timed out"
                if self.paused_first_chunk == "usage":
                    # The router receives measured usage even though Stop wins
                    # before the consumer accepts this already-started result.
                    yield StreamChunk(turn=AssistantTurn(
                        text=ANSWER_A, finish_reason="stop",
                        usage=TokenUsage(input=17, output=5, cache_read=2),
                    ))
                else:
                    yield StreamChunk(text_delta="old A first chunk")
                # Reaching here means the old producer pulled more after B
                # cleared the engine flag, instead of closing its old stream.
                self.after_first_a_chunk = True
                if self.paused_first_chunk == "usage":
                    return
            text = ANSWER_A if request == FIRST else ANSWER_B
            yield StreamChunk(turn=AssistantTurn(
                text=text, finish_reason="stop",
                usage=TokenUsage(input=29, output=7, cache_read=3),
            ))
        finally:
            self.closed.append(request)


def make_engine(tmp_path, monkeypatch, client):
    monkeypatch.setattr("coworker.providers.router.build_provider_client",
                        lambda name, profile, secrets: client)
    ledger = usage.UsageLedger(tmp_path / "usage.sqlite3",
                               limits=usage.UsageLimits(), price_table={})
    router = ProviderRouter(secrets=None, default_provider="openai", usage_ledger=ledger)
    engine = TurnEngine(
        provider=router, registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path), model="stub-model",
    )
    engine.compaction_settings = lambda: {"enabled": False}
    engine.audit_context = {"session_id": SID, "agent": "cowork", "workspace": str(tmp_path)}
    return engine, ledger


async def collect(engine, request):
    return [event async for event in engine.run(request)]


async def finish_tasks(tasks):
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def wait_worker(future):
    try:
        await asyncio.wait_for(asyncio.wrap_future(future), WAIT)
    except asyncio.CancelledError:
        # Cancelling a queued producer is also a valid way to prevent dispatch.
        if not future.cancelled():
            raise


def assert_turns(engine, first_events, second_events, stopped_prefix):
    assert sum(e.type is EventType.INTERRUPTED for e in first_events) == 1
    assert not any(e.type in {EventType.ASSISTANT_MESSAGE, EventType.TOOL_FINISHED}
                   for e in first_events)
    assert sum(e.type is EventType.TURN_END for e in second_events) == 1
    assert not any(e.type in {EventType.INTERRUPTED, EventType.ERROR, EventType.TOOL_FINISHED}
                   for e in second_events)
    assert engine.messages[:len(stopped_prefix)] == stopped_prefix
    assert [m["content"] for m in engine.messages if m.get("role") == "user"] == [FIRST, SECOND]
    assert [m["content"] for m in engine.messages if m.get("role") == "assistant"] == [ANSWER_B]
    assert not any(m.get("role") == "tool" for m in engine.messages)
    assert ANSWER_A not in repr(second_events)
    assert "old A first chunk" not in repr(second_events)


def test_stopped_queued_request_stays_stopped_after_next_public_run(tmp_path, monkeypatch):
    client = ControlledStream()
    engine, ledger = make_engine(tmp_path, monkeypatch, client)
    release = threading.Event()

    async def scenario():
        loop = asyncio.get_running_loop()
        submitted, occupied = asyncio.Queue(), asyncio.Event()

        def occupy():
            loop.call_soon_threadsafe(occupied.set)
            assert release.wait(WAIT), "executor blocker timed out"

        tasks = []
        with ObservedExecutor(max_workers=1, submitted=submitted) as pool:
            loop.set_default_executor(pool)
            blocker = pool.submit(occupy)
            try:
                await asyncio.wait_for(occupied.wait(), WAIT)
                first = asyncio.create_task(collect(engine, FIRST))
                tasks.append(first)
                first_worker = await asyncio.wait_for(submitted.get(), WAIT)
                assert not first_worker.running() and not first_worker.done()
                engine.request_interrupt()
                first_events = await asyncio.wait_for(first, WAIT)
                stopped_prefix = deepcopy(engine.messages)
                # A has ended for the user; it must not be dispatched. A fix may
                # also cancel its queued future instead of letting it exit later.
                assert not first_worker.running()
                second = asyncio.create_task(collect(engine, SECOND))
                tasks.append(second)
                second_worker = await asyncio.wait_for(submitted.get(), WAIT)
                assert not second_worker.running() and not second_worker.done()
                assert client.calls == [] and not release.is_set()
                release.set()
                second_events = await asyncio.wait_for(second, WAIT)
                await wait_worker(first_worker)
                await wait_worker(second_worker)
                blocker.result(timeout=WAIT)
                return first_events, second_events, stopped_prefix
            finally:
                release.set()
                await finish_tasks(tasks)
        # The context manager explicitly joins all test-owned worker threads.

    first_events, second_events, prefix = asyncio.run(scenario())
    assert_turns(engine, first_events, second_events, prefix)
    assert [call["request"] for call in client.calls] == [SECOND]
    assert client.closed == [SECOND]
    rows = ledger.rows(session_id=SID)
    assert len(rows) == 1 and rows[0]["purpose"] == usage.PURPOSE_MAIN
    assert rows[0]["usage_known"] == 1 and rows[0]["outcome"] == "ok"
    assert (rows[0]["input_tokens"], rows[0]["output_tokens"], rows[0]["cache_read_tokens"]) == (29, 7, 3)


@pytest.mark.parametrize("paused_first_chunk", ["delta", "usage"])
def test_started_stream_stays_stopped_after_next_public_run(tmp_path, monkeypatch, paused_first_chunk):
    client = ControlledStream(paused_first_chunk=paused_first_chunk)
    engine, ledger = make_engine(tmp_path, monkeypatch, client)

    async def scenario():
        loop = asyncio.get_running_loop()
        client.loop, client.entered_a = loop, asyncio.Event()
        submitted, tasks = asyncio.Queue(), []
        with ObservedExecutor(max_workers=2, submitted=submitted) as pool:
            loop.set_default_executor(pool)
            try:
                first = asyncio.create_task(collect(engine, FIRST))
                tasks.append(first)
                first_worker = await asyncio.wait_for(submitted.get(), WAIT)
                await asyncio.wait_for(client.entered_a.wait(), WAIT)
                assert first_worker.running() and not first_worker.done()
                engine.request_interrupt()
                first_events = await asyncio.wait_for(first, WAIT)
                stopped_prefix = deepcopy(engine.messages)
                assert not first_worker.done() and not client.release_a.is_set()
                second = asyncio.create_task(collect(engine, SECOND))
                tasks.append(second)
                second_worker = await asyncio.wait_for(submitted.get(), WAIT)
                second_events = await asyncio.wait_for(second, WAIT)
                await wait_worker(second_worker)
                # The fresh request must finish while A is still blocked. Waiting
                # for an old provider before permitting B would not pass this test.
                assert [call["request"] for call in client.calls] == [FIRST, SECOND]
                assert not first_worker.done() and not client.release_a.is_set()
                client.release_a.set()
                await wait_worker(first_worker)
                return first_events, second_events, stopped_prefix
            finally:
                client.release_a.set()
                await finish_tasks(tasks)
        # Pool shutdown is explicit, on both success and assertion/timeout paths.

    first_events, second_events, prefix = asyncio.run(scenario())
    assert_turns(engine, first_events, second_events, prefix)
    assert not client.after_first_a_chunk
    assert sorted(client.closed) == sorted([FIRST, SECOND])
    rows = ledger.rows(session_id=SID)
    assert len(rows) == 2 and len({row["call_id"] for row in rows}) == 2
    assert all(row["purpose"] == usage.PURPOSE_MAIN for row in rows)
    current = [row for row in rows if row["input_tokens"] == 29]
    assert len(current) == 1 and current[0]["outcome"] == "ok"
    assert (current[0]["output_tokens"], current[0]["cache_read_tokens"], current[0]["usage_known"]) == (7, 3, 1)
    stopped = [row for row in rows if row["call_id"] != current[0]["call_id"]]
    assert len(stopped) == 1 and stopped[0]["outcome"] == "closed_early"
    if paused_first_chunk == "usage":
        assert (stopped[0]["input_tokens"], stopped[0]["output_tokens"],
                stopped[0]["cache_read_tokens"], stopped[0]["usage_known"]) == (17, 5, 2, 1)
    else:
        assert stopped[0]["usage_known"] == 0
        assert stopped[0]["input_tokens"] is None and stopped[0]["output_tokens"] is None
