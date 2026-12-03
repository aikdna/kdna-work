"""Pure-``httpx`` Telegram Bot API long-polling adapter (Apache-2.0 clean, zero LGPL deps).

Replaces ``python-telegram-bot`` so official desktop/DMG builds ship full two-way
Telegram support out of the box without any LGPL dependency:

* Async ``getUpdates`` long-polling loop with in-memory ``offset`` tracking, bounded
  deduplication, and exponential backoff on transient errors;
* Optional ``proxy_url`` (HTTP / SOCKS5) forwarded into both polling and outbound HTTPX
  clients;
* Cached ``getMe`` bot identity for group ``@bot_username`` / reply-to-bot ``mentions_me``
  detection and self-echo filtering;
* ``callback_query`` ingestion for inline-keyboard Approve/Deny buttons + automatic
  ``answerCallbackQuery`` acknowledgement + ``editMessageText`` outcome updates;
* ``force_reconnect()`` and bounded 30-minute ``backfill_recent()`` for OS sleep/wake
  recovery;
* Strict token scrubbing before any log line or exception string leaves this module.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import hashlib
import logging
import os
import re
import time
from typing import Any, Optional

from .base import (
    BasePlatformAdapter,
    InteractionEvent,
    MessageEvent,
    SendResult,
    SessionSource,
)

logger = logging.getLogger("coworker.connectors.telegram")

_TELEGRAM_BOT_PATH_RE = re.compile(r"(/bot)([^/\s\"'&?#]+)(/)")
_TELEGRAM_TOKEN_SHAPE_RE = re.compile(r"\b(?:bot)?\d{6,}:[A-Za-z0-9_\-]{10,}\b")
_SEEN_UPDATES_CAP = 1024
_CB_TOKEN_CAP = 512
_CB_SHORT_PREFIX = "kcb:"


def telegram_api_base() -> str:
    """Resolve the Telegram Bot API base URL (without token), honoring ``TELEGRAM_API_URL``."""
    return (
        os.environ.get("TELEGRAM_API_URL") or "https://api.telegram.org/bot"
    ).rstrip("/")


def scrub_telegram_secrets(text: str, *, token: str = "") -> str:
    """Ensure a Telegram bot token never leaks into logs, exceptions, or UI messages."""
    out = str(text or "")
    tok = str(token or "").strip()
    if len(tok) >= 3 and tok in out:
        out = out.replace(tok, "…")
    out = _TELEGRAM_BOT_PATH_RE.sub(r"\1…\3", out)
    out = _TELEGRAM_TOKEN_SHAPE_RE.sub("…", out)
    return out


def _display_name_from_user(user: Any) -> Optional[str]:
    if user is None:
        return None
    if isinstance(user, dict):
        full = str(user.get("full_name") or "").strip()
        if full:
            return full
        first = str(user.get("first_name") or "").strip()
        last = str(user.get("last_name") or "").strip()
        joined = " ".join(p for p in (first, last) if p).strip()
        if joined:
            return joined
        uname = str(user.get("username") or "").strip()
        return f"@{uname}" if uname else None
    full = getattr(user, "full_name", None)
    if full:
        return str(full)
    first = str(getattr(user, "first_name", "") or "").strip()
    last = str(getattr(user, "last_name", "") or "").strip()
    joined = " ".join(p for p in (first, last) if p).strip()
    if joined:
        return joined
    uname = str(getattr(user, "username", "") or "").strip()
    return f"@{uname}" if uname else None


def _detect_mentions_me(
    text: str,
    entities: Any,
    reply_to: Any,
    *,
    bot_username: Optional[str] = None,
    bot_id: Optional[int] = None,
) -> bool:
    """Return True when a group message directly @-mentions or replies to this bot."""
    if bot_id is not None and reply_to is not None:
        r_from = (
            reply_to.get("from")
            if isinstance(reply_to, dict)
            else getattr(reply_to, "from_user", None)
        )
        r_uid = (
            r_from.get("id")
            if isinstance(r_from, dict)
            else getattr(r_from, "id", None)
        )
        if r_uid is not None and str(r_uid) == str(bot_id):
            return True

    uname = str(bot_username or "").lstrip("@").strip().lower()
    if not uname or not text:
        return False

    target_mention = f"@{uname}"
    if isinstance(entities, list):
        for ent in entities:
            etype = (
                ent.get("type") if isinstance(ent, dict) else getattr(ent, "type", None)
            )
            if etype not in ("mention", "bot_command"):
                continue
            try:
                offset = int(
                    ent.get("offset")
                    if isinstance(ent, dict)
                    else getattr(ent, "offset", 0)
                )
                length = int(
                    ent.get("length")
                    if isinstance(ent, dict)
                    else getattr(ent, "length", 0)
                )
            except (TypeError, ValueError):
                continue
            if offset < 0 or length <= 0:
                continue
            segment = text[offset : offset + length].lower()
            if etype == "mention" and segment == target_mention:
                return True
            if etype == "bot_command" and segment.endswith(target_mention):
                return True

    # Fallback regex check on raw text (e.g. test fixtures without entities array).
    if re.search(rf"(?:^|[\s,(/])@{re.escape(uname)}(?:\b|$)", text, re.IGNORECASE):
        return True
    return False


def telegram_message_to_event(
    msg: Any,
    *,
    bot_username: Optional[str] = None,
    bot_id: Optional[int] = None,
) -> Optional[MessageEvent]:
    """Pure mapper: Telegram message (JSON dict OR object) → :class:`MessageEvent`."""
    if msg is None:
        return None
    is_dict = isinstance(msg, dict)
    text = msg.get("text") if is_dict else getattr(msg, "text", None)
    entities = msg.get("entities") if is_dict else getattr(msg, "entities", None)
    if not text:
        caption = msg.get("caption") if is_dict else getattr(msg, "caption", None)
        if caption:
            text = caption
            entities = (
                msg.get("caption_entities")
                if is_dict
                else getattr(msg, "caption_entities", None)
            )
    if not text:
        return None

    chat = msg.get("chat") if is_dict else getattr(msg, "chat", None)
    if chat is None:
        return None
    user = msg.get("from") if is_dict else getattr(msg, "from_user", None)

    # Reply-loop guard: drop messages authored by bots or by ourselves.
    if user is not None:
        is_bot = (
            bool(user.get("is_bot"))
            if isinstance(user, dict)
            else bool(getattr(user, "is_bot", False))
        )
        uid_raw = (
            user.get("id")
            if isinstance(user, dict)
            else getattr(user, "id", None)
        )
        if is_bot:
            return None
        if bot_id is not None and uid_raw is not None and str(uid_raw) == str(bot_id):
            return None
        user_id = str(uid_raw) if uid_raw is not None else None
    else:
        user_id = None

    chat_id_raw = (
        chat.get("id") if isinstance(chat, dict) else getattr(chat, "id", None)
    )
    if chat_id_raw is None:
        return None
    raw_chat_type = str(
        (chat.get("type") if isinstance(chat, dict) else getattr(chat, "type", "private"))
        or "private"
    ).lower()
    chat_type = "dm" if raw_chat_type.endswith("private") else "group"
    chat_name = (
        (chat.get("title") or chat.get("username"))
        if isinstance(chat, dict)
        else (getattr(chat, "title", None) or getattr(chat, "username", None))
    )
    thread = (
        msg.get("message_thread_id")
        if is_dict
        else getattr(msg, "message_thread_id", None)
    )
    reply_to = (
        msg.get("reply_to_message")
        if is_dict
        else getattr(msg, "reply_to_message", None)
    )
    reply_to_id = None
    if reply_to is not None:
        r_mid = (
            reply_to.get("message_id")
            if isinstance(reply_to, dict)
            else getattr(reply_to, "message_id", None)
        )
        if r_mid is not None:
            reply_to_id = str(r_mid)

    mentions_me = _detect_mentions_me(
        str(text),
        entities,
        reply_to,
        bot_username=bot_username,
        bot_id=bot_id,
    )
    msg_id_raw = msg.get("message_id") if is_dict else getattr(msg, "message_id", "")
    source = SessionSource(
        platform="telegram",
        chat_id=str(chat_id_raw),
        user_id=user_id,
        user_name=_display_name_from_user(user),
        chat_name=str(chat_name) if chat_name else None,
        chat_type=chat_type,
        thread_id=str(thread) if thread else None,
    )
    return MessageEvent(
        text=str(text),
        source=source,
        message_id=str(msg_id_raw) if msg_id_raw not in (None, "") else "",
        reply_to_message_id=reply_to_id,
        mentions_me=mentions_me,
    )


def telegram_callback_to_interaction(
    callback_query: dict[str, Any],
) -> Optional[InteractionEvent]:
    """Pure mapper: Telegram ``callback_query`` JSON dict → :class:`InteractionEvent`."""
    if not isinstance(callback_query, dict):
        return None
    data = str(callback_query.get("data") or "")
    if not data:
        return None
    user = callback_query.get("from") or {}
    if isinstance(user, dict) and user.get("is_bot"):
        return None
    msg = callback_query.get("message") or {}
    chat = msg.get("chat") if isinstance(msg, dict) else {}
    chat_id = (chat or {}).get("id")
    if chat_id is None:
        return None
    msg_id = msg.get("message_id") if isinstance(msg, dict) else None
    uid = user.get("id") if isinstance(user, dict) else None
    cb_id = str(callback_query.get("id") or "").strip() or None
    return InteractionEvent(
        platform="telegram",
        chat_id=str(chat_id),
        message_id=str(msg_id) if msg_id is not None else None,
        value=data,
        user_id=str(uid) if uid is not None else None,
        user_name=_display_name_from_user(user),
        callback_query_id=cb_id,
    )


def _make_async_client(
    *, poll_timeout: float, proxy_url: Optional[str] = None
):
    import httpx

    timeout = httpx.Timeout(max(poll_timeout + 15.0, 30.0), connect=15.0)
    kwargs: dict[str, Any] = {"timeout": timeout}
    if proxy_url:
        kwargs["proxy"] = proxy_url
    return httpx.AsyncClient(**kwargs)


class TelegramPollAdapter(BasePlatformAdapter):
    """Pure-``httpx`` Telegram long-polling adapter (no LGPL ``python-telegram-bot``)."""

    platform = "telegram"

    def __init__(
        self,
        token: str,
        *,
        proxy_url: Optional[str] = None,
        poll_timeout: float = 20.0,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        drop_pending_updates: bool = False,
    ) -> None:
        super().__init__()
        self.token = str(token or "").strip()
        self.proxy_url = str(proxy_url or "").strip() or None
        self._poll_timeout = max(1.0, float(poll_timeout))
        self._backoff_base = max(0.1, float(backoff_base))
        self._backoff_max = max(self._backoff_base, float(backoff_max))
        self._drop_pending_updates = bool(drop_pending_updates)

        self._client: Any = None
        self._poll_task: Optional[asyncio.Task] = None
        self._closing = False
        self._offset: Optional[int] = None
        self._bot_id: Optional[int] = None
        self._bot_username: Optional[str] = None
        self._reconnects: int = 0
        self._wake_event = asyncio.Event()
        self._seen_updates: "OrderedDict[int, float]" = OrderedDict()
        # Maps short callback_data tokens (`kcb:<hash>`) back to full encoded button payloads
        # whenever a question option exceeds Telegram's 64-byte callback_data cap.
        self._cb_tokens: "OrderedDict[str, str]" = OrderedDict()
        self._answered_callbacks: "OrderedDict[str, float]" = OrderedDict()

    def _safe_error(self, exc: Exception) -> str:
        return scrub_telegram_secrets(
            f"{type(exc).__name__}: {exc}", token=self.token
        )

    def _method_url(self, method: str) -> str:
        return f"{telegram_api_base()}{self.token}/{method}"

    def _effective_poll_timeout(self) -> int:
        base = telegram_api_base()
        if "127.0.0.1" in base or "localhost" in base:
            return max(1, min(int(self._poll_timeout), 5))
        return max(1, int(self._poll_timeout))

    def _mark_update_seen(self, update_id: int) -> bool:
        if update_id in self._seen_updates:
            return False
        self._seen_updates[update_id] = time.monotonic()
        while len(self._seen_updates) > _SEEN_UPDATES_CAP:
            self._seen_updates.popitem(last=False)
        return True

    def _encode_callback_data(self, raw_value: str) -> str:
        raw = str(raw_value or "")
        if len(raw.encode("utf-8")) <= 64:
            return raw
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        short = f"{_CB_SHORT_PREFIX}{digest}"
        self._cb_tokens[short] = raw
        while len(self._cb_tokens) > _CB_TOKEN_CAP:
            self._cb_tokens.popitem(last=False)
        return short

    def _decode_callback_data(self, data: str) -> str:
        if data.startswith(_CB_SHORT_PREFIX) and data in self._cb_tokens:
            return self._cb_tokens[data]
        return data

    async def _bootstrap_client(self) -> bool:
        try:
            client = _make_async_client(
                poll_timeout=self._poll_timeout, proxy_url=self.proxy_url
            )
        except Exception as exc:
            logger.warning(
                "telegram client init failed: %s", self._safe_error(exc)
            )
            return False

        try:
            resp = await client.get(self._method_url("getMe"))
            data = resp.json()
        except Exception as exc:
            await client.aclose()
            logger.warning(
                "telegram getMe failed: %s", self._safe_error(exc)
            )
            return False

        if not isinstance(data, dict) or not data.get("ok"):
            desc = scrub_telegram_secrets(
                str((data or {}).get("description") if isinstance(data, dict) else "getMe failed"),
                token=self.token,
            )
            await client.aclose()
            logger.warning("telegram getMe rejected: %s", desc)
            return False

        bot = data.get("result") or {}
        if isinstance(bot, dict):
            raw_id = bot.get("id")
            self._bot_id = int(raw_id) if raw_id is not None else None
            self._bot_username = str(bot.get("username") or "").strip() or None

        # Best-effort: clear any prior webhook so getUpdates does not receive 409 Conflict.
        try:
            await client.post(
                self._method_url("deleteWebhook"),
                json={"drop_pending_updates": self._drop_pending_updates},
            )
        except Exception:
            pass

        self._client = client
        return True

    async def connect(self) -> bool:
        if not self.token:
            return False
        if not await self._bootstrap_client():
            return False
        self._closing = False
        self._wake_event.clear()
        self._poll_task = asyncio.create_task(self._poll_loop())
        logger.info(
            "telegram pure-httpx adapter polling as @%s",
            self._bot_username or "bot",
        )
        return True

    async def _poll_loop(self) -> None:
        backoff = self._backoff_base
        while not self._closing:
            client = self._client
            if client is None:
                if not await self._bootstrap_client():
                    await self._wait_backoff(backoff)
                    backoff = min(backoff * 2.0, self._backoff_max)
                    continue
                client = self._client

            payload: dict[str, Any] = {
                "timeout": self._effective_poll_timeout(),
                "allowed_updates": ["message", "callback_query"],
            }
            if self._offset is not None:
                payload["offset"] = self._offset

            try:
                resp = await client.post(
                    self._method_url("getUpdates"), json=payload
                )
                data = resp.json()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._closing:
                    break
                logger.warning(
                    "telegram poll error (retrying in %.1fs): %s",
                    backoff,
                    self._safe_error(exc),
                )
                await self._wait_backoff(backoff)
                backoff = min(backoff * 2.0, self._backoff_max)
                continue

            if not isinstance(data, dict) or not data.get("ok"):
                if self._closing:
                    break
                retry_after = None
                if isinstance(data, dict):
                    params = data.get("parameters") or {}
                    if isinstance(params, dict) and params.get("retry_after"):
                        try:
                            retry_after = float(params["retry_after"])
                        except (TypeError, ValueError):
                            retry_after = None
                wait_for = retry_after if retry_after is not None else backoff
                desc = scrub_telegram_secrets(
                    str((data or {}).get("description") if isinstance(data, dict) else "poll failed"),
                    token=self.token,
                )
                logger.warning(
                    "telegram getUpdates non-ok (%s) — retrying in %.1fs",
                    desc,
                    wait_for,
                )
                await self._wait_backoff(wait_for)
                backoff = min(backoff * 2.0, self._backoff_max)
                continue

            backoff = self._backoff_base
            updates = data.get("result") or []
            if isinstance(updates, list):
                await self._process_updates(updates)

    async def _wait_backoff(self, seconds: float) -> None:
        self._wake_event.clear()
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=max(0.05, seconds))
        except asyncio.TimeoutError:
            pass

    async def _process_updates(
        self, updates: list[dict[str, Any]], *, min_date: Optional[float] = None
    ) -> int:
        processed = 0
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            raw_uid = upd.get("update_id")
            if raw_uid is not None:
                try:
                    uid = int(raw_uid)
                except (TypeError, ValueError):
                    uid = None
                if uid is not None:
                    self._offset = max(self._offset or 0, uid + 1)
                    if not self._mark_update_seen(uid):
                        continue

            if "message" in upd and isinstance(upd["message"], dict):
                msg = upd["message"]
                if min_date is not None:
                    msg_date = msg.get("date")
                    if isinstance(msg_date, (int, float)) and msg_date < min_date:
                        continue
                event = telegram_message_to_event(
                    msg,
                    bot_username=self._bot_username,
                    bot_id=self._bot_id,
                )
                if event is not None:
                    processed += 1
                    try:
                        await self.handle_message(event)
                    except Exception:
                        logger.exception("telegram message handler failed")
            elif "callback_query" in upd and isinstance(upd["callback_query"], dict):
                cb = upd["callback_query"]
                interaction = telegram_callback_to_interaction(cb)
                if interaction is not None:
                    interaction.value = self._decode_callback_data(interaction.value)
                    processed += 1
                    try:
                        await self.handle_interaction(interaction)
                    except Exception:
                        logger.exception("telegram interaction handler failed")
                    finally:
                        cb_id = interaction.callback_query_id
                        if cb_id and cb_id not in self._answered_callbacks:
                            await self.answer_callback_query(cb_id)
        return processed

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str = "",
        show_alert: bool = False,
    ) -> None:
        cb_id = str(callback_query_id or "").strip()
        if not cb_id:
            return
        self._answered_callbacks[cb_id] = time.monotonic()
        while len(self._answered_callbacks) > _SEEN_UPDATES_CAP:
            self._answered_callbacks.popitem(last=False)
        payload: dict[str, Any] = {"callback_query_id": cb_id}
        if text:
            payload["text"] = text[:200]
        if show_alert:
            payload["show_alert"] = True
        client = self._client
        try:
            if client is not None:
                await client.post(
                    self._method_url("answerCallbackQuery"), json=payload
                )
            else:
                from .senders import _telegram_post_json

                await asyncio.to_thread(
                    _telegram_post_json,
                    self.token,
                    "answerCallbackQuery",
                    payload,
                    proxy_url=self.proxy_url,
                )
        except Exception as exc:
            logger.debug(
                "telegram answerCallbackQuery failed: %s", self._safe_error(exc)
            )

    async def force_reconnect(self) -> bool:
        """Close any stale HTTP connection (e.g. after macOS sleep) and resume polling.

        Preserves ``self._offset`` and ``self._seen_updates`` so messages queued while
        asleep are fetched cleanly without duplicates.
        """
        saved_offset = self._offset
        self._closing = True
        self._wake_event.set()
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except (asyncio.CancelledError, Exception):
                pass
            self._poll_task = None
        self._offset = saved_offset
        ok = await self.connect()
        if ok:
            self._reconnects += 1
        return ok

    async def backfill_recent(self, *, window_seconds: int = 1800) -> int:
        """Perform one non-blocking ``getUpdates(timeout=0)`` pass bounded to ``window_seconds``."""
        client = self._client
        if client is None:
            return 0
        payload: dict[str, Any] = {
            "timeout": 0,
            "allowed_updates": ["message", "callback_query"],
        }
        if self._offset is not None:
            payload["offset"] = self._offset
        try:
            resp = await client.post(
                self._method_url("getUpdates"), json=payload
            )
            data = resp.json()
        except Exception as exc:
            logger.debug("telegram backfill_recent failed: %s", self._safe_error(exc))
            return 0
        if not isinstance(data, dict) or not data.get("ok"):
            return 0
        updates = data.get("result") or []
        if not isinstance(updates, list) or not updates:
            return 0
        min_date = time.time() - max(60, int(window_seconds))
        return await self._process_updates(updates, min_date=min_date)

    async def disconnect(self) -> None:
        self._closing = True
        self._wake_event.set()
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except (asyncio.CancelledError, Exception):
                pass
            self._poll_task = None

    async def send(
        self, chat_id: str, text: str, *, thread_id: Optional[str] = None
    ) -> SendResult:
        from .senders import _send_telegram

        return await asyncio.to_thread(
            _send_telegram,
            self.token,
            chat_id,
            text,
            thread_id,
            proxy_url=self.proxy_url,
        )

    async def send_interactive(
        self, chat_id: str, text: str, buttons, *, thread_id: Optional[str] = None
    ) -> SendResult:
        from ..interactions import Button
        from .senders import _send_telegram_interactive

        safe_buttons = [
            Button(b.label, self._encode_callback_data(b.value))
            for b in (buttons or ())
        ]
        return await asyncio.to_thread(
            _send_telegram_interactive,
            self.token,
            chat_id,
            text,
            safe_buttons,
            thread_id,
            proxy_url=self.proxy_url,
        )

    async def update_message(
        self, chat_id: str, message_id: str, text: str
    ) -> None:
        """Replace a resolved inline-keyboard prompt with its plain-text outcome."""
        if not message_id:
            return
        try:
            mid: Any = int(message_id)
        except ValueError:
            mid = message_id
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": mid,
            "text": text,
            "reply_markup": {"inline_keyboard": []},
        }
        try:
            if self._client is not None:
                await self._client.post(
                    self._method_url("editMessageText"), json=payload
                )
            else:
                from .senders import _telegram_post_json

                await asyncio.to_thread(
                    _telegram_post_json,
                    self.token,
                    "editMessageText",
                    payload,
                    proxy_url=self.proxy_url,
                )
        except Exception as exc:
            logger.debug(
                "telegram editMessageText failed: %s", self._safe_error(exc)
            )


__all__ = [
    "TelegramPollAdapter",
    "scrub_telegram_secrets",
    "telegram_api_base",
    "telegram_callback_to_interaction",
    "telegram_message_to_event",
]
