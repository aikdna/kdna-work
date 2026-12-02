"""W30 第 2 处搬家（第 64 回合）：**收口后自动派下一件**——从 `run_project_task` 尾部搬到事件层。

改前（内联）：`server/manager.py::run_project_task` 尾部
`if chain and (outcome.get("ok") or outcome.get("run_once")): await self.continue_project_chain(project_id, trigger="close-out", chain=True)`。
改后：那一处只 `await registry.run_async("task_closed_out", {...})`；干活的是订阅者
`coworker/hooks_builtin/project_chain.py`（**只搬位置、不搬行为**）。

本文件钉三件：**① 走事件层**、**② 负向 A（摘掉订阅者 ⇒ 那件事就不发生，而别的订阅者照旧）**、
**③ 行为等价（同一份事件 ⇒ 同一份调用记录，逐字）**，外加 `judgment_refs` 红线的负向。
"""

from __future__ import annotations

import asyncio

from pathlib import Path

import pytest

from coworker.hooks import (
    HookRegistry,
    load_builtin_subscribers,
    registry as global_registry,
    validate_rule,
)

REPO = Path(__file__).resolve().parents[2]


class _Manager:
    """替身：只记下"被叫去派下一件"这一件事。"""

    def __init__(self):
        self.calls: list[tuple] = []

    async def continue_project_chain(self, project_id, *, trigger="", start=True, chain=False):
        self.calls.append((project_id, trigger, start, chain))
        return {"ok": True, "next": "t-2", "started": True}


def _event(manager, *, chain=True):
    return {"project_id": "p-1", "task_id": "t-1", "trigger": "close-out",
            "chain": chain, "manager": manager}


def _fire(reg: HookRegistry, manager, *, chain=True):
    return asyncio.run(reg.run_async("task_closed_out", _event(manager, chain=chain)))


def _registry_with_builtins() -> HookRegistry:
    reg = HookRegistry()
    load_builtin_subscribers(reg)
    return reg


# -- ① 走事件层（订阅者在那儿） --------------------------------------------------------


def test_the_continuation_goes_through_the_event_layer():
    reg = _registry_with_builtins()
    assert reg.subscribers("task_closed_out") == ["project-chain"]
    manager = _Manager()
    result = _fire(reg, manager)
    assert manager.calls == [("p-1", "close-out", True, True)], manager.calls
    assert result.action == "allow"


def test_the_core_file_no_longer_inlines_the_continuation():
    """**"只搬位置"的结构证据**：核心流程里那一行**不在了**（逐字），干活在订阅者文件里。"""
    manager_src = (REPO / "kdna-work" / "coworker" / "server" / "manager.py").read_text()
    assert 'await self.continue_project_chain(project_id, trigger="close-out", chain=True)' not in manager_src
    assert '_hooks.run_async(\n                    "task_closed_out",' in manager_src
    subscriber = (REPO / "kdna-work" / "coworker" / "hooks_builtin" / "project_chain.py").read_text()
    assert 'await manager.continue_project_chain(' in subscriber


# -- ② 负向 A：摘掉订阅者 ⇒ 那件事不发生；别的订阅者照旧 ---------------------------------


def test_negative_a_without_the_subscriber_the_continuation_disappears():
    reg = _registry_with_builtins()
    assert reg.unsubscribe("project-chain")["ok"] is True
    manager = _Manager()
    _fire(reg, manager)
    assert manager.calls == [], "摘掉订阅者之后**不许**还有人在派下一件（＝它真在走事件层）"
    # 另一个订阅者（第 1 处搬的"产物链"）**照旧在位** ⇒ 摘掉一个不影响另一个。
    assert reg.subscribers("artifact_recorded") == ["artifact-chain"]


def test_negative_a_when_the_event_is_not_fired_nothing_happens():
    """调用方没播事件（例如 `chain=False` 那条路）⇒ 同样不发生。"""
    reg = _registry_with_builtins()
    manager = _Manager()
    _fire(reg, manager, chain=False)
    assert manager.calls == []


# -- ③ 行为等价：同一份事件 ⇒ 同一份调用记录（逐字） ------------------------------------


def test_behavior_equivalence_same_call_record():
    """事件层 vs 改前那一行内联调用 ⇒ **调用记录逐字相同**（`(project_id, trigger, start, chain)`）。"""
    manager_event = _Manager()
    _fire(_registry_with_builtins(), manager_event)

    manager_inline = _Manager()          # 改前口径：核心流程直接 await 那一行
    asyncio.run(manager_inline.continue_project_chain("p-1", trigger="close-out", chain=True))

    assert manager_event.calls == manager_inline.calls == [("p-1", "close-out", True, True)]


def test_sync_and_async_subscribers_both_work():
    reg = HookRegistry()
    seen: list[str] = []
    reg.subscribe("task_closed_out", "sync-one", lambda event: seen.append("sync"))

    async def async_one(event):          # 订阅者签名与同步的一致：`handler(event)`
        seen.append("async")

    reg.subscribe("task_closed_out", "async-one", async_one)
    asyncio.run(reg.run_async("task_closed_out", {}))
    assert seen == ["sync", "async"], seen


# -- 负向 B：`judgment_refs` 红线在新事件点上照旧 --------------------------------------


def test_negative_b_judgment_refs_is_still_refused_on_the_new_point():
    rule = {"name": "bad", "hook_point": "task_closed_out", "action": "mark",
            "judgment_refs": ["asset-1"]}
    problems = validate_rule(rule)
    assert problems, "带 judgment_refs 的钩子必须被拒"
    assert any("judgment_refs is forbidden on a hook" in str(p) for p in problems), problems
    reg = HookRegistry()
    assert reg.register(rule)["ok"] is False


def test_both_builtin_subscribers_load():
    reg = HookRegistry()
    report = load_builtin_subscribers(reg)
    assert report["ok"] is True and report["failed"] == []
    assert set(report["loaded"]) >= {"artifact_chain", "project_chain"}
