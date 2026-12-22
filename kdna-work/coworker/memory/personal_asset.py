"""Personal memory as a KDNA judgment asset — the asset-backed write path (Phase 2).

This is the third governance tier of the KDNA asset protocol (see the Phase 2
design doc, §1.5): a single first-party, private, resident asset ``kdna:me:preferences``
that holds the user's durable facts and interaction preferences, distinct from
third-party judgment assets (``kdna:lib:*``, activation-ledger governed) and
machine-extracted memory (``kdna:memory-auto:*``, library governed).

Design constraints
------------------
* **File-first** — the asset is one plain ``.kdna`` file in the user state dir;
  it IS the source of truth. Deleting it = forgetting everything.
* **Session-batch commit** — ``remember``/``forget`` mutate an in-memory working
  buffer; ``commit()`` flushes the buffer to the asset as ONE version bump
  (patch++ + updated_at refresh). The buffer is volatile (crash = lost, like
  unsent chat) — no crash recovery in MVP.
* **Buffer cancellation** — a remember-then-forget within one session cancels
  inside the buffer without touching the asset; a fully-cancelled session does
  not bump the version.
* **forget-last = delete** — removing the final axiom deletes the asset file
  (schema requires ``axioms.minItems: 1``, so an empty axiom list is not a
  valid asset; §4 of the design).
* **why always written** — the Swift domain loader requires ``why`` (non-optional),
  and it doubles as the audit/provenance trail.
* **idempotent** — ``remember`` dedups on ``one_sentence`` so repeated writes do
  not pile up.

Read path is deliberately NOT here: reading is ``kdna_load`` + the resident
channel in ``kdna_injection`` (Phase 2 §8, option B).
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import secrets
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover — non-POSIX fallback (e.g. Windows)
    _fcntl = None

from ..secrets import _reject_symlink_target, _restrict_to_user

ASSET_ID = "kdna:me:preferences"
ASSET_FILE = "kdna-me-preferences.kdna"  # colons are hostile to macOS paths
TITLE = "个人偏好"
HIGHEST_QUESTION = "这个决定合不合这个用户的长期习惯？"
INITIAL_VERSION = "0.1.0"

# Import marker: proves the one-time sqlite import already ran (idempotent).
IMPORT_MARKER = "memory-import.done"

# Resident rendering flips from full to index mode at this size (aligned with the
# upstream MEMORY-SPEC §7 ceiling: the weakest supported setup — a local model with
# an 8k context — binds the budget). Below it every axiom is injected in full; above
# it the newest INDEX_FULL_NEWEST stay full and the rest collapse to one-line
# summaries fetched on demand via kdna_load.
INDEX_THRESHOLD_CHARS = 8_000
INDEX_FULL_NEWEST = 10

# Context-bloat tripwire (Phase 2 §9/§10.2): when the committed memory's resident
# projection passes this length, warn the user and flag retrieval/RAG for scheduling.
# Decoupled from INDEX_THRESHOLD_CHARS on purpose: the tripwire is a *warning*
# threshold, the index flip is a *rendering* switch — different semantics.
TRIPWIRE_CHARS = 2_000


MAX_STATEMENT_LENGTH = 600
MAX_ELABORATION_LENGTH = 2_000
MAX_CONDITION_LENGTH = 240
MAX_CONDITIONS_COUNT = 8
_MAX_RAW_STATEMENT_LENGTH = 2_400
_MAX_RAW_CONDITION_LENGTH = 1_000

_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_NEWLINE_TAB_RE = re.compile(r"[\r\n\t]+")
_CONTROL_AND_BIDI_RE = re.compile(
    r"[\x00-\x1f\x7f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_why() -> str:
    return f"{_now_iso()} 会话中用户陈述的偏好"


def _normalize(s: str) -> str:
    """Normalize text into one safe line: strip ANSI/control/BiDi chars and collapse whitespace."""
    if not isinstance(s, str) or not s:
        return ""
    cleaned = _ANSI_CSI_RE.sub("", s)
    cleaned = _NEWLINE_TAB_RE.sub(" ", cleaned)
    cleaned = _CONTROL_AND_BIDI_RE.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def validate_conditions(
    primary: Any = None,
    alias: Any = None,
    *,
    max_items: int = MAX_CONDITIONS_COUNT,
    max_item_len: int = MAX_CONDITION_LENGTH,
) -> tuple[list[str], Optional[tuple[str, str]]]:
    """Strictly validate and normalize condition lists.

    Accepts ``None``, ``str``, or ``list[str]`` / ``tuple[str, ...]``. Rejects non-string
    values/elements (``int``, ``bool``, ``dict``, ``None`` items, etc.), oversized entries,
    and lists exceeding ``max_items``.
    """
    out: list[str] = []
    seen: set[str] = set()
    for source in (primary, alias):
        if source is None:
            continue
        if isinstance(source, str):
            items: list[Any] = [source]
        elif isinstance(source, (list, tuple)):
            if len(source) > max_items * 4:
                return [], ("NOT_WHEN_TOO_MANY", f"at most {max_items} conditions are allowed")
            items = list(source)
        else:
            return [], ("INVALID_NOT_WHEN", "not_when must be a string or list of strings")

        for item in items:
            if not isinstance(item, str):
                return [], ("INVALID_NOT_WHEN", "each condition in not_when must be a string")
            if len(item) > _MAX_RAW_CONDITION_LENGTH:
                return [], (
                    "NOT_WHEN_TOO_LONG",
                    f"condition exceeds maximum length ({max_item_len})",
                )
            cleaned = _normalize(item)
            if len(cleaned) > max_item_len:
                return [], (
                    "NOT_WHEN_TOO_LONG",
                    f"condition exceeds maximum length ({max_item_len})",
                )
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
                if len(out) > max_items:
                    return [], (
                        "NOT_WHEN_TOO_MANY",
                        f"at most {max_items} conditions are allowed",
                    )
    return out, None


def _normalize_conditions(
    primary: Optional[str | list[str] | tuple[str, ...]] = None,
    alias: Optional[str | list[str] | tuple[str, ...]] = None,
) -> list[str]:
    """Normalize string condition/exception values into a bounded deduplicated list."""
    raw_items: list[str] = []
    for source in (primary, alias):
        if source is None:
            continue
        if isinstance(source, str):
            raw_items.append(source)
        elif isinstance(source, (list, tuple)):
            for item in source:
                if isinstance(item, str):
                    raw_items.append(item)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        cleaned = _normalize(item)
        if not cleaned:
            continue
        if len(cleaned) > MAX_CONDITION_LENGTH:
            cleaned = cleaned[:MAX_CONDITION_LENGTH].rstrip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
            if len(out) >= MAX_CONDITIONS_COUNT:
                break
    return out


_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_FILE_LOCK_LOCAL = threading.local()


def _canonical_lock_key(root: Path) -> str:
    """Stable canonical path key shared across PersonalMemoryStore instances for the same dir."""
    expanded = root.expanduser()
    try:
        return str(expanded.resolve())
    except (OSError, RuntimeError):
        return os.path.abspath(str(expanded))


def _lock_for_root(root: Path) -> threading.RLock:
    key = _canonical_lock_key(root)
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


class PersonalMemoryStore:
    """Manage the single ``kdna:me:preferences`` asset + a volatile session buffer."""

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).expanduser()
        self._asset_path = self._root / ASSET_FILE
        self._lock_path = self._root / f".{ASSET_FILE}.lock"
        # Share one process-wide RLock per canonical root so independent instances
        # targeting the same directory serialize cleanly without lock-order cycles.
        self._lock = _lock_for_root(self._root)
        # Session working set: committed axioms loaded lazily + pending edits.
        # None until first access; forget/remember materialize it.
        self._working: Optional[list[dict[str, Any]]] = None
        self._dirty: bool = False

    # -- path ------------------------------------------------------------------
    @property
    def asset_path(self) -> Path:
        return self._asset_path

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    @contextlib.contextmanager
    def transaction(self, *, create_dir: bool = True):
        """Serialize personal-memory read-modify-write across threads AND OS processes.

        Acquires the per-canonical-path ``threading.RLock`` and a POSIX ``fcntl.flock``
        on ``.kdna-me-preferences.kdna.lock`` (mode ``0o600``, ``O_NOFOLLOW``). Reentrant
        per thread so nested ``commit()`` calls inside a transaction never deadlock.
        """
        _reject_symlink_target(self._asset_path)
        _reject_symlink_target(self._lock_path)
        with self._lock:
            _reject_symlink_target(self._asset_path)
            _reject_symlink_target(self._lock_path)
            if not create_dir and not self._root.exists():
                yield
                return
            if create_dir:
                self._root.mkdir(parents=True, exist_ok=True)
                _reject_symlink_target(self._asset_path)
                _reject_symlink_target(self._lock_path)
                try:
                    _restrict_to_user(self._root, is_dir=True)
                except OSError:
                    pass
            held: dict[str, int] = getattr(_FILE_LOCK_LOCAL, "held", None)
            if held is None:
                held = {}
                _FILE_LOCK_LOCAL.held = held
            key = _canonical_lock_key(self._root)
            if held.get(key, 0) > 0:
                held[key] += 1
                try:
                    yield
                finally:
                    held[key] -= 1
                return
            fd: Optional[int] = None
            if _fcntl is not None:
                flags = os.O_CREAT | os.O_RDWR
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                try:
                    fd = os.open(self._lock_path, flags, 0o600)
                except OSError as exc:
                    if exc.errno == errno.ELOOP:
                        raise PermissionError(
                            f"Refusing to lock symlink: {self._lock_path.name}"
                        ) from exc
                    raise
                try:
                    _restrict_to_user(self._lock_path, is_dir=False)
                except OSError:
                    pass
                try:
                    _fcntl.flock(fd, _fcntl.LOCK_EX)
                except Exception:
                    os.close(fd)
                    raise
            held[key] = 1
            try:
                yield
            finally:
                held[key] -= 1
                if held[key] <= 0:
                    held.pop(key, None)
                if fd is not None:
                    try:
                        _fcntl.flock(fd, _fcntl.LOCK_UN)
                    except OSError:
                        pass
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    # -- committed reads -------------------------------------------------------
    def asset_exists(self) -> bool:
        try:
            _reject_symlink_target(self._asset_path)
        except PermissionError:
            return False
        return self._asset_path.is_file()

    def committed_axioms(self) -> list[dict[str, Any]]:
        """Read the committed axioms straight from the asset file (fresh, not
        the buffer). Returns ``[]`` when no asset exists or it is unreadable —
        read path must never raise."""
        if not self.asset_exists():
            return []
        try:
            from ..tools.kdna_legacy_container import read_layout_file

            layout = read_layout_file(str(self._asset_path))
            payload = layout.payload if isinstance(layout.payload, dict) else {}
            core = payload.get("core") or {}
            axioms = core.get("axioms") or []
            return [a for a in axioms if isinstance(a, dict)]
        except Exception:  # noqa: BLE001 — read path degrades to empty, never raises
            return []

    def committed_version(self) -> str:
        """Current manifest version, or the initial version when no asset yet."""
        if not self.asset_exists():
            return INITIAL_VERSION
        try:
            from ..tools.kdna_legacy_container import read_layout_file

            layout = read_layout_file(str(self._asset_path))
            m = layout.manifest if isinstance(layout.manifest, dict) else {}
            return m.get("version") or INITIAL_VERSION
        except Exception:  # noqa: BLE001
            return INITIAL_VERSION

    # -- buffer (session) ------------------------------------------------------
    def _load_working(self) -> list[dict[str, Any]]:
        if self._working is None:
            self._working = self.committed_axioms()
        return self._working

    def _normalized_set(self, axioms: list[dict[str, Any]]) -> set[str]:
        return {_normalize(a.get("one_sentence") or "") for a in axioms}

    def remember(
        self,
        statement: str,
        *,
        elaboration: Optional[str] = None,
        category: Optional[str] = None,
        applies_when: Optional[list[str]] = None,
        does_not_apply_when: Optional[str | list[str]] = None,
        not_when: Optional[str | list[str]] = None,
        replace_exceptions: bool = False,
        why: Optional[str] = None,
    ) -> dict[str, Any]:
        """Add a fact/preference to the session buffer (dedup on one_sentence).

        ``category`` is a hint only (per §3: fact and instruction both land in
        axioms; only explicit prohibitions go to boundaries). ``why`` carries the
        provenance (defaults to a session-timestamp note; the importer supplies the
        migration provenance instead). ``does_not_apply_when`` (or its alias
        ``not_when``) maps directly to the protocol-native axiom exception list.
        """
        if not isinstance(statement, str):
            return {"ok": False, "code": "INVALID_STATEMENT", "error": "statement must be a string"}
        if len(statement) > _MAX_RAW_STATEMENT_LENGTH:
            return {
                "ok": False,
                "code": "STATEMENT_TOO_LONG",
                "error": f"statement exceeds maximum length ({MAX_STATEMENT_LENGTH})",
            }
        one = _normalize(statement)
        if not one:
            return {"ok": False, "code": "EMPTY_STATEMENT", "error": "statement is empty"}
        if len(one) > MAX_STATEMENT_LENGTH:
            return {
                "ok": False,
                "code": "STATEMENT_TOO_LONG",
                "error": f"statement exceeds maximum length ({MAX_STATEMENT_LENGTH})",
            }

        norm_elab: Optional[str] = None
        if elaboration is not None:
            if not isinstance(elaboration, str):
                return {
                    "ok": False,
                    "code": "INVALID_ELABORATION",
                    "error": "elaboration must be a string",
                }
            norm_elab = _normalize(elaboration)
            if len(norm_elab) > MAX_ELABORATION_LENGTH:
                return {
                    "ok": False,
                    "code": "ELABORATION_TOO_LONG",
                    "error": f"elaboration exceeds maximum length ({MAX_ELABORATION_LENGTH})",
                }

        norm_applies: list[str] = []
        if applies_when is not None:
            norm_applies, applies_err = validate_conditions(applies_when)
            if applies_err is not None:
                return {"ok": False, "code": applies_err[0], "error": applies_err[1]}

        exceptions, exc_err = validate_conditions(does_not_apply_when, not_when)
        if exc_err is not None:
            return {"ok": False, "code": exc_err[0], "error": exc_err[1]}

        safe_why = _normalize(why) if isinstance(why, str) and _normalize(why) else _default_why()

        with self._lock:
            working = self._load_working()
            existing = self._normalized_set(working)
            if one in existing:
                if exceptions or replace_exceptions:
                    updated = False
                    merged_out: list[str] = []
                    for ax in working:
                        if _normalize(ax.get("one_sentence") or "") == one:
                            current_exc = _normalize_conditions(ax.get("does_not_apply_when"))
                            if replace_exceptions:
                                merged = list(exceptions)
                            else:
                                merged, merge_err = validate_conditions(current_exc, exceptions)
                                if merge_err is not None:
                                    return {
                                        "ok": False,
                                        "code": merge_err[0],
                                        "error": merge_err[1],
                                    }
                            merged_out = merged
                            if merged != current_exc:
                                if merged:
                                    ax["does_not_apply_when"] = merged
                                else:
                                    ax.pop("does_not_apply_when", None)
                                if why:
                                    ax["why"] = safe_why
                                updated = True
                            break
                    if updated:
                        self._dirty = True
                        return {
                            "ok": True,
                            "already_present": True,
                            "updated_exceptions": True,
                            "one_sentence": one,
                            "does_not_apply_when": merged_out,
                        }
                return {"ok": True, "already_present": True, "one_sentence": one}
            axiom: dict[str, Any] = {
                "one_sentence": one,
                "full_statement": norm_elab or one,
                "why": safe_why,
            }
            if norm_applies:
                axiom["applies_when"] = norm_applies
            if exceptions:
                axiom["does_not_apply_when"] = exceptions
            working.append(axiom)
            self._dirty = True
            out: dict[str, Any] = {"ok": True, "already_present": False, "one_sentence": one}
            if exceptions:
                out["does_not_apply_when"] = exceptions
            return out

    def remember_keyed(
        self,
        key: str,
        statement: str,
        *,
        applies_when: Optional[list[str]] = None,
        does_not_apply_when: Optional[str | list[str]] = None,
        not_when: Optional[str | list[str]] = None,
        why: Optional[str] = None,
    ) -> dict[str, Any]:
        """Upsert an axiom keyed by ``key``: replace any existing axiom carrying
        the same ``key``, else append. Used by the compaction observer so repeated
        compactions of the SAME session UPDATE one entry instead of growing
        unbounded (mirror of the sqlite key=compaction:<session> behaviour).

        The key rides a private ``key`` field on the axiom dict; the raw payload
        round-trips it (``read_layout_file``), so it survives re-commit.
        """
        if not isinstance(statement, str):
            return {"ok": False, "code": "INVALID_STATEMENT", "error": "statement must be a string"}
        if len(statement) > _MAX_RAW_STATEMENT_LENGTH:
            return {
                "ok": False,
                "code": "STATEMENT_TOO_LONG",
                "error": f"statement exceeds maximum length ({MAX_STATEMENT_LENGTH})",
            }
        one = _normalize(statement)
        if not one:
            return {"ok": False, "code": "EMPTY_STATEMENT", "error": "statement is empty"}
        if len(one) > MAX_STATEMENT_LENGTH:
            return {
                "ok": False,
                "code": "STATEMENT_TOO_LONG",
                "error": f"statement exceeds maximum length ({MAX_STATEMENT_LENGTH})",
            }

        norm_applies: list[str] = []
        if applies_when is not None:
            norm_applies, applies_err = validate_conditions(applies_when)
            if applies_err is not None:
                return {"ok": False, "code": applies_err[0], "error": applies_err[1]}

        exceptions, exc_err = validate_conditions(does_not_apply_when, not_when)
        if exc_err is not None:
            return {"ok": False, "code": exc_err[0], "error": exc_err[1]}

        safe_why = _normalize(why) if isinstance(why, str) and _normalize(why) else _default_why()

        with self._lock:
            working = self._load_working()
            kept = [a for a in working if a.get("key") != key]
            axiom: dict[str, Any] = {
                "one_sentence": one,
                "full_statement": one,
                "why": safe_why,
                "key": key,
            }
            if norm_applies:
                axiom["applies_when"] = norm_applies
            if exceptions:
                axiom["does_not_apply_when"] = exceptions
            kept.append(axiom)
            self._working = kept
            self._dirty = True
            out: dict[str, Any] = {"ok": True, "key": key}
            if exceptions:
                out["does_not_apply_when"] = exceptions
            return out

    def remove_exact(self, statements: str | list[str]) -> dict[str, Any]:
        """Remove axiom(s) matching exact normalized ``one_sentence`` in the buffer."""
        targets = set(_normalize_conditions(statements))
        if not targets:
            return {"ok": False, "error": "statements is empty"}
        with self._lock:
            working = self._load_working()
            kept = [
                a for a in working if _normalize(a.get("one_sentence") or "") not in targets
            ]
            removed = len(working) - len(kept)
            if removed == 0:
                return {"ok": False, "error": "no matching axiom"}
            self._working = kept
            self._dirty = True
            return {"ok": True, "removed": removed, "remaining": len(kept)}

    def forget(self, subject: str) -> dict[str, Any]:
        """Remove the axiom(s) whose one_sentence / full_statement contains
        ``subject``. Operates on the buffer; ``commit()`` persists the removal."""
        needle = _normalize(subject)
        if not needle:
            return {"ok": False, "error": "subject is empty"}
        with self._lock:
            working = self._load_working()
            removed = 0
            kept: list[dict[str, Any]] = []
            for a in working:
                text = _normalize(
                    f"{a.get('one_sentence') or ''} {a.get('full_statement') or ''}"
                )
                if needle in text:
                    removed += 1
                else:
                    kept.append(a)
            if removed == 0:
                return {"ok": False, "error": f"no axiom matching {subject!r}"}
            self._working = kept
            self._dirty = True
            return {"ok": True, "removed": removed, "remaining": len(kept)}

    def pending(self) -> list[dict[str, Any]]:
        """The current working axioms (committed + pending session edits)."""
        with self._lock:
            return list(self._load_working())

    def discard(self) -> None:
        """Drop the session buffer without persisting (crash / abandoned session)."""
        with self._lock:
            self._working = None
            self._dirty = False

    # -- commit ----------------------------------------------------------------
    def commit(self) -> dict[str, Any]:
        """Flush the session buffer to the asset as ONE version bump.

        Returns a summary of what happened: ``{ok, created|updated|deleted|unchanged,
        version, path, axiom_count}``. Idempotent: a clean buffer is a no-op.

        Security invariants:
        - Refuses (raises ``PermissionError``) if ``self.asset_path`` or its parent
          directory is a symlink.
        - Packs and validates into a private temporary directory, then writes the
          final bytes via an unpredictable same-directory ``0o600`` temp file created
          with ``O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW``, ``fsync``, and atomic ``os.replace``.
        """
        with self._lock:
            _reject_symlink_target(self._asset_path)
            if not self._dirty:
                return {
                    "ok": True,
                    "unchanged": True,
                    "version": self.committed_version(),
                    "path": str(self._asset_path),
                }
            working = self._load_working()

            with self.transaction(create_dir=bool(working)):
                # forget-last / empty → delete (no asset ⟺ no memory).
                if not working:
                    if self.asset_exists():
                        _reject_symlink_target(self._asset_path)
                        try:
                            self._asset_path.unlink()
                        except OSError as exc:
                            return {"ok": False, "error": f"delete failed: {exc}"}
                        self._working = []
                        self._dirty = False
                        return {"ok": True, "deleted": True, "path": str(self._asset_path)}
                    # Buffer fully cancelled with no asset to delete → nothing changed.
                    self._working = []
                    self._dirty = False
                    return {
                        "ok": True,
                        "unchanged": True,
                        "version": INITIAL_VERSION,
                        "path": str(self._asset_path),
                    }

                existed = self.asset_exists()
                _reject_symlink_target(self._asset_path)
                self._root.mkdir(parents=True, exist_ok=True)
                _reject_symlink_target(self._asset_path)
                try:
                    _restrict_to_user(self._root, is_dir=True)
                except OSError:
                    pass

                try:
                    from ..tools import kdna_core as _core

                    # A brand-new asset starts at 0.1.0; an update bumps the patch.
                    new_version = (
                        INITIAL_VERSION if not existed else self._bump(self.committed_version())
                    )
                    with tempfile.TemporaryDirectory(
                        prefix=".kdna-stage-", dir=str(self._root)
                    ) as stage_dir:
                        stage_out = Path(stage_dir) / ASSET_FILE
                        result = _core.create(
                            asset_id=ASSET_ID,
                            title=TITLE,
                            version=new_version,
                            axioms=working,
                            highest_question=HIGHEST_QUESTION,
                            out=str(stage_out),
                        )
                        if not result.get("ok"):
                            return {"ok": False, "error": "create failed", "detail": result}
                        packed_bytes = stage_out.read_bytes()
                except PermissionError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": f"create failed: {exc}"}

                tmp_path = self._root / f".{ASSET_FILE}.{secrets.token_hex(8)}.tmp"
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                try:
                    fd = os.open(tmp_path, flags, 0o600)
                    try:
                        handle = os.fdopen(fd, "wb")
                    except Exception:
                        os.close(fd)
                        raise
                    with handle:
                        handle.write(packed_bytes)
                        handle.flush()
                        os.fsync(handle.fileno())
                    _restrict_to_user(tmp_path, is_dir=False)
                    _reject_symlink_target(self._asset_path)
                    os.replace(tmp_path, self._asset_path)
                except PermissionError:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
                except OSError as exc:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    if exc.errno == errno.ELOOP:
                        raise PermissionError(
                            f"Refusing to write through symlink: {self._asset_path.name}"
                        ) from exc
                    return {"ok": False, "error": f"commit write failed: {exc}"}
                except Exception as exc:  # noqa: BLE001
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    return {"ok": False, "error": f"commit write failed: {exc}"}

                self._working = None
                self._dirty = False
                return {
                    "ok": True,
                    "created": not existed,
                    "updated": existed,
                    "version": new_version,
                    "path": str(self._asset_path),
                    "axiom_count": len(working),
                }

    @staticmethod
    def _bump(version: str) -> str:
        """Bump the patch component of a semver string (0.1.0 -> 0.1.1)."""
        parts = (version or INITIAL_VERSION).split(".")
        while len(parts) < 3:
            parts.append("0")
        try:
            parts[-1] = str(int(parts[-1]) + 1)
        except ValueError:
            parts[-1] = "1"
        return ".".join(parts[:3])


_DIVISION_OF_LABOR = (
    "\nThese are the user's interaction preferences. A judgment asset may also "
    "be active in this workspace: memory governs HOW you interact (preferences); "
    "the active asset governs WHAT is correct (domain judgment). On a conflict, "
    "defer to the active asset on domain questions and to memory on interaction style."
)

_INDEX_NOTE = (
    "(Some memories above show only a one-line summary. To retrieve a memory's full "
    f'content, call kdna_catalog then kdna_exact_selection with the asset path "{ASSET_FILE}".)'
)


def _header_lines() -> list[str]:
    return [
        "## Personal memory",
        f"A personal memory asset is resident: **{ASSET_ID}** — durable facts and "
        "preferences about this user (how they want you to interact).",
    ]


def _axiom_full(i: int, a: dict[str, Any]) -> list[str]:
    """Full rendering of one axiom (one_sentence + full_statement + applies_when + does_not_apply_when)."""
    one = _normalize(str(a.get("one_sentence") or ""))
    full = _normalize(str(a.get("full_statement") or ""))
    text = one or full
    lines = [f"{i}. {text}"]
    if full and one and full != one:
        lines.append(f"   {full}")
    applies = a.get("applies_when")
    if isinstance(applies, list) and applies:
        cleaned_applies = [_normalize(x) for x in applies if isinstance(x, str) and _normalize(x)]
        if cleaned_applies:
            lines.append(f"   Applies when: {'; '.join(cleaned_applies)}")
    does_not_apply = a.get("does_not_apply_when")
    if isinstance(does_not_apply, list) and does_not_apply:
        cleaned = [_normalize(x) for x in does_not_apply if isinstance(x, str) and _normalize(x)]
        if cleaned:
            lines.append(f"   Does not apply when: {'; '.join(cleaned)}")
    return lines


def _axiom_summary(i: int, a: dict[str, Any]) -> list[str]:
    """One-line rendering of one axiom (index-mode fallback for older entries)."""
    one = _normalize(str(a.get("one_sentence") or a.get("full_statement") or ""))
    return [f"{i}. {one}"]


def _render_full(axioms: list[dict[str, Any]]) -> str:
    lines = _header_lines()
    lines.append("Axioms:")
    for i, a in enumerate(axioms, 1):
        lines.extend(_axiom_full(i, a))
    lines.append(_DIVISION_OF_LABOR)
    return "\n".join(lines)


def _render_index(axioms: list[dict[str, Any]]) -> str:
    newest_count = min(INDEX_FULL_NEWEST, len(axioms))
    # Axioms are in insertion order (oldest first), so the newest are the tail.
    split = len(axioms) - newest_count
    lines = _header_lines()
    lines.append(
        f"Axioms (newest {newest_count} in full; the rest are one-line summaries):"
    )
    for i, a in enumerate(axioms, 1):
        if i > split:
            lines.extend(_axiom_full(i, a))
        else:
            lines.extend(_axiom_summary(i, a))
    lines.append(_INDEX_NOTE)
    lines.append(_DIVISION_OF_LABOR)
    return "\n".join(lines)


def format_memory_asset(axioms: list[dict[str, Any]]) -> str:
    """Render the committed personal-memory axioms into a resident prompt block.

    Mirrors the active-capsule block (kdna_injection): a header telling the model
    where the memory came from, the axioms, and the §10.5 division-of-labor note
    so memory (how to interact) never fights the active asset (what is correct).

    Full mode while the block fits under ``INDEX_THRESHOLD_CHARS``; over it the
    block flips to index mode (newest ``INDEX_FULL_NEWEST`` in full, the rest as
    one-line summaries plus a kdna_load fetch note) instead of silently truncating.
    """
    if not axioms:
        return ""
    full = _render_full(axioms)
    if len(full) <= INDEX_THRESHOLD_CHARS:
        return full
    return _render_index(axioms)


def memory_over_tripwire(axioms: list[dict[str, Any]]) -> bool:
    """True when the committed memory's resident projection exceeds the bloat
    tripwire (Phase 2 §9). The projection is the SAME string injected, so the
    tripwire measures exactly what the model will carry."""
    return len(format_memory_asset(axioms)) > TRIPWIRE_CHARS
