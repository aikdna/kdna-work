"""W4 defect fixes — N2 (durable-resume observability), N3 (inline resume blocks the socket),
N4 (gate refusal frame carries no programmatic fields).

Red before the fix, green after it; each case asserts the post-fix contract *and* the property
the fix must not break (side effects run once, exactly one resume, `data.error` unchanged for
old clients). The reproductions of the three defects live in
``tests/test_w4_stop_semantics_audit.py`` (W4 independent audit, 2026-09-15) — this file is the
fixer's own evidence and never re-answers a prompt on a second path.

No network, no model: the provider is scripted and every session lives under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time

from fastapi.testclient import TestClient

from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord


class ScriptedProvider(ProviderClient):
    """Queue of AssistantTurns; an empty queue answers with an empty finish turn so a
    best-effort caller (auto-title) can never crash the test."""

    def __init__(self, turns=None):
        self._turns = list(turns or [])
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        if self._turns:
            return self._turns.pop(0)
        return _text("")

    def capabilities(self, model):
        return ModelCapabilities()


def _text(text):
    return AssistantTurn(text=text, finish_reason="stop")


def _tool_turn(calls):
    return AssistantTurn(
        tool_calls=[ToolCall(id=cid, name=name, arguments=args) for name, args, cid in calls],
        finish_reason="tool_calls",
    )


def _assistant_tool_message(target, call_id="call_w"):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {
                "name": "write_file",
                "arguments": json.dumps({"path": str(target), "content": "ok"}),
            },
        }],
    }


def _seed(mgr, sid, messages):
    """A session that ended parked on an unanswered tool call (the durable-resume shape)."""
    record = SessionRecord(
        sid, str(mgr.default_workspace), "offline", "interactive", messages=list(messages)
    )
    mgr.session_store.save(record)
    mgr.session_store.rename(sid, "w4-fix")  # suppress best-effort auto-titling
    return record


def _wait_for_pending(mgr, sid, tool_call_id, *, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for item in mgr.inbox.pending(sid):
            if item.tool_call_id == tool_call_id and item.state == "pending":
                return item
        time.sleep(0.02)
    raise AssertionError(f"tool call {tool_call_id} never became a pending prompt")


# ----------------------------------------------------------------- N2: observability
def test_n2_durable_resume_streams_events_and_closes_with_turn_done(tmp_path):
    """N2: a socket viewing the session must see the recovered turn's events and, at the end,
    ``turn_done`` — exactly like a channel/self-wake background turn. Before the fix the
    resume consumed its own event stream (``async for _event in engine.resume(): pass``) and
    never announced the end, so a client could not tell that the recovery ran or finished."""
    target = tmp_path / "n2.txt"
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider([_text("done")]))
    _seed(mgr, "n2", [{"role": "user", "content": "write"}, _assistant_tool_message(target)])
    item = mgr.inbox.add_approval("n2", "Run write_file?", tool_call_id="call_w")

    seen: list[str] = []

    async def cb(message):
        seen.append(message["type"])

    mgr.register_session_client("n2", cb)
    asyncio.run(mgr.resolve_inbox(item.id, "allow"))

    assert target.exists()  # the resume really ran
    assert seen[0] == "prompt_response_accepted"
    for expected in ("turn_start", "tool_started", "tool_finished", "assistant_message"):
        assert expected in seen, seen
    assert seen[-1] == "turn_done"  # the recovery announces its own end
    assert mgr.inbox.pending("n2") == []
    assert not mgr.is_running("n2")


# ----------------------------------------------------------------- N3: socket stays live
def test_n3_ws_approve_keeps_the_socket_free_for_the_next_prompt(tmp_path):
    """N3: answering one approval must not run the whole resume inside the socket's receive
    loop. When the resumed turn parks on a *second* approval, that same socket has to be able
    to answer it — otherwise the client can never finish the turn (the observed
    ``1011 keepalive ping timeout``)."""
    first = tmp_path / "n3-first.txt"
    second = tmp_path / "n3-second.txt"
    provider = ScriptedProvider([
        _tool_turn([("write_file", {"path": str(second), "content": "ok"}, "call_s")]),
        _text("done"),
    ])
    mgr = SessionManager(workspace=tmp_path, provider=provider)
    _seed(mgr, "n3", [{"role": "user", "content": "write"}, _assistant_tool_message(first)])
    item1 = mgr.inbox.add_approval("n3", "Run write_file?", tool_call_id="call_w")

    client = TestClient(create_app(mgr))
    outcome: queue.Queue = queue.Queue()

    def drive_socket() -> None:
        try:
            with client.websocket_connect("/ws/session/n3?agent=cowork") as ws:
                assert ws.receive_json()["type"] == "ready"
                ws.send_json(
                    {"type": "approval", "prompt_id": item1.id, "decision": "once"}
                )
                # The resumed turn parks on a NEW approval: answer it on the SAME socket.
                parked = _wait_for_pending(mgr, "n3", "call_s")
                ws.send_json(
                    {"type": "approval", "prompt_id": parked.id, "decision": "once"}
                )
                types: list[str] = []
                for _ in range(200):
                    event = ws.receive_json()
                    types.append(event["type"])
                    if event["type"] == "turn_done":
                        break
                outcome.put(("done", types))
        except Exception as exc:  # noqa: BLE001 — reported as the test's failure reason
            outcome.put(("error", exc))

    driver = threading.Thread(target=drive_socket, daemon=True)
    driver.start()
    driver.join(timeout=60)
    assert not driver.is_alive(), (
        "the socket never finished the turn: the approve frame still runs the resume inline, "
        "so the second prompt cannot be answered over the same socket"
    )
    status, payload = outcome.get_nowait()
    assert status == "done", payload
    assert "turn_done" in payload, payload
    assert "prompt_response_accepted" in payload, payload
    assert first.read_text() == "ok" and second.read_text() == "ok"
    assert provider.calls == 2, "the resumed turn ran more than once"
    assert mgr.inbox.pending("n3") == []
    assert not mgr.is_running("n3")


# ----------------------------------------------------------------- N4: gate frame fields
def test_background_resume_releases_the_session_when_it_cannot_run(tmp_path):
    """The background claim must be released on every exit path. A prompt with nothing to
    reconstruct (legacy item, no tool call id) leaves the session idle — not stranded
    "running", which would refuse every later message on that session."""
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    item = mgr.inbox.add_approval("n5", "Run write_file?")  # no tool_call_id → legacy shape

    async def scenario():
        assert await mgr.resolve_inbox(item.id, "allow", background=True) is True
        tasks = list(mgr._resume_tasks)
        assert tasks, "the resume was not handed to a background task"
        await asyncio.gather(*tasks)
        assert not mgr.is_running("n5")
        assert mgr.try_mark_running("n5") is True  # a later turn can still claim it
        mgr.mark_idle("n5")

    asyncio.run(scenario())


def test_two_background_answers_never_start_two_resumes(tmp_path):
    """The decoupling must not degrade into a double run: two answers taken at the same time
    (same session, two surfaces) still produce exactly ONE resumed turn."""
    target = tmp_path / "n6.txt"
    provider = ScriptedProvider([_text("done")])
    mgr = SessionManager(workspace=tmp_path, provider=provider)
    _seed(mgr, "n6", [{"role": "user", "content": "write"}, _assistant_tool_message(target)])
    real = mgr.inbox.add_approval("n6", "Run write_file?", tool_call_id="call_w")
    stray = mgr.inbox.add_approval("n6", "Stale prompt", tool_call_id="call_stale")

    async def cb(message):
        # Hold the acknowledgement fan-out open so the second answer lands *before* the first
        # one claims the session — the interleaving the synchronous claim exists for.
        if message["type"] == "prompt_response_accepted":
            await asyncio.sleep(0.05)

    mgr.register_session_client("n6", cb)

    async def scenario():
        await asyncio.gather(
            mgr.resolve_inbox(real.id, "allow", background=True),
            mgr.resolve_inbox(stray.id, "deny", background=True),
        )
        await asyncio.gather(*list(mgr._resume_tasks))

    asyncio.run(scenario())
    assert provider.calls == 1, "the resume ran twice"
    assert target.read_text() == "ok"
    assert not mgr.is_running("n6")


def test_n4_gate_refusal_names_the_prompt_like_a_response_refusal(tmp_path):
    """N4: the pending-prompt gate refuses with the same programmatic identity a refused
    *answer* carries, so the surface can point at the exact card. ``data.error`` keeps its
    text (old clients) — the new fields ride on the frame."""
    target = tmp_path / "n4.txt"
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    _seed(mgr, "n4", [{"role": "user", "content": "write"}, _assistant_tool_message(target)])
    item = mgr.inbox.add_approval("n4", "Run write_file?", tool_call_id="call_w")

    client = TestClient(create_app(mgr))
    with client.websocket_connect("/ws/session/n4?agent=cowork") as ws:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "user_message", "text": "go"})
        gate = ws.receive_json()
        assert gate["type"] == "input_rejected"
        # The human-readable contract is unchanged.
        # 固定形状更新（`ecc9c182` 起 `app.py:3725-3730` 有意在 `data` 里也带 `code`，且 docstring 写明
        # "`data.error` stays byte-identical"）——本行只把**写死的键集合**改成现行两个键；
        # 下面两行"人话不变＋code 确实在"的语义一字未改。
        assert set(gate["data"]) == {"error", "code"}
        assert "pending" in gate["data"]["error"].lower()
        # The programmatic one is now there too.
        assert gate["code"] == "pending_prompt_conflict"
        assert gate["prompt_id"] == item.id
        assert gate["prompt_kind"] == "approval"
        assert gate["session_id"] == "n4"

        # Parity: an answer that cannot be taken names itself the same way.
        ws.send_json({"type": "approval", "prompt_id": "not-a-real-id", "decision": "once"})
        rejected = ws.receive_json()
        assert rejected["type"] == "input_rejected"
        assert rejected["data"]["code"] == "prompt_response_rejected"
        assert rejected["data"]["prompt_kind"] == "approval"
        assert rejected["data"]["session_id"] == "n4"

    # The refused message left no trace and the gate is still the pending prompt.
    assert mgr.inbox.pending("n4") != []
    assert not target.exists()
    rec = mgr.session_store.load("n4")
    assert [m for m in rec.messages if m.get("role") == "user"] == [
        {"role": "user", "content": "write"}
    ]
