"""**W40 · 稳定前缀与缓存标记**（第 104 回合，2026-09-28）。

**外部对照**：opencode 的 prompt caching 默认开、tools 字母序、`applyCaching` 前 2 条 system ＋ 后 2 条非 system。
**本件只做两件事**：**把前缀钉成可复算的字节**（＋一条"连跑两趟 diff 为空"的读数）与
**登记缓存标记的能力表**（**形状逐字照外部那张表，不许自造**）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.cache_policy import (AUTOMATIC_PREFIX_FAMILIES, MARKER_BY_FAMILY, canonical_tools,
                                   family_of, marker_for, prefix_payload)
from coworker.server.manager import SessionManager


def _engine(tmp_path: Path, name: str, **cfg):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text(
        "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    return manager.get_engine(name, agent="cowork", workspace=str(ws))


# ── (b) 稳定前缀：连跑两趟逐字相同 ──────────────────────────────────────────


def test_prefix_is_byte_identical_across_two_consecutive_requests(tmp_path):
    engine = _engine(tmp_path, "stable")

    first = prefix_payload(engine._outbound_tools() or [], engine._current_instructions or "")
    second = prefix_payload(engine._outbound_tools() or [], engine._current_instructions or "")

    assert first == second                       # **diff 为空**
    assert len(first) > 1_000                    # 而且是**真的那份前缀**（不是空串）


def test_negative_a_perturbing_the_order_changes_the_prefix_bytes(tmp_path):
    """**负向 A**：把 tools 顺序动一下 ⇒ 前缀字节**就变了** ⇒ 上面那条"diff 为空"**会红**。"""

    engine = _engine(tmp_path, "perturb")
    tools = engine._outbound_tools() or []
    baseline = prefix_payload(tools, engine._current_instructions or "")

    shuffled = list(reversed(tools))
    assert prefix_payload(shuffled, engine._current_instructions or "") != baseline
    with pytest.raises(AssertionError):
        assert prefix_payload(shuffled, "") == baseline


# ── `stable_prefix` 开关：字母序、且一件不删 ────────────────────────────────


def test_stable_prefix_flag_sorts_tools_and_keeps_all_94(tmp_path):
    """**同批迁移（第 181 件）**：默认翻成 `codemode` 之后，这一条改成**显式 `eager` 那一档**——
    它测的是**`stable_prefix` 的"顺序"**（注册顺序 vs 字母序），**不是装载档**；**断言一字未动**。"""
    off = _engine(tmp_path, "off", tool_loading='"eager"')
    on = _engine(tmp_path, "on", tool_loading='"eager"', stable_prefix="true")

    names_off = [s["function"]["name"] for s in (off._outbound_tools() or [])]
    names_on = [s["function"]["name"] for s in (on._outbound_tools() or [])]

    assert names_off == [s.name for s in off.registry._tools.values()]      # **默认＝注册顺序**
    assert names_on == sorted(names_on)                                     # **开了＝字母序**
    assert names_on != names_off                                            # 确实换了序
    assert len(names_on) == len(names_off) == 97                            # **一件不删**（含取回那件 ＋ find_symbol ＋ office_document）


def test_canonical_tools_is_idempotent_and_dedupes():
    schemas = [{"function": {"name": "b"}}, {"function": {"name": "a"}},
               {"function": {"name": "a"}}, {"function": {"name": ""}}]

    once = canonical_tools(schemas)

    assert [s["function"]["name"] for s in once] == ["a", "b"]              # 排序 ＋ 去重 ＋ 丢无名
    assert canonical_tools(once) == once                                    # **幂等**


# ── 缓存标记：**形状逐字照外部那张表**，且**不自己发明** ────────────────────


def test_marker_table_matches_the_external_shapes_verbatim():
    assert MARKER_BY_FAMILY["anthropic"]["field"] == "cache_control"
    assert MARKER_BY_FAMILY["anthropic"]["value"] == {"type": "ephemeral"}
    assert MARKER_BY_FAMILY["openrouter"]["field"] == "cache_control"       # 与 anthropic 同
    assert MARKER_BY_FAMILY["bedrock"]["field"] == "cachePoint"
    assert MARKER_BY_FAMILY["bedrock"]["value"] == {"type": "default"}
    assert MARKER_BY_FAMILY["openai-compatible"]["field"] == "cache_control"
    assert MARKER_BY_FAMILY["copilot"]["field"] == "copilot_cache_control"
    assert MARKER_BY_FAMILY["alibaba"]["field"] == "cache_control"
    assert set(MARKER_BY_FAMILY) == {"anthropic", "openrouter", "bedrock", "openai-compatible",
                                     "copilot", "alibaba"}


def test_negative_b_unknown_families_get_no_marker_invented():
    """**负向 B**：能力表里没有的家族 ⇒ **不许自己发明标记**（返回 None ＋ 明说原因）。"""

    marker, why = marker_for("some-vendor-nobody-knows")

    assert marker is None and "不在能力表里" in why
    with pytest.raises(AssertionError):
        assert marker == {"type": "ephemeral"}          # **凭空造一个标记 ⇒ 当场红**


def test_automatic_prefix_families_need_no_marker():
    marker, why = marker_for("deepseek")                # **我们跑批用的那家**

    assert marker is None and "自动" in why
    assert "deepseek" in AUTOMATIC_PREFIX_FAMILIES
    assert family_of("deepseek:deepseek-v4-flash") == "deepseek"     # `provider:model` 也认


def test_marker_is_returned_for_the_families_that_document_it():
    for family in ("anthropic", "openrouter", "bedrock", "copilot", "alibaba"):
        marker, why = marker_for(family)
        assert marker is not None and "能力表" in why
    assert marker_for("anthropic")[0]["field"] == "cache_control"
