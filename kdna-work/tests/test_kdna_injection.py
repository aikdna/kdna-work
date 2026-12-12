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

from coworker.kdna_injection import active_capsule_context, classify_injection_intent  # noqa: E402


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

    sample = Path(__file__).resolve().parents[1] / "coworker" / "data" / "samples" / "kdna-whitepaper-2.1.0.zh-CN.kdna"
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
