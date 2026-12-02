"""Reader-parity unified dual-region auth and offline Ed25519 activation tests.

Covers:
1. Dual-region production pins (``com-act-202611`` + ``cn-act-202611``) and pure-local
   ``<1ms`` Ed25519 verification of ``kdna-app-activation+jwt`` receipts.
2. Permanent offline validity without ``exp`` / ``sid`` (no 7-day hard expiry, no 300s
   short lease).
3. Fail-closed verification matrix: forged signature, wrong ``alg``/``typ``/``schema``,
   mismatched ``aud``/``app_id``, mismatched ``iss``/``region``, unknown/revoked/ambiguous
   ``kid``, empty pins, symlink ``activation.jws``.
4. Explicit ``wall-session.intent`` deny suppression prevents resurrection even if a
   valid ``activation.jws`` is replayed on disk after logout.
5. Locked or hung OS Keychain cannot block ``<1ms`` cold-start ``ACTIVATED_LOCAL``
   status or native login activation.
6. Downstream ``super_assistant.authenticated_subject()`` & ``snapshot()`` compatibility
   with ``ACTIVATED_LOCAL`` across domestic and overseas regions.
7. End-to-end HTTP tests for all 8 ``/v1/wall/*`` routes (tokenless & allowed while
   ``wall_enabled()`` is unauthenticated, zero secret/password/OTP/token leakage,
   428 ``step_up_required`` and CN 403 ``phone_binding_required`` passthrough).
8. Zero-heartbeat sidecar lifecycle (no 1s background poll, disconnect never interrupts
   ordinary running engines; explicit ``POST /v1/wall/logout`` interrupts only
   account-protected Super Assistant sessions).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from coworker import account_wall as wall, activation_receipt, offline_session
from coworker.server import SessionManager, create_app
from coworker.super_assistant import SuperAssistantStore, authenticated_subject, snapshot as assistant_snapshot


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


def _sign_activation(
    private_key: Ed25519PrivateKey,
    *,
    kid: str,
    region: str = "overseas",
    issuer: str = "https://account.aikdna.com",
    sub: str = "usr-act-001",
    aud: str = "kdna-work",
    app_id: str | None = None,
    jti: str = "jti-act-001",
    tier: str = "free_unlimited",
    iat: int = 1_700_000_000,
    email_masked: str | None = "a***@aikdna.test",
    did_hash: str | None = None,
    alg: str = "EdDSA",
    typ: str = activation_receipt.EXPECTED_TYP,
    schema: str = activation_receipt.EXPECTED_SCHEMA,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    header = {"alg": alg, "typ": typ, "kid": kid}
    claims: dict[str, Any] = {
        "schema": schema,
        "iss": issuer,
        "sub": sub,
        "aud": aud,
        "app_id": aud if app_id is None else app_id,
        "region": region,
        "jti": jti,
        "tier": tier,
        "iat": iat,
    }
    if email_masked is not None:
        claims["email_masked"] = email_masked
    if did_hash is not None:
        claims["did_hash"] = did_hash
    if extra_claims:
        claims.update(extra_claims)
    head_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    body_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    sig = private_key.sign(f"{head_b64}.{body_b64}".encode("ascii"))
    return f"{head_b64}.{body_b64}.{_b64url(sig)}"


@pytest.fixture
def dual_region_wall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated wall state + synthetic dual-region Ed25519 pins for domestic & overseas."""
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
    monkeypatch.delenv(activation_receipt.ACTIVATION_PIN_ENV, raising=False)
    monkeypatch.setattr(wall, "_pending_logins", {})
    monkeypatch.setattr(wall, "_online", {})
    monkeypatch.setattr(wall, "_last_offline_diagnostics", {})
    monkeypatch.setattr(wall, "_activation_email_hints", {})
    monkeypatch.setattr(wall, "_revoked", set())
    monkeypatch.setattr(wall, "_rescue", False)
    monkeypatch.setattr(wall, "_epoch", 0)
    monkeypatch.setattr(wall, "_intent_unavailable", False)
    monkeypatch.setattr(wall, "_region_cache", None)

    cn_priv, cn_jwk = _make_ed25519_key("cn-act-202611")
    com_priv, com_jwk = _make_ed25519_key("com-act-202611")
    pins_path = tmp_path / "pins.json"
    pins_path.write_text(
        json.dumps(
            {
                "domestic": {
                    "issuer": "https://account.aikdna.cn",
                    "keys": [cn_jwk],
                },
                "overseas": {
                    "issuer": "https://account.aikdna.com",
                    "keys": [com_jwk],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(offline_session.PIN_ENV, str(pins_path))
    return SimpleNamespace(
        state=state,
        pins_path=pins_path,
        cn_priv=cn_priv,
        cn_jwk=cn_jwk,
        com_priv=com_priv,
        com_jwk=com_jwk,
    )


# --------------------------------------------------------------------------- #
# 1. Production dual-region pins & pure-local <1ms Ed25519 verification
# --------------------------------------------------------------------------- #


def test_bundled_pins_contain_exact_reader_parity_dual_region_keys(monkeypatch):
    monkeypatch.delenv(offline_session.PIN_ENV, raising=False)
    monkeypatch.delenv(activation_receipt.ACTIVATION_PIN_ENV, raising=False)
    loaded = activation_receipt.pins()
    assert set(loaded.keys()) == {"domestic", "overseas"}

    assert loaded["domestic"]["issuer"] == "https://account.aikdna.cn"
    assert loaded["domestic"]["keys"] == [
        {
            "kty": "OKP",
            "crv": "Ed25519",
            "kid": "cn-act-202611",
            "alg": "EdDSA",
            "use": "sig",
            "x": "m7yTJaaB57gK8n3Uh-TtqcQQ6jALU7DdaThz86CO2j8",
        }
    ]
    assert loaded["overseas"]["issuer"] == "https://account.aikdna.com"
    assert loaded["overseas"]["keys"] == [
        {
            "kty": "OKP",
            "crv": "Ed25519",
            "kid": "com-act-202611",
            "alg": "EdDSA",
            "use": "sig",
            "x": "LcKIyiJq6CBPhKC_kzOG_qsySK1J-Jm3NwadKzDGmms",
        }
    ]

    # Forged receipts claiming production kids must fail closed on both regions.
    for region, issuer, kid in (
        ("domestic", "https://account.aikdna.cn", "cn-act-202611"),
        ("overseas", "https://account.aikdna.com", "com-act-202611"),
    ):
        forged_priv, _ = _make_ed25519_key(kid)
        forged = _sign_activation(forged_priv, kid=kid, region=region, issuer=issuer)
        with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
            activation_receipt.verify_receipt(forged, expected_region=region)
        assert exc.value.diagnostic_code == "activation_signature_invalid"


@pytest.mark.parametrize(
    "region,issuer,kid",
    [
        ("domestic", "https://account.aikdna.cn", "cn-act-202611"),
        ("overseas", "https://account.aikdna.com", "com-act-202611"),
    ],
)
def test_dual_region_activation_verifies_offline_under_1ms_without_exp_or_sid(
    dual_region_wall,
    region: str,
    issuer: str,
    kid: str,
):
    priv = dual_region_wall.cn_priv if region == "domestic" else dual_region_wall.com_priv
    # Issued years in the past, NO exp, NO sid -> permanent offline activation.
    old_iat = 1_500_000_000
    jws = _sign_activation(
        priv,
        kid=kid,
        region=region,
        issuer=issuer,
        sub=f"usr-{region}-perm",
        aud="kdna-work",
        iat=old_iat,
        email_masked=f"u***@{region}.example",
    )

    # Warm up crypto path once, then measure pure-local verify latency (<1ms budget).
    verified = activation_receipt.verify_receipt(jws)
    assert verified.region == region
    assert verified.issuer == issuer
    assert verified.sub == f"usr-{region}-perm"
    assert verified.email_masked == f"u***@{region}.example"
    assert verified.aud == "kdna-work"
    assert verified.app_id == "kdna-work"
    assert "raw_jws" not in verified.public_claims()

    samples_ms: list[float] = []
    for _ in range(25):
        t0 = time.perf_counter()
        activation_receipt.verify_receipt(jws)
        samples_ms.append((time.perf_counter() - t0) * 1000.0)
    samples_ms.sort()
    median_ms = samples_ms[len(samples_ms) // 2]
    assert median_ms < 1.0, f"expected <1ms median local Ed25519 verify, got {median_ms:.3f}ms"


def test_activation_receipt_fail_closed_security_matrix(dual_region_wall, tmp_path):
    priv_rot, jwk_rot = _make_ed25519_key("cn-act-202612")
    priv_rev, jwk_rev = _make_ed25519_key("cn-act-202501")
    priv_unknown, _ = _make_ed25519_key("cn-act-unknown")

    # Multi-kid rotation + revoked key in pins.
    dual_region_wall.pins_path.write_text(
        json.dumps(
            {
                "domestic": {
                    "issuer": "https://account.aikdna.cn",
                    "keys": [
                        dual_region_wall.cn_jwk,
                        jwk_rot,
                        {**jwk_rev, "status": "revoked"},
                    ],
                },
                "overseas": {
                    "issuer": "https://account.aikdna.com",
                    "keys": {"com-act-202611": dual_region_wall.com_jwk},
                },
            }
        ),
        encoding="utf-8",
    )

    # Active rotated kid succeeds.
    rot_jws = _sign_activation(
        priv_rot,
        kid="cn-act-202612",
        region="domestic",
        issuer="https://account.aikdna.cn",
    )
    assert activation_receipt.verify_receipt(rot_jws).kid == "cn-act-202612"

    # Forged signature (tampered payload byte).
    good_jws = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
    )
    head, body, sig = good_jws.split(".")
    bad_sig = ("A" if sig[0] != "A" else "B") + sig[1:]
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(f"{head}.{body}.{bad_sig}")
    assert exc.value.diagnostic_code == "activation_signature_invalid"

    # Wrong typ (offline_session typ rejected).
    wrong_typ = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        typ="kdna-offline-session+jwt",
    )
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(wrong_typ)
    assert exc.value.diagnostic_code == "activation_typ_invalid"

    # Wrong alg.
    wrong_alg = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        alg="HS256",
    )
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(wrong_alg)
    assert exc.value.diagnostic_code == "activation_typ_invalid"

    # Wrong schema.
    wrong_schema = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        schema="kdna.app-activation@0.9.0",
    )
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(wrong_schema)
    assert exc.value.diagnostic_code == "activation_schema_invalid"

    # Wrong aud (kdna-reader receipt cannot activate kdna-work).
    wrong_aud = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        aud="kdna-reader",
    )
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(wrong_aud)
    assert exc.value.diagnostic_code == "activation_aud_mismatch"

    # Mismatched aud vs app_id.
    split_aud = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        aud="kdna-work",
        app_id="kdna-reader",
    )
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(split_aud)
    assert exc.value.diagnostic_code == "activation_aud_mismatch"

    # Wrong iss (overseas issuer signed by domestic key).
    wrong_iss = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.com",
    )
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(wrong_iss)
    assert exc.value.diagnostic_code == "activation_issuer_mismatch"

    # Unknown kid.
    unknown = _sign_activation(
        priv_unknown,
        kid="cn-act-unknown",
        region="domestic",
        issuer="https://account.aikdna.cn",
    )
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(unknown)
    assert exc.value.diagnostic_code == "activation_pin_kid_unknown"

    # Revoked kid.
    revoked = _sign_activation(
        priv_rev,
        kid="cn-act-202501",
        region="domestic",
        issuer="https://account.aikdna.cn",
    )
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.verify_receipt(revoked)
    assert exc.value.diagnostic_code == "activation_pin_kid_revoked"

    # Symlink activation.jws fails closed without following link.
    outside = tmp_path / "outside.txt"
    outside.write_text(good_jws, encoding="utf-8")
    link = activation_receipt.activation_file_path()
    os.symlink(outside, link)
    with pytest.raises(activation_receipt.ActivationReceiptError) as exc:
        activation_receipt.read_activation_file()
    assert exc.value.diagnostic_code == "activation_file_invalid"


# --------------------------------------------------------------------------- #
# 2. Cold-start Keychain independence, 0o600 persistence & logout suppression
# --------------------------------------------------------------------------- #


def test_cold_start_ignores_locked_or_hung_keychain_and_survives_past_7_days(
    dual_region_wall,
    monkeypatch: pytest.MonkeyPatch,
):
    jws = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        sub="usr-cn-offline-forever",
        email_masked="z***@aikdna.cn",
        iat=1_700_000_000,
    )
    written = activation_receipt.write_activation_file(jws)
    assert written == dual_region_wall.state / "activation.jws"
    assert stat.S_IMODE(written.stat().st_mode) == 0o600

    # Switch to keyring mode with a Keychain stub that HANGS forever if ever touched.
    monkeypatch.delenv(wall.ENV_VAULT, raising=False)
    monkeypatch.delenv(wall.ENV_FILE_VAULT, raising=False)
    keyring_calls: list[str] = []

    class LockedHangingKeyring:
        def get_password(self, service: str, account: str):
            keyring_calls.append("get")
            time.sleep(30)
            return None

        def set_password(self, service: str, account: str, value: str):
            keyring_calls.append("set")
            raise RuntimeError("keychain locked")

        def delete_password(self, service: str, account: str):
            keyring_calls.append("delete")
            raise RuntimeError("keychain locked")

    monkeypatch.setitem(sys.modules, "keyring", LockedHangingKeyring())
    # Advance wall clock 365 days past iat (far beyond legacy 7-day grace).
    monkeypatch.setattr(wall, "_now", lambda: 1_700_000_000 + 365 * 86400)

    t0 = time.perf_counter()
    st = wall.status()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert keyring_calls == [], "Keychain must never be called when activation.jws is valid"
    assert elapsed_ms < 50.0, f"cold start status must be fast, took {elapsed_ms:.2f}ms"
    assert st["signed_in"] is True
    assert st["identity_state"] == "ACTIVATED_LOCAL"
    assert st["offline_permanent"] is True
    assert st["vault_unavailable"] is False
    assert st["user_id"] == "usr-cn-offline-forever"
    assert st["email"] == "z***@aikdna.cn"
    assert st["region"] == "domestic"
    assert st["next_check_at"] is None
    assert st["resume_check_at"] is None

    # Downstream Super Assistant subject & snapshot are 100% compatible with ACTIVATED_LOCAL.
    assert authenticated_subject() == "domestic:usr-cn-offline-forever"
    sa_store = SuperAssistantStore(dual_region_wall.state)
    snap = assistant_snapshot(sa_store, lambda subj: f"ctx-{subj}")
    assert snap["authenticated"] is True
    assert snap["context"] == "ctx-domestic:usr-cn-offline-forever"


def test_explicit_logout_deletes_activation_and_deny_intent_blocks_resurrection(
    dual_region_wall,
    monkeypatch: pytest.MonkeyPatch,
):
    jws = _sign_activation(
        dual_region_wall.com_priv,
        kid="com-act-202611",
        region="overseas",
        issuer="https://account.aikdna.com",
        sub="usr-com-logout-1",
        email_masked="o***@aikdna.com",
    )
    activation_receipt.write_activation_file(jws)
    assert wall.status()["signed_in"] is True
    assert wall.status()["identity_state"] == "ACTIVATED_LOCAL"
    assert authenticated_subject() == "usr-com-logout-1"

    out = wall.logout()
    assert out["ok"] is True
    assert out["was_signed_in"] is True
    assert not activation_receipt.activation_file_path().exists()
    intent_data = json.loads((dual_region_wall.state / "wall-session.intent").read_text(encoding="utf-8"))
    assert intent_data["state"] == "deny"
    assert wall.status()["signed_in"] is False

    # Even if a stale backup replays a valid activation.jws onto disk, deny intent MUST suppress it!
    activation_receipt.write_activation_file(jws)
    st_after_replay = wall.status()
    assert st_after_replay["signed_in"] is False
    assert st_after_replay["identity_state"] == "UNVERIFIED"
    assert st_after_replay["offline_permanent"] is False


# --------------------------------------------------------------------------- #
# 3. Full 8-endpoint /v1/wall/* Reader-parity HTTP E2E tests
# --------------------------------------------------------------------------- #


def _make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, api_token: str = "sidecar-secret-1"):
    monkeypatch.setenv("COWORKER_API_TOKEN", api_token)
    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / "data")
    app = create_app(manager)
    return TestClient(app), manager


def test_all_eight_wall_auth_routes_require_sidecar_token_and_allow_unauthenticated_wall(
    dual_region_wall,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """P1 security boundary: all 8 /v1/wall/* routes enforce X-Kdna-Work-Token (401 without)."""
    monkeypatch.setattr(
        wall.httpx,
        "get",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("offline")),
    )
    monkeypatch.setattr(
        wall.httpx,
        "post",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("offline")),
    )
    client, _ = _make_client(tmp_path, monkeypatch, api_token="sidecar-secret-1")
    auth_headers = {"X-Kdna-Work-Token": "sidecar-secret-1"}
    routes: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", "/v1/wall/resolve-region", {}),
        ("POST", "/v1/wall/password-login", {"region": "overseas", "identifier": "a@b.com", "password": "Password123"}),
        ("POST", "/v1/wall/register/precheck", {"region": "domestic", "email": "a@b.cn", "password": "Password123"}),
        ("POST", "/v1/wall/register/phone-otp/send", {"region": "domestic", "email": "a@b.cn", "phone": "13800138000"}),
        ("POST", "/v1/wall/register/email-otp/send", {"region": "overseas", "email": "a@b.com", "password": "Password123"}),
        ("POST", "/v1/wall/register/complete", {"region": "overseas", "email": "a@b.com", "password": "Password123", "code": "123456"}),
        ("POST", "/v1/wall/bind-phone/send", {"region": "domestic", "phone": "13800138000", "challenge_token": "tok-1"}),
        ("POST", "/v1/wall/bind-phone/complete", {"region": "domestic", "phone": "13800138000", "code": "123456", "challenge_token": "tok-1"}),
    ]
    with client:
        for method, path, payload in routes:
            # Missing or wrong sidecar token MUST fail closed with 401.
            if method == "GET":
                r_no_tok = client.get(path)
                r_bad_tok = client.get(path, headers={"X-Kdna-Work-Token": "wrong-token"})
                r_ok_tok = client.get(path, headers=auth_headers)
            else:
                r_no_tok = client.post(path, json=payload)
                r_bad_tok = client.post(path, json=payload, headers={"X-Kdna-Work-Token": "wrong-token"})
                r_ok_tok = client.post(path, json=payload, headers=auth_headers)
            assert r_no_tok.status_code == 401, f"{method} {path} must reject tokenless request"
            assert r_bad_tok.status_code == 401, f"{method} {path} must reject wrong token"
            # Valid sidecar token passes through login wall even while signed out (never 401/403 wall block).
            assert r_ok_tok.status_code in {200, 503}, f"{method} {path} with token returned {r_ok_tok.status_code}"


def test_resolve_region_http_ip_cache_fallback_and_sidecar_token(
    dual_region_wall,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    now_box = {"now": 1_800_000_000.0}
    monkeypatch.setattr(wall, "_now", lambda: now_box["now"])
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host in {"account.aikdna.com", "account.aikdna.cn"}:
            calls.append(str(request.url))
        if request.url.host == "account.aikdna.com":
            return httpx.Response(
                200,
                json={
                    "schema": "kdna.service-profile.v1",
                    "appId": "kdna-work",
                    "region": "cn",
                    "issuer": "https://account.aikdna.cn",
                    "locale": "zh",
                    "resolution": "network-default",
                    "country": "CN",
                    "issuedAt": "2027-01-15T07:59:00Z",
                    "expiresAt": "2027-01-15T08:05:00Z",
                },
            )
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        monkeypatch.setattr(wall.httpx, "get", http_client.get)
        client, _ = _make_client(tmp_path, monkeypatch)
        auth_headers = {"X-Kdna-Work-Token": "sidecar-secret-1"}
        with client:
            # Protected route still requires sidecar token + wall auth.
            assert client.get("/v1/sessions").status_code == 401
            # Native wall auth route requires sidecar token too.
            assert client.get("/v1/wall/resolve-region").status_code == 401

            # 1st call hits /.well-known/kdna-service-profile?app_id=kdna-work with sidecar token.
            r1 = client.get("/v1/wall/resolve-region", headers=auth_headers)
            assert r1.status_code == 200
            assert r1.json() == {"region": "domestic", "source": "ip", "country": "CN"}
            assert len(calls) == 1
            assert "/.well-known/kdna-service-profile" in calls[0]
            assert "app_id=kdna-work" in calls[0]

            # 2nd call within 5 min hits cache (0 new HTTP calls).
            now_box["now"] += 120.0
            r2 = client.get("/v1/wall/resolve-region", headers=auth_headers)
            assert r2.status_code == 200
            assert r2.json() == {"region": "domestic", "source": "cache", "country": "CN"}
            assert len(calls) == 1

            # After 5 min TTL expires, probes again; if both origins fail, falls back to local TZ.
            now_box["now"] += 301.0
            monkeypatch.setattr(
                wall.httpx,
                "get",
                lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("offline")),
            )
            monkeypatch.setenv("TZ", "America/Los_Angeles")
            r3 = client.get("/v1/wall/resolve-region", headers=auth_headers)
            assert r3.status_code == 200
            assert r3.json() == {"region": "overseas", "source": "fallback", "country": None}

            monkeypatch.setenv("TZ", "Asia/Shanghai")
            r4 = client.get("/v1/wall/resolve-region", headers=auth_headers)
            assert r4.status_code == 200
            assert r4.json() == {"region": "domestic", "source": "fallback", "country": None}


def test_password_login_http_overseas_domestic_428_403_and_zero_secret_leak(
    dual_region_wall,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    caplog.set_level(logging.DEBUG)
    password_sentinel = "UltraSecretPass!2026"
    access_sentinel = "tok-access-never-leak-8821"
    refresh_sentinel = "tok-refresh-never-leak-9932"
    upstream_leak_sentinel = "raw-provider-secret-body-7741"

    com_receipt = _sign_activation(
        dual_region_wall.com_priv,
        kid="com-act-202611",
        region="overseas",
        issuer="https://account.aikdna.com",
        sub="usr-com-pw",
        email_masked="a***@aikdna.com",
    )
    cn_receipt = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        sub="usr-cn-phone",
        email_masked="c***@aikdna.cn",
    )

    seen_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen_requests.append(
            {
                "host": request.url.host,
                "path": request.url.path,
                "app_id_header": request.headers.get("X-App-Id"),
                "body": body,
            }
        )
        if request.url.path == "/api/v1/auth/login":
            ident = body.get("email")
            if ident == "stepup@aikdna.com":
                return httpx.Response(
                    428,
                    json={"error": {"code": "step_up_required", "message": upstream_leak_sentinel}},
                )
            if ident == "legacy-cn@aikdna.cn":
                return httpx.Response(
                    403,
                    json={
                        "error": {"code": "phone_binding_required", "message": upstream_leak_sentinel},
                        "challenge_token": "chg-bind-12345",
                    },
                )
            if ident == "bad@aikdna.com":
                return httpx.Response(
                    401,
                    json={"error": {"code": "invalid_credentials", "message": upstream_leak_sentinel}},
                )
            if ident == "forged@aikdna.com":
                fake_priv, _ = _make_ed25519_key("com-act-202611")
                return httpx.Response(
                    200,
                    json={
                        "access_token": access_sentinel,
                        "refresh_token": refresh_sentinel,
                        "expires_in": 3600,
                        "activation_receipt": _sign_activation(
                            fake_priv,
                            kid="com-act-202611",
                            region="overseas",
                            issuer="https://account.aikdna.com",
                        ),
                    },
                )
            if request.url.host == "account.aikdna.cn" and ident == "13800138000":
                return httpx.Response(
                    200,
                    json={
                        "access_token": access_sentinel,
                        "refresh_token": refresh_sentinel,
                        "expires_in": 3600,
                        "activation_receipt": cn_receipt,
                        "user": {"id": "usr-cn-phone", "email_masked": "c***@aikdna.cn"},
                        "session": {"session_id": "sid-cn-1", "app_id": "kdna-work"},
                    },
                )
            if request.url.host == "account.aikdna.com" and ident == "alice@aikdna.com":
                return httpx.Response(
                    200,
                    json={
                        "access_token": access_sentinel,
                        "refresh_token": refresh_sentinel,
                        "expires_in": 3600,
                        "activation_receipt": com_receipt,
                        "user": {"id": "usr-com-pw", "email": "alice@aikdna.com"},
                        "session": {"session_id": "sid-com-1", "app_id": "kdna-work"},
                    },
                )
        if request.url.path == "/api/v1/auth/logout":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        monkeypatch.setattr(wall.httpx, "post", http_client.post)
        client, _ = _make_client(tmp_path, monkeypatch)
        auth_headers = {"X-Kdna-Work-Token": "sidecar-secret-1"}
        with client:
            # 1. 428 step_up_required passthrough (no raw upstream message leaked).
            r428 = client.post(
                "/v1/wall/password-login",
                headers=auth_headers,
                json={"region": "overseas", "identifier": "stepup@aikdna.com", "password": password_sentinel},
            )
            assert r428.status_code == 428
            assert r428.json()["code"] == "step_up_required"
            assert upstream_leak_sentinel not in r428.text
            assert password_sentinel not in r428.text

            # 2. CN 403 phone_binding_required passthrough with challenge_token.
            r403 = client.post(
                "/v1/wall/password-login",
                headers=auth_headers,
                json={"region": "domestic", "identifier": "legacy-cn@aikdna.cn", "password": password_sentinel},
            )
            assert r403.status_code == 403
            b403 = r403.json()
            assert b403["code"] == "phone_binding_required"
            assert b403["challenge_token"] == "chg-bind-12345"
            assert upstream_leak_sentinel not in r403.text

            # 3. 401 invalid_credentials never echoes raw provider error body.
            r401 = client.post(
                "/v1/wall/password-login",
                headers=auth_headers,
                json={"region": "overseas", "identifier": "bad@aikdna.com", "password": password_sentinel},
            )
            assert r401.status_code == 401
            assert r401.json()["code"] == "invalid_credentials"
            assert upstream_leak_sentinel not in r401.text

            # 4. Forged activation_receipt fails closed and does NOT write activation.jws.
            r_forged = client.post(
                "/v1/wall/password-login",
                headers=auth_headers,
                json={"region": "overseas", "identifier": "forged@aikdna.com", "password": password_sentinel},
            )
            assert r_forged.status_code == 502
            assert r_forged.json()["code"] == "activation_invalid"
            assert not activation_receipt.activation_file_path().exists()

            # 5. Overseas direct password login -> writes 0o600 activation.jws, returns ACTIVATED_LOCAL, leaks 0 secrets.
            r_ok = client.post(
                "/v1/wall/password-login",
                headers=auth_headers,
                json={"region": "overseas", "identifier": "alice@aikdna.com", "password": password_sentinel},
            )
            assert r_ok.status_code == 200
            body_ok = r_ok.json()
            assert body_ok["ok"] is True
            assert body_ok["status"]["signed_in"] is True
            assert body_ok["status"]["identity_state"] == "ACTIVATED_LOCAL"
            assert body_ok["status"]["offline_permanent"] is True
            assert body_ok["status"]["user_id"] == "usr-com-pw"
            assert body_ok["status"]["email"] == "a***@aikdna.com"
            assert body_ok["status"]["region"] == "overseas"
            assert stat.S_IMODE(activation_receipt.activation_file_path().stat().st_mode) == 0o600
            for secret in (password_sentinel, access_sentinel, refresh_sentinel, com_receipt):
                assert secret not in r_ok.text
                assert secret not in caplog.text

            # Logout calls best-effort /api/v1/auth/logout and clears activation.jws.
            r_out = client.post("/v1/wall/logout", headers=auth_headers)
            assert r_out.status_code == 200 and r_out.json()["ok"] is True
            assert any(req["path"] == "/api/v1/auth/logout" for req in seen_requests)

            # 6. Domestic phone login (+86 formatted input normalized to 11 digits) even if Keychain save fails!
            monkeypatch.setattr(wall.WallVault, "save", lambda self, d: (_ for _ in ()).throw(RuntimeError("keychain locked")))
            r_cn = client.post(
                "/v1/wall/password-login",
                headers=auth_headers,
                json={"region": "domestic", "identifier": "+86 138-0013-8000", "password": password_sentinel},
            )
            assert r_cn.status_code == 200
            body_cn = r_cn.json()
            assert body_cn["ok"] is True
            assert body_cn["status"]["signed_in"] is True
            assert body_cn["status"]["identity_state"] == "ACTIVATED_LOCAL"
            assert body_cn["status"]["offline_permanent"] is True
            assert body_cn["status"]["region"] == "domestic"
            assert body_cn["status"]["user_id"] == "usr-cn-phone"
            last_login = next(r for r in reversed(seen_requests) if r["path"] == "/api/v1/auth/login")
            assert last_login["app_id_header"] == "kdna-work"
            assert last_login["body"]["email"] == "13800138000"
            assert last_login["body"]["app_id"] == "kdna-work"


def test_dual_region_registration_and_bind_phone_http_e2e(
    dual_region_wall,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cn_reg_receipt = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        sub="usr-cn-reg-1",
        email_masked="n***@aikdna.cn",
    )
    com_reg_receipt = _sign_activation(
        dual_region_wall.com_priv,
        kid="com-act-202611",
        region="overseas",
        issuer="https://account.aikdna.com",
        sub="usr-com-reg-1",
        email_masked="g***@aikdna.com",
    )
    cn_bind_receipt = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        sub="usr-cn-bound-1",
        email_masked="l***@aikdna.cn",
    )
    seen: list[tuple[str, str, dict[str, Any]]] = []
    otp_sentinel = "654321"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((request.url.host, request.url.path, body))
        path = request.url.path
        if path == "/api/v1/auth/register/precheck":
            if body.get("email") == "taken@aikdna.cn":
                return httpx.Response(409, json={"error": {"code": "email_already_registered"}})
            return httpx.Response(200, json={"ok": True})
        if path == "/api/v1/auth/register/phone-otp/send":
            if body.get("phone") == "13900139999":
                return httpx.Response(428, json={"error": {"code": "step_up_required"}})
            return httpx.Response(200, json={"ok": True, "cooldown_seconds": 60, "phone_masked": "139****9000"})
        if path == "/api/v1/auth/register/email-otp/send":
            if body.get("email") == "stepup@aikdna.com":
                return httpx.Response(428, json={"error": {"code": "step_up_required"}})
            return httpx.Response(200, json={"ok": True, "cooldown_seconds": 45, "email_masked": "g***@aikdna.com"})
        if path == "/api/v1/auth/register/complete":
            if request.url.host == "account.aikdna.cn":
                return httpx.Response(
                    201,
                    json={
                        "access_token": "cn-reg-acc",
                        "refresh_token": "cn-reg-ref",
                        "expires_in": 3600,
                        "activation_receipt": cn_reg_receipt,
                    },
                )
            return httpx.Response(
                201,
                json={
                    "access_token": "com-reg-acc",
                    "refresh_token": "com-reg-ref",
                    "expires_in": 3600,
                    "activation_receipt": com_reg_receipt,
                },
            )
        if path == "/api/v1/auth/bind-phone/send":
            return httpx.Response(200, json={"ok": True, "cooldown_seconds": 60, "phone_masked": "137****7000"})
        if path == "/api/v1/auth/bind-phone/complete":
            # Mirror Reader's tokenless bind-phone/complete -> automatic password_login follow-up.
            return httpx.Response(200, json={"ok": True})
        if path == "/api/v1/auth/login":
            return httpx.Response(
                200,
                json={
                    "access_token": "cn-bind-acc",
                    "refresh_token": "cn-bind-ref",
                    "expires_in": 3600,
                    "activation_receipt": cn_bind_receipt,
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        monkeypatch.setattr(wall.httpx, "post", http_client.post)
        client, _ = _make_client(tmp_path, monkeypatch)
        auth_headers = {"X-Kdna-Work-Token": "sidecar-secret-1"}
        with client:
            # --- Domestic 2-step SMS registration ---
            r_taken = client.post(
                "/v1/wall/register/precheck",
                headers=auth_headers,
                json={"region": "domestic", "email": "taken@aikdna.cn", "password": "StrongPassword123"},
            )
            assert r_taken.status_code == 409 and r_taken.json()["code"] == "email_taken"

            r_pre = client.post(
                "/v1/wall/register/precheck",
                headers=auth_headers,
                json={"region": "domestic", "email": "new@aikdna.cn", "password": "StrongPassword123", "marketing_opt_in": False},
            )
            assert r_pre.status_code == 200 and r_pre.json() == {"ok": True}

            r_sms_428 = client.post(
                "/v1/wall/register/phone-otp/send",
                headers=auth_headers,
                json={"region": "domestic", "email": "new@aikdna.cn", "phone": "13900139999"},
            )
            assert r_sms_428.status_code == 428 and r_sms_428.json()["code"] == "step_up_required"

            r_sms = client.post(
                "/v1/wall/register/phone-otp/send",
                headers=auth_headers,
                json={"region": "domestic", "email": "new@aikdna.cn", "phone": "+86 139 0013 9000"},
            )
            assert r_sms.status_code == 200
            assert r_sms.json()["ok"] is True
            assert r_sms.json()["cooldown_seconds"] == 60

            r_cn_done = client.post(
                "/v1/wall/register/complete",
                headers=auth_headers,
                json={
                    "region": "domestic",
                    "email": "new@aikdna.cn",
                    "password": "StrongPassword123",
                    "phone": "+86 139 0013 9000",
                    "code": otp_sentinel,
                    "marketing_opt_in": False,
                },
            )
            assert r_cn_done.status_code == 200
            assert r_cn_done.json()["ok"] is True
            assert r_cn_done.json()["status"]["identity_state"] == "ACTIVATED_LOCAL"
            assert r_cn_done.json()["status"]["region"] == "domestic"
            assert r_cn_done.json()["status"]["user_id"] == "usr-cn-reg-1"
            assert otp_sentinel not in r_cn_done.text

            # --- Overseas 2-step email OTP registration (including lang="en" forwarding) ---
            r_email_428 = client.post(
                "/v1/wall/register/email-otp/send",
                headers=auth_headers,
                json={"region": "overseas", "email": "stepup@aikdna.com", "password": "StrongPassword123"},
            )
            assert r_email_428.status_code == 428 and r_email_428.json()["code"] == "step_up_required"

            r_email = client.post(
                "/v1/wall/register/email-otp/send",
                headers=auth_headers,
                json={
                    "region": "overseas",
                    "email": "global@aikdna.com",
                    "password": "StrongPassword123",
                    "marketing_opt_in": False,
                    "lang": "en",
                },
            )
            assert r_email.status_code == 200
            assert r_email.json()["ok"] is True
            assert r_email.json()["cooldown_seconds"] == 45
            email_send_req = next(b for _h, p, b in seen if p == "/api/v1/auth/register/email-otp/send" and b.get("email") == "global@aikdna.com")
            assert email_send_req["product_updates_opt_in"] is False
            assert email_send_req["locale"] == "en"

            r_com_done = client.post(
                "/v1/wall/register/complete",
                headers=auth_headers,
                json={
                    "region": "overseas",
                    "email": "global@aikdna.com",
                    "password": "StrongPassword123",
                    "code": otp_sentinel,
                    "marketing_opt_in": False,
                    "lang": "en",
                },
            )
            assert r_com_done.status_code == 200
            assert r_com_done.json()["status"]["identity_state"] == "ACTIVATED_LOCAL"
            assert r_com_done.json()["status"]["region"] == "overseas"
            assert r_com_done.json()["status"]["user_id"] == "usr-com-reg-1"

            # --- Domestic legacy bind-phone send & complete ---
            r_bp_send = client.post(
                "/v1/wall/bind-phone/send",
                headers=auth_headers,
                json={
                    "region": "domestic",
                    "email": "legacy@aikdna.cn",
                    "password": "OldPassword123",
                    "phone": "13700137000",
                    "challenge_token": "chg-bind-99",
                },
            )
            assert r_bp_send.status_code == 200 and r_bp_send.json()["ok"] is True
            assert r_bp_send.json()["cooldown_seconds"] == 60

            r_bp_done = client.post(
                "/v1/wall/bind-phone/complete",
                headers=auth_headers,
                json={
                    "region": "domestic",
                    "email": "legacy@aikdna.cn",
                    "password": "OldPassword123",
                    "phone": "13700137000",
                    "code": otp_sentinel,
                    "challenge_token": "chg-bind-99",
                },
            )
            assert r_bp_done.status_code == 200
            assert r_bp_done.json()["ok"] is True
            assert r_bp_done.json()["status"]["identity_state"] == "ACTIVATED_LOCAL"
            assert r_bp_done.json()["status"]["user_id"] == "usr-cn-bound-1"


# --------------------------------------------------------------------------- #
# 4. Zero-heartbeat sidecar lifecycle (RL-04): disconnect never interrupts tasks
# --------------------------------------------------------------------------- #


def test_sidecar_disconnect_never_interrupts_local_tasks_and_logout_interrupts_only_assistant(
    dual_region_wall,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    jws = _sign_activation(
        dual_region_wall.com_priv,
        kid="com-act-202611",
        region="overseas",
        issuer="https://account.aikdna.com",
        sub="usr-zero-hb",
        email_masked="h***@aikdna.com",
    )
    activation_receipt.write_activation_file(jws)

    outbound_calls: list[str] = []

    def _fail_get(url, *a, **k):
        if "account.aikdna." in str(url):
            outbound_calls.append(f"GET {url}")
        raise httpx.ConnectError("offline")

    def _fail_post(url, *a, **k):
        if "account.aikdna." in str(url):
            outbound_calls.append(f"POST {url}")
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(wall.httpx, "get", _fail_get)
    monkeypatch.setattr(wall.httpx, "post", _fail_post)

    client, manager = _make_client(tmp_path, monkeypatch, api_token="zero-hb-token")
    headers = {"X-Kdna-Work-Token": "zero-hb-token"}
    ordinary_engine = SimpleNamespace(assistant_id="", request_interrupt=Mock())
    assistant_engine = SimpleNamespace(assistant_id="sa-protected-1", request_interrupt=Mock())

    with client:
        # Establish Super Assistant context and attach both ordinary + assistant engines.
        sa_status = client.get("/v1/super-assistant", headers=headers)
        assert sa_status.status_code == 200 and sa_status.json()["authenticated"] is True
        manager._engines["ordinary-sess"] = ordinary_engine
        manager._engines["assistant-sess"] = assistant_engine

        # Wait >1.2s while offline (and even if wall.status() briefly went signed_in=False
        # without explicit logout, there is no 1s background watcher killing local tasks).
        time.sleep(1.25)
        assert outbound_calls == [], f"RL-04 zero-heartbeat violated: {outbound_calls}"
        ordinary_engine.request_interrupt.assert_not_called()
        assistant_engine.request_interrupt.assert_not_called()

        # Explicit POST /v1/wall/logout interrupts ONLY the account-protected assistant session.
        logout_resp = client.post("/v1/wall/logout", headers=headers)
        assert logout_resp.status_code == 200 and logout_resp.json()["ok"] is True
        assistant_engine.request_interrupt.assert_called_once()
        ordinary_engine.request_interrupt.assert_not_called()


def test_pkce_complete_login_and_refresh_persist_activation_receipt_and_survive_offline(
    dual_region_wall,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv(wall.ENV_ACCOUNT_CONTRACT, "pure_kdna")
    act_1 = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        sub="usr-pkce-cn-1",
        jti="jti-pkce-1",
        email_masked="p***@aikdna.cn",
    )
    act_2 = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        sub="usr-pkce-cn-1",
        jti="jti-pkce-2",
        email_masked="p***@aikdna.cn",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/me":
            return httpx.Response(
                200,
                json={
                    "user": {"id": "usr-pkce-cn-1", "email": "pkce@aikdna.cn"},
                    "session": {"session_id": "sid-pkce-1", "app_id": "kdna-work"},
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/app/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "pkce-acc-1",
                    "refresh_token": "pkce-ref-1",
                    "expires_in": 3600,
                    "activation_receipt": act_1,
                    "user": {"id": "usr-pkce-cn-1"},
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/auth/refresh":
            return httpx.Response(
                200,
                json={
                    "access_token": "pkce-acc-2",
                    "refresh_token": "pkce-ref-2",
                    "expires_in": 3600,
                    "activation_receipt": act_2,
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        monkeypatch.setattr(wall.httpx, "post", http_client.post)
        monkeypatch.setattr(wall.httpx, "get", http_client.get)

        attempt = wall.begin_login("domestic", "zh")
        assert attempt["ok"] is True
        done = wall.complete_login("pkce-code", attempt["state"])
        assert done["ok"] is True
        assert done["status"]["identity_state"] == "ACTIVATED_LOCAL"
        assert done["status"]["offline_permanent"] is True
        assert activation_receipt.read_activation_file() == act_1

        # Manual refresh rotates activation.jws to act_2.
        stored = wall.WallVault().load()
        assert stored is not None
        stored["expires_at"] = 1
        wall.WallVault().save(stored)
        refreshed = wall.refresh("manual")
        assert refreshed["ok"] is True and refreshed["signed_in"] is True
        assert activation_receipt.read_activation_file() == act_2

        # Going completely offline never downgrades ACTIVATED_LOCAL.
        monkeypatch.setattr(
            wall.httpx,
            "get",
            lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("offline")),
        )
        monkeypatch.setattr(
            wall.httpx,
            "post",
            lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("offline")),
        )
        wall._online.clear()
        st = wall.status()
        assert st["signed_in"] is True
        assert st["identity_state"] == "ACTIVATED_LOCAL"
        assert st["offline_permanent"] is True


def test_activation_expected_app_id_parity_across_source_legacy_and_explicit_override(
    dual_region_wall,
    monkeypatch: pytest.MonkeyPatch,
):
    """Unified Pure KDNA contract verifies aud='kdna-work' in both source & packaged builds."""
    monkeypatch.delenv(wall.ENV_ACCOUNT_APP_ID, raising=False)
    monkeypatch.delenv(wall.ENV_ACCOUNT_CONTRACT, raising=False)

    # 1. Source/unset contract verifies aud="kdna-work".
    jws = _sign_activation(
        dual_region_wall.com_priv,
        kid="com-act-202611",
        region="overseas",
        issuer="https://account.aikdna.com",
        sub="usr-kdna-work",
        aud="kdna-work",
        app_id="kdna-work",
    )
    activation_receipt.write_activation_file(jws)
    st = wall.status()
    assert st["signed_in"] is True
    assert st["identity_state"] == "ACTIVATED_LOCAL"
    assert st["user_id"] == "usr-kdna-work"

    # 2. Domestic pure_kdna receipt verifies aud="kdna-work".
    monkeypatch.setenv(wall.ENV_ACCOUNT_CONTRACT, "pure_kdna")
    jws_std = _sign_activation(
        dual_region_wall.cn_priv,
        kid="cn-act-202611",
        region="domestic",
        issuer="https://account.aikdna.cn",
        sub="usr-domestic-native",
        aud="kdna-work",
        app_id="kdna-work",
    )
    activation_receipt.write_activation_file(jws_std)
    st_std = wall.status()
    assert st_std["signed_in"] is True
    assert st_std["identity_state"] == "ACTIVATED_LOCAL"
    assert st_std["user_id"] == "usr-domestic-native"

    # 3. Explicit KDNA_ACCOUNT_APP_ID override fails closed for mismatched aud.
    monkeypatch.setenv(wall.ENV_ACCOUNT_APP_ID, "custom-work-app")
    st_mismatch = wall.status()
    assert st_mismatch["signed_in"] is False
    assert st_mismatch["offline_diagnostic"]["diagnostic_code"] == "activation_aud_mismatch"


def test_native_activation_persist_error_returns_503_and_logout_invalidates_assistant_on_keychain_failure(
    dual_region_wall,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """P2-3: structured 503 on disk/symlink persist failure + assistant invalidation even if Keychain clear fails."""
    com_receipt = _sign_activation(
        dual_region_wall.com_priv,
        kid="com-act-202611",
        region="overseas",
        issuer="https://account.aikdna.com",
        sub="usr-p2-3",
        email_masked="p***@aikdna.com",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(
                200,
                json={
                    "access_token": "acc-p2-3",
                    "refresh_token": "ref-p2-3",
                    "expires_in": 3600,
                    "activation_receipt": com_receipt,
                    "user": {"id": "usr-p2-3", "email": "p23@aikdna.com"},
                },
            )
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        monkeypatch.setattr(wall.httpx, "post", http_client.post)
        client, manager = _make_client(tmp_path, monkeypatch, api_token="p23-token")
        auth_headers = {"X-Kdna-Work-Token": "p23-token"}
        with client:
            # Part A: activation.jws replaced with a symlink -> _store_activation_verified fails -> clean 503 (never 500).
            decoy = tmp_path / "decoy-target.txt"
            decoy.write_text("decoy", encoding="utf-8")
            activation_receipt.activation_file_path().symlink_to(decoy)
            r503 = client.post(
                "/v1/wall/password-login",
                headers=auth_headers,
                json={"region": "overseas", "identifier": "p23@aikdna.com", "password": "Password123"},
            )
            assert r503.status_code == 503
            assert r503.json()["ok"] is False
            assert r503.json()["code"] == "service_unavailable"
            activation_receipt.activation_file_path().unlink()

            # Part B: sign in cleanly, attach a protected assistant engine, then simulate logout where
            # deny intent succeeds (signed_in becomes False) while legacy WallVault.clear() fails (ok=False).
            r_ok = client.post(
                "/v1/wall/password-login",
                headers=auth_headers,
                json={"region": "overseas", "identifier": "p23@aikdna.com", "password": "Password123"},
            )
            assert r_ok.status_code == 200
            sa = client.get("/v1/super-assistant", headers=auth_headers)
            assert sa.status_code == 200 and sa.json()["authenticated"] is True

            assistant_engine = SimpleNamespace(assistant_id="sa-p23", request_interrupt=Mock())
            ordinary_engine = SimpleNamespace(assistant_id="", request_interrupt=Mock())
            manager._engines["sa-sess"] = assistant_engine
            manager._engines["ord-sess"] = ordinary_engine

            # Simulate WallVault having a legacy session whose clear() fails/times out while deny intent succeeds.
            monkeypatch.setattr(
                wall.WallVault,
                "_read_stored",
                lambda self: wall.VaultRead(session={"access_token": "legacy-tok", "region": "overseas"}),
            )
            monkeypatch.setattr(wall.WallVault, "clear", lambda self: False)

            r_out = client.post("/v1/wall/logout", headers=auth_headers)
            assert r_out.status_code == 200
            assert r_out.json()["ok"] is False
            assert wall.status()["signed_in"] is False
            # Even though ok=False, status is signed_out so app.py MUST immediately invalidate & interrupt assistant!
            assistant_engine.request_interrupt.assert_called_once()
            ordinary_engine.request_interrupt.assert_not_called()
