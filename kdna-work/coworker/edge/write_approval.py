"""A live Companion Edge approval to create one new Markdown file."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import ClassVar


WRITE_APPROVAL_SCHEMA = "kdna.write-approval/1"
WRITE_APPROVAL_LIFETIME = 300
_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.md", re.ASCII)
_MAX_CONTENT_BYTES = 64 * 1024


def write_approval_payload(resolution: str) -> dict | None:
    """Recognize the reserved decision envelope without interpreting ordinary replies."""
    if len(resolution) > 512 or not resolution.lstrip().startswith("{"):
        return None
    try:
        payload = json.loads(resolution)
    except (ValueError, RecursionError):
        return None
    if isinstance(payload, dict) and payload.get("schema") == WRITE_APPROVAL_SCHEMA:
        return payload
    return None


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _directory(workspace: Path) -> int:
    return os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


@dataclass(frozen=True)
class FileCreateSnapshot:
    """Desktop-owned identity of the file and content presented for approval."""

    tool: ClassVar[str] = "write_file"
    workspace: Path
    directory_identity: tuple[int, int]
    relative_path: str
    content_sha256: str

    @staticmethod
    def supports_tool(spec) -> bool:
        return getattr(getattr(spec, "func", None), "__module__", "") in {
            "coworker.tools.builtin_files",
            "aisuite.toolkits.files",
        }

    @classmethod
    def capture(cls, permissions, arguments: dict) -> FileCreateSnapshot | None:
        if (os.name != "posix" or not isinstance(arguments, dict)
                or set(arguments) not in ({"path", "content"}, {"path", "content", "overwrite"})):
            return None
        path, content = arguments["path"], arguments["content"]
        if (arguments.get("overwrite", False) is not False or not isinstance(path, str)
                or not _FILENAME.fullmatch(path) or path.casefold() == "agents.md" or not isinstance(content, str)
                or len(content) > _MAX_CONTENT_BYTES):
            return None
        workspace = permissions.workspace_root
        try:
            if workspace not in permissions.writable_roots() or workspace.resolve(strict=True) != workspace:
                return None
            encoded = content.encode("utf-8")
            if len(encoded) > _MAX_CONTENT_BYTES:
                return None
            directory = _directory(workspace)
            try:
                directory_identity = _identity(os.fstat(directory))
                try:
                    os.stat(path, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    return cls(workspace, directory_identity, path, hashlib.sha256(encoded).hexdigest())
            finally:
                os.close(directory)
        except (OSError, UnicodeError, ValueError, RuntimeError):
            return None
        return None

    def to_dict(self) -> dict:
        return {"tool": self.tool, "path": self.relative_path, "content_sha256": self.content_sha256}

    def create(self, content: str) -> str:
        """Publish complete bytes without truncating even a concurrently created target."""
        encoded = content.encode("utf-8")
        if hashlib.sha256(encoded).hexdigest() != self.content_sha256:
            raise ValueError("The approved file content changed.")
        directory = _directory(self.workspace)
        try:
            if _identity(os.fstat(directory)) != self.directory_identity:
                raise ValueError("The approved workspace changed.")
            temporary = ".work-write-" + uuid.uuid4().hex
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                         dir_fd=directory)
            identity = _identity(os.fstat(fd))
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(encoded)
                    output.flush()
                    os.fsync(output.fileno())
                if (_identity(os.stat(temporary, dir_fd=directory, follow_symlinks=False)) != identity
                        or _identity(self.workspace.stat(follow_symlinks=False)) != self.directory_identity):
                    raise ValueError("The approved workspace changed.")
                os.link(temporary, self.relative_path, src_dir_fd=directory, dst_dir_fd=directory,
                        follow_symlinks=False)
            finally:
                try:
                    if _identity(os.stat(temporary, dir_fd=directory, follow_symlinks=False)) == identity:
                        os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
        finally:
            os.close(directory)
        return self.relative_path


@dataclass(frozen=True)
class WriteApproval:
    """A proposal valid only while its original turn is waiting for a decision."""

    binding_id: str
    device_id: str
    revision: int
    deadline: float
    expires_at: datetime
    snapshot: FileCreateSnapshot

    @classmethod
    def issue(cls, device_id: str, revision: int, snapshot: FileCreateSnapshot) -> WriteApproval:
        return cls(uuid.uuid4().hex, device_id, revision, time.monotonic() + WRITE_APPROVAL_LIFETIME,
                   datetime.now(timezone.utc) + timedelta(seconds=WRITE_APPROVAL_LIFETIME), snapshot)

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def view(self) -> dict:
        return {"binding_id": self.binding_id, "relative_path": self.snapshot.relative_path,
                "operation": "create_file", "file_count": 1, "reversible": True,
                "expires_at": self.expires_at.isoformat(timespec="seconds").replace("+00:00", "Z")}
