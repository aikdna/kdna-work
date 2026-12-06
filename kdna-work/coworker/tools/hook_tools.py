"""W10.6 — agent tools for the hook registry.

Hooks are machine rules (deterministic if/else) enforced at lifecycle points.
The tools here manage the registry: register a rule (schema-validated, refused
when invalid), list rules, remove a rule. Register/remove are approval-gated —
installing a machine rule that intercepts tool calls is a steering decision.

Rules are DATA (the DSL from ``hooks.py``), not arbitrary code. Rules that cite
judgment assets (``judgment_refs``) are refused at registration — a hook that
cites judgment belongs to the compliance gate, not the hook layer (划界红线).
"""

from __future__ import annotations

from typing import Any, Optional

from coworker.tools import schema as ai

from ..hooks import registry


def _annotate(func, name, description, risk, approval):
    func.__name__ = name
    func.__doc__ = description
    func.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name=name, category="hooks", risk_level=risk,
        capabilities=["hooks"], requires_approval=approval,
    )
    return func


def hook_tools() -> list:
    def register_hook(rule: dict) -> dict[str, Any]:
        """Register a lifecycle hook rule. The rule is deterministic data
        (schema-validated; invalid rules are refused — 设计层 fail-closed):

            {hook_point, name, when: {…conditions, AND}, action, reason}

        hook_point ∈ pre_tool_call | post_tool_call | goal_transition |
        subagent_spawn | subagent_verdict. Gate points (pre_tool_call /
        goal_transition / subagent_spawn) take action=block; observe points
        (post_tool_call / subagent_verdict) take action=mark. Conditions:
        tool, path_prefix, path_prefix_not, field {dot.path: value},
        field_matches {dot.path: regex}, state_from, state_to. A hook that
        cites judgment assets (judgment_refs) is REFUSED — hooks execute
        machine rules, compliance gates execute judgment (不许混用).
        """
        return registry.register(rule)

    def list_hooks() -> dict[str, Any]:
        """List all registered hook rules."""
        return {"hooks": registry.list()}

    def remove_hook(name: str) -> dict[str, Any]:
        """Remove a hook rule by name."""
        return registry.remove(name)

    return [
        _annotate(
            register_hook,
            "register_hook",
            "Register a lifecycle hook rule (machine-rule interception).",
            "medium", True,
        ),
        _annotate(
            list_hooks,
            "list_hooks",
            "List registered hook rules.",
            "low", False,
        ),
        _annotate(
            remove_hook,
            "remove_hook",
            "Remove a hook rule by name.",
            "medium", True,
        ),
    ]
