"""Tests for the BYO Browser Run (Kitesurf) fallback connector (§7c-15).

No network, no real Cloudflare token: a local mock Browser Run endpoint serves
the session-create HTTP call and a fake CDP WebSocket. Covers the fallback
contract end to end:

- B7 default: no BYO profile -> B7 only, fallback never called.
- Quota guard: HTTP 429 / 503 / time-limit -> B7's result kept, hint logged,
  never a user-facing error.
- Fallback success: B7 fails -> Kitesurf text returned with `via: "kitesurf"`.
- Address guard: a blocked URL refuses before any session is created.
- Settings REST surface: set / disable / rollback; token never returned.
"""

from __future__ import annotations

import json
import time
from typing import Any, Optional

import httpx
import pytest

from coworker.secrets import SecretStore
from coworker.tools.registry import ToolRegistry
from coworker.tools.spill import TOOL_OUTPUT_MAX_CHARS
from coworker.web import guard
from coworker.web.browser_run import (
    PROFILE,
    BrowserRunFetcher,
    QuotaError,
    _browser_run_profile,
    make_browser_run_fetcher,
)
from coworker.web.fetch import make_web_fetch_tool


# -- helpers -----------------------------------------------------------------
def _patch_network(monkeypatch, status: int = 200, content: bytes = b"ok"):
    """Point the address guard at a public IP and the B7 httpx.Client at a
    fake transport, so the direct HTTP path is fully offline and deterministic."""

    def _resolve(*a, **k):
        return [(None, None, 6, "", ("1.2.3.4", 80))]

    monkeypatch.setattr(guard.socket, "getaddrinfo", _resolve)

    real_client = httpx.Client

    def _client(**kw):
        class _Transport(httpx.BaseTransport):
            def handle_request(self, request):
                return httpx.Response(
                    status,
                    headers={"content-type": "text/html; charset=utf-8"},
                    content=content,
                    request=request,
                )

        kw["transport"] = _Transport()
        return real_client(**kw)

    monkeypatch.setattr(httpx, "Client", _client)


def _patch_resolve(monkeypatch):
    """Only the address guard, so the fetcher's `check_url` resolves to a
    public IP (used by fetcher-level tests that never touch the B7 path)."""

    def _resolve(*a, **k):
        return [(None, None, 6, "", ("1.2.3.4", 80))]

    monkeypatch.setattr(guard.socket, "getaddrinfo", _resolve)


def test_registered_web_fetch_defaults_to_inline_preview_and_keeps_explicit_full_text(monkeypatch):
    from coworker.web import browser_run

    text = ('{"Mon":"closed","Tue":"09:00","Wed":"09:00","Thu":"09:00"}\n' * 2100).strip()
    _patch_network(monkeypatch, content=f"<article>{text}</article>".encode())
    monkeypatch.setattr(browser_run, "make_browser_run_fetcher", lambda _: None)
    url = "https://example.org/hours"
    tool = make_web_fetch_tool()
    registry = ToolRegistry()
    registry.register(tool)

    preview = registry.execute("web_fetch", {"url": url})
    assert len(json.dumps(preview, ensure_ascii=False, default=str)) <= TOOL_OUTPUT_MAX_CHARS
    assert preview["url"] == url and preview["content_type"].startswith("text/html")
    assert preview["truncated"] and text.startswith(preview["text"]) and len(preview["text"]) > 1_000
    full = registry.execute("web_fetch", {"url": url, "max_chars": 100_001})
    assert full["text"] == text[:100_000] and full["truncated"]
    assert tool(url)["text"] == text[:20_000]

    def fetch_for_research(url: str) -> dict:
        """Fetch evidence through a nested Python call."""
        return tool(url)

    registry.register(fetch_for_research)
    nested = registry.execute("fetch_for_research", {"url": url})
    assert nested["text"] == text[:20_000] and nested["truncated"]


# -- profile resolution ------------------------------------------------------
def test_profile_absent_is_none(tmp_path):
    secrets = SecretStore(tmp_path / "s.json")
    assert _browser_run_profile(secrets) is None
    assert make_browser_run_fetcher(secrets) is None


def test_profile_disabled_or_incomplete_is_none(tmp_path):
    secrets = SecretStore(tmp_path / "s.json")
    secrets.put(PROFILE, {"api_key": "k", "account_id": "a", "enabled": False})
    assert _browser_run_profile(secrets) is None
    secrets.put(PROFILE, {"api_key": "", "account_id": "a", "enabled": True})
    assert _browser_run_profile(secrets) is None
    secrets.put(PROFILE, {"api_key": "k", "account_id": "", "enabled": True})
    assert _browser_run_profile(secrets) is None
    secrets.put(PROFILE, {"api_key": "k", "account_id": "a", "enabled": True})
    assert _browser_run_profile(secrets) == {"api_key": "k", "account_id": "a"}


# -- a minimal fake CDP WebSocket ---------------------------------------------
class _FakeCDP:
    """A scripted CDP peer: replies to the exact command sequence the fetcher
    sends. Records the message flow so tests can assert the flat-session attach."""

    def __init__(self, page_text: str, title: str = "", final_url: str = "") -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self._page_text = page_text
        self._title = title
        self._final_url = final_url
        self._queue: list[dict[str, Any]] = []

    def send(self, raw: str) -> None:
        msg = json.loads(raw)
        self.sent.append(msg)
        mid = msg["id"]
        method = msg.get("method", "")
        session = msg.get("sessionId")
        if method == "Target.createTarget":
            result = {"targetId": "TARGET-1"}
        elif method == "Target.attachToTarget":
            result = {"sessionId": "PAGE-SESSION-1"}
        elif method == "Runtime.evaluate":
            result = {
                "result": {
                    "type": "object",
                    "value": {
                        "text": self._page_text,
                        "title": self._title,
                        "url": self._final_url or "https://final.example/",
                    },
                }
            }
        else:
            result = {}
        if method == "Page.navigate":
            assert session == "PAGE-SESSION-1"
        self._queue.append({"id": mid, "result": result})

    def recv(self) -> str:
        while not self._queue:
            time.sleep(0.001)
        return json.dumps(self._queue.pop(0))

    def close(self) -> None:
        self.closed = True


class _FakeHTTP:
    """Scripted httpx-like client for the session-create / close calls."""

    def __init__(self, create_status: int = 200, create_body: Optional[dict] = None) -> None:
        self.create_status = create_status
        self.create_body = create_body or {
            "sessionId": "SESS-1",
            "webSocketDebuggerUrl": "wss://mock.example/cdp",
        }
        self.deleted: list[str] = []
        self.requests: list[tuple[str, str]] = []

    def post(self, url: str, **kw: Any) -> "Response":
        self.requests.append(("POST", url))
        return Response(self.create_status, json.dumps(self.create_body))

    def delete(self, url: str, **kw: Any) -> "Response":
        self.deleted.append(url)
        return Response(200, '{"status":"closed"}')


class Response:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text

    def json(self):
        return json.loads(self.text)


def _make_fetcher(
    tmp_path,
    *,
    http: Optional[_FakeHTTP] = None,
    cdp: Optional[_FakeCDP] = None,
    enabled: bool = True,
) -> BrowserRunFetcher:
    secrets = SecretStore(tmp_path / "s.json")
    secrets.put(PROFILE, {"api_key": "k", "account_id": "a", "enabled": enabled})
    return BrowserRunFetcher(
        secrets,
        api_base="https://mock.example/api",
        settle_seconds=0.0,
        http_client=http or _FakeHTTP(),
        ws_factory=lambda _u, _k: cdp or _FakeCDP(page_text="Kitesurf body text"),
    )


# -- fallback wiring ----------------------------------------------------------
def test_b7_success_never_calls_fallback(tmp_path, monkeypatch):
    _patch_network(monkeypatch, status=200, content=b"<html><body><h1>Direct body</h1></body></html>")
    http = _FakeHTTP()
    cdp = _FakeCDP(page_text="SHOULD NOT BE CALLED")
    tool = make_web_fetch_tool(None, fetcher=_make_fetcher(tmp_path, http=http, cdp=cdp))
    out = tool("https://ok.example/")
    assert out["text"] == "Direct body"
    assert "via" not in out  # B7 path, no fallback marker
    assert http.requests == []  # Browser Run never contacted
    assert cdp.sent == []


def test_b7_fails_fallback_returns_kitesurf_text(tmp_path, monkeypatch):
    _patch_network(monkeypatch, status=503, content=b"nope")
    cdp = _FakeCDP(page_text="Kitesurf body text", title="Kitesurf page", final_url="https://real.example/")
    http = _FakeHTTP()
    tool = make_web_fetch_tool(None, fetcher=_make_fetcher(tmp_path, http=http, cdp=cdp))
    out = tool("https://blocked-by-b7.example/")
    assert out["text"] == "Kitesurf body text"
    assert out["via"] == "kitesurf"
    assert out["b7_error"]  # B7's failure is attached for the caller's audit
    assert any(r[0] == "POST" and "browser=kitesurf" in r[1] for r in http.requests)
    assert any("SESS-1" in d for d in http.deleted)  # session closed


# -- quota guard --------------------------------------------------------------
def test_quota_429_keeps_b7_result(tmp_path, monkeypatch):
    _patch_network(monkeypatch, status=503, content=b"nope")
    http = _FakeHTTP(create_status=429, create_body={"message": "rate limited"})
    tool = make_web_fetch_tool(None, fetcher=_make_fetcher(tmp_path, http=http))
    out = tool("https://quota.example/")
    # B7's result is kept verbatim; the fallback is merely noted, not errored.
    assert "fetch failed" in out["error"]
    assert out["note"] == "browser-run fallback unavailable"


def test_quota_503_no_browser_keeps_b7(tmp_path, monkeypatch):
    _patch_network(monkeypatch, status=503, content=b"nope")
    http = _FakeHTTP(create_status=503, create_body={"message": "No browser available"})
    tool = make_web_fetch_tool(None, fetcher=_make_fetcher(tmp_path, http=http))
    out = tool("https://quota2.example/")
    assert "fetch failed" in out["error"]
    assert out["note"] == "browser-run fallback unavailable"


# -- address guard ------------------------------------------------------------
def test_blocked_url_never_creates_session(tmp_path):
    http = _FakeHTTP()
    cdp = _FakeCDP(page_text="should not run")
    tool = make_web_fetch_tool(None, fetcher=_make_fetcher(tmp_path, http=http, cdp=cdp))
    out = tool("http://127.0.0.1:11434/")
    assert "refusing" in out["error"]
    assert http.requests == []
    assert cdp.sent == []


# -- bot-wall detection -------------------------------------------------------
def test_kitesurf_bot_wall_is_failure_not_content(tmp_path, monkeypatch):
    _patch_network(monkeypatch, status=503, content=b"nope")
    cdp = _FakeCDP(page_text="验证成功。正在等待 openai.com 响应", title="请稍候…")
    tool = make_web_fetch_tool(None, fetcher=_make_fetcher(tmp_path, cdp=cdp))
    out = tool("https://wall.example/")
    assert "fetch failed" in out["error"]
    assert "bot-wall" in out["error"]


# -- fetcher-level direct tests -----------------------------------------------
def test_fetcher_fetch_success_and_flat_session(tmp_path, monkeypatch):
    _patch_resolve(monkeypatch)
    http = _FakeHTTP()
    cdp = _FakeCDP(page_text="Hello kitesurf", title="T", final_url="https://final.example/")
    f = _make_fetcher(tmp_path, http=http, cdp=cdp)
    out = f.fetch("https://ok.example/", max_chars=1000)
    assert out["via"] == "kitesurf"
    assert out["text"] == "Hello kitesurf"
    assert out["title"] == "T"
    methods = [m.get("method") for m in cdp.sent]
    assert methods == [
        "Target.createTarget",
        "Target.attachToTarget",
        "Page.enable",
        "Page.navigate",
        "Runtime.evaluate",
    ]
    attach = next(m for m in cdp.sent if m["method"] == "Target.attachToTarget")
    assert attach["params"] == {"targetId": "TARGET-1", "flatten": True}
    assert cdp.closed  # session cleaned up
    assert http.deleted  # HTTP session closed too


def test_fetcher_raises_quota_on_429(tmp_path, monkeypatch):
    _patch_resolve(monkeypatch)
    http = _FakeHTTP(create_status=429)
    f = _make_fetcher(tmp_path, http=http)
    with pytest.raises(QuotaError):
        f.fetch("https://q.example/")


# -- settings REST surface ------------------------------------------------------
def test_browser_run_rest(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    client = TestClient(create_app(SessionManager(data_dir=tmp_path / "data")))

    # default: off, no key
    got = client.get("/v1/browser-run").json()
    assert got["enabled"] is True and got["has_key"] is False

    # set token + account
    res = client.post(
        "/v1/browser-run",
        json={"api_key": "sk-secret-xyz", "account_id": "acct-1", "enabled": True},
    ).json()
    assert res["ok"] is True and res["has_key"] is True

    got = client.get("/v1/browser-run").json()
    assert got["has_key"] is True and got["has_account"] is True
    assert "sk-secret-xyz" not in client.get("/v1/browser-run").text  # never leaked

    # disable keeps the key but turns the feature off
    client.post("/v1/browser-run", json={"enabled": False})
    assert client.get("/v1/browser-run").json()["enabled"] is False

    # rollback: clear removes the profile entirely
    res = client.delete("/v1/browser-run").json()
    assert res["ok"] is True
    assert client.get("/v1/browser-run").json()["has_key"] is False
