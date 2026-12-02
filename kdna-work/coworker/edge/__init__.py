"""The encrypted edge (phase 8): content-bearing frames travel sealed, ends hold the keys.

Owner decision (2026-09-19): **the relay forwards ciphertext, never plaintext**. The relay keeps
only the routing judgement ("where does this go"); whether a frame's *content* is allowed moves
back to the two ends that own state -- this desktop and the phone.

This package is the desktop half of that edge:

* :mod:`coworker.edge.crypto` -- HPKE (RFC 9180) `mode_auth`, suite
  DHKEM(X25519, HKDF-SHA256) / HKDF-SHA256 / ChaCha20-Poly1305, one ephemeral key per frame;
* :mod:`coworker.edge.keys` -- the edge key ring: a stable Ed25519 *identity* (what a phone pins
  out of band) plus rotating X25519 *epoch* keys, in the same primary/verifying/window shape the
  relay's signing ring already uses. Private material is memory-only, by construction;
* :mod:`coworker.edge.wire` -- the sealed envelope: the six route fields the relay may read, the
  key-binding fields, the per-frame ephemeral key and the ciphertext, plus the canonical-JSON AAD
  that binds every one of them;
* :mod:`coworker.edge.sealed` -- seal/open a content-bearing frame and re-run the *existing*
  N1-N8 boundary on the recovered inner frame.

The plaintext path is untouched: with ``edge_mode = "plain"`` (the default) nothing in this
package runs and every phase-1..7 assertion holds byte for byte.
"""

from __future__ import annotations

from .crypto import (
    AEAD_NAME,
    KDF_NAME,
    KEM_NAME,
    HPKE_AVAILABLE,
    EdgeCryptoUnavailable,
    open_sealed,
    seal,
)
from .keys import (
    EDGE_DEFAULT_WINDOW_SECONDS,
    EdgeKeyError,
    EdgeKeyRing,
    edge_window_covers_ttl,
    desktop_identity_fingerprint,
)
from .sealed import (
    CODE_EDGE_KEY_RETIRED,
    CODE_EDGE_UNAUTHENTICATED,
    DIRECTION_TO_DESKTOP,
    DIRECTION_TO_DEVICE,
    EdgeParty,
    SealedRefused,
    check_sealed_frame,
    hpke_info,
    open_content_frame,
    party_from_ring,
    seal_content_frame,
)
from .wire import (
    ENVELOPE_FIELD,
    ENVELOPE_PLAINTEXT,
    ENVELOPE_SEALED,
    CONTENT_KINDS,
    ROUTE_FIELDS,
    SEALED_FIELDS,
    canonical_aad,
    declared_mode,
)

__all__ = [
    "AEAD_NAME",
    "CODE_EDGE_KEY_RETIRED",
    "CODE_EDGE_UNAUTHENTICATED",
    "CONTENT_KINDS",
    "DIRECTION_TO_DESKTOP",
    "DIRECTION_TO_DEVICE",
    "EDGE_DEFAULT_WINDOW_SECONDS",
    "ENVELOPE_FIELD",
    "ENVELOPE_PLAINTEXT",
    "ENVELOPE_SEALED",
    "HPKE_AVAILABLE",
    "KDF_NAME",
    "KEM_NAME",
    "ROUTE_FIELDS",
    "SEALED_FIELDS",
    "EdgeCryptoUnavailable",
    "EdgeKeyError",
    "EdgeKeyRing",
    "EdgeParty",
    "SealedRefused",
    "canonical_aad",
    "check_sealed_frame",
    "declared_mode",
    "desktop_identity_fingerprint",
    "edge_window_covers_ttl",
    "hpke_info",
    "open_content_frame",
    "open_sealed",
    "party_from_ring",
    "seal",
    "seal_content_frame",
]
