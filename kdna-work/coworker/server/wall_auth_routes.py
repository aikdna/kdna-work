"""Modular native dual-region auth routes for the KDNA Work login wall.

Aligned with KDNA Reader's in-app registration, direct password login, IP region
discovery, domestic phone binding (HTTP 403 ``phone_binding_required``), and
Turnstile step-up fallback (HTTP 428 ``step_up_required``).

All routes are registered on the FastAPI app via ``register_wall_auth_routes``.
They enforce the standard sidecar ``X-Kdna-Work-Token`` authentication boundary
(like every other ``/v1/wall/*`` route) while ``account_wall.request_allowed()``
permits them through the login wall before sign-in.
Passwords, OTP codes, access/refresh tokens, and raw activation receipts are never
logged or echoed back to the caller.
"""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI
from fastapi.responses import JSONResponse

_NO_STORE_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}


def _json_result(result: dict[str, Any]) -> JSONResponse:
    status_code = int(result.get("status_code") or (200 if result.get("ok") else 400))
    payload = {k: v for k, v in result.items() if k != "status_code"}
    return JSONResponse(payload, status_code=status_code, headers=_NO_STORE_HEADERS)


def _require_body_dict(body: Any) -> dict[str, Any] | None:
    return body if isinstance(body, dict) else None


def _invalid_body_response() -> JSONResponse:
    return JSONResponse(
        {
            "ok": False,
            "code": "invalid_request",
            "message": "Request body must be a JSON object.",
        },
        status_code=400,
        headers=_NO_STORE_HEADERS,
    )


def _opt_in_flag(body: dict[str, Any]) -> bool:
    if "marketing_opt_in" in body:
        return bool(body.get("marketing_opt_in"))
    if "product_updates_opt_in" in body:
        return bool(body.get("product_updates_opt_in"))
    return False


def _cloud_signin_gate() -> JSONResponse | None:
    from .. import account_wall

    if not account_wall.auth_available():
        return JSONResponse(
            {
                "ok": False,
                "code": "auth_disabled",
                "message": "Account sign-in is disabled in this configuration.",
            },
            status_code=403,
            headers=_NO_STORE_HEADERS,
        )
    if not account_wall.cloud_signin_enabled():
        return JSONResponse(
            {
                "ok": False,
                "code": "cloud_signin_disabled",
                "message": "AIKDNA ID cloud sign-in is currently paused. Continue in local mode or enable KDNWORK_CLOUD_SIGNIN_ENABLED=1.",
            },
            status_code=503,
            headers=_NO_STORE_HEADERS,
        )
    return None


def _sync_assistant_access(manager: Any, result: dict[str, Any]) -> None:
    if not result.get("ok"):
        return
    status = result.get("status")
    if not isinstance(status, dict) or not status.get("signed_in"):
        return
    access = getattr(manager, "assistant_access", None)
    if access is not None:
        access.invalidate()
        access.refresh()


def register_wall_auth_routes(app: FastAPI, manager: Any) -> None:
    """Register the 8 Reader-parity native login/registration/region routes on ``app``."""

    @app.get("/v1/wall/resolve-region")
    def wall_resolve_region(lang: str = "zh", force: bool = False) -> JSONResponse:
        from .. import account_wall

        if not account_wall.auth_available() or not account_wall.cloud_signin_enabled():
            resolved = {
                "region": account_wall._fallback_region_from_local_signals(),
                "source": "fallback",
                "country": None,
            }
            return JSONResponse(resolved, status_code=200, headers=_NO_STORE_HEADERS)
        resolved = account_wall.resolve_auth_region(
            lang="en" if lang == "en" else "zh",
            force=bool(force),
        )
        return JSONResponse(resolved, status_code=200, headers=_NO_STORE_HEADERS)

    @app.post("/v1/wall/password-login")
    def wall_password_login(body: Any = Body(default={})) -> JSONResponse:
        from .. import account_wall

        blocked = _cloud_signin_gate()
        if blocked is not None:
            return blocked
        data = _require_body_dict(body)
        if data is None:
            return _invalid_body_response()
        identifier = data.get("identifier")
        if not identifier:
            identifier = data.get("email", "")
        result = account_wall.password_login(
            str(data.get("region") or ""),
            str(identifier or ""),
            str(data.get("password") or ""),
            lang="en" if data.get("lang") == "en" else "zh",
        )
        _sync_assistant_access(manager, result)
        return _json_result(result)

    @app.post("/v1/wall/register/precheck")
    def wall_register_precheck(body: Any = Body(default={})) -> JSONResponse:
        from .. import account_wall

        blocked = _cloud_signin_gate()
        if blocked is not None:
            return blocked
        data = _require_body_dict(body)
        if data is None:
            return _invalid_body_response()
        result = account_wall.register_precheck(
            str(data.get("region") or "domestic"),
            str(data.get("email") or ""),
            str(data.get("password") or ""),
            marketing_opt_in=_opt_in_flag(data),
        )
        return _json_result(result)

    @app.post("/v1/wall/register/phone-otp/send")
    def wall_register_phone_otp_send(body: Any = Body(default={})) -> JSONResponse:
        from .. import account_wall

        blocked = _cloud_signin_gate()
        if blocked is not None:
            return blocked
        data = _require_body_dict(body)
        if data is None:
            return _invalid_body_response()
        result = account_wall.register_phone_otp_send(
            str(data.get("region") or "domestic"),
            str(data.get("email") or ""),
            str(data.get("phone") or ""),
            lang="en" if data.get("lang") == "en" else "zh",
        )
        return _json_result(result)

    @app.post("/v1/wall/register/email-otp/send")
    def wall_register_email_otp_send(body: Any = Body(default={})) -> JSONResponse:
        from .. import account_wall

        blocked = _cloud_signin_gate()
        if blocked is not None:
            return blocked
        data = _require_body_dict(body)
        if data is None:
            return _invalid_body_response()
        result = account_wall.register_email_otp_send(
            str(data.get("region") or "overseas"),
            str(data.get("email") or ""),
            str(data.get("password") or ""),
            marketing_opt_in=_opt_in_flag(data),
            lang="en" if data.get("lang") == "en" else "zh",
        )
        return _json_result(result)

    @app.post("/v1/wall/register/complete")
    def wall_register_complete(body: Any = Body(default={})) -> JSONResponse:
        from .. import account_wall

        blocked = _cloud_signin_gate()
        if blocked is not None:
            return blocked
        data = _require_body_dict(body)
        if data is None:
            return _invalid_body_response()
        raw_phone = data.get("phone")
        result = account_wall.register_complete(
            str(data.get("region") or ""),
            str(data.get("email") or ""),
            str(data.get("password") or ""),
            str(data.get("code") or ""),
            phone=str(raw_phone) if raw_phone is not None else None,
            marketing_opt_in=_opt_in_flag(data),
            lang="en" if data.get("lang") == "en" else "zh",
        )
        _sync_assistant_access(manager, result)
        return _json_result(result)

    @app.post("/v1/wall/bind-phone/send")
    def wall_bind_phone_send(body: Any = Body(default={})) -> JSONResponse:
        from .. import account_wall

        blocked = _cloud_signin_gate()
        if blocked is not None:
            return blocked
        data = _require_body_dict(body)
        if data is None:
            return _invalid_body_response()
        email = data.get("email") or data.get("identifier") or ""
        result = account_wall.bind_phone_send(
            str(data.get("phone") or ""),
            email=str(email),
            password=str(data.get("password") or ""),
            challenge_token=str(data.get("challenge_token") or ""),
            region=str(data.get("region") or "domestic"),
            lang="en" if data.get("lang") == "en" else "zh",
        )
        return _json_result(result)

    @app.post("/v1/wall/bind-phone/complete")
    def wall_bind_phone_complete(body: Any = Body(default={})) -> JSONResponse:
        from .. import account_wall

        blocked = _cloud_signin_gate()
        if blocked is not None:
            return blocked
        data = _require_body_dict(body)
        if data is None:
            return _invalid_body_response()
        email = data.get("email") or data.get("identifier") or ""
        result = account_wall.bind_phone_complete(
            str(data.get("phone") or ""),
            str(data.get("code") or ""),
            email=str(email),
            password=str(data.get("password") or ""),
            challenge_token=str(data.get("challenge_token") or ""),
            region=str(data.get("region") or "domestic"),
            lang="en" if data.get("lang") == "en" else "zh",
        )
        _sync_assistant_access(manager, result)
        return _json_result(result)
