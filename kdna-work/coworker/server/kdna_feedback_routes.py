"""Modular FastAPI routes for KDNA feedback-to-judgment loop, attribution, and persistent Domains.

Mount in ``coworker.server.app.create_app`` with one call::

    from .kdna_feedback_routes import register_kdna_feedback_routes
    register_kdna_feedback_routes(app, manager)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ..kdna_domains_store import KdnaDomainsStore
from ..kdna_feedback_loop import (
    confirm_judgment_proposal,
    discard_judgment_proposal,
    export_judgment_proposal,
    get_judgment_proposal,
    handoff_proposal_to_studio,
    list_judgment_proposals,
    list_tasks_using_asset,
    propose_judgment_from_feedback,
)
from ..secrets import state_dir as default_state_dir
from ..tools.kdna_library import KdnaLibrary


def _status_for_code(code: Optional[str]) -> int:
    if not code:
        return 400
    if code.endswith("_NOT_FOUND"):
        return 404
    if (
        code.endswith("_DUPLICATE")
        or code.endswith("_ALREADY_FINALIZED")
        or code.endswith("_ALREADY_CONFIRMED")
        or code.endswith("_OUTPUT_EXISTS")
        or code.endswith("_PROPOSAL_ONLY")
    ):
        return 409
    return 400


def register_kdna_feedback_routes(
    app: FastAPI,
    manager: Any = None,
    *,
    library_provider: Any = None,
    state_dir_override: Optional[str | Path] = None,
    complete_provider: Any = None,
) -> None:
    """Attach feedback-to-judgment, asset-task attribution, and persistent Domains routes."""

    _cache: dict[str, Any] = {}

    def _configured_complete() -> tuple[Any, str]:
        if callable(complete_provider):
            return complete_provider()
        if manager is None:
            return None, ""
        if hasattr(manager, "provider") and getattr(manager, "provider", None) is None:
            return None, ""
        raw_model = getattr(manager, "model", "")
        model = raw_model.strip() if isinstance(raw_model, str) else ""
        complete = getattr(manager, "provider_complete", None)
        if not model or not callable(complete):
            return None, ""
        return complete, model

    def resolve_state_dir() -> Path:
        if state_dir_override is not None:
            return Path(state_dir_override).expanduser()
        manager_dir = getattr(manager, "data_dir", None)
        if manager_dir:
            return Path(manager_dir).expanduser()
        return default_state_dir()

    def resolve_library() -> KdnaLibrary:
        if callable(library_provider):
            return library_provider()
        lib = _cache.get("library")
        if lib is None:
            lib = KdnaLibrary()
            _cache["library"] = lib
        return lib

    def resolve_domains_store() -> KdnaDomainsStore:
        root = resolve_state_dir()
        cached = _cache.get("domains_store")
        if cached is None or cached.state_dir != root:
            cached = KdnaDomainsStore(root)
            _cache["domains_store"] = cached
        return cached

    def _result_response(result: dict[str, Any]) -> Any:
        if result.get("ok") is True:
            return result
        return JSONResponse(result, status_code=_status_for_code(result.get("code")))

    # ------------------------------------------------------------------ #
    # Feedback -> Judgment draft proposals (K14-compliant)
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/feedback/propose")
    def kdna_feedback_propose(body: dict[str, Any]) -> Any:
        body = body or {}
        complete, model = _configured_complete()
        result = propose_judgment_from_feedback(
            resolve_state_dir(),
            task_id=str(body.get("task_id") or ""),
            turn_id=str(body.get("turn_id") or ""),
            feedback_text=str(body.get("feedback_text") or ""),
            asset_id=body.get("asset_id"),
            asset_version=body.get("asset_version"),
            asset_path=body.get("asset_path"),
            judgment_id=body.get("judgment_id"),
            library=resolve_library(),
            language=str(body.get("language") or "zh"),
            title=body.get("title"),
            question=body.get("question") or body.get("focus"),
            why=body.get("why"),
            conditions=body.get("conditions") or body.get("applies_when"),
            boundaries=body.get("boundaries"),
            exceptions=body.get("exceptions") if isinstance(body.get("exceptions"), list) else None,
            reasons=body.get("reasons") if isinstance(body.get("reasons"), list) else None,
            form=body.get("form"),
            answer_kind=body.get("answer_kind"),
            existing_judgment=body.get("existing_judgment"),
            complete=complete,
            model=model,
            handoff_to_studio=bool(body.get("handoff_to_studio", False)),
        )
        return _result_response(result)

    @app.get("/v1/kdna/feedback/proposals")
    def kdna_feedback_proposals(
        status: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "proposals": list_judgment_proposals(
                resolve_state_dir(),
                status=status,
                task_id=task_id,
            ),
        }

    @app.get("/v1/kdna/feedback/proposals/{proposal_id}")
    def kdna_feedback_proposal_detail(proposal_id: str) -> Any:
        found = get_judgment_proposal(resolve_state_dir(), proposal_id)
        if found is None:
            return JSONResponse(
                {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": f"proposal {proposal_id} not found"},
                status_code=404,
            )
        return {"ok": True, "proposal": found}

    @app.post("/v1/kdna/feedback/proposals/{proposal_id}/confirm")
    def kdna_feedback_proposal_confirm(proposal_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        result = confirm_judgment_proposal(
            proposal_id,
            confirmed_by_user=body.get("confirmed_by_user") is True,
            edited_fields=body.get("edited_fields"),
            state_dir=resolve_state_dir(),
            library=resolve_library(),
            language=body.get("language"),
            note=body.get("note"),
        )
        if result.get("ok") is True and manager is not None and callable(getattr(manager, "notify_library_changed", None)):
            try:
                manager.notify_library_changed({
                    "reason": "feedback_confirmed",
                    "asset_id": result.get("asset_id"),
                    "version": result.get("version"),
                })
            except Exception:  # noqa: BLE001
                pass
        return _result_response(result)

    @app.post("/v1/kdna/feedback/proposals/{proposal_id}/handoff-studio")
    def kdna_feedback_proposal_handoff_studio(proposal_id: str) -> Any:
        result = handoff_proposal_to_studio(
            resolve_state_dir(),
            proposal_id,
            library=resolve_library(),
        )
        return _result_response(result)

    @app.post("/v1/kdna/feedback/proposals/{proposal_id}/export-proposal")
    def kdna_feedback_proposal_export(proposal_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        result = export_judgment_proposal(
            body.get("out_dir"),  # type: ignore[arg-type]
            proposal_id=proposal_id,
            state_dir=resolve_state_dir(),
            library=resolve_library(),
            asset_path=body.get("asset_path"),
            filename=body.get("filename"),
            edited_fields=body.get("edited_fields"),
            operations=body.get("operations"),
            op=body.get("op"),
            judgment_id=body.get("judgment_id"),
            summary=body.get("summary"),
            rationale=body.get("rationale"),
            target_version=body.get("target_version"),
            trace_id=body.get("trace_id"),
            event_ids=body.get("event_ids") if isinstance(body.get("event_ids"), list) else None,
        )
        return _result_response(result)

    @app.post("/v1/kdna/feedback/export-proposal")
    def kdna_feedback_direct_export(body: dict[str, Any]) -> Any:
        body = body or {}
        result = export_judgment_proposal(
            body.get("out_dir"),  # type: ignore[arg-type]
            state_dir=resolve_state_dir(),
            library=resolve_library(),
            asset_path=body.get("asset_path"),
            base_asset=body.get("base_asset"),
            filename=body.get("filename"),
            edited_fields=body.get("edited_fields"),
            operations=body.get("operations"),
            op=body.get("op"),
            judgment_id=body.get("judgment_id"),
            feedback_text=body.get("feedback_text"),
            summary=body.get("summary"),
            rationale=body.get("rationale"),
            target_version=body.get("target_version"),
            trace_id=body.get("trace_id"),
            event_ids=body.get("event_ids") if isinstance(body.get("event_ids"), list) else None,
        )
        return _result_response(result)

    @app.post("/v1/kdna/feedback/proposals/{proposal_id}/discard")
    def kdna_feedback_proposal_discard(proposal_id: str) -> Any:
        result = discard_judgment_proposal(resolve_state_dir(), proposal_id)
        return _result_response(result)

    # ------------------------------------------------------------------ #
    # Asset <-> Task bidirectional attribution
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/attribution/asset-tasks")
    def kdna_asset_tasks(
        asset_id: str = "",
        asset_version: Optional[str] = None,
    ) -> Any:
        result = list_tasks_using_asset(
            resolve_state_dir(),
            asset_id=asset_id,
            asset_version=asset_version,
        )
        return _result_response(result)

    # ------------------------------------------------------------------ #
    # Persistent Domains CRUD & asset binding
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/domains")
    def kdna_domains_list() -> Any:
        try:
            domains = resolve_domains_store().list_domains()
        except ValueError as exc:
            return JSONResponse(
                {"ok": False, "code": "KDNA_DOMAIN_STORE_CORRUPT", "error": str(exc)},
                status_code=500,
            )
        return {"ok": True, "domains": domains}

    @app.post("/v1/kdna/domains")
    def kdna_domains_create(body: dict[str, Any]) -> Any:
        result = resolve_domains_store().create_domain(body or {})
        return _result_response(result)

    @app.put("/v1/kdna/domains/{domain_id}")
    def kdna_domains_update(domain_id: str, body: dict[str, Any]) -> Any:
        result = resolve_domains_store().update_domain(domain_id, body or {})
        return _result_response(result)

    @app.delete("/v1/kdna/domains/{domain_id}")
    def kdna_domains_delete(domain_id: str) -> Any:
        result = resolve_domains_store().delete_domain(domain_id)
        return _result_response(result)

    @app.post("/v1/kdna/domains/{domain_id}/assets")
    def kdna_domains_bind_assets(domain_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        asset_ids = body.get("asset_ids")
        if asset_ids is None and isinstance(body.get("assetIds"), list):
            asset_ids = body.get("assetIds")
        result = resolve_domains_store().bind_assets(
            domain_id,
            asset_ids if isinstance(asset_ids, list) else [],
            replace=bool(body.get("replace", False)),
        )
        return _result_response(result)

    @app.delete("/v1/kdna/domains/{domain_id}/assets/{asset_id:path}")
    def kdna_domains_unbind_asset(domain_id: str, asset_id: str) -> Any:
        result = resolve_domains_store().unbind_asset(domain_id, asset_id)
        return _result_response(result)


__all__ = ["register_kdna_feedback_routes"]
