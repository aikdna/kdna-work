"""B1 单元门 —— 对象模型的**红线**与两条回归（都是 e2e 第一版真踩出来的缺陷）。

这里测的是"会拒绝的东西"，不是"能跑通的东西"：能跑通由 ``e2e-workspace/verify_project_object_model.py``
那条真实路径证明；这个文件确保**每条红线是一条断言**，别人改坏了会当场红。

跑：``cd kdna-work && python -m pytest tests/test_project_object_model.py -q``
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coworker.projects import (
    MAX_PROJECT_AGENTS_PER_PROJECT,
    Agent,
    AssignmentStatus,
    Charter,
    CreatedBy,
    InMemoryResidentRoster,
    ProjectError,
    ProjectService,
    ProjectStore,
    ResidentRecord,
    RoleKind,
    TaskStatus,
    Tenure,
    project_worthiness,
)


@pytest.fixture()
def service(tmp_path):
    residents = InMemoryResidentRoster(
        [
            ResidentRecord(
                id="r-design",
                name="设计负责人",
                role="design",
                domain="平面设计",
                skills=["封面版式"],
                tags=["design"],
            )
        ]
    )
    return ProjectService(ProjectStore(tmp_path / "projects"), residents, owner="owner")


def _project_with_roles(service, *roles):
    project = service.start_project("测试项目", owner="owner")
    service.plan_roles(project.id, [{"id": r, "title": r} for r in roles])
    return service.store.get(project.id)


# ── 红线：创建权 ────────────────────────────────────────────────────────────
def test_agent_cannot_create_a_resident_employee():
    """R21/R23：Agent 只能**提议**，永远不能创建常驻员工。"""

    with pytest.raises(ProjectError, match="常驻员工只能由用户创建"):
        Agent(id="r-x-0001", name="偷偷建的", tenure=Tenure.RESIDENT.value,
              created_by=CreatedBy.AGENT.value)
    # 用户创建同一个身份是允许的
    assert Agent(id="r-x-0002", name="用户建的", tenure=Tenure.RESIDENT.value,
                 created_by=CreatedBy.USER.value).is_resident


def test_project_tenure_must_name_its_project():
    with pytest.raises(ProjectError, match="必须带 project_id"):
        Agent(id="j-x-0001", name="无主", tenure=Tenure.PROJECT.value, created_by="user")
    with pytest.raises(ProjectError, match="不挂在单个项目上"):
        Agent(id="r-x-0003", name="跨项目", tenure=Tenure.RESIDENT.value,
              created_by="user", project_id="p000000000000")


def test_budget_may_only_warn_never_interrupt():
    """计划 §1 不变式 #4「不中途要额度」——额度是计量与可见。"""

    with pytest.raises(ProjectError, match="on_exceed"):
        Agent(id="j-x-0002", name="x", created_by="user", project_id="p000000000000",
              budget={"on_exceed": "block"})
    assert Agent(id="j-x-0003", name="x", created_by="user", project_id="p000000000000",
                 budget={"on_exceed": "warn"}).budget["on_exceed"] == "warn"


# ── 回归 1：同一个项目里的成员 id 必须各不相同 ──────────────────────────────
def test_member_ids_are_unique_inside_a_project(service):
    """e2e 第一版把三个成员生成成了同一个 id（中文名 slug 之后为空）。

    后果不是"不好看"——它让**复查人 == 干活的人**同时成立、让"无关成员看不到过程"变成
    看得到。所以这条必须是一条断言。
    """

    project = _project_with_roles(service, "script", "ppt", "design")
    ids = [
        service.add_member(project.id, name="讲稿员", role_id="script",
                           domain="讲稿", by="agent",
                           actor=project.coordinator_agent_id)["agent"].id,
        service.add_member(project.id, name="PPT 制作员", role_id="ppt",
                           domain="课件", by="agent",
                           actor=project.coordinator_agent_id)["agent"].id,
        service.add_member(project.id, name="设计", role_id="design",
                           domain="平面设计", by="agent",
                           actor=project.coordinator_agent_id)["agent"].id,
    ]
    assert len(set(ids)) == 3, ids
    assert len(set(ids) | {project.coordinator_agent_id}) == 4


# ── 回归 2：读回来的项目必须是对象，不是 dict ───────────────────────────────
def test_roundtrip_rehydrates_nested_objects(service):
    project = _project_with_roles(service, "ppt")
    member = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by="agent", actor=project.coordinator_agent_id,
    )
    reloaded = service.store.get(project.id)
    assert isinstance(reloaded.roles[0], object) and hasattr(reloaded.roles[0], "id")
    assert isinstance(reloaded.agent(member["agent"].id), Agent)
    assert isinstance(reloaded.agent(member["agent"].id).charter, Charter)
    # 而且能**继续跑**：读回来再派单不炸
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=member["agent"].id,
        title="继续做", criteria=["有产物"],
    )["task"]
    assert task.assignee == member["agent"].id


# ── 复查闸门 ───────────────────────────────────────────────────────────────
def test_review_refuses_self_review_and_missing_criteria(service):
    project = _project_with_roles(service, "ppt")
    member = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by="agent", actor=project.coordinator_agent_id,
    )
    agent_id = member["agent"].id

    with_criteria = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=agent_id,
        title="有判据", criteria=["一页一个点"],
    )["task"]
    service.report(project.id, with_criteria.id, agent_id=agent_id, summary="好了")
    with pytest.raises(ProjectError, match="修的人不是唯一检查者"):
        service.review(project.id, with_criteria.id, reviewer=agent_id, verdict="accept")

    without = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=agent_id, title="没判据"
    )["task"]
    service.report(project.id, without.id, agent_id=agent_id, summary="好了")
    with pytest.raises(ProjectError, match="没有判据的任务不许标完成"):
        service.review(project.id, without.id,
                       reviewer=project.coordinator_agent_id, verdict="accept")
    # 但没有判据**可以被打回**——判据卡的是"算完成"，不是"给反馈"
    assert service.review(
        project.id, without.id, reviewer=project.coordinator_agent_id,
        verdict="reject", reason="缺判据",
    )["accepted"] is False
    assert service.store.get(project.id).task(without.id).status == TaskStatus.REJECTED.value


def test_review_requires_the_task_to_be_reported_first(service):
    project = _project_with_roles(service, "ppt")
    member = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by="agent", actor=project.coordinator_agent_id,
    )
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=member["agent"].id,
        title="还没干", criteria=["有产物"],
    )["task"]
    with pytest.raises(ProjectError, match="还没汇报"):
        service.review(project.id, task.id,
                       reviewer=project.coordinator_agent_id, verdict="accept")


# ── 可见性（R25③ 选项①） ───────────────────────────────────────────────────
def test_visibility_process_is_limited_to_parties_and_coordinator(service):
    project = _project_with_roles(service, "ppt", "script")
    doer = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    bystander = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="讲稿",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=doer,
        title="做", criteria=["一条"],
    )["task"]
    service.report(project.id, task.id, agent_id=doer, summary="过程细节")
    process = next(m for m in service.store.get(project.id).messages if m.kind == "report")

    assert service.visible_to(project.id, process.id, doer) is True
    assert service.visible_to(project.id, process.id, project.coordinator_agent_id) is True
    assert service.visible_to(project.id, process.id, bystander) is False
    assert service.visible_to(project.id, process.id, "owner") is True  # 用户永远看全部

    service.review(project.id, task.id,
                   reviewer=project.coordinator_agent_id, verdict="accept")
    conclusion = next(m for m in service.store.get(project.id).messages if m.kind == "review")
    assert service.visible_to(project.id, conclusion.id, bystander) is True


# ── 记忆三层 ───────────────────────────────────────────────────────────────
def test_memory_layers_do_not_leak(service):
    project = _project_with_roles(service, "ppt")
    member = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by="agent", actor=project.coordinator_agent_id,
    )
    with pytest.raises(ProjectError, match="个人记忆只属于常驻员工"):
        service.remember(project.id, layer="personal", content="x",
                         agent_id=member["agent"].id)
    with pytest.raises(ProjectError, match="组织记忆不由项目改写"):
        service.remember(project.id, layer="organization", content="x")
    assert service.remember(project.id, layer="project", content="只有本项目").layer == "project"


def test_experience_promotion_is_a_one_way_gate(service):
    project = _project_with_roles(service, "ppt")
    doer = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=doer,
        title="做", criteria=["一条"],
    )["task"]
    service.report(project.id, task.id, agent_id=doer, summary="好了")

    with pytest.raises(ProjectError, match="干着活不能改共享记忆"):
        service.propose_promotion(project.id, agent_id=doer, task_id=task.id, content="x")

    service.review(project.id, task.id,
                   reviewer=project.coordinator_agent_id, verdict="accept")
    promotion = service.propose_promotion(
        project.id, agent_id=doer, task_id=task.id, content="每页只讲一个点"
    )
    # 项目员工没有个人记忆可写 —— 先转常驻
    with pytest.raises(ProjectError, match="先转常驻"):
        service.decide_promotion_proposal(
            project.id, promotion.id, decision="accept", decided_by="user"
        )


def test_promoted_experience_lands_on_the_resident_not_the_project_member(service):
    """分身把经验晋升上去，落到**常驻员工**的个人记忆里——不是留在分身身上。"""

    project = _project_with_roles(service, "design")
    designer = service.add_member(
        project.id, name="设计", role_id="design", domain="平面设计",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=designer,
        title="封面", criteria=["16:9"],
    )["task"]
    service.report(project.id, task.id, agent_id=designer, summary="好了")
    service.review(project.id, task.id,
                   reviewer=project.coordinator_agent_id, verdict="accept")
    promotion = service.propose_promotion(
        project.id, agent_id=designer, task_id=task.id, content="封面留白 ≥30%"
    )
    result = service.decide_promotion_proposal(
        project.id, promotion.id, decision="accept", decided_by="user"
    )
    assert result["memory"] is not None
    assert result["memory"].agent_id == "r-design"
    assert result["memory"].layer == "personal"


def test_skill_version_rollback_gate(service):
    """M2-4「版本化可回滚」：晋升到技能库的版本可被用户回滚标记，且历史字节不删。"""

    project = _project_with_roles(service, "script")
    writer = service.add_member(
        project.id, name="讲稿", role_id="script", domain="课程讲稿",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=writer,
        title="第一讲讲稿", criteria=["时长 8-12 分钟"],
    )["task"]
    service.report(project.id, task.id, agent_id=writer, summary="好了")
    service.review(project.id, task.id,
                   reviewer=project.coordinator_agent_id, verdict="accept")
    promotion = service.propose_promotion(
        project.id, agent_id=writer, task_id=task.id,
        content="开篇先设问", target="skill_library",
    )
    service.decide_promotion_proposal(
        project.id, promotion.id, decision="accept", decided_by="user"
    )
    fresh = service.store.get(project.id)
    skill = "课程讲稿"
    assert [v.version for v in fresh.skill_versions] == [1]
    assert fresh.skill_versions[0].rolled_back is False

    out = service.rollback_skill_version(project.id, skill=skill, version=1)
    assert out["ok"] is True and out["already"] is False
    after = service.store.get(project.id)
    assert after.skill_versions[0].rolled_back is True
    assert len(after.skill_versions) == 1  # 只标记，不删历史字节
    assert after.skill_versions[0].version == 1

    # 幂等：已回滚的版本再回滚 → already=True，不误报
    again = service.rollback_skill_version(project.id, skill=skill, version=1)
    assert again["ok"] is True and again["already"] is True


def test_skill_version_rollback_refuses_bad_inputs(service):
    """回滚闸门在目标不存在 / 版本非法 / 拍板者不是用户时 fail-closed。"""

    project = _project_with_roles(service, "script")
    writer = service.add_member(
        project.id, name="讲稿", role_id="script", domain="课程讲稿",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=writer,
        title="一讲", criteria=["一条"],
    )["task"]
    service.report(project.id, task.id, agent_id=writer, summary="好")
    service.review(project.id, task.id,
                   reviewer=project.coordinator_agent_id, verdict="accept")
    promotion = service.propose_promotion(
        project.id, agent_id=writer, task_id=task.id,
        content="先设问" , target="skill_library",
    )
    service.decide_promotion_proposal(
        project.id, promotion.id, decision="accept", decided_by="user"
    )

    with pytest.raises(ProjectError, match="不在仓库晋升记录里"):
        service.rollback_skill_version(project.id, skill="课程讲稿", version=999)
    with pytest.raises(ProjectError, match="正整数"):
        service.rollback_skill_version(project.id, skill="课程讲稿", version=0)
    with pytest.raises(ProjectError, match="只能由用户"):
        service.rollback_skill_version(
            project.id, skill="课程讲稿", version=1, decided_by="agent"
        )


# ── 优先雇佣 + 覆盖 ────────────────────────────────────────────────────────
def test_resident_match_prefers_existing_and_user_can_override(service):
    project = _project_with_roles(service, "design")
    hit = service.add_member(
        project.id, name="设计", role_id="design", domain="平面设计", tags=["design"],
        by="agent", actor=project.coordinator_agent_id,
    )
    assert hit["matched_resident"] is True
    assert hit["agent"].resident_ref == "r-design"
    override = service.add_member(
        project.id, name="设计（临时）", role_id="design", domain="平面设计",
        by="user", force_new=True,
    )
    assert override["matched_resident"] is False
    assert override["agent"].resident_ref == ""


def test_match_requires_both_domain_and_role_not_a_stray_tag(service):
    """B16：**同域 AND 同岗**才命中；标签只作排序，不单独放行（§11.4 规则 4）。

    B16 之前这里是 **or**——"域或岗位至少命中一个"就放行，于是平面设计会被同域的"讲稿"岗
    聘走、异域同岗也算命中（跨域污染）。下面两条 `is False` 就是那两条误聘路径的回归钉子。
    """

    project = _project_with_roles(service, "design", "script")
    same = service.add_member(
        project.id, name="设计", role_id="design", domain="平面设计", tags=["design"],
        by="user",
    )
    assert same["matched_resident"] is True
    assert same["agent"].resident_ref == "r-design"
    # 同域异岗：B16 之前是 True（误聘）
    same_domain_other_role = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="平面设计", tags=["design"],
        by="user",
    )
    assert same_domain_other_role["matched_resident"] is False
    # 异域同岗：B16 之前是 True（误聘）
    other_domain_same_role = service.add_member(
        project.id, name="设计（外域）", role_id="design", domain="课程讲稿", tags=["design"],
        by="user",
    )
    assert other_domain_same_role["matched_resident"] is False
    # 域岗都不同，且标签偶然重了一个词 —— 仍然不命中
    neither = service.add_member(
        project.id, name="讲稿（外域）", role_id="script", domain="课程审校", tags=["design"],
        by="user",
    )
    assert neither["matched_resident"] is False


def test_match_accepts_the_role_title_and_normalized_spelling(service):
    """同岗可命中项目岗位的 **id 或 title**（B16 覆盖度补偿），且域/岗位按同义写法归一。

    用户的员工档案里填的多半是人话岗位名（"平面设计"），项目岗位 id 是 slug（``design``）
    ——只认 id 会把真实员工全挡在门外；归一化只做"同一种写法的不同拼法"，不做模糊匹配。
    """

    project = service.start_project("标题匹配", owner="owner")
    service.plan_roles(project.id, [{"id": "design", "title": "平面设计"}])
    service.residents = InMemoryResidentRoster(
        [
            ResidentRecord(
                id="r-design-title",
                name="平面设计员工",
                role="平面设计",          # 人话岗位名，不是 slug
                domain="平面设计",
                tags=["版式"],
            )
        ]
    )
    hit = service.add_member(
        project.id, name="设计位", role_id="design", domain="平面-设计",  # 归一化写法
        by="user",
    )
    assert hit["matched_resident"] is True
    assert hit["agent"].resident_ref == "r-design-title"


def test_employee_roster_adapter_is_lossless(tmp_path):
    """B16：名册适配器直读 ``domain`` / ``role`` / ``tags`` / ``skills`` / ``criteria``。

    B16 之前 ``domain`` 是拿 ``role`` 顶替、``tags`` 是从 role 里切词——匹配能不能命中
    取决于字符串巧合。这里钉住"读回来就是档案里那些字段"。
    """

    from coworker.employees.store import EmployeeStore
    from coworker.projects.roster import EmployeeRosterAdapter

    store = EmployeeStore(tmp_path / "employees.json")
    store.create(
        {
            "id": "design-lead",
            "name": "设计负责人",
            "role": "平面设计",
            "domain": "平面设计",
            "tags": ["版式", "配色"],
            "skills": ["封面版式"],
            "criteria": ["封面留白 ≥30%"],
        }
    )
    store.create({"id": "legacy", "name": "旧记录", "role": "平面设计"})  # 没有 domain
    rows = {row.id: row for row in EmployeeRosterAdapter(store).list()}
    lead = rows["design-lead"]
    assert (lead.domain, lead.role) == ("平面设计", "平面设计")
    assert lead.tags == ["版式", "配色"]
    assert lead.skills == ["封面版式"]
    assert lead.criteria == ["封面留白 ≥30%"]
    # 旧记录没有 domain → 空串（不猜）；匹配的域闸门会直接拦下它
    assert rows["legacy"].domain == ""


def test_sleeping_resident_is_not_auto_hireable_and_can_restore(tmp_path):
    """M2-3 休眠/恢复：enabled=False 的常驻员工不再被项目自动雇佣；恢复后可再命中。"""

    from coworker.employees.store import EmployeeStore
    from coworker.projects.roster import EmployeeRosterAdapter

    store = EmployeeStore(tmp_path / "employees.json")
    store.create(
        {
            "id": "script-lead",
            "name": "讲稿负责人",
            "role": "script-writer",
            "domain": "课程讲稿",
            "skills": ["课程结构"],
        }
    )
    roster = EmployeeRosterAdapter(store)
    row = next(r for r in roster.list() if r.id == "script-lead")
    assert row.enabled is True
    assert row.matches(role="script-writer", domain="课程讲稿", tags=[]) >= 1

    store.update("script-lead", {"enabled": False})
    sleepy = next(r for r in roster.list(include_archived=True) if r.id == "script-lead")
    assert sleepy.enabled is False and sleepy.archived is False
    assert sleepy.matches(role="script-writer", domain="课程讲稿", tags=[]) == 0

    store.update("script-lead", {"enabled": True})
    back = next(r for r in roster.list() if r.id == "script-lead")
    assert back.enabled is True
    assert back.matches(role="script-writer", domain="课程讲稿", tags=[]) >= 1


# ── 上限 / 开关 / 归档 ─────────────────────────────────────────────────────
def test_member_cap_is_a_named_constant_and_refuses(service):
    project = _project_with_roles(service, "ppt")
    for index in range(MAX_PROJECT_AGENTS_PER_PROJECT - 1):  # 负责人已占 1 个名额
        service.add_member(
            project.id, name=f"成员{index}", role_id="ppt", domain="课件",
            by="agent", actor=project.coordinator_agent_id,
        )
    with pytest.raises(ProjectError, match="成员已达上限"):
        service.add_member(
            project.id, name="再来一个", role_id="ppt", domain="课件",
            by="agent", actor=project.coordinator_agent_id,
        )


def test_coordinator_may_not_add_members_when_the_project_switch_is_off(service):
    project = service.start_project("关掉开关", owner="owner", coordinator_may_add_members=False)
    service.plan_roles(project.id, [{"id": "ppt", "title": "PPT"}])
    with pytest.raises(ProjectError, match="未允许负责人自行加人"):
        service.add_member(
            project.id, name="x", role_id="ppt", domain="课件",
            by="agent", actor=project.coordinator_agent_id,
        )
    # 用户仍然可以加——受限的是"负责人自行"
    assert service.add_member(project.id, name="x", role_id="ppt", domain="课件",
                              by="user")["agent"].id


def test_move_out_archives_and_never_deletes(service):
    project = _project_with_roles(service, "ppt")
    member = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件", by="user",
    )
    service.move_out(project.id, member["agent"].id)
    reloaded = service.store.get(project.id)
    assert reloaded.agent(member["agent"].id).archived is True
    assignment = next(a for a in reloaded.assignments if a.agent_id == member["agent"].id)
    assert assignment.status == AssignmentStatus.ENDED.value
    # 文件还在、内容还在
    assert service.store.path_for(project.id).is_file()
    assert member["agent"].id in json.dumps(reloaded.to_dict())


def test_last_coordinator_cannot_be_moved_out(service):
    project = service.start_project("测试", owner="owner")
    with pytest.raises(ProjectError, match="最后一位负责人"):
        service.move_out(project.id, project.coordinator_agent_id)


def test_archived_project_refuses_new_work(service):
    project = _project_with_roles(service, "ppt")
    service.archive_project(project.id)
    with pytest.raises(ProjectError, match="已归档"):
        service.add_member(project.id, name="x", role_id="ppt", domain="课件", by="user")
    assert project.id not in [p.id for p in service.store.list()]
    assert project.id in [p.id for p in service.store.list(include_archived=True)]


# ── 转正提议：只记录 ───────────────────────────────────────────────────────
def test_promotion_proposal_is_recorded_only_and_never_agent_decided(service):
    ids = []
    for index in range(3):
        project = service.start_project(f"项目{index}", owner="owner")
        service.plan_roles(project.id, [{"id": "review", "title": "审校"}])
        service.add_member(
            project.id, name="审校员", role_id="review", domain="课程审校",
            by="agent", actor=project.coordinator_agent_id,
        )
        ids.append(project.id)
    proposals = service.record_promotion_proposals(ids[0])
    assert len(proposals) == 1 and proposals[0].status == "recorded"
    # 只记录：再调一次在冷却期内不再记录（B1 不弹窗、不重复打扰）
    assert service.record_promotion_proposals(ids[0]) == []
    with pytest.raises(ProjectError, match="只能由用户决定"):
        service.decide_promotion(ids[0], proposals[0].id, decision="accept", decided_by="agent")


def test_coordinator_role_never_generates_a_promotion_proposal(service):
    """负责人是每个项目都有的结构性岗位，不是"反复雇来的同类"——否则纯噪音。"""

    for index in range(3):
        service.start_project(f"项目{index}", owner="owner")
    projects = service.store.list()
    for project in projects:
        assert service.record_promotion_proposals(project.id) == []


# ── 花名册聚合 ─────────────────────────────────────────────────────────────
def test_roster_groups_same_domain_into_one_row(service):
    for index in range(2):
        project = service.start_project(f"项目{index}", owner="owner")
        service.plan_roles(project.id, [{"id": "ppt", "title": "PPT"}])
        service.add_member(
            project.id, name=f"制作员{index}", role_id="ppt", domain="课件制作",
            by="agent", actor=project.coordinator_agent_id,
        )
    row = next(r for r in service.roster(key="domain") if r["label"] == "课件制作")
    assert row["count"] == 2 and len(row["projects"]) == 2


# ── 轻任务不项目化 ─────────────────────────────────────────────────────────
def test_light_task_is_not_made_into_a_project():
    worth, reasons = project_worthiness(single_sentence=True)
    assert worth is False and "不建项目" in reasons[0]
    worth, _ = project_worthiness(roles_needed=3, steps=5, deliverables=2)
    assert worth is True


# ── B4：问 / 答 是一等事件（五类齐全） ─────────────────────────────────────
def _two_members(service):
    project = _project_with_roles(service, "script", "ppt")
    doer = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="讲稿",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    peer = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    return service.store.get(project.id), doer, peer


def test_ask_and_answer_are_first_class_events(service):
    project, doer, peer = _two_members(service)
    asked = service.ask(project.id, frm=doer, to=peer, question="用哪个色系？")["message"]
    assert asked.kind == "ask" and asked.seq == 1
    assert asked.visibility == "process"  # 问答是过程细节，默认不广播（R25③）

    answered = service.answer(
        project.id, frm=peer, to=doer, to_ask=asked.id, answer="深蓝"
    )["message"]
    assert answered.kind == "answer" and answered.refs["in_reply_to"] == asked.id
    kinds = [m.kind for m in service.store.get(project.id).messages]
    assert kinds == ["ask", "answer"]

    # 答必须挂在一个真问题上，而且只有被问的人能答；一条问只能答一次。
    with pytest.raises(ProjectError, match="不是被问的人"):
        service.answer(project.id, frm=doer, to=peer, to_ask=asked.id, answer="我来答")
    with pytest.raises(ProjectError, match="已经答过"):
        service.answer(project.id, frm=peer, to=doer, to_ask=asked.id, answer="再答一遍")
    with pytest.raises(ProjectError, match="不存在"):
        service.answer(project.id, frm=peer, to=doer, to_ask="e9999", answer="答空气")
    with pytest.raises(ProjectError, match="不能自问自答"):
        service.ask(project.id, frm=doer, to=doer, question="自言自语")


def test_five_kinds_replay_to_the_same_state(service):
    """五类事件齐了以后，**只吃 events** 的重放必须和当前状态逐字对上（B4 第 1 条）。"""

    project, doer, peer = _two_members(service)
    asked = service.ask(project.id, frm=doer, to=peer, question="色系？")["message"]
    service.answer(project.id, frm=peer, to=doer, to_ask=asked.id, answer="深蓝")
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=doer,
        title="第 1 讲", criteria=["每页一个点"],
    )["task"]
    service.report(project.id, task.id, agent_id=doer, summary="完成")
    service.review(project.id, task.id, reviewer=peer, verdict="accept", reason="符合")

    view = service.replay(project.id)
    assert view["kinds"] == ["answer", "ask", "dispatch", "report", "review"]
    assert view["seq_contiguous"] is True
    assert view["match"] is True, (view["replayed"], view["live"])


# ── B4：可见性按视角取消息 ──────────────────────────────────────────────────
def test_messages_for_viewer_reads_the_three_viewpoints(service):
    project, doer, peer = _two_members(service)
    bystander = service.add_member(
        project.id, name="第三人", role_id="script", domain="讲稿", by="user",
    )["agent"].id
    asked = service.ask(project.id, frm=doer, to=peer, question="过程细节")["message"]
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=doer,
        title="做", criteria=["一条"],
    )["task"]
    service.report(project.id, task.id, agent_id=doer, summary="过程细节在这里")
    service.review(project.id, task.id, reviewer=peer, verdict="reject", reason="再改")

    owner = service.messages_for_viewer(project.id, "owner")
    coordinator = service.messages_for_viewer(project.id, project.coordinator_agent_id)
    party = service.messages_for_viewer(project.id, peer)
    other = service.messages_for_viewer(project.id, bystander)
    assert owner["role"] == "owner" and owner["sees_all"] is True
    assert owner["push"] == [] and owner["push_on_view"] is False  # 能看 != 被推
    assert {m["seq"] for m in owner["messages"]} == {1, 2, 3, 4}
    assert coordinator["role"] == "coordinator" and coordinator["sees_process"] is True
    # 当事人：那条问看得到（scope=party）、结论看得到；**别人的过程细节（汇报）看不到**。
    assert [m["seq"] for m in party["messages"]] == [1, 2, 4]
    assert next(m for m in party["messages"] if m["seq"] == 1)["scope"] == "party"
    # 什么都不是的成员：**只看得到结论**（过程细节默认不外播，R25③）。
    assert other["role"] == "member"
    assert [m["seq"] for m in other["messages"]] == [2, 4]
    assert all(m["scope"] == "conclusion" for m in other["messages"])
    assert asked.seq == 1


# ── B4：跨会话复查 ─────────────────────────────────────────────────────────
def test_review_requires_another_employee_not_a_second_instance(service):
    """同一个常驻员工的两个分身不算"另一个人"——那是自审的变体（§11.4）。"""

    project = _project_with_roles(service, "design", "script")
    first = service.add_member(
        project.id, name="设计 A", role_id="design", domain="平面设计",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    second = service.add_member(
        project.id, name="设计 B", role_id="design", domain="平面设计",
        by="agent", actor=project.coordinator_agent_id,
    )["agent"].id
    assert first != second
    assert service.store.get(project.id).agent(first).resident_ref == "r-design"
    assert service.store.get(project.id).agent(second).resident_ref == "r-design"

    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=first,
        title="封面", criteria=["16:9"],
    )["task"]
    service.report(project.id, task.id, agent_id=first, summary="完成")
    with pytest.raises(ProjectError, match="另一个员工"):
        service.review(project.id, task.id, reviewer=second, verdict="accept")
    # 换一个**不同的人**（不是同一个分身）→ 通过
    outsider = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="讲稿",
        by="user",
    )["agent"].id
    result = service.review(project.id, task.id, reviewer=outsider, verdict="accept")
    assert result["accepted"] is True


def test_review_records_are_queryable_with_session_traces(service):
    project, doer, peer = _two_members(service)
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=doer,
        title="做", criteria=["一条"],
    )["task"]
    service.report(project.id, task.id, agent_id=doer, summary="完成")
    service.review(project.id, task.id, reviewer=peer, verdict="accept", reason="符合")

    view = service.reviews(project.id)
    assert view["count"] == 1 and view["all_independent"] is True
    row = view["reviews"][0]
    assert row["reviewer"] == peer and row["assignee"] == doer
    assert row["reviewer_session"] == f"{project.id}#{peer}"
    assert row["assignee_session"] == f"{project.id}#{doer}"
    assert row["reviewer_session"] != row["assignee_session"]
    assert row["criteria"] == ["一条"] and row["verdict"] == "accept"


# ── B4：越权动作一律走权限漏斗 ─────────────────────────────────────────────
def test_action_request_goes_through_the_funnel_and_never_executes(service, tmp_path):
    project, doer, _peer = _two_members(service)
    outside = tmp_path / "工作区外.txt"
    result = service.request_action(
        project.id, frm=doer, action="write_outside_workspace",
        target=str(outside), rationale="导出到工作区外",
    )
    assert result["executed"] is False
    assert result["routed_to"] == "approval"
    assert result["approval"]["allowed"] is False
    assert result["approval"]["needs_approval"] is True
    assert outside.exists() is False, "未获批准的动作不许落地"

    # 请求与判决都进事件流（可见性 = 过程细节），否则审计没有对象。
    event = next(m for m in service.store.get(project.id).messages
                 if "action_request" in (m.refs or {}))
    assert event.kind == "ask" and event.visibility == "process"
    assert event.refs["action_request"]["class"] == "write_outside_workspace"
    assert event.refs["approval"]["allowed"] is False

    # 没有拿到放行 → 执行入口拒绝；谁也不许替人签字。
    with pytest.raises(ProjectError, match="没有拿到权限漏斗的放行"):
        service.execute_approved_action(project.id, event.id, approved_by="user")
    with pytest.raises(ProjectError, match="未知动作类别"):
        service.request_action(project.id, frm=doer, action="teleport")


def test_action_classes_cover_the_four_over_privilege_kinds(service):
    from coworker.projects import ACTION_CLASSES, evaluate_action

    assert set(ACTION_CLASSES) == {
        "write_outside_workspace", "execute", "network", "irreversible",
    }
    project, doer, _peer = _two_members(service)
    for action in ACTION_CLASSES:
        verdict = evaluate_action(
            action, target=str(Path("/tmp") / "kdna-b4-none.txt"),
            command="rm -rf /tmp/kdna-b4-none", workspace=project.workspace or ".",
        )
        assert verdict.needs_approval is True, (action, verdict.to_dict())
        result = service.request_action(project.id, frm=doer, action=action,
                                        target=str(Path("/tmp") / "kdna-b4-none.txt"))
        assert result["executed"] is False, action
