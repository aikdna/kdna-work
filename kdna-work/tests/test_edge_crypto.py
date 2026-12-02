"""Phase 8: the HPKE core, pinned against the frozen cross-implementation vectors.

`tests/fixtures/edge_hpke_vectors.json` is carried **byte-identically** across three components: this
desktop host, the cross-device relay (which must never gain a way to open it), and the mobile client
(which opens it with `@hpke/core`). One file, two independent implementations, and the same answer
out of both -- which is the whole reason the design chose a standard suite over a home-made one.

Two sha256 side-by-side, like every other cross-repo contract fixture in this repository: the
digest is asserted here and in the sibling checkouts, so a one-byte edit on either side is a red
test rather than a silent divergence.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from coworker.edge import crypto, wire

FIXTURE = Path(__file__).parent / "fixtures" / "edge_hpke_vectors.json"

#: Pinned digest of the frozen vector file. The relay and mobile checkouts assert the same value.
VECTORS_SHA256 = "9b3edf0159149a307b921990340f508cde40128aeea632417343c7d688479819"


def _vectors() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.skipif(not crypto.available(), reason="pyhpke is not installed")
def test_the_vector_file_is_the_one_every_repository_frozen():
    digest = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert digest == VECTORS_SHA256, (
        "edge_hpke_vectors.json changed. It is a cross-repository contract: "
        "re-freeze it in the relay and mobile companion too, with the same digest."
    )


@pytest.mark.skipif(not crypto.available(), reason="pyhpke is not installed")
def test_the_suite_is_the_one_the_design_names():
    doc = _vectors()
    assert doc["suite"] == "HPKE[DHKEM(X25519, HKDF-SHA256)|HKDF-SHA256|ChaCha20-Poly1305]"
    assert crypto.suite_identifier() == doc["suite"]
    assert crypto.HPKE_REQUIREMENT == "pyhpke==0.6.5"


@pytest.mark.skipif(not crypto.available(), reason="pyhpke is not installed")
def test_every_frozen_vector_seals_and_opens_to_the_pinned_bytes():
    for case in _vectors()["hpke_cases"]:
        recipient_ikm = bytes.fromhex(case["recipient_ikm"])
        sender_ikm = bytes.fromhex(case["sender_ikm"])
        info = bytes.fromhex(case["info"])
        aad = bytes.fromhex(case["aad"])
        plaintext = bytes.fromhex(case["plaintext"])
        enc, ct = crypto.seal(
            plaintext,
            recipient_public=crypto.derive_public(recipient_ikm),
            sender_ikm=sender_ikm,
            info=info,
            aad=aad,
            ephemeral_ikm=bytes.fromhex(case["ephemeral_ikm"]),
        )
        assert enc.hex() == case["enc"], case["name"]
        assert ct.hex() == case["ct"], case["name"]
        assert (
            crypto.open_sealed(
                enc,
                ct,
                recipient_ikm=recipient_ikm,
                sender_public=crypto.derive_public(sender_ikm),
                info=info,
                aad=aad,
            )
            == plaintext
        )


@pytest.mark.skipif(not crypto.available(), reason="pyhpke is not installed")
def test_a_wrong_associated_data_never_opens():
    """E5's root: the same bytes, one different routing field, no plaintext."""
    case = _vectors()["hpke_cases"][0]
    recipient_ikm = bytes.fromhex(case["recipient_ikm"])
    sender_ikm = bytes.fromhex(case["sender_ikm"])
    with pytest.raises(crypto.SealedOpenFailed) as refusal:
        crypto.open_sealed(
            bytes.fromhex(case["enc"]),
            bytes.fromhex(case["ct"]),
            recipient_ikm=recipient_ikm,
            sender_public=crypto.derive_public(sender_ikm),
            info=bytes.fromhex(case["info"]),
            aad=bytes.fromhex(case["aad"]) + b"!",
        )
    assert refusal.value.code == "edge_unauthenticated"


def test_the_canonical_aad_is_the_pinned_bytes():
    for case in _vectors()["aad_cases"]:
        assert wire.canonical_aad(case["frame"]).hex() == case["canonical_aad_hex"]


def test_the_canonical_aad_ignores_exactly_two_fields():
    """``ct`` and ``eph`` are the only fields outside the AAD -- and the reason is in the docstring.

    ``ct`` cannot be an input to its own associated data. ``eph`` is a key-agreement input, so
    tampering with it changes the derived key and the AEAD already covers it. Everything else binds.
    """
    base = {"enc": "sealed/1", "kind": "answer", "device_id": "d1", "item_id": "i1", "revision": 1}
    without = wire.canonical_aad(base)
    assert wire.canonical_aad({**base, "ct": "AAAA"}) == without
    assert wire.canonical_aad({**base, "eph": "BBBB"}) == without
    for name, value in (
        ("device_id", "d2"),
        ("item_id", "i2"),
        ("revision", 2),
        ("kind", "inbox_item"),
        ("enc", "plain/1"),
    ):
        assert wire.canonical_aad({**base, name: value}) != without, name


def test_a_value_that_cannot_round_trip_between_the_two_json_writers_is_refused():
    with pytest.raises(wire.WireError):
        wire.canonical_aad({"item_id": "itém-1"})
    with pytest.raises(wire.WireError):
        wire.canonical_aad({"revision": True})
    with pytest.raises(wire.WireError):
        wire.canonical_aad({"revision": -1})
    with pytest.raises(wire.WireError):
        wire.canonical_aad({"item_id": {"nested": "object"}})
