"""Shared constants and native CLI bridge helpers for Trace-First Taste Crystallization.

All pure-text trace parsing, authority-rank distillation, stance classification,
contradiction linting, and Stage A/B triage live in ``@aikdna/kdna-cli`` (>=0.47.9)
as the single source of truth.
"""

from __future__ import annotations

from typing import Any

from ..tools import kdna_native

DRAFT_FORMAT = "kdna.draft/1"
CODE_NON_TEXT_REJECTED = "KDNA_TRACE_NON_TEXT_REJECTED"
CODE_CLI_TRACE_UNSUPPORTED = "KDNA_CLI_TRACE_UNSUPPORTED"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _call_cli_helper(module_rel: str, fn_name: str, args: list[Any]) -> dict[str, Any]:
    """Invoke an allowlisted pure function from the bound native ``@aikdna/kdna-cli``."""
    return kdna_native.invoke_cli_trace_helper(module_rel, fn_name, args)
