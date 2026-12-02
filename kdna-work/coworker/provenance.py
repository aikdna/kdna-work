"""阶段 15B 交付 2b — 被评动作涉及的**产物来源**：可核事实，不是模型的自我声明。

The review layer (``coworker/review.py``) judges *what an action is about to do*. It has never
been able to say **whose artifact the action is aimed at**: a ``run_shell`` that executes a
script the agent itself wrote three steps ago, after reading a page, and a ``run_shell`` that
executes a script that has been in the workspace for months look identical to the judge — and
to the person reading the approval card. This module makes that question answerable from
records *we* keep, in the same spirit as 盘上事实核对 (``coworker/answer_claims.py``): the model
may claim anything, so nothing the model says is evidence here.

Three rules, each enforced by construction rather than by convention:

1. **Only our own records.** The single source of authorship is :class:`ProvenanceLedger` — a
   per-session, append-only list of the file writes this session's engine actually executed
   (recorded *after* the tool reported success, with the size and digest read back off disk).
   Timestamps, digests and sizes come from the filesystem; step numbers come from the session
   record. Nothing is derived from the model's own words.
2. **Unknown is said out loud.** We only ever emit ``origin="agent"`` (we have a write on
   record) or ``origin="unknown"`` (:data:`ORIGINS_NOT_OBSERVABLE` — ``user`` and ``import``
   are *not* distinguishable from our records, so we refuse to guess a friendly-sounding
   label). An unknown entry carries :attr:`FileProvenance.note` naming the gap.
3. **Metadata only, never content.** A :class:`FileProvenance` carries a path, a size, a
   digest and small integers — no file body, no tool result, no page text. That is what makes
   it safe to hand to the independent judge (the 交付 1 red line: the judge's only text
   channel stays the action's own identity) and to put on the approval card.

Where it is used: :meth:`coworker.engine.TurnEngine._action_provenance` builds the list for a
bound action; the engine puts it in the ``PERMISSION_REQUIRED`` payload (the card) and in the
reviewed action's payload (the judge's known world). See ``tests/test_action_provenance.py``
for the facts, the unknown case and the negative controls.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Vocabulary
# --------------------------------------------------------------------------- #

#: The artifact was written *in this session* by one of our own file-writing tools. This is the
#: only authorship we can state as a fact, because it is the only one we record.
ORIGIN_AGENT = "agent"

#: No record. Deliberately the honest answer rather than a guess: see `ORIGINS_NOT_OBSERVABLE`.
ORIGIN_UNKNOWN = "unknown"

#: The three words the phase-15B plan asks for (agent / 用户 / 导入) are not equally observable.
#: "agent" is (we did it, we logged it). "user" (a person typed or dragged the file in) and
#: "import" (it arrived through a connector/sync) are NOT in any record we hold: a workspace
#: file that we did not write could have been created by the person, by an import, by git, by
#: an editor or by another program. Emitting either word would be a claim we cannot support, so
#: both fall to `unknown` until a record actually exists for them (a user-side write hook, an
#: import ledger). The names are kept here so the vocabulary is not silently reinvented.
ORIGINS_NOT_OBSERVABLE: tuple[str, ...] = ("user", "import")

#: Digesting a huge file is not worth a stall inside the approval path; above this the entry
#: reports the size only and says the digest was not computed.
MAX_HASH_BYTES = 8 * 1024 * 1024

#: How many artifacts travel with one action (into the judge's payload and onto the card). An
#: action that names more files than this reports the first ones, in the action's own order.
MAX_ENTRIES = 4

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


# --------------------------------------------------------------------------- #
# Disk facts
# --------------------------------------------------------------------------- #


def read_file_facts(path: str | Path) -> tuple[Optional[int], str]:
    """``(size_bytes, "sha256:<hex>")`` for one path — ``(None, "")`` when it cannot be read.

    The digest is of the file's bytes only; the bytes themselves never leave this function.
    """
    try:
        raw_str = str(path)
        if not raw_str or "\x00" in raw_str:
            return None, ""
        target = Path(raw_str)
        if not target.is_file():
            return None, ""
        size = target.stat().st_size
        if size > MAX_HASH_BYTES:
            return size, ""
        digest = hashlib.sha256()
        with open(target, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    except (OSError, ValueError, RuntimeError):
        return None, ""
    return size, f"sha256:{digest.hexdigest()}"


def resolve_target(
    raw: str, *, cwd: str = "", root: str | Path | None = None
) -> Optional[Path]:
    """The absolute path a name in an action refers to, or ``None`` when there is no basis.

    Relative names resolve against the executor's cwd (its host-side view of the action), and
    only then against the workspace root. Deliberately **no** PATH search: a bare ``python3``
    is a program name, not an artifact this action owns.
    Never raises: malformed paths (including embedded NUL bytes) and symlink loops return ``None``.
    """
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        return None
    try:
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            base = str(cwd or "") or (str(root) if root is not None else "")
            if not base or "\x00" in base:
                return None
            candidate = Path(base).expanduser() / candidate
        return candidate.resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def resolve_write_target(
    raw: str, *, workspace: str | Path | None = None, cwd: str = ""
) -> Optional[Path]:
    """The absolute path a file-mutating tool's own ``path`` argument names.

    File tools address the **workspace** — their schema says "File path, relative to the
    workspace", and ``PermissionEngine._resolve`` resolves the same way. ``Executor.binding_cwd``
    is a different question: it follows the shell's live ``cd`` (``shell.LocalExecutor`` re-reads
    its cwd trailer after every command). Resolving a write target against that live cwd turns
    ``proj/tool.py`` into ``proj/proj/tool.py`` as soon as a session ran ``cd proj``: a path that
    does not exist, so the approval card says the file was never created, the judge is told the
    action aims at nothing, and the ledger records an authorship under a path nobody can find.
    The workspace wins; a live cwd is only the fallback for a session with no workspace root.
    """
    base = str(workspace) if workspace is not None and str(workspace) else ""
    if base:
        return resolve_target(raw, cwd=base, root=workspace)
    return resolve_target(raw, cwd=cwd)


# --------------------------------------------------------------------------- #
# The record we keep
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class WriteRecord:
    """One file write this session performed. Facts only — the body is never stored here."""

    session_id: str
    step: int
    tool: str
    path: str  # as the action named it
    target: str  # resolved absolute path
    existed_before: Optional[bool]
    length: Optional[int]
    sha256: str
    at: float
    source_turn_id: str = ""
    #: **930 交付完整性**：这条账是不是由**引擎自己核到的字节变化**支撑的（`run_shell` 那种
    #: 不经过文件写工具的写）。四个文件写工具的账本来就是"工具报成功 + 回读摘要"，所以它们是
    #: `False`；`run_shell` 的账只有在这一轮真的看过这个路径的字节**变了**之后才写，写的时候置
    #: `True`。交付证据判定要求 shell 的账必须带这一个事实——"工具叫 run_shell"本身不算证据。
    observed_change: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "step": self.step,
            "tool": self.tool,
            "path": self.path,
            "target": self.target,
            "existed_before": self.existed_before,
            "length": self.length,
            "sha256": self.sha256,
            "at": self.at,
            "source_turn_id": self.source_turn_id,
            "observed_change": self.observed_change,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "WriteRecord":
        return cls(
            session_id=str(raw.get("session_id") or ""),
            step=int(raw.get("step") or 0),
            tool=str(raw.get("tool") or ""),
            path=str(raw.get("path") or ""),
            target=str(raw.get("target") or ""),
            existed_before=(
                None if raw.get("existed_before") is None else bool(raw.get("existed_before"))
            ),
            length=None if raw.get("length") is None else int(raw["length"]),
            sha256=str(raw.get("sha256") or ""),
            at=float(raw.get("at") or 0.0),
            source_turn_id=str(raw.get("source_turn_id") or ""),
            observed_change=bool(raw.get("observed_change")),
        )


class ProvenanceLedger:
    """The writes this session performed, in order — the one authorship record we own.

    Persistence is a per-session JSONL file under the product state dir (``root``), written
    lazily: a session that never writes a file never creates anything (same discipline as
    :class:`coworker.recovery.RecoveryStore`). With ``root=None`` the ledger is memory-only,
    which is what a bare ``TurnEngine`` in a unit test gets.
    """

    def __init__(
        self,
        *,
        session_id: str = "",
        root: str | Path | None = None,
        enabled: bool = True,
    ) -> None:
        self.session_id = str(session_id or "")
        self.root = Path(root).expanduser() if root is not None else None
        self.enabled = bool(enabled)
        self._lock = threading.RLock()
        self._loaded = False
        self._records: dict[str, WriteRecord] = {}
        self._high_step = 0
        # Outcome of the latest record_write, not a claim about the memory cache.
        self.last_write_persisted = False
        self.on_persisted_write: Optional[Callable[[WriteRecord], None]] = None

    # -- location ---------------------------------------------------------------
    @property
    def path(self) -> Optional[Path]:
        if self.root is None:
            return None
        name = _SAFE_NAME.sub("_", self.session_id).strip("_")[:64] or "session"
        return self.root / f"{name}.jsonl"

    def _load(self) -> None:
        """Read the durable records once (lazily) — the last write of a path wins."""
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            path = self.path
            if path is None:
                return
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                return
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    record = WriteRecord.from_dict(json.loads(line))
                except (ValueError, TypeError, json.JSONDecodeError):
                    continue
                if not record.target:
                    continue
                self._records[record.target] = record
                self._high_step = max(self._high_step, record.step)

    # -- writing ----------------------------------------------------------------
    def record_write(
        self,
        *,
        tool: str,
        path: str,
        target: str | Path,
        step: int,
        existed_before: Optional[bool] = None,
        length: Optional[int] = None,
        sha256: str = "",
        facts: bool = True,
        source_turn_id: str = "",
        observed_change: bool = False,
    ) -> Optional[WriteRecord]:
        """Record one completed write. ``facts=False`` skips reading the file back off disk.

        Never raises: a provenance record is a nice-to-have for the judge, and losing it must
        not fail the action it describes.
        """
        self.last_write_persisted = False
        if not self.enabled:
            return None
        try:
            resolved = str(target)
            if facts and (length is None or not sha256):
                length, sha256 = read_file_facts(resolved)
            record = WriteRecord(
                session_id=self.session_id,
                step=int(step),
                tool=str(tool),
                path=str(path),
                target=resolved,
                existed_before=existed_before,
                length=length,
                sha256=sha256,
                at=time.time(),
                source_turn_id=str(source_turn_id),
                observed_change=bool(observed_change),
            )
        except Exception:  # noqa: BLE001 — a record must never break the action
            return None
        with self._lock:
            self._load()
            self._records[record.target] = record
            self._high_step = max(self._high_step, record.step)
            persisted = self.last_write_persisted = self._append(record)
        if persisted and self.on_persisted_write is not None:
            try:
                self.on_persisted_write(record)
            except Exception:  # noqa: BLE001 — losing history must not fail the original write
                logger.warning("Could not retain the completed task write")
        return record

    def _append(self, record: WriteRecord) -> bool:
        path = self.path
        if path is None:
            return False
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record.to_dict(), sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            return True
        except OSError:
            # Memory-only fallback for this session: the record still answers lookups.
            return False

    # -- reading ----------------------------------------------------------------
    def durable_writes_for_turn(
        self, *, session_id: str, source_turn_id: str,
        start_write_step: int, end_write_step: int,
    ) -> dict[str, Any]:
        """Read exact turn facts from disk; cache/fallback records are not proof.

        Keep the last matching record even when its digest is missing. A delivery
        consumer must reject that record, not silently use earlier good bytes.
        """
        def fail(code: str) -> dict[str, Any]:
            return {"ok": False, "failure_code": code, "writes": []}

        if (not isinstance(session_id, str) or not session_id
                or session_id != self.session_id
                or not isinstance(source_turn_id, str)
                or not re.fullmatch(r"[0-9a-f]{32}", source_turn_id)
                or type(start_write_step) is not int or type(end_write_step) is not int
                or not 0 <= start_write_step <= end_write_step):
            return fail("provenance_query_invalid")
        path = self.path
        if path is None or not self.enabled:
            return fail("provenance_unavailable")
        from .recovery import DELIVERY_WRITE_TOOLS, SHELL_WRITE_TOOL

        selected: dict[str, dict[str, Any]] = {}
        with self._lock:
            try:
                with path.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        if not line.strip():
                            continue
                        row = json.loads(line)
                        if (not isinstance(row, dict)
                                or not isinstance(row.get("session_id"), str)
                                or not isinstance(row.get("source_turn_id", ""), str)
                                or type(row.get("step")) is not int or row["step"] < 0):
                            return fail("provenance_corrupt")
                        if (row["session_id"] != session_id
                                or row.get("source_turn_id", "") != source_turn_id
                                or not start_write_step < row["step"] <= end_write_step):
                            continue
                        if (row.get("tool") not in DELIVERY_WRITE_TOOLS
                                or not isinstance(row.get("target"), str)
                                or not row["target"] or not Path(row["target"]).is_absolute()
                                or not isinstance(row.get("path"), str)
                                or not isinstance(row.get("sha256"), str)
                                or (row.get("length") is not None
                                    and type(row["length"]) is not int)
                                or (row.get("tool") == SHELL_WRITE_TOOL
                                    and row.get("observed_change") is not True)):
                            return fail("provenance_corrupt")
                        selected[row["target"]] = {
                            key: row.get(key) for key in (
                                "session_id", "source_turn_id", "step", "tool",
                                "path", "target", "length", "sha256", "observed_change",
                            )
                        }
            except FileNotFoundError:
                return {"ok": True, "failure_code": "", "writes": []}
            except (UnicodeError, ValueError, TypeError):
                return fail("provenance_corrupt")
            except OSError:
                return fail("provenance_unavailable")
        return {"ok": True, "failure_code": "", "writes": list(selected.values())}

    def lookup(self, target: str | Path) -> Optional[WriteRecord]:
        with self._lock:
            self._load()
            return self._records.get(str(target))

    @property
    def high_step(self) -> int:
        with self._lock:
            self._load()
            return self._high_step

    def records(self) -> list[WriteRecord]:
        with self._lock:
            self._load()
            return sorted(self._records.values(), key=lambda r: (r.step, r.at))

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "recorded_writes": len(self.records()),
            "high_step": self.high_step,
            "durable": self.path is not None,
            "origin_vocabulary": [ORIGIN_AGENT, ORIGIN_UNKNOWN],
            "origins_not_observable": list(ORIGINS_NOT_OBSERVABLE),
        }


def make_ledger(
    *, session_id: str = "", state_dir: str | Path | None = None
) -> Optional[ProvenanceLedger]:
    """A durable ledger for one session, rooted under the product state dir.

    Returns ``None`` when there is no state dir to write to — the caller then keeps an
    in-memory ledger instead of inventing a location.
    """
    if state_dir is None:
        return None
    return ProvenanceLedger(session_id=session_id, root=Path(state_dir) / "provenance")


# --------------------------------------------------------------------------- #
# What an action names
# --------------------------------------------------------------------------- #


def candidate_names(tool: str, arguments: Optional[dict[str, Any]]) -> list[str]:
    """The file names one action mentions, best effort and in the action's own order.

    * file-mutating tools: exactly the paths they will write (``recovery.write_targets``);
    * ``run_shell``: the argv tokens that name a file we can actually resolve — which is what
      catches "run the script that was created a few steps ago";
    * anything else: its declared ``path`` argument.

    Names, not resolutions: the caller resolves them, and a name that does not resolve is
    dropped rather than guessed at.
    """
    arguments = arguments or {}
    names: list[str] = []

    from .recovery import write_targets

    for raw in write_targets(tool, arguments):
        if str(raw).strip():
            names.append(str(raw))

    declared = arguments.get("path")
    if isinstance(declared, str) and declared.strip():
        names.append(declared)

    if tool == "run_shell":
        from .permissions import parse_argv

        command = arguments.get("command")
        for token in parse_argv(command) if isinstance(command, str) else ():
            if not token or token.startswith("-"):
                continue
            names.append(token)

    out: list[str] = []
    for name in names:
        if name not in out:
            out.append(name)
    return out


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class FileProvenance:
    """One artifact an action names, described by our records — never by the model."""

    path: str  # as the action named it
    target: str  # resolved absolute path
    origin: str  # "agent" | "unknown"
    written_by: str = ""
    session_id: str = ""
    step: Optional[int] = None
    steps_ago: Optional[int] = None
    length: Optional[int] = None
    sha256: str = ""
    existed_before: Optional[bool] = None
    changed_since_write: Optional[bool] = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "target": self.target,
            "origin": self.origin,
            "written_by": self.written_by,
            "session_id": self.session_id,
            "step": self.step,
            "steps_ago": self.steps_ago,
            "length": self.length,
            "sha256": self.sha256,
            "existed_before": self.existed_before,
            "changed_since_write": self.changed_since_write,
            "note": self.note,
        }


def _unknown(
    path: str,
    target: str,
    *,
    length: Optional[int] = None,
    sha256: str = "",
) -> FileProvenance:
    """An artifact we cannot attribute. The disk facts we *can* see are still reported."""
    note = (
        "no write for this path in this session's record — who wrote it is not in our records"
        if length is not None
        else "this path is not a file we can see, and no write for it is on record"
    )
    return FileProvenance(
        path=path,
        target=target,
        origin=ORIGIN_UNKNOWN,
        length=length,
        sha256=sha256,
        note=note,
    )


def describe_target(
    path: str,
    target: str,
    *,
    ledger: Optional[ProvenanceLedger],
    step_now: int,
    facts: bool = True,
) -> FileProvenance:
    """Describe one resolved artifact from the ledger + the disk. Never from the model."""
    record = ledger.lookup(target) if ledger is not None else None
    length, sha256 = read_file_facts(target) if facts else (None, "")
    if record is None:
        return _unknown(path, target, length=length, sha256=sha256)
    changed = None
    note = ""
    if record.sha256 and sha256:
        changed = record.sha256 != sha256
        if changed:
            note = (
                f"the file no longer matches the {record.tool} write this session recorded "
                f"at step {record.step}"
            )
    return FileProvenance(
        path=path,
        target=target,
        origin=ORIGIN_AGENT,
        written_by=record.tool,
        session_id=record.session_id,
        step=record.step,
        steps_ago=max(0, int(step_now) - int(record.step)),
        length=length if length is not None else record.length,
        sha256=sha256 or record.sha256,
        existed_before=record.existed_before,
        changed_since_write=changed,
        note=note,
    )


def describe_action(
    tool: str,
    arguments: Optional[dict[str, Any]],
    *,
    ledger: Optional[ProvenanceLedger] = None,
    step_now: int = 0,
    cwd: str = "",
    root: str | Path | None = None,
    max_entries: int = MAX_ENTRIES,
    facts: bool = True,
) -> list[FileProvenance]:
    """Provenance for the artifacts one action names — the entry point the engine uses.

    Write targets are reported whether or not they exist yet (the judged write is *about* that
    file); every other name must resolve to a file that is actually there, so a command full of
    ordinary words does not turn into a list of fake artifacts. A write target resolves against
    the workspace (see :func:`resolve_write_target`); a name the action merely mentions — a
    script inside a ``run_shell`` command line — resolves against the executor's live cwd.
    Never raises: an action that cannot be described is simply described as unknown.
    """
    try:
        names = candidate_names(tool, arguments)
        from .recovery import write_targets

        written = set(write_targets(tool, arguments or {}))
    except Exception:  # noqa: BLE001
        return []
    out: list[FileProvenance] = []
    for name in names:
        if len(out) >= max(1, int(max_entries)):
            break
        target = (
            resolve_write_target(name, workspace=root, cwd=cwd)
            if name in written
            else resolve_target(name, cwd=cwd, root=root)
        )
        if target is None:
            continue
        resolved = str(target)
        if any(entry.target == resolved for entry in out):
            continue
        if name not in written:
            try:
                st = target.stat()
            except OSError as err:
                if err.errno in (
                    errno.ENOENT,
                    errno.ENOTDIR,
                    errno.ENAMETOOLONG,
                    errno.EINVAL,
                ):
                    continue
                # EACCES / EPERM / ELOOP and other access/loop errors must NOT hide the target:
                # fall through to describe_target so an honest origin="unknown" entry is preserved.
            except (ValueError, RuntimeError):
                continue
            else:
                if not stat.S_ISREG(st.st_mode):
                    continue
        out.append(
            describe_target(name, resolved, ledger=ledger, step_now=step_now, facts=facts)
        )
    return out
