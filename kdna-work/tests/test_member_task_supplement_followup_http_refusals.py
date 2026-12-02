"""Creation-refusal HTTP contract and real synthetic-source faults; NOT_RUN.

The transport seam checks readable text and machine-code preservation only.
The separate source-fault controls use real source recording/delivery, then
corrupt only pytest tmp state before the actual create-followup HTTP request.
Neither proves actual GUI observation, natural-model behavior or human acceptance.
"""
from copy import deepcopy
from pathlib import Path

import pytest

from coworker.projects import ProjectError
import test_member_task_supplement_contract as contract
import test_project_authority as authority_fixture

if Path(contract.__file__).resolve() != (
    contract.REPO / "kdna-work/tests/test_member_task_supplement_contract.py"
).resolve():
    raise RuntimeError("HTTP refusal controls require the permanent contract fixture")
harness = contract.harness

REQUIREMENT_CODES = (
    "project_followup_requirements_missing",
    "project_followup_requirements_changed",
    "project_followup_requirements_invalid",
    "project_followup_requirements_conflict",
    "project_followup_requirements_cycle",
    "project_followup_requirements_limit",
    "project_followup_source_check_unavailable",
    "task_supplement_invalid",
    "task_supplement_duplicate",
    "task_supplement_limit",
    "task_supplement_plain_text_source_required",
    "task_supplement_source_changed",
)


def body_for(source, receiver, service):
    return {"kind": "review", "request_id": "http-refusal-readable-source",
            "source_attempt": source.report["attempt"],
            "source_report_sha256": service.source_report_digest(source.report),
            "artifact_ids": list(source.report["artifacts"]), "assignee": receiver}


def assert_readable_refusal(result, code):
    assert result["ok"] is False and result["code"] == code
    assert "补充要求" in result["error"] and "本次未创建新任务" in result["error"]
    assert code not in result["error"] and "执行" not in result["error"]


@pytest.mark.parametrize("code", REQUIREMENT_CODES)
def test_creation_http_translates_source_refusal_without_changing_code(harness, monkeypatch, code):
    h = harness
    service = h["manager"].project_service()
    pid, _author, receiver, tid = contract.make_project(h)
    project_path = service.store.path_for(pid)
    before = project_path.read_bytes()
    calls, notifications = [], []

    def refuse(project_id, task_id, **payload):
        calls.append((project_id, task_id, payload))
        raise ProjectError(code)

    monkeypatch.setattr(service, "create_followup", refuse)
    monkeypatch.setattr(h["manager"], "notify_data_changed", lambda *args: notifications.append(args))
    body = {"kind": "review", "request_id": "http-refusal-transport-seam",
            "source_attempt": "synthetic-attempt", "source_report_sha256": "1" * 64,
            "artifact_ids": ["synthetic-artifact"], "assignee": receiver}
    response = h["client"].post(f"/v1/projects/{pid}/tasks/{tid}/followups", json=body)
    assert response.status_code == 200
    assert_readable_refusal(response.json(), code)
    assert calls == [(pid, tid, dict(body, feedback="", supplemental_paths=[], target_plan_task_id=None))]
    assert not notifications and not h["provider"].inputs
    assert project_path.read_bytes() == before


@pytest.mark.parametrize("code, expected", (
    ("project_followup_source_changed", "来源报告已变化，请重新打开并选择这份已交付成果。"),
    ("project_followup_unknown_test_refusal", "project_followup_unknown_test_refusal"),
))
def test_creation_http_keeps_existing_messages_and_unknown_code_fallback(harness, monkeypatch, code, expected):
    h = harness
    pid, _author, receiver, tid = contract.make_project(h)
    service = h["manager"].project_service()
    before = service.store.path_for(pid).read_bytes()

    def refuse(*_args, **_kwargs):
        raise ProjectError(code)

    monkeypatch.setattr(service, "create_followup", refuse)
    body = {"kind": "review", "request_id": "http-refusal-adjacent-seam",
            "source_attempt": "synthetic-attempt", "source_report_sha256": "1" * 64,
            "artifact_ids": ["synthetic-artifact"], "assignee": receiver}
    response = h["client"].post(f"/v1/projects/{pid}/tasks/{tid}/followups", json=body)
    assert response.status_code == 200
    assert response.json() == {"ok": False, "code": code, "error": expected}
    assert service.store.path_for(pid).read_bytes() == before
    assert not h["provider"].inputs


@pytest.mark.parametrize("fault, code", (
    ("missing_selected_ids", "project_followup_requirements_missing"),
    ("changed_canonical_text", "task_supplement_source_changed"),
    ("display_source", "task_supplement_plain_text_source_required"),
    ("checker_unavailable", "project_followup_source_check_unavailable"),
))
def test_actual_creation_source_fault_is_readable_and_preserves_old_delivery(harness, monkeypatch, fault, code):
    h = harness
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", authority_fixture.Executor)
    pid, author, receiver, tid = contract.make_project(h)
    contact, seen = contract.record_via_discovery(h, pid, author, client_id="http-refusal-source-800")
    assert seen["target"] == tid
    rows = contract.supplements(h, pid, tid)
    assert len(rows) == 1 and rows[0]["quote"] == contract.UPDATE
    result, _request, rendered = contract.run_task(h, pid, tid)
    assert result["delivery"]["status"] == "registered" and contract.UPDATE in rendered
    service = h["manager"].project_service()
    project = contract.project(h, pid)
    source = project.task(tid)
    body = body_for(source, receiver, service)
    artifacts = []
    for artifact in project.artifacts:
        if artifact.id in source.report["artifacts"]:
            path = Path(artifact.path)
            assert path.resolve().is_relative_to(h["tmp"].resolve()) and not path.is_symlink()
            artifacts.append((path, path.read_bytes()))
    assert artifacts

    if fault == "missing_selected_ids":
        with service.store.execution_lock(pid):
            current = service.store.get(pid)
            assert current.task(tid).runs[-1]["input_supplement_ids"] == [rows[0]["id"]]
            del current.task(tid).runs[-1]["input_supplement_ids"]
            service.store.save(current, expect_revision=current.revision)
    elif fault in {"changed_canonical_text", "display_source"}:
        record = h["manager"].session_store.load(contact["sid"])
        assert record is not None
        users = [m for m in record.messages if m.get("role") == "user"
                 and m.get("_project_delivery", {}).get("source_turn_id") == contact["turn"]]
        assert len(users) == 1 and users[0]["content"] == contract.SOURCE
        if fault == "changed_canonical_text":
            users[0]["content"] = users[0]["content"].replace("800", "700", 1)
        else:
            users[0]["_display"] = {"text": "synthetic noncanonical display"}
        h["manager"].session_store.save(record)
    else:
        monkeypatch.setattr(service, "_source_requirement_check", None)

    project_path = service.store.path_for(pid)
    assert project_path.resolve().is_relative_to(h["tmp"].resolve())
    before = project_path.read_bytes()
    source_before = deepcopy(contract.project(h, pid).task(tid).to_dict())
    record_before = deepcopy(h["manager"].session_store.load(contact["sid"]).messages)
    provider_calls = len(h["provider"].inputs)
    response = h["client"].post(f"/v1/projects/{pid}/tasks/{tid}/followups", json=body)
    assert response.status_code == 200
    assert_readable_refusal(response.json(), code)
    assert len(h["provider"].inputs) == provider_calls and not h["provider"].queue
    assert project_path.read_bytes() == before
    assert contract.project(h, pid).task(tid).to_dict() == source_before
    assert h["manager"].session_store.load(contact["sid"]).messages == record_before
    for path, old_bytes in artifacts:
        assert path.read_bytes() == old_bytes
