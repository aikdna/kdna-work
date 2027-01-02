"""Typed Protocol contracts for the agent turn-loop harness seams.

These interfaces decouple context engineering (compaction, tool-output spilling
and slicing, doom-loop detection, prompt-cache prefix auditing, and turn
checkpoint hooks) from ``TurnEngine`` so each subsystem can evolve independently
with zero regressions to the default execution path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class SpillResult:
    """Normalized outcome from ``ToolOutputSpillHook.process_tool_output``."""

    inline_content: str
    meta: dict[str, Any]
    kind: Literal["spill", "truncate"] = "spill"
    truncated_original: Optional[str] = None


@dataclass(frozen=True)
class DoomLoopAction:
    """Action requested by ``DoomLoopDetector.observe`` when a stall/loop is detected.

    * ``kind == "brake"``: inject a bounded self-correction guidance message via
      the engine's steering channel so the model can pivot cleanly.
    * ``kind == "stop"``: halt the turn immediately with a structured stop code.
    """

    kind: Literal["brake", "stop"]
    code: str
    tool: str
    target: str
    count: int
    guidance: str = ""


@dataclass(frozen=True)
class PromptCacheAuditResult:
    """Read-only observation produced by ``PromptCacheAuditor.audit_request``."""

    stable: bool
    prefix_sha256: str
    system_blocks: int
    drift_reason: str = ""
    drift_index: Optional[int] = None
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class CompactionHook(Protocol):
    """Extension seam around outbound context compaction and tool-output pruning."""

    def enrich_compaction_context(
        self,
        *,
        messages: Sequence[Mapping[str, Any]],
        kdna_active: Optional[Mapping[str, Any]],
        prior: Any,
    ) -> dict[str, Any]:
        """Extract supplemental structured anchors before compaction runs."""
        ...

    def post_apply_outbound(
        self,
        *,
        messages: list[dict[str, Any]],
        compaction_state: Any,
        kdna_active: Optional[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Post-process the outbound compacted message view without mutating history."""
        ...

    def prune_outbound(
        self,
        *,
        messages: Sequence[Mapping[str, Any]],
        context_tokens: Optional[int],
        context_tokens_source: str,
        enabled: bool,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Prune stale outbound tool payloads while preserving protected tools."""
        ...


@runtime_checkable
class ToolOutputSpillHook(Protocol):
    """Extension seam for oversized tool-output spill-to-disk and truncation."""

    def process_tool_output(
        self,
        *,
        tool_name: str,
        tool_call_id: str,
        status: str,
        content: str,
        raw_result: Any,
        spill_root: Optional[Path],
        truncate_enabled: bool,
        public_preview: bool,
    ) -> Optional[SpillResult]:
        """Return a ``SpillResult`` when content was offloaded, or ``None`` to keep inline."""
        ...


@runtime_checkable
class DoomLoopDetector(Protocol):
    """Extension seam for detecting repeated failing or no-op tool call loops."""

    def reset(self) -> None:
        """Reset per-turn loop state at the start of a turn."""
        ...

    def observe(
        self,
        *,
        tool_name: str,
        tool_call_id: str,
        arguments: Mapping[str, Any],
        result: Any,
        status: str,
        progressed: bool,
        waiting: bool,
        target: str,
        call_signature: str,
        result_fingerprint: str,
    ) -> Optional[DoomLoopAction]:
        """Inspect one completed tool call and optionally emit a brake or stop action."""
        ...


@runtime_checkable
class PromptCacheAuditor(Protocol):
    """Read-only auditor verifying prompt-cache prefix stability across requests."""

    def reset(self) -> None:
        """Clear prior prefix state when starting a fresh session or turn audit."""
        ...

    def audit_request(
        self,
        *,
        model: str,
        tools: Optional[list[dict[str, Any]]],
        messages: Sequence[Mapping[str, Any]],
        stable_prefix: bool,
    ) -> PromptCacheAuditResult:
        """Compute prefix fingerprint and report whether cache stability held."""
        ...


@runtime_checkable
class TurnCheckpointHook(Protocol):
    """Extension seam around pre-turn and post-turn workspace checkpointing."""

    def before_turn(self, *, engine: Any, pre_turn_message_count: int) -> None:
        """Invoked after baseline recovery setup before the turn loop starts."""
        ...

    def after_turn(self, *, engine: Any) -> None:
        """Invoked after post-turn workspace diffing completes."""
        ...
