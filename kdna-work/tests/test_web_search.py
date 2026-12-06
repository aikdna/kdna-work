"""Tests for web search — provider abstraction, the tool, and config resolution.

No network: a FakeProvider is injected; third-party key handling and the REST config path
are exercised without hitting DuckDuckGo/Tavily/Brave.
"""

from __future__ import annotations

import pytest

from coworker.secrets import SecretStore
from coworker.web import (
    SearchResult,
    build_provider,
    make_web_search_tool,
    provider_names,
)
from coworker.web.providers import (
    AutoFallbackProvider,
    BraveProvider,
    DuckDuckGoProvider,
    TavilyProvider,
    WebSearchProvider,
)


class FakeProvider(WebSearchProvider):
    name = "fake"

    def __init__(self):
        self.calls = []

    def search(self, query, max_results=5):
        self.calls.append((query, max_results))
        return [
            SearchResult(title=f"r{i}", url=f"https://x/{i}", snippet="s")
            for i in range(max_results)
        ]


def test_tool_returns_results():
    fake = FakeProvider()
    tool = make_web_search_tool(provider=fake)
    out = tool(query="anthropic", max_results=3)
    assert out["provider"] == "fake"
    assert [r["title"] for r in out["results"]] == ["r0", "r1", "r2"]
    assert fake.calls == [("anthropic", 3)]
    # metadata + schema for the registry
    assert tool.__aisuite_tool_metadata__.category == "web"
    assert tool.__coworker_schema__["function"]["name"] == "web_search"


def test_tool_clamps_max_results():
    fake = FakeProvider()
    make_web_search_tool(provider=fake)(query="q", max_results=99)
    assert fake.calls[0][1] == 10  # clamped to 10
    make_web_search_tool(provider=fake)(query="q", max_results=0)
    assert fake.calls[1][1] == 1  # clamped to >=1


def test_batch_sends_only_the_displayed_queries_and_validates_before_searching():
    fake = FakeProvider()
    tool = make_web_search_tool(provider=fake)
    queries = ["writing course design", "职场写作练习", "assessment rubrics"]
    result = tool(query=queries, max_results=99)
    assert [search["query"] for search in result["searches"]] == queries
    assert sorted(fake.calls) == sorted((query, 5) for query in queries)
    fake.calls.clear()
    for invalid in ([], ["good", 1], ["valid", " "], ["x" * 161], queries * 3):
        assert "error" in tool(query=invalid)
    assert fake.calls == []


@pytest.mark.parametrize("query", ["public hours", ["public hours", "no matches"]])
def test_auto_wikipedia_fallback_keeps_results_with_a_leads_only_notice(query):
    class RegionalSearch(FakeProvider):
        name = "bing"

        def search(self, query, max_results=5):
            if query == "official hours":
                return [SearchResult(title="Official hours", url="https://example.org/hours", snippet="Published notices.")]
            return []

    class Encyclopedia(FakeProvider):
        name = "wikipedia"

        def search(self, query, max_results=5):
            if query == "no matches":
                return []
            return [SearchResult(title="Reference", url="https://en.wikipedia.org/wiki/Example", snippet="Background text.")]

    provider = AutoFallbackProvider(
        exa=None, bing=RegionalSearch(), ddg=RegionalSearch(), extras=(Encyclopedia(),),
    )
    tool = make_web_search_tool(provider=provider)
    result = tool(query)
    assert next(iter(result)) == "evidence_note"
    assert "current primary source" in result["evidence_note"]
    entry = result["searches"][0] if isinstance(query, list) else result
    assert entry["provider"] == "wikipedia" and entry["requested_provider"] == "auto"
    assert entry["results"] == [{
        "title": "Reference", "url": "https://en.wikipedia.org/wiki/Example", "snippet": "Background text.",
    }]
    assert entry["fallback_used"]
    mixed = tool(["public hours", "official hours"])
    assert "evidence_note" not in mixed
    assert [entry["provider"] for entry in mixed["searches"]] == ["wikipedia", "bing"]
    assert "evidence_note" not in make_web_search_tool(provider=Encyclopedia())("public hours")


def test_auto_search_cools_typed_failures_per_tool_and_live_configuration(monkeypatch):
    import httpx
    from ddgs.exceptions import TimeoutException

    from coworker.web import providers, tool as web_tool

    now = [100.0]
    config = {"provider": "auto", "proxy": "first"}
    calls = []

    class Settings:
        def get(self, _profile):
            return {}

    class Source(WebSearchProvider):
        def __init__(self, name, error=None):
            self.name = name
            self.error = error

        def search(self, query, max_results=5):
            calls.append(self.name)
            if self.error:
                raise self.error
            return [SearchResult(query, "https://venue.example/visit", "Hours")]

    def provider_for(name, _key):
        bing = Source("bing", providers.AntiBotBlockedError("mock challenge"))
        if name == "bing":
            return bing
        return AutoFallbackProvider(
            exa=None, bing=bing, ddg=Source("duckduckgo", TimeoutException("mock timeout")),
            extras=(Source("ddg_lite", httpx.ConnectError("mock disconnection")), Source("wikipedia")),
        )

    monkeypatch.setattr(providers, "monotonic", lambda: now[0])
    monkeypatch.setattr(providers.urllib.request, "getproxies", lambda: {"https": config["proxy"]})
    monkeypatch.setattr(web_tool, "_config_provider", lambda: config["provider"])
    monkeypatch.setattr(web_tool, "get_search_provider", provider_for)
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    search = make_web_search_tool(Settings())
    full_route = ["bing", "duckduckgo", "ddg_lite", "wikipedia"]

    def run(query, expected):
        calls.clear()
        result = search(query)
        assert calls == expected
        return result

    assert run("上海路线", full_route)["provider"] == "wikipedia"
    blocked = run("博物馆开放时间", ["wikipedia"])
    assert [error["provider"] for error in blocked["fallback_errors"]] == full_route[:-1]
    assert all(error["error"].startswith("temporarily skipped") for error in blocked["fallback_errors"])
    run("Transit schedules", ["bing", "wikipedia"])  # A different Bing language endpoint.

    calls.clear()
    assert make_web_search_tool(Settings())("上海票价")["provider"] == "wikipedia"
    assert calls == full_route

    config["proxy"] = "second"
    run("上海地铁", full_route)
    run("上海车票", ["wikipedia"])
    config["provider"] = "bing"
    assert "error" in run("上海车站", ["bing"])
    config["provider"] = "auto"
    run("上海酒店", full_route)
    now[0] += providers._SEARCH_COOLDOWN_SECONDS + 1
    run("上海景点", full_route)


def test_auto_search_leaves_misses_retryable_and_preserves_concurrent_batch_order():
    from threading import Barrier

    together = Barrier(3)
    bing_calls = []
    ddg_calls = []

    class Bing(WebSearchProvider):
        name = "bing"

        def search(self, query, max_results=5):
            bing_calls.append(query)
            raise RuntimeError("mock failure without a transport type")

    class Ddg(WebSearchProvider):
        name = "duckduckgo"

        def search(self, query, max_results=5):
            ddg_calls.append(query)
            return []

    class Encyclopedia(WebSearchProvider):
        name = "wikipedia"

        def search(self, query, max_results=5):
            if query != "prime":
                together.wait(timeout=3)
            return [SearchResult(query, "https://venue.example/visit", "Hours")]

    search = make_web_search_tool(provider=AutoFallbackProvider(
        exa=None, bing=Bing(), ddg=Ddg(), extras=(Encyclopedia(),),
    ))
    assert search("prime")["provider"] == "wikipedia"
    queries = ["one", "two", "three", "one"]
    output = search(queries)["searches"]
    assert [entry["query"] for entry in output] == queries
    assert [entry["results"][0]["title"] for entry in output] == queries
    assert sorted(bing_calls) == sorted(set(queries) | {"prime"})
    assert sorted(ddg_calls) == sorted(set(queries) | {"prime"})


def test_tool_reports_search_errors():
    class Boom(WebSearchProvider):
        name = "boom"

        def search(self, query, max_results=5):
            raise RuntimeError("network down")

    out = make_web_search_tool(provider=Boom())(query="q")
    assert "web search failed" in out["error"] and out["provider"] == "boom"


def test_build_provider_default_is_keyless_auto_and_explicit_duckduckgo():
    assert isinstance(build_provider("auto"), AutoFallbackProvider)
    assert isinstance(build_provider("duckduckgo"), DuckDuckGoProvider)
    assert isinstance(build_provider("unknown-thing"), DuckDuckGoProvider)  # falls back
    assert "auto" in provider_names()
    assert "duckduckgo" in provider_names()


def test_build_provider_third_party_requires_key():
    with pytest.raises(ValueError):
        build_provider("tavily")  # no key
    assert isinstance(build_provider("tavily", "tvly-x"), TavilyProvider)
    assert isinstance(build_provider("brave", "brv-x"), BraveProvider)


def test_tool_surfaces_missing_key_error(tmp_path):
    secrets = SecretStore(tmp_path / "secrets.json")
    secrets.put("web_search:default", {"provider": "tavily"})  # no api_key
    out = make_web_search_tool(secrets)(
        query="q"
    )  # resolve_provider raises ValueError → error dict
    assert "needs an API key" in out["error"]


def test_resolve_provider_from_secretstore(tmp_path):
    from coworker.web import resolve_provider

    secrets = SecretStore(tmp_path / "secrets.json")
    secrets.put("web_search:default", {"provider": "tavily", "api_key": "tvly-123"})
    p = resolve_provider(secrets)
    assert p.name == "tavily" and p.api_key == "tvly-123"


def test_web_search_rest(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    client = TestClient(create_app(SessionManager(data_dir=tmp_path / "data")))

    assert client.get("/v1/web-search").json()["provider"] == "auto"
    assert (
        client.post("/v1/web-search", json={"provider": "duckduckgo"}).json()["ok"]
        is True
    )
    assert client.get("/v1/web-search").json()["provider"] == "duckduckgo"
    assert (
        client.post(
            "/v1/web-search", json={"provider": "tavily", "api_key": "sk-secret-xyz"}
        ).json()["ok"]
        is True
    )
    got = client.get("/v1/web-search").json()
    assert got["provider"] == "tavily" and got["has_key"] is True
    assert (
        "sk-secret-xyz" not in client.get("/v1/web-search").text
    )  # key never returned
    assert (
        client.post("/v1/web-search", json={"provider": "nope"}).json()["ok"] is False
    )


def test_engine_registers_web_search(tmp_path):
    from coworker.agent import build_engine
    from coworker.agents import chat_agent

    eng = build_engine(
        agent=chat_agent(),
        provider=_StubProvider(),
        secrets=SecretStore(tmp_path / "s.json"),
    )
    assert "web_search" in eng.registry.names()


class _StubProvider:
    def complete(self, **_kw):
        from coworker.providers import AssistantTurn

        return AssistantTurn()

    def capabilities(self, _model):
        from coworker.providers.base import ModelCapabilities

        return ModelCapabilities()

    def stream(self, **_kw):
        from coworker.providers.base import StreamChunk

        yield StreamChunk(turn=self.complete())
