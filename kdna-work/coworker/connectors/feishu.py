"""Feishu / Lark two-way messaging connector over official Long Connection (WebSocket).

No public webhook or third-party SDK is required:
- Token auth + WS endpoint discovery use ``httpx`` (already a core dependency);
- Long-connection transport uses ``websockets`` (already a core dependency) with a
  tiny pure-stdlib ``pbbp2.Frame`` protobuf codec (and JSON fallback for test doubles);
- Supports both Feishu (``open.feishu.cn``) and Lark (``open.larksuite.com``) domains;
- Inbound events map through the pure function :func:`feishu_event_to_event` and enter
  :class:`coworker.connectors.gateway.Gateway`, inheriting ``ParkedStore`` and the
  closed-by-default allowlist semantics automatically;
- Secrets (``app_secret`` and ``tenant_access_token``) are scrubbed before any log line,
  exception message, or user-facing error leaves this module.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

from .base import (
    BasePlatformAdapter,
    InteractionEvent,
    MessageEvent,
    SendResult,
    SessionSource,
)

logger = logging.getLogger("coworker.connectors.feishu")

FEISHU_API_BASES: dict[str, str] = {
    "feishu": "https://open.feishu.cn",
    "lark": "https://open.larksuite.com",
}

_FEISHU_TOKEN_RE = re.compile(r"\b[tu]-[A-Za-z0-9._\-]{12,}")
_FEISHU_SECRET_KV_RE = re.compile(
    r'(?i)((?:app_secret|AppSecret|tenant_access_token|access_token|ticket)["\']?\s*[:=]\s*["\']?)([^"\'\s,&}#]+)'
)
_FEISHU_BEARER_RE = re.compile(
    r"(?i)(\b(?:Authorization\s*[:=]\s*)?Bearer\s+)([^\s\"',;&}]+)"
)
_FEISHU_URL_SECRET_QUERY_RE = re.compile(
    r"(?i)([?&](?:ticket|token|access_token|tenant_access_token|app_secret)=)([^&#\s\"']+)"
)

_TOKEN_CACHE_LOCK = threading.Lock()
#: (base_url, app_id, secret_digest) -> (tenant_access_token, expires_at_monotonic)
_TOKEN_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}

_EVENT_DEDUP_CAP = 512
_FRAME_METHOD_CONTROL = 0
_FRAME_METHOD_DATA = 1

#: Hard DoS ceilings for Feishu WebSocket protobuf framing and fragment reassembly.
MAX_FRAME_BYTES = 4 * 1024 * 1024
MAX_HEADERS = 64
MAX_FRAGMENT_COUNT = 32
MAX_FRAGMENT_BUCKETS = 256
MAX_REASSEMBLED_BYTES = 4 * 1024 * 1024
FRAGMENT_TTL_SECONDS = 30.0


def feishu_api_base(domain: str = "feishu") -> str:
    """Resolve the Feishu/Lark Open Platform origin (honoring ``FEISHU_API_URL`` for tests)."""
    override = (os.environ.get("FEISHU_API_URL") or "").strip().rstrip("/")
    if override:
        return override
    key = (domain or "feishu").strip().lower().rstrip("/")
    if key in ("lark", "larksuite", "open.larksuite.com", "https://open.larksuite.com"):
        return FEISHU_API_BASES["lark"]
    return FEISHU_API_BASES["feishu"]


def scrub_feishu_secrets(
    text: str, *, app_secret: str = "", token: str = ""
) -> str:
    """Ensure neither ``app_secret``, ``tenant_access_token``, Bearer headers, nor WS tickets leak."""
    out = str(text or "")
    for secret in (app_secret, token):
        val = str(secret or "")
        if len(val) >= 3 and val in out:
            out = out.replace(val, "…")
    out = _FEISHU_BEARER_RE.sub(r"\1…", out)
    out = _FEISHU_URL_SECRET_QUERY_RE.sub(r"\1…", out)
    out = _FEISHU_SECRET_KV_RE.sub(r"\1…", out)
    out = _FEISHU_TOKEN_RE.sub("…", out)
    return out


def clear_token_cache() -> None:
    """Clear the in-memory tenant_access_token cache (for tests)."""
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE.clear()


class FeishuAuthError(RuntimeError):
    """Raised when obtaining a Feishu/Lark tenant_access_token fails."""

    def __init__(
        self,
        message: str,
        *,
        status: Optional[int] = None,
        code: str = "",
        kind: str = "",
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.kind = kind


def fetch_tenant_access_token(
    app_id: str,
    app_secret: str,
    *,
    domain: str = "feishu",
    timeout: float = 15.0,
    use_cache: bool = True,
) -> tuple[str, int]:
    """Obtain an internal ``tenant_access_token`` via ``/open-apis/auth/v3/tenant_access_token/internal``."""
    import httpx

    base = feishu_api_base(domain)
    secret_digest = hashlib.sha256(app_secret.encode("utf-8")).hexdigest()[:16]
    cache_key = (base, app_id, secret_digest)
    now = time.monotonic()
    if use_cache:
        with _TOKEN_CACHE_LOCK:
            cached = _TOKEN_CACHE.get(cache_key)
            if cached and cached[1] > now + 60.0:
                return cached[0], max(1, int(cached[1] - now))

    resp = None
    try:
        resp = httpx.post(
            f"{base}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
            timeout=timeout,
        )
        data = resp.json()
    except Exception as exc:
        kind = "not_json" if isinstance(exc, ValueError) else "transport"
        raise FeishuAuthError(
            scrub_feishu_secrets(f"{type(exc).__name__}: {exc}", app_secret=app_secret),
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind=kind,
        ) from None

    if not isinstance(data, dict):
        raise FeishuAuthError(
            "unexpected non-object response from Feishu auth endpoint",
            status=getattr(resp, "status_code", None),
            kind="not_json",
        )
    code = data.get("code")
    token = str(data.get("tenant_access_token") or "")
    if code == 0 and token:
        expire = int(data.get("expire") or 7200)
        if use_cache:
            with _TOKEN_CACHE_LOCK:
                _TOKEN_CACHE[cache_key] = (token, now + max(60, expire - 60))
        return token, expire

    msg = scrub_feishu_secrets(
        str(data.get("msg") or data.get("message") or f"HTTP {getattr(resp, 'status_code', '?')}"),
        app_secret=app_secret,
        token=token,
    )
    raise FeishuAuthError(
        msg,
        status=getattr(resp, "status_code", None),
        code=str(code) if code is not None else "",
    )


def fetch_bot_info(
    tenant_access_token: str,
    *,
    domain: str = "feishu",
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Call ``GET /open-apis/bot/v3/info`` to fetch the bot's public identity and ``open_id``."""
    import httpx

    base = feishu_api_base(domain)
    resp = None
    try:
        resp = httpx.get(
            f"{base}/open-apis/bot/v3/info",
            headers={"Authorization": f"Bearer {tenant_access_token}"},
            timeout=timeout,
        )
        data = resp.json()
    except Exception as exc:
        kind = "not_json" if isinstance(exc, ValueError) else "transport"
        raise FeishuAuthError(
            scrub_feishu_secrets(
                f"{type(exc).__name__}: {exc}", token=tenant_access_token
            ),
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind=kind,
        ) from None

    if not isinstance(data, dict):
        raise FeishuAuthError(
            "unexpected non-object response from Feishu bot/v3/info",
            status=getattr(resp, "status_code", None),
            kind="not_json",
        )
    if data.get("code") != 0:
        msg = scrub_feishu_secrets(
            str(data.get("msg") or f"HTTP {getattr(resp, 'status_code', '?')}"),
            token=tenant_access_token,
        )
        raise FeishuAuthError(
            msg,
            status=getattr(resp, "status_code", None),
            code=str(data.get("code") or ""),
        )
    bot = data.get("bot")
    return dict(bot) if isinstance(bot, dict) else {}


def fetch_ws_endpoint(
    app_id: str,
    app_secret: str,
    *,
    domain: str = "feishu",
    timeout: float = 15.0,
) -> tuple[str, dict[str, Any]]:
    """Request a Long Connection WebSocket URL from ``POST /callback/ws/endpoint``."""
    import httpx

    base = feishu_api_base(domain)
    resp = None
    try:
        resp = httpx.post(
            f"{base}/callback/ws/endpoint",
            headers={"locale": "zh"},
            json={"AppID": app_id, "AppSecret": app_secret},
            timeout=timeout,
        )
        data = resp.json()
    except Exception as exc:
        kind = "not_json" if isinstance(exc, ValueError) else "transport"
        raise FeishuAuthError(
            scrub_feishu_secrets(f"{type(exc).__name__}: {exc}", app_secret=app_secret),
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind=kind,
        ) from None

    if not isinstance(data, dict):
        raise FeishuAuthError(
            "unexpected non-object response from Feishu ws endpoint",
            status=getattr(resp, "status_code", None),
            kind="not_json",
        )
    if data.get("code") != 0:
        msg = scrub_feishu_secrets(
            str(data.get("msg") or f"HTTP {getattr(resp, 'status_code', '?')}"),
            app_secret=app_secret,
        )
        raise FeishuAuthError(
            msg,
            status=getattr(resp, "status_code", None),
            code=str(data.get("code") or ""),
        )
    inner = data.get("data") or {}
    ws_url = str(inner.get("URL") or inner.get("url") or "").strip()
    if not ws_url:
        raise FeishuAuthError(
            "Feishu ws endpoint returned no URL",
            status=getattr(resp, "status_code", None),
        )
    client_cfg = inner.get("ClientConfig") or inner.get("client_config") or {}
    return ws_url, dict(client_cfg) if isinstance(client_cfg, dict) else {}


# -- Pure-stdlib Feishu pbbp2.Frame protobuf codec -----------------------------
@dataclass
class FeishuWsFrame:
    """Minimal representation of Feishu Long Connection ``pbbp2.Frame``."""

    seq_id: int = 0
    log_id: int = 0
    service: int = 0
    method: int = 0
    headers: list[tuple[str, str]] = field(default_factory=list)
    payload_encoding: str = ""
    payload_type: str = ""
    payload: bytes = b""
    log_id_new: str = ""

    def header_map(self) -> dict[str, str]:
        return {k: v for k, v in self.headers}


def _encode_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    n = len(buf)
    while pos < n:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError("varint overflow in Feishu frame")
    raise ValueError("truncated varint in Feishu frame")


def _encode_len_delim(field_num: int, raw: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(raw)) + raw


def encode_ws_frame(frame: FeishuWsFrame) -> bytes:
    """Encode a :class:`FeishuWsFrame` to ``pbbp2.Frame`` protobuf bytes."""
    out = bytearray()
    if frame.seq_id:
        out += _encode_varint((1 << 3) | 0) + _encode_varint(frame.seq_id)
    if frame.log_id:
        out += _encode_varint((2 << 3) | 0) + _encode_varint(frame.log_id)
    if frame.service:
        out += _encode_varint((3 << 3) | 0) + _encode_varint(frame.service)
    if frame.method:
        out += _encode_varint((4 << 3) | 0) + _encode_varint(frame.method)
    for k, v in frame.headers:
        hb = bytearray()
        if k:
            hb += _encode_len_delim(1, k.encode("utf-8"))
        if v:
            hb += _encode_len_delim(2, v.encode("utf-8"))
        out += _encode_len_delim(5, bytes(hb))
    if frame.payload_encoding:
        out += _encode_len_delim(6, frame.payload_encoding.encode("utf-8"))
    if frame.payload_type:
        out += _encode_len_delim(7, frame.payload_type.encode("utf-8"))
    if frame.payload:
        out += _encode_len_delim(8, frame.payload)
    if frame.log_id_new:
        out += _encode_len_delim(9, frame.log_id_new.encode("utf-8"))
    return bytes(out)


def _decode_header(raw: bytes) -> tuple[str, str]:
    pos = 0
    end = len(raw)
    key = ""
    val = ""
    while pos < end:
        tag, pos = _decode_varint(raw, pos)
        fnum, wtype = tag >> 3, tag & 0x07
        if wtype == 2:
            ln, pos = _decode_varint(raw, pos)
            if ln < 0 or pos + ln > end:
                raise ValueError("truncated length-delimited field in Feishu header")
            chunk = raw[pos : pos + ln]
            pos += ln
            if fnum == 1:
                key = chunk.decode("utf-8", errors="replace")
            elif fnum == 2:
                val = chunk.decode("utf-8", errors="replace")
        elif wtype == 0:
            _, pos = _decode_varint(raw, pos)
        elif wtype == 1:
            if pos + 8 > end:
                raise ValueError("truncated 64-bit field in Feishu header")
            pos += 8
        elif wtype == 5:
            if pos + 4 > end:
                raise ValueError("truncated 32-bit field in Feishu header")
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wtype}")
    return key, val


def decode_ws_frame(data: bytes) -> FeishuWsFrame:
    """Decode ``pbbp2.Frame`` protobuf bytes into a :class:`FeishuWsFrame`."""
    if len(data) > MAX_FRAME_BYTES:
        raise ValueError(
            f"Feishu frame size {len(data)} exceeds MAX_FRAME_BYTES ({MAX_FRAME_BYTES})"
        )
    frame = FeishuWsFrame()
    pos = 0
    end = len(data)
    while pos < end:
        tag, pos = _decode_varint(data, pos)
        fnum, wtype = tag >> 3, tag & 0x07
        if wtype == 0:
            val, pos = _decode_varint(data, pos)
            if fnum == 1:
                frame.seq_id = val
            elif fnum == 2:
                frame.log_id = val
            elif fnum == 3:
                frame.service = val if val < (1 << 31) else val - (1 << 32)
            elif fnum == 4:
                frame.method = val if val < (1 << 31) else val - (1 << 32)
        elif wtype == 2:
            ln, pos = _decode_varint(data, pos)
            if ln < 0 or pos + ln > end:
                raise ValueError("truncated length-delimited field in Feishu frame")
            chunk = data[pos : pos + ln]
            pos += ln
            if fnum == 5:
                if len(frame.headers) >= MAX_HEADERS:
                    raise ValueError(
                        f"Feishu frame header count exceeds MAX_HEADERS ({MAX_HEADERS})"
                    )
                frame.headers.append(_decode_header(chunk))
            elif fnum == 6:
                frame.payload_encoding = chunk.decode("utf-8", errors="replace")
            elif fnum == 7:
                frame.payload_type = chunk.decode("utf-8", errors="replace")
            elif fnum == 8:
                frame.payload = chunk
            elif fnum == 9:
                frame.log_id_new = chunk.decode("utf-8", errors="replace")
        elif wtype == 1:
            if pos + 8 > end:
                raise ValueError("truncated 64-bit field in Feishu frame")
            pos += 8
        elif wtype == 5:
            if pos + 4 > end:
                raise ValueError("truncated 32-bit field in Feishu frame")
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wtype}")
    return frame


# -- Pure inbound event mapper -------------------------------------------------
def _extract_post_text(parsed: dict[str, Any]) -> str:
    """Extract plain text from a Feishu rich-text ``post`` message payload."""
    body = parsed
    if "content" not in body:
        # Localized wrapper: {"zh_cn": {"title": ..., "content": [...]}}
        for val in body.values():
            if isinstance(val, dict) and "content" in val:
                body = val
                break
    lines: list[str] = []
    title = str(body.get("title") or "").strip()
    if title:
        lines.append(title)
    for para in body.get("content") or []:
        if not isinstance(para, list):
            continue
        parts: list[str] = []
        for elem in para:
            if not isinstance(elem, dict):
                continue
            tag = str(elem.get("tag") or "")
            if tag in ("text", "a"):
                parts.append(str(elem.get("text") or ""))
            elif tag == "at":
                name = str(elem.get("user_name") or elem.get("user_id") or "")
                if name:
                    parts.append(f"@{name}")
        line = "".join(parts).strip()
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _parse_message_text(msg_type: str, raw_content: Any) -> str:
    if isinstance(raw_content, dict):
        parsed: Any = raw_content
    else:
        raw_str = str(raw_content or "").strip()
        if not raw_str:
            return ""
        try:
            parsed = json.loads(raw_str)
        except ValueError:
            return raw_str if msg_type == "text" else ""
    if not isinstance(parsed, dict):
        return ""
    if msg_type == "text":
        return str(parsed.get("text") or "")
    if msg_type == "post":
        return _extract_post_text(parsed)
    return ""


def feishu_event_to_event(
    payload: dict[str, Any], bot_open_id: Optional[str] = None
) -> Optional[MessageEvent]:
    """Pure mapper: Feishu ``im.message.receive_v1`` payload → :class:`MessageEvent`.

    * Accepts either the full v2.0 envelope (``{"header": ..., "event": ...}``) or the
      inner ``event`` object directly;
    * Drops non-message event types and bot self-echoes (``sender_type == "app"|"bot"``
      or ``open_id == bot_open_id``);
    * Maps ``chat_type`` ``"p2p"`` → ``"dm"`` and ``"group"`` → ``"group"``;
    * Extracts ``open_id`` → ``source.user_id``, ``chat_id`` → ``source.chat_id``,
      ``thread_id`` / ``root_id`` → ``source.thread_id``, and ``mentions_me`` from
      ``message.mentions``.
    """
    if not isinstance(payload, dict):
        return None
    header = payload.get("header")
    if isinstance(header, dict):
        event_type = str(header.get("event_type") or "")
        if event_type and event_type != "im.message.receive_v1":
            return None
        event = payload.get("event")
    else:
        event = payload
    if not isinstance(event, dict):
        return None

    sender = event.get("sender") or {}
    if not isinstance(sender, dict):
        sender = {}
    sender_type = str(sender.get("sender_type") or "").strip().lower()
    # Reply-loop guard: never process messages sent by bots/apps.
    if sender_type in ("app", "bot"):
        return None
    sender_id = sender.get("sender_id") or {}
    if not isinstance(sender_id, dict):
        sender_id = {}
    open_id = str(
        sender_id.get("open_id")
        or sender_id.get("user_id")
        or sender_id.get("union_id")
        or ""
    ).strip()
    if bot_open_id and open_id and open_id == bot_open_id:
        return None

    message = event.get("message") or {}
    if not isinstance(message, dict):
        return None
    chat_id = str(message.get("chat_id") or "").strip()
    if not chat_id:
        return None

    msg_type = str(message.get("message_type") or "text").strip().lower()
    raw_text = _parse_message_text(msg_type, message.get("content"))
    if not raw_text.strip():
        return None

    mentions = message.get("mentions") or []
    mentions_me = False
    clean_text = raw_text
    if isinstance(mentions, list):
        for m in mentions:
            if not isinstance(m, dict):
                continue
            mid = m.get("id")
            m_open_id = (
                str(mid.get("open_id") or "").strip()
                if isinstance(mid, dict)
                else str(mid or "").strip()
            )
            if bot_open_id and m_open_id and m_open_id == bot_open_id:
                mentions_me = True
            key = str(m.get("key") or "").strip()
            name = str(m.get("name") or "").strip()
            if key and name and key in clean_text:
                clean_text = clean_text.replace(key, f"@{name}")
    clean_text = clean_text.strip()
    if not clean_text:
        return None

    raw_chat_type = str(message.get("chat_type") or "").strip().lower()
    if raw_chat_type in ("p2p", "dm", "private"):
        chat_type = "dm"
    else:
        chat_type = "group"

    thread_id = (
        str(message.get("thread_id") or message.get("root_id") or "").strip() or None
    )
    parent_id = str(message.get("parent_id") or "").strip() or None
    message_id = str(message.get("message_id") or "").strip() or None

    source = SessionSource(
        platform="feishu",
        chat_id=chat_id,
        user_id=open_id or None,
        user_name=None,
        chat_type=chat_type,
        thread_id=thread_id,
    )
    return MessageEvent(
        text=clean_text,
        source=source,
        message_id=message_id,
        reply_to_message_id=parent_id,
        mentions_me=mentions_me,
    )


# -- Long-connection WebSocket adapter -----------------------------------------
class FeishuAdapter(BasePlatformAdapter):
    """Feishu / Lark inbound + outbound adapter over official Long Connection WebSocket."""

    platform = "feishu"

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        *,
        domain: str = "feishu",
        reconnect_interval: float = 5.0,
        ping_interval: float = 120.0,
    ) -> None:
        super().__init__()
        self.app_id = str(app_id or "").strip()
        self._app_secret = str(app_secret or "").strip()
        self.domain = (domain or "feishu").strip().lower() or "feishu"
        self._reconnect_interval = max(0.2, float(reconnect_interval))
        self._ping_interval = max(1.0, float(ping_interval))
        self._bot_open_id: Optional[str] = None
        self._bot_name: Optional[str] = None
        self._service_id: int = 0
        self._ws: Any = None
        self._listen_task: Optional[asyncio.Task] = None
        self._ping_task: Optional[asyncio.Task] = None
        self._closing = False
        self._reconnects: int = 0
        self._wake_event = asyncio.Event()
        self._force_immediate_reconnect = False
        self._seen_events: "OrderedDict[str, float]" = OrderedDict()
        self._recent_dm_chats: "OrderedDict[str, float]" = OrderedDict()
        # msg_key -> (updated_monotonic, expected_total, parts_by_seq, cumulative_bytes)
        self._fragments: "OrderedDict[str, tuple[float, int, dict[int, bytes], int]]" = OrderedDict()

    def _cred_bundle(self) -> str:
        return json.dumps(
            {
                "app_id": self.app_id,
                "app_secret": self._app_secret,
                "domain": self.domain,
            }
        )

    def _safe_error(self, exc: Exception) -> str:
        return scrub_feishu_secrets(
            f"{type(exc).__name__}: {exc}", app_secret=self._app_secret
        )

    def _mark_seen(self, key: str) -> bool:
        """Return True if ``key`` is new, False if duplicate."""
        if not key:
            return True
        if key in self._seen_events:
            return False
        self._seen_events[key] = time.monotonic()
        while len(self._seen_events) > _EVENT_DEDUP_CAP:
            self._seen_events.popitem(last=False)
        return True

    def _evict_fragments(self, now: Optional[float] = None) -> None:
        """Evict expired fragment buckets (TTL) and enforce MAX_FRAGMENT_BUCKETS cap."""
        ts = time.monotonic() if now is None else now
        expired = [
            key
            for key, (updated_at, _total, _parts, _size) in self._fragments.items()
            if (ts - updated_at) > FRAGMENT_TTL_SECONDS
        ]
        for key in expired:
            self._fragments.pop(key, None)
        while len(self._fragments) > MAX_FRAGMENT_BUCKETS:
            self._fragments.popitem(last=False)

    async def connect(self) -> bool:
        try:
            import websockets
        except ImportError:
            logger.warning("websockets not installed — cannot start Feishu long connection")
            return False

        try:
            token, _expire = await asyncio.to_thread(
                fetch_tenant_access_token,
                self.app_id,
                self._app_secret,
                domain=self.domain,
            )
            try:
                bot = await asyncio.to_thread(
                    fetch_bot_info, token, domain=self.domain
                )
                self._bot_open_id = str(bot.get("open_id") or "").strip() or None
                self._bot_name = str(bot.get("app_name") or "").strip() or None
            except FeishuAuthError:
                # Bot info is best-effort for self-echo open_id; sender_type guard still protects.
                logger.debug("feishu bot/v3/info unavailable; continuing with sender_type guard")
            ws_url, client_cfg = await asyncio.to_thread(
                fetch_ws_endpoint,
                self.app_id,
                self._app_secret,
                domain=self.domain,
            )
        except Exception as exc:
            logger.warning("feishu connect bootstrap failed: %s", self._safe_error(exc))
            return False

        qs = parse_qs(urlsplit(ws_url).query)
        try:
            self._service_id = int((qs.get("service_id") or ["0"])[0])
        except ValueError:
            self._service_id = 0
        if isinstance(client_cfg.get("PingInterval"), (int, float)) and client_cfg["PingInterval"] > 0:
            self._ping_interval = float(client_cfg["PingInterval"])

        try:
            self._ws = await websockets.connect(
                ws_url, open_timeout=20.0, max_size=MAX_FRAME_BYTES
            )
        except Exception as exc:
            logger.warning("feishu websocket connect failed: %s", self._safe_error(exc))
            return False

        self._closing = False
        self._listen_task = asyncio.create_task(self._listen_loop(ws_url))
        self._ping_task = asyncio.create_task(self._ping_loop())
        logger.info(
            "feishu adapter connected (long connection, domain=%s, bot=%s)",
            self.domain,
            self._bot_name or self.app_id,
        )
        return True

    async def _ping_loop(self) -> None:
        while not self._closing:
            try:
                await asyncio.sleep(self._ping_interval)
            except asyncio.CancelledError:
                break
            ws = self._ws
            if self._closing or ws is None:
                continue
            ping = FeishuWsFrame(
                service=self._service_id,
                method=_FRAME_METHOD_CONTROL,
                headers=[("type", "ping")],
            )
            try:
                await ws.send(encode_ws_frame(ping))
            except asyncio.CancelledError:
                break
            except Exception as exc:
                # Never swallow a dead-socket ping failure: close the stale socket immediately
                # so `_listen_loop` breaks out and establishes a fresh Long Connection.
                logger.warning(
                    "feishu ping failed — closing dead socket to trigger immediate reconnect: %s",
                    self._safe_error(exc),
                )
                if self._ws is ws:
                    self._ws = None
                try:
                    await ws.close()
                except Exception:
                    pass
                self._force_immediate_reconnect = True
                self._wake_event.set()

    async def _listen_loop(self, initial_url: str) -> None:
        import websockets

        ws_url = initial_url
        while not self._closing:
            try:
                if self._ws is None:
                    ws_url, _cfg = await asyncio.to_thread(
                        fetch_ws_endpoint,
                        self.app_id,
                        self._app_secret,
                        domain=self.domain,
                    )
                    self._ws = await websockets.connect(
                        ws_url, open_timeout=20.0, max_size=MAX_FRAME_BYTES
                    )
                async for raw in self._ws:
                    if self._closing:
                        break
                    await self._handle_raw_frame(raw)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._closing:
                    break
                logger.warning("feishu long connection dropped: %s", self._safe_error(exc))
            finally:
                if self._ws is not None:
                    try:
                        await self._ws.close()
                    except Exception:
                        pass
                    self._ws = None
            if not self._closing:
                if not self._force_immediate_reconnect:
                    self._wake_event.clear()
                    try:
                        await asyncio.wait_for(
                            self._wake_event.wait(), timeout=self._reconnect_interval
                        )
                    except asyncio.TimeoutError:
                        pass
                    except asyncio.CancelledError:
                        break
                self._force_immediate_reconnect = False

    async def _handle_raw_frame(self, raw: Any) -> None:
        if isinstance(raw, str):
            if len(raw.encode("utf-8")) > MAX_FRAME_BYTES:
                logger.debug("feishu text frame exceeds MAX_FRAME_BYTES; dropping")
                return
            try:
                payload = json.loads(raw)
            except ValueError:
                return
            await self._dispatch_event_payload(payload)
            if self._ws is not None:
                try:
                    await self._ws.send(json.dumps({"code": 200}))
                except Exception:
                    pass
            return

        if not isinstance(raw, (bytes, bytearray)):
            return
        if len(raw) > MAX_FRAME_BYTES:
            logger.debug("feishu binary frame exceeds MAX_FRAME_BYTES; dropping")
            return
        try:
            frame = decode_ws_frame(bytes(raw))
        except Exception as exc:
            logger.debug("feishu frame decode error: %s", self._safe_error(exc))
            return

        if frame.method == _FRAME_METHOD_CONTROL:
            return
        if frame.method != _FRAME_METHOD_DATA:
            return

        hdrs = frame.header_map()
        if hdrs.get("type") not in ("event", "", None):
            return

        payload_bytes = frame.payload
        msg_key = (hdrs.get("message_id") or "").strip()
        raw_sum = hdrs.get("sum")
        raw_seq = hdrs.get("seq")
        if raw_sum is None and raw_seq is None:
            total, seq = 1, 0
        else:
            try:
                total = int(raw_sum if raw_sum not in (None, "") else "1")
                seq = int(raw_seq if raw_seq not in (None, "") else "0")
            except ValueError:
                logger.debug("feishu fragment header invalid sum/seq; dropping")
                return
            if total < 1 or total > MAX_FRAGMENT_COUNT or seq < 0 or seq >= total:
                logger.debug(
                    "feishu fragment header out of bounds (seq=%s total=%s); dropping",
                    seq,
                    total,
                )
                return

        if total > 1:
            if not msg_key:
                logger.debug("feishu fragmented frame missing message_id; dropping")
                return
            now = time.monotonic()
            self._evict_fragments(now)
            existing = self._fragments.get(msg_key)
            if existing is not None:
                _prev_ts, expected_total, parts, cur_bytes = existing
                if expected_total != total:
                    self._fragments.pop(msg_key, None)
                    logger.debug("feishu fragment total mismatch for %s; dropping", msg_key)
                    return
            else:
                while len(self._fragments) >= MAX_FRAGMENT_BUCKETS:
                    self._fragments.popitem(last=False)
                parts = {}
                cur_bytes = 0
            prev_len = len(parts.get(seq, b""))
            new_bytes = cur_bytes - prev_len + len(payload_bytes)
            if new_bytes > MAX_REASSEMBLED_BYTES:
                self._fragments.pop(msg_key, None)
                logger.debug(
                    "feishu reassembled payload exceeds MAX_REASSEMBLED_BYTES; dropping"
                )
                return
            parts[seq] = payload_bytes
            self._fragments[msg_key] = (now, total, parts, new_bytes)
            self._fragments.move_to_end(msg_key)
            if len(parts) < total:
                return
            payload_bytes = b"".join(parts[i] for i in range(total))
            self._fragments.pop(msg_key, None)
        elif len(payload_bytes) > MAX_REASSEMBLED_BYTES:
            logger.debug("feishu payload exceeds MAX_REASSEMBLED_BYTES; dropping")
            return

        started = time.monotonic()
        status_code = 200
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except Exception:
            status_code = 400
            payload = None

        if isinstance(payload, dict):
            await self._dispatch_event_payload(payload)

        elapsed_ms = int((time.monotonic() - started) * 1000)
        ack_headers = list(frame.headers) + [("biz_rt", str(elapsed_ms))]
        ack = FeishuWsFrame(
            seq_id=frame.seq_id,
            log_id=frame.log_id,
            service=frame.service,
            method=_FRAME_METHOD_DATA,
            headers=ack_headers,
            payload=json.dumps({"code": status_code}).encode("utf-8"),
            log_id_new=frame.log_id_new,
        )
        if self._ws is not None:
            try:
                await self._ws.send(encode_ws_frame(ack))
            except Exception as exc:
                logger.debug("feishu ack send failed: %s", self._safe_error(exc))

    async def _dispatch_event_payload(self, payload: dict[str, Any]) -> None:
        header = payload.get("header") if isinstance(payload.get("header"), dict) else {}
        event_type = str((header or {}).get("event_type") or "")
        event_obj = payload.get("event") if isinstance(payload.get("event"), dict) else payload

        # Card button click callbacks (`card.action.trigger`) over Long Connection.
        if event_type == "card.action.trigger" and isinstance(event_obj, dict):
            dedup_key = str((header or {}).get("event_id") or "").strip()
            if not self._mark_seen(dedup_key):
                return
            action = event_obj.get("action") or {}
            action_val = action.get("value") if isinstance(action, dict) else {}
            raw_val = (
                action_val.get("ocw_value")
                if isinstance(action_val, dict)
                else str(action_val or "")
            )
            operator = event_obj.get("operator") or {}
            context = event_obj.get("context") or {}
            chat_id = str(context.get("open_chat_id") or "").strip()
            msg_id = str(context.get("open_message_id") or "").strip() or None
            user_id = str(
                operator.get("open_id")
                or operator.get("user_id")
                or operator.get("union_id")
                or ""
            ).strip() or None
            if raw_val and chat_id:
                await self.handle_interaction(
                    InteractionEvent(
                        platform="feishu",
                        chat_id=chat_id,
                        message_id=msg_id,
                        value=str(raw_val),
                        user_id=user_id,
                    )
                )
            return

        msg_obj = event_obj.get("message") if isinstance(event_obj, dict) else {}
        dedup_key = str(
            (header or {}).get("event_id")
            or (msg_obj or {}).get("message_id")
            or ""
        ).strip()
        if not self._mark_seen(dedup_key):
            return
        mapped = feishu_event_to_event(payload, bot_open_id=self._bot_open_id)
        if mapped is not None:
            if mapped.source.chat_type == "dm" and mapped.source.chat_id:
                self._recent_dm_chats[mapped.source.chat_id] = time.time()
                self._recent_dm_chats.move_to_end(mapped.source.chat_id)
                while len(self._recent_dm_chats) > 32:
                    self._recent_dm_chats.popitem(last=False)
            await self.handle_message(mapped)

    async def force_reconnect(self) -> bool:
        """Close any stale WebSocket (e.g. after OS sleep/wake) and reconnect immediately."""
        self._closing = False
        self._force_immediate_reconnect = True
        self._wake_event.set()
        ws = self._ws
        if ws is not None:
            self._ws = None
            try:
                await ws.close()
            except Exception:
                pass
        if self._listen_task is None or self._listen_task.done():
            ok = await self.connect()
            if ok:
                self._reconnects += 1
            return ok
        self._reconnects += 1
        logger.info("feishu long connection force_reconnect triggered (#%d)", self._reconnects)
        return True

    async def backfill_recent(self, *, window_seconds: int = 1800) -> int:
        """Best-effort bounded backfill of missed DM messages from active chats after wake."""
        if not self._recent_dm_chats:
            return 0
        import httpx

        try:
            token, _exp = await asyncio.to_thread(
                fetch_tenant_access_token,
                self.app_id,
                self._app_secret,
                domain=self.domain,
            )
        except Exception:
            return 0

        base = feishu_api_base(self.domain)
        start_time = str(int(time.time() - max(60, int(window_seconds))))
        end_time = str(int(time.time()))
        headers = {"Authorization": f"Bearer {token}"}
        backfilled = 0

        def _fetch_chat(cid: str) -> list[dict[str, Any]]:
            resp = httpx.get(
                f"{base}/open-apis/im/v1/messages",
                headers=headers,
                params={
                    "container_id_type": "chat",
                    "container_id": cid,
                    "start_time": start_time,
                    "end_time": end_time,
                    "page_size": 20,
                },
                timeout=10.0,
            )
            data = resp.json()
            if isinstance(data, dict) and data.get("code") == 0:
                items = (data.get("data") or {}).get("items") or []
                return [it for it in items if isinstance(it, dict)]
            return []

        for cid in list(self._recent_dm_chats.keys()):
            try:
                items = await asyncio.to_thread(_fetch_chat, cid)
            except Exception:
                continue
            for item in items:
                mid = str(item.get("message_id") or "").strip()
                if not mid or not self._mark_seen(mid):
                    continue
                sender = item.get("sender") or {}
                sender_type = str(sender.get("sender_type") or "").lower()
                if sender_type in ("app", "bot"):
                    continue
                sid_str = str(sender.get("id") or "").strip()
                if self._bot_open_id and sid_str == self._bot_open_id:
                    continue
                body = item.get("body") or {}
                msg_type = str(item.get("msg_type") or "text").lower()
                text = _parse_message_text(msg_type, body.get("content"))
                if not text.strip():
                    continue
                ev = MessageEvent(
                    text=text.strip(),
                    source=SessionSource(
                        platform="feishu",
                        chat_id=cid,
                        user_id=sid_str or None,
                        chat_type="dm",
                        thread_id=str(item.get("thread_id") or item.get("root_id") or "").strip() or None,
                    ),
                    message_id=mid,
                )
                backfilled += 1
                try:
                    await self.handle_message(ev)
                except Exception:
                    logger.exception("feishu backfill message handler failed")
        return backfilled

    async def disconnect(self) -> None:
        self._closing = True
        self._wake_event.set()
        for task_attr in ("_ping_task", "_listen_task"):
            task = getattr(self, task_attr, None)
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
                setattr(self, task_attr, None)
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def send(
        self, chat_id: str, text: str, *, thread_id: Optional[str] = None
    ) -> SendResult:
        from .senders import _send_feishu

        return await asyncio.to_thread(
            _send_feishu, self._cred_bundle(), chat_id, text, thread_id
        )

    async def send_interactive(
        self, chat_id: str, text: str, buttons, *, thread_id: Optional[str] = None
    ) -> SendResult:
        from .senders import _send_feishu, _send_feishu_interactive

        res = await asyncio.to_thread(
            _send_feishu_interactive,
            self._cred_bundle(),
            chat_id,
            text,
            buttons,
            thread_id,
        )
        if res.ok:
            return res
        # Graceful degradation: if interactive card schema is rejected by a peer/double,
        # deliver plain text carrying the explicit `[ow:<id>]` reply-approve instruction.
        return await asyncio.to_thread(
            _send_feishu, self._cred_bundle(), chat_id, text, thread_id
        )


__all__ = [
    "FEISHU_API_BASES",
    "FRAGMENT_TTL_SECONDS",
    "FeishuAdapter",
    "FeishuAuthError",
    "FeishuWsFrame",
    "MAX_FRAGMENT_BUCKETS",
    "MAX_FRAGMENT_COUNT",
    "MAX_FRAME_BYTES",
    "MAX_HEADERS",
    "MAX_REASSEMBLED_BYTES",
    "clear_token_cache",
    "decode_ws_frame",
    "encode_ws_frame",
    "feishu_api_base",
    "feishu_event_to_event",
    "fetch_bot_info",
    "fetch_tenant_access_token",
    "fetch_ws_endpoint",
    "scrub_feishu_secrets",
]
