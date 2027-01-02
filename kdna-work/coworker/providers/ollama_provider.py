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
from .matrix import (
    OLLAMA_CONTEXT_BUDGET,
    OLLAMA_OUTPUT_RESERVE,
    context_budget_for,
    ollama_output_reserve_for,
)
from ..tools.ollama_setup import (
    DEFAULT_OLLAMA_URL,
    PARAM_PROFILE,
    is_small_tier,
    model_param_profile,
    normalize_base_url,
    resolve_base,
)

# Leave short requests on the server's configured window. Longer requests
# grow in fixed steps so adjacent tool calls can reuse the same runner.
_CONTEXT_STEP = 2_048
OLLAMA_TEMPLATE_RESERVE = 256
# Multi-judgment `kdna_create` tool calls emit full structured JSON payloads that
# truncate at 2,048 tokens on 16 GiB Apple Silicon hardware; enforce a >= 4,096
# floor whenever `kdna_create` is in the active tool surface.
OLLAMA_KDNA_CREATE_MIN_OUTPUT = 4_096


def _has_tool_named(tools: Optional[list[dict[str, Any]]], target: str) -> bool:
    if not tools:
        return False
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function")
        name = fn.get("name") if isinstance(fn, dict) else tool.get("name")
        if name == target:
            return True
    return False


def ollama_output_limit(
    model: str,
    settings: dict[str, Any],
    *,
    tools: Optional[list[dict[str, Any]]] = None,
) -> Optional[int]:
    """Resolve the bounded native generation limit consistently before dispatch."""
    profile = model_param_profile(model)
    floor = int(profile["num_predict"]) if profile and profile.get("num_predict") else 0
    if profile and profile.get("tier") == "forge":
        routed_id = model if model.startswith("ollama:") else f"ollama:{model}"
        floor = max(floor, ollama_output_reserve_for(routed_id))
    if _has_tool_named(tools, "kdna_create"):
        floor = max(floor, OLLAMA_KDNA_CREATE_MIN_OUTPUT)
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
    lead_end = 0
    while lead_end < len(out):
        msg = out[lead_end]
        if (
            msg.get("role") == "system"
            and isinstance(msg.get("content"), str)
            and set(msg.keys()) <= {"role", "content"}
        ):
            lead_end += 1
        else:
            break
    if lead_end > 1:
        parts = [out[i]["content"] for i in range(lead_end) if out[i]["content"]]
        out = [{"role": "system", "content": "\n\n".join(parts)}, *out[lead_end:]]
    return out


class _ThinkStreamFilter:
    """Bounded-lookback state machine stripping/routing ``<think>...</think>`` across chunks.

    Invariants:
    - Handles open/close tags split across arbitrary chunk boundaries (including 1-char streaming).
    - Tracks nesting depth (``int >= 0``), so nested ``<think>`` blocks never exit early.
    - Unclosed ``<think>`` at EOF is drained via ``flush()`` into reasoning, never visible text.
    - Handles template-prefilled orphan ``</think>`` before visible output begins, while
      preserving literal ``</think>`` mentioned inside normal visible prose.
    - Trims only immediate post-``</think>`` whitespace before visible answer starts.
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"
    _MAX_OPEN_HOLD = len(_OPEN) - 1  # 6
    _MAX_CLOSE_HOLD = len(_CLOSE) - 1  # 7

    def __init__(self, *, emit_reasoning: bool = False, prefilled_think: bool = False) -> None:
        self._emit_reasoning = emit_reasoning
        self._depth: int = 1 if prefilled_think else 0
        self._buf: str = ""
        self._trim_after_close: bool = False
        self._emitted_visible: bool = False

    @staticmethod
    def _hold_suffix_len(text: str, targets: tuple[str, ...]) -> int:
        max_hold = 0
        for tag in targets:
            limit = min(len(text), len(tag) - 1)
            for k in range(limit, 0, -1):
                if text.endswith(tag[:k]):
                    if k > max_hold:
                        max_hold = k
                    break
        return max_hold

    def _emit_visible(self, segment: str, visible_parts: list[str]) -> None:
        if not segment:
            return
        if self._trim_after_close:
            segment = segment.lstrip(" \t\r\n")
            if not segment:
                return
            self._trim_after_close = False
        self._emitted_visible = True
        visible_parts.append(segment)

    def feed(self, chunk: str) -> tuple[str, str]:
        """Consume one text chunk; return ``(visible_text_delta, reasoning_delta)``."""
        if not chunk:
            return "", ""
        buf = self._buf + chunk
        self._buf = ""
        visible_parts: list[str] = []
        reasoning_parts: list[str] = []

        while buf:
            if self._depth == 0:
                if self._trim_after_close:
                    stripped = buf.lstrip(" \t\r\n")
                    if not stripped:
                        break
                    buf = stripped
                    if not buf.startswith(self._OPEN) and not self._OPEN.startswith(buf):
                        self._trim_after_close = False

                open_idx = buf.find(self._OPEN)

                # Leading empty-prefill orphan `</think>` (only whitespace before `</think>`
                # at stream start, never wiping normal visible prose).
                if not self._emitted_visible:
                    trimmed_lead = buf.lstrip(" \t\r\n")
                    if not trimmed_lead:
                        if len(buf) <= 64:
                            self._buf = buf
                            break
                    elif trimmed_lead.startswith(self._CLOSE):
                        buf = trimmed_lead[len(self._CLOSE) :]
                        self._trim_after_close = True
                        continue
                    elif self._CLOSE.startswith(trimmed_lead) and len(trimmed_lead) < len(self._CLOSE):
                        self._buf = buf
                        break

                if open_idx != -1:
                    self._emit_visible(buf[:open_idx], visible_parts)
                    self._depth = 1
                    buf = buf[open_idx + len(self._OPEN) :]
                    continue

                # Neither complete tag found at depth == 0: hold at most a partial `<think>`
                # suffix (1..6 chars) and emit safe visible text immediately for zero-lag streaming.
                hold = self._hold_suffix_len(buf, (self._OPEN,))
                safe = buf[: len(buf) - hold] if hold else buf
                self._buf = buf[len(buf) - hold :] if hold else ""
                self._emit_visible(safe, visible_parts)
                break
            else:
                open_idx = buf.find(self._OPEN)
                close_idx = buf.find(self._CLOSE)
                if open_idx != -1 and (close_idx == -1 or open_idx < close_idx):
                    if self._emit_reasoning and open_idx > 0:
                        reasoning_parts.append(buf[:open_idx])
                    self._depth += 1
                    buf = buf[open_idx + len(self._OPEN) :]
                    continue
                if close_idx != -1:
                    if self._emit_reasoning and close_idx > 0:
                        reasoning_parts.append(buf[:close_idx])
                    self._depth -= 1
                    buf = buf[close_idx + len(self._CLOSE) :]
                    if self._depth == 0:
                        self._trim_after_close = True
                    continue
                hold = self._hold_suffix_len(buf, (self._OPEN, self._CLOSE))
                safe = buf[: len(buf) - hold] if hold else buf
                self._buf = buf[len(buf) - hold :] if hold else ""
                if self._emit_reasoning and safe:
                    reasoning_parts.append(safe)
                break

        return "".join(visible_parts), "".join(reasoning_parts)

    def flush(self) -> tuple[str, str]:
        """Flush buffered tail at stream EOF; unclosed think content never leaks to visible text."""
        visible_parts: list[str] = []
        reasoning_parts: list[str] = []
        tail = self._buf
        self._buf = ""
        if self._depth == 0:
            if tail:
                self._emit_visible(tail, visible_parts)
        else:
            if self._emit_reasoning and tail:
                reasoning_parts.append(tail)
        return "".join(visible_parts), "".join(reasoning_parts)


def _strip_think(text: str) -> str:
    """Strip single, nested, multi-block, or unclosed ``<think>...</think>`` segments."""
    if not text:
        return ""
    flt = _ThinkStreamFilter(emit_reasoning=False)
    vis1, _ = flt.feed(text)
    vis2, _ = flt.flush()
    return (vis1 + vis2).strip()


def _usage_from(data: dict[str, Any]) -> Optional[TokenUsage]:
    if not any(k in data for k in ("prompt_eval_count", "eval_count")):
        return None
    return TokenUsage(
        input=int(data.get("prompt_eval_count") or 0),
        output=int(data.get("eval_count") or 0),
    )


def _tool_calls_from(message: dict[str, Any], *, start_index: int = 0) -> list[ToolCall]:
    """Ollama native tool_calls → canonical ToolCall (synthesized stable ids —
    Ollama does not send one; ``start_index`` prevents cross-chunk collisions)."""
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
            ToolCall(
                id=tc.get("id") or f"call_{start_index + i}_{name}",
                name=name,
                arguments=args,
            )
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
        profile = model_param_profile(model)
        if profile is not None:
            # Per-model curated profile (small tier or forge tier). Explicit caller
            # settings win over defaults; never override Modelfile anti-loop params
            # (`repeat_last_n`, `repeat_penalty`, `top_p`, `stop`).
            payload["think"] = bool(settings.pop("think", profile["think"]))
            options["temperature"] = settings.pop("temperature", profile["temperature"])
        else:
            # Unmeasured models: pass caller settings through, force nothing.
            if "think" in settings:
                payload["think"] = bool(settings.pop("think"))
            if "temperature" in settings:
                options["temperature"] = settings.pop("temperature")
        configured_output = ollama_output_limit(model, settings, tools=tools)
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
        routed_id = model if model.startswith("ollama:") else f"ollama:{model}"
        default_reserve = ollama_output_reserve_for(routed_id) if profile and profile.get("tier") == "forge" else OLLAMA_OUTPUT_RESERVE
        output = configured_output or default_reserve
        reserve = max(output, work_reserve) if type(work_reserve) is int else output
        needed = estimate + reserve + OLLAMA_TEMPLATE_RESERVE
        if windows or needed > _CONTEXT_STEP:
            default_ceiling = context_budget_for(routed_id) or OLLAMA_CONTEXT_BUDGET
            ceiling = min(windows, default=default_ceiling)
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
        if data.get("error"):
            raise RuntimeError(data["error"])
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
        emit_reasoning = bool(payload.get("think", False))
        think_filter = _ThinkStreamFilter(emit_reasoning=emit_reasoning)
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
                    native_thinking = msg.get("thinking") or ""
                    if native_thinking and emit_reasoning:
                        yield StreamChunk(reasoning_delta=str(native_thinking))
                    raw_delta = msg.get("content") or ""
                    if raw_delta:
                        vis_delta, rsn_delta = think_filter.feed(raw_delta)
                        if rsn_delta:
                            yield StreamChunk(reasoning_delta=rsn_delta)
                        if vis_delta:
                            text_parts.append(vis_delta)
                            yield StreamChunk(text_delta=vis_delta)
                    tool_calls.extend(_tool_calls_from(msg, start_index=len(tool_calls)))
                    if ev.get("done"):
                        usage = _usage_from(ev)
                        finish_reason = ev.get("done_reason") or "stop"
        vis_tail, rsn_tail = think_filter.flush()
        if rsn_tail:
            yield StreamChunk(reasoning_delta=rsn_tail)
        if vis_tail:
            text_parts.append(vis_tail)
            yield StreamChunk(text_delta=vis_tail)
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
