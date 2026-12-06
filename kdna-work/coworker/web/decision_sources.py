"""Bound public source excerpts and match citations against what the reviewer saw.

The engine controls which successful built-in tool results may enter this catalog.
Finding a quote in a page does not establish that its publisher or claim is applicable.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import unquote, urlsplit

from ..memory.bitemporal import detect_secret_leak
from .fetch import _html_to_text

_DEFAULT_REVIEW_CHARS = 8_000
_HTML_MARKUP = re.compile(r"^<(?:!doctype\s+html|[a-z][\w-]*)\b|<(?:script|style|template|noscript|svg)\b", re.I)
_PLACEHOLDER = re.compile(
    r"^(?:just a moment\b|checking your browser\b|verify you are human\b|access denied\b|"
    r"request blocked\b|(?:please |you need to )?enable javascript\b|"
    r"javascript is required\b|请启用\s*javascript|请稍候|错误[。.!：:\s]+处理你的请求时出错)",
    re.I,
)
_URL_CREDENTIAL_FIELD = re.compile(
    r"(?:^|[?&;])(?:(?:(?:access|auth|id|refresh|session)[_-]?)?token|api[_-]?key|"
    r"client[_-]?secret|password|authorization|sig(?:nature)?|"
    r"x[_-](?:amz|goog)[_-](?:signature|credential|security[_-]token))=",
    re.I,
)
_SECONDARY_REFERENCE_HOSTS = frozenset({
    "wikipedia.org",
    "wikivoyage.org",
    "wikitravel.org",
    "baike.baidu.com",
    "baike.sogou.com",
    "baike.so.com",
    "baike.com",
    "hudong.com",
    "fandom.com",
})


@dataclass(frozen=True)
class SourceRead:
    id: str
    url: str
    text: str


def is_secondary_reference(url: Any) -> bool:
    """Return True for community encyclopedias and wikis that do not confirm current operations."""
    key = _url_key(url)
    if key is None:
        return False
    host = key[1].lower().rstrip(".")
    return any(host == domain or host.endswith(f".{domain}") for domain in _SECONDARY_REFERENCE_HOSTS)


def _url_key(url: Any) -> tuple[str, str, int | None, str, str] | None:
    if not isinstance(url, str) or not url or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return None
        default_port = 443 if parts.scheme == "https" else 80
        port = parts.port
    except ValueError:
        return None
    # URLs go into review and may become clickable citations. Drop signed or
    # credential-bearing URLs entirely so their public identity stays exact.
    if (_URL_CREDENTIAL_FIELD.search(unquote(parts.query))
            or _URL_CREDENTIAL_FIELD.search(unquote(parts.fragment))
            or detect_secret_leak(url) or detect_secret_leak(unquote(url))):
        return None
    return parts.scheme, parts.hostname, None if port == default_port else port, parts.path or "/", parts.query


def source_read(source_id: str, result: Any) -> SourceRead | None:
    """Record readable text at a successful tool result's final URL."""
    if not isinstance(source_id, str) or not source_id.strip() or not isinstance(result, Mapping):
        return None
    if (result.get("error") or result.get("isError") is True or result.get("refused") is True
            or result.get("ok") is False or result.get("success") is False
            or result.get("method") == "snippet_fallback" or result.get("fetch_degraded") is True):
        return None
    url = result.get("url")
    text = result.get("text")
    if _url_key(url) is None or not isinstance(text, str) or "\x00" in text:
        return None
    content_type = str(result.get("content_type") or "").split(";", 1)[0].strip().lower()
    if content_type in {"text/css", "application/pdf"} or content_type.endswith(("javascript", "ecmascript")):
        return None
    text = text.strip()
    if _HTML_MARKUP.search(text):
        text = _html_to_text(text).strip()
    if not text or _PLACEHOLDER.match(text):
        return None
    return SourceRead(source_id, url, text)


def matches_url(source: SourceRead, url: str) -> bool:
    """Compare the complete resource identity, ignoring the in-page anchor."""
    key = _url_key(url)
    return key is not None and key == _url_key(source.url)


def matches_quote(source: SourceRead, quote: str) -> bool:
    """Match literal wording while allowing layout whitespace to differ."""
    if not isinstance(quote, str) or not quote.strip():
        return False
    return " ".join(quote.split()) in " ".join(source.text.split())


def pack_sources(
    sources: Iterable[SourceRead] | Mapping[str, SourceRead], max_chars: int = _DEFAULT_REVIEW_CHARS,
) -> dict[str, SourceRead]:
    """Limit total body characters, reusing the allocation of short pages."""
    entries = sources.values() if isinstance(sources, Mapping) else sources
    distinct: dict[tuple[str, str], SourceRead] = {}
    for source in entries:
        key = _url_key(source.url)
        host = key[1].lower() if key is not None else source.url
        dedup_key = (host, source.text)
        existing = distinct.get(dedup_key)
        if existing is None or len(source.url) <= len(existing.url):
            distinct[dedup_key] = source
    by_id = {source.id: source for source in distinct.values()}
    ordered = sorted(by_id.values(), key=lambda source: len(source.text))
    remaining = max(0, max_chars)
    excerpts: dict[str, str] = {}
    for index, source in enumerate(ordered):
        share = remaining // (len(ordered) - index)
        excerpt = source.text[:share]
        if excerpt:
            excerpts[source.id] = excerpt
            remaining -= len(excerpt)
    return {
        source_id: replace(source, text=excerpts[source_id])
        for source_id, source in by_id.items() if source_id in excerpts
    }
