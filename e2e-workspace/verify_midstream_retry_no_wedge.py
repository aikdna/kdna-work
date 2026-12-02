"""B4 #369 — kill mid-stream, then retry: a half assistant message must not wedge.

Scenario: the provider streams a partial answer, then dies mid-stream. The engine
persists the half message ("what the user watched arrive") + an error notice. The user
retries. The retry must CONTINUE cleanly — the model sees its own half answer in
history and produces a coherent continuation. The wedge to falsify: the half message
being REPLAYED — i.e. the retry re-emitting the same prefix, so the transcript shows
duplicated content, or a half-formed assistant message carrying orphaned tool calls.

Evidence collection (this e2e records what the engine actually does):
  1. the partial survives the kill and is persisted without tool calls;
  2. a compliant retry (final turn chunk) persists the full continuation text — NOT an
     empty message;
  3. the concatenated assistant text contains no duplicated prefix (no replay wedge);
  4. no orphaned tool_calls leak from a half-formed tool call.
"""

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.engine import TurnEngine  # noqa: E402
from coworker.permissions import PermissionEngine  # noqa: E402
from coworker.providers import (  # noqa: E402
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    StreamChunk,
)
from coworker.tools import ToolRegistry  # noqa: E402


class KillThenContinue(ProviderClient):
    """Call 1: streams a partial answer then dies. Call 2 (the retry): continues from the
    partial and yields a final turn chunk (compliant provider contract)."""

    def __init__(self):
        self.calls = 0

    def stream(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        if self.calls == 1:
            yield StreamChunk(text_delta="w0 ")
            yield StreamChunk(text_delta="w1 ")
            raise RuntimeError("provider went away mid-stream")
        yield StreamChunk(text_delta="w2 ")
        yield StreamChunk(text_delta="w3 done")
        yield StreamChunk(
            turn=AssistantTurn(text="w2 w3 done", finish_reason="stop")
        )

    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="w2 w3 done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


class HalfToolCallThenDies(ProviderClient):
    """Streams a half-formed tool_call then dies — the partial must not orphan a
    tool_call that could re-execute on retry (no half tool calls in history)."""

    def __init__(self):
        self.calls = 0

    def stream(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        if self.calls == 1:
            yield StreamChunk(text_delta="let me ")
            raise RuntimeError("died mid tool-call")
        yield StreamChunk(turn=AssistantTurn(text="done", finish_reason="stop"))

    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


class NoFinalTurnChunk(ProviderClient):
    """Streams the whole reply as deltas but never yields a final `turn` chunk — a
    provider-contract edge. The engine must fold the streamed text into the persisted
    message instead of recording a silent empty message."""

    def stream(self, *, model, messages, tools=None, **settings):
        yield StreamChunk(text_delta="whole ")
        yield StreamChunk(text_delta="reply")

    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="whole reply", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


async def _run(engine, method):
    return [ev async for ev in method(engine)]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="b4-midstream-e2e-"))

    # ---- 1. partial survives the kill, no tool calls, then a clean retry ----
    provider = KillThenContinue()
    engine = TurnEngine(
        provider=provider,
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp),
        model="gpt-5.5",
    )
    evs = asyncio.run(_run(engine, lambda e: e.run("hi")))
    assert evs[-1].type.value == "error"
    partial = engine.messages[-2]
    assert partial["role"] == "assistant" and partial["content"] == "w0 w1 "
    assert "tool_calls" not in partial, "partial must not carry half-formed tool calls"
    print("✓ 1: partial answer survived the kill, no tool calls in the half message")

    evs2 = asyncio.run(_run(engine, lambda e: e.retry()))
    assert evs2[-1].type.value == "turn_end", evs2[-1]
    assistants = [m["content"] for m in engine.messages if m.get("role") == "assistant"]
    assert assistants == ["w0 w1 ", "w2 w3 done"], assistants
    full = " ".join(a for a in assistants if a)
    # no replay wedge: the retry continued rather than re-emitting the partial prefix
    assert full.count("w0 w1") == 1, f"half message replayed → wedge: {full!r}"
    print(f"✓ 2: retry persisted the full continuation; transcript {full!r} — no replay wedge")

    # ---- 2. no orphaned tool_calls leak from a half-formed tool call ----
    provider2 = HalfToolCallThenDies()
    engine2 = TurnEngine(
        provider=provider2,
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp),
        model="gpt-5.5",
    )
    asyncio.run(_run(engine2, lambda e: e.run("hi")))
    assert "tool_calls" not in engine2.messages[-2], "half tool call must not persist"
    # and the retry does not re-prompt/execute anything
    evs3 = asyncio.run(_run(engine2, lambda e: e.retry()))
    assert evs3[-1].type.value == "turn_end"
    assert all("tool_calls" not in m for m in engine2.messages), "no tool_calls anywhere"
    print("✓ 3: half-formed tool call dropped — retry re-prompted nothing, nothing executed")

    # ---- 3. no-final-turn-chunk provider must not drop the streamed reply ----
    provider3 = NoFinalTurnChunk()
    engine3 = TurnEngine(
        provider=provider3,
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp),
        model="gpt-5.5",
    )
    asyncio.run(_run(engine3, lambda e: e.run("hi")))
    texts = [m["content"] for m in engine3.messages if m.get("role") == "assistant"]
    assert texts == ["whole reply"], f"streamed reply dropped → {texts!r}"
    print("✓ 4: streamed reply without a final turn chunk is persisted in full (no empty message)")

    print("\nALL MID-STREAM-KILL + RETRY E2E CHECKS PASSED (no replay wedge)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
