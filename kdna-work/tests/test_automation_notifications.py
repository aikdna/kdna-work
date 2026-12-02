"""Automation refresh events expose persisted results, never premature success."""

from __future__ import annotations

import asyncio

import pytest

from coworker.automation import Schedule, ScheduledTask, Scheduler
from coworker.events import Event, EventType
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, StreamChunk
from coworker.server.manager import SessionManager


class OutcomeProvider(ProviderClient):
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = 0

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, **kwargs):
        raise AssertionError("stream expected")

    def stream(self, **kwargs):
        self.calls += 1
        yield StreamChunk(text_delta="saved partial answer")
        if self.outcome == "error":
            raise RuntimeError("provider unavailable")
        yield StreamChunk(turn=AssistantTurn(
            text="saved partial answer", finish_reason=self.outcome,
        ))


def setup_manager(tmp_path, outcome):
    provider = OutcomeProvider(outcome)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = SessionManager(data_dir=tmp_path / "data", provider=provider)
    manager.set_event_loop(asyncio.get_running_loop())
    task = ScheduledTask(
        title="Local notification test", instructions="Return a short answer",
        schedule=Schedule(kind="cron", cron="10 19 * * *"),
        workspace=str(workspace), agent="cowork", notify_on_completion=False,
    )
    manager.task_store.save(task)
    observations = []

    async def observe(message):
        if message == {"type": "data_changed", "data": {"scope": "automations"}}:
            # Read at delivery time, not after a later store update repairs the result.
            observations.append(manager.get_automation(task.id))

    manager.register_event_client(observe)
    return manager, task, provider, observations


async def flush_notifications():
    # notify_data_changed schedules a callback, which then schedules the broadcaster.
    for _ in range(3):
        await asyncio.sleep(0)


@pytest.mark.parametrize("outcome", ["stop", "length", "error"])
@pytest.mark.parametrize("manual", [False, True])
async def test_completion_refresh_observes_persisted_run_and_summary(tmp_path, outcome, manual):
    manager, task, provider, observations = setup_manager(tmp_path, outcome)
    if manual:
        prep = manager.prepare_manual_run(task.id)
        engine = manager.get_engine(prep["session_id"], agent="cowork")
        run = manager.begin_manual_run(prep["session_id"])
        manager.finalize_manual_run(task.id, run.run_id)
        await flush_notifications()
        assert observations == []
        async for event in engine.run(prep["prompt"]):
            manager.observe_automation_event(run, event)
        manager.complete_manual_run(run, engine)
    else:
        scheduler = Scheduler(manager.task_store, manager._run_scheduled_task)
        run = await scheduler.run_task(task, trigger="schedule")

    await flush_notifications()
    assert len(observations) == 1
    detail = observations[0]
    expected = "ok" if outcome == "stop" else "error"
    assert detail["runs"][0]["status"] == expected
    assert detail["runs"][0]["result_text"] == "saved partial answer"
    assert detail["runs"][0]["finished_at"] is not None
    assert bool(detail["runs"][0]["error"]) == (expected == "error")
    assert detail["task"]["last_status"] == expected
    assert detail["task"]["run_count"] == 1
    assert provider.calls == 1

    if manual:
        original = manager.task_store.find_run(run.run_id).to_dict()
        manager.complete_manual_run(run, engine)
        manager.finalize_manual_run(task.id, run.run_id)
        manager.finalize_manual_run(task.id, run.run_id)
        provider.outcome = "stop"
        followup = manager.begin_manual_run(prep["session_id"])
        assert followup is None
        async for event in engine.run("A separate followup"):
            manager.observe_automation_event(followup, event)
        manager.complete_manual_run(followup, engine)
        await flush_notifications()
        assert len(observations) == 1
        assert manager.task_store.get(task.id).run_count == 1
        assert manager.task_store.find_run(run.run_id).to_dict() == original
        assert provider.calls == 2


async def test_cancelled_schedule_refreshes_persisted_error_once(tmp_path, monkeypatch):
    manager, task, _, observations = setup_manager(tmp_path, "stop")
    task.run_count, task.last_status = 5, "ok"
    manager.task_store.save(task)
    build = manager._build_task_engine
    started = asyncio.Event()

    def blocked_engine(*args, **kwargs):
        engine = build(*args, **kwargs)

        async def run(content):
            engine.messages.extend([
                {"role": "user", "content": content},
                {"role": "assistant", "content": "before cancellation"},
            ])
            yield Event(EventType.ASSISTANT_MESSAGE, {"text": "before cancellation"})
            started.set()
            await asyncio.Event().wait()

        engine.run = run
        return engine

    monkeypatch.setattr(manager, "_build_task_engine", blocked_engine)
    scheduler = Scheduler(manager.task_store, manager._run_scheduled_task)
    running = asyncio.create_task(scheduler.run_task(task, trigger="schedule"))
    await asyncio.wait_for(started.wait(), timeout=3)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    await flush_notifications()
    assert len(observations) == 1
    detail = observations[0]
    assert detail["runs"][0]["status"] == "error"
    assert "interrupted" in detail["runs"][0]["error"]
    assert detail["runs"][0]["result_text"] == "before cancellation"
    assert detail["task"]["last_status"] == "error"
    assert detail["task"]["run_count"] == 6
    manager.finalize_manual_run(task.id, detail["runs"][0]["run_id"])
    await flush_notifications()
    assert len(observations) == 1
    assert manager.task_store.get(task.id).run_count == 6
