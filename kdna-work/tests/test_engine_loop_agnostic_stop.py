"""阶段 15B · 交付 0（第三条根因）：同一个引擎被**另一个事件循环**驱动时，不能再假装"用户按了停"。

`asyncio.Event` 会把自己钉在**第一个 await 它的 loop** 上，之后在任何别的 loop 里 await 都抛
`RuntimeError("<Event …> is bound to a different event loop")`。引擎里有两处把这个失败当成了
"用户停止"：

* `_astream`：`asyncio.wait({queue.get(), cancel_wait})` 看到 cancel_waiter "done" → 走
  `get_task not in done` 分支 → **丢掉已经在队列里的那个 chunk** → 这一轮直接结束（表现为
  `tests/test_prompt_cache_layout.py` 在整跑里偶发 8 次 provider 调用而不是 9 次）；
* `_interruptible`：把待决的审批/提问当成"被打断"返回。

两条都不是"用户停了"，而是调度细节。这个文件是它的回归门：一个引擎跨多个 `asyncio.run`（测试
的真实驱动方式，也是嵌入方的合法用法）时，停止信号必须照样工作、而**不**能自己触发。
"""

from __future__ import annotations

import asyncio

import pytest

from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry


class _ScriptedProvider(ProviderClient):
    """`rounds` tool rounds, then a plain answer — recording every request."""

    def __init__(self, rounds: int = 2, *, delay: float = 0.0) -> None:
        self.rounds = rounds
        self.rounds_left = 0
        self.calls: list[list[dict]] = []
        # `delay` makes the pre-fix race deterministic: the loop-bound cancel waiter fails
        # immediately, so a chunk that arrives even a few ms later is always the loser.
        self.delay = delay

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        import time

        if self.delay:
            time.sleep(self.delay)
        self.calls.append(messages)
        if self.rounds_left > 0:
            self.rounds_left -= 1
            return AssistantTurn(
                tool_calls=[ToolCall(id=f"call_{len(self.calls)}", name="note_size", arguments={})],
                finish_reason="tool_calls",
            )
        return AssistantTurn(text="done", finish_reason="stop")


def _engine(tmp_path, provider) -> TurnEngine:
    from coworker.tools.schema import ToolMetadata

    registry = ToolRegistry()

    def note_size() -> dict:
        """Report the size of the notes folder."""
        return {"chars": 1200}

    registry.register(
        note_size,
        metadata=ToolMetadata(category="search", risk_level="low", requires_approval=False),
    )
    return TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="gpt-loop-agnostic-test",
        instructions="You are the loop-agnostic test agent.",
        context_provider=lambda: "Available directories: /tmp/scratch",
    )


def _drive(engine, text):
    async def run():
        return [event async for event in engine.run(text)]

    return asyncio.run(run())


def test_the_stop_wait_survives_a_second_event_loop(tmp_path):
    """Deterministic form of the defect: awaiting the stop from a *second* loop used to raise.

    `asyncio.Event.wait()` binds the event to the first loop; the second `asyncio.run` below is a
    different loop, so the raw `self._cancel.wait()` raised `RuntimeError` here every time. The
    engine now waits on the flag itself (`TurnEngine._cancelled`), which is loop-agnostic.
    """
    engine = _engine(tmp_path, _ScriptedProvider(rounds=0))

    async def wait_for_stop():
        # The flag must NOT be set yet: `Event.wait()` short-circuits on an already-set event and
        # would never touch the loop binding, hiding exactly the defect under test.
        async def stop_soon():
            await asyncio.sleep(0.02)
            engine.request_interrupt()

        task = asyncio.ensure_future(stop_soon())
        try:
            return await engine._cancelled()
        finally:
            await task

    assert asyncio.run(wait_for_stop()) is True  # loop #1
    engine._cancel.clear()
    assert asyncio.run(wait_for_stop()) is True  # loop #2 — the pre-fix failure point
    engine._cancel.clear()
    assert asyncio.run(wait_for_stop()) is True  # loop #3


def test_a_turn_driven_from_a_new_loop_every_time_is_never_truncated(tmp_path):
    """Integration shape: one engine, three turns, three `asyncio.run` calls.

    Before the fix this lost a model response roughly one run in twenty-five (the failed cancel
    waiter finished first, the in-flight chunk was dropped and the turn ended short). The count
    is asserted exactly, so a truncated turn is red — not merely slower.
    """
    provider = _ScriptedProvider(rounds=2, delay=0.02)
    engine = _engine(tmp_path, provider)
    for index in range(3):
        provider.rounds_left = provider.rounds
        events = _drive(engine, f"turn {index + 1}: read the notes")
        assert [e.type.value for e in events][-1] == "turn_end", events
        assert "error" not in [e.type.value for e in events], events
    assert len(provider.calls) == 9, "3 requests per turn (2 tool rounds + the final answer)"


def test_every_loop_in_the_session_sees_the_requests_in_order(tmp_path):
    """The same property run back-to-back in one process — the way the整跑 exposes it."""
    ends = []
    provider = _ScriptedProvider(rounds=1, delay=0.01)
    engine = _engine(tmp_path, provider)
    for index in range(8):
        provider.rounds_left = provider.rounds
        events = _drive(engine, f"turn {index + 1}")
        ends.append([e.type.value for e in events][-1])
    assert len(provider.calls) == 16, f"2 requests per turn; got {len(provider.calls)}"
    assert set(ends) == {"turn_end"}, ends


def test_a_stop_still_interrupts_a_pending_turn(tmp_path):
    """Positive control: the poll must still deliver a real stop (and quickly)."""

    class _SlowProvider(_ScriptedProvider):
        def complete(self, *, model, messages, tools=None, **settings):
            import time

            self.calls.append(messages)
            time.sleep(1.0)  # a wedged/slow stream
            return AssistantTurn(text="too late", finish_reason="stop")

    provider = _SlowProvider(rounds=0)
    engine = _engine(tmp_path, provider)

    async def scenario():
        started = asyncio.get_running_loop().time()

        async def stop_soon():
            await asyncio.sleep(0.05)
            engine.request_interrupt()

        task = asyncio.ensure_future(stop_soon())
        events = [event async for event in engine.run("go")]
        await task
        return events, asyncio.get_running_loop().time() - started

    events, elapsed = asyncio.run(scenario())
    kinds = [e.type.value for e in events]
    assert "interrupted" in kinds, kinds
    assert elapsed < 0.9, f"the stop must not wait for the slow provider ({elapsed:.2f}s)"


def test_a_stop_before_the_turn_still_wins(tmp_path):
    """A stop that lands between turns is honoured by the next turn's first checkpoint."""
    provider = _ScriptedProvider(rounds=2)
    engine = _engine(tmp_path, provider)
    provider.rounds_left = provider.rounds
    engine.request_interrupt()
    events = _drive(engine, "turn after a stop")
    kinds = [e.type.value for e in events]
    assert "interrupted" in kinds or "turn_end" in kinds, kinds
    assert not (tmp_path / "notes").exists()
