"""FakeTelegram — a controllable, in-process Telegram Bot API double.

Implements just enough of the Bot API for the REAL :class:`~coworker.connectors.adapters.
TelegramAdapter` (python-telegram-bot 22.x: long-polling ``getUpdates``) and the real outbound
sender (``sendMessage``) to run end-to-end with **no network, no bot token and no Telegram
account**. Served on an ephemeral port by an in-process ``uvicorn.Server``, exactly like
``FakeSlack`` — the family the design doc pointed at ("Telegram 侧若有桩就用").

The adapter reaches it through the ``TELEGRAM_API_URL`` base-URL override (senders.py / adapters.py),
whose shape mirrors the real Bot API and Telegram's local Bot API server:

    {base}/{bot<token>}/{method}      e.g. http://127.0.0.1:8911/botTESTTOKEN/getMe

Two ways to drive it, the same two ways FakeSlack offers:

* **Programmatic** (embedded in pytest): :meth:`FakeTelegram.inbound` / :meth:`outbound` /
  :meth:`reset` — no HTTP needed.
* **HTTP control API** (standalone runner / curl): ``/control/*`` mirror those.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, Optional

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

# Stable fake identities so tests can assert on them.
BOT_ID = 424242
BOT_USERNAME = "fake_kdna_bot"
BOT_FIRST_NAME = "kdna work (fake)"

#: Methods PTB (or a caller) may legitimately issue that we answer benignly. Anything else
#: answers a real 404 — a silent "ok" would hide a genuine mismatch in the harness.
_BENIGN_METHODS = {
    "deleteWebhook",
    "getWebhookInfo",
    "setMyCommands",
    "deleteMyCommands",
    "getMyCommands",
    "setMyDescription",
    "setMyShortDescription",
    "getMyDescription",
    "getMyShortDescription",
    "logOut",
    "close",
}


async def _read_params(request: Request) -> dict:
    """The call's parameters, whichever way the client sent them.

    The real Bot API accepts three shapes and python-telegram-bot uses the first two:

    * ``application/json`` body           — `{"offset": 1002}` (httpx/PTB v20+ do this for some
      calls, and every hand-rolled caller does);
    * ``application/x-www-form-urlencoded`` — PTB's default: values are JSON-ENCODED strings, so
      ``"1002"`` means the number 1002 and ``"true"`` means a boolean (Telegram itself does the
      same coercion);
    * query string — a plain GET such as ``getMe``.

    Getting this wrong is invisible until it matters: an offset that never arrives makes the
    poller re-read the same update forever, which looks like a broken channel rather than a
    broken double.
    """
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            return dict(await request.json())
        except Exception:
            pass
    form = await request.form()
    if form:
        out: dict = {}
        for key, value in form.items():
            if not isinstance(value, str):
                out[key] = value
                continue
            try:
                out[key] = json.loads(value)
            except Exception:
                out[key] = value
        return out
    return dict(request.query_params)


class FakeTelegram:
    """A running fake Bot API. Start it, point ``TELEGRAM_API_URL`` at :attr:`api_url`, drive it."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port  # 0 => ephemeral; filled in by start()
        self.bot_id = BOT_ID
        self.bot_username = BOT_USERNAME
        self._updates: list[dict] = []
        self._sent: list[dict] = []  # recorded sendMessage calls
        self._calls: list[str] = []  # every method, in order
        self.unknown_methods: list[str] = []
        #: How many updates have been handed to a poller (Telegram delivers each one ONCE);
        #: a duplicate here means two pollers are racing, which is a harness fact worth seeing.
        self.updates_served = 0
        #: The `offset` of every getUpdates call, in order (Telegram only delivers once — a
        #: poller that never advances shows up here immediately).
        self.update_offsets: list[Any] = []
        self._update_seq = 1000
        self._message_seq = 5000
        #: Set while shutting down: a long-poll in flight returns immediately instead of holding
        #: the server open for its own timeout (a poller is almost always waiting when we stop).
        self._closing = False
        self._server: Optional[uvicorn.Server] = None
        self._serve_task: Optional[asyncio.Task] = None
        self.app = self._build_app()

    # -- identity / urls -------------------------------------------------------
    @property
    def api_url(self) -> str:
        """The value to export as ``TELEGRAM_API_URL`` (no trailing slash; token appended)."""
        return f"http://{self.host}:{self.port}/bot"

    @property
    def control_url(self) -> str:
        return f"http://{self.host}:{self.port}/control"

    # -- lifecycle -------------------------------------------------------------
    async def start(self) -> "FakeTelegram":
        config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.port,
            log_level="warning",
            lifespan="off",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._serve_task = asyncio.create_task(self._server.serve())
        while not self._server.started:
            await asyncio.sleep(0.01)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self._closing = True
        if self._server is not None:
            self._server.should_exit = True
        if self._serve_task is not None:
            try:
                await asyncio.wait_for(self._serve_task, timeout=5)
            except Exception:
                self._serve_task.cancel()
        self._server = None
        self._serve_task = None

    async def __aenter__(self) -> "FakeTelegram":
        return await self.start()

    async def __aexit__(self, *exc) -> None:
        await self.stop()

    # -- programmatic control --------------------------------------------------
    async def inbound(
        self,
        text: str,
        *,
        chat_id: str = "555",
        user_id: str = "777",
        name: str = "Fake Person",
        chat_type: str = "private",
    ) -> int:
        """Queue a user message for the next ``getUpdates`` poll. Returns its update_id."""
        self._update_seq += 1
        self._message_seq += 1
        update = {
            "update_id": self._update_seq,
            "message": {
                "message_id": self._message_seq,
                "date": int(time.time()),
                "chat": {"id": int(chat_id) if str(chat_id).isdigit() else chat_id, "type": chat_type},
                "from": {
                    "id": int(user_id) if str(user_id).isdigit() else user_id,
                    "is_bot": False,
                    "first_name": name,
                },
                "text": text,
            },
        }
        self._updates.append(update)
        return update["update_id"]

    async def inbound_callback_query(
        self,
        data: str,
        *,
        chat_id: str = "555",
        user_id: str = "777",
        name: str = "Fake Person",
        message_id: int = 5001,
        callback_id: Optional[str] = None,
    ) -> int:
        """Queue an inline-keyboard callback_query for the next ``getUpdates`` poll."""
        self._update_seq += 1
        cb_id = callback_id or f"cb-{self._update_seq}"
        update = {
            "update_id": self._update_seq,
            "callback_query": {
                "id": cb_id,
                "from": {
                    "id": int(user_id) if str(user_id).isdigit() else user_id,
                    "is_bot": False,
                    "first_name": name,
                },
                "message": {
                    "message_id": message_id,
                    "date": int(time.time()),
                    "chat": {
                        "id": int(chat_id) if str(chat_id).isdigit() else chat_id,
                        "type": "private",
                    },
                    "text": "prompt",
                },
                "data": data,
            },
        }
        self._updates.append(update)
        return update["update_id"]

    def outbound(self) -> list[dict]:
        """Recorded ``sendMessage`` calls (most-recent last)."""
        return list(self._sent)

    def calls(self) -> list[str]:
        return list(self._calls)

    async def reset(self) -> None:
        self._updates.clear()
        self._sent.clear()
        self._calls.clear()
        self.unknown_methods.clear()

    # -- the API ---------------------------------------------------------------
    def _build_app(self) -> Starlette:
        async def bot_api(request: Request) -> JSONResponse:
            token_path = request.path_params["bot_token"]
            method = str(request.path_params["method"])
            self._calls.append(method)
            payload = await _read_params(request)
            if method == "getUpdates":
                return JSONResponse(await self.get_updates(payload))
            body, status = self._dispatch(token_path, method, payload)
            return JSONResponse(body, status_code=status)

        async def control(request: Request) -> JSONResponse:
            action = request.path_params["action"]
            if action == "inbound":
                body = await request.json()
                uid = await self.inbound(
                    str(body.get("text") or ""),
                    chat_id=str(body.get("chat_id") or "555"),
                    user_id=str(body.get("user_id") or "777"),
                    name=str(body.get("name") or "Fake Person"),
                    chat_type=str(body.get("chat_type") or "private"),
                )
                return JSONResponse({"ok": True, "update_id": uid})
            if action == "outbound":
                return JSONResponse({"ok": True, "messages": self.outbound()})
            if action == "calls":
                return JSONResponse({"ok": True, "calls": self.calls()})
            if action == "reset":
                await self.reset()
                return JSONResponse({"ok": True})
            return JSONResponse({"ok": False, "error": f"unknown control action {action}"}, 404)

        async def health(_request: Request) -> JSONResponse:
            return JSONResponse({"ok": True, "bot": self.bot_username})

        return Starlette(
            routes=[
                # /control and /health come FIRST: the bot route below matches any
                # "<segment>/<segment>" and would otherwise swallow the control API.
                Route("/control/{action}", control, methods=["GET", "POST"]),
                Route("/health", health),
                Route("/{bot_token:path}/{method}", bot_api, methods=["GET", "POST"]),
            ]
        )

    def _dispatch(self, token_path: str, method: str, payload: dict) -> tuple[dict, int]:
        """``(body, http_status)`` — the REAL Bot API answers failures with a status code too.

        渠道面 2026-09-20 第二单: this double used to answer a bad token with HTTP 200 +
        ``{"error_code": 401, "description": "Unauthorized"}``, which is not a shape Telegram
        produces — and a stub with a kinder shape than the service hid a real bug (a 404 +
        "Not Found" went to the surface as an unnamed failure). Both shapes Telegram really sends
        are here: a malformed/garbage token (no ``digits:hash``) → **404 Not Found** on the
        ``/bot<token>/…`` path, and a well-formed but unknown token → **401 Unauthorized**.
        """
        if not token_path.startswith("bot"):
            return {"ok": False, "error_code": 404, "description": "Not Found"}, 404
        token = token_path[len("bot") :]
        # Tokens the service REFUSES — the two failure classes the probe must name. Every
        # other token is accepted, so a test never needs a real one.
        if token.startswith("bad"):
            # A token that is not even shaped like a bot token: Telegram's router never matches
            # the path, so the answer is the API's plain 404 — its commonest failure shape.
            return {"ok": False, "error_code": 404, "description": "Not Found"}, 404
        if token.startswith("unauth"):
            # Well-formed (`<digits>:<secret>`) but unknown/revoked.
            return {"ok": False, "error_code": 401, "description": "Unauthorized"}, 401
        if token.startswith("noperm"):
            return (
                {
                    "ok": False,
                    "error_code": 403,
                    "description": "Forbidden: bot is not a member of the chat",
                },
                403,
            )
        if method == "getMe":
            return (
                {
                    "ok": True,
                    "result": {
                        "id": self.bot_id,
                        "is_bot": True,
                        "first_name": BOT_FIRST_NAME,
                        "username": self.bot_username,
                        "can_join_groups": True,
                        "can_read_all_group_messages": False,
                        "supports_inline_queries": False,
                    },
                },
                200,
            )
        if method == "sendMessage":
            self._message_seq += 1
            chat_id = payload.get("chat_id")
            record = {
                "method": "sendMessage",
                "chat_id": str(chat_id),
                "text": payload.get("text"),
                "thread_id": payload.get("message_thread_id"),
                "reply_markup": payload.get("reply_markup"),
                "message_id": self._message_seq,
            }
            self._sent.append(record)
            return (
                {
                    "ok": True,
                    "result": {
                        "message_id": self._message_seq,
                        "date": int(time.time()),
                        "chat": {
                            "id": int(chat_id) if str(chat_id).isdigit() else chat_id,
                            "type": "private",
                        },
                        "text": payload.get("text") or "",
                    },
                },
                200,
            )
        if method == "sendDocument":
            self._message_seq += 1
            chat_id = payload.get("chat_id")
            doc = payload.get("document")
            filename = getattr(doc, "filename", None) or str(doc or "file")
            record = {
                "method": "sendDocument",
                "chat_id": str(chat_id),
                "filename": filename,
                "caption": payload.get("caption"),
                "thread_id": payload.get("message_thread_id"),
                "message_id": self._message_seq,
            }
            self._sent.append(record)
            return (
                {
                    "ok": True,
                    "result": {
                        "message_id": self._message_seq,
                        "date": int(time.time()),
                        "chat": {
                            "id": int(chat_id) if str(chat_id).isdigit() else chat_id,
                            "type": "private",
                        },
                        "document": {"file_name": filename},
                    },
                },
                200,
            )
        if method == "editMessageText":
            record = {
                "method": "editMessageText",
                "chat_id": str(payload.get("chat_id")),
                "message_id": payload.get("message_id"),
                "text": payload.get("text"),
                "reply_markup": payload.get("reply_markup"),
            }
            self._sent.append(record)
            return (
                {
                    "ok": True,
                    "result": {
                        "message_id": payload.get("message_id"),
                        "text": payload.get("text") or "",
                    },
                },
                200,
            )
        if method == "answerCallbackQuery":
            self._sent.append(
                {
                    "method": "answerCallbackQuery",
                    "callback_query_id": payload.get("callback_query_id"),
                    "text": payload.get("text"),
                    "show_alert": payload.get("show_alert"),
                }
            )
            return {"ok": True, "result": True}, 200
        if method in _BENIGN_METHODS:
            return {"ok": True, "result": True}, 200
        self.unknown_methods.append(method)
        return {
            "ok": False,
            "error_code": 404,
            "description": f"unknown method {method}",
        }, 404

    async def get_updates(self, payload: dict) -> dict:
        """The long-poll: hold the request until an update exists or the caller's timeout ends."""
        offset = payload.get("offset")
        limit = int(payload.get("limit") or 100)
        timeout = float(payload.get("timeout") or 0)
        self.update_offsets.append(offset)
        deadline = time.monotonic() + min(max(timeout, 0.0), 30.0)
        while True:
            if self._closing:
                return {"ok": True, "result": []}
            if offset is not None and int(offset) < 0:
                # Telegram semantics for offset=-1 (drop_pending_updates): the newest one, if any.
                return {"ok": True, "result": self._updates[-1:] if self._updates else []}
            pending = [
                u
                for u in self._updates
                if offset is None or int(u["update_id"]) >= int(offset)
            ]
            if pending:
                self.updates_served += len(pending[:limit])
                return {"ok": True, "result": pending[:limit]}
            if timeout <= 0 or time.monotonic() >= deadline:
                return {"ok": True, "result": []}
            await asyncio.sleep(0.05)


class FakeTelegramThread:
    """FakeTelegram served from its own thread + event loop.

    Why this exists: the channel-surface routes are driven from a SYNCHRONOUS test client that
    blocks the loop the test itself runs on. A fake sharing that loop would never get to answer
    the app's own getMe/probe call — a self-deadlock that looks exactly like a network hang. So
    the harness owns its loop, and only plain data crosses the boundary.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.fake = FakeTelegram(host=host, port=port)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None

    # -- lifecycle -------------------------------------------------------------
    def start(self) -> "FakeTelegramThread":
        self._loop = asyncio.new_event_loop()

        async def _boot() -> None:
            self._loop.create_task(self.fake.start())
            while self.fake.port == 0:  # wait until the ephemeral port is resolved
                await asyncio.sleep(0.01)

        def _run() -> None:
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(_boot())
            self._loop.run_forever()

        self._thread = threading.Thread(target=_run, name="fake-telegram", daemon=True)
        self._thread.start()
        while self.fake.port == 0:
            time.sleep(0.005)
        return self

    def stop(self) -> None:
        if self._loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(self.fake.stop(), self._loop).result(timeout=5)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._loop = None
        self._thread = None

    def __enter__(self) -> "FakeTelegramThread":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # -- the surface tests actually drive --------------------------------------
    @property
    def api_url(self) -> str:
        return self.fake.api_url

    @property
    def port(self) -> int:
        return self.fake.port

    def inbound(self, text: str, **kwargs) -> int:
        loop = self._loop
        assert loop is not None, "start() the harness first"
        return asyncio.run_coroutine_threadsafe(
            self.fake.inbound(text, **kwargs), loop
        ).result(timeout=15)

    def inbound_callback_query(self, data: str, **kwargs) -> int:
        loop = self._loop
        assert loop is not None, "start() the harness first"
        return asyncio.run_coroutine_threadsafe(
            self.fake.inbound_callback_query(data, **kwargs), loop
        ).result(timeout=15)

    def outbound(self) -> list[dict]:
        return self.fake.outbound()

    def calls(self) -> list[str]:
        return self.fake.calls()

    def reset(self) -> None:
        loop = self._loop
        assert loop is not None
        asyncio.run_coroutine_threadsafe(self.fake.reset(), loop).result(timeout=15)


__all__ = ["FakeTelegram", "FakeTelegramThread", "BOT_ID", "BOT_USERNAME"]
