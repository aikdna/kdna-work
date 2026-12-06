"""A failed pre-execution "executing" checkpoint must not silently run the side effect.

Owner-found source risk (2026-09-30, ``docs/general-agent-roadmap.md`` §3): in
``TurnEngine._mark_executing`` the host's durable-persist callback is swallowed
(``except Exception: pass``) and ``_handle_bound_tool_calls`` then runs the tool anyway.
The in-memory marker exists during the call, but the *durable* thread — the only thing a
crash resume can read — was never written. So a crash between the side effect and the tool
result leaves an unanswered ``tool_calls`` entry with NO ``tool_executing`` marker on disk,
and ``resume()`` replays it: the side effect fires a second time (upstream #443's exact
scenario, reached through the failure branch instead of the happy path).

These are NEGATIVE CONTROLS: on the pre-fix tree they FAIL, because
  * the side effect runs even though the durable marker could not be written, and
  * a crash + resume then fires it a second time.

Truthfulness of the red: the assertions target the real observable behaviour (bytes written
to the outbox file, and the durable thread the resume actually reads), never a mock's
bookkeeping. ``_engine()`` drives the real ``coworker.engine`` loop; the only stand-in is
the scripted provider (no model, no network) and the tool function itself.

Read-path counterweight: a declared read-only tool (low risk, no approval — the class the
product already runs concurrently and without any executing marker) must keep running when
the checkpoint callback fails. That test passes before and after the fix; it exists so an
over-broad fix ("block every tool when persist fails") cannot pass this file.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from coworker.tools import schema as ai
import pytest

from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.tools import ToolRegistry


class ScriptedProvider(ProviderClient):
    """Queue of AssistantTurns; an empty queue answers with plain text (never a hard stop)."""

    def __init__(self, turns=None):
        self._turns = list(turns or [])
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        if self._turns:
            return self._turns.pop(0)
        return AssistantTurn(text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _approve_once(request):
    return ApprovalOutcome.ONCE


def _outbox(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text().splitlines() if line.strip()]


def _send_email(outbox: str, recipient: str, body: str) -> dict:
    """The side effect: one durable line per send (a real, countable byte-level effect)."""
    with open(outbox, "a", encoding="utf-8") as handle:
        handle.write(f"to={recipient} body={body}\n")
    return {"ok": True, "sent_to": recipient}


def _read_notes(path: str) -> dict:
    return {"ok": True, "content": Path(path).read_text() if Path(path).exists() else ""}


_READ_METADATA = ai.ToolMetadata(
    name="read_notes",
    category="read",
    risk_level="low",
    capabilities=["read"],
    requires_approval=False,
)


def _tool_call_registry(outbox: Path) -> ToolRegistry:
    """The product's two classes: an unannotated side-effecting tool and a declared read."""
    registry = ToolRegistry()

    def send_email(recipient: str, body: str) -> dict:
        return _send_email(str(outbox), recipient, body)

    def read_notes(path: str) -> dict:
        return _read_notes(path)

    registry.register(send_email)
    registry.register(read_notes, metadata=_READ_METADATA)
    return registry


def _base_messages() -> list[dict]:
    return [
        {"role": "system", "content": "You are careful."},
        {"role": "user", "content": "send a welcome email to a@b.c"},
    ]


def _assistant_send_call(call_id: str = "call_1") -> AssistantTurn:
    return AssistantTurn(
        tool_calls=[
            ToolCall(
                id=call_id,
                name="send_email",
                arguments={"recipient": "a@b.c", "body": "welcome"},
            )
        ],
        finish_reason="tool_calls",
    )


def _engine(tmp_path: Path, messages, checkpoint) -> TurnEngine:
    return TurnEngine(
        provider=ScriptedProvider([_assistant_send_call(), AssistantTurn(text="done")]),
        registry=_tool_call_registry(tmp_path / "outbox.log"),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="test-model",
        messages=list(messages),
        approver=_approve_once,
        checkpoint_callback=checkpoint,
    )


def _failing_checkpoint(attempts: list) -> None:
    """A host persist that fails the way a real one does (disk full / locked store / encode
    error): it raises, and nothing durable is written."""

    def checkpoint():
        attempts.append(1)
        raise RuntimeError("durable persist failed: no space left on device")

    return checkpoint


async def _drain(agen):
    return [event async for event in agen]


# --------------------------------------------------------------------------- red cases


def test_failed_pre_execution_checkpoint_does_not_run_the_tool(tmp_path):
    """The durable marker could not be written ⇒ the side-effecting call must not start.

    Pre-fix: the outbox gets a line (the swallowed exception) and no explicit record exists.
    """
    outbox = tmp_path / "outbox.log"
    attempts: list = []
    engine = _engine(tmp_path, _base_messages(), _failing_checkpoint(attempts))

    asyncio.run(_drain(engine.run("send a welcome email to a@b.c")))

    assert attempts, "the checkpoint callback was never consulted — test is not exercising the path"
    assert _outbox(outbox) == [], (
        "a side-effecting tool ran even though its durable pre-execution checkpoint failed"
    )
    # The abort must be explicit in the thread, not silent.
    errors = [
        m for m in engine.messages
        if m.get("role") == "tool" and "checkpoint" in str(m.get("content", "")).lower()
    ]
    assert errors, f"no explicit blocked-call record in the thread: {engine.messages[-3:]}"
    # ... and the outcome must stay UNKNOWN (verify, never replay) rather than looking finished.
    assert engine._executing_tool_calls(), "the call was not left in an unconfirmed state"
    assert engine._unanswered_trailing_tool_calls() == [], (
        "an unanswered call would be replayed by resume() without verification"
    )


def test_crash_after_failed_checkpoint_does_not_send_twice(tmp_path):
    """Crash + durable resume after a failed checkpoint: the side effect happens at most once.

    Pre-fix trace: the live turn sends (1 line, never persisted), the process dies, resume
    re-sends (2 lines). Post-fix trace: the live turn refuses to start the tool (0 lines);
    resume — reading a thread in which nothing was sent — runs it once (1 line).
    """
    outbox = tmp_path / "outbox.log"
    attempts: list = []
    engine = _engine(tmp_path, _base_messages(), _failing_checkpoint(attempts))
    asyncio.run(_drain(engine.run("send a welcome email to a@b.c")))

    # The host persisted the pending tool call before approval (manager.py:1621
    # "the pending tool call is now on disk"); the checkpoint callback is the ONLY later
    # persist point inside tool execution, and it failed. So the durable thread a crash
    # resume reads is exactly this: user turn + the assistant tool call, nothing else.
    durable = _base_messages() + [{
        "role": "assistant",
        "content": "",
        "tool_calls": [{
            "id": "call_1",
            "type": "function",
            "function": {
                "name": "send_email",
                "arguments": json.dumps({"recipient": "a@b.c", "body": "welcome"}),
            },
        }],
    }]
    rebuilt = _engine(tmp_path, durable, _failing_checkpoint([]))
    # The store recovered after the restart (a transient persist failure is the realistic
    # case: full disk / locked sqlite / a bad encode). resume() replays the pending call
    # itself; the follow-up model turn only has to end.
    recovered: list = []
    rebuilt.checkpoint_callback = lambda: recovered.append(1)
    rebuilt.provider = ScriptedProvider([AssistantTurn(text="done")])
    asyncio.run(_drain(rebuilt.resume()))

    assert len(_outbox(outbox)) == 1, (
        "the side effect did not happen exactly once across the crash/resume boundary"
    )


# --------------------------------------------------------------------------- counterweights


def test_declared_read_only_tool_is_not_blocked_by_a_checkpoint_failure(tmp_path):
    """A pure read carries no recovery guarantee to protect: it must keep running.

    This passes before and after the fix — it fails only for an over-broad fix that blocks
    every tool (and every read) whenever the host's persist raises.
    """
    notes = tmp_path / "notes.txt"
    notes.write_text("hello")
    read_turn = AssistantTurn(
        tool_calls=[ToolCall(id="call_r", name="read_notes", arguments={"path": str(notes)})],
        finish_reason="tool_calls",
    )
    engine = _engine(tmp_path, _base_messages(), _failing_checkpoint([]))
    engine.provider = ScriptedProvider([read_turn, AssistantTurn(text="done")])

    events = asyncio.run(_drain(engine.run("read my notes")))

    results = [
        m for m in engine.messages if m.get("role") == "tool" and m.get("tool_call_id") == "call_r"
    ]
    assert results, "the read tool was not answered at all"
    assert "hello" in str(results[-1].get("content")), "the read tool did not actually run"
    statuses = [
        e.data.get("status") for e in events
        if getattr(e, "type", None) is not None and e.type.name == "TOOL_FINISHED"
        and e.data.get("tool_call_id") == "call_r"
    ]
    assert statuses == ["ok"], f"a pure read was blocked by a checkpoint failure: {statuses}"


def test_healthy_checkpoint_still_persists_before_the_side_effect(tmp_path):
    """The happy path must not regress: marker persisted before the send, cleared after."""
    outbox = tmp_path / "outbox.log"
    seen: list[dict] = []
    engine = None

    def checkpoint():
        seen.append({"markers": [m for m in engine.messages if m.get("kind") == "tool_executing"]})

    engine = _engine(tmp_path, _base_messages(), checkpoint)
    asyncio.run(_drain(engine.run("send a welcome email to a@b.c")))

    assert len(_outbox(outbox)) == 1
    assert seen, "the durable checkpoint never fired"
    assert all(s["markers"] for s in seen), (
        "the host was asked to persist a thread that did not yet carry the executing marker"
    )
    assert engine._executing_tool_calls() == [], "the marker outlived a recorded result"


if __name__ == "__main__":  # pragma: no cover - manual repro entry point
    raise SystemExit(pytest.main([__file__, "-q"]))
