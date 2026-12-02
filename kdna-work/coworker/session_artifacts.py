"""Project a session's file candidates from durable records, never from a directory walk.

A write record proves that the session wrote a path; an assistant declaration only
references it. Neither grants access or proves that the current bytes are the written
version. The manager must apply its existing artifact-root and file checks to every
candidate before exposing it. This reader never constructs an engine or writes state.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Literal, Sequence, TypedDict

from .projects.delivery import DeliveryError, _declarations, read_checked_snapshot
from .provenance import MAX_HASH_BYTES, ProvenanceLedger, WriteRecord
from .recovery import DELIVERY_WRITE_TOOLS, SHELL_WRITE_TOOL, RecoveryStore


@dataclass(frozen=True)
class SessionArtifactCandidate:
    path: str
    source: Literal["write", "reference"]
    write: WriteRecord | None = field(default=None, compare=False)


@dataclass(frozen=True)
class ArtifactReply:
    id: str
    turn_id: str
    step: int


class LinkedArtifactWrite(TypedDict):
    path: str
    tool_path: str
    tool_reply_id: str


def is_artifact_reply_id(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def artifact_reply(message: dict[str, Any]) -> ArtifactReply | None:
    if not isinstance(message, dict):
        return None
    stored = message.get("_artifact_reply")
    if (message.get("role") not in {"assistant", "tool"} or not isinstance(stored, dict)
            or not is_artifact_reply_id(stored.get("id"))
            or not is_artifact_reply_id(stored.get("turn_id"))
            or type(stored.get("step")) is not int or stored["step"] < 0):
        return None
    return ArtifactReply(stored["id"], stored["turn_id"], stored["step"])


class SessionArtifactProjectionError(ValueError):
    """A stable diagnostic; do not disguise damaged/unreadable records as no files."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _checked_write(row: Any, session_id: str) -> WriteRecord | None:
    if not isinstance(row, dict) or not isinstance(row.get("session_id"), str):
        raise SessionArtifactProjectionError("ledger_corrupt")
    # Ledger filenames normalize punctuation and truncate long session IDs. The
    # full identity inside every row, not that filename, decides membership.
    if row["session_id"] != session_id:
        return None
    step, length, at = row.get("step"), row.get("length"), row.get("at")
    target, digest = row.get("target"), row.get("sha256")
    if (type(step) is not int or step < 0
            or not isinstance(row.get("tool"), str)
            or row["tool"] not in DELIVERY_WRITE_TOOLS
            or not isinstance(row.get("path"), str) or not row["path"]
            or not isinstance(target, str) or not target
            or any(ord(c) < 32 for c in target) or not Path(target).is_absolute()
            or (length is not None and (type(length) is not int or length < 0))
            or not isinstance(digest, str)
            or (digest and not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest))
            or type(at) not in {int, float}
            or (type(at) is float and not math.isfinite(at)) or at < 0
            or (row.get("existed_before") is not None
                and type(row["existed_before"]) is not bool)
            or not isinstance(row.get("source_turn_id", ""), str)
            or type(row.get("observed_change", False)) is not bool
            or (row["tool"] == SHELL_WRITE_TOOL and row.get("observed_change") is not True)):
        raise SessionArtifactProjectionError("ledger_corrupt")
    return WriteRecord.from_dict(row)


def _assistant_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Keep line boundaries so one content part cannot close another's code
        # fence merely because a generic title/preview flattener joined them.
        return "\n".join(part["text"] for part in content
                         if isinstance(part, dict) and part.get("type") == "text"
                         and isinstance(part.get("text"), str))
    return ""


def _session_writes(session_id: str, provenance_root: str | Path) -> Iterator[WriteRecord]:
    if not isinstance(session_id, str) or not session_id:
        raise SessionArtifactProjectionError("session_id_invalid")
    ledger_path = ProvenanceLedger(session_id=session_id, root=provenance_root).path
    assert ledger_path is not None
    try:
        # Do not follow a per-session ledger symlink into unrelated state. The
        # configured root remains the caller's authority, as with the writer.
        fd = os.open(ledger_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                write = _checked_write(json.loads(line), session_id)
                if write is not None:
                    yield write
    except FileNotFoundError:
        pass
    except SessionArtifactProjectionError:
        raise
    except (UnicodeError, ValueError) as exc:
        raise SessionArtifactProjectionError("ledger_corrupt") from exc
    except OSError as exc:
        raise SessionArtifactProjectionError("ledger_unreadable") from exc


def project_session_artifact_paths(
    *, session_id: str, provenance_root: str | Path,
    messages: Sequence[dict[str, Any]], written_before: float | None = None,
) -> list[SessionArtifactCandidate]:
    """Read verified session membership and explicit references without statting targets.

    Missing ledgers are valid. Damaged ledgers fail explicitly. A completed dispatch's
    original delivery cannot be rebound by a later conversation write.
    """
    candidates: dict[str, SessionArtifactCandidate] = {}
    for write in _session_writes(session_id, provenance_root):
        if written_before is None or write.at <= written_before:
            candidates[write.target] = SessionArtifactCandidate(write.target, "write", write)
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        try:
            references = _declarations(_assistant_text(message))
        except DeliveryError as exc:
            raise SessionArtifactProjectionError("declaration_invalid") from exc
        for path in references:
            candidates.setdefault(path, SessionArtifactCandidate(path, "reference"))
    return list(candidates.values())


def _select_reply_write(
    writes: Iterable[WriteRecord], reply: ArtifactReply, target: Path, *, exact_step: bool,
) -> WriteRecord | None:
    selected = None
    for write in writes:
        if (write.target == str(target) and write.source_turn_id == reply.turn_id
                and write.step <= reply.step and (not exact_step or write.step == reply.step)
                and (selected is None or write.step >= selected.step)):
            selected = write
    # A newer receipt without a digest is evidence that the old version cannot be used.
    return selected


def write_for_artifact_reply(
    *, session_id: str, provenance_root: str | Path, messages: Sequence[dict[str, Any]],
    reply_id: str, target: Path,
) -> WriteRecord | None:
    """Bind a reply to the latest write before it, or a tool row to its own write."""
    matches = [(message, reply) for message in messages
               if (reply := artifact_reply(message)) is not None and reply.id == reply_id]
    if len(matches) != 1:
        return None
    message, reply = matches[0]
    return _select_reply_write(_session_writes(session_id, provenance_root), reply, target,
                               exact_step=message["role"] == "tool")


def reply_artifact_linked_writes(
    *, session_id: str, provenance_root: str | Path, messages: Sequence[dict[str, Any]],
    workspace: Path, roots: tuple[Path, ...], only_reply_id: str | None = None,
) -> dict[str, list[LinkedArtifactWrite]]:
    """Prove which successful tool write each declared reply link opens."""
    replies = [(message, reply) for message in messages if (reply := artifact_reply(message)) is not None]
    counts = Counter(reply.id for _, reply in replies)
    tools = [(reply.turn_id, reply.step, reply.id) for message, reply in replies
             if counts[reply.id] == 1 and message["role"] == "tool"
             and isinstance(display := message.get("_display"), dict) and display.get("tool_status") == "ok"]
    steps = Counter((turn, step) for turn, step, _ in tools)
    tool_ids = {(turn, step): reply_id for turn, step, reply_id in tools if steps[turn, step] == 1}
    if not tool_ids:
        return {}

    declarations: list[tuple[ArtifactReply, str, Path]] = []
    for message, reply in replies:
        if (message["role"] != "assistant" or counts[reply.id] != 1
                or (only_reply_id is not None and reply.id != only_reply_id)):
            continue
        try:
            paths = _declarations(_assistant_text(message))
        except DeliveryError:
            continue
        for path in paths:
            target = history_target(workspace, path, roots)
            if target is not None:
                declarations.append((reply, path, target))
    if not declarations:
        return {}

    writes: dict[tuple[str, str], list[WriteRecord]] = {
        (reply.turn_id, str(target)): [] for reply, _, target in declarations
    }
    for write in _session_writes(session_id, provenance_root):
        key = (write.source_turn_id, write.target)
        if key in writes:
            writes[key].append(write)

    linked: dict[str, list[LinkedArtifactWrite]] = {}
    for reply, path, target in declarations:
        write = _select_reply_write(writes[reply.turn_id, str(target)], reply, target, exact_step=False)
        if write is None or not has_historical_write(write):
            continue
        tool_reply_id = tool_ids.get((reply.turn_id, write.step))
        if tool_reply_id is None:
            continue
        # Shell tool rows use the canonical workspace-relative path from their receipt.
        if write.tool == SHELL_WRITE_TOOL and not target.is_relative_to(workspace):
            continue
        tool_path = target.relative_to(workspace).as_posix() if write.tool == SHELL_WRITE_TOOL else write.path
        linked.setdefault(reply.id, []).append({"path": path, "tool_path": tool_path, "tool_reply_id": tool_reply_id})
    return linked


def shell_reply_artifact_paths(
    *, session_id: str, provenance_root: str | Path, messages: Sequence[dict[str, Any]],
    workspace: Path, only_reply_id: str | None = None,
) -> dict[str, list[str]]:
    """Name shell deliveries from exact tool-step receipts, including existing sessions."""
    replies = [
        (message, reply) for message in messages
        if (reply := artifact_reply(message)) is not None
        and (only_reply_id is None or reply.id == only_reply_id)
    ]
    counts = Counter(reply.id for _, reply in replies)
    steps = {
        (reply.turn_id, reply.step): reply.id for message, reply in replies
        if counts[reply.id] == 1 and message["role"] == "tool"
        and isinstance(display := message.get("_display"), dict) and display.get("tool_status") == "ok"
    }
    if not steps:
        return {}
    paths: dict[str, dict[str, None]] = {}
    for write in _session_writes(session_id, provenance_root):
        reply_id = steps.get((write.source_turn_id, write.step))
        if reply_id is None or write.tool != SHELL_WRITE_TOOL or not has_historical_write(write):
            continue
        target = history_target(workspace, write.target, (workspace,))
        if target is not None:
            name = target.relative_to(workspace).as_posix()
            paths.setdefault(reply_id, {})[name] = None
    return {reply_id: list(names) for reply_id, names in paths.items()}


def history_target(workspace: Path, path: str, roots: tuple[Path, ...]) -> Path | None:
    """Check the recorded name without inheriting a later symlink's target."""
    if not path or any(ord(char) < 32 for char in path):
        return None
    target = Path(os.path.abspath(workspace / path))
    return target if any(target != root and target.is_relative_to(root) for root in roots) else None


def has_historical_write(write: WriteRecord | None) -> bool:
    return write is not None and bool(write.sha256) and write.length is not None and 0 <= write.length <= MAX_HASH_BYTES


def _transcript_write_bytes(write: WriteRecord, messages: Sequence[dict[str, Any]]) -> bytes | None:
    """A whole-file tool argument can supply bytes only when the host write digest agrees."""
    if write.tool != "write_file":
        return None
    digest = write.sha256.lower()
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        calls = message.get("tool_calls")
        if not isinstance(calls, list):
            continue
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict) or function.get("name") != write.tool:
                continue
            arguments = function.get("arguments")
            try:
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                content = arguments.get("content") if isinstance(arguments, dict) else None
                if not isinstance(content, str) or len(content) > MAX_HASH_BYTES or arguments.get("path") != write.path:
                    continue
                raw = content.encode("utf-8")
            except (ValueError, UnicodeError):
                continue
            if len(raw) == write.length and "sha256:" + hashlib.sha256(raw).hexdigest() == digest:
                return raw
    return None


def historical_artifact_bytes(
    *, target: Path, write: WriteRecord, roots: tuple[Path, ...],
    recovery: RecoveryStore, messages: Sequence[dict[str, Any]],
) -> bytes | None:
    """Return authorized bytes only when they match this session's exact recorded write."""
    if write.target != str(target) or not has_historical_write(write):
        return None

    def verified(path: Path, readable_roots: tuple[Path, ...]) -> bytes | None:
        try:
            return read_checked_snapshot(path, sha256=write.sha256[7:].lower(), size_bytes=write.length,
                                         readable_roots=readable_roots)
        except DeliveryError:
            return None

    # An unchanged source is already exactly the historical bytes. Do not open a
    # later substitution or legal symlink as the originally recorded pathname.
    raw = verified(target, roots)
    if raw is not None:
        return raw
    snapshots = recovery.snapshots_dir
    try:
        entries = recovery.list_snapshots(task_write=write)
    except (AttributeError, OSError, ValueError):
        entries = []  # An unreadable archive supplies no version evidence.
    for row in reversed(entries):
        destination = row.get("dst")
        if (row.get("src") != str(target) or row.get("bytes") != write.length
                or not isinstance(destination, str) or not os.path.isabs(destination)
                or any(ord(char) < 32 for char in destination)):
            continue
        candidate = Path(os.path.abspath(destination))
        if candidate == snapshots or not candidate.is_relative_to(snapshots):
            continue
        raw = verified(candidate, (snapshots,))
        if raw is not None:
            return raw
    return _transcript_write_bytes(write, messages)
