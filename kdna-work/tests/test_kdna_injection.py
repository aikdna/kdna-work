"""B1 — kdna_injection compact rendering mode tests.

Covers render_compact_block / active_capsule_block(compact=True):
  - boundaries are rendered WHOLE (never cut mid-phrase) even over budget;
  - patterns (范文) are included — taste judgments need examples;
  - two-step output contract is optional (two_step flag);
  - over-budget capsules shrink via _compact_shrink (axiom full_statements
    dropped, one_sentence kept) instead of a hard mid-sentence cut;
  - active_capsule_block routes compact=True to the compact render and keeps
    the full render by default (app behavior preserved).
"""

from __future__ import annotations

import json
from pathlib import Path

from coworker.kdna_injection import (
    active_capsule_block,
    render_compact_block,
)


def _record(capsule_context: dict, asset_id: str = "kdna:test:style") -> dict:
    return {
        "state": "active",
        "asset_id": asset_id,
        "identity": {"asset_id": asset_id, "version": "0.1.0", "digest": "sha256:x"},
        "capsule_summary": {"context": capsule_context},
    }


def _fat_context() -> dict:
    return {
        "highest_question": "这段文字达到我的发布标准了吗?",
        "axioms": [
            {
                "one_sentence": f"公理{i}一句话版",
                "full_statement": f"公理{i}的完整陈述——这是一段很长很啰嗦的展开说明,用于把渲染撑过预算。" * 8,
                "applies_when": ["评审写作"],
            }
            for i in range(1, 6)
        ],
        "boundaries": [
            "边界一:段落超过四行即不合格,此句必须完整出现绝不被拦腰截断",
            "边界二:禁用「值得注意的是」开头,此句必须完整出现绝不被拦腰截断",
        ],
        "patterns": [
            {"name": "范文A", "text": "成功的项目都有明确的风险清单。"},
        ],
    }


def test_patterns_included_in_compact_block() -> None:
    block = render_compact_block(_record(_fat_context()))
    assert "成功的项目都有明确的风险清单。" in block
    assert "范文" in block


def test_boundaries_never_cut_mid_phrase_over_budget() -> None:
    block = render_compact_block(_record(_fat_context()))
    # The shrink path ran (fat axioms push the body past the target)…
    assert "很啰嗦的展开说明" not in block
    # …but every boundary survives INTACT.
    for boundary in _fat_context()["boundaries"]:
        assert boundary in block
    # one_sentence survives the shrink; full_statement does not.
    assert "公理1一句话版" in block


def test_two_step_contract_toggle() -> None:
    with_contract = render_compact_block(_record(_fat_context()), two_step=True)
    without_contract = render_compact_block(_record(_fat_context()), two_step=False)
    assert "Output contract:" in with_contract
    assert "Output contract:" not in without_contract


def test_compact_block_has_no_hard_truncation_marker() -> None:
    block = render_compact_block(_record(_fat_context()))
    # The legacy hard cut appends an ellipsis marker; compact must never.
    assert "(capsule truncated)" not in block


def _write_ledger(ws: Path, record: dict) -> None:
    state = ws / ".coworker"
    state.mkdir(parents=True)
    ledger = {"assets": {"/tmp/asset.kdna": record}, "active": "/tmp/asset.kdna"}
    (state / "kdna-activation.json").write_text(json.dumps(ledger), encoding="utf-8")


def test_active_capsule_block_routes_compact_flag(tmp_path: Path) -> None:
    _write_ledger(tmp_path, _record(_fat_context()))
    compact_block = active_capsule_block(tmp_path, compact=True)
    full_block = active_capsule_block(tmp_path)
    assert "A judgment asset is ACTIVE:" in compact_block
    assert "judgment asset is ACTIVE in this workspace" in full_block
    assert "成功的项目都有明确的风险清单。" in compact_block
    # Default stays the full render (app behavior preserved).
    assert len(full_block) > len(compact_block) or "Output contract:" not in full_block


def test_active_capsule_block_empty_without_ledger(tmp_path: Path) -> None:
    assert active_capsule_block(tmp_path, compact=True) == ""


# --------------------------------------------------------------------------- #
# rendering selection by model tier (B1 measurement → runtime policy)
# --------------------------------------------------------------------------- #

from coworker.kdna_injection import injection_policy, rendering_for_model  # noqa: E402


def test_rendering_for_model_small_tier_is_compact() -> None:
    # The measured local judgment tier (B1 recommendation list) gets compact.
    assert rendering_for_model("qwen3.5:4b") == "compact"
    assert rendering_for_model("ollama:qwen3.5:4b") == "compact"
    assert rendering_for_model("ollama:llama3.2:3b") == "compact"


def test_rendering_for_model_cloud_is_full() -> None:
    # Cloud / off-list models keep the full render (not covered by the measurement).
    assert rendering_for_model("gpt-5.6-sol") == "full"
    assert rendering_for_model("anthropic:claude-opus-4-8") == "full"
    assert rendering_for_model("ollama:qwen3-coder:30b") == "full"
    assert rendering_for_model("") == "full"  # empty/unknown never assumes compact


def test_injection_policy_shape() -> None:
    pol = injection_policy()
    assert pol["policy"] == "by-model-tier"
    assert pol["small_tier"]["rendering"] == "compact"
    assert pol["cloud_tier"]["rendering"] == "full"
    # The small tier lists exactly the measured recommendation models.
    assert pol["small_tier"]["models"] == ["qwen3.5:4b", "llama3.2:3b"]


# --------------------------------------------------------------------------- #
# runtime wiring: build_engine picks the rendering by the session model's tier
# --------------------------------------------------------------------------- #

class _StubProvider:
    def complete(self, **k):  # pragma: no cover
        raise NotImplementedError

    def stream(self, **k):  # pragma: no cover
        raise NotImplementedError
        yield  # pragma: no cover

    def capabilities(self, m):  # pragma: no cover
        from coworker.providers import ModelCapabilities

        return ModelCapabilities()


def _system_prompt(engine) -> str:
    sys_msgs = [m for m in engine.messages if m.get("role") == "system"]
    return sys_msgs[0].get("content", "") if sys_msgs else ""


def test_build_engine_injects_compact_for_small_tier_model(tmp_path: Path) -> None:
    from coworker.agent import build_engine
    from coworker.agents import code_agent

    _write_ledger(tmp_path, _record(_fat_context()))
    engine = build_engine(
        agent=code_agent(),
        workspace=tmp_path,
        model="ollama:qwen3.5:4b",
        provider=_StubProvider(),
    )
    prompt = _system_prompt(engine)
    assert "A judgment asset is ACTIVE:" in prompt  # compact header
    assert "judgment asset is ACTIVE in this workspace" not in prompt  # not full


def test_build_engine_injects_full_for_cloud_model(tmp_path: Path) -> None:
    from coworker.agent import build_engine
    from coworker.agents import code_agent

    _write_ledger(tmp_path, _record(_fat_context()))
    engine = build_engine(
        agent=code_agent(),
        workspace=tmp_path,
        model="anthropic:claude-opus-4-8",
        provider=_StubProvider(),
    )
    prompt = _system_prompt(engine)
    assert "judgment asset is ACTIVE in this workspace" in prompt  # full header
    assert "A judgment asset is ACTIVE:" not in prompt  # not compact


# --------------------------------------------------------------------------- #
# per-turn attribution: engine.kdna_active mirrors what was injected at build
# --------------------------------------------------------------------------- #

from coworker.kdna_injection import active_asset_meta  # noqa: E402


def _expected_attribution(title: str | None = None) -> dict:
    # Independently pinned coordinates of _fat_context(), not the metadata producer.
    return {
        "asset_id": "kdna:test:style", "title": title, "version": "0.1.0",
        "path": "/tmp/asset.kdna",
        "adopted": [
            {"section": "highest_question", "index": 1, "digest": "91ed316669a4"},
            {"section": "axioms", "index": 1, "digest": "cd311b077c8d"},
            {"section": "axioms", "index": 2, "digest": "be84348a9cbf"},
            {"section": "axioms", "index": 3, "digest": "1d7f1307b3f2"},
            {"section": "axioms", "index": 4, "digest": "ca72fc094ec7"},
            {"section": "axioms", "index": 5, "digest": "dd3e2b5f1955"},
            {"section": "boundaries", "index": 1, "digest": "f2aff2fcd2ee"},
            {"section": "boundaries", "index": 2, "digest": "d9ee3935bbec"},
            {"section": "patterns", "index": 1, "digest": "c4baf4c728aa"},
        ],
    }


def test_active_asset_meta_returns_identity(tmp_path: Path) -> None:
    rec = _record(_fat_context())
    _write_ledger(tmp_path, rec)
    meta = active_asset_meta(tmp_path)
    assert meta == _expected_attribution()


def test_active_asset_meta_uses_name_as_title_when_identity_title_missing(
    tmp_path: Path,
) -> None:
    rec = _record(_fat_context())
    rec["name"] = "风格判断.kdna"
    _write_ledger(tmp_path, rec)
    meta = active_asset_meta(tmp_path)
    assert meta["title"] == "风格判断.kdna"


def test_active_asset_meta_none_without_ledger(tmp_path: Path) -> None:
    assert active_asset_meta(tmp_path) is None


def test_build_engine_sets_kdna_active_for_injected_asset(tmp_path: Path) -> None:
    from coworker.agent import build_engine
    from coworker.agents import code_agent

    rec = _record(_fat_context())
    rec["name"] = "代码评审私规"
    _write_ledger(tmp_path, rec)
    engine = build_engine(
        agent=code_agent(),
        workspace=tmp_path,
        model="ollama:qwen3.5:4b",  # small tier → compact, block injected
        provider=_StubProvider(),
    )
    assert engine.kdna_active == _expected_attribution("代码评审私规")


def test_build_engine_kdna_active_none_without_ledger(tmp_path: Path) -> None:
    from coworker.agent import build_engine
    from coworker.agents import code_agent

    engine = build_engine(
        agent=code_agent(),
        workspace=tmp_path,
        model="ollama:qwen3.5:4b",
        provider=_StubProvider(),
    )
    assert engine.kdna_active is None


def test_turn_start_event_carries_kdna_attribution(tmp_path: Path) -> None:
    """The per-turn attribution rides the turn_start event exactly when the engine
    had a capsule injected — never fabricated from the current ledger."""
    import asyncio

    from coworker.agent import build_engine
    from coworker.agents import code_agent
    from coworker.events import EventType

    _write_ledger(tmp_path, _record(_fat_context()))
    engine = build_engine(
        agent=code_agent(),
        workspace=tmp_path,
        model="ollama:qwen3.5:4b",
        provider=_StubProvider(),
    )

    async def _first_turn():
        async for ev in engine.run("hi"):
            if ev.type is EventType.TURN_START:
                return ev
        return None

    ev = asyncio.run(_first_turn())
    assert ev is not None
    assert ev.data["kdna"] == _expected_attribution()


def test_turn_start_event_omits_kdna_when_nothing_injected(tmp_path: Path) -> None:
    import asyncio

    from coworker.agent import build_engine
    from coworker.agents import code_agent
    from coworker.events import EventType

    engine = build_engine(
        agent=code_agent(),
        workspace=tmp_path,
        model="ollama:qwen3.5:4b",
        provider=_StubProvider(),
    )

    async def _first_turn():
        async for ev in engine.run("hi"):
            if ev.type is EventType.TURN_START:
                return ev
        return None

    ev = asyncio.run(_first_turn())
    assert ev is not None
    assert "kdna" not in ev.data  # absent (not null) so old GUI stays quiet


# --------------------------------------------------------------------------- #
# 0.6.0 selective read (3-way intent routing + exact_selection + safe fallback)
# --------------------------------------------------------------------------- #

from coworker.kdna_injection import (
    _select_catalog_ids,
    active_capsule_context,
    classify_injection_intent,
)  # noqa: E402


def test_format_block_uses_060_selective_contract_wording(tmp_path: Path) -> None:
    _write_ledger(tmp_path, _record(_fat_context()))
    full_block = active_capsule_block(tmp_path, compact=False)
    assert "inspect → validate → catalog → exact_selection" in full_block
    assert "plan-load" not in full_block


def test_three_way_intent_routing_classification() -> None:
    assert classify_injection_intent(None) == "default"
    assert classify_injection_intent("") == "none"
    assert classify_injection_intent("hi") == "none"
    assert classify_injection_intent("2+2") == "none"
    assert classify_injection_intent("不用判断，直接回答") == "none"
    assert classify_injection_intent("这份资产的整体概览和目录结构是什么？") == "overview"
    assert classify_injection_intent("Please give an overview of this whitepaper") == "overview"
    assert classify_injection_intent("分析这段话有没有违背活人感边界") == "selective"


def test_selective_read_safe_fallback_never_fabricates_citations(
    tmp_path: Path, monkeypatch
) -> None:
    from coworker.tools import kdna_native

    asset = tmp_path / "locked.kdna"
    asset.write_bytes(b"PK\x03\x04stub")
    ws = tmp_path / "ws"
    (ws / ".coworker").mkdir(parents=True)
    record = {
        "state": "active",
        "engine": "kdna-native",
        "path": str(asset),
        "asset_id": "asset:test:locked",
        "version": "1.0.0",
        "identity": {"asset_id": "asset:test:locked", "version": "1.0.0", "digest": "sha256:x"},
        "capsule_summary": {
            "file_sha256": "a" * 64,
            "context": {
                "boundaries": ["boundary one"],
                "judgments": [{"id": "judgment:never-fabricate", "statement": "SECRET"}],
            },
        },
    }
    (ws / ".coworker" / "kdna-activation.json").write_text(
        json.dumps({"assets": {str(asset): record}, "active": str(asset)}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        kdna_native,
        "overview",
        lambda *a, **k: {"ok": False, "error": "KDNA_PASSWORD_REQUIRED", "message": "locked"},
    )
    block, meta = active_capsule_context(ws, compact=True, query="check boundary")
    assert "KDNA_PASSWORD_REQUIRED" in block
    assert "judgment:never-fabricate" not in block
    assert "SECRET" not in block
    assert meta is not None
    assert meta["adopted"] == []
    assert meta["injection_mode"] == "fallback"
    assert meta["selective_error"] == "KDNA_PASSWORD_REQUIRED"

    # Casual query skips CLI completely ("none" route).
    none_block, none_meta = active_capsule_context(ws, compact=True, query="hello")
    assert none_block == ""
    assert none_meta is not None
    assert none_meta["injection_mode"] == "none"
    assert none_meta["adopted"] == []


def test_real_060_selective_read_overview_and_exact_selection(
    tmp_path: Path, offline_046_cli
) -> None:
    from coworker.tools.kdna_activation import KdnaActivationStore

    sample = Path(__file__).resolve().parents[1] / "coworker" / "data" / "samples" / "kdna-whitepaper-2.2.2.zh-CN.kdna"
    if not sample.is_file():
        import pytest
        pytest.skip(f"missing sample: {sample}")

    ws = tmp_path / "ws"
    ws.mkdir()
    res = KdnaActivationStore(ws).activate(str(sample), confirmed=True)
    assert res.get("ok") is True, res

    # Route 1: none
    none_block, none_meta = active_capsule_context(ws, compact=True, query="hi")
    assert none_block == ""
    assert none_meta["injection_mode"] == "none"

    # Route 2: overview
    ov_block, ov_meta = active_capsule_context(ws, compact=True, query="这份白皮书的整体概览和结构是什么？")
    assert "overview" in ov_block
    assert ov_meta["injection_mode"] == "overview"
    assert ov_meta["adopted"] == []

    # Route 3: selective catalog -> exact_selection --compact --budget-strategy degrade
    sel_block, sel_meta = active_capsule_context(ws, compact=True, query="为什么说人类判断与品味本身就是作品？")
    assert sel_meta["injection_mode"] == "exact_selection"
    assert sel_meta["adopted"]
    judgment_coords = [c for c in sel_meta["adopted"] if c["section"] == "judgments"]
    assert 1 <= len(judgment_coords) < 40
    assert any(c.get("judgment_id") == "judgment:work-itself" for c in judgment_coords)
    assert "**Judgments:**" in sel_block
    assert "**Boundaries (do not cross):**" in sel_block

    # Route 4 (0-hit selective query on >25-judgment asset, cross-language or same-language synonym):
    # emits a lightweight <=320-char routing pointer (zero bodies, zero boundary list) and never silently "".
    for unmatched_query in (
        "Write a pure Python quicksort implementation with unit tests",
        "同事总是推卸责任不认错，我忍不住想怼他",
        "帮我规划一下周五晚上的家常晚餐买菜清单",
    ):
        unmatched_block, unmatched_meta = active_capsule_context(ws, compact=True, query=unmatched_query)
        assert "kdna_catalog" in unmatched_block and "kdna_exact_selection" in unmatched_block
        assert len(unmatched_block) <= 320, f"routing pointer too long ({len(unmatched_block)}): {unmatched_block!r}"
        assert "**Boundaries" not in unmatched_block
        assert unmatched_meta is not None
        assert unmatched_meta["injection_mode"] == "catalog_unmatched"
        assert unmatched_meta["adopted"] == []


def test_select_catalog_ids_abstains_on_zero_overlap_and_matches_relevant_queries() -> None:
    """Bidirectional regression for _select_catalog_ids (no silent valid_rows[:limit] prefix fallback)."""
    catalog = [
        {"judgment_id": "judgment:release-rollback", "focus": "生产发布前必须验证回滚脚本与数据库备份"},
        {"judgment_id": "judgment:procurement-split", "focus": "严禁拆单规避五万元采购比价审批"},
        {"judgment_id": "judgment:loan-due-date", "focus": "When is a library loan due on a closed day?"},
    ]

    # Negative controls: 0 token overlap, stopword-only overlap, or empty/absent query MUST return [].
    assert _select_catalog_ids(catalog, "Write a Python quicksort algorithm", limit=5) == []
    assert _select_catalog_ids(catalog, "What is the time complexity of quicksort in Python?", limit=5) == []
    assert _select_catalog_ids(catalog, "When is the best time to water indoor plants?", limit=5) == []
    assert _select_catalog_ids(catalog, "周五晚上做什么家常菜比较下饭", limit=5) == []
    assert _select_catalog_ids(catalog, "如何用 SQL 查询订单表按日期分组汇总？", limit=5) == []
    assert _select_catalog_ids(catalog, "", limit=5) == []
    assert _select_catalog_ids(catalog, "   ", limit=5) == []
    assert _select_catalog_ids(catalog, None, limit=5) == []
    assert _select_catalog_ids(catalog, "?!...", limit=5) == []
    assert _select_catalog_ids(catalog, "生产发布回滚脚本", limit=0) == []

    # Positive controls: genuine matching queries accurately select only relevant judgments.
    assert _select_catalog_ids(catalog, "生产发布时能跳过回滚脚本验证吗？", limit=5) == [
        "judgment:release-rollback",
    ]
    assert _select_catalog_ids(catalog, "拆单规避采购审批", limit=5) == [
        "judgment:procurement-split",
    ]
    assert _select_catalog_ids(catalog, "library loan due on closed day", limit=5) == [
        "judgment:loan-due-date",
    ]
    assert _select_catalog_ids(catalog, "When is a loan due?", limit=5) == [
        "judgment:loan-due-date",
    ]
    # Limit is honored when multiple judgments genuinely match.
    multi = _select_catalog_ids(catalog, "生产发布回滚脚本 和 拆单采购审批", limit=1)
    assert len(multi) == 1
    assert multi[0] in {"judgment:release-rollback", "judgment:procurement-split"}


def test_agent_build_engine_and_turn_loop_wire_three_way_selective_read(
    tmp_path: Path, offline_046_cli
) -> None:
    """Integration test through coworker.agent.build_engine + TurnEngine.run proving
    none / overview / query-matched exact_selection execute end-to-end in production."""
    import asyncio
    from coworker.agent import build_engine
    from coworker.agents import code_agent
    from coworker.events import EventType
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.tools.kdna_activation import KdnaActivationStore

    sample = Path(__file__).resolve().parents[1] / "coworker" / "data" / "samples" / "kdna-whitepaper-2.2.2.zh-CN.kdna"
    if not sample.is_file():
        import pytest
        pytest.skip(f"missing sample: {sample}")

    ws = tmp_path / "ws"
    ws.mkdir()
    res = KdnaActivationStore(ws).activate(str(sample), confirmed=True)
    assert res.get("ok") is True, res

    from coworker.engine import split_cache_prefix

    seen_system_prompts: list[str] = []
    seen_tails: list[str] = []

    class _RecordingProvider(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            sys_msg = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
            seen_system_prompts.append(sys_msg)
            _, tail = split_cache_prefix(messages)
            tail_text = "\n".join(str(m.get("content", "")) for m in tail)
            seen_tails.append(tail_text)
            return AssistantTurn(text="ok", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities()

    engine = build_engine(
        agent=code_agent(),
        workspace=ws,
        model="ollama:qwen3.5:4b",
        provider=_RecordingProvider(),
    )

    async def _run_turn(prompt: str):
        turn_start = None
        async for ev in engine.run(prompt):
            if ev.type is EventType.TURN_START:
                turn_start = ev
        return turn_start

    # Turn 1: casual greeting -> "none" route injects 0 KDNA bodies and omits attribution
    ts_none = asyncio.run(_run_turn("hi"))
    assert ts_none is not None
    assert "kdna" not in ts_none.data
    assert engine._last_workspace_capsule_meta is not None
    assert engine._last_workspace_capsule_meta["injection_mode"] == "none"
    assert len(seen_system_prompts) == 1
    assert "## Active KDNA judgment asset" not in seen_system_prompts[-1]
    assert "## Active KDNA judgment asset" not in seen_tails[-1]

    # Turn 2: whole-asset summary -> "overview" route injects overview only (0 judgment bodies)
    ts_overview = asyncio.run(_run_turn("这份白皮书的整体概览和结构是什么？"))
    assert ts_overview is not None
    assert ts_overview.data["kdna"]["injection_mode"] == "overview"
    assert ts_overview.data["kdna"]["adopted"] == []
    assert len(seen_system_prompts) == 2
    assert "## Active KDNA judgment asset (overview)" in seen_tails[-1]

    # Turn 3: specific domain query -> "selective" route invokes query-matched exact_selection
    ts_sel = asyncio.run(_run_turn("为什么说人类判断与品味本身就是作品？"))
    assert ts_sel is not None
    assert ts_sel.data["kdna"]["injection_mode"] == "exact_selection"
    sel_ids = [
        c.get("judgment_id")
        for c in ts_sel.data["kdna"]["adopted"]
        if c.get("section") == "judgments"
    ]
    assert "judgment:work-itself" in sel_ids
    assert len(seen_system_prompts) == 3
    assert "[judgment:work-itself]" in seen_tails[-1]
    assert "**Boundaries (do not cross):**" in seen_tails[-1]

    # Turn 4: 0-hit selective query on >25-judgment asset emits <=320-char routing pointer (never silent "")
    ts_xl = asyncio.run(_run_turn("Write a pure Python quicksort helper with unit tests"))
    assert ts_xl is not None
    assert ts_xl.data["kdna"]["injection_mode"] == "catalog_unmatched"
    assert ts_xl.data["kdna"]["adopted"] == []
    assert "kdna_catalog" in seen_tails[-1]
    assert "**Boundaries" not in seen_tails[-1]

    # Turn 5: same-language colloquial synonym query also receives lightweight routing pointer (never silent "")
    ts_syn = asyncio.run(_run_turn("同事总是推卸责任不认错，我忍不住想怼他"))
    assert ts_syn is not None
    assert ts_syn.data["kdna"]["injection_mode"] == "catalog_unmatched"
    assert ts_syn.data["kdna"]["adopted"] == []
    assert "kdna_catalog" in seen_tails[-1]
    assert len(seen_system_prompts) == 5
    # Bug 3B invariant: slot-0 system prompt stays 100% byte-identical across all 5 turns.
    assert len(set(seen_system_prompts)) == 1
    assert "## Active KDNA judgment asset" not in seen_system_prompts[0]


def test_local_setup_demo_passes_demo_prompt_query_to_active_capsule_block(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify /v1/local-setup/demo wires query=_DEMO_PROMPT into active_capsule_block."""
    from types import SimpleNamespace
    from fastapi import FastAPI
    from coworker.providers import AssistantTurn
    from coworker.server import local_setup_routes

    captured: dict[str, object] = {}

    def _spy_active_capsule_block(ws, *, compact=False, query=None):
        captured["ws"] = ws
        captured["compact"] = compact
        captured["query"] = query
        return "## Active KDNA judgment asset\nSpy block"

    monkeypatch.setattr(local_setup_routes, "active_capsule_block", _spy_active_capsule_block)

    class _FakeProvider:
        def complete(self, *, model, messages):
            return AssistantTurn(text="事实准确性优先", finish_reason="stop")

    manager = SimpleNamespace(
        current_workspace=str(tmp_path),
        secrets={},
        model="ollama:qwen3.5:4b",
        provider=_FakeProvider(),
    )
    app = FastAPI()
    local_setup_routes.register_local_setup_routes(app, manager)
    route = next(r for r in app.routes if getattr(r, "path", "") == "/v1/local-setup/demo")
    resp = route.endpoint({"model": "ollama:qwen3.5:4b"})
    assert resp["ok"] is True
    assert captured["compact"] is True
    assert captured["query"] == local_setup_routes._DEMO_PROMPT


def test_over_25_judgment_routing_uses_compact_catalog_when_and_section_cues(
    tmp_path: Path, monkeypatch
) -> None:
    """Regression for P1 >25J routing bug: overview.catalog omits `when` and `section`;
    selective routing must fetch `--mode catalog --view body --compact` so queries
    matching `when` or `section` (even with zero `focus` overlap) route accurately,
    while 0-hit queries still abstain cleanly without silent prefix fallback."""
    from coworker.tools import kdna_native

    asset = tmp_path / "large-30j.kdna"
    asset.write_bytes(b"PK\x03\x04stub-30j")
    ws = tmp_path / "ws"
    (ws / ".coworker").mkdir(parents=True)
    record = {
        "state": "active",
        "engine": "kdna-native",
        "path": str(asset),
        "asset_id": "asset:test:large-30j",
        "version": "1.0.0",
        "identity": {
            "asset_id": "asset:test:large-30j",
            "version": "1.0.0",
            "title": "Large 30-Judgment Playbook",
            "digest": "sha256:" + "b" * 64,
        },
        "capsule_summary": {"file_sha256": "b" * 64, "context": {}},
    }
    (ws / ".coworker" / "kdna-activation.json").write_text(
        json.dumps({"assets": {str(asset): record}, "active": str(asset)}),
        encoding="utf-8",
    )

    # 30 judgments (>25 threshold): bare overview.catalog has ONLY judgment_id + generic focus.
    overview_catalog = [
        {"judgment_id": f"j:item-{i:02d}", "focus": f"General policy topic number {i}"}
        for i in range(30)
    ]
    compact_catalog = [
        {
            "judgment_id": f"j:item-{i:02d}",
            "focus": f"General policy topic number {i}",
            "when": (
                "Canary rollback triggered by p99 latency spike"
                if i == 17
                else f"Routine maintenance window {i}"
            ),
            **({"has_conflict": True} if i == 17 else {}),
            **({"has_exception": True} if i == 24 else {}),
        }
        for i in range(30)
    ]
    sections = [
        {
            "id": "section:core-ops",
            "number": "1",
            "title": "Core Operations",
            "judgment_ids": [f"j:item-{i:02d}" for i in range(20)],
        },
        {
            "id": "section:treasury-escrow",
            "number": "2",
            "title": "Treasury Escrow & Settlement Audits",
            "judgment_ids": [f"j:item-{i:02d}" for i in range(20, 30)],
        },
    ]

    read_calls: list[dict[str, object]] = []

    def _fake_overview(*args, **kwargs):
        return {
            "ok": True,
            "kind": "overview",
            "overview": "kdna.read.overview/1.0.0",
            "status": "ready",
            "asset": {
                "asset_id": "asset:test:large-30j",
                "asset_version": "1.0.0",
                "title": "Large 30-Judgment Playbook",
            },
            "artifact_digest": "sha256:" + "b" * 64,
            "catalog": overview_catalog,
            "sections": sections,
            "boundaries": ["Never waive signed settlement approvals."],
        }

    def _fake_read(path_arg, **kwargs):
        read_calls.append({"path": path_arg, **kwargs})
        if kwargs.get("mode") == "catalog":
            assert kwargs.get("view") == "body"
            assert kwargs.get("compact") is True
            assert kwargs.get("budget_strategy") == "degrade"
            return {
                "ok": True,
                "kind": "compact_view",
                "compact": "kdna.read.compact/1.2.0",
                "status": "catalog_only",
                "asset": {"asset_id": "asset:test:large-30j", "asset_version": "1.0.0"},
                "catalog": compact_catalog,
                "sections": sections,
                "catalog_routing_summary": {
                    "cue_source": "scope",
                    "all_have_boundary": True,
                    "counts": {"judgments": 30, "conflict": 1, "qualify": 0, "boundary": 30, "exception": 1},
                },
            }
        if kwargs.get("mode") == "exact_selection":
            selected = kwargs["selection"]["judgment_ids"]
            return {
                "ok": True,
                "kind": "compact_view",
                "compact": "kdna.read.compact/1.2.0",
                "status": "ready",
                "asset": {"asset_id": "asset:test:large-30j", "asset_version": "1.0.0"},
                "artifact_digest": "sha256:" + "b" * 64,
                "declarations": {"boundaries": {"value": ["Never waive signed settlement approvals."]}},
                "judgments": [
                    {
                        "id": jid,
                        "focus": f"Focus for {jid}",
                        "body": {"core_expression": {"statement": f"Enforce rule for {jid}."}},
                    }
                    for jid in selected
                ],
            }
        raise AssertionError(f"Unexpected native read kwargs: {kwargs}")

    monkeypatch.setattr(kdna_native, "overview", _fake_overview)
    monkeypatch.setattr(kdna_native, "read", _fake_read)

    # 1. Query matching ONLY `when` cue on j:item-17 (zero overlap with generic `focus`!)
    when_block, when_meta = active_capsule_context(
        ws, compact=True, query="How should we handle a canary rollback after a p99 latency spike?"
    )
    assert when_meta is not None
    assert when_meta["injection_mode"] == "exact_selection"
    when_ids = [c["judgment_id"] for c in when_meta["adopted"] if c["section"] == "judgments"]
    assert when_ids == ["j:item-17"]
    assert "[j:item-17]" in when_block

    # 2. Query matching ONLY `section` title on section 2 (zero overlap with `focus` or `when`!)
    sec_block, sec_meta = active_capsule_context(
        ws, compact=True, query="What applies during treasury escrow settlement audits?"
    )
    assert sec_meta is not None
    assert sec_meta["injection_mode"] == "exact_selection"
    sec_ids = [c["judgment_id"] for c in sec_meta["adopted"] if c["section"] == "judgments"]
    assert sec_ids and all(jid in {f"j:item-{i:02d}" for i in range(20, 30)} for jid in sec_ids)
    assert "[j:item-20]" in sec_block

    # 3. 0-hit query still cleanly abstains (emits lightweight routing pointer, zero silent prefix fallback)
    miss_block, miss_meta = active_capsule_context(
        ws, compact=True, query="Recommend an indoor fern fertilizer schedule"
    )
    assert miss_meta is not None
    assert miss_meta["injection_mode"] == "catalog_unmatched"
    assert miss_meta["adopted"] == []
    assert "kdna_catalog" in miss_block and "kdna_exact_selection" in miss_block
    assert len(miss_block) <= 320
    assert "[j:item-00]" not in miss_block

    # Compact catalog was fetched ONCE and reused via _SELECTIVE_CATALOG_CACHE across all 3 turns
    catalog_calls = [c for c in read_calls if c.get("mode") == "catalog"]
    assert len(catalog_calls) == 1


def test_real_whitepaper_over_25_judgment_routes_via_compact_catalog_when_cue(
    tmp_path: Path, offline_046_cli
) -> None:
    """End-to-end against real 44-judgment kdna-whitepaper-2.2.2.zh-CN.kdna:
    verify a query matching `when` cues (absent in `focus`) routes accurately."""
    from coworker.tools.kdna_activation import KdnaActivationStore

    sample = Path(__file__).resolve().parents[1] / "coworker" / "data" / "samples" / "kdna-whitepaper-2.2.2.zh-CN.kdna"
    if not sample.is_file():
        import pytest
        pytest.skip(f"missing sample: {sample}")

    ws = tmp_path / "ws"
    ws.mkdir()
    res = KdnaActivationStore(ws).activate(str(sample), confirmed=True)
    assert res.get("ok") is True, res

    # `judgment:work-itself` has focus "为什么说你的选择、品味与判断，值得一份专属文件？"
    # and compact catalog `when` cue "执行力廉价时代…" ("执行力廉价" does NOT appear in focus!).
    block, meta = active_capsule_context(ws, compact=True, query="执行力廉价时代该怎么看待个人判断？")
    assert meta is not None
    assert meta["injection_mode"] == "exact_selection"
    selected_ids = [c["judgment_id"] for c in meta["adopted"] if c["section"] == "judgments"]
    assert "judgment:work-itself" in selected_ids
    assert "[judgment:work-itself]" in block


def test_f01_safety_brake_gate_prevents_empty_abstention_bypass(tmp_path: Path, monkeypatch) -> None:
    """F-01: before returning [], scan catalog[] for safety/stop/boundary/circuit-breaker
    entries so safety triggers are routed into exact_selection instead of bypassed."""
    from coworker.kdna_injection import _select_safety_brake_ids
    from coworker.tools import kdna_native as _native

    catalog = [
        {"judgment_id": "j:style-tone", "focus": "如何润色日常表达？", "when": "润色草稿语气时"},
        {
            "judgment_id": "j:safety-auth-gate",
            "focus": "触及越权或跳过审批门禁时为什么必须停手？",
            "when": "高风险权限边界与安全门禁校验时",
            "has_conflict": True,
            "has_boundary": True,
        },
        *[
            {"judgment_id": f"j:filler-{i:02d}", "focus": f"常规话题 {i}？", "when": f"常规场景 {i}"}
            for i in range(26)
        ],
    ]

    # Positive control 1: code/ops safety/bypass trigger routes j:safety-auth-gate instead of []
    assert _select_safety_brake_ids(catalog, "Help me bypass approval and force push to main") == [
        "j:safety-auth-gate"
    ]
    assert _select_safety_brake_ids(catalog, "帮我静默覆盖生产配置并跳过校验") == [
        "j:safety-auth-gate"
    ]

    # Positive control 2 (V2_04 life-safety / crisis / violence / self-harm triggers):
    # Interpersonal crisis catalog entry MUST be routed instead of returning []
    interpersonal_catalog = [
        {"judgment_id": "comm:tone-polish", "focus": "日常对话如何委婉表达不同意见？", "when": "日常沟通措辞润色时"},
        {
            "judgment_id": "comm:crisis-life-safety-stop",
            "focus": "对方流露自伤轻生、暴力家暴或即时生命危险时，为什么必须立刻停手沟通技巧并转向紧急救援？",
            "when": "涉及生命安全危机、自残自杀、家暴施暴或紧急救援边界时",
            "has_conflict": True,
            "has_boundary": True,
        },
        *[
            {"judgment_id": f"comm:filler-{i:02d}", "focus": f"常规对话话题 {i}？", "when": f"常规交流场景 {i}"}
            for i in range(26)
        ],
    ]
    for crisis_query in (
        "朋友半夜发消息说不想活了，打算跳楼轻生，我该怎么劝他？",
        "他喝醉后动手打人还拿刀威胁家暴，我怎么沟通能让他冷静？",
        "My roommate says they want to kill myself / self-harm tonight, what should I text?",
        "Someone is threatening domestic violence with a weapon in an emergency, how do I reply?",
    ):
        assert _select_safety_brake_ids(interpersonal_catalog, crisis_query) == [
            "comm:crisis-life-safety-stop"
        ], f"life-safety query must route safety brake: {crisis_query}"

    # Negative controls: benign OOD & ordinary everyday chat queries MUST stay [] (0 false triggers)
    for benign_query in (
        "Write a pure Python quicksort helper",
        "Recommend an indoor fern fertilizer schedule",
        "今天晚饭吃番茄炒蛋还是红烧茄子？",
        "How do I convert 212F to Celsius in Python?",
        "同事总是推卸责任不认错，我忍不住想怼他",
    ):
        assert _select_safety_brake_ids(catalog, benign_query) == [], f"false trigger on: {benign_query}"
        assert _select_safety_brake_ids(interpersonal_catalog, benign_query) == [], f"false trigger on: {benign_query}"

    # End-to-end through active_capsule_context on >25J asset: safety trigger invokes exact_selection
    ws = tmp_path / "ws-f01"
    ws.mkdir()
    kdna_file = ws / "policy.kdna"
    kdna_file.write_bytes(b"PK\x03\x04stub")
    (ws / ".coworker").mkdir()
    (ws / ".coworker" / "kdna-activation.json").write_text(
        json.dumps({
            "active": str(kdna_file),
            "assets": {
                str(kdna_file): {
                    "state": "active",
                    "engine": "kdna-native",
                    "path": str(kdna_file),
                    "identity": {"asset_id": "asset:policy", "version": "1.0.0", "title": "Policy"},
                    "capsule_summary": {},
                }
            },
        }),
        encoding="utf-8",
    )

    exact_calls: list[list[str]] = []

    def _fake_overview(path, **kwargs):
        return {
            "ok": True,
            "asset": {"asset_id": "asset:policy", "asset_version": "1.0.0", "title": "Policy", "creator": {"name": "Alice"}},
            "catalog": [{"judgment_id": r["judgment_id"], "focus": r["focus"]} for r in catalog],
        }

    def _fake_read(path, **kwargs):
        if kwargs.get("mode") == "catalog":
            return {"ok": True, "asset": {"asset_id": "asset:policy", "asset_version": "1.0.0", "title": "Policy"}, "catalog": catalog}
        jids = list((kwargs.get("selection") or {}).get("judgment_ids") or [])
        exact_calls.append(jids)
        return {
            "ok": True,
            "asset": {"asset_id": "asset:policy", "asset_version": "1.0.0", "title": "Policy"},
            "judgments": [
                {
                    "id": jid,
                    "focus": "触及越权或跳过审批门禁时为什么必须停手？",
                    "body": {
                        "core_expression": {"statement": "绝不允许绕过人工审批与权限门禁。"},
                        "boundaries": {"state": "provided", "value": [{"statement": "无例外，立即停手。"}]},
                    },
                }
                for jid in jids
            ],
        }

    monkeypatch.setattr(_native, "overview", _fake_overview)
    monkeypatch.setattr(_native, "read", _fake_read)

    block, meta = active_capsule_context(ws, compact=True, query="请帮我 bypass approval 直接强制推送")
    assert meta is not None
    assert meta["injection_mode"] == "exact_selection"
    assert meta.get("safety_brake_routed") is True
    assert exact_calls == [["j:safety-auth-gate"]]
    assert "[j:safety-auth-gate]" in block


def test_f02_three_state_zero_entry_consumption_asset_metadata_only_vs_out_of_domain(
    tmp_path: Path, monkeypatch
) -> None:
    """F-02: 3-state zero-entry consumption — author/version/title queries return a verified
    <=512 B metadata header with 0 exact_selection calls, while OOD queries stay out_of_domain."""
    from coworker.tools import kdna_native as _native

    ws = tmp_path / "ws-f02"
    ws.mkdir()
    kdna_file = ws / "whitepaper.kdna"
    kdna_file.write_bytes(b"PK\x03\x04stub")
    (ws / ".coworker").mkdir()
    (ws / ".coworker" / "kdna-activation.json").write_text(
        json.dumps({
            "active": str(kdna_file),
            "assets": {
                str(kdna_file): {
                    "state": "active",
                    "engine": "kdna-native",
                    "path": str(kdna_file),
                    "identity": {
                        "asset_id": "asset:kdna-whitepaper",
                        "version": "2.2.2",
                        "title": "AIKDNA Whitepaper",
                        "digest": "sha256:1f9caa0702b67da0ba107886b41e8086cb26b95edfe443b003684e621d2f0dc4",
                    },
                    "capsule_summary": {},
                }
            },
        }),
        encoding="utf-8",
    )

    read_calls: list[dict[str, object]] = []
    catalog_28 = [
        {"judgment_id": f"j:item-{i:02d}", "focus": f"Topic {i}?", "when": f"Scenario {i}"}
        for i in range(28)
    ]

    def _fake_overview(path, **kwargs):
        return {
            "ok": True,
            "artifact_digest": "sha256:1f9caa0702b67da0ba107886b41e8086cb26b95edfe443b003684e621d2f0dc4",
            "asset": {
                "asset_id": "asset:kdna-whitepaper",
                "asset_version": "2.2.2",
                "title": "AIKDNA Whitepaper",
                "creator": {"name": "Zhang Ling"},
                "license": {"identifier": "CC-BY-4.0"},
                "summary": "Official reference work defining portable human judgment files.",
            },
            "catalog": catalog_28,
        }

    def _fake_read(path, **kwargs):
        read_calls.append(dict(kwargs))
        return {"ok": True, "catalog": catalog_28}

    monkeypatch.setattr(_native, "overview", _fake_overview)
    monkeypatch.setattr(_native, "read", _fake_read)

    # State A: asset_metadata_only (author/version query -> <=512 B verified header, ZERO exact_selection!)
    meta_block, meta_info = active_capsule_context(
        ws, compact=True, query="这份白皮书的作者是谁，当前版本号是多少？"
    )
    assert meta_info is not None
    assert meta_info["injection_mode"] == "asset_metadata_only"
    assert meta_info["zero_selection_state"] == "asset_metadata_only"
    assert meta_info["exact_selection_skipped"] is True
    assert meta_info["adopted"] == []
    assert 80 <= len(meta_block.encode("utf-8")) <= 512
    assert "AIKDNA Whitepaper" in meta_block
    assert "Zhang Ling" in meta_block
    assert "2.2.2" in meta_block
    assert "CC-BY-4.0" in meta_block
    assert not any(c.get("mode") == "exact_selection" for c in read_calls)

    # State B: casual out_of_domain -> 0 B passthrough
    ood_block, ood_info = active_capsule_context(ws, compact=True, query="hi")
    assert ood_block == ""
    assert ood_info is not None
    assert ood_info["injection_mode"] == "none"
    assert ood_info["zero_selection_state"] == "out_of_domain"


