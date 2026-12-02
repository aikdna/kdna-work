"""Verify gateway identity receipts against operator-installed public key pins.

A receipt proves identity only. It never grants a paid entitlement. No network
key discovery is trusted here: the deployment supplies reviewed public JWKS.
Supports multi-``kid`` active public key rotation (array or ``kid``-keyed map)
per region while failing closed on empty pins, unknown or revoked ``kid``s,
wrong token types, mismatched audiences, missing ``sid``s, or overlong grace.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MAX_GRACE = 7 * 24 * 60 * 60
PIN_ENV = "KDNWORK_OFFLINE_SESSION_PINS"
EXPECTED_TYP = "kdna-offline-session+jwt"
EXPECTED_SCHEMA = "kdna.offline-session@0.1.0"
_REVOKED_STATUSES = frozenset({"revoked", "disabled", "retired"})


class OfflineSessionError(ValueError):
    """Fail-closed verification error with a structured, token-free diagnostic.

    Inherits from ``ValueError`` with default message ``"offline_session_invalid"``
    so existing callers catching ``ValueError`` stay 100% compatible.
    """

    def __init__(
        self,
        diagnostic_code: str,
        hint: str = "",
        message: str = "offline_session_invalid",
    ) -> None:
        super().__init__(message)
        self.diagnostic_code = diagnostic_code
        self.hint = hint

    def as_dict(self) -> dict[str, str]:
        return {
            "error": "offline_session_invalid",
            "diagnostic_code": self.diagnostic_code,
            "hint": self.hint,
        }


def _decode(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError("empty_base64url")
    raw = value.encode("ascii")
    return base64.urlsafe_b64decode(raw + b"=" * (-len(raw) % 4))


def pins() -> dict:
    """Public configuration: ``{region: {issuer: origin, keys: [...] | {kid: jwk}}}``."""
    path = os.environ.get(PIN_ENV, "").strip()
    if not path:
        path = str(Path(__file__).with_name("offline-session-pins.json"))
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _revoked_kid_set(trusted: dict[str, Any]) -> set[str]:
    raw = trusted.get("revoked_kids")
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {item.strip() for item in raw if isinstance(item, str) and item.strip()}


def _entry_is_revoked(kid: str, entry: dict[str, Any], revoked_kids: set[str]) -> bool:
    if kid in revoked_kids:
        return True
    if entry.get("revoked") is True or entry.get("active") is False:
        return True
    status = entry.get("status")
    if isinstance(status, str) and status.strip().lower() in _REVOKED_STATUSES:
        return True
    return False


def _valid_ed25519_jwk(entry: dict[str, Any]) -> bool:
    if entry.get("kty") != "OKP" or entry.get("crv") != "Ed25519":
        return False
    x = entry.get("x")
    if not isinstance(x, str) or not x.strip():
        return False
    alg = entry.get("alg")
    if alg is not None and alg != "EdDSA":
        return False
    use = entry.get("use")
    if use is not None and use != "sig":
        return False
    return True


def _inspect_region_keys(
    trusted: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], set[str], set[str], set[str]]:
    """Index active Ed25519 JWKs for one region.

    Supports both JWKS arrays (``keys: [jwk, ...]``) and explicit ``kid``-keyed
    maps (``keys: {kid: jwk}``). Returns ``(active_by_kid, revoked_kids,
    duplicate_kids, invalid_kids)``.
    """
    revoked_kids = _revoked_kid_set(trusted)
    active_by_kid: dict[str, dict[str, Any]] = {}
    duplicate_kids: set[str] = set()
    invalid_kids: set[str] = set()
    seen_kids: set[str] = set()

    raw_keys = trusted.get("keys")
    items: list[tuple[str, Any, bool]] = []
    if isinstance(raw_keys, list):
        for entry in raw_keys:
            if not isinstance(entry, dict):
                continue
            kid = entry.get("kid")
            if isinstance(kid, str) and kid.strip():
                items.append((kid.strip(), entry, False))
    elif isinstance(raw_keys, dict):
        for map_kid, entry in raw_keys.items():
            if not isinstance(map_kid, str) or not map_kid.strip():
                continue
            kid = map_kid.strip()
            items.append((kid, entry, True))

    for kid, entry, from_map in items:
        if kid in seen_kids:
            duplicate_kids.add(kid)
            active_by_kid.pop(kid, None)
            continue
        seen_kids.add(kid)
        if not isinstance(entry, dict):
            invalid_kids.add(kid)
            continue
        if from_map:
            embedded_kid = entry.get("kid")
            if embedded_kid is not None and (
                not isinstance(embedded_kid, str) or embedded_kid.strip() != kid
            ):
                invalid_kids.add(kid)
                continue
        if _entry_is_revoked(kid, entry, revoked_kids):
            revoked_kids.add(kid)
            continue
        if not _valid_ed25519_jwk(entry):
            invalid_kids.add(kid)
            continue
        active_by_kid[kid] = entry

    return active_by_kid, revoked_kids, duplicate_kids, invalid_kids


def pin_status(region: str | None = None, *, issuer: str | None = None) -> dict[str, Any]:
    """Return safe, public-only diagnostics for installed offline-session pins."""
    all_pins = pins()
    if not all_pins:
        return {
            "configured": False,
            "diagnostic_code": "offline_pins_empty",
            "region": region or "",
            "issuer": "",
            "active_kids": [],
            "revoked_kids": [],
            "hint": (
                "No offline-session public key pins are installed (offline-session-pins.json is empty). "
                "Online sign-in works with a short lease; install reviewed regional Ed25519 JWKS pins to enable 7-day offline GRACE."
            ),
        }
    if region is None:
        regions: dict[str, dict[str, Any]] = {}
        for name, entry in all_pins.items():
            if isinstance(name, str) and isinstance(entry, dict):
                regions[name] = pin_status(name)
        configured = any(info["configured"] for info in regions.values())
        return {
            "configured": configured,
            "diagnostic_code": "ok" if configured else "offline_pins_no_active_keys",
            "regions": regions,
            "hint": "" if configured else "Offline-session pin entries exist but no region has an active Ed25519 key.",
        }
    trusted = all_pins.get(region)
    if not isinstance(trusted, dict) or not trusted:
        return {
            "configured": False,
            "diagnostic_code": "offline_pins_region_missing",
            "region": region,
            "issuer": "",
            "active_kids": [],
            "revoked_kids": [],
            "hint": (
                f"Offline-session pins do not contain an entry for region '{region}'. "
                "Add the region's issuer and reviewed Ed25519 public keys to enable offline GRACE."
            ),
        }
    pinned_issuer = str(trusted.get("issuer") or "")
    active_by_kid, revoked_kids, _duplicate_kids, _invalid_kids = _inspect_region_keys(trusted)
    if issuer is not None and pinned_issuer != issuer:
        return {
            "configured": False,
            "diagnostic_code": "offline_pins_issuer_mismatch",
            "region": region,
            "issuer": pinned_issuer,
            "active_kids": sorted(active_by_kid),
            "revoked_kids": sorted(revoked_kids),
            "hint": (
                f"Pinned issuer for region '{region}' does not match the active gateway base URL. "
                "Verify the gateway URL override and pin configuration."
            ),
        }
    if not active_by_kid:
        return {
            "configured": False,
            "diagnostic_code": "offline_pins_no_active_keys",
            "region": region,
            "issuer": pinned_issuer,
            "active_kids": [],
            "revoked_kids": sorted(revoked_kids),
            "hint": (
                f"Region '{region}' has no active Ed25519 offline-session public keys configured. "
                "Install at least one active Ed25519 key to enable offline GRACE."
            ),
        }
    return {
        "configured": True,
        "diagnostic_code": "ok",
        "region": region,
        "issuer": pinned_issuer,
        "active_kids": sorted(active_by_kid),
        "revoked_kids": sorted(revoked_kids),
        "hint": "",
    }


def verify(
    receipt: str,
    *,
    region: str,
    issuer: str,
    subject: str,
    app_id: str,
    now: float,
    session_id: str = "",
) -> dict:
    """Reject any malformed, foreign, unpinned, revoked, expired or overlong receipt."""
    if not isinstance(receipt, str) or not receipt.strip():
        raise OfflineSessionError(
            "offline_receipt_missing",
            "No offline_session JWT was provided; offline GRACE requires a signed receipt.",
        )
    parts = receipt.split(".")
    if len(parts) != 3 or any(not segment for segment in parts):
        raise OfflineSessionError(
            "offline_receipt_malformed",
            "offline_session is not a compact three-part JWT.",
        )
    head, payload, signature = parts
    try:
        header = json.loads(_decode(head))
        claims = json.loads(_decode(payload))
    except (ValueError, TypeError, UnicodeError, binascii.Error) as exc:
        raise OfflineSessionError(
            "offline_receipt_malformed",
            "offline_session header or payload could not be decoded as JSON.",
        ) from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise OfflineSessionError(
            "offline_receipt_malformed",
            "offline_session header and payload must be JSON objects.",
        )
    if header.get("alg") != "EdDSA" or header.get("typ") != EXPECTED_TYP:
        raise OfflineSessionError(
            "offline_receipt_typ_invalid",
            f"offline_session header must use alg='EdDSA' and typ='{EXPECTED_TYP}'.",
        )
    kid_raw = header.get("kid")
    if not isinstance(kid_raw, str) or not kid_raw.strip():
        raise OfflineSessionError(
            "offline_receipt_kid_missing",
            "offline_session header is missing a non-empty kid.",
        )
    kid = kid_raw.strip()

    all_pins = pins()
    if not all_pins:
        raise OfflineSessionError(
            "offline_pins_empty",
            "No offline-session public key pins are installed (offline-session-pins.json is empty).",
        )
    trusted = all_pins.get(region)
    if not isinstance(trusted, dict) or not trusted:
        raise OfflineSessionError(
            "offline_pins_region_missing",
            f"No offline-session public key pins are configured for region '{region}'.",
        )
    if trusted.get("issuer") != issuer:
        raise OfflineSessionError(
            "offline_pins_issuer_mismatch",
            f"Pinned issuer for region '{region}' does not match the gateway issuer.",
        )

    active_by_kid, revoked_kids, duplicate_kids, invalid_kids = _inspect_region_keys(trusted)
    if kid in revoked_kids:
        raise OfflineSessionError(
            "offline_pin_kid_revoked",
            f"Offline-session signing key kid '{kid}' is revoked and cannot grant offline GRACE.",
        )
    if kid in duplicate_kids:
        raise OfflineSessionError(
            "offline_pin_kid_ambiguous",
            f"Multiple pin entries share kid '{kid}' for region '{region}'; refusing ambiguous key.",
        )
    if kid in invalid_kids:
        raise OfflineSessionError(
            "offline_pin_key_invalid",
            f"Pinned key for kid '{kid}' is not a valid Ed25519 OKP JWK.",
        )
    if not active_by_kid:
        raise OfflineSessionError(
            "offline_pins_no_active_keys",
            f"No active Ed25519 keys are configured for region '{region}'.",
        )
    key_entry = active_by_kid.get(kid)
    if key_entry is None:
        raise OfflineSessionError(
            "offline_pin_kid_unknown",
            f"Signing key kid '{kid}' is not pinned for region '{region}'; update offline-session pins for rotation.",
        )

    try:
        public_key = Ed25519PublicKey.from_public_bytes(_decode(key_entry["x"]))
    except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error) as exc:
        raise OfflineSessionError(
            "offline_pin_key_invalid",
            f"Pinned Ed25519 public key bytes for kid '{kid}' are invalid.",
        ) from exc

    try:
        public_key.verify(_decode(signature), f"{head}.{payload}".encode("ascii"))
    except (InvalidSignature, ValueError, TypeError, UnicodeError, binascii.Error) as exc:
        raise OfflineSessionError(
            "offline_receipt_signature_invalid",
            "offline_session Ed25519 signature verification failed.",
        ) from exc

    expected = {
        "schema": EXPECTED_SCHEMA,
        "iss": issuer,
        "sub": subject,
        "region": region,
    }
    if any(claims.get(k) != v for k, v in expected.items()):
        raise OfflineSessionError(
            "offline_receipt_claims_mismatch",
            "offline_session schema, issuer, subject, or region does not match the active session.",
        )
    if claims.get("aud") != app_id:
        raise OfflineSessionError(
            "offline_receipt_aud_mismatch",
            f"offline_session aud does not match expected app_id '{app_id}'.",
        )
    sid = claims.get("sid")
    if not isinstance(sid, str) or not sid.strip():
        raise OfflineSessionError(
            "offline_receipt_sid_missing",
            "offline_session is missing a non-empty sid binding.",
        )
    if session_id and sid != session_id:
        raise OfflineSessionError(
            "offline_receipt_sid_mismatch",
            "offline_session sid does not match the verified server session.",
        )
    jti = claims.get("jti")
    if not isinstance(jti, str) or not jti.strip():
        raise OfflineSessionError(
            "offline_receipt_jti_missing",
            "offline_session is missing a non-empty jti.",
        )
    if any(type(claims.get(k)) is not int for k in ("iat", "nbf", "exp")):
        raise OfflineSessionError(
            "offline_receipt_time_invalid",
            "offline_session iat, nbf, and exp must be integer Unix timestamps.",
        )
    iat, nbf, exp = claims["iat"], claims["nbf"], claims["exp"]
    if exp - iat > MAX_GRACE:
        raise OfflineSessionError(
            "offline_receipt_grace_exceeded",
            "offline_session lifetime exceeds the 7-day maximum offline GRACE limit.",
        )
    if exp <= iat or nbf < iat or iat > now + 60 or nbf > now:
        raise OfflineSessionError(
            "offline_receipt_time_invalid",
            "offline_session timestamp bounds (iat/nbf/exp) are invalid for the current clock.",
        )
    if now >= exp:
        raise OfflineSessionError(
            "offline_receipt_expired",
            "offline_session has expired; reconnect online to renew.",
        )
    return claims
