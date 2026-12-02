"""Prepared requests and rejected compaction never dispatch an oversized main call.

Synthetic local providers only. These controls use existing run/astream APIs.
"""
import asyncio
from copy import deepcopy

import pytest

from coworker import compaction
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.tools import ToolRegistry


class Requests(ProviderClient):
    def __init__(self):
        self.summary_calls = []
        self.main_calls = []

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        request = {"model": model, "messages": deepcopy(messages),
                   "tools": deepcopy(tools), "settings": dict(settings)}
        if "compacting an AI coworker" in str(messages[0].get("content", "")):
            self.summary_calls.append(request)
            return AssistantTurn(text="large summary " + "x" * 10_000, finish_reason="stop")
        self.main_calls.append(request)
        return AssistantTurn(text="done", finish_reason="stop")


def make_engine(tmp_path, messages):
    provider = Requests()
    engine = TurnEngine(provider=provider, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model="offline-main", messages=messages)
    engine.compaction_settings = lambda: {
        "context_window": 5000, "cap_tokens": 4000, "threshold_pct": 0.8,
        "model": "offline-summary",
        "context_window_overrides": {"offline-summary": 128_000},
    }
    engine._compaction_due = lambda: False
    return engine, provider


def run(engine):
    async def collect():
        return [event async for event in engine.run("Continue within current permissions.")]
    return asyncio.run(collect())


@pytest.mark.parametrize("large", ["canonical", "ephemeral", "tools", "saved_projection"])
def test_actual_run_refuses_prepared_large_request_before_main_worker(tmp_path, large):
    messages = [{"role": "system", "content": "Keep old evidence."},
                {"role": "assistant", "content": "original"},
                {"role": "user", "content": "original request"}]
    if large == "canonical":
        messages[1]["content"] = "x" * 28_000
    engine, provider = make_engine(tmp_path, messages)
    if large == "ephemeral":
        engine.context_provider = lambda: "x" * 28_000
    elif large == "tools":
        engine._outbound_tools = lambda: [{"type": "function", "function": {
            "name": "synthetic_tool", "description": "x" * 28_000}}]
    elif large == "saved_projection":
        engine.compaction_state = compaction.CompactionState(2, "x" * 28_000, "")
    prior = engine.compaction_state
    checkpoint = deepcopy(prior.as_dict()) if prior else None
    original = deepcopy(engine.messages)
    previous = [{"role": "system", "content": "previous actual request"}]
    engine._last_outbound_messages = previous
    audits = []
    engine.audit_sink = audits.append
    events = run(engine)
    assert provider.main_calls == [] and provider.summary_calls == []
    assert engine.messages[:len(original)] == original
    assert engine.compaction_state is prior
    assert not prior or prior.as_dict() == checkpoint
    assert engine._last_outbound_messages is previous
    assert any(e.type == EventType.ERROR and e.data.get("reason") == "outbound_context_limit"
               for e in events)
    assert any(e.type == EventType.TURN_END and e.data.get("status") == "outbound_context_limit"
               for e in events)
    assert any(row.get("stage") == "model_call_refused"
               and row.get("reason") == "outbound_context_limit" for row in audits)


@pytest.mark.parametrize("choice", ["unattended", None, "Trim"])
def test_failed_candidate_and_oversized_trim_preserve_prior_then_refuse_main(tmp_path, choice):
    messages = [{"role": "system", "content": "Keep all old evidence."}]
    for index in range(6):
        messages += [{"role": "user", "content": f"request {index}"},
                     {"role": "assistant", "content": "x" * 10_000}]
    engine, provider = make_engine(tmp_path, messages)
    engine._compaction_due = lambda: True
    # An actual, uncompressible tool schema makes every main projection oversized;
    # the synthetic summary still fits its declared 3000-output limit.
    engine._outbound_tools = lambda: [{"type": "function", "function": {
        "name": "synthetic_tool", "description": "x" * 16_000}}]
    prior = compaction.CompactionState(2, "OLD SUMMARY", "")
    engine.compaction_state = prior
    checkpoint, original = deepcopy(prior.as_dict()), deepcopy(engine.messages)
    published = []
    engine.compaction_observer = lambda state: published.append(state.as_dict())
    if choice != "unattended":
        engine.is_attended = lambda: True
        async def answer(args, tool_call_id=None):
            return {"answer": choice} if choice else None
        engine.question_asker = answer
    audits = []
    engine.audit_sink = audits.append
    events = run(engine)
    assert len(provider.summary_calls) == 2 and provider.main_calls == []
    assert all(r["model"] == "offline-summary" and r["tools"] is None
               and r["settings"]["max_tokens"] == 3000 for r in provider.summary_calls)
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert engine.messages[:len(original)] == original and published == []
    assert not any(e.type == EventType.COMPACTED for e in events)
    assert any(e.type == EventType.TURN_END and e.data.get("status") == "outbound_context_limit"
               for e in events)
    failures = [row for row in audits if row.get("stage") == "compaction_summary"]
    assert len(failures) == 2 and all(row["reason"] == "outbound_context_limit" for row in failures)
    trims = [row for row in audits if row.get("stage") == "compaction_trim"]
    assert len(trims) == int(choice in {"unattended", "Trim"})
    assert all(row["status"] == "refused" and row["reason"] == "outbound_context_limit" for row in trims)


def test_fitting_actual_request_uses_same_ephemeral_snapshot_once(tmp_path):
    engine, provider = make_engine(tmp_path, [{"role": "system", "content": "short"}])
    rendered = []
    def context():
        rendered.append(True)
        return "fresh ephemeral content"
    engine.context_provider = context
    events = run(engine)
    assert len(provider.main_calls) == 1 and provider.summary_calls == []
    assert len(rendered) == 1
    assert provider.main_calls[0]["messages"] == engine._last_outbound_messages
    assert any("fresh ephemeral content" in str(m.get("content"))
               for m in provider.main_calls[0]["messages"])
    assert any(e.type == EventType.ASSISTANT_MESSAGE for e in events)
    assert not any(e.type == EventType.ERROR for e in events)


@pytest.mark.parametrize("model,output_limit", [
    ("offline-main", 1024), ("offline-other", 1024), ("offline-main", None),
])
def test_main_small_window_uses_its_own_output_limit_or_margin(tmp_path, model, output_limit):
    engine, provider = make_engine(tmp_path, [
        {"role": "system", "content": "short"},
        {"role": "assistant", "content": "x" * 5600},
    ])
    engine.model = model
    engine.compaction_settings = lambda: {
        "context_window": 4096, "cap_tokens": 3276, "threshold_pct": 0.8,
    }
    engine.model_settings = {"max_tokens": output_limit} if output_limit else {}
    events = run(engine)
    assert len(provider.main_calls) == 1 and provider.summary_calls == []
    request = provider.main_calls[0]
    reserve = output_limit or (4096 - int(4096 * 0.8))
    assert compaction.estimate_tokens(request["messages"]) + reserve <= 4096
    assert request["model"] == model and request["settings"].get("max_tokens") == output_limit
    assert any(e.type == EventType.ASSISTANT_MESSAGE for e in events)
    assert not any(e.type == EventType.ERROR for e in events)


@pytest.mark.parametrize("case,turns,output_limit", [
    ("known_output", 13, 6000), ("stale_usage", 15, None),
])
def test_current_main_budget_gets_one_normal_compaction_opportunity(
    tmp_path, case, turns, output_limit,
):
    messages = [{"role": "system", "content": "Preserve old evidence."}]
    for index in range(turns):
        messages += [{"role": "user", "content": f"earlier request {index}"},
                     {"role": "assistant", "content": "x" * 4400}]
    engine, provider = make_engine(tmp_path, messages)
    del engine._compaction_due  # exercise the production trigger, not a fixture stub
    engine.compaction_settings = lambda: {
        "context_window": 20000, "cap_tokens": 16000, "threshold_pct": 0.8,
        "model": "offline-summary", "context_window_overrides": {"offline-summary": 128000},
    }
    engine.model_settings = {"max_tokens": output_limit} if output_limit else {}
    if case == "stale_usage":
        engine._last_context_tokens = 1
    else:
        assert compaction.estimate_tokens(engine._outbound_messages()) < 16000
    original = deepcopy(engine.messages)
    events = run(engine)
    assert len(provider.summary_calls) == 1 and len(provider.main_calls) == 1
    assert provider.summary_calls[0]["model"] == "offline-summary"
    assert provider.summary_calls[0]["tools"] is None
    assert provider.summary_calls[0]["settings"]["max_tokens"] == 3000
    request = provider.main_calls[0]
    assert request["settings"].get("max_tokens") == output_limit
    reserve = output_limit or 4000
    assert compaction.estimate_tokens(request["messages"]) + reserve <= 20000
    assert engine.compaction_state is not None and engine.compaction_state.boundary_index > 0
    assert engine.messages[:len(original)] == original
    assert any(e.type == EventType.COMPACTED for e in events)
    assert any(e.type == EventType.ASSISTANT_MESSAGE for e in events)
    assert not any(e.type == EventType.ERROR for e in events)


def test_fitting_prior_provider_usage_keeps_its_source_and_sends_without_compaction(tmp_path):
    engine, provider = make_engine(tmp_path, [{"role": "system", "content": "short"}])
    del engine._compaction_due
    engine._last_context_tokens = 1
    assert engine._compaction_due() is False and engine._last_context_tokens_source == "provider"
    events = run(engine)
    assert len(provider.main_calls) == 1 and provider.summary_calls == []
    assert not any(e.type == EventType.ERROR for e in events)


def test_empty_tool_schema_does_not_trigger_one_token_early(tmp_path):
    messages = [{"role": "system", "content": "short"},
                {"role": "assistant", "content": "x" * 16000}]
    engine, provider = make_engine(tmp_path, messages)
    del engine._compaction_due
    while compaction.estimate_tokens(engine._outbound_messages()) > 3999:
        engine.messages[1]["content"] = engine.messages[1]["content"][:-1]
    assert compaction.estimate_tokens(engine._outbound_messages()) == 3999
    assert not engine._outbound_tools()
    assert engine._compaction_due() is False and engine._last_context_tokens_source == "estimate"
    assert provider.main_calls == [] and provider.summary_calls == []
