"""Signed ``ask_user`` consumption receipts for mobile companion interop.

When a mobile companion answers an ``ask_user`` prompt, the desktop emits a
concise Ed25519-signed receipt binding:

    (question_id, revision, session_id, client_request_id, outcome)

where ``outcome`` is strictly one of:

* ``"applied"`` — the mobile answer won the first-responder-wins gate and was
  applied to the waiting turn;
* ``"answered_elsewhere"`` — the desktop composer or another paired device
  already resolved the question;
* ``"expired"`` — the question expired or its revision was superseded before
  the answer arrived.

Receipts are signed by the desktop's persistent Ed25519 identity key (domain-
separated from epoch key bindings) so the mobile companion can verify them
offline against its pinned ``desktop_fingerprint``.
"""

from __future__ import annotations

import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from .keys import desktop_identity_fingerprint, identity_public_of
from .wire import WireError, b64u_decode, b64u_encode

ASK_USER_RECEIPT_TYPE = "ask_user_consumption"

OUTCOME_APPLIED = "applied"
OUTCOME_ANSWERED_ELSEWHERE = "answered_elsewhere"
OUTCOME_EXPIRED = "expired"

ASK_USER_RECEIPT_OUTCOMES = frozenset(
    {
        OUTCOME_APPLIED,
        OUTCOME_ANSWERED_ELSEWHERE,
        OUTCOME_EXPIRED,
    }
)

_RECEIPT_SIGNING_DOMAIN = b"kdnawork-edge/ask-user-receipt/1"
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


class AskUserReceiptError(ValueError):
    """Raised when an ``ask_user`` consumption receipt cannot be constructed."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def _clean_id(value: Any, *, field_name: str, max_len: int = 128) -> str:
    if not isinstance(value, str):
        raise AskUserReceiptError(f"invalid_{field_name}", f"{field_name} must be a non-empty string")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len or _CONTROL_CHAR_RE.search(cleaned):
        raise AskUserReceiptError(
            f"invalid_{field_name}",
            f"{field_name} must be a clean non-empty string (<= {max_len} chars)",
        )
    return cleaned


def _validate_revision(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise AskUserReceiptError("invalid_revision", "revision must be a positive integer >= 1")
    return value


def _validate_outcome(value: Any) -> str:
    outcome = str(value or "").strip()
    if outcome not in ASK_USER_RECEIPT_OUTCOMES:
        raise AskUserReceiptError(
            "invalid_outcome",
            f"outcome must be one of {sorted(ASK_USER_RECEIPT_OUTCOMES)} (got {outcome!r})",
        )
    return outcome


def receipt_signing_bytes(payload: Mapping[str, Any]) -> bytes:
    """Domain-separated canonical JSON bytes signed by the desktop Ed25519 identity."""
    canonical_fields = {
        "receipt_type": str(payload.get("receipt_type") or ""),
        "question_id": str(payload.get("question_id") or ""),
        "revision": payload.get("revision"),
        "session_id": str(payload.get("session_id") or ""),
        "client_request_id": str(payload.get("client_request_id") or ""),
        "outcome": str(payload.get("outcome") or ""),
        "desktop_fingerprint": str(payload.get("desktop_fingerprint") or ""),
        "consumed_at": str(payload.get("consumed_at") or ""),
    }
    encoded = json.dumps(
        canonical_fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    return _RECEIPT_SIGNING_DOMAIN + b"\n" + encoded


@dataclass(frozen=True)
class AskUserConsumptionReceipt:
    """Concise Ed25519-signed receipt for one ``ask_user`` answer attempt."""

    question_id: str
    revision: int
    session_id: str
    client_request_id: str
    outcome: str
    desktop_fingerprint: str
    consumed_at: str
    kds: str
    sig: str
    receipt_type: str = ASK_USER_RECEIPT_TYPE

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_type": self.receipt_type,
            "question_id": self.question_id,
            "revision": self.revision,
            "session_id": self.session_id,
            "client_request_id": self.client_request_id,
            "outcome": self.outcome,
            "desktop_fingerprint": self.desktop_fingerprint,
            "consumed_at": self.consumed_at,
            "kds": self.kds,
            "sig": self.sig,
        }


def sign_ask_user_receipt(
    *,
    identity_ikm: bytes,
    question_id: str,
    revision: int,
    session_id: str,
    client_request_id: str,
    outcome: str,
    consumed_at: str = "",
) -> AskUserConsumptionReceipt:
    """Create and sign an ``ask_user`` consumption receipt with the desktop Ed25519 seed."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    raw_seed = bytes(identity_ikm)
    if len(raw_seed) != 32:
        raise AskUserReceiptError("invalid_identity_seed", "Ed25519 identity seed must be 32 bytes")

    qid = _clean_id(question_id, field_name="question_id")
    rev = _validate_revision(revision)
    sid = _clean_id(session_id, field_name="session_id")
    req_id = _clean_id(client_request_id, field_name="client_request_id")
    out = _validate_outcome(outcome)
    ts = (
        _clean_id(consumed_at, field_name="consumed_at", max_len=64)
        if consumed_at
        else datetime.now(timezone.utc).isoformat()
    )

    pub = identity_public_of(raw_seed)
    fp = desktop_identity_fingerprint(pub)
    payload = {
        "receipt_type": ASK_USER_RECEIPT_TYPE,
        "question_id": qid,
        "revision": rev,
        "session_id": sid,
        "client_request_id": req_id,
        "outcome": out,
        "desktop_fingerprint": fp,
        "consumed_at": ts,
    }
    private = Ed25519PrivateKey.from_private_bytes(raw_seed)
    signature = private.sign(receipt_signing_bytes(payload))
    return AskUserConsumptionReceipt(
        question_id=qid,
        revision=rev,
        session_id=sid,
        client_request_id=req_id,
        outcome=out,
        desktop_fingerprint=fp,
        consumed_at=ts,
        kds=b64u_encode(pub),
        sig=b64u_encode(signature),
    )


def verify_ask_user_receipt(
    receipt: Mapping[str, Any] | AskUserConsumptionReceipt,
    *,
    expected_identity_public: Optional[bytes] = None,
    expected_fingerprint: Optional[str] = None,
) -> tuple[bool, str, str]:
    """Verify an ``ask_user`` consumption receipt. Never raises: ``(ok, code, reason)``."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    data = receipt.to_dict() if isinstance(receipt, AskUserConsumptionReceipt) else receipt
    if not isinstance(data, Mapping):
        return False, "receipt_malformed", "receipt must be a mapping"

    if data.get("receipt_type") != ASK_USER_RECEIPT_TYPE:
        return False, "receipt_malformed", "unexpected receipt_type"

    try:
        _clean_id(data.get("question_id"), field_name="question_id")
        _validate_revision(data.get("revision"))
        _clean_id(data.get("session_id"), field_name="session_id")
        _clean_id(data.get("client_request_id"), field_name="client_request_id")
        _validate_outcome(data.get("outcome"))
        _clean_id(data.get("consumed_at"), field_name="consumed_at", max_len=64)
        fp = _clean_id(data.get("desktop_fingerprint"), field_name="desktop_fingerprint", max_len=32)
    except AskUserReceiptError as exc:
        return False, "receipt_malformed", exc.reason

    kds_raw = data.get("kds")
    sig_raw = data.get("sig")
    if not isinstance(kds_raw, str) or not isinstance(sig_raw, str):
        return False, "receipt_malformed", "receipt missing kds or sig"
    try:
        pub_bytes = b64u_decode(kds_raw)
        sig_bytes = b64u_decode(sig_raw)
    except WireError as exc:
        return False, "receipt_malformed", f"invalid base64url in receipt: {exc}"
    if len(pub_bytes) != 32 or len(sig_bytes) != 64:
        return False, "receipt_malformed", "kds must be 32 bytes and sig must be 64 bytes"

    derived_fp = desktop_identity_fingerprint(pub_bytes)
    if not hmac.compare_digest(derived_fp, fp):
        return False, "receipt_identity_mismatch", "desktop_fingerprint does not match kds"

    if expected_identity_public is not None:
        if not hmac.compare_digest(pub_bytes, bytes(expected_identity_public)):
            return False, "receipt_identity_mismatch", "receipt kds does not match pinned desktop identity"
    if expected_fingerprint is not None:
        if not hmac.compare_digest(fp, str(expected_fingerprint)):
            return False, "receipt_identity_mismatch", "receipt fingerprint does not match pinned desktop"

    try:
        public = Ed25519PublicKey.from_public_bytes(pub_bytes)
        public.verify(sig_bytes, receipt_signing_bytes(data))
    except (InvalidSignature, ValueError, TypeError):
        return False, "receipt_invalid_signature", "Ed25519 signature verification failed"
    return True, "", ""


__all__ = [
    "ASK_USER_RECEIPT_OUTCOMES",
    "ASK_USER_RECEIPT_TYPE",
    "AskUserConsumptionReceipt",
    "AskUserReceiptError",
    "OUTCOME_ANSWERED_ELSEWHERE",
    "OUTCOME_APPLIED",
    "OUTCOME_EXPIRED",
    "receipt_signing_bytes",
    "sign_ask_user_receipt",
    "verify_ask_user_receipt",
]
