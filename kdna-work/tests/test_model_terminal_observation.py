"""Terminal audit observations through real engine/adapter/router, offline only.

No model service, credentials, socket or backend is used. SDK replies and provider
streams are in-memory fixtures; the audit and usage stores live under tmp_path.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import threading
from types import SimpleNamespace as NS

from coworker.tools import schema as ai
import pytest

from coworker import usage
from coworker.audit import AuditStore
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import (
    AssistantTurn, ModelCapabilities, OpenAIProvider, ProviderClient,
    ProviderRouter, StreamChunk,
)
from coworker.providers.base import ProviderModelSource, TokenUsage
from coworker.tools import ToolRegistry


MODEL = "deepseek:deepseek-flash"
REPORTED = "synthetic-terminal-model"
TEXT = "SYNTHETIC_RESPONSE_BODY"
REASONING = "SYNTHETIC_REASONING_BODY"
ERROR = "SYNTHETIC_PROVIDER_ERROR_BODY"
WAIT = 5


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KDNWORK_USAGE_LEDGER", str(tmp_path / "fallback-usage.sqlite3"))
    monkeypatch.setenv("KDNWORK_USAGE_LIMIT_ENABLED", "0")
    monkeypatch.delenv("KDNWORK_USAGE_PRICING_FILE", raising=False)


class FakeSDK:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.chat = NS(completions=NS(create=self.create))

    def create(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        assert kwargs["stream"] is True
        assert self.replies, "Unexpected retry or continuation"
        return iter(self.replies.pop(0))


def sdk_chunk(*, text=None, reasoning=None, tool=None, finish=None, empty=False):
    return NS(
        model=REPORTED,
        choices=[] if empty else [NS(
            delta=NS(content=text, reasoning_content=reasoning,
                     tool_calls=[tool] if tool is not None else None),
            finish_reason=finish,
        )],
        usage=NS(prompt_tokens=23, completion_tokens=7) if empty else None,
    )


def make_engine(tmp_path, client, *, registry=None, sink=None):
    ledger = usage.UsageLedger(tmp_path / "usage.sqlite3",
                               limits=usage.UsageLimits(), price_table={})
    router = ProviderRouter(usage_ledger=ledger)
    # Bypass provider construction; no profile, environment key or vault lookup.
    router._clients["deepseek"] = client
    audit = AuditStore(tmp_path / "audit.sqlite3")
    seen = []

    def record(event):
        seen.append(deepcopy(event))
        audit.append(event)

    engine = TurnEngine(
        provider=router, registry=registry or ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=MODEL, audit_sink=sink or record,
    )
    engine.compaction_settings = lambda: {"enabled": False}
    engine.audit_context = {"session_id": "terminal-observation"}
    return engine, ledger, audit, seen


async def collect(engine, request):
    return [event async for event in engine.run(request)]


def terminal_events(seen):
    return [event for event in seen if event["stage"] == "model_response_source"]


def assert_persisted(audit, seen):
    stored = [json.loads(row[0]) for row in audit._conn.execute(
        "SELECT args FROM audit_events WHERE stage='model_response_source' ORDER BY id"
    )]
    assert stored == [event["arguments"] for event in terminal_events(seen)]
    encoded = json.dumps(stored)
    assert TEXT not in encoded and REASONING not in encoded and ERROR not in encoded
    for arguments in stored:
        assert set(arguments) == {"model_source", "terminal"}
        assert set(arguments["terminal"]) == {
            "finish_reason", "finish_reason_present", "terminal_turn_received",
            "structured_tool_count", "call_id",
        }


@pytest.mark.parametrize("finish", ["stop", None, "unknown_vendor_reason", "length"])
def test_sdk_reason_and_eof_are_observed_without_changing_completion(tmp_path, finish):
    sdk = FakeSDK([[sdk_chunk(text=TEXT, reasoning=REASONING),
                    sdk_chunk(finish=finish), sdk_chunk(empty=True)]])
    engine, ledger, audit, seen = make_engine(tmp_path, OpenAIProvider(client=sdk))
    try:
        events = asyncio.run(collect(engine, "Provide the answer."))
        assert len(sdk.calls) == 1
        row, = ledger.rows()
        assert row["outcome"] == "ok" and row["usage_known"] == 1
        if finish == "length":
            assert events[-1].type is EventType.ERROR
            assert events[-1].data["error_type"] == "OutputTokenLimit"
        else:
            assert events[-1].type is EventType.TURN_END
            assert events[-1].data["status"] == "completed"
            assert not any(event.type is EventType.ERROR for event in events)
        event, = terminal_events(seen)
        assert event["arguments"]["terminal"] == {
            "finish_reason": finish,
            "finish_reason_present": finish is not None,
            # The adapter emits a turn even when the SDK ends without a reason.
            "terminal_turn_received": True,
            "structured_tool_count": 0,
            "call_id": row["call_id"],
        }
        assistant = next(message for message in reversed(engine.messages)
                         if message.get("role") == "assistant")
        assert event["arguments"]["model_source"] == assistant["_model_source"]
        assert "terminal" not in assistant and "finish_reason" not in assistant
        assert all("terminal" not in message and "_model_source" not in message
                   for message in engine._outbound_messages())
        assert set(sdk.calls[0]) == {"model", "messages", "stream", "stream_options"}
        assert sdk.calls[0]["stream_options"] == {"include_usage": True}
        assert_persisted(audit, seen)
    finally:
        audit.close()


def test_fragmented_sdk_tools_are_counted_and_execute_before_the_next_response(tmp_path):
    (tmp_path / "note.txt").write_text("fixture note", encoding="utf-8")
    first = NS(index=0, id="tool-call-1",
               function=NS(name="read_file", arguments='{"pa'))
    rest = NS(index=0, id=None,
              function=NS(name=None, arguments='th":"note.txt"}'))
    sdk = FakeSDK([
        [sdk_chunk(text=TEXT), sdk_chunk(tool=first), sdk_chunk(tool=rest),
         sdk_chunk(finish="tool_calls"), sdk_chunk(empty=True)],
        [sdk_chunk(text="Read completed."), sdk_chunk(finish="stop"), sdk_chunk(empty=True)],
    ])
    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(tmp_path), allow_write=True))
    engine, ledger, audit, seen = make_engine(tmp_path, OpenAIProvider(client=sdk), registry=registry)
    try:
        events = asyncio.run(collect(engine, "Read note.txt and report its contents."))
        assert len(sdk.calls) == 2 and events[-1].type is EventType.TURN_END
        finished = [event for event in events if event.type is EventType.TOOL_FINISHED]
        assert len(finished) == 1 and finished[0].data["status"] == "ok"
        result, = [message for message in engine.messages if message.get("role") == "tool"]
        assert result["tool_call_id"] == "tool-call-1" and "fixture note" in result["content"]
        observed = terminal_events(seen)
        assert len(observed) == 2
        terminals = [event["arguments"]["terminal"] for event in observed]
        assert [item["finish_reason"] for item in terminals] == ["tool_calls", "stop"]
        assert [item["structured_tool_count"] for item in terminals] == [1, 0]
        assert all(item["finish_reason_present"] and item["terminal_turn_received"]
                   for item in terminals)
        rows = ledger.rows()
        assert len(rows) == 2 and all(row["outcome"] == "ok" for row in rows)
        assert [item["call_id"] for item in terminals] == [row["call_id"] for row in rows]
        assert terminals[0]["call_id"] != terminals[1]["call_id"]
        assert all("terminal" not in message and "_model_source" not in message
                   for message in sdk.calls[1]["messages"])
        assert_persisted(audit, seen)
    finally:
        audit.close()


class PlainProvider(ProviderClient):
    def __init__(self, *, finish=None, terminal=True, error=False):
        self.finish, self.terminal, self.error = finish, terminal, error
        self.calls = 0

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, **kwargs):
        raise AssertionError("Only stream should be called")

    def stream(self, **kwargs):
        self.calls += 1
        yield StreamChunk(text_delta=TEXT, reasoning_delta=REASONING)
        if self.error:
            raise RuntimeError(ERROR)
        if self.terminal:
            yield StreamChunk(turn=AssistantTurn(
                text=TEXT, reasoning=REASONING, finish_reason=self.finish,
                raw={"response": TEXT},
            ))


@pytest.mark.parametrize("finish,normalized,present", [
    (None, None, False), ("", None, True), ("stop", "stop", True),
    ("unknown_vendor_reason", "unknown_vendor_reason", True),
    ("a" * 64, "a" * 64, True), ("a" * 65, None, True),
    ("stop\n" + ERROR, None, True), ({"body": ERROR}, None, True),
    (42, None, True),
])
def test_codes_are_bounded_and_old_provider_without_metadata_still_completes(
    tmp_path, finish, normalized, present,
):
    client = PlainProvider(finish=finish)
    engine, ledger, audit, seen = make_engine(tmp_path, client)
    try:
        events = asyncio.run(collect(engine, "Answer once."))
        assert client.calls == 1 and events[-1].type is EventType.TURN_END
        assert events[-1].data["status"] == "completed"
        event, = terminal_events(seen)
        assert event["status"] == "unavailable" and event["arguments"]["model_source"] is None
        assert event["arguments"]["terminal"] == {
            "finish_reason": normalized, "finish_reason_present": present,
            "terminal_turn_received": True, "structured_tool_count": 0, "call_id": None,
        }
        assert len(ledger.rows()) == 1
        assert "_model_source" not in engine.messages[-1]
        assert_persisted(audit, seen)
    finally:
        audit.close()


@pytest.mark.parametrize("error", [False, True])
def test_missing_terminal_turn_is_unknown_before_partial_fallback(tmp_path, error):
    client = PlainProvider(terminal=False, error=error)
    engine, ledger, audit, seen = make_engine(tmp_path, client)
    try:
        events = asyncio.run(collect(engine, "Answer once."))
        assert client.calls == 1
        assert events[-1].type is (EventType.ERROR if error else EventType.TURN_END)
        event, = terminal_events(seen)
        assert event["arguments"]["terminal"] == {
            "finish_reason": None, "finish_reason_present": False,
            "terminal_turn_received": False, "structured_tool_count": None, "call_id": None,
        }
        assistant, = [message for message in engine.messages if message.get("role") == "assistant"]
        assert assistant["content"] == TEXT and assistant["reasoning"] == REASONING
        row, = ledger.rows()
        assert row["outcome"] == ("error" if error else "ok")
        assert_persisted(audit, seen)
    finally:
        audit.close()


def test_audit_sink_failure_cannot_trigger_error_or_another_provider_call(tmp_path):
    def reject(event):
        raise RuntimeError("Synthetic audit sink failure")
    client = PlainProvider(finish="stop")
    engine, _, audit, _ = make_engine(tmp_path, client, sink=reject)
    try:
        events = asyncio.run(collect(engine, "Answer once."))
        assert client.calls == 1 and events[-1].type is EventType.TURN_END
        assert events[-1].data["status"] == "completed"
        assert not any(event.type is EventType.ERROR for event in events)
    finally:
        audit.close()


class ControlledProvider(ProviderClient):
    def __init__(self, late_kind):
        self.late_kind = late_kind
        self.release = threading.Event()
        self.calls = []
        self.pulled_after_late_chunk = False

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, **kwargs):
        raise AssertionError("Only stream should be called")

    @staticmethod
    def terminal(text, input_tokens):
        return StreamChunk(turn=AssistantTurn(
            text=text, finish_reason="stop",
            usage=TokenUsage(input=input_tokens, output=7),
            model_source=ProviderModelSource(
                source="synthetic.model", status="reported", reported_models=(REPORTED,),
            ),
        ))

    def stream(self, *, messages, **kwargs):
        request = next(message["content"] for message in reversed(messages)
                       if message.get("role") == "user")
        self.calls.append(request)
        if request == "B":
            yield self.terminal("current B answer", 29)
            return
        assert request == "A"
        try:
            yield StreamChunk(text_delta="visible A partial")
            self.loop.call_soon_threadsafe(self.entered.set)
            assert self.release.wait(WAIT), "A release gate timed out"
            yield (self.terminal("late A answer", 17) if self.late_kind == "terminal"
                   else StreamChunk(text_delta="late A delta"))
            self.pulled_after_late_chunk = True
        finally:
            self.loop.call_soon_threadsafe(self.closed.set)


@pytest.mark.parametrize("late_kind", ["terminal", "delta"])
def test_stop_observation_is_immutable_when_old_response_arrives_after_new_turn(tmp_path, late_kind):
    client = ControlledProvider(late_kind)
    engine, ledger, audit, seen = make_engine(tmp_path, client)

    async def scenario():
        loop = asyncio.get_running_loop()
        client.loop, client.entered, client.closed = loop, asyncio.Event(), asyncio.Event()
        delivered = asyncio.Event()
        tasks = []

        async def collect_first():
            events = []
            async for event in engine.run("A"):
                events.append(event)
                if event.type is EventType.ASSISTANT_DELTA:
                    delivered.set()
            return events

        with ThreadPoolExecutor(max_workers=2) as pool:
            loop.set_default_executor(pool)
            try:
                first = asyncio.create_task(collect_first())
                tasks.append(first)
                await asyncio.wait_for(client.entered.wait(), WAIT)
                await asyncio.wait_for(delivered.wait(), WAIT)
                engine.request_interrupt()
                first_events = await asyncio.wait_for(first, WAIT)
                assert sum(event.type is EventType.INTERRUPTED for event in first_events) == 1
                before = deepcopy(terminal_events(seen))
                stopped, = before
                assert stopped["arguments"]["terminal"] == {
                    "finish_reason": None, "finish_reason_present": False,
                    "terminal_turn_received": False, "structured_tool_count": None, "call_id": None,
                }
                prefix = deepcopy(engine.messages)
                second = asyncio.create_task(collect(engine, "B"))
                tasks.append(second)
                second_events = await asyncio.wait_for(second, WAIT)
                assert second_events[-1].type is EventType.TURN_END
                assert not client.release.is_set() and not client.closed.is_set()
                assert engine.messages[:len(prefix)] == prefix
                assert engine.messages[-1]["content"] == "current B answer"
                after_b = deepcopy(terminal_events(seen))
                client.release.set()
                await asyncio.wait_for(client.closed.wait(), WAIT)
                return before, after_b
            finally:
                client.release.set()
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        # Pool exit joins both producers, including the old router's ledger write.

    try:
        before, after_b = asyncio.run(scenario())
        assert client.calls == ["A", "B"] and not client.pulled_after_late_chunk
        assert terminal_events(seen) == after_b and after_b[:1] == before
        assert len(after_b) == 2
        current = after_b[1]["arguments"]["terminal"]
        assert current["finish_reason"] == "stop" and current["terminal_turn_received"] is True
        assert current["structured_tool_count"] == 0
        rows = ledger.rows()
        assert len(rows) == 2 and len({row["call_id"] for row in rows}) == 2
        current_row, = [row for row in rows if row["input_tokens"] == 29]
        old_row, = [row for row in rows if row["call_id"] != current_row["call_id"]]
        assert current["call_id"] == current_row["call_id"]
        assert current_row["outcome"] == "ok" and old_row["outcome"] == "closed_early"
        assert old_row["usage_known"] == (1 if late_kind == "terminal" else 0)
        assert_persisted(audit, seen)
    finally:
        audit.close()
