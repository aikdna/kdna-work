"""Extension hook contracts for tool execution (diagnostics & edit-guard sync).

Allows tool-layer improvements (multi-file diagnostics, linter checks, post-write
edit-guard state refresh) to plug into ``TurnEngine`` without editing ``engine.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class DiagnosticsOutcome:
    """Result from ``ToolExecutionHooks.post_edit_diagnostics``."""

    content: str
    file_trace: Optional[dict[str, Any]] = None
    project_report: Optional[dict[str, Any]] = None
    project_block: str = ""
    project_checked: bool = False


@runtime_checkable
class ToolExecutionHooks(Protocol):
    """Protocol for tool-layer hooks invoked by ``TurnEngine``."""

    def post_edit_diagnostics(
        self,
        *,
        content: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        workspace: Optional[Path],
        enabled: bool,
        project_check_enabled: bool,
        project_checked_this_turn: bool,
    ) -> DiagnosticsOutcome:
        """Optionally enrich successful edit tool output with diagnostics."""
        ...

    def on_write_succeeded(
        self,
        *,
        edit_guard: Any,
        tool_name: str,
        arguments: Mapping[str, Any],
        workspace: Optional[Path],
    ) -> None:
        """Optional hook called after a write tool succeeds (e.g. refresh edit guard)."""
        ...


class DefaultToolExecutionHooks:
    """Pass-through tool execution hooks preserving exact v0.3.2 behavior."""

    def post_edit_diagnostics(
        self,
        *,
        content: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        workspace: Optional[Path],
        enabled: bool,
        project_check_enabled: bool,
        project_checked_this_turn: bool,
    ) -> DiagnosticsOutcome:
        updated = content
        file_trace: Optional[dict[str, Any]] = None
        project_report: Optional[dict[str, Any]] = None
        project_block = ""
        checked = project_checked_this_turn

        if enabled:
            from .diagnostics import attach_to_result

            updated, file_trace = attach_to_result(
                updated,
                tool_name,
                dict(arguments or {}),
                workspace=workspace,
                enabled=True,
            )

        if project_check_enabled and not checked:
            from .diagnostics import EDIT_TOOLS, format_project_block, project_check

            if tool_name in EDIT_TOOLS:
                checked = True
                project_report = project_check(workspace)
                project_block = format_project_block(project_report)
                if project_block:
                    updated = f"{updated}\n\n{project_block}"

        return DiagnosticsOutcome(
            content=updated,
            file_trace=file_trace,
            project_report=project_report,
            project_block=project_block,
            project_checked=checked,
        )

    def on_write_succeeded(
        self,
        *,
        edit_guard: Any,
        tool_name: str,
        arguments: Mapping[str, Any],
        workspace: Optional[Path],
    ) -> None:
        return None


def default_tool_execution_hooks() -> DefaultToolExecutionHooks:
    """Return a fresh pass-through ``ToolExecutionHooks`` instance."""
    return DefaultToolExecutionHooks()


__all__ = [
    "DefaultToolExecutionHooks",
    "DiagnosticsOutcome",
    "ToolExecutionHooks",
    "default_tool_execution_hooks",
]
