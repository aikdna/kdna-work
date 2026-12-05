"""Ordinary project judgment choices are scoped to one approved attempt."""

import copy
import hashlib

import pytest
from fastapi.testclient import TestClient

import coworker.agent as agent_module
from coworker.projects import ProjectError, ProjectStore
from coworker.projects.models import TaskRecord
from coworker.server import create_app

from test_task_judgment import (
    RecordingProvider,
    _all_keys,
    _block_from_messages,
    _library_asset,
    _manager,
    _selection,
    requires_cli,
)


def _project(manager, workspace):
    service = manager.project_service()
    project = service.start_project("读书会简报", workspace=str(workspace))
    service.plan_roles(project.id, [
        {"id": "author", "title": "作者", "kind": "specialist"},
        {"id": "review", "title": "核对员", "kind": "reviewer"},
    ])
    tasks = []
    for role, name in (("author", "李岚"), ("review", "陈实")):
        member = service.add_member(project.id, name=name, role_id=role)
        task = service.dispatch(project.id, frm=project.coordinator_agent_id,
                                to=member["agent"].id, title=f"{name}的工作")
        tasks.append(task["task"])
    return project, *tasks


def _run(client, project, task, **kwargs):
    body = dict(workspace=project.workspace, **kwargs)
    if "selection" in body:
        body.setdefault("expected_assignee", task.assignee)
        body.setdefault("expected_attempt", "")
    response = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/run", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _public_attempt(client, project, task):
    rows = client.get(f"/v1/projects/{project.id}").json()["project"]["tasks"]
    return next(row["runs"][-1] for row in rows if row["id"] == task.id)


def test_explicit_none_is_recorded_without_inheriting_into_other_tasks(tmp_path, monkeypatch):
    provider = RecordingProvider()
    manager = _manager(tmp_path, monkeypatch, provider)
    monkeypatch.setattr(agent_module, "active_capsule_context", lambda *a, **k: ("LEGACY-CAPSULE-MARKER", None))
    project, author, reviewer = _project(manager, tmp_path / "ws")
    with TestClient(create_app(manager)) as client:
        result = _run(client, project, author, selection="none")
        assert result["ok"] and result["run_once"], result
        author_calls = copy.deepcopy(provider.calls)
        assert author_calls and "LEGACY-CAPSULE-MARKER" not in str(author_calls)
        judgment = _public_attempt(client, project, author)["judgment"]
        assert judgment["mode"] == "none" and judgment["explicit"] is True
        assert judgment["attempts"][0]["session_id"] == result["session_id"]

        legacy = _run(client, project, reviewer)
        assert legacy["ok"] and legacy["run_once"], legacy
        assert "LEGACY-CAPSULE-MARKER" in str(provider.calls[len(author_calls):])
        assert "judgment" not in _public_attempt(client, project, reviewer)


@pytest.mark.parametrize(("options", "code"), [
    ({"selection": None}, "KDNA_TASK_SELECTION_INVALID"),
    ({"selection": "none", "chain": True}, "KDNA_PROJECT_SELECTION_UNSUPPORTED"),
    ({"selection": "none", "expected_assignee": "j-stale"}, "KDNA_PROJECT_SELECTION_ASSIGNEE_CHANGED"),
    ({"selection": "none", "expected_attempt": "stale-attempt"}, "KDNA_PROJECT_SELECTION_ATTEMPT_CHANGED"),
    ({"selection": {"asset_id": "missing", "asset_version": "0.1.0", "judgment_ids": ["absent"]}},
     "KDNA_TASK_SELECTION_NOT_FOUND"),
])
def test_refused_selection_keeps_the_task_queued(tmp_path, monkeypatch, options, code):
    provider = RecordingProvider()
    manager = _manager(tmp_path, monkeypatch, provider)
    project, author, _reviewer = _project(manager, tmp_path / "ws")
    with TestClient(create_app(manager)) as client:
        result = _run(client, project, author, **options)
    assert result["ok"] is False and result["run_once"] is False
    assert result["code"] == code
    assert not provider.calls
    task = manager.project_service().store.get(project.id).task(author.id)
    assert task.status == "queued" and task.runs == []


@requires_cli
def test_author_and_reviewer_get_separate_verified_attempts(tmp_path, monkeypatch):
    _library, created = _library_asset(tmp_path)
    provider = RecordingProvider()
    manager = _manager(tmp_path, monkeypatch, provider)
    monkeypatch.setattr(agent_module, "active_capsule_context", lambda *a, **k: ("LEGACY-CAPSULE-MARKER", None))
    project, author, reviewer = _project(manager, tmp_path / "ws")
    author_selection = _selection(created, ["opening"])
    reviewer_selection = _selection(created, ["second"])
    execution_reads = []
    with TestClient(create_app(manager)) as client:
        for task, selection in ((author, author_selection), (reviewer, reviewer_selection)):
            provider.calls.clear()
            result = _run(client, project, task, selection=selection)
            assert result["ok"] and result["run_once"], result
            (task_call,) = (messages for messages in provider.calls if not any(
                message.get("role") == "system" and str(message.get("content", "")).startswith("You title chat sessions.")
                for message in messages
            ))
            block = _block_from_messages(task_call)
            assert "LEGACY-CAPSULE-MARKER" not in str(task_call)
            run = _public_attempt(client, project, task)
            assert run["session_id"] == result["session_id"]
            assert result["session_id"].split("#")[:3] == [project.id, task.assignee, task.id]
            judgment = run["judgment"]
            assert judgment["selection"] == selection
            assert "sha256:" + hashlib.sha256(block.encode()).hexdigest() == judgment["hashes"]["prepared_block_sha256"]
            assert not {"block", "content", "envelope", "judgment_binding"} & _all_keys(judgment)
            (attempt,) = judgment["attempts"]
            assert attempt["session_id"] == run["session_id"] and attempt["n"] == 1
            assert attempt["read"]["snapshot_id"] != judgment["read"]["snapshot_id"]
            assert attempt["read"]["receipt_id"] != judgment["read"]["receipt"]["receipt_id"]
            execution_reads.append(attempt["read"])
            calls_before = len(provider.calls)
            repeat = _run(client, project, task, selection=selection, expected_attempt=run["session_id"])
            assert repeat["ok"] and repeat["run_once"] is False
            assert repeat["task"]["runs"][-1]["judgment"] == judgment
            assert "judgment_binding" not in repeat["task"]["runs"][-1]
            assert len(provider.calls) == calls_before
    assert execution_reads[0]["receipt_id"] != execution_reads[1]["receipt_id"]

    reopened = ProjectStore(manager.project_service().store.root).get(project.id)
    for task in (author, reviewer):
        assert reopened.task(task.id).to_dict()["runs"][-1]["judgment"]["mode"] == "selected"
    wrong_receipt = reopened.storage_dict()["tasks"][0]
    wrong_receipt["runs"][0]["judgment_binding"]["attempts"][0]["session_id"] = (
        reopened.task(reviewer.id).runs[0]["session_id"]
    )
    with pytest.raises(ProjectError, match="project_task_judgment_binding_invalid"):
        TaskRecord.from_dict(wrong_receipt)
