"""Offline task instruction claim, tool-effect and legacy history boundaries."""
import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import test_member_task_supplement_continuation as chain

contract = chain.contract
harness = contract.harness
FEEDBACK = "只整理段落，保留这次明确选择的版本。"


def followup(h, monkeypatch, label):
    facts = chain.seed(h, monkeypatch)
    tid, _, _ = chain.create(h, facts, facts["source_id"], "revision", facts["author"], label, FEEDBACK)
    return facts, tid


def observation(h, label, **data):
    (h["tmp"] / (label + ".json")).write_text(json.dumps({
        "classification": "OFFLINE_TMP_BOUNDARY_NOT_NATURAL_MODEL_ACCEPTANCE", **data,
    }, ensure_ascii=False, indent=2) + "\n")


def test_changed_task_instructions_between_prompt_and_claim_refuse_without_side_effect(harness, monkeypatch):
    h = harness
    facts, tid = followup(h, monkeypatch, "task-spec-claim-race")
    pid = facts["pid"]
    manager = h["manager"]
    service = manager.project_service()
    source_before = chain.preserved(h, pid, [facts["source_id"], facts["other_id"]])
    task_before = contract.project(h, pid).task(tid)
    assert task_before.instructions == FEEDBACK and not task_before.runs
    provider_before = len(h["provider"].inputs)
    h["provider"].queue = [contract.AssistantTurn(text="unexpected dispatch", finish_reason="stop")]
    original_try = manager.try_mark_running
    injections = []

    def after_prompt(sid):
        accepted = original_try(sid)
        if accepted and sid.startswith(f"{pid}#{facts['author']}#{tid}#"):
            assert not injections, "HARNESS_INJECTION_REPEATED"
            with service.store.execution_lock(pid):
                project = service.store.get(pid)
                project.task(tid).instructions = "已经被另一写者改变的当前反馈。"
                service.store.save(project, expect_revision=project.revision)
            injections.append(service.store.path_for(pid).read_bytes())
        return accepted

    monkeypatch.setattr(manager, "try_mark_running", after_prompt)
    result = asyncio.run(manager.run_project_task(pid, tid, frm="user"))
    observation(h, "claim-task-spec-race", outcome=chain.outcome(result), injections=len(injections),
                provider_delta=len(h["provider"].inputs) - provider_before)
    assert len(injections) == 1, "HARNESS_POST_PROMPT_INJECTION_NOT_REACHED"
    assert result.get("ok") is False and result.get("run_once") is False, "TARGET_CHANGED_CURRENT_TASK_WAS_CLAIMED"
    assert result.get("error") == "project_task_instructions_claim_changed", "TARGET_WRONG_REFUSAL_BOUNDARY"
    assert len(h["provider"].inputs) == provider_before and len(h["provider"].queue) == 1
    assert service.store.path_for(pid).read_bytes() == injections[0], "TARGET_REFUSAL_CHANGED_PROJECT"
    fresh = contract.project(h, pid).task(tid)
    assert fresh.status == "queued" and fresh.runs == []
    chain.assert_preserved(h, pid, source_before)


def test_changed_task_instructions_during_tool_turn_refuse_write_before_side_effect(harness, monkeypatch):
    h = harness
    facts, tid = followup(h, monkeypatch, "task-spec-tool-mutation")
    pid = facts["pid"]
    service = h["manager"].project_service()
    before = chain.preserved(h, pid, [facts["source_id"], facts["other_id"]])
    task = contract.project(h, pid).task(tid)
    entry = task.followup["source_manifest"][0]
    actual_source = next(a for a in contract.project(h, pid).artifacts if a.id == entry["artifact_id"])
    source_bytes = Path(actual_source.path).read_bytes()
    assert hashlib.sha256(source_bytes).hexdigest() == entry["sha256"]
    injections = []
    read_id = "task-spec-source-read"
    write_id = "task-spec-denied-write"

    def after_actual_read(messages, _tools):
        reads = [m for m in messages if m.get("role") == "tool" and m.get("tool_call_id") == read_id]
        assert len(reads) == 1 and source_bytes.decode() in reads[0].get("content", ""), "HARNESS_SOURCE_NOT_READ"
        with service.store.execution_lock(pid):
            project = service.store.get(pid)
            current = project.task(tid)
            assert current.status == "running" and current.runs[-1]["input_task_spec"]["instructions"] == FEEDBACK
            current.instructions = "工具在途时被篡改的反馈。"
            service.store.save(project, expect_revision=project.revision)
            injections.append(current.runs[-1]["session_id"])
        return contract.call("write_file", {"path": "work/must-not-exist.md", "content": "FORBIDDEN_SIDE_EFFECT"}, write_id)

    provider = h["provider"]
    start = len(provider.inputs)
    provider.queue = [contract.call("read_file", {"path": "source/" + entry["path"]}, read_id),
                      after_actual_read, contract.AssistantTurn(text="合成结束。", finish_reason="stop")]
    result = asyncio.run(h["manager"].run_project_task(pid, tid, frm="user"))
    assert len(injections) == 1, "HARNESS_TOOL_MUTATION_NOT_REACHED"
    ws = service.store.root.absolute() / ".followups" / pid / tid / injections[0].split("#")[-1]
    requests = deepcopy(provider.inputs[start:])
    engine = h["manager"]._engines.get(injections[0])
    messages = deepcopy(engine.messages) if engine is not None else []
    observation(h, "tool-task-spec-mutation", outcome=chain.outcome(result), requests=requests, messages=messages,
                forbidden_file_exists=(ws / "work/must-not-exist.md").exists())
    # The authority envelope raises before a write tool starts. Its exception
    # may end engine.run directly, without another provider request/tool reply.
    assert result.get("ok") is False and result.get("run_once") is True
    assert result.get("error") == "project_followup_instructions_changed", "TARGET_TOOL_DID_NOT_REACH_SPEC_VALIDATOR"
    assert write_id in json.dumps(messages, ensure_ascii=False), "HARNESS_ACTUAL_WRITE_PROPOSAL_NOT_SAVED"
    assert not (ws / "work/must-not-exist.md").exists(), "TARGET_TOOL_MUTATED_AFTER_INSTRUCTIONS_CHANGED"
    assert contract.project(h, pid).task(tid).status != "reported", "TARGET_DRIFTED_TASK_REGISTERED_REPORT"
    chain.assert_preserved(h, pid, before)


def test_legacy_absent_snapshot_stays_incomplete_then_new_attempt_preserves_its_own_spec(harness, monkeypatch):
    h = harness
    facts = chain.seed(h, monkeypatch)
    pid, source_id = facts["pid"], facts["source_id"]
    service = h["manager"].project_service()
    # Explicit synthetic legacy projection, not a claim about historical user bytes.
    with service.store.execution_lock(pid):
        project = service.store.get(pid)
        old = project.task(source_id).runs[-1]
        assert old["input_task_spec"]["instructions"] == contract.ORIGINAL
        old.pop("input_task_spec"); old.pop("input_task_spec_sha256")
        service.store.save(project, expect_revision=project.revision)
    before = chain.preserved(h, pid, [source_id, facts["other_id"]])
    tid, _, _ = chain.create(h, facts, source_id, "revision", facts["author"], "task-spec-legacy-incomplete", FEEDBACK)
    task = contract.project(h, pid).task(tid)
    assert task.followup["source_task_specs"] == [] and task.followup["source_task_specs_complete"] is False
    contract.restart(h)
    payload = chain.run_followup(h, facts, tid, "legacy-incomplete")
    assert "旧记录的任务说明历史不完整" in payload and contract.ORIGINAL in payload
    chain.assert_original_quote(payload, facts, "LEGACY_COMPATIBILITY")
    current = contract.project(h, pid).task(tid)
    own = current.runs[-1]["input_task_spec"]
    assert own["instructions"] == FEEDBACK and own["attempt"] == current.report["attempt"]
    assert current.runs[-1]["source_input_task_specs_complete"] is False
    next_id, _, _ = chain.create(h, facts, tid, "review", facts["checker"], "task-spec-after-legacy")
    link = contract.project(h, pid).task(next_id).followup
    assert link["source_task_specs"] == [own] and link["source_task_specs_complete"] is False
    observation(h, "legacy-to-new-task-spec", source_link=task.followup, own_snapshot=own, successor_link=link)
    chain.assert_preserved(h, pid, before)
