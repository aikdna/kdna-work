"""v0.1.8 Cross-Client KDNA Consumption Contract & Latency Regression Tests."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from coworker import decision_review, task_judgment as tj
from coworker.engine import EventType, TurnEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.web.decision_sources import SourceRead
from coworker.web.research import make_research_tool


class _SimpleProvider(ProviderClient):
    def __init__(self, turns: list[AssistantTurn]) -> None:
        self._turns = list(turns)
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def test_licensed_rewrite_deleted_and_protected_boundaries_enforced():
    assert not hasattr(tj, "_project_protected_envelope_for_human")

    binding = {
        "selection": {"asset_id": "asset:locked", "asset_version": "1.0.0", "judgment_ids": ["j:1"]},
        "protected_authorization": {"authorized": True},
        "read": {"body_judgment_ids": ["j:1", "j:closure"]},
    }
    read = {
        "content": {
            "closure": [
                {
                    "role": "boundary",
                    "owner_judgment_id": "j:1",
                    "target": {"kind": "boundary", "id": "b:1"},
                    "value": {"id": "b:1", "effect": "limit", "statement": "Never leak private credentials."},
                },
                {
                    "role": "boundary",
                    "owner_judgment_id": "j:closure",
                    "target": {"kind": "boundary", "id": "b:2"},
                    "value": {"id": "b:2", "effect": "limit", "statement": "Brake on redlines."},
                },
            ]
        }
    }
    boundaries = tj._review_boundaries(binding, read)
    assert [b["id"] for b in boundaries] == ["b:1", "b:2"]


def test_build_read_trace_allows_full_closure_citations_and_preserves_artifact_digest():
    binding = {
        "mode": tj.MODE_SELECTED,
        "asset": {
            "asset_id": "asset:demo",
            "version": "1.0.0",
            "title": "Demo Asset",
            "asset_sha256": "sha256:" + "a" * 64,
        },
        "selection": {
            "asset_id": "asset:demo",
            "asset_version": "1.0.0",
            "judgment_ids": ["judgment:primary"],
        },
        "read": {
            "body_judgment_ids": ["judgment:primary", "judgment:linked_closure"],
            "artifact_digest": "sha256:" + "b" * 64,
            "truncation_diagnostic": {
                "code": "READ_COMPACT_DEGRADED",
                "safety_floor_preserved": True,
            },
            "truncated_total": 0,
        },
    }
    # Citing both selected AND closure-loaded judgment produces 0 unverified citations
    trace_ok = tj.build_read_trace(
        binding,
        response_text="依据 judgment:primary 和联动闭包 judgment:linked_closure 的边界要求执行。",
    )
    asset_ok = trace_ok["assets"][0]
    assert set(asset_ok["read_judgment_ids"]) == {"judgment:primary", "judgment:linked_closure"}
    assert set(asset_ok["cited_judgment_ids"]) == {"judgment:primary", "judgment:linked_closure"}
    assert asset_ok["unverified_citation_count"] == 0
    assert asset_ok["file_sha256"] == "sha256:" + "a" * 64
    assert asset_ok["artifact_digest"] == "sha256:" + "b" * 64
    assert asset_ok["truncation_diagnostic"]["code"] == "READ_COMPACT_DEGRADED"

    # Citing an unloaded catalog-only judgment still flags unverified_citation_count == 1
    trace_bad = tj.build_read_trace(
        binding,
        response_text="引用 judgment:primary 以及未加载的 judgment:not_loaded。",
    )
    assert trace_bad["assets"][0]["unverified_citation_count"] == 1


def test_combine_multi_blocks_enforces_a1_a2_isolation():
    pair_a = (
        {
            "asset": {"asset_id": "asset:alpha", "version": "1.0.0", "title": "Alpha", "asset_sha256": "sha256:" + "1" * 64},
            "read": {"artifact_digest": "sha256:" + "1" * 64},
        },
        {"block": "<task-judgment-context>Alpha body</task-judgment-context>"},
    )
    pair_b = (
        {
            "asset": {"asset_id": "asset:beta", "version": "2.0.0", "title": "Beta", "asset_sha256": "sha256:" + "2" * 64},
            "read": {"artifact_digest": "sha256:" + "2" * 64},
        },
        {"block": "<task-judgment-context>Beta body</task-judgment-context>"},
    )
    combined = tj._combine_multi_blocks([pair_a, pair_b])
    assert "<multi-asset-isolation-contract>" in combined
    assert "### [A1]" in combined
    assert "### [A2]" in combined
    assert "NEVER silently merge" in combined


def test_overview_intent_and_render_overview_block():
    assert tj.overview_intent("请给我一份 AIKDNA 白皮书的整体概览和核心边界") is True
    assert tj.overview_intent("Summarize the structure and overview of this asset") is True
    assert tj.overview_intent("帮我写一个 Python 快速排序函数") is False

    block = tj.render_overview_block(
        {"asset_id": "asset:wp", "version": "2.1.0", "title": "Whitepaper"},
        {
            "asset": {"asset_id": "asset:wp", "asset_version": "2.1.0", "title": "AIKDNA Whitepaper", "scope": "Protocol North Star"},
            "artifact_digest": "sha256:" + "c" * 64,
            "counts": {"judgments": 40, "sections": 5},
            "sections": [{"id": "s1", "title": "Foundations"}],
            "boundaries": [{"statement": "Human remains sovereign."}],
            "truncation_diagnostic": {"code": "READ_COMPACT_DEGRADED"},
        },
    )
    assert 'format="kdna.read.overview/1.0.0"' in block
    assert "judgments=40" in block
    assert "Human remains sovereign." in block
    assert "READ_COMPACT_DEGRADED" in block


def test_decision_review_does_not_false_positive_on_whitepaper_guillemet_titles():
    src = SourceRead("S1", "https://docs.example/spec", "Container 0.6.0 requires checksum verification and explicit read authorization.")
    sources, _quotes, err = decision_review._checked_references(
        {"source_id": "S1", "quote": "Container 0.6.0 requires checksum verification"},
        {"S1": src},
        "按《AIKDNA白皮书》和《代码评审规范》，Container 0.6.0 必须通过 checksum verification。",
    )
    assert err == ""
    assert sources == (src,)


def test_web_research_fetches_urls_in_parallel_preserving_order():
    urls = [f"https://example.com/p{i}" for i in range(4)]

    def fake_search(q: str, max_results: int = 5):
        return {"results": [{"title": f"T{i}", "url": u, "snippet": f"S{i}"} for i, u in enumerate(urls)]}

    def fake_fetch(url: str):
        time.sleep(0.15)
        return {"text": f"body for {url}"}

    research = make_research_tool(secrets=None, search_tool=fake_search, fetch_tool=fake_fetch)
    t0 = time.perf_counter()
    res = research("parallel test", max_results=4)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.45, f"expected parallel fetch (<0.45s), took {elapsed:.2f}s"
    assert [s["url"] for s in res["sources"]] == urls


@pytest.mark.asyncio
async def test_non_decision_web_research_skips_decision_review_and_emits_timing_ms(tmp_path: Path):
    from coworker.permissions import Mode, PermissionEngine
    from coworker.tools import ToolRegistry

    provider = _SimpleProvider([
        AssistantTurn(
            text=None,
            tool_calls=[ToolCall(id="c1", name="web_search", arguments={"query": "python asyncio docs"})],
        ),
        AssistantTurn(text="Python asyncio provides structured concurrency via TaskGroup."),
    ])
    def web_search(query: str = "") -> dict:
        """Search the web."""
        return {"results": [{"title": "Docs", "url": "https://docs.python.org", "snippet": "asyncio"}]}

    tools = ToolRegistry()
    tools.register(web_search)
    engine = TurnEngine(
        provider=provider,
        model="local:fixture",
        registry=tools,
        permissions=PermissionEngine(mode=Mode.AUTO, workspace_root=tmp_path),
    )
    engine.agent_name = "cowork"
    engine.work_artifact_review = True
    events = [ev async for ev in engine.run("Explain Python asyncio TaskGroup.")]
    assert provider.calls == 2, "must not run hidden decision_review LLM calls on ordinary web research"
    turn_end = events[-1]
    assert turn_end.type is EventType.TURN_END
    timing = turn_end.data.get("timing_ms")
    assert isinstance(timing, dict)
    for key in ("total_ms", "ttft_ms", "kdna_routing_ms", "kdna_read_ms", "llm_ms", "tool_ms", "review_ms"):
        assert key in timing and isinstance(timing[key], (int, float))
    assert timing["review_ms"] == 0.0


def test_intermediate_low_thinking_settings_never_downgrade_main_default():
    from coworker import call_params
    from coworker.providers.anthropic_provider import AnthropicProvider
    from coworker.providers.gemini_provider import GeminiProvider
    from coworker.providers.openai_provider import _param_fix_retry

    # Hard rule: main user-facing default must NEVER be "low".
    assert call_params.REASONING_DEFAULT == "medium"

    # Anthropic budget-thinking model disables 8192 thinking on intermediate steps only.
    ap = AnthropicProvider(api_key="test-key", thinking_budget=8192)
    main_kw = ap._request_kwargs(
        model="claude-sonnet-4-5",
        messages=[{"role": "user", "content": "main"}],
        tools=None,
        settings={},
    )
    assert main_kw["thinking"] == {"type": "enabled", "budget_tokens": 8192}
    inter_kw = ap._request_kwargs(
        model="claude-sonnet-4-5",
        messages=[{"role": "user", "content": "review"}],
        tools=None,
        settings=call_params.intermediate_low_thinking_settings(provider="anthropic:claude-sonnet-4-5"),
    )
    assert inter_kw["thinking"] == {"type": "disabled"}

    # Gemini uses LOW / 0 budget on tool-less intermediate steps, keeps full thoughts on main turns.
    gp = GeminiProvider(api_key="test-key")
    g_main = gp._request_kwargs(
        model="gemini-3-flash-preview",
        messages=[{"role": "user", "content": "main"}],
        tools=None,
        settings={},
    )
    assert g_main["config"]["thinking_config"] == {"include_thoughts": True}
    g_inter = gp._request_kwargs(
        model="gemini-3-flash-preview",
        messages=[{"role": "user", "content": "review"}],
        tools=None,
        settings=call_params.intermediate_low_thinking_settings(provider="gemini:gemini-3-flash-preview"),
    )
    assert g_inter["config"]["thinking_config"] == {"thinking_level": "LOW", "include_thoughts": False}

    # OpenAI-compatible 400 fallback strips unsupported reasoning_effort cleanly.
    retried = _param_fix_retry(
        {"model": "compat", "messages": [], "reasoning_effort": "low"},
        RuntimeError("400 Unknown parameter: 'reasoning_effort'"),
    )
    assert "reasoning_effort" not in retried
