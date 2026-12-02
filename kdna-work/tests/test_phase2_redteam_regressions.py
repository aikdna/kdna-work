"""Automated regression tests for all Phase 2 red-team audit (#142) backend findings.

Covers:
- P0-1: SSRF guard (octal/hex/decimal/shorthand IPv4, IPv4-mapped/6to4/Teredo/NAT64 IPv6,
        CDP Fetch.requestPaused redirect blocking, and post-navigation final_url re-check).
- P0-2: POST /v1/stop-all & stop_session subagent session_id scoping, no workspace_root=None
        fallback, and skipping protected read-only assistant-project sessions.
- P0-3: Feishu WS protobuf frame/header/wire-type strict bounds + fragment reassembly DoS
        caps/TTL + websockets.connect(max_size=MAX_FRAME_BYTES).
- P0-4: browser_screenshot(path=...) strict managed/workspace path, extension, protected-path,
        and O_NOFOLLOW symlink guards (both shared runtime and Playwright fallback).
- P1-1: hard_stop() _is_safe_posix_pgid rejecting pgid <= 1 and bool; non-reaping waitid
        probe during SIGTERM->SIGKILL grace period before proc.wait().
- P1-2: read_xlsx duplicate ZIP entry rejection (exact & case-folded), full XML/rels
        streaming anti-Zip-Bomb & anti-XXE validation (styles, docProps, sheet 42), and
        single-read TOCTOU-free loading.
- P1-3: _pptx_style_run OxmlElement a:ea preventing XML attribute injection.
- P1-4: human-driving / paused hard-blocking across Playwright & cdp_endpoint paths,
        legacy _BROWSER takeover lock, runtime.select() via SharedBrowserSession.act(), and
        browser_upload_file gating before filesystem existence probe.
- P1-6: TurnBudget / config / usage Price / engine negative & NaN/Inf clamping, non-negative
        token accounting, and max_cost_usd preserving DEFAULT_TURN_TOKEN_LIMIT.
- P1-7: BrowserRuntimeManager state() and take_over() returning voided_approval_count.
- P2-1/2/3/4/7/8: recovery SNAPSHOT/DELIVERY_WRITE_TOOLS, spec xlsxwriter->lxml, Feishu short
        secret + Bearer + URL query scrubbing, GET /v1/browser/screenshot 404 without launch,
        risk.classify("office_document", read_xlsx) -> READ in plan/discuss modes, and
        create_xlsx NaN/Inf + XML control-char sanitization.
"""

from __future__ import annotations

import asyncio
import io
import json
import math
import os
import signal
import socket as _socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from coworker import usage
from coworker.browser.cdp import (
    CdpNavigationBlockedError,
    PageSession,
)
from coworker.browser.runtime import (
    BrowserRuntimeManager,
    get_browser_runtime,
    managed_screenshot_dir,
    set_browser_runtime,
    validate_navigation_url,
)
from coworker.browser.session import (
    ADDRESS_GUARD_REFUSED,
    AGENT_BLOCKED_BY_HUMAN,
    AGENT_BLOCKED_PAUSED,
    SESSION_CLOSED,
)
from coworker.config import load_config
from coworker.connectors.browser_automation import (
    _BROWSER,
    browser_close_session,
    browser_hand_back,
    browser_take_over,
    make_browser_automation_tools,
)
from coworker.connectors.feishu import (
    FRAGMENT_TTL_SECONDS,
    MAX_FRAGMENT_BUCKETS,
    MAX_FRAGMENT_COUNT,
    MAX_FRAME_BYTES,
    MAX_HEADERS,
    MAX_REASSEMBLED_BYTES,
    FeishuAdapter,
    FeishuWsFrame,
    decode_ws_frame,
    encode_ws_frame,
    scrub_feishu_secrets,
)
from coworker.engine import TurnEngine
from coworker.office_preview import OfficePreviewError, extract_office_preview_bytes
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.providers.base import TokenUsage
from coworker.recovery import DELIVERY_WRITE_TOOLS, SNAPSHOT_WRITE_TOOLS, write_targets
from coworker.risk import RiskClass, classify
from coworker.roots import RootDir
from coworker.server.app import create_app
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord
from coworker.subagents import runtime as subagent_runtime
from coworker.tools import ToolRegistry
from coworker.tools import office_docs as office_docs_mod
from coworker.tools.office_docs import office_document_tools
from coworker.tools.shell import (
    LocalExecutor,
    _BackgroundTask,
    _is_safe_posix_pgid,
    _kill_posix_pgid,
)
from coworker.turn_limits import DEFAULT_TURN_TOKEN_LIMIT, TurnBudget, _tokens_of
from coworker.web import guard as web_guard


class _StubProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="ok", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


class _FakeDriver:
    def __init__(self, *, redirect_to: str = "") -> None:
        self.surface_id = "cdp:9222:redteam-target"
        self.url = "about:blank"
        self.title = "Blank"
        self.text = "ok"
        self.redirect_to = redirect_to
        self.reset_called = False
        self.selected: list[tuple[str, str]] = []
        self.png_bytes = b"\x89PNG\r\n\x1a\nREDTEAMPNG"

    def navigate(self, url: str) -> str:
        if self.redirect_to and url != "about:blank":
            self.url = self.redirect_to
            return self.redirect_to
        self.url = url
        return url

    def reset_to_blank(self) -> None:
        self.reset_called = True
        self.url = "about:blank"

    def facts(self) -> dict[str, Any]:
        return {"url": self.url, "title": self.title, "text": self.text}

    def snapshot(self, *, max_chars: int = 20000) -> dict[str, Any]:
        return {"url": self.url, "title": self.title, "text": self.text, "controls": []}

    def controls(self) -> list[dict[str, Any]]:
        return []

    def screenshot(self, format: str = "png", *, full_page: bool = False) -> bytes:
        return self.png_bytes

    def click_selector(self, selector: str) -> None:
        return None

    def type_selector(self, selector: str, text: str, *, clear: bool = True) -> None:
        return None

    def select_selector(self, selector: str, value: str) -> None:
        self.selected.append((selector, value))

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _reset_browser_state():
    orig_rt = get_browser_runtime()
    orig_cdp = _BROWSER._cdp_endpoint
    orig_locked = _BROWSER._human_locked
    orig_paused = _BROWSER._paused
    orig_open = _BROWSER._state.get("open", False)
    try:
        yield
    finally:
        set_browser_runtime(orig_rt)
        _BROWSER._cdp_endpoint = orig_cdp
        _BROWSER._human_locked = orig_locked
        _BROWSER._paused = orig_paused
        _BROWSER._state["open"] = orig_open


# =============================================================================
# P0-1: SSRF bypasses (octal/hex/short IPv4, IPv6-embedded IPv4, redirects)
# =============================================================================


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://0177.0.0.1/",
        "http://012.0.0.1/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0x7f.0.0.1/",
        "http://127.1/",
        "http://127.0.1/",
        "http://0177.0.0.1./",
        "http://127.0.0.1./",
        "http://127.0.0.01/",
        "http://0/",
    ],
)
def test_p0_1_non_canonical_numeric_ipv4_rejected_before_dns(bad_url: str, monkeypatch):
    dns_called = []

    def _boom(*args, **kwargs):
        dns_called.append(args)
        # Simulate macOS getaddrinfo returning a public IP for 0177.0.0.1!
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("177.0.0.1", 80))]

    monkeypatch.setattr(web_guard.socket, "getaddrinfo", _boom)
    assert web_guard.check_url(bad_url) is not None, bad_url
    assert validate_navigation_url(bad_url) is not None, bad_url
    assert dns_called == [], f"DNS should never be consulted for {bad_url}"


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://[::ffff:100.100.100.200]/latest/meta-data/",
        "http://[::ffff:100.64.0.1]/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:198.18.0.1]/",
        "http://[::ffff:6464:64c8]/",  # 100.100.100.200 in hex
        "http://[64:ff9b::127.0.0.1]/",
        "http://[64:ff9b::169.254.169.254]/",
        "http://[64:ff9b::100.100.100.200]/",
        "http://[2002:7f00:0001::1]/",
        "http://[2001:0000:4136:e378:8000:63bf:3fff:fdd2]/",
        "http://[fd00:ec2::254]/",
    ],
)
def test_p0_1_ipv6_embedded_ipv4_and_metadata_blocked(bad_url: str):
    assert web_guard.check_url(bad_url) is not None, bad_url
    assert validate_navigation_url(bad_url) is not None, bad_url


def test_p0_1_public_ipv4_mapped_ipv6_still_allowed():
    assert web_guard.check_url("https://[::ffff:93.184.216.34]/") is None
    assert validate_navigation_url("https://[::ffff:93.184.216.34]/") is None


def test_p0_1_cdp_fetch_request_paused_blocks_redirect_to_loopback(monkeypatch):
    monkeypatch.setattr(
        web_guard.socket,
        "getaddrinfo",
        lambda host, port, *a, **k: [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    sent_calls: list[tuple[str, dict[str, Any]]] = []
    noreply_calls: list[tuple[str, dict[str, Any]]] = []
    handlers: dict[str, list[Any]] = {}

    class _FakeCdpCaller:
        def add_event_handler(self, method: str, fn):
            handlers.setdefault(method, []).append(fn)

        def remove_event_handler(self, method: str, fn):
            if method in handlers and fn in handlers[method]:
                handlers[method].remove(fn)

        def send_noreply(self, method: str, params=None, *, session_id=None):
            noreply_calls.append((method, dict(params or {})))

        def poll_events(self, timeout: float = 0.05):
            return None

        def call(self, method: str, params=None, *, session_id=None, **kw):
            sent_calls.append((method, dict(params or {})))
            if method == "Page.navigate" and (params or {}).get("url") == "https://public.example.test/start":
                # Simulate 302 redirect firing Fetch.requestPaused to localhost:8765
                for fn in list(handlers.get("Fetch.requestPaused") or ()):
                    fn(
                        {
                            "method": "Fetch.requestPaused",
                            "sessionId": session_id,
                            "params": {
                                "requestId": "req-redir-1",
                                "resourceType": "Document",
                                "request": {"url": "http://127.0.0.1:8765/v1/sessions"},
                            },
                        }
                    )
            return {}

    page = PageSession(_FakeCdpCaller(), "tgt-1", "sess-1", url_validator=validate_navigation_url)
    with pytest.raises(CdpNavigationBlockedError):
        page.navigate("https://public.example.test/start", settle=0.0, timeout=1.0)

    assert any(m == "Fetch.enable" for m, _ in sent_calls)
    assert ("Fetch.failRequest", {"requestId": "req-redir-1", "errorReason": "BlockedByClient"}) in noreply_calls
    assert any(m == "Page.navigate" and p.get("url") == "about:blank" for m, p in sent_calls)


def test_p0_1_runtime_blocks_post_nav_redirect_and_resets_blank(tmp_path, monkeypatch):
    monkeypatch.setattr(
        web_guard.socket,
        "getaddrinfo",
        lambda host, port, *a, **k: [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )
    driver = _FakeDriver(redirect_to="http://169.254.169.254/latest/meta-data/")
    rt = BrowserRuntimeManager(driver_factory=lambda: driver, workspace=tmp_path)
    res = rt.navigate("https://public.example.test/meta-refresh", by="agent")
    assert res["ok"] is False
    assert res["refused"] is True
    assert res["reason"] == ADDRESS_GUARD_REFUSED
    assert driver.reset_called is True
    assert driver.url == "about:blank"


# =============================================================================
# P0-2: stop-all / stop_session subagent isolation & protected read-only gate
# =============================================================================


def test_p0_2_subagent_cancel_scoping_and_protected_session_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("COWORKER_API_TOKEN", raising=False)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")
    app = create_app(manager)
    client = TestClient(app)

    # Accessible session s1, private assistant session s_priv, protected project session s_prot
    manager.get_engine("s1", agent="cowork", workspace=str(ws))
    manager.mark_running("s1")
    e_prot = manager.get_engine("s_prot", agent="cowork", workspace=str(ws))
    manager.mark_running("s_prot")
    manager.inbox.add("s_prot", "approval", "Protected approval")

    s_priv = "sa-other-assistant"
    manager.session_store.save(
        SessionRecord(
            session_id=s_priv,
            workspace=str(ws),
            model="gpt-5.5",
            mode="interactive",
            messages=[],
            assistant_id="sa-" + "c" * 32,
        ),
        _create_assistant=True,
    )

    # Mark s_prot as a protected read-only assistant-project session.
    monkeypatch.setattr(
        manager.assistant_project_runtime,
        "protected_session",
        lambda sid: {"project_id": "p1"} if sid == "s_prot" else None,
    )

    interrupted: list[str] = []

    class _SubStub:
        def __init__(self, tag: str, root: Path | None) -> None:
            self.tag = tag
            self.permissions = SimpleNamespace(workspace_root=root)

        def request_interrupt(self, *, hard: bool = False):
            interrupted.append(self.tag)
            return {"interrupted": True, "hard": hard, "revoked_approvals": 0, "hard_stop": None}

    subagent_runtime.register("sub-s1", _SubStub("sub-s1", ws), session_id="s1")
    subagent_runtime.register("sub-priv", _SubStub("sub-priv", ws), session_id=s_priv, assistant_id="sa-" + "c" * 32)
    subagent_runtime.register("sub-prot", _SubStub("sub-prot", ws), session_id="s_prot")
    subagent_runtime.register("sub-orphan", _SubStub("sub-orphan", None))

    try:
        # Unscoped cancel_active_subagents() must be fail-closed (cancels nothing).
        assert subagent_runtime.cancel_active_subagents(hard=True) == []
        # Workspace-scoped cancel must NEVER match workspace_root is None.
        ws_out = subagent_runtime.cancel_active_subagents(hard=True, workspace=tmp_path / "other_ws")
        assert ws_out == []
        assert "sub-orphan" not in interrupted

        # POST /v1/stop-all must stop ONLY s1 + sub-s1; skip s_priv, s_prot, and sub-orphan!
        resp = client.post("/v1/stop-all", json={"hard": True})
        assert resp.status_code == 200
        body = resp.json()
        assert body["stopped_sessions"] == ["s1"]
        assert body["cancelled_subagents"] == ["sub-s1"]
        assert interrupted == ["sub-s1"]
        assert not e_prot._cancel.is_set()
        assert len(manager.inbox.pending("s_prot")) == 1
    finally:
        for sid in ("sub-s1", "sub-priv", "sub-prot", "sub-orphan"):
            subagent_runtime.deregister(sid)


# =============================================================================
# P0-3 + P2-3: Feishu protobuf/fragment DoS caps + secret scrubbing
# =============================================================================


def test_p0_3_feishu_decode_bounds_and_wire_type_truncation():
    assert MAX_FRAME_BYTES == 4 * 1024 * 1024
    assert MAX_HEADERS == 64
    assert MAX_FRAGMENT_COUNT == 32
    assert MAX_FRAGMENT_BUCKETS == 256
    assert MAX_REASSEMBLED_BYTES == 4 * 1024 * 1024
    assert FRAGMENT_TTL_SECONDS == 30.0

    # Oversized frame rejected
    with pytest.raises(ValueError, match="MAX_FRAME_BYTES"):
        decode_ws_frame(b"\x00" * (MAX_FRAME_BYTES + 1))

    # Too many headers rejected
    too_many = FeishuWsFrame(
        method=1, headers=[(f"k{i}", "v") for i in range(MAX_HEADERS + 1)]
    )
    with pytest.raises(ValueError, match="MAX_HEADERS"):
        decode_ws_frame(encode_ws_frame(too_many))

    # Truncated wire-type 2 (length-delimited: field 8, wire 2, length 100, only 3 bytes follow)
    with pytest.raises(ValueError, match="truncated"):
        decode_ws_frame(bytes([(8 << 3) | 2, 100, 1, 2, 3]))

    # Truncated wire-type 1 (64-bit fixed: field 10, wire 1, only 3 bytes follow)
    with pytest.raises(ValueError, match="truncated"):
        decode_ws_frame(bytes([(10 << 3) | 1, 1, 2, 3]))

    # Truncated wire-type 5 (32-bit fixed: field 10, wire 5, only 2 bytes follow)
    with pytest.raises(ValueError, match="truncated"):
        decode_ws_frame(bytes([(10 << 3) | 5, 1, 2]))

    # Truncated inner header (field 5 len-delim containing truncated field 1 len=50)
    bad_hdr = bytes([(1 << 3) | 2, 50, ord("a")])
    frame_with_bad_hdr = bytes([(5 << 3) | 2, len(bad_hdr)]) + bad_hdr
    with pytest.raises(ValueError, match="truncated"):
        decode_ws_frame(frame_with_bad_hdr)


def test_p0_3_feishu_fragment_dos_caps_ttl_and_valid_reassembly(monkeypatch):
    adapter = FeishuAdapter("cli_a", "sec_12345")
    dispatched: list[dict[str, Any]] = []

    async def _capture(payload: dict[str, Any]) -> None:
        dispatched.append(payload)

    monkeypatch.setattr(adapter, "_dispatch_event_payload", _capture)

    async def _run():
        # 1. Out-of-bounds sum (huge sum must NOT allocate or loop)
        huge_sum = encode_ws_frame(
            FeishuWsFrame(
                method=1,
                headers=[("type", "event"), ("message_id", "m-huge"), ("sum", "99999999"), ("seq", "0")],
                payload=b"{}",
            )
        )
        await adapter._handle_raw_frame(huge_sum)
        assert "m-huge" not in adapter._fragments

        # 2. Out-of-bounds seq (>= sum or negative)
        for bad_seq in ("-1", "2"):
            bad_f = encode_ws_frame(
                FeishuWsFrame(
                    method=1,
                    headers=[("type", "event"), ("message_id", "m-seq"), ("sum", "2"), ("seq", bad_seq)],
                    payload=b"{}",
                )
            )
            await adapter._handle_raw_frame(bad_f)
        assert "m-seq" not in adapter._fragments

        # 3. Bucket flood capped at MAX_FRAGMENT_BUCKETS
        for i in range(MAX_FRAGMENT_BUCKETS + 40):
            frag = encode_ws_frame(
                FeishuWsFrame(
                    method=1,
                    headers=[("type", "event"), ("message_id", f"flood-{i}"), ("sum", "2"), ("seq", "0")],
                    payload=b"x",
                )
            )
            await adapter._handle_raw_frame(frag)
        assert len(adapter._fragments) <= MAX_FRAGMENT_BUCKETS

        # 4. Cumulative reassembled bytes cap
        big_chunk = b"a" * (MAX_REASSEMBLED_BYTES // 2 + 1024)
        for seq in (0, 1):
            frag = encode_ws_frame(
                FeishuWsFrame(
                    method=1,
                    headers=[("type", "event"), ("message_id", "m-big"), ("sum", "2"), ("seq", str(seq))],
                    payload=big_chunk,
                )
            )
            await adapter._handle_raw_frame(frag)
        assert "m-big" not in adapter._fragments

        # 5. TTL eviction
        adapter._fragments["stale-msg"] = (
            time.monotonic() - FRAGMENT_TTL_SECONDS - 5.0,
            2,
            {0: b"old"},
            3,
        )
        adapter._evict_fragments()
        assert "stale-msg" not in adapter._fragments

        # 6. Valid 2-part reassembly still works
        raw_json = json.dumps({"header": {"event_id": "e1"}, "event": {"ok": True}}).encode("utf-8")
        half = len(raw_json) // 2
        for seq, chunk in ((0, raw_json[:half]), (1, raw_json[half:])):
            frag = encode_ws_frame(
                FeishuWsFrame(
                    method=1,
                    headers=[("type", "event"), ("message_id", "m-ok"), ("sum", "2"), ("seq", str(seq))],
                    payload=chunk,
                )
            )
            await adapter._handle_raw_frame(frag)
        assert len(dispatched) == 1
        assert dispatched[0]["header"]["event_id"] == "e1"

    asyncio.run(_run())


def test_p2_3_scrub_feishu_secrets_short_bearer_and_query():
    # Short secret (>= 3 chars) scrubbed
    assert "abc" not in scrub_feishu_secrets("failed with abc in body", app_secret="abc")
    # Authorization Bearer scrubbed
    out_bearer = scrub_feishu_secrets("header Authorization: Bearer supersecret999 failed")
    assert "supersecret999" not in out_bearer
    # URL query params ticket=/token=/access_token= scrubbed
    url = "wss://msg.feishu.cn/ws/v2?service_id=1&ticket=tkt_secret_xyz&token=tok_999&access_token=acc_888"
    scrubbed_url = scrub_feishu_secrets(url)
    assert "tkt_secret_xyz" not in scrubbed_url
    assert "tok_999" not in scrubbed_url
    assert "acc_888" not in scrubbed_url
    assert "service_id=1" in scrubbed_url


# =============================================================================
# P0-4: browser_screenshot(path=...) arbitrary overwrite blocked
# =============================================================================


def test_p0_4_browser_screenshot_blocks_arbitrary_paths_and_symlinks(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"ORIGINAL")
    (ws / ".git").mkdir()

    driver = _FakeDriver()
    rt = BrowserRuntimeManager(driver_factory=lambda: driver, workspace=ws)
    set_browser_runtime(rt)
    monkeypatch.setattr("coworker.connectors.browser_automation._playwright_available", lambda: False)

    # Open session first
    rt.ensure_session()
    tools = {fn.__name__: fn for fn in make_browser_automation_tools()}
    shot = tools["browser_screenshot"]

    # 1. Default empty path writes unique .png inside managed_screenshot_dir
    res_default = shot("")
    assert res_default["ok"] is True
    p_default = Path(res_default["path"])
    assert p_default.is_relative_to(managed_screenshot_dir())
    assert p_default.suffix == ".png"
    assert p_default.read_bytes() == driver.png_bytes
    p_default.unlink(missing_ok=True)

    # 2. Outside workspace path refused
    res_outside = shot(str(outside))
    assert res_outside["ok"] is False and res_outside.get("refused") is True
    assert outside.read_bytes() == b"ORIGINAL"

    # 3. Traversal, home tilde, bad extension, protected .git/, and symlink all refused
    sym = ws / "sym.png"
    sym.symlink_to(outside)
    bad_paths = [
        "../outside.png",
        "~/pwn.png",
        str(ws / "evil.sh"),
        str(ws / ".git" / "pwn.png"),
        str(ws / ".env.png"),
        str(sym),
    ]
    for bad in bad_paths:
        res = shot(bad)
        assert res["ok"] is False and res.get("refused") is True, bad
    assert outside.read_bytes() == b"ORIGINAL"

    # 4. Valid workspace .png succeeds
    good = ws / "ok.png"
    res_good = shot(str(good))
    assert res_good["ok"] is True
    assert good.read_bytes() == driver.png_bytes


# =============================================================================
# P1-1: hard_stop() pgid == 1 / bool guard & no reap before SIGKILL
# =============================================================================


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PGID test")
def test_p1_1_pgid_guard_and_sigkill_before_reap(tmp_path, monkeypatch):
    assert _is_safe_posix_pgid(1) is False
    assert _is_safe_posix_pgid(True) is False
    assert _is_safe_posix_pgid(False) is False
    assert _is_safe_posix_pgid(0) is False
    assert _is_safe_posix_pgid(-42) is False

    # Spawn a real process that installs SIG_IGN on SIGTERM, signals readiness via a file,
    # and verify SIGKILL fires BEFORE proc is reaped (proc.returncode is still None).
    ready_file = tmp_path / "sig_ign.ready"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, sys, time; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "open(sys.argv[1], 'w').write('ok'); "
            "time.sleep(30)",
            str(ready_file),
        ],
        start_new_session=True,
    )
    deadline = time.monotonic() + 5.0
    while not ready_file.is_file() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ready_file.is_file(), "child failed to signal SIG_IGN readiness"

    events: list[tuple[str, Any]] = []
    orig_killpg = os.killpg

    def _spy_killpg(pgid: int, sig: int):
        if sig in (signal.SIGTERM, signal.SIGKILL):
            # proc.returncode MUST still be None (unreaped!) when SIGKILL is sent.
            events.append((f"sig:{sig}", proc.returncode))
        return orig_killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", _spy_killpg)
    try:
        killed = _kill_posix_pgid(proc, grace_seconds=0.05)
        assert killed is True
        assert proc.returncode is not None  # reaped AFTER SIGKILL
        sigkill_events = [rc for label, rc in events if label == f"sig:{signal.SIGKILL}"]
        assert sigkill_events == [None], f"proc was reaped before SIGKILL: {events}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)

    # Also verify _BackgroundTask.kill(force=True) sends SIGKILL BEFORE reaping proc.
    bg_ready = tmp_path / "bg_sig_ign.ready"
    bg_cmd = (
        f'{sys.executable} -c "import signal, time; '
        f"signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"open({str(bg_ready)!r}, 'w').write('ok'); time.sleep(30)\""
    )
    bg_task = _BackgroundTask("bg-p1-1", bg_cmd, str(tmp_path), dict(os.environ))
    bg_deadline = time.monotonic() + 5.0
    while not bg_ready.is_file() and time.monotonic() < bg_deadline:
        time.sleep(0.01)
    assert bg_ready.is_file()
    bg_events: list[tuple[str, Any]] = []

    def _spy_bg_killpg(pgid: int, sig: int):
        if sig in (signal.SIGTERM, signal.SIGKILL):
            bg_events.append((f"sig:{sig}", bg_task.proc.returncode))
        return orig_killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", _spy_bg_killpg)
    try:
        res = bg_task.kill(timeout=2.0, force=True, escalate_after=0.05)
        assert res["root_exit_confirmed"] is True
        bg_sigkills = [rc for label, rc in bg_events if label == f"sig:{signal.SIGKILL}"]
        assert bg_sigkills == [None], f"background proc was reaped before SIGKILL: {bg_events}"
    finally:
        if bg_task.proc.poll() is None:
            bg_task.proc.kill()
            bg_task.proc.wait(timeout=2)


# =============================================================================
# P1-2: read_xlsx duplicate ZIP entry, full XML/rels validation, TOCTOU-free
# =============================================================================


def _build_minimal_xlsx_bytes(extra_entries: list[tuple[str, bytes]] | None = None) -> bytes:
    """Create a valid minimal .xlsx archive in memory with optional extra/duplicate entries."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"] = "ok"
    buf = io.BytesIO()
    wb.save(buf)
    if not extra_entries:
        return buf.getvalue()

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(
        out, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info.filename))
        for name, data in extra_entries:
            zout.writestr(name, data)
    return out.getvalue()


def test_p1_2_xlsx_rejects_duplicate_zip_entries_and_hidden_xxe_and_toctou(tmp_path, monkeypatch):
    # 1. Exact duplicate ZIP entry rejected
    dup_exact = _build_minimal_xlsx_bytes([("xl/worksheets/sheet1.xml", b"<worksheet/>")])
    with pytest.raises(OfficePreviewError) as exc_exact:
        extract_office_preview_bytes(dup_exact, filename="dup.xlsx")
    assert exc_exact.value.code == "duplicate_zip_entry"

    # 2. Case-folded duplicate ZIP entry rejected
    dup_case = _build_minimal_xlsx_bytes([("XL/WORKSHEETS/SHEET1.XML", b"<worksheet/>")])
    with pytest.raises(OfficePreviewError) as exc_case:
        extract_office_preview_bytes(dup_case, filename="dup_case.xlsx")
    assert exc_case.value.code == "duplicate_zip_entry"

    # 3. XXE hidden in docProps/evil.xml or 42nd sheet rejected
    xxe_xml = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><a/>'
    hidden_xxe = _build_minimal_xlsx_bytes([("docProps/evil.xml", xxe_xml)])
    with pytest.raises(OfficePreviewError):
        extract_office_preview_bytes(hidden_xxe, filename="hidden_xxe.xlsx")

    sheet42_xxe = _build_minimal_xlsx_bytes([("xl/worksheets/sheet42.xml", xxe_xml)])
    with pytest.raises(OfficePreviewError):
        extract_office_preview_bytes(sheet42_xxe, filename="sheet42_xxe.xlsx")

    # 3b. Oversized XML entry in xl/styles.xml (streamed byte limit) rejected
    huge_styles = _build_minimal_xlsx_bytes([("xl/custom_styles.xml", b"<s/>" + b" " * 200_000)])
    with pytest.raises(OfficePreviewError) as exc_bomb:
        extract_office_preview_bytes(
            huge_styles,
            filename="bomb_styles.xlsx",
            max_entry_bytes=64_000,
            max_total_uncompressed_bytes=128_000,
        )
    assert exc_bomb.value.code in {"zip_entry_too_large", "zip_bomb_detected"}

    # 4. Single-read TOCTOU elimination in _read_xlsx_structured
    clean_xlsx = tmp_path / "clean.xlsx"
    clean_xlsx.write_bytes(_build_minimal_xlsx_bytes())
    open_calls = []
    orig_read = office_docs_mod._read_regular_file_nofollow

    def _spy_read(target: Path, **kw):
        open_calls.append(target)
        return orig_read(target, **kw)

    monkeypatch.setattr(office_docs_mod, "_read_regular_file_nofollow", _spy_read)
    monkeypatch.setattr(
        office_docs_mod,
        "extract_office_preview_file",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not double-open file")),
    )
    res = office_docs_mod._read_xlsx_structured(clean_xlsx, display_path="clean.xlsx")
    assert res["ok"] is True
    assert len(open_calls) == 1


# =============================================================================
# P1-3: _pptx_style_run XML attribute injection
# =============================================================================


def test_p1_3_pptx_style_run_blocks_xml_attribute_injection(tmp_path):
    tool = office_document_tools([RootDir(tmp_path, writable=True)])[0]
    res = tool(
        action="create_pptx",
        path="deck.pptx",
        spec={
            "font": 'Arial" evil="1',
            "title": "Security Check",
            "slides": [{"title": "Slide 1", "bullets": ["Safe bullet"]}],
        },
    )
    assert res["ok"] is True
    with zipfile.ZipFile(tmp_path / "deck.pptx", "r") as zf:
        slide_xml = zf.read("ppt/slides/slide1.xml").decode("utf-8")
    root = ET.fromstring(slide_xml)
    ea_nodes = [el for el in root.iter() if el.tag.endswith("}ea")]
    assert ea_nodes, "expected a:ea elements in slide1.xml"
    for ea in ea_nodes:
        assert "evil" not in ea.attrib
        assert ea.attrib.get("typeface") == 'Arial" evil="1'


# =============================================================================
# P1-4 + P1-7: Browser takeover across Playwright/cdp_endpoint + select + upload + voided count
# =============================================================================


def test_p1_4_and_p1_7_takeover_blocks_cdp_endpoint_select_upload_and_counts_voided(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        web_guard.socket,
        "getaddrinfo",
        lambda host, port, *a, **k: [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )
    driver = _FakeDriver()
    rt = BrowserRuntimeManager(driver_factory=lambda: driver, workspace=tmp_path)
    set_browser_runtime(rt)

    # Open session, select via SharedBrowserSession.act(), park a world-changing approval
    assert rt.navigate("https://public.example.test/form", by="agent")["ok"] is True
    sel_res = rt.select("#country", "CN", by="agent", host_approved=True)
    assert sel_res["ok"] is True
    assert driver.selected == [("#country", "CN")]
    assert any(ev.kind == "act" for ev in rt.session.events())

    parked = rt.act("submit_form", by="agent", target="#submit")
    assert parked["ok"] is False

    # Take over -> voided_approval_count matches len(voided_approvals) == 1
    taken = rt.take_over(by="human", reason="manual takeover")
    assert taken["ok"] is True
    assert len(taken["voided_approvals"]) == 1
    assert taken["voided_approval_count"] == 1
    assert rt.state()["voided_approval_count"] == 1

    # Even with Playwright "available" AND cdp_endpoint set, ALL browser_* tools MUST be blocked!
    monkeypatch.setattr("coworker.connectors.browser_automation._playwright_available", lambda: True)
    _BROWSER._cdp_endpoint = "http://127.0.0.1:9222"
    tools = {fn.__name__: fn for fn in make_browser_automation_tools()}

    for call_res in (
        tools["browser_open_url"]("https://public.example.test/next"),
        tools["browser_snapshot"](),
        tools["browser_get_text"](),
        tools["browser_click"]("#btn"),
        tools["browser_type"]("#in", "abc"),
        tools["browser_select"]("#country", "US"),
        # Nonexistent path MUST return AGENT_BLOCKED_BY_HUMAN, NOT file-not-found!
        tools["browser_upload_file"]("#file", str(tmp_path / "definitely-does-not-exist.txt")),
        tools["browser_wait"](100),
        tools["browser_screenshot"](""),
        tools["browser_close"](),
    ):
        assert call_res.get("refused") is True
        assert call_res.get("reason") == AGENT_BLOCKED_BY_HUMAN

    # Legacy Playwright takeover lock when shared runtime is closed
    rt.close(by="human")
    _BROWSER._cdp_endpoint = None
    _BROWSER._state["open"] = True
    lock_res = browser_take_over("human took legacy playwright")
    assert lock_res["ok"] is True
    assert lock_res["session_state"] == "human-driving"
    assert lock_res["voided_approval_count"] == 0
    assert tools["browser_click"]("#btn")["reason"] == AGENT_BLOCKED_BY_HUMAN
    hb_res = browser_hand_back("done")
    assert hb_res["ok"] is True
    assert hb_res["session_state"] == "agent-driving"


# =============================================================================
# P1-6: TurnBudget / usage Price / config / engine boundaries
# =============================================================================


def test_p1_6_turn_budget_negative_nan_tokens_and_price_table(tmp_path, monkeypatch):
    # 1. Negative / NaN / Inf limits clamp to 0 (no 0-step false trip)
    b = TurnBudget(
        step_limit=-1,
        cost_limit_usd=-5.0,
        wall_seconds=float("nan"),
        turn_token_limit=-100,
        session_cost_limit_usd=float("inf"),
        format_error_limit=-3,
    )
    assert b.step_limit == 0
    assert b.cost_limit_usd == 0.0
    assert b.wall_seconds == 0.0
    assert b.turn_token_limit == 0
    assert b.session_cost_limit_usd == 0.0
    assert b.format_error_limit == 0
    assert b.enabled is False
    b.start()
    assert b.exceeded(steps=0) is None

    # 2. Negative tokens clamped to 0 (cannot subtract cumulative tokens)
    assert _tokens_of(TokenUsage(input=-5000, output=-100, cache_read=-10, cache_write=-1)) == {
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
    }

    # 3. Price rejects negative / NaN / Inf rates
    with pytest.raises(ValueError):
        usage.Price(-1.0, 5.0)
    with pytest.raises(ValueError):
        usage.Price(float("nan"), 5.0)
    with pytest.raises(ValueError):
        usage.Price(1.0, float("inf"))

    bad_pricing = tmp_path / "prices.json"
    bad_pricing.write_text(
        json.dumps(
            {
                "neg-model": {"input": -1.0, "output": 5.0},
                "nan-model": {"input": float("nan"), "output": 5.0},
                "inf-model": {"input": 1.0, "output": float("inf")},
                "good-model": {"input": 2.0, "output": 6.0},
            }
        ),
        encoding="utf-8",
    )
    loaded = usage.load_price_table(bad_pricing, include_builtin=False)
    assert set(loaded.keys()) == {"good-model"}

    # 4. TurnEngine(max_cost_usd=3.0) without turn_limits preserves DEFAULT_TURN_TOKEN_LIMIT
    engine = TurnEngine(
        provider=_StubProvider(),
        model="custom-unknown-model",
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.PLAN),
        max_cost_usd=3.0,
    )
    assert engine.turn_token_limit == DEFAULT_TURN_TOKEN_LIMIT == 400_000

    # 5. load_config clamps negative turn limits from config.toml
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        "turn_step_limit = -5\nturn_cost_limit_usd = -1.5\nturn_token_limit = -99\n",
        encoding="utf-8",
    )
    cfg = load_config(global_path=cfg_file)
    assert cfg.turn_step_limit == 0
    assert cfg.turn_cost_limit_usd == 0.0
    assert cfg.turn_token_limit == 0


# =============================================================================
# P2-1, P2-2, P2-4, P2-7, P2-8
# =============================================================================


def test_p2_1_recovery_includes_office_document_excluding_read_xlsx():
    assert "office_document" in SNAPSHOT_WRITE_TOOLS
    assert "office_document" in DELIVERY_WRITE_TOOLS
    assert write_targets("office_document", {"action": "create_docx", "path": "report.docx"}) == [
        "report.docx"
    ]
    assert write_targets("office_document", {"action": "read_xlsx", "path": "data.xlsx"}) == []


def test_p2_2_pyinstaller_spec_drops_xlsxwriter_and_collects_lxml():
    spec_path = Path(__file__).resolve().parents[1] / "packaging" / "kdna-work-server.spec"
    text = spec_path.read_text(encoding="utf-8")
    assert '"xlsxwriter"' not in text
    assert '"lxml"' in text


def test_p2_4_get_browser_screenshot_returns_404_without_launching_browser(tmp_path, monkeypatch):
    launched = []

    def _never_launch():
        launched.append(True)
        return _FakeDriver()

    rt = BrowserRuntimeManager(driver_factory=_never_launch, workspace=tmp_path)
    set_browser_runtime(rt)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("COWORKER_API_TOKEN", raising=False)
    monkeypatch.setattr("coworker.connectors.browser_automation._playwright_available", lambda: False)

    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")
    client = TestClient(create_app(manager))

    res = client.get("/v1/browser/screenshot")
    assert res.status_code == 404
    body = res.json()
    assert body["ok"] is False
    assert body["reason"] == SESSION_CLOSED
    assert launched == [], "GET /v1/browser/screenshot must NEVER launch Chromium when idle"


def test_p2_7_office_document_read_xlsx_classified_as_read_in_plan_and_discuss(tmp_path):
    assert classify("office_document", {"action": "read_xlsx"}) is RiskClass.READ
    assert classify("office_document", {"action": "create_xlsx"}) is RiskClass.WRITE_LOCAL
    assert classify("office_document") is RiskClass.WRITE_LOCAL

    for mode in (Mode.PLAN, Mode.DISCUSS):
        pe = PermissionEngine(workspace_root=tmp_path, mode=mode)
        read_dec = pe.evaluate("office_document", {"action": "read_xlsx", "path": "a.xlsx"})
        assert read_dec.allowed is True, mode
        write_dec = pe.evaluate("office_document", {"action": "create_xlsx", "path": "a.xlsx"})
        assert write_dec.allowed is False, mode


def test_p2_8_create_xlsx_sanitizes_nan_inf_and_control_chars(tmp_path):
    tool = office_document_tools([RootDir(tmp_path, writable=True)])[0]
    res = tool(
        action="create_xlsx",
        path="sanitized.xlsx",
        spec={
            "title": "Clean\x00Title\x07",
            "headers": ["Metric\x01", "Value\x1f"],
            "rows": [
                ["NaN row\x00", float("nan")],
                ["Inf row\x0b", float("inf")],
                ["NegInf row\x0c", float("-inf")],
                ["Normal", 42.5],
            ],
        },
    )
    assert res["ok"] is True

    # Verify XML has no illegal empty numeric <v></v> and no illegal control characters
    with zipfile.ZipFile(tmp_path / "sanitized.xlsx", "r") as zf:
        sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "<v></v>" not in sheet_xml and "<v/>" not in sheet_xml
    for bad_ch in ("\x00", "\x01", "\x07", "\x0b", "\x0c", "\x1f"):
        assert bad_ch not in sheet_xml

    # And read_xlsx reads it cleanly
    read_res = tool(action="read_xlsx", path="sanitized.xlsx")
    assert read_res["ok"] is True
    rows = read_res["sheets"][0]["rows"]
    flat = [cell for row in rows for cell in row]
    assert "nan" in flat
    assert "inf" in flat
    assert "-inf" in flat
    assert 42.5 in flat
