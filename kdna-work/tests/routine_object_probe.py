#!/usr/bin/env python3
"""Routine-object probe (阶段 1 ③ evidence).

Deliberately imports **only** APIs that already existed before this change, so the same file
runs against a pre-change checkout and against the new one. Each check prints PASS/FAIL; the
exit code is 0 only when every capability claim holds.

    python3 tests/routine_object_probe.py        # 0 = all capabilities present

What it proves (each line is one deliverable of the phase-1 ③ work order):

1. a run carries an idempotency key and a planned instant;
2. re-firing the same due instant executes once, not twice;
3. a run that dies mid-flight is reaped at startup and its instant is not replayed;
4. run history is queryable with filters and has a retention ceiling;
5. two consecutive failures degrade the routine to "human must confirm" and it stops running;
6. a headless 试跑 really executes and is marked as a test run without moving the schedule;
7. an inbound event triggers a subscribed routine, and the same event id fires it once;
8. delivery is recorded per target and degrades honestly when no channel is wired.

Everything runs under a temporary state dir — it never touches the real `~/.kdnawork/state`.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_STATE = tempfile.mkdtemp(prefix="routine-probe-")
os.environ["COWORKER_STATE_DIR"] = os.path.join(_STATE, "state")

from coworker.automation import Schedule, ScheduledTask, Scheduler, TaskRun, TaskStore  # noqa: E402
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, StreamChunk  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


class ScriptedProvider(ProviderClient):
    def __init__(self, outcomes: list[str] | None = None) -> None:
        self.outcomes = list(outcomes or ["stop"])
        self.calls = 0

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, **kwargs):
        raise AssertionError("stream expected")

    def stream(self, **kwargs):
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        yield StreamChunk(text_delta=f"result {self.calls}")
        if outcome == "error":
            raise RuntimeError("provider unavailable: connection refused")
        yield StreamChunk(turn=AssistantTurn(text=f"result {self.calls}", finish_reason="stop"))


def build(tmp_path: str, outcomes=None):
    provider = ScriptedProvider(outcomes)
    workspace = os.path.join(tmp_path, "workspace")
    os.makedirs(workspace, exist_ok=True)
    manager = SessionManager(
        data_dir=os.path.join(tmp_path, "data"), provider=provider
    )
    return manager, provider, workspace


def make_task(manager, workspace: str) -> ScheduledTask:
    task = ScheduledTask(
        title="Probe routine",
        instructions="brief me",
        schedule=Schedule(kind="cron", cron="10 19 * * *"),
        workspace=workspace,
        agent="cowork",
    )
    manager.task_store.save(task)
    return task


def force_due(manager, task, seconds_ago: float = 60.0) -> None:
    manager.task_store._conn.execute(
        "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (time.time() - seconds_ago, task.id)
    )
    manager.task_store._conn.commit()


def check_model_surface() -> None:
    """1/4: the data model and store expose the new vocabulary (fail on the old tree)."""
    run = TaskRun(task_id="t")
    check("run carries an idempotency key + planned instant",
          hasattr(run, "dedupe_key") and hasattr(run, "planned_for"))
    check("run carries a delivery record + failure kind + test-run flag",
          hasattr(run, "delivery") and hasattr(run, "failure_kind") and hasattr(run, "test_run"))
    store = TaskStore(os.path.join(_STATE, "surface.db"))
    check("history is queryable with filters", hasattr(store, "runs_filtered"))
    check("history has a retention ceiling", hasattr(store, "prune_runs"))
    check("a crashed run can be reaped", hasattr(store, "reap_interrupted"))
    check("the planned instant resolves from the store", hasattr(store, "current_instant"))
    check("an event subscription exists on the task",
          hasattr(ScheduledTask.__dataclass_fields__, "__contains__")
          and "event_triggers" in ScheduledTask.__dataclass_fields__)


async def check_idempotency(tmp: str) -> None:
    """2: the same due instant executes once even when the schedule doesn't advance."""
    manager, provider, workspace = build(tmp)
    task = make_task(manager, workspace)
    force_due(manager, task)
    instant = manager.task_store.current_instant(task) if hasattr(
        manager.task_store, "current_instant"
    ) else task.next_run
    first = await manager.scheduler.run_task(manager.task_store.get(task.id), trigger="schedule")
    force_due(manager, task)  # pretend the summary never advanced the schedule
    second = await manager.scheduler.run_task(manager.task_store.get(task.id), trigger="schedule")
    same = getattr(first, "run_id", None) == getattr(second, "run_id", None)
    check("the same planned instant is not executed twice",
          same and provider.calls == 1,
          f"provider calls={provider.calls} instant={instant}")


async def check_crash_reap(tmp: str) -> None:
    """3: a run the process abandoned is closed at startup and not replayed."""
    manager, provider, workspace = build(tmp)
    task = make_task(manager, workspace)
    force_due(manager, task)
    instant = manager.task_store.current_instant(task) if hasattr(
        manager.task_store, "current_instant"
    ) else task.next_run
    TaskStore_ = manager.task_store
    crashed = TaskRun(
        task_id=task.id,
        run_id="run-probe-crash",
        dedupe_key=f"{task.id}@{int(instant)}",
        planned_for=instant,
    )
    TaskStore_.add_run(crashed)
    scheduler = Scheduler(TaskStore_, manager._run_scheduled_task, prune_on_start=False)
    try:
        await scheduler._startup_housekeeping()
    except AttributeError:
        check("a crashed run is reaped at startup", False, "no startup housekeeping")
        return
    reaped = TaskStore_.find_run("run-probe-crash")
    check("a crashed run is reaped at startup and not replayed",
          reaped.status == "error" and not TaskStore_.due()
          and all(r.run_id == "run-probe-crash" for r in TaskStore_.runs(task.id)),
          f"status={reaped.status}")


async def check_degrade(tmp: str) -> None:
    """5: two consecutive failures stop the routine until a human confirms."""
    manager, provider, workspace = build(tmp, ["error"])
    task = make_task(manager, workspace)
    for index in range(2):
        force_due(manager, task, 60 - index)
        await manager.scheduler.run_task(manager.task_store.get(task.id), trigger="schedule")
    fresh = manager.task_store.get(task.id)
    if not hasattr(fresh, "awaiting_confirmation"):
        check("two consecutive failures degrade the routine", False, "no such field")
        return
    check("two consecutive failures degrade the routine",
          fresh.awaiting_confirmation is True and fresh.consecutive_failures == 2,
          f"reason={fresh.degraded_reason[:40]!r}")
    calls = provider.calls
    force_due(manager, task, 5)
    blocked = await manager.scheduler.run_task(manager.task_store.get(task.id), trigger="schedule")
    check("a degraded routine stops running itself",
          getattr(blocked, "status", None) == "blocked" and provider.calls == calls)
    check("the human is told in the Inbox",
          any(i.title.startswith("⛔") for i in manager.inbox.list(state="pending")))
    confirm = getattr(manager, "confirm_routine", None)
    check("a human can confirm and resume", bool(confirm) and confirm(task.id)["ok"] is True)


async def check_test_run(tmp: str) -> None:
    """6: 试跑 really executes and is marked, without moving the schedule."""
    manager, provider, workspace = build(tmp, ["stop"])
    task = make_task(manager, workspace)
    before = (manager.task_store.get(task.id).run_count, manager.task_store.get(task.id).next_run)
    runner = getattr(manager, "test_run_automation", None)
    if runner is None:
        check("a headless 试跑 exists and is marked as a test run", False, "no entry point")
        return
    result = await runner(task.id)
    run = manager.task_store.find_run(result["run"]["run_id"])
    after = (manager.task_store.get(task.id).run_count, manager.task_store.get(task.id).next_run)
    check("a headless 试跑 exists and is marked as a test run",
          run.test_run is True and run.trigger == "test" and provider.calls == 1)
    check("a 试跑 does not move the schedule",
          before == after, f"before={before} after={after}")


async def check_events(tmp: str) -> None:
    """7: an inbound event fires a subscribed routine once per event id."""
    manager, provider, workspace = build(tmp, ["stop"])
    created = manager.create_automation(
        {
            "title": "Event probe",
            "instructions": "handle it",
            "cron": "0 9 * * *",
            "event_triggers": [{"source": "inbox", "key": "message"}],
        }
    )
    if not created.get("ok"):
        check("an inbound event triggers a subscribed routine", False, str(created)[:120])
        return
    dispatch = getattr(manager, "dispatch_event", None)
    if dispatch is None:
        check("an inbound event triggers a subscribed routine", False, "no dispatcher")
        return
    task_id = created["task"]["id"]
    await dispatch("inbox", "message", event_id="probe-1", payload={"text": "hi"})
    await manager.await_routine_events()
    first = manager.task_store.runs(task_id, limit=10)
    await dispatch("inbox", "message", event_id="probe-1", payload={"text": "hi"})
    await manager.await_routine_events()
    again = manager.task_store.runs(task_id, limit=10)
    check("an inbound event triggers a subscribed routine exactly once",
          len(first) == 1 and len(again) == 1 and provider.calls == 1,
          f"runs={len(again)} provider calls={provider.calls}")


async def check_delivery(tmp: str) -> None:
    """8: delivery is recorded per target, and an unwired channel is reported as unwired."""
    manager, provider, workspace = build(tmp, ["stop"])
    employee = manager.employees.create(
        {
            "id": "probe-ops",
            "name": "Probe Ops",
            "persona": "cowork",
            "channels": [{"channel": "slack", "target": "T1/C1"}],
        }
    )
    task = make_task(manager, workspace)
    task.employee = employee.id
    manager.task_store.save(task)
    if not hasattr(manager, "test_run_automation"):
        check("a run records where its result went", False, "no delivery record")
        return
    result = await manager.test_run_automation(task.id)
    record = manager.task_store.find_run(result["run"]["run_id"])
    check("a run records where its result went",
          bool(record.delivery) and any(d["status"] == "delivered" for d in record.delivery))
    check("an unwired declared channel is reported as unwired, not delivered",
          any(d["status"] == "unwired" for d in record.delivery),
          str([(d["target"], d["status"]) for d in record.delivery]))


def check_history_query(manager) -> None:
    check("history is exposed through the API/CLI surface",
          hasattr(manager, "routine_history") and hasattr(manager, "get_routine"))


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="routine-probe-run-")
    os.environ["COWORKER_STATE_DIR"] = os.path.join(tmp, "state")
    try:
        check_model_surface()
        asyncio.run(_run_scenarios(tmp))
    except Exception:  # noqa: BLE001 — a probe crash is a FAIL, not a traceback-only exit
        traceback.print_exc()
        check("probe completed without crashing", False)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    for name in failed:
        print(f"  FAILED: {name}")
    return 1 if failed else 0


async def _run_scenarios(tmp: str) -> None:
    # Each scenario is isolated so a missing capability fails its own checks instead of
    # aborting the probe — the red run then names every deliverable that isn't there yet.
    scenarios = (
        ("idempotency", check_idempotency),
        ("crash-reap", check_crash_reap),
        ("degrade", check_degrade),
        ("test-run", check_test_run),
        ("inbound-events", check_events),
        ("delivery", check_delivery),
    )
    for label, scenario in scenarios:
        try:
            await scenario(os.path.join(tmp, label))
        except Exception as exc:  # noqa: BLE001 — a crash is itself a FAIL
            traceback.print_exc()
            check(f"{label}: scenario ran against this checkout", False, type(exc).__name__)
    manager, _, _ = build(os.path.join(tmp, "hist"))
    check_history_query(manager)


if __name__ == "__main__":
    raise SystemExit(main())
