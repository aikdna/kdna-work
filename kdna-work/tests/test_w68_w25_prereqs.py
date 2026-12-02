"""W25 前置（第 68 回合，2026-09-27）：**三个后端动作 ＋ 两处状态字段 ＋ 一条共用的行菜单**。

第 67 件量出来的结论：Owner 批准的那处可见形状（两处徽标 ＋ hover ``⋮``／右键同一个菜单 ＋
「立即停」二次确认）**今天挂不上去**——缺（甲）三个后端动作、（乙）界面读得到的状态字段、
（丙）一条可共用的行菜单。本件把这三样补齐（**仍然零界面**：本件不画那处形状）。

**三条负向（Owner 点名，写死）**：

* **A · 暂停不得被读成崩溃**：``status=paused`` 是**显式用户意图**，不是错误态 —— 停手理由是
  专属 ``project_paused``，项目状态分流是 ``PROJECT_PAUSED``（409），**不许**退回
  ``nothing_startable``／400／5xx。归档同理走 ``PROJECT_ARCHIVED``（**两个 code 分开**）。
* **B · 暂停不得被读成归档**：暂停的项目**仍在列表里**、``archived_at`` 不动、能**恢复**；
  归档的项目**不许**借 ``resume`` 复活。
* **C · 行菜单不许出现第二套**：实现处数＝1（``components/RowMenu.tsx``，GUI 侧的机器读数在
  ``check_ui_structure.mjs`` 的 ``UI_ROW_MENU_SINGLE``；本文件只做后端那一半）。

**零凭据**：本件不跑模型、不经手任何 key。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.hooks import HOOK_POINTS, registry as hook_registry
from coworker.projects import (
    AssignmentStatus,
    PlaybookService,
    PlanStore,
    ProjectError,
    ProjectStatus,
    TaskStatus,
)
from coworker.projects.session import REFUSAL_HTTP
from coworker.server import create_app
from coworker.server.manager import SessionManager


def _course_project(tmp_path: Path) -> tuple[SessionManager, str]:
    """用既有那条**真**建项链（playbook draft→confirm→apply）造一个项目——不手搓对象。"""

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    playbook = PlaybookService(manager.project_service(), PlanStore(manager.data_dir / "plans"))
    draft = playbook.draft(
        "制作一套《AI 基础》课程：6 讲，每讲 10 分钟，含讲稿与 PPT",
        workspace=str(tmp_path / "ws"), owner="owner",
    )
    playbook.confirm(draft.id, approved_by="user")
    applied = playbook.apply(draft.id)
    return manager, applied["project"].id


def _shape(project) -> dict:
    """落盘形状（＝W31 宪法认的那份），用来逐字段比"改了哪些"。"""

    return json.loads(json.dumps(project.storage_dict(), ensure_ascii=False))


def _changed(before: dict, after: dict) -> set[str]:
    return {key for key in set(before) | set(after) if before.get(key) != after.get(key)}


# ── ① 项目级暂停／恢复：动作 ＋ 三件审计信息 ────────────────────────────────────


def test_pause_project_sets_only_status_and_audit_fields(tmp_path):
    """暂停**只**写 ``status`` ＋ 三件审计信息：成员、任务、产物、事件流一个字节不改。"""

    manager, pid = _course_project(tmp_path)
    service = manager.project_service()
    before = _shape(service.store.get(pid))

    paused = service.pause_project(pid, by="user", reason="先开会，回来再继续")

    assert paused.status == ProjectStatus.PAUSED.value
    assert paused.paused_by == "user"
    assert paused.paused_reason == "先开会，回来再继续"
    assert paused.paused_at > 0
    after = _shape(service.store.get(pid))
    assert _changed(before, after) == {
        "status", "paused_by", "paused_at", "paused_reason", "revision", "updated_at",
    }
    assert service.store.get(pid).status == ProjectStatus.PAUSED.value   # 真落了盘


def test_resume_project_clears_the_three_audit_fields(tmp_path):
    manager, pid = _course_project(tmp_path)
    service = manager.project_service()
    service.pause_project(pid, by="user", reason="开会")

    resumed = service.resume_project(pid)

    assert resumed.status == ProjectStatus.ACTIVE.value
    assert (resumed.paused_by, resumed.paused_at, resumed.paused_reason) == ("", 0.0, "")


def test_both_state_changes_publish_their_existing_hook_points(tmp_path):
    """``project_paused``／``project_resumed`` 是第 46 回合**已经登记**的两个挂点；本件把发布接上。

    **只播事件、不内联"下一步"**——所以这条断言只读"事件到了订阅者手上"，不规定订阅者做什么。
    """

    manager, pid = _course_project(tmp_path)
    service = manager.project_service()
    seen: list[tuple[str, dict]] = []
    for point in ("project_paused", "project_resumed"):
        assert point in HOOK_POINTS, point
        hook_registry.subscribe(point, "w68-probe", lambda event, p=point: seen.append((p, event)))
    try:
        service.pause_project(pid, by="user", reason="开会")
        service.resume_project(pid)
    finally:
        hook_registry.unsubscribe("w68-probe")

    assert [point for point, _ in seen] == ["project_paused", "project_resumed"]
    assert seen[0][1]["project_id"] == pid
    assert seen[0][1]["paused_reason"] == "开会"
    assert seen[1][1]["status"] == ProjectStatus.ACTIVE.value
    assert hook_registry.subscribers("project_paused") == []      # 探针自己收拾干净


# ── ② 负向 A／B：暂停 ≠ 崩溃、暂停 ≠ 归档 ─────────────────────────────────────


def test_negative_a_pause_is_never_read_as_a_crash(tmp_path):
    """**负向 A**：暂停是显式用户意图 ⇒ 停手理由是专属 ``project_paused``，不是"没活了"，也不是报错。"""

    manager, pid = _course_project(tmp_path)
    service = manager.project_service()
    service.pause_project(pid, by="user", reason="开会")

    # ① 停手理由＝专属 code（**不许**冒充 `nothing_startable`，也不许抛错走 5xx）。
    verdict = asyncio.run(manager.continue_project_chain(pid, start=False))
    assert verdict["reason"] == "project_paused", verdict
    assert verdict["reason"] != "nothing_startable"
    assert verdict["paused_reason"] == "开会"
    # ② 项目状态分流：暂停 ⇒ `PROJECT_PAUSED`（409），**不是** 400-参数错、更不是 5xx；
    #    而且**"暂停"与"归档"是两个具名 code**（按键名分流 ⇒ 不会把暂停误当归档）。
    assert REFUSAL_HTTP["PROJECT_PAUSED"] == 409
    assert "PROJECT_PAUSED" in REFUSAL_HTTP and "PROJECT_ARCHIVED" in REFUSAL_HTTP
    assert "PROJECT_PAUSED" != "PROJECT_ARCHIVED"
    # ③ 拒绝别的新动作时，人话说的是「已暂停」——**不是**「已归档」、更不是错误栈。
    project = service.store.get(pid)
    with pytest.raises(ProjectError) as excinfo:
        service.dispatch(pid, frm=project.coordinator_agent_id,
                         to=project.tasks[0].assignee, title="硬塞一件")
    message = str(excinfo.value)
    assert "已暂停" in message and "已归档" not in message, message


def test_negative_b_pause_is_never_read_as_archive(tmp_path):
    """**负向 B**：暂停的项目**仍在列表里**（归档才被藏起来）、``archived_at`` 不动、能恢复。"""

    manager, pid = _course_project(tmp_path)
    service = manager.project_service()
    service.pause_project(pid, by="user", reason="开会")
    assert service.store.get(pid).archived_at in (0, None)

    listed = {project.id: project for project in service.store.list(include_archived=False)}
    assert pid in listed, "暂停的项目必须仍在列表里（否则徽标没有对象可挂）"
    assert listed[pid].status == ProjectStatus.PAUSED.value
    assert service.resume_project(pid).status == ProjectStatus.ACTIVE.value   # 恢复得回来

    # 归档**才是**藏起来那一支，而且**不许**借 resume 复活／不许再按暂停。
    service.pause_project(pid, by="user")
    service.store.archive(pid)
    assert pid not in {p.id for p in service.store.list(include_archived=False)}
    with pytest.raises(ProjectError, match="project_not_paused"):
        service.resume_project(pid)
    with pytest.raises(ProjectError, match="project_archived"):
        service.pause_project(pid, by="user")


# ── ③ 员工级暂停／恢复：只影响那个人 ──────────────────────────────────────────


def test_member_pause_touches_only_that_assignment(tmp_path):
    manager, pid = _course_project(tmp_path)
    service = manager.project_service()
    target = service.store.get(pid).assignments[0].agent_id
    before = _shape(service.store.get(pid))
    others_before = {
        a.agent_id: a.status for a in service.store.get(pid).assignments if a.agent_id != target
    }

    after_pause = service.pause_member(pid, target, reason="他在休假")

    mine = [a for a in after_pause.assignments if a.agent_id == target]
    assert mine and mine[0].status == AssignmentStatus.PAUSED.value
    now = service.store.get(pid)
    assert {a.agent_id: a.status for a in now.assignments if a.agent_id != target} == others_before
    assert _changed(before, _shape(now)) == {"assignments", "revision", "updated_at"}
    # **暂停 ≠ 移出**：身份与产物都还在（归档才是 `archived=True`）。
    assert now.agent(target).archived is False

    resumed = service.resume_member(pid, target)
    assert [a.status for a in resumed.assignments if a.agent_id == target] == [
        AssignmentStatus.ACTIVE.value
    ]


def test_member_pause_refuses_an_unknown_member(tmp_path):
    manager, pid = _course_project(tmp_path)
    with pytest.raises(ProjectError, match="member_missing"):
        manager.project_service().pause_member(pid, "a-nobody")


# ── ④ 两处状态字段：界面读得到（只读投影，不是第二份状态） ──────────────────────


def test_projects_overview_carries_pause_state_and_member_assignment_status(tmp_path):
    manager, pid = _course_project(tmp_path)
    service = manager.project_service()
    member = service.store.get(pid).assignments[0]
    service.pause_member(pid, member.agent_id)
    service.pause_project(pid, by="user", reason="先开会")

    payload = manager.projects_overview(include_archived=False, key="domain")

    row = next(p for p in payload["projects"] if p["id"] == pid)
    assert row["status"] == ProjectStatus.PAUSED.value
    assert (row["paused_by"], row["paused_reason"]) == ("user", "先开会")
    assert row["paused_at"] > 0
    # 员工面板读的那一格：这个人**在本项目**的任职状态（＝ `assignment.status`）。
    paused_rows = [m for m in row["members"] if m["id"] == member.agent_id]
    assert paused_rows and paused_rows[0]["status"] == AssignmentStatus.PAUSED.value


# ── ⑤ HTTP：三个动作各一条路由（用户通道；人话进 error、机器码进 code） ──────────


def test_pause_resume_routes_round_trip(tmp_path):
    manager, pid = _course_project(tmp_path)
    with TestClient(create_app(manager)) as client:
        paused = client.post(f"/v1/projects/{pid}/pause", json={"by": "user", "reason": "开会"})
        assert paused.status_code == 200, paused.text
        assert paused.json()["project"]["status"] == ProjectStatus.PAUSED.value
        assert paused.json()["project"]["paused_reason"] == "开会"

        resumed = client.post(f"/v1/projects/{pid}/resume")
        assert resumed.status_code == 200, resumed.text
        # **负向**：不是暂停状态的"恢复" ⇒ 409 ＋ 机器码（不是 400/500），且人话里不出现机器码。
        again = client.post(f"/v1/projects/{pid}/resume")
        assert again.status_code == 409, again.text
        assert again.json()["code"] == "project_not_paused"
        assert "project_not_paused" not in again.json()["error"]


def test_pause_route_refuses_an_archived_project(tmp_path):
    manager, pid = _course_project(tmp_path)
    manager.project_service().store.archive(pid)
    with TestClient(create_app(manager)) as client:
        refused = client.post(f"/v1/projects/{pid}/pause", json={})
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "project_archived"


def test_member_pause_route_returns_that_assignment_status(tmp_path):
    manager, pid = _course_project(tmp_path)
    target = manager.project_service().store.get(pid).assignments[0].agent_id
    with TestClient(create_app(manager)) as client:
        paused = client.post(f"/v1/projects/{pid}/members/{target}/pause", json={"reason": "休假"})
        assert paused.status_code == 200, paused.text
        assert paused.json()["status"] == AssignmentStatus.PAUSED.value
        resumed = client.post(f"/v1/projects/{pid}/members/{target}/resume")
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["status"] == AssignmentStatus.ACTIVE.value
        missing = client.post(f"/v1/projects/{pid}/members/a-nobody/pause", json={})
        assert missing.status_code == 404, missing.text
        assert missing.json()["code"] == "member_missing"


def test_stop_route_refuses_when_nothing_is_running(tmp_path):
    """「立即停」**没有在跑的活就如实拒绝**——不许假装停了一次。"""

    manager, pid = _course_project(tmp_path)
    with TestClient(create_app(manager)) as client:
        refused = client.post(f"/v1/projects/{pid}/stop")
        assert refused.status_code == 409, refused.text
        body = refused.json()
        assert body["ok"] is False and body["code"] == "project_not_running"
        assert "project_not_running" not in body["error"]


def test_stop_route_refuses_when_the_run_is_not_reachable(tmp_path):
    """任务标着 ``running``、但那一轮的引擎不在本进程里 ⇒ **`project_run_unavailable`**（不谎报已停）。"""

    manager, pid = _course_project(tmp_path)
    service = manager.project_service()

    def mark(project) -> None:
        task = project.tasks[0]
        task.status = TaskStatus.RUNNING.value
        task.runs.append({"session_id": "s-not-here", "started_at": 1.0, "status": "running"})

    service.store.save_with_retry(pid, mark)
    with TestClient(create_app(manager)) as client:
        refused = client.post(f"/v1/projects/{pid}/stop")
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "project_run_unavailable"


def test_stop_interrupts_the_live_engine_without_touching_project_status(tmp_path):
    """真有在跑的那一轮 ⇒ 立即停**调到那个引擎**，且**项目的 ``status`` 一个字节不改**。

    这里用**既有引擎的形状**（不起真模型）：只验"那一轮被要求中断"＋"项目状态没被顺手改"
    （``interrupted`` 是**那次尝试**的状态，由既有收口路径落，见 ``_note_project_task_failure``）。
    """

    manager, pid = _course_project(tmp_path)
    service = manager.project_service()

    class _Engine:
        def __init__(self) -> None:
            self.interrupted = 0

        def request_interrupt(self) -> None:
            self.interrupted += 1

    engine = _Engine()

    def mark(project) -> None:
        task = project.tasks[0]
        task.status = TaskStatus.RUNNING.value
        task.runs.append({"session_id": "s-live", "started_at": 1.0, "status": "running"})

    service.store.save_with_retry(pid, mark)
    before_status = service.store.get(pid).status
    manager._engines["s-live"] = engine
    try:
        result = asyncio.run(manager.interrupt_project_task(pid))
    finally:
        manager._engines.pop("s-live", None)

    assert result["ok"] is True and result["status"] == "interrupting"
    assert engine.interrupted == 1
    assert service.store.get(pid).status == before_status      # **中断 ≠ 暂停 ≠ 归档**
