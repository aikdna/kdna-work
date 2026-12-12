"""阶段 7 单 A — the LAN switch for the direct item-body channel.

阶段 6 built the channel but left it on loopback: a phone could never reach it. 阶段 7 adds one
explicit switch that publishes **exactly one route** on **exactly one** local interface, and these
tests pin the four properties that make that safe:

* **closed by default** — with the switch unset (or misspelled, or set to anything but the literal
  ``lan``) there is no second socket at all, and the port that *would* have been published is
  provably not connectable. The paired test below binds the same port twice, red then green, so the
  negative control is a real socket observation rather than an assertion about a boolean;
* **one route** — the LAN app carries the body route and nothing else: no control plane, no docs, no
  CORS. ``/v1/sessions`` over the LAN socket is a 404;
* **the same gate** — no token, a foreign issuer's token, an unknown device, a revoked device and an
  unknown item are refused **by the same names** the loopback route uses, re-checked per request;
* **the same data boundary** — the body never reaches a file, a log line or an audit row, on either
  listener.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import json
import re
import socket
import ssl
import stat
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from coworker.devices import DeviceRegistry, STATE_REVOKED
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app, direct_body
from coworker.server.direct_body import (
    DEFAULT_LAN_PORT,
    DIRECT_BODY_ROUTE,
    ENV_ADDRESS,
    ENV_BIND,
    ENV_PORT,
    create_direct_body_app,
    resolve_direct_bind,
    start_direct_lan_listener,
)
from coworker.tasks import new_task_id, task_item_id, task_session_id

FIXTURES = Path(__file__).parent / "fixtures"
VECTORS = json.loads((FIXTURES / "device_token_vectors.json").read_text(encoding="utf-8"))
ISSUER_KEY = VECTORS["issuer"]["public_key"]
CLAIM = VECTORS["vectors"][0]
ALIEN = VECTORS["wrong_issuer"]["token"]
DEVICE_ID = CLAIM["device_id"]
BEFORE_EXPIRY = 1_700_000_000.0

#: The body is a canary: it must come out of the response and appear nowhere else.
CANARY_BODY = "局域网直连正文 canary-7a3f：只有这台电脑拥有它。"

#: A loopback address is used as the "LAN" interface here because the property under test is the
#: *mechanism* (an explicit interface address, a separate narrow app, one route), not which subnet
#: the runner sits on. Nothing in the code special-cases loopback: the value comes from the same
#: resolver a real run uses, and the bind call is the same one.
TEST_ADDRESS = "127.0.0.1"


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


def _manager(tmp_path, *, clock=None) -> SessionManager:
    manager = SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())
    manager.devices = DeviceRegistry(
        tmp_path / "data" / "devices.json", clock=clock or (lambda: BEFORE_EXPIRY)
    )
    return manager


def _paired(tmp_path) -> tuple[SessionManager, object]:
    """A desktop with one approved device and one pending item carrying the canary body."""
    manager = _manager(tmp_path)
    manager.devices.register(device_name="iPhone", platform="ios", device_id=DEVICE_ID)
    manager.install_relay_trust(ISSUER_KEY, source="ws://127.0.0.1:9/relay")
    item = manager.inbox.add_approval("s1", "Run the deploy?", body=CANARY_BODY)
    return manager, item


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((TEST_ADDRESS, 0))
        return int(sock.getsockname()[1])


def _connectable(address: str, port: int) -> bool:
    """A real TCP connect attempt. 0 = something is listening there right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        return sock.connect_ex((address, port)) == 0


def _spki_pin_from_der_cert(cert_der: bytes) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    cert = x509.load_der_x509_certificate(cert_der)
    spki = cert.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return base64.urlsafe_b64encode(hashlib.sha256(spki).digest()).rstrip(b"=").decode("ascii")


def _get(
    address: str,
    port: int,
    path: str,
    headers: dict | None = None,
    method: str = "GET",
    *,
    expected_spki: str | None = None,
):
    """One real pinned-HTTPS request over a real TLS socket. Returns (status, headers, body text)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    connection = http.client.HTTPSConnection(address, port, timeout=5, context=ctx)
    try:
        connection.connect()
        if expected_spki is not None:
            der = connection.sock.getpeercert(binary_form=True)
            assert der is not None
            assert _spki_pin_from_der_cert(der) == expected_spki
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8")
    finally:
        connection.close()


def _launch(manager, *, address=TEST_ADDRESS, port=None, log=None):
    """Start the LAN listener with a directly-constructed bind (no process env involved)."""
    bind = direct_body.DirectBind(
        requested="lan",
        mode=direct_body.BIND_LAN,
        address=address,
        port=port if port is not None else _free_port(),
        reason="test",
    )
    listener = start_direct_lan_listener(manager, bind=bind, log=log or (lambda _line: None))
    assert listener is not None, "the LAN listener did not start"
    return listener


# -- the switch itself --------------------------------------------------------------------
def test_the_switch_is_closed_when_it_is_not_set():
    bind = resolve_direct_bind({})
    assert bind.enabled is False
    assert bind.mode == direct_body.BIND_LOOPBACK
    assert bind.address is None
    assert bind.requested == ""
    # The refusal is explicit about the default rather than silent.
    assert "默认关闭" in bind.reason and ENV_BIND in bind.reason


@pytest.mark.parametrize(
    "value", ["", "on", "true", "1", "yes", "off", "loopback", "0.0.0.0", "lanx", "lan-lan", "1an"]
)
def test_only_the_exact_word_opens_the_switch(value):
    """Anything that is not the literal ``lan`` fails **closed**, and says which value it saw."""
    bind = resolve_direct_bind({ENV_BIND: value})
    if value.strip().lower() == "lan":
        pytest.fail("this value is supposed to be accepted and is covered below")
    assert bind.enabled is False, f"{value!r} must not open the LAN listener"
    assert bind.address is None
    if value.strip():
        assert repr(value) in bind.reason, "the startup line must name the value it did not accept"


@pytest.mark.parametrize("value", ["lan", "LAN", " Lan "])
def test_the_literal_lan_opens_the_switch_on_a_detected_address(value, monkeypatch):
    monkeypatch.setattr(direct_body, "_primary_lan_address", lambda: "192.0.2.55")
    bind = resolve_direct_bind({ENV_BIND: value})
    assert bind.enabled is True
    assert bind.address == "192.0.2.55"
    assert bind.port == DEFAULT_LAN_PORT
    assert "192.0.2.55" in bind.reason and str(DEFAULT_LAN_PORT) in bind.reason


def test_a_pinned_address_wins_over_detection(monkeypatch):
    monkeypatch.setattr(direct_body, "_primary_lan_address", lambda: "192.0.2.55")
    bind = resolve_direct_bind({ENV_BIND: "lan", ENV_ADDRESS: "10.4.0.9"})
    assert bind.address == "10.4.0.9"
    assert ENV_ADDRESS in bind.reason


def test_a_machine_with_no_usable_address_stays_closed(monkeypatch):
    monkeypatch.setattr(direct_body, "_primary_lan_address", lambda: "")
    bind = resolve_direct_bind({ENV_BIND: "lan"})
    assert bind.enabled is False and bind.address is None
    assert "不猜地址" in bind.reason


@pytest.mark.parametrize(
    "raw, expect",
    [
        ("", DEFAULT_LAN_PORT),
        ("9001", 9001),
        ("65535", 65535),
        ("0", DEFAULT_LAN_PORT),
        ("70000", DEFAULT_LAN_PORT),
        ("abc", DEFAULT_LAN_PORT),
        ("-1", DEFAULT_LAN_PORT),
    ],
)
def test_the_published_port_is_fixed_by_default(raw, expect):
    """The sidecar's own port is random under the desktop shell, so this one has to be stable."""
    bind = resolve_direct_bind({ENV_BIND: "lan", ENV_PORT: raw, ENV_ADDRESS: TEST_ADDRESS})
    assert bind.port == expect


def test_the_loopback_default_starts_no_listener_at_all(tmp_path):
    manager, _item = _paired(tmp_path)
    lines: list[str] = []
    assert start_direct_lan_listener(manager, bind=resolve_direct_bind({}), log=lines.append) is None
    assert any("默认关闭" in line for line in lines)


def test_a_port_that_cannot_be_bound_leaves_the_desktop_closed(tmp_path):
    """A failed publish is a refusal, never a half-started listener and never an exception."""
    manager, _item = _paired(tmp_path)
    port = _free_port()
    first = _launch(manager, port=port)
    lines: list[str] = []
    try:
        second = start_direct_lan_listener(
            manager,
            bind=direct_body.DirectBind(
                requested="lan", mode=direct_body.BIND_LAN, address=TEST_ADDRESS, port=port,
                reason="test",
            ),
            log=lines.append,
        )
        assert second is None
        assert any("开启失败" in line for line in lines)
        # The first listener is untouched and still serving.
        assert _connectable(TEST_ADDRESS, port) is True
    finally:
        first.stop()


# -- the negative control, on a real socket ------------------------------------------------
def test_closed_by_default_means_the_port_is_unbound_and_open_means_it_is_served(tmp_path):
    """Red then green on **the same port**, so "closed" is a socket observation, not a boolean."""
    manager, item = _paired(tmp_path)
    port = _free_port()

    # (1) The default configuration: no listener object, and nothing bound on that port.
    closed_env = {ENV_PORT: str(port)}
    bind = resolve_direct_bind(closed_env)
    assert bind.enabled is False and bind.port == port
    assert start_direct_lan_listener(manager, bind=bind, log=lambda _line: None) is None
    assert _connectable(TEST_ADDRESS, port) is False, "the default must not publish anything"

    # (2) The same port with the switch on: bound, reachable via pinned HTTPS, and actually serving the body.
    listener = _launch(manager, port=port)
    try:
        assert DEFAULT_LAN_PORT == 8789
        assert listener.address == TEST_ADDRESS and listener.port == port
        assert listener.base_url == f"https://{TEST_ADDRESS}:{port}"
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", listener.tls_spki_sha256)
        assert listener.desktop_tls_spki_sha256 == listener.tls_spki_sha256
        assert _connectable(TEST_ADDRESS, port) is True
        status, headers, text = _get(
            TEST_ADDRESS, port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
            expected_spki=listener.tls_spki_sha256,
        )
        assert status == 200, text
        assert json.loads(text)["body"] == CANARY_BODY
        assert headers.get("cache-control") == "no-store"
    finally:
        listener.stop()
    # (3) ...and closing it again is real: the socket is gone.
    assert _connectable(TEST_ADDRESS, port) is False


# -- one route, and it is the same route ---------------------------------------------------
def test_the_lan_app_carries_exactly_one_route(tmp_path):
    manager, _item = _paired(tmp_path)
    app = create_direct_body_app(manager)
    routes = [route for route in app.routes if isinstance(route, APIRoute)]
    assert [route.path for route in routes] == [DIRECT_BODY_ROUTE]
    assert routes[0].methods == {"GET"}
    # No interactive surface either: nothing to enumerate the API from.
    assert app.openapi_url is None and app.docs_url is None and app.redoc_url is None


def test_the_lan_socket_answers_the_body_route_and_nothing_else(tmp_path):
    """The point of a separate app: the control plane is not reachable from this listener."""
    manager, item = _paired(tmp_path)
    gui = create_app(manager)
    gui_paths = {route.path for route in gui.routes if isinstance(route, APIRoute)}
    assert "/v1/sessions" in gui_paths and "/v1/devices" in gui_paths

    listener = _launch(manager)
    try:
        for path in ["/v1/sessions", "/v1/devices", "/v1/health", "/openapi.json", "/docs"]:
            status, _headers, _text = _get(
                listener.address, listener.port, path,
                {"Authorization": f"Bearer {CLAIM['token']}"},
            )
            assert status == 404, f"{path} must not exist on the LAN listener (got {status})"
        status, _headers, text = _get(
            listener.address, listener.port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
        )
        assert status == 200 and json.loads(text)["body"] == CANARY_BODY
    finally:
        listener.stop()


def test_the_lan_socket_only_adds_judgment_on_request(tmp_path):
    manager, _ = _paired(tmp_path)
    task_id = new_task_id()
    item_id = task_item_id(task_id)
    session_id = task_session_id(task_id)
    manager.tasks.accept(task_id=task_id, text="读我的任务", device_id=DEVICE_ID)
    manager.tasks.mark_running(task_id, session_id=session_id)
    manager.tasks.record_workspace_judgment(
        task_id, {"asset_id": "asset:sample", "version": "1.0.0"}, session_id=session_id,
    )
    manager.tasks.mark_answered(task_id, result_text=CANARY_BODY, answered_via="task")
    asyncio.run(manager._publish_task_result(task_id))

    path = f"/mobile/inbox/items/{item_id}/body"
    auth = {"Authorization": f"Bearer {CLAIM['token']}"}
    listener = _launch(manager)
    try:
        legacy_status, _, legacy_text = _get(listener.address, listener.port, path, auth)
        status, headers, text = _get(listener.address, listener.port, path + "?include_judgment=1", auth)
    finally:
        listener.stop()
    assert legacy_status == status == 200
    assert headers["cache-control"] == "no-store"
    legacy = json.loads(legacy_text)
    payload = json.loads(text)
    assert "judgment" not in legacy
    assert payload.pop("judgment") == {
        "mode": "workspace_active", "asset_id": "asset:sample", "asset_version": "1.0.0", "items": [],
    }
    assert payload == legacy and payload["body"] == CANARY_BODY


def test_the_lan_listener_does_not_advertise_cors(tmp_path):
    """A browser page must not be able to read this response cross-origin, even with a token."""
    manager, item = _paired(tmp_path)
    listener = _launch(manager)
    try:
        _status, headers, _text = _get(
            listener.address, listener.port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}", "Origin": "https://example.invalid"},
        )
        assert "access-control-allow-origin" not in {key.lower() for key in headers}
        # ...and a preflight has nothing to succeed against.
        preflight, _headers, _text = _get(
            listener.address, listener.port, f"/mobile/inbox/items/{item.id}/body",
            {"Origin": "https://example.invalid", "Access-Control-Request-Method": "GET"},
            method="OPTIONS",
        )
        assert preflight == 405
    finally:
        listener.stop()


# -- the gate is the same gate, over the LAN socket ----------------------------------------
@pytest.mark.parametrize(
    "headers, expect_status, expect_code",
    [
        ({}, 401, "invalid_token"),
        ({"Authorization": "Basic abc"}, 401, "invalid_token"),
        ({"Authorization": "Bearer "}, 401, "invalid_token"),
        ({"Authorization": f"Bearer {ALIEN}"}, 401, "untrusted_device_token"),
        # A sidecar token is not a device token: it opens nothing here.
        ({"Authorization": "Bearer phase-6-local-sidecar-token"}, 401, "untrusted_device_token"),
    ],
)
def test_the_lan_socket_runs_the_device_gate(tmp_path, headers, expect_status, expect_code):
    manager, item = _paired(tmp_path)
    listener = _launch(manager)
    try:
        status, response_headers, text = _get(
            listener.address, listener.port, f"/mobile/inbox/items/{item.id}/body", headers,
            expected_spki=listener.tls_spki_sha256,
        )
        assert status == expect_status, text
        assert json.loads(text)["code"] == expect_code
        assert {k.lower(): v for k, v in response_headers.items()}.get("cache-control") == "no-store"
        assert CANARY_BODY not in text
    finally:
        listener.stop()
    assert [row["result"] for row in manager.list_inbox_audit(action="body")] == [expect_code]


def test_the_lan_socket_refuses_an_unknown_item_and_an_unknown_device(tmp_path):
    manager, _item = _paired(tmp_path)
    listener = _launch(manager)
    try:
        missing, missing_headers, text = _get(
            listener.address, listener.port, "/mobile/inbox/items/nope/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
            expected_spki=listener.tls_spki_sha256,
        )
        assert missing == 404 and json.loads(text)["code"] == "unknown_item"
        assert {k.lower(): v for k, v in missing_headers.items()}.get("cache-control") == "no-store"

        manager.devices.revoke(DEVICE_ID, reason="phone lost")
        status, revoked_headers, revoked_text = _get(
            listener.address, listener.port, "/mobile/inbox/items/nope/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
            expected_spki=listener.tls_spki_sha256,
        )
        # The gate runs *before* the item lookup, and it runs per request.
        assert status == 401 and json.loads(revoked_text)["code"] == "device_revoked"
        assert {k.lower(): v for k, v in revoked_headers.items()}.get("cache-control") == "no-store"
    finally:
        listener.stop()


def test_a_device_revoked_while_the_listener_is_up_loses_it_on_the_very_next_request(tmp_path):
    manager, item = _paired(tmp_path)
    listener = _launch(manager)
    try:
        ok, _headers, _text = _get(
            listener.address, listener.port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
        )
        assert ok == 200
        manager.devices.revoke(DEVICE_ID, reason="phone lost")
        assert manager.devices.get(DEVICE_ID).state == STATE_REVOKED
        refused, _headers, text = _get(
            listener.address, listener.port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
        )
        assert refused == 401 and json.loads(text)["code"] == "device_revoked"
        assert CANARY_BODY not in text
    finally:
        listener.stop()


# -- ...and the data boundary is the same data boundary -------------------------------------
def test_the_body_served_over_the_lan_never_reaches_a_file_or_an_audit_row(tmp_path):
    manager, item = _paired(tmp_path)
    listener = _launch(manager)
    try:
        status, _headers, text = _get(
            listener.address, listener.port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
        )
        assert status == 200 and CANARY_BODY in text
    finally:
        listener.stop()
    # The audit row records WHICH item and WHICH device — metadata, never the body.
    rows = manager.list_inbox_audit(action="body")
    assert [row["result"] for row in rows] == ["served"]
    assert rows[0]["device_id"] == DEVICE_ID and rows[0]["item_id"] == item.id
    assert CANARY_BODY not in json.dumps(rows, ensure_ascii=False)
    written = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in sorted((tmp_path / "data").rglob("*"))
        if path.is_file()
    )
    assert item.id in written
    assert CANARY_BODY not in written


def test_the_same_route_still_lives_on_the_loopback_app(tmp_path):
    """The refactor shares one handler: the LAN listener adds a listener, not a second behaviour."""
    manager, item = _paired(tmp_path)
    from fastapi.testclient import TestClient

    client = TestClient(create_app(manager))
    gui_response = client.get(
        f"/mobile/inbox/items/{item.id}/body",
        headers={"Authorization": f"Bearer {CLAIM['token']}"},
    )
    assert gui_response.status_code == 200 and gui_response.json()["body"] == CANARY_BODY


# -- the launch path itself ----------------------------------------------------------------
def _run_launch(tmp_path, monkeypatch, *, env: dict) -> dict:
    """Drive the **real** ``coworker.server.run.main`` with uvicorn's blocking loop replaced.

    Everything else is the production path: the real argument parser, the real state lock, the real
    ``build_manager`` → ``build_app`` order, and the real ``start_direct_lan_listener``. Only the
    final ``uvicorn.run`` call is replaced by a probe, and that probe looks at the LAN port from
    *inside* the run — so "closed" and "open" are socket observations taken at the launch seam, not
    assertions about a boolean the test set itself.
    """
    import uvicorn

    from coworker.server import run as server_run

    port = int(env[ENV_PORT])
    probe: dict = {}

    def fake_run(app, **kwargs):
        probe["app"] = app
        probe["ws_max_size"] = kwargs.get("ws_max_size")
        probe["lan_open_during_run"] = _connectable(TEST_ADDRESS, port)
        probe["manager_lan_listener_during_run"] = getattr(
            getattr(app.state, "manager", None), "lan_listener", None
        )

    monkeypatch.setattr(server_run, "_ensure_ca_bundle", lambda: None)
    monkeypatch.setattr(server_run, "_exit_when_orphaned", lambda: None)
    monkeypatch.setattr(uvicorn, "run", fake_run)
    for name in (ENV_BIND, ENV_ADDRESS, ENV_PORT):
        value = env.get(name)
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    server_run.main(["--cwd", str(tmp_path), "--port", "8766"])
    probe["lan_open_after_run"] = _connectable(TEST_ADDRESS, port)
    return probe


def test_the_launch_path_publishes_no_lan_socket_when_the_switch_is_unset(
    tmp_path, monkeypatch, capsys
):
    """默认关 — observed at the launch seam, not only inside the resolver."""
    port = _free_port()
    probe = _run_launch(
        tmp_path, monkeypatch, env={ENV_ADDRESS: TEST_ADDRESS, ENV_PORT: str(port)}
    )
    assert probe["lan_open_during_run"] is False, "不设开关时，局域网端口必须完全不可达"
    assert probe["lan_open_after_run"] is False
    assert probe["manager_lan_listener_during_run"] is None
    assert probe["app"] is not None, "关掉局域网开关不能妨碍原来的回环 sidecar 启动"
    printed = capsys.readouterr().out
    assert ENV_BIND in printed and "默认关闭" in printed
    # Control on the *same* port: it is bindable, so the False above is the default closing the
    # socket rather than a port this machine could never have published on.
    manager, _item = _paired(tmp_path)
    control = _launch(manager, port=port)
    try:
        assert _connectable(TEST_ADDRESS, port) is True
    finally:
        control.stop()


def test_the_launch_path_opens_one_lan_socket_only_when_the_switch_says_lan(
    tmp_path, monkeypatch, capsys
):
    """开关打开时正文路由**运行期间真的可达**，并且进程退出前真的关掉。"""
    port = _free_port()
    probe = _run_launch(
        tmp_path,
        monkeypatch,
        env={ENV_BIND: "lan", ENV_ADDRESS: TEST_ADDRESS, ENV_PORT: str(port)},
    )
    assert probe["lan_open_during_run"] is True, "开关打开时正文路由必须在运行期间可达"
    assert probe["lan_open_after_run"] is False, "退出前必须 stop()，不能留下野生监听"
    assert probe["manager_lan_listener_during_run"] is not None
    printed = capsys.readouterr().out
    assert "已开启" in printed and str(port) in printed


def test_contract_b_tls_spki_pin_stable_across_lan_ip_changes_and_0600_key(tmp_path):
    """Contract B §3.2: ECDSA P-256 key (0600) is reused on LAN IP change so SPKI pin stays stable."""
    import ipaddress
    from cryptography import x509

    tls_dir = tmp_path / "tls"
    key1, cert1, pin1 = direct_body.ensure_lan_tls_material("192.168.1.10", tls_dir=tls_dir)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", pin1)
    assert stat.S_IMODE(key1.stat().st_mode) == 0o600
    c1 = x509.load_pem_x509_certificate(cert1.read_bytes())
    sans1 = set(c1.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress))
    assert {ipaddress.ip_address("192.168.1.10"), ipaddress.ip_address("127.0.0.1")} <= sans1

    # LAN IP changes -> leaf cert re-mints with new IP SAN, reusing same private key and identical SPKI pin.
    key2, cert2, pin2 = direct_body.ensure_lan_tls_material("10.0.0.42", tls_dir=tls_dir)
    assert key2 == key1 and cert2 == cert1
    assert pin2 == pin1
    c2 = x509.load_pem_x509_certificate(cert2.read_bytes())
    assert c2.serial_number != c1.serial_number
    sans2 = set(c2.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress))
    assert {ipaddress.ip_address("10.0.0.42"), ipaddress.ip_address("127.0.0.1")} <= sans2


def test_contract_b_assistant_remote_delivery_refusal_emits_code_and_no_store(tmp_path):
    """Contract B §3.2: 403 assistant_remote_delivery_not_enabled carries both code & Cache-Control: no-store."""
    from types import SimpleNamespace

    manager, item = _paired(tmp_path)
    manager.assistant_access = SimpleNamespace(binding=lambda sid: sid == item.session_id)
    manager.assistant_runtime = SimpleNamespace(
        delivery_check=lambda _item_id, _dev_id: (_ for _ in ()).throw(RuntimeError("disabled"))
    )
    resp = direct_body.serve_item_body(manager, item.id, f"Bearer {CLAIM['token']}")
    assert resp.status_code == 403
    assert resp.headers.get("cache-control") == "no-store"
    body = json.loads(resp.body.decode("utf-8"))
    assert body == {
        "ok": False,
        "code": "assistant_remote_delivery_not_enabled",
        "error": "assistant_remote_delivery_not_enabled",
    }


def test_contract_b_path_a_pairing_emits_invite_uri_with_lan_listener_pin(tmp_path, monkeypatch):
    """Contract B Path A: attached lan_listener feeds desktop_url + SPKI pin into pairing_uri."""
    from coworker.edge.mode import EDGE_MODE_ENV
    from coworker.edge.pairing import parse_pairing_invite_bundle

    monkeypatch.setenv(EDGE_MODE_ENV, "sealed")
    manager, _item = _paired(tmp_path)
    listener = _launch(manager, port=0)
    try:
        manager.lan_listener = listener
        challenge = manager.begin_device_pairing()
        assert challenge["ok"] is True
        assert challenge["desktop_url"] == listener.base_url
        assert challenge["desktop_tls_spki_sha256"] == listener.desktop_tls_spki_sha256
        assert challenge["pairing_uri"].startswith("kdna-pair://invite?p=")
        parsed = parse_pairing_invite_bundle(challenge["pairing_uri"])
        assert parsed.desktop_url == listener.base_url
        assert parsed.desktop_tls_spki_sha256 == listener.desktop_tls_spki_sha256
        assert parsed.pairing_id == challenge["pairing_id"]
        assert parsed.code == challenge["code"]

        # Relay pairing also embeds desktop_url + SPKI pin when lan_listener is live.
        monkeypatch.setattr(manager, "_relay_base", lambda: "https://relay.example.invalid")
        monkeypatch.setattr(
            manager,
            "_relay_http",
            lambda path, *, payload=None, base=None: (
                200,
                {"ok": True, "pairing_id": "a" * 32, "code": "654321", "expires_in": 300},
            ),
        )
        relay_challenge = asyncio.run(manager.begin_relay_pairing())
        assert relay_challenge["ok"] is True
        assert relay_challenge["desktop_url"] == listener.base_url
        assert relay_challenge["desktop_tls_spki_sha256"] == listener.desktop_tls_spki_sha256
        assert relay_challenge["pairing_uri"].startswith("kdna-pair://invite?p=")
        parsed_relay = parse_pairing_invite_bundle(relay_challenge["pairing_uri"])
        assert parsed_relay.relay_url == "https://relay.example.invalid"
        assert parsed_relay.desktop_url == listener.base_url
        assert parsed_relay.desktop_tls_spki_sha256 == listener.desktop_tls_spki_sha256
    finally:
        manager.lan_listener = None
        listener.stop()
