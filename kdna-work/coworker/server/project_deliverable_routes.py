"""Modular REST routes for deliverable version stacks, diffs, and version-bound decisions.

Mounted via a single call from ``create_app`` in ``coworker/server/app.py``:
    ``register_project_deliverable_routes(app, manager)``

Endpoints:
- ``GET  /v1/projects/{project_id}/deliverables``
- ``GET  /v1/projects/{project_id}/deliverables/{deliverable_id}/diff``
- ``GET  /v1/projects/{project_id}/deliverables/{deliverable_id}/revisions/{revision_id}/content``
- ``POST /v1/projects/{project_id}/deliverables/{deliverable_id}/decision``
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import Request
from fastapi.responses import JSONResponse


_ERROR_STATUS = {
    "project_deliverable_not_found": 404,
    "project_deliverable_revision_not_found": 404,
    "project_deliverable_decision_invalid": 400,
    "project_deliverable_feedback_required": 400,
    "project_deliverable_forbidden": 403,
    "project_deliverable_project_not_active": 409,
    "project_deliverable_version_mismatch": 409,
    "project_deliverable_rollback_same_version": 409,
    "project_deliverable_snapshot_changed": 409,
}


def register_project_deliverable_routes(app, manager) -> None:
    """Attach deliverable workbench routes to the FastAPI app (one call from create_app)."""

    def _service():
        return manager.project_service()

    def _error_response(exc: Exception, *, default_status: int = 409) -> JSONResponse:
        code = str(exc) or "project_deliverable_error"
        status = _ERROR_STATUS.get(code, default_status)
        if code.startswith("项目不存在"):
            status = 404
            code = "project_not_found"
        return JSONResponse({"ok": False, "code": code, "error": str(exc)}, status_code=status)

    def _assert_read_access(project_id: str) -> bool:
        from ..assistant_access import request_lease

        project = _service().store.get(project_id)
        if project.assistant_origin is None:
            return False
        lease = request_lease.get()
        if lease is not None:
            manager.assistant_project_runtime.owned_authority(lease.context, project_id)
            return True
        return False

    @app.get("/v1/projects/{project_id}/deliverables")
    def project_deliverables_list(
        project_id: str,
        include_diff: bool = True,
    ) -> JSONResponse:
        """Return deliverable version stacks with adjacent diffs, E1/E2 evidence, and noise folded."""
        from ..projects import ProjectError
        from ..super_assistant import AssistantIdentityError

        try:
            include_assistant = _assert_read_access(project_id)
            projection = _service().deliverable_stacks(
                project_id,
                include_diff=include_diff,
                include_assistant=include_assistant,
            )
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except ProjectError as exc:
            return _error_response(exc, default_status=404)
        return JSONResponse({"ok": True, **projection})

    @app.get("/v1/projects/{project_id}/deliverables/{deliverable_id}/diff")
    def project_deliverable_diff(
        project_id: str,
        deliverable_id: str,
        from_revision_id: Optional[str] = None,
        to_revision_id: Optional[str] = None,
        context_lines: int = 3,
    ) -> JSONResponse:
        """Compute unified line-level diff between two revisions of a deliverable."""
        from ..projects import ProjectError
        from ..super_assistant import AssistantIdentityError

        bounded_context = max(0, min(int(context_lines), 20))
        try:
            _assert_read_access(project_id)
            diff = _service().deliverable_diff(
                project_id,
                deliverable_id,
                from_revision_id=from_revision_id or None,
                to_revision_id=to_revision_id or None,
                context_lines=bounded_context,
            )
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except ProjectError as exc:
            return _error_response(exc, default_status=404)
        return JSONResponse({"ok": True, "diff": diff})

    @app.get("/v1/projects/{project_id}/deliverables/{deliverable_id}/revisions/{revision_id}/content")
    def project_deliverable_revision_content(
        project_id: str,
        deliverable_id: str,
        revision_id: str,
    ) -> JSONResponse:
        """Return verified snapshot text and SHA-256 of one specific revision."""
        from ..projects import ProjectError
        from ..super_assistant import AssistantIdentityError

        try:
            _assert_read_access(project_id)
            content = _service().read_deliverable_revision(project_id, deliverable_id, revision_id)
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except ProjectError as exc:
            return _error_response(exc, default_status=404)
        payload = {k: v for k, v in content.items() if k != "bytes"}
        return JSONResponse({"ok": True, "revision": payload})

    @app.post("/v1/projects/{project_id}/deliverables/{deliverable_id}/decision")
    def project_deliverable_decision(
        project_id: str,
        deliverable_id: str,
        body: dict[str, Any],
        request: Request,
    ) -> JSONResponse:
        """Persist a strictly version-bound owner decision (accept / return / rollback)."""
        from .. import account_wall
        from ..assistant_access import request_lease
        from ..projects import ProjectError
        from ..super_assistant import AssistantIdentityError

        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "code": "project_deliverable_decision_invalid"}, status_code=400)

        action = body.get("action")
        revision_id = body.get("revision_id")
        attempt_id = body.get("attempt_id") or body.get("attempt") or ""
        sha256 = body.get("sha256") or body.get("artifact_sha256") or ""
        feedback = body.get("feedback", "")

        access = getattr(manager, "assistant_access", None)

        def _authority():
            if not account_wall.wall_enabled():
                return None
            if access is not None:
                subject = access.refresh()
                if not subject:
                    raise AssistantIdentityError("authentication_required")
                if request.headers.get("x-assistant-context") and not access.live(request_lease.get()):
                    raise AssistantIdentityError("account_context_changed")
                return (subject, access.runtime_epoch)
            status = account_wall.status()
            if not status.get("signed_in"):
                raise AssistantIdentityError("authentication_required")
            return (status.get("user_id"), status.get("region"))

        try:
            protected_commit = None
            if manager._project_store_for_read().protected(project_id):
                authorize, protected_commit = manager.assistant_project_runtime.owner_delivery_authorization(
                    request_lease.get(), project_id
                )
            else:
                observed = _authority()

                def authorize():
                    if _authority() != observed:
                        raise AssistantIdentityError("account_context_changed")

            result = _service().decide_deliverable_revision(
                project_id,
                deliverable_id,
                action=action,
                revision_id=revision_id,
                attempt_id=attempt_id,
                sha256=sha256,
                feedback=feedback,
                authorize=authorize,
                protected_commit=protected_commit,
            )
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except ProjectError as exc:
            return _error_response(exc, default_status=409)
        except OSError:
            return JSONResponse({"ok": False, "code": "project_deliverable_unconfirmed"}, status_code=503)

        if not result.get("idempotent"):
            manager.notify_data_changed("projects")
        return JSONResponse({"ok": True, **result})
