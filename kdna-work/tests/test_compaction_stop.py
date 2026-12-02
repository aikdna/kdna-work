"""Stop at a failed compaction prompt preserves state and starts no next provider call."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import threading

import pytest

from coworker import compaction, usage
from coworker.conversations import ConversationStore
from coworker.events import EventType
from coworker.tools.ask import answer_result
from test_compaction_termination import (
    PARTIAL, ScriptedSummarizer, _engine, _history, _metered, _prior, _turn,
)
from test_prompt_interrupt import manager_engine
from test_compaction_engine import CompactingProvider, long_history, make_engine


@pytest.mark.parametrize("forced", [False, True], ids=["normal", "overflow"])
def test_real_pending_prompt_stop_preserves_cold_state_and_no_next_model(tmp_path, monkeypatch, forced):
    responses = [_turn("length", PARTIAL), _turn("length", PARTIAL), _turn("stop", "unexpected next main call")]
    if forced:
        responses.insert(0, RuntimeError("Error 400: maximum context length is 100000 tokens"))
    client, router, ledger = _metered(tmp_path, monkeypatch, responses)
    manager, engine = manager_engine(tmp_path)
    engine.provider, engine.model = router, "stub-model"
    engine.messages[:] = _history()
    prior = _prior()
    engine.compaction_state = prior
    engine.compaction_settings = lambda: {"cap_tokens": 400, "threshold_pct": 0.8, "context_window": 100_000}
    engine.is_attended = lambda: True
    monkeypatch.setattr(engine, "_compaction_due", lambda: not forced)
    original, checkpoint = deepcopy(engine.messages), deepcopy(prior.as_dict())
    observed = []
    engine.compaction_observer = lambda state: observed.append(state.as_dict())
    old_publish = manager.publish_prompt

    async def scenario():
        pending = asyncio.Event()

        async def publish(item):
            await old_publish(item)
            pending.set()

        monkeypatch.setattr(manager, "publish_prompt", publish)

        async def collect():
            return [event async for event in engine.run("Continue checking the original inputs; preserve all original files.")]

        task = asyncio.create_task(collect())
        await asyncio.wait_for(pending.wait(), 5)
        items = manager.inbox.pending("session")
        assert len(items) == 1 and items[0].kind == "question" and items[0].tool_call_id is None
        assert items[0].options == ["再试一次", "删掉最早的 10%"]
        saved = manager.session_store.load("session")
        assert saved is not None and saved.compaction == checkpoint
        before_calls = len(client.calls)
        engine.request_interrupt()  # Production Stop hook retires the actual pending card.
        events = await asyncio.wait_for(task, 5)
        assert len(client.calls) == before_calls
        assert manager.inbox.get(items[0].id).state == "resolved"
        assert manager.inbox.get(items[0].id).resolution == "interrupted by user"
        return events

    events = asyncio.run(scenario())
    assert [event.type for event in events].count(EventType.INTERRUPTED) == 1
    assert not any(event.type in {EventType.COMPACTED, EventType.ASSISTANT_MESSAGE, EventType.TOOL_FINISHED} for event in events)
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint and observed == []
    assert engine.messages[:len(original)] == original
    assert [m for m in engine.messages if m.get("role") == "user"] == [m for m in original if m.get("role") == "user"] + [engine.messages[len(original)]]
    assert not any(m.get("role") == "tool" or m.get("kind") == "compacted" for m in engine.messages)
    rows = ledger.rows(session_id="session")
    assert sum(row["purpose"] == usage.PURPOSE_COMPACTION for row in rows) == 2
    assert sum(row["purpose"] == usage.PURPOSE_MAIN for row in rows) == int(forced)
    manager.persist_session("session")
    saved_messages = deepcopy(engine.messages)
    manager.session_store.close()
    reopened = ConversationStore(tmp_path / "state")
    try:
        record = reopened.load("session")
        assert record is not None and record.compaction == checkpoint and record.messages == saved_messages
        restored = compaction.CompactionState.from_dict(record.compaction)
        assert restored is not None and restored.as_dict() == checkpoint and not restored.trimmed
    finally:
        reopened.close()


def test_stop_before_compaction_starts_no_summarizer_or_state_change(tmp_path):
    provider = ScriptedSummarizer([_turn("stop")])
    prior = _prior()
    engine = _engine(tmp_path, provider, prior)
    original, checkpoint = deepcopy(engine.messages), deepcopy(prior.as_dict())
    engine.request_interrupt()
    assert asyncio.run(engine._compact_now(force=True)) is None
    assert provider.calls == [] and engine.compaction_state is prior
    assert prior.as_dict() == checkpoint and engine.messages == original


@pytest.mark.parametrize("response", [_turn("stop"), _turn("length", PARTIAL), RuntimeError("temporary")], ids=["summary_return", "length_return", "failure_return"])
def test_stop_during_first_summary_prevents_retry_and_commit(tmp_path, response):
    holder = {}

    class StopDuringSummary(ScriptedSummarizer):
        def complete(self, **kwargs):
            try:
                return super().complete(**kwargs)
            finally:
                holder["engine"].request_interrupt()

    provider = StopDuringSummary([response, _turn("stop")])
    prior = _prior()
    engine = holder["engine"] = _engine(tmp_path, provider, prior)
    original, checkpoint = deepcopy(engine.messages), deepcopy(prior.as_dict())
    assert asyncio.run(engine._compact_now(force=True)) is None
    assert len(provider.calls) == 1 and engine.compaction_state is prior
    assert prior.as_dict() == checkpoint and engine.messages == original


@pytest.mark.parametrize("choice", ["再试一次", "删掉最早的 10%", "Retry", "Trim"])
def test_stop_wins_simultaneous_explicit_choice(tmp_path, choice):
    provider = ScriptedSummarizer([RuntimeError("temporary"), RuntimeError("temporary"), _turn("stop")])
    prior = _prior()
    engine = _engine(tmp_path, provider, prior)
    engine.is_attended = lambda: True
    original, checkpoint = deepcopy(engine.messages), deepcopy(prior.as_dict())

    async def asker(args, tool_call_id=None):
        engine.request_interrupt()
        return answer_result([], choice)

    engine.question_asker = asker
    assert asyncio.run(engine._compact_now()) is None
    assert len(provider.calls) == 2 and engine.compaction_state is prior
    assert prior.as_dict() == checkpoint and engine.messages == original


def test_stop_while_trim_candidate_is_built_does_not_publish_it(tmp_path, monkeypatch):
    provider = ScriptedSummarizer([RuntimeError("temporary"), RuntimeError("temporary")])
    prior = _prior()
    engine = _engine(tmp_path, provider, prior)
    candidate = compaction.trim_state(engine.messages, prior=prior)
    assert candidate is not None and candidate.trimmed

    def trim(*args, **kwargs):
        engine.request_interrupt()
        return candidate

    monkeypatch.setattr(compaction, "trim_state", trim)
    checkpoint = deepcopy(prior.as_dict())
    assert asyncio.run(engine._compact_now(force=True)) is None
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint


def test_stop_after_compacted_public_run_preserves_accepted_summary(tmp_path):
    provider = CompactingProvider([_turn("stop", "must not start")])
    engine = make_engine(tmp_path, provider, messages=long_history())
    original = deepcopy(engine.messages)
    accepted = []

    async def scenario():
        events = []
        async for event in engine.run("Continue checking; retain the original inputs."):
            events.append(event)
            if event.type is EventType.COMPACTED:
                accepted.append((engine.compaction_state, deepcopy(engine.compaction_state.as_dict())))
                # The actual consumer can stop while broadcasting this event.
                engine.request_interrupt()
        return events

    events = asyncio.run(scenario())
    assert len(accepted) == 1 and len(provider.summary_calls) == 1
    assert provider.main_calls == 0
    assert engine.compaction_state is accepted[0][0]
    assert engine.compaction_state.as_dict() == accepted[0][1] and not engine.compaction_state.trimmed
    assert engine.messages[:len(original)] == original
    assert sum(event.type is EventType.COMPACTED for event in events) == 1
    assert sum(event.type is EventType.INTERRUPTED for event in events) == 1
    assert not any(event.type in {EventType.ASSISTANT_MESSAGE, EventType.TOOL_FINISHED} for event in events)


def test_stop_before_astream_entry_does_not_request_captions_or_model(tmp_path, monkeypatch):
    provider = ScriptedSummarizer([_turn("stop")])
    engine = _engine(tmp_path, provider)
    captions = []

    async def caption():
        captions.append(True)

    monkeypatch.setattr(engine, "_ensure_image_captions", caption)
    engine.request_interrupt()

    async def scenario():
        return [chunk async for chunk in engine._astream()]

    assert asyncio.run(scenario()) == []
    assert captions == [] and provider.calls == []


def test_stop_while_caption_awaits_never_dispatches_main(tmp_path, monkeypatch):
    provider = ScriptedSummarizer([_turn("stop")])
    engine = _engine(tmp_path, provider)
    engine.compaction_settings = lambda: {"enabled": False}

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def caption():
            entered.set()
            await release.wait()  # Controlled await; no caption provider/model is invoked.

        monkeypatch.setattr(engine, "_ensure_image_captions", caption)

        async def collect():
            return [event async for event in engine.run("Continue checking the original inputs.")]

        task = asyncio.create_task(collect())
        await asyncio.wait_for(entered.wait(), 3)
        engine.request_interrupt()
        release.set()
        return await asyncio.wait_for(task, 3)

    events = asyncio.run(scenario())
    assert provider.calls == [] and engine.compaction_state is None
    assert sum(event.type is EventType.INTERRUPTED for event in events) == 1
    assert not any(event.type in {EventType.COMPACTED, EventType.ASSISTANT_MESSAGE} for event in events)


def test_stop_while_main_worker_queued_never_invokes_provider(tmp_path):
    provider = ScriptedSummarizer([_turn("stop")])
    engine = _engine(tmp_path, provider)
    engine.compaction_settings = lambda: {"enabled": False}
    entered, release = threading.Event(), threading.Event()
    holder = {}

    class ControlledExecutor(ThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):
            future = super().submit(fn, *args, **kwargs)
            if getattr(fn, "__name__", "") == "produce":
                holder["queued"].set()
            return future

    def blocker():
        entered.set()
        return release.wait(5)

    with ControlledExecutor(max_workers=1) as pool:
        blocked = pool.submit(blocker)
        assert entered.wait(3)

        async def scenario():
            loop = asyncio.get_running_loop()
            loop.set_default_executor(pool)
            holder["queued"] = asyncio.Event()

            async def collect():
                return [event async for event in engine.run("Continue checking the original inputs.")]

            task = asyncio.create_task(collect())
            try:
                await asyncio.wait_for(holder["queued"].wait(), 3)
                assert provider.calls == [] and not release.is_set()
                engine.request_interrupt()
                release.set()
                events = await asyncio.wait_for(task, 3)
                # One worker: this barrier proves the queued producer actually finished.
                await loop.run_in_executor(None, lambda: None)
                return events
            finally:
                release.set()

        events = asyncio.run(scenario())
        assert blocked.result() is True
    assert provider.calls == []
    assert sum(event.type is EventType.INTERRUPTED for event in events) == 1


def test_stop_after_main_provider_started_keeps_measured_usage(tmp_path, monkeypatch):
    client, router, ledger = _metered(tmp_path, monkeypatch, [_turn("stop")])
    engine = _engine(tmp_path, router)
    engine.compaction_settings = lambda: {"enabled": False}
    release = threading.Event()
    original_complete = client.complete

    with ThreadPoolExecutor(max_workers=1) as pool:
        async def scenario():
            loop = asyncio.get_running_loop()
            loop.set_default_executor(pool)
            entered = asyncio.Event()

            def complete(**kwargs):
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(5), "test provider release timed out"
                return original_complete(**kwargs)

            monkeypatch.setattr(client, "complete", complete)

            async def collect():
                return [event async for event in engine.run("Continue checking the original inputs.")]

            task = asyncio.create_task(collect())
            try:
                await asyncio.wait_for(entered.wait(), 3)
                engine.request_interrupt()
                release.set()
                events = await asyncio.wait_for(task, 3)
                await loop.run_in_executor(None, lambda: None)
                return events
            finally:
                release.set()

        events = asyncio.run(scenario())
    assert len(client.calls) == 1
    rows = ledger.rows(session_id=engine.audit_context["session_id"], purpose=usage.PURPOSE_MAIN)
    assert len(rows) == 1 and rows[0]["usage_known"] == 1
    assert rows[0]["input_tokens"] == 100 and rows[0]["output_tokens"] == compaction.SUMMARY_MAX_TOKENS
    assert rows[0]["outcome"] in {"ok", "closed_early"}
    assert sum(event.type is EventType.INTERRUPTED for event in events) == 1
