"""The desktop's edge key ring: one pinned identity, rotating epoch keys, in memory only.

Two different lifetimes live here, and conflating them is the classic way to lose either security
or recoverability:

* the **identity** is a stable Ed25519 key pair. It is what a phone pins during pairing (a short
  fingerprint a human compares once), and it is the root of every later rotation. Revoking it means
  re-pairing, exactly like revoking a device;
* the **epoch** keys are X25519 key pairs used only for HPKE. They rotate, and the shape is copied
  from the relay's signing ring (``primary`` + ``verifying`` + an overlap window) so operators see
  one rotation story across the system instead of two. A new epoch is *signed by the identity*, so a
  phone that pinned the identity accepts the rotation without a second out-of-band step -- and a
  relay that swaps in its own key is detected (E6).

**Memory only, by construction.** There is deliberately no ``save``, no ``to_dict``, no ``repr``
that reaches private bytes, and no path that writes an epoch key to the state directory. The
consequence is stated rather than hidden: if this process restarts, queued ciphertext addressed to
an old epoch is gone (design section 2.6 reason 3, "密钥即数据"). Tests pin both halves -- the
absence of a persistence path and the absence of key bytes in logs and on disk.

The startup check ``window >= queue TTL`` is here too. If the overlap window were shorter than the
72 h answer queue, the relay would happily store ciphertext that nobody can ever open; that is a
configuration error, so it is refused at construction rather than remembered by an operator.
"""

from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import crypto
from .wire import b64u_encode

#: The overlap window's default. It is **not** the signing ring's 24 h, and the difference is the
#: point: the relay's answer queue holds ciphertext for 72 h, so a window shorter than that would
#: leave frames in the queue that nobody can ever open (design section 2.4-3). ``window >= TTL`` is
#: enforced at construction rather than remembered by an operator.
EDGE_DEFAULT_WINDOW_SECONDS = 72 * 3600.0

#: The identity fingerprint's length in base64url characters -- short enough to read aloud.
EDGE_FINGERPRINT_CHARS = 16

_IDENTITY_DOMAIN = b"kdnawork-edge/desktop-identity"
_BINDING_DOMAIN = b"kdnawork-edge/key-binding"


class EdgeKeyError(RuntimeError):
    """A key was asked for outside its window, or the ring was misconfigured."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def key_id_for(public: bytes) -> str:
    """The published identifier of one epoch key: 16 hex characters of its public key's hash."""
    return hashlib.sha256(bytes(public)).hexdigest()[:16]


def desktop_identity_fingerprint(identity_public: bytes) -> str:
    """What a human compares once, out of band, when the phone binds this desktop.

    Domain-separated from every other hash in the system so the same bytes cannot be replayed as a
    different kind of identifier, and truncated to a length a person can actually read.
    """
    digest = hashlib.sha256(_IDENTITY_DOMAIN + b"\n" + bytes(identity_public)).digest()
    return b64u_encode(digest)[:EDGE_FINGERPRINT_CHARS]


def binding_message(*, epoch: str, dh_public: bytes) -> bytes:
    """The exact bytes an epoch key's identity signature covers: the epoch id and the key.

    Deliberately nothing else. The signing key already says *who*, and adding a name to the signed
    bytes would mean every verifier had to know which spelling of that name the signer used. The
    epoch is in here so a signature cannot be lifted onto another epoch, and the key is in here so
    it cannot be lifted onto another key.
    """
    return (
        _BINDING_DOMAIN
        + b"\n"
        + str(epoch or "").encode("ascii", "replace")
        + b"\n"
        + b64u_encode(dh_public).encode("ascii")
    )


def sign_binding(identity_ikm: bytes, *, epoch: str, dh_public: bytes) -> bytes:
    """Sign one epoch key's binding with the Ed25519 identity."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.from_private_bytes(bytes(identity_ikm))
    return private.sign(binding_message(epoch=epoch, dh_public=dh_public))


def verify_binding(
    identity_public: bytes, *, epoch: str, dh_public: bytes, signature: bytes
) -> bool:
    """Verify one epoch key's binding. A malformed key or signature is simply not a verification."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        public = Ed25519PublicKey.from_public_bytes(bytes(identity_public))
    except (ValueError, TypeError):
        return False
    try:
        public.verify(bytes(signature), binding_message(epoch=epoch, dh_public=dh_public))
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


def identity_public_of(identity_ikm: bytes) -> bytes:
    """The Ed25519 public half of a 32-byte identity seed."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.from_private_bytes(bytes(identity_ikm))
    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def edge_window_covers_ttl(window_seconds: float, ttl_seconds: float) -> bool:
    """The phase-8 compatibility rule: ``key window >= queue TTL`` (design section 2.4-3)."""
    return float(window_seconds) >= float(ttl_seconds)


@dataclass
class EdgeEpoch:
    """One rotating X25519 key and the window it is good for."""

    epoch: str
    ikm: bytes = field(repr=False)
    public: bytes
    state: str = "primary"
    activates_at: float = 0.0
    retire_at: Optional[float] = None
    retired_at: Optional[float] = None
    signature: bytes = field(default=b"", repr=False)

    def admits(self, now: float) -> bool:
        """May a frame under this epoch be opened **right now**?"""
        if self.state not in ("primary", "verifying"):
            return False
        if self.activates_at and float(now) < float(self.activates_at):
            return False
        if self.retire_at is not None and float(now) >= float(self.retire_at):
            return False
        return True

    def view(self) -> dict[str, Any]:
        """Public material and the window -- never the key."""
        return {
            "epoch": self.epoch,
            "kdh": b64u_encode(self.public),
            "state": self.state,
            "retire_at": self.retire_at,
            "retired_at": self.retired_at,
        }


class EdgeKeyRing:
    """The desktop's identity plus its rotating epoch keys. One instance per running process."""

    def __init__(
        self,
        *,
        identity_ikm: Optional[bytes] = None,
        clock: Optional[Callable[[], float]] = None,
        window_seconds: float = EDGE_DEFAULT_WINDOW_SECONDS,
    ) -> None:
        self._clock = clock if clock is not None else time.time
        self._window = float(window_seconds)
        self._identity_ikm = bytes(identity_ikm) if identity_ikm else os.urandom(32)
        self._identity_public = identity_public_of(self._identity_ikm)
        self._epochs: list[EdgeEpoch] = []
        self.rotate()

    # -- identity ----------------------------------------------------------------
    @property
    def identity_public(self) -> bytes:
        return self._identity_public

    def fingerprint(self) -> str:
        """The short string a phone pins; safe to show, safe to log."""
        return desktop_identity_fingerprint(self._identity_public)

    def identity_private_ikm(self) -> bytes:
        """The identity seed, for the one caller that must sign with it (this package only)."""
        return self._identity_ikm

    def sign_binding(self, *, epoch: str, dh_public: bytes) -> bytes:
        return sign_binding(self._identity_ikm, epoch=epoch, dh_public=dh_public)

    # -- epochs ------------------------------------------------------------------
    def rotate(self, *, window_seconds: Optional[float] = None) -> EdgeEpoch:
        """Mint a new primary; the outgoing primary becomes ``verifying`` for the overlap window."""
        now = float(self._clock())
        window = float(self._window if window_seconds is None else window_seconds)
        for entry in self._epochs:
            if entry.state == "primary":
                entry.state = "verifying"
                entry.retire_at = now + window
        ikm = os.urandom(32)
        epoch = EdgeEpoch(
            epoch=key_id_for(crypto.derive_public(ikm)),
            ikm=ikm,
            public=crypto.derive_public(ikm),
            state="primary",
            activates_at=now,
            retire_at=None,
        )
        epoch.signature = self.sign_binding(epoch=epoch.epoch, dh_public=epoch.public)
        self._epochs.append(epoch)
        self.prune()
        return epoch

    def admitted_epochs(self) -> list[EdgeEpoch]:
        """Every epoch whose window is open right now, newest first (a rotation's primary first)."""
        return [entry for entry in reversed(self._epochs) if entry.admits(float(self._clock()))]

    def now(self) -> float:
        """The ring's clock reading, so callers do not have to reach for the private one."""
        return float(self._clock())

    def retire(self, epoch: str) -> bool:
        """Close one epoch's window early. The remaining window is the only thing rotation owns."""
        now = float(self._clock())
        for entry in self._epochs:
            if entry.epoch == str(epoch) and entry.state != "retired":
                entry.state = "retired"
                entry.retired_at = now
                entry.retire_at = now
                return True
        return False

    def prune(self) -> int:
        """Drop every entry whose window has closed -- rotated out, or retired early.

        The design's ring drops a retired entry after a retention period; this one drops it as soon
        as the window is over, because for an *edge* key a retained-but-unusable entry buys nothing
        that the refusal does not: a frame under a pruned epoch is refused by name
        (``edge_key_retired``) either way, and a key that cannot open anything is a liability, not
        a record. The primary has no end date, so it is never pruned.
        """
        now = float(self._clock())
        keep: list[EdgeEpoch] = []
        dropped = 0
        for entry in self._epochs:
            if entry.retire_at is not None and now >= float(entry.retire_at):
                dropped += 1
                continue
            keep.append(entry)
        self._epochs = keep
        return dropped

    @property
    def primary(self) -> EdgeEpoch:
        for entry in reversed(self._epochs):
            if entry.state == "primary":
                return entry
        raise EdgeKeyError("edge_key_missing", "边缘密钥环里没有 primary：环未初始化")

    @property
    def window_seconds(self) -> float:
        """The overlap window every epoch is published under."""
        return self._window

    def find(self, epoch: str) -> Optional[EdgeEpoch]:
        for entry in self._epochs:
            if entry.epoch == str(epoch):
                return entry
        return None

    def openable(self, epoch: str) -> EdgeEpoch:
        """The epoch this frame may be opened under, or a named refusal.

        A key that exists but whose window has closed is ``edge_key_retired`` -- a statement about
        the *key window*, never about the ciphertext, so it is not merged with an authentication
        failure. A key this ring never had is also a retirement from this end's point of view: the
        window it would have lived in is over, or it belongs to a run that is gone.
        """
        entry = self.find(epoch)
        if entry is None:
            raise EdgeKeyError(
                "edge_key_retired", f"边缘密钥 {epoch or '(空)'} 不在本机密钥环里（窗口已过或换过进程）"
            )
        if not entry.admits(float(self._clock())):
            raise EdgeKeyError(
                "edge_key_retired",
                f"边缘密钥 {epoch} 的窗口已结束（state={entry.state}）：轮换窗口外一律不认",
            )
        return entry

    def public_document(self) -> dict[str, Any]:
        """What ``/health`` and evidence may publish: identity fingerprint, epochs, windows."""
        return {
            "suite": crypto.suite_identifier(),
            "identity_fingerprint": self.fingerprint(),
            "window_seconds": self._window,
            "epochs": [entry.view() for entry in self._epochs],
            "primary": self.primary.epoch if self._epochs else "",
        }


__all__ = [
    "EDGE_DEFAULT_WINDOW_SECONDS",
    "EDGE_FINGERPRINT_CHARS",
    "EdgeEpoch",
    "EdgeKeyError",
    "EdgeKeyRing",
    "binding_message",
    "desktop_identity_fingerprint",
    "edge_window_covers_ttl",
    "identity_public_of",
    "key_id_for",
    "sign_binding",
    "verify_binding",
]
