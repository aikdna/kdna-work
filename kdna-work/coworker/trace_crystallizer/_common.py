"""Shared pure-text primitives, timestamp utilities, and authoring-note builders."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

DRAFT_FORMAT = "kdna.draft/1"
CODE_NON_TEXT_REJECTED = "KDNA_TRACE_NON_TEXT_REJECTED"
MAX_TRACE_TEXT_CHARS = 1800

_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_CONTROL_CHAR_RE = re.compile(r"[\u0000-\u001f\u007f-\u009f]")
_FORBIDDEN_MEDIA_TYPE_RE = re.compile(r"^(?:audio|video|image)/", re.IGNORECASE)
_EMBEDDED_BINARY_RE = re.compile(r"\bdata:[^;\s]+;base64,", re.IGNORECASE)
_LOCAL_ABS_PATH_RE = re.compile(r"(?:/[Uu]sers/[^/\s]+|/home/[^/\s]+|[A-Za-z]:\\[Uu]sers\\[^\\\s]+)")
_EXEC_HINT_RE = re.compile(
    r"(?:^|\s)#!\/|\$\([^)]+\)|(?:^|\s)(?:bash|sh|zsh|dash|powershell|pwsh|cmd)\s+(?:-c|\/c|-command)\b"
    r"|\|\s*(?:sh|bash|zsh|dash|python3?|node|perl|pwsh|powershell)\b|(?:&&|\|\|)\s*[a-z0-9_./-]+"
    r"|;\s*(?:rm|curl|wget|bash|sh|python3?|node|perl|nc|chmod|chown|sudo)\b|<script\b"
    r"|\b(?:eval|exec|execSync|spawnSync|Function)\s*\(|`[^`]*(?:\|\s*(?:sh|bash)|&&|\|\||;\s*rm\b|\b(?:curl|wget)\s+)[^`]*`",
    re.IGNORECASE,
)
_PLACEHOLDER_TEXT_RE = re.compile(
    r"^(?:todo\b.*|tbd\b.*|n\/?a|none|placeholder|fixme\b.*|xxx+|\.+|-+|待补充.*|待定.*|暂无.*|略)$",
    re.IGNORECASE,
)
_BINARY_FILE_EXTENSIONS = frozenset(
    ".png .jpg .jpeg .gif .webp .bmp .ico .icns .tiff .heic .mp4 .mov .avi .mkv .webm .m4v "
    ".mp3 .wav .m4a .aac .flac .ogg .pdf .zip .tar .gz .tgz .7z .rar .dmg .pkg "
    ".sqlite .db .wasm .so .dylib .dll .exe .bin .woff .woff2 .ttf .otf".split()
)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_valid_calendar_date(value: Any) -> bool:
    if not isinstance(value, str) or not _DATE_ONLY_RE.match(value):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _now_utc_iso(override: Optional[str] = None) -> str:
    if isinstance(override, str) and _ISO_UTC_RE.match(override.strip()) and _is_valid_calendar_date(override.strip()[:10]):
        try:
            datetime.fromisoformat(override.strip().replace("Z", "+00:00"))
            return override.strip()
        except ValueError:
            pass
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_ymd(now_iso: Optional[str] = None) -> str:
    return _now_utc_iso(now_iso)[:10]


def _coerce_utc_iso(raw: Optional[str], fallback: str) -> str:
    txt = _text(raw)
    if not txt:
        return fallback
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return fallback


def _is_core_identifier(value: Any) -> bool:
    return (
        isinstance(value, str) and bool(value.strip()) and not _CONTROL_CHAR_RE.search(value)
        and all(not (0xD800 <= ord(ch) <= 0xDFFF) for ch in value) and len(value.encode("utf-8")) <= 256
    )


def _slugify_id(raw: str, fallback: str = "trace-taste") -> str:
    low = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9._-]+", "-", _text(raw).lower())).strip(".-_")
    return (low if low and _SLUG_RE.match(low) else fallback)[:64]


def _sanitize_locator(raw: str, fallback: str = "local-trace") -> str:
    cleaned = _LOCAL_ABS_PATH_RE.sub("<workspace>", _text(raw)).replace("\\", "/")
    return re.sub(r"\s+", " ", cleaned).strip()[:240] or fallback


def _truncate_text(text: str, max_chars: int = MAX_TRACE_TEXT_CHARS) -> str:
    cleaned = _text(text)
    return cleaned if len(cleaned) <= max_chars else cleaned[: max_chars - 3].rstrip() + "..."


def _normalize_for_compare(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"\s+", " ", "".join(" " if unicodedata.category(c).startswith(("P", "S")) else c for c in s)).strip()


def _meaningful_char_count(text: str) -> int:
    return sum(1 for ch in str(text or "") if unicodedata.category(ch).startswith(("L", "N")))


def _check_pure_text_payload(*, text: str = "", media_type: str = "", path_hint: str = "") -> Optional[str]:
    """Enforce pure-text trace ingestion (zero video/audio/image binary payloads)."""
    mt = _text(media_type).lower()
    if mt and _FORBIDDEN_MEDIA_TYPE_RE.match(mt):
        return f"non-text media_type rejected: {mt}"
    ext = Path(path_hint).suffix.lower() if path_hint else ""
    if ext in _BINARY_FILE_EXTENSIONS:
        return f"binary/media file extension rejected: {ext}"
    if "\x00" in (text or ""):
        return "binary NUL byte detected in trace payload"
    if _EMBEDDED_BINARY_RE.search(text or ""):
        return "embedded base64 binary data URI rejected"
    return None


def _first_question_or_line(text: str, *, fallback: str) -> str:
    lines = (text or "").splitlines()
    for line in lines:
        if "?" in line or "？" in line:
            return _truncate_text(line.strip(), 220)
    return _truncate_text(_text(lines[0]) if lines else "", 220) or fallback


def _build_open_question_note(
    *,
    raw_id: str,
    question: str,
    state: str,
    recorded_at: str,
    scope_note: str = "",
    source_refs: Optional[list[str]] = None,
    context_note: str = "",
    declined_by: Any = None,
    declined_at: Optional[str] = None,
    decline_note: str = "",
    conflicting_source_refs: Optional[list[str]] = None,
    conflict_summary: str = "",
    related_judgment_ids: Optional[list[str]] = None,
) -> Optional[dict[str, Any]]:
    """Build a pure-text authoring note for an unresolved tension (never emitted as an extension)."""
    q = _truncate_text(question, MAX_TRACE_TEXT_CHARS)
    if not q or state not in ("open", "declined", "conflicted"):
        return None
    oq_id = raw_id if raw_id.startswith("oq:") else f"oq:{_slugify_id(raw_id, 'item')}"
    rec_ts = _coerce_utc_iso(recorded_at, _now_utc_iso())

    basis: dict[str, Any]
    if state == "open":
        basis = {"kind": "open"}
        if _text(context_note):
            basis["context_note"] = _truncate_text(context_note, 600)
        refs = list(dict.fromkeys(_text(r) for r in (source_refs or []) if _is_core_identifier(_text(r))))
        if refs:
            basis["source_refs"] = refs[:32]
    elif state == "declined":
        dec_by = declined_by if _is_core_identifier(declined_by) else "author"
        basis = {"kind": "declined", "declined_by": dec_by, "declined_at": _coerce_utc_iso(declined_at, rec_ts)}
        if _text(decline_note):
            basis["decline_note"] = _truncate_text(decline_note, 600)
    else:
        refs = list(dict.fromkeys(_text(r) for r in (conflicting_source_refs or []) if _is_core_identifier(_text(r))))
        if len(refs) < 2:
            return _build_open_question_note(
                raw_id=oq_id, question=q, state="open", recorded_at=rec_ts, scope_note=scope_note,
                source_refs=refs or source_refs, context_note=conflict_summary or context_note,
                related_judgment_ids=related_judgment_ids,
            )
        basis = {"kind": "conflicted", "conflicting_source_refs": refs[:32],
                 "conflict_summary": _truncate_text(conflict_summary or "Conflicting positions across cited traces.", 600)}

    item: dict[str, Any] = {"id": oq_id, "question": q, "state": state, "basis": basis, "recorded_at": rec_ts, "excluded_from_relationships": True}
    if _text(scope_note):
        item["scope_note"] = _truncate_text(scope_note, 400)
    if isinstance(related_judgment_ids, list):
        clean = list(dict.fromkeys(_text(r) for r in related_judgment_ids if _is_core_identifier(_text(r))))
        if clean:
            item["related_judgment_ids"] = clean[:32]
    return item


def _normalize_premise_note(raw: dict[str, Any], *, default_id: str, default_as_of: str) -> Optional[dict[str, Any]]:
    """Build a passive authoring note for an environmental premise (refuses executable hints)."""
    premise, verify_hint = _truncate_text(_text(raw.get("premise")), 600), _truncate_text(_text(raw.get("verify_hint")), 600)
    if not premise or not verify_hint or _EXEC_HINT_RE.search(verify_hint):
        return None
    as_of, stale = _text(raw.get("as_of")), _text(raw.get("stale_behavior")) or "yield_to_live_fact"
    pid = _text(raw.get("id")) or default_id
    out: dict[str, Any] = {
        "id": pid if pid.startswith("prem:") else f"prem:{_slugify_id(pid, 'item')}",
        "premise": premise, "as_of": as_of if _is_valid_calendar_date(as_of) else default_as_of,
        "verify_hint": verify_hint, "stale_behavior": stale if stale in ("yield_to_live_fact", "flag_and_ask") else "yield_to_live_fact",
    }
    if _text(raw.get("judgment_id")):
        out["judgment_id"] = _text(raw["judgment_id"])
    return out
