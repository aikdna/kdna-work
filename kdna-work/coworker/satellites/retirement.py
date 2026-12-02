"""Permanent boundary for historical Work-owned satellite production.

History remains readable. These records and entry points cannot resume, mutate,
or acquire authority through the ordinary goal/subagent lifecycle.
"""
from __future__ import annotations

from functools import wraps
from pathlib import Path
from typing import Any

RETIRED_CODE = "SATELLITE_PRODUCTION_RETIRED"
RETIRED_MESSAGE = (
    "Work-owned satellite production is retired; historical records are read-only. "
    "Use an explicitly configured standard MCP server or ordinary shell tools."
)


class SatelliteRetiredError(ValueError):
    """A historical production entry cannot be invoked again."""


def retired_result() -> dict[str, Any]:
    return {"ok": False, "code": RETIRED_CODE, "error": RETIRED_MESSAGE}


def refuse_retired() -> None:
    raise SatelliteRetiredError(RETIRED_MESSAGE)


def retired_entry(function):
    """Keep a historical callable importable, permanently refuse invocation."""
    @wraps(function)
    def refused(*args, **kwargs):
        return retired_result()
    return refused


def is_retired_goal(goal: Any, workspace: str | Path | None = None) -> bool:
    if not isinstance(goal, dict):
        return False
    contract = goal.get("contract") or {}
    if isinstance(contract, dict) and contract.get("satellite_production"):
        return True
    # Before the durable contract flag existed, the stage sidecar was the
    # identity. A lost/false marker must not downgrade such a goal to generic.
    goal_id = goal.get("goal_id")
    return bool(workspace is not None and isinstance(goal_id, str)
                and Path(goal_id).name == goal_id
                and (Path(workspace) / ".coworker" / "satellite-stages"
                     / f"{goal_id}.json").exists())


def is_retired_subagent(record: Any, workspace: str | Path | None = None) -> bool:
    if not isinstance(record, dict):
        return False
    package = record.get("package") or {}
    if (record.get("kind") == "satellite-production"
            or "satellite_attempt" in record
            or (isinstance(package, dict) and (
                package.get("kind") == "satellite-production"
                or "satellite_attempt" in package))):
        return True
    if workspace is not None:
        goal_id = record.get("goal_id") or (package.get("goal_id") if isinstance(package, dict) else None)
        if isinstance(goal_id, str) and Path(goal_id).name == goal_id:
            import json
            path = Path(workspace) / ".coworker" / "goals" / f"{goal_id}.json"
            try:
                return is_retired_goal(json.loads(path.read_text(encoding="utf-8")), workspace)
            except (OSError, ValueError):
                return is_retired_goal({"goal_id": goal_id}, workspace)
    return False


def reject_retired_goal(function):
    """Guard a GoalStore mutation before it reaches audits or persistence."""
    @wraps(function)
    def guarded(self, goal_id, *args, **kwargs):
        with self._lock:
            if is_retired_goal(self.get(goal_id), self.workspace):
                return retired_result()
            return function(self, goal_id, *args, **kwargs)
    return guarded


def reject_retired_subagent(function):
    """Guard a store/runner mutation before execution, verdicts, or cleanup."""
    @wraps(function)
    def guarded(self, subagent_id, *args, **kwargs):
        store = getattr(self, "store", self)
        with store._lock:
            if is_retired_subagent(store.get(subagent_id), self.workspace):
                return retired_result()
            return function(self, subagent_id, *args, **kwargs)
    return guarded
