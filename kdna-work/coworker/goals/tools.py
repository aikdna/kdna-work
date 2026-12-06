"""C1 — agent-tool path for the goal loop (dual-path neutrality, §4.4/§7).

The same GoalStore is reachable over REST (``server/goal_routes.py``) and through
these agent tools; neither path is privileged (protocol-neutrality red line). The
seventh-element recommendation does NOT invent a second recommender: it calls the
B2 library ``recommend`` hook and stores what comes back.

``create_goal`` / ``advance_goal`` / ``bind_steering`` are approval-gated (they
steer autonomous work); the read-only tools are not.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from coworker.tools import schema as ai

from .core import GoalStore
from .guidance import with_next_actions
from ..subagents.core import TASK_PACKAGE_SCHEMA
from ..satellites.retirement import is_retired_goal, is_retired_subagent, retired_result
from .result_card import build_result_card, should_nudge_result_card


def _gated(func: Callable, schema: dict, *, approval: bool) -> Callable:
    func.__name__ = schema["function"]["name"]
    func.__doc__ = schema["function"]["description"]
    func.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name=schema["function"]["name"],
        category="goal-loop",
        risk_level="medium" if approval else "low",
        capabilities=["goals"],
        requires_approval=approval,
    )
    func.__coworker_schema__ = schema
    return func


_CREATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "create_goal",
        "description": (
            "Draft a goal contract (Codex six + KDNA steering + non_goals). "
            "desired_end_state and verification_evidence are required (the DONE gate). "
            "verification_command is the optional executable form of element 2 — the "
            "executor runs it and its exit code becomes the VERIFY evidence. "
            "acceptance_criteria enumerates the acceptance criteria as [{id, statement}] "
            "— the W10.4 scope guard then requires every task package to reference one."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "desired_end_state": {"type": "string"},
                "verification_evidence": {"type": "string"},
                "verification_command": {"type": "string"},
                "acceptance_criteria": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "statement": {"type": "string"},
                        },
                        "required": ["id", "statement"],
                    },
                },
                "non_goals": {"type": "array", "items": {"type": "string"}},
                "inviolable_constraints": {"type": "array", "items": {"type": "string"}},
                "allowed_scope": {"type": "string"},
                "iteration_strategy": {"type": "string"},
                "blocked_report": {"type": "string"},
            },
            "required": ["title", "desired_end_state", "verification_evidence"],
        },
    },
}

_EXECUTE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "execute_goal",
        "description": (
            "Run one real EXECUTE round of a goal: dispatch the given task packages "
            "as subagents in parallel, clamp their budgets to the goal's remaining "
            "budget, and — when all are accepted — run the contract's "
            "verification_command and advance the state machine with the real exit "
            "code as evidence. Rejected/failed subagents leave the goal in place for "
            "re-dispatch or BLOCKED."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "packages": {
                    "type": "array",
                    "minItems": 1,
                    "items": TASK_PACKAGE_SCHEMA,
                    "description": "Bounded task packages. For finished work, use a read-only checking package instead of rewriting it.",
                },
                "verify_command": {
                    "type": "string",
                    "description": "Overrides the contract's verification_command.",
                },
            },
            "required": ["goal_id", "packages"],
        },
    },
}

_ADVANCE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "advance_goal",
        "description": (
            "Advance a goal's state machine (PLAN→EXECUTE→VERIFY→REVIEW→PLAN/DONE/"
            "BLOCKED/EXHAUSTED). Carries evidence for VERIFY/DONE and the tool-call "
            "count for continuation discipline. Text evidence is a record, not "
            "machine proof; DONE cannot override failed command verification. "
            "Use execute_goal to run and record that command; run_shell alone does not bind its result. "
            "Read next_actions on refusals; never invent a command exit_code."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "to_phase": {"type": "string",
                             "enum": ["PLAN", "EXECUTE", "VERIFY", "REVIEW", "DONE",
                                      "BLOCKED", "EXHAUSTED"]},
                "note": {"type": "string"},
                "evidence": {"type": "string"},
                "tool_calls": {"type": "integer"},
            },
            "required": ["goal_id", "to_phase"],
        },
    },
}

_RECOMMEND_SCHEMA = {
    "type": "function",
    "function": {
        "name": "recommend_steering",
        "description": (
            "Recommend steering-judgment assets for a goal's seventh element from the "
            "judgment library (B2 recommend hook)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "query": {"type": "string"},
            },
            "required": ["goal_id", "query"],
        },
    },
}

_BIND_SCHEMA = {
    "type": "function",
    "function": {
        "name": "bind_steering",
        "description": "Bind the governing judgment assets to a goal's seventh element.",
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "assets": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "asset_id": {"type": "string"},
                            "governs": {"type": "string"},
                        },
                        "required": ["asset_id"],
                    },
                },
            },
            "required": ["goal_id", "assets"],
        },
    },
}

_ID_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_goal",
        "description": "Read a goal's contract, state, timeline and audit.",
        "parameters": {
            "type": "object",
            "properties": {"goal_id": {"type": "string"}},
            "required": ["goal_id"],
        },
    },
}

_LIST_SCHEMA = {
    "type": "function",
    "function": {
        "name": "list_goals",
        "description": "List all goals (id, title, state, iteration).",
        "parameters": {"type": "object", "properties": {}},
    },
}

_AUDIT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "goal_audit",
        "description": "Return the decision-audit record for a goal (which judgments "
                       "and which evidence produced the result).",
        "parameters": {
            "type": "object",
            "properties": {"goal_id": {"type": "string"}},
            "required": ["goal_id"],
        },
    },
}

_PAUSE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "pause_goal",
        "description": "Pause a non-terminal goal (it refuses transitions until resumed).",
        "parameters": {
            "type": "object",
            "properties": {"goal_id": {"type": "string"}},
            "required": ["goal_id"],
        },
    },
}

_RESUME_SCHEMA = {
    "type": "function",
    "function": {
        "name": "resume_goal",
        "description": "Resume a paused goal.",
        "parameters": {
            "type": "object",
            "properties": {"goal_id": {"type": "string"}},
            "required": ["goal_id"],
        },
    },
}

_CANCEL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "cancel_goal",
        "description": (
            "Cancel a goal — an explicit, irreversible user decision (受阻≠取消). "
            "Cascades to the goal's running subagents; every per-subagent outcome "
            "(cancelled / already-terminal / not-found) is recorded in the "
            "cancellation audit, never silently skipped."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["goal_id"],
        },
    },
}

_PARK_SCHEMA = {
    "type": "function",
    "function": {
        "name": "park_goal_item",
        "description": (
            "Shelve work that maps to no acceptance criterion into the goal's "
            "parking_lot — visible and recorded, never executed in this goal's "
            "rounds (W10.4 over-development defense). Every parked item has an "
            "EXIT: unpark into a new goal proposal, or archive with a reason."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "item": {"type": "string"},
                "reason": {"type": "string"},
                "source": {"type": "string"},
            },
            "required": ["goal_id", "item", "reason"],
        },
    },
}

_UNPARK_SCHEMA = {
    "type": "function",
    "function": {
        "name": "unpark_goal_item",
        "description": "Consume a parked item into a new goal proposal — records "
                       "where it went (parking_lot EXIT 1).",
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "item_id": {"type": "string"},
                "destination": {"type": "string"},
            },
            "required": ["goal_id", "item_id", "destination"],
        },
    },
}

_ARCHIVE_PARK_SCHEMA = {
    "type": "function",
    "function": {
        "name": "archive_goal_item",
        "description": "Explicitly archive a parked item as no longer wanted — "
                       "reason is REQUIRED (parking_lot EXIT 2; an archived item "
                       "is a decision, not an accident).",
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "item_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["goal_id", "item_id", "reason"],
        },
    },
}

_SAVE_JUDGMENT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "save_subagent_judgment",
        "description": (
            "Backflow a subagent's REUSABLE judgment into the library as a "
            "memory-auto asset (W10.5 flywheel, W11-aligned). The asset is "
            "created through the official authoring pipeline and installed with "
            "lifecycle=memory-auto + provenance.context_ref=<subagent_id> — no "
            "context_ref, no store (W11 rule). YOU adjudicate what is reusable; "
            "creation is automatic, content is your call (创建是自动的，内容是主 "
            "agent 裁决过的)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "subagent_id": {"type": "string"},
                "title": {"type": "string"},
                "axioms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Reusable one-sentence axioms from the report.",
                },
                "boundaries": {"type": "array", "items": {"type": "string"}},
                "value_order": {"type": "array", "items": {"type": "string"}},
                "highest_question": {"type": "string"},
            },
            "required": ["subagent_id", "title", "axioms"],
        },
    },
}


_EMIT_RESULT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "emit_result_card",
        "description": (
            "Deliver a delivery result card into the conversation for a finished "
            "goal (video/slide/image artifact). summary is your one-line "
            "conclusion (gate result + perception key finding). artifact_path / "
            "subject_kind / receipt_path / report_path / gate_result are OPTIONAL "
            "explicit overrides — when omitted they are parsed defensively from "
            "the goal's decision_audit.receipts; if the minimum field set can't "
            "be satisfied the card degrades to a receipt link + text."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string"},
                "summary": {"type": "string"},
                "artifact_path": {"type": "string"},
                "subject_kind": {"type": "string",
                                 "enum": ["video", "slide", "image"]},
                "receipt_path": {"type": "string"},
                "report_path": {"type": "string"},
                "gate_result": {"type": "string"},
            },
            "required": ["goal_id", "summary"],
        },
    },
}


def goal_tools(store: GoalStore, library: Any = None,
               runner: Any = None,
               message_sink: Optional[Callable[[dict[str, Any]], None]] = None,
               executor: Any = None,
               ) -> list[Callable[..., Any]]:
    """Build the agent-facing goal tools over ``store``. ``library`` is the B2
    KdnaLibrary used by the seventh-element recommendation (optional so the tools
    still register where no library is configured). ``runner`` is the C2
    SubagentRunner that powers real EXECUTE (W10.1); without it the loop keeps
    the C1 record-style behavior and ``execute_goal`` is not registered.
    ``message_sink`` (W-7 T2) is the delivery channel for ``emit_result_card``'s
    ``role:"result"`` message and the DONE-without-card failure notice; without
    it the tools still return their payloads (unit-testable)."""

    def create_goal(title, desired_end_state, verification_evidence,
                    verification_command=None, acceptance_criteria=None,
                    non_goals=None, inviolable_constraints=None,
                    allowed_scope="", iteration_strategy="", blocked_report=""):
        contract = {
            "desired_end_state": desired_end_state,
            "verification_evidence": verification_evidence,
            "verification_command": verification_command,
            "acceptance_criteria": acceptance_criteria,
            "non_goals": non_goals,
            "inviolable_constraints": inviolable_constraints or [],
            "allowed_scope": allowed_scope,
            "iteration_strategy": iteration_strategy,
            "blocked_report": blocked_report,
        }
        result = store.create(title, contract)
        if result.get("ok"):
            # W10.5 flywheel: auto-recommend steering assets into element 7.
            # Enhancement, not a gate — a library failure stays visible via the
            # goal's audit (recommend_error), a missing library skips silently.
            from .recommend import auto_recommend_for_goal

            auto_recommend_for_goal(store, library, result["goal"]["goal_id"])
        return result

    def list_goals():
        return {"goals": store.list()}

    def get_goal(goal_id):
        goal = store.get(goal_id)
        return {"goal": goal} if goal else {"error": f"no such goal: {goal_id}"}

    def activate_goal(goal_id):
        return store.activate(goal_id)

    def advance_goal(goal_id, to_phase, note="", evidence=None, tool_calls=0):
        result = store.advance(goal_id, to_phase, note=note, evidence=evidence,
                               tool_calls=tool_calls)
        # W-7 T2 failure mode (Owner #6-1): a goal that just reached DONE
        # without a result card is nudged ONCE — never silently auto-filled,
        # never blocking the DONE transition.
        if result.get("ok"):
            goal = result.get("goal")
            if should_nudge_result_card(goal) and message_sink is not None:
                store.mark_result_card_nudged(goal_id)
                message_sink({
                    "role": "notice",
                    "kind": "result_card_missing",
                    "text": (
                        f"goal {goal_id} reached DONE without a delivery result "
                        "card — call emit_result_card to deliver it."
                    ),
                    "goal_id": goal_id,
                })
        return result

    def emit_result_card(goal_id, summary, artifact_path=None, subject_kind=None,
                         receipt_path=None, report_path=None, gate_result=None):
        """Deliver a result card into the conversation for a finished goal.
        ``summary`` is your one-line conclusion (gate result + perception key
        finding). The artifact / receipt / report paths and subject.kind are
        taken from your explicit args first, then parsed defensively from the
        goal's decision_audit.receipts; when the minimum field set can't be
        satisfied the card degrades to a receipt link + text."""
        goal = store.get(goal_id)
        if is_retired_goal(goal, store.workspace):
            return retired_result()
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if goal.get("state") != "DONE":
            return {"ok": False, "error": "result cards require a DONE goal"}
        card = build_result_card(
            goal, summary,
            explicit={
                "artifact_path": artifact_path,
                "subject_kind": subject_kind,
                "receipt_path": receipt_path,
                "report_path": report_path,
                "gate_result": gate_result,
            },
        )
        marked = store.mark_result_card(goal_id)
        if not marked.get("ok"):
            return marked
        card["goal_id"] = goal["goal_id"]
        if message_sink is not None:
            message_sink({"role": "result", **card})
        return {"ok": True, "goal_id": goal_id, "card": card}

    def recommend_steering(goal_id, query):
        if is_retired_goal(store.get(goal_id), store.workspace):
            return retired_result()
        if library is None:
            return {"error": "no judgment library configured"}
        rec = library.recommend(query)
        recs = rec.get("recommendations", [])
        store.set_steering_recommendations(goal_id, recs, source="b2-recommend")
        return {"ok": True, "goal_id": goal_id, "recommendations": recs}

    def bind_steering(goal_id, assets):
        result = store.bind_steering_assets(goal_id, assets)
        # W10.5 adoption signal: binding IS consumption (W11: 推荐采纳计入
        # use_count) — feeds the library's frequency surfacing.
        if result.get("ok") and library is not None:
            for a in assets or []:
                library.touch_usage(a.get("asset_id"))
        return result

    def goal_audit(goal_id):
        goal = store.get(goal_id)
        if goal is None:
            return {"error": f"no such goal: {goal_id}"}
        return {"goal_id": goal_id, "state": goal["state"],
                "decision_audit": goal.get("decision_audit"),
                "audit": goal["audit"]}

    def execute_goal(goal_id, packages, verify_command=None):
        from .executor import execute_goal as _execute

        return _execute(store=store, runner=runner, goal_id=goal_id,
                        packages=packages, verify_command=verify_command,
                        executor=executor)

    def pause_goal(goal_id):
        return store.pause(goal_id)

    def resume_goal(goal_id):
        return store.resume(goal_id)

    def cancel_goal(goal_id, reason=""):
        if is_retired_goal(store.get(goal_id), store.workspace):
            return retired_result()
        # Cascade first (the execution body), then the goal's terminal write —
        # every per-subagent outcome rides the cancellation audit.
        cascade = None
        if runner is not None:
            from ..subagents import runtime

            cascade = runtime.cancel_goal_subagents(goal_id, runner.store)
        return store.cancel(goal_id, reason=reason, cascade_results=cascade)

    def park_goal_item(goal_id, item, reason, source=""):
        return store.park_item(goal_id, item, reason, source=source)

    def unpark_goal_item(goal_id, item_id, destination):
        return store.unpark_item(goal_id, item_id, destination)

    def archive_goal_item(goal_id, item_id, reason):
        return store.archive_parking_item(goal_id, item_id, reason)

    def save_subagent_judgment(subagent_id, title, axioms,
                               boundaries=None, value_order=None,
                               highest_question=None):
        """Backflow a subagent's reusable judgment into the library as a
        memory-auto asset (W10.5, W11-aligned). Requires the subagent record —
        it IS the provenance.context_ref (无 context_ref 不落库)."""
        if runner is None:
            return {"ok": False, "error": "no subagent runner available"}
        record = runner.store.get(subagent_id)
        if is_retired_subagent(record, store.workspace):
            return retired_result()
        if record is None:
            return {"ok": False,
                    "error": f"no such subagent: {subagent_id} — provenance "
                             "context_ref required (W11: 无 context_ref 不落库)"}
        if library is None:
            return {"ok": False, "error": "no judgment library configured"}
        if not axioms or not title:
            return {"ok": False, "error": "save_subagent_judgment needs title "
                                          "and non-empty axioms"}

        import tempfile

        from ..tools import kdna_core as _core

        asset_id = f"kdna:memory-auto:{subagent_id}"
        with tempfile.TemporaryDirectory(prefix="memory-auto-") as td:
            out = f"{td}/{asset_id.replace(':', '-')}.kdna"
            created = _core.create(
                asset_id=asset_id,
                title=title,
                axioms=axioms,
                boundaries=boundaries or [],
                value_order=value_order or [],
                highest_question=highest_question,
                out=out,
            )
            if not created.get("ok"):
                return {"ok": False, "error": "judgment creation failed",
                        "detail": created}
            installed = library.install(
                out,
                source="memory-auto",
                lifecycle="memory-auto",
                provenance={"kind": "subagent",
                            "context_ref": subagent_id,
                            "goal_id": record.get("goal_id")},
            )
        if not installed.get("ok"):
            return {"ok": False, "error": "library install failed",
                    "detail": installed}
        return {"ok": True, "entry": installed["entry"],
                "subagent_id": subagent_id}

    tools = [
        _gated(create_goal, _CREATE_SCHEMA, approval=True),
        _gated(advance_goal, _ADVANCE_SCHEMA, approval=True),
        _gated(bind_steering, _BIND_SCHEMA, approval=True),
        _gated(recommend_steering, _RECOMMEND_SCHEMA, approval=False),
        _gated(get_goal, _ID_SCHEMA, approval=False),
        _gated(list_goals, _LIST_SCHEMA, approval=False),
        _gated(goal_audit, _AUDIT_SCHEMA, approval=False),
        _gated(pause_goal, _PAUSE_SCHEMA, approval=True),
        _gated(resume_goal, _RESUME_SCHEMA, approval=True),
        _gated(cancel_goal, _CANCEL_SCHEMA, approval=True),
        _gated(park_goal_item, _PARK_SCHEMA, approval=True),
        _gated(unpark_goal_item, _UNPARK_SCHEMA, approval=True),
        _gated(archive_goal_item, _ARCHIVE_PARK_SCHEMA, approval=True),
        _gated(save_subagent_judgment, _SAVE_JUDGMENT_SCHEMA, approval=True),
        _gated(emit_result_card, _EMIT_RESULT_SCHEMA, approval=False),
    ]
    if runner is not None:
        tools.append(_gated(execute_goal, _EXECUTE_SCHEMA, approval=True))
    # Keep guidance on successful and refused calls; it never changes the store.
    from functools import wraps
    guided = {"create_goal", "get_goal", "advance_goal", "execute_goal", "pause_goal", "resume_goal"}
    def explain(function):
        @wraps(function)
        def call(*args, **kwargs):
            result = function(*args, **kwargs)
            gid = kwargs.get("goal_id") or (args[0] if args and function.__name__ != "create_goal" else None)
            return with_next_actions(store, result, gid, executable=runner is not None)
        return call
    return [explain(tool) if tool.__name__ in guided else tool for tool in tools]
