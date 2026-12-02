"""第 189 件：**跑批驱动的默认档必须跟随产品出厂档**（把"跑错档"从"人的记忆"变成"机器的默认"）。

**为什么**：第 187 件第一次跑整批**漏了 `--tool-loading codemode`**，而驱动的 CLI 默认写死 `eager`、
产品出厂档是 `codemode` ⇒ 那两趟跑成了 **eager 档**（`2,052,570` tokens，**不算成绩**）。
**根因＝"驱动的默认"与"产品的出厂档"不一致 ⇒ "忘传参数"必然会再发生。**

**本文件钉住的**（零凭据：不起批、不调模型、不联网）：
① 不传 `--tool-loading` ⇒ 驱动实际用的档 **== `Config().tool_loading`**；
② `--tool-loading` 的 argparse `default` **不是写死的档**（必须 `None` ＝ "跟出厂档"）；
③ **负向**：**任何"写死一个档"的驱动**，只要出厂档跟它不一样，**同一断言必红**。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]          # <repo>
BENCH = ROOT / "bench" / "harness-parity"


def _bench_module():
    spec = importlib.util.spec_from_file_location("bench_run_ours_w189", BENCH / "run_ours.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _follows(run_ours, resolver):
    """把出厂档**临时模拟**成两个值，看"不传参时用的档"跟不跟得住。"""

    real = run_ours.factory_tool_loading
    out = []
    try:
        for pretend in ("eager", "codemode"):
            run_ours.factory_tool_loading = (lambda value=pretend: value)
            out.append(resolver(None) == pretend)
    finally:
        run_ours.factory_tool_loading = real
    return out


# ── ① 正向：不传参 == 产品出厂档（真读）────────────────────────────────────────


def test_no_flag_means_the_product_factory_default():
    """**不传 `--tool-loading` ⇒ 实际档 == `Config().tool_loading`**（这条就是那格"跑错档"的对偶）。"""

    from coworker.config import Config

    run_ours = _bench_module()
    assert run_ours.resolve_tool_loading(None) == Config().tool_loading
    assert run_ours.resolve_tool_loading("") == Config().tool_loading     # 空串也算"没传"
    # 出厂档今天就是 `codemode`（第 181 件翻）——**这条会在产品再翻档时自动跟着变**。
    assert Config().tool_loading == "codemode"


def test_explicit_flag_is_respected():
    """**传了就尊重**（不覆盖显式值）：`--tool-loading eager` ⇒ 用 `eager`。"""

    run_ours = _bench_module()
    assert run_ours.resolve_tool_loading("eager") == "eager"
    assert run_ours.resolve_tool_loading("codemode_nosearch") == "codemode_nosearch"


# ── ② default 不是写死的档 ───────────────────────────────────────────────────


def test_the_argparse_default_is_not_a_pinned_value():
    """`--tool-loading` 的 `default` 必须 `None`（＝"跟出厂档"）—— **⛔ 不许再写死一个档**。"""

    run_ours = _bench_module()
    assert run_ours._default_of("--tool-loading") is None


# ── ③ 跟随性 ＋ **负向（必红）** ──────────────────────────────────────────────


def test_the_driver_follows_the_factory_in_both_directions():
    """**跟随**：出厂档模拟成 `eager`／`codemode` 两个值 ⇒ 我们的驱动**两个都跟着**。"""

    run_ours = _bench_module()
    assert _follows(run_ours, run_ours.resolve_tool_loading) == [True, True]


@pytest.mark.parametrize("pinned", ["eager", "codemode"])
def test_negative_a_pinned_driver_goes_red_when_the_factory_moves(pinned):
    """**负向**：一个把档**写死**的驱动（＝第 189 件之前的样子），只要出厂档跟它不一样 ⇒ **必红**。

    * 写死 `eager` × 出厂档 `codemode` ⇒ 红（**这正是第 187 件那次"跑错档"**）；
    * 写死 `codemode` × 出厂档 `eager` ⇒ 也红（**反方向**：产品若哪天翻回去，驱动也得跟着走）。
    """

    run_ours = _bench_module()

    def hardcoded(requested):
        return requested or pinned            # ← **写死的驱动默认**

    assert _follows(run_ours, hardcoded) == [pinned == "eager", pinned == "codemode"]
    # **真的红一次**（不是嘴上说）：把出厂档固定成"另一个值"，那条断言必须抛 `AssertionError`。
    other = "codemode" if pinned == "eager" else "eager"
    real = run_ours.factory_tool_loading
    try:
        run_ours.factory_tool_loading = (lambda value=other: value)
        with pytest.raises(AssertionError):
            assert hardcoded(None) == run_ours.factory_tool_loading()
    finally:
        run_ours.factory_tool_loading = real
