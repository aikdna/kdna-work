"""The `explore` tool — a read-only research subagent with its own context window.

Broad questions ("where is retry logic handled?") burn the main session's context on
dozens of file reads. `explore` spawns a child TurnEngine over the same workspace with
read-only tools and a fresh context; only its final report returns to the caller.

W10.2: explore is a PRESET TASK PACKAGE on the unified subagent assembly —
``subagents/presets.explorer_package`` feeds the same ``build_task_engine`` /
``SubagentRunner`` every spawned subagent uses. The external contract is
unchanged (read-only, plan mode, report-only return, low risk, no approval):
a preset read-only package does not pass through the spawn_subagent approval
gate. Every explore run is recorded (kind="explore") so the task card sees it.

The child runs in plan mode — the PermissionEngine hard-blocks writes/shell no matter
what the child decides — with no approver, so it never needs an approval round-trip.
That's what lets `explore` carry low-risk metadata, which in turn makes several explores
in one assistant turn eligible for the engine's parallel execution. No recursion: the
child registry has no `explore` tool.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from coworker.tools import schema as ai

from ..engine import TurnEngine
from ..subagents.core import EXHAUSTED, SubagentStore
from ..subagents.presets import (
    EXPLORER_INSTRUCTIONS,
    explorer_package,
    _CHILD_MAX_ITERATIONS,
)
from ..subagents.runner import SubagentRunner, build_task_engine

__all__ = ["EXPLORER_INSTRUCTIONS", "build_explorer_engine", "explorer_tools"]


def build_explorer_engine(
    *,
    workspace: str | Path,
    provider: Any,
    model: str,
    model_settings: Optional[dict[str, Any]] = None,
    max_iterations: int = _CHILD_MAX_ITERATIONS,
    tool_spill_base: Optional[str | Path] = None,
) -> TurnEngine:
    """A child engine with the Code agent's read-only tools and a fresh context.

    Thin wrapper over the unified assembly (W10.2): the explorer is the
    read-only preset task package.
    """
    return build_task_engine(
        explorer_package("", max_rounds=max_iterations),
        workspace=workspace,
        provider=provider,
        model=model,
        model_settings=model_settings,
        tool_spill_base=tool_spill_base,
    )


def explorer_tools(
    *,
    workspace: str | Path,
    provider: Any,
    model: str,
    model_settings: Optional[dict[str, Any]] = None,
    tool_spill_base: Optional[str | Path] = None,
    session_id: Optional[str] = None,
    assistant_id: Optional[str] = None,
) -> list:
    runner = SubagentRunner(
        workspace=workspace,
        provider=provider,
        model=model,
        model_settings=model_settings,
        store=SubagentStore(workspace),
        tool_spill_base=tool_spill_base,
        session_id=session_id,
        assistant_id=assistant_id,
    )

    def explore(task: str) -> dict:
        """Delegate a broad, read-only research task to a subagent with its own fresh
        context window. It searches and reads the workspace, then returns only its final
        report — the intermediate file reads never touch your context. Use it for
        multi-file questions ("where is X handled?", "how does the Y flow work?"); for a
        single known file, just read it yourself. Independent explore calls run in
        parallel when requested together. State the task precisely and say what the
        report should include.

        Args:
            task (str): The research question, with any constraints and the expected
                shape of the report.
        """
        record = runner.spawn(explorer_package(task), kind="explore")
        if "subagent_id" not in record:
            return {"error": f"explorer refused the task: {record.get('error', '')}"}

        report = record.get("report")
        if not report:
            # Keep the historical error shape: the iteration rail must stay
            # recognizable ("max_iterations") for callers and tests.
            last_note = (record.get("timeline") or [{"note": ""}])[-1].get("note", "")
            if record.get("state") == EXHAUSTED:
                status = (
                    "max_iterations_exceeded"
                    if "round" in last_note
                    else "tool-call budget exhausted"
                )
            else:
                status = f"failed: {last_note}" if last_note else "failed"
            return {"error": f"explorer produced no report (status: {status})"}

        result: dict[str, Any] = {"report": report,
                                  "subagent_id": record["subagent_id"]}
        if record.get("state") == EXHAUSTED:
            result["note"] = (
                "explorer stopped early (max_iterations_exceeded); "
                "the report may be partial"
            )
        return result

    return [
        ai.tool(
            explore,
            metadata=ai.ToolMetadata(
                category="search",
                risk_level="low",
                capabilities=["search"],
                requires_approval=False,
            ),
        )
    ]
