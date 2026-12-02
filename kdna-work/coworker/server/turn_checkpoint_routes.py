"""Modular HTTP routes for turn-level file checkpoints, diffs, and safe one-click rewind.

Designed to be mounted cleanly into ``coworker.server.app.create_app`` with one call:

    from .turn_checkpoint_routes import register_turn_checkpoint_routes
    register_turn_checkpoint_routes(app, manager)

Every mutation stays human-invoked (no model tool calls these routes) and never
exposes recovery-store internal payload paths.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ..turn_checkpoints import (
    MAX_TURN_CHECKPOINTS,
    checkpoint_diff,
    get_turn_checkpoint,
    list_turn_checkpoints,
    rewind_turn_files,
    session_changes,
)


def _status_for_failure(result: dict[str, Any]) -> int:
    reason = str(result.get("reason") or "")
    if reason == "unknown_checkpoint":
        return 404
    if reason in {"invalid_restore_mode", "invalid_scope"}:
        return 400
    return 409


def _extract_restore_mode(body: dict[str, Any] | None) -> str:
    if not isinstance(body, dict):
        return "files_only"
    raw = body.get("restore_mode")
    if raw is None:
        raw = body.get("restoreMode")
    if raw is None or str(raw).strip() == "":
        return "files_only"
    return str(raw).strip()


def register_turn_checkpoint_routes(app: FastAPI, manager) -> None:
    """Attach turn-checkpoint list, diff, session-changes, preview, and rewind routes."""

    def _guard_session_id(sid: str) -> JSONResponse | None:
        clean_sid = str(sid or "").strip()
        if not clean_sid:
            return None
        access = getattr(manager, "assistant_access", None)
        if access is not None:
            from ..assistant_access import request_lease
            from ..super_assistant import AssistantIdentityError

            lease = request_lease.get()
            try:
                access.check(clean_sid, lease)
            except AssistantIdentityError as exc:
                return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        runtime = getattr(manager, "assistant_project_runtime", None)
        if runtime is not None and runtime.protected_session(clean_sid):
            return JSONResponse(
                {"ok": False, "code": "assistant_project_session_read_only"},
                status_code=403,
            )
        return None

    def _is_session_visible(sid: str) -> bool:
        clean_sid = str(sid or "").strip()
        if not clean_sid:
            return True
        return _guard_session_id(clean_sid) is None

    def _guard_checkpoint_session(checkpoint_id: str) -> JSONResponse | None:
        checkpoint = get_turn_checkpoint(checkpoint_id, store=manager.recovery)
        if checkpoint is None:
            return None
        sid = str(checkpoint.get("session_id") or "").strip()
        if not sid:
            return None
        return _guard_session_id(sid)

    @app.get("/v1/recovery/turn-checkpoints")
    def recovery_list_turn_checkpoints(
        session_id: str = "", limit: int = MAX_TURN_CHECKPOINTS
    ) -> Any:
        clean_sid = str(session_id or "").strip()
        if clean_sid:
            denied = _guard_session_id(clean_sid)
            if denied is not None:
                return denied
            return list_turn_checkpoints(manager.recovery, session_id=clean_sid, limit=limit)
        return list_turn_checkpoints(
            manager.recovery,
            session_id="",
            limit=limit,
            session_allowed=_is_session_visible,
        )

    @app.get("/v1/sessions/{session_id}/turn-checkpoints")
    def session_list_turn_checkpoints(
        session_id: str, limit: int = MAX_TURN_CHECKPOINTS
    ) -> Any:
        clean_sid = str(session_id or "").strip()
        denied = _guard_session_id(clean_sid)
        if denied is not None:
            return denied
        return list_turn_checkpoints(manager.recovery, session_id=clean_sid, limit=limit)

    @app.get("/v1/recovery/turn-checkpoints/{checkpoint_id}/diff")
    def recovery_diff_turn_checkpoint(
        checkpoint_id: str, context_lines: int = 3
    ) -> Any:
        denied = _guard_checkpoint_session(checkpoint_id)
        if denied is not None:
            return denied
        bounded_context = max(0, min(int(context_lines), 20))
        result = checkpoint_diff(
            checkpoint_id,
            store=manager.recovery,
            context_lines=bounded_context,
        )
        if result.get("ok"):
            return result
        return JSONResponse(result, status_code=_status_for_failure(result))

    @app.get("/v1/sessions/{session_id}/changes")
    def session_workspace_changes(
        session_id: str, scope: str = "last_turn", context_lines: int = 3
    ) -> Any:
        clean_sid = str(session_id or "").strip()
        denied = _guard_session_id(clean_sid)
        if denied is not None:
            return denied
        bounded_context = max(0, min(int(context_lines), 20))
        result = session_changes(
            clean_sid,
            scope=scope,
            store=manager.recovery,
            context_lines=bounded_context,
        )
        if result.get("ok"):
            return result
        return JSONResponse(result, status_code=_status_for_failure(result))

    @app.post("/v1/recovery/turn-checkpoints/{checkpoint_id}/preview")
    def recovery_preview_turn_checkpoint(
        checkpoint_id: str, body: dict[str, Any] | None = None
    ) -> Any:
        denied = _guard_checkpoint_session(checkpoint_id)
        if denied is not None:
            return denied
        restore_mode = _extract_restore_mode(body)
        result = rewind_turn_files(
            checkpoint_id,
            dry_run=True,
            restore_mode=restore_mode,
            store=manager.recovery,
            manager=manager,
        )
        if result.get("ok"):
            return result
        return JSONResponse(result, status_code=_status_for_failure(result))

    @app.post("/v1/recovery/turn-checkpoints/{checkpoint_id}/rewind")
    def recovery_rewind_turn_checkpoint(
        checkpoint_id: str, body: dict[str, Any] | None = None
    ) -> Any:
        denied = _guard_checkpoint_session(checkpoint_id)
        if denied is not None:
            return denied
        payload = body or {}
        dry_run = bool(payload.get("dry_run", False))
        restore_mode = _extract_restore_mode(payload)
        result = rewind_turn_files(
            checkpoint_id,
            dry_run=dry_run,
            restore_mode=restore_mode,
            store=manager.recovery,
            manager=manager,
        )
        if result.get("ok"):
            if not dry_run and hasattr(manager, "notify_data_changed"):
                manager.notify_data_changed("recovery")
                conv = result.get("conversation_rewound")
                if isinstance(conv, dict) and conv.get("rewound"):
                    manager.notify_data_changed("sessions")
            return result
        return JSONResponse(result, status_code=_status_for_failure(result))
