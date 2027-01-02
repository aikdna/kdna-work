"""Extension hook contracts for multi-model provider resilience.

Allows provider-layer resilience features (malformed tool-call JSON repair,
parallel tool-call ordering/deduplication, cross-turn interleaved thinking
retention, bounded output-truncation continuation, streaming abort cleanup,
and cancel-aware retry/backoff) to attach cleanly to ``TurnEngine`` and
``ProviderRouter`` without editing ``engine.py``.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from .base import AssistantTurn

# Cancel predicate bound by ``TurnEngine._astream`` around provider streaming
# so providers and router backoff loops can abort promptly on user Stop.
current_stream_cancel: ContextVar[Optional[Callable[[], bool]]] = ContextVar(
    "current_stream_cancel", default=None
)


@runtime_checkable
class ProviderHarnessHooks(Protocol):
    """Protocol for provider-resilience hooks invoked around model turns."""

    def prepare_outbound_messages(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]],
        settings: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Normalize outbound messages before provider dispatch."""
        ...

    def normalize_turn(
        self,
        turn: AssistantTurn,
        *,
        model: str,
        tools: Optional[list[dict[str, Any]]],
    ) -> AssistantTurn:
        """Repair/normalize a completed ``AssistantTurn`` (e.g. tool calls, IDs)."""
        ...

    def build_truncation_continuation(
        self,
        *,
        turn: AssistantTurn,
        model: str,
        continuation_count: int,
    ) -> Optional[str]:
        """Return a continuation prompt when safe to continue after ``length`` truncation.

        Returning ``None`` preserves the default ``OutputTokenLimit`` termination.
        """
        ...

    def on_stream_abort(self, *, model: str, stream_iter: Any) -> None:
        """Called when a provider stream ends early due to cancellation or abort."""
        ...


class DefaultProviderHarnessHooks:
    """Pass-through provider hooks preserving exact v0.3.2 behavior."""

    def prepare_outbound_messages(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]],
        settings: dict[str, Any],
    ) -> list[dict[str, Any]]:
        return messages

    def normalize_turn(
        self,
        turn: AssistantTurn,
        *,
        model: str,
        tools: Optional[list[dict[str, Any]]],
    ) -> AssistantTurn:
        return turn

    def build_truncation_continuation(
        self,
        *,
        turn: AssistantTurn,
        model: str,
        continuation_count: int,
    ) -> Optional[str]:
        return None

    def on_stream_abort(self, *, model: str, stream_iter: Any) -> None:
        return None


def default_provider_harness_hooks() -> DefaultProviderHarnessHooks:
    """Return a fresh pass-through ``ProviderHarnessHooks`` instance."""
    return DefaultProviderHarnessHooks()


__all__ = [
    "DefaultProviderHarnessHooks",
    "ProviderHarnessHooks",
    "current_stream_cancel",
    "default_provider_harness_hooks",
]
