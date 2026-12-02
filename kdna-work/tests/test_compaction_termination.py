"""Summary termination policy with scripted providers and isolated local storage."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from coworker import compaction, usage
from coworker.conversations import ConversationStore
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter
from coworker.providers.base import TokenUsage
from coworker.sessions import SessionRecord
from coworker.tools import ToolRegistry
from coworker.tools.ask import answer_result, question_item_fields


PARTIAL = "## Decisions\nConfirmed schedule; remaining phone notes /"
COMPLETE = "## Decisions\nConfirmed schedule. Two decisions remain unresolved."
OLD_SUMMARY = "Earlier confirmed scope; keep the original materials."
SID = "summary-termination"


class ScriptedSummarizer(ProviderClient):
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append({"model": model, "messages": deepcopy(messages),
                           "tools": tools, "settings": dict(settings)})
        if not self.responses:
            raise AssertionError("unexpected extra summarizer call")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def capabilities(self, model):
        return ModelCapabilities()


def _turn(reason, text=COMPLETE):
    return AssistantTurn(
        text=text, finish_reason=reason,
        usage=TokenUsage(input=100, output=compaction.SUMMARY_MAX_TOKENS,
                         cache_read=5, cache_write=0),
    )


def _history():
    messages = [{"role": "system", "content": "Preserve confirmed facts and uncertainty."}]
    for index in range(8):
        messages.extend([
            {"role": "user", "content": f"request {index}"},
            {"role": "assistant", "content": f"answer {index} " + "x" * 1500},
        ])
    return messages


def _prior():
    state = compaction.CompactionState(
        boundary_index=3, summary_text=OLD_SUMMARY, working_state="",
        user_messages=["request 0"], created_at=1.0, model_used="stub-model",
    )
    # Simulate a saved prior accepted summary without requiring a new constructor
    # parameter, so the same tests can run against the unchanged baseline.
    return compaction.CompactionState.from_dict({**state.as_dict(), "summary_finish_reason": "stop"})


def _engine(tmp_path, provider, prior=None):
    engine = TurnEngine(
        provider=provider, registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="stub-model", messages=_history(),
    )
    engine.compaction_settings = lambda: {
        "cap_tokens": 400, "threshold_pct": 0.8, "context_window": 100_000,
    }
    engine.compaction_state = prior
    engine.audit_context = {"session_id": SID, "agent": "cowork", "workspace": str(tmp_path)}
    return engine


def _metered(tmp_path, monkeypatch, responses):
    client = ScriptedSummarizer(responses)
    monkeypatch.setattr("coworker.providers.router.build_provider_client",
                        lambda name, profile, secrets: client)
    ledger = usage.UsageLedger(tmp_path / "usage.sqlite3", limits=usage.UsageLimits(), price_table={})
    router = ProviderRouter(secrets=None, default_provider="openai", usage_ledger=ledger)
    return client, router, ledger


def _assert_two_known_calls(ledger):
    rows = ledger.rows(session_id=SID, purpose=usage.PURPOSE_COMPACTION)
    assert len(rows) == 2
    assert len({row["call_id"] for row in rows}) == 2
    assert all(row["call_id"] for row in rows)
    assert [row["output_tokens"] for row in rows] == [compaction.SUMMARY_MAX_TOKENS] * 2
    assert all(row["usage_known"] == 1 and row["input_tokens"] == 100 for row in rows)
    assert all(row["cache_read_tokens"] == 5 and row["cache_write_tokens"] == 0 for row in rows)
    # Provider calls returned successfully; validation must not erase their measured usage.
    assert all(row["outcome"] == "ok" and row["cost_usd"] is None for row in rows)
    assert ledger.totals(session_id=SID)["by_purpose"] == {usage.PURPOSE_COMPACTION: 2}


def test_nonempty_length_summary_is_rejected():
    provider = ScriptedSummarizer([_turn("length", PARTIAL)])
    with pytest.raises(RuntimeError, match="output limit"):
        compaction.summarize_span(provider, "stub-model", _history())
    assert len(provider.calls) == 1


def test_stop_at_same_token_ceiling_is_valid():
    provider = ScriptedSummarizer([_turn("stop")])
    assert compaction.summarize_span(provider, "stub-model", _history()) == COMPLETE
    assert provider.calls[0]["tools"] is None
    assert provider.calls[0]["settings"] == {"max_tokens": compaction.SUMMARY_MAX_TOKENS}


@pytest.mark.parametrize("response", [_turn(None), SimpleNamespace(text=COMPLETE)])
def test_unknown_or_missing_finish_reason_stays_compatible(response):
    provider = ScriptedSummarizer([response])
    state = compaction.build_state(_history(), provider=provider, model="stub-model", keep_tokens=100)
    assert state is not None and state.summary_text == COMPLETE and not state.trimmed
    assert state.as_dict()["summary_finish_reason"] is None
    restored = compaction.CompactionState.from_dict(state.as_dict())
    assert restored is not None and restored.as_dict()["summary_finish_reason"] is None


def test_legacy_checkpoint_keeps_unknown_termination_without_changing_content():
    legacy = _prior().as_dict()
    legacy.pop("summary_finish_reason", None)
    before = deepcopy(legacy)
    state = compaction.CompactionState.from_dict(legacy)
    assert legacy == before
    assert state is not None and state.summary_text == OLD_SUMMARY
    assert state.as_dict()["summary_finish_reason"] is None


@pytest.mark.parametrize("reason", ["stop", "custom_stop", "x" * 65, "provider body\ntext", {"raw": "text"}])
def test_saved_finish_reason_is_bounded_metadata(reason):
    provider = ScriptedSummarizer([_turn(reason)])
    state = compaction.build_state(_history(), provider=provider, model="stub-model", keep_tokens=100)
    expected = reason if reason in ("stop", "custom_stop") else None
    assert state is not None and state.as_dict()["summary_finish_reason"] == expected
    restored = compaction.CompactionState.from_dict({**state.as_dict(), "summary_finish_reason": reason})
    assert restored is not None and restored.as_dict()["summary_finish_reason"] == expected


def test_failed_build_does_not_advance_or_mutate_prior_or_canonical_history():
    messages, prior = _history(), _prior()
    original, checkpoint = deepcopy(messages), deepcopy(prior.as_dict())
    provider = ScriptedSummarizer([_turn("length", PARTIAL)])
    with pytest.raises(RuntimeError, match="output limit"):
        compaction.build_state(messages, provider=provider, model="stub-model", keep_tokens=100, prior=prior)
    assert messages == original
    assert prior.as_dict() == checkpoint
    assert len(provider.calls) == 1


def test_length_then_stop_retries_once_persists_reason_and_meters_both(tmp_path, monkeypatch):
    client, router, ledger = _metered(tmp_path, monkeypatch, [_turn("length", PARTIAL), _turn("stop")])
    prior = _prior()
    engine = _engine(tmp_path, router, prior)
    original, checkpoint = deepcopy(engine.messages), deepcopy(prior.as_dict())
    observed = []
    engine.compaction_observer = lambda state: observed.append(state.as_dict())

    notice = asyncio.run(engine._compact_now())

    assert len(client.calls) == 2
    state = engine.compaction_state
    assert state is not None and state is not prior and not state.trimmed
    assert state.summary_text == COMPLETE and PARTIAL not in state.summary_text
    assert state.boundary_index > prior.boundary_index
    assert state.as_dict()["summary_finish_reason"] == "stop"
    assert observed == [state.as_dict()]
    assert "summarized" in notice
    assert engine.messages == original and prior.as_dict() == checkpoint
    assert all(OLD_SUMMARY in call["messages"][1]["content"] for call in client.calls)
    _assert_two_known_calls(ledger)

    store = ConversationStore(tmp_path / "sessions")
    try:
        store.save(SessionRecord(SID, str(tmp_path), "stub-model", "interactive",
                                 messages=engine.messages, compaction=state.as_dict()))
    finally:
        store.close()
    reopened = ConversationStore(tmp_path / "sessions")
    try:
        record = reopened.load(SID)
        assert record is not None and record.messages == original
        assert record.compaction["summary_finish_reason"] == "stop"
        restored = compaction.CompactionState.from_dict(record.compaction)
        assert restored is not None and restored.as_dict() == state.as_dict()
    finally:
        reopened.close()


def test_two_length_responses_honestly_trim_keep_prior_and_meter_both(tmp_path, monkeypatch):
    client, router, ledger = _metered(tmp_path, monkeypatch, [_turn("length", PARTIAL), _turn("length", PARTIAL)])
    prior = _prior()
    engine = _engine(tmp_path, router, prior)
    original, checkpoint = deepcopy(engine.messages), deepcopy(prior.as_dict())
    observed = []
    engine.compaction_observer = lambda state: observed.append(state.as_dict())

    notice = asyncio.run(engine._compact_now())

    assert len(client.calls) == 2
    state = engine.compaction_state
    assert state is not None and state.trimmed
    assert state.summary_text.startswith(OLD_SUMMARY)
    assert "no summary is available" in state.summary_text and PARTIAL not in state.summary_text
    assert state.as_dict()["summary_finish_reason"] is None
    assert observed == [state.as_dict()]
    assert "summary unavailable" in notice and "summarized" not in notice
    assert engine.messages == original and prior.as_dict() == checkpoint
    _assert_two_known_calls(ledger)


@pytest.mark.parametrize("use_gui_option", [True, False], ids=["chinese_gui", "legacy_english"])
def test_attended_retry_uses_actual_question_answer_contract(tmp_path, use_gui_option):
    provider = ScriptedSummarizer([RuntimeError("temporary"), RuntimeError("temporary"), _turn("stop")])
    engine = _engine(tmp_path, provider)
    engine.is_attended = lambda: True
    asked = []

    async def asker(args, tool_call_id=None):
        asked.append(deepcopy(args))
        fields = question_item_fields(args)
        assert fields is not None
        label = fields["options"][0] if use_gui_option else "Retry"
        return answer_result(fields["questions"], label)

    engine.question_asker = asker
    notice = asyncio.run(engine._compact_now())

    assert len(asked) == 1 and asked[0]["options"] == ["再试一次", "删掉最早的 10%"]
    assert len(provider.calls) == 3  # two automatic attempts, then one explicitly chosen retry
    assert engine.compaction_state is not None and not engine.compaction_state.trimmed
    assert engine.compaction_state.summary_text == COMPLETE
    assert "summarized" in notice


@pytest.mark.parametrize("answer", [None, "", "interrupted by user", "unknown"])
def test_attended_unresolved_answers_do_not_authorize_trim(tmp_path, answer):
    provider = ScriptedSummarizer([RuntimeError("temporary"), RuntimeError("temporary"), _turn("stop")])
    engine = _engine(tmp_path, provider)
    engine.is_attended = lambda: True
    asked = []

    async def asker(args, tool_call_id=None):
        asked.append(args)
        return None if answer is None else answer_result([], answer)

    engine.question_asker = asker
    notice = asyncio.run(engine._compact_now())

    assert len(asked) == 1 and len(provider.calls) == 2
    assert engine.compaction_state is None and notice is None


@pytest.mark.parametrize("answer", ["删掉最早的 10%", "Trim"])
def test_attended_explicit_trim_does_not_add_calls(tmp_path, answer):
    provider = ScriptedSummarizer([RuntimeError("temporary"), RuntimeError("temporary")])
    engine = _engine(tmp_path, provider)
    engine.is_attended = lambda: True

    async def asker(args, tool_call_id=None):
        return answer_result([], answer)

    engine.question_asker = asker
    notice = asyncio.run(engine._compact_now())

    assert len(provider.calls) == 2
    assert engine.compaction_state is not None and engine.compaction_state.trimmed
    assert "summary unavailable" in notice
