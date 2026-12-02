"""**W37 · 注入上下文的预算与优先级**（第 102 回合，2026-09-28）。

外部做法：**Claude Code**（单条：**前 200 行 或 25KB，先到先截**）＋ **dsh `agent-instructions`**
（**字节预算** ＋ **广的先丢、最具体的最后才截** ＋ **空链不加**）。顾问另点两条：
**`reserved` 要夹上界**、**判定源用 provider 真 usage**。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker import inject_budget as ib
from coworker.compaction import recent_budget, trigger_tokens
from coworker.server.manager import SessionManager


# ── (iii) 空链不加 ＋ 负向：把空链加进去必须红 ────────────────────────────────


def test_empty_sources_are_not_added_at_all():
    sources = {"system": "S" * 50, "workspace": "   \n\n", "capsule": "C" * 50}

    body, report = ib.fit_injections(sources)

    assert "workspace" not in report["kept"]
    assert report["sources"]["workspace"]["state"] == "empty"
    assert "\n\n\n" not in body                      # **不留空行／不留标题**
    assert body.count("\n\n") == 1                   # 只有两条材料之间的那一个分隔


def test_negative_b_adding_an_empty_chain_must_go_red(monkeypatch):
    """**负向 B**：把"空链"放行 ⇒ "空链不加"这条判据**必须红**。"""

    # **把"空链判据"放行**（就是那个 `if _is_empty(...): continue` 的守卫）
    monkeypatch.setattr(ib, "_is_empty", lambda text: False)
    body, report = ib.fit_injections({"system": "S", "workspace": "   ", "capsule": "C"})

    assert "workspace" in report["kept"]             # 放行后空链**进来了** ⇒
    assert "\n\n   " in body                          # ⇒ 正文里出现了那片空白（原判据红）


# ── (ii) 顺序：广的先丢、最具体的最后才截 ＋ 负向：反过来必须红 ─────────────────


SAMPLE = {"system": "S" * 100, "workspace": "W" * 300, "capsule": "C" * 400,
          "session_refs": "R" * 200}


def test_over_budget_drops_the_broadest_first_and_keeps_the_most_specific():
    body, report = ib.fit_injections(SAMPLE, budget_bytes=600)

    assert report["dropped"] == ["system", "workspace"]      # **最广的先丢**
    assert report["kept"] == ["capsule", "session_refs"]     # **最具体的活到最后**
    assert report["bytes"] <= 600                            # **硬预算**
    assert ib.INJECT_TRUNCATION_NOTE in body                 # 最后那一步是"截"、不是"丢"


def test_negative_a_reversing_the_order_must_go_red(monkeypatch):
    """**负向 A**：把优先级反过来（**先丢最具体的**）⇒ "最具体的活到最后"这条判据**必须红**。"""

    reversed_rank = {name: -index for index, (name, _) in enumerate(ib.INJECT_ORDER)}
    monkeypatch.setattr(ib, "rank_of", lambda name: reversed_rank.get(str(name), 10 ** 6))

    _body, report = ib.fit_injections(SAMPLE, budget_bytes=600)

    assert "session_refs" in report["dropped"]               # 最具体的被丢了 ⇒
    with pytest.raises(AssertionError):
        assert report["kept"][-1] == "session_refs"          # ⇒ 原判据当场红


def test_under_budget_keeps_everything_in_priority_order():
    body, report = ib.fit_injections(SAMPLE)

    assert report["dropped"] == [] and report["truncated"] == []
    assert body.index("S" * 100) < body.index("C" * 400) < body.index("R" * 200)


# ── 单条口径：前 200 行 或 25,600 字节，先到先截 ──────────────────────────────


def test_per_source_cut_is_first_200_lines_or_25600_bytes():
    long_lines = "\n".join(f"line {i}" for i in range(500))
    body, report = ib.fit_injections({"capsule": long_lines})

    assert ib.INJECT_MAX_LINES_PER_SOURCE == 200 and ib.INJECT_SOURCE_MAX_BYTES == 25_600
    assert body.count("\n") == ib.INJECT_MAX_LINES_PER_SOURCE - 1 + 1   # 200 行 ＋ 记号那行
    assert ib.INJECT_TRUNCATION_NOTE in body
    assert "capsule" in report["truncated"]


# ── (iv) `reserved` 夹上界：未夹时的对照读数 ────────────────────────────────


def test_reserved_is_clamped_and_the_unclamped_number_is_reported():
    usable, report = ib.usable_tokens(2000, 4000)

    assert report["reserved_clamped"] == 1000            # 夹到窗口的一半
    assert usable == 1000                                # ⇒ **usable 不会是 0**
    assert report["unclamped_usable"] == -2000           # **未夹时的对照读数：负数**


def test_recent_budget_never_goes_to_zero_even_for_tiny_windows():
    for window in (500, 2000, 8000, 200000):
        assert recent_budget(trigger_tokens(window)) > 0


# ── (v) 判定源＝provider 真 usage ──────────────────────────────────────────


def test_compaction_decision_prefers_provider_usage_over_the_estimate(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "state")
    engine = manager.get_engine("usage-src", agent="cowork", workspace=str(ws))

    engine._last_context_tokens = 12_345                  # provider 报的那份
    engine._compaction_due()
    assert engine._last_context_tokens_source == "provider"

    engine._last_context_tokens = None
    engine._compaction_due()
    assert engine._last_context_tokens_source == "estimate"   # 兜底也要**留痕**


def test_default_is_off_so_injection_assembly_is_unchanged(tmp_path):
    """**第 113 件把默认翻成"开"**（大注入批次两趟都不降）⇒ 这一条测的是**没超预算时逐字不变**：
    一份小 `AGENTS.md` 照样原样进提示（**不裁**）——预算是**兜底**，不是日常刀口。"""

    ws = tmp_path / "ws2"
    ws.mkdir()
    (ws / "AGENTS.md").write_text("workspace conventions here\n", encoding="utf-8")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "state2")
    engine = manager.get_engine("no-budget", agent="cowork", workspace=str(ws))

    instructions = str(engine._current_instructions or "")
    assert "workspace conventions here" in instructions
    assert ib.INJECT_TRUNCATION_NOTE not in instructions
