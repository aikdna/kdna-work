"""Pending-prompt gate: while a session is suspended on an unanswered prompt, a new user
message must be REFUSED at the server boundary.

Appending it would splice between the trailing ``assistant(tool_calls)`` and its missing
``tool`` result — an illegal history the provider rejects (400 "insufficient tool messages
following tool_calls") — and it would also drop the durable-resume anchor
(``TurnEngine._unanswered_trailing_tool_calls`` stops at the new user message), so answering
the prompt later silently no-ops.

Regression for W3-A0 F1/F2:
docs/checkpoints/general-agent-closure/evidence/W3A0_HEADLESS_DRIVER_20260915.md
"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.server import SessionManager, create_app


class ScriptedProvider(ProviderClient):
    """Returns queued AssistantTurns (streams via the base default)."""

    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _tool(name, args, call_id):
    return AssistantTurn(tool_calls=[ToolCall(id=call_id, name=name, arguments=args)])


def _text(text):
    return AssistantTurn(text=text, finish_reason="stop")


def _messages(mgr, sid):
    rec = mgr.session_store.load(sid)
    return list(rec.messages) if rec is not None else []


def _user_lines(mgr, sid):
    return [m for m in _messages(mgr, sid) if m.get("role") == "user"]


async def _park_on_prompt(mgr, sid, engine):
    """Run one turn until it parks on an Inbox prompt, then simulate a restart: cancel the
    suspended turn, drop the live engine, and idle the session — the exact shape the W3-A0
    headless driver hit (a fresh sidecar loading a session that ended on a pending approval)."""

    async def first():
        async for _ in engine.run("go"):
            pass

    task = asyncio.create_task(first())
    item = None
    for _ in range(100):
        await asyncio.sleep(0.02)
        pending = mgr.inbox.pending(sid)
        if pending:
            item = pending[0]
            break
    assert item is not None, "prompt never became a pending Inbox item"
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    mgr._engines.pop(sid, None)
    mgr.mark_idle(sid)
    return item


def _prepare(tmp_path, sid, turns):
    """Build a manager whose session is idle but parked on a persisted, unanswered prompt."""
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider(turns))
    engine = mgr.get_engine(sid, agent="cowork", workspace=str(tmp_path))
    item = asyncio.run(_park_on_prompt(mgr, sid, engine))
    return mgr, item


def test_user_message_rejected_while_prompt_pending(tmp_path):
    """(a) A user message sent while an approval is pending is refused with a clear,
    decidable ``input_rejected`` — and the transcript gains NO new user line."""
    target = tmp_path / "marker.txt"
    mgr, item = _prepare(
        tmp_path,
        "gate-a",
        [
            _tool("write_file", {"path": str(target), "content": "ok"}, "call_w"),
            _text("done"),
        ],
    )
    assert item.kind == "approval" and item.state == "pending"
    users_before = _user_lines(mgr, "gate-a")

    client = TestClient(create_app(mgr))
    with client.websocket_connect("/ws/session/gate-a?agent=cowork") as ws:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "user_message", "text": "继续"})
        event = ws.receive_json()
        assert event["type"] == "input_rejected", event
        error = event["data"]["error"]
        assert error and "pending" in error.lower(), error

    # The refusal must not have spliced a new user message into the history.
    assert len(_user_lines(mgr, "gate-a")) == len(users_before)
    # And the tool must not have run.
    assert not target.exists()


def test_rejected_message_keeps_anchor_then_approval_executes(tmp_path):
    """(b) After the refusal the durable-resume anchor is intact, and answering the approval
    still resumes the turn and actually executes the tool (the F2 recovery path)."""
    target = tmp_path / "scratch_marker.txt"
    mgr, item = _prepare(
        tmp_path,
        "gate-b",
        [
            _tool("write_file", {"path": str(target), "content": "ok"}, "call_w"),
            _text("Done — file written."),
        ],
    )
    assert item.kind == "approval" and item.tool_call_id == "call_w"
    assert not target.exists()

    client = TestClient(create_app(mgr))
    with client.websocket_connect("/ws/session/gate-b?agent=cowork") as ws:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "user_message", "text": "继续"})
        assert ws.receive_json()["type"] == "input_rejected"

        # Anchor preserved: the freshly-rebuilt engine still sees the unanswered tool call.
        engine = mgr._engines["gate-b"]
        pending = engine._unanswered_trailing_tool_calls()
        assert [tc.id for tc in pending] == ["call_w"]

    # Only the original "go" is in the transcript — the refusal added no user line.
    assert len(_user_lines(mgr, "gate-b")) == 1

    # Answering the approval now durable-resumes the suspended turn and really runs the tool
    # (the same restart-style path as test_durable_resume.test_durable_resume_approval_executes_tool).
    mgr._engines.pop("gate-b", None)  # drop the socket-bound engine, as a restart would
    asyncio.run(mgr.resolve_inbox(item.id, "allow"))
    assert target.exists() and target.read_text() == "ok"
    assert mgr.inbox.pending("gate-b") == []


# WF-16 第二批 (候选 1 余下三处, 2026-09-26): these three refusals carried a sentence and no code,
# so the surface could only fall back to 这条消息没有被接受 — the person never learned which part was
# wrong. `code` is the half the surface keys its own, actionable sentence on.
def test_the_remaining_refusals_name_themselves(tmp_path):
    sid = "named-refusals"
    mgr = SessionManager(workspace=tmp_path, data_dir=tmp_path / "sessions",
                         provider=ScriptedProvider([_text("done")]))
    engine = mgr.get_engine(sid, agent="cowork", workspace=str(tmp_path))
    client = TestClient(create_app(mgr))

    def rejection(payload):
        with client.websocket_connect(f"/ws/session/{sid}?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json(payload)
            return ws.receive_json()

    # (a) a frame whose type nobody handles
    event = rejection({"type": "bogus"})
    assert event["type"] == "input_rejected", event
    assert event["data"]["code"] == "client_message_type_unknown", event

    # (b) a skill this session does not offer
    event = rejection({"type": "user_message", "text": "用这个技能", "skill": "nope"})
    assert event["type"] == "input_rejected", event
    assert event["data"]["code"] == "client_skill_invalid", event

    # (c) a turn already in flight
    assert mgr.claim_work_turn(sid, engine) is not None
    event = rejection({"type": "user_message", "text": "再来一条"})
    assert event["type"] == "input_rejected", event
    assert event["data"]["code"] == "client_turn_in_flight", event
