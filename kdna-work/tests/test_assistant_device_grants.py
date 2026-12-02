"""Internal consent only: real Manager/identity/device persistence, zero models."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from coworker import account_wall, devices
from coworker.assistant_device_grants import AssistantDeviceGrants, AssistantGrantError
from coworker.devices import DeviceRegistry
from coworker.edge.service import encode_bundle
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord
from coworker.super_assistant import AssistantIdentityError


class NeverProvider:
    calls = 0

    def complete(self, **kwargs):
        self.calls += 1
        raise AssertionError("consent must never execute a task")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    current = {"enabled": True, "signed_in": True, "user_id": "account-a"}
    monkeypatch.setattr(account_wall, "status", lambda: dict(current))
    monkeypatch.setattr(account_wall, "wall_enabled", lambda: True)
    provider = NeverProvider()
    manager = SessionManager(data_dir=state, provider=provider)
    identity = manager.assistant_access.store.save("account-a", "小知")
    context = manager.assistant_access.context_for("account-a")
    # Production local pairing workflow, not fabricated Device/Grant objects.
    challenge = manager.begin_device_pairing()
    key = encode_bundle(bytes(range(32)), bytes(range(32, 64)))
    submitted = manager.submit_device_pairing(pairing_id=challenge["pairing_id"], code=challenge["code"],
                                             device_name="测试手机", platform="ios", public_key=key)
    assert submitted["ok"]
    paired = asyncio.run(manager.decide_device_pairing(challenge["pairing_id"], approve=True))
    assert paired["ok"]
    yield manager, manager.assistant_access.device_grants, current, context, paired["device"]["device_id"], identity
    assert provider.calls == 0
    assert not manager._engines
    assert not manager._task_jobs


def test_create_check_revoke_reopen_and_private_views(setup):
    manager, grants, _, ctx, did, identity = setup
    before = manager.devices.path.read_bytes()
    assert grants.lookup(did, ctx) is None
    with pytest.raises(AssistantGrantError):
        grants.check(did, ctx, "forged")
    first = grants.create(did, ctx)
    assert first.assistant_id == identity["id"] and first.subject == "account-a"
    assert grants.check(did, ctx, first.id) == first
    assert grants.create(did, ctx) == first
    assert grants.path.stat().st_mode & 0o777 == 0o600
    assert manager.devices.path.read_bytes() == before
    client = TestClient(create_app(manager))
    response = client.get("/v1/devices")
    assert response.status_code == 200 and did in response.text
    views = str(manager.devices.get(did).view()) + str(response.json())
    assert first.id not in views and "pairing_fingerprint" not in views and "registration_incarnations" not in views
    assert client.get("/v1/employees").json()["employees"] == []
    reopened = SessionManager(data_dir=manager.data_dir, provider=NeverProvider())
    fresh = reopened.assistant_access.context_for("account-a")
    service = reopened.assistant_access.device_grants
    assert service.check(did, fresh, first.id) == first
    with pytest.raises(AssistantIdentityError):
        service.check(did, ctx, first.id)  # no browser context survives restart
    service.revoke(did, fresh, first.id)
    revoked = service.path.read_bytes()
    service.revoke(did, fresh, first.id)
    assert service.path.read_bytes() == revoked
    with pytest.raises(AssistantGrantError):
        service.check(did, fresh, first.id)
    second = service.create(did, fresh)
    assert second.id != first.id and second.version == first.version + 1
    with pytest.raises(AssistantGrantError):
        service.revoke(did, fresh, first.id)
    assert service.check(did, fresh, second.id) == second


def test_relay_account_hint_never_grants_consent(setup):
    manager, grants, _, ctx, _, _ = setup
    hinted = manager.devices.note_relay_pairing(pairing_id="hint", device_name="自报账号", platform="ios",
                                               public_key="synthetic-key", account_id="account-a")
    assert hinted["ok"]
    paired = manager.devices.decide_pairing("hint", approve=True)
    did = paired["device"]["device_id"]
    assert grants.lookup(did, ctx) is None
    with pytest.raises(AssistantGrantError):
        grants.check(did, ctx, "phone-supplied-id")
    assert not grants.path.exists()


@pytest.mark.parametrize("case", ["signed-out", "wrong-account", "empty-account", "old-context", "vault", "no-identity", "damaged-identity", "employee-conflict"])
def test_invalid_authority_cannot_create_or_check(setup, case):
    manager, grants, current, ctx, did, identity = setup
    first = grants.create(did, ctx)
    before = grants.path.read_bytes()
    if case == "signed-out":
        current["signed_in"] = False
    elif case == "wrong-account":
        current["user_id"] = "account-b"
        manager.assistant_access.store.save("account-b", "B")
        ctx = manager.assistant_access.context_for("account-b")
    elif case == "empty-account":
        manager.devices.register(device_id=did, device_name="legacy", account_id="")
    elif case == "old-context":
        manager.assistant_access.invalidate()
        manager.assistant_access.context_for("account-a")
    elif case == "vault":
        current["vault_unavailable"] = True
    elif case == "no-identity":
        manager.assistant_access.store.path.unlink()
    elif case == "damaged-identity":
        manager.assistant_access.store.path.write_bytes(b"")
    else:
        manager.employees.create({"id": identity["id"], "name": "ordinary", "persona": "cowork"})
    for operation in (lambda: grants.create(did, ctx), lambda: grants.check(did, ctx, first.id), lambda: grants.revoke(did, ctx, first.id)):
        with pytest.raises(AssistantIdentityError):
            operation()
    assert grants.path.read_bytes() == before


def test_account_lifecycle_preserves_consent_not_old_context(setup, monkeypatch):
    manager, grants, current, ctx, did, identity = setup
    first = grants.create(did, ctx)
    before = grants.path.read_bytes()
    client = TestClient(create_app(manager))
    monkeypatch.setattr(account_wall, "refresh", lambda: {"ok": True})
    assert client.post("/v1/wall/refresh").json()["ok"]
    assert grants.check(did, ctx, first.id) == first
    monkeypatch.setattr(account_wall, "logout", lambda: (current.update(signed_in=False) or {"ok": True}))
    assert client.post("/v1/wall/logout").json()["ok"]
    with pytest.raises(AssistantIdentityError):
        grants.check(did, ctx, first.id)
    current.update(signed_in=True, user_id="account-a")
    fresh = manager.assistant_access.context_for("account-a")
    assert fresh != ctx and grants.check(did, fresh, first.id) == first
    current["user_id"] = "account-b"
    other = manager.assistant_access.context_for("account-b")
    with pytest.raises(AssistantIdentityError):
        grants.lookup(did, other)
    current["user_id"] = "account-a"
    again = manager.assistant_access.context_for("account-a")
    assert again != fresh and grants.check(did, again, first.id) == first
    manager.assistant_access.store.save("account-a", "知知", rename=True, identity_id=identity["id"])
    assert grants.check(did, again, first.id) == first
    assert grants.path.read_bytes() == before


def test_device_revoke_reregister_key_change_and_restart(setup):
    manager, grants, _, ctx, did, _ = setup
    first = grants.create(did, ctx)
    original = manager.devices.get(did)
    manager.devices.revoke(did)
    with pytest.raises(AssistantGrantError, match="inactive"):
        grants.check(did, ctx, first.id)
    # Same ID/key/timestamp must still be a new pairing; token generations are unrelated.
    manager.devices._clock = lambda: 1.0
    manager.devices.register(device_id=did, device_name="new", account_id="account-a", public_key=original.public_key)
    second = grants.create(did, ctx)
    manager.devices.register(device_id=did, device_name="new", account_id="account-a", public_key=original.public_key)
    manager.devices = DeviceRegistry(manager.devices.path)
    with pytest.raises(AssistantGrantError, match="binding_changed"):
        grants.check(did, ctx, second.id)
    third = grants.create(did, ctx)
    assert len({first.id, second.id, third.id}) == 3
    manager.devices.get(did).public_key = "changed-approved-bundle"
    manager.devices._save()
    with pytest.raises(AssistantGrantError, match="binding_changed"):
        grants.check(did, ctx, third.id)


def test_relay_token_generation_and_activity_do_not_revoke_grant(setup):
    manager, grants, _, ctx, did, _ = setup
    first = grants.create(did, ctx)
    manager.devices._relay_generations[did] = 42
    manager.devices.touch(did)
    manager.devices = DeviceRegistry(manager.devices.path)
    assert grants.check(did, ctx, first.id) == first


def test_legacy_pairing_is_read_only_and_restart_stable(setup):
    manager, grants, _, ctx, did, _ = setup
    raw = json.loads(manager.devices.path.read_text())
    raw.pop("registration_incarnations")
    # An old Device can omit optional fields; reading does not add them to disk.
    for row in raw["devices"]:
        row.pop("revoked_reason", None)
    manager.devices.path.write_text(json.dumps(raw))
    manager.devices = DeviceRegistry(manager.devices.path)
    before = manager.devices.path.read_bytes()
    grant = grants.create(did, ctx)
    manager.devices = DeviceRegistry(manager.devices.path)
    assert grants.check(did, ctx, grant.id) == grant
    assert manager.devices.path.read_bytes() == before


@pytest.mark.parametrize("damage", ["missing", "garbage", "missing-device", "uncommitted-device"])
def test_pairing_must_be_durable_and_readable(setup, damage):
    manager, grants, _, ctx, did, _ = setup
    first = grants.create(did, ctx)
    before = grants.path.read_bytes()
    if damage == "missing":
        manager.devices.path.unlink()
    elif damage == "garbage":
        manager.devices.path.write_text("broken")
    elif damage == "missing-device":
        raw = json.loads(manager.devices.path.read_text())
        raw["devices"] = []
        manager.devices.path.write_text(json.dumps(raw))
    else:
        manager.devices.get(did).public_key = "not-persisted"
    for operation in (lambda: grants.create(did, ctx), lambda: grants.check(did, ctx, first.id)):
        with pytest.raises(AssistantGrantError, match="pairing_unavailable"):
            operation()
    assert grants.path.read_bytes() == before


def test_invalid_device_identifier_cannot_poison_store(setup):
    _, grants, _, ctx, _, _ = setup
    for value in (None, "", 7, ["device"]):
        with pytest.raises(AssistantGrantError, match="device_unavailable"):
            grants.create(value, ctx)
    assert not grants.path.exists()


@pytest.mark.parametrize("damage", ["missing", "empty", "schema", "record", "duplicate", "marker"])
def test_grant_damage_never_recreated(setup, damage):
    _, grants, _, ctx, did, _ = setup
    grant = grants.create(did, ctx)
    raw = json.loads(grants.path.read_text())
    if damage == "missing":
        grants.path.unlink()
    elif damage == "empty":
        grants.path.write_text("")
    elif damage == "marker":
        grants.marker.unlink()
    else:
        if damage == "schema":
            raw["schema"] = 22
        elif damage == "record":
            del raw["grants"][0]["subject"]
        else:
            raw["grants"].append(raw["grants"][0])
        grants.path.write_text(json.dumps(raw))
    for operation in (lambda: grants.create(did, ctx), lambda: grants.check(did, ctx, grant.id), lambda: grants.revoke(did, ctx, grant.id)):
        with pytest.raises(AssistantGrantError, match="store_unavailable"):
            operation()


def test_write_failure_does_not_claim_success_or_poison_cache(setup, monkeypatch):
    from coworker import assistant_device_grants as module
    _, grants, _, ctx, did, _ = setup
    first = grants.create(did, ctx)
    before = grants.path.read_bytes()
    real_write = module.write_private_text
    monkeypatch.setattr(module, "write_private_text", lambda *a: (_ for _ in ()).throw(OSError("synthetic disk failure")))
    with pytest.raises(AssistantGrantError, match="write_failed"):
        grants.revoke(did, ctx, first.id)
    assert grants.path.read_bytes() == before
    # Failed revocation is explicitly not a committed revoke; retry succeeds.
    assert grants.check(did, ctx, first.id) == first
    monkeypatch.setattr(module, "write_private_text", real_write)
    grants.revoke(did, ctx, first.id)
    before = grants.path.read_bytes()
    monkeypatch.setattr(module, "write_private_text", lambda *a: (_ for _ in ()).throw(OSError()))
    with pytest.raises(AssistantGrantError, match="write_failed"):
        grants.create(did, ctx)
    assert grants.path.read_bytes() == before
    with pytest.raises(AssistantGrantError):
        grants.check(did, ctx, first.id)


def test_first_write_crash_fails_closed(setup, monkeypatch):
    from coworker import assistant_device_grants as module
    _, grants, _, ctx, did, _ = setup
    with monkeypatch.context() as patch:
        patch.setattr(module, "write_private_text", lambda *a: (_ for _ in ()).throw(OSError()))
        with pytest.raises(AssistantGrantError, match="write_failed"):
            grants.create(did, ctx)
    assert grants.marker.exists() and not grants.path.exists()
    with pytest.raises(AssistantGrantError, match="store_unavailable"):
        AssistantDeviceGrants(grants.access).create(did, ctx)


@pytest.mark.parametrize("after_replace", [False, True])
def test_pairing_partial_write_never_revives_revoked_grant(setup, monkeypatch, after_replace):
    manager, grants, _, ctx, did, _ = setup
    first = grants.create(did, ctx)
    manager.devices.revoke(did)
    before = manager.devices.path.read_bytes()
    real_write = devices.write_private_text
    def fail(path, content):
        if after_replace:
            real_write(path, content)
        raise OSError("synthetic registration write failure")
    with monkeypatch.context() as patch:
        patch.setattr(devices, "write_private_text", fail)
        with pytest.raises(OSError):
            manager.devices.register(device_id=did, device_name="re-pair", account_id="account-a", public_key="new-bundle")
    with pytest.raises(AssistantGrantError):
        grants.check(did, ctx, first.id)
    manager.devices = DeviceRegistry(manager.devices.path)
    with pytest.raises(AssistantGrantError):
        grants.check(did, ctx, first.id)
    if not after_replace:
        assert manager.devices.path.read_bytes() == before


def test_concurrent_create_revoke_and_stale_revoke(setup):
    manager, grants, _, ctx, did, _ = setup
    # Separate actual Manager/access instances share persistence, not just one
    # object's lock or cache (production still has a single state-owner process).
    peers = [SessionManager(data_dir=manager.data_dir, provider=NeverProvider()) for _ in range(3)]
    services = [(peer.assistant_access.device_grants, peer.assistant_access.context_for("account-a")) for peer in peers]
    with ThreadPoolExecutor(max_workers=8) as pool:
        created = list(pool.map(lambda i: services[i % 3][0].create(did, services[i % 3][1]), range(16)))
    assert len({grant.id for grant in created}) == 1
    first = created[0]
    def action(i):
        service, context = services[i % 3]
        try:
            return service.revoke(did, context, first.id) if i % 2 else service.create(did, context)
        except AssistantGrantError as exc:
            assert str(exc) == "assistant_grant_unavailable"
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(action, range(24)))
    final = grants.create(did, ctx)
    assert final.id != first.id
    with pytest.raises(AssistantGrantError):
        grants.revoke(did, ctx, first.id)
    assert grants.check(did, ctx, final.id) == final


def test_grants_do_not_migrate_old_work_or_authorize_sibling_device(setup):
    manager, grants, _, ctx, did, _ = setup
    manager.session_store.save(SessionRecord("old-chat", "/synthetic", "stub", "default",
                                            messages=[{"role": "user", "content": "旧内容"}]))
    manager.tasks.accept(task_id="old-task", device_id=did, text="旧派活", nonce="old")
    paths = [manager.devices.path, manager.tasks.path, manager.assistant_access.store.path,
             manager.data_dir / "conversations" / "old-chat.jsonl"]
    before = {path: path.read_bytes() for path in paths}
    grant = grants.create(did, ctx)
    grants.revoke(did, ctx, grant.id)
    assert {path: path.read_bytes() for path in paths} == before
    assert manager.session_store.load("old-chat").assistant_id == ""
    sibling = manager.devices.register(device_name="second", account_id="account-a")
    assert grants.lookup(sibling.device_id, ctx) is None
    with pytest.raises(AssistantGrantError):
        grants.check(sibling.device_id, ctx, grant.id)
