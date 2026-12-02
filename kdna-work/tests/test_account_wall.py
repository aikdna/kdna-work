"""kdnawork login wall — client-side PKCE flow (overseas account gateway §2.2).

Hermetic: the token vault runs in ``file`` mode under the tmp state dir and the
gateway HTTP calls go through an httpx ``MockTransport``. Never touches the
real account.aikdna.com.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from coworker import account_wall
from coworker.account_wall import WallVault, account_base_url


@pytest.fixture
def wall(tmp_path, monkeypatch):
    """File-vault wall isolated from any real keyring / gateway."""
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.delenv("COWORKER_PORT", raising=False)
    monkeypatch.setenv(account_wall.ENV_VAULT, "file")
    monkeypatch.setenv(account_wall.ENV_FILE_VAULT, str(state / "wall-session.json"))
    monkeypatch.setenv(account_wall.ENV_BASE_URL, "https://account.test")
    monkeypatch.setenv(account_wall.ENV_ENABLED, "1")
    monkeypatch.setattr(account_wall, "_pending_logins", {})
    monkeypatch.setattr(account_wall, "_intent_unavailable", False)
    return state


def _fake_gateway(monkeypatch, *, token_ok=True):
    """Stub httpx.post for the two gateway calls (app/token, auth/refresh,
    auth/logout) via MockTransport."""
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        captured.append({"path": request.url.path, "body": body})
        if request.url.path.endswith("/api/v1/app/token") and token_ok:
            return httpx.Response(
                200,
                json={
                    "access_token": "wall_access_1",
                    "refresh_token": "wall_refresh_1",
                    "expires_in": 3600,
                    "user": {"id": "usr_wall", "email": "rohit@example.com"},
                },
            )
        if request.url.path.endswith("/api/v1/auth/refresh") and token_ok:
            return httpx.Response(
                200,
                json={
                    "access_token": "wall_access_2",
                    "refresh_token": "wall_refresh_2",
                    "expires_in": 3600,
                },
            )
        if request.url.path.endswith("/api/v1/auth/logout"):
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(401, json={"error": "invalid"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(account_wall.httpx, "post", client.post)
    def verified(request):
        return httpx.Response(200 if token_ok else 401, json={"user": {"id": "usr_wall", "email": "rohit@example.com"}, "session": {"session_id": "synthetic-session", "app_id": "kdna-work"}})
    verify_client = httpx.Client(transport=httpx.MockTransport(verified))
    monkeypatch.setattr(account_wall.httpx, "get", verify_client.get)
    return captured


def test_wall_off_by_default():
    """Both source and packaged runs default to optional-login local-first mode."""
    assert account_wall.wall_enabled() is False
    assert account_wall.wall_required() is False
    assert account_wall.auth_mode() == account_wall.AUTH_MODE_OPTIONAL
    assert account_wall.auth_available() is True
    assert account_wall.cloud_signin_enabled() is False


def test_wall_optional_by_default_when_packaged(monkeypatch):
    """Packaged release builds (sys.frozen set) also default to optional-login local mode."""
    monkeypatch.delenv(account_wall.ENV_ENABLED, raising=False)
    monkeypatch.delenv(account_wall.ENV_AUTH_MODE, raising=False)
    monkeypatch.delenv(account_wall.ENV_CLOUD_SIGNIN_ENABLED, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert account_wall.auth_mode() == account_wall.AUTH_MODE_OPTIONAL
    assert account_wall.wall_required() is False
    assert account_wall.wall_enabled() is False
    assert account_wall.auth_available() is True
    assert account_wall.cloud_signin_enabled() is False


def test_wall_explicit_env_overrides_packaged_default(monkeypatch):
    """Explicit KDNWORK_WALL_ENABLED / KDNWORK_AUTH_MODE always win over defaults."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv(account_wall.ENV_ENABLED, "0")
    assert account_wall.wall_enabled() is False
    monkeypatch.setenv(account_wall.ENV_ENABLED, "1")
    assert account_wall.wall_enabled() is True
    assert account_wall.cloud_signin_enabled() is True
    monkeypatch.setenv(account_wall.ENV_AUTH_MODE, "disabled")
    assert account_wall.wall_enabled() is False
    assert account_wall.auth_available() is False
    assert account_wall.cloud_signin_enabled() is False


def test_begin_login_builds_gateway_authorize_url(wall):
    out = account_wall.begin_login()
    assert out["ok"]
    url = out["authorize_url"]
    assert url.startswith("https://account.test/app/authorize?")
    assert "app_id=kdna-work" in url
    assert "code_challenge_method=S256" in url
    assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A8765%2Faccount%2Fcallback" in url
    assert "code_challenge=" in url and "state=" in url
    assert "screen" not in parse_qs(urlsplit(url).query)
    # The pending attempt is registered under the state.
    assert out["state"] in account_wall._pending_logins


def test_signup_screen_is_kept_in_the_bound_gateway_authorize_url(wall):
    out = account_wall.begin_login("overseas", "en", screen="signup")
    assert out["ok"]
    url = urlsplit(out["authorize_url"])
    params = parse_qs(url.query)
    assert url.netloc == "account.test"
    assert params["screen"] == ["signup"]
    assert params["lang"] == ["en"]
    assert params["code_challenge_method"] == ["S256"]
    assert account_wall.browser_destination("authorize", attempt_id=out["attempt_id"])["url"] == out["authorize_url"]

    invalid = account_wall.begin_login("overseas", "en", screen={})
    assert invalid == {"ok": False, "error": "invalid_login_options"}
    assert out["attempt_id"] in account_wall._pending_logins


def test_complete_login_exchanges_and_stores_tokens(wall, monkeypatch):
    _fake_gateway(monkeypatch)
    out = account_wall.begin_login()
    done = account_wall.complete_login("code_1", out["state"])
    assert done["ok"], done
    assert done["session"]["email"] == "rohit@example.com"

    session = WallVault().load()
    assert session["access_token"] == "wall_access_1"
    assert session["refresh_token"] == "wall_refresh_1"
    assert session["user_id"] == "usr_wall"

    # Status reflects the stored session (offline-safe, no network).
    status = account_wall.status()
    assert status["signed_in"] is True
    assert status["enabled"] is True
    assert status["email"] == "rohit@example.com"


def test_complete_login_rejects_unknown_or_expired_state(wall, monkeypatch):
    _fake_gateway(monkeypatch)
    done = account_wall.complete_login("code_x", "never-issued-state")
    assert not done["ok"]
    assert "expired" in done["error"]


def test_complete_login_surfaces_vault_failure(wall, monkeypatch):
    """Vault save raising (no keyring backend / keychain denied) must return
    ok=False — never raise across the loopback route as a raw 500."""
    _fake_gateway(monkeypatch)

    def boom(self, data):
        raise RuntimeError("no recommended backend")

    monkeypatch.setattr(WallVault, "save", boom)
    out = account_wall.begin_login()
    done = account_wall.complete_login("code_1", out["state"])
    assert not done["ok"]
    assert done["error"] == "secure_storage_unavailable"


def test_status_offline_signed_out(wall):
    status = account_wall.status()
    assert status["signed_in"] is False
    assert status["offline"] is True
    assert status["enabled"] is True


def test_refresh_rotates_tokens(wall, monkeypatch):
    _fake_gateway(monkeypatch)
    out = account_wall.begin_login()
    account_wall.complete_login("code_1", out["state"])

    session = WallVault().load()
    session["expires_at"] = 1
    WallVault().save(session)
    r = account_wall.refresh()
    assert r["ok"] and r["refreshed"] and r["signed_in"]
    session = WallVault().load()
    assert session["access_token"] == "wall_access_2"
    assert session["refresh_token"] == "wall_refresh_2"


def test_refresh_keeps_local_session_when_gateway_unreachable(wall, monkeypatch):
    _fake_gateway(monkeypatch)
    out = account_wall.begin_login()
    account_wall.complete_login("code_1", out["state"])

    def boom(*a, **k):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(account_wall.httpx, "get", boom)
    r = account_wall.refresh()
    # Unverified cache is preserved for retry, but cannot establish offline identity.
    assert not r["ok"] and not r["signed_in"] and r["offline"]
    assert WallVault().load()["access_token"] == "wall_access_1"


def test_refresh_clears_session_when_gateway_revokes(wall, monkeypatch):
    _fake_gateway(monkeypatch, token_ok=False)  # refresh → 401
    out = account_wall.begin_login()
    account_wall.complete_login("code_1", out["state"])
    r = account_wall.refresh()
    assert not r["ok"] and not r["signed_in"]
    assert WallVault().load() is None


def test_logout_revokes_and_clears(wall, monkeypatch):
    captured = _fake_gateway(monkeypatch)
    out = account_wall.begin_login()
    account_wall.complete_login("code_1", out["state"])

    r = account_wall.logout()
    assert r["ok"] and r["was_signed_in"]
    assert WallVault().load() is None
    assert any(c["path"].endswith("/api/v1/auth/logout") for c in captured)


def test_account_base_url_env_override(monkeypatch):
    monkeypatch.setenv(account_wall.ENV_BASE_URL, "https://staging.account.test")
    assert account_base_url() == "https://staging.account.test"


def test_failed_local_signout_does_not_report_success(wall, monkeypatch):
    monkeypatch.setattr(WallVault, "clear", lambda self: False)
    result = account_wall.logout()
    assert result["ok"] is False
    assert result["vault_unavailable"] is True


def test_access_expired_flag(wall):
    session = {
        "access_token": "tok",
        "refresh_token": "rf",
        "expires_in": 3600,
        "expires_at": time.time() - 60,  # expired locally
        "user_id": "u",
        "email": "e@x.com",
    }
    WallVault().save(session)
    status = account_wall.status()
    assert status["signed_in"] is False  # unsigned cache never grants offline use
    assert status["access_expired"] is True


# -- bounded OS-secure-storage I/O (stuck Keychain / headless) ------------------
#
# Field bug (2026-09-16): in a headless context macOS Keychain blocks inside
# ``keyring.get_password`` with NO answer, so ``GET /v1/wall/status`` stayed
# pending forever and the GUI's startup gate (and the visual harness's
# networkidle wait) hung. These tests inject a keyring stub — no real Keychain
# is ever touched — and pin the contract: bounded return, honest degradation,
# never a fabricated session.
#
# The repo-wide ``_isolated_state_dir`` fixture forces the FILE vault, so the
# keyring branch these tests cover was previously unexercised.


class _StubKeyring:
    """Injectable keyring module stub (records calls; can hang or raise)."""

    def __init__(self, *, stored: str | None = None) -> None:
        self.stored = stored
        self.hang_read = False
        self.hang_write = False
        self.hang_delete = False
        self.raise_read: BaseException | None = None
        # Parked stub calls hold on this event; the fixture always releases it so
        # no worker thread outlives its test.
        self.release = threading.Event()
        self.calls: list[str] = []

    def get_password(self, service: str, account: str):
        self.calls.append("get")
        if self.raise_read is not None:
            raise self.raise_read
        if self.hang_read:
            self.release.wait(30)
        return self.stored

    def set_password(self, service: str, account: str, value: str) -> None:
        self.calls.append("set")
        if self.hang_write:
            self.release.wait(30)
        self.stored = value

    def delete_password(self, service: str, account: str) -> None:
        self.calls.append("delete")
        if self.hang_delete:
            self.release.wait(30)
        self.stored = None


@pytest.fixture
def keyring_wall(monkeypatch):
    """Wall in keyring mode with an injected stub (never the real Keychain)."""
    monkeypatch.delenv(account_wall.ENV_VAULT, raising=False)
    monkeypatch.delenv(account_wall.ENV_FILE_VAULT, raising=False)
    monkeypatch.setenv(account_wall.ENV_BASE_URL, "https://account.test")
    monkeypatch.setenv(account_wall.ENV_ENABLED, "1")
    monkeypatch.setattr(account_wall, "_pending_logins", {})
    monkeypatch.setattr(account_wall, "_intent_unavailable", False)
    stub = _StubKeyring()
    monkeypatch.setitem(sys.modules, "keyring", stub)
    try:
        yield stub
    finally:
        stub.release.set()


def _stored_session(**overrides) -> str:
    session = {
        "access_token": "wall_access_1",
        "refresh_token": "wall_refresh_1",
        "expires_in": 3600,
        "expires_at": time.time() + 3600,
        "user_id": "usr_wall",
        "email": "rohit@example.com",
    }
    session.update(overrides)
    return json.dumps(session)


def test_keyring_timeout_is_env_tunable(monkeypatch):
    monotonic_default = account_wall._KEYRING_TIMEOUT_DEFAULT
    monkeypatch.delenv(account_wall.ENV_KEYRING_TIMEOUT, raising=False)
    assert account_wall.keyring_timeout() == monotonic_default
    monkeypatch.setenv(account_wall.ENV_KEYRING_TIMEOUT, "0.5")
    assert account_wall.keyring_timeout() == 0.5
    # A junk / non-positive override falls back to the default, never to 0
    # (0 would mean "give up instantly", i.e. always signed out).
    for junk in ("abc", "0", "-1"):
        monkeypatch.setenv(account_wall.ENV_KEYRING_TIMEOUT, junk)
        assert account_wall.keyring_timeout() == monotonic_default


def test_status_is_bounded_when_keyring_hangs(keyring_wall, monkeypatch):
    """A keyring read that never returns must not hang the status query: the
    handler answers, signs the user out, and says why."""
    monkeypatch.setenv(account_wall.ENV_KEYRING_TIMEOUT, "0.25")
    keyring_wall.hang_read = True

    started = time.monotonic()
    status = account_wall.status()
    elapsed = time.monotonic() - started

    assert elapsed < 3.0, f"status() must be bounded, took {elapsed:.2f}s"
    assert elapsed >= 0.2, "should wait for the deadline, not skip the read"
    # Readable-store semantics: unreadable means signed OUT, with a signal.
    assert status["signed_in"] is False
    assert status["offline"] is True
    assert status["vault_unavailable"] is True
    assert status["vault_error"] == "secure_storage_unavailable"
    assert status["user_id"] == "" and status["email"] == ""


def test_status_reports_unverified_session_when_keyring_answers(keyring_wall):
    """The keyring branch still reads a real session (happy path)."""
    keyring_wall.stored = _stored_session()
    status = account_wall.status()
    assert status["signed_in"] is False  # presence is not an identity proof
    assert status["vault_unavailable"] is False
    assert status["email"] == "rohit@example.com"
    assert status["enabled"] is True


def test_status_never_fabricates_a_session_when_keyring_raises(keyring_wall):
    """A raising backend (no keyring service / denied access) is signed out —
    never an implicit login — and is reported as unavailable."""
    keyring_wall.raise_read = RuntimeError("no recommended backend")
    status = account_wall.status()
    assert status["signed_in"] is False
    assert status["vault_unavailable"] is True
    assert status["vault_error"] == "secure_storage_unavailable"


def test_second_read_succeeds_after_keyring_recovers(keyring_wall, monkeypatch):
    """The timeout verdict is not cached: once the backend answers, the very
    next status call sees the session (no sticky signed-out state)."""
    monkeypatch.setenv(account_wall.ENV_KEYRING_TIMEOUT, "0.25")
    keyring_wall.hang_read = True
    assert account_wall.status()["vault_unavailable"] is True

    keyring_wall.hang_read = False
    keyring_wall.stored = _stored_session()
    status = account_wall.status()
    assert status["signed_in"] is False  # presence is not an identity proof
    assert status["vault_unavailable"] is False


def test_logout_survives_a_stuck_keyring(keyring_wall, monkeypatch):
    """Sign-out must not 500 (or hang) when the delete call stalls: the
    stored session may remain, so success must not be claimed."""
    _fake_gateway(monkeypatch)
    monkeypatch.setenv(account_wall.ENV_KEYRING_TIMEOUT, "0.25")
    keyring_wall.stored = _stored_session()
    keyring_wall.hang_delete = True

    started = time.monotonic()
    out = account_wall.logout()
    elapsed = time.monotonic() - started

    assert elapsed < 3.0, f"logout() must be bounded, took {elapsed:.2f}s"
    assert out["ok"] is False
    assert out["was_signed_in"] is True
    assert out["vault_unavailable"] is True


def test_complete_login_reports_stuck_keyring_write(keyring_wall, monkeypatch):
    """A stalled vault write fails the callback honestly (ok=False) instead of
    hanging the browser that is waiting on the loopback route."""
    _fake_gateway(monkeypatch)
    monkeypatch.setenv(account_wall.ENV_KEYRING_TIMEOUT, "0.25")
    keyring_wall.hang_write = True

    out = account_wall.begin_login()
    started = time.monotonic()
    done = account_wall.complete_login("code_1", out["state"])
    elapsed = time.monotonic() - started

    assert elapsed < 3.0, f"complete_login() must be bounded, took {elapsed:.2f}s"
    assert done["ok"] is False
    assert done["error"] == "secure_storage_unavailable"
