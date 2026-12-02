"""阶段 4 — R1/R2 from the desktop side: trust the relay's issuer, admit the first pairing hint.

What these tests pin down:

* the desktop verifies a **relay-issued** device credential offline, using only the relay's public
  key — and `coworker.relay_tokens` contains no signing path at all, so "the relay is the single
  issuer" is a property of the code rather than a promise;
* a token signed by a *different* relay is refused by name (``untrusted_device_token``), and the
  frozen vectors in `tests/fixtures/device_token_vectors.json` are the same bytes the relay
  produces;
* the relay's registry facts still decide: an unknown device (a compromised relay inventing one)
  is ``unknown_device``, a revoked one is ``device_revoked``, and a rotated one carries a stale
  generation;
* the R2 pairing pre-channel admits a first ``pair_request`` **before** the device authority,
  under its own narrow rules (a challenge id, no device-authority field), with a rate cap and an
  audit row for every outcome — and it is not a way around the device gate.

Nothing here opens a socket, and nothing touches the real ``~/.kdnawork`` state.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import coworker.relay_tokens as relay_tokens
from coworker.devices import (
    ORIGIN_RELAY,
    STATE_REVOKED,
    DeviceAuthError,
    DeviceRegistry,
)
from coworker.mobile_relay import (
    CODE_MISSING_PAIRING,
    CODE_RATE_LIMITED,
    KIND_ANSWER,
    KIND_PAIR_REQUEST,
    PAIRING_HINT_FIELDS,
    PairingHintLimiter,
    check_pairing_hint,
    relay_http_base,
)
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager

FIXTURES = Path(__file__).parent / "fixtures"
VECTORS = json.loads((FIXTURES / "device_token_vectors.json").read_text(encoding="utf-8"))
CONTRACT = json.loads((FIXTURES / "mobile_relay_contract.json").read_text(encoding="utf-8"))

ISSUER_KEY = VECTORS["issuer"]["public_key"]
OTHER_KEY = VECTORS["other_issuer"]["public_key"]
CLAIM = VECTORS["vectors"][0]          # generation 2, expires 1790000000
ROTATED = VECTORS["vectors"][1]        # generation 3, expires 1790001000
ALIEN = VECTORS["wrong_issuer"]        # signed by other_issuer, same device id
DEVICE_ID = CLAIM["device_id"]
BEFORE_EXPIRY = 1_700_000_000.0


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


class StubCloud:
    """A relay stand-in that records what the desktop would have written."""

    def __init__(self, *, live: bool = True) -> None:
        self.frames: list[dict] = []
        self.live = live
        self.relay_url = "ws://127.0.0.1:9/relay"

    def state(self) -> str:
        return "live" if self.live else "offline"

    async def send(self, frame: dict) -> bool:
        if not self.live:
            return False
        self.frames.append(json.loads(json.dumps(frame)))
        return True

    def kinds(self) -> list[str]:
        return [str(f.get("kind")) for f in self.frames]


def _manager(tmp_path) -> SessionManager:
    manager = SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())
    # Freeze the device registry on the same frozen clock the direct registry tests use.
    # The relay-issued vectors are frozen bytes with a pinned ``expires_at``: judging them
    # against the real wall clock makes the suite time-dependent (the vectors expire), so
    # the manager path must read the same BEFORE_EXPIRY the ``_registry()`` path reads.
    manager.devices._clock = _frozen_clock
    return manager


def _registry(tmp_path, **kwargs) -> DeviceRegistry:
    return DeviceRegistry(tmp_path / "devices.json", clock=kwargs.pop("clock", None) or _frozen_clock, **kwargs)


_NOW = [BEFORE_EXPIRY]


def _frozen_clock() -> float:
    return _NOW[0]


# -- the shared contract -----------------------------------------------------------------
def test_the_contract_fixture_matches_the_desktop_side():
    assert set(PAIRING_HINT_FIELDS) == set(CONTRACT["pairing_hint_fields"])
    assert CONTRACT["token"] == {
        "algorithm": relay_tokens.ALGORITHM,
        "prefix": relay_tokens.TOKEN_PREFIX,
        "domain": relay_tokens.TOKEN_DOMAIN.decode("utf-8"),
        "max_length": relay_tokens.TOKEN_MAX_LENGTH,
    }
    assert CONTRACT["token"]["prefix"] == VECTORS["token_prefix"]
    assert CONTRACT["token"]["domain"] == VECTORS["token_domain"]


def test_the_desktop_has_no_way_to_mint_a_relay_token():
    """Verify-only by construction: no seed, no signing call, no private scalar."""
    exported = set(relay_tokens.__all__)
    assert not any("sign" in name for name in exported)
    assert not any("seed" in name or "private" in name for name in exported)
    assert not hasattr(relay_tokens, "issue_device_token")
    assert not hasattr(relay_tokens, "SigningKey")


def test_the_frozen_vector_verifies_and_a_foreign_issuer_is_refused_by_name():
    parsed = relay_tokens.verify_device_token(CLAIM["token"], ISSUER_KEY, now=BEFORE_EXPIRY)
    assert parsed["device_id"] == DEVICE_ID
    assert parsed["generation"] == CLAIM["generation"]
    with pytest.raises(relay_tokens.TokenRefused) as refused:
        relay_tokens.verify_device_token(CLAIM["token"], OTHER_KEY, now=BEFORE_EXPIRY)
    assert refused.value.code == ALIEN["expect_code"] == "untrusted_device_token"
    # The alien token really is well formed -- it is refused for WHO signed it, not for its shape.
    assert relay_tokens.verify_device_token(
        ALIEN["token"], OTHER_KEY, now=BEFORE_EXPIRY
    )["device_id"] == DEVICE_ID
    with pytest.raises(relay_tokens.TokenRefused) as late:
        relay_tokens.verify_device_token(
            CLAIM["token"], ISSUER_KEY, now=float(CLAIM["expires_at"])
        )
    assert late.value.code == "token_expired"


# -- the registry resolves relay credentials, but its own facts still decide --------------
def test_a_relay_issued_token_resolves_for_a_device_this_desktop_approved(tmp_path):
    registry = _registry(tmp_path)
    device = registry.register(device_name="iPhone", platform="ios", device_id=DEVICE_ID)
    registry.set_relay_trust(ISSUER_KEY)

    assert registry.verify_access(CLAIM["token"]).device_id == device.device_id
    assert registry.authorize_frame(
        {"device_id": DEVICE_ID, "device_token": CLAIM["token"]}
    ).device_id == device.device_id
    assert registry.relay_trust()["installed"] is True


def test_a_valid_token_for_a_device_this_desktop_never_approved_is_refused(tmp_path):
    """A compromised relay cannot invent a device: the registry is still the authority."""
    registry = _registry(tmp_path)
    registry.set_relay_trust(ISSUER_KEY)
    with pytest.raises(DeviceAuthError) as raised:
        registry.verify_access(CLAIM["token"])
    assert raised.value.code == "unknown_device"


def test_a_revoked_device_is_refused_even_with_a_perfectly_signed_token(tmp_path):
    registry = _registry(tmp_path)
    registry.register(device_name="iPhone", device_id=DEVICE_ID)
    registry.set_relay_trust(ISSUER_KEY)
    registry.revoke(DEVICE_ID, reason="phone lost")
    assert registry.get(DEVICE_ID).state == STATE_REVOKED
    with pytest.raises(DeviceAuthError) as raised:
        registry.verify_access(CLAIM["token"])
    assert raised.value.code == "device_revoked"


def test_the_generation_makes_a_rotated_credential_stale_offline(tmp_path):
    registry = _registry(tmp_path)
    registry.register(device_name="iPhone", device_id=DEVICE_ID)
    registry.set_relay_trust(ISSUER_KEY)

    assert registry.verify_access(ROTATED["token"])  # generation 3 seen first
    with pytest.raises(DeviceAuthError) as stale:
        registry.verify_access(CLAIM["token"])  # generation 2 is behind
    assert stale.value.code == "untrusted_device_token"
    assert "落后" in stale.value.reason


def test_an_expired_relay_token_is_refused_by_name(tmp_path):
    registry = _registry(tmp_path)
    registry.register(device_name="iPhone", device_id=DEVICE_ID)
    registry.set_relay_trust(ISSUER_KEY)
    _NOW[0] = float(CLAIM["expires_at"]) + 1
    try:
        with pytest.raises(DeviceAuthError) as raised:
            registry.verify_access(CLAIM["token"])
        assert raised.value.code == "token_expired"
    finally:
        _NOW[0] = BEFORE_EXPIRY


def test_without_a_relay_anchor_the_old_behaviour_is_unchanged(tmp_path):
    """No anchor installed = no relay path. The local token space behaves exactly as before."""
    registry = _registry(tmp_path)
    assert registry.relay_trust() == {"installed": False}
    with pytest.raises(DeviceAuthError) as raised:
        registry.verify_access(CLAIM["token"])
    assert raised.value.code == "invalid_token"


# -- relay-origin pairing: the desktop keeps a roster but does not mint -------------------
def test_a_relay_pairing_approval_registers_the_device_and_defers_issuance(tmp_path):
    registry = _registry(tmp_path)
    noted = registry.note_relay_pairing(
        pairing_id="p-1", device_name="iPhone", platform="ios", public_key="phone-pk"
    )
    assert noted["ok"] is True and noted["replay"] is False
    assert [p["pairing_id"] for p in registry.pending_pairings()] == ["p-1"]
    assert registry.list() == []  # a hint registers nothing

    decided = registry.decide_pairing("p-1", approve=True)
    assert decided["ok"] is True
    assert decided["issuer"] == ORIGIN_RELAY
    assert decided["credentials"] is None  # the relay issues; the desktop does not mint
    device = decided["device"]
    assert device["state"] == "active" and device["public_key"] == "phone-pk"
    assert registry.get(device["device_id"]) is not None


def test_a_relay_pairing_can_be_denied_and_creates_nothing(tmp_path):
    registry = _registry(tmp_path)
    registry.note_relay_pairing(pairing_id="p-2", device_name="iPhone")
    denied = registry.decide_pairing("p-2", approve=False, reason="not mine")
    assert denied["ok"] is True and denied["state"] == "denied"
    assert denied["credentials"] is None
    assert registry.list() == []
    # The same challenge cannot be decided twice.
    again = registry.decide_pairing("p-2", approve=True)
    assert again["ok"] is False and again["code"] == "pairing_denied"


def test_a_repeated_hint_is_idempotent_and_a_hint_without_an_id_is_refused(tmp_path):
    registry = _registry(tmp_path)
    first = registry.note_relay_pairing(pairing_id="p-3", device_name="iPhone")
    second = registry.note_relay_pairing(
        pairing_id="p-3", device_name="iPhone 15", platform="ios", public_key="pk-2"
    )
    assert first["replay"] is False and second["replay"] is True
    assert len(registry.pending_pairings()) == 1
    assert registry.pending_pairings()[0]["public_key"] == "pk-2"
    assert registry.note_relay_pairing(pairing_id="")["code"] == "missing_pairing"


# -- the R2 pre-channel rules ------------------------------------------------------------
def test_the_pairing_hint_gate_admits_only_a_hint():
    good = {
        "kind": KIND_PAIR_REQUEST,
        "pairing_id": "p-1",
        "device_name": "phone",
        "platform": "ios",
        "public_key": "pk",
        "account_id": "acct",
    }
    assert check_pairing_hint(good) == (True, "", "")
    assert check_pairing_hint(None)[0] is False
    assert check_pairing_hint({"kind": KIND_ANSWER})[1] == "frame_not_allowed"  # not this channel
    missing = {k: v for k, v in good.items() if k != "pairing_id"}
    assert check_pairing_hint(missing)[1] == CODE_MISSING_PAIRING
    assert check_pairing_hint({**good, "pairing_id": "  "})[1] == CODE_MISSING_PAIRING
    for field, value in (("device_id", "d"), ("device_token", "t")):
        code = check_pairing_hint({**good, field: value})[1]
        assert code == "frame_not_allowed", field
    assert check_pairing_hint({**good, "resolution": "allow"})[1] == "frame_not_allowed"


def test_the_hint_limiter_caps_both_one_challenge_and_the_whole_channel():
    now = [0.0]
    limiter = PairingHintLimiter(per_pairing=2, global_limit=3, window=60.0, clock=lambda: now[0])
    assert limiter.allow("a") == (True, "")
    assert limiter.allow("a") == (True, "")
    assert limiter.allow("a") == (False, CODE_RATE_LIMITED)  # one challenge, too fast
    assert limiter.allow("b") == (True, "")
    assert limiter.allow("b") == (False, CODE_RATE_LIMITED)  # the whole channel is full
    now[0] = 61.0
    assert limiter.allow("b") == (True, "")  # the window slid
    assert limiter.snapshot()["global_limit"] == 3


def test_the_relay_ws_url_maps_to_its_control_plane_base():
    assert relay_http_base("ws://127.0.0.1:8787/relay") == "http://127.0.0.1:8787"
    assert relay_http_base("wss://relay.example/relay") == "https://relay.example"
    assert relay_http_base("") == "" and relay_http_base("nonsense") == ""
    assert relay_http_base("wss://relay.example/relay?query=value") == "https://relay.example"
    assert relay_http_base("wss://username:password@relay.example/relay") == ""


# -- the manager: the pre-channel in front of the device gate -----------------------------
def test_a_first_pair_request_reaches_the_desktop_before_the_device_gate(tmp_path):
    manager = _manager(tmp_path)
    out = asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": KIND_PAIR_REQUEST,
                "pairing_id": "p-1",
                "device_name": "iPhone",
                "platform": "ios",
                "public_key": "phone-pk",
                "account_id": "acct",
            }
        )
    )
    assert out["ok"] is True and out["awaiting"] == "desktop_approval"
    # It became a request the owner can decide...
    pending = manager.devices.pending_pairings()
    assert [p["pairing_id"] for p in pending] == ["p-1"]
    assert pending[0]["origin"] == ORIGIN_RELAY
    # ... it registered no device, and it resolved nothing.
    assert manager.devices.list() == []
    row = manager.list_inbox_audit(action="pair")[0]
    assert row["result"] == "requested" and row["via"] == "mobile"


def test_the_pre_channel_is_not_a_way_around_the_device_gate(tmp_path):
    manager = _manager(tmp_path)
    item = manager.inbox.add_approval("s1", "Run it?")

    # An answer still needs a device, exactly as before.
    refused = asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": KIND_ANSWER,
                "device_id": "ghost",
                "device_token": ALIEN["token"],
                "item_id": item.id,
                "resolution": "allow",
            }
        )
    )
    assert refused["ok"] is False and refused["code"] == "invalid_token"
    assert item.state == "pending"

    # And a hint cannot smuggle a device credential in.
    smuggled = asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": KIND_PAIR_REQUEST,
                "pairing_id": "p-9",
                "device_id": "ghost",
                "device_token": "made-up",
            }
        )
    )
    assert smuggled["ok"] is False and smuggled["code"] == "frame_not_allowed"
    assert manager.devices.pending_pairings() == []
    assert manager.devices.list() == []


def test_the_pre_channel_is_rate_limited_and_every_refusal_is_audited(tmp_path):
    manager = _manager(tmp_path)
    manager._pairing_limiter = PairingHintLimiter(per_pairing=2, global_limit=10, window=60.0)
    codes = []
    for index in range(4):
        out = asyncio.run(
            manager.accept_mobile_frame(
                {"kind": KIND_PAIR_REQUEST, "pairing_id": "p-1", "device_name": f"phone-{index}"}
            )
        )
        codes.append(out.get("code") or "ok")
    assert codes == ["ok", "ok", CODE_RATE_LIMITED, CODE_RATE_LIMITED]
    rows = manager.list_inbox_audit(action="pair")
    # The audit read surface is newest-first; the arrival order is what this test is about.
    assert [r["result"] for r in reversed(rows)] == [
        "requested",
        "requested",
        CODE_RATE_LIMITED,
        CODE_RATE_LIMITED,
    ]
    assert len(manager.devices.pending_pairings()) == 1


def test_approving_a_relay_pairing_tells_the_relay_who_the_device_is(tmp_path):
    manager = _manager(tmp_path)
    cloud = StubCloud()
    manager._relay_hub = cloud
    asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": KIND_PAIR_REQUEST,
                "pairing_id": "p-1",
                "device_name": "iPhone",
                "platform": "ios",
                "public_key": "phone-pk",
            }
        )
    )
    decided = asyncio.run(manager.decide_device_pairing("p-1", approve=True))
    assert decided["ok"] is True and decided["issuer"] == ORIGIN_RELAY
    assert decided["credentials"] is None
    assert cloud.kinds() == ["pair_approved"]
    frame = cloud.frames[0]
    assert frame["device"]["device_id"] == decided["device"]["device_id"]
    assert frame["pairing"]["pairing_id"] == "p-1"
    # The desktop's roster and the frame agree on which device was approved.
    assert manager.devices.get(frame["device"]["device_id"]) is not None


def test_retrying_relay_approval_sends_one_identity_offer_to_the_same_device(tmp_path, monkeypatch):
    from coworker.edge import EdgeKeyRing
    from coworker.edge.service import encode_bundle

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KDNWORK_EDGE_MODE", "sealed")
    manager = _manager(tmp_path)
    monkeypatch.setattr(manager, "_wall_account_id", lambda: "account")
    cloud = StubCloud(live=False)
    manager._relay_hub = cloud
    phone = EdgeKeyRing(window_seconds=3600)
    manager.devices.note_relay_pairing(
        pairing_id="relay-pairing",
        device_name="Phone",
        account_id="account",
        public_key=encode_bundle(phone.identity_public, phone.primary.public),
    )

    first = asyncio.run(manager.decide_device_pairing("relay-pairing", approve=True))
    device_id = first["device"]["device_id"]
    assert first["identity_notice"] == "pending"
    assert cloud.kinds() == []
    assert len(manager.devices.list()) == 1

    cloud.live = True
    monkeypatch.setattr(manager, "_wall_account_id", lambda: "another-account")
    assert asyncio.run(manager.decide_device_pairing("relay-pairing", approve=True))["code"] == "account_mismatch"
    assert cloud.kinds() == []

    monkeypatch.setattr(manager, "_wall_account_id", lambda: "account")
    retried = asyncio.run(manager.decide_device_pairing("relay-pairing", approve=True))
    assert retried["device"]["device_id"] == device_id
    assert retried["identity_notice"] == "sent"
    assert cloud.kinds() == ["pair_approved", "inbox_item"]
    assert cloud.frames[1]["enc"] == "sealed/1"
    assert cloud.frames[1]["device_id"] == device_id

    repeated = asyncio.run(manager.decide_device_pairing("relay-pairing", approve=True))
    assert repeated["identity_notice"] == "sent"
    assert cloud.kinds().count("inbox_item") == 1
    assert len(manager.devices.list()) == 1


def test_a_relay_issued_answer_resolves_through_the_one_state_machine(tmp_path):
    """The desktop-side closure of R1: a credential the desktop never minted still resolves."""
    manager = _manager(tmp_path)
    manager.devices.register(device_name="iPhone", platform="ios", device_id=DEVICE_ID)
    manager.install_relay_trust(ISSUER_KEY, source="ws://127.0.0.1:9/relay")
    item = manager.inbox.add_approval("s1", "Run it?")

    out = asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": KIND_ANSWER,
                "device_id": DEVICE_ID,
                "device_token": CLAIM["token"],
                "item_id": item.id,
                "resolution": "allow",
            }
        )
    )
    assert out["ok"] is True and out["resolved"] is True
    assert item.state == "resolved"
    assert item.resolved_by_device == DEVICE_ID
    trust = manager.device_snapshot()["relay_trust"]
    assert trust["installed"] is True and trust["public_key"] == ISSUER_KEY


def test_a_foreign_issuer_answer_is_refused_and_the_item_stays_pending(tmp_path):
    manager = _manager(tmp_path)
    manager.devices.register(device_name="iPhone", device_id=DEVICE_ID)
    manager.install_relay_trust(ISSUER_KEY)
    item = manager.inbox.add_approval("s1", "Run it?")

    out = asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": KIND_ANSWER,
                "device_id": DEVICE_ID,
                "device_token": ALIEN["token"],  # valid token, wrong issuer
                "item_id": item.id,
                "resolution": "allow",
            }
        )
    )
    assert out["ok"] is False and out["code"] == "untrusted_device_token"
    assert item.state == "pending"
    assert manager.list_inbox_audit(action="frame")[0]["result"] == "untrusted_device_token"
