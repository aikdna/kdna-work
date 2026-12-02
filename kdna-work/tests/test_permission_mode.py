"""Permission-mode selection is a durable, session-scoped user decision."""

import asyncio
import json
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient

from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, *, messages, **kwargs):
        if messages and messages[0].get("content") == SessionManager._AUTOTITLE_PROMPT:
            return AssistantTurn(text="Permission test", finish_reason="stop")
        assert self.turns, "Unexpected model invocation"
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def receive(ws):
    async def bounded():
        with anyio.fail_after(2):
            return await ws._send_rx.receive()
    message = ws.portal.call(bounded)
    ws._raise_on_close(message)
    return json.loads(message["text"])


def until(ws, kind):
    for _ in range(100):
        event = receive(ws)
        if event["type"] == kind:
            return event["data"]
        assert event["type"] not in {"error", "turn_done"}, event
    pytest.fail(f"Missing {kind}")


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    return SessionManager(workspace=tmp_path, data_dir=tmp_path / "sessions",
                          provider=ScriptedProvider())


@pytest.mark.parametrize("mode", list(Mode))
@pytest.mark.parametrize("legacy", [False, True])
def test_mode_ack_is_saved_and_survives_manager_restart(manager, tmp_path, mode, legacy):
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/selected") as ws:
            assert until(ws, "ready")["mode"] == "interactive"
            engine = manager.get_engine("selected")
            engine.permissions.allow_tool_for_session("write_file")
            original_messages = list(engine.messages)
            message = {"type": "set_mode", "mode": mode.value}
            if not legacy:
                message["request_id"] = "selection-1"
            ws.send_json(message)
            assert until(ws, "mode_changed") == {
                "session_id": "selected", "mode": mode.value,
                "request_id": None if legacy else "selection-1",
            }
            record = manager.session_store.load("selected")
            assert record.mode == mode.value
            assert record.messages == original_messages
            assert record.grants["tools"] == ["write_file"]
    restarted = SessionManager(workspace=tmp_path, data_dir=tmp_path / "sessions",
                               provider=ScriptedProvider())
    with TestClient(create_app(restarted)) as client:
        with client.websocket_connect("/ws/session/selected") as ws:
            assert until(ws, "ready")["mode"] == mode.value
            assert restarted.get_engine("selected").permissions.session_allow_tools == {"write_file"}


def test_mode_change_fans_out_only_to_url_session(manager):
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/one") as first, \
                client.websocket_connect("/ws/session/one") as second, \
                client.websocket_connect("/ws/session/other") as other:
            for ws in (first, second, other):
                until(ws, "ready")
            first.send_json({"type": "set_mode", "mode": "auto", "request_id": "one-1",
                             "session_id": "other"})
            expected = {"session_id": "one", "mode": "auto", "request_id": "one-1"}
            # The frame carries the viewer's ordered event_seq alongside the payload
            # (session_view, 2026-09-25); the fan-out identity is what this test pins.
            for ws in (first, second):
                frame = receive(ws)
                assert frame["type"] == "mode_changed"
                assert frame["data"] == expected
                assert isinstance(frame["event_seq"], int)
            assert manager.get_engine("other").permissions.mode == Mode.INTERACTIVE
            other.send_json({"type": "set_mode", "mode": "interactive", "request_id": "other-1"})
            assert receive(other)["data"] == {
                "session_id": "other", "mode": "interactive", "request_id": "other-1",
            }


@pytest.mark.asyncio
async def test_concurrent_choices_keep_commit_and_all_viewer_orders_identical(manager):
    manager.get_engine("serial")
    manager.get_engine("unrelated")
    entered = asyncio.Event()
    release = asyncio.Event()
    observations = [[], []]

    def listener(index):
        async def send(message):
            observations[index].append(message["data"]["mode"])
            if message["data"]["request_id"] == "first" and not entered.is_set():
                entered.set()
                await release.wait()
        return send

    for index in range(2):
        manager.register_session_client("serial", listener(index))
    first = asyncio.create_task(manager.set_permission_mode("serial", Mode.AUTO, "first"))
    await asyncio.wait_for(entered.wait(), 2)
    second = asyncio.create_task(manager.set_permission_mode("serial", Mode.DISCUSS, "second"))
    try:
        # A slow viewer in one session must not lock unrelated sessions.
        result = await asyncio.wait_for(manager.set_permission_mode("unrelated", Mode.PLAN, "other"), 2)
        assert result["ok"]
        await asyncio.sleep(0)
        assert manager.get_engine("serial").permissions.mode == Mode.AUTO
        assert not second.done()
    finally:
        release.set()
        await asyncio.gather(first, second)
    assert observations == [["auto", "discuss"], ["auto", "discuss"]]
    assert manager.get_engine("serial").permissions.mode == Mode.DISCUSS
    assert manager.session_store.load("serial").mode == "discuss"


@pytest.mark.parametrize("change", [
    {"mode": None}, {"mode": "unknown"}, {"mode": []}, {"mode": {}}, {"mode": True},
    {"request_id": None}, {"request_id": ""}, {"request_id": " "},
    {"request_id": "x" * 129}, {"request_id": {}}, {"request_id": 1},
])
def test_invalid_mode_or_request_id_is_explicit_and_does_not_mutate(manager, change):
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/invalid") as ws:
            until(ws, "ready")
            manager.persist_session("invalid")
            before = manager.session_store.load("invalid")
            message = {"type": "set_mode", "mode": "auto", "request_id": "valid"}
            message.update(change)
            ws.send_json(message)
            rejection = until(ws, "input_rejected")
            assert rejection["code"] == "permission_mode_rejected"
            assert rejection["session_id"] == "invalid"
            assert rejection["mode"] == "interactive"
            value = message["request_id"]
            assert rejection["request_id"] == (
                value if isinstance(value, str) and 0 < len(value) <= 128 and value.strip() else None
            )
            assert rejection["message"]
            assert manager.get_engine("invalid").permissions.mode == Mode.INTERACTIVE
            assert manager.session_store.load("invalid") == before


def test_save_failure_rolls_back_memory_and_emits_no_success(manager, monkeypatch):
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/failure") as ws:
            until(ws, "ready")
            manager.persist_session("failure")
            before = manager.session_store.load("failure")
            def fail(_record):
                raise OSError("test disk unavailable")
            with monkeypatch.context() as patch:
                patch.setattr(manager.session_store, "save", fail)
                ws.send_json({"type": "set_mode", "mode": "auto", "request_id": "failed"})
                rejection = receive(ws)
                assert rejection["type"] == "input_rejected"
                assert rejection["data"]["mode"] == "interactive"
                assert "test disk unavailable" in rejection["data"]["message"]
                assert manager.get_engine("failure").permissions.mode == Mode.INTERACTIVE
                assert manager.session_store.load("failure") == before
            ws.send_json({"type": "set_mode", "mode": "auto", "request_id": "retry"})
            assert receive(ws)["data"]["request_id"] == "retry"
            assert manager.session_store.load("failure").mode == "auto"


def test_actual_session_store_sql_failure_does_not_acknowledge_or_expand(manager):
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/sql-failure") as ws:
            until(ws, "ready")
            manager.persist_session("sql-failure")
            # Fail the real ConversationStore metadata write, not the manager hook.
            manager.session_store._conn.execute("""
                CREATE TEMP TRIGGER reject_mode BEFORE UPDATE OF mode ON sessions
                WHEN NEW.mode = 'auto' BEGIN
                    SELECT RAISE(ABORT, 'injected mode persistence failure');
                END
            """)
            ws.send_json({"type": "set_mode", "mode": "auto", "request_id": "sql-1"})
            rejection = receive(ws)
            assert rejection["type"] == "input_rejected"
            assert "injected mode persistence failure" in rejection["data"]["message"]
            assert manager.get_engine("sql-failure").permissions.mode == Mode.INTERACTIVE
            assert manager.session_store.load("sql-failure").mode == "interactive"
            manager.session_store._conn.execute("DROP TRIGGER reject_mode")
            ws.send_json({"type": "set_mode", "mode": "auto", "request_id": "sql-2"})
            assert receive(ws)["data"]["request_id"] == "sql-2"


def test_busy_switch_is_rejected_but_same_mode_keeps_pending_approval(manager, tmp_path):
    output = tmp_path / "approved.txt"
    manager.provider = ScriptedProvider([
        AssistantTurn(tool_calls=[ToolCall(id="write-1", name="write_file", arguments={
            "path": str(output), "content": "approved",
        })], finish_reason="tool_calls"),
        AssistantTurn(text="done", finish_reason="stop"),
    ])
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/busy") as ws:
            until(ws, "ready")
            ws.send_json({"type": "user_message", "text": "Write the result"})
            prompt = until(ws, "permission_required")
            assert manager.is_running("busy")
            ws.send_json({"type": "set_mode", "mode": "auto", "request_id": "busy-1"})
            rejection = until(ws, "input_rejected")
            assert rejection["code"] == "permission_mode_rejected"
            assert "stop" in rejection["message"].lower()
            assert manager.get_engine("busy").permissions.mode == Mode.INTERACTIVE
            assert manager.inbox.get(prompt["prompt_id"]).state == "pending"
            assert not output.exists()
            ws.send_json({"type": "set_mode", "mode": "interactive", "request_id": "same"})
            assert until(ws, "mode_changed")["request_id"] == "same"
            assert manager.inbox.get(prompt["prompt_id"]).state == "pending"
            ws.send_json({"type": "approval", "prompt_id": prompt["prompt_id"], "decision": "once"})
            until(ws, "turn_done")
            assert output.read_text() == "approved"


@pytest.mark.parametrize("mode", list(Mode))
def test_existing_five_mode_risk_and_standing_grant_matrix(tmp_path, mode):
    permissions = PermissionEngine(workspace_root=tmp_path, mode=mode)
    external = SimpleNamespace(category="connector", requires_approval=True)
    assert permissions.evaluate("read_file", {"path": "input.txt"}).allowed
    readonly = mode in {Mode.DISCUSS, Mode.PLAN}
    for name, args, meta in [
        ("write_file", {"path": "result.txt"}, None),
        ("run_shell", {"command": "echo example"}, None),
        ("discord_send_message", {"channel_id": "C1"}, external),
    ]:
        decision = permissions.evaluate(name, args, meta)
        assert decision.allowed == (mode == Mode.AUTO)
        assert decision.needs_user == (not readonly and mode != Mode.AUTO)
    outside = permissions.evaluate("write_file", {"path": str(tmp_path.parent / "outside.txt")})
    assert not outside.allowed and not outside.needs_user
    permissions.allow_tool_for_session("write_file")
    assert permissions.evaluate("write_file", {"path": "result.txt"}).allowed == (not readonly)
    permissions.session_allow_tools.remove("write_file")
    assert permissions.evaluate("write_file", {"path": "result.txt"}).allowed == (mode == Mode.AUTO)
    permissions.allow_tool_for_session("discord_send_message")
    assert permissions.evaluate("discord_send_message", {"channel_id": "C1"}, external).allowed == (mode == Mode.AUTO)
    permissions.task_rules["discord_send_message"] = {"C1"}
    assert permissions.evaluate("discord_send_message", {"channel_id": "C1"}, external).allowed == (not readonly)
    assert permissions.evaluate("discord_send_message", {"channel_id": "C2"}, external).allowed == (mode == Mode.AUTO)
    permissions.task_rules.clear()
    assert permissions.evaluate("discord_send_message", {"channel_id": "C1"}, external).allowed == (mode == Mode.AUTO)
    permissions.auto_allow_tools.add("run_shell")
    assert permissions.evaluate("run_shell", {"command": "echo example"}).allowed == (mode in {Mode.AUTO, Mode.CUSTOM})
