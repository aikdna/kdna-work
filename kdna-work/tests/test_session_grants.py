"""Ordinary-session grants are inspectable and precisely revocable, not policy resets."""

import asyncio
from dataclasses import asdict

import pytest
from fastapi.testclient import TestClient

from coworker.permissions import Mode
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app


class OfflineProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):
        assert self.turns, "Unexpected model invocation"
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    return SessionManager(workspace=tmp_path, data_dir=tmp_path / "sessions",
                          provider=OfflineProvider())


def seed(manager, sid="one"):
    engine = manager.get_engine(sid)
    engine.permissions.allow_tool_for_session("write_file")
    engine.permissions.allow_tool_for_session("edit_file")
    engine.permissions.allow_command_for_session("echo exact command")
    engine.permissions.allow_command_for_session("echo exact command --other")
    manager.save(sid, engine)
    return engine


def revoke(client, kind="tool", value="write_file", sid="one"):
    return client.post(f"/v1/sessions/{sid}/grants/revoke", json={"kind": kind, "value": value})


@pytest.mark.parametrize("cold", [False, True])
def test_read_existing_grants_is_a_snapshot_without_building_engine(manager, monkeypatch, cold):
    seed(manager)
    if cold:
        manager._engines.pop("one")
    before = asdict(manager.session_store.load("one"))
    monkeypatch.setattr(manager, "get_engine", lambda *a, **k: pytest.fail("read built engine"))
    with TestClient(create_app(manager)) as client:
        response = client.get("/v1/sessions/one/grants")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "ok": True, "session_id": "one", "mode": "interactive", "running": False,
        "tools": ["edit_file", "write_file"],
        "commands": ["echo exact command", "echo exact command --other"],
    }
    assert asdict(manager.session_store.load("one")) == before
    assert ("one" in manager._engines) == (not cold)


@pytest.mark.parametrize("kind,value,field", [
    ("tool", "write_file", "tools"), ("command", "echo exact command", "commands"),
])
@pytest.mark.parametrize("cold", [False, True])
def test_precise_revoke_survives_restart_and_next_check_asks(manager, tmp_path, kind, value, field, cold):
    engine = seed(manager)
    seed(manager, "other")
    before = asdict(manager.session_store.load("one"))
    other_before = asdict(manager.session_store.load("other"))
    if cold:
        manager._engines.pop("one")
    with TestClient(create_app(manager)) as client:
        response = revoke(client, kind, value)
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] and value not in result[field]
        assert revoke(client, kind, value).json() == result  # exact, idempotent removal
    after = asdict(manager.session_store.load("one"))
    assert value not in after["grants"][field]
    assert asdict(manager.session_store.load("other")) == other_before
    for key in before.keys() - {"grants", "updated_at"}:
        assert after[key] == before[key]
    assert ("one" in manager._engines) == (not cold)
    fresh = SessionManager(workspace=tmp_path, data_dir=tmp_path / "sessions", provider=OfflineProvider())
    restored = fresh.get_engine("one")
    for current in ([engine, restored] if not cold else [restored]):
        if kind == "tool":
            assert current.permissions.evaluate("write_file", {"path": "result.txt"}).needs_user
            assert current.permissions.evaluate("edit_file", {"path": "result.txt"}).allowed
        else:
            assert current.permissions.evaluate("run_shell", {"command": value}).needs_user
            assert current.permissions.evaluate("run_shell", {"command": value + " --other"}).allowed


def test_missing_session_does_not_create_any_state(manager):
    with TestClient(create_app(manager)) as client:
        for response in (client.get("/v1/sessions/unknown/grants"), revoke(client, sid="unknown")):
            assert response.status_code == 404
            assert response.json()["ok"] is False
            assert response.json()["code"] == "session_not_found"
    assert manager._engines == {}
    assert manager.session_store.load("unknown") is None


@pytest.mark.parametrize("body", [None, [], {}, {"kind": "tool"},
    {"kind": [], "value": "write_file"}, {"kind": "unknown", "value": "write_file"},
    {"kind": "tool", "value": None}, {"kind": "tool", "value": ""},
    {"kind": "command", "value": "  "}, {"kind": "tool", "value": {}},
    {"kind": "tool", "value": "write_file", "tools": []},
])
def test_invalid_revoke_does_not_change_grants(manager, body):
    seed(manager)
    before = asdict(manager.session_store.load("one"))
    with TestClient(create_app(manager)) as client:
        response = client.post("/v1/sessions/one/grants/revoke", json=body)
        assert response.status_code == 400
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["code"] == "invalid_session_grant"
    assert asdict(manager.session_store.load("one")) == before
    assert manager.get_engine("one").permissions.session_allow_tools == {"write_file", "edit_file"}


@pytest.mark.parametrize("cold", [False, True])
def test_real_sql_failure_preserves_grants_and_can_retry(manager, cold):
    engine = seed(manager)
    if cold:
        manager._engines.pop("one")
    before = asdict(manager.session_store.load("one"))
    manager.session_store._conn.execute("""
        CREATE TEMP TRIGGER reject_grants BEFORE UPDATE OF grants ON sessions
        BEGIN SELECT RAISE(ABORT, 'injected grant persistence failure'); END
    """)
    with TestClient(create_app(manager)) as client:
        response = revoke(client)
        assert response.status_code == 500
        assert response.json()["code"] == "session_grants_save_failed"
        assert "injected grant persistence failure" in response.json()["error"]
        assert asdict(manager.session_store.load("one")) == before
        assert engine.permissions.session_allow_tools == {"write_file", "edit_file"}
        manager.session_store._conn.execute("DROP TRIGGER reject_grants")
        assert revoke(client).status_code == 200


def test_running_session_rejects_revoke_but_not_other_session(manager):
    seed(manager)
    seed(manager, "other")
    manager.mark_running("one")
    try:
        with TestClient(create_app(manager)) as client:
            assert client.get("/v1/sessions/one/grants").json()["running"] is True
            result = revoke(client)
            assert result.status_code == 409
            assert result.json()["code"] == "session_grants_busy"
            assert "stop" in result.json()["error"].lower()
            assert revoke(client, sid="other").status_code == 200
    finally:
        manager.mark_idle("one")
    assert "write_file" in manager.get_engine("one").permissions.session_allow_tools


@pytest.mark.parametrize("mode", [Mode.AUTO, Mode.CUSTOM])
def test_revoke_is_not_a_reset_of_mode_config_roots_or_task_rules(manager, mode):
    engine = seed(manager)
    engine.permissions.mode = mode
    engine.permissions.auto_allow_tools.add("write_file")
    engine.permissions.allowed_commands.append("echo")
    engine.permissions.task_rules["send_message"] = {"target"}
    before_roots = list(engine.permissions.roots)
    with TestClient(create_app(manager)) as client:
        assert revoke(client).status_code == 200
        assert revoke(client, "command", "echo exact command").status_code == 200
    assert engine.permissions.mode == mode
    assert engine.permissions.evaluate("write_file", {"path": "result.txt"}).allowed
    assert engine.permissions.evaluate("run_shell", {"command": "echo exact command"}).allowed
    assert engine.permissions.roots == before_roots
    assert engine.permissions.task_rules == {"send_message": {"target"}}


def test_exact_long_command_and_newer_grants_survive_stale_snapshot(manager):
    engine = seed(manager)
    command = "  echo " + "long unicode ☃ argument " * 100 + "\n"
    engine.permissions.allow_command_for_session(command)
    with TestClient(create_app(manager)) as client:
        old = client.get("/v1/sessions/one/grants").json()
        assert command in old["commands"]
        engine.permissions.allow_tool_for_session("newly_approved")
        assert revoke(client, "command", command.strip()).status_code == 200
        assert command in client.get("/v1/sessions/one/grants").json()["commands"]
        response = revoke(client, "command", command)
        assert response.headers["cache-control"] == "no-store"
        assert command not in response.json()["commands"]
        assert "newly_approved" in response.json()["tools"]


def unfinished_history():
    return [{"role": "user", "content": "Write"}, {"role": "assistant", "tool_calls": [{
        "id": "unfinished", "type": "function", "function": {
            "name": "write_file", "arguments": '{"path":"later.txt","content":"later"}',
        },
    }]}]


@pytest.mark.parametrize("cold", [False, True])
@pytest.mark.parametrize("tail,busy", [
    ([], True),
    ([{"role": "notice", "kind": "tool_executing", "tool_call_id": "unfinished"}], True),
    ([{"role": "tool", "tool_call_id": "unfinished", "content": "done"}], False),
    ([{"role": "user", "content": "A later task"}], False),
])
def test_unfinished_or_uncertain_history_is_busy_but_answered_history_is_not(manager, cold, tail, busy):
    engine = seed(manager)
    engine.messages = unfinished_history() + tail
    manager.save("one", engine)
    if cold:
        manager._engines.pop("one")
    with TestClient(create_app(manager)) as client:
        assert client.get("/v1/sessions/one/grants").json()["running"] is busy
        assert revoke(client).status_code == (409 if busy else 200)


@pytest.mark.asyncio
@pytest.mark.parametrize("cold", [False, True])
async def test_cancelled_resolved_always_cannot_bypass_unfinished_history_fence(manager, cold):
    engine = seed(manager)
    engine.messages = unfinished_history()
    manager.save("one", engine)
    item = manager.inbox.add_approval("one", "old approval", tool_call_id="unfinished")
    if cold:
        manager._engines.pop("one")
    entered = asyncio.Event()
    async def parked_send(message):
        entered.set()
        await asyncio.Event().wait()
    manager.register_session_client("one", parked_send)
    task = asyncio.create_task(manager.resolve_inbox(item.id, "always_tool"))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert manager._resolving_sessions == {}
    assert manager.inbox.get(item.id).resolution == "always_tool"
    assert manager.session_grants("one")["running"] is True
    assert manager.revoke_session_grant("one", {"kind": "tool", "value": "write_file"})["code"] == "session_grants_busy"


@pytest.mark.asyncio
async def test_overlapping_resolution_counters_protect_no_history_window_and_cleanup(manager):
    seed(manager)
    items = [manager.inbox.add_approval("one", f"legacy {i}") for i in range(2)]
    entered, release = asyncio.Event(), asyncio.Event()
    count = 0
    async def parked_send(message):
        nonlocal count
        count += 1
        if count == 2:
            entered.set()
        await release.wait()
    manager.register_session_client("one", parked_send)
    tasks = [asyncio.create_task(manager.resolve_inbox(item.id, "once")) for item in items]
    await asyncio.wait_for(entered.wait(), 2)
    assert manager._resolving_sessions == {"one": 2}
    tasks[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await tasks[0]
    assert manager._resolving_sessions == {"one": 1}
    assert manager.session_grants("one")["running"] is True
    assert manager.revoke_session_grant("one", {"kind": "tool", "value": "write_file"})["code"] == "session_grants_busy"
    release.set()
    await tasks[1]
    assert manager._resolving_sessions == {}
    assert manager.revoke_session_grant("one", {"kind": "tool", "value": "write_file"})["ok"]


@pytest.mark.asyncio
async def test_real_always_approval_revoke_and_restart_requires_new_approval(manager, tmp_path):
    async def begin(mgr, engine):
        async def run():
            mgr.mark_running("journey")
            try:
                async for _ in engine.run("Write this result"):
                    pass
            finally:
                mgr.save("journey", engine)
                mgr.mark_idle("journey")
        task = asyncio.create_task(run())
        for _ in range(100):
            await asyncio.sleep(0.01)
            pending = mgr.inbox.pending("journey")
            if pending:
                return task, pending[0]
            if task.done():
                await task
                pytest.fail("Tool completed without asking for approval")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        pytest.fail("No approval appeared")

    def provider(path, call_id):
        return OfflineProvider([
            AssistantTurn(tool_calls=[ToolCall(id=call_id, name="write_file", arguments={
                "path": str(path), "content": "approved",
            })], finish_reason="tool_calls"), AssistantTurn(text="done", finish_reason="stop"),
        ])

    first_output, next_output = tmp_path / "first.txt", tmp_path / "next.txt"
    manager.provider = provider(first_output, "first-call")
    engine = manager.get_engine("journey")
    task, prompt = await begin(manager, engine)
    await manager.resolve_inbox(prompt.id, "always_tool")
    await task
    assert first_output.read_text() == "approved"
    assert manager.session_store.load("journey").grants["tools"] == ["write_file"]
    with TestClient(create_app(manager)) as client:
        assert revoke(client, sid="journey").status_code == 200
    fresh = SessionManager(workspace=tmp_path, data_dir=tmp_path / "sessions",
                           provider=provider(next_output, "next-call"))
    task, prompt = await begin(fresh, fresh.get_engine("journey"))
    assert not next_output.exists()
    assert prompt.kind == "approval" and prompt.tool_call_id == "next-call"
    await fresh.resolve_inbox(prompt.id, "deny")
    await task
    assert not next_output.exists()


@pytest.mark.asyncio
async def test_resolve_ack_window_remains_busy_until_old_approval_finishes(manager, tmp_path):
    engine = seed(manager)
    # An actual interrupted approval is durable; accepting it after a restart
    # must finish before a later revoke can claim success.
    engine.permissions.session_allow_tools.discard("write_file")
    output = tmp_path / "resolved.txt"
    engine.provider = OfflineProvider([
        AssistantTurn(tool_calls=[ToolCall(id="pending", name="write_file", arguments={
            "path": str(output), "content": "resolved",
        })], finish_reason="tool_calls"), AssistantTurn(text="done", finish_reason="stop"),
    ])
    manager.provider = engine.provider
    async def start():
        async for _ in engine.run("Write the result"):
            pass
    task = asyncio.create_task(start())
    for _ in range(100):
        await asyncio.sleep(0.01)
        pending = manager.inbox.pending("one")
        if pending:
            break
    assert pending
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    manager._engines.pop("one")
    entered, release = asyncio.Event(), asyncio.Event()
    async def blocked_send(message):
        if message["type"] == "prompt_response_accepted":
            entered.set()
            await release.wait()
    manager.register_session_client("one", blocked_send)
    resolving = asyncio.create_task(manager.resolve_inbox(pending[0].id, "always_tool"))
    await asyncio.wait_for(entered.wait(), 2)
    try:
        assert manager.is_running("one") is False  # the original false-idle window
        assert manager.session_grants("one")["running"] is True
        result = manager.revoke_session_grant("one", {"kind": "tool", "value": "edit_file"})
        assert not result["ok"] and result["code"] == "session_grants_busy"
    finally:
        release.set()
        await resolving
    assert output.read_text() == "resolved"
    assert manager.session_grants("one")["running"] is False
    result = manager.revoke_session_grant("one", {"kind": "tool", "value": "write_file"})
    assert result["ok"] and "write_file" not in result["tools"]
    assert manager.get_engine("one").permissions.evaluate("write_file", {"path": "next.txt"}).needs_user
