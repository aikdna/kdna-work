"""Real internal admission/claim stores; no phone routing or model execution."""
import asyncio
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from coworker import account_wall, tasks as tasks_module
from coworker.assistant_access import request_lease
from coworker.assistant_tasks import AssistantTaskPermit
from coworker.mobile_relay import encode_task_payload
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord
from coworker.super_assistant import AssistantIdentityError
from coworker.tasks import TaskRefused, new_task_id, task_item_id, task_result_view, task_session_id
from test_assistant_device_grants import NeverProvider


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KDNWORK_EDGE_MODE", "plain")
    current = {"enabled": True, "signed_in": True, "user_id": "account-a"}
    monkeypatch.setattr(account_wall, "status", lambda: dict(current))
    provider = NeverProvider()
    manager = SessionManager(data_dir=tmp_path / "state", provider=provider, model="synthetic")
    identity = manager.assistant_access.store.save("account-a", "向北")
    context = manager.assistant_access.context_for("account-a")
    paired = []
    for name in ("phone-one", "phone-two"):
        challenge = manager.devices.begin_pairing(account_id="account-a")
        assert manager.devices.submit_pairing(pairing_id=challenge["pairing_id"], code=challenge["code"],
                                             device_name=name, account_id="account-a")["ok"]
        decision = manager.devices.decide_pairing(challenge["pairing_id"], approve=True)
        did = decision["device"]["device_id"]
        grant = manager.assistant_access.device_grants.create(did, context)
        paired.append((did, decision["credentials"]["access_token"], grant))
    state = SimpleNamespace(manager=manager, service=manager.assistant_tasks, current=current,
                            ctx=context, identity=identity, paired=paired, executions=[])
    yield state
    assert provider.calls == 0
    assert not manager._task_jobs
    assert not manager._engines
    assert not manager.inbox.list()


def frame(s, *, task_id=None, text="仅属于甲的任务材料", nonce=None, device=0):
    tid = task_id or new_task_id()
    did, token, _ = s.paired[device]
    return {"provider": "mobile", "kind": "answer", "device_id": did, "device_token": token,
            "item_id": task_item_id(tid), "revision": 1, "client_nonce": nonce or tid,
            "resolution": encode_task_payload(task_id=tid, text=text, nonce=nonce or tid)}


def execute_boundary(s, permit):
    with s.service.boundary(permit) as record:
        s.executions.append(record.task_id)


def test_admit_retry_claim_check_finish_and_no_public_binding(setup):
    s = setup
    f = frame(s)
    record, created = s.service.admit(f)
    assert created and record.assistant_prepared
    before = s.manager.tasks.path.read_bytes()
    again, created = s.service.admit(f)
    assert not created and again == record and s.manager.tasks.path.read_bytes() == before
    assert s.manager.session_store.load(record.session_id).assistant_id == s.identity["id"]
    assert all(key not in record.view() for key in ("assistant_binding", "assistant_prepared"))
    assert s.paired[0][2].id not in str(record.view())
    with pytest.raises(TaskRefused, match="尚未启用"):
        task_result_view(record)
    permit = s.service.claim(record.task_id)
    assert not hasattr(permit, "context")
    execute_boundary(s, permit)
    assert s.executions == [record.task_id]
    with pytest.raises(TaskRefused):
        s.service.claim(record.task_id)
    forged = AssistantTaskPermit(permit.task_id, permit.binding, permit.epoch)
    with pytest.raises(TaskRefused):
        execute_boundary(s, forged)
    s.service.finish(permit)
    with pytest.raises(TaskRefused):
        execute_boundary(s, permit)
    assert s.executions == [record.task_id]
    assert s.manager.tasks.get(record.task_id).state == "cancelled"


@pytest.mark.parametrize("case", ["device", "text", "nonce", "id-with-nonce", "account", "ordinary-task", "ordinary-session", "assistant-session", "orphan-log"])
def test_collision_cannot_read_rebind_or_upgrade(setup, case):
    s = setup
    tid = new_task_id()
    f = frame(s, task_id=tid, nonce="original")
    sid = task_session_id(tid)
    if case == "ordinary-task":
        s.manager.tasks.accept(task_id=tid, text="old ordinary", device_id=s.paired[0][0], nonce="original")
    elif case in {"ordinary-session", "assistant-session"}:
        record = SessionRecord(sid, "", "synthetic", "interactive")
        if case == "assistant-session":
            s.manager.session_store.create_assistant_session(replace(record, assistant_id=s.identity["id"]))
        else:
            s.manager.session_store.save(record)
    elif case == "orphan-log":
        s.manager.session_store._file(sid).write_text('{"role":"user","content":"orphan"}\n')
    else:
        s.service.admit(f)
    before = s.manager.tasks.path.read_bytes() if s.manager.tasks.path.exists() else None
    original_log = s.manager.session_store._file(sid).read_bytes() if s.manager.session_store._file(sid).exists() else None
    if case == "device":
        f = frame(s, task_id=tid, nonce="original", device=1)
    elif case == "text":
        f = frame(s, task_id=tid, nonce="original", text="replace")
    elif case == "nonce":
        f = frame(s, task_id=tid, nonce="changed")
    elif case == "id-with-nonce":
        f = frame(s, nonce="original")
    elif case == "account":
        s.current["user_id"] = "account-b"
        s.manager.assistant_access.store.save("account-b", "另一位")
    with pytest.raises((TaskRefused, AssistantIdentityError)) as refused:
        s.service.admit(f)
    assert "仅属于甲" not in str(refused.value) and s.paired[0][0] not in str(refused.value)
    assert (s.manager.tasks.path.read_bytes() if s.manager.tasks.path.exists() else None) == before
    assert (s.manager.session_store._file(sid).read_bytes() if s.manager.session_store._file(sid).exists() else None) == original_log


@pytest.mark.parametrize("case", ["logout", "switch", "regrant", "device-revoke", "re-pair", "damaged-identity", "employee-collision", "cancel", "takeover", "answered"])
def test_permission_revoked_before_synthetic_boundary(setup, case):
    s = setup
    record, _ = s.service.admit(frame(s))
    permit = s.service.claim(record.task_id)
    execute_boundary(s, permit)
    did, _, grant = s.paired[0]
    if case == "logout":
        s.manager.assistant_access.invalidate()
        s.current["signed_in"] = False
        s.manager.assistant_access.refresh()
        s.current["signed_in"] = True
        s.manager.assistant_access.context_for("account-a")
    elif case == "switch":
        s.current["user_id"] = "account-b"
        s.manager.assistant_access.refresh()
        s.current["user_id"] = "account-a"
        s.manager.assistant_access.refresh()
    elif case == "regrant":
        grants = s.manager.assistant_access.device_grants
        grants.revoke(did, s.ctx, grant.id)
        assert grants.create(did, s.ctx).id != grant.id
    elif case == "device-revoke":
        s.manager.devices.revoke(did)
    elif case == "re-pair":
        s.manager.devices.register(device_id=did, device_name="new", account_id="account-a")
    elif case == "damaged-identity":
        s.manager.assistant_access.store.path.write_bytes(b"")
    elif case == "employee-collision":
        s.manager.employees.create({"id": s.identity["id"], "name": "ordinary", "persona": "cowork"})
    elif case == "cancel":
        s.manager.tasks.mark_cancelled(record.task_id)
    elif case == "takeover":
        s.manager.tasks.mark_taken_over(record.task_id)
    else:
        s.manager.tasks.mark_answered(record.task_id, result_text="synthetic terminal")
    with pytest.raises((TaskRefused, AssistantIdentityError)):
        execute_boundary(s, permit)
    with pytest.raises((TaskRefused, AssistantIdentityError)):
        s.service.claim(record.task_id)
    assert len(s.executions) == 1


def test_refresh_and_rename_keep_permit_but_regrant_never_rebinds_task(setup):
    s = setup
    f = frame(s)
    record, _ = s.service.admit(f)
    permit = s.service.claim(record.task_id)
    s.manager.assistant_access.refresh()
    s.manager.assistant_access.store.save("account-a", "知知", rename=True, identity_id=s.identity["id"])
    execute_boundary(s, permit)
    did, _, grant = s.paired[0]
    s.manager.assistant_access.device_grants.revoke(did, s.ctx, grant.id)
    s.manager.assistant_access.device_grants.create(did, s.ctx)
    before = s.manager.tasks.path.read_bytes()
    with pytest.raises(TaskRefused):
        s.service.admit(f)
    assert s.manager.tasks.path.read_bytes() == before
    assert s.manager.tasks.get(record.task_id).assistant_binding.grant_id == grant.id


def test_restart_requires_explicit_claim_and_never_reclaims_running(setup):
    s = setup
    running, _ = s.service.admit(frame(s))
    queued, _ = s.service.admit(frame(s))
    old = s.service.claim(running.task_id)
    reopened = SessionManager(data_dir=s.manager.data_dir, provider=NeverProvider())
    assert not reopened._task_jobs and not reopened._engines
    assert reopened.assistant_tasks._permits == {}
    with pytest.raises(TaskRefused):
        reopened.assistant_tasks.check(old)
    with pytest.raises(TaskRefused):
        reopened.assistant_tasks.claim(running.task_id)
    fresh = reopened.assistant_tasks.claim(queued.task_id)
    assert reopened.assistant_tasks.check(fresh).task_id == queued.task_id
    reopened.assistant_tasks.finish(fresh)


def test_public_reads_actions_and_legacy_runner_refuse_new_subject(setup):
    s = setup
    f = frame(s)
    record, _ = s.service.admit(f)
    permit = s.service.claim(record.task_id)
    client = TestClient(create_app(s.manager))
    headers = {"X-Assistant-Context": s.ctx}
    assert record.task_id in client.get("/v1/tasks", headers=headers).text
    for value in ("subject", "grant_id", "pairing_fingerprint", s.paired[0][2].id):
        assert value not in client.get("/v1/tasks", headers=headers).text
    s.current["user_id"] = "account-b"
    other = s.manager.assistant_access.context_for("account-b")
    other_headers = {"X-Assistant-Context": other}
    for header in ({}, headers, other_headers):
        response = client.get("/v1/tasks", headers=header)
        assert response.json()["tasks"] == [] and response.json()["counts"] == {}
        for action in ("cancel", "takeover"):
            result = client.post(f"/v1/tasks/{record.task_id}/{action}", headers=header)
            assert result.status_code in {403, 404} and record.text not in result.text
        assert client.get(f"/v1/sessions/{record.session_id}/messages", headers=header).status_code == 403
    assert s.manager.task_snapshot()["count"] == 0
    assert s.manager.assistant_access.filter({"task_id": record.task_id, "text": record.text}) is None
    assert s.manager.assistant_access.filter({"item_id": task_item_id(record.task_id), "action": "task"}) is None
    for call in (lambda: s.manager.task_runner.start(record.task_id),
                 lambda: asyncio.run(s.manager.task_runner.run(record.task_id)),
                 lambda: asyncio.run(s.manager._publish_task_result(record.task_id)),
                 lambda: s.manager.get_engine(record.session_id)):
        with pytest.raises((TaskRefused, AssistantIdentityError)):
            call()
    # Existing normal mobile entry does not return its bound task or execute it.
    before = s.manager.tasks.path.read_bytes()
    result = asyncio.run(s.manager.accept_mobile_frame(f))
    assert not result["ok"] and record.text not in str(result)
    assert s.manager.tasks.path.read_bytes() == before
    # Owner can cancel locally, but no result Inbox/queue is manufactured.
    s.current["user_id"] = "account-a"
    fresh = s.manager.assistant_access.context_for("account-a")
    response = client.post(f"/v1/tasks/{record.task_id}/cancel", headers={"X-Assistant-Context": fresh})
    assert response.status_code == 200 and response.json()["task"]["state"] == "cancelled"
    assert not s.manager.inbox.list()


@pytest.mark.parametrize("phase", ["task-write", "session-create", "prepared-write", "claim-write"])
def test_partial_write_never_yields_permission_and_recovery_validates_binding(setup, monkeypatch, phase):
    s = setup
    f = frame(s)
    tid = json.loads(f["resolution"])["task_id"]
    if phase == "claim-write":
        s.service.admit(f)
    original_write = tasks_module.write_private_text
    count = 0
    def failing_write(*args):
        nonlocal count
        count += 1
        if phase in {"task-write", "claim-write"} or count == 2:
            raise OSError("synthetic write error")
        return original_write(*args)
    with monkeypatch.context() as patch:
        if phase == "session-create":
            patch.setattr(s.manager.session_store, "create_assistant_session", lambda *a: (_ for _ in ()).throw(OSError()))
        else:
            patch.setattr(tasks_module, "write_private_text", failing_write)
        with pytest.raises(OSError):
            s.service.claim(tid) if phase == "claim-write" else s.service.admit(f)
    assert s.service._permits == {}
    with pytest.raises(TaskRefused):
        s.service.claim(tid)
    reopened = SessionManager(data_dir=s.manager.data_dir, provider=NeverProvider())
    assert not reopened._engines and not reopened._task_jobs
    # Explicit repeat can complete only this original consent/session; no replay starts.
    restored, _ = reopened.assistant_tasks.admit(f)
    assert restored.assistant_prepared and restored.assistant_binding.grant_id == s.paired[0][2].id
    assert not reopened._engines


def test_concurrent_admit_claim_and_immutable_binding(setup):
    s = setup
    f = frame(s)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: s.service.admit(f), range(12)))
    assert sum(created for _, created in results) == 1
    tid = results[0][0].task_id
    def claim(_):
        try:
            return s.service.claim(tid)
        except TaskRefused:
            return None
    with ThreadPoolExecutor(max_workers=6) as pool:
        permits = [p for p in pool.map(claim, range(12)) if p is not None]
    assert len(permits) == 1
    original = s.manager.tasks.get(tid)
    for change in (None, replace(original.assistant_binding, grant_id="different")):
        altered = copy.deepcopy(original)
        altered.assistant_binding = change
        s.manager.tasks._tasks[tid] = altered
        with pytest.raises(TaskRefused):
            s.service.check(permits[0])
        before = s.manager.tasks.path.read_bytes()
        assert not s.service.visible(altered)
        with pytest.raises(TaskRefused):
            s.manager.tasks._save()
        assert s.manager.tasks.path.read_bytes() == before
    s.manager.tasks._tasks[tid] = original


@pytest.mark.parametrize("write_number", [1, 2, 3])
def test_error_after_replace_has_no_permission_and_restart_does_not_replay(setup, monkeypatch, write_number):
    s = setup
    f = frame(s)
    tid = json.loads(f["resolution"])["task_id"]
    original = tasks_module.write_private_text
    calls = 0
    def interrupted(*args):
        nonlocal calls
        calls += 1
        result = original(*args)
        if calls == write_number:
            raise OSError("error after committed replace")
        return result
    with monkeypatch.context() as patch:
        patch.setattr(tasks_module, "write_private_text", interrupted)
        with pytest.raises(OSError):
            s.service.admit(f)
            s.service.claim(tid)
    assert s.service._permits == {} and not s.executions
    with pytest.raises(TaskRefused):
        s.service.claim(tid)
    reopened = SessionManager(data_dir=s.manager.data_dir, provider=NeverProvider())
    assert not reopened._engines and not reopened._task_jobs and not reopened.assistant_tasks._permits
    if write_number == 3:
        with pytest.raises(TaskRefused):
            reopened.assistant_tasks.claim(tid)
    else:
        # Explicit completion of admission, bound to the exact original grant.
        restored, created = reopened.assistant_tasks.admit(f)
        assert not created and restored.assistant_prepared


@pytest.mark.parametrize("malformation", ["token", "item", "kind", "payload", "identity-field"])
def test_existing_ingress_gates_cannot_be_skipped(setup, malformation):
    s = setup
    f = frame(s)
    if malformation == "token":
        f["device_token"] = "not-a-device-credential"
    elif malformation == "item":
        f["item_id"] = task_item_id(new_task_id())
    elif malformation == "kind":
        f["kind"] = "pair_request"
    elif malformation == "payload":
        f["resolution"] = "broken json"
    else:
        body = json.loads(f["resolution"])
        body["assistant_id"] = s.identity["id"]
        f["resolution"] = json.dumps(body)
    with pytest.raises(TaskRefused):
        s.service.admit(f)
    assert not s.manager.tasks.list() and not s.manager.session_store.list()


def test_cached_engine_and_orphan_private_binding_never_fall_back(setup):
    s = setup
    record, _ = s.service.admit(frame(s))
    before = s.manager.tasks.path.read_bytes()
    s.manager._engines[record.session_id] = SimpleNamespace(assistant_id="")
    try:
        with pytest.raises(TaskRefused):
            s.service.claim(record.task_id)
        with pytest.raises(AssistantIdentityError):
            s.manager.get_engine(record.session_id)
    finally:
        s.manager._engines.clear()
    assert s.manager.tasks.path.read_bytes() == before
    # Damaging the task binding cannot demote the already bound session to code.
    s.manager.tasks.get(record.task_id).assistant_binding = None
    with pytest.raises(TaskRefused):
        asyncio.run(s.manager.task_runner.run(record.task_id))
    with pytest.raises(AssistantIdentityError):
        s.manager.get_engine(record.session_id)


def test_old_rows_and_jsonl_preserved_and_plain_dispatch_not_upgraded(setup, monkeypatch):
    s = setup
    old = s.manager.tasks.accept(task_id=new_task_id(), text="old", device_id=s.paired[0][0], nonce="old")[0]
    s.manager.session_store.save(SessionRecord("old", "/synthetic", "stub", "interactive",
                                             messages=[{"role": "user", "content": "old"}]))
    before = old.to_dict()
    log = s.manager.session_store._file("old").read_bytes()
    s.service.admit(frame(s))
    assert s.manager.tasks.get(old.task_id).to_dict() == before
    assert s.manager.session_store._file("old").read_bytes() == log
    started = []
    monkeypatch.setattr(s.manager, "_start_task", started.append)
    result = asyncio.run(s.manager.accept_mobile_frame(frame(s)))
    assert result["ok"] and len(started) == 1
    assert s.manager.tasks.get(started[0]).assistant_binding is None


def test_real_sealed_ingress_reuses_authentication_without_running(setup, monkeypatch):
    from coworker.edge import DIRECTION_TO_DESKTOP, EdgeKeyRing, EdgeParty, seal_content_frame
    from coworker.edge.service import encode_bundle, EdgeService
    from coworker.edge.sealed import SealedRefused
    from coworker.edge import crypto
    s = setup
    monkeypatch.setenv("KDNWORK_EDGE_MODE", "sealed")
    s.manager.edge = EdgeService(registry=s.manager.devices)
    phone = EdgeKeyRing(identity_ikm=b"\x67" * 32, window_seconds=96 * 3600.0)
    did, _, _ = s.paired[0]
    s.manager.devices.get(did).public_key = encode_bundle(phone.identity_public, phone.primary.public)
    s.manager.devices._save()
    s.manager.assistant_access.device_grants.create(did, s.ctx)
    inner = frame(s)
    party = EdgeParty(signer_id="phone", identity_ikm=phone.identity_private_ikm(),
                      dh_ikm=phone.primary.ikm, epoch=phone.primary.epoch,
                      epoch_until=int(phone.now() + phone.window_seconds))
    sealed = seal_content_frame(inner, {key: inner[key] for key in (
        "provider", "device_id", "device_token", "item_id", "revision", "client_nonce")},
        party=party, recipient_public=crypto.derive_public(s.manager.edge.ring.primary.ikm),
        direction=DIRECTION_TO_DESKTOP)
    record, created = s.service.admit(sealed)
    assert created and record.assistant_prepared
    before = s.manager.tasks.path.read_bytes()
    with pytest.raises(SealedRefused):
        s.service.admit({**sealed, "item_id": task_item_id(new_task_id())})
    assert s.manager.tasks.path.read_bytes() == before


def test_task_without_session_is_private_and_existing_ordinary_cannot_gain_binding(setup, monkeypatch):
    s = setup
    f = frame(s)
    with monkeypatch.context() as patch:
        patch.setattr(s.manager.session_store, "create_assistant_session", lambda *a: (_ for _ in ()).throw(OSError()))
        with pytest.raises(OSError):
            s.service.admit(f)
    task = s.manager.tasks.list()[0]
    assert s.manager.session_store.load(task.session_id) is None
    client = TestClient(create_app(s.manager))
    assert client.get("/v1/tasks").json()["tasks"] == []
    assert client.get(f"/v1/sessions/{task.session_id}/messages").status_code == 403
    ordinary = s.manager.tasks.accept(task_id=new_task_id(), text="ordinary", device_id=s.paired[0][0])[0]
    ordinary.assistant_binding = replace(task.assistant_binding, session_id=task_session_id(ordinary.task_id))
    ordinary.session_id = ordinary.assistant_binding.session_id
    before = s.manager.tasks.path.read_bytes()
    with pytest.raises(TaskRefused):
        s.manager.tasks._save()
    assert s.manager.tasks.path.read_bytes() == before


def test_missing_private_task_group_after_restart_is_not_ordinary_access(setup):
    s = setup
    record, _ = s.service.admit(frame(s))
    raw = json.loads(s.manager.tasks.path.read_text())
    for row in raw["tasks"]:
        row.pop("assistant_binding")
        row.pop("assistant_prepared")
    s.manager.tasks.path.write_text(json.dumps(raw))
    reopened = SessionManager(data_dir=s.manager.data_dir, provider=NeverProvider())
    # The independent session marker also reserves this task's identity. No
    # auto-repair, no ordinary projection/entry/engine downgrade.
    assert reopened.tasks_view()["tasks"] == []
    with pytest.raises(TaskRefused):
        reopened.task_runner.start(record.task_id)
    with pytest.raises(AssistantIdentityError):
        reopened.get_engine(record.session_id)


@pytest.mark.parametrize("change", ["task-id", "attempts", "terminal", "prepared"])
def test_raw_store_save_cannot_rewind_claim_or_change_task_identity(setup, change):
    s = setup
    task, _ = s.service.admit(frame(s))
    permit = s.service.claim(task.task_id)
    if change == "terminal":
        s.service.finish(permit)
    before = s.manager.tasks.path.read_bytes()
    live = s.manager.tasks.get(task.task_id)
    if change == "task-id":
        live.task_id = new_task_id()
    elif change == "attempts":
        live.attempts = 0
        live.state = "queued"
    elif change == "terminal":
        live.state = "running"
    else:
        live.assistant_prepared = False
    with pytest.raises(TaskRefused):
        s.manager.tasks._save()
    assert s.manager.tasks.path.read_bytes() == before
    with pytest.raises(TaskRefused):
        execute_boundary(s, permit)


def test_paired_device_without_current_explicit_consent_cannot_admit(setup):
    s = setup
    did, _, grant = s.paired[0]
    s.manager.assistant_access.device_grants.revoke(did, s.ctx, grant.id)
    with pytest.raises(AssistantIdentityError):
        s.service.admit(frame(s))
    assert not s.manager.tasks.list() and not s.manager.session_store.list()
