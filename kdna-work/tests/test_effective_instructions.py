"""Current runtime rules reach the provider without rewriting historical evidence."""

import asyncio
from copy import deepcopy

import pytest

from coworker.compaction import CompactionState, SUMMARY_SYSTEM_PROMPT
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.tools import ToolRegistry


OLD = "OLD_RULE: report in English."
CURRENT = "CURRENT_RULE: the owner now requests Chinese."
USER = "Latest human correction: use the current rule."


class CaptureProvider(ProviderClient):
    def __init__(self, failures=()):
        self.calls = []
        self.summary_calls = []
        self.failures = list(failures)

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        if messages[0].get("content") == SUMMARY_SYSTEM_PROMPT:
            self.summary_calls.append(deepcopy(messages))
            return AssistantTurn(text="Earlier work was summarized.", finish_reason="stop")
        self.calls.append(deepcopy(messages))
        if self.failures:
            raise RuntimeError(self.failures.pop(0))
        return AssistantTurn(text="captured", finish_reason="stop")


def history():
    return [
        {"role": "system", "content": OLD},
        {"role": "user", "content": "Earlier request", "ts": 1.0},
        {"role": "assistant", "content": "Earlier answer", "ts": 2.0},
    ]


def make_engine(tmp_path, *, messages=None, instructions=CURRENT, provider=None):
    engine = TurnEngine(
        provider=provider or CaptureProvider(), registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path), model="offline-fixture",
        messages=messages, instructions=instructions,
    )
    engine.compaction_settings = lambda: {"enabled": False}
    return engine


def collect(engine, text=USER):
    async def run():
        return [event async for event in engine.run(text)]
    return asyncio.run(run())


@pytest.mark.parametrize("instructions", [None, "", CURRENT, " "])
@pytest.mark.parametrize("with_history", [False, True])
def test_current_instructions_and_empty_legacy_compatibility(tmp_path, instructions, with_history):
    original = history() if with_history else []
    snapshot = deepcopy(original)
    engine = make_engine(tmp_path, messages=original, instructions=instructions)
    before = deepcopy(engine.messages)
    collect(engine)
    outbound = engine.provider.calls[0]
    expected = instructions if (instructions or "").strip() else OLD if with_history else None
    systems = [m["content"] for m in outbound if m["role"] == "system"]
    assert systems == ([expected] if expected is not None else [])
    assert outbound[-1]["content"] == USER
    assert original == snapshot
    assert engine.messages[:len(before)] == before


def test_repeated_turns_preserve_current_rules_and_ephemeral_context(tmp_path):
    engine = make_engine(tmp_path, messages=history())
    engine.context_provider = lambda: "Live directory context"
    before = deepcopy(engine.messages)
    collect(engine)
    collect(engine, "Second human instruction")
    assert len(engine.provider.calls) == 2
    for outbound in engine.provider.calls:
        assert outbound[0]["content"] == CURRENT
        assert outbound[-1]["content"].count("<system-context>") == 1
    assert engine.messages[:len(before)] == before
    assert not any("<system-context>" in str(m.get("content")) for m in engine.messages)


@pytest.mark.parametrize("compacted", [False, True])
def test_imported_history_without_system_keeps_canonical_indexes(tmp_path, compacted):
    messages = history()[1:] + [
        {"role": "user", "content": "Tail request"},
        {"role": "assistant", "content": "Tail response"},
    ]
    snapshot = deepcopy(messages)
    engine = make_engine(tmp_path, messages=messages)
    assert engine.messages == snapshot
    if compacted:
        engine.compaction_state = CompactionState(
            boundary_index=2, summary_text="Old imported history", working_state="",
        )
    collect(engine)
    outbound = engine.provider.calls[0]
    assert outbound[0] == {"role": "system", "content": CURRENT}
    if compacted:
        assert outbound[2]["content"] == "Tail request"
        assert engine.compaction_state.boundary_index == 2
    else:
        assert outbound[1]["content"] == "Earlier request"
    assert outbound[-1]["content"] == USER
    assert messages == snapshot and engine.messages[:len(messages)] == snapshot


def test_current_rules_preserve_tool_pairs_and_provider_private_replay(tmp_path):
    messages = history() + [
        {"role": "assistant", "content": "", "reasoning": "display only", "ts": 3,
         "_gemini": {"thought_signature": "signed"}, "_tool_parse_errors": [],
         "_tool_incomplete": [], "tool_calls": [{"id": "call-1", "type": "function",
         "function": {"name": "read_file", "arguments": '{"path":"notes.txt"}'}}]},
        {"role": "tool", "tool_call_id": "call-1", "content": "read evidence", "ts": 4},
    ]
    engine = make_engine(tmp_path, messages=messages)
    snapshot = deepcopy(messages)
    collect(engine, [{"type": "text", "text": USER}])
    outbound = engine.provider.calls[0]
    assert outbound[0]["content"] == CURRENT
    call = next(m for m in outbound if m.get("tool_calls"))
    assert call["tool_calls"] == messages[-2]["tool_calls"]
    assert call["_gemini"] == {"thought_signature": "signed"}
    assert all(k not in call for k in ("reasoning", "ts", "_tool_parse_errors", "_tool_incomplete"))
    assert next(m for m in outbound if m["role"] == "tool")["content"] == "read evidence"
    assert outbound[-1]["content"] == [{"type": "text", "text": USER}]
    assert messages == snapshot and engine.messages[:len(messages)] == snapshot


def test_retry_after_provider_error_keeps_current_rules(tmp_path):
    provider = CaptureProvider(["provider unavailable"])
    engine = make_engine(tmp_path, messages=history(), provider=provider)
    assert any(e.type == EventType.ERROR for e in collect(engine))

    async def retry():
        return [event async for event in engine.retry()]

    asyncio.run(retry())
    assert len(provider.calls) == 2
    assert all(call[0]["content"] == CURRENT for call in provider.calls)
    assert all(call[-1]["content"] == USER for call in provider.calls)


def test_context_overflow_compaction_retry_keeps_current_rules(tmp_path):
    provider = CaptureProvider(["maximum context length exceeded"])
    messages = history() + [
        {"role": "user", "content": "Prior follow-up"},
        {"role": "assistant", "content": "Prior continuation"},
    ]
    engine = make_engine(tmp_path, messages=messages, provider=provider)
    snapshot = deepcopy(messages)
    events = collect(engine)
    assert any(e.type == EventType.COMPACTED for e in events)
    assert not any(e.type == EventType.ERROR for e in events)
    assert len(provider.calls) == 2
    assert all(call[0]["content"] == CURRENT for call in provider.calls)
    assert provider.calls[-1][-1]["content"] == USER
    assert engine.messages[:len(messages)] == snapshot


def test_compaction_summary_keeps_its_own_instructions_not_old_task_rules(tmp_path):
    engine = make_engine(tmp_path, messages=history() + [
        {"role": "user", "content": "Recent request"},
        {"role": "assistant", "content": "Recent response"},
    ])
    engine.compaction_settings = lambda: {"cap_tokens": 10, "threshold_pct": 0.8}
    asyncio.run(engine._compact_now())
    assert engine.provider.summary_calls
    for call in engine.provider.summary_calls:
        assert call[0] == {"role": "system", "content": SUMMARY_SYSTEM_PROMPT}
        assert OLD not in str(call)
    assert engine._outbound_messages()[0]["content"] == CURRENT
