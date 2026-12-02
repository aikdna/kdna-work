"""B7 research-pipeline e2e fixture — a fixed query → fixed result set.

The deterministic stand-in for the live web layer: the search leg returns this
exact result set (and refuses anything else), the fetch leg is served by a
stubbed httpx transport (nothing leaves the machine). Content covers every data
shape the pipeline assertions consume: two fetchable HTML sources (with
script/style noise the text extractor must skip) and one source that fails to
fetch (the per-source error list must surface it, not swallow it).

Hostnames use the reserved `.example` TLD (RFC 2606); the resolved literal is
never connected to — the transport answers before any socket is opened.
"""

from __future__ import annotations

import socket
from typing import Any

from coworker.web.providers import SearchResult, WebSearchProvider

QUERY = "Playwright connect_over_cdp browser automation"

# Public-looking literal the fail-closed resolver pins fixture hostnames to.
# Nothing ever connects to it — the stub transport intercepts every request.
RESOLVED_IP = "93.184.216.34"

_HOST = "b7-fixture.example"

_PAGE_1 = """<!DOCTYPE html>
<html><head><title>Connect over CDP</title>
<style>.nav { display: none; }</style>
<script>window.telemetry = "must never reach the digest";</script>
</head><body>
<nav>ignored chrome</nav>
<h1>Connect over CDP</h1>
<p>Playwright connects to an existing browser over the Chrome DevTools Protocol
with connect_over_cdp.</p>
<p>The endpoint URL comes from the browser's remote debugging port.</p>
<p>After connecting, every Playwright call rides the same CDP session.</p>
<p>This sentence exists so the extractor has a fourth sentence to cut from.</p>
<script>fetch("/telemetry");</script>
</body></html>"""

_PAGE_2 = """<!DOCTYPE html>
<html><head><title>Browser automation</title>
<script>var a = 1;</script>
</head><body>
<h1>Browser automation</h1>
<p>Browser automation drives a real engine instead of guessing at markup.</p>
<p>Pages render the same way a user's browser renders them.</p>
<p>The guarded fetch strips scripts and styles before distillation.</p>
</body></html>"""

# Fixed result set: 2 fetchable sources + 1 that must fail (HTTP 500) so the
# pipeline's per-source error shape is exercised, not assumed.
RESULTS = [
    {
        "title": "Connect over CDP — fixture",
        "url": f"https://{_HOST}/docs/connect-over-cdp",
        "snippet": "Playwright connect_over_cdp attaches to an existing browser.",
    },
    {
        "title": "Browser automation — fixture",
        "url": f"https://{_HOST}/docs/browser-automation",
        "snippet": "Deterministic pages for the research pipeline e2e.",
    },
    {
        "title": "Unreachable — fixture",
        "url": f"https://{_HOST}/docs/unreachable",
        "snippet": "This source fails to fetch and must land in the error list.",
    },
]

# Logical URL → (status, content_type, body bytes) served by the stub transport.
PAGES: dict[str, tuple[int, str, bytes]] = {
    RESULTS[0]["url"]: (200, "text/html; charset=utf-8", _PAGE_1.encode()),
    RESULTS[1]["url"]: (200, "text/html; charset=utf-8", _PAGE_2.encode()),
    RESULTS[2]["url"]: (500, "text/plain; charset=utf-8", b"fixture outage"),
}


def page_for(host: str, path: str) -> tuple[int, str, bytes] | None:
    """Lookup by logical host + path (the pinned URL keeps both)."""
    return PAGES.get(f"https://{host}{path}")


def fixture_resolve(host: str, port: int, *_args: Any, **_kw: Any):
    """Fail-closed getaddrinfo stand-in: only fixture hostnames resolve.

    Guard._vet calls socket.getaddrinfo(host, port, proto=IPPROTO_TCP); anything
    that is not a fixture hostname raises instead of touching real DNS, so an
    unexpected fetch breaks the e2e loudly rather than leaving the machine.
    """
    if host != _HOST:
        raise OSError(f"b7 fixture: refusing to resolve non-fixture host {host!r}")
    return [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (RESOLVED_IP, port))
    ]


class FixtureSearchProvider(WebSearchProvider):
    """The fixed query → fixed result set. Anything else is an e2e bug."""

    name = "b7-fixture"
    requires_key = False

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        if query != QUERY:
            raise ValueError(
                f"b7 fixture: unexpected query {query!r} (fixture serves only {QUERY!r})"
            )
        return [SearchResult(**r) for r in RESULTS[:max_results]]
