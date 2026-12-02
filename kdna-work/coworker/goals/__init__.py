"""C1/W10.1 — goal-engineering loop (Wave 10 §4): contract, state machine,
store, audit, and real EXECUTE.

See ``core.py`` for the contract + machine + store, ``executor.py`` for the
real EXECUTE body (the C2 subagent system), ``tools.py`` for the agent-tool
path. The REST path lives in ``coworker/server/goal_routes.py``.
"""

from .core import (
    ACTIVE_PHASES,
    CONTRACT_ELEMENTS,
    DEFAULT_BUDGET,
    DONE_GATE,
    TERMINAL,
    TRANSITIONS,
    GoalStore,
    validate_contract,
)
from .executor import execute_goal
from .tools import goal_tools

__all__ = [
    "CONTRACT_ELEMENTS",
    "DONE_GATE",
    "TRANSITIONS",
    "ACTIVE_PHASES",
    "TERMINAL",
    "DEFAULT_BUDGET",
    "GoalStore",
    "execute_goal",
    "validate_contract",
    "goal_tools",
]
