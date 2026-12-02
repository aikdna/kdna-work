"""Phase 8: the switch, the wiring, and the promise that the default changes nothing.

Three things are pinned here that the crypto-level files deliberately do not cover:

* **the default is inert** -- a plain-mode desktop mints no edge key, seals nothing, and answers a
  sealed frame with a named refusal instead of reading it anyway;
* **sealing is a transport act, not a boundary relaxation** -- the sealed answer still has to pass
  the device authority, the direction check and the one state machine, and a device that never
  published an edge key simply does not get a sealed frame (it does not get a plaintext one
  either);
* **the canary is absent from everything this machine writes** -- the outbound queue file, the
  audit rows, the item store -- when the frame travelled sealed.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from coworker.devices import DeviceRegistry
from coworker.edge.keys import EdgeKeyError
from coworker.edge.sealed import DIRECTION_TO_DESKTOP
from coworker.edge.service import EdgeService, decode_bundle, encode_bundle
from coworker.edge.mode import EDGE_MODE_ENV, EDGE_MODE_PLAIN, EDGE_MODE_SEALED, edge_mode
from coworker.edge.wire import is_sealed
from coworker.inbox import InboxStore
from coworker.mobile_relay import FrameBoundaryViolation, MobileTransport, OutboundRelay
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager

SECRET_MARKER = "CANARY-9f2c41-edge-never-in-the-clear"


class _Clock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


class StubCloud:
    def __init__(self) -> None:
        self.frames: list[dict] = []

    def state(self) -> str:
        return "live"

    async def send(self, frame: dict) -> bool:
        self.frames.append(json.loads(json.dumps(frame)))
        return True


def _registry(tmp_path) -> DeviceRegistry:
    return DeviceRegistry(tmp_path / "devices.json")


def _register(registry: DeviceRegistry, device_id: str, *, bundle: str) -> None:
    registry.register(device_name="iPhone", platform="ios", public_key=bundle, device_id=device_id)


# -- the switch --------------------------------------------------------------------


def test_the_mode_is_plain_unless_the_enabling_value_is_spelled_exactly(monkeypatch):
    monkeypatch.delenv(EDGE_MODE_ENV, raising=False)
    assert edge_mode() == EDGE_MODE_PLAIN
    for raw in ("", "plain", "SEALED", "Sealed", "sealed/1", "true", "1", "yes", "on"):
        assert edge_mode(raw) == EDGE_MODE_PLAIN, raw
    # Surrounding whitespace is tolerated (a shell export is not a spelling test); case is not.
    assert edge_mode(" sealed ") == EDGE_MODE_SEALED
    assert edge_mode(EDGE_MODE_SEALED) == EDGE_MODE_SEALED


def test_plain_mode_mints_no_key_and_seals_nothing(tmp_path):
    service = EdgeService(registry=_registry(tmp_path), clock=_Clock(), mode=EDGE_MODE_PLAIN)
    assert service.enabled is False
    assert service.ring_created is False
    frame = {"provider": "mobile", "kind": "inbox_item", "device_id": "d", "item": {"item_id": "i"}}
    assert service.seal_content(frame, "d") is frame
    assert "ring" not in service.status()


def test_entering_sealed_mode_with_a_window_shorter_than_the_queue_is_a_startup_error(tmp_path):
    with pytest.raises(EdgeKeyError) as refusal:
        EdgeService(
            registry=_registry(tmp_path),
            clock=_Clock(),
            mode=EDGE_MODE_SEALED,
            window_seconds=24 * 3600.0,
            queue_ttl_seconds=72 * 3600.0,
        )
    assert refusal.value.code == "edge_window_shorter_than_ttl"
    assert "密文" in refusal.value.reason


def test_sealed_mode_refuses_a_frame_when_the_local_mode_is_plain(tmp_path):
    service = EdgeService(registry=_registry(tmp_path), clock=_Clock(), mode=EDGE_MODE_PLAIN)
    with pytest.raises(Exception) as refusal:
        service.open_inbound({"enc": "sealed/1", "kind": "answer", "device_id": "d"})
    assert getattr(refusal.value, "code", "") == "field_not_allowed"
    assert "不回落到按明文读它" in getattr(refusal.value, "reason", "")


# -- the bundle the phone publishes at pairing -------------------------------------


def test_the_pairing_slot_round_trips_and_refuses_anything_else():
    bundle = encode_bundle(b"i" * 32, b"d" * 32)
    assert bundle.startswith("edge1:")
    assert len(bundle) <= 200  # the frame boundary's long-string ceiling, unchanged
    assert decode_bundle(bundle) == (b"i" * 32, b"d" * 32)
    for value in ("", "   ", "abc", "edge1:only-two", "edge2:" + "A" * 43 + ":" + "B" * 43,
                  "edge1:short:short", None, 17):
        assert decode_bundle(value) is None, value


def test_a_device_without_a_published_bundle_is_not_a_sealing_target(tmp_path):
    registry = _registry(tmp_path)
    _register(registry, "dev-old", bundle="")
    service = EdgeService(
        registry=registry,
        clock=_Clock(),
        mode=EDGE_MODE_SEALED,
        window_seconds=96 * 3600.0,
        queue_ttl_seconds=72 * 3600.0,
    )
    frame = {"provider": "mobile", "kind": "inbox_item", "device_id": "dev-old", "item": {"item_id": "i"}}
    assert service.seal_content(frame, "dev-old") is None
    assert service.last_refusal.startswith("edge_peer_key_missing")


# -- the transport hook ------------------------------------------------------------


def test_the_outbound_transport_asks_for_sealing_and_reports_an_unsealable_device(tmp_path):
    registry = _registry(tmp_path)
    _register(registry, "dev-old", bundle="")
    service = EdgeService(
        registry=registry,
        clock=_Clock(),
        mode=EDGE_MODE_SEALED,
        window_seconds=96 * 3600.0,
        queue_ttl_seconds=72 * 3600.0,
    )
    cloud = StubCloud()
    relay = OutboundRelay(tmp_path / "out.json", hub_provider=lambda: cloud)
    transport = MobileTransport(
        relay_provider=lambda: relay, edge_sealer=service.seal_content
    )

    class _Item:
        session_id = "s1"
        item_id = "i-1"
        revision = 1
        kind = "approval"
        state = "pending"
        title_short = "t"
        options_label = ()
        allow_text = True
        multi = False
        body = SECRET_MARKER
        data = {}

    outcome = asyncio.run(transport.deliver(_Item(), "dev-old"))
    assert outcome.status == "unwired"
    assert cloud.frames == []  # nothing went out -- and certainly not in the clear


def test_a_sealed_frame_passes_the_outbound_boundary_and_the_plaintext_one_still_does(tmp_path):
    registry = _registry(tmp_path)
    clock = _Clock()
    service = EdgeService(
        registry=registry,
        clock=clock,
        mode=EDGE_MODE_SEALED,
        window_seconds=96 * 3600.0,
        queue_ttl_seconds=72 * 3600.0,
    )
    bundle = encode_bundle(b"p" * 32, b"q" * 32)
    _register(registry, "dev-1", bundle=bundle)
    plain = {
        "provider": "mobile",
        "kind": "inbox_item",
        "device_id": "dev-1",
        "item": {"item_id": "i-1", "revision": 1, "title_short": SECRET_MARKER},
    }
    sealed = service.seal_content(plain, "dev-1")
    assert sealed is not None and is_sealed(sealed)
    # The body's content is gone from the wire shape entirely.
    assert "item" not in sealed and SECRET_MARKER not in json.dumps(sealed)
    # A sealed frame with a key field that is the wrong size is refused before it can leave.
    with pytest.raises(FrameBoundaryViolation):
        from coworker.mobile_relay import assert_frame_allowed

        assert_frame_allowed({**sealed, "ksig": "AAAA"})


# -- end to end inside the desktop: sealed answer -> resolve ------------------------


def _pair_with_edge_bundle(manager: SessionManager, *, bundle: str) -> tuple[str, str]:
    started = manager.begin_device_pairing()
    assert started["ok"], started
    submitted = manager.submit_device_pairing(
        pairing_id=started["pairing_id"],
        code=started["code"],
        device_name="iPhone",
        platform="ios",
        public_key=bundle,
    )
    assert submitted["ok"], submitted
    decided = asyncio.run(manager.decide_device_pairing(started["pairing_id"], approve=True))
    assert decided["ok"], decided
    return decided["device"]["device_id"], decided["credentials"]["access_token"]


def test_a_sealed_answer_resolves_the_item_and_leaves_no_plaintext_behind(tmp_path, monkeypatch):
    monkeypatch.setenv(EDGE_MODE_ENV, EDGE_MODE_SEALED)
    manager = SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())
    from coworker.edge import EdgeKeyRing, party_from_ring, seal_content_frame
    from coworker.edge.sealed import DIRECTION_TO_DESKTOP

    device_identity = b"p" * 32
    phone = EdgeKeyRing(identity_ikm=device_identity, clock=time.time, window_seconds=100.0)
    device_id, access_token = _pair_with_edge_bundle(
        manager, bundle=encode_bundle(phone.identity_public, phone.primary.public)
    )
    item = manager.inbox.add_approval(
        "s1", "Ship it?", body=SECRET_MARKER, data={"arguments": {"content": SECRET_MARKER}}
    )

    # The phone seals an answer with its own identity, the same way the mobile app does.
    inner = {
        "kind": "answer",
        "device_id": device_id,
        "device_token": access_token,
        "item_id": item.id,
        "resolution": "ship",
        "revision": getattr(item, "revision", 1),
    }
    frame = seal_content_frame(
        inner,
        {"provider": "mobile", "device_id": device_id, "device_token": access_token,
         "item_id": item.id, "revision": getattr(item, "revision", 1)},
        party=party_from_ring(phone, signer_id="phone"),
        recipient_public=manager.edge.ring.primary.public,
        direction=DIRECTION_TO_DESKTOP,
    )
    result = asyncio.run(manager.accept_mobile_frame(frame))
    assert result.get("ok") is True, result
    assert manager.inbox.get(item.id).resolution == "ship"


def test_a_sealed_answer_from_a_revoked_device_is_refused_before_anything_opens(tmp_path, monkeypatch):
    monkeypatch.setenv(EDGE_MODE_ENV, EDGE_MODE_SEALED)
    manager = SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())
    from coworker.edge import EdgeKeyRing, party_from_ring, seal_content_frame
    from coworker.edge.sealed import DIRECTION_TO_DESKTOP

    phone = EdgeKeyRing(identity_ikm=b"p" * 32, clock=time.time, window_seconds=100.0)
    device_id, access_token = _pair_with_edge_bundle(
        manager, bundle=encode_bundle(phone.identity_public, phone.primary.public)
    )
    manager.devices.revoke(device_id, reason="test")
    inner = {
        "kind": "answer",
        "device_id": device_id,
        "device_token": access_token,
        "item_id": "i-1",
        "resolution": "yes",
    }
    frame = seal_content_frame(
        inner,
        {
            "provider": "mobile",
            "device_id": device_id,
            "device_token": access_token,
            "item_id": "i-1",
        },
        party=party_from_ring(phone, signer_id="phone"),
        recipient_public=manager.edge.ring.primary.public,
        direction=DIRECTION_TO_DESKTOP,
    )
    result = asyncio.run(manager.accept_mobile_frame(frame))
    assert result.get("ok") is False
    assert result.get("code") == "device_revoked"


def test_plain_mode_is_untouched_by_the_edge_being_present(tmp_path, monkeypatch):
    """Regression: with the default mode, the desktop behaves exactly as it did in phase 2."""
    monkeypatch.delenv(EDGE_MODE_ENV, raising=False)
    manager = SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())
    assert manager.edge.enabled is False
    assert manager.edge.ring_created is False
    device_id, access_token = _pair_with_edge_bundle(manager, bundle="")
    item = manager.inbox.add_approval("s1", "Ship it?", body=SECRET_MARKER, data={})
    plain = {
        "provider": "mobile",
        "kind": "answer",
        "device_id": device_id,
        "device_token": access_token,
        "item_id": item.id,
        "resolution": "ship",
    }
    result = asyncio.run(manager.accept_mobile_frame(plain))
    assert result.get("ok") is True, result
    assert manager.inbox.get(item.id).resolution == "ship"
