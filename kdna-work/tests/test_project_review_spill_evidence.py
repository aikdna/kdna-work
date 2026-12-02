"""Host spill producer to ordinary review evidence; no model or external service.

The executor in the delivery fixture returns a scripted result. These controls
verify attribution and recovery plumbing, not the correctness of a calculation
or human acceptance. Compatibility kwargs keep baseline negatives behavioral.
"""
import asyncio
from copy import deepcopy
import hashlib
import inspect
import json
import os
from pathlib import Path

import pytest

from coworker.assistant_project_review import assessment
from coworker.engine import TurnEngine
from coworker.providers import AssistantTurn, ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.spill import read_spilled, spill_root_for
from test_project_task_role_boundary import MemoryProvider, setup_project, close_engines, task_prompt


SID = "p123456789abc#member-b#task-review#123456789abc"
COMMAND = "python3 scratch/check_budget.py"
SOURCE = "核对全部材料\r\n" * 350
OUTPUT = "12/18/19/20 checked; exit=0\r\n" * 180


def producer(root, *, truncate=False):
    # Use the production method without constructing a provider or executor.
    engine = object.__new__(TurnEngine)
    # A synthetic result must not impersonate the built-in shell closure.
    engine.registry = ToolRegistry()
    engine.tool_spill_root = root
    engine.truncate_layer = truncate
    engine.edit_diagnostics = False
    engine.edit_diagnostics_project_check = False
    engine._audit = lambda *args, **kwargs: None
    engine._audit_turn_event = lambda *args, **kwargs: None
    return engine


def call_message(call_id, name, arguments):
    return {"role": "assistant", "tool_calls": [{"id": call_id, "function": {
        "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}]}


def pair(engine, call_id, name, arguments, result, *, status="ok"):
    call = ToolCall(call_id, name, arguments)
    return [call_message(call_id, name, arguments), engine._tool_result_message(call, result, status=status)]


def reply(*ids, method="execution", verdict="pass"):
    return json.dumps({"verdict": verdict, "checks": [{"criterion": "内容与计算有依据",
        "method": method, "expected": "材料及计算", "observed": "本轮观察", "evidence_ids": list(ids)}],
        "findings": []}, ensure_ascii=False)


def assess(text, messages, source, manifest, root, **kwargs):
    # The frozen baseline lacks spill_root. Do not hide its regression behind
    # a new-keyword TypeError when the parent runs negative controls.
    if "spill_root" in inspect.signature(assessment).parameters:
        kwargs["spill_root"] = root
    return assessment(text, messages, source=source, manifest=manifest,
                      criteria=["内容与计算有依据"], require_evidence=True, **kwargs)


def case(tmp_path, *, source_body="actual short source", truncate=False, command_result=None):
    base = tmp_path.resolve()
    root = spill_root_for(base / "state" / "tool-spill", SID)
    engine = producer(root, truncate=truncate)
    source = base / "review" / "source"; source.mkdir(parents=True)
    (source / "report.md").write_bytes(source_body.encode("utf-8"))
    manifest = [{"path": "report.md", "bytes": len(source_body.encode("utf-8")),
                 "sha256": hashlib.sha256(source_body.encode("utf-8")).hexdigest()}]
    messages = pair(engine, "source-id", "read_file", {"path": "source/report.md"}, source_body)
    result = command_result if command_result is not None else {
        "command": COMMAND, "exit_code": 0, "timed_out": False, "output": OUTPUT}
    messages += pair(engine, "command-id", "run_shell", {"command": COMMAND}, result)
    return engine, source, manifest, messages, root


def retrieve(engine, original, *, starts=None, maximum=20000):
    meta = original.get("_spill") or original.get("_truncated")
    pages, cursor = [], 0
    while True:
        index = len(pages) // 2
        start = starts[index] if starts is not None else cursor
        args = {"locator": meta["locator"], "start": start, "max_chars": maximum}
        page = read_spilled(meta["locator"], root=engine.tool_spill_root, start=start, max_chars=maximum)
        pages += pair(engine, f"readback-{index}", "read_tool_output", args, page)
        if starts is not None:
            if index + 1 == len(starts):
                break
        elif not page.get("has_more"):
            break
        cursor = page["next_start"]
    return pages


@pytest.mark.parametrize("truncate", [False, True])
def test_real_producer_full_binding_and_original_id_restore_success(tmp_path, truncate):
    output = "计算✓\r\n" * (12000 if truncate else 500)
    engine, source, manifest, messages, root = case(tmp_path, truncate=truncate,
        command_result={"command": COMMAND, "exit_code": 0, "timed_out": False, "output": output})
    message = messages[-1]; meta = message.get("_spill") or message.get("_truncated")
    raw = Path(meta["path"]).read_bytes()
    assert meta.get("sha256") == hashlib.sha256(raw).hexdigest()
    assert meta.get("bytes") == len(raw) and meta.get("total_chars") == len(raw.decode("utf-8"))
    assert meta.get("tool_call_id") == "command-id"
    assert 'Original evidence_call_id: "command-id"' in message["content"]
    assert "locator only retrieves" in message["content"]
    messages += retrieve(engine, message)
    # Canonical JSON round trip preserves host metadata; no transcript rewrite.
    messages = json.loads(json.dumps(messages, ensure_ascii=False))
    result = assess(reply("source-id", "command-id"), messages, source, manifest, root)
    assert result["evidence_linked"] and result["verdict"] == "assessment_recorded"
    assert result["validation_commands"] == [COMMAND]
    assert result["evidence"]["command-id"]["output"] == output[:2000]
    assert set(result["evidence"]) == {"source-id", "command-id"}
    assert not result["accepted"] and not result["machine_verified"]


@pytest.mark.parametrize("reference", ["locator", "scratch", "readback"])
def test_locator_scratch_and_retrieval_id_cannot_replace_execution_id(tmp_path, reference):
    engine, source, manifest, messages, root = case(tmp_path)
    original = messages[-1]; messages += retrieve(engine, original)
    bad_id = {"locator": original["_spill"]["locator"], "scratch": "scratch/result.txt",
              "readback": "readback-0"}[reference]
    result = assess(reply("source-id", bad_id), messages, source, manifest, root)
    assert not result["evidence_linked"] and result["link_reason"] == "unresolved_evidence"
    assert "command-id" in result["evidence"] and bad_id not in result["evidence"]


def test_same_result_digest_keeps_two_real_command_ids_and_exact_duplicate_is_once(tmp_path):
    engine, source, manifest, messages, root = case(tmp_path)
    original = deepcopy(messages[-1])
    result = {"command": COMMAND, "exit_code": 0, "timed_out": False, "output": OUTPUT}
    messages += [deepcopy(original)]
    messages += pair(engine, "second-command-id", "run_shell", {"command": COMMAND}, result)
    assert original["_spill"]["locator"] == messages[-1]["_spill"]["locator"]
    result = assess(reply("source-id", "command-id", "second-command-id"), messages, source, manifest, root)
    assert result["evidence_linked"] and result["validation_commands"] == [COMMAND, COMMAND]
    assert {key for key, value in result["evidence"].items() if value["kind"] == "command"} == {
        "command-id", "second-command-id"}


@pytest.mark.parametrize("mutation", ["missing", "legacy", "sha", "bytes", "chars", "binding",
    "locator", "other_session", "cross_root", "leaf_symlink", "directory_symlink", "directory", "fifo",
    "oversized", "ambiguous_call", "ambiguous_result", "nonassistant_call", "untrusted_content"])
def test_unsafe_or_ambiguous_spill_never_becomes_command_evidence(tmp_path, mutation):
    engine, source, manifest, messages, root = case(tmp_path)
    message = messages[-1]; meta = message["_spill"]; path = Path(meta["path"])
    if mutation == "missing":
        path.unlink()
    elif mutation == "legacy":
        meta.pop("sha256", None)
    elif mutation == "sha":
        digest = meta.get("sha256", hashlib.sha256(path.read_bytes()).hexdigest())
        meta["sha256"] = digest[:16] + ("0" if digest[16] != "0" else "1") + digest[17:]
    elif mutation == "bytes":
        meta["bytes"] = len(path.read_bytes()) + 1
    elif mutation == "chars":
        meta["total_chars"] += 1
    elif mutation == "binding":
        meta["tool_call_id"] = "different-call"
    elif mutation == "locator":
        meta["locator"] = "spill:../outside"
    elif mutation == "other_session":
        other = spill_root_for(root.parent, "different-session"); other.mkdir()
        copied = other / path.name; copied.write_bytes(path.read_bytes()); meta["path"] = str(copied)
    elif mutation == "cross_root":
        copied = tmp_path.resolve() / "cold-copy" / root.name; copied.mkdir(parents=True)
        (copied / path.name).write_bytes(path.read_bytes()); root = copied
    elif mutation == "leaf_symlink":
        outside = tmp_path.resolve() / "outside.txt"; outside.write_bytes(path.read_bytes())
        path.unlink(); path.symlink_to(outside)
    elif mutation == "directory_symlink":
        moved = root.with_name(root.name + "-moved"); root.rename(moved); root.symlink_to(moved, target_is_directory=True)
    elif mutation == "directory":
        path.unlink(); path.mkdir()
    elif mutation == "fifo":
        path.unlink(); os.mkfifo(path)
    elif mutation == "oversized":
        data = path.read_bytes() + b"x" * (1024 * 1024)
        path.unlink(); digest = hashlib.sha256(data).hexdigest(); meta.update(
            locator="spill:" + digest[:16], path=str(root / (digest[:16] + ".txt")),
            sha256=digest, bytes=len(data), total_chars=len(data))
        Path(meta["path"]).write_bytes(data)
    elif mutation == "ambiguous_call":
        messages.insert(0, deepcopy(messages[-2]))
    elif mutation == "ambiguous_result":
        conflict = deepcopy(message); conflict["content"] = "conflicting receipt"; messages += [conflict]
    elif mutation == "nonassistant_call":
        messages[-2]["role"] = "user"
    elif mutation == "untrusted_content":
        # A tool's result dictionary cannot inject a host sidecar.
        message["content"] = json.dumps({"_spill": deepcopy(meta), "output": "invented"})
        message.pop("_spill")
    result = assess(reply("source-id", "command-id"), messages, source, manifest, root)
    assert "command-id" not in result["evidence"]
    assert result["validation_commands"] == [] and not result["evidence_linked"]
    assert all("/" not in reason for reason in result.get("evidence_failures", {}).values())


@pytest.mark.parametrize("mutation", ["command", "exit", "timeout", "error", "refused", "bool_exit"])
def test_restored_receipt_requires_exact_foreground_success(tmp_path, mutation):
    receipt = {"command": COMMAND, "exit_code": 0, "timed_out": False, "output": OUTPUT}
    if mutation == "command": receipt["command"] += " --different"
    if mutation == "exit": receipt["exit_code"] = 1
    if mutation == "timeout": receipt["timed_out"] = True
    if mutation == "error": receipt["error"] = "not executed"
    if mutation == "bool_exit": receipt["exit_code"] = False
    engine, source, manifest, messages, root = case(tmp_path, command_result=receipt)
    if mutation == "refused": messages[-1]["_display"]["tool_status"] = "refused"
    result = assess(reply("source-id", "command-id"), messages, source, manifest, root)
    assert "command-id" not in result["evidence"] and not result["evidence_linked"]


@pytest.mark.parametrize("mode", ["inline", "cached_inline", "cached_spill"])
def test_inline_and_legitimate_cached_results_keep_their_own_id(tmp_path, mode):
    receipt = {"command": COMMAND, "exit_code": 0, "output": OUTPUT if mode == "cached_spill" else "ok"}
    _engine, source, manifest, messages, root = case(tmp_path, command_result=receipt)
    if mode != "inline": messages[-1]["_display"]["cached"] = True
    result = assess(reply("source-id", "command-id"), messages, source, manifest, root)
    assert result["evidence_linked"] and result["validation_commands"] == [COMMAND]


@pytest.mark.parametrize("mode", ["complete", "none", "partial", "gap", "conflict", "before_source", "source_slice"])
def test_spilled_source_requires_actual_complete_readback_of_the_complete_version(tmp_path, mode):
    engine, source, manifest, messages, root = case(tmp_path, source_body=SOURCE)
    original = messages[1]
    pages = retrieve(engine, original, maximum=1000)
    if mode == "none": pages = []
    if mode == "partial": pages = pages[:2]
    if mode == "gap": pages = pages[2:]
    if mode == "conflict":
        bad = deepcopy(pages[1]); bad["content"] = json.dumps({"error": "conflicting readback"}); pages += [bad]
    if mode == "source_slice":
        # It genuinely retrieved this byte page, not the complete source version.
        original = engine._tool_result_message(ToolCall("source-id", "read_file", {"path": "source/report.md"}),
            {"content": SOURCE[:2200], "start_byte": 0, "end_byte": 5500, "total_bytes": manifest[0]["bytes"], "has_more": True})
        messages[1] = original; pages = retrieve(engine, original)
    messages = pages + messages if mode == "before_source" else messages[:2] + pages + messages[2:]
    result = assess(reply("source-id", "command-id"), messages, source, manifest, root)
    assert result["evidence_linked"] is (mode == "complete")
    assert ("source-id" in result["evidence"]) is (mode == "complete")
    assert "command-id" in result["evidence"]


@pytest.mark.parametrize("source_body", [SOURCE, json.dumps({"error": "source data", "content": "", "padding": SOURCE}, ensure_ascii=False)])
def test_raw_and_reader_envelope_source_bytes_match_the_manifest(tmp_path, source_body):
    engine, source, manifest, messages, root = case(tmp_path, source_body=source_body)
    # Use the real small-file raw return first, then a full byte-reader envelope.
    for envelope in (False, True):
        observed = {"content": source_body, "start_byte": 0, "end_byte": manifest[0]["bytes"],
                    "total_bytes": manifest[0]["bytes"], "has_more": False} if envelope else source_body
        original = engine._tool_result_message(ToolCall("source-id", "read_file", {"path": "source/report.md"}), observed)
        actual = messages[:1] + [original] + retrieve(engine, original, maximum=1000) + messages[2:]
        result = assess(reply("source-id", "command-id"), actual, source, manifest, root)
        assert result["evidence_linked"] and result["source_reads"] == ["report.md"]


def test_total_recovered_bytes_are_bounded_before_the_next_disk_read(tmp_path):
    engine, source, manifest, messages, root = case(tmp_path)
    messages = messages[:2]
    ids = []
    for index in range(6):
        key = f"large-command-{index}"; ids.append(key)
        command = COMMAND + f" --case={index}"
        messages += pair(engine, key, "run_shell", {"command": command}, {
            "command": command, "exit_code": 0, "output": "x" * 900000})
    result = assess(reply("source-id", *ids[:4]), messages, source, manifest, root)
    assert result["evidence_linked"] and len(result["validation_commands"]) == 4
    assert ids[4] not in result["evidence"] and ids[5] not in result["evidence"]


def test_malformed_and_refused_record_ids_do_not_crash_or_supply_evidence(tmp_path):
    _engine, source, manifest, messages, root = case(tmp_path)
    messages += [
        {"role": "assistant", "tool_calls": [{"id": "command-id", "function": {"name": "run_shell", "arguments": "{broken"}}]},
        {"role": "tool", "tool_call_id": ["bad"], "_display": {"tool_status": "refused"}, "content": "{}"},
        {"role": "tool", "tool_call_id": {"bad": True}, "_display": {"tool_status": "ok"}, "content": "{}"},
    ]
    result = assess(reply("source-id", "command-id"), messages, source, manifest, root)
    assert "command-id" not in result["evidence"] and not result["evidence_linked"]


def test_managed_caller_without_opt_in_keeps_previous_inline_handling(tmp_path):
    _engine, source, manifest, messages, _root = case(tmp_path, source_body=SOURCE)
    result = assessment(reply("source-id", method="inspection"), messages, source=source, manifest=manifest,
        criteria=["内容与计算有依据"], require_evidence=True)
    assert result["source_reads"] == ["report.md"] and result["validation_commands"] == []
    assert "command-id" not in result["evidence"]


def test_real_ordinary_delivery_collects_only_this_session_and_keeps_old_records(tmp_path, monkeypatch):
    from test_project_authority import Executor
    class ScriptedExecutor(Executor):
        def binding_cwd(self): return self.workspace
        def environment(self): return {}
        def run(self, command, timeout=None):
            self.check()
            return {"command": command, "exit_code": 0, "timed_out": False, "output": OUTPUT}
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", ScriptedExecutor)
    # The actual text reader normalizes CRLF; use its LF representation here.
    # The producer controls above separately exercise exact CRLF spill bytes.
    production_source = SOURCE.replace("\r\n", "\n")
    provider = MemoryProvider([
        AssistantTurn(tool_calls=[ToolCall("author-write", "write_file", {"path": "budget.md", "content": production_source})]),
        AssistantTurn(text="[Budget](artifact:budget.md)", finish_reason="stop"),
    ])
    manager, pid, aid, bid, _ = setup_project(tmp_path, monkeypatch, provider)
    try:
        assert asyncio.run(manager.run_project_task(pid, aid))["ok"]
        service = manager.project_service(); project = service.store.get(pid); old = deepcopy(project.task(aid))
        task = service.create_followup(pid, aid, kind="review", request_id="spill-review-one",
            source_attempt=old.report["attempt"], source_report_sha256=service.source_report_digest(old.report),
            artifact_ids=list(old.report["artifacts"]), assignee=project.task(bid).assignee)["task"]
        source_locator = "spill:" + hashlib.sha256(production_source.encode("utf-8")).hexdigest()[:16]
        receipt = json.dumps({"command": COMMAND, "exit_code": 0, "timed_out": False, "output": OUTPUT}, ensure_ascii=False)
        command_locator = "spill:" + hashlib.sha256(receipt.encode("utf-8")).hexdigest()[:16]
        provider.turns += [
            AssistantTurn(tool_calls=[ToolCall("source-id", "read_file", {"path": "source/budget.md"})]),
            AssistantTurn(tool_calls=[ToolCall("source-readback", "read_tool_output", {"locator": source_locator})]),
            AssistantTurn(tool_calls=[ToolCall("command-id", "run_shell", {"command": COMMAND})]),
            AssistantTurn(tool_calls=[ToolCall("command-readback", "read_tool_output", {"locator": command_locator})]),
            AssistantTurn(text=json.dumps({"verdict": "fail", "checks": [{"criterion": criterion,
                "method": "execution", "expected": "材料及计算", "observed": "实际读回", "evidence_ids": ["source-id", "command-id"]}
                for criterion in task.criteria], "findings": ["待修改"]}, ensure_ascii=False), finish_reason="stop"),
        ]
        outcome = asyncio.run(manager.run_project_task(pid, task.id))
        assert outcome["ok"] and outcome["delivery"]["status"] == "registered", outcome
        fresh = service.store.get(pid); reviewed = fresh.task(task.id); review = reviewed.runs[-1]["review"]
        assert review["evidence_linked"] and review["verdict"] == "needs_work"
        assert not review["accepted"] and not review["machine_verified"]
        assert reviewed.review == review and reviewed.report["author"] == reviewed.assignee
        assert reviewed.report["attempt"] == review["reviewer_session"] == outcome["session_id"]
        assert fresh.task(aid).report == old.report and fresh.task(aid).runs == old.runs
        assert fresh.task(aid).review["review_task_id"] == task.id and fresh.task(bid).runs == []
        assert len(provider.requests) == 7 and not provider.turns
        prompt = task_prompt(provider.requests[-1])
        assert "spill: 定位符" in prompt and "原 tool_call_id" in prompt and "完整读回" in prompt
        engine = manager._engines[outcome["session_id"]]
        canonical_path = manager.session_store.conv_dir / (outcome["session_id"] + ".jsonl")
        canonical_bytes = canonical_path.read_bytes()
        canonical = [json.loads(line) for line in canonical_bytes.splitlines() if line.strip()]
        turn = next(m["_project_delivery"] for m in canonical if "_project_delivery" in m)
        assert turn["state"] == "registered" and turn["audit_status"] == "complete"
        assert turn["raw_final_text"] == review["detail"]
        root = spill_root_for(manager.data_dir / "tool-spill", outcome["session_id"])
        source = service.store.root / ".followups" / pid / task.id / outcome["session_id"].split("#")[-1] / "source"
        # Re-read the same cold canonical records and exact root. No additional
        # engine turn, state rewrite, or historical metadata upgrade is needed.
        checkpoint = service.store.get(pid).storage_dict()
        cold = assessment(review["detail"], canonical, source=source, manifest=task.followup["source_manifest"],
            criteria=task.criteria, require_evidence=True,
            **({"spill_root": root} if "spill_root" in inspect.signature(assessment).parameters else {}))
        assert cold["evidence_linked"] and cold["validation_commands"] == [COMMAND]
        assert service.store.get(pid).storage_dict() == checkpoint
        assert canonical_path.read_bytes() == canonical_bytes
    finally:
        close_engines(manager)
