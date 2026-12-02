"""The desktop's encrypted edge, wired to the device registry: one object, two directions.

Everything phase 8 adds on this side is here, so the rest of the runtime learns exactly two facts:
"content-bearing frames leave sealed, if an operator turned it on" and "content-bearing frames that
arrive sealed are opened before the ordinary gates see them". Nothing else in the codebase has to
know what HPKE is.

Two deliberate non-behaviours:

* **Nothing happens in plain mode.** The key ring is built lazily, so a plain-mode desktop never
  generates an edge key, never reads ``KDNWORK_EDGE_MODE`` twice, and leaves every phase-1..7
  assertion exactly where it was. ``seal_content`` returns its input unchanged; ``open_inbound``
  refuses sealed frames by name rather than pretending to read them.
* **A device without a published edge key is not a sealing target.** Pairing is where the phone
  hands over its edge bundle (the ``public_key`` slot has existed since phase 2, and the phone used
  to send an empty string into it). A device that paired before phase 8 -- or on a build that does
  not publish one -- gets an honest, named "no peer key yet" instead of a frame sealed to a key
  nobody has.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import crypto
from .identity_store import (
    default_identity_store_path,
    load_or_create_identity_seed,
    rotate_identity_seed,
)
from .keys import EDGE_DEFAULT_WINDOW_SECONDS, EdgeKeyError, EdgeKeyRing, edge_window_covers_ttl
from .mode import EDGE_MODE_ENV, EDGE_MODE_PLAIN, EDGE_MODE_SEALED, edge_mode, sealed_enabled
from .sealed import (
    CODE_EDGE_KEY_RETIRED,
    CODE_EDGE_UNAUTHENTICATED,
    DIRECTION_TO_DESKTOP,
    DIRECTION_TO_DEVICE,
    SealedRefused,
    check_sealed_frame,
    open_content_frame,
    party_from_ring,
    seal_content_frame,
)
from .wire import (
    CONTENT_KINDS,
    ENVELOPE_FIELD,
    ENVELOPE_SEALED,
    b64u_decode,
    b64u_encode,
    is_sealed,
)

#: The queue TTL the key window must cover. The relay's answer queue is the longest-lived thing a
#: frame can sit in (72 h), so that is the number the startup check compares against.
DEFAULT_QUEUE_TTL_SECONDS = 72 * 3600.0

#: The prefix of the value a phone publishes in the pairing hint's ``public_key`` slot. The slot
#: predates phase 8 and used to carry an empty string; a prefixed value is unambiguously the edge
#: bundle, and an unprefixed one is left alone (no reinterpretation of old data).
EDGE_BUNDLE_PREFIX = "edge1"

#: The refusal the desktop reports when it has no sealed frame to send.
CODE_EDGE_PEER_KEY_MISSING = "edge_peer_key_missing"


def encode_bundle(identity_public: bytes, dh_public: bytes) -> str:
    """The pairing slot's value: this device's edge identity and its current DH key."""
    return f"{EDGE_BUNDLE_PREFIX}:{b64u_encode(identity_public)}:{b64u_encode(dh_public)}"


def decode_bundle(text: Any) -> Optional[tuple[bytes, bytes]]:
    """Parse a pairing slot value, or ``None`` when it is not an edge bundle."""
    parts = str(text or "").split(":")
    if len(parts) != 3 or parts[0] != EDGE_BUNDLE_PREFIX:
        return None
    try:
        identity = b64u_decode(parts[1])
        dh = b64u_decode(parts[2])
    except Exception:  # noqa: BLE001 -- a malformed bundle is "not a bundle", never a crash
        return None
    if len(identity) != 32 or len(dh) != 32:
        return None
    return identity, dh


class EdgeService:
    """The desktop's edge: a lazily built key ring, plus the two frame directions."""

    def __init__(
        self,
        *,
        registry: Any,
        clock: Callable[[], float] = time.time,
        mode: Optional[str] = None,
        window_seconds: float = EDGE_DEFAULT_WINDOW_SECONDS,
        queue_ttl_seconds: float = DEFAULT_QUEUE_TTL_SECONDS,
        identity_store_path: Optional[str | Path] = None,
    ) -> None:
        self.registry = registry
        self._clock = clock
        self._mode = edge_mode(mode)
        self._window = float(window_seconds)
        self._queue_ttl = float(queue_ttl_seconds)
        if identity_store_path is None:
            self._identity_store_path = default_identity_store_path(registry)
        elif str(identity_store_path):
            self._identity_store_path = Path(identity_store_path).expanduser()
        else:
            self._identity_store_path = None
        self._ring: Optional[EdgeKeyRing] = None
        self.last_refusal = ""
        if self._mode == EDGE_MODE_SEALED:
            self._check_window_covers_ttl()

    # -- mode and the ring -------------------------------------------------------
    def _check_window_covers_ttl(self) -> None:
        """Refuse a configuration that would queue ciphertext nobody can open (2.4-3)."""
        if edge_window_covers_ttl(self._window, self._queue_ttl) and crypto.available():
            return
        if not crypto.available():
            raise EdgeKeyError(
                "edge_crypto_unavailable",
                f"sealed 模式需要 HPKE 实现（{crypto.HPKE_REQUIREMENT}）；未安装时不得进入",
            )
        raise EdgeKeyError(
            "edge_window_shorter_than_ttl",
            f"边缘密钥窗口 {self._window:.0f}s 短于队列 TTL {self._queue_ttl:.0f}s："
            "队列里会留下谁也解不开的密文",
        )

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def enabled(self) -> bool:
        return self._mode == EDGE_MODE_SEALED

    @property
    def identity_store_path(self) -> Optional[Path]:
        """Where the stable Ed25519 identity seed is stored when sealed mode builds the ring."""
        return self._identity_store_path

    @property
    def ring(self) -> EdgeKeyRing:
        """The key ring. Built on first use, so plain mode never mints a key."""
        if self._ring is None:
            identity_ikm: Optional[bytes] = None
            if self.enabled and self._identity_store_path is not None:
                identity_ikm = load_or_create_identity_seed(self._identity_store_path)
            self._ring = EdgeKeyRing(
                identity_ikm=identity_ikm,
                clock=self._clock,
                window_seconds=self._window,
            )
        return self._ring

    def rotate_identity(self) -> str:
        """Explicitly rotate the desktop Ed25519 identity seed and rebuild the ring.

        A no-op in plain mode (returns ``""`` without touching disk).
        """
        if not self.enabled:
            return ""
        identity_ikm: Optional[bytes] = None
        if self._identity_store_path is not None:
            identity_ikm = rotate_identity_seed(self._identity_store_path)
        self._ring = EdgeKeyRing(
            identity_ikm=identity_ikm,
            clock=self._clock,
            window_seconds=self._window,
        )
        return self._ring.fingerprint()

    @property
    def ring_created(self) -> bool:
        """Whether any edge key material has been minted in this process yet."""
        return self._ring is not None

    @property
    def window_seconds(self) -> float:
        return self._window

    def fingerprint(self) -> str:
        """The short string the owner can compare between the desktop and the phone."""
        return self.ring.fingerprint() if self.enabled else ""

    # -- desktop -> phone --------------------------------------------------------
    def peer_bundle(self, device_id: str) -> Optional[tuple[bytes, bytes]]:
        """A device's published edge bundle, or ``None`` when it has not published one."""
        device = self.registry.get(str(device_id or ""))
        if device is None:
            return None
        return decode_bundle(getattr(device, "public_key", ""))

    def seal_content(self, frame: dict[str, Any], device_id: str) -> Optional[dict[str, Any]]:
        """Seal one desktop -> phone frame, or ``None`` when the peer has no published key yet.

        In plain mode this is the identity function -- the caller's frame goes out untouched.
        """
        if not self.enabled:
            return frame
        kind = str(frame.get("kind") or "")
        if kind not in CONTENT_KINDS:
            return frame
        bundle = self.peer_bundle(device_id)
        if bundle is None:
            self.last_refusal = (
                f"{CODE_EDGE_PEER_KEY_MISSING}: 设备 {device_id} 尚未公布边缘密钥"
                "（阶段 8 之前配对的设备需重新配对）"
            )
            return None
        _identity, peer_dh = bundle
        item = frame.get("item") if isinstance(frame.get("item"), dict) else {}
        item_id = str(item.get("item_id") or "")
        revision = item.get("revision")
        route: dict[str, Any] = {
            "provider": str(frame.get("provider") or ""),
            "kind": kind,
            "device_id": str(device_id or ""),
            "item_id": item_id,
            "collapse_key": str(item.get("collapse_key") or f"item:{item_id}"),
        }
        if isinstance(revision, int) and not isinstance(revision, bool):
            route["revision"] = revision
        try:
            sealed = seal_content_frame(
                dict(frame),
                route,
                party=party_from_ring(self.ring, signer_id=self.ring.fingerprint()),
                recipient_public=peer_dh,
                direction=DIRECTION_TO_DEVICE,
                include_identity=True,
            )
        except SealedRefused as exc:
            self.last_refusal = f"{exc.code}: {exc.reason}"
            return None
        self.last_refusal = ""
        return sealed

    # -- phone -> desktop --------------------------------------------------------
    def open_inbound(self, frame: Any) -> Optional[dict[str, Any]]:
        """Open one phone -> desktop sealed frame.

        Returns the inner frame. Raises :class:`SealedRefused` with a named code when the frame is
        refused, and returns ``None`` when the frame is not sealed at all (the caller keeps its
        ordinary path).
        """
        if not is_sealed(frame):
            return None
        if not self.enabled:
            raise SealedRefused(
                "field_not_allowed",
                f"本机 {EDGE_MODE_ENV}={EDGE_MODE_PLAIN}：不接受 {ENVELOPE_SEALED} 封缄帧，"
                "也不回落到按明文读它",
            )
        ok, code, reason = check_sealed_frame(frame, require_identity=False)
        if not ok:
            raise SealedRefused(code, reason)
        device_id = str(frame.get("device_id") or "")
        device = self.registry.get(device_id)
        if device is None:
            raise SealedRefused("unknown_device", f"设备 {device_id or '(空)'} 不在本机名册里")
        if str(getattr(device, "state", "")) != "active":
            raise SealedRefused(
                "device_revoked", f"设备 {device_id} 已撤销：边缘密钥同时作废，排队的密文一并丢弃"
            )
        bundle = decode_bundle(getattr(device, "public_key", ""))
        if bundle is None:
            raise SealedRefused(
                CODE_EDGE_UNAUTHENTICATED,
                f"设备 {device_id} 配对时未公布边缘密钥：无法验证封缄帧的签发者",
            )
        identity, _dh = bundle
        inner = open_content_frame(
            frame,
            ring=self.ring,
            direction=DIRECTION_TO_DESKTOP,
            now=float(self._clock()),
            peer_identity=identity,
        )
        self._assert_route_agrees(frame, inner, device_id)
        return inner

    @staticmethod
    def _assert_route_agrees(frame: dict[str, Any], inner: dict[str, Any], device_id: str) -> None:
        """The routing block and the sealed payload must agree, or the frame is refused.

        Both copies are authenticated (the block is inside the AAD, the payload inside the tag), so
        this is not a second gate but a consistency check: it makes "route one device's ciphertext
        to another" impossible even for a sender that meant it.
        """
        if str(inner.get("device_id") or "") != device_id:
            raise SealedRefused(
                CODE_EDGE_UNAUTHENTICATED, "路由块的 device_id 与密文载荷内的不一致"
            )
        for name in ("item_id", "revision", "client_nonce", "device_token"):
            if name not in frame:
                continue
            if inner.get(name) != frame.get(name):
                raise SealedRefused(
                    CODE_EDGE_UNAUTHENTICATED, f"路由块的 {name} 与密文载荷内的不一致"
                )

    # -- reads -------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """The public read surface: mode, suite, fingerprint, windows. Never key material."""
        view: dict[str, Any] = {
            "edge_mode": self._mode,
            "suite": crypto.suite_identifier(),
            "crypto_available": crypto.available(),
            "window_seconds": self._window,
            "queue_ttl_seconds": self._queue_ttl,
            "last_refusal": self.last_refusal,
        }
        if self.enabled:
            view["ring"] = self.ring.public_document()
        return view

    def rotate(self, *, window_seconds: Optional[float] = None) -> str:
        """Rotate the epoch keys; returns the new primary's id. A no-op in plain mode."""
        if not self.enabled:
            return ""
        return self.ring.rotate(window_seconds=window_seconds).epoch

    def retire(self, epoch: str) -> bool:
        """Close one epoch's window early."""
        if not self.enabled:
            return False
        return self.ring.retire(epoch)


__all__ = [
    "CODE_EDGE_KEY_RETIRED",
    "CODE_EDGE_PEER_KEY_MISSING",
    "CODE_EDGE_UNAUTHENTICATED",
    "DEFAULT_QUEUE_TTL_SECONDS",
    "EDGE_BUNDLE_PREFIX",
    "EDGE_MODE_SEALED",
    "EdgeService",
    "decode_bundle",
    "encode_bundle",
    "sealed_enabled",
]
