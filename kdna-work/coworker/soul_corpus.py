"""Bounded zero-token corpus ingestion & structural chunking for Soul KDNA.

Supports:
* Files: ``.pdf`` (pypdf + outline chapters), ``.docx`` (python-docx + heading
  sections), ``.md``/``.markdown`` (``#``/``##`` heading splitter), ``.txt``
* Pasted long-form essays / book excerpts / articles
* Public HTTP(S) URLs with strict SSRF protection via ``coworker.web.guard``

All parsing and chunking run strictly locally at 0 LLM tokens (~3,200 chars per
chunk, capped at 60 chunks per source).
"""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from .web.fetch import _html_to_text
from .web.guard import check_url, get_checked

logger = logging.getLogger("coworker.soul_corpus")

MAX_PDF_BYTES = 12 * 1024 * 1024
MAX_DOCX_BYTES = 12 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_DOCX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_URL_HTML_BYTES = 4 * 1024 * 1024
MIN_CORPUS_CHARS = 20
TARGET_CHUNK_CHARS = 3200
MAX_CHUNKS_PER_SOURCE = 60

_DOCX_HEADING_RE = re.compile(r"^(?:heading|标题)\s*([1-9])$", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?\.])\s+|\n+")


class CorpusImportError(Exception):
    """Structured error raised during local corpus parsing or SSRF-checked fetch."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_line_breaks(raw: str) -> str:
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def extract_markdown_sections(text: str) -> list[tuple[str, str]]:
    """Split Markdown text on ``# `` and ``## `` headings."""
    lines = text.split("\n")
    sections: list[tuple[str, str]] = []
    current_heading = ""
    current_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("# ") or stripped.startswith("## "):
            body = "\n".join(current_lines).strip()
            if body:
                sections.append((current_heading, body))
            heading = stripped.lstrip("#").strip()[:48]
            current_heading = heading
            current_lines = []
        else:
            current_lines.append(line)

    trailing = "\n".join(current_lines).strip()
    if trailing:
        sections.append((current_heading, trailing))
    return sections


def _split_by_sentences(paragraph: str, limit: int) -> list[str]:
    pieces = [p.strip() for p in _SENTENCE_SPLIT_RE.split(paragraph) if p and p.strip()]
    if not pieces:
        pieces = [paragraph]

    slices: list[str] = []
    buf = ""
    for sentence in pieces:
        if len(sentence) > limit:
            if buf:
                slices.append(buf)
                buf = ""
            for i in range(0, len(sentence), limit):
                part = sentence[i : i + limit].strip()
                if part:
                    slices.append(part)
        elif not buf:
            buf = sentence
        elif len(buf) + 1 + len(sentence) <= limit:
            buf = f"{buf} {sentence}"
        else:
            slices.append(buf)
            buf = sentence
    if buf:
        slices.append(buf)
    return slices or [paragraph[:limit]]


def split_oversized_text(text: str, limit: int = TARGET_CHUNK_CHARS) -> list[str]:
    """Split text cleanly along paragraph boundaries, falling back to sentences."""
    if len(text) <= limit:
        return [text]

    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    slices: list[str] = []
    buf = ""

    def _flush() -> None:
        nonlocal buf
        cleaned = buf.strip()
        if cleaned:
            slices.append(cleaned)
        buf = ""

    for para in paragraphs:
        if len(para) > limit:
            _flush()
            slices.extend(_split_by_sentences(para, limit))
        elif not buf:
            buf = para
        elif len(buf) + 2 + len(para) <= limit:
            buf = f"{buf}\n\n{para}"
        else:
            _flush()
            buf = para
    _flush()
    return slices


def chunk_sections(
    sections: list[tuple[str, str]],
    *,
    limit: int = TARGET_CHUNK_CHARS,
    max_chunks: int = MAX_CHUNKS_PER_SOURCE,
) -> list[dict[str, Any]]:
    """Convert ``[(heading, text), ...]`` into indexed, SHA-256-stamped chunks."""
    chunks: list[dict[str, Any]] = []
    ordinal = 1

    for heading_raw, body_raw in sections:
        if len(chunks) >= max_chunks:
            break
        body = body_raw.strip()
        if not body:
            continue
        slices = split_oversized_text(body, limit=limit)
        for part_idx, part_text in enumerate(slices):
            if len(chunks) >= max_chunks:
                break
            if heading_raw:
                heading = (
                    f"{heading_raw} ({part_idx + 1}/{len(slices)})"
                    if len(slices) > 1
                    else heading_raw
                )
            else:
                heading = f"第 {ordinal} 节"
            chunks.append(
                {
                    "index": ordinal - 1,
                    "heading": heading[:64],
                    "text": part_text,
                    "sha256": sha256_hex(part_text),
                    "completed": False,
                    "extracted_count": 0,
                }
            )
            ordinal += 1
    return chunks


def _build_draft(
    *,
    title: str,
    text: str,
    source_type: str,
    explicit_sections: Optional[list[tuple[str, str]]] = None,
    chunk_limit: int = TARGET_CHUNK_CHARS,
) -> dict[str, Any]:
    normalized = normalize_line_breaks(text)
    if len(normalized) < MIN_CORPUS_CHARS:
        raise CorpusImportError(
            "SOUL_CORPUS_EMPTY",
            "Content is too short or contains no readable text (minimum 20 characters)",
        )

    if explicit_sections:
        sections = explicit_sections
    else:
        md_sections = extract_markdown_sections(normalized)
        sections = md_sections if len(md_sections) >= 2 else [("", normalized)]

    chunks = chunk_sections(sections, limit=chunk_limit)
    if not chunks:
        raise CorpusImportError(
            "SOUL_CORPUS_EMPTY",
            "Could not build readable chunks from the supplied content",
        )

    resolved_title = title.strip()[:64]
    if not resolved_title:
        first_line = next(
            (ln.lstrip("#* >\t ").strip() for ln in normalized.splitlines() if ln.strip()),
            "",
        )
        resolved_title = first_line[:36] if len(first_line) >= 2 else "未命名文稿"

    return {
        "title": resolved_title,
        "source_type": source_type,
        "sha256": sha256_hex(normalized),
        "total_characters": len(normalized),
        "chunks": chunks,
    }


def parse_pdf_bytes(raw_bytes: bytes, *, title: str) -> dict[str, Any]:
    """Extract embedded text (and outline chapters when present) from PDF bytes."""
    if len(raw_bytes) > MAX_PDF_BYTES:
        raise CorpusImportError(
            "SOUL_CORPUS_TOO_LARGE",
            f"PDF exceeds maximum allowed size ({MAX_PDF_BYTES // (1024 * 1024)} MB)",
        )
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw_bytes), strict=False)
        if reader.is_encrypted:
            try:
                res = reader.decrypt("")
                if not res:
                    raise CorpusImportError(
                        "SOUL_CORPUS_ENCRYPTED_PDF",
                        "Password-protected PDF cannot be parsed automatically",
                    )
            except CorpusImportError:
                raise
            except Exception as exc:
                raise CorpusImportError(
                    "SOUL_CORPUS_ENCRYPTED_PDF",
                    "Password-protected PDF cannot be parsed automatically",
                ) from exc

        page_texts: list[str] = []
        for page in reader.pages:
            txt = normalize_line_breaks(page.extract_text() or "")
            page_texts.append(txt)

        full_text = "\n\n".join(p for p in page_texts if p)
        if len(full_text) < MIN_CORPUS_CHARS:
            raise CorpusImportError(
                "SOUL_CORPUS_EMPTY",
                "PDF contains too little extractable text (scanned images are not OCR-parsed)",
            )

        # Recover chapter anchors from PDF outline when available
        anchors: list[tuple[int, str]] = []
        try:
            raw_outline = getattr(reader, "outline", None) or []
            for item in raw_outline:
                if isinstance(item, list):
                    continue
                label = str(getattr(item, "title", "") or "").strip()[:48]
                if not label:
                    continue
                try:
                    page_idx = reader.get_destination_page_number(item)
                except Exception:
                    continue
                if isinstance(page_idx, int) and 0 <= page_idx < len(page_texts):
                    anchors.append((page_idx, label))
        except Exception:
            anchors = []

        explicit_sections: list[tuple[str, str]] = []
        if len(anchors) >= 2:
            anchors.sort(key=lambda pair: pair[0])
            deduped: list[tuple[int, str]] = []
            for idx, lbl in anchors:
                if not deduped or deduped[-1][0] != idx:
                    deduped.append((idx, lbl))
            for i, (start_idx, lbl) in enumerate(deduped):
                end_idx = deduped[i + 1][0] if i + 1 < len(deduped) else len(page_texts)
                if end_idx <= start_idx:
                    continue
                body = "\n\n".join(p for p in page_texts[start_idx:end_idx] if p)
                if body:
                    explicit_sections.append((lbl, body))

        return _build_draft(
            title=title,
            text=full_text,
            source_type="file",
            explicit_sections=explicit_sections or None,
        )
    except CorpusImportError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CorpusImportError(
            "SOUL_CORPUS_UNREADABLE",
            f"Could not read PDF file: {exc.__class__.__name__}",
        ) from exc


def parse_docx_bytes(raw_bytes: bytes, *, title: str) -> dict[str, Any]:
    """Extract headings, paragraphs, and table text from ``.docx`` bytes safely."""
    if len(raw_bytes) > MAX_DOCX_BYTES:
        raise CorpusImportError(
            "SOUL_CORPUS_TOO_LARGE",
            f"DOCX exceeds maximum allowed size ({MAX_DOCX_BYTES // (1024 * 1024)} MB)",
        )
    # Guard against corrupt / zip-bomb archives before handing to python-docx
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise CorpusImportError(
                    "SOUL_CORPUS_TOO_LARGE",
                    "DOCX archive uncompressed content exceeds safety limit",
                )
    except CorpusImportError:
        raise
    except Exception as exc:
        raise CorpusImportError(
            "SOUL_CORPUS_UNREADABLE",
            "Invalid or corrupt DOCX archive",
        ) from exc

    try:
        from docx import Document

        doc = Document(io.BytesIO(raw_bytes))
        sections: list[tuple[str, str]] = []
        current_heading = ""
        current_parts: list[str] = []
        all_parts: list[str] = []

        for para in doc.paragraphs:
            text = (para.text or "").strip()
            if not text:
                continue
            style_name = str(getattr(getattr(para, "style", None), "name", "") or "").strip()
            is_heading = bool(_DOCX_HEADING_RE.match(style_name) or style_name.lower() == "title")
            if is_heading:
                if current_parts:
                    sections.append((current_heading, "\n\n".join(current_parts)))
                    current_parts = []
                current_heading = text[:48]
                all_parts.append(text)
            else:
                current_parts.append(text)
                all_parts.append(text)

        for table in doc.tables:
            row_lines: list[str] = []
            for row in table.rows:
                vals = [(cell.text or "").strip() for cell in row.cells]
                line = " | ".join(v for v in vals if v)
                if line:
                    row_lines.append(line)
            if row_lines:
                block = "\n".join(row_lines)
                current_parts.append(block)
                all_parts.append(block)

        if current_parts:
            sections.append((current_heading, "\n\n".join(current_parts)))

        full_text = "\n\n".join(all_parts)
        return _build_draft(
            title=title,
            text=full_text,
            source_type="file",
            explicit_sections=sections if len(sections) >= 2 else None,
        )
    except CorpusImportError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CorpusImportError(
            "SOUL_CORPUS_UNREADABLE",
            f"Could not read DOCX file: {exc.__class__.__name__}",
        ) from exc


def parse_file_b64(
    content_b64: str,
    *,
    filename: str = "",
    title: str = "",
) -> dict[str, Any]:
    """Decode base64 file bytes and parse ``.pdf``, ``.docx``, ``.md``, or ``.txt``."""
    if not isinstance(content_b64, str) or not content_b64.strip():
        raise CorpusImportError("SOUL_CORPUS_INVALID", "content_b64 is required for file import")
    try:
        raw_bytes = base64.b64decode(content_b64.strip(), validate=False)
    except Exception as exc:
        raise CorpusImportError("SOUL_CORPUS_INVALID", "content_b64 is not valid base64") from exc
    if not raw_bytes:
        raise CorpusImportError("SOUL_CORPUS_EMPTY", "uploaded file is empty")

    clean_name = Path(filename or "document.txt").name
    ext = Path(clean_name).suffix.lower()
    resolved_title = title.strip() or Path(clean_name).stem or clean_name

    if ext == ".pdf" or raw_bytes.startswith(b"%PDF-"):
        return parse_pdf_bytes(raw_bytes, title=resolved_title)
    if ext == ".docx":
        return parse_docx_bytes(raw_bytes, title=resolved_title)
    if ext not in ("", ".md", ".markdown", ".txt", ".text"):
        raise CorpusImportError(
            "SOUL_CORPUS_UNSUPPORTED_FORMAT",
            f"Unsupported file type {ext!r}; supported formats are .pdf, .docx, .md, .txt",
        )
    if len(raw_bytes) > MAX_TEXT_BYTES:
        raise CorpusImportError(
            "SOUL_CORPUS_TOO_LARGE",
            f"Text file exceeds maximum allowed size ({MAX_TEXT_BYTES // (1024 * 1024)} MB)",
        )
    decoded: Optional[str] = None
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gb18030"):
        try:
            decoded = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        raise CorpusImportError(
            "SOUL_CORPUS_UNREADABLE",
            "Could not decode text file; please provide UTF-8 text or Markdown",
        )
    return _build_draft(title=resolved_title, text=decoded, source_type="file")


def parse_pasted_text(text: str, *, title: str = "") -> dict[str, Any]:
    """Parse pasted long-form prose or Markdown into bounded chunks."""
    if not isinstance(text, str) or not text.strip():
        raise CorpusImportError("SOUL_CORPUS_EMPTY", "text is required for paste import")
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise CorpusImportError(
            "SOUL_CORPUS_TOO_LARGE",
            f"Pasted text exceeds maximum allowed size ({MAX_TEXT_BYTES // (1024 * 1024)} MB)",
        )
    return _build_draft(title=title, text=text, source_type="paste")


class _TitleExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag.lower() == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title and data.strip():
            self.parts.append(data.strip())


def _extract_html_title(html: str) -> str:
    parser = _TitleExtractor()
    try:
        parser.feed(html[:65_536])
    except Exception:
        pass
    return " ".join(parser.parts).strip()[:64]


def validate_public_corpus_url(url: str) -> str:
    """Enforce strict SSRF protection for URL corpus ingestion.

    Rejects non-http(s) schemes, loopback, link-local, RFC1918 private networks,
    CGNAT, IPv6-mapped private addresses, cloud metadata endpoints, and unsafe
    hostnames via ``coworker.web.guard.check_url``.
    """
    raw = str(url or "").strip()
    if not raw:
        raise CorpusImportError("SOUL_CORPUS_URL_INVALID", "url is required")
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https"):
        raise CorpusImportError(
            "SOUL_CORPUS_SSRF_BLOCKED",
            "Only http:// and https:// URLs are allowed",
        )
    if not parts.hostname:
        raise CorpusImportError("SOUL_CORPUS_URL_INVALID", "URL must include a hostname")
    try:
        check_url(raw, allow_proxy_tun=False)
    except PermissionError as exc:
        raise CorpusImportError("SOUL_CORPUS_SSRF_BLOCKED", str(exc)) from exc
    except Exception as exc:
        raise CorpusImportError("SOUL_CORPUS_URL_INVALID", f"Invalid URL: {exc}") from exc
    return raw


def parse_public_url(
    url: str,
    *,
    title: str = "",
    url_fetcher: Optional[Callable[[str], tuple[str, str]]] = None,
) -> dict[str, Any]:
    """Fetch a public HTTP(S) URL with SSRF pinning and chunk its readable text.

    ``url_fetcher``, when provided (for deterministic testing), is called ONLY
    AFTER ``validate_public_corpus_url`` succeeds, returning ``(content_type, body)``.
    """
    safe_url = validate_public_corpus_url(url)

    if url_fetcher is not None:
        try:
            ctype, body = url_fetcher(safe_url)
        except CorpusImportError:
            raise
        except PermissionError as exc:
            raise CorpusImportError("SOUL_CORPUS_SSRF_BLOCKED", str(exc)) from exc
        except Exception as exc:
            raise CorpusImportError(
                "SOUL_CORPUS_FETCH_FAILED",
                f"Failed to fetch article: {exc}",
            ) from exc
    else:
        try:
            import httpx

            with httpx.Client(
                follow_redirects=False,
                timeout=20.0,
                trust_env=False,
                headers={"User-Agent": "kdna-work-soul/0.1 (+local-corpus)"},
            ) as client:
                resp = get_checked(client, safe_url, allow_proxy_tun=False)
                resp.raise_for_status()
                raw_bytes = resp.content[:MAX_URL_HTML_BYTES]
                ctype = resp.headers.get("content-type", "")
                encoding = resp.encoding or "utf-8"
                body = raw_bytes.decode(encoding, errors="replace")
        except PermissionError as exc:
            raise CorpusImportError("SOUL_CORPUS_SSRF_BLOCKED", str(exc)) from exc
        except Exception as exc:
            raise CorpusImportError(
                "SOUL_CORPUS_FETCH_FAILED",
                f"Failed to fetch public URL: {exc}",
            ) from exc

    is_html = "html" in (ctype or "").lower() or "<html" in body[:512].lower()
    extracted_title = title.strip()
    if is_html:
        if not extracted_title:
            extracted_title = _extract_html_title(body)
        readable = _html_to_text(body)
    else:
        readable = body

    if not extracted_title:
        extracted_title = urlsplit(safe_url).hostname or "网页文章"

    return _build_draft(title=extracted_title, text=readable, source_type="url")
