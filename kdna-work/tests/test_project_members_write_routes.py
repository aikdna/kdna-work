"""W3 后端半边（2026-09-27）：项目成员的**加 / 改（部分更新）/ 删（软删＝归档）**三条路由。

判据面＝**载荷（不是返回体）＋状态码**：
  · 加 ⇒ `/v1/projects/{id}` 的 `members` 里有他（含岗位标题）；
  · 改 `name` ⇒ 同一载荷里名字变了、**岗位没动**；再只改 `role_id` ⇒ 岗位变了、名字没动（**部分更新**）；
  · 删 ⇒ **软删**（`archived==true`，身份/事件都还在）**且他名下未完成的活逐条写清归属**
    （`assignee` 置空＝未指派，并在返回体里逐条列出）——**不静默丢**；
  · **有活正在跑 ⇒ DELETE 被拒 4xx ＋ 原因，且状态一个字节不改**（守卫在服务端）。
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.projects import CreatedBy
from coworker.server import SessionManager, create_app


@pytest.fixture()
def seeded(tmp_path: Path):
    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    project = service.start_project(
        "值班表：两班轮换",
        goal="排好两班值班表",
        workspace=str(tmp_path),
        created_by=CreatedBy.USER.value,
    )
    service.plan_roles(
        project.id,
        [
            {"id": "sched", "title": "排班", "kind": "specialist"},
            {"id": "check", "title": "核对", "kind": "reviewer"},
        ],
    )
    return TestClient(create_app(manager)), manager, project.id


def members_of(client: TestClient, project_id: str) -> dict[str, dict]:
    body = client.get(f"/v1/projects/{project_id}").json()
    return {m["id"]: m for m in body["members"]}


def test_add_then_update_name_only_keeps_the_role(seeded):
    """加一个人；**只给 `name` 的 PATCH** ⇒ 名字变了、岗位一个字没动（部分更新）。"""
    client, _manager, project_id = seeded
    added = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "sched", "domain": "运营"}).json()
    assert added["ok"] is True, added
    agent_id = added["agent"]["id"]
    row = members_of(client, project_id)[agent_id]
    assert (row["name"], row["role"], row["role_title"]) == ("小王", "sched", "排班")

    patched = client.patch(f"/v1/projects/{project_id}/members/{agent_id}",
                           json={"name": "王师傅"})
    assert patched.status_code == 200 and patched.json()["ok"] is True, patched.text
    assert patched.json()["changed"] == ["name"]
    row = members_of(client, project_id)[agent_id]     # 判据面＝**载荷**
    assert (row["name"], row["role"], row["role_title"]) == ("王师傅", "sched", "排班")

    again = client.patch(f"/v1/projects/{project_id}/members/{agent_id}", json={"role_id": "check"})
    assert again.json()["changed"] == ["role"]
    row = members_of(client, project_id)[agent_id]
    assert (row["name"], row["role_title"]) == ("王师傅", "核对")


def test_archive_is_a_soft_delete_that_writes_down_where_his_unfinished_work_goes(seeded):
    """删＝**软删**：`archived==true`（身份还在）；他名下未完成的活**改判为未指派**并逐条列出。"""
    client, manager, project_id = seeded
    added = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "sched"}).json()
    agent_id = added["agent"]["id"]
    service = manager.project_service()
    with service.store.execution_lock(project_id):
        project = service.store.get(project_id)
        coordinator = project.coordinator_agent_id
    service.dispatch(project_id, frm=coordinator, to=agent_id, title="排第一版")
    service.dispatch(project_id, frm=coordinator, to=agent_id, title="第二版初稿")

    removed = client.request("DELETE", f"/v1/projects/{project_id}/members/{agent_id}",
                             json={"reason": "换人"})
    assert removed.status_code == 200 and removed.json()["ok"] is True, removed.text
    body = removed.json()
    assert body["agent"]["archived"] is True
    assert sorted(t["title"] for t in body["unassigned_tasks"]) == ["排第一版", "第二版初稿"]
    assert all(t["assignee"] == "" for t in body["unassigned_tasks"])

    overview = client.get("/v1/projects").json()["projects"][0]
    assert any(m["id"] == agent_id for m in overview["archived_members"])
    assert not any(m["id"] == agent_id for m in overview["members"])
    tasks = {t["id"]: t for t in client.get(f"/v1/projects/{project_id}").json()["project"]["tasks"]}
    assert {t["title"]: t["assignee"] for t in tasks.values()} == {"排第一版": "", "第二版初稿": ""}


def test_the_two_payloads_agree_on_where_an_archived_member_lives(seeded):
    """**两处载荷对齐（2026-09-27 第 18 回合）**：同一个人被移出项目后，
    **概览**（`/v1/projects?include_archived=true`）与**详情**（`/v1/projects/{id}`）必须**同一份读法**——
    归档的人**进 `archived_members`、不在 `members`**（run81／run84／run85 第三次出现在同一处：详情原来
    把所有人都塞在 `members`、也没有这个字段）。行的 `archived`／`status` 标记照旧自带，两处逐字同形。"""

    client, manager, project_id = seeded
    added = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "sched"}).json()
    agent_id = added["agent"]["id"]
    assert client.request("DELETE", f"/v1/projects/{project_id}/members/{agent_id}").status_code == 200

    overview = client.get("/v1/projects", params={"include_archived": "true"}).json()["projects"][0]
    detail = client.get(f"/v1/projects/{project_id}").json()

    for label, payload in (("概览", overview), ("详情", detail)):
        assert "archived_members" in payload, f"{label} 载荷缺 archived_members"
        assert not any(m["id"] == agent_id for m in payload["members"]), f"{label} 里归档的人仍在 members"
        gone = [m for m in payload["archived_members"] if m["id"] == agent_id]
        assert gone and gone[0]["archived"] is True and gone[0]["status"] == "ended", label
    # 两处对**同一个人**给的行逐字同形（同一个行构造器，不是两套算法）。
    assert ([m for m in detail["archived_members"] if m["id"] == agent_id]
            == [m for m in overview["archived_members"] if m["id"] == agent_id])
    # 在册的人这一侧也一样：两处的 `members` 名单逐字相同。
    assert ([m["id"] for m in detail["members"]] == [m["id"] for m in overview["members"]])


def test_a_member_with_a_running_task_cannot_be_removed(seeded):
    """守卫（服务端）：**手上有活正在跑 ⇒ 4xx ＋ 原因**，且**状态一个字节不改**。"""
    client, manager, project_id = seeded
    added = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "sched"}).json()
    agent_id = added["agent"]["id"]
    service = manager.project_service()
    with service.store.execution_lock(project_id):
        project = service.store.get(project_id)
        coordinator = project.coordinator_agent_id
    dispatched = service.dispatch(project_id, frm=coordinator, to=agent_id, title="正在跑的那件")
    # 起一次真执行太重（要引擎/供应商）；这里直接把**守卫读的那个字段**置成 running。
    with service.store.execution_lock(project_id):
        project = service.store.get(project_id)
        project.task(dispatched["task"].id).status = "running"
        service.store.save(project)

    refused = client.delete(f"/v1/projects/{project_id}/members/{agent_id}")

    assert refused.status_code == 409, refused.text
    payload = refused.json()
    assert payload["ok"] is False and payload["code"] == "member_busy", payload
    assert "正在跑" in payload["error"] and "member_busy" not in payload["error"], payload
    row = members_of(client, project_id)[agent_id]
    assert row["archived"] is False
    tasks = {t["id"]: t for t in client.get(f"/v1/projects/{project_id}").json()["project"]["tasks"]}
    assert tasks[dispatched["task"].id]["assignee"] == agent_id
    assert tasks[dispatched["task"].id]["status"] == "running"


def test_unknown_member_and_unknown_role_are_named_refusals(seeded):
    """没有的人 ⇒ 404；未知岗位 ⇒ 400；都带**可读原因**（机器码只在 `code` 里）。"""
    client, _manager, project_id = seeded
    missing = client.delete(f"/v1/projects/{project_id}/members/j-nobody-0000")
    assert missing.status_code == 404 and missing.json()["code"] == "member_missing", missing.text

    added = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "sched"}).json()
    bad_role = client.patch(f"/v1/projects/{project_id}/members/{added['agent']['id']}",
                            json={"role_id": "no-such-role"})
    assert bad_role.status_code == 400 and bad_role.json()["code"] == "member_role_unknown", bad_role.text


def test_the_roster_label_never_falls_back_to_the_role_slug(seeded):
    """**F-14 收尾（第 34 回合）**：左栏「员工」区的**聚合行标签**（`ProjectStore.roster()`）也是
    **给眼睛看的角色词**——与 `roles[].title` **同一处来源**；**绝不回落 `agent.role`（slug）**
    （run96 实测 `team-row` 逐字 `course-designer ×1 1 个项目`）。取不到岗位词 ⇒ 退回名字。"""
    client, _manager, project_id = seeded
    added = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "验收-小王", "role_id": "sched"}).json()
    agent_id = added["agent"]["id"]
    service = _manager.project_service()
    rows = service.roster(key="domain")
    labels = [row["label"] for row in rows]
    assert "排班" in labels                                  # 岗位词（＝roles[].title）
    assert "sched" not in labels                             # **负向**：slug 不上榜
    assert all("course-designer" != label for label in labels)
    # 聚合行里的那个人，就是刚加的那位（同一条记录，不是另算一份）
    assert any(row["count"] >= 1 and "排班" == row["label"] for row in rows)
    assert agent_id


# ── **F-23（2026-09-27）**：同一个项目里**不许重名**（Owner 命名规则） ─────────────────────────
# 判定落在**服务端唯一一处**（`ProjectService._reject_duplicate_member_name`）⇒ 加人路由、改名
# 路由、以及任何生成侧调用都从这里过。判的是**最终那个名字**（常驻员工命中时用的是 `match.name`）。
def test_the_same_name_cannot_join_one_project_twice(seeded):
    """同名再加 ⇒ **409 ＋ 可读原因**，且**第二个人没有被建出来**。"""
    client, _manager, project_id = seeded
    first = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "sched"}).json()
    assert first["ok"] is True, first

    again = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "check"})
    assert again.status_code == 409, again.text
    payload = again.json()
    assert payload["ok"] is False and payload["code"] == "member_name_taken", payload
    # 人话里点出**是哪个名字重了**；机器码只进 `code`，不进人话（本仓约定）。
    assert "小王" in payload["error"] and "member_name_taken" not in payload["error"], payload
    # **负向（旧实现必红）**：同名必须被挡 ⇒ 在册成员里「小王」还只有一个。
    names = [m["name"] for m in members_of(client, project_id).values()]
    assert names.count("小王") == 1, names
    assert "项目负责人" in names, names   # 负责人本来就在项目里，闸门没碰他

    # 换一个名字就能进（挡的是重名，不是这个人）。
    second = client.post(f"/v1/projects/{project_id}/members",
                         json={"name": "小张", "role_id": "check"})
    assert second.status_code == 200, second.text
    names = [m["name"] for m in members_of(client, project_id).values()]
    assert sorted(names) == ["小张", "小王", "项目负责人"], names


def test_renaming_onto_a_taken_name_is_refused_but_other_patches_still_work(seeded):
    """改名**走同一道闸门**（否则绕开加人那条就白挡了）；只改岗位、或改成自己现在的名字都不该被拦。"""
    client, _manager, project_id = seeded
    a = client.post(f"/v1/projects/{project_id}/members",
                    json={"name": "小王", "role_id": "sched"}).json()["agent"]["id"]
    b = client.post(f"/v1/projects/{project_id}/members",
                    json={"name": "小张", "role_id": "check"}).json()["agent"]["id"]

    taken = client.patch(f"/v1/projects/{project_id}/members/{b}", json={"name": "小王"})
    assert taken.status_code == 409 and taken.json()["code"] == "member_name_taken", taken.text
    assert members_of(client, project_id)[b]["name"] == "小张"   # 名字没被改，也没有半改状态

    by_role = client.patch(f"/v1/projects/{project_id}/members/{b}", json={"role_id": "sched"})
    assert by_role.status_code == 200 and by_role.json()["changed"] == ["role"], by_role.text
    assert members_of(client, project_id)[b]["name"] == "小张"

    # 改成**自己现在的名字**（等价于空改）⇒ 不报、不写盘、`changed` 为空。
    same = client.patch(f"/v1/projects/{project_id}/members/{b}", json={"name": "小张"})
    assert same.status_code == 200 and same.json()["changed"] == [], same.text
    assert {a, b} <= set(members_of(client, project_id).keys())


def test_an_archived_namesake_does_not_block_the_name_forever(seeded):
    """**归档的人不占名字**：他已经移出项目了 ⇒ 那个名字可以再用（否则名字会被永久占住）。"""
    client, _manager, project_id = seeded
    first = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "sched"}).json()["agent"]["id"]
    assert client.delete(f"/v1/projects/{project_id}/members/{first}").status_code == 200

    again = client.post(f"/v1/projects/{project_id}/members",
                        json={"name": "小王", "role_id": "check"})
    assert again.status_code == 200 and again.json()["ok"] is True, again.text
    names = [m["name"] for m in members_of(client, project_id).values()]
    assert names.count("小王") == 1 and sorted(names) == ["小王", "项目负责人"], names
