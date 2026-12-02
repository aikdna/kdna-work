"""Compaction-only DeepSeek defaults at the SDK boundary; all responses synthetic."""

import asyncio
from contextlib import closing
from copy import deepcopy
import json
import threading
from types import SimpleNamespace as NS

import httpx
from openai import OpenAI
import pytest

from coworker import compaction, usage
from coworker.audit import AuditStore
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import OpenAIProvider, ProviderRouter
from coworker.tools import ToolRegistry


OFFICIAL = "https://api.deepseek.com"
MODEL = "deepseek-flash"
ROUTED = "deepseek:" + MODEL
SID = "summary-thinking-fixture"
TOOLS = [{"type": "function", "function": {"name": "read_file"}}]
MESSAGES = [{"role": "user", "content": "Summarize the confirmed work."}]
COMPLETE = "Standing: preserve draft. Completed: outline saved. Unresolved: phone view. Earlier: two layouts compared."


def _response(reason="stop", *, text=COMPLETE, output=40):
    return NS(model=MODEL, choices=[NS(finish_reason=reason, message=NS(content=text, tool_calls=[]))],
              usage=NS(prompt_tokens=105, completion_tokens=output,
                       prompt_tokens_details=NS(cached_tokens=5)))


class Client:
    """Injected SDK client records only the synthetic request and attribution."""

    def __init__(self, *responses, base_url=OFFICIAL):
        self.base_url = base_url
        self.responses = list(responses)
        self.calls = []
        self.arguments = []
        self.scopes = []
        self.threads = []
        self.after_call = None
        self.chat = NS(completions=self)

    def create(self, **kwargs):
        self.arguments.append(kwargs)
        self.calls.append(deepcopy(kwargs))
        self.scopes.append(usage.current_scope())
        self.threads.append(threading.get_ident())
        assert self.responses, "unexpected additional SDK call"
        response = self.responses.pop(0)
        if self.after_call:
            self.after_call()
        if kwargs.get("stream"):
            choice = response.choices[0]
            return iter([NS(model=MODEL, usage=response.usage, choices=[NS(
                delta=choice.message, finish_reason=choice.finish_reason)])])
        return response


def _stack(tmp_path, *responses, endpoint=OFFICIAL, provider_name="deepseek"):
    client = Client(*(responses or (_response(),)), base_url=endpoint)
    # The injected client's actual destination wins over this configured URL.
    provider = OpenAIProvider(client=client, base_url=OFFICIAL)
    ledger = usage.UsageLedger(tmp_path / "usage.sqlite3", limits=usage.UsageLimits(), price_table={})
    router = ProviderRouter(default_provider=provider_name, usage_ledger=ledger)
    router._clients[provider_name] = provider
    return client, provider, router, ledger


def _complete(router, *, model=ROUTED, purpose=usage.PURPOSE_COMPACTION, tools=None, **settings):
    with usage.scope(session_id=SID, purpose=purpose):
        return router.complete(model=model, messages=MESSAGES, tools=tools, **settings)


@pytest.mark.parametrize("endpoint", [OFFICIAL, OFFICIAL + "/v1/"])
@pytest.mark.parametrize("model", [MODEL, "deepseek-v4-flash", "deepseek-v4-pro"])
def test_official_summary_adds_non_thinking_at_actual_sdk_call(tmp_path, endpoint, model):
    client, _, router, ledger = _stack(tmp_path, endpoint=endpoint)
    body = {"metadata": {"fixture": "preserved"}}
    settings = {"max_tokens": 3000, "temperature": 0.2, "extra_body": body}
    before = deepcopy(settings)
    turn = _complete(router, model="deepseek:" + model, **settings)
    assert client.calls == [{"model": model, "messages": MESSAGES, "max_tokens": 3000,
                             "temperature": 0.2,
                             "extra_body": {**body, "thinking": {"type": "disabled"}}}]
    assert settings == before
    assert client.arguments[0]["extra_body"] is not body
    assert turn.finish_reason == "stop" and turn.text == COMPLETE
    rows = ledger.rows(session_id=SID, purpose=usage.PURPOSE_COMPACTION)
    assert len(rows) == 1 and rows[0]["model"] == "deepseek:" + model
    assert rows[0]["usage_known"] == 1 and rows[0]["outcome"] == "ok"
    assert rows[0]["cost_usd"] is None


@pytest.mark.parametrize("endpoint,model,provider_name", [
    ("https://api.openai.com/v1", MODEL, "openai"),
    ("https://openrouter.ai/api/v1", MODEL, "deepseek"),
    ("https://api.z.ai/api/paas/v4", MODEL, "zai"),
    ("http://127.0.0.1:11434/v1", MODEL, "deepseek"),
    ("https://api.deepseek.com.evil.test", MODEL, "deepseek"),
    ("https://api.deepseek.com@evil.test", MODEL, "deepseek"),
    ("http://api.deepseek.com", MODEL, "deepseek"),
    (OFFICIAL + "/proxy", MODEL, "deepseek"),
    (OFFICIAL + "/v1/chat/completions", MODEL, "deepseek"),
    (OFFICIAL + "?route=other", MODEL, "deepseek"),
    (OFFICIAL, "deepseek-chat", "deepseek"),
    (OFFICIAL, "deepseek-reasoner", "deepseek"),
    (OFFICIAL, "gpt-5.5", "deepseek"),
    (OFFICIAL, "deepseek-flash-preview", "deepseek"),
])
def test_foreign_provider_endpoint_path_or_model_is_unchanged(tmp_path, endpoint, model, provider_name):
    client, _, router, _ = _stack(tmp_path, endpoint=endpoint, provider_name=provider_name)
    _complete(router, model=provider_name + ":" + model, max_tokens=3000)
    assert client.calls == [{"model": model, "messages": MESSAGES, "max_tokens": 3000}]


@pytest.mark.parametrize("purpose", ["", usage.PURPOSE_MAIN, usage.PURPOSE_TITLE,
    usage.PURPOSE_RETRY, usage.PURPOSE_RESUME, usage.PURPOSE_SUBAGENT,
    usage.PURPOSE_REVIEW, usage.PURPOSE_REFLECTION, "image_caption"])
def test_other_call_purposes_keep_the_provider_default(tmp_path, purpose):
    client, _, router, _ = _stack(tmp_path)
    _complete(router, purpose=purpose, max_tokens=3000)
    assert client.calls == [{"model": MODEL, "messages": MESSAGES, "max_tokens": 3000}]


@pytest.mark.parametrize("tools", [[], TOOLS])
def test_explicit_tool_argument_never_gets_the_summary_default(tmp_path, tools):
    client, _, router, _ = _stack(tmp_path)
    _complete(router, tools=tools, max_tokens=3000)
    expected = {"model": MODEL, "messages": MESSAGES, "max_tokens": 3000}
    if tools:
        expected["tools"] = tools
    assert client.calls == [expected]


@pytest.mark.parametrize("settings", [
    {"reasoning_effort": "high"},
    {"reasoning_effort": "none"},
    {"reasoning_effort": None},
    {"extra_body": {"thinking": {"type": "enabled"}, "metadata": {"fixture": 1}}},
    {"extra_body": {"thinking": {"type": "disabled"}}},
    {"extra_body": {"thinking": None}},
    {"extra_body": {"reasoning_effort": "high"}},
    {"extra_body": {"model": "other-model"}},
    {"extra_body": {"tools": TOOLS}},
    {"extra_body": {"stream": False}},
    {"extra_body": "unsupported-body-preserved"},
])
def test_explicit_controls_and_extra_body_overrides_are_preserved(tmp_path, settings):
    client, _, router, _ = _stack(tmp_path)
    before = deepcopy(settings)
    _complete(router, max_tokens=3000, **settings)
    assert client.calls == [{"model": MODEL, "messages": MESSAGES, "max_tokens": 3000, **before}]
    assert settings == before


@pytest.mark.parametrize("settings", [{}, {"reasoning_effort": "high",
    "extra_body": {"thinking": {"type": "enabled"}}}])
def test_stream_path_is_unchanged_even_in_compaction_scope(tmp_path, settings):
    client, _, router, _ = _stack(tmp_path)
    with usage.scope(session_id=SID, purpose=usage.PURPOSE_COMPACTION):
        chunks = list(router.stream(model=ROUTED, messages=MESSAGES, max_tokens=3000, **settings))
    assert chunks[-1].turn.finish_reason == "stop"
    assert client.calls == [{"model": MODEL, "messages": MESSAGES, "max_tokens": 3000,
                             "stream": True, "stream_options": {"include_usage": True}, **settings}]


def test_to_thread_copies_scope_and_same_client_main_call_stays_unchanged(tmp_path):
    client, provider, router, ledger = _stack(tmp_path, _response(), _response())
    parent_thread = threading.get_ident()
    original_scope = usage.current_scope()
    before = dict(provider.__dict__)
    body = {"metadata": {"fixture": "shared"}}

    async def run():
        with usage.scope(session_id=SID, employee="fixture", purpose=usage.PURPOSE_MAIN):
            main_scope = usage.current_scope()
            with usage.scope(purpose=usage.PURPOSE_COMPACTION):
                await asyncio.to_thread(router.complete, model=ROUTED, messages=MESSAGES,
                                        max_tokens=3000, extra_body=body)
            assert usage.current_scope() == main_scope
            await asyncio.to_thread(router.complete, model=ROUTED, messages=MESSAGES,
                                    max_tokens=32000, extra_body=body, reasoning_effort="high")

    asyncio.run(run())
    assert usage.current_scope() == original_scope and provider.__dict__ == before
    assert all(thread != parent_thread for thread in client.threads)
    assert [scope.purpose for scope in client.scopes] == [usage.PURPOSE_COMPACTION, usage.PURPOSE_MAIN]
    assert all(scope.session_id == SID and scope.employee == "fixture" for scope in client.scopes)
    assert client.calls[0].get("extra_body") == {**body, "thinking": {"type": "disabled"}}
    assert client.calls[1] == {"model": MODEL, "messages": MESSAGES, "max_tokens": 32000,
                               "extra_body": body, "reasoning_effort": "high"}
    assert body == {"metadata": {"fixture": "shared"}}
    assert len(ledger.rows(session_id=SID)) == 2


def test_real_sdk_merges_summary_thinking_without_overwriting_extra_body(tmp_path):
    requests = []

    def respond(request):
        requests.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={
            "id": "synthetic", "object": "chat.completion", "created": 1, "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": COMPLETE}}],
            "usage": {"prompt_tokens": 105, "completion_tokens": 40, "total_tokens": 145},
        })

    # MockTransport is local: no real network, credential, provider or model call.
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        with OpenAI(api_key="synthetic-fixture", base_url=OFFICIAL, http_client=transport,
                    max_retries=0) as sdk:
            provider = OpenAIProvider(client=sdk)
            with usage.scope(purpose=usage.PURPOSE_COMPACTION):
                provider.complete(model=MODEL, messages=MESSAGES, max_tokens=3000,
                                  extra_body={"metadata": {"fixture": "keep"}})
    assert requests == [(OFFICIAL + "/chat/completions", {
        "model": MODEL, "messages": MESSAGES, "max_tokens": 3000,
        "metadata": {"fixture": "keep"}, "thinking": {"type": "disabled"},
    })]


def _engine(tmp_path, router):
    messages = [{"role": "system", "content": "Preserve confirmed work and uncertainty."}]
    for index in range(36):
        messages.extend([{"role": "user", "content": f"request {index}"},
                         {"role": "assistant", "content": f"answer {index} " + "x" * 4000}])
    engine = TurnEngine(provider=router, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path), model=ROUTED,
                        messages=messages, model_reasoning_effort="high",
                        model_settings={"extra_body": {"thinking": {"type": "enabled"}}})
    engine.compaction_settings = lambda: {
        "context_window": 200_000, "cap_tokens": 100_000, "threshold_pct": 0.8,
    }
    engine.compaction_state = compaction.CompactionState(
        boundary_index=3, summary_text=COMPLETE, working_state="",
        user_messages=["request 0"], created_at=1.0, model_used=ROUTED,
    )
    engine.audit_context = {"session_id": SID}
    engine.is_attended = lambda: True
    engine.questions = []

    async def cancel_prompt(args, tool_call_id=None):
        engine.questions.append(args)
        return None

    engine.question_asker = cancel_prompt
    return engine


def test_real_engine_retry_uses_same_budgets_and_publishes_only_complete_summary(tmp_path):
    client, _, router, ledger = _stack(tmp_path,
        _response("length", text="Incomplete /", output=3000), _response(output=70))
    engine = _engine(tmp_path, router)
    prior = engine.compaction_state
    before_state, before_messages = deepcopy(prior.as_dict()), deepcopy(engine.messages)
    before_settings = deepcopy(engine.model_settings)
    observed = []
    engine.compaction_observer = lambda state: observed.append(state.as_dict())
    with closing(AuditStore(tmp_path / "audit.sqlite3")) as audit:
        engine.audit_sink = audit.append
        notice = asyncio.run(engine._compact_now())
        facts = list(reversed([row["args"]["summary_attempt"] for row in audit.list(session_id=SID)
                               if row["stage"] == "compaction_summary"]))
    assert [call["max_tokens"] for call in client.calls] == [3000, 6000]
    assert all(call.get("extra_body") == {"thinking": {"type": "disabled"}} for call in client.calls)
    assert all("tools" not in call and "reasoning_effort" not in call for call in client.calls)
    assert all(scope.purpose == usage.PURPOSE_COMPACTION for scope in client.scopes)
    assert all(thread != threading.get_ident() for thread in client.threads)
    assert all(COMPLETE in json.dumps(call["messages"]) for call in client.calls)
    assert "summarized" in notice and len(observed) == 1 and engine.questions == []
    assert engine.compaction_state.summary_text == COMPLETE
    assert engine.compaction_state.summary_finish_reason == "stop" and not engine.compaction_state.trimmed
    assert prior.as_dict() == before_state and engine.messages == before_messages
    assert engine.model_settings == before_settings and engine.model_reasoning_effort == "high"
    assert [fact["finish_reason"] for fact in facts] == ["length", "stop"]
    assert facts[1]["outbound_estimate"] + facts[1]["generation_reserve"] <= facts[1]["context_limit"]
    rows = ledger.rows(session_id=SID, purpose=usage.PURPOSE_COMPACTION)
    assert len(rows) == 2 and [row["output_tokens"] for row in rows] == [3000, 70]
    assert all(row["usage_known"] == 1 and row["outcome"] == "ok" for row in rows)


def test_length_still_rejects_without_replacing_state_or_adding_attempts(tmp_path):
    client, _, router, ledger = _stack(tmp_path,
        _response("length", text="Incomplete /", output=3000),
        _response("length", text="Still incomplete /", output=6000))
    engine = _engine(tmp_path, router)
    prior, before = engine.compaction_state, deepcopy(engine.messages)
    checkpoint = deepcopy(prior.as_dict())
    assert asyncio.run(engine._compact_now()) is None
    assert [call["max_tokens"] for call in client.calls] == [3000, 6000]
    assert all(call.get("extra_body") == {"thinking": {"type": "disabled"}} for call in client.calls)
    assert engine.compaction_state is prior and prior.as_dict() == checkpoint
    assert engine.messages == before and len(engine.questions) == 1
    assert len(ledger.rows(session_id=SID, purpose=usage.PURPOSE_COMPACTION)) == 2


def test_stop_after_first_summary_still_prevents_second_sdk_call(tmp_path):
    client, _, router, ledger = _stack(tmp_path,
        _response("length", text="Incomplete /", output=3000), _response())
    engine = _engine(tmp_path, router)
    prior, before = engine.compaction_state, deepcopy(engine.messages)
    client.after_call = engine.request_interrupt
    assert asyncio.run(engine._compact_now()) is None
    assert len(client.calls) == 1
    assert client.calls[0].get("extra_body") == {"thinking": {"type": "disabled"}}
    assert engine.compaction_state is prior and engine.messages == before and engine.questions == []
    assert len(ledger.rows(session_id=SID, purpose=usage.PURPOSE_COMPACTION)) == 1
