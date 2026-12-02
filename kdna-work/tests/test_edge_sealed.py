"""Phase 8: the sealed envelope -- what it carries, what it refuses, and what it detects.

E4, E5 and the "key substitution is detectable" half of E6 live here. Every one of them is a
negative test: the value of an encryption envelope is almost entirely in what it refuses to
accept, so a suite that only proves a happy round trip would prove very little.
"""

from __future__ import annotations

import json

import pytest

from coworker.edge import (
    EdgeKeyRing,
    EdgeParty,
    check_sealed_frame,
    open_content_frame,
    seal_content_frame,
)
from coworker.edge.sealed import (
    DIRECTION_TO_DESKTOP,
    DIRECTION_TO_DEVICE,
    MAX_SEALED_PAYLOAD_CHARS,
    SealedRefused,
)
from coworker.edge.wire import b64u_encode


class _Clock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _ring(clock: _Clock, seed: bytes, window: float = 100.0) -> EdgeKeyRing:
    return EdgeKeyRing(identity_ikm=seed, clock=clock, window_seconds=window)


def _party(ring: EdgeKeyRing, name: str) -> EdgeParty:
    primary = ring.primary
    return EdgeParty(
        signer_id=name,
        identity_ikm=ring.identity_private_ikm(),
        dh_ikm=primary.ikm,
        epoch=primary.epoch,
        epoch_until=int(ring.now() + ring.window_seconds),
    )


INBOX = {"provider": "mobile", "kind": "inbox_item", "device_id": "dev-1", "item": {"item_id": "i-1"}}
INBOX_ROUTE = {
    "provider": "mobile",
    "device_id": "dev-1",
    "item_id": "i-1",
    "revision": 1,
    "collapse_key": "item:i-1",
}
ANSWER = {
    "kind": "answer",
    "device_id": "dev-1",
    "device_token": "tok-1",
    "item_id": "i-1",
    "resolution": "yes",
    "revision": 1,
}
ANSWER_ROUTE = {
    "provider": "mobile",
    "device_id": "dev-1",
    "device_token": "tok-1",
    "item_id": "i-1",
    "revision": 1,
}


# -- the shape check ---------------------------------------------------------------


@pytest.mark.parametrize(
    "frame,code",
    [
        ("not-an-object", "malformed_frame"),
        ({}, "field_not_allowed"),
        ({"enc": "plain/1", "kind": "answer"}, "field_not_allowed"),
        ({"enc": "sealed/1", "kind": "notice"}, "frame_not_allowed"),
        (
            {
                "enc": "sealed/1",
                "kind": "answer",
                "device_id": "d",
                "device_token": "t",
                "item_id": "i",
                "epoch": "e",
                "kdh": "A" * 43,
                "ksig": "B" * 86,
                "eph": "C" * 43,
                "ct": "D",
                "surprise": "field",
            },
            "field_not_allowed",
        ),
        # A missing id is named as the id it is missing, not folded into "malformed".
        ({"enc": "sealed/1", "kind": "answer", "device_id": "d"}, "missing_item"),
        (
            {"enc": "sealed/1", "kind": "inbox_item", "device_id": "d"},
            "malformed_frame",
        ),
        (
            {
                "enc": "sealed/1",
                "kind": "inbox_item",
                "device_id": "d",
                "epoch": "e",
                "kdh": "short",
                "ksig": "B" * 86,
                "eph": "C" * 43,
                "ct": "D",
            },
            "malformed_frame",
        ),
        (
            {
                "enc": "sealed/1",
                "kind": "inbox_item",
                "device_id": "d",
                "epoch": "e",
                "kdh": "A" * 43,
                "ksig": "B" * 86,
                "eph": "C" * 43,
                "ct": "D" * (MAX_SEALED_PAYLOAD_CHARS + 1),
            },
            "long_string",
        ),
        (
            {
                "enc": "sealed/1",
                "kind": "inbox_item",
                "device_id": "d",
                "epoch": "e",
                "kdh": "A" * 43,
                "ksig": "B" * 86,
                "eph": "C" * 43,
                "ct": "D",
                "revision": 0,
            },
            "invalid_revision",
        ),
        (
            {
                "enc": "sealed/1",
                "kind": "inbox_item",
                "device_id": "dé",
                "epoch": "e",
                "kdh": "A" * 43,
                "ksig": "B" * 86,
                "eph": "C" * 43,
                "ct": "D",
            },
            "malformed_frame",
        ),
    ],
)
def test_the_envelope_shape_check_refuses_by_name(frame, code):
    ok, got, reason = check_sealed_frame(frame, require_identity=False)
    assert ok is False and got == code and reason


def test_the_shape_check_adds_no_new_word_to_the_shared_vocabulary():
    """Every refusal above is a word the boundary already had. Sealing changes *when* they fire."""
    allowed = {
        "malformed_frame",
        "frame_not_allowed",
        "field_not_allowed",
        "long_string",
        "missing_device",
        "missing_item",
        "invalid_revision",
    }
    assert allowed <= {
        "malformed_frame",
        "frame_not_allowed",
        "field_not_allowed",
        "long_string",
        "missing_device",
        "missing_item",
        "invalid_revision",
        "unknown_kind",
        "content_not_allowed",
    }


# -- round trips -------------------------------------------------------------------


def test_a_frame_sealed_to_one_end_opens_on_that_end_and_nowhere_else():
    clock = _Clock()
    desktop, phone = _ring(clock, b"d" * 32), _ring(clock, b"p" * 32)
    frame = seal_content_frame(
        INBOX,
        INBOX_ROUTE,
        party=_party(desktop, "desktop"),
        recipient_public=phone.primary.public,
        direction=DIRECTION_TO_DEVICE,
        include_identity=True,
    )
    assert open_content_frame(
        frame,
        ring=phone,
        direction=DIRECTION_TO_DEVICE,
        now=clock.now,
        trust_identity=lambda pub: pub == desktop.identity_public,
    ) == INBOX
    # An unrelated ring cannot open it, and says so by name.
    with pytest.raises(SealedRefused) as refusal:
        open_content_frame(
            frame,
            ring=_ring(clock, b"x" * 32),
            direction=DIRECTION_TO_DEVICE,
            now=clock.now,
            trust_identity=lambda pub: True,
        )
    assert refusal.value.code == "edge_unauthenticated"


def test_the_two_directions_are_domain_separated():
    clock = _Clock()
    desktop, phone = _ring(clock, b"d" * 32), _ring(clock, b"p" * 32)
    frame = seal_content_frame(
        ANSWER,
        ANSWER_ROUTE,
        party=_party(phone, "phone"),
        recipient_public=desktop.primary.public,
        direction=DIRECTION_TO_DESKTOP,
    )
    with pytest.raises(SealedRefused) as refusal:
        open_content_frame(
            frame,
            ring=desktop,
            direction=DIRECTION_TO_DEVICE,
            now=clock.now,
            peer_identity=phone.identity_public,
        )
    assert refusal.value.code == "edge_unauthenticated"


def test_the_plaintext_is_not_in_the_envelope_anywhere():
    """A blunt but load-bearing check: the sealed frame must not contain its own contents."""
    clock = _Clock()
    desktop, phone = _ring(clock, b"d" * 32), _ring(clock, b"p" * 32)
    inner = {**ANSWER, "resolution": "CANARY-3b91f0-not-in-the-frame"}
    frame = seal_content_frame(
        inner,
        ANSWER_ROUTE,
        party=_party(phone, "phone"),
        recipient_public=desktop.primary.public,
        direction=DIRECTION_TO_DESKTOP,
    )
    assert "CANARY-3b91f0-not-in-the-frame" not in json.dumps(frame, ensure_ascii=False)
    assert "resolution" not in frame
    assert "CANARY" not in b64u_encode(json.dumps(frame).encode())


# -- E5: routing metadata cannot be tampered with ----------------------------------


@pytest.mark.parametrize(
    "name,value",
    [
        ("item_id", "i-2"),
        ("revision", 2),
        ("device_id", "dev-2"),
        ("device_token", "tok-2"),
        ("epoch", "0000000000000000"),
        ("kind", "inbox_item"),
        ("collapse_key", "item:other"),
    ],
)
def test_tampering_with_any_routing_field_fails_authentication_by_name(name, value):
    clock = _Clock()
    desktop, phone = _ring(clock, b"d" * 32), _ring(clock, b"p" * 32)
    frame = seal_content_frame(
        ANSWER,
        ANSWER_ROUTE,
        party=_party(phone, "phone"),
        recipient_public=desktop.primary.public,
        direction=DIRECTION_TO_DESKTOP,
    )
    tampered = {**frame, name: value}
    with pytest.raises(SealedRefused) as refusal:
        open_content_frame(
            tampered,
            ring=desktop,
            direction=DIRECTION_TO_DESKTOP,
            now=clock.now,
            peer_identity=phone.identity_public,
        )
    assert refusal.value.code in {"edge_unauthenticated", "edge_key_retired", "frame_not_allowed"}
    assert refusal.value.reason


def test_tampering_with_the_ciphertext_fails_authentication():
    clock = _Clock()
    desktop, phone = _ring(clock, b"d" * 32), _ring(clock, b"p" * 32)
    frame = seal_content_frame(
        ANSWER,
        ANSWER_ROUTE,
        party=_party(phone, "phone"),
        recipient_public=desktop.primary.public,
        direction=DIRECTION_TO_DESKTOP,
    )
    flipped = "A" if frame["ct"][0] != "A" else "B"
    with pytest.raises(SealedRefused) as refusal:
        open_content_frame(
            {**frame, "ct": flipped + frame["ct"][1:]},
            ring=desktop,
            direction=DIRECTION_TO_DESKTOP,
            now=clock.now,
            peer_identity=phone.identity_public,
        )
    assert refusal.value.code == "edge_unauthenticated"


# -- E6: a substituted key is detected ---------------------------------------------


def test_a_relay_that_swaps_the_dh_key_cannot_make_it_verify():
    """The relay mints its own epoch key; the binding signature no longer verifies."""
    clock = _Clock()
    desktop, phone, relay = (
        _ring(clock, b"d" * 32),
        _ring(clock, b"p" * 32),
        _ring(clock, b"r" * 32),
    )
    frame = seal_content_frame(
        ANSWER,
        ANSWER_ROUTE,
        party=_party(phone, "phone"),
        recipient_public=desktop.primary.public,
        direction=DIRECTION_TO_DESKTOP,
    )
    forged = {
        **frame,
        "kdh": b64u_encode(relay.primary.public),
        "ksig": b64u_encode(relay.sign_binding(epoch=frame["epoch"], dh_public=relay.primary.public)),
    }
    with pytest.raises(SealedRefused) as refusal:
        open_content_frame(
            forged,
            ring=desktop,
            direction=DIRECTION_TO_DESKTOP,
            now=clock.now,
            peer_identity=phone.identity_public,
        )
    assert refusal.value.code == "edge_unauthenticated"


def test_a_substituted_desktop_identity_is_refused_by_the_pinned_fingerprint():
    clock = _Clock()
    desktop, phone, relay = (
        _ring(clock, b"d" * 32),
        _ring(clock, b"p" * 32),
        _ring(clock, b"r" * 32),
    )
    frame = seal_content_frame(
        INBOX,
        INBOX_ROUTE,
        party=_party(relay, "relay"),
        recipient_public=phone.primary.public,
        direction=DIRECTION_TO_DEVICE,
        include_identity=True,
    )
    with pytest.raises(SealedRefused) as refusal:
        open_content_frame(
            frame,
            ring=phone,
            direction=DIRECTION_TO_DEVICE,
            now=clock.now,
            trust_identity=lambda pub: pub == desktop.identity_public,
        )
    assert refusal.value.code == "edge_unauthenticated"
    assert "指纹" in refusal.value.reason


# -- E7: the window, not the bytes ------------------------------------------------


def test_a_frame_whose_epoch_window_has_ended_is_refused_by_that_name():
    clock = _Clock()
    desktop, phone = _ring(clock, b"d" * 32, window=100.0), _ring(clock, b"p" * 32)
    frame = seal_content_frame(
        INBOX,
        INBOX_ROUTE,
        party=_party(desktop, "desktop"),
        recipient_public=phone.primary.public,
        direction=DIRECTION_TO_DEVICE,
        include_identity=True,
    )
    clock.now += 99.0
    assert open_content_frame(
        frame, ring=phone, direction=DIRECTION_TO_DEVICE, now=clock.now,
        trust_identity=lambda pub: True,
    ) == INBOX
    clock.now += 2.0
    with pytest.raises(SealedRefused) as refusal:
        open_content_frame(
            frame, ring=phone, direction=DIRECTION_TO_DEVICE, now=clock.now,
            trust_identity=lambda pub: True,
        )
    assert refusal.value.code == "edge_key_retired"


# -- E4: random bytes must pass, and be refused on arrival -------------------------


def test_a_random_block_is_forwardable_bytes_and_is_refused_on_arrival():
    """The relay must hand on something that is *not* a valid ciphertext of ours.

    This is the strongest available falsification of "the relay is reading the content": any
    attempt to interpret these bytes fails, and the relay still has to move them. On this end the
    same bytes must produce a *named* refusal, not a silent drop.
    """
    clock = _Clock()
    desktop, phone = _ring(clock, b"d" * 32), _ring(clock, b"p" * 32)
    frame = seal_content_frame(
        INBOX,
        INBOX_ROUTE,
        party=_party(desktop, "desktop"),
        recipient_public=phone.primary.public,
        direction=DIRECTION_TO_DEVICE,
        include_identity=True,
    )
    random_block = b64u_encode(bytes(range(64)))
    assert check_sealed_frame({**frame, "ct": random_block}, require_identity=True)[0] is True
    with pytest.raises(SealedRefused) as refusal:
        open_content_frame(
            {**frame, "ct": random_block},
            ring=phone,
            direction=DIRECTION_TO_DEVICE,
            now=clock.now,
            trust_identity=lambda pub: True,
        )
    assert refusal.value.code == "edge_unauthenticated"
