"""Phase 2 Backend Hub integration tests.

Covers:
1. Out-of-band HTTP hard kill switch:
   - ``POST /v1/sessions/{id}/stop`` (sidecar token auth, ``assistant_access.check``,
     hard POSIX process-group kill, pending action-approval + Inbox prompt voiding,
     ``notify_data_changed("inbox")``, preview stop, and active subagent cascade);
   - ``POST /v1/stop-all`` (multi-session kill switch + assistant-access isolation).
2. Shared browser runtime HTTP routes:
   - ``GET /v1/browser/state``, ``POST|GET /v1/browser/screenshot``,
     ``POST /v1/browser/{take-over,hand-back,pause,resume,navigate,close}``;
   - Sidecar token auth enforcement (401 without token);
   - Strict URL/SSRF HTTP 400 rejection (``file://``, ``javascript:``, ``data:``,
     ``169.254.169.254``, ``127.0.0.1``, metadata hostnames, missing URL).
3. ``office_document`` risk classification + ``workspace_safe`` allow-inside / refuse-outside.
4. Limits & ``tool_spill_base`` wiring across ``agent.py``, ``subagents/runner.py``,
   and ``cli.py`` / ``CoworkerApp``.
"""

from __future__ import annotations

import os
import socket as _socket
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from coworker.agent import build_engine
from coworker.agents import code_agent
from coworker.browser.runtime import BrowserRuntimeManager, set_browser_runtime
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.risk import RiskClass, WRITE_TOOLS, classify
from coworker.server.app import create_app
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord
from coworker.subagents import runtime as subagent_runtime
from coworker.subagents.core import normalize_package
from coworker.subagents.runner import SubagentRunner, build_task_engine
from coworker.tools.office_docs import office_document_tools
from coworker.tools.shell import LocalExecutor
from coworker.tools.spill import TOOL_OUTPUT_MAX_CHARS
from coworker.tui.app import CoworkerApp
from coworker.workspace_safe import (
    PROFILE_WORKSPACE_SAFE,
    apply_workspace_safe_to_permissions,
    evaluate_workspace_safe_action,
)


class _StubProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="ok", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


class _FakeBrowserDriver:
    """In-memory browser driver matching ``BrowserDriver`` + CDP runtime hooks."""

    def __init__(self) -> None:
        self.surface_id = "cdp:9222:test-target"
        self.url = "about:blank"
        self.title = "Blank"
        self.text = ""
        self.controls_list: list[dict[str, Any]] = [
            {"tag": "button", "text": "Submit", "selector": "#submit"}
        ]
        self.closed = False
        self.png_bytes = b"\x89PNG\r\n\x1a\nPHASE2PNG"

    def navigate(self, url: str) -> str:
        self.url = url
        self.title = f"Page {url}"
        self.text = f"Content at {url}"
        return url

    def facts(self) -> dict[str, Any]:
        return {"url": self.url, "title": self.title, "text": self.text}

    def snapshot(self, *, max_chars: int = 20000) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "text": self.text[:max_chars],
            "controls": list(self.controls_list),
        }

    def controls(self) -> list[dict[str, Any]]:
        return list(self.controls_list)

    def screenshot(self, format: str = "png", *, full_page: bool = False) -> bytes:
        return self.png_bytes

    def click_selector(self, selector: str) -> None:
        return None

    def type_selector(self, selector: str, text: str, *, clear: bool = True) -> None:
        return None

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _public_fixture_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve synthetic public test hostnames without touching real DNS."""
    original = _socket.getaddrinfo
    synthetic_public = {"public.example.test", "example.com"}

    def resolver(host: Any, port: Any, *args: Any, **kw: Any):
        if isinstance(host, str) and host in synthetic_public:
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return original(host, port, *args, **kw)

    monkeypatch.setattr(_socket, "getaddrinfo", resolver)


@pytest.fixture
def isolated_browser_runtime(tmp_path):
    driver = _FakeBrowserDriver()
    rt = BrowserRuntimeManager(driver_factory=lambda: driver, workspace=tmp_path)
    set_browser_runtime(rt)
    try:
        yield rt, driver
    finally:
        try:
            rt.close(by="human")
        except Exception:
            pass
        set_browser_runtime(None)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _make_app_client(tmp_path: Path, monkeypatch, *, token: str = ""):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    if token:
        monkeypatch.setenv("COWORKER_API_TOKEN", token)
    else:
        monkeypatch.delenv("COWORKER_API_TOKEN", raising=False)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")
    app = create_app(manager)
    return manager, ws, TestClient(app)


# ── 1. Auth & assistant_access gates ─────────────────────────────────────────


def test_stop_and_browser_routes_require_sidecar_token(
    tmp_path, monkeypatch, isolated_browser_runtime
):
    token = "tok-phase2-secret"
    _manager, _ws, client = _make_app_client(tmp_path, monkeypatch, token=token)

    protected_calls = [
        ("POST", "/v1/sessions/s1/stop", {"hard": True}),
        ("POST", "/v1/stop-all", {"hard": True}),
        ("GET", "/v1/browser/state", None),
        ("POST", "/v1/browser/screenshot", None),
        ("GET", "/v1/browser/screenshot", None),
        ("POST", "/v1/browser/take-over", None),
        ("POST", "/v1/browser/hand-back", None),
        ("POST", "/v1/browser/pause", None),
        ("POST", "/v1/browser/resume", None),
        ("POST", "/v1/browser/navigate", {"url": "https://example.com"}),
        ("POST", "/v1/browser/close", None),
    ]

    for method, path, payload in protected_calls:
        res_unauth = client.request(method, path, json=payload)
        assert res_unauth.status_code == 401, (method, path, res_unauth.status_code)
        res_wrong = client.request(
            method, path, json=payload, headers={"X-Kdna-Work-Token": "wrong-token"}
        )
        assert res_wrong.status_code == 401, (method, path, res_wrong.status_code)

    headers = {"X-Kdna-Work-Token": token}
    ok_state = client.get("/v1/browser/state", headers=headers)
    assert ok_state.status_code == 200
    assert ok_state.json()["session_state"] == "closed"

    ok_stop = client.post("/v1/sessions/s1/stop", json={"hard": True}, headers=headers)
    assert ok_stop.status_code == 200
    assert ok_stop.json()["ok"] is True


def test_session_stop_enforces_assistant_access_check(tmp_path, monkeypatch):
    manager, ws, client = _make_app_client(tmp_path, monkeypatch)
    private_sid = "sa-private-session"
    manager.session_store.save(
        SessionRecord(
            session_id=private_sid,
            workspace=str(ws),
            model="gpt-5.5",
            mode="interactive",
            messages=[],
            assistant_id="sa-" + "a" * 32,
        ),
        _create_assistant=True,
    )

    res = client.post(f"/v1/sessions/{private_sid}/stop", json={"hard": True})
    assert res.status_code == 403
    assert res.json()["ok"] is False


# ── 2. Out-of-band HTTP hard kill switch ─────────────────────────────────────


def test_session_stop_hard_kills_process_voids_approvals_notifies_inbox_and_cascades(
    tmp_path, monkeypatch
):
    manager, ws, client = _make_app_client(tmp_path, monkeypatch)
    sid = "sess-hard-stop"
    engine = manager.get_engine(sid, agent="cowork", workspace=str(ws))
    manager.mark_running(sid)

    # Attach a real LocalExecutor running a background subprocess so hard_stop kills a real PID.
    local_exec = LocalExecutor(cwd=ws)
    bg_cmd = f'{sys.executable} -c "import time; time.sleep(30)"'
    bg_info = local_exec.run_background(bg_cmd)
    bg_task = local_exec.background_task(bg_info["task_id"])
    assert bg_task is not None
    bg_pid = int(bg_task.proc.pid)
    assert _pid_alive(bg_pid)
    engine.executor = local_exec

    # Mint a pending action-approval token on engine.approvals.
    engine.approvals.approve(
        "run_shell", {"command": "echo hi"}, cwd=str(ws), env={}
    )
    # Park a pending Inbox approval item for this session.
    inbox_item = manager.inbox.add(sid, "approval", "Approve shell command")
    assert len(manager.inbox.pending(sid)) == 1

    # Spy on notify_data_changed.
    notified_scopes: list[str] = []
    orig_notify = manager.notify_data_changed

    def _spy_notify(scope: str) -> None:
        notified_scopes.append(scope)
        orig_notify(scope)

    monkeypatch.setattr(manager, "notify_data_changed", _spy_notify)

    # Attach a fake running session preview.
    preview_stopped = {"called": False}

    class _FakePreview:
        running = True
        proc = type("_P", (), {"pid": 999991})()

        def stop(self):
            preview_stopped["called"] = True
            self.running = False
            return {"ok": True, "stopped": True}

    engine.session_preview = _FakePreview()

    # Register an active subagent scoped to this session's workspace.
    sub_interrupts: list[bool] = []

    class _FakeSubagentEngine:
        def __init__(self, root: Path) -> None:
            self.permissions = PermissionEngine(workspace_root=root, mode=Mode.PLAN)

        def request_interrupt(self, *, hard: bool = False) -> dict[str, Any]:
            sub_interrupts.append(hard)
            return {"interrupted": True, "hard": hard, "revoked_approvals": 0, "hard_stop": None}

    sub_id = "sub-phase2-cascade"
    subagent_runtime.register(sub_id, _FakeSubagentEngine(ws), session_id=sid)
    try:
        # Empty POST body -> defaults to hard=True.
        resp = client.post(f"/v1/sessions/{sid}/stop")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["stopped"] is True
        assert body["hard"] is True
        assert bg_pid in body["killed_pids"]
        assert body["voided_approvals"] >= 2  # action token + inbox item
        assert sub_id in body["cancelled_subagents"]

        # Subprocess actually terminated.
        deadline = time.monotonic() + 2.0
        while _pid_alive(bg_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _pid_alive(bg_pid)

        # Inbox prompt voided + GUI notified.
        assert manager.inbox.pending(sid) == []
        resolved = manager.inbox.get(inbox_item.id)
        assert resolved is not None and resolved.state != "pending"
        assert "inbox" in notified_scopes

        # Preview stopped + active subagent hard-interrupted.
        assert preview_stopped["called"] is True
        assert sub_interrupts == [True]
    finally:
        subagent_runtime.deregister(sub_id)
        local_exec.close()


def test_session_stop_soft_and_nonexistent(tmp_path, monkeypatch):
    manager, ws, client = _make_app_client(tmp_path, monkeypatch)

    # Nonexistent session -> idempotent ok=True, stopped=False.
    missing = client.post("/v1/sessions/no-such-session/stop", json={"hard": True})
    assert missing.status_code == 200
    assert missing.json()["ok"] is True
    assert missing.json()["stopped"] is False
    assert missing.json()["killed_pids"] == []
    assert missing.json()["voided_approvals"] == 0

    # Soft stop (hard=False): interrupts engine & voids inbox, does NOT stop preview/subagent.
    sid = "sess-soft"
    engine = manager.get_engine(sid, agent="cowork", workspace=str(ws))
    manager.inbox.add(sid, "question", "Need clarification")

    preview_stopped = {"called": False}

    class _FakePreview:
        running = True
        proc = None

        def stop(self):
            preview_stopped["called"] = True
            return {"ok": True}

    engine.session_preview = _FakePreview()

    resp = client.post(f"/v1/sessions/{sid}/stop", json={"hard": False})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["stopped"] is True
    assert data["hard"] is False
    assert data["voided_approvals"] >= 1
    assert manager.inbox.pending(sid) == []
    assert preview_stopped["called"] is False


def test_stop_all_stops_accessible_sessions_and_respects_assistant_isolation(
    tmp_path, monkeypatch
):
    manager, ws, client = _make_app_client(tmp_path, monkeypatch)
    e1 = manager.get_engine("s-all-1", agent="cowork", workspace=str(ws))
    e2 = manager.get_engine("s-all-2", agent="cowork", workspace=str(ws))
    manager.mark_running("s-all-1")
    manager.mark_running("s-all-2")
    manager.inbox.add("s-all-1", "approval", "Pending 1")
    manager.inbox.add("s-all-2", "approval", "Pending 2")

    # Add an unauthorized private assistant session that must NOT be stopped by anonymous caller.
    priv_sid = "sa-isolated-1"
    manager.session_store.save(
        SessionRecord(
            session_id=priv_sid,
            workspace=str(ws),
            model="gpt-5.5",
            mode="interactive",
            messages=[],
            assistant_id="sa-" + "b" * 32,
        ),
        _create_assistant=True,
    )
    manager.inbox.add(priv_sid, "approval", "Private pending")

    resp = client.post("/v1/stop-all")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert set(body["stopped_sessions"]) == {"s-all-1", "s-all-2"}
    assert priv_sid not in body["stopped_sessions"]
    assert body["voided_approvals"] >= 2
    assert e1._cancel.is_set()
    assert e2._cancel.is_set()
    assert manager.inbox.pending("s-all-1") == []
    assert manager.inbox.pending("s-all-2") == []
    assert len(manager.inbox.pending(priv_sid)) == 1


# ── 3. Shared browser runtime HTTP routes + SSRF 400 rejection ───────────────


def test_browser_runtime_routes_full_lifecycle_and_ssrf_400(
    tmp_path, monkeypatch, isolated_browser_runtime
):
    rt, driver = isolated_browser_runtime
    _manager, _ws, client = _make_app_client(tmp_path, monkeypatch)

    # Initial closed state.
    st0 = client.get("/v1/browser/state")
    assert st0.status_code == 200
    assert st0.json()["open"] is False
    assert st0.json()["session_state"] == "closed"

    # Agent opens a page and parks a world-changing approval.
    nav_agent = rt.navigate("https://public.example.test/dashboard", by="agent")
    assert nav_agent["ok"] is True
    parked = rt.act("submit_form", by="agent", target="#submit")
    assert parked["ok"] is False

    st1 = client.get("/v1/browser/state").json()
    assert st1["open"] is True
    assert st1["session_state"] == "agent-driving"
    assert st1["pending_approval_count"] == 1
    assert st1["url"] == "https://public.example.test/dashboard"

    # Both POST and GET /v1/browser/screenshot work.
    shot_post = client.post("/v1/browser/screenshot")
    assert shot_post.status_code == 200
    assert shot_post.json()["ok"] is True
    assert shot_post.json()["screenshot_data_url"].startswith("data:image/png;base64,")

    shot_get = client.get("/v1/browser/screenshot")
    assert shot_get.status_code == 200
    assert shot_get.json()["ok"] is True

    # Human take-over (empty body, matching frontend postBrowserAction).
    take = client.post("/v1/browser/take-over")
    assert take.status_code == 200
    take_data = take.json()
    assert take_data["ok"] is True
    assert take_data["session_state"] == "human-driving"
    assert len(take_data["voided_approvals"]) == 1

    # Human navigates to a safe public URL while in human-driving state.
    nav_ok = client.post(
        "/v1/browser/navigate", json={"url": "https://public.example.test/settings"}
    )
    assert nav_ok.status_code == 200
    assert nav_ok.json()["ok"] is True
    assert driver.url == "https://public.example.test/settings"

    # SSRF & disallowed schemes MUST return HTTP 400 and never reach the driver.
    bad_urls = [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,<h1>x</h1>",
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8765/v1/health",
        "http://metadata.google.internal/computeMetadata/v1/",
        "",
    ]
    for bad in bad_urls:
        r = client.post("/v1/browser/navigate", json={"url": bad})
        assert r.status_code == 400, (bad, r.status_code, r.text)
        assert r.json()["ok"] is False
    r_missing = client.post("/v1/browser/navigate", json={})
    assert r_missing.status_code == 400
    assert driver.url == "https://public.example.test/settings"

    # Hand back -> agent-driving -> pause -> paused -> resume -> agent-driving -> close -> closed.
    hb = client.post("/v1/browser/hand-back")
    assert hb.status_code == 200
    assert hb.json()["ok"] is True
    assert hb.json()["session_state"] == "agent-driving"

    paused = client.post("/v1/browser/pause")
    assert paused.status_code == 200
    assert paused.json()["ok"] is True
    assert paused.json()["session_state"] == "paused"

    resumed = client.post("/v1/browser/resume")
    assert resumed.status_code == 200
    assert resumed.json()["ok"] is True
    assert resumed.json()["session_state"] == "agent-driving"

    closed = client.post("/v1/browser/close")
    assert closed.status_code == 200
    assert closed.json()["ok"] is True
    assert closed.json()["session_state"] == "closed"
    assert driver.closed is True

    st_final = client.get("/v1/browser/state").json()
    assert st_final["open"] is False
    assert st_final["session_state"] == "closed"


# ── 4. office_document under workspace_safe ──────────────────────────────────


def test_office_document_classified_as_write_local_and_allowed_under_workspace_safe(
    tmp_path,
):
    ws = tmp_path / "ws"
    ws.mkdir()
    office_tool = office_document_tools([{"path": ws, "writable": True}])[0]
    meta = office_tool.__aisuite_tool_metadata__

    assert "office_document" in WRITE_TOOLS
    assert classify("office_document", meta) is RiskClass.WRITE_LOCAL

    # Inside workspace under workspace_safe -> auto-allowed (not tripped by Red Line 1).
    allowed = evaluate_workspace_safe_action(
        PROFILE_WORKSPACE_SAFE,
        "office_document",
        {"action": "create_docx", "path": "reports/q1.docx"},
        workspace=ws,
        sandboxed=True,
        metadata=meta,
    )
    assert allowed.allowed is True
    assert allowed.requires_approval is False

    # Outside workspace -> still refused fail-closed.
    outside_rel = evaluate_workspace_safe_action(
        PROFILE_WORKSPACE_SAFE,
        "office_document",
        {"action": "create_docx", "path": "../escape.docx"},
        workspace=ws,
        sandboxed=True,
        metadata=meta,
    )
    assert outside_rel.allowed is False
    assert outside_rel.requires_approval is True
    assert outside_rel.invariant == "outside_workspace"

    outside_abs = evaluate_workspace_safe_action(
        PROFILE_WORKSPACE_SAFE,
        "office_document",
        {"action": "create_pdf", "path": str(tmp_path / "outside.pdf")},
        workspace=ws,
        sandboxed=True,
        metadata=meta,
    )
    assert outside_abs.allowed is False
    assert outside_abs.requires_approval is True
    assert outside_abs.invariant == "outside_workspace"

    # Protected directory inside workspace -> also refused fail-closed.
    protected = evaluate_workspace_safe_action(
        PROFILE_WORKSPACE_SAFE,
        "office_document",
        {"action": "create_docx", "path": ".git/evil.docx"},
        workspace=ws,
        sandboxed=True,
        metadata=meta,
    )
    assert protected.allowed is False
    assert protected.requires_approval is True

    # Live PermissionEngine wiring agrees end-to-end.
    perms = PermissionEngine(workspace_root=ws, mode=Mode.INTERACTIVE)
    apply_workspace_safe_to_permissions(perms, PROFILE_WORKSPACE_SAFE)
    assert perms.evaluate(
        "office_document",
        {"action": "create_xlsx", "path": "reports/summary.xlsx"},
        meta,
    ).allowed is True
    assert perms.evaluate(
        "office_document",
        {"action": "create_xlsx", "path": "../escape.xlsx"},
        meta,
    ).allowed is False


# ── 5. Subagent tool_spill_base + turn limits + CLI/TUI wiring ───────────────


def test_agent_and_subagent_turn_limits_and_tool_spill_wiring(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text(
        "turn_step_limit = 42\n"
        "turn_cost_limit_usd = 2.5\n"
        "session_cost_limit_usd = 12.5\n"
        "turn_token_limit = 250000\n",
        encoding="utf-8",
    )

    # 1. Main engine receives session_cost_limit_usd and turn_token_limit from config.
    main_spill = tmp_path / "main-spill"
    main_engine = build_engine(
        agent=code_agent(),
        workspace=ws,
        provider=_StubProvider(),
        session_id="sess-limits",
        tool_spill_base=main_spill,
    )
    assert main_engine._budget.step_limit == 42
    assert main_engine._budget.cost_limit_usd == pytest.approx(2.5)
    assert main_engine._budget.session_cost_limit_usd == pytest.approx(12.5)
    assert main_engine._budget.turn_token_limit == 250_000
    assert main_engine.tool_spill_root == main_spill / "sess-limits"

    # 2. Subagent build_task_engine wires tool_spill_base + registers read_tool_output + forwards limits.
    sub_spill = tmp_path / "sub-spill"
    child = build_task_engine(
        normalize_package({"description": "inspect big file"}),
        workspace=ws,
        provider=_StubProvider(),
        model="gpt-5.5",
        tool_spill_base=sub_spill,
        subagent_id="sub-123",
    )
    assert child.tool_spill_root == sub_spill / "subagent-sub-123"
    assert child.registry.get("read_tool_output") is not None
    assert child._budget.step_limit == 42
    assert child._budget.cost_limit_usd == pytest.approx(2.5)
    assert child._budget.session_cost_limit_usd == pytest.approx(12.5)
    assert child._budget.turn_token_limit == 250_000

    # End-to-end spill & retrieve inside child engine.
    big_text = "Z" * (TOOL_OUTPUT_MAX_CHARS * 2)
    msg = child._tool_result_message(
        ToolCall(id="tc-1", name="read_file", arguments={"path": "big.txt"}),
        {"content": big_text},
    )
    assert msg.get("_spill", {}).get("spilled") is True
    locator = msg["_spill"]["locator"]
    assert Path(msg["_spill"]["path"]).is_relative_to(sub_spill)
    retrieved = child.registry.execute("read_tool_output", {"locator": locator})
    assert "error" not in retrieved
    assert big_text in retrieved["text"]

    # 3. SubagentRunner stores custom tool_spill_base.
    runner = SubagentRunner(
        workspace=ws,
        provider=_StubProvider(),
        model="gpt-5.5",
        tool_spill_base=sub_spill,
    )
    assert runner.tool_spill_base == sub_spill


@pytest.mark.asyncio
async def test_cli_tui_app_forwards_tool_spill_base(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    spill_base = tmp_path / "cli-spill"
    app = CoworkerApp(
        workspace=tmp_path,
        provider=_StubProvider(),
        session_id="cli-sess-1",
        tool_spill_base=spill_base,
    )
    async with app.run_test():
        assert app.engine is not None
        assert app.engine.tool_spill_root == spill_base / "cli-sess-1"
        assert app.engine.registry.get("read_tool_output") is not None
