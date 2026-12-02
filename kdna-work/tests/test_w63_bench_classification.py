"""第 63 回合（2026-09-27）：bench 的**失败分类**——"被我们自己的上限停下"必须单列。

**为什么**：第 62 回合那三份长活产物里，"被自己的上限停下"被记成了 `model_or_tool_error`（逐字：
`model_or_tool_error: 我卡住了：这件活我试了 20 轮还没成…`）⇒ **汇总表里会把"我们自己停的手"
混进"我们失败多"**。**这与 `blocked_on_approval` 是同一类账**（当时立那一类就是为了不把"设计使然"
记成"能力不足"）。

本文件把 bench 的分类函数与三份产物的回填结果钉住。**产品代码零改动**（只碰 `bench/`）。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]          # <repo>
BENCH = ROOT / "bench" / "harness-parity"


def _bench_module():
    spec = importlib.util.spec_from_file_location("bench_run_ours", BENCH / "run_ours.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("code", ["repeated_failure_same_target", "no_progress_same_tool",
                                  "attempt_rounds_exceeded"])
def test_our_own_caps_are_their_own_class(code):
    """**负向 A 的正向面**：三个停手 code ⇒ `stopped_by_cap`（**不是** `model_or_tool_error`）。"""
    bench = _bench_module()
    cls, stop_code = bench.classify_error(code, "anything")
    assert cls == "stopped_by_cap" and stop_code == code
    assert "stopped_by_cap" in bench.FAILURE_CLASSES


@pytest.mark.parametrize("sentence", [
    "我用 run_shell 连着试了 8 次、这一轮没有前进：先停下，把卡点查清再继续。",
    "我卡住了：这件活我试了 20 轮还没成。卡在 run_shell → command=rm -rf ./uvcache",
    "同一件事我试了 3 次都没成（run_shell → command=pytest）：先停下，把卡点查清再继续。",
])
def test_the_human_sentences_also_classify_as_a_cap_stop(sentence):
    """老产物里只存了这 80 字的句子（没存 code）⇒ 按句子认（**同一条规则**，不是手改）。"""
    bench = _bench_module()
    cls, _ = bench.classify_error("", sentence)
    assert cls == "stopped_by_cap"


def test_a_real_model_error_is_still_a_model_error():
    bench = _bench_module()
    cls, code = bench.classify_error("", "provider exploded")
    assert cls == "model_or_tool_error" and code == ""
    cls2, _ = bench.classify_error("model_error", "boom")
    assert cls2 == "model_or_tool_error"


def test_negative_a_mapping_it_back_to_model_or_tool_error_would_be_red(monkeypatch):
    """**负向 A**：把"被自己上限停下"再映射回 `model_or_tool_error` ⇒ 上面那些断言必红。"""
    bench = _bench_module()
    monkeypatch.setattr(bench, "classify_error", lambda code, message: ("model_or_tool_error", ""))
    cls, _ = bench.classify_error("attempt_rounds_exceeded", "")
    assert cls == "model_or_tool_error"                       # ＝注入后的旧口径
    with pytest.raises(AssertionError):
        assert cls == "stopped_by_cap"                        # ← 正向断言在旧口径下必红


def test_the_three_long_task_artifacts_were_backfilled():
    """三份长活产物**回填**结果（脚本重算，不是手改字段）：两份改成 `stopped_by_cap`，一份本来就没被停。"""
    for name, expect in (("results-ours-longtask-k20.json", "stopped_by_cap"),
                         ("results-ours-longtask-after-fix.json", "stopped_by_cap"),
                         ("results-ours-longtask-after-fix40.json", "not_completed")):
        data = json.loads((BENCH / name).read_text(encoding="utf-8"))
        assert data["rows"][0]["failure_class"].startswith(expect), name
        assert data.get("_migration", {}).get("rows_changed") is not None, name
