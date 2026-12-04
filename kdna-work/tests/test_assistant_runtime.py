"""Real Manager/TurnEngine/Inbox/relay with deterministic providers and temporary state."""
import asyncio
import copy
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from coworker import account_wall
from coworker.assistant_access import request_lease
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app
from coworker.tasks import TaskRefused, task_item_id
from test_assistant_tasks import frame


class Scripted(ProviderClient):
    def __init__(self):
        self.calls = 0
        self.turns = []
        self.coordinator_calls = []
        self.coordinator_turns = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block = False
    def capabilities(self, model):
        return ModelCapabilities()
    def complete(self, **kwargs):
        messages = kwargs.get("messages", [])
        if messages and messages[0].get("content", "").startswith("你是这个项目唯一的负责人。"):
            self.coordinator_calls.append(copy.deepcopy(messages))
            return self.coordinator_turns.pop(0) if self.coordinator_turns else AssistantTurn(text="负责人的任务安排与交接")
        self.calls += 1
        self.entered.set()
        if self.block:
            assert self.release.wait(8), "test provider was not released"
        return self.turns.pop(0) if self.turns else AssistantTurn(text="deterministic completed result")


class Hub:
    def __init__(self):
        self.frames = []
        self.fail = False
    def state(self):
        return "live"
    async def send(self, frame):
        self.frames.append(copy.deepcopy(frame))
        return not self.fail


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KDNWORK_EDGE_MODE", "plain")
    current = {"enabled": True, "signed_in": True, "user_id": "account-a"}
    monkeypatch.setattr(account_wall, "status", lambda: dict(current))
    provider = Scripted()
    m = SessionManager(data_dir=tmp_path / "state", provider=provider, model="synthetic")
    identity = m.assistant_access.store.save("account-a", "向北")
    ctx = m.assistant_access.context_for("account-a")
    paired = []
    for name in ("origin", "other"):
        c = m.devices.begin_pairing(account_id="account-a")
        m.devices.submit_pairing(pairing_id=c["pairing_id"], code=c["code"], device_name=name, account_id="account-a")
        d = m.devices.decide_pairing(c["pairing_id"], approve=True)
        did = d["device"]["device_id"]
        grant = m.assistant_access.device_grants.create(did, ctx)
        paired.append((did, d["credentials"]["access_token"], grant))
    hub = Hub()
    m._mobile_relay_hub = hub
    # Wiring configuration is synthetic; no socket opens.
    m._inbox_channel_wired = lambda *_: (True, "")
    m.inbox_transport._is_wired = m._inbox_channel_wired
    s = SimpleNamespace(manager=m, service=m.assistant_tasks, current=current, ctx=ctx,
                        identity=identity, paired=paired, provider=provider, hub=hub)
    yield s
    provider.release.set()


async def until(test):
    for _ in range(300):
        value = test()
        if value:
            return value
        await asyncio.sleep(.01)
    raise AssertionError("condition did not arrive")


def test_normal_real_turn_settles_once_and_delivers_origin_only(setup):
    s = setup
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        assert s.manager.start_assistant_task(r.task_id) is job
        out = await asyncio.wait_for(job, 5)
        assert out.state == "answered", out.view()
        assert s.provider.calls == 1
        assert len([f for f in s.hub.frames if f["kind"] == "inbox_item"]) == 1
        assert {f["device_id"] for f in s.hub.frames} == {s.paired[0][0]}
        assert s.manager.session_store.load(r.session_id).assistant_id == s.identity["id"]
        assert s.manager.session_store.load(r.session_id).messages[-1]["content"] == out.result_text
        with pytest.raises(TaskRefused):
            s.manager.start_assistant_task(r.task_id)
        return r
    r = asyncio.run(go())
    assert not s.manager.is_running(r.session_id)
    assert not s.manager._engines


def test_live_approval_file_write_and_wrong_device_refusal(setup):
    s = setup
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall("w", "write_file", {"path": "proof.txt", "content": "result"})]), AssistantTurn(text="file done")]
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        item = await until(lambda: next((i for i in s.manager.inbox.list() if i.kind == "approval"), None))
        assert not (Path(s.manager._engines[r.session_id].roots[0].path) / "proof.txt").exists()
        with pytest.raises(TaskRefused):
            await s.manager.resolve_inbox(item.id, "allow", via="mobile", device_id=s.paired[1][0])
        assert item.state == "pending"
        assert await s.manager.resolve_inbox(item.id, "allow", via="mobile", device_id=s.paired[0][0])
        out = await asyncio.wait_for(job, 5)
        assert out.state == "answered", out.view()
        assert (Path(s.manager.session_store.load(r.session_id).workspace) / "proof.txt").read_text() == "result"
        assert s.provider.calls == 2
        assert {f["device_id"] for f in s.hub.frames} == {s.paired[0][0]}
        # A late answer cannot re-enter the original engine.
        with pytest.raises(TaskRefused):
            await s.manager.resolve_inbox(item.id, "allow", via="mobile", device_id=s.paired[0][0])
    asyncio.run(go())


@pytest.mark.parametrize("change", ["logout", "account", "grant", "device", "repair"])
def test_blocked_provider_revocation_no_late_output_or_tool(setup, change):
    s = setup
    s.provider.block = True
    s.provider.turns = [AssistantTurn(text="must not leave old run", tool_calls=[ToolCall("w", "write_file", {"path": "late.txt", "content": "bad"})])]
    events = []
    async def go():
        r, _ = s.service.admit(frame(s))
        async def receive(event):
            events.append(event)
        s.manager.register_session_client(r.session_id, receive)
        job = s.manager.start_assistant_task(r.task_id)
        await until(s.provider.entered.is_set)
        if change == "logout":
            s.current["signed_in"] = False
            s.manager.assistant_access.refresh()
            s.current["signed_in"] = True
            s.manager.assistant_access.refresh()
        elif change == "account":
            s.current["user_id"] = "account-b"
            # No app/browser watcher: the Manager-owned task monitor detects it.
            await until(lambda: r.task_id in s.manager.assistant_runtime.invalid)
        elif change == "grant":
            s.manager.assistant_access.device_grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
        elif change == "device":
            s.manager.devices.revoke(s.paired[0][0])
        else:
            s.manager.devices.register(device_id=s.paired[0][0], device_name="re-paired", account_id="account-a", public_key="new-key")
        s.provider.release.set()
        out = await asyncio.wait_for(job, 5)
        assert out.state == "cancelled"
        assert s.provider.calls == 1
        assert not s.hub.frames
        assert "must not leave" not in str(events)
        assert s.manager.session_store.load(r.session_id).assistant_id == s.identity["id"]
        assert not (Path(s.manager.session_store.load(r.session_id).workspace) / "late.txt").exists()
    asyncio.run(go())


def test_revoke_between_approval_and_worker_execution_zero_side_effect(setup, monkeypatch):
    from coworker.engine import TurnEngine
    s = setup
    entered, release = threading.Event(), threading.Event()
    original = TurnEngine._execute_sync
    count = []
    def paused(self, call):
        entered.set()
        assert release.wait(5)
        return original(self, call)
    monkeypatch.setattr(TurnEngine, "_execute_sync", paused)
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall("w", "write_file", {"path": "must-not-exist", "content": "bad"})])]
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        item = await until(lambda: next((i for i in s.manager.inbox.list() if i.kind == "approval"), None))
        engine = s.manager._engines[r.session_id]
        real_execute = engine.registry.execute
        def counted(*args, **kwargs):
            count.append(args)
            return real_execute(*args, **kwargs)
        engine.registry.execute = counted
        await s.manager.resolve_inbox(item.id, "allow", via="mobile", device_id=s.paired[0][0])
        await until(entered.is_set)
        s.manager.assistant_access.device_grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
        release.set()
        out = await asyncio.wait_for(job, 5)
        assert out.state == "cancelled"
        assert count == []
        assert not (Path(s.manager.session_store.load(r.session_id).workspace) / "must-not-exist").exists()
    try:
        asyncio.run(go())
    finally:
        release.set()


def test_restart_pending_approval_no_resume_or_provider(setup):
    s = setup
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall("w", "write_file", {"path": "not-replayed", "content": "bad"})])]
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        item = await until(lambda: next((i for i in s.manager.inbox.list() if i.kind == "approval"), None))
        provider = Scripted()
        import shutil
        snapshot = s.manager.data_dir.parent / "restart-snapshot"
        shutil.copytree(s.manager.data_dir, snapshot)
        reopened = SessionManager(data_dir=snapshot, provider=provider)
        stored = reopened.tasks.get(r.task_id)
        assert stored.state == "failed" and stored.failure_kind == "assistant_runtime_interrupted"
        with pytest.raises(TaskRefused):
            await reopened.resolve_inbox(item.id, "allow", via="mobile", device_id=s.paired[0][0])
        assert reopened.spawn_durable_resume(reopened.inbox.get(item.id)) is None
        await reopened._durable_resume(reopened.inbox.get(item.id))
        with pytest.raises(Exception):
            reopened.get_engine(r.session_id)
        assert provider.calls == 0 and not reopened._engines
        # Stop the original synthetic process after capturing the restart boundary.
        s.manager.assistant_runtime.retire(r.task_id)
        await job
    asyncio.run(go())


@pytest.mark.parametrize("change", ["regrant", "repair", "logout"])
def test_failed_outbound_retry_cannot_revive_old_authority(setup, change):
    s = setup
    s.hub.fail = True
    async def go():
        r, _ = s.service.admit(frame(s))
        assert (await s.manager.start_assistant_task(r.task_id)).state == "answered"
        assert s.manager.mobile_relay._pending
        old = copy.deepcopy(s.manager.mobile_relay._pending)
        count = len(s.hub.frames)
        if change == "regrant":
            s.manager.assistant_access.device_grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
            s.manager.assistant_access.device_grants.create(s.paired[0][0], s.ctx)
        elif change == "repair":
            s.manager.devices.register(device_id=s.paired[0][0], device_name="again", account_id="account-a", public_key="replacement")
            s.manager.assistant_access.device_grants.create(s.paired[0][0], s.ctx)
        else:
            s.manager.assistant_access.invalidate()
            s.manager.assistant_access.refresh()
        assert not s.manager.mobile_relay._pending
        # Adversarial stale in-memory retry also revalidates, not merely queue deletion.
        s.manager.mobile_relay._pending = old
        s.hub.fail = False
        await s.manager.mobile_relay.retry()
        assert len(s.hub.frames) == count
        assert not s.manager.mobile_relay._pending
    asyncio.run(go())


def test_result_body_only_origin_and_no_private_scope_in_public_queue(setup):
    s = setup
    async def go():
        r, _ = s.service.admit(frame(s))
        await s.manager.start_assistant_task(r.task_id)
        return r
    r = asyncio.run(go())
    client = TestClient(create_app(s.manager))
    url = f"/mobile/inbox/items/{task_item_id(r.task_id)}/body"
    assert client.get(url, headers={"Authorization": "Bearer " + s.paired[0][1]}).status_code == 200
    other = client.get(url, headers={"Authorization": "Bearer " + s.paired[1][1]})
    assert other.status_code == 403 and "completed result" not in other.text
    assert "private_scope" not in str(s.manager.mobile_relay.queued())
    # Login freshness ends running permission, not historical ownership of an
    # already-delivered result under the same still-current device consent.
    s.manager.assistant_access.invalidate()
    s.manager.assistant_access.refresh()
    assert client.get(url, headers={"Authorization": "Bearer " + s.paired[0][1]}).status_code == 200


def test_parallel_tools_and_ask_user_check_final_runtime_guard(setup, monkeypatch):
    from coworker.engine import TurnEngine
    s = setup
    entered, release = threading.Event(), threading.Event()
    original = TurnEngine._execute_sync
    executions = []
    def pause(self, call):
        entered.set()
        assert release.wait(5)
        return original(self, call)
    monkeypatch.setattr(TurnEngine, "_execute_sync", pause)
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall("a", "current_time", {}), ToolCall("b", "current_time", {})])]
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        await until(entered.is_set)
        engine = s.manager._engines[r.session_id]
        original_execute = engine.registry.execute
        engine.registry.execute = lambda *a, **kw: (executions.append(a), original_execute(*a, **kw))[1]
        s.manager.assistant_access.device_grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
        release.set()
        assert (await job).state == "cancelled"
        assert executions == []
        assert await engine._interruptible(asyncio.sleep(0), None) is None
    try:
        asyncio.run(go())
    finally:
        release.set()


def test_provider_wrapper_covers_complete_stream_and_compaction_without_call(setup):
    s = setup
    r, _ = s.service.admit(frame(s))
    permit = s.service.claim(r.task_id)
    guarded = s.manager.assistant_runtime.provider(permit)
    s.manager.assistant_access.invalidate()
    with pytest.raises(Exception):
        guarded.complete(model="synthetic", messages=[])
    with pytest.raises(Exception):
        list(guarded.stream(model="synthetic", messages=[]))
    # Compaction calls the same wrapped complete path; no summarizer exception
    # handling may accidentally cause an unguarded second provider call.
    from coworker import compaction
    try:
        compaction.build_state([{"role": "user", "content": "x " * 4000}], provider=guarded,
                               model="synthetic", keep_tokens=1, prior=None)
    except Exception:
        pass
    assert s.provider.calls == 0


def test_account_refresh_preserves_run_and_normal_retry_delivers_once(setup):
    s = setup
    s.provider.block = True
    s.hub.fail = True
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        await until(s.provider.entered.is_set)
        epoch = s.manager.assistant_access.runtime_epoch
        s.manager.assistant_access.refresh()
        s.manager.assistant_access.store.save("account-a", "renamed", rename=True, identity_id=s.identity["id"])
        assert s.manager.assistant_access.runtime_epoch is epoch
        s.provider.release.set()
        assert (await job).state == "answered"
        assert s.manager.mobile_relay._pending
        s.hub.fail = False
        sent = len(s.hub.frames)
        result = await s.manager.mobile_relay.retry()
        assert result and all(r.status == "delivered" for r in result)
        assert len(s.hub.frames) == sent + len(result)
        count = len(s.hub.frames)
        assert await s.manager.mobile_relay.retry() == []
        assert len(s.hub.frames) == count and s.provider.calls == 1
    asyncio.run(go())


def test_revoke_while_transport_awaits_write_cancels_old_send(setup):
    s = setup
    entered, release = asyncio.Event(), asyncio.Event()
    delivered = []
    async def blocking(frame):
        entered.set()
        await release.wait()
        delivered.append(frame)
        return True
    s.hub.send = blocking
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        await asyncio.wait_for(entered.wait(), 5)
        s.manager.assistant_access.device_grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
        # Let cancellation of the private transport complete before releasing its sink.
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(job, return_exceptions=True)
        assert delivered == []
        assert s.manager.mobile_relay.queued() == []
    asyncio.run(go())


def test_private_queue_views_and_missing_binding_reject(setup):
    s = setup
    s.hub.fail = True
    async def go():
        r, _ = s.service.admit(frame(s))
        await s.manager.start_assistant_task(r.task_id)
        relay = s.manager.mobile_relay
        assert relay._pending and relay._records
        assert relay.queued() == [] and relay.records() == []
        lease = s.manager.assistant_access.authenticate(s.ctx)
        token = request_lease.set(lease)
        try:
            assert relay.queued() and relay.records()
            assert "private_scope" not in str(relay.queued())
        finally:
            request_lease.reset(token)
        # Removing the private field cannot turn a known protected Inbox item ordinary.
        for entry in relay._pending.values():
            entry.pop("private_scope")
        count = len(s.hub.frames)
        await relay.retry()
        assert len(s.hub.frames) == count
    asyncio.run(go())


def test_actual_mobile_approval_and_fallback_slack_refused(setup):
    from coworker.inbox_transport import TransportRoute
    s = setup
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall("w", "write_file", {"path": "owned", "content": "yes"})]), AssistantTurn(text="done")]
    slack_calls = []
    async def slack_deliver(*args, **kwargs):
        slack_calls.append(args)
        raise AssertionError("private task went to fallback Slack")
    s.manager.inbox_transport._adapters["slack"].deliver = slack_deliver
    s.manager.inbox_transport._inbox_binding = lambda _: SimpleNamespace(channel="slack", target="workspace/channel")
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        item = await until(lambda: next((i for i in s.manager.inbox.list() if i.kind == "approval"), None))
        allowed, _ = s.manager._inbox_route_gate(TransportRoute(channel="slack", target="workspace/channel", source="inbox"), item)
        assert not allowed
        f = {"provider": "mobile", "kind": "answer", "device_id": s.paired[1][0], "device_token": s.paired[1][1],
             "item_id": item.id, "revision": item.revision, "client_nonce": "other-answer", "resolution": "allow"}
        refused = await s.manager.accept_mobile_frame(f)
        assert not refused["ok"] and item.state == "pending"
        f.update(device_id=s.paired[0][0], device_token=s.paired[0][1], client_nonce="origin-answer")
        assert (await s.manager.accept_mobile_frame(f))["resolved"]
        assert (await job).state == "answered"
        assert slack_calls == []
    asyncio.run(go())


def test_process_reopen_completed_result_is_readable_no_runtime_replay(setup):
    s = setup
    async def go():
        r, _ = s.service.admit(frame(s))
        await s.manager.start_assistant_task(r.task_id)
        s.manager.assistant_access.invalidate(process_shutdown=True)
        await s.manager.assistant_runtime.close()
        return r
    r = asyncio.run(go())
    provider = Scripted()
    reopened = SessionManager(data_dir=s.manager.data_dir, provider=provider)
    ctx = reopened.assistant_access.context_for("account-a")
    lease = reopened.assistant_access.authenticate(ctx)
    token = request_lease.set(lease)
    try:
        assert reopened.assistant_tasks.visible(reopened.tasks.get(r.task_id))
        reopened.assistant_runtime.delivery_check(task_item_id(r.task_id), s.paired[0][0])
        assert provider.calls == 0
        assert not reopened.assistant_runtime.jobs and not reopened._engines
    finally:
        request_lease.reset(token)


@pytest.mark.parametrize("action", ["cancel_task", "takeover_task"])
@pytest.mark.parametrize("started", [False, True])
def test_explicit_stop_releases_claim_before_or_after_provider_entry(setup, action, started):
    s = setup
    s.provider.block = True
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        assert s.manager.start_assistant_task(r.task_id) is job
        # No event-loop yield in the startup race: claim exists but run has not entered.
        if started:
            await until(s.provider.entered.is_set)
        token = request_lease.set(s.manager.assistant_access.authenticate(s.ctx))
        try:
            result = await getattr(s.manager, action)(r.task_id)
            assert not s.manager.is_running(r.session_id)
            assert r.task_id not in s.service._permits
            assert r.task_id not in s.manager.assistant_runtime.jobs
            assert r.task_id not in s.manager.task_runner._running
            assert r.task_id not in s.manager.task_runner._stop_reasons
            assert r.session_id not in s.manager._engines
            assert s.manager.inbox.get(task_item_id(r.task_id)) is not None
            repeated = await getattr(s.manager, action)(r.task_id)
            assert repeated["ok"] and not repeated["changed"] and not repeated["stopped"]
            with pytest.raises(TaskRefused):
                s.manager.start_assistant_task(r.task_id)
        finally:
            request_lease.reset(token)
            s.provider.release.set()
        await asyncio.gather(job, return_exceptions=True)
        assert result["ok"] and result["stopped"]
        assert s.manager.tasks.get(r.task_id).state == ("cancelled" if action == "cancel_task" else "taken_over")
        assert s.provider.calls == int(started)
        assert len([f for f in s.hub.frames if f["kind"] == "inbox_item"]) == 1
        assert {f["device_id"] for f in s.hub.frames} == {s.paired[0][0]}
        assert "deterministic completed result" not in str(s.hub.frames)
    asyncio.run(go())


def test_private_queue_write_failure_prevents_transport(setup, monkeypatch):
    from coworker import mobile_relay
    s = setup
    def fail(*args, **kwargs):
        raise OSError("synthetic disk failure")
    monkeypatch.setattr(mobile_relay, "write_private_text", fail)
    async def go():
        r, _ = s.service.admit(frame(s))
        await asyncio.gather(s.manager.start_assistant_task(r.task_id), return_exceptions=True)
        assert s.hub.frames == []
        assert s.manager.mobile_relay._private_write_failed
    asyncio.run(go())


def test_result_id_collision_never_projects_existing_foreign_item(setup):
    s = setup
    async def go():
        r, _ = s.service.admit(frame(s))
        s.manager.inbox.add("foreign", "notification", "foreign private text", item_id=task_item_id(r.task_id))
        result = await asyncio.gather(s.manager.start_assistant_task(r.task_id), return_exceptions=True)
        assert isinstance(result[0], TaskRefused)
        assert s.hub.frames == []
        assert s.manager.inbox.get(task_item_id(r.task_id)).session_id == "foreign"
    asyncio.run(go())


@pytest.mark.parametrize("bad", ["identity", "employee"])
def test_cached_runtime_loses_invalid_identity_before_further_calls(setup, bad):
    s = setup
    s.provider.block = True
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        await until(s.provider.entered.is_set)
        if bad == "identity":
            s.manager.assistant_access.store.path.write_bytes(b"broken")
        else:
            s.manager.employees.create({"id": s.identity["id"], "name": "collision", "persona": "cowork"})
        await until(lambda: r.task_id in s.manager.assistant_runtime.invalid)
        s.provider.release.set()
        await asyncio.gather(job, return_exceptions=True)
        assert s.provider.calls == 1 and s.hub.frames == []
        assert not s.manager._engines
    asyncio.run(go())


def test_question_wait_revocation_cannot_continue_model(setup):
    s = setup
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall("q", "ask_user", {"question": "continue?"})])]
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        item = await until(lambda: next((i for i in s.manager.inbox.list() if i.kind == "question"), None))
        count = len(s.hub.frames)
        s.manager.assistant_access.device_grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
        with pytest.raises(TaskRefused):
            await s.manager.resolve_inbox(item.id, "continue", via="mobile", device_id=s.paired[0][0])
        assert (await job).state == "cancelled"
        assert s.provider.calls == 1 and len(s.hub.frames) == count
        assert item.state == "resolved" and item.resolution == "interrupted by user"
    asyncio.run(go())


@pytest.mark.parametrize("change", ["grant", "device", "logout"])
def test_revoke_immediately_after_claim_releases_without_execution_or_delivery(setup, change):
    s = setup
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        assert s.manager.start_assistant_task(r.task_id) is job
        if change == "grant":
            s.manager.assistant_access.device_grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
        elif change == "device":
            s.manager.devices.revoke(s.paired[0][0])
        else:
            s.current.update(signed_in=False, user_id="")
            s.manager.assistant_access.invalidate()
        await asyncio.gather(job, return_exceptions=True)
        assert s.manager.tasks.get(r.task_id).state == "cancelled"
        assert s.manager.tasks.get(r.task_id).attempts == 1
        assert s.provider.calls == 0 and not s.hub.frames
        assert not s.manager.is_running(r.session_id) and not s.manager._engines
        assert not s.service._permits and not s.manager.assistant_runtime.jobs
        assert not s.manager.task_runner._running and not s.manager.task_runner._stop_reasons
        assert s.manager.inbox.get(task_item_id(r.task_id)) is None
        with pytest.raises(Exception):
            s.manager.start_assistant_task(r.task_id)
    asyncio.run(go())


@pytest.mark.parametrize("action", ["cancel_task", "takeover_task"])
@pytest.mark.parametrize("change", ["grant", "device", "logout"])
def test_stop_then_authority_change_before_settlement_never_compensates_send(setup, monkeypatch, action, change):
    s = setup
    original_stop = s.manager.task_runner.stop
    def stop_and_revoke(task_id, **kwargs):
        stopped = original_stop(task_id, **kwargs)
        if change == "grant":
            grants = s.manager.assistant_access.device_grants
            grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
            grants.create(s.paired[0][0], s.ctx)  # New consent cannot revive the old terminal.
        elif change == "device":
            s.manager.devices.revoke(s.paired[0][0])
        else:
            s.current.update(signed_in=False, user_id="")
            s.manager.assistant_access.invalidate()
        return stopped
    monkeypatch.setattr(s.manager.task_runner, "stop", stop_and_revoke)
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        token = request_lease.set(s.manager.assistant_access.authenticate(s.ctx))
        try:
            response = await getattr(s.manager, action)(r.task_id)
        finally:
            request_lease.reset(token)
        await asyncio.gather(job, return_exceptions=True)
        assert response["ok"] and response["changed"] and response["stopped"]
        assert s.manager.tasks.get(r.task_id).state == ("cancelled" if action == "cancel_task" else "taken_over")
        assert s.provider.calls == 0 and not s.hub.frames
        assert not s.manager.is_running(r.session_id) and not s.manager._engines
        assert not s.service._permits and not s.manager.assistant_runtime.jobs
        assert not s.manager.task_runner._running and not s.manager.task_runner._stop_reasons
        assert s.manager.inbox.get(task_item_id(r.task_id)) is None
    asyncio.run(go())


def test_cancelled_before_entry_without_desktop_owner_retires_claim(setup):
    s = setup
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        job.cancel()  # No desktop terminal transition, so never invent a notification.
        await asyncio.gather(job, return_exceptions=True)
        assert s.manager.tasks.get(r.task_id).state == "cancelled"
        assert s.provider.calls == 0 and not s.hub.frames
        assert not s.manager.is_running(r.session_id) and not s.manager._engines
        assert not s.service._permits and not s.manager.assistant_runtime.jobs
        assert not s.manager.task_runner._running
    asyncio.run(go())


def test_late_done_is_idempotent_and_cannot_clear_replacement_resources(setup, monkeypatch):
    s = setup
    runtime = s.manager.assistant_runtime
    completed = []
    original_done = runtime._done
    def capture(owner):
        original_done(owner)
        completed.append(owner)
    monkeypatch.setattr(runtime, "_done", capture)
    async def go():
        r, _ = s.service.admit(frame(s))
        job = s.manager.start_assistant_task(r.task_id)
        token = request_lease.set(s.manager.assistant_access.authenticate(s.ctx))
        try:
            await s.manager.cancel_task(r.task_id)
        finally:
            request_lease.reset(token)
        assert completed and completed[0].released
        before = copy.deepcopy(s.hub.frames)
        original_done(completed[0])
        assert s.hub.frames == before
        # Simulate a successor's live resources before a duplicate old callback.
        # This does not reopen/replay the terminal task or call a provider.
        replacement = asyncio.get_running_loop().create_future()
        permit = object()
        engine = SimpleNamespace(assistant_permit=permit)
        runtime.jobs[r.task_id] = replacement
        s.manager.task_runner._running[r.task_id] = replacement
        s.service._permits[r.task_id] = permit
        s.manager._engines[r.session_id] = engine
        s.manager.mark_running(r.session_id)
        try:
            original_done(completed[0])
            runtime._release(completed[0])
            assert runtime.jobs[r.task_id] is replacement
            assert s.manager.task_runner._running[r.task_id] is replacement
            assert s.service._permits[r.task_id] is permit
            assert s.manager._engines[r.session_id] is engine
            assert s.manager.is_running(r.session_id) and s.hub.frames == before
            assert s.provider.calls == 0
        finally:
            runtime.jobs.pop(r.task_id)
            s.manager.task_runner._running.pop(r.task_id)
            s.service._permits.pop(r.task_id)
            s.manager._engines.pop(r.session_id)
            s.manager.mark_idle(r.session_id)
            replacement.cancel()
        await asyncio.gather(job, return_exceptions=True)
    asyncio.run(go())


@pytest.mark.parametrize("action", ["cancel_task", "takeover_task"])
@pytest.mark.parametrize("finished", [False, True])
def test_stop_without_runtime_job_handles_queued_and_preserves_finished_once(setup, monkeypatch, action, finished):
    s = setup
    publishes = []
    original_publish = s.manager._publish_task_result
    async def publish(task_id):
        publishes.append(task_id)
        return await original_publish(task_id)
    monkeypatch.setattr(s.manager, "_publish_task_result", publish)
    async def go():
        r, _ = s.service.admit(frame(s))
        if finished:
            await s.manager.start_assistant_task(r.task_id)
        assert not s.manager.assistant_runtime.jobs and not s.manager.task_runner._running
        before_task = s.manager.tasks.path.read_bytes()
        before_inbox = copy.deepcopy(s.manager.inbox.list())
        token = request_lease.set(s.manager.assistant_access.authenticate(s.ctx))
        try:
            response = await getattr(s.manager, action)(r.task_id)
            repeated = await getattr(s.manager, action)(r.task_id)
        finally:
            request_lease.reset(token)
        assert response["ok"] and not response["stopped"] and response["changed"] is not finished
        assert repeated["ok"] and not repeated["changed"] and not repeated["stopped"]
        expected = "answered" if finished else "cancelled" if action == "cancel_task" else "taken_over"
        assert s.manager.tasks.get(r.task_id).state == expected
        if finished:
            assert s.manager.tasks.path.read_bytes() == before_task
            assert s.manager.inbox.list() == before_inbox
        assert publishes == [r.task_id]
        assert s.provider.calls == int(finished)
        assert len([f for f in s.hub.frames if f["kind"] == "inbox_item"]) == 1
        assert {f["device_id"] for f in s.hub.frames} == {s.paired[0][0]}
        assert not s.manager.is_running(r.session_id) and not s.manager._engines
        assert not s.service._permits
    asyncio.run(go())


@pytest.mark.parametrize("action", ["cancel_task", "takeover_task"])
@pytest.mark.parametrize("authority", ["unchanged", "regrant", "device", "logout"])
def test_committed_stop_survives_caller_cancellation_but_not_revocation(setup, action, authority):
    s = setup
    s.provider.block = True
    async def local_stop(task_id):
        ctx = s.manager.assistant_access.context_for("account-a")
        token = request_lease.set(s.manager.assistant_access.authenticate(ctx))
        try:
            return await getattr(s.manager, action)(task_id)
        finally:
            request_lease.reset(token)
    async def go():
        r, _ = s.service.admit(frame(s))
        run = s.manager.start_assistant_task(r.task_id)
        await until(s.provider.entered.is_set)
        request = asyncio.create_task(local_stop(r.task_id))
        await asyncio.sleep(0)  # Observe the real API's first await, after the terminal commit.
        assert s.manager.tasks.get(r.task_id).state == ("cancelled" if action == "cancel_task" else "taken_over")
        request.cancel()
        if authority == "regrant":
            grants = s.manager.assistant_access.device_grants
            grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
            grants.create(s.paired[0][0], s.ctx)
        elif authority == "device":
            s.manager.devices.revoke(s.paired[0][0])
        elif authority == "logout":
            s.current.update(signed_in=False, user_id="")
            s.manager.assistant_access.invalidate()
            s.current.update(signed_in=True, user_id="account-a")
        s.provider.release.set()
        outcomes = await asyncio.gather(request, run, return_exceptions=True)
        assert isinstance(outcomes[0], asyncio.CancelledError)
        repeated = await local_stop(r.task_id)
        assert repeated["ok"] and not repeated["changed"] and not repeated["stopped"]
        assert not s.manager.is_running(r.session_id) and not s.manager._engines
        assert not s.service._permits and not s.manager.assistant_runtime.jobs
        assert not s.manager.task_runner._running and s.provider.calls == 1
        item = s.manager.inbox.get(task_item_id(r.task_id))
        assert bool(item) == (authority == "unchanged")
        assert len([f for f in s.hub.frames if f["kind"] == "inbox_item"]) == int(authority == "unchanged")
        assert "deterministic completed result" not in str(s.hub.frames)
        if authority == "unchanged":
            assert {f["device_id"] for f in s.hub.frames} == {s.paired[0][0]}
    asyncio.run(go())


@pytest.mark.parametrize("action", ["cancel_task", "takeover_task"])
@pytest.mark.parametrize("revoke", [False, True])
def test_stop_settlement_is_tracked_and_drained_without_any_caller_retry(setup, action, revoke):
    s = setup
    s.provider.block = True
    async def go():
        transport_entered, release_transport = asyncio.Event(), asyncio.Event()
        original_send = s.hub.send
        async def waiting_send(value):
            transport_entered.set()
            await release_transport.wait()
            return await original_send(value)
        s.hub.send = waiting_send
        r, _ = s.service.admit(frame(s))
        run = s.manager.start_assistant_task(r.task_id)
        await until(s.provider.entered.is_set)
        async def local_stop():
            token = request_lease.set(s.manager.assistant_access.authenticate(s.ctx))
            try:
                return await getattr(s.manager, action)(r.task_id)
            finally:
                request_lease.reset(token)
        caller = asyncio.create_task(local_stop())
        await asyncio.wait_for(transport_entered.wait(), 3)
        settlement = s.manager.assistant_runtime.settlements[r.task_id]
        assert not settlement.done()
        assert not s.manager.assistant_runtime.jobs and not s.service._permits
        caller.cancel()
        s.provider.release.set()
        outcomes = await asyncio.gather(caller, run, return_exceptions=True)
        assert isinstance(outcomes[0], asyncio.CancelledError)
        assert not settlement.cancelled() and not settlement.done()
        if revoke:
            # The run has already gone; the pending settlement must still be
            # included in invalidation, including a fast revoke + regrant.
            grants = s.manager.assistant_access.device_grants
            grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
            grants.create(s.paired[0][0], s.ctx)
        closing = asyncio.create_task(s.manager.assistant_runtime.close())
        await asyncio.sleep(0)
        if not revoke:
            assert not closing.done()  # Close owns/drains the disconnected request's work.
        release_transport.set()
        await asyncio.wait_for(closing, 3)
        assert settlement.done() and not settlement.cancelled()
        assert not s.manager.assistant_runtime.settlements
        assert len([f for f in s.hub.frames if f["kind"] == "inbox_item"]) == int(not revoke)
        if not revoke:
            assert {f["device_id"] for f in s.hub.frames} == {s.paired[0][0]}
        else:
            assert r.task_id in s.manager.assistant_runtime.invalid
        assert s.provider.calls == 1 and "deterministic completed result" not in str(s.hub.frames)
    asyncio.run(go())
