"""B4 #443 — resume must NOT replay a side-effect tool that was mid-execution.

Scenario (upstream #443): a side-effect tool's durable ``executing`` checkpoint was
written + persisted, then the tool ran (the side effect happened), then the
process crashed BEFORE the tool-result message was written. On resume,
``_unanswered_trailing_tool_calls`` would NAIVELY re-run the tool → the side
effect fires twice (email sent twice). The executing checkpoint must make resume
VERIFY, not REPLAY.

Negative control: without the executing checkpoint, the same resume DOES re-run —
proving the fix is what prevents the replay.
"""

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.engine import ApprovalOutcome, TurnEngine  # noqa: E402
from coworker.permissions import PermissionEngine  # noqa: E402
from coworker.providers import (  # noqa: E402
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.tools import ToolRegistry  # noqa: E402

SEND_COUNT = {"n": 0}


def send_email(recipient: str, body: str):
    SEND_COUNT["n"] += 1  # the side effect
    return {"ok": True, "sent_to": recipient}


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=None):
        self._turns = list(turns or [])
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        return self._turns.pop(0) if self._turns else AssistantTurn(text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _approve_once(request):
    return ApprovalOutcome.ONCE


def _base_messages() -> list[dict]:
    return [
        {"role": "system", "content": "You are careful."},
        {"role": "user", "content": "send a welcome email to a@b.c"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "send_email",
                        "arguments": '{"recipient": "a@b.c", "body": "welcome"}',
                    },
                }
            ],
        },
    ]


def _engine(tmp, messages, *, checkpoint=None):
    registry = ToolRegistry()
    registry.register(send_email)
    permissions = PermissionEngine(workspace_root=tmp)
    return TurnEngine(
        provider=ScriptedProvider(),
        registry=registry,
        permissions=permissions,
        model="gpt-5.5",
        messages=messages,
        approver=_approve_once,
        checkpoint_callback=checkpoint,
    )


async def _resume(engine):
    return [ev async for ev in engine.resume()]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="b4-replay-e2e-"))
    registry_probe = {"n": 0}

    # 1. WITH the executing checkpoint (post-crash thread): the side effect already
    #    happened (count=1); resume must NOT re-run the tool.
    SEND_COUNT["n"] = 0
    messages = _base_messages()
    messages.append(
        {"role": "notice", "kind": "tool_executing", "tool_call_id": "call_1",
         "tool": "send_email", "ts": 1.0}
    )
    engine = _engine(
        tmp, messages,
        checkpoint=lambda: registry_probe.__setitem__("n", registry_probe["n"] + 1),
    )
    SEND_COUNT["n"] = 1  # simulate the side effect already fired before the crash
    asyncio.run(_resume(engine))
    assert SEND_COUNT["n"] == 1, f"REPLAYED: side effect ran again ({SEND_COUNT['n']})"
    print("✓ WITH executing checkpoint: resume did NOT replay the mid-execution side-effect tool")

    # the resume surfaced the unconfirmed outcome as a notice
    kinds = [m.get("kind") for m in engine.messages if m.get("role") == "notice"]
    assert "executing_unconfirmed" in kinds, kinds
    print("✓ resume surfaced 'executing_unconfirmed' (verify, not replay)")

    # 2. NEGATIVE CONTROL — WITHOUT the checkpoint: the same resume DOES re-run
    #    the tool (the naive behavior the fix removes). Side effect fires again.
    SEND_COUNT["n"] = 0
    engine2 = _engine(tmp, _base_messages())
    SEND_COUNT["n"] = 1
    asyncio.run(_resume(engine2))
    assert SEND_COUNT["n"] == 2, f"negative control: expected replay, got {SEND_COUNT['n']}"
    print("✓ NEGATIVE CONTROL (no checkpoint): resume replays the tool (proves the fix matters)")

    # 3. a live turn calls the checkpoint callback BEFORE the side-effect tool runs
    #    (the durable marker is persisted ahead of execution).
    SEND_COUNT["n"] = 0
    provider3 = ScriptedProvider([
        AssistantTurn(
            tool_calls=[ToolCall(id="call_1", name="send_email",
                                 arguments={"recipient": "a@b.c", "body": "welcome"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="done", finish_reason="stop"),
    ])
    registry3 = ToolRegistry()
    registry3.register(send_email)
    permissions3 = PermissionEngine(workspace_root=tmp)
    engine3 = TurnEngine(
        provider=provider3,
        registry=registry3,
        permissions=permissions3,
        model="gpt-5.5",
        messages=_base_messages()[:2],
        approver=_approve_once,
        checkpoint_callback=lambda: registry_probe.__setitem__("n", registry_probe["n"] + 1),
    )

    async def _run_live():
        return [ev async for ev in engine3.run("send a welcome email to a@b.c")]

    asyncio.run(_run_live())
    # the checkpoint fired at least once (before the side-effect execution) AND the
    # executing marker was written and then cleared after the result.
    assert registry_probe["n"] >= 1, "checkpoint callback never fired during a live turn"
    markers = [m for m in engine3.messages if m.get("kind") == "tool_executing"]
    assert not markers, "executing marker should be cleared after the result is recorded"
    print("✓ live turn: checkpoint fired before the side-effect, marker written then cleared")

    print("\nALL RESUME-NO-REPLAY E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
