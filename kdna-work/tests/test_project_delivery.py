"""Bounded host delivery preparation/commit; synthetic files, no engine or network."""
from __future__ import annotations

import copy
import fcntl
import hashlib
import os
import stat
import threading
from pathlib import Path

import pytest

from coworker.projects.delivery import DeliveryError, prepare_delivery, read_checked_snapshot
from coworker.projects import delivery
from coworker.projects.artifact_chain import chain_path_for, read_chain, verify_chain
from coworker.projects.criteria import collect_evidence
from coworker.projects.models import TaskRecord
from coworker.projects.service import ProjectService
from coworker.projects.store import ProjectStore


def case(tmp_path, *, task=False):
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    service = ProjectService(ProjectStore(tmp_path / "state"))
    project = service.start_project("Delivery", workspace=str(workspace))
    member = project.coordinator_agent_id
    sid = f"{project.id}#{member}#t-one#attempt-one" if task else f"{project.id}#{member}#conversation"
    turn = {"project_id": project.id, "member_id": member, "source_session_id": sid,
            "source_turn_id": "a" * 32, "source_kind": "task_attempt" if task else "member_conversation",
            "task_id": "t-one" if task else "", "start_write_step": 0, "end_write_step": 2,
            "terminal_status": "completed", "state": "completed", "write_recording_failed": False,
            "raw_final_text": "[说明](artifact:out.md)", "task_report": None}
    project.tasks = [TaskRecord(id="t-one", project_id=project.id, title="One", assignee=member,
                                status="running", runs=[{"session_id": sid, "status": "running"}] if task else []),
                     TaskRecord(id="t-two", project_id=project.id, title="Two", assignee=member)]
    service.store.save(project)
    source = workspace / "out.md"
    source.write_bytes(b"first delivery\n")
    writes = {"ok": True, "failure_code": "", "writes": [{
        "session_id": sid, "source_turn_id": turn["source_turn_id"], "step": 1,
        "tool": "write_file", "path": "out.md", "target": str(source),
        "length": source.stat().st_size, "sha256": "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest()}]}
    return service, turn, writes, workspace


def prepare(turn, writes, workspace, **kwargs):
    return prepare_delivery(turn=turn, writes=writes, workspace=workspace, readable_roots=(workspace,), **kwargs)


def prepared_turn(turn, result):
    assert result["status"] == "prepared", result
    return dict(turn, state="prepared", prepared_files=result["prepared_files"], task_report=result["task_report"])


def source_check(project, turn):
    assert project.id == turn["project_id"]
    assert project.agent(turn["member_id"]) is not None


def test_taskless_only_declared_written_file_and_task_evidence_stays_separate(tmp_path):
    service, turn, writes, workspace = case(tmp_path)
    (workspace / "material.md").write_text("input only")
    (workspace / "check.py").write_text("print('check')")
    before = [t.to_dict() for t in service.store.get(turn["project_id"]).tasks]
    row = prepared_turn(turn, prepare(turn, writes, workspace))
    result = service.commit_delivery(turn=row, source_check=source_check)
    assert result["status"] == "registered" and result["audit_status"] == "complete"
    project = service.store.get(turn["project_id"])
    assert [t.to_dict() for t in project.tasks] == before
    assert len(project.artifacts) == 1
    artifact = project.artifacts[0]
    assert artifact.task_id == "" and artifact.source_session_id == turn["source_session_id"]
    assert artifact.source_turn_id == turn["source_turn_id"] and artifact.source_kind == "member_conversation"
    assert artifact.source_path == str(workspace / "out.md")
    assert Path(artifact.path).read_bytes() == b"first delivery\n"
    assert all(collect_evidence(project, task)["artifacts"] == [] for task in project.tasks)


def test_repeat_and_later_same_name_keep_two_independent_snapshots(tmp_path):
    service, turn, writes, workspace = case(tmp_path)
    first = prepared_turn(turn, prepare(turn, writes, workspace))
    assert service.commit_delivery(turn=first, source_check=source_check)["status"] == "registered"
    first_ids = service.commit_delivery(turn=first, source_check=source_check)["artifact_ids"]
    source = workspace / "out.md"
    source.write_bytes(b"second delivery\n")
    # A prepared retry never reads the now changed source.
    assert service.commit_delivery(turn=first, source_check=source_check)["artifact_ids"] == first_ids
    later = dict(turn, source_turn_id="b" * 32)
    writes["writes"][0].update(source_turn_id=later["source_turn_id"], length=source.stat().st_size,
                               sha256="sha256:" + hashlib.sha256(source.read_bytes()).hexdigest())
    second = prepared_turn(later, prepare(later, writes, workspace))
    second_ids = service.commit_delivery(turn=second, source_check=source_check)["artifact_ids"]
    assert first_ids != second_ids
    project = service.store.get(turn["project_id"])
    assert [Path(a.path).read_bytes() for a in project.artifacts] == [b"first delivery\n", b"second delivery\n"]
    chain = chain_path_for(service.store.root, project.id)
    assert len(read_chain(chain)) == 2 and verify_chain(chain) == []


def test_task_report_and_file_are_atomic_and_only_exact_run_is_updated(tmp_path):
    service, turn, writes, workspace = case(tmp_path, task=True)
    project = service.store.get(turn["project_id"])
    project.tasks[0].runs.insert(0, {"session_id": "earlier-attempt", "status": "interrupted"})
    service.store.save(project)
    report_file = workspace / "host-report.md"
    report_file.write_text("host execution report")
    report = {"summary": "done", "detail": "details", "evidence": {"executor": "engine"},
              "artifact": {"path": str(report_file), "kind": "text/markdown",
                           "sha256": hashlib.sha256(report_file.read_bytes()).hexdigest()}}
    row = prepared_turn(turn, prepare(turn, writes, workspace, task_report=report))
    result = service.commit_delivery(turn=row, source_check=source_check)
    assert result["status"] == "registered" and len(result["artifact_ids"]) == 2
    project = service.store.get(turn["project_id"])
    task = project.tasks[0]
    assert task.status == "reported" and task.report["artifacts"] == result["artifact_ids"]
    assert task.runs[1]["status"] == "reported" and task.runs[1]["artifact"] == str(report_file)
    assert task.runs[0] == {"session_id": "earlier-attempt", "status": "interrupted"}
    assert len(collect_evidence(project, task)["artifacts"]) == 2
    before = project.to_dict()
    again = service.commit_delivery(turn=row, source_check=source_check)
    assert again["artifact_ids"] == result["artifact_ids"]
    assert service.store.get(turn["project_id"]).to_dict() == before


@pytest.mark.parametrize("later", [False, True])
def test_prepared_interrupted_task_recovers_only_before_a_new_attempt(tmp_path, later):
    service, turn, writes, workspace = case(tmp_path, task=True)
    report_file = workspace / "host-report.md"
    report_file.write_text("completed but not registered")
    report = {"summary": "done", "detail": "details", "evidence": {},
              "artifact": {"path": str(report_file), "kind": "text/markdown",
                           "sha256": hashlib.sha256(report_file.read_bytes()).hexdigest()}}
    row = prepared_turn(turn, prepare(turn, writes, workspace, task_report=report))
    project = service.store.get(turn["project_id"])
    task = project.tasks[0]
    task.status = "interrupted"
    task.runs[0]["status"] = "interrupted"
    if later:
        task.runs.append({"session_id": turn["source_session_id"] + "-new", "status": "running"})
        task.status = "running"
    service.store.save(project)
    result = service.commit_delivery(turn=row, source_check=source_check)
    current = service.store.get(turn["project_id"])
    if later:
        assert result["failure_code"] == "delivery_task_superseded"
        assert current.tasks[0].to_dict() == task.to_dict() and current.artifacts == []
    else:
        assert result["status"] == "registered" and current.tasks[0].status == "reported"


@pytest.mark.parametrize("mutation", ["sid", "turn", "step", "tool", "prefix", "badhex", "length", "recording"])
def test_write_fact_failures_never_publish(tmp_path, mutation):
    _, turn, writes, workspace = case(tmp_path)
    fact = writes["writes"][0]
    if mutation == "sid": fact["session_id"] += "-other"
    elif mutation == "turn": fact["source_turn_id"] = "b" * 32
    elif mutation == "step": fact["step"] = 0
    elif mutation == "tool": fact["tool"] = "run_shell"
    elif mutation == "prefix": fact["sha256"] = fact["sha256"][:20]
    elif mutation == "badhex": fact["sha256"] = "sha256:" + "g" * 64
    elif mutation == "length": fact["length"] = 1
    elif mutation == "recording": turn["write_recording_failed"] = True
    assert prepare(turn, writes, workspace)["status"] == "failed"
    assert not (workspace / ".project-artifacts").exists()


@pytest.mark.parametrize("text", ["Only discussing out.md", "`[x](artifact:out.md)`",
                                "```md\n[x](artifact:out.md)\n```", "> ```\n> [x](artifact:out.md)\n> ```",
                                ">     [样例](artifact:out.md)", "> >     [样例](artifact:out.md)",
                                "- ```\n  [样例](artifact:out.md)\n  ```",
                                "1. ~~~md\n   [样例](artifact:out.md)\n   ~~~",
                                "-     [样例](artifact:out.md)",
                                "```\n- ```\n[x](artifact:out.md)\n```",
                                "```\n```python\n[x](artifact:out.md)\n```",
                                "> ```\n> example\n```\n[x](artifact:out.md)\n```",
                                "    [x](artifact:out.md)", "[x](https://example.invalid/artifact:out.md)"])
def test_only_original_explicit_non_code_declarations_count(tmp_path, text):
    _, turn, writes, workspace = case(tmp_path)
    turn["raw_final_text"] = text
    assert prepare(turn, writes, workspace)["status"] == "no_delivery"


def test_list_code_example_does_not_hide_the_real_delivery_after_it(tmp_path):
    _, turn, writes, workspace = case(tmp_path)
    turn["raw_final_text"] = "- ```\n  [示例](artifact:missing-example.md)\n  ```\n\n- [交付](artifact:out.md)"
    result = prepare(turn, writes, workspace)
    assert result["status"] == "prepared" and len(result["prepared_files"]) == 1
    assert result["prepared_files"][0]["source_path"] == str(workspace / "out.md")


def test_encoded_unicode_spaces_and_literal_percent_decode_once(tmp_path):
    _, turn, writes, workspace = case(tmp_path)
    original = workspace / "out.md"
    source = workspace / "说明 %20.md"
    original.rename(source)
    writes["writes"][0].update(target=str(source), path=source.name)
    turn["raw_final_text"] = "[说明](artifact:%E8%AF%B4%E6%98%8E%20%2520.md)\n[再看](artifact:%E8%AF%B4%E6%98%8E%20%2520.md)"
    result = prepare(turn, writes, workspace)
    assert result["status"] == "prepared" and len(result["prepared_files"]) == 1
    assert result["prepared_files"][0]["source_path"] == str(source)


def test_one_missing_declared_file_fails_whole_batch(tmp_path):
    _, turn, writes, workspace = case(tmp_path)
    (workspace / "input.md").write_text("read only material")
    turn["raw_final_text"] += " [input](artifact:input.md)"
    assert prepare(turn, writes, workspace)["failure_code"] == "delivery_write_evidence_missing"
    assert not (workspace / ".project-artifacts").exists()


def test_oversize_and_last_bad_fact_do_not_fall_back(tmp_path):
    _, turn, writes, workspace = case(tmp_path)
    writes["writes"].append(dict(writes["writes"][0], sha256="sha256:bad", step=2))
    assert prepare(turn, writes, workspace)["status"] == "failed"
    (workspace / "out.md").write_bytes(b"x" * (delivery.MAX_HASH_BYTES + 1))
    assert prepare(turn, writes, workspace)["failure_code"] == "delivery_file_too_large"


def test_snapshot_conflict_is_not_overwritten_and_reads_use_checked_bytes(tmp_path):
    _, turn, writes, workspace = case(tmp_path)
    result = prepare(turn, writes, workspace)
    spec = result["prepared_files"][0]
    data = read_checked_snapshot(spec["path"], sha256=spec["sha256"], readable_roots=(workspace,), size_bytes=spec["size_bytes"])
    # 930 交付完整性: a published snapshot lands read-only, so "open it and rewrite it" is not
    # the shape a tool's ordinary write takes. The tamper below therefore clears the bit first —
    # it models the actor that got around the *first* line (same uid + chmod), which is exactly
    # the residual the read-side digest check has to answer for.
    assert stat.S_IMODE(Path(spec["path"]).stat().st_mode) == 0o400
    with pytest.raises(PermissionError):
        Path(spec["path"]).write_bytes(b"tampered")
    os.chmod(spec["path"], 0o600)
    Path(spec["path"]).write_bytes(b"tampered")
    assert data == b"first delivery\n"
    with pytest.raises(DeliveryError):
        read_checked_snapshot(spec["path"], sha256=spec["sha256"], readable_roots=(workspace,))
    assert prepare(turn, writes, workspace)["failure_code"] == "delivery_snapshot_conflict"
    assert Path(spec["path"]).read_bytes() == b"tampered"


@pytest.mark.parametrize("where", ["source", "snapshot_parent"])
def test_symlink_escape_cannot_read_or_publish_outside(tmp_path, where):
    _, turn, writes, workspace = case(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    original = workspace / "out.md"
    if where == "source":
        original.rename(outside / "out.md")
        original.symlink_to(outside / "out.md")
    else:
        (workspace / ".project-artifacts").symlink_to(outside, target_is_directory=True)
    before = sorted(p.name for p in outside.iterdir())
    assert prepare(turn, writes, workspace)["status"] == "failed"
    assert sorted(p.name for p in outside.iterdir()) == before


def test_source_retarget_during_read_is_rejected(tmp_path, monkeypatch):
    _, turn, writes, workspace = case(tmp_path)
    original_read = delivery._file_bytes
    def race(directory, name):
        outcome = original_read(directory, name)
        if name == "out.md":
            (workspace / name).unlink()
            (workspace / name).write_bytes(b"changed")
        return outcome
    monkeypatch.setattr(delivery, "_file_bytes", race)
    assert prepare(turn, writes, workspace)["status"] == "failed"
    assert not (workspace / ".project-artifacts").exists()


def test_unused_missing_roots_do_not_block_existing_workspace(tmp_path):
    _, turn, writes, workspace = case(tmp_path)
    roots = (workspace, tmp_path / "unused-scratch", tmp_path / "legacy-scratch")
    result = prepare_delivery(turn=turn, writes=writes, workspace=workspace, readable_roots=roots)
    assert result["status"] == "prepared"
    spec = result["prepared_files"][0]
    assert read_checked_snapshot(spec["path"], sha256=spec["sha256"], readable_roots=roots) == b"first delivery\n"


def test_missing_roots_do_not_grant_an_unrelated_existing_file(tmp_path):
    _, turn, writes, workspace = case(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("synthetic unrelated file")
    turn["raw_final_text"] = f"[outside](artifact:{outside})"
    writes["writes"][0].update(target=str(outside), length=outside.stat().st_size,
                               sha256="sha256:" + hashlib.sha256(outside.read_bytes()).hexdigest())
    result = prepare_delivery(turn=turn, writes=writes, workspace=workspace,
                              readable_roots=(workspace, tmp_path / "missing-scratch"))
    assert result["failure_code"] == "delivery_path_outside_roots"
    assert not (workspace / ".project-artifacts").exists()
    # Even the requested workspace has no authority when every supplied root is missing.
    result = prepare_delivery(turn=turn, writes=writes, workspace=workspace,
                              readable_roots=(tmp_path / "missing-scratch",))
    assert result["failure_code"] == "delivery_path_outside_roots"


def test_source_check_is_inside_lock_and_failure_cannot_register(tmp_path):
    service, turn, writes, workspace = case(tmp_path)
    row = prepared_turn(turn, prepare(turn, writes, workspace))
    calls = []
    def reject(project, current):
        calls.append(project.revision)
        with pytest.raises(Exception):
            with service.store.execution_lock(project.id):
                pass
        raise ValueError("source revoked")
    result = service.commit_delivery(turn=row, source_check=reject)
    assert result["status"] == "registration_failed" and calls
    assert service.store.get(turn["project_id"]).artifacts == []


@pytest.mark.parametrize("stage", ["before_json", "index", "chain"])
def test_failure_location_and_retry_are_truthful(tmp_path, monkeypatch, stage):
    service, turn, writes, workspace = case(tmp_path)
    row = prepared_turn(turn, prepare(turn, writes, workspace))
    if stage == "before_json":
        original = service.store.save
        monkeypatch.setattr(service.store, "save", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk")))
    elif stage == "index":
        original = service.store._rewrite_index
        monkeypatch.setattr(service.store, "_rewrite_index", lambda: (_ for _ in ()).throw(OSError("index")))
    else:
        from coworker.projects import artifact_chain
        original = artifact_chain.append_record
        monkeypatch.setattr(artifact_chain, "append_record", lambda *a, **kw: (_ for _ in ()).throw(OSError("chain")))
    result = service.commit_delivery(turn=row, source_check=source_check)
    stored = service.store.get(turn["project_id"])
    if stage == "before_json":
        assert result["status"] == "registration_failed" and stored.artifacts == []
        assert not chain_path_for(service.store.root, stored.id).exists()
        monkeypatch.setattr(service.store, "save", original)
    else:
        assert result["status"] == "registered" and result["audit_status"] == "incomplete"
        assert len(stored.artifacts) == 1
        if stage == "index": monkeypatch.setattr(service.store, "_rewrite_index", original)
        else: monkeypatch.setattr(artifact_chain, "append_record", original)
    recovered = service.commit_delivery(turn=row, source_check=source_check)
    assert recovered["status"] == "registered" and recovered["audit_status"] == "complete"
    assert len(service.store.get(turn["project_id"]).artifacts) == 1
    assert len(read_chain(chain_path_for(service.store.root, stored.id))) == 1


def test_partial_manifest_and_changed_member_are_rejected(tmp_path):
    service, turn, writes, workspace = case(tmp_path)
    row = prepared_turn(turn, prepare(turn, writes, workspace))
    bad = copy.deepcopy(row)
    bad["prepared_files"][0]["artifact_id"] = "a-fake"
    assert service.commit_delivery(turn=bad, source_check=source_check)["status"] == "registration_failed"
    project = service.store.get(turn["project_id"])
    project.agent(turn["member_id"]).archived = True
    service.store.save(project)
    assert service.commit_delivery(turn=row, source_check=source_check)["status"] == "registration_failed"
    assert service.store.get(turn["project_id"]).artifacts == []


def test_busy_chain_does_not_hold_the_project_finalizer(tmp_path):
    service, turn, writes, workspace = case(tmp_path)
    row = prepared_turn(turn, prepare(turn, writes, workspace))
    chain = chain_path_for(service.store.root, turn["project_id"])
    fd = os.open(str(chain) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    released = threading.Event()
    def release():
        released.set()
        fcntl.flock(fd, fcntl.LOCK_UN)
    # The old blocking implementation is released rather than hanging the suite;
    # it will then claim complete, and fail the incomplete/before-release checks.
    timer = threading.Timer(0.5, release)
    timer.start()
    try:
        result = service.commit_delivery(turn=row, source_check=source_check)
        assert not released.is_set(), "finalizer waited for the competing chain lock"
        assert result["status"] == "registered" and result["audit_status"] == "incomplete"
    finally:
        timer.cancel()
        timer.join()
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert service.commit_delivery(turn=row, source_check=source_check)["audit_status"] == "complete"
    assert len(read_chain(chain)) == 1


def test_flushed_chain_fsync_failure_stays_incomplete_until_retry_resync(tmp_path, monkeypatch):
    service, turn, writes, workspace = case(tmp_path)
    row = prepared_turn(turn, prepare(turn, writes, workspace))
    chain = chain_path_for(service.store.root, turn["project_id"])
    original_sync = os.fsync
    chain_syncs = []
    failing = [True]
    def sync(fd):
        info = os.fstat(fd)
        if chain.exists() and (info.st_dev, info.st_ino) == (chain.stat().st_dev, chain.stat().st_ino):
            chain_syncs.append(not failing[0])
            if failing[0]:
                raise OSError("synthetic chain fsync failure after flush")
        return original_sync(fd)
    monkeypatch.setattr(os, "fsync", sync)
    first = service.commit_delivery(turn=row, source_check=source_check)
    assert len(read_chain(chain)) == 1, "the failed fsync still left readable bytes"
    assert first["status"] == "registered" and first["audit_status"] == "incomplete"
    # A repeated finalizer must actually retry fsync, not accept the existing row.
    second = service.commit_delivery(turn=row, source_check=source_check)
    assert second["audit_status"] == "incomplete" and len(chain_syncs) == 2
    failing[0] = False
    third = service.commit_delivery(turn=row, source_check=source_check)
    assert third["audit_status"] == "complete" and chain_syncs == [False, False, True]
    assert len(read_chain(chain)) == 1
