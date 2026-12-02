"""第 190 件：**两边同表** —— `run_ours`（我们侧）与 `run_opencode`（对照侧）的「出厂档」表头/字段
**同一套措辞、同一组字段名**（⛔ 不许一边写"档"、一边写"mode"）。

**依据**：顾问 04:4x「**以后每张表头都写"出厂档＝…"**」＋ 第 189 件把**我们侧**修好；
**对照侧根本没有"装载档／目录预算"这套旋钮** ⇒ **如实写"无对应物"**（带一条说明），
**⛔ 不许编一个档装作有**。

**本文件钉住的**（零凭据：不跑模型、不调 opencode、不联网）：
① 两边的表头/字段**出自同一个函数**（同源，不可能各说各话）；
② 字段名**逐个相同**（含 `tool_loading_note`）；③ 对照侧**如实写"无对应物"**；
④ **负向**：把出厂档**写死成字符串**的表头，出厂档一动就**跟不上** ⇒ 必红。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]          # <repo>
BENCH = ROOT / "bench" / "harness-parity"


def _ours():
    # **按真名 `run_ours` 载入**：`run_opencode` 里那句 `from run_ours import …` 才会**复用同一个
    # 模块对象**（"同源"那条断言才有意义——两边必须是**同一个函数对象**，不是两份拷贝）。
    if str(BENCH) not in sys.path:
        sys.path.insert(0, str(BENCH))
    return importlib.import_module("run_ours")


def _opencode():
    _ours()                                   # 先把 `run_ours` 放进 `sys.modules`
    return importlib.import_module("run_opencode")


# ── ① 同源：两边的表头/字段出自同一个函数 ─────────────────────────────────────


def test_both_sides_use_the_same_shared_helper():
    """两边拿到的 `factory_header_line` / `tool_loading_fields` **是同一个函数对象**（同源）。"""

    ours, other = _ours(), _opencode()
    assert other.factory_header_line is ours.factory_header_line
    assert other.tool_loading_fields is ours.tool_loading_fields


# ── ② 字段名逐个相同 ────────────────────────────────────────────────────────


def test_field_names_are_identical_on_both_sides():
    """**两边同表**：同一组字段名（含 `tool_loading_note``）——比对表再也不会各说各话。"""

    ours = _ours()
    mine = ours.tool_loading_fields("codemode", requested=None, side="ours")
    theirs = ours.tool_loading_fields(None, side="opencode")
    assert sorted(mine) == sorted(theirs)
    assert sorted(mine) == ["tool_loading", "tool_loading_factory", "tool_loading_is_factory",
                            "tool_loading_note", "tool_loading_requested"]


def test_the_header_wording_is_one_shared_string():
    """两边表头**同源**：`出厂档＝…` 那一段**逐字相同**（含**今天的出厂档与预算**）。"""

    ours = _ours()
    line_a = ours.factory_header_line("codemode", side="ours")
    line_b = ours.factory_header_line(None, side="opencode")
    assert line_a.split("；")[0] == line_b.split("；")[0]
    assert line_a.startswith("出厂档＝tool_loading=")
    # **读的是产品现值**（⛔ 不是写死的字符串）：产品再翻档，两边一起动。
    assert ours.factory_tool_loading() in line_a
    assert f"{ours.factory_budget_tokens():,}" in line_a


# ── ③ 对照侧**如实写"无对应物"**（⛔ 不许编一个档）───────────────────────────────


def test_the_opencode_side_declares_no_counterpart():
    """对照侧**没有**那套旋钮 ⇒ 表头写"无对应物"、四个字段全 `None`、另带一条**说明为什么**。"""

    ours = _ours()
    line = ours.factory_header_line(None, side="opencode")
    fields = ours.tool_loading_fields(None, side="opencode")
    assert "无对应物" in line
    assert [fields["tool_loading"], fields["tool_loading_factory"],
            fields["tool_loading_requested"], fields["tool_loading_is_factory"]] == [None] * 4
    assert "无对应物" in fields["tool_loading_note"]
    assert "opencode" in fields["tool_loading_note"]


def test_the_opencode_driver_wires_the_shared_helpers():
    """**接线钉住**：对照侧的驱动**真的用了**这两个共享函数（表头一行 ＋ 产物字段一组）。"""

    source = (BENCH / "run_opencode.py").read_text(encoding="utf-8")
    assert "factory_header_line(None, side=\"opencode\")" in source
    assert "**tool_loading_fields(None, side=\"opencode\")" in source


# ── ④ 负向：写死的表头 ⇒ 出厂档一动就必红 ────────────────────────────────────


def test_negative_a_hardcoded_header_goes_stale(monkeypatch):
    """**负向**：一个把出厂档**写死成字符串**的表头，出厂档一动它就跟不上 ⇒ **必红**。"""

    ours = _ours()

    def hardcoded() -> str:
        # ← 写死的表头（＝第 189 件之前那种"人的记忆"）
        return "出厂档＝tool_loading=codemode（目录预算 1,000）／--approver once；本趟=…"

    # 出厂档**不动**时：写死的表头看起来"对"（这正是它危险的地方）。
    live = ours.factory_header_line("codemode", side="ours")
    assert hardcoded().split("；")[0] == live.split("；")[0]

    # 出厂档**一动**（临时 monkeypatch，⛔ 仓里不留改动）⇒ 写死的表头跟不住 ⇒ 红。
    monkeypatch.setattr(ours, "factory_tool_loading", lambda: "eager")
    live = ours.factory_header_line("eager", side="ours")
    with pytest.raises(AssertionError):
        assert hardcoded().split("；")[0] == live.split("；")[0]

    # 而**同源**的表头（真货）**跟得住**：两边仍然逐字相同。
    assert ours.factory_header_line("eager", side="ours").split("；")[0] == \
        ours.factory_header_line(None, side="opencode").split("；")[0]
