"""阶段 6 — the desktop installs the relay's whole anchor set (``GET /signing-key`` → ``keys[]``).

Phase 4 pinned one public key; phase 5 taught the relay to publish a ring. This is the desktop
half of that pair, and the red→green is the point of the file:

* **red (phase-4 behaviour):** with only the top-level ``public_key`` installed, a token signed by
  the previous key is refused — which is exactly what "rotate the key and every phone must pair
  again" looked like;
* **green (this change):** with the published ``keys[]`` set installed, that same token is admitted
  for as long as the key's window is open, and the owner's phone never notices the rotation;
* **and the window still closes:** once the published window ends, the old key's signature is
  refused **by name** (``untrusted_device_token``, "已退役") — never as ``token_expired``, which is
  a statement about the credential, and never silently admitted because the desktop forgot to
  re-fetch.

The vectors are frozen in ``tests/fixtures/signing_key_anchor_set.json``, whose bytes must stay
identical to the relay repository's copy: Ed25519 is deterministic and every window is an absolute
stamp, so both sides reproduce the file exactly.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import coworker.relay_tokens as relay_tokens
from coworker.devices import DeviceAuthError, DeviceRegistry
from coworker.mobile_relay import KIND_ANSWER
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager

FIXTURES = Path(__file__).parent / "fixtures"
ANCHORS = json.loads((FIXTURES / "signing_key_anchor_set.json").read_text(encoding="utf-8"))
RELAY_FIXTURES = Path(
    os.environ.get("KDNWORK_RELAY_CHECKOUT")
    or Path(__file__).resolve().parents[3] / "relay"
) / "tests" / "fixtures"

OPEN_DOC = ANCHORS["published"]["window_open"]
CLOSED_DOC = ANCHORS["published"]["window_closed"]
OPEN = float(ANCHORS["moments"]["window_open"]["epoch"])
CLOSED = float(ANCHORS["moments"]["window_closed"]["epoch"])
#: ``seconds_left`` of the previous key when the open window was published (24 h − 1 h).
OPEN_WINDOW_SECONDS_LEFT = 82800.0
TOKENS = {entry["name"]: entry for entry in ANCHORS["tokens"]}
DEVICE_ID = ANCHORS["tokens"][0]["device_id"]
PREVIOUS_KEY = TOKENS["signed-by-previous-key-in-window"]
PRIMARY_KEY = TOKENS["signed-by-primary-in-window"]
PRIMARY_LATER = TOKENS["signed-by-primary-after-window-closed"]

_NOW = [OPEN]


def _clock() -> float:
    return _NOW[0]


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture(autouse=True)
def _frozen_moment():
    _NOW[0] = OPEN
    yield
    _NOW[0] = OPEN


def _registry(tmp_path) -> DeviceRegistry:
    registry = DeviceRegistry(tmp_path / "devices.json", clock=_clock)
    registry.register(device_name="iPhone", platform="ios", device_id=DEVICE_ID)
    return registry


def _install(registry: DeviceRegistry, document: dict, *, keys: bool = True) -> dict:
    return registry.set_relay_trust(
        document["public_key"],
        key_id=document["key_id"],
        keys=document["keys"] if keys else None,
        source="ws://127.0.0.1:9/relay",
    )


# -- the frozen contract -----------------------------------------------------------------
def test_the_frozen_document_has_the_published_shape_and_vocabulary():
    assert set(OPEN_DOC) == set(ANCHORS["top_level_fields"])
    assert set(CLOSED_DOC) == set(ANCHORS["top_level_fields"])
    for document in (OPEN_DOC, CLOSED_DOC):
        for key in document["keys"]:
            assert set(key) == set(ANCHORS["key_fields"]), key["key_id"]
            assert key["state"] in ANCHORS["states"]
    assert sorted(ANCHORS["states"]) == sorted(relay_tokens.ANCHOR_STATES)
    assert list(relay_tokens.ANCHOR_ACCEPTED_STATES) == ANCHORS["desktop_rules"]["accepted_states"]
    assert ANCHORS["desktop_rules"]["refused_states"]["retired"] == relay_tokens.CODE_UNTRUSTED_ISSUER
    assert ANCHORS["desktop_rules"]["never_reported_as"] == "token_expired"
    # The primary is the newest key and the one the top level points at.
    assert OPEN_DOC["keys"][0]["state"] == "primary"
    assert OPEN_DOC["keys"][0]["key_id"] == OPEN_DOC["key_id"]


def test_the_two_repository_copies_of_the_fixture_are_byte_identical():
    mirror = RELAY_FIXTURES / "signing_key_anchor_set.json"
    if not mirror.is_file():
        pytest.skip(f"relay checkout not next to this one ({mirror})")
    assert mirror.read_bytes() == (FIXTURES / "signing_key_anchor_set.json").read_bytes()


# -- red -> green: the previous key inside its window --------------------------------------
def test_the_previous_keys_token_is_refused_by_a_single_anchor_and_admitted_by_the_set(tmp_path):
    registry = _registry(tmp_path)
    token = PREVIOUS_KEY["token"]

    # RED — phase-4 behaviour: one anchor, so the previous key is simply "not my issuer".
    _install(registry, OPEN_DOC, keys=False)
    assert registry.relay_trust()["key_count"] == 1
    with pytest.raises(DeviceAuthError) as refused:
        registry.verify_access(token)
    assert refused.value.code == relay_tokens.CODE_UNTRUSTED_ISSUER

    # GREEN — the published set: the window is open, so the phone keeps working.
    installed = _install(registry, OPEN_DOC)
    assert installed["ok"] is True and installed["key_count"] == 2
    assert registry.verify_access(token).device_id == DEVICE_ID
    assert registry.verify_access(PRIMARY_KEY["token"]).device_id == DEVICE_ID


def test_the_previous_keys_token_resolves_an_item_while_the_window_is_open(tmp_path):
    registry = _registry(tmp_path)
    _install(registry, OPEN_DOC)
    assert registry.authorize_frame(
        {"device_id": DEVICE_ID, "device_token": PREVIOUS_KEY["token"]}
    ).device_id == DEVICE_ID


# -- and the window still closes ------------------------------------------------------------
def test_the_window_closing_retires_the_old_key_by_name_not_as_an_expired_credential(tmp_path):
    _NOW[0] = CLOSED
    registry = _registry(tmp_path)
    _install(registry, CLOSED_DOC)

    # The primary is untouched by the old key's retirement.
    assert registry.verify_access(PRIMARY_LATER["token"]).device_id == DEVICE_ID

    with pytest.raises(DeviceAuthError) as refused:
        registry.verify_access(PREVIOUS_KEY["token"])
    assert refused.value.code == relay_tokens.CODE_UNTRUSTED_ISSUER
    assert "已退役" in refused.value.reason
    # The credential itself is NOT expired: the refusal is about who signed it.
    assert float(PREVIOUS_KEY["expires_at"]) > CLOSED
    assert refused.value.code != "token_expired"
    # The read surface says the same thing the refusal did.
    states = {key["key_id"]: key["state"] for key in registry.relay_trust()["keys"]}
    assert states[PREVIOUS_KEY["signer_key_id"]] == "retired"
    assert states[PRIMARY_KEY["signer_key_id"]] == "primary"


def test_the_local_deadline_closes_the_window_without_re_fetching_the_document(tmp_path):
    """A desktop that stays connected has no second fetch: the deadline it stored does the work."""
    registry = _registry(tmp_path)
    _install(registry, OPEN_DOC)
    assert registry.verify_access(PREVIOUS_KEY["token"]).device_id == DEVICE_ID

    _NOW[0] = OPEN + OPEN_WINDOW_SECONDS_LEFT + 60  # one minute past the published window
    with pytest.raises(DeviceAuthError) as refused:
        registry.verify_access(PREVIOUS_KEY["token"])
    assert refused.value.code == relay_tokens.CODE_UNTRUSTED_ISSUER
    assert "已退役" in refused.value.reason


def test_an_unknown_issuer_is_never_described_as_retired(tmp_path):
    registry = _registry(tmp_path)
    vectors = json.loads((FIXTURES / "device_token_vectors.json").read_text(encoding="utf-8"))
    alien = vectors["wrong_issuer"]["token"]
    _install(registry, OPEN_DOC)
    with pytest.raises(DeviceAuthError) as refused:
        registry.verify_access(alien)
    assert refused.value.code == relay_tokens.CODE_UNTRUSTED_ISSUER
    assert "已退役" not in refused.value.reason


# -- the manager: the wire document becomes the installed anchor set -------------------------
def test_the_manager_installs_the_published_set_and_a_previous_key_answer_resolves(tmp_path):
    manager = SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())
    manager.devices = DeviceRegistry(tmp_path / "data" / "devices.json", clock=_clock)
    manager.devices.register(device_name="iPhone", platform="ios", device_id=DEVICE_ID)
    requested: list[str] = []

    def fake_http(path, *, payload=None, timeout=5.0):
        requested.append(path)
        return 200, dict(OPEN_DOC)

    manager._relay_http = fake_http  # type: ignore[method-assign]
    installed = manager.fetch_relay_trust()
    assert requested == ["/signing-key"]
    assert installed["ok"] is True and installed["key_count"] == 2
    assert installed["source"] == "" or installed["source"].startswith("http")
    item = manager.inbox.add_approval("s1", "Run the deploy?", body="desktop-only body text")

    import asyncio

    out = asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": KIND_ANSWER,
                "device_id": DEVICE_ID,
                "device_token": PREVIOUS_KEY["token"],
                "item_id": item.id,
                "resolution": "allow",
            }
        )
    )
    assert out["ok"] is True and out["resolved"] is True, out
    assert item.resolved_by_device == DEVICE_ID
    assert manager.list_inbox_audit(action="relay")[0]["result"] == "trust_installed"


def test_a_phase_4_relay_document_still_installs_one_anchor(tmp_path):
    manager = SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())
    manager.devices = DeviceRegistry(tmp_path / "data" / "devices.json", clock=_clock)
    manager.devices.register(device_name="iPhone", device_id=DEVICE_ID)
    manager._relay_http = lambda path, *, payload=None, timeout=5.0: (
        200,
        {"ok": True, "algorithm": "ed25519", "key_id": OPEN_DOC["key_id"],
         "public_key": OPEN_DOC["public_key"]},
    )  # type: ignore[method-assign]
    installed = manager.fetch_relay_trust()
    assert installed["ok"] is True and installed["key_count"] == 1
    assert manager.devices.verify_access(PRIMARY_KEY["token"]).device_id == DEVICE_ID


# -- backward compatibility ----------------------------------------------------------------
def test_without_an_anchor_the_relay_tokens_still_do_not_resolve(tmp_path):
    """Phase-4 behaviour is unchanged: no anchor = no relay path, only the local token space."""
    registry = _registry(tmp_path)
    assert registry.relay_trust() == {"installed": False}
    for entry in ANCHORS["tokens"]:
        with pytest.raises(DeviceAuthError) as refused:
            registry.verify_access(entry["token"])
        assert refused.value.code == "invalid_token", entry["name"]


def test_a_legacy_single_key_trust_record_loads_as_a_one_key_set(tmp_path):
    """A state file written before this change must keep working exactly as it did."""
    path = tmp_path / "devices.json"
    registry = DeviceRegistry(path, clock=_clock)
    registry.set_relay_trust(OPEN_DOC["public_key"], key_id=OPEN_DOC["key_id"], source="phase-4")
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["relay_trust"].pop("keys", None)  # the phase-4 record had no set at all
    path.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")

    reloaded = DeviceRegistry(path, clock=_clock)
    reloaded.register(device_name="iPhone", device_id=DEVICE_ID)
    assert reloaded.relay_trust()["key_count"] == 1
    assert reloaded.verify_access(PRIMARY_KEY["token"]).device_id == DEVICE_ID
    with pytest.raises(DeviceAuthError):
        reloaded.verify_access(PREVIOUS_KEY["token"])  # the set is one key, so this is not ours


# -- the read surface never carries private material ----------------------------------------
def test_the_anchor_read_surface_carries_only_public_material(tmp_path):
    registry = _registry(tmp_path)
    _install(registry, OPEN_DOC)
    view = json.dumps(registry.relay_trust(), ensure_ascii=False)
    assert "seed" not in view
    for entry in ANCHORS["tokens"]:
        assert entry["token"] not in view
    assert registry.relay_trust()["key_id"] == OPEN_DOC["key_id"]
    assert {key["key_id"] for key in registry.relay_trust()["keys"]} == {
        key["key_id"] for key in OPEN_DOC["keys"]
    }
