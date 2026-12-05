"""FastAPI routes for Soul KDNA Cognitive Mirror (``/v1/soul/*``).

All routes inherit the sidecar API token middleware. Strictly Cognitive Mirror:
ZERO manual topic/judgment creation endpoints; confirmed judgments enter ONLY
via explicit user confirmation or explicitly authorized import/restore.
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
    if code == "SOUL_LOCKED":
        return 423
    if code in {"SOUL_KEY_BUSY", "SOUL_LEGACY_KEY_AVAILABLE"}:
        return 409
    if code in {"SOUL_UNAVAILABLE", "SOUL_FILE_UNAVAILABLE", "SOUL_KEY_UNAVAILABLE", "SOUL_KEY_TIMEOUT"}:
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

    def _llm_fn():
        has_llm = getattr(manager, "has_configured_llm", None)
        complete_fn = getattr(manager, "lightweight_llm_complete", None)
        if callable(has_llm) and callable(complete_fn):
            try:
                if has_llm():
                    return complete_fn
            except Exception:  # noqa: BLE001
                return None
        return None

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
        return _service().status()

    @app.post("/v1/soul/unlock")
    def soul_unlock(request: Request, body: Any = Body(default=None)):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if body is not None and not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "SOUL_UNLOCK_INVALID", "error": "request body must be an object"},
                status_code=400,
            )
        legacy_key = body.get("legacy_key", False) if body is not None else False
        if not isinstance(legacy_key, bool):
            return JSONResponse(
                {"ok": False, "code": "SOUL_UNLOCK_INVALID", "error": "legacy_key must be a boolean"},
                status_code=400,
            )
        svc = _service()
        result = svc.unlock(legacy_key=True) if legacy_key else svc.unlock()
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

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
        terminal_label = payload.get("terminal_label")
        result = _service().bootstrap(
            language=language,
            cold_start_answers=cold_start_answers,
            compile_immediately=True,
            terminal_label=str(terminal_label) if isinstance(terminal_label, str) else None,
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        if result.get("probe_candidates_added"):
            _broadcast_soul(result, added_count=int(result["probe_candidates_added"]))
        return result

    @app.post("/v1/soul/candidates/{candidate_id}/confirm")
    def soul_confirm_candidate(
        request: Request,
        candidate_id: str,
        body: Optional[dict[str, Any]] = Body(default=None),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        payload = body if isinstance(body, dict) else {}
        edited_conclusion = payload.get("edited_conclusion")
        edited_boundaries = payload.get("edited_boundaries")
        selected_suggested = payload.get("selected_suggested_boundaries")
        target_topic_id = payload.get("target_topic_id")
        edited_question = payload.get("edited_question")
        edited_applies_when = payload.get("edited_applies_when")
        edited_rationale = payload.get("edited_rationale")

        if edited_boundaries is not None and not isinstance(edited_boundaries, (list, str)):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "SOUL_CONFIRM_INVALID",
                    "error": "edited_boundaries must be a list of strings or a string",
                },
                status_code=400,
            )
        if selected_suggested is not None and not isinstance(selected_suggested, list):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "SOUL_CONFIRM_INVALID",
                    "error": "selected_suggested_boundaries must be a list of strings",
                },
                status_code=400,
            )

        result = _service().confirm_candidate(
            candidate_id,
            edited_conclusion=str(edited_conclusion) if isinstance(edited_conclusion, str) else None,
            edited_boundaries=edited_boundaries,
            selected_suggested_boundaries=selected_suggested,
            target_topic_id=str(target_topic_id) if isinstance(target_topic_id, str) else None,
            edited_question=str(edited_question) if isinstance(edited_question, str) else None,
            edited_applies_when=str(edited_applies_when) if isinstance(edited_applies_when, str) else None,
            edited_rationale=str(edited_rationale) if isinstance(edited_rationale, str) else None,
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.post("/v1/soul/candidates/{candidate_id}/snooze")
    def soul_snooze_candidate(request: Request, candidate_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().snooze_candidate(candidate_id)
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

    @app.post("/v1/soul/candidates/{candidate_id}/undo")
    def soul_undo_candidate(request: Request, candidate_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().undo_candidate(candidate_id)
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
        if not isinstance(body, dict):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "SOUL_SETTINGS_INVALID",
                    "error": "request body must be an object",
                },
                status_code=400,
            )

        kwargs: dict[str, Any] = {}
        for bool_field in ("enabled", "auto_extract", "muted"):
            if bool_field in body and body[bool_field] is not None:
                if not isinstance(body[bool_field], bool):
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "SOUL_SETTINGS_INVALID",
                            "error": f"{bool_field} must be a boolean",
                        },
                        status_code=400,
                    )
                kwargs[bool_field] = body[bool_field]

        if "terminal_label" in body and body["terminal_label"] is not None:
            if not isinstance(body["terminal_label"], str):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "SOUL_SETTINGS_INVALID",
                        "error": "terminal_label must be a string",
                    },
                    status_code=400,
                )
            kwargs["terminal_label"] = body["terminal_label"]

        if not kwargs:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "SOUL_SETTINGS_INVALID",
                    "error": "at least one setting (enabled, auto_extract, muted, terminal_label) is required",
                },
                status_code=400,
            )

        result = _service().update_settings(**kwargs)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    # -- 3 Growth Sources ---------------------------------------------------

    @app.post("/v1/soul/grow/corpus")
    def soul_grow_corpus(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "SOUL_CORPUS_INVALID", "error": "request body must be an object"},
                status_code=400,
            )
        extract_first = body.get("extract_first", True)
        if not isinstance(extract_first, bool):
            extract_first = True
        result = _service().create_corpus_job(
            source_type=str(body.get("source_type") or ""),
            title=str(body.get("title") or ""),
            filename=str(body.get("filename") or ""),
            content_b64=str(body.get("content_b64") or ""),
            text=str(body.get("text") or ""),
            url=str(body.get("url") or ""),
            extract_first=extract_first,
            llm_complete=_llm_fn(),
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.post("/v1/soul/grow/corpus/{job_id}/next-chunk")
    def soul_grow_corpus_next_chunk(request: Request, job_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().extract_next_corpus_chunk(job_id, llm_complete=_llm_fn())
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.delete("/v1/soul/grow/corpus/{job_id}")
    def soul_delete_corpus_job(request: Request, job_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _service().delete_corpus_job(job_id)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.post("/v1/soul/grow/mine-notes")
    def soul_grow_mine_notes(request: Request):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        notes: list[dict[str, Any]] = []
        notes_store_fn = getattr(manager, "notes_store", None)
        if callable(notes_store_fn):
            try:
                listed = notes_store_fn().list_notes(include_withdrawn=False)
                if isinstance(listed, dict) and isinstance(listed.get("notes"), list):
                    notes = listed["notes"]
            except Exception:  # noqa: BLE001
                notes = []
        result = _service().mine_notes(notes, llm_complete=_llm_fn())
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.post("/v1/soul/grow/mine-conversations")
    def soul_grow_mine_conversations(request: Request):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        collector = getattr(manager, "collect_recent_soul_conversation_turns", None)
        turns = collector() if callable(collector) else []
        result = _service().mine_conversations(turns, llm_complete=_llm_fn())
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    # -- Explicit Authorized Cross-Device Import / Semantic Diff Merge ------

    @app.post("/v1/soul/import/preview")
    def soul_import_preview(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "SOUL_IMPORT_INVALID", "error": "request body must be an object"},
                status_code=400,
            )
        passphrase = body.get("passphrase")
        result = _service().preview_import(
            content_b64=str(body.get("content_b64") or ""),
            passphrase=str(passphrase) if isinstance(passphrase, str) else None,
            filename=str(body.get("filename") or ""),
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    @app.post("/v1/soul/import/apply")
    def soul_import_apply(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "SOUL_IMPORT_INVALID", "error": "request body must be an object"},
                status_code=400,
            )
        decisions = body.get("decisions")
        if not isinstance(decisions, list):
            return JSONResponse(
                {"ok": False, "code": "SOUL_IMPORT_INVALID", "error": "decisions must be a list"},
                status_code=400,
            )
        initialize_if_missing = body.get("initialize_if_missing", False)
        if not isinstance(initialize_if_missing, bool):
            return JSONResponse(
                {"ok": False, "code": "SOUL_IMPORT_INVALID", "error": "initialize_if_missing must be a boolean"},
                status_code=400,
            )
        result = _service().apply_import(
            preview_id=str(body.get("preview_id") or ""),
            mode=str(body.get("mode") or ""),
            decisions=decisions,
            initialize_if_missing=initialize_if_missing,
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_http_status(result.get("code")))
        return result

    # -- Fork Export & Embedded Reader Raw Read -----------------------------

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
