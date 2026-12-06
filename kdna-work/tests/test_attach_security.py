"""Negative security regression tests for coworker.server.attach (v0.1.6.1 hotfix).

Covers:
1. Unauthenticated /v1/health returns ONLY {"status": "ok"} and NEVER injects upstream.token.
2. Malformed Host headers are rejected with 403 invalid_host (DNS rebinding protection).
3. Disallowed Origin headers on state-changing HTTP methods return 403 disallowed_origin.
4. Query-param ?token= is strictly restricted to GET/HEAD /v1/sessions/*/artifacts/stream
   (all other paths/methods return 401 and never reach upstream).
5. Streaming request-body cap enforces 413 even on chunked requests without Content-Length.
6. Proxy WebSockets reject disallowed Origin and malformed Host headers with close code 1008.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from coworker.server import attach as attach_mod
from coworker.server.attach import create_attach_app
from coworker.service.discovery import ServiceRecord

LOCAL_TOKEN = "attach-local-secret"
OWNER_TOKEN = "owner-upstream-secret"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _SpyUpstream:
    """Real loopback FastAPI upstream that records every HTTP/WS call it receives."""

    def __init__(self) -> None:
        self.port = _free_port()
        self.requests: list[dict[str, Any]] = []
        self.ws_connections: list[dict[str, Any]] = []
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> ServiceRecord:
        spy = self
        upstream_app = FastAPI()

        @upstream_app.get("/v1/health")
        async def health(request: Request):
            spy.requests.append(
                {
                    "method": request.method,
                    "path": request.url.path,
                    "query": request.url.query,
                    "headers": dict(request.headers),
                }
            )
            # Even if upstream didn't strip fields, the attach proxy must not inject
            # upstream.token and must return only {"status": "ok"} to unauth callers.
            return {
                "status": "ok",
                "model": "owner-secret-model",
                "default_workspace": "/tmp/owner-workspace",
                "edge": {"mode": "local", "sealed": False, "crypto_available": True},
            }

        @upstream_app.api_route(
            "/{path:path}",
            methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
        )
        async def catch_all(request: Request, path: str):
            body = await request.body()
            spy.requests.append(
                {
                    "method": request.method,
                    "path": "/" + path,
                    "query": request.url.query,
                    "headers": dict(request.headers),
                    "body_len": len(body),
                }
            )
            return JSONResponse({"ok": True, "path": "/" + path, "body_len": len(body)})

        @upstream_app.websocket("/{path:path}")
        async def ws_echo(websocket: WebSocket, path: str):
            spy.ws_connections.append(
                {
                    "path": "/" + path,
                    "headers": dict(websocket.headers),
                }
            )
            await websocket.accept(subprotocol="kdna-work")
            await websocket.send_text(json.dumps({"ok": True}))
            await websocket.close()

        config = uvicorn.Config(
            upstream_app,
            host="127.0.0.1",
            port=self.port,
            log_level="error",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("spy upstream did not start in time")

        return ServiceRecord(
            pid=1,
            port=self.port,
            host="127.0.0.1",
            token=OWNER_TOKEN,
            state_dir="/tmp",
            started_at="2026-12-06T00:00:00Z",
            mode="standalone",
            version="0.1.6.1",
        )

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)


@pytest.fixture()
def attach_env():
    spy = _SpyUpstream()
    record = spy.start()
    app = create_attach_app(upstream=record, local_token=LOCAL_TOKEN)
    try:
        yield spy, app
    finally:
        spy.stop()


def test_unauthenticated_health_returns_minimal_ok_and_never_injects_upstream_token(
    attach_env,
):
    spy, app = attach_env
    with TestClient(app) as client:
        # 1. Bare unauthenticated /v1/health
        res = client.get("/v1/health")
        assert res.status_code == 200
        assert res.json() == {"status": "ok"}
        assert len(spy.requests) == 1
        assert "x-kdna-work-token" not in spy.requests[0]["headers"]

        # 2. Forged wrong token header on /v1/health must also never forward or inject
        res_bad = client.get("/v1/health", headers={"X-Kdna-Work-Token": "wrong-token"})
        assert res_bad.status_code == 200
        assert res_bad.json() == {"status": "ok"}
        assert len(spy.requests) == 2
        assert "x-kdna-work-token" not in spy.requests[1]["headers"]

        # 3. Authenticated /v1/health injects owner token and returns full health
        res_auth = client.get("/v1/health", headers={"X-Kdna-Work-Token": LOCAL_TOKEN})
        assert res_auth.status_code == 200
        body = res_auth.json()
        assert body["status"] == "ok"
        assert body["model"] == "owner-secret-model"
        assert spy.requests[2]["headers"].get("x-kdna-work-token") == OWNER_TOKEN


def test_attach_rejects_malformed_host_and_disallowed_origin(attach_env):
    spy, app = attach_env
    with TestClient(app) as client:
        for bad_host in (
            "evil.example",
            "evil.example:8765",
            "127.0.0.1.evil.example:8765",
            "attacker.local",
        ):
            r = client.get("/v1/health", headers={"Host": bad_host})
            assert r.status_code == 403, (bad_host, r.status_code, r.text)
            assert r.json()["error"] == "invalid_host"

        # Disallowed Origin on mutating requests -> 403
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            r = client.request(
                method,
                "/v1/stop-all",
                headers={
                    "X-Kdna-Work-Token": LOCAL_TOKEN,
                    "Origin": "https://evil.example",
                },
            )
            assert r.status_code == 403, (method, r.status_code, r.text)
            assert r.json()["error"] == "disallowed_origin"

        # None of those malicious requests reached upstream
        assert spy.requests == []

        # Allowed Host + allowed Origin pass through cleanly
        ok = client.post(
            "/v1/stop-all",
            headers={
                "Host": "127.0.0.1:8765",
                "Origin": "tauri://localhost",
                "X-Kdna-Work-Token": LOCAL_TOKEN,
            },
        )
        assert ok.status_code == 200
        assert len(spy.requests) == 1
        assert spy.requests[0]["headers"].get("x-kdna-work-token") == OWNER_TOKEN


def test_attach_restricts_query_token_strictly_to_artifact_stream_get_head(attach_env):
    spy, app = attach_env
    with TestClient(app) as client:
        # Non-stream paths with ?token= MUST return 401
        for path in ("/v1/sessions", "/v1/agents", "/v1/settings", "/v1/memory"):
            r = client.get(path, params={"token": LOCAL_TOKEN})
            assert r.status_code == 401, (path, r.status_code)
        # Mutating method even on /artifacts/stream with ?token= MUST return 401
        r_post = client.post(
            "/v1/sessions/sess-1/artifacts/stream",
            params={"path": "demo.png", "token": LOCAL_TOKEN},
        )
        assert r_post.status_code == 401
        assert spy.requests == []

        # GET and HEAD on /v1/sessions/{id}/artifacts/stream with ?token= succeed
        for method in ("GET", "HEAD"):
            r_ok = client.request(
                method,
                "/v1/sessions/sess-1/artifacts/stream",
                params={"path": "demo.png", "token": LOCAL_TOKEN},
            )
            assert r_ok.status_code == 200
        assert len(spy.requests) == 2
        for req in spy.requests:
            assert req["headers"].get("x-kdna-work-token") == OWNER_TOKEN
            assert "token=" not in req["query"]
            assert "path=demo.png" in req["query"]


def test_attach_enforces_streaming_cap_on_chunked_request_without_content_length(
    attach_env, monkeypatch
):
    spy, app = attach_env
    monkeypatch.setattr(attach_mod, "_MAX_BUFFERED_REQUEST_BYTES", 64)

    async def _send_chunked(chunks: list[bytes]) -> httpx.Response:
        async def body_gen():
            for chunk in chunks:
                yield chunk

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8765"
        ) as client:
            return await client.post(
                "/v1/chunked-upload",
                headers={
                    "X-Kdna-Work-Token": LOCAL_TOKEN,
                    "Transfer-Encoding": "chunked",
                },
                content=body_gen(),
            )

    # Oversized chunked body (3 * 30 = 90 > 64) with no Content-Length -> 413
    too_big = asyncio.run(_send_chunked([b"a" * 30, b"b" * 30, b"c" * 30]))
    assert too_big.status_code == 413
    assert spy.requests == []

    # Under-limit chunked body (2 * 20 = 40 <= 64) -> 200
    within_cap = asyncio.run(_send_chunked([b"x" * 20, b"y" * 20]))
    assert within_cap.status_code == 200
    assert len(spy.requests) == 1
    assert spy.requests[0]["body_len"] == 40


def test_attach_websocket_rejects_disallowed_origin_and_malformed_host(attach_env):
    spy, app = attach_env
    with TestClient(app) as client:
        # Disallowed Origin on WebSocket -> closed with 1008
        with pytest.raises(WebSocketDisconnect) as exc_origin:
            with client.websocket_connect(
                "/ws/events",
                headers={
                    "Origin": "https://evil.example",
                    "Sec-WebSocket-Protocol": f"kdna-work, {LOCAL_TOKEN}",
                },
            ):
                pass
        assert exc_origin.value.code == 1008

        # Malformed Host on WebSocket -> closed with 1008
        with pytest.raises(WebSocketDisconnect) as exc_host:
            with client.websocket_connect(
                "/ws/events",
                headers={
                    "Host": "evil.example:8765",
                    "Origin": "tauri://localhost",
                    "Sec-WebSocket-Protocol": f"kdna-work, {LOCAL_TOKEN}",
                },
            ):
                pass
        assert exc_host.value.code == 1008

        # Neither rejected WS connection reached upstream
        assert spy.ws_connections == []

        # Valid loopback Host + allowed Origin + valid token succeeds
        with client.websocket_connect(
            "/ws/events",
            headers={
                "Host": "127.0.0.1:8765",
                "Origin": "tauri://localhost",
                "Sec-WebSocket-Protocol": f"kdna-work, {LOCAL_TOKEN}",
            },
        ) as ws:
            payload = json.loads(ws.receive_text())
            assert payload == {"ok": True}
        assert len(spy.ws_connections) == 1
        assert OWNER_TOKEN in spy.ws_connections[0]["headers"].get(
            "sec-websocket-protocol", ""
        )
