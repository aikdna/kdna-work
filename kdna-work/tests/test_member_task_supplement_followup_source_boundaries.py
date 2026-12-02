"""Two bounded followup source negatives. Author static only / NOT_RUN.

Only pytest tmp state is fault-injected. Use permanent contract/authority
fixtures, real WS source recording, real source delivery and HTTP followup.
No new production pin/run field is fabricated or named by this test.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from urllib.parse import quote as urlquote

import test_member_task_supplement_contract as contract
import test_project_authority as authority_fixture

if Path(contract.__file__).resolve() != (
    contract.REPO / "kdna-work/tests/test_member_task_supplement_contract.py"
).resolve():
    raise RuntimeError("source boundary controls require the permanent contract fixture")
harness = contract.harness
FEEDBACK = "仅整理段落，保留所选版本已确认的其他要求。"


def safe_tmp(h, path):
    path = Path(path)
    assert path.resolve().is_relative_to(h["tmp"].resolve()), "HARNESS_NOT_SYNTHETIC_TMP"
    assert not path.is_symlink(), "HARNESS_TMP_LINK"
    return path


def artifact_facts(h, pid, tid):
    project = contract.project(h, pid)
    task = project.task(tid)
    facts = []
    for artifact in project.artifacts:
        if artifact.id in task.report["artifacts"]:
            path = safe_tmp(h, artifact.path)
            data = path.read_bytes()
            assert hashlib.sha256(data).hexdigest() == artifact.sha256
            assert contract.UPDATE.encode() not in data, "HARNESS_SOURCE_REPORT_LEAK"
            facts.append((path, data))
    assert facts, "HARNESS_SOURCE_ARTIFACT_MISSING"
    return facts


def assert_artifacts_unchanged(facts):
    for path, data in facts:
        assert path.read_bytes() == data, "TARGET_OLD_ARTIFACT_CHANGED"


def ready_followup(h, monkeypatch):
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", authority_fixture.Executor)
    safe_tmp(h, h["state"])
    pid, author, receiver, source_id = contract.make_project(h)
    source, seen = contract.record_via_discovery(h, pid, author, client_id="source-boundary-800")
    assert seen["target"] == source_id
    rows = contract.supplements(h, pid, source_id)
    assert len(rows) == 1 and rows[0]["quote"] == contract.UPDATE
    source_result, _request, rendered = contract.run_task(h, pid, source_id)
    assert source_result["delivery"]["status"] == "registered"
    assert contract.UPDATE in rendered
    p = contract.project(h, pid)
    original = p.task(source_id)
    assert original.status == "reported" and original.report["attempt"] == source_result["session_id"]
    assert original.runs[-1]["input_supplement_ids"] == [rows[0]["id"]]
    assert contract.UPDATE not in json.dumps(original.report, ensure_ascii=False)
    artifacts = artifact_facts(h, pid, source_id)
    body = {"kind": "revision", "request_id": "source-boundary-revision-800",
            "source_attempt": original.report["attempt"],
            "source_report_sha256": h["manager"].project_service().source_report_digest(original.report),
            "artifact_ids": list(original.report["artifacts"]), "assignee": receiver,
            "feedback": FEEDBACK}
    response = h["client"].post(f"/v1/projects/{pid}/tasks/{source_id}/followups", json=body)
    assert response.status_code == 200 and response.json().get("ok") is True
    followup_id = response.json()["task"]["id"]
    followup = contract.project(h, pid).task(followup_id)
    assert followup.status == "queued" and not followup.runs
    # Behavioral prerequisite only: the real HTTP-created bound metadata must
    # contain the original quote; do not construct or name the new row schema.
    assert contract.UPDATE in json.dumps(followup.followup, ensure_ascii=False), "HARNESS_NONEMPTY_PIN_REQUIRED"
    return pid, receiver, source_id, followup_id, source, artifacts


def project_bytes(h, pid):
    path = safe_tmp(h, h["manager"].project_service().store.path_for(pid))
    return path, path.read_bytes()


def write_observation(h, name, data):
    (h["tmp"] / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def test_canonical_quote_change_between_prompt_and_claim_refuses_without_new_run(harness, monkeypatch):
    h = harness
    pid, receiver, source_id, followup_id, source, artifacts = ready_followup(h, monkeypatch)
    manager = h["manager"]
    project_path, before = project_bytes(h, pid)
    original = deepcopy(contract.project(h, pid).task(source_id).to_dict())
    calls_before = len(h["provider"].inputs)
    h["provider"].queue = [contract.AssistantTurn(text="unexpected provider dispatch", finish_reason="stop")]
    original_try = manager.try_mark_running
    injected = []
    target_prefix = f"{pid}#{receiver}#{followup_id}#"

    def change_tmp_source_after_prompt(sid):
        accepted = original_try(sid)  # retain the real session guard
        if sid.startswith(target_prefix) and accepted:
            assert not injected, "HARNESS_INJECTION_REPEATED"
            record = manager.session_store.load(source["sid"])
            assert record is not None and record.messages == source["history"]
            users = [m for m in record.messages if m.get("role") == "user"
                     and m.get("_project_delivery", {}).get("source_turn_id") == source["turn"]]
            assert len(users) == 1 and users[0].get("content") == contract.SOURCE
            users[0]["content"] = users[0]["content"].replace("800", "700", 1)
            manager.session_store.save(record)  # deliberate synthetic tmp corruption
            injected.append(sid)
        return accepted

    monkeypatch.setattr(manager, "try_mark_running", change_tmp_source_after_prompt)
    result = asyncio.run(manager.run_project_task(pid, followup_id, frm="user"))
    write_observation(h, "claim-source-boundary.json", {
        "classification": "TMP_CANONICAL_FAULT_INJECTION_NOT_REAL_SOURCE_MUTATION",
        "injection_count": len(injected), "ok": result.get("ok"),
        "run_once": result.get("run_once"), "error": result.get("error"),
        "new_provider_calls": len(h["provider"].inputs) - calls_before,
        "project_bytes_equal": project_path.read_bytes() == before})
    assert len(injected) == 1, "HARNESS_POST_PROMPT_INJECTION_NOT_REACHED"
    assert result.get("ok") is not True and result.get("error"), "TARGET_CHANGED_CANONICAL_SOURCE_ACCEPTED"
    assert result.get("run_once") is False, "TARGET_SOURCE_REFUSAL_AFTER_DURABLE_CLAIM"
    assert len(h["provider"].inputs) == calls_before, "TARGET_PROVIDER_CALLED_AFTER_SOURCE_CHANGE"
    assert project_path.read_bytes() == before, "TARGET_PROJECT_CHANGED_BEFORE_SOURCE_REFUSAL"
    fresh = contract.project(h, pid)
    assert fresh.task(followup_id).status == "queued" and not fresh.task(followup_id).runs
    assert fresh.task(source_id).to_dict() == original
    changed = manager.session_store.load(source["sid"])
    assert changed is not None and changed.messages != source["history"]
    assert_artifacts_unchanged(artifacts)


def test_inherited_source_is_retained_when_original_task_cache_is_missing(harness, monkeypatch):
    h = harness
    pid, _receiver, source_id, followup_id, source, artifacts = ready_followup(h, monkeypatch)
    followup = contract.project(h, pid).task(followup_id)
    read_path = "source/" + followup.followup["source_manifest"][0]["path"]
    read_id = "source-boundary-real-read"

    def reply_after_read(messages, _tools):
        reads = [m for m in messages if m.get("role") == "tool" and m.get("tool_call_id") == read_id]
        assert len(reads) == 1 and "合成任务回复。" in reads[0].get("content", "")
        return contract.AssistantTurn(text="# 排版后的说明\n\n合成任务回复。", finish_reason="stop")

    h["provider"].queue = [contract.call("read_file", {"path": read_path}, read_id), reply_after_read]
    result = asyncio.run(h["manager"].run_project_task(pid, followup_id, frm="user"))
    assert result.get("ok") and result.get("run_once") and result["delivery"]["status"] == "registered"
    assert not h["provider"].queue
    project = contract.project(h, pid)
    bound = deepcopy(project.task(followup_id).followup)
    inherited_history = deepcopy(project.task(followup_id).runs)
    assert contract.UPDATE in json.dumps(bound, ensure_ascii=False)
    assert contract.UPDATE in json.dumps(inherited_history, ensure_ascii=False), "HARNESS_INHERITED_RUN_REQUIRED"
    store = h["manager"].project_service().store
    with store.execution_lock(pid):
        current = store.get(pid)
        current.task(source_id).supplements = []  # deliberate missing tmp cache
        store.save(current, expect_revision=current.revision)
    contract.restart(h)  # source and inherited references must survive cold reload
    project_path, before_delete = project_bytes(h, pid)
    assert contract.project(h, pid).task(source_id).supplements == []
    calls_before = len(h["provider"].inputs)
    response = h["client"].delete(f"/v1/sessions/{urlquote(source['sid'], safe='')}")
    payload = response.json()
    record = h["manager"].session_store.load(source["sid"])
    write_observation(h, "inherited-source-deletion.json", {
        "classification": "TMP_MISSING_CACHE_WITH_REAL_INHERITED_PIN_AND_RUN",
        "http_status": response.status_code, "payload": payload,
        "source_present": record is not None,
        "source_unchanged": record is not None and record.messages == source["history"],
        "project_bytes_equal": project_path.read_bytes() == before_delete})
    assert payload.get("ok") is not True and (payload.get("error") or payload.get("detail")), "TARGET_INHERITED_SOURCE_DELETE_NOT_REFUSED"
    assert record is not None and record.messages == source["history"], "TARGET_INHERITED_SOURCE_LOSS"
    assert project_path.read_bytes() == before_delete, "TARGET_DELETE_REWROTE_INHERITED_PROJECT"
    assert len(h["provider"].inputs) == calls_before, "TARGET_DELETE_INVOKED_PROVIDER"
    fresh = contract.project(h, pid).task(followup_id)
    assert fresh.followup == bound and fresh.runs == inherited_history
    assert_artifacts_unchanged(artifacts)
