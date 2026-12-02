"""The scheduler loop — runs in the always-on server.

Policy (agreed): **run-once-catch-up** for runs missed while down (due tasks fire once on
startup, then resume), and **skip-on-overlap** (don't stack a run if the previous is still
going). The actual execution is injected as `runner(task, trigger) -> TaskRun` so this stays
independent of the engine/manager.

阶段 1 ③ adds three things to that policy, all of them verifiable facts rather than intent:

* **idempotency** — every clock run carries `routine_dedupe_key` (routine + planned instant).
  A key that already has a run row never executes or delivers twice, so the catch-up pass
  after a crash tops an instant up exactly once;
* **stop-loss (plan §11)** — after `DEGRADE_AFTER_CONSECUTIVE_FAILURES` consecutive
  unattended failures the routine stops executing itself and records a `blocked` run (which
  still advances the schedule) until a human confirms;
* **crash reaping** — a run left `running` by a process exit is closed as `error` at
  startup (never a zombie row), which is also what makes the dedupe key meaningful after a
  `kill -9`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, Optional

from .models import (
    ScheduledTask,
    TaskRun,
    apply_run_summary,
    classify_failure,
    failure_label,
    routine_dedupe_key,
)
from .store import TaskStore

logger = logging.getLogger("coworker.automation")

Runner = Callable[[ScheduledTask, str], Awaitable[TaskRun]]
DegradeListener = Callable[[ScheduledTask, TaskRun], Awaitable[None]]


class Scheduler:
    def __init__(
        self,
        store: TaskStore,
        runner: Runner,
        *,
        tick_seconds: float = 30.0,
        extra_tick: Optional[Callable[[], Awaitable[None]]] = None,
        on_degrade: Optional[DegradeListener] = None,
        prune_on_start: bool = True,
        reap_skip_sessions: Optional[Callable[[], list[str]]] = None,
    ) -> None:
        self.store = store
        self.runner = runner
        self.tick_seconds = tick_seconds
        # An extra per-tick coroutine (self-wake resumption: resume sessions whose wakes are due).
        self.extra_tick = extra_tick
        # Called once per routine when the consecutive-failure stop-loss trips, so the
        # owner can be told (the server raises an Inbox item). Optional: the scheduler
        # still degrades without a listener, it just can't reach a human itself.
        self.on_degrade = on_degrade
        self.prune_on_start = prune_on_start
        # Which sessions a startup reap must NOT close: runs parked on a pending Inbox item
        # are waiting for a human (durable resume), not crash leftovers.
        self.reap_skip_sessions = reap_skip_sessions
        self._task: Optional[asyncio.Task] = None
        self._running_ids: set[str] = set()  # overlap guard
        self._spawned: set[asyncio.Task] = set()  # keep spawned runs referenced

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    # -- overlap guard, exposed for runs the scheduler didn't start -------------
    # (event-triggered routines are dispatched by the server; they must share the same
    # per-routine overlap guard so two inbound events can't stack two live runs.)
    def is_running(self, task_id: str) -> bool:
        return task_id in self._running_ids

    def claim(self, task_id: str) -> bool:
        """Atomically claim a routine for one run. False when one is already in flight."""
        if task_id in self._running_ids:
            return False
        self._running_ids.add(task_id)
        return True

    def release(self, task_id: str) -> None:
        self._running_ids.discard(task_id)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        # In-flight runs died with the loop before they were spawned; keep that shutdown
        # contract now that they're independent tasks (a suspended run must not outlive us).
        for spawned in list(self._spawned):
            spawned.cancel()
            try:
                await spawned
            except asyncio.CancelledError:
                pass
        self._spawned.clear()

    async def _loop(self) -> None:
        # Startup housekeeping, in this order: close runs a crash left `running` (so the
        # dedupe keys below describe reality), enforce the history retention ceiling, then
        # run-once-catch-up for anything missed while the server was down.
        await self._startup_housekeeping()
        try:
            await self._tick(trigger="catchup")
        except Exception:
            logger.exception("scheduler catch-up failed")
        while True:
            await asyncio.sleep(self.tick_seconds)
            try:
                await self._tick(trigger="schedule")
            except Exception:
                logger.exception("scheduler tick failed")

    async def _startup_housekeeping(self) -> None:
        """Reap + prune + fold the reaped failures into their task records."""
        try:
            skip: list[str] = []
            if self.reap_skip_sessions is not None:
                try:
                    skip = list(self.reap_skip_sessions() or [])
                except Exception:
                    logger.exception("could not list parked run sessions; reaping all")
            reaped = self.store.reap_interrupted(skip_sessions=skip)
        except Exception:
            logger.exception("reaping interrupted runs failed")
            reaped = []
        for run in reaped:
            task = self.store.get(run.task_id)
            if task is None:
                continue
            if apply_run_summary(task, run) and self.on_degrade is not None:
                await self._notify_degrade(task, run)
            self.store.save(task)
            logger.warning(
                "reaped interrupted run %s of routine %s (%s)",
                run.run_id,
                task.id,
                run.failure_kind,
            )
        if self.prune_on_start:
            try:
                report = self.store.prune_runs()
                if report.get("deleted"):
                    logger.info("run-history retention deleted %s rows", report["deleted"])
            except Exception:
                logger.exception("run-history retention sweep failed")

    async def _notify_degrade(self, task: ScheduledTask, run: TaskRun) -> None:
        listener = self.on_degrade
        if listener is None:
            return
        try:
            await listener(task, run)
        except Exception:
            logger.exception("degrade notification failed for routine %s", task.id)

    async def _tick(self, *, trigger: str) -> None:
        for task in self.store.due():
            # Spawn, don't await: a run can suspend on a parked approval (standing
            # scoped approvals, §25) and one blocked automation must never stall the
            # scheduler loop, other due tasks, or self-wake resumption. Overlap is
            # still guarded inside run_task via _running_ids.
            spawned = asyncio.create_task(
                self.run_task(task, trigger=trigger, planned_for=task.next_run)
            )
            self._spawned.add(spawned)
            spawned.add_done_callback(self._spawned.discard)
        if self.extra_tick is not None:
            try:
                await self.extra_tick()
            except Exception:
                logger.exception("scheduler extra_tick (wake resume) failed")

    async def run_task(
        self,
        task: ScheduledTask,
        *,
        trigger: str,
        planned_for: Optional[float] = None,
    ) -> Optional[TaskRun]:
        """Execute one due routine, honouring the idempotency key and the stop-loss.

        Returns the run that answers this trigger. A repeat of an already-recorded
        scheduled instant returns the *existing* run and executes nothing (idempotency);
        a degraded routine returns a `blocked` run that still advances the schedule.
        """
        instant = planned_for if planned_for is not None else task.next_run
        if trigger in ("schedule", "catchup"):
            # Idempotency keys come from the store's next_run, never from a stale object.
            instant = self.store.current_instant(task)
        dedupe_key = routine_dedupe_key(
            task, trigger=trigger, planned_for=instant
        )
        if task.id in self._running_ids:  # skip-on-overlap
            # Still returns None (the caller must not treat this as a run), but the skip is
            # *visible*: plan §8 D5 asks for "skipped" in the history instead of a silent drop.
            # One row per overlapped instant, not one per tick, so a long run can't spam the
            # table — hence the derived key (the instant's own key belongs to the live run).
            reason = "上一次运行仍在进行"
            overlap_key = f"{dedupe_key}#overlap"
            if self.store.find_run_by_dedupe(task.id, overlap_key) is None:
                self.store.add_run(
                    TaskRun(
                        task_id=task.id,
                        trigger=trigger,
                        status="skipped",
                        error=f"{reason}（skip-on-overlap）",
                        finished_at=time.time(),
                        dedupe_key=overlap_key,
                        planned_for=instant,
                        delivery=[
                            {
                                "kind": "note",
                                "target": "-",
                                "status": "skipped",
                                "detail": f"{reason}：本次计划点被跳过，未执行、未投递",
                                "at": time.time(),
                            }
                        ],
                    )
                )
            logger.info("skipping %s — previous run still going", task.id)
            return None
        if trigger in ("schedule", "catchup"):
            existing = self.store.find_run_by_dedupe(task.id, dedupe_key)
            if existing is not None:
                # This planned instant already ran (or was already attempted and reaped
                # after a crash). Never execute or deliver it a second time — just make
                # sure the schedule moves past it, which a crash may have prevented.
                logger.info(
                    "routine %s already has a run for %s (%s) — not repeating",
                    task.id,
                    dedupe_key,
                    existing.status,
                )
                self.store.save(task)
                return existing
        if trigger in ("schedule", "catchup", "event") and task.awaiting_confirmation:
            blocked = TaskRun(
                task_id=task.id,
                status="blocked",
                trigger=trigger,
                failure_kind="awaiting_confirmation",
                error=task.degraded_reason
                or "已连续失败达到止损线，等待人工确认后才继续运行",
                dedupe_key=dedupe_key,
                planned_for=instant,
                finished_at=time.time(),
                # Never executed, so there is nothing to deliver — recorded explicitly so the
                # run history explains its own delivery state instead of looking empty.
                delivery=[
                    {
                        "kind": "note",
                        "target": "-",
                        "status": "skipped",
                        "detail": "已降级：本次未执行、未投递，等待人工确认",
                        "at": time.time(),
                    }
                ],
            )
            self.store.add_run(blocked)
            apply_run_summary(task, blocked)
            self.store.save(task)
            return blocked
        self._running_ids.add(task.id)
        try:
            run = await self.runner(task, trigger)
        except Exception as exc:
            logger.exception("task %s run failed", task.id)
            run = TaskRun(
                task_id=task.id,
                status="error",
                error=str(exc) or type(exc).__name__,
                trigger=trigger,
                dedupe_key=dedupe_key,
                planned_for=instant,
            )
            run.failure_kind = classify_failure(run.error)
            self.store.add_run(run)
        finally:
            self._running_ids.discard(task.id)
        if run is not None and not run.dedupe_key:
            run.dedupe_key = dedupe_key
            self.store.add_run(run)
        # advance the task (run_count/last_run) → save recomputes next_run.
        fresh = self.store.get(task.id)
        if fresh is not None and run is not None:
            degraded_now = apply_run_summary(fresh, run)
            self.store.save(fresh)
            if degraded_now:
                logger.error(
                    "routine %s degraded after %s consecutive failures (%s)",
                    fresh.id,
                    fresh.consecutive_failures,
                    failure_label(fresh.last_failure_kind),
                )
                await self._notify_degrade(fresh, run)
        return run
