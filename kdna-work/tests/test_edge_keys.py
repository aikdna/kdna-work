"""Phase 8: the edge key ring -- windows, rotation, and the "never on disk" property.

The window shape is copied from the relay's signing ring on purpose (design 2.4-1): operators
should have one rotation story, not two. What is *not* copied is where the material lives -- a
signing ring keeps a seed in the state directory, and this ring must never do that. So the second
half of this file is a set of structural assertions about what does not exist.
"""

from __future__ import annotations

import hashlib
import inspect

import pytest

from coworker.edge import keys as edge_keys
from coworker.edge.keys import (
    EDGE_DEFAULT_WINDOW_SECONDS,
    EdgeKeyError,
    EdgeKeyRing,
    desktop_identity_fingerprint,
    edge_window_covers_ttl,
)


class _Clock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _ring(clock: _Clock, **kwargs) -> EdgeKeyRing:
    return EdgeKeyRing(identity_ikm=b"i" * 32, clock=clock, **kwargs)


# -- the window rule ---------------------------------------------------------------


def test_the_default_window_covers_the_longest_queue_the_relay_holds():
    """2.4-3: ``window >= TTL``, with the 72 h answer queue as the binding constraint."""
    assert edge_window_covers_ttl(EDGE_DEFAULT_WINDOW_SECONDS, 72 * 3600.0)
    assert EDGE_DEFAULT_WINDOW_SECONDS >= 72 * 3600.0
    assert not edge_window_covers_ttl(24 * 3600.0, 72 * 3600.0)
    # The signing ring's 24 h overlap is deliberately *not* reused as the edge default.
    assert EDGE_DEFAULT_WINDOW_SECONDS != 24 * 3600.0


# -- rotation ----------------------------------------------------------------------


def test_a_rotation_demotes_the_old_primary_into_a_verifying_window():
    clock = _Clock()
    ring = _ring(clock, window_seconds=100.0)
    first = ring.primary.epoch
    second = ring.rotate()
    assert second.epoch != first
    assert ring.primary.epoch == second.epoch
    old = ring.find(first)
    assert old is not None and old.state == "verifying"
    assert old.retire_at == pytest.approx(clock.now + 100.0)


def test_the_old_epoch_stays_open_inside_its_window_and_is_named_after_it():
    clock = _Clock()
    ring = _ring(clock, window_seconds=100.0)
    first = ring.primary.epoch
    ring.rotate()
    clock.now += 99.0
    assert ring.openable(first).epoch == first
    clock.now += 2.0
    with pytest.raises(EdgeKeyError) as refusal:
        ring.openable(first)
    assert refusal.value.code == "edge_key_retired"
    assert "窗口" in refusal.value.reason


def test_an_epoch_this_ring_never_had_is_a_retirement_not_an_authentication_failure():
    ring = _ring(_Clock())
    with pytest.raises(EdgeKeyError) as refusal:
        ring.openable("0123456789abcdef")
    assert refusal.value.code == "edge_key_retired"


def test_retiring_early_closes_the_window_without_waiting():
    clock = _Clock()
    ring = _ring(clock, window_seconds=10_000.0)
    first = ring.primary.epoch
    ring.rotate()
    assert ring.retire(first) is True
    with pytest.raises(EdgeKeyError):
        ring.openable(first)
    assert ring.retire(first) is False  # already retired: not a second state transition


def test_a_retired_epoch_is_pruned_once_its_window_has_passed():
    clock = _Clock()
    ring = _ring(clock, window_seconds=100.0)
    first = ring.primary.epoch
    ring.rotate()
    assert ring.prune() == 0
    clock.now += 101.0
    assert ring.prune() == 1
    assert ring.find(first) is None


# -- the identity a phone pins -----------------------------------------------------


def test_the_fingerprint_is_short_stable_and_domain_separated():
    identity = b"a" * 32
    fingerprint = desktop_identity_fingerprint(identity)
    assert len(fingerprint) == edge_keys.EDGE_FINGERPRINT_CHARS
    assert desktop_identity_fingerprint(identity) == fingerprint
    assert desktop_identity_fingerprint(b"b" * 32) != fingerprint
    # Not the bare hash of the key: the same bytes must not be replayable as another identifier.
    assert fingerprint != hashlib.sha256(identity).hexdigest()[: len(fingerprint)]


def test_binding_signatures_verify_only_for_the_epoch_they_were_made_for():
    ring = _ring(_Clock())
    epoch = ring.primary.epoch
    signature = ring.sign_binding(epoch=epoch, dh_public=ring.primary.public)
    assert edge_keys.verify_binding(
        ring.identity_public, epoch=epoch, dh_public=ring.primary.public, signature=signature
    )
    assert not edge_keys.verify_binding(
        ring.identity_public, epoch="other-epoch", dh_public=ring.primary.public, signature=signature
    )
    assert not edge_keys.verify_binding(
        ring.identity_public, epoch=epoch, dh_public=b"z" * 32, signature=signature
    )
    assert not edge_keys.verify_binding(
        b"not-a-key", epoch=epoch, dh_public=ring.primary.public, signature=signature
    )


# -- "never on disk, never in a log" ------------------------------------------------


def test_the_ring_has_no_persistence_path_at_all():
    """The property is structural, not a promise: there is nothing to call.

    A ``save``/``dump``/``to_json`` that a future caller could reach for is exactly how key
    material ends up in a state directory, so the absence is asserted rather than reviewed.
    """
    forbidden = {"save", "dump", "to_json", "to_dict", "write", "persist", "export"}
    assert not (forbidden & set(dir(EdgeKeyRing)))
    assert not (forbidden & set(dir(edge_keys.EdgeEpoch)))
    source = inspect.getsource(edge_keys)
    for marker in ("open(", "write_text", "write_bytes", "json.dump", "Path("):
        assert marker not in source, f"edge/keys.py must not reach for {marker!r}"


def test_no_repr_or_view_reaches_private_material():
    clock = _Clock()
    ring = _ring(clock, window_seconds=100.0)
    secret = ring.primary.ikm.hex()
    identity_secret = ring.identity_private_ikm().hex()
    assert secret not in repr(ring.primary)
    assert identity_secret not in repr(ring)
    published = repr(ring.public_document())
    assert secret not in published
    assert identity_secret not in published
    assert published.count("kdh") == 1
