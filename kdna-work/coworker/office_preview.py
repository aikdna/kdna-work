"""Lightweight, zero-dependency, fail-closed `.docx`, `.pptx`, and `.xlsx` content extractor.

Designed for instant, safe preview inside the ArtifactViewer without requiring
LibreOffice or third-party parsing packages:
- Uses only Python standard library (`zipfile`, `xml.etree.ElementTree`, `pathlib`, `re`).
- Enforces strict workspace boundary checks rejecting `..` traversal and symlink escapes.
- Enforces strict Zip Bomb / memory explosion guardrails:
  * compressed archive size <= 25 MiB
  * single XML/rels entry decompressed size <= 4 MiB (verified while streaming)
  * cumulative decompressed XML/rels bytes <= 16 MiB (verified while streaming)
  * archive entry count <= 500
- Enforces fail-closed anti-XXE / anti-DTD guardrails by rejecting any XML payload
  containing `<!DOCTYPE` or `<!ENTITY` declarations before parsing.
"""

from __future__ import annotations

import errno
import hashlib
import io
import os
import posixpath
import re
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, NoReturn, Sequence
import xml.etree.ElementTree as ET
from xml.parsers import expat

# ── Security & Resource Guardrails ──────────────────────────────────────────

MAX_ARCHIVE_BYTES = 25 * 1024 * 1024  # 25 MiB compressed archive cap
MAX_ENTRY_BYTES = 4 * 1024 * 1024  # 4 MiB single XML entry decompressed cap
MAX_TOTAL_UNCOMPRESSED_BYTES = 16 * 1024 * 1024  # 16 MiB cumulative XML decompressed cap
MAX_ENTRY_COUNT = 500  # maximum zip archive members
MAX_NON_XML_EXPANSION_RATIO = 100  # catch extreme bomb ratios in non-XML members
MAX_ARCHIVE_DECLARED_TOTAL_BYTES = MAX_ARCHIVE_BYTES * 4  # 100 MiB total archive cap
_STREAM_CHUNK_BYTES = 64 * 1024

# Output size caps to keep UI responsive on huge documents.
MAX_DOCX_BLOCKS = 1000
MAX_PPTX_SLIDES = 120
MAX_XLSX_SHEETS = 40
MAX_XLSX_FORMULAS_PER_SHEET = 500
MAX_EXTRACTED_CHARS = 250_000
MAX_TABLE_ROWS = 200
MAX_TABLE_COLS = 40

SUPPORTED_OFFICE_EXTENSIONS = frozenset({".docx", ".pptx", ".xlsx"})

# XML namespaces used by OpenXML WordprocessingML, PresentationML, and SpreadsheetML.
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_XML_FORBIDDEN_DECL_BYTES_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XML_FORBIDDEN_DECL_TEXT_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SLIDE_FILENAME_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$", re.IGNORECASE)
_SHEET_FILENAME_RE = re.compile(r"^xl/worksheets/sheet(\d+)\.xml$", re.IGNORECASE)
_CELL_COL_RE = re.compile(r"^([A-Za-z]+)")
_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*([1-6])$", re.IGNORECASE)


class OfficePreviewError(Exception):
    """Structured fail-closed error for Office preview validation and extraction."""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": self.code,
            "error": self.message,
        }


@dataclass
class _ExtractionLimits:
    max_archive_bytes: int = MAX_ARCHIVE_BYTES
    max_entry_bytes: int = MAX_ENTRY_BYTES
    max_total_uncompressed_bytes: int = MAX_TOTAL_UNCOMPRESSED_BYTES
    max_entry_count: int = MAX_ENTRY_COUNT
    max_docx_blocks: int = MAX_DOCX_BLOCKS
    max_pptx_slides: int = MAX_PPTX_SLIDES
    max_xlsx_sheets: int = MAX_XLSX_SHEETS
    max_extracted_chars: int = MAX_EXTRACTED_CHARS
    include_docx_locations: bool = False
    validate_docx_package: bool = False


# ── Workspace Boundary Path Validation ──────────────────────────────────────


def _contains_symlink_escape(candidate: Path, allowed_roots: tuple[Path, ...]) -> bool:
    """Detect whether any existing path component under a root is a symlink escaping all roots."""
    try:
        current = candidate
        checked: list[Path] = []
        while True:
            checked.append(current)
            parent = current.parent
            if parent == current:
                break
            current = parent
        for node in reversed(checked):
            if node.is_symlink():
                target = node.resolve(strict=False)
                if not any(target.is_relative_to(root) for root in allowed_roots):
                    return True
    except OSError:
        return True
    return False


def resolve_office_path(
    path: str,
    allowed_roots: Sequence[Path | str],
    *,
    base_root: Path | str | None = None,
) -> Path:
    """Resolve and strictly validate a `.docx`/`.pptx` file path inside workspace roots.

    Rejects:
    - empty paths or NUL bytes;
    - `..` path traversal or absolute paths outside allowed roots;
    - symlink escapes pointing outside allowed roots;
    - missing files, directories, FIFOs/devices, or unsupported extensions.
    """
    raw_path = (path or "").strip()
    if not raw_path or "\x00" in raw_path:
        raise OfficePreviewError("invalid_path", "A valid file path is required.", status_code=400)

    normalized_roots: list[Path] = []
    for root in allowed_roots:
        if not root:
            continue
        resolved_root = Path(root).expanduser().resolve(strict=False)
        if resolved_root not in normalized_roots:
            normalized_roots.append(resolved_root)

    if base_root is not None and str(base_root).strip():
        resolved_base = Path(base_root).expanduser().resolve(strict=False)
        if resolved_base not in normalized_roots:
            normalized_roots.insert(0, resolved_base)
    elif normalized_roots:
        resolved_base = normalized_roots[0]
    else:
        raise OfficePreviewError(
            "workspace_unavailable",
            "No workspace root is available for this session.",
            status_code=400,
        )

    roots_tuple = tuple(normalized_roots)
    raw_obj = Path(raw_path).expanduser()
    candidate = raw_obj if raw_obj.is_absolute() else (resolved_base / raw_obj)

    # Check lexical traversal and symlink escapes before resolving.
    if _contains_symlink_escape(candidate, roots_tuple):
        raise OfficePreviewError(
            "path_escapes_workspace",
            "Path escapes the session workspace boundary.",
            status_code=403,
        )

    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise OfficePreviewError(
            "invalid_path",
            f"Unable to resolve file path: {exc}",
            status_code=400,
        ) from exc

    if not any(resolved.is_relative_to(root) for root in roots_tuple):
        raise OfficePreviewError(
            "path_escapes_workspace",
            "Path escapes the session workspace boundary.",
            status_code=403,
        )

    suffix = resolved.suffix.lower()
    if suffix not in SUPPORTED_OFFICE_EXTENSIONS:
        raise OfficePreviewError(
            "unsupported_office_format",
            "Only .docx, .pptx, and .xlsx files support lightweight inline preview.",
            status_code=415,
        )

    try:
        resolved_existing = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise OfficePreviewError(
            "file_not_found",
            "File was not found in the session workspace.",
            status_code=404,
        ) from exc
    except (OSError, RuntimeError) as exc:
        raise OfficePreviewError(
            "file_unreadable",
            f"Unable to access file: {exc}",
            status_code=403,
        ) from exc

    if not any(resolved_existing.is_relative_to(root) for root in roots_tuple):
        raise OfficePreviewError(
            "path_escapes_workspace",
            "Path escapes the session workspace boundary.",
            status_code=403,
        )

    try:
        st = resolved_existing.stat()
    except OSError as exc:
        raise OfficePreviewError(
            "file_unreadable",
            f"Unable to inspect file: {exc}",
            status_code=404,
        ) from exc

    if not stat.S_ISREG(st.st_mode):
        raise OfficePreviewError(
            "not_a_regular_file",
            "Target path must be a regular file.",
            status_code=400,
        )

    return resolved_existing


# ── Safe ZIP & XML Reader ───────────────────────────────────────────────────


class _SafeOfficeArchive:
    """Guarded zip reader that bounds entry counts, decompressed bytes, and XML entities."""

    def __init__(self, zf: zipfile.ZipFile, *, archive_size: int, limits: _ExtractionLimits) -> None:
        self._zf = zf
        self._limits = limits
        self._archive_size = archive_size
        self._bytes_read_total = 0
        self._by_name: dict[str, zipfile.ZipInfo] = {}
        self._validated_xml: set[str] = set()
        self._validate_directory()

    def _validate_directory(self) -> None:
        infos = self._zf.infolist()
        if len(infos) > self._limits.max_entry_count:
            raise OfficePreviewError(
                "zip_entry_limit_exceeded",
                f"Archive contains too many entries (limit {self._limits.max_entry_count}).",
                status_code=413,
            )

        declared_xml_total = 0
        declared_all_total = 0
        seen_folded: set[str] = set()
        for info in infos:
            name = info.filename
            folded = name.replace("\\", "/").lstrip("/").casefold()
            if name in self._by_name or folded in seen_folded:
                raise OfficePreviewError(
                    "duplicate_zip_entry",
                    f"Archive contains duplicate ZIP entry {name!r}; refusing ambiguous archive.",
                    status_code=422,
                )
            seen_folded.add(folded)
            self._by_name[name] = info
            declared_size = max(0, int(info.file_size))
            compress_size = max(0, int(info.compress_size))
            declared_all_total += declared_size

            is_xml = name.lower().endswith((".xml", ".rels"))
            if is_xml:
                if declared_size > self._limits.max_entry_bytes:
                    raise OfficePreviewError(
                        "zip_entry_too_large",
                        "An XML entry in this document exceeds the safety size limit.",
                        status_code=413,
                    )
                declared_xml_total += declared_size
                if declared_xml_total > self._limits.max_total_uncompressed_bytes:
                    raise OfficePreviewError(
                        "zip_bomb_detected",
                        "Total XML content exceeds the safety extraction limit.",
                        status_code=413,
                    )
            else:
                if (
                    declared_size > self._limits.max_archive_bytes
                    and compress_size > 0
                    and (declared_size / compress_size) > MAX_NON_XML_EXPANSION_RATIO
                ):
                    raise OfficePreviewError(
                        "zip_bomb_detected",
                        "Archive compression ratio exceeds the safety limit.",
                        status_code=413,
                    )

        if declared_all_total > max(
            MAX_ARCHIVE_DECLARED_TOTAL_BYTES,
            self._limits.max_total_uncompressed_bytes * 4,
        ):
            raise OfficePreviewError(
                "zip_bomb_detected",
                "Total uncompressed archive size exceeds the safety limit.",
                status_code=413,
            )

    def has_entry(self, name: str) -> bool:
        return name in self._by_name

    def entry_names(self) -> list[str]:
        return list(self._by_name.keys())

    def read_xml_bytes(self, name: str) -> bytes:
        info = self._by_name.get(name)
        if info is None:
            raise KeyError(name)
        if info.file_size > self._limits.max_entry_bytes:
            raise OfficePreviewError(
                "zip_entry_too_large",
                "An XML entry in this document exceeds the safety size limit.",
                status_code=413,
            )

        chunks: list[bytes] = []
        entry_read = 0
        try:
            with self._zf.open(info, "r") as handle:
                while True:
                    chunk = handle.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    entry_read += len(chunk)
                    self._bytes_read_total += len(chunk)
                    if entry_read > self._limits.max_entry_bytes:
                        raise OfficePreviewError(
                            "zip_entry_too_large",
                            "An XML entry decompressed beyond the safety size limit.",
                            status_code=413,
                        )
                    if self._bytes_read_total > self._limits.max_total_uncompressed_bytes:
                        raise OfficePreviewError(
                            "zip_bomb_detected",
                            "Total decompressed XML bytes exceeded the safety limit.",
                            status_code=413,
                        )
                    chunks.append(chunk)
        except OfficePreviewError:
            raise
        except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, ValueError) as exc:
            raise OfficePreviewError(
                "corrupt_office_file",
                f"Failed to read Office archive entry: {exc}",
                status_code=422,
            ) from exc

        return b"".join(chunks)

    def parse_xml(self, name: str) -> ET.Element:
        raw = self.read_xml_bytes(name)
        root = _safe_parse_xml_bytes(raw)
        self._validated_xml.add(name)
        return root

    def validate_all_xml_entries(self) -> None:
        """Stream-decompress and Expat-validate EVERY ``.xml`` / ``.rels`` entry in the archive.

        Prevents Zip-Bombs with forged central-directory ``file_size`` or XXE payloads hiding
        in entries not directly parsed during summary preview (e.g. ``[Content_Types].xml``,
        ``_rels/.rels``, ``xl/styles.xml``, ``docProps/*``, or 41+ worksheets).
        """
        for name in self._by_name:
            if name in self._validated_xml:
                continue
            if name.lower().endswith((".xml", ".rels")):
                self.parse_xml(name)


def _forbid_xml_decl(*_args: Any, **_kwargs: Any) -> NoReturn:
    raise OfficePreviewError(
        "unsafe_xml_entity",
        "Document contains disallowed XML DOCTYPE or ENTITY declarations.",
        status_code=400,
    )


def _decode_xml_for_precheck(raw: bytes) -> str:
    """Decode XML bytes (including BOM-less UTF-16LE/BE and UTF-32) for fast pre-check."""
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw.decode("utf-32")
    if raw.startswith(b"<\x00\x00\x00"):
        return raw.decode("utf-32-le")
    if raw.startswith(b"\x00\x00\x00<"):
        return raw.decode("utf-32-be")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"<\x00"):
        return raw.decode("utf-16-le")
    if raw.startswith(b"\x00<"):
        return raw.decode("utf-16-be")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _safe_parse_xml_bytes(raw: bytes) -> ET.Element:
    """Fail-closed XML parser rejecting any DOCTYPE / ENTITY declaration across all encodings."""
    if _XML_FORBIDDEN_DECL_BYTES_RE.search(raw):
        _forbid_xml_decl()

    try:
        text = _decode_xml_for_precheck(raw)
    except UnicodeDecodeError as exc:
        raise OfficePreviewError(
            "corrupt_office_file",
            "Document XML encoding is invalid.",
            status_code=422,
        ) from exc

    if _XML_FORBIDDEN_DECL_TEXT_RE.search(text):
        _forbid_xml_decl()

    # Encoding-independent C-layer Expat protection: hook DTD/entity handlers directly on the
    # single Expat parser that builds the ElementTree so no XML Appendix F encoding trick
    # (BOM-less UTF-16LE/BE, UTF-32, EBCDIC, etc.) can ever reach entity expansion.
    def _qualify(name: str) -> str:
        return f"{{{name}" if "}" in name else name

    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = _forbid_xml_decl
    parser.EntityDeclHandler = _forbid_xml_decl
    parser.UnparsedEntityDeclHandler = _forbid_xml_decl
    parser.ExternalEntityRefHandler = _forbid_xml_decl
    parser.StartElementHandler = lambda name, attrs: builder.start(
        _qualify(name),
        {_qualify(k): v for k, v in attrs.items()},
    )
    parser.EndElementHandler = lambda name: builder.end(_qualify(name))
    parser.CharacterDataHandler = builder.data

    try:
        parser.Parse(raw, True)
        root = builder.close()
    except OfficePreviewError:
        raise
    except (expat.ExpatError, ET.ParseError) as exc:
        raise OfficePreviewError(
            "corrupt_office_file",
            f"Document XML is malformed: {exc}",
            status_code=422,
        ) from exc
    if root is None:
        raise OfficePreviewError(
            "corrupt_office_file",
            "Document XML is empty.",
            status_code=422,
        )
    return root


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _w(name: str) -> str:
    return f"{{{_W_NS}}}{name}"


def _a(name: str) -> str:
    return f"{{{_A_NS}}}{name}"


def _p(name: str) -> str:
    return f"{{{_P_NS}}}{name}"


def _r(name: str) -> str:
    return f"{{{_R_NS}}}{name}"


def _normalize_zip_target(base_dir: str, target: str) -> str:
    cleaned = target.replace("\\", "/").strip()
    if cleaned.startswith("/"):
        joined = cleaned.lstrip("/")
    else:
        joined = posixpath.normpath(posixpath.join(base_dir, cleaned))
    return joined.lstrip("/")


def _parse_relationships(archive: _SafeOfficeArchive, rels_path: str) -> dict[str, tuple[str, str]]:
    """Return mapping of rId -> (type, target) for a `.rels` XML file."""
    if not archive.has_entry(rels_path):
        return {}
    root = archive.parse_xml(rels_path)
    rels: dict[str, tuple[str, str]] = {}
    for elem in root:
        if _local_tag(elem.tag) != "Relationship":
            continue
        rid = elem.attrib.get("Id", "").strip()
        rel_type = elem.attrib.get("Type", "").strip()
        target = elem.attrib.get("Target", "").strip()
        target_mode = elem.attrib.get("TargetMode", "").strip().lower()
        if rid and target and target_mode != "external":
            rels[rid] = (rel_type, target)
    return rels


# ── DOCX Extraction ─────────────────────────────────────────────────────────


def _heading_level_from_label(label: str) -> int | None:
    text = (label or "").strip()
    if not text:
        return None
    if text.lower() == "title":
        return 1
    match = _HEADING_STYLE_RE.match(text)
    if match:
        return int(match.group(1))
    compact = re.sub(r"[\s_-]+", "", text).lower()
    m2 = re.match(r"^heading([1-6])$", compact)
    if m2:
        return int(m2.group(1))
    return None


def _parse_docx_heading_styles(archive: _SafeOfficeArchive) -> dict[str, int]:
    """Map Word styleId -> heading level (1..6) using `word/styles.xml` when present."""
    if not archive.has_entry("word/styles.xml"):
        return {}
    try:
        root = archive.parse_xml("word/styles.xml")
    except OfficePreviewError as exc:
        if exc.code in {"unsafe_xml_entity", "zip_bomb_detected", "zip_entry_too_large"}:
            raise
        return {}

    styles: dict[str, int] = {}
    based_on: dict[str, str] = {}
    for style in root.findall(_w("style")):
        style_id = style.attrib.get(_w("styleId"), "").strip()
        if not style_id:
            continue
        level = _heading_level_from_label(style_id)
        name_el = style.find(_w("name"))
        if level is None and name_el is not None:
            level = _heading_level_from_label(name_el.attrib.get(_w("val"), ""))
        if level is None:
            ppr = style.find(_w("pPr"))
            outline = ppr.find(_w("outlineLvl")) if ppr is not None else None
            if outline is not None:
                val = outline.attrib.get(_w("val"), "")
                if val.isdigit():
                    lvl = int(val) + 1
                    if 1 <= lvl <= 6:
                        level = lvl
        if level is not None:
            styles[style_id] = level
        parent_el = style.find(_w("basedOn"))
        if parent_el is not None:
            parent_id = parent_el.attrib.get(_w("val"), "").strip()
            if parent_id:
                based_on[style_id] = parent_id

    # Resolve single-hop / bounded inheritance chains.
    for style_id in list(based_on.keys()):
        if style_id in styles:
            continue
        seen: set[str] = {style_id}
        cur = based_on.get(style_id)
        while cur and cur not in seen:
            seen.add(cur)
            if cur in styles:
                styles[style_id] = styles[cur]
                break
            cur = based_on.get(cur)
    return styles


def _parse_docx_numbering(archive: _SafeOfficeArchive) -> dict[tuple[str, int], bool]:
    """Map (numId, ilvl) -> ordered_bool using `word/numbering.xml` when present."""
    if not archive.has_entry("word/numbering.xml"):
        return {}
    try:
        root = archive.parse_xml("word/numbering.xml")
    except OfficePreviewError as exc:
        if exc.code in {"unsafe_xml_entity", "zip_bomb_detected", "zip_entry_too_large"}:
            raise
        return {}

    abstract_formats: dict[tuple[str, int], bool] = {}
    for abstract in root.findall(_w("abstractNum")):
        aid = abstract.attrib.get(_w("abstractNumId"), "").strip()
        if not aid:
            continue
        for lvl in abstract.findall(_w("lvl")):
            ilvl_raw = lvl.attrib.get(_w("ilvl"), "0")
            if not ilvl_raw.isdigit():
                continue
            fmt_el = lvl.find(_w("numFmt"))
            fmt = (fmt_el.attrib.get(_w("val"), "") if fmt_el is not None else "").lower()
            ordered = fmt not in {"", "bullet", "none"}
            abstract_formats[(aid, int(ilvl_raw))] = ordered

    num_map: dict[tuple[str, int], bool] = {}
    for num in root.findall(_w("num")):
        nid = num.attrib.get(_w("numId"), "").strip()
        ref = num.find(_w("abstractNumId"))
        if not nid or ref is None:
            continue
        aid = ref.attrib.get(_w("val"), "").strip()
        for (a_key, ilvl), ordered in abstract_formats.items():
            if a_key == aid:
                num_map[(nid, ilvl)] = ordered
    return num_map


def _extract_docx_paragraph_text(p_elem: ET.Element) -> str:
    """Collect visible text in a `<w:p>` element while skipping deleted/field-code nodes."""
    parts: list[str] = []

    def walk(node: ET.Element) -> None:
        tag = _local_tag(node.tag)
        if tag in {"del", "delText", "instrText", "fldChar", "pPr", "rPr", "bookmarkStart", "bookmarkEnd"}:
            return
        if tag == "t":
            if node.text:
                parts.append(node.text)
            return
        if tag == "tab":
            parts.append("\t")
            return
        if tag in {"br", "cr"}:
            parts.append("\n")
            return
        for child in node:
            walk(child)

    for child in p_elem:
        walk(child)
    return "".join(parts).strip()


def _extract_docx_table(tbl_elem: ET.Element) -> tuple[list[list[str]], list[int], bool]:
    rows: list[list[str]] = []
    row_numbers: list[int] = []
    truncated = False
    for row_number, tr in enumerate(tbl_elem.findall(_w("tr")), start=1):
        if len(rows) >= MAX_TABLE_ROWS:
            truncated = True
            break
        cells: list[str] = []
        for tc in tr.findall(_w("tc")):
            if len(cells) >= MAX_TABLE_COLS:
                truncated = True
                break
            cell_lines = [
                text
                for p in tc.findall(_w("p"))
                if (text := _extract_docx_paragraph_text(p))
            ]
            cells.append("\n".join(cell_lines))
        if any(cell.strip() for cell in cells):
            rows.append(cells)
            row_numbers.append(row_number)
    return rows, row_numbers, truncated


def iter_docx_body_blocks(container: ET.Element):
    """Yield body paragraphs and tables in Word order, including empty ones."""
    for child in container:
        if child.tag in {_w("p"), _w("tbl")}:
            yield child
        elif child.tag == _w("sdt"):
            content = child.find(_w("sdtContent"))
            if content is not None:
                yield from iter_docx_body_blocks(content)


def _extract_docx(
    archive: _SafeOfficeArchive, *, filename: str, limits: _ExtractionLimits
) -> dict[str, Any]:
    if not archive.has_entry("word/document.xml"):
        raise OfficePreviewError(
            "corrupt_office_file",
            "Missing word/document.xml inside .docx archive.",
            status_code=422,
        )

    heading_styles = _parse_docx_heading_styles(archive)
    numbering_ordered = _parse_docx_numbering(archive)
    doc_root = archive.parse_xml("word/document.xml")
    body = doc_root.find(_w("body"))
    if body is None:
        raise OfficePreviewError(
            "corrupt_office_file",
            "Malformed .docx document: missing document body.",
            status_code=422,
        )

    blocks: list[dict[str, Any]] = []
    paragraph_count = 0
    table_count = 0
    source_paragraph = 0
    source_table = 0
    total_chars = 0
    truncated = False

    def visit_body() -> None:
        nonlocal paragraph_count, table_count, total_chars, truncated
        nonlocal source_paragraph, source_table
        for child in iter_docx_body_blocks(body):
            if truncated:
                return
            tag = _local_tag(child.tag)
            if tag == "p":
                source_paragraph += 1
                text = _extract_docx_paragraph_text(child)
                if not text:
                    continue
                if len(blocks) >= limits.max_docx_blocks or total_chars + len(text) > limits.max_extracted_chars:
                    truncated = True
                    return
                ppr = child.find(_w("pPr"))
                style_id = ""
                heading_level: int | None = None
                if ppr is not None:
                    pstyle = ppr.find(_w("pStyle"))
                    if pstyle is not None:
                        style_id = pstyle.attrib.get(_w("val"), "").strip()
                        heading_level = heading_styles.get(style_id) or _heading_level_from_label(style_id)
                    if heading_level is None:
                        outline = ppr.find(_w("outlineLvl"))
                        if outline is not None:
                            raw_lvl = outline.attrib.get(_w("val"), "")
                            if raw_lvl.isdigit():
                                lvl = int(raw_lvl) + 1
                                if 1 <= lvl <= 6:
                                    heading_level = lvl

                if heading_level is not None:
                    blocks.append({"type": "heading", "level": heading_level, "text": text})
                else:
                    num_pr = ppr.find(_w("numPr")) if ppr is not None else None
                    if num_pr is not None:
                        ilvl_el = num_pr.find(_w("ilvl"))
                        num_id_el = num_pr.find(_w("numId"))
                        ilvl = int(ilvl_el.attrib.get(_w("val"), "0")) if ilvl_el is not None and ilvl_el.attrib.get(_w("val"), "").isdigit() else 0
                        num_id = num_id_el.attrib.get(_w("val"), "").strip() if num_id_el is not None else ""
                        ordered = numbering_ordered.get((num_id, ilvl), False)
                        blocks.append(
                            {
                                "type": "list_item",
                                "level": min(max(ilvl, 0), 6),
                                "ordered": ordered,
                                "text": text,
                            }
                        )
                    else:
                        blocks.append({"type": "paragraph", "text": text})
                if limits.include_docx_locations:
                    paragraph_block = blocks[-1]
                    paragraph_block.update(block_number=len(blocks), paragraph_number=source_paragraph)
                    if style_id:
                        paragraph_block["style_id"] = style_id
                paragraph_count += 1
                total_chars += len(text)
            elif tag == "tbl":
                source_table += 1
                rows, row_numbers, table_truncated = _extract_docx_table(child)
                if table_truncated:
                    truncated = True
                if not rows:
                    continue
                table_chars = sum(len(cell) for row in rows for cell in row)
                if len(blocks) >= limits.max_docx_blocks or total_chars + table_chars > limits.max_extracted_chars:
                    truncated = True
                    return
                block: dict[str, Any] = {"type": "table", "rows": rows}
                if limits.include_docx_locations:
                    block.update(block_number=len(blocks) + 1, table_number=source_table, row_numbers=row_numbers)
                    table_style = child.find(f'{_w("tblPr")}/{_w("tblStyle")}')
                    if table_style is not None and (table_style_id := table_style.get(_w("val"))):
                        block["style_id"] = table_style_id
                blocks.append(block)
                table_count += 1
                total_chars += table_chars
    visit_body()

    return {
        "ok": True,
        "kind": "docx",
        "filename": filename,
        "blocks": blocks,
        "stats": {
            "paragraphs": paragraph_count,
            "tables": table_count,
            "characters": total_chars,
        },
        "truncated": truncated,
    }


# ── PPTX Extraction ─────────────────────────────────────────────────────────


def _extract_drawingml_paragraphs(tx_body: ET.Element) -> list[str]:
    """Extract non-empty paragraph strings from a DrawingML `<p:txBody>` or `<a:txBody>`."""
    lines: list[str] = []
    for para in tx_body.findall(_a("p")):
        parts: list[str] = []
        for child in para:
            tag = _local_tag(child.tag)
            if tag in {"r", "fld"}:
                t_el = child.find(_a("t"))
                if t_el is not None and t_el.text:
                    parts.append(t_el.text)
            elif tag == "br":
                parts.append("\n")
            elif tag == "t" and child.text:
                parts.append(child.text)
        text = "".join(parts).strip()
        if text:
            lines.append(text)
    return lines


def _extract_drawingml_table(tbl_elem: ET.Element) -> tuple[list[list[str]], bool]:
    rows: list[list[str]] = []
    truncated = False
    for tr in tbl_elem.findall(_a("tr")):
        if len(rows) >= MAX_TABLE_ROWS:
            truncated = True
            break
        cells: list[str] = []
        for tc in tr.findall(_a("tc")):
            if len(cells) >= MAX_TABLE_COLS:
                truncated = True
                break
            tx_body = tc.find(_a("txBody"))
            cell_text = "\n".join(_extract_drawingml_paragraphs(tx_body)) if tx_body is not None else ""
            cells.append(cell_text)
        if any(cell.strip() for cell in cells):
            rows.append(cells)
    return rows, truncated


def _placeholder_type(shape_elem: ET.Element) -> str:
    nv = shape_elem.find(_p("nvSpPr"))
    if nv is None:
        return ""
    nv_pr = nv.find(_p("nvPr"))
    if nv_pr is None:
        return ""
    ph = nv_pr.find(_p("ph"))
    if ph is None:
        return ""
    return (ph.attrib.get("type") or "").strip().lower()


def _resolve_pptx_slide_paths(archive: _SafeOfficeArchive) -> list[str]:
    """Determine slide XML entry paths via `ppt/presentation.xml` or natural slide numbering."""
    ordered: list[str] = []
    if archive.has_entry("ppt/presentation.xml"):
        pres_root = archive.parse_xml("ppt/presentation.xml")
        rels = _parse_relationships(archive, "ppt/_rels/presentation.xml.rels")
        sld_id_lst = pres_root.find(_p("sldIdLst"))
        if sld_id_lst is not None:
            for sld_id in sld_id_lst.findall(_p("sldId")):
                rid = sld_id.attrib.get(_r("id"), "").strip()
                rel = rels.get(rid)
                if not rel:
                    continue
                target_path = _normalize_zip_target("ppt", rel[1])
                if archive.has_entry(target_path) and target_path not in ordered:
                    ordered.append(target_path)
        if ordered:
            return ordered
        # Presentation exists with empty slide list: check if natural slides exist as fallback.
        natural = _natural_slide_paths(archive)
        if natural and sld_id_lst is not None and len(list(sld_id_lst)) > 0:
            return natural
        return ordered

    natural = _natural_slide_paths(archive)
    if natural:
        return natural

    raise OfficePreviewError(
        "corrupt_office_file",
        "Missing ppt/presentation.xml and slides inside .pptx archive.",
        status_code=422,
    )


def _natural_slide_paths(archive: _SafeOfficeArchive) -> list[str]:
    matched: list[tuple[int, str]] = []
    for name in archive.entry_names():
        m = _SLIDE_FILENAME_RE.match(name)
        if m:
            matched.append((int(m.group(1)), name))
    matched.sort(key=lambda item: item[0])
    return [name for _, name in matched]


def _extract_slide_notes(archive: _SafeOfficeArchive, slide_path: str) -> str:
    slide_dir = posixpath.dirname(slide_path)
    slide_name = posixpath.basename(slide_path)
    rels_path = posixpath.join(slide_dir, "_rels", f"{slide_name}.rels")
    rels = _parse_relationships(archive, rels_path)
    notes_path = ""
    for _rid, (rel_type, target) in rels.items():
        if rel_type.rstrip("/").lower().endswith("/notesslide"):
            candidate = _normalize_zip_target(slide_dir, target)
            if archive.has_entry(candidate):
                notes_path = candidate
                break
    if not notes_path:
        return ""

    notes_root = archive.parse_xml(notes_path)
    c_sld = notes_root.find(_p("cSld"))
    sp_tree = c_sld.find(_p("spTree")) if c_sld is not None else None
    if sp_tree is None:
        return ""

    body_lines: list[str] = []
    fallback_lines: list[str] = []
    for sp in sp_tree.findall(_p("sp")):
        ph_type = _placeholder_type(sp)
        if ph_type in {"sldnum", "sldimg", "hdr", "ftr", "dt"}:
            continue
        tx_body = sp.find(_p("txBody"))
        if tx_body is None:
            continue
        lines = _extract_drawingml_paragraphs(tx_body)
        if not lines:
            continue
        if ph_type == "body":
            body_lines.extend(lines)
        else:
            fallback_lines.extend(lines)
    chosen = body_lines if body_lines else fallback_lines
    return "\n".join(chosen).strip()


def _extract_pptx(
    archive: _SafeOfficeArchive, *, filename: str, limits: _ExtractionLimits
) -> dict[str, Any]:
    slide_paths = _resolve_pptx_slide_paths(archive)
    total_slide_count = len(slide_paths)
    slides: list[dict[str, Any]] = []
    total_chars = 0
    truncated = False

    for idx, slide_path in enumerate(slide_paths, start=1):
        if len(slides) >= limits.max_pptx_slides or total_chars >= limits.max_extracted_chars:
            truncated = True
            break

        slide_root = archive.parse_xml(slide_path)
        c_sld = slide_root.find(_p("cSld"))
        sp_tree = c_sld.find(_p("spTree")) if c_sld is not None else None

        title_parts: list[str] = []
        body_lines: list[str] = []
        tables: list[list[list[str]]] = []

        def visit_tree(tree: ET.Element) -> None:
            nonlocal truncated
            for child in tree:
                tag = _local_tag(child.tag)
                if tag == "sp":
                    ph_type = _placeholder_type(child)
                    if ph_type in {"sldnum", "ftr", "dt", "hdr"}:
                        continue
                    tx_body = child.find(_p("txBody"))
                    if tx_body is None:
                        continue
                    lines = _extract_drawingml_paragraphs(tx_body)
                    if not lines:
                        continue
                    if ph_type in {"title", "ctrtitle"} and not title_parts:
                        title_parts.extend(lines)
                    else:
                        body_lines.extend(lines)
                elif tag == "graphicFrame":
                    for tbl in child.iter(_a("tbl")):
                        rows, tbl_trunc = _extract_drawingml_table(tbl)
                        if tbl_trunc:
                            truncated = True
                        if rows:
                            tables.append(rows)
                elif tag == "grpSp":
                    visit_tree(child)

        if sp_tree is not None:
            visit_tree(sp_tree)

        title = " ".join(title_parts).strip()
        notes = _extract_slide_notes(archive, slide_path)

        slide_chars = (
            len(title)
            + sum(len(line) for line in body_lines)
            + sum(len(cell) for tbl in tables for row in tbl for cell in row)
            + len(notes)
        )
        if slides and total_chars + slide_chars > limits.max_extracted_chars:
            truncated = True
            break

        total_chars += slide_chars
        slides.append(
            {
                "index": idx,
                "title": title,
                "body_lines": body_lines,
                "tables": tables,
                "notes": notes,
            }
        )

    if len(slides) < total_slide_count:
        truncated = True

    return {
        "ok": True,
        "kind": "pptx",
        "filename": filename,
        "slides": slides,
        "slide_count": total_slide_count,
        "truncated": truncated,
    }


# ── XLSX Extraction ─────────────────────────────────────────────────────────


def _find_entry_ci(archive: _SafeOfficeArchive, preferred: str) -> str | None:
    """Return exact zip entry name if present, otherwise first case-insensitive match."""
    if archive.has_entry(preferred):
        return preferred
    lowered = preferred.lower()
    for name in archive.entry_names():
        if name.lower() == lowered:
            return name
    return None


def _xlsx_col_index(cell_ref: str) -> int | None:
    """Convert an A1-style column prefix (e.g. ``B3``, ``AA10``) to a 0-based column index."""
    match = _CELL_COL_RE.match((cell_ref or "").strip())
    if not match:
        return None
    idx = 0
    for ch in match.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1 if idx > 0 else None


def _collect_xlsx_text(node: ET.Element) -> str:
    """Collect visible `<t>` text under `<si>` or `<is>`, skipping phonetic `<rPh>` runs."""
    parts: list[str] = []

    def walk(elem: ET.Element) -> None:
        tag = _local_tag(elem.tag)
        if tag == "rPh":
            return
        if tag == "t":
            if elem.text:
                parts.append(elem.text)
            return
        for child in elem:
            walk(child)

    for child in node:
        walk(child)
    return "".join(parts)


def _parse_xlsx_shared_strings(archive: _SafeOfficeArchive) -> list[str]:
    """Parse `xl/sharedStrings.xml` safely when present."""
    entry = _find_entry_ci(archive, "xl/sharedStrings.xml")
    if entry is None:
        return []
    root = archive.parse_xml(entry)
    strings: list[str] = []
    for child in root:
        if _local_tag(child.tag) == "si":
            strings.append(_collect_xlsx_text(child))
    return strings


def _natural_sheet_entries(archive: _SafeOfficeArchive) -> list[tuple[str, str]]:
    matched: list[tuple[int, str]] = []
    for name in archive.entry_names():
        m = _SHEET_FILENAME_RE.match(name)
        if m:
            matched.append((int(m.group(1)), name))
    matched.sort(key=lambda item: item[0])
    return [(f"Sheet{num}", path) for num, path in matched]


def _resolve_xlsx_sheet_entries(archive: _SafeOfficeArchive) -> list[tuple[str, str]]:
    """Determine `(sheet_name, zip_entry_path)` pairs via `xl/workbook.xml` or natural order."""
    wb_entry = _find_entry_ci(archive, "xl/workbook.xml")
    if wb_entry is not None:
        wb_root = archive.parse_xml(wb_entry)
        rels_entry = _find_entry_ci(archive, "xl/_rels/workbook.xml.rels")
        rels = _parse_relationships(archive, rels_entry) if rels_entry is not None else {}

        ordered: list[tuple[str, str]] = []
        seen_paths: set[str] = set()
        sheets_elem: ET.Element | None = None
        for child in wb_root:
            if _local_tag(child.tag) == "sheets":
                sheets_elem = child
                break

        if sheets_elem is not None:
            for idx, sheet in enumerate(sheets_elem, start=1):
                if _local_tag(sheet.tag) != "sheet":
                    continue
                sheet_name = (sheet.attrib.get("name") or "").strip() or f"Sheet{idx}"
                rid = (sheet.attrib.get(_r("id")) or "").strip()
                if not rid:
                    for attr_k, attr_v in sheet.attrib.items():
                        if _local_tag(attr_k) == "id" and "relationships" in attr_k.lower():
                            rid = attr_v.strip()
                            break
                rel = rels.get(rid) if rid else None
                if not rel:
                    continue
                rel_type, target = rel
                if rel_type and "worksheet" not in rel_type.lower() and "worksheets/" not in target.lower():
                    continue
                target_path = _normalize_zip_target("xl", target)
                resolved_entry = _find_entry_ci(archive, target_path)
                if resolved_entry and resolved_entry not in seen_paths:
                    seen_paths.add(resolved_entry)
                    ordered.append((sheet_name, resolved_entry))

        if ordered:
            return ordered

        natural = _natural_sheet_entries(archive)
        if natural:
            return natural

        raise OfficePreviewError(
            "corrupt_office_file",
            "Malformed .xlsx workbook: no readable worksheet entries found.",
            status_code=422,
        )

    natural = _natural_sheet_entries(archive)
    if natural:
        return natural

    raise OfficePreviewError(
        "corrupt_office_file",
        "Missing xl/workbook.xml and worksheets inside .xlsx archive.",
        status_code=422,
    )


def _extract_xlsx_cell(
    cell_elem: ET.Element,
    shared_strings: list[str],
    shared_formulas: dict[str, str],
) -> tuple[str, str, str]:
    """Return `(display_value, raw_value, normalized_formula)` for one SpreadsheetML `<c>`."""
    cell_type = (cell_elem.attrib.get("t") or "").strip()
    f_elem: ET.Element | None = None
    v_elem: ET.Element | None = None
    is_elem: ET.Element | None = None

    for child in cell_elem:
        tag = _local_tag(child.tag)
        if tag == "f":
            f_elem = child
        elif tag == "v":
            v_elem = child
        elif tag == "is":
            is_elem = child

    v_text = (v_elem.text or "") if v_elem is not None else ""
    if cell_type == "s":
        raw_value = ""
        if v_text.strip().isdigit():
            s_idx = int(v_text.strip())
            if 0 <= s_idx < len(shared_strings):
                raw_value = shared_strings[s_idx]
    elif cell_type == "inlineStr":
        raw_value = _collect_xlsx_text(is_elem) if is_elem is not None else ""
    elif cell_type == "b":
        raw_value = "TRUE" if v_text.strip() == "1" else ("FALSE" if v_text.strip() == "0" else "")
    else:
        raw_value = v_text

    formula_str = ""
    if f_elem is not None:
        f_raw = (f_elem.text or "").strip()
        f_type = (f_elem.attrib.get("t") or "").strip().lower()
        si = (f_elem.attrib.get("si") or "").strip()
        if f_raw:
            formula_str = f_raw if f_raw.startswith("=") else f"={f_raw}"
            if f_type == "shared" and si:
                shared_formulas[si] = formula_str
        elif f_type == "shared" and si and si in shared_formulas:
            formula_str = shared_formulas[si]

    display = raw_value if raw_value != "" else formula_str
    return display, raw_value, formula_str


def _extract_xlsx(
    archive: _SafeOfficeArchive, *, filename: str, limits: _ExtractionLimits
) -> dict[str, Any]:
    shared_strings = _parse_xlsx_shared_strings(archive)
    sheet_entries = _resolve_xlsx_sheet_entries(archive)
    total_sheet_count = len(sheet_entries)

    sheets: list[dict[str, Any]] = []
    total_rows_all = 0
    total_cells_all = 0
    total_formulas_all = 0
    total_chars = 0
    truncated = False

    for idx, (sheet_name, sheet_path) in enumerate(sheet_entries, start=1):
        if len(sheets) >= limits.max_xlsx_sheets or total_chars >= limits.max_extracted_chars:
            truncated = True
            break

        sheet_root = archive.parse_xml(sheet_path)
        sheet_data: ET.Element | None = None
        for child in sheet_root:
            if _local_tag(child.tag) == "sheetData":
                sheet_data = child
                break

        rows: list[list[str]] = []
        formulas: list[dict[str, str]] = []
        formula_count = 0
        max_cols = 0
        sheet_truncated = False
        shared_formulas: dict[str, str] = {}

        if sheet_data is not None:
            for row_elem in sheet_data:
                if _local_tag(row_elem.tag) != "row":
                    continue
                if len(rows) >= MAX_TABLE_ROWS:
                    sheet_truncated = True
                    truncated = True
                    break

                row_values: list[str] = []
                next_col = 0
                row_has_formula = False

                for cell_elem in row_elem:
                    if _local_tag(cell_elem.tag) != "c":
                        continue
                    cell_ref = (cell_elem.attrib.get("r") or "").strip()
                    col_idx = _xlsx_col_index(cell_ref)
                    if col_idx is None:
                        col_idx = next_col
                    next_col = col_idx + 1

                    display, raw_val, formula_str = _extract_xlsx_cell(
                        cell_elem, shared_strings, shared_formulas
                    )
                    if formula_str:
                        row_has_formula = True
                        formula_count += 1
                        if len(formulas) < MAX_XLSX_FORMULAS_PER_SHEET:
                            formulas.append(
                                {
                                    "cell": cell_ref,
                                    "formula": formula_str,
                                    "value": raw_val,
                                }
                            )
                        else:
                            sheet_truncated = True
                            truncated = True

                    if col_idx >= MAX_TABLE_COLS:
                        sheet_truncated = True
                        truncated = True
                        continue

                    if col_idx >= len(row_values):
                        row_values.extend([""] * (col_idx - len(row_values) + 1))
                    row_values[col_idx] = display

                while row_values and row_values[-1] == "":
                    row_values.pop()

                if not row_values and not row_has_formula:
                    continue

                row_chars = sum(len(cell) for cell in row_values)
                if rows and total_chars + row_chars > limits.max_extracted_chars:
                    sheet_truncated = True
                    truncated = True
                    break

                total_chars += row_chars
                total_cells_all += sum(1 for cell in row_values if cell != "")
                rows.append(row_values)
                if len(row_values) > max_cols:
                    max_cols = len(row_values)

        total_rows_all += len(rows)
        total_formulas_all += formula_count
        sheets.append(
            {
                "index": idx,
                "name": sheet_name,
                "rows": rows,
                "row_count": len(rows),
                "col_count": max_cols,
                "formulas": formulas,
                "formula_count": formula_count,
                "truncated": sheet_truncated,
            }
        )

    if len(sheets) < total_sheet_count:
        truncated = True

    # Validate every remaining .xml / .rels entry in the archive against actual
    # decompressed byte ceilings and C-layer Expat anti-XXE before returning.
    archive.validate_all_xml_entries()

    return {
        "ok": True,
        "kind": "xlsx",
        "filename": filename,
        "sheets": sheets,
        "sheet_count": total_sheet_count,
        "stats": {
            "sheets": total_sheet_count,
            "rows": total_rows_all,
            "cells": total_cells_all,
            "formulas": total_formulas_all,
            "characters": total_chars,
        },
        "truncated": truncated,
    }


# ── Public Extraction Entrypoints ───────────────────────────────────────────


def _extract_from_stream(
    stream: BinaryIO,
    *,
    filename: str,
    archive_size: int,
    limits: _ExtractionLimits,
) -> dict[str, Any]:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_OFFICE_EXTENSIONS:
        raise OfficePreviewError(
            "unsupported_office_format",
            "Only .docx, .pptx, and .xlsx files support lightweight inline preview.",
            status_code=415,
        )
    if archive_size > limits.max_archive_bytes:
        raise OfficePreviewError(
            "archive_too_large",
            f"File exceeds the {limits.max_archive_bytes // (1024 * 1024)} MB preview size limit.",
            status_code=413,
        )
    if archive_size == 0:
        raise OfficePreviewError(
            "corrupt_office_file",
            "Office file is empty.",
            status_code=422,
        )

    try:
        with zipfile.ZipFile(stream, "r") as zf:
            archive = _SafeOfficeArchive(zf, archive_size=archive_size, limits=limits)
            if suffix == ".docx":
                parsed = _extract_docx(archive, filename=filename, limits=limits)
                if limits.validate_docx_package:
                    archive.validate_all_xml_entries()
                return parsed
            if suffix == ".xlsx":
                return _extract_xlsx(archive, filename=filename, limits=limits)
            return _extract_pptx(archive, filename=filename, limits=limits)
    except OfficePreviewError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, ValueError) as exc:
        raise OfficePreviewError(
            "corrupt_office_file",
            f"Unable to open Office archive: {exc}",
            status_code=422,
        ) from exc


def extract_office_preview_bytes(
    raw: bytes,
    *,
    filename: str,
    max_archive_bytes: int = MAX_ARCHIVE_BYTES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_total_uncompressed_bytes: int = MAX_TOTAL_UNCOMPRESSED_BYTES,
    max_entry_count: int = MAX_ENTRY_COUNT,
    validate_docx_package: bool = False,
) -> dict[str, Any]:
    """Extract structured preview data from verified in-memory `.docx` / `.pptx` / `.xlsx` bytes."""
    limits = _ExtractionLimits(
        max_archive_bytes=max_archive_bytes,
        max_entry_bytes=max_entry_bytes,
        max_total_uncompressed_bytes=max_total_uncompressed_bytes,
        max_entry_count=max_entry_count,
        validate_docx_package=validate_docx_package,
    )
    return _extract_from_stream(
        io.BytesIO(raw),
        filename=filename,
        archive_size=len(raw),
        limits=limits,
    )


def extract_office_preview_file(
    target: Path,
    *,
    max_archive_bytes: int = MAX_ARCHIVE_BYTES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_total_uncompressed_bytes: int = MAX_TOTAL_UNCOMPRESSED_BYTES,
    max_entry_count: int = MAX_ENTRY_COUNT,
    include_docx_locations: bool = False,
    include_sha256: bool = False,
) -> dict[str, Any]:
    """Extract structured preview data from a validated Office file path."""
    limits = _ExtractionLimits(
        max_archive_bytes=max_archive_bytes,
        max_entry_bytes=max_entry_bytes,
        max_total_uncompressed_bytes=max_total_uncompressed_bytes,
        max_entry_count=max_entry_count,
        include_docx_locations=include_docx_locations,
    )
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(target), open_flags)
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise OfficePreviewError(
                    "not_a_regular_file",
                    "Target path must be a regular file.",
                    status_code=400,
                )
            if include_sha256 and st.st_size <= limits.max_archive_bytes:
                raw = handle.read(limits.max_archive_bytes + 1)
                preview = _extract_from_stream(
                    io.BytesIO(raw), filename=target.name, archive_size=len(raw), limits=limits,
                )
                preview["sha256"] = hashlib.sha256(raw).hexdigest()
                return preview
            return _extract_from_stream(
                handle,
                filename=target.name,
                archive_size=st.st_size,
                limits=limits,
            )
    except OfficePreviewError:
        raise
    except FileNotFoundError as exc:
        raise OfficePreviewError(
            "file_not_found",
            "File was not found in the session workspace.",
            status_code=404,
        ) from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise OfficePreviewError(
                "symlink_escape",
                "Symbolic link at target path is not allowed.",
                status_code=403,
            ) from exc
        raise OfficePreviewError(
            "file_unreadable",
            f"Unable to read Office file: {exc}",
            status_code=403,
        ) from exc


def extract_office_preview(
    path: str,
    allowed_roots: Sequence[Path | str],
    *,
    base_root: Path | str | None = None,
    max_archive_bytes: int = MAX_ARCHIVE_BYTES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_total_uncompressed_bytes: int = MAX_TOTAL_UNCOMPRESSED_BYTES,
    max_entry_count: int = MAX_ENTRY_COUNT,
) -> dict[str, Any]:
    """Resolve `path` strictly within `allowed_roots` and extract Office preview data."""
    target = resolve_office_path(path, allowed_roots, base_root=base_root)
    return extract_office_preview_file(
        target,
        max_archive_bytes=max_archive_bytes,
        max_entry_bytes=max_entry_bytes,
        max_total_uncompressed_bytes=max_total_uncompressed_bytes,
        max_entry_count=max_entry_count,
    )
