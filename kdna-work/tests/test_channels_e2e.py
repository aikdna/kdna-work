"""渠道面 2026-09-20 — the Telegram round trip, end to end, in an isolated harness.

What runs here is the REAL chain, against the in-process FakeTelegram double instead of
Telegram (no account, no token, no network — `TELEGRAM_API_URL` is the one switch):

    the real TelegramAdapter (python-telegram-bot long polling)
      → the real Gateway allow-list gate
      → first-contact learning (the auto-learned allowed user)
      → the real inbox delivery into the designated session
      → the real `send_message` tool + the real stateless sender (sendMessage)
      → the real channel surface HTTP routes (connect / probe / test-message / remove)

The four legs the owner asked to see are asserted, in order:

1. connect with ONE field → the light goes green on a real `getMe` answer;
2. the surface's probe → identity, from a real API call;
3. a message the user really sends → learned as the only allowed user → it appears in the
   desktop's inbox session with its resolved source;
4. the surface's 试聊 → the channel really receives it; the user replies; the desktop replies
   through `send_message` → the channel really receives THAT.

Negative controls (the ones the receipt has to show going red → green):

* a token the service refuses → probe FAILED [invalid_token];
* a token without permission → probe FAILED [missing_permission];
* disconnecting → probe FAILED [not_connected] and the channel row reads disconnected;
* a stranger (or a group message) while an owner exists → PARKED, not learned.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.connectors import channels
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.server import create_app
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord
from coworker.testing.fake_telegram import FakeTelegramThread

TOKEN = "TESTTOKEN-123"
CHAT = "555"
USER = "777"
USER_NAME = "Alice"
SID = "inbox-telegram"

ALERT = "hello from telegram"
FIRST_REPLY = "Alice — I'm connected and listening."
USER_REPLY = "so what's on my plate today?"
DESKTOP_REPLY = "Two things are waiting for you in the inbox."


class E2EProvider(ProviderClient):
    """Queued turns, and a record of what the provider was asked — no model, no network.

    The queue is scripted; anything past it answers with a plain sentence, so a turn the script
    did not anticipate shows up as an obvious "done" instead of crashing the background turn.
    """

    def __init__(self, turns):
        self._turns = list(turns)
        self.calls: list[list[dict]] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append([dict(m) for m in messages])
        return self._turns.pop(0) if self._turns else _text("Done.")

    def capabilities(self, model):
        return ModelCapabilities()


def _tool(name, args, call_id):
    return AssistantTurn(tool_calls=[ToolCall(id=call_id, name=name, arguments=args)])


def _text(text):
    return AssistantTurn(text=text, finish_reason="stop")


async def _wait_until(predicate, *, timeout: float = 15.0, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    value = predicate()
    while not value and time.monotonic() < deadline:
        await asyncio.sleep(interval)
        value = predicate()
    return value


async def _assert_reply_was_auto_allowed(mgr, sid=SID, *, target=f"telegram:{CHAT}"):
    """第 55 回合：**私聊里回给本回合发起人本人** ⇒ 按"写"处理（默认档自动）。

    这里是**私聊**（`chat_type="private"` ⇒ `kind="dm"`）、reply 的 target 就是发起人那条消息所在的
    对话（`telegram:555`）⇒ **不再走一张卡**，而是走 `reply_to_origin.py` 那一格自动放行，
    并且**必须留账**（`reply_to_origin_allowed`，带 connector／channel_id／sender_id／target）。
    红线① 不受影响：**非私聊／非本人／别的对话**照旧逐条（见 `tests/test_w55_reply_to_origin.py`）。
    """
    assert not [
        item for item in mgr.inbox.pending(sid) if item.kind == "approval"
    ], "私聊回给本人不该再产生审批卡"
    rows = await _wait_until(
        lambda: [
            row for row in mgr.list_audit(limit=400, session_id=sid)
            if row.get("stage") == "reply_to_origin_allowed"
        ]
    )
    assert rows, "自动放行必须留账（W21 §4）"
    assert f'"target": "{target}"' in str(rows[0].get("result_preview") or ""), rows[0]
    return rows[0]


def _telegram(client: TestClient) -> dict:
    payload = client.get("/v1/channels").json()
    return next(c for c in payload["channels"] if c["name"] == "telegram")


@pytest.fixture
def fake_telegram(monkeypatch):
    """A running FakeTelegram on its OWN thread; `TELEGRAM_API_URL` points at it for the test.

    Its own loop, not the test's: the surface is driven through a synchronous TestClient, which
    blocks the test loop — a fake sharing it would never answer the app's probe (self-deadlock).
    """
    fake = FakeTelegramThread().start()
    monkeypatch.setenv("TELEGRAM_API_URL", fake.api_url)
    try:
        yield fake
    finally:
        fake.stop()


def _manager(tmp_path, provider) -> SessionManager:
    mgr = SessionManager(workspace=tmp_path, provider=provider)
    mgr.session_store.save(
        SessionRecord(
            session_id=SID,
            workspace=str(tmp_path),
            model="gpt-5.5",
            mode="interactive",
            agent="cowork",
        )
    )
    # 默认零决策: the DEFAULT inbox target is the designated session — the channel surface never
    # asks the user to pick one (the advanced binding block stays folded on the connector page).
    mgr.set_dm_session(SID)
    # Name the session up front: with a title present the manager's auto-title pass stays out of
    # the way, so the scripted provider's turns belong to the channel conversation and nothing else.
    mgr.session_store.rename(SID, "Telegram inbox")
    return mgr


def test_saved_telegram_profile_polls_and_sends_without_python_telegram_bot(
    fake_telegram, tmp_path, monkeypatch
):
    """Pure-httpx Telegram works two-way even when LGPL `python-telegram-bot` is absent (DMG builds)."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setitem(sys.modules, "telegram", None)
    mgr = _manager(tmp_path, E2EProvider([]))

    with TestClient(create_app(mgr)) as client:
        assert client.post(
            "/v1/channels/telegram/connect", json={"fields": {"bot_token": TOKEN}}
        ).json()["ok"]
        saved = mgr.secrets.get("telegram:default")
        saved["learned_users"] = {USER: {"name": USER_NAME, "target": f"telegram:{CHAT}"}}
        mgr.secrets.put("telegram:default", saved)
        row = _telegram(client)
        assert row["identity"] == "@fake_kdna_bot"
        assert row["inbound_ready"] is True
        assert row["transport_mode"] == "long_polling"
        assert row["requires_public_ip"] is False
        assert row["configured"] is True
        assert row["connected"] is True and row["status"] == "connected"
        probe = client.post("/v1/channels/telegram/probe").json()
        assert probe["ok"] and probe["transport"] == "listening"
        sent = client.post("/v1/channels/telegram/test-message", json={"text": "Pure httpx works"}).json()
        assert sent["ok"] and sent["target"] == f"telegram:{CHAT}"

    reopened = _manager(tmp_path, E2EProvider([]))
    with TestClient(create_app(reopened)) as client:
        row = _telegram(client)
        assert row["configured"] is True
        assert row["connected"] is True and row["contact"]["target"] == f"telegram:{CHAT}"
        assert reopened.secrets.get("telegram:default") == saved
    assert fake_telegram.calls().count("sendMessage") == 1
    assert "getUpdates" in fake_telegram.calls()


async def test_telegram_channel_round_trip(fake_telegram, tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setitem(sys.modules, "telegram", None)
    provider = E2EProvider(
        [
            _tool(
                "send_message",
                {"target": f"telegram:{CHAT}", "text": FIRST_REPLY},
                "call_1",
            ),
            _text("Told Alice what is waiting."),
            _tool(
                "send_message",
                {"target": f"telegram:{CHAT}", "text": DESKTOP_REPLY},
                "call_2",
            ),
            _text("Answered in Telegram."),
        ]
    )
    mgr = _manager(tmp_path, provider)

    with TestClient(create_app(mgr)) as client:
        # -- the surface before anything is connected: no fake green -------------------------
        row = _telegram(client)
        assert row["connected"] is False and row["status"] == "disconnected"
        assert [f["key"] for f in row["required_fields"]] == ["bot_token"]
        assert [f["key"] for f in row["optional_fields"]] == ["proxy_url", "allowed_users"]

        # -- (1) connect with ONE field ------------------------------------------------------
        connected = client.post(
            "/v1/channels/telegram/connect", json={"fields": {"bot_token": TOKEN}}
        ).json()
        assert connected == {"ok": True, "account": "@fake_kdna_bot"}, connected
        row = _telegram(client)
        assert row["connected"] is True
        assert row["inbound_ready"] is True
        assert row["identity"] == "@fake_kdna_bot"
        assert row["status"] == "connected"  # the connect path really called getMe

        # the pure-httpx inbound listener came up on hot-reload
        polling = await _wait_until(lambda: "getUpdates" in fake_telegram.calls())
        assert polling, fake_telegram.calls()
        engine = mgr.get_engine(SID)
        assert engine is not None
        assert "send_message" in {t["function"]["name"] for t in engine.registry.schemas()}
        send_meta = engine.registry.get("send_message").metadata
        assert engine.permissions.allow_tool_for_session("send_message", send_meta) is False, (
            "W28 红线①：外发不许被「一次授权」记住"
        )
        assert "send_message" not in engine.permissions.session_allow_tools

        # -- (2) the probe: a REAL API call, and the identity it answers with ------------------
        probe = client.post("/v1/channels/telegram/probe").json()
        assert probe["ok"] is True, probe
        assert probe["identity"] == "@fake_kdna_bot"
        assert probe["transport"] == "listening"
        assert "getMe" in fake_telegram.calls()

        # -- (3) 试聊 with nobody to talk to: refused BY NAME, not a mystery failure -----------
        early = client.post("/v1/channels/telegram/test-message", json={}).json()
        assert early["ok"] is False and early["reason"] == "no_contact"
        assert fake_telegram.outbound() == []

        # -- (4) unknown DM sender: parked + 8-char pairing code (NEVER auto-trusted!) ---------
        fake_telegram.inbound(
            ALERT, chat_id=CHAT, user_id=USER, name=USER_NAME, chat_type="private"
        )
        pending = await _wait_until(
            lambda: _telegram(client).get("pending_pairings") or []
        )
        assert pending, "unknown DM sender must generate a pending 8-char pairing code"
        pairing_code = pending[0]["code"]
        assert len(pairing_code) == 9 and pairing_code[4] == "-"
        assert pending[0]["sender_id"] == USER
        # Verify the bot replied ONCE with the pairing code and did NOT auto-trust yet
        pairing_reply = await _wait_until(
            lambda: [o for o in fake_telegram.outbound() if pairing_code in (o.get("text") or "")]
        )
        assert pairing_reply, fake_telegram.outbound()
        assert (mgr.secrets.get("telegram:default") or {}).get("allowed_users") in (None, [])

        # Owner approves the 8-char pairing code in KDNA Work Desktop -> allowlisted + delivered!
        approved = client.post(
            "/v1/channels/telegram/pairing/approve",
            json={"code": pairing_code, "deliver": True},
        ).json()
        assert approved == {"ok": True, "sender_id": USER, "delivered": True}, approved
        profile = mgr.secrets.get("telegram:default")
        assert profile["allowed_users"] == [USER]
        assert profile["learned_users"][USER]["via"] == "pairing"
        assert profile["learned_users"][USER]["target"] == f"telegram:{CHAT}"

        # the pairing approval also surfaced the contact on the channel row
        row = _telegram(client)
        assert row["pending_pairings"] == []
        assert row["contact"]["target"] == f"telegram:{CHAT}"
        assert row["contact"]["name"] == USER_NAME

        # …and the parked message landed in the desktop's inbox session, with its raw display source
        def _inbox_msgs():
            msgs = client.get(f"/v1/sessions/{SID}/messages").json()["messages"]
            return [m for m in msgs if m.get("role") == "user" and m.get("source")]

        inbox = await _wait_until(_inbox_msgs)
        assert inbox, "the channel message never reached the desktop session"
        src = inbox[0]["source"]
        assert src["connector"] == "telegram" and src["kind"] == "dm"
        assert src["sender_id"] == USER and src["sender_name"] == USER_NAME
        assert src["channel_id"] == CHAT and src["text"] == ALERT
        # the agent answered the first contact through the REAL sender
        await _assert_reply_was_auto_allowed(mgr)
        first_reply = await _wait_until(
            lambda: [o for o in fake_telegram.outbound() if o["text"] == FIRST_REPLY]
        )
        assert first_reply, fake_telegram.outbound()
        assert first_reply[0]["chat_id"] == CHAT

        # -- (5) 试聊 now really sends, into the conversation we paired ------------------------
        sent = client.post("/v1/channels/telegram/test-message", json={}).json()
        assert sent["ok"] is True, sent
        assert sent["target"] == f"telegram:{CHAT}"
        assert fake_telegram.outbound()[-1]["text"] == channels.DEFAULT_TEST_TEXT
        assert fake_telegram.outbound()[-1]["chat_id"] == CHAT

        # -- (6) the user replies in Telegram; the desktop sees it and replies back ------------
        fake_telegram.inbound(
            USER_REPLY, chat_id=CHAT, user_id=USER, name=USER_NAME, chat_type="private"
        )

        def _second_inbox():
            msgs = client.get(f"/v1/sessions/{SID}/messages").json()["messages"]
            return [
                m
                for m in msgs
                if m.get("role") == "user" and (m.get("source") or {}).get("text") == USER_REPLY
            ]

        second = await _wait_until(_second_inbox)
        assert second, "the user's reply never reached the desktop"
        await _assert_reply_was_auto_allowed(mgr)
        back = await _wait_until(
            lambda: [o for o in fake_telegram.outbound() if o["text"] == DESKTOP_REPLY]
        )
        assert back, fake_telegram.outbound()  # the desktop's reply is IN the channel
        # Outbound order: [pairing notice, FIRST_REPLY, DEFAULT_TEST_TEXT, DESKTOP_REPLY]
        sent_texts = [o["text"] for o in fake_telegram.outbound()]
        assert pairing_code in sent_texts[0]
        assert sent_texts[1:] == [
            FIRST_REPLY,
            channels.DEFAULT_TEST_TEXT,
            DESKTOP_REPLY,
        ]

        # -- negative control: a stranger while an owner exists is PARKED, never learned ------
        fake_telegram.inbound(
            "let me in", chat_id="999", user_id="888", name="Stranger", chat_type="private"
        )
        parked = await _wait_until(lambda: mgr.parked.list("telegram"))
        assert parked, "the stranger was not parked"
        assert parked[0]["user_id"] == "888"
        assert mgr.secrets.get("telegram:default")["allowed_users"] == [USER]

        # a GROUP message from an unknown sender is not a way to claim the bot either
        fake_telegram.inbound(
            "group hello", chat_id="1000", user_id="999", name="Grouper", chat_type="group"
        )
        await asyncio.sleep(0.5)
        assert mgr.secrets.get("telegram:default")["allowed_users"] == [USER]

        # -- negative control: a token the service refuses ------------------------------------
        assert client.post("/v1/channels/telegram/remove").json()["ok"] is True
        assert _telegram(client)["status"] == "disconnected"
        assert client.post("/v1/channels/telegram/probe").json()["reason"] == "not_connected"

        bad = client.post(
            "/v1/channels/telegram/connect", json={"fields": {"bot_token": "bad-token"}}
        ).json()
        assert bad["ok"] is False and bad["reason"] == "invalid_token"
        # The REAL shape (第二单): a malformed bot token is a 404 + "Not Found" on the
        # /bot<token>/… path, and the wire facts come back with the refusal.
        assert bad["error"] == "Not Found" and bad["status"] == 404
        assert "invalid_token" in bad["message"] or "rejected" in bad["message"]
        # A well-formed but unknown token is Telegram's other real answer: 401 Unauthorized.
        rev = client.post(
            "/v1/channels/telegram/connect", json={"fields": {"bot_token": "unauth-token"}}
        ).json()
        assert rev["ok"] is False and rev["reason"] == "invalid_token"
        assert rev["error"] == "Unauthorized" and rev["status"] == 401
        assert client.post("/v1/channels/telegram/probe").json()["reason"] == "not_connected"

        # …and one that answers but lacks permission is named differently
        noperm = client.post(
            "/v1/channels/telegram/connect", json={"fields": {"bot_token": "noperm-token"}}
        ).json()
        assert noperm["ok"] is False and noperm["reason"] == "missing_permission"

    await mgr.aclose()


async def test_probe_reports_the_fake_identity_from_the_cli(fake_telegram, tmp_path, monkeypatch):
    """The CLI can hold the same conversation: add → probe → list, all on the same descriptors."""
    from coworker.home import cli as home_cli

    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    code = home_cli.main(
        [
            "channels",
            "add",
            "telegram",
            "--token",
            TOKEN,
            "--state-dir",
            str(state),
            "--json",
        ]
    )
    assert code == 0
    assert home_cli.main(["channels", "probe", "telegram", "--state-dir", str(state)]) == 0

    # the CLI cannot answer for a channel it has no conversation handle for — it says so
    code = home_cli.main(
        ["channels", "test-message", "telegram", "--state-dir", str(state), "--json"]
    )
    assert code == 4

    # a red probe is a REFUSAL exit code, not a silent zero: point it at a refused token
    from coworker.secrets import SecretStore

    secrets = SecretStore(state / "secrets.json")
    profile = secrets.get("telegram:default")
    profile["bot_token"] = "bad-token"
    secrets.put("telegram:default", profile)
    assert home_cli.main(["channels", "probe", "telegram", "--state-dir", str(state)]) == 4
    assert home_cli.main(["channels", "remove", "telegram", "--state-dir", str(state)]) == 0
