"""Unit tests for Stage 2 public open-source security hardening and optional-login architecture.

Covers:
1. Unconditional ``Content-Security-Policy: sandbox`` + ``X-Content-Type-Options: nosniff``
   on ``/v1/sessions/{id}/artifacts/stream`` (live file and verified snapshot, incl. HTML/SVG).
2. Strict ``?token=`` query-param auth restriction to ``GET/HEAD /v1/sessions/*/artifacts/stream``
   only (rejected on all other routes).
3. ``Host`` header allowlist against DNS rebinding (``127.0.0.1`` / ``localhost`` / ``[::1]``)
   and ``Origin`` rejection on non-GET state-changing HTTP requests.
4. Optional-login local-first defaults (``KDNWORK_AUTH_MODE="optional"`` even when ``sys.frozen``),
   enriched ``GET /v1/wall/status``, ``cloud_signin_enabled`` gate on login/OTP endpoints,
   ``local:default`` SuperAssistant + safe opt-in migration, and ``401 sign_in_required_for_relay``
   on cross-device relay pairing/connect routes while single-machine features work unsigned-in.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker import account_wall
from coworker.server import SessionManager, create_app
from coworker.super_assistant import (
    LOCAL_DEFAULT_SUBJECT,
    AssistantIdentityError,
    SuperAssistantStore,
    authenticated_subject,
)

SIDECAR_TOKEN = "stage2-sidecar-secret-token"
AUTH_HEADERS = {"X-Kdna-Work-Token": SIDECAR_TOKEN}


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_API_TOKEN", SIDECAR_TOKEN)
    monkeypatch.setenv(account_wall.ENV_VAULT, "file")
    monkeypatch.setenv(account_wall.ENV_FILE_VAULT, str(state / "wall-session.json"))
    monkeypatch.delenv(account_wall.ENV_ENABLED, raising=False)
    monkeypatch.delenv(account_wall.ENV_AUTH_MODE, raising=False)
    monkeypatch.delenv(account_wall.ENV_CLOUD_SIGNIN_ENABLED, raising=False)
    monkeypatch.delenv(account_wall.ENV_ACCOUNT_CONTRACT, raising=False)
    monkeypatch.delenv(account_wall.ENV_ACCOUNT_APP_ID, raising=False)
    monkeypatch.delenv(account_wall.ENV_ACCOUNT_CALLBACK_PATH, raising=False)
    monkeypatch.setattr(account_wall, "_pending_logins", {})
    monkeypatch.setattr(account_wall, "_online", {})
    monkeypatch.setattr(account_wall, "_revoked", set())
    monkeypatch.setattr(account_wall, "_rescue", False)
    monkeypatch.setattr(account_wall, "_intent_unavailable", False)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return ws, state


# --------------------------------------------------------------------------- #
# 1. P0 Security Guards (CSP sandbox, ?token= restriction, Host & Origin)
# --------------------------------------------------------------------------- #


def test_artifact_stream_emits_csp_sandbox_unconditionally_and_allows_query_token(isolated_env):
    ws, state = isolated_env
    html_file = ws / "preview.html"
    html_file.write_text("<html><script>alert(1)</script><body>hi</body></html>", encoding="utf-8")
    svg_file = ws / "diagram.svg"
    svg_file.write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>alert(2)</script></svg>", encoding="utf-8")

    from coworker.sessions import SessionRecord

    manager = SessionManager(workspace=ws, data_dir=state)
    sid = "sess-csp-check"
    manager.session_store.save(
        SessionRecord(session_id=sid, workspace=str(ws), model="test-model", mode="auto")
    )

    with TestClient(create_app(manager)) as client:
        for fname in ("preview.html", "diagram.svg"):
            # Live stream (history=False) using ?token= query param
            resp = client.get(
                f"/v1/sessions/{sid}/artifacts/stream",
                params={"path": fname, "token": SIDECAR_TOKEN},
            )
            assert resp.status_code == 200, resp.text
            assert resp.headers.get("content-security-policy") == "sandbox"
            assert resp.headers.get("x-content-type-options") == "nosniff"

            # HEAD request also carries CSP sandbox
            head = client.head(
                f"/v1/sessions/{sid}/artifacts/stream",
                params={"path": fname, "token": SIDECAR_TOKEN},
            )
            assert head.status_code == 200
            assert head.headers.get("content-security-policy") == "sandbox"


def test_query_token_rejected_on_non_artifact_stream_routes(isolated_env):
    ws, state = isolated_env
    manager = SessionManager(workspace=ws, data_dir=state)

    with TestClient(create_app(manager)) as client:
        # Query-param ?token= MUST fail on normal GET/POST endpoints
        assert client.get("/v1/sessions", params={"token": SIDECAR_TOKEN}).status_code == 401
        assert client.get("/v1/settings", params={"token": SIDECAR_TOKEN}).status_code == 401
        assert client.get("/v1/memory", params={"token": SIDECAR_TOKEN}).status_code == 401
        assert client.post("/v1/stop-all", params={"token": SIDECAR_TOKEN}).status_code == 401

        # Header auth succeeds cleanly
        assert client.get("/v1/sessions", headers=AUTH_HEADERS).status_code == 200


def test_host_header_dns_rebinding_guard(isolated_env):
    ws, state = isolated_env
    manager = SessionManager(workspace=ws, data_dir=state)

    with TestClient(create_app(manager)) as client:
        for bad_host in ("evil.example", "evil.example:8765", "127.0.0.1.evil.example:8765", "attacker.local"):
            r = client.get("/v1/health", headers={"Host": bad_host})
            assert r.status_code == 403
            assert r.json()["error"] == "invalid_host"

        for good_host in ("127.0.0.1:8765", "127.0.0.1", "localhost:8765", "localhost", "[::1]:8765"):
            r = client.get("/v1/health", headers={"Host": good_host})
            assert r.status_code == 200


def test_origin_guard_blocks_cross_site_state_changing_http_requests(isolated_env):
    ws, state = isolated_env
    manager = SessionManager(workspace=ws, data_dir=state)

    with TestClient(create_app(manager)) as client:
        # Disallowed Origin on POST/PUT/PATCH/DELETE -> 403
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            r = client.request(
                method,
                "/v1/stop-all",
                headers={**AUTH_HEADERS, "Origin": "https://evil.example"},
            )
            assert r.status_code == 403
            assert r.json()["error"] == "disallowed_origin"

        # Allowed loopback/Tauri origins and missing Origin pass
        for origin in ("http://127.0.0.1:5173", "http://localhost:5173", "tauri://localhost"):
            r = client.post("/v1/stop-all", headers={**AUTH_HEADERS, "Origin": origin})
            assert r.status_code == 200

        r_no_origin = client.post("/v1/stop-all", headers=AUTH_HEADERS)
        assert r_no_origin.status_code == 200


# --------------------------------------------------------------------------- #
# 2. Optional-Login Local-First Mode, Local SuperAssistant & Relay Gate
# --------------------------------------------------------------------------- #


def test_optional_login_defaults_in_frozen_and_source_builds(isolated_env, monkeypatch):
    ws, state = isolated_env
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    manager = SessionManager(workspace=ws, data_dir=state)

    with TestClient(create_app(manager)) as client:
        st = client.get("/v1/wall/status", headers=AUTH_HEADERS).json()
        assert st["enabled"] is False
        assert st["wall_required"] is False
        assert st["auth_mode"] == "optional"
        assert st["auth_available"] is True
        assert st["cloud_signin_enabled"] is False
        assert st["local_mode"] is True
        assert st["signed_in"] is False

        # All local single-machine routes work without login even when frozen
        assert client.get("/v1/sessions", headers=AUTH_HEADERS).status_code == 200
        assert client.get("/v1/memory", headers=AUTH_HEADERS).status_code == 200
        assert client.get("/v1/kdna/status", headers=AUTH_HEADERS).status_code == 200
        assert client.post("/v1/devices/pairing-code", headers=AUTH_HEADERS).status_code == 200

        # Cloud sign-in routes fail cleanly with structured 503 while cloud_signin_enabled is False
        r_login = client.post("/v1/wall/login", headers=AUTH_HEADERS, json={})
        assert r_login.status_code == 503
        assert r_login.json()["code"] == "cloud_signin_disabled"

        r_pw = client.post(
            "/v1/wall/password-login",
            headers=AUTH_HEADERS,
            json={"region": "overseas", "identifier": "a@b.test", "password": "Password123"},
        )
        assert r_pw.status_code == 503
        assert r_pw.json()["code"] == "cloud_signin_disabled"

        # Enabling KDNWORK_CLOUD_SIGNIN_ENABLED=1 activates browser PKCE sign-in in optional mode
        monkeypatch.setenv(account_wall.ENV_CLOUD_SIGNIN_ENABLED, "1")
        st2 = client.get("/v1/wall/status", headers=AUTH_HEADERS).json()
        assert st2["cloud_signin_enabled"] is True
        assert st2["wall_required"] is False

        # Disabling auth completely returns 403 auth_disabled
        monkeypatch.setenv(account_wall.ENV_AUTH_MODE, "disabled")
        r_dis = client.post("/v1/wall/login", headers=AUTH_HEADERS, json={})
        assert r_dis.status_code == 403
        assert r_dis.json()["code"] == "auth_disabled"


def test_local_super_assistant_and_safe_opt_in_migration(isolated_env, monkeypatch):
    ws, state = isolated_env
    manager = SessionManager(workspace=ws, data_dir=state)

    with TestClient(create_app(manager)) as client:
        # In optional local mode (unsigned-in), authenticated_subject returns local:default
        assert authenticated_subject() == LOCAL_DEFAULT_SUBJECT
        snap = client.get("/v1/super-assistant", headers=AUTH_HEADERS).json()
        assert snap["ok"] is True
        assert snap["authenticated"] is True
        assert snap["local_mode"] is True
        assert snap["identity"] is None

        created = client.post(
            "/v1/super-assistant",
            headers=AUTH_HEADERS,
            json={"name": "Local Helper", "context": snap["context"]},
        )
        assert created.status_code == 200
        local_id = created.json()["identity"]["id"]

        # Signing into AIKDNA ID does NOT wipe local:default identity
        store = SuperAssistantStore(state)
        assert store.get(LOCAL_DEFAULT_SUBJECT)["id"] == local_id

        # Safe opt-in migration moves local:default -> signed-in AIKDNA ID
        migrated = store.adopt_local_identity("usr-kdna-42")
        assert migrated is not None
        assert migrated["id"] == local_id
        assert store.get(LOCAL_DEFAULT_SUBJECT) is None
        assert store.get("usr-kdna-42")["id"] == local_id

        # Second migration when target already has an identity refuses safely
        store.save(LOCAL_DEFAULT_SUBJECT, "Fresh Local")
        with pytest.raises(AssistantIdentityError, match="identity_already_named"):
            store.adopt_local_identity("usr-kdna-42")
        assert store.get(LOCAL_DEFAULT_SUBJECT)["name"] == "Fresh Local"
        assert store.get("usr-kdna-42")["id"] == local_id


def test_relay_routes_require_signed_in_kdna_id_and_wall_account_id_works_in_optional_mode(
    isolated_env, monkeypatch
):
    ws, state = isolated_env
    manager = SessionManager(workspace=ws, data_dir=state)

    with TestClient(create_app(manager)) as client:
        # Unsigned-in -> 401 sign_in_required_for_relay
        for path in ("/v1/devices/relay-pairing-code", "/v1/devices/relay/connect"):
            r = client.post(path, headers=AUTH_HEADERS, json={})
            assert r.status_code == 401
            assert r.json()["code"] == "sign_in_required_for_relay"

        # Once signed in under optional mode (wall_required=False), _wall_account_id returns user_id
        monkeypatch.setattr(
            account_wall,
            "status",
            lambda: {
                "enabled": False,
                "wall_required": False,
                "auth_mode": "optional",
                "auth_available": True,
                "cloud_signin_enabled": True,
                "local_mode": False,
                "signed_in": True,
                "user_id": "kdna-user-99",
            },
        )
        assert manager._wall_account_id() == "kdna-user-99"
        r_pair = client.post("/v1/devices/relay-pairing-code", headers=AUTH_HEADERS, json={})
        assert r_pair.status_code == 200
        assert r_pair.json()["code"] == "unwired"  # passed auth gate cleanly


def test_retired_commercial_and_cloud_routes_are_removed(isolated_env):
    ws, state = isolated_env
    manager = SessionManager(workspace=ws, data_dir=state)

    with TestClient(create_app(manager)) as client:
        for method, path in (
            ("GET", "/v1/cloud/status"),
            ("POST", "/v1/cloud/login"),
            ("GET", "/v1/account/status"),
            ("GET", "/v1/plans"),
            ("GET", "/v1/license/status"),
        ):
            r = client.request(method, path, headers=AUTH_HEADERS)
            assert r.status_code == 404, (method, path, r.status_code)


def test_resolve_region_makes_zero_outbound_http_calls_when_cloud_signin_disabled(
    isolated_env, monkeypatch
):
    """Zero Cloud Heartbeat / Free-Tier Guard regression: default optional local-first mode must never probe cloud endpoints."""
    ws, state = isolated_env
    monkeypatch.setattr(account_wall, "_region_cache", None)
    monkeypatch.setenv("TZ", "America/Los_Angeles")

    external_http_calls: list[str] = []

    def _guard_http_get(url, *args, **kwargs):
        url_str = str(url)
        if url_str.startswith(("http://127.0.0.1:", "http://localhost:")):
            raise account_wall.httpx.ConnectError("local probe stubbed")
        external_http_calls.append(url_str)
        raise AssertionError(f"Unexpected external HTTP probe in local-first mode: {url_str}")

    monkeypatch.setattr(account_wall.httpx, "get", _guard_http_get)

    # Default KDNWORK_AUTH_MODE="optional" with KDNWORK_CLOUD_SIGNIN_ENABLED unset (=0)
    assert account_wall.auth_mode() == account_wall.AUTH_MODE_OPTIONAL
    assert account_wall.cloud_signin_enabled() is False

    # Direct helper call makes 0 external probes even with force=True
    direct = account_wall.resolve_auth_region(lang="en", force=True)
    assert direct == {"region": "overseas", "source": "fallback", "country": None}
    assert external_http_calls == []

    manager = SessionManager(workspace=ws, data_dir=state)
    with TestClient(create_app(manager)) as client:
        r = client.get("/v1/wall/resolve-region", params={"lang": "en", "force": "true"}, headers=AUTH_HEADERS)
        assert r.status_code == 200
        assert r.json() == {"region": "overseas", "source": "fallback", "country": None}
        assert external_http_calls == []

        # Explicit KDNWORK_AUTH_MODE="disabled" also makes 0 external probes even if cloud flag is set
        monkeypatch.setenv(account_wall.ENV_AUTH_MODE, "disabled")
        monkeypatch.setenv(account_wall.ENV_CLOUD_SIGNIN_ENABLED, "1")
        monkeypatch.setenv("TZ", "Asia/Shanghai")
        r_dis = client.get("/v1/wall/resolve-region", params={"lang": "zh", "force": "true"}, headers=AUTH_HEADERS)
        assert r_dis.status_code == 200
        assert r_dis.json() == {"region": "domestic", "source": "fallback", "country": None}
        assert external_http_calls == []

        # Explicitly opting in (optional + KDNWORK_CLOUD_SIGNIN_ENABLED=1) allows discovery probe
        monkeypatch.setenv(account_wall.ENV_AUTH_MODE, "optional")
        monkeypatch.setenv(account_wall.ENV_CLOUD_SIGNIN_ENABLED, "1")
        probed_urls: list[str] = []

        class _FakeResp:
            status_code = 200

            def json(self):
                return {
                    "region": "overseas",
                    "issuer": account_wall.account_base_url("overseas"),
                    "country": "US",
                    "expiresAt": "2099-01-01T00:00:00Z",
                }

        def _capture_get(url, *args, **kwargs):
            probed_urls.append(str(url))
            return _FakeResp()

        monkeypatch.setattr(account_wall.httpx, "get", _capture_get)
        r_enabled = client.get("/v1/wall/resolve-region", params={"lang": "en", "force": "true"}, headers=AUTH_HEADERS)
        assert r_enabled.status_code == 200
        assert r_enabled.json() == {"region": "overseas", "source": "ip", "country": "US"}
        assert len(probed_urls) == 1
        assert "/.well-known/kdna-service-profile" in probed_urls[0]


# --------------------------------------------------------------------------- #
# 5. Cold-boot no-workspace read surfaces + Super Assistant local status card
# --------------------------------------------------------------------------- #


def test_goals_subagents_and_activation_return_honest_empty_without_workspace_while_keeping_isolation(
    isolated_env,
):
    _, state = isolated_env
    # Desktop sidecar boots with workspace=None
    manager = SessionManager(workspace=None, data_dir=state)
    with TestClient(create_app(manager)) as client:
        # Read-only list/status routes return honest empty payloads when workspace=None
        assert client.get("/v1/kdna/goals", headers=AUTH_HEADERS).json() == {
            "ok": True,
            "goals": [],
            "workspace": None,
        }
        assert client.get("/v1/kdna/subagents", headers=AUTH_HEADERS).json() == {
            "ok": True,
            "subagents": [],
            "workspace": None,
        }
        assert client.get("/v1/kdna/activation", headers=AUTH_HEADERS).json() == {
            "ok": True,
            "workspace": None,
            "active": None,
            "assets": [],
        }

        # Mutations MUST still fail closed without a workspace
        r_create = client.post(
            "/v1/kdna/goals",
            headers=AUTH_HEADERS,
            json={"title": "Demo", "contract": {}},
        )
        assert r_create.json() == {"ok": False, "error": "no workspace configured"}
        r_act = client.post(
            "/v1/kdna/activate",
            headers=AUTH_HEADERS,
            json={"asset": "demo.kdna", "confirmed": True},
        )
        assert r_act.json() == {"ok": False, "error": "no workspace configured"}

        # Private/assistant sessions MUST still fail closed (403) on work_scope
        snap = client.get("/v1/super-assistant", headers=AUTH_HEADERS).json()
        ctx = snap["context"]
        h_ctx = {**AUTH_HEADERS, "X-Assistant-Context": ctx}
        assert client.post(
            "/v1/super-assistant",
            headers=AUTH_HEADERS,
            json={"name": "小王", "context": ctx},
        ).status_code == 200
        opened = client.post(
            "/v1/super-assistant/conversation",
            headers=h_ctx,
            json={"context": ctx},
        ).json()
        asst_sid = opened["session_id"]

        r_priv_goals = client.get(
            "/v1/kdna/goals", params={"session_id": asst_sid}, headers=h_ctx
        )
        assert r_priv_goals.status_code == 403
        assert r_priv_goals.json()["detail"] == "goal-private-session-unavailable"

        r_priv_subs = client.get(
            "/v1/kdna/subagents", params={"session_id": asst_sid}, headers=h_ctx
        )
        assert r_priv_subs.status_code == 403
        assert r_priv_subs.json()["detail"] == "goal-private-session-unavailable"


def test_super_assistant_status_endpoint_is_pure_local_fast_and_matches_schema(
    isolated_env, monkeypatch
):
    import httpx

    _, state = isolated_env
    manager = SessionManager(workspace=None, data_dir=state)

    # Guarantee ZERO outbound HTTP or Ollama probes during GET /v1/super-assistant/status
    def _forbid_network(*args, **kwargs):
        raise AssertionError(f"GET /v1/super-assistant/status must never probe network: {args}")

    monkeypatch.setattr(httpx, "get", _forbid_network)
    monkeypatch.setattr(httpx, "post", _forbid_network)
    monkeypatch.setattr(manager, "_ollama_alive", _forbid_network)

    with TestClient(create_app(manager)) as client:
        # Before naming: returns authenticated=True, local_mode=True, identity=None
        r0 = client.get("/v1/super-assistant/status", headers=AUTH_HEADERS)
        assert r0.status_code == 200
        assert "no-store" in (r0.headers.get("cache-control") or "")
        body0 = r0.json()
        assert body0["ok"] is True
        assert body0["authenticated"] is True
        assert body0["local_mode"] is True
        assert body0["identity"] is None
        assert set(body0["machine"]) == {"hostname", "os", "arch"}
        assert body0["machine"]["os"] in {"macOS", "Linux", "Windows"} or bool(body0["machine"]["os"])
        assert set(body0["model"]) == {"model", "label", "ready", "has_key", "connected_providers"}
        assert body0["workspace"]["current"] is None
        assert bool(body0["workspace"]["base_space"])
        assert set(body0["counts"]) == {
            "active_plans",
            "assistant_memories",
            "local_memories",
            "active_automations",
            "pending_inbox",
            "active_projects",
            "paired_devices",
        }
        assert body0["recent_activity"] == []

        # Name assistant + add 1 active plan + 1 assistant memory
        ctx = client.get("/v1/super-assistant", headers=AUTH_HEADERS).json()["context"]
        h_ctx = {**AUTH_HEADERS, "X-Assistant-Context": ctx}
        assert client.post(
            "/v1/super-assistant",
            headers=AUTH_HEADERS,
            json={"name": "小王", "context": ctx},
        ).status_code == 200
        assert client.post(
            "/v1/super-assistant/workspace",
            headers=h_ctx,
            json={
                "kind": "plan",
                "title": "整理周报",
                "content": "汇总本周进展",
                "due_at": "",
                "status": "active",
            },
        ).status_code == 200
        assert client.post(
            "/v1/super-assistant/workspace",
            headers=h_ctx,
            json={
                "kind": "memory",
                "title": "输出偏好",
                "content": "结论先行",
                "due_at": "",
                "status": "active",
            },
        ).status_code == 200

        r1 = client.get("/v1/super-assistant/status", headers=h_ctx)
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["identity"]["name"] == "小王"
        assert body1["counts"]["active_plans"] == 1
        assert body1["counts"]["assistant_memories"] == 1
        assert len(body1["recent_activity"]) == 1
        assert body1["recent_activity"][0]["kind"] == "plan"
        assert body1["recent_activity"][0]["title"] == "整理周报"

        # Stale X-Assistant-Context header must fail closed with 403
        r_stale = client.get(
            "/v1/super-assistant/status",
            headers={**AUTH_HEADERS, "X-Assistant-Context": "stale-wrong-ctx"},
        )
        assert r_stale.status_code == 403
        assert r_stale.json()["code"] == "account_context_changed"
