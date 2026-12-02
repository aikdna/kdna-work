"""The sealed envelope's shape: what the relay may read, and what binds the rest.

Phase 7 reserved one named slot (``enc``) for exactly this. Phase 8 gives it a second value and,
with it, a second *reading discipline*:

===============  ==============================================  ==========================
token            who reads the inside                           when
===============  ==============================================  ==========================
``plain/1``      the relay's N1-N8 whitelist (fields visible)    development / self-hosted
``sealed/1``     nobody but the two ends                         production shape
===============  ==============================================  ==========================

A sealed frame is *flat*: the routing block sits at the top level (the relay must be able to read
it without knowing anything about the payload) and the payload is one opaque string, ``ct``.

The AAD is the canonical JSON of the frame **minus ``eph`` and ``ct``**. One rule, and E5
("routing metadata cannot be tampered with") falls out of it: change ``item_id``, ``revision``,
``epoch``, the device id or the key binding, and the receiver's AEAD open fails by name instead of
quietly accepting a frame that was routed somewhere else.

``eph`` is excluded because it is not *additional* data -- it is a key-agreement input. Tampering
with it changes the derived AEAD key, so the AEAD itself already authenticates it, and excluding it
keeps the rule buildable in one pass on both ends (the ciphertext cannot be an input to its own
associated data).

Canonical JSON is pinned to printable ASCII on purpose. Python's ``json.dumps`` and JavaScript's
``JSON.stringify`` agree byte-for-byte on ASCII with no escapes; they do **not** agree on
non-ASCII (``ensure_ascii`` vs UTF-8). Rather than hope, every sealing path validates its routing
values against :data:`SAFE_VALUE` and refuses anything else *before* a frame is built.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Mapping

# -- the envelope slot -----------------------------------------------------------------

#: The reserved top-level slot (phase 7). Nothing else in the frame layer may name a mode.
ENVELOPE_FIELD = "enc"

#: What "no slot at all" already means. A plaintext frame carries nothing extra.
ENVELOPE_PLAINTEXT = "plain/1"

#: The phase-8 token: mode and version travel together in one value.
ENVELOPE_SEALED = "sealed/1"

#: The two kinds whose *bodies* the relay used to read. Every other kind is metadata by
#: construction (the N1-N8 lists already make that true), so sealing them buys nothing -- and
#: pairing cannot be sealed, because it is where the keys come from.
CONTENT_KINDS = frozenset({"inbox_item", "answer"})

#: The routing block: what the relay is allowed to read off a sealed frame. Deliberately exactly
#: the fields the relay already needs to forward, queue, dedup, fold and TTL -- no more.
#:
#: ``provider`` is in here rather than injected by the relay, because the relay's other write path
#: prepends it and a sealed frame must arrive **byte for byte** as the sender wrote it (E2). The
#: sender writes the tag it would have been given anyway.
#:
#: ``device_token`` is in here because it is a *channel admission* credential, not content: the
#: relay already holds it, and the design keeps the two layers apart (token = who may connect,
#: edge key = who may read). It is inside the AAD, so it cannot be swapped without detection.
ROUTE_FIELDS = frozenset(
    {
        "provider",
        "kind",
        "device_id",
        "device_token",
        "item_id",
        "revision",
        "collapse_key",
        "client_nonce",
    }
)

#: The public key material a sealed frame carries so that the *other* end can check who sealed it
#: without the relay being trusted for it (design section 2.2). ``epoch_until`` is the sender's own
#: window end, in seconds since the epoch, so the receiver can apply "window ended -> named
#: refusal" without having to hold state about a peer's clock.
KEY_FIELDS = frozenset({"epoch", "epoch_until", "kdh", "ksig", "kds"})

#: The per-frame ephemeral public key and the ciphertext. ``ct`` is the one field excluded from
#: the AAD (it is the thing being authenticated).
PAYLOAD_FIELDS = frozenset({"eph", "ct"})

#: Every top-level field a sealed frame may carry. Anything else is a named refusal, not a shrug.
SEALED_FIELDS = frozenset(ROUTE_FIELDS | KEY_FIELDS | PAYLOAD_FIELDS | {ENVELOPE_FIELD})

#: Fields every sealed frame must carry, before any kind-specific requirement.
SEALED_REQUIRED = frozenset({"kind", "device_id", "epoch", "kdh", "ksig", "eph", "ct"})

# -- canonicalisation ------------------------------------------------------------------

#: Printable ASCII, no double quote, no backslash. Both serializers agree byte-for-byte here and
#: neither has to escape anything.
SAFE_VALUE = re.compile(r"^[ -!#-\[\]-~]*$")

_B64U_ALPHABET = re.compile(r"^[A-Za-z0-9_-]*$")


class WireError(ValueError):
    """A frame cannot be canonicalised, so it must never be sealed or opened."""


def b64u_encode(raw: bytes) -> str:
    """Unpadded base64url -- the one encoding every edge field uses."""
    return base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    """Decode unpadded base64url, refusing anything that is not that alphabet."""
    value = str(text or "")
    if not _B64U_ALPHABET.match(value):
        raise WireError("字段不是合法的 base64url")
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:  # pragma: no cover - alphabet pinned above
        raise WireError(f"字段不是合法的 base64url：{exc}") from exc


def _canonical_value(value: Any) -> Any:
    """The one JSON value shape a routing field may take: ASCII string, or a positive integer."""
    if isinstance(value, bool):
        raise WireError("路由字段不接受布尔值")
    if isinstance(value, int):
        if value < 0:
            raise WireError("路由字段的整数不得为负")
        return value
    if isinstance(value, str):
        if not SAFE_VALUE.match(value):
            raise WireError("路由字段必须是可打印 ASCII（两端 canonical JSON 逐字节一致的前提）")
        return value
    raise WireError(f"路由字段不接受 {type(value).__name__}")


def canonical_aad(frame: Mapping[str, Any]) -> bytes:
    """The AAD of a sealed frame: canonical JSON of the frame without ``eph`` and ``ct``.

    Sorted keys, no whitespace, printable-ASCII values only. This is the *only* thing the two
    ends have to agree on beyond the cipher suite itself, so it is small on purpose.
    """
    payload = {
        str(k): _canonical_value(v) for k, v in frame.items() if str(k) not in ("ct", "eph")
    }
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def declared_mode(frame: Any) -> str:
    """The mode token ``frame`` spells out; ``""`` when the slot is absent (the default).

    The same total, never-raising reader phase 7 pinned: a non-object frame and a non-string value
    are both "nothing declared", so the slot cannot be smuggled in as a number or a nested object.
    """
    if not isinstance(frame, dict):
        return ""
    value = frame.get(ENVELOPE_FIELD)
    return value if isinstance(value, str) else ""


def is_sealed(frame: Any) -> bool:
    """True when ``frame`` declares the sealed envelope."""
    return declared_mode(frame) == ENVELOPE_SEALED


__all__ = [
    "CONTENT_KINDS",
    "ENVELOPE_FIELD",
    "ENVELOPE_PLAINTEXT",
    "ENVELOPE_SEALED",
    "KEY_FIELDS",
    "PAYLOAD_FIELDS",
    "ROUTE_FIELDS",
    "SAFE_VALUE",
    "SEALED_FIELDS",
    "SEALED_REQUIRED",
    "SEALED_REQUIRED_WITH_IDENTITY",
    "WireError",
    "b64u_decode",
    "b64u_encode",
    "canonical_aad",
    "declared_mode",
    "is_sealed",
]
