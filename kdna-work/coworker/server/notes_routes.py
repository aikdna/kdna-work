"""FastAPI routes for Fragmented Notes & Bounded ``NotesOrganizeAgent`` (``/v1/notes/*``).

Routes:
* ``GET /v1/notes`` (`?domain_id=&q=&unfiled_only=`)
* ``POST /v1/notes`` (triggers async/background Soul candidate extraction when `>= 12` chars)
* ``PATCH /v1/notes/{note_id}`` (mutates `text` / `domain_id` / `kind` ONLY — preserves `original_text`)
* ``DELETE /v1/notes/{note_id}``
* ``GET /v1/notes/domains``
* ``POST /v1/notes/domains``
* ``PATCH /v1/notes/domains/{domain_id}``
* ``DELETE /v1/notes/domains/{domain_id}``
* ``POST /v1/notes/organize/preview``
* ``POST /v1/notes/organize/apply``
* ``POST /v1/notes/organize/undo``
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import Body, FastAPI, Query, Request
from fastapi.responses import JSONResponse

from ..notes_organize_agent import NotesOrganizeAgent


def _status_for_code(code: Optional[str]) -> int:
    if not code:
        return 400
    if code.endswith("_NOT_FOUND"):
        return 404
    if code in {"NOTE_DOMAIN_DUPLICATE", "NOTES_UNDO_ALREADY_APPLIED"}:
        return 409
    if code == "NOTES_RESTRICTED_CONTEXT":
        return 403
    return 400


def _guard_restricted(request: Request) -> Optional[JSONResponse]:
    if request.scope.get("assistant_guard") is not None:
        return JSONResponse(
            {
                "ok": False,
                "code": "NOTES_RESTRICTED_CONTEXT",
                "error": "personal notes mutations are not permitted in a restricted actor context",
            },
            status_code=403,
        )
    return None


def register_notes_routes(app: FastAPI, manager: Any) -> None:
    """Mount ``/v1/notes/*`` endpoints onto ``app``."""

    def _store():
        return manager.notes_store()

    def _notify(action: str) -> None:
        fn = getattr(manager, "notify_notes_updated", None)
        if callable(fn):
            fn(action)

    # IMPORTANT: static `/v1/notes/domains` & `/v1/notes/organize/*` routes are registered
    # BEFORE parameterized `/v1/notes/{note_id}` so FastAPI never shadows them!

    @app.get("/v1/notes/domains")
    def list_note_domains() -> dict[str, Any]:
        return {"ok": True, "domains": _store().list_domains()}

    @app.post("/v1/notes/domains")
    def create_note_domain(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "NOTE_DOMAIN_INVALID", "error": "body must be an object"},
                status_code=400,
            )
        result = _store().create_domain(
            str(body.get("name") or ""),
            aligned_asset_id=body.get("aligned_asset_id"),
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _notify("create_domain")
        return result

    @app.patch("/v1/notes/domains/{domain_id}")
    def update_note_domain(
        request: Request,
        domain_id: str,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "NOTE_DOMAIN_INVALID", "error": "body must be an object"},
                status_code=400,
            )
        result = _store().update_domain(
            domain_id,
            name=body["name"] if "name" in body else None,
            aligned_asset_id=body["aligned_asset_id"] if "aligned_asset_id" in body else ...,
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _notify("update_domain")
        return result

    @app.delete("/v1/notes/domains/{domain_id}")
    def delete_note_domain(request: Request, domain_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _store().delete_domain(domain_id)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _notify("delete_domain")
        return result

    @app.post("/v1/notes/organize/preview")
    def notes_organize_preview(
        request: Request,
        body: Optional[dict[str, Any]] = Body(default=None),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        payload = body if isinstance(body, dict) else {}
        note_ids = payload.get("note_ids")
        if note_ids is not None and not isinstance(note_ids, list):
            return JSONResponse(
                {"ok": False, "code": "NOTES_ORGANIZE_INVALID", "error": "note_ids must be a list"},
                status_code=400,
            )
        lib = manager.kdna_library() if callable(getattr(manager, "kdna_library", None)) else None
        soul = manager.soul_service() if callable(getattr(manager, "soul_service", None)) else None
        llm_fn = getattr(manager, "lightweight_llm_complete", None)
        agent = NotesOrganizeAgent(
            _store(),
            library=lib,
            soul_service=soul,
            llm_complete=llm_fn if callable(llm_fn) else None,
        )
        return agent.preview(note_ids=note_ids)

    @app.post("/v1/notes/organize/apply")
    def notes_organize_apply(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "NOTES_ORGANIZE_INVALID", "error": "body must be an object"},
                status_code=400,
            )
        existing_assignments = body.get("existing_assignments") or []
        new_domains = body.get("new_domains") or []
        if not isinstance(existing_assignments, list) or not isinstance(new_domains, list):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "NOTES_ORGANIZE_INVALID",
                    "error": "existing_assignments and new_domains must be lists",
                },
                status_code=400,
            )
        result = _store().apply_organization_batch(
            existing_assignments=existing_assignments,
            new_domains=new_domains,
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _notify("organize")
        return result

    @app.post("/v1/notes/organize/undo")
    def notes_organize_undo(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict) or not str(body.get("receipt_id") or "").strip():
            return JSONResponse(
                {"ok": False, "code": "NOTES_UNDO_INVALID", "error": "receipt_id is required"},
                status_code=400,
            )
        result = _store().undo_organization(str(body["receipt_id"]))
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _notify("undo")
        return result

    # -- Notes CRUD ---------------------------------------------------------

    @app.get("/v1/notes")
    def list_notes(
        domain_id: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None),
        unfiled_only: bool = Query(default=False),
    ) -> dict[str, Any]:
        return _store().list_notes(
            domain_id=domain_id,
            q=q,
            unfiled_only=bool(unfiled_only),
        )

    @app.post("/v1/notes")
    def create_note(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "NOTE_INVALID", "error": "body must be an object"},
                status_code=400,
            )
        text = str(body.get("text") or "")
        result = _store().create_note(
            text,
            domain_id=body.get("domain_id"),
            kind=str(body.get("kind") or "fragment"),
            origin=str(body.get("origin") or "notes_view"),
            protected=bool(body.get("protected", False)),
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))

        # Trigger Soul candidate extraction on non-protected notes >= 12 chars
        soul_added = 0
        note = result["note"]
        if not note.get("protected") and len(note["text"].strip()) >= 12:
            schedule_fn = getattr(manager, "extract_soul_from_note", None)
            if callable(schedule_fn):
                try:
                    soul_added = int(schedule_fn(note) or 0)
                except Exception:  # noqa: BLE001
                    soul_added = 0

        _notify("create")
        return {
            "ok": True,
            "note": note,
            "soul_candidates_added": soul_added,
        }

    @app.patch("/v1/notes/{note_id}")
    def update_note(
        request: Request,
        note_id: str,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "NOTE_INVALID", "error": "body must be an object"},
                status_code=400,
            )
        result = _store().update_note(
            note_id,
            text=body["text"] if "text" in body else None,
            domain_id=body["domain_id"] if "domain_id" in body else ...,
            kind=body["kind"] if "kind" in body else None,
            withdraw=body["withdraw"] if "withdraw" in body else None,
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _notify("update")
        return result

    @app.delete("/v1/notes/{note_id}")
    def delete_note(request: Request, note_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _store().delete_note(note_id)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _notify("delete")
        return result
