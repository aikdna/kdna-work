"""Local launcher coordination for an explicitly isolated development sidecar."""
import hmac
import os
from pathlib import Path
import sys
import time

from fastapi import Request
from fastapi.responses import JSONResponse

from .. import account_wall
from ..subagents.runtime import active_session_ids
from ..tools.shell import background_snapshot

LEASE_PATH = '/local-development/restart-lease'
LEASE_SECONDS = 5
INTENT_HEADER = 'x-kdna-work-development-intent'


def launcher_request(request, api_token):
    return (
        bool(request.client) and request.client.host == '127.0.0.1'
        and 'origin' not in request.headers and 'sec-fetch-site' not in request.headers
        and hmac.compare_digest(request.headers.get('x-kdna-work-token', '').encode(), api_token.encode())
    )


class DevelopmentRestart:
    def __init__(self, manager):
        self.manager = manager
        self.until = 0.0
        self.requests = 0

    def blocks_claims(self):
        return time.monotonic() < self.until

    def enter_request(self):
        with self.manager._running_sessions_lock:
            if self.blocks_claims():
                return False
            self.requests += 1
            return True

    def finish_request(self):
        with self.manager._running_sessions_lock:
            self.requests -= 1

    def reserve(self, *, resume=False):
        manager = self.manager
        # Subject and intent are read independently of the caller. A signed-out
        # development profile remains signed out, including across routine starts.
        try:
            status = account_wall.status()
            expected = (manager.data_dir.parent.parent / 'identity').read_bytes()
            if status.get('enabled') is not True or status.get('vault_unavailable') or not expected:
                return {'status': 'unknown'}
            if resume and status.get('signed_in') is False:
                intent = account_wall._read_intent()
                if not intent or intent['state'] != 'deny':
                    return {'status': 'unknown'}
            elif (status.get('signed_in') is not True or status.get('identity_state') != 'ACTIVATED_LOCAL'
                    or status.get('region') != 'overseas'
                    or not hmac.compare_digest(status.get('user_id', '').encode(), expected)):
                return {'status': 'unknown'}
            with manager._running_sessions_lock:
                if self.blocks_claims() or self.requests or self._busy():
                    return {'status': 'busy'}
                # The launcher reserves only the simple local profile. Other
                # ways to admit work remain outside this coordination contract.
                if self._has_other_entry_points():
                    return {'status': 'unknown'}
                self.until = time.monotonic() + LEASE_SECONDS
                return {'status': 'idle', 'lease_seconds': LEASE_SECONDS}
        except (OSError, ValueError, TypeError, AttributeError):
            return {'status': 'unknown'}

    def _busy(self):
        manager = self.manager
        tasks = (manager._autotitle_tasks, manager._resume_tasks, manager._routine_event_tasks,
                 manager._reflection_tasks, manager._task_jobs.values())
        return (
            manager._running_sessions or manager._work_turn_preparations or manager._resolving_sessions
            or manager._autotitle_inflight or any(not job.done() for group in tasks for job in group)
            or manager.scheduler._running_ids or manager.task_runner.running() or manager.tasks.pending()
            or manager.wakes.pending() or manager.inbox.pending() or active_session_ids()
            or any(row.get('status') not in ('exited', 'killed') for row in background_snapshot())
        )

    def _has_other_entry_points(self):
        manager = self.manager
        projects = manager.data_dir / 'projects'
        return (
            (projects.exists() and (not projects.is_dir() or any(projects.iterdir())))
            or manager.task_store.list() or manager.devices.active_devices()
            or manager._mobile_relay_hub or manager._relay_hub
            or (manager.gateway and manager.gateway._adapters)
        )


def register(app, manager, api_token):
    state = manager.data_dir.resolve()
    if (not api_token or getattr(sys, 'frozen', False)
            or os.environ.get('KDNWORK_LOCAL_DEV_COORDINATION') != '1'
            or os.environ.get('KDNA_ACCOUNT_APP_ID') != 'kdna-work-local-development'
            or state.parts[-4:] != ('work-local-entry', 'development', 'home', 'state')
            or Path(os.environ.get('COWORKER_STATE_DIR', '')).resolve() != state):
        return
    guard = manager.local_development_restart = DevelopmentRestart(manager)

    @app.middleware('http')
    async def development_requests(request: Request, call_next):
        if request.url.path == LEASE_PATH:
            return await call_next(request)
        if not guard.enter_request():
            return JSONResponse({'code': 'development_restart_in_progress'}, status_code=409)
        try:
            return await call_next(request)
        finally:
            guard.finish_request()

    @app.post(LEASE_PATH, include_in_schema=False)
    async def reserve_development_restart(request: Request):
        if not launcher_request(request, api_token):
            return JSONResponse({'status': 'unknown'}, status_code=403)
        resume = request.headers.get(INTENT_HEADER) == 'resume'
        if not resume and not account_wall.production_allowed():
            return JSONResponse({'status': 'unknown'}, status_code=401)
        return guard.reserve(resume=resume)
