"""Three authored, NOT_RUN controls for saved version requirements.

No proposed production field names are assumed. Real WS/HTTP/claim/delivery,
permission checks, read_file and prepared provider requests remain in use.
Scripted neutral replies establish no natural model or human acceptance.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import test_member_task_supplement_contract as contract
import test_project_authority as authority_fixture

harness = contract.harness

CRITERION = "交付的说明正文非空"
PRIVATE = "只留在本次交流的私人备忘-芳草，不传给任何任务。"
OTHER = "另一项场地任务只使用蓝色座位图，旁支要求-青石。"
CURRENT_FEEDBACK = "本轮修改将预算上限调整为900元；保留所选旧版本的记录，其余只整理段落。"
NEUTRAL = "合成任务回复。"
NEW_REPORT = "这是随后重新执行产生的另一份说明，保留先前版本。"
PROTECTED = ("instructions", "assignee", "status", "runs", "report", "supplements", "followup")


def note(h, event, **data):
    h.setdefault("continuation_observations", []).append(dict(event=event, **data))
    (h["tmp"] / "continuation-observation.json").write_text(json.dumps({
        "classification": "SCRIPTED_PREPARED_INPUT_NOT_MODEL_OR_HUMAN_ACCEPTANCE",
        "events": h["continuation_observations"],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def outcome(result):
    return {key: result.get(key) for key in ("ok", "run_once", "error", "status", "session_id")}


def preserved(h, pid, task_ids):
    project = contract.project(h, pid)
    tasks = {tid: {key: deepcopy(project.task(tid).to_dict()[key]) for key in PROTECTED}
             for tid in task_ids}
    files = {artifact.path: (len(data), hashlib.sha256(data).hexdigest())
             for artifact in project.artifacts for data in [Path(artifact.path).read_bytes()]}
    return tasks, files


def assert_preserved(h, pid, saved):
    project = contract.project(h, pid)
    tasks, files = saved
    for tid, original in tasks.items():
        current = project.task(tid).to_dict()
        assert {key: current[key] for key in PROTECTED} == original, "SOURCE_VERSION_WAS_REWRITTEN"
    for path, identity in files.items():
        data = Path(path).read_bytes()
        assert (len(data), hashlib.sha256(data).hexdigest()) == identity, "OLD_ARTIFACT_WAS_REWRITTEN"


def seed(h, monkeypatch):
    # Only the existing kernel adapter is substituted. It retains validator()
    # and cannot run shell commands; no permission/identity/delivery gate is mocked.
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", authority_fixture.Executor)
    service = h["manager"].project_service()
    project = service.start_project("旧要求继续接手", goal="完成明确派发的工作", workspace=str(h["workspace"]))
    service.plan_roles(project.id, [
        {"id": "writer", "title": "撰写", "kind": "specialist"},
        {"id": "checker", "title": "检查", "kind": "specialist"},
    ])
    author = service.add_member(project.id, name="甲", role_id="writer", force_new=True)["agent"].id
    checker = service.add_member(project.id, name="乙", role_id="checker", force_new=True)["agent"].id
    source_id = service.dispatch(project.id, frm="user", to=author, title="活动预算",
        instructions=contract.ORIGINAL, criteria=[CRITERION])["task"].id
    other_id = service.dispatch(project.id, frm="user", to=author, title="场地说明",
        instructions="整理场地资料。", criteria=[CRITERION])["task"].id
    contact, recorded = contract.record_via_discovery(h, project.id, author,
        text=contract.SOURCE + "\n" + PRIVATE, client_id="continuation-source")
    assert recorded["target"] == source_id, "HARNESS_SOURCE_TARGET"
    rows = contract.supplements(h, project.id, source_id)
    assert len(rows) == 1 and rows[0]["quote"] == contract.UPDATE, "HARNESS_REAL_RECORD"
    other_contact, other_result = contract.direct_action(h, project.id, author,
        {"target_task_id": other_id, "quote": OTHER}, text=OTHER, client_id="continuation-other")
    assert other_result.get("ok") is True, "HARNESS_OTHER_RECORD"
    other_row = contract.supplements(h, project.id, other_id)[0]
    result, request, rendered = contract.run_task(h, project.id, source_id)
    source = contract.project(h, project.id).task(source_id)
    assert result["delivery"]["status"] == "registered", "HARNESS_SOURCE_NOT_REGISTERED"
    assert source.runs[-1]["input_supplement_ids"] == [rows[0]["id"]], "HARNESS_REAL_CLAIM_IDS"
    assert source.report["attempt"] == source.runs[-1]["session_id"] == result["session_id"]
    assert contract.UPDATE in rendered and PRIVATE not in rendered and OTHER not in rendered
    assert contract.UPDATE not in source.report["detail"] and CURRENT_FEEDBACK not in source.report["detail"]
    facts = dict(pid=project.id, author=author, checker=checker, source_id=source_id,
        other_id=other_id, row=rows[0], contact=contact, other_row=other_row,
        other_turn=other_contact["turn"], source_attempt=source.report["attempt"],
        contact_history=deepcopy(h["manager"].session_store.load(contact["sid"]).messages))
    note(h, "real_source_registered", source_task=source.to_dict(), selected_row=rows[0],
         source_prepared_request=request)
    return facts


def create(h, facts, source_id, kind, assignee, request_id, feedback=""):
    pid = facts["pid"]
    service = h["manager"].project_service()
    source = contract.project(h, pid).task(source_id)
    body = dict(kind=kind, assignee=assignee, request_id=request_id, feedback=feedback,
        source_attempt=source.report["attempt"],
        source_report_sha256=service.source_report_digest(source.report),
        artifact_ids=list(source.report["artifacts"]))
    endpoint = f"/v1/projects/{pid}/tasks/{source_id}/followups"
    calls = len(h["provider"].inputs)
    response = h["client"].post(endpoint, json=body)
    assert response.status_code == 200, "HARNESS_CREATE_HTTP_STATUS"
    result = response.json()
    assert result.get("ok") is True, ("HARNESS_CREATE_REFUSED", result)
    task_id = result["task"]["id"]
    replay = h["client"].post(endpoint, json=body).json()
    assert replay.get("ok") and replay.get("idempotent") and replay["task"]["id"] == task_id
    assert len(h["provider"].inputs) == calls, "HARNESS_CREATE_CALLED_PROVIDER"
    task = contract.project(h, pid).task(task_id)
    assert task.status == "queued" and task.runs == [] and task.supplements == []
    assert task.followup["source_attempt"] == source.report["attempt"]
    note(h, "http_followup_created", request=body, task=task.to_dict())
    return task_id, body, endpoint


def run_followup(h, facts, task_id, label):
    pid = facts["pid"]
    project = contract.project(h, pid)
    task = project.task(task_id)
    binding = deepcopy(task.followup)
    manifest = binding["source_manifest"]
    assert len(manifest) == 1, "HARNESS_EXPECTED_ONE_HOST_REPORT"
    artifact = next(a for a in project.artifacts if a.id == manifest[0]["artifact_id"])
    source_data = Path(artifact.path).read_bytes()
    assert hashlib.sha256(source_data).hexdigest() == manifest[0]["sha256"]
    assert contract.UPDATE.encode() not in source_data and CURRENT_FEEDBACK.encode() not in source_data
    source_text = source_data.decode("utf-8")
    read_id = "actual-source-read-" + label

    def finish(messages, _tools):
        rows = [m for m in messages if m.get("role") == "tool" and m.get("tool_call_id") == read_id]
        assert len(rows) == 1 and isinstance(rows[0].get("content"), str), "HARNESS_READ_RESULT"
        assert source_text in rows[0]["content"], "HARNESS_FROZEN_SOURCE_NOT_READ"
        if binding["kind"] == "review":
            reply = json.dumps({"verdict": "pass", "checks": [{"criterion": CRITERION,
                "method": "inspection", "expected": "所选说明正文非空", "observed": "实际读取到所选说明正文",
                "evidence_ids": [read_id]}], "findings": []}, ensure_ascii=False)
        else:
            reply = "# 整理后的说明\n\n" + NEUTRAL
        assert "800" not in reply and "900" not in reply
        return contract.AssistantTurn(text=reply, finish_reason="stop")

    provider = h["provider"]
    assert not provider.queue
    start = len(provider.inputs)
    provider.queue = [contract.call("read_file", {"path": "source/" + manifest[0]["path"]}, read_id), finish]
    result = asyncio.run(h["manager"].run_project_task(pid, task_id, frm="user"))
    requests = deepcopy(provider.inputs[start:])
    note(h, "followup_returned", label=label, task_id=task_id, outcome=outcome(result),
         delivery_status=result.get("delivery", {}).get("status"), prepared_requests=requests)
    assert result.get("ok") and result.get("run_once"), ("HARNESS_FOLLOWUP_RUN", outcome(result))
    assert result["delivery"]["status"] == "registered", "HARNESS_FOLLOWUP_NOT_REGISTERED"
    assert len(requests) == 2 and not provider.queue, "HARNESS_PROVIDER_SEQUENCE"
    completed = contract.project(h, pid).task(task_id)
    assert completed.followup == binding and completed.supplements == []
    assert completed.runs[-1]["input_supplement_ids"] == [], "TARGET_INHERITED_IDS_RELABELLED_AS_OWN"
    assert completed.report["attempt"] == completed.runs[-1]["session_id"] == result["session_id"]
    assert completed.report["author"] == completed.assignee
    if binding["kind"] == "review":
        review = completed.runs[-1]["review"]
        assert review["evidence_linked"] and review["independent"] and review["accepted"] is False
        assert review["assignee_session"] == binding["source_attempt"]
    return json.dumps([m for m in requests[0] if m.get("role") == "user"], ensure_ascii=False)


def assert_original_quote(payload, facts, label):
    for forbidden in (PRIVATE, OTHER, facts["other_row"]["id"], facts["other_turn"]):
        assert forbidden not in payload, "TARGET_UNSELECTED_INPUT_LEAKED_" + label
    assert contract.UPDATE in payload, "TARGET_ORIGINAL_REQUIREMENT_MISSING_" + label
    for anchor in (facts["row"]["id"], facts["contact"]["sid"], facts["contact"]["turn"]):
        assert anchor in payload, "TARGET_ORIGINAL_PROVENANCE_MISSING_" + label


def test_requirement_survives_review_revision_review_with_current_feedback_separate(harness, monkeypatch):
    h = harness
    f = seed(h, monkeypatch)
    pid = f["pid"]
    original = preserved(h, pid, [f["source_id"], f["other_id"]])
    checked, _, _ = create(h, f, f["source_id"], "review", f["checker"], "chain-first-check")
    first_payload = run_followup(h, f, checked, "first-check")
    checked_saved = preserved(h, pid, [checked])
    revised, _, _ = create(h, f, checked, "revision", f["author"], "chain-human-revision", CURRENT_FEEDBACK)
    contract.restart(h)
    revision_payload = run_followup(h, f, revised, "revision")
    revised_saved = preserved(h, pid, [revised])
    checked_again, _, _ = create(h, f, revised, "review", f["checker"], "chain-final-check")
    contract.restart(h)
    final_payload = run_followup(h, f, checked_again, "final-check")
    assert_preserved(h, pid, original)
    assert_preserved(h, pid, checked_saved)
    assert_preserved(h, pid, revised_saved)
    assert h["manager"].session_store.load(f["contact"]["sid"]).messages == f["contact_history"]
    project = contract.project(h, pid)
    assert project.task(revised).instructions == CURRENT_FEEDBACK
    assert project.task(checked).instructions == project.task(checked_again).instructions == ""
    assert project.task(f["source_id"]).supplements == [f["row"]]
    note(h, "complete_multihop_before_input_assertions", tasks=[project.task(t).to_dict()
         for t in (f["source_id"], checked, revised, checked_again)],
         first_payload=first_payload, revision_payload=revision_payload, final_payload=final_payload)
    # Assert the last hop first: a first-hop-only repair must not pass this case.
    assert_original_quote(final_payload, f, "FINAL_REVIEW")
    assert_original_quote(revision_payload, f, "REVISION")
    assert_original_quote(first_payload, f, "FIRST_REVIEW")
    assert CURRENT_FEEDBACK in revision_payload and CURRENT_FEEDBACK in final_payload, "TARGET_CURRENT_FEEDBACK_LOST"
    assert CURRENT_FEEDBACK not in first_payload, "TARGET_FUTURE_FEEDBACK_LEAKED_BACKWARDS"
    note(h, "all_multihop_behavior_assertions_passed")


def test_created_old_followup_keeps_selected_attempt_after_new_report_and_cold_rebuild(harness, monkeypatch):
    h = harness
    f = seed(h, monkeypatch)
    pid, source_id = f["pid"], f["source_id"]
    followup_id, body, endpoint = create(h, f, source_id, "review", f["checker"], "old-version-created-first")
    binding = deepcopy(contract.project(h, pid).task(followup_id).followup)
    old_run = deepcopy(contract.project(h, pid).task(source_id).runs[-1])
    old_artifacts = preserved(h, pid, [f["other_id"]])
    # A real existing transition and real execution produce the later version.
    # This does not hand-create a report, supersedes list, attempt or claim IDs.
    service = h["manager"].project_service()
    verdict = service.review(pid, source_id, reviewer=f["checker"], verdict="reject", reason="请再整理说明。")
    assert verdict["accepted"] is False and verdict["task"].status == "rejected"
    provider = h["provider"]
    assert not provider.queue
    provider.queue = [contract.AssistantTurn(text=NEW_REPORT, finish_reason="stop")]
    result = asyncio.run(h["manager"].run_project_task(pid, source_id, frm="user"))
    assert result.get("ok") and result.get("run_once") and result["delivery"]["status"] == "registered"
    assert not provider.queue
    newer = contract.project(h, pid).task(source_id)
    assert len(newer.runs) == 2 and newer.runs[0] == old_run, "HARNESS_REAL_NEW_ATTEMPT"
    assert newer.report["attempt"] != f["source_attempt"] and NEW_REPORT in newer.report["detail"]
    assert newer.runs[-1]["input_supplement_ids"] == [f["row"]["id"]]
    assert len([r for r in newer.report.get("supersedes", []) if r["attempt"] == f["source_attempt"]]) == 1
    contract.restart(h)
    assert contract.project(h, pid).task(followup_id).followup == binding
    replay = h["client"].post(endpoint, json=body).json()
    assert replay.get("ok") and replay.get("idempotent") and replay["task"]["id"] == followup_id
    assert h["provider"].inputs == [], "HARNESS_REPLAY_CALLED_PROVIDER"
    latest_saved = preserved(h, pid, [source_id, f["other_id"]])
    payload = run_followup(h, f, followup_id, "old-after-new")
    assert_preserved(h, pid, old_artifacts)
    assert_preserved(h, pid, latest_saved)
    final = contract.project(h, pid).task(followup_id)
    assert final.followup == binding and final.runs[-1]["review_of"] == f["source_attempt"]
    assert final.runs[-1]["review"]["stale"] is True
    note(h, "old_version_completed_before_input_assertions", old_binding=binding,
         newer_report=newer.report, followup_task=final.to_dict(), prepared_payload=payload)
    assert_original_quote(payload, f, "OLD_VERSION_AFTER_NEW")
    assert NEW_REPORT not in payload, "TARGET_NEW_REPORT_SUBSTITUTED_FOR_SELECTED_OLD"
    assert h["manager"].session_store.load(f["contact"]["sid"]).messages == f["contact_history"]
    note(h, "all_old_version_behavior_assertions_passed")


def matching_saved_rows(value, row):
    """Find the actual saved row without choosing the new manifest field name."""
    found = []
    if isinstance(value, dict):
        if all(value.get(k) == row[k] for k in ("id", "quote", "source_session_id", "source_turn_id")):
            found.append(value)
        for child in value.values():
            found.extend(matching_saved_rows(child, row))
    elif isinstance(value, list):
        for child in value:
            found.extend(matching_saved_rows(child, row))
    return found


def test_corrupted_saved_requirement_pin_refuses_before_provider_or_claim(harness, monkeypatch):
    h = harness
    f = seed(h, monkeypatch)
    pid = f["pid"]
    followup_id, _, _ = create(h, f, f["source_id"], "review", f["checker"], "corrupt-saved-quoted-requirement")
    project_path = h["manager"].project_service().store.path_for(pid)
    raw = json.loads(project_path.read_text(encoding="utf-8"))
    task = next(t for t in raw["tasks"] if t["id"] == followup_id)
    assert task["runs"] == [] and task["status"] == "queued"
    matches = matching_saved_rows(task["followup"], f["row"])
    # On a baseline without the new host pin this is a setup limitation, never
    # evidence that the production corruption gate ran and rejected anything.
    assert len(matches) == 1, "HARNESS_PIN_ROW_NOT_UNIQUELY_OBSERVABLE"
    original_pin_row = deepcopy(matches[0])
    original_quote = matches[0]["quote"]
    assert "800" in original_quote
    matches[0]["quote"] = original_quote.replace("800", "700", 1)
    assert len(matches[0]["quote"]) == len(original_quote)
    # Fault injection changes only the saved pin quote; every advertised digest,
    # source row, contact message, report and artifact stays as actually produced.
    damaged = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    project_path.write_text(damaged, encoding="utf-8")
    note(h, "pin_damaged_before_cold_rebuild", original_pin_row=original_pin_row,
         damaged_pin_row=deepcopy(matches[0]), project_sha256=hashlib.sha256(damaged.encode()).hexdigest())
    contract.restart(h)
    provider = h["provider"]
    assert provider.inputs == [] and not provider.queue
    # If a defective gate dispatches, this scripted fallback produces an honest
    # invocation in provider.inputs instead of an incidental empty-queue error.
    provider.queue = [contract.AssistantTurn(text=NEUTRAL, finish_reason="stop")]
    result = asyncio.run(h["manager"].run_project_task(pid, followup_id, frm="user"))
    note(h, "corrupted_pin_attempt_returned", outcome=outcome(result),
         provider_requests=deepcopy(provider.inputs), queued_replies=len(provider.queue))
    assert result.get("ok") is False and result.get("run_once") is False and result.get("error"), "TARGET_DAMAGED_PIN_NOT_REFUSED"
    assert provider.inputs == [] and len(provider.queue) == 1, "TARGET_DAMAGED_PIN_CALLED_PROVIDER"
    assert project_path.read_text(encoding="utf-8") == damaged, "TARGET_DAMAGED_PIN_CHANGED_PROJECT_OR_CLAIM"
    assert h["manager"].session_store.load(f["contact"]["sid"]).messages == f["contact_history"]
    note(h, "all_corrupted_pin_behavior_assertions_passed")
