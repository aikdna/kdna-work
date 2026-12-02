"""The approval prompt and its tool share the existing canonical call identity."""

import asyncio

from fastapi.testclient import TestClient

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def test_same_name_approval_prompts_retain_their_own_tool_call_ids(tmp_path, monkeypatch):
    manager = SessionManager(workspace=tmp_path, provider=ScriptedProvider([
        AssistantTurn(tool_calls=[
            ToolCall(id="write-first", name="write_file", arguments={"path": "first.txt", "content": "first"}),
            ToolCall(id="write-second", name="write_file", arguments={"path": "second.txt", "content": "second"}),
        ]),
        AssistantTurn(text="The two requests have settled.", finish_reason="stop"),
    ]))
    for name in ("_maybe_autotitle", "_commit_personal_memory", "_maybe_reflect", "_maybe_curate_skills"):
        monkeypatch.setattr(manager, name, lambda *args: None)
    client = TestClient(create_app(manager))
    with client.websocket_connect("/ws/session/approval-identity?agent=cowork") as ws:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "user_message", "text": "Prepare the two notes"})
        prompts = []
        for call_id, decision in (("write-first", "once"), ("write-second", "deny")):
            while True:
                event = ws.receive_json()
                if event["type"] == "permission_required":
                    break
            prompt = event["data"]
            assert prompt["tool_call_id"] == call_id
            assert prompt["name"] == "write_file"
            prompts.append(prompt["prompt_id"])
            pending = client.get("/v1/inbox", params={"session_id": "approval-identity", "state": "pending"}).json()["items"]
            item = next(item for item in pending if item["id"] == prompt["prompt_id"])
            assert item["tool_call_id"] == call_id
            # Approval is still authority: projecting an id must not run the call.
            assert not (tmp_path / "first.txt").exists()
            assert not (tmp_path / "second.txt").exists()
            ws.send_json({"type": "approval", "prompt_id": prompt["prompt_id"], "decision": decision})
        outcomes = {}
        while True:
            event = ws.receive_json()
            if event["type"] == "tool_finished":
                outcomes[event["data"]["tool_call_id"]] = event["data"]["status"]
            if event["type"] == "turn_done":
                break
    assert len(set(prompts)) == 2
    assert outcomes == {"write-first": "ok", "write-second": "denied"}
    assert (tmp_path / "first.txt").read_text() == "first"
    assert not (tmp_path / "second.txt").exists()


def test_restored_prompt_publication_keeps_persisted_call_identity_and_legacy_absence(tmp_path):
    manager = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    for call_id in ("first", "second", None):
        manager.inbox.add_approval(
            "restored", "Write a note?", data={"tool": "write_file", "arguments": {"path": "note.txt"}},
            tool_call_id=call_id,
        )
    restored = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    events = []

    async def collect(event):
        events.append(event)

    async def publish():
        restored.register_session_client("restored", collect)
        for item in restored.inbox.pending("restored"):
            await restored.publish_prompt(item)

    asyncio.run(publish())
    by_prompt = {event["data"]["prompt_id"]: event["data"] for event in events}
    for item in restored.inbox.pending("restored"):
        assert by_prompt[item.id].get("tool_call_id") == item.tool_call_id
        if item.tool_call_id is None:
            assert "tool_call_id" not in by_prompt[item.id]
