"""SQLite-backed store for scheduled tasks + run history.

Tasks/runs are stored as JSON blobs with a few indexed columns (next_run, enabled) so the
scheduler can cheaply find what's due. `next_run` is computed with croniter, honoring the
task's timezone. Thread-safe (check_same_thread=False + a lock) since the scheduler and the
request handlers touch it from different threads.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

from .models import ScheduledTask, TaskRun


# -- run-history retention (阶段 1 ③) -------------------------------------------
# A routine's history is the evidence that it behaved (plan §11: 运行历史 + 失败可见 +
# 幂等). It must be queryable AND bounded: an always-on routine fires forever, so the table
# needs a ceiling. Policy: keep at most `keep` newest runs per task and drop runs older than
# `max_age_days`, never dropping a task's newest run — that row is the routine's current
# state (`last_status` / failure streak read from it).
DEFAULT_RUNS_KEEP = 200
DEFAULT_RUNS_MAX_AGE_DAYS = 90
REAPED_ERROR = "运行被中断：进程在本次运行结束前退出（重启时回收）"


def compute_next_run(
    task: ScheduledTask, *, after: Optional[float] = None
) -> Optional[float]:
    """Next fire time (epoch seconds), or None if the task is exhausted/one-shot-past."""
    sched = task.schedule
    now = after if after is not None else _epoch_now()
    if sched.kind == "once":
        if not sched.fire_at:
            return None
        try:
            dt = datetime.fromisoformat(sched.fire_at)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_tz(sched.timezone))
        ts = dt.timestamp()
        return ts if (task.run_count == 0 and ts > now) else None
    # cron
    from croniter import croniter

    if not sched.cron or not croniter.is_valid(sched.cron):
        return None
    if task.max_runs is not None and task.run_count >= task.max_runs:
        return None
    base = datetime.fromtimestamp(now, tz=_tz(sched.timezone))
    return croniter(sched.cron, base).get_next(datetime).timestamp()


def _tz(name: str):
    """Resolve a schedule timezone. 'local'/empty → the machine's local zone (right for a
    local-first tool: when you say '8:05 PM' you mean *your* clock, not UTC)."""
    if not name or name.lower() == "local":
        return datetime.now().astimezone().tzinfo
    try:
        return ZoneInfo(name)
    except Exception:
        return datetime.now().astimezone().tzinfo


def _epoch_now() -> float:
    return datetime.now(timezone.utc).timestamp()


class TaskStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self.writable = True
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init()

    @classmethod
    def open_readonly(cls, path: str | Path) -> "TaskStore":
        """Open an existing DB **read-only** (``mode=ro``): no CREATE, no ALTER, no commit.

        The always-on server owns this file (plan §7.3: one writer). A second process that
        wants the history — the CLI, an evidence script — must not take a write lock on the
        live state, so reads go through here.
        """
        store = cls.__new__(cls)
        store.path = str(path)
        store._lock = threading.RLock()
        store.writable = False
        store._conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        store._conn.row_factory = sqlite3.Row
        return store

    def _require_writable(self, action: str) -> None:
        if not self.writable:
            raise RuntimeError(
                f"{action} needs a writable TaskStore; this one was opened read-only "
                f"({self.path})"
            )

    def _init(self) -> None:
        with self._lock:
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS scheduled_tasks (
                    id TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    next_run REAL,
                    data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS task_runs (
                    run_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    dedupe_key TEXT NOT NULL DEFAULT '',
                    data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_task ON task_runs(task_id, started_at DESC);
                """)
            # Migration for a DB created before the idempotency key existed: add the column
            # (SQLite has no schema-version table, so probe PRAGMA and only add if missing).
            cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(task_runs)").fetchall()
            }
            if "dedupe_key" not in cols:
                self._conn.execute(
                    "ALTER TABLE task_runs ADD COLUMN dedupe_key TEXT NOT NULL DEFAULT ''"
                )
            # Not UNIQUE: a test/manual run's key is unique by construction, and enforcing
            # uniqueness in SQLite would make INSERT OR REPLACE delete a conflicting row.
            # `find_run_by_dedupe` is the gate; this index keeps it cheap.
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_dedupe ON task_runs(task_id, dedupe_key)"
            )
            self._conn.commit()

    # -- tasks ------------------------------------------------------------------
    def save(self, task: ScheduledTask) -> ScheduledTask:
        self._require_writable("save")
        task.updated_at = _epoch_now()
        task.next_run = compute_next_run(task) if task.enabled else None
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO scheduled_tasks (id, enabled, next_run, data) VALUES (?, ?, ?, ?)",
                (
                    task.id,
                    1 if task.enabled else 0,
                    task.next_run,
                    json.dumps(task.to_dict()),
                ),
            )
            self._conn.commit()
        return task

    def get(self, task_id: str) -> Optional[ScheduledTask]:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM scheduled_tasks WHERE id=?", (task_id,)
            ).fetchone()
        return ScheduledTask.from_dict(json.loads(row["data"])) if row else None

    def list(self) -> list[ScheduledTask]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM scheduled_tasks ORDER BY next_run IS NULL, next_run"
            ).fetchall()
        return [ScheduledTask.from_dict(json.loads(r["data"])) for r in rows]

    def delete(self, task_id: str) -> bool:
        self._require_writable("delete")
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM scheduled_tasks WHERE id=?", (task_id,)
            )
            self._conn.execute("DELETE FROM task_runs WHERE task_id=?", (task_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def due(self, *, now: Optional[float] = None) -> list[ScheduledTask]:
        now = now if now is not None else _epoch_now()
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM scheduled_tasks WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=? ORDER BY next_run",
                (now,),
            ).fetchall()
        return [ScheduledTask.from_dict(json.loads(r["data"])) for r in rows]

    def current_instant(self, task: ScheduledTask) -> Optional[float]:
        """The **authoritative** planned instant of ``task`` — the stored ``next_run``.

        Idempotency hangs off this value, so it must not come from a possibly stale in-memory
        copy: a second call with an old object (a retry, a test, a resumed run) must resolve to
        the instant the store actually holds, or a scheduled instant could be replayed.

        Read it from the indexed column, not the JSON blob: `due()` and `save()` treat the
        column as authoritative, and the blob's copy goes stale whenever anything writes the
        column directly (the same pattern the existing scheduler tests use to force a due task).
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT next_run FROM scheduled_tasks WHERE id=?", (task.id,)
            ).fetchone()
        if row is not None and row["next_run"] is not None:
            return float(row["next_run"])
        if row is not None:
            return None
        return getattr(task, "next_run", None)

    # -- runs -------------------------------------------------------------------
    def add_run(self, run: TaskRun) -> TaskRun:
        self._require_writable("add_run")
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO task_runs (run_id, task_id, started_at, dedupe_key, data) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    run.run_id,
                    run.task_id,
                    run.started_at,
                    run.dedupe_key or "",
                    json.dumps(run.to_dict()),
                ),
            )
            self._conn.commit()
        return run

    def find_run(self, run_id: str) -> Optional[TaskRun]:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM task_runs WHERE run_id=?", (run_id,)
            ).fetchone()
        return TaskRun.from_dict(json.loads(row["data"])) if row else None

    def find_run_by_dedupe(self, task_id: str, dedupe_key: str) -> Optional[TaskRun]:
        """The run recorded for this idempotency key, if any — the idempotency gate. A row
        in ANY state counts as "this instant/event already has a run"."""
        if not dedupe_key:
            return None
        if not self.writable:
            # A read-only snapshot may predate the indexed column: fall back to the JSON.
            return next(
                (
                    run
                    for run in self.runs_filtered(task_id, limit=1000)
                    if run.dedupe_key == dedupe_key
                ),
                None,
            )
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM task_runs WHERE task_id=? AND dedupe_key=? "
                "ORDER BY started_at DESC LIMIT 1",
                (task_id, dedupe_key),
            ).fetchone()
        return TaskRun.from_dict(json.loads(row["data"])) if row else None

    def task_for_run_session(self, session_id: str) -> Optional[ScheduledTask]:
        """The owning task of a run session ('__run__<run_id>'), or None. How standing
        scoped approvals resolve which automation a live approval belongs to (§25)."""
        if not session_id.startswith("__run__"):
            return None
        run = self.find_run(session_id[len("__run__") :])
        return self.get(run.task_id) if run else None

    def runs(self, task_id: str, *, limit: int = 50) -> list[TaskRun]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM task_runs WHERE task_id=? ORDER BY started_at DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [TaskRun.from_dict(json.loads(r["data"])) for r in rows]

    def runs_filtered(
        self,
        task_id: Optional[str] = None,
        *,
        limit: int = 50,
        status: Optional[str] = None,
        trigger: Optional[str] = None,
        since: Optional[float] = None,
        include_test_runs: bool = True,
    ) -> list[TaskRun]:
        """History query for the CLI/API: newest first, optionally narrowed by status,
        trigger, time window and task (None = every routine)."""
        clauses: list[str] = []
        args: list[Any] = []
        if task_id:
            clauses.append("task_id=?")
            args.append(task_id)
        if since is not None:
            clauses.append("started_at>=?")
            args.append(since)
        sql = "SELECT data FROM task_runs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY started_at DESC"
        # Filter in Python for the JSON-only fields (status/trigger/test) so the query stays
        # schema-stable for rows written by older versions.
        out: list[TaskRun] = []
        with self._lock:
            rows = self._conn.execute(sql, tuple(args)).fetchall()
        for row in rows:
            run = TaskRun.from_dict(json.loads(row["data"]))
            if status and run.status != status:
                continue
            if trigger and run.trigger != trigger:
                continue
            if not include_test_runs and run.test_run:
                continue
            out.append(run)
            if len(out) >= max(0, limit):
                break
        return out

    def latest_run(self, task_id: str) -> Optional[TaskRun]:
        runs = self.runs(task_id, limit=1)
        return runs[0] if runs else None

    def consecutive_failures(self, task_id: str, *, limit: int = 20) -> int:
        """How many of the newest runs failed in a row (used to rebuild the stop-loss state
        from history, e.g. after a crash between the run and its summary)."""
        streak = 0
        for run in self.runs(task_id, limit=limit):
            if run.status == "error":
                streak += 1
            elif run.status in ("blocked", "running"):
                continue  # not a fresh failure; a blocked row is the stop-loss itself
            else:
                break
        return streak

    def running_runs(self) -> list[TaskRun]:
        """Runs still marked `running`. With the single-owner constraint (§6/§7.3) anything
        left in this state at process start is a crash leftover, not live work — except a
        run parked on a pending Inbox item, which is legitimately waiting for a human."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM task_runs ORDER BY started_at"
            ).fetchall()
        return [
            run
            for run in (TaskRun.from_dict(json.loads(r["data"])) for r in rows)
            if run.status == "running"
        ]

    def reap_interrupted(
        self, *, skip_sessions: Iterable[str] = (), reason: str = REAPED_ERROR
    ) -> list[TaskRun]:
        """Close runs that a process exit left `running` (plan §8 D2: no zombie rows).

        A run whose session still has a pending Inbox item is NOT reaped — that run is
        parked on a human answer and resumes through the normal durable-resume path.
        """
        skip = set(skip_sessions)
        reaped: list[TaskRun] = []
        self._require_writable("reap_interrupted")
        for run in self.running_runs():
            if run.session_id in skip:
                continue
            run.status = "error"
            # "crashed" is the shared failure vocabulary's name for a run the process
            # abandoned (coworker.automation.models.FAILURE_KINDS) — keep the two in step.
            run.failure_kind = run.failure_kind or "crashed"
            run.error = run.error or reason
            run.finished_at = run.finished_at or _epoch_now()
            # Every terminal run explains its delivery state, including one that died before
            # delivery was ever attempted.
            if not run.delivery:
                run.delivery = [
                    {
                        "kind": "note",
                        "target": "-",
                        "status": "skipped",
                        "detail": "运行在投递前被中断（重启时回收），本次没有任何投递尝试",
                        "at": run.finished_at,
                    }
                ]
            self.add_run(run)
            reaped.append(run)
        return reaped

    def prune_runs(
        self,
        *,
        keep: int = DEFAULT_RUNS_KEEP,
        max_age_days: float = DEFAULT_RUNS_MAX_AGE_DAYS,
        dry_run: bool = False,
    ) -> dict:
        """Enforce the retention ceiling. Returns a report (what was/would be deleted) so the
        policy is visible, not a silent vacuum.

        Two independent bounds, both never touching the newest run of a task:
        * per task: at most `keep` newest runs survive;
        * global: runs older than `max_age_days` are dropped even under the cap.
        """
        cutoff = _epoch_now() - float(max_age_days) * 86400.0
        if not dry_run:
            self._require_writable("prune_runs")
        victims: list[str] = []
        per_task: dict[str, int] = {}
        with self._lock:
            for (task_id,) in self._conn.execute(
                "SELECT DISTINCT task_id FROM task_runs"
            ).fetchall():
                rows = self._conn.execute(
                    "SELECT run_id, started_at, data FROM task_runs WHERE task_id=? "
                    "ORDER BY started_at DESC",
                    (task_id,),
                ).fetchall()
                # Index 0 (the newest) is never pruned: it is the routine's current state.
                for index, row in enumerate(rows):
                    if index == 0:
                        continue
                    run = TaskRun.from_dict(json.loads(row["data"]))
                    over_cap = index >= keep
                    too_old = float(row["started_at"]) < cutoff
                    if not (over_cap or too_old):
                        continue
                    if run.status == "running":
                        continue  # never prune a run that never reached a terminal state
                    victims.append(row["run_id"])
                    per_task[task_id] = per_task.get(task_id, 0) + 1
            if not dry_run and victims:
                self._conn.executemany(
                    "DELETE FROM task_runs WHERE run_id=?",
                    [(run_id,) for run_id in victims],
                )
                self._conn.commit()
        return {
            "keep_per_task": keep,
            "max_age_days": max_age_days,
            "dry_run": dry_run,
            "deleted": 0 if dry_run else len(victims),
            "matched": len(victims),
            "per_task": per_task,
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()
