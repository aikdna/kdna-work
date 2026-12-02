"""Modular HTTP routes for task-level Git worktree isolation, diffs, and read-only merge previews.

Mounted cleanly via one call from ``coworker.server.app.create_app``:

    from .project_worktree_routes import register_project_worktree_routes
    register_project_worktree_routes(app, manager)

Endpoints:
- ``GET    /v1/projects/{project_id}/worktrees``
- ``POST   /v1/projects/{project_id}/tasks/{task_id}/worktree``
- ``GET    /v1/projects/{project_id}/tasks/{task_id}/worktree/diff``
- ``POST   /v1/projects/{project_id}/tasks/{task_id}/worktree/merge-preview``
- ``POST   /v1/projects/{project_id}/tasks/{task_id}/worktree/fork``
- ``POST   /v1/projects/{project_id}/tasks/{task_id}/worktree/rollback``
- ``DELETE /v1/projects/{project_id}/tasks/{task_id}/worktree``
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..projects.worktree import sanitize_worktree_error


def _classify_worktree_error(exc: Exception) -> tuple[int, str]:
    msg = str(exc) or "worktree_error"
    if msg.startswith("项目不存在") or "project_missing" in msg:
        return 404, "project_not_found"
    if "没有这件任务" in msg:
        return 404, "task_not_found"
    if "没有隔离区" in msg or "已移除或不存在" in msg or "已移除或目录不存在" in msg:
        return 404, "worktree_not_found"
    if "未提交的改动，拒删" in msg:
        return 409, "worktree_dirty"
    if "不是 git 仓" in msg:
        return 409, "worktree_not_git_repo"
    if "已经有隔离区" in msg:
        return 409, "worktree_already_exists"
    if "没有改动，分叉无意义" in msg:
        return 409, "worktree_no_changes"
    if "不合法" in msg or "不允许覆盖" in msg:
        return 400, "worktree_invalid_request"
    return 409, "worktree_error"


def _error_response(exc: Exception, *roots: str | Path) -> JSONResponse:
    status, code = _classify_worktree_error(exc)
    clean_error = sanitize_worktree_error(str(exc), *roots)
    return JSONResponse({"ok": False, "code": code, "error": clean_error}, status_code=status)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def register_project_worktree_routes(app: FastAPI, manager) -> None:
    """Attach task-level worktree routes to ``app`` with project read/write auth guards."""

    def _service():
        return manager.project_service()

    def _read_store():
        getter = getattr(manager, "_project_store_for_read", None)
        if callable(getter):
            return getter()
        return _service().store

    def _assert_read_access(project_id: str) -> None:
        from ..assistant_access import request_lease
        from ..super_assistant import AssistantIdentityError

        store = _read_store()
        if getattr(store, "protected", None) and store.protected(project_id):
            lease = request_lease.get()
            if lease is None:
                raise AssistantIdentityError("assistant_project_unavailable")
            manager.assistant_project_runtime.owned_authority(lease.context, project_id)
            return
        project = _service().store.get(project_id)
        if project.assistant_origin is None:
            return
        lease = request_lease.get()
        if lease is None:
            raise AssistantIdentityError("assistant_project_unavailable")
        manager.assistant_project_runtime.owned_authority(lease.context, project_id)

    def _assert_write_access(project_id: str, request: Request) -> None:
        from .. import account_wall
        from ..assistant_access import request_lease
        from ..super_assistant import AssistantIdentityError

        if account_wall.wall_enabled():
            access = getattr(manager, "assistant_access", None)
            if access is not None:
                subject = access.refresh()
                if not subject:
                    raise AssistantIdentityError("authentication_required")
                if request.headers.get("x-assistant-context") and not access.live(request_lease.get()):
                    raise AssistantIdentityError("account_context_changed")
            else:
                status = account_wall.status()
                if not status.get("signed_in"):
                    raise AssistantIdentityError("authentication_required")

        store = _read_store()
        if getattr(store, "protected", None) and store.protected(project_id):
            raise AssistantIdentityError("assistant_project_execution_not_enabled")
        project = _service().store.get(project_id)
        if project.assistant_origin is not None:
            raise AssistantIdentityError("assistant_project_execution_not_enabled")

    def _assert_task_not_running(project_id: str, task_id: str) -> Optional[JSONResponse]:
        project = _service().store.get(project_id)
        task = _service()._task(project, task_id)
        if str(task.status) == "running":
            return JSONResponse(
                {
                    "ok": False,
                    "code": "task_running",
                    "error": "任务正在运行中，请先停止后再操作隔离区。",
                },
                status_code=409,
            )
        return None

    def _project_workspace_root(project_id: str) -> str:
        try:
            proj = _service().store.get(project_id)
            return str(proj.workspace or "")
        except Exception:  # noqa: BLE001
            return ""

    @app.get("/v1/projects/{project_id}/worktrees")
    def project_worktrees_list(project_id: str) -> JSONResponse:
        from ..projects import ProjectError, WorktreeError
        from ..super_assistant import AssistantIdentityError

        try:
            _assert_read_access(project_id)
            view = _service().isolation_state(project_id)
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except (ProjectError, WorktreeError) as exc:
            return _error_response(exc, _project_workspace_root(project_id))
        return JSONResponse(
            {
                **view,
                "project_id": project_id,
                "worktrees": list(view.get("tasks") or []),
            }
        )

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/worktree")
    def project_task_worktree_create(
        project_id: str,
        task_id: str,
        request: Request,
        body: dict[str, Any] | None = None,
    ) -> JSONResponse:
        from ..projects import ProjectError, WorktreeError
        from ..super_assistant import AssistantIdentityError

        payload = body if isinstance(body, dict) else {}
        raw_workspace = payload.get("workspace")
        raw_branch = payload.get("branch")
        if raw_branch is not None and not isinstance(raw_branch, str):
            return JSONResponse(
                {"ok": False, "code": "worktree_invalid_request", "error": "工作树: 分支名不合法"},
                status_code=400,
            )
        try:
            _assert_write_access(project_id, request)
            project = _service().store.get(project_id)
            if raw_workspace is not None and raw_workspace != "":
                if not isinstance(raw_workspace, str) or "\x00" in raw_workspace:
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "worktree_invalid_request",
                            "error": "工作树: 工作区路径不合法",
                        },
                        status_code=400,
                    )
                if not project.workspace:
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "worktree_invalid_request",
                            "error": "工作树: 不允许覆盖项目工作区路径",
                        },
                        status_code=400,
                    )
                try:
                    req_ws = Path(raw_workspace).expanduser().resolve()
                    proj_ws = Path(project.workspace).expanduser().resolve()
                except (OSError, ValueError):
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "worktree_invalid_request",
                            "error": "工作树: 工作区路径不合法",
                        },
                        status_code=400,
                    )
                if req_ws != proj_ws:
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "worktree_invalid_request",
                            "error": "工作树: 不允许覆盖项目工作区路径",
                        },
                        status_code=400,
                    )
            result = _service().isolate_task(
                project_id,
                task_id=task_id,
                workspace=str(project.workspace or ""),
                branch=raw_branch if isinstance(raw_branch, str) else "",
            )
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except (ProjectError, WorktreeError) as exc:
            return _error_response(exc, _project_workspace_root(project_id))
        if hasattr(manager, "notify_data_changed"):
            manager.notify_data_changed("projects")
        return JSONResponse({**result, "worktree": result.get("isolation")})

    @app.get("/v1/projects/{project_id}/tasks/{task_id}/worktree/diff")
    def project_task_worktree_diff(
        project_id: str,
        task_id: str,
        context_lines: int = 3,
    ) -> JSONResponse:
        from ..projects import ProjectError, WorktreeError
        from ..super_assistant import AssistantIdentityError

        bounded_context = max(0, min(int(context_lines), 20))
        try:
            _assert_read_access(project_id)
            result = _service().diff_task_worktree(
                project_id, task_id, context_lines=bounded_context
            )
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except (ProjectError, WorktreeError) as exc:
            return _error_response(exc, _project_workspace_root(project_id))
        return JSONResponse(result)

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/worktree/merge-preview")
    def project_task_worktree_merge_preview(
        project_id: str,
        task_id: str,
        body: dict[str, Any] | None = None,
    ) -> JSONResponse:
        from ..projects import ProjectError, WorktreeError
        from ..super_assistant import AssistantIdentityError

        payload = body if isinstance(body, dict) else {}
        target_ref = str(payload.get("target_ref") or payload.get("targetRef") or "").strip()
        try:
            _assert_read_access(project_id)
            result = _service().merge_preview_task_worktree(
                project_id, task_id, target_ref=target_ref
            )
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except (ProjectError, WorktreeError) as exc:
            return _error_response(exc, _project_workspace_root(project_id))
        return JSONResponse(result)

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/worktree/fork")
    def project_task_worktree_fork(
        project_id: str,
        task_id: str,
        request: Request,
        body: dict[str, Any] | None = None,
    ) -> JSONResponse:
        from ..projects import ProjectError, WorktreeError
        from ..super_assistant import AssistantIdentityError

        payload = body if isinstance(body, dict) else {}
        message = str(payload.get("message") or payload.get("commit_message") or "")
        try:
            _assert_write_access(project_id, request)
            busy = _assert_task_not_running(project_id, task_id)
            if busy is not None:
                return busy
            result = _service().fork_task_worktree(project_id, task_id, message=message)
            updated_task = _service()._task(_service().store.get(project_id), task_id)
            isolation = dict(updated_task.isolation) if updated_task.isolation else None
            result = {
                **result,
                "commit": result.get("forked_at_commit", ""),
                "isolation": isolation,
                "worktree": isolation,
            }
            try:
                preview = _service().merge_preview_task_worktree(project_id, task_id)
                result = {**result, "merge_preview": preview}
            except (ProjectError, WorktreeError):
                pass
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except (ProjectError, WorktreeError) as exc:
            return _error_response(exc, _project_workspace_root(project_id))
        if hasattr(manager, "notify_data_changed"):
            manager.notify_data_changed("projects")
        return JSONResponse({**result, "worktree": result.get("isolation")})

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/worktree/rollback")
    def project_task_worktree_rollback(
        project_id: str,
        task_id: str,
        request: Request,
    ) -> JSONResponse:
        from ..projects import ProjectError, WorktreeError
        from ..super_assistant import AssistantIdentityError

        try:
            _assert_write_access(project_id, request)
            busy = _assert_task_not_running(project_id, task_id)
            if busy is not None:
                return busy
            result = _service().rollback_task_worktree(project_id, task_id)
            updated_task = _service()._task(_service().store.get(project_id), task_id)
            isolation = dict(updated_task.isolation) if updated_task.isolation else None
            result = {**result, "isolation": isolation, "worktree": isolation}
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except (ProjectError, WorktreeError) as exc:
            return _error_response(exc, _project_workspace_root(project_id))
        if hasattr(manager, "notify_data_changed"):
            manager.notify_data_changed("projects")
        return JSONResponse({**result, "worktree": result.get("isolation")})

    @app.delete("/v1/projects/{project_id}/tasks/{task_id}/worktree")
    async def project_task_worktree_remove(
        project_id: str,
        task_id: str,
        request: Request,
        force: Optional[bool] = None,
        keep_branch: Optional[bool] = None,
    ) -> JSONResponse:
        from ..projects import ProjectError, WorktreeError
        from ..super_assistant import AssistantIdentityError

        body: dict[str, Any] = {}
        try:
            raw_body = await request.body()
            if raw_body:
                parsed = await request.json()
                if isinstance(parsed, dict):
                    body = parsed
        except ValueError:
            body = {}

        effective_force = (
            bool(force)
            if force is not None
            else _as_bool(body.get("force"), False)
        )
        effective_keep_branch = (
            bool(keep_branch)
            if keep_branch is not None
            else _as_bool(
                body.get("keep_branch") if "keep_branch" in body else body.get("keepBranch"),
                True,
            )
        )
        try:
            _assert_write_access(project_id, request)
            busy = _assert_task_not_running(project_id, task_id)
            if busy is not None:
                return busy
            result = _service().remove_task_worktree(
                project_id,
                task_id,
                keep_branch=effective_keep_branch,
                force=effective_force,
            )
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except (ProjectError, WorktreeError) as exc:
            return _error_response(exc, _project_workspace_root(project_id))
        if hasattr(manager, "notify_data_changed"):
            manager.notify_data_changed("projects")
        return JSONResponse({**result, "worktree": result.get("isolation")})
