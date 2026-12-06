"""DeepSeek's private wire reasoning survives tool turns and persisted sessions."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace as NS

from coworker.tools import schema as ai
import pytest

from coworker.conversations import ConversationStore
from coworker.engine import TurnEngine, _assistant_message
from coworker.permissions import PermissionEngine
from coworker.providers import OpenAIProvider
from coworker.sessions import SessionRecord
from coworker.tools import ToolRegistry


MODEL = "deepseek-v4-flash"
OFFICIAL = "https://api.deepseek.com"
TOOLS = [{"type": "function", "function": {"name": "read_file"}}]
MISSING = object()


def response(reasoning=MISSING, *, text="Done", tool=False, fallback=None):
    message = NS(content=text, reasoning=fallback, tool_calls=[])
    if reasoning is not MISSING:
        message.reasoning_content = reasoning
    if tool:
        message.tool_calls = [NS(
            id="read-1", index=0,
            function=NS(name="read_file", arguments='{"path": "input.txt"}'),
        )]
    return NS(choices=[NS(
        message=message, finish_reason="tool_calls" if tool else "stop",
    )])


class Client:
    def __init__(self, *responses, base_url=OFFICIAL):
        self.base_url = base_url
        self.responses = list(responses)
        self.calls = []
        self.chat = NS(completions=self)

    def create(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        item = self.responses.pop(0)
        if kwargs.get("stream"):
            choice = item.choices[0]
            return iter([NS(choices=[NS(delta=choice.message, finish_reason=choice.finish_reason)])])
        return item


def call(provider, *, stream, messages=None, model=MODEL):
    kwargs = {"model": model, "messages": messages or [], "tools": TOOLS}
    if stream:
        return list(provider.stream(**kwargs))[-1].turn
    return provider.complete(**kwargs)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("reasoning", [" exact\nreasoning ", "", MISSING, None, 7])
def test_only_real_wire_reasoning_is_saved_and_replayed(stream, reasoning):
    client = Client(response(reasoning, tool=True, fallback="display fallback"), response())
    provider = OpenAIProvider(client=client, base_url=OFFICIAL)
    turn = call(provider, stream=stream)
    expected = isinstance(reasoning, str)
    if expected:
        assert turn.extras["_deepseek"] == {"model": MODEL, "reasoning_content": reasoning}
    else:
        assert "_deepseek" not in turn.extras
    canonical = _assistant_message(turn)
    canonical.pop("ts")
    canonical.pop("reasoning", None)  # The engine strips display-only fields.
    before = deepcopy(canonical)
    call(provider, stream=stream, messages=[canonical, {
        "role": "tool", "tool_call_id": "read-1", "content": "material",
    }])
    wire = client.calls[1]["messages"][0]
    assert ("reasoning_content" in wire) is expected
    if expected:
        assert wire["reasoning_content"] == reasoning
    assert not any(key.startswith("_") for key in wire)
    assert canonical == before


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("endpoint,model", [
    ("https://api.openai.com/v1", MODEL),
    ("https://openrouter.ai/api/v1", MODEL),
    ("http://127.0.0.1:11434/v1", MODEL),
    ("https://api.deepseek.com.evil.test", MODEL),
    ("https://api.deepseek.com@evil.test", MODEL),
    ("http://api.deepseek.com", MODEL),
    ("https://api.deepseek.com/proxy", MODEL),
    (OFFICIAL, "deepseek-chat"),
    (OFFICIAL, "gpt-5.5"),
])
def test_foreign_endpoint_or_model_never_saves_or_receives_private_reasoning(stream, endpoint, model):
    client = Client(response("foreign reasoning"), base_url=endpoint)
    # Actual injected client endpoint wins over configuration, even if inconsistent.
    provider = OpenAIProvider(client=client, base_url=OFFICIAL)
    turn = call(provider, stream=stream, model=model, messages=[{
        "role": "assistant", "content": "earlier",
        "_deepseek": {"model": MODEL, "reasoning_content": "private"},
        "_gemini": {"text_sig": "private signature"},
    }])
    assert turn.extras == {}
    assert client.calls[0]["messages"] == [{"role": "assistant", "content": "earlier"}]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("sidecar", [None, "invalid", {}, {"model": MODEL},
    {"model": MODEL, "reasoning_content": None},
    {"model": "deepseek-v4-pro", "reasoning_content": "another model"},
])
def test_missing_malformed_and_different_model_sidecars_are_not_fabricated(stream, sidecar):
    client = Client(response())
    provider = OpenAIProvider(client=client)
    call(provider, stream=stream, messages=[{
        "role": "assistant", "content": "legacy", "_deepseek": sidecar,
    }])
    assert client.calls[0]["messages"] == [{"role": "assistant", "content": "legacy"}]


@pytest.mark.parametrize("endpoint", [OFFICIAL, OFFICIAL + "/", OFFICIAL + "/v1/"])
def test_official_endpoint_forms_and_pro_model(endpoint):
    client = Client(response("pro reasoning"), base_url=endpoint)
    provider = OpenAIProvider(client=client)
    turn = call(provider, stream=False, model="deepseek-v4-pro")
    assert turn.extras["_deepseek"]["model"] == "deepseek-v4-pro"


def test_stream_fragments_preserve_exact_wire_text_separately_from_display_fallback():
    client = Client()

    def create(**kwargs):
        client.calls.append(kwargs)
        return iter([
            NS(choices=[NS(delta=NS(reasoning_content="", reasoning="display only"), finish_reason=None)]),
            NS(choices=[NS(delta=NS(reasoning_content=" first\n"), finish_reason=None)]),
            NS(choices=[NS(delta=NS(reasoning_content="second "), finish_reason=None)]),
            NS(choices=[NS(delta=NS(content="Done"), finish_reason="stop")]),
        ])

    client.chat.completions = NS(create=create)
    turn = call(OpenAIProvider(client=client), stream=True)
    assert turn.extras["_deepseek"]["reasoning_content"] == " first\nsecond "
    assert turn.reasoning == "display only first\nsecond "


@pytest.mark.parametrize("model", [MODEL, "deepseek-flash"])
def test_real_engine_tool_then_final_then_persisted_next_user_turn(tmp_path, model):
    (tmp_path / "input.txt").write_text("actual input", encoding="utf-8")
    first_client = Client(response(" read plan ", text="", tool=True), response(" final reasoning "))

    def engine(client, messages=None):
        registry = ToolRegistry()
        registry.register_all(ai.toolkits.files(root=str(tmp_path), allow_write=False))
        result = TurnEngine(
            provider=OpenAIProvider(client=client), registry=registry,
            permissions=PermissionEngine(workspace_root=tmp_path), model=model,
            messages=messages, max_iterations=4,
        )
        result.compaction_settings = lambda: {"enabled": False}
        return result

    def run(instance, prompt):
        async def collect():
            return [event async for event in instance.run(prompt)]
        return asyncio.run(collect())

    first = engine(first_client)
    events = run(first, "Read input.txt")
    assert events[-1].data["status"] == "completed"
    wire = first_client.calls[1]["messages"]
    assert next(m for m in wire if m["role"] == "assistant")["reasoning_content"] == " read plan "
    assert any(m["role"] == "tool" and "actual input" in m["content"] for m in wire)

    record = SessionRecord("deepseek-roundtrip", str(tmp_path), model, "interactive", first.messages)
    store = ConversationStore(tmp_path / "state")
    store.save(record)
    restored = ConversationStore(tmp_path / "state").load(record.session_id)
    assert restored.messages == first.messages
    before = deepcopy(restored.messages)
    next_client = Client(response("new reasoning"))
    second = engine(next_client, messages=restored.messages)
    assert run(second, "Summarize the previous result")[-1].data["status"] == "completed"
    assistant_wire = [m for m in next_client.calls[0]["messages"] if m["role"] == "assistant"]
    assert [m["reasoning_content"] for m in assistant_wire] == [" read plan ", " final reasoning "]
    assert all("reasoning" not in m and "_deepseek" not in m for m in assistant_wire)
    assert second.messages[:len(before)] == before


@pytest.mark.parametrize("stream", [False, True])
def test_current_official_flash_saves_and_replays_exact_model_only(stream):
    model = "deepseek-flash"
    client = Client(response(" current flash wire ", tool=True), response(" final wire "))
    provider = OpenAIProvider(client=client)
    first = call(provider, stream=stream, model=model)
    assert first.extras["_deepseek"] == {"model": model, "reasoning_content": " current flash wire "}
    messages = [_assistant_message(first),
                {"role": "tool", "tool_call_id": "read-1", "content": "evidence"},
                {"role": "assistant", "content": "old alias answer",
                 "_deepseek": {"model": MODEL, "reasoning_content": "not this model"}},
                {"role": "assistant", "content": "display only", "reasoning": "not provenance"}]
    call(provider, stream=stream, model=model, messages=messages)
    wire = client.calls[-1]["messages"]
    assert wire[0]["reasoning_content"] == " current flash wire "
    assert "reasoning_content" not in wire[2] and "reasoning_content" not in wire[3]


def test_current_flash_at_foreign_endpoint_keeps_private_reasoning_private():
    model = "deepseek-flash"
    client = Client(response("wire"), base_url="https://gateway.example/v1")
    provider = OpenAIProvider(client=client, base_url=OFFICIAL)
    turn = call(provider, stream=False, model=model, messages=[{
        "role": "assistant", "content": "old answer",
        "_deepseek": {"model": model, "reasoning_content": "private"}}])
    assert turn.extras == {}
    assert client.calls[0]["messages"] == [{"role": "assistant", "content": "old answer"}]
