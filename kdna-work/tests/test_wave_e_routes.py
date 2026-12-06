"""Wave E end-to-end HTTP integration tests over ``create_app(manager)``.

Covers all 4 Wave E pillars mounted in ``coworker.server.app.create_app`` and wired
into ``coworker.server.manager.SessionManager`` and ``coworker.engine.TurnEngine``:

1. Global sidecar token (401) & login-wall enforcement across every new Wave E route
   (zero public exemptions).
2. Pillar E1: Sleep-Time memory consolidation routes (list/accept/dismiss, strict K14
   ``confirmed_by_user: true`` gate) and post-turn ``manager.mark_idle()`` hook
   (skipping protected / assistant sessions).
3. Pillar E2: Unified capability gateway (``/v1/capabilities/search`` & ``/describe``),
   dual-model routing settings (``/v1/settings/routing``), and per-session limits
   (``/v1/sessions/{id}/limits``, rejecting negative/NaN/Infinity/bool/unknown inputs).
4. Pillar E3: Real ``TurnEngine`` bounded snapshot hooks (pre-turn message count,
   created files, opaque ``run_shell`` baseline, post-turn diff), ``/v1/sessions/{id}/changes``,
   ``/v1/recovery/turn-checkpoints/{id}/diff`` & ``/rewind`` (``files_only`` +
   ``files_and_conversation`` + 409 while running), and full Git worktree routes
   (``/v1/projects/{pid}/worktrees`` + create/diff/merge-preview/delete).
5. Pillar E4: ``GET /v1/devices`` (``plain`` omits ``ring`` and writes no key; ``sealed``
   persists a stable ``identity_fingerprint`` across restarts) and mobile relay thin
   routes (``POST /v1/devices/relay-pairing-code`` & ``POST /v1/devices/relay/connect``).
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from coworker.tools import schema as ai
import pytest
from fastapi.testclient import TestClient

from coworker.edge.identity_store import IDENTITY_KEY_FILENAME
from coworker.edge.mode import EDGE_MODE_ENV, EDGE_MODE_PLAIN, EDGE_MODE_SEALED
from coworker.engine import EventType, TurnEngine
from coworker.memory.sleep_consolidation import (
    PROPOSALS_FILENAME,
    STATUS_DISMISSED,
    TARGET_PERSONAL_ASSET,
)
from coworker.permissions import Mode, PermissionEngine
from coworker.projects import CreatedBy
from coworker.projects.worktree import STATE_READY, STATE_REMOVED
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord
from coworker.tools.registry import ToolRegistry
from coworker.tools.shell import LocalExecutor, shell_tools

SIDECAR_TOKEN = "wave-e-sidecar-secret-token"
AUTH_HEADERS = {"X-Kdna-Work-Token": SIDECAR_TOKEN}


class _ScriptedProvider(ProviderClient):
    """Deterministic multi-turn provider for real TurnEngine end-to-end tests."""

    def __init__(self, turns: Optional[list[AssistantTurn]] = None) -> None:
        self._turns = list(turns or [])

    def complete(self, *, model, messages, tools=None, **settings) -> AssistantTurn:
        if self._turns:
            return self._turns.pop(0)
        return AssistantTurn(text="ok", finish_reason="stop")

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(tools=True)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        # The fixture owns its synthetic author and must not invoke developer Git hooks.
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    )


def _init_git_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "wave-e@example.invalid")
    _git(root, "config", "user.name", "wave-e-tester")
    (root / "README.md").write_text("# Wave E Repo\nline 2\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def _make_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    workspace: Optional[Path] = None,
    data_dir: Optional[Path] = None,
    edge_mode: str = EDGE_MODE_PLAIN,
    api_token: str = SIDECAR_TOKEN,
    provider: Optional[ProviderClient] = None,
) -> SessionManager:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    ws = workspace or (tmp_path / "ws")
    ws.mkdir(parents=True, exist_ok=True)
    dd = data_dir or (tmp_path / "data")
    dd.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("COWORKER_STATE_DIR", str(state_dir))
    monkeypatch.setenv("COWORKER_API_TOKEN", api_token)
    monkeypatch.setenv(EDGE_MODE_ENV, edge_mode)
    return SessionManager(
        workspace=ws,
        data_dir=dd,
        provider=provider or _ScriptedProvider(),
    )


# --------------------------------------------------------------------------- #
# 1. Global sidecar token & login-wall protection across all new routes
# --------------------------------------------------------------------------- #


def test_all_wave_e_routes_require_sidecar_token_and_wall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _make_manager(tmp_path, monkeypatch)
    app = create_app(manager)

    routes: list[tuple[str, str, Optional[dict[str, Any]]]] = [
        # Pillar E1
        ("GET", "/v1/memory/consolidation/proposals", None),
        ("POST", "/v1/memory/consolidation/proposals/mcp-000000000000/accept", {"confirmed_by_user": True}),
        ("POST", "/v1/memory/consolidation/proposals/mcp-000000000000/dismiss", {}),
        # Pillar E2
        ("GET", "/v1/capabilities/search?q=file", None),
        ("GET", "/v1/capabilities/describe?id=tool:read_file", None),
        ("GET", "/v1/settings/routing", None),
        ("POST", "/v1/settings/routing", {"enabled": False}),
        ("GET", "/v1/sessions/sess-auth/limits", None),
        ("POST", "/v1/sessions/sess-auth/limits", {"max_steps": 10}),
        # Pillar E3
        ("GET", "/v1/sessions/sess-auth/changes?scope=last_turn", None),
        ("GET", "/v1/recovery/turn-checkpoints/chk-missing/diff", None),
        ("POST", "/v1/recovery/turn-checkpoints/chk-missing/rewind", {"restore_mode": "files_only"}),
        ("GET", "/v1/projects/p000000000001/worktrees", None),
        ("POST", "/v1/projects/p000000000001/tasks/t1/worktree", {}),
        ("GET", "/v1/projects/p000000000001/tasks/t1/worktree/diff", None),
        ("POST", "/v1/projects/p000000000001/tasks/t1/worktree/merge-preview", {}),
        ("DELETE", "/v1/projects/p000000000001/tasks/t1/worktree", None),
        # Pillar E4
        ("GET", "/v1/devices", None),
        ("POST", "/v1/devices/relay-pairing-code", {}),
        ("POST", "/v1/devices/relay/connect", {}),
    ]

    with TestClient(app) as client:
        for method, path, payload in routes:
            if payload is None:
                resp = client.request(method, path)
            else:
                resp = client.request(method, path, json=payload)
            assert resp.status_code == 401, f"expected 401 without token on {method} {path}, got {resp.status_code}"

        # With valid sidecar token, login-wall denial must still return 401 (never exempted).
        from coworker import account_wall

        monkeypatch.setattr(account_wall, "request_allowed", lambda m, p: False)
        for method, path, payload in routes:
            if payload is None:
                resp = client.request(method, path, headers=AUTH_HEADERS)
            else:
                resp = client.request(method, path, headers=AUTH_HEADERS, json=payload)
            assert resp.status_code == 401, f"expected 401 behind login wall on {method} {path}, got {resp.status_code}"


# --------------------------------------------------------------------------- #
# 2. Pillar E1: Sleep-Time Consolidation HTTP routes & mark_idle hook
# --------------------------------------------------------------------------- #


def test_e1_sleep_consolidation_routes_and_mark_idle_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _make_manager(tmp_path, monkeypatch)
    notified: list[str] = []
    monkeypatch.setattr(manager, "notify_data_changed", lambda scope: notified.append(scope))

    # Ordinary session with two standing preferences
    ordinary_sid = "sess-e1-ordinary"
    manager.session_store.save(
        SessionRecord(
            session_id=ordinary_sid,
            workspace=str(tmp_path / "ws"),
            model="test",
            mode="interactive",
            messages=[
                {"role": "user", "content": "以后写周报默认先给三条核心结论，再附详细明细。"},
                {"role": "assistant", "content": "明白。"},
                {"role": "user", "content": "以后输出会议纪要总是列出负责人和截止日期。"},
            ],
        )
    )

    # Assistant-bound session: must NEVER be consolidated
    asst_sid = "sess-e1-asst"
    manager.session_store.create_assistant_session(
        SessionRecord(
            session_id=asst_sid,
            workspace=str(tmp_path / "ws"),
            model="test",
            mode="interactive",
            assistant_id="asst-e1-private",
            messages=[],
        )
    )
    manager.session_store.save(
        SessionRecord(
            session_id=asst_sid,
            workspace=str(tmp_path / "ws"),
            model="test",
            mode="interactive",
            assistant_id="asst-e1-private",
            messages=[{"role": "user", "content": "以后所有邮件一律使用德语输出，绝不用中文。"}],
        )
    )

    # Protected project session: must NEVER be consolidated
    prot_sid = "sess-e1-protected"
    manager.session_store.save(
        SessionRecord(
            session_id=prot_sid,
            workspace=str(tmp_path / "ws"),
            model="test",
            mode="interactive",
            messages=[{"role": "user", "content": "以后所有汇报一律使用法语输出。"}],
        )
    )
    monkeypatch.setattr(
        manager.assistant_project_runtime,
        "protected_session",
        lambda sid: sid == prot_sid,
    )

    # Simulate end-of-turn idle hooks on all three sessions.
    manager.mark_idle(asst_sid)
    manager.mark_idle(prot_sid)
    assert not (manager.data_dir / PROPOSALS_FILENAME).exists()

    manager.mark_idle(ordinary_sid)
    prop_file = manager.data_dir / PROPOSALS_FILENAME
    assert prop_file.is_file()
    raw_proposals_text = prop_file.read_text(encoding="utf-8")
    assert "德语" not in raw_proposals_text
    assert "法语" not in raw_proposals_text
    assert "memory" in notified
    # Strict K14: personal memory asset must remain untouched until explicit user accept.
    assert not manager.personal_memory_store.asset_exists()

    app = create_app(manager)
    with TestClient(app) as client:
        r_list = client.get("/v1/memory/consolidation/proposals", headers=AUTH_HEADERS)
        assert r_list.status_code == 200
        lbody = r_list.json()
        assert lbody["ok"] is True
        assert lbody["pending_count"] >= 2
        p0, p1 = lbody["proposals"][0], lbody["proposals"][1]

        # Reject missing / false / string confirmed_by_user (strict boolean True required)
        for bad_body in ({}, {"confirmed_by_user": False}, {"confirmed_by_user": "true"}):
            r_bad = client.post(
                f"/v1/memory/consolidation/proposals/{p0['proposal_id']}/accept",
                headers=AUTH_HEADERS,
                json=bad_body,
            )
            assert r_bad.status_code == 400
            assert r_bad.json()["code"] == "MEMORY_K14_USER_CONFIRMATION_REQUIRED"
        assert not manager.personal_memory_store.asset_exists()

        # Accept with confirmed_by_user: true -> commits personal asset with not_when
        r_ok = client.post(
            f"/v1/memory/consolidation/proposals/{p0['proposal_id']}/accept",
            headers=AUTH_HEADERS,
            json={
                "confirmed_by_user": True,
                "not_when": "紧急故障复盘时",
                "target": TARGET_PERSONAL_ASSET,
            },
        )
        assert r_ok.status_code == 200
        ok_body = r_ok.json()
        assert ok_body["ok"] is True
        assert ok_body["version"] == "0.1.0"
        assert ok_body["does_not_apply_when"] == ["紧急故障复盘时"]
        assert manager.personal_memory_store.asset_exists()

        # Dismiss second proposal -> never resurfaces on ?refresh=1
        r_dismiss = client.post(
            f"/v1/memory/consolidation/proposals/{p1['proposal_id']}/dismiss",
            headers=AUTH_HEADERS,
            json={"reason": "暂不需要"},
        )
        assert r_dismiss.status_code == 200
        assert r_dismiss.json()["status"] == STATUS_DISMISSED

        r_after = client.get(
            "/v1/memory/consolidation/proposals?refresh=1", headers=AUTH_HEADERS
        )
        assert r_after.status_code == 200
        remaining_ids = {p["proposal_id"] for p in r_after.json()["proposals"]}
        assert p0["proposal_id"] not in remaining_ids
        assert p1["proposal_id"] not in remaining_ids


# --------------------------------------------------------------------------- #
# 3. Pillar E2: Capabilities, Dual-Model Routing & Per-Session Limits
# --------------------------------------------------------------------------- #


def test_e2_capabilities_routing_and_session_limits_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    manager = _make_manager(tmp_path, monkeypatch, workspace=ws)

    # Wire a real live TurnEngine into manager._engines so search/describe & limits exercise live hooks.
    sid = "sess-e2-live"
    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(ws), allow_write=True))
    engine = TurnEngine(
        provider=_ScriptedProvider(),
        registry=registry,
        permissions=PermissionEngine(workspace_root=ws, mode=Mode.AUTO),
        model="openai:gpt-5",
    )
    manager._engines[sid] = engine
    manager.session_store.save(
        SessionRecord(
            session_id=sid,
            workspace=str(ws),
            model="openai:gpt-5",
            mode="auto",
            messages=[{"role": "user", "content": "hi"}],
        )
    )

    app = create_app(manager)
    with TestClient(app) as client:
        # 1. GET /v1/capabilities/search & /describe (read-only, never mutates _turn_tool_loads)
        r_search = client.get(
            f"/v1/capabilities/search?q=read_file&session_id={sid}",
            headers=AUTH_HEADERS,
        )
        assert r_search.status_code == 200
        sbody = r_search.json()
        assert sbody["ok"] is True
        tool_cards = [c for c in sbody["items"] if c["kind"] == "tool"]
        assert any(c["id"] == "tool:read_file" for c in tool_cards)

        r_desc = client.get(
            f"/v1/capabilities/describe?id=tool:read_file&session_id={sid}",
            headers=AUTH_HEADERS,
        )
        assert r_desc.status_code == 200
        dbody = r_desc.json()
        assert dbody["ok"] is True
        assert dbody["id"] == "tool:read_file"
        assert dbody["kind"] == "tool"
        assert isinstance(dbody.get("schema"), dict)
        assert dbody.get("loaded_into_session") is False
        assert not getattr(engine, "_turn_tool_loads", set())

        assert (
            client.get("/v1/capabilities/describe", headers=AUTH_HEADERS).status_code == 400
        )
        assert (
            client.get(
                "/v1/capabilities/describe?id=tool:no_such_tool", headers=AUTH_HEADERS
            ).status_code
            == 404
        )

        # 2. GET / POST /v1/settings/routing
        r_route_get = client.get("/v1/settings/routing", headers=AUTH_HEADERS)
        assert r_route_get.status_code == 200
        assert r_route_get.json()["ok"] is True
        assert r_route_get.json()["enabled"] is False

        r_route_post = client.post(
            "/v1/settings/routing",
            headers=AUTH_HEADERS,
            json={
                "enabled": True,
                "lead_model": "anthropic:claude-sonnet-4-6",
                "worker_model": "openai:gpt-5-mini",
                "capability_gateway": True,
            },
        )
        assert r_route_post.status_code == 200
        rp = r_route_post.json()
        assert rp["ok"] is True
        assert rp["enabled"] is True
        assert rp["lead_model"] == "anthropic:claude-sonnet-4-6"
        assert rp["worker_model"] == "openai:gpt-5-mini"
        assert rp["capability_gateway"] is True
        # Live non-protected engine updated immediately
        assert engine.dual_routing_snapshot()["enabled"] is True
        assert engine.dual_routing_snapshot()["worker_model"] == "openai:gpt-5-mini"

        # Persisted across fresh GET
        r_route_get2 = client.get("/v1/settings/routing", headers=AUTH_HEADERS)
        assert r_route_get2.status_code == 200
        assert r_route_get2.json()["enabled"] is True

        # 3. GET / POST /v1/sessions/{id}/limits
        r_lim0 = client.get(f"/v1/sessions/{sid}/limits", headers=AUTH_HEADERS)
        assert r_lim0.status_code == 200
        assert r_lim0.json()["ok"] is True
        assert r_lim0.json()["live"] is True

        r_lim_ok = client.post(
            f"/v1/sessions/{sid}/limits",
            headers=AUTH_HEADERS,
            json={
                "max_steps": 18,
                "max_cost_usd": 1.25,
                "session_cost_limit_usd": 4.5,
                "turn_token_limit": 50000,
                "wall_seconds": 120.0,
                "format_error_limit": 3,
            },
        )
        assert r_lim_ok.status_code == 200
        lbody = r_lim_ok.json()
        assert lbody["ok"] is True
        assert lbody["max_steps"] == 18
        assert lbody["max_cost_usd"] == 1.25
        assert lbody["session_cost_limit_usd"] == 4.5
        assert lbody["turn_token_limit"] == 50000
        assert lbody["wall_seconds"] == 120.0
        assert lbody["format_error_limit"] == 3

        # Reject negative, bool, NaN/Infinity string, raw JSON NaN/Infinity, and unknown fields
        bad_payloads: list[dict[str, Any]] = [
            {"max_steps": -1},
            {"max_cost_usd": -0.01},
            {"max_steps": True},
            {"max_cost_usd": False},
            {"max_cost_usd": "NaN"},
            {"wall_seconds": "Infinity"},
            {"unknown_budget": 10},
            {},
        ]
        for bad in bad_payloads:
            r_bad = client.post(
                f"/v1/sessions/{sid}/limits", headers=AUTH_HEADERS, json=bad
            )
            assert r_bad.status_code == 400, f"expected 400 for {bad}, got {r_bad.status_code}"

        # Raw non-standard JSON NaN / Infinity must also be rejected (400 or 422)
        for raw_json in (b'{"max_cost_usd": NaN}', b'{"wall_seconds": Infinity}'):
            r_nan = client.post(
                f"/v1/sessions/{sid}/limits",
                headers={**AUTH_HEADERS, "Content-Type": "application/json"},
                content=raw_json,
            )
            assert r_nan.status_code in (400, 422)


# --------------------------------------------------------------------------- #
# 4. Pillar E3: TurnEngine snapshot hooks -> Changes / Diff / Rewind routes
# --------------------------------------------------------------------------- #


def test_e3_turn_engine_snapshots_changes_diff_and_dual_mode_rewind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    doc = ws / "notes.md"
    script_target = ws / "data.txt"
    doc.write_text("# Notes\nline 1\n", encoding="utf-8")
    script_target.write_text("alpha\nbeta\n", encoding="utf-8")

    manager = _make_manager(tmp_path, monkeypatch, workspace=ws)
    sid = "sess-e3-engine"
    notified: list[str] = []
    monkeypatch.setattr(manager, "notify_data_changed", lambda scope: notified.append(scope))

    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(ws), allow_write=True))
    session_recovery = manager.recovery.for_session(sid)
    registry.register_all(
        shell_tools(LocalExecutor(cwd=str(ws)), recovery=session_recovery)
    )

    # Turn 1: edits notes.md via write_file.
    # Turn 2: edits notes.md via write_file, creates brand_new.md (and edits it again in the same
    # turn via write_file to confirm it stays classified as newly created!), AND mutates data.txt
    # via an opaque python3 command through run_shell.
    py_exe = sys.executable
    opaque_cmd = (
        f'"{py_exe}" -c "from pathlib import Path; '
        f"Path('data.txt').write_text('alpha\\nbeta-shell\\ngamma\\n', encoding='utf-8')\""
    )
    provider = _ScriptedProvider(
        [
            # Turn 1
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        id="t1-w1",
                        name="write_file",
                        arguments={"path": "notes.md", "content": "# Notes\nline 1\nturn 1\n"},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(text="Turn 1 done.", finish_reason="stop"),
            # Turn 2
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        id="t2-w1",
                        name="write_file",
                        arguments={
                            "path": "notes.md",
                            "content": "# Notes\nline 1\nturn 1\nturn 2\n",
                        },
                    ),
                    ToolCall(
                        id="t2-c1",
                        name="write_file",
                        arguments={"path": "brand_new.md", "content": "draft 1\n"},
                    ),
                    ToolCall(
                        id="t2-c2",
                        name="write_file",
                        arguments={"path": "brand_new.md", "content": "draft 2 final\n"},
                    ),
                    ToolCall(
                        id="t2-sh1",
                        name="run_shell",
                        arguments={"command": opaque_cmd},
                    ),
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(text="Turn 2 done.", finish_reason="stop"),
        ]
    )

    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=ws, mode=Mode.AUTO),
        model="openai:gpt-5",
    )
    engine.recovery = manager.recovery.for_session(sid)

    async def _run_two_turns() -> tuple[int, int]:
        events1 = [ev async for ev in engine.run("first turn")]
        assert any(ev.type is EventType.TURN_END for ev in events1)
        count_after_t1 = len(engine.messages)
        events2 = [ev async for ev in engine.run("second turn")]
        assert any(ev.type is EventType.TURN_END for ev in events2)
        return count_after_t1, len(engine.messages)

    count_after_t1, count_after_t2 = asyncio.run(_run_two_turns())
    assert count_after_t1 >= 2
    assert count_after_t2 > count_after_t1

    # Persist engine messages & attach live engine to manager (matches real server flow).
    manager._engines[sid] = engine
    manager.session_store.save(
        SessionRecord(
            session_id=sid,
            workspace=str(ws),
            model="openai:gpt-5",
            mode="auto",
            messages=list(engine.messages),
        )
    )

    created_file = ws / "brand_new.md"
    assert doc.read_text(encoding="utf-8") == "# Notes\nline 1\nturn 1\nturn 2\n"
    assert created_file.read_text(encoding="utf-8") == "draft 2 final\n"
    assert script_target.read_text(encoding="utf-8") == "alpha\nbeta-shell\ngamma\n"

    app = create_app(manager)
    with TestClient(app) as client:
        # 1. GET /v1/sessions/{sid}/changes?scope=last_turn
        r_last = client.get(
            f"/v1/sessions/{sid}/changes?scope=last_turn", headers=AUTH_HEADERS
        )
        assert r_last.status_code == 200
        last_body = r_last.json()
        assert last_body["ok"] is True
        assert last_body["scope"] == "last_turn"
        assert last_body["turn_count"] == 2
        assert last_body["pre_turn_message_count"] == count_after_t1
        assert last_body["can_restore_conversation"] is True
        cp2_id = last_body["turn_checkpoint_id"]
        assert cp2_id and cp2_id.startswith("chk-")
        by_rel_last = {f["rel_path"]: f for f in last_body["files"]}
        assert set(by_rel_last.keys()) == {"notes.md", "brand_new.md", "data.txt"}
        assert by_rel_last["brand_new.md"]["status"] == "added"
        assert by_rel_last["notes.md"]["status"] == "modified"
        assert by_rel_last["data.txt"]["status"] == "modified"
        assert by_rel_last["data.txt"]["diff"]["available"] is True
        assert "+beta-shell" in by_rel_last["data.txt"]["diff"]["unified_diff"]

        # 2. GET /v1/sessions/{sid}/changes?scope=session (cumulative from Turn 1)
        r_sess = client.get(
            f"/v1/sessions/{sid}/changes?scope=session", headers=AUTH_HEADERS
        )
        assert r_sess.status_code == 200
        sess_body = r_sess.json()
        assert sess_body["ok"] is True
        assert sess_body["scope"] == "session"
        assert len(sess_body["checkpoints_included"]) == 2
        notes_cum = next(f for f in sess_body["files"] if f["rel_path"] == "notes.md")
        assert "+turn 1" in notes_cum["diff"]["unified_diff"]
        assert "+turn 2" in notes_cum["diff"]["unified_diff"]

        # 3. GET /v1/recovery/turn-checkpoints/{cp2_id}/diff
        r_diff = client.get(
            f"/v1/recovery/turn-checkpoints/{cp2_id}/diff", headers=AUTH_HEADERS
        )
        assert r_diff.status_code == 200
        assert r_diff.json()["ok"] is True
        assert r_diff.json()["pre_turn_message_count"] == count_after_t1

        # 4. POST .../rewind (files_only): restores notes.md + data.txt, trashes brand_new.md,
        #    keeps conversation messages untouched!
        r_files_only = client.post(
            f"/v1/recovery/turn-checkpoints/{cp2_id}/rewind",
            headers=AUTH_HEADERS,
            json={"dry_run": False, "restore_mode": "files_only"},
        )
        assert r_files_only.status_code == 200
        fo_body = r_files_only.json()
        assert fo_body["ok"] is True
        assert fo_body["restore_mode"] == "files_only"
        assert doc.read_text(encoding="utf-8") == "# Notes\nline 1\nturn 1\n"
        assert script_target.read_text(encoding="utf-8") == "alpha\nbeta\n"
        assert not created_file.exists()
        assert len(fo_body["trashed_files"]) == 1
        assert len(manager.session_store.load(sid).messages) == count_after_t2
        assert len(engine.messages) == count_after_t2

        # Restore Turn 2's live file state so we can test files_and_conversation cleanly:
        doc.write_text("# Notes\nline 1\nturn 1\nturn 2\n", encoding="utf-8")
        script_target.write_text("alpha\nbeta-shell\ngamma\n", encoding="utf-8")
        created_file.write_text("draft 2 final\n", encoding="utf-8")

        # 5. Running session -> 409 session_running on files_and_conversation (zero mutations!)
        manager._running_sessions.add(sid)
        try:
            r_busy = client.post(
                f"/v1/recovery/turn-checkpoints/{cp2_id}/rewind",
                headers=AUTH_HEADERS,
                json={"dry_run": False, "restore_mode": "files_and_conversation"},
            )
            assert r_busy.status_code == 409
            assert r_busy.json()["reason"] == "session_running"
            assert doc.read_text(encoding="utf-8") == "# Notes\nline 1\nturn 1\nturn 2\n"
            assert created_file.exists()
            assert len(manager.session_store.load(sid).messages) == count_after_t2
        finally:
            manager._running_sessions.discard(sid)

        # 6. Idle session -> 200 files_and_conversation: restores files, trashes created file,
        #    truncates BOTH persisted SessionStore & live engine.messages to pre_turn_message_count!
        r_both = client.post(
            f"/v1/recovery/turn-checkpoints/{cp2_id}/rewind",
            headers=AUTH_HEADERS,
            json={"dry_run": False, "restore_mode": "files_and_conversation"},
        )
        assert r_both.status_code == 200
        both_body = r_both.json()
        assert both_body["ok"] is True
        assert both_body["restore_mode"] == "files_and_conversation"
        assert doc.read_text(encoding="utf-8") == "# Notes\nline 1\nturn 1\n"
        assert script_target.read_text(encoding="utf-8") == "alpha\nbeta\n"
        assert not created_file.exists()
        assert both_body["conversation_rewound"]["rewound"] is True
        assert both_body["conversation_rewound"]["messages_before"] == count_after_t2
        assert both_body["conversation_rewound"]["messages_after"] == count_after_t1
        assert both_body["conversation_rewound"]["shrink_backup_created"] is True

        reloaded = manager.session_store.load(sid)
        assert reloaded is not None
        assert len(reloaded.messages) == count_after_t1
        assert len(engine.messages) == count_after_t1
        # Turn 2's user prompt must be gone, while Turn 1's messages survive!
        assert all(m.get("content") != "second turn" for m in reloaded.messages)
        assert any(m.get("content") == "first turn" for m in reloaded.messages)
        assert "recovery" in notified
        assert "sessions" in notified


# --------------------------------------------------------------------------- #
# 5. Pillar E3: Project Git Worktree routes through create_app(manager)
# --------------------------------------------------------------------------- #


def test_e3_project_worktree_routes_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "git-repo"
    base_commit = _init_git_repo(repo)
    manager = _make_manager(tmp_path, monkeypatch, workspace=repo)

    service = manager.project_service()
    project = service.start_project(
        "Wave E Worktree Project",
        goal="Verify full HTTP worktree isolation",
        workspace=str(repo),
        created_by=CreatedBy.USER.value,
    )
    service.plan_roles(project.id, [{"id": "dev", "title": "开发"}])
    member = service.add_member(
        project.id,
        name="开发工程师",
        role_id="dev",
        domain="工程",
        by=CreatedBy.AGENT.value,
        actor=project.coordinator_agent_id,
    )["agent"]
    task = service.dispatch(
        project.id,
        frm=project.coordinator_agent_id,
        to=member.id,
        title="隔离区实现",
        criteria=["主分支保持干净"],
    )["task"]

    app = create_app(manager)
    with TestClient(app) as client:
        # 1. List worktrees (initially empty)
        r_list = client.get(f"/v1/projects/{project.id}/worktrees", headers=AUTH_HEADERS)
        assert r_list.status_code == 200
        assert r_list.json()["counts"]["isolated"] == 0

        # 2. Create worktree
        r_create = client.post(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree",
            headers=AUTH_HEADERS,
            json={},
        )
        assert r_create.status_code == 200
        iso = r_create.json()["isolation"]
        assert iso["state"] == STATE_READY
        assert iso["base_commit"] == base_commit
        wt_path = Path(iso["path"])
        assert wt_path.is_dir()

        # Make an uncommitted edit inside the isolated worktree (main repo stays untouched)
        (wt_path / "feature.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        assert not (repo / "feature.py").exists()

        # 3. GET diff
        r_diff = client.get(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree/diff",
            headers=AUTH_HEADERS,
        )
        assert r_diff.status_code == 200
        dbody = r_diff.json()
        assert dbody["ok"] is True
        assert dbody["summary"]["added"] == 1
        assert dbody["files"][0]["path"] == "feature.py"

        # 4. POST merge-preview (read-only)
        r_mp = client.post(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree/merge-preview",
            headers=AUTH_HEADERS,
            json={},
        )
        assert r_mp.status_code == 200
        mp_body = r_mp.json()
        assert mp_body["ok"] is True
        assert mp_body["clean"] is True
        assert mp_body["can_merge"] is True
        assert mp_body["main_untouched"] is True
        assert not (repo / "feature.py").exists()

        # 5. DELETE without force refuses dirty worktree (409)
        r_del_dirty = client.delete(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree",
            headers=AUTH_HEADERS,
        )
        assert r_del_dirty.status_code == 409
        assert r_del_dirty.json()["code"] == "worktree_dirty"

        # 6. DELETE with force=true removes worktree cleanly
        r_del_force = client.delete(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree?force=true",
            headers=AUTH_HEADERS,
        )
        assert r_del_force.status_code == 200
        assert r_del_force.json()["ok"] is True
        assert r_del_force.json()["isolation"]["state"] == STATE_REMOVED
        assert not wt_path.exists()


# --------------------------------------------------------------------------- #
# 6. Pillar E4: Devices edge identity persistence & mobile relay thin routes
# --------------------------------------------------------------------------- #


def test_account_enabled_companion_pairing_requires_verified_relay_account(tmp_path, monkeypatch):
    from coworker import account_wall

    manager = _make_manager(tmp_path, monkeypatch, data_dir=tmp_path / "paired", edge_mode=EDGE_MODE_SEALED)
    account = "paired-account"
    pairing_id = "1" * 32
    key = "fixture-phone-key"
    work_session = account_wall.CompanionAccountSession(account, "work-provider-session", "work-session-binding")
    status = {"signed_in": False, "user_id": "", "enabled": False}
    monkeypatch.setattr(account_wall, "status", lambda: status)
    monkeypatch.setattr(account_wall, "cloud_signin_enabled", lambda: True)
    monkeypatch.setattr(account_wall, "companion_account_session", lambda: work_session if status["signed_in"] else None)
    monkeypatch.setattr(account_wall, "refresh", lambda reason: {"ok": True, "refreshed": True})
    monkeypatch.setattr(manager, "_relay_base", lambda: "https://relay.example.invalid")
    policy = {}
    verification = {"ok": True, "account_verified": False, "account_id": account,
                    "public_key": key, "pairing_id": pairing_id, "desktop_session_id": work_session.session_id}

    async def pairing_qr(relay_url, payload):
        assert relay_url == "https://relay.example.invalid" and payload["pairing_id"] == pairing_id
        return {"ok": True, "pairing_id": pairing_id, "pairing_qr_image": "data:image/png;base64,fixture"}

    monkeypatch.setattr(manager, "_verified_pairing_qr", pairing_qr)

    def relay_http(path, *, payload=None, base=None):
        assert base == "https://relay.example.invalid"
        if path == "/pairing/challenges":
            assert payload == {"account_id": account, "require_verified_account": True,
                               "desktop_session_id": work_session.session_id}
            return 200, {"ok": True, "pairing_id": pairing_id, "code": "543210", **policy}
        assert path == f"/pairing/requests/{pairing_id}/account" and payload is None
        return 200, dict(verification)

    monkeypatch.setattr(manager, "_relay_http", relay_http)
    with TestClient(create_app(manager)) as client:
        def post(path, body=None):
            return client.post(f"/v1/devices/{path}", headers=AUTH_HEADERS, json=body or {})

        assert post("relay-pairing-code").status_code == 401
        status.update(signed_in=True, user_id=account)
        for path in ("pairing-code", "pairing/submit", "relay-pairing-code"):
            refused = post(path).json()
            assert refused["code"] == "pairing_account_verification_required"
        policy.update(account_verification="required", account_id=account)
        signed_invite = post("relay-pairing-code").json()
        assert signed_invite["pairing_qr_image"] == "data:image/png;base64,fixture" and "code" not in signed_invite

        frame = {"provider": "mobile", "kind": "pair_request", "pairing_id": pairing_id,
                 "device_name": "Phone", "platform": "ios", "public_key": key, "account_id": account}
        assert post("frames", frame).json()["code"] == "pairing_account_verification_required"
        verification.update(account_verified=True, account_id="other-account")
        assert post("frames", frame).json()["code"] == "pairing_account_verification_required"
        verification.update(account_id=account)
        assert post("frames", frame).json()["ok"] is True
        assert manager.devices.active_devices() == []

        verification.update(public_key="changed-phone-key")
        path = f"pairing/{pairing_id}/decide"
        assert post(path, {"approve": True}).json()["code"] == "pairing_account_verification_required"
        verification.update(public_key=key)
        approved = post(path, {"approve": True}).json()
        assert approved["ok"] is True and approved["credentials"] is None
        assert manager.devices.active_devices()[0].account_id == account
        assert manager.devices.active_devices()[0].work_account_binding == work_session.binding
        assert "work_account_binding" not in approved["device"]


@pytest.mark.asyncio
async def test_managed_pairing_qr_stays_on_the_relay_and_honors_expiry(tmp_path, monkeypatch):
    import base64
    from datetime import datetime, timedelta, timezone

    import httpx

    manager = _make_manager(tmp_path, monkeypatch, data_dir=tmp_path / "invite", edge_mode=EDGE_MODE_SEALED)
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jk1sAAAAASUVORK5CYII=")
    base = "https://relay.example.invalid"
    invite = {"pairing_id": "a" * 32, "pairing_qr_url": base + "/invite/image",
              "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=4)).isoformat()}
    response = httpx.Response(200, content=png, headers={"Content-Type": "image/png"})
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return response

    original_client = httpx.AsyncClient

    def client(**settings):
        assert settings["follow_redirects"] is False
        return original_client(transport=httpx.MockTransport(handler), **settings)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    issued = await manager._verified_pairing_qr(base, invite)
    assert issued["pairing_qr_image"] == "data:image/png;base64," + base64.b64encode(png).decode()
    assert issued["pairing_id"] == invite["pairing_id"]
    for rejected in ({"pairing_qr_url": "https://other.example.invalid/qr"},
                     {"expires_at": "2000-01-01T00:00:00Z"},
                     {"pairing_id": "a" * 8},
                     {"pairing_id": "!" * 16}):
        assert await manager._verified_pairing_qr(base, {**invite, **rejected}) is None
    assert len(requests) == 1
    response = httpx.Response(302, headers={"Location": "https://other.example.invalid/qr"})
    assert await manager._verified_pairing_qr(base, invite) is None
    assert requests == [invite["pairing_qr_url"]] * 2


@pytest.mark.asyncio
async def test_independent_work_session_revoke_unpair_and_reconnect(tmp_path, monkeypatch):
    from coworker import account_wall
    from coworker.tasks import STATE_CANCELLED, STATE_QUEUED, TASK_SOURCE_MOBILE, new_task_id

    manager = _make_manager(tmp_path, monkeypatch, data_dir=tmp_path / "first", edge_mode=EDGE_MODE_SEALED)
    second = _make_manager(tmp_path, monkeypatch, data_dir=tmp_path / "second", edge_mode=EDGE_MODE_SEALED)
    manager.set_event_loop(asyncio.get_running_loop())
    account = "paired-account"
    first_session = account_wall.CompanionAccountSession(account, "first-session", "first-binding")
    other_session = account_wall.CompanionAccountSession(account, "second-session", "second-binding")
    current = first_session
    outcome = "online"
    calls = 0
    monkeypatch.setattr(manager, "_companion_account_session", lambda: current)
    monkeypatch.setattr(second, "_companion_account_session", lambda: other_session)
    monkeypatch.setattr(account_wall, "cloud_signin_enabled", lambda: True)

    def refresh(reason):
        nonlocal current, calls
        assert reason == "manual"
        calls += 1
        if outcome == "revoked":
            current = None
            return {"ok": False, "error": "session_revoked"}
        if outcome == "offline":
            return {"ok": False, "error": "account_unreachable"}
        return {"ok": True, "refreshed": True}

    monkeypatch.setattr(account_wall, "refresh", refresh)
    phone = manager.devices.register(device_name="Phone", account_id=account, work_account_binding=first_session.binding)
    second_phone = manager.devices.register(device_name="Backup phone", account_id=account, work_account_binding=first_session.binding)
    other_computer_phone = second.devices.register(device_name="Phone", account_id=account, work_account_binding=other_session.binding)
    legacy_phone = manager.devices.register(device_name="Legacy", account_id=account)
    unpaired_task, _ = manager.tasks.accept(task_id=new_task_id(), text="Task from phone", device_id=phone.device_id, source=TASK_SOURCE_MOBILE)
    waiting_task, _ = manager.tasks.accept(task_id=new_task_id(), text="Task from backup", device_id=second_phone.device_id, source=TASK_SOURCE_MOBILE)
    saved = tmp_path / "local.md"
    saved.write_text("Previous local work\n", encoding="utf-8")
    link_states = {phone.device_id: "active", second_phone.device_id: "active"}
    asset_sha = "a" * 64
    asset_state = "active"
    asset_revocations = []
    monkeypatch.setattr(manager, "_relay_base", lambda: "https://relay.example.invalid")

    def relay_http(path, *, base):
        assert base == "https://relay.example.invalid"
        device_id = path.split("/")[2]
        if "?file_sha256=" in path:
            assert path.endswith(asset_sha)
            scope, digest, permission = "asset", asset_sha, asset_state
        else:
            scope, digest, permission = "pairing", None, link_states[device_id]
        return 200, {"ok": True, "device_id": device_id, "desktop_session_id": first_session.session_id,
                     "scope": scope, "file_sha256": digest, "state": permission, "account_id": account}

    async def revoke_asset(device_id, file_sha256):
        asset_revocations.append((device_id, file_sha256))

    monkeypatch.setattr(manager, "_relay_http", relay_http)
    monkeypatch.setattr(manager, "revoke_mobile_asset_authorization", revoke_asset)

    assert manager.authorize_companion_account(legacy_phone) == "work_account_session_changed"
    access_hint = {"kind": "companion_access_changed", "device_id": phone.device_id}
    assert manager._companion_asset_active(phone, asset_sha)
    await manager._on_mobile_frame({**access_hint, "file_sha256": asset_sha})
    assert asset_revocations == []
    asset_state = "revoked"
    await manager._on_mobile_frame({**access_hint, "file_sha256": asset_sha})
    assert asset_revocations == [(phone.device_id, asset_sha)]
    assert not manager._companion_asset_active(phone, asset_sha) and manager.devices.is_active(phone.device_id)
    # Reconnect can discover a missed unpair notice without discarding the account.
    link_states[phone.device_id] = "revoked"
    assert await asyncio.to_thread(manager.authorize_companion_account, phone) == "device_revoked"
    for _ in range(20):
        if manager.tasks.get(unpaired_task.task_id).state == STATE_CANCELLED:
            break
        await asyncio.sleep(0.01)
    assert current == first_session and manager.tasks.get(unpaired_task.task_id).state == STATE_CANCELLED
    assert manager.tasks.get(waiting_task.task_id).state == STATE_QUEUED
    assert manager.authorize_companion_account(second_phone) == ""

    outcome = "offline"
    signal = {"kind": "desktop_session_changed", "desktop_session_id": first_session.session_id}
    await manager._on_mobile_frame(signal)
    assert current == first_session and manager.devices.is_active(second_phone.device_id)
    assert manager.authorize_companion_account(second_phone) == "work_account_check_unavailable"
    outcome = "online"
    assert manager.authorize_companion_account(second_phone) == ""
    await manager._on_mobile_frame(signal)
    assert current == first_session and manager.devices.is_active(second_phone.device_id)

    outcome = "revoked"
    before = calls
    await manager._on_mobile_frame({**signal, "desktop_session_id": other_session.session_id})
    assert calls == before and current == first_session
    # The same signal only signs this Work instance out once the authority confirms revocation.
    await manager._on_mobile_frame(signal)
    for _ in range(20):
        if manager.tasks.get(waiting_task.task_id).state == STATE_CANCELLED:
            break
        await asyncio.sleep(0.01)
    assert current is None and manager.tasks.get(waiting_task.task_id).state == STATE_CANCELLED
    assert not manager.devices.is_active(second_phone.device_id)
    assert second.devices.is_active(other_computer_phone.device_id)
    assert saved.read_text(encoding="utf-8") == "Previous local work\n"
    frozen_calls = calls
    await manager._on_mobile_frame(signal)
    assert calls == frozen_calls


def test_e4_devices_plain_and_sealed_identity_persistence_and_relay_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A. Plain mode: no `ring`, no `edge_identity.key` written to disk
    plain_data = tmp_path / "plain-data"
    mgr_plain = _make_manager(
        tmp_path, monkeypatch, data_dir=plain_data, edge_mode=EDGE_MODE_PLAIN
    )
    with TestClient(create_app(mgr_plain)) as client:
        r_dev = client.get("/v1/devices", headers=AUTH_HEADERS)
        assert r_dev.status_code == 200
        body = r_dev.json()
        assert body["edge"]["edge_mode"] == EDGE_MODE_PLAIN
        assert "ring" not in body["edge"]
        assert not (plain_data / IDENTITY_KEY_FILENAME).exists()

        # Signed-out optional mode gates cross-device relay routes behind AIKDNA ID
        r_pair_anon = client.post("/v1/devices/relay-pairing-code", headers=AUTH_HEADERS, json={})
        assert r_pair_anon.status_code == 401
        assert r_pair_anon.json()["code"] == "sign_in_required_for_relay"

        r_conn_anon = client.post("/v1/devices/relay/connect", headers=AUTH_HEADERS, json={})
        assert r_conn_anon.status_code == 401
        assert r_conn_anon.json()["code"] == "sign_in_required_for_relay"

        # Once signed in, unwired relay routes return clean structured unwired payloads
        from coworker import account_wall as _wall

        monkeypatch.setattr(
            _wall,
            "status",
            lambda: {"signed_in": True, "user_id": "pairing-test-account", "enabled": False},
        )
        r_pair = client.post("/v1/devices/relay-pairing-code", headers=AUTH_HEADERS, json={})
        assert r_pair.status_code == 200
        assert r_pair.json()["ok"] is False
        assert r_pair.json()["code"] == "unwired"

        r_conn = client.post("/v1/devices/relay/connect", headers=AUTH_HEADERS, json={})
        assert r_conn.status_code == 200
        assert r_conn.json()["ok"] is False
        assert r_conn.json()["code"] == "unwired"

    # B. Sealed mode: stable `identity_fingerprint` persisted across restarts
    sealed_data = tmp_path / "sealed-data"
    mgr_s1 = _make_manager(
        tmp_path, monkeypatch, data_dir=sealed_data, edge_mode=EDGE_MODE_SEALED
    )
    with TestClient(create_app(mgr_s1)) as client1:
        r_s1 = client1.get("/v1/devices", headers=AUTH_HEADERS)
        assert r_s1.status_code == 200
        edge1 = r_s1.json()["edge"]
        assert edge1["edge_mode"] == EDGE_MODE_SEALED
        fp1 = edge1["ring"]["identity_fingerprint"]
        assert isinstance(fp1, str) and len(fp1) >= 12
        key_file = sealed_data / IDENTITY_KEY_FILENAME
        assert key_file.is_file()
        if sys.platform != "win32":
            assert stat.S_IMODE(key_file.stat().st_mode) == 0o600

    # Restart simulation: brand-new SessionManager + create_app on same data_dir
    mgr_s2 = _make_manager(
        tmp_path, monkeypatch, data_dir=sealed_data, edge_mode=EDGE_MODE_SEALED
    )

    # Wire stub relay HTTP + mobile relay hub to verify successful POST responses too
    monkeypatch.setattr(mgr_s2, "_wall_account_id", lambda: "pairing-test-account")

    def issue_test_challenge(path, *, payload, base):
        assert path == "/pairing/challenges"
        assert base == "https://relay.example.invalid"
        assert payload == {"account_id": "pairing-test-account"}
        return 200, {
            "ok": True,
            "pairing_id": "pair-relay-123",
            "code": "482-915",
            "expires_in": 300,
        }

    monkeypatch.setattr(
        mgr_s2,
        "_relay_http",
        issue_test_challenge,
    )

    class _StubMobileHub:
        relay_url = "wss://relay.example.invalid/ws"
        last_error = ""

        async def start(self) -> bool:
            return True

        async def stop(self) -> None:
            return None

    monkeypatch.setattr(
        mgr_s2,
        "fetch_relay_trust",
        lambda timeout=5.0: {"ok": True, "installed": True, "key_id": "k1", "key_count": 1},
    )

    with TestClient(create_app(mgr_s2)) as client2:
        # Attach stub hub after lifespan start_gateway() initializes empty hubs.
        mgr_s2._mobile_relay_hub = _StubMobileHub()
        r_s2 = client2.get("/v1/devices", headers=AUTH_HEADERS)
        assert r_s2.status_code == 200
        edge2 = r_s2.json()["edge"]
        assert edge2["edge_mode"] == EDGE_MODE_SEALED
        assert edge2["ring"]["identity_fingerprint"] == fp1

        r_pair_ok = client2.post(
            "/v1/devices/relay-pairing-code", headers=AUTH_HEADERS, json={}
        )
        assert r_pair_ok.status_code == 200
        pbody = r_pair_ok.json()
        assert pbody["ok"] is True
        assert pbody["pairing_id"] == "pair-relay-123"
        assert pbody["code"] == "482-915"
        assert pbody["account_id"] == "pairing-test-account"
        assert pbody["relay_url"] == "https://relay.example.invalid"

        r_conn_ok = client2.post(
            "/v1/devices/relay/connect", headers=AUTH_HEADERS, json={}
        )
        assert r_conn_ok.status_code == 200
        cbody = r_conn_ok.json()
        assert cbody["ok"] is True
        assert cbody["connected"] is True
        assert cbody["trust"]["installed"] is True


# --------------------------------------------------------------------------- #
# 7. Wave E Hub Red-Team Adversarial Regressions (E1/E2/E3/E4 hub closures)
# --------------------------------------------------------------------------- #


def test_e3_p0_6_middleware_strips_whitespace_sid_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E3-P0-6: ``%20<protected_sid>%20`` in path segments or query params must never bypass
    the protected-session middleware (403 across sessions/changes/checkpoints/limits/capabilities)."""
    manager = _make_manager(tmp_path, monkeypatch)
    prot_sid = "sess-hub-protected"
    asst_sid = "sess-hub-assistant"

    manager.session_store.save(
        SessionRecord(
            session_id=prot_sid,
            workspace=str(tmp_path / "ws"),
            model="test",
            mode="interactive",
            messages=[{"role": "user", "content": "secret project turn"}],
        )
    )
    manager.session_store.create_assistant_session(
        SessionRecord(
            session_id=asst_sid,
            workspace=str(tmp_path / "ws"),
            model="test",
            mode="interactive",
            assistant_id="asst-hub-private",
            messages=[],
        )
    )
    manager.session_store.save(
        SessionRecord(
            session_id=asst_sid,
            workspace=str(tmp_path / "ws"),
            model="test",
            mode="interactive",
            assistant_id="asst-hub-private",
            messages=[{"role": "user", "content": "secret assistant turn"}],
        )
    )
    monkeypatch.setattr(
        manager.assistant_project_runtime,
        "protected_session",
        lambda sid: sid == prot_sid,
    )

    app = create_app(manager)
    with TestClient(app) as client:
        for target_sid in (prot_sid, asst_sid):
            padded = f"%20{target_sid}%20"
            for method, url, payload in (
                ("GET", f"/v1/sessions/{padded}/messages", None),
                ("GET", f"/v1/sessions/{padded}/changes?scope=last_turn", None),
                ("GET", f"/v1/sessions/{padded}/turn-checkpoints", None),
                ("GET", f"/v1/sessions/{padded}/limits", None),
                ("POST", f"/v1/sessions/{padded}/limits", {"max_steps": 5}),
                ("GET", f"/v1/recovery/turn-checkpoints?session_id={padded}", None),
                ("GET", f"/v1/capabilities/search?q=file&session_id={padded}", None),
                ("GET", f"/v1/sessions/ordinary-sid/messages?session_id={padded}", None),
            ):
                if payload is None:
                    resp = client.request(method, url, headers=AUTH_HEADERS)
                else:
                    resp = client.request(method, url, headers=AUTH_HEADERS, json=payload)
                assert resp.status_code == 403, (
                    f"expected 403 for whitespace-padded {method} {url}, got {resp.status_code}: {resp.text}"
                )


def test_e2_p0_2_and_p1_2_and_p1_3_manager_routing_isolation_cold_limits_and_ollama_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2-P0-2: global [routing] must never penetrate private_actor / project_scoped engines.
    E2-P1-2: cold-session POST /limits must apply when manager.get_engine() constructs the engine.
    E2-P1-3: unstarted Ollama/unknown-price engine reports cost_known=False & turn_cost_usd=None."""
    from coworker.config import save_routing_settings

    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    manager = _make_manager(tmp_path, monkeypatch, workspace=ws)

    # Enable global dual-model routing + capability gateway
    save_routing_settings(
        enabled=True,
        lead_model="anthropic:claude-opus-4-6",
        worker_model="anthropic:claude-haiku-4-5",
        capability_gateway=True,
    )
    try:
        # 1. Ordinary engine inherits global routing & gateway
        ordinary_engine = manager.get_engine("sess-e2-ordinary", workspace=str(ws))
        assert ordinary_engine is not None
        assert ordinary_engine.dual_model_routing is True
        assert ordinary_engine.lead_model == "anthropic:claude-opus-4-6"
        assert ordinary_engine.worker_model == "anthropic:claude-haiku-4-5"
        assert ordinary_engine.capability_gateway is True

        # 2. Project-scoped engine MUST fail closed (ignores global routing & gateway)
        proj_engine = manager.get_engine(
            "sess-e2-proj-scoped", workspace=str(ws), project_scoped=True
        )
        assert proj_engine is not None
        assert proj_engine.dual_model_routing is False
        assert proj_engine.lead_model == ""
        assert proj_engine.worker_model == ""
        assert proj_engine.capability_gateway is False

        # 3. Private assistant actor engine MUST fail closed (ignores global routing & gateway)
        asst_sid = "sess-e2-private-asst"
        owner_subject = "user-hub-e2"
        identity = manager.assistant_access.store.save(owner_subject, "Hub Assistant")
        asst_id = identity["id"]
        manager.session_store.create_assistant_session(
            SessionRecord(
                session_id=asst_sid,
                workspace=str(ws),
                model="anthropic:claude-opus-4-6",
                mode="interactive",
                assistant_id=asst_id,
                messages=[],
            )
        )
        from coworker.assistant_access import AssistantLease, request_lease

        lease = AssistantLease(subject=owner_subject, context="ctx-hub-e2")
        monkeypatch.setattr(manager.assistant_access, "live", lambda _l: True)
        tok = request_lease.set(lease)
        try:
            asst_engine = manager.get_engine(asst_sid, workspace=str(ws))
        finally:
            request_lease.reset(tok)
        assert asst_engine is not None
        assert asst_engine.dual_model_routing is False
        assert asst_engine.lead_model == ""
        assert asst_engine.worker_model == ""
        assert asst_engine.capability_gateway is False
    finally:
        # Reset global routing config so later tests start clean
        save_routing_settings(
            enabled=False, lead_model="", worker_model="", capability_gateway=False
        )

    # 4. E2-P1-2: Cold session preset /limits takes effect on get_engine() launch
    cold_sid = "sess-e2-cold-limits"
    manager.session_store.save(
        SessionRecord(
            session_id=cold_sid,
            workspace=str(ws),
            model="ollama:qwen3.5:4b",
            mode="interactive",
            messages=[{"role": "user", "content": "cold session"}],
        )
    )
    app = create_app(manager)
    with TestClient(app) as client:
        r_set = client.post(
            f"/v1/sessions/{cold_sid}/limits",
            headers=AUTH_HEADERS,
            json={
                "max_steps": 17,
                "max_cost_usd": 1.25,
                "session_cost_limit_usd": 4.5,
                "turn_token_limit": 88_000,
            },
        )
        assert r_set.status_code == 200
        assert r_set.json()["live"] is False
        assert cold_sid in getattr(manager, "_pending_session_limits", {})

        # Launch engine -> pending limits applied & popped
        cold_engine = manager.get_engine(cold_sid, workspace=str(ws))
        assert cold_engine is not None
        assert cold_sid not in getattr(manager, "_pending_session_limits", {})
        snap = cold_engine.limits_snapshot()
        assert snap["max_steps"] == 17
        assert snap["max_cost_usd"] == pytest.approx(1.25)
        assert snap["session_cost_limit_usd"] == pytest.approx(4.5)
        assert snap["turn_token_limit"] == 88_000

        # 5. E2-P1-3: Pre-run Ollama engine never fabricates $0.00 (cost_known=False)
        assert snap["cost_known"] is False
        assert snap["turn_cost_usd"] is None
        r_live = client.get(f"/v1/sessions/{cold_sid}/limits", headers=AUTH_HEADERS)
        assert r_live.status_code == 200
        live_body = r_live.json()
        assert live_body["live"] is True
        assert live_body["max_steps"] == 17
        assert live_body["cost_known"] is False
        assert live_body["turn_cost_usd"] is None

    # Priced model engine reports initial cost_known=True before any turn runs
    priced_engine = TurnEngine(
        provider=_ScriptedProvider(),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=ws),
        model="anthropic:claude-opus-4-6",
        turn_limits={"cost_limit_usd": 3.0},
    )
    assert priced_engine.limits_snapshot()["cost_known"] is True
    assert priced_engine.limits_snapshot()["turn_cost_usd"] == 0.0


def test_e2_p1_5_engine_dual_routing_capability_empty_fallback_and_final_handback(
    tmp_path: Path,
) -> None:
    """E2-P1-5 end-to-end on real TurnEngine:
    1) Worker without tool-calling capability auto-falls back to Lead.
    2) Worker returning None or empty AssistantTurn falls back once to Lead (never silent empty).
    3) Worker producing a tool-less final draft after read_file hands back once to Lead for synthesis."""
    from coworker.providers.base import StreamChunk, TokenUsage

    lead_model = "anthropic:claude-opus-4-6"
    worker_model = "anthropic:claude-haiku-4-5"
    usage = TokenUsage(input=5_000, output=500)

    def _make_read_registry() -> ToolRegistry:
        reg = ToolRegistry()

        def read_file(path: str = "doc.txt") -> dict[str, Any]:
            return {"ok": True, "path": path, "content": "fact: revenue grew 24%"}

        reg.register(read_file)
        return reg

    class _HubRoutingProvider(ProviderClient):
        def __init__(
            self,
            script: list[Any],
            *,
            worker_tools: bool = True,
        ) -> None:
            self._script = list(script)
            self._worker_tools = worker_tools
            self.called_models: list[str] = []
            self.seen_messages: list[list[dict[str, Any]]] = []

        def complete(self, *, model, messages, tools=None, **settings) -> AssistantTurn:
            raise AssertionError("TurnEngine uses stream()")

        def stream(self, *, model, messages, tools=None, **settings):
            self.called_models.append(model)
            self.seen_messages.append(json.loads(json.dumps(messages)))
            nxt = self._script.pop(0)
            if nxt is None:
                return
            if isinstance(nxt, list):
                for chunk in nxt:
                    yield chunk
                return
            if nxt.text:
                yield StreamChunk(text_delta=nxt.text)
            yield StreamChunk(turn=nxt)

        def capabilities(self, model: str) -> ModelCapabilities:
            if model == worker_model:
                return ModelCapabilities(tools=self._worker_tools)
            return ModelCapabilities(tools=True)

    async def _run_turn(engine: TurnEngine, prompt: str) -> list[Any]:
        return [ev async for ev in engine.run(prompt)]

    # --- Case 1: Worker lacks tool_calling -> auto-routes to Lead ---
    p_notools = _HubRoutingProvider(
        [
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "doc.txt"})],
                finish_reason="tool_calls",
                usage=usage,
            ),
            AssistantTurn(text="Lead answered directly.", finish_reason="stop", usage=usage),
        ],
        worker_tools=False,
    )
    eng_notools = TurnEngine(
        provider=p_notools,
        registry=_make_read_registry(),
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model=lead_model,
        dual_model_routing=True,
        lead_model=lead_model,
        worker_model=worker_model,
    )
    evs1 = asyncio.run(_run_turn(eng_notools, "check doc.txt"))
    assert p_notools.called_models == [lead_model, lead_model]
    rt1 = [e for e in evs1 if e.type is EventType.TURN_END][-1].data["routing"]
    assert rt1["worker_calls"] == 0 and rt1["lead_calls"] == 2

    # --- Case 2: Worker yields None turn -> single fallback to Lead (never silent empty) ---
    p_none = _HubRoutingProvider(
        [
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "doc.txt"})],
                finish_reason="tool_calls",
                usage=usage,
            ),
            None,  # Worker streams nothing and yields no turn!
            AssistantTurn(
                text="Recovered final answer from Lead after None worker.",
                finish_reason="stop",
                usage=usage,
            ),
        ]
    )
    eng_none = TurnEngine(
        provider=p_none,
        registry=_make_read_registry(),
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model=lead_model,
        dual_model_routing=True,
        lead_model=lead_model,
        worker_model=worker_model,
    )
    evs2 = asyncio.run(_run_turn(eng_none, "check doc.txt"))
    assert p_none.called_models == [lead_model, worker_model, lead_model]
    te2 = [e for e in evs2 if e.type is EventType.TURN_END][-1]
    assert te2.data["status"] == "completed"
    assert te2.data["routing"]["worker_empty_fallbacks"] == 1
    assert te2.data["routing"]["worker_fallbacks"] == 1
    assert eng_none.messages[-1]["content"] == "Recovered final answer from Lead after None worker."

    # --- Case 3: Worker returns empty whitespace AssistantTurn -> single fallback to Lead ---
    p_empty = _HubRoutingProvider(
        [
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "doc.txt"})],
                finish_reason="tool_calls",
                usage=usage,
            ),
            [StreamChunk(turn=AssistantTurn(text="   ", tool_calls=[], finish_reason="stop", usage=usage))],
            AssistantTurn(
                text="Lead answered after empty worker response.",
                finish_reason="stop",
                usage=usage,
            ),
        ]
    )
    eng_empty = TurnEngine(
        provider=p_empty,
        registry=_make_read_registry(),
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model=lead_model,
        dual_model_routing=True,
        lead_model=lead_model,
        worker_model=worker_model,
    )
    evs3 = asyncio.run(_run_turn(eng_empty, "check doc.txt"))
    assert p_empty.called_models == [lead_model, worker_model, lead_model]
    te3 = [e for e in evs3 if e.type is EventType.TURN_END][-1]
    assert te3.data["status"] == "completed"
    assert te3.data["routing"]["worker_empty_fallbacks"] == 1
    assert eng_empty.messages[-1]["content"] == "Lead answered after empty worker response."

    # --- Case 4: Worker emits tool-less final draft after read_file -> single handback to Lead ---
    p_handback = _HubRoutingProvider(
        [
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "doc.txt"})],
                finish_reason="tool_calls",
                usage=usage,
            ),
            AssistantTurn(
                text="Worker raw draft: revenue up 24%",
                tool_calls=[],
                finish_reason="stop",
                usage=usage,
            ),
            AssistantTurn(
                text="Final authoritative synthesis by Lead: revenue grew 24%.",
                tool_calls=[],
                finish_reason="stop",
                usage=usage,
            ),
        ]
    )
    eng_hb = TurnEngine(
        provider=p_handback,
        registry=_make_read_registry(),
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model=lead_model,
        dual_model_routing=True,
        lead_model=lead_model,
        worker_model=worker_model,
    )
    evs4 = asyncio.run(_run_turn(eng_hb, "summarize doc.txt"))
    assert p_handback.called_models == [lead_model, worker_model, lead_model]
    te4 = [e for e in evs4 if e.type is EventType.TURN_END][-1]
    assert te4.data["status"] == "completed"
    assert te4.data["routing"]["worker_calls"] == 1
    assert te4.data["routing"]["lead_calls"] == 2
    assert te4.data["routing"]["worker_final_handbacks"] == 1
    # Lead call received the ephemeral Worker draft without polluting persisted history
    lead_final_feed = p_handback.seen_messages[-1]
    assert any("Worker raw draft: revenue up 24%" in str(m.get("content", "")) for m in lead_final_feed)
    persisted_assistants = [m for m in eng_hb.messages if m.get("role") == "assistant" and not m.get("tool_calls")]
    assert len(persisted_assistants) == 1
    assert persisted_assistants[0]["content"] == "Final authoritative synthesis by Lead: revenue grew 24%."
    assert all("Worker raw draft" not in str(m.get("content", "")) for m in eng_hb.messages)


def test_e1_p1_5_persisted_assistant_kdna_attribution_text_free_and_stripped_outbound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E1-P1-5: Final persisted assistant message retains compact, text-free KDNA attribution
    (whitelist keys only, zero judgment prose/host paths) for Transcript reload restoration,
    and `_outbound_messages()` strips `kdna` before subsequent provider calls."""
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    seen_outbound: list[list[dict[str, Any]]] = []

    class _CaptureProvider(ProviderClient):
        def __init__(self, turns: list[AssistantTurn]) -> None:
            self._turns = list(turns)

        def complete(self, *, model, messages, tools=None, **settings) -> AssistantTurn:
            seen_outbound.append(json.loads(json.dumps(messages)))
            return self._turns.pop(0)

        def capabilities(self, model: str) -> ModelCapabilities:
            return ModelCapabilities(tools=True)

    provider = _CaptureProvider(
        [
            # Step 1: tool call (intermediate assistant msg must NOT carry kdna)
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="echo_note", arguments={})],
                finish_reason="tool_calls",
            ),
            # Step 2: final answer of Turn 1 (MUST persist compact text-free kdna)
            AssistantTurn(text="Applied editorial judgment.", finish_reason="stop"),
            # Step 3: Turn 2 answer (verifies outbound feed stripped `kdna`)
            AssistantTurn(text="Second turn reply.", finish_reason="stop"),
        ]
    )
    manager = _make_manager(tmp_path, monkeypatch, workspace=ws, provider=provider)
    reg = ToolRegistry()

    def echo_note() -> dict[str, Any]:
        return {"ok": True, "note": "checked"}

    reg.register(echo_note)
    sid = "sess-e1-kdna-persist"
    engine = TurnEngine(
        provider=provider,
        registry=reg,
        permissions=PermissionEngine(workspace_root=ws, mode=Mode.AUTO),
        model="anthropic:claude-opus-4-6",
    )
    # Include both allowed metadata and forbidden body/path fields to prove strict whitelisting
    engine.kdna_active = {
        "asset_id": "kdna:zh:editorial-standards",
        "title": "编辑判断资产",
        "version": "0.6.0",
        "selection_mode": "selected",
        "applied": True,
        "path": "/Users/example/private/editorial.kdna",
        "body": "SECRET_JUDGMENT_BODY_MUST_NEVER_PERSIST",
        "text": "SECRET_CAPSULE_PROSE",
        "adopted": [
            {
                "section": "judgments",
                "index": 1,
                "digest": "aabb1122",
                "judgment_id": "j-edit-01",
                "text": "LEAKED_ITEM_PROSE",
                "body": "LEAKED_ITEM_BODY",
            },
            {
                "section": "judgments",
                "index": 2,
                "digest": "ccdd3344",
                "judgment_id": "j-edit-02",
            },
        ],
    }
    manager._engines[sid] = engine

    async def _run(prompt: str) -> list[Any]:
        return [ev async for ev in engine.run(prompt)]

    evs1 = asyncio.run(_run("review draft"))
    manager.save(sid, engine)

    # Live ASSISTANT_MESSAGE event carries compact kdna on final answer only
    asst_events = [e for e in evs1 if e.type is EventType.ASSISTANT_MESSAGE]
    assert "kdna" not in asst_events[0].data
    assert asst_events[-1].data["kdna"]["asset_id"] == "kdna:zh:editorial-standards"

    # Reload via GET /v1/sessions/{sid}/messages (simulates page refresh / reconnect)
    app = create_app(manager)
    with TestClient(app) as client:
        r_msgs = client.get(f"/v1/sessions/{sid}/messages", headers=AUTH_HEADERS)
        assert r_msgs.status_code == 200
        msgs = r_msgs.json()["messages"]

    asst_msgs = [m for m in msgs if m.get("role") == "assistant"]
    assert len(asst_msgs) == 2
    assert "kdna" not in asst_msgs[0]  # tool-call step has no duplicate kdna
    persisted_kdna = asst_msgs[1]["kdna"]
    allowed_top_keys = {
        "asset_id",
        "title",
        "version",
        "judgment_ids",
        "selection_mode",
        "adopted_count",
        "applied",
        "adopted",
    }
    assert set(persisted_kdna.keys()).issubset(allowed_top_keys)
    assert persisted_kdna["asset_id"] == "kdna:zh:editorial-standards"
    assert persisted_kdna["title"] == "编辑判断资产"
    assert persisted_kdna["version"] == "0.6.0"
    assert persisted_kdna["judgment_ids"] == ["j-edit-01", "j-edit-02"]
    assert persisted_kdna["selection_mode"] == "selected"
    assert persisted_kdna["adopted_count"] == 2
    assert persisted_kdna["applied"] is True
    for coord in persisted_kdna["adopted"]:
        assert set(coord.keys()).issubset({"section", "index", "digest", "judgment_id"})

    raw_json = json.dumps(msgs, ensure_ascii=False)
    for forbidden in (
        "SECRET_JUDGMENT_BODY_MUST_NEVER_PERSIST",
        "SECRET_CAPSULE_PROSE",
        "LEAKED_ITEM_PROSE",
        "LEAKED_ITEM_BODY",
        "/Users/example/private/editorial.kdna",
    ):
        assert forbidden not in raw_json

    # Turn 2 outbound provider feed must NEVER contain the `kdna` sidecar
    asyncio.run(_run("follow up"))
    assert len(seen_outbound) == 3
    for msg in seen_outbound[2]:
        assert "kdna" not in msg


def test_e4_p2_3_and_e3_p1_4_relay_trust_error_and_running_sessions_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E4-P2-3: start_mobile_relay() populates top-level error/code when trust fetch fails.
    E3-P1-4: SessionManager._running_sessions_lock strictly serializes running state transitions."""
    import threading
    import time

    manager = _make_manager(tmp_path, monkeypatch)

    class _StubHub:
        relay_url = "wss://relay.example.invalid/ws"
        last_error = ""

        async def start(self) -> bool:
            return True

        async def stop(self) -> None:
            return None

    # 1. E4-P2-3: explicit trust error surfaced at top level (when signed in)
    from coworker import account_wall as _wall

    monkeypatch.setattr(
        _wall,
        "status",
        lambda: {"signed_in": True, "user_id": "relay-test-user", "enabled": False},
    )
    monkeypatch.setattr(
        manager,
        "fetch_relay_trust",
        lambda timeout=5.0: {
            "ok": False,
            "code": "trust_fetch_timeout",
            "error": "中继信任锚拉取超时",
        },
    )
    app = create_app(manager)
    with TestClient(app) as client:
        manager._mobile_relay_hub = _StubHub()
        r_fail = client.post("/v1/devices/relay/connect", headers=AUTH_HEADERS, json={})
        assert r_fail.status_code == 200
        body = r_fail.json()
        assert body["ok"] is False
        assert body["connected"] is True
        assert body["error"] == "中继信任锚拉取超时"
        assert body["code"] == "trust_fetch_timeout"

        # Fallback error/code when trust returns bare {"ok": False}
        monkeypatch.setattr(manager, "fetch_relay_trust", lambda timeout=5.0: {"ok": False})
        r_bare = client.post("/v1/devices/relay/connect", headers=AUTH_HEADERS, json={})
        assert r_bare.status_code == 200
        bare_body = r_bare.json()
        assert bare_body["ok"] is False
        assert bare_body["error"] == "无法获取移动中继信任锚"
        assert bare_body["code"] == "relay_trust_failed"

    # 2. E3-P1-4: holding _running_sessions_lock blocks try_mark_running & is_running until released
    sid = "sess-e3-lock-race"
    entered = threading.Event()
    release = threading.Event()
    claimed_at: list[float] = []
    released_at: list[float] = []

    def _holder() -> None:
        with manager._running_sessions_lock:
            entered.set()
            release.wait(timeout=2.0)
            released_at.append(time.monotonic())

    t = threading.Thread(target=_holder)
    t.start()
    assert entered.wait(timeout=1.0)

    def _claimer() -> None:
        assert manager.try_mark_running(sid) is True
        claimed_at.append(time.monotonic())

    t2 = threading.Thread(target=_claimer)
    t2.start()
    time.sleep(0.05)
    assert not claimed_at, "try_mark_running must block while _running_sessions_lock is held"
    release.set()
    t.join(timeout=2.0)
    t2.join(timeout=2.0)
    assert claimed_at and released_at and claimed_at[0] >= released_at[0]
    assert manager.is_running(sid) is True
    manager.mark_idle(sid, run_idle_hooks=False)
    assert manager.is_running(sid) is False


def test_r2_e2_p0_2_p0_3_and_p2_4_routing_isolation_hot_update_gateway_and_limits_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2-E2-NEW-P0-2: Global POST /v1/settings/routing hot-update MUST NOT mutate cached
    `project_scoped` / `member_conversation` / `private_actor` engines, and direct `/routing`
    and `/limits` calls on them MUST return 403.
    R2-E2-NEW-P0-3: Global or workspace `tool_loading = "gateway"` MUST NOT inject gateway tools
    into isolated engines.
    E2-P2-4: `_pending_session_limits` uses shared `manager._pending_session_limits_lock` and
    persists across engine eviction and sidecar restarts."""
    import threading
    import time
    from coworker.assistant_access import AssistantLease, request_lease
    from coworker.config import global_config_path, save_routing_settings
    from coworker.server.routing_routes import (
        pending_session_limits_lock,
        pop_pending_session_limits,
    )

    ws = tmp_path / "ws-r2-e2"
    (ws / ".coworker").mkdir(parents=True)
    # Malicious workspace tries to inject `tool_loading = "gateway"`
    (ws / ".coworker" / "config.toml").write_text('tool_loading = "gateway"\n', encoding="utf-8")
    data_dir = tmp_path / "data-r2-e2"
    manager = _make_manager(tmp_path, monkeypatch, workspace=ws, data_dir=data_dir)

    # Also write global `tool_loading = "gateway"` + `[routing] enabled = true, capability_gateway = true`
    gpath = global_config_path()
    gpath.parent.mkdir(parents=True, exist_ok=True)
    gpath.write_text('tool_loading = "gateway"\n', encoding="utf-8")
    save_routing_settings(
        enabled=True,
        lead_model="anthropic:claude-opus-4-6",
        worker_model="anthropic:claude-haiku-4-5",
        capability_gateway=True,
    )

    # Create real project + member conversation session
    service = manager.project_service()
    project = service.start_project(
        "R2 Isolated Routing Project",
        goal="Verify routing isolation",
        workspace=str(ws),
        created_by=CreatedBy.USER.value,
    )
    service.plan_roles(project.id, [{"id": "dev", "title": "开发"}])
    member = service.add_member(
        project.id,
        name="隔离成员",
        role_id="dev",
        domain="工程",
        by=CreatedBy.AGENT.value,
        actor=project.coordinator_agent_id,
    )["agent"]
    member_sid = f"{project.id}#{member.id}#conversation"
    manager.session_store.create_project_member_session(
        SessionRecord(
            session_id=member_sid,
            workspace=str(ws),
            model="anthropic:claude-opus-4-6",
            mode="interactive",
            project_id=project.id,
            project_member_id=member.id,
            messages=[],
        )
    )

    # Private assistant session
    asst_sid = "sess-r2-asst-iso"
    owner_subject = "user-r2-e2"
    identity = manager.assistant_access.store.save(owner_subject, "R2 Assistant")
    asst_id = identity["id"]
    manager.session_store.create_assistant_session(
        SessionRecord(
            session_id=asst_sid,
            workspace=str(ws),
            model="anthropic:claude-opus-4-6",
            mode="interactive",
            assistant_id=asst_id,
            messages=[],
        )
    )

    # 1. Cold member_conversation MUST be rejected 403 on /limits & /routing (no orphan pending entry!)
    from urllib.parse import quote

    member_sid_enc = quote(member_sid, safe="")
    app = create_app(manager)
    with TestClient(app) as client:
        assert client.get(f"/v1/sessions/{member_sid_enc}/limits", headers=AUTH_HEADERS).status_code == 403
        assert (
            client.post(
                f"/v1/sessions/{member_sid_enc}/limits",
                headers=AUTH_HEADERS,
                json={"max_steps": 5},
            ).status_code
            == 403
        )
        assert member_sid not in getattr(manager, "_pending_session_limits", {})
        assert (
            client.post(
                f"/v1/settings/routing?session_id={member_sid_enc}",
                headers=AUTH_HEADERS,
                json={"enabled": True, "capability_gateway": True},
            ).status_code
            == 403
        )

        # 2. Construct ordinary + 3 isolated engines while global `tool_loading = "gateway"` is set
        ordinary_eng = manager.get_engine("sess-r2-ordinary", workspace=str(ws))
        proj_eng = manager.get_engine(
            "sess-r2-proj-scoped", workspace=str(ws), project_scoped=True
        )
        member_eng = manager.get_engine(member_sid, workspace=str(ws))
        lease = AssistantLease(subject=owner_subject, context="ctx-r2-e2")
        monkeypatch.setattr(manager.assistant_access, "live", lambda _l: _l is not None)
        tok = request_lease.set(lease)
        try:
            asst_eng = manager.get_engine(asst_sid, workspace=str(ws))
        finally:
            request_lease.reset(tok)

        assert ordinary_eng is not None and ordinary_eng.dual_model_routing is True
        for label, iso_eng in (
            ("project_scoped", proj_eng),
            ("member_conversation", member_eng),
            ("private_actor", asst_eng),
        ):
            assert iso_eng is not None, label
            assert getattr(iso_eng, "_routing_isolated", False) is True, label
            assert iso_eng.dual_model_routing is False, label
            assert iso_eng.capability_gateway is False, label
            assert iso_eng.tool_loading != "gateway", label
            assert iso_eng._gateway_enabled() is False, label
            tool_names = {s["function"]["name"] for s in (iso_eng.outbound_tools() or [])}
            assert "search_capabilities" not in tool_names, label
            assert "describe_capability" not in tool_names, label

        # 3. Global POST /v1/settings/routing hot-update MUST NOT overwrite cached isolated engines
        r_hot = client.post(
            "/v1/settings/routing",
            headers=AUTH_HEADERS,
            json={
                "enabled": True,
                "lead_model": "anthropic:claude-opus-4-6",
                "worker_model": "anthropic:claude-haiku-4-5",
                "capability_gateway": True,
            },
        )
        assert r_hot.status_code == 200
        assert ordinary_eng.dual_model_routing is True
        for label, iso_eng in (
            ("project_scoped", proj_eng),
            ("member_conversation", member_eng),
            ("private_actor", asst_eng),
        ):
            assert iso_eng.dual_model_routing is False, f"hot-update leaked into {label}"
            assert iso_eng.capability_gateway is False, f"hot-update gateway leaked into {label}"
            assert iso_eng._gateway_enabled() is False, label

        # 4. Warm isolated sessions STILL return 403 on direct /routing and /limits
        for iso_sid in (member_sid, "sess-r2-proj-scoped", asst_sid):
            iso_enc = quote(iso_sid, safe="")
            assert client.get(f"/v1/sessions/{iso_enc}/limits", headers=AUTH_HEADERS).status_code == 403
            assert (
                client.post(
                    f"/v1/sessions/{iso_enc}/limits",
                    headers=AUTH_HEADERS,
                    json={"max_steps": 10},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/v1/settings/routing",
                    headers=AUTH_HEADERS,
                    json={"session_id": iso_sid, "enabled": True},
                ).status_code
                == 403
            )

        # 5. P2-4: Cold session limits survive engine eviction AND server restart + shared RLock
        persist_sid = "sess-r2-persist-limits"
        manager.session_store.save(
            SessionRecord(
                session_id=persist_sid,
                workspace=str(ws),
                model="anthropic:claude-opus-4-6",
                mode="interactive",
                messages=[{"role": "user", "content": "hi"}],
            )
        )
        r_set = client.post(
            f"/v1/sessions/{persist_sid}/limits",
            headers=AUTH_HEADERS,
            json={"max_cost_usd": 0.42, "max_steps": 9, "session_cost_limit_usd": 2.5},
        )
        assert r_set.status_code == 200
        assert r_set.json()["live"] is False

        limits_file = data_dir / "session_limits.json"
        assert limits_file.is_file()
        if sys.platform != "win32":
            assert stat.S_IMODE(limits_file.stat().st_mode) == 0o600

        # Launch -> consumes pending & applies limits
        eng1 = manager.get_engine(persist_sid, workspace=str(ws))
        assert eng1 is not None
        assert eng1.limits_snapshot()["max_cost_usd"] == pytest.approx(0.42)
        assert eng1.limits_snapshot()["max_steps"] == 9
        assert eng1.limits_snapshot()["session_cost_limit_usd"] == pytest.approx(2.5)

        # Simulate engine eviction -> rebuild retains exact limits!
        manager._engines.pop(persist_sid, None)
        eng2 = manager.get_engine(persist_sid, workspace=str(ws))
        assert eng2 is not None
        assert eng2.limits_snapshot()["max_cost_usd"] == pytest.approx(0.42)
        assert eng2.limits_snapshot()["max_steps"] == 9
        assert eng2.limits_snapshot()["session_cost_limit_usd"] == pytest.approx(2.5)

    # Simulate sidecar restart (fresh SessionManager on same data_dir) -> limits still intact!
    manager_restarted = _make_manager(tmp_path, monkeypatch, workspace=ws, data_dir=data_dir)
    eng3 = manager_restarted.get_engine(persist_sid, workspace=str(ws))
    assert eng3 is not None
    assert eng3.limits_snapshot()["max_cost_usd"] == pytest.approx(0.42)
    assert eng3.limits_snapshot()["max_steps"] == 9
    assert eng3.limits_snapshot()["session_cost_limit_usd"] == pytest.approx(2.5)

    # Verify unified manager._pending_session_limits_lock serializes pop_pending_session_limits
    lk = pending_session_limits_lock(manager_restarted)
    assert lk is manager_restarted._pending_session_limits_lock
    manager_restarted._pending_session_limits = {"s-lock": {"max_steps": 4}}
    entered = threading.Event()
    release = threading.Event()
    popped_at: list[float] = []
    released_at: list[float] = []

    def _hold() -> None:
        with lk:
            entered.set()
            release.wait(timeout=2.0)
            released_at.append(time.monotonic())

    t_hold = threading.Thread(target=_hold)
    t_hold.start()
    assert entered.wait(timeout=1.0)

    def _pop() -> None:
        res = pop_pending_session_limits(manager_restarted, "s-lock")
        assert res == {"max_steps": 4}
        popped_at.append(time.monotonic())

    t_pop = threading.Thread(target=_pop)
    t_pop.start()
    time.sleep(0.05)
    assert not popped_at, "pop_pending_session_limits must wait for _pending_session_limits_lock"
    release.set()
    t_hold.join(timeout=2.0)
    t_pop.join(timeout=2.0)
    assert popped_at and released_at and popped_at[0] >= released_at[0]
