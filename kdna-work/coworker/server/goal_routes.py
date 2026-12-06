"""C1/W10.1 — REST path for the goal loop (dual-path neutrality, §4.4/§7).

Mounted via ``register_goal_routes(app, manager)``. The GoalStore is per-workspace
(``<workspace>/.coworker/goals/``); the seventh-element recommendation calls the
B2 library ``recommend`` hook (no second recommender). Same state machine and store
as the agent-tool path — neither is privileged.

``POST /{goal_id}/execute`` (W10.1 real EXECUTE) requires an explicit
``confirmed: true`` — dual-path neutrality does not mean dual-path gateless
(双路径中立不等于双路径免门): real execution is never silent.
"""

from __future__ import annotations

from typing import Any, Optional
from functools import wraps
from contextvars import ContextVar

from ..goals.core import GoalStore
from ..goals.guidance import with_next_actions
from .work_scope import work_scope
from ..goals.executor import execute_goal
from ..subagents.core import SubagentStore
from ..subagents.runner import SubagentRunner
from ..tools.kdna_library import KdnaLibrary
from ..satellites.retirement import is_retired_goal, retired_result


def register_goal_routes(app, manager) -> None:
    """Attach the goal-loop endpoints (called once from create_app)."""

    _stores: dict[str, GoalStore] = {}
    _lib: dict[str, KdnaLibrary] = {}
    scope = ContextVar("goal_route_scope", default=None)

    def resolve(session_id):
        return scope.get() or work_scope(manager, session_id)

    def _notify(scope: str = "goals") -> None:
        """Tell every open window a goal-domain write happened — the GUI refreshes
        its goals view immediately instead of on the next 5s poll (perf §9.8)."""
        manager.notify_data_changed(scope)

    def store(session_id: str = "") -> Optional[GoalStore]:
        ws, _ = resolve(session_id)
        if not ws:
            return None
        s = _stores.get(ws)
        if s is None:
            s = GoalStore(ws)
            _stores[ws] = s
        return s

    def library() -> KdnaLibrary:
        lib = _lib.get("lib")
        if lib is None:
            lib = KdnaLibrary()
            _lib["lib"] = lib
        return lib

    def writable_goal(function):
        @wraps(function)
        def guarded(goal_id: str, *args, **kwargs):
            session_id = kwargs.get("session_id", "")
            token = scope.set(work_scope(manager, session_id))
            try:
                s = store(session_id)
                if s is not None and is_retired_goal(s.get(goal_id), s.workspace):
                    return retired_result()
                result = function(goal_id, *args, **kwargs)
                return with_next_actions(s, result, goal_id) if s is not None else result
            finally:
                scope.reset(token)
        return guarded

    def runner(session_id: str = "") -> Optional[SubagentRunner]:
        ws, engine = resolve(session_id)
        if not ws:
            return None
        record = manager.session_store.load(session_id) if session_id else None
        return SubagentRunner(
            workspace=ws, provider=getattr(engine, "provider", manager.provider),
            model=getattr(engine, "model", None) or getattr(record, "model", None) or manager.model or "",
            model_settings=getattr(engine, "model_settings", None),
            library=library(), store=SubagentStore(ws),
            session_id=session_id or None,
            assistant_id=getattr(record, "assistant_id", None) if record is not None else None,
        )

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/goals — draft a goal contract (seven elements)
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/goals")
    def goals_create(body: dict[str, Any], session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        body = body or {}
        if is_retired_goal({"contract": body.get("contract")}):
            return retired_result()
        result = s.create(
            body.get("title", ""),
            body.get("contract") or {},
            budget=body.get("budget"),
        )
        if result.get("ok"):
            # W10.5 flywheel: auto-recommend steering assets into element 7
            # (dual-path with the create_goal tool). Enhancement, not a gate —
            # recommend failures land in the goal's audit (recommend_error).
            from ..goals.recommend import auto_recommend_for_goal

            auto_recommend_for_goal(s, library(), result["goal"]["goal_id"])
        _notify()
        return with_next_actions(s, result)

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/goals — list goals
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/goals")
    def goals_list(session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            if not session_id:
                return {"ok": True, "goals": [], "workspace": None}
            return {"ok": False, "error": "no workspace configured"}
        return {"ok": True, "goals": s.list()}

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/goals/{goal_id} — full goal (contract + timeline + audit)
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/goals/{goal_id}")
    def goals_get(goal_id: str, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        goal = s.get(goal_id)
        return with_next_actions(s, {"ok": True, "goal": goal}) if goal else {"ok": False, "error": f"no such goal: {goal_id}"}

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/goals/{goal_id}/activate — DRAFT → PLAN
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/goals/{goal_id}/activate")
    @writable_goal
    def goals_activate(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        result = s.activate(goal_id, note=(body or {}).get("note", ""))
        _notify()
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/goals/{goal_id}/advance — drive the state machine
    #   body: {to_phase, note?, evidence?, tool_calls?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/goals/{goal_id}/advance")
    @writable_goal
    def goals_advance(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        body = body or {}
        result = s.advance(
            goal_id,
            body.get("to_phase", ""),
            note=body.get("note", ""),
            evidence=body.get("evidence"),
            tool_calls=body.get("tool_calls", 0),
        )
        _notify()
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/goals/{goal_id}/execute — real EXECUTE (W10.1)
    #   body: {packages: [task package], verify_command?, confirmed: true}
    #   `confirmed` MUST be true — real execution is never silent (mirrors the
    #   activation gate). Dispatches the C2 subagent system over the goal's
    #   remaining budget; the verification command's exit code is the evidence.
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/goals/{goal_id}/execute")
    @writable_goal
    def goals_execute(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        body = body or {}
        if not bool(body.get("confirmed")):
            return {"ok": False,
                    "error": "execute requires explicit confirmed:true — real "
                             "execution is never silent"}
        _, engine = resolve(session_id)
        r = runner(session_id)
        if r is None:
            return {"ok": False, "error": "no workspace configured"}
        result = execute_goal(
            store=s,
            runner=r,
            goal_id=goal_id,
            packages=body.get("packages") or [],
            verify_command=body.get("verify_command"),
            executor=getattr(engine, "executor", None),
        )
        _notify()
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/goals/{goal_id}/recommend — 7th element via B2 recommend
    #   body: {query}
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/goals/{goal_id}/recommend")
    @writable_goal
    def goals_recommend(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        if s.get(goal_id) is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        query = (body or {}).get("query", "")
        rec = library().recommend(query)
        recs = rec.get("recommendations", [])
        s.set_steering_recommendations(goal_id, recs, source="b2-recommend")
        _notify()
        return {"ok": True, "goal_id": goal_id, "query": query, "recommendations": recs}

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/goals/{goal_id}/bind — bind governing judgment assets
    #   body: {assets: [{asset_id, governs}]}
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/goals/{goal_id}/bind")
    @writable_goal
    def goals_bind(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        assets = (body or {}).get("assets", [])
        result = s.bind_steering_assets(goal_id, assets)
        # W10.5 adoption signal (W11: 推荐采纳计入 use_count) — same as the
        # tool path, dual-path neutrality.
        if result.get("ok"):
            for a in assets or []:
                library().touch_usage(a.get("asset_id"))
        _notify()
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/goals/{goal_id}/pause | /resume | /cancel
    #   body: {confirmed: true[, reason]}
    #   W10.3: the action surface is a WRITE surface — every endpoint
    #   requires explicit confirmed:true (mirrors the /execute precedent:
    #   双路径中立不等于双路径免门). cancel cascades to the goal's running
    #   subagents and records every per-subagent outcome in the audit.
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/goals/{goal_id}/pause")
    @writable_goal
    def goals_pause(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        if not bool((body or {}).get("confirmed")):
            return {"ok": False,
                    "error": "pause requires explicit confirmed:true — a state "
                             "change is never silent"}
        result = s.pause(goal_id)
        _notify()
        return result

    @app.post("/v1/kdna/goals/{goal_id}/resume")
    @writable_goal
    def goals_resume(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        if not bool((body or {}).get("confirmed")):
            return {"ok": False,
                    "error": "resume requires explicit confirmed:true — a state "
                             "change is never silent"}
        result = s.resume(goal_id)
        _notify()
        return result

    @app.post("/v1/kdna/goals/{goal_id}/cancel")
    @writable_goal
    def goals_cancel(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        body = body or {}
        if not bool(body.get("confirmed")):
            return {"ok": False,
                    "error": "cancel requires explicit confirmed:true — an "
                             "irreversible terminal write is never silent"}
        # Cascade to the execution body first; every per-subagent outcome
        # (cancelled / already-terminal / not-found) rides the audit — a miss
        # is acceptable, a silent skip is not.
        cascade = None
        r = runner(session_id)
        if r is not None:
            from ..subagents import runtime

            cascade = runtime.cancel_goal_subagents(goal_id, r.store)
        result = s.cancel(goal_id, reason=body.get("reason", ""),
                          cascade_results=cascade)
        _notify()
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/goals/{goal_id}/block — 受阻协议
    #   body: {reason}
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/goals/{goal_id}/block")
    @writable_goal
    def goals_block(goal_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        result = s.report_blocked(goal_id, (body or {}).get("reason", ""))
        _notify()
        return result

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/goals/{goal_id}/audit — decision-audit record
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/goals/{goal_id}/audit")
    def goals_audit(goal_id: str, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        goal = s.get(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        return {
            "ok": True,
            "goal_id": goal_id,
            "state": goal["state"],
            "decision_audit": goal.get("decision_audit"),
            "audit": goal["audit"],
        }

    # ------------------------------------------------------------------ #
    # DELETE /v1/kdna/goals/{goal_id}
    # ------------------------------------------------------------------ #
    @app.delete("/v1/kdna/goals/{goal_id}")
    @writable_goal
    def goals_delete(goal_id: str, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        result = {"ok": s.delete(goal_id), "goal_id": goal_id}
        _notify()
        return result
