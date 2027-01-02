"""F6 — 1-Click feedback-to-judgment loop (K14-compliant) and asset-task attribution.

Core invariants:
1. K14 hard red line: ``propose_judgment_from_feedback`` ONLY generates and stores
   a structured ``draft_proposal`` in the user's state directory. It NEVER writes a
   ``.kdna`` file or mutates the judgment library.
2. Explicit user confirmation: ``confirm_judgment_proposal`` refuses unless
   ``confirmed_by_user is True`` (strict boolean), then routes exclusively through
   the existing ``kdna_authoring.create_from_draft`` or ``kdna_revision.revise_from_draft``
   channels so new versions (e.g. ``1.0.0 -> 1.0.1``) are created cleanly while
   older versions stay untouched.
3. Bidirectional attribution: ``list_tasks_using_asset`` scans persisted task
   bindings and accurately distinguishes ``exact_read_effective`` (verified exact
   read delivered to execution) from ``authorized_only`` (selected/authorized
   without an effective exact-read execution attempt), returning timestamps and
   one-click rerun comparison metadata.
"""

from __future__ import annotations

import copy
import errno
import hashlib
import json
import math
import os
import re
import stat
import sys
import threading
import uuid
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .kdna_creation_studio import (
    DRAFT_ANSWER_KINDS,
    CreationStudioStore,
    _extract_json_object,
    _normalize_exceptions_arg,
    _normalize_string_list,
    create_studio_session,
    ingest_material,
)
from .secrets import state_dir as default_state_dir
from .tools import kdna_native as _native
from .tools.kdna_authoring import ANSWER_KINDS, FORM_CAPABILITY, create_from_draft, normalize_version
from .tools.kdna_library import KdnaLibrary
from .tools.kdna_revision import revise_from_draft

CompleteFn = Callable[..., Any]

TRIAGE_FIX_ONCE = "fix_once"
TRIAGE_ONE_TIME_EXCEPTION = "one_time_exception"
TRIAGE_PERSIST_KDNA = "persist_kdna"
TRIAGE_OPTIONS = (TRIAGE_FIX_ONCE, TRIAGE_ONE_TIME_EXCEPTION, TRIAGE_PERSIST_KDNA)

_FEEDBACK_DISTILL_SYSTEM = """You are a KDNA judgment distillation compiler.
The user just gave corrective feedback on a task output. Distill the feedback into
one crisp, reusable candidate judgment (preserving the user's exact stance — never
inventing opinions they did not express).

Return ONLY a JSON object (no prose, no markdown fences) with keys:
  title                 string   short work/standard title
  focus                 string   the specific question this judgment answers
  statement             string   clear, crisp judgment conclusion or rule
  applies_when          string   conditions where this judgment applies
  boundaries            string   explicit limits / when NOT to apply ("" if none)
  exceptions            array    optional [{when, statement, then: "waive"|"replace_boundary", replace_boundary?}]
  reasons               array    1-3 concise rationales grounded in the feedback
  form                  string   "conclusion" or "rule"
  answer_kind           string   Core AnswerKind (guidance, preference, determination, evaluation, diagnosis, stance, applicability, etc.)
  triage_recommendation string   one of "fix_once", "one_time_exception", "persist_kdna"
  triage_reason         string   brief human explanation of the triage recommendation

Write in the same language as the user's feedback."""

PROPOSALS_FILENAME = "kdna_feedback_proposals.json"
PROPOSALS_SCHEMA_VERSION = 1

STATUS_DRAFT_PROPOSAL = "draft_proposal"
STATUS_CONFIRMING = "confirming"
STATUS_CONFIRMED = "confirmed"
STATUS_DISCARDED = "discarded"

MODE_REVISE_EXISTING = "revise_existing"
MODE_CREATE_NEW = "create_new"

ATTRIBUTION_EFFECTIVE = "exact_read_effective"
ATTRIBUTION_AUTHORIZED_ONLY = "authorized_only"

KDNA_PROPOSAL_SCHEMA = "kdna.proposal/1.0.0"
KDNA_PROPOSAL_SOURCE_LABEL = "agent_suggested"
KDNA_PROPOSAL_GENERATOR = "kdna-work/0.3.2"

MAX_PROPOSAL_DEPTH = 20
_MAX_PROPOSAL_NODES = 4096
_MAX_PROPOSAL_OPERATIONS = 32
_MAX_PROPOSAL_ID_LENGTH = 256
_MAX_PROPOSAL_VERSION_LENGTH = 128
_MAX_PROPOSAL_TEXT_LENGTH = 4000
# Official Container 0.6.0 assets (e.g. bundled AIKDNA Whitepaper 2.2.2) carry
# ~665 KiB outer kdna.json manifests due to representation_metadata; 2 MiB
# matches @aikdna/kdna-cli's bounded JSON read ceiling while capping zip bombs.
_MAX_OUTER_MANIFEST_BYTES = 2 * 1024 * 1024
_MAX_ZIP_ENTRIES = 2048

_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z$")
# Strip Unicode Bidi control chars (ALM, LRM, RLM, LRE..RLO, LRI..PDI),
# zero-width/BOM invisibles (ZWSP U+200B, ZWNJ U+200C, ZWJ U+200D, BOM U+FEFF),
# Unicode Tag block (U+E0000..U+E007F), and ASCII control chars
# (NUL..BS, VT, FF, CR, SO..US, DEL — preserving LF \n and TAB \t).
_UNSAFE_UNICODE_RE = re.compile(
    r"[\x00-\x08\x0B\x0C\x0D\x0E-\x1F\x7F"
    r"\u061C\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF"
    r"\U000E0000-\U000E007F]"
)
_FORBIDDEN_PROPOSAL_KEYS_LOWER = frozenset({
    "confirmation_record",
    "__proto__",
    "constructor",
    "prototype",
})
_IMMUTABLE_CONFIRM_TARGET_KEYS_LOWER = frozenset({
    "asset_id",
    "base_version",
    "mutation_boundary",
    "protected",
    "read_only",
    "readonly",
    "asset_path",
    "artifact_digest",
    "asset_uid",
})
_DARWIN_SYSTEM_SYMLINKS = {
    "/tmp": "private/tmp",
    "/var": "private/var",
    "/etc": "private/etc",
}
_READ_ONLY_ASSET_SOURCES = frozenset({
    "external",
    "mounted",
    "read_only",
    "read_only_mount",
    "sync_folder",
    "personal_export",
    "work-protected-import",
})

_ALLOWED_PROPOSAL_TOP_KEYS = frozenset({
    "schema",
    "proposal_id",
    "created_at",
    "base_asset",
    "provenance",
    "auto_apply_allowed",
    "target_version",
    "summary",
    "rationale",
    "operations",
})
_ALLOWED_BASE_ASSET_KEYS = frozenset({
    "asset_id",
    "asset_uid",
    "asset_version",
    "artifact_digest",
})
_ALLOWED_PROVENANCE_KEYS = frozenset({
    "source_label",
    "trace_id",
    "event_ids",
    "generator",
})
_ALLOWED_OPERATION_KEYS = frozenset({
    "op",
    "id",
    "section",
    "judgment",
    "changes",
    "append_boundaries",
    "append_reasons",
    "statement",
    "reason",
    "superseded_by",
    "edge_disposition",
    "section_disposition",
    "value_order_disposition",
    "live_fact",
    "counterexample",
})
_ALLOWED_PROPOSAL_OPS = frozenset({"add", "update", "withdraw", "remove"})

_STORE_LOCK = threading.RLock()

_RULE_CUES = re.compile(
    r"(?:必须|应当|应该|不要|不得|禁止|优先|先写|先给|一律|务必|总是|永远|"
    r"\bmust\b|\bshould\b|\bnever\b|\balways\b|\bdo not\b|\bdon't\b|\bavoid\b)",
    re.IGNORECASE,
)
_CONFLICT_CUES = re.compile(
    r"(?:不要再|不再|改为|改成|推翻|纠正|别再|取消|替换成|相反|不能再|"
    r"\binstead of\b|\bstop\b|\bno longer\b|\boverride\b|\breplace\b|\bdon't\b)",
    re.IGNORECASE,
)
_EXCEPTION_CUES = re.compile(
    r"(?:除非|除了|例外|仅在|只有在|但当|特殊情况|"
    r"\bunless\b|\bexcept\b|\bonly when\b|\bedge case\b|\bexception\b)",
    re.IGNORECASE,
)
_WHY_SPLIT = re.compile(r"(?:因为|由于|理由是|原因是|\bbecause\b|\bsince\b)", re.IGNORECASE)
_CONDITION_SPLIT = re.compile(
    r"(?:当|如果|在.+?时|适用于|针对|\bwhen\b|\bif\b|\bfor\b)",
    re.IGNORECASE,
)
_POSITIVE_POLARITY = re.compile(r"(?:必须|总是|优先|保留|先写|先给|始终|\balways\b|\bmust\b|\bkeep\b)", re.IGNORECASE)
_NEGATIVE_POLARITY = re.compile(r"(?:不要|不得|禁止|删除|省去|跳过|别|\bnever\b|\bdo not\b|\bdon't\b|\bavoid\b|\bskip\b)", re.IGNORECASE)


def _is_verified_darwin_system_symlink(path: Path) -> bool:
    if sys.platform != "darwin":
        return False
    expected = _DARWIN_SYSTEM_SYMLINKS.get(str(path))
    if not expected:
        return False
    try:
        return os.readlink(path) == expected
    except OSError:
        return False


class _ProposalExportError(Exception):
    def __init__(self, code: str, message: str, *, detail: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "code": self.code, "error": self.message}
        if self.detail:
            out["detail"] = self.detail
        return out


def _strip_unsafe_unicode(text: str) -> str:
    return _UNSAFE_UNICODE_RE.sub("", text)


def _sanitize_proposal_value(
    value: Any,
    *,
    _path: str = "",
    _seen: Optional[set[int]] = None,
    _depth: int = 0,
    _nodes: Optional[list[int]] = None,
) -> Any:
    """Recursively strip unsafe Unicode/control chars from proposal keys and strings.

    Fails closed on:
    - Nesting depth exceeding ``MAX_PROPOSAL_DEPTH`` (20) or node count exceeding 4096.
    - Case-insensitive ``confirmation_record``, ``__proto__``, ``constructor``, or
      ``prototype`` keys at any nesting depth (checked before and after stripping).
    - Normalized dictionary key collisions after stripping unsafe Unicode/control chars.
    - Empty/whitespace normalized dictionary keys or non-finite numbers.
    """
    if _depth > MAX_PROPOSAL_DEPTH:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_DEPTH_EXCEEDED",
            f"Proposal JSON nesting depth exceeds maximum of {MAX_PROPOSAL_DEPTH} at {_path or 'proposal'}.",
            detail={"field": _path or "proposal", "max_depth": MAX_PROPOSAL_DEPTH},
        )
    if _nodes is None:
        _nodes = [0]
    _nodes[0] += 1
    if _nodes[0] > _MAX_PROPOSAL_NODES:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_NODE_LIMIT_EXCEEDED",
            f"Proposal JSON exceeds maximum of {_MAX_PROPOSAL_NODES} value nodes.",
            detail={"max_nodes": _MAX_PROPOSAL_NODES},
        )
    if _seen is None:
        _seen = set()
    if isinstance(value, str):
        return _strip_unsafe_unicode(value)
    if value is None or isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_INVALID",
                f"{_path or 'proposal'} contains a non-finite floating-point value",
            )
        return value
    if isinstance(value, list):
        if _depth + 1 > MAX_PROPOSAL_DEPTH:
            raise _ProposalExportError(
                "KDNA_PROPOSAL_DEPTH_EXCEEDED",
                f"Proposal JSON nesting depth exceeds maximum of {MAX_PROPOSAL_DEPTH} at {_path or 'proposal'}.",
                detail={"field": _path or "proposal", "max_depth": MAX_PROPOSAL_DEPTH},
            )
        obj_id = id(value)
        if obj_id in _seen:
            raise _ProposalExportError("KDNA_PROPOSAL_INVALID", f"cyclic list at {_path or 'proposal'}")
        _seen.add(obj_id)
        try:
            return [
                _sanitize_proposal_value(
                    item,
                    _path=f"{_path}[{idx}]",
                    _seen=_seen,
                    _depth=_depth + 1,
                    _nodes=_nodes,
                )
                for idx, item in enumerate(value)
            ]
        finally:
            _seen.discard(obj_id)
    if isinstance(value, dict):
        if _depth + 1 > MAX_PROPOSAL_DEPTH:
            raise _ProposalExportError(
                "KDNA_PROPOSAL_DEPTH_EXCEEDED",
                f"Proposal JSON nesting depth exceeds maximum of {MAX_PROPOSAL_DEPTH} at {_path or 'proposal'}.",
                detail={"field": _path or "proposal", "max_depth": MAX_PROPOSAL_DEPTH},
            )
        obj_id = id(value)
        if obj_id in _seen:
            raise _ProposalExportError("KDNA_PROPOSAL_INVALID", f"cyclic object at {_path or 'proposal'}")
        _seen.add(obj_id)
        try:
            cleaned: dict[str, Any] = {}
            seen_lower: set[str] = set()
            for raw_key, raw_val in value.items():
                if not isinstance(raw_key, str):
                    raise _ProposalExportError(
                        "KDNA_PROPOSAL_INVALID",
                        f"object key at {_path or 'proposal'} must be a string",
                    )
                clean_key = _strip_unsafe_unicode(raw_key)
                raw_lower = raw_key.lower()
                clean_lower = clean_key.lower()
                field_path = f"{_path}.{clean_key}" if _path else clean_key
                if raw_lower == "confirmation_record" or clean_lower == "confirmation_record":
                    raise _ProposalExportError(
                        "KDNA_PROPOSAL_CONFIRMATION_RECORD_FORBIDDEN",
                        "External kdna.proposal/1.0.0 envelopes must never carry confirmation_record.",
                        detail={"field": field_path},
                    )
                if raw_lower in _FORBIDDEN_PROPOSAL_KEYS_LOWER or clean_lower in _FORBIDDEN_PROPOSAL_KEYS_LOWER:
                    raise _ProposalExportError(
                        "KDNA_PROPOSAL_FORBIDDEN_KEY",
                        f"Forbidden prototype-pollution key {clean_key!r} is not allowed at any nesting depth.",
                        detail={"field": field_path, "key": clean_key},
                    )
                if not clean_key.strip():
                    raise _ProposalExportError(
                        "KDNA_PROPOSAL_INVALID_KEY",
                        f"object key at {_path or 'proposal'} becomes empty after Unicode sanitization",
                    )
                if clean_key in cleaned or clean_lower in seen_lower:
                    raise _ProposalExportError(
                        "KDNA_PROPOSAL_KEY_COLLISION",
                        f"Normalized key collision on {field_path!r} after stripping unsafe Unicode/control characters.",
                        detail={"field": field_path, "normalized_key": clean_key},
                    )
                seen_lower.add(clean_lower)
                cleaned[clean_key] = _sanitize_proposal_value(
                    raw_val,
                    _path=field_path,
                    _seen=_seen,
                    _depth=_depth + 1,
                    _nodes=_nodes,
                )
            return cleaned
        finally:
            _seen.discard(obj_id)
    raise _ProposalExportError(
        "KDNA_PROPOSAL_INVALID",
        f"unsupported value type {type(value).__name__} at {_path or 'proposal'}",
    )


def _assert_no_confirmation_record(
    value: Any,
    *,
    _path: str = "",
    _seen: Optional[set[int]] = None,
    _depth: int = 0,
) -> None:
    """Recursive check guaranteeing zero forbidden keys and depth <= ``MAX_PROPOSAL_DEPTH``."""
    if _depth > MAX_PROPOSAL_DEPTH:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_DEPTH_EXCEEDED",
            f"Proposal JSON nesting depth exceeds maximum of {MAX_PROPOSAL_DEPTH} at {_path or 'proposal'}.",
            detail={"field": _path or "proposal", "max_depth": MAX_PROPOSAL_DEPTH},
        )
    if _seen is None:
        _seen = set()
    if isinstance(value, dict):
        obj_id = id(value)
        if obj_id in _seen:
            return
        _seen.add(obj_id)
        try:
            for k, v in value.items():
                field_path = f"{_path}.{k}" if _path else str(k)
                if isinstance(k, str):
                    raw_lower = k.lower()
                    clean_lower = _strip_unsafe_unicode(k).lower()
                    if raw_lower == "confirmation_record" or clean_lower == "confirmation_record":
                        raise _ProposalExportError(
                            "KDNA_PROPOSAL_CONFIRMATION_RECORD_FORBIDDEN",
                            "External kdna.proposal/1.0.0 envelopes must never carry confirmation_record.",
                            detail={"field": field_path},
                        )
                    if raw_lower in _FORBIDDEN_PROPOSAL_KEYS_LOWER or clean_lower in _FORBIDDEN_PROPOSAL_KEYS_LOWER:
                        raise _ProposalExportError(
                            "KDNA_PROPOSAL_FORBIDDEN_KEY",
                            f"Forbidden prototype-pollution key {k!r} is not allowed at any nesting depth.",
                            detail={"field": field_path, "key": k},
                        )
                _assert_no_confirmation_record(v, _path=field_path, _seen=_seen, _depth=_depth + 1)
        finally:
            _seen.discard(obj_id)
    elif isinstance(value, list):
        obj_id = id(value)
        if obj_id in _seen:
            return
        _seen.add(obj_id)
        try:
            for idx, item in enumerate(value):
                _assert_no_confirmation_record(item, _path=f"{_path}[{idx}]", _seen=_seen, _depth=_depth + 1)
        finally:
            _seen.discard(obj_id)


def _prepare_clean_path(raw_path: str | Path, *, field: str, require_absolute: bool = False) -> Path:
    if not isinstance(raw_path, (str, Path)):
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            f"{field} must be a valid filesystem path string",
            detail={"field": field},
        )
    text = str(raw_path).strip()
    if not text or "\x00" in text:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            f"{field} must be a non-empty valid filesystem path",
            detail={"field": field},
        )
    expanded = os.path.expanduser(text)
    raw_obj = Path(expanded)
    if ".." in raw_obj.parts:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            f"{field} must not contain parent-directory traversal ('..') segments",
            detail={"field": field},
        )
    if raw_obj.is_absolute():
        return raw_obj
    if require_absolute:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            f"{field} must be an explicit absolute directory path",
            detail={"field": field},
        )
    return Path.cwd() / raw_obj


def _walk_no_symlink_ancestors(target: Path, *, allow_missing_tail: bool) -> list[Path]:
    """Verify no existing component along ``target`` is a symlink.

    Returns the list of non-existent trailing path prefixes when ``allow_missing_tail`` is True.
    """
    parts = target.parts
    if not parts:
        raise _ProposalExportError("KDNA_PROPOSAL_PATH_INVALID", "path is empty")
    current = Path(parts[0])
    missing: list[Path] = []
    for idx, part in enumerate(parts[1:], start=1):
        current = current / part
        is_leaf = idx == len(parts) - 1
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            if not allow_missing_tail:
                raise _ProposalExportError(
                    "KDNA_PROPOSAL_PATH_NOT_FOUND",
                    f"path does not exist: {current}",
                    detail={"path": str(current)},
                )
            missing.append(current)
            for tail_part in parts[idx + 1 :]:
                current = current / tail_part
                missing.append(current)
            break
        except OSError as exc:
            raise _ProposalExportError(
                "KDNA_PROPOSAL_PATH_INVALID",
                f"cannot inspect path {current}: {exc}",
                detail={"path": str(current)},
            ) from exc
        if stat.S_ISLNK(st.st_mode):
            if not _is_verified_darwin_system_symlink(current):
                raise _ProposalExportError(
                    "KDNA_PROPOSAL_SYMLINK_REFUSED",
                    f"symlinks are refused along proposal paths: {current}",
                    detail={"path": str(current)},
                )
        elif not is_leaf and not stat.S_ISDIR(st.st_mode):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_PATH_INVALID",
                f"path ancestor is not a directory: {current}",
                detail={"path": str(current)},
            )
    return missing


def _read_outer_kdna_manifest_readonly(
    asset_path: Path,
    *,
    allow_non_zip_stub: bool = False,
) -> Optional[dict[str, Any]]:
    """Read plaintext outer ``kdna.json`` from a Container 0.6.0 ``.kdna`` file read-only.

    Uses ``O_NOFOLLOW`` when supported, enforces ``<= 2048`` ZIP entries, rejects
    duplicate ZIP entry names, caps manifest extraction at ``_MAX_OUTER_MANIFEST_BYTES``
    (2 MiB), and fails closed on encrypted ZIP entries (``RuntimeError``), corrupted
    deflate streams (``zlib.error``), or malformed archives (``BadZipFile``).
    """
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(asset_path), open_flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise _ProposalExportError(
                "KDNA_PROPOSAL_SYMLINK_REFUSED",
                f"symlinks are refused for asset path: {asset_path}",
                detail={"path": str(asset_path)},
            ) from exc
        raise _ProposalExportError(
            "KDNA_PROPOSAL_ASSET_UNREADABLE",
            f"cannot open asset file {asset_path}: {exc}",
            detail={"path": str(asset_path)},
        ) from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_PATH_INVALID",
                f"asset path must be a regular file: {asset_path}",
                detail={"path": str(asset_path)},
            )
        if st.st_size > _native.MAX_ASSET_FILE_BYTES:
            raise _ProposalExportError(
                "KDNA_ASSET_TOO_LARGE",
                f"asset file exceeds {_native.MAX_ASSET_FILE_BYTES} byte limit ({st.st_size} bytes)",
                detail={"path": str(asset_path), "size_bytes": st.st_size, "limit_bytes": _native.MAX_ASSET_FILE_BYTES},
            )
    except BaseException:
        os.close(fd)
        raise

    with os.fdopen(fd, "rb") as handle:
        if allow_non_zip_stub:
            magic = handle.read(2)
            handle.seek(0)
            if magic != b"PK":
                return None
        try:
            with zipfile.ZipFile(handle, "r") as zf:
                names = zf.namelist()
                if len(names) > _MAX_ZIP_ENTRIES:
                    raise _ProposalExportError(
                        "KDNA_ASSET_MANIFEST_INVALID",
                        f"Container 0.6.0 archive exceeds maximum of {_MAX_ZIP_ENTRIES} ZIP entries ({len(names)})",
                        detail={"path": str(asset_path), "entry_count": len(names), "limit": _MAX_ZIP_ENTRIES},
                    )
                if len(names) != len(set(names)):
                    raise _ProposalExportError(
                        "KDNA_ASSET_MANIFEST_INVALID",
                        "Container 0.6.0 archive contains duplicate ZIP entry names",
                        detail={"path": str(asset_path)},
                    )
                if "kdna.json" not in names:
                    raise _ProposalExportError(
                        "KDNA_ASSET_MANIFEST_INVALID",
                        "Container 0.6.0 archive is missing outer kdna.json manifest",
                        detail={"path": str(asset_path)},
                    )
                info = zf.getinfo("kdna.json")
                if info.flag_bits & 0x1:
                    raise _ProposalExportError(
                        "KDNA_ASSET_MANIFEST_INVALID",
                        "outer kdna.json manifest must not be ZIP-encrypted",
                        detail={"path": str(asset_path)},
                    )
                if info.file_size > _MAX_OUTER_MANIFEST_BYTES:
                    raise _ProposalExportError(
                        "KDNA_ASSET_MANIFEST_INVALID",
                        f"outer kdna.json manifest exceeds {_MAX_OUTER_MANIFEST_BYTES} byte safety ceiling",
                        detail={"path": str(asset_path), "limit_bytes": _MAX_OUTER_MANIFEST_BYTES},
                    )
                with zf.open(info, "r") as member:
                    raw = member.read(_MAX_OUTER_MANIFEST_BYTES + 1)
                if len(raw) > _MAX_OUTER_MANIFEST_BYTES:
                    raise _ProposalExportError(
                        "KDNA_ASSET_MANIFEST_INVALID",
                        f"outer kdna.json manifest exceeds {_MAX_OUTER_MANIFEST_BYTES} byte safety ceiling",
                        detail={"path": str(asset_path), "limit_bytes": _MAX_OUTER_MANIFEST_BYTES},
                    )
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise _ProposalExportError(
                        "KDNA_ASSET_MANIFEST_INVALID",
                        "outer kdna.json manifest must be a JSON object",
                        detail={"path": str(asset_path)},
                    )
                return parsed
        except _ProposalExportError:
            raise
        except (
            zipfile.BadZipFile,
            zipfile.LargeZipFile,
            NotImplementedError,
            RuntimeError,
            zlib.error,
            EOFError,
            OSError,
            ValueError,
            UnicodeDecodeError,
        ) as exc:
            raise _ProposalExportError(
                "KDNA_ASSET_MANIFEST_INVALID",
                f"outer kdna.json manifest could not be read from Container 0.6.0 archive: {exc}",
                detail={"path": str(asset_path)},
            ) from exc


def _resolve_library_entry_path_safe(lib: KdnaLibrary, entry: dict[str, Any]) -> Optional[Path]:
    """Validate and resolve a library entry's relative ``file`` path fail-closed.

    Rejects absolute paths, ``..`` traversal segments, NUL bytes, symlinks along the
    path or target, and any path escaping ``lib.root``.
    """
    rel_file = _text(entry.get("file"))
    if not rel_file:
        return None
    if "\x00" in rel_file:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            "library entry file path must not contain NUL bytes",
        )
    rel_obj = Path(rel_file)
    if rel_obj.is_absolute() or ".." in rel_obj.parts:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            "library entry file path must be relative inside the library root",
            detail={"file": rel_file},
        )
    root_clean = _prepare_clean_path(lib.root, field="library.root")
    candidate = root_clean / rel_obj
    _walk_no_symlink_ancestors(candidate, allow_missing_tail=True)
    try:
        resolved_root = lib.root.resolve()
        resolved_candidate = candidate.resolve()
    except OSError as exc:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            f"cannot resolve library entry path: {exc}",
        ) from exc
    if not resolved_candidate.is_relative_to(resolved_root):
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            "library entry file path resolves outside the library root",
            detail={"file": rel_file},
        )
    return candidate


def _inspect_library_entry_protection(
    lib: KdnaLibrary,
    entry: dict[str, Any],
) -> tuple[bool, bool, Optional[Path]]:
    """Inspect a library entry AND its on-disk outer manifest for protection/read-only state."""
    entry_path = _resolve_library_entry_path_safe(lib, entry)
    outer_manifest: Optional[dict[str, Any]] = None
    if entry_path is not None:
        try:
            st = os.lstat(entry_path)
        except FileNotFoundError:
            st = None
        except OSError as exc:
            raise _ProposalExportError(
                "KDNA_PROPOSAL_ASSET_UNREADABLE",
                f"cannot inspect library asset {entry_path}: {exc}",
            ) from exc
        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                raise _ProposalExportError(
                    "KDNA_PROPOSAL_SYMLINK_REFUSED",
                    f"symlinks are refused for library asset path: {entry_path}",
                    detail={"path": str(entry_path)},
                )
            if stat.S_ISREG(st.st_mode):
                outer_manifest = _read_outer_kdna_manifest_readonly(entry_path, allow_non_zip_stub=True)
    is_protected, is_read_only = _is_entry_protected_or_readonly(
        entry, asset_path=entry_path, outer_manifest=outer_manifest
    )
    return is_protected, is_read_only, entry_path


def _is_entry_protected_or_readonly(
    entry: Optional[dict[str, Any]],
    *,
    asset_path: Optional[Path] = None,
    outer_manifest: Optional[dict[str, Any]] = None,
) -> tuple[bool, bool]:
    """Return ``(is_protected, is_read_only)`` for an asset entry / file."""
    is_protected = bool(
        (isinstance(entry, dict) and (entry.get("protected") or entry.get("requires_decryption")))
        or (
            isinstance(outer_manifest, dict)
            and (
                outer_manifest.get("protection")
                or outer_manifest.get("encryption")
                or (isinstance(outer_manifest.get("payload"), dict) and outer_manifest["payload"].get("encrypted") is True)
            )
        )
    )
    is_read_only = is_protected
    if isinstance(entry, dict):
        if (
            entry.get("read_only") is True
            or entry.get("readonly") is True
            or entry.get("mutable") is False
            or _text(entry.get("source")) in _READ_ONLY_ASSET_SOURCES
        ):
            is_read_only = True
    if asset_path is not None:
        try:
            st = os.lstat(asset_path)
            if stat.S_ISREG(st.st_mode) and (st.st_mode & 0o222) == 0:
                is_read_only = True
        except OSError:
            pass
    return is_protected, is_read_only


def extract_base_asset_readonly(
    asset_path: str | Path,
    *,
    fallback_entry: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Extract ``base_asset`` metadata and SHA-256 digest from a ``.kdna`` file read-only.

    Never writes or mutates the ``.kdna`` file, refuses symlinks and files over 16 MiB,
    and uses streaming SHA-256 hashing. Works on both plain and encrypted Container 0.6.0
    assets without requiring unlocking credentials.
    """
    clean_path = _prepare_clean_path(asset_path, field="asset_path")
    _walk_no_symlink_ancestors(clean_path, allow_missing_tail=False)
    try:
        st = os.lstat(clean_path)
    except OSError as exc:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_ASSET_UNREADABLE",
            f"cannot stat asset file {clean_path}: {exc}",
            detail={"path": str(clean_path)},
        ) from exc
    if stat.S_ISLNK(st.st_mode):
        raise _ProposalExportError(
            "KDNA_PROPOSAL_SYMLINK_REFUSED",
            f"symlinks are refused for asset path: {clean_path}",
            detail={"path": str(clean_path)},
        )
    if not stat.S_ISREG(st.st_mode):
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            f"asset path must be a regular file: {clean_path}",
            detail={"path": str(clean_path)},
        )
    if clean_path.suffix.lower() != ".kdna":
        raise _ProposalExportError(
            "KDNA_PROPOSAL_PATH_INVALID",
            f"asset path must end with .kdna: {clean_path}",
            detail={"path": str(clean_path)},
        )
    if st.st_size > _native.MAX_ASSET_FILE_BYTES:
        raise _ProposalExportError(
            "KDNA_ASSET_TOO_LARGE",
            f"asset file exceeds {_native.MAX_ASSET_FILE_BYTES} byte limit ({st.st_size} bytes)",
            detail={"path": str(clean_path), "size_bytes": st.st_size, "limit_bytes": _native.MAX_ASSET_FILE_BYTES},
        )

    try:
        artifact_digest = _native._file_sha256(
            clean_path, max_bytes=_native.MAX_ASSET_FILE_BYTES, nofollow=True
        )
    except _native.KdnaNativeError as exc:
        code = "KDNA_PROPOSAL_SYMLINK_REFUSED" if exc.code == "KDNA_PATH_SYMLINK_REFUSED" else exc.code
        raise _ProposalExportError(code, exc.message, detail=exc.detail) from exc
    except OSError as exc:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_ASSET_UNREADABLE",
            f"failed to hash asset file {clean_path}: {exc}",
            detail={"path": str(clean_path)},
        ) from exc

    # Fail closed on corrupt/unreadable ZIP archives — never fall back to fallback_entry.
    outer_manifest = _read_outer_kdna_manifest_readonly(clean_path, allow_non_zip_stub=False)
    assert outer_manifest is not None
    asset_id = _text(outer_manifest.get("asset_id"))
    asset_version = _text(outer_manifest.get("version")) or _text(outer_manifest.get("asset_version"))
    asset_uid = _text(outer_manifest.get("asset_uid")) or _text((fallback_entry or {}).get("asset_uid"))
    if not asset_id or not asset_version:
        raise _ProposalExportError(
            "KDNA_ASSET_MANIFEST_INVALID",
            "Could not extract asset_id and asset_version from outer kdna.json manifest.",
            detail={"path": str(clean_path)},
        )
    is_protected, is_read_only = _is_entry_protected_or_readonly(
        fallback_entry, asset_path=clean_path, outer_manifest=outer_manifest
    )
    base_asset: dict[str, Any] = {
        "asset_id": asset_id,
        "asset_version": asset_version,
        "artifact_digest": artifact_digest,
    }
    if asset_uid:
        base_asset["asset_uid"] = asset_uid
    return {
        "base_asset": base_asset,
        "protected": is_protected,
        "read_only": is_read_only,
        "title": _text((outer_manifest or {}).get("title")) or _text((fallback_entry or {}).get("title")) or asset_id,
        "summary": _text((outer_manifest or {}).get("summary")) or _text((fallback_entry or {}).get("summary")),
    }


def _truncate_proposal_text(text: str, max_len: int = _MAX_PROPOSAL_TEXT_LENGTH) -> str:
    cleaned = text.strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(0, max_len - 3)] + "..."


def _validate_operation_string_lengths(diags: list[dict[str, str]], base_path: str, value: Any, depth: int = 0) -> None:
    if depth > MAX_PROPOSAL_DEPTH:
        diags.append({
            "field": base_path,
            "code": "depth_exceeded",
            "message": f"{base_path} exceeds maximum nesting depth of {MAX_PROPOSAL_DEPTH}",
        })
        return
    if value is None:
        return
    if isinstance(value, str):
        if len(value) > _MAX_PROPOSAL_TEXT_LENGTH:
            diags.append({
                "field": base_path,
                "code": "field_too_long",
                "message": f"{base_path} exceeds {_MAX_PROPOSAL_TEXT_LENGTH} characters ({len(value)})",
            })
        return
    if isinstance(value, list):
        for idx, item in enumerate(value):
            _validate_operation_string_lengths(diags, f"{base_path}[{idx}]", item, depth + 1)
    elif isinstance(value, dict):
        for k, v in value.items():
            _validate_operation_string_lengths(diags, f"{base_path}.{k}", v, depth + 1)


def validate_kdna_proposal_envelope(envelope: Any) -> dict[str, Any]:
    """Validate a ``kdna.proposal/1.0.0`` envelope strictly against RFC-0023 Track A."""
    diags: list[dict[str, str]] = []
    if not isinstance(envelope, dict):
        return {
            "ok": False,
            "code": "KDNA_PROPOSAL_INVALID",
            "error": "Proposal envelope must be a JSON object.",
            "diagnostics": [{"field": "", "code": "invalid_type", "message": "Proposal envelope must be a JSON object."}],
        }
    try:
        _assert_no_confirmation_record(envelope)
    except _ProposalExportError as exc:
        diag_code = (
            "forbidden_confirmation_record"
            if exc.code == "KDNA_PROPOSAL_CONFIRMATION_RECORD_FORBIDDEN"
            else "depth_exceeded"
            if exc.code == "KDNA_PROPOSAL_DEPTH_EXCEEDED"
            else "forbidden_key"
        )
        return {
            "ok": False,
            "code": exc.code,
            "error": exc.message,
            "diagnostics": [{"field": str(exc.detail.get("field") or ""), "code": diag_code, "message": exc.message}],
        }

    for key in envelope:
        if key not in _ALLOWED_PROPOSAL_TOP_KEYS:
            diags.append({"field": key, "code": "unknown_field", "message": f"Unknown top-level field {key!r}"})

    if envelope.get("schema") != KDNA_PROPOSAL_SCHEMA:
        diags.append({"field": "schema", "code": "invalid_schema", "message": f"schema must equal {KDNA_PROPOSAL_SCHEMA!r}"})

    pid = envelope.get("proposal_id")
    if not isinstance(pid, str) or not pid.strip() or len(pid) > _MAX_PROPOSAL_ID_LENGTH:
        diags.append({"field": "proposal_id", "code": "invalid_value", "message": "proposal_id must be a non-empty string <= 256 chars"})

    created_at = envelope.get("created_at")
    if created_at is not None and (not isinstance(created_at, str) or not _ISO_UTC_RE.match(created_at)):
        diags.append({"field": "created_at", "code": "invalid_timestamp", "message": "created_at must be an ISO-8601 UTC timestamp ending in Z"})

    if envelope.get("auto_apply_allowed") is not False:
        diags.append({"field": "auto_apply_allowed", "code": "invalid_auto_apply_flag", "message": "auto_apply_allowed must be strictly false"})

    base_asset = envelope.get("base_asset")
    if not isinstance(base_asset, dict):
        diags.append({"field": "base_asset", "code": "missing_field", "message": "base_asset is required"})
    else:
        for key in base_asset:
            if key not in _ALLOWED_BASE_ASSET_KEYS:
                diags.append({"field": f"base_asset.{key}", "code": "unknown_field", "message": f"Unknown base_asset field {key!r}"})
        if not isinstance(base_asset.get("asset_id"), str) or not base_asset["asset_id"].strip() or len(base_asset["asset_id"]) > _MAX_PROPOSAL_ID_LENGTH:
            diags.append({"field": "base_asset.asset_id", "code": "missing_field", "message": "base_asset.asset_id must be non-empty <= 256 chars"})
        if "asset_uid" in base_asset and (not isinstance(base_asset["asset_uid"], str) or not base_asset["asset_uid"].strip() or len(base_asset["asset_uid"]) > _MAX_PROPOSAL_ID_LENGTH):
            diags.append({"field": "base_asset.asset_uid", "code": "invalid_value", "message": "base_asset.asset_uid must be non-empty <= 256 chars"})
        if not isinstance(base_asset.get("asset_version"), str) or not base_asset["asset_version"].strip() or len(base_asset["asset_version"]) > _MAX_PROPOSAL_VERSION_LENGTH:
            diags.append({"field": "base_asset.asset_version", "code": "missing_field", "message": "base_asset.asset_version must be non-empty <= 128 chars"})
        digest = base_asset.get("artifact_digest")
        if not isinstance(digest, str) or not _DIGEST_RE.match(digest):
            diags.append({"field": "base_asset.artifact_digest", "code": "invalid_digest", "message": "base_asset.artifact_digest must match sha256:<64-lowercase-hex>"})

    provenance = envelope.get("provenance")
    if not isinstance(provenance, dict):
        diags.append({"field": "provenance", "code": "missing_field", "message": "provenance is required"})
    else:
        for key in provenance:
            if key not in _ALLOWED_PROVENANCE_KEYS:
                diags.append({"field": f"provenance.{key}", "code": "unknown_field", "message": f"Unknown provenance field {key!r}"})
        if provenance.get("source_label") != KDNA_PROPOSAL_SOURCE_LABEL:
            diags.append({"field": "provenance.source_label", "code": "invalid_proposal_source_label", "message": 'provenance.source_label must equal "agent_suggested"'})
        if "trace_id" in provenance and (not isinstance(provenance["trace_id"], str) or not provenance["trace_id"].strip() or len(provenance["trace_id"]) > _MAX_PROPOSAL_ID_LENGTH):
            diags.append({"field": "provenance.trace_id", "code": "invalid_value", "message": "provenance.trace_id must be non-empty <= 256 chars"})
        if "generator" in provenance and (not isinstance(provenance["generator"], str) or not provenance["generator"].strip() or len(provenance["generator"]) > _MAX_PROPOSAL_ID_LENGTH):
            diags.append({"field": "provenance.generator", "code": "invalid_value", "message": "provenance.generator must be non-empty <= 256 chars"})
        if "event_ids" in provenance:
            eids = provenance["event_ids"]
            if not isinstance(eids, list) or any(not isinstance(e, str) or not e.strip() or len(e) > _MAX_PROPOSAL_ID_LENGTH for e in eids):
                diags.append({"field": "provenance.event_ids", "code": "invalid_value", "message": "provenance.event_ids must be a list of non-empty strings <= 256 chars"})

    if "target_version" in envelope and (not isinstance(envelope["target_version"], str) or not envelope["target_version"].strip() or len(envelope["target_version"]) > _MAX_PROPOSAL_VERSION_LENGTH):
        diags.append({"field": "target_version", "code": "invalid_value", "message": "target_version must be non-empty <= 128 chars"})

    summary = envelope.get("summary")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > _MAX_PROPOSAL_TEXT_LENGTH:
        diags.append({"field": "summary", "code": "missing_field", "message": "summary must be a non-empty string <= 4000 chars"})

    if "rationale" in envelope and (not isinstance(envelope["rationale"], str) or not envelope["rationale"].strip() or len(envelope["rationale"]) > _MAX_PROPOSAL_TEXT_LENGTH):
        diags.append({"field": "rationale", "code": "invalid_value", "message": "rationale must be a non-empty string <= 4000 chars"})

    ops = envelope.get("operations")
    if not isinstance(ops, list) or not ops:
        diags.append({"field": "operations", "code": "missing_field", "message": "operations must be a non-empty array (1..32)"})
    elif len(ops) > _MAX_PROPOSAL_OPERATIONS:
        diags.append({"field": "operations", "code": "too_many_operations", "message": f"operations exceeds maximum of {_MAX_PROPOSAL_OPERATIONS}"})
    else:
        for idx, op_obj in enumerate(ops):
            op_path = f"operations[{idx}]"
            if not isinstance(op_obj, dict):
                diags.append({"field": op_path, "code": "invalid_type", "message": f"{op_path} must be an object"})
                continue
            for key in op_obj:
                if key not in _ALLOWED_OPERATION_KEYS:
                    diags.append({"field": f"{op_path}.{key}", "code": "unknown_field", "message": f"Unknown operation field {key!r}"})
            op_kind = op_obj.get("op")
            if not isinstance(op_kind, str) or op_kind not in _ALLOWED_PROPOSAL_OPS:
                diags.append({"field": f"{op_path}.op", "code": "invalid_operation", "message": f"{op_path}.op must be one of add/update/withdraw/remove"})
            elif op_kind == "add":
                j_obj = op_obj.get("judgment")
                if not isinstance(j_obj, dict) or not isinstance(j_obj.get("id"), str) or not j_obj["id"].strip():
                    diags.append({"field": f"{op_path}.judgment", "code": "missing_field", "message": f'{op_path} ("add") requires judgment.id'})
            else:
                oid = op_obj.get("id")
                if not isinstance(oid, str) or not oid.strip() or len(oid) > _MAX_PROPOSAL_ID_LENGTH:
                    diags.append({"field": f"{op_path}.id", "code": "missing_field", "message": f"{op_path}.id is required"})
                if op_kind == "update":
                    has_payload = (
                        (isinstance(op_obj.get("changes"), dict) and len(op_obj["changes"]) > 0)
                        or (isinstance(op_obj.get("append_boundaries"), list) and len(op_obj["append_boundaries"]) > 0)
                        or (isinstance(op_obj.get("append_reasons"), list) and len(op_obj["append_reasons"]) > 0)
                    )
                    if not has_payload:
                        diags.append({"field": op_path, "code": "missing_field", "message": f'{op_path} ("update") requires changes, append_boundaries, or append_reasons'})
            if "append_boundaries" in op_obj:
                ab = op_obj["append_boundaries"]
                if not isinstance(ab, list) or not ab or any(not isinstance(x, str) or not x.strip() for x in ab):
                    diags.append({"field": f"{op_path}.append_boundaries", "code": "invalid_value", "message": "append_boundaries must be non-empty list of strings"})
            if "append_reasons" in op_obj:
                ar = op_obj["append_reasons"]
                if not isinstance(ar, list) or not ar or any(
                    not (
                        (isinstance(x, str) and x.strip())
                        or (isinstance(x, dict) and isinstance(x.get("statement"), str) and x["statement"].strip())
                    )
                    for x in ar
                ):
                    diags.append({"field": f"{op_path}.append_reasons", "code": "invalid_value", "message": "append_reasons must be non-empty list of strings or {statement, role?}"})
            _validate_operation_string_lengths(diags, op_path, op_obj, depth=2)

    if diags:
        return {
            "ok": False,
            "code": "KDNA_PROPOSAL_INVALID",
            "error": diags[0]["message"],
            "diagnostics": diags,
        }
    return {"ok": True, "schema": KDNA_PROPOSAL_SCHEMA}


def _safe_proposal_filename(proposal_id: str, explicit_filename: Optional[str] = None) -> str:
    if explicit_filename is not None:
        if not isinstance(explicit_filename, str):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_FILENAME_INVALID",
                "filename must be a string",
            )
        raw = explicit_filename
        if (
            not raw
            or raw != raw.strip()
            or raw.startswith(".")
            or "/" in raw
            or "\\" in raw
            or ".." in raw
            or "\r" in raw
            or "\n" in raw
            or "\t" in raw
            or _UNSAFE_UNICODE_RE.search(raw) is not None
        ):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_FILENAME_INVALID",
                "filename must be a plain basename without control/invisible Unicode chars, path separators, '..', or leading '.'",
                detail={"filename": explicit_filename},
            )
        if not raw.endswith(".proposal.json"):
            raw = raw[:-5] + ".proposal.json" if raw.endswith(".json") else f"{raw}.proposal.json"
        if len(raw) > 200:
            raise _ProposalExportError(
                "KDNA_PROPOSAL_FILENAME_INVALID",
                "filename exceeds maximum length",
                detail={"filename": raw},
            )
        return raw

    raw_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", _strip_unsafe_unicode(proposal_id or "proposal"))
    safe_stem = raw_slug.strip(".-")[:120] or "proposal"
    return f"{safe_stem}.proposal.json"


def _write_proposal_file_exclusively(
    out_dir: str | Path,
    envelope: dict[str, Any],
    *,
    filename: Optional[str] = None,
) -> dict[str, Any]:
    """Write a ``kdna.proposal/1.0.0`` file exclusively to an explicit caller directory.

    Enforces:
    - Cloud-neutrality: caller must provide an explicit ``out_dir`` (no default cloud folder).
    - Ancestor & target symlink refusal (``O_NOFOLLOW`` + full ancestor ``lstat`` walk).
    - Exclusive creation (``O_CREAT | O_EXCL``, never overwriting an existing proposal file).
    - Strict ``0o600`` permissions (``fchmod`` enforced regardless of umask).
    """
    if not isinstance(out_dir, (str, Path)) or not str(out_dir).strip():
        raise _ProposalExportError(
            "KDNA_PROPOSAL_OUT_DIR_REQUIRED",
            "An explicit output directory (out_dir) is required to export a .proposal.json file.",
        )

    dir_path = _prepare_clean_path(out_dir, field="out_dir", require_absolute=True)
    missing_dirs = _walk_no_symlink_ancestors(dir_path, allow_missing_tail=True)

    if not missing_dirs:
        try:
            dir_stat = os.lstat(dir_path)
        except OSError as exc:
            raise _ProposalExportError(
                "KDNA_PROPOSAL_SAVE_FAILED",
                f"cannot inspect output directory {dir_path}: {exc}",
            ) from exc
        if stat.S_ISLNK(dir_stat.st_mode) and not _is_verified_darwin_system_symlink(dir_path):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_SYMLINK_REFUSED",
                f"output directory must not be a symlink: {dir_path}",
                detail={"path": str(dir_path)},
            )
        if not stat.S_ISDIR(dir_stat.st_mode):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_PATH_INVALID",
                f"output directory path is not a directory: {dir_path}",
                detail={"path": str(dir_path)},
            )
    else:
        for step in missing_dirs:
            try:
                os.mkdir(step, 0o700)
            except FileExistsError:
                pass
            except OSError as exc:
                raise _ProposalExportError(
                    "KDNA_PROPOSAL_SAVE_FAILED",
                    f"failed to create output directory {step}: {exc}",
                ) from exc
            try:
                step_stat = os.lstat(step)
            except OSError as exc:
                raise _ProposalExportError(
                    "KDNA_PROPOSAL_SAVE_FAILED",
                    f"cannot verify created directory {step}: {exc}",
                ) from exc
            if stat.S_ISLNK(step_stat.st_mode) or not stat.S_ISDIR(step_stat.st_mode):
                raise _ProposalExportError(
                    "KDNA_PROPOSAL_SYMLINK_REFUSED" if stat.S_ISLNK(step_stat.st_mode) else "KDNA_PROPOSAL_PATH_INVALID",
                    f"refused non-directory or symlink path during directory creation: {step}",
                    detail={"path": str(step)},
                )

    safe_name = _safe_proposal_filename(str(envelope.get("proposal_id") or "proposal"), filename)
    target_path = dir_path / safe_name

    # Pre-check target symlink before open for explicit error attribution.
    try:
        existing_stat = os.lstat(target_path)
    except FileNotFoundError:
        existing_stat = None
    except OSError as exc:
        raise _ProposalExportError("KDNA_PROPOSAL_SAVE_FAILED", f"cannot inspect target path: {exc}") from exc
    if existing_stat is not None:
        if stat.S_ISLNK(existing_stat.st_mode):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_SYMLINK_REFUSED",
                f"refused symlink at target path: {target_path}",
                detail={"path": str(target_path)},
            )
        raise _ProposalExportError(
            "KDNA_PROPOSAL_OUTPUT_EXISTS",
            f"proposal file already exists: {target_path}",
            detail={"path": str(target_path)},
        )

    encoded_bytes = (json.dumps(envelope, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target_path), flags, 0o600)
    except FileExistsError as exc:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_OUTPUT_EXISTS",
            f"proposal file already exists: {target_path}",
            detail={"path": str(target_path)},
        ) from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise _ProposalExportError(
                "KDNA_PROPOSAL_SYMLINK_REFUSED",
                f"refused symlink at target path: {target_path}",
                detail={"path": str(target_path)},
            ) from exc
        raise _ProposalExportError(
            "KDNA_PROPOSAL_SAVE_FAILED",
            f"failed to open proposal output file {target_path}: {exc}",
        ) from exc

    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        f_stat = os.fstat(fd)
        if not stat.S_ISREG(f_stat.st_mode):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_PATH_INVALID",
                f"opened proposal target is not a regular file: {target_path}",
            )
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(encoded_bytes)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            target_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "file": str(target_path),
        "bytes": len(encoded_bytes),
        "sha256": "sha256:" + hashlib.sha256(encoded_bytes).hexdigest(),
        "mode": "0600",
    }


def _now_iso(override: Optional[str] = None) -> str:
    if isinstance(override, str) and override.strip():
        return override.strip()
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _resolve_state_dir(state_dir: Optional[str | Path]) -> Path:
    if state_dir is None:
        return default_state_dir()
    return Path(state_dir).expanduser()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_proposals_file(state_root: Path) -> dict[str, Any]:
    path = state_root / PROPOSALS_FILENAME
    if not path.is_file():
        return {"schema_version": PROPOSALS_SCHEMA_VERSION, "proposals": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("proposals"), list):
            return raw
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return {"schema_version": PROPOSALS_SCHEMA_VERSION, "proposals": []}


def _save_proposals_file(state_root: Path, data: dict[str, Any]) -> None:
    data["schema_version"] = PROPOSALS_SCHEMA_VERSION
    data["updated_at"] = _now_iso()
    _atomic_write_json(state_root / PROPOSALS_FILENAME, data)


def _version_tuple(version: str) -> tuple[int, int, int]:
    normalized, _ = normalize_version(version)
    major, minor, patch = (int(part) for part in normalized.split("."))
    return (major, minor, patch)


def _bump_patch_version(base_version: str, existing_versions: Optional[set[str]] = None) -> str:
    major, minor, patch = _version_tuple(base_version)
    taken = set(existing_versions or ())
    patch += 1
    candidate = f"{major}.{minor}.{patch}"
    while candidate in taken:
        patch += 1
        candidate = f"{major}.{minor}.{patch}"
    return candidate


def _extract_existing_judgment_snapshot(
    library: KdnaLibrary,
    entry: dict[str, Any],
    judgment_id: Optional[str],
) -> dict[str, Any]:
    """Best-effort read of existing judgment fields from an installed asset (read-only)."""
    asset_id = _text(entry.get("asset_id"))
    version = _text(entry.get("version"))
    result: dict[str, Any] = {
        "asset_title": _text(entry.get("title")) or asset_id,
        "asset_summary": _text(entry.get("summary")),
        "judgment_id": _text(judgment_id),
        "question": "",
        "judgment": "",
        "why": "",
        "conditions": "",
        "form": "",
        "answer_kind": "",
    }
    if entry.get("protected") or entry.get("requires_decryption"):
        return result

    rel_file = _text(entry.get("file"))
    expected_a = _text(entry.get("asset_sha256") or entry.get("sha256"))
    if rel_file and expected_a:
        try:
            asset_path = _resolve_library_entry_path_safe(library, entry)
        except _ProposalExportError:
            asset_path = None
        if asset_path is not None and asset_path.is_file():
            try:
                opened = _native.source_open(str(asset_path), expected_a)
            except Exception:  # noqa: BLE001 — optional enrichment when CLI unavailable
                opened = {"ok": False}
            if opened.get("ok"):
                edits = (opened.get("result") or {}).get("edits") or {}
                manifest = edits.get("manifest") or {}
                payload = edits.get("payload") or {}
                result["asset_title"] = _text(manifest.get("title")) or result["asset_title"]
                result["asset_summary"] = _text(manifest.get("summary")) or result["asset_summary"]
                judgments = payload.get("judgments") if isinstance(payload.get("judgments"), list) else []
                chosen = None
                if judgment_id:
                    chosen = next((j for j in judgments if isinstance(j, dict) and j.get("id") == judgment_id), None)
                elif judgments:
                    chosen = judgments[0]
                if isinstance(chosen, dict):
                    result["judgment_id"] = _text(chosen.get("id")) or result["judgment_id"]
                    result["question"] = _text(chosen.get("focus"))
                    core = chosen.get("core_expression") or {}
                    rule = chosen.get("formation_rule") or {}
                    res_val = ((chosen.get("result") or {}).get("value") or {})
                    result["judgment"] = (
                        _text(core.get("statement"))
                        or _text(rule.get("statement"))
                        or (_text(res_val.get("value")) if res_val.get("kind") == "text" else "")
                    )
                    result["conditions"] = _text((chosen.get("scope") or {}).get("statement"))
                    result["form"] = _text(chosen.get("form"))
                    result["answer_kind"] = _text(chosen.get("answer_kind"))
                    comps = (chosen.get("method") or {}).get("components") or []
                    for comp in comps:
                        if isinstance(comp, dict) and comp.get("role") in ("basis", "判断依据"):
                            result["why"] = _text(comp.get("statement"))
                            break
                    return result

    # Fallback: read catalog + exact_selection if source-open was unavailable.
    try:
        cat = library.native_read(asset_id, version, mode="catalog")
    except Exception:  # noqa: BLE001
        cat = {"ok": False}
    if cat.get("ok"):
        rows = cat.get("catalog") or []
        chosen_id = _text(judgment_id) or (rows[0].get("judgment_id") if rows and isinstance(rows[0], dict) else "")
        if chosen_id:
            result["judgment_id"] = chosen_id
            matched_row = next((r for r in rows if isinstance(r, dict) and r.get("judgment_id") == chosen_id), None)
            if matched_row:
                result["question"] = _text(matched_row.get("focus"))
            try:
                exact = library.native_read(
                    asset_id,
                    version,
                    mode="exact_selection",
                    selection={"asset_id": asset_id, "asset_version": version, "judgment_ids": [chosen_id]},
                )
            except Exception:  # noqa: BLE001
                exact = {"ok": False}
            if exact.get("ok"):
                closure = ((exact.get("envelope") or {}).get("content") or {}).get("closure") or []
                for node in closure:
                    if isinstance(node, dict) and node.get("role") == "judgment" and (node.get("target") or {}).get("id") == chosen_id:
                        jval = node.get("value") or {}
                        result["question"] = _text(jval.get("focus")) or result["question"]
                        result["judgment"] = (
                            _text((jval.get("core_expression") or {}).get("statement"))
                            or _text((jval.get("formation_rule") or {}).get("statement"))
                        )
                        result["conditions"] = _text((jval.get("scope") or {}).get("statement"))
                        result["form"] = _text(jval.get("form"))
                        result["answer_kind"] = _text(jval.get("answer_kind"))
                        break
    return result


def _derive_structured_fields(
    feedback_text: str,
    *,
    existing: Optional[dict[str, Any]],
    language: str,
    title: Optional[str],
    question: Optional[str],
    why: Optional[str],
    conditions: Optional[str],
    form: Optional[str],
    answer_kind: Optional[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cleaned = " ".join(feedback_text.strip().split())
    zh = language.lower().startswith("zh")

    extracted_why = _text(why)
    main_clause = cleaned
    if not extracted_why:
        why_match = _WHY_SPLIT.search(cleaned)
        if why_match:
            candidate_main = cleaned[: why_match.start()].strip(" ，,;；。.")
            candidate_why = cleaned[why_match.start() :].strip(" ，,;；")
            if candidate_main and candidate_why:
                main_clause = candidate_main
                extracted_why = candidate_why

    extracted_exception: Optional[str] = None
    exc_match = _EXCEPTION_CUES.search(cleaned)
    if exc_match:
        extracted_exception = cleaned[exc_match.start() :].strip(" ，,;；")

    extracted_conditions = _text(conditions)
    if not extracted_conditions and existing and _text(existing.get("conditions")):
        extracted_conditions = _text(existing.get("conditions"))
    elif not extracted_conditions:
        cond_match = _CONDITION_SPLIT.search(cleaned)
        if cond_match:
            segment = cleaned[cond_match.start() :].split("，")[0].split(",")[0].strip()
            if 2 <= len(segment) <= 60:
                extracted_conditions = segment

    inferred_form = _text(form)
    if inferred_form not in FORM_CAPABILITY:
        if existing and _text(existing.get("form")) in FORM_CAPABILITY:
            inferred_form = _text(existing.get("form"))
        elif _RULE_CUES.search(cleaned):
            inferred_form = "rule"
        else:
            inferred_form = "conclusion"

    inferred_kind = _text(answer_kind)
    if inferred_kind not in ANSWER_KINDS:
        if existing and _text(existing.get("answer_kind")) in ANSWER_KINDS:
            inferred_kind = _text(existing.get("answer_kind"))
        elif inferred_form == "rule":
            inferred_kind = "guidance"
        else:
            inferred_kind = "preference"

    short_summary = main_clause[:48].rstrip("，,;；。")
    derived_title = (
        _text(title)
        or (existing and _text(existing.get("asset_title")))
        or (f"来自反馈的判断：{short_summary}" if zh else f"Judgment from feedback: {short_summary}")
    )
    derived_question = (
        _text(question)
        or (existing and _text(existing.get("question")))
        or (f"遇到「{short_summary[:28]}」场景时应如何处理？" if zh else f"How should we handle: {short_summary[:40]}?")
    )
    derived_judgment = main_clause or cleaned
    if not extracted_why and existing and _text(existing.get("why")):
        extracted_why = _text(existing.get("why"))

    conflicts: list[dict[str, Any]] = []
    if existing and _text(existing.get("judgment")):
        old_stmt = _text(existing.get("judgment"))
        polarity_flip = (
            bool(_POSITIVE_POLARITY.search(old_stmt)) and bool(_NEGATIVE_POLARITY.search(cleaned))
        ) or (
            bool(_NEGATIVE_POLARITY.search(old_stmt)) and bool(_POSITIVE_POLARITY.search(cleaned))
        )
        if _CONFLICT_CUES.search(cleaned) or polarity_flip:
            conflicts.append({
                "kind": "potential_conflict",
                "severity": "warning",
                "message": (
                    "该反馈可能与原版本判断方向冲突或构成改写，请核对旧版与新版差异后再确认。"
                    if zh
                    else "This feedback may contradict or reverse the existing judgment; review the diff before confirming."
                ),
            })

    if extracted_exception:
        conflicts.append({
            "kind": "exception_detected",
            "severity": "info",
            "message": (
                f"检测到例外/限定条件线索（「{extracted_exception}」），建议核对是否写入适用条件或例外条款。"
                if zh
                else f"Detected exception/caveat wording ('{extracted_exception}'); verify scope or exception limits before saving."
            ),
        })

    reasons_list = [extracted_why] if extracted_why else []
    exceptions_list: list[dict[str, Any]] = (
        [{"when": extracted_exception, "statement": extracted_exception, "then": "waive"}]
        if extracted_exception
        else []
    )
    triage_rec = (
        TRIAGE_ONE_TIME_EXCEPTION
        if extracted_exception and not _RULE_CUES.search(cleaned)
        else TRIAGE_PERSIST_KDNA
    )
    fields = {
        "title": derived_title,
        "summary": (existing and _text(existing.get("asset_summary"))) or derived_title,
        "question": derived_question,
        "focus": derived_question,
        "judgment": derived_judgment,
        "statement": derived_judgment,
        "why": extracted_why,
        "reasons": reasons_list,
        "conditions": extracted_conditions,
        "applies_when": extracted_conditions,
        "boundaries": "",
        "exceptions": exceptions_list,
        "form": inferred_form,
        "answer_kind": inferred_kind,
        "exception_hint": extracted_exception,
        "triage_recommendation": triage_rec,
        "triage_reason": (
            "该反馈包含例外情形线索，请确认是本次一次性例外还是写入长期判断。"
            if zh and triage_rec == TRIAGE_ONE_TIME_EXCEPTION
            else (
                "该反馈表达了可复用的长期标准，建议沉淀进 .kdna 资产。"
                if zh
                else (
                    "Feedback mentions an exception; decide whether this is a one-time exception or reusable standard."
                    if triage_rec == TRIAGE_ONE_TIME_EXCEPTION
                    else "Feedback captures a reusable standard worth persisting into a .kdna asset."
                )
            )
        ),
        "distillation_source": "deterministic",
    }
    return fields, conflicts


def _distill_feedback_with_llm(
    feedback_text: str,
    *,
    existing: Optional[dict[str, Any]],
    language: str,
    complete: Optional[CompleteFn],
    model: str,
    fallback_fields: dict[str, Any],
) -> dict[str, Any]:
    """Run LLM-assisted distillation when configured; fall back honestly when unavailable."""
    if complete is None or not _text(model):
        return fallback_fields
    existing_ctx = ""
    if isinstance(existing, dict) and (_text(existing.get("question")) or _text(existing.get("judgment"))):
        existing_ctx = (
            f"\nExisting judgment being revised:\n"
            f"- Title: {_text(existing.get('asset_title'))}\n"
            f"- Focus: {_text(existing.get('question'))}\n"
            f"- Statement: {_text(existing.get('judgment'))}\n"
            f"- Applies when: {_text(existing.get('conditions'))}\n"
            f"- Rationale: {_text(existing.get('why'))}\n"
        )
    user_prompt = (
        f"Language: {language}\n"
        f"User feedback:\n{feedback_text}\n"
        f"{existing_ctx}\n"
        "Distill this feedback into the JSON object."
    )
    try:
        resp = complete(
            model,
            [
                {"role": "system", "content": _FEEDBACK_DISTILL_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
        )
    except Exception:  # noqa: BLE001 — honest deterministic fallback
        return fallback_fields

    raw = _extract_json_object(getattr(resp, "text", None) or "")
    if not isinstance(raw, dict):
        return fallback_fields

    focus = _text(raw.get("focus") or raw.get("question")) or fallback_fields["focus"]
    statement = _text(raw.get("statement") or raw.get("judgment")) or fallback_fields["statement"]
    if not focus or not statement:
        return fallback_fields

    applies_when = _text(raw.get("applies_when") or raw.get("conditions")) or fallback_fields["applies_when"]
    boundaries = _text(raw.get("boundaries"))
    exceptions = _normalize_exceptions_arg(raw.get("exceptions"))
    if not exceptions and fallback_fields.get("exceptions"):
        exceptions = list(fallback_fields["exceptions"])
    reasons = _normalize_string_list(raw.get("reasons"))
    why_text = _text(raw.get("why")) or ("; ".join(reasons) if reasons else fallback_fields["why"])
    if not reasons and why_text:
        reasons = [why_text]

    form = _text(raw.get("form"))
    if form not in FORM_CAPABILITY:
        form = fallback_fields["form"]
    answer_kind = _text(raw.get("answer_kind"))
    if answer_kind not in DRAFT_ANSWER_KINDS:
        answer_kind = fallback_fields["answer_kind"]
    triage = _text(raw.get("triage_recommendation"))
    if triage not in TRIAGE_OPTIONS:
        triage = fallback_fields["triage_recommendation"]
    triage_reason = _text(raw.get("triage_reason")) or fallback_fields["triage_reason"]
    title_val = _text(raw.get("title")) or fallback_fields["title"]

    return {
        **fallback_fields,
        "title": title_val,
        "summary": (existing and _text(existing.get("asset_summary"))) or title_val,
        "question": focus,
        "focus": focus,
        "judgment": statement,
        "statement": statement,
        "why": why_text,
        "reasons": reasons,
        "conditions": applies_when,
        "applies_when": applies_when,
        "boundaries": boundaries,
        "exceptions": exceptions,
        "form": form,
        "answer_kind": answer_kind,
        "exception_hint": (exceptions[0].get("when") if exceptions else fallback_fields.get("exception_hint")),
        "triage_recommendation": triage,
        "triage_reason": triage_reason,
        "distillation_source": "llm",
    }


def _build_field_diff(
    before: Optional[dict[str, Any]],
    after: dict[str, Any],
    *,
    language: str,
) -> list[dict[str, Any]]:
    zh = language.lower().startswith("zh")
    specs = (
        ("title", "作品名称" if zh else "Title"),
        ("question", "判断问题" if zh else "Focus question"),
        ("judgment", "判断结论" if zh else "Judgment statement"),
        ("conditions", "适用范围与条件" if zh else "Scope & conditions"),
        ("why", "判断依据" if zh else "Rationale"),
        ("form", "判断形态" if zh else "Form"),
        ("answer_kind", "回答类型" if zh else "Answer kind"),
        ("version", "版本号" if zh else "Version"),
    )
    rows: list[dict[str, Any]] = []
    for field, label in specs:
        old_val = before.get(field) if isinstance(before, dict) else None
        new_val = after.get(field)
        rows.append({
            "field": field,
            "label": label,
            "before": old_val,
            "after": new_val,
            "changed": old_val != new_val,
        })
    return rows


def propose_judgment_from_feedback(
    state_dir: str | Path,
    *,
    task_id: str,
    turn_id: str,
    feedback_text: str,
    asset_id: Optional[str] = None,
    asset_version: Optional[str] = None,
    asset_path: Optional[str | Path] = None,
    judgment_id: Optional[str] = None,
    library: Optional[KdnaLibrary] = None,
    language: str = "zh",
    title: Optional[str] = None,
    question: Optional[str] = None,
    why: Optional[str] = None,
    conditions: Optional[str] = None,
    boundaries: Optional[str] = None,
    exceptions: Optional[list[dict[str, Any]]] = None,
    reasons: Optional[list[str]] = None,
    form: Optional[str] = None,
    answer_kind: Optional[str] = None,
    existing_judgment: Optional[dict[str, Any]] = None,
    complete: Optional[CompleteFn] = None,
    model: str = "",
    handoff_to_studio: bool = False,
    studio_store: Optional[CreationStudioStore] = None,
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Build a structured KDNA draft proposal from task/turn feedback.

    K14 invariant: writes ONLY a ``draft_proposal`` record to the local state
    directory. Never writes ``.kdna`` files or modifies the KDNA library.
    """
    tid = _text(task_id)
    turn = _text(turn_id)
    feedback = _text(feedback_text)
    if not tid:
        return {"ok": False, "code": "KDNA_FEEDBACK_TASK_REQUIRED", "error": "task_id is required"}
    if not turn:
        return {"ok": False, "code": "KDNA_FEEDBACK_TURN_REQUIRED", "error": "turn_id is required"}
    if not feedback:
        return {"ok": False, "code": "KDNA_FEEDBACK_TEXT_REQUIRED", "error": "feedback_text must be non-empty"}

    lang = _text(language) or "zh"
    recorded_at = _now_iso(now)
    lib = library or KdnaLibrary()
    requested_asset_id = _text(asset_id)
    requested_version = _text(asset_version)
    requested_judgment_id = _text(judgment_id)

    mode = MODE_CREATE_NEW
    base_entry: Optional[dict[str, Any]] = None
    all_versions_for_asset: set[str] = set()
    existing_snapshot: Optional[dict[str, Any]] = None
    external_asset_info: Optional[dict[str, Any]] = None
    explicit_asset_path_str: Optional[str] = None

    if asset_path is not None and str(asset_path).strip():
        try:
            external_asset_info = extract_base_asset_readonly(asset_path)
        except _ProposalExportError as exc:
            return exc.as_dict()
        explicit_asset_path_str = str(_prepare_clean_path(asset_path, field="asset_path"))
        mode = MODE_REVISE_EXISTING
        base_meta = external_asset_info["base_asset"]
        if isinstance(existing_judgment, dict):
            existing_snapshot = {
                "asset_title": _text(existing_judgment.get("title")) or external_asset_info.get("title") or base_meta["asset_id"],
                "asset_summary": _text(existing_judgment.get("summary")) or external_asset_info.get("summary") or "",
                "judgment_id": _text(existing_judgment.get("judgment_id") or existing_judgment.get("id")) or requested_judgment_id,
                "question": _text(existing_judgment.get("question") or existing_judgment.get("focus")),
                "judgment": _text(existing_judgment.get("judgment") or existing_judgment.get("statement")),
                "why": _text(existing_judgment.get("why")),
                "conditions": _text(existing_judgment.get("conditions") or existing_judgment.get("scope")),
                "form": _text(existing_judgment.get("form")),
                "answer_kind": _text(existing_judgment.get("answer_kind")),
            }
        else:
            existing_snapshot = {
                "asset_title": external_asset_info.get("title") or base_meta["asset_id"],
                "asset_summary": external_asset_info.get("summary") or "",
                "judgment_id": requested_judgment_id,
                "question": "",
                "judgment": "",
                "why": "",
                "conditions": "",
                "form": "",
                "answer_kind": "",
            }
    elif requested_asset_id:
        entries = [
            row for row in lib.assets(include_disabled=True, include_hidden=True)
            if isinstance(row, dict) and row.get("asset_id") == requested_asset_id
        ]
        all_versions_for_asset = {_text(row.get("version")) for row in entries if _text(row.get("version"))}
        if requested_version:
            found = lib.entry(requested_asset_id, requested_version)
            if found.get("ok"):
                base_entry = found.get("entry")
            else:
                return {
                    "ok": False,
                    "code": "KDNA_FEEDBACK_ASSET_NOT_FOUND",
                    "error": f"asset {requested_asset_id}@{requested_version} was not found in the library",
                }
        elif entries:
            def _sort_key(item: dict[str, Any]) -> tuple[int, int, int]:
                try:
                    return _version_tuple(_text(item.get("version")))
                except Exception:  # noqa: BLE001
                    return (0, 0, 0)
            base_entry = sorted(entries, key=_sort_key, reverse=True)[0]
        else:
            return {
                "ok": False,
                "code": "KDNA_FEEDBACK_ASSET_NOT_FOUND",
                "error": f"asset {requested_asset_id} was not found in the library",
            }

        mode = MODE_REVISE_EXISTING
        try:
            entry_is_protected, entry_is_read_only, _ = _inspect_library_entry_protection(lib, base_entry)
        except _ProposalExportError as exc:
            return exc.as_dict()
        if isinstance(existing_judgment, dict):
            existing_snapshot = {
                "asset_title": _text(existing_judgment.get("title")) or _text(base_entry.get("title")) or requested_asset_id,
                "asset_summary": _text(existing_judgment.get("summary")) or _text(base_entry.get("summary")),
                "judgment_id": _text(existing_judgment.get("judgment_id") or existing_judgment.get("id")) or requested_judgment_id,
                "question": _text(existing_judgment.get("question") or existing_judgment.get("focus")),
                "judgment": _text(existing_judgment.get("judgment") or existing_judgment.get("statement")),
                "why": _text(existing_judgment.get("why")),
                "conditions": _text(existing_judgment.get("conditions") or existing_judgment.get("scope")),
                "form": _text(existing_judgment.get("form")),
                "answer_kind": _text(existing_judgment.get("answer_kind")),
            }
        elif entry_is_protected:
            existing_snapshot = {
                "asset_title": _text(base_entry.get("title")) or requested_asset_id,
                "asset_summary": _text(base_entry.get("summary")),
                "judgment_id": requested_judgment_id,
                "question": "",
                "judgment": "",
                "why": "",
                "conditions": "",
                "form": "",
                "answer_kind": "",
            }
        else:
            existing_snapshot = _extract_existing_judgment_snapshot(lib, base_entry, requested_judgment_id or None)

    derived, conflicts = _derive_structured_fields(
        feedback,
        existing=existing_snapshot,
        language=lang,
        title=title,
        question=question,
        why=why,
        conditions=conditions,
        form=form,
        answer_kind=answer_kind,
    )
    if complete is not None and _text(model):
        derived = _distill_feedback_with_llm(
            feedback,
            existing=existing_snapshot,
            language=lang,
            complete=complete,
            model=model,
            fallback_fields=derived,
        )
        # Re-apply explicit caller overrides so human-supplied fields always win.
        if _text(title):
            derived["title"] = _text(title)
        if _text(question):
            derived["question"] = _text(question)
            derived["focus"] = _text(question)
        if _text(why):
            derived["why"] = _text(why)
            if _text(why) not in derived["reasons"]:
                derived["reasons"] = [_text(why), *derived["reasons"]]
        if _text(conditions):
            derived["conditions"] = _text(conditions)
            derived["applies_when"] = _text(conditions)
        if _text(form) in FORM_CAPABILITY:
            derived["form"] = _text(form)
        if _text(answer_kind) in ANSWER_KINDS:
            derived["answer_kind"] = _text(answer_kind)

    if _text(boundaries):
        derived["boundaries"] = _text(boundaries)
    if isinstance(exceptions, list) and exceptions:
        derived["exceptions"] = _normalize_exceptions_arg(exceptions)
    if isinstance(reasons, list) and reasons:
        clean_reasons = _normalize_string_list(reasons)
        if clean_reasons:
            derived["reasons"] = clean_reasons
            if not derived.get("why"):
                derived["why"] = "; ".join(clean_reasons)

    base_artifact_digest: Optional[str] = None
    base_asset_uid: Optional[str] = None
    if mode == MODE_REVISE_EXISTING and external_asset_info is not None:
        base_meta = external_asset_info["base_asset"]
        base_version = base_meta["asset_version"]
        target_version = _bump_patch_version(base_version)
        target_asset_id = base_meta["asset_id"]
        base_artifact_digest = base_meta["artifact_digest"]
        base_asset_uid = base_meta.get("asset_uid")
        target_judgment_id = (
            requested_judgment_id
            or (existing_snapshot and _text(existing_snapshot.get("judgment_id")))
            or f"feedback-{uuid.uuid4().hex[:8]}"
        )
        is_protected = bool(external_asset_info.get("protected"))
        is_read_only = True
        conflicts.append({
            "kind": "read_only_asset",
            "severity": "warning",
            "message": (
                "该外部或个人只读 .kdna 资产不会被直接改写；请导出标准 kdna.proposal/1.0.0 提案文件交由人工复核后采用。"
                if lang.lower().startswith("zh")
                else "This external or personal read-only .kdna asset will never be mutated in place; export a standard kdna.proposal/1.0.0 envelope for human review."
            ),
        })
        before_fields: Optional[dict[str, Any]] = {
            "title": (existing_snapshot or {}).get("asset_title") or target_asset_id,
            "question": (existing_snapshot or {}).get("question") or "",
            "judgment": (existing_snapshot or {}).get("judgment") or "",
            "conditions": (existing_snapshot or {}).get("conditions") or "",
            "why": (existing_snapshot or {}).get("why") or "",
            "form": (existing_snapshot or {}).get("form") or "",
            "answer_kind": (existing_snapshot or {}).get("answer_kind") or "",
            "version": base_version,
        }
    elif mode == MODE_REVISE_EXISTING and base_entry is not None:
        base_version = _text(base_entry.get("version"))
        target_version = _bump_patch_version(base_version, all_versions_for_asset)
        target_asset_id = _text(base_entry.get("asset_id"))
        base_asset_uid = _text(base_entry.get("asset_uid")) or None
        raw_digest = _text(base_entry.get("asset_sha256") or base_entry.get("sha256"))
        if raw_digest:
            base_artifact_digest = raw_digest if raw_digest.startswith("sha256:") else f"sha256:{raw_digest}"
        target_judgment_id = (
            requested_judgment_id
            or (existing_snapshot and _text(existing_snapshot.get("judgment_id")))
            or f"feedback-{uuid.uuid4().hex[:8]}"
        )
        is_protected = entry_is_protected
        is_read_only = entry_is_read_only
        if is_protected or is_read_only:
            conflicts.append({
                "kind": "protected_asset" if is_protected else "read_only_asset",
                "severity": "warning",
                "message": (
                    "该资产为个人受保护或只读 .kdna 资产，不会直接改写原文件；请导出标准 kdna.proposal/1.0.0 提案文件交由人工复核采用。"
                    if lang.lower().startswith("zh")
                    else "This personal, protected, or read-only .kdna asset will never be mutated directly; export a cloud-neutral kdna.proposal/1.0.0 envelope for human review."
                ),
            })
        before_fields = {
            "title": (existing_snapshot or {}).get("asset_title") or _text(base_entry.get("title")),
            "question": (existing_snapshot or {}).get("question") or "",
            "judgment": (existing_snapshot or {}).get("judgment") or "",
            "conditions": (existing_snapshot or {}).get("conditions") or "",
            "why": (existing_snapshot or {}).get("why") or "",
            "form": (existing_snapshot or {}).get("form") or "",
            "answer_kind": (existing_snapshot or {}).get("answer_kind") or "",
            "version": base_version,
        }
    else:
        base_version = None
        target_version = "1.0.0"
        target_asset_id = f"asset:work:feedback-{uuid.uuid4().hex[:10]}"
        target_judgment_id = requested_judgment_id or "judgment-1"
        is_protected = False
        is_read_only = False
        before_fields = None

    draft_fields = {
        **derived,
        "version": target_version,
        "judgment_id": target_judgment_id,
    }
    diff = _build_field_diff(before_fields, draft_fields, language=lang)
    proposal_id = f"prop-{uuid.uuid4().hex[:12]}"
    proposal: dict[str, Any] = {
        "proposal_id": proposal_id,
        "status": STATUS_DRAFT_PROPOSAL,
        "mode": mode,
        "k14_requires_user_confirmation": True,
        "persisted_to_kdna": False,
        "language": lang,
        "created_at": recorded_at,
        "provenance": {
            "task_id": tid,
            "turn_id": turn,
            "recorded_at": recorded_at,
            "feedback_text": feedback,
        },
        "target": {
            "asset_id": target_asset_id,
            "base_version": base_version,
            "target_version": target_version,
            "judgment_id": target_judgment_id,
            "asset_title": draft_fields["title"],
            "protected": is_protected,
            "read_only": is_read_only,
            "mutation_boundary": "proposal_export_only" if (is_protected or is_read_only) else "library_revision",
            **({"artifact_digest": base_artifact_digest} if base_artifact_digest else {}),
            **({"asset_uid": base_asset_uid} if base_asset_uid else {}),
            **({"asset_path": explicit_asset_path_str} if explicit_asset_path_str else {}),
        },
        "before": before_fields,
        "draft": draft_fields,
        "diff": diff,
        "conflicts": conflicts,
    }

    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        store = _load_proposals_file(state_root)
        store["proposals"].append(proposal)
        _save_proposals_file(state_root, store)

    out: dict[str, Any] = {"ok": True, "proposal": copy.deepcopy(proposal)}
    if handoff_to_studio:
        handoff = handoff_proposal_to_studio(
            state_root,
            proposal_id,
            library=lib,
            studio_store=studio_store,
        )
        if handoff.get("ok"):
            out["proposal"] = handoff["proposal"]
            out["studio_session"] = handoff["session"]
    return out


def handoff_proposal_to_studio(
    state_dir: str | Path,
    proposal_id: str,
    *,
    library: Optional[KdnaLibrary] = None,
    studio_store: Optional[CreationStudioStore] = None,
) -> dict[str, Any]:
    """Seed a persisted Creation Studio session from a feedback draft proposal (K14-safe)."""
    pid = _text(proposal_id)
    state_root = _resolve_state_dir(state_dir)
    proposal = get_judgment_proposal(state_root, pid)
    if proposal is None:
        return {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": f"proposal {pid} not found"}

    store = studio_store or CreationStudioStore(state_root)
    lib = library or KdnaLibrary()
    draft = proposal.get("draft") or {}
    target = proposal.get("target") or {}
    provenance = proposal.get("provenance") or {}
    feedback_text = _text(provenance.get("feedback_text"))
    lang = _text(proposal.get("language")) or "zh"

    session: Optional[dict[str, Any]] = None
    if (
        proposal.get("mode") == MODE_REVISE_EXISTING
        and _text(target.get("asset_id"))
        and not target.get("protected")
        and not target.get("read_only")
        and target.get("mutation_boundary") != "proposal_export_only"
    ):
        created = create_studio_session(
            store,
            starting_path="revise_or_derive",
            epistemic_mode="works",
            title=_text(draft.get("title")),
            summary=_text(draft.get("summary")),
            language=lang,
            opening_text=feedback_text,
            source_asset_id=_text(target.get("asset_id")),
            source_asset_version=_text(target.get("base_version")) or None,
            revision_mode="revise",
            library=lib,
        )
        if created.get("ok"):
            session = created["session"]

    if session is None:
        created = create_studio_session(
            store,
            starting_path="work_records",
            epistemic_mode="works",
            title=_text(draft.get("title")),
            summary=_text(draft.get("summary")),
            language=lang,
            opening_text=feedback_text,
            library=lib,
        )
        if not created.get("ok"):
            return created
        session = created["session"]

    if feedback_text:
        ing = ingest_material(
            store,
            session["draft_id"],
            ownership="works",
            origin="record",
            title=f"任务反馈 ({_text(provenance.get('task_id')) or pid})",
            text=feedback_text,
        )
        if ing.get("ok"):
            session = ing["session"]

    target_jid = _text(draft.get("judgment_id") or target.get("judgment_id")) or "j:1"
    focus = _text(draft.get("focus") or draft.get("question")) or _text(draft.get("title"))
    statement = _text(draft.get("statement") or draft.get("judgment")) or feedback_text
    applies_when = _text(draft.get("applies_when") or draft.get("conditions")) or _text(draft.get("summary")) or focus
    boundaries_str = _text(draft.get("boundaries"))
    exceptions_list = _normalize_exceptions_arg(draft.get("exceptions"))
    reasons_list = _normalize_string_list(draft.get("reasons"))
    if not reasons_list and _text(draft.get("why")):
        reasons_list = [_text(draft.get("why"))]
    form = _text(draft.get("form")) if _text(draft.get("form")) in ("conclusion", "rule") else "conclusion"
    ak = _text(draft.get("answer_kind")) if _text(draft.get("answer_kind")) in DRAFT_ANSWER_KINDS else (
        "guidance" if form == "rule" else "preference"
    )
    src_refs = [s["id"] for s in (session.get("sources") or []) if isinstance(s, dict) and s.get("origin") == "record"][-1:]

    existing_j = next((j for j in (session.get("judgments") or []) if j.get("id") == target_jid), None)
    if existing_j is not None:
        existing_j.update({
            "focus": focus,
            "statement": statement,
            "form": form,
            "answer_kind": ak,
            "applies_when": applies_when,
            "boundaries": boundaries_str or existing_j.get("boundaries") or "",
            "exceptions": exceptions_list or existing_j.get("exceptions") or [],
            "reasons": reasons_list or existing_j.get("reasons") or [],
            "source_refs": list(dict.fromkeys([*(existing_j.get("source_refs") or []), *src_refs])),
            "adoption": "pending",
            "origin": "feedback",
            "untouched_from_source": False,
        })
    else:
        session.setdefault("judgments", []).append({
            "id": target_jid,
            "focus": focus,
            "statement": statement,
            "form": form,
            "answer_kind": ak,
            "method": "other",
            "reasons": reasons_list,
            "applies_when": applies_when,
            "boundaries": boundaries_str,
            "exceptions": exceptions_list,
            "misuse": [],
            "source_refs": src_refs,
            "quotes": (
                [{"text": feedback_text[:600], "material_id": session["materials"][-1]["material_id"], "verified": True}]
                if feedback_text and session.get("materials")
                else []
            ),
            "quote_verified": bool(feedback_text and session.get("materials")),
            "adoption": "pending",
            "origin": "feedback",
            "untouched_from_source": False,
        })

    saved_session = store.save_session(session)

    # Record studio_draft_id on the proposal without mutating its K14 draft_proposal status.
    updated_proposal = proposal
    with _STORE_LOCK:
        prop_store = _load_proposals_file(state_root)
        for row in prop_store.get("proposals", []):
            if isinstance(row, dict) and row.get("proposal_id") == pid:
                row["studio_draft_id"] = saved_session["draft_id"]
                updated_proposal = copy.deepcopy(row)
                break
        _save_proposals_file(state_root, prop_store)

    return {"ok": True, "proposal": updated_proposal, "session": saved_session}


def list_judgment_proposals(
    state_dir: str | Path,
    *,
    status: Optional[str] = None,
    task_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        proposals = list(_load_proposals_file(state_root).get("proposals", []))
    out = []
    for row in proposals:
        if not isinstance(row, dict):
            continue
        if status and row.get("status") != status:
            continue
        if task_id and (row.get("provenance") or {}).get("task_id") != task_id:
            continue
        out.append(copy.deepcopy(row))
    out.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return out


def get_judgment_proposal(state_dir: str | Path, proposal_id: str) -> Optional[dict[str, Any]]:
    pid = _text(proposal_id)
    if not pid:
        return None
    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        for row in _load_proposals_file(state_root).get("proposals", []):
            if isinstance(row, dict) and row.get("proposal_id") == pid:
                return copy.deepcopy(row)
    return None


def discard_judgment_proposal(state_dir: str | Path, proposal_id: str, *, now: Optional[str] = None) -> dict[str, Any]:
    pid = _text(proposal_id)
    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        store = _load_proposals_file(state_root)
        for row in store.get("proposals", []):
            if isinstance(row, dict) and row.get("proposal_id") == pid:
                if row.get("status") == STATUS_CONFIRMED:
                    return {
                        "ok": False,
                        "code": "KDNA_PROPOSAL_ALREADY_CONFIRMED",
                        "error": "a confirmed proposal cannot be discarded",
                    }
                row["status"] = STATUS_DISCARDED
                row["discarded_at"] = _now_iso(now)
                _save_proposals_file(state_root, store)
                return {"ok": True, "proposal": copy.deepcopy(row)}
    return {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": f"proposal {pid} not found"}


def confirm_judgment_proposal(
    proposal_id: str,
    *,
    confirmed_by_user: bool = False,
    edited_fields: Optional[dict[str, Any]] = None,
    state_dir: Optional[str | Path] = None,
    library: Optional[KdnaLibrary] = None,
    language: Optional[str] = None,
    note: Optional[str] = None,
    now: Optional[str] = None,
    create_fn: Optional[Callable[..., dict[str, Any]]] = None,
    revise_fn: Optional[Callable[..., dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Explicitly confirm a draft proposal and persist it as a real KDNA version.

    Enforces K14: ``confirmed_by_user`` MUST be strictly ``True``. Any other value
    fails closed without modifying the proposal or writing any ``.kdna`` file.
    """
    if confirmed_by_user is not True:
        return {
            "ok": False,
            "code": "KDNA_K14_USER_CONFIRMATION_REQUIRED",
            "error": "K14 requires explicit user confirmation (confirmed_by_user=True) before writing a KDNA judgment",
        }

    pid = _text(proposal_id)
    if not pid:
        return {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": "proposal_id is required"}

    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        store = _load_proposals_file(state_root)
        proposal = next(
            (row for row in store.get("proposals", []) if isinstance(row, dict) and row.get("proposal_id") == pid),
            None,
        )
        if proposal is None:
            return {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": f"proposal {pid} not found"}
        if proposal.get("status") != STATUS_DRAFT_PROPOSAL:
            return {
                "ok": False,
                "code": "KDNA_PROPOSAL_ALREADY_FINALIZED",
                "error": f"proposal {pid} is already {proposal.get('status')}",
                "status": proposal.get("status"),
            }
        working = copy.deepcopy(proposal)
        # Atomically claim the proposal under the store lock so concurrent
        # `/confirm` requests cannot both pass the draft check (TOCTOU guard).
        proposal["status"] = STATUS_CONFIRMING
        _save_proposals_file(state_root, store)

    def _rollback_confirming() -> None:
        with _STORE_LOCK:
            current_store = _load_proposals_file(state_root)
            changed = False
            for row in current_store.get("proposals", []):
                if isinstance(row, dict) and row.get("proposal_id") == pid and row.get("status") == STATUS_CONFIRMING:
                    row["status"] = STATUS_DRAFT_PROPOSAL
                    changed = True
                    break
            if changed:
                _save_proposals_file(state_root, current_store)

    committed = False
    try:
        edits: dict[str, Any] = {}
        if edited_fields is not None:
            if not isinstance(edited_fields, dict):
                return {
                    "ok": False,
                    "code": "KDNA_PROPOSAL_INVALID",
                    "error": "edited_fields must be a JSON object",
                }
            for raw_edit_key in edited_fields:
                if not isinstance(raw_edit_key, str):
                    return {
                        "ok": False,
                        "code": "KDNA_PROPOSAL_INVALID",
                        "error": "edited_fields keys must be strings",
                    }
                norm_edit_key = _strip_unsafe_unicode(raw_edit_key).lower()
                if raw_edit_key.lower() in _IMMUTABLE_CONFIRM_TARGET_KEYS_LOWER or norm_edit_key in _IMMUTABLE_CONFIRM_TARGET_KEYS_LOWER:
                    return {
                        "ok": False,
                        "code": "KDNA_PROPOSAL_TARGET_IMMUTABLE",
                        "error": f"edited_fields cannot modify immutable target field {norm_edit_key!r}",
                        "field": norm_edit_key,
                    }
            try:
                edits = _sanitize_proposal_value(edited_fields, _path="edited_fields")
            except _ProposalExportError as exc:
                return exc.as_dict()
        draft_fields = dict(working.get("draft") or {})
        alias_map = {
            "focus": "question",
            "statement": "judgment",
            "applies_when": "conditions",
        }
        for alias_key, canonical_key in alias_map.items():
            if alias_key in edits and edits[alias_key] is not None and canonical_key not in edits:
                draft_fields[canonical_key] = _text(edits[alias_key]) if isinstance(edits[alias_key], str) else edits[alias_key]
        for key in ("title", "summary", "question", "judgment", "why", "conditions", "boundaries", "exceptions", "reasons", "form", "answer_kind", "version", "judgment_id"):
            if key in edits and edits[key] is not None:
                draft_fields[key] = _text(edits[key]) if isinstance(edits[key], str) else edits[key]

        title = _text(draft_fields.get("title"))
        question = _text(draft_fields.get("question"))
        judgment_stmt = _text(draft_fields.get("judgment"))
        form = _text(draft_fields.get("form")) or "conclusion"
        answer_kind = _text(draft_fields.get("answer_kind")) or ("guidance" if form == "rule" else "preference")
        if not title or not question or not judgment_stmt:
            return {
                "ok": False,
                "code": "KDNA_PROPOSAL_FIELDS_REQUIRED",
                "error": "title, question, and judgment must be non-empty before confirmation",
            }
        if form not in FORM_CAPABILITY:
            return {"ok": False, "code": "KDNA_AUTHORING_FORM_INVALID", "error": f"unsupported form: {form}"}
        if answer_kind not in ANSWER_KINDS:
            return {"ok": False, "code": "KDNA_AUTHORING_ANSWER_KIND_INVALID", "error": f"unsupported answer_kind: {answer_kind}"}

        lib = library or KdnaLibrary()
        lang = _text(language) or _text(working.get("language")) or "zh"
        timestamp = _now_iso(now)
        provenance = working.get("provenance") or {}
        target = working.get("target") or {}
        mode = working.get("mode")
        asset_id = _text(target.get("asset_id"))
        judgment_id = _text(draft_fields.get("judgment_id")) or _text(target.get("judgment_id")) or "judgment-1"
        user_note = _text(note) or _text(edits.get("note"))
        provenance_tag = (
            f"[feedback task:{provenance.get('task_id', '')} "
            f"turn:{provenance.get('turn_id', '')} at:{provenance.get('recorded_at', '')}]"
        )
        revision_note = f"{user_note} {provenance_tag}".strip() if user_note else f"Confirmed from task feedback {provenance_tag}"

        issue: dict[str, Any] = {
            "id": judgment_id,
            "question": question,
            "judgment": judgment_stmt,
            "why": _text(draft_fields.get("why")),
            "conditions": _text(draft_fields.get("conditions")),
            "form": form,
            "answer_kind": answer_kind,
            "source": provenance_tag,
        }
        if answer_kind == "other":
            issue["answer_other"] = edits.get("answer_other") or {
                "name": "反馈待补充类别" if lang.lower().startswith("zh") else "Custom feedback judgment",
                "definition": judgment_stmt,
                "exclusion_reason": (
                    "来自任务纠偏反馈，由作者确认保留为独立类别。"
                    if lang.lower().startswith("zh")
                    else "Confirmed by the user from task feedback as a distinct category."
                ),
            }

        if mode == MODE_REVISE_EXISTING:
            base_version = _text(target.get("base_version"))
            if not base_version:
                return {"ok": False, "code": "KDNA_REVISION_BASE_VERSION_REQUIRED", "error": "base_version is missing"}

            # Hard boundary: personal, protected, or read-only .kdna assets are NEVER
            # mutated directly through feedback confirmation; callers must export a
            # cloud-neutral kdna.proposal/1.0.0 envelope for explicit human review.
            is_target_protected = bool(target.get("protected"))
            is_target_read_only = bool(
                target.get("read_only") or target.get("mutation_boundary") == "proposal_export_only"
            )
            if not (is_target_protected or is_target_read_only):
                live_lookup = lib.entry(asset_id, base_version)
                if live_lookup.get("ok") and isinstance(live_lookup.get("entry"), dict):
                    live_entry = live_lookup["entry"]
                    try:
                        live_prot, live_ro, _ = _inspect_library_entry_protection(lib, live_entry)
                    except _ProposalExportError as exc:
                        return exc.as_dict()
                    is_target_protected = is_target_protected or live_prot
                    is_target_read_only = is_target_read_only or live_ro
            if is_target_protected or is_target_read_only:
                return {
                    "ok": False,
                    "code": "KDNA_READ_ONLY_ASSET_PROPOSAL_ONLY",
                    "error": (
                        "Personal, protected, or read-only .kdna assets cannot be mutated directly; "
                        "export a cloud-neutral kdna.proposal/1.0.0 envelope for explicit human review."
                    ),
                    "proposal_id": pid,
                    "recommended_action": "export_kdna_proposal",
                    "proposal_schema": KDNA_PROPOSAL_SCHEMA,
                }
            requested_version = _text(draft_fields.get("version")) or _text(target.get("target_version"))
            try:
                normalized_target, _ = normalize_version(requested_version)
                if _version_tuple(normalized_target) <= _version_tuple(base_version):
                    return {
                        "ok": False,
                        "code": "KDNA_REVISION_VERSION_NOT_NEW",
                        "error": f"target version {normalized_target} must be greater than base_version {base_version}",
                    }
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "code": "KDNA_AUTHORING_VERSION_INVALID", "error": str(exc)}

            studio_draft = {
                "id": pid,
                "title": title,
                "summary": _text(draft_fields.get("summary")) or title,
                "relation": "mine",
                "version": normalized_target,
                "issues": [issue],
            }
            result = (revise_fn or revise_from_draft)(
                studio_draft,
                asset_id=asset_id,
                base_version=base_version,
                language=lang,
                library=lib,
                note=revision_note,
                now=timestamp,
            )
        else:
            requested_version = _text(draft_fields.get("version")) or "1.0.0"
            try:
                normalized_target, _ = normalize_version(requested_version)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "code": "KDNA_AUTHORING_VERSION_INVALID", "error": str(exc)}
            studio_draft = {
                "id": pid,
                "title": title,
                "summary": _text(draft_fields.get("summary")) or title,
                "relation": "mine",
                "version": normalized_target,
                "issues": [issue],
            }
            base_version = None
            result = (create_fn or create_from_draft)(
                studio_draft,
                language=lang,
                library=lib,
                asset_id=asset_id,
                now=timestamp,
            )

        if not isinstance(result, dict) or not result.get("ok"):
            return {
                "ok": False,
                "code": (result or {}).get("code") if isinstance(result, dict) else "KDNA_PROPOSAL_PERSIST_FAILED",
                "error": (result or {}).get("error") if isinstance(result, dict) else "failed to persist KDNA version",
                "proposal_id": pid,
                "detail": result if isinstance(result, dict) else {},
            }

        saved_version = _text(result.get("version")) or normalized_target
        saved_asset_id = _text(result.get("asset_id")) or asset_id
        entry = result.get("entry") if isinstance(result.get("entry"), dict) else {}

        with _STORE_LOCK:
            store = _load_proposals_file(state_root)
            updated_proposal = None
            for row in store.get("proposals", []):
                if isinstance(row, dict) and row.get("proposal_id") == pid:
                    row["status"] = STATUS_CONFIRMED
                    row["persisted_to_kdna"] = True
                    row["confirmed_at"] = timestamp
                    row["draft"] = {**draft_fields, "version": saved_version}
                    row["result"] = {
                        "asset_id": saved_asset_id,
                        "version": saved_version,
                        "base_version": base_version,
                        "entry": entry,
                        "note": revision_note,
                    }
                    updated_proposal = copy.deepcopy(row)
                    break
            _save_proposals_file(state_root, store)
        committed = True

        return {
            "ok": True,
            "status": STATUS_CONFIRMED,
            "proposal_id": pid,
            "mode": mode,
            "asset_id": saved_asset_id,
            "base_version": base_version,
            "version": saved_version,
            "entry": entry,
            "provenance": copy.deepcopy(provenance),
            "proposal": updated_proposal,
        }
    finally:
        if not committed:
            _rollback_confirming()


def _build_default_proposal_operations(
    *,
    mode: str,
    judgment_id: str,
    draft_fields: dict[str, Any],
    feedback_text: str,
    op: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Map feedback draft fields into canonical ``kdna.proposal/1.0.0`` operations."""
    target_jid = _strip_unsafe_unicode(_text(judgment_id)) or "judgment-1"
    focus = _strip_unsafe_unicode(_text(draft_fields.get("focus") or draft_fields.get("question")))
    statement = _strip_unsafe_unicode(_text(draft_fields.get("statement") or draft_fields.get("judgment") or feedback_text))
    applies_when = _strip_unsafe_unicode(_text(draft_fields.get("applies_when") or draft_fields.get("conditions")))
    raw_boundaries = draft_fields.get("boundaries")
    boundaries_list: list[str] = []
    if isinstance(raw_boundaries, str):
        clean_b = _strip_unsafe_unicode(raw_boundaries).strip()
        if clean_b:
            boundaries_list = [_truncate_proposal_text(clean_b)]
    elif isinstance(raw_boundaries, list):
        for item in raw_boundaries:
            if isinstance(item, str):
                clean_b = _strip_unsafe_unicode(item).strip()
                if clean_b:
                    boundaries_list.append(_truncate_proposal_text(clean_b))

    raw_reasons = draft_fields.get("reasons")
    reasons_list: list[str] = []
    if isinstance(raw_reasons, list):
        for item in raw_reasons:
            if isinstance(item, str):
                clean_r = _strip_unsafe_unicode(item).strip()
                if clean_r:
                    reasons_list.append(_truncate_proposal_text(clean_r))
    why_text = _strip_unsafe_unicode(_text(draft_fields.get("why")))
    if why_text and why_text not in reasons_list:
        reasons_list.append(_truncate_proposal_text(why_text))

    chosen_op = _text(op) or ("update" if mode == MODE_REVISE_EXISTING else "add")
    if chosen_op == "add":
        judgment_obj: dict[str, Any] = {"id": target_jid}
        if focus:
            judgment_obj["focus"] = _truncate_proposal_text(focus)
        if statement:
            judgment_obj["statement"] = _truncate_proposal_text(statement)
        if applies_when:
            judgment_obj["applies_when"] = _truncate_proposal_text(applies_when)
        if boundaries_list:
            judgment_obj["boundaries"] = boundaries_list
        if reasons_list:
            judgment_obj["reasons"] = reasons_list
        return [{"op": "add", "judgment": judgment_obj}]

    changes: dict[str, Any] = {}
    if focus:
        changes["focus"] = _truncate_proposal_text(focus)
    if statement:
        changes["statement"] = _truncate_proposal_text(statement)
    if applies_when:
        changes["applies_when"] = _truncate_proposal_text(applies_when)
    op_obj: dict[str, Any] = {"op": "update", "id": target_jid}
    if changes:
        op_obj["changes"] = changes
    if boundaries_list:
        op_obj["append_boundaries"] = boundaries_list
    if reasons_list:
        op_obj["append_reasons"] = [{"statement": r, "role": "qualification"} for r in reasons_list]
    if "changes" not in op_obj and "append_boundaries" not in op_obj and "append_reasons" not in op_obj:
        raise _ProposalExportError(
            "KDNA_PROPOSAL_OPERATIONS_REQUIRED",
            "Could not build a non-empty update operation from feedback fields; supply statement, boundaries, reasons, or explicit operations.",
        )
    return [op_obj]


def build_kdna_proposal_envelope(
    *,
    proposal_id: Optional[str] = None,
    state_dir: Optional[str | Path] = None,
    library: Optional[KdnaLibrary] = None,
    asset_path: Optional[str | Path] = None,
    base_asset: Optional[dict[str, Any]] = None,
    edited_fields: Optional[dict[str, Any]] = None,
    operations: Optional[list[dict[str, Any]]] = None,
    op: Optional[str] = None,
    judgment_id: Optional[str] = None,
    feedback_text: Optional[str] = None,
    summary: Optional[str] = None,
    rationale: Optional[str] = None,
    target_version: Optional[str] = None,
    trace_id: Optional[str] = None,
    event_ids: Optional[list[str]] = None,
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Build, sanitize, and validate a cloud-neutral ``kdna.proposal/1.0.0`` envelope.

    Never mutates any ``.kdna`` file and never embeds ``confirmation_record``.
    Enforces ``auto_apply_allowed: false``, ``provenance.source_label: "agent_suggested"``,
    read-only ``base_asset`` extraction, Unicode Bidi & Tag stripping, and fail-closed
    normalized dictionary key collision checks.
    """
    try:
        stored_proposal: Optional[dict[str, Any]] = None
        pid = _text(proposal_id)
        if pid:
            stored_proposal = get_judgment_proposal(_resolve_state_dir(state_dir), pid)
            if stored_proposal is None:
                return {
                    "ok": False,
                    "code": "KDNA_PROPOSAL_NOT_FOUND",
                    "error": f"proposal {pid} not found",
                }

        # Pre-sanitize caller-supplied dicts/lists immediately so nested confirmation_record
        # or Unicode Bidi/Tag key collisions fail closed before any field projection.
        clean_edits: dict[str, Any] = {}
        if edited_fields is not None:
            if not isinstance(edited_fields, dict):
                raise _ProposalExportError("KDNA_PROPOSAL_INVALID", "edited_fields must be a JSON object")
            clean_edits = _sanitize_proposal_value(edited_fields, _path="edited_fields")
        clean_explicit_ops: Optional[list[Any]] = None
        if operations is not None:
            if not isinstance(operations, list):
                raise _ProposalExportError("KDNA_PROPOSAL_INVALID", "operations must be a list of operation objects")
            clean_explicit_ops = _sanitize_proposal_value(operations, _path="operations", _depth=1)
        clean_base_override: Optional[dict[str, Any]] = None
        if base_asset is not None:
            if not isinstance(base_asset, dict):
                raise _ProposalExportError("KDNA_PROPOSAL_INVALID", "base_asset must be a JSON object")
            clean_base_override = _sanitize_proposal_value(base_asset, _path="base_asset", _depth=1)

        target = (stored_proposal or {}).get("target") or {}
        provenance_src = (stored_proposal or {}).get("provenance") or {}
        draft_fields = dict((stored_proposal or {}).get("draft") or {})

        alias_map = {"focus": "question", "statement": "judgment", "applies_when": "conditions"}
        for alias_key, canonical_key in alias_map.items():
            if alias_key in clean_edits and clean_edits[alias_key] is not None and canonical_key not in clean_edits:
                draft_fields[canonical_key] = clean_edits[alias_key]
        for key in (
            "title",
            "summary",
            "question",
            "focus",
            "judgment",
            "statement",
            "why",
            "conditions",
            "applies_when",
            "boundaries",
            "reasons",
            "version",
            "judgment_id",
        ):
            if key in clean_edits and clean_edits[key] is not None:
                draft_fields[key] = clean_edits[key]

        # Resolve base_asset strictly read-only.
        resolved_base_asset: Optional[dict[str, Any]] = None
        if asset_path is not None and str(asset_path).strip():
            extracted = extract_base_asset_readonly(asset_path)
            resolved_base_asset = extracted["base_asset"]
        elif _text(target.get("asset_path")):
            extracted = extract_base_asset_readonly(target["asset_path"])
            resolved_base_asset = extracted["base_asset"]
        elif clean_base_override is not None:
            resolved_base_asset = dict(clean_base_override)
        elif stored_proposal is not None and _text(target.get("asset_id")) and _text(target.get("base_version")):
            lib = library or KdnaLibrary()
            found = lib.entry(_text(target.get("asset_id")), _text(target.get("base_version")))
            if found.get("ok") and isinstance(found.get("entry"), dict):
                entry = found["entry"]
                candidate_path = _resolve_library_entry_path_safe(lib, entry)
                if candidate_path is not None:
                    extracted = extract_base_asset_readonly(candidate_path, fallback_entry=entry)
                    resolved_base_asset = extracted["base_asset"]
                else:
                    raw_digest = _text(entry.get("asset_sha256") or entry.get("sha256") or target.get("artifact_digest"))
                    if raw_digest and not raw_digest.startswith("sha256:"):
                        raw_digest = f"sha256:{raw_digest}"
                    resolved_base_asset = {
                        "asset_id": _text(entry.get("asset_id")),
                        "asset_version": _text(entry.get("version")),
                        "artifact_digest": raw_digest,
                    }
                    if _text(entry.get("asset_uid")):
                        resolved_base_asset["asset_uid"] = _text(entry.get("asset_uid"))
            elif _text(target.get("artifact_digest")):
                resolved_base_asset = {
                    "asset_id": _text(target.get("asset_id")),
                    "asset_version": _text(target.get("base_version")),
                    "artifact_digest": _text(target.get("artifact_digest")),
                }
                if _text(target.get("asset_uid")):
                    resolved_base_asset["asset_uid"] = _text(target.get("asset_uid"))

        if not isinstance(resolved_base_asset, dict):
            raise _ProposalExportError(
                "KDNA_PROPOSAL_BASE_ASSET_REQUIRED",
                "Exporting a kdna.proposal/1.0.0 envelope requires a base .kdna asset (asset_path, library asset, or base_asset).",
            )

        effective_feedback = _text(feedback_text) or _text(provenance_src.get("feedback_text"))
        effective_jid = (
            _text(judgment_id)
            or _text(draft_fields.get("judgment_id"))
            or _text(target.get("judgment_id"))
            or "judgment-1"
        )
        effective_mode = _text((stored_proposal or {}).get("mode")) or MODE_REVISE_EXISTING
        if clean_explicit_ops is not None:
            built_ops = clean_explicit_ops
        else:
            built_ops = _build_default_proposal_operations(
                mode=effective_mode,
                judgment_id=effective_jid,
                draft_fields=draft_fields,
                feedback_text=effective_feedback,
                op=op,
            )

        export_pid = f"proposal:{pid}" if pid else f"proposal:{uuid.uuid4()}"
        created_at = _now_iso(now)
        if created_at.endswith("+00:00"):
            created_at = created_at[:-6] + "Z"
        resolved_target_ver = (
            _text(target_version)
            or _text(draft_fields.get("version"))
            or _text(target.get("target_version"))
            or _bump_patch_version(_text(resolved_base_asset.get("asset_version")) or "1.0.0")
        )
        default_summary_text = _strip_unsafe_unicode(
            _text(summary)
            or _text(draft_fields.get("statement") or draft_fields.get("judgment"))
            or effective_feedback
            or f"Proposed revision for {resolved_base_asset.get('asset_id', 'asset')}"
        )
        resolved_summary = _truncate_proposal_text(default_summary_text)
        resolved_rationale = _strip_unsafe_unicode(_text(rationale) or _text(draft_fields.get("why")))
        if not resolved_rationale and effective_feedback:
            clean_fb = _strip_unsafe_unicode(effective_feedback).strip()
            if clean_fb and clean_fb != resolved_summary:
                resolved_rationale = _truncate_proposal_text(clean_fb)
        elif resolved_rationale:
            resolved_rationale = _truncate_proposal_text(resolved_rationale)

        resolved_trace_id = _text(trace_id) or (
            f"task:{_text(provenance_src.get('task_id'))}" if _text(provenance_src.get("task_id")) else ""
        )
        resolved_event_ids: list[str] = []
        if isinstance(event_ids, list):
            resolved_event_ids = [_text(item) for item in event_ids if isinstance(item, str) and _text(item)]
        elif _text(provenance_src.get("turn_id")):
            resolved_event_ids = [_text(provenance_src.get("turn_id"))]

        provenance_block: dict[str, Any] = {
            "source_label": KDNA_PROPOSAL_SOURCE_LABEL,
            "generator": KDNA_PROPOSAL_GENERATOR,
        }
        if resolved_trace_id:
            provenance_block["trace_id"] = resolved_trace_id[:_MAX_PROPOSAL_ID_LENGTH]
        if resolved_event_ids:
            provenance_block["event_ids"] = [eid[:_MAX_PROPOSAL_ID_LENGTH] for eid in resolved_event_ids]

        raw_envelope: dict[str, Any] = {
            "schema": KDNA_PROPOSAL_SCHEMA,
            "proposal_id": export_pid[:_MAX_PROPOSAL_ID_LENGTH],
            "created_at": created_at,
            "base_asset": resolved_base_asset,
            "provenance": provenance_block,
            "auto_apply_allowed": False,
            "target_version": resolved_target_ver[:_MAX_PROPOSAL_VERSION_LENGTH],
            "summary": resolved_summary,
            "operations": built_ops,
        }
        if resolved_rationale:
            raw_envelope["rationale"] = resolved_rationale

        sanitized_envelope = _sanitize_proposal_value(raw_envelope)
        _assert_no_confirmation_record(sanitized_envelope)
        checked = validate_kdna_proposal_envelope(sanitized_envelope)
        if not checked.get("ok"):
            return checked

        return {
            "ok": True,
            "schema": KDNA_PROPOSAL_SCHEMA,
            "proposal_id": sanitized_envelope["proposal_id"],
            "auto_apply_allowed": False,
            "persisted_to_kdna": False,
            "proposal": sanitized_envelope,
        }
    except _ProposalExportError as exc:
        return exc.as_dict()


def export_judgment_proposal(
    out_dir: str | Path,
    *,
    proposal_id: Optional[str] = None,
    state_dir: Optional[str | Path] = None,
    library: Optional[KdnaLibrary] = None,
    asset_path: Optional[str | Path] = None,
    base_asset: Optional[dict[str, Any]] = None,
    filename: Optional[str] = None,
    edited_fields: Optional[dict[str, Any]] = None,
    operations: Optional[list[dict[str, Any]]] = None,
    op: Optional[str] = None,
    judgment_id: Optional[str] = None,
    feedback_text: Optional[str] = None,
    summary: Optional[str] = None,
    rationale: Optional[str] = None,
    target_version: Optional[str] = None,
    trace_id: Optional[str] = None,
    event_ids: Optional[list[str]] = None,
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Export a validated, cloud-neutral ``kdna.proposal/1.0.0`` file to an explicit directory.

    Guarantees:
    - Source ``.kdna`` files are opened strictly read-only and NEVER mutated.
    - Caller must provide an explicit ``out_dir`` (zero hardcoded cloud folder path).
    - Writes exclusively with ``0o600`` permissions and refuses symlinks (``O_NOFOLLOW`` +
      ancestor walk).
    - Strips Unicode Bidi & Tag (``U+E0000..U+E007F``) chars and rejects normalized key
      collisions fail-closed.
    - Guarantees ``auto_apply_allowed: false``, ``source_label: "agent_suggested"``,
      and zero ``confirmation_record`` anywhere in the payload.
    """
    if not isinstance(out_dir, (str, Path)) or not str(out_dir).strip():
        return {
            "ok": False,
            "code": "KDNA_PROPOSAL_OUT_DIR_REQUIRED",
            "error": "An explicit output directory (out_dir) is required to export a .proposal.json file.",
        }

    built = build_kdna_proposal_envelope(
        proposal_id=proposal_id,
        state_dir=state_dir,
        library=library,
        asset_path=asset_path,
        base_asset=base_asset,
        edited_fields=edited_fields,
        operations=operations,
        op=op,
        judgment_id=judgment_id,
        feedback_text=feedback_text,
        summary=summary,
        rationale=rationale,
        target_version=target_version,
        trace_id=trace_id,
        event_ids=event_ids,
        now=now,
    )
    if not built.get("ok"):
        return built

    envelope = built["proposal"]
    try:
        saved = _write_proposal_file_exclusively(out_dir, envelope, filename=filename)
    except _ProposalExportError as exc:
        return exc.as_dict()

    pid = _text(proposal_id)
    if pid:
        state_root = _resolve_state_dir(state_dir)
        with _STORE_LOCK:
            store = _load_proposals_file(state_root)
            changed = False
            for row in store.get("proposals", []):
                if isinstance(row, dict) and row.get("proposal_id") == pid:
                    row["last_exported_proposal"] = {
                        "schema": KDNA_PROPOSAL_SCHEMA,
                        "proposal_id": envelope["proposal_id"],
                        "file": saved["file"],
                        "sha256": saved["sha256"],
                        "mode": saved["mode"],
                        "exported_at": envelope["created_at"],
                    }
                    changed = True
                    break
            if changed:
                _save_proposals_file(state_root, store)

    return {
        "ok": True,
        "schema": KDNA_PROPOSAL_SCHEMA,
        "proposal_id": envelope["proposal_id"],
        "file": saved["file"],
        "bytes": saved["bytes"],
        "sha256": saved["sha256"],
        "mode": saved["mode"],
        "auto_apply_allowed": False,
        "persisted_to_kdna": False,
        "proposal": envelope,
    }


def _is_effective_attempt(attempt: Any, binding: dict[str, Any]) -> bool:
    if not isinstance(attempt, dict):
        return False
    if attempt.get("mode") != "selected":
        return False
    read = attempt.get("read")
    if isinstance(read, dict):
        status = _text(read.get("status"))
        if status and status != "ready":
            return False
    has_hash = bool(_text(attempt.get("prepared_block_sha256")) or _text(attempt.get("content_sha256")))
    if not has_hash:
        return False
    binding_read_status = _text((binding.get("read") or {}).get("status"))
    if binding_read_status and binding_read_status != "ready":
        return False
    return True


def list_tasks_using_asset(
    state_dir: str | Path,
    asset_id: str,
    asset_version: Optional[str] = None,
) -> dict[str, Any]:
    """Scan persisted task bindings for bidirectional asset -> task attribution.

    Accurately distinguishes:
    - ``exact_read_effective``: the task actually ran with a verified ``ready``
      exact-selection read of this asset version;
    - ``authorized_only``: the task carries a selection/authorization binding for
      this asset version without an effective exact-read execution attempt.
    """
    target_asset_id = _text(asset_id)
    if not target_asset_id:
        return {"ok": False, "code": "KDNA_ATTRIBUTION_ASSET_REQUIRED", "error": "asset_id is required"}
    target_version = _text(asset_version) or None

    tasks_path = _resolve_state_dir(state_dir) / "tasks.json"
    raw_tasks: list[dict[str, Any]] = []
    if tasks_path.is_file():
        try:
            loaded = json.loads(tasks_path.read_text(encoding="utf-8") or "{}")
            if isinstance(loaded, dict) and isinstance(loaded.get("tasks"), list):
                raw_tasks = [row for row in loaded["tasks"] if isinstance(row, dict)]
        except (OSError, ValueError, UnicodeDecodeError):
            raw_tasks = []

    matched: list[dict[str, Any]] = []
    for task in raw_tasks:
        # Never leak private assistant task attribution on the ordinary asset surface.
        if task.get("assistant_binding"):
            continue
        binding = task.get("judgment_binding")
        if not isinstance(binding, dict) or binding.get("mode") != "selected":
            continue
        selection = binding.get("selection") if isinstance(binding.get("selection"), dict) else {}
        asset = binding.get("asset") if isinstance(binding.get("asset"), dict) else {}
        bound_asset_id = _text(selection.get("asset_id")) or _text(asset.get("asset_id"))
        bound_version = _text(selection.get("asset_version")) or _text(asset.get("version"))
        if bound_asset_id != target_asset_id:
            continue
        if target_version is not None and bound_version != target_version:
            continue

        attempts = binding.get("attempts") if isinstance(binding.get("attempts"), list) else []
        effective_attempts = [att for att in attempts if _is_effective_attempt(att, binding)]
        failed_binding = _text(task.get("failure_kind")) == "kdna_binding_unavailable"
        is_effective = bool(effective_attempts) and not (failed_binding and not _text(task.get("result_text")))
        attribution_kind = ATTRIBUTION_EFFECTIVE if is_effective else ATTRIBUTION_AUTHORIZED_ONLY

        latest_attempt = effective_attempts[-1] if effective_attempts else (attempts[-1] if attempts else None)
        read_meta = binding.get("read") if isinstance(binding.get("read"), dict) else {}
        receipt = read_meta.get("receipt") if isinstance(read_meta.get("receipt"), dict) else {}
        hashes = binding.get("hashes") if isinstance(binding.get("hashes"), dict) else {}
        judgment_ids = [jid for jid in (selection.get("judgment_ids") or []) if isinstance(jid, str)]
        body_judgment_ids = [jid for jid in (read_meta.get("body_judgment_ids") or []) if isinstance(jid, str)]

        last_used_at = (
            _text((latest_attempt or {}).get("at"))
            or _text(task.get("finished_at"))
            or _text(task.get("started_at"))
            or _text(binding.get("created_at"))
            or _text(task.get("created_at"))
        )
        result_text = _text(task.get("result_text"))
        task_text = _text(task.get("text"))
        item = {
            "task_id": _text(task.get("task_id")),
            "text": task_text,
            "state": _text(task.get("state")) or "queued",
            "source": _text(task.get("source")) or "desktop",
            "asset_id": bound_asset_id,
            "asset_version": bound_version,
            "asset_title": _text(asset.get("title")),
            "asset_sha256": _text(asset.get("asset_sha256")) or _text(read_meta.get("asset_sha256")),
            "judgment_ids": judgment_ids,
            "body_judgment_ids": body_judgment_ids,
            "attribution_kind": attribution_kind,
            "effective": is_effective,
            "attempt_count": len(attempts),
            "effective_attempt_count": len(effective_attempts),
            "created_at": _text(task.get("created_at")),
            "started_at": _text(task.get("started_at")),
            "finished_at": _text(task.get("finished_at")),
            "last_used_at": last_used_at,
            "snapshot_id": (
                _text(((latest_attempt or {}).get("read") or {}).get("snapshot_id"))
                or _text(read_meta.get("snapshot_id"))
            ),
            "receipt_id": (
                _text(((latest_attempt or {}).get("read") or {}).get("receipt_id"))
                or _text(receipt.get("receipt_id"))
            ),
            "content_sha256": _text(hashes.get("content_sha256")),
            "prepared_block_sha256": _text(hashes.get("prepared_block_sha256")),
            "block_format": _text(hashes.get("format")) or "kdna-task-judgment/1",
            "block_bytes": hashes.get("bytes") if isinstance(hashes.get("bytes"), int) else 0,
            "result_preview": result_text[:240],
            "rerun_payload": {
                "text": task_text,
                "selection": {
                    "asset_id": bound_asset_id,
                    "asset_version": bound_version,
                    "judgment_ids": list(judgment_ids),
                },
                "baseline_task_id": _text(task.get("task_id")),
                "baseline_version": bound_version,
            },
        }
        matched.append(item)

    matched.sort(key=lambda row: (row["last_used_at"], row["created_at"], row["task_id"]), reverse=True)
    effective_tasks = [row for row in matched if row["effective"]]
    authorized_only_tasks = [row for row in matched if not row["effective"]]

    return {
        "ok": True,
        "asset_id": target_asset_id,
        "asset_version": target_version,
        "summary": {
            "total_tasks": len(matched),
            "effective_count": len(effective_tasks),
            "authorized_only_count": len(authorized_only_tasks),
            "versions": sorted({row["asset_version"] for row in matched if row["asset_version"]}),
        },
        "effective_tasks": effective_tasks,
        "authorized_only_tasks": authorized_only_tasks,
        "tasks": matched,
    }


__all__ = [
    "ATTRIBUTION_AUTHORIZED_ONLY",
    "ATTRIBUTION_EFFECTIVE",
    "KDNA_PROPOSAL_GENERATOR",
    "KDNA_PROPOSAL_SCHEMA",
    "KDNA_PROPOSAL_SOURCE_LABEL",
    "MAX_PROPOSAL_DEPTH",
    "MODE_CREATE_NEW",
    "MODE_REVISE_EXISTING",
    "PROPOSALS_FILENAME",
    "STATUS_CONFIRMED",
    "STATUS_DISCARDED",
    "STATUS_DRAFT_PROPOSAL",
    "TRIAGE_FIX_ONCE",
    "TRIAGE_ONE_TIME_EXCEPTION",
    "TRIAGE_OPTIONS",
    "TRIAGE_PERSIST_KDNA",
    "build_kdna_proposal_envelope",
    "confirm_judgment_proposal",
    "discard_judgment_proposal",
    "export_judgment_proposal",
    "extract_base_asset_readonly",
    "get_judgment_proposal",
    "handoff_proposal_to_studio",
    "list_judgment_proposals",
    "list_tasks_using_asset",
    "propose_judgment_from_feedback",
    "validate_kdna_proposal_envelope",
]
