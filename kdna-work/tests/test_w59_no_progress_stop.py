"""第 59 回合（2026-09-27）：**T4 那种烧法**——先回答"为什么 `max_iterations` 没拦住 29 步"，
再定**无进展早停**（与第 58 回合那条"同目标连续失败"**并列，不合并**）。

**第一问的答案（本文件的 `test_max_iterations_counts_model_turns_not_tool_calls` 与读数）**：

* `TurnEngine.__init__(max_iterations: int = 12)` —— **12 只是直接构造时的类默认**；
* **真实会话走的是配置值**：`agent.py:768` `max_iterations=config.max_iterations`，而
  `config.Config.max_iterations = 150`；
* `_loop` 里 `if iterations >= self.max_iterations:` **一个迭代＝一次模型回合**（不是一次工具调用）——
  所以"工具调用数"可以**大于**这个上限（一次模型回合能发多个工具调用）。

⇒ **T4 的 29 步没被拦住，不是因为上限没生效，也不是因为它数工具调用**：那是 **29 个模型回合**
（run2 的 T4 实测 `工具调用=29／模型回合=29`），**离配置的 150 还差得远**。
**真正的缺口**：150 是"长自主跑"的回合上限，**不判"有没有前进"**——本件补的就是那一条。

**第二问的设计（选它／为什么不选另两种）**：

* 选的是 **`同一个工具连续调用 N=8 次、且这期间没有任何推进 ⇒ 停手`**（+ 如实报告）。
  N＝8 是**先定值**，依据是我们自己两趟 W26 读数：合法回合里"同一工具连续"最多 **6**，T4 烧到 **21**。
* **"任务状态零变化"不选**：今天**没有这个可观测面**（shell 对工作区/测试状态的影响读不出来）⇒ 用它就是近似。
* **"回合预算"不选**：它不判进展、只砍总量，与 `max_iterations` 同量纲（都是"上限"）⇒ 不能替代"无进展"这一面。
* **"推进"今天只有一种可机器观测的面**＝**成功的文件写入/替换/补丁**（`risk.WRITE_TOOLS` + `status=="ok"`）⇒
  本规则**只在"没有这种推进"时**计数；**读类工具（探索）不产生推进是设计使然**，所以这条规则的边界写在下面。
"""

from __future__ import annotations

import asyncio

import pytest

from coworker import engine as engine_module
from coworker.engine import (
    NO_PROGRESS_CODE,
    NO_PROGRESS_LIMIT,
    REPEATED_FAILURE_CODE,
    TurnEngine,
)
from coworker.events import EventType
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry


class _ScriptProvider(ProviderClient):
    """按序循环发工具调用（给多条就轮流）。"""

    def __init__(self, calls):
        self.calls = list(calls)
        self.served = 0

    def complete(self, **kwargs):
        call = self.calls[self.served % len(self.calls)]
        self.served += 1
        calls = [ToolCall(f"c{self.served}-{i}", name, args)
                 for i, (name, args) in enumerate(call if isinstance(call, list) else [call])]
        return AssistantTurn(tool_calls=calls, finish_reason="tool_calls")

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path, calls, *, results=None, max_iterations=12):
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

    for name, default in (("run_shell", {"exit_code": 0, "output": "ok"}), ("write_file", "written"),
                          ("read_file", "content")):
        make(name, default)
    eng = TurnEngine(
        provider=_ScriptProvider(calls),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        max_iterations=max_iterations,
    )
    return eng, executed


def _run(eng):
    async def scenario():
        return [event async for event in eng.run("go")]

    return asyncio.run(scenario())


def _turn_end(events):
    return [e for e in events if e.type is EventType.TURN_END][-1].data


# -- ① 第一问：max_iterations 的计数口径（最小复现） --------------------------------------


def test_max_iterations_counts_model_turns_not_tool_calls(tmp_path):
    """**一个迭代＝一个模型回合**：一次回合发 2 个工具调用 ⇒ 上限 3 也能跑出 **6** 次工具调用。"""
    eng, executed = _engine(
        tmp_path,
        [[("run_shell", {"command": "echo a"}), ("read_file", {"path": "a"})]],
        max_iterations=3,
    )
    events = _run(eng)
    assert len(executed) == 6, executed            # 3 个模型回合 × 2 个工具调用 = 6 > 3
    assert _turn_end(events)["status"] == "max_iterations_exceeded"
    assert _turn_end(events)["iterations"] == 3


def test_the_real_config_ceiling_is_150_not_12():
    """真实会话的上限来自配置（`Config.max_iterations`），不是类默认 12。"""
    from coworker.config import Config

    assert Config().max_iterations == 150
    assert TurnEngine.__init__.__defaults__ is None       # 关键字默认，改从签名读
    import inspect

    sig = inspect.signature(TurnEngine.__init__)
    assert sig.parameters["max_iterations"].default == 12


# -- ② 第二问：无进展早停 ---------------------------------------------------------------


def test_the_same_tool_without_progress_stops(tmp_path):
    """同一工具连着 10 次、每次都换命令（＝T4 形状）、这一轮没有推进 ⇒ **第 8 次就停**。"""
    calls = [("run_shell", {"command": f"echo step-{i}"}) for i in range(10)]
    # 同批迁移（第 62 回合把 N 从 8 校准到 20）：把回合上限抬到 N 之上，让这一条规则先到。
    calls = [("run_shell", {"command": f"echo step-{i}"}) for i in range(30)]
    eng, executed = _engine(tmp_path, calls, max_iterations=30)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    events = _run(eng)
    assert len(executed) == NO_PROGRESS_LIMIT, executed
    end = _turn_end(events)
    assert end["status"] == NO_PROGRESS_CODE and end["count"] == NO_PROGRESS_LIMIT
    notice = [e for e in events if e.type is EventType.ERROR][-1].data["error"]
    assert notice == (
        f"我用 run_shell 连着试了 {NO_PROGRESS_LIMIT} 次、这一轮没有前进："
        f"先停下，把卡点查清再继续。"
    )
    assert any(row.get("stage") == "no_progress_stop" for row in audits)


def test_negative_a_without_this_stop_it_burns_to_the_ceiling(tmp_path, monkeypatch):
    """**负向 A**：把这条停手去掉 ⇒ 复现 T4 形状（同一工具连击、任务不前进、没有这条上限）。"""
    calls = [("run_shell", {"command": f"echo step-{i}"}) for i in range(40)]
    eng, executed = _engine(tmp_path, calls, max_iterations=12)
    monkeypatch.setattr(engine_module, "NO_PROGRESS_LIMIT", 10 ** 9)
    events = _run(eng)
    assert len(executed) == 12, executed                      # 一路烧到回合上限
    assert _turn_end(events)["status"] == "max_iterations_exceeded"


def test_negative_b_real_progress_is_never_stopped(tmp_path):
    """**负向 B**：真的有进展 ⇒ 不许被误停。

    ① 连着 12 次 `write_file`（每次成功＝每次都有推进）⇒ 跑到上限也不停；
    ② `run_shell` 连 7 次（差一次就到）之后**成功写一次文件**（推进）⇒ 链条清零 ⇒ 不被停。
    """
    writes = [("write_file", {"path": f"f{i}.py", "content": "x"}) for i in range(12)]
    eng, executed = _engine(tmp_path, writes, max_iterations=12)
    events = _run(eng)
    assert len(executed) == 12, executed
    assert _turn_end(events)["status"] == "max_iterations_exceeded"

    mixed = ([("run_shell", {"command": f"echo {i}"}) for i in range(7)]
             + [("write_file", {"path": "fix.py", "content": "y"})]
             + [("run_shell", {"command": f"echo again-{i}"}) for i in range(7)])
    eng2, executed2 = _engine(tmp_path, mixed, max_iterations=12)
    events2 = _run(eng2)
    assert len(executed2) == 12, executed2
    assert _turn_end(events2)["status"] == "max_iterations_exceeded"


def test_switching_tools_breaks_the_run(tmp_path, monkeypatch):
    """**"连续"是同一工具**：中间换个工具 ⇒ 链条断开（本条是"同一工具连击"而不是"总次数"）。

    **第 930 件起补一句**：本条用的形状（两个调用**交替**重复）正是新加的"跨工具重复签名"
    那条要抓的——这里把它挂成不生效，才量得到本条"换个工具就断链"的口径；两条规则**并列**。
    """
    monkeypatch.setattr(engine_module, "REPEATED_CALL_LIMIT", 10 ** 9)
    calls = [("run_shell", {"command": "a"}), ("read_file", {"path": "a"})]
    eng, executed = _engine(tmp_path, calls, max_iterations=12)
    events = _run(eng)
    assert len(executed) == 12, executed
    assert _turn_end(events)["status"] == "max_iterations_exceeded"


def test_a_failed_write_is_not_progress(tmp_path):
    """写**失败**不算推进（推进＝**成功**的写入）—— 两条读数合起来看才准。"""
    # ① 对照：交替 `run_shell`（成功）/ `write_file`（**失败、每次换路径**）⇒ 两条规则**都不该触发**
    #    （工具在切 ⇒ "同一工具连击"断；路径在换 ⇒ "同一目标反复失败"也断）。
    calls = []
    for i in range(12):
        calls.append(("run_shell", {"command": f"probe-{i}"}))
        calls.append(("write_file", {"path": f"x{i}", "content": "y"}))
    eng, executed = _engine(
        tmp_path, calls,
        results={"run_shell": {"exit_code": 0}, "write_file": {"error": "disk full"}},
        max_iterations=12,
    )
    events = _run(eng)
    assert len(executed) == 12, executed
    assert _turn_end(events)["status"] == "max_iterations_exceeded"

    # ② 同一工具连击、命令每次都换（所以**不是**"同目标反复失败"那条）、而每次都失败 ⇒
    #    因为**失败**不是推进，这条"无进展"照样停手 ⇒ 读数＝8。
    only_shell = [("run_shell", {"command": f"p{i}"}) for i in range(12)]
    eng2, executed2 = _engine(
        tmp_path, [("run_shell", {"command": f"p{i}"}) for i in range(30)],
        results={"run_shell": {"exit_code": 1}}, max_iterations=30,
    )
    events2 = _run(eng2)
    assert len(executed2) == NO_PROGRESS_LIMIT, executed2
    assert _turn_end(events2)["status"] == NO_PROGRESS_CODE


def test_the_two_stops_are_separate_codes(tmp_path):
    """**并列、不合并**：同目标反复失败那条有自己的 code，这条也有自己的 code。"""
    assert REPEATED_FAILURE_CODE != NO_PROGRESS_CODE
    same_target = [("run_shell", {"command": "same"})]
    eng, executed = _engine(tmp_path, same_target, results={"run_shell": {"exit_code": 1}},
                            max_iterations=12)
    events = _run(eng)
    # 同一目标连续失败 3 次就先被第 58 回合那条抓住（它的阈值更小、语义更窄）
    assert len(executed) == 3, executed
    assert _turn_end(events)["status"] == REPEATED_FAILURE_CODE
