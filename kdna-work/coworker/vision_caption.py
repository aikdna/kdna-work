"""Image caption fallback for text-only models.

When the ACTIVE model cannot see images (`ModelCapabilities.vision` False) but a
perception model is configured, image parts are replaced by a text caption
produced by that vision model — instead of the dead placeholder
`[image attachment — not viewable by this model]`. This mirrors
`pdf_support.adapt_content`: it runs at send time, never mutates the persisted
history, re-decides per call (a mid-session switch to a vision model sends the
real image again), and falls back to the placeholder when no vision model is
configured or the caption call fails.

Captions are cached by (vision model, image content hash) so a replayed history
— which re-sends every image each turn — does not re-invoke the vision model.
The cache is module-level and bounded, like pdf_support's.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# The caption prompt asks for an objective, information-complete description plus
# verbatim transcription of visible text, so a text-only assistant can reason over
# the image's *content* without ever seeing the pixels.
CAPTION_PROMPT = (
    "You are a precise image descriptor for a text-only assistant that cannot "
    "see this image. Describe it in dense, objective detail: what it depicts, "
    "its layout and structure, colors, and any visible text (transcribe the "
    "text verbatim, including numbers and labels). Be information-complete "
    "enough that a reader could reconstruct the image from your description "
    "alone. Do not editorialize or answer questions about it."
)

# Cap the caption length so a pathological vision model can't flood the turn.
MAX_CAPTION_CHARS = 8_000

# (vision_model, sha256(image data-url)) -> caption text. Bounded LRU-ish cache.
_caption_cache: dict[tuple[str, str], str] = {}
_CACHE_MAX = 64


def image_hash(data_url: str) -> str:
    return hashlib.sha256(data_url.encode("ascii", "ignore")).hexdigest()


def is_data_image(url: Any) -> bool:
    return isinstance(url, str) and url.startswith("data:image/") and ";base64," in url


def cached_caption(key: tuple[str, str]) -> Optional[str]:
    return _caption_cache.get(key)


def _store_caption(key: tuple[str, str], text: str) -> None:
    if len(_caption_cache) >= _CACHE_MAX:
        _caption_cache.pop(next(iter(_caption_cache)))
    _caption_cache[key] = text


def clear_caption_cache() -> None:
    """Test/diagnostic hook."""
    _caption_cache.clear()


async def caption_image(
    provider: Any,
    vision_model: str,
    data_url: str,
    *,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Optional[str]:
    """One vision-model caption for an image data URL. Returns None on any failure
    (missing model, provider error, empty output) — callers fall back to the
    placeholder, never to a hard error."""

    def _call() -> Optional[str]:
        try:
            # The worker may have waited in an executor queue after Stop. Once
            # dispatched, keep its result and normal provider usage accounting.
            if is_cancelled is not None and is_cancelled():
                return None
            turn = provider.complete(
                model=vision_model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": CAPTION_PROMPT},
                            {
                                "type": "image_url",
                                "image_url": {"url": data_url},
                            },
                        ],
                    }
                ],
            )
            text = (turn.text or "").strip()
            return text[:MAX_CAPTION_CHARS] or None
        except Exception:
            logger.warning("image caption call failed", exc_info=True)
            return None

    return await asyncio.to_thread(_call)


async def caption_or_none(
    provider: Any,
    vision_model: str,
    data_url: str,
    *,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Optional[str]:
    """Cached caption lookup + compute. Never raises; None means "no caption
    available, use the placeholder"."""
    if not vision_model or not is_data_image(data_url):
        return None
    key = (vision_model, image_hash(data_url))
    cached = cached_caption(key)
    if cached is not None:
        return cached
    if is_cancelled is not None and is_cancelled():
        return None
    text = await caption_image(
        provider, vision_model, data_url, is_cancelled=is_cancelled,
    )
    if text:
        _store_caption(key, text)
    return text
