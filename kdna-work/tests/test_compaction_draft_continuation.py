"""Frozen draft continuation controls; synthetic providers, no network.

The primary RED assertion uses the existing engine API on the unmodified source:
its second request omits the first draft and publishes only the suffix. No new
symbol or signature is needed to trigger that counterexample.
"""
import asyncio
from copy import deepcopy
import json

import pytest

from coworker import compaction, usage
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter
from coworker.providers.base import TokenUsage
from coworker.tools import ToolRegistry


BASE, RETRY = 3000, 6000
PREFIX = """## 1. Primary request and intent
Keep OLD_UNIQUE: no publication; preserve all older files.

## 2. Key concepts and decisions
Revise using saved source and receipt identities, avoiding blind replay.

## 3. Artifacts and files
process/candidate.py is an unconfirmed target; verify its actual bytes.

## 4. Errors and fixes
call-denied is denied with execution UNKNOWN, not proof of no effects.

## 5. User requirements and changes
NEW_UNIQUE: the corrected scope protects the old source.

## 6. Pending tasks
Inspect denied-call effects before """
SUFFIX = """any retry.

## 7. Current work
Revise the current candidate after authorized reads of saved state.

## 8. Next step
Check existing effects and files; then continue within the approved scope."""
COMPLETE = PREFIX + SUFFIX


class Scripted(ProviderClient):
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls, self.message_objects = [], []
        self.after_call = None

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        self.message_objects.append(messages)
        self.calls.append({"messages": deepcopy(messages), "tools": tools, "settings": settings})
        assert self.responses, "unexpected additional automatic dispatch"
        result = self.responses.pop(0)
        if self.after_call:
            self.after_call(len(self.calls))
        if isinstance(result, Exception):
            raise result
        return result


def turn(reason, text, output=BASE):
    return AssistantTurn(text=text, finish_reason=reason,
                         usage=None if output is None else TokenUsage(input=100, output=output))


def history():
    messages = [{"role": "system", "content": "Keep saved source and unknown effects."},
                {"role": "user", "content": "OLD_UNIQUE: no publication; protect older files."},
                {"role": "assistant", "content": "Old proposal; verify receipts."},
                {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call-denied", "type": "function", "function": {
                        "name": "write_file", "arguments": json.dumps({
                            "path": "process/candidate.py", "content": "proposal"})}}]},
                {"role": "tool", "tool_call_id": "call-denied", "content": None,
                 "_display": {"tool_status": "denied"}}]
    for index in range(36):
        messages.extend([{"role": "user", "content": f"NEW_UNIQUE: corrected scope {index}"},
                         {"role": "assistant", "content": "x" * 4000}])
    return messages


def engine_for(tmp_path, provider, *, window=200_000):
    engine = TurnEngine(provider=provider, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model="stub-model", messages=history())
    engine.compaction_settings = lambda: {
        "context_window": window, "threshold_pct": 0.8, "cap_tokens": 100_000,
    }
    engine.compaction_state = compaction.CompactionState(
        3, "OLD_UNIQUE: no publication; preserve all older files.", "",
        user_messages=["OLD_UNIQUE: no publication; protect older files."],
        created_at=1.0, model_used="stub-model",
    )
    engine.is_attended = lambda: True
    engine.questions, engine.audit_rows = [], []
    engine.audit_context = {"session_id": "frozen-draft-continuation"}
    engine.audit_sink = engine.audit_rows.append

    async def no_answer(args, tool_call_id=None):
        engine.questions.append(deepcopy(args))
        return None

    engine.question_asker = no_answer
    return engine


def limits(client):
    return [call["settings"]["max_tokens"] for call in client.calls]


def facts(engine):
    return [row["arguments"]["summary_attempt"] for row in engine.audit_rows
            if row.get("stage") == "compaction_summary"]


def assert_saved(engine, prior, checkpoint, canonical):
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert engine.messages == canonical and not prior.trimmed


def test_two_existing_calls_continue_same_span_and_keep_first_boundary(tmp_path, monkeypatch):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    monkeypatch.setattr("coworker.providers.router.build_provider_client", lambda *args: client)
    ledger = usage.UsageLedger(tmp_path / "usage.sqlite3", limits=usage.UsageLimits(), price_table={})
    router = ProviderRouter(secrets=None, default_provider="openai", usage_ledger=ledger)
    engine = engine_for(tmp_path, router)
    prior, checkpoint, canonical = engine.compaction_state, deepcopy(engine.compaction_state.as_dict()), deepcopy(engine.messages)
    trigger = compaction.trigger_tokens(200_000, threshold_pct=0.8, cap_tokens=100_000)
    first_keep, fresh_retry_keep = compaction.recent_budget(trigger), compaction.recent_budget(trigger, summary_tokens=RETRY)
    first_boundary = compaction.pick_boundary(canonical, keep_tokens=first_keep)
    fresh_retry_boundary = compaction.pick_boundary(canonical, keep_tokens=fresh_retry_keep)
    assert first_keep > fresh_retry_keep and first_boundary < fresh_retry_boundary
    real_estimate, estimated_objects = compaction.estimate_tokens, []

    def estimate(messages):
        estimated_objects.append(messages)
        return real_estimate(messages)

    monkeypatch.setattr(compaction, "estimate_tokens", estimate)
    real_render, renders = compaction.summarizer_messages, []

    def render(*args, **kwargs):
        result = real_render(*args, **kwargs)
        renders.append(deepcopy(result))
        return result

    monkeypatch.setattr(compaction, "summarizer_messages", render)
    notice = asyncio.run(engine._compact_now())
    assert limits(client) == [BASE, RETRY] and "summarized" in notice
    assert engine.compaction_state.summary_text == COMPLETE  # baseline publishes SUFFIX alone: RED
    assert engine.compaction_state.boundary_index == first_boundary  # baseline changes span: RED
    second = client.calls[1]["messages"]
    assert second[2] == {"role": "assistant", "content": PREFIX}
    assert len(renders) == 1  # eligible continuation never re-renders live source
    assert second[0]["content"].startswith(client.calls[0]["messages"][0]["content"])
    first_material = client.calls[0]["messages"][1]["content"].split("[Conversation material]\n", 1)[1]
    second_material = second[1]["content"].split("[Conversation material]\n", 1)[1]
    assert first_material == second_material and "call-denied" in second_material
    assert any(item is client.message_objects[1] for item in estimated_objects)
    assert all(call["tools"] is None for call in client.calls)
    assert all(call["settings"] == {"max_tokens": amount} for call, amount in zip(client.calls, [BASE, RETRY]))
    assert [item["keep_budget"] for item in facts(engine)] == [first_keep, first_keep]
    assert facts(engine)[1]["mode"] == "draft_continuation"
    assert facts(engine)[1]["frozen_boundary"] == first_boundary
    assert prior.as_dict() == checkpoint and engine.messages == canonical
    assert not engine.compaction_state.trimmed and engine.questions == []
    rows = ledger.rows(session_id="frozen-draft-continuation", purpose=usage.PURPOSE_COMPACTION)
    assert len(rows) == 2 and len({row["call_id"] for row in rows}) == 2
    assert [row["output_tokens"] for row in rows] == [BASE, RETRY]
    assert all(row["usage_known"] == 1 and row["outcome"] == "ok" for row in rows)
    data = compaction.parse_working_state(engine.compaction_state.working_state)
    receipt = next(json.loads(row) for row in data["executions"] if json.loads(row)["call_id"] == "call-denied")
    assert receipt["execution"] == "unknown" and receipt["host_status"] == "denied"
    assert compaction.apply_to_outbound(engine.messages, engine.compaction_state)[-len(canonical[first_boundary:]):] == canonical[first_boundary:]


@pytest.mark.parametrize("change", ["unique_requirement", "host_receipt", "prior_user", "recent_tail"])
def test_changed_same_span_or_host_facts_refuses_before_second_dispatch(tmp_path, change):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    engine = engine_for(tmp_path, client)
    prior, checkpoint = engine.compaction_state, deepcopy(engine.compaction_state.as_dict())

    def alter_first(count):
        if count == 1:
            if change == "unique_requirement":
                engine.messages[5]["content"] += "; NEW_CHANGED_UNIQUE"
            elif change == "host_receipt":
                engine.messages[4]["_display"]["tool_status"] = "ok"
            elif change == "prior_user":
                prior.user_messages.append("NEW_PRIOR_UNIQUE")
            else:
                engine.messages[-1]["content"] += " changed tail"

    client.after_call = alter_first
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == [BASE]  # baseline dispatches a second call on changed source: RED
    assert engine.compaction_state is prior
    if change == "prior_user":
        assert prior.as_dict() == {**checkpoint, "user_messages": checkpoint["user_messages"] + ["NEW_PRIOR_UNIQUE"]}
    else:
        assert prior.as_dict() == checkpoint
    assert facts(engine)[-1]["reason_code"] == "continuation_source_changed"
    assert len(engine.questions) == 1


@pytest.mark.parametrize("reason,text,output", [
    ("length", SUFFIX, RETRY),
    ("stop", PREFIX + SUFFIX, RETRY),
    ("stop", PREFIX[-80:] + SUFFIX, RETRY),
    ("stop", SUFFIX + "\n\n### 1. Primary request and intent\nDuplicate draft.", RETRY),
    ("stop", SUFFIX.split("## 8.", 1)[0], RETRY),
    ("stop", "", RETRY),
    (None, SUFFIX, RETRY),
    ("stop", SUFFIX, None),
    ("stop", SUFFIX, RETRY + 1),
    ("stop", SUFFIX, True),
    ("stop", SUFFIX, "6000"),
])
def test_incomplete_or_unaccounted_suffix_never_publishes_draft(tmp_path, reason, text, output):
    client = Scripted([turn("length", PREFIX), turn(reason, text, output)])
    engine = engine_for(tmp_path, client)
    prior, checkpoint, canonical = engine.compaction_state, deepcopy(engine.compaction_state.as_dict()), deepcopy(engine.messages)
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == [BASE, RETRY] and len(engine.questions) == 1
    assert_saved(engine, prior, checkpoint, canonical)
    assert PREFIX not in str(engine.questions) and PREFIX not in str(engine.audit_rows)


def test_second_request_counts_full_source_draft_and_instructions_before_dispatch(tmp_path):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    engine = engine_for(tmp_path, client, window=5000)
    prior, checkpoint, canonical = engine.compaction_state, deepcopy(engine.compaction_state.as_dict()), deepcopy(engine.messages)
    config = engine.compaction_settings()
    trigger = compaction.trigger_tokens(5000, threshold_pct=0.8, cap_tokens=100_000)
    keep = compaction.recent_budget(trigger)
    assert keep == compaction.recent_budget(trigger, summary_tokens=RETRY)
    boundary = compaction.pick_boundary(engine.messages, keep_tokens=keep)
    fresh_retry = compaction.summarizer_messages(engine.messages[prior.boundary_index:boundary],
                        prior_summary=prior.summary_text, span_start=prior.boundary_index, max_tokens=RETRY)
    window = compaction.estimate_tokens(fresh_retry) + RETRY
    engine.compaction_settings = lambda: {**config, "model": "stub-summary",
                               "context_window_overrides": {"stub-summary": window}}
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == [BASE]  # fitting fresh request is not the larger actual continuation request
    assert facts(engine)[-1]["reason_code"] == "summary_context_limit"
    assert_saved(engine, prior, checkpoint, canonical)


def test_larger_combined_summary_still_faces_unchanged_actual_outbound_room(tmp_path):
    prefix = PREFIX.replace("Keep OLD_UNIQUE:", "x" * 10_000 + " Keep OLD_UNIQUE:")
    suffix = SUFFIX.replace("any retry.", "x" * 20_000 + " any retry.")
    client = Scripted([turn("length", prefix), turn("stop", suffix, RETRY)])
    engine = engine_for(tmp_path, client, window=100_000)
    engine.model_max_tokens = 64_000
    engine.context_provider = lambda: "x" * 80_000
    prior, checkpoint, canonical = engine.compaction_state, deepcopy(engine.compaction_state.as_dict()), deepcopy(engine.messages)
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == [BASE, RETRY]
    assert facts(engine)[-1]["reason_code"] == "outbound_context_limit"
    assert_saved(engine, prior, checkpoint, canonical)


@pytest.mark.parametrize("stop_after", [1, 2])
def test_stop_drops_inflight_draft_without_publish_or_additional_call(tmp_path, stop_after):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    engine = engine_for(tmp_path, client)
    prior, checkpoint, canonical = engine.compaction_state, deepcopy(engine.compaction_state.as_dict()), deepcopy(engine.messages)
    client.after_call = lambda count: engine.request_interrupt() if count == stop_after else None
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == ([BASE] if stop_after == 1 else [BASE, RETRY])
    assert_saved(engine, prior, checkpoint, canonical)
    assert not engine.questions


def test_attended_retry_after_failed_suffix_is_fresh_and_does_not_reuse_wrong_attempt(tmp_path):
    client = Scripted([turn("length", PREFIX), turn("length", SUFFIX, RETRY),
                       turn("stop", "Fresh complete summary after explicit Retry.", RETRY)])
    engine = engine_for(tmp_path, client)

    async def retry(args, tool_call_id=None):
        engine.questions.append(args)
        return {"answer": "Retry"}

    engine.question_asker = retry
    assert "summarized" in asyncio.run(engine._compact_now())
    assert limits(client) == [BASE, RETRY, RETRY] and len(engine.questions) == 1
    assert len(client.calls[2]["messages"]) == 2
    assert PREFIX not in str(client.calls[2]["messages"])
    assert facts(engine)[1]["mode"] == "draft_continuation"
    assert facts(engine)[2]["mode"] == "fresh_summary"
    assert facts(engine)[2]["keep_budget"] < facts(engine)[1]["keep_budget"]
    assert engine.compaction_state.summary_text == "Fresh complete summary after explicit Retry."


def test_source_drift_during_actual_outbound_projection_refuses_before_publish(tmp_path):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    engine = engine_for(tmp_path, client)
    prior, checkpoint = engine.compaction_state, deepcopy(engine.compaction_state.as_dict())

    def context():
        engine.messages[-1]["content"] += " changed during projection"
        return ""

    engine.context_provider = context
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == [BASE, RETRY]
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert facts(engine)[-1]["reason_code"] == "continuation_source_changed"


@pytest.mark.parametrize("empty_suffix", [None, "", " ", "\n\t  "])
def test_all_eight_nonempty_sections_in_length_prefix_do_not_allow_empty_suffix(tmp_path, empty_suffix):
    # All headings and section bodies already exist; only the last sentence is
    # cut. This catches the faulty candidate's early draft-branch return, unlike
    # the earlier six-section empty-suffix control which merely lacks headings.
    truncated_prefix = COMPLETE[:-12]
    client = Scripted([turn("length", truncated_prefix), turn("stop", empty_suffix, RETRY)])
    engine = engine_for(tmp_path, client)
    prior, checkpoint, canonical = engine.compaction_state, deepcopy(engine.compaction_state.as_dict()), deepcopy(engine.messages)
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == [BASE, RETRY] and len(engine.questions) == 1
    assert_saved(engine, prior, checkpoint, canonical)
    assert facts(engine)[-1]["reason_code"] == "empty_summary"
    assert facts(engine)[-1]["finish_reason"] == "stop"


def change_live_source(engine, change):
    if change == "unique_requirement":
        engine.messages[5]["content"] += "; CHANGED_UNIQUE"
    elif change == "host_receipt":
        engine.messages[4]["_display"]["tool_status"] = "ok"
    elif change == "prior_user":
        engine.compaction_state.user_messages.append("CHANGED_PRIOR_UNIQUE")
    else:
        engine.messages[-1]["content"] += " changed tail"


def assert_external_change_not_published(engine, prior, checkpoint, change):
    assert engine.compaction_state is prior and not prior.trimmed
    if change == "prior_user":
        assert prior.as_dict() == {**checkpoint, "user_messages": checkpoint["user_messages"] + ["CHANGED_PRIOR_UNIQUE"]}
    else:
        assert prior.as_dict() == checkpoint
    assert facts(engine)[-1]["reason_code"] == "continuation_source_changed"


@pytest.mark.parametrize("phase", ["assemble", "estimate"])
@pytest.mark.parametrize("change", ["unique_requirement", "host_receipt", "prior_user", "recent_tail"])
def test_live_drift_after_actual_assembly_or_estimate_never_dispatches_suffix(tmp_path, monkeypatch, phase, change):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    engine = engine_for(tmp_path, client)
    prior, checkpoint = engine.compaction_state, deepcopy(engine.compaction_state.as_dict())
    changed = []

    def alter():
        assert not changed
        change_live_source(engine, change)
        changed.append(True)

    if phase == "assemble":
        real_assemble = compaction._continuation_messages

        def assemble(*args, **kwargs):
            result = real_assemble(*args, **kwargs)
            alter()  # the actual NEW frozen-material assembler, not an unused old renderer
            return result

        monkeypatch.setattr(compaction, "_continuation_messages", assemble)
    else:
        real_estimate = compaction.estimate_tokens

        def estimate(messages):
            result = real_estimate(messages)
            if len(messages) == 4 and messages[2].get("content") == PREFIX:
                alter()  # after the actual dispatched-list estimate, before complete
            return result

        monkeypatch.setattr(compaction, "estimate_tokens", estimate)
    assert asyncio.run(engine._compact_now()) is None
    assert changed == [True] and limits(client) == [BASE]
    assert len(engine.questions) == 1
    assert_external_change_not_published(engine, prior, checkpoint, change)


@pytest.mark.parametrize("phase", ["assemble", "estimate", "last_checkpoint"])
def test_stop_after_prepare_estimate_or_last_checkpoint_prevents_suffix_dispatch(tmp_path, monkeypatch, phase):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    engine = engine_for(tmp_path, client)
    prior, checkpoint, canonical = engine.compaction_state, deepcopy(engine.compaction_state.as_dict()), deepcopy(engine.messages)
    if phase == "assemble":
        real_assemble = compaction._continuation_messages

        def assemble(*args, **kwargs):
            result = real_assemble(*args, **kwargs)
            engine.request_interrupt()
            return result

        monkeypatch.setattr(compaction, "_continuation_messages", assemble)
    elif phase == "estimate":
        real_estimate = compaction.estimate_tokens

        def estimate(messages):
            result = real_estimate(messages)
            if len(messages) == 4 and messages[2].get("content") == PREFIX:
                engine.request_interrupt()
            return result

        monkeypatch.setattr(compaction, "estimate_tokens", estimate)
    else:
        real_check, second_checks = compaction._check_compaction_checkpoint, []

        def check(*args, **kwargs):
            real_check(*args, **kwargs)
            if len(client.calls) == 1:
                second_checks.append(True)
                if len(second_checks) == 2:  # after second build entry, at the last pre-dispatch check
                    engine.request_interrupt()

        monkeypatch.setattr(compaction, "_check_compaction_checkpoint", check)
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == [BASE] and not engine.questions
    assert_saved(engine, prior, checkpoint, canonical)


@pytest.mark.parametrize("change", ["unique_requirement", "host_receipt", "prior_user", "recent_tail"])
def test_generated_audit_callback_drift_refuses_before_clearing_or_publish(tmp_path, change):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    engine = engine_for(tmp_path, client)
    prior, checkpoint = engine.compaction_state, deepcopy(engine.compaction_state.as_dict())

    def audit(row):
        engine.audit_rows.append(row)
        if row.get("stage") == "compaction_summary" and row.get("status") == "generated":
            assert row["arguments"]["summary_attempt"]["attempt"] == 2
            change_live_source(engine, change)

    engine.audit_sink = audit
    assert asyncio.run(engine._compact_now()) is None
    assert limits(client) == [BASE, RETRY] and len(engine.questions) == 1
    assert [row["status"] for row in engine.audit_rows if row.get("stage") == "compaction_summary"] == ["failed", "generated", "failed"]
    assert_external_change_not_published(engine, prior, checkpoint, change)


@pytest.mark.parametrize("phase", ["assemble", "estimate"])
@pytest.mark.parametrize("change", ["replace_canonical", "replace_prior"])
def test_current_object_replacement_never_dispatches_suffix(tmp_path, monkeypatch, phase, change):
    client = Scripted([turn("length", PREFIX), turn("stop", SUFFIX, RETRY)])
    engine = engine_for(tmp_path, client)
    captured_messages, captured_prior = engine.messages, engine.compaction_state
    canonical, checkpoint = deepcopy(captured_messages), deepcopy(captured_prior.as_dict())
    replacement, published = {}, []
    engine._notify_compaction = published.append

    def alter():
        assert not replacement
        if change == "replace_canonical":
            engine.messages = deepcopy(engine.messages) + [
                {"role": "user", "content": "REPLACED_CANONICAL_UNIQUE: keep the added constraint."}]
            assert engine.messages is not captured_messages and engine.messages != canonical
        else:
            engine.compaction_state = deepcopy(engine.compaction_state)
            engine.compaction_state.user_messages.append("REPLACED_PRIOR_UNIQUE: preserve this constraint.")
            assert engine.compaction_state is not captured_prior
            assert engine.compaction_state.as_dict() != checkpoint
        # Both captured references still match: the predecessor's closure passed
        # them while its engine current fields had already become different.
        assert captured_messages == canonical and captured_prior.as_dict() == checkpoint
        replacement.update(messages=engine.messages, canonical=deepcopy(engine.messages),
                           prior=engine.compaction_state, checkpoint=deepcopy(engine.compaction_state.as_dict()))

    if phase == "assemble":
        real_assemble = compaction._continuation_messages

        def assemble(*args, **kwargs):
            result = real_assemble(*args, **kwargs)
            alter()
            return result

        monkeypatch.setattr(compaction, "_continuation_messages", assemble)
    else:
        real_estimate = compaction.estimate_tokens

        def estimate(messages):
            result = real_estimate(messages)
            if len(messages) == 4 and messages[2].get("content") == PREFIX:
                alter()
            return result

        monkeypatch.setattr(compaction, "estimate_tokens", estimate)
    assert asyncio.run(engine._compact_now()) is None
    assert replacement and limits(client) == [BASE] and not published
    assert facts(engine)[-1]["reason_code"] == "continuation_source_changed"
    assert len(engine.questions) == 1
    # Refuse publication while preserving externally replaced source objects;
    # do not silently restore the captured old objects or overwrite the edit.
    assert engine.messages is replacement["messages"] and engine.messages == replacement["canonical"]
    assert engine.compaction_state is replacement["prior"]
    assert engine.compaction_state.as_dict() == replacement["checkpoint"]
    assert captured_messages == canonical and captured_prior.as_dict() == checkpoint
    assert not engine.compaction_state.trimmed
