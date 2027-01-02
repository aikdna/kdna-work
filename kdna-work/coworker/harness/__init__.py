"""Harness loop extension package for ``TurnEngine``."""

from .defaults import (
    DefaultCompactionHook,
    DefaultDoomLoopDetector,
    DefaultPromptCacheAuditor,
    DefaultToolOutputSpillHook,
    DefaultTurnCheckpointHook,
    HarnessHooks,
    default_harness_hooks,
)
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

__all__ = [
    "CompactionHook",
    "DefaultCompactionHook",
    "DefaultDoomLoopDetector",
    "DefaultPromptCacheAuditor",
    "DefaultToolOutputSpillHook",
    "DefaultTurnCheckpointHook",
    "DoomLoopAction",
    "DoomLoopDetector",
    "HarnessHooks",
    "PromptCacheAuditResult",
    "PromptCacheAuditor",
    "SpillResult",
    "ToolOutputSpillHook",
    "TurnCheckpointHook",
    "default_harness_hooks",
]
