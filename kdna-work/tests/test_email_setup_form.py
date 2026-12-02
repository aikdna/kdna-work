"""邮件向导 2026-09-20 第二单（设计 §4.4）—— 7 字段 → 1 步，and the honesty that comes with it.

What is under test here is a *contract between two surfaces*: the desktop wizard (which renders a
connector from ``GET /v1/connectors`` and asks ``POST /v1/connectors/{name}/autofill``) and
``kdna-work-home connectors show``. They must ask for the SAME fields, fold the SAME fields, fill
the SAME servers, and print the SAME honest sentence about a mailbox that cannot receive replies.

No network and no mailbox: the auto-fill table is a local lookup, and the checks below never leave
the preset table.
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from coworker.connectors import setup_form
from coworker.connectors.descriptors import get_descriptor
from coworker.connectors.email_tools import (
    autofill_servers,
    known_domains,
    preset_for_address,
    resolve_servers,
)
from coworker.connectors.setup import connector_list
from coworker.home import cli as home_cli
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.secrets import SecretStore
from coworker.server import create_app
from coworker.server.manager import SessionManager


class ScriptedProvider(ProviderClient):
    """The same no-turn provider double the channel tests use (a session is never built here)."""

    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


def _secrets(tmp_path) -> SecretStore:
    return SecretStore(tmp_path / "secrets.json")


# -- 1. the form the user meets: TWO fields, the rest folded -------------------------------
def test_the_email_form_asks_for_two_fields_and_folds_the_other_five():
    form = setup_form.connector_form("email")
    assert [f["key"] for f in form["required_fields"]] == ["address", "app_password"]
    # The five that used to stand in front of the user are the SAME capabilities, folded — never
    # deleted: an advanced block the user can open, and a CLI flag (--set imap_host=…) that still
    # works.
    assert [f["key"] for f in form["advanced_fields"]] == [
        "display_name",
        "imap_host",
        "imap_port",
        "smtp_host",
        "smtp_port",
    ]
    assert form["inline_optional_fields"] == []
    d = get_descriptor("email")
    assert d is not None and len(d.fields) == 7  # the capability did not shrink…
    assert len(form["required_fields"]) == 2  # …what the user must READ did
    assert len(form["instructions"]) == 3


def test_a_mailbox_says_out_loud_that_it_cannot_receive_replies():
    """诚实标注 (设计 §4.4): `two_way=False` may not be left implicit on a mailbox."""
    from coworker.connectors import channels

    form = setup_form.connector_form("email")
    d = get_descriptor("email")
    assert d is not None and d.two_way is False
    assert form["two_way"] is False
    assert d.one_way_note and "Send only" in d.one_way_note
    assert form["one_way_note"] == d.one_way_note
    # The channel surface's own ⌀ row carries the same fact for the same connector.
    rows = {r["name"]: r for r in channels.unsupported_channels()}
    assert rows["email"]["reason"] == "one_way"
    assert rows["email"]["reason_text"] == channels.REASONS["one_way"]


# -- 2. 常见邮箱自动填 host/port -----------------------------------------------------------
COMMON_DOMAINS = {
    "you@gmail.com": ("imap.gmail.com", "smtp.gmail.com"),
    "you@googlemail.com": ("imap.gmail.com", "smtp.gmail.com"),
    "you@outlook.com": ("outlook.office365.com", "smtp-mail.outlook.com"),
    "you@hotmail.com": ("outlook.office365.com", "smtp-mail.outlook.com"),
    "you@live.com": ("outlook.office365.com", "smtp-mail.outlook.com"),
    "you@163.com": ("imap.163.com", "smtp.163.com"),
    "you@126.com": ("imap.163.com", "smtp.163.com"),
    "you@qq.com": ("imap.qq.com", "smtp.qq.com"),
    "you@foxmail.com": ("imap.qq.com", "smtp.qq.com"),
    "you@icloud.com": ("imap.mail.me.com", "smtp.mail.me.com"),
    "you@me.com": ("imap.mail.me.com", "smtp.mail.me.com"),
    "you@fastmail.com": ("imap.fastmail.com", "smtp.fastmail.com"),
    "you@yahoo.com": ("imap.mail.yahoo.com", "smtp.mail.yahoo.com"),
    "you@zoho.com": ("imap.zoho.com", "smtp.zoho.com"),
    "you@sina.com": ("imap.sina.com", "smtp.sina.com"),
    # 企业常见域: an address that names its own host (a Microsoft 365 tenant) is detected without
    # asking and without guessing.
    "you@contoso.onmicrosoft.com": ("outlook.office365.com", "smtp.office365.com"),
}


def test_common_domains_fill_the_servers_so_the_user_never_looks_them_up():
    for address, (imap, smtp) in COMMON_DOMAINS.items():
        auto = autofill_servers({"address": address})
        assert auto.known is True, address
        assert auto.values["imap_host"] == imap, address
        assert auto.values["smtp_host"] == smtp, address
        assert auto.values["imap_port"] == "993", address
        assert auto.source, address  # which preset matched is auditable
        # …and the SAME table is what a real connect uses (no second copy anywhere).
        servers, err = resolve_servers({"address": address, "app_password": "x"})
        assert err == "", address
        assert (servers.imap_host, servers.smtp_host) == (imap, smtp), address


def test_the_preset_table_is_printable_evidence_not_a_rumour():
    table = known_domains()
    assert len(table) >= 25
    for domain, servers in table.items():
        assert "." in domain and servers.imap_host and servers.smtp_host
        assert servers.imap_port == 993


# -- 3. 负向对照: an unrecognized domain is NEVER given an invented server -------------------
UNKNOWN_DOMAIN = "someone@unheard-of-company.example"


def test_an_unknown_domain_is_expanded_not_guessed():
    auto = autofill_servers({"address": UNKNOWN_DOMAIN})
    assert auto.known is False
    # The negative control: no values at all — not a fallback host, not `imap.<domain>`, nothing
    # that could reach a stranger's server as a login attempt.
    assert auto.values == {}
    assert auto.source == ""
    assert "unheard-of-company.example" not in json.dumps(auto.values)
    assert "Microsoft 365" in auto.note and "Google Workspace" in auto.note
    # A bare address (the user is still typing) is NOT an unknown domain — it is "not yet".
    early = autofill_servers({"address": "someone"})
    assert early.known is False and "address" in early.note
    half = autofill_servers({"address": "someone@"})
    assert half.known is False and "address" in half.note
    assert "No server preset" not in half.note
    # …and the same lookup the wizard uses reports "nothing detected" so the host/port fields
    # unfold. That is the GUI's signal, asserted here against the module the CLI also reads.
    assert setup_form.autofill("email", {"address": UNKNOWN_DOMAIN})["known"] is False
    assert (
        setup_form.connector_form("email", {"address": UNKNOWN_DOMAIN})["autofill"]["known"]
        is False
    )
    # Connecting with no hosts is refused with OUR sentence, and it does not invent one either.
    servers, err = resolve_servers({"address": UNKNOWN_DOMAIN})
    assert servers is None
    assert "IMAP and SMTP host" in err


def test_a_domain_suffix_never_borrows_a_preset_it_does_not_own():
    # `foo.gmail.com` is NOT gmail (a look-alike must not inherit Google's servers)…
    assert preset_for_address("x@foo.gmail.com")[0] is None
    # …while the one suffix that names its own host does (Microsoft 365 tenants).
    assert preset_for_address("x@corp.onmicrosoft.com")[0] is not None


# -- 4. GUI 与 CLI 两端: same fields, same sentence ----------------------------------------
def test_the_cli_and_the_gui_ask_for_the_same_fields(tmp_path):
    """Structural guard, same shape as the channel surface's: one derivation, two surfaces."""
    gui_entry = next(c for c in connector_list(_secrets(tmp_path)) if c["name"] == "email")
    form = setup_form.connector_form("email")
    assert [f["key"] for f in gui_entry["fields"] if f["required"]] == [
        f["key"] for f in form["required_fields"]
    ]
    assert [f["key"] for f in gui_entry["fields"] if f["advanced"]] == [
        f["key"] for f in form["advanced_fields"]
    ]
    # The wizard's auto-fill hook and the honesty note reach the GUI the same way.
    assert gui_entry["autofill"] is True
    assert gui_entry["one_way_note"] == form["one_way_note"] != ""
    # 7 fields in the data, 2 in front of the user — on BOTH surfaces.
    assert len(gui_entry["fields"]) == 7
    assert len([f for f in gui_entry["fields"] if f["required"]]) == 2


def test_the_http_form_endpoint_is_the_same_derivation(tmp_path):
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    client = TestClient(create_app(mgr))
    served = client.get("/v1/connectors/email/form").json()
    assert served == setup_form.connector_form("email")
    auto = client.post(
        "/v1/connectors/email/autofill", json={"fields": {"address": "me@163.com"}}
    ).json()
    assert auto["known"] is True and auto["values"]["imap_host"] == "imap.163.com"
    unknown = client.post(
        "/v1/connectors/email/autofill", json={"fields": {"address": UNKNOWN_DOMAIN}}
    ).json()
    assert unknown["known"] is False and unknown["values"] == {}


# -- 5. the CLI form, from a terminal ------------------------------------------------------
def test_cli_connectors_show_prints_the_fields_the_servers_and_the_honest_note(capsys):
    assert home_cli.main(["connectors", "show", "email", "--set", "address=me@163.com"]) == 0
    out = capsys.readouterr().out
    assert "address" in out and "app_password" in out
    assert "Send only" in out  # 诚实标注, verbatim from the descriptor
    assert "imap.163.com" in out and "smtp.163.com" in out
    assert "auto-fill: detected" in out
    # The folded fields are SHOWN as folded (the capability is not hidden from a terminal user)…
    assert "advanced (folded in the wizard" in out
    assert "imap_host" in out and "smtp_port" in out
    print(out)


def test_cli_connectors_show_expands_the_hosts_for_an_unknown_domain(capsys):
    """负向对照, from the terminal: the unknown domain asks for hosts instead of inventing one."""
    code = home_cli.main(
        ["connectors", "show", "email", "--set", f"address={UNKNOWN_DOMAIN}"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "auto-fill: nothing detected" in out
    assert "imap_host" in out and "smtp_host" in out
    assert "No server preset for this domain" in out
    # No host anywhere in the output may be presented as this domain's server.
    assert "imap.unheard-of-company" not in out
    assert "smtp.unheard-of-company" not in out
    print(out)


def test_cli_connectors_show_json_is_the_same_payload(capsys):
    assert home_cli.main(["connectors", "show", "email", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == setup_form.connector_form("email")
    assert home_cli.main(["connectors", "show", "not-a-connector"]) == 2
    assert "unknown connector" in capsys.readouterr().out
