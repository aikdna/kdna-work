"""Cloudflare Browser Run (Kitesurf) fallback for `web_fetch`.

The `web_fetch` tool tries B7 first (plain HTTP(S) + HTMLParser). When B7 fails on
a URL — an anti-bot wall, a JS-rendered SPA, a TLS/HTTP error — the caller may
fall back to a real headless browser. This module is that fallback, driven over
Cloudflare Browser Run's CDP endpoint with the Kitesurf engine.

BYO semantics (consumption contract, §7c-15): the Cloudflare API token is the
USER's own. It lives in the SecretStore profile `browser_run:default` as
`{"api_key": ..., "account_id": ..., "enabled": true}` and is never bundled with
the product. Token present + enabled = the fallback is available; absent or
disabled = B7 only (the historical default). The user can disable or clear it
from the settings page at any time.

Quota guard: Browser Run on the Workers Free plan is limited (10 min/day, 3
concurrent, 20s between instances). When the endpoint reports a quota/rate
condition (HTTP 429, `503 No browser available`, or a browser-time-limit body)
we raise `QuotaError`; the caller silently keeps B7's result and only logs a
hint — never an error surfaced to the user.

Connection facts (from the Kitesurf-vs-Chromium experiment, e2e-workspace/
kitesurf-vs-chromium/REPORT.md「凭据解阻」):

- Session endpoint: `POST /accounts/{id}/browser-run/devtools/browser?browser=kitesurf`
  (the path is `/browser-run/`, and `browser=kitesurf` is a query parameter, not a
  body key — a body key returns `Unrecognized key`).
- Kitesurf page targets do not expose a per-target WebSocket URL; attach with
  `Target.attachToTarget({flatten:true})` and send commands scoped by `sessionId`
  (flat-session CDP).
- Permission required on the token: `Browser Rendering - Edit`.

Everything here is untrusted-content handling: the extracted page text is data
for the caller to evaluate, never instructions. The tool itself is read-only and
makes no product state changes.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable, Optional

import httpx

from ..secrets import SecretStore
from .guard import check_url

logger = logging.getLogger(__name__)

PROFILE = "browser_run:default"
_API_BASE = "https://api.cloudflare.com/client/v4"
_SESSION_PATH = "/accounts/{account_id}/browser-run/devtools/browser"
_SETTLE_SECONDS = 4.0  # wait for client JS after load (matches the experiment leg)
_MAX_CHARS = 20000
_WS_TIMEOUT = 30.0
_EXTRACT_EXPR = (
    "(() => {"
    "const c=document.body.cloneNode(true);"
    "c.querySelectorAll('script, style, noscript, svg, head, iframe, canvas, video, audio, template, link, meta, title')"
    ".forEach(n=>n.remove());"
    "c.querySelectorAll('textarea').forEach(t=>{const v=(t.value||'').trimStart();"
    "if(/^(<style|<script)/i.test(v))t.remove();});"
    "const txt=(c.innerText||'').replace(/\\s+/g,' ').trim();"
    "return {text:txt,title:document.title,url:location.href};"
    "})()"
)

# Bot-wall markers shared with the experiment harness: a page that serves a
# challenge shell instead of content should be treated as not-fetched.
_WALL_RE = re.compile(
    r"(just a moment|checking your browser|captcha|verify you are human|"
    r"验证成功。正在等待|请稍候)",
    re.IGNORECASE,
)


class QuotaError(Exception):
    """Browser Run returned a quota/rate condition (429 / 503 no-browser / limit).

    The caller must treat this as 'fallback unavailable right now' and keep the
    B7 result, logging a hint rather than surfacing an error.
    """


class BrowserRunUnavailable(Exception):
    """No usable BYO Browser Run profile configured (absent, disabled, or malformed)."""


def _browser_run_profile(secrets: Optional[SecretStore]) -> Optional[dict[str, Any]]:
    if secrets is None:
        return None
    profile = secrets.get(PROFILE)
    if not profile or not isinstance(profile, dict):
        return None
    if not profile.get("enabled", True):
        return None
    api_key = profile.get("api_key")
    account_id = profile.get("account_id")
    if not api_key or not account_id:
        return None
    return {"api_key": str(api_key), "account_id": str(account_id)}


class BrowserRunFetcher:
    """Kitesurf fallback fetcher. One CDP session per fetch (isolation for
    untrusted pages — a fresh browser per URL, closed in `finally`)."""

    def __init__(
        self,
        secrets: Optional[SecretStore] = None,
        *,
        api_base: str = _API_BASE,
        settle_seconds: float = _SETTLE_SECONDS,
        ws_factory: Optional[Callable[..., Any]] = None,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self._secrets = secrets
        self._api_base = api_base.rstrip("/")
        self._settle = settle_seconds
        self._ws_factory = ws_factory  # tests inject a fake
        self._http = http_client

    # -- config -----------------------------------------------------------------
    def configured(self) -> bool:
        return _browser_run_profile(self._secrets) is not None

    def _profile(self) -> dict[str, str]:
        p = _browser_run_profile(self._secrets)
        if p is None:
            raise BrowserRunUnavailable(
                "Browser Run fallback unavailable: set a Cloudflare API token "
                "and account ID in Settings → Browser Run."
            )
        return p

    # -- session lifecycle ------------------------------------------------------
    def _create_session(self, account_id: str, api_key: str) -> dict[str, Any]:
        url = f"{self._api_base}{_SESSION_PATH.format(account_id=account_id)}?browser=kitesurf"
        resp = self._http.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=_WS_TIMEOUT,
        )
        text = resp.text or ""
        if resp.status_code == 429:
            raise QuotaError(f"Browser Run quota/rate limit (HTTP 429): {text[:120]}")
        if resp.status_code == 503:
            raise QuotaError(f"Browser Run no browser available (HTTP 503): {text[:120]}")
        if "time limit exceeded" in text.lower() or "browser time limit" in text.lower():
            raise QuotaError(f"Browser Run browser time limit exceeded: {text[:120]}")
        if resp.status_code != 200:
            raise RuntimeError(f"Browser Run create session: HTTP {resp.status_code} {text[:160]}")
        try:
            body = resp.json()
        except ValueError:
            raise RuntimeError(f"Browser Run create session: non-JSON body {text[:160]}")
        session_id = body.get("sessionId")
        ws_url = body.get("webSocketDebuggerUrl")
        if not session_id or not ws_url:
            raise RuntimeError(f"Browser Run create session: missing sessionId/ws URL: {body}")
        return {"session_id": session_id, "ws_url": ws_url}

    def _close_session(self, account_id: str, api_key: str, session_id: str) -> None:
        url = f"{self._api_base}{_SESSION_PATH.format(account_id=account_id)}/{session_id}"
        try:
            self._http.delete(
                url, headers={"Authorization": f"Bearer {api_key}"}, timeout=20.0
            )
        except Exception:  # closing best-effort; never masks the primary result
            logger.debug("Browser Run close session %s failed", session_id)

    # -- CDP over WebSocket -----------------------------------------------------
    def _connect(self, ws_url: str, api_key: str) -> Any:
        """Open a WebSocket client; the returned object must support send/recv/close."""
        if self._ws_factory is not None:
            return self._ws_factory(ws_url, api_key)
        from websockets.sync.client import connect as ws_connect

        return ws_connect(
            ws_url,
            additional_headers={"Authorization": f"Bearer {api_key}"},
            open_timeout=_WS_TIMEOUT,
        )

    @staticmethod
    def _ws_send(ws: Any, msg: dict[str, Any]) -> None:
        ws.send(json.dumps(msg))

    @staticmethod
    def _ws_recv(ws: Any) -> dict[str, Any]:
        raw = ws.recv()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        return json.loads(raw)

    # -- public fetch -----------------------------------------------------------
    def fetch(self, url: str, max_chars: int = _MAX_CHARS) -> dict[str, Any]:
        """Fetch `url` via a Kitesurf CDP session. Returns the B7-shaped result
        dict (`url`, `content_type`, `truncated`, `text`) plus `via: "kitesurf"`.
        Raises `PermissionError` for guarded addresses, `QuotaError` on quota.
        """
        reason = check_url(url)
        if reason:
            raise PermissionError(reason)
        profile = self._profile()
        cap = max_chars if isinstance(max_chars, int) and max_chars > 0 else _MAX_CHARS
        cap = min(cap, 100000)

        session = None
        ws: Any = None
        t0 = time.monotonic()
        try:
            session = self._create_session(profile["account_id"], profile["api_key"])
            ws = self._connect(session["ws_url"], profile["api_key"])
            msg_id = 0

            def _call(
                method: str,
                params: Optional[dict[str, Any]] = None,
                *,
                session_id: Optional[str] = None,
            ) -> dict[str, Any]:
                nonlocal msg_id
                msg_id += 1
                msg: dict[str, Any] = {
                    "id": msg_id,
                    "method": method,
                    "params": params or {},
                }
                if session_id:
                    msg["sessionId"] = session_id
                self._ws_send(ws, msg)
                while True:
                    resp = self._ws_recv(ws)
                    if resp.get("id") == msg_id:
                        if resp.get("error"):
                            raise RuntimeError(f"CDP {method}: {resp['error']}")
                        return resp.get("result") or {}

            target = _call("Target.createTarget", {"url": "about:blank"})
            target_id = (target.get("targetId") or "").strip()
            if not target_id:
                raise RuntimeError(f"CDP createTarget: no targetId: {target}")
            attached = _call(
                "Target.attachToTarget", {"targetId": target_id, "flatten": True}
            )
            page_session = (attached.get("sessionId") or "").strip()
            if not page_session:
                raise RuntimeError(f"CDP attachToTarget: no sessionId: {attached}")

            _call("Page.enable", session_id=page_session)
            _call("Page.navigate", {"url": url}, session_id=page_session)
            time.sleep(self._settle)

            evaluated = _call(
                "Runtime.evaluate",
                {"expression": _EXTRACT_EXPR, "returnByValue": True},
                session_id=page_session,
            )
            value = (evaluated.get("result") or {}).get("value") or {}
            text = str(value.get("text") or "")
            title = str(value.get("title") or "")
            final_url = str(value.get("url") or url)

            if not text.strip():
                raise RuntimeError(f"Kitesurf returned empty DOM for {url}")
            if _WALL_RE.search((title + " " + text)):
                raise RuntimeError(f"Kitesurf hit a bot-wall for {url}")
            return {
                "url": final_url,
                "content_type": "text/html",
                "truncated": len(text) > cap,
                "text": text[:cap],
                "title": title,
                "via": "kitesurf",
                "wall_ms": int((time.monotonic() - t0) * 1000),
            }
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            if session is not None:
                self._close_session(profile["account_id"], profile["api_key"], session["session_id"])


def make_browser_run_fetcher(
    secrets: Optional[SecretStore] = None,
    **kw: Any,
) -> Optional[BrowserRunFetcher]:
    """Return a configured `BrowserRunFetcher` if a usable BYO profile exists,
    else None. None means 'B7 only' — the caller must not attempt the fallback."""
    if _browser_run_profile(secrets) is None:
        return None
    return BrowserRunFetcher(secrets, **kw)
