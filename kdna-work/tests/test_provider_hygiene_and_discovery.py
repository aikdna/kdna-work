"""Tests for centralized multi-provider call hygiene, dynamic model discovery,
keyless Ollama phantom-default removal, and provider error sanitization."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace as NS
from typing import Any

from fastapi.testclient import TestClient
import pytest

from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    OpenAIProvider,
    ProviderClient,
    ProviderRouter,
    StreamChunk,
    call_with_temperature_retry,
    descriptor_configured,
    discover_provider_models,
    get_descriptor,
    invalidate_discovery_cache,
    is_reasoning_model,
    parse_json_response,
    prepare_provider_call,
    safe_provider_error_text,
    sanitize_provider_error,
    strip_think_blocks,
    unwrap_json_fence,
)
from coworker.providers.gemini_provider import convert_messages as gemini_convert_messages
from coworker.server import SessionManager, create_app


# ── Hygiene Rule 1: Never combine tools + response_format: json_schema ──────


def test_prepare_drops_json_schema_when_tools_are_present():
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]
    settings = {
        "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": {}}},
        "temperature": 0.2,
    }
    prepared = prepare_provider_call(
        model="gpt-5.5",
        messages=[{"role": "user", "content": "hi"}],
        tools=tools,
        settings=settings,
    )
    assert "response_format" not in prepared.settings
    assert prepared.settings["temperature"] == 0.2
    assert "dropped_json_schema_with_tools" in prepared.adjustments
    # Caller dict is never mutated.
    assert "response_format" in settings


# ── Hygiene Rule 2: Reasoning models never receive tool_choice="required" ───


@pytest.mark.parametrize(
    "model",
    [
        "deepseek:deepseek-reasoner",
        "deepseek-reasoner",
        "o1",
        "o1-preview",
        "o3-mini",
        "o4-mini",
        "qwen:qwq-32b",
        "qwen:qwen3-235b-a22b-thinking",
        "together:deepseek-ai/DeepSeek-R1",
    ],
)
def test_reasoning_models_downgrade_required_tool_choice(model: str):
    assert is_reasoning_model(model) is True
    tools = [{"type": "function", "function": {"name": "search", "parameters": {}}}]
    prepared = prepare_provider_call(
        model=model,
        messages=[{"role": "user", "content": "solve"}],
        tools=tools,
        settings={"tool_choice": "required"},
    )
    assert prepared.settings["tool_choice"] == "auto"
    assert "downgraded_required_tool_choice_for_reasoning_model" in prepared.adjustments


def test_non_reasoning_model_keeps_tool_choice_required():
    assert is_reasoning_model("gpt-5.5") is False
    tools = [{"type": "function", "function": {"name": "search", "parameters": {}}}]
    prepared = prepare_provider_call(
        model="gpt-5.5",
        messages=[{"role": "user", "content": "solve"}],
        tools=tools,
        settings={"tool_choice": "required"},
    )
    assert prepared.settings["tool_choice"] == "required"


def test_deepseek_reasoner_and_kimi_echo_reasoning_content_verbatim():
    class FakeClient:
        def __init__(self, base_url: str, response_reasoning: str):
            self.base_url = base_url
            self.calls: list[dict[str, Any]] = []
            self._reasoning = response_reasoning
            self.chat = NS(completions=self)

        def create(self, **kwargs):
            self.calls.append(deepcopy(kwargs))
            msg = NS(
                content="final",
                reasoning_content=self._reasoning,
                tool_calls=[
                    NS(
                        id="tc-1",
                        index=0,
                        function=NS(name="read_file", arguments='{"path": "a.txt"}'),
                    )
                ],
            )
            return NS(choices=[NS(message=msg, finish_reason="tool_calls")])

    # DeepSeek deepseek-reasoner on official endpoint
    ds_client = FakeClient("https://api.deepseek.com", "step 1: inspect")
    ds_provider = OpenAIProvider(client=ds_client, base_url="https://api.deepseek.com")
    turn1 = ds_provider.complete(
        model="deepseek-reasoner",
        messages=[{"role": "user", "content": "read a.txt"}],
        tools=[{"type": "function", "function": {"name": "read_file"}}],
    )
    assert turn1.extras["_deepseek"] == {
        "model": "deepseek-reasoner",
        "reasoning_content": "step 1: inspect",
    }
    ds_provider.complete(
        model="deepseek-reasoner",
        messages=[
            {"role": "user", "content": "read a.txt"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "tc-1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}
                ],
                **turn1.extras,
            },
            {"role": "tool", "tool_call_id": "tc-1", "content": "hello"},
        ],
        tools=[{"type": "function", "function": {"name": "read_file"}}],
    )
    assert ds_client.calls[1]["messages"][1]["reasoning_content"] == "step 1: inspect"

    # Kimi on official Moonshot endpoint
    kimi_client = FakeClient("https://api.moonshot.ai/v1", "kimi chain of thought")
    kimi_provider = OpenAIProvider(client=kimi_client, base_url="https://api.moonshot.ai/v1")
    kturn1 = kimi_provider.complete(
        model="kimi-k2.6",
        messages=[{"role": "user", "content": "read a.txt"}],
        tools=[{"type": "function", "function": {"name": "read_file"}}],
    )
    assert kturn1.extras["_kimi"] == {
        "model": "kimi-k2.6",
        "reasoning_content": "kimi chain of thought",
    }
    kimi_provider.complete(
        model="kimi-k2.6",
        messages=[
            {"role": "user", "content": "read a.txt"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "tc-1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}
                ],
                **kturn1.extras,
            },
            {"role": "tool", "tool_call_id": "tc-1", "content": "hello"},
        ],
        tools=[{"type": "function", "function": {"name": "read_file"}}],
    )
    assert kimi_client.calls[1]["messages"][1]["reasoning_content"] == "kimi chain of thought"


def test_gemini_thought_signature_echoed_verbatim_across_tool_turns():
    _, contents = gemini_convert_messages(
        [
            {"role": "user", "content": "check"},
            {
                "role": "assistant",
                "content": "checking",
                "thought_signature": "sig-text-123",
                "thought_signatures": ["sig-call-456"],
                "tool_calls": [
                    {"id": "c1", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'},
        ]
    )
    model_parts = contents[1]["parts"]
    assert model_parts[0]["thought_signature"] == "sig-text-123"
    assert model_parts[1]["thought_signature"] == "sig-call-456"


# ── Hygiene Rule 3: json_object keyword & <think>/fence stripping ───────────


def test_json_object_injects_literal_json_keyword_without_mutating_input():
    msgs = [{"role": "user", "content": "Summarize the budget."}]
    before = deepcopy(msgs)
    prepared = prepare_provider_call(
        model="gpt-5.5",
        messages=msgs,
        settings={"response_format": {"type": "json_object"}},
    )
    assert msgs == before
    assert prepared.messages[0]["role"] == "system"
    assert "json" in prepared.messages[0]["content"].lower()
    assert "injected_json_keyword_for_json_object" in prepared.adjustments

    # Already containing "json" leaves messages unchanged.
    already = [{"role": "user", "content": "Return a JSON object with keys a, b."}]
    prepared2 = prepare_provider_call(
        model="gpt-5.5",
        messages=already,
        settings={"response_format": {"type": "json_object"}},
    )
    assert prepared2.messages == already
    assert "injected_json_keyword_for_json_object" not in prepared2.adjustments


def test_strip_think_blocks_and_unwrap_json_fence():
    raw = (
        "<think>\nLet me analyze carefully.\n1 + 1 = 2\n</think>\n\n"
        "Here is the output:\n```json\n{\"status\": \"ok\", \"items\": [1, 2]}\n```\n"
    )
    assert "<think>" not in strip_think_blocks(raw)
    assert unwrap_json_fence(raw) == '{"status": "ok", "items": [1, 2]}'
    assert parse_json_response(raw) == {"status": "ok", "items": [1, 2]}


# ── Hygiene Rule 4: HTTP 400/422 temperature rejection retry ────────────────


def test_router_complete_and_stream_retry_400_422_without_temperature(monkeypatch):
    class TempRejectError(RuntimeError):
        def __init__(self, status_code: int, message: str):
            super().__init__(message)
            self.status_code = status_code

    class StubClient(ProviderClient):
        def __init__(self):
            self.complete_calls: list[dict[str, Any]] = []
            self.stream_calls: list[dict[str, Any]] = []

        def capabilities(self, model: str) -> ModelCapabilities:
            return ModelCapabilities(tools=True, streaming=True)

        def complete(self, *, model, messages, tools=None, **settings):
            self.complete_calls.append({"model": model, "tools": tools, **settings})
            if "temperature" in settings:
                raise TempRejectError(400, "Unsupported value: 'temperature' does not support 0.3")
            return AssistantTurn(text="ok", finish_reason="stop")

        def stream(self, *, model, messages, tools=None, **settings):
            self.stream_calls.append({"model": model, "tools": tools, **settings})
            if "temperature" in settings:
                raise TempRejectError(422, "Unprocessable: temperature is not supported for reasoning models")
            yield StreamChunk(text_delta="stream-ok")
            yield StreamChunk(turn=AssistantTurn(text="stream-ok", finish_reason="stop"))

    stub = StubClient()
    router = ProviderRouter()
    monkeypatch.setattr(router, "_client_for", lambda model: stub)

    turn = router.complete(
        model="deepseek:deepseek-reasoner",
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "read_file"}}],
        tool_choice="required",
        response_format={"type": "json_schema", "json_schema": {"name": "x", "schema": {}}},
        temperature=0.3,
    )
    assert turn.text == "ok"
    assert len(stub.complete_calls) == 2
    assert "temperature" in stub.complete_calls[0]
    assert "temperature" not in stub.complete_calls[1]
    assert stub.complete_calls[0]["tool_choice"] == "auto"
    assert "response_format" not in stub.complete_calls[0]

    chunks = list(
        router.stream(
            model="openai:o3-mini",
            messages=[{"role": "user", "content": "hi"}],
            temperature=0.7,
        )
    )
    assert chunks[-1].turn.text == "stream-ok"
    assert len(stub.stream_calls) == 2
    assert "temperature" in stub.stream_calls[0]
    assert "temperature" not in stub.stream_calls[1]


def test_call_with_temperature_retry_does_not_swallow_unrelated_400():
    class BadReq(RuntimeError):
        status_code = 400

    calls = 0

    def fail(_settings):
        nonlocal calls
        calls += 1
        raise BadReq("invalid_request_error: model does not exist")

    with pytest.raises(BadReq):
        call_with_temperature_retry(fail, {"temperature": 0.5})
    assert calls == 1


# ── Error Sanitization (no leaked keys, prefixes, or auth headers) ──────────


def test_sanitize_provider_error_redacts_keys_prefixes_and_auth_headers():
    fake_openai = "sk" + "-proj-abcdefghijklmnop123456"
    fake_anth = "sk" + "-ant-api03-secretvalue987654"
    fake_google = "AI" + "zaSyDemoSyntheticKey1234567890"
    raw = (
        f"Request failed: Authorization: Bearer {fake_openai}; "
        f"x-api-key: {fake_anth}; "
        f"url=https://generativelanguage.googleapis.com/v1beta/models?key={fake_google}"
    )
    sanitized = sanitize_provider_error(raw, secrets=[fake_openai, fake_anth, fake_google])
    for secret in (fake_openai, fake_anth, fake_google):
        assert secret not in sanitized
    assert ("sk" + "-proj-") not in sanitized
    assert ("sk" + "-ant-") not in sanitized
    assert ("AI" + "za") not in sanitized
    assert "[REDACTED]" in sanitized
    assert safe_provider_error_text(RuntimeError(raw)) == sanitized


# ── Keyless Ollama Phantom-Default Fix ──────────────────────────────────────


def test_keyless_ollama_is_not_configured_without_explicit_selection_or_verification():
    ollama = get_descriptor("ollama")
    assert ollama is not None
    assert descriptor_configured(ollama, {}) is False
    assert descriptor_configured(ollama, {"base_url": ""}) is False
    assert descriptor_configured(ollama, {"disabled": True, "base_url": "http://127.0.0.1:11434"}) is False
    assert descriptor_configured(ollama, {"base_url": "http://127.0.0.1:11434"}) is True
    assert descriptor_configured(ollama, {"verified": True}) is True
    assert descriptor_configured(ollama, {"enabled": True}) is True


# ── Dynamic Model Discovery & /v1/providers/{provider}/models ───────────────


def _resp(status: int, payload: Any):
    return NS(status_code=status, json=lambda: payload)


def test_discover_provider_models_live_cache_refresh_and_fallback(monkeypatch):
    import httpx

    invalidate_discovery_cache()
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_get(url: str, **kwargs):
        calls.append((url, kwargs))
        if "api.deepseek.com" in url:
            return _resp(
                200,
                {
                    "data": [
                        {"id": "deepseek-reasoner"},
                        {"id": "deepseek-v4-flash"},
                        {"id": "deepseek-chat"},
                    ]
                },
            )
        if "api.anthropic.com" in url:
            return _resp(
                200,
                {"data": [{"id": "claude-sonnet-4-6", "display_name": "Claude Sonnet 4.6"}]},
            )
        if "generativelanguage.googleapis.com" in url:
            return _resp(
                200,
                {
                    "models": [
                        {
                            "name": "models/gemini-2.5-pro",
                            "displayName": "Gemini 2.5 Pro",
                            "inputTokenLimit": 1048576,
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/embedding-001",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                    ]
                },
            )
        if url.endswith("/api/tags"):
            return _resp(200, {"models": [{"name": "qwen3:32b"}, {"name": "llama3.3:latest"}]})
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "get", fake_get)
    from coworker.tools import ollama_setup

    monkeypatch.setattr(ollama_setup, "resolve_base", lambda base, timeout=8.0: "http://127.0.0.1:11434")

    synthetic_key = "sk" + "-synthetic-deepseek-key-12345"
    first = discover_provider_models("deepseek", api_key=synthetic_key)
    assert first["ok"] is True
    assert first["source"] == "live"
    ids = [m["id"] for m in first["models"]]
    assert "deepseek-reasoner" in ids and "deepseek-v4-flash" in ids
    reasoner_row = next(m for m in first["models"] if m["id"] == "deepseek-reasoner")
    assert reasoner_row["reasoning"] is True

    # Cached read hits zero network.
    before_count = len(calls)
    second = discover_provider_models("deepseek", api_key=synthetic_key)
    assert second["source"] == "cache"
    assert len(calls) == before_count

    # Explicit refresh=True forces a fresh live fetch.
    refreshed = discover_provider_models("deepseek", api_key=synthetic_key, refresh=True)
    assert refreshed["source"] == "live"
    assert len(calls) == before_count + 1

    # Anthropic, Gemini (strips models/ + filters embed-only), and Ollama /api/tags
    anth = discover_provider_models("anthropic", api_key="sk" + "-ant-synthetic-999999")
    assert anth["source"] == "live" and anth["models"][0]["id"] == "claude-sonnet-4-6"

    gem = discover_provider_models("gemini", api_key="AI" + "zaSySyntheticTestKey000001")
    assert gem["source"] == "live"
    assert [m["id"] for m in gem["models"]] == ["gemini-2.5-pro"]
    assert gem["models"][0]["context_window"] == 1048576

    oll = discover_provider_models("ollama", base_url="http://127.0.0.1:11434")
    assert oll["source"] == "live"
    assert {m["id"] for m in oll["models"]} == {"qwen3:32b", "llama3.3:latest"}

    # Offline failure falls back to matrix.py cleanly with sanitized error (no secret leak).
    offline_key = "sk" + "-offline-secret-token-99999"

    def fail_with_secret(url: str, **kwargs):
        raise RuntimeError(f"Connection failed using Authorization: Bearer {offline_key}")

    monkeypatch.setattr(httpx, "get", fail_with_secret)
    fallback = discover_provider_models("openai", api_key=offline_key, refresh=True)
    assert fallback["ok"] is True
    assert fallback["source"] == "fallback"
    assert len(fallback["models"]) > 0
    assert offline_key not in fallback.get("error", "")
    assert ("sk" + "-offline") not in fallback.get("error", "")


def test_http_endpoint_get_provider_models_and_refresh(tmp_path, monkeypatch):
    import httpx

    invalidate_discovery_cache()
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: False)

    manager = SessionManager(data_dir=tmp_path / "state")
    client = TestClient(create_app(manager))

    # Unconfigured provider -> instant curated fallback (zero network).
    unconf = client.get("/v1/providers/deepseek/models")
    assert unconf.status_code == 200
    body = unconf.json()
    assert body["ok"] is True
    assert body["provider"] == "deepseek"
    assert body["source"] == "fallback"
    assert any(m["id"] == "deepseek-v4-flash" for m in body["models"])

    # Configure DeepSeek key and serve live /models; verify cache + ?refresh=1.
    live_hits = 0

    def fake_get(url: str, **kwargs):
        nonlocal live_hits
        live_hits += 1
        return _resp(
            200,
            {"data": [{"id": "deepseek-v4-pro"}, {"id": "deepseek-reasoner"}]},
        )

    monkeypatch.setattr(httpx, "get", fake_get)
    synthetic_key = "sk" + "-deepseek-route-test-12345"
    save = client.post(
        "/v1/providers",
        json={"name": "deepseek", "fields": {"api_key": synthetic_key}},
    )
    assert save.status_code == 200 and save.json()["ok"] is True

    r1 = client.get("/v1/providers/deepseek/models").json()
    assert r1["ok"] is True and r1["source"] == "live" and live_hits == 1
    assert any(m["id"] == "deepseek-reasoner" and m["reasoning"] is True for m in r1["models"])

    r2 = client.get("/v1/providers/deepseek/models").json()
    assert r2["source"] == "cache" and live_hits == 1

    r3 = client.get("/v1/providers/deepseek/models?refresh=1").json()
    assert r3["source"] == "live" and live_hits == 2

    # Unknown provider returns clean ok=False envelope.
    bad = client.get("/v1/providers/does-not-exist/models").json()
    assert bad["ok"] is False and bad["models"] == []
