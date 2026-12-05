"""Capture foreground and background payloads on two actual loopback endpoints."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
import time

from fastapi.testclient import TestClient
import pytest

from coworker.server import SessionManager, create_app
from coworker.soul_kdna import SoulKdnaService
from coworker.tools.kdna_protection import InMemoryKeyStore


ATTACHMENT_NAME = "private-attachment-name.txt"
ATTACHMENT_TEXT = "private-attachment-contents"
JUDGMENT_TEXT = "private-selected-judgment"
FIRST_TEXT = "Summarize the attached work notes. " + "保留细节。" * 65 + " typed-end-marker"
MAIN_REPLY = "A draft from the attached notes."
TITLE = "Attached Work Notes Summary"
LEARNING_PROMPTS = ("You maintain a bi-temporal", "You distill durable personal")


@contextmanager
def model_endpoint(*, ollama, fail_learning=False):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, data, content_type):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/api/version":
                self.respond(b'{"version":"0.13.0"}', "application/json")
            elif self.path == "/api/tags":
                self.respond(b'{"models":[{"name":"fixture-writer"}]}', "application/json")
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != ("/api/chat" if ollama else "/v1/chat/completions"):
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            system = request["messages"][0]["content"]
            if fail_learning and any(prompt in system for prompt in LEARNING_PROMPTS):
                self.send_error(503)
                return
            title_call = "title chat sessions" in system
            text = TITLE if title_call else MAIN_REPLY
            if ollama:
                data = {"message": {"role": "assistant", "content": text}, "done": True,
                        "prompt_eval_count": 12, "eval_count": 4}
                self.respond(json.dumps(data).encode() + b"\n", "application/x-ndjson")
            elif request.get("stream"):
                data = {"id": "fixture-stream", "object": "chat.completion.chunk", "created": 1,
                        "model": request["model"], "choices": [{"index": 0,
                            "delta": {"content": text}, "finish_reason": "stop"}]}
                self.respond(f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")
            else:
                data = {"id": "fixture-title", "object": "chat.completion", "created": 1,
                        "model": request["model"], "choices": [{"index": 0,
                            "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}
                self.respond(json.dumps(data).encode(), "application/json")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def send_turn(ws, **inputs):
    ws.send_json({"type": "user_message", **inputs})
    events = []
    for _ in range(60):
        event = ws.receive_json()
        events.append(event)
        assert event["type"] not in {"error", "input_rejected"}, event
        if event["type"] == "turn_done":
            return events
    raise AssertionError("foreground turn did not finish")


def wait_for_title(manager, session_id):
    deadline = time.monotonic() + 5
    while session_id in manager._autotitle_inflight and time.monotonic() < deadline:
        time.sleep(0.005)
    assert session_id not in manager._autotitle_inflight


@pytest.mark.parametrize("fail_learning", [False, True])
def test_background_calls_stay_with_the_foreground_destination(tmp_path, fail_learning):
    state = tmp_path / "state"
    workspace = tmp_path / "workspace"
    config = workspace / ".coworker" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('small_model = "openai:fixture-small"\nmodel_reasoning_effort = "high"\n', encoding="utf-8")

    openers = {"local-title": "Local-only. " + FIRST_TEXT, "custom-title": "Custom endpoint. " + FIRST_TEXT}
    learned = {session_id: Event() for session_id in openers}
    with (
        model_endpoint(ollama=True, fail_learning=fail_learning) as (local, local_calls),
        model_endpoint(ollama=False) as (compat, compat_calls),
    ):
        manager = SessionManager(workspace=workspace, data_dir=state, model="ollama:fixture-writer")
        # Background Soul extraction requires a vault the user has opened.
        soul = SoulKdnaService(state, key_store=InMemoryKeyStore())
        assert soul.bootstrap(compile_immediately=False)["ok"]
        manager._soul_service = soul
        manager.provider._fallback_model = "openai:fixture-cloud-fallback"
        resolve_judgment = manager.resolve_work_judgment
        learn = manager.run_personal_learning_sync

        def fixture_judgment(selection, previous):
            binding, context = resolve_judgment(selection, previous)
            return binding, {**context, "block": f"<task-judgment-context>{JUDGMENT_TEXT}</task-judgment-context>"}

        manager.resolve_work_judgment = fixture_judgment

        def observe_learning(session_id, **kwargs):
            result = learn(session_id, **kwargs)
            assert result["ok"]
            learned[session_id].set()
            return result

        manager.run_personal_learning_sync = observe_learning
        with TestClient(create_app(manager)) as client:
            for name, fields in (("ollama", {"base_url": local}),
                                 ("openai", {"base_url": f"{compat}/v1", "api_key": "fixture-key"})):
                profile = client.post("/v1/providers", json={"name": name, "fields": fields})
                assert profile.json()["ok"] is True

            sessions = {"local-title": "ollama:fixture-writer", "custom-title": "openai:fixture-writer"}
            for session_id, model in sessions.items():
                with client.websocket_connect(f"/ws/session/{session_id}?agent=cowork") as ws:
                    assert ws.receive_json()["type"] == "ready"
                    send_turn(ws, client_message_id="first", text=openers[session_id], model=model,
                              judgment_selection="none", attachments=[{
                                  "kind": "text", "name": ATTACHMENT_NAME, "text": ATTACHMENT_TEXT,
                              }])
                    assert learned[session_id].wait(timeout=10), "personal learning did not finish"
                    wait_for_title(manager, session_id)
                record = manager.session_store.load(session_id)
                assert record.title == TITLE
                assert any(message["role"] == "assistant" and message.get("content") == MAIN_REPLY
                           for message in record.messages)
                assert manager._engines[session_id].small_model == "openai:fixture-small"
                rename = client.patch(f"/v1/sessions/{session_id}", json={"title": "My own title"})
                assert rename.json()["ok"] and manager.session_store.load(session_id).title == "My own title"

    for calls, session_id, title_model in (
        (local_calls, "local-title", "fixture-writer"),
        (compat_calls, "custom-title", "fixture-small"),
    ):
        assert len(calls) == 4
        main = calls[0]
        title, = [call for call in calls if "title chat sessions" in call["messages"][0]["content"]]
        assert main["model"] == "fixture-writer"
        assert title["model"] == title_model
        for prompt in LEARNING_PROMPTS:
            learning, = [call for call in calls if prompt in call["messages"][0]["content"]]
            assert learning["model"] == "fixture-writer"
            assert openers[session_id] in json.dumps(learning["messages"], ensure_ascii=False)
        foreground = json.dumps(main["messages"], ensure_ascii=False)
        for marker in (openers[session_id], ATTACHMENT_NAME, ATTACHMENT_TEXT, JUDGMENT_TEXT):
            assert marker in foreground
        assert [message["role"] for message in title["messages"]] == ["system", "user"]
        opener = title["messages"][1]["content"]
        assert opener and openers[session_id].startswith(opener) and len(opener) <= 200
        for marker in ("typed-end-marker", ATTACHMENT_NAME, ATTACHMENT_TEXT, JUDGMENT_TEXT, MAIN_REPLY):
            assert marker not in json.dumps(title, ensure_ascii=False)
    assert compat_calls[0]["reasoning_effort"] == "high"
    assert title["reasoning_effort"] == "none"
    assert "Local-only." not in json.dumps(compat_calls, ensure_ascii=False)
