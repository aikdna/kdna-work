"""Private local consent for a paired device to contact a named assistant.

This is NOT a task execution lease or a remote authentication endpoint. Only an
explicit local caller with a fresh AssistantAccess context may change consent.
The existing state-owner process lock owns this file; the class lock serializes
all service instances within that process. No token/provider path calls it.
"""
from __future__ import annotations

import json
import hashlib
import secrets
import re
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields

from .devices import DeviceAuthError
from .secrets import write_private_text
from .super_assistant import AssistantIdentityError, authenticated_subject


class AssistantGrantError(AssistantIdentityError):
    """Named internal refusal; never includes another device/account's data."""


@dataclass(frozen=True)
class AssistantDeviceGrant:
    id: str
    version: int
    subject: str
    assistant_id: str
    device_id: str
    pairing_fingerprint: str
    created_at: float
    revoked_at: float = 0.0


class AssistantDeviceGrants:
    _lock = threading.RLock()

    def __init__(self, access):
        self._changed = lambda device_id: None
        self.access = access
        self.directory = access.manager.data_dir / "assistant-device-grants"
        self.path = self.directory / "consents.json"
        self.marker = self.directory / "initialized"

    def _read(self) -> dict[str, AssistantDeviceGrant]:
        if not self.path.exists() and not self.marker.exists():
            return {}
        try:
            if not self.marker.is_file():
                raise ValueError("missing marker")
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if set(raw) != {"schema", "grants"} or type(raw["schema"]) is not int or raw["schema"] != 1 or not isinstance(raw["grants"], list):
                raise ValueError("invalid schema")
            rows = {}
            ids = set()
            expected = {field.name for field in fields(AssistantDeviceGrant)}
            for item in raw["grants"]:
                if not isinstance(item, dict) or set(item) != expected:
                    raise ValueError("invalid record")
                grant = AssistantDeviceGrant(**item)
                if (any(not isinstance(item[key], str) or not item[key] for key in
                        ("id", "subject", "assistant_id", "device_id", "pairing_fingerprint"))
                        or type(grant.version) is not int or grant.version < 1
                        or type(grant.created_at) not in (float, int) or not 0 < grant.created_at < float("inf")
                        or type(grant.revoked_at) not in (float, int) or not 0 <= grant.revoked_at < float("inf")
                        or (grant.revoked_at and grant.revoked_at < grant.created_at)
                        or grant.device_id in rows or grant.id in ids):
                    raise ValueError("invalid record")
                rows[grant.device_id] = grant
                ids.add(grant.id)
            return rows
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise AssistantGrantError("assistant_grant_store_unavailable") from exc

    def _write(self, rows):
        try:
            if not self.marker.exists():
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.chmod(self.directory, 0o700)
                # Marker precedes the first write: an interrupted initialization
                # fails closed instead of pretending a former consent never existed.
                fd = os.open(self.marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            write_private_text(self.path, json.dumps({"schema": 1, "grants": [
                asdict(row) for row in rows.values()
            ]}, ensure_ascii=False, indent=2))
        except OSError as exc:
            raise AssistantGrantError("assistant_grant_write_failed") from exc

    @contextmanager
    def _scope(self, device_id: str, context: str, *, require_active=True):
        lease = self.access.authenticate(context)
        with self._subject_scope(device_id, lease.subject, lease=lease, require_active=require_active) as binding:
            yield binding

    @contextmanager
    def _subject_scope(self, device_id: str, subject: str, *, lease=None, require_active=True):
        if not isinstance(device_id, str) or not device_id:
            raise AssistantGrantError("assistant_device_unavailable")
        access = self.access
        # Lock order: local account freshness -> pairing -> consent. Logout's
        # invalidate completes after this local operation, never halfway through.
        with access._lock:
            if ((lease is not None and not access.live(lease)) or not subject
                    or access.subject != subject or authenticated_subject() != subject):
                raise AssistantGrantError("account_context_changed")
            identity = access.store.get(subject)
            if identity is None or access.store.owner_for(identity["id"]) != subject:
                raise AssistantGrantError("identity_missing")
            if access.manager.employees.get(identity["id"]) is not None:
                raise AssistantGrantError("assistant_employee_id_conflict")
            try:
                with access.manager.devices.assistant_pairing(device_id, subject, require_active=require_active) as fingerprint:
                    with self._lock:
                        yield subject, identity["id"], fingerprint
            except DeviceAuthError as exc:
                raise AssistantGrantError(exc.code) from exc

    @contextmanager
    def _current(self, device_id: str):
        """Internal runtime validation, without creating consent or a GUI lease.

        Caller must separately authenticate the device/request and bind a task.
        Keeping these locks held makes consent checking + task admission atomic
        with local revoke/re-pair/account invalidation in the state owner.
        """
        subject = self.access.refresh()
        with self._subject_scope(device_id, subject) as (subject, assistant_id, fingerprint):
            grant = self._read().get(device_id)
            if not grant or grant.revoked_at or not self._matches(grant, subject, assistant_id, fingerprint):
                raise AssistantGrantError("assistant_grant_unavailable")
            yield grant

    @staticmethod
    def _matches(grant, subject, assistant_id, fingerprint):
        return (grant.subject, grant.assistant_id, grant.pairing_fingerprint) == (subject, assistant_id, fingerprint)

    def create(self, device_id: str, context: str) -> AssistantDeviceGrant:
        """Explicit local consent only. Exact active retries return the same ID."""
        with self._scope(device_id, context) as (subject, assistant_id, fingerprint):
            rows = self._read()
            old = rows.get(device_id)
            if old and not old.revoked_at and self._matches(old, subject, assistant_id, fingerprint):
                return old
            grant = AssistantDeviceGrant("ag-" + uuid.uuid4().hex, old.version + 1 if old else 1,
                                         subject, assistant_id, device_id, fingerprint, time.time())
            rows[device_id] = grant
            self._changed(device_id)
            self._write(rows)
            return grant

    def lookup(self, device_id: str, context: str) -> AssistantDeviceGrant | None:
        """Current usable consent, or None only when never granted/revoked.

        A changed pairing/identity is a named refusal, not fallback authority.
        This lookup still needs local authentication; it is not a phone API.
        """
        with self._scope(device_id, context) as (subject, assistant_id, fingerprint):
            grant = self._read().get(device_id)
            if grant is None:
                return None
            if not self._matches(grant, subject, assistant_id, fingerprint):
                raise AssistantGrantError("assistant_grant_binding_changed")
            return None if grant.revoked_at else grant

    def check(self, device_id: str, context: str, grant_id: str) -> AssistantDeviceGrant:
        grant = self.lookup(device_id, context)
        if not grant or not grant_id or grant.id != grant_id:
            raise AssistantGrantError("assistant_grant_unavailable")
        return grant

    def revoke(self, device_id: str, context: str, grant_id: str) -> None:
        """CAS-like revoke: a late old click cannot revoke a newer consent.

        Revocation remains possible after device revocation/key replacement,
        provided its current account is still ours and the exact consent matches.
        """
        with self._scope(device_id, context, require_active=False) as (subject, assistant_id, _):
            rows = self._read()
            grant = rows.get(device_id)
            if not grant or grant.id != grant_id or (grant.subject, grant.assistant_id) != (subject, assistant_id):
                raise AssistantGrantError("assistant_grant_unavailable")
            if not grant.revoked_at:
                self._changed(device_id)
                rows[device_id] = AssistantDeviceGrant(**{**asdict(grant), "revoked_at": time.time()})
                self._write(rows)

    def _projection(self, device_id, binding):
        """Only call under the account -> pairing -> consent lock scope."""
        subject, assistant_id, fingerprint = binding
        device = self.access.manager.devices.get(device_id)
        grant = self._read().get(device_id)
        consent = ("ungranted" if grant is None else "revoked" if grant.revoked_at else
                   "authorized" if device.state == "active" and self._matches(grant, *binding)
                   else "expired")
        revision = hashlib.sha256(json.dumps([
            subject, assistant_id, fingerprint, device.state,
            asdict(grant) if grant else None,
        ], sort_keys=True).encode()).hexdigest()
        return {"device_id": device_id, "display_name": device.display_name,
                "platform": device.platform, "state": device.state,
                "consent_state": consent, "revision": revision}

    @contextmanager
    def observed(self, device_id, context, revision, *, require_active=True):
        with self._scope(device_id, context, require_active=require_active) as binding:
            projection = self._projection(device_id, binding)
            if (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision)
                    or not secrets.compare_digest(revision, projection["revision"])):
                raise AssistantGrantError("assistant_device_revision_changed")
            yield binding

    def devices_view(self, context):
        lease = self.access.authenticate(context)
        rows = []
        with self.access._lock:
            if not self.access.live(lease):
                raise AssistantGrantError("account_context_changed")
            with self.access.manager.devices._lock:
                for device in self.access.manager.devices.list():
                    if device.account_id == lease.subject:
                        with self._scope(device.device_id, context, require_active=False) as binding:
                            rows.append(self._projection(device.device_id, binding))
        return rows

    def change_observed(self, device_id, context, revision, *, revoke=False):
        # The observation and mutation share the same reentrant lock domain;
        # never authorize a newer pairing between checking and writing consent.
        with self.observed(device_id, context, revision, require_active=not revoke) as binding:
            if revoke:
                grant = self._read().get(device_id)
                if grant is None:
                    raise AssistantGrantError("assistant_grant_unavailable")
                self.revoke(device_id, context, grant.id)
            else:
                self.create(device_id, context)
            return self._projection(device_id, binding)
