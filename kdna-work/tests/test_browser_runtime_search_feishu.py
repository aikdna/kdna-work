"""Phase 2 B4 tests:
1. Built-in browser ``SharedBrowserSession`` + CDP ``PageSession`` + ``BrowserRuntimeManager``
   + ``browser_automation.py`` seamless delegation & kernel-level takeover enforcement + SSRF guard.
2. Keyless CN/global fallback search (``BingHtmlProvider`` anti-bot fail-closed,
   ``AutoFallbackProvider`` language routing & timeout fallback, ``web_search`` transparent
   metadata, ``research`` snippet-degraded synthesis).
3. Feishu / Lark long-connection bidirectional connector (``pbbp2.Frame`` codec, pure event mapper,
   loopback WS + HTTP end-to-end with ``Gateway`` + ``ParkedStore`` closed-by-default allowlist,
   senders, validation, and secret redaction).
"""

from __future__ import annotations

import asyncio
import base64
import http.server
import json
import logging
import socket as _socket
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from coworker.browser.cdp import CdpError, PageSession
from coworker.browser.runtime import (
    BrowserRuntimeManager,
    get_browser_runtime,
    set_browser_runtime,
    validate_navigation_url,
)
from coworker.browser.session import (
    ADDRESS_GUARD_REFUSED,
    AGENT_BLOCKED_BY_HUMAN,
    AGENT_BLOCKED_PAUSED,
    HUMAN_ACTION_REQUIRES_TAKEOVER,
)
from coworker.connectors import (
    FeishuAdapter,
    Gateway,
    channels,
    connect_connector,
    feishu_event_to_event,
    load_settings,
    make_adapter,
    make_send_file_tool,
    make_send_message_tool,
)
from coworker.connectors.browser_automation import (
    _BROWSER,
    browser_close_session,
    browser_state,
    browser_take_screenshot,
    make_browser_automation_tools,
)
from coworker.connectors.feishu import (
    FeishuWsFrame,
    clear_token_cache,
    decode_ws_frame,
    encode_ws_frame,
    feishu_api_base,
    scrub_feishu_secrets,
)
from coworker.connectors.parked import ParkedStore
from coworker.connectors.senders import (
    DEFAULT_FILE_SENDERS,
    DEFAULT_SENDERS,
    _send_feishu,
    _send_feishu_file,
)
from coworker.secrets import SecretStore
from coworker.web.providers import (
    AntiBotBlockedError,
    AutoFallbackProvider,
    BingHtmlProvider,
    DuckDuckGoProvider,
    SearchFallbackError,
    SearchResult,
    WebSearchProvider,
    build_provider,
    get_search_provider,
    provider_names,
)
from coworker.web.research import make_research_tool
from coworker.web.tool import make_web_search_tool


# --------------------------------------------------------------------------- #
# Shared fixtures / doubles
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def _public_fixture_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve synthetic public test hostnames without touching real DNS."""
    original = _socket.getaddrinfo
    synthetic_public = {"public.example.test", "app.example.test", "docs.example.test"}

    def resolver(host: Any, port: Any, *args: Any, **kw: Any):
        if isinstance(host, str) and host in synthetic_public:
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return original(host, port, *args, **kw)

    monkeypatch.setattr(_socket, "getaddrinfo", resolver)


@pytest.fixture(autouse=True)
def _reset_browser_globals():
    orig_runtime = get_browser_runtime()
    orig_cdp = _BROWSER._cdp_endpoint
    try:
        yield
    finally:
        set_browser_runtime(orig_runtime)
        _BROWSER._cdp_endpoint = orig_cdp
        clear_token_cache()


class _FakeDriver:
    """In-memory browser driver satisfying ``BrowserDriver`` + screenshot/controls."""

    def __init__(self, surface_id: str = "cdp:9222:target-1") -> None:
        self.surface_id = surface_id
        self.url = ""
        self.title = "Blank"
        self.text = "hello world"
        self.controls_list = [
            {
                "index": 0,
                "tag": "button",
                "id": "submit",
                "text": "Submit",
                "selectorHint": "#submit",
            }
        ]
        self.clicks: list[str] = []
        self.typed: list[tuple[str, str, bool]] = []
        self.selected: list[tuple[str, str]] = []
        self.closed = False
        self.png_bytes = b"\x89PNG\r\n\x1a\nFAKEPNG"

    def navigate(self, url: str) -> str:
        self.url = url
        self.title = f"Title for {url}"
        self.text = f"Body of {url}"
        return url

    def facts(self) -> dict[str, Any]:
        return {"url": self.url, "title": self.title, "text": self.text}

    def snapshot(self, *, max_chars: int = 20000) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "text": self.text[:max_chars],
            "truncated": len(self.text) > max_chars,
            "controls": list(self.controls_list),
        }

    def controls(self) -> list[dict[str, Any]]:
        return list(self.controls_list)

    def screenshot(self, format: str = "png", *, full_page: bool = False) -> bytes:
        return self.png_bytes

    def click_selector(self, selector: str) -> None:
        self.clicks.append(selector)

    def type_selector(self, selector: str, text: str, *, clear: bool = True) -> None:
        self.typed.append((selector, text, clear))

    def select_selector(self, selector: str, value: str) -> None:
        self.selected.append((selector, value))

    def wait_for_selector(self, selector: str, *, timeout: float = 5.0) -> bool:
        return True

    def close(self) -> None:
        self.closed = True


# =========================================================================== #
# 1. Built-in Browser: CDP PageSession + BrowserRuntimeManager + delegation
# =========================================================================== #
def test_cdp_page_session_screenshot_and_controls():
    calls: list[tuple[str, dict[str, Any]]] = []
    sample_png = b"\x89PNG\r\n\x1a\nCDPBYTES"

    class _FakeCaller:
        def call(self, method: str, params=None, *, session_id=None, **kw):
            calls.append((method, dict(params or {})))
            if method == "Page.captureScreenshot":
                return {"data": base64.b64encode(sample_png).decode("ascii")}
            if method == "Runtime.evaluate":
                return {
                    "result": {
                        "value": {
                            "title": "Demo",
                            "url": "https://public.example.test/",
                            "text": "Welcome",
                            "controls": [
                                {"index": 0, "tag": "button", "id": "go", "text": "Go"}
                            ],
                        }
                    }
                }
            return {}

    page = PageSession(_FakeCaller(), "tgt-1", "sess-1")
    shot = page.screenshot(format="png", full_page=True)
    assert shot == sample_png
    assert any(
        m == "Page.captureScreenshot" and p == {"format": "png", "captureBeyondViewport": True}
        for m, p in calls
    )
    with pytest.raises(CdpError):
        page.screenshot(format="bmp")

    ctrls = page.controls()
    assert len(ctrls) == 1 and ctrls[0]["id"] == "go"


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,<h1>x</h1>",
        "chrome://settings",
        "about:blank",
        "ftp://public.example.test/file",
        "http://127.0.0.1:8765/v1/sessions",
        "http://localhost:11434/",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://10.0.0.1/admin",
        "http://192.168.1.1/",
        "http://[::ffff:169.254.169.254]/",
        "https://public.example.test/\r\nX-Injected: 1",
    ],
)
def test_runtime_ssrf_and_scheme_refusal(bad_url: str):
    launched = []

    def _never_launch():
        launched.append(True)
        return _FakeDriver()

    mgr = BrowserRuntimeManager(driver_factory=_never_launch)
    assert validate_navigation_url(bad_url) is not None
    res = mgr.navigate(bad_url, by="agent")
    assert res["ok"] is False
    assert res["refused"] is True
    assert res["reason"] == ADDRESS_GUARD_REFUSED
    assert launched == [], "SSRF / bad-scheme URL must be rejected before launching browser"


def test_runtime_lifecycle_state_takeover_voids_approvals_and_blocks_agent(tmp_path):
    driver = _FakeDriver()
    mgr = BrowserRuntimeManager(driver_factory=lambda: driver, workspace=tmp_path)

    idle = mgr.state()
    assert idle["open"] is False
    assert idle["session_state"] == "closed"
    assert idle["cdp_available"] is True
    assert idle["pending_approval_count"] == 0
    assert idle["voided_approvals"] == []

    nav = mgr.navigate("https://public.example.test/dashboard", by="agent")
    assert nav["ok"] is True
    assert nav["session_state"] == "agent-driving"

    # World-changing intent via direct SharedBrowserSession parks an approval
    parked = mgr.act("submit_form", by="agent", target="#submit")
    assert parked["ok"] is False
    st = mgr.state()
    assert st["open"] is True
    assert st["url"] == "https://public.example.test/dashboard"
    assert st["session_state"] == "agent-driving"
    assert st["surface_id"] == driver.surface_id
    assert st["owner"] == "agent"
    assert st["pending_approval_count"] == 1
    assert len(st["recent_events"]) >= 2

    # Screenshot bytes & data URL
    assert mgr.screenshot_bytes() == driver.png_bytes
    shot_resp = mgr.screenshot()
    assert shot_resp["ok"] is True
    assert shot_resp["screenshot_data_url"].startswith("data:image/png;base64,")

    # Human cannot navigate before taking over
    premature = mgr.navigate("https://app.example.test/", by="human")
    assert premature["ok"] is False and premature["reason"] == HUMAN_ACTION_REQUIRES_TAKEOVER

    # Human takes over -> immediately switches to human-driving & voids pending approvals
    taken = mgr.take_over(by="human", reason="manual login")
    assert taken["ok"] is True
    assert taken["session_state"] == "human-driving"
    assert len(taken["voided_approvals"]) == 1

    st2 = mgr.state()
    assert st2["session_state"] == "human-driving"
    assert st2["owner"] == "human"
    assert st2["pending_approval_count"] == 0
    assert len(st2["voided_approvals"]) == 1

    # Agent is hard-blocked during human-driving
    assert mgr.navigate("https://docs.example.test/", by="agent")["reason"] == AGENT_BLOCKED_BY_HUMAN
    assert mgr.read(by="agent")["reason"] == AGENT_BLOCKED_BY_HUMAN
    assert mgr.click("#submit", by="agent", host_approved=True)["reason"] == AGENT_BLOCKED_BY_HUMAN
    assert mgr.close(by="agent")["reason"] == AGENT_BLOCKED_BY_HUMAN
    assert driver.closed is False

    # Human CAN navigate while human-driving
    hnav = mgr.navigate("https://app.example.test/settings", by="human")
    assert hnav["ok"] is True and driver.url == "https://app.example.test/settings"

    # Pause blocks everyone until resume
    assert mgr.pause(by="human")["session_state"] == "paused"
    assert mgr.read(by="agent")["reason"] == AGENT_BLOCKED_PAUSED
    assert mgr.resume(by="human")["session_state"] == "agent-driving"
    assert mgr.read(by="agent")["ok"] is True

    # Take over -> hand back -> agent drives again -> human closes
    assert mgr.take_over(by="human")["session_state"] == "human-driving"
    assert mgr.hand_back(by="human")["session_state"] == "agent-driving"
    assert mgr.navigate("https://docs.example.test/guide", by="agent")["ok"] is True

    closed = mgr.close(by="human")
    assert closed["ok"] is True and closed["session_state"] == "closed"
    assert driver.closed is True
    assert mgr.state()["open"] is False


def test_browser_automation_delegates_to_shared_runtime_and_hard_blocks_on_takeover(
    tmp_path, monkeypatch
):
    driver = _FakeDriver()
    runtime = BrowserRuntimeManager(driver_factory=lambda: driver, workspace=tmp_path)
    set_browser_runtime(runtime)
    # Simulate Playwright absent so CDP SharedBrowserSession runtime is chosen automatically
    monkeypatch.setattr(
        "coworker.connectors.browser_automation._playwright_available", lambda: False
    )

    tools = {fn.__name__: fn for fn in make_browser_automation_tools()}
    assert tools["browser_open_url"]("https://public.example.test/home")["ok"] is True
    snap = tools["browser_snapshot"]()
    assert snap["ok"] is True and len(snap["controls"]) == 1
    assert tools["browser_click"]("#submit")["ok"] is True
    assert driver.clicks == ["#submit"]
    assert tools["browser_type"]("#email", "alice@example.com")["ok"] is True
    assert driver.typed == [("#email", "alice@example.com", True)]

    shot_path = tmp_path / "shot.png"
    shot_out = tools["browser_screenshot"](str(shot_path))
    assert shot_out["ok"] is True and shot_path.read_bytes() == driver.png_bytes

    # `/v1/browser/state` helper returns legacy + SharedBrowserSession fields
    state_payload = browser_state()
    assert state_payload["open"] is True
    assert state_payload["session_state"] == "agent-driving"
    assert state_payload["surface_id"] == driver.surface_id
    assert browser_take_screenshot()["ok"] is True

    # Human takes over -> ALL agent browser tools are hard-blocked from the kernel
    runtime.take_over(by="human")
    for blocked_call in (
        tools["browser_open_url"]("https://docs.example.test/"),
        tools["browser_snapshot"](),
        tools["browser_get_text"](),
        tools["browser_click"]("#submit"),
        tools["browser_type"]("#email", "evil"),
        tools["browser_screenshot"](str(tmp_path / "blocked.png")),
        tools["browser_close"](),
    ):
        assert blocked_call.get("refused") is True
        assert blocked_call.get("reason") == AGENT_BLOCKED_BY_HUMAN
        assert "error" in blocked_call
    assert driver.clicks == ["#submit"]  # no extra click occurred
    assert driver.closed is False

    # SSRF still rejected even when agent is driving again
    runtime.hand_back(by="human")
    ssrf = tools["browser_open_url"]("http://169.254.169.254/latest/meta-data/")
    assert "error" in ssrf

    # Human closes via session helper
    assert browser_close_session()["ok"] is True
    assert driver.closed is True


# =========================================================================== #
# 2. Keyless CN/Global Fallback Search + Research Degraded Synthesis
# =========================================================================== #
_SAMPLE_BING_HTML = """<!doctype html>
<html><body><ol id="b_results">
  <li class="b_algo">
    <h2><a href="https://docs.example.test/python">Python 3.12 Release Notes</a></h2>
    <div class="b_caption"><p>Python 3.12 introduces new typing syntax and performance improvements.</p></div>
  </li>
  <li class="b_algo">
    <h2><a href="https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9hcHAuZXhhbXBsZS50ZXN0L2d1aWRl">Decoded Guide</a></h2>
    <div class="b_caption"><p class="b_lineclamp2">Complete developer guide with examples and references.</p></div>
  </li>
</ol></body></html>
"""


def test_bing_html_provider_language_endpoints_and_parsing():
    seen_urls: list[str] = []

    def _fake_get(url, **kwargs):
        seen_urls.append(url)
        return SimpleNamespace(status_code=200, url=url, text=_SAMPLE_BING_HTML)

    bing = BingHtmlProvider(http_get=_fake_get)
    cn_rows = bing.search("飞书长连接文档", max_results=2)
    assert seen_urls[-1] == "https://cn.bing.com/search"
    assert len(cn_rows) == 2
    assert cn_rows[0].title == "Python 3.12 Release Notes"
    assert cn_rows[0].url == "https://docs.example.test/python"
    assert cn_rows[1].url == "https://app.example.test/guide"

    en_rows = bing.search("python asyncio docs", max_results=1)
    assert seen_urls[-1] == "https://www.bing.com/search"
    assert len(en_rows) == 1


@pytest.mark.parametrize(
    "status,url,body",
    [
        (403, "https://www.bing.com/search", "<html><title>Access Denied</title></html>"),
        (429, "https://cn.bing.com/search", "<html>Too many requests</html>"),
        (
            200,
            "https://www.bing.com/turing/captcha/challenge",
            "<html><body>Please verify you are human</body></html>",
        ),
        (
            200,
            "https://cn.bing.com/search",
            "<html><body><div class='cf-turnstile'></div>人机验证</body></html>",
        ),
        (
            200,
            "https://www.bing.com/search",
            "<html><body><div class='g-recaptcha'></div>Solve the CAPTCHA</body></html>",
        ),
    ],
)
def test_bing_antibot_fails_closed_immediately(status: int, url: str, body: str):
    call_count = 0

    def _blocked_get(req_url, **kwargs):
        nonlocal call_count
        call_count += 1
        return SimpleNamespace(status_code=status, url=url, text=body)

    bing = BingHtmlProvider(http_get=_blocked_get)
    with pytest.raises(AntiBotBlockedError):
        bing.search("test query", max_results=3)
    assert call_count == 1, "anti-bot challenge must fail closed on first attempt without retry/bypass"


def test_auto_fallback_provider_routing_timeout_and_transparent_reporting():
    order_log: list[str] = []

    class _CountingProvider(WebSearchProvider):
        def __init__(self, name: str, *, delay: float = 0.0, fail: Exception | None = None):
            self.name = name
            self._delay = delay
            self._fail = fail

        def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
            order_log.append(self.name)
            if self._delay:
                time.sleep(self._delay)
            if self._fail is not None:
                raise self._fail
            return [
                SearchResult(
                    title=f"{self.name} hit",
                    url=f"https://docs.example.test/{self.name}",
                    snippet="Substantive search snippet returned by provider.",
                )
            ]

    # Chinese query: Bing first -> DDG fallback
    order_log.clear()
    auto_cn = AutoFallbackProvider(
        bing=_CountingProvider("bing"),
        ddg=_CountingProvider("duckduckgo"),
        timeout=1.0,
    )
    tool_cn = make_web_search_tool(provider=auto_cn)
    out_cn = tool_cn("人工智能最新进展", max_results=2)
    assert order_log == ["bing"]
    assert out_cn["provider"] == "bing"
    assert out_cn["requested_provider"] == "auto"
    assert "fallback_errors" not in out_cn

    # English query: DDG first -> Bing fallback when DDG times out
    order_log.clear()
    auto_en_timeout = AutoFallbackProvider(
        bing=_CountingProvider("bing"),
        ddg=_CountingProvider("duckduckgo", delay=0.5),
        timeout=0.05,
    )
    tool_en = make_web_search_tool(provider=auto_en_timeout)
    t0 = time.monotonic()
    out_en = tool_en("rust async runtime", max_results=2)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.4, f"timeout fallback should not block on hung primary ({elapsed:.2f}s)"
    assert order_log == ["duckduckgo", "bing"]
    assert out_en["provider"] == "bing"
    assert out_en["fallback_used"] is True
    assert out_en["fallback_errors"][0]["provider"] == "duckduckgo"
    assert "timed out" in out_en["fallback_errors"][0]["error"]

    # Both fail -> SearchFallbackError surfaced cleanly with fallback_errors
    auto_fail = AutoFallbackProvider(
        bing=_CountingProvider("bing", fail=AntiBotBlockedError("captcha")),
        ddg=_CountingProvider("duckduckgo", fail=RuntimeError("network unreachable")),
        timeout=1.0,
    )
    out_fail = make_web_search_tool(provider=auto_fail)("中文查询")
    assert "error" in out_fail
    assert out_fail["provider"] == "auto"
    assert [e["provider"] for e in out_fail["fallback_errors"]] == ["bing", "duckduckgo"]


def test_get_search_provider_and_provider_names_compat():
    assert "auto" in provider_names()
    assert "bing" in provider_names()
    assert "duckduckgo" in provider_names()
    assert isinstance(get_search_provider("auto"), AutoFallbackProvider)
    assert isinstance(get_search_provider("bing"), BingHtmlProvider)
    assert isinstance(get_search_provider("duckduckgo"), DuckDuckGoProvider)
    assert isinstance(build_provider("auto"), AutoFallbackProvider)
    assert isinstance(build_provider("bing"), BingHtmlProvider)


def test_research_degrades_to_snippets_when_all_fetches_fail():
    def _search(query: str, max_results: int = 5):
        return {
            "provider": "bing",
            "fallback_errors": [{"provider": "duckduckgo", "error": "TimeoutError: timed out"}],
            "results": [
                {
                    "title": "Feishu Long Connection Guide",
                    "url": "https://docs.example.test/feishu-ws",
                    "snippet": "Feishu long connection lets apps receive events over WebSocket without a public webhook.",
                },
                {
                    "title": "Lark Bot Auth",
                    "url": "https://docs.example.test/lark-auth",
                    "snippet": "Exchange App ID and App Secret for a tenant access token using internal auth v3.",
                },
            ][:max_results],
        }

    def _always_fail_fetch(url: str):
        return {"error": f"refusing to fetch {url}: timeout"}

    tool = make_research_tool(search_tool=_search, fetch_tool=_always_fail_fetch)
    out = tool("feishu websocket", max_results=2)
    assert "error" not in out
    assert out["fetch_degraded"] is True
    assert out["method"] == "snippet_fallback"
    assert out["digest"]
    assert any("https://docs.example.test/feishu-ws" in line for line in out["digest"])
    assert len(out["sources"]) == 2
    assert len(out["errors"]) == 2
    assert out["provider"] == "bing"
    assert out["fallback_errors"][0]["provider"] == "duckduckgo"


# =========================================================================== #
# 3. Feishu / Lark Long-Connection Bidirectional Connector
# =========================================================================== #
def test_feishu_api_base_and_protobuf_frame_roundtrip(monkeypatch):
    monkeypatch.delenv("FEISHU_API_URL", raising=False)
    assert feishu_api_base("feishu") == "https://open.feishu.cn"
    assert feishu_api_base("lark") == "https://open.larksuite.com"
    monkeypatch.setenv("FEISHU_API_URL", "http://127.0.0.1:9999/")
    assert feishu_api_base("feishu") == "http://127.0.0.1:9999"

    frame = FeishuWsFrame(
        seq_id=42,
        log_id=1001,
        service=7,
        method=1,
        headers=[("type", "event"), ("message_id", "mid-1"), ("sum", "1"), ("seq", "0")],
        payload_encoding="utf-8",
        payload_type="json",
        payload=b'{"schema":"2.0"}',
        log_id_new="log-abc",
    )
    raw = encode_ws_frame(frame)
    decoded = decode_ws_frame(raw)
    assert decoded.seq_id == 42
    assert decoded.log_id == 1001
    assert decoded.service == 7
    assert decoded.method == 1
    assert decoded.header_map()["type"] == "event"
    assert decoded.payload == b'{"schema":"2.0"}'
    assert decoded.log_id_new == "log-abc"


def test_feishu_event_mapper_p2p_group_mentions_and_bot_echo_filter():
    # 1. P2P direct message
    p2p = feishu_event_to_event(
        {
            "schema": "2.0",
            "header": {"event_type": "im.message.receive_v1", "event_id": "ev-1"},
            "event": {
                "sender": {
                    "sender_type": "user",
                    "sender_id": {"open_id": "ou_alice"},
                },
                "message": {
                    "message_id": "om_1",
                    "chat_id": "oc_dm_1",
                    "chat_type": "p2p",
                    "message_type": "text",
                    "content": json.dumps({"text": "你好飞书"}),
                },
            },
        },
        bot_open_id="ou_bot",
    )
    assert p2p is not None
    assert p2p.text == "你好飞书"
    assert p2p.source.platform == "feishu"
    assert p2p.source.chat_type == "dm"
    assert p2p.source.user_id == "ou_alice"
    assert p2p.source.chat_id == "oc_dm_1"
    assert p2p.source.thread_id is None
    assert p2p.mentions_me is False

    # 2. Group message mentioning the bot with thread_id
    grp = feishu_event_to_event(
        {
            "schema": "2.0",
            "header": {"event_type": "im.message.receive_v1", "event_id": "ev-2"},
            "event": {
                "sender": {
                    "sender_type": "user",
                    "sender_id": {"open_id": "ou_bob"},
                },
                "message": {
                    "message_id": "om_2",
                    "chat_id": "oc_grp_1",
                    "chat_type": "group",
                    "thread_id": "omt_99",
                    "parent_id": "om_parent",
                    "message_type": "text",
                    "content": json.dumps({"text": "@_user_1 帮我汇总一下周报"}),
                    "mentions": [
                        {
                            "key": "@_user_1",
                            "id": {"open_id": "ou_bot"},
                            "name": "KDNA助手",
                        }
                    ],
                },
            },
        },
        bot_open_id="ou_bot",
    )
    assert grp is not None
    assert grp.source.chat_type == "group"
    assert grp.source.thread_id == "omt_99"
    assert grp.reply_to_message_id == "om_parent"
    assert grp.mentions_me is True
    assert "@KDNA助手" in grp.text

    # 3. Bot self-echo must be dropped (both sender_type=app/bot and open_id==bot_open_id)
    assert (
        feishu_event_to_event(
            {
                "sender": {"sender_type": "app", "sender_id": {"open_id": "ou_other"}},
                "message": {
                    "chat_id": "oc_1",
                    "chat_type": "p2p",
                    "message_type": "text",
                    "content": json.dumps({"text": "echo"}),
                },
            },
            bot_open_id="ou_bot",
        )
        is None
    )
    assert (
        feishu_event_to_event(
            {
                "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_bot"}},
                "message": {
                    "chat_id": "oc_1",
                    "chat_type": "p2p",
                    "message_type": "text",
                    "content": json.dumps({"text": "self echo"}),
                },
            },
            bot_open_id="ou_bot",
        )
        is None
    )
    # 4. Non-message event type dropped
    assert (
        feishu_event_to_event(
            {"header": {"event_type": "im.chat.member.user.added_v1"}, "event": {}},
            bot_open_id="ou_bot",
        )
        is None
    )


class _LoopbackFeishuServer:
    """In-process Feishu Open API HTTP double (no real network)."""

    def __init__(self, *, ws_url: str = "", reject_auth: bool = False) -> None:
        self.ws_url = ws_url
        self.reject_auth = reject_auth
        self.requests: list[tuple[str, str, bytes]] = []
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send_json(self, status: int, obj: dict) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append((method, self.path, body))

                if self.path.startswith("/open-apis/auth/v3/tenant_access_token/internal"):
                    if outer.reject_auth:
                        # Echo back a message containing sensitive-looking token/secret to verify redaction
                        self._send_json(
                            400,
                            {
                                "code": 10014,
                                "msg": "app secret invalid: SUPER_SECRET_FEISHU_VALUE token=t-g104secrettoken123456",
                            },
                        )
                        return
                    self._send_json(
                        200,
                        {
                            "code": 0,
                            "msg": "ok",
                            "tenant_access_token": "t-g104validtoken987654321",
                            "expire": 7200,
                        },
                    )
                    return

                if self.path.startswith("/open-apis/bot/v3/info"):
                    self._send_json(
                        200,
                        {
                            "code": 0,
                            "msg": "ok",
                            "bot": {"app_name": "KDNA飞书助手", "open_id": "ou_bot_real"},
                        },
                    )
                    return

                if self.path.startswith("/callback/ws/endpoint"):
                    self._send_json(
                        200,
                        {
                            "code": 0,
                            "msg": "ok",
                            "data": {
                                "URL": outer.ws_url,
                                "ClientConfig": {"PingInterval": 60},
                            },
                        },
                    )
                    return

                if self.path.startswith("/open-apis/im/v1/files"):
                    self._send_json(
                        200, {"code": 0, "msg": "ok", "data": {"file_key": "file_v2_abc"}}
                    )
                    return

                if self.path.startswith("/open-apis/im/v1/images"):
                    self._send_json(
                        200, {"code": 0, "msg": "ok", "data": {"image_key": "img_v2_xyz"}}
                    )
                    return

                if self.path.startswith("/open-apis/im/v1/messages"):
                    self._send_json(
                        200, {"code": 0, "msg": "ok", "data": {"message_id": "om_sent_1"}}
                    )
                    return

                self._send_json(404, {"code": 404, "msg": "not found"})

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

            def log_message(self, *args) -> None:
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __exit__(self, *exc) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


@pytest.mark.asyncio
async def test_feishu_long_connection_ws_gateway_parks_strangers_and_allows_whitelisted(
    tmp_path, monkeypatch
):
    import websockets

    acks_received: list[FeishuWsFrame] = []
    server_ready = asyncio.Event()

    stranger_event = {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "event_id": "ev-stranger-1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_stranger"}},
            "message": {
                "message_id": "om_stranger_1",
                "chat_id": "oc_chat_1",
                "chat_type": "p2p",
                "message_type": "text",
                "content": json.dumps({"text": "陌生人发来的消息"}),
            },
        },
    }
    allowed_event = {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "event_id": "ev-owner-1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_owner"}},
            "message": {
                "message_id": "om_owner_1",
                "chat_id": "oc_chat_2",
                "chat_type": "p2p",
                "message_type": "text",
                "content": json.dumps({"text": "白名单用户的消息"}),
            },
        },
    }

    async def ws_handler(websocket):
        for idx, ev in enumerate((stranger_event, stranger_event, allowed_event), start=1):
            frame = FeishuWsFrame(
                seq_id=idx,
                log_id=100 + idx,
                service=1,
                method=1,
                headers=[("type", "event"), ("message_id", f"f-{idx}"), ("sum", "1"), ("seq", "0")],
                payload=json.dumps(ev).encode("utf-8"),
            )
            await websocket.send(encode_ws_frame(frame))
            ack_raw = await asyncio.wait_for(websocket.recv(), timeout=5.0)
            acks_received.append(decode_ws_frame(ack_raw))
        server_ready.set()
        await asyncio.sleep(0.5)

    async with websockets.serve(ws_handler, "127.0.0.1", 0) as ws_server:
        ws_port = ws_server.sockets[0].getsockname()[1]
        ws_url = f"ws://127.0.0.1:{ws_port}/ws?service_id=1"

        with _LoopbackFeishuServer(ws_url=ws_url) as api_base:
            monkeypatch.setenv("FEISHU_API_URL", api_base)
            monkeypatch.delenv("FEISHU_ALLOWED_USERS", raising=False)

            secrets = SecretStore(tmp_path / "secrets.json")
            # Default allowlist is EMPTY — then add only ou_owner so ou_stranger is parked
            res = connect_connector(
                secrets,
                "feishu",
                {"app_id": "cli_test_app", "app_secret": "SUPER_SECRET_FEISHU_VALUE"},
                validate=True,
            )
            assert res == {"ok": True, "account": "KDNA飞书助手"}

            # Verify default allowlist starts empty (closed by default)
            settings_default = load_settings(secrets)
            assert settings_default["feishu"].enabled is True
            assert settings_default["feishu"].allowed_users == set()
            assert settings_default["feishu"].allow_all is False

            # Now configure ou_owner on allowlist; stranger remains unauthorized -> ParkedStore
            settings_default["feishu"].allowed_users.add("ou_owner")
            parked = ParkedStore(tmp_path / "parked.json")
            delivered: list[str] = []

            async def _on_authorized(ev):
                delivered.append(ev.text)

            async def _on_unauthorized(ev):
                parked.park(
                    platform=ev.source.platform,
                    chat_id=ev.source.chat_id,
                    user_id=ev.source.user_id or "?",
                    chat_type=ev.source.chat_type,
                    text=ev.text,
                )

            gw = Gateway(
                secrets=secrets,
                settings=settings_default,
                handler=_on_authorized,
                on_unauthorized=_on_unauthorized,
            )
            adapter = make_adapter("feishu", secrets.get("feishu:default"))
            assert isinstance(adapter, FeishuAdapter)
            gw.register(adapter)

            live = await gw.start()
            assert live == ["feishu"]
            await asyncio.wait_for(server_ready.wait(), timeout=5.0)
            await gw.stop()

            # Stranger was blocked and parked ONCE (duplicate event_id deduplicated!)
            parked_items = parked.list("feishu")
            assert len(parked_items) == 1
            assert parked_items[0]["user_id"] == "ou_stranger"
            assert parked_items[0]["text"] == "陌生人发来的消息"

            # Authorized user was delivered
            assert delivered == ["白名单用户的消息"]
            # Every WS frame got a protobuf ACK with {"code": 200}
            assert len(acks_received) == 3
            assert all(json.loads(a.payload.decode())["code"] == 200 for a in acks_received)


def test_feishu_senders_tools_and_credential_redaction(tmp_path, monkeypatch, caplog):
    assert "feishu" in DEFAULT_SENDERS
    assert "feishu" in DEFAULT_FILE_SENDERS

    secret_val = "SUPER_SECRET_FEISHU_VALUE"
    fake_token = "t-g104secrettoken123456"

    # 1. Credential scrubbing regexes in channels.py + feishu.py
    dirty = f'auth failed app_secret="{secret_val}" token={fake_token}'
    scrubbed_ch = channels.redact(dirty, {"app_secret": secret_val})
    assert secret_val not in scrubbed_ch
    assert fake_token not in scrubbed_ch

    scrubbed_fs = scrub_feishu_secrets(dirty, app_secret=secret_val, token=fake_token)
    assert secret_val not in scrubbed_fs
    assert fake_token not in scrubbed_fs

    # 2. Failed probe never leaks app_secret or tenant_access_token
    with _LoopbackFeishuServer(reject_auth=True) as api_base:
        monkeypatch.setenv("FEISHU_API_URL", api_base)
        secrets = SecretStore(tmp_path / "bad_secrets.json")
        secrets.put(
            "feishu:default",
            {"type": "token", "app_id": "cli_bad", "app_secret": secret_val},
        )
        with caplog.at_level(logging.DEBUG, logger="coworker.connectors.feishu"):
            probe_res = channels.probe(secrets, "feishu")
        assert probe_res["ok"] is False
        assert probe_res["reason"] == "invalid_token"
        serialized = json.dumps(probe_res, ensure_ascii=False)
        assert secret_val not in serialized
        assert fake_token not in serialized
        assert secret_val not in caplog.text
        assert fake_token not in caplog.text

    # 3. Successful outbound text + thread reply + file upload via tools & senders
    with _LoopbackFeishuServer() as api_base:
        monkeypatch.setenv("FEISHU_API_URL", api_base)
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "report.pdf").write_bytes(b"%PDF-1.7-feishu-test")
        (ws / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\nchart")

        secrets = SecretStore(tmp_path / "good_secrets.json")
        secrets.put(
            "feishu:default",
            {
                "type": "token",
                "app_id": "cli_good",
                "app_secret": secret_val,
                "domain": "feishu",
                "enabled": True,
            },
        )

        send_msg = make_send_message_tool(secrets)
        r_msg = send_msg(target="feishu:oc_room_1", text="Hello Feishu")
        assert r_msg["ok"] is True and r_msg["message_id"] == "om_sent_1"

        r_reply = send_msg(target="feishu:oc_room_1:om_parent_9", text="In thread")
        assert r_reply["ok"] is True

        send_file = make_send_file_tool(secrets, workspace=ws)
        r_pdf = send_file(target="feishu:oc_room_1", path="report.pdf", comment="请查收")
        assert r_pdf["ok"] is True and r_pdf["filename"] == "report.pdf"

        r_png = send_file(target="feishu:oc_room_1", path="chart.png")
        assert r_png["ok"] is True and r_png["filename"] == "chart.png"

        # Direct sender also accepts a raw bearer tenant_access_token
        direct = _send_feishu("t-g104directtoken999999", "ou_user_1", "Direct hi")
        assert direct.ok is True
        direct_file = _send_feishu_file(
            "t-g104directtoken999999", "oc_room_1", None, "notes.txt", b"hello"
        )
        assert direct_file.ok is True
