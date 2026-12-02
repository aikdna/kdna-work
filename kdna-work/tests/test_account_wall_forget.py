"""Late real vault workers cannot undo explicit account intent across restart.

Only the OS keyring and gateway transport are synthetic; the production bounded
worker, PKCE callback, vault and account lifecycle functions run unchanged.
"""
import json
import threading

import httpx
import pytest

from coworker import account_wall as wall


class DelayedKeyring:
    def __init__(self):
        self.entries = {}
        self.block_next = True
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.read_error = False
        self.delete_error = False

    def get_password(self, service, account):
        if self.read_error:
            raise RuntimeError("synthetic unavailable vault")
        return self.entries.get(account)

    def set_password(self, service, account, value):
        if account == wall.WALL_ACCOUNT and self.block_next:
            self.block_next = False
            self.entered.set()
            assert self.release.wait(5)
            self.entries[account] = value
            self.finished.set()
        else:
            self.entries[account] = value

    def delete_password(self, service, account):
        if self.delete_error:
            raise RuntimeError("synthetic unavailable delete")
        self.entries.pop(account, None)


def cold_process():
    """Drop every in-memory account permission, retaining only persisted bytes."""
    wall._pending_logins.clear()
    wall._online.clear()
    wall._revoked.clear()
    wall._rescue = False
    wall._epoch = 0
    wall._intent_unavailable = False


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setenv(wall.ENV_VAULT, "keyring")
    monkeypatch.setenv(wall.ENV_KEYRING_TIMEOUT, "0.05")
    monkeypatch.setenv(wall.ENV_ENABLED, "1")
    monkeypatch.setenv(wall.ENV_BASE_URL, "https://account.test")
    monkeypatch.setattr(wall, "_pending_logins", {})
    monkeypatch.setattr(wall, "_online", {})
    monkeypatch.setattr(wall, "_revoked", set())
    monkeypatch.setattr(wall, "_epoch", 0)
    monkeypatch.setattr(wall, "_rescue", False)
    monkeypatch.setattr(wall, "_intent_unavailable", False)
    keyring = DelayedKeyring()
    monkeypatch.setattr(wall, "_import_keyring", lambda: keyring)
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.method == "GET":
            return httpx.Response(200, json={"user": {"id": "synthetic-user"},
                "session": {"session_id": "synthetic-session", "app_id": wall.APP_ID}})
        return httpx.Response(200, json={"access_token": "synthetic-access",
            "refresh_token": "synthetic-refresh", "expires_in": 3600,
            "user": {"id": "synthetic-user"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(wall.httpx, "get", client.get)
        monkeypatch.setattr(wall.httpx, "post", client.post)
        try:
            yield keyring, requests
        finally:
            keyring.release.set()
            if keyring.entered.is_set():
                assert keyring.finished.wait(2)


@pytest.mark.parametrize("action", ["cancel", "logout", "switch"])
def test_late_timed_out_write_cannot_restore_after_forget(runtime, action):
    keyring, requests = runtime
    attempt = wall.begin_login("overseas", "en")
    completed = []
    worker = threading.Thread(target=lambda: completed.append(wall.complete_login("code", attempt["state"])))
    worker.start()
    assert keyring.entered.wait(1)
    if action == "cancel":
        assert wall.cancel_login(attempt["state"])["ok"]
    worker.join(2)
    assert not worker.is_alive() and completed[0]["ok"] is False
    if action != "cancel":
        # Physical deletion waits behind the late write and times out honestly;
        # persisted deny intent must nevertheless prevent restoration.
        result = wall.logout()
        assert result["ok"] is False and result["error"] == "secure_storage_unavailable"
    if action == "switch":
        other = wall.begin_login("domestic", "zh")
        assert wall.cancel_login(other["state"])["ok"]
    keyring.release.set()
    assert keyring.finished.wait(1)
    assert wall.WALL_ACCOUNT in keyring.entries  # actual abandoned OS write landed
    cold_process()
    before = len(requests)
    assert wall.refresh()["signed_in"] is False
    assert wall.status()["signed_in"] is False
    assert len(requests) == before  # forgotten tokens never reach the gateway


def test_old_write_landing_after_new_login_cannot_restore_old_generation(runtime):
    keyring, requests = runtime
    a = wall.begin_login()
    assert wall.complete_login("a", a["state"])["ok"] is False
    assert keyring.entered.is_set()
    b = wall.begin_login()
    # B cannot report success while A still owns the OS mutation. Its expired
    # queued write must be discarded, not run after a future successful login.
    assert wall.complete_login("b", b["state"])["ok"] is False
    assert wall.status()["signed_in"] is False
    keyring.release.set()
    assert keyring.finished.wait(1)
    cold_process()
    before = len(requests)
    assert wall.refresh()["signed_in"] is False
    assert len(requests) == before
    # A new explicit login remains available after rejecting the obsolete write.
    c = wall.begin_login()
    assert wall.complete_login("c", c["state"])["ok"]
    assert wall.status()["signed_in"] is True
    cold_process()
    assert wall.refresh()["signed_in"] is True


def test_forget_with_unknown_credentials_and_failed_delete_is_durable(runtime):
    keyring, requests = runtime
    keyring.block_next = False
    a = wall.begin_login()
    assert wall.complete_login("a", a["state"])["ok"]
    keyring.read_error = keyring.delete_error = True
    assert wall.logout()["ok"] is False
    keyring.read_error = keyring.delete_error = False
    cold_process()
    before = len(requests)
    assert wall.refresh()["signed_in"] is False
    assert len(requests) == before


def test_normal_close_keeps_confirmed_login_and_intent_has_no_credentials(runtime):
    keyring, _ = runtime
    keyring.block_next = False
    a = wall.begin_login()
    assert wall.complete_login("a", a["state"])["ok"]
    cold_process()  # closing the application does not call logout
    assert wall.refresh()["signed_in"] is True
    payload = (wall.state_dir() / "wall-session.intent").read_text()
    assert "synthetic" not in payload
    assert "token" not in payload and "user" not in payload and "session_id" not in payload
    assert set(json.loads(payload)) == {"state", "generation"}


def test_failed_intent_write_never_claims_success_or_keeps_online_permission(runtime, monkeypatch):
    keyring, _ = runtime
    keyring.block_next = False
    a = wall.begin_login()
    assert wall.complete_login("a", a["state"])["ok"]
    keyring.delete_error = True

    def unavailable(*args):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(wall, "_write_intent", unavailable, raising=False)
    result = wall.logout()
    assert result["ok"] is False
    assert result["error"] == "secure_storage_unavailable"
    assert wall.status()["signed_in"] is False


def test_online_legacy_migration_and_missing_new_marker_fail_closed(runtime):
    keyring, _ = runtime
    keyring.block_next = False
    keyring.entries[wall.WALL_ACCOUNT] = json.dumps({"access_token": "legacy-access",
        "refresh_token": "legacy-refresh", "expires_at": wall._now() + 3600,
        "user_id": "synthetic-user", "account_base": "https://account.test",
        "region": "overseas", "app_id": wall.APP_ID})
    assert wall.refresh()["signed_in"] is True
    marker = wall.state_dir() / "wall-session.intent"
    assert marker.exists()
    assert "local_generation" in json.loads(keyring.entries[wall.WALL_ACCOUNT])
    marker.unlink()
    cold_process()
    assert wall.refresh()["signed_in"] is False
    # Fresh interactive login can repair missing or corrupt non-secret intent.
    marker.write_text("corrupt")
    a = wall.begin_login()
    assert wall.complete_login("a", a["state"])["ok"]


@pytest.mark.parametrize("default_location", [False, True])
def test_intent_directory_sync_retry_stays_within_existing_owned_boundary(tmp_path, monkeypatch, default_location):
    if default_location:
        monkeypatch.delenv("COWORKER_STATE_DIR", raising=False)
        monkeypatch.setattr(wall.Path, "home", classmethod(lambda cls: tmp_path))
        # Simulate state_dir's existing migration side effect before intent I/O.
        directory = tmp_path / ".kdnawork" / "state"
        directory.mkdir(parents=True)
    else:
        directory = tmp_path / "isolated" / "nested" / "state"
        monkeypatch.setenv("COWORKER_STATE_DIR", str(directory))
    visited = []

    def failed_parent_sync(path):
        visited.append(path)
        raise OSError("synthetic directory sync failure")

    monkeypatch.setattr(wall, "_sync_directory", failed_parent_sync)
    with pytest.raises(OSError):
        wall._write_intent("deny", "a" * 48)
    assert directory.is_dir()
    assert visited == [tmp_path]
    visited.clear()
    monkeypatch.setattr(wall, "_sync_directory", visited.append)
    wall._write_intent("deny", "a" * 48)
    assert visited[0] == tmp_path  # retry repeats the failed parent sync
    assert all(path == tmp_path or tmp_path in path.parents for path in visited)
    assert visited[-1] == directory
    assert (directory / "wall-session.intent").stat().st_mode & 0o777 == 0o600
