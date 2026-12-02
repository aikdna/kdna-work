"""Transport retries identify input; they never replay work automatically."""
import asyncio
import threading

from fastapi.testclient import TestClient

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app
from coworker.server.message_receipts import message_digest, message_receipts, valid_client_message_id


class Provider(ProviderClient):
    def __init__(self):
        self.calls = 0
        self.inputs = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        self.inputs.append(messages)
        return AssistantTurn(text="Receipt fixture completed.", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def drain(ws):
    frames = []
    while True:
        frame = ws.receive_json()
        frames.append(frame)
        if frame["type"] == "turn_done":
            return frames


def close_engines(manager):
    for engine in manager._engines.values():
        if getattr(engine, "executor", None):
            engine.executor.close()


def test_digest_covers_transport_attachment_bytes_and_validates_identity():
    payload = {"text": "check", "attachments": [{"kind": "text", "name": "a.txt", "text": "one"}]}
    original = message_digest(**payload)
    payload["attachments"][0]["text"] = "two"
    assert message_digest(**payload) != original
    assert valid_client_message_id("client-message-123")
    assert not valid_client_message_id(" x") and not valid_client_message_id("x" * 129)


def test_ack_is_durable_and_duplicate_does_not_execute_after_reconnect_or_restart(tmp_path):
    provider = Provider()
    manager = SessionManager(workspace=tmp_path, provider=provider)
    manager._maybe_autotitle = lambda *_: None
    payload = {"type": "user_message", "text": "Read the fixture", "client_message_id": "request-123",
               "attachments": [{"kind": "text", "name": "note.txt", "text": "one"}]}
    try:
        client = TestClient(create_app(manager))
        with client.websocket_connect("/ws/session/receipt?agent=chat") as ws:
            assert ws.receive_json()["data"]["accepted_client_message_ids"] == []
            ws.send_json(payload)
            ack = ws.receive_json()
            assert ack["type"] == "user_message_accepted"
            assert ack["data"]["client_message_id"] == "request-123"
            assert "request-123" in message_receipts(manager.session_store.load("receipt").messages)
            frames = drain(ws)
            assert frames[0]["type"] == "turn_start"
            assert frames[0]["data"]["client_message_id"] == "request-123"
        assert provider.calls == 1
        assert not any("_client_message_id" in message or "_client_message_digest" in message
                       for message in provider.inputs[0])
        with client.websocket_connect("/ws/session/receipt?agent=chat") as ws:
            assert ws.receive_json()["data"]["accepted_client_message_ids"] == ["request-123"]
            ws.send_json(payload)
            assert ws.receive_json()["type"] == "user_message_accepted"
            changed = {**payload, "attachments": [{"kind": "text", "name": "note.txt", "text": "two"}]}
            ws.send_json(changed)
            rejection = ws.receive_json()
            assert rejection["data"]["code"] == "client_message_id_conflict"
            assert rejection["data"]["client_message_id"] == "request-123"
        assert provider.calls == 1
    finally:
        close_engines(manager)
    restarted_provider = Provider()
    restarted = SessionManager(workspace=tmp_path, provider=restarted_provider)
    restarted._maybe_autotitle = lambda *_: None
    try:
        with TestClient(create_app(restarted)).websocket_connect("/ws/session/receipt?agent=chat") as ws:
            ready = ws.receive_json()
            assert ready["data"]["accepted_client_message_ids"] == ["request-123"]
            ws.send_json(payload)
            assert ws.receive_json()["type"] == "user_message_accepted"
        assert restarted_provider.calls == 0
    finally:
        close_engines(restarted)


def test_unsaved_engine_tail_is_not_a_durable_delivery_ack(tmp_path):
    provider = Provider()
    manager = SessionManager(workspace=tmp_path, provider=provider)
    manager._maybe_autotitle = lambda *_: None
    engine = manager.get_engine("unsaved", agent="chat")
    engine.messages.append({"role": "user", "content": "hello", "_client_message_id": "unsaved-123",
                            "_client_message_digest": message_digest(text="hello", attachments=[])})
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/unsaved?agent=chat") as ws:
            ready = ws.receive_json()
            assert ready["data"]["accepted_client_message_ids"] == []
            ws.send_json({"type": "user_message", "text": "hello", "client_message_id": "unsaved-123"})
            assert ws.receive_json()["data"]["code"] == "client_message_unconfirmed"
        assert provider.calls == 0
    finally:
        close_engines(manager)


def test_identical_duplicate_during_preparation_is_pending_and_runs_once(tmp_path):
    provider = Provider()
    manager = SessionManager(workspace=tmp_path, provider=provider)
    manager._maybe_autotitle = lambda *_: None
    release = threading.Event()
    original = manager.refresh_claimed_mcp_tools
    async def pause(*args):
        while not release.is_set():
            await asyncio.sleep(.005)
        return await original(*args)
    manager.refresh_claimed_mcp_tools = pause
    payload = {"type": "user_message", "text": "hello", "client_message_id": "pending-123"}
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/pending?agent=chat") as ws:
            ws.receive_json()
            ws.send_json(payload)
            ws.send_json(payload)
            assert ws.receive_json()["type"] == "user_message_pending"
            ws.send_json({**payload, "text": "different"})
            assert ws.receive_json()["data"]["code"] == "client_message_id_conflict"
            release.set()
            assert ws.receive_json()["type"] == "user_message_accepted"
            drain(ws)
        assert provider.calls == 1
        assert len([m for m in manager.session_store.load("pending").messages if m.get("role") == "user"]) == 1
    finally:
        release.set()
        close_engines(manager)
