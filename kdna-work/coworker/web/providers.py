"""Web search providers — Exa + keyless CN/global defaults + pluggable third-party services.

Keyless / auto providers:
- ``auto`` (:class:`AutoFallbackProvider`): when ``EXA_API_KEY`` (or a configured Exa
  secret) is present, prioritizes :class:`ExaProvider` first; otherwise (or on fallback)
  uses language-aware routing with 8s single-source timeout (CJK → Bing → DuckDuckGo;
  non-CJK → DuckDuckGo → Bing) followed by public keyless fallbacks
  (:class:`DuckDuckGoLiteProvider`, :class:`WikipediaProvider`), with transparent
  ``provider`` / ``fallback_errors`` reporting.
- ``bing`` (:class:`BingHtmlProvider`): pure ``httpx`` HTML search over ``cn.bing.com`` /
  ``www.bing.com`` (``trust_env=True``). Anti-bot / CAPTCHA / challenge pages fail closed
  immediately and are never bypassed.
- ``duckduckgo`` (:class:`DuckDuckGoProvider`): keyless search via ``ddgs`` (respects
  system / environment HTTP(S) proxies).
- ``ddg_lite`` (:class:`DuckDuckGoLiteProvider`): pure ``httpx`` HTML fallback over
  ``lite.duckduckgo.com`` (anti-bot / CAPTCHA fail-closed).
- ``wikipedia`` (:class:`WikipediaProvider`): public keyless MediaWiki Search JSON API
  fallback (``zh.wikipedia.org`` for CJK, ``en.wikipedia.org`` otherwise).

Keyed providers: ``exa``, ``tavily``, and ``brave`` (configured via SecretStore / env).
All providers return a uniform ``list[SearchResult]``; heavy client libs are lazy-imported.
"""

from __future__ import annotations

import base64
import html as _html
import os
import re
import threading
import urllib.request
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from hashlib import sha256
from html.parser import HTMLParser
from time import monotonic
from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qs, quote, unquote, urlsplit

_TIMEOUT = 20.0
_SINGLE_SOURCE_TIMEOUT = 8.0
_SEARCH_COOLDOWN_SECONDS = 45.0
_UNSET = object()

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

_BING_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

_WIKI_USER_AGENT = "coworker/0.1 (+desktop; https://aikdna.com)"

#: Anti-bot / CAPTCHA / challenge page signals — any match triggers immediate fail-closed refusal.
_ANTIBOT_URL_MARKERS = (
    "/turing/",
    "bncaptcha",
    "captcha",
    "challenge",
    "/sorry/",
    "cdn-cgi/challenge",
)

_ANTIBOT_HTML_MARKERS = (
    "g-recaptcha",
    "h-captcha",
    "hcaptcha",
    "cf-turnstile",
    "turnstile",
    "cdn-cgi/challenge",
    "challenge-platform",
    "challenge-form",
    "bing.com/turing",
    "bncaptcha",
    "anomaly-modal",
    "cc=botnet",
    "bots use duckduckgo too",
    "select all squares containing",
    "solve the captcha",
    "verify you are human",
    "are you a robot",
    "unusual traffic",
    "automated requests",
    "please verify that you are human",
    "人机验证",
    "安全验证",
    "请完成验证",
    "行为验证",
    "请输入验证码",
)

_ANTIBOT_TITLE_RE = re.compile(
    r"<title[^>]*>[^<]*(just a moment|attention required|access denied|robot check|"
    r"captcha|verify you are human|安全验证|人机验证)[^<]*</title>",
    re.IGNORECASE,
)

_CAPTCHA_FORM_RE = re.compile(r"<form[^>]+captcha", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _resolve_proxy_url(
    url: str = "https://duckduckgo.com/", *, for_ddgs: bool = False
) -> Optional[str]:
    """Return an active HTTP(S)/SOCKS proxy URL from env or OS proxy settings, or None."""
    if for_ddgs:
        ddgs_proxy = str(os.environ.get("DDGS_PROXY") or "").strip()
        if ddgs_proxy:
            return ddgs_proxy
    parts = urlsplit(url)
    scheme = (parts.scheme or "https").lower()
    host = (parts.hostname or "").strip().rstrip(".")
    try:
        if host and urllib.request.proxy_bypass(host):
            return None
        proxies = urllib.request.getproxies() or {}
    except Exception:
        return None
    proxy = str(
        proxies.get(scheme) or proxies.get("all") or proxies.get("http") or ""
    ).strip()
    return proxy or None


class AntiBotBlockedError(RuntimeError):
    """Fail-closed error raised when a search endpoint serves a CAPTCHA/anti-bot challenge."""


class SearchFallbackError(RuntimeError):
    """Raised when every source in :class:`AutoFallbackProvider` failed."""

    def __init__(self, message: str, *, fallback_errors: list[dict[str, str]]) -> None:
        super().__init__(message)
        self.fallback_errors = list(fallback_errors)


def _cooldown_reason(exc: Exception) -> str:
    if isinstance(exc, AntiBotBlockedError):
        return "access challenge or rate limit"
    import httpx

    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "transport timeout"
    if isinstance(exc, (ConnectionError, httpx.NetworkError, httpx.ProxyError)):
        return "network failure"
    if type(exc).__module__ == "ddgs.exceptions":
        from ddgs.exceptions import RatelimitException, TimeoutException

        if isinstance(exc, TimeoutException):
            return "transport timeout"
        if isinstance(exc, RatelimitException):
            return "access challenge or rate limit"
    return ""


class _SearchCooldown:
    """Short-lived availability for one automatic search tool configuration."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._outcomes: dict[tuple[str, bool], tuple[float, float, str]] = {}

    def reason(self, route: tuple[str, bool], started: float) -> str:
        with self._lock:
            _previous_start, until, reason = self._outcomes.get(route, (0.0, 0.0, ""))
        return reason if started < until else ""

    def observe(self, route: tuple[str, bool], started: float, reason: str = "") -> None:
        until = monotonic() + _SEARCH_COOLDOWN_SECONDS if reason else 0.0
        with self._lock:
            previous = self._outcomes.get(route)
            if previous is None or started >= previous[0]:
                self._outcomes[route] = (started, until, reason)


def is_cjk_query(query: str) -> bool:
    """Return True when ``query`` contains Chinese / CJK ideographs."""
    return bool(_CJK_RE.search(query or ""))


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str

    def to_dict(self) -> dict:
        return {"title": self.title, "url": self.url, "snippet": self.snippet}


class WebSearchProvider(ABC):
    name: str = "base"
    requires_key: bool = False

    @abstractmethod
    def search(self, query: str, max_results: int = 5) -> list[SearchResult]: ...


class DuckDuckGoProvider(WebSearchProvider):
    """Keyless default via the `ddgs` library (respects env & OS proxy settings)."""

    name = "duckduckgo"
    requires_key = False

    def __init__(
        self,
        *,
        timeout: float = _SINGLE_SOURCE_TIMEOUT,
        proxy: Optional[str] = None,
    ) -> None:
        self.timeout = float(timeout)
        self._proxy = str(proxy or "").strip() or None

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        from ddgs import DDGS

        proxy = self._proxy or _resolve_proxy_url(
            "https://duckduckgo.com/", for_ddgs=True
        )
        kwargs: dict[str, Any] = {}
        if proxy:
            kwargs["proxy"] = proxy
        if self.timeout > 0:
            kwargs["timeout"] = max(1, int(round(self.timeout)))
        try:
            client = DDGS(**kwargs) if kwargs else DDGS()
        except TypeError:
            client = DDGS()
        rows = client.text(query, max_results=max_results) or []
        return [
            SearchResult(
                title=r.get("title", ""),
                url=r.get("href", "") or r.get("url", ""),
                snippet=r.get("body", "") or r.get("snippet", ""),
            )
            for r in rows
        ]


def _detect_antibot(
    status_code: int,
    final_url: str,
    body: str,
    *,
    result_marker: str = "b_algo",
) -> Optional[str]:
    """Return a refusal reason if the response is an anti-bot/CAPTCHA challenge, else None."""
    if status_code in (403, 429):
        return f"anti-bot/rate-limit HTTP {status_code}"
    url_low = str(final_url or "").lower()
    for marker in _ANTIBOT_URL_MARKERS:
        if marker in url_low:
            return f"anti-bot/challenge redirect ({marker})"
    low = str(body or "").lower()
    for marker in _ANTIBOT_HTML_MARKERS:
        if marker in low:
            return f"anti-bot/CAPTCHA challenge marker ({marker})"
    if _CAPTCHA_FORM_RE.search(body or ""):
        return "anti-bot CAPTCHA form detected"
    has_results = bool(result_marker and result_marker in low)
    if status_code == 503 and not has_results:
        return "anti-bot/service challenge HTTP 503"
    if _ANTIBOT_TITLE_RE.search(body or "") and not has_results:
        return "anti-bot challenge title detected"
    return None


def _normalize_bing_href(href: str) -> str:
    """Resolve Bing's standard ``/ck/a?...&u=a1<b64>`` tracking URL to its real destination."""
    raw = _html.unescape(str(href or "")).strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    host = (parts.hostname or "").lower()
    if host.endswith("bing.com") and parts.path.startswith("/ck/a"):
        qs = parse_qs(parts.query)
        u_vals = qs.get("u") or []
        if u_vals:
            encoded = u_vals[0]
            if encoded.startswith("a1") and len(encoded) > 2:
                payload = encoded[2:]
                pad = "=" * (-len(payload) % 4)
                try:
                    decoded = base64.urlsafe_b64decode(payload + pad).decode(
                        "utf-8", errors="strict"
                    )
                    if decoded.lower().startswith(("http://", "https://")):
                        return decoded
                except Exception:
                    pass
    return raw


def _detect_bing_antibot(status_code: int, final_url: str, body: str) -> Optional[str]:
    """Return a refusal reason if the response is an anti-bot/CAPTCHA challenge, else None."""
    return _detect_antibot(status_code, final_url, body, result_marker="b_algo")


class _BingAlgoParser(HTMLParser):
    """Lightweight stdlib HTML parser extracting ``<li class="b_algo">`` search results."""

    def __init__(self, max_results: int) -> None:
        super().__init__(convert_charrefs=True)
        self._max = max(1, int(max_results))
        self.results: list[SearchResult] = []
        self._in_algo = False
        self._algo_depth = 0
        self._in_h2 = False
        self._in_link = False
        self._in_snippet = False
        self._snippet_depth = 0
        self._cur_url = ""
        self._cur_title: list[str] = []
        self._cur_snippet: list[str] = []

    @staticmethod
    def _classes(attrs: list[tuple[str, Optional[str]]]) -> set[str]:
        for k, v in attrs:
            if k == "class" and v:
                return set(v.split())
        return set()

    @staticmethod
    def _attr(attrs: list[tuple[str, Optional[str]]], name: str) -> str:
        for k, v in attrs:
            if k == name and v is not None:
                return v
        return ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if len(self.results) >= self._max:
            return
        classes = self._classes(attrs)
        if not self._in_algo:
            if tag == "li" and "b_algo" in classes:
                self._in_algo = True
                self._algo_depth = 1
                self._in_h2 = False
                self._in_link = False
                self._in_snippet = False
                self._snippet_depth = 0
                self._cur_url = ""
                self._cur_title = []
                self._cur_snippet = []
            return

        if tag == "li":
            self._algo_depth += 1

        if tag == "h2":
            self._in_h2 = True
        elif tag == "a" and self._in_h2 and not self._cur_url:
            href = self._attr(attrs, "href")
            normalized = _normalize_bing_href(href)
            if normalized:
                self._cur_url = normalized
                self._in_link = True
        elif (
            not self._in_snippet
            and not self._cur_snippet
            and (
                tag == "p"
                or ("b_snippet" in classes)
                or any(c.startswith("b_lineclamp") for c in classes)
            )
        ):
            self._in_snippet = True
            self._snippet_depth = 1
        elif self._in_snippet and tag in ("p", "div", "span"):
            self._snippet_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if not self._in_algo:
            return
        if tag == "a" and self._in_link:
            self._in_link = False
        elif tag == "h2" and self._in_h2:
            self._in_h2 = False
        elif self._in_snippet and tag in ("p", "div", "span"):
            self._snippet_depth -= 1
            if self._snippet_depth <= 0:
                self._in_snippet = False
                self._snippet_depth = 0
        elif tag == "li":
            self._algo_depth -= 1
            if self._algo_depth <= 0:
                title = re.sub(r"\s+", " ", "".join(self._cur_title)).strip()
                snippet = re.sub(r"\s+", " ", "".join(self._cur_snippet)).strip()
                if title and self._cur_url and len(self.results) < self._max:
                    self.results.append(
                        SearchResult(title=title, url=self._cur_url, snippet=snippet)
                    )
                self._in_algo = False
                self._algo_depth = 0

    def handle_data(self, data: str) -> None:
        if not self._in_algo:
            return
        if self._in_link:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)


def parse_bing_html(body: str, max_results: int = 5) -> list[SearchResult]:
    """Parse Bing SERP HTML into ``SearchResult`` rows using stdlib ``HTMLParser``."""
    parser = _BingAlgoParser(max_results=max_results)
    parser.feed(body or "")
    parser.close()
    return parser.results[:max_results]


class BingHtmlProvider(WebSearchProvider):
    """Pure ``httpx`` keyless Bing HTML search (``cn.bing.com`` for CJK, ``www.bing.com`` otherwise).

    Encountering an anti-bot / CAPTCHA / verification challenge raises
    :class:`AntiBotBlockedError` immediately (fail-closed — never attempts bypass).
    """

    name = "bing"
    requires_key = False

    def __init__(
        self,
        *,
        timeout: float = _SINGLE_SOURCE_TIMEOUT,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.timeout = float(timeout)
        self._http_get = http_get

    @staticmethod
    def endpoint_for_query(query: str) -> str:
        return (
            "https://cn.bing.com/search"
            if is_cjk_query(query)
            else "https://www.bing.com/search"
        )

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        import httpx

        q = str(query or "").strip()
        if not q:
            return []
        cjk = is_cjk_query(q)
        url = self.endpoint_for_query(q)
        headers = {
            "User-Agent": _BING_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5" if cjk else "en-US,en;q=0.9",
        }
        params: dict[str, Any] = {"q": q, "count": str(max(1, min(int(max_results or 5), 10)))}
        if self._http_get is not None:
            resp = self._http_get(
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
                follow_redirects=True,
            )
        else:
            with httpx.Client(
                timeout=self.timeout,
                follow_redirects=True,
                trust_env=True,
            ) as client:
                resp = client.get(url, params=params, headers=headers)
        status = int(getattr(resp, "status_code", 0) or 0)
        final_url = str(getattr(resp, "url", url))
        body = str(getattr(resp, "text", "") or "")

        # Anti-bot / CAPTCHA fail-closed check BEFORE any parsing.
        blocked_reason = _detect_bing_antibot(status, final_url, body)
        if blocked_reason:
            raise AntiBotBlockedError(
                f"Bing search blocked by {blocked_reason} (fail-closed; challenge not bypassed)"
            )
        if status >= 400:
            raise RuntimeError(f"Bing search returned HTTP {status}")
        return parse_bing_html(body, max_results=max_results)


def _normalize_ddg_lite_href(href: str) -> str:
    """Resolve DuckDuckGo Lite redirect URLs (``/l/?uddg=...``) to their real http(s) URL."""
    raw = _html.unescape(str(href or "")).strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    parts = urlsplit(raw)
    if parts.path.startswith("/l/") or "uddg=" in parts.query:
        qs = parse_qs(parts.query)
        uddg = (qs.get("uddg") or [""])[0]
        if uddg:
            decoded = unquote(uddg).strip()
            if decoded.lower().startswith(("http://", "https://")):
                return decoded
    if parts.scheme.lower() in ("http", "https"):
        return raw
    return ""


class _DdgLiteParser(HTMLParser):
    """Lightweight stdlib HTML parser for ``lite.duckduckgo.com/lite/`` results."""

    def __init__(self, max_results: int) -> None:
        super().__init__(convert_charrefs=True)
        self._max = max(1, int(max_results))
        self.results: list[SearchResult] = []
        self._in_link = False
        self._cur_url = ""
        self._cur_title: list[str] = []
        self._in_snippet = False
        self._cur_snippet: list[str] = []

    @staticmethod
    def _classes(attrs: list[tuple[str, Optional[str]]]) -> set[str]:
        for k, v in attrs:
            if k == "class" and v:
                return set(v.split())
        return set()

    @staticmethod
    def _attr(attrs: list[tuple[str, Optional[str]]], name: str) -> str:
        for k, v in attrs:
            if k == name and v is not None:
                return v
        return ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        classes = self._classes(attrs)
        if tag == "a" and "result-link" in classes and len(self.results) < self._max:
            href = _normalize_ddg_lite_href(self._attr(attrs, "href"))
            if href:
                self._in_link = True
                self._cur_url = href
                self._cur_title = []
        elif tag == "td" and "result-snippet" in classes and self.results:
            self._in_snippet = True
            self._cur_snippet = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            self._in_link = False
            title = re.sub(r"\s+", " ", "".join(self._cur_title)).strip()
            if title and self._cur_url and len(self.results) < self._max:
                self.results.append(
                    SearchResult(title=title, url=self._cur_url, snippet="")
                )
            self._cur_url = ""
            self._cur_title = []
        elif tag == "td" and self._in_snippet:
            self._in_snippet = False
            snippet = re.sub(r"\s+", " ", "".join(self._cur_snippet)).strip()
            if snippet and self.results and not self.results[-1].snippet:
                self.results[-1].snippet = snippet
            self._cur_snippet = []

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)


def parse_ddg_lite_html(body: str, max_results: int = 5) -> list[SearchResult]:
    """Parse DuckDuckGo Lite HTML into ``SearchResult`` rows using stdlib ``HTMLParser``."""
    parser = _DdgLiteParser(max_results=max_results)
    parser.feed(body or "")
    parser.close()
    return parser.results[:max_results]


class DuckDuckGoLiteProvider(WebSearchProvider):
    """Pure ``httpx`` keyless DuckDuckGo Lite HTML search fallback.

    Respects system/environment proxies (``trust_env=True``). Anti-bot / CAPTCHA /
    challenge pages fail closed immediately via :class:`AntiBotBlockedError`.
    """

    name = "ddg_lite"
    requires_key = False

    def __init__(
        self,
        *,
        timeout: float = _SINGLE_SOURCE_TIMEOUT,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.timeout = float(timeout)
        self._http_get = http_get

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        import httpx

        q = str(query or "").strip()
        if not q:
            return []
        url = "https://lite.duckduckgo.com/lite/"
        headers = {
            "User-Agent": _BING_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5" if is_cjk_query(q) else "en-US,en;q=0.9",
        }
        params = {"q": q}
        if self._http_get is not None:
            resp = self._http_get(
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
                follow_redirects=True,
            )
        else:
            with httpx.Client(
                timeout=self.timeout,
                follow_redirects=True,
                trust_env=True,
            ) as client:
                resp = client.get(url, params=params, headers=headers)
        status = int(getattr(resp, "status_code", 0) or 0)
        final_url = str(getattr(resp, "url", url))
        body = str(getattr(resp, "text", "") or "")

        blocked_reason = _detect_antibot(
            status, final_url, body, result_marker="result-link"
        )
        if blocked_reason:
            raise AntiBotBlockedError(
                f"DuckDuckGo Lite blocked by {blocked_reason} (fail-closed; challenge not bypassed)"
            )
        if status == 202 and "result-link" not in body.lower():
            raise AntiBotBlockedError(
                "DuckDuckGo Lite returned HTTP 202 anti-bot challenge (fail-closed)"
            )
        if status >= 400:
            raise RuntimeError(f"DuckDuckGo Lite returned HTTP {status}")
        return parse_ddg_lite_html(body, max_results=max_results)


class WikipediaProvider(WebSearchProvider):
    """Public keyless MediaWiki Search JSON API fallback (``zh`` for CJK, ``en`` otherwise)."""

    name = "wikipedia"
    requires_key = False

    def __init__(
        self,
        *,
        timeout: float = _SINGLE_SOURCE_TIMEOUT,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.timeout = float(timeout)
        self._http_get = http_get

    @staticmethod
    def endpoint_for_query(query: str) -> tuple[str, str]:
        lang = "zh" if is_cjk_query(query) else "en"
        return lang, f"https://{lang}.wikipedia.org/w/api.php"

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        import httpx

        q = str(query or "").strip()
        if not q:
            return []
        lang, url = self.endpoint_for_query(q)
        n = max(1, min(int(max_results or 5), 10))
        headers = {
            "User-Agent": _WIKI_USER_AGENT,
            "Accept": "application/json",
        }
        params = {
            "action": "query",
            "list": "search",
            "srsearch": q,
            "srlimit": str(n),
            "format": "json",
            "utf8": "1",
        }
        if self._http_get is not None:
            resp = self._http_get(
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
                follow_redirects=True,
            )
        else:
            with httpx.Client(
                timeout=self.timeout,
                follow_redirects=True,
                trust_env=True,
            ) as client:
                resp = client.get(url, params=params, headers=headers)
        status = int(getattr(resp, "status_code", 0) or 0)
        if status in (403, 429):
            raise AntiBotBlockedError(f"Wikipedia search blocked (HTTP {status})")
        if status >= 400:
            raise RuntimeError(f"Wikipedia search returned HTTP {status}")
        data = resp.json() if callable(getattr(resp, "json", None)) else {}
        rows = ((data or {}).get("query") or {}).get("search") or []
        out: list[SearchResult] = []
        for row in rows[:n]:
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            raw_snippet = _html.unescape(_HTML_TAG_RE.sub("", str(row.get("snippet") or "")))
            snippet = re.sub(r"\s+", " ", raw_snippet).strip()
            page_url = f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
            out.append(SearchResult(title=title, url=page_url, snippet=snippet))
        return out


_KEY_ENV_VARS: tuple[str, ...] = ("EXA_API_KEY", "TAVILY_API_KEY", "BRAVE_API_KEY")


def _is_valid_api_key(key: str) -> bool:
    """Return True iff ``key`` is non-empty printable visible ASCII (0x21..0x7E)."""
    return bool(key) and all(0x21 <= ord(ch) <= 0x7E for ch in key)


def _validate_api_key(provider_name: str, api_key: Any) -> str:
    """Validate an API key for HTTP header/payload safety; fail closed with fixed wording."""
    if not isinstance(api_key, str):
        raise ValueError(f"web search provider '{provider_name}' needs an API key")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in api_key):
        raise ValueError(
            f"web search provider '{provider_name}' API key contains invalid characters"
        )
    cleaned = api_key.strip(" ")
    if not cleaned:
        raise ValueError(f"web search provider '{provider_name}' needs an API key")
    if not _is_valid_api_key(cleaned):
        raise ValueError(
            f"web search provider '{provider_name}' API key must contain only visible ASCII characters"
        )
    return cleaned


def _scrub_secret_text(text: str, secrets: Iterable[Any]) -> str:
    """Defense-in-depth scrubbing so raw API keys can never appear in error strings."""
    cleaned = str(text or "")
    if not cleaned:
        return cleaned
    for raw in secrets:
        if not isinstance(raw, str) or not raw:
            continue
        candidates = [raw]
        stripped = raw.strip()
        if stripped and stripped != raw:
            candidates.append(stripped)
        escaped = repr(raw)[1:-1]
        if escaped and escaped not in candidates:
            candidates.append(escaped)
        for line in raw.splitlines():
            part = line.strip()
            if len(part) >= 6 and part not in candidates:
                candidates.append(part)
        for cand in sorted(candidates, key=len, reverse=True):
            if cand and cand in cleaned:
                cleaned = cleaned.replace(cand, "[REDACTED]")
    return cleaned


class _InvalidKeyProvider(WebSearchProvider):
    """Fail-closed placeholder used by AutoFallbackProvider when an optional key is malformed."""

    requires_key = True

    def __init__(self, name: str, error_message: str) -> None:
        self.name = name
        self._error_message = error_message

    def __repr__(self) -> str:
        return f"_InvalidKeyProvider(name={self.name!r})"

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        raise ValueError(self._error_message)


class ExaProvider(WebSearchProvider):
    """Exa Search API provider (``https://api.exa.ai/search``).

    Reads ``api_key`` supplied by caller/env/SecretStore and NEVER logs, formats, or
    echoes the key or raw provider error bodies.
    """

    name = "exa"
    requires_key = True

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = _TIMEOUT,
        http_post: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.api_key = _validate_api_key(self.name, api_key)
        self.timeout = float(timeout)
        self._http_post = http_post

    def __repr__(self) -> str:
        return f"ExaProvider(timeout={self.timeout!r})"

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        import httpx

        q = str(query or "").strip()
        if not q:
            return []
        api_key = _validate_api_key(self.name, self.api_key)
        n = max(1, min(int(max_results or 5), 10))
        url = "https://api.exa.ai/search"
        headers = {
            "x-api-key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload: dict[str, Any] = {
            "query": q,
            "numResults": n,
            "type": "auto",
            "contents": {"highlights": {"maxCharacters": 600}},
        }
        try:
            if self._http_post is not None:
                resp = self._http_post(
                    url, headers=headers, json=payload, timeout=self.timeout
                )
            else:
                with httpx.Client(timeout=self.timeout, trust_env=True) as client:
                    resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException:
            raise TimeoutError(
                f"Exa search timed out after {self.timeout:.1f}s"
            ) from None
        except Exception:
            raise RuntimeError("Exa search request failed") from None
        status = int(getattr(resp, "status_code", 0) or 0)
        if status == 429:
            raise AntiBotBlockedError("Exa search rate-limited (HTTP 429)")
        if status in (401, 403):
            raise RuntimeError(f"Exa search authentication/access refused (HTTP {status})")
        if status >= 400:
            raise RuntimeError(f"Exa search returned HTTP {status}")
        try:
            data = resp.json() if callable(getattr(resp, "json", None)) else {}
        except Exception:
            raise RuntimeError("Exa search returned invalid JSON response") from None
        if not isinstance(data, dict):
            raise RuntimeError("Exa search returned unexpected response format")
        out: list[SearchResult] = []
        for row in data.get("results") or []:
            if not isinstance(row, dict):
                continue
            row_url = str(row.get("url") or "").strip()
            if not row_url:
                continue
            title = str(row.get("title") or "").strip() or row_url
            highlights = row.get("highlights")
            snippet = ""
            if isinstance(highlights, list):
                joined = " ... ".join(
                    re.sub(r"\s+", " ", str(h or "")).strip()
                    for h in highlights
                    if str(h or "").strip()
                )
                snippet = joined[:600]
            if not snippet:
                raw_text = str(row.get("summary") or row.get("text") or "")
                snippet = re.sub(r"\s+", " ", raw_text).strip()[:600]
            out.append(SearchResult(title=title, url=row_url, snippet=snippet))
            if len(out) >= n:
                break
        return out


class AutoFallbackProvider(WebSearchProvider):
    """Adaptive search provider with Exa priority + keyless CN/global fallbacks.

    * When ``EXA_API_KEY`` is present (or an explicit ``exa`` provider is supplied),
      Exa runs first at highest priority.
    * Without Exa (or if Exa fails):
      - CJK queries: Bing (``cn.bing.com``) → DuckDuckGo → DuckDuckGo Lite → Wikipedia
      - Non-CJK queries: DuckDuckGo → Bing (``www.bing.com``) → DuckDuckGo Lite → Wikipedia
    * Per-source hard timeout: 8s by default (non-blocking executor shutdown on timeout)
    * Transparent metadata: reports winning ``provider`` and per-source ``fallback_errors``.
    """

    name = "auto"
    requires_key = False

    def __init__(
        self,
        *,
        exa: Any = _UNSET,
        bing: Optional[WebSearchProvider] = None,
        ddg: Optional[WebSearchProvider] = None,
        extras: Any = _UNSET,
        timeout: float = _SINGLE_SOURCE_TIMEOUT,
    ) -> None:
        self.timeout = float(timeout)
        explicit_core = (bing is not None) or (ddg is not None)
        if exa is _UNSET:
            if explicit_core:
                self._exa: Optional[WebSearchProvider] = None
            else:
                raw_exa_key = os.environ.get("EXA_API_KEY")
                if isinstance(raw_exa_key, str) and raw_exa_key.strip(" "):
                    try:
                        self._exa = ExaProvider(raw_exa_key, timeout=self.timeout)
                    except ValueError as exc:
                        self._exa = _InvalidKeyProvider("exa", str(exc))
                else:
                    self._exa = None
        else:
            self._exa = exa
        self._bing = bing or BingHtmlProvider(timeout=self.timeout)
        self._ddg = ddg or DuckDuckGoProvider(timeout=self.timeout)
        if extras is _UNSET:
            if explicit_core:
                self._extras: tuple[WebSearchProvider, ...] = ()
            else:
                self._extras = (
                    DuckDuckGoLiteProvider(timeout=self.timeout),
                    WikipediaProvider(timeout=self.timeout),
                )
        else:
            self._extras = tuple(extras or ())
        self._local = threading.local()

    def _cooldown_configuration(self) -> bytes:
        try:
            proxies = sorted(urllib.request.getproxies().items())
        except Exception:
            proxies = []
        configuration = (
            self.timeout, type(self._exa), getattr(self._exa, "api_key", None),
            getattr(self._ddg, "_proxy", None), os.environ.get("DDGS_PROXY"), proxies,
        )
        return sha256(repr(configuration).encode()).digest()

    def _order_for(self, query: str) -> list[WebSearchProvider]:
        order: list[WebSearchProvider] = []
        if self._exa is not None:
            order.append(self._exa)
        if is_cjk_query(query):
            order.extend([self._bing, self._ddg])
        else:
            order.extend([self._ddg, self._bing])
        order.extend(self._extras)
        return order

    def _run_with_timeout(
        self, provider: WebSearchProvider, query: str, max_results: int
    ) -> list[SearchResult]:
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="web-search-src")
        future = pool.submit(provider.search, query, max_results)
        try:
            return future.result(timeout=self.timeout)
        except FuturesTimeoutError as exc:
            future.cancel()
            raise TimeoutError(
                f"{provider.name} timed out after {self.timeout:.1f}s"
            ) from exc
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    @property
    def last_provider(self) -> str:
        return str(getattr(self._local, "last_provider", self.name))

    @property
    def last_fallback_errors(self) -> list[dict[str, str]]:
        return list(getattr(self._local, "last_fallback_errors", []))

    def search_with_meta(
        self, query: str, max_results: int = 5, *, cooldown: _SearchCooldown | None = None,
    ) -> tuple[list[SearchResult], dict[str, Any]]:
        order = self._order_for(query)
        fallback_errors: list[dict[str, str]] = []
        had_empty_success = False
        last_empty_provider = order[0].name

        for idx, prov in enumerate(order):
            route = (prov.name, is_cjk_query(query) if prov.name in {"bing", "wikipedia"} else False)
            started = monotonic()
            if cooldown and (reason := cooldown.reason(route, started)):
                fallback_errors.append({"provider": prov.name, "error": f"temporarily skipped after {reason}"})
                continue
            try:
                rows = self._run_with_timeout(prov, query, max_results)
            except Exception as exc:
                if cooldown and (reason := _cooldown_reason(exc)):
                    cooldown.observe(route, started, reason)
                secrets_to_scrub = [
                    getattr(prov, "api_key", None),
                    *(os.environ.get(var) for var in _KEY_ENV_VARS),
                ]
                safe_err = _scrub_secret_text(
                    f"{type(exc).__name__}: {exc}", secrets_to_scrub
                )
                fallback_errors.append({"provider": prov.name, "error": safe_err})
                continue
            if cooldown:
                cooldown.observe(route, started)
            if rows:
                self._local.last_provider = prov.name
                self._local.last_fallback_errors = list(fallback_errors)
                return rows, {
                    "provider": prov.name,
                    "requested_provider": self.name,
                    "fallback_used": bool(fallback_errors),
                    "fallback_errors": list(fallback_errors),
                }
            had_empty_success = True
            last_empty_provider = prov.name
            if idx < len(order) - 1:
                fallback_errors.append(
                    {"provider": prov.name, "error": "empty results"}
                )

        self._local.last_provider = last_empty_provider if had_empty_success else self.name
        self._local.last_fallback_errors = list(fallback_errors)
        if had_empty_success:
            return [], {
                "provider": last_empty_provider,
                "requested_provider": self.name,
                "fallback_used": bool(fallback_errors),
                "fallback_errors": list(fallback_errors),
            }
        summary = "; ".join(f"{e['provider']}: {e['error']}" for e in fallback_errors)
        raise SearchFallbackError(
            f"all search providers failed ({summary})",
            fallback_errors=fallback_errors,
        )

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        rows, _meta = self.search_with_meta(query, max_results=max_results)
        return rows


class TavilyProvider(WebSearchProvider):
    name = "tavily"
    requires_key = True

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = _TIMEOUT,
        http_post: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.api_key = _validate_api_key(self.name, api_key)
        self.timeout = float(timeout)
        self._http_post = http_post

    def __repr__(self) -> str:
        return "TavilyProvider()"

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        import httpx

        q = str(query or "").strip()
        if not q:
            return []
        api_key = _validate_api_key(self.name, self.api_key)
        url = "https://api.tavily.com/search"
        payload = {"api_key": api_key, "query": q, "max_results": max_results}
        try:
            if self._http_post is not None:
                resp = self._http_post(url, json=payload, timeout=self.timeout)
            else:
                with httpx.Client(timeout=self.timeout, trust_env=True) as client:
                    resp = client.post(url, json=payload)
        except httpx.TimeoutException:
            raise TimeoutError(
                f"Tavily search timed out after {self.timeout:.1f}s"
            ) from None
        except Exception:
            raise RuntimeError("Tavily search request failed") from None
        status = int(getattr(resp, "status_code", 0) or 0)
        if status == 429:
            raise AntiBotBlockedError("Tavily search rate-limited (HTTP 429)")
        if status in (401, 403):
            raise RuntimeError(f"Tavily search authentication/access refused (HTTP {status})")
        if status >= 400:
            raise RuntimeError(f"Tavily search returned HTTP {status}")
        try:
            data = resp.json() if callable(getattr(resp, "json", None)) else {}
        except Exception:
            raise RuntimeError("Tavily search returned invalid JSON response") from None
        if not isinstance(data, dict):
            raise RuntimeError("Tavily search returned unexpected response format")
        return [
            SearchResult(
                title=r.get("title", ""),
                url=r.get("url", ""),
                snippet=r.get("content", ""),
            )
            for r in (data.get("results") or [])
            if isinstance(r, dict)
        ]


class BraveProvider(WebSearchProvider):
    name = "brave"
    requires_key = True

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = _TIMEOUT,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.api_key = _validate_api_key(self.name, api_key)
        self.timeout = float(timeout)
        self._http_get = http_get

    def __repr__(self) -> str:
        return "BraveProvider()"

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        import httpx

        q = str(query or "").strip()
        if not q:
            return []
        api_key = _validate_api_key(self.name, self.api_key)
        url = "https://api.search.brave.com/res/v1/web/search"
        headers = {
            "X-Subscription-Token": api_key,
            "Accept": "application/json",
        }
        params = {"q": q, "count": max_results}
        try:
            if self._http_get is not None:
                resp = self._http_get(
                    url, headers=headers, params=params, timeout=self.timeout
                )
            else:
                with httpx.Client(timeout=self.timeout, trust_env=True) as client:
                    resp = client.get(url, headers=headers, params=params)
        except httpx.TimeoutException:
            raise TimeoutError(
                f"Brave search timed out after {self.timeout:.1f}s"
            ) from None
        except Exception:
            raise RuntimeError("Brave search request failed") from None
        status = int(getattr(resp, "status_code", 0) or 0)
        if status == 429:
            raise AntiBotBlockedError("Brave search rate-limited (HTTP 429)")
        if status in (401, 403):
            raise RuntimeError(f"Brave search authentication/access refused (HTTP {status})")
        if status >= 400:
            raise RuntimeError(f"Brave search returned HTTP {status}")
        try:
            data = resp.json() if callable(getattr(resp, "json", None)) else {}
        except Exception:
            raise RuntimeError("Brave search returned invalid JSON response") from None
        if not isinstance(data, dict):
            raise RuntimeError("Brave search returned unexpected response format")
        return [
            SearchResult(
                title=r.get("title", ""),
                url=r.get("url", ""),
                snippet=r.get("description", ""),
            )
            for r in ((data.get("web", {}) or {}).get("results") or [])
            if isinstance(r, dict)
        ]


_PROVIDERS: dict[str, type[WebSearchProvider]] = {
    "auto": AutoFallbackProvider,
    "exa": ExaProvider,
    "bing": BingHtmlProvider,
    "duckduckgo": DuckDuckGoProvider,
    "ddg_lite": DuckDuckGoLiteProvider,
    "wikipedia": WikipediaProvider,
    "tavily": TavilyProvider,
    "brave": BraveProvider,
}


def build_provider(name: str, api_key: Optional[str] = None) -> WebSearchProvider:
    key = (name or "").strip().lower()
    cls = _PROVIDERS.get(key, DuckDuckGoProvider)
    if key == "auto":
        if isinstance(api_key, str) and api_key.strip(" "):
            try:
                exa_prov: WebSearchProvider = ExaProvider(
                    api_key, timeout=_SINGLE_SOURCE_TIMEOUT
                )
            except ValueError as exc:
                exa_prov = _InvalidKeyProvider("exa", str(exc))
            return AutoFallbackProvider(exa=exa_prov)
        return AutoFallbackProvider()
    if cls.requires_key:
        if not api_key:
            raise ValueError(f"web search provider '{name}' needs an API key")
        return cls(api_key)  # type: ignore[call-arg]
    return cls()  # type: ignore[call-arg]


def get_search_provider(
    name: str = "auto", api_key: Optional[str] = None
) -> WebSearchProvider:
    """Resolve a search provider by name (``auto``, ``exa``, ``bing``, ``duckduckgo``, ``ddg_lite``, ``wikipedia``, ``tavily``, ``brave``)."""
    return build_provider(name, api_key=api_key)


def provider_names() -> list[str]:
    return list(_PROVIDERS)
