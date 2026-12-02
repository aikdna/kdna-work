"""HTTP recovery acknowledges a persisted attempt and member, never live state by guess.

No provider, engine, shell or service process: these fixtures persist real TaskRecords
and exercise the real route/service lock. They do not establish exactly-once execution.
"""
from unittest.mock import AsyncMock, Mock

import pytest

from coworker.projects import ProjectError
from coworker.projects.models import Agent, Project, TaskRecord
from coworker.server import SessionManager, create_app
from fastapi.testclient import TestClient

PID, TID, A, B = "p0123456789ab", "t1", "j-member-a", "j-member-b"
OLD, NEW = f"{PID}#{A}#{TID}#old", f"{PID}#{A}#{TID}#new"


def _setup(tmp_path, monkeypatch, *, runs=True):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "state", workspace=tmp_path)
    service = manager.project_service()
    service.store.create(Project(
        id=PID, title="合成恢复项目", workspace=str(tmp_path), owner="user",
        coordinator_agent_id=A, agents=[Agent(id=A, name="甲", project_id=PID),
                                      Agent(id=B, name="乙", project_id=PID)],
        tasks=[TaskRecord(id=TID, project_id=PID, title="保留原稿", assignee=A,
                          status="interrupted", criteria=["旧稿保留"],
                          report={"detail": "原稿已保留", "artifacts": ["original.md"]},
                          runs=[{"session_id": OLD, "status": "interrupted",
                                 "artifact": "original.md"}] if runs else [])],
    ))
    run = AsyncMock(side_effect=AssertionError("retry must not dispatch or execute"))
    monkeypatch.setattr(manager, "run_project_task", run)
    return manager, service, run


def _body(sid=OLD, assignee=A):
    return {"decided_by": "user", "acknowledge_possible_side_effects": True,
            "expected_attempt": sid, "expected_assignee": assignee}


def _post(client, body):
    return client.post(f"/v1/projects/{PID}/tasks/{TID}/retry", json=body).json()


def _bytes(service):
    return (service.store.root / f"{PID}.json").read_bytes()


def test_old_window_cannot_reset_a_new_already_interrupted_attempt(tmp_path, monkeypatch):
    manager, service, run = _setup(tmp_path, monkeypatch)
    acknowledgement = _body()  # captured before a different window acknowledged/re-ran
    service.retry_interrupted_task(PID, TID, decided_by="user", acknowledge_possible_side_effects=True)
    project = service.store.get(PID)
    project.task(TID).runs.append({"session_id": NEW, "status": "running"})
    project.task(TID).status = "running"
    service.store.save(project)
    service.finish_execution(PID, TID, status="interrupted", reason="new attempt stopped")
    before = _bytes(service)
    save = Mock(wraps=service.store.save)
    monkeypatch.setattr(service.store, "save", save)
    with TestClient(create_app(manager)) as client:
        result = _post(client, acknowledgement)
    assert result["ok"] is False and "已变化" in result["error"]
    assert _bytes(service) == before and service.store.get(PID).task(TID).runs[-1]["session_id"] == NEW
    save.assert_not_called()
    run.assert_not_called()


def test_same_observed_attempt_accepts_once_and_duplicate_ack_changes_nothing(tmp_path, monkeypatch):
    manager, service, run = _setup(tmp_path, monkeypatch)
    old_task = service.store.get(PID).task(TID).to_dict()
    with TestClient(create_app(manager)) as client:
        result = _post(client, _body())
        assert result["ok"] is True and result["run_once"] is False
        task = service.store.get(PID).task(TID)
        assert task.status == "queued" and task.runs == old_task["runs"] and task.report == old_task["report"]
        assert len(service.store.get(PID).messages) == 1
        before = _bytes(service)
        duplicate = _post(client, _body())
    assert duplicate["ok"] is False and "只有已中断" in duplicate["error"]
    assert _bytes(service) == before
    run.assert_not_called()


def test_old_assignee_confirmation_does_not_reset_after_handoff(tmp_path, monkeypatch):
    manager, service, run = _setup(tmp_path, monkeypatch)
    service.handoff_task(PID, TID, to=B, decided_by="user", reason="另请乙检查")
    before = _bytes(service)
    with TestClient(create_app(manager)) as client:
        result = _post(client, _body())
    assert result["ok"] is False and "已变化" in result["error"]
    assert _bytes(service) == before and service.store.get(PID).task(TID).assignee == B
    run.assert_not_called()


@pytest.mark.parametrize("changes", [
    {"expected_attempt": None}, {"expected_attempt": 7},
    {"expected_assignee": None}, {"expected_assignee": []}, {"expected_assignee": ""},
    {"expected_attempt": ...}, {"expected_assignee": ...},
])
def test_http_missing_or_non_string_identity_fails_closed(tmp_path, monkeypatch, changes):
    manager, service, run = _setup(tmp_path, monkeypatch)
    body = _body()
    for field, value in changes.items():
        if value is ...:
            body.pop(field)
        else:
            body[field] = value
    before = _bytes(service)
    with TestClient(create_app(manager)) as client:
        result = _post(client, body)
    assert result["ok"] is False and "缺少执行记录或接手人" in result["error"]
    assert _bytes(service) == before
    run.assert_not_called()


@pytest.mark.parametrize("sid, accepted", [("", True), (OLD, False)])
def test_no_runs_requires_explicit_empty_expected_sid(tmp_path, monkeypatch, sid, accepted):
    manager, service, run = _setup(tmp_path, monkeypatch, runs=False)
    before = _bytes(service)
    with TestClient(create_app(manager)) as client:
        result = _post(client, _body(sid))
    assert result["ok"] is accepted
    assert service.store.get(PID).task(TID).status == ("queued" if accepted else "interrupted")
    if not accepted:
        assert _bytes(service) == before
    run.assert_not_called()


@pytest.mark.parametrize("last", [{}, {"session_id": ""}, {"session_id": 7}])
def test_damaged_run_never_means_no_runs(tmp_path, monkeypatch, last):
    manager, service, run = _setup(tmp_path, monkeypatch)
    project = service.store.get(PID)
    project.task(TID).runs[-1] = last
    service.store.save(project)
    before = _bytes(service)
    with TestClient(create_app(manager)) as client:
        result = _post(client, _body(""))
    assert result["ok"] is False and "执行记录无法确认" in result["error"]
    assert _bytes(service) == before
    run.assert_not_called()


@pytest.mark.parametrize("sid, assignee", [(None, A), (OLD, None)])
def test_direct_service_partial_observation_is_refused(tmp_path, monkeypatch, sid, assignee):
    _manager, service, _run = _setup(tmp_path, monkeypatch)
    before = _bytes(service)
    with pytest.raises(ProjectError, match="缺少执行记录或接手人"):
        service.retry_interrupted_task(PID, TID, decided_by="user", acknowledge_possible_side_effects=True,
                                       expected_attempt=sid, expected_assignee=assignee)
    assert _bytes(service) == before


def test_trusted_internal_legacy_call_may_omit_both_observations(tmp_path, monkeypatch):
    _manager, service, run = _setup(tmp_path, monkeypatch)
    task = service.retry_interrupted_task(PID, TID, decided_by="user", acknowledge_possible_side_effects=True)
    assert task.status == "queued" and task.runs[-1]["session_id"] == OLD
    run.assert_not_called()
