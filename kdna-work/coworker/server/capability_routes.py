"""Modular HTTP routes for unified on-demand capability & judgment discovery (Wave E · Pillar E2).

Mount in ``coworker.server.app.create_app`` with one call::

    from .capability_routes import register_capability_routes
    register_capability_routes(app, manager)

Always available on HTTP (protected by global sidecar token & account wall middleware),
without adding any tools to the 97-tool model registry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ..capability_gateway import (
    CapabilityGateway,
    DEFAULT_SEARCH_LIMIT,
)


def _clean_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _canonical_path(value: Any) -> Optional[str]:
    """Resolve ``value`` to a canonical path string, rejecting NUL bytes and bad paths."""
    if not isinstance(value, (str, Path)):
        return None
    text = str(value).strip()
    if not text or "\x00" in text:
        return None
    try:
        return str(Path(text).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        return None


def _engine_workspace(engine: Any) -> Optional[str]:
    if engine is None:
        return None
    roots = getattr(engine, "roots", None) or []
    if roots:
        cand = _canonical_path(getattr(roots[0], "path", None))
        if cand:
            return cand
    audit_ctx = getattr(engine, "audit_context", None)
    if isinstance(audit_ctx, dict):
        cand = _canonical_path(audit_ctx.get("workspace"))
        if cand:
            return cand
    return None


def _is_protected_or_bound_session(manager: Any, sid: str) -> bool:
    if not sid or sid.startswith("__"):
        return True
    access = getattr(manager, "assistant_access", None)
    if access is not None:
        binding = getattr(access, "binding", None)
        if callable(binding):
            try:
                if binding(sid):
                    return True
            except Exception:
                return True
    runtime = getattr(manager, "assistant_project_runtime", None)
    if runtime is not None:
        protected = getattr(runtime, "protected_session", None)
        if callable(protected):
            try:
                if protected(sid):
                    return True
            except Exception:
                return True
    tasks = getattr(manager, "assistant_tasks", None)
    if tasks is not None:
        for_session = getattr(tasks, "for_session", None)
        if callable(for_session):
            try:
                if for_session(sid):
                    return True
            except Exception:
                return True
    is_proj_attempt = getattr(manager, "_is_project_attempt", None)
    if callable(is_proj_attempt):
        try:
            if is_proj_attempt(sid):
                return True
        except Exception:
            return True
    engines = getattr(manager, "_engines", None)
    if isinstance(engines, dict):
        eng = engines.get(sid)
        if eng is not None and (
            getattr(eng, "assistant_id", "")
            or getattr(eng, "project_id", "")
            or getattr(eng, "project_member_id", "")
        ):
            return True
    store = getattr(manager, "session_store", None)
    if store is not None:
        pm_binding = getattr(store, "project_member_binding", None)
        if callable(pm_binding):
            try:
                pid, mid = pm_binding(sid)
                if pid or mid:
                    return True
            except Exception:
                return True
    return False


def _manager_default_workspace(manager: Any) -> Optional[str]:
    """Read the manager's active workspace: ``current_workspace`` -> ``default_workspace``.

    Only falls back to ``manager.workspace`` for legacy test stubs that define neither
    ``current_workspace`` nor ``default_workspace``.
    """
    if manager is None:
        return None
    has_real_attrs = hasattr(manager, "current_workspace") or hasattr(
        manager, "default_workspace"
    )
    attrs = (
        ("current_workspace", "default_workspace")
        if has_real_attrs
        else ("current_workspace", "default_workspace", "workspace")
    )
    for attr in attrs:
        val = getattr(manager, attr, None)
        if val:
            canon = _canonical_path(val)
            if canon:
                return canon
    return None


def _allowed_workspaces(manager: Any) -> set[str]:
    """Canonical workspaces permitted for ``?workspace=`` without a ``session_id``."""
    allowed: set[str] = set()
    if manager is None:
        return allowed

    has_real_attrs = hasattr(manager, "current_workspace") or hasattr(
        manager, "default_workspace"
    )
    attrs = (
        ("current_workspace", "default_workspace")
        if has_real_attrs
        else ("current_workspace", "default_workspace", "workspace")
    )
    for attr in attrs:
        canon = _canonical_path(getattr(manager, attr, None))
        if canon:
            allowed.add(canon)

    engines = getattr(manager, "_engines", None)
    if isinstance(engines, dict):
        for sid_key, eng in list(engines.items()):
            if _is_protected_or_bound_session(manager, sid_key):
                continue
            ws = _engine_workspace(eng)
            if ws:
                allowed.add(ws)

    store = getattr(manager, "session_store", None)
    list_fn = getattr(store, "list", None) if store is not None else None
    if callable(list_fn):
        access = getattr(manager, "assistant_access", None)
        visible_fn = getattr(access, "visible", None) if access is not None else None
        lease = None
        if callable(visible_fn):
            from ..assistant_access import request_lease

            lease = request_lease.get()
        try:
            records = list_fn() or []
        except Exception:
            records = []
        for rec in records:
            sid_rec = _clean_str(getattr(rec, "session_id", ""))
            if not sid_rec:
                continue
            if (
                getattr(rec, "assistant_id", "")
                or getattr(rec, "project_id", "")
                or getattr(rec, "project_member_id", "")
            ):
                continue
            if _is_protected_or_bound_session(manager, sid_rec):
                continue
            if callable(visible_fn):
                try:
                    if not visible_fn(sid_rec, lease):
                        continue
                except Exception:
                    continue
            ws = _canonical_path(getattr(rec, "workspace", None))
            if ws:
                allowed.add(ws)

    return allowed


def register_capability_routes(
    app: FastAPI,
    manager: Any = None,
    *,
    gateway_provider: Any = None,
) -> None:
    """Attach ``GET /v1/capabilities/search`` and ``GET /v1/capabilities/describe`` to ``app``."""

    def _guard_session(sid: str) -> Optional[JSONResponse]:
        if not sid:
            return None
        if sid.startswith("__"):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "internal_session_forbidden",
                    "error": "Internal sessions cannot be queried",
                },
                status_code=403,
            )
        access = getattr(manager, "assistant_access", None)
        if access is not None:
            from ..assistant_access import request_lease
            from ..super_assistant import AssistantIdentityError

            lease = request_lease.get()
            try:
                access.check(sid, lease)
            except AssistantIdentityError as exc:
                return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
            binding = getattr(access, "binding", None)
            if callable(binding):
                try:
                    if binding(sid):
                        return JSONResponse(
                            {"ok": False, "code": "assistant_session_forbidden"},
                            status_code=403,
                        )
                except Exception:
                    return JSONResponse(
                        {"ok": False, "code": "assistant_session_forbidden"},
                        status_code=403,
                    )
        runtime = getattr(manager, "assistant_project_runtime", None)
        if runtime is not None and runtime.protected_session(sid):
            return JSONResponse(
                {"ok": False, "code": "assistant_project_session_read_only"},
                status_code=403,
            )
        if _is_protected_or_bound_session(manager, sid):
            return JSONResponse(
                {"ok": False, "code": "protected_session_forbidden"},
                status_code=403,
            )
        return None

    def _session_workspace(sid: str, target_engine: Any) -> tuple[Optional[str], Optional[JSONResponse]]:
        ws = _engine_workspace(target_engine)
        if ws:
            return ws, None
        if manager is None:
            return None, None
        engine_ws_fn = getattr(manager, "engine_workspace", None)
        if callable(engine_ws_fn):
            from ..super_assistant import AssistantIdentityError

            try:
                ws = _canonical_path(engine_ws_fn(sid))
            except AssistantIdentityError as exc:
                return None, JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
            except Exception:
                ws = None
            if ws:
                return ws, None
        store = getattr(manager, "session_store", None)
        load_fn = getattr(store, "load", None) if store is not None else None
        if callable(load_fn):
            try:
                rec = load_fn(sid)
            except Exception:
                rec = None
            if rec is not None:
                ws = _canonical_path(getattr(rec, "workspace", None))
                if ws:
                    return ws, None
        return None, None

    def _resolve_gateway(
        *, session_id: str = "", workspace: str = ""
    ) -> tuple[Optional[CapabilityGateway], Optional[JSONResponse]]:
        raw_ws_provided = isinstance(workspace, str) and (
            bool(workspace.strip()) or "\x00" in workspace
        )
        registry = None
        skill_loader = None
        resolved_ws = ""

        engines = getattr(manager, "_engines", None)
        engines_dict = engines if isinstance(engines, dict) else {}

        if session_id:
            target_engine = engines_dict.get(session_id)
            session_ws, err_resp = _session_workspace(session_id, target_engine)
            if err_resp is not None:
                return None, err_resp
            if raw_ws_provided:
                req_canon = _canonical_path(workspace)
                if req_canon is None or session_ws is None or req_canon != session_ws:
                    return None, JSONResponse(
                        {
                            "ok": False,
                            "code": "workspace_override_forbidden",
                            "error": "workspace parameter cannot override session workspace",
                        },
                        status_code=403,
                    )
                resolved_ws = session_ws
            else:
                resolved_ws = session_ws or _manager_default_workspace(manager) or ""

            if target_engine is not None:
                registry = getattr(target_engine, "registry", None)
                skill_loader = getattr(target_engine, "skill_loader", None)
            else:
                # Cold session: reuse a non-protected engine's tool registry (read-only) if present.
                for sid_key, eng in list(engines_dict.items()):
                    if not _is_protected_or_bound_session(manager, sid_key):
                        registry = getattr(eng, "registry", None)
                        break
        else:
            if raw_ws_provided:
                req_canon = _canonical_path(workspace)
                if manager is not None:
                    allowed = _allowed_workspaces(manager)
                    if req_canon is None or req_canon not in allowed:
                        return None, JSONResponse(
                            {
                                "ok": False,
                                "code": "workspace_not_allowed",
                                "error": "Requested workspace is not an active or registered workspace",
                            },
                            status_code=403,
                        )
                elif req_canon is None:
                    return None, JSONResponse(
                        {
                            "ok": False,
                            "code": "workspace_not_allowed",
                            "error": "Invalid workspace path",
                        },
                        status_code=403,
                    )
                resolved_ws = req_canon
            else:
                resolved_ws = _manager_default_workspace(manager) or ""

            chosen_engine = None
            first_non_protected = None
            for sid_key, eng in list(engines_dict.items()):
                if _is_protected_or_bound_session(manager, sid_key):
                    continue
                if first_non_protected is None:
                    first_non_protected = eng
                eng_ws = _engine_workspace(eng)
                if resolved_ws and eng_ws == resolved_ws:
                    chosen_engine = eng
                    break
            if chosen_engine is None:
                chosen_engine = first_non_protected

            if chosen_engine is not None:
                registry = getattr(chosen_engine, "registry", None)
                eng_ws = _engine_workspace(chosen_engine)
                if not resolved_ws and eng_ws:
                    resolved_ws = eng_ws
                if not resolved_ws or eng_ws == resolved_ws:
                    skill_loader = getattr(chosen_engine, "skill_loader", None)

        if callable(gateway_provider):
            return gateway_provider(session_id=session_id, workspace=resolved_ws), None

        kdna_lib = getattr(manager, "kdna_library", None) if manager is not None else None
        if kdna_lib is None:
            from ..tools.kdna_library import KdnaLibrary

            kdna_lib = KdnaLibrary

        # HTTP inspection is strictly read-only (`loaded_tools=None` never mutates a session).
        return (
            CapabilityGateway(
                registry=registry,
                loaded_tools=None,
                skill_store=getattr(manager, "skill_store", None) if manager is not None else None,
                skill_loader=skill_loader,
                workspace=resolved_ws or None,
                mcp_provider=getattr(manager, "list_mcp", None) if manager is not None else None,
                connector_provider=(
                    getattr(manager, "list_connectors", None) if manager is not None else None
                ),
                kdna_library=kdna_lib,
                include_disabled_skills=True,
            ),
            None,
        )

    @app.get("/v1/capabilities/search")
    def capabilities_search(
        q: str = "",
        query: str = "",
        kinds: str = "",
        limit: int = DEFAULT_SEARCH_LIMIT,
        session_id: str = "",
        workspace: str = "",
    ) -> Any:
        sid = _clean_str(session_id)
        denied = _guard_session(sid)
        if denied is not None:
            return denied

        gw, err_resp = _resolve_gateway(session_id=sid, workspace=workspace)
        if err_resp is not None:
            return err_resp
        assert gw is not None

        effective_query = q if q else query
        result = gw.search_capabilities(
            query=effective_query,
            kinds=kinds or None,
            limit=limit,
        )
        if result.get("ok") is True:
            return result
        return JSONResponse(result, status_code=400)

    @app.get("/v1/capabilities/describe")
    def capabilities_describe(
        id: str = "",
        capability_id: str = "",
        session_id: str = "",
        workspace: str = "",
    ) -> Any:
        sid = _clean_str(session_id)
        denied = _guard_session(sid)
        if denied is not None:
            return denied

        target_id = _clean_str(id) or _clean_str(capability_id)
        if not target_id:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "invalid_capability_id",
                    "error": "id query parameter is required",
                },
                status_code=400,
            )

        gw, err_resp = _resolve_gateway(session_id=sid, workspace=workspace)
        if err_resp is not None:
            return err_resp
        assert gw is not None

        result = gw.describe_capability(target_id)
        if result.get("ok") is True:
            return result
        code = str(result.get("code") or "")
        status = 404 if code == "capability_not_found" else 400
        return JSONResponse(result, status_code=status)


__all__ = ["register_capability_routes"]
