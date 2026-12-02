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
from .handoff import (
    MATERIAL_HANDOFF_SCHEMA,
    HandoffSource,
    MaterialHandoffEnvelope,
    MaterialHandoffError,
    MaterialHandoffTracker,
    parse_material_handoff,
    reconcile_material_handoff,
)
from .identity_store import (
    IDENTITY_KEY_FILENAME,
    IDENTITY_SEED_BYTES,
    default_identity_store_path,
    ensure_identity_fingerprint,
    load_or_create_identity_seed,
    persisted_identity_fingerprint,
    read_identity_seed,
    rotate_identity_seed,
)
from .keys import (
    EDGE_DEFAULT_WINDOW_SECONDS,
    EdgeKeyError,
    EdgeKeyRing,
    edge_window_covers_ttl,
    desktop_identity_fingerprint,
)
from .pairing import (
    PAIRING_BUNDLE_SCHEMA,
    PAIRING_FORMAT_B64U16,
    PAIRING_FORMAT_HEX32,
    PAIRING_ID_B64U16_RE,
    PAIRING_ID_HEX32_RE,
    WELCOME_FRAME_PURPOSE,
    WELCOME_ITEM_PREFIX,
    PairingBundleError,
    PairingInviteBundle,
    build_pairing_invite_bundle,
    build_welcome_identity_inner,
    classify_pairing_id,
    is_valid_pairing_id,
    parse_pairing_invite_bundle,
    validate_pairing_id,
    verify_welcome_identity_frame,
)
from .provenance import (
    SOURCE_KIND_NONE,
    SOURCE_KIND_PHONE_SELECTED,
    SOURCE_KIND_WORKSPACE_ACTIVE,
    VALID_SOURCE_KINDS,
    FrozenTaskJudgmentSnapshot,
    JudgmentProvenanceError,
    TaskJudgmentIsolationRegistry,
    TaskJudgmentProvenance,
    attach_provenance_to_direct_body,
    attach_provenance_to_relay_completion,
    build_judgment_provenance,
)
from .receipts import (
    ASK_USER_RECEIPT_OUTCOMES,
    ASK_USER_RECEIPT_TYPE,
    OUTCOME_ANSWERED_ELSEWHERE,
    OUTCOME_APPLIED,
    OUTCOME_EXPIRED,
    AskUserConsumptionReceipt,
    AskUserReceiptError,
    sign_ask_user_receipt,
    verify_ask_user_receipt,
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
    "ASK_USER_RECEIPT_OUTCOMES",
    "ASK_USER_RECEIPT_TYPE",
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
    "IDENTITY_KEY_FILENAME",
    "IDENTITY_SEED_BYTES",
    "KDF_NAME",
    "KEM_NAME",
    "MATERIAL_HANDOFF_SCHEMA",
    "OUTCOME_ANSWERED_ELSEWHERE",
    "OUTCOME_APPLIED",
    "OUTCOME_EXPIRED",
    "PAIRING_BUNDLE_SCHEMA",
    "PAIRING_FORMAT_B64U16",
    "PAIRING_FORMAT_HEX32",
    "PAIRING_ID_B64U16_RE",
    "PAIRING_ID_HEX32_RE",
    "ROUTE_FIELDS",
    "SEALED_FIELDS",
    "SOURCE_KIND_NONE",
    "SOURCE_KIND_PHONE_SELECTED",
    "SOURCE_KIND_WORKSPACE_ACTIVE",
    "VALID_SOURCE_KINDS",
    "WELCOME_FRAME_PURPOSE",
    "WELCOME_ITEM_PREFIX",
    "AskUserConsumptionReceipt",
    "AskUserReceiptError",
    "EdgeCryptoUnavailable",
    "EdgeKeyError",
    "EdgeKeyRing",
    "EdgeParty",
    "FrozenTaskJudgmentSnapshot",
    "HandoffSource",
    "JudgmentProvenanceError",
    "MaterialHandoffEnvelope",
    "MaterialHandoffError",
    "MaterialHandoffTracker",
    "PairingBundleError",
    "PairingInviteBundle",
    "SealedRefused",
    "TaskJudgmentIsolationRegistry",
    "TaskJudgmentProvenance",
    "attach_provenance_to_direct_body",
    "attach_provenance_to_relay_completion",
    "build_judgment_provenance",
    "build_pairing_invite_bundle",
    "build_welcome_identity_inner",
    "canonical_aad",
    "check_sealed_frame",
    "classify_pairing_id",
    "declared_mode",
    "default_identity_store_path",
    "desktop_identity_fingerprint",
    "edge_window_covers_ttl",
    "ensure_identity_fingerprint",
    "hpke_info",
    "is_valid_pairing_id",
    "load_or_create_identity_seed",
    "open_content_frame",
    "open_sealed",
    "parse_material_handoff",
    "parse_pairing_invite_bundle",
    "party_from_ring",
    "persisted_identity_fingerprint",
    "read_identity_seed",
    "reconcile_material_handoff",
    "rotate_identity_seed",
    "seal",
    "seal_content_frame",
    "sign_ask_user_receipt",
    "validate_pairing_id",
    "verify_ask_user_receipt",
    "verify_welcome_identity_frame",
]
