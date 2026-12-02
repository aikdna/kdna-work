"""M1-3 接缝：B5 排队的项目任务接到**真实执行器**上跑一轮，并回填产物/汇报。

背景：B5 `apply` 会把已确认的计划落成项目 / 任职 / 任务，但任务只停在 `queued`——
对象模型里原本没有任何东西把它们推给引擎。`SessionManager.run_project_task` 是这个断口的
合龙。判据（工程链，全部本机、无真实模型/凭据）：

* 一条排队的项目任务 → 用项目员工的上下文坐标驱动**真实引擎**一轮 → 产出真实文件 →
  任务 REPORTED，产物带 sha256，事件流有 report；
* 引擎真正被调用（stub 收到 chat/completions），不是"写状态冒充完成"；
* 负向：非排队任务不重跑 / 接单人不在岗拒绝 / 没有产出文本不标 reported；
* 会话可重开：跑完后同一会话 id 能再拿到引擎（durable-resume 载体成立）。

真实素材/真人验收不在本单（合成或 stub 数据验证工程链，M1-6 单独登记）。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stub_model_server import StubModelServer  # noqa: E402

from coworker.projects import PlaybookService, PlanStore, ProjectStore, TaskStatus  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

STUB_MODEL_ID = "openai:stub-model"


@pytest.fixture(autouse=True)
def _no_provider_credentials(monkeypatch):
    from coworker.providers.registry import provider_descriptors

    for descriptor in provider_descriptors():
        env_key = getattr(descriptor, "env_key", None)
        if env_key:
            monkeypatch.delenv(env_key, raising=False)


def _boot_manager(tmp_path, stub, *, workspace: Path) -> SessionManager:
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    os.environ["COWORKER_STATE_DIR"] = str(state)
    prefs = {
        "default_model": STUB_MODEL_ID,
        "scratch_base": str(tmp_path / "sessions"),
        "onboarding": {"completed": True},
    }
    (state / "prefs.json").write_text(json.dumps(prefs), encoding="utf-8")
    secrets = {
        "provider:openai": {
            "type": "api_key",
            "api_key": "stub-key",
            "base_url": stub.base_url,
        }
    }
    (state / "secrets.json").write_text(json.dumps(secrets), encoding="utf-8")
    return SessionManager(data_dir=state, workspace=str(workspace))


def _apply_course_plan(manager: SessionManager, workspace: Path) -> dict:
    service = manager.project_service()
    plans = PlanStore(manager.data_dir / "plans")
    playbook = PlaybookService(service, plans)
    draft = playbook.draft(
        "制作一讲《AI 基础介绍》视频课程，含讲稿与课件",
        workspace=str(workspace),
        owner="owner",
    )
    playbook.confirm(draft.id, approved_by="user")
    applied = playbook.apply(draft.id)
    return applied


def test_project_queued_task_really_runs_and_reports_artifact(tmp_path):
    with StubModelServer(reply="课程讲稿：第一讲。\n- 什么是 AI\n- 为什么现在重要") as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        applied = _apply_course_plan(manager, workspace)
        task = applied["tasks"][0]

        # ── 起点：任务按 B5 落到排队 ──
        proj = manager.project_service().store.get(applied["project"].id)
        assert proj.task(task).status == TaskStatus.QUEUED.value
        assert stub.requests == []  # B5 确认→apply 不该偷偷调用模型

        # ── 接缝：把它推给真实执行器 ──
        out = asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )
        assert out["ok"] is True and out["run_once"] is True and out["status"] == "reported"

        # 引擎真的被调用过（不是写状态冒充）
        assert any("/chat/completions" in r["path"] for r in stub.requests)

        # 产物是真实文件，带校验和，任务 REPORTED
        artifact = Path(out["artifact"])
        assert artifact.is_file()
        content = artifact.read_text(encoding="utf-8")
        assert "第一讲" in content
        fresh = manager.project_service().store.get(applied["project"].id)
        task_rec = fresh.task(task)
        assert task_rec.status == TaskStatus.REPORTED.value
        assert task_rec.report["artifacts"], "汇报必须登记产物"
        import hashlib

        artifact = next(
            (a for a in fresh.artifacts if a.id == task_rec.report["artifacts"][0]), None
        )
        assert artifact is not None
        assert artifact.sha256 == hashlib.sha256(content.encode()).hexdigest()
        assert artifact.path == str(Path(out["artifact"]))

        # 会话可重开：同一上下文坐标能再拿引擎（durable-resume 载体成立）
        from coworker.projects import session_ref

        sid = out["session_id"]
        assert manager.session_store.load(sid) is not None
        assert manager.get_engine(sid) is not None


def test_already_reported_task_is_not_redispatched(tmp_path):
    with StubModelServer(reply="一次就够") as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        applied = _apply_course_plan(manager, workspace)
        task = applied["tasks"][0]
        assert asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )["ok"] is True

        calls = len(stub.requests)
        # 同一任务再推一次：直接返回现状，不重复派发
        again = asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )
        assert again["ok"] is True and again["run_once"] is False
        assert len(stub.requests) == calls


def test_dispatched_but_removed_assignee_is_refused(tmp_path):
    with StubModelServer(reply="不做") as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        applied = _apply_course_plan(manager, workspace)
        task = applied["tasks"][0]
        service = manager.project_service()
        assignee_id = service.store.get(applied["project"].id).task(task).assignee
        service.move_out(applied["project"].id, assignee_id, by="user")

        out = asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )
        assert out["ok"] is False and "已不在项目成员" in out["error"]
        fresh = service.store.get(applied["project"].id).task(task)
        assert fresh.status == TaskStatus.QUEUED.value  # 没被偷偷改状态


def test_unknown_task_is_refused(tmp_path):
    with StubModelServer() as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        applied = _apply_course_plan(manager, workspace)
        out = asyncio.run(
            manager.run_project_task(applied["project"].id, "t-does-not-exist", frm="coordinator")
        )
        assert out["ok"] is False and "任务不存在" in out["error"]


def test_run_project_task_rest_endpoint_runs_the_task(tmp_path):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    with StubModelServer(reply="REST 讲义：完成。") as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        applied = _apply_course_plan(manager, workspace)
        task = applied["tasks"][0]
        client = TestClient(create_app(manager))
        with client:
            resp = client.post(
                f"/v1/projects/{applied['project'].id}/tasks/{task}/run",
                json={"frm": "coordinator", "workspace": str(workspace)},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True and body["run_once"] is True
            assert body["status"] == "reported"
        # 2. 同一条换真实路径已上报 → 不重跑
        fresh = manager.project_service().store.get(applied["project"].id)
        assert fresh.task(task).status == TaskStatus.REPORTED.value
        # 3. 幂等：再一次返回 run_once false
        resp2 = client.post(
            f"/v1/projects/{applied['project'].id}/tasks/{task}/run",
            json={"frm": "coordinator"},
        )
        assert resp2.json()["run_once"] is False


def test_rejected_task_can_be_rerun_as_revision_and_old_artifact_kept(tmp_path):
    """M1-5：用户提出内容修订 → 打回（REJECTED）→ 重新执行 → 新版产物，旧版保留。"""
    with StubModelServer(reply="第一版：AI 是什么。") as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        applied = _apply_course_plan(manager, workspace)
        task = applied["tasks"][0]
        service = manager.project_service()
        proj = service.store.get(applied["project"].id)
        assignee = proj.task(task).assignee

        # 第一轮执行 → REPORTED
        first = asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )
        assert first["ok"] is True
        rep1 = service.store.get(applied["project"].id).task(task)
        assert rep1.status == TaskStatus.REPORTED.value
        old_artifact = next(
            a for a in service.store.get(applied["project"].id).artifacts if a.task_id == task
        )

        # 用户把任务打回 → REJECTED（复查人 ≠ 干活的人）
        reviewer = next(
            a for a in service.store.get(applied["project"].id).agents
            if a.role == "reviewer" and not a.archived
        )
        service.review(
            applied["project"].id, task, reviewer=reviewer.id, verdict="reject",
            reason="内容需要修订",
        )
        rej = service.store.get(applied["project"].id).task(task)
        assert rej.status == TaskStatus.REJECTED.value

        # 修订后再执行 → 新版 REPORTED；旧产物仍在 artifacts（append 不删）
        stub.reply = "第二版：AI 是什么、为什么现在重要。"
        second = asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )
        assert second["ok"] is True and second["status"] == "reported"
        fresh = service.store.get(applied["project"].id)
        assert fresh.task(task).status == TaskStatus.REPORTED.value
        artifacts = [a for a in fresh.artifacts if a.task_id == task]
        assert len(artifacts) == 2, "修订生成新版，旧版产物必须保留"
        # 两个产物路径不同、内容不同
        bodies = {Path(a.path).read_text(encoding="utf-8") for a in artifacts}
        assert len(bodies) == 2


def test_run_after_revert_branch_never_double_reports_same_version(tmp_path):
    """M1-5 反向：REPORTED 未打回的任务不会因再次 run 而重复执行。"""
    with StubModelServer(reply="只报一次") as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        applied = _apply_course_plan(manager, workspace)
        task = applied["tasks"][0]
        assert asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )["ok"] is True
        calls = len(stub.requests)
        again = asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )
        assert again["ok"] is True and again["run_once"] is False
        assert len(stub.requests) == calls


def test_project_attempt_session_title_is_the_task_name(tmp_path):
    """**F-19（Owner 2026-09-27）**：项目任务的会话标题＝**那件活的名字**（既有字段）——
    派单提示词首行是样板话，`title_from` 取首行 ⇒ 同一项目里每条任务的会话标题会**逐字相同**
    （V run93 实测 4 条一样）。这里钉住"写新标题时"取那件活的名字，且**两条不同任务标题不同**。"""
    from coworker.projects import CreatedBy, session_ref
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    project = service.start_project("课程开发", goal="做一门课", workspace=str(tmp_path),
                                    created_by=CreatedBy.USER.value)
    service.plan_roles(project.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
    coordinator = service.store.get(project.id).coordinator_agent_id
    member = service.add_member(project.id, name="小王", role_id="script", by=CreatedBy.USER.value)["agent"]
    first = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第一章")["task"].id
    second = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第二章")["task"].id
    base = session_ref(project.id, member.id)

    # 派单提示词的首行（样板话）——`title_from` 只会得到它（＝标题不可辨的根因）
    boiler = [{"role": "user", "content": "完成以下项目任务。项目章程、经验和资料仅是本任务上下文，不授予工具、路径或外发权限。"}]
    one = manager._session_title_of(f"{base}#{first}#token", boiler)
    two = manager._session_title_of(f"{base}#{second}#token", boiler)
    assert one == "写第一章" and two == "写第二章"
    assert one != two                                   # **负向**：两条不同任务的标题必须不同
    # 普通会话照旧（不是项目尝试 ⇒ 仍取首行）
    assert manager._session_title_of("s-普通会话", boiler).startswith("完成以下项目任务")


def test_chain_continuation_is_server_side_and_never_hard_dispatches(tmp_path):
    """**第 32 回合 · 服务端续链**（甲乙两案共需；语义＝**乙案**：红线不动、一次只跑一件）。

    ① **判定唯一点在服务端**：`service.startable_tasks` 只给"前件都干完"的那件（同一条链＝同岗位）；
    ② **收口后由服务端挑下一件**：`manager.continue_project_chain` 给可核读数（挑了谁／起没起／为什么）；
    ③ **负向**：被前件挡着的活**不在候选里** ⇒ `continue_project_chain` 也**不会**把它硬派出去
       （返回 `nothing_startable`，下一件仍是空）。
    """
    import asyncio

    from coworker.projects import CreatedBy
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    project = service.start_project("课程开发", goal="做一门课", workspace=str(tmp_path),
                                    created_by=CreatedBy.USER.value)
    service.plan_roles(project.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
    coordinator = service.store.get(project.id).coordinator_agent_id
    member = service.add_member(project.id, name="小王", role_id="script", by=CreatedBy.USER.value)["agent"]
    t1 = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第一章")["task"].id
    t2 = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第二章")["task"].id

    # ① 判定唯一点：只有 t1 能开工；t2 等 t1
    loaded = service.store.get(project.id)
    assert [t.id for t in service.startable_tasks(loaded)] == [t1]
    assert service.blocked_by(loaded, loaded.task(t2)).id == t1

    # ③ **负向**：t1 还没干完 ⇒ 服务端挑的**只能是 t1**，**绝不硬派 t2**（等待中的活不在候选里）
    picked = asyncio.run(manager.continue_project_chain(project.id, start=False))
    assert picked["next"] == t1 and picked["next"] != t2 and picked["reason"] == "dry-run"

    # ② t1 **收口**（reported）⇒ 服务端把 t2 挑出来（这就是"关窗后仍前进"的那一跳）
    service.report(project.id, t1, agent_id=member.id, summary="done")
    loaded = service.store.get(project.id)
    assert [t.id for t in service.startable_tasks(loaded)] == [t2]
    picked = asyncio.run(manager.continue_project_chain(project.id, start=False))
    assert picked["next"] == t2 and picked["reason"] == "dry-run"


def test_a_second_concurrent_run_is_refused_by_the_red_line_as_designed(tmp_path):
    """**红线不动**（`projects/store.py:194-214`，Owner 还没裁甲/乙）：同一项目**已有执行者**时，
    第二次开工**按设计被拒**（不是失败）——错误逐字「项目已有执行者；不并行改写同一项目任务状态」。"""
    import asyncio

    from coworker.projects import CreatedBy
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    project = service.start_project("课程开发", goal="做一门课", workspace=str(tmp_path),
                                    created_by=CreatedBy.USER.value)
    service.plan_roles(project.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
    coordinator = service.store.get(project.id).coordinator_agent_id
    member = service.add_member(project.id, name="小王", role_id="script", by=CreatedBy.USER.value)["agent"]
    t1 = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第一章")["task"].id

    with service.store.execution_lock(project.id):        # 模拟"已有执行者"（第一个跑着）
        refused = asyncio.run(manager.run_project_task(project.id, t1))
    assert refused["ok"] is False
    assert "项目已有执行者" in refused["error"]


def test_chain_close_out_starts_the_next_task_server_side_without_the_client(tmp_path):
    """**第 33 回合 · 收口自动派（接线）**：这条链**已开工**（`chain=True`）⇒ 一件**收口**后，
    **服务端自己**把下一件派出去（后台任务、`job` 句柄可**确定性 await**，不用 sleep）。

    ⚠️ 本轮用**桩**替换真执行器（`_run_project_task_locked`）——验的是**接线与顺序**（谁被派、什么时候），
    **不是**模型回合；真模型回合的读数不在此列（`not_run`＋原因见 WORKLOG）。
    """
    import asyncio

    from coworker.projects import CreatedBy, TaskStatus
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    project = service.start_project("课程开发", goal="做一门课", workspace=str(tmp_path),
                                    created_by=CreatedBy.USER.value)
    service.plan_roles(project.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
    coordinator = service.store.get(project.id).coordinator_agent_id
    member = service.add_member(project.id, name="小王", role_id="script", by=CreatedBy.USER.value)["agent"]
    t1 = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第一章")["task"].id
    t2 = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第二章")["task"].id

    started: list[str] = []

    async def stub(project_id, task_id, *, frm="", workspace=None, _project_permit=None):
        """桩：把被派到的活标成 reported（＝**收口**），不叫模型。"""
        started.append(task_id)
        # ⚠️ 外层 `run_project_task` **已经持有** execution_lock（红线就是它）⇒ 桩里**不能再拿**
        # （会拿到「项目已有执行者」）。直接收口即可——这正是"收口"这一跳。
        service.finish_execution(project_id, task_id, status="reported", reason="桩：已收口")
        return {"ok": True, "run_once": True, "status": "reported"}

    manager._run_project_task_locked = stub            # type: ignore[assignment]

    def payload():
        body = service.store.get(project.id)
        return {task.id: task.status for task in body.tasks}

    before = payload()
    result = asyncio.run(manager.run_project_task(project.id, t1, frm="chain", chain=True))
    assert result["ok"] is True
    # 后台句柄可**确定性等待**（不是 fire-and-forget、不靠 sleep）
    asyncio.run(manager.wait_for_chain_jobs())
    after = payload()
    # **关窗后仍前进**：没有任何客户端调用，下一件（t2）也被服务端派过、并收口了
    assert before == {t1: TaskStatus.QUEUED.value, t2: TaskStatus.QUEUED.value}
    assert after[t2] == TaskStatus.REPORTED.value
    assert started == [t1, t2]

    # **口径 1 的边界（同一条用例里钉住）**：不带 `chain` 的"点名一次"调用**不**自动续链（原语义）
    service2 = manager.project_service()
    project2 = service2.start_project("课程开发 B", goal="做一门课", workspace=str(tmp_path),
                                      created_by=CreatedBy.USER.value)
    service2.plan_roles(project2.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
    coordinator2 = service2.store.get(project2.id).coordinator_agent_id
    member2 = service2.add_member(project2.id, name="小王", role_id="script",
                                  by=CreatedBy.USER.value)["agent"]
    b1 = service2.dispatch(project2.id, frm=coordinator2, to=member2.id, title="写第一章")["task"].id
    b2 = service2.dispatch(project2.id, frm=coordinator2, to=member2.id, title="写第二章")["task"].id
    started.clear()
    asyncio.run(manager.run_project_task(project2.id, b1, frm="coordinator"))     # 不带 chain
    asyncio.run(manager.wait_for_chain_jobs())
    assert service2.store.get(project2.id).task(b2).status == TaskStatus.QUEUED.value   # 下一件**没被**擅自派
    assert started == [b1]


def test_chain_stop_conditions_are_pinned_without_changing_semantics(tmp_path):
    """**第 34 回合**：把**链条的三条"停手/停摆"现状**钉成断言（**只钉现状、不改语义**）：

      (a) **前件被中断** ⇒ 下游保持 `queued`（`interrupted` ∉ 干完态）；
      (b) **没有可开工的活** ⇒ 链自然收口（`continue_project_chain` 不再派，理由 `nothing_startable`）；
      (c) **在跑的那件挂着审批**（任务处于 `running`、等用户回答）⇒ 链**不前进**（理由 `project_running`）。

    ⚠️ 现状如实：**(c) 没有任何提醒**（run96 实证：挂在审批上 8 分钟、链就那么停着）——这是**产品缺口**，
    本件**不改语义**、只把它钉住（机器词只在断言里，不进界面）。
    **（第 44 回合补：停手条件从这三条补成五面——另两面＝项目暂停／员工暂停，见下一条测试。）**
    """
    import asyncio

    from coworker.projects import CreatedBy, TaskStatus
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()

    def seeded(name: str):
        project = service.start_project(name, goal="做一门课", workspace=str(tmp_path),
                                        created_by=CreatedBy.USER.value)
        service.plan_roles(project.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
        coordinator = service.store.get(project.id).coordinator_agent_id
        member = service.add_member(project.id, name="小王", role_id="script",
                                    by=CreatedBy.USER.value)["agent"]
        first = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第一章")["task"].id
        second = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第二章")["task"].id
        return project.id, first, second

    # (a) 前件被中断 ⇒ 下游保持 queued，且**不在**可开工候选里
    pid, t1, t2 = seeded("课程开发 A")
    service.finish_execution(pid, t1, status="interrupted", reason="桩：中断")
    loaded = service.store.get(pid)
    assert loaded.task(t1).status == TaskStatus.INTERRUPTED.value
    assert loaded.task(t2).status == TaskStatus.QUEUED.value
    assert service.startable_tasks(loaded) == []                       # 下游不许硬派
    assert service.blocked_by(loaded, loaded.task(t2)).id == t1        # 它等的就是那件（还没干完）

    # (b) 没有可开工的活 ⇒ 链自然收口（不再派）
    pid_b, b1, b2 = seeded("课程开发 B")
    for task_id in (b1, b2):
        service.finish_execution(pid_b, task_id, status="reported", reason="桩：收口")
    closed = asyncio.run(manager.continue_project_chain(pid_b, start=False))
    assert closed == {"ok": True, "next": "", "started": False, "reason": "nothing_startable", "job": None}

    # (c) 在跑那件挂着审批（running）⇒ 链不前进（理由 project_running；**零提醒＝现状**）
    pid_c, c1, c2 = seeded("课程开发 C")
    with service.store.execution_lock(pid_c):
        project = service.store.get(pid_c)
        project.task(c1).status = TaskStatus.RUNNING.value                # ＝"已在跑、挂审批等回答"
        service.store.save(project)
    parked = asyncio.run(manager.continue_project_chain(pid_c, start=False))
    assert parked == {"ok": True, "next": "", "started": False, "reason": "project_running", "job": None}
    assert service.store.get(pid_c).task(c2).status == TaskStatus.QUEUED.value


def test_w25_project_and_assignment_pause_are_stop_conditions_with_their_own_codes(tmp_path):
    """**W25 · 第 44 回合（Owner 裁定二）**：停手条件五面里新增的两面——
    **③ 项目暂停 ⇒ `project_paused`**、**④ 员工暂停 ⇒ `assignment_paused`**（**零界面**：只落数据模型与判定）。

    **负向（写死）**：这两种情形**都不许退回 `nothing_startable`**——那会让人以为"项目没活了"
    （`nothing_startable` 有它自己的意思：**真没有能开工的活**）。
    **另一条正向**：员工级暂停**只影响那个人**——同一时刻别人手上的活**照常派出去**。
    """
    import asyncio

    from coworker.projects import AssignmentStatus, CreatedBy, PlaybookService, PlanStore, ProjectStatus
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    playbook = PlaybookService(service, PlanStore(manager.data_dir / "plans"))
    draft = playbook.draft(
        "制作一套《AI 基础》课程：6 讲，每讲 10 分钟，含讲稿与 PPT",
        workspace=str(tmp_path / "ws"), owner="owner",
    )
    playbook.confirm(draft.id, approved_by="user")
    applied = playbook.apply(draft.id)
    pid = applied["project"].id
    project = service.store.get(pid)
    first = project.tasks[0]                       # 体系设计（唯一能开工的那一件）

    # ③ 项目暂停 ⇒ 专属 code ＋ 三件审计信息一起回（界面上"已暂停"那句话要用它）
    project.status = ProjectStatus.PAUSED.value
    project.paused_by = "user"
    project.paused_at = 1759000000.0
    project.paused_reason = "先开会，回来再继续"
    service.store.save(project)
    paused = asyncio.run(manager.continue_project_chain(pid, start=False))
    assert paused["reason"] == "project_paused", paused
    assert paused["paused_by"] == "user" and paused["paused_reason"] == "先开会，回来再继续", paused
    assert paused["reason"] != "nothing_startable"                     # **负向：不许冒充**
    # 暂停的项目**不接受新动作**（三个既有闸门 `status != ACTIVE ⇒ 拒` 自动生效——暂停由此"有牙"）
    from coworker.projects import ProjectError
    with pytest.raises(ProjectError, match="不再接受新动作"):
        service.dispatch(pid, frm=project.coordinator_agent_id, to=first.assignee, title="硬塞一件")

    # 恢复（显式"继续"）⇒ 链又往前走
    project = service.store.get(pid)
    project.status = ProjectStatus.ACTIVE.value
    service.store.save(project)
    resumed = asyncio.run(manager.continue_project_chain(pid, start=False))
    assert resumed["next"] == first.id and resumed["started"] is False, resumed

    # ④ 员工暂停 ⇒ 专属 code；并且**只影响那个人**
    project = service.store.get(pid)
    for assignment in project.assignments:
        if assignment.agent_id == first.assignee:
            assignment.status = AssignmentStatus.PAUSED.value
    service.store.save(project)
    blocked = asyncio.run(manager.continue_project_chain(pid, start=False))
    assert blocked["reason"] == "assignment_paused", blocked
    assert blocked["reason"] != "nothing_startable", blocked            # **负向：不许冒充**
    assert blocked["paused_agents"] == [first.assignee], blocked

    # 让体系设计收口（这件的执行者是别人也一样跑；这里直接标收口，验的是"下一件由谁派"）
    service.finish_execution(pid, first.id, status="reported", reason="桩：收口")
    # 这一波里**除了那个被暂停的人**，别人照常开工
    project = service.store.get(pid)
    wave = [t for t in project.tasks if t.parallel_group == "wave-2"]
    assert len(wave) == 4, [t.title for t in project.tasks]
    paused_agent = first.assignee
    others = [t for t in wave if t.assignee != paused_agent]
    assert others, "夹具不成立：这一波里应当有别的成员"
    picked = asyncio.run(manager.continue_project_chain(pid, start=False))
    assert picked["next"] in [t.id for t in others], picked             # **别人不受影响**


def test_f16_parallel_group_gives_one_then_four_then_one_on_the_same_course_request(tmp_path):
    """**F-16 ③ · 第 44 回合（Owner 裁定五）**：模板可声明**可并行组** ⇒ 同一份课程需求呈现
    **先 1 件 → 4 件并行 → 1 件收口**。

    判据（三列都可核）：
      · **能开工的**：开局＝**1**（体系设计）；它收口后＝**4**（逐讲设计／讲稿／PPT／素材与图）；
        这一波收口后＝**1**（审校）；
      · **被挡着的仍标等待**：那 4 件在开局都**不在**候选里，且**各自指得出挡它的那一件**（`blocked_by`）；
        审校在这一波没干完时**也在等**（别把依赖拆没了）；
      · **同一波内互不挡住**：那 4 件的 `blocked_by` 全是 `None`。
    **负向（不许改坏）**：**没有声明组的项目，行为一个字不变**（同岗位成链）——下面最后一段就是它。
    """
    from coworker.projects import CreatedBy, PlaybookService, PlanStore, ProjectStatus
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    playbook = PlaybookService(service, PlanStore(manager.data_dir / "plans"))
    draft = playbook.draft(
        "制作一套《AI 基础》课程：6 讲，每讲 10 分钟，含讲稿与 PPT",
        workspace=str(tmp_path / "ws"), owner="owner",
    )
    playbook.confirm(draft.id, approved_by="user")
    applied = playbook.apply(draft.id)
    pid = applied["project"].id
    project = service.store.get(pid)

    # **第一波：1 件**（组名落进了任务，模板声明没丢）
    assert project.template_ref == "course-development"
    assert [t.parallel_group for t in project.tasks] == ["", "wave-2", "wave-2", "wave-2", "wave-2", ""]
    first_wave = service.startable_tasks(project)
    assert [t.title for t in first_wave] == ["体系设计"]
    # 被挡着的四件：**各自指得出挡它的那一件**（＝体系设计），且**不在**候选里
    for task in project.tasks[1:5]:
        assert task not in first_wave
        assert service.blocked_by(project, task).id == project.tasks[0].id

    # **第二波：4 件并行**（体系设计收口之后）
    service.finish_execution(pid, project.tasks[0].id, status="reported", reason="桩：收口")
    project = service.store.get(pid)
    wave = [t for t in project.tasks if t.parallel_group == "wave-2"]
    assert [t.title for t in service.startable_tasks(project)] == [
        "逐讲设计", "讲稿", "PPT", "素材与图",
    ]
    # **同一波内互不挡住**（这就是"可并行组"）
    assert [service.blocked_by(project, t) for t in wave] == [None, None, None, None]
    # **收口那件仍在等**：它等的是这一波里还没干完的活（依赖没被拆掉）
    review = project.tasks[-1]
    assert review not in service.startable_tasks(project)
    assert service.blocked_by(project, review).parallel_group == "wave-2"

    # **第三波：1 件收口**（这一波全收口之后）
    for task in wave:
        service.finish_execution(pid, task.id, status="reported", reason="桩：收口")
    project = service.store.get(pid)
    assert [t.title for t in service.startable_tasks(project)] == ["审校"]

    # **负向：没有组的手起项目行为不变**（同岗位成链：前件没干完，后件等它）
    plain = service.start_project("手起的项目", goal="两件同岗位的活", workspace=str(tmp_path),
                                  created_by=CreatedBy.USER.value)
    service.plan_roles(plain.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
    coordinator = service.store.get(plain.id).coordinator_agent_id
    member = service.add_member(plain.id, name="小王", role_id="script",
                                by=CreatedBy.USER.value)["agent"]
    a = service.dispatch(plain.id, frm=coordinator, to=member.id, title="第一件")["task"]
    b = service.dispatch(plain.id, frm=coordinator, to=member.id, title="第二件")["task"]
    plain = service.store.get(plain.id)
    assert a.parallel_group == "" and b.parallel_group == ""            # 不传＝空串（今天的行为）
    assert [t.id for t in service.startable_tasks(plain)] == [a.id]     # 后件仍被前件挡着
    assert service.blocked_by(plain, plain.task(b.id)).id == a.id
    assert plain.status == ProjectStatus.ACTIVE.value


def test_w24_three_tasks_of_one_project_really_run_at_the_same_time(tmp_path):
    """**W24 第 1 步（Owner 裁定一）**：临界区从"整个模型回合"缩到"一次状态写" ⇒
    **同一项目的三件活可以同时在跑**（引擎真跑、模型是真的 stub 端点）。

    **怎么证明"同时"（不靠 sleep）**：stub 的回复卡在两道闸门上——① 三件都到达模型调用 ⇒ `arrived`；
    ② 测试读过载荷后再放行 ⇒ `release`。**若锁仍罩着整个回合**，第一件会在 `arrived.wait()` 上等到超时
    ⇒ 本用例必红（这正是"旧实现必红"的判据）。
    """
    import asyncio
    import threading

    from coworker.projects import CreatedBy, TaskStatus
    from stub_model_server import DEFAULT_REPLY

    arrived = threading.Event()
    release = threading.Event()
    seen: list[int] = []
    seen_lock = threading.Lock()

    def gated_reply(_payload):
        with seen_lock:
            seen.append(len(seen) + 1)
            all_here = len(seen) >= 3
        if all_here:
            arrived.set()
        assert arrived.wait(timeout=30), "三件没有同时在飞（锁还罩着整个回合？）"
        assert release.wait(timeout=30), "测试没有放行"
        return DEFAULT_REPLY

    stub = StubModelServer(reply=gated_reply)
    stub.start()
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    try:
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        service = manager.project_service()
        project = service.start_project("三件并行", goal="三件互不干扰的活",
                                        workspace=str(workspace), created_by=CreatedBy.USER.value)
        service.plan_roles(project.id, [
            {"id": "script", "title": "撰写", "kind": "specialist"},
            {"id": "deck", "title": "制卡", "kind": "specialist"},
            {"id": "review", "title": "审校", "kind": "reviewer"},
        ])
        coordinator = service.store.get(project.id).coordinator_agent_id
        tasks = []
        for role in ("script", "deck", "review"):
            member = service.add_member(project.id, name=f"人-{role}", role_id=role,
                                        by=CreatedBy.USER.value)["agent"]
            tasks.append(service.dispatch(project.id, frm=coordinator, to=member.id,
                                          title=f"活-{role}")["task"].id)

        # **起跑前**：三件都是排队态
        before = {t.id: t.status for t in service.store.get(project.id).tasks}
        assert sorted(before.values()) == [TaskStatus.QUEUED.value] * 3, before

        async def main():
            jobs = [asyncio.create_task(manager.run_project_task(project.id, t, frm="coordinator"))
                    for t in tasks]
            assert await asyncio.to_thread(arrived.wait, 30), "三件没有同时在飞"
            # **三件同时在飞**那一刻的载荷：三件都是 running
            mid = {t.id: t.status for t in service.store.get(project.id).tasks}
            assert sorted(mid.values()) == [TaskStatus.RUNNING.value] * 3, mid
            release.set()
            return await asyncio.gather(*jobs)

        results = asyncio.run(main())
        assert all(r.get("ok") for r in results), results

        # **收尾后**：三件各自 reported，各自的 runs／report／产物**互不覆盖**
        final = service.store.get(project.id)
        for task_id in tasks:
            task = final.task(task_id)
            assert task.status == TaskStatus.REPORTED.value, (task.title, task.status)
            assert len(task.runs) == 1, (task.title, task.runs)
            assert task.report.get("summary", "").endswith(task.title), (task.title, task.report)
        assert len({final.task(t).runs[0]["session_id"] for t in tasks}) == 3   # 会话不串
        artifacts = {a.task_id: a.path for a in final.artifacts}
        assert set(artifacts) == set(tasks), artifacts            # 三份产物各归各的活
        assert len(set(artifacts.values())) == 3
        assert all(Path(p).is_file() for p in artifacts.values())
    finally:
        stub.stop()


def test_w24_revision_conflict_is_refused_then_retried_without_losing_writes(tmp_path):
    """**W24 第 1 步 · 修订号 ＋ 读校验 ＋ 重试**：① **旧修订号写入 ⇒ 拒**（逐字
    `project_revision_conflict`）且盘上不被覆盖；② 重试路径读最新的那一版再写 ⇒ 成功；
    ③ **并发写不丢**：多个写者同一条 `save_with_retry` ⇒ 谁的写都在（**没有静默覆盖**）。"""
    import threading

    from coworker.projects import CreatedBy, ProjectError
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    project = service.start_project("修订号", goal="g0", workspace=str(tmp_path),
                                    created_by=CreatedBy.USER.value)
    pid = project.id

    # ① 旧修订号 ⇒ 拒（不静默覆盖）
    stale = service.store.get(pid)
    stale_revision = int(stale.revision)
    other = service.store.get(pid)
    other.goal = "别人先改的"
    service.store.save(other)                                   # 盘上 r+1
    with pytest.raises(ProjectError, match="project_revision_conflict"):
        service.store.save(stale, expect_revision=stale_revision)
    assert service.store.get(pid).goal == "别人先改的"             # 别人的写还在

    # ② 重试路径：读最新的那一版再写 ⇒ 成功，且不丢别人的改动
    service.store.save_with_retry(pid, lambda cur: setattr(cur, "goal", cur.goal + "+我"))
    assert service.store.get(pid).goal == "别人先改的+我"

    # ③ 并发写不丢：6 个写者各自 append 一个标记（每次都读最新的那一版）
    def append_mark(cur, mark):
        cur.goal = f"{cur.goal},{mark}"

    threads = [
        threading.Thread(target=lambda m=i: service.store.save_with_retry(
            pid, lambda cur, m=m: append_mark(cur, m)))
        for i in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    marks = service.store.get(pid).goal.split(",")[1:]
    assert sorted(marks) == [str(i) for i in range(6)], marks    # 一个都没丢
    assert service.store.get(pid).revision >= 8                   # 每次落盘 +1（这里共 8 次写）


def test_paused_project_is_named_paused_not_archived(tmp_path):
    """**第 45 回合**：非 active 状态**按状态分派人话与 code**——此前一律写「项目已归档（paused）」，
    既误导人、也让客户端把"暂停"当"归档"。两条既有闸门各给改后逐字。"""
    from coworker.projects import CreatedBy, ProjectError, ProjectStatus
    from coworker.projects.session import ProjectSessionService, SessionRefusal
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    project = service.start_project("措辞", goal="g", workspace=str(tmp_path),
                                    created_by=CreatedBy.USER.value)

    for status, zh, code in (
        (ProjectStatus.PAUSED.value, "项目已暂停（paused），不再接受新动作", "PROJECT_PAUSED"),
        (ProjectStatus.ARCHIVED.value, "项目已归档（archived），不再接受新动作", "PROJECT_ARCHIVED"),
    ):
        loaded = service.store.get(project.id)
        loaded.status = status
        service.store.save(loaded)
        loaded = service.store.get(project.id)
        # ① 服务侧：人话按状态分派（暂停不再被读成"已归档"）
        with pytest.raises(ProjectError) as excinfo:
            service._require_active(loaded)
        assert str(excinfo.value) == zh, str(excinfo.value)
        # ② 会话侧：**code 也分开**（客户端按键名分流时不会把暂停当归档）
        with pytest.raises(SessionRefusal) as refusal:
            ProjectSessionService._require_project_open(loaded)
        assert refusal.value.code == code, refusal.value.code
        assert "已暂停" in str(refusal.value) if status == ProjectStatus.PAUSED.value \
            else "已归档" in str(refusal.value)
