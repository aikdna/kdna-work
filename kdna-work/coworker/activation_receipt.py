"""Pure-local Ed25519 offline verifier and atomic 0o600 store for app activation receipts.

Aligned with KDNA Reader's ``activation.rs`` and ``credential_store.rs``:
- Verifies ``kdna-app-activation+jwt`` compact JWS tokens strictly offline in <1ms
  with zero network calls and zero OS Keychain access.
- Enforces ``alg == "EdDSA"``, ``typ == "kdna-app-activation+jwt"``,
  ``schema == "kdna.app-activation@1.0.0"``, ``aud == app_id`` (including ``kdna-work``),
  and exact ``iss`` / ``region`` binding against pinned regional Ed25519 JWKS.
- Supports multi-``kid`` active rotation (JWKS array or ``kid``-keyed map) and fails
  closed on unknown, revoked, retired, disabled, duplicate, or invalid keys.
- Deliberately does NOT require ``exp`` or ``sid``: once activated, the signed local
  receipt remains permanently valid offline until explicit user logout or key revocation.
- Stores ``activation.jws`` and ``device.did`` atomically with ``0o600`` permissions
  inside ``state_dir()``, refusing symlinks and non-regular files.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import hashlib
import json
import os
import secrets
import stat
from pathlib import Path
from typing import Any, Iterable, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import offline_session as _offline_session
from .offline_session import PIN_ENV, _inspect_region_keys
from .secrets import _restrict_to_user, state_dir

_ORIG_OFFLINE_PINS = _offline_session.pins
_PINS_CACHE: tuple[tuple[str, int, int, int], dict[str, Any]] | None = None

EXPECTED_TYP = "kdna-app-activation+jwt"
EXPECTED_SCHEMA = "kdna.app-activation@1.0.0"
DEFAULT_APP_ID = "kdna-work"
MAX_ACTIVATION_JWS_BYTES = 8192
ACTIVATION_FILENAME = "activation.jws"
DEVICE_DID_FILENAME = "device.did"
ACTIVATION_PIN_ENV = "KDNWORK_ACTIVATION_PINS"


class ActivationReceiptError(ValueError):
    """Fail-closed verification or storage error with token-free diagnostics."""

    def __init__(
        self,
        diagnostic_code: str,
        hint: str = "",
        message: str = "activation_receipt_invalid",
    ) -> None:
        super().__init__(message)
        self.diagnostic_code = diagnostic_code
        self.hint = hint

    def as_dict(self) -> dict[str, str]:
        return {
            "error": "activation_receipt_invalid",
            "diagnostic_code": self.diagnostic_code,
            "hint": self.hint,
        }


@dataclasses.dataclass(frozen=True)
class VerifiedActivation:
    """Verified local app activation claims extracted from a signed JWS."""

    raw_jws: str
    kid: str
    sub: str
    issuer: str
    region: str
    aud: str
    app_id: str
    jti: str
    did_hash: Optional[str]
    email_masked: Optional[str]
    tier: str
    iat: int

    def public_claims(self) -> dict[str, Any]:
        """Return token-free verified metadata (never exposes ``raw_jws``)."""
        return {
            "kid": self.kid,
            "sub": self.sub,
            "issuer": self.issuer,
            "region": self.region,
            "aud": self.aud,
            "app_id": self.app_id,
            "jti": self.jti,
            "did_hash": self.did_hash,
            "email_masked": self.email_masked,
            "tier": self.tier,
            "iat": self.iat,
        }


def _valid_token_field(value: Any, max_len: int) -> bool:
    if not isinstance(value, str) or not value or len(value) > max_len:
        return False
    return not any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in value)


def _decode_b64url(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError("empty_base64url")
    # Strict ASCII printable base64url alphabet (no padding, no whitespace).
    if any(not (ch.isalnum() or ch in "-_") for ch in value):
        raise ValueError("invalid_base64url_chars")
    raw = value.encode("ascii")
    decoded = base64.urlsafe_b64decode(raw + b"=" * (-len(raw) % 4))
    # Reject non-canonical trailing bits / padding drift.
    if base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != value:
        raise ValueError("non_canonical_base64url")
    return decoded


def _read_pins_file_cached(path_str: str) -> dict[str, Any]:
    global _PINS_CACHE
    path = Path(path_str)
    try:
        st = os.stat(path)
        key = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
        cached = _PINS_CACHE
        if cached is not None and cached[0] == key:
            return cached[1]
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            return {}
        _PINS_CACHE = (key, loaded)
        return loaded
    except (OSError, ValueError):
        return {}


def pins() -> dict[str, Any]:
    """Load pinned regional Ed25519 JWKS from env override or bundled pins file."""
    explicit = os.environ.get(ACTIVATION_PIN_ENV, "").strip()
    if explicit:
        return _read_pins_file_cached(explicit)
    if _offline_session.pins is not _ORIG_OFFLINE_PINS:
        loaded = _offline_session.pins()
        return loaded if isinstance(loaded, dict) else {}
    offline_override = os.environ.get(PIN_ENV, "").strip()
    target = offline_override or str(Path(_offline_session.__file__).with_name("offline-session-pins.json"))
    return _read_pins_file_cached(target)


def pin_status(region: str | None = None, *, issuer: str | None = None) -> dict[str, Any]:
    """Return safe public-only pin diagnostics for activation verification."""
    all_pins = pins()
    if not all_pins:
        return {
            "configured": False,
            "diagnostic_code": "activation_pins_empty",
            "region": region or "",
            "issuer": "",
            "active_kids": [],
            "revoked_kids": [],
            "hint": "No activation public key pins are installed.",
        }
    if region is None:
        regions: dict[str, dict[str, Any]] = {}
        for name, entry in all_pins.items():
            if isinstance(name, str) and isinstance(entry, dict):
                regions[name] = pin_status(name)
        configured = any(info["configured"] for info in regions.values())
        return {
            "configured": configured,
            "diagnostic_code": "ok" if configured else "activation_pins_no_active_keys",
            "regions": regions,
            "hint": "" if configured else "No region has an active Ed25519 activation public key.",
        }
    trusted = all_pins.get(region)
    if not isinstance(trusted, dict) or not trusted:
        return {
            "configured": False,
            "diagnostic_code": "activation_pins_region_missing",
            "region": region,
            "issuer": "",
            "active_kids": [],
            "revoked_kids": [],
            "hint": f"Activation pins do not contain an entry for region '{region}'.",
        }
    pinned_issuer = str(trusted.get("issuer") or "")
    active_by_kid, revoked_kids, _dup, _inv = _inspect_region_keys(trusted)
    if issuer is not None and pinned_issuer != issuer:
        return {
            "configured": False,
            "diagnostic_code": "activation_pins_issuer_mismatch",
            "region": region,
            "issuer": pinned_issuer,
            "active_kids": sorted(active_by_kid),
            "revoked_kids": sorted(revoked_kids),
            "hint": f"Pinned issuer for region '{region}' does not match expected issuer.",
        }
    if not active_by_kid:
        return {
            "configured": False,
            "diagnostic_code": "activation_pins_no_active_keys",
            "region": region,
            "issuer": pinned_issuer,
            "active_kids": [],
            "revoked_kids": sorted(revoked_kids),
            "hint": f"Region '{region}' has no active Ed25519 activation keys configured.",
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


def _resolve_pinned_key(
    kid: str,
    *,
    expected_region: str | None,
    all_pins: dict[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    if not all_pins:
        raise ActivationReceiptError(
            "activation_pins_empty",
            "No activation public key pins are installed.",
        )

    if expected_region is not None:
        trusted = all_pins.get(expected_region)
        if not isinstance(trusted, dict) or not trusted:
            raise ActivationReceiptError(
                "activation_pins_region_missing",
                f"No activation public key pins are configured for region '{expected_region}'.",
            )
        active_by_kid, revoked_kids, duplicate_kids, invalid_kids = _inspect_region_keys(trusted)
        if kid in revoked_kids:
            raise ActivationReceiptError(
                "activation_pin_kid_revoked",
                f"Activation signing key kid '{kid}' is revoked.",
            )
        if kid in duplicate_kids:
            raise ActivationReceiptError(
                "activation_pin_kid_ambiguous",
                f"Multiple pin entries share kid '{kid}' for region '{expected_region}'.",
            )
        if kid in invalid_kids:
            raise ActivationReceiptError(
                "activation_pin_key_invalid",
                f"Pinned key for kid '{kid}' is not a valid Ed25519 OKP JWK.",
            )
        if not active_by_kid:
            raise ActivationReceiptError(
                "activation_pins_no_active_keys",
                f"No active Ed25519 activation keys are configured for region '{expected_region}'.",
            )
        key_entry = active_by_kid.get(kid)
        if key_entry is None:
            raise ActivationReceiptError(
                "activation_pin_kid_unknown",
                f"Signing key kid '{kid}' is not pinned for region '{expected_region}'.",
            )
        pinned_issuer = trusted.get("issuer")
        if not isinstance(pinned_issuer, str) or not pinned_issuer.strip():
            raise ActivationReceiptError(
                "activation_pins_issuer_mismatch",
                f"Pinned issuer is missing for region '{expected_region}'.",
            )
        return expected_region, pinned_issuer.strip(), key_entry

    matches: list[tuple[str, str, dict[str, Any]]] = []
    for region_name, trusted in all_pins.items():
        if not isinstance(region_name, str) or not isinstance(trusted, dict):
            continue
        active_by_kid, revoked_kids, duplicate_kids, invalid_kids = _inspect_region_keys(trusted)
        if kid in revoked_kids:
            raise ActivationReceiptError(
                "activation_pin_kid_revoked",
                f"Activation signing key kid '{kid}' is revoked.",
            )
        if kid in duplicate_kids:
            raise ActivationReceiptError(
                "activation_pin_kid_ambiguous",
                f"Multiple pin entries share kid '{kid}' for region '{region_name}'.",
            )
        if kid in invalid_kids:
            raise ActivationReceiptError(
                "activation_pin_key_invalid",
                f"Pinned key for kid '{kid}' is not a valid Ed25519 OKP JWK.",
            )
        if kid in active_by_kid:
            pinned_issuer = trusted.get("issuer")
            if not isinstance(pinned_issuer, str) or not pinned_issuer.strip():
                raise ActivationReceiptError(
                    "activation_pins_issuer_mismatch",
                    f"Pinned issuer is missing for region '{region_name}'.",
                )
            matches.append((region_name, pinned_issuer.strip(), active_by_kid[kid]))

    if len(matches) > 1:
        raise ActivationReceiptError(
            "activation_pin_kid_ambiguous",
            f"Signing key kid '{kid}' matched multiple regions; refusing ambiguous key.",
        )
    if not matches:
        raise ActivationReceiptError(
            "activation_pin_kid_unknown",
            f"Signing key kid '{kid}' is not pinned in any configured region.",
        )
    return matches[0]


def verify_receipt(
    raw_jws: str,
    *,
    expected_app_id: str | Iterable[str] = DEFAULT_APP_ID,
    expected_region: str | None = None,
    expected_issuer: str | None = None,
    expected_subject: str | None = None,
    pins_data: dict[str, Any] | None = None,
) -> VerifiedActivation:
    """Strictly verify a compact ``kdna-app-activation+jwt`` Ed25519 receipt offline.

    Does NOT require ``exp`` or ``sid``. Fails closed on any header, key,
    signature, issuer, region, audience, or schema violation.
    """
    if not isinstance(raw_jws, str):
        raise ActivationReceiptError(
            "activation_receipt_missing",
            "No activation_receipt JWS was provided.",
        )
    trimmed = raw_jws.strip()
    if (
        not trimmed
        or len(trimmed) > MAX_ACTIVATION_JWS_BYTES
        or not trimmed.isascii()
        or any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in trimmed)
    ):
        raise ActivationReceiptError(
            "activation_receipt_malformed",
            "activation_receipt is empty, overlong, or contains illegal characters.",
        )

    parts = trimmed.split(".")
    if len(parts) != 3 or any(not segment for segment in parts):
        raise ActivationReceiptError(
            "activation_receipt_malformed",
            "activation_receipt is not a compact three-part JWS.",
        )
    head_b64, body_b64, sig_b64 = parts

    try:
        header = json.loads(_decode_b64url(head_b64))
    except (ValueError, TypeError, UnicodeError, binascii.Error) as exc:
        raise ActivationReceiptError(
            "activation_header_invalid",
            "activation_receipt header could not be decoded as JSON.",
        ) from exc
    if not isinstance(header, dict):
        raise ActivationReceiptError(
            "activation_header_invalid",
            "activation_receipt header must be a JSON object.",
        )
    if header.get("alg") != "EdDSA" or header.get("typ") != EXPECTED_TYP:
        raise ActivationReceiptError(
            "activation_typ_invalid",
            f"activation_receipt header must use alg='EdDSA' and typ='{EXPECTED_TYP}'.",
        )
    kid = header.get("kid")
    if not _valid_token_field(kid, 128):
        raise ActivationReceiptError(
            "activation_kid_missing",
            "activation_receipt header is missing a valid kid.",
        )

    all_pins = pins() if pins_data is None else pins_data
    matched_region, pinned_issuer, key_entry = _resolve_pinned_key(
        kid,
        expected_region=expected_region,
        all_pins=all_pins,
    )
    if expected_issuer is not None and pinned_issuer != expected_issuer:
        raise ActivationReceiptError(
            "activation_pins_issuer_mismatch",
            f"Pinned issuer for region '{matched_region}' does not match expected issuer.",
        )

    try:
        pub_bytes = _decode_b64url(key_entry["x"])
        if len(pub_bytes) != 32:
            raise ValueError("ed25519_pubkey_length")
        public_key = Ed25519PublicKey.from_public_bytes(pub_bytes)
    except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error) as exc:
        raise ActivationReceiptError(
            "activation_pin_key_invalid",
            f"Pinned Ed25519 public key bytes for kid '{kid}' are invalid.",
        ) from exc

    try:
        sig_bytes = _decode_b64url(sig_b64)
        if len(sig_bytes) != 64:
            raise ValueError("ed25519_sig_length")
        public_key.verify(sig_bytes, f"{head_b64}.{body_b64}".encode("ascii"))
    except (InvalidSignature, ValueError, TypeError, UnicodeError, binascii.Error) as exc:
        raise ActivationReceiptError(
            "activation_signature_invalid",
            "activation_receipt Ed25519 signature verification failed.",
        ) from exc

    try:
        claims = json.loads(_decode_b64url(body_b64))
    except (ValueError, TypeError, UnicodeError, binascii.Error) as exc:
        raise ActivationReceiptError(
            "activation_payload_invalid",
            "activation_receipt payload could not be decoded as JSON.",
        ) from exc
    if not isinstance(claims, dict):
        raise ActivationReceiptError(
            "activation_payload_invalid",
            "activation_receipt payload must be a JSON object.",
        )

    if claims.get("schema") != EXPECTED_SCHEMA:
        raise ActivationReceiptError(
            "activation_schema_invalid",
            f"activation_receipt schema must be '{EXPECTED_SCHEMA}'.",
        )
    if claims.get("iss") != pinned_issuer:
        raise ActivationReceiptError(
            "activation_issuer_mismatch",
            "activation_receipt iss does not match the pinned regional issuer.",
        )
    claim_region = claims.get("region")
    if claim_region != matched_region or (
        expected_region is not None and claim_region != expected_region
    ):
        raise ActivationReceiptError(
            "activation_region_mismatch",
            "activation_receipt region does not match the pinned key region.",
        )

    aud = claims.get("aud")
    app_id = claims.get("app_id")
    if not _valid_token_field(aud, 128) or not _valid_token_field(app_id, 128) or aud != app_id:
        raise ActivationReceiptError(
            "activation_aud_mismatch",
            "activation_receipt aud and app_id must be non-empty matching identifiers.",
        )

    allowed_apps = (
        {expected_app_id}
        if isinstance(expected_app_id, str)
        else {item for item in expected_app_id if isinstance(item, str) and item}
    )
    if not allowed_apps or aud not in allowed_apps:
        raise ActivationReceiptError(
            "activation_aud_mismatch",
            "activation_receipt aud does not match expected app_id.",
        )

    sub = claims.get("sub")
    jti = claims.get("jti")
    tier = claims.get("tier")
    iat = claims.get("iat")
    if (
        not _valid_token_field(sub, 256)
        or not _valid_token_field(jti, 256)
        or not _valid_token_field(tier, 64)
        or type(iat) is not int
        or iat <= 0
    ):
        raise ActivationReceiptError(
            "activation_payload_invalid",
            "activation_receipt is missing valid sub, jti, tier, or positive integer iat.",
        )
    if expected_subject is not None and sub != expected_subject:
        raise ActivationReceiptError(
            "activation_subject_mismatch",
            "activation_receipt sub does not match the verified user subject.",
        )

    did_hash_raw = claims.get("did_hash")
    if did_hash_raw is not None:
        if not _valid_token_field(did_hash_raw, 128):
            raise ActivationReceiptError(
                "activation_payload_invalid",
                "activation_receipt did_hash is invalid.",
            )
        did_hash: Optional[str] = did_hash_raw
    else:
        did_hash = None

    email_raw = claims.get("email_masked")
    email_masked: Optional[str] = None
    if email_raw is not None:
        if not isinstance(email_raw, str):
            raise ActivationReceiptError(
                "activation_payload_invalid",
                "activation_receipt email_masked must be a string when present.",
            )
        if email_raw:
            if len(email_raw) > 320 or any(ord(c) < 0x20 or ord(c) == 0x7F for c in email_raw):
                raise ActivationReceiptError(
                    "activation_payload_invalid",
                    "activation_receipt email_masked contains illegal characters.",
                )
            email_masked = email_raw

    return VerifiedActivation(
        raw_jws=trimmed,
        kid=kid,
        sub=sub,
        issuer=pinned_issuer,
        region=matched_region,
        aud=aud,
        app_id=app_id,
        jti=jti,
        did_hash=did_hash,
        email_masked=email_masked,
        tier=tier,
        iat=iat,
    )


# -- Atomic 0o600 local activation storage (Keychain-decoupled) -----------------


def activation_file_path(base_dir: Path | None = None) -> Path:
    """Return the canonical ``activation.jws`` file path under ``state_dir()``."""
    return (Path(base_dir) if base_dir is not None else state_dir()) / ACTIVATION_FILENAME


def device_did_path(base_dir: Path | None = None) -> Path:
    """Return the canonical ``device.did`` file path under ``state_dir()``."""
    return (Path(base_dir) if base_dir is not None else state_dir()) / DEVICE_DID_FILENAME


def _fsync_dir(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write_0600(target: Path, content: bytes) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        _restrict_to_user(target.parent, is_dir=True)
    except OSError:
        pass
    try:
        existing = os.lstat(target)
        if not stat.S_ISREG(existing.st_mode):
            raise OSError("invalid_activation_target")
    except FileNotFoundError:
        pass
    temporary = target.with_name(f"{target.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _restrict_to_user(temporary, is_dir=False)
        os.replace(temporary, target)
        _fsync_dir(target.parent)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return target


def write_activation_file(raw_jws: str, *, base_dir: Path | None = None) -> Path:
    """Atomically write ``activation.jws`` with ``0o600`` mode and fsync."""
    if not isinstance(raw_jws, str):
        raise ActivationReceiptError("activation_receipt_malformed", "activation_receipt must be text.")
    trimmed = raw_jws.strip()
    raw_bytes = trimmed.encode("ascii", errors="strict")
    if (
        not raw_bytes
        or len(raw_bytes) > MAX_ACTIVATION_JWS_BYTES
        or any(b <= 0x20 or b >= 0x7F for b in raw_bytes)
    ):
        raise ActivationReceiptError(
            "activation_receipt_malformed",
            "activation_receipt bytes failed size or ASCII bounds.",
        )
    target = activation_file_path(base_dir)
    return _atomic_write_0600(target, raw_bytes)


def read_activation_file(*, base_dir: Path | None = None) -> Optional[str]:
    """Read ``activation.jws`` without following symlinks; returns ``None`` if absent."""
    target = activation_file_path(base_dir)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ActivationReceiptError(
            "activation_file_invalid",
            "activation.jws could not be opened safely (symlink or permission error).",
        ) from exc
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ActivationReceiptError(
                "activation_file_invalid",
                "activation.jws must be a regular file.",
            )
        raw = handle.read(MAX_ACTIVATION_JWS_BYTES + 1)
    if not raw or len(raw) > MAX_ACTIVATION_JWS_BYTES:
        raise ActivationReceiptError(
            "activation_file_invalid",
            "activation.jws is empty or exceeds the maximum byte limit.",
        )
    try:
        return raw.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise ActivationReceiptError(
            "activation_file_invalid",
            "activation.jws is not valid ASCII.",
        ) from exc


def delete_activation_file(*, base_dir: Path | None = None) -> bool:
    """Remove ``activation.jws`` safely and sync its parent directory."""
    target = activation_file_path(base_dir)
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if stat.S_ISDIR(st.st_mode):
        return False
    try:
        target.unlink(missing_ok=True)
        _fsync_dir(target.parent)
        return True
    except OSError:
        return False


def read_or_create_did_hash(*, base_dir: Path | None = None) -> str:
    """Return a persistent anonymous 64-hex device hash (``device.did``, ``0o600``)."""
    target = device_did_path(base_dir)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            if stat.S_ISREG(st.st_mode) and st.st_size <= 128:
                existing = handle.read(129).decode("ascii", errors="ignore").strip()
                if len(existing) == 64 and all(c in "0123456789abcdef" for c in existing):
                    return existing
    except OSError:
        pass
    generated = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
    try:
        _atomic_write_0600(target, (generated + "\n").encode("ascii"))
    except OSError:
        pass
    return generated
