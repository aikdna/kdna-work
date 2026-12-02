"""第 58 回合（2026-09-27）：**失败早停**——同一工具＋同一目标连续失败 N 次就停手并如实报告。

**依据**：顾问拆 trace 的实锤——W26 的 T4 在 run2 里 **29 步／23 次审批**，中段是一大段 `run_shell`
（一直重跑"让测试跑起来"这件事）。**这是我们自己的循环没有早停，不是模型不聪明。**

**规则（本件实现）**：`(工具, 目标)` **连续失败 `N=3`** ⇒ 停手，如实报告"我试了几次、卡在哪"；
**换目标/换工具另起一条**；**目标判不出来就不计数**（宁可不停手，也不拿近似条件糊）。
**N=3 是"先定值"，不是测出来的最优**（派单逐字要求这么写）。

**与既有"自动续链停手条件"合并成一处语义**：早停**只结束这一轮**、**把这一轮标成失败**
（稳定 code `repeated_failure_same_target`）⇒ 项目续链那条既有语义（"① 失败 ⇒ 停手"）照旧生效，
**没有第二套停手逻辑**。**合并后谁说了算**：回合内的事由本件这一格说了算（停止这一轮）；
项目续链**仍然只在它那五面上停**（本件一行没改它）。
"""

from __future__ import annotations

import asyncio

import pytest

from coworker import engine as engine_module
from coworker.engine import (
    REPEATED_FAILURE_CODE,
    REPEATED_FAILURE_LIMIT,
    TurnEngine,
)
from coworker.events import EventType
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry


class _RepeatingProvider(ProviderClient):
    """永远回同一个工具调用（模拟"卡在一件事上反复试"）。"""

    def __init__(self, calls):
        self.calls = list(calls)
        self.served = 0

    def complete(self, **kwargs):
        # **按序循环**：给多条就轮流发（这样"不同目标交替失败"才能被正确地测成"谁也没到 3"）。
        call = self.calls[self.served % len(self.calls)]
        self.served += 1
        return AssistantTurn(tool_calls=[ToolCall(f"c{self.served}", call[0], call[1])],
                             finish_reason="tool_calls")

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path, calls, *, results, max_iterations=12):
    registry = ToolRegistry()
    executed: list[str] = []
    seen: dict[str, int] = {}

    def make(name, default):
        def tool(**kwargs):
            executed.append(name)
            seen[name] = seen.get(name, 0) + 1
            value = results.get(name, default)
            return value() if callable(value) else value

        tool.__name__ = name
        registry.register(
            tool,
            schema={"type": "function", "function": {"name": name, "parameters": {
                "type": "object", "properties": {"command": {"type": "string"},
                                                 "path": {"type": "string"}},
            }}},
        )

    make("run_shell", {"exit_code": 0})
    make("read_file", "content")
    eng = TurnEngine(
        provider=_RepeatingProvider(calls),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        max_iterations=max_iterations,
    )
    return eng, executed, seen


def _run(eng):
    async def scenario():
        return [event async for event in eng.run("go")]

    return asyncio.run(scenario())


def _turn_end(events):
    ends = [e for e in events if e.type is EventType.TURN_END]
    assert ends, [e.type for e in events]
    return ends[-1].data


# -- ① 行为读数：必然失败、会重试 ⇒ 3 次就停 --------------------------------------------


def test_the_same_failing_target_stops_after_three_tries(tmp_path):
    eng, executed, seen = _engine(
        tmp_path, [("run_shell", {"command": "python3 -m pytest -q"})],
        results={"run_shell": {"exit_code": 1, "output": "1 failed"}},
    )
    events = _run(eng)
    # 轮数与打断的**上限数字**：正好 3 次（不是 max_iterations 的 12）。
    assert executed == ["run_shell"] * REPEATED_FAILURE_LIMIT, executed
    assert seen == {"run_shell": REPEATED_FAILURE_LIMIT}, seen
    end = _turn_end(events)
    assert end["status"] == REPEATED_FAILURE_CODE, end
    assert end["count"] == REPEATED_FAILURE_LIMIT and end["tool"] == "run_shell"

    # **如实报告**那句（逐字）：上屏的是它，审计里也是同一句。
    notice = [e for e in events if e.type is EventType.ERROR][-1].data["error"]
    assert notice == (
        f"同一件事我试了 {REPEATED_FAILURE_LIMIT} 次都没成"
        f"（run_shell → command=python3 -m pytest -q）：先停下，把卡点查清再继续。"
    )
    assert any(m.get("role") == "notice" and m.get("kind") == "repeated_failure"
               for m in eng.messages), [m.get("kind") for m in eng.messages]


def test_the_stop_is_ledgered(tmp_path):
    eng, _executed, _seen = _engine(
        tmp_path, [("run_shell", {"command": "make test"})],
        results={"run_shell": {"exit_code": 2}},
    )
    audits: list[dict] = []
    eng.audit_sink = audits.append
    _run(eng)
    rows = [row for row in audits if row.get("stage") == "repeated_failure_stop"]
    assert len(rows) == 1, [row.get("stage") for row in audits]
    assert rows[0]["reason"] == REPEATED_FAILURE_CODE
    assert '"count": 3' in str(rows[0].get("result_preview")), rows[0]


# -- ② 负向 A：把早停去掉 ⇒ 复现"连续重试" ---------------------------------------------


def test_negative_a_without_the_stop_it_keeps_retrying(tmp_path, monkeypatch):
    """**负向 A**：把早停关掉（＝改前口径）⇒ 同一件事会一直重试到 `max_iterations` 才停。"""
    eng, executed, _seen = _engine(
        tmp_path, [("run_shell", {"command": "python3 -m pytest -q"})],
        results={"run_shell": {"exit_code": 1}},
    )
    monkeypatch.setattr(engine_module, "REPEATED_FAILURE_LIMIT", 10 ** 9)
    # **同批迁移（第 59 回合）**：这条场景（同一工具连击）也会命中第 59 回合的"无进展早停"——
    # 两条规则是**并列**的，所以这里把另一条也一并关掉，才能只量本条的改前口径。
    monkeypatch.setattr(engine_module, "NO_PROGRESS_LIMIT", 10 ** 9)
    # **同批迁移（第 930 件）**：同一个命令反复重试 ⇒ 也会命中"跨工具重复签名"那条
    # （`REPEATED_CALL_LIMIT`）。三条规则**并列**，同理一并关掉，才量得到本条的改前口径。
    monkeypatch.setattr(engine_module, "REPEATED_CALL_LIMIT", 10 ** 9)
    events = _run(eng)
    assert len(executed) == 12, executed                      # max_iterations
    assert _turn_end(events)["status"] == "max_iterations_exceeded"


# -- ③ 负向 B：换目标/换工具不许被误停 ---------------------------------------------------


def test_negative_b_a_different_target_is_not_stopped(tmp_path):
    """同一工具、**不同目标**：各自计数、**互不叠加**，谁也不到 3 ⇒ 不停手。

    （"连续"＝**该 `(工具,目标)` 自己的连续**：中间去试别的目标**不清零**——那是同一件事没成、
    顺带试了别的；只有**它自己成功**才清零。这条负向证明的是"**不同目标不会凑成一串**"。）
    """
    eng, executed, _seen = _engine(
        tmp_path,
        [("run_shell", {"command": "echo a"}), ("run_shell", {"command": "echo b"})],
        results={"run_shell": {"exit_code": 1}},
        max_iterations=4,
    )
    events = _run(eng)
    assert len(executed) == 4, executed           # A 与 B 各 2 次失败 ⇒ 谁也没到 3（没有被误停）
    assert _turn_end(events)["status"] == "max_iterations_exceeded"


def test_negative_b_a_different_tool_is_not_stopped(tmp_path):
    """换了**工具**：同一目标名也不算同一条（`(工具, 目标)` 才是一条）。"""
    eng, executed, _seen = _engine(
        tmp_path,
        [("run_shell", {"path": "a"}), ("read_file", {"path": "a"})],
        results={"run_shell": {"exit_code": 1}, "read_file": {"error": "nope"}},
        max_iterations=4,
    )
    events = _run(eng)
    assert len(executed) == 4, executed
    assert _turn_end(events)["status"] == "max_iterations_exceeded"


def test_a_success_resets_the_streak(tmp_path, monkeypatch):
    """"**连续**"就是连续：中间成功一次 ⇒ 那条链清零。"""
    seq = {"n": 0}

    def flaky():
        seq["n"] += 1
        return {"exit_code": 0 if seq["n"] % 3 == 0 else 1}     # 每 3 次成功一次 ⇒ 连锁最多 2

    eng, executed, _seen = _engine(
        tmp_path, [("run_shell", {"command": "flaky"})], results={"run_shell": flaky},
    )
    # 同批迁移（第 59 回合）：本场景是"同一工具连击"，也会命中"无进展早停" ⇒ 隔离另一条。
    monkeypatch.setattr(engine_module, "NO_PROGRESS_LIMIT", 10 ** 9)
    events = _run(eng)
    assert len(executed) == 12, executed
    assert _turn_end(events)["status"] == "max_iterations_exceeded"


def test_a_third_failure_after_two_still_stops(tmp_path):
    """同一目标第 3 次失败 —— 这是**必须**停的那一条（对照组与上面几条合起来才有分辨力）。"""
    eng, executed, _seen = _engine(
        tmp_path, [("run_shell", {"command": "same"})],
        results={"run_shell": {"exit_code": 3}},
    )
    events = _run(eng)
    assert len(executed) == 3, executed
    assert _turn_end(events)["status"] == REPEATED_FAILURE_CODE


# -- ④ 边界：目标判不出来 ⇒ 不计数（宁可不停手） ------------------------------------------


def test_a_call_without_a_target_is_not_counted_by_the_target_rule(tmp_path, monkeypatch):
    """**如实边界**：判不出目标（没有 path/target/url/command）⇒ **第 58 回合那条不计数**。

    **第 930 件起补一句**：新加的"跨工具重复签名"看的是**整份参数**、不需要"目标"这个概念，
    所以同一个**无目标**调用重复到 6 次会被**那条**停手（一次都没成功的调用重复 6 次＝在烧）。
    这里把那条挂成不生效，只量本条（同目标连续失败）的边界——"判不出目标 ⇒ 本条不计数"。
    """
    monkeypatch.setattr(engine_module, "REPEATED_CALL_LIMIT", 10 ** 9)
    registry = ToolRegistry()
    executed: list[str] = []

    def no_target():  # 一个既没有 path 也没有 command 的工具
        executed.append("no_target")
        return {"error": "always fails"}

    no_target.__name__ = "no_target"
    registry.register(no_target)
    eng = TurnEngine(
        provider=_RepeatingProvider([("no_target", {})]),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        max_iterations=6,
    )
    events = _run(eng)
    assert len(executed) == 6, executed
    assert _turn_end(events)["status"] == "max_iterations_exceeded"
