"""Unread response proof stays bound to canonical history, without model calls."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from fastapi.testclient import TestClient

from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app
from coworker.session_responses import session_response
from coworker.sessions import SessionRecord


class OfflineProvider(ProviderClient):
    def complete(self, **kwargs):
        raise AssertionError("reading response identity must not call a model")

    def capabilities(self, model):
        return ModelCapabilities()


def manager_for(tmp_path):
    return SessionManager(workspace=tmp_path, data_dir=tmp_path / "records",
                          provider=OfflineProvider())


def save(manager, tmp_path, sid, messages):
    manager.session_store.save(SessionRecord(
        session_id=sid, workspace=str(tmp_path), model="", mode="interactive",
        agent="cowork", messages=messages,
    ))


def listed_revision(manager, sid):
    return next(row["response_revision"] for row in manager.list_sessions()
                if row["session_id"] == sid)


def test_history_and_list_share_reply_revision_across_metadata_saves_and_restart(tmp_path):
    manager = manager_for(tmp_path)
    messages = [{"role": "user", "content": "request"},
                {"role": "assistant", "content": "returned answer", "ts": 42.5}]
    save(manager, tmp_path, "task", messages)
    client = TestClient(create_app(manager))
    body = client.get("/v1/sessions/task/messages").json()
    revision = listed_revision(manager, "task")
    assert revision == body["response_revision"]
    assert body["messages"] == messages
    assert body["latest_response"] == {"text": "returned answer", "ts": 42.5}

    manager.rename_session("task", "a new name")
    manager.set_session_flags("task", pinned=True, archived=True)
    record = manager.session_store.load("task")
    record.compaction = {"boundary": 2, "summary": "compressed outbound view"}
    record.messages.extend([
        {"role": "user", "content": "another request"},
        {"role": "assistant", "content": "", "reasoning": "thinking",
         "tool_calls": [{"id": "call"}]},
        {"role": "tool", "content": "tool result", "tool_call_id": "call"},
        {"role": "notice", "kind": "compacted", "content": "context summarized"},
    ])
    manager.session_store.save(record)
    manager.session_store.save(record)
    assert listed_revision(manager, "task") == revision
    assert client.get("/v1/sessions/task/messages").json()["response_revision"] == revision
    assert listed_revision(manager_for(tmp_path), "task") == revision

    # A real second return with exactly the same bytes still advances its ordinal.
    record.messages.append(deepcopy(messages[-1]))
    manager.session_store.save(record)
    next_revision = listed_revision(manager, "task")
    assert next_revision != revision
    assert next_revision.startswith("2:")
    assert client.get("/v1/sessions/task/messages").json()["response_revision"] == next_revision


def test_history_revision_comes_from_one_detached_live_snapshot(tmp_path, monkeypatch):
    manager = manager_for(tmp_path)
    canonical = [{"role": "assistant", "content": "snapshot answer", "ts": 7}]
    calls = []
    def read_once(sid):
        calls.append(sid)
        assert len(calls) == 1
        return canonical
    monkeypatch.setattr(manager, "session_messages", read_once)
    snapshot = manager.session_messages_snapshot("task")
    canonical[0]["content"] = "later rewrite"
    assert snapshot["messages"][0]["content"] == "snapshot answer"
    assert snapshot["response_revision"] == session_response(snapshot["messages"])["response_revision"]
    assert snapshot["latest_response"]["text"] == "snapshot answer"


def test_live_canonical_reply_takes_precedence_over_cold_cache(tmp_path):
    manager = manager_for(tmp_path)
    old = [{"role": "assistant", "content": "old answer"}]
    save(manager, tmp_path, "task", old)
    old_revision = listed_revision(manager, "task")
    live = [*old, {"role": "assistant", "content": "new visible return", "ts": 8}]
    manager._engines["task"] = SimpleNamespace(messages=live)
    new_revision = listed_revision(manager, "task")
    assert new_revision != old_revision
    body = TestClient(create_app(manager)).get("/v1/sessions/task/messages").json()
    assert body["messages"] == live
    assert body["response_revision"] == new_revision


def test_cold_cache_avoids_reloading_but_observes_another_writer(tmp_path, monkeypatch):
    manager = manager_for(tmp_path)
    save(manager, tmp_path, "task", [{"role": "assistant", "content": "first"}])
    reads = []
    original = manager.session_store.load
    def counted(sid):
        reads.append(sid)
        return original(sid)
    monkeypatch.setattr(manager.session_store, "load", counted)
    first = listed_revision(manager, "task")
    assert reads == ["task"]
    manager.rename_session("task", "renamed")
    assert listed_revision(manager, "task") == first
    assert reads == ["task"]
    other = manager_for(tmp_path)
    record = other.session_store.load("task")
    record.messages.append({"role": "assistant", "content": "second"})
    other.session_store.save(record)
    assert listed_revision(manager, "task") != first
    assert reads == ["task", "task"]


def test_empty_history_and_damaged_history_make_no_unread_claim(tmp_path):
    manager = manager_for(tmp_path)
    save(manager, tmp_path, "empty", [{"role": "user", "content": "waiting"}])
    save(manager, tmp_path, "damaged", [{"role": "assistant", "content": "old answer"}])
    assert listed_revision(manager, "damaged") is not None
    manager.session_store._file("damaged").write_text("broken json\n")
    assert listed_revision(manager, "damaged") is None
    assert listed_revision(manager, "empty") is None
    client = TestClient(create_app(manager), raise_server_exceptions=False)
    assert client.get("/v1/sessions/unknown/messages").json() == {
        "messages": [], "response_revision": None, "latest_response": None,
    }
    assert client.get("/v1/sessions/damaged/messages").status_code == 500


def test_websocket_ready_exposes_identity_from_its_history_snapshot(tmp_path):
    manager = manager_for(tmp_path)
    messages = [{"role": "user", "content": "request"},
                {"role": "assistant", "content": "saved return", "ts": 12}]
    save(manager, tmp_path, "task", messages)
    client = TestClient(create_app(manager))
    with client.websocket_connect("/ws/session/task") as socket:
        ready = socket.receive_json()
        assert ready["type"] == "ready"
        snapshot = ready["data"]["snapshot"]
        assert snapshot["messages"] == messages
        assert snapshot["response_revision"] == session_response(messages)["response_revision"]
        assert snapshot["latest_response"] == {"text": "saved return", "ts": 12}
