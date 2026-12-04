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
    entered = threading.Event()
    release = threading.Event()
    engine = manager.get_engine("pending", agent="cowork")
    original_prepare = engine._prepare_work_judgment

    async def pause_prepare(*args, **kwargs):
        entered.set()
        while not release.is_set():
            await asyncio.sleep(.005)
        return await original_prepare(*args, **kwargs)

    engine._prepare_work_judgment = pause_prepare
    engine.work_judgment_resolver = lambda selection, existing=None, **kw: (
        {
            "schema": 1,
            "mode": "none",
            "explicit": True,
            "created_at": "2026-12-03T00:00:00Z",
            "attempts": [],
        },
        {"mode": "none", "block": "", "meta": {"selection_mode": "none", "explicit": True}},
    )
    payload = {
        "type": "user_message",
        "text": "hello",
        "client_message_id": "pending-123",
        "judgment_selection": {"selections": []},
    }
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/pending?agent=cowork") as ws:
            ws.receive_json()
            ws.send_json(payload)
            assert entered.wait(2), "pre-persistence preparation did not start"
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


def test_ws_ack_emits_immediately_without_blocking_on_slow_mcp_or_context(tmp_path):
    """Issue 5 regression: user_message_accepted must be durably persisted and emitted
    immediately (<250ms) BEFORE awaiting slow cold MCP tool init, memory/soul context
    resolution, or LLM first token."""
    import time

    mcp_entered = threading.Event()
    mcp_release = threading.Event()
    ctx_release = threading.Event()
    llm_release = threading.Event()

    class GatedProvider(Provider):
        def complete(self, *, model, messages, tools=None, **settings):
            assert llm_release.wait(5), "LLM gate never released"
            return super().complete(model=model, messages=messages, tools=tools, **settings)

    provider = GatedProvider()
    manager = SessionManager(workspace=tmp_path, provider=provider, model="local:fixture")
    manager._maybe_autotitle = lambda *_: None

    original_mcp = manager.refresh_claimed_mcp_tools

    async def slow_mcp(*args, **kwargs):
        mcp_entered.set()
        while not mcp_release.is_set():
            await asyncio.sleep(0.01)
        return await original_mcp(*args, **kwargs)

    def slow_personal_context(session_id, *, ephemeral=False, soul_muted=False, query=""):
        assert ctx_release.wait(5), "personal context gate never released"
        return {
            "memory_ids": ["mem-fast-1"],
            "memory_count": 1,
            "memory_block": "<user_memory>\nFAST_ACK_MEMORY\n</user_memory>",
            "soul_active": False,
            "soul_topic_count": 0,
            "soul_block": "",
            "ephemeral": ephemeral,
        }

    manager.refresh_claimed_mcp_tools = slow_mcp
    manager.resolve_personal_context = slow_personal_context  # type: ignore[method-assign]

    payload = {
        "type": "user_message",
        "text": "下午好",
        "client_message_id": "fast-ack-001",
        "judgment_selection": "auto",
    }
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/fast-ack?agent=cowork") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"

            t0 = time.monotonic()
            ws.send_json(payload)
            # All 3 slow gates (MCP, personal context, LLM) are STILL blocked!
            ack = ws.receive_json()
            elapsed = time.monotonic() - t0
            assert ack["type"] == "user_message_accepted"
            assert ack["data"]["client_message_id"] == "fast-ack-001"
            assert elapsed < 0.5, f"user_message_accepted blocked for {elapsed:.3f}s"
            assert not mcp_release.is_set()
            assert not ctx_release.is_set()
            assert not llm_release.is_set()

            # Durable receipt is ALREADY on disk when ACK arrives.
            assert "fast-ack-001" in message_receipts(manager.session_store.load("fast-ack").messages)
            # Slow MCP init begins AFTER ACK is already delivered.
            assert mcp_entered.wait(2), "MCP refresh should run after early ACK"

            # Duplicate resend while MCP is still connecting returns idempotent ACK.
            ws.send_json(payload)
            dup_ack = ws.receive_json()
            assert dup_ack["type"] == "user_message_accepted"
            assert dup_ack["data"]["client_message_id"] == "fast-ack-001"

            # Release slow preparation and LLM -> turn completes cleanly with context injected.
            mcp_release.set()
            ctx_release.set()
            llm_release.set()
            frames = drain(ws)
            assert any(f["type"] == "turn_start" for f in frames)
            assert any(f["type"] == "turn_end" and f["data"]["status"] == "completed" for f in frames)

        assert provider.calls == 1
        sys_msg = str(provider.inputs[0][0]["content"])
        assert "FAST_ACK_MEMORY" in sys_msg
    finally:
        mcp_release.set()
        ctx_release.set()
        llm_release.set()
        close_engines(manager)
