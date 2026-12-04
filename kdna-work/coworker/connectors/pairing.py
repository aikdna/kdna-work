"""OpenClaw-style 8-character channel pairing codes (XXXX-XXXX, 15-min TTL).

Default inbound DM security policy is ``dm_policy="pairing"``: when an unknown sender
contacts a connected IM bot (Feishu / Telegram / Slack) whose allow-list does not include
them, the bot NEVER silently auto-trusts them. Instead:

1. Their message is parked in :class:`~coworker.connectors.parked.ParkedStore`;
2. A short-lived 8-character unambiguous code (``XXXX-XXXX``, excluding ``0/O/1/I``) is
   generated and persisted here;
3. The bot replies ONCE with a concise pairing notice containing the code and instructing
   the owner to approve it in KDNA Work Desktop (``设置 → 渠道``);
4. When the owner approves the code, the sender is added to ``allowed_users`` and the
   parked message is optionally delivered immediately.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time
from typing import Any, Optional
import uuid

#: Unambiguous 32-character uppercase alphabet (strictly excludes 0, O, 1, I).
PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
DEFAULT_TTL_SECONDS = 15 * 60  # 15 minutes
_MAX_PENDING = 64
_PREVIEW_MAX_CHARS = 160


def generate_pairing_code() -> str:
    """Generate a cryptographically random 8-char code formatted as ``XXXX-XXXX``."""
    raw = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_pairing_code(raw: Optional[str]) -> str:
    """Normalize user/API input (case-insensitive, hyphen/whitespace-tolerant) → ``XXXX-XXXX``."""
    cleaned = "".join(ch for ch in str(raw or "").upper() if ch.isalnum())
    if len(cleaned) != 8:
        return ""
    if any(ch not in PAIRING_ALPHABET for ch in cleaned):
        return ""
    return f"{cleaned[:4]}-{cleaned[4:]}"


def _iso_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds")


def format_pairing_notice(code: str, *, channel_title: str = "") -> str:
    """Concise one-time reply sent to an unknown DM sender with their 8-char pairing code."""
    header = f"🔐 配对验证 / Pairing Required ({channel_title})" if channel_title else "🔐 配对验证 / Pairing Required"
    return (
        f"{header}\n\n"
        f"配对码 / Code: {code}\n"
        "请在 KDNA Work 桌面端「设置 → 渠道」中核对并批准此配对码（15 分钟内有效）。\n"
        "Approve this code in KDNA Work Desktop (Settings → Channels) within 15 minutes."
    )


@dataclass
class PairingRequest:
    id: str
    code: str
    channel: str
    sender_id: str
    sender_name: str
    chat_id: str
    chat_type: str = "dm"
    thread_id: Optional[str] = None
    team_id: Optional[str] = None
    target: str = ""
    preview: str = ""
    parked_id: Optional[str] = None
    created_at: str = ""
    expires_at: str = ""
    created_epoch: float = 0.0
    expires_epoch: float = 0.0
    notified: bool = False

    def is_expired(self, now: Optional[float] = None) -> bool:
        ts = time.time() if now is None else now
        return ts >= float(self.expires_epoch or 0.0)

    def to_public_dict(self) -> dict[str, Any]:
        """Exact JSON shape shared with the desktop Channels UI contract."""
        return {
            "id": self.id,
            "code": self.code,
            "channel": self.channel,
            "sender_id": self.sender_id,
            "sender_name": self.sender_name or self.sender_id,
            "preview": self.preview,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


class PairingStore:
    """Thread-safe, atomically persisted store for pending 8-char channel pairing codes."""

    def __init__(
        self,
        path: Optional[str | Path] = None,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_pending: int = _MAX_PENDING,
    ) -> None:
        self.path = Path(path) if path else None
        self._ttl = max(1.0, float(ttl_seconds))
        self._max_pending = max(1, int(max_pending))
        self._lock = threading.Lock()
        self._items: list[PairingRequest] = []
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            loaded: list[PairingRequest] = []
            for raw in data.get("items", []):
                if isinstance(raw, dict):
                    loaded.append(PairingRequest(**raw))
            self._items = loaded
            self._prune_locked(time.time())
        except (OSError, ValueError, TypeError):
            self._items = []

    def _save_locked(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(
                {"items": [asdict(i) for i in self._items]},
                ensure_ascii=False,
                indent=2,
            )
            fd, tmp_name = tempfile.mkstemp(
                prefix=".channel_pairings_", suffix=".tmp", dir=str(self.path.parent)
            )
            try:
                os.chmod(tmp_name, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                os.replace(tmp_name, self.path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except OSError:
            pass

    def _prune_locked(self, now: float) -> bool:
        before = len(self._items)
        self._items = [item for item in self._items if not item.is_expired(now)]
        return len(self._items) != before

    def _unique_code_locked(self) -> str:
        existing = {item.code for item in self._items}
        for _ in range(64):
            code = generate_pairing_code()
            if code not in existing:
                return code
        return generate_pairing_code()

    def create_or_reuse(
        self,
        *,
        channel: str,
        sender_id: str,
        sender_name: Optional[str] = None,
        chat_id: str,
        chat_type: str = "dm",
        thread_id: Optional[str] = None,
        team_id: Optional[str] = None,
        target: str = "",
        preview: str = "",
        parked_id: Optional[str] = None,
        now: Optional[float] = None,
    ) -> tuple[PairingRequest, bool]:
        """Create a new pairing request or reuse an unexpired one for the same sender.

        Returns ``(request, is_new)``. ``is_new`` is True only when a fresh code was created
        (callers use this to reply with the pairing notice ONCE instead of spamming).
        """
        ts = time.time() if now is None else float(now)
        chan = str(channel or "").strip().lower()
        sid = str(sender_id or "").strip()
        sname = str(sender_name or "").strip() or sid
        clean_preview = " ".join(str(preview or "").split())[:_PREVIEW_MAX_CHARS]
        with self._lock:
            self._prune_locked(ts)
            for item in self._items:
                if (
                    item.channel == chan
                    and item.sender_id == sid
                    and (item.team_id or None) == (team_id or None)
                ):
                    if clean_preview:
                        item.preview = clean_preview
                    if parked_id:
                        item.parked_id = parked_id
                    if sname and sname != sid:
                        item.sender_name = sname
                    self._save_locked()
                    return item, False

            expires = ts + self._ttl
            req = PairingRequest(
                id=uuid.uuid4().hex[:12],
                code=self._unique_code_locked(),
                channel=chan,
                sender_id=sid,
                sender_name=sname,
                chat_id=str(chat_id or ""),
                chat_type=str(chat_type or "dm"),
                thread_id=thread_id,
                team_id=team_id,
                target=str(target or ""),
                preview=clean_preview,
                parked_id=parked_id,
                created_at=_iso_utc(ts),
                expires_at=_iso_utc(expires),
                created_epoch=ts,
                expires_epoch=expires,
                notified=False,
            )
            self._items.append(req)
            if len(self._items) > self._max_pending:
                self._items = self._items[-self._max_pending :]
            self._save_locked()
            return req, True

    def mark_notified(self, request_id: str) -> None:
        with self._lock:
            for item in self._items:
                if item.id == request_id:
                    item.notified = True
                    self._save_locked()
                    return

    def list_pending(
        self, channel: Optional[str] = None, *, now: Optional[float] = None
    ) -> list[dict[str, Any]]:
        ts = time.time() if now is None else float(now)
        chan = str(channel or "").strip().lower() if channel is not None else None
        with self._lock:
            if self._prune_locked(ts):
                self._save_locked()
            return [
                item.to_public_dict()
                for item in reversed(self._items)
                if chan is None or item.channel == chan
            ]

    def find(
        self,
        channel: str,
        *,
        code: Optional[str] = None,
        request_id: Optional[str] = None,
        now: Optional[float] = None,
    ) -> Optional[PairingRequest]:
        ts = time.time() if now is None else float(now)
        chan = str(channel or "").strip().lower()
        norm_code = normalize_pairing_code(code) if code else ""
        rid = str(request_id or "").strip()
        if not norm_code and not rid:
            return None
        with self._lock:
            if self._prune_locked(ts):
                self._save_locked()
            for item in self._items:
                if item.channel != chan:
                    continue
                if rid and item.id == rid:
                    return item
                if norm_code and item.code == norm_code:
                    return item
        return None

    def pop(
        self,
        channel: str,
        *,
        code: Optional[str] = None,
        request_id: Optional[str] = None,
        now: Optional[float] = None,
    ) -> Optional[PairingRequest]:
        ts = time.time() if now is None else float(now)
        chan = str(channel or "").strip().lower()
        norm_code = normalize_pairing_code(code) if code else ""
        rid = str(request_id or "").strip()
        if not norm_code and not rid:
            return None
        with self._lock:
            changed = self._prune_locked(ts)
            for idx, item in enumerate(self._items):
                if item.channel != chan:
                    continue
                if (rid and item.id == rid) or (norm_code and item.code == norm_code):
                    found = self._items.pop(idx)
                    self._save_locked()
                    return found
            if changed:
                self._save_locked()
        return None

    def clear_channel(self, channel: str) -> int:
        chan = str(channel or "").strip().lower()
        with self._lock:
            before = len(self._items)
            self._items = [i for i in self._items if i.channel != chan]
            removed = before - len(self._items)
            if removed:
                self._save_locked()
            return removed


__all__ = [
    "DEFAULT_TTL_SECONDS",
    "PAIRING_ALPHABET",
    "PairingRequest",
    "PairingStore",
    "format_pairing_notice",
    "generate_pairing_code",
    "normalize_pairing_code",
]
