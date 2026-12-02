"""Malformed provider arguments never reach tools or interactive dispatch."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from coworker.engine import TurnEngine, _assistant_message
from coworker.events import EventType
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.providers.openai_provider import OpenAIProvider
from coworker.providers.openai_responses import OpenAIResponsesProvider
from coworker.tools import ToolRegistry


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path, arguments, *, finish="tool_calls", raw_field=False, extras=None):
    executed = []
    audits = []
    checkpoints = []

    def write_file(**kwargs):
        executed.append(kwargs)
        return "written"

    registry = ToolRegistry()
    registry.register(write_file, schema={
        "type": "function",
        "function": {"name": "write_file", "parameters": {
            "type": "object",
            "properties": {"_raw" if raw_field else "content": {"type": "string"}},
        }},
    })
    engine = TurnEngine(
        provider=ScriptedProvider([
            AssistantTurn(tool_calls=[ToolCall("bad", "write_file", arguments)],
                          finish_reason=finish, extras=extras or {}),
            AssistantTurn(text="recovered"),
        ]),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        audit_sink=audits.append,
        checkpoint_callback=lambda: checkpoints.append(True),
    )
    return engine, executed, audits, checkpoints


def _run(engine):
    async def collect():
        return [event async for event in engine.run("produce a file")]
    return asyncio.run(collect())


@pytest.mark.parametrize("arguments", [{"_raw": '{"content":'}, [], [1], "bad", 7, None, False])
def test_malformed_arguments_do_not_execute_or_checkpoint(tmp_path, arguments):
    engine, executed, audits, checkpoints = _engine(tmp_path, arguments)
    events = _run(engine)
    assert executed == []
    assert checkpoints == []
    assert not any(e.type == EventType.TOOL_STARTED for e in events)
    result = next(m for m in engine.messages if m["role"] == "tool")
    body = json.loads(result["content"])
    assert result["tool_call_id"] == "bad"
    assert body["error"] == "tool call not executed"
    assert "JSON object" in body["reason"]
    assert any(a.get("status") == "error" for a in audits)
    assert events[-1].data["status"] == "completed"
    assert engine.messages[-1]["content"] == "recovered"


def test_truncation_has_actionable_feedback_and_bounded_history(tmp_path):
    raw = '{"content":"' + "x" * 5000
    extras = {"_openai": {"items": [{"type": "function_call", "call_id": "bad",
        "name": "write_file", "arguments": raw}]}}
    engine, executed, _, _ = _engine(tmp_path, {"_raw": raw}, finish="length", extras=extras)
    _run(engine)
    assert executed == []
    assistant = next(m for m in engine.messages if m["role"] == "assistant")
    assert len(json.dumps(assistant)) < 1500
    body = json.loads(next(m for m in engine.messages if m["role"] == "tool")["content"])
    assert "output-token limit" in body["reason"]
    assert "smaller" in body["reason"]


def test_declared_raw_field_is_not_a_provider_error(tmp_path):
    value = "x" * 5000
    engine, executed, _, checkpoints = _engine(tmp_path, {"_raw": value}, raw_field=True)
    _run(engine)
    assert executed == [{"_raw": value}]
    assert checkpoints == [True]


def test_non_object_is_rejected_even_when_tool_declares_raw(tmp_path):
    engine, executed, _, _ = _engine(tmp_path, "x" * 5000, raw_field=True)
    _run(engine)
    assert executed == []


def test_malformed_interactive_call_never_reaches_callback(tmp_path):
    engine, _, _, _ = _engine(tmp_path, {})
    engine.provider.turns[0].tool_calls = [ToolCall("bad", "ask_user", {"_raw": "bad"})]
    asked = []
    async def ask(arguments):
        asked.append(arguments)
        return {"answer": "yes"}
    engine.question_asker = ask
    _run(engine)
    assert asked == []


def test_mixed_calls_reject_only_malformed_call(tmp_path):
    engine, executed, _, _ = _engine(tmp_path, {"_raw": "bad"})
    engine.provider.turns[0].tool_calls.append(ToolCall("good", "write_file", {"content": "ok"}))
    _run(engine)
    assert executed == [{"content": "ok"}]
    assert {m["tool_call_id"] for m in engine.messages if m["role"] == "tool"} == {"bad", "good"}


def test_sidecar_sanitation_keeps_valid_calls_and_reasoning(tmp_path):
    raw = "x" * 5000
    reasoning = {"type": "reasoning", "id": "rs", "encrypted_content": "private-blob"}
    valid = {"type": "function_call", "id": "fc_good", "call_id": "good",
             "name": "write_file", "arguments": '{"content":"ok"}'}
    extras = {"_openai": {"items": [reasoning, valid,
        {"type": "function_call", "call_id": "bad", "name": "write_file", "arguments": raw}]}}
    engine, executed, _, _ = _engine(tmp_path, {"_raw": raw}, extras=extras)
    engine.provider.turns[0].tool_calls.append(ToolCall("good", "write_file", {"content": "ok"}))
    _run(engine)
    assert executed == [{"content": "ok"}]
    assistant = next(m for m in engine.messages if m["role"] == "assistant")
    items = assistant["_openai"]["items"]
    assert items[:2] == [reasoning, valid]
    assert len(items[2]["arguments"]) < 300
    assert extras["_openai"]["items"][2]["arguments"] == raw


def _sdk_turn(kind, raw_arguments, schemas, *, finish="tool_calls", item_status=None):
    if kind.startswith("responses"):
        item = {"type": "function_call", "call_id": "bad", "name": "write_file",
                "arguments": raw_arguments}
        if item_status is not None:
            item["status"] = item_status
        response = SimpleNamespace(output=[item],
            status="incomplete" if finish == "length" else "completed",
            incomplete_details={"reason": "max_output_tokens"} if finish == "length" else None)
        events = [SimpleNamespace(type="response.incomplete" if finish == "length"
                                  else "response.completed", response=response)]
        fake = SimpleNamespace(responses=SimpleNamespace(
            create=lambda **kw: iter(events) if kw.get("stream") else response))
        provider = OpenAIResponsesProvider(client=fake)
    else:
        call = SimpleNamespace(id="bad", index=0,
            function=SimpleNamespace(name="write_file", arguments=raw_arguments))
        text = (json.dumps({"name": "write_file", "arguments": raw_arguments})
                if kind == "salvage" else None)
        message = SimpleNamespace(content=text, tool_calls=[] if text else [call])
        choice = SimpleNamespace(message=message, delta=message, finish_reason=finish)
        response = SimpleNamespace(choices=[choice], usage=None)
        fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kw: iter([response]) if kw.get("stream") else response)))
        provider = OpenAIProvider(client=fake)
    if kind.endswith("stream"):
        return list(provider.stream(model="fake", messages=[], tools=schemas))[-1].turn
    return provider.complete(model="fake", messages=[], tools=schemas)


@pytest.mark.parametrize("kind", ["compat_complete", "compat_stream", "responses_complete", "responses_stream", "salvage"])
@pytest.mark.parametrize("raw", [None, ""])
def test_truncated_call_without_arguments_never_executes(tmp_path, kind, raw):
    engine, executed, _, checkpoints = _engine(tmp_path, {})
    turn = _sdk_turn(kind, raw, engine.registry.schemas(), finish="length")
    engine.provider.turns[0] = turn
    _run(engine)
    assert executed == [] and checkpoints == []
    result = json.loads(next(m["content"] for m in engine.messages if m["role"] == "tool"))
    assert "not finish" in result["reason"]
    assert "did not parse" not in result["reason"]


@pytest.mark.parametrize("kind", ["responses_complete", "responses_stream"])
@pytest.mark.parametrize("finish", ["tool_calls", "length"])
def test_explicitly_incomplete_item_cannot_execute_even_valid_json(tmp_path, kind, finish):
    engine, executed, _, checkpoints = _engine(tmp_path, {})
    turn = _sdk_turn(kind, "{}", engine.registry.schemas(), finish=finish, item_status="incomplete")
    engine.provider.turns[0] = turn
    _run(engine)
    assert executed == [] and checkpoints == []
    result = json.loads(next(m["content"] for m in engine.messages if m["role"] == "tool"))
    assert "not finish" in result["reason"]
    assert "JSON object" not in result["reason"]


@pytest.mark.parametrize("kind", ["compat_complete", "compat_stream", "responses_complete", "responses_stream", "salvage"])
@pytest.mark.parametrize("raw,finish", [(None, "tool_calls"), ("", "tool_calls"), ("{}", "tool_calls"), ("{}", "length")])
def test_completed_empty_arguments_remain_compatible(tmp_path, kind, raw, finish):
    engine, executed, _, checkpoints = _engine(tmp_path, {})
    turn = _sdk_turn(kind, raw, engine.registry.schemas(), finish=finish, item_status="completed")
    engine.provider.turns[0] = turn
    _run(engine)
    assert executed == [{}] and checkpoints == [True]


@pytest.mark.parametrize("kind,raw,item_status", [
    ("compat_complete", None, None), ("compat_stream", None, None),
    ("responses_complete", None, None), ("responses_stream", None, None),
    ("responses_complete", "{}", "incomplete"), ("responses_stream", "{}", "incomplete"),
])
def test_incomplete_marker_survives_store_resume_without_blocking_complete_peer(tmp_path, kind, raw, item_status):
    from coworker.conversations import ConversationStore
    from coworker.sessions import SessionRecord

    engine, executed, _, checkpoints = _engine(tmp_path, {})
    turn = _sdk_turn(kind, raw, engine.registry.schemas(), finish="length", item_status=item_status)
    turn.tool_calls.append(ToolCall("good", "write_file", {}))
    store = ConversationStore(tmp_path / "store")
    try:
        store.save(SessionRecord("incomplete", str(tmp_path), "fake", "interactive",
                                 messages=[_assistant_message(turn)]))
        engine.messages = store.load("incomplete").messages
    finally:
        store.close()
    engine.provider.turns = [AssistantTurn(text="recovered")]
    async def collect():
        return [event async for event in engine.resume()]
    asyncio.run(collect())
    assert executed == [{}] and checkpoints == [True]
    assert [m["tool_call_id"] for m in engine.messages if m["role"] == "tool"] == ["bad", "good"]
    assert all("_tool_incomplete" not in m for m in engine._outbound_messages())


@pytest.mark.parametrize("kind", ["compat_complete", "compat_stream", "responses_complete", "responses_stream", "salvage"])
def test_real_parser_error_cannot_execute_a_declared_raw_parameter(tmp_path, kind):
    engine, executed, _, _ = _engine(tmp_path, {}, raw_field=True)
    turn = _sdk_turn(kind, '{"_raw":', engine.registry.schemas())
    engine.provider.turns[0] = turn
    _run(engine)
    assert executed == []
    assert turn.tool_calls[0].parse_error is True


@pytest.mark.parametrize("kind", ["compat_complete", "compat_stream", "responses_complete", "responses_stream", "salvage"])
def test_real_parser_accepts_a_valid_declared_raw_parameter(tmp_path, kind):
    engine, executed, _, _ = _engine(tmp_path, {}, raw_field=True)
    turn = _sdk_turn(kind, '{"_raw":"legitimate"}', engine.registry.schemas())
    engine.provider.turns[0] = turn
    _run(engine)
    assert executed == [{"_raw": "legitimate"}]


def test_parser_error_survives_serialization_and_resume(tmp_path):
    engine, executed, _, checkpoints = _engine(tmp_path, {}, raw_field=True)
    turn = _sdk_turn("responses_complete", '{"_raw":', engine.registry.schemas())
    engine.messages = json.loads(json.dumps([_assistant_message(turn)]))
    engine.provider.turns = [AssistantTurn(text="recovered")]
    async def collect():
        return [event async for event in engine.resume()]
    asyncio.run(collect())
    assert executed == [] and checkpoints == []
    assert any(m["role"] == "tool" for m in engine.messages)
    assert all("_tool_parse_errors" not in m for m in engine._outbound_messages())


@pytest.mark.parametrize("raw_field", [False, True])
def test_legacy_invalid_json_cannot_resume_as_empty_arguments(tmp_path, raw_field):
    engine, executed, _, checkpoints = _engine(tmp_path, {}, raw_field=raw_field)
    engine.messages = [{"role": "assistant", "content": "", "tool_calls": [{
        "id": "legacy-bad", "type": "function", "function": {
            "name": "write_file", "arguments": '{"content":',
        },
    }]}]
    engine.provider.turns = [AssistantTurn(text="recovered")]
    async def collect():
        return [event async for event in engine.resume()]
    asyncio.run(collect())
    assert executed == [] and checkpoints == []
    result = next(m for m in engine.messages if m["role"] == "tool")
    assert result["tool_call_id"] == "legacy-bad"
    assert json.loads(result["content"])["error"] == "tool call not executed"


@pytest.mark.parametrize("arguments", [{"content": "ok"}, '{"content":"ok"}'])
def test_legacy_object_and_json_string_arguments_resume_unchanged(tmp_path, arguments):
    engine, executed, _, checkpoints = _engine(tmp_path, {})
    engine.messages = [{"role": "assistant", "content": "", "tool_calls": [{
        "id": "legacy-good", "type": "function", "function": {
            "name": "write_file", "arguments": arguments,
        },
    }]}]
    engine.provider.turns = [AssistantTurn(text="recovered")]
    async def collect():
        return [event async for event in engine.resume()]
    asyncio.run(collect())
    assert executed == [{"content": "ok"}] and checkpoints == [True]


@pytest.mark.parametrize("terminal", [None, "response.failed"])
def test_incomplete_responses_stream_keeps_partial_but_never_completes_or_executes(tmp_path, terminal):
    engine, executed, _, checkpoints = _engine(tmp_path, {})
    events = [SimpleNamespace(type="response.output_text.delta", delta="partial work"),
              SimpleNamespace(type="response.output_item.done", item={"type": "function_call",
                  "call_id": "a", "name": "write_file", "arguments": '{"content":"unsafe"}'})]
    if terminal:
        events.append(SimpleNamespace(type=terminal, response=SimpleNamespace(status="failed", output=[])))
    fake = SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: iter(events)))
    engine.provider = OpenAIResponsesProvider(client=fake)
    output = _run(engine)
    assert executed == [] and checkpoints == []
    assert any(m.get("content") == "partial work" for m in engine.messages)
    assert any(m.get("kind") == "error" for m in engine.messages)
    assert any(e.type == EventType.ERROR for e in output)
    assert not any(e.type == EventType.TURN_END and e.data.get("status") == "completed" for e in output)
