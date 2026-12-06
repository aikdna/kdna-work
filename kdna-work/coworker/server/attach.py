"""Attach-client server: a desktop shell talks to a server that already owns the state.

A second `kdna-work-server` process (the one the desktop shell spawns at launch) may find the
state directory already owned — the usual case being an installed managed service. Instead of
refusing (which would leave the window on "Starting coworker…") or competing for the state
(which would corrupt `inbox.json` / `automation.db`), the second process becomes a **thin
client**: it serves the same HTTP/WebSocket surface on its own port and forwards everything to
the owner, attaching the owner's token.

Properties that make this safe rather than clever:

* it opens **no** state file — no `InboxStore`, no `automation.db`, no prefs/secrets — so the
  single-owner invariant holds by construction (`tests/test_standalone_service.py` asserts the
  state files are byte-identical while the attach client serves);
* it is still the desktop shell's child, so quitting the app kills the client and nothing else
  (the managed service keeps running);
* the owner's token never reaches the webview: the client keeps its own token for its clients
  and only presents the owner's token upstream.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional
from urllib.parse import parse_qsl, urlencode

import httpx
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.middleware.cors import CORSMiddleware

from ..service.discovery import ServiceRecord
from .app import (
    _ALLOWED_ORIGIN_RE,
    _QUERY_TOKEN_PATH_RE,
    _WS_MAX_FRAME_BYTES,
    _host_allowed,
    _origin_allowed,
    enforce_host_and_origin,
)

# Hop-by-hop headers must not be forwarded (RFC 9110 §7.6.1); content-length is re-derived by
# the client library, and the CORS headers are re-issued by this app for the webview origin.
_REQUEST_STRIP = {
    "host",
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-protocol",
    "sec-websocket-extensions",
    "x-kdna-work-token",
}
_RESPONSE_STRIP = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "content-encoding",  # httpx already decompressed the body
    "access-control-allow-origin",
    "access-control-allow-credentials",
    "access-control-allow-headers",
    "access-control-allow-methods",
    "access-control-expose-headers",
    "access-control-max-age",
}
_TOKENLESS_PATHS = {"/v1/health"}
_BODYLESS_METHODS = {"GET", "HEAD", "OPTIONS"}
# Forwarded request bodies are buffered rather than streamed. Reason (measured on this
# checkout): httpx 0.28.1 + httpcore write a chunked body *without* the
# `Transfer-Encoding: chunked` header, so uvicorn answers 400 "Invalid HTTP request received"
# for every POST/PATCH through the proxy. Buffering makes httpx emit `Content-Length`, which is
# correct on the wire. Local-only traffic, and the guard below bounds memory.
_MAX_BUFFERED_REQUEST_BYTES = 512 * 1024 * 1024


def _api_token_from_env() -> str:
    import os

    return os.environ.get("COWORKER_API_TOKEN", "")


def create_attach_app(*, upstream: ServiceRecord, local_token: Optional[str] = None) -> FastAPI:
    token = _api_token_from_env() if local_token is None else local_token
    client = httpx.AsyncClient(timeout=None, follow_redirects=False)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            await client.aclose()

    app = FastAPI(title="coworker-attach", version="0.0.0", lifespan=lifespan)
    app.state.upstream = upstream

    def _authenticated(request: Request) -> bool:
        provided = request.headers.get("x-kdna-work-token", "")
        if not provided:
            req_path = request.scope.get("path") or request.url.path
            if request.method in ("GET", "HEAD") and _QUERY_TOKEN_PATH_RE.fullmatch(req_path):
                provided = request.query_params.get("token", "")
        return bool(token and provided and _compare(provided, token))

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        req_path = request.scope.get("path") or request.url.path
        if (
            not token
            or request.method == "OPTIONS"
            or req_path in _TOKENLESS_PATHS
            or _authenticated(request)
        ):
            return await call_next(request)
        return JSONResponse(
            {"error": "missing or invalid kdna work sidecar token"}, status_code=401
        )

    app.middleware("http")(enforce_host_and_origin)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=_ALLOWED_ORIGIN_RE.pattern,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.api_route(
        "/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    )
    async def forward(request: Request, path: str) -> Response:
        req_path = request.scope.get("path") or request.url.path
        authed = (not token) or _authenticated(request)
        query = request.url.query
        if query and _QUERY_TOKEN_PATH_RE.fullmatch(req_path):
            pairs = [
                (k, v)
                for k, v in parse_qsl(query, keep_blank_values=True)
                if k != "token"
            ]
            query = urlencode(pairs)
        url = f"{upstream.url}/{path}"
        if query:
            url = f"{url}?{query}"
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in _REQUEST_STRIP
        }
        if upstream.token and authed:
            headers["x-kdna-work-token"] = upstream.token
        declared = (request.headers.get("content-length") or "").strip()
        if declared and declared.isdigit() and int(declared) > _MAX_BUFFERED_REQUEST_BYTES:
            return JSONResponse(
                {"error": "request body too large to forward through the attach client"},
                status_code=413,
            )
        content: Any = None
        if request.method not in _BODYLESS_METHODS:
            buf = bytearray()
            async for chunk in request.stream():
                if not chunk:
                    continue
                if len(buf) + len(chunk) > _MAX_BUFFERED_REQUEST_BYTES:
                    return JSONResponse(
                        {"error": "request body too large to forward through the attach client"},
                        status_code=413,
                    )
                buf.extend(chunk)
            content = bytes(buf)
        upstream_request = client.build_request(
            request.method, url, headers=headers, content=content
        )
        response = await client.send(upstream_request, stream=True)
        if req_path == "/v1/health" and token and not authed and response.status_code == 200:
            await response.aclose()
            return JSONResponse({"status": "ok"}, status_code=200)
        response_headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in _RESPONSE_STRIP
        }
        return StreamingResponse(
            _relay(response),
            status_code=response.status_code,
            headers=response_headers,
            media_type=None,
        )

    @app.websocket("/{path:path}")
    async def forward_ws(websocket: WebSocket, path: str) -> None:
        import websockets

        client_host = getattr(websocket.client, "host", None)
        if not _host_allowed(websocket.headers.get("host"), client_host):
            await websocket.close(code=1008)
            return
        if not _origin_allowed(websocket.headers.get("origin")):
            await websocket.close(code=1008)
            return
        offered = {
            part.strip()
            for part in websocket.headers.get("sec-websocket-protocol", "").split(",")
            if part.strip()
        }
        if token and not any(_compare(part, token) for part in offered):
            await websocket.close(code=1008)
            return
        query = websocket.url.query
        url = f"{upstream.ws_url}/{path}" + (f"?{query}" if query else "")
        subprotocols = ["kdna-work"] + ([upstream.token] if upstream.token else [])
        try:
            async with websockets.connect(
                url,
                subprotocols=subprotocols,
                origin=websocket.headers.get("origin"),
                max_size=_WS_MAX_FRAME_BYTES,
                open_timeout=15,
            ) as owner:
                await websocket.accept(subprotocol="kdna-work" if token else None)
                await _bridge(websocket, owner)
        except WebSocketDisconnect:
            return
        except Exception:
            try:
                await websocket.close(code=1011)
            except Exception:
                pass

    return app


def _compare(left: str, right: str) -> bool:
    import secrets

    return bool(left and right and secrets.compare_digest(left, right))


async def _relay(response: httpx.Response) -> AsyncIterator[bytes]:
    try:
        async for chunk in response.aiter_raw():
            yield chunk
    finally:
        await response.aclose()


async def _bridge(client_ws: WebSocket, owner_ws: Any) -> None:
    """Pump frames both ways until either side closes."""

    async def client_to_owner() -> None:
        while True:
            message = await client_ws.receive()
            kind = message.get("type")
            if kind == "websocket.disconnect":
                return
            if message.get("text") is not None:
                await owner_ws.send(message["text"])
            elif message.get("bytes") is not None:
                await owner_ws.send(message["bytes"])

    async def owner_to_client() -> None:
        async for message in owner_ws:
            if isinstance(message, str):
                await client_ws.send_text(message)
            else:
                await client_ws.send_bytes(message)

    tasks = [
        asyncio.create_task(client_to_owner()),
        asyncio.create_task(owner_to_client()),
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for task in done:
        exception = task.exception()
        if exception is not None:
            raise exception
    await owner_ws.close()
