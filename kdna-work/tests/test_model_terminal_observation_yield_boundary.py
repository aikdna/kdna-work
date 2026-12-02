"""Four offline audit timing controls at ERROR/COMPACTED public yield boundaries.

Contributor: terminal_observation_independent. NOT RUN by the contributor.
Copy beside the frozen 19-control test in the parent's isolated test checkout.
This file deliberately does not force gc.collect() or close private child frames:
those would hide whether public run.aclose() actually settles the observation.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from coworker.events import EventType
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, StreamChunk
from coworker.providers.base import ProviderModelSource, TokenUsage

from test_model_terminal_observation import (
    ERROR, REASONING, REPORTED, TEXT,
    assert_persisted, collect, isolated_state, make_engine, terminal_events,
)


class BoundaryProvider(ProviderClient):
    """A's first attempt fails; retry A and next request B yield existing metadata."""

    def __init__(self, boundary):
        self.boundary = boundary
        self.calls = []

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, **kwargs):
        raise AssertionError("This control must use the existing stream API")

    def stream(self, *, messages, **kwargs):
        request = next(message["content"] for message in reversed(messages)
                       if message.get("role") == "user")
        assert request in {"A", "B"}
        self.calls.append({"request": request, "messages": deepcopy(messages)})
        attempt = sum(call["request"] == request for call in self.calls)
        if request == "A" and attempt == 1:
            yield StreamChunk(text_delta=TEXT, reasoning_delta=REASONING)
            if self.boundary == "error":
                raise RuntimeError(ERROR)
            # A marker accepted by the unchanged is_context_overflow helper.
            raise RuntimeError("maximum context length exceeded")
        text = "current A retry answer" if request == "A" else "current B answer"
        yield StreamChunk(turn=AssistantTurn(
            text=text, finish_reason="stop",
            usage=TokenUsage(input=17 if request == "A" else 29, output=7),
            model_source=ProviderModelSource(
                source="synthetic.model", status="reported", reported_models=(REPORTED,),
            ),
            raw={"response": TEXT},
        ))


async def scheduling_checkpoints():
    # Public outer aclose does not promise synchronous child aclose. Permit two
    # loop checkpoints to run already-scheduled async-generator cleanup. Do not
    # trigger GC, loop shutdown, delayed retry, or an arbitrary sleep timeout.
    await asyncio.sleep(0)
    await asyncio.sleep(0)


@pytest.mark.parametrize("boundary", ["error", "compacted"])
@pytest.mark.parametrize("finish_mode", ["exhaust", "outer_aclose"])
def test_public_error_or_compacted_boundary_observes_attempt_once_before_next_run(
    tmp_path, boundary, finish_mode,
):
    client = BoundaryProvider(boundary)
    engine, ledger, audit, seen = make_engine(tmp_path, client)
    forced = []

    async def compact_boundary(*, force=False):
        # This only selects the pre-existing context-overflow control branch.
        # No actual summary, provider complete, source change or integration.
        assert force is True
        forced.append(force)
        return "Synthetic accepted compaction boundary."

    engine._compact_now = compact_boundary

    async def scenario():
        loop = asyncio.get_running_loop()
        first = engine.run("A")
        prefix_events = []
        remainder = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            loop.set_default_executor(pool)
            try:
                expected_boundary = (EventType.ERROR if boundary == "error"
                                     else EventType.COMPACTED)
                while True:
                    event = await anext(first)
                    prefix_events.append(event)
                    if event.type is expected_boundary:
                        break
                # The inner generator is still suspended inside except: audit is
                # legitimately absent at the outward ERROR/COMPACTED yield.
                at_yield = deepcopy(terminal_events(seen))
                history_at_yield = deepcopy(engine.messages)
                overflow_at_yield = engine._overflow_compactions
                if finish_mode == "exhaust":
                    remainder = [event async for event in first]
                else:
                    await first.aclose()
                    await scheduling_checkpoints()
                before_b = deepcopy(terminal_events(seen))
                prefix = deepcopy(engine.messages)
                second_events = await collect(engine, "B")
                after_b = deepcopy(terminal_events(seen))
                return {
                    "prefix_events": prefix_events, "remainder": remainder,
                    "at_yield": at_yield, "history_at_yield": history_at_yield,
                    "overflow_at_yield": overflow_at_yield, "before_b": before_b,
                    "prefix": prefix, "second_events": second_events, "after_b": after_b,
                }
            finally:
                # Close the public iterator on success or assertion failure and
                # explicitly join all test-owned provider executor threads.
                await first.aclose()

    try:
        result = asyncio.run(scenario())
        # Establish unchanged business behavior before audit-timing assertions.
        expected_requests = (["A", "A", "B"] if boundary == "compacted"
                             and finish_mode == "exhaust" else ["A", "B"])
        assert [call["request"] for call in client.calls] == expected_requests
        assert result["second_events"][-1].type is EventType.TURN_END
        assert result["second_events"][-1].data["status"] == "completed"
        assert not any(event.type is EventType.ERROR for event in result["second_events"])
        assert engine.messages[:len(result["prefix"])] == result["prefix"]
        assert engine.messages[-1]["content"] == "current B answer"
        assert all("terminal" not in message and "_model_source" not in message
                   for call in client.calls for message in call["messages"])
        assert all("terminal" not in message and "finish_reason" not in message
                   for message in engine.messages)

        first_assistants = [message for message in result["history_at_yield"]
                            if message.get("role") == "assistant"]
        if boundary == "error":
            first_assistant, = first_assistants
            assert first_assistant["content"] == TEXT
            assert first_assistant["reasoning"] == REASONING
            assert result["history_at_yield"][-1]["kind"] == "error"
            assert forced == [] and result["overflow_at_yield"] == 0
            assert result["remainder"] == []
        else:
            # This is existing overflow behavior: streamed partial history is not
            # appended before the accepted compaction's retry/consumer close.
            assert first_assistants == []
            assert result["history_at_yield"][-1]["kind"] == "compacted"
            assert forced == [True] and result["overflow_at_yield"] == 1
            if finish_mode == "exhaust":
                assert result["remainder"][-1].type is EventType.TURN_END
                assert result["remainder"][-1].data["status"] == "completed"
                assert result["prefix"][-1]["content"] == "current A retry answer"
            else:
                assert result["remainder"] == []

        rows = ledger.rows()
        assert len(rows) == len(expected_requests)
        assert len({row["call_id"] for row in rows}) == len(rows)
        assert rows[0]["outcome"] == "error" and rows[0]["usage_known"] == 0
        assert all(row["outcome"] == "ok" and row["usage_known"] == 1 for row in rows[1:])

        # Observation assertions: an original-source RED must fail here, after
        # successful fixtures/public business behavior, not at an import/new API.
        assert result["at_yield"] == []
        expected_a_observations = 2 if len(expected_requests) == 3 else 1
        assert len(result["before_b"]) == expected_a_observations, (
            "A's observation was missing/deferred after public finish/aclose "
            "and before the next public run"
        )
        unknown = {
            "finish_reason": None, "finish_reason_present": False,
            "terminal_turn_received": False, "structured_tool_count": None, "call_id": None,
        }
        first_observation = result["before_b"][0]
        assert first_observation["status"] == "unavailable"
        assert first_observation["arguments"] == {"model_source": None, "terminal": unknown}
        assert result["after_b"][:expected_a_observations] == result["before_b"]
        assert len(result["after_b"]) == expected_a_observations + 1
        # No additional observation is allowed to land only during run shutdown.
        assert terminal_events(seen) == result["after_b"]
        correlated = result["after_b"][1:]
        assert len(correlated) == len(rows) - 1
        for observation, row in zip(correlated, rows[1:]):
            assert observation["arguments"]["terminal"] == {
                "finish_reason": "stop", "finish_reason_present": True,
                "terminal_turn_received": True, "structured_tool_count": 0,
                "call_id": row["call_id"],
            }
            assert observation["arguments"]["model_source"]["call_id"] == row["call_id"]
            assert observation["arguments"]["terminal"]["call_id"] != rows[0]["call_id"]
        assert_persisted(audit, seen)
    finally:
        # asyncio.run has finished/shut down child async generators before this.
        audit.close()

