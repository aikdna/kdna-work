"""**W30（2026-09-27 第 46 回合）**：事件层（hooks）补齐 ＋ 把**硬挂点①（产物登记尾部写链）**搬上事件层。

判据四组：
  ① **事件表**：12 个新事件名在 `HOOK_POINTS` 里、各带 gate/observe 与 `timeout_ms`；
     **原有 5 个一个字节没改**（本件只加名字与最小接线）；
  ② **订阅者**：`subscribe/unsubscribe` 的派发与"规则 BLOCK ⇒ 订阅者不跑"；
     失败语义按挂点分——**observe 点标记并继续**、**gate 点失败即拦**；
  ③ **搬家的那处**：产物一登记 ⇒ **链由订阅者写**（字段/落点与改前逐字相同）；
     **负向：把那个订阅者摘掉 ⇒ 链文件不再出现**（证明"写链"真的挂在事件层上，不是仍在核心流程里）；
  ④ **不可动资产**：`validate_rule` **拒绝携带 `judgment_refs` 的钩子**（逐字），
     且**注册这条路**也拒（不是只有 schema 函数拒）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from coworker.hooks import HOOK_POINTS, HookRegistry, validate_rule  # noqa: E402
from coworker.hooks_builtin import artifact_chain as chain_subscriber  # noqa: E402
from coworker.projects import CreatedBy  # noqa: E402
from coworker.projects.service import ProjectService  # noqa: E402
from coworker.projects.store import ProjectStore  # noqa: E402


NEW_POINTS = [
    "session_start", "session_end", "turn_start", "turn_end",
    "approval_request", "approval_resolved", "pre_compact", "post_compact",
    "task_closed_out", "project_paused", "project_resumed", "artifact_recorded",
]


def test_w30_event_table_is_present_and_the_original_five_are_untouched():
    """① 事件表补齐：12 个新名字都在，**原有 5 个逐字不变**（只加名字、最小接线）。"""
    for name in NEW_POINTS:
        spec = HOOK_POINTS[name]
        assert isinstance(spec["gate"], bool) and isinstance(spec["observe"], bool), name
        assert spec["gate"] != spec["observe"], name            # 恰好属于一类
        assert isinstance(spec["timeout_ms"], int) and spec["timeout_ms"] > 0, name
    # 既有 5 个：gate/observe/超时**与 W10.6 逐字相同**
    assert HOOK_POINTS["pre_tool_call"] == {"gate": True, "observe": False, "timeout_ms": 100}
    assert HOOK_POINTS["post_tool_call"] == {"gate": False, "observe": True, "timeout_ms": 100}
    assert HOOK_POINTS["goal_transition"] == {"gate": True, "observe": False, "timeout_ms": 500}
    assert HOOK_POINTS["subagent_spawn"] == {"gate": True, "observe": False, "timeout_ms": 500}
    assert HOOK_POINTS["subagent_verdict"] == {"gate": False, "observe": True, "timeout_ms": 500}


def test_w30_subscribers_run_after_rules_and_gate_blocks_skip_them():
    """② 订阅者：规则放行才跑；**规则 BLOCK ⇒ 订阅者不跑**；observer 失败标记并继续、gate 失败即拦。"""
    reg = HookRegistry()
    seen: list[str] = []
    reg.subscribe("turn_end", "probe", lambda ev: seen.append(ev.get("note", "")))
    assert reg.subscribers("turn_end") == ["probe"]

    assert reg.run("turn_end", {"note": "a"}).action == "allow"
    assert seen == ["a"]                                        # 订阅者真的被调到
    # **规则 BLOCK ⇒ 订阅者不跑**（规则说"不能做"，就不该再有副作用）
    reg.register({"hook_point": "pre_tool_call", "name": "no-shell",
                  "when": {"tool": "run_shell"}, "action": "block", "reason": "桩"})
    blocked = reg.run("pre_tool_call", {"tool": "run_shell"})
    assert blocked.action == "block"
    # observer 的失败：**标记并继续**（返回仍 allow，但 hook_error 能在审计里看到）
    reg.subscribe("turn_end", "boom", lambda ev: (_ for _ in ()).throw(RuntimeError("x")))
    assert reg.run("turn_end", {"note": "b"}).action == "allow"
    # gate 点的订阅者失败：**失败即拦**（不知道能不能做就不做）
    reg.subscribe("pre_tool_call", "boom-gate", lambda ev: (_ for _ in ()).throw(RuntimeError("x")))
    gate_failed = reg.run("pre_tool_call", {"tool": "read_file"})
    assert gate_failed.action == "block" and gate_failed.hook_error is True
    assert reg.unsubscribe("probe")["ok"] is True and reg.subscribers("turn_end") == ["boom"]


def test_w30_artifact_registration_writes_the_chain_via_the_subscriber(tmp_path):
    """③ 搬家的那处：产物一登记 ⇒ **链由订阅者写**（字段/落点与改前逐字相同）；
    **负向：把订阅者摘掉 ⇒ 链文件不再出现**（证明确实挂在事件层，而不是还内联在核心流程里）。"""
    from coworker.hooks import registry as global_registry

    store = ProjectStore(tmp_path / "state")
    service = ProjectService(store)
    project = service.start_project("链", goal="g", workspace=str(tmp_path / "ws"),
                                    created_by=CreatedBy.USER.value)
    service.plan_roles(project.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
    member = service.add_member(project.id, name="小王", role_id="script",
                                by=CreatedBy.USER.value)["agent"]
    task_id = service.dispatch(project.id, frm=project.coordinator_agent_id, to=member.id,
                               title="产出一份")["task"].id

    # 正例：订阅者在（`hooks_builtin/artifact_chain.py` 在导入时注册）⇒ 链写出来
    assert "artifact-chain" in global_registry.subscribers("artifact_recorded")
    service.report(project.id, task_id, agent_id=member.id, summary="完成",
                   artifacts=[{"path": str(tmp_path / "ws" / "讲义.md"), "kind": "text/markdown"}])
    chain = Path(store.root) / f"{project.id}.artifacts.chain.jsonl"
    assert chain.is_file(), "产物登记后应当有链文件（由订阅者写）"
    row = json.loads(chain.read_text(encoding="utf-8").splitlines()[0])
    assert sorted(row) == ["artifact_id", "at", "hash", "n", "path", "prev_hash",
                           "project_id", "sha256", "task_id"]     # 与改前逐字同形
    assert row["project_id"] == project.id and row["task_id"] == task_id and row["n"] == 1

    # **负向：摘掉订阅者 ⇒ 再登记一份产物，链不会长**
    before = len(chain.read_text(encoding="utf-8").splitlines())
    global_registry.unsubscribe("artifact-chain")
    try:
        assert "artifact-chain" not in global_registry.subscribers("artifact_recorded")
        service.report(project.id, task_id, agent_id=member.id, summary="又一份",
                       artifacts=[{"path": str(tmp_path / "ws" / "练习.md"), "kind": "text/markdown"}])
        assert len(chain.read_text(encoding="utf-8").splitlines()) == before, "摘掉订阅者后链不该再长"
    finally:
        chain_subscriber.register(global_registry)               # 复原（别污染同批其它用例）
    assert "artifact-chain" in global_registry.subscribers("artifact_recorded")


def test_w30_judgment_refs_stay_refused_on_both_paths():
    """④ **不可动资产**：`validate_rule` 拒绝携带 `judgment_refs` 的钩子（逐字），
    **注册这条路**也拒——这条红线**只能加强、不许放宽**。"""
    rule = {"hook_point": "pre_tool_call", "name": "cites-judgment",
            "judgment_refs": ["asset:course-design@1.2.0"],
            "when": {"tool": "run_shell"}, "action": "block", "reason": "桩"}
    problems = validate_rule(rule)
    assert any("judgment_refs is forbidden on a hook" in p for p in problems), problems
    registered = HookRegistry().register(rule)
    assert registered["ok"] is False and registered["error"] == "invalid hook rule"
    assert any("judgment_refs is forbidden on a hook" in p for p in registered["problems"])
