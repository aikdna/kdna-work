"""Device identity, pairing and per-device revocation — the desktop half of Phase 2.

The mobile-relay design (``docs/integration/kdnawork-mobile-relay-design-20260918.md`` §3.3 /
§3.6, kept in the coordination repo) puts the *authority* over devices on the desktop: the cloud
may carry a pairing request and later carry answer frames, but only the desktop approves a
pairing and only the desktop's own registry decides whether a mobile frame is accepted. This
module is that authority, and nothing else — it opens no connection, sends no frame, and holds no
permission engine.

Three things are deliberately reused instead of re-invented:

* the **account** is the login-wall identity (``account_wall``). A device record only carries the
  account it was paired under; there is no second sign-in and no second account store;
* the **transport** is the existing cloud relay (``connectors.relay_client``). This module never
  talks to it — the outbound side is ``coworker/mobile_relay.py``;
* the **credential** is device-scoped and short-lived (access + rotating refresh). The login-wall
  session authorizes the whole machine, so it is never handed to a phone (design §3.3 红线).

Why device credentials live here rather than in the desktop API token
(``COWORKER_API_TOKEN``): that token is process-scoped and regenerated on every launch
(``surfaces/gui/src-tauri/src/lib.rs``), so it can never be a device's identity across restarts.

Revocation is *immediate and local*: :meth:`DeviceRegistry.revoke` deletes every token of that
device and flips its state, and :meth:`DeviceRegistry.authorize_frame` re-reads the registry on
every single frame — never caching "already paired" into a connection lifetime (design §3.6 三条
缺一不可的第 1、3 条). A revoked device's old access token **and** its old refresh token both
fail from that moment.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import relay_tokens
from .secrets import write_private_text

# Device states (the only two: a revoked device is never resurrected — re-pairing makes a new one).
STATE_ACTIVE = "active"
STATE_REVOKED = "revoked"

# Pairing-challenge states. ``pending`` covers both "code not yet used" and "request awaiting the
# owner's decision" (``submitted_at`` non-empty) — the desktop is the only decider.
PAIRING_PENDING = "pending"
PAIRING_APPROVED = "approved"
PAIRING_DENIED = "denied"
PAIRING_EXPIRED = "expired"

# Defaults from the design: pairing code ≤5 min, access token ≤15 min, refresh rotates, and a
# handful of wrong codes kills the challenge instead of allowing an offline brute force.
DEFAULT_PAIRING_TTL = 300.0
DEFAULT_ACCESS_TTL = 900.0
DEFAULT_REFRESH_TTL = 30 * 24 * 3600.0
DEFAULT_MAX_ATTEMPTS = 5

TOKEN_ACCESS = "access"
TOKEN_REFRESH = "refresh"

# Who minted a pairing challenge. ``local`` is the desktop's own flow (``begin_pairing`` →
# ``submit_pairing`` → ``decide_pairing``): the desktop is the issuer of the challenge *and* of
# the credential. ``relay`` is the deployed mobile flow: the relay holds the challenge, the phone
# redeems the code there, and the desktop only receives the hint — so the desktop records the
# request, decides it, and the **relay** issues the credential (R1, 2026-09-19).
ORIGIN_LOCAL = "local"
ORIGIN_RELAY = "relay"

# The refusal the relay path uses when a token is well formed but was not signed by the relay
# this desktop trusts. One name for "wrong issuer", never merged into a generic "bad token".
CODE_UNTRUSTED_ISSUER = "untrusted_device_token"


class DeviceAuthError(RuntimeError):
    """A mobile frame or credential was refused. ``code`` is the machine-readable reason."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, str]:
        return {"ok": False, "code": self.code, "error": self.reason}


def _now(clock: Callable[[], float]) -> float:
    return float(clock())


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()


def _hash_token(token: str) -> str:
    """Hash a bearer token for storage. Random 32-byte tokens need no per-token salt."""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _hash_code(pairing_id: str, salt: str, code: str) -> str:
    """Hash a short pairing code. The salt is per-challenge so equal codes never collide."""
    return hashlib.sha256(f"{pairing_id}:{salt}:{code}".encode("utf-8")).hexdigest()


@dataclass
class Device:
    """One paired device. ``account_id`` is the login-wall identity it was paired under."""

    device_id: str
    display_name: str
    platform: str
    public_key: str
    account_id: str = ""
    state: str = STATE_ACTIVE
    created_at: str = ""
    last_seen_at: str = ""
    revoked_at: str = ""
    revoked_reason: str = ""
    work_account_binding: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def view(self) -> dict[str, Any]:
        """The GUI/API view — everything except the credential material (which is a hash anyway)."""
        data = self.to_dict()
        data.pop("work_account_binding")
        return data


@dataclass
class PairingChallenge:
    """One pairing challenge: created by the desktop, completed (code) by the device, decided
    (approve/deny) by the desktop again. The code alone never yields a credential."""

    pairing_id: str
    code_salt: str
    code_hash: str
    account_id: str = ""
    created_at: str = ""
    expires_at: str = ""
    state: str = PAIRING_PENDING
    device_name: str = ""
    platform: str = ""
    public_key: str = ""
    submitted_at: str = ""
    decided_at: str = ""
    reason: str = ""
    attempts: int = 0
    device_id: str = ""
    #: ``local`` (this desktop minted the challenge) or ``relay`` (the relay did; the desktop
    #: only saw the hint). The value decides who issues the credential once it is approved.
    origin: str = ORIGIN_LOCAL
    _expires_ts: float = field(default=0.0, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def view(self) -> dict[str, Any]:
        """External view: no salt, no code hash, no expiry epoch."""
        return {
            "pairing_id": self.pairing_id,
            "state": self.state,
            "account_id": self.account_id,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "device_name": self.device_name,
            "platform": self.platform,
            "public_key": self.public_key,
            "submitted_at": self.submitted_at,
            "decided_at": self.decided_at,
            "reason": self.reason,
            "attempts": self.attempts,
            "device_id": self.device_id,
            "origin": self.origin,
        }


class DeviceRegistry:
    """The desktop-owned device table, pairing challenges and device credentials.

    One JSON file under the state directory holds all three. The file is written user-only
    (``write_private_text``) because it holds credential *hashes* and pairing-code hashes; the
    plaintext code and the plaintext tokens exist only in the response that hands them over once.
    """

    def __init__(
        self,
        path: Optional[str | Path] = None,
        *,
        clock: Callable[[], float] = time.time,
        access_ttl: float = DEFAULT_ACCESS_TTL,
        refresh_ttl: float = DEFAULT_REFRESH_TTL,
        pairing_ttl: float = DEFAULT_PAIRING_TTL,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        self.path = Path(path).expanduser() if path else None
        self._clock = clock
        self._access_ttl = float(access_ttl)
        self._refresh_ttl = float(refresh_ttl)
        self._pairing_ttl = float(pairing_ttl)
        self._max_attempts = int(max_attempts)
        self._assistant_changed = lambda device_id: None
        self._lock = threading.RLock()
        self._devices: dict[str, Device] = {}
        self._pairings: dict[str, PairingChallenge] = {}
        # token hash -> {device_id, kind, issued_at, expires_at}
        self._tokens: dict[str, dict[str, Any]] = {}
        # The relay whose device credentials this desktop accepts, installed when the relay
        # connection is established (``set_relay_trust``). Empty = the desktop only knows its own
        # self-minted tokens, i.e. the local flow.
        self._relay_trust: dict[str, Any] = {}
        # device_id -> the highest relay credential generation seen so far. Revealed by the tokens
        # themselves, so a rotated or revoked credential stays refused even offline (R3).
        self._relay_generations: dict[str, int] = {}
        # Private registration incarnations, not relay credential generations and
        # not part of Device.view(). Persisted with the device in the SAME write.
        self._registration_incarnations: dict[str, str] = {}
        self._load()

    # -- persistence -------------------------------------------------------------
    def _load(self) -> None:
        if not (self.path and self.path.is_file()):
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        for raw in data.get("devices", []) or []:
            try:
                device = Device(**raw)
            except TypeError:
                continue
            self._devices[device.device_id] = device
        for raw in data.get("pairings", []) or []:
            raw = dict(raw)
            expires_ts = float(raw.pop("_expires_ts", 0.0) or 0.0)
            try:
                challenge = PairingChallenge(**raw)
            except TypeError:
                continue
            challenge._expires_ts = expires_ts
            self._pairings[challenge.pairing_id] = challenge
        for token_hash, entry in (data.get("tokens") or {}).items():
            if isinstance(entry, dict):
                self._tokens[str(token_hash)] = dict(entry)
        trust = data.get("relay_trust")
        if isinstance(trust, dict) and trust.get("public_key"):
            self._relay_trust = dict(trust)
        for device_id, generation in (data.get("relay_generations") or {}).items():
            try:
                self._relay_generations[str(device_id)] = int(generation)
            except (TypeError, ValueError):
                continue
        incarnations = data.get("registration_incarnations", {})
        if isinstance(incarnations, dict):
            self._registration_incarnations = dict(incarnations)

    def _save(self) -> None:
        if not self.path:
            return
        payload = {
            "devices": [d.to_dict() for d in self._devices.values()],
            "pairings": [p.to_dict() for p in self._pairings.values()],
            "tokens": self._tokens,
            "relay_trust": self._relay_trust,
            "relay_generations": self._relay_generations,
            "registration_incarnations": self._registration_incarnations,
        }
        write_private_text(self.path, json.dumps(payload, indent=2, ensure_ascii=False))

    # -- the relay trust anchor (R1: the relay is the single issuer) ----------------
    def set_relay_trust(
        self,
        public_key: str,
        *,
        key_id: str = "",
        installed_at: str = "",
        source: str = "",
        keys: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Install the **anchor set** of the relay whose device credentials this desktop accepts.

        Called when the relay connection is established (the desktop fetches ``GET
        /signing-key``). Only a **public** key is ever stored here: this desktop has no signing
        path and no relay private key, so it can verify a relay credential but cannot mint one.

        The relay publishes its whole ring -- one ``primary`` key plus every ``verifying`` key that
        is still inside its rotation window -- so installing the set (rather than one key) is what
        makes a key rotation usable instead of a mass re-pairing. ``keys`` omitted keeps the
        phase-4 behaviour exactly: the single ``public_key`` **is** the set.
        """
        anchor = str(public_key or "").strip()
        published = [item for item in (keys or []) if isinstance(item, dict)]
        if not anchor and not published:
            return {"ok": False, "code": "missing_signing_key", "error": "中继未提供签名公钥"}
        installed_ts = _now(self._clock)
        normalized = relay_tokens.anchor_keys_from_document(
            {"public_key": anchor, "key_id": str(key_id or ""), "keys": published},
            installed_at=installed_ts,
            primary_key=anchor,
            primary_key_id=str(key_id or ""),
        )
        if not normalized:
            return {"ok": False, "code": "missing_signing_key", "error": "中继未提供签名公钥"}
        self._relay_trust = {
            "public_key": anchor,
            "key_id": str(key_id or "") or relay_tokens.key_id_for(anchor) or normalized[0]["key_id"],
            "installed_at": str(installed_at or _iso(_now(self._clock))),
            "source": str(source or ""),
            "keys": normalized,
        }
        self._save()
        return {"ok": True, **self.relay_trust()}

    def clear_relay_trust(self) -> None:
        """Forget the relay anchor (a disconnect is not a reason to keep trusting it)."""
        self._relay_trust = {}
        self._save()

    def relay_trust(self) -> dict[str, Any]:
        """The anchor set's public view: the primary, when/how it was installed, every window."""
        if not self._relay_trust:
            return {"installed": False}
        keys = [relay_tokens.anchor_key_summary(key) for key in self.relay_trust_keys()]
        return {
            "installed": True,
            "public_key": str(self._relay_trust.get("public_key") or ""),
            "key_id": str(self._relay_trust.get("key_id") or ""),
            "installed_at": str(self._relay_trust.get("installed_at") or ""),
            "source": str(self._relay_trust.get("source") or ""),
            "key_count": len(keys),
            "keys": keys,
        }

    def relay_trust_keys(self) -> list[dict[str, Any]]:
        """The installed anchors, in published order (primary first). Empty = the local flow."""
        raw = self._relay_trust.get("keys")
        if isinstance(raw, list) and raw:
            return [dict(item) for item in raw if isinstance(item, dict)]
        anchor = str(self._relay_trust.get("public_key") or "")
        if not anchor:
            return []
        # A phase-4 trust record (or a relay that publishes one key): the single key is the set.
        return relay_tokens.anchor_keys_from_document(
            {"public_key": anchor, "key_id": str(self._relay_trust.get("key_id") or "")},
            installed_at=_now(self._clock),
            primary_key=anchor,
            primary_key_id=str(self._relay_trust.get("key_id") or ""),
        )

    # -- devices ------------------------------------------------------------------
    def get(self, device_id: str) -> Optional[Device]:
        return self._devices.get(str(device_id or ""))

    def list(self) -> list[Device]:
        return sorted(self._devices.values(), key=lambda d: d.created_at)

    def active_devices(self) -> list[Device]:
        """Every device a pending item may be delivered to, oldest pairing first."""
        return [d for d in self.list() if d.state == STATE_ACTIVE]

    def is_active(self, device_id: str) -> bool:
        device = self.get(device_id)
        return device is not None and device.state == STATE_ACTIVE

    @contextmanager
    def assistant_pairing(self, device_id: str, subject: str, *, require_active=True):
        """Internal, durable pairing snapshot held against register/revoke.

        No consent is implied. Legacy records have a deterministic fingerprint;
        merely reading/granting one does not migrate its file. New registrations
        always mint an incarnation, even when ID/key/clock are unchanged.
        """
        with self._lock:
            device = self.get(device_id)
            if device is None or not subject or device.account_id != subject:
                raise DeviceAuthError("assistant_device_unavailable", "设备未绑定当前账号")
            if require_active and device.state != STATE_ACTIVE:
                raise DeviceAuthError("assistant_device_inactive", "设备已撤销")
            try:
                if not self.path:
                    raise ValueError("nonpersistent registry")
                data = json.loads(self.path.read_text(encoding="utf-8"))
                rows = [row for row in data["devices"] if row["device_id"] == device.device_id]
                incarnations = data.get("registration_incarnations", {})
                incarnation = incarnations.get(device.device_id, "")
                if (len(rows) != 1 or Device(**rows[0]).to_dict() != device.to_dict()
                        or not isinstance(incarnation, str)
                        or incarnation != self._registration_incarnations.get(device.device_id, "")):
                    raise ValueError("registry does not match durable pairing")
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                raise DeviceAuthError("assistant_pairing_unavailable", "设备配对记录不可用") from exc
            # public_key is the approved edge bundle, not relay signing-key trust
            # or the access-token generation. Any actual paired key change binds
            # a different consent, while ordinary relay token refresh does not.
            binding = [device.device_id, device.account_id, device.public_key,
                       device.created_at, incarnation]
            yield hashlib.sha256(json.dumps(binding, ensure_ascii=False).encode()).hexdigest()

    def touch(self, device_id: str) -> Optional[Device]:
        """Record activity. Refuses (returns None) for unknown or revoked devices."""
        with self._lock:
            device = self._devices.get(str(device_id or ""))
            if device is None or device.state != STATE_ACTIVE:
                return None
            device.last_seen_at = _iso(_now(self._clock))
            self._save()
            return device

    def register(
        self,
        *,
        device_name: str,
        platform: str = "",
        public_key: str = "",
        account_id: str = "",
        device_id: str = "",
        work_account_binding: str = "",
    ) -> Device:
        """Add a device to the registry. Only pairing approval calls this — never a frame."""
        with self._lock:
            device = Device(
                device_id=str(device_id or uuid.uuid4().hex),
                display_name=str(device_name or "未命名设备"),
                platform=str(platform or ""),
                public_key=str(public_key or ""),
                account_id=str(account_id or ""),
                created_at=_iso(_now(self._clock)),
                work_account_binding=work_account_binding,
            )
            previous = self._devices.get(device.device_id)
            previous_incarnation = self._registration_incarnations.get(device.device_id)
            self._devices[device.device_id] = device
            self._registration_incarnations[device.device_id] = uuid.uuid4().hex
            try:
                self._save()
            except Exception:
                if previous is None:
                    self._devices.pop(device.device_id, None)
                else:
                    self._devices[device.device_id] = previous
                if previous_incarnation is None:
                    self._registration_incarnations.pop(device.device_id, None)
                else:
                    self._registration_incarnations[device.device_id] = previous_incarnation
                raise
            self._assistant_changed(device.device_id)
            return device

    def revoke(self, device_id: str, *, reason: str = "") -> dict[str, Any]:
        """Revoke one device: flip its state and delete every token it holds.

        Immediate by construction — the next :meth:`authorize_frame` (or :meth:`refresh`) reads
        this new state, and no token of the device survives. Revoking an already-revoked device
        is a no-op that reports the fact instead of erroring (repeat clicks are not failures).
        """
        with self._lock:
            device = self._devices.get(str(device_id or ""))
            if device is None:
                return {"ok": False, "error": "未知设备"}
            already = device.state == STATE_REVOKED
            if not already:
                device.state = STATE_REVOKED
                device.revoked_at = _iso(_now(self._clock))
                device.revoked_reason = str(reason or "")
            self._assistant_changed(device.device_id)
            dropped = self._mark_tokens_revoked(device.device_id)
            self._save()
            return {
                "ok": True,
                "already_revoked": already,
                "dropped_tokens": dropped,
                "device": device.to_dict(),
            }

    def _mark_tokens_revoked(self, device_id: str) -> int:
        """Invalidate every token of a device **and keep the hash** so a replay of an old token is
        answered with ``device_revoked`` instead of a generic "invalid token" — the design's A3
        wants the honest reason, and the hash is useless to an attacker.
        """
        touched = 0
        stale = [
            h
            for h, entry in self._tokens.items()
            if entry.get("device_id") == device_id and not entry.get("revoked")
        ]
        for h in stale:
            self._tokens[h]["revoked"] = True
            touched += 1
        return touched

    def _delete_tokens(self, device_id: str) -> int:
        """Remove a device's tokens outright — used for rotation, where the old pair is simply
        superseded (a rotated-away token is invalid, not revoked)."""
        stale = [
            h for h, entry in self._tokens.items() if entry.get("device_id") == device_id
        ]
        for h in stale:
            self._tokens.pop(h, None)
        return len(stale)

    # -- pairing (desktop → device, both sides must act) ---------------------------
    def begin_pairing(self, *, account_id: str = "", ttl: Optional[float] = None) -> dict[str, Any]:
        """Mint a pairing challenge. The returned ``code`` is shown once and never stored."""
        with self._lock:
            self.expire_stale()
            pairing_id = uuid.uuid4().hex
            code = f"{secrets.randbelow(1_000_000):06d}"
            salt = secrets.token_hex(16)
            now = _now(self._clock)
            expires_ts = now + float(self._pairing_ttl if ttl is None else ttl)
            challenge = PairingChallenge(
                pairing_id=pairing_id,
                code_salt=salt,
                code_hash=_hash_code(pairing_id, salt, code),
                account_id=str(account_id or ""),
                created_at=_iso(now),
                expires_at=_iso(expires_ts),
                _expires_ts=expires_ts,
            )
            self._pairings[pairing_id] = challenge
            self._save()
            return {
                "ok": True,
                "pairing_id": pairing_id,
                "code": code,
                "expires_at": challenge.expires_at,
                "expires_in": int(expires_ts - now),
                "account_id": challenge.account_id,
            }

    def submit_pairing(
        self,
        *,
        pairing_id: str,
        code: str,
        device_name: str = "",
        platform: str = "",
        public_key: str = "",
        account_id: str = "",
    ) -> dict[str, Any]:
        """The device side: redeem the code with its identity. **Never returns a credential.**

        This is the step the design calls "只标记 pending，不发 token" — a correct code only
        produces a *request* the desktop must still approve.
        """
        with self._lock:
            self.expire_stale()
            challenge = self._pairings.get(str(pairing_id or ""))
            if challenge is None:
                return {"ok": False, "code": "unknown_pairing", "error": "配对请求不存在或已失效"}
            if challenge.state != PAIRING_PENDING:
                return {
                    "ok": False,
                    "code": f"pairing_{challenge.state}",
                    "error": f"配对请求已是 {challenge.state}，不得复用",
                }
            if challenge.submitted_at:
                return {
                    "ok": False,
                    "code": "already_submitted",
                    "error": "该配对请求已在等待桌面批准",
                }
            if challenge.account_id and str(account_id or "") != challenge.account_id:
                # 复用同一账号身份：设备必须用与桌面同一个人账号来配对（不新开第二套身份）。
                return {
                    "ok": False,
                    "code": "account_mismatch",
                    "error": "设备账号与桌面账号不一致",
                }
            expected = challenge.code_hash
            given = _hash_code(challenge.pairing_id, challenge.code_salt, str(code or ""))
            if not hmac.compare_digest(expected, given):
                challenge.attempts += 1
                if challenge.attempts >= self._max_attempts:
                    challenge.state = PAIRING_DENIED
                    challenge.reason = "配对码错误次数过多"
                    challenge.decided_at = _iso(_now(self._clock))
                self._save()
                return {
                    "ok": False,
                    "code": "bad_code",
                    "error": "配对码不正确",
                    "attempts_left": max(0, self._max_attempts - challenge.attempts),
                }
            challenge.device_name = str(device_name or "未命名设备")
            challenge.platform = str(platform or "")
            challenge.public_key = str(public_key or "")
            challenge.submitted_at = _iso(_now(self._clock))
            self._save()
            return {
                "ok": True,
                "pairing_id": challenge.pairing_id,
                "state": challenge.state,
                "credentials": None,
                "awaiting": "desktop_approval",
            }

    def pending_pairings(self) -> list[dict[str, Any]]:
        """Requests waiting for the owner's decision (the desktop's "device X wants to pair")."""
        self.expire_stale()
        return [
            p.view()
            for p in self._pairings.values()
            if p.state == PAIRING_PENDING and p.submitted_at
        ]

    def note_relay_pairing(
        self,
        *,
        pairing_id: str,
        device_name: str = "",
        platform: str = "",
        public_key: str = "",
        account_id: str = "",
    ) -> dict[str, Any]:
        """Record a pairing request the **relay** holds, from the relay's ``pair_request`` hint.

        This is the desktop end of R2. The relay holds the challenge and the phone redeemed the
        code there, so the desktop never sees a submission of its own — without this record the
        owner would have nothing to decide. `R2`'s control rules are the caller's
        (``SessionManager``): only pairing hints reach this method, they are rate limited, and
        every refusal is audited.

        It grants nothing. No device is registered here, no credential exists, and the record is
        inert until :meth:`decide_pairing` is called by the owner — which, for ``relay`` origin,
        still does not mint a credential (the relay issues it; the desktop only reports the
        approved device identity back).
        """
        with self._lock:
            self.expire_stale()
            pid = str(pairing_id or "")
            if not pid:
                return {
                    "ok": False,
                    "code": "missing_pairing",
                    "error": "配对提示未带 pairing_id（帧形状不合格）",
                }
            existing = self._pairings.get(pid)
            if existing is not None:
                if existing.state != PAIRING_PENDING:
                    return {
                        "ok": False,
                        "code": f"pairing_{existing.state}",
                        "error": f"该配对请求已是 {existing.state}",
                    }
                # A relay retrying the hint is idempotent: refresh the identity fields, keep the
                # request, and say so instead of creating a second one.
                if device_name:
                    existing.device_name = str(device_name)
                if platform:
                    existing.platform = str(platform)
                if public_key:
                    existing.public_key = str(public_key)
                self._save()
                return {"ok": True, "replay": True, "pairing": existing.view()}
            now = _now(self._clock)
            challenge = PairingChallenge(
                pairing_id=pid,
                code_salt="",
                code_hash="",
                account_id=str(account_id or ""),
                created_at=_iso(now),
                expires_at=_iso(now + self._pairing_ttl),
                device_name=str(device_name or ""),
                platform=str(platform or ""),
                public_key=str(public_key or ""),
                submitted_at=_iso(now),
                origin=ORIGIN_RELAY,
                _expires_ts=now + self._pairing_ttl,
            )
            self._pairings[pid] = challenge
            self._save()
            return {"ok": True, "replay": False, "pairing": challenge.view()}

    def get_pairing(self, pairing_id: str) -> Optional[dict[str, Any]]:
        challenge = self._pairings.get(str(pairing_id or ""))
        return challenge.view() if challenge else None

    def decide_pairing(
        self, pairing_id: str, *, approve: bool, reason: str = "", work_account_binding: str = "",
    ) -> dict[str, Any]:
        """The desktop's decision on one pairing request.

        Who then issues the credential depends on :attr:`PairingChallenge.origin`:

        * ``local`` (this desktop minted the challenge): approving registers the device **and**
          mints the credential here — the phase 2 behaviour, unchanged;
        * ``relay`` (the relay holds the challenge, R1): approving registers the device in this
          registry so the desktop has its own roster, returns ``credentials: None``, and leaves
          issuance to the relay. The manager then reports the approved identity back with a
          ``pair_approved`` frame, and the phone claims its credential from the relay.

        Either way, approving is the only thing that creates a device, and the device record is
        created here — a frame can never register one.
        """
        with self._lock:
            self.expire_stale()
            challenge = self._pairings.get(str(pairing_id or ""))
            if challenge is None:
                return {"ok": False, "code": "unknown_pairing", "error": "配对请求不存在或已失效"}
            if challenge.state != PAIRING_PENDING:
                return {
                    "ok": False,
                    "code": f"pairing_{challenge.state}",
                    "error": f"配对请求已是 {challenge.state}",
                }
            if not challenge.submitted_at:
                return {
                    "ok": False,
                    "code": "not_submitted",
                    "error": "设备还没有提交配对码（只有码、没有设备身份不能批准）",
                }
            challenge.decided_at = _iso(_now(self._clock))
            challenge.reason = str(reason or "")
            if not approve:
                challenge.state = PAIRING_DENIED
                self._save()
                return {
                    "ok": True,
                    "state": PAIRING_DENIED,
                    "pairing": challenge.view(),
                    "issuer": challenge.origin,
                    "credentials": None,
                }
            device = self.register(
                device_name=challenge.device_name,
                platform=challenge.platform,
                public_key=challenge.public_key,
                account_id=challenge.account_id,
                work_account_binding=work_account_binding,
            )
            challenge.state = PAIRING_APPROVED
            challenge.device_id = device.device_id
            if challenge.origin == ORIGIN_RELAY:
                # The relay issues the credential; the desktop only learned the identity. Saying
                # so here (rather than minting something the phone can never receive) is the whole
                # point of the single-issuer decision.
                self._save()
                return {
                    "ok": True,
                    "state": PAIRING_APPROVED,
                    "pairing": challenge.view(),
                    "device": device.view(),
                    "issuer": ORIGIN_RELAY,
                    "credentials": None,
                }
            credentials = self._issue(device.device_id)
            self._save()
            return {
                "ok": True,
                "state": PAIRING_APPROVED,
                "pairing": challenge.view(),
                "device": device.view(),
                "issuer": ORIGIN_LOCAL,
                "credentials": credentials,
            }

    def expire_stale(self) -> int:
        """Drop expired challenges (code lifetime is short on purpose). Returns how many."""
        with self._lock:
            now = _now(self._clock)
            stale = [
                pid
                for pid, p in self._pairings.items()
                if p.state == PAIRING_PENDING and p._expires_ts and p._expires_ts <= now
            ]
            for pid in stale:
                challenge = self._pairings.pop(pid, None)
                if challenge is not None:
                    challenge.state = PAIRING_EXPIRED
                    self._pairings[pid] = challenge
            if stale:
                self._save()
            return len(stale)

    # -- device credentials ---------------------------------------------------------
    def _issue(self, device_id: str) -> dict[str, Any]:
        """Mint an access + refresh pair for a device. Caller holds the lock."""
        now = _now(self._clock)
        access = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        self._tokens[_hash_token(access)] = {
            "device_id": device_id,
            "kind": TOKEN_ACCESS,
            "issued_at": now,
            "expires_at": now + self._access_ttl,
        }
        self._tokens[_hash_token(refresh)] = {
            "device_id": device_id,
            "kind": TOKEN_REFRESH,
            "issued_at": now,
            "expires_at": now + self._refresh_ttl,
        }
        return {
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": int(self._access_ttl),
            "token_type": "device",
        }

    def verify_access(self, access_token: str) -> Device:
        """Resolve an access token to its device. Raises :class:`DeviceAuthError` otherwise.

        Two token spaces exist, in this order, and the order is the whole point of R1:

        1. the **relay-issued** credential — a signed token verified against the relay's public
           key installed at connection establishment. This is the deployed mobile path: the relay
           issues, this desktop verifies the source and the signature offline, then asks its own
           registry whether that device exists and is active. A token signed by any *other*
           issuer is refused by name (:data:`CODE_UNTRUSTED_ISSUER`);
        2. the desktop's **own** token table — the local pairing flow. It is checked only after
           the relay path is unavailable, and it is never consulted for a relay-shaped token, so
           a relay credential can never be laundered through the local space.

        When no relay anchor is installed the behaviour is exactly what it was before R1: only
        self-minted tokens resolve, everything else is ``invalid_token``.

        Order matters: a revoked device is reported as ``device_revoked`` even though its tokens
        were already deleted, so the caller can answer with the design's ``device_revoked``
        rejection instead of a generic "bad token".
        """
        token = str(access_token or "")
        entry = self._tokens.get(_hash_token(token))
        if entry is not None and entry.get("kind") == TOKEN_ACCESS:
            return self._verify_local_access(entry)
        if entry is None and self._relay_trust:
            return self._verify_relay_access(token)
        raise DeviceAuthError("invalid_token", "设备令牌无效")

    def _verify_local_access(self, entry: dict[str, Any]) -> Device:
        """The self-minted path: a hash is in the table, so the desktop itself issued it."""
        if entry.get("revoked"):
            raise DeviceAuthError("device_revoked", "设备已被撤销")
        device = self._devices.get(str(entry.get("device_id") or ""))
        if device is None:
            raise DeviceAuthError("unknown_device", "设备不在本机注册表中")
        if device.state != STATE_ACTIVE:
            raise DeviceAuthError("device_revoked", "设备已被撤销")
        if float(entry.get("expires_at") or 0) <= _now(self._clock):
            raise DeviceAuthError("token_expired", "设备令牌已过期，请刷新")
        return device

    def _verify_relay_access(self, access_token: str) -> Device:
        """The relay-issued path: verify one of the issuer's **keys**, then this registry's facts.

        The signature answers "a key of the relay I trust signed this, inside that key's published
        window, and the credential has not expired". It does not answer "this desktop approved
        that device" — that stays a registry question, which is what keeps a compromised relay
        from inventing a device the owner never approved. The registry is re-read here, per frame,
        exactly like the local path (no connection-lifetime cache).

        A token signed by a key whose rotation window has closed is refused by name
        (``untrusted_device_token``, "已退役") and deliberately **not** as ``token_expired``: that
        word belongs to the credential's own expiry, and conflating the two would leave the owner
        unable to tell "your phone must refresh" from "this relay's old key is out of time".
        """
        try:
            parsed = relay_tokens.verify_device_token_with_anchor_set(
                access_token, self.relay_trust_keys(), now=_now(self._clock)
            )
        except relay_tokens.TokenRefused as exc:
            code = "token_expired" if exc.code == "token_expired" else CODE_UNTRUSTED_ISSUER
            raise DeviceAuthError(code, exc.reason) from exc
        with self._lock:
            device = self._devices.get(str(parsed.get("device_id") or ""))
            if device is None:
                raise DeviceAuthError("unknown_device", "设备不在本机注册表中（本机没有批准过它）")
            if device.state != STATE_ACTIVE:
                raise DeviceAuthError("device_revoked", "设备已被撤销")
            generation = int(parsed.get("generation") or 0)
            seen = int(self._relay_generations.get(device.device_id, 0) or 0)
            if generation < seen:
                raise DeviceAuthError(
                    CODE_UNTRUSTED_ISSUER,
                    f"设备令牌的代号 {generation} 落后于本机已见版本 {seen}（已轮换或撤销）",
                )
            if generation > seen:
                self._relay_generations[device.device_id] = generation
                self._save()
            return device

    def refresh(self, refresh_token: str) -> dict[str, Any]:
        """Rotate a device's credentials. Refused outright once the device is revoked."""
        with self._lock:
            entry = self._tokens.get(_hash_token(refresh_token or ""))
            if entry is None or entry.get("kind") != TOKEN_REFRESH:
                return {"ok": False, "code": "invalid_token", "error": "刷新令牌无效"}
            if entry.get("revoked"):
                return {"ok": False, "code": "device_revoked", "error": "设备已被撤销"}
            device = self._devices.get(str(entry.get("device_id") or ""))
            if device is None:
                return {"ok": False, "code": "unknown_device", "error": "设备不在本机注册表中"}
            if device.state != STATE_ACTIVE:
                # 撤销后 refresh 必须失败——不能只等 access token 自然过期（设计 §3.6 第 3 条）。
                self._mark_tokens_revoked(device.device_id)
                self._save()
                return {"ok": False, "code": "device_revoked", "error": "设备已被撤销"}
            if float(entry.get("expires_at") or 0) <= _now(self._clock):
                self._tokens.pop(_hash_token(refresh_token), None)
                self._save()
                return {"ok": False, "code": "token_expired", "error": "刷新令牌已过期"}
            self._delete_tokens(device.device_id)  # rotate: the old pair is superseded
            credentials = self._issue(device.device_id)
            self._save()
            return {"ok": True, **credentials}

    # -- frame admission -----------------------------------------------------------
    def authorize_frame(self, frame: dict[str, Any]) -> Device:
        """Admit (or refuse) one inbound mobile frame. Re-reads the registry every call.

        The check is intentionally three-part and none of it is cached: the frame must carry a
        ``device_id``, that id must be **active in this registry right now**, and the presented
        token must belong to that same device. A stale "already paired" cache inside a connection
        is exactly how a revocation would silently stop working (design §3.6).

        A frame that is not a JSON object is refused here, first: it has no ``device_id`` to
        authorize, and it must not reach the frame-shape checks as a ``str``/``int``/``list``
        (that is how a malformed payload would become an exception in a socket read loop instead
        of a recorded refusal).
        """
        if not isinstance(frame, dict):
            raise DeviceAuthError("malformed_frame", "帧不是对象（JSON object）")
        device_id = str((frame or {}).get("device_id") or "")
        if not device_id:
            raise DeviceAuthError("missing_device", "帧未带 device_id")
        token = str((frame or {}).get("device_token") or (frame or {}).get("token") or "")
        if not token:
            raise DeviceAuthError("invalid_token", "帧未带设备令牌")
        device = self.verify_access(token)
        if device.device_id != device_id:
            raise DeviceAuthError("invalid_token", "设备令牌与 device_id 不一致")
        return device

    def snapshot(self) -> dict[str, Any]:
        """Read-only view for the desktop's device surface / API."""
        return {
            "devices": [d.view() for d in self.list()],
            "pending_pairings": self.pending_pairings(),
            "relay_trust": self.relay_trust(),
        }
