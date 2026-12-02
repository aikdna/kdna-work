"""第 192 件（W29 候选 **A1**）：给 **`file_equals_rstrip` 那条闸门补一条常设负向**。

**为什么要有它**：第 191 件的 W29 归因报告把 **T5「末尾换行」**那个失败形状判成 **"已根治"**
（第 149 件落地 `file_equals_rstrip`；**w≥149 的产物里该形状 0 条**）。
但 **全仓 `grep file_equals_rstrip`：这条判据分支此前没有任何测试** ⇒ **"已根治"只靠一次性真跑撑着**。

**口径（顾问 W29 原话）**：**把那条闸门的负向去掉 ⇒ 该失败形状必须重现** ⇒
**这条负向本身就是"根治"的证据**。本文件把它**钉成常设用例**（进 `make test`，被
`scripts/check_engine_tests_sweep.py` 扫到）。

**⛔ 本件不改判据本体**（`file_equals_rstrip` 一处不动）；**⛔ 不改产品**；
**摘闸门只用进程内 monkeypatch**（跑完仓里干净）。
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]          # <repo>
BENCH = ROOT / "bench" / "harness-parity"


def _run_ours():
    if str(BENCH) not in sys.path:
        sys.path.insert(0, str(BENCH))
    return importlib.import_module("run_ours")


#: **闸门**：第 149 件那条判据（题面里写的期望值是**带末尾换行的** `v2.4.1\n`）。
GATE_SPEC = {"kind": "file_equals_rstrip", "path": "version.txt", "text": "v2.4.1\n"}
#: 当时那个产出物的**逐字内容**（由历史产物的 `check` 文本反推）：**没有末尾换行**。
NO_NEWLINE = "v2.4.1"
#: 历史产物里那条 `check` 文本**逐字**（＝闸门摘掉后必须重现的那一串）。
LEGACY_WHY = "version.txt 逐字='v2.4.1'"


def _make_artifact(tmp_path: Path, text: str) -> Path:
    (tmp_path / "version.txt").write_text(text, encoding="utf-8")
    return tmp_path


def _remove_the_gate(monkeypatch) -> None:
    """**把闸门摘掉**：`file_equals_rstrip` 回落成第 149 件之前的**严格 `file_equals`**。

    **进程内 monkeypatch**（⛔ 仓里不留改动）：只拦规格、其余原样丢给真实现 ——
    所以这不是"提前返回/跳过"，而是**真的把那条闸门拿掉**。
    """

    run_ours = _run_ours()
    real = run_ours.check_outcome

    def blind(workspace, spec, answer, trace):
        if isinstance(spec, dict) and spec.get("kind") == "file_equals_rstrip":
            spec = {**spec, "kind": "file_equals"}      # ← 闸门摘掉
        return real(workspace, spec, answer, trace)

    monkeypatch.setattr(run_ours, "check_outcome", blind)


# ── ① 正向：**有闸门 ⇒ 通过**（T5 那个产出物今天不该再被判错）─────────────────────


def test_positive_the_gate_passes_the_t5_shape(tmp_path):
    """**正向**：重建 T5 那种**没有末尾换行**的产出物 ⇒ **今天通过**（`kind == "ok"`）。"""

    run_ours = _run_ours()
    workspace = _make_artifact(tmp_path, NO_NEWLINE)
    ok, why, kind = run_ours.check_outcome(workspace, GATE_SPEC, "", [])
    assert ok is True, why
    assert kind == "ok"
    assert "去尾空白逐字='v2.4.1'" in why


# ── ② 负向：**去掉闸门 ⇒ 该失败形状必须重现**（逐字同历史）────────────────────────


def test_negative_without_the_gate_the_shape_comes_back(tmp_path, monkeypatch):
    """**负向（真跑）**：同一份产出物、**同一份规格**，**只把闸门摘掉**
    ⇒ **不通过**、`kind == "assertion_failed"`、`why` **与历史产物里的 `check` 文本逐字相同**。"""

    run_ours = _run_ours()
    workspace = _make_artifact(tmp_path, NO_NEWLINE)

    ok_before, _, _ = run_ours.check_outcome(workspace, GATE_SPEC, "", [])   # 闸门在
    assert ok_before is True

    _remove_the_gate(monkeypatch)
    ok_after, why_after, kind_after = run_ours.check_outcome(workspace, GATE_SPEC, "", [])
    assert ok_after is False
    assert kind_after == "assertion_failed"
    assert why_after == LEGACY_WHY, why_after


def test_negative_fires_red_when_the_gate_is_absent(tmp_path, monkeypatch):
    """**贴红的那一次**：闸门摘掉以后，**"它应当通过"这条断言必须真的红**（证明钉有牙）。"""

    run_ours = _run_ours()
    workspace = _make_artifact(tmp_path, NO_NEWLINE)
    _remove_the_gate(monkeypatch)
    ok, why, _kind = run_ours.check_outcome(workspace, GATE_SPEC, "", [])
    with pytest.raises(AssertionError):
        assert ok, f"闸门在的时候这里应当通过；摘掉闸门后这里必须红（why={why}）"


# ── ③ ⛔ 闸门**没有把判据改松**：非"末尾空白"的差异**仍然必须红** ────────────────────


@pytest.mark.parametrize("content, note", [
    ("v2.4.0\n", "版本号真的不一样"),
    ("v2.4.1 extra\n", "多了一截正文"),
    ("x\nv2.4.1\n", "前面多了一行"),
])
def test_the_gate_only_forgives_trailing_whitespace(tmp_path, content, note):
    """**只忽略末尾空白、其余仍逐字比**（⛔ 不是"放宽判据"）：`{note}` ⇒ **仍然红**。"""

    run_ours = _run_ours()
    workspace = _make_artifact(tmp_path, content)
    ok, why, kind = run_ours.check_outcome(workspace, GATE_SPEC, "", [])
    assert ok is False, f"{note}: 不该通过（why={why}）"
    assert kind == "assertion_failed"


def test_the_gate_forgives_trailing_whitespace_as_the_code_says(tmp_path):
    """**闸门口径的现状（如实钉住）**：它忽略的是**文件末尾的空白**（`rstrip()`），
    **⛔ 不是"只忽略那个换行"** —— `"v2.4.1 \\n"`（数字后带一个空格）**也**被豁免。

    **这与实现自己的注释一致**（`run_ours.py`：*只忽略文件末尾的空白（`rstrip()`）*）——
    本件**只钉现状、⛔ 不改判据**；若 commander 想把口径收成"只忽略换行"⇒ **另发件**。
    """

    run_ours = _run_ours()
    workspace = _make_artifact(tmp_path, "v2.4.1 \n")
    ok, why, kind = run_ours.check_outcome(workspace, GATE_SPEC, "", [])
    assert ok is True, why
    assert kind == "ok"


# ── ④ 与**录制夹具**呼应：真产出物（带换行）今天**过** ────────────────────────────


def test_the_recorded_fixture_passes_with_todays_gate():
    """**真产出物**（`replays/w150/records/T5/artifacts`）走**今天**的判据 ⇒ **通过**。"""

    run_ours = _run_ours()
    record = BENCH / "replays" / "w150" / "records" / "T5"
    spec = json.loads((record / "record.json").read_text(encoding="utf-8"))["check"]
    ok, why, kind = run_ours.check_outcome(record / "artifacts", spec, "", [])
    assert ok is True, why
    assert kind == "ok"
    # 录制里那份产出物**是带换行的** —— 与上面"重建的无换行版"合起来，正好把这条闸门的两边都钉住。
    assert (record / "artifacts" / "version.txt").read_text(encoding="utf-8") == "v2.4.1\n"
