"""Modular HTTP routes for inspecting and toggling the Workspace Safe sandbox profile.

Mount once in ``coworker.server.app.create_app`` with one call:

    from .workspace_safe_routes import register_workspace_safe_routes
    register_workspace_safe_routes(app, manager)

Security invariants:
* Enforces ``assistant_access.check(session_id, lease)`` and
  ``assistant_project_runtime.protected_session(session_id)`` for both query-string
  and JSON-body ``session_id`` values; unauthorized callers get 403 with zero mutation.
* Global toggles never silently mutate assistant-bound or protected project engines.
* Unknown or malformed profile names fail closed with 400.
"""

from __future__ import annotations

import threading
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ..config import (
    effective_workspace_safe_profile,
    save_workspace_safe_profile,
)
from ..workspace_safe import (
    PROFILE_STANDARD,
    VALID_PROFILES,
    apply_workspace_safe_to_engine,
    detect_engine_profile,
    get_workspace_safe_profile,
    host_sandbox_available,
    normalize_profile_name,
)


def _clean_session_id(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_protected_or_bound_session(manager: Any, sid: str) -> bool:
    if sid.startswith("__"):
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
    return False


def register_workspace_safe_routes(app: FastAPI, manager: Any) -> None:
    """Attach ``GET /v1/workspace-safe`` and ``POST /v1/workspace-safe`` to ``app``."""

    lock = threading.RLock()
    session_profiles: dict[str, str] = {}

    def _guard_session(sid: str, *, mutate: bool) -> Optional[JSONResponse]:
        if not sid:
            return None
        access = getattr(manager, "assistant_access", None)
        if access is not None:
            from ..assistant_access import request_lease
            from ..super_assistant import AssistantIdentityError

            lease = request_lease.get()
            try:
                access.check(sid, lease)
            except AssistantIdentityError as exc:
                return JSONResponse(
                    {"ok": False, "code": str(exc)},
                    status_code=403,
                )
        if mutate:
            if sid.startswith("__"):
                return JSONResponse(
                    {"ok": False, "code": "internal_session_read_only"},
                    status_code=403,
                )
            runtime = getattr(manager, "assistant_project_runtime", None)
            if runtime is not None and runtime.protected_session(sid):
                return JSONResponse(
                    {"ok": False, "code": "assistant_project_session_read_only"},
                    status_code=403,
                )
            if access is not None:
                binding = getattr(access, "binding", None)
                if callable(binding) and binding(sid):
                    return JSONResponse(
                        {"ok": False, "code": "assistant_session_workspace_safe_forbidden"},
                        status_code=403,
                    )
        return None

    def _live_engine(sid: str) -> Any:
        engines = getattr(manager, "_engines", None)
        if isinstance(engines, dict) and sid:
            return engines.get(sid)
        return None

    def _build_payload(
        profile_name: str,
        *,
        scope: str,
        sid: str = "",
        engine: Any = None,
    ) -> dict[str, Any]:
        prof = get_workspace_safe_profile(profile_name)
        sandbox_avail = host_sandbox_available()
        sandbox_active = bool(sandbox_avail and prof.local_sandbox)
        if engine is not None:
            perms = getattr(engine, "permissions", None)
            backed = getattr(perms, "sandbox_backed", None)
            if callable(backed):
                try:
                    sandbox_active = bool(backed())
                except Exception:
                    sandbox_active = False
        payload = prof.as_dict(
            sandbox_available=sandbox_avail,
            sandbox_active=sandbox_active,
        )
        payload["ok"] = True
        payload["scope"] = scope
        payload["session_id"] = sid or None
        payload["profiles"] = list(VALID_PROFILES)
        return payload

    @app.get("/v1/workspace-safe")
    def get_workspace_safe(session_id: str = "") -> Any:
        sid = _clean_session_id(session_id)
        denied = _guard_session(sid, mutate=False)
        if denied is not None:
            return denied

        with lock:
            engine = _live_engine(sid) if sid else None
            if sid:
                if sid in session_profiles:
                    active = session_profiles[sid]
                    scope = "session"
                elif engine is not None:
                    active = detect_engine_profile(engine) or effective_workspace_safe_profile()
                    scope = "session"
                else:
                    active = effective_workspace_safe_profile()
                    scope = "global"
            else:
                active = effective_workspace_safe_profile()
                scope = "global"
        return _build_payload(active, scope=scope, sid=sid, engine=engine)

    @app.post("/v1/workspace-safe")
    def set_workspace_safe(
        body: Optional[dict[str, Any]] = None,
        session_id: str = "",
    ) -> Any:
        payload_in = body if isinstance(body, dict) else {}
        query_sid = _clean_session_id(session_id)
        raw_body_sid = payload_in.get("session_id")
        if raw_body_sid is not None and not isinstance(raw_body_sid, str):
            return JSONResponse(
                {"ok": False, "code": "invalid_session_id", "error": "session_id must be a string"},
                status_code=400,
            )
        body_sid = _clean_session_id(raw_body_sid)
        if query_sid and body_sid and query_sid != body_sid:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "workspace_safe_session_mismatch",
                    "error": "query session_id and body session_id do not match",
                },
                status_code=400,
            )
        target_sid = body_sid or query_sid

        # Enforce isolation boundary BEFORE touching any config or engine state.
        denied = _guard_session(target_sid, mutate=True)
        if denied is not None:
            return denied

        raw_profile = payload_in.get("profile")
        try:
            normalized = normalize_profile_name(raw_profile)
        except ValueError:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "invalid_workspace_safe_profile",
                    "error": f"profile must be one of: {', '.join(VALID_PROFILES)}",
                    "allowed_profiles": list(VALID_PROFILES),
                },
                status_code=400,
            )

        persist_flag = payload_in.get("persist")
        if persist_flag is not None and not isinstance(persist_flag, bool):
            return JSONResponse(
                {"ok": False, "code": "invalid_persist_flag", "error": "persist must be a boolean"},
                status_code=400,
            )

        with lock:
            if target_sid:
                session_profiles[target_sid] = normalized
                engine = _live_engine(target_sid)
                if engine is not None:
                    apply_workspace_safe_to_engine(engine, normalized)
                if persist_flag is True:
                    save_workspace_safe_profile(normalized)
                scope = "session"
            else:
                if persist_flag is not False:
                    save_workspace_safe_profile(normalized)
                engines = getattr(manager, "_engines", None)
                if isinstance(engines, dict):
                    for sid_key, eng in list(engines.items()):
                        if sid_key in session_profiles:
                            continue
                        if _is_protected_or_bound_session(manager, sid_key):
                            continue
                        apply_workspace_safe_to_engine(eng, normalized)
                engine = None
                scope = "global"

        notify = getattr(manager, "notify_data_changed", None)
        if callable(notify):
            try:
                notify("settings")
            except Exception:
                pass

        return _build_payload(normalized, scope=scope, sid=target_sid, engine=engine)


__all__ = ["PROFILE_STANDARD", "register_workspace_safe_routes"]
