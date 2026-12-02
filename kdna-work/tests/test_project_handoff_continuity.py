"""阶段二第 04 线 · 项目交接真实性 —— **转派改变不了"谁写的那一版"**。

路线图 §6 阶段二第 04 行的验收原文：

> A 执行后转派 B、但 B 尚未执行时，不得把 A 的自审算作独立复核；后续改稿要归到
> 正确的员工与尝试，且保留旧版。

三条**能红的反例**（本文件的这一条 ＋ ``test_project_revision_truth.py`` 的两条）：

1. **本文件**：甲写了报告（任务 ``reported``）→ 用户把任务交乙，**乙还没执行** →
   甲再调 ``review(accept)``。修前：``review()`` 只拿**当前接单人**比一比，
   乙 ≠ 甲 ⇒ 甲的**自审**被当成"另一个会话/员工的独立复核"，还写进
   ``independent=True`` 的留痕与 ``review`` 事件。修后：按**待审那一版的作者**判，
   当场拒绝，且**什么都不写**。
2. **本文件**：同一个交接之后，换**真正独立的第三人**丙来复查。修前：记录里的
   ``assignee`` / ``assignee_session`` 被写成**现在的接单人乙**——复查归属落到错误员工。
   修后：绑到**待审那一版的作者甲**，并留下那一版的尝试坐标。

为什么这是产品缺陷而不是测试口味：``independent`` 是"这次收活是另一个机制复验的"
唯一机器可读凭据（``scripts/check_project_contract.py`` 逐条核它恒为真）。让**作者自己**
把 ``independent=True`` 签出来，这条凭据就变成了空话——而"干活的人不是唯一检查者"
（R18③）正是它要守的那条线。
"""

from __future__ import annotations

import pytest

from coworker.projects import (
    InMemoryResidentRoster,
    ProjectError,
    ProjectService,
    ProjectStore,
    ResidentRecord,
)


@pytest.fixture()
def service(tmp_path):
    return ProjectService(ProjectStore(tmp_path / "projects"), InMemoryResidentRoster(),
                          owner="owner")


def _three_members(service):
    """甲写、乙接手、丙独立复查——三个**不同的人**（``force_new`` ⇒ 没有常驻分身牵连）。"""

    project = service.start_project("课程项目", owner="owner", workspace="/tmp/ws")
    service.plan_roles(project.id, [
        {"id": "editor", "title": "编辑", "kind": "specialist"},
        {"id": "review", "title": "审校", "kind": "reviewer"},
    ])
    a = service.add_member(project.id, name="编辑甲", role_id="editor",
                           domain="讲稿", by="user", force_new=True)["agent"].id
    b = service.add_member(project.id, name="编辑乙", role_id="editor",
                           domain="讲稿", by="user", force_new=True)["agent"].id
    c = service.add_member(project.id, name="审校丙", role_id="review",
                           domain="审校", by="user", force_new=True)["agent"].id
    return service.store.get(project.id), a, b, c


def _reported_task(service, project, author, *, summary="第一章写好了", detail="正文在稿里"):
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=author,
        title="写第一章", instructions="照着大纲写", criteria=["有来源"],
    )["task"]
    service.report(project.id, task.id, agent_id=author, summary=summary, detail=detail)
    return task


# --------------------------------------------------------------------------- #
# 反例 ①：转派之后，作者不能变成"独立复查人"
# --------------------------------------------------------------------------- #
def test_a_handover_does_not_turn_the_author_into_an_independent_reviewer(service):
    project, a, b, _c = _three_members(service)
    task = _reported_task(service, project, a)
    service.handoff_task(project.id, task.id, to=b, decided_by="user", reason="甲去休假")

    with pytest.raises(ProjectError) as caught:
        service.review(project.id, task.id, reviewer=a, verdict="accept", reason="我自己看过")

    message = str(caught.value)
    assert "作者" in message and "转派" in message, message
    fresh = service.store.get(project.id)
    now = fresh.task(task.id)
    assert now.status == "reported", "被拒的复查什么都不许改"
    assert not now.review, "被拒的复查不许留下 independent 留痕"
    assert [m for m in fresh.messages if m.kind == "review"] == [], "也不许留下 review 事件"


def test_after_the_handover_target_reports_the_pending_author_moves_to_them(service):
    """乙接手并**真的交了修订版**之后，待审那一版的作者就是乙——归属跟着版本走。"""

    project, a, b, c = _three_members(service)
    task = _reported_task(service, project, a)
    service.handoff_task(project.id, task.id, to=b, decided_by="user")
    service.report(project.id, task.id, agent_id=b, summary="乙的修订版", detail="乙改过的正文")

    # 乙自己交的活，乙不能自己签收（既有红线，逐字不变）
    with pytest.raises(ProjectError, match="修的人不是唯一检查者"):
        service.review(project.id, task.id, reviewer=b, verdict="accept")
    # 甲（上一版的作者）来复查乙这一版：这是"改的人不是唯一检查者"，允许，且绑到乙
    record = service.review(project.id, task.id, reviewer=c, verdict="accept")["task"].review
    assert record["assignee"] == b and record["author"] == b
    assert record["current_assignee"] == b


def test_a_transferred_task_without_author_evidence_refuses_to_claim_independence(service):
    """**转派过但没有作者证据**（老记录 / 残缺对象）⇒ 如实说"证明不了独立"，不默认按接单人放行。"""

    from coworker.projects.models import Agent, Assignment, Project, TaskRecord

    project = Project(
        id="p0123456789ab", title="老项目", goal="写第一章", workspace="/tmp/ws", owner="owner",
        coordinator_agent_id="r-editor-a",
        agents=[Agent(id="r-editor-a", name="编辑甲", project_id="p0123456789ab"),
                Agent(id="r-editor-b", name="编辑乙", project_id="p0123456789ab"),
                Agent(id="r-editor-c", name="审校丙", project_id="p0123456789ab")],
        assignments=[Assignment(id="as1", project_id="p0123456789ab", agent_id="r-editor-a",
                                role_id="r-editor"),
                     Assignment(id="as2", project_id="p0123456789ab", agent_id="r-editor-b",
                                role_id="r-editor"),
                     Assignment(id="as3", project_id="p0123456789ab", agent_id="r-editor-c",
                                role_id="r-review")],
        tasks=[TaskRecord(id="t1", project_id="p0123456789ab", title="写第一章", assignee="r-editor-a",
                          status="reported", criteria=["有来源"])],
    )
    service.store.create(project)
    service.handoff_task(project.id, "t1", to="r-editor-b", decided_by="user", reason="甲去休假")

    with pytest.raises(ProjectError) as caught:
        service.review(project.id, "t1", reviewer="r-editor-c", verdict="accept")
    assert "无法证明这次复查独立" in str(caught.value)


def test_contradicting_author_evidence_refuses_instead_of_guessing(service, tmp_path):
    """**证据互相冲突**（报告事件说是甲、产物记录说是丙）⇒ 说"证明不了独立"，不许挑一个信。"""

    project, a, b, c = _three_members(service)
    artifact = tmp_path / "chapter.md"
    artifact.write_text("# 第一章\n", encoding="utf-8")
    task = service.dispatch(project.id, frm=project.coordinator_agent_id, to=a,
                            title="写第一章", criteria=["有来源"])["task"]
    service.report(project.id, task.id, agent_id=a, summary="完成",
                   artifacts=[{"path": str(artifact), "kind": "text/markdown"}])

    # 制造一处互相冲突的证据：产物记录改口说它是丙做的
    tampered = service.store.get(project.id)
    produced = next(art for art in tampered.artifacts if art.task_id == task.id)
    produced.produced_by = c
    service.store.save(tampered)

    with pytest.raises(ProjectError) as caught:
        service.review(project.id, task.id, reviewer=b, verdict="accept")
    message = str(caught.value)
    assert "无法证明独立" in message and a in message and c in message, message


# --------------------------------------------------------------------------- #
# 机械接线（脚本 provider + 真实临时文件）：**转派 + 改稿**走一遍真引擎循环
# --------------------------------------------------------------------------- #
def test_a_real_engine_revision_after_a_handover_keeps_the_old_version(tmp_path):
    """真引擎（桩 provider）跑两版：甲的旧版逐字留着，乙的修订版归乙。

    自然语言质量留给真实模型窗口；这里只证**机械接线**：真执行 → 真临时文件 → 真汇报 →
    转派 → 打回 → 再执行 → 再汇报，然后**冷重建**核对旧版字节。
    """

    import asyncio
    import hashlib
    import json
    import os
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from stub_model_server import StubModelServer  # noqa: E402

    from coworker.projects import PlaybookService, PlanStore  # noqa: E402
    from coworker.server.manager import SessionManager  # noqa: E402

    from coworker.providers.registry import provider_descriptors  # noqa: E402

    for descriptor in provider_descriptors():  # 桩 provider 不许被真实凭据抢走
        env_key = getattr(descriptor, "env_key", None)
        if env_key:
            os.environ.pop(env_key, None)

    with StubModelServer(reply="第一版：什么是 AI。\n- 定义\n- 为什么现在重要") as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        state = tmp_path / "state"
        state.mkdir(parents=True, exist_ok=True)
        os.environ["COWORKER_STATE_DIR"] = str(state)
        (state / "prefs.json").write_text(json.dumps({
            "default_model": "openai:stub-model", "scratch_base": str(tmp_path / "sessions"),
            "onboarding": {"completed": True},
        }), encoding="utf-8")
        (state / "secrets.json").write_text(json.dumps({
            "provider:openai": {"type": "api_key", "api_key": "stub-key",
                                "base_url": stub.base_url},
        }), encoding="utf-8")
        manager = SessionManager(data_dir=state, workspace=str(workspace))
        service = manager.project_service()
        plans = PlanStore(manager.data_dir / "plans")
        playbook = PlaybookService(service, plans)
        draft = playbook.draft("制作一讲《AI 基础介绍》视频课程，含讲稿与课件",
                               workspace=str(workspace), owner="owner")
        playbook.confirm(draft.id, approved_by="user")
        applied = playbook.apply(draft.id)
        project_id, task_id = applied["project"].id, applied["tasks"][0]
        project = service.store.get(project_id)
        author_a = project.task(task_id).assignee

        assert asyncio.run(manager.run_project_task(project_id, task_id, frm="coordinator"))["ok"]
        first = service.store.get(project_id)
        first_report = dict(first.task(task_id).report)
        first_artifact = next(a for a in first.artifacts if a.task_id == task_id)
        first_bytes = Path(first_artifact.path).read_bytes()
        assert hashlib.sha256(first_bytes).hexdigest() == first_artifact.sha256

        # 用户把活交给另一个人；乙还没动手之前，作者仍是甲（我的改动把这件事写明）
        successor = next(a for a in project.agents
                         if a.id != author_a and not a.archived and a.role != "reviewer")
        service.handoff_task(project_id, task_id, to=successor.id, decided_by="user",
                             reason="甲去休假")
        assert service.store.get(project_id).task(task_id).assignee == successor.id

        # 独立复查（另一个员工）打回 → 乙按打回意见改一版
        reviewer = next(a for a in project.agents if a.role == "reviewer" and not a.archived)
        rejected = service.review(project_id, task_id, reviewer=reviewer.id, verdict="reject",
                                  reason="需要第二版")
        assert rejected["accepted"] is False
        assert rejected["task"].review["assignee"] == author_a, "打回的是**甲那一版**"

        stub.reply = "第二版：什么是 AI、为什么现在重要。\n- 定义\n- 影响"
        assert asyncio.run(manager.run_project_task(project_id, task_id, frm="coordinator"))["ok"]

        # 冷重建：换一个 store 实例从磁盘读（不是内存里的同一个对象）
        rebuilt = ProjectService(ProjectStore(state / "projects"), owner="owner").store.get(project_id)
        now = rebuilt.task(task_id).report
        assert now["author"] == successor.id, "第二版归乙"
        assert now["attempt"], "第二版要带它那一次尝试的坐标"
        superseded = [row for row in now["supersedes"] if row["author"] == author_a]
        assert superseded, "甲的第一版要以版本坐标留在报告里"
        assert superseded[-1]["detail"] == first_report["detail"]
        assert superseded[-1]["artifacts"] == first_report["artifacts"]
        assert Path(first_artifact.path).read_bytes() == first_bytes, "旧版字节没被覆盖"
        assert first_artifact.id in {a.id for a in rebuilt.artifacts}, "旧产物记录仍在"


# --------------------------------------------------------------------------- #
# 反例 ②：独立复查的归属必须落在**待审那一版的作者**上
# --------------------------------------------------------------------------- #
def test_review_attribution_follows_the_pending_version_not_the_current_assignee(service):
    project, a, b, c = _three_members(service)
    task = _reported_task(service, project, a)
    service.handoff_task(project.id, task.id, to=b, decided_by="user", reason="甲去休假")

    result = service.review(project.id, task.id, reviewer=c, verdict="accept", reason="来源齐备")
    record = result["task"].review

    assert result["accepted"] is True
    assert record["independent"] is True
    assert record["reviewer"] == c
    assert record["assignee"] == a, (
        "复查记录要绑到**待审那一版的作者**，而不是转派之后的接单人（这里是乙）"
    )
    assert record["author"] == a
    assert service.store.get(project.id).task(task.id).assignee == b, "接单人仍然是乙——两件事"
    assert record["reviewer_session"] != record["assignee_session"]


def test_a_genuinely_independent_review_after_a_handover_is_still_allowed(service):
    """**不许把转派一律禁掉**：另一个员工照常能收活（拒绝的只是作者自审那一条）。"""

    project, a, b, c = _three_members(service)
    task = _reported_task(service, project, a)
    service.handoff_task(project.id, task.id, to=b, decided_by="user")

    assert service.review(project.id, task.id, reviewer=c, verdict="accept")["accepted"] is True
    # 收活之后乙仍然是这件活的接单人（复查不顶替转派）
    assert service.store.get(project.id).task(task.id).assignee == b


def test_two_instances_of_one_resident_still_cannot_sign_each_other(tmp_path):
    """既有红线一条不减：同一个常驻员工的两个分身互查仍是自审（§11.4）。"""

    residents = InMemoryResidentRoster([
        ResidentRecord(id="r-design-shared", name="设计负责人", role="design",
                       domain="平面设计", skills=["封面版式"], tags=["design"]),
    ])
    service = ProjectService(ProjectStore(tmp_path / "projects"), residents, owner="owner")
    project = service.start_project("设计项目", owner="owner")
    service.plan_roles(project.id, [{"id": "design", "title": "平面设计", "kind": "specialist"}])
    first = service.add_member(project.id, name="设计A", role_id="design", domain="平面设计",
                               by="user", force_new=True)["agent"].id
    second = service.add_member(project.id, name="设计B", role_id="design", domain="平面设计",
                                by="user", force_new=True)["agent"].id
    task = service.dispatch(project.id, frm=project.coordinator_agent_id, to=first,
                            title="封面", criteria=["16:9"])["task"]
    service.report(project.id, task.id, agent_id=first, summary="完成")
    # 两个真项目员工（没有 resident_ref）⇒ 这里放行；有共同分身时才拦。
    assert service.review(project.id, task.id, reviewer=second, verdict="accept")["accepted"] is True

    # 同一个常驻员工的两个分身（命中名册 ⇒ resident_ref 相同）：拦。
    resident_a = service.add_member(project.id, name="设计C", role_id="design",
                                    domain="平面设计", by="user")["agent"].id
    resident_b = service.add_member(project.id, name="设计D", role_id="design",
                                    domain="平面设计", by="user")["agent"].id
    fresh = service.store.get(project.id)
    assert fresh.agent(resident_a).resident_ref == fresh.agent(resident_b).resident_ref == "r-design-shared"
    task2 = service.dispatch(project.id, frm=project.coordinator_agent_id, to=resident_a,
                             title="封面二", criteria=["16:9"])["task"]
    service.report(project.id, task2.id, agent_id=resident_a, summary="完成")
    with pytest.raises(ProjectError, match="另一个员工"):
        service.review(project.id, task2.id, reviewer=resident_b, verdict="accept")
