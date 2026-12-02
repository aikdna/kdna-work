"""Ordinary version-bound queued followups; synthetic bytes and scripted providers.

These controls do not constitute human acceptance, weights, or identity attestation.
"""
import asyncio
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

from coworker.assistant_project_review import assessment
from coworker.projects import ProjectError, ProjectStore
from coworker.projects.delivery import prepare_delivery
from coworker.projects.models import Agent, Assignment, followup_digest
from coworker.providers import AssistantTurn, ToolCall
from test_project_delivery import case, prepare, prepared_turn, source_check
from test_project_task_role_boundary import MemoryProvider, setup_project, close_engines, task_prompt


def source_case(tmp_path):
    service, turn, writes, workspace = case(tmp_path, task=True)
    project = service.store.get(turn["project_id"])
    project.tasks[0].criteria = ["内容有说明"]
    reviewer = "j-reviewer"
    project.agents.append(Agent(id=reviewer, name="Independent checker", project_id=project.id, role="coordinator"))
    project.assignments.append(Assignment(id="assignment-checker", project_id=project.id, agent_id=reviewer,
                                           role_id="coordinator"))
    service.store.save(project)
    report_file = workspace / "host-report.md"
    report_file.write_text("Source report")
    report = {"summary": "source delivered", "detail": "Source report", "evidence": {},
              "artifact": {"path": str(report_file), "kind": "text/markdown",
                           "sha256": hashlib.sha256(report_file.read_bytes()).hexdigest()}}
    source_turn = prepared_turn(turn, prepare(turn, writes, workspace, task_report=report))
    assert service.commit_delivery(turn=source_turn, source_check=source_check)["status"] == "registered"
    project = service.store.get(project.id)
    source = project.task("t-one")
    args = dict(kind="review", request_id="followup-request-one", source_attempt=source.report["attempt"],
                source_report_sha256=service.source_report_digest(source.report),
                artifact_ids=list(source.report["artifacts"]), assignee=reviewer)
    return service, project.id, source.id, args, workspace


def claim(service, pid, task):
    project = service.store.get(pid)
    task = project.task(task.id)
    sid = f"{pid}#{task.assignee}#{task.id}#123456789abc"
    binding = task.followup
    requirements = service.read_followup_requirements(project, task)
    specs, complete = service.read_followup_task_specs(project, task)
    task_spec = dict(project_id=pid, task_id=task.id, attempt=sid, title=task.title, instructions=task.instructions)
    task.status = "running"
    task.runs.append(dict(session_id=sid, status="running", project_member=task.assignee, employee_id="",
                          purpose="review" if binding["kind"] == "review" else "implementation",
                          source_task_id=binding["source_task_id"], review_of=binding["source_attempt"],
                          source_report_sha256=binding["source_report_sha256"],
                          source_sha256=binding["source_sha256"], source_manifest=deepcopy(binding["source_manifest"]),
                          supplemental_sha256=binding["supplemental_sha256"],
                          supplemental_manifest=deepcopy(binding["supplemental_manifest"]),
                          input_task_spec=task_spec, input_task_spec_sha256=followup_digest(task_spec),
                          source_input_task_specs=deepcopy(specs), source_input_task_specs_sha256=followup_digest(specs),
                          source_input_task_specs_complete=complete,
                          source_input_requirements=deepcopy(requirements),
                          source_input_requirements_sha256=followup_digest(requirements)))
    service.store.save(project)
    return sid, service.store.get(pid).task(task.id)


def checked_reply(criterion="内容有说明", evidence_id="read-source"):
    return json.dumps({"verdict": "pass", "checks": [{"criterion": criterion, "method": "inspection",
        "expected": "有说明", "observed": "独立读取有说明", "evidence_ids": [evidence_id]}], "findings": []})


def observed_read(path="source/out.md", *, ok=True):
    return [{"role": "assistant", "tool_calls": [{"id": "read-source", "function": {
        "name": "read_file", "arguments": json.dumps({"path": path})}}]},
        {"role": "tool", "tool_call_id": "read-source", "_display": {"tool_status": "ok" if ok else "error"},
         "content": json.dumps({"content": "actual bytes"})}]


def review_turn(service, pid, task, workspace, sid, result):
    report_file = workspace / "report.md"
    report_file.write_text(result["detail"])
    turn = dict(project_id=pid, member_id=task.assignee, source_session_id=sid, source_turn_id="b" * 32,
                source_kind="task_attempt", task_id=task.id, start_write_step=0, end_write_step=0,
                terminal_status="completed", state="completed", write_recording_failed=False,
                raw_final_text=result["detail"], task_report=None)
    report = dict(summary="review completed", detail=result["detail"], evidence={}, followup_assessment=result,
                  artifact=dict(path=str(report_file), kind="text/markdown",
                                sha256=hashlib.sha256(report_file.read_bytes()).hexdigest()))
    prepared = prepare_delivery(turn=turn, writes={"ok": True, "failure_code": "", "writes": []},
                                workspace=workspace, readable_roots=(workspace,), task_report=report)
    return prepared_turn(turn, prepared)


def test_handoff_uses_source_author_and_create_is_persisted_idempotent_queued(tmp_path):
    service, pid, source_id, args, _ = source_case(tmp_path)
    project = service.store.get(pid)
    project.task(source_id).assignee = args["assignee"]
    service.store.save(project)
    first = service.create_followup(pid, source_id, **args)
    assert not first["idempotent"] and first["task"].status == "queued" and first["task"].runs == []
    reopened = type(service)(ProjectStore(service.store.root))
    repeat = reopened.create_followup(pid, source_id, **args)
    assert repeat["idempotent"] and repeat["task"].id == first["task"].id
    project = reopened.store.get(pid)
    assert len([t for t in project.tasks if t.followup]) == 1
    assert first["task"].followup["source_author"] != args["assignee"]
    assert all(t.id != first["task"].id for t in reopened.startable_tasks(project))
    before = project.storage_dict()
    with pytest.raises(ProjectError, match="request_conflict"):
        reopened.create_followup(pid, source_id, **dict(args, feedback="different feedback"))
    assert reopened.store.get(pid).storage_dict() == before


@pytest.mark.parametrize("mutation", ["digest", "symlink", "other_attempt", "author", "self", "resident_twin"])
def test_bad_source_or_identity_refused_without_task_or_event(tmp_path, mutation):
    service, pid, source_id, args, workspace = source_case(tmp_path)
    project = service.store.get(pid)
    first = project.artifacts[0]
    if mutation == "digest":
        os.chmod(first.path, 0o600); Path(first.path).write_text("changed")
    elif mutation == "symlink":
        original = Path(first.path).with_name("old-snapshot")
        Path(first.path).rename(original); Path(first.path).symlink_to(original)
    elif mutation == "other_attempt":
        args["source_attempt"] += "wrong"
    elif mutation == "author":
        first.produced_by = args["assignee"]; service.store.save(project)
    elif mutation == "self":
        args["assignee"] = project.task(source_id).report["author"]
    elif mutation == "resident_twin":
        author = project.agent(project.task(source_id).report["author"])
        author.resident_ref = "employee-same"
        project.agent(args["assignee"]).resident_ref = "employee-same"
        project.task(source_id).runs[0]["employee_id"] = "employee-same"
        service.store.save(project)
    before = service.store.path_for(pid).read_bytes()
    with pytest.raises(ProjectError):
        service.create_followup(pid, source_id, **args)
    assert service.store.path_for(pid).read_bytes() == before


def test_selected_snapshot_and_explicit_supplemental_freeze_exclude_old_fake_checker(tmp_path):
    service, pid, source_id, args, workspace = source_case(tmp_path)
    (workspace / "material.md").write_text("explicit material")
    (workspace / "old-checker.md").write_text("B wrote this (untrusted historical label)")
    task = service.create_followup(pid, source_id, **dict(args, supplemental_paths=["material.md"]))["task"]
    (workspace / "out.md").write_text("changed working source")
    sid, task = claim(service, pid, task)
    root = Path(service.prepare_followup_execution(service.store.get(pid), task, sid))
    assert (root / "source" / "out.md").read_text() == "first delivery\n"
    assert (root / "supplemental" / "material.md").read_text() == "explicit material"
    assert not (root / "supplemental" / "old-checker.md").exists()
    assert task.followup["source_sha256"] != task.followup["supplemental_sha256"]
    service.check_followup_execution(pid, task.id, sid, str(root))
    (root / "source" / "out.md").write_text("altered frozen source")
    with pytest.raises(ProjectError, match="snapshot_changed"):
        service.check_followup_execution(pid, task.id, sid, str(root))
    before = service.store.path_for(pid).read_bytes()
    (workspace / "material.md").write_text("material changed after confirmation")
    repeat = service.create_followup(pid, source_id, **dict(args, supplemental_paths=["material.md"]))
    assert repeat["idempotent"] and repeat["task"].id == task.id
    assert service.store.path_for(pid).read_bytes() == before


@pytest.mark.parametrize("path", ["../outside.md", ".env", ".followups/secret", "state/token", "alias.md"])
def test_supplemental_boundaries_refuse_without_queued_half_binding(tmp_path, path):
    service, pid, source_id, args, workspace = source_case(tmp_path)
    outside = workspace.parent / "outside.md"; outside.write_text("private outside")
    (workspace / "alias.md").symlink_to(outside)
    before = service.store.path_for(pid).read_bytes()
    with pytest.raises(ProjectError):
        service.create_followup(pid, source_id, **dict(args, supplemental_paths=[path]))
    assert service.store.path_for(pid).read_bytes() == before and outside.read_text() == "private outside"


@pytest.mark.parametrize("mode", ["complete", "empty", "invented", "failed", "supplemental_only"])
def test_assessment_needs_real_successful_reads_and_nonempty_each_check(tmp_path, mode):
    source = tmp_path / "source"; supplemental = tmp_path / "supplemental"
    manifest = [{"path": "out.md", "bytes": 1, "sha256": "a" * 64}]
    reply = json.loads(checked_reply()); messages = observed_read()
    if mode == "empty": reply["checks"][0]["evidence_ids"] = []
    elif mode == "invented": reply["checks"][0]["evidence_ids"] = ["never-called"]
    elif mode == "failed": messages = observed_read(ok=False)
    elif mode == "supplemental_only": messages = observed_read("supplemental/material.md")
    result = assessment(json.dumps(reply), messages, source=source, manifest=manifest,
                        criteria=["内容有说明"], require_evidence=True, supplemental_source=supplemental,
                        supplemental_manifest=[dict(path="material.md", bytes=1, sha256="b" * 64)])
    assert result["accepted"] is False and result["machine_verified"] is False
    assert result["evidence_linked"] is (mode == "complete")
    assert result["verdict"] == ("assessment_recorded" if mode == "complete" else "unverified")
    if mode == "supplemental_only":
        assert result["supplemental_reads"] == [dict(path="material.md", bytes=1, sha256="b" * 64, tool_call_id="read-source")]


def test_production_commit_and_index_crash_recovery_record_one_bound_review(tmp_path, monkeypatch):
    service, pid, source_id, args, _ = source_case(tmp_path)
    original = deepcopy(service.store.get(pid).task(source_id).report)
    old_artifacts = {a.id: Path(a.path).read_bytes() for a in service.store.get(pid).artifacts}
    task = service.create_followup(pid, source_id, **args)["task"]
    sid, task = claim(service, pid, task)
    workspace = Path(service.prepare_followup_execution(service.store.get(pid), task, sid))
    result = assessment(checked_reply(), observed_read(), source=workspace / "source",
                        manifest=task.followup["source_manifest"], criteria=task.criteria, require_evidence=True)
    turn = review_turn(service, pid, task, workspace, sid, result)
    real_index = service.store._rewrite_index
    monkeypatch.setattr(service.store, "_rewrite_index", lambda: (_ for _ in ()).throw(OSError("index checkpoint failure")))
    committed = service.commit_delivery(turn=turn, source_check=source_check)
    assert committed["status"] == "registered" and committed["audit_status"] == "incomplete"
    project = ProjectStore(service.store.root).get(pid)
    assert project.task(task.id).runs[-1]["review"]["reviewer_session"] == sid
    assert project.task(source_id).review["review_task_id"] == task.id
    assert project.task(source_id).status == "reported" and project.task(source_id).report == original
    monkeypatch.setattr(service.store, "_rewrite_index", real_index)
    before = deepcopy(project.storage_dict())
    assert service.commit_delivery(turn=turn, source_check=source_check)["status"] == "registered"
    assert service.store.get(pid).storage_dict() == before
    assert len([m for m in project.messages if m.refs.get("review_task_id") == task.id and m.kind == "review"]) == 1
    assert service.reviews(pid)["count"] == 1
    assert all(Path(a.path).read_bytes() == old_artifacts[a.id] for a in project.artifacts if a.id in old_artifacts)


def test_preexisting_delivery_without_assessment_is_repaired_without_reexecution(tmp_path):
    service, pid, source_id, args, _ = source_case(tmp_path)
    task = service.create_followup(pid, source_id, **args)["task"]
    sid, task = claim(service, pid, task)
    workspace = Path(service.prepare_followup_execution(service.store.get(pid), task, sid))
    result = assessment(checked_reply(), observed_read(), source=workspace / "source",
                        manifest=task.followup["source_manifest"], criteria=task.criteria, require_evidence=True)
    turn = review_turn(service, pid, task, workspace, sid, result)
    assert service.commit_delivery(turn=turn, source_check=source_check)["status"] == "registered"
    project = service.store.get(pid)
    project.task(task.id).runs[-1].pop("review")
    project.task(task.id).review = {}; project.task(source_id).review = {}
    project.messages = [m for m in project.messages if not (m.kind == "review" and m.refs.get("review_task_id") == task.id)]
    service.store.save(project)
    assert service.commit_delivery(turn=turn, source_check=source_check)["status"] == "registered"
    project = service.store.get(pid)
    assert project.task(task.id).runs[-1]["review"]["accepted"] is False
    before = project.storage_dict()
    assert service.commit_delivery(turn=turn, source_check=source_check)["status"] == "registered"
    assert service.store.get(pid).storage_dict() == before
    # A later attempt does not make retrying the earlier fully committed turn
    # replay its report or assessment into the latest run.
    project = service.store.get(pid)
    old_run = deepcopy(project.task(task.id).runs[-1])
    later = deepcopy(old_run)
    later.pop("review")
    later.update(session_id=sid[:-12] + "abcdef123456", status="running")
    later["input_task_spec"]["attempt"] = later["session_id"]
    later["input_task_spec_sha256"] = followup_digest(later["input_task_spec"])
    project.task(task.id).status = "running"
    project.task(task.id).runs.append(later)
    service.store.save(project)
    before = service.store.get(pid).storage_dict()
    assert service.commit_delivery(turn=turn, source_check=source_check)["status"] == "registered"
    assert service.store.get(pid).storage_dict() == before


def test_revision_separate_task_preserves_every_old_record_and_snapshot(tmp_path):
    service, pid, source_id, args, _ = source_case(tmp_path)
    old = service.store.get(pid); source_before = deepcopy(old.task(source_id).to_dict())
    snapshots = {a.id: Path(a.path).read_bytes() for a in old.artifacts}
    task = service.create_followup(pid, source_id, **dict(args, kind="revision", feedback="补齐说明，保留全部原信息"))["task"]
    sid, task = claim(service, pid, task)
    root = Path(service.prepare_followup_execution(service.store.get(pid), task, sid))
    (root / "work" / "out.md").write_text("New complete delivery, preserved original information")
    assert (root / "source" / "out.md").read_text() == "first delivery\n"
    service.report(pid, task.id, agent_id=task.assignee, summary="revised", detail="new complete report",
                   artifacts=[dict(path=str(root / "work" / "out.md"), kind="text/markdown")])
    fresh = service.store.get(pid)
    assert fresh.task(source_id).to_dict() == source_before
    assert fresh.task(task.id).report["author"] == task.assignee and fresh.task(task.id).report["attempt"] == sid
    assert all(Path(a.path).read_bytes() == snapshots[a.id] for a in fresh.artifacts if a.id in snapshots)


def test_source_changes_leave_old_assessment_in_its_run_stale(tmp_path):
    service, pid, source_id, args, _ = source_case(tmp_path)
    task = service.create_followup(pid, source_id, **args)["task"]
    sid, task = claim(service, pid, task)
    workspace = Path(service.prepare_followup_execution(service.store.get(pid), task, sid))
    result = assessment(checked_reply(), observed_read(), source=workspace / "source",
                        manifest=task.followup["source_manifest"], criteria=task.criteria, require_evidence=True)
    turn = review_turn(service, pid, task, workspace, sid, result)
    assert service.commit_delivery(turn=turn, source_check=source_check)["status"] == "registered"
    source = service.store.get(pid).task(source_id)
    service.report(pid, source_id, agent_id=source.assignee, summary="new source report", detail="new version")
    project = service.store.get(pid)
    assert project.task(task.id).runs[-1]["review"]["stale"] is True
    assert project.task(source_id).review["stale"] is True
    assert service.reviews(pid)["reviews"][0]["stale"] is True
    assert project.task(task.id).runs[-1]["review"]["source_report_sha256"] == args["source_report_sha256"]


def test_runtime_real_delivery_turn_closes_review_and_never_creates_on_its_own(tmp_path, monkeypatch):
    from test_project_authority import Executor
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)
    provider = MemoryProvider([
        AssistantTurn(tool_calls=[ToolCall("author-write", "write_file", {"path": "budget.md", "content": "Budget actual source"})]),
        AssistantTurn(text="[Budget](artifact:budget.md)", finish_reason="stop"),
    ])
    manager, pid, aid, bid, _ = setup_project(tmp_path, monkeypatch, provider)
    try:
        assert asyncio.run(manager.run_project_task(pid, aid))["ok"]
        service = manager.project_service(); project = service.store.get(pid); source = project.task(aid)
        old_source = deepcopy(source.to_dict())
        body = dict(kind="review", request_id="user-review-one", source_attempt=source.report["attempt"],
                    source_report_sha256=service.source_report_digest(source.report), artifact_ids=source.report["artifacts"],
                    assignee=project.task(bid).assignee)
        task = service.create_followup(pid, aid, **body)["task"]
        calls = len(provider.requests)
        assert service.create_followup(pid, aid, **body)["idempotent"] and len(provider.requests) == calls
        assert not asyncio.run(manager.run_project_task(pid, task.id, chain=True))["ok"]
        provider.turns.extend([
            AssistantTurn(tool_calls=[ToolCall("read-source", "read_file", {"path": "source/budget.md"})]),
            AssistantTurn(text=json.dumps({"verdict":"pass", "checks":[{"criterion":c,"method":"inspection",
                "expected":"材料明确","observed":"已实读","evidence_ids":["read-source"]} for c in task.criteria],
                "findings":[]}), finish_reason="stop"),
        ])
        outcome = asyncio.run(manager.run_project_task(pid, task.id))
        assert outcome["ok"] and outcome["delivery"]["status"] == "registered", outcome
        fresh = service.store.get(pid); review = fresh.task(task.id).runs[-1]["review"]
        assert review["reviewer_session"] == outcome["session_id"] and review["evidence_linked"]
        assert not review["accepted"] and fresh.task(bid).runs == []
        assert fresh.task(aid).report == old_source["report"] and fresh.task(aid).runs == old_source["runs"]
        prompt = task_prompt(provider.requests[0])
        assert "正文署名" in prompt and "未登记来源的文件只能称已有资料" in prompt
        assert '"attempts": 0' in prompt and '"report_author": ""' in prompt
    finally:
        close_engines(manager)


def _revision_attempt(tmp_path, monkeypatch):
    from test_project_authority import Executor

    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)
    provider = MemoryProvider([
        AssistantTurn(tool_calls=[ToolCall("author-write", "write_file", {
            "path": "reading-brief.md", "content": "Original briefing\n"})]),
        AssistantTurn(text="[原稿](artifact:reading-brief.md)", finish_reason="stop"),
    ])
    manager, pid, aid, _, _ = setup_project(tmp_path, monkeypatch, provider)
    assert asyncio.run(manager.run_project_task(pid, aid))["ok"]
    service = manager.project_service()
    project = service.store.get(pid)
    source = project.task(aid)
    original = next(a for a in project.artifacts if Path(a.source_path).name == "reading-brief.md")
    revision = service.create_followup(pid, aid, kind="revision", request_id="revise-frozen-brief",
        feedback="另存新版，保留原稿", source_attempt=source.report["attempt"],
        source_report_sha256=service.source_report_digest(source.report), artifact_ids=[original.id],
        assignee=source.assignee)["task"]
    return manager, provider, service, project, source, original, revision


@pytest.mark.parametrize("scenario", ["new_with_work_copy", "new_with_readonly_source", "in_place",
    "reference_only", "reference_only_with_unlinked_write", "reference_only_without_source_proof",
    "reference_only_without_ledger", "changed_unrecorded", "same_basename", "alias"])
def test_revision_registration_requires_a_real_output_and_exact_prior_link(tmp_path, monkeypatch, scenario):
    manager, provider, service, project, source, original, task = _revision_attempt(tmp_path, monkeypatch)
    try:
        prior_link = "source/reading-brief.md" if scenario == "new_with_readonly_source" else "work/reading-brief.md"
        updated = "work/reading-brief.md" if scenario == "in_place" else "work/reading-brief-v2.md"
        only_references = scenario.startswith("reference_only")
        if scenario == "in_place":
            provider.turns.append(AssistantTurn(tool_calls=[ToolCall("read-original", "read_file", {"path": prior_link})]))
        if not only_references or scenario == "reference_only_with_unlinked_write":
            provider.turns.append(AssistantTurn(tool_calls=[ToolCall("revise-write", "write_file", {
                "path": updated, "content": "Updated briefing\n"})]))
        if scenario == "reference_only_without_source_proof":
            monkeypatch.setattr(manager, "_revision_delivery_input_manifest", lambda *_args: ())
        if scenario == "reference_only_without_ledger":
            from coworker.provenance import ProvenanceLedger

            monkeypatch.setattr(ProvenanceLedger, "durable_writes_for_turn", lambda *_args, **_kwargs: {
                "ok": False, "failure_code": "provenance_unavailable", "writes": [],
            })
        if scenario in {"changed_unrecorded", "same_basename", "alias"}:
            prior_link = {"changed_unrecorded": prior_link, "same_basename": "work/unbound/reading-brief.md",
                          "alias": "work/unbound/reading-brief.md"}[scenario]
            broadcast = manager.broadcast_session

            async def seed_unrecorded_file(sid, message):
                await broadcast(sid, message)
                if message.get("type") != "turn_end" or message.get("data", {}).get("status") != "completed":
                    return
                root = Path(manager.session_store.load(sid).workspace)
                entry = root / prior_link
                entry.parent.mkdir(exist_ok=True)
                if scenario == "alias":
                    entry.symlink_to(root / "work/reading-brief.md")
                else:
                    entry.write_text("Externally changed\n" if scenario == "changed_unrecorded" else "Original briefing\n")

            monkeypatch.setattr(manager, "broadcast_session", seed_unrecorded_file)
        links = f"[引用的版本](artifact:{prior_link})"
        if not only_references and updated != prior_link:
            links = f"[新版](artifact:{updated})\n\n{links}"
        if scenario == "alias":
            links = f"[原稿](artifact:work/reading-brief.md)\n\n{links}"
        provider.turns.append(AssistantTurn(text=links, finish_reason="stop"))

        result = asyncio.run(manager.run_project_task(project.id, task.id))
        stored = service.store.get(project.id)
        assert stored.task(source.id).report == source.report and Path(original.path).read_bytes() == b"Original briefing\n"
        sid = result["session_id"]
        turn, = [row["_project_delivery"] for row in manager.get_engine(sid).messages if "_project_delivery" in row]
        if scenario in {"new_with_work_copy", "new_with_readonly_source", "in_place"}:
            assert result["ok"] and result["delivery"]["status"] == "registered", result
            assert stored.task(task.id).status == "reported"
            writes = [row for row in turn["prepared_files"] if row["evidence_kind"] == "engine_write"]
            assert len(writes) == 1 and writes[0]["source_path"].endswith("/" + updated)
            assert Path(writes[0]["path"]).read_bytes() == b"Updated briefing\n"
            assert len(stored.task(task.id).report["artifacts"]) == 2  # work output and host execution report
        else:
            assert not result["ok"] and result["recovery_required"]
            assert stored.task(task.id).status == "interrupted" and not stored.task(task.id).report
            if scenario == "reference_only":
                assert turn["failure_code"] == "delivery_revision_output_required"
                assert stored.task(task.id).runs[-1]["reason"] == "delivery_revision_output_required"
                assert result["code"] == "delivery_revision_output_required"
                assert result["error"] == "这次只引用了原稿。保存修改后的文件后，再作为成果交付。"
                detail = manager.project_detail(project.id)
                revision_row = next(row for row in detail["project"]["tasks"] if row["id"] == task.id)
                assert revision_row["runs"][-1]["reason"] == result["code"]
            else:
                expected = ("delivery_write_evidence_unavailable" if scenario == "reference_only_without_ledger"
                            else "delivery_write_evidence_missing")
                assert turn["failure_code"] == expected
                assert stored.task(task.id).runs[-1]["reason"] == "project_delivery_registration_failed"
                assert result["error"] == "project_delivery_registration_failed"
            assert not turn["prepared_files"]
            assert not [a for a in stored.artifacts if a.task_id == task.id]
    finally:
        close_engines(manager)


@pytest.mark.parametrize("remove_author_artifact", [False, True])
def test_saved_revision_can_retry_registration_without_reexecuting(tmp_path, monkeypatch, remove_author_artifact):
    from coworker.projects import delivery
    from coworker.server import SessionManager

    manager, provider, service, project, source, original, task = _revision_attempt(tmp_path, monkeypatch)
    original_prepare = delivery.prepare_delivery

    def legacy_prepare(**kwargs):
        kwargs.pop("revision_input_manifest", None)
        return original_prepare(**kwargs)

    try:
        provider.turns.extend([
            AssistantTurn(tool_calls=[ToolCall("revise-write", "write_file", {
                "path": "work/reading-brief-v2.md", "content": "Updated briefing\n"})]),
            AssistantTurn(text="[新版](artifact:work/reading-brief-v2.md) [原稿](artifact:work/reading-brief.md)",
                          finish_reason="stop"),
        ])
        with monkeypatch.context() as patch:
            patch.setattr(delivery, "prepare_delivery", legacy_prepare)
            failed = asyncio.run(manager.run_project_task(project.id, task.id))
        assert not failed["ok"] and failed["recovery_required"]
        sid = failed["session_id"]
        saved, = [row["_project_delivery"] for row in manager.session_store.load(sid).messages
                  if "_project_delivery" in row]
        assert saved["terminal_status"] == "completed" and saved["state"] == "registration_failed"
        assert saved["task_report"] and not saved["prepared_files"]
        failed_project = service.store.get(project.id)
        if remove_author_artifact:
            failed_project.artifacts = [a for a in failed_project.artifacts if a.id != original.id]
            service.store.save(failed_project)
        calls = len(provider.requests)
        restarted = SessionManager(data_dir=manager.data_dir, provider=provider)
        try:
            def forbidden_completion(**_):
                pytest.fail("retry registration invoked the provider")

            monkeypatch.setattr(provider, "complete", forbidden_completion)
            monkeypatch.setattr(restarted, "_maybe_autotitle", lambda *_: pytest.fail("delivery recovery scheduled a title"))
            result = asyncio.run(restarted.retry_project_delivery(sid, saved["source_turn_id"]))
            stored = service.store.get(project.id)
            assert len(provider.requests) == calls and stored.task(source.id).report == source.report
            if remove_author_artifact:
                assert result["status"] == "registration_failed" and result["failure_code"] == "delivery_write_evidence_missing"
                assert stored.task(task.id).status == "interrupted" and not stored.task(task.id).report
            else:
                assert result["status"] == "registered" and len(result["artifact_ids"]) == 2, result
                attempt, = stored.task(task.id).runs
                assert attempt["session_id"] == sid and attempt["status"] == "reported"
                assert stored.task(task.id).report["attempt"] == sid
                outputs = [a for a in stored.artifacts if a.id in result["artifact_ids"]]
                assert sum(Path(a.source_path).name == "reading-brief-v2.md" for a in outputs) == 1
                assert all(Path(a.source_path).name != "reading-brief.md" for a in outputs)
        finally:
            close_engines(restarted)
    finally:
        close_engines(manager)


@pytest.mark.skipif(sys.platform != "darwin", reason="actual macOS kernel sandbox control")
def test_kernel_refuses_source_and_symlink_outside_writes(tmp_path):
    from coworker.tools.project_executor import ProjectExecutor
    workspace = tmp_path / "bounded"; source = workspace / "source"; scratch = workspace / "scratch"
    source.mkdir(parents=True); scratch.mkdir()
    sentinel = tmp_path / "sentinel.md"; sentinel.write_text("outside intact")
    (source / "target.md").write_text("source intact")
    (scratch / "escape").symlink_to(sentinel)
    executor = ProjectExecutor(workspace, writable_roots=[scratch], validator=lambda: None)
    try:
        for command in ["printf changed > source/target.md", "printf changed > scratch/escape"]:
            result = executor.run(command)
            assert result.get("exit_code", result.get("returncode")) != 0
        assert sentinel.read_text() == "outside intact" and (source / "target.md").read_text() == "source intact"
    finally:
        executor.close()


def test_http_user_channel_rejects_forged_host_fields_and_create_never_gets_engine(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from coworker.server import create_app
    provider = MemoryProvider([AssistantTurn(text="Source report", finish_reason="stop")])
    manager, pid, aid, bid, _ = setup_project(tmp_path, monkeypatch, provider)
    try:
        assert asyncio.run(manager.run_project_task(pid, aid))["ok"]
        source = manager.project_service().store.get(pid).task(aid)
        body = dict(kind="review", request_id="authenticated-create-one", source_attempt=source.report["attempt"],
                    source_report_sha256=manager.project_service().source_report_digest(source.report),
                    artifact_ids=source.report["artifacts"], assignee=manager.project_service().store.get(pid).task(bid).assignee)
        monkeypatch.setenv("COWORKER_API_TOKEN", "fixture-user-token")
        client = TestClient(create_app(manager))
        endpoint = f"/v1/projects/{pid}/tasks/{aid}/followups"
        monkeypatch.setattr(manager, "get_engine", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("create invoked engine")))
        assert client.post(endpoint, json=body).status_code == 401
        headers = {"x-kdna-work-token": "fixture-user-token"}
        before = manager.project_service().store.path_for(pid).read_bytes()
        for forged in ({"source_author":"j-forged"}, {"source_manifest":[]}, {"created_by":"user"}, {"accepted":True}, {"kind":{}}, {"source_attempt":None}):
            assert not client.post(endpoint, json=dict(body, **forged), headers=headers).json()["ok"]
        assert manager.project_service().store.path_for(pid).read_bytes() == before
        first = client.post(endpoint, json=body, headers=headers).json()
        second = client.post(endpoint, json=body, headers=headers).json()
        assert first["ok"] and second["ok"] and second["idempotent"]
        assert first["task"]["id"] == second["task"]["id"] and first["task"]["runs"] == []
        assert len(provider.requests) == 1
    finally:
        close_engines(manager)


def test_http_binds_registered_delivery_to_the_original_manual_review_task(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from coworker.server import create_app
    from test_project_authority import Executor

    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)
    provider = MemoryProvider([
        AssistantTurn(tool_calls=[ToolCall("write-draft", "write_file", {
            "path": "reading-brief.md", "content": "Actual brief: Friday, 4pm."})]),
        AssistantTurn(text="[原稿](artifact:reading-brief.md)", finish_reason="stop"),
    ])
    manager, pid, author_id, review_id, _ = setup_project(tmp_path, monkeypatch, provider)
    service = manager.project_service()
    monkeypatch.setenv("COWORKER_API_TOKEN", "fixture-user-token")
    headers = {"x-kdna-work-token": "fixture-user-token"}
    try:
        with TestClient(create_app(manager)) as client:
            project = service.store.get(pid)
            original_review = project.task(review_id)
            assert all(project.agent(task.assignee).kind == "specialist" for task in project.tasks)
            delivery = client.post(f"/v1/projects/{pid}/tasks/{author_id}/run", json={}, headers=headers).json()
            assert delivery["ok"] and delivery["delivery"]["status"] == "registered", delivery
            source = service.store.get(pid).task(author_id)
            snapshot = service.store.get(pid).artifacts
            receipt = client.get(f"/v1/projects/{pid}", headers=headers).json()
            author_row, review_row = receipt["project"]["tasks"]
            assert review_row["id"] == review_id and review_row["can_edit_contract"] is True
            artifact = next(item for item in snapshot if Path(item.source_path).name == "reading-brief.md")
            body = dict(kind="review", request_id="planned-check-once", target_plan_task_id=review_id,
                        source_attempt=author_row["source_attempt"], source_report_sha256=author_row["source_report_sha256"],
                        artifact_ids=[artifact.id], assignee=review_row["assignee"])
            endpoint = f"/v1/projects/{pid}/tasks/{author_id}/followups"
            assert client.post(endpoint, json=body).status_code == 401
            calls = len(provider.requests)
            result = client.post(endpoint, json=body, headers=headers).json()
            assert result["ok"], result
            assert result["task"]["id"] == review_id and result["task"]["runs"] == []
            assert result["task"]["status"] == "queued" and len(provider.requests) == calls
            bound = service.store.get(pid)
            assert [row.id for row in bound.tasks] == [author_id, review_id]
            assert bound.task(review_id).instructions == original_review.instructions
            assert bound.task(review_id).criteria == original_review.criteria
            assert bound.task(review_id).created_by == original_review.created_by
            assert bound.task(review_id).followup["source_attempt"] == delivery["session_id"]
            assert not client.post(f"/v1/projects/{pid}/tasks/{review_id}/run", json={"chain": True}, headers=headers).json()["ok"]
            provider.turns.extend([
                AssistantTurn(tool_calls=[ToolCall("read-source", "read_file", {"path": "source/reading-brief.md"})]),
                AssistantTurn(text=checked_reply(original_review.criteria[0]), finish_reason="stop"),
            ])
            checked = client.post(f"/v1/projects/{pid}/tasks/{review_id}/run", json={}, headers=headers).json()
            assert checked["ok"] and checked["delivery"]["status"] == "registered", checked
            stored = service.store.get(pid)
            task = stored.task(review_id)
            assert len(task.runs) == 1 and task.runs[0]["session_id"] == checked["session_id"]
            assert task.runs[0]["review_of"] == delivery["session_id"]
            assert task.runs[0]["review"]["evidence_linked"] and not task.runs[0]["review"]["accepted"]
            assert stored.task(author_id).review["review_task_id"] == review_id
            assert stored.task(author_id).report == source.report and stored.task(author_id).runs == source.runs
            assert [row.id for row in stored.tasks] == [author_id, review_id]
            replay = client.post(endpoint, json=body, headers=headers).json()
            assert replay["ok"] and replay["idempotent"] and replay["task"]["id"] == review_id
            assert len(replay["task"]["runs"]) == 1
    finally:
        close_engines(manager)


@pytest.mark.parametrize("change", ["different_project", "same_source", "handoff", "started", "author", "locked", "revision"])
def test_bind_refuses_stale_or_unavailable_plan_without_changing_project(tmp_path, change):
    service, pid, source_id, args, workspace = source_case(tmp_path)
    target = service.dispatch(pid, frm="user", to=args["assignee"], title="原计划复核")["task"]
    project = service.store.get(pid)
    author_id = project.task(source_id).report["author"]
    if change == "different_project":
        other = service.start_project("Other project", workspace=str(workspace))
        target = service.dispatch(other.id, frm="user", to=other.coordinator_agent_id, title=target.title)["task"]
    elif change == "handoff":
        service.handoff_task(pid, target.id, to=author_id, decided_by="user")
    elif change == "started":
        row = project.task(target.id)
        row.runs.append({"session_id": f"{pid}#{target.assignee}#{target.id}#earlier", "status": "interrupted"})
        service.store.save(project)
    elif change == "author":
        service.handoff_task(pid, target.id, to=author_id, decided_by="user")
        args["assignee"] = author_id
    elif change == "revision":
        args.update(kind="revision", feedback="补充说明")
    args["target_plan_task_id"] = source_id if change == "same_source" else target.id
    before = service.store.path_for(pid).read_bytes()
    if change == "locked":
        with service.store.task_run_lock(pid, target.id):
            with pytest.raises(ProjectError, match="项目已有执行者"):
                service.create_followup(pid, source_id, **args)
    else:
        with pytest.raises(ProjectError):
            service.create_followup(pid, source_id, **args)
    assert service.store.path_for(pid).read_bytes() == before


def test_binding_preserves_task_instructions_and_prevents_replacement_or_id_reuse(tmp_path):
    service, pid, source_id, args, _ = source_case(tmp_path)
    task = service.dispatch(pid, frm="user", to=args["assignee"], title="原计划复核",
                            instructions="保留原稿与核对记录。", criteria=["证据可查"])["task"]
    other = service.dispatch(pid, frm="user", to=args["assignee"], title="另一项工作")["task"]
    args.update(target_plan_task_id=task.id, feedback="核对报名名单。")
    bound = service.create_followup(pid, source_id, **args)["task"]
    assert bound.id == task.id and bound.followup["target_plan_task_id"] == task.id
    assert bound.criteria == task.criteria
    assert bound.instructions == task.instructions + "\n\n本次版本检查要求：\n核对报名名单。"
    before = service.store.path_for(pid).read_bytes()
    with pytest.raises(ProjectError, match="project_followup_request_conflict"):
        service.create_followup(pid, source_id, **dict(args, target_plan_task_id=other.id))
    with pytest.raises(ProjectError, match="project_followup_target_changed"):
        service.create_followup(pid, source_id, **dict(args, request_id="new-request-id"))
    assert service.store.path_for(pid).read_bytes() == before


def test_protected_project_and_source_cas_rejections_leave_bytes_unchanged(tmp_path, monkeypatch):
    service, pid, source_id, args, _ = source_case(tmp_path)
    before = service.store.path_for(pid).read_bytes()
    original_protected = service.store.protected
    monkeypatch.setattr(service.store, "protected", lambda _: True)
    with pytest.raises(ProjectError, match="assistant_denied"):
        service.create_followup(pid, source_id, **args)
    assert service.store.path_for(pid).read_bytes() == before
    monkeypatch.setattr(service.store, "protected", original_protected)
    with pytest.raises(ProjectError, match="source_changed"):
        service.create_followup(pid, source_id, **dict(args, source_report_sha256="0" * 64))
    assert service.store.path_for(pid).read_bytes() == before


@pytest.mark.parametrize("change", ["edit", "delete", "handoff", "archive"])
def test_same_request_returns_persisted_task_after_mutable_inputs_or_member_change(tmp_path, change):
    service, pid, source_id, args, workspace = source_case(tmp_path)
    (workspace / "material.md").write_text("original selected input")
    body = dict(args, supplemental_paths=["material.md"])
    created = service.create_followup(pid, source_id, **body)["task"]
    if change == "edit":
        (workspace / "material.md").write_text("edited original material")
    elif change == "delete":
        (workspace / "material.md").unlink()
    elif change == "handoff":
        service.handoff_task(pid, created.id, to=created.followup["source_author"], decided_by="user")
    else:
        service.archive_member(pid, args["assignee"])
    before = service.store.path_for(pid).read_bytes()
    result = service.create_followup(pid, source_id, **body)
    assert result["idempotent"] and result["task"].id == created.id
    assert result["task"].to_dict() == service.store.get(pid).task(created.id).to_dict()
    assert service.store.path_for(pid).read_bytes() == before
    with pytest.raises(ProjectError, match="request_conflict"):
        service.create_followup(pid, source_id, **dict(body, feedback="different canonical request"))
    assert service.store.path_for(pid).read_bytes() == before


def test_failed_material_race_can_retry_same_uncommitted_request_without_half_queue(tmp_path, monkeypatch):
    from coworker import assistant_project_review as inputs
    service, pid, source_id, args, workspace = source_case(tmp_path)
    material = workspace / "materials" / "material.md"
    material.parent.mkdir(); material.write_text("old material")
    body = dict(args, supplemental_paths=["materials/material.md"])
    before = service.store.path_for(pid).read_bytes()
    copy = inputs.copy_inputs
    def race(root, destination, manifest):
        copy(root, destination, manifest)
        material.write_text("corrected material after copy")
    monkeypatch.setattr(inputs, "copy_inputs", race)
    with pytest.raises(ProjectError, match="supplemental_changed"):
        service.create_followup(pid, source_id, **body)
    assert service.store.path_for(pid).read_bytes() == before
    assert not service._supplemental_root(pid, args["request_id"]).exists()
    assert material.read_text() == "corrected material after copy"
    monkeypatch.setattr(inputs, "copy_inputs", copy)
    result = service.create_followup(pid, source_id, **body)
    assert not result["idempotent"] and result["task"].status == "queued"
    assert len([t for t in service.store.get(pid).tasks if t.followup]) == 1
    assert (service._supplemental_root(pid, args["request_id"]) / "materials/material.md").read_bytes() == material.read_bytes()
    repeat = service.create_followup(pid, source_id, **body)
    assert repeat["idempotent"] and repeat["task"].id == result["task"].id


def test_uncommitted_freeze_crash_residue_is_replaced_only_in_host_subtree_and_links_refused(tmp_path):
    service, pid, source_id, args, workspace = source_case(tmp_path)
    material = workspace / "material.md"; material.write_text("confirmed latest material")
    residue = service._followup_directory(pid, args["request_id"], "supplemental")
    (residue / "material.md").write_text("unfinished old freeze")
    result = service.create_followup(pid, source_id, **dict(args, supplemental_paths=["material.md"]))
    assert (residue / "material.md").read_text() == "confirmed latest material"
    assert material.read_text() == "confirmed latest material"
    # Cleanup is not allowed to follow a host-tree link into user materials.
    other_request = dict(args, request_id="followup-request-linked", supplemental_paths=["material.md"])
    linked = service._followup_directory(pid, other_request["request_id"], "supplemental")
    (linked / "outside-link").symlink_to(material)
    before = service.store.path_for(pid).read_bytes()
    with pytest.raises(ProjectError, match="cleanup_refused"):
        service.create_followup(pid, source_id, **other_request)
    assert service.store.path_for(pid).read_bytes() == before and material.read_text() == "confirmed latest material"
    assert result["task"].followup["request_id"] == args["request_id"]


def test_real_registered_review_replays_after_followup_task_handoff_with_original_run_identity(tmp_path, monkeypatch):
    from test_project_authority import Executor
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)
    provider = MemoryProvider([
        AssistantTurn(tool_calls=[ToolCall("write", "write_file", {"path":"budget.md", "content":"source budget"})]),
        AssistantTurn(text="[Budget](artifact:budget.md)", finish_reason="stop"),
    ])
    manager, pid, aid, bid, _ = setup_project(tmp_path, monkeypatch, provider)
    try:
        assert asyncio.run(manager.run_project_task(pid, aid))["ok"]
        service = manager.project_service(); project = service.store.get(pid); source = project.task(aid)
        body = dict(kind="review", request_id="handoff-review-request", source_attempt=source.report["attempt"],
                    source_report_sha256=service.source_report_digest(source.report), artifact_ids=source.report["artifacts"],
                    assignee=project.task(bid).assignee)
        task = service.create_followup(pid, aid, **body)["task"]
        provider.turns.extend([
            AssistantTurn(tool_calls=[ToolCall("read-source", "read_file", {"path":"source/budget.md"})]),
            AssistantTurn(text=json.dumps({"verdict":"pass", "checks":[{"criterion":c,"method":"inspection",
                "expected":"read","observed":"read actual source","evidence_ids":["read-source"]} for c in task.criteria],
                "findings":[]}), finish_reason="stop"),
        ])
        outcome = asyncio.run(manager.run_project_task(pid, task.id)); assert outcome["ok"], outcome
        engine = manager._engines[outcome["session_id"]]
        turns = [m["_project_delivery"] for m in engine.messages if isinstance(m.get("_project_delivery"), dict)]
        assert len(turns) == 1
        turn = deepcopy(turns[0]); calls = len(provider.requests)
        service.handoff_task(pid, task.id, to=source.report["author"], decided_by="user")
        before = service.store.get(pid).storage_dict()
        replay = service.commit_delivery(turn=turn, source_check=manager._check_project_delivery_source)
        assert replay["status"] == "registered", replay
        assert service.store.get(pid).storage_dict() == before and len(provider.requests) == calls
        old = service.store.get(pid).task(task.id).runs[-1]
        assert old["project_member"] == body["assignee"] and old["review"]["reviewer"] == body["assignee"]
        assert old["review"]["accepted"] is False
        # Crash repair may add the missing assessment for the same registered
        # latest reported attempt after handoff, never rewrite its report/author.
        project = service.store.get(pid); report_before = deepcopy(project.task(task.id).report)
        project.task(task.id).runs[-1].pop("review"); project.task(task.id).review = {}; project.task(aid).review = {}
        project.messages = [m for m in project.messages if not (m.kind == "review" and m.refs.get("review_task_id") == task.id)]
        service.store.save(project)
        assert service.commit_delivery(turn=turn, source_check=manager._check_project_delivery_source)["status"] == "registered"
        repaired = service.store.get(pid)
        assert repaired.task(task.id).report == report_before
        assert repaired.task(task.id).runs[-1]["review"]["reviewer"] == body["assignee"]
        assert len(provider.requests) == calls
        # An unregistered replacement delivery cannot use this historical exception.
        forged = deepcopy(turn); forged["source_turn_id"] = "f" * 32
        before = repaired.storage_dict()
        assert service.commit_delivery(turn=forged, source_check=manager._check_project_delivery_source)["status"] == "registration_failed"
        assert service.store.get(pid).storage_dict() == before
        project = service.store.get(pid); current_task = project.task(task.id)
        current_task.runs[-1]["employee_id"] = "forged-resident"
        with pytest.raises(ProjectError, match="assessment_invalid"):
            service._record_followup_assessment(project, current_task, current_task.runs[-1], turn["task_report"]["followup_assessment"])
    finally:
        close_engines(manager)


@pytest.mark.parametrize("when", ["preclaim", "post_engine"])
def test_followup_source_authority_failure_settles_only_a_claimed_real_attempt(tmp_path, monkeypatch, when):
    from test_project_authority import Executor
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)
    provider = MemoryProvider([
        AssistantTurn(tool_calls=[ToolCall("author-write", "write_file", {"path":"budget.md", "content":"source budget"})]),
        AssistantTurn(text="[Budget](artifact:budget.md)", finish_reason="stop"),
    ])
    manager, pid, aid, bid, _ = setup_project(tmp_path, monkeypatch, provider)
    try:
        assert asyncio.run(manager.run_project_task(pid, aid))["ok"]
        service = manager.project_service(); project = service.store.get(pid); source = project.task(aid)
        task = service.create_followup(pid, aid, kind="review", request_id="source-authority-failure",
            source_attempt=source.report["attempt"], source_report_sha256=service.source_report_digest(source.report),
            artifact_ids=source.report["artifacts"], assignee=project.task(bid).assignee)["task"]
        frozen = next(a for a in project.artifacts if a.id == task.followup["source_manifest"][0]["artifact_id"])
        source_report = deepcopy(source.report)
        def mutate_source():
            os.chmod(frozen.path, 0o600); Path(frozen.path).write_text("changed by external actor")
        calls = len(provider.requests)
        if when == "preclaim":
            mutate_source()
        else:
            provider.turns.extend([
                AssistantTurn(tool_calls=[ToolCall("read-source", "read_file", {"path":"source/budget.md"})]),
                AssistantTurn(text=checked_reply(criterion=task.criteria[0]), finish_reason="stop"),
            ])
            broadcast = manager.broadcast_session
            async def after_completed_turn(session_id, message):
                await broadcast(session_id, message)
                if message.get("type") == "turn_end" and message.get("data", {}).get("status") == "completed":
                    mutate_source()
            # A source change exactly after the real engine's completed event
            # exercises the host post-engine validator, beyond tool-loop checks.
            monkeypatch.setattr(manager, "broadcast_session", after_completed_turn)
        result = asyncio.run(manager.run_project_task(pid, task.id))
        current = service.store.get(pid); closed = current.task(task.id)
        assert not result["ok"] and current.task(aid).report == source_report
        assert closed.report == {} and closed.review == {} and current.task(aid).review == {}
        if when == "preclaim":
            assert result["run_once"] is False and closed.status == "queued" and closed.runs == []
            assert len(provider.requests) == calls
        else:
            assert result["run_once"] is True and result["recovery_required"] is True
            assert closed.status == "interrupted" and closed.runs[-1]["status"] == "interrupted"
            assert closed.runs[-1]["session_id"] == result["session_id"] and "ended_at" in closed.runs[-1]
            assert len(provider.requests) > calls
            after_calls = len(provider.requests)
            retry = asyncio.run(manager.run_project_task(pid, task.id))
            assert not retry["ok"] and retry["run_once"] is False and retry["recovery_required"] is True
            assert len(provider.requests) == after_calls
    finally:
        close_engines(manager)
