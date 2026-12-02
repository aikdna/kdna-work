"""Modular FastAPI routes for Sleep-Time Memory Consolidation (K14-compliant).

Mount in ``coworker.server.app.create_app`` with one call::

    from .memory_consolidation_routes import register_memory_consolidation_routes
    register_memory_consolidation_routes(app, manager)

All routes live under ``/v1/memory/consolidation/*`` so they inherit the app's
global sidecar token and login-wall middleware. Mutations additionally enforce
``assistant_access`` isolation so assistant-bound or protected project contexts
can never write into global personal memory.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse

from ..memory.sleep_consolidation import (
    STATUS_PENDING,
    TARGET_PERSONAL_ASSET,
    SessionIsolationError,
    _PROJECT_ATTEMPT_SID_RE,
    _load_excluded_sessions_from_db,
    _manager_session_excluded,
    accept_proposal,
    consolidate_memory,
    dismiss_proposal,
    get_proposal,
    list_proposals,
)
from ..secrets import state_dir as default_state_dir


def _truthy_flag(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return False


def _status_for_code(code: Optional[str]) -> int:
    if not code:
        return 400
    if code.endswith("_NOT_FOUND"):
        return 404
    if code in {
        "PROPOSAL_ALREADY_FINALIZED",
        "PROPOSAL_ALREADY_ACCEPTED",
        "PROPOSAL_ACCEPT_IN_PROGRESS",
        "MEMORY_FULL",
    }:
        return 409
    if code in {"ASSISTANT_MEMORY_NOT_ENABLED", "ASSISTANT_SESSION_UNAVAILABLE"}:
        return 403
    if code == "SESSION_ISOLATION_UNAVAILABLE":
        return 503
    return 400


def _proposal_source_sessions(proposal: Any) -> tuple[list[str], bool]:
    """Return ``(session_ids, malformed)`` for one proposal record."""
    if not isinstance(proposal, dict):
        return [], True
    sids: list[str] = []
    raw_list = proposal.get("source_sessions")
    if raw_list is not None:
        if not isinstance(raw_list, list):
            return [], True
        for item in raw_list:
            if not isinstance(item, str):
                return [], True
            sid = item.strip()
            if sid and sid not in sids:
                sids.append(sid)
    raw_single = proposal.get("source_session_id")
    if raw_single is not None:
        if not isinstance(raw_single, str):
            return [], True
        sid = raw_single.strip()
        if sid and sid not in sids:
            sids.append(sid)
    return sids, False


def register_memory_consolidation_routes(
    app: FastAPI,
    manager: Any = None,
    *,
    state_dir_override: Optional[str | Path] = None,
) -> None:
    """Attach Sleep-Time memory consolidation proposal list/accept/dismiss routes."""

    def resolve_state_dir() -> Path:
        if state_dir_override is not None:
            return Path(state_dir_override).expanduser()
        manager_dir = getattr(manager, "data_dir", None)
        if manager_dir:
            return Path(manager_dir).expanduser()
        return default_state_dir()

    def _is_session_excluded(sid: str, db_excluded: set[str], lease: Any = None) -> bool:
        clean = str(sid or "").strip()
        if not clean:
            return True
        if _PROJECT_ATTEMPT_SID_RE.match(clean):
            return True
        if clean in db_excluded:
            return True
        if _manager_session_excluded(manager, clean):
            return True
        access = getattr(manager, "assistant_access", None) if manager is not None else None
        if access is not None:
            from ..super_assistant import AssistantIdentityError

            try:
                access.check(clean, lease)
            except AssistantIdentityError:
                return True
            except Exception:  # noqa: BLE001 — fail-closed
                return True
            try:
                if access.binding(clean):
                    return True
            except Exception:  # noqa: BLE001 — fail-closed
                return True
        return False

    def _proposal_excluded(proposal: dict[str, Any], db_excluded: set[str], lease: Any = None) -> bool:
        sids, malformed = _proposal_source_sessions(proposal)
        if malformed:
            return True
        return any(_is_session_excluded(sid, db_excluded, lease) for sid in sids)

    def _guard_restricted_context(
        request: Request,
        body: Optional[dict[str, Any]] = None,
        *,
        proposal: Optional[dict[str, Any]] = None,
        state_root: Optional[Path] = None,
    ) -> Optional[JSONResponse]:
        """Refuse global memory access/writes from restricted assistant or protected project contexts."""
        payload = body if isinstance(body, dict) else {}

        # Middleware marks restricted assistant/project-attempt scopes with assistant_guard.
        if request.scope.get("assistant_guard") is not None:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "ASSISTANT_MEMORY_NOT_ENABLED",
                    "error": "assistant_memory_not_enabled",
                },
                status_code=403,
            )

        # Explicit assistant_id in payload or query params cannot write to global personal memory.
        explicit_assistant_id = str(
            payload.get("assistant_id") or request.query_params.get("assistant_id") or ""
        ).strip()
        if explicit_assistant_id:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "ASSISTANT_MEMORY_NOT_ENABLED",
                    "error": "assistant_memory_not_enabled",
                },
                status_code=403,
            )

        # Check explicit session_id (query or body) plus any source sessions on the proposal.
        session_ids: list[str] = []
        for raw_sid in (
            payload.get("session_id"),
            request.query_params.get("session_id"),
        ):
            sid = str(raw_sid or "").strip()
            if sid and sid not in session_ids:
                session_ids.append(sid)
        if proposal is not None:
            prop_sids, malformed = _proposal_source_sessions(proposal)
            if malformed:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "ASSISTANT_MEMORY_NOT_ENABLED",
                        "error": "assistant_memory_not_enabled",
                    },
                    status_code=403,
                )
            for sid in prop_sids:
                if sid not in session_ids:
                    session_ids.append(sid)

        if not session_ids:
            return None

        root = state_root if state_root is not None else resolve_state_dir()
        try:
            db_excluded = _load_excluded_sessions_from_db(root)
        except SessionIsolationError as exc:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "SESSION_ISOLATION_UNAVAILABLE",
                    "error": str(exc),
                },
                status_code=503,
            )

        access = getattr(manager, "assistant_access", None) if manager is not None else None
        lease = None
        if access is not None:
            from ..assistant_access import request_lease
            from ..super_assistant import AssistantIdentityError

            lease = request_lease.get()
            for sid in session_ids:
                try:
                    access.check(sid, lease)
                except AssistantIdentityError as exc:
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "ASSISTANT_SESSION_UNAVAILABLE",
                            "error": str(exc),
                        },
                        status_code=403,
                    )
                except Exception:  # noqa: BLE001 — fail-closed on isolation errors
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "ASSISTANT_MEMORY_NOT_ENABLED",
                            "error": "assistant_memory_not_enabled",
                        },
                        status_code=403,
                    )
                try:
                    is_bound = bool(access.binding(sid))
                except Exception:  # noqa: BLE001 — fail-closed on isolation errors
                    is_bound = True
                if is_bound:
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "ASSISTANT_MEMORY_NOT_ENABLED",
                            "error": "assistant_memory_not_enabled",
                        },
                        status_code=403,
                    )

        for sid in session_ids:
            if (
                _PROJECT_ATTEMPT_SID_RE.match(sid)
                or sid in db_excluded
                or _manager_session_excluded(manager, sid)
            ):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "ASSISTANT_MEMORY_NOT_ENABLED",
                        "error": "assistant_memory_not_enabled",
                    },
                    status_code=403,
                )
        return None

    def _result_response(result: dict[str, Any]) -> Any:
        if result.get("ok") is True:
            return result
        return JSONResponse(result, status_code=_status_for_code(result.get("code")))

    @app.get("/v1/memory/consolidation/proposals")
    def memory_consolidation_list(
        request: Request,
        refresh: Optional[str] = None,
        status: Optional[str] = STATUS_PENDING,
    ) -> Any:
        state_root = resolve_state_dir()
        denied = _guard_restricted_context(request, state_root=state_root)
        if denied is not None:
            return denied

        try:
            db_excluded = _load_excluded_sessions_from_db(state_root)
        except SessionIsolationError as exc:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "SESSION_ISOLATION_UNAVAILABLE",
                    "error": str(exc),
                },
                status_code=503,
            )

        lease = None
        if manager is not None and getattr(manager, "assistant_access", None) is not None:
            from ..assistant_access import request_lease

            lease = request_lease.get()

        memory_enabled_fn = getattr(manager, "memory_enabled", None) if manager is not None else None
        memory_enabled = bool(memory_enabled_fn()) if callable(memory_enabled_fn) else True

        def _filtered_listing() -> tuple[list[dict[str, Any]], int, str]:
            listed_all = list_proposals(state_root, status="all")
            visible_all = [
                row
                for row in (listed_all.get("proposals") or [])
                if not _proposal_excluded(row, db_excluded, lease)
            ]
            pending_count = sum(1 for r in visible_all if r.get("status") == STATUS_PENDING)
            if status and status != "all":
                visible = [r for r in visible_all if r.get("status") == status]
            else:
                visible = visible_all
            return visible, pending_count, str(listed_all.get("last_scan_at") or "")

        do_refresh = _truthy_flag(refresh)
        if do_refresh:
            if not memory_enabled:
                visible, pending_count, last_scan_at = _filtered_listing()
                return {
                    "ok": True,
                    "proposals": visible,
                    "pending_count": pending_count,
                    "count": len(visible),
                    "refreshed": False,
                    "memory_enabled": False,
                    "scanned_sessions": 0,
                    "added": 0,
                    "updated": 0,
                    "last_scan_at": last_scan_at,
                }
            excluded_cb = (
                (lambda s: _manager_session_excluded(manager, s))
                if manager is not None
                else None
            )
            scan = consolidate_memory(
                state_root,
                personal_store=getattr(manager, "personal_memory_store", None) if manager is not None else None,
                bounded_store=getattr(manager, "bounded_memory", None) if manager is not None else None,
                is_session_excluded=excluded_cb,
                force_rescan=True,
            )
            if scan.get("ok") is False:
                return _result_response(scan)
            visible, pending_count, last_scan_at = _filtered_listing()
            return {
                "ok": True,
                "proposals": visible,
                "pending_count": pending_count,
                "count": len(visible),
                "refreshed": True,
                "scanned_sessions": scan.get("scanned_sessions", 0),
                "added": scan.get("added", 0),
                "updated": scan.get("updated", 0),
                "last_scan_at": last_scan_at,
            }

        visible, pending_count, last_scan_at = _filtered_listing()
        return {
            "ok": True,
            "proposals": visible,
            "pending_count": pending_count,
            "count": len(visible),
            "last_scan_at": last_scan_at,
            "refreshed": False,
        }

    @app.post("/v1/memory/consolidation/proposals/{proposal_id}/accept")
    def memory_consolidation_accept(
        proposal_id: str,
        request: Request,
        body: Optional[dict[str, Any]] = Body(default=None),
    ) -> Any:
        payload = body if isinstance(body, dict) else {}
        state_root = resolve_state_dir()
        existing = get_proposal(state_root, proposal_id)
        denied = _guard_restricted_context(
            request, payload, proposal=existing, state_root=state_root
        )
        if denied is not None:
            return denied

        # Preserve explicit `not_when: []` (empty list) AND preserve invalid non-None types
        # so strict validation returns 400 instead of silently falling back to candidates.
        if "not_when" in payload and payload["not_when"] is not None:
            not_when: Any = payload["not_when"]
        elif "does_not_apply_when" in payload and payload["does_not_apply_when"] is not None:
            not_when = payload["does_not_apply_when"]
        else:
            not_when = None

        raw_target = payload.get("target")
        target: Any = TARGET_PERSONAL_ASSET if raw_target is None else raw_target

        memory_enabled_fn = getattr(manager, "memory_enabled", None) if manager is not None else None
        memory_enabled = bool(memory_enabled_fn()) if callable(memory_enabled_fn) else True

        result = accept_proposal(
            proposal_id,
            confirmed_by_user=payload.get("confirmed_by_user") is True,
            statement=payload.get("statement"),
            not_when=not_when,
            target=target,
            state_dir=state_root,
            personal_store=getattr(manager, "personal_memory_store", None) if manager is not None else None,
            bounded_store=getattr(manager, "bounded_memory", None) if manager is not None else None,
            memory_enabled=memory_enabled,
        )
        if result.get("ok") is True and manager is not None:
            notify = getattr(manager, "notify_data_changed", None)
            if callable(notify):
                try:
                    notify("memory")
                except Exception:  # noqa: BLE001
                    pass
        return _result_response(result)

    @app.post("/v1/memory/consolidation/proposals/{proposal_id}/dismiss")
    def memory_consolidation_dismiss(
        proposal_id: str,
        request: Request,
        body: Optional[dict[str, Any]] = Body(default=None),
    ) -> Any:
        payload = body if isinstance(body, dict) else {}
        state_root = resolve_state_dir()
        existing = get_proposal(state_root, proposal_id)
        denied = _guard_restricted_context(
            request, payload, proposal=existing, state_root=state_root
        )
        if denied is not None:
            return denied

        raw_reason = payload.get("reason")
        if raw_reason is not None and not isinstance(raw_reason, str):
            return JSONResponse(
                {"ok": False, "code": "INVALID_REASON", "error": "reason must be a string"},
                status_code=400,
            )

        result = dismiss_proposal(
            proposal_id,
            state_dir=state_root,
            reason=raw_reason,
        )
        if result.get("ok") is True and manager is not None:
            notify = getattr(manager, "notify_data_changed", None)
            if callable(notify):
                try:
                    notify("memory")
                except Exception:  # noqa: BLE001
                    pass
        return _result_response(result)


__all__ = ["register_memory_consolidation_routes"]
