"""Default pass-through implementations for ``coworker.harness`` seams.

Every default preserves exact v0.3.2 runtime behavior so ``TurnEngine`` delegates
through stable contracts with zero regressions.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .protocols import (
    CompactionHook,
    DoomLoopAction,
    DoomLoopDetector,
    PromptCacheAuditor,
    PromptCacheAuditResult,
    SpillResult,
    ToolOutputSpillHook,
    TurnCheckpointHook,
)


class DefaultCompactionHook:
    """Pass-through compaction hook delegating to existing ``context_prune``."""

    def enrich_compaction_context(
        self,
        *,
        messages: Sequence[Mapping[str, Any]],
        kdna_active: Optional[Mapping[str, Any]],
        prior: Any,
    ) -> dict[str, Any]:
        return {}

    def post_apply_outbound(
        self,
        *,
        messages: list[dict[str, Any]],
        compaction_state: Any,
        kdna_active: Optional[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        return messages

    def prune_outbound(
        self,
        *,
        messages: Sequence[Mapping[str, Any]],
        context_tokens: Optional[int],
        context_tokens_source: str,
        enabled: bool,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if not enabled:
            return list(messages), {}  # type: ignore[arg-type]
        from ..context_prune import prune_outbound as _prune_outbound

        usage_tokens = context_tokens if context_tokens_source == "provider" else None
        return _prune_outbound(messages, context_tokens=usage_tokens)


class DefaultToolOutputSpillHook:
    """Pass-through spill hook preserving existing truncate-layer + spill order."""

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
        if spill_root is None:
            return None
        if truncate_enabled:
            from ..tools.truncate import spill_if_too_big

            inline, trunc_meta = spill_if_too_big(content, root=spill_root)
            if trunc_meta is not None:
                return SpillResult(
                    inline_content=inline,
                    meta=trunc_meta,
                    kind="truncate",
                    truncated_original=content,
                )
        from ..tools.spill import maybe_spill

        inline, meta = maybe_spill(content, root=spill_root)
        if meta is not None:
            return SpillResult(
                inline_content=inline,
                meta=meta,
                kind="spill",
            )
        return None


class DefaultDoomLoopDetector:
    """Pass-through detector that defers to ``TurnEngine`` built-in stall counters."""

    def reset(self) -> None:
        return None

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
        return None


class DefaultPromptCacheAuditor:
    """Read-only prefix stability auditor backed by ``cache_policy.prefix_payload``."""

    def __init__(self) -> None:
        self._last_system_prefix_sha: Optional[str] = None
        self._last_tools_count: Optional[int] = None

    def reset(self) -> None:
        self._last_system_prefix_sha = None
        self._last_tools_count = None

    def audit_request(
        self,
        *,
        model: str,
        tools: Optional[list[dict[str, Any]]],
        messages: Sequence[Mapping[str, Any]],
        stable_prefix: bool,
    ) -> PromptCacheAuditResult:
        from ..cache_policy import prefix_payload

        system_blocks = 0
        system_parts: list[str] = []
        for msg in messages:
            if msg.get("role") != "system":
                break
            system_blocks += 1
            content = msg.get("content")
            system_parts.append(content if isinstance(content, str) else str(content or ""))
        system_text = "\n\n".join(system_parts)
        payload = prefix_payload(tools, system_text)
        digest = hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()
        stable = True
        drift_reason = ""
        drift_index: Optional[int] = None
        if self._last_system_prefix_sha is not None and self._last_system_prefix_sha != digest:
            stable = False
            drift_reason = "system_or_tools_prefix_changed"
            drift_index = 0
        self._last_system_prefix_sha = digest
        self._last_tools_count = len(tools or [])
        return PromptCacheAuditResult(
            stable=stable,
            prefix_sha256=digest,
            system_blocks=system_blocks,
            drift_reason=drift_reason,
            drift_index=drift_index,
            metadata={"model": model, "stable_prefix_enabled": stable_prefix},
        )


class DefaultTurnCheckpointHook:
    """Pass-through turn checkpoint hook with zero extra side effects."""

    def before_turn(self, *, engine: Any, pre_turn_message_count: int) -> None:
        return None

    def after_turn(self, *, engine: Any) -> None:
        return None


@dataclass
class HarnessHooks:
    """Bundle of pluggable loop-level harness hooks attached to ``TurnEngine``."""

    compaction: CompactionHook = field(default_factory=DefaultCompactionHook)
    spill: ToolOutputSpillHook = field(default_factory=DefaultToolOutputSpillHook)
    doom_loop: DoomLoopDetector = field(default_factory=DefaultDoomLoopDetector)
    cache_auditor: PromptCacheAuditor = field(default_factory=DefaultPromptCacheAuditor)
    checkpoints: TurnCheckpointHook = field(default_factory=DefaultTurnCheckpointHook)


def default_harness_hooks() -> HarnessHooks:
    """Create a fresh ``HarnessHooks`` bundle with pass-through defaults."""
    return HarnessHooks()
