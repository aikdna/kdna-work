"""Real session WebSockets bind decisions to durable Inbox identities."""

import json

import anyio
import pytest
from fastapi.testclient import TestClient

from coworker.inbox import InboxStore
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app


PROMPTS = {
    "approval": ("write_file", "permission_required", "approval"),
    "question": ("ask_user", "question_requested", "question_response"),
    "directory": ("request_directory", "directory_requested", "directory_response"),
    "plan": ("propose_plan", "plan_proposed", "plan_response"),
}


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self.turns = list(turns)

    def complete(self, *, messages, **kwargs):
        if messages and messages[0].get("content") == SessionManager._AUTOTITLE_PROMPT:
            return AssistantTurn(text="Identity test", finish_reason="stop")
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def tool(kind, ident="call", **args):
    return AssistantTurn(tool_calls=[ToolCall(id=ident, name=PROMPTS[kind][0], arguments=args)],
                         finish_reason="tool_calls")


def done():
    return AssistantTurn(text="done", finish_reason="stop")


def receive(ws):
    # A missing protocol event must fail the test instead of hanging its runner.
    async def bounded():
        with anyio.fail_after(5):
            return await ws._send_rx.receive()
    message = ws.portal.call(bounded)
    ws._raise_on_close(message)
    return json.loads(message["text"])


def until(ws, kind):
    for _ in range(100):
        event = receive(ws)
        if event["type"] == kind:
            return event
        assert event["type"] not in {"error", "turn_done"}, event
    pytest.fail(f"did not receive {kind}")


def settled(ws, prompt_id):
    """The resolution ack and engine completion may interleave across viewers."""
    acknowledgement = None
    ended = False
    for _ in range(100):
        event = receive(ws)
        assert event["type"] not in {"error", "input_rejected"}, event
        if event["type"] == "prompt_response_accepted":
            assert event["data"]["prompt_id"] == prompt_id
            acknowledgement = event["data"]
        elif event["type"] == "turn_done":
            ended = True
        if acknowledgement is not None and ended:
            return acknowledgement
    pytest.fail("missing prompt acknowledgement or turn completion")


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global-state"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    return tmp_path


def make_manager(root, turns):
    return SessionManager(workspace=root, data_dir=root / "sessions",
                          provider=ScriptedProvider(turns))


def start(ws, kind="approval"):
    until(ws, "ready")
    if kind == "plan":
        ws.send_json({"type": "set_mode", "mode": "plan"})
    ws.send_json({"type": "user_message", "text": "Work on this task"})
    return until(ws, PROMPTS[kind][1])["data"]


def reply(kind, prompt_id, root):
    data = {"type": PROMPTS[kind][2], "prompt_id": prompt_id}
    data.update({
        "approval": {"decision": "once"},
        "question": {"answer": "a"},
        "directory": {"granted": True, "path": str(root), "writable": False},
        "plan": {"approved": True, "mode": "interactive", "feedback": ""},
    }[kind])
    return data


def args_for(kind, root):
    return {
        "approval": {"path": str(root / "result.txt"), "content": "approved"},
        "question": {"question": "Which?", "options": ["a", "b"]},
        "directory": {"path": str(root), "reason": "Read these inputs", "writable": False},
        "plan": {"plan": "Implement the agreed change"},
    }[kind]


@pytest.mark.parametrize("kind", PROMPTS)
def test_fresh_prompt_is_durable_and_immediately_answerable(environment, kind):
    root = environment
    manager = make_manager(root, [tool(kind, **args_for(kind, root)), done()])
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/fresh") as ws:
            data = start(ws, kind)
            assert data["prompt_kind"] == kind and data["session_id"] == "fresh"
            item = InboxStore(manager.inbox.path).get(data["prompt_id"])
            assert item and item.state == "pending" and item.kind == kind
            assert manager.session_store.load("fresh") is not None
            ws.send_json(reply(kind, item.id, root))
            ack = settled(ws, item.id)
            assert ack == {"prompt_id": item.id, "prompt_kind": kind,
                           "session_id": "fresh", "resolution": manager.inbox.get(item.id).resolution}
            assert manager.inbox.get(item.id).state == "resolved"
            if kind == "approval":
                assert (root / "result.txt").read_text() == "approved"


@pytest.mark.parametrize("case", ["missing", "object", "empty", "unknown", "foreign", "wrong_kind", "invalid_answer"])
def test_bad_response_does_not_touch_current_or_other_item(environment, case):
    root = environment
    manager = make_manager(root, [tool("approval", **args_for("approval", root)), done()])
    foreign = manager.inbox.add_approval("elsewhere", "Other task")
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/own") as ws:
            data = start(ws)
            ident = data["prompt_id"]
            message = reply("approval", ident, root)
            if case == "missing":
                message.pop("prompt_id")
            elif case == "object":
                message["prompt_id"] = {"malicious": "x" * 10000}
            elif case == "empty":
                message["prompt_id"] = ""
            elif case == "unknown":
                message["prompt_id"] = "unknown"
            elif case == "foreign":
                message["prompt_id"] = foreign.id
            elif case == "wrong_kind":
                message = {"type": "question_response", "prompt_id": ident, "answer": "always"}
            else:
                message["decision"] = "always"
            before = manager.inbox.path.read_bytes()
            ws.send_json(message)
            rejection = until(ws, "input_rejected")["data"]
            assert rejection["code"] == "prompt_response_rejected"
            assert rejection["session_id"] == "own"
            assert rejection["prompt_kind"] == ("question" if case == "wrong_kind" else "approval")
            assert rejection["prompt_id"] is None or isinstance(rejection["prompt_id"], str)
            assert rejection["message"]
            assert manager.inbox.path.read_bytes() == before
            assert not (root / "result.txt").exists()
            assert not manager._engines["own"].permissions.session_allow_tools
            ws.send_json(reply("approval", ident, root))
            settled(ws, ident)
            assert (root / "result.txt").read_text() == "approved"
            assert foreign.state == "pending"


@pytest.mark.parametrize("kind,patch", [
    ("approval", {"decision": True}), ("approval", {"decision": None}),
    ("question", {"answer": {"answer": "a"}}), ("question", {"answer": None}),
    ("directory", {"granted": "true"}), ("directory", {"path": ""}),
    ("directory", {"writable": "false"}), ("directory", {"path": None}),
    ("plan", {"approved": "true"}), ("plan", {"mode": "plan"}),
    ("plan", {"feedback": []}),
])
def test_invalid_answer_values_remain_pending(environment, kind, patch):
    root = environment
    manager = make_manager(root, [tool(kind, **args_for(kind, root)), done()])
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/values") as ws:
            data = start(ws, kind)
            message = reply(kind, data["prompt_id"], root)
            message.update(patch)
            ws.send_json(message)
            assert until(ws, "input_rejected")["data"]["code"] == "prompt_response_rejected"
            assert manager.inbox.get(data["prompt_id"]).state == "pending"
            ws.send_json(reply(kind, data["prompt_id"], root))
            settled(ws, data["prompt_id"])


def test_two_viewers_share_one_prompt_and_duplicate_cannot_answer_next(environment):
    root = environment
    manager = make_manager(root, [tool("question", "first", question="First?"), done(),
                                  tool("question", "second", question="Second?"), done()])
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/two") as one, client.websocket_connect("/ws/session/two") as two:
            until(two, "ready")
            first = start(one, "question")
            mirrored = until(two, "question_requested")["data"]
            assert first == mirrored
            two.send_json(reply("question", first["prompt_id"], root))
            for ws in (one, two):
                settled(ws, first["prompt_id"])
            one.send_json({"type": "user_message", "text": "Next question"})
            second = until(one, "question_requested")["data"]
            until(two, "question_requested")
            assert second["prompt_id"] != first["prompt_id"]
            two.send_json(reply("question", first["prompt_id"], root))
            receipt = until(two, "prompt_response_accepted")["data"]
            assert receipt["prompt_id"] == first["prompt_id"]
            assert receipt["resolution"] == manager.inbox.get(first["prompt_id"]).resolution
            assert manager.inbox.get(second["prompt_id"]).state == "pending"
            one.send_json(reply("question", second["prompt_id"], root))
            for ws in (one, two):
                settled(ws, second["prompt_id"])


@pytest.mark.parametrize("via_rest", [False, True])
def test_reconnect_keeps_item_identity_and_rest_resolution(environment, via_rest):
    root = environment
    manager = make_manager(root, [tool("approval", **args_for("approval", root)), done()])
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/reconnect") as ws:
            data = start(ws)
        pending = client.get("/v1/inbox/reconcile?session_id=reconnect").json()["pending"]
        assert [item["id"] for item in pending] == [data["prompt_id"]]
        with client.websocket_connect("/ws/session/reconnect") as ws:
            until(ws, "ready")
            if via_rest:
                assert client.post(f"/v1/inbox/{data['prompt_id']}/resolve",
                                   json={"resolution": "allow"}).json()["ok"]
            else:
                ws.send_json(reply("approval", data["prompt_id"], root))
            settled(ws, data["prompt_id"])
            assert (root / "result.txt").read_text() == "approved"


def test_stopped_prompt_id_cannot_answer_a_new_prompt(environment):
    root = environment
    manager = make_manager(root, [tool("approval", "old", **args_for("approval", root)),
                                  tool("approval", "new", **args_for("approval", root)), done()])
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/stopped") as ws:
            old = start(ws)
            ws.send_json({"type": "interrupt"})
            until(ws, "turn_done")
            ws.send_json({"type": "user_message", "text": "Start again"})
            new = until(ws, "permission_required")["data"]
            ws.send_json(reply("approval", old["prompt_id"], root))
            until(ws, "input_rejected")
            assert manager.inbox.get(new["prompt_id"]).state == "pending"
            assert not (root / "result.txt").exists()
            ws.send_json(reply("approval", new["prompt_id"], root))
            settled(ws, new["prompt_id"])
            assert (root / "result.txt").read_text() == "approved"


@pytest.mark.parametrize("kind,fields", [
    ("approval", {"decision": "deny"}),
    ("question", {"answer": ""}),
    ("question", {"answer": '{"Region":"a","Format":"b"}'}),
    ("directory", {"granted": False}),
    ("plan", {"approved": False}),
])
def test_existing_empty_text_and_minimal_denials_are_valid(environment, kind, fields):
    root = environment
    manager = make_manager(root, [tool(kind, **args_for(kind, root)), done()])
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/denial") as ws:
            data = start(ws, kind)
            ws.send_json({"type": PROMPTS[kind][2], "prompt_id": data["prompt_id"], **fields})
            ack = settled(ws, data["prompt_id"])
            assert manager.inbox.get(data["prompt_id"]).resolution == ack["resolution"]
            if kind == "approval":
                assert not (root / "result.txt").exists()


def test_client_session_field_cannot_override_socket_session(environment):
    root = environment
    manager = make_manager(root, [tool("question", question="Which?"), done()])
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/url-owner") as ws:
            data = start(ws, "question")
            ws.send_json({**reply("question", data["prompt_id"], root), "session_id": "forged"})
            assert settled(ws, data["prompt_id"])["session_id"] == "url-owner"
