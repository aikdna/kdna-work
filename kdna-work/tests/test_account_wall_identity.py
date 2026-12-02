"""Account identity contract using independent Go and TypeScript signed fixtures."""
import copy
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

from coworker import account_wall as wall, offline_session


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv(wall.ENV_ENABLED, "1")
    monkeypatch.setenv(wall.ENV_ACCOUNT_APP_ID, "kdnawork")
    monkeypatch.setenv(wall.ENV_VAULT, "file")
    monkeypatch.setenv(wall.ENV_FILE_VAULT, str(tmp_path / "session.json"))
    monkeypatch.delenv(wall.ENV_BASE_URL, raising=False)
    monkeypatch.delenv("KDNWORK_DOMESTIC_ACCOUNT_BASE_URL", raising=False)
    monkeypatch.setattr(wall, "_pending_logins", {})
    monkeypatch.setattr(wall, "_online", {})
    monkeypatch.setattr(wall, "_revoked", set())
    monkeypatch.setattr(wall, "_rescue", False)
    monkeypatch.setattr(wall, "_epoch", 0)
    monkeypatch.setattr(wall, "_intent_unavailable", False)
    pins = {}
    fixtures = {}
    for region in ("domestic", "overseas"):
        f = json.loads((Path(__file__).parent / "fixtures/offline-session" / (region + ".json")).read_text())
        fixtures[region] = f
        pins[region] = {"issuer": wall.account_base_url(region), "keys": f["jwks"]["keys"]}
    path = tmp_path / "public-pins.json"
    path.write_text(json.dumps(pins))
    monkeypatch.setenv(offline_session.PIN_ENV, str(path))
    return fixtures


def claims(fixture):
    return json.loads(offline_session._decode(fixture["offline_session"].split(".")[1]))


def gateway(monkeypatch, fixture, region):
    c = claims(fixture)
    calls = []
    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"user": {"id": c["sub"], "email": "synthetic@example.test"},
                "session": {"session_id": c["sid"], "app_id": "kdnawork"}})
        return httpx.Response(200, json={"access_token": "synthetic-access", "refresh_token": "synthetic-refresh",
            "expires_in": 3600, "user": {"id": c["sub"]}, "offline_session": fixture["offline_session"]})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(wall.httpx, "post", client.post)
    monkeypatch.setattr(wall.httpx, "get", client.get)
    monkeypatch.setattr(wall, "_now", lambda: fixture["now"])
    return calls


@pytest.mark.parametrize("region", ["domestic", "overseas"])
def test_cross_language_receipt_online_then_offline(isolated, monkeypatch, region):
    fixture = isolated[region]
    calls = gateway(monkeypatch, fixture, region)
    attempt = wall.begin_login(region, "en")
    assert wall.complete_login("synthetic-code", attempt["state"])["ok"]
    assert wall.status()["identity_state"] == "VERIFIED_ONLINE"
    wall._online.clear()
    assert wall.status()["identity_state"] == "GRACE"
    assert wall.status()["signed_in"] is True
    assert calls[0].url.path == "/api/v1/app/token"
    assert calls[1].url.path == "/api/v1/me"
    assert calls[1].headers["X-App-Id"] == "kdnawork"


@pytest.mark.parametrize("region", ["domestic", "overseas"])
def test_signed_eight_hour_maintenance_counts_requests_and_writes(isolated, monkeypatch, region):
    fixture = isolated[region]
    calls = gateway(monkeypatch, fixture, region)
    attempt = wall.begin_login(region)
    assert wall.complete_login("code", attempt["state"])["ok"]
    calls.clear()
    writes = Counter()

    def counted(name, write):
        def wrapped(*args, **kwargs):
            writes[name] += 1
            return write(*args, **kwargs)
        return wrapped

    monkeypatch.setattr(wall, "_anchor_save", counted("anchor", wall._anchor_save))
    monkeypatch.setattr(wall, "_write_intent", counted("intent", wall._write_intent))
    monkeypatch.setattr(wall.WallVault, "save", counted("vault", wall.WallVault.save))
    start = fixture["now"]
    for minute in range(1, 481):
        fixture["now"] = start + minute * 60
        status = wall.status()
        assert status["signed_in"]
        if wall.maintenance_reason(status):
            assert wall.refresh("scheduled")["signed_in"]
        # A second window observing the same time never duplicates work.
        assert wall.refresh("scheduled")["signed_in"]

    assert Counter(request.method for request in calls) == {"GET": 8, "POST": 8}
    assert writes == {"anchor": 8, "vault": 8}


def test_signed_resume_offline_reopen_reconnect_and_expiry(isolated, monkeypatch):
    fixture = isolated["overseas"]
    calls = gateway(monkeypatch, fixture, "overseas")
    attempt = wall.begin_login()
    assert wall.complete_login("code", attempt["state"])["ok"]
    fixture["now"] += 120
    calls.clear()
    assert wall.maintenance_reason(wall.status(), resumed=True) == "resume"
    assert wall.refresh("resume")["identity_state"] == "VERIFIED_ONLINE"
    assert wall.refresh("resume")["refreshed"] is False
    assert [call.method for call in calls] == ["GET"]

    network_get = wall.httpx.get

    def disconnected(*args, **kwargs):
        raise httpx.ConnectError("synthetic disconnected gateway")

    monkeypatch.setattr(wall.httpx, "get", disconnected)
    wall._online.clear()  # cold sidecar, same secure disk records
    assert wall.status()["identity_state"] == "GRACE"
    assert wall.refresh("scheduled")["identity_state"] == "GRACE"
    assert wall.maintenance_reason(wall.status()) is None
    monkeypatch.setattr(wall.httpx, "get", network_get)
    assert wall.refresh("reconnect")["identity_state"] == "VERIFIED_ONLINE"
    assert wall.refresh("reconnect")["refreshed"] is False
    assert [call.method for call in calls] == ["GET", "GET"]

    wall._online.clear()
    fixture["now"] = claims(fixture)["exp"]
    assert wall.status()["identity_state"] == "EXPIRED"
    assert not wall.production_allowed()


@pytest.mark.parametrize("region", ["domestic", "overseas"])
def test_concurrent_maintenance_shares_one_rotation(isolated, monkeypatch, region):
    fixture = isolated[region]
    calls = gateway(monkeypatch, fixture, region)
    attempt = wall.begin_login(region)
    assert wall.complete_login("code", attempt["state"])["ok"]
    fixture["now"] += 3540
    calls.clear()
    real_post = wall.httpx.post
    entered, waiters, release = threading.Event(), threading.Event(), threading.Event()
    real_read = wall.WallVault.read
    reads = 0

    def count_read(vault):
        nonlocal reads
        outcome = real_read(vault)
        reads += 1
        if reads >= 3:
            waiters.set()
        return outcome

    def delayed_post(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return real_post(*args, **kwargs)

    monkeypatch.setattr(wall.WallVault, "read", count_read)
    monkeypatch.setattr(wall.httpx, "post", delayed_post)
    with ThreadPoolExecutor(max_workers=3) as executor:
        first = executor.submit(wall.refresh, "scheduled")
        assert entered.wait(2)
        second = executor.submit(wall.refresh, "reconnect")
        third = executor.submit(wall.refresh, "resume")
        try:
            assert waiters.wait(2)
        finally:
            release.set()
        results = [future.result(timeout=2) for future in (first, second, third)]

    assert [call.method for call in calls] == ["POST", "GET"]
    assert all(result["signed_in"] and result["user_id"] == claims(fixture)["sub"] for result in results)


def test_rotated_token_is_not_replayed_when_followup_validation_disconnects(isolated, monkeypatch):
    fixture = isolated["overseas"]
    calls = gateway(monkeypatch, fixture, "overseas")
    attempt = wall.begin_login()
    assert wall.complete_login("code", attempt["state"])["ok"]
    fixture["now"] += 3540
    calls.clear()
    verify = wall.httpx.get

    def disconnected(*_args, **_kwargs):
        raise httpx.ConnectError("synthetic interrupted verification")

    monkeypatch.setattr(wall.httpx, "get", disconnected)
    assert wall.refresh("scheduled")["identity_state"] == "GRACE"
    assert [call.method for call in calls] == ["POST"]

    wall._online.clear()  # survive restart between committed rotation and the next verification
    assert wall.status()["identity_state"] == "GRACE"
    monkeypatch.setattr(wall.httpx, "get", verify)
    assert wall.refresh("reconnect")["identity_state"] == "VERIFIED_ONLINE"
    assert [call.method for call in calls] == ["POST", "GET"]


def test_late_refresh_cannot_publish_state_of_account_that_replaced_it(isolated, monkeypatch):
    now = max(f["now"] for f in isolated.values())
    gateway(monkeypatch, isolated["domestic"], "domestic")
    monkeypatch.setattr(wall, "_now", lambda: now)
    a = wall.begin_login("domestic")
    assert wall.complete_login("code", a["state"])["ok"]
    old_verify = wall.httpx.get
    entered, release = threading.Event(), threading.Event()

    def delay_old(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return old_verify(*args, **kwargs)

    monkeypatch.setattr(wall.httpx, "get", delay_old)
    with ThreadPoolExecutor(max_workers=1) as executor:
        late = executor.submit(wall.refresh)
        try:
            assert entered.wait(2)
            gateway(monkeypatch, isolated["overseas"], "overseas")
            monkeypatch.setattr(wall, "_now", lambda: now)
            b = wall.begin_login("overseas")
            assert wall.complete_login("code", b["state"])["ok"]
        finally:
            release.set()
        assert late.result(timeout=2) == {"ok": False, "signed_in": False, "error": "account_changed"}
    assert wall.status()["region"] == "overseas"
    assert wall.status()["signed_in"]


def test_sidecar_watcher_rotates_when_due_without_a_window(isolated, monkeypatch, tmp_path):
    """RL-04 zero-heartbeat: sidecar runs no 1s background poll; explicit refresh rotates when due."""
    from fastapi.testclient import TestClient
    from coworker.server import SessionManager, create_app

    fixture = isolated["overseas"]
    calls = gateway(monkeypatch, fixture, "overseas")
    attempt = wall.begin_login()
    assert wall.complete_login("code", attempt["state"])["ok"]
    calls.clear()
    persisted = threading.Event()
    save_anchor = wall._anchor_save

    def count_anchor(anchor):
        save_anchor(anchor)
        persisted.set()

    monkeypatch.setattr(wall, "_anchor_save", count_anchor)
    with TestClient(create_app(SessionManager(workspace=tmp_path, model="synthetic"))) as client:
        assert client.get("/v1/wall/status").json()["signed_in"]
        assert client.post("/v1/wall/refresh", json={"reason": "scheduled"}).json()["refreshed"] is False
        assert not calls and not persisted.is_set()

        # Zero background heartbeat: advancing clock does not trigger unrequested network calls.
        fixture["now"] += 3540
        assert not persisted.wait(1.2)
        assert not calls

        # Explicit scheduled refresh rotates cleanly when due.
        refreshed = client.post("/v1/wall/refresh", json={"reason": "scheduled"}).json()
        assert refreshed["ok"] is True and refreshed["refreshed"] is True
        assert persisted.is_set()
        assert client.get("/v1/wall/status").json()["identity_state"] == "VERIFIED_ONLINE"
        assert [call.method for call in calls] == ["POST", "GET"]


def test_unsigned_session_keeps_the_short_online_lease(isolated, monkeypatch):
    fixture = isolated["overseas"]
    calls = gateway(monkeypatch, fixture, "overseas")
    monkeypatch.setattr(offline_session, "pins", lambda: {})
    attempt = wall.begin_login()
    assert wall.complete_login("code", attempt["state"])["ok"]
    calls.clear()

    fixture["now"] += 285
    assert wall.maintenance_reason(wall.status()) == "scheduled"
    assert wall.status()["identity_state"] == "VERIFIED_ONLINE"
    fixture["now"] += 15
    assert wall.status()["identity_state"] == "EXPIRED"
    assert not calls


@pytest.mark.parametrize("mutation", ["sub", "region", "aud", "iss", "signature"])
def test_signed_receipt_tampering_rejected(isolated, mutation):
    fixture = isolated["domestic"]
    receipt = fixture["offline_session"]
    head, body, signature = receipt.split(".")
    c = claims(fixture)
    if mutation == "signature":
        signature = ("A" if signature[0] != "A" else "B") + signature[1:]
    else:
        c[mutation] = "attacker"
        body = wall._b64url(json.dumps(c).encode())
    with pytest.raises(ValueError):
        offline_session.verify(f"{head}.{body}.{signature}", region="domestic", issuer=wall.account_base_url("domestic"),
            subject=claims(fixture)["sub"], app_id="kdnawork", now=fixture["now"])


def test_unpinned_receipt_does_not_block_online_but_cannot_grant_grace(isolated, monkeypatch):
    f = isolated["overseas"]
    gateway(monkeypatch, f, "overseas")
    monkeypatch.setattr(offline_session, "pins", lambda: {})
    attempt = wall.begin_login()
    assert wall.complete_login("code", attempt["state"])["ok"]
    assert wall.status()["identity_state"] == "VERIFIED_ONLINE"
    wall._online.clear()
    assert wall.status()["identity_state"] == "EXPIRED"


def test_cancel_during_exchange_cannot_store_account(isolated, monkeypatch):
    f = isolated["overseas"]
    gateway(monkeypatch, f, "overseas")
    original = wall.httpx.post
    entered, release = threading.Event(), threading.Event()
    def paused(*args, **kwargs):
        entered.set(); release.wait(2)
        return original(*args, **kwargs)
    monkeypatch.setattr(wall.httpx, "post", paused)
    attempt = wall.begin_login()
    result = []
    worker = threading.Thread(target=lambda: result.append(wall.complete_login("code", attempt["state"])))
    worker.start(); assert entered.wait(1)
    wall.cancel_login(attempt["state"]); release.set(); worker.join(2)
    assert result[0]["ok"] is False
    assert wall.WallVault().load() is None


def test_retry_invalidates_previous_callback(isolated):
    first = wall.begin_login("domestic", "zh")
    second = wall.begin_login("overseas", "en")
    assert wall.complete_login("old-code", first["state"])["ok"] is False
    assert wall.pending_attempt()["attempt_id"] == second["state"]


@pytest.mark.parametrize("failure", ["expired", "clock", "cache", "region", "app", "sid"])
def test_offline_fail_closed(isolated, monkeypatch, failure):
    f = isolated["domestic"]
    gateway(monkeypatch, f, "domestic")
    a = wall.begin_login("domestic")
    assert wall.complete_login("code", a["state"])["ok"]
    wall._online.clear()
    session = wall.WallVault().load()
    if failure == "expired": monkeypatch.setattr(wall, "_now", lambda: f["now"] + 604801)
    elif failure == "clock": monkeypatch.setattr(wall, "_now", lambda: f["now"] - 121)
    else:
        key, value = {"cache": ("email", "tampered"), "region": ("region", "overseas"),
                      "app": ("app_id", "foreign"), "sid": ("session_id", "foreign")}[failure]
        session[key] = value
        wall.WallVault().save(session)
    assert wall.status()["signed_in"] is False
    assert wall.status()["identity_state"] == "EXPIRED"


def test_provider_unavailable_preserves_grace_but_revocation_removes_it(isolated, monkeypatch):
    f = isolated["overseas"]
    gateway(monkeypatch, f, "overseas")
    a = wall.begin_login(); assert wall.complete_login("code", a["state"])["ok"]
    monkeypatch.setattr(wall.httpx, "get", lambda *a, **k: httpx.Response(503))
    assert wall.refresh()["identity_state"] == "GRACE"
    monkeypatch.setattr(wall.httpx, "get", lambda *a, **k: httpx.Response(401))
    assert wall.refresh()["signed_in"] is False
    assert wall.status()["signed_in"] is False


def test_rescue_never_allows_production(isolated):
    assert wall.enter_rescue()["identity_state"] == "RESCUE"
    assert wall.production_allowed() is False


@pytest.mark.parametrize("method,path", [("POST", "/v1/chat/completions"), ("POST", "/v1/kdna/create"),
    ("POST", "/v1/kdna/load"), ("POST", "/v1/library/install"),
    ("POST", "/v1/library/author-create"), ("POST", "/v1/library/author-revise"),
    ("GET", "/v1/sessions"),
    ("GET", "/mobile/inbox/items/synthetic/body"), ("POST", "/v1/wall/future-production")])
def test_rescue_has_closed_production_whitelist(isolated, method, path):
    wall.enter_rescue()
    assert wall.request_allowed(method, path) is False


@pytest.mark.parametrize("method,path", [("GET", "/v1/wall/rescue/assets"), ("GET", "/v1/wall/rescue/export"),
    ("POST", "/v1/wall/rescue/delete"), ("POST", "/v1/wall/login"), ("POST", "/v1/wall/refresh")])
def test_rescue_allows_only_local_recovery_and_signin(isolated, method, path):
    wall.enter_rescue()
    assert wall.request_allowed(method, path) is True


def test_logout_invalidates_saved_receipt_replay(isolated, monkeypatch):
    f = isolated["domestic"]
    gateway(monkeypatch, f, "domestic")
    a = wall.begin_login("domestic"); assert wall.complete_login("code", a["state"])["ok"]
    old = wall.WallVault().load()
    assert wall.logout()["ok"]
    wall._revoked.clear()  # simulate a process restart
    wall.WallVault().save(old)  # replay only the old token cache
    assert wall.status()["signed_in"] is False


def test_late_refresh_cannot_restore_signed_out_identity(isolated, monkeypatch):
    f = isolated["overseas"]
    gateway(monkeypatch, f, "overseas")
    a = wall.begin_login(); assert wall.complete_login("code", a["state"])["ok"]
    original = wall.httpx.get
    entered, release = threading.Event(), threading.Event()
    def paused(*args, **kwargs):
        entered.set(); release.wait(2); return original(*args, **kwargs)
    monkeypatch.setattr(wall.httpx, "get", paused)
    result = []
    worker = threading.Thread(target=lambda: result.append(wall.refresh()))
    worker.start(); assert entered.wait(1)
    assert wall.logout()["ok"]
    release.set(); worker.join(2)
    assert result[0]["signed_in"] is False
    assert wall.WallVault().load() is None


def test_online_revocation_disables_grace_even_when_vault_delete_fails(isolated, monkeypatch):
    f = isolated["overseas"]
    gateway(monkeypatch, f, "overseas")
    a = wall.begin_login(); assert wall.complete_login("code", a["state"])["ok"]
    monkeypatch.setattr(wall.httpx, "get", lambda *a, **k: httpx.Response(401))
    monkeypatch.setattr(wall.WallVault, "clear", lambda self: False)
    assert wall.refresh()["signed_in"] is False
    wall._revoked.clear()  # deny survives a process restart through the anchor removal
    assert wall.status()["signed_in"] is False


@pytest.mark.asyncio
async def test_engine_refuses_before_recording_input_or_calling_provider(isolated):
    from coworker.engine import TurnEngine
    engine = object.__new__(TurnEngine)
    with pytest.raises(PermissionError, match="authentication_required"):
        await anext(engine.run("synthetic input"))
    assert not hasattr(engine, "messages")
    assert engine._execute_bound_sync(None) == ({"error": "authentication_required"}, "denied")


def test_http_and_socket_gate_preserve_asset_rescue(isolated, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from coworker.server import SessionManager, create_app
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    manager = SessionManager(workspace=tmp_path)
    with TestClient(create_app(manager)) as client:
        assert client.get("/v1/wall/status").status_code == 200
        assert client.get("/v1/sessions").status_code == 401
        assert client.post("/v1/kdna/create", json={}).status_code == 401
        assert client.post("/v1/wall/rescue").json()["identity_state"] == "RESCUE"
        assert client.get("/v1/wall/rescue/assets").json()["assets"] == []
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/session/synthetic"):
                pass
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/events"):
                pass


def test_recovery_exports_and_removes_the_selected_version(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from coworker.server import SessionManager, create_app
    from coworker.tools.kdna_library import KdnaLibrary

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    monkeypatch.setenv("COWORKER_API_TOKEN", "synthetic-sidecar-token")
    auth = {"X-Kdna-Work-Token": "synthetic-sidecar-token"}
    library = KdnaLibrary()
    library.assets_dir.mkdir(parents=True)
    index = library._blank_index()
    original = {}
    for asset_id, version, protected, visibility in (
        ("asset:test", "1.0.0", False, "visible"),
        ("asset:test", "1.0.1", False, "visible"),
        ("asset:private", "1.0.0", True, "visible"),
        ("asset:private", "1.0.1", True, "hidden"),
    ):
        name = f"{asset_id.replace(':', '-')}-{version}.kdna"
        data = f"{asset_id} {version}".encode()
        original[asset_id, version] = data
        (library.assets_dir / name).write_bytes(data)
        index["assets"].append({"asset_id": asset_id, "version": version, "title": "Fixture",
                                "file": f"assets/{name}", "protected": protected, "visibility": visibility})
    library._write_index(index)

    assets = "/v1/wall/rescue/assets"
    export = "/v1/wall/rescue/export"
    delete = "/v1/wall/rescue/delete"
    with TestClient(create_app(SessionManager(workspace=tmp_path))) as client:
        assert client.get(assets).status_code == 401
        assert client.get(export, params={"asset_id": "asset:test", "version": "1.0.1"}).status_code == 401
        assert client.post(delete, json={"asset_id": "asset:test", "version": "1.0.1"}).status_code == 401
        assert client.get("/v1/library/assets", headers=auth).status_code == 401
        assert client.post("/v1/wall/rescue", headers=auth).json()["identity_state"] == "RESCUE"
        listed = client.get(assets, headers=auth).json()["assets"]
        assert {(row["asset_id"], row["version"]) for row in listed} == {
            ("asset:test", "1.0.0"), ("asset:test", "1.0.1"), ("asset:private", "1.0.0"),
        }
        for asset_id, version in (("asset:test", "1.0.0"), ("asset:test", "1.0.1"), ("asset:private", "1.0.0")):
            response = client.get(export, params={"asset_id": asset_id, "version": version}, headers=auth)
            assert response.status_code == 200 and response.content == original[asset_id, version]
            assert version in response.headers["Content-Disposition"]
        assert client.get(export, params={"asset_id": "asset:private", "version": "1.0.1"}, headers=auth).status_code == 404
        assert client.get(export, params={"asset_id": "asset:test", "version": "9.0.0"}, headers=auth).status_code == 404
        ambiguous = client.get(export, params={"asset_id": "asset:test"}, headers=auth)
        assert ambiguous.status_code == 409 and ambiguous.json()["code"] == "KDNA_LIBRARY_VERSION_REQUIRED"
        assert not client.post(delete, json={"asset_id": "asset:test"}, headers=auth).json()["ok"]
        protected = client.post(delete, json={"asset_id": "asset:private", "version": "1.0.0"}, headers=auth)
        assert protected.json()["code"] == "KDNA_PROTECTION_UNINSTALL_REFUSED"
        removed = client.post(delete, json={"asset_id": "asset:test", "version": "1.0.1"}, headers=auth).json()
        assert removed["ok"] and removed["removed"]["version"] == "1.0.1"
        assert not (library.assets_dir / "asset-test-1.0.1.kdna").exists()

    monkeypatch.setattr(wall, "_rescue", False)
    with TestClient(create_app(SessionManager(workspace=tmp_path))) as client:
        assert client.post("/v1/wall/rescue", headers=auth).json()["identity_state"] == "RESCUE"
        still_there = client.get(export, params={"asset_id": "asset:test"}, headers=auth)
        assert still_there.status_code == 200 and still_there.content == original["asset:test", "1.0.0"]
        assert not client.post(delete, json={"asset_id": "asset:test", "version": "1.0.1"}, headers=auth).json()["ok"]
        legacy_remove = client.post(delete, json={"asset_id": "asset:test"}, headers=auth).json()
        assert legacy_remove["ok"] and legacy_remove["removed"]["version"] == "1.0.0"
        assert client.get(export, params={"asset_id": "asset:private", "version": "1.0.0"},
                          headers=auth).content == original["asset:private", "1.0.0"]


def test_cancel_during_secure_commit_cannot_expose_identity(isolated, monkeypatch):
    f = isolated["overseas"]
    gateway(monkeypatch, f, "overseas")
    original = wall.WallVault.save
    entered, release = threading.Event(), threading.Event()
    def paused(self, data):
        entered.set(); release.wait(2); return original(self, data)
    monkeypatch.setattr(wall.WallVault, "save", paused)
    a = wall.begin_login()
    result = []
    worker = threading.Thread(target=lambda: result.append(wall.complete_login("code", a["state"])))
    worker.start(); assert entered.wait(1)
    canceller = threading.Thread(target=lambda: wall.cancel_login(a["state"]))
    canceller.start()
    assert wall._pending_logins[a["state"]]["cancelled"].wait(1)
    release.set(); worker.join(2); canceller.join(2)
    assert result[0]["ok"] is False
    assert wall.status()["signed_in"] is False


def test_corrupt_cache_is_expired_not_an_implicit_new_install(isolated):
    wall.WallVault()._file_path.write_text("not-json")
    assert wall.status()["identity_state"] == "EXPIRED"


def test_native_browser_page_resolver_is_region_bound_and_cannot_open_arbitrary_urls(isolated):
    attempt = wall.begin_login("domestic", "en")
    assert wall.browser_destination("authorize", attempt_id=attempt["state"])["url"] == attempt["authorize_url"]
    wall.cancel_login(attempt["state"])
    assert wall.browser_destination("authorize", attempt_id=attempt["state"])["ok"] is False
    assert wall.browser_destination("https://untrusted.example") == {"ok": False, "error": "invalid_account_page"}
    assert wall.browser_destination("profile", region="domestic", lang="en")["url"] == "https://account.aikdna.cn/me?lang=en"
    assert wall.browser_destination("terms", region="overseas", lang="zh")["url"] == "https://account.aikdna.com/zh/terms?lang=zh"


@pytest.mark.parametrize("binding", [None, {}, {"app_id":"kdnawork"}, {"session_id":"synthetic"}, {"app_id":"foreign","session_id":"synthetic"}])
def test_online_proof_requires_explicit_app_and_session_binding(isolated, monkeypatch, binding):
    f = isolated["overseas"]
    gateway(monkeypatch, f, "overseas")
    monkeypatch.setattr(wall.httpx, "get", lambda *a, **k: httpx.Response(200, json={"user":{"id":claims(f)["sub"]},"session":binding}))
    attempt = wall.begin_login()
    assert wall.complete_login("code", attempt["state"])["ok"] is False
    assert wall.status()["signed_in"] is False


@pytest.mark.parametrize("new_offline_pin", [True, False])
def test_account_switch_invalidates_the_previous_identity_cache(isolated, monkeypatch, new_offline_pin):
    common_now = max(f["now"] for f in isolated.values())
    gateway(monkeypatch, isolated["domestic"], "domestic")
    monkeypatch.setattr(wall, "_now", lambda: common_now)
    a = wall.begin_login("domestic"); assert wall.complete_login("code", a["state"])["ok"]
    old = wall.WallVault().load()
    gateway(monkeypatch, isolated["overseas"], "overseas")
    monkeypatch.setattr(wall, "_now", lambda: common_now)
    if not new_offline_pin:
        monkeypatch.setattr(offline_session, "pins", lambda: {})
    b = wall.begin_login("overseas"); assert wall.complete_login("code", b["state"])["ok"]
    wall._online.clear(); wall._revoked.clear()
    wall.WallVault().save(old)
    assert wall.status()["signed_in"] is False


@pytest.mark.parametrize("incoming", [False, True])
def test_event_socket_closes_after_identity_loss(isolated, monkeypatch, tmp_path, incoming):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from coworker.server import SessionManager, create_app
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    allowed = {"value":True}
    monkeypatch.setattr(wall, "production_allowed", lambda: allowed["value"])
    manager = SessionManager(workspace=tmp_path)
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/events") as socket:
            allowed["value"] = False
            if incoming:
                socket.send_json({"type":"ping"})
            else:
                client.portal.call(manager.broadcast_event, {"type":"synthetic_after_logout"})
            with pytest.raises(WebSocketDisconnect):
                socket.receive_json()


def test_cancelled_secure_commit_cannot_be_refreshed_after_restart(isolated, monkeypatch):
    f = isolated["overseas"]
    gateway(monkeypatch, f, "overseas")
    original = wall.WallVault.save
    entered, release = threading.Event(), threading.Event()
    def paused(self, data):
        entered.set(); release.wait(2); return original(self, data)
    monkeypatch.setattr(wall.WallVault, "save", paused)
    monkeypatch.setattr(wall.WallVault, "clear", lambda self: False)
    a = wall.begin_login(); result = []
    worker = threading.Thread(target=lambda: result.append(wall.complete_login("code", a["state"])))
    worker.start(); assert entered.wait(1)
    canceller = threading.Thread(target=lambda: wall.cancel_login(a["state"]))
    canceller.start(); assert wall._pending_logins[a["state"]]["cancelled"].wait(1)
    release.set(); worker.join(2); canceller.join(2)
    assert result[0]["ok"] is False
    assert wall.WallVault()._load_raw()  # unavailable delete left physical bytes behind
    assert wall.WallVault().load() is None  # durable intent rejects them before use
    wall._online.clear(); wall._revoked.clear()  # simulate a cold process
    monkeypatch.setattr(wall, "_now", lambda: f["now"] + 1)
    assert wall.refresh()["signed_in"] is False
    assert wall.status()["signed_in"] is False
    # A fresh explicit PKCE flow can authorize the account again.
    b = wall.begin_login(); assert wall.complete_login("new-code", b["state"])["ok"]
    assert wall.status()["signed_in"] is True


@pytest.mark.parametrize("region", ["domestic", "overseas"])
def test_regional_refresh_and_logout_use_exact_gateway_contract(isolated, monkeypatch, region):
    f = isolated[region]
    calls = gateway(monkeypatch, f, region)
    a = wall.begin_login(region); assert wall.complete_login("code", a["state"])["ok"]
    session = wall.WallVault().load(); session["expires_at"] = 1; wall.WallVault().save(session)
    assert wall.refresh()["signed_in"] is True
    refresh_request = next(request for request in calls if request.url.path.endswith("/auth/refresh"))
    expected = {"refresh_token":"synthetic-refresh"}
    if region == "domestic": expected["app_id"] = "kdnawork"
    assert json.loads(refresh_request.content) == expected
    assert wall.logout()["ok"]
    request = calls[-1]
    assert request.url.path == "/api/v1/auth/logout"
    assert request.headers["Authorization"] == "Bearer synthetic-access"
    assert json.loads(request.content) == {"refresh_token": "synthetic-refresh"}


def test_session_socket_cannot_send_late_output_after_identity_loss(isolated, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from coworker.server import SessionManager, create_app
    from coworker.providers import ProviderClient, ModelCapabilities
    class NoCallProvider(ProviderClient):
        def complete(self, **kwargs):
            raise AssertionError("must not call a model")
        def capabilities(self, model):
            return ModelCapabilities()
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    allowed = {"value":True}
    monkeypatch.setattr(wall, "production_allowed", lambda: allowed["value"])
    manager = SessionManager(workspace=tmp_path, provider=NoCallProvider())
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/synthetic") as socket:
            assert socket.receive_json()["type"] == "ready"
            allowed["value"] = False
            client.portal.call(manager.broadcast_session, "synthetic", {"type":"synthetic_after_logout"})
            with pytest.raises(WebSocketDisconnect):
                socket.receive_json()
