"""Unit tests verifying TurnEngine harness, tool, and provider extension seams."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any, Iterator

from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.events import EventType
from coworker.harness import (
    DefaultCompactionHook,
    DefaultDoomLoopDetector,
    DefaultPromptCacheAuditor,
    DefaultToolOutputSpillHook,
    DefaultTurnCheckpointHook,
    DoomLoopAction,
    HarnessHooks,
    SpillResult,
)
from coworker.permissions import Mode, PermissionEngine
from coworker.providers.base import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    StreamChunk,
    TokenUsage,
    ToolCall,
)
from coworker.providers.hooks import (
    DefaultProviderHarnessHooks,
    current_stream_cancel,
)
from coworker.tools import ToolRegistry
from coworker.tools.builtin_files import files as builtin_file_tools
from coworker.tools.hooks import DefaultToolExecutionHooks, DiagnosticsOutcome
from coworker.tools.registry import current_tool_output_sink


async def _approve_all(_req: Any) -> ApprovalOutcome:
    return ApprovalOutcome.ONCE


class _StubProvider(ProviderClient):
    def __init__(self, turns: list[AssistantTurn]) -> None:
        self._turns = list(turns)
        self.calls: list[dict[str, Any]] = []

    def complete(self, *, model, messages, tools=None, **settings) -> AssistantTurn:
        idx = len(self.calls)
        self.calls.append({"model": model, "messages": list(messages), "tools": tools})
        if idx < len(self._turns):
            return self._turns[idx]
        return AssistantTurn(text="done", usage=TokenUsage(input=10, output=4))

    def stream(self, *, model, messages, tools=None, **settings) -> Iterator[StreamChunk]:
        turn = self.complete(model=model, messages=messages, tools=tools, **settings)
        if turn.text:
            yield StreamChunk(text_delta=turn.text)
        yield StreamChunk(turn=turn)

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(tools=True, vision=False, pdf=False, parallel_tool_calls=True, streaming=True)


def _run_turn(engine: TurnEngine, prompt: str) -> list[Any]:
    async def _collect() -> list[Any]:
        return [ev async for ev in engine.run(prompt)]

    return asyncio.run(_collect())


def test_tool_output_delta_streaming_bridge(tmp_path: Path) -> None:
    """Serial tools emitting via current_tool_output_sink produce live TOOL_OUTPUT_DELTA events."""

    def streaming_tool() -> str:
        """Emit two live chunks before returning."""
        sink = current_tool_output_sink.get()
        assert sink is not None
        sink("stdout", "line-1\n")
        sink("stderr", "warn-1\n")
        return "line-1\nwarn-1\n"

    reg = ToolRegistry()
    reg.register(streaming_tool)
    provider = _StubProvider(
        [
            AssistantTurn(tool_calls=[ToolCall(id="c1", name="streaming_tool", arguments={})]),
            AssistantTurn(text="complete"),
        ]
    )
    engine = TurnEngine(
        provider=provider,
        registry=reg,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="mock:seam",
        approver=_approve_all,
    )
    events = _run_turn(engine, "Run streaming tool")
    delta_indices = [i for i, ev in enumerate(events) if ev.type is EventType.TOOL_OUTPUT_DELTA]
    finish_index = next(i for i, ev in enumerate(events) if ev.type is EventType.TOOL_FINISHED)

    assert len(delta_indices) == 2
    assert all(idx < finish_index for idx in delta_indices)
    assert events[delta_indices[0]].data["stream"] == "stdout"
    assert events[delta_indices[0]].data["text"] == "line-1\n"
    assert events[delta_indices[1]].data["stream"] == "stderr"
    assert events[delta_indices[1]].data["text"] == "warn-1\n"


def test_doom_loop_brake_and_stop_hook(tmp_path: Path) -> None:
    """Custom DoomLoopDetector can inject a corrective brake before halting on repeated failure."""
    (tmp_path / "f.py").write_text("X = 1\n", encoding="utf-8")
    reg = ToolRegistry()
    reg.register_all(builtin_file_tools(root=tmp_path, allow_write=True))

    class _BrakeThenStop(DefaultDoomLoopDetector):
        def __init__(self) -> None:
            self.seen = 0

        def reset(self) -> None:
            self.seen = 0

        def observe(self, **kwargs: Any) -> DoomLoopAction | None:
            if kwargs["status"] != "ok":
                self.seen += 1
                if self.seen == 1:
                    return DoomLoopAction(
                        kind="brake",
                        code="custom_brake",
                        tool=kwargs["tool_name"],
                        target=kwargs["target"],
                        count=self.seen,
                        guidance="Custom brake: inspect the file before retrying.",
                    )
                if self.seen >= 2:
                    return DoomLoopAction(
                        kind="stop",
                        code="custom_stop",
                        tool=kwargs["tool_name"],
                        target=kwargs["target"],
                        count=self.seen,
                    )
            return None

    provider = _StubProvider(
        [
            AssistantTurn(
                tool_calls=[
                    ToolCall(id="c1", name="replace_in_file", arguments={"path": "f.py", "old": "NOPE", "new": "X = 2"})
                ]
            ),
            AssistantTurn(
                tool_calls=[
                    ToolCall(id="c2", name="replace_in_file", arguments={"path": "f.py", "old": "X = 1", "new": "X = 2"})
                ]
            ),
            AssistantTurn(text="fixed"),
        ]
    )
    engine = TurnEngine(
        provider=provider,
        registry=reg,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="mock:seam",
        approver=_approve_all,
        harness_hooks=HarnessHooks(doom_loop=_BrakeThenStop()),
    )
    events = _run_turn(engine, "Edit f.py")
    assert any(ev.type is EventType.TURN_END and ev.data.get("status") == "completed" for ev in events)
    assert (tmp_path / "f.py").read_text(encoding="utf-8") == "X = 2\n"
    assert any("Custom brake:" in str(m.get("content") or "") for m in engine.messages)


def test_provider_hooks_normalize_prepare_truncation_and_abort(tmp_path: Path) -> None:
    """ProviderHarnessHooks intercepts outbound messages, turn normalization, continuation, and abort."""
    prepared_calls: list[str] = []
    aborted_iters: list[Any] = []

    class _CustomProviderHooks(DefaultProviderHarnessHooks):
        def prepare_outbound_messages(self, *, model, messages, tools, settings):
            prepared_calls.append(model)
            return messages

        def normalize_turn(self, turn, *, model, tools):
            if turn.text == "raw":
                return AssistantTurn(
                    text="normalized",
                    finish_reason=turn.finish_reason,
                    usage=turn.usage,
                )
            return turn

        def build_truncation_continuation(self, *, turn, model, continuation_count):
            if continuation_count == 0:
                return "Continue from where you stopped."
            return None

        def on_stream_abort(self, *, model, stream_iter):
            aborted_iters.append(stream_iter)
            if hasattr(stream_iter, "close"):
                stream_iter.close()

    provider = _StubProvider(
        [
            AssistantTurn(text="raw", finish_reason="length"),
            AssistantTurn(text="continued cleanly", finish_reason="stop"),
        ]
    )
    engine = TurnEngine(
        provider=provider,
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="mock:seam",
        approver=_approve_all,
        provider_hooks=_CustomProviderHooks(),
    )
    events = _run_turn(engine, "Generate long text")
    assert len(prepared_calls) == 2
    assert any(ev.type is EventType.TURN_END and ev.data.get("status") == "completed" for ev in events)
    texts = [m.get("content") for m in engine.messages if m.get("role") == "assistant"]
    assert texts == ["normalized", "continued cleanly"]

    # Verify stream abort hook + current_stream_cancel predicate
    closed = threading.Event()
    saw_cancel_ctx = False

    class _SlowProvider(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            return AssistantTurn(text="unused")

        def stream(self, *, model, messages, tools=None, **settings):
            nonlocal saw_cancel_ctx
            saw_cancel_ctx = current_stream_cancel.get() is not None
            try:
                yield StreamChunk(text_delta="part")
                time.sleep(0.2)
                yield StreamChunk(turn=AssistantTurn(text="part"))
            finally:
                closed.set()

        def capabilities(self, model: str) -> ModelCapabilities:
            return ModelCapabilities(tools=True)

    async def _run_abort() -> None:
        eng = TurnEngine(
            provider=_SlowProvider(),
            registry=ToolRegistry(),
            permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
            model="mock:seam",
            approver=_approve_all,
            provider_hooks=_CustomProviderHooks(),
        )
        async for ev in eng.run("Stream"):
            if ev.type is EventType.ASSISTANT_DELTA:
                eng.request_interrupt()

    asyncio.run(_run_abort())
    assert saw_cancel_ctx is True
    assert len(aborted_iters) >= 1
    assert closed.wait(timeout=0.5) is True


def test_tool_and_spill_and_cache_audit_hooks(tmp_path: Path) -> None:
    """Custom tool diagnostics, write-sync, spill hook, and cache auditor attach cleanly."""
    (tmp_path / "m.py").write_text("A = 1\n", encoding="utf-8")
    writes_synced: list[str] = []
    spill_called: list[str] = []

    class _CustomToolHooks(DefaultToolExecutionHooks):
        def post_edit_diagnostics(self, **kwargs: Any) -> DiagnosticsOutcome:
            return DiagnosticsOutcome(
                content=f"{kwargs['content']}\n[diag-hook:ok]",
                file_trace={"errors": 0, "file": "m.py", "block_tokens": 3},
            )

        def on_write_succeeded(self, **kwargs: Any) -> None:
            writes_synced.append(str(kwargs["tool_name"]))

    class _CustomSpillHook(DefaultToolOutputSpillHook):
        def process_tool_output(self, **kwargs: Any) -> SpillResult | None:
            spill_called.append(str(kwargs["tool_name"]))
            return None

    class _CustomCompactionHook(DefaultCompactionHook):
        pass

    class _CustomCheckpointHook(DefaultTurnCheckpointHook):
        pass

    reg = ToolRegistry()
    reg.register_all(builtin_file_tools(root=tmp_path, allow_write=True))
    provider = _StubProvider(
        [
            AssistantTurn(
                tool_calls=[
                    ToolCall(id="c1", name="write_file", arguments={"path": "m.py", "content": "A = 2\n"})
                ]
            ),
            AssistantTurn(text="done"),
        ]
    )
    engine = TurnEngine(
        provider=provider,
        registry=reg,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="mock:seam",
        approver=_approve_all,
        edit_diagnostics=True,
        harness_hooks=HarnessHooks(
            compaction=_CustomCompactionHook(),
            spill=_CustomSpillHook(),
            cache_auditor=DefaultPromptCacheAuditor(),
            checkpoints=_CustomCheckpointHook(),
        ),
        tool_hooks=_CustomToolHooks(),
    )
    _run_turn(engine, "Update m.py")
    assert writes_synced == ["write_file"]
    assert spill_called == ["write_file"]
    assert engine._last_cache_audit is not None
    assert engine._last_cache_audit.stable is True
    tool_msg = next(m for m in engine.messages if m.get("role") == "tool")
    assert "[diag-hook:ok]" in str(tool_msg.get("content") or "")
