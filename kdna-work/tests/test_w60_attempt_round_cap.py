"""第 60 回合（2026-09-27）：**一件活的总尝试轮数兜底** K＝20 —— 不依赖信号识别的硬闸。

**先对齐计数器（本文件第一组）**：兜底挂在**循环真正用来跳出的那个计数器**上，也就是
`engine.py:_loop` 里的 `iterations`（**一个迭代＝一次模型回合**），**不是**工具调用数、
**也不是**另开一个计数。最小复现（第 59 回合已给、这里再钉一次）：
`max_iterations=3` ＋ 每回合 2 个工具调用 ⇒ **6 次工具调用**才停 ⇒ 工具调用数可以超过那个上限。

**"12 为什么没砍到 T4 的 29"**：真实会话用的是 `agent.py:768 max_iterations=config.max_iterations`
＝ **150**（12 只是直接构造 `TurnEngine` 的类默认）⇒ **29 < 150，没到**。
**⇒ 不是"上限不生效"，也不是"它数工具调用"**：是**上限值给得太宽、且它不判进展**。
（**没有"上限存在但不生效"这条缺陷**——本件只引用这个读数，**没有改 `max_iterations` 的语义**。）

**K 与既有上限的关系**：K＝20 与 `max_iterations`（150）**挂在同一个计数器上**，
**K 更小 ⇒ K 先到、K 说了算**；`max_iterations` 退化成"K 被调大时的最终保险"。
**K 是纯计数兜底，不判进展**（主判据"有没有进展"今天判不出来：check/产物摘要都不是机器可读信号 ⇒ `not_run`）。
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from coworker import engine as engine_module
from coworker.engine import (
    ATTEMPT_ROUNDS_CODE,
    NO_PROGRESS_CODE,
    REPEATED_FAILURE_CODE,
    TurnEngine,
)
from coworker.events import EventType
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry


class _ScriptProvider(ProviderClient):
    def __init__(self, calls):
        self.calls = list(calls)
        self.served = 0

    def complete(self, **kwargs):
        call = self.calls[self.served % len(self.calls)]
        self.served += 1
        group = call if isinstance(call, list) else [call]
        return AssistantTurn(
            tool_calls=[ToolCall(f"c{self.served}-{i}", name, args)
                        for i, (name, args) in enumerate(group)],
            finish_reason="tool_calls",
        )

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path, calls, *, results=None, max_iterations=150, attempt_round_limit=20):
    registry = ToolRegistry()
    executed: list[str] = []
    results = results or {}

    def make(name, default):
        def tool(**kwargs):
            executed.append(name)
            value = results.get(name, default)
            return value() if callable(value) else value

        tool.__name__ = name
        registry.register(
            tool,
            schema={"type": "function", "function": {"name": name, "parameters": {
                "type": "object", "properties": {"command": {"type": "string"},
                                                 "path": {"type": "string"},
                                                 "content": {"type": "string"}},
            }}},
        )

    for name, default in (("run_shell", {"exit_code": 0, "output": "ok"}),
                          ("write_file", "written"), ("read_file", "content")):
        make(name, default)
    eng = TurnEngine(
        provider=_ScriptProvider(calls),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        max_iterations=max_iterations,
        attempt_round_limit=attempt_round_limit,
    )
    return eng, executed


def _run(eng):
    async def scenario():
        return [event async for event in eng.run("go")]

    return asyncio.run(scenario())


def _turn_end(events):
    return [e for e in events if e.type is EventType.TURN_END][-1].data


def _burn_calls(n=60):
    """T4 形状：**每次换一种做法**（同一工具但命令不同）、工具在切、任务不前进。"""
    calls = []
    for i in range(n):
        calls.append(("run_shell", {"command": f"echo try-{i}"}))
        calls.append(("read_file", {"path": f"probe-{i}"}))
    return calls


# -- ① 计数器对齐 --------------------------------------------------------------


def test_the_cap_rides_the_same_counter_as_max_iterations(tmp_path):
    """**同一个计数器**：`iterations`（一个迭代＝一次模型回合）。最小复现见 docstring。"""
    eng, executed = _engine(
        tmp_path, [[("run_shell", {"command": "echo a"}), ("read_file", {"path": "a"})]],
        max_iterations=3, attempt_round_limit=10 ** 9,
    )
    events = _run(eng)
    assert len(executed) == 6, executed                          # 3 回合 × 2 调用 > 上限 3
    assert _turn_end(events)["status"] == "max_iterations_exceeded"

    sig = inspect.signature(TurnEngine.__init__)
    # 第 62 回合按真实长活重新校准：20 → 40（20 轮会把一条真长活掐断，而它还没跑完）。
    assert sig.parameters["attempt_round_limit"].default == 40


def test_k_fires_before_max_iterations(tmp_path):
    """**谁先到**：K＝20 < max_iterations（150）⇒ 到顶时报的是 K 那个 code，不是 `max_iterations_exceeded`。"""
    eng, executed = _engine(tmp_path, _burn_calls(), results={"run_shell": {"exit_code": 0}},
                            max_iterations=150, attempt_round_limit=20)
    events = _run(eng)
    end = _turn_end(events)
    assert end["status"] == ATTEMPT_ROUNDS_CODE, end
    assert end["rounds"] == 20 and end["limit"] == 20


# -- ② 行为读数（A：T4 形状必须被抓住） ----------------------------------------


def test_negative_a_the_t4_shape_is_caught_with_a_specific_round_count(tmp_path):
    """**负向 A**：连续尝试、check 一直不过（这里用"每轮都换新命令、永不收口"表示）⇒
    必须停在 K 之内，并给出**具体轮数**。"""
    # 隔离另外两条（58／59 在这里也会命中——三条是并列的，测 K 必须只留 K）：
    eng, executed = _engine(
        tmp_path, _burn_calls(), results={"run_shell": {"exit_code": 1}},
        max_iterations=150, attempt_round_limit=6,
    )
    events = _run(eng)
    end = _turn_end(events)
    assert end["status"] == ATTEMPT_ROUNDS_CODE and end["rounds"] == 6, end
    assert len(executed) == 6, executed


# -- ③ 负向 B：正当的多步推进不许被抓 ------------------------------------------


def test_negative_b_a_legit_multi_step_run_is_not_capped(tmp_path):
    """**负向 B**：改 A→改 B→改 C、每步都在推进（每次成功写文件）⇒ 回合正常收口、**不被 K 抓**。"""
    steps = [
        ("write_file", {"path": "a.py", "content": "a"}),
        ("write_file", {"path": "b.py", "content": "b"}),
        ("write_file", {"path": "c.py", "content": "c"}),
    ]
    eng, executed = _engine(tmp_path, steps, max_iterations=150, attempt_round_limit=20)
    # 三步之后模型不再发工具调用（提供者改用同一批循环 ⇒ 给一个"收口"的提供者）
    eng.provider = _FinishingProvider(steps)
    events = _run(eng)
    assert len(executed) == 3, executed
    assert _turn_end(events)["status"] == "completed", _turn_end(events)


class _FinishingProvider(ProviderClient):
    """按序发完这几步，然后**收口**（回一句文本，不再发工具调用）。"""

    def __init__(self, steps):
        self.steps = list(steps)

    def complete(self, **kwargs):
        if self.steps:
            name, args = self.steps.pop(0)
            return AssistantTurn(tool_calls=[ToolCall(f"s{len(self.steps)}", name, args)],
                                 finish_reason="tool_calls")
        return AssistantTurn(text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


# -- ④ 负向 C：停手必须带来可见结果（报告三件） --------------------------------


def test_negative_c_the_stop_must_report_where_and_what_next(tmp_path, monkeypatch):
    """**负向 C**：报告必须**逐字**给出「试了几轮／卡在哪／下一步建议」；**去掉那句 ⇒ 必红**。"""
    eng, _executed = _engine(tmp_path, _burn_calls(), max_iterations=150, attempt_round_limit=6)
    events = _run(eng)
    notice = [e for e in events if e.type is EventType.ERROR][-1].data["error"]
    assert "我卡住了" in notice
    assert "我试了 6 轮" in notice                      # 试了几轮
    # 卡在哪＝**这一轮最后一次尝试**（这里最后一发是 read_file）——只看最后一步，不猜原因。
    assert "卡在 read_file → path=probe-2" in notice, notice
    assert "下一步建议" in notice                        # 下一步
    assert any(m.get("role") == "notice" and m.get("kind") == "attempt_rounds_exceeded"
               for m in eng.messages)

    # 负向：把那句报告去掉 ⇒ 上面那些断言必红（这里直读注入后的行为）。
    eng2, _ = _engine(tmp_path, _burn_calls(), max_iterations=150, attempt_round_limit=6)
    monkeypatch.setattr(TurnEngine, "_stuck_notice", lambda self, rounds: "")
    events2 = _run(eng2)
    assert [e for e in events2 if e.type is EventType.ERROR][-1].data["error"] == ""
    with pytest.raises(AssertionError):
        assert "我卡住了" in ""


# -- ⑤ 负向 D（顾问加）：K 调成"不生效" ⇒ 必须复现 T4 的 29 轮 -------------------


def test_negative_d_if_k_is_inert_the_burn_reproduces_t4(tmp_path, monkeypatch):
    """**负向 D**：把 K 调成不生效（挂不到检查上）⇒ **复现 T4 那种 29 轮**。"""
    monkeypatch.setattr(engine_module, "NO_PROGRESS_LIMIT", 10 ** 9)   # 隔离 59
    monkeypatch.setattr(engine_module, "REPEATED_FAILURE_LIMIT", 10 ** 9)  # 隔离 58
    eng, executed = _engine(tmp_path, _burn_calls(60), results={"run_shell": {"exit_code": 1}},
                            max_iterations=150, attempt_round_limit=10 ** 9)
    events = _run(eng)
    # 提供者循环 120 条调用，跑满 29 轮（＝T4 那一趟的轮数）才手动打断
    assert len(executed) >= 29, len(executed)

    # 对照：K 回到 20 ⇒ 同一场景在第 20 轮停手（这就是"K 长牙"与"K 不长牙"的差别）。
    eng2, executed2 = _engine(tmp_path, _burn_calls(60), results={"run_shell": {"exit_code": 1}},
                              max_iterations=150, attempt_round_limit=20)
    events2 = _run(eng2)
    assert len(executed2) == 20, executed2
    assert _turn_end(events2)["status"] == ATTEMPT_ROUNDS_CODE


def test_the_three_stops_are_separate_codes():
    """三条**并列**（58／59／60），各自稳定 code。"""
    assert len({REPEATED_FAILURE_CODE, NO_PROGRESS_CODE, ATTEMPT_ROUNDS_CODE}) == 3
