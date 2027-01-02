"""B1c — OllamaProvider (native /api/chat) tests.

Covers the B1-verified runtime path:
  - small-tier models ALWAYS get the measured profile: think:false,
    temperature 0.2, num_predict floored at 300 (caller max_tokens can raise it);
  - off-list models get NO forced profile (the measurement doesn't cover them);
  - messages are stripped of sidecars/reasoning; residual <think> blocks are cut;
  - native tool_calls round-trip into canonical ToolCall objects;
  - streaming yields text deltas + one final turn.

A fake Ollama server records every request body so the assertions check what
actually went over the wire.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from coworker import compaction
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers.ollama_provider import OllamaProvider
from coworker.providers.router import ProviderRouter
from coworker.tools import ToolRegistry

REQUESTS: list[dict[str, Any]] = []


class _FakeOllama(BaseHTTPRequestHandler):
    reply_text = "选事实。依据：评审标准规定事实准确性优先于表达流畅性。"
    tool_calls: list[dict] = []
    stream = False

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        REQUESTS.append({"path": self.path, "body": body})
        if self.path != "/api/chat":
            payload = json.dumps({"error": "not found"}).encode()
            self.send_response(404)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            words = self.reply_text.split("。")
            for w in words:
                ev = {"message": {"role": "assistant", "content": w + "。"}, "done": False}
                self.wfile.write((json.dumps(ev) + "\n").encode())
            final = {
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "prompt_eval_count": 111,
                "eval_count": 22,
            }
            self.wfile.write((json.dumps(final) + "\n").encode())
            return
        msg: dict[str, Any] = {"role": "assistant", "content": self.reply_text}
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
            msg["content"] = ""
        payload = json.dumps(
            {"message": msg, "done": True, "prompt_eval_count": 111, "eval_count": 22}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture()
def fake_server():
    REQUESTS.clear()
    _FakeOllama.reply_text = "选事实。依据：评审标准规定事实准确性优先于表达流畅性。"
    _FakeOllama.tool_calls = []
    server = HTTPServer(("127.0.0.1", 0), _FakeOllama)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _msgs():
    return [
        {"role": "system", "content": "## Active KDNA judgment asset …"},
        {"role": "user", "content": "事实和流畅冲突选哪个？"},
    ]


def test_small_tier_gets_the_measured_profile(fake_server):
    p = OllamaProvider(base_url=fake_server)
    turn = p.complete(model="qwen3.5:4b", messages=_msgs())
    assert turn.text and "事实" in turn.text
    body = REQUESTS[-1]["body"]
    assert body["think"] is False
    assert body["options"]["temperature"] == 0.2
    assert body["options"]["num_predict"] == 300
    assert body["stream"] is False


def test_small_tier_num_predict_floor_respects_larger_request(fake_server):
    p = OllamaProvider(base_url=fake_server)
    p.complete(model="ollama:qwen3.5:4b", messages=_msgs(), max_tokens=800)
    body = REQUESTS[-1]["body"]
    assert body["options"]["num_predict"] == 800  # raised above the floor


def test_small_tier_num_predict_floor_rejects_smaller_request(fake_server):
    p = OllamaProvider(base_url=fake_server)
    p.complete(model="llama3.2:3b", messages=_msgs(), max_tokens=50)
    body = REQUESTS[-1]["body"]
    assert body["options"]["num_predict"] == 300  # floored at the profile


def test_off_list_model_gets_no_forced_profile(fake_server):
    p = OllamaProvider(base_url=fake_server)
    p.complete(model="qwen3-coder:30b", messages=_msgs())
    body = REQUESTS[-1]["body"]
    assert "think" not in body
    assert "options" not in body or "temperature" not in body.get("options", {})


def test_sidecars_and_reasoning_stripped(fake_server):
    p = OllamaProvider(base_url=fake_server)
    msgs = [
        {"role": "assistant", "content": None, "reasoning": "thoughts…", "_gemini": {"sig": 1},
         "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    p.complete(model="qwen3.5:4b", messages=msgs)
    wire = REQUESTS[-1]["body"]["messages"]
    assert wire[0]["content"] == ""  # None -> "" for tool-call-only turns
    assert "reasoning" not in wire[0] and "_gemini" not in wire[0]


def test_tool_call_history_arguments_converted_to_object(fake_server):
    """The engine stores assistant tool_calls with string arguments (OpenAI wire form).
    Ollama's native /api/chat requires an object; verify we convert before sending."""
    p = OllamaProvider(base_url=fake_server)
    msgs = [
        {
            "role": "assistant",
            "content": "I'll list files.",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "list_files",
                        "arguments": '{"path": "/tmp", "recursive": true}',
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "[]"},
    ]
    p.complete(model="qwen3.5:4b", messages=msgs)
    wire = REQUESTS[-1]["body"]["messages"]
    assert wire[0]["tool_calls"][0]["function"]["arguments"] == {
        "path": "/tmp",
        "recursive": True,
    }
    assert isinstance(msgs[0]["tool_calls"][0]["function"]["arguments"], str)


def test_residual_think_block_stripped(fake_server):
    _FakeOllama.reply_text = "<think>internal…</think>选事实。"
    p = OllamaProvider(base_url=fake_server)
    turn = p.complete(model="qwen3.5:4b", messages=_msgs())
    assert "<think>" not in turn.text
    assert turn.text.startswith("选事实")


def test_native_tool_calls_round_trip(fake_server):
    _FakeOllama.tool_calls = [
        {"function": {"name": "read_file", "arguments": {"path": "/a.md"}}}
    ]
    p = OllamaProvider(base_url=fake_server)
    turn = p.complete(model="qwen3.5:4b", messages=_msgs(), tools=[
        {"type": "function", "function": {"name": "read_file", "parameters": {}}},
    ])
    assert len(turn.tool_calls) == 1
    tc = turn.tool_calls[0]
    assert tc.name == "read_file" and tc.arguments == {"path": "/a.md"} and tc.id
    # tools go over the wire in the OpenAI function shape Ollama accepts
    assert REQUESTS[-1]["body"]["tools"][0]["function"]["name"] == "read_file"


def test_stream_yields_deltas_then_final_turn(fake_server):
    p = OllamaProvider(base_url=fake_server)
    chunks = list(p.stream(model="qwen3.5:4b", messages=_msgs()))
    deltas = [c.text_delta for c in chunks if c.text_delta]
    assert len(deltas) >= 2
    final = chunks[-1].turn
    assert final is not None and "事实" in final.text
    assert final.usage and final.usage.output == 22
    assert REQUESTS[-1]["body"]["stream"] is True


def test_base_url_v1_suffix_normalized(fake_server):
    p = OllamaProvider(base_url=fake_server + "/v1")
    turn = p.complete(model="qwen3.5:4b", messages=_msgs())
    assert turn.text  # reached the native root, not <root>/v1/api/chat


def test_provider_effective_base_resolves_localhost_shadowing(monkeypatch):
    """::1 hidden-danger reproduction: on a machine where `localhost` resolves to ::1
    first and the IPv4-only Ollama never answers there, a stored `localhost` base_url
    must still reach the server via the 127.0.0.1 fallback. httpx does NOT happy-eyeball
    (measured 2026-08-04: requests never reached ollama's GIN log), so the provider's
    resolve_base fallback is the ONLY thing saving it."""

    class _Resp:
        status_code = 200

    def fake_get(url, **kw):
        if "localhost" in url:
            raise TimeoutError("::1 shadowed — httpx cannot reach IPv4-only server")
        return _Resp()

    import httpx

    monkeypatch.setattr(httpx, "get", fake_get)
    p = OllamaProvider(base_url="http://localhost:11434")
    # The provider resolves through resolve_base: localhost fails (::1) → 127.0.0.1
    assert p._effective_base() == "http://127.0.0.1:11434"


def test_work_budgets_ollama_prompt_tools_and_follow_up_on_the_native_wire(fake_server, tmp_path):
    router = ProviderRouter(default_provider="ollama")
    router._clients["ollama"] = OllamaProvider(base_url=fake_server)
    engine = TurnEngine(
        provider=router, registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="ollama:qwen3:0.6b",
        messages=[
            {"role": "system", "content": "保留本次判断。" * 530},
            {"role": "user", "content": [{"type": "text", "text": "Keep this exact source: " + "附件原话。" * 185}]},
        ],
    )
    tool = {"type": "function", "function": {
        "name": "read_notes", "description": "证据范围。" * 30,
        "parameters": {"type": "object", "properties": {}},
    }}
    engine._outbound_tools = lambda: [tool]
    observed = []
    engine.audit_sink = observed.append

    async def send_with_follow_up():
        assert [chunk async for chunk in engine._astream()]
        engine.messages.extend([
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "notes", "function": {"name": "read_notes", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "notes", "content": "One exact tool result."},
        ])
        assert [chunk async for chunk in engine._astream()]

    asyncio.run(send_with_follow_up())
    requests = [row["body"] for row in REQUESTS if row["path"] == "/api/chat"]
    assert len(requests) == 2
    for payload in requests:
        assert payload["model"] == "qwen3:0.6b"
        assert payload["truncate"] is False and payload["shift"] is False
        assert payload["options"]["num_predict"] >= 1024
        assert payload["options"]["num_ctx"] <= 12_288
        assert (compaction.estimate_tokens(payload["messages"]) +
                compaction.estimate_tokens(payload["tools"]) +
                payload["options"]["num_predict"] <= payload["options"]["num_ctx"])
        assert payload["messages"][1]["content"].startswith("Keep this exact source: ")
        assert payload["tools"] == [tool]
    assert requests[1]["messages"][-1]["content"] == "One exact tool result."
    assert requests[1]["messages"][-2]["tool_calls"][0]["function"]["arguments"] == {}
    headers = [row["arguments"]["observation"] for row in observed
               if row.get("stage") == "model_request_structure"
               and row["arguments"]["observation"]["phase"] == "ollama_payload"
               and row["arguments"]["observation"]["section"] == "header"]
    assert [row["controls"]["num_ctx"] for row in headers] == [
        payload["options"]["num_ctx"] for payload in requests
    ]


def test_ollama_context_override_is_a_ceiling_and_title_keeps_its_small_budget(fake_server):
    provider = OllamaProvider(base_url=fake_server)
    provider.complete(model="qwen3:0.6b", messages=_msgs(), max_tokens=64)
    title = REQUESTS[-1]["body"]
    assert title["options"]["num_predict"] == 64
    assert "num_ctx" not in title["options"]
    assert title["truncate"] is False and title["shift"] is False
    near_limit = [{"role": "user", "content": "x" * 2600}]
    assert compaction.estimate_tokens(near_limit) + 200 < 1_000
    with pytest.raises(compaction.SummaryFailure) as template_failure:
        provider.complete(model="qwen3:0.6b", messages=near_limit, num_ctx=1_000, max_tokens=200)
    assert template_failure.value.code == "outbound_context_limit"

    long_messages = [{"role": "user", "content": "正文。" * 1800}]
    with pytest.raises(compaction.SummaryFailure) as failure:
        provider.complete(model="qwen3:0.6b", messages=long_messages, num_ctx=4_096, max_tokens=800)
    assert failure.value.code == "outbound_context_limit"
    assert len(REQUESTS) == 1
    provider.complete(model="qwen3:0.6b", messages=long_messages, num_ctx=9_000, max_tokens=800)
    assert REQUESTS[-1]["body"]["options"] == {"num_ctx": 9_000, "num_predict": 800}


@pytest.mark.parametrize("output_option", ["max_tokens", "max_completion_tokens", "max_output_tokens", "num_predict"])
def test_work_uses_the_target_models_context_override_without_allocating_the_whole_window(
    fake_server, tmp_path, output_option,
):
    router = ProviderRouter(default_provider="ollama")
    router._clients["ollama"] = OllamaProvider(base_url=fake_server)
    max_tokens = 1600 if output_option == "max_tokens" else 0
    settings = {"max_output_tokens": 8000} if max_tokens else {output_option: 1600}
    engine = TurnEngine(
        provider=router, registry=ToolRegistry(), model="ollama:qwen3:0.6b",
        permissions=PermissionEngine(workspace_root=tmp_path),
        model_max_tokens=max_tokens, model_settings=settings,
        messages=[{"role": "user", "content": "这是合成预算探针。" * 65}],
    )
    engine.compaction_settings = lambda: {"context_window_overrides": {
        "ollama:qwen3:0.6b": 2_048,
        "ollama:qwen3:1.7b": 8_192,
    }}

    async def run():
        assert [chunk async for chunk in engine._astream(model_override="ollama:qwen3:1.7b")]

    asyncio.run(run())
    alternate = REQUESTS[-1]["body"]
    assert alternate["model"] == "qwen3:1.7b"
    assert 2_048 < alternate["options"]["num_ctx"] < 8_192
    assert alternate["options"]["num_predict"] == 1600


def test_ollama_merges_consecutive_leading_system_messages(fake_server):
    """P0-4: Ollama /api/chat merges consecutive leading system messages into one so
    template `{{- if .System }}` never drops System Block #2 (.kdna guidance)."""
    provider = OllamaProvider(base_url=fake_server)
    messages = [
        {"role": "system", "content": "BASE"},
        {"role": "system", "content": "WORK"},
        {"role": "user", "content": "hi"},
    ]
    turn = provider.complete(model="qwen3:0.6b", messages=messages)
    assert turn.text is not None
    sent_messages = REQUESTS[-1]["body"]["messages"]
    assert sent_messages == [
        {"role": "system", "content": "BASE\n\nWORK"},
        {"role": "user", "content": "hi"},
    ]
    # Caller's input list is untouched.
    assert len(messages) == 3 and messages[1]["content"] == "WORK"
