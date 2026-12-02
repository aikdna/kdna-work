"""Read the prior desktop's conversations from a private, temporary copy."""

from __future__ import annotations

import os
import secrets
import shutil
import sqlite3
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any

from .conversations import ConversationStore
from .sessions import SessionRecord

_DATABASE = "coworker.db"
_DATABASE_FILES = (_DATABASE, f"{_DATABASE}-wal", f"{_DATABASE}-shm", f"{_DATABASE}-journal")
_FileStamp = tuple[int, int, int, int, int]


class LegacyArchiveError(Exception):
    def __init__(self, code: str, http_status: int = 409):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


def _stamp(info: os.stat_result) -> _FileStamp:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _inventory(root: Path) -> dict[Path, _FileStamp]:
    if root.resolve() != root or not root.is_dir():
        raise OSError("archive root unavailable")
    conversations = root / "conversations"
    paths = [root / name for name in _DATABASE_FILES]
    if conversations.is_symlink():
        raise OSError("archive conversation directory is a symlink")
    if conversations.is_dir():
        paths.extend(path for path in conversations.iterdir() if path.suffix == ".jsonl")
    elif conversations.exists():
        raise OSError("archive conversation directory is invalid")

    files = {}
    for path in paths:
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("archive file is not regular")
        files[path.relative_to(root)] = _stamp(metadata)
    if Path(_DATABASE) not in files:
        raise OSError("archive database missing")
    return files


def _copy_conversations(source: Path, target: Path) -> None:
    files = _inventory(source)
    (target / "conversations").mkdir()
    for relative, expected in files.items():
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(source / relative, flags), "rb") as original:
            if _stamp(os.fstat(original.fileno())) != expected:
                raise OSError("archive source changed")
            with (target / relative).open("xb") as copy:
                shutil.copyfileobj(original, copy)
            if _stamp(os.fstat(original.fileno())) != expected:
                raise OSError("archive source changed")
    if _inventory(source) != files:
        raise OSError("archive source changed")


def _ordinary_session(record: SessionRecord) -> bool:
    session_id = record.session_id
    return (isinstance(session_id, str) and bool(session_id) and not session_id.startswith("__")
            and not record.project_id and not record.assistant_id)


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part["text"] for part in content
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        )
    return ""


@dataclass
class _Snapshot:
    directory: tempfile.TemporaryDirectory
    store: ConversationStore
    handle: str
    sessions: dict[str, str]

    def close(self) -> None:
        try:
            self.store.close()
        finally:
            self.directory.cleanup()


class LegacyArchive:
    def __init__(self, current_root: Path):
        self.home = Path.home().resolve()
        self.current_root = current_root.resolve()
        self.legacy_root = self.home / ".config" / "coworker"
        self._lock = RLock()
        self._snapshot: _Snapshot | None = None

    def status(self) -> dict[str, Any]:
        files = self.home / "kdna-work"
        assets = self.home / "kdna-library"
        database = self.legacy_root / _DATABASE
        try:
            if os.name != "posix":
                state = "unsupported"
            elif self.legacy_root.resolve() == self.current_root:
                state = "already_current"
            elif self.legacy_root.resolve() != self.legacy_root or database.is_symlink():
                state = "unavailable"
            else:
                state = "available" if database.is_file() else "missing"
        except (OSError, RuntimeError):
            state = "unavailable"
        try:
            assets_available = any(path.suffix == ".kdna" and path.is_file() for path in (assets / "assets").iterdir())
        except OSError:
            assets_available = False
        return {
            "state": state,
            "active_path": str(self.current_root),
            "legacy_path": str(self.legacy_root),
            "legacy_files": {"path": str(files), "available": files.is_dir()},
            "local_assets": {"path": str(assets), "available": assets_available},
        }

    def open(self) -> dict[str, Any]:
        with self._lock:
            if self._snapshot is None:
                state = self.status()["state"]
                if state != "available":
                    raise LegacyArchiveError(f"legacy_archive_{state}")
                temporary = tempfile.TemporaryDirectory(prefix="kdna-work-legacy-archive-")
                target = Path(temporary.name)
                store = None
                try:
                    _copy_conversations(self.legacy_root, target)
                    conn = sqlite3.connect(target / _DATABASE)
                    try:
                        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                            raise ValueError("archive does not contain a session index")
                    finally:
                        conn.close()
                    store = ConversationStore(target)
                    sessions = {row.session_id: row.title or row.session_id for row in store.list() if _ordinary_session(row)}
                    self._snapshot = _Snapshot(temporary, store, secrets.token_urlsafe(24), sessions)
                except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                    if store is not None:
                        store.close()
                    temporary.cleanup()
                    raise LegacyArchiveError("legacy_archive_source_unavailable") from exc
            snapshot = self._snapshot
            return {"handle": snapshot.handle, "sessions": [{"id": sid, "title": title} for sid, title in snapshot.sessions.items()]}

    def read(self, handle: str, session_id: str) -> dict[str, Any]:
        with self._lock:
            snapshot = self._snapshot
            if snapshot is None or snapshot.handle != handle or session_id not in snapshot.sessions:
                raise LegacyArchiveError("legacy_archive_not_found", 404)
            try:
                record = snapshot.store.load(session_id)
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise LegacyArchiveError("legacy_archive_conversation_unavailable") from exc
            if record is None:
                raise LegacyArchiveError("legacy_archive_not_found", 404)
            messages = []
            for item in record.messages:
                role = item.get("role")
                if role in ("user", "assistant") and (text := _message_text(item.get("content"))):
                    messages.append({"role": role, "text": text})
            return {"title": snapshot.sessions[session_id], "messages": messages}

    def close(self, handle: str) -> None:
        with self._lock:
            snapshot = self._snapshot
            if snapshot and snapshot.handle == handle:
                self._snapshot = None
                snapshot.close()
