"""Agent — a top-level surface (Code / Chat / Cowork).

An agent owns its system prompt + base toolset + whether it needs a workspace. Distinct
from a Skill: skills are Anthropic-format, loadable capabilities that ANY agent can pull
in (see coworker.skills).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from ..tools.todo import TodoList


@dataclass
class AgentContext:
    workspace: Optional[Path] = None
    executor: Optional[Any] = None
    todo: Optional[TodoList] = None
    # Action-level approval bindings (coworker.permissions.ActionApprovalStore). When set,
    # the shell tools re-check every command against the approval that covers it
    # immediately before it reaches the executor (plan §4.5 action binding).
    approvals: Optional[Any] = None
    # Shared, mutable list of RootDir the session may touch (primary scratch + added folders).
    # When None, tools fall back to the single `workspace` root. Held by reference so runtime
    # add/remove of folders is seen by the file tools built from it.
    roots: Optional[list] = None
    # 阶段 11 recoverability (coworker.recovery.RecoveryStore). When set, a run_shell delete that
    # is a simple `rm` is executed as a trash move. None = no recoverable delete (unchanged).
    recovery: Optional[Any] = None
    # 阶段 17m: the conversation this context belongs to. Read-only attribution — it is handed to
    # the background-task registry so a surface can say WHICH conversation a running command
    # belongs to. It never takes part in authorisation.
    session_id: Optional[str] = None


@dataclass
class Agent:
    name: str
    title: str
    system_prompt: str
    needs_workspace: bool = False
    tool_factory: Optional[Callable[[AgentContext], list]] = None
    # Traits that replace the old per-agent-name branching in build_engine / manager.
    # family: "code" gets explorer subagents; "knowledge" gets scheduling / request_directory /
    # roots context (when it has a workspace). messaging: exposes send_message. connectors:
    # loads the integration toolset. Defaults keep non-persona callers behaving as before.
    family: str = "knowledge"
    messaging: bool = False
    connectors: bool = False

    def build_tools(self, context: AgentContext) -> list:
        return list(self.tool_factory(context)) if self.tool_factory else []
