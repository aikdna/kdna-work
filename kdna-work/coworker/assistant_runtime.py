"""Explicit, process-local assistant task execution. No ingress or restart replay.

Uses the existing task/session/Inbox/outbound records. The permit controls running;
terminal delivery separately checks the original durable device consent. Guards
are application boundaries, not an OS sandbox or rollback of completed actions.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from .super_assistant import AssistantIdentityError
from .tasks import TaskRefused, TERMINAL_STATES
from .task_runner import last_assistant_text

logger = logging.getLogger(__name__)


@dataclass
class _OwnedRun:
    permit: object
    job: asyncio.Task | None = None
    released: bool = False


class GuardedProvider:
    """Cover main, caption, reviewer and compaction calls through the same provider."""
    def __init__(self, provider, check, fast):
        self._provider, self._check, self._fast = provider, check, fast

    def __getattr__(self, name):
        return getattr(self._provider, name)

    def complete(self, **kwargs):
        self._check()
        result = self._provider.complete(**kwargs)
        self._fast()
        return result

    def stream(self, **kwargs):
        self._check()
        for chunk in self._provider.stream(**kwargs):
            self._fast()
            yield chunk


class AssistantRuntime:
    def __init__(self, manager):
        self.manager = manager
        self.service = manager.assistant_tasks
        self.jobs = {}  # owned also by the existing TaskRunner registry
        self.settlements = {}  # committed local stops, owned until cleanup + delivery finish
        self.invalid = set()
        self._remove_listener = manager.assistant_access.listen(self.invalidate)
        manager.devices._assistant_changed = self.invalidate_device
        manager.assistant_access.device_grants._changed = self.invalidate_device
        manager.mobile_relay.authorize_private = self.authorize_delivery
        manager.mobile_relay.visible_private = self.visible_delivery
        manager.mobile_relay.resolve_private = self.resolve_delivery
        # No in-memory permission survives a process restart, even at a prompt.
        for record in manager.tasks.list():
            if (record.assistant_binding and record.state == "queued" and record.source == "desktop"):
                manager.tasks.mark_failed(record.task_id, failure_kind="assistant_desktop_not_started",
                                          error="进程已重启；电脑发起的任务未启动，请重新发起")
                manager.tasks.note(record.task_id, "assistant_delivery_retired", "process_restart")
            if record.assistant_binding and record.state == "running":
                manager.tasks.mark_failed(record.task_id, failure_kind="assistant_runtime_interrupted",
                                          error="运行进程已重启；本任务未自动恢复，请重新发起")
                manager.tasks.note(record.task_id, "assistant_delivery_retired", "process_restart")
                manager.inbox.resolve_session(record.session_id, "运行进程已重启，旧审批已失效")

    def provider(self, permit):
        return GuardedProvider(self.manager.provider, lambda: self.execution_check(permit),
                               lambda: self.fast_check(permit))

    def execution_check(self, permit):
        record = self.service.check(permit)
        if record.task_id not in self.jobs or not self.manager.is_running(record.session_id):
            raise TaskRefused("assistant_runtime_unavailable", "任务没有运行所有者")
        self.fast_check(permit)
        return record

    def fast_check(self, permit):
        # No account/keychain/file reads per token. Mutations interrupt immediately;
        # the task-owned monitor covers account expiry and damaged external files.
        if (permit.task_id in self.invalid or self.service._permits.get(permit.task_id) is not permit
                or permit.epoch is not self.manager.assistant_access.runtime_epoch):
            raise TaskRefused("assistant_task_permit_invalid", "助手任务许可已失效")

    def invalidate(self):
        if self.manager.assistant_access.process_shutdown:
            for task_id in tuple(self.jobs):
                self.retire(task_id)
        else:
            self.invalidate_device(None)

    def invalidate_device(self, device_id):
        for record in self.manager.tasks.list():
            settlement = self.settlements.get(record.task_id)
            active = (record.task_id in self.jobs or (settlement is not None and not settlement.done())
                      or self.manager.mobile_relay.has_private_pending(record.task_id))
            if active and record.assistant_binding and (device_id is None or record.device_id == device_id):
                try:
                    self.retire(record.task_id)
                except Exception:
                    # Revoking account/device consent must continue even if the
                    # task disk is unavailable. No private send may proceed.
                    self.manager.mobile_relay._private_write_failed = True

    def retire(self, task_id):
        self.invalid.add(task_id)
        record = self.manager.tasks.get(task_id)
        if record is None:
            return
        engine = self.manager._engines.get(record.session_id)
        if engine is not None:
            engine.request_interrupt()
        # Never rewrite a completed action as undone. Only unfinished runs cancel.
        try:
            if record.state not in TERMINAL_STATES:
                self.manager.tasks.mark_cancelled(task_id, by="authority", reason="原任务授权或运行生命周期已结束")
            if not any(n.get("kind") == "assistant_delivery_retired" for n in record.notes):
                self.manager.tasks.note(task_id, "assistant_delivery_retired", "authority_changed")
        finally:
            self.manager.mobile_relay.retire_private(task_id)

    def start(self, task_id):
        if task_id in self.jobs:
            self.service.check(self.service._permits.get(task_id))
            return self.jobs[task_id]
        record = self.manager.tasks.durable_assistant(task_id)
        if not self.manager.try_mark_running(record.session_id):
            raise TaskRefused("assistant_task_busy", "该任务会话正在运行")
        try:
            permit = self.service.claim(task_id)
            owner = _OwnedRun(permit)
            job = owner.job = asyncio.create_task(self.run(owner))
        except BaseException:
            self.manager.mark_idle(record.session_id)
            raise
        self.jobs[task_id] = job
        self.manager.task_runner._running[task_id] = job
        job.add_done_callback(lambda _: self._done(owner))
        return job

    def _release(self, owner):
        """Exactly this claim may release its resources, once, including before entry."""
        permit = owner.permit
        tid, sid = permit.task_id, permit.binding.session_id
        if owner.released or self.jobs.get(tid) is not owner.job:
            return
        owner.released = True
        current = self.service._permits.get(tid)
        engine = self.manager._engines.get(sid)
        # A late old completion must not drop a replacement claim/engine/lock.
        if current is not None and current is not permit:
            return
        if engine is not None and getattr(engine, "assistant_permit", None) is not permit:
            return
        self.manager._engines.pop(sid, None)
        if current is permit:
            self.service._permits.pop(tid)
        self.manager.mark_idle(sid)

    def _done(self, owner):
        tid = owner.permit.task_id
        if self.jobs.get(tid) is not owner.job:
            return
        try:
            if not owner.released:
                # Task.cancel before its first byte skips run's finally. The
                # synchronous done owner still retires an unclaimed outcome and
                # releases the claim; explicit desktop stops publish separately.
                record = self.manager.tasks.get(tid)
                try:
                    if record is None or record.state not in {"cancelled", "taken_over"}:
                        self.retire(tid)
                finally:
                    self._release(owner)
        finally:
            if self.jobs.get(tid) is owner.job:
                self.jobs.pop(tid)
            if self.manager.task_runner._running.get(tid) is owner.job:
                self.manager.task_runner._running.pop(tid)
                self.manager.task_runner._stop_reasons.pop(tid, None)

    def settle_stop(self, task_id, owned_job):
        """Adopt an already committed stop before the request can suspend/cancel.

        One process-owned task waits for the exact run and projects its terminal
        outcome. Request callers only shield-await it; close drains the registry.
        This is not a persistent replay queue or a new authority to send.
        """
        if task_id in self.settlements:
            return self.settlements[task_id]
        job = asyncio.create_task(self._settle_stop(task_id, owned_job))
        self.settlements[task_id] = job
        job.add_done_callback(lambda done: self._settlement_done(task_id, done))
        return job

    async def _settle_stop(self, task_id, owned_job):
        if owned_job is not None:
            await asyncio.gather(owned_job, return_exceptions=True)
        try:
            await self.manager._publish_task_result(task_id)
        except (TaskRefused, AssistantIdentityError):
            return False  # Original authority was revoked; never compensate by another route.
        return True

    def _settlement_done(self, task_id, job):
        if self.settlements.get(task_id) is not job:
            return
        self.settlements.pop(task_id)
        # Observe failures even when the request owner has disconnected. Keep a
        # code-only task note, never exception text or another account's data.
        if not job.cancelled() and (error := job.exception()) is not None:
            try:
                self.manager.tasks.note(task_id, "assistant_stop_settlement_failed", type(error).__name__)
            except Exception:
                logger.error("assistant stop settlement could not record failure")
            logger.error("assistant stop settlement failed: %s", type(error).__name__)

    async def monitor(self, permit):
        while True:
            await asyncio.sleep(.25)
            try:
                await asyncio.to_thread(self.service.check, permit)
            except Exception:
                self.retire(permit.task_id)
                return

    async def run(self, owner):
        permit = owner.permit
        sid, tid = permit.binding.session_id, permit.task_id
        engine = None
        monitor = asyncio.create_task(self.monitor(permit))
        succeeded = False
        try:
            record = self.service.check(permit)
            engine = self.manager.get_engine(sid, _assistant_permit=permit)
            self.manager._engines[sid] = engine
            status, failed = "", False
            async for event in engine.run(record.text):
                self.fast_check(permit)
                await self.manager.broadcast_session(sid, {"type": event.type.value, "data": event.data})
                if event.type.value in {"error", "interrupted"}:
                    failed = True
                if event.type.value == "turn_end":
                    status = (event.data or {}).get("status", "")
            self.service.check(permit)
            self.manager.save(sid, engine)  # A persistence failure must not publish success.
            text = last_assistant_text(engine.messages)
            with self.service.boundary(permit):
                if failed or status not in {"completed", "idle"} or not text.strip():
                    self.manager.tasks.mark_failed(tid, failure_kind="assistant_turn_failed", error="本轮未正常完成")
                else:
                    self.manager.tasks.mark_answered(tid, result_text=text, answered_via="task")
                succeeded = True
        except asyncio.CancelledError:
            if engine is not None:
                engine.request_interrupt()
            record = self.manager.tasks.get(tid)
            if record and record.state in {"cancelled", "taken_over"} and tid not in self.invalid:
                # A local stop may report its status to the original, STILL
                # authorized device; it must not deliver the old model output.
                try:
                    with self.service._scope(tid):
                        pass  # The desktop stop owner publishes after this job is settled.
                except Exception:
                    self.retire(tid)
            else:
                self.retire(tid)
        except Exception:
            self.retire(tid)
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
            try:
                if engine is not None and not succeeded:
                    executing = {call.id for call in engine._executing_tool_calls()}
                    for call in engine._unanswered_trailing_tool_calls():
                        if call.id not in executing:
                            engine._interrupted_tool(call)
                    self.manager.save(sid, engine)  # Preserve the original actor on interruption.
            except Exception:
                self.retire(tid)
                raise
            finally:
                self._release(owner)
        if succeeded:
            await self.manager._publish_task_result(tid)
        return self.manager.tasks.get(tid)

    def result_check(self, task_id):
        with self.service._scope(task_id) as record:
            if (record.state not in TERMINAL_STATES or task_id in self.invalid
                    or any(n.get("kind") == "assistant_delivery_retired" for n in record.notes)):
                raise TaskRefused("assistant_task_delivery_refused", "助手任务不可投递")
            return record

    def delivery_check(self, item_id, device_id):
        item = self.manager.inbox.get(item_id)
        record = self.service.for_session(item.session_id) if item else None
        if not record or record.device_id != device_id:
            raise TaskRefused("assistant_task_delivery_refused", "助手任务不可投递")
        if record.state == "running":
            permit = self.service._permits.get(record.task_id)
            self.service.check(permit)
            if record.task_id not in self.jobs:
                raise TaskRefused("assistant_runtime_unavailable", "运行已经结束")
        else:
            self.result_check(record.task_id)
            if item.kind != "notification":
                raise TaskRefused("assistant_runtime_unavailable", "旧审批不能恢复运行")
        return record

    def delivery_scope(self, item, target):
        record = self.service.for_session(item.session_id)
        if not record:
            return None
        self.delivery_check(item.id, target)
        return {"task_id": record.task_id, "item_id": item.id, "device_id": target}

    def resolve_delivery(self, key, device_id):
        parts = key.split("|")
        item = self.manager.inbox.get(parts[1]) if len(parts) > 2 else None
        record = self.service.for_session(item.session_id) if item else None
        if record:
            return {"task_id": record.task_id, "item_id": item.id, "device_id": device_id}
        return None

    def visible_delivery(self, scope):
        return isinstance(scope, dict) and self.service.visible(self.manager.tasks.get(scope.get("task_id")))

    def authorize_delivery(self, scope):
        if not isinstance(scope, dict) or set(scope) != {"task_id", "item_id", "device_id"}:
            raise TaskRefused("assistant_task_delivery_refused", "投递归属不可用")
        record = self.delivery_check(scope["item_id"], scope["device_id"])
        if record.task_id != scope["task_id"]:
            raise TaskRefused("assistant_task_delivery_refused", "投递归属不可用")

    def check_reply(self, item, *, via, device_id):
        record = self.service.for_session(item.session_id)
        if not record or record.task_id not in self.jobs or record.state != "running":
            raise TaskRefused("assistant_runtime_unavailable", "旧审批不能恢复运行，请重新发起任务")
        if via == "mobile":
            self.delivery_check(item.id, device_id)
        else:
            self.manager.assistant_access.check(item.session_id)
            self.service.check(self.service._permits.get(record.task_id))

    async def close(self):
        for task_id in tuple(self.jobs):
            self.retire(task_id)
        jobs = list(self.jobs.values())
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        settlements = list(self.settlements.values())
        if settlements:
            await asyncio.gather(*settlements, return_exceptions=True)
