"""Pairing invite bundles, dual relay pairing IDs, and proactive welcome frames.

Covers mobile companion pairing interop:

* **Dual pairing ID formats**: accepts BOTH 32-char hexadecimal IDs (Python
  relay) AND 16-char base64url IDs (Cloudflare Worker relay), rejecting
  malformed IDs by name.
* **Complete pairing invite/QR copy bundle**: bundles all four required fields
  (``relay_url``, ``account_id``, ``pairing_id``, ``code``) together with
  ``desktop_fingerprint`` into one structured JSON payload and compact
  ``kdna-pair://invite`` QR/copy URI.
* **Proactive signed encrypted welcome/identity frame**: builds and verifies
  the HPKE-sealed ``inbox_item`` identity welcome frame pushed immediately upon
  approving a paired mobile device, carrying ``kds`` / ``kdh`` / ``ksig`` /
  ``epoch`` so the mobile companion pins desktop identity immediately instead
  of stalling for a desktop question.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Optional
from urllib.parse import parse_qs, urlsplit

from .keys import EdgeKeyRing, desktop_identity_fingerprint
from .sealed import (
    CODE_EDGE_UNAUTHENTICATED,
    DIRECTION_TO_DEVICE,
    SealedRefused,
    open_content_frame,
)
from .wire import b64u_decode, b64u_encode, is_sealed

PAIRING_BUNDLE_SCHEMA = "kdna.pairing.invite/1"
PAIRING_URI_SCHEME = "kdna-pair"
PAIRING_URI_HOST = "invite"
PAIRING_URI_MAX_BYTES = 8192

#: Python relay emits 32 lowercase/uppercase hex characters (UUIDv4 hex).
PAIRING_ID_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
#: Cloudflare Worker relay emits 16 unpadded base64url characters.
PAIRING_ID_B64U16_RE = re.compile(r"^[A-Za-z0-9_-]{16}$")

PAIRING_FORMAT_HEX32 = "hex32"
PAIRING_FORMAT_B64U16 = "base64url16"

#: Proactive welcome/identity frame item prefix & purpose tag.
WELCOME_ITEM_PREFIX = "pairing-identity:"
WELCOME_FRAME_PURPOSE = "pairing_welcome_identity"

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_FINGERPRINT_RE = re.compile(r"^[A-Za-z0-9_-]{16}$")
_TLS_SPKI_SHA256_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")


class PairingBundleError(ValueError):
    """A pairing ID or invite bundle failed validation."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def classify_pairing_id(pairing_id: Any) -> Optional[str]:
    """Return ``"hex32"``, ``"base64url16"``, or ``None`` if not a valid pairing ID."""
    if not isinstance(pairing_id, str):
        return None
    if PAIRING_ID_HEX32_RE.fullmatch(pairing_id):
        return PAIRING_FORMAT_HEX32
    if PAIRING_ID_B64U16_RE.fullmatch(pairing_id):
        return PAIRING_FORMAT_B64U16
    return None


def is_valid_pairing_id(pairing_id: Any) -> bool:
    """True when ``pairing_id`` matches either 32-char hex or 16-char base64url."""
    return classify_pairing_id(pairing_id) is not None


def validate_pairing_id(pairing_id: Any) -> tuple[str, str]:
    """Validate ``pairing_id`` and return ``(pairing_id, format_name)``."""
    fmt = classify_pairing_id(pairing_id)
    if fmt is None:
        raise PairingBundleError(
            "invalid_pairing_id",
            "pairing_id must be either 32-char hex (Python relay) or 16-char base64url (Cloudflare Worker)",
        )
    return str(pairing_id), fmt


def _validate_relay_url(raw: Any) -> str:
    if not isinstance(raw, str):
        raise PairingBundleError("invalid_relay_url", "relay_url must be a non-empty URL string")
    value = raw.strip()
    if not value or any(ch.isspace() for ch in value) or _CONTROL_CHAR_RE.search(value):
        raise PairingBundleError("invalid_relay_url", "relay_url contains invalid whitespace or control characters")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https", "ws", "wss") or not parsed.hostname:
        raise PairingBundleError("invalid_relay_url", "relay_url must use http(s):// or ws(s):// with a host")
    if parsed.username is not None or parsed.password is not None:
        raise PairingBundleError("invalid_relay_url", "relay_url must not embed credentials")
    if parsed.query or parsed.fragment:
        raise PairingBundleError("invalid_relay_url", "relay_url must not contain query or fragment")
    return value.rstrip("/")


def _validate_non_empty_field(raw: Any, *, field_name: str, max_len: int = 128) -> str:
    if not isinstance(raw, str):
        raise PairingBundleError(f"missing_{field_name}", f"{field_name} must be a non-empty string")
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > max_len or _CONTROL_CHAR_RE.search(cleaned):
        raise PairingBundleError(f"invalid_{field_name}", f"{field_name} is empty, too long, or contains control chars")
    return cleaned


def _validate_desktop_url(raw: Any) -> str:
    if not isinstance(raw, str):
        raise PairingBundleError("invalid_pairing_bundle", "desktop_url must be a string")
    value = raw.strip()
    if not value or any(ch.isspace() for ch in value) or _CONTROL_CHAR_RE.search(value):
        raise PairingBundleError("invalid_pairing_bundle", "desktop_url contains invalid whitespace or control characters")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname:
        raise PairingBundleError("invalid_pairing_bundle", "desktop_url must use https:// with a host")
    if parsed.username is not None or parsed.password is not None:
        raise PairingBundleError("invalid_pairing_bundle", "desktop_url must not embed credentials")
    if parsed.query or parsed.fragment or (parsed.path and parsed.path != "/"):
        raise PairingBundleError("invalid_pairing_bundle", "desktop_url must not contain path, query, or fragment")
    return value.rstrip("/")


@dataclass(frozen=True)
class PairingInviteBundle:
    """Complete pairing invite bundle carrying all 4 pairing fields + desktop fingerprint (+ optional pinned LAN HTTPS)."""

    relay_url: str
    account_id: str
    pairing_id: str
    code: str
    desktop_fingerprint: str
    pairing_id_format: str = ""
    expires_at: str = ""
    expires_in: Optional[int] = None
    desktop_url: str = ""
    desktop_tls_spki_sha256: str = ""

    def __post_init__(self) -> None:
        relay = _validate_relay_url(self.relay_url)
        account = _validate_non_empty_field(self.account_id, field_name="account_id", max_len=128)
        pid, fmt = validate_pairing_id(self.pairing_id)
        declared_fmt = str(self.pairing_id_format or "").strip()
        if declared_fmt and declared_fmt != fmt:
            raise PairingBundleError(
                "invalid_pairing_bundle",
                f"pairing_id_format {declared_fmt!r} does not match pairing_id format {fmt!r}",
            )
        code = _validate_non_empty_field(self.code, field_name="code", max_len=32)
        fp = str(self.desktop_fingerprint or "").strip()
        if fp and not _FINGERPRINT_RE.fullmatch(fp):
            raise PairingBundleError(
                "invalid_desktop_fingerprint",
                "desktop_fingerprint must be 16 base64url characters when provided",
            )
        exp_at = str(self.expires_at or "").strip()
        if exp_at and _CONTROL_CHAR_RE.search(exp_at):
            raise PairingBundleError("invalid_expires_at", "expires_at contains control characters")
        exp_in = self.expires_in
        if exp_in is not None:
            if isinstance(exp_in, bool) or not isinstance(exp_in, int) or exp_in <= 0:
                raise PairingBundleError("invalid_expires_in", "expires_in must be a positive integer")

        raw_desktop_url = str(self.desktop_url or "").strip()
        raw_spki = str(self.desktop_tls_spki_sha256 or "").strip()
        if bool(raw_desktop_url) != bool(raw_spki):
            raise PairingBundleError(
                "invalid_pairing_bundle",
                "desktop_url and desktop_tls_spki_sha256 must appear together",
            )
        clean_desktop_url = ""
        clean_spki = ""
        if raw_desktop_url and raw_spki:
            clean_desktop_url = _validate_desktop_url(raw_desktop_url)
            if not _TLS_SPKI_SHA256_RE.fullmatch(raw_spki):
                raise PairingBundleError(
                    "invalid_pairing_bundle",
                    "desktop_tls_spki_sha256 must be 43 unpadded base64url characters",
                )
            clean_spki = raw_spki

        object.__setattr__(self, "relay_url", relay)
        object.__setattr__(self, "account_id", account)
        object.__setattr__(self, "pairing_id", pid)
        object.__setattr__(self, "pairing_id_format", fmt)
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "desktop_fingerprint", fp)
        object.__setattr__(self, "expires_at", exp_at)
        object.__setattr__(self, "expires_in", exp_in)
        object.__setattr__(self, "desktop_url", clean_desktop_url)
        object.__setattr__(self, "desktop_tls_spki_sha256", clean_spki)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema": PAIRING_BUNDLE_SCHEMA,
            "relay_url": self.relay_url,
            "account_id": self.account_id,
            "pairing_id": self.pairing_id,
            "pairing_id_format": self.pairing_id_format,
            "code": self.code,
            "desktop_fingerprint": self.desktop_fingerprint,
        }
        if self.expires_at:
            payload["expires_at"] = self.expires_at
        if self.expires_in is not None:
            payload["expires_in"] = self.expires_in
        if self.desktop_url and self.desktop_tls_spki_sha256:
            payload["desktop_url"] = self.desktop_url
            payload["desktop_tls_spki_sha256"] = self.desktop_tls_spki_sha256
        return payload

    def to_qr_uri(self) -> str:
        """Compact single-token QR / copy-paste URI containing all 5 fields."""
        encoded_json = json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("ascii")
        return f"{PAIRING_URI_SCHEME}://{PAIRING_URI_HOST}?p={b64u_encode(encoded_json)}"

    def to_copy_bundle(self) -> dict[str, Any]:
        """Structured copy/QR bundle for UI display or clipboard export."""
        return {
            **self.to_dict(),
            "qr_uri": self.to_qr_uri(),
        }


def build_pairing_invite_bundle(
    *,
    relay_url: str,
    account_id: str,
    pairing_id: str,
    code: str,
    desktop_fingerprint: str,
    pairing_id_format: str = "",
    expires_at: str = "",
    expires_in: Optional[int] = None,
    desktop_url: str = "",
    desktop_tls_spki_sha256: str = "",
    require_fingerprint: bool = True,
) -> PairingInviteBundle:
    """Build and validate a complete pairing invite bundle."""
    fp = str(desktop_fingerprint or "").strip()
    if require_fingerprint and not fp:
        raise PairingBundleError(
            "missing_desktop_fingerprint",
            "desktop_fingerprint is required in a sealed pairing invite bundle",
        )
    return PairingInviteBundle(
        relay_url=relay_url,
        account_id=account_id,
        pairing_id=pairing_id,
        pairing_id_format=pairing_id_format,
        code=code,
        desktop_fingerprint=fp,
        expires_at=expires_at,
        expires_in=expires_in,
        desktop_url=desktop_url,
        desktop_tls_spki_sha256=desktop_tls_spki_sha256,
    )


def parse_pairing_invite_bundle(
    raw: str | Mapping[str, Any],
    *,
    require_fingerprint: bool = True,
) -> PairingInviteBundle:
    """Parse a pairing invite bundle from a dict, JSON string, or ``kdna-pair://`` QR URI."""
    data: Any
    if isinstance(raw, Mapping):
        data = dict(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if text.startswith(f"{PAIRING_URI_SCHEME}://"):
            if len(text.encode("utf-8")) > PAIRING_URI_MAX_BYTES:
                raise PairingBundleError("invalid_pairing_uri", "pairing URI exceeds maximum byte length")
            parsed = urlsplit(text)
            if (
                parsed.scheme != PAIRING_URI_SCHEME
                or parsed.netloc != PAIRING_URI_HOST
                or parsed.path
                or parsed.fragment
                or parsed.username is not None
                or parsed.password is not None
                or parsed.port is not None
            ):
                raise PairingBundleError("invalid_pairing_uri", "unsupported pairing URI target")
            params = parse_qs(parsed.query, keep_blank_values=False)
            blob_list = params.get("p") or []
            if set(params.keys()) != {"p"} or len(blob_list) != 1:
                raise PairingBundleError("invalid_pairing_uri", "pairing URI must carry a single payload parameter 'p'")
            try:
                decoded = b64u_decode(blob_list[0]).decode("utf-8")
                data = json.loads(decoded)
            except Exception as exc:
                raise PairingBundleError("invalid_pairing_uri", f"cannot decode pairing URI: {exc}") from exc
        else:
            try:
                data = json.loads(text)
            except ValueError as exc:
                raise PairingBundleError("invalid_pairing_bundle", f"cannot parse JSON bundle: {exc}") from exc
    else:
        raise PairingBundleError("invalid_pairing_bundle", "invite bundle must be a mapping or string")

    if not isinstance(data, Mapping):
        raise PairingBundleError("invalid_pairing_bundle", "invite bundle payload must be an object")
    schema = data.get("schema")
    if schema is not None and schema != PAIRING_BUNDLE_SCHEMA:
        raise PairingBundleError(
            "unsupported_pairing_schema",
            f"unsupported pairing invite schema: {schema!r}",
        )
    raw_desktop_url = data.get("desktop_url")
    raw_spki = data.get("desktop_tls_spki_sha256")
    if raw_desktop_url is not None and not isinstance(raw_desktop_url, str):
        raise PairingBundleError("invalid_pairing_bundle", "desktop_url must be a string")
    if raw_spki is not None and not isinstance(raw_spki, str):
        raise PairingBundleError("invalid_pairing_bundle", "desktop_tls_spki_sha256 must be a string")
    raw_pid_fmt = data.get("pairing_id_format")
    if raw_pid_fmt is not None and not isinstance(raw_pid_fmt, str):
        raise PairingBundleError("invalid_pairing_bundle", "pairing_id_format must be a string")
    return build_pairing_invite_bundle(
        relay_url=data.get("relay_url", ""),
        account_id=data.get("account_id", ""),
        pairing_id=data.get("pairing_id", ""),
        pairing_id_format=str(raw_pid_fmt or ""),
        code=data.get("code", ""),
        desktop_fingerprint=data.get("desktop_fingerprint", ""),
        expires_at=str(data.get("expires_at") or ""),
        expires_in=data.get("expires_in"),
        desktop_url=str(raw_desktop_url or ""),
        desktop_tls_spki_sha256=str(raw_spki or ""),
        require_fingerprint=require_fingerprint,
    )


def build_welcome_identity_inner(
    *,
    device_id: str,
    pairing_id: str,
    desktop_fingerprint: str,
    epoch: str,
    epoch_until: int,
    account_id: str = "",
    created_at: str = "",
) -> dict[str, Any]:
    """Construct the inner payload for a proactive signed welcome/identity frame.

    Uses the existing resolved-notification ``inbox_item`` envelope so the
    mobile companion receives the desktop's pinned Ed25519 identity (``kds``)
    and active X25519 epoch (``kdh`` / ``ksig`` / ``epoch``) immediately upon
    pairing approval without waiting for a desktop question.
    """
    clean_dev = _validate_non_empty_field(device_id, field_name="device_id", max_len=128)
    clean_pid = _validate_non_empty_field(pairing_id, field_name="pairing_id", max_len=128)
    clean_fp = _validate_non_empty_field(desktop_fingerprint, field_name="desktop_fingerprint", max_len=32)
    if not _FINGERPRINT_RE.fullmatch(clean_fp):
        raise PairingBundleError(
            "invalid_desktop_fingerprint",
            "desktop_fingerprint must be 16 base64url characters",
        )
    clean_epoch = _validate_non_empty_field(epoch, field_name="epoch", max_len=64)
    if isinstance(epoch_until, bool) or not isinstance(epoch_until, int) or epoch_until <= 0:
        raise PairingBundleError("invalid_epoch_until", "epoch_until must be a positive integer")

    ts = created_at.strip() if isinstance(created_at, str) and created_at.strip() else (
        datetime.now(timezone.utc).isoformat()
    )
    item_id = f"{WELCOME_ITEM_PREFIX}{clean_pid}"
    welcome_meta: dict[str, Any] = {
        "purpose": WELCOME_FRAME_PURPOSE,
        "pairing_id": clean_pid,
        "desktop_fingerprint": clean_fp,
        "epoch": clean_epoch,
        "epoch_until": epoch_until,
        "proactive": True,
    }
    if account_id:
        welcome_meta["account_id"] = str(account_id).strip()[:128]
    return {
        "provider": "mobile",
        "kind": "inbox_item",
        "device_id": clean_dev,
        "item": {
            "item_id": item_id,
            "revision": 1,
            "kind": "notification",
            "state": "resolved",
            "inbox": "default",
            "created_at": ts,
            "title_short": "核对电脑身份",
            "session_id": "",
            "session_title_short": "",
            "options_label": [],
            "allow_text": False,
            "multi": False,
            "collapse_key": f"item:{item_id}",
        },
        "welcome": welcome_meta,
    }


def verify_welcome_identity_frame(
    frame: Mapping[str, Any],
    *,
    phone_ring: EdgeKeyRing,
    now: float,
    expected_fingerprint: Optional[str] = None,
    expected_pairing_id: Optional[str] = None,
) -> dict[str, Any]:
    """Open and authenticate a proactive desktop welcome/identity frame on the mobile side."""
    if not is_sealed(frame):
        raise SealedRefused(
            CODE_EDGE_UNAUTHENTICATED,
            "proactive welcome/identity frame must be HPKE-sealed (sealed/1)",
        )

    def _trust(identity_pub: bytes) -> bool:
        if expected_fingerprint is None:
            return True
        return desktop_identity_fingerprint(identity_pub) == expected_fingerprint

    inner = open_content_frame(
        frame,
        ring=phone_ring,
        direction=DIRECTION_TO_DEVICE,
        now=float(now),
        peer_identity=None,
        trust_identity=_trust,
    )
    kds = b64u_decode(str(frame["kds"]))
    kdh = b64u_decode(str(frame["kdh"]))
    fp = desktop_identity_fingerprint(kds)

    welcome = inner.get("welcome")
    if not isinstance(welcome, dict) or welcome.get("purpose") != WELCOME_FRAME_PURPOSE:
        raise SealedRefused(
            CODE_EDGE_UNAUTHENTICATED,
            "sealed welcome frame missing valid proactive welcome metadata",
        )
    if str(welcome.get("desktop_fingerprint") or "") != fp:
        raise SealedRefused(
            CODE_EDGE_UNAUTHENTICATED,
            "welcome desktop_fingerprint does not match authenticated kds identity",
        )
    if str(welcome.get("epoch") or "") != str(frame.get("epoch") or ""):
        raise SealedRefused(
            CODE_EDGE_UNAUTHENTICATED,
            "welcome epoch does not match outer authenticated epoch",
        )
    if expected_pairing_id is not None and str(welcome.get("pairing_id") or "") != expected_pairing_id:
        raise SealedRefused(
            CODE_EDGE_UNAUTHENTICATED,
            "welcome pairing_id does not match expected pairing session",
        )
    return {
        "ok": True,
        "inner": inner,
        "welcome": welcome,
        "desktop_identity_public": kds,
        "desktop_dh_public": kdh,
        "desktop_fingerprint": fp,
        "desktop_epoch": str(frame["epoch"]),
        "epoch_until": frame.get("epoch_until"),
    }


__all__ = [
    "PAIRING_BUNDLE_SCHEMA",
    "PAIRING_FORMAT_B64U16",
    "PAIRING_FORMAT_HEX32",
    "PAIRING_ID_B64U16_RE",
    "PAIRING_ID_HEX32_RE",
    "PAIRING_URI_HOST",
    "PAIRING_URI_MAX_BYTES",
    "PAIRING_URI_SCHEME",
    "WELCOME_FRAME_PURPOSE",
    "WELCOME_ITEM_PREFIX",
    "PairingBundleError",
    "PairingInviteBundle",
    "build_pairing_invite_bundle",
    "build_welcome_identity_inner",
    "classify_pairing_id",
    "is_valid_pairing_id",
    "parse_pairing_invite_bundle",
    "validate_pairing_id",
    "verify_welcome_identity_frame",
]
