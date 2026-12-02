"""**门族 runner**（`scripts/run_python_gates.py`）进测试套 —— 第 74 回合。

背景（实锤）：`make lint` 里的 `check_*.py` 是**顺序执行**的，`make` 在**第一条红处就停** ⇒
排在后面的门**一次都没跑过**。第 72 件顺手查出的那条既有红（`check_session_contract.py`：
代码里 `PROJECT_PAUSED` 进了 `REFUSAL_HTTP`、契约 JSON 没跟上，**自 `44699c32`（第 45 回合）起就在红**）
正是这么活了 29 个回合：它把 `check_i18n.py` 与 `check_upstream_drift.py` 一起挡在后面，
而本地每一轮的门清单里**根本没有 `make lint`**。

本文件把 runner 的两条性质钉成断言：
  ① **不在第一条红处停**（两条红 ⇒ **两条都被点名**；后面那条不许"没跑过"）；
  ② **红了点名到脚本 ＋ 那条门自己的失败首行**（看见"是哪条门、为什么"）。
负向（注入式）＝ 塞一条假的红门 ⇒ 必须红并点名；再塞第二条 ⇒ 两条都要出现。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import run_python_gates as runner  # noqa: E402


def _fake(results: dict[str, tuple[int, str]]):
    """注入式 runner：按 gate 名字返回预设的 (退出码, 输出)，并记下**跑过哪些**。"""

    seen: list[str] = []

    def run(gate: str) -> tuple[int, str]:
        seen.append(gate)
        return results.get(gate, (0, "✓ 绿"))

    return run, seen


def test_all_green_reports_every_gate_and_exits_zero():
    run, seen = _fake({})
    lines: list[str] = []
    code, rows = runner.run_gates(["a.py", "b.py", "c.py"], runner=run, out=lines.append)

    assert code == 0 and [row["gate"] for row in rows] == ["a.py", "b.py", "c.py"]
    assert seen == ["a.py", "b.py", "c.py"]           # **每一条门都跑过**
    assert any("门族全绿（3 条" in line for line in lines)


def test_negative_a_red_first_gate_does_not_hide_the_rest():
    """**负向（核心）**：第一条红 ⇒ 后面的门**照样跑**，并且**红的那条被点名**。"""

    run, seen = _fake({"a.py": (1, "✗ 门红：拒绝码/状态码不一致")})
    lines: list[str] = []
    code, rows = runner.run_gates(["a.py", "b.py", "c.py"], runner=run, out=lines.append)

    assert code == 1
    assert seen == ["a.py", "b.py", "c.py"]           # **没在第一条红处停**
    assert any(line.startswith("✗ a.py") and "拒绝码/状态码不一致" in line for line in lines)
    assert any("红了 1 条" in line and "a.py" in line for line in lines)


def test_negative_b_two_reds_are_both_named():
    """**负向**：两条红 ⇒ **两条都被点名**（这正是"红了没人知道"的反面）。"""

    run, _seen = _fake({"a.py": (1, "✗ 门红 A"), "c.py": (2, "MISMATCH: 契约漂了")})
    lines: list[str] = []
    code, _rows = runner.run_gates(["a.py", "b.py", "c.py"], runner=run, out=lines.append)

    assert code == 1
    joined = "\n".join(lines)
    assert "✗ a.py" in joined and "✗ c.py" in joined
    assert "MISMATCH: 契约漂了" in joined               # 失败首行**原样**带出来
    assert "红了 2 条" in joined and "a.py" in joined and "c.py" in joined


def test_the_real_family_is_the_same_one_make_lint_runs():
    """门族清单与 `make lint` 末尾那一串**同一族**（本件只加"逐条跑完＋点名"，不另立一套门）。"""

    makefile = (Path(__file__).resolve().parents[2] / "Makefile").read_text(encoding="utf-8")
    lint_block = makefile.split("lint:", 1)[1].split("lint-gui:", 1)[0]
    for gate in runner.GATES:
        assert gate in lint_block, f"{gate} 不在 make lint 里"
        # **第 123 件的例外**：引擎面 sweep **故意只在 runner 侧**（`make test`）跑——
        # 与 `make lint` 那边的同一条门去重（一跳只跑一次），且 `make` 会在第一条红处停、
        # 排尾巴里会被前面任何一条红挡掉。它必须在 `make lint` 里**留名**（注释里点名），
        # 不许静默消失。
        if gate == "scripts/check_engine_tests_sweep.py":
            assert "check_engine_tests_sweep.py" in lint_block, "sweep 必须在 make lint 里留名"
            continue
        assert f"$(PYTHON) {gate}" in lint_block or gate in lint_block
    # 也确认它确实被接进了 `make test`（＝每天都跑的入口）。
    test_block = makefile.split("\ntest:", 1)[1].split("\nbench:", 1)[0]
    assert "scripts/run_python_gates.py" in test_block
