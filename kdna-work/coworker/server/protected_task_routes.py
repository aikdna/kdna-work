"""Single-task explicit authorization routes for personal encrypted ``.kdna`` assets.

Provides preview, preflight verification, and catalog lookup endpoints so the
GUI can present an explicit single-task disclosure modal before dispatching a
task with a protected judgment.

Mount once in ``coworker.server.app.create_app`` via:

    from .protected_task_routes import register_protected_task_routes
    register_protected_task_routes(app, manager)

Security guarantees:
* Preview never decrypts the protected container or reveals any key material.
* Verify runs strictly fail-closed via ``task_judgment.prepare_selected_binding``
  with zero plaintext persisted to disk and zero credentials echoed in responses.
* Every error returns a stable machine-readable code without stderr or secrets.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from fastapi import Request
from fastapi.responses import JSONResponse

from ..task_judgment import (
    KdnaTaskBindingError,
    MAX_PROTECTED_MODEL_CHARS,
    MAX_PROTECTED_PROVIDER_CHARS,
    MODE_SELECTED,
    check_task_selection,
    prepare_selected_binding,
    resolve_target_model,
)
from ..tools.kdna_library import KdnaLibrary
from ..tools.kdna_protection import KdnaProtectionService

SCOPE_DESKTOP_TASK = "desktop_task"
SCOPE_SESSION_TURN = "session_turn"
MOBILE_JUDGMENT_AUTHORIZATION_ROUTE = "/v1/tasks/mobile-judgment-authorization"
_ALLOWED_SCOPES = frozenset({SCOPE_DESKTOP_TASK, SCOPE_SESSION_TURN})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _normalize_scope(scope: Any) -> str:
    if scope is None:
        return SCOPE_DESKTOP_TASK
    if not isinstance(scope, str):
        raise KdnaTaskBindingError(
            "KDNA_TASK_PROTECTED_SCOPE_INVALID",
            "scope must be 'desktop_task' or 'session_turn'",
            detail={"scope_type": type(scope).__name__},
        )
    norm = scope.strip().lower()
    if not norm:
        return SCOPE_DESKTOP_TASK
    if norm not in _ALLOWED_SCOPES:
        raise KdnaTaskBindingError(
            "KDNA_TASK_PROTECTED_SCOPE_INVALID",
            "scope must be 'desktop_task' or 'session_turn'",
            detail={"scope": norm},
        )
    return norm


def _resolve_session_turn_target(
    *,
    requested_provider: Optional[str] = None,
    requested_model: Optional[str] = None,
) -> tuple[str, str]:
    """Validate an explicit Composer-selected ``(target_provider, target_model)``.

    Used only when ``scope == "session_turn"`` (pre-first-turn model selection
    in the Composer). Both fields are strictly required and validated fail-closed;
    actual outbound execution still enforces ``engine.model`` inside
    ``engine._prepare_work_judgment``.
    """
    raw_provider = _text(requested_provider).lower()
    raw_model = _text(requested_model)
    if (
        not raw_provider
        or not raw_model
        or len(raw_provider) > MAX_PROTECTED_PROVIDER_CHARS
        or len(raw_model) > MAX_PROTECTED_MODEL_CHARS
        or any(ch.isspace() or ord(ch) < 32 for ch in raw_provider)
        or any(ord(ch) < 32 for ch in raw_model)
    ):
        raise KdnaTaskBindingError(
            "KDNA_TASK_PROTECTED_TARGET_REQUIRED",
            "session_turn authorization requires explicit non-empty target_provider and target_model",
            detail={
                "scope": SCOPE_SESSION_TURN,
                "target_provider": raw_provider or None,
                "target_model": raw_model or None,
            },
        )
    if ":" in raw_model:
        _head, rest = raw_model.split(":", 1)
        if not rest.strip():
            raise KdnaTaskBindingError(
                "KDNA_TASK_PROTECTED_TARGET_REQUIRED",
                "session_turn authorization requires a valid non-empty target_model",
                detail={"scope": SCOPE_SESSION_TURN, "target_provider": raw_provider},
            )
        inferred_provider, _ = resolve_target_model(raw_model, default_provider=raw_provider)
        if inferred_provider != raw_provider:
            raise KdnaTaskBindingError(
                "KDNA_TASK_PROTECTED_TARGET_MISMATCH",
                "target_model provider prefix conflicts with target_provider",
                detail={
                    "scope": SCOPE_SESSION_TURN,
                    "authorized_provider": raw_provider,
                    "authorized_model": raw_model,
                    "expected_provider": inferred_provider,
                },
            )
    resolved_provider, resolved_model = resolve_target_model(
        raw_model,
        provider=raw_provider,
        default_provider=raw_provider,
    )
    if not resolved_provider or not resolved_model:
        raise KdnaTaskBindingError(
            "KDNA_TASK_PROTECTED_TARGET_REQUIRED",
            "session_turn authorization requires explicit non-empty target_provider and target_model",
            detail={"scope": SCOPE_SESSION_TURN},
        )
    return resolved_provider, resolved_model


def _resolve_manager_target(
    manager: Any,
    *,
    requested_provider: Optional[str] = None,
    requested_model: Optional[str] = None,
    strict_manager: bool = False,
) -> tuple[str, str]:
    """Determine the authoritative outbound ``(target_provider, target_model)``."""
    raw_model = _text(requested_model)
    raw_provider = _text(requested_provider).lower()
    if manager is not None:
        manager_model = _text(getattr(manager, "model", ""))
        default_provider = _text(
            getattr(getattr(manager, "provider", None), "_default", "")
        ) or "openai"
        if manager_model:
            mgr_provider, mgr_model = resolve_target_model(
                manager_model,
                default_provider=default_provider,
            )
            if strict_manager and (raw_provider or raw_model):
                req_provider, req_model = resolve_target_model(
                    raw_model or mgr_model,
                    provider=raw_provider or None,
                    default_provider=default_provider,
                )
                if req_provider != mgr_provider or req_model != mgr_model:
                    raise KdnaTaskBindingError(
                        "KDNA_TASK_PROTECTED_TARGET_MISMATCH",
                        "requested outbound target does not match the active manager model",
                        detail={
                            "authorized_provider": req_provider,
                            "authorized_model": req_model,
                            "expected_provider": mgr_provider,
                            "expected_model": mgr_model,
                        },
                    )
            if not raw_model and not raw_provider:
                return mgr_provider, mgr_model
            if strict_manager:
                return mgr_provider, mgr_model
        if raw_model:
            return resolve_target_model(
                raw_model,
                provider=raw_provider or None,
                default_provider=default_provider,
            )
        return raw_provider, ""
    if raw_model:
        return resolve_target_model(raw_model, provider=raw_provider or None)
    return raw_provider, ""


def preview_protected_task(
    *,
    selection: Any,
    library: KdnaLibrary,
    protection_service: KdnaProtectionService,
    manager: Any = None,
    target_provider: Optional[str] = None,
    target_model: Optional[str] = None,
    scope: Optional[str] = None,
) -> dict[str, Any]:
    """Return non-sensitive metadata for the single-task authorization modal.

    Never decrypts the container and never reads or returns secret material.
    """
    resolved_scope = _normalize_scope(scope)
    mode, spec = check_task_selection(selection)
    if mode != MODE_SELECTED or spec is None:
        raise KdnaTaskBindingError(
            "KDNA_TASK_SELECTION_INVALID",
            "selection must name an exact asset version and judgment ids",
        )
    found = library.entry(spec["asset_id"], spec["asset_version"])
    if not found.get("ok"):
        raise KdnaTaskBindingError(
            "KDNA_TASK_SELECTION_NOT_FOUND",
            "the selected asset version is not in the library",
        )
    entry = found.get("entry") or {}
    if not (entry.get("protected") or entry.get("requires_decryption")):
        raise KdnaTaskBindingError(
            "KDNA_TASK_PROTECTED_ASSET_NOT_PROTECTED",
            "the selected asset is not a protected personal judgment",
            detail={"asset_id": spec["asset_id"], "version": spec["asset_version"]},
        )
    if entry.get("state") != "enabled":
        raise KdnaTaskBindingError(
            "KDNA_TASK_SELECTION_DISABLED",
            "the selected protected asset is disabled; enable it before selecting",
        )
    asset_sha = _text(entry.get("asset_sha256") or entry.get("sha256")).lower()
    if not asset_sha.startswith("sha256:") or len(asset_sha) != 71:
        raise KdnaTaskBindingError(
            "KDNA_TASK_SELECTION_UNVERIFIED",
            "the protected library entry has no verifiable asset digest",
        )
    if resolved_scope == SCOPE_SESSION_TURN:
        resolved_provider, resolved_model = _resolve_session_turn_target(
            requested_provider=target_provider,
            requested_model=target_model,
        )
    else:
        resolved_provider, resolved_model = _resolve_manager_target(
            manager,
            requested_provider=target_provider,
            requested_model=target_model,
        )
    if not resolved_provider or not resolved_model:
        raise KdnaTaskBindingError(
            "KDNA_TASK_PROTECTED_TARGET_REQUIRED",
            "an active target provider and model must be configured before authorizing",
        )
    protection = entry.get("protection") if isinstance(entry.get("protection"), dict) else {}
    slots = [
        {
            "index": row.get("index"),
            "slot": row.get("slot"),
            "kdf_profile": row.get("kdf_profile"),
        }
        for row in (protection.get("slots") or [])
        if isinstance(row, dict)
    ]
    return {
        "ok": True,
        "scope": resolved_scope,
        "asset": {
            "asset_id": spec["asset_id"],
            "asset_version": spec["asset_version"],
            "asset_sha256": asset_sha,
            "title": entry.get("title") or "",
            "label": entry.get("label") or None,
            "state": entry.get("state") or "",
            "protected": True,
        },
        "selected_judgment_ids": list(spec["judgment_ids"]),
        "target_provider": resolved_provider,
        "target_model": resolved_model,
        "unlock": {
            "device_key_available": protection_service.device_key_available(entry),
            "has_recovery": bool(protection.get("has_recovery")),
            "recovery_slot_index": protection.get("recovery_slot_index"),
            "slots": slots,
        },
        "disclosure": {
            "plaintext_persisted": False,
            "scope": "single_task_only",
            "requires_explicit_acknowledgement": True,
        },
    }


def verify_protected_task_authorization(
    *,
    selection: Any,
    protected_authorization: Any,
    library: KdnaLibrary,
    protection_service: KdnaProtectionService,
    manager: Any = None,
    target_provider: Optional[str] = None,
    target_model: Optional[str] = None,
    scope: Optional[str] = None,
) -> dict[str, Any]:
    """Validate and dry-run one explicit single-task protected authorization.

    Decrypts purely in memory for verification, confirms compact projection and
    context bounds, discards the decrypted block immediately, and returns only
    the sanitized cryptographic receipt and hashes (never plaintext or secrets).
    """
    resolved_scope = _normalize_scope(scope)
    mode, spec = check_task_selection(selection)
    if mode != MODE_SELECTED or spec is None:
        raise KdnaTaskBindingError(
            "KDNA_TASK_SELECTION_INVALID",
            "selection must name an exact asset version and judgment ids",
        )
    if protected_authorization is None:
        raise KdnaTaskBindingError(
            "KDNA_TASK_PROTECTED_AUTHORIZATION_REQUIRED",
            "protected judgments require an explicit single-task authorization",
            detail={"asset_id": spec["asset_id"], "version": spec["asset_version"]},
        )
    if resolved_scope == SCOPE_SESSION_TURN:
        expected_provider, expected_model = _resolve_session_turn_target(
            requested_provider=target_provider,
            requested_model=target_model,
        )
    else:
        expected_provider, expected_model = _resolve_manager_target(
            manager,
            requested_provider=target_provider,
            requested_model=target_model,
            strict_manager=True,
        )
    if not expected_provider or not expected_model:
        raise KdnaTaskBindingError(
            "KDNA_TASK_PROTECTED_TARGET_REQUIRED",
            "an active target provider and model must be configured before authorizing",
        )
    binding, _prepared = prepare_selected_binding(
        spec,
        library,
        protected_authorization=protected_authorization,
        protection_service=protection_service,
        target_provider=expected_provider,
        target_model=expected_model,
    )
    return {
        "ok": True,
        "verified": True,
        "scope": resolved_scope,
        "protected_authorization": binding["protected_authorization"],
        "hashes": binding["hashes"],
        "read": {
            "channel": binding["read"].get("channel"),
            "status": binding["read"].get("status"),
            "snapshot_id": binding["read"].get("snapshot_id"),
            "body_judgment_ids": binding["read"].get("body_judgment_ids"),
        },
    }


def register_protected_task_routes(
    app,
    manager: Any,
    *,
    library: Optional[KdnaLibrary] = None,
    protection_service: Optional[KdnaProtectionService] = None,
    desktop_authenticated: Optional[Callable[[Request], bool]] = None,
) -> None:
    """Attach the single-task protected authorization endpoints to the FastAPI app."""
    cache: dict[str, Any] = {}
    lock = threading.Lock()

    def _library() -> KdnaLibrary:
        if library is not None:
            return library
        if manager is not None and hasattr(manager, "kdna_library"):
            return manager.kdna_library()
        with lock:
            inst = cache.get("library")
            if inst is None:
                inst = KdnaLibrary()
                cache["library"] = inst
            return inst

    def _protection() -> KdnaProtectionService:
        if protection_service is not None:
            return protection_service
        with lock:
            inst = cache.get("protection")
            if inst is None:
                inst = KdnaProtectionService(_library())
                cache["protection"] = inst
            return inst

    @app.post("/v1/tasks/protected-authorization/preview")
    def protected_task_preview(body: dict[str, Any]) -> JSONResponse:
        body = body or {}
        selection = body.get("selection")
        if selection is None and ("asset_id" in body or "asset_version" in body):
            selection = {
                "asset_id": body.get("asset_id"),
                "asset_version": body.get("asset_version"),
                "judgment_ids": body.get("judgment_ids"),
            }
        try:
            result = preview_protected_task(
                selection=selection,
                library=_library(),
                protection_service=_protection(),
                manager=manager,
                target_provider=body.get("target_provider"),
                target_model=body.get("target_model"),
                scope=body.get("scope"),
            )
            return JSONResponse(result, status_code=200)
        except KdnaTaskBindingError as exc:
            return JSONResponse(exc.as_dict(), status_code=400)

    @app.post("/v1/tasks/protected-authorization/verify")
    def protected_task_verify(body: dict[str, Any]) -> JSONResponse:
        body = body or {}
        try:
            result = verify_protected_task_authorization(
                selection=body.get("selection"),
                protected_authorization=body.get("protected_authorization"),
                library=_library(),
                protection_service=_protection(),
                manager=manager,
                target_provider=body.get("target_provider"),
                target_model=body.get("target_model"),
                scope=body.get("scope"),
            )
            return JSONResponse(result, status_code=200)
        except KdnaTaskBindingError as exc:
            return JSONResponse(exc.as_dict(), status_code=400)

    if desktop_authenticated is not None:
        _register_mobile_judgment_authorization(app, manager, desktop_authenticated)


def _register_mobile_judgment_authorization(app, manager: Any, authenticated: Callable[[Request], bool]) -> None:
    """Desktop sidecar only. Device bearer credentials never authorize this control surface."""
    base = MOBILE_JUDGMENT_AUTHORIZATION_ROUTE

    def respond(body: dict[str, Any], status: int = 200) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    def auth_required() -> JSONResponse:
        return respond({"ok": False, "code": "desktop_authorization_required",
                        "error": "An authenticated Work desktop session is required."}, 401)

    @app.post(base)
    async def authorize_mobile_task(request: Request) -> JSONResponse:
        if not authenticated(request):
            return auth_required()
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or set(body) - {
            "device_id", "text", "workspace", "selection", "protected_authorization",
        }:
            return respond({"ok": False, "code": "mobile_judgment_authorization_invalid",
                            "error": "Unsupported authorization field."}, 400)
        try:
            authorization = await manager.authorize_mobile_judgment(
                device_id=body.get("device_id"), text=body.get("text"), workspace=body.get("workspace"),
                selection=body.get("selection"), protected_authorization=body.get("protected_authorization"),
            )
        except KdnaTaskBindingError as exc:
            status = 409 if exc.code == "mobile_judgment_authorization_pending" else 400
            return respond(exc.as_dict(), status)
        return respond({"ok": True, "authorization": authorization})

    @app.get(base + "/pending")
    async def pending_mobile_task_authorizations(request: Request) -> JSONResponse:
        if not authenticated(request):
            return auth_required()
        return respond({"ok": True, "authorizations": manager.pending_mobile_judgment_authorizations()})

    @app.post(base + "/revoke-asset")
    async def revoke_asset_authorization(request: Request) -> JSONResponse:
        if not authenticated(request):
            return auth_required()
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or set(body) != {"device_id", "file_sha256"}:
            return respond({"ok": False, "code": "mobile_judgment_authorization_invalid"}, 400)
        try:
            result = await manager.revoke_mobile_asset_authorization(body["device_id"], body["file_sha256"])
        except KdnaTaskBindingError as exc:
            return respond(exc.as_dict(), 400)
        return respond(result)

    @app.delete(base + "/{permit_id}")
    async def cancel_mobile_task_authorization(request: Request, permit_id: str) -> JSONResponse:
        if not authenticated(request):
            return auth_required()
        return respond({"ok": True, "cancelled": manager.cancel_mobile_judgment_authorization(permit_id)})


__all__ = [
    "SCOPE_DESKTOP_TASK",
    "SCOPE_SESSION_TURN",
    "preview_protected_task",
    "register_protected_task_routes",
    "verify_protected_task_authorization",
]
