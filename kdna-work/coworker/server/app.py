"""FastAPI app — OpenAI-compatible endpoint + WS session API + REST.

The control plane every surface (GUI/IDE/messaging) rides on. The WS carries the engine
event stream and the approval channel; `/v1/chat/completions` is the OpenAI-compatible
proxy so any OpenAI-format client can use the runtime as a backend.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import secrets
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import Body, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.types import Message, Receive, Scope, Send

from ..task_judgment import KdnaTaskBindingError, check_task_selection, task_selection_limit

# Origins allowed to talk to the local sidecar. It binds to 127.0.0.1, but a page in the
# user's own browser can still reach loopback — so without an origin gate, any website they
# visit could read `GET /v1/sessions` (CORS was `*`) and drive a session over the WS (which
# CORS never covers) into shell/file tools. We pin to the desktop webview's own origins
# (`tauri://localhost`, Windows' `http(s)://tauri.localhost`) and localhost dev/browser
# builds. Requests with NO Origin header (curl, native clients, tests, server-to-server) are
# allowed — the gate targets browsers, which always attach an unforgeable Origin.
_ALLOWED_ORIGIN_RE = re.compile(
    r"^(tauri://localhost"
    r"|https?://localhost(:\d+)?"
    r"|https?://127\.0\.0\.1(:\d+)?"
    r"|https?://tauri\.localhost)$"
)

# Host header allowlist against DNS rebinding attacks targeting the localhost sidecar.
# Only loopback hostnames (with optional port) are permitted over TCP; Starlette's
# in-process ASGI TestClient ("testserver" from client_host="testclient") is accepted
# only for non-network test calls.
_ALLOWED_HOST_RE = re.compile(
    r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$",
    re.IGNORECASE,
)

# Query-param `?token=` auth is strictly limited to read-only GET/HEAD media streaming
# where native <img>/<video>/<audio> elements cannot attach custom request headers.
_QUERY_TOKEN_PATH_RE = re.compile(
    r"^(?:/v1/sessions/[^/]+/artifacts/stream"
    r"|/v1/kdna/studio/sessions/[A-Za-z0-9._-]+/audio/[A-Za-z0-9._-]+)$"
)


def _origin_allowed(origin: str | None) -> bool:
    """True if a browser Origin may use the API. Missing Origin (non-browser) passes."""
    return origin is None or bool(_ALLOWED_ORIGIN_RE.match(origin))


def _host_allowed(host: str | None, client_host: str | None = None) -> bool:
    """True if the HTTP Host header names a loopback address (prevents DNS rebinding)."""
    cleaned = (host or "").strip()
    if not cleaned:
        return client_host == "testclient"
    if _ALLOWED_HOST_RE.fullmatch(cleaned):
        return True
    if client_host == "testclient" and cleaned.lower() == "testserver":
        return True
    return False


async def enforce_host_and_origin(request: Request, call_next):
    """Shared HTTP Host/Origin guard against DNS rebinding and cross-origin writes."""
    client_host = getattr(request.client, "host", None)
    if not _host_allowed(request.headers.get("host"), client_host):
        return JSONResponse({"ok": False, "error": "invalid_host"}, status_code=403)
    if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin is not None and not _origin_allowed(origin):
            return JSONResponse({"ok": False, "error": "disallowed_origin"}, status_code=403)
    return await call_next(request)


# W-7 T2 streaming endpoint media types (video preview + slide/image lightbox).
_STREAM_MIME = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
    ".html": "text/html",
}


class ArtifactFileResponse(FileResponse):
    """Keep mutable-file EOF failures bounded without duplicating Range handling."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Route all bytes through the bounded/checkable body path, not a server
        # pathsend extension whose file reads bypass this integrity guard.
        scope = {**scope, "extensions": {
            k: v for k, v in scope.get("extensions", {}).items()
            if k != "http.response.pathsend"
        }}
        header_only = scope.get("method", "").upper() == "HEAD"
        expected: Optional[int] = None
        transferred = 0

        async def checked_send(message: Message) -> None:
            nonlocal expected, transferred
            if scope.get("assistant_guard"):
                scope["assistant_guard"]()
            if message["type"] == "http.response.start":
                expected = next((int(value) for name, value in message["headers"]
                                 if name.lower() == b"content-length"), None)
            elif message["type"] == "http.response.body" and not header_only:
                chunk = message.get("body", b"")
                more = message.get("more_body", False)
                transferred += len(chunk)
                # Starlette's multipart reader does not advance after an empty
                # read. Abort instead of looping, padding, or completing a short
                # body under the original Content-Length. Headers may already be
                # sent, so failure must abort the transfer, not emit a new status.
                if (not chunk and more) or (expected is not None and (
                    transferred > expected or (not more and transferred != expected)
                )):
                    raise RuntimeError(
                        "Artifact transfer failed: file changed or ended early; retry the file request."
                    )
            await send(message)

        try:
            await super().__call__(scope, receive, checked_send)
        except RuntimeError as exc:
            # Starlette >= 1.10 detects truncated multipart ranges directly and
            # raises a RuntimeError containing the local filesystem path. Normalize
            # it to the same path-safe artifact transfer error contract.
            if "is shorter than expected" in str(exc):
                raise RuntimeError(
                    "Artifact transfer failed: file changed or ended early; retry the file request."
                ) from exc
            raise


class VerifiedArtifactResponse(Response):
    """Serve checked bytes with the same per-send ownership guard as file responses."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        guard = scope.get("assistant_guard")
        if not guard:
            await super().__call__(scope, receive, send)
            return

        async def checked_send(message: Message) -> None:
            guard()
            await send(message)

        await super().__call__(scope, receive, checked_send)


# Caps on inbound WebSocket traffic. The loopback socket is unauthenticated (any local
# process can reach it), so bound frames, messages, and per-connection request rate before
# building model content or starting a turn.
_WS_MAX_FRAME_BYTES = 16 * 1024 * 1024
_WS_RATE_LIMIT_COUNT = 30
_WS_RATE_LIMIT_WINDOW_SECONDS = 10.0
_MAX_MESSAGE_TEXT_CHARS = 200_000
_MAX_ATTACHMENTS_BYTES = 15_000_000  # leaves JSON overhead below the 16 MiB frame cap


def _note_continue_refusal(manager: Any, project_id: str, task_id: str, *, text: str,
                           reason: str) -> None:
    """Put a refused continuation's sentence on the notice that offered it (WF-29).

    Best-effort and display-only: if the notice cannot be found, the refusal still reaches the
    person through the HTTP response — a missing note must never turn into a blank click. Nothing
    here touches authority or the item's state; the notice stays pending exactly as it was.
    """
    try:
        store = getattr(manager, "inbox", None)
        if store is None:
            return
        for item in store.list(state="pending"):
            data = getattr(item, "data", None) or {}
            if str(data.get("action") or "") != "continue_project":
                continue
            if str(data.get("project_id") or "") != str(project_id or ""):
                continue
            wanted = str(task_id or "")
            if wanted and str(data.get("task_id") or "") and str(data["task_id"]) != wanted:
                continue
            store.note_refusal(item.id, text=text, reason=reason)
    except Exception:  # noqa: BLE001 — never let bookkeeping swallow the refusal itself
        return


def _json_value_size(value: Any) -> int:
    """Conservative UTF-8 size of parsed JSON without allocating another giant string."""
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, dict):
        return sum(_json_value_size(k) + _json_value_size(v) for k, v in value.items())
    if isinstance(value, list):
        return sum(_json_value_size(v) for v in value)
    return 8  # numbers, booleans, null, separators


# Brand colors for the connector badge riding the ✓ (UX-DECISIONS §30). The GUI owns the
# real logos; this page must render offline with zero assets, so a colored initial stands in.
_BRAND_COLORS = {
    "slack": "#4A154B",
    "github": "#24292f",
    "hubspot": "#ff7a59",
    "gmail": "#ea4335",
    "google_calendar": "#4285f4",
}


def _browser_page(
    title: str, detail: str, *, ok: bool = True, error: str = "", connector: str = ""
) -> str:
    """The page shown in the user's browser at the end of a loopback flow (sign-in or
    connector callback) — one branded card (UX-DECISIONS §30): OCW mark, ok/fail icon
    (the connector's initial rides the ✓), the friendly detail, and the raw error
    preserved on failures (it's the debugging breadcrumb). Inline CSS, light/dark via
    prefers-color-scheme, no external assets — it must render offline."""
    import html as _html

    badge = ""
    if ok and connector:
        color = _BRAND_COLORS.get(connector, "#3670b2")
        initial = _html.escape((connector[:1] or "?").upper())
        badge = f'<span class="mini" style="background:{color}">{initial}</span>'
    icon = (
        f'<div class="ico ok">✓{badge}</div>' if ok else '<div class="ico bad">✕</div>'
    )
    err = f'<div class="err">{_html.escape(error)}</div>' if error else ""
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{_html.escape(title)} — kdna work</title><style>"
        ":root{--paper:#f6f5f2;--panel:#fff;--line:#e4e2dc;--ink:#2c2c2a;--muted:#6f6e68;"
        "--faint:#a3a19a;--accent:#3670b2;--ok:#2e7d4f;--ok-soft:#e3f2e9;--bad:#b3423a;"
        "--bad-soft:#f8e7e5}"
        "@media(prefers-color-scheme:dark){:root{--paper:#191918;--panel:#232322;"
        "--line:#373633;--ink:#e8e6e1;--muted:#9d9b94;--faint:#6b6a64;--accent:#6ba3dd;"
        "--ok:#5cb884;--ok-soft:#20362a;--bad:#d97b74;--bad-soft:#3a2422}}"
        "body{margin:0;min-height:100vh;display:flex;flex-direction:column;align-items:center;"
        "justify-content:center;gap:18px;background:var(--paper);color:var(--ink);"
        'font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;padding:24px}'
        ".card{background:var(--panel);border:1px solid var(--line);border-radius:16px;"
        "padding:34px 32px 28px;max-width:320px;width:100%;text-align:center;"
        "box-shadow:0 10px 30px rgba(0,0,0,.06);box-sizing:border-box}"
        ".mark{display:flex;align-items:center;justify-content:center;gap:7px;margin-bottom:22px;"
        "font-size:13px;font-weight:650}"
        ".mark i{width:20px;height:20px;border-radius:6px;background:var(--accent);"
        "display:inline-block;position:relative}"
        ".mark i::after{content:'';position:absolute;inset:5px;border-radius:2px;"
        "background:conic-gradient(from 0deg,#fff 0 25%,transparent 0 50%,#fff 0 75%,transparent 0)}"
        ".ico{width:52px;height:52px;border-radius:50%;margin:0 auto 14px;display:flex;"
        "align-items:center;justify-content:center;font-size:24px;position:relative}"
        ".ico.ok{background:var(--ok-soft);color:var(--ok)}"
        ".ico.bad{background:var(--bad-soft);color:var(--bad)}"
        ".mini{position:absolute;right:-3px;bottom:-3px;width:22px;height:22px;border-radius:7px;"
        "display:flex;align-items:center;justify-content:center;color:#fff;font-size:10px;"
        "font-weight:700;border:2px solid var(--panel)}"
        "h1{font-size:17px;font-weight:650;margin:0 0 6px;letter-spacing:-.01em}"
        "p{font-size:12.5px;color:var(--muted);margin:0}"
        ".err{font-size:11.5px;color:var(--bad);background:var(--bad-soft);border-radius:8px;"
        "padding:7px 10px;margin-top:12px;text-align:left;word-break:break-word}"
        ".foot{font-size:10.5px;color:var(--faint)}"
        "</style></head><body>"
        '<div class="card"><div class="mark"><i></i>kdna work</div>'
        f"{icon}<h1>{_html.escape(title)}</h1><p>{_html.escape(detail)}</p>{err}</div>"
        '<div class="foot">Served locally by kdna work on your Mac</div>'
        "</body></html>"
    )


def _connector_title(name: str) -> str:
    """Display name for the loopback page — 'Slack connected', never 'slack connected'."""
    from ..connectors.descriptors import get_descriptor

    d = get_descriptor(name)
    return d.title if d else (name[:1].upper() + name[1:])


_CONNECT_FAILED_DETAIL = (
    "Something went wrong finishing this connection. "
    "Close this tab and try again from kdna work."
)

from ..attachments import (
    MAX_ATTACHMENTS as _MAX_ATTACHMENTS,
    MAX_IMAGE_CHARS,
    MAX_PDF_CHARS,
    MAX_TEXT_CHARS,
    build_user_message,
)
from ..engine import ApprovalOutcome
from ..inbox import VIS_INBOX, VIS_INLINE, args_preview
from ..permissions import EXPLICIT_PROJECT_APPROVAL_TOOLS, Mode
from ..product_config import packaged_companion_disabled
from ..providers import AssistantTurn
from .direct_body import DIRECT_BODY_PATH_RE, attach_direct_body_route
from .manager import ARTIFACT_MEDIA_TYPES, MemberConversationError, SessionManager


def create_app(manager: SessionManager) -> FastAPI:
    from ..assistant_access import request_lease
    from ..tasks import TaskRefused
    from ..super_assistant import AssistantIdentityError
    access = manager.assistant_access
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        import asyncio

        # Bind the main loop so sync route handlers can fire thread-safe WS
        # data-change notifications (manager.notify_data_changed → /ws/events).
        manager.set_event_loop(asyncio.get_running_loop())
        try:
            live = (
                await manager.start_gateway()
            )  # start messaging listeners (if configured)
            if live:
                print(f"[coworker] messaging gateway live: {', '.join(live)}")
        except Exception:  # never let a bad connector stop the server
            import traceback

            traceback.print_exc()
        # Zero-heartbeat account lifecycle (RL-04 / Reader parity): never run a
        # 1s background refresh loop and never interrupt local tasks on network
        # disconnect or short lease expiry. Explicit POST /v1/wall/logout calls
        # access.invalidate() to interrupt only account-protected assistant sessions.
        try:
            yield
        finally:
            access.invalidate(process_shutdown=True)
        await manager.aclose()  # stop gateway + close MCP connections on shutdown

    app = FastAPI(title="coworker", version="0.0.0", lifespan=lifespan)
    api_token = os.environ.get("COWORKER_API_TOKEN", "")
    phone_disabled = packaged_companion_disabled()
    from .protected_task_routes import MOBILE_JUDGMENT_AUTHORIZATION_ROUTE, register_protected_task_routes
    from .wall_auth_routes import register_wall_auth_routes
    if os.environ.get("KDNWORK_LOCAL_DEV_COORDINATION") == "1":
        from . import local_development

        local_development.register(app, manager, api_token)

    tokenless_paths = {
        "/v1/health",
        "/mcp/oauth/callback",
        "/callback",
        "/account/callback",
        "/wall/callback",
    }
    # -- the direct device channel (阶段 6) --------------------------------------------
    # A phone reads an item's **body** straight from the desktop, never through the relay: the
    # frame boundary forbids content on the relay by construction (N2 / N3 / N4), so the body
    # travels a separate, narrow, device-token-authenticated HTTP request instead. This one path
    # authenticates with the **device** access token (``Authorization: Bearer``) rather than the
    # sidecar token the GUI uses, so the sidecar gate steps aside for it — which means "no sidecar
    # token", never "no authentication": the route refuses every request whose device token this
    # desktop's registry does not accept, and it serves nothing but the one item's body.
    # The path deliberately sits **outside** the versioned control-plane prefix: it is not part of
    # the OpenAI-compatible surface the GUI talks to, and a device route named after an API
    # generation would be exactly the kind of name the workspace naming gate forbids.
    _device_token_paths = DIRECT_BODY_PATH_RE

    def _request_authenticated(request: Request) -> bool:
        provided = request.headers.get("x-kdna-work-token", "")
        if not provided:
            # W-7 T2: <video>/<img>/<audio> elements cannot set custom headers, so
            # query-param `?token=` is permitted STRICTLY on GET/HEAD media stream
            # routes matched by `_QUERY_TOKEN_PATH_RE` and rejected everywhere else.
            req_path = request.scope.get("path") or request.url.path
            if request.method in ("GET", "HEAD") and _QUERY_TOKEN_PATH_RE.fullmatch(req_path):
                provided = request.query_params.get("token", "")
        return bool(
            api_token
            and provided
            and secrets.compare_digest(provided, api_token)
        )

    def _websocket_authenticated(ws: WebSocket) -> bool:
        if not api_token:
            return True
        protocols = {
            part.strip()
            for part in ws.headers.get("sec-websocket-protocol", "").split(",")
            if part.strip()
        }
        return any(secrets.compare_digest(part, api_token) for part in protocols)

    @app.middleware("http")
    async def require_sidecar_token(request: Request, call_next):
        request_path = request.scope["path"]
        if phone_disabled and (
            request_path in {"/v1/devices", MOBILE_JUDGMENT_AUTHORIZATION_ROUTE}
            or request_path.startswith(("/v1/devices/", MOBILE_JUDGMENT_AUTHORIZATION_ROUTE + "/"))
            or _device_token_paths.fullmatch(request_path)
        ):
            return JSONResponse({"error": "Not Found"}, status_code=404)
        # Preflights carry the requested header name, not its value. CORS checks the
        # Origin; the actual state-changing request still must authenticate.
        if (
            not api_token
            or request.method == "OPTIONS"
            or request_path in tokenless_paths
            or _device_token_paths.match(request_path)
            or _request_authenticated(request)
        ):
            return await call_next(request)
        return JSONResponse(
            {"error": "missing or invalid kdna work sidecar token"},
            status_code=401,
            headers=({"Cache-Control": "no-store"}
                     if request.url.path.startswith(MOBILE_JUDGMENT_AUTHORIZATION_ROUTE) else None),
        )

    @app.middleware("http")
    async def assistant_session_access(request: Request, call_next):
        lease = None
        context = request.headers.get("x-assistant-context", "")
        if context:
            try:
                lease = await asyncio.to_thread(access.authenticate, context)
            except AssistantIdentityError:
                pass  # Ordinary routes continue; protected reads remain unavailable.
        token = request_lease.set(lease)
        try:
            # ASGI path is already decoded. URL parsing treats the # inside a
            # project attempt id as a fragment and can truncate ownership checks.
            path = request.scope["path"]
            from ..projects import ProjectError
            project_match = re.match(r"/v1/projects/(p[0-9a-f]{12})(?:/|$)", path)
            project_store = manager._project_store_for_read() if project_match else None
            if project_match and project_store.protected(project_match.group(1)):
                try:
                    project_store.get(project_match.group(1))
                    # WF-29: `/continue` IS the explicit private start — it goes through
                    # `manager.start_assistant_project_task`, the same entry the in-conversation tool
                    # uses, and it is authenticated by the assistant context this request carried.
                    # Without this one exception the notice's one-click resume is answered 403 by
                    # this gate before the route ever runs (found by the route's own tests).
                    explicit_start = bool(lease) and bool(
                        re.match(r"/v1/projects/p[0-9a-f]{12}/continue$", path)
                    )
                    owner_decision = bool(lease) and request.method == "POST" and bool(
                        re.fullmatch(
                            r"/v1/projects/p[0-9a-f]{12}/tasks/[^/]+/deliveries/a-[0-9a-f]{64}/decision", path
                        )
                        or re.fullmatch(
                            r"/v1/projects/p[0-9a-f]{12}/deliverables/d-[0-9a-f]{16}/decision", path
                        )
                    )
                    member_message = bool(lease) and request.method == "POST" and bool(
                        re.fullmatch(r"/v1/projects/p[0-9a-f]{12}/members/[^/]+/messages", path)
                    )
                    # Owner supremacy: users always own and can organize/take over projects
                    # created with Super Assistant (rename, pin, archive, unarchive, pause,
                    # resume, reveal folder, delete project record without touching files).
                    # Lease ownership was already verified by `project_store.get(...)` above.
                    owner_project_manage = bool(lease) and (
                        (request.method in {"PATCH", "DELETE"} and bool(
                            re.fullmatch(r"/v1/projects/p[0-9a-f]{12}", path)
                        ))
                        or (request.method == "POST" and bool(
                            re.fullmatch(
                                r"/v1/projects/p[0-9a-f]{12}/(archive|unarchive|pause|resume|workspace/reveal)",
                                path,
                            )
                        ))
                    )
                    if request.method != "GET" and not (
                        explicit_start or owner_decision or member_message or owner_project_manage
                    ):
                        raise ProjectError("assistant_project_execution_not_enabled")
                except ProjectError as exc:
                    code = ("assistant_project_execution_not_enabled"
                            if str(exc) == "assistant_project_execution_not_enabled"
                            else "assistant_project_unavailable")
                    if request.method == "POST" and re.fullmatch(
                        r"/v1/projects/p[0-9a-f]{12}/members/[^/]+/conversation", path
                    ):
                        error = MemberConversationError("assistant_project_execution_not_enabled")
                        return JSONResponse({"ok": False, "code": error.code, "error": str(error)}, status_code=403)
                    return JSONResponse({"ok": False, "code": code}, status_code=403)
            match = re.match(r"/v1/sessions/([^/]+)(?:/|$)", path)
            path_sid = match.group(1).strip() if match else ""
            query_sid = (request.query_params.get("session_id") or "").strip()
            sid = path_sid or query_sid
            item_match = re.match(r"/v1/inbox/([^/]+)(?:/|$)", path)
            task_match = re.match(r"/v1/tasks/([^/]+)(?:/|$)", path)
            if task_match:
                record = manager.tasks.get(task_match.group(1).strip())
                if record is not None and manager.tasks.is_assistant(record.task_id):
                    if not manager.assistant_tasks.visible(record, lease):
                        raise AssistantIdentityError("assistant_session_unavailable")
                    sid = (record.session_id or "").strip()
            if item_match:
                item = manager.inbox.get(item_match.group(1).strip())
                sid = (item.session_id or "").strip() if item else sid
            if sid:
                access.check(sid)
                project_attempt = manager.assistant_project_runtime.protected_session(sid)
                if project_attempt and match and request.method not in {"GET", "HEAD"}:
                    return JSONResponse({"ok": False, "code": "assistant_project_session_read_only"}, status_code=403)
                if access.binding(sid) or project_attempt:
                    request.scope["assistant_guard"] = lambda: access.check(sid, lease)
                if access.binding(sid) and (path.endswith("/unattended") and request.method != "GET"):
                    return JSONResponse({"ok": False, "code": "assistant_attended_only"}, status_code=409)
            if query_sid and query_sid != sid:
                access.check(query_sid)
                if (
                    manager.assistant_project_runtime.protected_session(query_sid)
                    and request.method not in {"GET", "HEAD"}
                ):
                    return JSONResponse({"ok": False, "code": "assistant_project_session_read_only"}, status_code=403)
            response = await call_next(request)
            if request.scope.get("assistant_inbox_source"):
                # A source can be superseded without an account change. Do not
                # release its former worker projection after a late response.
                manager.assistant_project_inbox_sessions(request.scope["assistant_inbox_source"])
            if (lease is not None and path.startswith(("/v1/projects", "/v1/needs-you"))):
                # A late list/detail response cannot carry the former account's
                # project data after logout or a same-account relogin.
                access.refresh()
                if not access.live(lease):
                    raise AssistantIdentityError("account_context_changed")
            if path.startswith(("/v1/super-assistant/devices", "/v1/super-assistant/tasks", "/v1/super-assistant/workspace", "/v1/super-assistant/conversation", "/v1/super-assistant/project-authorities", "/v1/super-assistant/project-updates")) and not access.live(lease):
                raise AssistantIdentityError("account_context_changed")
            if sid:
                access.check(sid, lease)
            if query_sid and query_sid != sid:
                access.check(query_sid, lease)
            # Mixed application read models (including nested audits and recovery
            # items) are filtered at their existing HTTP boundary, not in the UI.
            if (request.method == "GET" and path.startswith("/v1/")
                    and not path.startswith("/v1/super-assistant")
                    and not path.endswith("/artifacts/stream")
                    and "application/json" in response.headers.get("content-type", "")):
                raw = b"".join([part async for part in response.body_iterator])
                data = access.filter(json.loads(raw), lease)
                headers = dict(response.headers)
                headers.pop("content-length", None)
                return JSONResponse(data, status_code=response.status_code, headers=headers)
            return response
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        finally:
            request_lease.reset(token)

    @app.middleware("http")
    async def require_wall_identity(request: Request, call_next):
        from .. import account_wall
        path = request.url.path
        if not await asyncio.to_thread(account_wall.request_allowed, request.method, path):
            return JSONResponse({"ok": False, "code": "authentication_required"}, status_code=401)
        return await call_next(request)

    @app.middleware("http")
    async def private_artifact_responses(request: Request, call_next):
        response = await call_next(request)
        if (re.fullmatch(r"/v1/sessions/[^/]+/artifacts(?:/.*)?", request.url.path)
                or request.url.path.startswith("/v1/super-assistant")):
            # Include errors and HEAD, even errors from FileResponse's Range parser.
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app.middleware("http")(enforce_host_and_origin)

    app.add_middleware(
        CORSMiddleware,
        # Pinned to the desktop webview + localhost (see _ALLOWED_ORIGIN_RE): stops a random
        # website the user visits from reading local API responses cross-origin.
        allow_origin_regex=_ALLOWED_ORIGIN_RE.pattern,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.manager = manager

    @app.get("/v1/health")
    def health(request: Request) -> dict[str, Any]:
        if api_token and not _request_authenticated(request):
            return {"status": "ok"}
        return {
            "status": "ok",
            "default_workspace": manager.default_workspace,
            "model": manager.model,
            # 阶段 9: a headless home has to be able to *say* which edge it is serving, because
            # "the cloud home does not accept a plaintext edge" (design §3.3 H5) is a deployment
            # gate that cannot be checked by reading a process's environment from the outside.
            # Mode and capability only -- never key material, never a fingerprint.
            "edge": {
                "mode": manager.edge.mode,
                "sealed": bool(manager.edge.enabled),
                "crypto_available": bool(manager.edge.status().get("crypto_available")),
            },
        }

    @app.get("/v1/agents")
    def agents() -> dict[str, Any]:
        return {"agents": manager.list_agents()}

    @app.get("/v1/personas")
    def personas() -> dict[str, Any]:
        return {"personas": manager.personas.list_all()}

    # Special local identity is deliberately separate from the ordinary roster.
    # Its future execution/memory/KDNA surfaces are not enabled by naming it.
    from ..super_assistant import (
        AssistantIdentityError, SuperAssistantStore, authenticated_subject,
        snapshot as assistant_snapshot,
    )
    assistant_store = access.store
    assistant_context = access.context_for
    from ..assistant_workspace import AssistantWorkspace, WorkspaceError
    assistant_workspace = AssistantWorkspace(manager.data_dir)

    def workspace_owner():
        lease = request_lease.get()
        if not access.live(lease):
            raise AssistantIdentityError("account_context_changed")
        identity = assistant_store.get(lease.subject)
        if not identity:
            raise AssistantIdentityError("identity_missing")
        return lease, identity["id"]

    def workspace_guard(lease):
        access.refresh()
        if not access.live(lease):
            raise AssistantIdentityError("account_context_changed")

    @app.get("/v1/super-assistant/project-authorities")
    def assistant_project_authorities():
        from ..projects import ProjectError
        try:
            lease, _ = workspace_owner()
            result = manager.assistant_project_runtime.authorities(lease.context)
            workspace_guard(lease)
            return result
        except (ProjectError, AssistantIdentityError, OSError, ValueError):
            return JSONResponse({"ok": False, "code": "assistant_project_authority_unavailable"}, status_code=409)

    @app.get("/v1/super-assistant/project-updates")
    def assistant_project_updates():
        from ..projects import ProjectError
        try:
            lease, _ = workspace_owner()
            result = manager.assistant_project_runtime.project_updates(lease.context)
            workspace_guard(lease)
            return result
        except (ProjectError, AssistantIdentityError, OSError, ValueError):
            return JSONResponse({"ok": False, "code": "assistant_project_updates_unavailable"}, status_code=409)

    @app.post("/v1/super-assistant/project-authorities/{project_id}/revoke")
    async def assistant_project_authority_revoke(project_id: str, body: dict):
        from ..projects import ProjectError
        try:
            lease, _ = workspace_owner()
            if body.get("context") != lease.context or set(body) != {"context"}:
                raise AssistantIdentityError("account_context_changed")
            result = await manager.assistant_project_runtime.revoke_authority(lease.context, project_id)
            workspace_guard(lease)
            return result
        except (ProjectError, AssistantIdentityError, OSError, ValueError):
            return JSONResponse({"ok": False, "code": "assistant_project_authority_revoke_failed"}, status_code=409)

    @app.post("/v1/super-assistant/project-authorities/{project_id}/grant")
    async def assistant_project_authority_grant(project_id: str, body: dict):
        """Turn an existing per-action project into one continuous local project scope.

        The user-facing equivalent of answering the delegation card with "project scope":
        it exists so a project that was delegated with the default per-action policy can
        still be authorized afterwards, without recreating the project. Only an idle,
        owned project changes policy; the project's own folder, isolation and external
        confirmation rules do not change."""
        from ..projects import ProjectError
        try:
            lease, _ = workspace_owner()
            if body.get("context") != lease.context or set(body) != {"context"}:
                raise AssistantIdentityError("account_context_changed")
            result = await manager.assistant_project_runtime.grant_authority(lease.context, project_id)
            workspace_guard(lease)
            return result
        except (ProjectError, AssistantIdentityError, OSError, ValueError):
            return JSONResponse({"ok": False, "code": "assistant_project_authority_grant_failed"}, status_code=409)

    @app.get("/v1/super-assistant/workspace")
    def assistant_workspace_read():
        try:
            lease, owner = workspace_owner()
            entries = assistant_workspace.entries(owner)
            workspace_guard(lease)
            return {"ok": True, "entries": entries}
        except (WorkspaceError, AssistantIdentityError, OSError) as exc:
            return JSONResponse({"ok": False, "code": str(exc) if not isinstance(exc, OSError) else "workspace_unavailable"}, status_code=409)

    @app.post("/v1/super-assistant/workspace")
    @app.patch("/v1/super-assistant/workspace/{entry_id}")
    def assistant_workspace_save(body: dict, entry_id: str | None = None):
        try:
            lease, owner = workspace_owner()
            entry = assistant_workspace.save(owner, body, entry_id=entry_id, guard=lambda: workspace_guard(lease))
            return {"ok": True, "entry": entry}
        except (WorkspaceError, AssistantIdentityError, OSError) as exc:
            return JSONResponse({"ok": False, "code": str(exc) if not isinstance(exc, OSError) else "workspace_unavailable"}, status_code=409)

    @app.delete("/v1/super-assistant/workspace/{entry_id}")
    def assistant_workspace_delete(entry_id: str, body: dict):
        if set(body) != {"revision"} or not isinstance(body["revision"], str):
            return JSONResponse({"ok": False, "code": "invalid_fields"}, status_code=400)
        try:
            lease, owner = workspace_owner()
            assistant_workspace.delete(owner, entry_id, body["revision"], guard=lambda: workspace_guard(lease))
            return {"ok": True}
        except (WorkspaceError, AssistantIdentityError, OSError) as exc:
            return JSONResponse({"ok": False, "code": str(exc) if not isinstance(exc, OSError) else "workspace_unavailable"}, status_code=409)

    @app.post("/v1/super-assistant/conversation")
    def assistant_continuous_conversation(body: dict):
        if set(body) != {"context"}:
            return JSONResponse({"ok": False, "code": "invalid_fields"}, status_code=400)
        try:
            lease = access.authenticate(body["context"])
            _, owner = workspace_owner()
            # Serialize repeated opens, including two windows. Older dedicated
            # conversations stay intact; phone/background task threads are excluded.
            with assistant_store._initialization_lock:
                rows = [row for row in manager.list_sessions() if row.get("assistant_id") == owner
                        and not row.get("archived") and not manager.assistant_tasks.for_session(row["session_id"])]
                pinned = assistant_workspace.conversation(owner, guard=lambda: workspace_guard(lease))
                if pinned:
                    row = next((row for row in rows if row["session_id"] == pinned), None)
                    if row is None:
                        raise WorkspaceError("conversation_unavailable")
                    return {"ok": True, "session_id": pinned, "workspace": row.get("workspace", "")}
                if rows:
                    result = {"ok": True, "session_id": rows[0]["session_id"], "workspace": rows[0].get("workspace", "")}
                else:
                    result = create_assistant_session(body)
                if isinstance(result, dict) and result.get("ok"):
                    assistant_workspace.conversation(owner, result["session_id"], guard=lambda: workspace_guard(lease))
                return result
        except (WorkspaceError, AssistantIdentityError, OSError) as exc:
            return JSONResponse({"ok": False, "code": str(exc) if not isinstance(exc, OSError) else "workspace_unavailable"}, status_code=409)

    @app.get("/v1/super-assistant")
    def super_assistant_status():
        try:
            access.refresh()
            result = assistant_snapshot(assistant_store, assistant_context)
            if result.get("capabilities"):
                result["capabilities"]["conversation"] = True
                result["capabilities"]["delegation"] = False
            return result
        except (AssistantIdentityError, OSError):
            return JSONResponse({"ok": False, "code": "identity_store_unavailable"}, status_code=503)

    @app.get("/v1/super-assistant/status")
    def super_assistant_overview(request: Request):
        """Lightweight single-roundtrip local status snapshot for the Super Assistant
        right-side status card (<5ms, zero outbound HTTP or slow Ollama/hardware probes)."""
        import platform
        import socket
        from datetime import datetime
        from ..providers.matrix import model_labels
        from ..providers.registry import descriptor_configured, provider_descriptors
        from ..super_assistant import LOCAL_DEFAULT_SUBJECT

        def _sort_ts(value: Any) -> float:
            if isinstance(value, (int, float)):
                return float(value)
            if isinstance(value, str) and value.strip():
                try:
                    return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
                except ValueError:
                    return 0.0
            return 0.0

        access.refresh()
        ctx_header = (request.headers.get("x-assistant-context") or "").strip()
        lease = request_lease.get()
        if ctx_header and not access.live(lease):
            return JSONResponse({"ok": False, "code": "account_context_changed"}, status_code=403)

        subject: Optional[str] = None
        try:
            subject = authenticated_subject()
        except Exception:
            subject = None

        authenticated = subject is not None
        local_mode = subject == LOCAL_DEFAULT_SUBJECT
        identity = None
        if authenticated:
            try:
                identity = assistant_store.get(subject)
            except (AssistantIdentityError, OSError):
                return JSONResponse({"ok": False, "code": "identity_store_unavailable"}, status_code=503)

        # Machine runtime info (pure local syscalls, zero probes).
        os_name = {
            "Darwin": "macOS",
            "Linux": "Linux",
            "Windows": "Windows",
        }.get(platform.system(), platform.system() or "Unknown")
        machine = {
            "hostname": socket.gethostname(),
            "os": os_name,
            "arch": platform.machine() or "",
        }

        # Zero-network model/provider readiness (never calls synchronous _ollama_alive()).
        connected_providers: list[str] = []
        ollama_cached = getattr(manager, "_ollama_alive_cache", None)
        ollama_warm_alive = bool(ollama_cached and len(ollama_cached) >= 3 and ollama_cached[2])
        for descriptor in provider_descriptors():
            if descriptor.name == "ollama":
                if manager.secrets.get("provider:ollama") and ollama_warm_alive:
                    connected_providers.append("ollama")
                continue
            profile = manager.secrets.get(f"provider:{descriptor.name}") or {}
            if descriptor_configured(descriptor, profile):
                connected_providers.append(descriptor.name)

        model_id = (manager.model or "").strip()
        labels = model_labels()
        active_provider = manager._model_provider(model_id) if model_id else ""
        model_ready = bool(model_id) and (active_provider in connected_providers)
        has_key = bool(
            os.environ.get("OPENAI_API_KEY")
            or (manager.secrets.get("provider:openai") or {}).get("api_key")
            or any(p != "ollama" for p in connected_providers)
        )
        model_info = {
            "model": model_id,
            "label": labels.get(model_id, model_id),
            "ready": model_ready,
            "has_key": has_key,
            "connected_providers": connected_providers,
        }

        workspace_info = {
            "current": manager.current_workspace,
            "base_space": manager.base_space(),
        }

        # Counts & recent activity (all pure local reads).
        assistant_entries: list[dict[str, Any]] = []
        if identity:
            try:
                assistant_entries = assistant_workspace.entries(identity["id"])
            except (WorkspaceError, OSError):
                assistant_entries = []

        active_plans = sum(
            1 for e in assistant_entries
            if e.get("kind") == "plan" and e.get("status") == "active"
        )
        assistant_memories = sum(
            1 for e in assistant_entries if e.get("kind") == "memory"
        )

        local_memories = 0
        try:
            local_memories += sum(
                len(f.entries()) for f in manager.bounded_memory.files()
            )
        except Exception:
            pass
        try:
            local_memories += len(manager.personal_memory_list())
        except Exception:
            pass

        automations = []
        try:
            automations = list(manager.task_store.list())
        except Exception:
            automations = []
        active_automations = sum(1 for t in automations if getattr(t, "enabled", False))

        pending_inbox = 0
        try:
            pending_items = manager.inbox.list(state="pending")
            for item in pending_items:
                sid = getattr(item, "session_id", "") or ""
                if sid:
                    try:
                        access.check(sid, lease if ctx_header else None)
                    except AssistantIdentityError:
                        continue
                pending_inbox += 1
        except Exception:
            pending_inbox = 0

        active_projects = 0
        try:
            overview = manager.projects_overview(include_archived=False)
            active_projects = len((overview or {}).get("projects") or [])
        except Exception:
            active_projects = 0

        paired_devices = 0
        try:
            paired_devices = len(manager.devices.active_devices())
        except Exception:
            paired_devices = 0

        recent_candidates: list[tuple[float, dict[str, Any]]] = []
        owner_id = identity["id"] if identity else None

        for entry in assistant_entries:
            if entry.get("kind") != "plan":
                continue
            title = (entry.get("title") or "").strip()
            if not title:
                continue
            ts = entry.get("updated_at") or entry.get("created_at")
            recent_candidates.append((
                _sort_ts(ts),
                {
                    "id": str(entry.get("id") or ""),
                    "kind": "plan",
                    "title": title,
                    "status": str(entry.get("status") or "active"),
                    "updated_at": ts,
                },
            ))

        try:
            for row in manager.list_sessions():
                if row.get("archived"):
                    continue
                row_asst = row.get("assistant_id")
                if row_asst and row_asst != owner_id:
                    continue
                if not row.get("messages") and not manager.is_running(row["session_id"]):
                    continue
                title = (row.get("title") or "").strip()
                if not title:
                    continue
                ts = row.get("updated_at")
                recent_candidates.append((
                    _sort_ts(ts),
                    {
                        "id": str(row["session_id"]),
                        "kind": "session",
                        "title": title,
                        "status": "running" if manager.is_running(row["session_id"]) else "idle",
                        "updated_at": ts,
                    },
                ))
        except Exception:
            pass

        for task in automations:
            title = (getattr(task, "title", "") or "").strip()
            if not title:
                continue
            ts = getattr(task, "last_run", None) or getattr(task, "updated_at", None) or getattr(task, "created_at", None)
            recent_candidates.append((
                _sort_ts(ts),
                {
                    "id": str(getattr(task, "id", "")),
                    "kind": "automation",
                    "title": title,
                    "status": str(getattr(task, "last_status", None) or ("enabled" if getattr(task, "enabled", False) else "paused")),
                    "updated_at": ts,
                },
            ))

        recent_candidates.sort(key=lambda pair: pair[0], reverse=True)
        recent_activity = [item for _, item in recent_candidates[:5]]

        return {
            "ok": True,
            "identity": identity,
            "local_mode": local_mode,
            "authenticated": authenticated,
            "machine": machine,
            "model": model_info,
            "workspace": workspace_info,
            "counts": {
                "active_plans": active_plans,
                "assistant_memories": assistant_memories,
                "local_memories": local_memories,
                "active_automations": active_automations,
                "pending_inbox": pending_inbox,
                "active_projects": active_projects,
                "paired_devices": paired_devices,
            },
            "recent_activity": recent_activity,
        }

    @app.post("/v1/super-assistant")
    def super_assistant_name(body: dict):
        return save_super_assistant(body, rename=False)

    @app.patch("/v1/super-assistant")
    def super_assistant_rename(body: dict):
        return save_super_assistant(body, rename=True)

    def save_super_assistant(body: dict, *, rename: bool):
        allowed = {"name", "id", "context"} if rename else {"name", "context"}
        if set(body) - allowed:
            return JSONResponse({"ok": False, "code": "invalid_fields"}, status_code=400)
        try:
            subject = authenticated_subject()
            # Prevent an in-flight naming form from silently naming a different
            # account after sign-out/sign-in. This is a freshness binding, not a
            # client-supplied owner or a replacement for server authentication.
            context = body.get("context")
            lease = access.authenticate(context)
            if lease.subject != subject:
                return JSONResponse({"ok": False, "code": "account_context_changed"}, status_code=409)
            identity = assistant_store.save(subject, body.get("name"), rename=rename, identity_id=body.get("id", ""))
            return {"ok": True, "identity": identity}
        except AssistantIdentityError as exc:
            code = str(exc)
            status = 401 if code == "authentication_required" else 409 if code.startswith("identity_") or code == "account_context_changed" else 400
            return JSONResponse({"ok": False, "code": code}, status_code=status)
        except Exception:
            return JSONResponse({"ok": False, "code": "identity_store_unavailable"}, status_code=503)

    @app.post("/v1/super-assistant/sessions")
    def create_assistant_session(body: dict):
        if set(body) != {"context"}:
            return JSONResponse({"ok": False, "code": "invalid_fields"}, status_code=400)
        try:
            lease = access.authenticate(body["context"])
            identity = assistant_store.get(lease.subject)
            if not identity:
                raise AssistantIdentityError("identity_missing")
            if manager.employees.get(identity["id"]):
                raise AssistantIdentityError("assistant_employee_id_conflict")
            from ..sessions import SessionRecord
            sid = uuid.uuid4().hex
            manager.session_store.create_assistant_session(SessionRecord(
                session_id=sid, workspace=manager._provision_scratch(sid),
                model=manager.model, mode=manager.mode.value, agent="cowork",
                employee_id=identity["id"], assistant_id=identity["id"],
            ))
            return {"ok": True, "session_id": sid, "assistant_id": identity["id"]}
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=409)

    @app.get("/v1/super-assistant/sessions")
    def assistant_sessions():
        lease = request_lease.get()
        if not access.live(lease):
            return JSONResponse({"ok": False, "code": "account_context_changed"}, status_code=403)
        return {"sessions": [r for r in manager.list_sessions() if r.get("assistant_id")]}

    def phone_contact_error(exc):
        code = exc.code if isinstance(exc, TaskRefused) else str(exc)
        if isinstance(exc, OSError):
            code = "assistant_storage_unavailable"
        status = 403 if code in {"account_context_changed", "authentication_required"} else 409
        return JSONResponse({"ok": False, "code": code}, status_code=status)

    @app.get("/v1/super-assistant/devices")
    def assistant_devices(request: Request):
        try:
            return {"ok": True, "devices": access.device_grants.devices_view(request.headers.get("x-assistant-context", ""))}
        except (AssistantIdentityError, OSError) as exc:
            return phone_contact_error(exc)

    @app.api_route("/v1/super-assistant/devices/{device_id}/grant", methods=["POST", "DELETE"])
    def assistant_device_consent(device_id: str, body: dict, request: Request):
        if set(body) != {"revision"} or not isinstance(body["revision"], str):
            return JSONResponse({"ok": False, "code": "invalid_fields"}, status_code=400)
        try:
            device = access.device_grants.change_observed(device_id, request.headers.get("x-assistant-context", ""),
                body["revision"], revoke=request.method == "DELETE")
            return {"ok": True, "device": device}
        except (AssistantIdentityError, OSError) as exc:
            return phone_contact_error(exc)

    @app.get("/v1/super-assistant/tasks")
    def assistant_phone_tasks(device_id: str):
        try:
            return {"ok": True, "tasks": manager.assistant_phone_tasks(device_id)}
        except (AssistantIdentityError, OSError) as exc:
            return phone_contact_error(exc)

    @app.post("/v1/super-assistant/tasks")
    async def assistant_desktop_task(body: dict, request: Request):
        if set(body) != {"device_id", "revision", "task_id", "text"} or any(not isinstance(value, str) for value in body.values()):
            return JSONResponse({"ok": False, "code": "invalid_fields"}, status_code=400)
        try:
            return await manager.create_assistant_desktop_task(
                context=request.headers.get("x-assistant-context", ""), **body)
        except (AssistantIdentityError, TaskRefused, OSError) as exc:
            return phone_contact_error(exc)

    # -- employee roster (阶段 1 ② GUI read surface) -----------------------------
    @app.get("/v1/employees")
    def employees(include_archived: bool = False) -> dict[str, Any]:
        """The roster: name, persona/role, workspace, pinned model, channels, archive state.

        Read-only on purpose (阶段 1 ②): creating and editing an employee stays on the CLI
        (`python -m coworker.employees …`) until a write surface is specified. ``attention``
        and ``liveness`` are the server's own session signals — the GUI derives neither.
        """
        return manager.employee_roster(include_archived=include_archived)

    @app.get("/v1/employees/{employee_id}")
    def employee_detail(employee_id: str, runs: int = 10) -> dict[str, Any]:
        """One employee: base facts, its routines with the newest run, and its pending items."""
        return manager.employee_detail(employee_id, runs=runs)

    # R4 first slice (2026-09-25): the roster page needs to *create*, not only read. The write
    # surface was missing while `EmployeeStore.create` — the very function the CLI calls — already
    # existed, so this route is a thin seam over it: same validation, same id-slugging, same store,
    # no second implementation that could drift from `python -m coworker.employees create`.
    @app.post("/v1/employees")
    async def create_employee(request: Request) -> JSONResponse:
        """Create one employee from the roster page; refusals come back as a sentence."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "请填写员工信息（姓名与 persona）"},
                                status_code=400)
        try:
            employee = manager.employees.create(dict(body))
        except Exception as exc:  # noqa: BLE001 — the page must read *why*, never a blank click
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "employee": {"id": employee.id, "name": employee.name,
                                                      "persona": employee.persona}})

    # -- 项目（B3 左栏读面：一次 GET 喂两个视图） --------------------------------
    #
    # 只读，而且**故意只有一个端点**：`/v1/projects` 同时返回「按项目」（项目 → 成员）与
    # 「我的团队」（聚合行 + 常驻员工）。两个视图各拉一次就会各自有一份缓存，"同一批事实
    # 两种算法"的漂移就是这样开始的（B3 §3 的同源判据）。
    @app.get("/v1/projects")
    def projects(include_archived: bool = False, key: str = "domain") -> dict[str, Any]:
        """项目列表 + 成员行 + 团队聚合行 + 跨项目的「需要你」总数。

        成员行带的是**角色徽标 / 状态 / 进度 / 产物数**（B3 §1），全部由服务端从项目文件
        算出；GUI 不发明任何数字，也不自己聚合。
        """
        return manager.projects_overview(include_archived=include_archived, key=key)

    # 三个库（B5）。**必须声明在 `/v1/projects/{project_id}` 之前**：Starlette 按注册顺序匹配，
    # 排在后面的话 `/v1/projects/library` 会被当成一个叫 "library" 的项目 id。
    @app.get("/v1/projects/library")
    def project_library() -> dict[str, Any]:
        """模板库 / 岗位库 / 判据库一览（判据每条都带确定判定形态）。"""
        return manager.project_library()

    @app.get("/v1/projects/{project_id}")
    def project_detail(project_id: str) -> dict[str, Any]:
        """一个项目的作战图：成员行、任务计数、产物数与「需要你」。未知 id 报 ``ok:false``。"""
        return manager.project_detail(project_id)

    # ── 员工的三件事（W3 后端半边，2026-09-27）：**加 / 改 / 删（软删＝归档，可恢复）** ──────
    #
    # 沿用既有两条约定，不另发明一套：① **只走用户通道**（`/v1` 侧车 token；没有 agent 工具包着它）；
    # ② 拒绝的形状与 `/continue` 同款——**人话进 `error`、机器码进 `code`、状态码由码决定**。
    # 守卫在**服务端**（`ProjectService.archive_member`／`update_member`）：手上有活正在跑 ⇒ 拒；
    # 归档过的人不能再改；未知岗位 ⇒ 拒。删＝**软删**：身份/产物/事件都留着，只是 `archived=True`。
    MEMBER_WRITE_STATUS = {
        "member_missing": 404,
        "member_busy": 409,
        "member_archived": 409,
        # **F-23（2026-09-27）**：同一项目里重名 ⇒ 冲突（409），不是"参数不对"（400）。
        "member_name_taken": 409,
        "member_name_invalid": 400,
        "member_role_unknown": 400,
        # **W25 前置（2026-09-27 第 68 回合）**：暂停／恢复／立即停的稳定 code ⇒ HTTP 状态。
        # 一律 409：**不是参数不对**，是"对象自己现在的状态与这次请求冲突"（与上面 member_* 同一分类规则）。
        "project_archived": 409,
        "project_not_archived": 409,
        "project_not_paused": 409,
        "project_not_running": 409,
        "project_running": 409,
        "project_worktree_unmerged": 409,
        "project_run_unavailable": 409,
        "project_missing": 404,
        "project_workspace_missing": 404,
        "project_title_invalid": 400,
        "project_pinned_invalid": 400,
        "project_update_empty": 400,
        "project_revision_conflict": 409,
        "project_contract_task_changed": 409,
        "project_contract_closed": 409,
        "assistant_project_unavailable": 403,
        "assistant_project_execution_not_enabled": 403,
        "assistant_project_state_write_refused": 409,
        "assistant_project_run_unavailable": 409,
    }

    def member_refusal(exc: Exception) -> JSONResponse:
        raw = str(getattr(exc, "args", [""])[0] or exc)
        code = raw.split("：")[0].split(":")[0].strip()
        human = raw.split("：", 1)[1].strip() if "：" in raw else raw
        return JSONResponse({"ok": False, "error": human, "code": code},
                            status_code=MEMBER_WRITE_STATUS.get(code, 400))

    @app.patch("/v1/projects/{project_id}")
    def project_update_metadata(project_id: str, body: dict | None = None) -> Any:
        """用户整理项目元信息：重命名（title）与置顶（pinned）；普通与超级助手项目均放行。"""
        from ..projects import ProjectError

        payload = body or {}
        title = payload["title"] if "title" in payload else None
        pinned = payload["pinned"] if "pinned" in payload else None
        try:
            return manager.update_project_metadata(project_id, title=title, pinned=pinned)
        except ProjectError as exc:
            return member_refusal(exc)

    @app.post("/v1/projects/{project_id}/archive")
    def project_archive(project_id: str) -> Any:
        """归档项目（绝不删文件）；有运行中任务时拒。"""
        from ..projects import ProjectError

        try:
            return manager.archive_project(project_id)
        except ProjectError as exc:
            return member_refusal(exc)

    @app.post("/v1/projects/{project_id}/unarchive")
    def project_unarchive(project_id: str) -> Any:
        """取消归档（恢复项目到活跃列表）。"""
        from ..projects import ProjectError

        try:
            return manager.unarchive_project(project_id)
        except ProjectError as exc:
            return member_refusal(exc)

    @app.delete("/v1/projects/{project_id}")
    def project_delete(project_id: str) -> Any:
        """移除项目控制面记录及项目专属会话/审批/衍生记忆；铁律：绝不删除工作目录中的任何文件。"""
        from ..projects import ProjectError

        try:
            return manager.delete_project(project_id)
        except ProjectError as exc:
            return member_refusal(exc)

    @app.post("/v1/projects/{project_id}/workspace/reveal")
    def project_workspace_reveal(project_id: str) -> Any:
        """在系统文件管理器（Finder / Explorer / xdg-open）中打开项目工作目录。"""
        from ..projects import ProjectError

        try:
            result = manager.reveal_project_workspace(project_id)
        except ProjectError as exc:
            return member_refusal(exc)
        if not result.get("ok"):
            return JSONResponse(result, status_code=500)
        return result

    @app.patch("/v1/projects/{project_id}/contract")
    def project_contract_update(project_id: str, body: dict | None = None) -> Any:
        """Confirm changes to the current requirements of an ordinary project in the user channel."""
        from ..projects import ProjectError

        try:
            project, changed = manager.project_service().update_contract(project_id, body or {})
        except ProjectError as exc:
            return member_refusal(exc)
        if changed:
            manager.notify_data_changed("projects")
        return {"ok": True, "changed": changed, "revision": project.revision}

    @app.post("/v1/projects/{project_id}/members")
    def project_member_add(project_id: str, body: dict | None = None) -> Any:
        """加一个成员（复用 `ProjectService.add_member` 的四道闸门，不复制判定）。"""
        from ..projects import ProjectError

        payload = body or {}
        service = manager.project_service()
        try:
            result = service.add_member(
                project_id,
                name=str(payload.get("name", "")),
                role_id=str(payload.get("role_id", "")),
                domain=str(payload.get("domain", "")),
                tags=payload.get("tags") or (),
                skills=payload.get("skills") or (),
                criteria=payload.get("criteria") or (),
                reports_to=str(payload.get("reports_to", "")),
                force_new=payload.get("force_new") is True,
            )
        except ProjectError as exc:
            return member_refusal(exc)
        return {"ok": True, "agent": result["agent"].to_dict(),
                "assignment": result["assignment"].to_dict(),
                "matched_resident": result["matched_resident"], "queued": result["queued"]}

    @app.patch("/v1/projects/{project_id}/members/{agent_id}")
    def project_member_update(project_id: str, agent_id: str, body: dict | None = None) -> Any:
        """改一个成员＝**部分更新**：只改给到的字段（今天认 `name` ／ `role_id`），没给的不动。"""
        from ..projects import ProjectError

        payload = body or {}
        # **只有显式给到才改**：用 `in` 判存在，缺省不是"改成空"。
        name = str(payload["name"]) if "name" in payload else None
        role_id = str(payload["role_id"]) if "role_id" in payload else None
        try:
            result = manager.project_service().update_member(
                project_id, agent_id, name=name, role_id=role_id,
            )
        except ProjectError as exc:
            return member_refusal(exc)
        return {"ok": True, "agent": result["agent"].to_dict(), "changed": result["changed"]}

    @app.delete("/v1/projects/{project_id}/members/{agent_id}")
    def project_member_archive(project_id: str, agent_id: str, body: dict | None = None) -> Any:
        """移出一个成员＝**软删（归档，可恢复）**；名下有活在跑 ⇒ 拒（4xx＋原因），状态一个字节不改。"""
        from ..projects import ProjectError

        payload = body or {}
        try:
            result = manager.project_service().archive_member(
                project_id, agent_id, reason=str(payload.get("reason", "")),
            )
        except ProjectError as exc:
            return member_refusal(exc)
        return {"ok": True, "agent": result["agent"].to_dict(),
                "unassigned_tasks": result["unassigned_tasks"], "reason": result["reason"]}

    # ── **W25 的两种停止（动作那一半）**：项目级 / 员工级 / 「立即停」────────────────────
    #
    # 2026-09-27 第 68 回合。三条语义（Owner 点名，**一行不放宽**）：
    #   ① **暂停 ≠ 崩溃**：`status=paused` 是**显式用户意图**，不是错误态 —— 上游读它是
    #      `PROJECT_PAUSED`／「已暂停」（409），不是 5xx；
    #   ② **暂停 ≠ 归档**：归档另有那一支（`archived`），暂停的项目**仍在列表里**；
    #   ③ **暂停不清数据、不撤身份、不删产物、不自动通过未答审批** —— 服务端那几个方法
    #      只写 `status` ＋ 三件审计信息（项目级）或 `assignment.status`（员工级）。
    #
    # 形状沿用邻居那三条成员路由：**人话进 `error`、机器码进 `code`、状态码由码决定**（`member_refusal`）。
    def _member_status(project: Any, agent_id: str) -> str:
        """这个成员在本项目的那条任职状态（**读的就是 `assignment.status`**，不另算一份）。"""

        for assignment in project.assignments:
            if assignment.agent_id == agent_id and assignment.status != "ended":
                return assignment.status
        return "ended"

    @app.post("/v1/projects/{project_id}/pause")
    def project_pause(project_id: str, body: dict | None = None) -> Any:
        """项目级暂停（总指挥面板那一处徽标要的动作）。已归档的项目 ⇒ `project_archived`。"""
        from ..projects import ProjectError

        payload = body or {}
        try:
            project = manager.project_service().pause_project(
                project_id, by=str(payload.get("by", "") or "user"),
                reason=str(payload.get("reason", "") or ""),
            )
        except ProjectError as exc:
            return member_refusal(exc)
        return {"ok": True, "project": {"id": project.id, "status": project.status,
                                        "paused_by": project.paused_by,
                                        "paused_at": project.paused_at,
                                        "paused_reason": project.paused_reason}}

    @app.post("/v1/projects/{project_id}/resume")
    def project_resume(project_id: str, body: dict | None = None) -> Any:
        """恢复＝显式「继续」。**只有暂停的能恢复**（归档不许借这条复活）。"""
        from ..projects import ProjectError

        try:
            project = manager.project_service().resume_project(project_id)
        except ProjectError as exc:
            return member_refusal(exc)
        return {"ok": True, "project": {"id": project.id, "status": project.status,
                                        "paused_by": project.paused_by,
                                        "paused_at": project.paused_at,
                                        "paused_reason": project.paused_reason}}

    @app.post("/v1/projects/{project_id}/members/{agent_id}/pause")
    def project_member_pause(project_id: str, agent_id: str, body: dict | None = None) -> Any:
        """员工级暂停：**只影响这个人**（别人照常领活）；身份/产物/审批一个字节不动。"""
        from ..projects import ProjectError

        payload = body or {}
        try:
            project = manager.project_service().pause_member(
                project_id, agent_id, reason=str(payload.get("reason", "") or ""),
            )
        except ProjectError as exc:
            return member_refusal(exc)
        return {"ok": True, "status": _member_status(project, agent_id)}

    @app.post("/v1/projects/{project_id}/members/{agent_id}/resume")
    def project_member_resume(project_id: str, agent_id: str) -> Any:
        """员工级恢复：这个人重新可以领新活（**只有他被恢复**）。"""
        from ..projects import ProjectError

        try:
            project = manager.project_service().resume_member(project_id, agent_id)
        except ProjectError as exc:
            return member_refusal(exc)
        return {"ok": True, "status": _member_status(project, agent_id)}

    @app.post("/v1/projects/{project_id}/stop")
    async def project_stop(project_id: str, request: Request) -> Any:
        """**立即停**＝中断正在跑的那一轮（Owner：默认停法是"收口点停"，这一条是二次确认后的立即停）。

        复用既有中断那一族语义（见 `manager.interrupt_project_task`）：**标 `interrupted`、
        恢复走显式重试**；项目的 `status` **不改**（中断 ≠ 暂停 ≠ 归档）。没在跑 ⇒ 如实拒绝。
        """
        result = await manager.interrupt_project_task(
            project_id, context=request.headers.get("x-assistant-context", ""),
        )
        if not result.get("ok"):
            return JSONResponse(result, status_code=MEMBER_WRITE_STATUS.get(str(result.get("code")), 409))
        return result

    def project_selection_refusal() -> dict[str, Any]:
        return {
            "ok": False,
            "code": "KDNA_PROJECT_SELECTION_UNSUPPORTED",
            "error": "此入口无法绑定判断。项目和任务均未更改。可在「手机与渠道 → 新建任务」选择判断。",
        }

    # WF-29/WF-16: a refusal the person can act on, in their own words. The machine code stays in
    # the payload (`reason`) so a surface can still branch on it — it is never the visible text.
    CONTINUE_REFUSAL_TEXT = {
        "assistant_project_not_queued": "这个项目还没有可继续的尝试；请在对话里说「接着把它做完」。",
        "assistant_project_not_terminal": "这个项目正在执行中，不用再点一次；等它回报后再决定下一步。",
        "assistant_project_base_changed": "这次点击依据的那一轮已不是最新一轮；请在对话里说「接着把它做完」，我会按最新进展继续。",
        "assistant_project_prior_actions_review_required": "继续之前需要先看过上一轮做过的事；请在对话里说「接着把它做完」。",
        "assistant_project_member_unavailable": "负责这个项目的员工当前不可用；请在对话里说「接着把它做完」，我会重新安排。",
        "assistant_project_session_conflict": "这个项目已有一个进行中的执行；等它结束或先停止它，再继续。",
        "assistant_project_request_already_recorded": "这条续工请求已经执行过，不用重复点击。",
        "assistant_project_execution_not_enabled": "这个项目的执行授权当前没有打开；请在「更多 → 项目持续授权」里确认后再继续。",
        "assistant_project_unavailable": "这个项目当前不可续工；请在对话里说「接着把它做完」，我会重查一次状态。",
    }

    # 候选 2 (Track R·C 第 9 任, 2026-09-26 窗 38): the HTTP status comes from THIS table, never from
    # substrings of the refusal text. Rule: 403 = the caller is not entitled (identity / authority /
    # permit); 409 = the object's or the attempt's own state conflicts with the request. A reworded
    # code can no longer silently move a refusal from one class to the other.
    CONTINUE_REFUSAL_STATUS = {
        "assistant_project_unavailable": 403,                    # owned_authority: origin/owner/assistant chain
        "assistant_project_execution_not_enabled": 403,          # _require_active / protected-project gate
        "assistant_project_not_queued": 409,                     # start(): not active/queued, or already running
        "assistant_project_not_terminal": 409,                   # start(): the task has not settled yet
        "assistant_project_base_changed": 409,                   # start(): base_attempt is no longer the latest run
        "assistant_project_prior_actions_review_required": 409,  # start(): interrupted + not reviewed
        "assistant_project_request_already_recorded": 409,       # start(): this request_id already ran
        "assistant_project_member_unavailable": 409,             # start(): the assignee is not a live member
        "assistant_project_session_conflict": 409,               # start(): the derived session id collided
    }

    @app.post("/v1/projects/{project_id}/continue")
    async def continue_project_task(project_id: str, request: Request) -> JSONResponse:
        """WF-29: the one action that continues a parked project.

        The user's click *is* the explicit decision; the continuation itself runs through the
        existing entry (`manager.start_assistant_project_task` -> AssistantProjectRuntime.start),
        so no new state or approval semantics are introduced here. A refusal keeps the project
        exactly as it was and says why — a click must never look like it did nothing.
        """
        context = request.headers.get("x-assistant-context", "")
        body = {}
        try:
            body = await request.json() if await request.body() else {}
        except ValueError:
            body = {}
        if isinstance(body, dict) and "selection" in body:
            return JSONResponse(project_selection_refusal(), status_code=400)
        task_id = str((body or {}).get("task_id") or "")
        project = None
        if not task_id:
            try:
                project = manager.project_service().store.get(project_id)
                task_id = project.tasks[0].id if getattr(project, "tasks", None) else ""
            except Exception:
                task_id = ""
        if not task_id:
            return JSONResponse({"ok": False, "error": "找不到要续工的任务", "code": "task_not_found"},
                                status_code=404)
        # WF-29 (V2's real-interface run, 2026-09-25): the click used to call the runtime with no
        # continuation, and that entry refuses any task that already ran ("assistant_project_not_queued")
        # — i.e. exactly the parked project the notice is about. A click on a stopped project is a
        # continuation of its latest attempt, and the click itself is the person's explicit decision,
        # so the same durable payload the in-conversation tool builds is built here:
        #   * base_attempt = the latest attempt (never an older one),
        #   * reviewed_prior_actions = True (the click IS the review of the prior actions; recorded
        #     in FINDINGS so V2 re-walks against the stated semantics),
        #   * execution_policy left None (a click never widens or narrows the project's authority).
        continuation = None
        try:
            project = project or manager.project_service().store.get(project_id)
            task = project.task(task_id)
            runs = list(getattr(task, "runs", None) or [])
            status = str(getattr(task, "status", "") or "")
            if runs and status in {"reported", "interrupted"}:
                import hashlib as _hashlib
                latest = str(runs[-1].get("session_id") or "")
                # The runtime calls `assistant_continuation_spec(**continuation)` itself, so this is
                # the constructor payload (the tool path passes the same shape), not a built spec.
                continuation = {
                    "request_id": _hashlib.sha256(
                        f"{context}\0{project_id}\0{task_id}\0{latest}".encode()
                    ).hexdigest(),
                    "base_attempt": latest,
                    "feedback": "用户在项目卡/重启通知上点了「继续这个项目」，要求接着做完。",
                    "reviewed_prior_actions": True,
                }
        except Exception:  # noqa: BLE001 — a lookup problem must not turn into a blank click
            continuation = None
        try:
            result = manager.start_assistant_project_task(context, project_id, task_id,
                                                          continuation=continuation)
        except Exception as exc:  # noqa: BLE001 — the refusal must reach the person, not a blank click
            reason = str(getattr(exc, "args", [""])[0] or exc) or "续工被拒绝"
            # WF-16 family: the person reads a sentence with a way forward, never a raw machine code.
            # The code stays in the payload for machine readers; the next step is the sentence.
            text = CONTINUE_REFUSAL_TEXT.get(reason)
            if text is None:
                # A refusal may arrive as `code` or as `code：more words`. Match by the code part,
                # and never echo a machine code into the visible sentence.
                code_part = str(reason).split("：")[0].split(":")[0].strip()
                text = CONTINUE_REFUSAL_TEXT.get(code_part)
            if text is None:
                looks_like_code = bool(re.fullmatch(r"[a-z][a-z0-9_]{3,}", str(reason).split("：")[0].split(":")[0].strip()))
                text = ("这次点击没能接着做；请在对话里说「接着把它做完」，我会重查一次状态。"
                        if looks_like_code
                        else f"这次点击没能接着做：{reason}。请在对话里说「接着把它做完」。")
            # 候选 2: the same code the sentence was keyed on decides the status; unknown or
            # non-code reasons (a Chinese refusal string) keep the conflict default.
            refusal_code = str(reason).split("：")[0].split(":")[0].strip()
            status = CONTINUE_REFUSAL_STATUS.get(refusal_code, 409)
            # WF-29 (Owner 2026-09-25 口径：失败必须说人话、重载后仍可见): the response alone is not
            # durable — a reload drops it. Put the same sentence on the notice that offered the
            # action, so what the person read survives; display data only, nothing about authority.
            _note_continue_refusal(manager, project_id, task_id, text=text, reason=str(reason))
            return JSONResponse({"ok": False, "error": text, "code": "continue_refused",
                                 "reason": reason},
                                status_code=status)
        return JSONResponse({"ok": True, "started": True, "project_id": project_id, "task_id": task_id})

    @app.post("/v1/projects/{project_id}/members/{member_id}/conversation")
    def project_member_conversation(project_id: str, member_id: str, body: dict | None = None):
        # This endpoint only creates the durable member binding. Literal text and
        # attachment bytes use the ordinary WS validation and durable receipt.
        if body:
            return JSONResponse({"ok": False, "code": "conversation_input_not_accepted",
                                 "error": "请在成员输入框发送消息；初始化入口不接收消息或附件。"}, status_code=400)
        try:
            return manager.project_member_conversation(project_id, member_id)
        except MemberConversationError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": str(exc)}, status_code=exc.status_code)
        except (OSError, ValueError):
            error = MemberConversationError("project_member_conversation_unavailable")
            return JSONResponse({"ok": False, "code": error.code, "error": str(error)}, status_code=500)

    @app.post("/v1/projects/{project_id}/members/{member_id}/messages")
    async def message_project_member(project_id: str, member_id: str, request: Request, body: dict):
        from ..projects import ProjectError

        if set(body) != {"text", "request_key"}:
            return JSONResponse({"ok": False, "code": "project_message_invalid"}, status_code=400)
        try:
            return await manager.assistant_project_runtime.message_from_owner(
                request.headers.get("x-assistant-context", ""), project_id, member_id, body["text"], body["request_key"])
        except AssistantIdentityError:
            return JSONResponse({"ok": False, "code": "account_context_changed"}, status_code=403)
        except ProjectError as exc:
            code = str(exc)
            statuses = {
                "assistant_project_unavailable": 403,
                "assistant_project_member_unavailable": 409,
                "project_message_invalid": 400,
                "project_message_request_invalid": 400,
                "project_message_request_conflict": 409,
            }
            return JSONResponse({"ok": False, "code": code if code in statuses else "project_message_unavailable"},
                                status_code=statuses.get(code, 409))

    # -- 消息（B4 读面：按视角取消息 + 复查记录） --------------------------------
    #
    # 两个都只读。可见性判定**只有一份实现**（`ProjectService.messages_for_viewer`）——
    # 端点不自己写第二套"谁能看"，否则同一批事实两种算法就是下一处漂移（B3 同源判据）。
    @app.get("/v1/projects/{project_id}/messages")
    def project_messages(project_id: str, viewer: str = "owner") -> dict[str, Any]:
        """按视角取消息：``viewer=owner`` 看全部（不产生推送）/ 成员 id 看自己的面。"""
        return manager.project_messages(project_id, viewer)

    @app.get("/v1/projects/{project_id}/reviews")
    def project_reviews(project_id: str) -> dict[str, Any]:
        """复查记录：谁复查了谁的哪件活、独立不独立、依据哪些判据。"""
        return manager.project_reviews(project_id)

    # -- 会话契约（B6 / 17o）：会话成为**服务端一等公民**，多宿主共用同一份契约 ----------
    #
    # 为什么挂在 `/v1/projects/{id}/sessions` 而不是 `/v1/sessions`：`/v1/sessions` 已经是
    # **桌面自己的对话会话**（ConversationStore）。对象模型里"会话"是"某个 Agent 在某个项目
    # 里的上下文载体"，它属于一个项目、绑在一个成员上——所以路径也这么写，两条概念不共用
    # 一个名字，也不共用一份存储。
    #
    # 三个口径从这里开始就是结构事实，而不是约定：
    #   ① `session_id` 不可变（`s<12 hex>`），绑定（项目 / 成员 / 契约 / 宿主 / 水位）创建后
    #      逐字不可改——改就是 `SESSION_BINDING_MISMATCH`；
    #   ② 事件类型**只有 B4 的五类**（`ask` / `answer` / `dispatch` / `report` / `review`），
    #      追加时 `frm` 由服务端按会话绑定注入，客户端不能声明自己是谁；
    #   ③ 客户端声明契约版本，不匹配 → **具名拒绝**（`CONTRACT_VERSION_MISMATCH`，409），
    #      不静默降级。
    #
    # 事件流的权威**仍只有一份**（项目文件，B1 的 `ProjectStore`）：会话面只是它的一个按
    # `seq` 可续传的投影，可见性判定复用 B4 的 `_message_scope`，没有第二套"谁能看"。
    def _session_refusal(exc: Any) -> JSONResponse:
        """具名拒绝 → 该带的 HTTP 状态码（拒绝的"形状"由 `REFUSAL_HTTP` 单点定义）。"""

        return JSONResponse(exc.to_dict(), status_code=exc.http_status)

    @app.post("/v1/projects/{project_id}/sessions")
    def project_session_create(project_id: str, body: dict) -> Any:
        """开一个会话：`{agent_id, viewer, contract, host?, by?, title?}`。"""
        from ..projects import SessionRefusal

        try:
            return manager.project_session_create(
                project_id,
                agent_id=str(body.get("agent_id", "")),
                viewer=str(body.get("viewer", "")),
                contract=str(body.get("contract", "")),
                host=str(body.get("host", "desktop")),
                by=str(body.get("by", "user")),
                title=str(body.get("title", "")),
            )
        except SessionRefusal as exc:
            return _session_refusal(exc)

    @app.get("/v1/projects/{project_id}/sessions")
    def project_sessions(project_id: str, viewer: str = "owner", contract: str = "") -> Any:
        """一个项目里现有的会话（只读）。契约版本走查询参数，便于任何 HTTP 宿主使用。"""
        from ..projects import SessionRefusal

        try:
            return manager.project_sessions(project_id, viewer=viewer, contract=contract)
        except SessionRefusal as exc:
            return _session_refusal(exc)

    @app.get("/v1/projects/{project_id}/sessions/{session_id}")
    def project_session_detail(
        project_id: str, session_id: str, viewer: str = "owner", contract: str = ""
    ) -> Any:
        """会话描述符：身份 / 绑定 / 生命周期 / 水位（只读）。"""
        from ..projects import SessionRefusal

        try:
            return manager.project_session_detail(
                project_id, session_id, viewer=viewer, contract=contract
            )
        except SessionRefusal as exc:
            return _session_refusal(exc)

    @app.post("/v1/projects/{project_id}/sessions/{session_id}/messages")
    def project_session_append(project_id: str, session_id: str, body: dict) -> Any:
        """往会话里追加一条既有五类之一的事件：`{viewer, contract, kind, payload}`。"""
        from ..projects import SessionRefusal

        try:
            return manager.project_session_append(
                project_id, session_id,
                viewer=str(body.get("viewer", "")),
                contract=str(body.get("contract", "")),
                kind=str(body.get("kind", "")),
                payload=body.get("payload") or {},
            )
        except SessionRefusal as exc:
            return _session_refusal(exc)

    @app.get("/v1/projects/{project_id}/sessions/{session_id}/events")
    def project_session_events(
        project_id: str,
        session_id: str,
        viewer: str = "owner",
        contract: str = "",
        after: Optional[int] = None,
        snapshot: bool = False,
        require_contiguous: bool = False,
    ) -> Any:
        """订阅 / 续传：`after` 之后的事件。能重放给重放，不连续只给快照（形态具名）。"""
        from ..projects import SessionRefusal

        try:
            return manager.project_session_events(
                project_id, session_id, viewer=viewer, contract=contract, after=after,
                snapshot=snapshot, require_contiguous=require_contiguous,
            )
        except SessionRefusal as exc:
            return _session_refusal(exc)

    @app.post("/v1/projects/{project_id}/sessions/{session_id}/close")
    def project_session_close(project_id: str, session_id: str, body: dict | None = None) -> Any:
        """关闭会话（幂等）：不再接受追加，但读得到——留痕要留完整。"""
        from ..projects import SessionRefusal

        payload = body or {}
        try:
            return manager.project_session_close(
                project_id, session_id,
                viewer=str(payload.get("viewer", "")),
                contract=str(payload.get("contract", "")),
                reason=str(payload.get("reason", "")),
            )
        except SessionRefusal as exc:
            return _session_refusal(exc)

    @app.post("/v1/projects/{project_id}/sessions/{session_id}/archive")
    def project_session_archive(project_id: str, session_id: str, body: dict | None = None) -> Any:
        """归档会话（终态，**归档不删**）：会话记录与它写过的消息都还在，可查。"""
        from ..projects import SessionRefusal

        payload = body or {}
        try:
            return manager.project_session_archive(
                project_id, session_id,
                viewer=str(payload.get("viewer", "")),
                contract=str(payload.get("contract", "")),
            )
        except SessionRefusal as exc:
            return _session_refusal(exc)

    # -- 三个库 + "一句需求起项目" + 作战图 + 需要你（B5） ---------------------------
    #
    # 读面（库 / 作战图 / 需要你）**不写状态**；写面只有三条：plan（草稿）→ confirm（人批一次）
    # → apply（落成项目）。apply **要求计划已经被确认过**：没确认就 `ok:false`，不静默落项目。
    @app.get("/v1/needs-you")
    def needs_you() -> dict[str, Any]:
        """跨项目的"需要你"四态聚合：running 的项目不产生任何投递。"""
        return manager.needs_you_overview()

    @app.get("/v1/projects/{project_id}/battle-map")
    def project_battle_map(project_id: str) -> dict[str, Any]:
        """作战图：谁在跑 / 卡在哪 / 产物在哪 / 谁签的字 / 下一步等谁。"""
        return manager.project_battle_map(project_id)

    @app.post("/v1/projects/plan")
    def project_plan(body: dict) -> dict[str, Any]:
        """一句需求 → 计划草稿。**它不建项目**（建项目是 apply 的事，且要先确认）。"""
        if "selection" in body:
            return project_selection_refusal()
        return manager.project_plan(
            str(body.get("requirement", "")),
            workspace=str(body.get("workspace", "")),
            template_id=str(body.get("template_id", "")),
            owner=str(body.get("owner", "")),
            # 用户给的名字（三步向导第 1 步）：非空 ⇒ 它就是项目名；空 ⇒ 后端照旧用模板标题。
            title=str(body.get("title", "")),
            employees=body.get("employees"),
            custom_role=body.get("custom_role", ""),
        )

    @app.post("/v1/projects/plans/{plan_id}/confirm")
    def project_plan_confirm(plan_id: str, body: dict | None = None) -> dict[str, Any]:
        """一次确认（只有用户能批）。确认之后到验收之间不再需要人介入。"""
        if "selection" in (body or {}):
            return project_selection_refusal()
        return manager.project_plan_confirm(
            plan_id, approved_by=str((body or {}).get("approved_by", "user"))
        )

    @app.post("/v1/projects/plans/{plan_id}/apply")
    def project_plan_apply(plan_id: str, body: dict | None = None) -> dict[str, Any]:
        """把已确认的计划落成对象模型里的项目 / 任职 / 任务。未确认 → ``ok:false``。"""
        if "selection" in (body or {}):
            return project_selection_refusal()
        return manager.project_plan_apply(plan_id)

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/followups")
    def project_task_followup(project_id: str, task_id: str, body: dict) -> dict[str, Any]:
        """Authenticated user HTTP channel only; body cannot supply host authors/permits."""
        from ..projects import ProjectError
        if "selection" in body:
            return project_selection_refusal()
        required = {"kind", "request_id", "source_attempt", "source_report_sha256", "artifact_ids", "assignee"}
        allowed = required | {"feedback", "supplemental_paths", "target_plan_task_id"}
        if (not isinstance(body, dict) or set(body) - allowed or not required.issubset(body)
                or ("target_plan_task_id" in body and not isinstance(body["target_plan_task_id"], str))):
            return {"ok": False, "error": "project_followup_request_invalid"}
        try:
            result = manager.project_service().create_followup(
                project_id, task_id, kind=body["kind"], request_id=body["request_id"],
                source_attempt=body["source_attempt"], source_report_sha256=body["source_report_sha256"],
                artifact_ids=body["artifact_ids"], assignee=body["assignee"],
                feedback=body.get("feedback", ""), supplemental_paths=body.get("supplemental_paths", []),
                target_plan_task_id=body.get("target_plan_task_id"))
        except ProjectError as exc:
            code = str(exc)
            messages = {
                "project_followup_request_invalid": "请完整选择操作、来源成果和接手成员；修改还需要填写反馈。",
                "project_followup_request_conflict": "这次创建请求已用于不同内容，请刷新来源后重新创建。",
                "project_followup_target_changed": "所选计划任务或接手成员已变化，请刷新后重新选择。",
                "project_followup_source_changed": "来源报告已变化，请重新打开并选择这份已交付成果。",
                "project_followup_source_unverified": "这份成果缺少完整的作者、执行或登记记录，暂不能创建版本绑定任务。",
                "project_followup_author_conflict": "来源报告的作者与执行或产物记录不一致，请先核查来源。",
                "project_followup_artifact_missing": "选中的登记成果已无法找到，请刷新后重新选择。",
                "project_followup_artifact_not_in_report": "选中的文件不属于这次交付，请重新选择登记成果。",
                "project_followup_artifact_provenance_invalid": "选中成果的来源记录无法核实，请先检查原交付。",
                "project_followup_snapshot_changed": "选中成果的登记快照已变化或无法读取，本次未创建任务。",
                "project_followup_member_unavailable": "接手成员当前没有有效任职，请重新选择在岗成员。",
                "project_followup_independent_member_required": "请选择另一位成员；原作者或同一员工的分身不能作为独立检查人。",
                "project_followup_supplemental_changed": "补充材料在确认期间已变化，请检查材料后重新创建。",
                "project_followup_assistant_denied": "助手管理的项目请使用它已有的专属执行入口。",
                "assistant_project_input_sensitive_path": "补充材料包含受保护的路径，请仅选择本次所需的普通项目文件。",
                "assistant_project_input_outside_source": "补充材料必须是项目工作目录内的明确文件，不能越界或使用链接。",
                "assistant_project_input_unavailable": "补充材料缺失、已变化或是链接，请检查后重新选择。",
                "assistant_project_input_limit": "补充材料超过本次任务的大小限制，请减少所选文件。",
                "project_followup_workspace_changed": "受控输入目录已变化，请核查本机项目状态后重试。",
                # Creation refusals only: runtime checks may follow a durable
                # claim and must not inherit statements about a new task.
                "project_followup_instructions_missing": "所选版本的任务说明记录不完整，本次未创建新任务。",
                "project_followup_instructions_changed": "所选版本的任务说明来源无法核实，本次未创建新任务，请先核对来源记录。",
                "project_followup_instructions_invalid": "项目中的任务说明来源记录无法核实，本次未创建新任务，请先核对来源记录。",
                "project_followup_instructions_limit": "所选版本的任务说明历史超过当前处理上限，本次未创建新任务。",
                "project_followup_requirements_missing": "所选版本的补充要求记录不完整，本次未创建新任务。",
                "project_followup_requirements_changed": "所选版本的补充要求来源无法核实，本次未创建新任务，请先核对来源记录。",
                "project_followup_requirements_invalid": "项目中的补充要求来源记录无法核实，本次未创建新任务，请先核对来源记录。",
                "project_followup_requirements_conflict": "项目中的补充要求来源记录存在冲突，本次未创建新任务，请先核对来源记录。",
                "project_followup_requirements_cycle": "所选版本的补充要求关联链重复或过长，本次未创建新任务，请先核对来源记录。",
                "project_followup_requirements_limit": "项目中的补充要求超过当前处理上限，本次未创建新任务。",
                "project_followup_source_check_unavailable": "当前无法核对补充要求来源，本次未创建新任务。",
                "task_supplement_invalid": "项目中的任务补充要求记录无法核实，本次未创建新任务，请先核对来源记录。",
                "task_supplement_duplicate": "项目中的任务补充要求记录存在重复，本次未创建新任务，请先核对来源记录。",
                "task_supplement_limit": "项目中的任务补充要求超过当前处理上限，本次未创建新任务。",
                "task_supplement_plain_text_source_required": "所选版本的补充要求来源无法核实，本次未创建新任务，请先核对来源记录。",
                "task_supplement_source_changed": "所选版本的补充要求来源已变化或无法核实，本次未创建新任务，请先核对来源记录。",
            }
            return {"ok": False, "code": code, "error": messages.get(code, code)}
        manager.notify_data_changed("projects")
        return {"ok": True, "task": result["task"].to_dict(), "idempotent": result["idempotent"],
                "source_report_sha256": result["task"].followup["source_report_sha256"]}

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/deliveries/{artifact_id}/decision")
    def project_owner_delivery_decision(project_id: str, task_id: str, artifact_id: str,
                                        body: dict, request: Request) -> JSONResponse:
        """Authenticated user entry. Exact report and artifact identity are checked again at save."""
        from .. import account_wall
        from ..projects import ProjectError
        from ..projects.owner_delivery import decide_owner_delivery

        def authority():
            if not account_wall.wall_enabled():
                return None
            subject = access.refresh()
            if not subject:
                raise AssistantIdentityError("authentication_required")
            if request.headers.get("x-assistant-context") and not access.live(request_lease.get()):
                raise AssistantIdentityError("account_context_changed")
            return subject, access.runtime_epoch

        try:
            protected_commit = None
            if manager._project_store_for_read().protected(project_id):
                authorize, protected_commit = manager.assistant_project_runtime.owner_delivery_authorization(
                    request_lease.get(), project_id
                )
            else:
                observed = authority()

                def authorize():
                    if authority() != observed:
                        raise AssistantIdentityError("account_context_changed")

            result = decide_owner_delivery(manager.project_service(), project_id, task_id, artifact_id,
                                           payload=body, authorize=authorize, protected_commit=protected_commit)
        except AssistantIdentityError as exc:
            return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        except ProjectError as exc:
            code = str(exc)
            status = {"project_owner_delivery_invalid": 400, "project_owner_delivery_forbidden": 403}.get(code, 409)
            if not code.startswith("project_owner_delivery_"):
                code = "project_owner_delivery_changed"
            return JSONResponse({"ok": False, "code": code}, status_code=status)
        except OSError:
            return JSONResponse({"ok": False, "code": "project_owner_delivery_unconfirmed"}, status_code=503)
        if not result["idempotent"]:
            manager.notify_data_changed("projects")
        return JSONResponse({"ok": True, **result})

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/run")
    async def project_task_run(project_id: str, task_id: str, body: dict | None = None) -> dict[str, Any]:
        """把一件排队中的项目任务接到真实执行器上跑一轮（M1-3 接缝）。

        幂等：任务不在排队时返回 ``run_once:false``，不重复派发；执行权限/审批沿用引擎
        自身漏斗（Unattended 会话的审批进 Inbox），本端点不另开第二条权限路径。
        轮询同一任务可见 `battle-map` / `projects` 状态推进到 ``reported``。
        selection 只授权单次读取，必须带界面读到的 expected_assignee 和 expected_attempt。
        """
        payload = body or {}
        judgment = {}
        if "selection" in payload:
            judgment["judgment_request"] = {
                "selection": payload["selection"],
                "expected_assignee": payload.get("expected_assignee"),
                "expected_attempt": payload.get("expected_attempt"),
            }
        return await manager.run_project_task(
            project_id,
            task_id,
            frm=str(payload.get("frm", "") or ""),
            workspace=str(payload.get("workspace", "") or "") or None,
            # **第 33 回合**：`chain=true` ＝"这条链已经开工"（并运行／让他开始做）⇒ 收口后**服务端**
            # 接着派下一件；不传（旧详情页「执行」／单测直接调用）⇒ 只跑点名那一件（原语义）。
            chain=bool(payload.get("chain")),
            **judgment,
        )

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/retry")
    def project_task_retry(project_id: str, task_id: str, body: dict | None = None) -> dict[str, Any]:
        """Explicit user recovery only; retry authorization itself does not run the task."""
        from ..projects import ProjectError

        payload = body or {}
        if "selection" in payload:
            return project_selection_refusal()
        # Values must be supplied by the observed task, including "" for no runs.
        # Never coerce missing/null/numeric identity into a confirmation of live state.
        if (not isinstance(payload.get("expected_attempt"), str)
                or not isinstance(payload.get("expected_assignee"), str)):
            return {"ok": False, "error": "重试确认缺少执行记录或接手人，请刷新任务后重新确认"}
        try:
            task = manager.project_service().retry_interrupted_task(
                project_id, task_id, decided_by=str(payload.get("decided_by", "")),
                acknowledge_possible_side_effects=payload.get("acknowledge_possible_side_effects") is True,
                expected_attempt=payload["expected_attempt"],
                expected_assignee=payload["expected_assignee"],
            )
        except ProjectError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "task": task.to_dict(), "run_once": False}

    @app.post("/v1/projects/{project_id}/tasks/{task_id}/handoff")
    def project_task_handoff(project_id: str, task_id: str, body: dict | None = None) -> dict[str, Any]:
        """User-initiated only: hand a **non-running** task to another member (G5 v1).

        Same funnel as the neighbouring project routes — the user channel (the ``/v1`` sidecar token)
        plus the existing ``decided_by == "user"`` convention that :meth:`retry_interrupted_task`
        already uses; **no agent tool wraps this route**, so a model cannot re-dispatch work on its
        own. ``decided_by`` is the caller's own statement, not an authenticated subject (the same
        shape the retry route has had); what makes this user-only is the channel and the absence of a
        tool, not a name in the body.
        """
        from ..projects import ProjectError

        payload = body or {}
        if "selection" in payload:
            return project_selection_refusal()
        try:
            task = manager.project_service().handoff_task(
                project_id, task_id,
                to=str(payload.get("to", "") or ""),
                decided_by=str(payload.get("decided_by", "") or ""),
                reason=str(payload.get("reason", "") or ""),
            )
        except ProjectError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "task": task.to_dict(), "run_once": False}

    @app.get("/v1/inbox")
    def inbox(request: Request, session_id: str = "", state: str = "", include_owned_projects: bool = False) -> dict[str, Any]:
        from dataclasses import asdict

        # The cross-session Inbox list shows only Unattended (inbox-visibility) items; a per-session
        # query returns inline ones too, so the answer-in-context card sees parked attended prompts.
        items = manager.inbox.list(
            session_id=session_id or None,
            state=state or None,
            visibility=None if session_id else VIS_INBOX,
        )
        if include_owned_projects:
            sessions = manager.assistant_project_inbox_sessions(session_id)
            request.scope["assistant_inbox_source"] = session_id
            items.extend(i for i in manager.inbox.list(state=state or None) if i.session_id in sessions)
            items.sort(key=lambda item: item.created_at)
        # Enrich with the originating session's context so the Inbox is self-contained — the
        # "go to session" chip needs title/agent/workspace without depending on a (possibly stale)
        # client-side session list, and can link straight to it.
        out: list[dict[str, Any]] = []
        for i in items:
            d = asdict(i)
            rec = manager.session_store.load(i.session_id)
            navigation = manager.assistant_task_navigation(i.session_id)
            if (
                not navigation
                and rec is None
                and not session_id
                and i.state == "pending"
                and i.session_id not in manager._engines
            ):
                # Lazy cleanup for legacy orphans (sessions deleted before delete_session
                # started closing their items): an orphaned prompt can never be answered.
                # A LIVE engine without a record yet (brand-new session, first turn still
                # running) is NOT an orphan — hence the engine guard.
                manager.inbox.resolve_session(i.session_id)
                continue
            d["session_title"] = (rec.title if rec else None) or i.session_id
            d["session_agent"] = rec.agent if rec else None
            d["session_workspace"] = rec.workspace if rec else None
            d["session_exists"] = rec is not None
            d.update(navigation)
            d.update(manager.assistant_inbox_result(i, navigation))
            out.append(d)
        return {"items": out}

    @app.post("/v1/inbox/{item_id}/resolve")
    async def resolve_inbox_item(item_id: str, body: dict) -> dict[str, Any]:
        from ..projects import ProjectError
        # Idempotent + first-responder-wins: ok=False means it was already resolved elsewhere.
        # Routes through resolve_inbox so a restart-orphaned prompt durably resumes its turn.
        try:
            ok = await manager.resolve_inbox(
                item_id, str(body.get("resolution", "deny")), via="in-app"
            )
        except MemberConversationError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": str(exc)}, status_code=exc.status_code)
        except (TaskRefused, ProjectError) as exc:
            return JSONResponse({"ok": False, "code": getattr(exc, "code", str(exc)),
                                 "error": "此事项当前无法回答，请返回原任务查看实际状态。"}, status_code=409)
        manager.notify_data_changed("inbox")
        return {"ok": ok}

    @app.post("/v1/inbox/{item_id}/redeliver")
    async def redeliver_inbox_item(item_id: str) -> dict[str, Any]:
        # Explicit retry past the transport dedup lock (a recorded failed/unwired attempt
        # otherwise blocks a second automatic send). Same rules, same audit trail — a new
        # delivery record is appended, the old one is kept.
        return await manager.redeliver_inbox_item(item_id)

    @app.get("/v1/subscriptions")
    def subscriptions() -> dict[str, Any]:
        # Global view-only list: each (session → channel) subscription, enriched with the session's
        # title/agent and the channel its Inbox routes OUT to (so an inbound/outbound collision on
        # the same channel is visible).
        out: list[dict[str, Any]] = []
        for sub in manager.subscriptions.all():
            rec = manager.session_store.load(sub.session_id)
            agent = rec.agent if rec else ""
            routing = manager._routing_targets(sub.session_id, agent or "cowork")
            out.append(
                {
                    "session_id": sub.session_id,
                    "session_title": (rec.title if rec else None) or sub.session_id,
                    "agent": agent,
                    "channel": sub.channel,
                    # Display name from the channel buffer ("#ocw-test"), when any inbound
                    # message has carried one — the address stays the identifier.
                    "channel_name": manager.channel_buffer.name_for(sub.channel),
                    "routing_target": routing[0] if routing else None,
                    "collision": bool(routing and sub.channel in routing),
                }
            )
        return {"subscriptions": out}

    @app.get("/v1/channels/recent")
    def recent_channels() -> dict[str, Any]:
        # The picker's "recently-seen" source: channels the bot has received messages from.
        return {"channels": manager.channel_buffer.channels()}

    @app.get("/v1/unrouted")
    def unrouted() -> dict[str, Any]:
        # Dead-letter view: inbound messages with no destination + background-turn failures.
        return {"items": manager.unrouted.list()}

    @app.post("/v1/subscriptions")
    def subscribe(body: dict) -> dict[str, Any]:
        from ..subscriptions import resolve_channel

        session_id = str(body.get("session_id", "")).strip()
        access.check(session_id)
        if access.binding(session_id):
            return {"ok": False, "error": "assistant_remote_delivery_not_enabled"}
        raw = str(body.get("channel", ""))
        addr = resolve_channel(raw)
        if not session_id or not addr or ":" not in addr:
            if raw.strip().startswith("#"):
                # A bare #name can't be looked up locally — storing it literally would create a
                # subscription that never matches real traffic (resolve_channel returns "").
                return {
                    "ok": False,
                    "error": "Channel names can't be looked up — paste the channel ID "
                    "(channel name ▸ About) or the channel's Copy-link URL.",
                }
            return {"ok": False, "error": "need a session_id and a channel"}
        manager.subscriptions.subscribe(session_id, addr)
        return {"ok": True, "channel": addr}

    @app.post("/v1/subscriptions/remove")
    def unsubscribe(body: dict) -> dict[str, Any]:
        from ..subscriptions import resolve_channel

        session_id = str(body.get("session_id", "")).strip()
        access.check(session_id)
        if access.binding(session_id):
            return {"ok": False, "error": "assistant_remote_delivery_not_enabled"}
        addr = resolve_channel(str(body.get("channel", "")))
        removed = manager.subscriptions.unsubscribe(session_id, addr)
        return {"ok": True, "removed": removed}

    @app.get("/v1/inbox/reconcile")
    def reconcile_inbox(session_id: str) -> dict[str, Any]:
        # Called when a session resumes attended control (surface pending + recap inline).
        return manager.inbox.reconcile_on_resume(session_id)

    @app.get("/v1/inbox/routing")
    def inbox_routing() -> dict[str, Any]:
        return {"bindings": manager.inbox_routing.bindings()}

    @app.post("/v1/inbox/routing/binding")
    def set_inbox_binding(body: dict) -> dict[str, Any]:
        name = str(body.get("name", "")).strip()
        if not name:
            return {"ok": False, "error": "binding needs a `name`"}
        result = manager.set_inbox_binding(
            name,
            channel=body.get("channel") or None,
            target=str(body.get("target", "")),
        )
        manager.notify_data_changed("inbox")
        return result

    @app.get("/v1/sessions/{session_id}/unattended")
    def get_unattended(session_id: str) -> dict[str, Any]:
        return {"unattended": manager.unattended.is_unattended(session_id)}

    @app.get("/v1/sessions/{session_id}/environment")
    def session_environment(session_id: str, workspace: str = "") -> dict[str, Any]:
        # 阶段 17m: structured git state for the right rail's HUD (环境: workspace / branch /
        # changes as one number per fact). Same commands as the prompt's environment block — this
        # is that block with counts instead of prose, so the two can never disagree.
        from ..environment import git_snapshot

        ws = (
            workspace
            or manager.engine_workspace(session_id)
            or manager.current_workspace
            or ""
        )
        if not ws:
            return {"available": False, "reason": "no workspace bound to this session"}
        return {"available": True, **git_snapshot(ws)}

    @app.get("/v1/background-tasks")
    def background_tasks(session_id: str = "") -> dict[str, Any]:
        # 阶段 17m: the HUD's "what is running" row. A READ-ONLY view of the same background
        # shell tasks the agent started (`run_shell run_in_background`) — this route cannot
        # start, stop or restart one, and it does not consume a task's output.
        #
        # The registry is process-wide, so a bare read would let one conversation's card list
        # ANOTHER conversation's commands (对抗审计 R5-d). `session_id` scopes the read to the
        # conversation the card belongs to; entries that carry no session at all are reported
        # separately (`unscoped`) so the surface can say so rather than silently drop them.
        from ..tools.shell import background_snapshot

        everything = background_snapshot()
        if not session_id:
            return {
                "tasks": everything,
                "unscoped": sum(1 for t in everything if not t.get("session_id")),
            }
        # Scoped read: this conversation's tasks, plus the count of LIVE tasks that belong to no
        # conversation (they are real work; the surface says "+N 条不属于任何会话" instead of
        # either attributing them to this conversation or hiding them).
        return {
            "tasks": [t for t in everything if t.get("session_id") == session_id],
            "unscoped": sum(
                1
                for t in everything
                if not t.get("session_id") and t.get("status") in ("running", "draining")
            ),
        }

    @app.post("/v1/sessions/{session_id}/unattended")
    def set_unattended(session_id: str, body: dict) -> dict[str, Any]:
        # The GUI gates the on-transition behind a one-tap confirm.
        on = bool(body.get("unattended"))
        manager.unattended.set(session_id, on)
        return {"ok": True, "session_id": session_id, "unattended": on}

    @app.get("/v1/sessions/{session_id}/skills")
    def session_skills(session_id: str, workspace: str = "") -> dict[str, Any]:
        # The rail's Skills group + the composer popup both read this (SKILLS-SPEC §4.1).
        return manager.session_skills_view(session_id, workspace or None)

    @app.post("/v1/sessions/{session_id}/skills")
    def set_session_skill(session_id: str, body: dict) -> dict[str, Any]:
        # A session mute. `clear` drops the override (inherit again); otherwise explicit
        # on/off. Nothing on disk changes — Settings owns permanent state.
        body = body or {}
        skill = str(body.get("skill", "")).strip()
        if not skill:
            return {"ok": False, "error": "skill required"}
        if body.get("clear"):
            manager.session_skills.clear(session_id, skill)
        else:
            manager.session_skills.set(
                session_id, skill, bool(body.get("enabled", False))
            )
        return manager.session_skills_view(
            session_id, str(body.get("workspace", "")) or None
        )

    @app.get("/v1/sessions/{session_id}/connections")
    def session_connections(session_id: str, persona: str = "") -> dict[str, Any]:
        # `persona` is the GUI's hint for brand-new sessions (no record yet) — without it the
        # view resolves to the default persona and shows the wrong defaults/recommends.
        # §6: the Sources drawer payload — connected connectors w/ state + recommended + ⚠ count.
        return manager.session_connections_view(session_id, persona or None)

    @app.post("/v1/sessions/{session_id}/connections")
    def set_session_connection(session_id: str, body: dict) -> dict[str, Any]:
        # §6: a session override. `clear` drops the override (inherit the persona default again);
        # otherwise set an explicit on/off. Return the refreshed view so the drawer can re-render.
        body = body or {}
        connector = str(body.get("connector", "")).strip()
        if not connector:
            return {"ok": False, "error": "connector required"}
        if body.get("clear"):
            manager.session_connections.clear(session_id, connector)
        else:
            manager.session_connections.set(
                session_id, connector, bool(body.get("enabled", False))
            )
        persona = str(body.get("persona", "")) or None
        return {
            "ok": True,
            "connections": manager.session_connections_view(session_id, persona),
        }

    @app.post("/v1/personas/install")
    def install_persona(body: dict) -> dict[str, Any]:
        # Returns a consent summary per persona; they land disabled pending the user's approval
        # (then POST /v1/personas/{id} {enabled:true, surfaced:true}).
        reg = manager.personas
        try:
            if body.get("git_url"):
                summaries = reg.install_from_git(str(body["git_url"]))
            elif body.get("dir"):
                summaries = reg.install_from_dir(str(body["dir"]))
            else:
                return {
                    "ok": False,
                    "error": "provide a `dir` or `git_url`",
                }
        except Exception as e:  # surface manifest/clone errors to the caller
            return {"ok": False, "error": str(e)}
        return {"ok": True, "consent": summaries, "personas": reg.list_all()}

    @app.post("/v1/personas/{persona_id}")
    def update_persona(persona_id: str, body: dict) -> dict[str, Any]:
        reg = manager.personas
        archived = 0
        try:
            if "enabled" in body:
                # Disable archives the persona's sessions atomically (server-side, one
                # request) so any client gets the same semantic. See set_persona_enabled.
                archived = manager.set_persona_enabled(
                    persona_id, bool(body["enabled"])
                )["archived_sessions"]
            if "surfaced" in body:
                reg.set_surfaced(persona_id, bool(body["surfaced"]))
            if body.get("default"):
                reg.set_default(persona_id)
        except KeyError:
            return {"ok": False, "error": f"unknown persona: {persona_id}"}
        return {"ok": True, "personas": reg.list_all(), "archived_sessions": archived}

    @app.delete("/v1/personas/{persona_id}")
    def persona_delete(persona_id: str) -> dict[str, Any]:
        # Uninstall a non-builtin persona (snapshot dir + lifecycle state). Local
        # operation — works signed out, regardless of where the persona came from.
        try:
            manager.personas.uninstall(persona_id)
        except KeyError:
            return {"ok": False, "error": f"unknown persona: {persona_id}"}
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "personas": manager.personas.list_all()}

    @app.get("/v1/personas/{persona_id}")
    def persona_detail(persona_id: str) -> dict[str, Any]:
        # §5 detail page: identity + capabilities + recommends(+connected) + default connections.
        detail = manager.persona_detail(persona_id)
        if detail is None:
            return {"ok": False, "error": f"unknown persona: {persona_id}"}
        return detail

    @app.post("/v1/personas/{persona_id}/enable")
    def persona_enable(persona_id: str, body: dict) -> dict[str, Any]:
        # Dedicated §5/§8 route; delegates to the same manager toggle as POST /v1/personas/{id}
        # (so disable archives the persona's sessions here too).
        try:
            manager.set_persona_enabled(
                persona_id, bool((body or {}).get("enabled", True))
            )
        except KeyError:
            return {"ok": False, "error": f"unknown persona: {persona_id}"}
        return {"ok": True, "personas": manager.personas.list_all()}

    @app.post("/v1/personas/{persona_id}/connections")
    def persona_set_connection(persona_id: str, body: dict) -> dict[str, Any]:
        # §5: flip a persona-default connector on/off; re-reads so the client can refresh.
        body = body or {}
        connector = str(body.get("connector", "")).strip()
        if not connector:
            return {"ok": False, "error": "connector required"}
        return manager.set_persona_connection(
            persona_id, connector, bool(body.get("enabled", False))
        )

    @app.get("/v1/skills")
    def skills(workspace: str = "") -> dict[str, Any]:
        return {"skills": manager.list_skills(workspace or None)}

    @app.post("/v1/skills")
    def create_skill(body: dict) -> dict[str, Any]:
        return manager.create_skill(body or {})

    @app.patch("/v1/skills/{name}")
    def update_skill(name: str, body: dict) -> dict[str, Any]:
        return manager.update_skill(name, body or {})

    @app.delete("/v1/skills/{name}")
    def delete_skill(name: str, workspace: str = "") -> dict[str, Any]:
        return manager.delete_skill(name, workspace or None)

    @app.post("/v1/skills/{name}/move")
    def move_skill(name: str, body: dict) -> dict[str, Any]:
        return manager.move_skill(name, body or {})

    @app.post("/v1/skills/{name}/reveal")
    def reveal_skill(name: str, body: dict) -> dict[str, Any]:
        # §6 "Show folder": open the skill's folder in the OS file manager (local machine).
        return manager.reveal_skill(name, str((body or {}).get("workspace", "")) or None)

    @app.post("/v1/skills/upload")
    def stage_skill_upload(body: dict) -> dict[str, Any]:
        # Stage → preview; nothing is installed until /upload/confirm (SKILLS-SPEC §4.2).
        data_b64 = str((body or {}).get("data_b64", ""))
        if not data_b64:
            return {"ok": False, "error": "No archive supplied."}
        try:
            data = base64.b64decode(data_b64, validate=True)
        except (ValueError, binascii.Error):
            return {"ok": False, "error": "Invalid archive encoding."}
        return manager.stage_skill_upload(data, str((body or {}).get("filename", "")))

    @app.post("/v1/skills/upload/confirm")
    def confirm_skill_upload(body: dict) -> dict[str, Any]:
        return manager.confirm_skill_upload(body or {})

    # 阶段 12: skill lifecycle (idle-triggered curation, archive-only) + provenance.
    @app.get("/v1/skills/curator")
    def skills_curator() -> dict[str, Any]:
        return manager.skill_curator_status()

    @app.post("/v1/skills/curate")
    def skills_curate(body: dict) -> dict[str, Any]:
        return manager.skill_curate(force=bool((body or {}).get("force", False)))

    @app.get("/v1/skills/provenance")
    def skills_provenance(workspace: str = "") -> dict[str, Any]:
        return {"skills": manager.skill_provenance(workspace or None)}

    @app.get("/v1/skills/proposals")
    def skills_proposals() -> dict[str, Any]:
        """Ideas the background reflection parked. Inert: promotion goes through the
        normal create/approval doors, so nothing here is installed."""
        return {"proposals": manager.skill_proposals()}

    @app.post("/v1/skills/proposals/dismiss")
    def dismiss_skill_proposal(body: dict) -> dict[str, Any]:
        return manager.dismiss_skill_proposal(str((body or {}).get("name", "")))

    @app.post("/v1/skills/{name}/pin")
    def pin_skill(name: str, body: dict) -> dict[str, Any]:
        return manager.skill_set_pinned(name, bool((body or {}).get("pinned", True)))

    @app.post("/v1/skills/{name}/archive")
    def archive_skill(name: str, body: dict) -> dict[str, Any]:
        return manager.skill_archive(name, str((body or {}).get("reason", "")))

    @app.post("/v1/skills/{name}/restore")
    def restore_skill(name: str) -> dict[str, Any]:
        return manager.skill_restore(name)

    @app.get("/v1/workspaces/recent")
    def recent_workspaces() -> dict[str, Any]:
        return {"workspaces": manager.recent_workspaces()}

    @app.post("/v1/workspaces/open")
    def open_workspace(body: dict) -> dict[str, Any]:
        return manager.open_workspace(
            body.get("path", ""), create=bool(body.get("create"))
        )

    @app.get("/v1/workspaces/trusted")
    def trusted_workspaces() -> dict[str, Any]:
        return {"workspaces": manager.trusted_workspaces()}

    @app.post("/v1/workspaces/trust")
    def set_workspace_trust(body: dict) -> dict[str, Any]:
        return manager.set_workspace_trust(
            str((body or {}).get("path", "")),
            trusted=bool((body or {}).get("trusted", False)),
        )

    @app.post("/v1/workspaces/pick")
    async def pick_workspace() -> dict[str, Any]:
        # Native folder picker opened by the LOCAL sidecar (browser GUIs can't get absolute
        # paths from web file dialogs). Off the event loop: blocks until pick/cancel.
        return await asyncio.to_thread(manager.pick_native_folder)

    @app.get("/v1/sessions")
    def sessions(workspace: str | None = None) -> dict[str, Any]:
        return {"sessions": manager.list_sessions(workspace)}

    @app.get("/v1/sessions/{session_id}/messages")
    def session_messages(session_id: str) -> dict[str, Any]:
        return manager.session_messages_snapshot(session_id)

    def grants_response(result: dict) -> JSONResponse:
        status = 200 if result.get("ok") else {
            "invalid_session_grant": 400, "session_not_found": 404,
            "session_grants_busy": 409,
        }.get(result.get("code"), 500)
        return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})

    @app.get("/v1/sessions/{session_id}/grants")
    async def session_grants(session_id: str) -> JSONResponse:
        return grants_response(manager.session_grants(session_id))

    @app.post("/v1/sessions/{session_id}/grants/revoke")
    async def session_revoke_grant(session_id: str, request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except ValueError:
            body = None
        return grants_response(manager.revoke_session_grant(session_id, body))

    def bounded_work_response(result: dict) -> JSONResponse:
        status = 200 if result.get("ok") else {
            "invalid_bounded_work_request": 400, "project_not_found": 404,
        }.get(result.get("code"), 409)
        return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})

    @app.get("/v1/sessions/{session_id}/bounded-work")
    async def session_bounded_work(session_id: str) -> JSONResponse:
        return bounded_work_response(manager.session_bounded_work(session_id))

    @app.post("/v1/sessions/{session_id}/bounded-work/grant")
    async def grant_bounded_work(session_id: str, request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except ValueError:
            body = None
        return bounded_work_response(await manager.grant_session_bounded_work(session_id, body))

    @app.post("/v1/sessions/{session_id}/bounded-work/revoke")
    async def revoke_bounded_work(session_id: str, request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except ValueError:
            body = None
        return bounded_work_response(manager.revoke_session_bounded_work(session_id, body))

    @app.get("/v1/projects/{project_id}/bounded-work")
    async def project_bounded_work(project_id: str) -> JSONResponse:
        return bounded_work_response(manager.project_bounded_work(project_id))

    @app.patch("/v1/sessions/{session_id}")
    def session_patch(session_id: str, body: dict) -> dict[str, Any]:
        body = body or {}
        if "pinned" in body or "archived" in body:
            result = manager.set_session_flags(
                session_id,
                pinned=bool(body["pinned"]) if "pinned" in body else None,
                archived=bool(body["archived"]) if "archived" in body else None,
            )
        else:
            result = manager.rename_session(session_id, str(body.get("title", "")))
        manager.notify_data_changed("sessions")
        return result

    @app.delete("/v1/sessions/{session_id}")
    def session_delete(session_id: str) -> dict[str, Any]:
        result = manager.delete_session(session_id)
        manager.notify_data_changed("sessions")
        return result

    async def _optional_json_dict(request: Request) -> dict[str, Any]:
        try:
            raw = await request.body()
            parsed = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @app.post("/v1/sessions/{session_id}/stop")
    async def session_stop(session_id: str, request: Request) -> JSONResponse:
        access.check(session_id)
        body = await _optional_json_dict(request)
        hard = bool(body.get("hard", True))
        result = await asyncio.to_thread(manager.stop_session, session_id, hard=hard)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/v1/stop-all")
    async def sessions_stop_all(request: Request) -> JSONResponse:
        body = await _optional_json_dict(request)
        hard = bool(body.get("hard", True))
        result = await asyncio.to_thread(manager.stop_all, hard=hard)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/v1/sessions/{session_id}/preview")
    def session_preview(session_id: str) -> dict[str, Any]:
        # WF-42 后半: read-only. The session's own tool starts the server; this route exists so
        # the surface can render the page (or say honestly why there is nothing to render) — it
        # cannot start, restart or re-target a listener, and the port never comes from the caller.
        return manager.session_preview_status(session_id)

    @app.post("/v1/sessions/{session_id}/preview/stop")
    def session_preview_stop(session_id: str) -> dict[str, Any]:
        # POST-to-a-verb, like the `/grants/revoke` route above: the GUI's fetch wrapper has no
        # DELETE-with-body shape, and this group already reads that way.
        return manager.stop_session_preview(session_id)

    @app.get("/v1/sessions/{session_id}/roots")
    def session_roots(session_id: str) -> dict[str, Any]:
        return {"roots": manager.get_roots(session_id)}

    @app.post("/v1/sessions/{session_id}/roots")
    def session_add_root(session_id: str, body: dict) -> dict[str, Any]:
        body = body or {}
        writable = body.get("writable")
        if "writable" in body and not isinstance(writable, bool):
            return {"ok": False, "error": "writable must be a boolean"}
        return manager.add_root(session_id, str(body.get("path", "")), writable)

    @app.delete("/v1/sessions/{session_id}/roots")
    def session_remove_root(session_id: str, path: str) -> dict[str, Any]:
        return manager.remove_root(session_id, path)

    @app.get("/v1/sessions/{session_id}/artifacts")
    def session_artifacts(session_id: str, history: bool = False) -> dict[str, Any]:
        rows = manager.list_artifacts(session_id, history=True) if history else manager.list_artifacts(session_id)
        return {"artifacts": rows}

    @app.get("/v1/sessions/{session_id}/artifacts/read")
    def session_artifact_read(session_id: str, path: str, history: bool = False,
                              reply_id: str | None = None) -> dict[str, Any]:
        if reply_id is not None:
            return manager.read_artifact(session_id, path, reply_id=reply_id)
        if history:
            return manager.read_artifact(session_id, path, history=True)
        return manager.read_artifact(session_id, path)

    @app.post("/v1/sessions/{session_id}/artifacts/reveal")
    def session_artifact_reveal(session_id: str, body: dict) -> dict[str, Any]:
        body = body or {}
        return manager.reveal_artifact(
            session_id, str(body.get("path", "")), str(body.get("mode", "reveal"))
        )

    @app.api_route("/v1/sessions/{session_id}/artifacts/stream", methods=["GET", "HEAD"])
    def session_artifact_stream(session_id: str, path: str, request: Request, download: bool = False,
                                history: bool = False, reply_id: str | None = None):
        checked = manager.checked_artifact_snapshot(session_id, path, history=history, reply_id=reply_id)
        if checked is not None:
            if not checked["ok"]:
                return JSONResponse(checked, status_code=404)
            from urllib.parse import quote
            import mimetypes

            target, raw = checked["target"], checked["bytes"]
            headers = {
                "Content-Length": str(len(raw)),
                "ETag": f'"{checked["sha256"]}"',
                "Content-Security-Policy": "sandbox",
                "X-Content-Type-Options": "nosniff",
            }
            if history or checked.get("historical"):
                headers["X-Kdna-Work-Artifact-History"] = "verified"
                headers["Access-Control-Expose-Headers"] = "X-Kdna-Work-Artifact-History"
            disposition = "attachment" if download else "inline"
            headers["Content-Disposition"] = f"{disposition}; filename*=utf-8''{quote(target.name)}"
            # Bounded snapshots are already in memory: use exactly the verified bytes.
            # Ignoring Range with a full 200 response is valid and cannot reopen a path.
            return VerifiedArtifactResponse(content=b"" if request.method == "HEAD" else raw,
                                            media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream",
                                            headers=headers)
        # Keep session/root validation before transport. Starlette handles bounded
        # chunks, suffix/multiple ranges, HEAD and If-Range consistently.
        target, err = manager.stream_artifact_target(session_id, path)
        if target is None:
            return JSONResponse({"ok": False, "error": err}, status_code=404)
        try:
            stat_result = target.stat()
        except OSError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
        mime = _STREAM_MIME.get(target.suffix.lower(), "application/octet-stream")
        if target.suffix.lower() in ARTIFACT_MEDIA_TYPES:
            mime = ARTIFACT_MEDIA_TYPES[target.suffix.lower()][1]
        return ArtifactFileResponse(
            target, media_type=mime, stat_result=stat_result,
            filename=target.name if download else None,
            content_disposition_type="attachment" if download else "inline",
            headers={
                "Content-Security-Policy": "sandbox",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/v1/memory")
    def memory() -> dict[str, Any]:
        return {"memory": manager.list_memory()}

    @app.post("/v1/memory")
    def add_memory(body: dict) -> dict[str, Any]:
        return manager.add_memory(
            body.get("content", ""), body.get("scope", "workspace")
        )

    # Phase 2: personal memory as a KDNA asset (first-party, private).
    @app.get("/v1/memory/personal")
    def personal_memory() -> dict[str, Any]:
        return {"memory": manager.personal_memory_list()}

    @app.post("/v1/memory/personal")
    def personal_memory_save(body: dict) -> dict[str, Any]:
        sid = str((body or {}).get("session_id", ""))
        if sid:
            access.check(sid)
            if access.binding(sid):
                return {"ok": False, "error": "assistant_memory_not_enabled"}
        return manager.personal_memory_save(str((body or {}).get("statement", "")))

    @app.post("/v1/memory/personal/forget")
    def personal_memory_forget(body: dict) -> dict[str, Any]:
        return manager.personal_memory_forget(str((body or {}).get("subject", "")))

    # 阶段 12: bounded memory — two capped files (user profile / agent notes) with the
    # minimal visible surface: read, add, replace, merge (to free space), delete. A write
    # that would exceed the cap comes back as `memory_full` with the numbers, never as a
    # silent success.
    @app.get("/v1/memory/bounded")
    def bounded_memory() -> dict[str, Any]:
        return manager.bounded_memory_status()

    @app.get("/v1/memory/bounded/{kind}")
    def bounded_memory_file(kind: str) -> dict[str, Any]:
        return manager.bounded_memory_list(kind)

    @app.post("/v1/memory/bounded/{kind}")
    def bounded_memory_add(kind: str, body: dict) -> dict[str, Any]:
        entries = (body or {}).get("entries")
        if entries is None:
            entries = (body or {}).get("statement", "")
        return manager.bounded_memory_add(kind, entries)

    @app.post("/v1/memory/bounded/{kind}/replace")
    def bounded_memory_replace(kind: str, body: dict) -> dict[str, Any]:
        # Track G · G4 (2026-09-25): `(body or {}).get("entries") or []` read a body that simply
        # lacked the field as "the new content is empty", so a caller mistake rewrote the file to
        # nothing and came back `ok: true`. An explicit `[]` still means exactly that — write
        # nothing into the file — while a body with no `entries` at all is refused here, with
        # nothing written. The *type* of the value is checked in `manager.bounded_memory_replace`.
        entries = (body or {}).get("entries")
        if entries is None:
            return {
                "ok": False,
                "error": "entries_required",
                "kind": kind,
                "hint": 'send {"entries": ["line one", "line two"]}; to delete lines, POST '
                "/v1/memory/bounded/<kind>/forget",
            }
        return manager.bounded_memory_replace(kind, entries)

    @app.post("/v1/memory/bounded/{kind}/merge")
    def bounded_memory_merge(kind: str, body: dict) -> dict[str, Any]:
        # No presence guard here on purpose: absent and `[]` already both land on the store's own
        # `merge_needs_two` refusal, so distinguishing them would change an already-safe answer
        # for no safety gain. Only the *type* is guarded (in `manager.bounded_memory_merge`),
        # because a non-list is where a string got iterated character by character.
        return manager.bounded_memory_merge(
            kind,
            (body or {}).get("indices") or [],
            str((body or {}).get("merged", "")),
        )

    @app.post("/v1/memory/bounded/{kind}/forget")
    def bounded_memory_forget(kind: str, body: dict) -> dict[str, Any]:
        return manager.bounded_memory_forget(kind, str((body or {}).get("subject", "")))

    # 阶段 12: the growth surface in one read (bounded memory + reflection + curator).
    @app.get("/v1/growth")
    def growth() -> dict[str, Any]:
        return manager.growth_status()

    @app.post("/v1/growth")
    def set_growth(body: dict[str, Any] | None = None) -> Any:
        """The on/off switch for background reflection — and **nothing else** (G4, 2026-09-26).

        指挥裁决（A 限幅版）：界面上只放开关。节拍（``every_n_turns``）与 ``model`` **不在这条路由
        上**——它们直接决定后台花多少预算，属待 Owner 裁的 O-4；传进来**一律 400，不忽略**，非布尔
        ``enabled`` 同样 400，且什么都不写。写的是 CLI 那笔 `update_global_table`，默认值不动。
        """
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            return JSONResponse(
                {"ok": False, "error": 'body must be {"enabled": true|false}'}, status_code=400
            )
        extra = sorted(set(body) - {"enabled"})
        if extra:
            return JSONResponse(
                {"ok": False, "error": f"only 'enabled' may be written here (got {extra})"},
                status_code=400,
            )
        return manager.set_growth_enabled(body["enabled"])

    @app.post("/v1/chat/completions")
    def chat_completions(body: dict) -> dict[str, Any]:
        model = body.get("model", manager.model)
        turn = manager.provider_complete(
            model, body.get("messages", []), body.get("tools")
        )
        return _openai_response(model, turn)

    # -- MCP servers ------------------------------------------------------------
    @app.get("/v1/mcp")
    def mcp_list() -> dict[str, Any]:
        return {"servers": manager.list_mcp()}

    @app.get("/v1/satellites")
    def satellites_list() -> dict[str, Any]:
        return {"satellites": manager.list_satellites()}

    @app.post("/v1/mcp")
    def mcp_add(body: dict) -> dict[str, Any]:
        name = body.get("name")
        config = body.get("config")
        if not name or not isinstance(config, dict):
            return {"ok": False, "error": "name and config required"}
        return manager.add_mcp(name, config)

    @app.patch("/v1/mcp/{name}")
    def mcp_patch(name: str, body: dict) -> dict[str, Any]:
        return manager.patch_mcp(name, body or {})

    @app.delete("/v1/mcp/{name}")
    def mcp_delete(name: str) -> dict[str, Any]:
        return manager.delete_mcp(name)

    @app.get("/v1/mcp/{name}/tools")
    async def mcp_tools(name: str) -> dict[str, Any]:
        return await manager.mcp_tools(name)

    @app.post("/v1/mcp/{name}/connect")
    async def mcp_connect(name: str) -> dict[str, Any]:
        # Connect now. For `auth: oauth` servers the first connect opens the system
        # browser and waits on the loopback callback — that can take minutes, so it
        # runs as a background task; the GUI polls /v1/mcp for the status flip
        # (authorizing → connected | needs_auth + last_error).
        asyncio.create_task(manager.connect_mcp(name))
        return {"ok": True, "started": True}

    @app.post("/v1/mcp/{name}/disconnect")
    async def mcp_disconnect(name: str) -> dict[str, Any]:
        # B5 §2.2 — drop one server's live connection (config stays; next session
        # reconnects if still enabled). The single-server counterpart to /v1/mcp/reload.
        return await manager.disconnect_mcp(name)

    @app.post("/v1/mcp/{name}/signout")
    async def mcp_signout(name: str) -> dict[str, Any]:
        return await manager.signout_mcp(name)

    @app.get("/mcp/oauth/callback")
    async def mcp_oauth_callback(
        code: str = "", state: str = "", error: str = ""
    ) -> Any:
        # Loopback landing for the MCP OAuth browser flow (mcp/oauth.py). Browser-facing:
        # returns the same styled page as the managed-connector callbacks.
        from fastapi.responses import HTMLResponse

        from ..mcp import oauth as mcp_oauth

        if error:
            return HTMLResponse(
                _browser_page(
                    "Sign-in failed",
                    "The service reported an error. Return to kdna work and try again.",
                    ok=False,
                    error=error,
                ),
                status_code=400,
            )
        if not code or not mcp_oauth.deliver_callback(code, state or None):
            return HTMLResponse(
                _browser_page(
                    "Nothing waiting for this sign-in",
                    "The sign-in may have timed out. Return to kdna work and start it again.",
                    ok=False,
                ),
                status_code=400,
            )
        return HTMLResponse(
            _browser_page(
                "Connected",
                "Sign-in complete. You can close this tab and return to kdna work.",
                ok=True,
            )
        )

    @app.post("/v1/mcp/reload")
    async def mcp_reload() -> dict[str, Any]:
        return await manager.reload_mcp()

    # -- connectors (Slack / Telegram / …) --------------------------------------
    @app.get("/v1/connectors")
    def connectors_list() -> dict[str, Any]:
        return {"connectors": manager.list_connectors()}

    async def _refresh_listeners_if_two_way(name: str) -> None:
        # New/removed creds only take effect when the platform socket reconnects (Socket Mode
        # authenticates at connect time) — hot-reload the listeners in-process so pasting
        # tokens works immediately, no sidecar restart (§19).
        from ..connectors.config import PLATFORMS

        if name in PLATFORMS:
            try:
                await manager.refresh_gateway()
            except Exception:
                pass  # a listener that fails to come up must not fail the save

    @app.post("/v1/connectors/{name}/connect")
    async def connector_connect(name: str, body: dict) -> dict[str, Any]:
        fields = body.get("fields") if isinstance(body, dict) else None
        # experimental connectors require the caller to explicitly acknowledge the risk notice
        acknowledged = bool(isinstance(body, dict) and body.get("acknowledge_risk"))
        # token validation does a blocking HTTP call → keep it off the event loop
        result = await asyncio.to_thread(
            lambda: manager.connect_connector(
                name, fields or {}, acknowledged=acknowledged
            )
        )
        if result.get("ok"):
            await _refresh_listeners_if_two_way(name)
        manager.notify_data_changed("connectors")
        return result

    @app.get("/v1/connectors/{name}/form")
    def connector_form(name: str) -> dict[str, Any]:
        """The connector's setup form: what is required, what is FOLDED, what the service can
        fill in, and the honest capability sentence (邮件向导 2026-09-20). The desktop wizard and
        `kdna-work-home connectors show` read this same derivation — a connector is data, and
        "which fields matter" may not exist twice."""
        return manager.connector_form(name)

    @app.post("/v1/connectors/{name}/autofill")
    def connector_autofill(name: str, body: dict) -> dict[str, Any]:
        """What the connector can fill from what the user has typed so far (email servers from the
        address domain). Pure local lookup — no network, and an unrecognized domain returns NO
        values so the wizard unfolds the host/port fields instead of inventing a server."""
        fields = body.get("fields") if isinstance(body, dict) else None
        return manager.connector_autofill(name, fields or {})

    @app.post("/v1/connectors/{name}/mcp-connect")
    async def connector_mcp_connect(name: str) -> dict[str, Any]:
        # One-click connect for an MCP-backed connector: the browser OAuth flow can
        # take minutes, so it runs in the background; the GUI polls /v1/connectors
        # until the card flips to connected (mode "mcp").
        from ..connectors.descriptors import get_descriptor

        d = get_descriptor(name)
        if d is None or not d.mcp_url:
            return {"ok": False, "error": f"{name} has no MCP connect path"}
        asyncio.create_task(manager.mcp_connect_connector(name))
        return {"ok": True, "started": True}

    @app.post("/v1/connectors/{name}/disconnect")
    async def connector_disconnect(name: str) -> dict[str, Any]:
        result = manager.disconnect_connector(name)
        await _refresh_listeners_if_two_way(name)
        manager.notify_data_changed("connectors")
        return result

    # -- the channel surface (渠道面 2026-09-20) ---------------------------------
    # "能让它在 Telegram 上跟我说话" is a different question from "把这个工具接上", so it gets its
    # own surface and its own four verbs. Everything below delegates to the ONE module that owns
    # the channel list / probe / test message (`coworker/connectors/channels.py`), which is also
    # what `kdna-work-home channels …` calls — no second copy of the channel logic exists.
    @app.get("/v1/capabilities")
    def product_capabilities() -> dict[str, Any]:
        """Pure-local product overlay & companion-edge capabilities (zero network calls)."""
        return manager.capabilities()

    @app.get("/v1/channels")
    def channels_list() -> dict[str, Any]:
        """Channels a user can really talk through + the honest "⌀ not supported" rows."""
        payload = dict(manager.channel_catalog())
        payload["capabilities"] = manager.capabilities()
        return payload

    @app.post("/v1/channels/wake")
    async def channels_wake() -> dict[str, Any]:
        """Force-reconnect active IM adapters + run bounded 30-min backfill after OS wake."""
        return await manager.wake_channels()

    @app.post("/v1/channels/{name}/pairing/approve")
    async def channel_pairing_approve(name: str, body: dict = Body(default={})) -> dict[str, Any]:
        """Approve a pending 8-char pairing code, allowlist the sender, and optionally deliver."""
        payload = body if isinstance(body, dict) else {}
        code = str(payload.get("code") or "").strip() or None
        request_id = str(payload.get("request_id") or "").strip() or None
        deliver = bool(payload.get("deliver", True))
        return await manager.approve_channel_pairing(
            name, code=code, request_id=request_id, deliver=deliver
        )

    @app.post("/v1/channels/{name}/pairing/reject")
    def channel_pairing_reject(name: str, body: dict = Body(default={})) -> dict[str, Any]:
        """Reject and discard a pending 8-char pairing request."""
        payload = body if isinstance(body, dict) else {}
        code = str(payload.get("code") or "").strip() or None
        request_id = str(payload.get("request_id") or "").strip() or None
        return manager.reject_channel_pairing(name, code=code, request_id=request_id)

    @app.post("/v1/channels/{name}/policy")
    def channel_policy_update(name: str, body: dict = Body(default={})) -> dict[str, Any]:
        """Update per-channel DM admission and Soul KDNA policies."""
        payload = body if isinstance(body, dict) else {}
        return manager.set_channel_policy(
            name,
            dm_policy=payload.get("dm_policy"),
            soul_policy=payload.get("soul_policy"),
            allow_soul_extraction=payload.get("allow_soul_extraction"),
        )

    @app.post("/v1/channels/{name}/connect")
    async def channel_connect(name: str, body: dict) -> dict[str, Any]:
        # Same setup path as the Connectors page (the descriptor validates by a real API call);
        # token validation is blocking HTTP, so it stays off the event loop.
        fields = body.get("fields") if isinstance(body, dict) else None
        result = await asyncio.to_thread(
            lambda: manager.channel_connect(name, fields or {})
        )
        if result.get("ok"):
            await _refresh_listeners_if_two_way(name)
        manager.notify_data_changed("connectors")
        return result

    @app.post("/v1/channels/{name}/probe")
    async def channel_probe(name: str) -> dict[str, Any]:
        """A real API call, and the identity it answers with — or a NAMED failure."""
        result = await asyncio.to_thread(lambda: manager.channel_probe(name))
        manager.notify_data_changed("connectors")
        return result

    @app.post("/v1/channels/{name}/test-message")
    async def channel_test_message(name: str, body: dict) -> dict[str, Any]:
        """Send one real message into the channel through the existing sender."""
        payload = body if isinstance(body, dict) else {}
        text = str(payload.get("text") or "") or None
        target = str(payload.get("target") or "") or None
        return await asyncio.to_thread(
            lambda: manager.channel_test_message(name, text=text, target=target)
        )

    @app.post("/v1/channels/{name}/remove")
    async def channel_remove(name: str) -> dict[str, Any]:
        return await manager.channel_remove(name)

    @app.post("/v1/connectors/slack/workspaces/{team_id}/disconnect")
    async def slack_workspace_disconnect(team_id: str) -> dict[str, Any]:
        """Stop relaying one workspace (managed relay). Cloud routing row deleted
        best-effort, local per-team token removed, gateway hot-reloaded."""
        return await manager.disconnect_slack_workspace(team_id)

    @app.get("/v1/connectors/slack/status")
    async def slack_status() -> dict[str, Any]:
        """Slack health, three layers: relay socket / cloud sign-in / per-team tokens."""
        return manager.slack_status()

    @app.post("/v1/connectors/github/installations/{installation_id}/disconnect")
    async def github_installation_disconnect(installation_id: str) -> dict[str, Any]:
        """Stop relaying one GitHub App installation (managed relay). Cloud
        routing rows deleted best-effort, local profile removed, gateway
        hot-reloaded."""
        return await manager.disconnect_github_installation(installation_id)

    @app.get("/v1/connectors/github/status")
    async def github_status() -> dict[str, Any]:
        """GitHub health: relay socket / cloud sign-in / per-installation tokens."""
        return manager.github_status()

    @app.post("/v1/connectors/gmail/accounts/{email}/disconnect")
    async def gmail_account_disconnect(email: str) -> dict[str, Any]:
        """Drop ONE mailbox; the default pointer moves to the next account."""
        from ..connectors import gmail_accounts

        return gmail_accounts.disconnect_account(manager.secrets, email)

    @app.post("/v1/connectors/gmail/accounts/{email}/default")
    def gmail_account_default(email: str) -> dict[str, Any]:
        from ..connectors import gmail_accounts

        return gmail_accounts.set_default(manager.secrets, email)

    @app.patch("/v1/connectors/gmail/filters")
    def gmail_filters(body: dict) -> dict[str, Any]:
        """Replace the "Never show agents" lists. Enforced in the local tool
        layer; agents see silent omissions, the user sees counts + audit."""
        from ..connectors import gmail_accounts

        senders = body.get("senders") if isinstance(body, dict) else None
        labels = body.get("labels") if isinstance(body, dict) else None
        if senders is not None and not isinstance(senders, list):
            return {"ok": False, "error": "senders must be a list"}
        if labels is not None and not isinstance(labels, list):
            return {"ok": False, "error": "labels must be a list"}
        return gmail_accounts.set_filters(manager.secrets, senders, labels)

    @app.post("/v1/connectors/google_calendar/accounts/{email}/disconnect")
    async def gcal_account_disconnect(email: str) -> dict[str, Any]:
        """Drop ONE Google Calendar account; the default pointer moves to the next account."""
        from ..connectors import gcal_accounts

        return gcal_accounts.disconnect_account(manager.secrets, email)

    @app.post("/v1/connectors/google_calendar/accounts/{email}/default")
    def gcal_account_default(email: str) -> dict[str, Any]:
        from ..connectors import gcal_accounts

        return gcal_accounts.set_default(manager.secrets, email)

    @app.post("/v1/connectors/hubspot/portals/{hub_id}/disconnect")
    async def hubspot_portal_disconnect(hub_id: str) -> dict[str, Any]:
        from ..connectors import hubspot_portals

        return hubspot_portals.disconnect_portal(manager.secrets, hub_id)

    @app.post("/v1/connectors/hubspot/portals/{hub_id}/default")
    def hubspot_portal_default(hub_id: str) -> dict[str, Any]:
        from ..connectors import hubspot_portals

        return hubspot_portals.set_default(manager.secrets, hub_id)

    @app.post("/v1/connectors/{name}/accounts/{account_id}/disconnect")
    async def account_disconnect(name: str, account_id: str) -> dict[str, Any]:
        """Generic per-account disconnect for account-patterned connectors
        (batch 2+). Gmail/Calendar keep their specific email routes."""
        from ..connectors import accounts

        if not accounts.is_account_connector(name):
            return {"ok": False, "error": "not a multi-account connector"}
        return accounts.disconnect_account(manager.secrets, name, account_id)

    @app.post("/v1/connectors/{name}/accounts/{account_id}/default")
    def account_default(name: str, account_id: str) -> dict[str, Any]:
        from ..connectors import accounts

        if not accounts.is_account_connector(name):
            return {"ok": False, "error": "not a multi-account connector"}
        return accounts.set_default(manager.secrets, name, account_id)

    @app.patch("/v1/connectors/hubspot/hidden-fields")
    def hubspot_hidden_fields(body: dict) -> dict[str, Any]:
        """Replace the hidden-fields denylist (property names stripped from every
        record agents read — model-facing policy, not a human ACL)."""
        from ..connectors import hubspot_portals

        fields = body.get("hidden_fields") if isinstance(body, dict) else None
        if not isinstance(fields, list):
            return {"ok": False, "error": "hidden_fields must be a list"}
        return hubspot_portals.set_hidden_fields(manager.secrets, fields)

    @app.post("/v1/connectors/{name}/unauthorized/{item_id}")
    async def connector_unauthorized_resolve(
        name: str, item_id: str, body: dict
    ) -> dict[str, Any]:
        # Resolve a parked unauthorized message: dismiss / allow / allow_deliver (§19).
        action = str((body or {}).get("action", "")).strip()
        return await manager.resolve_unauthorized(name, item_id, action)

    # -- AIKDNA ID optional login wall -----------------------------------------
    # Local-first optional login by default (KDNWORK_AUTH_MODE="optional").
    # Each endpoint delegates to account_wall; the GUI receives verified
    # identity state, never tokens.

    @app.get("/v1/wall/status")
    def wall_status() -> dict[str, Any]:
        from .. import account_wall

        st = dict(account_wall.status())
        st["capabilities"] = manager.capabilities(auth_status=st)
        return st

    @app.get("/v1/auth/status")
    def auth_status() -> dict[str, Any]:
        from .. import account_wall

        st = dict(account_wall.status())
        st["capabilities"] = manager.capabilities(auth_status=st)
        return st

    @app.post("/v1/wall/login")
    def wall_login(body: dict = Body(default={})) -> Any:
        """Start sign-in: return the gateway authorize URL. The sidecar opens
        the system browser itself (works identically under Tauri and dev)."""
        import webbrowser

        from .. import account_wall

        if not account_wall.auth_available():
            return JSONResponse(
                {
                    "ok": False,
                    "code": "auth_disabled",
                    "error": "account sign-in is disabled",
                },
                status_code=403,
            )
        if not account_wall.cloud_signin_enabled():
            return JSONResponse(
                {
                    "ok": False,
                    "code": "cloud_signin_disabled",
                    "error": "AIKDNA ID cloud sign-in is currently paused. Continue in local mode or enable KDNWORK_CLOUD_SIGNIN_ENABLED=1.",
                },
                status_code=503,
            )
        out = account_wall.begin_login(body.get("region", "overseas"), body.get("lang", "zh"), screen=body.get("screen"))
        if out.get("ok"):
            try:
                out["browser_opened"] = bool(webbrowser.open(out["authorize_url"]))
            except Exception:
                out["browser_opened"] = False
        return out

    @app.post("/v1/wall/open")
    def wall_open(body: dict):
        import webbrowser
        from .. import account_wall
        out = account_wall.browser_destination(body.get("destination", ""), region=body.get("region", "overseas"),
            lang=body.get("lang", "zh"), attempt_id=body.get("attempt_id", ""))
        if out.get("ok"):
            try:
                out["browser_opened"] = bool(webbrowser.open(out["url"]))
            except Exception:
                out["browser_opened"] = False
        return out

    @app.post("/v1/wall/cancel")
    def wall_cancel(body: dict = Body(default={})):
        from .. import account_wall
        return account_wall.cancel_login(body.get("attempt_id", ""))

    @app.post("/v1/wall/rescue")
    def wall_rescue():
        from .. import account_wall
        return account_wall.enter_rescue()

    @app.get("/v1/wall/rescue/assets")
    def rescue_assets():
        fields = ("asset_id", "title", "version", "size_bytes")
        return {"ok": True, "assets": [{k: entry.get(k) for k in fields} for entry in manager.kdna_library().assets()]}

    @app.get("/v1/wall/rescue/export")
    def rescue_export(asset_id: str, version: str | None = None):
        lib = manager.kdna_library()
        result = lib.entry(asset_id, version, include_hidden=False)
        if result.get("code") == "KDNA_LIBRARY_VERSION_REQUIRED":
            return JSONResponse({"ok": False, "error": "asset_version_required", "code": result["code"]}, status_code=409)
        if not result.get("ok"):
            return JSONResponse({"ok": False, "error": "asset_not_found"}, status_code=404)
        name = result["entry"].get("file")
        if not isinstance(name, str) or not name:
            return JSONResponse({"ok": False, "error": "asset_unavailable"}, status_code=404)
        path = (lib.root / name).resolve()
        if not path.is_relative_to(lib.assets_dir.resolve()) or not path.is_file() or path.suffix != ".kdna":
            return JSONResponse({"ok": False, "error": "asset_unavailable"}, status_code=404)
        return FileResponse(path, filename=path.name, media_type="application/octet-stream",
                            headers={"Cache-Control": "private, no-store"})

    @app.post("/v1/wall/rescue/delete")
    def rescue_delete(body: dict):
        version = body.get("version")
        if version is not None and not isinstance(version, str):
            return JSONResponse({"ok": False, "error": "invalid_asset_version"}, status_code=400)
        return manager.kdna_library().uninstall(body.get("asset_id", ""), version)

    @app.post("/v1/wall/refresh")
    def wall_refresh(body: dict = Body(default={})):
        from .. import account_wall

        session = account_wall.companion_account_session() if manager.requires_verified_mobile_account() else None
        reason = body.get("reason")
        if reason is None:
            result = account_wall.refresh()
        elif reason in ("scheduled", "resume", "reconnect"):
            result = account_wall.refresh(reason)
        else:
            return JSONResponse({"ok": False, "error": "invalid_revalidation_reason"}, status_code=400)
        if session is not None and result.get("error") == "session_revoked":
            manager.retire_companion_session(session.binding)
            manager.notify_data_changed("wall")
        access.refresh()
        return result

    @app.post("/v1/wall/logout")
    def wall_logout() -> dict[str, Any]:
        from .. import account_wall

        session = account_wall.companion_account_session() if manager.requires_verified_mobile_account() else None
        result = account_wall.logout()
        if result.get("ok") or not account_wall.status().get("signed_in"):
            if session is not None:
                manager.retire_companion_session(session.binding)
            access.invalidate()
        return result

    @app.get("/wall/callback")
    async def wall_callback(code: str = "", state: str = "", error: str = ""):
        from fastapi.responses import HTMLResponse

        from .. import account_wall

        english = account_wall.attempt_language(state) == "en"
        detail = "Close this tab and return to kdna work." if english else "请关闭此页，返回 kdna work。"
        if error:
            account_wall.cancel_login(state)
            result = {"ok": False}
        else:
            result = await asyncio.to_thread(lambda: account_wall.complete_login(code, state))
        if not result.get("ok"):
            return HTMLResponse(_browser_page("Sign-in not completed" if english else "登录未完成", detail,
                ok=False, error="Please retry from the app." if english else "请在应用中重新发起登录。"), status_code=400)
        access.invalidate()
        access.refresh()
        return HTMLResponse(_browser_page("Signed in" if english else "登录成功", detail, ok=True))

    # Loopback callback for the login wall — served on the sidecar port. The
    # redirect_uri the account gateway allows is "http://127.0.0.1:<port>/callback"
    # (§2.2; the gateway registers http://127.0.0.1:*/callback). A browser-completable
    # GET that exchanges the code at /app/token and shows the branded result page.
    @app.get("/callback")
    async def loopback_callback(code: str = "", state: str = "", error: str = ""):
        return await wall_callback(code, state, error)

    @app.get("/account/callback")
    async def account_loopback_callback(code: str = "", state: str = "", error: str = ""):
        return await wall_callback(code, state, error)

    @app.patch("/v1/connectors/{name}/tools")
    def connector_tools_patch(name: str, body: dict) -> dict[str, Any]:
        enabled = (body or {}).get("enabled")
        if not isinstance(enabled, dict):
            return {"ok": False, "error": "enabled map required"}
        return manager.update_connector_tools(name, enabled)

    @app.post("/v1/connectors/{name}/allow")
    def connector_allow(name: str, body: dict) -> dict[str, Any]:
        # `team_id` scopes the edit to one workspace (managed relay); absent → flat list.
        # `name` (optional) seeds the people directory so a directory-picked user's
        # chip shows their display name before they've ever sent a message.
        return manager.allow_user(
            name,
            str(body.get("user_id", "")),
            str(body.get("team_id", "")) or None,
            display_name=str(body.get("name", "")),
        )

    @app.get("/v1/connectors/slack/workspaces/{team_id}/directory")
    async def slack_directory(
        team_id: str, q: str = "", limit: int = 25
    ) -> dict[str, Any]:
        """Workspace member roster for the people picker (team_id "default" =
        the manual Socket-Mode workspace). Cached locally; never leaves this machine."""
        from ..connectors import slack_directory as roster

        return await asyncio.to_thread(
            lambda: roster.list_members(manager.secrets, team_id, q, limit)
        )

    @app.get("/v1/connectors/slack/workspaces/{team_id}/channels")
    async def slack_channels(
        team_id: str, q: str = "", limit: int = 25
    ) -> dict[str, Any]:
        """Channel roster for the channel typeahead: all public channels, private
        ones only where the bot is a member (Slack API constraint)."""
        from ..connectors import slack_directory as roster

        return await asyncio.to_thread(
            lambda: roster.list_channels(manager.secrets, team_id, q, limit)
        )

    @app.post("/v1/connectors/{name}/disallow")
    def connector_disallow(name: str, body: dict) -> dict[str, Any]:
        return manager.disallow_user(
            name, str(body.get("user_id", "")), str(body.get("team_id", "")) or None
        )

    @app.post("/v1/connectors/slack/approval-owners/add")
    def slack_approval_owner_add(body: dict) -> dict[str, Any]:
        return manager.set_slack_approval_owner(
            str(body.get("user_id", "")),
            add=True,
            display_name=str(body.get("name", "")),
        )

    @app.post("/v1/connectors/slack/approval-owners/remove")
    def slack_approval_owner_remove(body: dict) -> dict[str, Any]:
        return manager.set_slack_approval_owner(
            str(body.get("user_id", "")), add=False
        )

    # -- audit / browser observability ------------------------------------------
    @app.get("/v1/audit")
    def audit_list(
        limit: int = 100,
        session_id: str | None = None,
        connector: str | None = None,
        tool: str | None = None,
    ) -> dict[str, Any]:
        return {
            "events": manager.list_audit(
                limit=limit, session_id=session_id, connector=connector, tool=tool
            ),
            # 阶段 2: who answered which item, from which device (device lifecycle included).
            "inbox_events": manager.list_inbox_audit(limit=limit),
        }

    @app.get("/v1/audit/auto-allows")
    def auto_allows(
        session_id: str | None = None, limit: int = 100
    ) -> dict[str, Any]:
        """**只读**：本会话"系统替你放行了什么"（W21 §4 的记账清单；面板直接消费，本单不画界面）。"""
        return {
            "allowed": manager.auto_allow_ledger(session_id=session_id, limit=limit),
        }

    # -- paired devices (阶段 2 mobile) ------------------------------------------
    # The desktop owns the device registry: it mints the pairing challenge, it approves, it
    # revokes, and it admits mobile frames. The cloud only carries frames (and is a separate
    # Phase-2 work item); every route here is a thin envelope over the manager.

    @app.get("/v1/devices")
    def devices_list() -> dict[str, Any]:
        return manager.device_snapshot()

    @app.post("/v1/devices/pairing-code")
    def devices_pairing_code() -> dict[str, Any]:
        """Start a pairing: returns the pairing id + the one-time short code to display."""
        return manager.begin_device_pairing()

    def _require_signed_in_for_relay() -> JSONResponse | None:
        from .. import account_wall

        st = account_wall.status()
        if st.get("signed_in") is True and str(st.get("user_id") or "").strip():
            return None
        return JSONResponse(
            {
                "ok": False,
                "code": "sign_in_required_for_relay",
                "error": "Sign in to your AIKDNA ID to pair or connect your phone.",
            },
            status_code=401,
        )

    @app.post("/v1/devices/relay-pairing-code")
    async def devices_relay_pairing_code() -> Any:
        """Ask the configured mobile relay for a pairing challenge (R1 single-issuer flow).

        Cross-device relay pairing requires a signed-in AIKDNA ID.
        """
        blocked = await asyncio.to_thread(_require_signed_in_for_relay)
        if blocked is not None:
            return blocked
        return await manager.begin_relay_pairing()

    @app.post("/v1/devices/relay/connect")
    async def devices_relay_connect() -> Any:
        """Open the mobile relay socket and install its signing trust anchor (R4/R5).

        Cross-device relay connectivity requires a signed-in AIKDNA ID.
        """
        blocked = await asyncio.to_thread(_require_signed_in_for_relay)
        if blocked is not None:
            return blocked
        return await manager.start_mobile_relay()

    @app.post("/v1/devices/pairing/submit")
    def devices_pairing_submit(body: dict) -> dict[str, Any]:
        """The device's half of pairing (arrives through the cloud). Returns no credential."""
        return manager.submit_device_pairing(
            pairing_id=str(body.get("pairing_id", "")),
            code=str(body.get("code", "")),
            device_name=str(body.get("device_name", "")),
            platform=str(body.get("platform", "")),
            public_key=str(body.get("public_key", "")),
            account_id=str(body.get("account_id", "")),
        )

    @app.post("/v1/devices/pairing/{pairing_id}/decide")
    async def devices_pairing_decide(pairing_id: str, body: dict) -> dict[str, Any]:
        """Approve or deny a pending pairing request. Approval mints the device credentials."""
        return await manager.decide_device_pairing(
            pairing_id,
            approve=bool(body.get("approve", False)),
            reason=str(body.get("reason", "")),
        )

    @app.post("/v1/devices/{device_id}/revoke")
    async def devices_revoke(device_id: str, body: dict) -> dict[str, Any]:
        """Revoke exactly one device: its tokens die locally, then the cloud is told."""
        return await manager.revoke_device(
            device_id, reason=str(body.get("reason", ""))
        )

    @app.post("/v1/devices/frames")
    async def devices_frame(body: dict) -> dict[str, Any]:
        """Skeleton seam for the cloud → desktop frame leg (tests / CLI).

        The production path is the shared relay socket (``RelayHub`` provider ``mobile``); this
        route exists so the same admission logic can be exercised without a cloud. Either way the
        frame is refused unless its device is active in the local registry *right now*.
        """
        return await manager.accept_mobile_frame(body)

    # -- dispatched tasks (阶段 9: 手机派活; 阶段 10: 桌面是同一个对象的第一等现场) --------
    # One store, one runner, two entries. Reading is a list; the two actions are the two ways a
    # task can end on the desktop's say-so. There is deliberately no route that *executes* a task,
    # *reorders* one, or answers one on the phone's behalf: dispatching creates the same record the
    # phone's frame creates, and everything the run itself needs (approvals, questions, directory
    # grants) still parks in the Inbox.
    @app.get("/v1/tasks")
    def tasks_list() -> dict[str, Any]:
        """Every dispatched task, newest first: source, time, state -- and the live ones."""
        return {
            **manager.tasks_view(), "max_judgment_ids": task_selection_limit(),
            "desktop_workspace": manager.desktop_task_workspace(),
        }

    @app.post("/v1/tasks")
    async def tasks_create(body: dict) -> JSONResponse:
        """Dispatch one sentence from the desktop. Same payload rules, same store, same runner.

        ``selection`` is a desktop-only, private-side input (mobile payloads keep their
        frozen field whitelist): an exact ``{asset_id, asset_version, judgment_ids}``,
        the string ``"none"``, or omitted for legacy behavior.
        ``workspace`` optionally pins this task to an existing folder.
        """
        body = body or {}
        result = await manager.create_desktop_task(
            body.get("text"),
            body.get("selection"),
            workspace=body.get("workspace"),
            protected_authorization=body.get("protected_authorization"),
        )
        return JSONResponse(result, status_code=200 if result.get("ok") else 400)

    @app.get("/v1/tasks/{task_id}")
    def tasks_detail(task_id: str) -> JSONResponse:
        """Read one task's sanitized detail, including its judgment binding metadata."""
        result = manager.task_detail(task_id)
        return JSONResponse(result, status_code=200 if result.get("ok") else 404)

    @app.post("/v1/tasks/{task_id}/takeover")
    async def tasks_takeover(task_id: str) -> JSONResponse:
        """Take a live task over on the desktop (stops the unattended run). Idempotent."""
        result = await manager.takeover_task(task_id)
        return JSONResponse(result, status_code=200 if result.get("ok") else 404)

    @app.post("/v1/tasks/{task_id}/cancel")
    async def tasks_cancel(task_id: str) -> JSONResponse:
        """Drop a live task. Idempotent: a task that already has an outcome keeps it."""
        result = await manager.cancel_task(task_id)
        return JSONResponse(result, status_code=200 if result.get("ok") else 404)

    # -- recoverability (阶段 11) ----------------------------------------------------
    # Four routes, and the boundary is the same as it always was: "put it back" is a *human*
    # decision, so there is a read surface (snapshots / trash / what the review layer does not
    # cover), an explicit permanent action (empty the trash), and — since 2026-09-25 — the two
    # undos a person needs for the read surface to mean anything. Before those existed the surface
    # could report how much had been set aside and offer to erase it, but not say *what* was there
    # or put one file back, which made "recoverable" true of the bytes and false of the product.
    # Still deliberately absent: any route that deletes a snapshot, and any *tool* that restores
    # on the model's behalf — the agent's only recoverable-delete path stays the shell's trash
    # rewrite (see `coworker/recovery.py`).
    @app.get("/v1/recovery")
    def recovery_status() -> dict[str, Any]:
        return manager.recovery_status()

    @app.post("/v1/recovery/empty")
    async def recovery_empty() -> dict[str, Any]:
        """Explicitly and permanently empty the trash (the only thing that erases it)."""
        return manager.empty_recovery_trash()

    @app.post("/v1/recovery/trash/{entry_id}/restore")
    def recovery_restore_trash(entry_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Put one trashed entry back. Never overwrites unless the caller says so."""
        result = manager.restore_recovery_trash(
            entry_id, overwrite=bool((body or {}).get("overwrite", False))
        )
        return JSONResponse(result, status_code=200 if result.get("ok") else 409)

    @app.post("/v1/recovery/snapshots/{snapshot_id}/restore")
    def recovery_restore_snapshot(snapshot_id: str) -> dict[str, Any]:
        """Put one pre-change snapshot back over its own path (the undo of a single change)."""
        result = manager.restore_recovery_snapshot(snapshot_id)
        return JSONResponse(result, status_code=200 if result.get("ok") else 409)

    from .legacy_archive_routes import register_legacy_archive_routes

    register_legacy_archive_routes(app, manager)

    # ---- Turn-level file checkpoints and safe one-click rewind ------------- #
    from .turn_checkpoint_routes import register_turn_checkpoint_routes

    register_turn_checkpoint_routes(app, manager)

    # -- isolation reality (Track G · G3) -------------------------------------------
    # One read-only route. The fallback decision already travels in the session record; this is
    # the same answer *before* a session exists, so "will my commands be sandboxed here?" is a
    # question a person can ask, and `refused` / the named config key is the answer to "and can I
    # refuse it?". It reports and starts nothing — no container is launched to answer it.
    @app.get("/v1/executor/isolation")
    def isolation_status(workspace: str = "") -> dict[str, Any]:
        """`?workspace=` lets the report probe the sandbox for the folder commands would run in;
        without it the manager's own workspace is used, and with neither the report says
        "unprobed" rather than guessing (WG-08)."""
        return manager.isolation_status(workspace)

    # ---- Workspace Safe sandbox autonomy profile routes -------------------- #
    from .workspace_safe_routes import register_workspace_safe_routes

    register_workspace_safe_routes(app, manager)

    @app.post("/v1/executor/fallback")
    def set_executor_fallback(body: dict[str, Any] | None = None) -> Any:
        """The write half of the same question: refuse (or allow) the unisolated fallback.

        G3 (2026-09-26): the key existed and the CLI could write it, but the GUI had no route to
        write config at all — so "you can refuse the fallback" was true only for people who live
        in a terminal. This performs exactly the CLI's write (`update_global_table`, section-scoped
        and atomic); it adds no storage and no execution branch. A body without a boolean `allow`
        is refused outright instead of guessed at — a wrong guess here changes how strict this
        machine is.
        """
        if not isinstance(body, dict) or not isinstance(body.get("allow"), bool):
            return JSONResponse(
                {"ok": False, "error": 'body must be {"allow": true|false}'}, status_code=400
            )
        return manager.set_executor_fallback(body["allow"])

    # -- the direct item-body channel (阶段 6: 正文不经过中继) --------------------------
    # Why a separate route rather than a frame: the frozen frame boundary forbids a body / any
    # N1-N8 name at any depth, on both the desktop and the relay side. So the phone reads the body
    # over a **direct** request to this desktop, authenticated with the device's own access token
    # (the relay is the issuer; this desktop verifies the signature and its own roster, exactly the
    # way it admits a frame). The relay never sees this request, this response, or any byte of the
    # body — and nothing here writes the body to a log, an audit row, or disk.
    #
    # 阶段 7: the same handler is the *only* route on the optional LAN listener
    # (`coworker/server/direct_body.py`), so the reachable surface grows by one route and by
    # nothing else. The gate, the refusal codes and the no-store/no-log discipline are shared
    # verbatim because it is the same function.
    attach_direct_body_route(app, manager)

    @app.get("/v1/browser/state")
    def browser_state_get() -> dict[str, Any]:
        return manager.browser_state()

    @app.api_route("/v1/browser/screenshot", methods=["POST", "GET"])
    def browser_screenshot_post(request: Request) -> JSONResponse:
        from ..browser.session import SESSION_CLOSED

        result = manager.browser_screenshot(create=False)
        status_code = 404 if result.get("reason") == SESSION_CLOSED else 200
        return JSONResponse(
            result,
            status_code=status_code,
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/v1/browser/close")
    def browser_close_post() -> dict[str, Any]:
        return manager.browser_close()

    @app.post("/v1/browser/take-over")
    async def browser_take_over_post(request: Request) -> JSONResponse:
        body = await _optional_json_dict(request)
        reason = str(body.get("reason") or "")
        result = await asyncio.to_thread(manager.browser_take_over, reason)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/v1/browser/hand-back")
    async def browser_hand_back_post(request: Request) -> JSONResponse:
        body = await _optional_json_dict(request)
        reason = str(body.get("reason") or "")
        result = await asyncio.to_thread(manager.browser_hand_back, reason)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/v1/browser/pause")
    async def browser_pause_post(request: Request) -> JSONResponse:
        body = await _optional_json_dict(request)
        reason = str(body.get("reason") or "")
        result = await asyncio.to_thread(manager.browser_pause, reason)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/v1/browser/resume")
    async def browser_resume_post(request: Request) -> JSONResponse:
        body = await _optional_json_dict(request)
        reason = str(body.get("reason") or "")
        result = await asyncio.to_thread(manager.browser_resume, reason)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/v1/browser/navigate")
    async def browser_navigate_post(request: Request) -> JSONResponse:
        from ..browser.runtime import validate_navigation_url
        from ..browser.session import ADDRESS_GUARD_REFUSED

        body = await _optional_json_dict(request)
        raw_url = body.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            return JSONResponse(
                {
                    "ok": False,
                    "refused": True,
                    "reason": ADDRESS_GUARD_REFUSED,
                    "error": "url is required",
                },
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        blocked = validate_navigation_url(raw_url)
        if blocked:
            return JSONResponse(
                {
                    "ok": False,
                    "refused": True,
                    "reason": ADDRESS_GUARD_REFUSED,
                    "detail": blocked,
                    "error": blocked,
                },
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        result = await asyncio.to_thread(manager.browser_navigate, raw_url)
        status_code = 400 if result.get("reason") == ADDRESS_GUARD_REFUSED else 200
        return JSONResponse(
            result, status_code=status_code, headers={"Cache-Control": "no-store"}
        )

    # -- web search -------------------------------------------------------------
    @app.get("/v1/web-search")
    def web_search_get() -> dict[str, Any]:
        return manager.get_web_search()

    @app.post("/v1/web-search")
    def web_search_set(body: dict) -> dict[str, Any]:
        provider = (body or {}).get("provider", "")
        if not provider:
            return {"ok": False, "error": "provider required"}
        return manager.set_web_search(provider, (body or {}).get("api_key"))

    # -- browser run (BYO Kitesurf fallback for web_fetch, §7c-15) --------------
    @app.get("/v1/browser-run")
    def browser_run_get() -> dict[str, Any]:
        return manager.get_browser_run()

    @app.post("/v1/browser-run")
    def browser_run_set(body: dict) -> dict[str, Any]:
        return manager.set_browser_run(
            api_key=(body or {}).get("api_key"),
            account_id=(body or {}).get("account_id"),
            enabled=(body or {}).get("enabled"),
        )

    @app.delete("/v1/browser-run")
    def browser_run_delete() -> dict[str, Any]:
        return manager.clear_browser_run()

    # -- model providers (OpenAI, Ollama, …) ------------------------------------
    @app.get("/v1/providers")
    def providers_get() -> list[dict[str, Any]]:
        return manager.get_providers()

    @app.post("/v1/providers")
    def providers_set(body: dict) -> dict[str, Any]:
        from ..providers.discovery import invalidate_discovery_cache

        name = (body or {}).get("name", "")
        if not name:
            return {"ok": False, "error": "name required"}
        result = manager.set_provider(name, (body or {}).get("fields"))
        invalidate_discovery_cache(name)
        return result

    @app.delete("/v1/providers/{name}")
    def providers_remove(name: str) -> dict[str, Any]:
        from ..providers.discovery import invalidate_discovery_cache

        result = manager.remove_provider(name)
        invalidate_discovery_cache(name)
        return result

    @app.post("/v1/providers/verify")
    async def providers_verify(body: dict) -> dict[str, Any]:
        # Live read-only credential check (sync httpx) — run off the event loop.
        name = (body or {}).get("name", "") or "openai"
        return await asyncio.to_thread(
            manager.verify_provider, name, (body or {}).get("fields")
        )

    @app.get("/v1/providers/{provider}/models")
    async def providers_models(provider: str, refresh: bool = False) -> dict[str, Any]:
        # Live cached model discovery with curated matrix fallback (sync httpx off-loop).
        from ..providers.discovery import discover_provider_models

        return await asyncio.to_thread(
            discover_provider_models,
            provider,
            secrets=manager.secrets,
            refresh=bool(refresh),
        )

    # -- settings (model API key) -----------------------------------------------
    @app.get("/v1/settings")
    def settings_get() -> dict[str, Any]:
        return manager.get_settings()

    @app.post("/v1/settings/model-key")
    def settings_set_model_key(body: dict) -> dict[str, Any]:
        return manager.set_model_key((body or {}).get("api_key", ""))

    @app.post("/v1/settings/default-model")
    def settings_set_default_model(body: dict) -> dict[str, Any]:
        return manager.set_default_model((body or {}).get("model", ""))

    @app.post("/v1/settings/models/add")
    def settings_models_add(body: dict) -> dict[str, Any]:
        return manager.add_model((body or {}).get("model", ""))

    @app.post("/v1/settings/models/remove")
    def settings_models_remove(body: dict) -> dict[str, Any]:
        return manager.remove_model((body or {}).get("model", ""))

    @app.post("/v1/settings/onboarded")
    def settings_set_onboarded(body: dict) -> dict[str, Any]:
        return manager.set_onboarded(bool((body or {}).get("value", True)))

    @app.post("/v1/settings/experimental-connectors")
    def settings_set_experimental(body: dict) -> dict[str, Any]:
        return manager.set_experimental_connectors(bool((body or {}).get("value")))

    @app.post("/v1/settings/surfaces")
    def settings_set_surfaces(body: dict) -> dict[str, Any]:
        b = body or {}
        return manager.set_surfaces(chat=b.get("chat"), code=b.get("code"))

    @app.post("/v1/settings/scratch-base")
    def settings_set_scratch_base(body: dict) -> dict[str, Any]:
        return manager.set_scratch_base(str((body or {}).get("path", "")))

    @app.post("/v1/settings/nav-layout")
    def settings_set_nav_layout(body: dict) -> dict[str, Any]:
        return manager.set_nav_layout(str((body or {}).get("nav_layout", "")))

    @app.post("/v1/settings/sessions-peek")
    def settings_set_sessions_peek(body: dict) -> dict[str, Any]:
        # Sidebar: sessions shown per group before "Show more" (owner ask, 2026-07-03).
        return manager.set_sessions_peek((body or {}).get("sessions_peek", 5))

    @app.post("/v1/settings/context-bar")
    def settings_set_context_bar(body: dict) -> dict[str, Any]:
        # Composer: show the context-window fill bar, or just the popover (owner ask).
        return manager.set_context_bar((body or {}).get("context_bar", True))

    @app.post("/v1/settings/memory")
    def settings_set_memory(body: dict) -> dict[str, Any]:
        # Phase 2: personal-memory master switch (user-owned, on/off). OFF clears the
        # resident channel + tools but never touches the asset file on disk.
        return manager.set_memory_enabled((body or {}).get("enabled", True))

    @app.post("/v1/settings/pdf")
    def settings_set_pdf(body: dict) -> dict[str, Any]:
        # Token savings (owner ask, 2026-07-17): fallback mode for models without native
        # PDF support + attach-time page/size thresholds.
        b = body or {}
        return manager.set_pdf_settings(
            fallback=b.get("pdf_fallback"),
            max_pages=b.get("pdf_max_pages"),
            max_mb=b.get("pdf_max_mb"),
        )

    @app.post("/v1/settings/compaction")
    def settings_set_compaction(body: dict) -> dict[str, Any]:
        # Auto-compaction overrides (OPE-27): threshold % of the context window, the
        # absolute token cap, and the summarizer-model pin ("" → session's own model).
        b = body or {}
        return manager.set_compaction_settings(
            threshold_pct=b.get("compaction_threshold_pct"),
            cap_tokens=b.get("compaction_cap_tokens"),
            model=b.get("compaction_model"),
        )

    @app.post("/v1/settings/compaction/context-window")
    def settings_set_compaction_context_window(body: dict) -> dict[str, Any]:
        # B4 #441 per-model context override: model id → tokens (None clears). A small
        # local model compacts to a budget that fits instead of looping on the 128k
        # default guess after an overflow 400.
        b = body or {}
        return manager.set_compaction_context_window(
            model=b.get("model"), tokens=b.get("tokens")
        )

    @app.post("/v1/attachments/inspect-pdf")
    def attachments_inspect_pdf(body: dict) -> dict[str, Any]:
        # Attach-time page/size probe for the composer's threshold check. Local only.
        from ..pdf_support import inspect

        return inspect(str((body or {}).get("data_url", "")))

    # -- direct-message routing -------------------------------------------------
    @app.get("/v1/messaging/dm-route")
    def dm_route_get() -> dict[str, Any]:
        return {"dm_session": manager.dm_session()}

    @app.post("/v1/messaging/dm-route")
    def dm_route_set(body: dict) -> dict[str, Any]:
        # A falsy session_id clears the designation (DMs then park as unrouted).
        return manager.set_dm_session((body or {}).get("session_id", ""))

    if os.environ.get("COWORKER_DEBUG_INJECT") == "1":
        # Dev-only (env-gated, localhost): feed a message through the real inbound path so the
        # messaging stack can be exercised without a live bot connection. Not registered otherwise.
        @app.post("/v1/_debug/inject_inbound")
        async def debug_inject_inbound(body: dict) -> dict[str, Any]:
            from ..connectors.base import MessageEvent, SessionSource

            event = MessageEvent(
                text=str((body or {}).get("text", "")),
                source=SessionSource(
                    platform=str(body.get("platform", "slack")),
                    chat_id=str(body.get("chat_id", "C0BD7KZ1AH5")),
                    user_id=str(body.get("user_id", "U07JK68S4BH")),
                    user_name=str(body.get("user_name", "tester")),
                    chat_type=str(body.get("chat_type", "channel")),
                    chat_name=str(body.get("chat_name", "")) or None,
                    thread_id=str(body.get("thread_ts", "")) or None,
                    team_id=str(body.get("team_id", "")) or None,
                ),
                message_id=str(body.get("ts", "")) or None,
                # §31 mention router: the flag is normally computed from the raw Slack text
                # at mapping time; the injector sets it directly.
                mentions_me=bool(body.get("mentions_me")),
            )
            await manager._dispatch_inbound(event)
            return {"ok": True}

    # -- automations (scheduled tasks) ------------------------------------------
    @app.get("/v1/automations")
    def automations_list() -> dict[str, Any]:
        return manager.list_automations()

    @app.post("/v1/automations")
    def automations_create(body: dict) -> dict[str, Any]:
        result = manager.create_automation(body or {})
        manager.notify_data_changed("automations")
        return result

    @app.get("/v1/automations/{task_id}")
    def automation_get(task_id: str) -> dict[str, Any]:
        return manager.get_automation(task_id)

    @app.patch("/v1/automations/{task_id}")
    def automation_update(task_id: str, body: dict) -> dict[str, Any]:
        result = manager.update_automation(task_id, body or {})
        manager.notify_data_changed("automations")
        return result

    @app.delete("/v1/automations/{task_id}")
    def automation_delete(task_id: str) -> dict[str, Any]:
        result = manager.delete_automation(task_id)
        manager.notify_data_changed("automations")
        return result

    @app.post("/v1/automations/{task_id}/seen")
    def automations_seen(task_id: str) -> dict[str, Any]:
        result = manager.mark_automation_seen(task_id)
        manager.notify_data_changed("automations")
        return result

    @app.post("/v1/automations/{task_id}/run")
    def automation_run(task_id: str) -> dict[str, Any]:
        # Prepare a live manual run; the GUI opens the returned session and drives it.
        return manager.prepare_manual_run(task_id)

    @app.post("/v1/automations/{task_id}/runs/{run_id}/finalize")
    def automation_run_finalize(task_id: str, run_id: str) -> dict[str, Any]:
        return manager.finalize_manual_run(task_id, run_id)

    # ---- routines (阶段 1 ③): history, 试跑, confirm, events, retention -------- #
    @app.get("/v1/routines")
    def routines_list(employee: Optional[str] = None) -> dict[str, Any]:
        """Every routine as a verifiable object: state, failure streak, delivery facts.

        `employee` narrows the list to one owner (阶段 1 ③ deliverable 7) — the same filter the
        CLI's `list --employee` applies.
        """
        listed = manager.routine_history(limit=50)
        if employee:
            listed["routines"] = [
                r for r in listed["routines"] or [] if r["employee"] == employee
            ]
        return listed

    @app.get("/v1/routines/{task_id}")
    def routine_get(task_id: str, runs: int = 20) -> dict[str, Any]:
        return manager.get_routine(task_id, runs=runs)

    @app.get("/v1/automations/{task_id}/runs")
    def automation_runs(
        task_id: str,
        limit: int = 50,
        status: Optional[str] = None,
        trigger: Optional[str] = None,
        since: Optional[float] = None,
        include_test_runs: bool = True,
    ) -> dict[str, Any]:
        """Run history for one routine (阶段 1 ③ deliverable 1) — every field the CLI shows,
        including duration, failure kind and the per-run delivery record."""
        if manager.task_store.get(task_id) is None:
            return {"ok": False, "error": "not found"}
        return {
            "ok": True,
            **manager.routine_history(
                task_id,
                limit=limit,
                status=status,
                trigger=trigger,
                since=since,
                include_test_runs=include_test_runs,
            ),
        }

    @app.post("/v1/automations/{task_id}/test-run")
    async def automation_test_run(task_id: str) -> dict[str, Any]:
        """试跑 — a REAL headless run (real side effects), marked in history as trigger=test."""
        result = await manager.test_run_automation(task_id)
        manager.notify_data_changed("automations")
        return result

    @app.post("/v1/automations/{task_id}/confirm")
    def automation_confirm(task_id: str, body: dict | None = None) -> dict[str, Any]:
        """Human confirmation after the consecutive-failure stop-loss tripped."""
        return manager.confirm_routine(task_id, note=str((body or {}).get("note") or ""))

    @app.post("/v1/routines/events")
    async def routines_event(body: dict) -> dict[str, Any]:
        """Inject an inbound event (阶段 1 ③ deliverable 4).

        The production producer is inbound channel/DM traffic; this endpoint is the seam a
        channel adapter — or a test stub, when no real channel is wired — posts to. Idempotent
        by `event_id`: the same event twice fires each subscribed routine exactly once.
        """
        body = body or {}
        source = str(body.get("source") or "inbox")
        key = str(body.get("key") or "message")
        result = await manager.dispatch_event(
            source,
            key,
            event_id=str(body.get("event_id") or ""),
            payload=body.get("payload") if isinstance(body.get("payload"), dict) else {},
        )
        if result.get("matched"):
            manager.notify_data_changed("automations")
        return result

    @app.post("/v1/routines/prune")
    def routines_prune(body: dict | None = None) -> dict[str, Any]:
        """Enforce the run-history retention ceiling now (the scheduler also sweeps at start)."""
        body = body or {}
        return manager.prune_routine_history(
            keep=body.get("keep"), max_age_days=body.get("max_age_days")
        )

    # ---- KDNA asset panel (Phase 3) ---------------------------------------- #
    from .kdna_routes import register_kdna_routes

    register_kdna_routes(app, manager)

    # ---- F0 native KDNA contract (exact CLI 0.43.2; registered, not GUI-wired) ---- #
    from .kdna_native_routes import register_kdna_native_routes

    register_kdna_native_routes(app, manager)

    # ---- B1c first-run "run locally" flow ---------------------------------- #
    from .local_setup_routes import register_local_setup_routes

    register_local_setup_routes(app, manager)

    # ---- B2 judgment library (pure .kdna + JSON index) --------------------- #
    from .library_routes import register_library_routes

    register_library_routes(app, manager)

    # ---- K14 feedback-to-judgment loop, attribution, and persistent Domains  #
    from .kdna_feedback_routes import register_kdna_feedback_routes

    register_kdna_feedback_routes(app, manager, library_provider=manager.kdna_library)

    # ---- Deliverable version stacks, diffs, and version-bound decisions ---- #
    from .project_deliverable_routes import register_project_deliverable_routes

    register_project_deliverable_routes(app, manager)

    # ---- Single-task explicit authorization for personal encrypted .kdna --- #
    register_protected_task_routes(app, manager, desktop_authenticated=_request_authenticated)

    # ---- Lightweight zero-dependency Office (.docx/.pptx) preview ---------- #
    from .office_preview_routes import register_office_preview_routes

    register_office_preview_routes(app, manager)

    # ---- C1 goal-engineering loop (contract + state machine + audit) ------- #
    from .goal_routes import register_goal_routes

    register_goal_routes(app, manager)

    # ---- W10.2 subagent task-card read surface (read-only REST) ------------ #
    from .subagent_routes import register_subagent_routes

    register_subagent_routes(app, manager)

    # ---- Reader-parity native login-wall auth routes ----------------------- #
    register_wall_auth_routes(app, manager)

    # ---- Wave E Pillar E1: Sleep-Time memory consolidation (strict K14) ---- #
    from .memory_consolidation_routes import register_memory_consolidation_routes

    register_memory_consolidation_routes(app, manager)

    # ---- Wave E Pillar E2: unified capability gateway & dual-model routing - #
    from .capability_routes import register_capability_routes

    register_capability_routes(app, manager)

    from .routing_routes import register_routing_routes

    register_routing_routes(app, manager)

    # ---- Wave E Pillar E3: task-level Git worktree isolation & diffs ------- #
    from .project_worktree_routes import register_project_worktree_routes

    register_project_worktree_routes(app, manager)

    # ---- Wave 2: Soul KDNA, Unified Bi-Temporal Memory, Notes, Creation Studio ---- #
    from .soul_routes import register_soul_routes

    register_soul_routes(app, manager)

    from .unified_memory_routes import register_unified_memory_routes

    register_unified_memory_routes(app, manager)

    from .notes_routes import register_notes_routes

    register_notes_routes(app, manager)

    from .creation_studio_routes import register_creation_studio_routes

    register_creation_studio_routes(app, manager)

    @app.websocket("/ws/session/{session_id}")
    async def ws_session(ws: WebSocket, session_id: str) -> None:
        from .. import account_wall
        restart = getattr(manager, "local_development_restart", None)
        if restart and restart.blocks_claims():
            await ws.close(code=1013)
            return
        if not _websocket_authenticated(ws) or not await asyncio.to_thread(account_wall.production_allowed):
            await ws.close(code=1008)
            return
        # CORS never gates WebSockets, so a cross-site page could otherwise open this socket
        # and drive the session into tool calls. Reject a disallowed browser Origin before
        # accepting the handshake (1008 = policy violation).
        if not _origin_allowed(ws.headers.get("origin")):
            await ws.close(code=1008)
            return
        await ws.accept(subprotocol="kdna-work" if api_token else None)
        try:
            manager._check_member_conversation(session_id)
        except MemberConversationError as exc:
            await ws.send_json({"type": "input_rejected", "data": {
                "session_id": session_id, "code": exc.code, "error": str(exc),
            }})
            await ws.close(code=1008)
            return
        agent = ws.query_params.get("agent") or "code"
        lease = None
        remove_listener = lambda: None
        if manager.assistant_project_runtime.protected_session(session_id):
            await ws.close(code=1008)  # Existing attempt is readable, never an ordinary chat input.
            return
        if manager._is_project_attempt(session_id):
            try:
                access.check(session_id)
            except AssistantIdentityError:
                await ws.close(code=1008)
                return
        if access.binding(session_id):
            try:
                frame = await asyncio.wait_for(ws.receive_json(), timeout=8)
                if not isinstance(frame, dict) or frame.get("type") != "assistant_context":
                    raise AssistantIdentityError("account_context_required")
                lease = await asyncio.to_thread(access.authenticate, frame.get("context", ""))
                access.check(session_id, lease)
            except WebSocketDisconnect:
                return
            except (AssistantIdentityError, asyncio.TimeoutError, ValueError):
                await ws.close(code=1008)
                return
            loop = asyncio.get_running_loop()
            def revoke():
                loop.call_soon_threadsafe(lambda: asyncio.create_task(ws.close(code=1008)))
            remove_listener = access.listen(revoke)
        lease_token = request_lease.set(lease)
        async def send_frame(message):
            if not await asyncio.to_thread(account_wall.production_allowed):
                await ws.close(code=1008)
                raise WebSocketDisconnect(code=1008)
            if lease and not access.live(lease):
                raise WebSocketDisconnect(code=1008)
            await ws.send_json(message)
        from .session_view import SessionView
        from .message_receipts import valid_client_message_id, message_digest, message_receipts
        async def close_failed_view():
            await ws.close(code=1011, reason="Session state changed; reconnect to synchronize.")
        viewer = SessionView(send_frame, on_failure=close_failed_view)
        send_json = viewer.send

        # All four interactive prompts (approval / question / directory / plan) are parked as Inbox
        # items and awaited via inbox.wait — so they survive a dropped socket (redelivered on
        # reconnect) and can be resolved from any surface. `visibility` decides where they SHOW:
        # Unattended → the cross-session Inbox; attended → inline in this session only. The agent
        # stays blocked until the item is resolved (live WS response, REST, or a bound channel).
        def _visibility() -> str:
            return (
                VIS_INBOX
                if manager.unattended.is_unattended(session_id)
                else VIS_INLINE
            )

        async def _mirror(item) -> None:
            # Unattended items mirror to a bound channel as buttons (see mirror_inbox_item).
            await manager.mirror_inbox_item(item)

        def _route() -> str:
            return manager.inbox_routing.route_for(session_id, agent)

        async def approver(_request) -> ApprovalOutcome:
            # The persisted Inbox item owns the actionable WS prompt identity.
            item = manager.inbox.add_approval(
                session_id,
                f"Run `{_request.tool_name}`?",
                body="\n".join(
                    p
                    for p in (
                        (getattr(_request, "reason", "") or "").strip(),
                        args_preview(getattr(_request, "arguments", None)),
                    )
                    if p
                ),
                inbox=_route(),
                visibility=_visibility(),
                # Automation-run context (manual "Run now" rides this socket): lets the
                # card offer the task-persistent "Allow every time" (§25). {} elsewhere.
                data=manager.approval_prompt_data(session_id, _request),
                tool_call_id=getattr(_request, "tool_call_id", None),
            )
            if (
                item.state == "pending"
            ):  # freshly raised (not a durable-resume re-raise)
                manager.persist_session(
                    session_id
                )  # the pending tool call is now on disk
                await manager.publish_prompt(item)
                if item.visibility == VIS_INBOX:
                    await _mirror(item)
            resolution = await manager.inbox.wait(item.id)
            # Accept every vocabulary: the live card sends once/always_tool/always_command/
            # always_task/deny; the Inbox / a channel send allow/always/deny.
            return manager.approval_outcome(resolution, _request, session_id)

        async def question_asker(args: dict, tool_call_id=None) -> dict:
            # ask_user (engine does NOT emit the event — we do, only when attended).
            from ..tools.ask import answer_result, question_item_fields

            fields = question_item_fields(args)
            if fields is None:  # engine guards too; belt-and-braces
                return {"answer": "", "error": "no question"}
            item = manager.inbox.add_question(
                session_id,
                inbox=_route(),
                visibility=_visibility(),
                tool_call_id=tool_call_id,
                **fields,
            )
            if item.state == "pending":
                manager.persist_session(session_id)
                await manager.publish_prompt(item)
                if item.visibility == VIS_INBOX:
                    await _mirror(item)
            return answer_result(item.questions, await manager.inbox.wait(item.id))

        async def directory_requester(args: dict, tool_call_id=None) -> dict:
            # Park and publish its identity before awaiting/applying the grant.
            item = manager.inbox.add_directory(
                session_id,
                "请求访问一个文件夹",
                body=str(args.get("reason", "")),
                inbox=_route(),
                visibility=_visibility(),
                data={
                    "path": str(args.get("path", "")),
                    "writable": bool(args.get("writable", False)),
                },
                tool_call_id=tool_call_id,
            )
            if item.state == "pending":
                manager.persist_session(session_id)
                await manager.publish_prompt(item)
                if item.visibility == VIS_INBOX:
                    await _mirror(item)
            resp = _parse_json(
                await manager.inbox.wait(item.id)
            )  # {granted, path, writable}
            if not resp.get("granted"):
                return {"granted": False, "reason": "the user declined the request"}
            path = (resp.get("path") or args.get("path") or "").strip()
            if not path:
                return {"granted": False, "error": "no directory was provided"}
            writable = bool(resp.get("writable", args.get("writable", False)))
            res = manager.add_root(session_id, path, writable)
            if not res.get("ok"):
                return {
                    "granted": False,
                    "error": res.get("error", "could not grant access"),
                }
            primary = next(
                (
                    r
                    for r in res.get("roots", [])
                    if r.get("path")
                    and Path(r["path"]).expanduser().resolve()
                    == Path(path).expanduser().resolve()
                ),
                None,
            )
            return {
                "granted": True,
                "path": (primary or {}).get("path", path),
                "writable": writable,
            }

        async def plan_approver(_args: dict, tool_call_id=None) -> dict:
            # Park and publish its identity before awaiting the verdict.
            item = manager.inbox.add_plan(
                session_id,
                "Approve the plan?",
                body=str(_args.get("plan", "")),
                inbox=_route(),
                visibility=_visibility(),
                tool_call_id=tool_call_id,
            )
            if item.state == "pending":
                manager.persist_session(session_id)
                await manager.publish_prompt(item)
                if item.visibility == VIS_INBOX:
                    await _mirror(item)
            resp = _parse_json(
                await manager.inbox.wait(item.id)
            )  # {approved, mode, feedback}
            if not resp.get("approved"):
                return {
                    "approved": False,
                    "feedback": resp.get("feedback") or "the user rejected the plan",
                }
            return {"approved": True, "mode": resp.get("mode") or "interactive"}

        async def _apply_model(model: Optional[str]) -> None:
            # Mid-session rebind is allowed (roadmap item 3, supersedes the 2026-07-04
            # lock): history is canonical and providers convert per call. A real switch
            # appends a persisted notice; broadcast it so live views render the marker
            # and update their header. Never rebind mid-turn — the running loop reads
            # `engine.model` per iteration and a mixed turn is exactly the breakage the
            # old lock existed to prevent.
            if not model or manager.is_running(session_id):
                return
            notice = engine.switch_model(model)
            if notice is None:  # same model, or first bind on a fresh session
                return
            manager.persist_session(session_id)
            await manager.broadcast_session(
                session_id,
                {"type": "model_changed", "data": {"model": model, "text": notice}},
            )

        async def _resolve_prompt(message: dict, expected_kind: str) -> None:
            raw_id = message.get("prompt_id")
            # Never echo an attacker-controlled object or oversized identifier.
            prompt_id = raw_id if isinstance(raw_id, str) and len(raw_id) <= 256 else None

            async def reject(reason: str, *, unavailable: bool = False) -> None:
                await send_json({"type": "input_rejected", "data": {
                    "code": "prompt_response_rejected", "prompt_id": prompt_id,
                    "prompt_kind": expected_kind, "session_id": session_id, "message": reason,
                    "prompt_unavailable": unavailable,
                }})

            async def reply_with_current_resolution(item) -> None:
                if (item.state == "resolved" and item.resolved_via
                        and item.resolved_by != "system" and item.resolution is not None):
                    await send_json({"type": "prompt_response_accepted", "data": {
                        "prompt_id": item.id, "prompt_kind": item.kind,
                        "session_id": session_id, "resolution": item.resolution,
                    }})
                else:
                    await reject("This prompt is no longer pending.", unavailable=True)

            if not prompt_id or not prompt_id.strip():
                await reject("A valid prompt_id is required.")
                return
            item = manager.inbox.get(prompt_id)
            if item is None or item.session_id != session_id or item.kind != expected_kind:
                await reject("This prompt is not pending for this session and response type.", unavailable=True)
                return
            if item.state != "pending":
                await reply_with_current_resolution(item)
                return

            if expected_kind == "approval":
                from ..permissions import PUBLIC_READONLY_WEB_TOOLS

                resolution = message.get("decision")
                if not isinstance(resolution, str) or resolution not in {
                    "once", "always_tool", "always_command", "always_task", "project_scope",
                    "allow_public_web_turn", "deny",
                }:
                    await reject("Invalid approval decision.")
                    return
                tool_name = str((item.data or {}).get("tool", ""))
                # "project_scope" answers the project-delegation card only: it is one
                # approval for that project's own workspace, never a tool-wide grant.
                if resolution == "project_scope" and tool_name not in EXPLICIT_PROJECT_APPROVAL_TOOLS:
                    await reject("This approval does not offer project scope.")
                    return
                is_reconfirm = bool((item.data or {}).get("reconfirmation"))
                if resolution == "allow_public_web_turn" and (
                    not is_reconfirm or tool_name not in PUBLIC_READONLY_WEB_TOOLS
                ):
                    await reject("This approval does not offer turn-wide public web access.")
                    return
                if is_reconfirm and resolution not in {"once", "allow_public_web_turn", "deny"}:
                    await reject("This confirmation only applies to this action.")
                    return
            elif expected_kind == "question":
                resolution = message.get("answer")
                if not isinstance(resolution, str):
                    await reject("The answer must be a string.")
                    return
            elif expected_kind == "directory":
                granted = message.get("granted")
                path = message.get("path", "")
                writable = message.get("writable", False)
                if (type(granted) is not bool or not isinstance(path, str)
                        or type(writable) is not bool or (granted and not path.strip())):
                    await reject("Directory responses require a boolean decision and a valid path.")
                    return
                resolution = json.dumps({"granted": granted, "path": path, "writable": writable})
            else:
                approved = message.get("approved")
                mode = message.get("mode", "interactive")
                feedback = message.get("feedback", "")
                if (type(approved) is not bool or not isinstance(mode, str)
                        or mode not in {"interactive", "auto"} or not isinstance(feedback, str)):
                    await reject("Invalid plan decision, mode or feedback.")
                    return
                resolution = json.dumps({"approved": approved, "mode": mode, "feedback": feedback})
            # Background: the resume must not run inside this socket's receive loop. A resumed
            # turn that parks again on a fresh prompt would otherwise block the very client that
            # answered from answering the next one (it ran out the WS keepalive and dropped the
            # socket). The manager serializes the resume through the same running/idle guard, so
            # the answer is taken here and the turn still runs alone.
            try:
                if not await manager.resolve_inbox(prompt_id, resolution, background=True, via="in-app"):
                    await reply_with_current_resolution(item)
            except MemberConversationError as exc:
                await reject(str(exc))

        async def _set_mode(message: dict) -> None:
            raw_id = message.get("request_id")
            request_id = raw_id if (
                isinstance(raw_id, str) and 0 < len(raw_id) <= 128 and raw_id.strip()
            ) else None

            async def reject(reason: str) -> None:
                await send_json({"type": "input_rejected", "data": {
                    "code": "permission_mode_rejected", "session_id": session_id,
                    "mode": engine.permissions.mode.value, "request_id": request_id,
                    "message": reason,
                }})

            if "request_id" in message and request_id is None:
                await reject("request_id must be a non-empty string of at most 128 characters.")
                return
            try:
                mode = Mode(message.get("mode"))
            except (TypeError, ValueError):
                await reject("Invalid permission mode.")
                return
            result = await manager.set_permission_mode(session_id, mode, request_id)
            if not result["ok"]:
                await reject(result["error"])

        workspace = ws.query_params.get("workspace")
        try:
            # Attach only already-connected MCP tools synchronously on WS connect so
            # cold/slow stdio or HTTP MCP servers never stall the `ready` handshake.
            # `run_turn` calls `refresh_claimed_mcp_tools` (connect=True) before every
            # turn's first provider request.
            mcp_tools = await manager.prepare_mcp_tools(
                session_id, workspace=workspace, agent=agent, connect=False
            )
            engine = manager.get_engine(
                session_id,
                workspace=workspace,
                agent=agent,
                approver=approver,
                extra_tools=mcp_tools,
                directory_requester=directory_requester,
                plan_approver=plan_approver,
                question_asker=question_asker,
            )
        except KdnaTaskBindingError as exc:
            # F3-2: a task whose judgment binding no longer verifies must not open
            # as an unexplained 500. The task detail stays readable over HTTP; the
            # socket gets one stable, code-bearing error instead of running without
            # the selected judgments (and without falling back to the active capsule).
            remove_listener()
            request_lease.reset(lease_token)
            await send_json({
                "type": "error",
                "data": {
                    "error": "这条任务使用的判断当前不可用，无法打开会话；任务详情仍可查看。",
                    "code": "kdna_binding_unavailable",
                    "raw": exc.code,
                    "session_id": session_id,
                },
            })
            await ws.close()
            return
        except Exception:
            remove_listener()
            request_lease.reset(lease_token)
            raise
        if engine is None:
            remove_listener()
            request_lease.reset(lease_token)
            await send_json(
                {
                    "type": "error",
                    "data": {
                        "error": "no valid workspace — choose a project folder first"
                    },
                }
            )
            await ws.close()
            return
        # Auto-compaction failure prompt (OPE-27): only an ATTENDED session may be asked
        # Retry/Trim — unattended runs auto-trim (the policy in engine._compact_now).
        engine.is_attended = lambda: _visibility() == VIS_INLINE
        def durable_receipts():
            # A failed save must never be turned into an accepted delivery by a
            # later reconnect reading only the engine's unsaved in-memory tail.
            record = manager.session_store.load(session_id)
            persisted = message_receipts(record.messages if record else [])
            live = message_receipts(engine.messages)
            return {key: digest for key, digest in live.items() if key in persisted and persisted[key] == digest}
        # Subscribe before taking the synchronous snapshot. Events arriving while
        # ready is sent are queued behind it, rather than disappearing between an
        # HTTP history request and websocket registration.
        manager.register_session_client(session_id, viewer.publish)
        try:
            await viewer.start(
                {
                    "type": "ready",
                    "data": {
                        "session_id": session_id,
                        "agent": getattr(engine, "agent_name", "code"),
                        "model": engine.model,
                        "mode": engine.permissions.mode.value,
                        "work_judgment_available": engine.work_judgment_resolver is not None,
                        "accepted_client_message_ids": list(durable_receipts()),
                        "snapshot": {
                            **manager.session_messages_snapshot(session_id),
                            "running": manager.is_running(session_id),
                        },
                        "workspace": (
                            str(getattr(engine, "executor").cwd)
                            if getattr(engine, "executor", None)
                            else None
                        ),
                        "command_trust": manager.workspace_command_trust(
                            str(getattr(engine, "audit_context", {}).get("workspace", ""))
                        ),
                    },
                }
            )

        except Exception:
            manager.unregister_session_client(session_id, viewer.publish)
            remove_listener()
            request_lease.reset(lease_token)
            raise

        # Checkpoint events: persist mid-turn so a crash/quit can't eat the conversation.
        # turn_start = the user message just landed (a brand-new session gets its row here,
        # not at connect — empty never-used sessions shouldn't appear in Recents);
        # permission_required/directory_requested = parked indefinitely on the user;
        # iteration_end = a model response + its tool results completed.
        _CHECKPOINTS = {
            "turn_start",
            "permission_required",
            "directory_requested",
            "plan_proposed",
            "iteration_end",
        }

        async def run_turn(content, *, retry: bool = False, display=None, preparation=None,
                           client_message_id=None, client_message_digest=None, judgment_selection=None,
                           protected_authorization=None, ephemeral: bool = False,
                           soul_muted: bool = False) -> None:
            # The receive loop atomically claims this session before scheduling the task.
            # Keeping the claim outside prevents two back-to-back frames from both starting.
            automation_run = manager.begin_manual_run(session_id)
            failure = None
            delivery_turn_id = ""
            terminal_status = ""
            ack_sent = False
            initial_saved = False
            try:
                if lease and not access.live(lease):
                    return
                delivery_source = None if retry else manager.project_delivery_source(session_id)
                delivery_turn_id = (manager.restore_project_delivery(session_id, engine) if retry
                                    else (delivery_source or {}).get("source_turn_id", ""))

                async def _prepare_mcp() -> bool:
                    nonlocal failure
                    if lease and not access.live(lease):
                        return False
                    try:
                        prepared = await manager.refresh_claimed_mcp_tools(
                            session_id, engine, preparation
                        )
                    except Exception:
                        prepared = False
                    if not prepared:
                        failure = "Turn preparation stopped or changed; no new model request was started."
                        await manager.broadcast_session(session_id, {"type": "input_rejected", "data": {
                            "code": "turn_preparation_refused", "error": failure,
                            "client_message_id": client_message_id,
                        }})
                        return False
                    # Re-project codemode tool directory now that MCP tools are refreshed.
                    engine._refresh_tool_directory(force=True)
                    return True

                async def _persist_and_ack_user_message() -> None:
                    nonlocal ack_sent, initial_saved
                    if lease and not access.live(lease):
                        return
                    # Persist the user message durably and emit user_message_accepted
                    # IMMEDIATELY before slow MCP connection, Auto KDNA preloading,
                    # memory/soul retrieval, workspace scan, or LLM first token.
                    if client_message_id or delivery_turn_id:
                        manager.save(session_id, engine)
                        initial_saved = True
                    if client_message_id:
                        ack_sent = True
                        await manager.broadcast_session(session_id, {"type": "user_message_accepted", "data": {
                            "session_id": session_id, "client_message_id": client_message_id,
                        }})

                if retry:
                    if not await _prepare_mcp():
                        return
                    events = engine.retry()
                else:
                    events = engine.run(
                        content,
                        display=display,
                        **({"project_delivery": delivery_source} if delivery_source else {}),
                        **({
                            "client_message_id": client_message_id,
                            "client_message_digest": client_message_digest,
                        } if client_message_id else {}),
                        **({"judgment_selection": judgment_selection} if judgment_selection is not None else {}),
                        **({"protected_authorization": protected_authorization} if protected_authorization is not None else {}),
                        **({"ephemeral": True} if ephemeral else {}),
                        **({"soul_muted": True} if soul_muted else {}),
                        on_user_message_ready=_persist_and_ack_user_message,
                        before_loop=_prepare_mcp,
                    )
                async for event in manager.project_delivery_events(session_id, engine, events, delivery_turn_id):
                    if lease and not access.live(lease):
                        engine.request_interrupt()
                    manager.observe_automation_event(automation_run, event)
                    if event.type.value == "turn_start" and client_message_id and not ack_sent:
                        # Fallback guard if an engine path reached turn_start without the early ACK callback.
                        if not delivery_turn_id:
                            manager.save(session_id, engine)
                            initial_saved = True
                        ack_sent = True
                        await manager.broadcast_session(session_id, {"type": "user_message_accepted", "data": {
                            "session_id": session_id, "client_message_id": client_message_id,
                        }})
                    # Broadcast to every socket viewing this session (this socket included — it's a
                    # registered client), so a second view of the same session stays in sync too.
                    await manager.broadcast_session(
                        session_id, {"type": event.type.value, "data": event.data}
                    )
                    if event.type.value in {"error", "interrupted"}:
                        failure = str((event.data or {}).get("error") or event.type.value)
                    elif event.type.value == "turn_end":
                        terminal_status = str((event.data or {}).get("status") or "")
                    if event.type.value in _CHECKPOINTS and not (
                        event.type.value == "turn_start"
                        and (delivery_turn_id or (initial_saved and "work_judgment" not in (event.data or {})))
                    ):
                        manager.save(session_id, engine)
                if delivery_turn_id and terminal_status == "completed" and failure is None:
                    await manager.finalize_project_delivery(session_id, engine, delivery_turn_id)
            except KdnaTaskBindingError as exc:
                failure = exc.message
                await manager.broadcast_session(session_id, {"type": "input_rejected", "data": {
                    "code": exc.code, "error": failure, "client_message_id": client_message_id,
                }})
            except asyncio.CancelledError:
                failure = "Automation run interrupted"
                raise
            except Exception as exc:
                failure = str(exc) or type(exc).__name__
                raise
            finally:
                try:
                    manager.save(session_id, engine)
                finally:
                    manager.complete_manual_run(automation_run, engine, error=failure)
                    manager.mark_idle(session_id)
                    if getattr(engine, "_pending_client_message", None) == (client_message_id, client_message_digest):
                        engine._pending_client_message = None
                    await manager.broadcast_session(
                        session_id, {"type": "turn_done", "data": {}}
                    )

        # This socket is now a live view of the session; background turns (channel delivery,
        # self-wake, durable resume) broadcast here too, not just locally driven run_turns.
        inbound_times: deque[float] = deque()

        async def reject_input(
            reason: str, *, code: Optional[str] = None, item: Any = None
        ) -> None:
            # Input validation failures are not provider failures and must not offer "Retry"
            # or flush an in-progress assistant stream in the GUI. A gate refusal additionally
            # names what it is about — `code`, and the pending prompt it belongs to when there is
            # one — so the surface can point at that card (N4). `data.error` stays byte-identical
            # for clients that only read the human-readable text.
            frame: dict[str, Any] = {"type": "input_rejected", "data": {"error": reason}}
            if code is not None:
                frame["code"] = code
                frame["data"]["code"] = code
            if received_client_message_id is not None:
                frame["data"]["client_message_id"] = received_client_message_id
            if item is not None:
                frame["prompt_id"] = item.id
                frame["prompt_kind"] = item.kind
                frame["session_id"] = session_id
            await send_json(frame)

        async def claim_turn(*, retry: bool = False, content=None, display=None,
                             client_message_id=None, client_message_digest=None, judgment_selection=None,
                             protected_authorization=None, ephemeral: bool = False,
                             soul_muted: bool = False) -> None:
            # A new message must not splice into a session that is suspended on an unanswered
            # prompt: it would corrupt the turn history into an illegal tool_calls/user shape
            # (provider 400) AND drop the durable-resume anchor (W3-A0 F1/F2). Refuse before
            # claiming the session so a rejected message leaves no trace. `retry` re-runs an
            # errored tail, not a suspended prompt, so it is never gated.
            if not retry:
                from ..sessions import session_temporary_mode

                existing_temporary = session_temporary_mode(engine.messages)
                if existing_temporary is False and ephemeral:
                    await reject_input(
                        "Temporary mode is chosen before the first message. Start a new conversation to use it.",
                        code="client_temporary_mode_locked",
                    )
                    return
                if existing_temporary is not None:
                    ephemeral = existing_temporary
                conflict = manager.pending_prompt_conflict(session_id)
                if conflict is not None:
                    await reject_input(
                        conflict,
                        code="pending_prompt_conflict",
                        item=manager.pending_prompt_item(session_id),
                    )
                    return
            try:
                preparation = manager.claim_work_turn(session_id, engine)
            except MemberConversationError as exc:
                await reject_input(str(exc), code=exc.code)
                return
            if preparation is None:
                await reject_input(
                    "This session is already running a turn. Wait for it to finish or stop it.",
                    code="client_turn_in_flight",
                )
                return
            if client_message_id:
                engine._pending_client_message = (client_message_id, client_message_digest)
            asyncio.create_task(run_turn(content, retry=retry, display=display, preparation=preparation,
                client_message_id=client_message_id, client_message_digest=client_message_digest,
                judgment_selection=judgment_selection,
                protected_authorization=protected_authorization,
                ephemeral=ephemeral,
                soul_muted=soul_muted))

        received_client_message_id = None
        try:
            while True:
                received_client_message_id = None
                try:
                    message = await ws.receive_json()
                    if not await asyncio.to_thread(account_wall.production_allowed):
                        engine.request_interrupt()
                        await ws.close(code=1008)
                        return
                    if lease and not access.live(lease):
                        engine.request_interrupt()
                        await ws.close(code=1008)
                        return
                except (json.JSONDecodeError, UnicodeDecodeError):
                    await reject_input("Invalid WebSocket message: expected JSON.",
                                       code="ws_message_invalid_json")
                    continue

                now = asyncio.get_running_loop().time()
                while (
                    inbound_times
                    and now - inbound_times[0] > _WS_RATE_LIMIT_WINDOW_SECONDS
                ):
                    inbound_times.popleft()
                if len(inbound_times) >= _WS_RATE_LIMIT_COUNT:
                    await reject_input("Too many WebSocket messages; reconnect and try again.",
                                       code="ws_rate_limited")
                    await ws.close(code=1008)
                    return
                inbound_times.append(now)

                if not isinstance(message, dict):
                    await reject_input("Invalid WebSocket message: expected an object.",
                                       code="ws_message_invalid_shape")
                    continue
                kind = message.get("type")
                if not isinstance(kind, str):
                    await reject_input("Invalid WebSocket message: missing string type.",
                                       code="ws_message_missing_type")
                    continue
                if (kind in {"user_message", "retry"} and manager._is_project_attempt(session_id)
                        and not manager._is_member_conversation(session_id)):
                    # Task attempts retain their history and live approvals.
                    # New dialogue belongs to the member's persistent contact;
                    # task retries still enter through the project task API.
                    if valid_client_message_id(message.get("client_message_id")):
                        received_client_message_id = message["client_message_id"]
                    await reject_input(
                        "这段任务执行记录只供查看。请返回该项目员工的持续对话发送新消息。",
                        code="project_attempt_read_only",
                    )
                    continue
                if kind == "approval":
                    await _resolve_prompt(message, "approval")
                elif kind == "directory_response":
                    await _resolve_prompt(message, "directory")
                elif kind == "plan_response":
                    await _resolve_prompt(message, "plan")
                elif kind == "question_response":
                    await _resolve_prompt(message, "question")
                elif kind == "interrupt":
                    engine.request_interrupt()
                elif kind == "retry":
                    # Re-run after a provider error (engine guards on the error-notice
                    # tail, so a stray frame is a no-op that still ends with turn_done).
                    await claim_turn(retry=True)
                elif kind == "set_mode":
                    await _set_mode(message)
                elif kind == "set_model":
                    model = message.get("model")
                    if model is not None and not isinstance(model, str):
                        await reject_input("Invalid model: expected a string.",
                                           code="client_model_invalid")
                    else:
                        await _apply_model(model)
                elif kind == "user_message":
                    raw_client_id = message.get("client_message_id")
                    if raw_client_id is not None and not valid_client_message_id(raw_client_id):
                        await reject_input("Invalid client_message_id.", code="client_message_id_invalid")
                        continue
                    received_client_message_id = raw_client_id
                    raw_text = message.get("text")
                    if raw_text is None:
                        raw_text = ""
                    if not isinstance(raw_text, str):
                        await reject_input("Invalid message text: expected a string.",
                                           code="client_text_invalid")
                        continue
                    text = raw_text.strip()
                    raw_attachments = message.get("attachments")
                    attachments = [] if raw_attachments is None else raw_attachments
                    # Reject an oversized frame instead of buffering it into a turn. Send a
                    # visible error so the surface can tell the user, and drop the message.
                    if not isinstance(attachments, list):
                        await reject_input("Invalid attachments: expected a list.",
                                           code="client_attachments_invalid")
                        continue
                    reject = None
                    # 候选 1 (WF-16 第二批): every branch below used to refuse with a sentence
                    # and no machine-readable code, so the surface could only answer the generic
                    # 这条消息没有被接受。 The code is what the surface keys its own sentence on.
                    reject_code = "client_attachments_invalid"
                    if len(text) > _MAX_MESSAGE_TEXT_CHARS:
                        reject = (
                            f"Message too long ({len(text)} chars; "
                            f"limit {_MAX_MESSAGE_TEXT_CHARS})."
                        )
                        reject_code = "client_text_invalid"
                    elif len(attachments) > _MAX_ATTACHMENTS:
                        reject = (
                            f"Too many attachments ({len(attachments)}; "
                            f"limit {_MAX_ATTACHMENTS})."
                        )
                    elif any(not isinstance(a, dict) for a in attachments):
                        reject = "Invalid attachment: expected an object."
                    elif _json_value_size(attachments) > _MAX_ATTACHMENTS_BYTES:
                        reject = "Attachments too large (limit 15 MB per message)."
                    else:
                        for attachment in attachments:
                            attachment_kind = attachment.get("kind")
                            name = attachment.get("name")
                            mime = attachment.get("mime")
                            if attachment_kind not in {"image", "pdf", "text"}:
                                reject = "Invalid attachment kind."
                            elif name is not None and (
                                not isinstance(name, str) or len(name) > 1024
                            ):
                                reject = "Invalid attachment name."
                            elif mime is not None and (
                                not isinstance(mime, str) or len(mime) > 255
                            ):
                                reject = "Invalid attachment MIME type."
                            elif attachment_kind == "image":
                                data = attachment.get("data_url")
                                if (
                                    not isinstance(data, str)
                                    or not data.startswith("data:image/")
                                    or ";base64," not in data
                                    or len(data) > MAX_IMAGE_CHARS
                                ):
                                    reject = "Invalid or oversized image attachment."
                            elif attachment_kind == "pdf":
                                data = attachment.get("data_url")
                                if (
                                    not isinstance(data, str)
                                    or not data.startswith(
                                        "data:application/pdf;base64,"
                                    )
                                    or len(data) > MAX_PDF_CHARS
                                ):
                                    reject = "Invalid or oversized PDF attachment."
                            else:
                                body = attachment.get("text")
                                if (
                                    not isinstance(body, str)
                                    or len(body) > MAX_TEXT_CHARS
                                ):
                                    reject = "Invalid or oversized text attachment."
                            if reject is not None:
                                break
                    if reject is not None:
                        await reject_input(reject, code=reject_code)
                        continue
                    # The composer sends its visible model with every message — the FIRST
                    # one binds the session (race-proof across reconnects; see api.ts
                    # Session.userMessage), later ones may switch it (notice persisted).
                    model = message.get("model")
                    if model is not None and not isinstance(model, str):
                        await reject_input("Invalid model: expected a string.",
                                           code="client_model_invalid")
                        continue
                    judgment_selection = message.get("judgment_selection")
                    protected_authorization = message.get("protected_authorization")
                    raw_ephemeral = message.get("ephemeral", False)
                    raw_soul_muted = message.get("soul_muted", False)
                    if not isinstance(raw_ephemeral, bool):
                        await reject_input(
                            "Invalid ephemeral: expected a boolean.",
                            code="client_ephemeral_invalid",
                        )
                        continue
                    if not isinstance(raw_soul_muted, bool):
                        await reject_input(
                            "Invalid soul_muted: expected a boolean.",
                            code="client_soul_muted_invalid",
                        )
                        continue
                    if protected_authorization is not None and not isinstance(protected_authorization, (dict, list)):
                        await reject_input(
                            "Invalid protected_authorization: expected an object or list of objects.",
                            code="KDNA_TASK_PROTECTED_AUTHORIZATION_INVALID",
                        )
                        continue
                    if judgment_selection is not None:
                        if not raw_client_id or engine.work_judgment_resolver is None:
                            await reject_input("This conversation does not support selecting judgments.",
                                               code="KDNA_WORK_SELECTION_UNAVAILABLE")
                            continue
                        try:
                            check_task_selection(judgment_selection)
                        except KdnaTaskBindingError as exc:
                            await reject_input(exc.message, code=exc.code)
                            continue
                    elif protected_authorization is not None:
                        await reject_input(
                            "protected_authorization requires an explicit protected judgment_selection.",
                            code="KDNA_TASK_PROTECTED_AUTHORIZATION_UNSUPPORTED",
                        )
                        continue
                    digest = message_digest(text=text, attachments=attachments, model=model,
                                            skill=message.get("skill"), judgment_selection=judgment_selection) if raw_client_id else None
                    if raw_client_id:
                        receipts = message_receipts(engine.messages)
                        pending = getattr(engine, "_pending_client_message", None)
                        prior = receipts.get(raw_client_id)
                        if raw_client_id in receipts or (pending and pending[0] == raw_client_id):
                            if (prior if raw_client_id in receipts else pending[1]) != digest:
                                await reject_input("This client_message_id belongs to different message content.",
                                                   code="client_message_id_conflict")
                            elif raw_client_id in receipts and raw_client_id in durable_receipts():
                                await send_json({"type": "user_message_accepted", "data": {
                                    "session_id": session_id, "client_message_id": raw_client_id,
                                }})
                            elif raw_client_id in receipts:
                                await reject_input("Message persistence is unconfirmed; inspect this conversation before resending.",
                                                   code="client_message_unconfirmed")
                            else:
                                await send_json({"type": "user_message_pending", "data": {
                                    "session_id": session_id, "client_message_id": raw_client_id,
                                }})
                            continue
                    # Force-run (SKILLS-SPEC §4.1 #3): the composer's `/skill` pick rides as a
                    # separate field. Validated against the session's effective menu — a muted
                    # or unknown skill is a visible error, never a silent no-op (§4.6 #15).
                    # The model-facing framing goes into `content`; the transcript shows the
                    # user's literal "/name …" line via the `_display` sidecar (one bubble).
                    skill = message.get("skill")
                    display = None
                    display_text = text
                    if skill is not None:
                        if not isinstance(skill, str) or not skill.strip():
                            await reject_input("Invalid skill: expected a name.",
                                               code="client_skill_invalid")
                            continue
                        skill = skill.strip()
                        menu = manager.effective_skill_names(session_id, workspace)
                        if skill not in menu:
                            await reject_input(
                                f"Skill '{skill}' is not available in this session.",
                                code="client_skill_invalid",
                            )
                            continue
                        display = f"/{skill}" + (f" {text}" if text else "")
                        display_text = display
                        text = (
                            f'Use the skill "{skill}" for this request: first call '
                            f'load_skill("{skill}") and follow its instructions.'
                            + (f"\n\n{text}" if text else "")
                        )
                    await _apply_model(model)
                    if text or attachments:
                        content, attachment_display = build_user_message(
                            text, attachments, display_text=display_text
                        )
                        if attachment_display is not None:
                            display = attachment_display
                        await claim_turn(content=content, display=display,
                            client_message_id=raw_client_id, client_message_digest=digest,
                            judgment_selection=judgment_selection,
                            protected_authorization=protected_authorization,
                            ephemeral=raw_ephemeral,
                            soul_muted=raw_soul_muted)
                else:
                    await reject_input(f"Unknown WebSocket message type: {kind}.",
                                       code="client_message_type_unknown")
        except WebSocketDisconnect:
            pass
        finally:
            manager.unregister_session_client(session_id, viewer.publish)
            remove_listener()
            request_lease.reset(lease_token)

    @app.websocket("/ws/events")
    async def ws_events(ws: WebSocket) -> None:
        """App-wide event stream (session-independent): the GUI keeps one open for
        pushes like automation_run_started (the UX-026 toast). Read-only — inbound
        frames are ignored; the receive loop just detects disconnect."""
        from .. import account_wall
        if not _websocket_authenticated(ws) or not await asyncio.to_thread(account_wall.production_allowed):
            await ws.close(code=1008)
            return
        if not _origin_allowed(ws.headers.get("origin")):
            await ws.close(code=1008)
            return
        await ws.accept(subprotocol="kdna-work" if api_token else None)
        lease = None
        async def send_event(message):
            if not await asyncio.to_thread(account_wall.production_allowed):
                await ws.close(code=1008)
                return
            if lease and not access.live(lease):
                return
            filtered = access.filter(message, lease)
            if filtered is not None:
                await ws.send_json(filtered)
        manager.register_event_client(send_event)
        try:
            while True:
                try:
                    frame = await ws.receive_json()
                    if not await asyncio.to_thread(account_wall.production_allowed):
                        await ws.close(code=1008)
                        return
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(frame, dict) and frame.get("type") == "assistant_context":
                    try:
                        lease = await asyncio.to_thread(access.authenticate, frame.get("context", ""))
                    except AssistantIdentityError:
                        await ws.close(code=1008)
                        return
        except WebSocketDisconnect:
            pass
        finally:
            manager.unregister_event_client(send_event)

    return app


def _parse_json(s: str) -> dict[str, Any]:
    """Parse a structured Inbox resolution (directory/plan carry their reply as a JSON string)."""
    try:
        v = json.loads(s) if s else {}
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def _openai_response(model: str, turn: AssistantTurn) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": turn.text or ""}
    if turn.tool_calls:
        message["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
            }
            for tc in turn.tool_calls
        ]
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex[:12],
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": turn.finish_reason or "stop",
            }
        ],
    }
