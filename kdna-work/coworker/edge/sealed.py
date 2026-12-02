"""Sealing and opening a content-bearing frame -- and refusing the ones that do not add up.

A sealed frame is built in three layers, and each layer has exactly one job:

1. **route block** (plain to the relay): who this is for, which item, which revision, the fold key,
   the channel credential. The relay reads this and nothing else.
2. **key binding** (plain to the relay, verifiable by the *other end*): the sender's epoch id, its
   X25519 public key, the window end, and an Ed25519 signature over all three by an identity the
   other end already trusts. A relay that swaps the key is detected here, not trusted here.
3. **ciphertext** (opaque to the relay): the real frame, HPKE-sealed to the recipient's static key
   with a fresh per-frame ephemeral key, AAD = everything in the envelope except the ciphertext.

Two bootstrapping facts make this acyclic without inventing a new channel:

* the phone hands the desktop its edge key **at pairing** -- the ``public_key`` slot of the hint
  frame has existed since phase 2 and the phone used to send an empty string into it;
* the desktop hands the phone its edge identity **in its first sealed frame**, and the phone pins
  that identity on first sight (the short fingerprint is what a human compares once). Every later
  rotation is signed by the pinned identity, so it needs no second out-of-band step.

Refusal codes are deliberately split by *what is actually known*:

* ``edge_key_retired`` -- the key window closed. A statement about the key, never about the bytes.
* ``edge_unauthenticated`` -- the AEAD open failed, or a binding signature did not verify. Both
  are "this did not come from the party I think it did", and neither is silently accepted.

Neither merges with the existing vocabulary: ``token_expired`` still means the device token, and
``untrusted_device_token`` still means the token's issuer. Nothing in phase 1-7 changes meaning.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from . import crypto
from .keys import EdgeKeyError, EdgeKeyRing, key_id_for, sign_binding, verify_binding
from .wire import (
    CONTENT_KINDS,
    ENVELOPE_FIELD,
    ENVELOPE_SEALED,
    KEY_FIELDS,
    PAYLOAD_FIELDS,
    ROUTE_FIELDS,
    SEALED_FIELDS,
    SAFE_VALUE,
    WireError,
    b64u_decode,
    b64u_encode,
    canonical_aad,
    declared_mode,
    is_sealed,
)

#: A statement about the *key window*, never about the ciphertext.
CODE_EDGE_KEY_RETIRED = "edge_key_retired"

#: A statement about authenticity: the AEAD open failed or a binding did not verify.
CODE_EDGE_UNAUTHENTICATED = "edge_unauthenticated"

#: Phone -> desktop, and desktop -> phone. Part of the HPKE ``info`` so the two directions can
#: never be confused for one another even with identical key material.
DIRECTION_TO_DESKTOP = "p2d"
DIRECTION_TO_DEVICE = "d2p"

#: The ciphertext's ceiling (base64url characters). A blind relay must not become an amplifier.
MAX_SEALED_PAYLOAD_CHARS = 8192

#: Length of every key field, in bytes, before base64url.
_KEY_BYTES = {"kdh": 32, "kds": 32, "eph": 32, "ksig": 64}

_INFO_PREFIX = b"kdnawork-edge/sealed/1"


class SealedRefused(RuntimeError):
    """A sealed frame was refused. ``code`` is the machine-readable reason, never merged."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def hpke_info(direction: str, epoch: str) -> bytes:
    """The HPKE ``info`` for one direction and one sender epoch."""
    return _INFO_PREFIX + b"|" + str(direction).encode("ascii") + b"|" + str(epoch).encode("ascii")


@dataclass
class EdgeParty:
    """One end's edge material for one epoch: a stable identity plus a rotating DH key.

    Both the desktop and the phone (and the test stub that stands in for a phone) use this same
    shape, so there is one sealing path rather than two that can drift.
    """

    signer_id: str
    identity_ikm: bytes = field(repr=False)
    dh_ikm: bytes = field(repr=False)
    epoch: str = ""
    epoch_until: Optional[int] = None

    def __post_init__(self) -> None:
        self.identity_ikm = bytes(self.identity_ikm)
        self.dh_ikm = bytes(self.dh_ikm)
        if not self.epoch:
            self.epoch = key_id_for(self.dh_public)

    @property
    def dh_public(self) -> bytes:
        return crypto.derive_public(self.dh_ikm)

    @property
    def identity_public(self) -> bytes:
        from .keys import identity_public_of

        return identity_public_of(self.identity_ikm)

    def binding_signature(self) -> bytes:
        return sign_binding(self.identity_ikm, epoch=self.epoch, dh_public=self.dh_public)


def party_from_ring(ring: EdgeKeyRing, *, signer_id: str) -> EdgeParty:
    """The party a desktop (or a test double) presents right now: the ring's current primary.

    Every frame carries a window end, including frames under the *primary*: the primary's nominal
    end is one overlap window from now, and a rotation extends it for the epoch that stays behind.
    Without that, an epoch would only acquire a deadline once it had already been rotated out, and
    a receiver could never apply "window ended -> named refusal" to the frames that were actually
    in flight.
    """
    primary = ring.primary
    until = primary.retire_at
    if not until:
        until = ring.now() + ring.window_seconds
    return EdgeParty(
        signer_id=signer_id,
        identity_ikm=ring.identity_private_ikm(),
        dh_ikm=primary.ikm,
        epoch=primary.epoch,
        epoch_until=int(until),
    )


# -- the structural reader (the ends' mirror of the relay's routing-only reader) ----------


def _encoded_field(frame: Any, name: str, size: int) -> Optional[bytes]:
    """Decode one key field, or ``None`` when it is absent or the wrong length."""
    if not isinstance(frame, dict):
        return None
    value = frame.get(name)
    if not isinstance(value, str):
        return None
    try:
        raw = b64u_decode(value)
    except WireError:
        return None
    return raw if len(raw) == size else None


def check_sealed_frame(frame: Any, *, require_identity: bool = False) -> tuple[bool, str, str]:
    """Is this a well-formed sealed envelope? Frame-local, never raising.

    This is the *shape* check the two ends run before spending a DH on anything. It deliberately
    uses the vocabulary the boundary already has -- ``malformed_frame``, ``frame_not_allowed``,
    ``field_not_allowed``, ``long_string`` -- so sealed mode adds no word to the shared refusal
    list. What it does *not* do is look at the payload: the payload is opaque here too, and the
    only thing that ever opens it is :func:`open_content_frame`.
    """
    if not isinstance(frame, dict):
        return False, "malformed_frame", "帧不是对象（JSON object）"
    if declared_mode(frame) != ENVELOPE_SEALED:
        return False, "field_not_allowed", f"{ENVELOPE_FIELD} 必须是 {ENVELOPE_SEALED}"
    kind = frame.get("kind")
    if not isinstance(kind, str) or not kind:
        return False, "malformed_frame", "封缄帧未带 kind"
    if kind not in CONTENT_KINDS:
        return False, "frame_not_allowed", f"{kind} 不是内容承载帧：{sorted(CONTENT_KINDS)}"
    for key in frame:
        if key not in SEALED_FIELDS:
            return (
                False,
                "field_not_allowed",
                f"封缄帧出现白名单外字段：{key}（允许：{sorted(SEALED_FIELDS)}）",
            )
    required = {"kind", "device_id", "epoch", "kdh", "ksig", "eph", "ct"}
    if require_identity:
        required.add("kds")
    if kind == "answer":
        required |= {"device_token", "item_id"}
    missing = sorted(name for name in required if name not in frame)
    if missing:
        code = "malformed_frame"
        if "item_id" in missing:
            code = "missing_item"
        elif "device_id" in missing:
            code = "missing_device"
        return False, code, f"封缄帧缺少必需字段：{missing}"
    for name, size in _KEY_BYTES.items():
        if name in frame and _encoded_field(frame, name, size) is None:
            return False, "malformed_frame", f"封缄帧的 {name} 必须是 {size} 字节的 base64url"
    if not isinstance(frame.get("device_id"), str) or not frame.get("device_id"):
        return False, "missing_device", "封缄帧未带 device_id"
    if not isinstance(frame.get("epoch"), str) or not frame.get("epoch"):
        return False, "malformed_frame", "封缄帧未带 epoch"
    revision = frame.get("revision")
    if revision is not None and (
        isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
    ):
        return False, "invalid_revision", "revision 必须是正整数"
    until = frame.get("epoch_until")
    if until is not None and (isinstance(until, bool) or not isinstance(until, int) or until < 0):
        return False, "malformed_frame", "epoch_until 必须是非负整数"
    ct = frame.get("ct")
    if not isinstance(ct, str) or not ct:
        return False, "malformed_frame", "封缄帧未带 ct"
    if len(ct) > MAX_SEALED_PAYLOAD_CHARS:
        return False, "long_string", (
            f"密文块 {len(ct)} 字符超出上限 {MAX_SEALED_PAYLOAD_CHARS}"
        )
    for name in ("device_id", "item_id", "collapse_key", "client_nonce"):
        value = frame.get(name)
        if isinstance(value, str) and not SAFE_VALUE.match(value):
            return False, "malformed_frame", f"封缄帧的 {name} 必须是可打印 ASCII"
    try:
        canonical_aad(frame)
    except WireError as exc:
        return False, "malformed_frame", f"封缄帧无法规范化：{exc}"
    return True, "", ""


def assert_sealed_frame(frame: Any, *, require_identity: bool = False) -> None:
    """Raising form of :func:`check_sealed_frame`."""
    ok, code, reason = check_sealed_frame(frame, require_identity=require_identity)
    if not ok:
        raise SealedRefused(code, reason)


# -- sealing ---------------------------------------------------------------------------


def seal_content_frame(
    payload: dict[str, Any],
    route: dict[str, Any],
    *,
    party: EdgeParty,
    recipient_public: bytes,
    direction: str,
    include_identity: bool = False,
    ephemeral_ikm: Optional[bytes] = None,
) -> dict[str, Any]:
    """Seal one content-bearing frame.

    ``payload`` is the frame the other end will actually act on (today's ``inbox_item`` /
    ``answer``, byte for byte, including the ``device_token`` an ``answer`` carries). ``route`` is
    the subset the relay needs; it is copied to the top level, so the relay never has to look
    inside anything.
    """
    kind = str(payload.get("kind") or "")
    if kind not in CONTENT_KINDS:
        raise SealedRefused("frame_not_allowed", f"{kind or '(空)'} 不是内容承载帧")
    route_block: dict[str, Any] = {name: value for name, value in route.items() if name in ROUTE_FIELDS}
    route_block["kind"] = kind
    if "device_id" not in route_block:
        raise SealedRefused("missing_device", "封缄帧的路由块必须带 device_id")
    try:
        plaintext = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("ascii")
    except (TypeError, ValueError) as exc:
        raise SealedRefused("malformed_frame", f"载荷无法序列化：{exc}") from exc

    envelope: dict[str, Any] = {
        ENVELOPE_FIELD: ENVELOPE_SEALED,
        **route_block,
        "epoch": party.epoch,
        "kdh": b64u_encode(party.dh_public),
        "ksig": b64u_encode(party.binding_signature()),
    }
    if party.epoch_until:
        envelope["epoch_until"] = int(party.epoch_until)
    if include_identity:
        envelope["kds"] = b64u_encode(party.identity_public)
    aad = canonical_aad(envelope)
    enc, ct = crypto.seal(
        plaintext,
        recipient_public=bytes(recipient_public),
        sender_ikm=party.dh_ikm,
        info=hpke_info(direction, party.epoch),
        aad=aad,
        ephemeral_ikm=ephemeral_ikm,
    )
    # ``eph`` and ``ct`` are the two fields the AAD excludes, so writing them after the seal is
    # not a hole: the ephemeral key is an input to the key derivation and the ciphertext is what
    # the tag covers.
    envelope["eph"] = b64u_encode(enc)
    envelope["ct"] = b64u_encode(ct)
    assert_sealed_frame(envelope, require_identity=include_identity)
    return envelope


# -- opening ---------------------------------------------------------------------------


def _admitted_epochs(ring: EdgeKeyRing) -> Iterable[Any]:
    """Every epoch whose window is open right now, newest first (a rotation's primary first)."""
    return ring.admitted_epochs()


def open_content_frame(
    frame: Any,
    *,
    ring: EdgeKeyRing,
    direction: str,
    now: float,
    peer_identity: Optional[bytes] = None,
    trust_identity: Optional[Callable[[bytes], bool]] = None,
) -> dict[str, Any]:
    """Open one sealed frame. Returns the inner frame, or raises :class:`SealedRefused`.

    ``peer_identity`` is the identity the receiver already knows (the desktop's roster entry for a
    device). When it is ``None`` the frame must carry its own identity (``kds``) and
    ``trust_identity`` decides whether that identity is the one that was pinned.
    """
    assert_sealed_frame(frame, require_identity=peer_identity is None)
    epoch = str(frame["epoch"])
    dh_public = _encoded_field(frame, "kdh", 32)
    signature = _encoded_field(frame, "ksig", 64)
    assert dh_public is not None and signature is not None

    if peer_identity is None:
        packaged = _encoded_field(frame, "kds", 32)
        assert packaged is not None
        if not verify_binding(
            packaged, epoch=epoch, dh_public=dh_public, signature=signature
        ):
            raise SealedRefused(CODE_EDGE_UNAUTHENTICATED, "封缄帧的密钥绑定签名不成立")
        if trust_identity is not None and not trust_identity(packaged):
            raise SealedRefused(
                CODE_EDGE_UNAUTHENTICATED, "封缄帧的身份指纹与本机配对时绑定的不一致（可能被替换）"
            )
        peer_identity = packaged
    else:
        if not verify_binding(
            bytes(peer_identity),
            epoch=epoch,
            dh_public=dh_public,
            signature=signature,
        ):
            raise SealedRefused(
                CODE_EDGE_UNAUTHENTICATED, "封缄帧的密钥绑定签名与配对时留下的设备身份不符"
            )

    until = frame.get("epoch_until")
    if isinstance(until, int) and not isinstance(until, bool) and float(now) > float(until):
        raise SealedRefused(
            CODE_EDGE_KEY_RETIRED,
            f"发送方边缘密钥 {epoch} 的窗口已于 {until} 结束：轮换窗口外一律不认",
        )

    aad = canonical_aad(frame)
    # The shape check above pins only the ciphertext's *length*, on purpose: the relay must hand on
    # random bytes (E4), and so must this reader before it tries to open anything. A block that is
    # not even decodable is therefore refused here, by the same name as a block that decodes but
    # does not authenticate -- "this did not come from the party I think it did".
    try:
        ct = b64u_decode(str(frame["ct"]))
    except WireError as exc:
        raise SealedRefused(CODE_EDGE_UNAUTHENTICATED, f"密文块不可解码：{exc}") from exc
    enc = _encoded_field(frame, "eph", 32)
    assert enc is not None
    info = hpke_info(direction, epoch)
    for entry in _admitted_epochs(ring):
        try:
            plaintext = crypto.open_sealed(
                enc,
                ct,
                recipient_ikm=entry.ikm,
                sender_public=dh_public,
                info=info,
                aad=aad,
            )
        except crypto.SealedOpenFailed:
            continue
        try:
            inner = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SealedRefused("malformed_frame", f"密文解开后不是 JSON 帧：{exc}") from exc
        if not isinstance(inner, dict):
            raise SealedRefused("malformed_frame", "密文解开后不是 JSON 对象")
        if str(inner.get("kind") or "") != str(frame.get("kind") or ""):
            raise SealedRefused("unknown_kind", "封缄帧的 kind 与载荷内的 kind 不一致")
        return inner
    raise SealedRefused(
        CODE_EDGE_UNAUTHENTICATED,
        "本机没有任何在窗口内的边缘密钥能打开这帧：密钥不匹配、已轮换出窗口，或密文被篡改",
    )


__all__ = [
    "CODE_EDGE_KEY_RETIRED",
    "CODE_EDGE_UNAUTHENTICATED",
    "DIRECTION_TO_DESKTOP",
    "DIRECTION_TO_DEVICE",
    "EdgeParty",
    "MAX_SEALED_PAYLOAD_CHARS",
    "SealedRefused",
    "assert_sealed_frame",
    "check_sealed_frame",
    "hpke_info",
    "open_content_frame",
    "party_from_ring",
    "seal_content_frame",
]
