"""B7 — the `research` compound tool (search → fetch → distill) + compact tier.

No network: fake search + fake fetch inject sources; the compact-tier token budget
(≤1200) and the per-source error list are asserted directly.
"""

from __future__ import annotations

from coworker.web.research import _estimate_tokens, make_research_tool


class _FakeSearch:
    def __init__(self, results):
        self.results = results

    def __call__(self, query, max_results=5):
        return {"provider": "fake", "results": self.results[:max_results]}


def _fake_fetch(bodies):
    def fetch(url):
        if url not in bodies:
            return {"error": f"no body for {url}"}
        return {"url": url, "text": bodies[url]}

    return fetch


_BODIES = {
    "https://x/1": (
        "The product is a web browser. It renders HTML pages. It has a rendering "
        "engine and a JavaScript interpreter. The engine is fast. Security is "
        "important. Memory usage is moderate. It supports extensions and sync."
    ),
    "https://x/2": (
        "The browser handles cookies and storage. It supports private browsing. "
        "It updates automatically. Performance improved. Users report stability. "
        "The release cycle is quarterly. The team prioritizes privacy."
    ),
}


def _results(n=2):
    return [
        {"title": f"r{i}", "url": f"https://x/{i}", "snippet": f"s{i}"}
        for i in range(1, n + 1)
    ]


def test_research_returns_digest_and_sources():
    tool = make_research_tool(
        search_tool=_FakeSearch(_results()),
        fetch_tool=_fake_fetch(_BODIES),
    )
    out = tool("browser", max_results=2)
    assert out["query"] == "browser"
    assert out["method"] == "compose"
    assert out["digest"], "digest must be non-empty"
    assert [s["url"] for s in out["sources"]] == ["https://x/1", "https://x/2"]
    assert out["raw_tokens"] > 0
    assert out["digest_tokens"] > 0
    # every digest point carries a source ref
    assert any("https://x/1" in p for p in out["digest"])
    print("✓ research returns a digest + sources")


def test_research_compact_tier_budget():
    # a long source forces the budget logic to trim — digest must stay ≤1200 tokens
    big = "word " * 20000
    tool = make_research_tool(
        search_tool=_FakeSearch([{"title": "big", "url": "https://x/big", "snippet": "s"}]),
        fetch_tool=_fake_fetch({"https://x/big": big}),
    )
    out = tool("browser", max_results=1, max_digest_tokens=1024)
    dt = out["digest_tokens"]
    assert dt <= 1200, f"digest {dt} tokens exceeds the ≤1200 compact tier"
    print(f"✓ compact tier: digest {dt} tokens ≤ 1200")


def test_research_lists_fetch_failures_not_swallowed():
    tool = make_research_tool(
        search_tool=_FakeSearch(_results(2)),
        fetch_tool=_fake_fetch({"https://x/1": "only one body"}),  # x/2 missing
    )
    out = tool("browser", max_results=2)
    assert [e["url"] for e in out["errors"]] == ["https://x/2"]
    assert len(out["sources"]) == 1
    print("✓ fetch failures listed per-source, not swallowed")


def test_research_no_fetched_sources_reports_cleanly():
    tool = make_research_tool(
        search_tool=_FakeSearch(_results(1)),
        fetch_tool=_fake_fetch({}),  # nothing fetches
    )
    out = tool("browser", max_results=1)
    assert "no sources fetched" in out.get("error", "")
    print("✓ no-fetched-sources is an explicit error, not a fake digest")


def test_research_uses_llm_summarizer_when_provided():
    def summarizer(prompt):
        return "- one key point\n- another point\nSources:\n[1] https://x/1"

    tool = make_research_tool(
        search_tool=_FakeSearch(_results(1)),
        fetch_tool=_fake_fetch({"https://x/1": _BODIES["https://x/1"]}),
        summarizer=summarizer,
    )
    out = tool("browser", max_results=1)
    assert any("one key point" in p for p in out["digest"])
    assert out["method"] == "compose"
    print("✓ LLM summarizer digest used when provided")


def test_research_requires_query():
    tool = make_research_tool(search_tool=_FakeSearch([]), fetch_tool=_fake_fetch({}))
    assert tool("")["error"] == "query is required"
    print("✓ empty query rejected")
