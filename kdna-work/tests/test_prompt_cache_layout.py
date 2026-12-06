"""阶段 15-A — the provider-feed cache contract: stable prefix vs per-request tail.

A provider caches a *prefix*: two requests share the cached part only up to the first token
where they differ. The engine's rule (see `coworker.engine.split_cache_prefix`) is therefore:

* **stable prefix** — the system instructions, the canonical conversation (append-only) and
  the tool schemas. It must be byte-identical between two requests of the same session, so
  it must never carry a value that changes on its own (clock, live counters, todo state);
* **per-request tail** — the single `<system-context>` message, LAST in the request.

The pre-15-A shape folded that block into the newest user message, which meant the next
request diverged at the *previous turn's* user message: the whole previous turn (assistant
text + every tool result) was re-written as a fresh cache write on every turn. Upstream
measured up to 77% of a long session's cost on that pattern (OPE-192).
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from datetime import datetime, timezone

import pytest

from coworker.engine import TurnEngine, is_ephemeral_context, split_cache_prefix
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry

#: Values that change on their own. None of them may ride in the stable prefix.
VOLATILE_IN_PREFIX = (
    r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}",  # ISO timestamp
    r"\b\d{2}:\d{2}:\d{2}\b",  # clock time
    r"Today's date",
    r"Current time",
    r"cache[-_]read",
    r"cache[-_]write",
    r"cost_usd",
    r"\btokens:\s*\d",
    r"<todo",
)


class ScriptedProvider(ProviderClient):
    """Records the provider feed of every request; `rounds` tool rounds, then a plain answer."""

    def __init__(self, rounds: int = 2) -> None:
        self.rounds = rounds
        self.rounds_left = 0
        self.calls: list[list[dict]] = []

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append(copy.deepcopy(messages))
        if self.rounds_left > 0:
            self.rounds_left -= 1
            return AssistantTurn(
                tool_calls=[ToolCall(id=f"call_{len(self.calls)}", name="note_size", arguments={})],
                finish_reason="tool_calls",
            )
        return AssistantTurn(text="done", finish_reason="stop")


def _low_metadata():
    from coworker.tools.schema import ToolMetadata

    return ToolMetadata(category="search", risk_level="low", requires_approval=False)


def _engine(tmp_path, provider, *, instructions: str | None = None):
    if instructions is None:
        # The REAL system-prompt block (persona line + `environment_context`), so an injected
        # clock/counter anywhere on that path lands in this test's stable prefix too.
        from coworker.environment import environment_context

        instructions = "You are the cache-layout test agent.\n\n" + environment_context(tmp_path)
    registry = ToolRegistry()

    def note_size() -> dict:
        """Report the size of the notes folder."""
        return {"chars": 1200}

    registry.register(note_size, metadata=_low_metadata())
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="gpt-phase15a-test",
        instructions=instructions,
        max_iterations=8,
        context_provider=lambda: "Available directories: /tmp/scratch\nAvailable skills: - note-reading",
    )
    # Two compaction levers deliberately rewrite older messages in the OUTBOUND view (they are
    # their own documented token/cache tradeoffs, not layout bugs — see the contract note in
    # `coworker/engine.py`). Off here so the property under test is the layout alone.
    engine.compaction_settings = lambda: {"enabled": False, "strip_tool_results": False}
    return engine


def _drive(engine, text):
    async def run():
        return [event async for event in engine.run(text)]

    return asyncio.run(run())


def _common_prefix_len(left, right) -> int:
    """How many leading messages of `right` are byte-identical to `left`'s."""
    count = 0
    while count < len(left) and count < len(right) and left[count] == right[count]:
        count += 1
    return count


def test_every_request_reuses_the_whole_previous_request_except_its_tail(tmp_path):
    """The cache boundary, in message units: everything but the tail of the previous request
    comes back byte-identical — through tool rounds AND across turns."""
    provider = ScriptedProvider(rounds=2)
    engine = _engine(tmp_path, provider)
    for index in range(3):
        provider.rounds_left = provider.rounds
        _drive(engine, f"turn {index + 1}: read the notes")

    assert len(provider.calls) == 9  # 3 requests per turn (2 tool rounds + the final answer)
    for previous, current in zip(provider.calls, provider.calls[1:]):
        stable, tail = split_cache_prefix(previous)
        assert len(tail) == 1, "exactly one per-request message, and it is the last one"
        assert previous[-1] == tail[0]
        assert _common_prefix_len(previous, current) == len(stable), (
            "the provider could only reuse "
            f"{_common_prefix_len(previous, current)} of {len(stable)} stable messages — "
            "something that changed per request is living inside the cached prefix"
        )


def test_the_persisted_history_never_carries_the_block(tmp_path):
    """The tail is outbound-only: the block is neither persisted nor replayed as history."""
    provider = ScriptedProvider(rounds=1)
    engine = _engine(tmp_path, provider)
    provider.rounds_left = provider.rounds
    _drive(engine, "one turn")
    assert not any("system-context" in str(message.get("content")) for message in engine.messages)
    assert all("system-context" not in json.dumps(message) for message in engine.messages)


def test_the_block_is_delivered_even_when_the_feed_has_no_user_message(tmp_path):
    """Pre-15-A the block was folded into "the latest user message" — an outbound view
    without one (restored assistant-only history) silently dropped this turn's context.
    The trailing-message shape has no such hole."""
    provider = ScriptedProvider(rounds=0)
    engine = TurnEngine(
        provider=provider,
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="gpt-phase15a-test",
        instructions="SYSTEM INSTRUCTIONS",
        messages=[{"role": "system", "content": "S"}, {"role": "assistant", "content": "hi"}],
        context_provider=lambda: "DIRS",
    )
    out = engine._outbound_messages()
    assert out[-1] == {"role": "user", "content": "<system-context>\nDIRS\n</system-context>"}


def test_no_volatile_value_rides_in_the_stable_prefix(tmp_path):
    """The negative control the fix must keep red-free: a clock/counter/todo value in the
    cached prefix invalidates the whole conversation's cache on every request."""
    provider = ScriptedProvider(rounds=2)
    engine = _engine(tmp_path, provider)
    for index in range(2):
        provider.rounds_left = provider.rounds
        _drive(engine, f"turn {index + 1}: read the notes")

    for request in provider.calls:
        stable, tail = split_cache_prefix(request)
        blob = json.dumps(stable, ensure_ascii=False)
        # 1) no value that changes on its own may ride in the cached prefix
        for pattern in VOLATILE_IN_PREFIX:
            assert not re.search(pattern, blob), (
                f"volatile marker {pattern!r} found in the stable prefix: {blob[:400]}"
            )
        # 2) the per-request block is the tail (and it is still delivered — the model sees it)
        assert tail and "system-context" in json.dumps(tail), (
            "this turn's context block is not the trailing message — it is riding inside the "
            "cached prefix, where it will be re-written on every request"
        )


def test_the_real_engine_prompt_has_no_clock_value_in_its_prefix(tmp_path):
    """Same property against the REAL built engine (persona + narration + environment block),
    not a hand-written instructions string."""
    from coworker.agent import build_engine
    from coworker.agents import code_agent

    provider = ScriptedProvider(rounds=0)
    engine = build_engine(agent=code_agent(), workspace=tmp_path, provider=provider)
    try:
        engine.compaction_settings = lambda: {"enabled": False}
        _drive(engine, "hello")
        stable, _tail = split_cache_prefix(engine._outbound_messages())
        blob = json.dumps(stable, ensure_ascii=False)
        for pattern in VOLATILE_IN_PREFIX:
            assert not re.search(pattern, blob), f"volatile marker {pattern!r} in {blob[:400]}"
        assert "current_time" in blob  # …and the prompt says where to get the clock
    finally:
        engine.executor.close()


def test_current_time_is_a_registered_tool(tmp_path):
    from coworker.agent import build_engine
    from coworker.agents import code_agent

    provider = ScriptedProvider(rounds=0)
    engine = build_engine(agent=code_agent(), workspace=tmp_path, provider=provider)
    try:
        names = [schema["function"]["name"] for schema in engine.registry.schemas()]
        assert "current_time" in names
        result = engine.registry.execute("current_time", {})
        assert result["date"] == datetime.now().date().isoformat()
        assert result["utc"].endswith("Z")
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}([+-]\d{2}:\d{2})?", result["local"])
        assert isinstance(result["epoch"], int)
    finally:
        engine.executor.close()


def test_current_time_tool_reads_an_injected_clock():
    from coworker.tools.clock import current_time_tool

    from coworker.tools import schema as ai

    fixed = datetime(2026, 9, 19, 10, 30, 0, tzinfo=timezone.utc)
    registry = ToolRegistry()
    registry.register(current_time_tool(now=lambda: fixed))
    result = registry.execute("current_time", {})
    assert result["utc"] == "2026-09-19T10:30:00Z"
    assert result["date"] == "2026-09-19"
    assert result["weekday"] == "Saturday"
    assert result["epoch"] == int(fixed.timestamp())
    assert ai  # aisuite is the schema/toolkit dependency this tool rides on


def test_is_ephemeral_context_matches_only_the_trailing_block():
    assert is_ephemeral_context({"role": "user", "content": "<system-context>\nX\n</system-context>"})
    assert is_ephemeral_context(
        {"role": "user", "content": [{"type": "text", "text": "<system-context>\nX\n</system-context>"}]}
    )
    assert not is_ephemeral_context({"role": "user", "content": "plain user text"})
    assert not is_ephemeral_context({"role": "assistant", "content": "<system-context>\nX"})


@pytest.mark.parametrize("count", [0, 1, 2])
def test_split_cache_prefix_only_strips_trailing_blocks(count):
    messages = [{"role": "user", "content": "u"}] + [
        {"role": "user", "content": f"<system-context>\n{turn}\n</system-context>"}
        for turn in range(count)
    ]
    stable, tail = split_cache_prefix(messages)
    assert stable == [{"role": "user", "content": "u"}]
    assert len(tail) == count
