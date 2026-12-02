"""Tests for image/text attachments.

Layered: (1) the pure content builder, (2) the pass-through assumption — an image attachment
reaches the provider's `messages` byte-for-byte unmodified (a spy provider, no network),
(3) persistence of list-content messages, and (4) an OPT-IN live vision call that proves the
model actually reads the image (`COWORKER_LIVE_VISION=1`, key read from the SecretStore).
"""

from __future__ import annotations

import base64
import os
import struct
import zlib

import pytest

from coworker.attachments import build_user_content, build_user_message, content_to_text


# -- a tiny solid-color PNG (stdlib) so tests need no fixtures -------------------
def _solid_png(r: int, g: int, b: int, size: int = 32) -> bytes:
    raw = bytearray()
    row = bytes((r, g, b)) * size
    for _ in range(size):
        raw.append(0)
        raw.extend(row)

    def chunk(typ: bytes, data: bytes) -> bytes:
        c = typ + data
        return (
            struct.pack(">I", len(data))
            + c
            + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(
            b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
        )  # 8-bit RGB
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def _data_url(r: int, g: int, b: int) -> str:
    return "data:image/png;base64," + base64.b64encode(_solid_png(r, g, b)).decode()


# -- (1) builder ----------------------------------------------------------------
def test_no_attachments_returns_plain_string():
    assert build_user_content("hello", []) == "hello"
    assert build_user_content("hello", None) == "hello"


def test_image_attachment_becomes_image_url_part():
    url = _data_url(220, 30, 30)
    content = build_user_content("what is this?", [{"kind": "image", "data_url": url}])
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "what is this?"}
    assert content[1] == {"type": "image_url", "image_url": {"url": url}}


def test_text_attachment_is_inlined():
    content = build_user_content(
        "", [{"kind": "text", "name": "notes.md", "text": "# Title\nbody"}]
    )
    assert isinstance(content, list)
    assert (
        content[0]["type"] == "text"
        and "notes.md" in content[0]["text"]
        and "# Title" in content[0]["text"]
    )


def test_gui_attachment_projection_fixture_matches_actual_builder():
    """One producer fixture guards the frontend's exact, display-only envelope parser."""
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "surfaces/gui/src/fixtures/attachment-message.json"
    for case in json.loads(path.read_text()):
        content, display = build_user_message(**case["input"])
        assert case["message"] == {"role": "user", "content": content, "_display": display}
        assert case["expectedAttachments"] == case["input"]["attachments"][1:]


@pytest.mark.parametrize("stream", [False, True])
def test_two_text_attachments_reopen_and_reach_actual_sdk_serialization(tmp_path, stream):
    """No network/model: inspect real SDK JSON after engine and cold store round-trip."""
    import json
    import httpx
    from openai import OpenAI
    from coworker.conversations import ConversationStore
    from coworker.engine import TurnEngine
    from coworker.permissions import PermissionEngine
    from coworker.providers import OpenAIProvider
    from coworker.sessions import SessionRecord
    from coworker.tools import ToolRegistry

    bodies = ["  CEDAR\r\n17 + 25 = 42\n", "\t用户约束：人数未定。\n末尾保留  "]
    content, display = build_user_message("按材料回答，不要搜盘", [
        {"kind": "text", "name": "empty.txt", "text": ""},
        {"kind": "text", "name": "附件一.txt", "text": bodies[0]},
        {"kind": "text", "name": "folder/second.txt", "text": bodies[1]},
    ])
    assert [ref['part_index'] for ref in display['attachments']] == [1, 2]
    assert len(content) == 3
    for part, body in zip(content[1:], bodies):
        assert "Read this provided content directly" in part['text']
        assert "not evidence of a file at that path" in part['text']
        assert part['text'].split('[Begin attached text]\n', 1)[1] == body + '\n[End attached text]'
    messages = [{'role': 'user', 'content': content, '_display': display},
                {'role': 'assistant', 'content': '收到'},
                {'role': 'user', 'content': '请继续根据两份材料回答'}]
    store = ConversationStore(tmp_path / 'conversations')
    store.save(SessionRecord(session_id='text-reopen', workspace=str(tmp_path), model='synthetic',
                             mode='interactive', messages=messages))
    reopened = store.load('text-reopen').messages
    assert reopened == messages
    requests = []
    def transport(request):
        requests.append(json.loads(request.content))
        if stream:
            chunk = {'id': 'test', 'object': 'chat.completion.chunk', 'created': 0,
                     'model': 'synthetic', 'choices': [{'index': 0, 'delta': {'content': 'ok'},
                                                      'finish_reason': 'stop'}]}
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                  text='data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={'id': 'test', 'object': 'chat.completion', 'created': 0,
            'model': 'synthetic', 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'ok'},
                                              'finish_reason': 'stop'}]})
    client = OpenAI(api_key='synthetic-not-a-credential', base_url='http://attachment.invalid/v1',
                    http_client=httpx.Client(transport=httpx.MockTransport(transport)))
    try:
        provider = OpenAIProvider(client=client)
        engine = TurnEngine(provider=provider, registry=ToolRegistry(),
                            permissions=PermissionEngine(workspace_root=tmp_path),
                            model='synthetic', messages=reopened)
        outbound = engine._outbound_messages()
        if stream:
            list(provider.stream(model='synthetic', messages=outbound))
        else:
            provider.complete(model='synthetic', messages=outbound)
        assert requests[0]['messages'][0]['content'] == content
        assert '_display' not in requests[0]['messages'][0]
        assert reopened == messages
    finally:
        client.close()


def test_invalid_and_oversized_attachments_are_skipped():
    bad = [
        {"kind": "image", "data_url": "https://example.com/x.png"},  # not a data: URL
        {
            "kind": "image",
            "data_url": "data:image/png;base64," + "A" * 12_000_001,
        },  # too big
        {"kind": "text", "text": ""},  # empty
    ]
    # only the leading text survives → falls back to the plain string
    assert build_user_content("hi", bad) == "hi"


def test_content_to_text_flattens_parts():
    url = _data_url(0, 0, 0)
    parts = build_user_content("look at this", [{"kind": "image", "data_url": url}])
    assert content_to_text(parts) == "look at this [image]"
    assert content_to_text("plain") == "plain"


@pytest.mark.parametrize("prompt", ["Read both", "", "Unicode 📎 材料"])
def test_display_references_preserve_names_without_copying_payloads(prompt):
    attachments = [
        {"kind": "text", "name": "notes📎.txt", "mime": "text/plain", "text": "PRIVATE-BODY"},
        {"kind": "image", "name": "diagram.png", "data_url": _data_url(1, 2, 3)},
        {"kind": "pdf", "name": "source.pdf", "mime": "application/pdf", "data_url": "data:application/pdf;base64,JVBERi0="},
    ]
    content, display = build_user_message(prompt, attachments)
    assert content == build_user_content(prompt, attachments)
    assert display == {
        "kind": "user_attachments", "text": prompt,
        "attachments": [
            {"part_index": i + bool(prompt), **{k: v for k, v in a.items() if k in {"kind", "name", "mime"}}}
            for i, a in enumerate(attachments)
        ],
    }
    import json
    encoded = json.dumps(display)
    assert "PRIVATE-BODY" not in encoded and "base64" not in encoded


def test_display_references_follow_accepted_parts_only():
    content, display = build_user_message("hi", [
        {"kind": "text", "name": "empty", "text": ""},
        {"kind": "image", "name": "remote", "data_url": "https://example.test/x.png"},
        {"kind": "text", "text": "accepted"},
    ])
    assert len(content) == 2
    assert display["attachments"] == [{"part_index": 1, "kind": "text", "name": "attachment"}]
    assert build_user_message("hi", [{"kind": "text", "text": ""}]) == ("hi", None)
    assert build_user_message("hi") == ("hi", None)


@pytest.mark.parametrize("skill", [None, "greet"])
@pytest.mark.parametrize("prompt", ["Read these", ""])
def test_attachment_display_survives_ws_store_and_fresh_manager(tmp_path, skill, prompt):
    from copy import deepcopy
    from fastapi.testclient import TestClient
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.server import SessionManager, create_app

    class Capture(ProviderClient):
        def __init__(self):
            self.requests = []

        def complete(self, *, model, messages, **kwargs):
            self.requests.append(deepcopy(messages))
            return AssistantTurn(text="done", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities(vision=True, pdf=True)

    attachments = [
        {"kind": "text", "name": "brief.txt", "text": "source material"},
        {"kind": "image", "name": "drawing.png", "data_url": _data_url(1, 2, 3)},
        {"kind": "pdf", "name": "details.pdf", "data_url": "data:application/pdf;base64,JVBERi0="},
    ]
    provider = Capture()
    state = tmp_path / "sessions"
    manager = SessionManager(workspace=tmp_path, data_dir=state, provider=provider)
    with TestClient(create_app(manager)) as client:
        if skill:
            client.post("/v1/skills", json={"name": skill, "description": "hello", "instructions": "Say hello"})
        with client.websocket_connect("/ws/session/attachment-reopen?agent=chat") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": prompt, "attachments": attachments,
                          **({"skill": skill} if skill else {})})
            events = []
            for _ in range(30):
                event = ws.receive_json()
                events.append(event)
                assert event["type"] not in {"error", "input_rejected"}
                if event["type"] == "turn_done":
                    break
            else:
                pytest.fail("turn did not finish")
        history = client.get("/v1/sessions/attachment-reopen/messages").json()["messages"]
    user = next(m for m in history if m["role"] == "user")
    start = next(e["data"] for e in events if e["type"] == "turn_start")
    shown = f"/{skill}" + (f" {prompt}" if prompt else "") if skill else prompt
    assert user["_display"]["text"] == shown
    assert start["display"] == user["_display"]
    assert start["input"] == user["content"]
    outbound = next(m for m in provider.requests[0] if m["role"] == "user")
    assert "_display" not in outbound
    assert all(not key.startswith("_") for key in outbound)
    for attachment in attachments:
        expected = attachment.get("text") or attachment["data_url"]
        assert expected in str(outbound["content"])
    if skill:
        assert 'load_skill("greet")' in str(outbound["content"])
    fresh_provider = Capture()
    fresh = SessionManager(workspace=tmp_path, data_dir=state, provider=fresh_provider)
    with TestClient(create_app(fresh)) as client:
        reopened = client.get("/v1/sessions/attachment-reopen/messages").json()["messages"]
    assert reopened == history
    assert fresh_provider.requests == []


# -- (2) the assumption: image reaches the provider unmodified ------------------
async def test_image_reaches_provider_unmodified():
    from coworker.agents.chat import chat_agent
    from coworker.agent import build_engine
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.engine import split_cache_prefix

    class Spy(ProviderClient):
        def __init__(self):
            self.captured = None

        def complete(self, *, model, messages, tools=None, **settings):
            self.captured = [dict(m) for m in messages]
            return AssistantTurn(text="ok", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities(vision=True)

    spy = Spy()
    engine = build_engine(agent=chat_agent(), model="gpt-4o", provider=spy)
    engine.context_provider = lambda: "Attachment pass-through context"
    url = _data_url(220, 30, 30)
    content = build_user_content(
        "describe the image", [{"kind": "image", "data_url": url}]
    )

    async for _ in engine.run(content):
        pass

    stable, tail = split_cache_prefix(spy.captured or [])
    assert len(tail) == 1 and "Attachment pass-through context" in tail[0]["content"]
    user_msgs = [m for m in stable if m.get("role") == "user"]
    assert len(user_msgs) == 1, "one canonical user message must reach the provider"
    parts = user_msgs[-1]["content"]
    assert isinstance(parts, list)
    assert parts == content
    images = [p for p in parts if p.get("type") == "image_url"]
    assert images and images[0]["image_url"]["url"] == url  # byte-for-byte intact


# -- (3) persistence of list-content messages ----------------------------------
def test_list_content_message_persists_and_titles(tmp_path):
    from coworker.conversations import ConversationStore, title_from
    from coworker.sessions import SessionRecord

    url = _data_url(0, 128, 0)
    msgs = [
        {
            "role": "user",
            "content": build_user_content(
                "review this diagram", [{"kind": "image", "data_url": url}]
            ),
        }
    ]
    store = ConversationStore(tmp_path)
    rec = SessionRecord(
        session_id="s1",
        workspace=str(tmp_path),
        model="gpt-4o",
        mode="interactive",
        messages=msgs,
        agent="chat",
    )
    store.save(rec)
    loaded = store.load("s1")
    # the image survives the round-trip, and the title comes from the text part
    assert loaded.messages[0]["content"][1]["image_url"]["url"] == url
    assert title_from(msgs) == "review this diagram"


# -- (4) live vision (opt-in) --------------------------------------------------
@pytest.mark.skipif(
    os.environ.get("COWORKER_LIVE_VISION") != "1",
    reason="opt-in: real OpenAI vision call (set COWORKER_LIVE_VISION=1)",
)
def test_live_vision_model_reads_image():
    from coworker.providers import OpenAIProvider
    from coworker.secrets import SecretStore

    provider = OpenAIProvider(default_model="gpt-4o", secrets=SecretStore())
    content = build_user_content(
        "What is the single dominant color of this image? Reply with one word.",
        [{"kind": "image", "data_url": _data_url(220, 30, 30)}],
    )
    turn = provider.complete(
        model="gpt-4o", messages=[{"role": "user", "content": content}]
    )
    assert "red" in (turn.text or "").lower(), f"model said: {turn.text!r}"


def test_pdf_attachment_becomes_file_part():
    url = "data:application/pdf;base64,JVBERi0xLjQ="
    content = build_user_content(
        "summarize this", [{"kind": "pdf", "name": "report.pdf", "data_url": url}]
    )
    assert content == [
        {"type": "text", "text": "summarize this"},
        {"type": "file", "file": {"filename": "report.pdf", "file_data": url}},
    ]


def test_pdf_attachment_invalid_or_oversized_skipped():
    from coworker.attachments import MAX_PDF_CHARS

    bad = [
        {"kind": "pdf", "name": "x.pdf", "data_url": "data:image/png;base64,zz"},
        {"kind": "pdf", "name": "x.pdf"},
        {
            "kind": "pdf",
            "name": "big.pdf",
            "data_url": "data:application/pdf;base64," + "A" * MAX_PDF_CHARS,
        },
    ]
    assert build_user_content("hi", bad) == "hi"


def test_content_to_text_renders_pdf_placeholder():
    parts = [
        {"type": "text", "text": "see attached"},
        {
            "type": "file",
            "file": {
                "filename": "report.pdf",
                "file_data": "data:application/pdf;base64,x",
            },
        },
    ]
    assert content_to_text(parts) == "see attached [pdf]"
    assert content_to_text(parts, image_placeholder="") == "see attached"


@pytest.mark.parametrize("large", [False, True])
async def test_pdf_coverage_reaches_model_and_switching_keeps_persisted_original(tmp_path, large):
    from copy import deepcopy

    from coworker import pdf_support
    from coworker.conversations import ConversationStore
    from coworker.engine import TurnEngine
    from coworker.permissions import PermissionEngine
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.sessions import SessionRecord
    from coworker.tools import ToolRegistry
    from test_pdf_support import _text_pdf_url

    class Capture(ProviderClient):
        def __init__(self):
            self.native = False
            self.seen = []

        def capabilities(self, model):
            return ModelCapabilities(pdf=self.native)

        def complete(self, *, model, messages, tools=None, **settings):
            self.seen.append(deepcopy(messages))
            return AssistantTurn(text="offline fixture", finish_reason="stop")

    pdf_support._cache.clear()
    previous_mode = pdf_support.fallback_mode()
    pdf_support.set_fallback_mode("text")
    try:
        marker = "UNIQUE_LAST_PAGE_MARKER"
        url = _text_pdf_url(["A" * (200001 if large else 12), marker])
        assert pdf_support.inspect(url)["pages"] == 2
        content = build_user_content("Check every page", [
            {"kind": "pdf", "name": "coverage.pdf", "data_url": url}])
        original = deepcopy(content)
        capture = Capture()
        engine = TurnEngine(provider=capture, registry=ToolRegistry(),
                            permissions=PermissionEngine(workspace_root=tmp_path),
                            model="offline-pdf")
        notes = []
        for index, native in enumerate((False, True, False)):
            capture.native = native
            async for _ in engine.run(content if index == 0 else "Check again"):
                pass
            first_user = next(m for m in capture.seen[-1] if m["role"] == "user")
            if native:
                assert first_user["content"] == original
            else:
                note = next(p["text"] for p in first_user["content"]
                            if p.get("type") == "text" and "[Attached PDF:" in p["text"])
                header, _, body = note.partition("\n")
                assert len(body) <= pdf_support.MAX_EXTRACT_CHARS
                assert (marker not in body) is large
                assert ("truncated" in header) is large
                assert "text characters provided" in header
                notes.append(note)
        assert notes[0] == notes[1]
        assert content == original
        assert next(m for m in engine.messages if m["role"] == "user")["content"] == original
        store = ConversationStore(tmp_path / "conversations")
        record = SessionRecord(session_id="coverage", workspace=str(tmp_path),
                               model="offline-pdf", mode="interactive", messages=engine.messages)
        store.save(record)
        loaded = store.load("coverage")
        assert loaded.messages == engine.messages
        assert next(m for m in loaded.messages if m["role"] == "user")["content"] == original
    finally:
        pdf_support.set_fallback_mode(previous_mode)
        pdf_support._cache.clear()


# -- (5) 候选 1 (WF-16 第二批): a rejection names itself --------------------------
def test_a_rejected_attachment_names_itself_to_the_surface(tmp_path):
    """The funnel that rejects ten shapes of attachment used to refuse with a bare sentence, so the
    surface could only fall back to 这条消息没有被接受 — the person never learned which part was wrong.
    `code` is the half that lets the surface say the specific, actionable sentence it already has."""
    from fastapi.testclient import TestClient
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.server import SessionManager, create_app

    class Idle(ProviderClient):
        def complete(self, *, model, messages, **kwargs):  # pragma: no cover - the message is refused
            return AssistantTurn(text="done", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities(vision=True, pdf=True)

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / "sessions", provider=Idle())
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect("/ws/session/attachment-code?agent=chat") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({
                "type": "user_message",
                "text": "看这个附件",
                "attachments": [{"kind": "zip", "name": "x.zip", "text": "hi"}],
            })
            frame = ws.receive_json()
    assert frame["type"] == "input_rejected", frame
    assert frame["data"]["code"] == "client_attachments_invalid", frame
    assert frame["data"]["error"], frame  # the sentence stays for readers that only take text
