"""Executing one dispatched task — an ordinary unattended turn, wrapped in the task lifecycle.

The runner owns no policy. It asks ``SessionManager`` for the engine the session would use anyway
(``get_engine``), drives one turn the same way a scheduled run does, and records what happened on
the task record. Everything the turn needs in order to *ask a human* is already wired by
``get_engine``: approvals, questions, directory grants and plan approvals all park as Inbox items
and mirror over the transports the item's routing already names. That is the whole point of
running a task here rather than in a bespoke loop — a task cannot grow its own approval path,
because it does not have one.

Two honest facts are recorded rather than smoothed over:

* **"the model is not configured" is a failure, not an empty answer** — a turn that cannot reach a
  provider ends ``failed`` with the classified ``failure_kind`` the rest of the product uses;
* **an approval that is still pending when the turn ends leaves the task unfinished**, so its state
  stays ``running`` and the note list says the run is waiting on a human, instead of reporting a
  result the model never produced.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Optional

from .automation.models import classify_failure
from .edge.judgment_authorization import has_mobile_judgment_authorization
from .events import EventType
from .projects.delivery import _declarations
from .recovery import DELIVERY_WRITE_TOOLS
from .task_judgment import KdnaTaskBindingError
from .tasks import (
    FAILURE_APPROVAL_DENIED,
    TASK_SOURCE_DESKTOP,
    TASK_SOURCE_MOBILE,
    TERMINAL_STATES,
    DispatchedTaskStore,
    TaskRecord,
    TaskRefused,
    task_session_id,
)

logger = logging.getLogger("coworker.task_runner")

#: Written on a task whose run produced no assistant text at all.
FAILURE_EMPTY_RESULT = "empty_result"
FAILURE_ARTIFACT_UNAVAILABLE = "artifact_unavailable"


def last_assistant_text(messages: list[dict[str, Any]]) -> str:
    """The turn's final assistant message, or ``""``. Same rule the automation runs use."""
    for msg in reversed(messages or []):
        if msg.get("role") == "assistant" and msg.get("content"):
            return str(msg["content"])
    return ""


def _enrich_workspace_judgment_meta(engine: Any, raw_meta: Any) -> Optional[dict[str, Any]]:
    """Copy execution-time ``kdna_active`` metadata and best-effort attach container digest."""
    if not isinstance(raw_meta, dict) or not raw_meta:
        return None
    meta = dict(raw_meta)
    if meta.get("digest"):
        return meta
    workspace = ""
    audit_ctx = getattr(engine, "audit_context", None)
    if isinstance(audit_ctx, dict):
        workspace = str(audit_ctx.get("workspace") or "")
    asset_path = meta.get("path")
    if workspace and isinstance(asset_path, str) and asset_path:
        try:
            ledger_path = Path(workspace) / ".coworker" / "kdna-activation.json"
            if ledger_path.is_file():
                ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
                assets = ledger.get("assets") if isinstance(ledger, dict) else None
                rec = assets.get(asset_path) if isinstance(assets, dict) else None
                if isinstance(rec, dict):
                    rec_asset_id = (rec.get("identity") or {}).get("asset_id") or rec.get("asset_id")
                    if not meta.get("asset_id") or not rec_asset_id or rec_asset_id == meta.get("asset_id"):
                        digest = (rec.get("identity") or {}).get("digest") or rec.get("digest")
                        if isinstance(digest, str) and digest:
                            meta["digest"] = digest
        except Exception:  # noqa: BLE001 -- best-effort read-only enrichment only
            pass
    return meta


class TaskRunner:
    """Drives dispatched tasks. One instance per manager; holds no per-task state itself."""

    def __init__(self, manager: Any, store: DispatchedTaskStore) -> None:
        self._manager = manager
        self._store = store
        self._running: dict[str, asyncio.Task] = {}
        #: Why a live run was stopped, keyed by task id. Set by :meth:`stop` and consumed by the
        #: cancelled branch below, so the task's own note list says "the owner took it over"
        #: instead of the generic word a bare cancellation would have to use.
        self._stop_reasons: dict[str, str] = {}

    # -- public surface ---------------------------------------------------------
    def start(self, task_id: str) -> Optional["asyncio.Task[TaskRecord]"]:
        """Begin a task's run in the background. Returns ``None`` for an unknown/terminal task."""
        record = self._store.get(task_id)
        self._refuse_assistant(record)
        if record is None or record.state in TERMINAL_STATES:
            return None
        if task_id in self._running:
            return self._running[task_id]
        job: "asyncio.Task[TaskRecord]" = asyncio.create_task(self.run(task_id))
        self._running[task_id] = job

        def _done(_job: "asyncio.Task[TaskRecord]", key: str = task_id) -> None:
            self._running.pop(key, None)

        job.add_done_callback(_done)
        return job

    def start_assistant(self, task_id):
        return self._manager.assistant_runtime.start(task_id)

    def running(self) -> list[str]:
        return sorted(self._running)

    def stop(self, task_id: str, *, reason: str = "stopped") -> bool:
        """Stop a live run of one task. Returns whether a running job was actually cancelled.

        This is *not* a state machine: it does not decide what the task becomes -- the caller
        records that through the store, so "who ended this and why" stays in one place. A task with
        no job in flight (queued, already settled, or never started) reports ``False`` and is left
        alone.
        """
        job = self._running.get(task_id)
        if job is None or job.done():
            return False
        self._stop_reasons[task_id] = str(reason or "stopped")
        job.cancel()
        return True

    async def run(self, task_id: str) -> TaskRecord:
        """Execute one task to a terminal state (or to "waiting on a human")."""
        record = self._store.get(task_id)
        self._refuse_assistant(record)
        if record is None:
            raise KeyError(task_id)
        if record.state in TERMINAL_STATES:
            return record
        session_id = task_session_id(record.task_id)
        # Inbox resolution and interactive delivery share this session claim.
        # A live task waiting for approval already owns the turn.
        if not self._manager.try_mark_running(session_id):
            return self._store.get(task_id) or record
        try:
            return await self._run_once(record, session_id)
        finally:
            try:
                if has_mobile_judgment_authorization(record):
                    engine = self._manager._engines.pop(session_id, None)
                    if engine is not None:
                        engine.release_task_judgment()
            finally:
                self._manager.mark_idle(session_id, run_idle_hooks=False)

    # -- the run ----------------------------------------------------------------
    async def _run_once(self, record: TaskRecord, session_id: str) -> TaskRecord:
        self._refuse_assistant(record)
        # F3-1: a selected task re-reads its judgments on a worker thread and verifies
        # every recorded hash before the engine exists. A failure is the task's own
        # outcome; it never falls back to the workspace's legacy active capsule.
        task_kdna_context = None
        if record.judgment_binding is not None:
            try:
                kwargs = {"mobile_execution": True} if has_mobile_judgment_authorization(record) else {}
                task_kdna_context = await asyncio.to_thread(
                    self._manager.prepare_task_kdna_context, record.task_id, **kwargs,
                )
            except KdnaTaskBindingError as exc:
                return self._fail(
                    record.task_id,
                    failure_kind="kdna_binding_unavailable",
                    error=f"{exc.code}: {exc.message}",
                )
        # The session id is derived from the task, so a retry continues the same thread and the
        # same workspace: a re-dispatch is a resumption, never a second parallel conversation.
        try:
            engine = self._manager.get_engine(
                session_id, agent="code", task_kdna_context=task_kdna_context
            )
        except KdnaTaskBindingError as exc:
            return self._fail(
                record.task_id,
                failure_kind="kdna_binding_unavailable",
                error=f"{exc.code}: {exc.message}",
            )
        if engine is None:
            return self._fail(
                record.task_id,
                failure_kind="no_workspace",
                error="这条任务没有可用的工作目录：对话类员工需要一个文件夹才能执行",
            )
        if has_mobile_judgment_authorization(record) and (
                not task_kdna_context or engine.kdna_active != task_kdna_context.get("meta")):
            return self._fail(record.task_id, failure_kind="kdna_binding_unavailable",
                              error="The phone task's authorized judgment was not loaded.")
        attempt = task_kdna_context.get("attempt") if task_kdna_context else None
        self._store.mark_running(record.task_id, session_id=session_id, attempt=attempt)
        # E4: when a task runs without an explicit task-level judgment binding (such as a mobile
        # dispatch), record the exact workspace judgment active on the engine at run time so the
        # desktop detail view preserves this turn's truth even after workspace changes or restarts.
        if record.judgment_binding is None:
            active_meta = _enrich_workspace_judgment_meta(
                engine, getattr(engine, "kdna_active", None)
            )
            if active_meta is not None:
                self._store.record_workspace_judgment(
                    record.task_id, active_meta, session_id=session_id
                )
        self._manager._engines[session_id] = engine
        failure: Optional[str] = None
        status = "unknown"
        write_ledger = getattr(engine, "provenance", None)
        write_step_before = write_ledger.high_step if write_ledger is not None else 0
        refused_write = False
        try:
            async for event in engine.run(record.text):
                await self._manager.broadcast_session(
                    session_id, {"type": event.type.value, "data": event.data}
                )
                if event.type.value == EventType.TURN_START.value:
                    if record.judgment_binding is None:
                        turn_kdna = _enrich_workspace_judgment_meta(
                            engine, (event.data or {}).get("kdna")
                        )
                        if turn_kdna is not None:
                            self._store.record_workspace_judgment(
                                record.task_id, turn_kdna, session_id=session_id
                            )
                elif event.type.value == EventType.ERROR.value:
                    failure = str((event.data or {}).get("error") or "任务执行报错")
                elif event.type.value == EventType.INTERRUPTED.value:
                    failure = "任务执行被中断"
                elif event.type.value == EventType.TURN_END.value:
                    status = str((event.data or {}).get("status") or "unknown")
                elif event.type.value == EventType.TOOL_FINISHED.value:
                    outcome = event.data or {}
                    refused_write |= (outcome.get("approval_denied") is True
                                      and outcome.get("name") in DELIVERY_WRITE_TOOLS)
        except asyncio.CancelledError:
            # Stage 10: the owner stopped this run (takeover / cancel). The *reason* is recorded
            # here, the terminal state is recorded by whoever stopped it -- one fact, one owner.
            self._store.note(
                record.task_id, "stopped", self._stop_reasons.pop(record.task_id, "stopped")
            )
            raise
        except Exception as exc:  # noqa: BLE001 -- a task failure is a recorded outcome
            logger.exception("task %s run failed", record.task_id)
            failure = str(exc) or type(exc).__name__
        finally:
            try:
                self._manager.save(session_id, engine)
                # 阶段 10: the task's thread is a real session, and it says where it came from.
                # Recorded once the row exists (``set_origin`` is an UPDATE) and only for a
                # dispatch that came in over the edge -- the desktop's own entry is an ordinary
                # session origin and wears no device marker.
                source = record.source or (TASK_SOURCE_MOBILE if record.device_id else TASK_SOURCE_DESKTOP)
                if source == TASK_SOURCE_MOBILE and record.device_id:
                    self._manager.session_store.set_origin(
                        session_id, TASK_SOURCE_MOBILE, record.device_name or ""
                    )
            except Exception:  # noqa: BLE001 -- persistence failure must not lose the outcome
                logger.exception("task %s could not persist its session", record.task_id)

        if failure or status not in {"completed", "idle"}:
            error = failure or f"任务没有正常收尾（turn_end={status}）"
            return self._fail(record.task_id, failure_kind=classify_failure(error), error=error)
        text = last_assistant_text(engine.messages)
        # A declaration names a candidate output. Only the host can establish
        # whether the target exists and whether this turn itself wrote it.
        try:
            links = _declarations(text)
            targets = [self._manager._artifact_target(session_id, link, allow_dir=True)[0] for link in links]
            artifact_missing = any(target is None for target in targets)
        except (OSError, ValueError, RuntimeError):
            targets, artifact_missing = [], True
        written = {
            write.target for write in write_ledger.records()
            if write.session_id == session_id and write.step > write_step_before and write.sha256
        } if refused_write and write_ledger is not None else set()
        if refused_write and (not text.strip() or artifact_missing
                              or (targets and not written.intersection(map(str, targets)))):
            return self._fail(record.task_id, failure_kind=FAILURE_APPROVAL_DENIED,
                              error="文件操作未获批准，这一步未执行。如需修改，可以新建任务并重新审批。")
        if artifact_missing:
            return self._fail(record.task_id, failure_kind=FAILURE_ARTIFACT_UNAVAILABLE,
                              error="答复中的成果文件无法打开。可在会话中核对文件后重新生成。")
        if not text.strip():
            return self._fail(
                record.task_id,
                failure_kind=FAILURE_EMPTY_RESULT,
                error="这一轮没有产出任何回答文本",
            )
        # A text reply remains readable even when saving a file was refused.
        # Report the reply and the refusal without claiming a file was delivered.
        updated = self._store.mark_answered(record.task_id, result_text=text, answered_via="task",
                                            file_operation_denied=refused_write and not targets)
        return updated or record

    def _refuse_assistant(self, record):
        if record is not None and (self._store.is_assistant(record.task_id)
                or self._manager.session_store.assistant_binding(task_session_id(record.task_id))):
            raise TaskRefused("assistant_task_runtime_not_enabled", "助手手机运行尚未启用")

    def _fail(self, task_id: str, *, failure_kind: str, error: str) -> TaskRecord:
        """Record a terminal failure and hand the caller something to return.

        ``mark_failed`` only returns ``None`` for a task that is not in the store at all; the
        caller always has the record it passed in, so this can never hand back ``None``.
        """
        updated = self._store.mark_failed(task_id, failure_kind=failure_kind, error=error)
        if updated is not None:
            return updated
        fallback = self._store.get(task_id)
        if fallback is None:  # pragma: no cover - the caller looked the record up already
            raise KeyError(task_id)
        return fallback


__all__ = ["FAILURE_EMPTY_RESULT", "TaskRunner", "last_assistant_text"]
