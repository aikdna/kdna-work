"""Read-only next steps derived from the same completion gate as transitions."""
from .core import TERMINAL, TRANSITIONS
from ..satellites.retirement import is_retired_goal


def with_next_actions(store, result, goal_id=None, *, executable=True):
    goal = result.get("goal") or (store.get(goal_id) if goal_id else None)
    if not goal:
        return result
    state = goal["state"]
    gid = goal["goal_id"]
    actions = []
    def action(tool, reason, **arguments):
        actions.append({"tool": tool, "arguments": {"goal_id": gid, **arguments}, "reason": reason})
    def advance(phase, reason):
        if phase in TRANSITIONS.get(state, set()):
            action("advance_goal", reason, to_phase=phase)

    # Hypothetical final explanation determines the suggested next step only.
    # It must never be published as an already recorded evidence claim.
    eligibility = store._done_gate(goal, "final evidence explanation still required")
    evidence = next((entry["evidence"] for entry in reversed(goal.get("audit", []))
                     if entry.get("phase") == "DONE" and entry.get("evidence")), None) if state == "DONE" else None
    gate = store._done_gate(goal, evidence)
    if is_retired_goal(goal, store.workspace):
        pass
    elif state in TERMINAL:
        if state == "DONE" and not goal.get("result_card_emitted_at"):
            action("emit_result_card", "Deliver the completed result; do not rerun completed work.")
    elif goal.get("paused"):
        action("resume_goal", "Resume only when the user requests continuation.")
    elif state == "DRAFT":
        advance("PLAN", "Activate the agreed contract before execution.")
    elif state in {"PLAN", "EXECUTE"}:
        if executable:
            action("execute_goal", "Run bounded packages, then the server runs verification_command. "
                   "A run_shell result or a text note alone is not recorded command verification.")
            actions[-1]["requires_input"] = ["packages (at least one, each with explicit small budget)"]
            actions[-1]["acceptance_refs"] = [c["id"] for c in goal["contract"].get("acceptance_criteria") or []]
            if not goal["contract"].get("verification_command"):
                actions[-1]["requires_input"].append("verify_command for executable acceptance, when applicable")
        else:
            actions.append({"reason": "No executor is available on this surface; do not claim machine verification."})
    elif state == "VERIFY":
        advance("REVIEW", "Review the recorded verification result; failure does not mean DONE.")
    elif state == "REVIEW":
        if eligibility["satisfied"]:
            advance("DONE", "Summarize the recorded evidence in evidence; the actual DONE gate still applies.")
            actions[-1]["requires_input"] = ["evidence (final explanation, not a fabricated exit_code)"]
        else:
            advance("PLAN", "Verification is missing or failed. Preserve completed work; dispatch a bounded "
                    "read-only checking package (tools.grant=[], tools.mode=plan), or only the needed repair. "
                    "Then execute_goal records the real command result; do not rewrite successful work merely to retry.")
    elif state == "BLOCKED":
        advance("PLAN", "Only continue after the recorded external blocker is resolved.")
    return {**result, "next_actions": actions, "completion_gate": gate,
            "ready_for_final_explanation": state == "REVIEW" and eligibility["satisfied"]}
