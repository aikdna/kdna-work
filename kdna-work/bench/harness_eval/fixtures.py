"""Deterministic offline mock providers and workspace helpers for ``bench.harness_eval``."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from coworker.engine import ApprovalOutcome, PermissionRequest, TurnEngine
from coworker.permissions import Mode, PermissionEngine
from coworker.providers.base import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    StreamChunk,
    TokenUsage,
)
from coworker.tools import ToolRegistry


async def approve_all(_req: PermissionRequest) -> ApprovalOutcome:
    """Deterministic approver for automated offline harness evaluation."""
    return ApprovalOutcome.ONCE


class ScriptedProvider(ProviderClient):
    """Deterministic offline provider driven by an explicit turn script or callback."""

    def __init__(
        self,
        turns: Optional[list[AssistantTurn]] = None,
        *,
        handler: Optional[Callable[[list[dict[str, Any]], int], AssistantTurn]] = None,
        capabilities_override: Optional[ModelCapabilities] = None,
    ) -> None:
        self._turns = list(turns or [])
        self._handler = handler
        self._caps = capabilities_override or ModelCapabilities(
            tools=True, vision=False, pdf=False, parallel_tool_calls=True, streaming=True
        )
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        **settings: Any,
    ) -> AssistantTurn:
        idx = len(self.calls)
        self.calls.append({"model": model, "messages": list(messages), "tools": tools, "settings": dict(settings)})
        if self._handler is not None:
            return self._handler(messages, idx)
        if idx < len(self._turns):
            return self._turns[idx]
        return AssistantTurn(text="done", usage=TokenUsage(input=120, output=16))

    def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        **settings: Any,
    ) -> Iterator[StreamChunk]:
        turn = self.complete(model=model, messages=messages, tools=tools, **settings)
        if turn.reasoning:
            yield StreamChunk(reasoning_delta=turn.reasoning)
        if turn.text:
            yield StreamChunk(text_delta=turn.text)
        yield StreamChunk(turn=turn)

    def capabilities(self, model: str) -> ModelCapabilities:
        return self._caps


def build_eval_engine(
    *,
    provider: ProviderClient,
    workspace: Path,
    registry: Optional[ToolRegistry] = None,
    model: str = "mock:eval-model",
    instructions: str = "You are a deterministic engineering assistant.",
    **engine_kwargs: Any,
) -> TurnEngine:
    """Create a real ``TurnEngine`` bound to a temporary workspace for benchmark execution."""
    reg = registry if registry is not None else ToolRegistry()
    perms = PermissionEngine(workspace_root=workspace, mode=Mode.AUTO)
    return TurnEngine(
        provider=provider,
        registry=reg,
        permissions=perms,
        model=model,
        instructions=instructions,
        approver=approve_all,
        **engine_kwargs,
    )


def run_turn_sync(engine: TurnEngine, prompt: str, **kwargs: Any) -> list[Any]:
    """Run ``engine.run(...)`` to completion in a fresh event loop and return all events."""

    async def _collect() -> list[Any]:
        events: list[Any] = []
        async for ev in engine.run(prompt, **kwargs):
            events.append(ev)
        return events

    return asyncio.run(_collect())


def sample_kdna_active_meta() -> dict[str, Any]:
    """Return realistic mounted `.kdna` metadata matching ``kdna_injection`` shape."""
    return {
        "asset_id": "engineering.release-safety",
        "title": "Release Safety Judgment",
        "version": "1.2.0",
        "selection_mode": "selected",
        "applied": True,
        "adopted_count": 2,
        "judgment_ids": ["J-01", "J-02"],
        "adopted": [
            {
                "section": "judgments",
                "index": 0,
                "digest": "a1b2c3d4e5f60708",
                "judgment_id": "J-01",
            },
            {
                "section": "judgments",
                "index": 1,
                "digest": "0807f6e5d4c3b2a1",
                "judgment_id": "J-02",
            },
        ],
    }
