"""**"声明了但没消费者"闸门**（`scripts/check_declared_consumers.py`）进测试套 —— 第 77 回合。

同一形状**已经复发两次**（第 75：hook 名字在、emit 点缺；第 76：隔离区能建、执行路径从不读它）
⇒ 按纪律上机器闸门。这里把闸门的三条判据与两条负向钉成 pytest：
  R1 每个 hook 点名至少一处消费者（**直接调用或经接力函数**）；
  R2 已知空转清单**只许缩**（清单里的名字有了消费者 ⇒ 红）；
  R3 面表：`TaskRecord.isolation` 必须**在执行路径里被读**（第 76 件接线的那一处）。
负向（注入式）：A 删掉一处消费者 ⇒ 红并**点名到那一处**；B 正常新增声明面＋消费者 ⇒ **不许误报**。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import check_declared_consumers as gate  # noqa: E402


def _points():
    from coworker.hooks import HOOK_POINTS

    return list(HOOK_POINTS)


def test_r1_r2_r3_hold_on_the_real_tree():
    """真仓：每个 hook 点名都有消费者（除已知空转 6 个）、空转清单没过期、面表接线在。"""

    sources = gate.py_files()
    problems, hits = gate.check(sources, _points())
    assert problems == [], problems
    idle = [name for name, where in hits.items() if not where]
    assert sorted(idle) == sorted(gate.KNOWN_IDLE)
    # 两处**经接力函数**的消费者必须被认出来（这是本闸门最容易写漏的一半）。
    assert any("relay:_emit_approval_hook" in where for where in hits["approval_request"])
    assert any("relay:_publish_state_change" in where for where in hits["project_paused"])
    # 面表那一条也在（isolation 被执行路径读过）。
    assert gate.check_face_rules(sources) == []


def test_negative_a_removing_a_consumer_names_that_face():
    """**负向 A**：把 `approval_request` 的消费者删掉 ⇒ 红，且**点名到那一处**。"""

    sources = dict(gate.py_files())
    engine = "coworker/engine.py"
    sources[engine] = sources[engine].replace('"approval_request"', '"approval_request_GONE"')
    problems, _hits = gate.check(sources, _points())
    named = [p for p in problems if p.startswith("DEAD_DECLARATION") and "approval_request" in p]
    assert named, problems


def test_negative_a_removing_the_isolation_reader_is_named_too():
    """**负向 A（面表那一条）**：把执行路径里那次"读 isolation"去掉 ⇒ 红，点名到面。"""

    sources = dict(gate.py_files())
    manager = "coworker/server/manager.py"
    before = sources[manager]
    assert "isolation_path" in before
    sources[manager] = before.replace(
        'isolation_path = str((getattr(task, "isolation", None) or {}).get("path") or "")',
        'isolation_path = ""   # 注入：这一处不再读那格坐标',
    )
    assert sources[manager] != before
    problems = gate.check_face_rules(sources)
    assert any(p.startswith("DEAD_DECLARATION") and "TaskRecord.isolation" in p for p in problems), problems


def test_negative_b_a_fresh_declaration_with_a_consumer_is_not_flagged():
    """**负向 B**：正常新增一个声明面**并且同时加了消费者** ⇒ 不许误报。"""

    sources = dict(gate.py_files())
    sources["coworker/_w77_probe.py"] = (
        'def fire(registry):\n    registry.run_async("w77_brand_new_point", {})\n'
    )
    problems, hits = gate.check(sources, [*_points(), "w77_brand_new_point"])
    assert not any("w77_brand_new_point" in p for p in problems), problems
    assert hits["w77_brand_new_point"], "新加的消费者必须被认出来"


def test_r2_stale_idle_entry_goes_red():
    """**R2**：清单里的名字一旦有了消费者 ⇒ 红（清单只许缩，不许当挡箭牌）。"""

    sources = dict(gate.py_files())
    # 第 78 回合同批迁移：`turn_start` 那一项**已经接线并从清单里删掉**了，所以这条注入改用
    # **仍在清单里**的 `session_start`（判据一字未改：清单里的名字有了消费者就必须红）。
    sources["coworker/_w77_probe2.py"] = (
        'def fire(registry):\n    registry.run_async("session_start", {})\n'
    )
    problems, _hits = gate.check(sources, _points())
    assert any(p.startswith("STALE_IDLE_ENTRY") and "session_start" in p for p in problems), problems


def test_the_gate_runs_in_the_same_family_as_make_lint_and_make_test():
    """接进**既有入口**（不新造第二套）：`make lint` 与 `scripts/run_python_gates.py` 都在里面。"""

    makefile = (Path(__file__).resolve().parents[2] / "Makefile").read_text(encoding="utf-8")
    assert "scripts/check_declared_consumers.py" in makefile.split("lint:", 1)[1].split("lint-gui:", 1)[0]
    assert "scripts/check_declared_consumers.py" in gate.__file__ and True
    import run_python_gates as runner

    assert "scripts/check_declared_consumers.py" in runner.GATES
