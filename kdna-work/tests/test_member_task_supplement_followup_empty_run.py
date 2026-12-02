"""Actual manager claim -> empty-input execution-validator probes.

Authored as text only; NOT_RUN. The verified permanent supplement harness
blocks sockets, strips credentials/proxies and supplies an unused preview number.
The real manager performs the source delivery and durable followup claim. The observer
never invents a running task. Faults touch only this test's temporary metadata.
"""
import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

import pytest

from coworker.projects import ProjectError
from coworker.projects.models import followup_digest
from test_member_task_supplement_contract import (
    harness, make_project, run_task, close_owned,
)


class HarnessProbeComplete(BaseException):
    """Stop after the exact validator probe, before any followup provider call."""


def _validator_outcome(service, pid, task_id, sid, workspace):
    try:
        project, task = service.check_followup_execution(pid, task_id, sid, workspace)
    except ProjectError as exc:
        value = str(exc)
        code = value if re.fullmatch(r"[a-z][a-z0-9_]+", value) else "non_code_project_error"
        return {"kind": "ProjectError", "code": code}
    return {"kind": "returned", "project_id": project.id, "task_id": task.id}


def _source_protection(manager, service, pid, source_id, source_sid):
    project = service.store.get(pid)
    record = manager.session_store.load(source_sid)
    return {
        "source_task": deepcopy(project.task(source_id).to_dict()),
        "source_messages": deepcopy(record.messages) if record else None,
        "artifacts": {a.id: hashlib.sha256(Path(a.path).read_bytes()).hexdigest()
                      for a in project.artifacts if a.task_id == source_id},
    }


def _actual_claim_probe(h, monkeypatch, *, mutation, legacy=False):
    from test_project_authority import Executor
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)
    manager, provider = h["manager"], h["provider"]
    service = manager.project_service()
    pid, _first, reviewer, source_id = make_project(h, title="Empty inherited validator probe")
    observation = {"stage": "source_setup", "mutation": mutation, "legacy_copy": legacy}
    saved_clean = None
    seen_sid = None
    target_id = None
    try:
        # Do not record800: this source has real instructions but no quote rows.
        source_result, _request, _rendered = run_task(h, pid, source_id)
        assert source_result["delivery"]["status"] == "registered", source_result
        source_sid = source_result["session_id"]
        project = service.store.get(pid)
        source = project.task(source_id)
        response = h["client"].post(
            f"/v1/projects/{pid}/tasks/{source_id}/followups",
            json=dict(kind="review", request_id="empty-inherited-validator-probe",
                      source_attempt=source.report["attempt"],
                      source_report_sha256=service.source_report_digest(source.report),
                      artifact_ids=list(source.report["artifacts"]), assignee=reviewer),
        )
        assert response.status_code == 200 and response.json()["ok"]
        target_id = response.json()["task"]["id"]
        followup = service.store.get(pid).task(target_id)
        assert followup.status == "queued" and followup.runs == []
        assert followup.followup["source_requirements"] == []
        assert followup.followup["source_requirements_sha256"] == followup_digest([])
        protected_before = _source_protection(manager, service, pid, source_id, source_sid)
        source_calls = len(provider.inputs)
        workspaces = {}
        actual_prepare = service.prepare_followup_execution

        def observe_prepare(project, task, session_id):
            workspace = actual_prepare(project, task, session_id)
            if task.id == target_id:
                workspaces[session_id] = workspace
            return workspace

        monkeypatch.setattr(service, "prepare_followup_execution", observe_prepare)
        actual_notify = manager.notify_data_changed
        fired = False

        def after_actual_claim(*args, **kwargs):
            nonlocal fired, saved_clean, seen_sid
            result = actual_notify(*args, **kwargs)
            if fired:
                return result
            current = service.store.get(pid).task(target_id)
            if current is None or current.status != "running" or not current.runs:
                return result
            fired = True
            seen_sid = current.runs[-1]["session_id"]
            workspace = workspaces[seen_sid]
            observation.update(
                stage="actual_claim_before_provider", project_id=pid,
                source_task_id=source_id, target_task_id=target_id, session_id=seen_sid,
                workspace=workspace, actual_run_count=len(current.runs),
                host_run=deepcopy(current.runs[-1]),
                clean_validator=_validator_outcome(service, pid, target_id, seen_sid, workspace),
                source_provider_calls=source_calls,
                calls_at_actual_claim=len(provider.inputs),
            )
            path = service.store.path_for(pid)
            saved_clean = path.read_bytes()
            if observation["clean_validator"]["kind"] != "returned":
                raise HarnessProbeComplete()
            raw = json.loads(saved_clean)
            target = next(row for row in raw["tasks"] if row["id"] == target_id)
            run = target["runs"][-1]
            if legacy:
                raw["schema_version"] = 11
                target["followup"].pop("source_requirements")
                target["followup"].pop("source_requirements_sha256")
                run.pop("source_input_requirements")
                run.pop("source_input_requirements_sha256")
                if mutation == "correct_sha":
                    run["source_input_requirements_sha256"] = followup_digest([])
                elif mutation == "wrong_sha":
                    run["source_input_requirements"] = []
                    run["source_input_requirements_sha256"] = "0" * 64
                elif mutation == "null_rows":
                    run["source_input_requirements"] = None
                    run["source_input_requirements_sha256"] = followup_digest([])
                elif mutation != "missing_pair":
                    raise ValueError("unknown synthetic mutation")
            elif mutation == "missing_pair":
                run.pop("source_input_requirements")
                run.pop("source_input_requirements_sha256")
            elif mutation == "missing_rows":
                run.pop("source_input_requirements")
            elif mutation == "missing_sha":
                run.pop("source_input_requirements_sha256")
            elif mutation == "wrong_sha":
                run["source_input_requirements_sha256"] = "0" * 64
            elif mutation == "null_rows":
                run["source_input_requirements"] = None
            else:
                raise ValueError("unknown synthetic mutation")
            path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            injected = path.read_bytes()
            observation.update(
                stage="target_probe_completed",
                injected_project_sha256=hashlib.sha256(injected).hexdigest(),
                target_validator=_validator_outcome(service, pid, target_id, seen_sid, workspace),
                project_bytes_unchanged=path.read_bytes() == injected,
                provider_calls_unchanged=len(provider.inputs) == source_calls,
                source_protected=_source_protection(manager, service, pid, source_id, source_sid) == protected_before,
                run_count_after=len(service.store.get(pid).task(target_id).runs),
                no_target_report=service.store.get(pid).task(target_id).report == {},
            )
            raise HarnessProbeComplete()

        monkeypatch.setattr(manager, "notify_data_changed", after_actual_claim)
        with pytest.raises(HarnessProbeComplete):
            asyncio.run(manager.run_project_task(pid, target_id))
        return observation
    finally:
        # The targeted validator is read-only. Restoring the intentional corrupt
        # tmp metadata and closing the actual paused attempt are separate teardown.
        if saved_clean is not None:
            service.store.path_for(pid).write_bytes(saved_clean)
        if target_id and seen_sid:
            with service.store.execution_lock(pid):
                current = service.store.get(pid).task(target_id)
                if (current is not None and current.status == "running" and current.runs
                        and current.runs[-1].get("session_id") == seen_sid):
                    service.finish_execution(pid, target_id, status="interrupted",
                                             reason="Synthetic validator probe stopped before provider")
        close_owned(manager)
        (h["tmp"] / "validator-observation.json").write_text(
            json.dumps(observation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _assert_actual_probe(observation):
    assert observation["stage"] == "target_probe_completed", observation
    assert observation["actual_run_count"] == observation["run_count_after"] == 1
    assert observation["clean_validator"]["kind"] == "returned"
    assert observation["host_run"]["source_input_requirements"] == []
    assert observation["host_run"]["source_input_requirements_sha256"] == followup_digest([])
    assert observation["calls_at_actual_claim"] == observation["source_provider_calls"]
    assert observation["project_bytes_unchanged"]
    assert observation["provider_calls_unchanged"]
    assert observation["source_protected"]
    assert observation["no_target_report"]


@pytest.mark.parametrize("mutation", ["missing_pair", "missing_rows", "missing_sha"])
def test_new_empty_binding_requires_complete_actual_run_pair(harness, monkeypatch, mutation):
    observation = _actual_claim_probe(harness, monkeypatch, mutation=mutation)
    _assert_actual_probe(observation)
    assert observation["target_validator"] == {
        "kind": "ProjectError", "code": "project_followup_requirements_changed"}


@pytest.mark.parametrize("mutation", ["wrong_sha", "null_rows"])
def test_new_empty_binding_checks_digest_and_refuses_null(harness, monkeypatch, mutation):
    observation = _actual_claim_probe(harness, monkeypatch, mutation=mutation)
    _assert_actual_probe(observation)
    assert observation["target_validator"] == {
        "kind": "ProjectError", "code": "project_followup_requirements_changed"}


@pytest.mark.parametrize("mutation,expected", [
    ("missing_pair", "returned"), ("correct_sha", "returned"),
    ("wrong_sha", "ProjectError"), ("null_rows", "ProjectError"),
])
def test_derived_legacy_empty_chain_and_optional_digest(harness, monkeypatch, mutation, expected):
    observation = _actual_claim_probe(harness, monkeypatch, mutation=mutation, legacy=True)
    _assert_actual_probe(observation)
    assert observation["target_validator"]["kind"] == expected
    if expected == "ProjectError":
        assert observation["target_validator"]["code"] == "project_followup_requirements_changed"
