"""Centralized multi-provider call hygiene and error sanitization.

Used by :class:`coworker.providers.router.ProviderRouter`, native providers, and
specialized agent loops (Creation Studio, Notes, Memory) so every LLM call obeys
cross-vendor protocol invariants:

1. Never combine ``tools`` with ``response_format`` ``json_schema`` in one request.
2. Never send ``tool_choice="required"`` (or ``"any"``) to reasoning/thinking
   models (``deepseek-reasoner``, ``o1``/``o3``/``o4``, ``qwq``, ``qwen3`` thinking,
   etc.); preserve ``reasoning_content`` (DeepSeek/Kimi) and ``thought_signature``
   (Gemini) verbatim across multi-turn tool calls.
3. Ensure literal ``"json"`` appears in prompt text whenever
   ``response_format: {"type": "json_object"}`` is active; cleanly strip
   ``<think>...</think>`` blocks and markdown code fences via
   :func:`unwrap_json_fence`.
4. Detect HTTP 400/422 unsupported-``temperature`` rejections and retry cleanly
   without ``temperature``.
5. Sanitize provider errors so API keys, vendor key prefixes, and raw auth headers
   never leak into UI messages, logs, or API responses.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Mapping, Optional, TypeVar

T = TypeVar("T")

# ── Reasoning / thinking model detection ────────────────────────────────────

_OPENAI_O_SERIES_RE = re.compile(r"(?:^|[/:])o[134](?:[-_.]|$)", re.IGNORECASE)
_REASONING_MARKERS = (
    "deepseek-reasoner",
    "deepseek-r1",
    "deepseek-v4-pro",
    "qwq",
    "thinking",
    "reasoner",
)
_QWEN3_THINKING_RE = re.compile(r"qwen3(?:[-_.:/].*)?(?:thinking|think)", re.IGNORECASE)

_DEEPSEEK_OFFICIAL_ENDPOINTS = frozenset(
    {
        "https://api.deepseek.com",
        "https://api.deepseek.com/v1",
    }
)
_DEEPSEEK_THINKING_MODE_MODELS = frozenset(
    {
        "deepseek-flash",
        "deepseek-v4-flash",
        "deepseek-v4-pro",
    }
)
_DEEPSEEK_REPLAY_MODELS = _DEEPSEEK_THINKING_MODE_MODELS | {"deepseek-reasoner", "deepseek-r1"}
_KIMI_OFFICIAL_ENDPOINTS = frozenset(
    {
        "https://api.moonshot.ai",
        "https://api.moonshot.ai/v1",
        "https://api.moonshot.cn",
        "https://api.moonshot.cn/v1",
    }
)

# ── Think block & JSON fence unwrapping ─────────────────────────────────────

_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.IGNORECASE | re.DOTALL)
_UNCLOSED_THINK_RE = re.compile(r"^\s*<think\b[^>]*>.*\Z", re.IGNORECASE | re.DOTALL)
_FENCED_BLOCK_RE = re.compile(
    r"```(?:json|jsonc|javascript|js)?\s*\r?\n(.*?)\r?\n?```",
    re.IGNORECASE | re.DOTALL,
)

# ── Error & secret sanitization ─────────────────────────────────────────────

# Constructed piecewise so static secret scanners never flag patterns as live keys.
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization|x-api-key|x-goog-api-key|api-key|x-auth-token)"
    r"(\s*[:=]\s*)(?:bearer\s+)?([^\s,'\"};]+)"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{6,}")
_QUERY_KEY_RE = re.compile(r"(?i)([?&](?:key|api_key|apikey|token|access_token)=)([^&\s'\"<>]+)")
_VENDOR_KEY_RE = re.compile(
    r"(?:"
    + r"\bsk" + r"-(?:ant|proj|or|svcacct|live|test)-[A-Za-z0-9._-]{6,}"
    + r"|\bsk" + r"[-_][A-Za-z0-9._-]{8,}"
    + r"|\bAI" + r"za[0-9A-Za-z_-]{12,}"
    + r"|\bAK" + r"IA[0-9A-Z]{12,}"
    + r"|\bABSK[A-Za-z0-9._+/=-]{8,}"
    + r"|\b(?:ghp|gho|ghu|ghs|ghr|github_pat)" + r"_[A-Za-z0-9_]{12,}"
    + r"|\b(?:xai|gsk|hf|nvapi)[-_][A-Za-z0-9._-]{10,}"
    + r")"
)


def strip_provider_prefix(model: str) -> str:
    """Return the bare model identifier without a leading ``provider:`` prefix."""
    raw = (model or "").strip()
    if ":" not in raw:
        return raw
    prefix, rest = raw.split(":", 1)
    # Local Ollama tags look like `qwen3:32b` — only strip known provider namespaces.
    from .registry import get_descriptor

    if get_descriptor(prefix) is not None:
        return rest
    return raw


def is_reasoning_model(model: str) -> bool:
    """True when ``model`` is a reasoning/thinking model with strict tool/temp rules."""
    bare = strip_provider_prefix(model).lower()
    if not bare:
        return False
    if _OPENAI_O_SERIES_RE.search(bare):
        return True
    if _QWEN3_THINKING_RE.search(bare):
        return True
    if any(marker in bare for marker in _REASONING_MARKERS):
        return True
    if bare.startswith(("kimi-k2.5", "kimi-k2.6", "kimi-k2-thinking", "kimi-k3")):
        return True
    return False


def is_deepseek_replay_model(model: str, endpoint: Optional[str] = None) -> bool:
    """True when official DeepSeek reasoning_content replay applies."""
    bare = strip_provider_prefix(model)
    norm_ep = str(endpoint or "").rstrip("/")
    return bare in _DEEPSEEK_REPLAY_MODELS and norm_ep in _DEEPSEEK_OFFICIAL_ENDPOINTS


def supports_deepseek_thinking_mode(model: str, endpoint: Optional[str] = None) -> bool:
    """Whether the official endpoint accepts the explicit thinking mode control."""
    return (strip_provider_prefix(model) in _DEEPSEEK_THINKING_MODE_MODELS
            and str(endpoint or "").rstrip("/") in _DEEPSEEK_OFFICIAL_ENDPOINTS)


def is_kimi_replay_model(model: str, endpoint: Optional[str] = None) -> bool:
    """True when official Kimi / Moonshot reasoning_content replay applies."""
    bare = strip_provider_prefix(model).lower()
    norm_ep = str(endpoint or "").rstrip("/")
    if norm_ep not in _KIMI_OFFICIAL_ENDPOINTS:
        return False
    return bare.startswith(("kimi-k2", "kimi-k3", "kimi-thinking")) or (
        bare.startswith("kimi") and "thinking" in bare
    )


def _response_format_type(response_format: Any) -> str:
    if isinstance(response_format, str):
        return response_format.strip().lower()
    if isinstance(response_format, Mapping):
        return str(response_format.get("type") or "").strip().lower()
    return ""


def _messages_contain_json_keyword(messages: list[dict[str, Any]]) -> bool:
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            if "json" in content.lower():
                return True
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, Mapping):
                    text = part.get("text")
                    if isinstance(text, str) and "json" in text.lower():
                        return True
    return False


def ensure_json_keyword_in_messages(
    messages: list[dict[str, Any]],
    response_format: Any,
) -> list[dict[str, Any]]:
    """Ensure literal ``"json"`` appears in messages when ``json_object`` mode is active.

    OpenAI and multiple compatible endpoints reject ``response_format={"type": "json_object"}``
    with HTTP 400 if the word ``json`` does not appear in any message. Returns a new list
    without mutating the caller's messages.
    """
    if _response_format_type(response_format) != "json_object":
        return messages
    if _messages_contain_json_keyword(messages):
        return messages
    out = [dict(m) for m in messages]
    note = "Respond with valid JSON."
    for idx, msg in enumerate(out):
        if msg.get("role") == "system" and isinstance(msg.get("content"), str):
            existing = msg["content"].rstrip()
            out[idx] = {**msg, "content": f"{existing}\n\n{note}" if existing else note}
            return out
    out.insert(0, {"role": "system", "content": note})
    return out


def echo_reasoning_history(
    messages: list[dict[str, Any]],
    *,
    provider: str = "",
    model: str = "",
    endpoint: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Normalize multi-turn reasoning provenance without mutating caller messages.

    - Gemini: normalizes top-level ``thought_signature`` / ``thought_signatures`` onto
      the canonical ``_gemini`` sidecar so :mod:`coworker.providers.gemini_provider`
      echoes ``thought_signature`` verbatim across tool calls.
    - DeepSeek / Kimi: normalizes top-level ``reasoning_content`` or ``_reasoning`` onto
      the vendor sidecar (or preserves exact wire ``reasoning_content`` on assistant
      messages) so multi-turn tool loops retain verbatim reasoning.
    """
    prov = (provider or "").strip().lower()
    bare = strip_provider_prefix(model)
    out: list[dict[str, Any]] = []
    changed = False

    for msg in messages:
        if not isinstance(msg, Mapping) or msg.get("role") != "assistant":
            out.append(msg)
            continue

        if prov in {"gemini", "vertex"}:
            if "_gemini" not in msg and (
                "thought_signature" in msg or "thought_signatures" in msg
            ):
                cloned = dict(msg)
                text_sig = cloned.pop("thought_signature", None)
                call_sigs = cloned.pop("thought_signatures", None)
                sidecar: dict[str, Any] = {}
                if isinstance(text_sig, str) and text_sig:
                    sidecar["text_sig"] = text_sig
                if isinstance(call_sigs, list):
                    sidecar["call_sigs"] = [
                        s if isinstance(s, str) and s else None for s in call_sigs
                    ]
                elif isinstance(text_sig, str) and text_sig and cloned.get("tool_calls"):
                    sidecar["call_sigs"] = [text_sig] + [
                        None for _ in range(max(0, len(cloned.get("tool_calls") or []) - 1))
                    ]
                if sidecar:
                    cloned["_gemini"] = sidecar
                out.append(cloned)
                changed = True
                continue

        if prov == "deepseek" or is_deepseek_replay_model(bare, endpoint):
            if "_deepseek" not in msg and isinstance(msg.get("reasoning_content"), str):
                cloned = dict(msg)
                cloned["_deepseek"] = {
                    "model": bare,
                    "reasoning_content": cloned["reasoning_content"],
                }
                out.append(cloned)
                changed = True
                continue

        if prov == "kimi" or is_kimi_replay_model(bare, endpoint):
            if "_kimi" not in msg and isinstance(msg.get("reasoning_content"), str):
                cloned = dict(msg)
                cloned["_kimi"] = {
                    "model": bare,
                    "reasoning_content": cloned["reasoning_content"],
                }
                out.append(cloned)
                changed = True
                continue

        out.append(msg)

    return out if changed else messages


@dataclass(frozen=True)
class PreparedProviderCall:
    messages: list[dict[str, Any]]
    tools: Optional[list[dict[str, Any]]]
    settings: dict[str, Any]
    adjustments: tuple[str, ...] = ()


def prepare_provider_call(
    *,
    model: str,
    messages: list[dict[str, Any]],
    tools: Optional[list[dict[str, Any]]] = None,
    settings: Optional[Mapping[str, Any]] = None,
    provider: str = "",
    endpoint: Optional[str] = None,
) -> PreparedProviderCall:
    """Apply all cross-vendor request guardrails without mutating caller inputs."""
    cleaned_settings: dict[str, Any] = dict(settings or {})
    adjustments: list[str] = []
    has_tools = bool(tools)

    # Guardrail 1: never combine `tools` + `response_format: json_schema` in one call.
    rf = cleaned_settings.get("response_format")
    rf_type = _response_format_type(rf)
    if has_tools and rf is not None and rf_type == "json_schema":
        cleaned_settings.pop("response_format", None)
        adjustments.append("dropped_json_schema_with_tools")
        rf = None
        rf_type = ""

    # Guardrail 2: never send `tool_choice="required"` (or `"any"`) to reasoning models.
    if is_reasoning_model(model) and "tool_choice" in cleaned_settings:
        tc = cleaned_settings.get("tool_choice")
        is_forced_required = (
            (isinstance(tc, str) and tc.strip().lower() in {"required", "any"})
            or (
                isinstance(tc, Mapping)
                and str(tc.get("type") or "").strip().lower() in {"required", "any"}
            )
        )
        if is_forced_required:
            if has_tools:
                cleaned_settings["tool_choice"] = "auto"
            else:
                cleaned_settings.pop("tool_choice", None)
            adjustments.append("downgraded_required_tool_choice_for_reasoning_model")

    # Guardrail 2b: preserve reasoning_content / thought_signature across tool turns.
    cleaned_messages = echo_reasoning_history(
        messages, provider=provider, model=model, endpoint=endpoint
    )

    # Guardrail 3: ensure literal "json" appears in prompt for `json_object`.
    if rf_type == "json_object":
        next_messages = ensure_json_keyword_in_messages(cleaned_messages, rf)
        if next_messages is not cleaned_messages:
            cleaned_messages = next_messages
            adjustments.append("injected_json_keyword_for_json_object")

    return PreparedProviderCall(
        messages=cleaned_messages,
        tools=tools,
        settings=cleaned_settings,
        adjustments=tuple(adjustments),
    )


def strip_think_blocks(text: str) -> str:
    """Remove ``<think>...</think>`` reasoning tags from model text output."""
    if not isinstance(text, str) or not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    if "<think" in cleaned.lower():
        cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned.strip()


def unwrap_json_fence(text: str) -> str:
    """Strip ``<think>...</think>`` blocks and markdown code fences around JSON output."""
    cleaned = strip_think_blocks(text)
    if not cleaned:
        return ""

    # Fast path: entire response is wrapped in a markdown fence.
    if cleaned.startswith("```"):
        match = _FENCED_BLOCK_RE.search(cleaned)
        if match:
            return match.group(1).strip()
        # Handle malformed single-line fence like ```json {"a": 1} ```
        inner = re.sub(r"^```(?:json|jsonc|javascript|js)?\s*", "", cleaned, flags=re.IGNORECASE)
        inner = re.sub(r"\s*```\s*$", "", inner)
        return inner.strip()

    # If the response already starts with JSON object/array, return directly.
    if cleaned[0] in "{[":
        return cleaned

    # Otherwise extract a fenced JSON block embedded in surrounding prose.
    match = _FENCED_BLOCK_RE.search(cleaned)
    if match:
        return match.group(1).strip()
    return cleaned


def parse_json_response(text: str) -> Any:
    """Unwrap ``<think>`` blocks / markdown fences and parse JSON cleanly."""
    unwrapped = unwrap_json_fence(text)
    return json.loads(unwrapped)


def _http_status_code(exc: BaseException) -> Optional[int]:
    for attr in ("status_code", "status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        code = getattr(resp, "status_code", None)
        if isinstance(code, int):
            return code
    return None


def is_temperature_rejection_error(exc: BaseException) -> bool:
    """True when a provider rejected ``temperature`` with HTTP 400 / 422."""
    status = _http_status_code(exc)
    kind = exc.__class__.__name__.lower()
    msg = str(exc).lower()
    is_400_or_422 = (
        status in (400, 422)
        or "400" in msg
        or "422" in msg
        or "badrequest" in kind
        or "unprocessable" in kind
        or "invalid_request" in msg
    )
    if not is_400_or_422:
        return False
    if "temperature" not in msg:
        return False
    markers = (
        "unsupported",
        "not supported",
        "invalid",
        "only the default",
        "must be",
        "cannot be set",
        "not allowed",
        "unexpected",
        "rejected",
        "reasoning",
        "parameter",
    )
    return any(marker in msg for marker in markers)


def call_with_temperature_retry(
    fn: Callable[[dict[str, Any]], T],
    settings: Mapping[str, Any],
) -> T:
    """Execute ``fn(settings)`` and retry once without ``temperature`` on 400/422 rejection."""
    current = dict(settings)
    try:
        return fn(current)
    except Exception as exc:
        if "temperature" in current and is_temperature_rejection_error(exc):
            retry_settings = deepcopy(current)
            retry_settings.pop("temperature", None)
            return fn(retry_settings)
        raise


def sanitize_provider_error(error: Any, *, secrets: Optional[list[str]] = None) -> str:
    """Redact API keys, key prefixes, query keys, and raw auth headers from error strings."""
    text = str(error or "").strip()
    if not text:
        return ""
    for secret in secrets or []:
        if isinstance(secret, str) and len(secret.strip()) >= 4:
            text = text.replace(secret.strip(), "[REDACTED]")
    text = _AUTH_HEADER_RE.sub(r"\1\2[REDACTED]", text)
    text = _BEARER_RE.sub("Bearer [REDACTED]", text)
    text = _QUERY_KEY_RE.sub(r"\1[REDACTED]", text)
    text = _VENDOR_KEY_RE.sub("[REDACTED]", text)
    return text
