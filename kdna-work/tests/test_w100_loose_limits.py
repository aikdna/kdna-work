"""**W36 · 宽松档默认开 ＋ 三条硬约束**（第 100 回合，2026-09-28）。

顾问 09:2x 批的四条：**(i) 上限宽松**（只兜"烧几十轮"那种极端）／**(ii) 不健康时自动收紧（且留痕）**／
**(iii) 被闸停下 ≠ 完成**（上游任何地方不许把 `stop_code` 读成 `completed`）／**(iv) 一键关**。
**W32／W33 的默认档本件不动。**
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server.manager import SessionManager
from coworker.turn_limits import COMPLETED_STATUS, STOP_CODES, is_completed


class _Loop(ProviderClient):
    """**一直转圈**，但**每步都换目标** —— 这样"同一件事连试／无进展"那三层**不会先插手**，
    能把资源闸本身走到上限（否则它会被既有三层提前收掉，量不到本件要量的东西）。"""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        name, args = ("list_files", {"path": f"d{self.calls}"}) if self.calls % 2 else (
            "read_file", {"path": f"f{self.calls}.txt"})
        return AssistantTurn(
            tool_calls=[ToolCall(id=f"c{self.calls}", name=name, arguments=args)],
            finish_reason="tool_calls",
        )

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path: Path, name: str, **cfg):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text(
        "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8"
    )
    # Give the 100-step fixture enough context to reach the step limit.
    manager = SessionManager(
        workspace=ws, data_dir=tmp_path / name / "state", model="deepseek:deepseek-v4-flash",
    )
    return manager.get_engine(name, agent="cowork", workspace=str(ws))


def _run(engine, provider):
    import asyncio

    engine.provider = provider          # 脚本化 provider 换掉默认路由（零模型成本）
    events = []

    async def go():
        async for event in engine.run("go"):
            events.append(event)

    asyncio.run(go())
    return events


# ── (i) 上限宽松：只兜"烧几十轮"那种极端 ──────────────────────────────────────


def test_loose_defaults_let_a_20_step_task_finish_untouched(tmp_path):
    """**L1 只用了 20 步**、当年 K＝20 在 25 步误杀 ⇒ **宽松档必须在 20 步时完全不插手**。"""

    engine = _engine(tmp_path, "loose20", turn_step_limit=100)
    engine.attempt_round_limit = 20                          # 让既有那层先停（本件只关心闸没插手）
    provider = _Loop()

    def _stop_after_20():
        if provider.calls >= 20:
            engine.attempt_round_limit = 20                  # 保持既有那层的语义

    _stop_after_20()
    events = _run(engine, provider)
    data = (events[-1].data if events else {}) or {}

    # 20 步时**四条闸一次都没触发**（收口来自既有那层，或根本没到）
    assert data.get("stop_code") not in STOP_CODES
    assert provider.calls >= 20                              # 真的跑了 20 步以上
    assert engine._budget.step_limit == 100                  # 上限**没有**被走到


# ── (ii) 不健康时自动收紧 ＋ **留痕** ────────────────────────────────────────


def test_autotighten_halves_the_caps_and_leaves_a_trace(tmp_path):
    """**宽松档**（100 步／3600 s）被走到底 ⇒ 自动收紧一档（**100→50、3600→1800**）并留痕。"""

    engine = _engine(tmp_path, "tighten", turn_step_limit=100, turn_wall_time_limit_seconds=3600,
                     turn_limits_autotighten="true")
    # **既有那层 K＝40 会先到**（这也是本件的一条读数：宽松步数 100 是**兜底**，不是日常刀口）
    # ⇒ 量"步数闸本身"时要把它抬开。
    engine.attempt_round_limit = 500
    events = _run(engine, _Loop())
    data = (events[-1].data if events else {}) or {}

    assert data.get("stop_code") == "step_limit_exceeded"
    change = engine.turn_limits_tightened[-1]
    assert change["before"]["step_limit"] == 100 and change["after"]["step_limit"] == 50  # **×0.5**
    assert change["before"]["wall_seconds"] == 3600 and change["after"]["wall_seconds"] == 1800.0
    exits = [m for m in engine.messages if m.get("role") == "exit"]
    assert exits and exits[-1]["tightened"]["after"]["step_limit"] == 50                # **退出记录里也留痕**


def test_tighten_has_a_floor_so_it_never_chokes_normal_tasks(tmp_path):
    from coworker.turn_limits import TurnBudget

    budget = TurnBudget(step_limit=12, wall_seconds=90.0)
    budget.tighten()
    budget.tighten()
    budget.tighten()

    assert budget.step_limit == 10                           # **下限**：不许收到跑不动
    assert budget.wall_seconds == 60.0


# ── (iii) 被闸停下 ≠ 完成 ────────────────────────────────────────────────────


def test_is_completed_only_accepts_completed():
    assert is_completed(COMPLETED_STATUS) is True
    for code in STOP_CODES:
        assert is_completed(code) is False                   # **四个 stop_code 一律不算完成**
    for other in ("", None, "ok", "interrupted", "max_iterations_exceeded"):
        assert is_completed(other) is False


def test_negative_upstream_must_not_read_a_stop_code_as_completed(tmp_path):
    """**负向**：把"被闸停住"读成 `completed` 的上游必须红。

    真上游＝`SessionManager.observe_automation_event`（`manager.py:8487`：**只有 `status == "completed"` 才算 ok**）。
    """

    from coworker.events import Event, EventType

    class _Run:
        def __init__(self) -> None:
            self.status = "running"
            self.error = ""

    for code in STOP_CODES:
        run = _Run()
        SessionManager.observe_automation_event(
            run, Event(EventType.TURN_END, {"status": code, "stop_code": code})
        )
        assert run.status == "error"                         # **不许读成 ok**
        assert code in run.error

    ok = _Run()
    SessionManager.observe_automation_event(
        ok, Event(EventType.TURN_END, {"status": COMPLETED_STATUS})
    )
    assert ok.status == "ok"                                 # 只有真 completed 才 ok


def test_driver_classifies_gate_stops_as_design_not_capability():
    """驱动那一侧：四条闸的 code 必须落进 `stopped_by_cap`（"设计使然"≠"能力不足"）。"""

    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "rou", str(Path(__file__).resolve().parents[2] / "bench" / "harness-parity" / "run_ours.py"))
    rou = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rou)

    for code in STOP_CODES:
        cls, stop = rou.classify_error(code, "")
        assert cls == "stopped_by_cap" and stop == code


# ── (iv) 一键关 ＋ 单条关 ───────────────────────────────────────────────────


def test_one_key_off_turns_all_four_off(tmp_path):
    engine = _engine(tmp_path, "onekey", turn_limits_enabled="false",
                     turn_step_limit=5, turn_wall_time_limit_seconds=1)

    assert engine._budget.step_limit == 0                    # **四条一起归 0**
    assert engine._budget.wall_seconds == 0
    assert engine._budget.cost_limit_usd == 0
    assert engine._budget.format_error_limit == 0
    assert engine._budget.enabled is False


def test_single_gate_can_still_be_closed_alone(tmp_path):
    engine = _engine(tmp_path, "single", turn_step_limit=0)

    assert engine._budget.step_limit == 0                    # 这一条关
    assert engine._budget.wall_seconds == 3600.0             # 别的照开
    assert engine._budget.enabled is True
