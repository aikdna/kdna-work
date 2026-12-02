"""Assistant task admission and one-shot permission in the existing task/session stores.

Local phone-contact dispatch explicitly opts in; ordinary mobile ingress does not.
Execution and Inbox delivery remain owned by the guarded assistant runtime.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass

from .assistant_access import request_lease
from .devices import DeviceAuthError
from .edge.wire import is_sealed
from .mobile_relay import check_inbound_frame, decode_task_payload, KIND_ANSWER
from .sessions import SessionRecord
from .super_assistant import AssistantIdentityError
from .tasks import (
    AssistantTaskBinding, TaskRefused, STATE_QUEUED, STATE_RUNNING,
    TASK_SESSION_PREFIX, TASK_SOURCE_MOBILE, TASK_SOURCE_DESKTOP, check_task_payload,
    task_id_from_item_id, task_session_id,
)


@dataclass(frozen=True, eq=False, repr=False)
class AssistantTaskPermit:
    task_id: str
    binding: AssistantTaskBinding
    epoch: object


class AssistantTasks:
    def __init__(self, manager):
        self.manager = manager
        self.access = manager.assistant_access
        self.store = manager.tasks
        self._permits: dict[str, AssistantTaskPermit] = {}

    @staticmethod
    def _refuse(code="assistant_task_unavailable"):
        raise TaskRefused(code, "助手任务不可用")

    @staticmethod
    def _binding(grant, task_id):
        return AssistantTaskBinding(grant.subject, grant.assistant_id, grant.device_id,
                                    grant.id, grant.pairing_fingerprint, task_session_id(task_id))

    def _new_session(self, sid):
        sessions = self.manager.session_store
        with sessions._lock:
            if (sessions.load(sid) is not None or sessions._file(sid).exists()
                    or sid in self.manager._engines):
                self._refuse("assistant_task_session_collision")

    def _session(self, record, *, prepare=False):
        sessions = self.manager.session_store
        bound = record.assistant_binding
        with sessions._lock:
            thread = sessions.load(bound.session_id)
            if thread is None:
                if not prepare or record.assistant_prepared:
                    self._refuse("assistant_task_session_unavailable")
                self._new_session(bound.session_id)
                sessions.create_assistant_session(SessionRecord(
                    bound.session_id, "", self.manager.model, self.manager.mode.value,
                    agent="cowork", assistant_id=bound.assistant_id,
                ))
            elif thread.assistant_id != bound.assistant_id or thread.employee_id:
                self._refuse("assistant_task_session_collision")
            cached = self.manager._engines.get(bound.session_id)
            if cached is not None:
                # A cached engine belongs only to this exact active runtime permit.
                permit = self._permits.get(record.task_id)
                if (permit is None or getattr(cached, "assistant_permit", None) is not permit
                        or getattr(cached, "assistant_id", "") != bound.assistant_id):
                    self._refuse("assistant_task_cached_engine_refused")

    def admit(self, frame):
        """Explicit internal entry. Reuses device/edge/frame/payload gates, never starts.

        Return a private persisted TaskRecord + created bit to the local caller;
        do not serialize this return value onto an ordinary mobile response.
        """
        if is_sealed(frame):
            frame = self.manager.edge.open_inbound(frame)
        try:
            device = self.manager.devices.authorize_frame(frame)
        except DeviceAuthError as exc:
            raise TaskRefused(exc.code, "助手任务设备认证失败") from exc
        ok, code, _reason = check_inbound_frame(frame)
        if not ok or frame.get("kind") != KIND_ANSWER:
            self._refuse(code or "malformed_frame")
        payload = decode_task_payload(frame.get("resolution", ""))
        ok, code, _reason = check_task_payload(payload)
        if not ok or payload["task_id"] != task_id_from_item_id(frame.get("item_id", "")):
            self._refuse(code or "malformed_frame")
        with self.access.device_grants._current(device.device_id) as grant:
            binding = self._binding(grant, payload["task_id"])
            with self.store._lock, self.manager.session_store._lock:
                record, created = self.store._accept_assistant(
                    binding=binding, preflight=lambda: self._new_session(binding.session_id),
                    task_id=payload["task_id"], text=payload["text"], device_id=device.device_id,
                    device_name=device.display_name, nonce=payload.get("nonce", ""), source=TASK_SOURCE_MOBILE,
                )
                record = self.store.durable_assistant(record.task_id)
                self._session(record, prepare=True)
                self.store._prepare_assistant(record.task_id)
                return self.store.durable_assistant(record.task_id), created

    def admit_desktop(self, *, device_id, context, revision, task_id, text):
        """Local explicit dispatch. Device is the recipient, never the caller."""
        payload = {"v": 1, "task_id": task_id, "text": text, "nonce": task_id}
        ok, code, _ = check_task_payload(payload)
        if not ok:
            self._refuse(code)
        grants = self.access.device_grants
        with grants.observed(device_id, context, revision):
            with grants._current(device_id) as grant:
                binding = self._binding(grant, task_id)
                with self.store._lock, self.manager.session_store._lock:
                    record, created = self.store._accept_assistant(
                        binding=binding, preflight=lambda: self._new_session(binding.session_id),
                        task_id=task_id, text=text, device_id=device_id,
                        device_name=self.manager.devices.get(device_id).display_name,
                        nonce=task_id, source=TASK_SOURCE_DESKTOP,
                    )
                    record = self.store.durable_assistant(task_id)
                    if not created and not record.assistant_prepared:
                        return record, False  # Never repair/replay a failed earlier submission.
                    # Only our newly created record may be failed if preparation
                    # cannot finish. A colliding/retried record is never rewritten.
                    try:
                        self._session(record, prepare=True)
                        self.store._prepare_assistant(task_id)
                    except Exception:
                        if created:
                            self.store.mark_failed(task_id, failure_kind="assistant_task_prepare_failed",
                                                   error="任务准备失败，未启动执行")
                        raise
                    return self.store.durable_assistant(task_id), created

    @contextmanager
    def _scope(self, task_id):
        record = self.store.get(task_id)
        if record is None or record.assistant_binding is None:
            self._refuse()
        with self.access.device_grants._current(record.device_id) as grant:
            with self.store._lock, self.manager.session_store._lock:
                record = self.store.durable_assistant(task_id)
                if record.assistant_binding != self._binding(grant, task_id):
                    self._refuse("assistant_task_binding_changed")
                if not record.assistant_prepared:
                    self._refuse("assistant_task_not_prepared")
                self._session(record)
                yield record

    def claim(self, task_id) -> AssistantTaskPermit:
        """One explicit claim. Queued/unclaimed only, no automatic restart/resume."""
        with self._scope(task_id) as record:
            if task_id in self._permits or record.state != STATE_QUEUED or record.attempts:
                self._refuse("assistant_task_already_claimed")
            self.store.mark_running(task_id, session_id=record.assistant_binding.session_id)
            self.store.durable_assistant(task_id)
            permit = AssistantTaskPermit(task_id, record.assistant_binding, self.access.runtime_epoch)
            self._permits[task_id] = permit
            return permit

    def _check(self, permit, record):
        if (not isinstance(permit, AssistantTaskPermit)
                or self._permits.get(record.task_id) is not permit
                or permit.epoch is not self.access.runtime_epoch
                or permit.binding != record.assistant_binding
                or record.state != STATE_RUNNING or record.attempts != 1):
            self._refuse("assistant_task_permit_invalid")

    @contextmanager
    def boundary(self, permit):
        """Narrow synchronous synthetic boundary, not permission to launch a provider.

        Holds account/device/grant/task locks while the caller checks a bounded
        action. Future streaming execution must wire invalidation/approval/output
        at each actual boundary, not hold these locks during a model call.
        """
        if not isinstance(permit, AssistantTaskPermit):
            self._refuse("assistant_task_permit_invalid")
        with self._scope(permit.task_id) as record:
            self._check(permit, record)
            yield record

    def check(self, permit):
        with self.boundary(permit) as record:
            return record

    def finish(self, permit):
        """Close this foundation-only claim, without claiming work was produced.

        No provider has been started by this service; use the existing cancelled
        terminal state. Expired/changed authority cannot finish or resurrect it.
        """
        with self.boundary(permit) as record:
            self.store.mark_cancelled(record.task_id, by="internal", reason="内部运行许可已关闭")
            self.store.durable_assistant(record.task_id)
            self._permits.pop(record.task_id, None)

    def visible(self, record, lease=None):
        if record is None:
            return False
        if not record.assistant_binding:
            return not self.store.is_assistant(record.task_id)
        lease = request_lease.get() if lease is None else lease
        try:
            record = self.store.durable_assistant(record.task_id)
            binding = record.assistant_binding
            if (not self.access.live(lease) or binding.subject != lease.subject
                    or self.access.store.owner_for(binding.assistant_id) != lease.subject
                    or self.manager.employees.get(binding.assistant_id) is not None):
                return False
            # Preparation failures remain private even before a session row exists.
            return True
        except (TaskRefused, AssistantIdentityError, OSError, ValueError):
            return False

    def for_session(self, sid):
        if not isinstance(sid, str) or not sid.startswith(TASK_SESSION_PREFIX):
            return None
        record = self.store.get(sid[len(TASK_SESSION_PREFIX):])
        return record if record and self.store.is_assistant(record.task_id) else None
