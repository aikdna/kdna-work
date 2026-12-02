"""C2 — the subagent system (Wave 10 §3): task-package contract, judgment
compliance, and the child-engine runner. The goal loop's EXECUTE body is this
system (W10.1)."""

from .core import (
    ACCEPTED,
    CANCELLED,
    COMPLETED,
    EXHAUSTED,
    FAILED,
    GRANTABLE_TOOLS,
    ISOLATION_TIERS,
    REJECTED,
    RUNNING,
    SPAWNED,
    TERMINAL_STATES,
    SubagentStore,
    normalize_package,
    validate_package,
)
from .compliance import check_compliance, render_compliance_blocks, resolve_compliance_assets
from .presets import EXPLORER_INSTRUCTIONS, explorer_package
from .runner import SubagentRunner, build_task_engine, diff_subagent, spawn_tools
from . import runtime

__all__ = [
    "ACCEPTED",
    "CANCELLED",
    "COMPLETED",
    "EXHAUSTED",
    "EXPLORER_INSTRUCTIONS",
    "FAILED",
    "GRANTABLE_TOOLS",
    "ISOLATION_TIERS",
    "REJECTED",
    "RUNNING",
    "SPAWNED",
    "TERMINAL_STATES",
    "SubagentRunner",
    "SubagentStore",
    "build_task_engine",
    "check_compliance",
    "diff_subagent",
    "explorer_package",
    "normalize_package",
    "render_compliance_blocks",
    "resolve_compliance_assets",
    "runtime",
    "spawn_tools",
    "validate_package",
]
