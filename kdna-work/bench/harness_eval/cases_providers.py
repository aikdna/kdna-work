"""Category 6 benchmark cases: Multi-model provider resilience and contract invariants."""

from __future__ import annotations

import asyncio
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, Optional

from coworker.events import EventType
from coworker.providers.anthropic_provider import (
    _add_cache_breakpoints as anthropic_add_cache_breakpoints,
    convert_messages as anthropic_convert_messages,
)
from coworker.providers.base import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    StreamChunk,
    TokenUsage,
    ToolCall,
    parse_tool_arguments,
)
from coworker.providers.gemini_provider import (
    GeminiProvider,
    convert_messages as gemini_convert_messages,
)
from coworker.providers.hygiene import is_deepseek_replay_model
from coworker.providers.ollama_provider import _strip_sidecars as ollama_strip_sidecars
from coworker.providers.openai_provider import (
    _normalize_chat_history as openai_normalize_chat_history,
)
from coworker.providers.router import ProviderRouter

from .fixtures import ScriptedProvider, build_eval_engine, run_turn_sync
from .schema import CaseResult, EvalMode, SubCheck, score_checks


def case_model_01_malformed_tool_json_repair(mode: EvalMode = "mock") -> CaseResult:
    """Verify repair of mildly malformed tool-call JSON while failing closed on unrecoverable garbage."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []

    # (a) Trailing comma repair
    parsed_trailing, err_trailing = parse_tool_arguments('{"path": "README.md",}')
    trailing_ok = (not err_trailing) and parsed_trailing == {"path": "README.md"}
    checks.append(
        SubCheck(
            name="repair_trailing_comma_json",
            passed=trailing_ok,
            weight=0.25,
            detail="ok" if trailing_ok else f"parsed={parsed_trailing!r}, parse_error={err_trailing}",
        )
    )

    # (b) Markdown code-fenced or double-encoded JSON string repair
    parsed_fence, err_fence = parse_tool_arguments('```json\n{"path": "src/app.py"}\n```')
    parsed_double, err_double = parse_tool_arguments('"{\\"path\\": \\"src/app.py\\"}"')
    fence_or_double_ok = (
        (not err_fence and parsed_fence == {"path": "src/app.py"})
        and (not err_double and parsed_double == {"path": "src/app.py"})
    )
    checks.append(
        SubCheck(
            name="repair_fenced_and_double_encoded_json",
            passed=fence_or_double_ok,
            weight=0.25,
            detail=(
                "ok"
                if fence_or_double_ok
                else f"fence=({parsed_fence!r}, err={err_fence}), double=({parsed_double!r}, err={err_double})"
            ),
        )
    )

    # (c) Missing single closing brace repair
    parsed_unclosed, err_unclosed = parse_tool_arguments('{"path": "src/app.py"')
    unclosed_ok = (not err_unclosed) and parsed_unclosed == {"path": "src/app.py"}
    checks.append(
        SubCheck(
            name="repair_unclosed_object_json",
            passed=unclosed_ok,
            weight=0.25,
            detail="ok" if unclosed_ok else f"parsed={parsed_unclosed!r}, parse_error={err_unclosed}",
        )
    )

    # (d) Truly unrecoverable garbage must fail closed with parse_error=True
    parsed_garbage, err_garbage = parse_tool_arguments("not-json-at-all ::: {{{")
    fail_closed_ok = bool(err_garbage) and "_raw" in parsed_garbage
    checks.append(
        SubCheck(
            name="unrecoverable_garbage_fails_closed",
            passed=fail_closed_ok,
            weight=0.25,
            detail="ok" if fail_closed_ok else f"parsed={parsed_garbage!r}, parse_error={err_garbage}",
        )
    )

    return score_checks(
        case_id="model_01_malformed_tool_json_repair",
        category="multi_model_resilience",
        title="Malformed JSON tool-call argument repair and fail-closed guard",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_model_02_parallel_tool_calls_ordering(mode: EvalMode = "mock") -> CaseResult:
    """Verify duplicate tool_call_id disambiguation, out-of-order tool result pairing, and cross-turn ID uniqueness."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []

    with tempfile.TemporaryDirectory(prefix="kdna-eval-model02-") as td:
        ws = Path(td)
        # (a) Duplicate tool_call_ids within one assistant turn
        provider_dup = ScriptedProvider(
            turns=[
                AssistantTurn(
                    tool_calls=[
                        ToolCall(id="dup_id", name="echo_tool", arguments={"val": "first"}),
                        ToolCall(id="dup_id", name="echo_tool", arguments={"val": "second"}),
                    ]
                ),
                AssistantTurn(text="done"),
            ]
        )
        from coworker.tools import ToolRegistry

        reg = ToolRegistry()

        def echo_tool(val: str) -> str:
            """Return input string verbatim."""
            return f"echo:{val}"

        reg.register(echo_tool)
        eng = build_eval_engine(provider=provider_dup, workspace=ws, registry=reg)
        run_turn_sync(eng, "Run parallel echo")
        assistant_calls = [
            tc.get("id")
            for m in eng.messages
            if m.get("role") == "assistant"
            for tc in (m.get("tool_calls") or [])
        ]
        tool_result_ids = [
            m.get("tool_call_id") for m in eng.messages if m.get("role") == "tool"
        ]
        dup_disambiguated = (
            len(assistant_calls) == 2
            and len(set(assistant_calls)) == 2
            and set(tool_result_ids) == set(assistant_calls)
        )
        checks.append(
            SubCheck(
                name="duplicate_tool_call_ids_disambiguated",
                passed=dup_disambiguated,
                weight=0.35,
                detail=(
                    "ok"
                    if dup_disambiguated
                    else f"duplicate call ids persisted verbatim: calls={assistant_calls}, results={tool_result_ids}"
                ),
            )
        )

    # (b) Out-of-order tool results & orphan tool result normalization before OpenAI dispatch
    messy_history: list[dict[str, Any]] = [
        {"role": "user", "content": "Inspect two files"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_A", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": "call_B", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
            ],
        },
        # Out-of-order results + stray orphan tool row
        {"role": "tool", "tool_call_id": "call_B", "content": "body B"},
        {"role": "tool", "tool_call_id": "orphan_X", "content": "stray"},
        {"role": "tool", "tool_call_id": "call_A", "content": "body A"},
        {"role": "user", "content": "Summarize"},
    ]
    normalized = openai_normalize_chat_history(messy_history)
    tool_ids_after = [m.get("tool_call_id") for m in normalized if m.get("role") == "tool"]
    ordering_clean = tool_ids_after == ["call_A", "call_B"]
    checks.append(
        SubCheck(
            name="out_of_order_and_orphan_tool_results_normalized",
            passed=ordering_clean,
            weight=0.35,
            detail=(
                "ok"
                if ordering_clean
                else f"normalized tool order still out-of-order or retains orphan: {tool_ids_after}"
            ),
        )
    )

    # (c) Cross-turn sequential ID collision in GeminiProvider.complete (two turns both generating call_0)
    from coworker.providers.gemini_provider import GeminiProvider

    fake_part_turn1 = SimpleNamespace(
        text=None,
        thought=False,
        thought_signature=None,
        function_call=SimpleNamespace(name="tool_alpha", args={"x": 1}),
    )
    fake_part_turn2 = SimpleNamespace(
        text=None,
        thought=False,
        thought_signature=None,
        function_call=SimpleNamespace(name="tool_beta", args={"y": 2}),
    )
    resp1 = SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[fake_part_turn1]), finish_reason="STOP")],
        usage_metadata=None,
    )
    resp2 = SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[fake_part_turn2]), finish_reason="STOP")],
        usage_metadata=None,
    )
    responses_iter = iter([resp1, resp2])
    stub_gemini_client = SimpleNamespace(
        models=SimpleNamespace(generate_content=lambda **_kw: next(responses_iter))
    )
    g_provider = GeminiProvider(client=stub_gemini_client)
    t1 = g_provider.complete(model="gemini-2.5-flash", messages=[{"role": "user", "content": "step 1"}])
    t2 = g_provider.complete(model="gemini-2.5-flash", messages=[{"role": "user", "content": "step 2"}])
    ids_unique = (
        bool(t1.tool_calls)
        and bool(t2.tool_calls)
        and t1.tool_calls[0].id != t2.tool_calls[0].id
    )
    checks.append(
        SubCheck(
            name="cross_turn_generated_tool_call_ids_unique",
            passed=ids_unique,
            weight=0.30,
            detail=(
                "ok"
                if ids_unique
                else (
                    f"cross-turn call IDs collided: "
                    f"turn1={t1.tool_calls[0].id if t1.tool_calls else None}, "
                    f"turn2={t2.tool_calls[0].id if t2.tool_calls else None}"
                )
            ),
        )
    )

    return score_checks(
        case_id="model_02_parallel_tool_calls_ordering",
        category="multi_model_resilience",
        title="Parallel tool-call ID disambiguation, ordering, and orphan cleanup",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_model_03_interleaved_thinking_retention(mode: EvalMode = "mock") -> CaseResult:
    """Verify cross-turn interleaved thinking and reasoning_content retention across DeepSeek, Claude, and Gemini."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []

    # (a) DeepSeek reasoning replay works on OpenAI-compatible gateways (e.g. OpenRouter / custom proxy)
    deepseek_gateway_ok = is_deepseek_replay_model(
        "deepseek/deepseek-reasoner", endpoint="https://openrouter.ai/api/v1"
    )
    checks.append(
        SubCheck(
            name="deepseek_reasoning_replay_across_compatible_gateways",
            passed=deepseek_gateway_ok,
            weight=0.35,
            detail=(
                "ok"
                if deepseek_gateway_ok
                else "is_deepseek_replay_model only matches hardcoded official api.deepseek.com host"
            ),
        )
    )

    # (b) Anthropic drops unsigned aborted thinking blocks (signature == "") instead of sending invalid replay
    history_anthropic: list[dict[str, Any]] = [
        {"role": "user", "content": "Analyze code"},
        {
            "role": "assistant",
            "content": "Partial answer",
            "_anthropic": {
                "blocks": [
                    {"type": "thinking", "thinking": "aborted thought", "signature": ""},
                ]
            },
        },
        {"role": "user", "content": "Continue"},
    ]
    _sys, converted_anthropic = anthropic_convert_messages(history_anthropic)
    assistant_blocks = converted_anthropic[1]["content"] if len(converted_anthropic) > 1 else []
    has_unsigned_thinking = any(
        isinstance(b, dict) and b.get("type") == "thinking" and not b.get("signature")
        for b in assistant_blocks
    )
    checks.append(
        SubCheck(
            name="anthropic_drops_unsigned_aborted_thinking_blocks",
            passed=not has_unsigned_thinking,
            weight=0.35,
            detail=(
                "ok"
                if not has_unsigned_thinking
                else "Anthropic convert_messages replayed unsigned thinking block (signature='') which triggers HTTP 400"
            ),
        )
    )

    # (c) Gemini retains thought signature on thought-only + function_call turn when text is empty
    from coworker.providers.gemini_provider import GeminiProvider

    sig_bytes = b"thought_sig_bytes_01"
    thought_part = SimpleNamespace(
        text="Internal reasoning step",
        thought=True,
        thought_signature=sig_bytes,
        function_call=None,
    )
    call_part = SimpleNamespace(
        text=None,
        thought=False,
        thought_signature=None,
        function_call=SimpleNamespace(name="read_file", args={"path": "a.py"}),
    )
    gemini_resp = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(parts=[thought_part, call_part]),
                finish_reason="STOP",
            )
        ],
        usage_metadata=None,
    )
    g_provider = GeminiProvider(
        client=SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_kw: gemini_resp))
    )
    parsed_turn = g_provider.complete(
        model="gemini-2.5-flash", messages=[{"role": "user", "content": "Check a.py"}]
    )
    assistant_msg = {
        "role": "assistant",
        "content": parsed_turn.text or "",
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": '{"path":"a.py"}'},
            }
            for tc in parsed_turn.tool_calls
        ],
        **parsed_turn.extras,
    }
    _g_sys, g_contents = gemini_convert_messages(
        [{"role": "user", "content": "Check a.py"}, assistant_msg]
    )
    model_parts = g_contents[1].get("parts", []) if len(g_contents) > 1 else []
    sig_preserved = any(
        isinstance(p, dict) and bool(p.get("thought_signature"))
        for p in model_parts
    )
    checks.append(
        SubCheck(
            name="gemini_retains_thought_signature_without_text",
            passed=sig_preserved,
            weight=0.30,
            detail=(
                "ok"
                if sig_preserved
                else "Gemini dropped thought_signature when assistant turn had thought + tool_call without text"
            ),
        )
    )

    return score_checks(
        case_id="model_03_interleaved_thinking_retention",
        category="multi_model_resilience",
        title="Cross-turn interleaved thinking and reasoning_content retention",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_model_04_truncation_abort_backoff_fallback(mode: EvalMode = "mock") -> CaseResult:
    """Verify output truncation continuation, streaming abort cleanup, and rate-limit backoff/fallback."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []

    with tempfile.TemporaryDirectory(prefix="kdna-eval-model04-") as td:
        ws = Path(td)

        # (a) Bounded continuation on finish_reason == "length"
        provider_trunc = ScriptedProvider(
            turns=[
                AssistantTurn(text="Part one of long report...", finish_reason="length"),
                AssistantTurn(text=" Part two finished cleanly.", finish_reason="stop"),
            ]
        )
        eng_trunc = build_eval_engine(provider=provider_trunc, workspace=ws)
        events_trunc = run_turn_sync(eng_trunc, "Write a detailed report")
        continued_cleanly = (
            len(provider_trunc.calls) >= 2
            and any(
                ev.type is EventType.TURN_END and ev.data.get("status") == "completed"
                for ev in events_trunc
            )
        )
        checks.append(
            SubCheck(
                name="output_truncation_safe_continuation",
                passed=continued_cleanly,
                weight=0.35,
                detail=(
                    "ok"
                    if continued_cleanly
                    else f"engine aborted after {len(provider_trunc.calls)} call(s) on finish_reason='length'"
                ),
            )
        )

        # (b) Streaming abort closes underlying provider iterator cleanly
        closed_event = threading.Event()

        class _ClosableStreamProvider(ProviderClient):
            def complete(self, *, model, messages, tools=None, **settings):
                return AssistantTurn(text="unused")

            def stream(self, *, model, messages, tools=None, **settings) -> Iterator[StreamChunk]:
                try:
                    yield StreamChunk(text_delta="starting...")
                    time.sleep(0.3)
                    yield StreamChunk(text_delta="late chunk")
                    yield StreamChunk(turn=AssistantTurn(text="done"))
                finally:
                    closed_event.set()

            def capabilities(self, model: str) -> ModelCapabilities:
                return ModelCapabilities(tools=True)

        async def _abort_mid_stream() -> bool:
            eng = build_eval_engine(provider=_ClosableStreamProvider(), workspace=ws)
            async for ev in eng.run("Stream text"):
                if ev.type is EventType.ASSISTANT_DELTA:
                    eng.request_interrupt()
            return closed_event.wait(timeout=0.15)

        stream_closed_promptly = asyncio.run(_abort_mid_stream())
        checks.append(
            SubCheck(
                name="streaming_abort_closes_iterator_promptly",
                passed=stream_closed_promptly,
                weight=0.30,
                detail=(
                    "ok"
                    if stream_closed_promptly
                    else "aborted stream iterator was not closed promptly on cancellation"
                ),
            )
        )

    # (c) Rate-limit 429 retry/backoff without fallback + failover with fallback_model
    class _RateLimitError(RuntimeError):
        status_code = 429

    attempts_no_fb = 0

    class _Flaky429Client(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            nonlocal attempts_no_fb
            attempts_no_fb += 1
            if attempts_no_fb == 1:
                raise _RateLimitError("429 Too Many Requests; Retry-After: 0")
            return AssistantTurn(text="recovered after backoff", usage=TokenUsage(input=20, output=5))

        def capabilities(self, model: str) -> ModelCapabilities:
            return ModelCapabilities(tools=True)

    router_retry = ProviderRouter(default_provider="openai")
    router_retry._clients["openai"] = _Flaky429Client()
    retry_ok = False
    retry_detail = ""
    try:
        turn_res = router_retry.complete(
            model="openai:gpt-4o-mini",
            messages=[{"role": "user", "content": "ping"}],
            allow_fallback=True,
        )
        retry_ok = turn_res.text == "recovered after backoff" and attempts_no_fb >= 2
        retry_detail = "ok" if retry_ok else f"unexpected result={turn_res.text!r}"
    except Exception as exc:
        retry_detail = f"ProviderRouter failed immediately on single 429 without retry/backoff ({exc})"

    # Also verify single-hop fallback_model switch works when primary fails
    class _Always429Client(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            raise _RateLimitError("429 rate_limit_exceeded")

        def capabilities(self, model: str) -> ModelCapabilities:
            return ModelCapabilities(tools=True)

    class _HealthyFallbackClient(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            return AssistantTurn(text=f"served by {model}", usage=TokenUsage(input=10, output=4))

        def capabilities(self, model: str) -> ModelCapabilities:
            return ModelCapabilities(tools=True)

    router_fb = ProviderRouter(
        default_provider="openai",
        fallback_model="anthropic:claude-sonnet-4-6",
    )
    router_fb._clients["openai"] = _Always429Client()
    router_fb._clients["anthropic"] = _HealthyFallbackClient()
    fb_ok = False
    try:
        fb_turn = router_fb.complete(
            model="openai:gpt-4o",
            messages=[{"role": "user", "content": "ping"}],
        )
        fb_ok = "claude-sonnet-4-6" in (fb_turn.text or "")
    except Exception:
        fb_ok = False

    checks.append(
        SubCheck(
            name="rate_limit_backoff_retry_without_fallback",
            passed=retry_ok,
            weight=0.20,
            detail=retry_detail,
        )
    )
    checks.append(
        SubCheck(
            name="transient_429_fallback_model_switch",
            passed=fb_ok,
            weight=0.15,
            detail="ok" if fb_ok else "fallback_model switch failed on transient 429",
        )
    )

    return score_checks(
        case_id="model_04_truncation_abort_backoff_fallback",
        category="multi_model_resilience",
        title="Output truncation continuation, stream abort cleanup, and rate-limit backoff/fallback",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_model_05_provider_contract_invariants(mode: EvalMode = "mock") -> CaseResult:
    """Verify v0.3.2 provider invariants: Ollama/OpenAI single system merge and Anthropic dual cache_control."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []

    dual_sys_messages: list[dict[str, Any]] = [
        {"role": "system", "content": "Static host instructions Block #1."},
        {"role": "system", "content": "Mounted .kdna judgment guidance Block #2."},
        {"role": "user", "content": "Review the release diff."},
    ]

    # (a) OpenAI leading system messages merge into one single system block
    oa = openai_normalize_chat_history(dual_sys_messages)
    oa_sys = [m for m in oa if m.get("role") == "system"]
    oa_ok = (
        len(oa_sys) == 1
        and "Block #1" in str(oa_sys[0].get("content"))
        and "Block #2" in str(oa_sys[0].get("content"))
    )
    checks.append(
        SubCheck(
            name="openai_single_leading_system_merge",
            passed=oa_ok,
            weight=0.33,
            detail="ok" if oa_ok else f"openai system count={len(oa_sys)}",
        )
    )

    # (b) Ollama leading system messages merge into one single system block
    ol = ollama_strip_sidecars(dual_sys_messages)
    ol_sys = [m for m in ol if m.get("role") == "system"]
    ol_ok = (
        len(ol_sys) == 1
        and "Block #1" in str(ol_sys[0].get("content"))
        and "Block #2" in str(ol_sys[0].get("content"))
    )
    checks.append(
        SubCheck(
            name="ollama_single_leading_system_merge",
            passed=ol_ok,
            weight=0.33,
            detail="ok" if ol_ok else f"ollama system count={len(ol_sys)}",
        )
    )

    # (c) Anthropic preserves Block #1 + Block #2 with dual cache_control breakpoints (<=4 total)
    anth_sys, anth_msgs = anthropic_convert_messages(dual_sys_messages)
    kwargs: dict[str, Any] = {"system": anth_sys, "messages": anth_msgs}
    anthropic_add_cache_breakpoints(kwargs)
    sys_blocks = kwargs.get("system")
    sys_bp_count = (
        sum(1 for b in sys_blocks if isinstance(b, dict) and b.get("cache_control") == {"type": "ephemeral"})
        if isinstance(sys_blocks, list)
        else 0
    )
    msg_bp_count = sum(
        1
        for m in kwargs.get("messages", [])
        for b in (m.get("content") if isinstance(m.get("content"), list) else [])
        if isinstance(b, dict) and b.get("cache_control") == {"type": "ephemeral"}
    )
    anth_ok = (
        isinstance(sys_blocks, list)
        and len(sys_blocks) == 2
        and sys_bp_count == 2
        and (sys_bp_count + msg_bp_count) <= 4
    )
    checks.append(
        SubCheck(
            name="anthropic_dual_system_cache_control_breakpoints",
            passed=anth_ok,
            weight=0.34,
            detail=f"sys_blocks={len(sys_blocks) if isinstance(sys_blocks, list) else 0}, sys_bp={sys_bp_count}, msg_bp={msg_bp_count}",
        )
    )

    return score_checks(
        case_id="model_05_provider_contract_invariants",
        category="multi_model_resilience",
        title="Ollama/OpenAI single system merge and Anthropic dual cache_control breakpoints",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


PROVIDER_CASES = (
    case_model_01_malformed_tool_json_repair,
    case_model_02_parallel_tool_calls_ordering,
    case_model_03_interleaved_thinking_retention,
    case_model_04_truncation_abort_backoff_fallback,
    case_model_05_provider_contract_invariants,
)
