"""Two proposed first-hop behavior controls; author has not executed this file.

Production WS actions, task delivery, HTTP followup creation and engine-prepared
provider input are exercised. Scripted replies establish no model/human quality.
No proposed source-requirements schema is assumed or written by this fixture.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

import test_member_task_supplement_contract as contract
import test_project_authority as authority_fixture

# Import the existing fixture, not its test functions. Its own checkout identity
# gate, socket denial, provider isolation and executor cleanup stay in force.
harness = contract.harness

PRIVATE = "仅留在当前交流的私人备忘-7362，不得进入任何任务。"
OTHER_QUOTE = "另一项场地任务只用蓝色座位图，旁支要求-9184。"
CRITERION = "交付的说明正文非空"
FEEDBACK = "仅整理段落排版，保留所选版本已经确认的预算要求。"


def make_project(h):
    service = h["manager"].project_service()
    p = service.start_project("所选版本补充要求", goal="完成明确派发的工作", workspace=str(h["workspace"]))
    service.plan_roles(p.id, [
        {"id": "writer", "title": "撰写", "kind": "specialist"},
        {"id": "checker", "title": "检查与修改", "kind": "specialist"},
    ])
    author = service.add_member(p.id, name="原作者", role_id="writer", force_new=True)["agent"].id
    receiver = service.add_member(p.id, name="接手者", role_id="checker", force_new=True)["agent"].id
    source = service.dispatch(p.id, frm="user", to=author, title="活动预算",
                              instructions=contract.ORIGINAL, criteria=[CRITERION])["task"].id
    other = service.dispatch(p.id, frm="user", to=author, title="场地说明",
                             instructions="整理场地资料。", criteria=[CRITERION])["task"].id
    return p.id, author, receiver, source, other


def source_snapshot(h, pid, source_id, contact_sid, other_id):
    p = contract.project(h, pid)
    source = p.task(source_id)
    artifacts = [a for a in p.artifacts if a.id in source.report["artifacts"]]
    assert len(artifacts) == len(source.report["artifacts"]) and artifacts, "HARNESS_SOURCE_ARTIFACTS"
    facts = []
    for artifact in artifacts:
        data = Path(artifact.path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == artifact.sha256, "HARNESS_SOURCE_SNAPSHOT_DIGEST"
        assert contract.UPDATE.encode() not in data and b"800" not in data, "HARNESS_REPORT_LEAKED_EXPECTATION"
        facts.append({"artifact_id": artifact.id, "path": artifact.path,
                      "sha256": artifact.sha256, "bytes": len(data)})
    return {"source_task": deepcopy(source.to_dict()), "source_artifacts": facts,
            "contact_messages": deepcopy(h["manager"].session_store.load(contact_sid).messages),
            "other_task": deepcopy(p.task(other_id).to_dict())}


def outcome_fields(result):
    # Deliberately avoid serializing result['artifact'], which is a real Path.
    # These fields are an observation, never a replacement for the actual result.
    return {"ok": result.get("ok"), "run_once": result.get("run_once"),
            "error": result.get("error"), "status": result.get("status"),
            "session_id": result.get("session_id"),
            "delivery_status": result.get("delivery", {}).get("status")}


def observe(h, data):
    (h["tmp"] / "followup-input-observation.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("kind", ["review", "revision"])
def test_selected_version_followup_receives_original_quoted_requirement(harness, monkeypatch, kind):
    h = harness
    # Existing followup fixture adapter: it preserves the production validator
    # and does not execute a shell. No producer/source/claim/prompt is replaced.
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", authority_fixture.Executor)
    pid, author, receiver, source_id, other_id = make_project(h)

    selected, selected_result = contract.record_via_discovery(
        h, pid, author, text=contract.SOURCE + "\n" + PRIVATE, client_id="followup-source-800")
    assert selected_result["target"] == source_id
    rows = contract.supplements(h, pid, source_id)
    assert len(rows) == 1 and rows[0]["quote"] == contract.UPDATE, "HARNESS_SOURCE_QUOTE_NOT_RECORDED"
    selected_row = rows[0]
    other_source, other_result = contract.direct_action(
        h, pid, author, {"target_task_id": other_id, "quote": OTHER_QUOTE},
        text="仅记到场地任务：\n" + OTHER_QUOTE, client_id="followup-other-quote")
    assert other_result.get("ok") is True, "HARNESS_OTHER_QUOTE_NOT_RECORDED"
    other_rows = contract.supplements(h, pid, other_id)
    assert len(other_rows) == 1 and other_rows[0]["quote"] == OTHER_QUOTE

    # This helper really runs the ordinary task; the host writes and registers
    # its neutral report. It neither calls service.report nor seeds attempt IDs.
    source_result, source_request, source_rendered = contract.run_task(h, pid, source_id)
    assert source_result["delivery"]["status"] == "registered", "HARNESS_SOURCE_DELIVERY_NOT_REGISTERED"
    p = contract.project(h, pid)
    source = p.task(source_id)
    assert source.instructions == contract.ORIGINAL and source.status == "reported"
    assert source.runs[-1]["session_id"] == source.report["attempt"] == source_result["session_id"]
    assert source.runs[-1]["input_supplement_ids"] == [selected_row["id"]], "HARNESS_REAL_CLAIM_IDS_MISSING"
    assert contract.ORIGINAL in source_rendered and contract.UPDATE in source_rendered
    assert PRIVATE not in source_rendered and OTHER_QUOTE not in source_rendered
    report_text = json.dumps(source.report, ensure_ascii=False)
    assert contract.UPDATE not in report_text and "800" not in source.report["detail"], "HARNESS_REPORT_LEAKED_EXPECTATION"
    frozen = source_snapshot(h, pid, source_id, selected["sid"], other_id)

    service = h["manager"].project_service()
    body = {"kind": kind, "request_id": "selected-source-requirements-" + kind,
            "source_attempt": source.report["attempt"],
            "source_report_sha256": service.source_report_digest(source.report),
            "artifact_ids": list(source.report["artifacts"]), "assignee": receiver,
            "feedback": FEEDBACK if kind == "revision" else ""}
    endpoint = f"/v1/projects/{pid}/tasks/{source_id}/followups"
    calls_before_create = len(h["provider"].inputs)
    response = h["client"].post(endpoint, json=body)
    assert response.status_code == 200, "HARNESS_FOLLOWUP_HTTP_STATUS"
    created = response.json()
    assert created.get("ok") is True, ("HARNESS_FOLLOWUP_CREATE", created)
    followup_id = created["task"]["id"]
    repeat = h["client"].post(endpoint, json=body).json()
    assert repeat.get("ok") and repeat.get("idempotent") and repeat["task"]["id"] == followup_id
    assert len(h["provider"].inputs) == calls_before_create, "HARNESS_CREATE_INVOKED_PROVIDER"
    followup = contract.project(h, pid).task(followup_id)
    assert followup.status == "queued" and followup.runs == []
    assert followup.followup["source_attempt"] == source_result["session_id"]

    # Rebuild both manager and provider after the real followup has been saved.
    contract.restart(h)
    followup = contract.project(h, pid).task(followup_id)
    assert followup.followup["source_attempt"] == source_result["session_id"]
    selected_manifest = deepcopy(followup.followup["source_manifest"])
    assert len(selected_manifest) == 1, "HARNESS_EXPECTED_ONE_HOST_REPORT_SNAPSHOT"
    read_path = "source/" + selected_manifest[0]["path"]
    read_id = "actual-selected-version-read"

    def after_actual_read(messages, _tools):
        # read_file returns small UTF-8 files as raw text, unlike the JSON action
        # results consumed by contract.tool_result. Inspect the actual tool row.
        read_rows = [m for m in messages if m.get("role") == "tool" and m.get("tool_call_id") == read_id]
        assert len(read_rows) == 1, "HARNESS_SOURCE_READ_RESULT_MISSING"
        content = read_rows[0].get("content")
        assert isinstance(content, str) and "合成任务回复。" in content, "HARNESS_SOURCE_READ_FAILED"
        if kind == "review":
            reply = json.dumps({"verdict": "pass", "checks": [{"criterion": CRITERION,
                "method": "inspection", "expected": "登记说明正文非空", "observed": "读取到合成任务回复正文",
                "evidence_ids": [read_id]}], "findings": []}, ensure_ascii=False)
        else:
            reply = "# 整理后的说明\n\n合成任务回复。"
        return contract.AssistantTurn(text=reply, finish_reason="stop")

    provider = h["provider"]
    assert not provider.queue and not provider.inputs
    provider.queue = [contract.call("read_file", {"path": read_path}, read_id), after_actual_read]
    result = asyncio.run(h["manager"].run_project_task(pid, followup_id, frm="user"))
    observations = {"classification": "SCRIPTED_FIRST_HOP_PREPARED_INPUT_NOT_MODEL_OR_HUMAN_ACCEPTANCE",
        "kind": kind, "stage": "followup_runtime_returned_before_target_assertions",
        "project_id": pid, "source_task_id": source_id, "followup_task_id": followup_id,
        "selected_source_row": deepcopy(selected_row), "other_row": deepcopy(other_rows[0]),
        "source_real_claim": deepcopy(frozen["source_task"]["runs"][-1]),
        "source_report": deepcopy(frozen["source_task"]["report"]),
        "source_actual_user_payloads": [m for m in source_request if m.get("role") == "user"],
        "actual_followup_provider_inputs": deepcopy(provider.inputs),
        "followup_result": outcome_fields(result), "cold_rebuilt_before_followup_run": True,
        "formal_approval_count": len(h["approvals"])}
    observe(h, observations)
    assert result.get("ok") and result.get("run_once"), ("HARNESS_FOLLOWUP_RUN_FAILED", outcome_fields(result))
    assert result["delivery"]["status"] == "registered", "HARNESS_FOLLOWUP_DELIVERY_NOT_REGISTERED"
    assert not provider.queue and len(provider.inputs) == 2, "HARNESS_FOLLOWUP_PROVIDER_SEQUENCE"
    fresh = contract.project(h, pid)
    # A real independent review legitimately updates source.review; preserve the
    # original work/attempt/report instead of forbidding that existing behavior.
    for key in ("instructions", "assignee", "status", "runs", "report", "supplements"):
        assert fresh.task(source_id).to_dict()[key] == frozen["source_task"][key], "SOURCE_VERSION_WAS_REWRITTEN"
    if kind == "review":
        assessment = fresh.task(followup_id).runs[-1]["review"]
        assert assessment["evidence_linked"] and assessment["accepted"] is False
    assert fresh.task(other_id).to_dict() == frozen["other_task"], "OTHER_TASK_WAS_REWRITTEN"
    assert h["manager"].session_store.load(selected["sid"]).messages == frozen["contact_messages"]
    for fact in frozen["source_artifacts"]:
        data = Path(fact["path"]).read_bytes()
        assert len(data) == fact["bytes"] and hashlib.sha256(data).hexdigest() == fact["sha256"]
    request = provider.inputs[0]
    user_payloads = [m for m in request if m.get("role") == "user"]
    rendered = json.dumps(user_payloads, ensure_ascii=False)
    observations.update(stage="source_preserved_and_runtime_completed_before_target_assertions",
                        actual_first_followup_user_payloads=deepcopy(user_payloads))
    observe(h, observations)
    assert contract.ORIGINAL in rendered, "HARNESS_ORIGINAL_SOURCE_GOAL_MISSING"
    if kind == "revision":
        assert FEEDBACK in rendered, "HARNESS_REVISION_FEEDBACK_MISSING"
    for forbidden in (PRIVATE, OTHER_QUOTE, other_rows[0]["id"], other_source["turn"]):
        assert forbidden not in rendered, "TARGET_UNSELECTED_REQUIREMENT_LEAKED"
    assert contract.UPDATE in rendered, "TARGET_SELECTED_SOURCE_QUOTE_MISSING"
    for anchor in (selected_row["id"], selected["sid"], selected["turn"]):
        assert anchor in rendered, "TARGET_SELECTED_SOURCE_PROVENANCE_MISSING"
    observations["stage"] = "all_first_hop_behavior_assertions_passed"
    observe(h, observations)
