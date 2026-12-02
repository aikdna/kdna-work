"""HPKE (RFC 9180) for the encrypted edge: one ephemeral key per frame, no home-made primitives.

The design forbids two things by name (``docs/integration/kdnawork-encrypted-edge-and-headless-home``
section 2.2 reasons 1-2): reusing the Ed25519 *signature* key as an encryption key, and inventing
our own DH+KDF+AEAD composition. So this module is a thin binding around a standards
implementation:

* **desktop** -- ``pyhpke`` 0.6.5 (MIT, pure Python, depends only on the ``cryptography`` package
  already present in this app's runtime);
* **phone** -- ``@hpke/core`` plus ``@hpke/chacha20poly1305`` (MIT, the same RFC 9180 suite);
* the two are pinned against **one frozen vector file** (``tests/fixtures/edge_hpke_vectors.json``)
  that both implementations must reproduce byte for byte, because both implement the RFC's
  ``DeriveKeyPair`` and ``Encap`` and not a lookalike.

Suite and mode:

* KEM  ``DHKEM(X25519, HKDF-SHA256)`` (``0x0020``)
* KDF  ``HKDF-SHA256`` (``0x0001``)
* AEAD ``ChaCha20-Poly1305`` (``0x0003``)
* mode ``mode_auth`` -- the sender is authenticated by its static key, so a frame sealed to the
  phone is also *from* the desktop and the other way round.

**Why a fresh context per frame.** HPKE is happy to run many messages through one context with a
sequence number, but the relay sits between the two ends and may reorder, replay, or hold frames in
an offline queue for hours. A per-frame ``Encap`` removes every ordering assumption at once: the
ephemeral key travels with the frame, so an offline-queued frame decrypts whenever it lands and a
reconnect needs no session state to rebuild.

Key material is never returned in a serialisable form and never logged: this module deals in
``bytes`` in, ``bytes`` out, and raises :class:`SealedOpenFailed` without echoing what it opened.
"""

from __future__ import annotations

from typing import Any, Optional, Tuple

KEM_NAME = "DHKEM(X25519, HKDF-SHA256)"
KDF_NAME = "HKDF-SHA256"
AEAD_NAME = "ChaCha20-Poly1305"

#: The exact dependency the desktop needs for this module, recorded in evidence with its version.
HPKE_REQUIREMENT = "pyhpke==0.6.5"


class EdgeCryptoUnavailable(RuntimeError):
    """The HPKE implementation is not installed. Sealed mode cannot be entered, so it is refused."""


class SealedOpenFailed(RuntimeError):
    """The AEAD open failed: wrong key, retired epoch, or a tampered frame. Never says which."""

    code = "edge_unauthenticated"

    def __init__(self, reason: str = "密文认证失败：密钥不匹配或帧被篡改") -> None:
        super().__init__(reason)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


_SUITE: Any = None


def _suite() -> Any:
    """The one cipher suite object, built on first use and never rebuilt."""
    global _SUITE
    if _SUITE is not None:
        return _SUITE
    try:
        from pyhpke import AEADId, CipherSuite, KDFId, KEMId
    except ImportError as exc:  # pragma: no cover - see the unavailable-dependency test
        raise EdgeCryptoUnavailable(
            "加密边需要 pyhpke（RFC 9180 实现）。未安装时 sealed 模式不可进入："
            f"{HPKE_REQUIREMENT}"
        ) from exc
    _SUITE = CipherSuite.new(
        KEMId.DHKEM_X25519_HKDF_SHA256, KDFId.HKDF_SHA256, AEADId.CHACHA20_POLY1305
    )
    return _SUITE


def available() -> bool:
    """Whether this process can enter sealed mode at all."""
    try:
        _suite()
    except EdgeCryptoUnavailable:
        return False
    return True


def _derive_pair(ikm: bytes) -> Tuple[Any, Any]:
    """A deterministic key pair from 32 bytes of key material (RFC 9180 ``DeriveKeyPair``)."""
    suite = _suite()
    pair = suite.kem.derive_key_pair(bytes(ikm))
    return pair.private_key, pair.public_key


def derive_public(ikm: bytes) -> bytes:
    """The X25519 public half of ``ikm`` -- the only half that may leave this module."""
    _private, public = _derive_pair(ikm)
    return bytes(public.to_public_bytes())


def seal(
    plaintext: bytes,
    *,
    recipient_public: bytes,
    sender_ikm: bytes,
    info: bytes,
    aad: bytes = b"",
    ephemeral_ikm: Optional[bytes] = None,
) -> Tuple[bytes, bytes]:
    """Seal one message. Returns ``(enc, ct)``.

    ``ephemeral_ikm`` exists for the frozen cross-implementation vectors and for tests that need an
    exact ciphertext; production callers never pass it, so every real frame gets a fresh ephemeral
    key and therefore a fresh AEAD key.
    """
    suite = _suite()
    sender_private, _sender_public = _derive_pair(sender_ikm)
    recipient = suite.kem.deserialize_public_key(bytes(recipient_public))
    eks = suite.kem.derive_key_pair(bytes(ephemeral_ikm)) if ephemeral_ikm is not None else None
    enc, context = suite.create_sender_context(recipient, bytes(info), sender_private, eks=eks)
    return bytes(enc), bytes(context.seal(bytes(plaintext), aad=bytes(aad)))


def open_sealed(
    enc: bytes,
    ct: bytes,
    *,
    recipient_ikm: bytes,
    sender_public: bytes,
    info: bytes,
    aad: bytes = b"",
) -> bytes:
    """Open one message sealed by :func:`seal`. Any failure is :class:`SealedOpenFailed`."""
    suite = _suite()
    recipient_private, _recipient_public = _derive_pair(recipient_ikm)
    sender = suite.kem.deserialize_public_key(bytes(sender_public))
    try:
        context = suite.create_recipient_context(
            bytes(enc), recipient_private, bytes(info), sender
        )
        return bytes(context.open(bytes(ct), aad=bytes(aad)))
    except SealedOpenFailed:
        raise
    except Exception as exc:  # noqa: BLE001 -- one named refusal, never the library's message
        raise SealedOpenFailed() from exc


def suite_identifier() -> str:
    """The suite as one stable string -- what evidence and ``/health`` publish, and nothing else."""
    return f"HPKE[{KEM_NAME}|{KDF_NAME}|{AEAD_NAME}]"


HPKE_AVAILABLE = available()

__all__ = [
    "AEAD_NAME",
    "HPKE_AVAILABLE",
    "HPKE_REQUIREMENT",
    "KDF_NAME",
    "KEM_NAME",
    "EdgeCryptoUnavailable",
    "SealedOpenFailed",
    "available",
    "derive_public",
    "open_sealed",
    "seal",
    "suite_identifier",
]
