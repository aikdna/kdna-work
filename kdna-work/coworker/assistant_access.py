"""Application ownership for new Super Assistant conversations only.

A context is an in-memory freshness lease, not a login credential or OS sandbox.
Ordinary sessions retain their existing contract. Running turns may persist only
against their original immutable binding after revocation; they cannot continue.
"""
from __future__ import annotations

import secrets
import threading
from contextvars import ContextVar
from dataclasses import dataclass

from .super_assistant import AssistantIdentityError, SuperAssistantStore, authenticated_subject
from .tasks import task_id_from_item_id


@dataclass(frozen=True)
class AssistantLease:
    subject: str
    context: str


request_lease: ContextVar[AssistantLease | None] = ContextVar("assistant_request_lease", default=None)


class AssistantAccess:
    def __init__(self, manager):
        self.manager = manager
        self.store = SuperAssistantStore(manager.data_dir)
        self._lock = threading.RLock()
        self.subject = ""
        self.context = ""
        self.runtime_epoch = object()  # account lifecycle, never a GUI/remote credential
        self._listeners = set()
        self.process_shutdown = False
        from .assistant_device_grants import AssistantDeviceGrants
        self.device_grants = AssistantDeviceGrants(self)

    def invalidate(self, *, process_shutdown=False):
        with self._lock:
            notifications = self._invalidate_locked(process_shutdown=process_shutdown)
        self._notify_invalidated(*notifications)

    def _invalidate_locked(self, *, process_shutdown=False):
        self.process_shutdown = process_shutdown
        self.subject = self.context = ""
        self.runtime_epoch = object()
        return tuple(self.manager._engines.values()), tuple(self._listeners)

    @staticmethod
    def _notify_invalidated(engines, listeners):
        for engine in engines:
            if getattr(engine, "assistant_id", ""):
                engine.request_interrupt()
        for callback in listeners:
            try:
                callback()
            except RuntimeError:
                pass  # A closed event loop has no live recipient.

    def refresh(self) -> str:
        try:
            subject = authenticated_subject()
        except Exception:
            subject = ""
        notifications = None
        with self._lock:
            if subject != self.subject:
                if self.subject or self.context:
                    notifications = self._invalidate_locked()
                # Compare and publish together: another initial refresh must
                # retain the context that a naming form has already received.
                self.subject = subject
                self.context = secrets.token_urlsafe(24) if subject else ""
        if notifications is not None:
            # Interruption and listeners may cross threads; never call them
            # while holding the account lock.
            self._notify_invalidated(*notifications)
        return subject

    def context_for(self, subject: str) -> str:
        if self.refresh() != subject:
            raise AssistantIdentityError("account_context_changed")
        return self.context

    def authenticate(self, context: str, *, refresh=True) -> AssistantLease:
        if refresh:
            self.refresh()
        with self._lock:
            if not self.subject or not isinstance(context, str) or not self.context or not secrets.compare_digest(context, self.context):
                raise AssistantIdentityError("account_context_changed")
            return AssistantLease(self.subject, self.context)

    def live(self, lease) -> bool:
        with self._lock:
            return bool(lease and self.subject == lease.subject and self.context == lease.context and self.context)

    def binding(self, session_id: str) -> str:
        return self.manager.session_store.assistant_binding(session_id)

    def check(self, session_id: str, lease=None):
        runtime = getattr(self.manager, "assistant_project_runtime", None)
        if runtime and runtime.protected_session(session_id):
            from .projects import ProjectError
            try:
                runtime.read_session(session_id, lease if lease is not None else request_lease.get())
                return ""  # The execution member is distinct from its supervising assistant.
            except (ProjectError, OSError, ValueError) as exc:
                raise AssistantIdentityError("assistant_project_session_unavailable") from exc
        if self.manager._is_project_attempt(session_id):
            from .projects import ProjectError
            try:
                self.manager._reject_assistant_project_execution(session_id.split("#", 1)[0])
            except ProjectError as exc:
                raise AssistantIdentityError("assistant_project_execution_not_enabled") from exc
        lease = lease if lease is not None else request_lease.get()
        tasks = getattr(self.manager, "assistant_tasks", None)
        task = tasks.for_session(session_id) if tasks else None
        if task and not tasks.visible(task, lease):
            raise AssistantIdentityError("assistant_session_unavailable")
        identity_id = self.binding(session_id)
        if task and identity_id != task.assistant_binding.assistant_id:
            raise AssistantIdentityError("assistant_binding_mismatch")
        cached = self.manager._engines.get(session_id)
        if cached is not None and getattr(cached, "assistant_id", "") != identity_id:
            raise AssistantIdentityError("assistant_binding_mismatch")
        if not identity_id:
            return ""
        if not self.live(lease) or self.store.owner_for(identity_id) != lease.subject:
            raise AssistantIdentityError("assistant_session_unavailable")
        if self.manager.employees.get(identity_id) is not None:
            raise AssistantIdentityError("assistant_employee_id_conflict")
        return identity_id

    def visible(self, session_id: str, lease=None) -> bool:
        try:
            self.check(session_id, lease)
            return True
        except (AssistantIdentityError, OSError, ValueError):
            return False

    def check_save(self, session_id: str, engine):
        runtime = getattr(self.manager, "assistant_project_runtime", None)
        if runtime and runtime.protected_session(session_id):
            runtime.check_save(session_id, engine)
            return
        bound = self.binding(session_id)
        engine_id = getattr(engine, "assistant_id", "")
        if bound != engine_id:
            raise AssistantIdentityError("assistant_binding_mismatch")
        if bound:
            # Original actor, not the current account: a revoked turn may finish its
            # interrupted snapshot, never change owner or regain tool authority.
            permit = getattr(engine, "assistant_permit", None)
            if permit is not None:
                record = self.manager.tasks.durable_assistant(permit.task_id)
                if (record.assistant_binding != permit.binding or permit.binding.session_id != session_id
                        or permit.binding.assistant_id != bound):
                    raise AssistantIdentityError("assistant_binding_unavailable")
                return  # Original immutable actor may persist an interrupted snapshot.
            lease = getattr(engine, "assistant_lease", None)
            if not lease or self.store.owner_for(bound) != lease.subject:
                raise AssistantIdentityError("assistant_binding_unavailable")

    def listen(self, callback):
        with self._lock:
            self._listeners.add(callback)
        return lambda: self._listeners.discard(callback)

    def filter(self, value, lease=None):
        """Filter mixed read models/events by session ownership before serialization."""
        if isinstance(value, list):
            return [v for item in value if (v := self.filter(item, lease)) is not None]
        if isinstance(value, dict):
            tid = value.get("task_id") or task_id_from_item_id(value.get("item_id", ""))
            tasks = getattr(self.manager, "assistant_tasks", None)
            record = self.manager.tasks.get(tid) if tasks and isinstance(tid, str) else None
            if record and not tasks.visible(record, lease):
                return None
            sid = value.get("session_id")
            if isinstance(sid, str) and sid and not self.visible(sid, lease):
                return None
            out = {k: self.filter(v, lease) for k, v in value.items()}
            if "data" in value and isinstance(value["data"], dict) and out["data"] is None:
                return None
            return out
        return value
