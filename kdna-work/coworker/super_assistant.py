"""Local, account-bound Super Assistant identity. No execution or KDNA authority.

The account service remains the identity authority. This store accepts its stable
subject only from the server, never from an HTTP body. SQLite serializes competing
create/rename requests; the identity does not live in the ordinary employee roster.
"""
from __future__ import annotations

import os
import sqlite3
import time
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path


LOCAL_DEFAULT_SUBJECT = "local:default"


class AssistantIdentityError(ValueError):
    pass


class SuperAssistantStore:
    _initialization_lock = threading.RLock()
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.path = self.directory / "super-assistant.sqlite3"
        self.marker = self.directory / "super-assistant.initialized"

    @contextmanager
    def _connect(self):
        with self._initialization_lock:
            with self._locked_connection() as connection:
                yield connection

    @contextmanager
    def _locked_connection(self):
        if self.marker.exists() and not self.path.exists():
            raise AssistantIdentityError("identity_store_missing")
        self.directory.mkdir(parents=True, exist_ok=True)
        # Exclusive create avoids ever opening a newly created database with a
        # permissive umask. Existing files are not silently replaced or repaired.
        created = False
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            created = True
            fd = os.open(self.marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except FileExistsError:
            pass
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            if created:
                connection.execute("CREATE TABLE identity (subject TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL, name TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL)")
                connection.execute("PRAGMA user_version=1")
            else:
                columns = connection.execute("PRAGMA table_info(identity)").fetchall()
                if (connection.execute("PRAGMA user_version").fetchone()[0] != 1
                        or [c[1] for c in columns] != ["subject", "id", "name", "created_at", "updated_at"]
                        or not columns[0][5]
                        or connection.execute("PRAGMA quick_check").fetchone()[0] != "ok"):
                    raise AssistantIdentityError("identity_store_unavailable")
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _view(row):
        if row is None:
            return None
        return dict(zip(("id", "name", "created_at", "updated_at"), row))

    def get(self, subject: str):
        if not subject:
            raise AssistantIdentityError("authentication_required")
        if not self.path.exists() and not self.marker.exists():
            return None
        try:
            with self._connect() as db:
                return self._view(db.execute("SELECT id,name,created_at,updated_at FROM identity WHERE subject=?", (subject,)).fetchone())
        except sqlite3.Error as exc:
            raise AssistantIdentityError("identity_store_unavailable") from exc

    def owner_for(self, identity_id: str) -> str:
        """Server-only lookup; absent/corrupt identity never becomes ordinary authority."""
        if not self.path.exists():
            raise AssistantIdentityError("identity_store_missing")
        try:
            with self._connect() as db:
                row = db.execute("SELECT subject FROM identity WHERE id=?", (identity_id,)).fetchone()
            if not row:
                raise AssistantIdentityError("identity_missing")
            return row[0]
        except sqlite3.Error as exc:
            raise AssistantIdentityError("identity_store_unavailable") from exc

    def save(self, subject: str, name: str, *, rename: bool = False, identity_id: str = ""):
        if not subject:
            raise AssistantIdentityError("authentication_required")
        if not isinstance(name, str) or not (1 <= len(name.strip()) <= 48) or any(ord(c) < 32 for c in name):
            raise AssistantIdentityError("invalid_name")
        name = name.strip()
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT id,name,created_at,updated_at FROM identity WHERE subject=?", (subject,)).fetchone()
                now = time.time()
                if row:
                    if rename:
                        if identity_id != row[0]:
                            raise AssistantIdentityError("identity_mismatch")
                        db.execute("UPDATE identity SET name=?,updated_at=? WHERE subject=?", (name, now, subject))
                    elif name != row[1]:
                        raise AssistantIdentityError("identity_already_named")
                elif rename:
                    raise AssistantIdentityError("identity_missing")
                else:
                    db.execute("INSERT INTO identity VALUES (?,?,?,?,?)", (subject, "sa-" + uuid.uuid4().hex, name, now, now))
                row = db.execute("SELECT id,name,created_at,updated_at FROM identity WHERE subject=?", (subject,)).fetchone()
            return self._view(row)
        except sqlite3.Error as exc:
            raise AssistantIdentityError("identity_store_unavailable") from exc

    def adopt_local_identity(self, target_subject: str):
        """Safely opt-in migrate the reserved ``local:default`` identity to a signed-in AIKDNA ID.

        * Refuses empty or reserved targets (``local:default``).
        * Returns ``None`` if no local identity exists.
        * Refuses (``identity_already_named``) if ``target_subject`` already has an identity,
          leaving both rows untouched (never wipes data on sign-in/sign-out).
        """
        if not isinstance(target_subject, str) or not target_subject.strip() or target_subject == LOCAL_DEFAULT_SUBJECT:
            raise AssistantIdentityError("invalid_migration_target")
        if not self.path.exists() and not self.marker.exists():
            return None
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                local_row = db.execute(
                    "SELECT id,name,created_at,updated_at FROM identity WHERE subject=?",
                    (LOCAL_DEFAULT_SUBJECT,),
                ).fetchone()
                if not local_row:
                    return None
                existing = db.execute(
                    "SELECT id FROM identity WHERE subject=?",
                    (target_subject,),
                ).fetchone()
                if existing:
                    raise AssistantIdentityError("identity_already_named")
                now = time.time()
                db.execute(
                    "UPDATE identity SET subject=?, updated_at=? WHERE subject=?",
                    (target_subject, now, LOCAL_DEFAULT_SUBJECT),
                )
                row = db.execute(
                    "SELECT id,name,created_at,updated_at FROM identity WHERE subject=?",
                    (target_subject,),
                ).fetchone()
            return self._view(row)
        except sqlite3.Error as exc:
            raise AssistantIdentityError("identity_store_unavailable") from exc


def authenticated_subject() -> str:
    from . import account_wall

    status = account_wall.status()
    if not isinstance(status, dict) or status.get("vault_unavailable"):
        raise AssistantIdentityError("authentication_required")
    subject = status.get("user_id")
    if status.get("signed_in") is True and isinstance(subject, str) and subject.strip():
        return f"domestic:{subject}" if status.get("region") == "domestic" else subject
    # Optional-login local-first mode: real account_wall.status() sets
    # local_mode=True and auth_mode="optional" when unsigned-in without a
    # mandatory login wall. Signed-out mandatory-wall states and legacy mocked
    # statuses without local_mode continue to fail closed.
    if (
        status.get("local_mode") is True
        and status.get("auth_mode") == account_wall.AUTH_MODE_OPTIONAL
        and not status.get("wall_required")
        and not status.get("enabled")
    ):
        return LOCAL_DEFAULT_SUBJECT
    raise AssistantIdentityError("authentication_required")


def snapshot(store: SuperAssistantStore, context_for):
    try:
        subject = authenticated_subject()
    except Exception:
        return {"ok": True, "authenticated": False, "identity": None}
    return {
        "ok": True,
        "authenticated": True,
        "local_mode": subject == LOCAL_DEFAULT_SUBJECT,
        "identity": store.get(subject),
        "context": context_for(subject),
        "capabilities": {"conversation": False, "memory": False, "judgment": False, "learning": False},
    }
