"""W10.2/W10.3 — REST surface for subagents (task-card data + actions).

Mounted via ``register_subagent_routes(app, manager)``. The read endpoints
serve the same per-workspace ``SubagentStore`` the agent-tool path writes
(dual-path read neutrality). W10.3 adds the action/read extensions:

* ``POST /{id}/cancel`` — a WRITE endpoint, gated by explicit
  ``confirmed:true`` (mirrors the /execute precedent: an irreversible write
  is never silent);
* ``GET /{id}/diff`` — the read-only merge aid (what the subagent changed);
  it never merges.

Spawning stays on the agent-tool surface — the GUI never spawns a subagent.
"""

from __future__ import annotations

from typing import Any, Optional

from ..subagents import runtime
from .work_scope import work_scope
from ..subagents.core import TERMINAL_STATES, SubagentStore
from ..subagents.runner import diff_subagent


def register_subagent_routes(app, manager) -> None:
    """Attach the read-only subagent endpoints (called once from create_app)."""

    _stores: dict[str, SubagentStore] = {}

    def store(session_id: str = "") -> Optional[SubagentStore]:
        ws, _ = work_scope(manager, session_id)
        if not ws:
            return None
        s = _stores.get(ws)
        if s is None:
            s = SubagentStore(ws)
            _stores[ws] = s
        return s

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/subagents — list subagent records (task-card list)
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/subagents")
    def subagents_list(session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            if not session_id:
                return {"ok": True, "subagents": [], "workspace": None}
            return {"ok": False, "error": "no workspace configured"}
        return {"ok": True, "subagents": s.list()}

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/subagents/{subagent_id} — full record (task-card detail)
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/subagents/{subagent_id}")
    def subagents_get(subagent_id: str, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        record = s.get(subagent_id)
        if record is None:
            return {"ok": False, "error": f"no such subagent: {subagent_id}"}
        return {"ok": True, "subagent": record}

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/subagents/{subagent_id}/cancel — W10.3 action surface
    #   body: {confirmed: true[, reason]}
    #   Interrupts the live engine; the record settles to CANCELLED. The
    #   confirmed gate mirrors /execute: an irreversible write is never
    #   silent.
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/subagents/{subagent_id}/cancel")
    def subagents_cancel(subagent_id: str, body: Optional[dict[str, Any]] = None, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        body = body or {}
        if not bool(body.get("confirmed")):
            return {"ok": False,
                    "error": "cancel requires explicit confirmed:true — an "
                             "irreversible write is never silent"}
        record = s.get(subagent_id)
        if record is None:
            return {"ok": False, "error": f"no such subagent: {subagent_id}"}
        if record["state"] in TERMINAL_STATES:
            return {"ok": False,
                    "error": f"subagent already finished ({record['state']}) — "
                             "nothing to cancel"}
        outcome = runtime.cancel_subagent(subagent_id)
        if outcome == "not-found":
            return {"ok": False,
                    "error": "no live engine registered — the subagent may be "
                             "settling to a terminal state; cancel not applied "
                             "(reported honestly, never papered over)"}
        reason = body.get("reason", "")
        s.note(subagent_id,
               "cancel requested via REST" + (f": {reason}" if reason else ""))
        return {"ok": True, "subagent_id": subagent_id,
                "interruption": "requested"}

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/subagents/{subagent_id}/diff — W10.3 merge aid
    #   Read-only view of what the subagent changed (git worktree vs the
    #   spawn-time base commit; dir tier = file listing). Never merges.
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/subagents/{subagent_id}/diff")
    def subagents_diff(subagent_id: str, stat_only: bool = False, session_id: str = "") -> dict[str, Any]:
        s = store(session_id)
        if s is None:
            return {"ok": False, "error": "no workspace configured"}
        record = s.get(subagent_id)
        if record is None:
            return {"ok": False, "error": f"no such subagent: {subagent_id}"}
        result = diff_subagent(s.workspace, record)
        if result.get("ok") and stat_only and result.get("kind") == "git-diff":
            result.pop("patch", None)
            result["stat_only"] = True
        return result
