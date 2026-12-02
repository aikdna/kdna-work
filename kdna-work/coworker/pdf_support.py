"""Local PDF handling for models without native PDF support.

The canonical history always stores a PDF attachment as an OpenAI `file` content part
(attachments.py). At send time the engine checks the ACTIVE model's capabilities
(`ModelCapabilities.pdf`) and, when the model can't take PDFs natively, replaces the
file part right before the provider call — the stored history is never mutated, so
switching to a PDF-capable model mid-session sends the real document again.

Two fallback modes (user setting, Settings → Token savings):
  - "text"   — extract embedded text locally (pypdf; pure Python).
  - "images" — render each page to a PNG (pypdfium2) and send as image parts; only
               useful when the model has vision, else it degrades to text anyway.

Everything runs locally — the document never goes to any vendor "file extract"
endpoint. Results are cached by content hash because the history is replayed on every
turn.
"""

from __future__ import annotations

import base64
import hashlib
import io
import logging
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)

MAX_EXTRACT_CHARS = 200_000  # match attachments.MAX_TEXT_CHARS
RASTER_SCALE = 2.0  # ~144 dpi; readable text without giant payloads
RASTER_MAX_PAGES = 100  # hard ceiling; the user's page threshold gates at attach time

FALLBACK_MODES = ("text", "images")

# Global user preference, set by the server manager from prefs at startup and on
# settings change. CLI/library use keeps the "text" default.
_fallback_mode = "text"


def set_fallback_mode(mode: Any) -> str:
    global _fallback_mode
    _fallback_mode = mode if mode in FALLBACK_MODES else "text"
    return _fallback_mode


def fallback_mode() -> str:
    return _fallback_mode


# (sha256 of data URL, operation) → result. Tiny LRU-ish cache: history replays every
# turn, and extraction/rasterization of a 10MB PDF is the expensive part.
_cache: dict[tuple[str, str], Any] = {}
_CACHE_MAX = 8


def _cached(key: tuple[str, str], compute):
    if key in _cache:
        return _cache[key]
    value = compute()
    if len(_cache) >= _CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    _cache[key] = value
    return value


def _digest(file_data: str) -> str:
    return hashlib.sha256(file_data.encode("ascii", "ignore")).hexdigest()


def _pdf_bytes(file_data: str) -> Optional[bytes]:
    prefix = "data:application/pdf;base64,"
    if not isinstance(file_data, str) or not file_data.startswith(prefix):
        return None
    try:
        return base64.b64decode(file_data[len(prefix) :], validate=False)
    except Exception:
        return None


def inspect(file_data: str) -> dict[str, Any]:
    """Page count + size for a PDF data URL — the attach-time threshold check.

    Never raises: `{"ok": False, "error": ...}` for anything unreadable.
    """
    raw = _pdf_bytes(file_data)
    if raw is None:
        return {"ok": False, "error": "not a PDF data URL"}
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted:
            try:
                reader.decrypt("")  # unencrypted-with-owner-password PDFs open this way
            except Exception:
                return {"ok": False, "error": "PDF is password-protected"}
        return {"ok": True, "pages": len(reader.pages), "bytes": len(raw)}
    except Exception as exc:
        return {"ok": False, "error": f"could not read PDF: {exc.__class__.__name__}"}


@dataclass(frozen=True)
class _TextExtraction:
    text: Optional[str]
    pages_checked: int = 0
    total_pages: Optional[int] = None
    truncated: bool = False

    @property
    def provided_chars(self) -> int:
        return len(self.text) if self.text is not None else 0

    def coverage_note(self) -> str:
        """Report observed text coverage, not PDF comprehension or inferred OCR."""
        notes = [f"{self.provided_chars} text characters provided"]
        if self.total_pages is None:
            notes.append("page coverage unknown")
        else:
            checked = f"1-{self.pages_checked}" if self.pages_checked else "none"
            notes.append(
                f"embedded-text extraction checked pages {checked} of {self.total_pages}"
            )
            if self.pages_checked < self.total_pages:
                notes.append(
                    f"pages {self.pages_checked + 1}-{self.total_pages} not checked; "
                    "their text coverage is unknown"
                )
        if self.truncated:
            notes.append(
                "partial text: truncated at the character limit; extracted text omitted"
            )
        notes.append("images/scanned content not read by text extraction")
        return "; ".join(notes)


def _extract_text_result(file_data: str) -> _TextExtraction:
    """Cache text and coverage together so replay cannot lose omission metadata.

    Stop at the existing character ceiling. A page beyond that boundary is
    unchecked, not necessarily omitted text: it may be blank or image-only.
    """

    def compute() -> _TextExtraction:
        raw = _pdf_bytes(file_data)
        if raw is None:
            return _TextExtraction(None)
        pages_checked = 0
        total_pages = None
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(raw), strict=False)
            total_pages = len(reader.pages)
            chunks: list[str] = []
            total = 0
            truncated = False
            for page in reader.pages:
                if total >= MAX_EXTRACT_CHARS:
                    break
                text = page.extract_text() or ""
                pages_checked += 1
                if text:
                    # Separators are provided characters too; do not inspect an
                    # extra page merely because the old count excluded them.
                    chunk = ("\n\n" if chunks else "") + text
                    remaining = MAX_EXTRACT_CHARS - total
                    truncated = len(chunk) > remaining
                    supplied = chunk[:remaining]
                    chunks.append(supplied)
                    total += len(supplied)
            return _TextExtraction("".join(chunks), pages_checked, total_pages, truncated)
        except Exception:
            logger.warning("pdf text extraction failed", exc_info=True)
            # Preserve the old failure contract: partial text from a failed
            # extraction is not promoted to success or sent to the model.
            return _TextExtraction(None, pages_checked, total_pages)

    return _cached((_digest(file_data), f"text-coverage:{MAX_EXTRACT_CHARS}"), compute)


def extract_text(file_data: str) -> Optional[str]:
    """Capped embedded text, "" for no text, or None for an extraction failure.

    Legacy callers keep their return type; model adaptation also uses the cached
    coverage so text extraction is never presented as complete PDF reading.
    """
    return _extract_text_result(file_data).text


def _encode_png(
    width: int, height: int, pixels: bytes, stride: int, channels: int
) -> bytes:
    """Minimal PNG writer (RGB/RGBA, 8-bit) so we don't ship Pillow just for this —
    the packaged sidecar deliberately excludes PIL (bundle size, signing surface)."""
    import struct
    import zlib

    color_type = 6 if channels == 4 else 2
    row_bytes = width * channels
    scanlines = bytearray()
    for y in range(height):
        scanlines.append(0)  # filter: None
        start = y * stride
        scanlines.extend(pixels[start : start + row_bytes])

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(scanlines), 6))
        + chunk(b"IEND", b"")
    )


def rasterize(file_data: str, max_pages: int = RASTER_MAX_PAGES) -> Optional[list[str]]:
    """Each page as a PNG data URL, or None when rendering isn't possible
    (pypdfium2 missing or the document is broken) — callers fall back to text."""

    def compute() -> Optional[list[str]]:
        raw = _pdf_bytes(file_data)
        if raw is None:
            return None
        try:
            import pypdfium2

            doc = pypdfium2.PdfDocument(raw)
            pages: list[str] = []
            try:
                for index in range(min(len(doc), max_pages)):
                    # rev_byteorder flips pdfium's native BGR(A) to the RGB(A) PNG wants.
                    bitmap = doc[index].render(scale=RASTER_SCALE, rev_byteorder=True)
                    png = _encode_png(
                        bitmap.width,
                        bitmap.height,
                        bytes(bitmap.buffer),
                        bitmap.stride,
                        bitmap.n_channels,
                    )
                    encoded = base64.b64encode(png).decode("ascii")
                    pages.append(f"data:image/png;base64,{encoded}")
            finally:
                doc.close()
            return pages or None
        except Exception:
            logger.warning("pdf rasterization failed", exc_info=True)
            return None

    return _cached((_digest(file_data), f"images:{max_pages}"), compute)


def adapt_content(
    content: list[dict[str, Any]],
    caps: Any,
    *,
    vision_model_configured: bool = False,
) -> list[dict[str, Any]]:
    """Replace `file` parts for a model without native PDF support.

    vision + "images" mode → page-image parts; otherwise extracted text. When a
    perception model is configured for a text-only model, page images are rendered
    anyway (so the engine can caption them): image-based PDFs (scanned / slide
    exports) with no extractable text get rendered pages for captioning instead of a
    dead "no text" note. Both paths end in a VISIBLE text note when nothing usable
    comes out — a PDF must never silently vanish from the turn.
    """
    can_see = getattr(caps, "vision", False)
    out: list[dict[str, Any]] = []
    for part in content:
        if not (isinstance(part, dict) and part.get("type") == "file"):
            out.append(part)
            continue
        file = part.get("file") or {}
        name = str(file.get("filename") or "attachment.pdf")
        file_data = file.get("file_data") or ""

        if fallback_mode() == "images" and (can_see or vision_model_configured):
            images = rasterize(file_data)
            if images:
                out.append(
                    {
                        "type": "text",
                        "text": f"[Attached PDF: {name} — {len(images)} page image(s), rendered locally]",
                    }
                )
                out.extend(
                    {"type": "image_url", "image_url": {"url": url}} for url in images
                )
                continue

        extraction = _extract_text_result(file_data)
        text = extraction.text
        empty_reason = (
            "text extraction failed" if text is None
            else "no extractable text (blank or scanned)"
        )
        if text:
            out.append(
                {
                    "type": "text",
                    "text": (
                        f"[Attached PDF: {name} — text extracted locally; "
                        f"this model has no native PDF support; "
                        f"{extraction.coverage_note()}]\n{text}"
                    ),
                }
            )
        elif vision_model_configured and not can_see:
            images = rasterize(file_data)
            if images:
                out.append(
                    {
                        "type": "text",
                        "text": f"[Attached PDF: {name} — {len(images)} page image(s), rendered for captioning]",
                    }
                )
                out.extend(
                    {"type": "image_url", "image_url": {"url": url}} for url in images
                )
            else:
                out.append(
                    {
                        "type": "text",
                        "text": (
                            f"[Attached PDF: {name} — {empty_reason}; "
                            f"page rendering unavailable; {extraction.coverage_note()}]"
                        ),
                    }
                )
        else:
            out.append(
                {
                    "type": "text",
                    "text": (
                        f"[Attached PDF: {name} — {empty_reason}; "
                        f"{extraction.coverage_note()}]"
                    ),
                }
            )
    return out
