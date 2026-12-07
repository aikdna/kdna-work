"""ConversationStore — global, file-backed session storage shared by all surfaces.

Layout under a base dir (default `~/.config/coworker/`):
  coworker.db                  SQLite index: sessions(id → project, title, n_msgs), workspaces, memory
  conversations/<id>.jsonl     canonical message log, one file per conversation

Changed snapshots are atomically replaced; identical snapshots leave the file untouched.
Damaged logs require explicit recovery and retain their original bytes. Legacy rows that
stored messages inline are lazily migrated to a .jsonl on first load/save.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from .sessions import SessionRecord

logger = logging.getLogger(__name__)
_HAS_DIR_FD = os.open in os.supports_dir_fd


class ConversationRecoveryError(ValueError):
    """Partial history is available for inspection, but is unsafe to auto-resume."""

    def __init__(self, path: Path, recovered_messages: list[dict], diagnostics: list[dict]):
        self.path = path
        self.recovered_messages = recovered_messages
        self.diagnostics = diagnostics
        details = "; ".join(f"line {item['line']}: {item['reason']}" for item in diagnostics)
        super().__init__(f"Conversation recovery required for {path}: {details}; original bytes retained")


class _PublishedWriteError(OSError):
    """The new snapshot is complete, but syncing its directory failed."""


def _decode_jsonl(raw: bytes) -> tuple[list[dict], list[dict]]:
    messages, diagnostics = [], []
    for number, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line.decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("message is not a JSON object")
        except (ValueError, UnicodeError) as exc:
            diagnostics.append({"line": number, "reason": str(exc)})
        else:
            messages.append(value)
    return messages, diagnostics


def _encode_messages(messages: list[dict]) -> bytes:
    if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
        raise ValueError("conversation messages must be a list of objects")
    return "".join(json.dumps(m, allow_nan=False) + "\n" for m in messages).encode("utf-8")


def _load_roots(raw: Optional[str]) -> list[dict]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return value if isinstance(value, list) else []


def _load_grants(raw: Optional[str]) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _display_title(row: sqlite3.Row) -> Optional[str]:
    """Title precedence for every read path: a manual rename (renamed=1) always wins,
    then the generated auto_title, then the first-line snapshot `save()` wrote."""
    if row["renamed"]:
        return row["title"]
    return row["auto_title"] or row["title"]


def title_from(messages: list[dict]) -> str:
    from .attachments import content_to_text

    for m in messages:
        if m.get("role") == "user":
            text = content_to_text(m.get("content"), image_placeholder="").strip()
            if text:
                return text.splitlines()[0][:60]
    return "New session"


class ConversationStore:
    def __init__(self, base_dir: str | Path) -> None:
        self.base = Path(base_dir).expanduser().resolve()
        self.base.mkdir(parents=True, exist_ok=True)
        self.conv_dir = self.base / "conversations"
        if self.conv_dir.is_symlink():
            raise ValueError("conversation directory must not be a symlink")
        self.conv_dir.mkdir(exist_ok=True)
        self.db_path = self.base / "coworker.db"

        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY, workspace TEXT, model TEXT, mode TEXT,
                title TEXT, agent TEXT DEFAULT 'code', n_msgs INTEGER DEFAULT 0, messages TEXT,
                extra_roots TEXT, pinned INTEGER DEFAULT 0, archived INTEGER DEFAULT 0,
                origin TEXT, origin_label TEXT,
                auto_title TEXT, renamed INTEGER DEFAULT 0,
                employee_id TEXT DEFAULT '',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS workspaces (
                path TEXT PRIMARY KEY, last_used TEXT DEFAULT CURRENT_TIMESTAMP
            );
            """)
        for ddl in (
            "ALTER TABLE sessions ADD COLUMN title TEXT",
            "ALTER TABLE sessions ADD COLUMN n_msgs INTEGER DEFAULT 0",
            "ALTER TABLE sessions ADD COLUMN agent TEXT DEFAULT 'code'",
            "ALTER TABLE sessions ADD COLUMN extra_roots TEXT",
            "ALTER TABLE sessions ADD COLUMN pinned INTEGER DEFAULT 0",
            "ALTER TABLE sessions ADD COLUMN archived INTEGER DEFAULT 0",
            "ALTER TABLE sessions ADD COLUMN origin TEXT",
            "ALTER TABLE sessions ADD COLUMN origin_label TEXT",
            "ALTER TABLE sessions ADD COLUMN auto_title TEXT",
            "ALTER TABLE sessions ADD COLUMN renamed INTEGER DEFAULT 0",
            "ALTER TABLE sessions ADD COLUMN grants TEXT",
            "ALTER TABLE sessions ADD COLUMN compaction TEXT",
            "ALTER TABLE sessions ADD COLUMN backend TEXT",
            # 阶段 1 ②: which employee this session ran as ("" on every pre-roster row —
            # the roster resolves those to the persona's derived default employee).
            "ALTER TABLE sessions ADD COLUMN employee_id TEXT DEFAULT ''",
            "ALTER TABLE sessions ADD COLUMN assistant_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE sessions ADD COLUMN project_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE sessions ADD COLUMN project_member_id TEXT NOT NULL DEFAULT ''",
        ):
            try:
                self._conn.execute(ddl)
            except sqlite3.OperationalError:
                pass
        self._conn.commit()
        self._backfill_counts()

    # -- file helpers -----------------------------------------------------------
    def _file(self, sid: str) -> Path:
        # Keep benign legacy names (including dots); reject path syntax on both OSes.
        if (not isinstance(sid, str) or not sid or sid in {".", ".."}
                or any(c in '/\\:*?"<>|' or ord(c) < 32 for c in sid)
                or len(f"{sid}.jsonl".encode("utf-8")) > 255):
            raise ValueError(f"unsafe session id: {sid!r}")
        path = self.conv_dir / f"{sid}.jsonl"
        if (self.conv_dir.is_symlink() or self.conv_dir.resolve() != self.conv_dir
                or path.is_symlink() or (path.exists() and not path.is_file())):
            raise ValueError(f"unsafe conversation path for session {sid!r}")
        return path

    @contextmanager
    def _directory(self):
        # Anchor POSIX operations to the directory, including across rename races.
        # Windows lacks dir_fd: _file still rejects reparse/symlink escapes.
        if self.conv_dir.is_symlink() or self.conv_dir.resolve() != self.conv_dir:
            raise ValueError("unsafe conversation directory")
        fd = None
        if _HAS_DIR_FD:
            fd = os.open(self.conv_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield fd
        finally:
            if fd is not None:
                os.close(fd)

    def _read_bytes(self, sid: str) -> Optional[bytes]:
        path = self._file(sid)
        with self._directory() as directory:
            try:
                fd = os.open(path.name if directory is not None else path,
                             os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory)
            except FileNotFoundError:
                return None
            with os.fdopen(fd, "rb") as stream:
                return stream.read()

    def _write_bytes(self, sid: str, raw: bytes, *, backup: bool = False) -> None:
        path = self._file(sid)
        backup_stem = (path.name if len(path.name.encode("utf-8")) <= 200 else
                       f"conversation-{uuid.uuid5(uuid.NAMESPACE_URL, sid).hex}")
        name = (f"{backup_stem}.corrupt-{uuid.uuid4().hex}" if backup
                else f".{uuid.uuid4().hex}.tmp")
        with self._directory() as directory:
            target = name if directory is not None else self.conv_dir / name
            fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_EXCL,
                         0o600, dir_fd=directory)
            published = False
            try:
                with os.fdopen(fd, "w+b") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                    stream.seek(0)
                    if stream.read() != raw:
                        raise OSError("conversation write verification failed")
                self._file(sid)
                if not backup:
                    if directory is None:
                        os.replace(target, path)
                    else:
                        os.replace(name, path.name, src_dir_fd=directory, dst_dir_fd=directory)
                    published = True
                # The backup name must be durable before the original is replaced.
                # Windows has no directory fd; its power-loss guarantee is weaker.
                if directory is not None:
                    os.fsync(directory)
                published = True
            except OSError as exc:
                if published and not backup:
                    raise _PublishedWriteError(str(exc)) from exc
                raise
            finally:
                if not published:
                    os.unlink(target, dir_fd=directory)
        if backup:
            logger.warning("Damaged conversation original retained at %s", self.conv_dir / name)

    def _read_jsonl(self, sid: str) -> Optional[list[dict]]:
        raw = self._read_bytes(sid)
        if raw is None:
            return None
        messages, diagnostics = _decode_jsonl(raw)
        if diagnostics:
            error = ConversationRecoveryError(self._file(sid), messages, diagnostics)
            logger.warning("%s", error)
            raise error
        return messages

    def _count(self, sid: str) -> int:
        return len(self._read_jsonl(sid) or [])

    def _check_indexed_count(self, sid: str, messages: list[dict], indexed_count: Optional[int]) -> None:
        # A whole JSONL record can disappear without creating a JSON syntax error.
        # Never erase the index's evidence of lost history (including execution markers).
        if indexed_count and indexed_count > len(messages):
            error = ConversationRecoveryError(self._file(sid), messages, [{
                "line": 0,
                "reason": f"indexed message count {indexed_count} exceeds available {len(messages)}; history is incomplete",
            }])
            logger.warning("%s", error)
            raise error

    def _read_inline(self, sid: str, raw: str) -> list[dict]:
        try:
            messages = json.loads(raw)
            if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
                raise ValueError("inline messages are not a list of objects")
        except ValueError as exc:
            raise ConversationRecoveryError(self._file(sid), [], [
                {"line": 0, "reason": f"legacy inline data: {exc}"},
            ]) from exc
        return messages

    def _append(self, sid: str, messages: list[dict]) -> None:
        with self._lock:
            existing = self._read_jsonl(sid) or []
            self._write_bytes(sid, _encode_messages(existing + messages))

    def _backfill_counts(self) -> None:
        """One-time per session: move any inline blob into a .jsonl and persist
        title + n_msgs in the index. Skips already-migrated rows on later startups."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id, messages, n_msgs, title FROM sessions"
            ).fetchall()
            for row in rows:
                sid = row["session_id"]
                try:
                    jsonl = self._file(sid)
                except ValueError as exc:
                    logger.warning("Skipping unsafe legacy session: %s", exc)
                    continue
                if jsonl.exists() and row["title"] and row["n_msgs"]:
                    continue  # already migrated
                if jsonl.exists():
                    try:
                        messages = self._read_jsonl(sid) or []
                        self._check_indexed_count(sid, messages, row["n_msgs"])
                    except ConversationRecoveryError:
                        continue  # retain the original index and file for recovery
                elif row["messages"]:
                    try:
                        messages = self._read_inline(sid, row["messages"])
                    except ConversationRecoveryError as exc:
                        logger.warning("%s", exc)
                        continue
                    self._append(sid, messages)
                    self._conn.execute(
                        "UPDATE sessions SET messages = NULL WHERE session_id = ?",
                        (sid,),
                    )
                else:
                    if row["n_msgs"]:
                        logger.warning("Conversation log missing for %r; index retained", sid)
                        continue
                    messages = []
                self._conn.execute(
                    "UPDATE sessions SET n_msgs = ?, title = ? WHERE session_id = ?",
                    (len(messages), row["title"] or title_from(messages), sid),
                )
            self._conn.commit()

    # -- API --------------------------------------------------------------------
    def save(self, record: SessionRecord, *, _create_assistant: bool = False,
             _create_project_member: bool = False) -> Optional[bool]:
        sid = record.session_id
        with self._lock:
            self._file(sid)
            # Serialize the ENTIRE candidate, including metadata, before touching disk.
            raw = _encode_messages(record.messages)
            extra_roots = json.dumps(record.extra_roots or [], allow_nan=False)
            grants = json.dumps(record.grants or {}, allow_nan=False)
            compaction = json.dumps(record.compaction or {}, allow_nan=False)
            backend = json.dumps(record.backend or {}, allow_nan=False)
            title = record.title or title_from(record.messages)
            published = False
            previous = None
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                old_row = self._conn.execute(
                    "SELECT n_msgs, assistant_id, project_id, project_member_id FROM sessions WHERE session_id = ?", (sid,),
                ).fetchone()
                if _create_assistant and old_row is not None:
                    raise ValueError("assistant_creation_requires_new_session")
                if old_row is not None and (old_row["assistant_id"] or "") != record.assistant_id:
                    raise ValueError("assistant_binding_immutable")
                if old_row is None and record.assistant_id and not _create_assistant:
                    raise ValueError("assistant_creation_required")
                binding = (record.project_id, record.project_member_id)
                if old_row is not None and (
                    old_row["project_id"] or "", old_row["project_member_id"] or ""
                ) != binding:
                    raise ValueError("project_member_binding_immutable")
                if old_row is None and any(binding) and not _create_project_member:
                    raise ValueError("project_member_creation_required")
                if _create_project_member and old_row is not None:
                    # Creation is idempotent even across separate connections.
                    # Never replace an existing member's messages with the empty seed.
                    self._conn.rollback()
                    return False
                old_count = (old_row["n_msgs"] or 0) if old_row else 0
                self._conn.execute(
                    """
                INSERT INTO sessions (session_id, workspace, model, mode, title, agent, employee_id, assistant_id, project_id, project_member_id, n_msgs, messages, extra_roots, grants, compaction, backend, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(session_id) DO UPDATE SET
                    workspace = excluded.workspace, model = excluded.model, mode = excluded.mode,
                    title = COALESCE(sessions.title, excluded.title), agent = excluded.agent,
                    employee_id = excluded.employee_id,
                    n_msgs = excluded.n_msgs, messages = NULL, extra_roots = excluded.extra_roots,
                    grants = excluded.grants, compaction = excluded.compaction,
                    backend = excluded.backend,
                    updated_at = CURRENT_TIMESTAMP
                    """,
                    (sid, record.workspace, record.model, record.mode, title,
                     record.agent, record.employee_id or "", record.assistant_id,
                     record.project_id, record.project_member_id, len(record.messages),
                     extra_roots, grants, compaction, backend),
                )
                if not record.assistant_id:
                    self._conn.execute(
                        "INSERT INTO workspaces (path, last_used) VALUES (?, CURRENT_TIMESTAMP) "
                        "ON CONFLICT(path) DO UPDATE SET last_used = CURRENT_TIMESTAMP",
                        (record.workspace,),
                    )
                # The index transaction cannot commit until a complete file exists.
                previous = self._read_bytes(sid)
                if previous is not None:
                    if previous == raw:
                        # Unchanged checkpoints need no extra JSON decode or rewrite.
                        needs_backup = old_count > len(record.messages)
                    else:
                        old_messages, diagnostics = _decode_jsonl(previous)
                        needs_backup = bool(diagnostics) or old_count > len(old_messages)
                    if needs_backup:
                        self._write_bytes(sid, previous, backup=True)
                if previous != raw:
                    self._write_bytes(sid, raw)
                    published = True
                self._conn.commit()
                if _create_project_member:
                    return True
            except BaseException as exc:
                self._conn.rollback()
                if published or isinstance(exc, _PublishedWriteError):
                    if previous is not None:
                        self._write_bytes(sid, previous)
                    else:
                        path = self._file(sid)
                        with self._directory() as directory:
                            os.unlink(path.name if directory is not None else path, dir_fd=directory)
                raise

    def assistant_binding(self, session_id: str) -> str:
        """Read only the immutable index marker, even when a message log is damaged."""
        with self._lock:
            row = self._conn.execute("SELECT assistant_id FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        return (row[0] or "") if row else ""

    def create_assistant_session(self, record: SessionRecord) -> None:
        if not record.assistant_id or record.messages:
            raise ValueError("invalid_assistant_session")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (record.session_id,)).fetchone():
                raise ValueError("assistant_creation_requires_new_session")
            self.save(record, _create_assistant=True)

    def project_member_binding(self, session_id: str) -> tuple[str, str]:
        """Read immutable ownership without trusting an engine cache or SID shape."""
        with self._lock:
            row = self._conn.execute(
                "SELECT project_id, project_member_id FROM sessions WHERE session_id=?", (session_id,),
            ).fetchone()
        return (row[0] or "", row[1] or "") if row else ("", "")

    def create_project_member_session(self, record: SessionRecord) -> bool:
        """Atomically create an empty, bound conversation; a replay never clears it."""
        if (not record.project_id or not record.project_member_id or record.assistant_id
                or record.messages or record.grants
                or record.session_id != f"{record.project_id}#{record.project_member_id}#conversation"):
            raise ValueError("invalid_project_member_session")
        return bool(self.save(record, _create_project_member=True))

    def load(self, session_id: str) -> Optional[SessionRecord]:
        self._file(session_id)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if not row:
                return None
            messages = self._read_jsonl(session_id)
            if messages is not None:
                self._check_indexed_count(session_id, messages, row["n_msgs"])
            else:
                if row["messages"]:
                    messages = self._read_inline(session_id, row["messages"])
                elif row["n_msgs"]:
                    raise ConversationRecoveryError(self._file(session_id), [], [
                        {"line": 0, "reason": "indexed conversation log is missing"},
                    ])
                else:
                    messages = []
        return SessionRecord(
            session_id=session_id,
            workspace=row["workspace"],
            model=row["model"],
            mode=row["mode"],
            messages=messages,
            title=_display_title(row),
            agent=row["agent"] or "code",
            employee_id=(row["employee_id"] or "") if "employee_id" in row.keys() else "",
            assistant_id=row["assistant_id"] or "",
            project_id=row["project_id"] or "",
            project_member_id=row["project_member_id"] or "",
            message_count=len(messages),
            updated_at=row["updated_at"],
            extra_roots=_load_roots(
                row["extra_roots"] if "extra_roots" in row.keys() else None
            ),
            grants=_load_grants(row["grants"] if "grants" in row.keys() else None),
            # Auto-compaction state (OPE-27) — same defensive parse as grants.
            compaction=_load_grants(
                row["compaction"] if "compaction" in row.keys() else None
            ),
            # Execution backend + reason (Phase 0 plan §4.5) — same defensive parse.
            backend=_load_grants(
                row["backend"] if "backend" in row.keys() else None
            ),
            pinned=bool(row["pinned"]),
            archived=bool(row["archived"]),
            origin=row["origin"],
            origin_label=row["origin_label"],
        )

    def set_workspace(self, session_id: str, workspace: str) -> None:
        """Persist just the session's workspace path, independent of its message log — used
        when a specified folder becomes (or stops being) the session's workspace."""
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET workspace = ?, updated_at = CURRENT_TIMESTAMP WHERE session_id = ?",
                (workspace, session_id),
            )
            self._conn.commit()

    def set_model(self, session_id: str, model: str) -> None:
        """Persist just the session's model id, independent of its message log — used when
        an untouched (zero-message) session aligns to a newly configured default model."""
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET model = ?, updated_at = CURRENT_TIMESTAMP WHERE session_id = ?",
                (model, session_id),
            )
            self._conn.commit()

    def set_extra_roots(self, session_id: str, extra_roots: list[dict]) -> None:
        """Persist just the session's added folders, independent of its message log — used when
        the user adds/removes a folder (which may happen with no active engine)."""
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET extra_roots = ?, updated_at = CURRENT_TIMESTAMP WHERE session_id = ?",
                (json.dumps(extra_roots or []), session_id),
            )
            self._conn.commit()

    def list(self, *, workspace: Optional[str] = None) -> list[SessionRecord]:
        with self._lock:
            if workspace is None:
                rows = self._conn.execute(
                    "SELECT * FROM sessions ORDER BY pinned DESC, updated_at DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM sessions WHERE workspace = ? ORDER BY pinned DESC, updated_at DESC",
                    (workspace,),
                ).fetchall()
        return [
            SessionRecord(
                session_id=r["session_id"],
                workspace=r["workspace"],
                model=r["model"],
                mode=r["mode"],
                messages=[],
                title=_display_title(r),
                agent=r["agent"] or "code",
                employee_id=(r["employee_id"] or "") if "employee_id" in r.keys() else "",
                assistant_id=r["assistant_id"] or "",
                project_id=r["project_id"] or "",
                project_member_id=r["project_member_id"] or "",
                message_count=r["n_msgs"] or 0,
                updated_at=r["updated_at"],
                pinned=bool(r["pinned"]),
                archived=bool(r["archived"]),
                origin=r["origin"],
                origin_label=r["origin_label"],
                backend=_load_grants(
                    r["backend"] if "backend" in r.keys() else None
                ),
            )
            for r in rows
        ]

    def touch_workspace(self, path: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO workspaces (path, last_used) VALUES (?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(path) DO UPDATE SET last_used = CURRENT_TIMESTAMP",
                (path,),
            )
            self._conn.commit()

    def recent_workspaces(self, limit: int = 20) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT path FROM workspaces ORDER BY last_used DESC LIMIT ?", (limit,)
            ).fetchall()
        return [r["path"] for r in rows]

    def canonicalize_workspaces(self) -> None:
        with self._lock:
            for (ws,) in self._conn.execute(
                "SELECT DISTINCT workspace FROM sessions WHERE workspace IS NOT NULL"
            ).fetchall():
                real = os.path.realpath(ws)
                if real != ws:
                    self._conn.execute(
                        "UPDATE sessions SET workspace = ? WHERE workspace = ?",
                        (real, ws),
                    )
            latest: dict[str, str] = {}
            for path, last in self._conn.execute(
                "SELECT path, last_used FROM workspaces"
            ).fetchall():
                real = os.path.realpath(path)
                if real not in latest or (last or "") > latest[real]:
                    latest[real] = last
            self._conn.execute("DELETE FROM workspaces")
            for path, last in latest.items():
                self._conn.execute(
                    "INSERT OR REPLACE INTO workspaces (path, last_used) VALUES (?, ?)",
                    (path, last),
                )
            self._conn.commit()

    def list_project_session_ids(self, project_id: str) -> list[str]:
        """List all persisted session IDs bound to a project (member chats and task attempts)."""
        if not project_id:
            return []
        prefix = f"{project_id}#%"
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id FROM sessions WHERE project_id = ? OR session_id LIKE ?",
                (project_id, prefix),
            ).fetchall()
        return [str(r["session_id"]) for r in rows if r["session_id"]]

    def delete(self, session_id: str) -> bool:
        with self._lock:
            path = self._file(session_id)
            with self._directory() as directory:
                source = path.name if directory is not None else path
                retired_name = f".deleted-{uuid.uuid4().hex}"
                retired_path = self.conv_dir / retired_name
                retired = retired_name if directory is not None else retired_path
                staged = False
                try:
                    cur = self._conn.execute(
                        "DELETE FROM sessions WHERE session_id = ?", (session_id,),
                    )
                    # Keep the exact original until the index commits. The temporary
                    # name is not a session JSONL and cannot become active on reopen.
                    try:
                        os.replace(source, retired, src_dir_fd=directory, dst_dir_fd=directory)
                    except FileNotFoundError:
                        pass
                    else:
                        staged = True
                        if directory is not None:
                            os.fsync(directory)
                    self._conn.commit()
                except BaseException:
                    try:
                        self._conn.rollback()
                    finally:
                        if staged:
                            try:
                                os.replace(retired, source, src_dir_fd=directory, dst_dir_fd=directory)
                                staged = False
                                if directory is not None:
                                    os.fsync(directory)
                            except OSError:
                                logger.exception(
                                    "Conversation deletion rollback incomplete; original log retained at %s",
                                    retired_path if staged else path,
                                )
                                raise
                    raise
                if staged:
                    try:
                        os.unlink(retired, dir_fd=directory)
                    except OSError:
                        logger.warning(
                            "Conversation deletion committed; original log retained at %s because cleanup failed",
                            retired_path, exc_info=True,
                        )
                    else:
                        if directory is not None:
                            try:
                                os.fsync(directory)
                            except OSError:
                                logger.warning(
                                    "Conversation deletion committed; directory cleanup durability is unconfirmed",
                                    exc_info=True,
                                )
        return cur.rowcount > 0

    def rename(self, session_id: str, title: str) -> bool:
        clean = " ".join((title or "").split())[:120]
        if not clean:
            return False
        with self._lock:
            # renamed=1 makes the manual title final: auto-titling skips the session and
            # `_display_title` ignores any auto_title already there.
            cur = self._conn.execute(
                "UPDATE sessions SET title = ?, renamed = 1, updated_at = CURRENT_TIMESTAMP WHERE session_id = ?",
                (clean, session_id),
            )
            self._conn.commit()
        return cur.rowcount > 0

    def set_auto_title(self, session_id: str, title: str) -> bool:
        """Store a generated title. Its own column — never `title` — so a manual rename
        (past or future) always wins; doesn't touch updated_at (a title landing after the
        turn must not reorder the session list)."""
        clean = " ".join((title or "").split())[:60]
        if not clean:
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE sessions SET auto_title = ? WHERE session_id = ? AND renamed = 0",
                (clean, session_id),
            )
            self._conn.commit()
        return cur.rowcount > 0

    def title_state(self, session_id: str) -> Optional[dict]:
        """The auto-title guard inputs: whether the user renamed and whether a generated
        title already exists. None when the session has no row yet."""
        with self._lock:
            row = self._conn.execute(
                "SELECT renamed, auto_title FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return {"renamed": bool(row["renamed"]), "auto_title": row["auto_title"]}

    def set_flags(
        self,
        session_id: str,
        *,
        pinned: Optional[bool] = None,
        archived: Optional[bool] = None,
    ) -> bool:
        """Update pin/archive flags without touching updated_at (so pinning doesn't reorder)."""
        sets, params = [], []
        if pinned is not None:
            sets.append("pinned = ?")
            params.append(1 if pinned else 0)
        if archived is not None:
            sets.append("archived = ?")
            params.append(1 if archived else 0)
        if not sets:
            return False
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE sessions SET {', '.join(sets)} WHERE session_id = ?",
                (*params, session_id),
            )
            self._conn.commit()
        return cur.rowcount > 0

    def set_origin(self, session_id: str, origin: str, origin_label: str = "") -> bool:
        """Mark where a spawned session came from (§31). Set once at spawn; `save()` never
        names these columns, so per-turn saves can't clobber them (the pinned mechanism).
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE sessions SET origin = ?, origin_label = ? WHERE session_id = ?",
                (origin, origin_label or None, session_id),
            )
            self._conn.commit()
        return cur.rowcount > 0

    def close(self) -> None:
        self._conn.close()
