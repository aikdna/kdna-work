"""Tests for dual-region Pure KDNA account contract readiness, multi-kid offline
receipt rotation, and session_turn protected authorization UX.

Covers:
1. Pure KDNA standard contract defaults across both source and packaged builds
   (``app_id="kdna-work"``, ``callback_path="/account/callback"``, unified
   ``/api/v1/*`` routes and ``X-App-Id`` header).
2. Explicit ``KDNA_ACCOUNT_CONTRACT`` (``pure_kdna`` / ``standard``) and
   ``KDNA_ACCOUNT_APP_ID`` / ``KDNA_ACCOUNT_CALLBACK_PATH`` overrides.
3. Structured, human-readable, zero-secret diagnostics for gateway 400 errors
   (``unknown_app``, ``invalid_authorize_request``, ``redirect_uri_not_allowed``,
   ``invalid_redirect_uri``), missing ``offline_session`` (e.g. CN ``activation_receipt``
   only), verified overseas production pins (``com-act-202611``, domestic unpinned),
   and empty pins diagnostics.
4. Multi-``kid`` Ed25519 offline receipt rotation (JWKS array & ``kid``-keyed map)
   and strict fail-closed rejection of unknown/revoked/ambiguous ``kid``, invalid ``typ``,
   mismatched ``aud``, missing ``sid``, or ``exp - iat > 7d``.
5. ``scope="session_turn"`` on ``/v1/tasks/protected-authorization/preview`` and
   ``/verify`` for pre-first-turn non-default Composer model selection, fail-closed
   empty/invalid targets, preserved ``desktop_task`` strict_manager enforcement, and
   end-to-end ``engine.model`` enforcement.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker import account_wall as wall, offline_session
from coworker.agent import build_engine
from coworker.agents.chat import chat_agent
from coworker.permissions import Mode
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server import SessionManager
from coworker.server.protected_task_routes import (
    SCOPE_DESKTOP_TASK,
    SCOPE_SESSION_TURN,
    register_protected_task_routes,
)
from coworker.task_judgment import HUMAN_BLOCK_FORMAT, KdnaTaskBindingError
from coworker.tools import kdna_native
from coworker.tools.kdna_library import KdnaLibrary
from coworker.tools.kdna_protection import InMemoryKeyStore, KdnaProtectionService

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
requires_cli = pytest.mark.skipif(
    not REAL_CLI,
    reason="protected session_turn tests require COWORKER_KDNA_CLI_JS",
)
NOW_TS = 1_800_000_000
NOW_ISO = "2026-11-30T00:00:00Z"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _make_ed25519_key(kid: str) -> tuple[Ed25519PrivateKey, dict[str, Any]]:
    private = Ed25519PrivateKey.generate()
    pub_bytes = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    jwk = {
        "kty": "OKP",
        "crv": "Ed25519",
        "kid": kid,
        "alg": "EdDSA",
        "use": "sig",
        "x": _b64url(pub_bytes),
    }
    return private, jwk


def _sign_receipt(
    private_key: Ed25519PrivateKey,
    *,
    kid: str,
    region: str = "overseas",
    issuer: str = "https://account.aikdna.com",
    subject: str = "usr-001",
    app_id: str = "kdna-work",
    sid: str | None = "sid-001",
    jti: str | None = "jti-001",
    iat: int = NOW_TS,
    nbf: int | None = None,
    exp: int | None = None,
    typ: str = offline_session.EXPECTED_TYP,
    alg: str = "EdDSA",
    schema: str = offline_session.EXPECTED_SCHEMA,
) -> str:
    header = {"alg": alg, "typ": typ, "kid": kid}
    claims: dict[str, Any] = {
        "schema": schema,
        "iss": issuer,
        "sub": subject,
        "aud": app_id,
        "region": region,
        "iat": iat,
        "nbf": iat if nbf is None else nbf,
        "exp": iat + offline_session.MAX_GRACE if exp is None else exp,
    }
    if sid is not None:
        claims["sid"] = sid
    if jti is not None:
        claims["jti"] = jti
    head_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    body_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    sig = private_key.sign(f"{head_b64}.{body_b64}".encode("ascii"))
    return f"{head_b64}.{body_b64}.{_b64url(sig)}"


@pytest.fixture
def isolated_wall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv(wall.ENV_ENABLED, "1")
    monkeypatch.setenv(wall.ENV_VAULT, "file")
    monkeypatch.setenv(wall.ENV_FILE_VAULT, str(state / "wall-session.json"))
    monkeypatch.delenv(wall.ENV_BASE_URL, raising=False)
    monkeypatch.delenv("KDNWORK_DOMESTIC_ACCOUNT_BASE_URL", raising=False)
    monkeypatch.delenv(wall.ENV_ACCOUNT_CONTRACT, raising=False)
    monkeypatch.delenv(wall.ENV_ACCOUNT_APP_ID, raising=False)
    monkeypatch.delenv(wall.ENV_ACCOUNT_CALLBACK_PATH, raising=False)
    monkeypatch.delenv(offline_session.PIN_ENV, raising=False)
    monkeypatch.setattr(wall, "_pending_logins", {})
    monkeypatch.setattr(wall, "_online", {})
    monkeypatch.setattr(wall, "_last_offline_diagnostics", {})
    monkeypatch.setattr(wall, "_revoked", set())
    monkeypatch.setattr(wall, "_rescue", False)
    monkeypatch.setattr(wall, "_epoch", 0)
    monkeypatch.setattr(wall, "_intent_unavailable", False)
    return tmp_path


# --------------------------------------------------------------------------- #
# 1. Legacy compatibility & Pure KDNA standard contract
# --------------------------------------------------------------------------- #


def test_standard_pure_kdna_contract_defaults_everywhere(isolated_wall):
    contract = wall.account_contract()
    assert contract.profile == wall.CONTRACT_PURE_KDNA
    assert contract.app_id == "kdna-work"
    assert contract.callback_path == "/account/callback"
    assert contract.domestic_unified_api is True

    attempt = wall.begin_login("domestic", "zh")
    assert attempt["ok"] is True
    assert attempt["app_id"] == "kdna-work"
    assert attempt["contract"] == "pure_kdna"
    assert "app_id=kdna-work" in attempt["authorize_url"]
    assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A8765%2Faccount%2Fcallback" in attempt["authorize_url"]

    session = {"region": "domestic", "account_base": "https://account.aikdna.cn", "access_token": "tok"}
    assert wall._route(session, "token") == "https://account.aikdna.cn/api/v1/app/token"
    assert wall._route(session, "verify") == "https://account.aikdna.cn/api/v1/me"
    assert wall._route(session, "refresh") == "https://account.aikdna.cn/api/v1/auth/refresh"
    assert wall._route(session, "logout") == "https://account.aikdna.cn/api/v1/auth/logout"
    headers = wall._headers(session)
    assert headers["X-App-Id"] == "kdna-work"


def test_packaged_build_defaults_to_pure_kdna_contract_and_env_overrides(
    isolated_wall,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv(wall.ENV_ACCOUNT_CONTRACT, raising=False)

    contract = wall.account_contract()
    assert contract.profile == wall.CONTRACT_PURE_KDNA
    assert contract.app_id == "kdna-work"
    assert contract.callback_path == "/account/callback"
    assert contract.domestic_unified_api is True

    attempt = wall.begin_login("overseas", "en")
    assert attempt["ok"] is True
    assert attempt["app_id"] == "kdna-work"
    assert attempt["contract"] == "pure_kdna"
    assert attempt["authorize_url"].startswith("https://account.aikdna.com/app/authorize?")
    assert "app_id=kdna-work" in attempt["authorize_url"]
    assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A8765%2Faccount%2Fcallback" in attempt["authorize_url"]

    # Explicit KDNA_ACCOUNT_APP_ID / CALLBACK_PATH always win over defaults.
    monkeypatch.setenv(wall.ENV_ACCOUNT_APP_ID, "kdna-work-custom")
    monkeypatch.setenv(wall.ENV_ACCOUNT_CALLBACK_PATH, "/custom/callback")
    override = wall.account_contract()
    assert override.profile == wall.CONTRACT_PURE_KDNA
    assert override.app_id == "kdna-work-custom"
    assert override.callback_path == "/custom/callback"
    assert override.domestic_unified_api is True


@pytest.mark.parametrize("env_value", ["pure_kdna", "standard", "PURE_KDNA"])
@pytest.mark.parametrize("region", ["domestic", "overseas"])
def test_pure_kdna_contract_routes_headers_and_full_lifecycle(
    isolated_wall: Path,
    monkeypatch: pytest.MonkeyPatch,
    env_value: str,
    region: str,
):
    monkeypatch.setenv(wall.ENV_ACCOUNT_CONTRACT, env_value)
    monkeypatch.setenv("COWORKER_PORT", "9876")

    contract = wall.account_contract()
    assert contract.profile == wall.CONTRACT_PURE_KDNA
    assert contract.app_id == "kdna-work"
    assert contract.callback_path == "/account/callback"
    assert contract.domestic_unified_api is True

    base = wall.account_base_url(region)
    priv, jwk = _make_ed25519_key("kid-2026-11")
    pins_path = isolated_wall / "pins.json"
    pins_path.write_text(
        json.dumps({region: {"issuer": base, "keys": [jwk]}}),
        encoding="utf-8",
    )
    monkeypatch.setenv(offline_session.PIN_ENV, str(pins_path))

    receipt = _sign_receipt(
        priv,
        kid="kid-2026-11",
        region=region,
        issuer=base,
        subject="usr-pure-1",
        app_id="kdna-work",
        sid="sid-pure-1",
        jti="jti-pure-1",
        iat=NOW_TS,
    )
    monkeypatch.setattr(wall, "_now", lambda: NOW_TS)

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "GET" and request.url.path == "/api/v1/me":
            return httpx.Response(
                200,
                json={
                    "user": {"id": "usr-pure-1", "email": "owner@aikdna.test"},
                    "session": {"session_id": "sid-pure-1", "app_id": "kdna-work"},
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/app/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "pure-access-1",
                    "refresh_token": "pure-refresh-1",
                    "expires_in": 3600,
                    "user": {"id": "usr-pure-1", "email": "owner@aikdna.test"},
                    "offline_session": receipt,
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/auth/refresh":
            return httpx.Response(
                200,
                json={
                    "access_token": "pure-access-2",
                    "refresh_token": "pure-refresh-2",
                    "expires_in": 3600,
                    "offline_session": receipt,
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/auth/logout":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404, json={"error": "unexpected_path"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(wall.httpx, "post", client.post)
        monkeypatch.setattr(wall.httpx, "get", client.get)

        attempt = wall.begin_login(region, "zh")
        assert attempt["ok"] is True
        assert attempt["app_id"] == "kdna-work"
        assert attempt["redirect_uri"] == "http://127.0.0.1:9876/account/callback"
        assert "app_id=kdna-work" in attempt["authorize_url"]
        assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A9876%2Faccount%2Fcallback" in attempt["authorize_url"]

        # Callback route is whitelisted even before sign-in completes.
        assert wall.request_allowed("GET", "/account/callback") is True
        assert wall.request_allowed("POST", "/v1/chat/completions") is False

        done = wall.complete_login("code-pure", attempt["state"])
        assert done["ok"] is True, done
        assert done["offline_diagnostic"]["diagnostic_code"] == "ok"
        assert done["offline_diagnostic"]["offline_grace_available"] is True

        # Verify unified /api/v1/* paths and X-App-Id header.
        assert calls[0].url.path == "/api/v1/app/token"
        assert calls[0].headers["X-App-Id"] == "kdna-work"
        token_payload = json.loads(calls[0].content)
        assert token_payload["app_id"] == "kdna-work"
        assert token_payload["redirect_uri"] == "http://127.0.0.1:9876/account/callback"

        assert calls[1].url.path == "/api/v1/me"
        assert calls[1].headers["X-App-Id"] == "kdna-work"

        # Offline GRACE works after cold restart.
        wall._online.clear()
        st = wall.status()
        assert st["signed_in"] is True
        assert st["identity_state"] == "GRACE"
        assert st["offline_diagnostic"]["diagnostic_code"] == "ok"

        # Force refresh rotation & check unified refresh route + header.
        stored = wall.WallVault().load()
        assert stored is not None
        stored["expires_at"] = 1
        wall.WallVault().save(stored)
        refreshed = wall.refresh()
        assert refreshed["ok"] is True and refreshed["signed_in"] is True
        refresh_req = next(c for c in calls if c.url.path == "/api/v1/auth/refresh")
        assert refresh_req.headers["X-App-Id"] == "kdna-work"
        refresh_body = json.loads(refresh_req.content)
        assert refresh_body["refresh_token"] == "pure-refresh-1"
        if region == "domestic":
            assert refresh_body["app_id"] == "kdna-work"

        # Logout uses unified /api/v1/auth/logout + X-App-Id + refresh_token.
        out = wall.logout()
        assert out["ok"] is True
        logout_req = calls[-1]
        assert logout_req.url.path == "/api/v1/auth/logout"
        assert logout_req.headers["X-App-Id"] == "kdna-work"
        assert json.loads(logout_req.content) == {"refresh_token": "pure-refresh-2"}


def test_explicit_contract_overrides_and_validation(isolated_wall, monkeypatch):
    monkeypatch.setenv(wall.ENV_ACCOUNT_APP_ID, "kdna-work-preview")
    monkeypatch.setenv(wall.ENV_ACCOUNT_CALLBACK_PATH, "/account/callback")
    contract = wall.account_contract()
    assert contract.app_id == "kdna-work-preview"
    assert contract.callback_path == "/account/callback"
    assert wall.request_allowed("GET", "/account/callback") is True

    # Invalid contract / app_id / callback_path fail closed.
    monkeypatch.setenv(wall.ENV_ACCOUNT_CONTRACT, "invalid_mode")
    with pytest.raises(ValueError, match="invalid_account_contract"):
        wall.account_contract()
    assert wall.begin_login()["ok"] is False

    monkeypatch.setenv(wall.ENV_ACCOUNT_CONTRACT, "pure_kdna")
    monkeypatch.setenv(wall.ENV_ACCOUNT_APP_ID, "bad app/id")
    with pytest.raises(ValueError, match="invalid_account_app_id"):
        wall.account_contract()

    monkeypatch.delenv(wall.ENV_ACCOUNT_APP_ID, raising=False)
    for bad_cb in ("no-leading-slash", "/account/callback?x=1", "/account/../evil", "/a#frag"):
        monkeypatch.setenv(wall.ENV_ACCOUNT_CALLBACK_PATH, bad_cb)
        with pytest.raises(ValueError, match="invalid_account_callback_path"):
            wall.account_contract()


def test_switching_app_id_invalidates_old_session_config(
    isolated_wall, monkeypatch
):
    # Sign in under standard contract (app_id=kdna-work).
    def gateway_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "user": {"id": "usr-std", "email": "std@example.test"},
                    "session": {"session_id": "sid-std", "app_id": "kdna-work"},
                },
            )
        return httpx.Response(
            200,
            json={"access_token": "std-access", "refresh_token": "std-refresh", "expires_in": 3600},
        )

    with httpx.Client(transport=httpx.MockTransport(gateway_handler)) as client:
        monkeypatch.setattr(wall.httpx, "post", client.post)
        monkeypatch.setattr(wall.httpx, "get", client.get)
        attempt = wall.begin_login("overseas")
        assert wall.complete_login("c", attempt["state"])["ok"] is True
        assert wall.status()["signed_in"] is True

        # Switch KDNA_ACCOUNT_APP_ID -> previous session must fail closed.
        monkeypatch.setenv(wall.ENV_ACCOUNT_APP_ID, "kdna-work-alt")
        assert wall.status()["signed_in"] is False
        assert wall.status()["identity_state"] == "EXPIRED"
        refreshed = wall.refresh()
        assert refreshed["ok"] is False
        assert refreshed["error"] == "account_configuration_changed"


# --------------------------------------------------------------------------- #
# 2. Structured zero-secret diagnostics (400 errors, missing offline_session, empty pins)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "region,gateway_error,expected_diag_code",
    [
        ("overseas", "unknown_app", "account_app_unregistered_or_disabled"),
        ("domestic", "invalid_authorize_request", "account_authorize_request_rejected"),
        ("overseas", "redirect_uri_not_allowed", "account_redirect_uri_mismatch"),
        ("domestic", "invalid_redirect_uri", "account_redirect_uri_mismatch"),
    ],
)
def test_gateway_400_diagnostics_actionable_and_zero_secret_leak(
    isolated_wall,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    region: str,
    gateway_error: str,
    expected_diag_code: str,
):
    caplog.set_level(logging.DEBUG)
    secret_body_sentinel = "SECRET-PROVIDER-TOKEN-LEAK-9991"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": gateway_error,
                "message": f"raw provider body with {secret_body_sentinel}",
                "access_token": secret_body_sentinel,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(wall.httpx, "post", client.post)
        attempt = wall.begin_login(region, "zh")
        done = wall.complete_login("code-400", attempt["state"])

    assert done["ok"] is False
    assert done["error"] == "login_verification_failed"
    diag = done["diagnostic"]
    assert diag["diagnostic_code"] == expected_diag_code
    assert diag["gateway_error"] == gateway_error
    assert diag["http_status"] == 400
    assert diag["region"] == region
    assert "kdna-work" in diag["hint"]
    assert secret_body_sentinel not in json.dumps(done, ensure_ascii=False)
    assert secret_body_sentinel not in caplog.text


def test_unknown_provider_error_string_never_echoed(isolated_wall):
    secret_error = "bearer_eyJhbGciOiJFZERTQSJ9_secret_leak"
    diag = wall.diagnose_gateway_error(400, secret_error, region="overseas")
    assert diag["diagnostic_code"] == "account_gateway_request_rejected"
    assert diag["gateway_error"] == ""
    assert secret_error not in json.dumps(diag, ensure_ascii=False)


def test_missing_offline_session_diagnostic_on_cn_activation_only_response(
    isolated_wall,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv(wall.ENV_ACCOUNT_CONTRACT, "pure_kdna")
    access_secret = "cn-live-access-secret-do-not-leak"
    refresh_secret = "cn-live-refresh-secret-do-not-leak"
    activation_secret = "eyJhbGciOiJFZERTQSIsInR5cCI6ImtkbmEtYXBwLWFjdGl2YXRpb24rand0In0.fake.sig"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "user": {"id": "usr-cn-1", "email": "cn@aikdna.test"},
                    "session": {"session_id": "sid-cn-1", "app_id": "kdna-work"},
                },
            )
        return httpx.Response(
            200,
            json={
                "access_token": access_secret,
                "refresh_token": refresh_secret,
                "expires_in": 3600,
                "activation_receipt": activation_secret,
                "user": {"id": "usr-cn-1", "email": "cn@aikdna.test"},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(wall.httpx, "post", client.post)
        monkeypatch.setattr(wall.httpx, "get", client.get)
        attempt = wall.begin_login("domestic", "zh")
        done = wall.complete_login("cn-code", attempt["state"])

    assert done["ok"] is True
    diag = done["offline_diagnostic"]
    assert diag["diagnostic_code"] == "offline_session_missing_from_gateway"
    assert diag["offline_grace_available"] is False
    assert diag["has_activation_receipt"] is True
    assert "activation_receipt" in diag["hint"]

    # Zero token leakage in both complete_login and status outputs.
    st = wall.status()
    assert st["signed_in"] is True
    assert st["identity_state"] == "VERIFIED_ONLINE"
    assert st["offline_diagnostic"]["diagnostic_code"] == "offline_session_missing_from_gateway"
    serialized = json.dumps({"done": done, "status": st}, ensure_ascii=False)
    for secret in (access_secret, refresh_secret, activation_secret):
        assert secret not in serialized


def test_production_pins_file_pins_verified_dual_region_keys(
    isolated_wall,
):
    # Dual-region production pins aligned with KDNA Reader activation.rs:
    # both overseas (com-act-202611) and domestic (cn-act-202611) are pinned.
    prod_pins = Path(offline_session.__file__).with_name("offline-session-pins.json")
    data = json.loads(prod_pins.read_text(encoding="utf-8"))
    assert set(data.keys()) == {"domestic", "overseas"}

    expected_regions = {
        "overseas": (
            "https://account.aikdna.com",
            "com-act-202611",
            "LcKIyiJq6CBPhKC_kzOG_qsySK1J-Jm3NwadKzDGmms",
            "QH8XOsxqiAkb_Hu6ILh1_mkUY60DXP3zPROXY_lR3MU",
        ),
        "domestic": (
            "https://account.aikdna.cn",
            "cn-act-202611",
            "m7yTJaaB57gK8n3Uh-TtqcQQ6jALU7DdaThz86CO2j8",
            "H8zWI-T7tnk4UU8OuCaQ_JqlRsCFRCOt-O5NoPkBqNw",
        ),
    }

    readiness = wall.account_readiness()
    for region, (issuer, kid, x_val, expected_thumbprint) in expected_regions.items():
        cfg = data[region]
        assert cfg["issuer"] == issuer
        assert isinstance(cfg["keys"], list) and len(cfg["keys"]) == 1
        jwk = cfg["keys"][0]
        assert jwk == {
            "kty": "OKP",
            "crv": "Ed25519",
            "kid": kid,
            "alg": "EdDSA",
            "use": "sig",
            "x": x_val,
        }
        canon = json.dumps(
            {"crv": jwk["crv"], "kty": jwk["kty"], "x": jwk["x"]},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        assert _b64url(hashlib.sha256(canon).digest()) == expected_thumbprint

        pin_info = offline_session.pin_status(region, issuer=issuer)
        assert pin_info["configured"] is True
        assert pin_info["diagnostic_code"] == "ok"
        assert pin_info["active_kids"] == [kid]

        assert readiness["regions"][region]["offline_pins"]["configured"] is True
        assert readiness["regions"][region]["offline_pins"]["active_kids"] == [kid]
        assert readiness["regions"][region]["activation_pins"]["configured"] is True
        assert readiness["regions"][region]["activation_pins"]["active_kids"] == [kid]

        # Real pinned regional key rejects a receipt forged by an unrelated Ed25519 key.
        forged_priv, _ = _make_ed25519_key(kid)
        forged_receipt = _sign_receipt(
            forged_priv,
            kid=kid,
            region=region,
            issuer=issuer,
            app_id="kdna-work",
            iat=NOW_TS,
        )
        with pytest.raises(offline_session.OfflineSessionError) as exc:
            offline_session.verify(
                forged_receipt,
                region=region,
                issuer=issuer,
                subject="usr-001",
                app_id="kdna-work",
                session_id="sid-001",
                now=NOW_TS + 10,
            )
        assert exc.value.diagnostic_code == "offline_receipt_signature_invalid"


def test_empty_pins_file_produces_clear_diagnostic_and_denies_grace(
    isolated_wall: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    empty_pins = isolated_wall / "empty-pins.json"
    empty_pins.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(offline_session.PIN_ENV, str(empty_pins))

    pin_info = offline_session.pin_status("overseas")
    assert pin_info["configured"] is False
    assert pin_info["diagnostic_code"] == "offline_pins_empty"

    readiness = wall.account_readiness()
    assert readiness["regions"]["overseas"]["offline_pins"]["diagnostic_code"] == "offline_pins_empty"
    assert readiness["regions"]["domestic"]["offline_pins"]["diagnostic_code"] == "offline_pins_empty"

    # Signing in with a valid JWT while pins are empty keeps online login, denies offline GRACE,
    # and reports offline_pins_empty without leaking the JWT.
    monkeypatch.setenv(wall.ENV_ACCOUNT_CONTRACT, "pure_kdna")
    priv, _jwk = _make_ed25519_key("kid-unpinned")
    receipt = _sign_receipt(priv, kid="kid-unpinned", app_id="kdna-work", iat=NOW_TS)
    monkeypatch.setattr(wall, "_now", lambda: NOW_TS)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "user": {"id": "usr-001", "email": "u@example.test"},
                    "session": {"session_id": "sid-001", "app_id": "kdna-work"},
                },
            )
        return httpx.Response(
            200,
            json={
                "access_token": "tok-empty-pins",
                "refresh_token": "ref-empty-pins",
                "expires_in": 3600,
                "offline_session": receipt,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(wall.httpx, "post", client.post)
        monkeypatch.setattr(wall.httpx, "get", client.get)
        attempt = wall.begin_login("overseas", "en")
        done = wall.complete_login("code-empty", attempt["state"])

    assert done["ok"] is True
    assert done["offline_diagnostic"]["diagnostic_code"] == "offline_pins_empty"
    assert done["offline_diagnostic"]["offline_grace_available"] is False
    assert receipt not in json.dumps(done, ensure_ascii=False)

    wall._online.clear()
    st = wall.status()
    assert st["signed_in"] is False
    assert st["identity_state"] == "EXPIRED"
    assert st["offline_diagnostic"]["diagnostic_code"] == "offline_pins_empty"


# --------------------------------------------------------------------------- #
# 3. Multi-kid key rotation & strict fail-closed verification
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("pin_format", ["array", "kid_map"])
def test_multi_kid_rotation_verifies_both_old_and_new_keys_and_grants_grace(
    isolated_wall: Path,
    monkeypatch: pytest.MonkeyPatch,
    pin_format: str,
):
    priv_old, jwk_old = _make_ed25519_key("kid-2026-10")
    priv_new, jwk_new = _make_ed25519_key("kid-2026-11")
    priv_revoked, jwk_revoked = _make_ed25519_key("kid-2026-08")
    issuer = "https://account.aikdna.com"

    if pin_format == "array":
        pins_doc = {
            "overseas": {
                "issuer": issuer,
                "keys": [jwk_old, jwk_new, jwk_revoked],
                "revoked_kids": ["kid-2026-08"],
            }
        }
    else:
        jwk_old_no_embedded = {k: v for k, v in jwk_old.items() if k != "kid"}
        pins_doc = {
            "overseas": {
                "issuer": issuer,
                "keys": {
                    "kid-2026-10": jwk_old_no_embedded,
                    "kid-2026-11": jwk_new,
                    "kid-2026-08": {**jwk_revoked, "revoked": True},
                },
            }
        }

    pins_path = isolated_wall / f"pins-{pin_format}.json"
    pins_path.write_text(json.dumps(pins_doc), encoding="utf-8")
    monkeypatch.setenv(offline_session.PIN_ENV, str(pins_path))

    status = offline_session.pin_status("overseas", issuer=issuer)
    assert status["configured"] is True
    assert status["active_kids"] == ["kid-2026-10", "kid-2026-11"]
    assert status["revoked_kids"] == ["kid-2026-08"]

    # Both active kids verify seamlessly during rotation overlap.
    for kid, priv in (("kid-2026-10", priv_old), ("kid-2026-11", priv_new)):
        receipt = _sign_receipt(priv, kid=kid, issuer=issuer, app_id="kdna-work", iat=NOW_TS)
        claims = offline_session.verify(
            receipt,
            region="overseas",
            issuer=issuer,
            subject="usr-001",
            app_id="kdna-work",
            session_id="sid-001",
            now=NOW_TS + 10,
        )
        assert claims["aud"] == "kdna-work"
        assert claims["sid"] == "sid-001"

    # Revoked kid is strictly fail-closed even though its public key is present in pins.
    revoked_receipt = _sign_receipt(priv_revoked, kid="kid-2026-08", issuer=issuer, app_id="kdna-work", iat=NOW_TS)
    with pytest.raises(offline_session.OfflineSessionError) as exc:
        offline_session.verify(
            revoked_receipt,
            region="overseas",
            issuer=issuer,
            subject="usr-001",
            app_id="kdna-work",
            session_id="sid-001",
            now=NOW_TS + 10,
        )
    assert isinstance(exc.value, ValueError)
    assert exc.value.diagnostic_code == "offline_pin_kid_revoked"


@pytest.mark.parametrize("pin_format", ["array", "kid_map"])
def test_account_wall_smooth_multi_kid_rotation_across_refresh_and_cold_grace(
    isolated_wall: Path,
    monkeypatch: pytest.MonkeyPatch,
    pin_format: str,
):
    """End-to-end: login with kid-old -> cold offline GRACE -> online refresh
    rotates receipt to kid-new -> cold offline GRACE remains uninterrupted."""
    monkeypatch.setenv(wall.ENV_ACCOUNT_CONTRACT, "pure_kdna")
    priv_old, jwk_old = _make_ed25519_key("kid-2026-10")
    priv_new, jwk_new = _make_ed25519_key("kid-2026-11")
    issuer = "https://account.aikdna.cn"

    if pin_format == "array":
        pins_doc = {"domestic": {"issuer": issuer, "keys": [jwk_old, jwk_new]}}
    else:
        pins_doc = {"domestic": {"issuer": issuer, "keys": {"kid-2026-10": jwk_old, "kid-2026-11": jwk_new}}}
    pins_path = isolated_wall / f"e2e-rotation-{pin_format}.json"
    pins_path.write_text(json.dumps(pins_doc), encoding="utf-8")
    monkeypatch.setenv(offline_session.PIN_ENV, str(pins_path))

    clock = {"now": NOW_TS}
    monkeypatch.setattr(wall, "_now", lambda: clock["now"])

    receipt_old = _sign_receipt(
        priv_old,
        kid="kid-2026-10",
        region="domestic",
        issuer=issuer,
        subject="usr-rot-1",
        app_id="kdna-work",
        sid="sid-rot-1",
        jti="jti-old",
        iat=NOW_TS,
    )
    receipt_new = _sign_receipt(
        priv_new,
        kid="kid-2026-11",
        region="domestic",
        issuer=issuer,
        subject="usr-rot-1",
        app_id="kdna-work",
        sid="sid-rot-1",
        jti="jti-new",
        iat=NOW_TS + 3540,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/me":
            return httpx.Response(
                200,
                json={
                    "user": {"id": "usr-rot-1", "email": "rot@aikdna.test"},
                    "session": {"session_id": "sid-rot-1", "app_id": "kdna-work"},
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/app/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "rot-access-1",
                    "refresh_token": "rot-refresh-1",
                    "expires_in": 3600,
                    "offline_session": receipt_old,
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/auth/refresh":
            return httpx.Response(
                200,
                json={
                    "access_token": "rot-access-2",
                    "refresh_token": "rot-refresh-2",
                    "expires_in": 3600,
                    "offline_session": receipt_new,
                },
            )
        return httpx.Response(404, json={"error": "unexpected"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(wall.httpx, "post", client.post)
        monkeypatch.setattr(wall.httpx, "get", client.get)

        attempt = wall.begin_login("domestic", "zh")
        done = wall.complete_login("rot-code", attempt["state"])
        assert done["ok"] is True
        assert done["offline_diagnostic"]["diagnostic_code"] == "ok"

        # Cold restart with kid-old receipt -> GRACE active.
        wall._online.clear()
        assert wall.status()["identity_state"] == "GRACE"

        # Advance to renewal threshold; refresh rotates receipt to kid-new.
        clock["now"] = NOW_TS + 3540
        refreshed = wall.refresh("scheduled")
        assert refreshed["ok"] is True
        assert refreshed["token_rotated"] is True
        assert refreshed["identity_state"] == "VERIFIED_ONLINE"

        # Cold restart after rotation to kid-new -> GRACE remains active.
        wall._online.clear()
        st = wall.status()
        assert st["signed_in"] is True
        assert st["identity_state"] == "GRACE"
        assert st["offline_diagnostic"]["diagnostic_code"] == "ok"


def test_refresh_400_surfaces_structured_diagnostic_without_leaking_tokens(
    isolated_wall,
    monkeypatch: pytest.MonkeyPatch,
):
    secret_refresh = "refresh-secret-value-never-echo"
    call_count = {"refresh": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "user": {"id": "usr-r400", "email": "r400@example.test"},
                    "session": {"session_id": "sid-r400", "app_id": "kdna-work"},
                },
            )
        if request.url.path.endswith("/app/token"):
            return httpx.Response(
                200,
                json={"access_token": "acc-r400", "refresh_token": secret_refresh, "expires_in": 3600},
            )
        call_count["refresh"] += 1
        return httpx.Response(
            400,
            json={"error": "unknown_app", "message": f"bad refresh {secret_refresh}"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(wall.httpx, "post", client.post)
        monkeypatch.setattr(wall.httpx, "get", client.get)
        attempt = wall.begin_login("overseas")
        assert wall.complete_login("c", attempt["state"])["ok"] is True
        stored = wall.WallVault().load()
        assert stored is not None
        stored["expires_at"] = 1
        wall.WallVault().save(stored)
        res = wall.refresh()

    assert call_count["refresh"] == 1
    assert res["ok"] is False
    assert res["error"] == "account_unreachable"
    assert res["diagnostic"]["diagnostic_code"] == "account_app_unregistered_or_disabled"
    assert res["diagnostic"]["gateway_error"] == "unknown_app"
    assert secret_refresh not in json.dumps(res, ensure_ascii=False)


def test_offline_session_fail_closed_security_matrix(
    isolated_wall: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    priv_active, jwk_active = _make_ed25519_key("kid-active")
    priv_unknown, _ = _make_ed25519_key("kid-unknown")
    priv_inactive, jwk_inactive = _make_ed25519_key("kid-inactive")
    priv_retired, jwk_retired = _make_ed25519_key("kid-retired")
    issuer = "https://account.aikdna.cn"

    pins_path = isolated_wall / "pins-matrix.json"
    pins_path.write_text(
        json.dumps(
            {
                "domestic": {
                    "issuer": issuer,
                    "keys": [
                        jwk_active,
                        {**jwk_inactive, "active": False},
                        {**jwk_retired, "status": "retired"},
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(offline_session.PIN_ENV, str(pins_path))

    def check_rejected(receipt: str, expected_code: str, *, now: float = NOW_TS + 5, sid: str = "sid-001"):
        with pytest.raises(offline_session.OfflineSessionError) as exc:
            offline_session.verify(
                receipt,
                region="domestic",
                issuer=issuer,
                subject="usr-001",
                app_id="kdna-work",
                session_id=sid,
                now=now,
            )
        assert str(exc.value) == "offline_session_invalid"
        assert exc.value.diagnostic_code == expected_code

    # Unknown kid
    check_rejected(
        _sign_receipt(priv_unknown, kid="kid-unknown", region="domestic", issuer=issuer),
        "offline_pin_kid_unknown",
    )
    # Inactive / retired kids
    check_rejected(
        _sign_receipt(priv_inactive, kid="kid-inactive", region="domestic", issuer=issuer),
        "offline_pin_kid_revoked",
    )
    check_rejected(
        _sign_receipt(priv_retired, kid="kid-retired", region="domestic", issuer=issuer),
        "offline_pin_kid_revoked",
    )
    # Non kdna-offline-session+jwt typ (e.g. CN activation_receipt)
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer, typ="kdna-app-activation+jwt"),
        "offline_receipt_typ_invalid",
    )
    # Wrong aud (kdna-reader or legacy kdnawork when expecting kdna-work)
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer, app_id="kdna-reader"),
        "offline_receipt_aud_mismatch",
    )
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer, app_id="kdnawork"),
        "offline_receipt_aud_mismatch",
    )
    # Missing / whitespace sid
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer, sid=None),
        "offline_receipt_sid_missing",
    )
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer, sid="   "),
        "offline_receipt_sid_missing",
    )
    # Mismatched sid
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer, sid="sid-other"),
        "offline_receipt_sid_mismatch",
    )
    # Missing jti
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer, jti=""),
        "offline_receipt_jti_missing",
    )
    # exp - iat > 7 days MAX_GRACE
    check_rejected(
        _sign_receipt(
            priv_active,
            kid="kid-active",
            region="domestic",
            issuer=issuer,
            iat=NOW_TS,
            exp=NOW_TS + offline_session.MAX_GRACE + 1,
        ),
        "offline_receipt_grace_exceeded",
    )
    # Expired at now == exp
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer, iat=NOW_TS, exp=NOW_TS + 300),
        "offline_receipt_expired",
        now=NOW_TS + 300,
    )
    # Duplicate kid in pin array -> fail closed
    pins_path.write_text(
        json.dumps({"domestic": {"issuer": issuer, "keys": [jwk_active, jwk_active]}}),
        encoding="utf-8",
    )
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer),
        "offline_pin_kid_ambiguous",
    )
    # Mismatched map kid -> fail closed
    pins_path.write_text(
        json.dumps({"domestic": {"issuer": issuer, "keys": {"kid-active": {**jwk_active, "kid": "kid-other"}}}}),
        encoding="utf-8",
    )
    check_rejected(
        _sign_receipt(priv_active, kid="kid-active", region="domestic", issuer=issuer),
        "offline_pin_key_invalid",
    )


# --------------------------------------------------------------------------- #
# 4. scope="session_turn" protected authorization UX & fail-closed guarantees
# --------------------------------------------------------------------------- #


class _CountingProvider(ProviderClient):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append({"model": model, "messages": copy.deepcopy(messages)})
        return AssistantTurn(text="ok")

    def capabilities(self, model):
        return ModelCapabilities()


def _make_protected_fixture(tmp_path: Path):
    library = KdnaLibrary(tmp_path / "library")
    keystore = InMemoryKeyStore()
    work_root = tmp_path / "work"
    service = KdnaProtectionService(library, key_store=keystore, work_root=work_root)
    sentinel = "SESSION-TURN-PROTECTED-SENTINEL-4k8"
    created = service.create_personal(
        {
            "id": "session-turn-protected-draft",
            "title": f"Private {sentinel}",
            "summary": f"Summary {sentinel}",
            "domain": "private-work",
            "relation": "mine",
            "version": "1.0",
            "issues": [
                {
                    "id": "rule-st-1",
                    "question": f"Question {sentinel}?",
                    "judgment": f"Always enforce {sentinel}.",
                    "why": "Keep private judgment bound to explicit target.",
                    "conditions": "session first turn",
                    "source": "owner notes",
                    "answer_kind": "guidance",
                }
            ],
        },
        language="zh",
        recovery=True,
        visibility="hidden",
        label="首轮预选模型加密判断",
        now=NOW_ISO,
    )
    assert created["ok"] is True, created
    entry = created["entry"]
    spec = {
        "asset_id": created["asset_id"],
        "asset_version": created["version"],
        "judgment_ids": ["rule-st-1"],
    }
    return library, keystore, work_root, service, created, entry, spec, sentinel


def _build_auth(spec: dict[str, Any], entry: dict[str, Any], *, provider: str, model: str) -> dict[str, Any]:
    return {
        "authorized": True,
        "disclosure_acknowledged": True,
        "asset_id": spec["asset_id"],
        "asset_version": spec["asset_version"],
        "asset_sha256": entry["asset_sha256"],
        "selected_judgment_ids": list(spec["judgment_ids"]),
        "target_provider": provider,
        "target_model": model,
        "unlock_method": "device_key",
    }


@requires_cli
def test_session_turn_scope_allows_explicit_non_default_model_and_preserves_desktop_strictness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    library, _keystore, _work_root, service, created, entry, spec, sentinel = _make_protected_fixture(tmp_path)
    manager = SimpleNamespace(
        model="anthropic:claude-3-7-sonnet",
        provider=SimpleNamespace(_default="openai"),
    )
    app = FastAPI()
    register_protected_task_routes(app, manager, library=library, protection_service=service)
    client = TestClient(app)

    host_calls = 0
    real_host = service._run_host

    def spy_host(req):
        nonlocal host_calls
        host_calls += 1
        return real_host(req)

    monkeypatch.setattr(service, "_run_host", spy_host)

    # 1. Default scope ("desktop_task") keeps strict_manager=True -> rejects non-default openai:gpt-5.
    for extra in ({}, {"scope": SCOPE_DESKTOP_TASK}):
        blocked = client.post(
            "/v1/tasks/protected-authorization/verify",
            json={
                "selection": spec,
                "target_provider": "openai",
                "target_model": "gpt-5",
                "protected_authorization": _build_auth(spec, entry, provider="openai", model="gpt-5"),
                **extra,
            },
        )
        assert blocked.status_code == 400
        assert blocked.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    assert host_calls == 0

    # 2. Invalid scope fails closed.
    bad_scope = client.post(
        "/v1/tasks/protected-authorization/preview",
        json={"selection": spec, "scope": "bypass_manager", "target_provider": "openai", "target_model": "gpt-5"},
    )
    assert bad_scope.status_code == 400
    assert bad_scope.json()["code"] == "KDNA_TASK_PROTECTED_SCOPE_INVALID"
    assert host_calls == 0

    # 3. scope="session_turn" with empty / partial / malformed target fails closed on BOTH preview & verify!
    empty_targets = [
        {},
        {"target_provider": "", "target_model": ""},
        {"target_provider": "openai", "target_model": ""},
        {"target_provider": "", "target_model": "gpt-5"},
        {"target_provider": "   ", "target_model": "gpt-5"},
        {"target_provider": "openai", "target_model": "   "},
        {"target_provider": "openai", "target_model": "openai:"},
    ]
    for bad_target in empty_targets:
        prev_fail = client.post(
            "/v1/tasks/protected-authorization/preview",
            json={"selection": spec, "scope": SCOPE_SESSION_TURN, **bad_target},
        )
        assert prev_fail.status_code == 400, bad_target
        assert prev_fail.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_REQUIRED"

        ver_fail = client.post(
            "/v1/tasks/protected-authorization/verify",
            json={
                "selection": spec,
                "scope": SCOPE_SESSION_TURN,
                "protected_authorization": _build_auth(spec, entry, provider="openai", model="gpt-5"),
                **bad_target,
            },
        )
        assert ver_fail.status_code == 400, bad_target
        assert ver_fail.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_REQUIRED"
    assert host_calls == 0

    # 4. scope="session_turn" rejects conflicting provider prefix and auth-vs-request target mismatch.
    prefix_conflict = client.post(
        "/v1/tasks/protected-authorization/preview",
        json={
            "selection": spec,
            "scope": SCOPE_SESSION_TURN,
            "target_provider": "openai",
            "target_model": "anthropic:claude-3-7-sonnet",
        },
    )
    assert prefix_conflict.status_code == 400
    assert prefix_conflict.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"

    auth_mismatch = client.post(
        "/v1/tasks/protected-authorization/verify",
        json={
            "selection": spec,
            "scope": SCOPE_SESSION_TURN,
            "target_provider": "openai",
            "target_model": "gpt-5",
            "protected_authorization": _build_auth(
                spec, entry, provider="anthropic", model="claude-3-7-sonnet"
            ),
        },
    )
    assert auth_mismatch.status_code == 400
    assert auth_mismatch.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    assert host_calls == 0

    # 5. scope="session_turn" with explicit Composer target openai + gpt-5 succeeds for preview & verify!
    preview = client.post(
        "/v1/tasks/protected-authorization/preview",
        json={
            "selection": spec,
            "scope": SCOPE_SESSION_TURN,
            "target_provider": "openai",
            "target_model": "gpt-5",
        },
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["ok"] is True
    assert preview_body["scope"] == SCOPE_SESSION_TURN
    assert preview_body["target_provider"] == "openai"
    assert preview_body["target_model"] == "gpt-5"
    assert host_calls == 0  # preview never decrypts
    assert sentinel not in preview.text

    verified = client.post(
        "/v1/tasks/protected-authorization/verify",
        json={
            "selection": spec,
            "scope": SCOPE_SESSION_TURN,
            "target_provider": "openai",
            "target_model": "openai:gpt-5",
            "protected_authorization": _build_auth(spec, entry, provider="openai", model="gpt-5"),
        },
    )
    assert verified.status_code == 200, verified.text
    verified_body = verified.json()
    assert verified_body["ok"] is True
    assert verified_body["verified"] is True
    assert verified_body["scope"] == SCOPE_SESSION_TURN
    assert verified_body["protected_authorization"]["target_provider"] == "openai"
    assert verified_body["protected_authorization"]["target_model"] == "gpt-5"
    assert verified_body["protected_authorization"]["plaintext_persisted"] is False
    assert verified_body["hashes"]["format"] == HUMAN_BLOCK_FORMAT
    assert sentinel not in verified.text
    assert created["recovery_code"] not in verified.text


@requires_cli
@pytest.mark.asyncio
async def test_session_turn_verified_receipt_cannot_bypass_engine_model_enforcement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Even after scope='session_turn' preflight verifies openai:gpt-5, dispatching
    on an engine running anthropic:claude-3-7-sonnet MUST fail closed with 0 model calls."""
    library, keystore, work_root, service, _created, entry, spec, _sentinel = _make_protected_fixture(tmp_path)
    monkeypatch.setattr(
        "coworker.tools.kdna_protection.KdnaProtectionService",
        lambda lib=None, **kw: KdnaProtectionService(
            lib or library, key_store=keystore, work_root=work_root
        ),
    )

    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    manager = SessionManager(workspace=str(ws), data_dir=tmp_path / "data")
    manager._kdna_library = library
    manager.model = "anthropic:claude-3-7-sonnet"

    app = FastAPI()
    register_protected_task_routes(app, manager, library=library, protection_service=service)
    client = TestClient(app)

    auth = _build_auth(spec, entry, provider="openai", model="gpt-5")
    verified = client.post(
        "/v1/tasks/protected-authorization/verify",
        json={
            "selection": spec,
            "scope": SCOPE_SESSION_TURN,
            "target_provider": "openai",
            "target_model": "gpt-5",
            "protected_authorization": auth,
        },
    )
    assert verified.status_code == 200, verified.text

    # Engine running the default anthropic model refuses the openai:gpt-5 receipt with 0 calls!
    provider = _CountingProvider()
    mismatched_engine = build_engine(
        agent=chat_agent(),
        workspace=str(ws),
        model="anthropic:claude-3-7-sonnet",
        mode=Mode.INTERACTIVE,
        provider=provider,
    )
    mismatched_engine.work_judgment_resolver = manager.resolve_work_judgment
    with pytest.raises(KdnaTaskBindingError) as exc_info:
        async for _ in mismatched_engine.run(
            "Attempt to send with mismatched engine model",
            judgment_selection=spec,
            protected_authorization=auth,
        ):
            pass
    assert exc_info.value.code == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    assert provider.calls == []

    # Engine switched to the authorized Composer model openai:gpt-5 succeeds cleanly.
    matched_engine = build_engine(
        agent=chat_agent(),
        workspace=str(ws),
        model="openai:gpt-5",
        mode=Mode.INTERACTIVE,
        provider=provider,
    )
    matched_engine.work_judgment_resolver = manager.resolve_work_judgment
    events = [
        ev
        async for ev in matched_engine.run(
            "Run first turn with Composer-selected openai:gpt-5",
            judgment_selection=spec,
            protected_authorization=auth,
        )
    ]
    assert events
    assert len(provider.calls) == 1
    assert provider.calls[0]["model"] == "openai:gpt-5"
