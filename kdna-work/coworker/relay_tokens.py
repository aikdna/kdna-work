"""Verify a relay-issued device credential — the desktop half of R1 (2026-09-19).

The mobile-relay design (``docs/integration/kdnawork-mobile-relay-design-20260918.md`` §3.3 step
4) makes the **cloud** the issuer of device credentials: the desktop approves a pairing, the
relay signs the credential, the phone keeps it. Phase 2 implemented only the desktop half — a
device token the desktop minted itself — so a token a phone actually held could never be
admitted by ``accept_mobile_frame``. This module closes that seam from the receiving side.

Deliberate properties, and why each one is here:

* **Verify only.** There is no seed, no private scalar, and no signing call in this module. The
  desktop holds the relay's *public* key and nothing else, so "the relay is the single issuer" is
  a property of the code, not a convention. (The relay's half, with the signing path, is
  ``kdnawork_relay/relay_signing.py`` in the relay repository.)
* **No registry, no policy.** This answers exactly one question: "did the relay I trust sign this
  token, and has it expired?" Whether the device named inside exists, is active, or has been
  revoked is :class:`coworker.devices.DeviceRegistry`'s question, asked per frame.
* **The token is a bearer credential.** It is never logged, never written into an audit row, and
  never placed into an outbound frame. It arrives only in the ``device_token`` slot of an inbound
  ``answer`` frame, which the relay writes and the desktop re-checks.

Ed25519 is RFC 8032; the arithmetic below is the verification half of the relay's implementation,
checked against the same frozen vectors (``tests/fixtures/device_token_vectors.json``) so the two
repositories cannot drift apart silently.
"""

from __future__ import annotations

import base64
import hashlib
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

_P = 2**255 - 19
_Q = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _x_recover(y: int) -> int:
    xx = (y * y - 1) * _inv(_D * y * y + 1) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _SQRT_M1) % _P
    if (x * x - xx) % _P != 0:
        raise ValueError("point is not on the curve")
    if x % 2 != 0:
        x = _P - x
    return x


_BY = (4 * _inv(5)) % _P
_BX = _x_recover(_BY)
_B = (_BX, _BY, 1, _BX * _BY % _P)
_IDENTITY = (0, 1, 1, 0)


def _point_add(p1: tuple, p2: tuple) -> tuple:
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * _D * t1 * t2 % _P
    d = 2 * z1 * z2 % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _point_double(p: tuple) -> tuple:
    x1, y1, z1, _t1 = p
    a = x1 * x1 % _P
    b = y1 * y1 % _P
    c = 2 * z1 * z1 % _P
    h = a + b
    e = h - (x1 + y1) % _P * (x1 + y1) % _P
    g = a - b
    f = c + g
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _scalar_mult(point: tuple, scalar: int) -> tuple:
    result = _IDENTITY
    while scalar > 0:
        if scalar & 1:
            result = _point_add(result, point)
        point = _point_double(point)
        scalar >>= 1
    return result


def _encode_point(point: tuple) -> bytes:
    x, y, z, _t = point
    zi = _inv(z)
    x = x * zi % _P
    y = y * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _decode_point(raw: bytes) -> tuple:
    if len(raw) != 32:
        raise ValueError("a point is 32 bytes")
    packed = int.from_bytes(raw, "little")
    y = packed & ((1 << 255) - 1)
    sign = packed >> 255
    if y >= _P:
        raise ValueError("point out of range")
    x = _x_recover(y)
    if x & 1 != sign:
        x = _P - x
    point = (x, y, 1, x * y % _P)
    if _encode_point(point) != raw:  # the non-canonical encodings RFC 8032 lists
        raise ValueError("non-canonical point")
    return point


def ed25519_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    """True when ``signature`` is ``public``'s RFC 8032 signature over ``message``."""
    if len(public) != 32 or len(signature) != 64:
        return False
    try:
        a = _decode_point(public)
        r = _decode_point(signature[:32])
    except ValueError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _Q:
        return False
    k = int.from_bytes(
        hashlib.sha512(signature[:32] + public + message).digest(), "little"
    ) % _Q
    return _encode_point(_scalar_mult(_B, s)) == _encode_point(
        _point_add(r, _scalar_mult(a, k))
    )


def b64u_decode(text: str) -> bytes:
    padded = str(text or "") + "=" * (-len(str(text or "")) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


# -- the token format, frozen with the relay --------------------------------------------
ALGORITHM = "ed25519"
TOKEN_PREFIX = "kdrelay"
TOKEN_DOMAIN = b"kdnawork-mobile-relay/device-token"
TOKEN_MAX_LENGTH = 200
_FIELD_SEPARATOR = "|"


class TokenRefused(RuntimeError):
    """A device token did not verify. ``code`` is the machine-readable reason."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def _token_message(payload: str) -> bytes:
    return TOKEN_DOMAIN + b"\n" + payload.encode("utf-8")


def parse_device_token(token: str) -> dict[str, Any]:
    """Split a token into its signed payload, or refuse by name."""
    text = str(token or "")
    if len(text) > TOKEN_MAX_LENGTH:
        raise TokenRefused("untrusted_device_token", "设备令牌超出帧边界长度上限")
    parts = text.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        raise TokenRefused("untrusted_device_token", "不是中继签发的设备令牌")
    try:
        payload = b64u_decode(parts[1]).decode("utf-8")
        signature = b64u_decode(parts[2])
    except (ValueError, UnicodeDecodeError) as exc:
        raise TokenRefused("untrusted_device_token", f"设备令牌不可解析：{exc}") from exc
    fields = payload.split(_FIELD_SEPARATOR)
    if len(fields) != 4:
        raise TokenRefused("untrusted_device_token", "设备令牌载荷字段数不对")
    device_id, expires_at, generation, nonce = fields
    try:
        expires = int(expires_at)
        gen = int(generation)
    except ValueError as exc:
        raise TokenRefused("untrusted_device_token", "设备令牌的时间/代号不是整数") from exc
    return {
        "device_id": device_id,
        "expires_at": expires,
        "generation": gen,
        "nonce": nonce,
        "payload": payload,
        "signature": signature,
    }


def verify_device_token(
    token: str, public_key_b64: str, *, now: Optional[float] = None
) -> dict[str, Any]:
    """Verify one relay-issued device token against the ONE public key this desktop trusts.

    Raises :class:`TokenRefused` with ``code="untrusted_device_token"`` when the signature is not
    that issuer's, and ``code="token_expired"`` when it is but has run out.
    """
    parsed = parse_device_token(token)
    try:
        public = b64u_decode(str(public_key_b64 or ""))
    except (ValueError, UnicodeEncodeError) as exc:
        raise TokenRefused("untrusted_device_token", f"信任锚不可解析：{exc}") from exc
    if not ed25519_verify(public, _token_message(parsed["payload"]), parsed["signature"]):
        raise TokenRefused(
            "untrusted_device_token", "设备令牌的签发者不是本机信任的中继（签名不匹配）"
        )
    if now is not None and float(parsed["expires_at"]) <= float(now):
        raise TokenRefused("token_expired", "设备令牌已过期，请刷新")
    return parsed


# -- the published anchor set (a rotating signing key) -----------------------------------
#: The states ``GET /signing-key``'s ``keys[]`` may publish (the relay's ring vocabulary).
ANCHOR_STATES = ("primary", "verifying", "retired")
#: The states a token's issuer may carry and still be admitted **inside its window**.
ANCHOR_ACCEPTED_STATES = ("primary", "verifying")
#: The shared refusal code for "this is not a credential my issuer signed" (never ``token_expired``).
CODE_UNTRUSTED_ISSUER = "untrusted_device_token"


def _parse_moment(stamp: Any) -> Optional[float]:
    """Parse the ISO stamp (or epoch number) the relay publishes; ``None`` when unreadable."""
    if stamp is None or stamp == "":
        return None
    if isinstance(stamp, (int, float)):
        return float(stamp)
    try:
        parsed = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def anchor_keys_from_document(
    document: Any, *, installed_at: float, primary_key: str = "", primary_key_id: str = ""
) -> list[dict[str, Any]]:
    """Normalize ``GET /signing-key`` into locally comparable key windows.

    The relay publishes absolute timestamps (``activates_at`` / ``retire_at``) plus
    ``seconds_left``, all read from **its** clock. The two machines' clocks are not assumed to
    agree, so each window is converted once, here, into a deadline on *this* machine's clock:
    the relay's own "now" is recoverable from a windowed key (``retire_at - seconds_left``), and
    every absolute stamp is then shifted by that offset. A key that publishes no window (the
    single-key phase-4 shape, or a primary with no end date) simply has no local bound.

    The result is public material and window arithmetic only -- no seed, no policy, no registry.
    """
    raw_keys: list[Any] = []
    if isinstance(document, Mapping):
        published = document.get("keys")
        if isinstance(published, list):
            raw_keys = [item for item in published if isinstance(item, Mapping)]
        if not raw_keys:
            # A phase-4 relay publishes only the top-level key. That IS the whole anchor set.
            top = str(document.get("public_key") or "")
            if top:
                raw_keys = [
                    {
                        "public_key": top,
                        "key_id": str(document.get("key_id") or ""),
                        "state": "primary",
                    }
                ]
    if primary_key and not any(str(k.get("public_key") or "") == primary_key for k in raw_keys):
        # Defensive: the primary is always part of the set, even if ``keys[]`` omitted it.
        raw_keys.append({"public_key": primary_key, "key_id": primary_key_id, "state": "primary"})

    relay_now: Optional[float] = None
    for raw in raw_keys:
        retire = _parse_moment(raw.get("retire_at"))
        left = raw.get("seconds_left")
        if retire is not None and isinstance(left, (int, float)):
            relay_now = retire - float(left)
            break
    offset = (float(installed_at) - relay_now) if relay_now is not None else None

    out: list[dict[str, Any]] = []
    for raw in raw_keys:
        public = str(raw.get("public_key") or "").strip()
        if not public:
            continue
        state = str(raw.get("state") or "primary")
        if state not in ANCHOR_STATES:
            # An unknown state is not silently promoted to "trusted": keep the published string,
            # and let the accepting-state check below refuse it.
            state = state or "unverifying"
        activates_at = _parse_moment(raw.get("activates_at"))
        retire_at = _parse_moment(raw.get("retire_at"))
        left = raw.get("seconds_left")
        accept_from = (
            activates_at + offset
            if activates_at is not None and offset is not None
            else None
        )
        if retire_at is not None and offset is not None:
            accept_until: Optional[float] = retire_at + offset
        elif isinstance(left, (int, float)):
            accept_until = float(installed_at) + float(left)
        else:
            accept_until = None
        out.append(
            {
                "key_id": str(raw.get("key_id") or "") or key_id_for(public),
                "public_key": public,
                "state": state,
                "activates_at": str(raw.get("activates_at") or ""),
                "retire_at": str(raw.get("retire_at") or ""),
                "retired_at": str(raw.get("retired_at") or ""),
                "seconds_left": left if isinstance(left, (int, float)) else None,
                "accept_from": accept_from,
                "accept_until": accept_until,
            }
        )
    return out


def anchor_key_admits(key: dict[str, Any], now: float) -> bool:
    """May a token signed by this key be admitted **right now**, per its published window?"""
    if str(key.get("state") or "") not in ANCHOR_ACCEPTED_STATES:
        return False
    accept_from = key.get("accept_from")
    if accept_from is not None and float(accept_from) > float(now):
        return False
    accept_until = key.get("accept_until")
    if accept_until is not None and float(now) >= float(accept_until):
        return False
    return True


def anchor_key_summary(key: dict[str, Any]) -> dict[str, Any]:
    """The public read surface of one installed anchor: identity, published window, local bound."""
    return {
        "key_id": str(key.get("key_id") or ""),
        "public_key": str(key.get("public_key") or ""),
        "state": str(key.get("state") or ""),
        "activates_at": str(key.get("activates_at") or ""),
        "retire_at": str(key.get("retire_at") or ""),
        "retired_at": str(key.get("retired_at") or ""),
        "seconds_left": key.get("seconds_left"),
        "accept_until": key.get("accept_until"),
    }


def verify_device_token_with_anchor_set(
    token: str, keys: list[dict[str, Any]], *, now: Optional[float] = None
) -> dict[str, Any]:
    """Verify a token against every installed anchor whose published window is open.

    This is the multi-key twin of :func:`verify_device_token`, and the shape of the answer is
    deliberately the same as the relay's ring: the admission answer is *the set*, and the refusal
    keeps the shared vocabulary --

    * a key **inside** its window signs it → admitted;
    * a key whose window has closed (``state == "retired"``, or a local deadline that has passed)
      signs it → ``untrusted_device_token`` with the retirement named in the reason. It is a
      statement about the **issuer**, never about the credential's own expiry, so it must not be
      reported as ``token_expired``;
    * nothing in the set signs it → ``untrusted_device_token`` ("not ours"), same code, no
      retirement implied.
    """
    moment = float(now) if now is not None else time.time()
    parsed = parse_device_token(token)
    message = _token_message(parsed["payload"])
    candidates = list(keys or [])
    if not candidates:
        raise TokenRefused(CODE_UNTRUSTED_ISSUER, "本机没有安装中继签名锚")

    for key in candidates:
        if not anchor_key_admits(key, moment):
            continue
        try:
            public = b64u_decode(str(key.get("public_key") or ""))
        except (ValueError, UnicodeEncodeError):
            continue
        if ed25519_verify(public, message, parsed["signature"]):
            if float(parsed["expires_at"]) <= moment:
                raise TokenRefused("token_expired", "设备令牌已过期，请刷新")
            return {**parsed, "key_id": str(key.get("key_id") or "")}

    for key in candidates:
        if anchor_key_admits(key, moment):
            continue
        try:
            public = b64u_decode(str(key.get("public_key") or ""))
        except (ValueError, UnicodeEncodeError):
            continue
        if not ed25519_verify(public, message, parsed["signature"]):
            continue
        key_id = str(key.get("key_id") or "") or key_id_for(str(key.get("public_key") or ""))
        closed = str(key.get("state") or "") == "retired"
        accept_until = key.get("accept_until")
        if accept_until is not None and moment >= float(accept_until):
            closed = True
        why = "已退役" if closed else "尚未生效"
        raise TokenRefused(
            CODE_UNTRUSTED_ISSUER,
            f"该令牌由{why}的签名密钥（{key_id}）签发：轮换窗口外一律不认",
        )
    raise TokenRefused(
        CODE_UNTRUSTED_ISSUER, "设备令牌不是本机信任的任何一把中继签名密钥所签（签名不匹配）"
    )


def key_id_for(public_key_b64: str) -> str:
    """The short, published identifier of a relay key (the ``key_id`` of ``GET /signing-key``)."""
    try:
        return b64u_encode(hashlib.sha256(b64u_decode(public_key_b64)).digest())[:16]
    except (ValueError, UnicodeEncodeError):
        return ""


__all__ = [
    "ALGORITHM",
    "ANCHOR_ACCEPTED_STATES",
    "ANCHOR_STATES",
    "CODE_UNTRUSTED_ISSUER",
    "TOKEN_DOMAIN",
    "TOKEN_MAX_LENGTH",
    "TOKEN_PREFIX",
    "TokenRefused",
    "anchor_key_admits",
    "anchor_key_summary",
    "anchor_keys_from_document",
    "b64u_decode",
    "b64u_encode",
    "ed25519_verify",
    "key_id_for",
    "parse_device_token",
    "verify_device_token",
    "verify_device_token_with_anchor_set",
]
