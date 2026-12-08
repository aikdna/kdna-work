"""Recoverability — the fourth defence, orthogonal to isolation and approval.

隔离回答"技术边界"，审批回答"该不该做"，两者都**不回答**"做错了怎么退回来"。 This module
is that answer (阶段 11 / benchmark L2), as three independent mechanisms sharing one store:

* **pre-change snapshot** — a file that is about to be modified is copied, *once per turn per
  path*, into ``<state>/recovery/snapshots/<run>/`` before the modification runs. The copy
  lives in the product state dir (``COWORKER_STATE_DIR`` / ``~/.kdnawork/state``), never in the
  workspace and never in the repository, so a snapshot can never be mistaken for a deliverable
  or committed by accident.
* **trash-style delete** — ``trash()`` *moves* a file/directory into ``<state>/recovery/trash/``
  instead of erasing it, and ``restore()`` moves it back. ``empty_trash()`` is the explicit,
  separate action that actually deletes.
* **batch-delete threshold** — :func:`batch_delete_reason` decides when "one delete" is really
  a bulk operation that must be confirmed (:data:`DEFAULT_BATCH_DELETE_THRESHOLD`).

Retention is deliberately asymmetric and documented in :class:`RetentionPolicy`: snapshots are
bounded (oldest runs are pruned) because they accumulate silently on every write, while the
trash is **never** auto-pruned — recoverability is the whole point, so only the explicit
``empty_trash`` action removes anything from it.

Honesty note (the plan's "不假装" invariant): a shell ``rm`` is rewritten into ``trash()`` only
when it is a *simple* delete (one ``rm``, literal path targets, no shell operators/wildcards).
Anything else falls through to the batch-delete threshold and the normal approval path, and is
**not** recoverable — :data:`SHELL_TRASH_COVERAGE` records exactly which shapes are covered so
the UI/audit can say so instead of implying every delete can be undone.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import stat
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Optional

from .risk import RiskClass, classify
from .workspace_snapshot import (
    _normalize_os_root_alias,
    has_any_symlink_ancestor,
    has_symlink_component,
)

if TYPE_CHECKING:
    from .provenance import WriteRecord

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Batch-delete threshold
# --------------------------------------------------------------------------- #

# Why 50, and what makes that number safe (Owner spec, Track G · G2 ③): only a **strictly
# enumerated** delete is ever weighed against this number — the target count comes from parsing
# the command, and a shape whose targets cannot be established statically (wildcards, chaining,
# pipes, substitution, a nested shell, `find -delete`) is escalated to a person **whatever the
# number is** (see the ``unknown`` branch of :func:`batch_delete_reason`). So the band this value
# governs is "one `rm` naming N literal paths inside the command's own working directory", which
# the shell path turns into a recoverable trash move, and the person is told which it is — on the
# card and in the result (``coworker/recovery_delete_signal.py``). With the tighter 10 this same
# band would have been interrupted for an enumeration the product can already list and undo.
#
# The residual exposure, stated rather than implied: a literal list between 11 and this number
# runs without a card when the session's mode would auto-allow it, so an operator who also turns
# the recovery layer **off** has made that band unrecoverable — the delete's own result says so
# ("恢复功能当前是关闭的…"), and the card clause says so before it. Tighten it with
# `[recovery].batch_delete_threshold` when the workload wants the older behaviour; the number is a
# configuration value, not a constant of the product.
DEFAULT_BATCH_DELETE_THRESHOLD = 50

_SEGMENT_SPLIT = re.compile(r"\|\||&&|;|\n|\|")
_WILDCARD = re.compile(r"[*?]|\[[^\]]*\]")
_WRAPPERS = frozenset({"sudo", "doas", "env", "nohup", "setsid", "nice", "ionice", "time",
                       "command", "exec", "xargs"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
# Substitution / eval shapes make the target list unknowable without running the command.
_OPAQUE = re.compile(r"\$\(|`|\$\{|<\(|>\(")
_UNCCOUNTABLE_HEADS = frozenset({"unlink", "shred", "srm"})


@dataclass(frozen=True)
class DeleteTargets:
    """The delete set a command implies.

    ``unknown`` means "there is a delete here but the target count cannot be established
    statically" (wildcards, nested shells, substitution, ``find -delete``). The caller treats
    unknown as over-threshold: confirmation is the fail-closed answer.
    """

    count: int
    unknown: bool
    heads: tuple[str, ...] = ()


def _basename(token: str) -> str:
    return token.rsplit("/", 1)[-1]


def _head(tokens: list[str]) -> list[str]:
    """Drop leading ``VAR=value`` assignments and single-command wrappers."""
    tokens = list(tokens)
    for _ in range(8):
        while tokens and "=" in tokens[0] and not tokens[0].startswith("-") and "/" not in tokens[0]:
            tokens.pop(0)
        if not tokens:
            return tokens
        if _basename(tokens[0]) not in _WRAPPERS:
            return tokens
        tokens.pop(0)
        while tokens and tokens[0].startswith("-"):
            tokens.pop(0)
    return tokens


def _shell_c_payload(tokens: list[str]) -> Optional[str]:
    if "-c" not in tokens:
        return None
    index = tokens.index("-c") + 1
    return tokens[index] if index < len(tokens) else None


def _rm_targets(tokens: list[str]) -> tuple[list[str], bool]:
    """(targets, unknown) for one ``rm`` argv."""
    targets: list[str] = []
    unknown = False
    after_separator = False
    for token in tokens[1:]:
        if token == "--":
            after_separator = True
            continue
        if not after_separator and token.startswith("-") and len(token) > 1:
            if token == "--no-preserve-root":
                unknown = True
            continue
        targets.append(token)
    if any(_WILDCARD.search(t) for t in targets):
        unknown = True
    if any(_OPAQUE.search(t) for t in targets):
        unknown = True
    return targets, unknown


def delete_targets(command: str) -> Optional[DeleteTargets]:
    """Count the paths a command deletes, or ``None`` when it is not a delete command.

    Recognises plain ``rm`` / ``unlink`` invocations and ``find … -delete``. A delete shape
    whose target set cannot be established statically (wildcards, ``$(…)``/backticks, a nested
    ``sh -c '…'``, ``find -delete``) reports ``unknown=True`` — callers treat that as
    over-threshold, never as zero.
    """
    if not command or not str(command).strip():
        return None
    text = str(command)
    count = 0
    unknown = False
    heads: list[str] = []
    saw_delete = False
    for chunk in _SEGMENT_SPLIT.split(text):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            tokens = shlex.split(chunk)
        except ValueError:
            # Unparseable quoting still counts as a delete if the word is present; we cannot
            # bound the targets, so the safe answer is "unknown".
            if re.search(r"(?:^|[\s;&|])rm\b", chunk):
                saw_delete, unknown = True, True
                heads.append("rm")
            continue
        if not tokens:
            continue
        head = _head(tokens)
        if head and _basename(head[0]) in _SHELLS:
            payload = _shell_c_payload(head)
            if payload is not None:
                # A nested shell: count what we can, but the outer shape is opaque.
                nested = delete_targets(payload)
                if nested is not None:
                    saw_delete = True
                    count += nested.count
                    unknown = True
                    heads.extend(nested.heads)
                continue
        if not head:
            continue
        name = _basename(head[0])
        if name == "rm":
            targets, rm_unknown = _rm_targets(head)
            saw_delete = True
            count += len(targets)
            unknown = unknown or rm_unknown
            heads.append("rm")
        elif name in _UNCCOUNTABLE_HEADS:
            # Non-recoverable erase commands (`unlink`/`shred`/`srm`) bypass shell trash
            # rewriting and must always require explicit user confirmation even in Mode.AUTO.
            saw_delete = True
            count += max(0, len(head) - 1)
            unknown = True
            heads.append(name)
        elif name == "find" and any(t == "-delete" for t in head[1:]):
            saw_delete = True
            unknown = True
            heads.append("find")
        elif _OPAQUE.search(chunk) and re.search(r"(?:^|\s)rm\b", chunk):
            saw_delete = True
            unknown = True
            heads.append("rm")
    if not saw_delete:
        return None
    return DeleteTargets(count=count, unknown=unknown, heads=tuple(dict.fromkeys(heads)))


def batch_delete_reason(command: str, threshold: int) -> Optional[str]:
    """Why this command must be confirmed as a bulk delete, or ``None`` when it need not be.

    Deterministic and model-free, so it can gate at the permission layer every time.
    """
    targets = delete_targets(command)
    if targets is None:
        return None
    if targets.unknown:
        return (
            f"这次删除的目标数不清（通配符／嵌套 shell／变量替换），无法与批量删除阈值 {threshold} "
            f"比较；请明确确认"
        )
    if targets.count > threshold:
        return (
            f"这一动作一次删除 {targets.count} 个路径，超过批量删除阈值 {threshold}；请明确确认"
        )
    return None


# --------------------------------------------------------------------------- #
# Recoverable delete shapes (what the shell path rewrites into trash())
# --------------------------------------------------------------------------- #

# The exact delete shapes ``trash_command`` can make recoverable. Recorded as data so the audit
# and UI can state what "delete is recoverable" does and does not mean.
SHELL_TRASH_COVERAGE: dict[str, Any] = {
    "recoverable": [
        "a single `rm` with literal path targets (no shell operators, no wildcards)",
        "a single `rm -r` / `rm -rf` over literal paths (same restriction)",
    ],
    "not_recoverable": [
        "shell chaining / pipes / redirection / command substitution around the delete",
        "wildcard targets (``rm *.log``)",
        "``find … -delete`` and other programs that erase bytes without going through `rm`",
        "anything the hard floor refuses (it never reaches the recovery layer)",
    ],
}

# The recovery layer's own scope, recorded as data for the same reason: a defence that implies
# coverage it does not have is worse than no defence.
RECOVERY_COVERAGE: dict[str, Any] = {
    "covered": [
        "files written / edited / patched by the session's file tools (snapshotted once per "
        "turn, per path, before the change)",
        "a simple `rm` run through the session's run_shell (moved to the trash instead)",
    ],
    "not_covered": [
        "writes and deletes performed by a sub-agent's own engine — that loop keeps its own "
        "executor and is not wired to this store",
        "other programs that erase bytes without going through the session's tools "
        "(a script's own unlink, a build tool's clean, an `mv` overwrite)",
        "changes made by the user or another process outside this session",
        "the trash is never auto-pruned, so it does consume disk until empty_trash is run",
    ],
    # Permanent deletion is not a single action. Naming both keeps the claim checkable.
    "permanent_delete_paths": [
        "`empty_trash()` — explicit, user-invoked: removes the trash entries and their bytes",
        "`_prune()` / `prune()` — automatic retention: removes snapshot runs that fall outside "
        "`keep_snapshot_runs` / `max_snapshot_bytes`; every removed run is recorded in the "
        "manifest as a `prune` row",
    ],
}


def _simple_rm_targets(command: str) -> Optional[list[str]]:
    """Literal targets of a single, simple ``rm`` — or ``None`` if the shape is not covered.

    Requires: exactly one command segment, ``rm`` at the head (after wrappers), no shell
    operators (so no chaining/substitution/redirection), at least one literal path target, and
    no wildcards. Anything else is left to the normal approval path.
    """
    text = str(command or "").strip()
    if not text or _SEGMENT_SPLIT.search(text):
        return None
    if any(op in text for op in (">", "<", "`", "$(", "(", "\n")):
        return None
    if _OPAQUE.search(text):
        return None
    try:
        tokens = shlex.split(text)
    except ValueError:
        return None
    head = _head(tokens)
    if not head or _basename(head[0]) != "rm":
        return None
    targets, unknown = _rm_targets(head)
    if unknown or not targets:
        return None
    if any(_WILDCARD.search(t) for t in targets):
        return None
    return targets


def simple_rm_targets(command: str) -> Optional[list[str]]:
    """Public form of :func:`_simple_rm_targets` (the shapes ``trash`` can make recoverable)."""
    return _simple_rm_targets(command)


# --------------------------------------------------------------------------- #
# Which files a write tool is about to touch (so the engine can snapshot first)
# --------------------------------------------------------------------------- #

_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$", re.M)
_DIFF_PLUS_RE = re.compile(r"^\+\+\+\s+(.+?)\s*$", re.M)
_DIFF_MINUS_RE = re.compile(r"^---\s+(.+?)\s*$", re.M)

# The tools whose file targets are snapshotted before they run (阶段 11 recoverability). Kept
# here, next to the snapshot code, rather than imported from `risk.WRITE_TOOLS`, because a write
# tool that only mutates remote state must not trigger a local snapshot.
SNAPSHOT_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "replace_in_file",
        "apply_patch",
        "apply_unified_diff",
        "office_document",
    }
)

#: **930 交付完整性**：`run_shell` 也能产生可交付的文件（模型把成品 `cp` 进工作目录是最自然的
#: 做法之一），所以它和上面四个工具一起构成"哪些账**可以**当交付证据"的集合。注意这只说"允许
#: 哪种工具"，不说"这条账就够了"：shell 的账还必须带上引擎自己核到的字节变化（
#: ``WriteRecord.observed_change``），判定在 `projects/delivery.py::prepare_delivery`。
SHELL_WRITE_TOOL = "run_shell"
DELIVERY_WRITE_TOOLS = SNAPSHOT_WRITE_TOOLS | {SHELL_WRITE_TOOL}


def _clean_patch_path(raw: str) -> str:
    token = raw.strip().strip('"').split("\t", 1)[0].strip()
    if token in {"/dev/null", "dev/null"}:
        return ""
    # Unified diffs conventionally carry `a/` / `b/` prefixes.
    for prefix in ("a/", "b/"):
        if token.startswith(prefix):
            token = token[len(prefix):]
            break
    return token


def write_targets(tool_name: str, arguments: Optional[dict[str, Any]]) -> list[str]:
    """The file paths a file-mutating tool is about to modify (best effort, order-preserving).

    ``write_file`` / ``replace_in_file`` name one ``path``; the patch tools name their files in
    the patch text (``*** Update File:`` for the Codex envelope, ``+++``/``---`` headers for a
    unified diff). Unknown tools and unparsable patches return ``[]`` — the snapshot is a
    best-effort safety net, never a precondition for the write to run.
    """
    arguments = arguments or {}
    if tool_name in {"write_file", "replace_in_file"}:
        path = arguments.get("path")
        return [str(path)] if isinstance(path, str) and path.strip() else []
    if tool_name == "office_document":
        if classify(tool_name, arguments=arguments) is RiskClass.READ:
            return []
        path = arguments.get("path") or arguments.get("output_path")
        return [str(path)] if isinstance(path, str) and path.strip() else []
    if tool_name == "apply_patch":
        patch = arguments.get("patch")
        if not isinstance(patch, str):
            return []
        return list(dict.fromkeys(p for p in _PATCH_FILE_RE.findall(patch) if p.strip()))
    if tool_name == "apply_unified_diff":
        diff = arguments.get("diff")
        if not isinstance(diff, str):
            return []
        found = [_clean_patch_path(m) for m in _DIFF_PLUS_RE.findall(diff)]
        found += [_clean_patch_path(m) for m in _DIFF_MINUS_RE.findall(diff)]
        return list(dict.fromkeys(p for p in found if p))
    return []


# --------------------------------------------------------------------------- #
# Retention
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RetentionPolicy:
    """How long recovery data is kept. Asymmetric on purpose (see the module docstring)."""

    keep_snapshot_runs: int = 50
    max_snapshot_bytes: int = 1_073_741_824  # 1 GiB
    trash_auto_prune: bool = False  # never auto-delete the trash; empty_trash is explicit

    def to_dict(self) -> dict[str, Any]:
        return {
            "keep_snapshot_runs": self.keep_snapshot_runs,
            "max_snapshot_bytes": self.max_snapshot_bytes,
            "trash_auto_prune": self.trash_auto_prune,
            "note": (
                "snapshots are bounded (oldest runs pruned); the trash is never auto-pruned — "
                "only the explicit empty_trash action removes entries"
            ),
        }


# --------------------------------------------------------------------------- #
# The store
# --------------------------------------------------------------------------- #


@dataclass
class SnapshotRecord:
    id: str
    run: str
    seq: int
    src: str
    dst: str
    bytes: int
    at: float
    reason: str = ""
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run": self.run,
            "seq": self.seq,
            "src": self.src,
            "dst": self.dst,
            "bytes": self.bytes,
            "at": self.at,
            "reason": self.reason,
            "source": self.source,
        }


@dataclass
class TrashEntry:
    id: str
    src: str
    dst: str
    bytes: int
    is_dir: bool
    at: float
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "src": self.src,
            "dst": self.dst,
            "bytes": self.bytes,
            "is_dir": self.is_dir,
            "at": self.at,
            "reason": self.reason,
        }


class RecoveryError(RuntimeError):
    """A recovery operation refused to run (bad path, occupied destination, missing entry)."""


def _validate_optional_message_count(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("pre_turn_message_count must be a non-negative integer")
    return value


def tree_bytes(path: Path) -> int:
    if path.is_symlink():
        try:
            return len(os.readlink(path))
        except OSError:
            return 0
    if path.is_file():
        try:
            return path.lstat().st_size
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                child = Path(root) / name
                st = child.lstat()
                total += len(os.readlink(child)) if stat.S_ISLNK(st.st_mode) else st.st_size
            except OSError:
                continue
    return total


def _copy_snapshot_entry(source: Path, destination: Path) -> None:
    if not source.is_symlink() and source.is_dir():
        shutil.copytree(source, destination, symlinks=True)
    else:
        shutil.copy2(source, destination, follow_symlinks=False)


def _entry_version(path: Path) -> tuple[int, ...] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    # Copying an entry may update its access time, which is not an edit.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _file_sha256(path: Path) -> str:
    """Return hex SHA-256 for a regular non-symlink file (no symlink ancestors), or '' otherwise."""
    if has_any_symlink_ancestor(path, check_final=True):
        return ""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return ""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return ""
    except OSError:
        os.close(fd)
        return ""
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ""


class RecoveryStore:
    """Snapshot + trash for one home. Rooted under the product state dir, never the workspace."""

    def __init__(
        self,
        root: Optional[str | Path] = None,
        *,
        retention: Optional[RetentionPolicy] = None,
        enabled: bool = True,
    ) -> None:
        if root is None:
            from .secrets import state_dir

            root = state_dir() / "recovery"
        self.root = Path(root).expanduser().resolve()
        self.retention = retention or RetentionPolicy()
        self.enabled = bool(enabled)
        self._lock = threading.RLock()
        self._run: str = ""
        self._seq: int = 0
        self._seen: set[str] = set()
        self._created_seen: set[str] = set()
        self._pre_turn_message_count: Optional[int] = None
        self.session_id: str = ""
        self._turn_index: int = 0
        # Per-session bookkeeping views (audit fix 2026-09-19 P0-3②): the bytes stay
        # home-wide, the "is this run already snapshotted" set does not.
        self._session_views: dict[str, "SessionRecoveryStore"] = {}

    def _ensure(self) -> None:
        """Create the store's directories on first real use.

        Deliberately lazy: constructing the store (which every session does at build time) must
        not write anything, so a session that never deletes or overwrites never touches the
        state dir at all.
        """
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.trash_dir.mkdir(parents=True, exist_ok=True)

    # -- locations --------------------------------------------------------------
    @property
    def snapshots_dir(self) -> Path:
        return self.root / "snapshots"

    @property
    def trash_dir(self) -> Path:
        return self.root / "trash"

    @property
    def manifest_path(self) -> Path:
        return self.root / "manifest.jsonl"

    def status(self) -> dict[str, Any]:
        trash = self.list_trash()
        snaps = self.list_snapshots()
        return {
            "enabled": self.enabled,
            "root": str(self.root),
            "snapshot_runs": len({s.get("run") for s in snaps}),
            "snapshot_entries": len(snaps),
            "snapshot_bytes": sum(int(s.get("bytes") or 0) for s in snaps),
            "trash_entries": len(trash),
            "trash_bytes": sum(int(t.get("bytes") or 0) for t in trash),
            "retention": self.retention.to_dict(),
            "shell_trash_coverage": SHELL_TRASH_COVERAGE,
            "recovery_coverage": RECOVERY_COVERAGE,
        }

    # -- manifest ---------------------------------------------------------------
    def _append(self, event: dict[str, Any], *, durable: bool = False) -> None:
        event = {"at": time.time(), **event}
        line = json.dumps(event, sort_keys=True, default=str)
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            with open(self.manifest_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                if durable:
                    fh.flush()
                    os.fsync(fh.fileno())

    def _events(self) -> list[dict[str, Any]]:
        try:
            text = self.manifest_path.read_text(encoding="utf-8")
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    # -- turn scoping -----------------------------------------------------------
    def begin_turn(
        self,
        turn_id: Optional[str] = None,
        *,
        turn_index: Optional[int] = None,
        pre_turn_message_count: Optional[int] = None,
    ) -> str:
        """Start a snapshot run. A path is snapshotted at most once per run ("每轮首次修改前")."""
        validated_count = _validate_optional_message_count(pre_turn_message_count)
        with self._lock:
            self._run = str(turn_id) if turn_id else uuid.uuid4().hex[:12]
            self._seq = 0
            self._seen = set()
            self._created_seen = set()
            self._pre_turn_message_count = validated_count
            self._turn_index = int(turn_index) if turn_index is not None else (self._turn_index + 1)
            self._prune()
            return self._run

    # -- snapshots --------------------------------------------------------------
    def _guarded(
        self,
        path: str | Path,
        *,
        follow_final_symlink: bool = True,
        reject_final_symlink: bool = False,
        workspace: Optional[str | Path] = None,
    ) -> Path:
        raw_text = str(path or "")
        if not raw_text or "\x00" in raw_text:
            raise RecoveryError(f"invalid recovery path: {path!r}")
        candidate = Path(raw_text).expanduser()
        if follow_final_symlink:
            try:
                resolved = candidate.resolve()
            except OSError as exc:
                raise RecoveryError(f"cannot resolve recovery path: {exc}") from exc
            if resolved == self.root or self.root in resolved.parents or resolved in self.root.parents:
                raise RecoveryError(f"refusing to recover the recovery store itself: {resolved}")
            if reject_final_symlink and has_any_symlink_ancestor(candidate, check_final=True):
                raise RecoveryError(f"refusing symlink path: {candidate}")
            if workspace is not None and str(workspace).strip():
                if has_symlink_component(workspace, candidate, check_final=True):
                    raise RecoveryError(f"refusing path outside workspace or through symlink: {candidate}")
            return resolved

        if ".." in candidate.parts:
            raise RecoveryError(f"refusing relative parent traversal in recovery path: {candidate}")
        if not candidate.is_absolute():
            candidate = _normalize_os_root_alias(Path.cwd()) / candidate
        else:
            candidate = _normalize_os_root_alias(candidate)
        if ".." in candidate.parts:
            raise RecoveryError(f"refusing parent traversal in recovery path: {candidate}")

        if has_any_symlink_ancestor(candidate, check_final=reject_final_symlink):
            raise RecoveryError(f"refusing to traverse symlink parent or target: {candidate}")

        try:
            if candidate.parent.exists() and candidate.parent.resolve(strict=False) != candidate.parent:
                raise RecoveryError(f"refusing to traverse symlink parent directory: {candidate}")
        except OSError as exc:
            raise RecoveryError(f"cannot validate recovery parent directory: {exc}") from exc

        if candidate == self.root or self.root in candidate.parents or candidate in self.root.parents:
            raise RecoveryError(f"refusing to recover the recovery store itself: {candidate}")
        try:
            resolved_check = candidate.resolve(strict=False)
            if (
                resolved_check == self.root
                or self.root in resolved_check.parents
                or resolved_check in self.root.parents
            ):
                raise RecoveryError(f"refusing to recover the recovery store itself: {resolved_check}")
        except OSError as exc:
            raise RecoveryError(f"cannot validate recovery boundary: {exc}") from exc

        if workspace is not None and str(workspace).strip():
            if has_symlink_component(workspace, candidate, check_final=reject_final_symlink):
                raise RecoveryError(f"refusing path outside workspace or through symlink: {candidate}")
            ws_root = Path(workspace).expanduser().resolve()
            try:
                rel_ws = candidate.relative_to(ws_root)
            except ValueError as exc:
                raise RecoveryError(f"refusing path outside workspace: {candidate}") from exc
            if rel_ws == Path("."):
                raise RecoveryError(f"refusing to operate on workspace root itself: {candidate}")

        return candidate

    def snapshot(
        self,
        path: str | Path,
        *,
        reason: str = "",
        source: str = "",
    ) -> Optional[SnapshotRecord]:
        """Copy ``path`` (file or directory) before it is modified. ``None`` when there is
        nothing to snapshot (missing path) or this run already took a snapshot of it."""
        if not self.enabled:
            return None
        target = self._guarded(path)
        if not target.exists() and not target.is_symlink():
            return None
        key = str(target)
        with self._lock:
            if key in self._seen:
                return None
            self._ensure()
            run = self._run or self.begin_turn()
            self._seen.add(key)
            self._seq += 1
            seq = self._seq
            entry_id = uuid.uuid4().hex[:16]
            dst = self.snapshots_dir / run / f"{seq:04d}-{entry_id}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                if target.is_dir() and not target.is_symlink():
                    shutil.copytree(target, dst, symlinks=True)
                else:
                    shutil.copy2(target, dst)
            except OSError as exc:
                raise RecoveryError(f"snapshot failed for {target}: {exc}") from exc
            size = tree_bytes(dst)
            digest = _file_sha256(dst)
            record = SnapshotRecord(
                id=entry_id, run=run, seq=seq, src=str(target), dst=str(dst),
                bytes=size, at=time.time(), reason=reason, source=source,
            )
        event: dict[str, Any] = {"kind": "snapshot", **record.to_dict()}
        if self.session_id:
            event["session_id"] = self.session_id
        if self._turn_index > 0:
            event["turn_index"] = int(self._turn_index)
        if self._pre_turn_message_count is not None:
            event["pre_turn_message_count"] = int(self._pre_turn_message_count)
        if digest:
            event["sha256"] = digest
        self._append(event)
        return record

    def snapshot_many(
        self, paths: Iterable[str | Path], *, reason: str = "", source: str = ""
    ) -> list[SnapshotRecord]:
        out: list[SnapshotRecord] = []
        for path in paths:
            record = self.snapshot(path, reason=reason, source=source)
            if record is not None:
                out.append(record)
        return out

    def snapshot_bytes(
        self,
        path: str | Path,
        raw: bytes,
        *,
        reason: str = "",
        source: str = "",
        workspace: Optional[str | Path] = None,
    ) -> Optional[SnapshotRecord]:
        """Persist exact pre-change ``raw`` bytes as a standard per-turn snapshot.

        Used when a bounded pre-shell baseline cache captured the pre-turn bytes of a file
        before an opaque shell command modified or deleted it. Respects per-turn deduplication
        so an existing file-tool snapshot is never overwritten.
        """
        if not self.enabled:
            return None
        target = self._guarded(
            path,
            follow_final_symlink=False,
            reject_final_symlink=True,
            workspace=workspace,
        )
        key = str(target)
        payload = bytes(raw)
        digest = hashlib.sha256(payload).hexdigest()
        with self._lock:
            if key in self._seen:
                return None
            self._ensure()
            run = self._run or self.begin_turn()
            self._seen.add(key)
            self._seq += 1
            seq = self._seq
            entry_id = uuid.uuid4().hex[:16]
            dst = self.snapshots_dir / run / f"{seq:04d}-{entry_id}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
            except OSError as exc:
                dst.unlink(missing_ok=True)
                raise RecoveryError(f"snapshot_bytes failed for {target}: {exc}") from exc
            record = SnapshotRecord(
                id=entry_id,
                run=run,
                seq=seq,
                src=key,
                dst=str(dst),
                bytes=len(payload),
                at=time.time(),
                reason=reason,
                source=source,
            )
        event: dict[str, Any] = {"kind": "snapshot", **record.to_dict(), "sha256": digest}
        if self.session_id:
            event["session_id"] = self.session_id
        if self._turn_index > 0:
            event["turn_index"] = int(self._turn_index)
        if self._pre_turn_message_count is not None:
            event["pre_turn_message_count"] = int(self._pre_turn_message_count)
        self._append(event)
        return record

    def record_created_file(
        self,
        path: str | Path,
        *,
        source: str = "",
        reason: str = "created-in-turn",
        workspace: Optional[str | Path] = None,
    ) -> Optional[dict[str, Any]]:
        """Record that ``path`` was newly created in the current turn.

        Enables turn checkpoints to surface newly created files (from ``write_file``,
        ``office_document``, ``run_shell``, etc.) in diffs and safely move them into
        :meth:`trash` on rewind rather than leaving them behind or permanently unlinking them.
        """
        if not self.enabled:
            return None
        target = self._guarded(
            path,
            follow_final_symlink=False,
            reject_final_symlink=True,
            workspace=workspace,
        )
        key = str(target)
        with self._lock:
            if key in self._seen or key in self._created_seen:
                return None
            run = self._run or self.begin_turn()
            self._created_seen.add(key)
            event: dict[str, Any] = {
                "kind": "turn_file_created",
                "id": uuid.uuid4().hex[:16],
                "run": run,
                "src": key,
                "source": str(source or ""),
                "reason": str(reason or "created-in-turn"),
            }
            if self.session_id:
                event["session_id"] = self.session_id
            if self._turn_index > 0:
                event["turn_index"] = int(self._turn_index)
            if self._pre_turn_message_count is not None:
                event["pre_turn_message_count"] = int(self._pre_turn_message_count)
        self._append(event)
        return event

    def _normalize_change_entry(
        self, entry: Any, default_status: str, *, workspace: str = ""
    ) -> Optional[dict[str, Any]]:
        if hasattr(entry, "to_dict") and callable(entry.to_dict):
            raw = dict(entry.to_dict())
        elif isinstance(entry, dict):
            raw = dict(entry)
        elif isinstance(entry, (str, Path)):
            raw = {"path": str(entry), "status": default_status}
        else:
            return None
        raw_path = raw.get("path") or raw.get("src") or ""
        if not raw_path:
            return None
        try:
            guarded = self._guarded(
                raw_path,
                follow_final_symlink=False,
                reject_final_symlink=True,
                workspace=workspace or None,
            )
        except RecoveryError:
            return None
        status = str(raw.get("status") or default_status)
        if status not in {"added", "modified", "deleted"}:
            status = default_status
        return {
            "path": str(guarded),
            "rel_path": str(raw.get("rel_path") or ""),
            "status": status,
            "is_binary": bool(raw.get("is_binary", False)),
            "too_large": bool(raw.get("too_large", False)),
            "before_exists": bool(raw.get("before_exists", status != "added")),
            "after_exists": bool(raw.get("after_exists", status != "deleted")),
            "before_bytes": int(raw.get("before_bytes") or 0),
            "after_bytes": int(raw.get("after_bytes") or 0),
            "before_sha256": str(raw.get("before_sha256") or ""),
            "after_sha256": str(raw.get("after_sha256") or ""),
            "baseline_available": bool(raw.get("baseline_available", status == "added")),
            "baseline_source": str(raw.get("baseline_source") or ""),
        }

    def record_turn_changes(
        self,
        *,
        added: Iterable[Any] = (),
        modified: Iterable[Any] = (),
        deleted: Iterable[Any] = (),
        pre_turn_message_count: Optional[int] = None,
        workspace: str = "",
        truncated: bool = False,
        truncation_reason: str = "",
        scan_ms: float = 0.0,
        shell_baseline_mode: str = "",
        diff: Optional[Any] = None,
        run: Optional[str] = None,
        turn_index: Optional[int] = None,
    ) -> Optional[dict[str, Any]]:
        """Record a post-turn workspace change summary (``added`` / ``modified`` / ``deleted``)
        and ``pre_turn_message_count`` for the current turn checkpoint."""
        if not self.enabled:
            return None
        if diff is not None:
            if not added and hasattr(diff, "added"):
                added = diff.added
            if not modified and hasattr(diff, "modified"):
                modified = diff.modified
            if not deleted and hasattr(diff, "deleted"):
                deleted = diff.deleted
            if pre_turn_message_count is None and hasattr(diff, "pre_turn_message_count"):
                pre_turn_message_count = diff.pre_turn_message_count
            if not workspace and hasattr(diff, "workspace"):
                workspace = str(diff.workspace or "")
            if not truncated and hasattr(diff, "truncated"):
                truncated = bool(diff.truncated)
            if not truncation_reason and hasattr(diff, "truncation_reason"):
                truncation_reason = str(diff.truncation_reason or "")
            if not scan_ms and hasattr(diff, "scan_ms"):
                scan_ms = float(diff.scan_ms or 0.0)
            if not shell_baseline_mode and hasattr(diff, "shell_baseline_mode"):
                shell_baseline_mode = str(diff.shell_baseline_mode or "")

        validated_msg_count = _validate_optional_message_count(pre_turn_message_count)

        norm_added = [
            item
            for item in (
                self._normalize_change_entry(x, "added", workspace=workspace) for x in (added or ())
            )
            if item is not None
        ]
        norm_modified = [
            item
            for item in (
                self._normalize_change_entry(x, "modified", workspace=workspace)
                for x in (modified or ())
            )
            if item is not None
        ]
        norm_deleted = [
            item
            for item in (
                self._normalize_change_entry(x, "deleted", workspace=workspace)
                for x in (deleted or ())
            )
            if item is not None
        ]

        with self._lock:
            msg_count = (
                validated_msg_count
                if validated_msg_count is not None
                else self._pre_turn_message_count
            )
            if (
                not norm_added
                and not norm_modified
                and not norm_deleted
                and not self._seen
                and not self._created_seen
                and not truncated
            ):
                return None
            active_run = str(run or self._run or self.begin_turn())
            effective_turn = (
                int(turn_index)
                if turn_index is not None and int(turn_index) > 0
                else int(self._turn_index)
            )
            for item in norm_added:
                if item["path"] not in self._seen:
                    self._created_seen.add(item["path"])
            event: dict[str, Any] = {
                "kind": "turn_checkpoint_summary",
                "id": uuid.uuid4().hex[:16],
                "run": active_run,
                "workspace": str(workspace or ""),
                "added": norm_added,
                "modified": norm_modified,
                "deleted": norm_deleted,
                "truncated": bool(truncated),
                "truncation_reason": str(truncation_reason or ""),
                "scan_ms": round(float(scan_ms or 0.0), 2),
                "shell_baseline_mode": str(shell_baseline_mode or ""),
            }
            if self.session_id:
                event["session_id"] = self.session_id
            if effective_turn > 0:
                event["turn_index"] = effective_turn
            if msg_count is not None:
                event["pre_turn_message_count"] = int(msg_count)
        self._append(event)
        return event

    def retain_task_write(self, write: WriteRecord, *, readable_roots: tuple[Path, ...]) -> None:
        """Archive the bytes of a persisted write for the task's read-only history."""
        if not self.enabled or self.retention.keep_snapshot_runs <= 0 or write.length is None:
            return
        limit = self.retention.max_snapshot_bytes
        if limit > 0 and write.length > limit:
            return
        from .projects.delivery import DeliveryError, checked_digest, read_checked_snapshot

        target = Path(write.target)
        if target != self._guarded(target):
            return
        try:
            raw = read_checked_snapshot(target, sha256=checked_digest(write.sha256, ledger=True),
                                        size_bytes=write.length, readable_roots=readable_roots)
        except DeliveryError:
            return  # The name or bytes changed after the write was recorded.

        with self._lock:
            self._ensure()
            run = self._run or self.begin_turn()
            self._seq += 1
            entry_id = uuid.uuid4().hex[:16]
            folder = self.snapshots_dir / run
            folder.mkdir(mode=0o700, exist_ok=True)
            if folder.resolve() != folder:
                raise RecoveryError("task write archive moved")
            destination = folder / f"{self._seq:04d}-{entry_id}"
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                record = SnapshotRecord(
                    id=entry_id, run=run, seq=self._seq, src=write.target, dst=str(destination),
                    bytes=len(raw), at=write.at, source=write.tool,
                )
                # The receipt publishes only a complete copy. The source and its
                # normal undo snapshots are unaffected by failure here.
                self._append({"kind": "task_write_snapshot", **record.to_dict(), "write": write.to_dict()},
                             durable=True)
            except BaseException:
                destination.unlink(missing_ok=True)
                raise

    def list_snapshots(self, *, task_write: WriteRecord | None = None) -> list[dict[str, Any]]:
        write = task_write.to_dict() if task_write is not None else None
        # Task history may also use an exact older undo snapshot. Task-specific
        # copies are visible only for the matching write, not as undo operations.
        return [row for row in self._events() if row.get("kind") == "snapshot" or
                (write is not None and row.get("kind") == "task_write_snapshot" and row.get("write") == write)]

    def _snapshot_before_restore(self, original: Path) -> SnapshotRecord:
        # Each explicit restore gets its own backup, independent of an engine turn's
        # first-write deduplication. Use the existing on-disk and list formats.
        if not self.enabled:
            raise RecoveryError("snapshot store disabled")
        self._ensure()
        entry_id = uuid.uuid4().hex[:16]
        run = f"restore-{entry_id}"
        folder = self.snapshots_dir / run
        folder.mkdir(mode=0o700)
        destination = folder / f"0001-{entry_id}"
        try:
            _copy_snapshot_entry(original, destination)
            record = SnapshotRecord(
                id=entry_id, run=run, seq=1, src=str(original), dst=str(destination),
                bytes=tree_bytes(destination), at=time.time(), reason="pre-restore",
                source="restore_snapshot",
            )
            self._append({"kind": "snapshot", **record.to_dict()})
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return record

    def create_protective_backup(
        self,
        original: Path,
        *,
        run: str,
        seq: int,
        reason: str = "pre-rewind",
        source: str = "rewind_turn_files",
        session_id: str = "",
        workspace: Optional[str | Path] = None,
    ) -> SnapshotRecord:
        """Save a reverse protective backup copy of ``original`` under a dedicated run.

        Uses the standard snapshot manifest format so the reverse copy can also be
        restored individually if the user decides to undo a turn rewind.
        """
        if not self.enabled:
            raise RecoveryError("snapshot store disabled")
        target = _normalize_os_root_alias(Path(original).expanduser())
        if (
            not target.is_absolute()
            or "\x00" in str(target)
            or ".." in target.parts
            or target.is_symlink()
            or has_any_symlink_ancestor(target, check_final=True)
            or (workspace is not None and str(workspace).strip() and has_symlink_component(workspace, target, check_final=True))
        ):
            raise RecoveryError(f"refusing protective backup of symlink or unsafe path: {original}")
        self._ensure()
        entry_id = uuid.uuid4().hex[:16]
        folder = self.snapshots_dir / run
        folder.mkdir(mode=0o700, exist_ok=True)
        destination = folder / f"{seq:04d}-{entry_id}"
        try:
            _copy_snapshot_entry(target, destination)
            digest = _file_sha256(destination)
            record = SnapshotRecord(
                id=entry_id,
                run=run,
                seq=seq,
                src=str(target),
                dst=str(destination),
                bytes=tree_bytes(destination),
                at=time.time(),
                reason=reason,
                source=source,
            )
            event: dict[str, Any] = {"kind": "snapshot", **record.to_dict()}
            if session_id:
                event["session_id"] = session_id
            if digest:
                event["sha256"] = digest
            self._append(event)
        except Exception:
            if destination.is_dir() and not destination.is_symlink():
                shutil.rmtree(destination, ignore_errors=True)
            else:
                destination.unlink(missing_ok=True)
            raise
        return record

    def restore_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        """Restore one recorded path, keeping its current contents in a separate snapshot."""
        with self._lock:
            match = next(
                (e for e in self._events() if e.get("kind") == "snapshot"
                 and e.get("id") == snapshot_id),
                None,
            )
            if match is None:
                raise RecoveryError(f"no snapshot with id {snapshot_id}")
            source = Path(str(match.get("dst")))
            original = _normalize_os_root_alias(Path(str(match.get("src"))))
            if _entry_version(source) is None:
                raise RecoveryError(f"snapshot payload is gone: {source}")
            # The stored path was resolved when captured. Do not follow an intervening
            # directory symlink or final symlink to a new destination, or recover into the store itself.
            if (
                not original.is_absolute()
                or ".." in original.parts
                or original.is_symlink()
                or has_any_symlink_ancestor(original, check_final=True)
                or (original.parent.exists() and original.parent.resolve() != original.parent)
                or original == self.root
                or self.root in original.parents
                or original in self.root.parents
            ):
                raise RecoveryError("snapshot destination is no longer in its recorded location")
            original.parent.mkdir(parents=True, exist_ok=True)
            if has_any_symlink_ancestor(original, check_final=True) or original.parent.resolve() != original.parent:
                raise RecoveryError("snapshot destination is no longer in its recorded location")
            staging = Path(tempfile.mkdtemp(prefix=".kdna-restore-", dir=original.parent))
            replacement = staging / "replacement"
            displaced = staging / "previous"
            backup = None
            installed = False
            try:
                _copy_snapshot_entry(source, replacement)
                current = _entry_version(original)
                move_directory = current is not None and (
                    (original.is_dir() and not original.is_symlink())
                    or (replacement.is_dir() and not replacement.is_symlink())
                )
                if current is not None:
                    backup = self._snapshot_before_restore(original)
                if _entry_version(original) != current:
                    raise RecoveryError("snapshot destination changed while it was being saved")
                if has_any_symlink_ancestor(original, check_final=True) or original.parent.resolve() != original.parent:
                    raise RecoveryError("snapshot destination is no longer in its recorded location")
                if move_directory:
                    # A directory cannot portably replace an occupied path atomically.
                    # Retain the exact current entry until installation succeeds.
                    os.replace(original, displaced)
                try:
                    os.replace(replacement, original)
                except OSError:
                    if move_directory and _entry_version(original) is None:
                        os.replace(displaced, original)
                    raise
                installed = True
            finally:
                # If even a directory rollback fails, leave the displaced entry on
                # disk as well as its registered snapshot.
                if installed or _entry_version(displaced) is None:
                    shutil.rmtree(staging, ignore_errors=True)
            try:
                event = {"kind": "snapshot_restored", "id": snapshot_id, "src": str(original)}
                if backup:
                    event["backup_id"] = backup.id
                self._append(event)
                if backup:
                    self._prune(protected_runs=(backup.run,))
            except OSError:
                # Installation already happened and the backup was recorded first.
                logger.warning("Snapshot restored, but recovery bookkeeping did not finish")
        return {"ok": True, "id": snapshot_id, "restored": str(original)}

    # -- trash ------------------------------------------------------------------
    def trash(
        self,
        path: str | Path,
        *,
        reason: str = "",
        workspace: Optional[str | Path] = None,
        reject_final_symlink: bool = False,
    ) -> TrashEntry:
        """Move ``path`` into the trash (recoverable) instead of erasing it."""
        if not self.enabled:
            raise RecoveryError("the recovery store is disabled; refusing a plain delete")
        target = self._guarded(
            path,
            follow_final_symlink=False,
            reject_final_symlink=reject_final_symlink,
            workspace=workspace,
        )
        if not target.exists() and not target.is_symlink():
            raise RecoveryError(f"nothing to delete: {target}")
        entry_id = uuid.uuid4().hex[:16]
        is_dir = target.is_dir() and not target.is_symlink()
        size = tree_bytes(target)
        dst = self.trash_dir / entry_id / target.name
        with self._lock:
            # Re-verify parent & containment inside the lock right before moving (close TOCTOU).
            if (
                has_any_symlink_ancestor(target, check_final=reject_final_symlink)
                or not target.parent.exists()
                or target.parent.resolve() != target.parent
                or (
                    workspace is not None
                    and str(workspace).strip()
                    and has_symlink_component(workspace, target, check_final=reject_final_symlink)
                )
            ):
                raise RecoveryError(f"trash target parent or symlink boundary changed: {target}")
            if not target.exists() and not target.is_symlink():
                raise RecoveryError(f"nothing to delete: {target}")
            self._ensure()
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.move(str(target), str(dst))
            except OSError as exc:
                raise RecoveryError(f"trash move failed for {target}: {exc}") from exc
            entry = TrashEntry(
                id=entry_id, src=str(target), dst=str(dst), bytes=size,
                is_dir=is_dir, at=time.time(), reason=reason,
            )
        self._append({"kind": "trash", **entry.to_dict()})
        return entry

    def trash_many(self, paths: Iterable[str | Path], *, reason: str = "") -> list[TrashEntry]:
        out: list[TrashEntry] = []
        for path in paths:
            out.append(self.trash(path, reason=reason))
        return out

    def list_trash(self) -> list[dict[str, Any]]:
        live = {p.name for p in self.trash_dir.iterdir() if p.is_dir()} if self.trash_dir.is_dir() else set()
        entries = []
        seen: set[str] = set()
        for event in self._events():
            if event.get("kind") != "trash":
                continue
            entry_id = str(event.get("id") or "")
            if entry_id in live and entry_id not in seen:
                seen.add(entry_id)
                entries.append(event)
        return sorted(entries, key=lambda e: float(e.get("at") or 0), reverse=True)

    def restore(
        self,
        entry_id: str,
        *,
        overwrite: bool = False,
        workspace: Optional[str | Path] = None,
    ) -> dict[str, Any]:
        """Move a trashed entry back to where it came from, refusing parent or overwrite symlinks."""
        with self._lock:
            match = next(
                (e for e in self._events() if e.get("kind") == "trash"
                 and e.get("id") == entry_id),
                None,
            )
            if match is None:
                raise RecoveryError(f"no trash entry with id {entry_id}")
            src = Path(str(match.get("dst")))
            raw_original_str = str(match.get("src") or "")
            if not raw_original_str or "\x00" in raw_original_str:
                raise RecoveryError("trash destination is invalid")
            original = _normalize_os_root_alias(Path(raw_original_str))
            # Same rule as the snapshot half: the payload may be the link a delete removed, and
            # a dangling link is still the payload — refusing it would make an accepted delete
            # impossible to undo.
            if not src.exists() and not src.is_symlink():
                raise RecoveryError(f"trash payload is gone: {src}")
            # Reject relative, parent-traversing, store-overlapping, symlink-parent, or out-of-workspace paths.
            if (
                not original.is_absolute()
                or ".." in original.parts
                or original == self.root
                or self.root in original.parents
                or original in self.root.parents
                or has_any_symlink_ancestor(original, check_final=False)
                or (original.parent.exists() and original.parent.resolve() != original.parent)
            ):
                raise RecoveryError("trash destination is no longer in its recorded location")
            if workspace is not None and str(workspace).strip():
                if has_symlink_component(workspace, original, check_final=False):
                    raise RecoveryError("trash destination escapes workspace or traverses symlink")
                ws_root = Path(workspace).expanduser().resolve()
                try:
                    rel_ws = original.relative_to(ws_root)
                except ValueError as exc:
                    raise RecoveryError("trash destination is outside workspace") from exc
                if rel_ws == Path("."):
                    raise RecoveryError("trash destination cannot be workspace root")
            # A dangling symlink occupies the path even though Path.exists() is False for it;
            # the surface promises an occupied original is refused unless overwrite was asked
            # for, so the guard has to test is_symlink() too.
            if (original.exists() or original.is_symlink()) and not overwrite:
                raise RecoveryError(
                    f"{original} already exists; pass overwrite=True to replace it"
                )
            if overwrite and original.is_symlink():
                raise RecoveryError("refusing to overwrite a symlink destination")
            original.parent.mkdir(parents=True, exist_ok=True)
            # Re-verify parent directory is still real and non-symlink right before mutating disk.
            if (
                has_any_symlink_ancestor(original, check_final=False)
                or original.parent.resolve() != original.parent
                or (
                    workspace is not None
                    and str(workspace).strip()
                    and has_symlink_component(workspace, original, check_final=False)
                )
            ):
                raise RecoveryError("trash destination parent changed to symlink")
            if overwrite and original.is_symlink():
                raise RecoveryError("refusing to overwrite a symlink destination")
            if overwrite and original.exists():
                if original.is_dir() and not original.is_symlink():
                    shutil.rmtree(original)
                else:
                    original.unlink()
            shutil.move(str(src), str(original))
            shutil.rmtree(src.parent, ignore_errors=True)
        self._append({"kind": "restore", "id": entry_id, "src": str(original)})
        return {"ok": True, "id": entry_id, "restored": str(original)}

    def empty_trash(self) -> dict[str, Any]:
        """The explicit "empty the trash" action — the only *user-invoked* permanent delete.

        阶段 13 (audit fix P0-3③): this used to be described as "the only permanent deletion",
        which was not true — :meth:`_prune` also removes bytes for good when older snapshot
        runs fall outside the retention policy. Both paths are now named, and pruning records
        what it removed in the manifest instead of deleting silently. The trash itself is
        still never auto-pruned (``RetentionPolicy.trash_auto_prune`` is False and stays so);
        the thing that is bounded automatically is the *snapshot* store.
        """
        with self._lock:
            entries = self.list_trash()
            removed = 0
            freed = 0
            if self.trash_dir.is_dir():
                for child in list(self.trash_dir.iterdir()):
                    try:
                        if child.is_dir() and not child.is_symlink():
                            shutil.rmtree(child)
                        else:
                            child.unlink()
                        removed += 1
                    except OSError:
                        continue
                freed = sum(int(e.get("bytes") or 0) for e in entries)
        self._append({"kind": "empty", "removed": removed, "bytes": freed})
        return {"ok": True, "removed": removed, "bytes": freed, "entries": entries}

    # -- retention --------------------------------------------------------------
    def _prune(self, *, protected_runs: tuple[str, ...] = ()) -> None:
        """Bound the snapshot store — the second, automatic permanent-delete path.

        Never touches the trash (see :class:`RetentionPolicy`), but it does delete snapshot
        runs for good once the run count or byte budget is exceeded, and it records every
        removed run in the manifest so the deletion is auditable rather than silent.
        """
        if not self.snapshots_dir.is_dir():
            return
        runs = sorted(
            (p for p in self.snapshots_dir.iterdir() if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
        )
        keep = max(0, int(self.retention.keep_snapshot_runs))
        protected = {self._run, *protected_runs}
        # The run in progress may not have a directory yet (directories are created lazily on
        # the first snapshot), so reserve a slot for it — otherwise pruning lags one run behind.
        reserved = 1 if self._run and not (self.snapshots_dir / self._run).is_dir() else 0
        target = max(0, keep - reserved)
        removed: list[str] = []
        freed = 0
        # Drop by count first (never the run in progress)…
        while len(runs) > target:
            victim = next((r for r in runs if r.name not in protected), None)
            if victim is None:
                break
            freed += tree_bytes(victim)
            shutil.rmtree(victim, ignore_errors=True)
            removed.append(victim.name)
            runs.remove(victim)
        # …then by total bytes.
        limit = max(0, int(self.retention.max_snapshot_bytes))
        if limit:
            total = sum(tree_bytes(r) for r in runs)
            for run in list(runs):
                if total <= limit:
                    break
                if run.name in protected:
                    continue
                size = tree_bytes(run)
                total -= size
                freed += size
                shutil.rmtree(run, ignore_errors=True)
                removed.append(run.name)
        if removed:
            self._append({"kind": "prune", "removed_runs": removed, "bytes": freed})

    def prune(self) -> None:
        with self._lock:
            self._prune()

    # -- per-session views ------------------------------------------------------
    def for_session(self, session_id: str) -> "SessionRecoveryStore":
        """This session's view of the store (see :class:`SessionRecoveryStore`).

        One view per session id, so a rebuilt engine for the same session keeps the same
        "which files has this turn already snapshotted" set while a *different* session can
        never clear it. An empty session id keeps the unbound store (single-session use such
        as the CLI and the tests).
        """
        if not session_id:
            return self
        with self._lock:
            view = self._session_views.get(str(session_id))
            if view is None:
                view = SessionRecoveryStore(self, str(session_id))
                self._session_views[str(session_id)] = view
            return view


class SessionRecoveryStore(RecoveryStore):
    """One session's view of a home-wide :class:`RecoveryStore`.

    The snapshot and trash *bytes* are deliberately home-wide: a restart, another session or
    the Settings UI must find them, and the manifest is one append-only file. The **turn
    bookkeeping** is not home-wide and must not be shared. Before this view existed the
    manager handed every engine the same store object, so two sessions raced on one
    ``_run``/``_seen`` pair: session B's ``begin_turn()`` cleared session A's "already
    snapshotted" set, and A's next write snapshotted a file that had *already* been modified
    — the "restore" then put the modified bytes back (audit 2026-09-19 P0-3②).

    The view shares the parent's root, retention policy, enabled flag and lock (so manifest
    appends and directory mutations stay serialized across sessions) and owns only its own
    ``_run`` / ``_seq`` / ``_seen``. Every other method is inherited unchanged.
    """

    def __init__(self, parent: RecoveryStore, session_id: str) -> None:
        # Deliberately not calling ``super().__init__``: this is a view over the parent's
        # storage, not a second store rooted somewhere else.
        self._parent = parent
        self.root = parent.root
        self.retention = parent.retention
        self.enabled = parent.enabled
        self._lock = parent._lock
        self._session_views = parent._session_views
        self._run = ""
        self._seq = 0
        self._seen = set()
        self._created_seen = set()
        self._pre_turn_message_count = None
        self.session_id = str(session_id)
        self._turn_index = 0

    def for_session(self, session_id: str) -> "SessionRecoveryStore":
        """A view of a view is the view for that session (never a third layer)."""
        if not session_id or str(session_id) == self.session_id:
            return self
        return self._parent.for_session(session_id)


def make_recovery_store(settings: Optional[dict[str, Any]] = None) -> RecoveryStore:
    """Build the store a session uses from the global ``[recovery]`` config table."""
    settings = dict(settings or {})

    def _int(key: str, default: int) -> int:
        try:
            return int(settings.get(key, default))
        except (TypeError, ValueError):
            return default

    retention = RetentionPolicy(
        keep_snapshot_runs=_int("keep_snapshot_runs", RetentionPolicy.keep_snapshot_runs),
        max_snapshot_bytes=_int("max_snapshot_bytes", RetentionPolicy.max_snapshot_bytes),
    )
    return RecoveryStore(
        root=settings.get("root") or None,
        retention=retention,
        enabled=bool(settings.get("enabled", True)),
    )
