"""阶段 2 — device identity, pairing approval, device tokens and per-device revocation.

What these tests pin down, in the order the work order lists it:

* pairing is **two-sided**: a correct code alone yields no credential; the desktop's approval is
  the only thing that mints one, and a denied / expired / reused challenge is dead;
* the code and the tokens are never stored in plaintext;
* revoke kills that device's access token **and** its refresh token immediately, leaves every
  other device alone, and is re-checked per frame (no "already paired" cache);
* a frame from an unknown device, a mismatched token or a revoked device is refused with a
  machine-readable reason.

No test touches the network, a real keyring, or an Owner instance: everything here is an in-memory
or temp-directory registry.
"""

from __future__ import annotations

import json
import os
import stat

import pytest

from coworker.devices import (
    PAIRING_APPROVED,
    PAIRING_DENIED,
    STATE_REVOKED,
    DeviceAuthError,
    DeviceRegistry,
)


class Clock:
    """A hand-cranked clock so TTL behaviour is asserted, not waited for."""

    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


def _begin_and_submit(
    registry: DeviceRegistry,
    *,
    account_id: str = "",
    submit_account_id: str = "",
    device_name: str = "iPhone",
    platform: str = "ios",
    public_key: str = "pk-1",
    code: str | None = None,
):
    started = registry.begin_pairing(account_id=account_id)
    assert started["ok"], started
    submitted = registry.submit_pairing(
        pairing_id=started["pairing_id"],
        code=started["code"] if code is None else code,
        device_name=device_name,
        platform=platform,
        public_key=public_key,
        account_id=submit_account_id,
    )
    return started, submitted


def _pair(registry: DeviceRegistry, **kw):
    """One complete pairing: returns (started, device, credentials)."""
    started, submitted = _begin_and_submit(registry, **kw)
    assert submitted["ok"], submitted
    # 只有配对码拿不到 token: the device-side call never hands back a credential.
    assert submitted.get("credentials") is None
    decided = registry.decide_pairing(started["pairing_id"], approve=True)
    assert decided["ok"], decided
    return started, decided["device"], decided["credentials"]


# -- pairing must be two-sided ---------------------------------------------------
def test_a_correct_code_alone_yields_no_device_and_no_credential(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    started, submitted = _begin_and_submit(registry)

    assert submitted["ok"] is True  # the code was right ...
    assert submitted["credentials"] is None  # ... and produced nothing usable
    assert registry.list() == []  # no device exists yet
    assert [p["pairing_id"] for p in registry.pending_pairings()] == [started["pairing_id"]]


def test_approval_mints_the_device_and_its_credentials(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    _started, device, credentials = _pair(registry)

    assert device["state"] == "active"
    assert registry.get(device["device_id"]) is not None
    assert credentials["access_token"] and credentials["refresh_token"]
    assert registry.verify_access(credentials["access_token"]).device_id == device["device_id"]


def test_pairing_cannot_be_decided_before_the_device_submits(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    started = registry.begin_pairing()

    out = registry.decide_pairing(started["pairing_id"], approve=True)
    assert out["ok"] is False and out["code"] == "not_submitted"
    assert registry.list() == []


def test_denied_pairing_creates_nothing_and_the_challenge_cannot_be_reused(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    started, submitted = _begin_and_submit(registry)
    assert submitted["ok"]

    denied = registry.decide_pairing(started["pairing_id"], approve=False, reason="not mine")
    assert denied["ok"] and denied["state"] == PAIRING_DENIED
    assert registry.list() == []

    # Same challenge, same (correct) code: refused, and it grants nothing.
    again = registry.submit_pairing(
        pairing_id=started["pairing_id"], code=started["code"], device_name="iPhone"
    )
    assert again["ok"] is False and again["code"] == f"pairing_{PAIRING_DENIED}"
    assert registry.list() == []


def test_an_expired_code_is_refused(tmp_path):
    clock = Clock()
    registry = DeviceRegistry(tmp_path / "devices.json", clock=clock, pairing_ttl=300)
    started = registry.begin_pairing()
    clock.advance(301)

    out = registry.submit_pairing(pairing_id=started["pairing_id"], code=started["code"])
    assert out["ok"] is False and out["code"] == "pairing_expired"
    assert registry.pending_pairings() == []


def test_wrong_codes_are_capped_and_then_the_challenge_dies(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json", max_attempts=3)
    started = registry.begin_pairing()

    for _ in range(2):
        wrong = registry.submit_pairing(pairing_id=started["pairing_id"], code="000000")
        assert wrong["code"] == "bad_code"
    capped = registry.submit_pairing(pairing_id=started["pairing_id"], code="000000")
    assert capped["code"] == "bad_code"

    # Even the right code is now useless: the challenge was killed, not merely throttled.
    right = registry.submit_pairing(pairing_id=started["pairing_id"], code=started["code"])
    assert right["ok"] is False and right["code"] == f"pairing_{PAIRING_DENIED}"


def test_a_device_from_another_account_is_refused(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    started = registry.begin_pairing(account_id="account-1")

    out = registry.submit_pairing(
        pairing_id=started["pairing_id"],
        code=started["code"],
        device_name="Someone else's phone",
        account_id="account-2",
    )
    assert out["ok"] is False and out["code"] == "account_mismatch"
    assert registry.list() == []


# -- nothing sensitive is stored in the clear -------------------------------------
def test_code_and_tokens_are_only_stored_hashed(tmp_path):
    path = tmp_path / "devices.json"
    registry = DeviceRegistry(path)
    started = registry.begin_pairing()
    raw_after_challenge = path.read_text(encoding="utf-8")
    assert started["code"] not in raw_after_challenge

    submitted = registry.submit_pairing(
        pairing_id=started["pairing_id"], code=started["code"], device_name="iPhone"
    )
    assert submitted["ok"]
    decided = registry.decide_pairing(started["pairing_id"], approve=True)
    credentials = decided["credentials"]

    raw = path.read_text(encoding="utf-8")
    assert started["code"] not in raw
    assert credentials["access_token"] not in raw
    assert credentials["refresh_token"] not in raw
    # ... but the device itself is readable, because that is what the registry is for.
    assert decided["device"]["device_id"] in raw


def test_registry_file_is_user_only(tmp_path):
    path = tmp_path / "devices.json"
    DeviceRegistry(path).begin_pairing()
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode & 0o077 == 0, f"registry must not be group/world readable (mode {oct(mode)})"


# -- revocation is immediate and per-device --------------------------------------
def test_revoke_kills_access_and_refresh_immediately(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    _started, device, credentials = _pair(registry)
    assert registry.verify_access(credentials["access_token"]).device_id == device["device_id"]

    out = registry.revoke(device["device_id"], reason="phone lost")
    assert out["ok"] and out["device"]["state"] == STATE_REVOKED
    assert out["dropped_tokens"] == 2  # access + refresh, both gone

    with pytest.raises(DeviceAuthError) as raised:
        registry.verify_access(credentials["access_token"])
    assert raised.value.code == "device_revoked"

    # 撤销后 refresh 必须失败 —— 不能只等 access token 自然过期。
    refreshed = registry.refresh(credentials["refresh_token"])
    assert refreshed["ok"] is False and refreshed["code"] == "device_revoked"


def test_revoke_leaves_every_other_device_alone(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    _s1, device_a, creds_a = _pair(registry, device_name="iPhone", public_key="pk-a")
    _s2, device_b, creds_b = _pair(registry, device_name="iPad", public_key="pk-b")

    registry.revoke(device_a["device_id"], reason="lost")

    with pytest.raises(DeviceAuthError):
        registry.verify_access(creds_a["access_token"])
    assert registry.verify_access(creds_b["access_token"]).device_id == device_b["device_id"]
    assert registry.refresh(creds_b["refresh_token"])["ok"] is True
    assert [d.device_id for d in registry.active_devices()] == [device_b["device_id"]]


def test_revoke_is_idempotent_and_reports_the_repeat(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    _s, device, _creds = _pair(registry)
    assert registry.revoke(device["device_id"])["already_revoked"] is False
    second = registry.revoke(device["device_id"])
    assert second["ok"] is True and second["already_revoked"] is True


def test_refresh_rotates_the_pair(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    _s, device, creds = _pair(registry)

    rotated = registry.refresh(creds["refresh_token"])
    assert rotated["ok"] is True
    assert registry.verify_access(rotated["access_token"]).device_id == device["device_id"]
    # The old pair is gone (rotation, not accumulation).
    with pytest.raises(DeviceAuthError):
        registry.verify_access(creds["access_token"])
    assert registry.refresh(creds["refresh_token"])["code"] == "invalid_token"


def test_an_expired_access_token_is_refused_but_the_refresh_still_works(tmp_path):
    clock = Clock()
    registry = DeviceRegistry(tmp_path / "devices.json", clock=clock, access_ttl=900)
    _s, _device, creds = _pair(registry)
    clock.advance(901)

    with pytest.raises(DeviceAuthError) as raised:
        registry.verify_access(creds["access_token"])
    assert raised.value.code == "token_expired"
    assert registry.refresh(creds["refresh_token"])["ok"] is True


# -- frame admission -------------------------------------------------------------
def test_a_frame_needs_a_device_id_and_a_matching_token(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    _s1, device_a, creds_a = _pair(registry)
    _s2, device_b, _creds_b = _pair(registry, device_name="iPad", public_key="pk-b")

    with pytest.raises(DeviceAuthError) as missing:
        registry.authorize_frame({"device_token": creds_a["access_token"]})
    assert missing.value.code == "missing_device"

    with pytest.raises(DeviceAuthError) as bad_token:
        registry.authorize_frame({"device_id": device_a["device_id"], "device_token": "garbage"})
    assert bad_token.value.code == "invalid_token"

    # A real token for the *other* device cannot be replayed as this one.
    with pytest.raises(DeviceAuthError) as swapped:
        registry.authorize_frame(
            {"device_id": device_b["device_id"], "device_token": creds_a["access_token"]}
        )
    assert swapped.value.code == "invalid_token"

    allowed = registry.authorize_frame(
        {"device_id": device_a["device_id"], "device_token": creds_a["access_token"]}
    )
    assert allowed.device_id == device_a["device_id"]


def test_frame_admission_re_reads_the_registry_every_time(tmp_path):
    """No 'already paired' cache: revoke must bite the very next frame."""
    registry = DeviceRegistry(tmp_path / "devices.json")
    _s, device, creds = _pair(registry)
    frame = {"device_id": device["device_id"], "device_token": creds["access_token"]}

    assert registry.authorize_frame(frame).device_id == device["device_id"]
    registry.revoke(device["device_id"])
    with pytest.raises(DeviceAuthError) as raised:
        registry.authorize_frame(frame)
    assert raised.value.code == "device_revoked"


def test_an_unknown_device_is_refused_as_unknown(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    _s, device, creds = _pair(registry)
    registry.revoke(device["device_id"])
    # Tokens were dropped with the revocation, so an unknown id reads as an invalid token rather
    # than pretending the device is merely unknown.
    with pytest.raises(DeviceAuthError) as raised:
        registry.authorize_frame({"device_id": "dev-does-not-exist", "device_token": "x"})
    assert raised.value.code == "invalid_token"


# -- persistence -----------------------------------------------------------------
def test_registry_state_survives_a_restart(tmp_path):
    path = tmp_path / "devices.json"
    registry = DeviceRegistry(path)
    _s1, device_a, creds_a = _pair(registry)
    _s2, device_b, _creds_b = _pair(registry, device_name="iPad", public_key="pk-b")
    registry.revoke(device_a["device_id"], reason="lost")

    reloaded = DeviceRegistry(path)
    assert reloaded.get(device_a["device_id"]).state == STATE_REVOKED
    assert reloaded.is_active(device_a["device_id"]) is False
    assert reloaded.is_active(device_b["device_id"]) is True
    # The revoked device's token is gone from disk as well as from memory.
    with pytest.raises(DeviceAuthError):
        reloaded.verify_access(creds_a["access_token"])


def test_snapshot_exposes_no_credential_material(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    started = registry.begin_pairing(account_id="acct")
    submitted = registry.submit_pairing(
        pairing_id=started["pairing_id"],
        code=started["code"],
        device_name="iPhone",
        account_id="acct",
    )
    assert submitted["ok"], submitted

    snapshot = registry.snapshot()
    blob = json.dumps(snapshot, ensure_ascii=False)
    assert started["code"] not in blob
    assert "code_hash" not in blob and "code_salt" not in blob
    assert snapshot["pending_pairings"][0]["pairing_id"] == started["pairing_id"]
