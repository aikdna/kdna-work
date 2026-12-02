"""W10.5 — flywheel wiring: auto-recommend steering judgments into a goal's
seventh element at creation.

New goal → B2 recommend → element 7 recommendations → bind → adoption signal.
The recommendation hook is the EXISTING ``KdnaLibrary.recommend`` (keyword
scored) — no second recommender is invented; this module only derives the
query from the goal's domain signals and stores what B2 returns.

Silent-failure boundary (Owner 硬要求 2): ``library=None`` skips silently
(recommendation is an enhancement, not a gate), but if ``recommend`` itself
RAISES, the failure is recorded in the goal's audit as ``recommend_error`` —
an enhancement that fails must stay visible, never swallowed.
"""

from __future__ import annotations

from typing import Any, Optional

# The strategic-discipline asset governs the goal LOOP itself (W10.4), not the
# goal's domain — it must not depend on domain keywords to be recalled, so the
# auto-recommend always offers it when the library has it.
WORK_PRIORITY_ASSET = "kdna:pack:work-priority"


def auto_recommend_for_goal(
    store: Any, library: Optional[Any], goal_id: str
) -> dict[str, Any]:
    """Recommend steering assets for a freshly-created goal and store them in
    element 7 (source=auto-recommend). Returns ``{ok, recommendations}`` or
    ``{ok:False, error, skipped?}``."""
    goal = store.get(goal_id)
    if goal is None:
        return {"ok": False, "error": f"no such goal: {goal_id}"}
    if library is None:
        # Enhancement, not a gate: no library → skip silently.
        return {"ok": True, "skipped": True,
                "reason": "no judgment library configured",
                "recommendations": []}

    c = goal["contract"]
    query = " ".join(
        s for s in (
            goal.get("title", ""),
            c.get("desired_end_state", ""),
            c.get("allowed_scope", ""),
        ) if s
    ).strip()

    try:
        rec = library.recommend(query)
        recommendations = list(rec.get("recommendations", []))
    except Exception as exc:  # noqa: BLE001 — enhancement failures must be visible
        store.record_recommend_error(goal_id, f"{type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"auto-recommend failed: {exc}",
                "audited": True}

    # work-priority always offered when present (it governs the loop, not the
    # domain); avoid duplicating it if keyword search already surfaced it.
    if WORK_PRIORITY_ASSET not in {r.get("asset_id") for r in recommendations}:
        if _library_has(library, WORK_PRIORITY_ASSET):
            recommendations = [
                {"asset_id": WORK_PRIORITY_ASSET, "source": "auto-loop-governance",
                 "title": "工作优先级判断", "score": None}
            ] + recommendations

    store.set_steering_recommendations(
        goal_id, recommendations, source="auto-recommend")
    return {"ok": True, "recommendations": recommendations}


def _library_has(library: Any, asset_id: str) -> bool:
    try:
        return any(e.get("asset_id") == asset_id for e in library.assets())
    except Exception:  # noqa: BLE001
        return False
