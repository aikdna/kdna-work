"""Live followup approval annotation preserves its existing isolated authority.

Synthetic registered source and real host followup preparation; no provider,
server process or shell execution. The old source mislabels the valid root as
project_workspace_mismatch. Invalid persisted bindings are rejected by the
existing store invariant; abnormal runtime roots keep the workspace refusal.
"""
from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from coworker.project_authority import configure_project_authority
from coworker.projects import ProjectError
from coworker.projects.models import followup_digest
from test_bounded_work_api import _park_current_call, _pending, _pending_task, _quote, _url
from test_project_authority import Executor
from test_project_delivery import prepare, prepared_turn, source_check
from test_project_followups import claim
from test_project_member_conversations import direct_member  # noqa: F401


@pytest.fixture(autouse=True)
def no_shell_execution(monkeypatch):
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)


def _followup(direct_member, kind):
    client, manager, provider, pid, member = direct_member
    service = manager.project_service()
    source = service.dispatch(pid, frm="user", to=member, title="预算原稿")['task']
    project = service.store.get(pid)
    workspace = Path(project.workspace)
    source_sid = f"{pid}#{member}#{source.id}#aaaaaaaaaaaa"
    source = project.task(source.id)
    source.status = "running"
    source.runs.append({"session_id": source_sid, "status": "running"})
    service.store.save(project)
    material = workspace / "budget.md"
    material.write_text("Synthetic original budget", encoding="utf-8")
    report_path = workspace / "source-report.md"
    report_path.write_text("Original host report", encoding="utf-8")
    turn = dict(project_id=pid, member_id=member, source_session_id=source_sid,
                source_turn_id="a" * 32, source_kind="task_attempt", task_id=source.id,
                start_write_step=0, end_write_step=1, terminal_status="completed",
                state="completed", write_recording_failed=False,
                raw_final_text="[预算原稿](artifact:budget.md)", task_report=None)
    writes = dict(ok=True, failure_code="", writes=[dict(session_id=source_sid,
        source_turn_id=turn["source_turn_id"], step=1, tool="write_file", path="budget.md",
        target=str(material), length=material.stat().st_size,
        sha256="sha256:" + hashlib.sha256(material.read_bytes()).hexdigest())])
    report = dict(summary="原稿已保存", detail="Original host report", evidence={},
                  artifact=dict(path=str(report_path), kind="text/markdown",
                                sha256=hashlib.sha256(report_path.read_bytes()).hexdigest()))
    prepared = prepared_turn(turn, prepare(turn, writes, workspace, task_report=report))
    assert service.commit_delivery(turn=prepared, source_check=source_check)["status"] == "registered"
    project = service.store.get(pid)
    source = project.task(source.id)
    assignee = member if kind == "revision" else service.add_member(
        pid, name="真实检查成员", role_id="writer", force_new=True)["agent"].id
    task = service.create_followup(pid, source.id, kind=kind, request_id=f"annotation-{kind}-request",
        source_attempt=source.report["attempt"], source_report_sha256=service.source_report_digest(source.report),
        artifact_ids=list(source.report["artifacts"]), assignee=assignee,
        feedback="保留原稿，补充说明" if kind == "revision" else "")["task"]
    sid, task = claim(service, pid, task)
    root = Path(service.prepare_followup_execution(service.store.get(pid), task, sid))
    engine = manager.get_engine(sid, workspace=str(root), agent="cowork", project_scoped=True)
    configure_project_authority(engine, workspace=root, reviewer=kind == "review",
        read_only_roots=[root / "source", root / "supplemental"],
        writable_roots=[root / ("scratch" if kind == "review" else "work")],
        validator=lambda: service.check_followup_execution(pid, task.id, sid, str(root)))
    writable = root / ("scratch" if kind == "review" else "work")
    sentinel = writable / "__pycache__" / "keep.txt"
    sentinel.parent.mkdir()
    sentinel.write_text("must not delete", encoding="utf-8")
    command = f"rm -rf {writable.name}/__pycache__"
    item = _park_current_call(manager, engine, sid, command)
    assert provider.inputs == []
    return client, manager, engine, sid, item, task, root, sentinel


def _assert_unavailable(client, sid, reason):
    response = client.get(_url(sid))
    assert response.status_code == 200
    state = response.json()
    assert state["reason"] == reason, state
    assert state["available"] is False and state["offer"] is None and state["bounded_work"] is None
    return state


@pytest.mark.parametrize("kind", ["review", "revision"])
def test_live_followup_delete_keeps_once_confirmation_without_false_expiry(direct_member, kind):
    client, manager, engine, sid, item, task, root, sentinel = _followup(direct_member, kind)
    executor, roots = engine.executor, deepcopy(engine.permissions.roots)
    resolver = engine.permissions.project_authority_resolver
    project_bytes = manager.project_service().store.path_for(task.project_id).read_bytes()
    decision = engine.permissions.evaluate("run_shell", item.data["arguments"])
    assert decision.needs_user and not decision.allowed
    _assert_unavailable(client, sid, "pending_action_requires_separate_approval")
    forged = dict(attempt_id=engine.permissions.task_scope, context_id="not-an-offer", prompt_id=item.id)
    assert client.post(_url(sid, "/grant"), json=forged).status_code == 409
    assert engine.executor is executor and engine.permissions.roots == roots
    assert engine.permissions.project_authority_resolver is resolver
    assert getattr(engine, "_bounded_work_install", None) is None and item.state == "pending"
    assert manager.project_service().store.path_for(task.project_id).read_bytes() == project_bytes
    assert sentinel.read_text() == "must not delete"
    # Denying the actual live cleanup remains valid; it consumes no work grant
    # and does not dispatch or resume another attempt while this one is parked.
    result = client.post(f"/v1/inbox/{item.id}/resolve", json={"resolution": "deny"})
    assert result.status_code == 200 and result.json()["ok"]
    assert item.resolution == "deny" and sentinel.read_text() == "must not delete"
    assert direct_member[2].inputs == []
    assert len(manager.project_service().store.get(task.project_id).task(task.id).runs) == 1
    assert root != Path(manager.project_service().store.get(task.project_id).workspace)


def _assert_store_rejects_without_changing_authority(service, project, engine, item, reason):
    # ProjectStore rehydrates a mutated dataclass before any write. These corrupt
    # persisted relationships cannot be valid GET fixtures; never bypass that gate.
    before_bytes = service.store.path_for(project.id).read_bytes()
    before_project = service.store.get(project.id).storage_dict()
    executor, roots = engine.executor, deepcopy(engine.permissions.roots)
    resolver, envelope = engine.permissions.project_authority_resolver, engine.permissions.engine_envelope
    attempt = engine.permissions.task_scope
    with pytest.raises(ProjectError, match=f"^{reason}$"):
        service.store.save(project)
    assert service.store.path_for(project.id).read_bytes() == before_bytes
    assert service.store.get(project.id).storage_dict() == before_project
    assert engine.executor is executor and engine.permissions.roots == roots
    assert engine.permissions.project_authority_resolver is resolver
    assert engine.permissions.engine_envelope is envelope and engine.permissions.task_scope == attempt
    assert item.state == "pending" and getattr(engine, "_bounded_work_install", None) is None


@pytest.mark.parametrize("field", ["purpose", "source_task_id", "review_of", "source_report_sha256",
    "source_sha256", "source_manifest", "supplemental_sha256", "supplemental_manifest", "employee_id"])
def test_incomplete_or_different_host_run_binding_is_not_classified_as_separate(direct_member, field):
    client, manager, engine, sid, item, task, _root, _sentinel = _followup(direct_member, "revision")
    service = manager.project_service(); project = service.store.get(task.project_id)
    run = project.task(task.id).runs[-1]
    if field.endswith("manifest"):
        # Empty supplemental_manifest is the valid original, so use a genuinely
        # different manifest. The first fixture accidentally reassigned [].
        run[field] = [{"path": "other.md", "bytes": 1, "sha256": "d" * 64}]
    else:
        run[field] = "different-host-binding"
    if field == "employee_id":
        # The storage schema permits this string; the live host validator must
        # still reject a different actual resident. This is a real GET control.
        service.store.save(project)
        _assert_unavailable(client, sid, "project_workspace_mismatch")
    else:
        _assert_store_rejects_without_changing_authority(
            service, project, engine, item, "project_followup_attempt_invalid")
    assert item.state == "pending" and getattr(engine, "_bounded_work_install", None) is None
    assert direct_member[2].inputs == []


@pytest.mark.parametrize("mutation", ["source_author", "source_report", "copied_source", "wrong_root", "root_alias"])
def test_abnormal_followup_relation_or_root_keeps_workspace_refusal(direct_member, tmp_path, mutation):
    client, manager, engine, sid, item, task, root, _sentinel = _followup(direct_member, "revision")
    service = manager.project_service(); project = service.store.get(task.project_id)
    if mutation in {"source_author", "source_report"}:
        if mutation == "source_author":
            project.task(task.id).followup["source_author"] = "j-other"
            reason = "project_followup_source_invalid"
        else:
            project.task(task.id).followup["source_report_sha256"] = "f" * 64
            reason = "project_followup_attempt_invalid"
        _assert_store_rejects_without_changing_authority(service, project, engine, item, reason)
        assert direct_member[2].inputs == []
        return
    elif mutation == "copied_source":
        (root / "source" / task.followup["source_manifest"][0]["path"]).write_text("tampered")
    elif mutation == "wrong_root":
        other = tmp_path / "unrelated-root"; other.mkdir()
        engine.permissions.workspace_root = other
    else:
        alias = tmp_path / "root-alias"; alias.symlink_to(root, target_is_directory=True)
        engine.permissions.workspace_root = alias
    _assert_unavailable(client, sid, "project_workspace_mismatch")
    assert item.state == "pending" and getattr(engine, "_bounded_work_install", None) is None


@pytest.mark.parametrize("mutation", ["arguments", "answered", "resolved"])
def test_followup_separate_annotation_requires_the_exact_unanswered_pending_call(direct_member, mutation):
    client, manager, _engine, sid, item, _task, _root, _sentinel = _followup(direct_member, "revision")
    if mutation == "arguments":
        item.data["arguments"] = {"command": "different action"}
    elif mutation == "answered":
        _engine.messages.append({"role": "tool", "tool_call_id": "current-call", "content": "already answered"})
    else:
        manager.inbox.resolve(item.id, "deny")
    _assert_unavailable(client, sid, "no_current_approval")
    assert direct_member[2].inputs == []


@pytest.mark.parametrize("mutation", ["closed", "superseded", "handoff"])
def test_real_closed_followup_cannot_be_allowed_or_denied_as_a_live_cleanup(direct_member, mutation):
    client, manager, _engine, sid, item, task, _root, sentinel = _followup(direct_member, "revision")
    service = manager.project_service(); project = service.store.get(task.project_id)
    stored = project.task(task.id)
    if mutation == "closed":
        stored.status = "interrupted"; stored.runs[-1]["status"] = "interrupted"
    elif mutation == "superseded":
        later = deepcopy(stored.runs[-1]); later["session_id"] = sid[:-12] + "bbbbbbbbbbbb"
        later["input_task_spec"]["attempt"] = later["session_id"]
        later["input_task_spec_sha256"] = followup_digest(later["input_task_spec"])
        stored.runs.append(later)
    else:
        stored.assignee = project.coordinator_agent_id
    service.store.save(project)
    _assert_unavailable(client, sid, "project_task_attempt_mismatch")
    for resolution in ("once", "deny"):
        response = client.post(f"/v1/inbox/{item.id}/resolve", json={"resolution": resolution})
        assert response.status_code == 409 and response.json()["code"] == "project_task_attempt_closed"
    assert item.state == "pending" and sentinel.read_text() == "must not delete"
    assert direct_member[2].inputs == []


def test_followup_status_does_not_initialize_a_missing_service_or_repair_state(direct_member):
    client, manager, _engine, sid, item, task, _root, _sentinel = _followup(direct_member, "revision")
    store = manager.project_service().store
    before = {str(p.relative_to(store.root)): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}
    manager._project_service = None
    _assert_unavailable(client, sid, "project_workspace_mismatch")
    assert manager._project_service is None and item.state == "pending"
    after = {str(p.relative_to(store.root)): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}
    assert after == before and direct_member[2].inputs == []


@pytest.mark.parametrize("surface", ["member", "task"])
def test_normal_project_work_offer_remains_eligible(direct_member, surface):
    result = _pending(direct_member) if surface == "member" else _pending_task(direct_member)
    client, manager, engine, sid, item = result[:5]
    body = _quote(client, sid)
    assert body["prompt_id"] == item.id and body["attempt_id"] == engine.permissions.task_scope
    assert getattr(engine, "_bounded_work_install", None) is None and direct_member[2].inputs == []


def test_normal_project_mismatched_workspace_is_not_mislabeled_as_an_unsupported_action(direct_member, tmp_path):
    client, _manager, engine, sid, item = _pending(direct_member, command="rm material.txt")
    elsewhere = tmp_path / "elsewhere"; elsewhere.mkdir()
    engine.permissions.workspace_root = elsewhere
    _assert_unavailable(client, sid, "project_workspace_mismatch")
    assert item.state == "pending" and getattr(engine, "_bounded_work_install", None) is None
