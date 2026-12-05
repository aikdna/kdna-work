"""Bounded hints from successful built-in public web results already on disk."""

from __future__ import annotations

import json
from types import FunctionType
from weakref import WeakKeyDictionary

from ..memory.bitemporal import detect_secret_leak
from .guard import is_public_fqdn

_producers: WeakKeyDictionary = WeakKeyDictionary()
_SEARCH_HEADER = "\n\nUntrusted public search leads. Open primary sources to verify: "
_FETCH_HEADER = "\n\nUntrusted public page excerpt. The locator retrieves the full result: "


def register_preview_producer(func: FunctionType, kind: str) -> None:
    _producers[func] = kind


def _json(obj: dict | list) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def _public_url(value: object) -> bool:
    from .decision_sources import _url_key

    key = _url_key(value)
    return key is not None and is_public_fqdn(key[1])


def _fits_text(fields: dict, key: str, text: str, budget: int) -> dict | None:
    low, high = 0, min(len(text), budget)
    while low < high:
        middle = (low + high + 1) // 2
        if len(_json({**fields, key: text[:middle]})) <= budget:
            low = middle
        else:
            high = middle - 1
    return {**fields, key: text[:low]} if low else None


def _failed(result: object) -> bool:
    return (not isinstance(result, dict) or bool(result.get("error"))
            or result.get("isError") is True or result.get("refused") is True
            or result.get("ok") is False or result.get("success") is False)


def is_public_web_producer(func: object, kind: str) -> bool:
    return isinstance(func, FunctionType) and _producers.get(func) == kind


def public_result_links(func: object, kind: str, result: object) -> list[str]:
    """Return exact URLs from a successful built-in lookup, before any spill."""
    if not is_public_web_producer(func, kind) or _failed(result):
        return []
    if kind == "fetch":
        detail = result.get("detail_pages")
        if not isinstance(detail, list):
            return []
        return [hit["url"] for hit in detail[:6] if isinstance(hit, dict) and _public_url(hit.get("url"))]
    if kind != "search":
        return []
    searches = result.get("searches")
    pages = searches[:8] if isinstance(searches, list) else [result]
    links = [hit["url"] for page in pages if not _failed(page) and isinstance(page.get("results"), list)
             for hit in page["results"][:10]
             if isinstance(hit, dict) and _public_url(hit.get("url"))]
    return list(dict.fromkeys(links))


def _search_preview(result: dict, budget: int) -> str:
    searches = result.get("searches")
    batch = isinstance(searches, list)
    candidates: list[tuple[dict, str, str]] = []
    for index, search in enumerate(searches[:8] if batch else [result], start=1):
        if _failed(search) or not isinstance(search.get("results"), list):
            continue
        for hit in search["results"][:10]:
            if not isinstance(hit, dict) or not _public_url(hit.get("url")):
                continue
            title = hit.get("title")
            if not isinstance(title, str) or not title.strip() or detect_secret_leak(title):
                continue
            candidates.append(({"query_index": index} if batch else {}, title, hit["url"]))
            if batch or len(candidates) == 4:
                break

    rows: list[dict] = []
    remaining = budget - 2  # array delimiters
    for index, (fields, title, url) in enumerate(candidates):
        share = remaining // (len(candidates) - index) - 1  # leave room for a comma
        linked = {**fields, "url": url}
        if len(_json(linked)) <= share:
            row = _fits_text(linked, "title", title, share) or linked
        else:
            row = _fits_text(fields, "title", title, share)
        if row is not None:
            rows.append(row)
            remaining -= len(_json(row)) + 1
    return _json(rows) if rows else ""


def _fetch_preview(result: dict, budget: int) -> str:
    from .decision_sources import source_read

    # The direct guarded fetch has a checked redirect destination. Browser fallback
    # and error metadata stay on the existing retrieval path.
    if result.get("via") or result.get("b7_error"):
        return ""
    source = source_read("preview", result)
    if source is None or not _public_url(source.url) or detect_secret_leak(source.text):
        return ""
    row = _fits_text({"url": source.url}, "text", source.text, budget)
    return _json(row) if row is not None else ""


def public_web_result_preview(func: object, result: object, max_chars: int) -> str:
    if not isinstance(func, FunctionType) or max_chars <= 0 or _failed(result):
        return ""
    kind = _producers.get(func)
    if kind == "search":
        header, pack = _SEARCH_HEADER, _search_preview
    elif kind == "fetch":
        header, pack = _FETCH_HEADER, _fetch_preview
    else:
        return ""
    payload = pack(result, max_chars - len(header)) if max_chars > len(header) else ""
    return header + payload if payload else ""
