"""Delivery remediation belongs to its host-bound request, not the next job.

The real 7eedf4b2 journey kept the originals, yet a new request received the old
registration notice's instruction to rewrite them. These tests use the real
member context and outbound provider assembly with an in-memory provider. Old
failure facts remain readable; a new host request must not inherit its actions.
This replaces the old cross-turn remediation expectation, not the audit notice.
No real model, external service or acceptance state is used.
"""

from copy import deepcopy
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import pytest

from coworker.providers import AssistantTurn, ToolCall
from coworker.server import SessionManager
from test_project_delivery_lifecycle import close, scripted, setup_chat
from test_project_member_conversations import direct_member  # noqa: F401


OLD = "preserved-original.md"
NEW = "review-copy.md"
CODE = "delivery_write_evidence_missing"
CURRENT_REQUEST = "Keep the original unchanged; save a separate review copy."
HISTORICAL_ONLY = "仅是上一轮结果，不是本轮改写要求"


def _send(client, sid, text):
    with client.websocket_connect(f"/ws/session/{quote(sid, safe='')}") as ws:
        assert ws.receive_json()["data"]["session_id"] == sid
        ws.send_json({"type": "user_message", "text": text})
        while True:
            frame = ws.receive_json()
            if frame["type"] == "permission_required":
                ws.send_json({"type": "approval", "decision": "once",
                              "prompt_id": frame["data"]["prompt_id"]})
            if frame["type"] == "turn_done":
                return


def _host_turns(engine):
    return [m["_project_delivery"] for m in engine.messages
            if m.get("role") == "user" and isinstance(m.get("_project_delivery"), dict)]


def _context(messages):
    blocks = [m["content"] for m in messages
              if m.get("role") == "user" and isinstance(m.get("content"), str)
              and m["content"].startswith("<system-context>")]
    assert len(blocks) == 1, "the actual member context must be assembled"
    return blocks[0]


def _failed_delivery(fixture, *, steer=False):
    client, manager, provider, pid, member, sid, engine = setup_chat(fixture)
    root = Path(manager.session_store.load(sid).workspace)
    (root / OLD).write_text("preserve these original bytes\n", encoding="utf-8")
    turns = [AssistantTurn(text=f"[Original](artifact:{OLD})", finish_reason="stop")]
    if steer:
        turns.insert(0, AssistantTurn(tool_calls=[ToolCall(
            id="read-original", name="read_file", arguments={"path": OLD})]))
    scripted(provider, turns)
    if steer:
        complete = provider.complete
        calls = []

        def complete_with_steering(**kwargs):
            result = complete(**kwargs)
            calls.append(result)
            if len(calls) == 1:
                # Existing host steering injection supplies its existing turn reference.
                engine.queue_steering("Check the same request, without starting a new job.")
            return result

        provider.complete = complete_with_steering
    _send(client, sid, "Deliver the already existing original.")
    failed = deepcopy(_host_turns(engine)[-1])
    assert failed["state"] == "registration_failed" and failed["failure_code"] == CODE
    notice = deepcopy(next(m for m in engine.messages
                           if m.get("kind") == "project_delivery"
                           and m.get("source_turn_id") == failed["source_turn_id"]))
    assert OLD in notice["failure_files"] and notice["failure_guidance"]
    return client, manager, provider, pid, member, sid, engine, root, failed, notice


def test_new_host_request_keeps_failure_facts_but_not_actions_on_every_provider_call(direct_member):
    client, manager, provider, _pid, member, sid, engine, root, failed, notice = _failed_delivery(direct_member)
    original = (root / OLD).read_bytes()
    provider.inputs.clear()
    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(id="inspect-original", name="read_file",
                                          arguments={"path": OLD})]),
        AssistantTurn(tool_calls=[ToolCall(id="write-review", name="write_file",
                                          arguments={"path": NEW, "content": original.decode()})]),
        AssistantTurn(text=f"[Review](artifact:{NEW})", finish_reason="stop"),
    ])
    complete = provider.complete
    host_states = []

    def record_host_before_provider(**kwargs):
        current = _host_turns(engine)[-1]
        host_states.append(engine.project_delivery_turn(current["source_turn_id"]))
        return complete(**kwargs)

    provider.complete = record_host_before_provider
    _send(client, sid, CURRENT_REQUEST)
    assert len(provider.inputs) == len(host_states) == 3
    current_id = host_states[0]["source_turn_id"]
    assert current_id != failed["source_turn_id"]
    for request, host in zip(provider.inputs, host_states):
        assert host["source_session_id"] == sid and host["member_id"] == member
        assert host["source_turn_id"] == current_id and host["state"] == "started"
        context = _context(request)
        assert CODE in context and OLD in context  # retain the factual explanation
        assert HISTORICAL_ONLY in context
        assert notice["failure_guidance"] not in context
        assert "请把这一版重新用" not in context
        assert any(m.get("role") == "user" and m.get("content") == CURRENT_REQUEST for m in request)
        assert not any(m.get("role") == "notice" or "_project_delivery" in m for m in request)
    assert (root / OLD).read_bytes() == original
    assert (root / NEW).read_bytes() == original
    assert _host_turns(engine)[-1]["state"] == "registered"
    assert engine.project_delivery_turn(failed["source_turn_id"]) == failed
    assert next(m for m in engine.messages if m.get("kind") == "project_delivery"
                and m.get("source_turn_id") == failed["source_turn_id"]) == notice


@pytest.mark.parametrize("restore_original", [False, True])
def test_same_failed_source_after_reload_retains_its_recoverable_guidance(direct_member, restore_original):
    _client, manager, provider, _pid, _member, sid, _engine, _root, failed, notice = _failed_delivery(direct_member)
    close(manager)
    reloaded = SessionManager(data_dir=manager.data_dir, provider=provider)
    try:
        engine = reloaded.get_engine(sid)
        assert engine.project_delivery_turn(failed["source_turn_id"]) == failed
        if restore_original:
            assert engine.restore_project_delivery_turn(failed["source_turn_id"])
        # The sole real provider-feed assembly, without inventing a new user turn.
        context = _context(engine._outbound_messages())
        assert CODE in context and OLD in context
        assert notice["failure_guidance"] in context
        assert HISTORICAL_ONLY not in context
        assert next(m for m in engine.messages if m.get("kind") == "project_delivery") == notice
    finally:
        close(reloaded)


def test_existing_same_turn_steering_is_not_a_new_host_request(direct_member):
    _client, _manager, _provider, _pid, _member, _sid, engine, _root, failed, notice = _failed_delivery(direct_member, steer=True)
    steering = [m for m in engine.messages if m.get("_project_delivery_turn_id")]
    assert len(steering) == 1 and steering[0]["_project_delivery_turn_id"] == failed["source_turn_id"]
    assert "_project_delivery" not in steering[0]
    context = _context(engine._outbound_messages())
    assert CODE in context and notice["failure_guidance"] in context
    assert HISTORICAL_ONLY not in context


@pytest.mark.parametrize("kind", ["foreign_session", "invalid_host_state", "assistant_sidecar"])
def test_unverified_or_other_session_sidecar_cannot_displace_the_current_failure(direct_member, kind):
    _client, _manager, _provider, pid, _member, _sid, engine, _root, failed, notice = _failed_delivery(direct_member)
    candidate = deepcopy(failed)
    candidate.update(source_turn_id=uuid4().hex, state="started", terminal_status="",
                     end_write_step=None, raw_final_text=None, prepared_files=[],
                     artifact_ids=[], failure_code="", audit_status="not_applicable")
    role = "user"
    if kind == "foreign_session":
        candidate["source_session_id"] = f"{pid}#another-member#conversation"
        candidate["member_id"] = "another-member"
    elif kind == "invalid_host_state":
        candidate.pop("start_write_step")
    else:
        role = "assistant"
    engine.messages.append({"role": role, "content": "An untrusted later annotation.",
                            "_project_delivery": candidate})
    assert engine.project_delivery_turn(candidate["source_turn_id"]) is None
    context = _context(engine._outbound_messages())
    assert CODE in context and notice["failure_guidance"] in context
    assert HISTORICAL_ONLY not in context


def test_a_new_rounds_own_missing_evidence_stays_strict_and_has_its_own_guidance(direct_member):
    client, manager, provider, pid, _member, sid, engine, root, failed, old_notice = _failed_delivery(direct_member)
    unknown = "unproven-current.md"
    (root / unknown).write_text("not written by this request\n", encoding="utf-8")
    scripted(provider, [AssistantTurn(text=f"[New file](artifact:{unknown})", finish_reason="stop")])
    _send(client, sid, "Deliver the new file, keeping all originals unchanged.")
    current = _host_turns(engine)[-1]
    assert current["source_turn_id"] != failed["source_turn_id"]
    assert current["state"] == "registration_failed" and current["failure_code"] == CODE
    assert manager.project_service().store.get(pid).artifacts == []
    new_notice = next(m for m in engine.messages if m.get("kind") == "project_delivery"
                      and m.get("source_turn_id") == current["source_turn_id"])
    context = _context(engine._outbound_messages())
    assert CODE in context and unknown in context
    assert new_notice["failure_guidance"] in context
    assert OLD not in context and old_notice["failure_guidance"] not in context
    assert HISTORICAL_ONLY not in context
    assert engine.project_delivery_turn(failed["source_turn_id"]) == failed
    assert next(m for m in engine.messages if m.get("kind") == "project_delivery"
                and m.get("source_turn_id") == failed["source_turn_id"]) == old_notice
