"""Host turn identity and durable delivery facts; scripted providers, no services/model I/O."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from coworker.tools import schema as ai
import pytest

from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.events import Event, EventType
from coworker.permissions import PermissionEngine
from coworker.provenance import ProvenanceLedger, WriteRecord
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry


SID = "p0123456789ab#member-a#conversation"
TURN = "1" * 32
NEXT = "2" * 32


def _source(turn_id=TURN, *, sid=SID, kind="member_conversation", task_id=""):
    return {"source_turn_id": turn_id, "project_id": "p0123456789ab",
            "member_id": "member-a", "source_session_id": sid,
            "source_kind": kind, "task_id": task_id}


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self.turns = list(turns)
        self.requests = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.requests.append(deepcopy(messages))
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn

    def capabilities(self, model):
        return ModelCapabilities()


async def _approve(_request):
    return ApprovalOutcome.ONCE


def _write(path, content, call="write-one"):
    return AssistantTurn(tool_calls=[ToolCall(id=call, name="write_file",
                                             arguments={"path": path, "content": content})])


def _engine(tmp_path, turns, *, sid=SID, approver=_approve, max_iterations=12):
    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(tmp_path), allow_write=True))
    engine = TurnEngine(provider=ScriptedProvider(turns), registry=registry,
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model="scripted", approver=approver, max_iterations=max_iterations)
    engine.audit_context = {"session_id": sid}
    engine.provenance = ProvenanceLedger(session_id=sid, root=tmp_path / "ledger")
    return engine


async def _consume(events):
    return [event async for event in events]


def _run(engine, source=None, text="Make a note"):
    return asyncio.run(_consume(engine.run(text, project_delivery=source or _source())))


def _writes(engine, turn_id=TURN):
    turn = engine.project_delivery_turn(turn_id)
    return engine.provenance.durable_writes_for_turn(
        session_id=turn["source_session_id"], source_turn_id=turn_id,
        start_write_step=turn["start_write_step"], end_write_step=turn["end_write_step"])


def test_turn_start_contains_serializable_anchor_before_any_provider_request(tmp_path):
    engine = _engine(tmp_path, [AssistantTurn(text="unused")])
    content = [{"type": "text", "text": "literal input"},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64,eA=="}}]

    async def scenario():
        events = engine.run(content, project_delivery=_source())
        assert (await anext(events)).type is EventType.TURN_START
        saved = json.loads(json.dumps(engine.messages))
        assert saved[0]["content"] == content
        assert saved[0]["_project_delivery"]["state"] == "started"
        assert saved[0]["_project_delivery"]["start_write_step"] == 0
        assert engine.provider.requests == []
        await events.aclose()  # Simulates failed host persistence: no model request.

    asyncio.run(scenario())
    assert engine.project_delivery_turn(TURN)["terminal_status"] != "completed"
    assert engine.provider.requests == []


def test_raw_final_is_not_annotation_or_pre_steering_answer(tmp_path):
    engine = _engine(tmp_path, [AssistantTurn(text="first answer"),
                               AssistantTurn(text="Only explain the material.")])
    engine.answer_auditor = lambda text: (text + "\n[auto inventory](artifact:notes.md)", {"checked": True})
    engine.queue_steering("Please just explain")
    events = _run(engine)
    turn = engine.project_delivery_turn(TURN)
    assert events[-1].data["status"] == "completed"
    assert turn["raw_final_text"] == "Only explain the material."
    assert "artifact:" not in turn["raw_final_text"]
    assert "artifact:" in engine.messages[-1]["content"]  # Existing display remains.
    assert len([m for m in engine.messages if m.get("role") == "user"]) == 2
    assert sum("_project_delivery" in m for m in engine.messages) == 1
    steering = [m for m in engine.messages if m.get("role") == "user"][-1]
    assert steering["_project_delivery_turn_id"] == TURN
    assert all("_project_delivery" not in m for request in engine.provider.requests for m in request)
    assert all("_project_delivery_turn_id" not in m for request in engine.provider.requests for m in request)
    assert all("_project_delivery" not in m for m in engine._outbound_messages())
    assert all("_project_delivery_turn_id" not in m for m in engine._outbound_messages())


@pytest.mark.parametrize("prior_turn", [False, True])
def test_steering_without_active_project_execution_has_no_host_reference(tmp_path, prior_turn):
    engine = _engine(tmp_path, [AssistantTurn(text="finished")])
    if prior_turn:
        _run(engine)
    engine.queue_steering("unbound message")
    engine._inject_steering()
    assert engine.messages[-1]["content"] == "unbound message"
    assert "_project_delivery_turn_id" not in engine.messages[-1]
    assert "_project_delivery" not in engine.messages[-1]


def test_writes_remain_queryable_by_original_turn_after_same_path_next_turn(tmp_path):
    engine = _engine(tmp_path, [_write("notes.md", "first"), AssistantTurn(text="[note](artifact:notes.md)"),
                               _write("notes.md", "second", "write-two"), AssistantTurn(text="[note](artifact:notes.md)")])
    _run(engine)
    first = engine.project_delivery_turn(TURN)
    _run(engine, _source(NEXT))
    second = engine.project_delivery_turn(NEXT)
    assert first["start_write_step"] == 0 < first["end_write_step"] <= second["start_write_step"]
    assert second["end_write_step"] > second["start_write_step"]
    old = _writes(engine)["writes"]
    new = _writes(engine, NEXT)["writes"]
    assert len(old) == len(new) == 1
    assert old[0]["sha256"] == "sha256:" + hashlib.sha256(b"first").hexdigest()
    assert new[0]["sha256"] == "sha256:" + hashlib.sha256(b"second").hexdigest()
    assert first["raw_final_text"] == engine.project_delivery_turn(TURN)["raw_final_text"]


def test_retry_restores_original_identity_and_includes_pre_error_writes(tmp_path):
    engine = _engine(tmp_path, [_write("first.md", "first"), RuntimeError("synthetic provider interruption")])
    _run(engine)
    saved = json.loads(json.dumps(engine.messages))
    assert engine.project_delivery_turn(TURN)["terminal_status"] != "completed"
    restarted = _engine(tmp_path, [_write("second.md", "second", "write-two"),
                                    AssistantTurn(text="[first](artifact:first.md) [second](artifact:second.md)")])
    restarted.messages = saved
    assert restarted.restore_project_delivery_turn(TURN)
    events = asyncio.run(_consume(restarted.retry()))
    assert events[-1].data["status"] == "completed"
    assert restarted.project_delivery_turn(TURN)["start_write_step"] == 0
    assert {Path(row["target"]).name for row in _writes(restarted)["writes"]} == {"first.md", "second.md"}
    assert sum("_project_delivery" in m for m in restarted.messages) == 1


def test_approval_restart_after_steering_preserves_both_halves_of_turn(tmp_path):
    async def scenario():
        pending = asyncio.Event()
        approvals = 0

        async def approve_then_suspend(_request):
            nonlocal approvals
            approvals += 1
            if approvals == 1:
                return ApprovalOutcome.ONCE
            pending.set()
            await asyncio.Future()

        engine = _engine(tmp_path, [_write("before.md", "before"),
                                   _write("after.md", "after", "write-two")],
                         approver=approve_then_suspend)
        engine.queue_steering("Keep the original and also add another note")
        running = asyncio.create_task(_consume(engine.run("Make notes", project_delivery=_source())))
        await asyncio.wait_for(pending.wait(), 3)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert (tmp_path / "before.md").read_text() == "before"
        assert not (tmp_path / "after.md").exists()
        saved = json.loads(json.dumps(engine.messages))
        assert [m for m in saved if m.get("role") == "user"][-1]["content"].startswith("Keep")
        restarted = _engine(tmp_path, [AssistantTurn(text="[one](artifact:before.md) [two](artifact:after.md)")])
        restarted.messages = saved
        assert restarted.restore_project_delivery_turn(TURN)
        assert restarted._tool_evidence_user is restarted.messages[0]
        events = await _consume(restarted.resume())
        assert events[-1].data["status"] == "completed"
        assert (tmp_path / "after.md").read_text() == "after"
        assert {Path(row["target"]).name for row in _writes(restarted)["writes"]} == {"before.md", "after.md"}

    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["length", "error", "cap", "consumer_close", "interrupt"])
def test_incomplete_execution_never_gets_a_final_delivery_declaration(tmp_path, case):
    turns = [RuntimeError("offline")] if case == "error" else [AssistantTurn(text="[old](artifact:old.md)",
                finish_reason="length" if case == "length" else "stop")]
    engine = _engine(tmp_path, turns, max_iterations=0 if case == "cap" else 12)

    async def scenario():
        stream = engine.run("new request", project_delivery=_source())
        async for event in stream:
            if case == "consumer_close" and event.type is EventType.ASSISTANT_MESSAGE:
                await stream.aclose()
                break
            if case == "interrupt" and event.type is EventType.TURN_START:
                engine.request_interrupt()

    asyncio.run(scenario())
    state = engine.project_delivery_turn(TURN)
    assert state["terminal_status"] != "completed"
    assert state["raw_final_text"] is None
    assert state["end_write_step"] is None
    assert state["state"] == "started"


def test_completed_registration_failure_cannot_rerun_model_with_retry(tmp_path):
    engine = _engine(tmp_path, [AssistantTurn(text="done")])
    _run(engine)
    engine.update_project_delivery_registration(TURN, state="registration_failed", prepared_files=[],
        task_report=None, artifact_ids=[], failure_code="snapshot_conflict", audit_status="not_applicable")
    engine._append_notice("error", "registration failed")
    assert asyncio.run(_consume(engine.retry())) == []
    assert len(engine.provider.requests) == 1
    assert engine.project_delivery_turn(TURN)["raw_final_text"] == "done"


def test_new_ordinary_run_does_not_borrow_previous_delivery_identity(tmp_path):
    engine = _engine(tmp_path, [AssistantTurn(text="first"), _write("ordinary.md", "ordinary"),
                               AssistantTurn(text="ordinary final")])
    _run(engine)
    before = engine.project_delivery_turn(TURN)
    asyncio.run(_consume(engine.run("not a project turn")))
    assert engine.project_delivery_turn(TURN) == before
    assert engine.provenance.lookup(str(tmp_path / "ordinary.md")).source_turn_id == ""
    assert _writes(engine)["writes"] == []


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "wrong_sid", "bad_step", "bad_completed",
                                      "missing_field", "inconsistent_state"])
def test_restore_rejects_unproven_marker_without_guessing_latest_user(tmp_path, mutation):
    engine = _engine(tmp_path, [AssistantTurn(text="done")])
    _run(engine)
    if mutation == "missing":
        del engine.messages[0]["_project_delivery"]
    elif mutation == "duplicate":
        engine.messages.append(deepcopy(engine.messages[0]))
    elif mutation == "wrong_sid":
        engine.messages[0]["_project_delivery"]["source_session_id"] = "p0123456789ab#other#conversation"
    elif mutation == "bad_step":
        engine.messages[0]["_project_delivery"]["start_write_step"] = True
    elif mutation == "missing_field":
        del engine.messages[0]["_project_delivery"]["task_report"]
    elif mutation == "inconsistent_state":
        engine.messages[0]["_project_delivery"]["terminal_status"] = "idle"
    else:
        engine.messages[0]["_project_delivery"]["raw_final_text"] = None
    assert not engine.restore_project_delivery_turn(TURN)
    assert engine.project_delivery_turn(TURN) is None


def test_host_source_validation_and_returned_copy_cannot_change_identity(tmp_path):
    engine = _engine(tmp_path, [AssistantTurn(text="done")])
    bad = _source(task_id="guessed-task")
    with pytest.raises(ValueError, match="source_invalid"):
        _run(engine, bad)
    assert engine.messages == [] and not engine.provider.requests
    _run(engine)
    copy = engine.project_delivery_turn(TURN)
    copy["member_id"] = "forged"
    assert engine.project_delivery_turn(TURN)["member_id"] == "member-a"
    with pytest.raises(ValueError, match="registration_invalid"):
        engine.update_project_delivery_registration(TURN, state="registered", prepared_files=[],
            task_report={"summary": "guessed"}, artifact_ids=[], failure_code="", audit_status="complete")


def test_real_task_source_shape_is_supported_without_inferring_a_task(tmp_path):
    sid = "p0123456789ab#member-a#task-one#attempt-one"
    engine = _engine(tmp_path, [AssistantTurn(text="done")], sid=sid)
    _run(engine, _source(sid=sid, kind="task_attempt", task_id="task-one"))
    assert engine.project_delivery_turn(TURN)["task_id"] == "task-one"


def test_append_failure_preserves_file_but_never_claims_durable_writes(tmp_path, monkeypatch):
    engine = _engine(tmp_path, [_write("notes.md", "safe"), AssistantTurn(text="[note](artifact:notes.md)")])
    monkeypatch.setattr(engine.provenance, "_append", lambda record: False)
    _run(engine)
    assert (tmp_path / "notes.md").read_text() == "safe"
    assert engine.provenance.lookup(str(tmp_path / "notes.md")) is not None
    assert engine.project_delivery_turn(TURN)["write_recording_failed"] is True
    assert _writes(engine)["writes"] == []


def test_fsync_failure_is_latched_even_when_bytes_are_readable(tmp_path, monkeypatch):
    engine = _engine(tmp_path, [_write("notes.md", "safe"), AssistantTurn(text="done")])
    append = engine.provenance._append

    def append_with_sync_failure(record):
        with monkeypatch.context() as scoped:
            scoped.setattr("coworker.provenance.os.fsync",
                           lambda fd: (_ for _ in ()).throw(OSError("sync failed")))
            return append(record)

    monkeypatch.setattr(engine.provenance, "_append", append_with_sync_failure)
    _run(engine)
    assert (tmp_path / "notes.md").read_text() == "safe"
    assert engine.project_delivery_turn(TURN)["write_recording_failed"] is True
    assert _writes(engine)["writes"]  # Visible bytes alone do not negate the latched failure.


def test_idle_compatibility_event_is_not_completed(tmp_path, monkeypatch):
    engine = _engine(tmp_path, [])

    async def idle_loop():
        yield Event(EventType.TURN_END, {"status": "idle"})

    monkeypatch.setattr(engine, "_loop", idle_loop)
    _run(engine)
    turn = engine.project_delivery_turn(TURN)
    assert turn["terminal_status"] == "idle" and turn["raw_final_text"] is None


@pytest.mark.parametrize("tool,arguments", [
    ("write_file", {"path": "notes.md", "content": "new"}),
    ("replace_in_file", {"path": "notes.md", "old": "old", "new": "new"}),
    ("apply_patch", {"patch": "*** Begin Patch\n*** Update File: notes.md\n@@\n-old\n+new\n*** End Patch"}),
    ("apply_unified_diff", {"diff": "--- a/notes.md\n+++ b/notes.md\n@@ -1 +1 @@\n-old\n+new\n"}),
])
def test_all_four_successful_write_result_seams_bind_the_active_turn(tmp_path, tool, arguments):
    engine = _engine(tmp_path, [AssistantTurn(text="done")])

    async def scenario():
        stream = engine.run("make a note", project_delivery=_source())
        await anext(stream)
        # Isolate the shared result-recording seam after a successful local write.
        (tmp_path / "notes.md").write_text("new")
        engine._record_result(ToolCall(id="written", name=tool, arguments=arguments), {"ok": True}, "ok")
        await _consume(stream)

    asyncio.run(scenario())
    row, = _writes(engine)["writes"]
    assert row["tool"] == tool and row["source_turn_id"] == TURN
    assert row["sha256"] == "sha256:" + hashlib.sha256(b"new").hexdigest()


def test_denied_write_has_no_success_fact(tmp_path):
    async def deny(_request):
        return ApprovalOutcome.DENY

    engine = _engine(tmp_path, [_write("notes.md", "unwritten"), AssistantTurn(text="cannot write")], approver=deny)
    _run(engine)
    assert not (tmp_path / "notes.md").exists()
    assert _writes(engine)["writes"] == []


def _record(ledger, target, *, turn=TURN, step=1, sha="sha256:" + "a" * 64):
    return ledger.record_write(tool="write_file", path=Path(target).name, target=target,
                               step=step, length=4, sha256=sha, facts=False, source_turn_id=turn)


def _query(ledger, *, turn=TURN, start=0, end=9):
    return ledger.durable_writes_for_turn(session_id=ledger.session_id, source_turn_id=turn,
                                         start_write_step=start, end_write_step=end)


def test_strict_query_reads_disk_not_cache_and_retains_last_incomplete_record(tmp_path):
    ledger = ProvenanceLedger(session_id=SID, root=tmp_path / "ledger")
    target = tmp_path / "notes.md"
    _record(ledger, target, step=1)
    _record(ledger, target, step=2, sha="")
    # record_write cache can change without durable storage; the disk is authoritative.
    ledger._records.clear()
    result = _query(ledger)
    assert result["ok"]
    assert len(result["writes"]) == 1
    assert result["writes"][0]["step"] == 2
    assert result["writes"][0]["sha256"] == ""


def test_ledger_filename_collision_does_not_cross_full_session_or_turn(tmp_path):
    a = ProvenanceLedger(session_id="s" * 64 + "-a", root=tmp_path)
    b = ProvenanceLedger(session_id="s" * 64 + "-b", root=tmp_path)
    assert a.path == b.path  # Existing storage naming is deliberately unchanged.
    _record(a, tmp_path / "a.md", step=1)
    _record(b, tmp_path / "b.md", step=2)
    _record(a, tmp_path / "other-turn.md", turn=NEXT, step=3)
    _record(a, tmp_path / "legacy.md", turn="", step=4)
    result = _query(a)
    assert result["ok"]
    assert [Path(row["target"]).name for row in result["writes"]] == ["a.md"]
    assert _query(a, start=1)["writes"] == []


@pytest.mark.parametrize("bad", ["not-json", "[]", '{"session_id":"s","step":true}',
                                  '{"session_id":"s","step":1,"source_turn_id":null}'])
def test_corrupt_nonempty_ledger_line_refuses_whole_query(tmp_path, bad):
    ledger = ProvenanceLedger(session_id=SID, root=tmp_path)
    _record(ledger, tmp_path / "notes.md")
    with ledger.path.open("a") as stream:
        stream.write(bad + "\n")
    assert _query(ledger) == {"ok": False, "failure_code": "provenance_corrupt", "writes": []}


def test_memory_only_unreadable_and_invalid_query_do_not_get_durable_status(tmp_path, monkeypatch):
    memory = ProvenanceLedger(session_id=SID)
    _record(memory, tmp_path / "notes.md")
    assert not _query(memory)["ok"]
    ledger = ProvenanceLedger(session_id=SID, root=tmp_path)
    assert _query(ledger)["writes"] == []  # No successful writes yet.
    assert _query(ledger, start=True)["failure_code"] == "provenance_query_invalid"
    monkeypatch.setattr(Path, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
    assert _query(ledger)["failure_code"] == "provenance_unavailable"


def test_legacy_write_record_roundtrips_with_empty_turn_id():
    raw = {"session_id": SID, "step": 1, "tool": "write_file", "path": "notes.md",
           "target": "/workspace/notes.md", "existed_before": False, "length": 4,
           "sha256": "sha256:" + "a" * 64, "at": 1.0}
    record = WriteRecord.from_dict(raw)
    assert record.source_turn_id == ""
    assert WriteRecord.from_dict(record.to_dict()) == record
