"""Read-only views over the routine store — what a human (or the CLI) needs to answer
"did it run, did it work, where did it go, and why not?".

Everything here is derived: no state is written, and every claim in a view is backed by a
stored run row, a stored task field, or the retention policy constants.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from ..automation.models import (
    DEGRADE_AFTER_CONSECUTIVE_FAILURES,
    ScheduledTask,
    TaskRun,
    failure_advice,
    failure_label,
)


def _iso(ts: Optional[float]) -> str:
    if not ts:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone().strftime(
            "%Y-%m-%d %H:%M:%S %Z"
        )
    except (TypeError, ValueError, OSError):
        return "-"


def run_row(run: TaskRun, *, task: Optional[ScheduledTask] = None) -> dict[str, Any]:
    """One history row, flattened for printing (and for the API's run listing)."""
    row: dict[str, Any] = {
        "run_id": run.run_id,
        "task_id": run.task_id,
        "trigger": run.trigger,
        "test_run": bool(run.test_run),
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "duration": run.duration(),
        "started": _iso(run.started_at),
        "planned_for": run.planned_for,
        "dedupe_key": run.dedupe_key,
        "failure_kind": run.failure_kind,
        "failure_label": failure_label(run.failure_kind) if run.failure_kind else "",
        "failure_advice": failure_advice(run.failure_kind) if run.failure_kind else "",
        "error": run.error,
        "session_id": run.session_id,
        "artifacts": list(run.artifacts),
        "delivery": [dict(d) for d in run.delivery],
        "delivered_to": [
            d.get("target") for d in run.delivery if d.get("status") == "delivered"
        ],
        "undelivered": [
            {"target": d.get("target"), "status": d.get("status"), "detail": d.get("detail")}
            for d in run.delivery
            if d.get("status") != "delivered"
        ],
    }
    if run.trigger == "event":
        row["event"] = dict(run.event)
    if task is not None:
        row["task_title"] = task.title
    return row


def routine_summary(task: ScheduledTask, runs: Iterable[TaskRun]) -> dict[str, Any]:
    """The routine as one object: schedule, ownership, failure state, and delivery facts."""
    runs = list(runs)
    newest = runs[0] if runs else None
    counts: dict[str, int] = {}
    for run in runs:
        counts[run.status] = counts.get(run.status, 0) + 1
    last_error = next((r for r in runs if r.status == "error"), None)
    last_ok = next((r for r in runs if r.status == "ok"), None)
    last_test = next((r for r in runs if r.test_run), None)
    return {
        "id": task.id,
        "title": task.title,
        "employee": task.employee,
        "agent": task.agent,
        "enabled": task.enabled,
        "schedule": task.schedule.human(),
        "schedule_kind": task.schedule.kind,
        "triggers": task.trigger_kinds(),
        "event_triggers": [e.to_dict() for e in task.event_triggers],
        "workspace": task.workspace,
        "next_run": task.next_run,
        "next_run_iso": _iso(task.next_run),
        "last_run": task.last_run,
        "last_run_iso": _iso(task.last_run),
        "last_status": task.last_status,
        "run_count": task.run_count,
        "status_counts": counts,
        "state": routine_state(task, newest),
        "consecutive_failures": task.consecutive_failures,
        "failure_streak_limit": DEGRADE_AFTER_CONSECUTIVE_FAILURES,
        "last_failure_kind": task.last_failure_kind,
        "last_failure_label": failure_label(task.last_failure_kind)
        if task.last_failure_kind
        else "",
        "last_failure_advice": failure_advice(task.last_failure_kind)
        if task.last_failure_kind
        else "",
        "last_failure": run_row(last_error) if last_error else None,
        "last_success": run_row(last_ok) if last_ok else None,
        "last_test_run": run_row(last_test) if last_test else None,
        "newest_run": run_row(newest) if newest else None,
        "awaiting_confirmation": task.awaiting_confirmation,
        "degraded_reason": task.degraded_reason,
        "confirmed_at": task.confirmed_at,
        "confirmed_at_iso": _iso(task.confirmed_at) if task.confirmed_at else "",
        "deliver_inbox": task.deliver_inbox,
        "delivery_inbox": task.delivery_inbox,
        "notify_target": task.notify_target,
        "always_allowed": [
            {"entry": e, "tool": t, "target": tg}
            for e, (t, tg) in (
                (e, _rule_parts(e)) for e in sorted(set(task.always_allowed_tools))
            )
        ],
    }


def _rule_parts(entry: str) -> tuple[str, Optional[str]]:
    tool, _, target = (entry or "").strip().partition(" ")
    return tool, (target.strip() or None)


def routine_state(task: ScheduledTask, newest_run: Optional[TaskRun] = None) -> str:
    """"ok" | "failing" | "degraded" | "disabled" | "idle" — the one-word answer a reader
    wants before the detail, always derived from stored facts.

    The routine record is the primary source (every run path folds its outcome into it). If a
    record has never been summarized — a row written by an older build, or a view built from a
    hand-made run list — the newest run is used instead of claiming "idle".
    """
    if not task.enabled:
        return "disabled"
    if task.awaiting_confirmation:
        return "degraded"
    if (task.consecutive_failures or 0) > 0:
        return "failing"
    if task.last_status in (None, "running"):
        if task.last_run is None:
            if newest_run is None:
                return "idle"
            if newest_run.status == "error":
                return "failing"
            if newest_run.status == "blocked":
                return "degraded"
            return newest_run.status or "idle"
        return task.last_status or "idle"
    return task.last_status


def failure_timeline(
    runs: Iterable[TaskRun], *, limit: int = 20
) -> list[dict[str, Any]]:
    """Recent failures, newest first — "直达原因": kind + label + what to do about it."""
    out: list[dict[str, Any]] = []
    for run in runs:
        if run.status != "error":
            continue
        out.append(
            {
                "run_id": run.run_id,
                "task_id": run.task_id,
                "started": _iso(run.started_at),
                "trigger": run.trigger,
                "test_run": bool(run.test_run),
                "failure_kind": run.failure_kind or "unknown",
                "failure_label": failure_label(run.failure_kind),
                "advice": failure_advice(run.failure_kind),
                "error": run.error,
                "session_id": run.session_id,
            }
        )
        if len(out) >= limit:
            break
    return out


def delivery_summary(runs: Iterable[TaskRun]) -> dict[str, Any]:
    """Aggregate delivery outcomes: what actually landed, what didn't, and why."""
    landed: dict[str, int] = {}
    missed: dict[str, int] = {}
    for run in runs:
        if run.status == "blocked":
            continue  # never attempted, so not a delivery fact
        for entry in run.delivery:
            target = str(entry.get("target") or "?")
            status = str(entry.get("status") or "?")
            if status == "delivered":
                landed[target] = landed.get(target, 0) + 1
            else:
                missed[f"{target} [{status}]"] = missed.get(f"{target} [{status}]", 0) + 1
    return {"delivered": landed, "not_delivered": missed}
