"""Routine — a scheduled/event-triggered job as a *verifiable engineering object* (阶段 1 ③).

The storage and execution of a routine are the existing automation scheduler
(``ScheduledTask`` / ``TaskRun`` / ``Scheduler`` / ``TaskStore``); this package adds the
parts that make it auditable:

* ``delivery`` — where a run's result goes, and the honest record when a declared channel
  isn't wired;
* ``view`` — read-only history/state/failure views over the runs;
* ``cli`` — ``python -m coworker.routines`` (read-only: list / show / history / failures /
  retention / events).

The shared vocabulary (idempotency keys, failure classification, the consecutive-failure
stop-loss, ``apply_run_summary``) lives in ``coworker.automation.models`` so the scheduler
and the server agree on it by construction.
"""

from __future__ import annotations

from ..automation.models import (
    DEGRADE_AFTER_CONSECUTIVE_FAILURES,
    EventTrigger,
    VALID_EVENT_SOURCES,
    VALID_TRIGGERS,
    classify_failure,
    failure_advice,
    failure_label,
    routine_dedupe_key,
    task_matches_event,
)
from ..automation.store import (
    DEFAULT_RUNS_KEEP,
    DEFAULT_RUNS_MAX_AGE_DAYS,
    REAPED_ERROR,
)
from .delivery import DeliveryRecord, DeliveryTarget, plan_delivery
from .view import (
    delivery_summary,
    failure_timeline,
    routine_state,
    routine_summary,
    run_row,
)

__all__ = [
    "DEFAULT_RUNS_KEEP",
    "DEFAULT_RUNS_MAX_AGE_DAYS",
    "DEGRADE_AFTER_CONSECUTIVE_FAILURES",
    "DeliveryRecord",
    "DeliveryTarget",
    "EventTrigger",
    "REAPED_ERROR",
    "VALID_EVENT_SOURCES",
    "VALID_TRIGGERS",
    "classify_failure",
    "delivery_summary",
    "failure_advice",
    "failure_label",
    "failure_timeline",
    "plan_delivery",
    "routine_dedupe_key",
    "routine_state",
    "routine_summary",
    "run_row",
    "task_matches_event",
]
