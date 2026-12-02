#!/usr/bin/env python3
"""B7 §7c-15 — BYO Browser Run (Kitesurf) fallback connector hermetic e2e.

Runs the REAL connector code (`coworker.web.browser_run.BrowserRunFetcher` +
`make_web_fetch_tool`) against an in-process MOCK Cloudflare Browser Run
endpoint: a local HTTP server for session-create/close and a real WebSocket
CDP server that speaks the flat-session protocol. No network, no real token.

Proves the acceptance contract end to end:

1. B7 default — a URL the direct HTTP path can fetch never contacts Browser Run.
2. Fallback success — B7 fails -> Kitesurf text returned with `via: "kitesurf"`.
3. Quota guard — HTTP 429 -> B7's result kept + hint logged, no user error.
4. Flat-session attach — the connector uses Target.attachToTarget({flatten:true})
   and scopes page commands by sessionId (Kitesurf's documented pattern).

Exit 0 on all-green, 1 otherwise (no network path, fully hermetic).
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Hermetic: no real DNS resolution, no real Cloudflare contact. The address
# guard resolves everything to a public test IP.
os.environ.setdefault("COWORKER_STATE_DIR", "/tmp/kdna-e2e-browser-run-state")
# Hermetic on proxied shells too (self-hosted runner included): nothing here
# may leave the host, so ambient proxy vars must not reroute loopback traffic.
for _proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_proxy_var, None)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kdna-work"))

import httpx  # noqa: E402

from coworker.secrets import SecretStore  # noqa: E402
from coworker.web import guard  # noqa: E402
from coworker.web.browser_run import PROFILE, BrowserRunFetcher  # noqa: E402
from coworker.web.fetch import make_web_fetch_tool  # noqa: E402

ORIG_GETADDRINFO = guard.socket.getaddrinfo


def _public_resolve(host, port, *a, **k):
    """Address-guard resolver: real IPs (the mock servers' 127.0.0.1) resolve to
    themselves; hostnames resolve to a public test IP so the guard lets them
    through without any real DNS."""
    import ipaddress

    try:
        ipaddress.ip_address(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port))]
    except ValueError:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]


# CDP handler assertion failures are captured across threads.
CDP_VIOLATIONS: list[str] = []


# -- mock Browser Run HTTP endpoint ------------------------------------------
class _MockHTTP(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    page_text = "Kitesurf e2e body text"
    create_status = 200
    create_calls: list[str] = []
    delete_calls: list[str] = []

    def log_message(self, *a):
        pass

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length:
            self.rfile.read(length)

    def do_POST(self):
        self._read_body()
        if "devtools/browser" not in self.path:
            self.send_error(404)
            return
        _MockHTTP.create_calls.append(self.path)
        body = json.dumps(
            {
                "sessionId": "E2E-SESSION-1",
                "webSocketDebuggerUrl": self.server.ws_url,
            }
        ).encode()
        self.send_response(type(self).create_status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def do_DELETE(self):
        self._read_body()
        _MockHTTP.delete_calls.append(self.path)
        body = b'{"status":"closed"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()


# -- mock Browser Run CDP WebSocket ------------------------------------------
def _cdp_server(ws_url_final: dict):
    """Run a real WebSocket CDP server on the loopback. Each connection speaks
    the flat-session protocol: createTarget -> attachToTarget(flatten) ->
    page-scoped commands (Page.enable / Page.navigate / Runtime.evaluate)."""

    from websockets.sync.server import serve

    def handler(conn):
        def recv():
            raw = conn.recv()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            return json.loads(raw)

        while True:
            try:
                msg = recv()
            except Exception:
                return
            mid = msg.get("id", 0)
            method = msg.get("method", "")
            try:
                if method == "Target.createTarget":
                    conn.send(json.dumps({"id": mid, "result": {"targetId": "E2E-TARGET-1"}}))
                elif method == "Target.attachToTarget":
                    params = msg.get("params", {})
                    if params.get("flatten") is not True:
                        CDP_VIOLATIONS.append("attachToTarget without flatten:true")
                    conn.send(json.dumps({"id": mid, "result": {"sessionId": "E2E-PAGE-1"}}))
                elif method == "Page.enable":
                    conn.send(json.dumps({"id": mid, "result": {}}))
                elif method == "Page.navigate":
                    if msg.get("sessionId") != "E2E-PAGE-1":
                        CDP_VIOLATIONS.append("Page.navigate without flat sessionId")
                    conn.send(json.dumps({"id": mid, "result": {}}))
                elif method == "Runtime.evaluate":
                    if msg.get("sessionId") != "E2E-PAGE-1":
                        CDP_VIOLATIONS.append("Runtime.evaluate without flat sessionId")
                    conn.send(
                        json.dumps(
                            {
                                "id": mid,
                                "result": {
                                    "result": {
                                        "type": "object",
                                        "value": {
                                            "text": _MockHTTP.page_text,
                                            "title": "E2E page",
                                            "url": "https://final.e2e.example/",
                                        },
                                    }
                                },
                            }
                        )
                    )
                else:
                    conn.send(json.dumps({"id": mid, "result": {}}))
            except Exception as exc:  # noqa: BLE001
                CDP_VIOLATIONS.append(f"CDP handler error: {exc}")
                return

    with serve(handler, "127.0.0.1", 0) as server:
        ws_url_final["url"] = f"ws://127.0.0.1:{server.socket.getsockname()[1]}"
        server.serve_forever()  # accepts connections in this thread


def _start_mock() -> tuple[ThreadingHTTPServer, dict]:
    ws_url: dict = {}
    threading.Thread(target=_cdp_server, args=(ws_url,), daemon=True).start()
    while "url" not in ws_url:
        time.sleep(0.01)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockHTTP)
    httpd.ws_url = ws_url["url"]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, ws_url


# -- the tool under test -----------------------------------------------------
def _make_tool(secrets, base_url: str):
    """The real connector: real BrowserRunFetcher over the mock endpoints, and a
    B7 path forced to fail (so the fallback is the only way to fetch)."""
    fetcher = BrowserRunFetcher(
        secrets,
        api_base=base_url,
        settle_seconds=0.0,
        http_client=httpx.Client(),
    )
    return make_web_fetch_tool(secrets, fetcher=fetcher)


def main() -> int:
    httpd, _ = _start_mock()
    base_url = f"http://127.0.0.1:{httpd.server_address[1]}/api"

    import tempfile

    secrets = SecretStore(str(Path(tempfile.mkdtemp(prefix="br-e2e-")) / "s.json"))
    secrets.put(PROFILE, {"api_key": "e2e-token", "account_id": "e2e-acct", "enabled": True})

    # B7 default probe: patch the tool's B7 httpx path so the fetch succeeds
    # for the marker URL and fails everywhere else.
    import coworker.web.fetch as fetch_mod

    real_httpx_client = httpx.Client

    def _stub_b7(fetch_success_url: str):
        marker_host = httpx.URL(fetch_success_url).host

        def _client(**kw):
            class _B7Transport(httpx.BaseTransport):
                def handle_request(self, request):
                    # DNS pinning (web.guard._pinned, 1b29d5a) rewrites request.url to
                    # the vetted address; the logical host survives in the Host header.
                    # Match the marker by logical host, else by the raw (unpinned) URL.
                    host = (request.headers.get("host") or request.url.host or "").split(":")[0]
                    if host == marker_host or str(request.url) == fetch_success_url:
                        return httpx.Response(
                            200,
                            headers={"content-type": "text/html; charset=utf-8"},
                            content=b"<html><body><h1>Direct e2e body</h1></body></html>",
                            request=request,
                        )
                    return httpx.Response(503, content=b"e2e b7 failure", request=request)

            kw["transport"] = _B7Transport()
            return real_httpx_client(**kw)

        httpx.Client = _client

    try:
        guard.socket.getaddrinfo = _public_resolve
        tool = _make_tool(secrets, base_url)

        # 1. B7 default — a fetchable URL never contacts Browser Run.
        _MockHTTP.create_calls.clear()
        _MockHTTP.delete_calls.clear()
        _stub_b7("https://ok.e2e.example/")
        out = tool("https://ok.e2e.example/")
        assert out.get("text") == "Direct e2e body", f"B7 default violated: {out}"
        assert "via" not in out, f"fallback marker on B7 path: {out}"
        assert not _MockHTTP.create_calls, "Browser Run contacted on a B7-success URL"
        print("✓ B7 default — direct fetch wins, fallback untouched")

        # 2. Fallback success — B7 fails -> Kitesurf text with `via`.
        _MockHTTP.create_calls.clear()
        _MockHTTP.delete_calls.clear()
        out = tool("https://needs-browser.e2e.example/")
        assert out.get("via") == "kitesurf", f"no kitesurf fallback: {out}"
        assert out.get("text") == "Kitesurf e2e body text", f"wrong text: {out}"
        assert _MockHTTP.create_calls, "Browser Run session was never created"
        assert _MockHTTP.delete_calls, "Browser Run session was never closed"
        print("✓ fallback success — B7 fails, Kitesurf returns text, session closed")

        # 3. Quota guard — HTTP 429 keeps B7's result + hint, never an error.
        _MockHTTP.create_status = 429
        _MockHTTP.create_calls.clear()
        _MockHTTP.delete_calls.clear()
        out = tool("https://quota.e2e.example/")
        assert "fetch failed" in out.get("error", ""), f"quota surfaced as error: {out}"
        assert out.get("note") == "browser-run fallback unavailable", f"no hint: {out}"
        print("✓ quota guard — HTTP 429 keeps B7 result + logged hint, no user error")

        # 4. Flat-session attach was exercised on the wire (asserts recorded).
        assert not CDP_VIOLATIONS, f"CDP flat-session contract violated: {CDP_VIOLATIONS}"
        print("✓ CDP flat-session attach exercised (flatten + sessionId scoping)")

    finally:
        httpd.shutdown()
        httpx.Client = real_httpx_client
        guard.socket.getaddrinfo = ORIG_GETADDRINFO

    print("\nALL BROWSER RUN FALLBACK E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
