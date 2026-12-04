"""FastAPI routes for Unified Bi-Temporal Memory & Conversation Distill-to-Note.

Routes:
* ``GET /v1/memory/items?category=&q=&include_superseded=``
* ``POST /v1/memory/items``
* ``PATCH /v1/memory/items/{item_id}``
* ``DELETE /v1/memory/items/{item_id}``
* ``PATCH /v1/memory/settings``
* ``POST /v1/conversations/{conversation_id}/distill-to-note``
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import Body, FastAPI, Query, Request
from fastapi.responses import JSONResponse

from ..memory.sleep_consolidation import distill_conversation_to_note


def _status_for_code(code: Optional[str]) -> int:
    if not code:
        return 400
    if code.endswith("_NOT_FOUND"):
        return 404
    if code == "MEMORY_DUPLICATE":
        return 409
    if code in {"MEMORY_RESTRICTED_CONTEXT", "DISTILL_PROTECTED_CONVERSATION"}:
        return 403
    return 400


def _guard_restricted(request: Request) -> Optional[JSONResponse]:
    if request.scope.get("assistant_guard") is not None:
        return JSONResponse(
            {
                "ok": False,
                "code": "MEMORY_RESTRICTED_CONTEXT",
                "error": "global memory mutations are not permitted in a restricted actor context",
            },
            status_code=403,
        )
    return None


def register_unified_memory_routes(app: FastAPI, manager: Any) -> None:
    """Mount ``/v1/memory/*`` bi-temporal routes and conversation distill-to-note."""

    def _store():
        return manager.bitemporal_memory()

    def _broadcast_memory(action: str) -> None:
        notifier = getattr(manager, "notify_memory_updated", None)
        if callable(notifier):
            try:
                active_count = len(_store().active_items())
            except Exception:  # noqa: BLE001
                active_count = 0
            notifier({"active_count": active_count, "action": action})

    @app.get("/v1/memory/items")
    def list_memory_items(
        category: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None),
        include_superseded: bool = Query(default=False),
    ) -> dict[str, Any]:
        return _store().list_items(
            category=category,
            q=q,
            include_superseded=bool(include_superseded),
        )

    @app.post("/v1/memory/items")
    def create_memory_item(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "MEMORY_INVALID", "error": "body must be an object"},
                status_code=400,
            )
        content = str(body.get("content") or "")
        category = str(body.get("category") or "fact")
        pinned = bool(body.get("pinned", False))
        user_verified = bool(body.get("user_verified", True))
        result = _store().add_item(
            content,
            category=category,
            pinned=pinned,
            user_verified=user_verified,
            source={"kind": "manual"},
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _broadcast_memory("add")
        return result

    @app.patch("/v1/memory/items/{item_id}")
    def update_memory_item(
        request: Request,
        item_id: str,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "MEMORY_INVALID", "error": "body must be an object"},
                status_code=400,
            )
        result = _store().update_item(
            item_id,
            content=body["content"] if "content" in body else None,
            category=body["category"] if "category" in body else None,
            pinned=body["pinned"] if "pinned" in body else None,
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _broadcast_memory("update")
        return result

    @app.delete("/v1/memory/items/{item_id}")
    def delete_memory_item(request: Request, item_id: str):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        result = _store().delete_item(item_id)
        if not result.get("ok"):
            return JSONResponse(result, status_code=_status_for_code(result.get("code")))
        _broadcast_memory("delete")
        return result

    @app.patch("/v1/memory/settings")
    def update_memory_settings(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        if not isinstance(body, dict) or not isinstance(body.get("auto_learning"), bool):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "MEMORY_SETTINGS_INVALID",
                    "error": "auto_learning must be a boolean",
                },
                status_code=400,
            )
        result = _store().set_auto_learning(body["auto_learning"])
        _broadcast_memory("settings")
        return result

    @app.post("/v1/conversations/{conversation_id}/distill-to-note")
    def distill_conversation_endpoint(
        request: Request,
        conversation_id: str,
        body: Optional[dict[str, Any]] = Body(default=None),
    ):
        blocked = _guard_restricted(request)
        if blocked is not None:
            return blocked
        sid = str(conversation_id or "").strip()
        if not sid:
            return JSONResponse(
                {"ok": False, "code": "CONVERSATION_NOT_FOUND", "error": "conversation_id is required"},
                status_code=404,
            )

        # Refuse protected project sessions or member conversations
        is_member_fn = getattr(manager, "_is_member_conversation", None)
        if callable(is_member_fn) and is_member_fn(sid):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "DISTILL_PROTECTED_CONVERSATION",
                    "error": "protected project conversations cannot be distilled into personal notes",
                },
                status_code=403,
            )
        runtime = getattr(manager, "assistant_project_runtime", None)
        if runtime is not None:
            prot_fn = getattr(runtime, "protected_session", None)
            if callable(prot_fn) and prot_fn(sid):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "DISTILL_PROTECTED_CONVERSATION",
                        "error": "protected project conversations cannot be distilled into personal notes",
                    },
                    status_code=403,
                )

        # Load live messages (in-memory engine if open, otherwise durable session_store)
        messages = None
        title = ""
        engine = getattr(manager, "_engines", {}).get(sid)
        if engine is not None and getattr(engine, "messages", None):
            messages = list(engine.messages)
        record = manager.session_store.load(sid)
        if record is not None:
            title = str(getattr(record, "title", "") or "")
            if messages is None:
                messages = list(getattr(record, "messages", None) or [])
        if not messages:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "CONVERSATION_NOT_FOUND",
                    "error": f"conversation {sid!r} not found or empty",
                },
                status_code=404,
            )

        llm_fn = getattr(manager, "lightweight_llm_complete", None)
        distilled = distill_conversation_to_note(
            messages,
            title=title,
            llm_complete=llm_fn if callable(llm_fn) else None,
        )
        if not distilled.get("ok"):
            return JSONResponse(distilled, status_code=_status_for_code(distilled.get("code")))

        payload = body if isinstance(body, dict) else {}
        domain_id = payload.get("domain_id")
        notes_store = manager.notes_store()
        created = notes_store.create_note(
            distilled["text"],
            domain_id=domain_id,
            kind="distilled",
            origin="distill",
            source_conversation_id=sid,
        )
        if not created.get("ok"):
            return JSONResponse(created, status_code=_status_for_code(created.get("code")))

        # Trigger Soul candidate extraction on the distilled note!
        soul_added = 0
        soul_fn = getattr(manager, "soul_service", None)
        if callable(soul_fn):
            try:
                ext = soul_fn().extract_candidates(
                    distilled["text"],
                    source_kind="note",
                    source_label=f"对话提炼：{title or sid[:8]}",
                    llm_complete=llm_fn if callable(llm_fn) else None,
                )
                soul_added = len(ext.get("added") or [])
            except Exception:  # noqa: BLE001
                soul_added = 0

        notify_notes = getattr(manager, "notify_notes_updated", None)
        if callable(notify_notes):
            notify_notes("distill")

        return {
            "ok": True,
            "note": created["note"],
            "structured": distilled.get("structured"),
            "used_llm": bool(distilled.get("used_llm")),
            "soul_candidates_added": soul_added,
        }
