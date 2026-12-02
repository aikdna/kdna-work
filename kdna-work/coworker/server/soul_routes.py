"""FastAPI routes for Soul KDNA Cognitive Mirror (``/v1/soul/*``).

All routes inherit the sidecar API token middleware. Strictly Cognitive Mirror:
ZERO manual topic/judgment creation endpoints; confirmed judgments enter ONLY
via explicit 1-tap candidate confirmation.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import Body, FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response


def _http_status(code: Optional[str]) -> int:
    if not code:
        return 400
    if code.endswith("_NOT_FOUND"):
        return 404
    if code in {
        "SOUL_OS_AUTH_REQUIRED",
        "SOUL_OS_AUTH_INVALID",
        "SOUL_OS_AUTH_EXPIRED",
        "SOUL_OS_AUTH_REPLAYED",
        "SOUL_OS_AUTH_UNVERIFIABLE",
    }:
        return 403
    if code in {"SOUL_UNAVAILABLE", "SOUL_FILE_UNAVAILABLE"}:
        return 503
    return 400


def _guard_restricted(request: Request) -> Optional[JSONResponse]:
    if request.scope.get("assistant_guard") is not None:
        return JSONResponse(
            {
                "ok": False,
                "code": "SOUL_RESTRICTED_CONTEXT",
                "error": "Soul KDNA mutations are not permitted in a restricted actor context",
            },
            status_code=403,
        )
    return None


def register_soul_routes(app: FastAPI, manager: Any) -> None:
    """Mount ``/v1/soul/*`` endpoints onto ``app``."""

    def _service():
        return manager.soul_service()

    def _broadcast_soul(status_doc: dict[str, Any], *, added_count: int = 0) -> None:
        notifier = getattr(manager, "notify_soul_candidates_updated", None)
        if callable(notifier):
            notifier(
                {
                    "pending_count": int(status_doc.get("pending_candidate_count") or 0),
                    "count": int(status_doc.get("pending_candidate_count") or 0),
                    "added_count": int(added_count),
                    "version": status_doc.get("version") or "1.0.0",
                }
            )

    @app.get("/v1/soul/status")
    def soul_status() -> dict[str, Any]:
        svc = _service()
        # Account-free auto-bootstrap (RL-05): if an LLM is already configured, lazily initialize Genesis
        if not svc.is_initialized():
            has_llm = getattr(manager, "has_configured_llm", None)
            if callable(has_llm):
                try:
                    if has_llm():
                        svc.bootstrap(compile_immediately=True)
                except Exception:  # noqa: BLE001
                    pass
        return svc.status()

    @app.post("/v1/soul/bootstrap")
    def soul_bootstrap(
        request: Request,
        body: Optional[dict[str, Any]] = Body(default=None),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        payload = body if isinstance(body, dict) else {}
        language = str(payload.get("language") or "zh")
        cold_start_answers = payload.get("cold_start_answers")
        if cold_start_answers is not None and not isinstance(cold_start_answers, list):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "SOUL_BOOTSTRAP_INVALID",
                    "error": "cold_start_answers must be a list",
                },
                status_code=400,
            )
        result = _service().bootstrap(
            language=language,
            cold_start_answers=cold_start_answers,
            compile_immediately=True,
        )
        if result.get("probe_candidates_added"):
            _broadcast_soul(result, added_count=int(result["probe_candidates_added"]))
        return result

    @app.post("/v1/soul/candidates/{candidate_id}/confirm")
    def soul_confirm_candidate(request: Request, candidate_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().confirm_candidate(candidate_id)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.post("/v1/soul/candidates/{candidate_id}/ignore")
    def soul_ignore_candidate(request: Request, candidate_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().ignore_candidate(candidate_id)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.delete("/v1/soul/topics/{topic_id}")
    def soul_delete_topic(request: Request, topic_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().delete_topic(topic_id)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.delete("/v1/soul/judgments/{judgment_id}")
    def soul_delete_judgment(request: Request, judgment_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().delete_judgment(judgment_id)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.patch("/v1/soul/settings")
    def soul_update_settings(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict) or not isinstance(body.get("auto_extract"), bool):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "SOUL_SETTINGS_INVALID",
                    "error": "auto_extract must be a boolean",
                },
                status_code=400,
            )
        result = _service().update_settings(auto_extract=body["auto_extract"])
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.post("/v1/soul/fork-export")
    def soul_fork_export(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "SOUL_FORK_INVALID", "error": "request body must be an object"},
                status_code=400,
            )
        confirmed_risk = body.get("confirmed_risk", True)
        if not isinstance(confirmed_risk, bool):
            confirmed_risk = False
        result = _service().fork_export(
            export_passphrase=str(body.get("export_passphrase") or ""),
            os_auth_receipt=body.get("os_auth_receipt"),
            local_passphrase=body.get("local_passphrase"),
            confirmed_risk=confirmed_risk,
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.get("/v1/soul/raw-read")
    def soul_raw_read(
        request: Request,
        format: str = Query(default="json"),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().read_raw_kdna_bytes()
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        if str(format or "").lower() == "binary":
            return Response(
                content=result["raw_bytes"],
                media_type="application/octet-stream",
                headers={
                    "Content-Disposition": 'inline; filename="soul.kdna"',
                    "X-KDNA-Asset-Id": str(result.get("asset_id") or ""),
                    "X-KDNA-Version": str(result.get("version") or ""),
                    "X-KDNA-Sha256": str(result.get("sha256") or ""),
                },
            )
        return {
            "ok": True,
            "bytes_b64": result["bytes_b64"],
            "filename": result["filename"],
            "sha256": result["sha256"],
            "asset_id": result["asset_id"],
            "version": result["version"],
        }
