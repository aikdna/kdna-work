"""成员的会话指针只来自可核对身份的真实尝试记录，不冒领移交前历史。"""

import pytest

from coworker.server import SessionManager


@pytest.fixture()
def members(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / "state")
    service = manager.project_service()
    project = service.start_project("合成移交项目", workspace=str(tmp_path))
    service.plan_roles(project.id, [{"id": "writer", "title": "撰写", "kind": "specialist"}])
    first = service.add_member(project.id, name="甲", role_id="writer", force_new=True)["agent"]
    second = service.add_member(project.id, name="乙", role_id="writer", force_new=True)["agent"]
    task = service.dispatch(project.id, frm=project.coordinator_agent_id, to=first.id, title="编写说明")["task"]
    return manager, service, project.id, first.id, second.id, task.id


def test_handoff_never_projects_previous_members_session(members):
    manager, service, project_id, first, second, task_id = members
    project = service.store.get(project_id)
    previous = f"{project_id}#{first}#{task_id}#aaaaaaaaaaaa"
    project.task(task_id).runs.append({"session_id": previous, "employee_id": "", "started_at": 1})
    service.store.save(project)
    assert manager._project_member_row(project, project.agent(first))["session_id"] == previous

    service.handoff_task(project_id, task_id, to=second, decided_by="user")
    handed_off = service.store.get(project_id)
    assert manager._project_member_row(handed_off, handed_off.agent(second))["session_id"] == ""
    current = f"{project_id}#{second}#{task_id}#bbbbbbbbbbbb"
    handed_off.task(task_id).runs.append({"session_id": current, "employee_id": "", "started_at": 2})
    service.store.save(handed_off)
    reloaded = service.store.get(project_id)
    assert manager._project_member_row(reloaded, reloaded.agent(second))["session_id"] == current
    assert manager._project_member_row(reloaded, reloaded.agent(first))["session_id"] == ""


@pytest.mark.parametrize("invalid_kind", ["project", "member", "task", "empty-attempt", "extra-part", "conflicting-member"])
def test_member_session_projection_rejects_unverifiable_identity(members, invalid_kind):
    manager, service, project_id, first, second, task_id = members
    project = service.store.get(project_id)
    parts = [project_id, first, task_id, "aaaaaaaaaaaa"]
    if invalid_kind in ("project", "member", "task"):
        parts[{"project": 0, "member": 1, "task": 2}[invalid_kind]] = "unrelated"
    elif invalid_kind == "empty-attempt":
        parts[3] = ""
    elif invalid_kind == "extra-part":
        parts.append("unrelated")
    run = {"session_id": "#".join(parts), "employee_id": first}
    if invalid_kind == "conflicting-member":
        run["project_member"] = second
    project.task(task_id).runs.append(run)
    assert manager._project_member_row(project, project.agent(first))["session_id"] == ""


def test_legacy_identity_in_session_id_is_kept_without_employee_metadata(members):
    manager, service, project_id, first, second, task_id = members
    project = service.store.get(project_id)
    own = f"{project_id}#{first}#{task_id}#aaaaaaaaaaaa"
    project.task(task_id).runs.extend([
        {"session_id": own},
        {"session_id": f"{project_id}#{second}#{task_id}#bbbbbbbbbbbb", "employee_id": ""},
    ])
    assert manager._project_member_row(project, project.agent(first))["session_id"] == own
