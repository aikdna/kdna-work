"""Native Ollama provider — the B1-verified local-model path.

Why native ``/api/chat`` instead of Ollama's OpenAI-compatible ``/v1``:
the B1 sweep proved ``/v1`` unusable for the recommended judgment models —
Qwen-family reasoning models burn the whole output budget on a ``<think>`` block
and return an EMPTY ``content`` there, and ``/v1``'s
``chat_template_kwargs.enable_thinking=false`` did NOT stop it. The native
endpoint honors ``think:false`` (measured: reasoning off, content returned).
That measurement is why the local-run recommendation exists, so the product
runtime ships the exact measured path (TASK-QUEUE B1, 2026-08-04).

Parameter profile: models on the measured small tier (``ollama_setup.
RECOMMENDED_MODELS``) always run with the B1 profile — ``think:false``,
``temperature 0.2``, ``num_predict >= 300``. Other Ollama models retain
their reasoning and temperature defaults. Work budgets longer native requests
before dispatch and asks the server to keep the prepared input intact.
"""

from __future__ import annotations

import json
from typing import Any, Iterator, Optional

from .. import compaction, request_observation
from .base import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    StreamChunk,
    TokenUsage,
    ToolCall,
)
from .matrix import OLLAMA_CONTEXT_BUDGET, OLLAMA_OUTPUT_RESERVE
from ..tools.ollama_setup import (
    DEFAULT_OLLAMA_URL,
    PARAM_PROFILE,
    is_small_tier,
    normalize_base_url,
    resolve_base,
)

# Leave short requests on the server's configured window. Longer requests
# grow in fixed steps so adjacent tool calls can reuse the same runner.
_CONTEXT_STEP = 2_048
OLLAMA_TEMPLATE_RESERVE = 256


def ollama_output_limit(model: str, settings: dict[str, Any]) -> Optional[int]:
    """Resolve the bounded native generation limit consistently before dispatch."""
    floor = PARAM_PROFILE["num_predict"] if is_small_tier(model) else 0
    for key in ("max_tokens", "num_predict", "max_completion_tokens", "max_output_tokens"):
        raw = settings.get(key)
        if isinstance(raw, bool):
            continue
        try:
            limit = int(raw)
        except (TypeError, ValueError, OverflowError):
            continue
        if limit > 0:
            return max(floor, limit)
    return floor or None


def _strip_sidecars(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop provider-private underscore sidecars and the display-only `reasoning`
    field — neither belongs on the wire (parity with OpenAIProvider). Also converts
    OpenAI content-part lists (text + image_url) to Ollama's native shape: a string
    `content` plus a base64 `images` array.

    Ollama's native ``/api/chat`` expects ``tool_calls[].function.arguments`` to be an
    object, while the engine stores the OpenAI wire form (a JSON string). Convert any
    string arguments back to objects so history round-trips through the native endpoint.
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        clean = {
            k: v
            for k, v in m.items()
            if not k.startswith("_") and k != "reasoning"
        }
        content = clean.get("content")
        if isinstance(content, list):
            texts: list[str] = []
            images: list[str] = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    texts.append(str(part.get("text", "")))
                elif part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url") or ""
                    if isinstance(url, str) and ";base64," in url:
                        images.append(url.split(";base64,", 1)[1])
            clean["content"] = "\n".join(texts)
            if images:
                clean["images"] = images
        # content may be None on tool-call-only assistant turns; Ollama wants ""
        elif clean.get("role") == "assistant" and clean.get("content") is None:
            clean["content"] = ""
        # Native /api/chat wants function.arguments as an object.
        if clean.get("role") == "assistant" and "tool_calls" in clean:
            calls = []
            for tc in clean["tool_calls"]:
                fn = tc.get("function") or {}
                args = fn.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                    tc = {**tc, "function": {**fn, "arguments": args}}
                calls.append(tc)
            clean["tool_calls"] = calls
        out.append(clean)
    return out


def _strip_think(text: str) -> str:
    """Belt-and-suspenders from the B1 harness: drop any residual <think> block a
    model may emit even with think:false."""
    if "<think>" in text and "</think>" in text:
        text = text.split("</think>", 1)[-1].strip()
    return text


def _usage_from(data: dict[str, Any]) -> Optional[TokenUsage]:
    if not any(k in data for k in ("prompt_eval_count", "eval_count")):
        return None
    return TokenUsage(
        input=int(data.get("prompt_eval_count") or 0),
        output=int(data.get("eval_count") or 0),
    )


def _tool_calls_from(message: dict[str, Any]) -> list[ToolCall]:
    """Ollama native tool_calls → canonical ToolCall (synthesized stable ids —
    Ollama does not send one; the engine only needs round-trip identity)."""
    calls: list[ToolCall] = []
    for i, tc in enumerate(message.get("tool_calls") or []):
        fn = tc.get("function") or {}
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        name = fn.get("name") or ""
        if not name:
            continue
        calls.append(
            ToolCall(id=tc.get("id") or f"call_{i}_{name}", name=name, arguments=args)
        )
    return calls


class OllamaProvider(ProviderClient):
    """Single-shot client for Ollama's NATIVE API (``/api/chat``)."""

    def __init__(self, base_url: str = DEFAULT_OLLAMA_URL, timeout: float = 600.0) -> None:
        self._base = normalize_base_url(base_url)
        self._timeout = timeout
        # Memoized effective URL: `localhost` can resolve to ::1 first while Ollama
        # listens on 127.0.0.1 only — resolve once, lazily, per client.
        self._resolved: Optional[str] = None

    def _effective_base(self) -> str:
        if self._resolved is None:
            self._resolved = resolve_base(self._base, timeout=1.0)
        return self._resolved

    # -- request assembly ------------------------------------------------------
    def _payload(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]],
        stream: bool,
        settings: dict[str, Any],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": _strip_sidecars(messages),
            "stream": stream,
            "truncate": False,
            "shift": False,
        }
        options: dict[str, Any] = {}
        if is_small_tier(model):
            # The measured B1 profile. Explicit caller settings win over the
            # profile defaults; anything the caller didn't set stays pinned.
            payload["think"] = bool(settings.pop("think", PARAM_PROFILE["think"]))
            options["temperature"] = settings.pop(
                "temperature", PARAM_PROFILE["temperature"]
            )
        else:
            # Unmeasured models: pass caller settings through, force nothing.
            if "think" in settings:
                payload["think"] = bool(settings.pop("think"))
            if "temperature" in settings:
                options["temperature"] = settings.pop("temperature")
        configured_output = ollama_output_limit(model, settings)
        if configured_output is not None:
            options["num_predict"] = configured_output
        work_window = settings.pop("context_window", None)
        requested_window = settings.pop("num_ctx", None)
        work_reserve = settings.pop("context_reserve", 0)
        windows = [value for value in (work_window, requested_window)
                   if type(value) is int and value > 0]
        if type(requested_window) is not int or requested_window <= 0:
            requested_window = None
        estimate = compaction.estimate_tokens(payload["messages"])
        if tools:
            estimate += compaction.estimate_tokens(tools)
        output = configured_output or OLLAMA_OUTPUT_RESERVE
        reserve = max(output, work_reserve) if type(work_reserve) is int else output
        needed = estimate + reserve + OLLAMA_TEMPLATE_RESERVE
        if windows or needed > _CONTEXT_STEP:
            ceiling = min(windows, default=OLLAMA_CONTEXT_BUDGET)
            if needed > ceiling:
                raise compaction.SummaryFailure("outbound_context_limit")
            bucket = ((needed + _CONTEXT_STEP - 1) // _CONTEXT_STEP) * _CONTEXT_STEP
            options["num_ctx"] = min(ceiling, requested_window or bucket)
            options["num_predict"] = output
        if options:
            payload["options"] = options
        if tools:
            # Ollama's native API accepts the OpenAI function-tool shape as-is.
            payload["tools"] = tools
        request_observation.observe_ollama_payload(payload, input_estimate=estimate, reserve=reserve)
        return payload

    def _client(self):
        import httpx

        # Fresh client per call (B1 harness lesson): a reused keep-alive
        # connection goes stale when Ollama unloads/recycles a model runner and
        # every retry then hits the same dead socket.
        return httpx.Client(
            base_url=self._effective_base(),
            headers={"Authorization": "Bearer ollama"},
            timeout=httpx.Timeout(self._timeout),
        )

    # -- ProviderClient ----------------------------------------------------------
    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        **settings: Any,
    ) -> AssistantTurn:
        payload = self._payload(
            model=model, messages=messages, tools=tools, stream=False, settings=dict(settings)
        )
        with self._client() as client:
            resp = client.post("/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        message = data.get("message") or {}
        text = _strip_think(message.get("content") or "")
        return AssistantTurn(
            text=text or None,
            tool_calls=_tool_calls_from(message),
            finish_reason=data.get("done_reason") or ("stop" if data.get("done") else None),
            raw=data,
            usage=_usage_from(data),
        )

    def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        **settings: Any,
    ) -> Iterator[StreamChunk]:
        payload = self._payload(
            model=model, messages=messages, tools=tools, stream=True, settings=dict(settings)
        )
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        usage: Optional[TokenUsage] = None
        finish_reason = "stop"
        with self._client() as client:
            with client.stream("POST", "/api/chat", json=payload) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if ev.get("error"):
                        raise RuntimeError(ev["error"])
                    msg = ev.get("message") or {}
                    delta = msg.get("content") or ""
                    if delta:
                        delta = _strip_think(delta)
                    if delta:
                        text_parts.append(delta)
                        yield StreamChunk(text_delta=delta)
                    tool_calls.extend(_tool_calls_from(msg))
                    if ev.get("done"):
                        usage = _usage_from(ev)
                        finish_reason = ev.get("done_reason") or "stop"
        turn = AssistantTurn(
            text="".join(text_parts) or None,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
        )
        yield StreamChunk(turn=turn)

    def capabilities(self, model: str) -> ModelCapabilities:
        # Both recommended models do native tool calling under Ollama; vision
        # stays off (no measured vision path in the local judgment tier).
        return ModelCapabilities(tools=True, vision=False, pdf=False, streaming=True)
