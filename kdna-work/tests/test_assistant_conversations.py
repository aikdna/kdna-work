"""Production REST/WS ownership tests. Synthetic accounts/provider, no paid calls."""
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from coworker import account_wall
from coworker.assistant_access import request_lease
from coworker.conversations import ConversationStore
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord
from coworker.super_assistant import AssistantIdentityError


class ScriptedProvider(ProviderClient):
    def __init__(self):
        self.calls = []
    def capabilities(self, model):
        return ModelCapabilities()
    def complete(self, *, model, messages, **kwargs):
        self.calls.append(messages)
        return AssistantTurn(text="确定性回复")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    current = {"enabled": True, "signed_in": True, "user_id": "account-a"}
    monkeypatch.setattr(account_wall, "status", lambda: dict(current))
    provider = ScriptedProvider()
    manager = SessionManager(data_dir=tmp_path / "state", provider=provider, model="scripted")
    client = TestClient(create_app(manager))
    return manager, client, current, provider


def create(client, name="向北"):
    snap = client.get("/v1/super-assistant").json()
    context = snap["context"]
    if not snap["identity"]:
        assert client.post("/v1/super-assistant", json={"name": name, "context": context}).status_code == 200
    result = client.post("/v1/super-assistant/sessions", json={"context": context})
    assert result.status_code == 200, result.text
    return result.json()["session_id"], context


def headers(context):
    return {"X-Assistant-Context": context}


def test_binding_is_immutable_and_legacy_bytes_survive_schema_upgrade(tmp_path):
    store = ConversationStore(tmp_path)
    record = SessionRecord("ordinary", str(tmp_path), "scripted", "interactive", messages=[{"role": "user", "content": "legacy"}])
    store.save(record)
    before = (store.conv_dir / "ordinary.jsonl").read_bytes()
    with store._conn:
        store._conn.execute("ALTER TABLE sessions DROP COLUMN assistant_id")
    store._conn.close()
    store = ConversationStore(tmp_path)
    assert store.load("ordinary").assistant_id == ""
    assert (store.conv_dir / "ordinary.jsonl").read_bytes() == before
    with pytest.raises(ValueError, match="immutable"):
        store.save(replace(record, assistant_id="special"))
    special = replace(record, session_id="new", assistant_id="special", messages=[])
    with pytest.raises(ValueError, match="creation_required"):
        store.save(special)
    store.create_assistant_session(special)
    for changed in ("", "other"):
        with pytest.raises(ValueError, match="immutable"):
            store.save(replace(special, assistant_id=changed))
    assert store.load("new").assistant_id == "special"


def test_two_accounts_cache_guard_and_aggregate_filter(setup):
    manager, client, current, provider = setup
    sid, context = create(client)
    lease = manager.assistant_access.authenticate(context)
    token = request_lease.set(lease)
    try:
        engine = manager.get_engine(sid)
        engine.messages.append({"role": "user", "content": "A-only"})
        manager.save(sid, engine)
        names = set(engine.registry.names())
        assert "run_shell" in names
        assert "remember" in names
        assert "kdna_library_search" in names and "kdna_library_load" in names
        assert not names & {"spawn_subagent", "create_goal", "register_hook", "schedule_task"}
        assert manager.get_engine(sid) is engine
    finally:
        request_lease.reset(token)
    current["user_id"] = "account-b"
    _, second = create(client)
    for path in (f"/v1/sessions/{sid}/messages", f"/v1/sessions/{sid}/artifacts", f"/v1/sessions/{sid}/roots"):
        assert client.get(path, headers=headers(second)).status_code == 403
        assert client.get(path, headers=headers(context)).status_code == 403
    assert sid not in str(client.get("/v1/sessions", headers=headers(second)).json())
    with pytest.raises(AssistantIdentityError):
        manager.get_engine(sid)
    # Revocation can interrupt and seal A's snapshot; cannot grant B the engine.
    manager.save(sid, engine)
    assert manager.session_store.load(sid).assistant_id == engine.assistant_id
    assert not provider.calls


def test_corruption_and_ordinary_same_id_collision_refuse(setup):
    manager, client, current, provider = setup
    sid, context = create(client)
    assistant_id = manager.session_store.assistant_binding(sid)
    manager.employees.create({"id": assistant_id, "name": "ordinary", "persona": "cowork"})
    assert client.get(f"/v1/sessions/{sid}/messages", headers=headers(context)).status_code == 403
    assert client.post("/v1/super-assistant/sessions", json={"context": context}).status_code == 409
    assert client.get("/v1/employees").json()["employees"][0]["sessions"] == 0
    assert not provider.calls


def test_ws_requires_context_then_two_turns_reopen_and_rename(setup):
    manager, client, current, provider = setup
    sid, context = create(client)
    with client.websocket_connect(f"/ws/session/{sid}") as ws:
        ws.send_json({"type": "user_message", "content": "not authorized"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert not provider.calls
    for text in ("第一轮", "第二轮"):
        with client.websocket_connect(f"/ws/session/{sid}") as ws:
            ws.send_json({"type": "assistant_context", "context": context})
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": text})
            for _ in range(40):
                event = ws.receive_json()
                if event["type"] == "turn_done":
                    break
            else:
                pytest.fail("turn never finished")
    assert len(provider.calls) == 2
    record = manager.session_store.load(sid)
    assert [m["content"] for m in record.messages if m["role"] == "user"] == ["第一轮", "第二轮"]
    identity = client.get("/v1/super-assistant").json()["identity"]
    assert client.patch("/v1/super-assistant", json={"context": context, "id": identity["id"], "name": "向北·改名"}).status_code == 200
    token = request_lease.set(manager.assistant_access.authenticate(context))
    try:
        cached = manager.get_engine(sid)
        assert "向北·改名" in cached.context_provider()
        assert manager.session_store.load(sid).messages == record.messages
    finally:
        request_lease.reset(token)
    reopened = SessionManager(data_dir=manager.data_dir, provider=provider, model="scripted")
    other = TestClient(create_app(reopened))
    newer = other.get("/v1/super-assistant").json()["context"]
    listing = other.get("/v1/super-assistant/sessions", headers=headers(newer)).json()["sessions"]
    assert listing[0]["session_id"] == sid
    assert listing[0]["assistant_id"] == identity["id"]
    assert other.get(f"/v1/sessions/{sid}/messages", headers=headers(newer)).status_code == 200


def attach(client, sid, context):
    connection = client.websocket_connect(f"/ws/session/{sid}")
    ws = connection.__enter__()
    ws.send_json({"type": "assistant_context", "context": context})
    assert ws.receive_json()["type"] == "ready"
    return connection, ws


def drain(ws, *, approve=False):
    events = []
    for _ in range(80):
        event = ws.receive_json()
        events.append(event)
        if event["type"] == "permission_required" and approve:
            ws.send_json({"type": "approval", "decision": "once", "prompt_id": event["data"]["prompt_id"]})
        if event["type"] == "turn_done":
            return events
    pytest.fail("turn did not settle")


def test_real_file_shell_approval_and_background_refusal(setup):
    from coworker.providers import ToolCall
    manager, client, current, provider = setup
    turns = iter([
        AssistantTurn(tool_calls=[ToolCall("file", "write_file", {"path": "proof.txt", "content": "owned artifact"})]),
        AssistantTurn(tool_calls=[ToolCall("shell", "run_shell", {"command": "cat proof.txt"})]),
        AssistantTurn(text="done"),
        AssistantTurn(tool_calls=[ToolCall("background", "run_shell", {"command": "touch must-not-exist", "run_in_background": True})]),
        AssistantTurn(text="background unavailable"),
    ])
    def complete(**kwargs):
        provider.calls.append(kwargs["messages"])
        return next(turns)
    provider.complete = complete
    sid, context = create(client)
    connection, ws = attach(client, sid, context)
    try:
        ws.send_json({"type": "user_message", "text": "write and inspect"})
        events = drain(ws, approve=True)
        assert any(e["type"] == "permission_required" for e in events)
        assert any("owned artifact" in str(e) for e in events)
        workspace = manager.session_store.load(sid).workspace
        from pathlib import Path
        assert (Path(workspace) / "proof.txt").read_text() == "owned artifact"
        ws.send_json({"type": "user_message", "text": "try detached shell"})
        refused = drain(ws, approve=True)
        assert "assistant_background_shell_not_enabled" in str(refused)
        assert not (Path(workspace) / "must-not-exist").exists()
    finally:
        connection.__exit__(None, None, None)
    assert client.get(f"/v1/sessions/{sid}/artifacts/read", params={"path": "proof.txt"}, headers=headers(context)).status_code == 200
    assert client.get(f"/v1/sessions/{sid}/artifacts/stream", params={"path": "proof.txt"}, headers=headers(context)).status_code == 200
    assert client.get(f"/v1/sessions/{sid}/artifacts/stream", params={"path": "proof.txt"}).status_code == 403
    current["user_id"] = "account-b"
    _, second = create(client)
    assert "proof.txt" not in str(client.get("/v1/audit", headers=headers(second)).json())
    assert client.get(f"/v1/sessions/{sid}/artifacts/read", params={"path": "proof.txt"}, headers=headers(second)).status_code == 403


def test_pending_approval_is_not_resolved_by_other_account(setup):
    from coworker.providers import ToolCall
    manager, client, current, provider = setup
    provider.complete = lambda **_: AssistantTurn(tool_calls=[ToolCall("blocked", "write_file", {"path": "not-written", "content": "private"})])
    sid, context = create(client)
    connection, ws = attach(client, sid, context)
    try:
        ws.send_json({"type": "user_message", "text": "wait for approval"})
        for _ in range(25):
            event = ws.receive_json()
            if event["type"] == "permission_required":
                prompt_id = event["data"]["prompt_id"]
                break
        else:
            pytest.fail("approval missing")
        current["user_id"] = "account-b"
        _, second = create(client)
        assert sid not in str(client.get("/v1/inbox", headers=headers(second)).json())
        assert client.post(f"/v1/inbox/{prompt_id}/resolve", json={"resolution": "once"}, headers=headers(second)).status_code == 403
        assert manager.inbox.get(prompt_id).state != "resolved" or manager.inbox.get(prompt_id).resolution != "once"
        from pathlib import Path
        assert not (Path(manager.session_store.load(sid).workspace) / "not-written").exists()
    finally:
        connection.__exit__(None, None, None)


def test_logout_same_account_revokes_socket_late_provider_and_old_context(setup, monkeypatch):
    import threading
    import time
    from coworker.providers import ToolCall
    manager, client, current, provider = setup
    started, release = threading.Event(), threading.Event()
    def delayed(**kwargs):
        provider.calls.append(kwargs["messages"])
        started.set()
        release.wait(5)
        return AssistantTurn(text="late private token", tool_calls=[ToolCall("late", "write_file", {"path": "late-file", "content": "must not run"})])
    provider.complete = delayed
    def logout():
        current["signed_in"] = False
        return {"ok": True, "signed_in": False}
    monkeypatch.setattr(account_wall, "logout", logout)
    sid, context = create(client)
    connection, ws = attach(client, sid, context)
    try:
        ws.send_json({"type": "user_message", "text": "original account"})
        assert started.wait(3)
        assert client.post("/v1/wall/logout").status_code == 200
        current["signed_in"] = True
        renewed = client.get("/v1/super-assistant").json()["context"]
        assert renewed != context
        assert client.get(f"/v1/sessions/{sid}/messages", headers=headers(context)).status_code == 403
        release.set()
        seen = []
        with pytest.raises(WebSocketDisconnect):
            for _ in range(25):
                seen.append(ws.receive_json())
        assert "late private token" not in str(seen)
        for _ in range(100):
            if not manager.is_running(sid):
                break
            time.sleep(.01)
        assert not manager.is_running(sid)
        record = manager.session_store.load(sid)
        assert record.assistant_id
        assert "original account" in str(record.messages)
        from pathlib import Path
        assert not (Path(record.workspace) / "late-file").exists()
        assert len(provider.calls) == 1
    finally:
        release.set()
        connection.__exit__(None, None, None)


def test_stop_then_continue_uses_same_bound_session(setup):
    import threading
    manager, client, current, provider = setup
    started, release = threading.Event(), threading.Event()
    def delayed(**kwargs):
        started.set(); release.wait(5)
        return AssistantTurn(text="late after stop")
    provider.complete = delayed
    sid, context = create(client)
    connection, ws = attach(client, sid, context)
    try:
        ws.send_json({"type": "user_message", "text": "start"})
        assert started.wait(3)
        ws.send_json({"type": "interrupt"})
        events = drain(ws)
        assert "late after stop" not in str(events)
        release.set()
        provider.complete = lambda **_: AssistantTurn(text="continued")
        ws.send_json({"type": "user_message", "text": "continue"})
        assert "continued" in str(drain(ws))
    finally:
        release.set(); connection.__exit__(None, None, None)
    assert manager.session_store.load(sid).assistant_id


@pytest.mark.parametrize("damage", ["missing", "empty"])
def test_damaged_identity_never_downgrades_session(setup, damage):
    manager, client, current, provider = setup
    sid, context = create(client)
    if damage == "missing":
        manager.assistant_access.store.path.unlink()
    else:
        manager.assistant_access.store.path.write_bytes(b"")
    assert client.get(f"/v1/sessions/{sid}/messages", headers=headers(context)).status_code == 403
    assert sid not in str(client.get("/v1/sessions", headers=headers(context)).json())
    assert manager.session_store.assistant_binding(sid)
    assert not provider.calls


def test_aggregate_events_suppress_foreign_content_but_keep_ordinary_events(setup):
    import asyncio
    manager, client, current, provider = setup
    sid, context = create(client)
    current["user_id"] = "account-b"
    _, second = create(client)
    with client.websocket_connect("/ws/events") as ws:
        ws.send_json({"type": "assistant_context", "context": second})
        # The TestClient portal runs callbacks on the actual websocket loop.
        async def publish():
            await manager.broadcast_event({"type": "session_changed", "data": {"session_id": sid, "title": "A-only-title"}})
            await manager.broadcast_event({"type": "data_changed", "data": {"scope": "ordinary"}})
        ws.portal.call(publish)
        assert ws.receive_json() == {"type": "data_changed", "data": {"scope": "ordinary"}}
    assert not provider.calls


def test_same_account_refresh_keeps_lease_and_logout_without_output_closes_ws(setup, monkeypatch):
    manager, client, current, provider = setup
    monkeypatch.setattr(account_wall, "refresh", lambda: {"ok": True, "signed_in": True, "refreshed": True})
    monkeypatch.setattr(account_wall, "logout", lambda: current.update(signed_in=False) or {"ok": True})
    sid, context = create(client)
    connection, ws = attach(client, sid, context)
    try:
        assert client.post("/v1/wall/refresh").status_code == 200
        assert client.get("/v1/super-assistant").json()["context"] == context
        assert client.get(f"/v1/sessions/{sid}/messages", headers=headers(context)).status_code == 200
        assert client.post("/v1/wall/logout").status_code == 200
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    finally:
        connection.__exit__(None, None, None)
    assert not provider.calls


def test_cached_binding_loss_refuses_messages_engine_and_save(setup):
    manager, client, current, provider = setup
    sid, context = create(client)
    token = request_lease.set(manager.assistant_access.authenticate(context))
    try:
        engine = manager.get_engine(sid)
        engine.messages.append({"role": "user", "content": "private cached text"})
        manager.save(sid, engine)
        # Simulate out-of-band metadata damage, beyond normal save's immutable guard.
        with manager.session_store._conn:
            manager.session_store._conn.execute("UPDATE sessions SET assistant_id='' WHERE session_id=?", (sid,))
        with pytest.raises(AssistantIdentityError, match="binding_mismatch"):
            manager.get_engine(sid)
        with pytest.raises(AssistantIdentityError, match="binding_mismatch"):
            manager.save(sid, engine)
    finally:
        request_lease.reset(token)
    assert client.get(f"/v1/sessions/{sid}/messages", headers=headers(context)).status_code == 403
    assert sid not in str(client.get("/v1/sessions", headers=headers(context)).json())
    assert not provider.calls


def test_existing_paired_mobile_body_cannot_read_new_actor(setup, monkeypatch):
    from types import SimpleNamespace
    from coworker.server.direct_body import create_direct_body_app
    manager, client, current, provider = setup
    sid, context = create(client)
    item = manager.inbox.add_approval(sid, "private approval", body="private body")
    # Device authentication succeeds; the new actor still has no remote mapping.
    monkeypatch.setattr(manager.devices, "verify_access", lambda _: SimpleNamespace(device_id="paired-device"))
    mobile = TestClient(create_direct_body_app(manager))
    result = mobile.get(f"/mobile/inbox/items/{item.id}/body", headers={"Authorization": "Bearer synthetic-device"})
    assert result.status_code == 403
    assert result.json()["error"] == "assistant_remote_delivery_not_enabled"
    assert "private body" not in result.text
    assert not provider.calls


def test_assistant_recovery_is_private_and_old_remote_binding_writes_refuse(setup):
    from pathlib import Path
    manager, client, current, provider = setup
    sid, context = create(client)
    token = request_lease.set(manager.assistant_access.authenticate(context))
    try:
        engine = manager.get_engine(sid)
        identity_id = engine.assistant_id
        store = manager._assistant_recovery[identity_id]
        assert engine.recovery.root == store.root
        original = Path(manager.session_store.load(sid).workspace) / "private-revision.txt"
        original.write_text("original bytes")
        snapshot = store.for_session(sid).snapshot(original)
        original.write_text("changed bytes")
        assert snapshot and store.restore_snapshot(snapshot.id)["ok"]
        assert original.read_text() == "original bytes"
        assert manager.recovery.list_snapshots() == []
    finally:
        request_lease.reset(token)
    for path, body in (("/v1/messaging/dm-route", {"session_id": sid}),
                       ("/v1/subscriptions", {"session_id": sid, "channel": "slack:C_SYNTHETIC"})):
        result = client.post(path, json=body, headers=headers(context))
        assert result.json()["error"] == "assistant_remote_delivery_not_enabled"
    assert manager.dm_session() is None
    assert not manager.subscriptions.all()
    current["user_id"] = "account-b"
    other, second = create(client)
    token = request_lease.set(manager.assistant_access.authenticate(second))
    try:
        engine_b = manager.get_engine(other)
        assert manager._assistant_recovery[engine_b.assistant_id].list_snapshots() == []
    finally:
        request_lease.reset(token)
    assert "private-revision" not in str(client.get("/v1/recovery", headers=headers(second)).json())
    assert client.post("/v1/messaging/dm-route", json={"session_id": sid}, headers=headers(second)).status_code == 403
    assert not provider.calls


def test_fresh_process_reopens_history_and_continues(setup):
    import os
    import subprocess
    import sys
    manager, client, current, provider = setup
    sid, context = create(client)
    connection, ws = attach(client, sid, context)
    try:
        ws.send_json({"type": "user_message", "text": "before process restart"})
        drain(ws)
    finally:
        connection.__exit__(None, None, None)
    script = r"""
import sys
from fastapi.testclient import TestClient
from coworker import account_wall
from coworker.server import SessionManager, create_app
from coworker.providers import ProviderClient, AssistantTurn, ModelCapabilities
class Provider(ProviderClient):
    def capabilities(self, model): return ModelCapabilities()
    def complete(self, **kwargs): return AssistantTurn(text="after process restart")
account_wall.status = lambda: {"enabled": True, "signed_in": True, "user_id": "account-a"}
manager = SessionManager(data_dir=sys.argv[1], provider=Provider(), model="scripted")
client = TestClient(create_app(manager))
sid = sys.argv[2]
snapshot = client.get("/v1/super-assistant").json()
context = snapshot["context"]
record = manager.session_store.load(sid)
assert "before process restart" in str(record.messages)
assert record.assistant_id == snapshot["identity"]["id"]
with client.websocket_connect(f"/ws/session/{sid}") as ws:
    ws.send_json({"type": "assistant_context", "context": context})
    assert ws.receive_json()["type"] == "ready"
    ws.send_json({"type": "user_message", "text": "continue"})
    for _ in range(40):
        if ws.receive_json()["type"] == "turn_done": break
    else: raise AssertionError("no turn_done")
assert "after process restart" in str(manager.session_store.load(sid).messages)
"""
    environment = dict(os.environ)
    from pathlib import Path
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    result = subprocess.run([sys.executable, "-c", script, str(manager.data_dir), sid], env=environment, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "after process restart" in str(manager.session_store.load(sid).messages)


def test_json_artifact_bytes_are_not_treated_as_aggregate_metadata(setup, tmp_path):
    manager, client, current, provider = setup
    sid, context = create(client)
    raw = json.dumps({"session_id": sid, "data": "literal user document"}).encode()
    workspace = tmp_path / "ordinary-project"
    workspace.mkdir()
    (workspace / "literal.json").write_bytes(raw)
    manager.session_store.save(SessionRecord("ordinary-json", str(workspace), "scripted", "interactive"))
    current["user_id"] = "account-b"
    _, second = create(client)
    response = client.get("/v1/sessions/ordinary-json/artifacts/stream", params={"path": "literal.json"}, headers=headers(second))
    assert response.status_code == 200
    assert response.content == raw


def test_transcript_memory_action_refuses_new_actor_without_shared_write(setup, monkeypatch):
    manager, client, current, provider = setup
    calls = []
    monkeypatch.setattr(manager, "personal_memory_save", lambda statement: calls.append(statement) or {"ok": True, "saved": True})
    sid, context = create(client)
    result = client.post("/v1/memory/personal", json={"session_id": sid, "statement": "private statement"}, headers=headers(context))
    assert result.json() == {"ok": False, "error": "assistant_memory_not_enabled"}
    assert not calls
    current["user_id"] = "account-b"
    _, second = create(client)
    assert client.post("/v1/memory/personal", json={"session_id": sid, "statement": "foreign"}, headers=headers(second)).status_code == 403
    assert not calls
    assert client.post("/v1/memory/personal", json={"session_id": "ordinary", "statement": "ordinary user action"}, headers=headers(second)).json()["saved"]
    assert calls == ["ordinary user action"]
