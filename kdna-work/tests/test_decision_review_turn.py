"""Normal Cowork turns deliver the saved version checked against direct public reads."""

import hashlib
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from docx import Document

from coworker import agent
from coworker.events import EventType
from coworker.permissions import Mode
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.providers.base import StreamChunk
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord
from coworker.tools.kdna_protection import KeyringKeyStore
from coworker.web import fetch
from coworker.web.providers import SearchResult, WebSearchProvider
from coworker.web.tool import make_web_search_tool


OPERATOR_URL = "https://museum.example/visit/east"
FAILED_URL = "https://museum.example/visit/west"
SEARCH_URL = "https://guide.example/museum-hours"
SEARCH_SNIPPET = "An unofficial summary says both branches open every day."
POSTED_RULE = "The East Branch is closed on Thursday."


class LocalSearch(WebSearchProvider):
    name = "fixture"

    def search(self, query, max_results=5):
        return [SearchResult("Visitor forum", SEARCH_URL, SEARCH_SNIPPET)]


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self.turns = iter(turns)
        self.requests = []

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        self.requests.append((messages, tools))
        try:
            reply = next(self.turns)
        except StopIteration:
            pytest.fail("Cowork sent an unexpected model request")
        return reply(messages, tools) if callable(reply) else reply

    def stream(self, *, model, messages, tools=None, **settings):
        turn = self.complete(model=model, messages=messages, tools=tools, **settings)
        if turn.text:
            yield StreamChunk(text_delta=turn.text, reasoning_delta=turn.reasoning)
        yield StreamChunk(turn=turn)


@pytest.fixture
def fetched_urls(monkeypatch):
    observed = []

    def read_fixture(_client, url, *, allow_proxy_tun):
        observed.append(url)
        assert url in {OPERATOR_URL, FAILED_URL}
        if url == FAILED_URL:
            raise PermissionError("Fixture source unavailable")
        return httpx.Response(
            200, text=POSTED_RULE, request=httpx.Request("GET", url),
            headers={"content-type": "text/plain; charset=utf-8"},
        )

    monkeypatch.setattr(fetch, "get_checked", read_fixture)
    monkeypatch.setattr(
        agent, "make_web_search_tool",
        lambda secrets: make_web_search_tool(secrets, provider=LocalSearch()),
    )
    return observed


@pytest.fixture(autouse=True)
def isolated_native_keys(monkeypatch):
    def unexpected_keychain(*args, **kwargs):
        pytest.fail("Ordinary Cowork turns must not access the system key store")

    monkeypatch.setattr(KeyringKeyStore, "_resolve_keyring", unexpected_keychain)


@asynccontextmanager
async def _cowork(tmp_path, provider, *, history=()):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = SessionManager(
        workspace=workspace, data_dir=tmp_path / "state", provider=provider,
        model="local:fixture", mode=Mode.AUTO,
    )

    async def unexpected_prompt(request):
        pytest.fail(f"Full access unexpectedly prompted for {request.tool_name}")

    try:
        if history:
            manager.session_store.save(SessionRecord(
                session_id="decision-review", agent="cowork", model="local:fixture",
                mode=Mode.AUTO.value, workspace=str(workspace), messages=list(history),
            ))
        engine = manager.get_engine("decision-review", agent="cowork", approver=unexpected_prompt)
        assert engine.reply_artifact_history
        yield engine, workspace
    finally:
        await manager.aclose()


def _tool(call_id, name, **arguments):
    return AssistantTurn(tool_calls=[ToolCall(call_id, name, arguments)])


async def _run(engine, request):
    events = [event async for event in engine.run(request)]
    assert events[-1].type == EventType.TURN_END
    return events


def _view(events):
    return "\n".join(
        json.dumps(event.data, ensure_ascii=False)
        for event in events
        if event.type in {EventType.ASSISTANT_DELTA, EventType.REASONING_DELTA, EventType.ASSISTANT_MESSAGE}
    )


def _review_packet(messages, tools):
    assert not tools
    assert [message["role"] for message in messages] == ["system", "user"]
    return json.loads(messages[-1]["content"])


def _review_reply(checks):
    return AssistantTurn(text=json.dumps({"checks": checks}), reasoning="Internal comparison details.")


def _saved_replacement(engine, workspace, events, name):
    assert [event.data["status"] for event in events
            if event.type == EventType.TOOL_FINISHED and event.data.get("name") == "replace_in_file"] == ["ok"]
    path = workspace / name
    data = path.read_bytes()
    write = engine.provenance.lookup(str(path))
    assert write.sha256 == "sha256:" + hashlib.sha256(data).hexdigest()
    return data.decode()


@pytest.mark.asyncio
async def test_cowork_revises_saved_html_and_reply_with_the_operator_read(tmp_path, fetched_urls):
    name = "visit.html"
    bad_rule = "The East Branch is open on Thursday."
    original = f"<html><body><h1>Gallery visit</h1><p>{bad_rule}</p></body></html>"

    def audit(messages, tools):
        packet = _review_packet(messages, tools)
        source, = packet["public_reads"]
        assert source["url"] == OPERATOR_URL
        assert source["text"] == POSTED_RULE
        assert SEARCH_URL not in json.dumps(packet)
        assert SEARCH_SNIPPET not in json.dumps(packet)
        required = [block for block in packet["draft"] if block["required"]]
        assert {block["surface"] for block in required} == {"reply", name}
        return _review_reply([
            {"id": block["id"], "status": "verified", "source_id": source["id"],
             "quote": POSTED_RULE, "replacement": POSTED_RULE}
            for block in required
        ])

    provider = ScriptedProvider([
        _tool("search", "web_search", query="Thursday hours for the East Branch"),
        _tool("direct", "web_fetch", url=OPERATOR_URL),
        _tool("write", "write_file", path=name, content=original),
        AssistantTurn(text=f"{bad_rule}\n\n[Open](artifact:{name})"),
        audit,
    ])
    async with _cowork(tmp_path, provider) as (engine, workspace):
        events = await _run(engine, "Can I visit the East Branch on Thursday? Save a short HTML plan.")
        assert len(provider.requests) == 5, _view(events)
        assert fetched_urls == [OPERATOR_URL]
        saved = _saved_replacement(engine, workspace, events, name)
        assert "<h1>Gallery visit</h1>" in saved
        assert f"<p>{POSTED_RULE}</p>" in saved
        assert f'href="{OPERATOR_URL}"' in saved
        assert bad_rule not in saved
        visible = _view(events)
        assert POSTED_RULE in visible and f"artifact:{name}" in visible
        assert bad_rule not in visible and "checks" not in visible
        assert "Internal comparison details." not in visible


@pytest.mark.asyncio
async def test_cowork_repairs_an_omitted_passage_before_delivering_the_file(tmp_path, fetched_urls):
    name = "visit.html"
    missed = "Go to the East Branch at 14:00 on Thursday and ask for a discounted ticket."
    original = f"<h1>Gallery visit</h1><p>{missed}</p>"
    reply = "The East Branch is open on Thursday."

    def audit(messages, tools):
        packet = _review_packet(messages, tools)
        source, = packet["public_reads"]
        block = next(block for block in packet["draft"] if block["surface"] == "reply" and block["required"])
        return _review_reply([{"id": block["id"], "status": "verified", "source_id": source["id"],
                               "quote": POSTED_RULE, "replacement": POSTED_RULE}])

    def repair(messages, tools):
        packet = _review_packet(messages, tools)
        source, = packet["public_reads"]
        block, = packet["draft"]
        assert block["text"] == missed
        return _review_reply([{"id": block["id"], "status": "verified", "source_id": source["id"],
                               "quote": POSTED_RULE, "replacement": POSTED_RULE}])

    provider = ScriptedProvider([
        _tool("direct", "web_fetch", url=OPERATOR_URL),
        _tool("write", "write_file", path=name, content=original),
        AssistantTurn(text=f"{reply}\n\n[Open](artifact:{name})"),
        audit,
        repair,
    ])
    async with _cowork(tmp_path, provider) as (engine, workspace):
        events = await _run(engine, "Can I go to the East Branch on Thursday? Save an HTML note.")
        assert len(provider.requests) == 5, _view(events)
        saved = _saved_replacement(engine, workspace, events, name)
        assert f"<p>{POSTED_RULE}</p>" in saved
        assert missed not in saved and POSTED_RULE in _view(events)
        assert fetched_urls == [OPERATOR_URL]


@pytest.mark.asyncio
async def test_cowork_marks_saved_advice_pending_without_current_successful_reads(tmp_path, fetched_urls):
    name = "visit.md"
    unconfirmed = "The West Branch has free admission on Friday."
    fallback = "Call the West Branch box office before booking for Friday. They can confirm whether you need a ticket."

    def audit(messages, tools):
        packet = _review_packet(messages, tools)
        assert packet["public_reads"] == []
        assert all(url not in json.dumps(packet) for url in (OPERATOR_URL, FAILED_URL, SEARCH_URL))
        return _review_reply([
            {"id": block["id"], "status": "pending", "replacement": fallback}
            for block in packet["draft"] if block["required"]
        ])

    provider = ScriptedProvider([
        _tool("old-read", "web_fetch", url=OPERATOR_URL),
        AssistantTurn(text="I retrieved the operator page."),
        _tool("current-search", "web_search", query="Friday admission at the West Branch"),
        _tool("failed-read", "web_fetch", url=FAILED_URL),
        _tool("markdown", "write_file", path=name, content=f"# Museum visit\n\n{unconfirmed}\n"),
        AssistantTurn(text=f"{unconfirmed}\n\n[Open](artifact:{name})"),
        audit,
    ])
    async with _cowork(tmp_path, provider) as (engine, workspace):
        await _run(engine, "Retrieve the East Branch operator page.")
        assert any(message.get("_decision_source", {}).get("url") == OPERATOR_URL for message in engine.messages)
        events = await _run(engine, "Can I get in for free on Friday at the West Branch? Save a short note.")
        assert len(provider.requests) == 7, _view(events)
        assert fetched_urls == [OPERATOR_URL, FAILED_URL]
        saved = _saved_replacement(engine, workspace, events, name)
        assert saved.startswith(f"# Museum visit\n\n{fallback}")
        assert fallback in saved and unconfirmed not in saved
        visible = _view(events)
        assert fallback in visible and unconfirmed not in visible
        assert "checks" not in visible and "Internal comparison details." not in visible


@pytest.mark.asyncio
async def test_cowork_office_task_keeps_its_normal_model_requests(tmp_path):
    name = "handoff.docx"
    paragraph = "Bring the printed inventory sheets."
    provider = ScriptedProvider([
        _tool("word", "office_document", action="create_docx", path=name, title="Inventory handoff",
              spec={"sections": [{"paragraphs": [paragraph]}]}),
        AssistantTurn(text=f"I saved the memo. [Open](artifact:{name})"),
    ])
    async with _cowork(tmp_path, provider) as (engine, workspace):
        events = await _run(engine, "Create a one-paragraph Word memo with the printed inventory instruction.")
        assert len(provider.requests) == 2
        assert paragraph in [item.text for item in Document(workspace / name).paragraphs]
        assert f"artifact:{name}" in _view(events)


@pytest.mark.asyncio
async def test_cowork_does_not_replay_a_pending_decision_write_after_reopening(tmp_path):
    name = "visit.md"
    original = "Working draft.\n"
    history = [
        {"role": "user", "content": "Prepare the memo.", "_artifact_turn_id": "saved-turn"},
        {"role": "assistant", "_decision_review_dispatch": True, "tool_calls": [{
            "id": "stale-revision", "type": "function", "function": {
                "name": "replace_in_file",
                "arguments": json.dumps({"path": name, "old": original, "new": "Reviewed.\n"}),
            },
        }]},
    ]
    provider = ScriptedProvider([AssistantTurn(text="I kept the saved draft.")])
    async with _cowork(tmp_path, provider, history=history) as (engine, workspace):
        path = workspace / name
        path.write_text(original, encoding="utf-8")
        events = [event async for event in engine.resume()]
        assert events[-1].type == EventType.TURN_END
        matching = [event for event in events if event.data.get("tool_call_id") == "stale-revision"]
        assert not any(event.type == EventType.TOOL_STARTED for event in matching)
        finished, = [event for event in matching if event.type == EventType.TOOL_FINISHED]
        assert finished.data["status"] == "error"
        assert "did not finish generating this tool call" in finished.data["reason"]
        assert path.read_bytes() == original.encode()
        assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_empty_default_workspace_listing_does_not_reprompt_for_public_sources(tmp_path, fetched_urls):
    provider = ScriptedProvider([
        _tool("search", "web_search", query="Find museum references"),
        _tool("folder", "list_files"),
        _tool("official", "web_fetch", url=OPERATOR_URL),
        AssistantTurn(text="I opened the operator page."),
    ])
    async with _cowork(tmp_path, provider) as (engine, _):
        await _run(engine, "Find reference pages for the museum.")
        assert fetched_urls == [OPERATOR_URL]
        assert any(message.get("_empty_workspace_listing") is True for message in engine.messages)
        assert not engine.session_has_private_data_read
        assert not any("_empty_workspace_listing" in message for request in provider.requests
                       for message in request[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("path,with_file", [(".", True), ("notes", False)])
async def test_listing_names_or_a_specific_private_directory_remains_private(tmp_path, path, with_file):
    provider = ScriptedProvider([
        _tool("folder", "list_files", path=path),
        AssistantTurn(text="The listing is ready."),
    ])
    async with _cowork(tmp_path, provider) as (engine, workspace):
        if with_file:
            (workspace / "inventory.txt").write_text("fixture")
        else:
            (workspace / "notes").mkdir()
        await _run(engine, "Check the local folder.")
        assert engine.turn_private_data_reads
        assert engine._messages_have_private_data_read()
        assert not any("_empty_workspace_listing" in message for message in engine.messages)


@pytest.mark.asyncio
async def test_super_assistant_runs_decision_review_without_reply_artifact_history(tmp_path, monkeypatch, fetched_urls):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from coworker import account_wall
    from coworker.assistant_access import request_lease
    from coworker.server import create_app

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(account_wall, "status", lambda: {"enabled": True, "signed_in": True, "user_id": "account-a"})
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    draft_html = "<p>Visit the East Branch on Thursday.</p>"
    review_json = json.dumps({"checks": [
        {"id": "R1", "status": "verified", "source_id": "S1", "quote": POSTED_RULE,
         "replacement": "The East Branch is closed on Thursday."},
        {"id": "F1-1", "status": "verified", "source_id": "S1", "quote": POSTED_RULE,
         "replacement": "The East Branch is closed on Thursday."},
    ]})
    provider = ScriptedProvider([
        _tool("official", "web_fetch", url=OPERATOR_URL),
        _tool("save", "write_file", path="visit.html", content=draft_html, overwrite=True),
        AssistantTurn(text="Visit the East Branch on Thursday."),
        AssistantTurn(text=review_json),
    ])
    manager = SessionManager(
        workspace=workspace, data_dir=tmp_path / "state", provider=provider,
        model="local:fixture", mode=Mode.AUTO,
    )
    try:
        client = TestClient(create_app(manager))
        snap = client.get("/v1/super-assistant").json()
        context = snap["context"]
        if not snap["identity"]:
            assert client.post("/v1/super-assistant", json={"name": "KDNA", "context": context}).status_code == 200
        created = client.post("/v1/super-assistant/sessions", json={"context": context})
        assert created.status_code == 200, created.text
        session_id = created.json()["session_id"]
        lease_token = request_lease.set(manager.assistant_access.authenticate(context))
        try:
            engine = manager.get_engine(session_id, agent="cowork")
            session_ws = Path(engine.permissions.workspace_root)
            assert engine.work_artifact_review is True
            assert engine.reply_artifact_history is False
            events = await _run(engine, "Should I visit the East Branch on Thursday?")
            assert events[-1].type == EventType.TURN_END
            assert fetched_urls == [OPERATOR_URL]
            saved = (session_ws / "visit.html").read_text(encoding="utf-8")
            assert "closed on Thursday" in saved
            assert "Visit the East Branch" not in saved
            assert not any("_artifact_reply" in msg for msg in engine.messages)
        finally:
            request_lease.reset(lease_token)
    finally:
        await manager.aclose()
