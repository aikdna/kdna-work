"""Read-only CLI for routines (阶段 1 ③).

    python -m coworker.routines list [--employee ID] [--json]
    python -m coworker.routines show <task_id> [--runs N] [--json]
    python -m coworker.routines history [<task_id>] [--limit N] [--status S]
                                        [--trigger T] [--since ISO] [--json]
    python -m coworker.routines failures [<task_id>] [--limit N] [--json]
    python -m coworker.routines events [<task_id>] [--json]
    python -m coworker.routines retention [--keep N] [--max-age-days N] [--json]

Why read-only: the always-on server owns ``automation.db`` (one writer, plan §7.3), so this
CLI opens it with ``mode=ro`` — no CREATE, no ALTER, no lock. Anything that changes a routine
(试跑 / 人工确认 / 事件注入 / 保留清理) is a server endpoint, because the server owns the
engine, the Inbox and the schedule; see ``docs/general-tool-runtime.md``.

Exit codes: ``0`` ok · ``2`` invalid input · ``3`` unknown routine · ``4`` no automation DB
on this machine (nothing to read — never created by the CLI).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from ..automation.store import (
    DEFAULT_RUNS_KEEP,
    DEFAULT_RUNS_MAX_AGE_DAYS,
    TaskStore,
)
from ..employees.store import EmployeeStore
from .delivery import plan_delivery
from .view import delivery_summary, failure_timeline, run_row, routine_summary

EXIT_OK = 0
EXIT_INVALID = 2
EXIT_UNKNOWN = 3
EXIT_NO_DB = 4


def automation_db_path() -> Path:
    """``<state>/automation.db`` — the same resolution as the server (``$COWORKER_STATE_DIR``
    first, so a test or a second machine's snapshot can point the CLI somewhere else)."""
    from ..secrets import state_dir

    return state_dir() / "automation.db"


def open_store(path: Optional[str | Path] = None) -> TaskStore:
    """Read-only handle on the routine store. Raises ``FileNotFoundError`` when the DB does
    not exist — the CLI never creates state."""
    target = Path(path) if path else automation_db_path()
    if not target.is_file():
        raise FileNotFoundError(str(target))
    return TaskStore.open_readonly(target)


def _employee_lookup(path: Optional[str | Path] = None):
    """Best-effort roster read (``employees.json``), so views can name the owning employee
    and its declared channels. A missing/broken roster returns an empty lookup."""
    from ..secrets import state_dir

    class _Lookup:
        def __init__(self) -> None:
            self.store: Optional[EmployeeStore] = None
            base = Path(path) if path else state_dir()
            roster = base / "employees.json"
            if roster.is_file():
                try:
                    self.store = EmployeeStore(roster)
                except Exception:  # noqa: BLE001 — a broken roster must not break history
                    self.store = None

        def get(self, employee_id: str):
            if not employee_id or self.store is None:
                return None
            try:
                return self.store.resolve(employee_id)
            except Exception:  # noqa: BLE001
                return None

    return _Lookup()


def _fmt_duration(value: Optional[float]) -> str:
    if value is None:
        return "-"
    return f"{value:.1f}s" if value < 60 else f"{value / 60:.1f}m"


def _parse_since(raw: Optional[str]) -> Optional[float]:
    if not raw:
        return None
    text = raw.strip()
    try:
        return float(text)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError as exc:
        raise ValueError(f"--since must be an ISO datetime or epoch seconds: {raw!r}") from exc


def _print_run(row: dict[str, Any], *, verbose: bool = False) -> None:
    flag = " [试跑/真实副作用]" if row.get("test_run") else ""
    status = row.get("status") or "?"
    detail = ""
    if status == "error":
        detail = f"  {row.get('failure_label') or ''}: {(row.get('error') or '')[:120]}"
    print(
        f"{row.get('started', '-'):<26} {status:<8} {row.get('trigger', '?'):<9}"
        f"{_fmt_duration(row.get('duration')):>7}{flag}{detail}"
    )
    if verbose:
        if row.get("dedupe_key"):
            print(f"    dedupe_key   {row['dedupe_key']}")
        if row.get("planned_for"):
            print(f"    planned_for  {row['planned_for']}")
        if row.get("event"):
            print(f"    event        {row['event']}")
        for entry in row.get("delivery") or []:
            print(
                f"    delivery     {entry.get('target')} [{entry.get('status')}] "
                f"{entry.get('detail') or ''}"
            )
        for artifact in (row.get("artifacts") or [])[:5]:
            print(f"    artifact     {artifact}")
        print(f"    session      {row.get('session_id')}")


def main(argv: Optional[list[str]] = None, *, db_path: Optional[str] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m coworker.routines",
        description=__doc__.splitlines()[0],
    )
    parser.add_argument(
        "--db", help="automation DB to read (default: <state>/automation.db)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="routines with schedule, state and failure streak")
    p_list.add_argument("--employee", help="only routines owned by this employee")
    p_list.add_argument("--all", action="store_true", help="include disabled routines")
    p_list.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="one routine: state, failures, deliveries, history")
    p_show.add_argument("task_id")
    p_show.add_argument("--runs", type=int, default=10)
    p_show.add_argument("--json", action="store_true")

    p_hist = sub.add_parser("history", help="run history (newest first)")
    p_hist.add_argument("task_id", nargs="?")
    p_hist.add_argument("--limit", type=int, default=50)
    p_hist.add_argument("--status", help="running|ok|error|skipped|blocked")
    p_hist.add_argument("--trigger", help="schedule|catchup|event|manual|test")
    p_hist.add_argument("--since", help="ISO datetime or epoch seconds")
    p_hist.add_argument("--json", action="store_true")

    p_fail = sub.add_parser("failures", help="recent failures with kind + what to do")
    p_fail.add_argument("task_id", nargs="?")
    p_fail.add_argument("--limit", type=int, default=20)
    p_fail.add_argument("--json", action="store_true")

    p_events = sub.add_parser("events", help="inbound-event subscriptions")
    p_events.add_argument("task_id", nargs="?")
    p_events.add_argument("--json", action="store_true")

    p_ret = sub.add_parser("retention", help="history retention policy + what it would drop")
    p_ret.add_argument("--keep", type=int, default=DEFAULT_RUNS_KEEP)
    p_ret.add_argument("--max-age-days", type=float, default=DEFAULT_RUNS_MAX_AGE_DAYS)
    p_ret.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        store = open_store(args.db or db_path)
    except FileNotFoundError as exc:
        print(
            f"no automation DB at {exc} — this machine has no routine state yet "
            "(the CLI never creates it)",
            file=sys.stderr,
        )
        return EXIT_NO_DB

    try:
        tasks = store.list()
        by_id = {t.id: t for t in tasks}
        employees = _employee_lookup(Path(args.db).parent if args.db else None)

        if args.command == "list":
            rows: list[dict[str, Any]] = []
            for task in tasks:
                if args.employee and task.employee != args.employee:
                    continue
                if not args.all and not task.enabled:
                    continue
                runs = store.runs(task.id, limit=200)
                owner = employees.get(task.employee)
                summary = routine_summary(task, runs)
                summary["employee_name"] = getattr(owner, "name", "") if owner else ""
                summary["delivery"] = delivery_summary(runs)
                rows.append(summary)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
                return EXIT_OK
            if not rows:
                print("(no routines — `--all` includes disabled ones)")
                return EXIT_OK
            for row in rows:
                owner = f" employee={row['employee']}" if row["employee"] else ""
                print(
                    f"{row['id']:<18} {row['title'][:28]:<28} {row['schedule'][:18]:<18} "
                    f"state={row['state']:<9} runs={row['run_count']:<4} "
                    f"fail_streak={row['consecutive_failures']}/{row['failure_streak_limit']}"
                    f"{owner}"
                )
                if row["awaiting_confirmation"]:
                    print(f"    ! {row['degraded_reason']}")
                for target, count in (row["delivery"]["delivered"] or {}).items():
                    print(f"    -> delivered {target} x{count}")
                for target, count in (row["delivery"]["not_delivered"] or {}).items():
                    print(f"    -> not delivered {target} x{count}")
            return EXIT_OK

        if args.command in ("show", "history", "failures", "events"):
            task_id = getattr(args, "task_id", None)
            if task_id and task_id not in by_id:
                print(f"unknown routine {task_id!r}", file=sys.stderr)
                print(f"known: {sorted(by_id) or '(none)'}", file=sys.stderr)
                return EXIT_UNKNOWN
            selected = [by_id[task_id]] if task_id else tasks

            if args.command == "events":
                out = [
                    {
                        "task_id": t.id,
                        "title": t.title,
                        "employee": t.employee,
                        "enabled": t.enabled,
                        "event_triggers": [e.to_dict() for e in t.event_triggers],
                        "note": (
                            "入站事件今天只有 inbox 一类（渠道消息经过允许名单后进入）。"
                            "没有真实渠道时用桩证明：POST /v1/routines/events "
                            '{"source":"inbox","key":"message","event_id":"…"}'
                        ),
                    }
                    for t in selected
                ]
                if args.json:
                    print(json.dumps(out, ensure_ascii=False, indent=2))
                else:
                    for row in out:
                        subs = [f"{e['source']}:{e['key']}" for e in row["event_triggers"]]
                        print(f"{row['task_id']:<18} {row['title'][:28]:<28} {subs or '(none)'}")
                    print(
                        "\n事件源今天只有 inbox（渠道入站）；没有真实渠道时用测试桩：\n"
                        '  POST /v1/routines/events {"source":"inbox","key":"message",'
                        '"event_id":"<渠道消息 id>"}'
                    )
                return EXIT_OK

            if args.command == "history":
                try:
                    since = _parse_since(args.since)
                except ValueError as exc:
                    print(str(exc), file=sys.stderr)
                    return EXIT_INVALID
                runs = store.runs_filtered(
                    task_id,
                    limit=args.limit,
                    status=args.status,
                    trigger=args.trigger,
                    since=since,
                )
                rows = [run_row(r, task=by_id.get(r.task_id)) for r in runs]
                if args.json:
                    print(json.dumps(rows, ensure_ascii=False, indent=2))
                    return EXIT_OK
                if not rows:
                    print("(no runs match)")
                    return EXIT_OK
                for row in rows:
                    _print_run(row, verbose=True)
                return EXIT_OK

            if args.command == "failures":
                rows = []
                for task in selected:
                    runs = store.runs(task.id, limit=max(args.limit * 4, 50))
                    for entry in failure_timeline(runs, limit=args.limit):
                        rows.append({"task_title": task.title, **entry})
                rows.sort(key=lambda r: r["started"], reverse=True)
                rows = rows[: args.limit]
                if args.json:
                    print(json.dumps(rows, ensure_ascii=False, indent=2))
                    return EXIT_OK
                if not rows:
                    print("(no failures recorded)")
                    return EXIT_OK
                for row in rows:
                    print(
                        f"{row['started']:<26} {row['task_id']:<18} {row['failure_label']:<18}"
                        f"{(row['error'] or '')[:100]}"
                    )
                    print(f"    → {row['advice']}   (session {row['session_id']})")
                return EXIT_OK

            # show
            task = by_id[args.task_id]
            runs = store.runs(task.id, limit=max(args.runs, 1))
            owner = employees.get(task.employee)
            summary = routine_summary(task, runs)
            summary["history"] = [run_row(r, task=task) for r in runs]
            summary["delivery_plan"] = [
                t.to_dict()
                for t in plan_delivery(task, owner)
            ]
            summary["delivery_summary"] = delivery_summary(store.runs(task.id, limit=200))
            if args.json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
                return EXIT_OK
            print(f"{summary['id']}  {summary['title']}")
            print(f"  employee     {summary['employee'] or '(unowned)'}"
                  + (f"  {getattr(owner, 'name', '')}" if owner else ""))
            print(f"  schedule     {summary['schedule']}   triggers={summary['triggers']}")
            print(f"  event subs   {summary['event_triggers'] or '(none)'}")
            print(f"  enabled      {summary['enabled']}")
            print(f"  state        {summary['state']}   "
                  f"fail_streak={summary['consecutive_failures']}/"
                  f"{summary['failure_streak_limit']}")
            if summary["awaiting_confirmation"]:
                print(f"  !            {summary['degraded_reason']}")
                print("               恢复：POST /v1/automations/{id}/confirm（人工确认）")
            print(f"  next run     {summary['next_run_iso']}")
            print(f"  last run     {summary['last_run_iso']}  status={summary['last_status']}")
            if summary["last_failure"]:
                failure = summary["last_failure"]
                print(f"  last failure {failure['failure_label']}: "
                      f"{(failure['error'] or '')[:120]}")
                print(f"               → {failure['failure_advice']}")
            print(f"  delivery     {summary['delivery_summary']['delivered'] or '(none yet)'}")
            for target, count in summary["delivery_summary"]["not_delivered"].items():
                print(f"               not delivered: {target} x{count}")
            if summary["last_test_run"]:
                test = summary["last_test_run"]
                print(f"  last 试跑    {test['started']}  status={test['status']}  "
                      "(真实执行，会真产生副作用)")
            print("  history:")
            for row in summary["history"]:
                _print_run(row, verbose=False)
            return EXIT_OK

        if args.command == "retention":
            report = store.prune_runs(
                keep=args.keep, max_age_days=args.max_age_days, dry_run=True
            )
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(
                    f"policy: keep newest {report['keep_per_task']} runs per routine, "
                    f"drop runs older than {report['max_age_days']} days "
                    "(the newest run of each routine is never dropped)"
                )
                print(f"would delete now: {report['matched']} "
                      f"(per routine: {report['per_task'] or '{}'})")
                print("enforced: at server start and by POST /v1/routines/prune")
            return EXIT_OK

    finally:
        store.close()

    parser.print_help()
    return EXIT_INVALID


if __name__ == "__main__":  # pragma: no cover — exercised via main() in tests
    raise SystemExit(main())
