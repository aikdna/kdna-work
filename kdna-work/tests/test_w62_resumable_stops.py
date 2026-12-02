"""第 62 回合（2026-09-27）：**K 不得掐死真实长活**，且**三条停手都是"停下来问＋可续"**。

**真实长活读数（本回合新取的，见 `bench/harness-parity/results-ours-longtask-k20.json`）**：
一条真长活（多文件产出＋测试＋跑通）跑了 **14 个模型回合／17 次工具调用**：

* **K＝20 没有被触到**（14 < 20）⇒ 它**不是**这条长活的杀手；
* 但**第 59 回合那条"同一工具连续 8 次无推进"把它掐死了**（连着 8 次 `run_shell` 反复跑测试，
  那段之间没有新的写入）⇒ **8 是拿 7 条小基准定出来的，太紧** ⇒ **本件按真实长活重新校准为 20**
  （合法长活观测到 8 连、T4 那种烧法是 21 连）。

**产品语义（顾问补、指挥加为硬要求）**：三条停手**都是"停下来问"，不是永久终止的墙** ⇒
① 话是人话（试了几轮／卡在哪／下一步）；② **"继续" ⇒ 再给一整轮预算**（沿用既有那一族：`retry()`／
显式重试——本件只把这三个 notice 接进可续尾巴，**没有新入口**）；③ **上游不许读成"完成"**。
"""

from __future__ import annotations

import asyncio

import pytest

from coworker import engine as engine_module
from coworker.engine import (
    ATTEMPT_ROUNDS_CODE,
    RETRIABLE_STOP_KINDS,
    TurnEngine,
)
from coworker.events import EventType
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry


class _BurnProvider(ProviderClient):
    """永远发同一个工具调用（每次换参数 ⇒ 不走"同目标"那条）。"""

    def __init__(self):
        self.served = 0

    def complete(self, **kwargs):
        self.served += 1
        return AssistantTurn(
            tool_calls=[ToolCall(f"c{self.served}", "run_shell",
                                 {"command": f"echo attempt-{self.served}"})],
            finish_reason="tool_calls",
        )

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path, *, attempt_round_limit, max_iterations=200):
    registry = ToolRegistry()
    executed: list[str] = []

    def run_shell(**kwargs):
        executed.append(str(kwargs.get("command") or ""))
        return {"exit_code": 0, "output": "ok"}

    run_shell.__name__ = "run_shell"
    registry.register(
        run_shell,
        schema={"type": "function", "function": {"name": "run_shell", "parameters": {
            "type": "object", "properties": {"command": {"type": "string"}},
        }}},
    )
    eng = TurnEngine(
        provider=_BurnProvider(),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        max_iterations=max_iterations,
        attempt_round_limit=attempt_round_limit,
    )
    return eng, executed


def _drain(agen):
    async def scenario():
        return [event async for event in agen]

    return asyncio.run(scenario())


def _turn_end(events):
    ends = [e for e in events if e.type is EventType.TURN_END]
    return ends[-1].data if ends else None


# -- ① 到 K ⇒ "停下来问"（不是 completed） -------------------------------------------


def test_hitting_k_is_a_pause_not_a_completion(tmp_path):
    eng, executed = _engine(tmp_path, attempt_round_limit=3)
    events = _drain(eng.run("go"))
    end = _turn_end(events)
    assert end["status"] == ATTEMPT_ROUNDS_CODE and end["rounds"] == 3, end
    assert end["status"] != "completed"                       # 上游不许读成"完成"
    assert [e for e in events if e.type is EventType.ERROR], "必须把卡住报到上游（失败路径）"
    assert len(executed) == 3


# -- ② 可续：既有那一族的"继续"再给一轮预算 -------------------------------------------


def test_continue_after_a_stop_grants_a_fresh_budget(tmp_path):
    """**可续**：到 K 停下后走**既有的 `retry()`**（不新造入口）⇒ **再给一整轮预算**。"""
    eng, executed = _engine(tmp_path, attempt_round_limit=3)
    _drain(eng.run("go"))
    assert len(executed) == 3
    events = _drain(eng.retry())                              # ← 既有那一族的"继续"
    assert len(executed) == 6, executed                       # 又跑了 3 轮（新一轮预算）
    assert _turn_end(events)["status"] == ATTEMPT_ROUNDS_CODE


def test_negative_b_if_the_stop_is_not_resumable_it_must_be_red(tmp_path, monkeypatch):
    """**负向 B**：把"继续"做成没有出路（停手 notice 不算可续尾巴）⇒ 必须红。"""
    monkeypatch.setattr(engine_module, "RETRIABLE_STOP_KINDS", frozenset({"error"}))
    eng, executed = _engine(tmp_path, attempt_round_limit=3)
    _drain(eng.run("go"))
    assert len(executed) == 3
    events = _drain(eng.retry())                              # 不认那条尾巴 ⇒ 立刻返回
    assert events == [], "注入后 retry 应当直接返回（＝走不通）"
    assert len(executed) == 3, "没有新一轮预算 ⇒ 这条负向才算咬住"


def test_the_three_stops_are_all_resumable_kinds():
    assert {"error", "repeated_failure", "no_progress",
            "attempt_rounds_exceeded"} <= RETRIABLE_STOP_KINDS
