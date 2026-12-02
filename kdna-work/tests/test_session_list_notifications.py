"""Session list freshness at durable-user and run boundaries, without step polling."""

from __future__ import annotations

import queue
import time

import pytest
from fastapi.testclient import TestClient

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture
def manager(tmp_path, monkeypatch):
    manager = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    # These tests own only list freshness. Never schedule learning or an extra title
    # completion when a turn ends; the title test invokes its real save path itself.
    for name in ("_maybe_autotitle", "_commit_personal_memory", "_maybe_reflect", "_maybe_curate_skills"):
        monkeypatch.setattr(manager, name, lambda *args: None)

    async def no_gateway():
        return []

    monkeypatch.setattr(manager, "start_gateway", no_gateway)
    return manager


@pytest.fixture
def changes(manager, monkeypatch):
    snapshots = []

    def observe(scope):
        if scope == "sessions":
            # Read at publication, rather than checking an implementation counter:
            # the consumer must be able to see committed data and current liveness.
            snapshots.append(manager.list_sessions())

    monkeypatch.setattr(manager, "notify_data_changed", observe)
    return snapshots


def _engine(manager, sid="ordinary"):
    engine = manager.get_engine(sid, agent="cowork")
    engine.messages.append({"role": "user", "content": "Prepare the session note"})
    return engine


def _row(rows, sid="ordinary"):
    return next(row for row in rows if row["session_id"] == sid)


def _next_snapshot(events, predicate, *, timeout=3):
    deadline = time.monotonic() + timeout
    while True:
        try:
            message, rows = events.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            pytest.fail("a sessions notification with the expected durable state never arrived")
        assert message == {"type": "data_changed", "data": {"scope": "sessions"}}
        if predicate(rows):
            return rows


@pytest.mark.parametrize("decision", ["once", "deny"])
def test_first_durable_user_is_visible_to_other_windows_while_approval_is_pending(
    manager, tmp_path, decision,
):
    """No turn_done, title completion, reconnect, or foreground-only row can rescue this."""
    manager.provider = ScriptedProvider([
        AssistantTurn(tool_calls=[ToolCall(
            id="write-note", name="write_file",
            arguments={"path": "session-note.txt", "content": "A short note.\n"},
        )]),
        AssistantTurn(text="The request has ended.", finish_reason="stop"),
    ])
    windows = [queue.Queue(), queue.Queue()]
    for events in windows:
        async def observe(message, events=events):
            if message.get("type") == "data_changed" and message.get("data", {}).get("scope") == "sessions":
                events.put((message, manager.list_sessions()))
        manager.register_event_client(observe)

    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/ordinary?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"
            assert client.get("/v1/sessions").json()["sessions"] == []
            assert all(events.empty() for events in windows)
            ws.send_json({
                "type": "user_message", "text": "Prepare the session note",
                "client_message_id": "first-durable-user",
            })
            seen = []
            while True:
                prompt = ws.receive_json()
                seen.append(prompt["type"])
                if prompt["type"] == "permission_required":
                    break
            assert "user_message_accepted" in seen
            assert "turn_done" not in seen
            assert manager.session_store.load("ordinary") is not None
            for events in windows:
                rows = _next_snapshot(events, lambda rows: any(
                    row["session_id"] == "ordinary" and row["liveness"] == "working" for row in rows
                ))
                assert _row(rows)["title"] == "Prepare the session note"
            assert _row(client.get("/v1/sessions").json()["sessions"])["liveness"] == "working"

            ws.send_json({"type": "approval", "decision": decision, "prompt_id": prompt["data"]["prompt_id"]})
            while ws.receive_json()["type"] != "turn_done":
                pass
            for events in windows:
                _next_snapshot(events, lambda rows: any(
                    row["session_id"] == "ordinary" and row["liveness"] == "idle" for row in rows
                ))
            assert (tmp_path / "session-note.txt").exists() is (decision == "once")


@pytest.mark.parametrize("claim", ["mark_running", "try_mark_running"])
def test_existing_session_notifies_running_and_idle_once(manager, changes, claim):
    engine = _engine(manager)
    manager.save("ordinary", engine)
    changes.clear()

    getattr(manager, claim)("ordinary")
    assert [_row(rows)["liveness"] for rows in changes] == ["working"]
    assert manager.try_mark_running("ordinary") is False
    manager.mark_running("ordinary")
    assert len(changes) == 1

    manager.mark_idle("ordinary")
    assert [_row(rows)["liveness"] for rows in changes] == ["working", "idle"]
    manager.mark_idle("ordinary")
    assert len(changes) == 2


def test_unpersisted_claim_and_release_do_not_create_a_ghost(manager, changes):
    manager.get_engine("unused", agent="cowork")
    assert manager.try_mark_running("unused") is True
    manager.mark_idle("unused")
    assert manager.list_sessions() == []
    assert changes == []


def test_first_user_notifies_even_when_a_system_only_record_already_exists(manager, changes):
    """Record existence is not proof that an ordinary task has actually begun."""
    engine = manager.get_engine("ordinary", agent="cowork")
    assert not any(message.get("role") == "user" for message in engine.messages)
    manager.save("ordinary", engine)
    assert changes == []
    assert manager.session_store.load("ordinary") is not None
    assert manager.try_mark_running("ordinary") is True
    assert changes == []
    engine.messages.append({"role": "user", "content": "Prepare the session note"})
    manager.save("ordinary", engine)
    assert len(changes) == 1
    assert _row(changes[0])["liveness"] == "working"
    assert any(message.get("role") == "user" for message in manager.session_store.load("ordinary").messages)


@pytest.mark.parametrize("failure", ["authorization", "persistence"])
def test_failed_first_save_does_not_notify_or_poison_successful_retry(manager, changes, monkeypatch, failure):
    engine = _engine(manager)
    assert manager.try_mark_running("ordinary") is True
    assert changes == []  # the new row is not durable yet

    def fail(*args, **kwargs):
        raise OSError("synthetic save refusal")

    with monkeypatch.context() as patch:
        if failure == "authorization":
            patch.setattr(manager.assistant_access, "check_save", fail)
        else:
            patch.setattr(manager.session_store, "save", fail)
        with pytest.raises(OSError, match="synthetic save refusal"):
            manager.save("ordinary", engine)
    assert changes == []
    assert manager.session_store.load("ordinary") is None
    manager.mark_idle("ordinary")
    assert changes == []

    assert manager.try_mark_running("ordinary") is True
    manager.save("ordinary", engine)
    assert len(changes) == 1
    assert _row(changes[0])["liveness"] == "working"
    assert _row(changes[0])["title"] == "Prepare the session note"


def test_tool_checkpoints_and_identical_saves_do_not_repeat_list_notifications(manager, changes):
    engine = _engine(manager)
    manager.mark_running("ordinary")
    manager.save("ordinary", engine)
    assert len(changes) == 1
    changes.clear()
    manager.save("ordinary", engine)
    for index in range(3):
        engine.messages.extend([
            {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"read-{index}", "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": f"read-{index}", "content": "read completed"},
        ])
        manager.save("ordinary", engine)
    assert changes == []
    engine.messages.append({"role": "assistant", "content": "The note is ready."})
    manager.save("ordinary", engine)
    manager.mark_idle("ordinary")
    assert len(changes) == 1
    assert _row(changes[0])["liveness"] == "idle"
    assert _row(changes[0])["response_revision"] is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["saved", "manual_title", "failed_save"])
async def test_auto_title_notifies_only_after_successful_save(manager, changes, monkeypatch, outcome):
    engine = _engine(manager)
    engine.provider = ScriptedProvider([AssistantTurn(text="Session Note Planning", finish_reason="stop")])
    manager.save("ordinary", engine)
    if outcome == "manual_title":
        manager.rename_session("ordinary", "My own title")
    elif outcome == "failed_save":
        def fail(*args):
            raise OSError("synthetic title save failure")
        monkeypatch.setattr(manager.session_store, "set_auto_title", fail)
    changes.clear()
    before = manager.session_store.load("ordinary").updated_at
    await manager._generate_autotitle("ordinary", engine, "Prepare the session note")
    assert manager.session_store.load("ordinary").updated_at == before
    if outcome == "saved":
        assert len(changes) == 1
        assert _row(changes[0])["title"] == "Session Note Planning"
    else:
        assert changes == []
        if outcome == "manual_title":
            assert manager.session_store.load("ordinary").title == "My own title"


def test_refresh_keeps_existing_private_and_internal_row_filters(manager, changes, tmp_path, monkeypatch):
    for sid in ("__internal_note", "protected-note"):
        manager.session_store.save(SessionRecord(
            session_id=sid, workspace=str(tmp_path), model="scripted", mode="interactive",
            messages=[{"role": "user", "content": "Not an ordinary recent task"}], agent="cowork",
        ))
    manager.session_store.create_assistant_session(SessionRecord(
        session_id="other-account-note", workspace=str(tmp_path), model="scripted", mode="interactive",
        messages=[], assistant_id="other-account-assistant", agent="cowork",
    ))
    monkeypatch.setattr(manager.assistant_project_runtime, "protected_session", lambda sid: sid == "protected-note")
    engine = _engine(manager)
    manager.mark_running("ordinary")
    manager.save("ordinary", engine)
    assert len(changes) == 1
    assert [row["session_id"] for row in changes[0]] == ["ordinary"]


@pytest.mark.parametrize("sid", ["__internal_note", "protected-note"])
def test_non_sidebar_sessions_do_not_broadcast_ordinary_run_changes(manager, changes, monkeypatch, sid):
    engine = _engine(manager, sid)
    manager.save(sid, engine)
    if sid == "protected-note":
        monkeypatch.setattr(manager.assistant_project_runtime, "protected_session", lambda value: value == sid)
    changes.clear()
    manager.mark_running(sid)
    manager.mark_idle(sid)
    assert changes == []
