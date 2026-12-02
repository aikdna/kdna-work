"""B3 — 项目读面（REST）：一次 GET 喂两个视图，两个视图**同源**。

这一层是**只读**的：建项目 / 派单 / 复查仍然只走 B1 的 service 与 CLI，这里只是把它投影成
左栏要的行。所以这里不测写动作，测的是四件事：

1. 成员行带的是 **角色徽标 / 状态 / 进度 / 产物数**（B3 §1），而且数字来自项目文件；
2. 「我的团队」的聚合行与「按项目」的成员行是**同一批成员**算出来的（同源的结构证明）；
3. 常驻员工的分身不算「项目员工」（否则同一个人会出现两遍）——但它算那个常驻员工的在岗数；
4. 静默失败：未知项目 id 报 ``ok:false``，不编一个空项目出来。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.projects import CreatedBy
from coworker.server import SessionManager, create_app


@pytest.fixture()
def seeded(tmp_path: Path):
    """一个真实的小项目：一个常驻员工（设计负责人）+ 四个项目成员 + 一件做完的活。"""

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    manager.employees.create(
        {"id": "r-design-lead", "name": "设计负责人", "role": "design", "domain": "平面设计"}
    )
    service = manager.project_service()
    project = service.start_project(
        "课程体系：六讲",
        goal="设计课程体系并做 PPT",
        workspace=str(tmp_path),
        created_by=CreatedBy.USER.value,
    )
    service.plan_roles(
        project.id,
        [
            {"id": "script", "title": "讲稿", "kind": "specialist"},
            {"id": "ppt", "title": "PPT 制作", "kind": "specialist"},
            {"id": "design", "title": "平面设计", "kind": "specialist"},
            {"id": "review", "title": "审校", "kind": "reviewer"},
        ],
    )
    coordinator = service.store.get(project.id).coordinator_agent_id
    # 设计岗命中常驻员工 → 分身；第二个设计是用户覆盖（force_new）→ 真项目员工
    resident_instance = service.add_member(
        project.id, name="设计", role_id="design", domain="平面设计",
        by=CreatedBy.AGENT.value, actor=coordinator,
    )
    service.add_member(
        project.id, name="设计B", role_id="design", domain="平面设计",
        by=CreatedBy.USER.value, force_new=True,
    )
    script = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="课程讲稿",
        by=CreatedBy.AGENT.value, actor=coordinator,
    )
    # 第二个讲稿岗（同类、不同项目）——用来证明"同类聚合为一行"，而不是两行。
    service.add_member(
        project.id, name="讲稿员B", role_id="script", domain="课程讲稿",
        by=CreatedBy.USER.value, force_new=True,
    )
    dispatched = service.dispatch(
        project.id,
        frm=coordinator,
        to=resident_instance["agent"].id,
        title="第 1 讲封面",
        criteria=["尺寸 16:9"],
    )
    artifact = tmp_path / "cover.svg"
    artifact.write_text("<svg>第 1 讲</svg>", encoding="utf-8")
    service.report(
        project.id,
        dispatched["task"].id,
        agent_id=resident_instance["agent"].id,
        summary="封面完成",
        artifacts=[{"path": str(artifact), "kind": "image/svg"}],
    )
    service.review(
        project.id,
        dispatched["task"].id,
        reviewer=script["agent"].id,
        verdict="accept",
        reason="尺寸与标题齐备",
    )
    return TestClient(create_app(manager)), manager, project.id, resident_instance["agent"].id


def test_member_rows_carry_the_four_things_the_rail_needs(seeded):
    client, _manager, project_id, doer = seeded
    body = client.get("/v1/projects").json()
    assert body["ok"] is True and body["readonly"] is True
    assert [p["id"] for p in body["projects"]] == [project_id]

    members = {m["id"]: m for m in body["projects"][0]["members"]}
    assert members, "项目里应有成员行"
    for row in members.values():
        # ① 角色徽标（岗位 id + 人话标题 + 类型）
        assert row["role"] and row["role_title"] and row["kind"]
        # ② 状态（active / queued / ended）
        assert row["status"] in {"active", "queued", "ended"}
        # ③ 进度（这个人的活干到哪了）
        assert set(row["progress"]) == {"done", "total"}
        assert row["progress"]["done"] <= row["progress"]["total"]
        # ④ 产物数
        assert isinstance(row["artifacts"], int)

    doer_row = members[doer]
    assert doer_row["progress"] == {"done": 1, "total": 1}, doer_row["progress"]
    assert doer_row["artifacts"] == 1, doer_row
    assert doer_row["resident_ref"] == "r-design-lead", doer_row


def test_the_two_views_are_computed_from_one_batch_of_members(seeded):
    """同源：团队聚合行必须能从**同一份载荷**的成员行算出来。"""

    client, _manager, _project_id, _doer = seeded
    body = client.get("/v1/projects").json()
    rows = [
        m
        for project in body["projects"]
        for m in (project["members"] + project["archived_members"])
    ]
    expected: dict[tuple[str, str], int] = {}
    for row in rows:
        # 常驻员工的分身归那个常驻员工，不算项目员工（否则同一个人出现两遍）
        if row["resident_ref"]:
            continue
        label = row["domain"] or row["role"] or row["name"]
        key = (row["tenure"], label)
        expected[key] = expected.get(key, 0) + 1
    from_payload = {
        (row["tenure"], row["label"]): row["count"]
        for row in body["team"]
    }
    assert from_payload == expected, (from_payload, expected)

    # 两个讲稿岗聚合成一行（不是两行）——这就是"同类聚合成一行"。
    assert from_payload[("project", "课程讲稿")] == 2
    # 而设计域只有**一个**项目员工：另一个是常驻员工的分身，它归那个常驻员工，
    # 所以同一个设计负责人不会在界面上出现两遍（分身算它的在岗数，见下一条）。
    assert from_payload[("project", "平面设计")] == 1

    # 常驻员工在岗数：那个分身算在它头上，所以界面上不会把它当成一个项目员工再说一遍。
    assert body["residents"] == [
        {
            "id": "r-design-lead",
            "name": "设计负责人",
            "role": "design",
            # **F-14（2026-09-27 同批迁移）**：`residents[]` 多了只读的 `role_title`（岗位库 title；
            # 这个夹具的 `design` 不在内置岗位库里 ⇒ **空串**，**不回落 slug**）。
            "role_title": "",
            "domain": "平面设计",
            "archived": False,
            "instances": 1,
            "projects": [body["projects"][0]["id"]],
        }
    ]


def test_archived_projects_are_hidden_unless_asked_for(seeded):
    client, manager, project_id, _doer = seeded
    assert client.get("/v1/projects").json()["projects"], "默认应列出活动项目"
    manager.project_service().archive_project(project_id)
    assert client.get("/v1/projects").json()["projects"] == []
    listed = client.get("/v1/projects", params={"include_archived": "true"}).json()["projects"]
    assert [p["id"] for p in listed] == [project_id]
    assert listed[0]["status"] == "archived"


def test_needs_you_total_is_the_sum_of_the_projects(seeded):
    client, _manager, _project_id, _doer = seeded
    body = client.get("/v1/projects").json()
    assert body["needs_you_total"] == sum(len(p["needs_you"]) for p in body["projects"])


def test_detail_and_silent_failure(seeded):
    """作战图能取到；未知 id 报 ok:false，不编一个空项目。"""

    client, _manager, project_id, _doer = seeded
    detail = client.get(f"/v1/projects/{project_id}").json()
    assert detail["ok"] is True and detail["readonly"] is True
    assert detail["project"]["id"] == project_id
    assert {m["id"] for m in detail["members"]} >= {detail["project"]["coordinator_agent_id"]}
    assert detail["artifacts"] == 1

    missing = client.get("/v1/projects/p000000000000").json()
    assert missing == {"ok": False, "error": "not found", "project": None}


# ── B4 读面：按视角取消息 + 复查记录 ────────────────────────────────────────
def _member_views(client, project_id):
    body = client.get("/v1/projects").json()
    members = {m["id"]: m for m in body["projects"][0]["members"]}
    coordinator = next(mid for mid, row in members.items() if row["role"] == "coordinator")
    bystander = next(
        mid for mid, row in members.items()
        if not row["resident_ref"] and row["role"] not in {"coordinator", "script"}
    )
    return members, coordinator, bystander


def test_messages_by_viewer_keeps_process_to_the_parties(seeded):
    """同一条过程消息：owner 看得到 / 负责人看得到 / 其他成员看不到；结论类大家都看得到。"""

    client, _manager, project_id, doer = seeded
    _members, coordinator, bystander = _member_views(client, project_id)

    def view(who: str) -> dict:
        return client.get(
            f"/v1/projects/{project_id}/messages", params={"viewer": who}
        ).json()

    owner, coord, other, party = view("owner"), view(coordinator), view(bystander), view(doer)
    process = lambda body: [m["seq"] for m in body["messages"] if m["visibility"] == "process"]
    conclusion = lambda body: [m["seq"] for m in body["messages"]
                               if m["visibility"] == "conclusion"]

    assert owner["role"] == "owner" and owner["sees_all"] is True
    assert owner["visible"] == owner["total"] == 3
    assert owner["push"] == [] and owner["push_on_view"] is False  # 能看全部 != 被推送
    assert process(owner) and process(coord) and process(owner) == process(coord)
    assert other["role"] == "member" and process(other) == []
    assert conclusion(other) == conclusion(owner) and conclusion(other) == [1, 3]
    assert [m["scope"] for m in party["messages"] if m["visibility"] == "process"] == ["party"]


def test_reviews_endpoint_exposes_the_cross_session_trace(seeded):
    client, _manager, project_id, doer = seeded
    data = client.get(f"/v1/projects/{project_id}/reviews").json()
    assert data["ok"] is True and data["readonly"] is True
    assert data["count"] == 1 and data["all_independent"] is True
    row = data["reviews"][0]
    assert row["assignee"] == doer
    assert row["reviewer_session"] != row["assignee_session"]
    assert row["reviewer_session"].endswith("#" + row["reviewer"])
    assert row["criteria"] == ["尺寸 16:9"]

    missing = client.get("/v1/projects/p000000000000/reviews").json()
    assert missing["ok"] is False and missing["count"] == 0
    missing_messages = client.get(
        "/v1/projects/p000000000000/messages", params={"viewer": "owner"}
    ).json()
    assert missing_messages["ok"] is False and missing_messages["messages"] == []


# ── B5 读面与写面：三个库 / 一句需求起项目 / 作战图 / 需要你 ─────────────────
def test_playbook_endpoints_take_a_requirement_to_a_project(seeded):
    """`/v1/projects/library` 必须**先于** `/v1/projects/{id}` 注册，否则它会被当成项目 id。"""

    client, _manager, _project_id, _doer = seeded
    lib = client.get("/v1/projects/library").json()
    assert lib["ok"] is True
    assert {"course-development", "research-report"} <= {t["id"] for t in lib["templates"]}
    assert len(lib["roles"]) >= 5
    assert all(c["form"] for c in lib["criteria"])

    drafted = client.post(
        "/v1/projects/plan", json={"requirement": "我要做一套 4 讲的课程，配课件"}
    ).json()
    plan_id = drafted["plan"]["id"]
    assert drafted["ok"] is True and drafted["awaiting"] == "user-confirmation"

    # 未确认 → 不落项目（不是静默成功）
    refused = client.post(f"/v1/projects/plans/{plan_id}/apply").json()
    assert refused["ok"] is False and "确认" in refused["error"]

    assert client.post(f"/v1/projects/plans/{plan_id}/confirm",
                       json={"approved_by": "user"}).json()["ok"] is True
    applied = client.post(f"/v1/projects/plans/{plan_id}/apply").json()
    assert applied["ok"] is True and len(applied["tasks"]) == 6
    new_project = applied["project"]["id"]

    battle = client.get(f"/v1/projects/{new_project}/battle-map").json()
    assert battle["ok"] is True and battle["counts"]["running"] == 6
    assert set(battle["sources"]) == {"assignment", "task", "artifact", "review"}
    assert battle["needs_you"]["state"] == "running"
    assert battle["needs_you"]["deliveries"] == []

    needs = client.get("/v1/needs-you").json()
    assert needs["ok"] is True and needs["totals"]["running"] >= 1
    # 新落的项目在"正常跑"：它自己一条都不投，也不算进 attention。
    mine = next(row for row in needs["projects"] if row["project"] == new_project)
    assert mine["state"] == "running" and mine["deliveries"] == 0
    assert new_project not in [row["project"] for row in needs["attention"]]
    assert needs["deliveries"] == sum(row["deliveries"] for row in needs["attention"])


@pytest.mark.parametrize("selection", [
    {"asset_id": "asset:probe:team-scope", "asset_version": "1.2.3", "judgment_ids": ["rule-scope"]},
    "none",
    None,
])
def test_project_plan_rejects_a_task_selection_without_drafting(seeded, selection):
    client, manager, _project_id, _doer = seeded
    plans = manager.playbook_service().plans
    before = len(plans.list())

    response = client.post("/v1/projects/plan", json={
        "requirement": "我要做一套 4 讲的课程，配课件", "selection": selection,
    }).json()

    assert response["ok"] is False
    assert response["code"] == "KDNA_PROJECT_SELECTION_UNSUPPORTED"
    assert response["error"].strip()
    assert len(plans.list()) == before


def test_project_plan_transitions_reject_selection_before_writing(seeded):
    client, manager, _project_id, _doer = seeded
    plan = client.post("/v1/projects/plan", json={"requirement": "我要做一套 4 讲的课程"}).json()["plan"]
    plan_url = f"/v1/projects/plans/{plan['id']}"
    store = manager.playbook_service().plans

    rejected = client.post(f"{plan_url}/confirm", json={"selection": "none"}).json()
    assert rejected["code"] == "KDNA_PROJECT_SELECTION_UNSUPPORTED"
    assert store.get(plan["id"]).status == "draft"

    assert client.post(f"{plan_url}/confirm").json()["ok"]
    rejected = client.post(f"{plan_url}/apply", json={"selection": "none"}).json()
    assert rejected["code"] == "KDNA_PROJECT_SELECTION_UNSUPPORTED"
    assert store.get(plan["id"]).status == "confirmed"


def test_project_execution_does_not_drop_selection_and_start_anyway(seeded, monkeypatch):
    client, manager, project_id, _doer = seeded
    task_id = manager.project_service().store.get(project_id).tasks[0].id
    launches = []

    def continue_project(*args, **kwargs):
        launches.append((args, kwargs))

    monkeypatch.setattr(manager, "start_assistant_project_task", continue_project)
    selection = {"asset_id": "asset:probe:team-scope", "asset_version": "1.2.3", "judgment_ids": ["rule-scope"]}
    task_url = f"/v1/projects/{project_id}/tasks/{task_id}"
    before = manager.project_service().store.get(project_id).storage_dict()
    for path in (
        f"/v1/projects/{project_id}/continue",
        *(f"{task_url}/{action}" for action in ("retry", "handoff", "followups")),
    ):
        response = client.post(path, json={"task_id": task_id, "selection": selection}).json()
        assert response["ok"] is False
        assert response["code"] == "KDNA_PROJECT_SELECTION_UNSUPPORTED"
        assert response["error"].strip()
    assert launches == []
    assert manager.project_service().store.get(project_id).storage_dict() == before


def test_sidebar_task_titles_are_real_project_records(seeded):
    client, manager, project_id, _doer = seeded
    project = manager.project_service().store.get(project_id)
    row = client.get("/v1/projects").json()["projects"][0]
    assert row["task_items"] == [
        {"id": task.id, "title": task.title, "status": task.status,
         "session_id": task.runs[-1].get("session_id", "") if task.runs else ""}
        for task in project.tasks
    ]
    assert any(t["status"] == "accepted" for t in row["task_items"])
    assert sum(row["tasks"].values()) == len(row["task_items"])


def test_the_users_name_becomes_the_project_title(seeded):
    """三步向导第 1 步填的**名字**要成为项目名（2026-09-27 窗内实测的边角）。

    判据面＝**建出来那个项目的 `title`**（不是返回体里的其它字段）：
      · 带 `title` ⇒ 计划与项目**都用它**；
      · 不带 / 全空白 ⇒ 与今天逐字一致（**模板标题**，不许把现状弄坏）。
    """
    client, _manager, _project_id, _doer = seeded
    payload = {"requirement": "我要做一套 4 讲的课程，配课件"}

    # ① 不带名字 ⇒ 今天的行为：模板标题
    plain = client.post("/v1/projects/plan", json=payload).json()
    assert plain["ok"] is True
    template_title = plain["plan"]["title"]
    assert template_title
    assert client.post(f"/v1/projects/plans/{plain['plan']['id']}/confirm",
                       json={"approved_by": "user"}).json()["ok"] is True
    assert client.post(f"/v1/projects/plans/{plain['plan']['id']}/apply").json()["project"]["title"] == template_title

    # ② 带名字 ⇒ 计划与项目都用它
    named = client.post("/v1/projects/plan", json={**payload, "title": "开发 5 门课程"}).json()
    assert named["plan"]["title"] == "开发 5 门课程"
    assert client.post(f"/v1/projects/plans/{named['plan']['id']}/confirm",
                       json={"approved_by": "user"}).json()["ok"] is True
    assert client.post(f"/v1/projects/plans/{named['plan']['id']}/apply").json()["project"]["title"] == "开发 5 门课程"

    # ③ 全空白 ⇒ 也退回模板标题（空名字不许写进项目）
    blank = client.post("/v1/projects/plan", json={**payload, "title": "   "}).json()
    assert blank["plan"]["title"] == template_title


def test_member_rows_carry_the_read_only_session_pointer(seeded):
    """**W2（2026-09-27）**：`/v1/projects/{id}` 的每个成员行带一个**只读指针** `session_id`
    ——＝他最近一次真跑起来的尝试的会话（与 `task_items[].session_id` **同一条规则**，只是汇总到人这一层）。
    没有尝试的人 ⇒ **空串**（不许编）。

    验收命令（可复现）：`curl -s .../v1/projects/<id> | jq '.members[]|[.id,.session_id]'` ⇒ **每行都有 id**。
    """
    client, _manager, project_id, doer = seeded
    body = client.get(f"/v1/projects/{project_id}").json()
    rows = {m["id"]: m for m in body["members"]}
    assert body["members"] and all("id" in m and "session_id" in m for m in body["members"])
    # 这个夹具里没有"真跑起来的尝试"（`dispatch → report` 直连，没记 attempt）⇒ **每人都是空串**：
    # 指针**不许编**。非空那一半在 `test_assistant_project_continue_route.py` 里用真跑过的项目钉。
    assert rows and all(m["session_id"] == "" for m in body["members"])
    assert rows[doer]["session_id"] == ""


def test_the_plan_route_says_whether_this_should_be_a_project(seeded):
    """**W14①（2026-09-27）**：`POST /v1/projects/plan` 的返回里**能读到"该不该建项目"**
    ——`worthiness.start_project` ＋ 逐条理由（只读字段；判据取自**这份计划自己的形状**：角色数／步骤数／
    要交的活数／有没有验收判据）。**不新增状态、不改计划本身。**"""
    client, _manager, _project_id, _doer = seeded
    body = client.post("/v1/projects/plan", json={"requirement": "我要做一套 4 讲的课程，配课件"}).json()
    worth = body["worthiness"]
    assert worth["start_project"] is True
    assert any("角色" in r and "需要" in r for r in worth["reasons"]), worth
    # 判据面＝这份计划自己（角色/步骤/活/验收都在计划里读得到）
    assert len(body["plan"]["roles"]) >= 2 and len(body["plan"]["tasks"]) >= 1


def test_the_detail_payload_names_the_unassigned_count(seeded):
    """**W14③（2026-09-27）**：`/v1/projects/{id}` 也读得到**无主**的数（与 `battle_map.unassigned` 同一口径），
    于是"**总 ＝ Σ各成员手上的 ＋ 无主**"这一条在**看板/成员进度**这一侧也能核。"""
    client, manager, project_id, doer = seeded
    assert client.get(f"/v1/projects/{project_id}").json()["unassigned"] == 0

    service = manager.project_service()
    with service.store.execution_lock(project_id):
        coordinator = service.store.get(project_id).coordinator_agent_id
    service.dispatch(project_id, frm=coordinator, to=doer, title="待做的一件")
    service.archive_member(project_id, doer, reason="试")     # 移出 ⇒ 他那件**未完成的**活改判为未指派

    body = client.get(f"/v1/projects/{project_id}").json()
    assert body["unassigned"] == 1
    # **同批迁移（2026-09-27 第 18 回合）**：`members` 从此只列**在册**的人（与 `/v1/projects` 的概览
    # 同一口径）；被移出的人进 `archived_members`（行自带 `archived`／`status="ended"` 标记）。
    # 恒等式**照旧一处可核**，只是把归档那几行也算进"Σ成员手上的"——
    # 总 ＝ Σ在册 ＋ Σ归档 ＋ 无主。（`battle_map.by_member` 一直是"全员 ＋ `archived` 标记"，
    # 那条口径**没动**：恒等式的老家还是它。）
    assert [m["id"] for m in body["archived_members"]] == [doer]
    assert all(m["id"] != doer for m in body["members"])
    assert (sum(m["progress"]["total"] for m in body["members"])
            + sum(m["progress"]["total"] for m in body["archived_members"])
            + body["unassigned"] == len(body["project"]["tasks"]))
