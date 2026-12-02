"""B5 单元门 —— 三个库 / 一句需求起项目 / 作战图 / "需要你"四态的红线。

跑：``cd kdna-work && python -m pytest tests/test_project_playbook.py -q``
"""

from __future__ import annotations

import pytest

from coworker.projects import (
    BLOCKED,
    CRITERIA,
    CreatedBy,
    Criterion,
    NEEDS_DECISION,
    PlaybookService,
    ProjectError,
    ProjectService,
    ProjectStore,
    READY_FOR_REVIEW,
    ROLE_LIBRARY,
    RUNNING,
    TEMPLATES,
    TaskStatus,
    evaluate,
    library,
    match_template,
    resolve_template,
    validate_criterion,
)
from coworker.projects import criteria as criteria_lib
from coworker.projects.plans import PlanStore


@pytest.fixture()
def playbook(tmp_path):
    projects = ProjectService(ProjectStore(tmp_path / "projects"), None, owner="owner")
    return PlaybookService(projects, PlanStore(tmp_path / "plans"))


def _plan(playbook, tmp_path, requirement="做一套 6 讲的课程，配讲稿与课件"):
    plan = playbook.draft(requirement, workspace=str(tmp_path / "ws"))
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    return plan, playbook.apply(plan.id)["project"]


# ── 三个库 ─────────────────────────────────────────────────────────────────
def test_libraries_meet_the_floor_and_leave_the_judgment_slot_empty():
    lib = library()
    assert len(lib["templates"]) >= 2 and len(lib["roles"]) >= 5 and len(lib["criteria"]) >= 5
    assert {"course-designer", "script-writer", "deck-maker", "asset-visual", "reviewer"} \
        <= {role["id"] for role in lib["roles"]}
    assert all(c["form"] in criteria_lib.FORMS for c in lib["criteria"])
    # R9：判断资产只留槽位，不装任何 KDNA 内容。
    assert lib["judgment_asset_slot"]["filled"] is None
    assert all(role["judgment_asset_slot"]["filled"] is None for role in lib["roles"])


def test_course_template_flow_is_the_six_stages():
    stages = [stage["title"] for stage in TEMPLATES["course-development"]["stages"]]
    assert stages == ["体系设计", "逐讲设计", "讲稿", "PPT", "素材与图", "审校"]


def test_criterion_without_a_machine_checkable_form_is_refused():
    with pytest.raises(ProjectError, match="没有机检形态"):
        validate_criterion(Criterion(id="c-wish", title="做得好看一点", form="", params={}))
    with pytest.raises(ProjectError, match="不在 FORMS"):
        validate_criterion(Criterion(id="c-x", title="x", form="vibes", params={}))
    with pytest.raises(ProjectError, match="区间不合法"):
        validate_criterion(
            Criterion(id="c-x", title="x", form="duration_within_range",
                      params={"min": 12, "max": 8})
        )


def test_template_referencing_a_missing_role_is_refused():
    broken = {
        "id": "__test__", "title": "坏模板", "goal_shape": "x", "keywords": [],
        "stages": [{"id": "s", "title": "s", "role": "no-such-role",
                    "deliverable": "x", "criteria": ["c-no-placeholder"]}],
        "checkpoints": [], "acceptance": [],
    }
    TEMPLATES["__test__"] = broken
    try:
        with pytest.raises(ProjectError, match="不在岗位库里"):
            resolve_template("__test__")
    finally:
        TEMPLATES.pop("__test__", None)
    for role in ROLE_LIBRARY.values():
        for criterion_id in role["criteria"]:
            validate_criterion(CRITERIA[criterion_id])


def test_match_template_hits_keywords_and_honours_an_explicit_choice():
    assert match_template("我要做一套课程，配讲稿")["template_id"] == "course-development"
    assert match_template("做一份调研报告")["template_id"] == "research-report"
    explicit = match_template("随便什么", template_id="research-report")
    assert explicit["template_id"] == "research-report"
    assert match_template("随便什么")["score"] == 0


# ── 一句需求 → 计划 → 一次确认 → 落成 ──────────────────────────────────────
def test_draft_is_not_a_project_until_a_user_confirms(playbook, tmp_path):
    plan = playbook.draft("做一套 6 讲的课程", workspace=str(tmp_path / "ws"))
    assert plan.status == "draft" and plan.template_id == "course-development"
    assert playbook.projects.store.list() == []      # 草稿还没占项目位
    with pytest.raises(ProjectError, match="还没经用户确认"):
        playbook.apply(plan.id)
    with pytest.raises(ProjectError, match="只有用户能批"):
        playbook.confirm(plan.id, approved_by=CreatedBy.AGENT.value)
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    project = playbook.apply(plan.id)["project"]
    assert project.template_ref == "course-development"
    assert [r.id for r in project.roles] == [
        "coordinator", "course-designer", "script-writer", "deck-maker",
        "asset-visual", "reviewer",
    ]
    assert len(project.tasks) == 6
    assert all(task.criteria and task.criteria_refs for task in project.tasks)
    assert any(c["name"] == "plan-confirmed" for c in project.checkpoints)


def test_landed_tasks_can_be_recomputed_against_the_criteria_library(playbook, tmp_path):
    _plan_id, project = _plan(playbook, tmp_path)
    deck = next(task for task in project.tasks if task.role_id == "deck-maker")
    artifact = tmp_path / "ws" / "课件.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("# 第 1 页\n- 点一\n- 点二\n", encoding="utf-8")
    playbook.projects.report(
        project.id, deck.id, agent_id=deck.assignee, summary="完成",
        artifacts=[{"path": str(artifact), "kind": "text/markdown"}],
        evidence={"duration_minutes": 20},
    )
    view = playbook.evaluate_task(project.id, deck.id)
    assert view["criteria_refs"] == ["c-page-single-point", "c-deck-artifact", "c-artifact-hash"]
    assert view["all_passed"] is False
    failed = {row["criterion_id"] for row in view["results"] if not row["passed"]}
    assert failed == {"c-page-single-point"}
    reading = next(r["reading"] for r in view["results"]
                   if r["criterion_id"] == "c-page-single-point")
    assert reading["max_points"] == 2 and reading["cap"] == 1


def test_evaluate_refuses_a_task_without_machine_checkable_criteria(playbook, tmp_path):
    project = playbook.projects.start_project("手起项目", workspace=str(tmp_path))
    playbook.projects.plan_roles(project.id, [{"id": "ppt", "title": "PPT"}])
    member = playbook.projects.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by=CreatedBy.AGENT.value, actor=project.coordinator_agent_id,
    )["agent"].id
    task = playbook.projects.dispatch(
        project.id, frm=project.coordinator_agent_id, to=member, title="做一页",
        criteria=["一页一个点"],
    )["task"]
    with pytest.raises(ProjectError, match="没有可机检判据"):
        playbook.evaluate_task(project.id, task.id)


def _evidence(text="", declared=None, exists=True):
    return {
        "artifacts": [{"id": "a1", "path": "x.md", "kind": "text/markdown",
                       "sha256": "abc" if exists else "", "exists": exists, "bytes": 10}],
        "texts": {"a1": text},
        "declared": dict(declared or {}),
    }


def test_criteria_forms_give_recomputable_readings():
    one = evaluate(["c-page-single-point"], _evidence("# p\n- 一个点\n"))
    two = evaluate(["c-page-single-point"], _evidence("# p\n- 一个点\n- 两个点\n"))
    assert one["all_passed"] is True
    assert two["results"][0]["reading"]["max_points"] == 2
    nine = evaluate(["c-lesson-duration"], _evidence(declared={"duration_minutes": 9}))
    thirteen = evaluate(["c-lesson-duration"], _evidence(declared={"duration_minutes": 13}))
    assert nine["all_passed"] is True and thirteen["all_passed"] is False
    assert evaluate(["c-no-placeholder"], _evidence("- 点\nTODO 补图\n"))["all_passed"] is False
    missing = evaluate(["c-artifact-hash"], _evidence("# p\n- 点\n", exists=False))
    assert missing["all_passed"] is False
    with pytest.raises(ProjectError, match="没有判据就不许收活"):
        evaluate([], _evidence())


# ── 作战图 ─────────────────────────────────────────────────────────────────
def test_battle_map_is_derived_from_the_object_model(playbook, tmp_path):
    _plan_id, project = _plan(playbook, tmp_path)
    battle = playbook.battle_map(project.id)
    raw = playbook.projects.store.get(project.id)
    assert battle["counts"]["running"] == len(
        [t for t in raw.tasks if t.status in {"queued", "running"}])
    assert battle["counts"]["tasks"] == len(raw.tasks)
    assert battle["counts"]["artifacts"] == len(raw.artifacts)
    assert battle["counts"]["members"] == len([a for a in raw.agents if not a.archived])
    assert battle["next_waits_on"]["why"] == "在跑"
    assert battle["acceptance_audit"]["ok"] is True


def test_battle_map_catches_an_accepted_task_without_a_signature(playbook, tmp_path):
    _plan_id, project = _plan(playbook, tmp_path)
    stored = playbook.projects.store.get(project.id)
    stored.task(stored.tasks[0].id).status = TaskStatus.ACCEPTED.value  # 硬造：跳过复查
    playbook.projects.store.save(stored)
    audit = playbook.battle_map(project.id)["acceptance_audit"]
    assert audit["ok"] is False and audit["unsigned"] == [stored.tasks[0].id]


# ── "需要你"四态 ───────────────────────────────────────────────────────────
def test_running_is_quiet_and_the_other_states_speak_up(playbook, tmp_path):
    _plan_id, project = _plan(playbook, tmp_path)

    running = playbook.needs_you(project.id)
    assert running["state"] == RUNNING and running["quiet"] is True
    assert running["deliveries"] == []  # 正常跑必须安静

    stored = playbook.projects.store.get(project.id)
    first = stored.tasks[0]
    playbook.projects.report(project.id, first.id, agent_id=first.assignee, summary="先交一版")
    reviewer = next(a.id for a in stored.agents if a.role == "reviewer")
    playbook.projects.review(project.id, first.id, reviewer=reviewer, verdict="reject",
                             reason="再改")
    blocked = playbook.needs_you(project.id)
    assert blocked["state"] == BLOCKED and blocked["deliveries"]

    playbook.projects.request_action(project.id, frm=stored.task(first.id).assignee,
                                     action="network", target="https://example.com",
                                     rationale="发出去")
    decision = playbook.needs_you(project.id)
    assert decision["state"] == NEEDS_DECISION and decision["deliveries"]

    # 另起一个项目并把它全部收活 → 待验收
    plan = playbook.draft("再开一个课程项目", workspace=str(tmp_path / "ws2"))
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    second = playbook.apply(plan.id)["project"]
    for task_id in [t.id for t in playbook.projects.store.get(second.id).tasks]:
        stored = playbook.projects.store.get(second.id)
        task = stored.task(task_id)
        playbook.projects.report(second.id, task.id, agent_id=task.assignee, summary="完成")
        # 干活的人不能给自己签字：审校岗那件活由负责人来复查，别的一律交给审校岗。
        reviewer_id = next(
            (a.id for a in stored.agents if a.role == "reviewer" and a.id != task.assignee),
            stored.coordinator_agent_id,
        )
        playbook.projects.review(second.id, task.id, reviewer=reviewer_id, verdict="accept")
    ready = playbook.needs_you(second.id)
    assert ready["state"] == READY_FOR_REVIEW and ready["deliveries"]
    assert ready["quiet"] is False


def test_needs_you_overview_never_counts_running_projects_as_deliveries(playbook, tmp_path):
    _plan_id, project = _plan(playbook, tmp_path)
    overview = playbook.needs_you_overview()
    assert overview["totals"][RUNNING] == 1
    assert overview["deliveries"] == 0
    assert overview["attention"] == []
    assert project.id in [row["project"] for row in overview["projects"]]


# ── W9（2026-09-27）：**模板未命中 ⇒ 不许静默兜底**（V2 的 W14 外部对照件判红的那一条） ──────────
# 改前：任一需求只要没命中关键词，就静默套 `course-development`（字典序第一个模板）⇒ 代码类需求
# 会拿到「课程设计师／讲稿撰写／PPT 制作…」，两个不同领域的需求落到同一套角色（Owner 的 W9 判据必红）。
# 改后：**如实标注 ＋ `goal` 用需求原话 ＋ 岗位只有一条"按需求留出来的领域岗位"**（不借模板那一套）。
CODE = "写一个批量重命名文件的小脚本"
POEM = "写一首关于秋天的诗"


def test_unmatched_requirement_no_longer_borrows_the_course_roles(playbook, tmp_path):
    plan = playbook.draft(CODE, workspace=str(tmp_path / "ws"))

    # ① 角色集合**不再是**课程/讲稿/PPT 那一套
    role_ids = {r["id"] for r in plan.roles}
    assert role_ids and role_ids.isdisjoint({"course-designer", "script-writer", "deck-maker", "asset-visual"})
    assert plan.template_id == ""            # 不冒名说自己用了课程模板
    assert all(t["role_id"] in role_ids for t in plan.tasks)

    # ② `goal` **逐字等于需求原话**
    assert plan.goal == CODE
    # ③ `match_reasons` 如实标注
    assert plan.match_reasons == ["未命中任何模板 → 需生成领域岗位"]
    # ④ 判据也不借模板那一套（判据要按这个领域重新定）
    assert plan.acceptance == []
    # 岗位名称与任务分开；完整需求保留在职责与执行指令里。
    assert plan.roles[0]["title"] == "项目执行专员"
    assert plan.roles[0]["description"] == CODE
    assert CODE in plan.tasks[0]["instructions"]
    assert plan.roles[0]["origin"]["kind"] == "generated-for-requirement"


def test_two_different_unmatched_domains_get_different_role_sets(playbook, tmp_path):
    """**两个不同领域的需求 ⇒ 角色集合必须不同**（W9 判据；改前两条都是课程那一套 ⇒ 必红）。"""

    code = playbook.draft(CODE, workspace=str(tmp_path / "a"))
    poem = playbook.draft(POEM, workspace=str(tmp_path / "b"))
    assert {r["id"] for r in code.roles} != {r["id"] for r in poem.roles}


def test_a_matched_requirement_still_gets_its_template_roles(playbook, tmp_path):
    """**不许把好的那半弄坏**：命中关键词的写作/内容类需求，照旧走模板（角色与目标逐字不变）。"""

    course = playbook.draft("我要做一套 4 讲的课程，配课件", workspace=str(tmp_path / "c"))
    assert course.template_id == "course-development"
    assert {r["id"] for r in course.roles} == {"course-designer", "script-writer", "deck-maker", "asset-visual", "reviewer"}
    assert course.goal == resolve_template("course-development")["goal_shape"]
    assert course.match_reasons == ["命中关键词 ['课程', '课件', '课']"]

    report = playbook.draft("做一份调研报告", workspace=str(tmp_path / "d"))
    assert report.template_id == "research-report"
    assert {r["id"] for r in report.roles} == {"analyst", "script-writer", "asset-visual", "reviewer"}

    # 用户**点名**模板＝明确选择，不算兜底 ⇒ 照旧走那个模板
    explicit = playbook.draft("随便什么", workspace=str(tmp_path / "e"), template_id="research-report")
    assert explicit.template_id == "research-report"
    assert {r["id"] for r in explicit.roles} == {"analyst", "script-writer", "asset-visual", "reviewer"}


# ── W14（2026-09-27）：三条最小吸收 ────────────────────────────────────────────────────────────
# ① 立项判定**在接口层可见**（`POST /v1/projects/plan` 的 `worthiness`，只读字段）——在 test_projects_rest.py 里钉；
# ② `battle_map.by_member[]`：**每人经手的活**逐条列出 ⇒"≥2 名成员经手"有可复制读数；
# ③ 同一处给 `unassigned` ⇒ `counts.tasks == Σ by_member[].tasks + unassigned` **一处可核**。
def test_battle_map_aggregates_by_member_and_names_the_unassigned(playbook, tmp_path):
    projects = playbook.projects
    project = projects.start_project("协作：两条线", goal="两条线各交一件",
                                     workspace=str(tmp_path), created_by=CreatedBy.USER.value)
    projects.plan_roles(project.id, [
        {"id": "writer", "title": "撰写", "kind": "specialist"},
        {"id": "designer", "title": "设计", "kind": "specialist"},
    ])
    coordinator = projects.store.get(project.id).coordinator_agent_id
    a = projects.add_member(project.id, name="甲", role_id="writer", by=CreatedBy.USER.value)["agent"].id
    b = projects.add_member(project.id, name="乙", role_id="designer", by=CreatedBy.USER.value)["agent"].id
    projects.dispatch(project.id, frm=coordinator, to=a, title="甲那条线")
    projects.dispatch(project.id, frm=coordinator, to=b, title="乙那条线")

    board = playbook.battle_map(project.id)
    handled = {row["id"]: [t["title"] for t in row["tasks"]] for row in board["by_member"]}
    assert handled[a] == ["甲那条线"] and handled[b] == ["乙那条线"]      # ② 每人经手的活
    assert len([mid for mid, titles in handled.items() if titles]) >= 2   # ② "≥2 名成员经手"
    assert board["unassigned"] == [] and board["counts"]["unassigned"] == 0

    # 把乙移出项目（W3 的软删）⇒ 他那条线**改判为未指派** ⇒ 同一处能核出"无主"
    projects.archive_member(project.id, b, reason="换人")
    after = playbook.battle_map(project.id)
    assert [t["title"] for t in after["unassigned"]] == ["乙那条线"]
    assert after["counts"]["unassigned"] == 1
    # ③ **恒等式一处可核**：总 ＝ Σ 各成员手上的 ＋ 无主
    assert after["counts"]["tasks"] == (
        sum(len(row["tasks"]) for row in after["by_member"]) + len(after["unassigned"])
    )


# ── **P0（2026-09-27 第 48 回合）**：非模板需求建完项目**不许是空的** ─────────────────────────
def test_non_template_requirement_lands_at_least_one_task(playbook, tmp_path):
    """**非模板需求最难的一类输入**（"写个小脚本／批量重命名文件"）——apply 之后**必须落出 ≥1 件任务**。

    改前（V run99 现场逐字）：`计划的岗位 'domain-52faaa39' 现在不在岗位库里（包被卸载了？）——计划落不下去`
    ⇒ **项目建出来了、0 件任务**。根因：W9 那条"按需求留出来的领域岗位"（`origin.kind=generated-for-requirement`）
    **本来就不在岗位库里**，而 apply 只认岗位库。
    """
    plan = playbook.draft(CODE, workspace=str(tmp_path / "ws"))
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    project = playbook.apply(plan.id)["project"]

    # **负向：不许静默变空项目**
    assert len(project.tasks) >= 1, project.to_dict()["tasks"]
    assert [t.title for t in project.tasks] == [CODE]           # 那一件活就是"把这个领域该有哪些岗位定下来"
    assert [t.status for t in project.tasks] == ["queued"]
    # 岗位走的是"**项目内自声明**"那一支：**定义在计划里、也落进了项目的 roles[]**（不进全局岗位库）
    generated = [r for r in project.roles if r.id.startswith("domain-")]
    assert len(generated) == 1 and generated[0].title == "项目执行专员"
    assert [r["origin"]["kind"] for r in plan.roles] == ["generated-for-requirement"]
    # 那件活**有人接**（接单人就是这条自声明岗位的成员）
    member = project.agent(project.tasks[0].assignee)
    assert member is not None and member.role == generated[0].id
    assert member.name == "项目执行专员"
    # 它仍带着一条可机检判据（"没有判据的任务不许标完成"这条红线不因本件松动）
    assert project.tasks[0].criteria_refs == ["c-no-placeholder"]


def test_template_requirement_still_lands_its_six_tasks(playbook, tmp_path):
    """回归：**不许为了修非模板把模板弄坏**——命中的课程需求照旧落 6 件。"""
    plan = playbook.draft("做一套 4 讲的课程，配讲稿与课件", workspace=str(tmp_path / "ws"))
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    project = playbook.apply(plan.id)["project"]
    assert [t.title for t in project.tasks] == [
        "体系设计", "逐讲设计", "讲稿", "PPT", "素材与图", "审校",
    ]


def test_a_disappeared_pack_role_still_refuses_with_a_next_step(playbook, tmp_path, monkeypatch):
    """③ 防复发：**岗位真的不在库里**（包被卸载）⇒ 仍然拒，但**给"人话原因 + 下一步"**。"""
    plan = playbook.draft("做一套 4 讲的课程，配讲稿与课件", workspace=str(tmp_path / "ws"))
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    monkeypatch.setattr(playbook.packs, "role", lambda role_id: None)   # 模拟"岗位包被卸载"
    with pytest.raises(ProjectError) as excinfo:
        playbook.apply(plan.id)
    message = str(excinfo.value)
    assert "现在不在岗位库里（包被卸载了？）" in message        # 人话原因（既有那句）
    assert "下一步" in message and "岗位包装回来" in message   # **下一步**（本件补的那半句）
    assert playbook.projects.store.list() == []


def test_manual_employees_survive_plan_and_project_reload(playbook, tmp_path, monkeypatch):
    goal = "整理这次活动的原始材料，逐项核对事实并写出完整说明，保留待确认内容"
    constraint = "所有判断须列出材料出处；不确定时标注待确认"
    employees = [
        {"name": "小林", "tenure": "project", "duty": "逐项检查事实与引文，不遗漏最后一条材料"},
        {"name": "小周", "tenure": "project", "duty": "整理一份读者可直接使用的说明，保留完整结论"},
    ]
    # 即使常驻库有同名或同岗位的人，也不能替换用户明确填写的项目员工。
    def forbidden_match(**kwargs):
        raise AssertionError("manual project members must not match residents")
    monkeypatch.setattr(playbook.projects, "_match_resident", forbidden_match)
    plan = playbook.draft(
        goal, title="活动复盘", workspace=str(tmp_path / "selected-workspace"),
        employees=employees, custom_role=constraint,
    )
    stored = PlanStore(playbook.plans.root).get(plan.id)
    assert stored.custom_role == constraint
    assert [{k: row[k] for k in ("name", "tenure", "duty")} for row in stored.employees] == employees
    assert stored.goal == goal and stored.template_id == ""
    assert playbook.projects.store.list() == []
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    result = playbook.apply(plan.id)
    project = ProjectStore(playbook.projects.store.root).get(result["project"].id)
    assert project.workspace == str(tmp_path / "selected-workspace")
    assert project.title == "活动复盘" and project.goal == goal
    assert project.assistant_origin is None and project.assistant_execution_policy == ""
    assert len(project.agents) == 3 and len(project.tasks) == 2
    assert len({member.id for member in project.agents}) == 3
    for employee, task in zip(employees, project.tasks):
        member = project.agent(task.assignee)
        assert member.name == employee["name"] and member.resident_ref == ""
        assert member.role == task.role_id
        role = next(role for role in project.roles if role.id == task.role_id)
        assert employee["duty"] in role.description and constraint in role.description
        # ee30dce2: copying the whole A-report/B-review goal into every member's
        # instructions led A to impersonate B. Keep the complete goal on the plan
        # and project above; each task retains only its own duty and shared rules.
        assert all(text in task.instructions for text in (employee["name"], employee["duty"], constraint))
        assert goal not in task.instructions
        assert all(other["duty"] not in task.instructions for other in employees if other is not employee)
        assert task.title == employee["duty"][:24] and task.status == "queued"
        assert task.runs == []


@pytest.mark.parametrize(("employees", "message"), [
    ([{"name": "", "duty": "校对全文"}], "补上姓名"),
    ([{"name": "小林", "tenure": "resident", "duty": "校对"}], "常驻员工"),
    ([{"name": "小林", "tenure": "other"}], "任职类型"),
    ([{"name": "项目负责人", "duty": "校对"}], "姓名重复"),
    ([{"name": "小林"}, {"name": " 小林 "}], "姓名重复"),
    ([{"name": 3}], "须为文字"),
    (["小林"], "信息格式"),
    ({"name": "小林"}, "列表格式"),
    ([{"name": f"员工{i}"} for i in range(12)], "最多填写"),
])
def test_invalid_manual_employees_fail_before_saving(playbook, tmp_path, employees, message):
    with pytest.raises(ProjectError, match=message):
        playbook.draft(CODE, workspace=str(tmp_path), employees=employees)
    assert playbook.plans.list() == []
    assert playbook.projects.store.list() == []


def test_blank_manual_rows_keep_automatic_template_and_old_plans_load(playbook, tmp_path):
    from coworker.projects.plans import PlanDraft

    requirement = "做一套 4 讲的课程，配课件"
    automatic = playbook.draft(requirement, workspace=str(tmp_path))
    blank = playbook.draft(requirement, workspace=str(tmp_path), employees=[
        {"name": "  ", "duty": "", "tenure": "resident"},
    ], custom_role="  ")
    for field in ("template_id", "roles", "stages", "tasks", "goal"):
        assert getattr(blank, field) == getattr(automatic, field)
    raw = automatic.to_dict()
    raw.pop("employees")
    raw.pop("custom_role")
    old = PlanDraft.from_dict(raw)
    assert old.employees == [] and old.custom_role == ""


def test_name_without_duty_uses_goal_without_renaming_employee(playbook, tmp_path):
    plan = playbook.draft(CODE, workspace=str(tmp_path), employees=[{"name": "小林"}])
    assert plan.employees[0]["name"] == "小林"
    assert CODE in plan.tasks[0]["instructions"]
    assert plan.roles[0]["description"] == CODE


def test_shared_constraint_alone_preserves_automatic_team(playbook, tmp_path):
    requirement = "做一套 4 讲的课程，配课件"
    automatic = playbook.draft(requirement, workspace=str(tmp_path))
    constrained = playbook.draft(requirement, workspace=str(tmp_path), custom_role="引用须有出处")
    assert len(constrained.roles) == len(automatic.roles)
    assert len(constrained.tasks) == len(automatic.tasks)
    assert constrained.custom_role == "引用须有出处"
    assert all("引用须有出处" in role["description"] for role in constrained.roles)
    assert all("引用须有出处" in task["instructions"] for task in constrained.tasks)


def test_long_fallback_requirement_keeps_full_instructions(playbook, tmp_path):
    requirement = "写一个批量重命名文件的小脚本，先列出原名和新名，再由我确认后执行，并保留撤回所需的映射"
    plan, project = _plan(playbook, tmp_path, requirement)
    assert plan.roles[0]["title"] == "项目执行专员"
    assert project.tasks[0].title == requirement[:24]
    assert requirement in project.tasks[0].instructions


def test_manual_plan_mapping_is_checked_before_project_creation(playbook, tmp_path):
    plan = playbook.draft(CODE, workspace=str(tmp_path), employees=[{"name": "小林"}])
    plan.tasks[0]["role_id"] = "missing-role"
    playbook.plans.save(plan)
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    with pytest.raises(ProjectError, match="不一致"):
        playbook.apply(plan.id)
    assert playbook.projects.store.list() == []
