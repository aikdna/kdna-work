"""Bounded summary retry, host context checks and safe diagnostics; no network."""

import asyncio
from copy import deepcopy
from contextlib import closing
import json
from types import SimpleNamespace

import pytest

from coworker import compaction, usage
from coworker.audit import AuditStore
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter
from coworker.providers.base import TokenUsage
from coworker.tools import ToolRegistry


BASE = 3000
EXPANDED = 2 * BASE
SID = "summary-retry-budget"
PARTIAL = "Confirmed old scope; phone notes /"
COMPLETE = "Confirmed old scope. Phone notes remain unresolved."


class Scripted(ProviderClient):
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.after_call = None

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append({"messages": deepcopy(messages), "tools": tools, "settings": dict(settings)})
        assert self.responses, "unexpected extra summarizer call"
        response = self.responses.pop(0)
        if self.after_call:
            self.after_call()
        if isinstance(response, Exception):
            raise response
        return response

    def capabilities(self, model):
        return ModelCapabilities()


def _turn(reason, text=COMPLETE, output=BASE):
    return AssistantTurn(text=text, finish_reason=reason,
                         usage=TokenUsage(input=100, output=output, cache_read=5, cache_write=0))


def _history():
    result = [{"role": "system", "content": "Preserve prior decisions and uncertainty."}]
    for index in range(36):
        result.extend([{"role": "user", "content": f"request {index}"},
                       {"role": "assistant", "content": f"answer {index} " + "x" * 4000,
                        "_display": {"private": "display only"}}])
    return result


def _engine(tmp_path, provider, *, window=200_000):
    engine = TurnEngine(provider=provider, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model="stub-model", messages=_history())
    engine.compaction_settings = lambda: {
        "context_window": window, "cap_tokens": 100_000, "threshold_pct": 0.8,
    }
    engine.compaction_state = compaction.CompactionState(
        boundary_index=3, summary_text="Keep the original scope.", working_state="",
        user_messages=["request 0"], created_at=1.0, model_used="stub-model",
    )
    engine.audit_context = {"session_id": SID}
    engine.is_attended = lambda: True
    engine.questions = []

    async def cancel_prompt(args, tool_call_id=None):
        engine.questions.append(args)
        return None

    engine.question_asker = cancel_prompt
    return engine


def _limits(client):
    return [call["settings"].get("max_tokens") for call in client.calls]


def _audit_rows(audit):
    return list(reversed([row for row in audit.list(session_id=SID)
                          if row["stage"] == "compaction_summary"]))


def _facts(audit):
    return [row["args"]["summary_attempt"] for row in _audit_rows(audit)]


def test_length_retry_has_one_extra_baseline_allocation_reserve_and_known_usage(tmp_path, monkeypatch):
    client = Scripted([_turn("length", PARTIAL), _turn("stop", output=EXPANDED)])
    monkeypatch.setattr("coworker.providers.router.build_provider_client", lambda *args: client)
    ledger = usage.UsageLedger(tmp_path / "usage.sqlite3", limits=usage.UsageLimits(), price_table={})
    router = ProviderRouter(secrets=None, default_provider="openai", usage_ledger=ledger)
    engine = _engine(tmp_path, router)
    prior, canonical = engine.compaction_state, deepcopy(engine.messages)
    checkpoint = deepcopy(prior.as_dict())
    observed = []
    engine.compaction_observer = lambda state: observed.append(state.as_dict())
    with closing(AuditStore(tmp_path / "audit.sqlite3")) as audit:
        engine.audit_sink = audit.append
        notice = asyncio.run(engine._compact_now())
        rows, facts = _audit_rows(audit), _facts(audit)

    assert _limits(client) == [BASE, EXPANDED]
    assert len(observed) == 1 and "summarized" in notice
    assert engine.compaction_state.summary_text == COMPLETE
    assert engine.compaction_state.summary_finish_reason == "stop"
    assert not engine.compaction_state.trimmed and engine.questions == []
    assert prior.as_dict() == checkpoint and engine.messages == canonical
    assert [row["status"] for row in rows] == ["failed", "generated"]
    assert [fact["finish_reason"] for fact in facts] == ["length", "stop"]
    assert facts[0]["reason_code"] == "output_limit"
    assert [fact["output_limit"] for fact in facts] == [BASE, EXPANDED]
    assert facts[1]["keep_budget"] < facts[0]["keep_budget"]
    assert facts[1]["outbound_estimate"] + facts[1]["generation_reserve"] <= facts[1]["context_limit"]
    assert facts[1]["output_limit_known"] is False
    outbound = engine._outbound_messages()
    assert all("_display" not in message for message in outbound)
    assert compaction.estimate_tokens(outbound) == facts[1]["outbound_estimate"]
    calls = ledger.rows(session_id=SID, purpose=usage.PURPOSE_COMPACTION)
    assert len(calls) == 2 and len({row["call_id"] for row in calls}) == 2
    assert [row["output_tokens"] for row in calls] == [BASE, EXPANDED]
    assert all(row["usage_known"] == 1 and row["outcome"] == "ok" and row["cost_usd"] is None
               for row in calls)


@pytest.mark.parametrize("response", [_turn("stop"), _turn(None), SimpleNamespace(text=COMPLETE)])
def test_first_success_and_unknown_reason_keep_the_baseline_budget(tmp_path, response):
    client = Scripted([response])
    engine = _engine(tmp_path, client)
    notice = asyncio.run(engine._compact_now())
    assert _limits(client) == [BASE]
    assert "summarized" in notice and not engine.compaction_state.trimmed


@pytest.mark.parametrize("failure, code, reason", [
    (_turn("stop", ""), "empty_summary", "stop"),
    (RuntimeError("PROVIDER_ERROR_BODY_SENTINEL"), "summary_failed", None),
])
def test_other_failures_never_grow_or_leak_provider_error_body(tmp_path, failure, code, reason):
    client = Scripted([failure, failure])
    engine = _engine(tmp_path, client)
    prior, checkpoint = engine.compaction_state, deepcopy(engine.compaction_state.as_dict())
    with closing(AuditStore(tmp_path / "audit.sqlite3")) as audit:
        engine.audit_sink = audit.append
        assert asyncio.run(engine._compact_now()) is None
        rows, facts = _audit_rows(audit), _facts(audit)
    assert _limits(client) == [BASE, BASE]
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert len(engine.questions) == 1
    assert [fact["reason_code"] for fact in facts] == [code, code]
    assert [fact["finish_reason"] for fact in facts] == [reason, reason]
    assert "PROVIDER_ERROR_BODY_SENTINEL" not in json.dumps(rows)
    assert "PROVIDER_ERROR_BODY_SENTINEL" not in json.dumps(engine.questions)


def test_explicit_retry_never_doubles_beyond_the_expanded_ceiling(tmp_path):
    client = Scripted([_turn("length", PARTIAL), _turn("length", PARTIAL), _turn("stop")])
    engine = _engine(tmp_path, client)

    async def retry(args, tool_call_id=None):
        engine.questions.append(args)
        return {"answer": "再试一次"}

    engine.question_asker = retry
    assert "summarized" in asyncio.run(engine._compact_now())
    assert _limits(client) == [BASE, EXPANDED, EXPANDED]
    assert len(engine.questions) == 1
    assert "输出上限" in engine.questions[0]["question"]
    assert engine.compaction_state.summary_text == COMPLETE


def test_two_length_failures_keep_existing_unattended_trim_policy(tmp_path):
    client = Scripted([_turn("length", PARTIAL), _turn("length", PARTIAL)])
    engine = _engine(tmp_path, client)
    prior, canonical = engine.compaction_state, deepcopy(engine.messages)
    checkpoint = deepcopy(prior.as_dict())
    engine.is_attended = lambda: False
    notice = asyncio.run(engine._compact_now())
    assert _limits(client) == [BASE, EXPANDED]
    assert "summary unavailable" in notice and engine.compaction_state.trimmed
    assert engine.compaction_state.summary_text.startswith(prior.summary_text)
    assert PARTIAL not in engine.compaction_state.summary_text
    assert engine.compaction_state.summary_finish_reason is None
    assert prior.as_dict() == checkpoint and engine.messages == canonical


def test_stop_after_first_length_cannot_start_the_larger_attempt(tmp_path):
    client = Scripted([_turn("length", PARTIAL), _turn("stop")])
    engine = _engine(tmp_path, client)
    prior, checkpoint = engine.compaction_state, deepcopy(engine.compaction_state.as_dict())
    client.after_call = engine.request_interrupt
    assert asyncio.run(engine._compact_now()) is None
    assert _limits(client) == [BASE]
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert not engine.questions


def test_expanded_summary_request_is_checked_before_any_second_provider_call(tmp_path):
    client = Scripted([_turn("length", PARTIAL), _turn("stop")])
    engine = _engine(tmp_path, client, window=5000)
    prior, checkpoint = engine.compaction_state, deepcopy(engine.compaction_state.as_dict())
    # The complete original input exceeds a same-model 5000 window even at BASE.
    # Isolate expanded output: known independent summary window fits BASE exactly,
    # while the unchanged main5000 window/tail and all original assertions remain.
    assert prior.working_state == "" and compaction.extract_working_state(
        engine.messages[:prior.boundary_index]) == ""
    keep = compaction.recent_budget(compaction.trigger_tokens(5000))
    boundary = compaction.pick_boundary(engine.messages, keep_tokens=keep)
    assert boundary is not None and boundary > prior.boundary_index
    summary_messages = compaction.summarizer_messages(
        engine.messages[prior.boundary_index:boundary], prior_summary=prior.summary_text,
        prior_working_state=prior.working_state, span_start=prior.boundary_index,
    )
    summary_window = compaction.estimate_tokens(summary_messages) + BASE
    config = engine.compaction_settings()
    engine.compaction_settings = lambda: {
        **config, "model": "stub-summary",
        "context_window_overrides": {"stub-summary": summary_window},
    }
    with closing(AuditStore(tmp_path / "audit.sqlite3")) as audit:
        engine.audit_sink = audit.append
        assert asyncio.run(engine._compact_now()) is None
        facts = _facts(audit)
    assert _limits(client) == [BASE]
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert facts[-1]["output_limit"] == EXPANDED
    assert facts[-1]["reason_code"] == "summary_context_limit"
    assert facts[-1]["finish_reason"] is None
    assert "上下文预算" in engine.questions[0]["question"]
    assert compaction.estimate_tokens(client.calls[0]["messages"]) + BASE == summary_window
    assert compaction.estimate_tokens(client.calls[0]["messages"]) + EXPANDED > summary_window


def test_full_outbound_projection_includes_tools_and_ephemeral_context(tmp_path, monkeypatch):
    client = Scripted([_turn("length", PARTIAL), _turn("stop")])
    engine = _engine(tmp_path, client, window=100_000)
    prior, canonical = engine.compaction_state, deepcopy(engine.messages)
    checkpoint = deepcopy(prior.as_dict())
    checked = []

    def context():
        assert engine.compaction_state is prior  # candidate is never temporarily published
        checked.append(True)
        return "界" * 50_000

    engine.context_provider = context
    monkeypatch.setattr(engine, "_outbound_tools", lambda: [
        {"type": "function", "function": {"name": "large_schema", "description": "x" * 80_000}}
    ])
    with closing(AuditStore(tmp_path / "audit.sqlite3")) as audit:
        engine.audit_sink = audit.append
        assert asyncio.run(engine._compact_now()) is None
        facts = _facts(audit)
    assert _limits(client) == [BASE, EXPANDED] and checked
    assert facts[-1]["reason_code"] == "outbound_context_limit"
    assert facts[-1]["finish_reason"] == "stop"
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert engine.messages == canonical
    assert "继续工作空间" in engine.questions[0]["question"]


def test_explicit_main_output_reserve_can_reject_an_otherwise_fitting_projection(tmp_path):
    client = Scripted([_turn("length", PARTIAL), _turn("stop")])
    engine = _engine(tmp_path, client, window=100_000)
    prior = engine.compaction_state
    engine.model_max_tokens = 64_000
    engine.context_provider = lambda: "x" * 140_000
    with closing(AuditStore(tmp_path / "audit.sqlite3")) as audit:
        engine.audit_sink = audit.append
        assert asyncio.run(engine._compact_now()) is None
        facts = _facts(audit)
    assert _limits(client) == [BASE, EXPANDED]
    assert facts[-1]["reason_code"] == "outbound_context_limit"
    assert facts[-1]["finish_reason"] == "stop"
    assert engine.compaction_state is prior


def test_summary_reserve_expands_but_does_not_starve_small_tail():
    trigger = 250_000
    baseline = compaction.recent_budget(trigger)
    expanded = compaction.recent_budget(trigger, summary_tokens=EXPANDED)
    assert baseline - expanded == EXPANDED - BASE
    assert compaction.recent_budget(400, summary_tokens=EXPANDED) == compaction.recent_budget(400)
    assert compaction.recent_budget(400, summary_tokens=EXPANDED) > 0


def test_output_limit_failure_exposes_only_bounded_host_code_and_reason():
    client = Scripted([_turn("length", PARTIAL)])
    with pytest.raises(RuntimeError, match="output limit") as caught:
        compaction.summarize_span(client, "stub-model", _history())
    assert getattr(caught.value, "code", None) == "output_limit"
    assert getattr(caught.value, "finish_reason", None) == "length"
    assert PARTIAL not in str(caught.value)


@pytest.mark.parametrize("cancel_on_render", [1, 2], ids=["first_dispatch", "retry_dispatch"])
def test_stop_while_existing_summary_renderer_prepares_request_prevents_dispatch(
    tmp_path, monkeypatch, cancel_on_render,
):
    responses = ([_turn("length", PARTIAL)] if cancel_on_render == 2 else []) + [_turn("stop")]
    client = Scripted(responses)
    engine = _engine(tmp_path, client)
    prior, canonical = engine.compaction_state, deepcopy(engine.messages)
    checkpoint = deepcopy(prior.as_dict())
    real_render = compaction.summarizer_messages
    renders = []

    def stop_before_render_returns(*args, **kwargs):
        messages = real_render(*args, **kwargs)
        renders.append(True)
        if len(renders) == cancel_on_render:
            engine.request_interrupt()
        return messages

    monkeypatch.setattr(compaction, "summarizer_messages", stop_before_render_returns)
    with closing(AuditStore(tmp_path / "audit.sqlite3")) as audit:
        engine.audit_sink = audit.append
        assert asyncio.run(engine._compact_now()) is None
        rows, facts = _audit_rows(audit), _facts(audit)
    # This uses an existing production helper. The prior code reaches provider.complete
    # after Stop during rendering, so the negative is a real extra call, not a new API error.
    assert len(renders) == cancel_on_render
    assert _limits(client) == ([BASE] if cancel_on_render == 2 else [])
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert engine.messages == canonical and not engine.questions
    assert rows[-1]["status"] == "cancelled"
    assert facts[-1]["reason_code"] == "cancelled" and facts[-1]["finish_reason"] is None
