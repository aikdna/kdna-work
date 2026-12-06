"""Out-of-the-box in-process Office deliverable generator & reader (`office_document`).

Generates real, business-formatted `.docx`, `.xlsx`, `.pptx`, and `.pdf` deliverables
in-process (no LibreOffice, no external CLI, works identically inside frozen PyInstaller
sidecars where sandboxed `run_shell` does not inherit the bundled Python environment)
and safely reads Word document bodies and Excel sheets/formulas/values.

Security invariants (fail-closed):
- Strictly reuses `coworker.tools.files` multi-root workspace resolution (live roots).
- Enforces writable-root checks on all write actions (`create_*`).
- Rejects protected surfaces via `coworker.protected_paths.protected_reason`
  (`.git`, `.agents`, `.codex`, `.project-artifacts`, case variants, `gitdir:` pointers).
- Rejects path traversal, symlink escapes (ancestors and final component / `O_NOFOLLOW`),
  and disallowed / dangerous file extensions.
- Writes via same-directory temporary file + `fsync` + atomic `os.replace`.
- Post-write self-check: `.docx`/`.pptx`/`.xlsx` run `office_preview.extract_office_preview_file`
  and `.pdf` runs `pypdf.PdfReader` (opened with `O_NOFOLLOW`), returning a verified
  structural summary.
- `read_docx` uses `office_preview.extract_office_preview_file` to read the current file.
- `read_xlsx` gates the archive through the safe Office extractor before loading with `openpyxl`.
"""

from __future__ import annotations

import errno
import hashlib
import io
import math
import os
import re
import stat
import sys
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, Iterable, Optional
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as _xml_escape

from coworker.tools import schema as ai

from ..office_preview import (
    MAX_ARCHIVE_BYTES,
    OfficePreviewError,
    extract_office_preview_bytes,
    extract_office_preview_file,
)
from ..protected_paths import protected_reason
from .docx_inplace import DocxInPlaceConflict, replace_docx_in_place
from .docx_revision import DocxRevisionError, MAX_DOCX_REPLACEMENTS, revise_docx_bytes
from .files import _display_rooted, _resolve_rooted, _root_pairs

# ── Action & Extension Allowlists ───────────────────────────────────────────

_WRITE_ACTIONS: dict[str, str] = {
    "create_docx": ".docx",
    "create_xlsx": ".xlsx",
    "create_pptx": ".pptx",
    "create_pdf": ".pdf",
    "replace_docx_text": ".docx",
}
_READ_ACTIONS: dict[str, str] = {
    "read_docx": ".docx",
    "read_xlsx": ".xlsx",
    "read_pptx": ".pptx",
    "read_pdf": ".pdf",
}
SUPPORTED_ACTIONS: frozenset[str] = frozenset((*_WRITE_ACTIONS, *_READ_ACTIONS))

_MAX_READ_ROWS = 500
_DEFAULT_READ_ROWS = 200
_MAX_READ_COLS = 100
_DEFAULT_READ_COLS = 40
_MAX_READ_SLIDES = 120
_MAX_READ_PDF_PAGES = 200
_MAX_READ_PDF_CHARS = 250_000
_EXCEL_BAD_SHEET_CHARS_RE = re.compile(r"[:\\/?*\[\]]")
_XML_ILLEGAL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_EXCEL_CELL_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})$")
_EXCEL_MAX_COLS = 16_384
_EXCEL_MAX_ROWS = 1_048_576
_UNSAFE_EXCEL_FUNC_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_.$])|(?:_xl(?:fn|ws|udf)\.)+)"
    r"(WEBSERVICE|RTD|CALL|EXEC|REGISTER\.ID|IMPORTXML|IMPORTDATA|IMPORTFEED|IMPORTHTML|IMPORTRANGE|FILTERXML)"
    r"\s*\(",
    re.IGNORECASE,
)
_NON_EQ_UNSAFE_EXCEL_FUNC_RE = re.compile(
    r"(?:^[+\-@]|[+\-*/^=,(])\s*(?:_xl(?:fn|ws|udf)\.)*(CALL|EXEC)\s*\("
    r"|(?:(?<![A-Za-z0-9_.$])|(?:_xl(?:fn|ws|udf)\.)+)"
    r"(WEBSERVICE|RTD|REGISTER\.ID|IMPORTXML|IMPORTDATA|IMPORTFEED|IMPORTHTML|IMPORTRANGE|FILTERXML)\s*\(",
    re.IGNORECASE,
)
_EXCEL_HYPERLINK_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_.$])|(?:_xl(?:fn|ws|udf)\.)+)HYPERLINK\s*\(",
    re.IGNORECASE,
)
_SAFE_HYPERLINK_HTTP_RE = re.compile(r"^https?://[A-Za-z0-9\[\]._-]+", re.IGNORECASE)
_DDE_NON_EQ_PIPE_RE = re.compile(r"[^\s|]\|[^|]*!|\|[^|]*!(?:'[^']*'|[A-Za-z0-9_$])")
_DDE_KNOWN_SERVER_RE = re.compile(
    r"\b(?:cmd|powershell|pwsh|msexcel|winword|wscript|cscript|mshta|sh|bash)\s*\|.*!",
    re.IGNORECASE,
)
_RATIO_LABEL_RE = re.compile(
    r"(率|占比|比重|比例|增幅|跌幅|增速|%|percent|ratio|margin|ndr|nrr|grr|rate|roe|roa|cagr|yoy|qoq|mom)",
    re.IGNORECASE,
)
_NUMERIC_CELL_TEXT_RE = re.compile(
    r"^[+-]?\s*(?:[¥$€£]\s*)?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*(?:[%‰]|万|亿|元|万元|亿元)?$"
)
_PDF_NO_LINE_START = frozenset("，。、；：！？）》】」』”’·…—～.,;:!?)]}%‰℃℉°")
_PDF_NO_LINE_END = frozenset("（《【「『“‘([{$¥€£")

# ── Cohesive Business Theme Tokens ──────────────────────────────────────────

_COLOR_PRIMARY_HEX = "1E3A8A"      # Deep business navy
_COLOR_ACCENT_HEX = "2563EB"       # Clean cobalt accent
_COLOR_INK_HEX = "1E293B"          # Slate 800 body text
_COLOR_MUTED_HEX = "64748B"        # Slate 500 captions/subtitles
_COLOR_ZEBRA_HEX = "F8FAFC"        # Subtle table alternating fill
_COLOR_CALLOUT_HEX = "EFF6FF"      # Soft blue callout / summary fill
_COLOR_BORDER_HEX = "CBD5E1"       # Subtle light border
_COLOR_WHITE_HEX = "FFFFFF"

_PPTX_THEMES: dict[str, dict[str, tuple[int, int, int]]] = {
    "navy": {
        "primary": (30, 58, 138),
        "accent": (37, 99, 235),
        "ink": (30, 41, 59),
        "muted": (100, 116, 139),
        "surface": (248, 250, 252),
        "tint": (239, 246, 255),
        "border": (203, 213, 225),
    },
    "slate": {
        "primary": (15, 23, 42),
        "accent": (71, 85, 105),
        "ink": (30, 41, 59),
        "muted": (100, 116, 139),
        "surface": (248, 250, 252),
        "tint": (241, 245, 249),
        "border": (203, 213, 225),
    },
    "teal": {
        "primary": (15, 118, 110),
        "accent": (13, 148, 136),
        "ink": (30, 41, 59),
        "muted": (100, 116, 139),
        "surface": (240, 253, 250),
        "tint": (204, 251, 241),
        "border": (203, 213, 225),
    },
}

# Cross-platform system TrueType/TTC CJK font candidates for ReportLab PDF generation.
# Pairs are (regular_path, optional_bold_path, font_tag).
SYSTEM_CJK_PDF_FONTS: tuple[tuple[str, Optional[str], str], ...] = (
    # macOS PingFang / STHeiti / Songti / Arial Unicode
    ("/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/PingFang.ttc", "KDNAPingFang"),
    ("/System/Library/Fonts/STHeiti Light.ttc", "/System/Library/Fonts/STHeiti Medium.ttc", "KDNASTHeiti"),
    ("/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/STHeiti Medium.ttc", "KDNASTHeitiMed"),
    ("/System/Library/Fonts/Supplemental/Songti.ttc", "/System/Library/Fonts/Supplemental/Songti.ttc", "KDNASongti"),
    ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", None, "KDNAArialUnicode"),
    # Linux Noto / WenQuanYi / Droid / AR PL UMing
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc", "KDNANotoCJK"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "KDNANotoCJKOTF"),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc", "KDNANotoCJKDir"),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", None, "KDNAWqyZenHei"),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", None, "KDNAWqyMicroHei"),
    ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", None, "KDNADroidCJK"),
    ("/usr/share/fonts/truetype/arphic/uming.ttc", None, "KDNAUMing"),
    # Windows Microsoft YaHei / SimHei / SimSun
    (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", "KDNAMsYaHei"),
    (r"C:\Windows\Fonts\simhei.ttf", None, "KDNASimHei"),
    (r"C:\Windows\Fonts\simsun.ttc", None, "KDNASimSun"),
)

_REGISTERED_PDF_FONTS: dict[str, tuple[str, str, bool]] = {}


def _default_cjk_font_name() -> str:
    if sys.platform == "darwin":
        return "PingFang SC"
    if sys.platform == "win32":
        return "Microsoft YaHei"
    return "Noto Sans CJK SC"


def _display_width(text: str) -> int:
    """Estimate terminal/Excel visual column width accounting for full-width CJK glyphs."""
    width = 0
    for ch in text:
        if unicodedata.east_asian_width(ch) in {"W", "F"}:
            width += 2
        else:
            width += 1
    return width


def _sanitize_xml_text(text: str) -> str:
    """Strip XML 1.0 illegal control characters (\\x00-\\x08, \\x0b, \\x0c, \\x0e-\\x1f)."""
    return _XML_ILLEGAL_CTRL_RE.sub("", text)


def _safe_int(val: Any) -> Optional[int]:
    """Parse an integer safely without crashing on non-numeric strings, bools, or containers."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if math.isfinite(val) and val.is_integer():
            return int(val)
        return None
    if isinstance(val, str):
        cleaned = _sanitize_xml_text(val).strip()
        if cleaned and re.fullmatch(r"[+-]?\d+", cleaned):
            try:
                return int(cleaned)
            except ValueError:
                return None
    return None


def _safe_positive_float(
    val: Any,
    *,
    default: float,
    min_val: float = 1.0,
    max_val: float = 60.0,
) -> tuple[float, bool]:
    """Parse a positive finite float safely; returns `(value, fell_back)`."""
    if val is None:
        return default, False
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        return default, True
    try:
        raw = _sanitize_xml_text(val).strip() if isinstance(val, str) else val
        parsed = float(raw)
    except (TypeError, ValueError):
        return default, True
    if not math.isfinite(parsed) or parsed <= 0:
        return default, True
    return max(min_val, min(parsed, max_val)), False


# ── Security & Atomic I/O Helpers ───────────────────────────────────────────


class _OfficeSecurityError(PermissionError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _OfficeValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _contains_escaping_symlink(
    candidate: Path,
    allowed_roots: tuple[Path, ...],
    *,
    forbid_final_symlink: bool = True,
) -> Optional[str]:
    """Inspect `candidate` and components inside workspace roots for symlink escapes.

    OS-level symlinks *above* a workspace root (for example `/var -> /private/var` or
    `/tmp -> /private/tmp` on macOS) are allowed when they lead into an allowed root.
    Any symlink encountered *at or inside* an allowed root that escapes `allowed_roots`,
    as well as any final-component symlink when `forbid_final_symlink=True`, is rejected.
    """
    try:
        if forbid_final_symlink and candidate.is_symlink():
            return "Symbolic link at target path is not allowed."
        current = candidate
        chain: list[Path] = []
        while True:
            chain.append(current)
            parent = current.parent
            if parent == current:
                break
            current = parent

        entered_root = False
        for node in reversed(chain):
            if entered_root:
                if node.is_symlink():
                    target = node.resolve(strict=False)
                    if not any(target.is_relative_to(root) for root in allowed_roots):
                        return "Symbolic link escapes the allowed workspace roots."
            else:
                resolved_node = node.resolve(strict=False)
                if any(resolved_node.is_relative_to(root) for root in allowed_roots):
                    entered_root = True
                    if node.is_symlink():
                        if not any(resolved_node.is_relative_to(root) for root in allowed_roots):
                            return "Symbolic link escapes the allowed workspace roots."
    except OSError as exc:
        return f"Unable to inspect symbolic links on path: {exc}"
    return None


def _match_root(resolved: Path, pairs: list[tuple[Path, bool]]) -> Optional[tuple[Path, bool]]:
    """Return the most specific `(root, writable)` pair containing `resolved`, or None."""
    best: Optional[tuple[Path, bool]] = None
    for root, writable in pairs:
        if resolved.is_relative_to(root):
            if best is None or len(root.parts) > len(best[0].parts):
                best = (root, writable)
    return best


def _resolve_office_target(
    roots_source: Optional[Iterable[Any]],
    raw_path: str,
    *,
    expected_ext: str,
    require_writable: bool,
) -> tuple[Path, Path, str]:
    """Validate and resolve a workspace Office path.

    Returns ``(resolved_target, matched_root, display_path)`` or raises
    ``_OfficeSecurityError`` / ``ValueError``.
    """
    cleaned = str(raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("A valid non-empty file path without NUL bytes is required.")

    pairs = _root_pairs(roots_source)
    if not pairs:
        raise _OfficeSecurityError("workspace_unavailable", "No workspace root is available.")

    # Fail closed on extension before touching the filesystem.
    raw_obj = Path(cleaned).expanduser()
    raw_suffix = raw_obj.suffix.lower()
    if raw_suffix != expected_ext:
        raise _OfficeSecurityError(
            "disallowed_extension",
            f"Path {cleaned!r} must end with {expected_ext!r} for this action (got {raw_suffix or 'none'!r}).",
        )

    primary = pairs[0][0]
    allowed_roots = tuple(r for r, _ in pairs)
    writable_roots = tuple(r for r, w in pairs if w)
    candidate = raw_obj if raw_obj.is_absolute() else (primary / raw_obj)

    sym_err = _contains_escaping_symlink(
        candidate,
        writable_roots if require_writable else allowed_roots,
        forbid_final_symlink=True,
    )
    if sym_err is not None:
        raise _OfficeSecurityError("symlink_escape", sym_err)

    try:
        resolved = _resolve_rooted(pairs, cleaned)
    except PermissionError as exc:
        raise _OfficeSecurityError(
            "path_escapes_workspace",
            f"Path escapes allowed workspace roots: {cleaned}",
        ) from exc

    if resolved.suffix.lower() != expected_ext:
        raise _OfficeSecurityError(
            "disallowed_extension",
            f"Resolved path must end with {expected_ext!r}.",
        )

    matched = _match_root(resolved, pairs)
    if matched is None:
        raise _OfficeSecurityError(
            "path_escapes_workspace",
            f"Path escapes allowed workspace roots: {cleaned}",
        )
    matched_root, is_writable = matched
    if require_writable and not is_writable:
        raise _OfficeSecurityError(
            "read_only_root",
            f"Target root is read-only and cannot be written: {cleaned}",
        )

    if require_writable:
        for probe in (resolved, candidate):
            prot = protected_reason(probe, roots=allowed_roots)
            if prot is not None:
                raise _OfficeSecurityError("protected_path", prot)
        if resolved.exists() and resolved.is_dir():
            raise ValueError(f"Target path is a directory: {cleaned}")

    return resolved, matched_root, _display_rooted(resolved, primary)


def _atomic_write_bytes(
    target: Path, payload: bytes, *, matched_root: Path, allowed_roots: tuple[Path, ...], new_only: bool = False,
) -> None:
    """Stage and flush complete bytes before an atomic publication."""
    target.parent.mkdir(parents=True, exist_ok=True)
    resolved_parent = target.parent.resolve(strict=True)
    if not resolved_parent.is_relative_to(matched_root):
        raise _OfficeSecurityError(
            "path_escapes_workspace",
            "Parent directory resolved outside the authorized writable root.",
        )
    prot = protected_reason(resolved_parent / target.name, roots=allowed_roots)
    if prot is not None:
        raise _OfficeSecurityError("protected_path", prot)

    tmp_path: Optional[Path] = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(resolved_parent),
            prefix=f".{target.stem}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            raise

        # Final TOCTOU check immediately before atomic replacement.
        if target.is_symlink():
            raise _OfficeSecurityError("symlink_escape", "Refusing to replace a symbolic link.")
        if new_only:
            try:
                os.link(tmp_path, target)
            except FileExistsError as exc:
                raise _OfficeValidationError("destination_exists", "Choose a new path for the revised Word copy.") from exc
        else:
            os.replace(str(tmp_path), str(target))
            tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _read_regular_file_nofollow(target: Path, *, max_bytes: Optional[int] = None) -> bytes:
    """Open `target` with `O_NOFOLLOW`, verify it is a regular file, and read its bytes."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(target), flags)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"File not found: {target.name}") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise _OfficeSecurityError("symlink_escape", "Symbolic link at target path is not allowed.") from exc
        raise
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Target path must be a regular file.")
        if max_bytes is not None:
            if st.st_size > max_bytes:
                raise OfficePreviewError(
                    "archive_too_large",
                    f"File exceeds the {max_bytes // (1024 * 1024)} MB safety size limit.",
                    status_code=413,
                )
            data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise OfficePreviewError(
                    "archive_too_large",
                    f"File exceeds the {max_bytes // (1024 * 1024)} MB safety size limit.",
                    status_code=413,
                )
            return data
        return handle.read()


def _build_docx_revision(
    roots: Optional[Iterable[Any]], spec: dict[str, Any], target: Path,
) -> tuple[bytes, int, str | None]:
    source_path = spec.get("source_path")
    source_sha256 = spec.get("source_sha256")
    if (set(spec) - {"source_path", "source_sha256", "replacements"}
            or not isinstance(source_path, str) or not source_path.strip()
            or (source_sha256 is not None
                and (not isinstance(source_sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", source_sha256)))):
        raise _OfficeValidationError(
            "docx_edit_spec_invalid", "Provide a current Word source path, replacements, and an optional SHA-256.",
        )
    source, _, _ = _resolve_office_target(roots, source_path, expected_ext=".docx", require_writable=False)
    in_place = source == target
    if in_place and source_sha256 is None:
        raise _OfficeValidationError(
            "docx_source_sha256_required", "Read the current Word file and provide its SHA-256 to edit it in place.",
        )
    if not in_place and target.exists():
        raise _OfficeValidationError("destination_exists", "Choose a new path for the revised Word copy.")
    try:
        raw = _read_regular_file_nofollow(source, max_bytes=MAX_ARCHIVE_BYTES)
    except FileNotFoundError as exc:
        raise _OfficeValidationError("file_not_found", "The source Word file was not found.") from exc
    if source_sha256 is not None and hashlib.sha256(raw).hexdigest() != source_sha256.lower():
        raise _OfficeValidationError("docx_source_changed", "The current Word file does not match the expected SHA-256.")
    payload, replacements = revise_docx_bytes(raw, filename=source.name, replacements=spec.get("replacements"))
    return payload, replacements, source_sha256.lower() if in_place else None


# ── Shared Block Normalization (DOCX & PDF) ─────────────────────────────────


def _normalize_callout_block(callout: Any) -> Optional[dict[str, Any]]:
    """Normalize a callout value (`str` or `{title, text}`) into a canonical callout block."""
    if isinstance(callout, str):
        cleaned = _sanitize_xml_text(callout).strip()
        if cleaned:
            return {"type": "callout", "text": cleaned}
    if isinstance(callout, dict):
        c_title = _sanitize_xml_text(
            str(callout.get("title") or callout.get("heading") or callout.get("label") or "")
        ).strip()
        c_text = _sanitize_xml_text(
            str(callout.get("text") or callout.get("body") or callout.get("content") or "")
        ).strip()
        if c_title or c_text:
            blk: dict[str, Any] = {"type": "callout"}
            if c_title:
                blk["title"] = c_title
            if c_text:
                blk["text"] = c_text
            return blk
    return None


def _normalize_doc_blocks(
    spec: dict[str, Any],
    *,
    default_title: str = "",
    default_subtitle: str = "",
) -> tuple[str, str, list[dict[str, Any]]]:
    """Normalize flexible `spec` shapes (`blocks` / `sections` / top-level fields) into blocks."""
    title = _sanitize_xml_text(str(spec.get("title") or default_title or "")).strip()
    subtitle = _sanitize_xml_text(str(spec.get("subtitle") or default_subtitle or "")).strip()
    blocks: list[dict[str, Any]] = []

    raw_blocks = spec.get("blocks")
    if isinstance(raw_blocks, list):
        for item in raw_blocks:
            if isinstance(item, str):
                text = _sanitize_xml_text(item).strip()
                if text:
                    blocks.append({"type": "paragraph", "text": text})
            elif isinstance(item, dict):
                blocks.append(item)

    raw_sections = spec.get("sections")
    if isinstance(raw_sections, list):
        for sec in raw_sections:
            if not isinstance(sec, dict):
                continue
            heading = _sanitize_xml_text(str(sec.get("heading") or sec.get("title") or "")).strip()
            level = _safe_int(sec.get("level")) or 1
            if heading:
                blocks.append({"type": "heading", "level": max(1, min(level, 4)), "text": heading})
            body = sec.get("body") or sec.get("text") or sec.get("content")
            if isinstance(body, str):
                body_clean = _sanitize_xml_text(body).strip()
                if body_clean:
                    for para in body_clean.splitlines():
                        if para.strip():
                            blocks.append({"type": "paragraph", "text": para.strip()})
            paragraphs = sec.get("paragraphs")
            if isinstance(paragraphs, list):
                for p in paragraphs:
                    txt = _sanitize_xml_text(str(p)).strip()
                    if txt:
                        blocks.append({"type": "paragraph", "text": txt})
            bullets = sec.get("bullets") or sec.get("items") or sec.get("points")
            if isinstance(bullets, list) and bullets:
                clean_bullets = [_sanitize_xml_text(str(b)).strip() for b in bullets]
                clean_bullets = [b for b in clean_bullets if b]
                if clean_bullets:
                    blocks.append({"type": "bullets", "items": clean_bullets})
            numbered = sec.get("numbered") or sec.get("ordered")
            if isinstance(numbered, list) and numbered:
                clean_num = [_sanitize_xml_text(str(b)).strip() for b in numbered]
                clean_num = [b for b in clean_num if b]
                if clean_num:
                    blocks.append({"type": "numbered", "items": clean_num})
            callout_blk = _normalize_callout_block(sec.get("callout"))
            if callout_blk is not None:
                blocks.append(callout_blk)
            table = sec.get("table")
            if isinstance(table, dict):
                blocks.append({"type": "table", **table})
            elif isinstance(table, list) and table:
                blocks.append({"type": "table", "rows": table})
            sec_tables = sec.get("tables")
            if isinstance(sec_tables, list):
                for tbl in sec_tables:
                    if isinstance(tbl, dict):
                        blocks.append({"type": "table", **tbl})
                    elif isinstance(tbl, list) and tbl:
                        blocks.append({"type": "table", "rows": tbl})
            if isinstance(sec.get("blocks"), list):
                for sub in sec["blocks"]:
                    if isinstance(sub, str):
                        sub_txt = _sanitize_xml_text(sub).strip()
                        if sub_txt:
                            blocks.append({"type": "paragraph", "text": sub_txt})
                    elif isinstance(sub, dict):
                        blocks.append(sub)

    # Top-level convenience shorthands when neither blocks nor sections supplied them.
    if isinstance(spec.get("paragraphs"), list):
        for p in spec["paragraphs"]:
            txt = _sanitize_xml_text(str(p)).strip()
            if txt:
                blocks.append({"type": "paragraph", "text": txt})
    top_bullets = spec.get("bullets") or spec.get("items")
    if isinstance(top_bullets, list) and top_bullets:
        clean_top_b = [_sanitize_xml_text(str(b)).strip() for b in top_bullets]
        clean_top_b = [b for b in clean_top_b if b]
        if clean_top_b:
            blocks.append({"type": "bullets", "items": clean_top_b})
    top_callout = _normalize_callout_block(spec.get("callout"))
    if top_callout is not None:
        blocks.append(top_callout)
    if isinstance(spec.get("table"), dict):
        blocks.append({"type": "table", **spec["table"]})
    if isinstance(spec.get("tables"), list):
        for tbl in spec["tables"]:
            if isinstance(tbl, dict):
                blocks.append({"type": "table", **tbl})
            elif isinstance(tbl, list) and tbl:
                blocks.append({"type": "table", "rows": tbl})
    top_text = spec.get("content") or spec.get("text")
    if not blocks and isinstance(top_text, str):
        top_clean = _sanitize_xml_text(top_text).strip()
        if top_clean:
            for line in top_clean.splitlines():
                if line.strip():
                    blocks.append({"type": "paragraph", "text": line.strip()})

    return title, subtitle, blocks


def _extract_table_rows(block: dict[str, Any]) -> tuple[list[str], list[list[str]]]:
    """Return `(headers, data_rows)` from a table block dict (XML-control-char sanitized)."""
    raw_headers = block.get("headers") or block.get("columns")
    raw_header_strs = [str(h) for h in raw_headers] if isinstance(raw_headers, list) else []
    headers = [_sanitize_xml_text(h) for h in raw_header_strs]
    raw_rows = block.get("rows") or block.get("data") or []
    rows: list[list[str]] = []
    if isinstance(raw_rows, list):
        for row in raw_rows:
            if isinstance(row, (list, tuple)):
                rows.append(["" if c is None else _sanitize_xml_text(str(c)) for c in row])
            elif isinstance(row, dict) and raw_header_strs:
                rows.append(
                    [
                        ""
                        if (val := row.get(rh, row.get(sh))) is None
                        else _sanitize_xml_text(str(val))
                        for rh, sh in zip(raw_header_strs, headers)
                    ]
                )
    if not headers and rows:
        headers, rows = rows[0], rows[1:]
    return headers, rows


# ── DOCX Builder ────────────────────────────────────────────────────────────


def _docx_set_run_font(run: Any, *, font_name: str, cjk_font: str, size_pt: Optional[float] = None, bold: Optional[bool] = None, color_hex: Optional[str] = None) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    run.font.name = font_name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), font_name)
    rfonts.set(qn("w:hAnsi"), font_name)
    rfonts.set(qn("w:eastAsia"), cjk_font)
    rfonts.set(qn("w:cs"), cjk_font)
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if bold is not None:
        run.bold = bold
    if color_hex:
        run.font.color.rgb = RGBColor.from_string(color_hex)


def _docx_shade_cell(cell: Any, fill_hex: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _docx_set_table_borders(table: Any, color_hex: str = _COLOR_BORDER_HEX) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "bottom", "insideH"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color_hex)
        borders.append(el)
    for side in ("left", "right", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "none")
        borders.append(el)
    tbl_pr.append(borders)


def _docx_set_cell_margins(cell: Any, top: int = 90, bottom: int = 90, left: int = 120, right: int = 120) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _build_docx_bytes(spec: dict[str, Any], *, title: str = "", subtitle: str = "") -> bytes:
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    doc_title, doc_subtitle, blocks = _normalize_doc_blocks(
        spec, default_title=title, default_subtitle=subtitle
    )
    doc_title = _sanitize_xml_text(doc_title)
    doc_subtitle = _sanitize_xml_text(doc_subtitle)
    cjk_font = _sanitize_xml_text(str(spec.get("cjk_font") or _default_cjk_font_name())).strip() or _default_cjk_font_name()
    latin_font = _sanitize_xml_text(str(spec.get("font") or cjk_font)).strip() or cjk_font

    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.9)
        section.bottom_margin = Inches(0.9)
        section.left_margin = Inches(0.95)
        section.right_margin = Inches(0.95)

    # Configure Normal style for seamless CJK rendering.
    normal = doc.styles["Normal"]
    normal.font.name = latin_font
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = RGBColor.from_string(_COLOR_INK_HEX)
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), cjk_font if "eastAsia" in attr or "cs" in attr else latin_font)

    author = _sanitize_xml_text(str(spec.get("author") or "")).strip()
    if author:
        doc.core_properties.author = author
    if doc_title:
        doc.core_properties.title = doc_title

    header_text = _sanitize_xml_text(str(spec.get("header") or "")).strip()
    if header_text:
        hp = doc.sections[0].header.paragraphs[0]
        hr = hp.add_run(header_text)
        _docx_set_run_font(hr, font_name=latin_font, cjk_font=cjk_font, size_pt=8.5, color_hex=_COLOR_MUTED_HEX)

    footer_text = _sanitize_xml_text(str(spec.get("footer") or "")).strip()
    if footer_text:
        fp = doc.sections[0].footer.paragraphs[0]
        fr = fp.add_run(footer_text)
        _docx_set_run_font(fr, font_name=latin_font, cjk_font=cjk_font, size_pt=8.5, color_hex=_COLOR_MUTED_HEX)

    # Title banner block
    if doc_title:
        tp = doc.add_paragraph(style="Title")
        tp.paragraph_format.space_before = Pt(0)
        tp.paragraph_format.space_after = Pt(4 if doc_subtitle else 10)
        tr = tp.add_run(doc_title)
        _docx_set_run_font(tr, font_name=latin_font, cjk_font=cjk_font, size_pt=22, bold=True, color_hex=_COLOR_PRIMARY_HEX)

    if doc_subtitle:
        sp = doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(0)
        sp.paragraph_format.space_after = Pt(12)
        sr = sp.add_run(doc_subtitle)
        _docx_set_run_font(sr, font_name=latin_font, cjk_font=cjk_font, size_pt=11, color_hex=_COLOR_MUTED_HEX)

    if doc_title or doc_subtitle:
        # Thin accent horizontal divider under title block.
        rule_p = doc.add_paragraph()
        rule_p.paragraph_format.space_before = Pt(0)
        rule_p.paragraph_format.space_after = Pt(10)
        ppr = rule_p._p.get_or_add_pPr()
        p_bdr = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "12")
        bottom.set(qn("w:space"), "2")
        bottom.set(qn("w:color"), _COLOR_ACCENT_HEX)
        p_bdr.append(bottom)
        ppr.append(p_bdr)

    heading_sizes = {1: 15.5, 2: 13.0, 3: 11.5, 4: 10.5}

    for blk in blocks:
        btype = _sanitize_xml_text(str(blk.get("type") or "paragraph")).strip().lower()
        if btype == "heading":
            text = _sanitize_xml_text(str(blk.get("text") or "")).strip()
            if not text:
                continue
            lvl = max(1, min(_safe_int(blk.get("level")) or 1, 4))
            hp = doc.add_heading("", level=lvl)
            hp.paragraph_format.space_before = Pt(14 if lvl == 1 else 10)
            hp.paragraph_format.space_after = Pt(4)
            run = hp.add_run(text)
            _docx_set_run_font(
                run,
                font_name=latin_font,
                cjk_font=cjk_font,
                size_pt=heading_sizes.get(lvl, 11.5),
                bold=True,
                color_hex=_COLOR_PRIMARY_HEX if lvl <= 2 else _COLOR_INK_HEX,
            )
        elif btype in {"bullets", "list", "bullet_list"}:
            items = blk.get("items") or blk.get("bullets") or []
            for item in items:
                txt = _sanitize_xml_text(str(item)).strip()
                if not txt:
                    continue
                p = doc.add_paragraph(style="List Bullet")
                p.paragraph_format.space_before = Pt(1.5)
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.25
                run = p.add_run(txt)
                _docx_set_run_font(run, font_name=latin_font, cjk_font=cjk_font, size_pt=10.5, color_hex=_COLOR_INK_HEX)
        elif btype in {"numbered", "ordered", "numbered_list"}:
            items = blk.get("items") or []
            for item in items:
                txt = _sanitize_xml_text(str(item)).strip()
                if not txt:
                    continue
                p = doc.add_paragraph(style="List Number")
                p.paragraph_format.space_before = Pt(1.5)
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.25
                run = p.add_run(txt)
                _docx_set_run_font(run, font_name=latin_font, cjk_font=cjk_font, size_pt=10.5, color_hex=_COLOR_INK_HEX)
        elif btype == "callout":
            c_title = _sanitize_xml_text(str(blk.get("title") or blk.get("heading") or blk.get("label") or "")).strip()
            txt = _sanitize_xml_text(str(blk.get("text") or blk.get("body") or blk.get("content") or "")).strip()
            if not c_title and not txt:
                continue
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(8)
            p.paragraph_format.left_indent = Inches(0.18)
            p.paragraph_format.line_spacing = 1.25
            ppr = p._p.get_or_add_pPr()
            shd = OxmlElement("w:shd")
            shd.set(qn("w:val"), "clear")
            shd.set(qn("w:fill"), _COLOR_CALLOUT_HEX)
            ppr.append(shd)
            p_bdr = OxmlElement("w:pBdr")
            left_bdr = OxmlElement("w:left")
            left_bdr.set(qn("w:val"), "single")
            left_bdr.set(qn("w:sz"), "18")
            left_bdr.set(qn("w:space"), "8")
            left_bdr.set(qn("w:color"), _COLOR_ACCENT_HEX)
            p_bdr.append(left_bdr)
            ppr.append(p_bdr)
            if c_title:
                title_run = p.add_run(c_title)
                _docx_set_run_font(
                    title_run,
                    font_name=latin_font,
                    cjk_font=cjk_font,
                    size_pt=10.5,
                    bold=True,
                    color_hex=_COLOR_PRIMARY_HEX,
                )
                if txt:
                    title_run.add_break()
            if txt:
                run = p.add_run(txt)
                _docx_set_run_font(run, font_name=latin_font, cjk_font=cjk_font, size_pt=10.0, color_hex=_COLOR_INK_HEX)
        elif btype == "table":
            headers, rows = _extract_table_rows(blk)
            col_count = max(len(headers), max((len(r) for r in rows), default=0))
            if col_count == 0:
                continue
            tbl_caption = _sanitize_xml_text(str(blk.get("title") or blk.get("caption") or "")).strip()
            if tbl_caption:
                cap_p = doc.add_paragraph()
                cap_p.paragraph_format.space_before = Pt(6)
                cap_p.paragraph_format.space_after = Pt(3)
                cap_p.paragraph_format.keep_with_next = True
                cap_r = cap_p.add_run(tbl_caption)
                _docx_set_run_font(
                    cap_r,
                    font_name=latin_font,
                    cjk_font=cjk_font,
                    size_pt=9.8,
                    bold=True,
                    color_hex=_COLOR_PRIMARY_HEX,
                )
            table = doc.add_table(rows=0, cols=col_count)
            table.autofit = True
            _docx_set_table_borders(table)
            if headers:
                hdr_row = table.add_row()
                for c_idx in range(col_count):
                    cell = hdr_row.cells[c_idx]
                    _docx_shade_cell(cell, _COLOR_PRIMARY_HEX)
                    _docx_set_cell_margins(cell)
                    cp = cell.paragraphs[0]
                    cp.paragraph_format.space_before = Pt(1)
                    cp.paragraph_format.space_after = Pt(1)
                    val = _sanitize_xml_text(headers[c_idx]) if c_idx < len(headers) else ""
                    r = cp.add_run(val)
                    _docx_set_run_font(r, font_name=latin_font, cjk_font=cjk_font, size_pt=9.5, bold=True, color_hex=_COLOR_WHITE_HEX)
            for r_idx, row in enumerate(rows):
                trow = table.add_row()
                zebra = r_idx % 2 == 1
                for c_idx in range(col_count):
                    cell = trow.cells[c_idx]
                    if zebra:
                        _docx_shade_cell(cell, _COLOR_ZEBRA_HEX)
                    _docx_set_cell_margins(cell)
                    cp = cell.paragraphs[0]
                    cp.paragraph_format.space_before = Pt(1)
                    cp.paragraph_format.space_after = Pt(1)
                    val = _sanitize_xml_text(row[c_idx]) if c_idx < len(row) else ""
                    r = cp.add_run(val)
                    _docx_set_run_font(r, font_name=latin_font, cjk_font=cjk_font, size_pt=9.5, color_hex=_COLOR_INK_HEX)
            spacer = doc.add_paragraph()
            spacer.paragraph_format.space_before = Pt(0)
            spacer.paragraph_format.space_after = Pt(4)
        elif btype == "page_break":
            doc.add_page_break()
        else:
            txt = _sanitize_xml_text(str(blk.get("text") or blk.get("content") or "")).strip()
            if not txt:
                continue
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.line_spacing = 1.3
            run = p.add_run(txt)
            _docx_set_run_font(
                run,
                font_name=latin_font,
                cjk_font=cjk_font,
                size_pt=10.5,
                bold=bool(blk.get("bold", False)),
                color_hex=_COLOR_INK_HEX,
            )

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ── XLSX Builder ────────────────────────────────────────────────────────────


_sanitize_xlsx_text = _sanitize_xml_text


def _mask_excel_quotes(expr: str) -> str:
    """Mask interiors of properly-closed Excel `"..."` and `'...'` literals with spaces.

    Preserves 1:1 character offsets; unclosed quotes are left unmasked (fail-closed).
    """
    chars = list(expr)
    n = len(chars)
    i = 0
    while i < n:
        q = chars[i]
        if q in ('"', "'"):
            j = i + 1
            closed = False
            while j < n:
                if chars[j] == q:
                    if j + 1 < n and chars[j + 1] == q:
                        j += 2
                        continue
                    closed = True
                    break
                j += 1
            if closed:
                for k in range(i + 1, j):
                    chars[k] = " "
                i = j + 1
                continue
        i += 1
    return "".join(chars)


def _extract_first_call_arg(expr: str, open_paren_pos: int) -> Optional[str]:
    """Extract the first top-level argument inside `FUNC(...)` starting at `(`.

    Returns None when parentheses are unbalanced (fail-closed).
    """
    n = len(expr)
    i = open_paren_pos + 1
    depth = 1
    in_dq = False
    in_sq = False
    first_arg_end: Optional[int] = None

    while i < n:
        ch = expr[i]
        if in_dq:
            if ch == '"':
                if i + 1 < n and expr[i + 1] == '"':
                    i += 2
                    continue
                in_dq = False
            i += 1
            continue
        if in_sq:
            if ch == "'":
                if i + 1 < n and expr[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
            i += 1
            continue
        if ch == '"':
            in_dq = True
        elif ch == "'":
            in_sq = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end = first_arg_end if first_arg_end is not None else i
                return expr[open_paren_pos + 1 : end]
        elif ch in (",", ";") and depth == 1 and first_arg_end is None:
            first_arg_end = i
        i += 1
    return None


def _parse_excel_leading_string_literal(arg: str) -> Optional[tuple[str, str]]:
    """If `arg` starts with an Excel double-quoted string literal, return `(unescaped, rest)`."""
    s = arg.lstrip()
    if not s.startswith('"'):
        return None
    out: list[str] = []
    i = 1
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == '"':
            if i + 1 < n and s[i + 1] == '"':
                out.append('"')
                i += 2
                continue
            return "".join(out), s[i + 1 :]
        out.append(ch)
        i += 1
    return None


def _unsafe_xlsx_formula_reason(raw_text: str) -> Optional[str]:
    """Detect unsafe Excel DDE, code-execution, external-network, and non-HTTP(S) HYPERLINK formulas."""
    if not raw_text:
        return None
    cleaned = _sanitize_xml_text(raw_text)
    stripped = cleaned.lstrip()
    if not stripped:
        return None

    is_eq = stripped.startswith("=") or stripped.startswith("{=")
    is_trigger = is_eq or stripped.startswith(("+", "-", "@"))
    if not is_trigger:
        return None

    expr = stripped[1:] if stripped.startswith("{=") else stripped
    masked = _mask_excel_quotes(expr)

    # 1. DDE pipe syntax (`=cmd|...!...`, `+cmd|...!...`, `-cmd|...!...`, `@cmd|...!...`, etc.)
    if is_eq:
        if "|" in masked and "!" in masked:
            return "DDE pipe expression ('|' with '!') is forbidden in spreadsheet formulas."
    else:
        if "|" in masked and "!" in masked:
            if _DDE_NON_EQ_PIPE_RE.search(masked[1:]) or _DDE_KNOWN_SERVER_RE.search(expr):
                return "DDE pipe expression ('|' with '!') is forbidden in spreadsheet cells."

    # 2. High-risk execution / external-network functions
    if is_eq or not expr[1:2].isspace():
        m_func = _UNSAFE_EXCEL_FUNC_RE.search(masked)
        if m_func:
            fn_name = m_func.group(1).upper()
            return f"Dangerous Excel function {fn_name}() is forbidden."
    else:
        m_func = _NON_EQ_UNSAFE_EXCEL_FUNC_RE.search(masked)
        if m_func:
            fn_name = (m_func.group(1) or m_func.group(2) or "FUNCTION").upper()
            return f"Dangerous Excel function {fn_name}() is forbidden."

    # 3. HYPERLINK() pointing to non-http(s) targets (file://, javascript:, UNC, dynamic/obfuscated, etc.)
    for m_hl in _EXCEL_HYPERLINK_RE.finditer(masked):
        first_arg = _extract_first_call_arg(expr, m_hl.end() - 1)
        if first_arg is None:
            return "Malformed HYPERLINK() formula is forbidden."
        parsed = _parse_excel_leading_string_literal(first_arg)
        if parsed is None:
            return "HYPERLINK() target must be an explicit http:// or https:// URL literal."
        url_lit, rest = parsed
        rest_s = rest.strip()
        if rest_s and not rest_s.startswith("&"):
            return "HYPERLINK() target must be an explicit http:// or https:// URL."
        if not _SAFE_HYPERLINK_HTTP_RE.match(url_lit.strip()):
            return "HYPERLINK() target must use an http:// or https:// scheme."

    return None


def _assert_safe_xlsx_value(val: Any, *, location: str) -> None:
    if isinstance(val, str):
        reason = _unsafe_xlsx_formula_reason(val)
        if reason is not None:
            raise _OfficeSecurityError("unsafe_formula", f"Blocked unsafe formula in {location}: {reason}")


def _parse_xlsx_cell_coord(raw: Any) -> Optional[str]:
    """Validate and normalize an Excel cell coordinate like `H2` or `$B$5` -> `H2`."""
    if not isinstance(raw, str):
        return None
    cleaned = _sanitize_xml_text(raw).strip()
    m = _EXCEL_CELL_COORD_RE.match(cleaned)
    if not m:
        return None
    col_letters = m.group(1).upper()
    row_num = int(m.group(2))
    if not (1 <= row_num <= _EXCEL_MAX_ROWS):
        return None
    from openpyxl.utils import column_index_from_string

    try:
        col_idx = int(column_index_from_string(col_letters))
    except ValueError:
        return None
    if not (1 <= col_idx <= _EXCEL_MAX_COLS):
        return None
    return f"{col_letters}{row_num}"


def _sanitize_sheet_name(raw: str, existing: set[str], idx: int) -> str:
    cleaned = _EXCEL_BAD_SHEET_CHARS_RE.sub("_", _sanitize_xlsx_text(raw or "").strip()).strip("'")
    if not cleaned:
        cleaned = f"Sheet{idx}"
    base = cleaned[:31]
    candidate = base
    suffix = 2
    while candidate.lower() in existing:
        tag = f"_{suffix}"
        candidate = f"{base[: 31 - len(tag)]}{tag}"
        suffix += 1
    existing.add(candidate.lower())
    return candidate


def _coerce_xlsx_value(val: Any) -> Any:
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            return str(val)
        return val
    if isinstance(val, int):
        return val
    return _sanitize_xlsx_text(str(val))


def _resolve_xlsx_col_index(col_ref: Any) -> Optional[int]:
    """Resolve 1-based column index from int, numeric str, or Excel column letter (e.g. 'B')."""
    if isinstance(col_ref, bool) or col_ref is None:
        return None
    if isinstance(col_ref, int):
        return col_ref if 1 <= col_ref <= _EXCEL_MAX_COLS else None
    if not isinstance(col_ref, str):
        return None
    raw = _sanitize_xml_text(col_ref).strip()
    if not raw:
        return None
    if raw.isdigit():
        val = int(raw)
        return val if 1 <= val <= _EXCEL_MAX_COLS else None
    if raw.isascii() and raw.isalpha():
        from openpyxl.utils import column_index_from_string

        try:
            idx = int(column_index_from_string(raw.upper()))
            return idx if 1 <= idx <= _EXCEL_MAX_COLS else None
        except ValueError:
            return None
    return None


def _match_xlsx_row_format(row_formats: dict[Any, Any], *, row_idx: int, row_label: str) -> Optional[str]:
    """Match an explicit `row_formats` entry by 1-based worksheet row number or row title."""
    if not isinstance(row_formats, dict) or not row_formats:
        return None
    for key in (row_idx, str(row_idx)):
        val = row_formats.get(key)
        if isinstance(val, str):
            clean_val = _sanitize_xml_text(val).strip()
            if clean_val:
                return clean_val
    cleaned_label = _sanitize_xml_text(row_label).strip()
    if not cleaned_label:
        return None
    label_low = cleaned_label.casefold()
    # Exact match first
    for k, v in row_formats.items():
        if isinstance(k, str) and isinstance(v, str):
            clean_v = _sanitize_xml_text(v).strip()
            ks = _sanitize_xml_text(k).strip()
            if clean_v and ks and not ks.isdigit() and ks.casefold() == label_low:
                return clean_v
    # Longest case-insensitive substring match (e.g. "毛利率" matches "毛利率（%）", "NDR" matches "净留存率(NDR)")
    best_len = 0
    best_fmt: Optional[str] = None
    for k, v in row_formats.items():
        if isinstance(k, str) and isinstance(v, str):
            clean_v = _sanitize_xml_text(v).strip()
            ks = _sanitize_xml_text(k).strip()
            if clean_v and ks and not ks.isdigit() and ks.casefold() in label_low and len(ks) > best_len:
                best_len = len(ks)
                best_fmt = clean_v
    return best_fmt


def _is_subtable_header_cell(val: Any) -> bool:
    """True when an Excel cell holds a non-empty, non-numeric, non-formula header string."""
    if not isinstance(val, str):
        return False
    cleaned = val.strip()
    if not cleaned or cleaned.startswith("="):
        return False
    if _NUMERIC_CELL_TEXT_RE.match(cleaned):
        return False
    try:
        float(cleaned.replace(",", "").rstrip("%"))
        return False
    except ValueError:
        return True


def _is_auto_ratio_row(row_vals: Iterable[Any]) -> bool:
    """Detect decimal ratio rows whose label denotes a rate/margin/NDR and values lie in [-2, 2]."""
    vals = list(row_vals)
    if len(vals) < 2:
        return False
    label = str(vals[0] or "").strip()
    if not label or not _RATIO_LABEL_RE.search(label):
        return False
    nums: list[float] = []
    has_float = False
    has_formula = False
    for v in vals[1:]:
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, float):
            if not math.isfinite(v):
                continue
            nums.append(v)
            has_float = True
        elif isinstance(v, int):
            nums.append(float(v))
        elif isinstance(v, str) and v.startswith("="):
            has_formula = True
    if nums:
        if not all(-2.0 <= n <= 2.0 for n in nums):
            return False
        # Require at least one decimal float or sub-unit magnitude so pure integer counts are unaffected
        return has_float or any(0.0 < abs(n) < 1.0 for n in nums)
    return has_formula


def _resolve_xlsx_cell_number_format(
    *,
    coord: str,
    col_letter: str,
    col_idx: int,
    header_name: str,
    val: Any,
    number_formats: dict[Any, Any],
    row_fmt: Optional[str],
    cell_formats_norm: dict[str, str],
    auto_ratio_row: bool,
) -> Optional[str]:
    """Resolve cell number format with precedence: cell_formats > row_formats > auto-ratio > number_formats."""
    cell_fmt = cell_formats_norm.get(coord.upper())
    if cell_fmt:
        clean_cell_fmt = _sanitize_xml_text(cell_fmt).strip()
        if clean_cell_fmt:
            return clean_cell_fmt
    is_num_or_formula = (
        (isinstance(val, (int, float)) and not isinstance(val, bool))
        or (isinstance(val, str) and val.startswith("="))
    )
    if row_fmt and (col_idx >= 2 or is_num_or_formula):
        clean_row_fmt = _sanitize_xml_text(row_fmt).strip()
        if clean_row_fmt:
            return clean_row_fmt
    col_fmt_raw = (
        number_formats.get(col_letter)
        or number_formats.get(str(col_idx))
        or number_formats.get(col_idx)
        or (number_formats.get(header_name) if header_name else None)
    )
    col_fmt = _sanitize_xml_text(col_fmt_raw).strip() if isinstance(col_fmt_raw, str) else ""
    col_fmt_opt = col_fmt or None
    if auto_ratio_row and col_idx >= 2 and is_num_or_formula:
        if col_fmt_opt and "%" in col_fmt_opt:
            return col_fmt_opt
        return "0.0%"
    return col_fmt_opt


def _build_xlsx_bytes(spec: dict[str, Any], *, title: str = "") -> tuple[bytes, dict[str, Any]]:
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, Reference, Series
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    raw_sheets = spec.get("sheets")
    if isinstance(raw_sheets, list) and raw_sheets:
        sheet_specs = [s for s in raw_sheets if isinstance(s, dict)]
    else:
        sheet_specs = [
            {
                "name": str(spec.get("sheet_name") or title or "Summary"),
                "title": str(spec.get("title") or title or ""),
                "headers": spec.get("headers") or spec.get("columns") or [],
                "rows": spec.get("rows") or spec.get("data") or [],
                "summary_row": spec.get("summary_row"),
                "charts": spec.get("charts") or ([spec["chart"]] if isinstance(spec.get("chart"), dict) else []),
                "number_formats": spec.get("number_formats") or {},
                "row_formats": spec.get("row_formats") or {},
                "cell_formats": spec.get("cell_formats") or {},
            }
        ]

    wb = Workbook()
    default_ws = wb.active
    wb.remove(default_ws)

    font_family = _sanitize_xml_text(str(spec.get("font") or _default_cjk_font_name())).strip() or _default_cjk_font_name()
    thin_side = Side(style="thin", color=_COLOR_BORDER_HEX)
    med_navy = Side(style="medium", color=_COLOR_PRIMARY_HEX)
    data_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    summary_border = Border(left=thin_side, right=thin_side, top=med_navy, bottom=med_navy)

    title_font = Font(name=font_family, size=14, bold=True, color=_COLOR_PRIMARY_HEX)
    header_font = Font(name=font_family, size=10.5, bold=True, color=_COLOR_WHITE_HEX)
    body_font = Font(name=font_family, size=10, color=_COLOR_INK_HEX)
    summary_font = Font(name=font_family, size=10, bold=True, color=_COLOR_PRIMARY_HEX)

    header_fill = PatternFill(fill_type="solid", start_color=_COLOR_PRIMARY_HEX, end_color=_COLOR_PRIMARY_HEX)
    zebra_fill = PatternFill(fill_type="solid", start_color=_COLOR_ZEBRA_HEX, end_color=_COLOR_ZEBRA_HEX)
    summary_fill = PatternFill(fill_type="solid", start_color=_COLOR_CALLOUT_HEX, end_color=_COLOR_CALLOUT_HEX)

    used_names: set[str] = set()
    chart_count = 0
    formula_count = 0
    warnings: list[str] = []

    for s_idx, s_spec in enumerate(sheet_specs, start=1):
        name = _sanitize_sheet_name(str(s_spec.get("name") or f"Sheet{s_idx}"), used_names, s_idx)
        ws = wb.create_sheet(title=name)
        ws.views.sheetView[0].showGridLines = True

        sheet_title = _sanitize_xlsx_text(str(s_spec.get("title") or "")).strip()
        if sheet_title:
            _assert_safe_xlsx_value(sheet_title, location=f"sheet {name!r} title")

        raw_headers = s_spec.get("headers") or s_spec.get("columns") or []
        raw_header_strs = [str(h) for h in raw_headers] if isinstance(raw_headers, list) else []
        headers = [_sanitize_xlsx_text(h) for h in raw_header_strs]
        for h_idx, h_val in enumerate(headers, start=1):
            _assert_safe_xlsx_value(h_val, location=f"sheet {name!r} header col {h_idx}")

        raw_rows = s_spec.get("rows") or s_spec.get("data") or []
        summary_row = s_spec.get("summary_row")

        raw_number_formats = s_spec.get("number_formats") if isinstance(s_spec.get("number_formats"), dict) else {}
        number_formats: dict[Any, str] = {}
        for k, v in raw_number_formats.items():
            if not isinstance(v, str):
                continue
            clean_v = _sanitize_xml_text(v).strip()
            if not clean_v:
                continue
            if isinstance(k, int) and not isinstance(k, bool):
                number_formats[k] = clean_v
            else:
                clean_k = _sanitize_xml_text(str(k)).strip()
                if clean_k:
                    number_formats[clean_k] = clean_v

        raw_row_formats = s_spec.get("row_formats") if isinstance(s_spec.get("row_formats"), dict) else {}
        row_formats: dict[Any, str] = {}
        for k, v in raw_row_formats.items():
            if not isinstance(v, str):
                continue
            clean_v = _sanitize_xml_text(v).strip()
            if not clean_v:
                continue
            if isinstance(k, int) and not isinstance(k, bool):
                row_formats[k] = clean_v
            else:
                clean_k = _sanitize_xml_text(str(k)).strip()
                if clean_k:
                    row_formats[clean_k] = clean_v

        raw_cell_formats = s_spec.get("cell_formats") if isinstance(s_spec.get("cell_formats"), dict) else {}
        cell_formats_norm: dict[str, str] = {}
        for k, v in raw_cell_formats.items():
            if not isinstance(v, str):
                continue
            clean_k = _sanitize_xml_text(str(k)).strip().upper()
            clean_v = _sanitize_xml_text(v).strip()
            if clean_k and clean_v:
                cell_formats_norm[clean_k] = clean_v

        rows: list[list[Any]] = []
        if isinstance(raw_rows, list):
            for r in raw_rows:
                if isinstance(r, (list, tuple)):
                    rows.append([_coerce_xlsx_value(v) for v in r])
                elif isinstance(r, dict) and raw_header_strs:
                    rows.append(
                        [_coerce_xlsx_value(r.get(rh, r.get(sh))) for rh, sh in zip(raw_header_strs, headers)]
                    )

        col_count = max(
            len(headers),
            max((len(r) for r in rows), default=0),
            len(summary_row) if isinstance(summary_row, (list, tuple)) else 0,
            1,
        )

        cur_row = 1
        if sheet_title:
            cell = ws.cell(row=cur_row, column=1, value=sheet_title)
            cell.font = title_font
            cell.alignment = Alignment(vertical="center")
            ws.row_dimensions[cur_row].height = 26
            if col_count > 1:
                ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=col_count)
            cur_row += 1

        header_row_idx = cur_row if headers else 0
        if headers:
            ws.row_dimensions[cur_row].height = 24
            for c_idx, h in enumerate(headers, start=1):
                cell = ws.cell(row=cur_row, column=c_idx, value=h)
                cell.font = header_font
                cell.fill = header_fill
                cell.border = data_border
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cur_row += 1

        data_start_row = cur_row
        for r_offset, row_vals in enumerate(rows):
            ws.row_dimensions[cur_row].height = 20
            is_zebra = r_offset % 2 == 1
            row_label = str(row_vals[0] or "") if row_vals else ""
            row_fmt = _match_xlsx_row_format(row_formats, row_idx=cur_row, row_label=row_label)
            auto_ratio = row_fmt is None and _is_auto_ratio_row(row_vals)
            for c_idx, val in enumerate(row_vals, start=1):
                col_letter = get_column_letter(c_idx)
                coord = f"{col_letter}{cur_row}"
                _assert_safe_xlsx_value(val, location=f"sheet {name!r} cell {coord}")
                if isinstance(val, str) and val.startswith("="):
                    formula_count += 1
                cell = ws.cell(row=cur_row, column=c_idx, value=val)
                cell.font = body_font
                cell.border = data_border
                if is_zebra:
                    cell.fill = zebra_fill
                if (isinstance(val, (int, float)) and not isinstance(val, bool)) or (
                    isinstance(val, str) and val.startswith("=")
                ):
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center")
                hdr_name = headers[c_idx - 1] if c_idx <= len(headers) else ""
                fmt = _resolve_xlsx_cell_number_format(
                    coord=coord,
                    col_letter=col_letter,
                    col_idx=c_idx,
                    header_name=hdr_name,
                    val=val,
                    number_formats=number_formats,
                    row_fmt=row_fmt,
                    cell_formats_norm=cell_formats_norm,
                    auto_ratio_row=auto_ratio,
                )
                if fmt:
                    cell.number_format = fmt
            cur_row += 1
        data_end_row = cur_row - 1

        if isinstance(summary_row, (list, tuple)) and summary_row:
            ws.row_dimensions[cur_row].height = 22
            coerced_summary = [_coerce_xlsx_value(rv) for rv in summary_row]
            sum_label = str(coerced_summary[0] or "") if coerced_summary else ""
            sum_row_fmt = _match_xlsx_row_format(row_formats, row_idx=cur_row, row_label=sum_label)
            sum_auto_ratio = sum_row_fmt is None and _is_auto_ratio_row(coerced_summary)
            for c_idx, val in enumerate(coerced_summary, start=1):
                col_letter = get_column_letter(c_idx)
                coord = f"{col_letter}{cur_row}"
                _assert_safe_xlsx_value(val, location=f"sheet {name!r} summary cell {coord}")
                if isinstance(val, str) and val.startswith("="):
                    formula_count += 1
                cell = ws.cell(row=cur_row, column=c_idx, value=val)
                cell.font = summary_font
                cell.fill = summary_fill
                cell.border = summary_border
                if (isinstance(val, (int, float)) and not isinstance(val, bool)) or (
                    isinstance(val, str) and val.startswith("=")
                ):
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center")
                hdr_name = headers[c_idx - 1] if c_idx <= len(headers) else ""
                fmt = _resolve_xlsx_cell_number_format(
                    coord=coord,
                    col_letter=col_letter,
                    col_idx=c_idx,
                    header_name=hdr_name,
                    val=val,
                    number_formats=number_formats,
                    row_fmt=sum_row_fmt,
                    cell_formats_norm=cell_formats_norm,
                    auto_ratio_row=sum_auto_ratio,
                )
                if fmt:
                    cell.number_format = fmt
            cur_row += 1
        last_written_row = cur_row - 1

        # Freeze panes & auto-filter
        freeze = s_spec.get("freeze_panes")
        if freeze is not None and str(freeze).strip():
            valid_freeze = _parse_xlsx_cell_coord(freeze)
            if valid_freeze is not None:
                ws.freeze_panes = valid_freeze
            else:
                warnings.append(f"sheet {name!r}: invalid freeze_panes {freeze!r}; fell back to default.")
                if header_row_idx > 0:
                    ws.freeze_panes = f"A{header_row_idx + 1}"
        elif header_row_idx > 0:
            ws.freeze_panes = f"A{header_row_idx + 1}"

        if header_row_idx > 0 and s_spec.get("auto_filter", True) and data_end_row >= header_row_idx:
            last_col_letter = get_column_letter(col_count)
            ws.auto_filter.ref = f"A{header_row_idx}:{last_col_letter}{max(data_end_row, header_row_idx)}"

        # Auto-fit column widths accounting for CJK double-width glyphs.
        for c_idx in range(1, col_count + 1):
            col_letter = get_column_letter(c_idx)
            max_w = 10
            for r_idx in range(header_row_idx or 1, cur_row):
                val = ws.cell(row=r_idx, column=c_idx).value
                if val is None:
                    continue
                text = str(val)
                if text.startswith("="):
                    # Approximate rendered width for formulas
                    w = max(12, min(len(text), 18))
                else:
                    w = _display_width(text) + 4
                if w > max_w:
                    max_w = w
            ws.column_dimensions[col_letter].width = min(max_w, 52)

        # Native openpyxl charts (bar / line; supports column-oriented row slicing + row-oriented series)
        raw_charts = s_spec.get("charts")
        if not isinstance(raw_charts, list) and isinstance(s_spec.get("chart"), dict):
            raw_charts = [s_spec["chart"]]
        if isinstance(raw_charts, list) and data_end_row >= data_start_row:
            for ch_idx, ch_spec in enumerate(raw_charts):
                if not isinstance(ch_spec, dict):
                    warnings.append(f"sheet {name!r} chart[{ch_idx}]: skipped non-object chart specification.")
                    continue
                try:
                    ch_type = _sanitize_xml_text(str(ch_spec.get("type") or "bar")).strip().lower()
                    if ch_type == "line":
                        chart = LineChart()
                    else:
                        chart = BarChart()
                        chart.type = "bar" if ch_type == "horizontal_bar" else "col"
                    chart.style = 10
                    chart.title = _sanitize_xml_text(str(ch_spec.get("title") or sheet_title or name))
                    if ch_spec.get("x_title"):
                        x_t = _sanitize_xml_text(str(ch_spec["x_title"])).strip()
                        if x_t:
                            chart.x_axis.title = x_t
                    if ch_spec.get("y_title"):
                        y_t = _sanitize_xml_text(str(ch_spec["y_title"])).strip()
                        if y_t:
                            chart.y_axis.title = y_t

                    ch_w, w_bad = _safe_positive_float(ch_spec.get("width"), default=16.0)
                    if w_bad:
                        warnings.append(
                            f"sheet {name!r} chart[{ch_idx}]: invalid width {ch_spec.get('width')!r}; using default 16.0."
                        )
                    ch_h, h_bad = _safe_positive_float(ch_spec.get("height"), default=10.0)
                    if h_bad:
                        warnings.append(
                            f"sheet {name!r} chart[{ch_idx}]: invalid height {ch_spec.get('height')!r}; using default 10.0."
                        )
                    chart.width = ch_w
                    chart.height = ch_h

                    is_row_oriented = bool(
                        ch_spec.get("series_rows") is not None
                        or ch_spec.get("category_row") is not None
                        or ch_spec.get("from_rows")
                        or _sanitize_xml_text(str(ch_spec.get("orientation") or "")).strip().lower()
                        in {"row", "rows", "horizontal"}
                    )

                    if is_row_oriented:
                        label_col = _resolve_xlsx_col_index(ch_spec.get("label_col") or ch_spec.get("category_col")) or 1
                        default_cat_row = header_row_idx if header_row_idx > 0 else 1
                        cat_row_raw = ch_spec.get("category_row")
                        if cat_row_raw is not None:
                            parsed_cat_row = _safe_int(cat_row_raw)
                            if parsed_cat_row is None or parsed_cat_row < 1:
                                warnings.append(
                                    f"sheet {name!r} chart[{ch_idx}]: invalid category_row {cat_row_raw!r}; "
                                    f"using default row {default_cat_row}."
                                )
                                cat_row = default_cat_row
                            else:
                                cat_row = parsed_cat_row
                        else:
                            cat_row = default_cat_row
                        cat_row = max(1, min(cat_row, last_written_row))

                        data_cols_raw = ch_spec.get("data_cols")
                        if isinstance(data_cols_raw, list) and data_cols_raw:
                            all_resolved_cols = list(
                                dict.fromkeys(
                                    c
                                    for raw_c in data_cols_raw
                                    if (c := _resolve_xlsx_col_index(raw_c)) is not None
                                )
                            )
                            if len(all_resolved_cols) > 1:
                                min_all, max_all = min(all_resolved_cols), max(all_resolved_cols)
                                expected_all = list(range(min_all, max_all + 1))
                                if all_resolved_cols != expected_all:
                                    got_letters = [get_column_letter(c) for c in all_resolved_cols]
                                    missing_letters = [
                                        get_column_letter(c) for c in expected_all if c not in all_resolved_cols
                                    ]
                                    if missing_letters:
                                        detail = (
                                            f"Row-oriented chart on sheet {name!r} has non-contiguous data_cols "
                                            f"{got_letters} (missing {missing_letters}). Specify a contiguous column range "
                                            f"or split into separate charts."
                                        )
                                    else:
                                        detail = (
                                            f"Row-oriented chart on sheet {name!r} has out-of-order data_cols "
                                            f"{got_letters}; columns must be contiguous left-to-right."
                                        )
                                    raise _OfficeValidationError("invalid_chart_spec", detail)
                            data_cols = [c for c in all_resolved_cols if 1 <= c <= col_count]
                        elif ch_spec.get("col_start") is not None or ch_spec.get("col_end") is not None:
                            c_start = _resolve_xlsx_col_index(ch_spec.get("col_start")) or (label_col + 1)
                            c_end = _resolve_xlsx_col_index(ch_spec.get("col_end")) or col_count
                            data_cols = [c for c in range(max(1, c_start), min(col_count, c_end) + 1)]
                        else:
                            if data_cols_raw is not None and not isinstance(data_cols_raw, list):
                                warnings.append(
                                    f"sheet {name!r} chart[{ch_idx}]: invalid data_cols {data_cols_raw!r}; using default columns."
                                )
                            data_cols = [c for c in range(label_col + 1, col_count + 1)]
                        if not data_cols:
                            warnings.append(f"sheet {name!r} chart[{ch_idx}]: skipped chart with no valid data_cols.")
                            continue

                        min_c, max_c = min(data_cols), max(data_cols)

                        row_labels_by_idx: dict[int, str] = {
                            r: _sanitize_xml_text(str(ws.cell(row=r, column=label_col).value or "")).strip()
                            for r in range(1, last_written_row + 1)
                        }
                        series_rows_raw = ch_spec.get("series_rows")
                        series_rows: list[int] = []
                        if isinstance(series_rows_raw, list) and series_rows_raw:
                            for sr_item in series_rows_raw:
                                if isinstance(sr_item, int) and not isinstance(sr_item, bool):
                                    if 1 <= sr_item <= last_written_row and sr_item not in series_rows:
                                        series_rows.append(sr_item)
                                elif isinstance(sr_item, str):
                                    s_clean = _sanitize_xml_text(sr_item).strip()
                                    if s_clean.isdigit():
                                        r_num = int(s_clean)
                                        if 1 <= r_num <= last_written_row and r_num not in series_rows:
                                            series_rows.append(r_num)
                                    elif s_clean:
                                        s_low = s_clean.casefold()
                                        matched_r = next(
                                            (r for r, lbl in row_labels_by_idx.items() if lbl.casefold() == s_low),
                                            None,
                                        )
                                        if matched_r is None:
                                            matched_r = next(
                                                (r for r, lbl in row_labels_by_idx.items() if s_low in lbl.casefold()),
                                                None,
                                            )
                                        if matched_r is not None and matched_r not in series_rows:
                                            series_rows.append(matched_r)
                        else:
                            raw_rs = ch_spec.get("row_start") if ch_spec.get("row_start") is not None else ch_spec.get("min_row")
                            raw_re = ch_spec.get("row_end") if ch_spec.get("row_end") is not None else ch_spec.get("max_row")
                            if raw_rs is not None:
                                parsed_rs = _safe_int(raw_rs)
                                if parsed_rs is None or parsed_rs < 1:
                                    warnings.append(
                                        f"sheet {name!r} chart[{ch_idx}]: invalid row_start {raw_rs!r}; "
                                        f"using default row {data_start_row}."
                                    )
                                    r_start = data_start_row
                                else:
                                    r_start = max(1, parsed_rs)
                            else:
                                r_start = data_start_row
                            if raw_re is not None:
                                parsed_re = _safe_int(raw_re)
                                if parsed_re is None or parsed_re < 1:
                                    warnings.append(
                                        f"sheet {name!r} chart[{ch_idx}]: invalid row_end {raw_re!r}; "
                                        f"using default row {data_end_row}."
                                    )
                                    r_end = data_end_row
                                else:
                                    r_end = min(last_written_row, parsed_re)
                            else:
                                r_end = data_end_row
                            if r_end < r_start:
                                warnings.append(
                                    f"sheet {name!r} chart[{ch_idx}]: skipped chart with empty row range {r_start}..{r_end}."
                                )
                                continue
                            series_rows = [r for r in range(r_start, r_end + 1) if r != cat_row]

                        if not series_rows:
                            warnings.append(f"sheet {name!r} chart[{ch_idx}]: skipped chart with no valid series_rows.")
                            continue

                        for sr in series_rows:
                            if min_c == label_col + 1:
                                data_ref = Reference(ws, min_col=label_col, max_col=max_c, min_row=sr, max_row=sr)
                                chart.add_data(data_ref, from_rows=True, titles_from_data=True)
                            else:
                                vals_ref = Reference(ws, min_col=min_c, max_col=max_c, min_row=sr, max_row=sr)
                                ser_title = _sanitize_xml_text(row_labels_by_idx.get(sr) or f"Row {sr}")
                                chart.series.append(Series(vals_ref, title=ser_title))
                        cat_ref = Reference(ws, min_col=min_c, max_col=max_c, min_row=cat_row, max_row=cat_row)
                        chart.set_categories(cat_ref)
                    else:
                        cat_col = _resolve_xlsx_col_index(ch_spec.get("category_col")) or 1
                        default_min_row = header_row_idx if header_row_idx > 0 else data_start_row
                        raw_min_row = ch_spec.get("row_start") if ch_spec.get("row_start") is not None else ch_spec.get("min_row")
                        raw_max_row = ch_spec.get("row_end") if ch_spec.get("row_end") is not None else ch_spec.get("max_row")
                        if raw_min_row is not None:
                            parsed_min = _safe_int(raw_min_row)
                            if parsed_min is None or parsed_min < 1:
                                warnings.append(
                                    f"sheet {name!r} chart[{ch_idx}]: invalid row_start {raw_min_row!r}; "
                                    f"using default row {default_min_row}."
                                )
                                min_row = default_min_row
                            else:
                                min_row = parsed_min
                        else:
                            min_row = default_min_row
                        if raw_max_row is not None:
                            parsed_max = _safe_int(raw_max_row)
                            if parsed_max is None or parsed_max < 1:
                                warnings.append(
                                    f"sheet {name!r} chart[{ch_idx}]: invalid row_end {raw_max_row!r}; "
                                    f"using default row {data_end_row}."
                                )
                                max_row = data_end_row
                            else:
                                max_row = parsed_max
                        else:
                            max_row = data_end_row
                        min_row = max(1, min_row)
                        max_row = min(last_written_row, max_row)
                        if max_row < min_row:
                            warnings.append(
                                f"sheet {name!r} chart[{ch_idx}]: skipped chart with empty row range {min_row}..{max_row}."
                            )
                            continue

                        data_cols_raw = ch_spec.get("data_cols")
                        if isinstance(data_cols_raw, list) and data_cols_raw:
                            data_cols = list(
                                dict.fromkeys(
                                    c
                                    for raw_c in data_cols_raw
                                    if (c := _resolve_xlsx_col_index(raw_c)) is not None and 1 <= c <= col_count
                                )
                            )
                        else:
                            if data_cols_raw is not None and not isinstance(data_cols_raw, list):
                                warnings.append(
                                    f"sheet {name!r} chart[{ch_idx}]: invalid data_cols {data_cols_raw!r}; using default columns."
                                )
                            # Default: all columns after category_col up to col_count
                            data_cols = [c for c in range(cat_col + 1, col_count + 1)]
                        if not data_cols:
                            warnings.append(f"sheet {name!r} chart[{ch_idx}]: skipped chart with no valid data_cols.")
                            continue

                        raw_hdr_row = ch_spec.get("header_row")
                        explicit_hdr_row: Optional[int] = None
                        if raw_hdr_row is not None:
                            parsed_hdr = _safe_int(raw_hdr_row)
                            if parsed_hdr is not None and 1 <= parsed_hdr <= last_written_row:
                                explicit_hdr_row = parsed_hdr
                            else:
                                raw_hdr_preview = repr(raw_hdr_row)
                                if len(raw_hdr_preview) > 80:
                                    raw_hdr_preview = raw_hdr_preview[:79] + "…"
                                warnings.append(
                                    f"sheet {name!r} chart[{ch_idx}]: invalid header_row {raw_hdr_preview}; "
                                    "falling back to auto header detection."
                                )

                        has_header = (
                            (explicit_hdr_row is not None and min_row == explicit_hdr_row)
                            or (explicit_hdr_row is None and header_row_idx > 0 and min_row == header_row_idx)
                        )
                        detected_sub_hdr: Optional[int] = None
                        if (
                            not has_header
                            and explicit_hdr_row is None
                            and min_row - 1 >= 1
                            and min_row - 1 > header_row_idx
                        ):
                            cand_row = min_row - 1
                            cand_vals = [ws.cell(row=cand_row, column=dc).value for dc in data_cols]
                            if any(_is_subtable_header_cell(v) for v in cand_vals) and all(
                                v in (None, "") or _is_subtable_header_cell(v) for v in cand_vals
                            ):
                                detected_sub_hdr = cand_row

                        if has_header or (
                            header_row_idx <= 0
                            and explicit_hdr_row is None
                            and detected_sub_hdr is None
                        ):
                            # Add contiguous range or individual series cleanly
                            if data_cols == list(range(min(data_cols), max(data_cols) + 1)):
                                data_ref = Reference(
                                    ws,
                                    min_col=min(data_cols),
                                    max_col=max(data_cols),
                                    min_row=min_row,
                                    max_row=max_row,
                                )
                                chart.add_data(data_ref, titles_from_data=has_header)
                            else:
                                for dc in data_cols:
                                    data_ref = Reference(ws, min_col=dc, min_row=min_row, max_row=max_row)
                                    chart.add_data(data_ref, titles_from_data=has_header)
                        else:
                            # Sliced data range below header row: resolve series legend row cleanly.
                            # Precedence: explicit ch_spec["header_row"] > sub-table header row at
                            # (min_row - 1) when min_row - 1 > header_row_idx and data_cols contain
                            # non-empty non-numeric header strings > sheet header_row_idx > "Col X".
                            legend_row = (
                                explicit_hdr_row if explicit_hdr_row is not None else detected_sub_hdr
                            )
                            if legend_row is None and header_row_idx > 0:
                                legend_row = header_row_idx
                            for dc in data_cols:
                                vals_ref = Reference(ws, min_col=dc, min_row=min_row, max_row=max_row)
                                hdr_val = (
                                    ws.cell(row=legend_row, column=dc).value
                                    if legend_row is not None
                                    else None
                                )
                                if hdr_val in (None, "") and header_row_idx > 0 and legend_row != header_row_idx:
                                    hdr_val = ws.cell(row=header_row_idx, column=dc).value
                                ser_title = (
                                    _sanitize_xml_text(str(hdr_val))
                                    if hdr_val not in (None, "")
                                    else f"Col {get_column_letter(dc)}"
                                )
                                chart.series.append(Series(vals_ref, title=ser_title))

                        cat_start = min_row + 1 if has_header else min_row
                        if cat_start <= max_row:
                            cat_ref = Reference(ws, min_col=cat_col, min_row=cat_start, max_row=max_row)
                            chart.set_categories(cat_ref)

                    default_anchor_col = get_column_letter(col_count + 2)
                    default_anchor_row = max(header_row_idx, 2) + ch_idx * 18
                    default_anchor = f"{default_anchor_col}{default_anchor_row}"
                    raw_pos = ch_spec.get("position")
                    if raw_pos is not None and str(raw_pos).strip():
                        parsed_anchor = _parse_xlsx_cell_coord(raw_pos)
                        if parsed_anchor is not None:
                            anchor = parsed_anchor
                        else:
                            warnings.append(
                                f"sheet {name!r} chart[{ch_idx}]: invalid position {raw_pos!r}; "
                                f"using default anchor {default_anchor}."
                            )
                            anchor = default_anchor
                    else:
                        anchor = default_anchor

                    ws.add_chart(chart, anchor)
                    chart_count += 1
                except (_OfficeSecurityError, _OfficeValidationError):
                    raise
                except Exception as exc:
                    warnings.append(f"sheet {name!r} chart[{ch_idx}]: skipped due to invalid chart spec ({exc}).")

    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()
    cached_count = 0
    if formula_count > 0:
        xlsx_bytes, cached_count = populate_xlsx_formula_cache(wb, xlsx_bytes)
    meta: dict[str, Any] = {
        "chart_count": chart_count,
        "formula_count": formula_count,
        "formula_cached_count": cached_count,
    }
    if warnings:
        meta["warnings"] = warnings
    return xlsx_bytes, meta


# ── Deterministic Excel Formula Evaluator & Cached Value Injector ────────────

_SPREADSHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

_EXCEL_ERRORS = frozenset({"#DIV/0!", "#VALUE!", "#NAME?", "#REF!", "#N/A", "#NUM!"})


class _FormulaEvalSkip(Exception):
    """Raised when a formula uses an unsupported function or circular ref."""


_FORMULA_TOKEN_RE = re.compile(
    r"""
    \s*(?:
        (?P<STRING>"(?:""|[^"])*")
      | (?P<QUOTED_REF>'(?:''|[^'])+'!\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6})?)
      | (?P<SHEET_REF>[A-Za-z_][A-Za-z0-9_. ]*!\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6})?)
      | (?P<RANGE>\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}:\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6})
      | (?P<CELL>\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}(?![A-Za-z0-9_(]))
      | (?P<NUMBER>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)
      | (?P<IDENT>[A-Za-z_][A-Za-z0-9_.]*)
      | (?P<OP><>|<=|>=|[+\-*/^&=<>,()%])
    )
    """,
    re.VERBOSE,
)


def _tokenize_excel_formula(expr: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    n = len(expr)
    while pos < n:
        if expr[pos].isspace():
            pos += 1
            continue
        m = _FORMULA_TOKEN_RE.match(expr, pos)
        if not m:
            raise _FormulaEvalSkip(f"Unsupported token near {expr[pos:pos + 16]!r}")
        kind = m.lastgroup or ""
        val = m.group(kind)
        if kind == "IDENT" and val.upper() in {"TRUE", "FALSE"}:
            kind = "BOOL"
        tokens.append((kind, val))
        pos = m.end()
    return tokens


def _excel_col_to_index(col: str) -> int:
    total = 0
    for ch in col.upper():
        total = total * 26 + (ord(ch) - ord("A") + 1)
    return total


def _excel_index_to_col(idx: int) -> str:
    chars: list[str] = []
    n = idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _parse_single_coord(coord: str) -> tuple[int, int]:
    m = _EXCEL_CELL_COORD_RE.match(coord.strip())
    if not m:
        raise _FormulaEvalSkip(f"Invalid coordinate: {coord!r}")
    return _excel_col_to_index(m.group(1)), int(m.group(2))


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _to_number(val: Any) -> float:
    if val is None or val == "":
        return 0.0
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    if isinstance(val, (int, float)):
        f = float(val)
        if not math.isfinite(f):
            raise _FormulaEvalSkip("Non-finite numeric value")
        return f
    if isinstance(val, str):
        s = val.strip()
        if s in _EXCEL_ERRORS:
            raise ValueError(s)
        try:
            return float(s)
        except ValueError as exc:
            raise ValueError("#VALUE!") from exc
    raise ValueError("#VALUE!")


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if _is_number(val):
        return float(val) != 0.0
    if isinstance(val, str):
        low = val.strip().lower()
        if low == "true":
            return True
        if low == "false":
            return False
    if val is None:
        return False
    raise ValueError("#VALUE!")


def _matches_excel_criteria(val: Any, criteria: Any) -> bool:
    if isinstance(criteria, str):
        c = criteria.strip()
        for op in ("<>", "<=", ">=", "=", "<", ">"):
            if c.startswith(op):
                rhs_raw = c[len(op) :].strip()
                try:
                    rhs_num = float(rhs_raw)
                    lhs_num = _to_number(val)
                except ValueError:
                    lhs_s = "" if val is None else str(val).casefold()
                    rhs_s = rhs_raw.casefold()
                    if op == "=":
                        return lhs_s == rhs_s
                    if op == "<>":
                        return lhs_s != rhs_s
                    return False
                if op == "=":
                    return lhs_num == rhs_num
                if op == "<>":
                    return lhs_num != rhs_num
                if op == "<":
                    return lhs_num < rhs_num
                if op == "<=":
                    return lhs_num <= rhs_num
                if op == ">":
                    return lhs_num > rhs_num
                if op == ">=":
                    return lhs_num >= rhs_num
        if isinstance(val, str):
            return val.strip().casefold() == c.casefold()
        try:
            return _is_number(val) and float(val) == float(c)
        except ValueError:
            return False
    if _is_number(criteria):
        return _is_number(val) and float(val) == float(criteria)
    return val == criteria


class _ExcelWorkbookEvaluator:
    """Deterministic in-process evaluator for standard Excel workbook formulas."""

    def __init__(self, wb: Any) -> None:
        self._sheets: dict[str, dict[str, Any]] = {}
        self._sheet_lookup: dict[str, str] = {}
        self._cache: dict[tuple[str, str], Any] = {}
        self._evaluating: set[tuple[str, str]] = set()
        for name in wb.sheetnames:
            ws = wb[name]
            cells: dict[str, Any] = {}
            for row in ws.iter_rows():
                for cell in row:
                    if cell.value is not None:
                        cells[cell.coordinate.upper()] = cell.value
            self._sheets[name] = cells
            self._sheet_lookup[name.casefold()] = name

    def _resolve_sheet(self, raw_sheet: str) -> str:
        cleaned = raw_sheet.strip()
        if cleaned.startswith("'") and cleaned.endswith("'"):
            cleaned = cleaned[1:-1].replace("''", "'")
        found = self._sheet_lookup.get(cleaned.casefold())
        if found is None:
            raise ValueError("#REF!")
        return found

    def eval_cell(self, sheet: str, coord: str) -> Any:
        key = (sheet, coord.upper())
        if key in self._cache:
            return self._cache[key]
        if key in self._evaluating:
            raise _FormulaEvalSkip(f"Circular reference at {sheet}!{coord}")
        raw = self._sheets.get(sheet, {}).get(key[1])
        if not (isinstance(raw, str) and raw.startswith("=")):
            self._cache[key] = raw
            return raw
        self._evaluating.add(key)
        try:
            val = self._eval_formula_text(sheet, raw[1:])
            if isinstance(val, float) and val.is_integer() and abs(val) < 1e15:
                val = int(val)
            self._cache[key] = val
            return val
        finally:
            self._evaluating.discard(key)

    def _expand_range(self, default_sheet: str, ref: str) -> list[Any]:
        if "!" in ref:
            raw_sheet, coords = ref.rsplit("!", 1)
            sheet = self._resolve_sheet(raw_sheet)
        else:
            sheet, coords = default_sheet, ref
        if ":" not in coords:
            c, r = _parse_single_coord(coords)
            return [self.eval_cell(sheet, f"{_excel_index_to_col(c)}{r}")]
        left, right = coords.split(":", 1)
        c1, r1 = _parse_single_coord(left)
        c2, r2 = _parse_single_coord(right)
        c_lo, c_hi = min(c1, c2), max(c1, c2)
        r_lo, r_hi = min(r1, r2), max(r1, r2)
        if (c_hi - c_lo + 1) * (r_hi - r_lo + 1) > 20_000:
            raise _FormulaEvalSkip("Range too large for inline evaluator")
        vals: list[Any] = []
        for r in range(r_lo, r_hi + 1):
            for c in range(c_lo, c_hi + 1):
                vals.append(self.eval_cell(sheet, f"{_excel_index_to_col(c)}{r}"))
        return vals

    def _eval_formula_text(self, sheet: str, expr: str) -> Any:
        tokens = _tokenize_excel_formula(expr)
        if not tokens:
            raise _FormulaEvalSkip("Empty formula")
        parser = _FormulaParser(self, sheet, tokens)
        try:
            result = parser.parse_comparison()
        except ValueError as err:
            code = str(err)
            if code in _EXCEL_ERRORS:
                return code
            raise _FormulaEvalSkip(code) from err
        if parser.pos != len(tokens):
            raise _FormulaEvalSkip("Unexpected trailing tokens")
        return result

    def evaluate_all_formulas(self) -> dict[str, dict[str, Any]]:
        """Evaluate every formula cell across the workbook; skip unsupported ones safely."""
        out: dict[str, dict[str, Any]] = {}
        for sheet, cells in self._sheets.items():
            sheet_cached: dict[str, Any] = {}
            for coord, raw in cells.items():
                if not (isinstance(raw, str) and raw.startswith("=")):
                    continue
                try:
                    val = self.eval_cell(sheet, coord)
                except _FormulaEvalSkip:
                    continue
                if val is not None:
                    sheet_cached[coord] = val
            if sheet_cached:
                out[sheet] = sheet_cached
        return out


class _FormulaParser:
    def __init__(self, evaluator: _ExcelWorkbookEvaluator, sheet: str, tokens: list[tuple[str, str]]) -> None:
        self.ev = evaluator
        self.sheet = sheet
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> Optional[tuple[str, str]]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def consume(self, expected_val: Optional[str] = None) -> tuple[str, str]:
        tok = self.peek()
        if tok is None:
            raise _FormulaEvalSkip("Unexpected end of formula")
        if expected_val is not None and tok[1] != expected_val:
            raise _FormulaEvalSkip(f"Expected {expected_val!r}, got {tok[1]!r}")
        self.pos += 1
        return tok

    def _skip_expr_tokens(self) -> None:
        depth = 0
        while self.pos < len(self.tokens):
            _, val = self.tokens[self.pos]
            if val == "(":
                depth += 1
            elif val == ")":
                if depth == 0:
                    return
                depth -= 1
            elif val == "," and depth == 0:
                return
            self.pos += 1

    def parse_comparison(self) -> Any:
        left = self.parse_concat()
        while (tok := self.peek()) is not None and tok[0] == "OP" and tok[1] in {"=", "<>", "<", "<=", ">", ">="}:
            op = self.consume()[1]
            right = self.parse_concat()
            if isinstance(left, str) and left in _EXCEL_ERRORS:
                return left
            if isinstance(right, str) and right in _EXCEL_ERRORS:
                return right
            left = self._compare(left, op, right)
        return left

    @staticmethod
    def _compare(left: Any, op: str, right: Any) -> bool:
        if _is_number(left) and _is_number(right):
            a, b = float(left), float(right)
        elif left is None and _is_number(right):
            a, b = 0.0, float(right)
        elif _is_number(left) and right is None:
            a, b = float(left), 0.0
        elif isinstance(left, str) and isinstance(right, str):
            a, b = left.casefold(), right.casefold()
        else:
            a, b = left, right
        if op == "=":
            return a == b
        if op == "<>":
            return a != b
        try:
            if op == "<":
                return a < b
            if op == "<=":
                return a <= b
            if op == ">":
                return a > b
            if op == ">=":
                return a >= b
        except TypeError:
            return False
        return False

    def parse_concat(self) -> Any:
        left = self.parse_add_sub()
        while (tok := self.peek()) is not None and tok == ("OP", "&"):
            self.consume()
            right = self.parse_add_sub()
            if isinstance(left, str) and left in _EXCEL_ERRORS:
                return left
            if isinstance(right, str) and right in _EXCEL_ERRORS:
                return right
            left = ("" if left is None else str(left)) + ("" if right is None else str(right))
        return left

    def parse_add_sub(self) -> Any:
        left = self.parse_mul_div()
        while (tok := self.peek()) is not None and tok[0] == "OP" and tok[1] in {"+", "-"}:
            op = self.consume()[1]
            right = self.parse_mul_div()
            if isinstance(left, str) and left in _EXCEL_ERRORS:
                return left
            if isinstance(right, str) and right in _EXCEL_ERRORS:
                return right
            a, b = _to_number(left), _to_number(right)
            left = a + b if op == "+" else a - b
        return left

    def parse_mul_div(self) -> Any:
        left = self.parse_power()
        while (tok := self.peek()) is not None and tok[0] == "OP" and tok[1] in {"*", "/"}:
            op = self.consume()[1]
            right = self.parse_power()
            if isinstance(left, str) and left in _EXCEL_ERRORS:
                return left
            if isinstance(right, str) and right in _EXCEL_ERRORS:
                return right
            a, b = _to_number(left), _to_number(right)
            if op == "*":
                left = a * b
            else:
                if b == 0.0:
                    return "#DIV/0!"
                left = a / b
        return left

    def parse_power(self) -> Any:
        left = self.parse_unary()
        while (tok := self.peek()) is not None and tok == ("OP", "^"):
            self.consume()
            right = self.parse_unary()
            if isinstance(left, str) and left in _EXCEL_ERRORS:
                return left
            if isinstance(right, str) and right in _EXCEL_ERRORS:
                return right
            left = _to_number(left) ** _to_number(right)
        return left

    def parse_unary(self) -> Any:
        tok = self.peek()
        if tok is not None and tok[0] == "OP" and tok[1] in {"+", "-"}:
            op = self.consume()[1]
            val = self.parse_unary()
            if isinstance(val, str) and val in _EXCEL_ERRORS:
                return val
            num = _to_number(val)
            return -num if op == "-" else num
        val = self.parse_primary()
        while (nxt := self.peek()) is not None and nxt == ("OP", "%"):
            self.consume()
            val = _to_number(val) / 100.0
        return val

    def parse_primary(self) -> Any:
        tok = self.peek()
        if tok is None:
            raise _FormulaEvalSkip("Unexpected end of expression")
        kind, val = tok
        if kind == "NUMBER":
            self.consume()
            return float(val) if ("." in val or "e" in val.lower()) else int(val)
        if kind == "STRING":
            self.consume()
            return val[1:-1].replace('""', '"')
        if kind == "BOOL":
            self.consume()
            return val.upper() == "TRUE"
        if kind == "OP" and val == "(":
            self.consume("(")
            inner = self.parse_comparison()
            self.consume(")")
            return inner
        if kind in {"CELL", "QUOTED_REF", "SHEET_REF"}:
            self.consume()
            if ":" in val:
                raise _FormulaEvalSkip("Unexpected range in scalar context")
            vals = self.ev._expand_range(self.sheet, val)
            return vals[0] if vals else None
        if kind == "IDENT":
            func_name = self.consume()[1].upper()
            if self.peek() != ("OP", "("):
                raise _FormulaEvalSkip(f"Unknown bare identifier {func_name!r}")
            return self.parse_function(func_name)
        raise _FormulaEvalSkip(f"Unexpected token {tok!r}")

    def _collect_args_with_ranges(self) -> list[tuple[bool, Any]]:
        """Parse function arguments, returning (is_range, value_or_list) tuples."""
        self.consume("(")
        args: list[tuple[bool, Any]] = []
        if self.peek() == ("OP", ")"):
            self.consume(")")
            return args
        while True:
            tok = self.peek()
            if (
                tok is not None
                and tok[0] in {"RANGE", "QUOTED_REF", "SHEET_REF"}
                and ":" in tok[1]
                and (
                    self.pos + 1 >= len(self.tokens)
                    or self.tokens[self.pos + 1][1] in {",", ")"}
                )
            ):
                ref = self.consume()[1]
                args.append((True, self.ev._expand_range(self.sheet, ref)))
            else:
                args.append((False, self.parse_comparison()))
            nxt = self.peek()
            if nxt == ("OP", ","):
                self.consume(",")
                continue
            self.consume(")")
            break
        return args

    @staticmethod
    def _flatten_numbers(args: list[tuple[bool, Any]]) -> list[float]:
        nums: list[float] = []
        for is_range, item in args:
            if is_range:
                for v in item:
                    if isinstance(v, str) and v in _EXCEL_ERRORS:
                        raise ValueError(v)
                    if _is_number(v):
                        nums.append(float(v))
            else:
                if isinstance(item, str) and item in _EXCEL_ERRORS:
                    raise ValueError(item)
                if item is not None and item != "":
                    nums.append(_to_number(item))
        return nums

    def parse_function(self, name: str) -> Any:
        # Short-circuit IF so guarded divisions like IF(B5=0, 0, C5/B5) never divide by zero.
        if name == "IF":
            self.consume("(")
            cond = self.parse_comparison()
            if isinstance(cond, str) and cond in _EXCEL_ERRORS:
                while self.peek() not in {None, ("OP", ")")}:
                    if self.peek() == ("OP", ","):
                        self.consume(",")
                    self._skip_expr_tokens()
                self.consume(")")
                return cond
            cond_bool = _to_bool(cond)
            self.consume(",")
            if cond_bool:
                res = self.parse_comparison()
                if self.peek() == ("OP", ","):
                    self.consume(",")
                    self._skip_expr_tokens()
                self.consume(")")
                return res
            self._skip_expr_tokens()
            if self.peek() == ("OP", ","):
                self.consume(",")
                res = self.parse_comparison()
                self.consume(")")
                return res
            self.consume(")")
            return False

        if name == "IFERROR":
            self.consume("(")
            try:
                first = self.parse_comparison()
                is_err = isinstance(first, str) and first in _EXCEL_ERRORS
            except ValueError:
                first = "#VALUE!"
                is_err = True
            self.consume(",")
            if is_err:
                fallback = self.parse_comparison()
                self.consume(")")
                return fallback
            self._skip_expr_tokens()
            self.consume(")")
            return first

        args = self._collect_args_with_ranges()

        if name == "SUM":
            return sum(self._flatten_numbers(args))
        if name in {"AVERAGE", "AVG"}:
            nums = self._flatten_numbers(args)
            return "#DIV/0!" if not nums else sum(nums) / len(nums)
        if name == "MIN":
            nums = self._flatten_numbers(args)
            return 0 if not nums else min(nums)
        if name == "MAX":
            nums = self._flatten_numbers(args)
            return 0 if not nums else max(nums)
        if name == "COUNT":
            count = 0
            for is_range, item in args:
                vals = item if is_range else [item]
                for v in vals:
                    if _is_number(v):
                        count += 1
            return count
        if name == "COUNTA":
            count = 0
            for is_range, item in args:
                vals = item if is_range else [item]
                for v in vals:
                    if v is not None and v != "":
                        count += 1
            return count
        if name == "PRODUCT":
            nums = self._flatten_numbers(args)
            if not nums:
                return 0
            prod = 1.0
            for x in nums:
                prod *= x
            return prod
        if name == "MEDIAN":
            nums = sorted(self._flatten_numbers(args))
            if not nums:
                return "#NUM!"
            mid = len(nums) // 2
            return nums[mid] if len(nums) % 2 == 1 else (nums[mid - 1] + nums[mid]) / 2.0
        if name == "ROUND":
            if len(args) < 2:
                raise _FormulaEvalSkip("ROUND requires 2 arguments")
            return round(_to_number(args[0][1]), int(_to_number(args[1][1])))
        if name in {"ROUNDUP", "ROUNDDOWN"}:
            if len(args) < 2:
                raise _FormulaEvalSkip(f"{name} requires 2 arguments")
            num = _to_number(args[0][1])
            digits = int(_to_number(args[1][1]))
            factor = 10.0 ** digits
            scaled = num * factor
            if name == "ROUNDUP":
                res = math.ceil(scaled) if scaled >= 0 else math.floor(scaled)
            else:
                res = math.floor(scaled) if scaled >= 0 else math.ceil(scaled)
            return res / factor
        if name == "ABS":
            return abs(_to_number(args[0][1])) if args else 0
        if name == "INT":
            return math.floor(_to_number(args[0][1])) if args else 0
        if name == "MOD":
            if len(args) < 2:
                raise _FormulaEvalSkip("MOD requires 2 arguments")
            divisor = _to_number(args[1][1])
            return "#DIV/0!" if divisor == 0 else _to_number(args[0][1]) % divisor
        if name == "SQRT":
            val = _to_number(args[0][1]) if args else 0.0
            return "#NUM!" if val < 0 else math.sqrt(val)
        if name == "POWER":
            if len(args) < 2:
                raise _FormulaEvalSkip("POWER requires 2 arguments")
            return _to_number(args[0][1]) ** _to_number(args[1][1])
        if name == "AND":
            vals = [v for is_r, it in args for v in (it if is_r else [it]) if v is not None]
            return all(_to_bool(v) for v in vals) if vals else False
        if name == "OR":
            vals = [v for is_r, it in args for v in (it if is_r else [it]) if v is not None]
            return any(_to_bool(v) for v in vals) if vals else False
        if name == "NOT":
            return not _to_bool(args[0][1]) if args else True
        if name == "IFS":
            for idx in range(0, len(args) - 1, 2):
                if _to_bool(args[idx][1]):
                    return args[idx + 1][1]
            return "#N/A"
        if name in {"SUMIF", "COUNTIF", "AVERAGEIF"}:
            if len(args) < 2:
                raise _FormulaEvalSkip(f"{name} requires criteria")
            crit_vals = args[0][1] if args[0][0] else [args[0][1]]
            criteria = args[1][1]
            if name == "COUNTIF":
                return sum(1 for v in crit_vals if _matches_excel_criteria(v, criteria))
            target_vals = (
                (args[2][1] if args[2][0] else [args[2][1]])
                if len(args) >= 3
                else crit_vals
            )
            matched = [
                float(tv)
                for cv, tv in zip(crit_vals, target_vals)
                if _matches_excel_criteria(cv, criteria) and _is_number(tv)
            ]
            if name == "SUMIF":
                return sum(matched)
            return "#DIV/0!" if not matched else sum(matched) / len(matched)
        if name == "LEN":
            return len("" if not args or args[0][1] is None else str(args[0][1]))
        if name in {"CONCAT", "CONCATENATE"}:
            parts = [
                "" if v is None else str(v)
                for is_r, it in args
                for v in (it if is_r else [it])
            ]
            return "".join(parts)
        if name == "UPPER":
            return str(args[0][1] or "").upper() if args else ""
        if name == "LOWER":
            return str(args[0][1] or "").lower() if args else ""
        if name == "TRIM":
            return " ".join(str(args[0][1] or "").split()) if args else ""
        if name == "LEFT":
            s = str(args[0][1] or "") if args else ""
            n = int(_to_number(args[1][1])) if len(args) >= 2 else 1
            return s[: max(0, n)]
        if name == "RIGHT":
            s = str(args[0][1] or "") if args else ""
            n = int(_to_number(args[1][1])) if len(args) >= 2 else 1
            return s[-n:] if n > 0 else ""
        if name == "MID":
            if len(args) < 3:
                raise _FormulaEvalSkip("MID requires 3 arguments")
            s = str(args[0][1] or "")
            start = max(1, int(_to_number(args[1][1]))) - 1
            length = max(0, int(_to_number(args[2][1])))
            return s[start : start + length]
        if name == "HYPERLINK":
            if len(args) >= 2 and args[1][1] is not None:
                return str(args[1][1])
            return str(args[0][1] or "") if args else ""
        raise _FormulaEvalSkip(f"Unsupported Excel function {name!r}")


def evaluate_workbook_formulas(wb: Any) -> dict[str, dict[str, Any]]:
    """Deterministically evaluate standard Excel formulas across an openpyxl Workbook."""
    return _ExcelWorkbookEvaluator(wb).evaluate_all_formulas()


def _resolve_sheet_xml_paths(zf: zipfile.ZipFile) -> dict[str, str]:
    """Map workbook sheet title -> archive member path (e.g. ``xl/worksheets/sheet1.xml``)."""
    try:
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError):
        return {}
    rid_to_target: dict[str, str] = {}
    for rel in rels_root.findall(f"{{{_PKG_REL_NS}}}Relationship"):
        rid = rel.attrib.get("Id")
        target = rel.attrib.get("Target", "")
        if rid and target:
            norm = target.lstrip("/")
            if not norm.startswith("xl/"):
                norm = "xl/" + norm
            rid_to_target[rid] = norm
    mapping: dict[str, str] = {}
    for sheet_el in wb_root.findall(f".//{{{_SPREADSHEET_NS}}}sheet"):
        name = sheet_el.attrib.get("name")
        rid = sheet_el.attrib.get(f"{{{_OFFICE_REL_NS}}}id")
        if name and rid and rid in rid_to_target:
            mapping[name] = rid_to_target[rid]
    return mapping


def _format_ooxml_cached_value(val: Any) -> tuple[Optional[str], str]:
    """Return ``(cell_type_attr_or_None, xml_v_text)`` for OOXML `<c>`/`<v>`."""
    if isinstance(val, bool):
        return "b", "1" if val else "0"
    if isinstance(val, str):
        if val in _EXCEL_ERRORS:
            return "e", val
        return "str", _sanitize_xml_text(val)
    if isinstance(val, int):
        return None, str(val)
    if isinstance(val, float):
        if val.is_integer() and abs(val) < 1e15:
            return None, str(int(val))
        return None, repr(val)
    return "str", _sanitize_xml_text(str(val))


def _inject_cached_values_into_sheet_xml(
    xml_bytes: bytes,
    cached_cells: dict[str, Any],
) -> tuple[bytes, int]:
    """Inject `<v>` cached values next to `<f>` nodes in one worksheet XML."""
    ET.register_namespace("", _SPREADSHEET_NS)
    ET.register_namespace("r", _OFFICE_REL_NS)
    root = ET.fromstring(xml_bytes)
    injected = 0
    c_tag = f"{{{_SPREADSHEET_NS}}}c"
    f_tag = f"{{{_SPREADSHEET_NS}}}f"
    v_tag = f"{{{_SPREADSHEET_NS}}}v"
    for c_el in root.iter(c_tag):
        ref = (c_el.attrib.get("r") or "").upper()
        if ref not in cached_cells:
            continue
        f_el = c_el.find(f_tag)
        if f_el is None:
            continue
        cell_type, v_text = _format_ooxml_cached_value(cached_cells[ref])
        if cell_type is None:
            c_el.attrib.pop("t", None)
        else:
            c_el.attrib["t"] = cell_type
        v_el = c_el.find(v_tag)
        if v_el is None:
            v_el = ET.Element(v_tag)
            f_idx = list(c_el).index(f_el)
            c_el.insert(f_idx + 1, v_el)
        v_el.text = v_text
        injected += 1
    if injected == 0:
        return xml_bytes, 0
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), injected


def populate_xlsx_formula_cache(wb: Any, xlsx_bytes: bytes) -> tuple[bytes, int]:
    """Evaluate formulas in ``wb`` and inject cached `<v>` values into ``xlsx_bytes``."""
    cached_by_sheet = evaluate_workbook_formulas(wb)
    if not cached_by_sheet:
        return xlsx_bytes, 0
    in_buf = io.BytesIO(xlsx_bytes)
    out_buf = io.BytesIO()
    total_injected = 0
    with zipfile.ZipFile(in_buf, "r") as zin:
        sheet_paths = _resolve_sheet_xml_paths(zin)
        path_to_cached: dict[str, dict[str, Any]] = {}
        for sheet_name, cells in cached_by_sheet.items():
            member = sheet_paths.get(sheet_name)
            if member:
                path_to_cached[member] = cells
        if not path_to_cached:
            return xlsx_bytes, 0
        with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                data = zin.read(info.filename)
                if info.filename in path_to_cached:
                    data, count = _inject_cached_values_into_sheet_xml(
                        data, path_to_cached[info.filename]
                    )
                    total_injected += count
                zout.writestr(info, data)
    return (out_buf.getvalue(), total_injected) if total_injected else (xlsx_bytes, 0)


# ── PPTX Builder (16:9 Modern Clean Template) ───────────────────────────────


def _pptx_style_run(run: Any, *, font_name: str, size_pt: float, color_rgb: tuple[int, int, int], bold: bool = False) -> None:
    from pptx.dml.color import RGBColor
    from pptx.oxml.ns import qn
    from pptx.util import Pt

    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.color.rgb = RGBColor(*color_rgb)
    # Set East Asian typeface explicitly so Keynote/PowerPoint/WPS use CJK-safe font.
    rpr = run._r.get_or_add_rPr()
    ea = rpr.find(qn("a:ea"))
    if ea is None:
        from pptx.oxml.xmlchemy import OxmlElement

        ea = OxmlElement("a:ea")
        ea.set("typeface", font_name)
        rpr.append(ea)
    else:
        ea.set("typeface", font_name)


def _pptx_add_chrome(slide: Any, *, prs: Any, theme: dict[str, tuple[int, int, int]], slide_num: int, total_slides: int, font_name: str, is_cover: bool = False) -> None:
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches

    # Subtle clean white canvas
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor(255, 255, 255)

    if is_cover:
        # Left deep accent bar
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(0.45), prs.slide_height)
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor(*theme["primary"])
        bar.line.fill.background()
        # Subtle right geometric wash
        wash = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(10.6), Inches(0), Inches(2.733), prs.slide_height)
        wash.fill.solid()
        wash.fill.fore_color.rgb = RGBColor(*theme["surface"])
        wash.line.fill.background()
    else:
        # Slim top accent stripe
        stripe = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), prs.slide_width, Inches(0.08))
        stripe.fill.solid()
        stripe.fill.fore_color.rgb = RGBColor(*theme["primary"])
        stripe.line.fill.background()
        # Footer slide index
        tb = slide.shapes.add_textbox(Inches(11.6), Inches(6.95), Inches(1.2), Inches(0.35))
        tf = tb.text_frame
        tf.word_wrap = False
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.RIGHT
        r = p.add_run()
        r.text = f"{slide_num} / {total_slides}"
        _pptx_style_run(r, font_name=font_name, size_pt=10, color_rgb=theme["muted"])


def _pptx_add_title_header(
    slide: Any,
    *,
    title_text: str,
    subtitle_text: str,
    theme: dict[str, tuple[int, int, int]],
    font_name: str,
) -> float:
    """Render slide header + adaptive subtitle, returning safe `content_top` in inches."""
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    title_size_pt = 21.0 if _display_width(title_text) > 64 else 24.0

    # Use native title placeholder when available so office_preview recognizes slide title cleanly.
    title_shape = getattr(slide.shapes, "title", None)
    if title_shape is not None:
        title_shape.left = Inches(0.75)
        title_shape.top = Inches(0.38)
        title_shape.width = Inches(11.8)
        title_shape.height = Inches(0.75)
        tf = title_shape.text_frame
        tf.clear()
        tf.word_wrap = True
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = title_text
        _pptx_style_run(r, font_name=font_name, size_pt=title_size_pt, color_rgb=theme["primary"], bold=True)
    else:
        tb = slide.shapes.add_textbox(Inches(0.75), Inches(0.38), Inches(11.8), Inches(0.75))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = title_text
        _pptx_style_run(r, font_name=font_name, size_pt=title_size_pt, color_rgb=theme["primary"], bold=True)

    # Thin divider line under header
    line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.75), Inches(1.18), Inches(11.8), Inches(0.025))
    line.fill.solid()
    line.fill.fore_color.rgb = RGBColor(*theme["border"])
    line.line.fill.background()

    if not subtitle_text:
        return 1.55

    # Adaptive subtitle sizing: scale down font and expand box height for long (60-110+ CJK char) subtitles
    # so downstream tables, charts, and bullet containers never collide with wrapped subtitle lines.
    disp_w = _display_width(subtitle_text)
    if disp_w > 160:
        sub_font_pt = 10.5
    elif disp_w > 100:
        sub_font_pt = 11.5
    else:
        sub_font_pt = 12.5

    # Conservative visual width budget inside an 11.8 in textbox (~835 pt inner width).
    units_per_line = max(20.0, 835.2 / (0.60 * sub_font_pt))
    segments = subtitle_text.splitlines() or [subtitle_text]
    est_lines = sum(max(1, math.ceil(max(_display_width(seg), 1) / units_per_line)) for seg in segments)
    est_lines = min(est_lines, 5)
    line_h_in = (sub_font_pt * 1.38) / 72.0
    sub_height_in = max(0.38, est_lines * line_h_in + 0.14)
    sub_top_in = 1.26

    sb = slide.shapes.add_textbox(Inches(0.75), Inches(sub_top_in), Inches(11.8), Inches(sub_height_in))
    stf = sb.text_frame
    stf.word_wrap = True
    stf.margin_top = Inches(0.03)
    stf.margin_bottom = Inches(0.03)
    sp = stf.paragraphs[0]
    sr = sp.add_run()
    sr.text = subtitle_text
    _pptx_style_run(sr, font_name=font_name, size_pt=sub_font_pt, color_rgb=theme["muted"])

    return max(1.80, sub_top_in + sub_height_in + 0.18)


def _build_pptx_bytes(spec: dict[str, Any], *, title: str = "", subtitle: str = "") -> tuple[bytes, dict[str, Any]]:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    theme_name = str(spec.get("theme") or "navy").strip().lower()
    theme = _PPTX_THEMES.get(theme_name, _PPTX_THEMES["navy"])
    font_name = str(spec.get("font") or _default_cjk_font_name())

    deck_title = str(spec.get("title") or title or "").strip()
    deck_subtitle = str(spec.get("subtitle") or subtitle or "").strip()
    deck_meta = " · ".join(
        part for part in (str(spec.get("author") or "").strip(), str(spec.get("date") or "").strip()) if part
    )

    raw_slides = spec.get("slides")
    slide_specs: list[dict[str, Any]] = [s for s in raw_slides if isinstance(s, dict)] if isinstance(raw_slides, list) else []

    if deck_title and (not slide_specs or str(slide_specs[0].get("layout") or "").lower() != "cover"):
        slide_specs = [
            {
                "layout": "cover",
                "title": deck_title,
                "subtitle": deck_subtitle,
                "meta": deck_meta,
            },
            *slide_specs,
        ]
    if not slide_specs:
        slide_specs = [{"layout": "cover", "title": deck_title or "Presentation", "subtitle": deck_subtitle}]

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Built-in layouts: 0 = Title Slide, 5 = Title Only, 6 = Blank
    title_slide_layout = prs.slide_layouts[0]
    title_only_layout = prs.slide_layouts[5] if len(prs.slide_layouts) > 5 else prs.slide_layouts[-1]

    total = len(slide_specs)
    chart_count = 0
    table_count = 0

    for idx, s_spec in enumerate(slide_specs, start=1):
        layout_kind = str(s_spec.get("layout") or "").strip().lower()
        s_title = str(s_spec.get("title") or "").strip()
        s_subtitle = str(s_spec.get("subtitle") or "").strip()

        if not layout_kind:
            if s_spec.get("chart"):
                layout_kind = "chart"
            elif s_spec.get("table") or (s_spec.get("headers") and s_spec.get("rows")):
                layout_kind = "table"
            elif s_spec.get("agenda") or s_spec.get("toc"):
                layout_kind = "toc"
            else:
                layout_kind = "bullets"

        if layout_kind == "cover":
            slide = prs.slides.add_slide(title_slide_layout)
            _pptx_add_chrome(slide, prs=prs, theme=theme, slide_num=idx, total_slides=total, font_name=font_name, is_cover=True)

            # Style title placeholder
            t_ph = slide.shapes.title
            t_ph.left = Inches(1.1)
            t_ph.top = Inches(2.1)
            t_ph.width = Inches(9.1)
            t_ph.height = Inches(1.6)
            tf = t_ph.text_frame
            tf.clear()
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT
            r = p.add_run()
            r.text = s_title or deck_title or "Presentation"
            _pptx_style_run(r, font_name=font_name, size_pt=38, color_rgb=theme["primary"], bold=True)

            # Accent rule
            rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.1), Inches(3.85), Inches(2.2), Inches(0.06))
            rule.fill.solid()
            rule.fill.fore_color.rgb = RGBColor(*theme["accent"])
            rule.line.fill.background()

            # Subtitle placeholder
            if len(slide.placeholders) > 1:
                sub_ph = slide.placeholders[1]
                sub_ph.left = Inches(1.1)
                sub_ph.top = Inches(4.15)
                sub_ph.width = Inches(9.0)
                sub_ph.height = Inches(1.2)
                stf = sub_ph.text_frame
                stf.clear()
                stf.word_wrap = True
                sp = stf.paragraphs[0]
                sp.alignment = PP_ALIGN.LEFT
                sr = sp.add_run()
                sr.text = s_subtitle or deck_subtitle
                _pptx_style_run(sr, font_name=font_name, size_pt=18, color_rgb=theme["muted"])

            meta_line = str(s_spec.get("meta") or deck_meta or "").strip()
            if meta_line:
                mb = slide.shapes.add_textbox(Inches(1.1), Inches(6.2), Inches(8.5), Inches(0.5))
                mtf = mb.text_frame
                mp = mtf.paragraphs[0]
                mr = mp.add_run()
                mr.text = meta_line
                _pptx_style_run(mr, font_name=font_name, size_pt=12, color_rgb=theme["muted"])
        else:
            slide = prs.slides.add_slide(title_only_layout)
            _pptx_add_chrome(slide, prs=prs, theme=theme, slide_num=idx, total_slides=total, font_name=font_name, is_cover=False)
            content_top_in = _pptx_add_title_header(
                slide,
                title_text=s_title or f"Slide {idx}",
                subtitle_text=s_subtitle,
                theme=theme,
                font_name=font_name,
            )
            content_top = Inches(content_top_in)
            avail_h_in = max(2.2, 6.75 - content_top_in)

            if layout_kind in {"toc", "agenda"}:
                items = s_spec.get("items") or s_spec.get("bullets") or s_spec.get("agenda") or s_spec.get("toc") or []
                items = [str(it).strip() for it in items if str(it).strip()][:8]
                row_h = min(0.72, (avail_h_in - 0.12 * max(len(items) - 1, 0)) / max(len(items), 1))
                row_h = max(0.38, row_h)
                for i_idx, item_text in enumerate(items, start=1):
                    y = content_top + Inches((i_idx - 1) * (row_h + 0.12))
                    badge = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.9), y, Inches(0.62), Inches(row_h))
                    badge.fill.solid()
                    badge.fill.fore_color.rgb = RGBColor(*theme["primary"])
                    badge.line.fill.background()
                    btf = badge.text_frame
                    btf.clear()
                    bp = btf.paragraphs[0]
                    bp.alignment = PP_ALIGN.CENTER
                    br = bp.add_run()
                    br.text = f"{i_idx:02d}"
                    _pptx_style_run(br, font_name=font_name, size_pt=15, color_rgb=(255, 255, 255), bold=True)

                    card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(1.7), y, Inches(10.6), Inches(row_h))
                    card.fill.solid()
                    card.fill.fore_color.rgb = RGBColor(*theme["surface"])
                    card.line.color.rgb = RGBColor(*theme["border"])
                    ctf = card.text_frame
                    ctf.clear()
                    ctf.word_wrap = True
                    cp = ctf.paragraphs[0]
                    cr = cp.add_run()
                    cr.text = item_text
                    _pptx_style_run(cr, font_name=font_name, size_pt=16, color_rgb=theme["ink"], bold=True)

            elif layout_kind == "table":
                tbl_spec = s_spec.get("table") if isinstance(s_spec.get("table"), dict) else s_spec
                headers, rows = _extract_table_rows(tbl_spec)
                col_count = max(len(headers), max((len(r) for r in rows), default=0))
                total_rows = (1 if headers else 0) + len(rows)
                if col_count > 0 and total_rows > 0:
                    tbl_height = Inches(min(avail_h_in, 0.55 * total_rows))
                    shape = slide.shapes.add_table(total_rows, col_count, Inches(0.75), content_top, Inches(11.8), tbl_height)
                    tbl = shape.table
                    row_cursor = 0
                    if headers:
                        for c_idx in range(col_count):
                            cell = tbl.cell(row_cursor, c_idx)
                            cell.fill.solid()
                            cell.fill.fore_color.rgb = RGBColor(*theme["primary"])
                            p = cell.text_frame.paragraphs[0]
                            p.alignment = PP_ALIGN.CENTER
                            r = p.add_run()
                            r.text = headers[c_idx] if c_idx < len(headers) else ""
                            _pptx_style_run(r, font_name=font_name, size_pt=13, color_rgb=(255, 255, 255), bold=True)
                        row_cursor += 1
                    for r_idx, row in enumerate(rows):
                        for c_idx in range(col_count):
                            cell = tbl.cell(row_cursor, c_idx)
                            cell.fill.solid()
                            cell.fill.fore_color.rgb = RGBColor(*theme["surface"]) if r_idx % 2 == 1 else RGBColor(255, 255, 255)
                            p = cell.text_frame.paragraphs[0]
                            r = p.add_run()
                            r.text = row[c_idx] if c_idx < len(row) else ""
                            _pptx_style_run(r, font_name=font_name, size_pt=12, color_rgb=theme["ink"])
                        row_cursor += 1
                    table_count += 1

            elif layout_kind == "chart":
                ch_spec = s_spec.get("chart") if isinstance(s_spec.get("chart"), dict) else {}
                ch_type_str = str(ch_spec.get("type") or "column").strip().lower()
                chart_type_map = {
                    "column": XL_CHART_TYPE.COLUMN_CLUSTERED,
                    "bar": XL_CHART_TYPE.BAR_CLUSTERED,
                    "line": XL_CHART_TYPE.LINE_MARKERS,
                    "pie": XL_CHART_TYPE.PIE,
                }
                xl_type = chart_type_map.get(ch_type_str, XL_CHART_TYPE.COLUMN_CLUSTERED)
                categories = [str(c) for c in (ch_spec.get("categories") or [])]
                series_list = ch_spec.get("series") or []

                takeaway_text = str(s_spec.get("takeaway") or s_spec.get("insight") or s_spec.get("summary") or "").strip()
                raw_insight_bullets = (
                    s_spec.get("bullets") or s_spec.get("insights") or s_spec.get("points") or s_spec.get("items") or []
                )
                insight_bullets = (
                    [str(b).strip() for b in raw_insight_bullets if str(b).strip()]
                    if isinstance(raw_insight_bullets, list)
                    else []
                )
                has_insights = bool(takeaway_text or insight_bullets)
                chart_h_in = min(4.85, avail_h_in)

                if categories and isinstance(series_list, list) and series_list:
                    chart_data = CategoryChartData()
                    chart_data.categories = categories
                    for ser in series_list:
                        if isinstance(ser, dict):
                            s_name = str(ser.get("name") or "Series")
                            s_vals = [float(v) for v in (ser.get("values") or [])]
                            chart_data.add_series(s_name, s_vals)
                    chart_left = Inches(0.75 if has_insights else 0.85)
                    chart_width = Inches(7.45 if has_insights else 11.6)
                    graphic = slide.shapes.add_chart(
                        xl_type, chart_left, content_top, chart_width, Inches(chart_h_in), chart_data
                    )
                    chart_obj = graphic.chart
                    chart_obj.has_legend = len(series_list) > 1 or xl_type == XL_CHART_TYPE.PIE
                    if chart_obj.has_legend:
                        chart_obj.legend.position = XL_LEGEND_POSITION.BOTTOM
                        chart_obj.legend.include_in_layout = False
                    if ch_spec.get("title"):
                        chart_obj.has_title = True
                        chart_obj.chart_title.text_frame.text = str(ch_spec["title"])
                    chart_count += 1

                if has_insights:
                    panel_left = Inches(8.50)
                    panel_w = Inches(4.05)
                    panel_h = Inches(chart_h_in)
                    panel = slide.shapes.add_shape(
                        MSO_SHAPE.ROUNDED_RECTANGLE, panel_left, content_top, panel_w, panel_h
                    )
                    panel.fill.solid()
                    panel.fill.fore_color.rgb = RGBColor(*theme["surface"])
                    panel.line.color.rgb = RGBColor(*theme["border"])

                    accent_bar = slide.shapes.add_shape(
                        MSO_SHAPE.RECTANGLE, panel_left, content_top, Inches(0.08), panel_h
                    )
                    accent_bar.fill.solid()
                    accent_bar.fill.fore_color.rgb = RGBColor(*theme["accent"])
                    accent_bar.line.fill.background()

                    itf = panel.text_frame
                    itf.clear()
                    itf.word_wrap = True
                    itf.margin_left = Inches(0.24)
                    itf.margin_right = Inches(0.18)
                    itf.margin_top = Inches(0.18)
                    itf.margin_bottom = Inches(0.14)

                    has_cjk = any(ord(ch) > 127 for ch in (s_title + takeaway_text + "".join(insight_bullets)))
                    insight_heading = str(
                        s_spec.get("insight_title") or ("核心洞察" if has_cjk else "Key Insights")
                    ).strip()

                    hp = itf.paragraphs[0]
                    hp.space_after = Pt(6)
                    hr = hp.add_run()
                    hr.text = insight_heading
                    _pptx_style_run(hr, font_name=font_name, size_pt=13.5, color_rgb=theme["primary"], bold=True)

                    if takeaway_text:
                        tp = itf.add_paragraph()
                        tp.space_before = Pt(2)
                        tp.space_after = Pt(8)
                        tr = tp.add_run()
                        tr.text = takeaway_text
                        _pptx_style_run(tr, font_name=font_name, size_pt=12.0, color_rgb=theme["accent"], bold=True)

                    bullet_pt = 11.0 if len(insight_bullets) > 4 else 12.0
                    for b_txt in insight_bullets:
                        bp = itf.add_paragraph()
                        bp.space_before = Pt(3)
                        bp.space_after = Pt(6)
                        rd = bp.add_run()
                        rd.text = "•  "
                        _pptx_style_run(rd, font_name=font_name, size_pt=bullet_pt, color_rgb=theme["accent"], bold=True)
                        rb = bp.add_run()
                        rb.text = b_txt
                        _pptx_style_run(rb, font_name=font_name, size_pt=bullet_pt, color_rgb=theme["ink"])

            else:
                # Bullets / content / KPI cards layout
                kpis = s_spec.get("kpis")
                cur_top = content_top
                if isinstance(kpis, list) and kpis:
                    kpis = [k for k in kpis if isinstance(k, dict)][:4]
                    card_w = (11.8 - 0.25 * (len(kpis) - 1)) / len(kpis)
                    for k_idx, kpi in enumerate(kpis):
                        x = Inches(0.75 + k_idx * (card_w + 0.25))
                        card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, cur_top, Inches(card_w), Inches(1.35))
                        card.fill.solid()
                        card.fill.fore_color.rgb = RGBColor(*theme["tint"])
                        card.line.color.rgb = RGBColor(*theme["border"])
                        ktf = card.text_frame
                        ktf.clear()
                        ktf.word_wrap = True
                        kp1 = ktf.paragraphs[0]
                        kr1 = kp1.add_run()
                        kr1.text = str(kpi.get("value") or "")
                        _pptx_style_run(kr1, font_name=font_name, size_pt=24, color_rgb=theme["primary"], bold=True)
                        kp2 = ktf.add_paragraph()
                        kp2.space_before = Pt(4)
                        kr2 = kp2.add_run()
                        kr2.text = str(kpi.get("label") or "")
                        _pptx_style_run(kr2, font_name=font_name, size_pt=11.5, color_rgb=theme["muted"])
                    cur_top = cur_top + Inches(1.65)

                bullets = s_spec.get("bullets") or s_spec.get("points") or s_spec.get("items") or []
                paragraphs = s_spec.get("paragraphs") or []
                if isinstance(s_spec.get("text"), str) and s_spec["text"].strip():
                    paragraphs = [*paragraphs, s_spec["text"].strip()]

                remaining_h = max(Inches(1.2), Inches(6.75) - cur_top)
                tb = slide.shapes.add_textbox(Inches(0.85), cur_top, Inches(11.6), remaining_h)
                tf = tb.text_frame
                tf.clear()
                tf.word_wrap = True
                first_para = True

                for para_text in paragraphs:
                    txt = str(para_text).strip()
                    if not txt:
                        continue
                    p = tf.paragraphs[0] if first_para else tf.add_paragraph()
                    first_para = False
                    p.space_after = Pt(10)
                    r = p.add_run()
                    r.text = txt
                    _pptx_style_run(r, font_name=font_name, size_pt=16, color_rgb=theme["ink"])

                for b_item in bullets:
                    txt = str(b_item).strip()
                    if not txt:
                        continue
                    p = tf.paragraphs[0] if first_para else tf.add_paragraph()
                    first_para = False
                    p.space_before = Pt(4)
                    p.space_after = Pt(10)
                    r_dot = p.add_run()
                    r_dot.text = "•  "
                    _pptx_style_run(r_dot, font_name=font_name, size_pt=16.5, color_rgb=theme["accent"], bold=True)
                    r = p.add_run()
                    r.text = txt
                    _pptx_style_run(r, font_name=font_name, size_pt=16.5, color_rgb=theme["ink"])

        notes_text = str(s_spec.get("notes") or "").strip()
        if notes_text:
            slide.notes_slide.notes_text_frame.text = notes_text

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), {"slide_count": total, "chart_count": chart_count, "table_count": table_count}


# ── PDF Builder (Auto System CJK Font Probing + Clean Fallback) ─────────────


def resolve_pdf_fonts(
    candidates: Optional[Iterable[tuple[str, Optional[str], str]]] = None,
    *,
    allow_cid_fallback: bool = True,
) -> tuple[str, str, bool, str]:
    """Probe macOS/Linux/Windows CJK TrueType fonts, falling back to CID or Helvetica.

    Returns ``(regular_font, bold_font, cjk_enabled, source_description)``.
    """
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    probe_list = list(SYSTEM_CJK_PDF_FONTS if candidates is None else candidates)
    for reg_path, bold_path, tag in probe_list:
        reg_file = Path(reg_path)
        if not reg_file.is_file():
            continue
        cached = _REGISTERED_PDF_FONTS.get(reg_path)
        if cached is not None:
            return cached[0], cached[1], cached[2], reg_path
        try:
            reg_kwargs = {"subfontIndex": 0} if reg_path.lower().endswith(".ttc") else {}
            pdfmetrics.registerFont(TTFont(tag, reg_path, **reg_kwargs))
            bold_name = tag
            if bold_path and Path(bold_path).is_file() and bold_path != reg_path:
                bold_tag = f"{tag}Bold"
                try:
                    b_kwargs = {"subfontIndex": 0} if bold_path.lower().endswith(".ttc") else {}
                    pdfmetrics.registerFont(TTFont(bold_tag, bold_path, **b_kwargs))
                    bold_name = bold_tag
                except Exception:
                    bold_name = tag
            _REGISTERED_PDF_FONTS[reg_path] = (tag, bold_name, True)
            return tag, bold_name, True, reg_path
        except Exception:
            continue

    if allow_cid_fallback:
        try:
            cid_name = "STSong-Light"
            if cid_name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(UnicodeCIDFont(cid_name))
            return cid_name, cid_name, True, "reportlab:STSong-Light"
        except Exception:
            pass

    return "Helvetica", "Helvetica-Bold", False, "builtin:Helvetica"


def _is_cjk_char(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    if (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
        or 0x20000 <= code <= 0x2A6DF
    ):
        return True
    return unicodedata.east_asian_width(ch) in {"W", "F"}


def _tokenize_mixed_pdf_units(units: list[Any]) -> list[tuple[str, list[Any]]]:
    """Group ReportLab `cjkU` glyph units into mixed CJK+English breakable tokens.

    Preserves full ASCII words (never splits `Windows` into `Windo`/`ws`), allows clean
    breaks after `/` in slash-lists and URLs (keeping `//` intact), wraps CJK characters
    naturally, and honors CJK kinsoku rules (no orphan opening punct at line-end, no
    closing punct at line-start).
    """
    raw: list[tuple[str, list[Any]]] = []
    i = 0
    n = len(units)
    while i < n:
        u = units[i]
        if getattr(u.frag, "lineBreak", False):
            raw.append(("break", [u]))
            i += 1
            continue
        ch = str(u)
        if not ch:
            i += 1
            continue
        if ch.isspace():
            sp = [u]
            i += 1
            while i < n and not getattr(units[i].frag, "lineBreak", False) and str(units[i]).isspace():
                sp.append(units[i])
                i += 1
            raw.append(("space", sp))
            continue
        if ch in _PDF_NO_LINE_END:
            raw.append(("open", [u]))
            i += 1
            continue
        if ch in _PDF_NO_LINE_START:
            raw.append(("close", [u]))
            i += 1
            continue
        if _is_cjk_char(ch):
            raw.append(("word", [u]))
            i += 1
            continue
        buf = [u]
        i += 1
        while i < n:
            nu = units[i]
            if getattr(nu.frag, "lineBreak", False):
                break
            nch = str(nu)
            if not nch or nch.isspace() or _is_cjk_char(nch) or nch in _PDF_NO_LINE_END:
                break
            if nch in _PDF_NO_LINE_START:
                nxt_ch = (
                    str(units[i + 1])
                    if (i + 1 < n and not getattr(units[i + 1].frag, "lineBreak", False))
                    else ""
                )
                if nch in ".,:" and nxt_ch and nxt_ch.isascii() and nxt_ch.isalnum():
                    buf.append(nu)
                    i += 1
                    continue
                break
            buf.append(nu)
            i += 1
            if nch in "/\\":
                nxt_ch = str(units[i]) if (i < n and not getattr(units[i].frag, "lineBreak", False)) else ""
                if nxt_ch != nch:
                    break
        raw.append(("word", buf))

    # Apply kinsoku glue: opening punct attaches forward, closing punct attaches backward.
    merged: list[tuple[str, list[Any]]] = []
    pending_open: list[Any] = []
    for kind, toks in raw:
        if kind == "open":
            pending_open.extend(toks)
        elif kind == "word":
            if pending_open:
                merged.append(("word", pending_open + toks))
                pending_open = []
            else:
                merged.append(("word", toks))
        elif kind == "close":
            if pending_open:
                toks = pending_open + toks
                pending_open = []
            if merged and merged[-1][0] == "word":
                merged[-1] = ("word", merged[-1][1] + toks)
            else:
                merged.append(("word", toks))
        else:
            if pending_open:
                merged.append(("word", pending_open))
                pending_open = []
            merged.append((kind, toks))
    if pending_open:
        if merged and merged[-1][0] == "word":
            merged[-1] = ("word", merged[-1][1] + pending_open)
        else:
            merged.append(("word", pending_open))
    return merged


def _compute_pdf_table_col_widths(
    headers: list[str],
    rows: list[list[str]],
    *,
    col_count: int,
    avail_width: float,
    explicit_widths: Any = None,
) -> list[float]:
    """Compute balanced PDF table column widths honoring explicit ratios or content density."""
    if isinstance(explicit_widths, (list, tuple)) and len(explicit_widths) == col_count:
        try:
            nums = [float(x) for x in explicit_widths]
            if all(math.isfinite(x) and x > 0 for x in nums):
                total = sum(nums)
                return [avail_width * (x / total) for x in nums]
        except (TypeError, ValueError):
            pass

    if col_count <= 1:
        return [avail_width]

    weights: list[float] = []
    for c_idx in range(col_count):
        col_max = _display_width(headers[c_idx]) if c_idx < len(headers) else 4
        for row in rows[:40]:
            if c_idx < len(row):
                w = _display_width(row[c_idx])
                if w > col_max:
                    col_max = w
        # Dampened square-root weight gives long description columns breathing room
        # without crushing narrow label/metric columns.
        weights.append(math.sqrt(max(4.0, min(float(col_max), 80.0))))

    total_w = sum(weights) or float(col_count)
    min_col = avail_width / max(float(col_count) * 1.85, 2.0)
    raw_widths = [max(min_col, avail_width * (w / total_w)) for w in weights]
    scale = avail_width / sum(raw_widths)
    return [w * scale for w in raw_widths]


def _build_pdf_bytes(spec: dict[str, Any], *, title: str = "", subtitle: str = "") -> tuple[bytes, dict[str, Any]]:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, LETTER
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.platypus import HRFlowable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.platypus.paragraph import _FUZZ, ParaLines, _handleBulletWidth, cjkU, makeCJKParaLine

    class _MixedCjkParagraph(Paragraph):
        """ReportLab Paragraph with safe mixed CJK + ASCII word-boundary wrapping."""

        def breakLines(self, maxWidths):  # type: ignore[override]
            if not isinstance(maxWidths, (list, tuple)):
                maxWidths = [maxWidths]
            style = self.style
            self.height = 0
            _handleBulletWidth(self.bulletText, style, maxWidths)
            frags = self.frags
            if not frags:
                return ParaLines(
                    kind=0,
                    fontSize=style.fontSize,
                    fontName=style.fontName,
                    textColor=style.textColor,
                    lines=[],
                    ascent=style.fontSize,
                    descent=-0.2 * style.fontSize,
                )
            if hasattr(self, "blPara") and getattr(self, "_splitpara", 0):
                return self.blPara

            auto_leading = getattr(self, "autoLeading", getattr(style, "autoLeading", ""))
            calc_bounds = auto_leading not in ("", "off")

            units: list[Any] = []
            for f in frags:
                if hasattr(f, "lineBreak"):
                    units.append(cjkU("", f, "utf8"))
                    continue
                text = f.text
                if isinstance(text, bytes):
                    text = text.decode("utf8")
                if text:
                    units.extend(cjkU(ch, f, "utf8") for ch in text)

            tokens = _tokenize_mixed_pdf_units(units)
            lines: list[Any] = []
            cur_units: list[Any] = []
            cur_w = 0.0
            pending_space: list[Any] = []
            pending_space_w = 0.0

            def _max_w() -> float:
                idx = len(lines)
                return float(maxWidths[idx] if idx < len(maxWidths) else maxWidths[-1])

            def _flush(*, line_break: bool = False, trailing_space: bool = False) -> None:
                nonlocal cur_units, cur_w, pending_space, pending_space_w
                mw = _max_w()
                if cur_units or line_break:
                    u_list = cur_units if cur_units else [cjkU("", frags[0], "utf8")]
                    fl = makeCJKParaLine(u_list, mw, cur_w, mw - cur_w, line_break, calc_bounds)
                    fl._trailing_space = trailing_space
                    lines.append(fl)
                cur_units = []
                cur_w = 0.0
                pending_space = []
                pending_space_w = 0.0

            for kind, toks in tokens:
                if kind == "break":
                    _flush(line_break=True, trailing_space=False)
                    continue
                tok_w = sum(u.width for u in toks)
                if kind == "space":
                    if cur_units:
                        pending_space.extend(toks)
                        pending_space_w += tok_w
                    continue

                mw = _max_w()
                needed = cur_w + pending_space_w + tok_w
                if needed <= mw + _FUZZ:
                    if pending_space:
                        cur_units.extend(pending_space)
                        cur_w += pending_space_w
                        pending_space = []
                        pending_space_w = 0.0
                    cur_units.extend(toks)
                    cur_w += tok_w
                    continue

                if cur_units:
                    _flush(line_break=False, trailing_space=bool(pending_space))
                    mw = _max_w()
                    if tok_w <= mw + _FUZZ:
                        cur_units.extend(toks)
                        cur_w = tok_w
                        continue

                # Single atomic token wider than an entire line (e.g. long URL in narrow table cell)
                for u in toks:
                    mw = _max_w()
                    if cur_units and cur_w + u.width > mw + _FUZZ:
                        _flush(line_break=False, trailing_space=False)
                    cur_units.append(u)
                    cur_w += u.width

            if cur_units:
                _flush(line_break=False, trailing_space=False)

            return ParaLines(kind=1, lines=lines)

        def _get_split_blParaFunc(self):  # type: ignore[override]
            if self.blPara.kind == 1:

                def _split_clean(bl_para, start, stop):
                    out: list[Any] = []
                    sel = bl_para.lines[start:stop]
                    for idx_l, line in enumerate(sel):
                        out.extend(w.clone() for w in line.words)
                        if idx_l + 1 < len(sel):
                            if getattr(line, "lineBreak", False) and out:
                                br = out[-1].clone()
                                br.lineBreak = True
                                br.text = ""
                                out.append(br)
                            elif getattr(line, "_trailing_space", False) and out:
                                if not out[-1].text.endswith(" "):
                                    out[-1].text += " "
                    return out

                return _split_clean
            return super()._get_split_blParaFunc()

    doc_title, doc_subtitle, blocks = _normalize_doc_blocks(
        spec, default_title=title, default_subtitle=subtitle
    )
    reg_font, bold_font, cjk_enabled, font_source = resolve_pdf_fonts()
    para_cls = _MixedCjkParagraph if cjk_enabled else Paragraph

    page_size_name = str(spec.get("page_size") or "A4").strip().upper()
    page_size = LETTER if page_size_name == "LETTER" else A4
    # Never use blind ReportLab wordWrap="CJK" (it slices ASCII words mid-word like `Windo`/`ws`).
    word_wrap = "LTR"

    primary = colors.HexColor(f"#{_COLOR_PRIMARY_HEX}")
    accent = colors.HexColor(f"#{_COLOR_ACCENT_HEX}")
    ink = colors.HexColor(f"#{_COLOR_INK_HEX}")
    muted = colors.HexColor(f"#{_COLOR_MUTED_HEX}")
    zebra = colors.HexColor(f"#{_COLOR_ZEBRA_HEX}")
    callout_bg = colors.HexColor(f"#{_COLOR_CALLOUT_HEX}")
    border_c = colors.HexColor(f"#{_COLOR_BORDER_HEX}")

    footer_left_text = _sanitize_xml_text(str(spec.get("footer") or "")).strip()

    class _NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._saved_page_states: list[dict[str, Any]] = []

        def showPage(self) -> None:
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            total_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_footer(total_pages)
                super().showPage()
            super().save()

        def _draw_footer(self, total_pages: int) -> None:
            pw = float(self._pagesize[0])
            self.saveState()
            self.setStrokeColor(border_c)
            self.setLineWidth(0.4)
            self.line(20 * mm, 14.5 * mm, pw - 20 * mm, 14.5 * mm)
            self.setFont(reg_font, 8.5)
            self.setFillColor(muted)
            page_label = (
                f"第 {self._pageNumber} 页 / 共 {total_pages} 页"
                if cjk_enabled
                else f"Page {self._pageNumber} / {total_pages}"
            )
            if footer_left_text:
                self.drawString(20 * mm, 10.2 * mm, footer_left_text[:80])
                self.drawRightString(pw - 20 * mm, 10.2 * mm, page_label)
            else:
                self.drawCentredString(pw / 2.0, 10.2 * mm, page_label)
            self.restoreState()

    title_style = ParagraphStyle(
        "KDNATitle",
        fontName=bold_font,
        fontSize=20,
        leading=26,
        textColor=primary,
        spaceAfter=4,
        wordWrap=word_wrap,
    )
    subtitle_style = ParagraphStyle(
        "KDNASubtitle",
        fontName=reg_font,
        fontSize=11,
        leading=16,
        textColor=muted,
        spaceAfter=8,
        wordWrap=word_wrap,
    )
    heading_styles = {
        1: ParagraphStyle(
            "KDNAH1",
            fontName=bold_font,
            fontSize=14.5,
            leading=20,
            textColor=primary,
            spaceBefore=12,
            spaceAfter=5,
            keepWithNext=True,
            wordWrap=word_wrap,
        ),
        2: ParagraphStyle(
            "KDNAH2",
            fontName=bold_font,
            fontSize=12.5,
            leading=18,
            textColor=primary,
            spaceBefore=10,
            spaceAfter=4,
            keepWithNext=True,
            wordWrap=word_wrap,
        ),
        3: ParagraphStyle(
            "KDNAH3",
            fontName=bold_font,
            fontSize=11,
            leading=16,
            textColor=ink,
            spaceBefore=8,
            spaceAfter=3,
            keepWithNext=True,
            wordWrap=word_wrap,
        ),
    }
    body_style = ParagraphStyle(
        "KDNABody",
        fontName=reg_font,
        fontSize=10,
        leading=15.5,
        textColor=ink,
        spaceAfter=6,
        wordWrap=word_wrap,
    )
    bullet_style = ParagraphStyle(
        "KDNABullet",
        fontName=reg_font,
        fontSize=10,
        leading=15,
        textColor=ink,
        leftIndent=14,
        firstLineIndent=-10,
        spaceAfter=3.5,
        wordWrap=word_wrap,
    )
    table_caption_style = ParagraphStyle(
        "KDNATblCaption",
        fontName=bold_font,
        fontSize=9.6,
        leading=14,
        textColor=primary,
        spaceBefore=4,
        spaceAfter=3,
        keepWithNext=True,
        wordWrap=word_wrap,
    )
    cell_hdr_style = ParagraphStyle(
        "KDNATblHdr",
        fontName=bold_font,
        fontSize=9.2,
        leading=13,
        textColor=colors.white,
        wordWrap=word_wrap,
    )
    cell_body_style = ParagraphStyle(
        "KDNATblBody",
        fontName=reg_font,
        fontSize=9.2,
        leading=13.5,
        textColor=ink,
        wordWrap=word_wrap,
    )
    callout_title_style = ParagraphStyle(
        "KDNACalloutTitle",
        fontName=bold_font,
        fontSize=10.2,
        leading=14.5,
        textColor=primary,
        spaceAfter=2,
        wordWrap=word_wrap,
    )
    callout_style = ParagraphStyle(
        "KDNACallout",
        fontName=reg_font,
        fontSize=9.8,
        leading=14.5,
        textColor=ink,
        wordWrap=word_wrap,
    )

    story: list[Any] = []
    if doc_title:
        story.append(para_cls(_xml_escape(doc_title), title_style))
    if doc_subtitle:
        story.append(para_cls(_xml_escape(doc_subtitle), subtitle_style))
    if doc_title or doc_subtitle:
        story.append(HRFlowable(width="100%", thickness=1.2, color=accent, spaceAfter=10))

    avail_width = page_size[0] - 40 * mm
    table_count = 0

    for blk in blocks:
        btype = _sanitize_xml_text(str(blk.get("type") or "paragraph")).strip().lower()
        if btype == "heading":
            txt = _sanitize_xml_text(str(blk.get("text") or "")).strip()
            if txt:
                lvl = max(1, min(_safe_int(blk.get("level")) or 1, 3))
                story.append(para_cls(_xml_escape(txt), heading_styles[lvl]))
        elif btype in {"bullets", "list", "bullet_list"}:
            for item in blk.get("items") or blk.get("bullets") or []:
                txt = _sanitize_xml_text(str(item)).strip()
                if txt:
                    story.append(para_cls(f"•  {_xml_escape(txt)}", bullet_style))
            story.append(Spacer(1, 3))
        elif btype in {"numbered", "ordered", "numbered_list"}:
            for idx_n, item in enumerate(blk.get("items") or [], start=1):
                txt = _sanitize_xml_text(str(item)).strip()
                if txt:
                    story.append(para_cls(f"{idx_n}.  {_xml_escape(txt)}", bullet_style))
            story.append(Spacer(1, 3))
        elif btype == "callout":
            c_title = _sanitize_xml_text(str(blk.get("title") or blk.get("heading") or blk.get("label") or "")).strip()
            txt = _sanitize_xml_text(str(blk.get("text") or blk.get("body") or blk.get("content") or "")).strip()
            if c_title or txt:
                cell_flowables: list[Any] = []
                if c_title:
                    cell_flowables.append(para_cls(_xml_escape(c_title), callout_title_style))
                if txt:
                    cell_flowables.append(para_cls(_xml_escape(txt), callout_style))
                box = Table([[cell_flowables]], colWidths=[avail_width])
                box.setStyle(
                    TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, -1), callout_bg),
                            ("LINEBEFORE", (0, 0), (0, -1), 3, accent),
                            ("TOPPADDING", (0, 0), (-1, -1), 7),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                            ("LEFTPADDING", (0, 0), (-1, -1), 10),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                        ]
                    )
                )
                story.append(box)
                story.append(Spacer(1, 7))
        elif btype == "table":
            headers, rows = _extract_table_rows(blk)
            col_count = max(len(headers), max((len(r) for r in rows), default=0))
            if col_count == 0:
                continue
            tbl_caption = _sanitize_xml_text(str(blk.get("title") or blk.get("caption") or "")).strip()
            if tbl_caption:
                story.append(para_cls(_xml_escape(tbl_caption), table_caption_style))
            tdata: list[list[Any]] = []
            if headers:
                tdata.append(
                    [para_cls(_xml_escape(headers[c] if c < len(headers) else ""), cell_hdr_style) for c in range(col_count)]
                )
            for row in rows:
                tdata.append(
                    [para_cls(_xml_escape(row[c] if c < len(row) else ""), cell_body_style) for c in range(col_count)]
                )
            col_widths = _compute_pdf_table_col_widths(
                headers,
                rows,
                col_count=col_count,
                avail_width=avail_width,
                explicit_widths=blk.get("col_widths"),
            )
            tbl = Table(tdata, colWidths=col_widths, repeatRows=1 if headers else 0)
            style_cmds: list[tuple[Any, ...]] = [
                ("GRID", (0, 0), (-1, -1), 0.4, border_c),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
            if headers:
                style_cmds.append(("BACKGROUND", (0, 0), (-1, 0), primary))
            start_data = 1 if headers else 0
            for r_idx in range(start_data, len(tdata)):
                if (r_idx - start_data) % 2 == 1:
                    style_cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), zebra))
            tbl.setStyle(TableStyle(style_cmds))
            story.append(tbl)
            story.append(Spacer(1, 8))
            table_count += 1
        elif btype == "page_break":
            story.append(PageBreak())
        else:
            txt = _sanitize_xml_text(str(blk.get("text") or blk.get("content") or "")).strip()
            if txt:
                story.append(para_cls(_xml_escape(txt), body_style))

    if not story:
        story.append(para_cls(_xml_escape(doc_title or "Document"), body_style))

    buf = io.BytesIO()
    pdf = SimpleDocTemplate(
        buf,
        pagesize=page_size,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=21 * mm,
        title=doc_title or "Document",
    )
    pdf.build(story, canvasmaker=_NumberedCanvas)
    return buf.getvalue(), {
        "font_used": reg_font,
        "bold_font_used": bold_font,
        "font_source": font_source,
        "cjk_enabled": cjk_enabled,
        "table_count": table_count,
    }


# ── Post-Write Self-Check & XLSX Reader ─────────────────────────────────────


def _verify_written_file(target: Path, ext: str, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Post-write closed-loop readability verification."""
    if ext in {".docx", ".pptx", ".xlsx"}:
        preview = extract_office_preview_file(target, include_sha256=expected_sha256 is not None)
        if expected_sha256 is not None and preview.get("sha256") != expected_sha256:
            raise DocxInPlaceConflict()
        if ext == ".docx":
            stats = preview.get("stats") or {}
            return {
                "ok": True,
                "kind": "docx",
                "blocks": len(preview.get("blocks") or []),
                "paragraphs": int(stats.get("paragraphs", 0)),
                "tables": int(stats.get("tables", 0)),
                "characters": int(stats.get("characters", 0)),
                "truncated": bool(preview.get("truncated", False)),
            }
        if ext == ".pptx":
            slides = preview.get("slides") or []
            return {
                "ok": True,
                "kind": "pptx",
                "slide_count": int(preview.get("slide_count", len(slides))),
                "titles": [str(s.get("title") or "") for s in slides],
                "tables": sum(len(s.get("tables") or []) for s in slides),
                "truncated": bool(preview.get("truncated", False)),
            }
        sheets = preview.get("sheets") or []
        stats = preview.get("stats") or {}
        return {
            "ok": True,
            "kind": "xlsx",
            "sheet_count": int(preview.get("sheet_count", len(sheets))),
            "sheets": [str(s.get("name") or "") for s in sheets],
            "rows": int(stats.get("rows", 0)),
            "cells": int(stats.get("cells", 0)),
            "formulas": int(stats.get("formulas", 0)),
            "truncated": bool(preview.get("truncated", False)),
        }

    # PDF verification via pypdf.PdfReader (opened with O_NOFOLLOW)
    from pypdf import PdfReader

    raw = _read_regular_file_nofollow(target)
    reader = PdfReader(io.BytesIO(raw))
    page_texts = [(page.extract_text() or "") for page in reader.pages]
    combined = "\n".join(page_texts).strip()
    return {
        "ok": True,
        "kind": "pdf",
        "page_count": len(reader.pages),
        "characters": len(combined),
        "sample_text": combined[:200],
    }


def _read_xlsx_structured(
    target: Path,
    *,
    display_path: str,
    sheet: Optional[str] = None,
    max_rows: int = _DEFAULT_READ_ROWS,
    max_cols: int = _DEFAULT_READ_COLS,
) -> dict[str, Any]:
    """Safely read `.xlsx` sheet names, formulas, and values.

    Single-read TOCTOU-free pipeline: reads the target file once with ``O_NOFOLLOW`` into
    memory, validates those exact bytes via ``extract_office_preview_bytes`` (rejecting
    duplicate ZIP entries, Zip-Bombs across ALL ``.xml``/``.rels`` entries, and C-layer
    Expat XXE), then passes the exact verified in-memory buffer to ``openpyxl``.
    """
    raw_bytes = _read_regular_file_nofollow(target, max_bytes=MAX_ARCHIVE_BYTES)
    # Fail-closed security & integrity gate on the exact in-memory bytes BEFORE openpyxl.
    extract_office_preview_bytes(raw_bytes, filename=target.name)

    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    row_cap = max(1, min(int(max_rows or _DEFAULT_READ_ROWS), _MAX_READ_ROWS))
    col_cap = max(1, min(int(max_cols or _DEFAULT_READ_COLS), _MAX_READ_COLS))

    wb_f = load_workbook(io.BytesIO(raw_bytes), data_only=False, read_only=True)
    wb_v = load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
    try:
        all_names = list(wb_f.sheetnames)
        if sheet is not None and str(sheet).strip():
            want = str(sheet).strip()
            if want not in wb_f.sheetnames:
                return {
                    "ok": False,
                    "code": "sheet_not_found",
                    "error": f"Sheet {want!r} not found. Available sheets: {all_names}",
                    "sheet_names": all_names,
                }
            target_names = [want]
        else:
            target_names = all_names

        out_sheets: list[dict[str, Any]] = []
        total_rows_all = 0
        total_formulas_all = 0

        for name in target_names:
            ws_f = wb_f[name]
            ws_v = wb_v[name]
            rows_out: list[list[Any]] = []
            row_numbers: list[int] = []
            formulas_out: list[dict[str, Any]] = []
            number_formats: dict[str, list[str]] = {}
            sheet_truncated = False
            max_seen_cols = 0

            # Only materialize styled cells in the existing column window.
            # The value iterator still reports the worksheet's full row width.
            f_iter = ws_f.iter_rows(max_col=col_cap)
            v_iter = ws_v.iter_rows(values_only=True)

            for r_idx, (f_row, v_row) in enumerate(zip(f_iter, v_iter), start=1):
                if len(rows_out) >= row_cap:
                    sheet_truncated = True
                    break
                width = len(v_row)
                if width > col_cap:
                    sheet_truncated = True
                    width = col_cap
                row_vals: list[Any] = []
                row_has_content = False
                for c_idx in range(width):
                    f_cell = f_row[c_idx]
                    f_val = f_cell.value
                    v_val = v_row[c_idx]
                    is_formula = isinstance(f_val, str) and f_val.startswith("=")
                    if is_formula:
                        coord = f"{get_column_letter(c_idx + 1)}{r_idx}"
                        formulas_out.append(
                            {
                                "cell": coord,
                                "formula": f_val,
                                "value": v_val,
                            }
                        )
                        display_val = v_val if v_val is not None else f_val
                    else:
                        display_val = v_val if v_val is not None else f_val
                    if display_val is not None and display_val != "":
                        row_has_content = True
                        if f_cell.data_type in {"n", "d", "f"}:
                            try:
                                format_code = f_cell.number_format
                            except IndexError:
                                # A missing style must not make the cell value unreadable.
                                format_code = None
                            if format_code is not None:
                                number_formats.setdefault(format_code, []).append(f_cell.coordinate)
                    row_vals.append(display_val)
                while row_vals and (row_vals[-1] is None or row_vals[-1] == ""):
                    row_vals.pop()
                if row_has_content:
                    rows_out.append(row_vals)
                    row_numbers.append(r_idx)
                    if len(row_vals) > max_seen_cols:
                        max_seen_cols = len(row_vals)

            total_rows_all += len(rows_out)
            total_formulas_all += len(formulas_out)
            out_sheets.append(
                {
                    "name": name,
                    "row_count": len(rows_out),
                    "col_count": max_seen_cols,
                    "rows": rows_out,
                    "row_numbers": row_numbers,
                    "number_formats": number_formats,
                    "formulas": formulas_out,
                    "formula_count": len(formulas_out),
                    "truncated": sheet_truncated,
                }
            )

        return {
            "ok": True,
            "action": "read_xlsx",
            "path": display_path,
            "sheet_names": all_names,
            "sheets": out_sheets,
            "stats": {
                "sheets": len(out_sheets),
                "rows": total_rows_all,
                "formulas": total_formulas_all,
            },
        }
    finally:
        wb_f.close()
        wb_v.close()


def _extract_docx_comments_from_bytes(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Extract Word comments safely from validated OOXML bytes (``word/comments.xml``)."""
    comments: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        if "word/comments.xml" not in zf.namelist():
            return comments
        xml_bytes = zf.read("word/comments.xml")
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", xml_bytes, re.IGNORECASE):
        raise OfficePreviewError("unsafe_xml", "XML DOCTYPE/ENTITY declarations are not allowed.")
    root = ET.fromstring(xml_bytes)
    w_comment = f"{{{_WORD_NS}}}comment"
    w_t = f"{{{_WORD_NS}}}t"
    for el in root.findall(w_comment):
        cid = el.attrib.get(f"{{{_WORD_NS}}}id") or el.attrib.get("id") or ""
        author = el.attrib.get(f"{{{_WORD_NS}}}author") or el.attrib.get("author") or ""
        date = el.attrib.get(f"{{{_WORD_NS}}}date") or el.attrib.get("date") or ""
        text = "".join(t.text or "" for t in el.iter(w_t)).strip()
        comments.append(
            {
                "id": cid,
                "author": author,
                "date": date,
                "text": text,
            }
        )
    return comments


_DOCX_HEADING_LEVEL_RE = re.compile(r"^(?:heading|标题)\s*([1-9])$", re.IGNORECASE)


def _read_docx_structured(
    target: Path,
    *,
    display_path: str,
) -> dict[str, Any]:
    """Safely read `.docx` structure: preview blocks + python-docx headings, paragraphs,
    tables, styles, and comments (TOCTOU-verified against the same archive digest)."""
    preview = extract_office_preview_file(
        target, include_docx_locations=True, include_sha256=True
    )
    raw_bytes = _read_regular_file_nofollow(target, max_bytes=MAX_ARCHIVE_BYTES)
    raw_sha = hashlib.sha256(raw_bytes).hexdigest()
    if raw_sha != preview.get("sha256"):
        # Re-validate exact bytes read if the file rotated between preview and python-docx read.
        extract_office_preview_bytes(raw_bytes, filename=target.name, validate_docx_package=True)
    else:
        extract_office_preview_bytes(raw_bytes, filename=target.name, validate_docx_package=True)

    from docx import Document

    doc = Document(io.BytesIO(raw_bytes))
    headings: list[dict[str, Any]] = []
    paragraphs: list[dict[str, Any]] = []
    tables_out: list[dict[str, Any]] = []
    styles_used: set[str] = set()

    for p_idx, para in enumerate(doc.paragraphs, start=1):
        style_name = str(getattr(getattr(para, "style", None), "name", "") or "").strip()
        text = (para.text or "").strip()
        if style_name:
            styles_used.add(style_name)
        if not text:
            continue
        paragraphs.append(
            {
                "paragraph_number": p_idx,
                "text": text,
                "style": style_name,
            }
        )
        m = _DOCX_HEADING_LEVEL_RE.match(style_name)
        if m:
            headings.append(
                {
                    "level": int(m.group(1)),
                    "text": text,
                    "paragraph_number": p_idx,
                    "style": style_name,
                }
            )
        elif style_name.lower() == "title":
            headings.append(
                {
                    "level": 0,
                    "text": text,
                    "paragraph_number": p_idx,
                    "style": style_name,
                }
            )

    for t_idx, table in enumerate(doc.tables, start=1):
        t_style = str(getattr(getattr(table, "style", None), "name", "") or "").strip()
        if t_style:
            styles_used.add(t_style)
        rows_data: list[list[str]] = []
        max_cols = 0
        for row in table.rows:
            vals = [(cell.text or "").strip() for cell in row.cells]
            if len(vals) > max_cols:
                max_cols = len(vals)
            rows_data.append(vals)
        tables_out.append(
            {
                "table_number": t_idx,
                "style": t_style,
                "row_count": len(rows_data),
                "col_count": max_cols,
                "rows": rows_data,
            }
        )

    comments = _extract_docx_comments_from_bytes(raw_bytes)

    return {
        "ok": True,
        "action": "read_docx",
        "path": display_path,
        "source": "current_workspace_file",
        "sha256": raw_sha,
        **preview,
        "headings": headings,
        "paragraphs": paragraphs,
        "tables": tables_out,
        "styles": sorted(styles_used),
        "comments": comments,
    }


def _read_pptx_structured(
    target: Path,
    *,
    display_path: str,
    max_slides: int = _MAX_READ_SLIDES,
) -> dict[str, Any]:
    """Safely read `.pptx` slides, titles, shapes, tables, and speaker notes via python-pptx."""
    raw_bytes = _read_regular_file_nofollow(target, max_bytes=MAX_ARCHIVE_BYTES)
    extract_office_preview_bytes(raw_bytes, filename=target.name)

    from pptx import Presentation

    prs = Presentation(io.BytesIO(raw_bytes))
    slide_cap = max(1, min(int(max_slides or _MAX_READ_SLIDES), _MAX_READ_SLIDES))
    total_slides = len(prs.slides)
    truncated = total_slides > slide_cap

    slides_out: list[dict[str, Any]] = []
    total_shapes = 0
    total_tables = 0
    notes_count = 0

    for s_idx, slide in enumerate(prs.slides, start=1):
        if s_idx > slide_cap:
            break
        title_text = ""
        if slide.shapes.title is not None:
            title_text = (slide.shapes.title.text or "").strip()

        shapes_out: list[dict[str, Any]] = []
        tables_out: list[dict[str, Any]] = []
        for shape in slide.shapes:
            shape_name = str(getattr(shape, "name", "") or "")
            shape_type = str(getattr(shape, "shape_type", "") or "")
            if getattr(shape, "has_table", False):
                tbl = shape.table
                rows_data = [
                    [(cell.text or "").strip() for cell in row.cells]
                    for row in tbl.rows
                ]
                tables_out.append(
                    {
                        "shape_name": shape_name,
                        "row_count": len(rows_data),
                        "col_count": max((len(r) for r in rows_data), default=0),
                        "rows": rows_data,
                    }
                )
                total_tables += 1
                continue
            if getattr(shape, "has_text_frame", False) and shape.text_frame is not None:
                text = (shape.text_frame.text or "").strip()
                if text:
                    if not title_text and getattr(shape, "is_placeholder", False):
                        try:
                            ph_type = str(shape.placeholder_format.type)
                            if "TITLE" in ph_type.upper():
                                title_text = text
                        except Exception:
                            pass
                    shapes_out.append(
                        {
                            "name": shape_name,
                            "shape_type": shape_type,
                            "text": text,
                        }
                    )
                    total_shapes += 1

        notes_text = ""
        if getattr(slide, "has_notes_slide", False):
            try:
                nf = slide.notes_slide.notes_text_frame
                if nf is not None:
                    notes_text = (nf.text or "").strip()
            except Exception:
                notes_text = ""
        if notes_text:
            notes_count += 1

        slides_out.append(
            {
                "slide_number": s_idx,
                "title": title_text,
                "shapes": shapes_out,
                "tables": tables_out,
                "notes": notes_text,
            }
        )

    return {
        "ok": True,
        "action": "read_pptx",
        "path": display_path,
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "slide_count": total_slides,
        "slides": slides_out,
        "stats": {
            "slides": len(slides_out),
            "shapes": total_shapes,
            "tables": total_tables,
            "notes": notes_count,
        },
        "truncated": truncated,
    }


def _read_pdf_structured(
    target: Path,
    *,
    display_path: str,
    max_pages: int = _MAX_READ_PDF_PAGES,
) -> dict[str, Any]:
    """Safely read `.pdf` page-indexed text and document metadata via pypdf."""
    raw_bytes = _read_regular_file_nofollow(target, max_bytes=MAX_ARCHIVE_BYTES)
    if not raw_bytes:
        return {
            "ok": False,
            "code": "corrupt_pdf",
            "error": "PDF file is empty.",
        }

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    if reader.is_encrypted:
        try:
            decrypted = reader.decrypt("")
        except Exception:
            decrypted = 0
        if not decrypted:
            return {
                "ok": False,
                "code": "pdf_encrypted",
                "error": "PDF is password-protected and cannot be read without a password.",
            }

    raw_meta = reader.metadata or {}
    meta_fields = (
        ("title", "/Title"),
        ("author", "/Author"),
        ("subject", "/Subject"),
        ("creator", "/Creator"),
        ("producer", "/Producer"),
        ("creation_date", "/CreationDate"),
        ("modification_date", "/ModDate"),
    )
    metadata: dict[str, str] = {}
    for key, pdf_key in meta_fields:
        val = getattr(raw_meta, key, None) if hasattr(raw_meta, key) else None
        if val is None and hasattr(raw_meta, "get"):
            val = raw_meta.get(pdf_key)
        if val is not None:
            text = str(val).strip()
            if text:
                metadata[key] = text

    total_pages = len(reader.pages)
    page_cap = max(1, min(int(max_pages or _MAX_READ_PDF_PAGES), _MAX_READ_PDF_PAGES))
    pages_out: list[dict[str, Any]] = []
    total_chars = 0
    truncated = total_pages > page_cap

    for idx, page in enumerate(reader.pages[:page_cap], start=1):
        text = (page.extract_text() or "").strip()
        if total_chars + len(text) > _MAX_READ_PDF_CHARS:
            remaining = max(0, _MAX_READ_PDF_CHARS - total_chars)
            text = text[:remaining]
            truncated = True
            pages_out.append({"page": idx, "text": text, "char_count": len(text)})
            total_chars += len(text)
            break
        pages_out.append({"page": idx, "text": text, "char_count": len(text)})
        total_chars += len(text)

    return {
        "ok": True,
        "action": "read_pdf",
        "path": display_path,
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "page_count": total_pages,
        "metadata": metadata,
        "pages": pages_out,
        "stats": {
            "pages": total_pages,
            "returned_pages": len(pages_out),
            "total_chars": total_chars,
        },
        "truncated": truncated,
    }


read_docx_structured = _read_docx_structured
read_xlsx_structured = _read_xlsx_structured
read_pptx_structured = _read_pptx_structured
read_pdf_structured = _read_pdf_structured


# ── Tool Schema & Factory ───────────────────────────────────────────────────

_OFFICE_DOCUMENT_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "office_document",
        "description": (
            "Word/docx, Excel/xlsx, PowerPoint/pptx, PDF.\n"
            "read_docx/read_xlsx/read_pptx/read_pdf: structured read. replace_docx_text: exact edits."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [*_WRITE_ACTIONS, *_READ_ACTIONS],
                },
                "path": {
                    "type": "string",
                    "description": "Authorized path.",
                },
                "title": {"type": "string"},
                "subtitle": {"type": "string"},
                "spec": {
                    "type": "object",
                    "description": (
                        "replace_docx_text {source_path,source_sha256?,replacements:"
                        "[{paragraph_number,old,new}|{table_number,row_number,cell_number,old,new}]}. "
                        f"1..{MAX_DOCX_REPLACEMENTS} edits, 1-based locators, old unique in one run. "
                        "Same writable path needs read_docx sha256. Else new path (incl. read-only). "
                        "docx/pdf {blocks:[{type,title,text,items,headers,rows}],"
                        "sections:[{heading,paragraphs,bullets,callout,table|tables}],page_size}. "
                        "xlsx {sheets:[{name,title,headers,rows,summary_row,number_formats,row_formats,cell_formats,"
                        "charts:[{type:bar|line,title,category_col,data_cols,row_start,row_end,category_row,series_rows,position}]}]}; "
                        "pptx {theme,slides:[{layout,title,subtitle,bullets,takeaway,kpis,table,chart,notes}]}."
                    ),
                },
                "sheet": {
                    "type": "string",
                    "description": "read_xlsx sheet.",
                },
                "max_rows": {
                    "type": "integer",
                    "description": f"read_xlsx rows (default {_DEFAULT_READ_ROWS}, cap {_MAX_READ_ROWS}).",
                },
            },
            "required": ["action", "path"],
        },
    },
}


def office_document_tools(roots: Optional[Iterable[Any]]) -> list:
    """Build the workspace-scoped `office_document` tool over a live roots list."""

    def resolve_file(path: str) -> Path:
        return _resolve_rooted(_root_pairs(roots), path)

    def office_document(
        action: str,
        path: str,
        title: str = "",
        subtitle: str = "",
        spec: Optional[dict[str, Any]] = None,
        sheet: Optional[str] = None,
        max_rows: int = _DEFAULT_READ_ROWS,
        max_pages: int = _MAX_READ_PDF_PAGES,
        max_slides: int = _MAX_READ_SLIDES,
    ) -> dict[str, Any]:
        act = str(action or "").strip().lower()
        if act not in SUPPORTED_ACTIONS:
            return {
                "ok": False,
                "code": "unsupported_action",
                "error": f"Unsupported action {action!r}. Must be one of {sorted(SUPPORTED_ACTIONS)}.",
            }

        is_write = act in _WRITE_ACTIONS
        expected_ext = _WRITE_ACTIONS[act] if is_write else _READ_ACTIONS[act]
        payload_spec = dict(spec) if isinstance(spec, dict) else {}

        try:
            target, matched_root, display_path = _resolve_office_target(
                roots,
                path,
                expected_ext=expected_ext,
                require_writable=is_write,
            )
        except _OfficeSecurityError as exc:
            return {
                "ok": False,
                "refused": True,
                "code": exc.code,
                "error": exc.message,
            }
        except ValueError as exc:
            return {
                "ok": False,
                "code": "invalid_path",
                "error": str(exc),
            }

        if not is_write:
            try:
                if act == "read_docx":
                    return _read_docx_structured(target, display_path=display_path)
                if act == "read_pptx":
                    return _read_pptx_structured(
                        target, display_path=display_path, max_slides=max_slides
                    )
                if act == "read_pdf":
                    return _read_pdf_structured(
                        target, display_path=display_path, max_pages=max_pages
                    )
                return _read_xlsx_structured(
                    target,
                    display_path=display_path,
                    sheet=sheet,
                    max_rows=max_rows,
                )
            except _OfficeSecurityError as exc:
                return {"ok": False, "refused": True, "code": exc.code, "error": exc.message}
            except OfficePreviewError as exc:
                return exc.to_payload()
            except FileNotFoundError as exc:
                return {"ok": False, "code": "file_not_found", "error": str(exc)}
            except Exception as exc:
                return {"ok": False, "code": "read_failed", "error": f"Failed to read {expected_ext}: {exc}"}

        # Write actions: build bytes in memory, atomically write, then run closed-loop self-check.
        extra_meta: dict[str, Any] = {}
        word_revision = act == "replace_docx_text"
        in_place_sha256 = None
        try:
            if word_revision:
                raw_bytes, replacements, in_place_sha256 = _build_docx_revision(roots, payload_spec, target)
            elif act == "create_docx":
                raw_bytes = _build_docx_bytes(payload_spec, title=title, subtitle=subtitle)
            elif act == "create_xlsx":
                raw_bytes, extra_meta = _build_xlsx_bytes(payload_spec, title=title)
            elif act == "create_pptx":
                raw_bytes, extra_meta = _build_pptx_bytes(payload_spec, title=title, subtitle=subtitle)
            else:  # create_pdf
                raw_bytes, extra_meta = _build_pdf_bytes(payload_spec, title=title, subtitle=subtitle)

            written_sha256 = None
            if in_place_sha256 is not None:
                current_target, _, _ = _resolve_office_target(
                    roots, path, expected_ext=expected_ext, require_writable=True,
                )
                if current_target != target:
                    raise DocxInPlaceConflict()
                replace_docx_in_place(target, raw_bytes, expected_sha256=in_place_sha256)
                written_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            else:
                allowed_roots = tuple(root for root, _ in _root_pairs(roots))
                _atomic_write_bytes(
                    target,
                    raw_bytes,
                    matched_root=matched_root,
                    allowed_roots=allowed_roots,
                    new_only=word_revision,
                )
            verification = _verify_written_file(target, expected_ext, expected_sha256=written_sha256)
            if word_revision:
                verification["replacements"] = replacements
                extra_meta["update_mode"] = "in_place" if in_place_sha256 is not None else "new_copy"
                extra_meta["sha256"] = written_sha256 or hashlib.sha256(raw_bytes).hexdigest()
        except _OfficeSecurityError as exc:
            return {"ok": False, "refused": True, "code": exc.code, "error": exc.message}
        except DocxInPlaceConflict as exc:
            failure = {"ok": False, "code": exc.code, "error": exc.message}
            if exc.retained_path is not None:
                failure["retained_path"] = str(Path(display_path).with_name(exc.retained_path.name))
            return failure
        except (_OfficeValidationError, DocxRevisionError) as exc:
            return {"ok": False, "code": exc.code, "error": exc.message}
        except OfficePreviewError as exc:
            return {
                "ok": False,
                "code": f"verification_failed:{exc.code}",
                "error": f"Post-write verification failed: {exc.message}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "code": "generation_failed",
                "error": f"Failed to generate {expected_ext} deliverable: {exc}",
            }

        result: dict[str, Any] = {
            "ok": True,
            "action": act,
            "path": display_path,
            "bytes": len(raw_bytes),
            "verification": verification,
        }
        result.update(extra_meta)
        return result

    office_document.__name__ = "office_document"
    office_document.__doc__ = _OFFICE_DOCUMENT_SCHEMA["function"]["description"]
    office_document.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name="office_document",
        category="filesystem",
        risk_level="medium",
        capabilities=["write_file", "read_file"],
        requires_approval=True,
    )
    office_document.__coworker_schema__ = _OFFICE_DOCUMENT_SCHEMA
    office_document.__coworker_file_resolver__ = resolve_file
    return [office_document]
