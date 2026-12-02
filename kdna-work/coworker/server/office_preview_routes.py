"""Modular HTTP route for lightweight, zero-dependency `.docx`/`.pptx` preview.

Designed to be wired cleanly into ``coworker.server.app.create_app`` with one call:

    from .office_preview_routes import register_office_preview_routes
    register_office_preview_routes(app, manager)

Security invariants:
- Protected session isolation via ``assistant_access.check(session_id, lease)`` runs
  BEFORE any filesystem inspection.
- Workspace boundary validation rejects path traversal and symlink escapes.
- Historical / reply / protected-project snapshots read verified bytes via
  ``manager.checked_artifact_snapshot`` instead of mutable workspace files.
- All responses carry ``Cache-Control: private, no-store`` and
  ``X-Content-Type-Options: nosniff``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..office_preview import (
    OfficePreviewError,
    extract_office_preview,
    extract_office_preview_bytes,
)

_PRIVATE_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}


def _resolve_lease(request: Request, access: Any) -> Any:
    """Resolve the active assistant lease from request context or header."""
    from ..assistant_access import request_lease
    from ..super_assistant import AssistantIdentityError

    lease = request_lease.get()
    if lease is not None:
        return lease
    ctx = (request.headers.get("X-Assistant-Context") or "").strip()
    if not ctx:
        return None
    try:
        return access.authenticate(ctx)
    except AssistantIdentityError:
        return None


def _error_response(code: str, message: str, *, status_code: int) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "code": code, "error": message},
        status_code=status_code,
        headers=_PRIVATE_HEADERS,
    )


def register_office_preview_routes(app: FastAPI, manager) -> None:
    """Attach `GET /v1/files/office-preview` to `app`."""

    @app.get("/v1/files/office-preview")
    def get_office_preview(
        request: Request,
        path: str = "",
        session_id: str = "",
        history: bool = False,
        reply_id: str | None = None,
    ) -> JSONResponse:
        sid = (session_id or "").strip()
        raw_path = (path or "").strip()

        # 1. Enforce protected session isolation BEFORE touching the filesystem.
        access = getattr(manager, "assistant_access", None)
        lease = None
        lease_token = None
        try:
            if sid and access is not None:
                from ..assistant_access import request_lease
                from ..super_assistant import AssistantIdentityError

                existing_lease = request_lease.get()
                lease = _resolve_lease(request, access)
                if existing_lease is None and lease is not None:
                    lease_token = request_lease.set(lease)
                try:
                    access.check(sid, lease)
                except AssistantIdentityError as exc:
                    return _error_response(str(exc), str(exc), status_code=403)

            if not raw_path:
                return _error_response(
                    "invalid_path", "path query parameter is required.", status_code=400
                )

            # 2. Historical, reply, or verified project delivery snapshots must read checked bytes.
            if sid and hasattr(manager, "checked_artifact_snapshot"):
                checked = manager.checked_artifact_snapshot(
                    sid, raw_path, history=history, reply_id=reply_id
                )
                if checked is not None:
                    if not checked.get("ok"):
                        code = str(checked.get("code") or "snapshot_unavailable")
                        err = str(checked.get("error") or code)
                        return _error_response(code, err, status_code=404)
                    target = Path(checked["target"])
                    raw_bytes = checked["bytes"]
                    try:
                        payload = extract_office_preview_bytes(raw_bytes, filename=target.name)
                    except OfficePreviewError as exc:
                        return JSONResponse(
                            exc.to_payload(),
                            status_code=exc.status_code,
                            headers=_PRIVATE_HEADERS,
                        )
                    if history or checked.get("historical"):
                        payload["historical"] = True
                    if access is not None:
                        from ..super_assistant import AssistantIdentityError

                        try:
                            access.check(sid, lease)
                        except AssistantIdentityError as exc:
                            return _error_response(str(exc), str(exc), status_code=403)
                    return JSONResponse(payload, status_code=200, headers=_PRIVATE_HEADERS)

            # 3. Resolve session workspace roots (or default workspace when no session_id is supplied).
            base_root: Path | None = None
            allowed_roots: list[Path] = []
            if sid:
                record = manager._artifact_session_record(sid)
                if record is None:
                    return _error_response("unknown_session", "Unknown session.", status_code=404)
                workspace = getattr(record, "workspace", "") or ""
                if not workspace:
                    return _error_response(
                        "workspace_unavailable",
                        "No workspace is bound to this session.",
                        status_code=400,
                    )
                base_root = Path(workspace).expanduser().resolve(strict=False)
                allowed_roots = list(manager._artifact_roots(sid, record))
                if base_root not in allowed_roots:
                    allowed_roots.insert(0, base_root)
            else:
                workspace = (
                    getattr(manager, "current_workspace", None)
                    or getattr(manager, "default_workspace", None)
                    or ""
                )
                if not workspace:
                    return _error_response(
                        "session_id_required",
                        "session_id is required when no active workspace is set.",
                        status_code=400,
                    )
                base_root = Path(workspace).expanduser().resolve(strict=False)
                allowed_roots = [base_root]

            # 4. Validate workspace boundary + extract structured preview safely.
            try:
                payload = extract_office_preview(
                    raw_path,
                    allowed_roots,
                    base_root=base_root,
                )
            except OfficePreviewError as exc:
                return JSONResponse(
                    exc.to_payload(),
                    status_code=exc.status_code,
                    headers=_PRIVATE_HEADERS,
                )

            if sid and access is not None:
                from ..super_assistant import AssistantIdentityError

                try:
                    access.check(sid, lease)
                except AssistantIdentityError as exc:
                    return _error_response(str(exc), str(exc), status_code=403)

            return JSONResponse(payload, status_code=200, headers=_PRIVATE_HEADERS)
        finally:
            if lease_token is not None:
                from ..assistant_access import request_lease

                request_lease.reset(lease_token)
