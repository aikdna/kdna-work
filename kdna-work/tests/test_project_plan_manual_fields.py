"""向导字段经过 REST → 草稿 → 确认 → 项目，使用隔离状态且不启动任务。"""

import pytest
from fastapi.testclient import TestClient

from coworker.projects import ProjectStore
from coworker.projects.plans import PlanStore
from coworker.server import SessionManager, create_app


@pytest.fixture()
def planning(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path / "default", data_dir=tmp_path / "state")
    return TestClient(create_app(manager)), manager


def test_wizard_fields_round_trip_without_resident_or_execution_authority(planning, tmp_path):
    client, manager = planning
    workspace = tmp_path / "chosen-workspace"
    workspace.mkdir()
    # 常驻库里有同名、同岗位候选，也不能覆盖明确的项目员工。
    manager.employees.create({"id": "existing-lin", "name": "小林", "role": "manual-1"})
    body = {
        "requirement": "检查活动材料并形成有出处的完整说明，保留全部待确认项",
        "workspace": str(workspace),
        "title": "活动复盘",
        "employees": [{"name": "小林", "tenure": "project", "duty": "逐项核对事实并写说明"}],
        "custom_role": "引用标注出处，不确定时先问用户",
    }
    response = client.post("/v1/projects/plan", json=body).json()
    assert response["ok"] is True and response["awaiting"] == "user-confirmation"
    draft = response["plan"]
    plan_id = draft["id"]
    assert draft["workspace"] == body["workspace"]
    assert draft["requirement"] == body["requirement"] and draft["goal"] == body["requirement"]
    assert draft["custom_role"] == body["custom_role"]
    assert draft["employees"][0]["name"] == "小林"
    assert manager.project_service().store.list() == []
    reloaded = PlanStore(manager.playbook_service().plans.root).get(plan_id)
    assert reloaded.employees == draft["employees"]
    assert reloaded.requirement == body["requirement"] and reloaded.goal == body["requirement"]
    assert client.post(f"/v1/projects/plans/{plan_id}/confirm", json={"approved_by": "user"}).json()["ok"]
    applied = client.post(f"/v1/projects/plans/{plan_id}/apply").json()
    assert applied["ok"] is True
    project = ProjectStore(manager.project_service().store.root).get(applied["project"]["id"])
    assert project.workspace == body["workspace"] and project.title == body["title"]
    assert project.assistant_origin is None and project.assistant_execution_policy == ""
    assert len(project.tasks) == 1 and len(project.agents) == 2
    task = project.tasks[0]
    assert manager._task_workspace(project, task) == str(workspace)
    member = project.agent(task.assignee)
    assert member.name == "小林" and member.resident_ref == ""
    assert member.id != "existing-lin" and member.role == task.role_id
    assert project.goal == body["requirement"]
    assert task.instructions == (
        f"当前员工：小林\n本员工职责：{body['employees'][0]['duty']}"
        f"\n共有角色约束：{body['custom_role']}"
    )
    assert body["requirement"] not in task.instructions
    assert task.status == "queued" and task.runs == []


@pytest.mark.parametrize(("extra", "message"), [
    ({"employees": [{"name": "小林", "tenure": "resident", "duty": "核对材料"}]}, "常驻员工"),
    ({"employees": [{"name": "", "tenure": "project", "duty": "核对材料"}]}, "补上姓名"),
    ({"employees": "invalid"}, "列表格式"),
    ({"custom_role": ["invalid"]}, "须为文字"),
])
def test_invalid_wizard_fields_return_actionable_error_before_draft(planning, extra, message):
    client, manager = planning
    result = client.post("/v1/projects/plan", json={"requirement": "整理材料", **extra}).json()
    assert result["ok"] is False and result["plan"] is None
    assert message in result["error"]
    assert manager.playbook_service().plans.list() == []
    assert manager.project_service().store.list() == []


def test_legacy_request_without_manual_fields_keeps_template(planning):
    client, _manager = planning
    result = client.post("/v1/projects/plan", json={"requirement": "做一套课程，配课件"}).json()
    assert result["ok"] is True
    plan = result["plan"]
    assert plan["template_id"] == "course-development"
    assert len(plan["tasks"]) == 6 and plan["employees"] == [] and plan["custom_role"] == ""
