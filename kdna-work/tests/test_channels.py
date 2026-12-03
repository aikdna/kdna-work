"""渠道面 2026-09-20 — the channel surface's contract, without a network or a GUI.

The point of this file is the ONE thing the design warns about: the desktop page and
``kdna-work-home channels …`` must not grow a second copy of the channel logic. So these tests
assert the *derivation* — the list, the required fields, the instructions and the error reasons
all come out of `coworker/connectors/descriptors.py`, and the two surfaces read the same module.

Real round trips (a real adapter, a real sender, a real inbox delivery) live in
`tests/test_channels_e2e.py`, driven by the in-process FakeTelegram double.
"""

from __future__ import annotations

import http.server
import json
import sys
import tempfile
import threading
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType

import httpx
import pytest
from fastapi.testclient import TestClient

from coworker.connectors import channels
from coworker.connectors.config import ConnectorSettings
from coworker.connectors.descriptors import list_descriptors
from coworker.connectors.fake import FakeAdapter
from coworker.connectors.gateway import Gateway
from coworker.home import cli as home_cli
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.secrets import SecretStore
from coworker.server import create_app
from coworker.server.manager import SessionManager

#: A Bot API address that cannot answer (reserved TLD + a closed loopback port). What comes
#: back differs by machine — a refused connection, a dropped one, or a local proxy answering
#: for the dead port — so the tests below assert a NAMED red reason, not one specific string.
DEAD_API = "http://api.invalid-for-tests.invalid/bot"
DEAD_PORT_API = "http://127.0.0.1:9/bot"


class ScriptedProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


def _secrets(tmp_path) -> SecretStore:
    return SecretStore(tmp_path / "secrets.json")


def _row(catalog: dict, name: str) -> dict:
    return next(c for c in catalog["channels"] if c["name"] == name)


class _ScriptedTelegram:
    """A loopback Bot API that answers ONE scripted shape — for the REAL failure shapes.

    渠道面 2026-09-20 第二单: the point of these cases is that the surface is fed what Telegram
    actually sends (HTTP status + body), not the kinder shape the in-process double used to
    invent. No network, no token: a loopback socket with a canned answer.
    """

    def __init__(self, status: int, body: str, content_type: str = "application/json"):
        self.status = status
        self.body = body
        self.content_type = content_type
        self.server: http.server.ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def __enter__(self) -> str:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)  # drain the body so HTTP/1.1 stays in sync
                raw = outer.body.encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", outer.content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = _answer
            do_POST = _answer

            def log_message(self, *args) -> None:  # silence the test output
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return f"http://127.0.0.1:{self.server.server_address[1]}/bot"

    def __exit__(self, *exc) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()


def _armed(token: str = "123456:AAFakeToken") -> SecretStore:
    """A SecretStore with one telegram token, no network in it."""
    secrets = SecretStore(Path(tempfile.mkdtemp()) / "secrets.json")
    secrets.put("telegram:default", {"type": "token", "bot_token": token})
    return secrets


# -- the catalog is DERIVED, not declared --------------------------------------
def test_catalog_is_generated_from_the_descriptors(tmp_path):
    catalog = channels.channel_catalog(_secrets(tmp_path))
    expected = [
        d.name
        for d in list_descriptors()
        if d.channels and d.two_way and not d.experimental and d.available
    ]
    assert [c["name"] for c in catalog["channels"]] == expected
    # Today's truth, stated so a silent change to the channel set is a test failure.
    assert expected == ["telegram", "slack", "feishu"]


def test_no_descriptor_promises_a_one_way_channel():
    """`channels=True` + `two_way=False` would be a lie that this surface filters out silently.

    If this ever fires, the fix is to give that connector real inbound capability (or drop
    `channels=True`) — not to keep filtering it here.
    """
    assert [d.name for d in list_descriptors() if d.channels and not d.two_way] == []


def test_unsupported_rows_are_honest_and_buttonless(tmp_path):
    catalog = channels.channel_catalog(_secrets(tmp_path))
    supported_names = {c["name"] for c in catalog["channels"]}
    rows = {r["name"]: r for r in catalog["unsupported"]}
    # Feishu is now a supported two-way channel (not in unsupported).
    assert "feishu" in supported_names
    assert "feishu" not in rows
    # The remaining names a user will look for, each with a reason — and nothing a button could be
    # rendered from (no fields, no instructions).
    assert set(rows) == {"wecom", "email", "discord", "whatsapp"}
    for row in rows.values():
        assert row["reason"] in channels.REASONS
        assert row["reason_text"] == channels.REASONS[row["reason"]]
        assert "fields" not in row and "instructions" not in row and "required_fields" not in row
    # Connectors we DO have but that cannot hold a conversation say exactly that…
    assert rows["email"]["reason"] == "one_way" and rows["email"]["has_entry"] is True
    assert rows["discord"]["reason"] == "one_way"
    assert rows["whatsapp"]["reason"] == "one_way"
    # …and ones we have nothing for say that instead of pretending.
    assert rows["wecom"]["reason"] == "not_supported" and rows["wecom"]["has_entry"] is False


# -- the wizard's shape ---------------------------------------------------------
def test_telegram_is_one_field_three_lines_and_one_link(tmp_path):
    row = _row(channels.channel_catalog(_secrets(tmp_path)), "telegram")
    assert [f["key"] for f in row["required_fields"]] == ["bot_token"]
    # Advanced items are FOLDED, not deleted — optional proxy_url + allowed_users stay available.
    assert [f["key"] for f in row["optional_fields"]] == ["proxy_url", "allowed_users"]
    assert all(f.get("advanced") for f in row["optional_fields"])
    assert len(row["instructions"]) == 3, row["instructions"]
    assert row["setup_url"] == "https://t.me/BotFather"
    assert row["docs"] == "docs/channels/telegram.md"
    assert row["inbound_ready"] is True
    assert row["transport_mode"] == "long_polling"
    assert row["requires_public_ip"] is False
    assert row["dm_policy"] == "pairing"
    assert row["soul_policy"] == "local_soul"
    assert row["allow_soul_extraction"] is False


def test_slack_needs_two_fields_and_keeps_its_fold(tmp_path):
    row = _row(channels.channel_catalog(_secrets(tmp_path)), "slack")
    assert [f["key"] for f in row["required_fields"]] == ["bot_token", "app_token"]
    assert [f["key"] for f in row["optional_fields"]] == ["allowed_users"]
    assert row["setup_url"] == "https://api.slack.com/apps"
    assert row["docs"] == "docs/channels/slack.md"


def test_rows_start_disconnected_with_no_fake_green(tmp_path):
    catalog = channels.channel_catalog(_secrets(tmp_path))
    for row in catalog["channels"]:
        assert row["connected"] is False
        assert row["status"] == "disconnected"
        assert row["identity"] == ""
        assert row["contact"] is None


async def test_saved_telegram_row_reflects_start_stop_and_explicitly_disabled(tmp_path, monkeypatch):
    package = ModuleType("telegram")
    package.__spec__ = ModuleSpec("telegram", loader=None, is_package=True)
    monkeypatch.setitem(sys.modules, "telegram", package)
    secrets = _secrets(tmp_path)
    stored = {"bot_token": "SYNTHETIC-TOKEN", "account": "@saved_bot"}
    secrets.put("telegram:default", stored)
    secrets.put(channels._PROBE_KEY, {"telegram": {"ok": True}})
    gateway = Gateway(secrets=secrets, settings={"telegram": ConnectorSettings("telegram", enabled=True)})
    adapter = FakeAdapter()
    adapter.platform = "telegram"
    gateway.register(adapter)

    def row():
        return _row(channels.channel_catalog(secrets, gateway=gateway), "telegram")

    assert row()["status"] == "disconnected"
    assert row()["configured"] and row()["status_reason"] == "inbound_not_listening"
    assert await gateway.start() == ["telegram"]
    assert row()["connected"] and row()["status"] == "connected"
    await gateway.stop()
    assert row()["connected"] is False and row()["identity"] == "@saved_bot"
    stored["enabled"] = False
    secrets.put("telegram:default", stored)
    gateway.settings["telegram"].enabled = False
    assert await gateway.start() == []
    assert row()["configured"] and row()["status"] == "disconnected"
    assert secrets.get("telegram:default") == stored


# -- the probe names its failures ------------------------------------------------
def test_classify_failure_names_the_three_cases_the_design_asks_for():
    assert channels.classify_failure("Unauthorized") == "invalid_token"
    assert channels.classify_failure("invalid_auth") == "invalid_token"
    assert channels.classify_failure("token_revoked") == "invalid_token"
    assert channels.classify_failure("missing_scope") == "missing_permission"
    assert channels.classify_failure("not_allowed_token_type") == "missing_permission"
    assert channels.classify_failure("[Errno 61] Connection refused") == "unreachable"
    assert channels.classify_failure("nodename nor servname provided") == "unreachable"
    # Nothing recognizable is NEVER blamed on the network.
    assert channels.classify_failure("") == "unknown"
    assert channels.classify_failure("weird") == "unknown"


def test_probe_without_a_credential_is_red_not_green(tmp_path):
    result = channels.probe(_secrets(tmp_path), "telegram")
    assert result["ok"] is False and result["reason"] == "not_connected"
    assert result["identity"] == "" and result["message"] == channels.REASONS["not_connected"]


# -- 第二单: the failures are named from the shape the REAL API has -------------------------
#: The exact answer api.telegram.org gives for a bot token that is not shaped like one
#: (`bad-token`): the router never matches `/bot<token>/…`, so it is a plain 404 of the API's
#: own error format. This is the shape that used to come out as "unknown" (第一单 only ever saw
#: the double's kinder 401).
TELEGRAM_BAD_TOKEN_404 = (
    404,
    '{"ok":false,"error_code":404,"description":"Not Found"}',
)
TELEGRAM_UNKNOWN_TOKEN_401 = (
    401,
    '{"ok":false,"error_code":401,"description":"Unauthorized"}',
)
TELEGRAM_NO_PERMISSION_403 = (
    403,
    '{"ok":false,"error_code":403,"description":"Forbidden: bot is not a member of the chat"}',
)


def test_classify_failure_uses_the_real_api_shapes():
    """Every named class comes from what the service ACTUALLY sends (第二单 requirement a/b)."""
    # a. Telegram's bad-token 404 — the case the real API path reported as "unknown".
    assert (
        channels.classify_failure("Not Found", status=404, code="404") == "invalid_token"
    )
    # b. the other shapes, one each: 401, 403, timeout, and a reply that is not this service.
    assert (
        channels.classify_failure("Unauthorized", status=401, code="401") == "invalid_token"
    )
    assert channels.classify_failure("invalid_auth", status=200) == "invalid_token"
    assert channels.classify_failure("token_revoked") == "invalid_token"
    assert (
        channels.classify_failure("Forbidden: bot is not a member of the chat", status=403)
        == "missing_permission"
    )
    assert channels.classify_failure("missing_scope") == "missing_permission"
    assert channels.classify_failure("not_in_channel") == "missing_permission"
    # ...the request itself never landed: DNS, refused connection, timeout.
    assert channels.classify_failure("httpx.ConnectError: [Errno 61] Connection refused") == (
        "unreachable"
    )
    assert channels.classify_failure("httpx.ReadTimeout: timed out") == "unreachable"
    assert channels.classify_failure("nodename nor servname provided") == "unreachable"
    assert channels.classify_failure("", kind="transport") == "unreachable"
    # ...something answered that is not the service: a proxy, a captive portal, an HTML page.
    assert (
        channels.classify_failure("JSONDecodeError: Expecting value: line 1 column 1")
        == "bad_response"
    )
    assert channels.classify_failure("", kind="not_json", status=200) == "bad_response"
    assert channels.classify_failure("HTML login page from the proxy") == "bad_response"
    # ...and "unknown" is ONLY the fallback, with the status it actually got.
    assert channels.classify_failure("weird") == "unknown"
    assert channels.classify_failure("", status=500) == "unknown"
    assert channels.reason_text("unknown", status=500) == (
        "the service answered HTTP 500 with no readable reason — try again; if it keeps "
        "failing, check the service's status"
    )
    assert "without an HTTP answer" in channels.reason_text("unknown")


def test_probe_names_telegrams_real_404_and_never_headlines_the_body(monkeypatch):
    """The real bad-token path: named cause + a next step, with "Not Found" kept OUT of it."""
    secrets = _armed()
    with _ScriptedTelegram(*TELEGRAM_BAD_TOKEN_404) as base:
        monkeypatch.setenv("TELEGRAM_API_URL", base)
        result = channels.probe(secrets, "telegram")
    assert result["ok"] is False
    assert result["reason"] == "invalid_token"
    assert result["status"] == 404 and result["code"] == "404"
    # 下一步, in the message itself…
    assert "BotFather" in result["message"]
    assert "revoked" in result["message"]
    # …and the provider's own prose only as the raw line kept for support.
    assert "Not Found" not in result["message"]
    assert result["detail"] == "Not Found"
    # The light reads the SAME verdict (one chain, one classification).
    row = _row(channels.channel_catalog(secrets), "telegram")
    assert row["status_reason"] == "invalid_token"
    assert row["status_http"] == 404
    assert row["status"] == "needs_reauth"


def test_probe_names_401_403_and_a_non_service_response(monkeypatch):
    cases = [
        (TELEGRAM_UNKNOWN_TOKEN_401, "invalid_token", 401),
        (TELEGRAM_NO_PERMISSION_403, "missing_permission", 403),
        ((200, "<html><body>Sign in to the network</body></html>", "text/html"), "bad_response", 200),
        ((500, '{"ok":false}', "application/json"), "unknown", 500),
    ]
    for shape, expected, status in cases:
        with _ScriptedTelegram(*shape) as base:
            monkeypatch.setenv("TELEGRAM_API_URL", base)
            result = channels.probe(_armed(), "telegram")
        assert result["reason"] == expected, (shape, result)
        assert result["status"] == status, (shape, result)
        assert result["message"], "a named failure always gets a sentence"
        assert result["message"] == channels.reason_text(
            expected, where="https://t.me/BotFather", status=status
        )
    # the fallback says which status it got instead of shrugging
    assert "HTTP 500" in channels.reason_text("unknown", status=500)


def test_probe_names_a_timeout_as_unreachable(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(httpx, "get", _boom)
    result = channels.probe(_armed(), "telegram")
    assert result["reason"] == "unreachable"
    assert result["status"] is None
    assert "connection" in result["message"]


def test_a_send_failure_uses_the_same_classifier(monkeypatch):
    """A revoked token that stops a SEND is an invalid_token, not a nameless send_failed."""
    import coworker.connectors.tools as connector_tools
    from coworker.connectors.base import SendResult

    secrets = _armed()
    secrets.put(
        "telegram:default",
        {
            "type": "token",
            "bot_token": "123456:AAFakeToken",
            "learned_users": {"777": {"target": "telegram:555", "name": "Alice"}},
        },
    )

    def _refused(token, chat_id, text, thread_id=None):
        return SendResult(
            False,
            error="Forbidden: bot was blocked by the user",
            status=403,
            code="403",
        )

    monkeypatch.setattr(connector_tools, "DEFAULT_SENDERS", {"telegram": _refused})
    result = channels.test_message(secrets, "telegram")
    assert result["ok"] is False
    assert result["reason"] == "missing_permission"
    assert result["status"] == 403
    assert result["message"] == channels.reason_text("missing_permission", status=403)

    # An unrecognizable send failure stays the send's own reason — never the network's.
    def _mute(token, chat_id, text, thread_id=None):
        return SendResult(False, error="telegram send failed", status=200)

    monkeypatch.setattr(connector_tools, "DEFAULT_SENDERS", {"telegram": _mute})
    assert channels.test_message(secrets, "telegram")["reason"] == "send_failed"


def test_probe_reports_unreachable_and_marks_the_light_needs_reauth(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_URL", DEAD_API)
    secrets = _secrets(tmp_path)
    secrets.put("telegram:default", {"type": "token", "bot_token": "123456:AAFakeToken"})
    result = channels.probe(secrets, "telegram")
    # A network-level red — named, and never a green light.
    assert result["ok"] is False
    assert result["reason"] in {"unreachable", "bad_response"}
    assert result["message"] == channels.REASONS[result["reason"]]
    row = _row(channels.channel_catalog(secrets), "telegram")
    assert row["configured"] is True  # the credential is there…
    assert row["connected"] is False  # …with no live listener in this process
    assert row["status"] == "needs_reauth"  # …and the last REAL check said no
    assert row["status_reason"] == result["reason"]


def test_probe_error_text_never_carries_the_credential(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_URL", DEAD_PORT_API)
    token = "123456789:AAFakeTokenValueThatMustNotLeak"
    secrets = _secrets(tmp_path)
    secrets.put("telegram:default", {"type": "token", "bot_token": token})
    result = channels.probe(secrets, "telegram")
    assert token not in json.dumps(result)
    assert "AAFakeTokenValueThatMustNotLeak" not in json.dumps(result)
    # The scrubber also knows the shapes, for text we did not build ourselves.
    assert "123456789:AAFake" not in channels.redact(
        f"GET https://api.telegram.org/bot{token}/getMe"
    )
    assert "xoxb-secret-part" not in channels.redact("failed: xoxb-secret-part-1234567890")


def test_probe_and_test_message_refuse_non_channels(tmp_path):
    secrets = _secrets(tmp_path)
    assert channels.probe(secrets, "notion")["reason"] == "not_a_channel"
    assert channels.test_message(secrets, "github")["reason"] == "not_a_channel"
    assert channels.add(secrets, "email", {})["ok"] is False
    assert channels.remove(secrets, "email")["ok"] is False


def test_outbound_only_test_message_needs_a_saved_contact(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_URL", DEAD_API)
    secrets = _secrets(tmp_path)
    secrets.put("telegram:default", {"type": "token", "bot_token": "1:2"})
    result = channels.test_message(secrets, "telegram")
    assert result["ok"] is False and result["reason"] == "no_outbound_contact"


# -- the HTTP surface is the same shape -------------------------------------------
def test_http_channel_surface_serves_the_same_catalog(tmp_path):
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    client = TestClient(create_app(mgr))
    local = channels.channel_catalog(mgr.secrets)
    served = client.get("/v1/channels").json()
    assert [c["name"] for c in served["channels"]] == [c["name"] for c in local["channels"]]
    assert [r["name"] for r in served["unsupported"]] == [
        r["name"] for r in local["unsupported"]
    ]
    assert client.post("/v1/channels/telegram/probe").json()["reason"] == "not_connected"
    assert client.post("/v1/channels/notion/probe").json()["reason"] == "not_a_channel"
    assert (
        client.post("/v1/channels/telegram/test-message", json={}).json()["reason"]
        == "not_connected"
    )


def test_the_cli_surface_is_the_same_module():
    """Structural guard: `kdna-work-home channels` may not grow its own channel implementation."""
    assert home_cli._channels() is channels
    assert home_cli._channel_required_fields("telegram")[0].key == "bot_token"
    assert home_cli._channels().channel_names() == channels.channel_names()


# -- the CLI, from a terminal ----------------------------------------------------
def test_cli_channels_list_shows_channels_and_the_honest_gaps(tmp_path, capsys):
    code = home_cli.main(["channels", "list", "--state-dir", str(tmp_path / "state")])
    out = capsys.readouterr().out
    assert code == 0
    assert "Telegram" in out and "Slack" in out and "Feishu" in out
    assert "⌀" in out and "企业微信" in out and "邮件" in out
    # tools never appear on this surface
    assert "Notion" not in out and "Jira" not in out and "GitHub" not in out
    print(out)


def test_cli_channels_list_json_is_the_surface_payload(tmp_path, capsys):
    code = home_cli.main(
        ["channels", "list", "--json", "--state-dir", str(tmp_path / "state")]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [c["name"] for c in payload["channels"]] == ["telegram", "slack", "feishu"]


def test_cli_channels_refuses_what_is_not_a_channel(tmp_path, capsys):
    state = str(tmp_path / "state")
    assert home_cli.main(["channels", "add", "wecom", "--token", "x", "--state-dir", state]) == 2
    assert home_cli.main(["channels", "probe", "email", "--state-dir", state]) == 2
    assert home_cli.main(["channels", "remove", "discord", "--state-dir", state]) == 2
    out = capsys.readouterr().out
    assert "not a two-way channel" in out


def test_cli_channels_add_demands_the_descriptor_fields(tmp_path, capsys, monkeypatch):
    state = str(tmp_path / "state")
    monkeypatch.setenv("TELEGRAM_API_URL", DEAD_API)
    # No token at all → refused as bad input (there is no terminal to prompt on here).
    assert home_cli.main(["channels", "add", "telegram", "--state-dir", state]) == 2
    assert "--bot-token is required" in capsys.readouterr().out
    # A token the service cannot be reached for → a REFUSAL with a named reason, never "ok".
    assert (
        home_cli.main(
            ["channels", "add", "telegram", "--token", "123:abc", "--state-dir", state]
        )
        == 4
    )
    assert "unreachable" in capsys.readouterr().out
    # `--token` is only the alias for a ONE-field channel; Slack must use its own two flags.
    assert home_cli.main(["channels", "add", "slack", "--token", "x", "--state-dir", state]) == 2
    assert "--bot-token" in capsys.readouterr().out


def test_cli_channels_probe_reports_the_named_failure(tmp_path, capsys, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("TELEGRAM_API_URL", DEAD_API)
    SecretStore(state / "secrets.json").put(
        "telegram:default", {"type": "token", "bot_token": "123:abc"}
    )
    code = home_cli.main(["channels", "probe", "telegram", "--state-dir", str(state)])
    out = capsys.readouterr().out
    assert code == 4
    assert "FAILED [unreachable]" in out


def test_cli_channels_remove_clears_the_probe_state(tmp_path, capsys):
    state = tmp_path / "state"
    secrets = SecretStore(state / "secrets.json")
    secrets.put("telegram:default", {"type": "token", "bot_token": "123:abc"})
    secrets.put(
        channels._PROBE_KEY, {"telegram": {"ok": False, "reason": "unreachable", "at": "x"}}
    )
    code = home_cli.main(["channels", "remove", "telegram", "--state-dir", str(state)])
    assert code == 0
    assert "disconnected" in capsys.readouterr().out
    assert "telegram" not in (secrets.get(channels._PROBE_KEY) or {})


# -- first-contact learning: the security semantics ------------------------------
def _event(platform="telegram", *, user_id="777", chat_type="dm", text="hi", chat_id="555"):
    from coworker.connectors.base import MessageEvent, SessionSource

    return MessageEvent(
        text=text,
        source=SessionSource(
            platform=platform, chat_id=chat_id, user_id=user_id, chat_type=chat_type
        ),
    )


def _connected_telegram(mgr):
    mgr.secrets.put("telegram:default", {"type": "token", "bot_token": "1:2", "enabled": True})


async def test_learning_records_the_first_private_sender_once(tmp_path):
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    _connected_telegram(mgr)

    # Default policy is "pairing" — unknown DM senders are NEVER silently auto-trusted.
    assert (
        await mgr._learn_first_contact(
            _event(user_id="777", chat_type="dm", chat_id="555")
        )
        is False
    )

    # Explicit legacy opt-in (`dm_policy="first_dm"`) preserves single-shot first-contact learning.
    assert mgr.set_channel_policy("telegram", dm_policy="first_dm")["ok"] is True
    learned = await mgr._learn_first_contact(
        _event(user_id="777", chat_type="dm", chat_id="555")
    )
    assert learned is True
    profile = mgr.secrets.get("telegram:default")
    assert profile["allowed_users"] == ["777"]
    assert profile["learned_users"]["777"]["via"] == "first private message"
    assert profile["learned_users"]["777"]["target"] == "telegram:555"

    # A second stranger is NOT learned — the list already has an owner.
    assert await mgr._learn_first_contact(_event(user_id="888", chat_id="999")) is False
    assert mgr.secrets.get("telegram:default")["allowed_users"] == ["777"]

    # Even after the owner revokes everyone, learning does not re-open: the channel has had its
    # first contact, and from then on the allow-list is the owner's to edit by hand.
    mgr.disallow_user("telegram", "777")
    assert mgr.secrets.get("telegram:default")["allowed_users"] == []
    assert await mgr._learn_first_contact(_event(user_id="888", chat_id="999")) is False


async def test_learning_ignores_groups_relays_and_other_connectors(tmp_path):
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    _connected_telegram(mgr)
    mgr.set_channel_policy("telegram", dm_policy="first_dm")
    # A group message is not a way to claim the bot.
    assert await mgr._learn_first_contact(_event(chat_type="group")) is False
    assert mgr.secrets.get("telegram:default").get("allowed_users") in (None, [])
    # A managed relay install authorizes through the installer's OAuth identity, never this way.
    mgr.secrets.put("telegram:default", {"type": "token", "mode": "relay", "dm_policy": "first_dm"})
    assert await mgr._learn_first_contact(_event()) is False
    # A connector with no channel semantics (Notion) has no first-contact path either.
    mgr.secrets.put("notion:default", {"type": "token", "token": "n", "dm_policy": "first_dm"})
    assert await mgr._learn_first_contact(_event(platform="notion")) is False
    # No user id → nothing to learn.
    assert await mgr._learn_first_contact(_event(user_id="")) is False
