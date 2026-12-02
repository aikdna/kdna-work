"""Dynamic live model discovery with TTL cache and curated-matrix fallback.

Fetches each configured provider's live model catalog on demand (zero background
polling):
- ``ollama``: ``GET <base>/api/tags``
- ``gemini``: ``GET https://generativelanguage.googleapis.com/v1beta/models``
- ``anthropic``: ``GET https://api.anthropic.com/v1/models``
- ``openai`` & OpenAI-compatible vendors: ``GET <base_url>/models``

Results are cached per ``(provider, base_url, key_digest)`` for a bounded TTL
(default 300s), bypassed when ``refresh=True``, and gracefully fall back to
:mod:`coworker.providers.matrix` whenever offline, unconfigured, or unreachable.
Error messages are sanitized through :func:`sanitize_provider_error` so API keys,
key prefixes, and raw auth headers never leak.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from typing import Any, Optional

from .hygiene import is_reasoning_model, sanitize_provider_error
from .matrix import entry_for, models_for_provider
from .registry import DEFAULT_OLLAMA_URL, ProviderDescriptor, get_descriptor

DEFAULT_DISCOVERY_TTL_SECONDS = 300.0
DEFAULT_DISCOVERY_TIMEOUT_SECONDS = 8.0

_OPENAI_NON_CHAT_PREFIXES = (
    "text-embedding",
    "embedding-",
    "whisper-",
    "tts-",
    "dall-e",
    "gpt-image-",
    "omni-moderation",
    "text-moderation",
    "babbage-",
    "davinci-",
    "text-davinci",
    "text-curie",
    "text-babbage",
    "text-ada",
)

_CACHE_LOCK = threading.Lock()
# key: (provider, base_url, key_digest) -> (fetched_monotonic, list[dict[str, Any]])
_CACHE: dict[tuple[str, str, str], tuple[float, list[dict[str, Any]]]] = {}


def invalidate_discovery_cache(provider: Optional[str] = None) -> None:
    """Drop cached model discovery results (for one provider or all providers)."""
    with _CACHE_LOCK:
        if not provider:
            _CACHE.clear()
            return
        target = provider.strip().lower()
        for key in [k for k in _CACHE if k[0] == target]:
            _CACHE.pop(key, None)


def _key_digest(secret: str) -> str:
    if not secret:
        return ""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:16]


def _routed_id(provider: str, bare_id: str) -> str:
    return bare_id if provider == "openai" else f"{provider}:{bare_id}"


def _positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def _build_model_item(
    provider: str,
    bare_id: str,
    *,
    label: Optional[str] = None,
    context_window: Optional[int] = None,
) -> dict[str, Any]:
    routed = _routed_id(provider, bare_id)
    curated = entry_for(routed)
    resolved_label = (
        (curated.label if curated else None)
        or (label.strip() if isinstance(label, str) and label.strip() else None)
        or bare_id
    )
    resolved_ctx = (
        (curated.context_window if curated and curated.context_window else None)
        or _positive_int(context_window)
    )
    item: dict[str, Any] = {
        "id": bare_id,
        "label": resolved_label,
        "reasoning": is_reasoning_model(bare_id),
    }
    if resolved_ctx is not None:
        item["context_window"] = resolved_ctx
    return item


def fallback_models_for_provider(provider: str) -> list[dict[str, Any]]:
    """Return curated fallback model entries from :mod:`providers.matrix`."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for bare in models_for_provider(provider):
        if bare in seen:
            continue
        seen.add(bare)
        out.append(_build_model_item(provider, bare))
    desc = get_descriptor(provider)
    if desc and desc.recommended_model and desc.recommended_model not in seen:
        out.append(_build_model_item(provider, desc.recommended_model))
    return out


def _resolve_credentials(
    desc: ProviderDescriptor,
    profile: dict[str, Any],
    *,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
) -> tuple[str, str]:
    key = (
        (api_key or "").strip()
        or str(profile.get("api_key") or "").strip()
        or (os.environ.get(desc.env_key, "").strip() if desc.env_key else "")
    )
    default_base = next(
        (f.default for f in desc.fields if f.key == "base_url" and f.default),
        "",
    )
    raw_base = (base_url or "").strip() or str(profile.get("base_url") or "").strip()
    if desc.name == "ollama":
        resolved_base = (raw_base or DEFAULT_OLLAMA_URL).rstrip("/")
        if resolved_base.endswith("/v1"):
            resolved_base = resolved_base[: -len("/v1")]
    elif desc.name == "anthropic":
        resolved_base = (raw_base or "https://api.anthropic.com/v1").rstrip("/")
    elif desc.name == "gemini":
        resolved_base = (
            raw_base or "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/")
    else:
        resolved_base = (
            raw_base or default_base or "https://api.openai.com/v1"
        ).rstrip("/")
    return key, resolved_base


def _parse_ollama_models(body: Any) -> list[dict[str, Any]]:
    raw = body.get("models") if isinstance(body, dict) else None
    if not isinstance(raw, list):
        raise ValueError("Ollama response missing models list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        model_id = str(entry.get("name") or entry.get("model") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        out.append(_build_model_item("ollama", model_id))
    return out


def _parse_gemini_models(body: Any) -> list[dict[str, Any]]:
    raw = body.get("models") if isinstance(body, dict) else None
    if not isinstance(raw, list):
        raise ValueError("Gemini response missing models list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        methods = entry.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            continue
        name = str(entry.get("name") or "").strip()
        if name.startswith("models/"):
            name = name[len("models/") :]
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(
            _build_model_item(
                "gemini",
                name,
                label=entry.get("displayName"),
                context_window=_positive_int(entry.get("inputTokenLimit")),
            )
        )
    return out


def _parse_anthropic_models(body: Any) -> list[dict[str, Any]]:
    raw = body.get("data") if isinstance(body, dict) else None
    if not isinstance(raw, list):
        raise ValueError("Anthropic response missing data list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        model_id = str(entry.get("id") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        out.append(
            _build_model_item(
                "anthropic",
                model_id,
                label=entry.get("display_name") or entry.get("name"),
                context_window=_positive_int(
                    entry.get("context_window") or entry.get("max_input_tokens")
                ),
            )
        )
    return out


def _is_filtered_openai_non_chat(model_id: str) -> bool:
    low = model_id.lower()
    return low.startswith(_OPENAI_NON_CHAT_PREFIXES)


def _parse_openai_compat_models(provider: str, body: Any) -> list[dict[str, Any]]:
    raw = body.get("data") if isinstance(body, dict) else body
    if not isinstance(raw, list):
        raise ValueError("Provider response missing data list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw:
        if isinstance(entry, str):
            model_id = entry.strip()
            meta: dict[str, Any] = {}
        elif isinstance(entry, dict):
            model_id = str(entry.get("id") or entry.get("name") or "").strip()
            meta = entry
        else:
            continue
        if not model_id or model_id in seen:
            continue
        if provider == "openai" and _is_filtered_openai_non_chat(model_id):
            continue
        seen.add(model_id)
        ctx = _positive_int(
            meta.get("context_window")
            or meta.get("context_length")
            or meta.get("max_context_length")
            or meta.get("input_token_limit")
        )
        out.append(
            _build_model_item(
                provider,
                model_id,
                label=meta.get("display_name") or meta.get("name"),
                context_window=ctx,
            )
        )
    return out


def _fetch_live_models(
    desc: ProviderDescriptor,
    *,
    api_key: str,
    base_url: str,
    timeout: float,
) -> list[dict[str, Any]]:
    import httpx

    name = desc.name
    if name == "ollama":
        from ..tools.ollama_setup import resolve_base as _ollama_resolve

        resolved = _ollama_resolve(base_url, timeout=timeout)
        resp = httpx.get(f"{resolved}/api/tags", timeout=timeout)
        if resp.status_code < 200 or resp.status_code >= 300:
            raise RuntimeError(f"Ollama returned HTTP {resp.status_code}")
        return _parse_ollama_models(resp.json())

    if name == "gemini":
        resp = httpx.get(
            f"{base_url}/models",
            headers={"x-goog-api-key": api_key},
            timeout=timeout,
        )
        if resp.status_code < 200 or resp.status_code >= 300:
            raise RuntimeError(f"Gemini returned HTTP {resp.status_code}")
        return _parse_gemini_models(resp.json())

    if name == "anthropic":
        resp = httpx.get(
            f"{base_url}/models",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            timeout=timeout,
        )
        if resp.status_code < 200 or resp.status_code >= 300:
            raise RuntimeError(f"Anthropic returned HTTP {resp.status_code}")
        return _parse_anthropic_models(resp.json())

    resp = httpx.get(
        f"{base_url}/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout,
    )
    if resp.status_code < 200 or resp.status_code >= 300:
        raise RuntimeError(f"{desc.title} returned HTTP {resp.status_code}")
    return _parse_openai_compat_models(name, resp.json())


def _sort_discovered_models(provider: str, models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep curated matrix models first (in curated order), followed by discovered models."""
    curated_order = {mid: idx for idx, mid in enumerate(models_for_provider(provider))}
    return sorted(
        models,
        key=lambda item: (
            0 if item["id"] in curated_order else 1,
            curated_order.get(item["id"], 0),
            item["id"].lower(),
        ),
    )


def discover_provider_models(
    provider: str,
    *,
    secrets: Any = None,
    profile: Optional[dict[str, Any]] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    refresh: bool = False,
    ttl_seconds: float = DEFAULT_DISCOVERY_TTL_SECONDS,
    timeout: float = DEFAULT_DISCOVERY_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Discover models for ``provider`` with TTL cache and curated-matrix fallback.

    Always returns ``{ok, provider, models, source}`` where ``source`` is one of
    ``"live"``, ``"cache"``, or ``"fallback"``. Never raises and never leaks secrets.
    """
    name = (provider or "").strip().lower()
    desc = get_descriptor(name)
    if desc is None:
        return {
            "ok": False,
            "provider": name,
            "models": [],
            "source": "fallback",
            "error": f"Unknown provider: {name or '(empty)'}",
        }

    stored_profile: dict[str, Any] = {}
    if profile is not None:
        stored_profile = dict(profile)
    elif secrets is not None:
        stored_profile = dict(secrets.get(f"provider:{name}") or {})

    # Bedrock and Vertex rely on cloud IAM / regional model garden identifiers; serve curated matrix.
    if name in {"bedrock", "vertex"}:
        return {
            "ok": True,
            "provider": name,
            "models": fallback_models_for_provider(name),
            "source": "fallback",
        }

    resolved_key, resolved_base = _resolve_credentials(
        desc, stored_profile, api_key=api_key, base_url=base_url
    )

    # Unconfigured keyed provider -> instant curated fallback (zero network traffic).
    if desc.needs_key and not resolved_key:
        return {
            "ok": True,
            "provider": name,
            "models": fallback_models_for_provider(name),
            "source": "fallback",
        }

    cache_key = (name, resolved_base, _key_digest(resolved_key))
    now = time.monotonic()

    if not refresh and ttl_seconds > 0:
        with _CACHE_LOCK:
            cached = _CACHE.get(cache_key)
            if cached is not None and (now - cached[0]) < ttl_seconds:
                return {
                    "ok": True,
                    "provider": name,
                    "models": [dict(m) for m in cached[1]],
                    "source": "cache",
                }

    try:
        live = _fetch_live_models(
            desc,
            api_key=resolved_key,
            base_url=resolved_base,
            timeout=timeout,
        )
        ordered = _sort_discovered_models(name, live)
        if ordered:
            with _CACHE_LOCK:
                _CACHE[cache_key] = (time.monotonic(), [dict(m) for m in ordered])
            return {
                "ok": True,
                "provider": name,
                "models": ordered,
                "source": "live",
            }
        # Empty live list (e.g., Ollama running with zero pulled models): for Ollama
        # return live empty list honestly; for cloud providers fall back to matrix.
        if name == "ollama":
            with _CACHE_LOCK:
                _CACHE[cache_key] = (time.monotonic(), [])
            return {
                "ok": True,
                "provider": name,
                "models": [],
                "source": "live",
            }
        return {
            "ok": True,
            "provider": name,
            "models": fallback_models_for_provider(name),
            "source": "fallback",
        }
    except Exception as exc:
        safe_err = sanitize_provider_error(
            f"{desc.title} model discovery unavailable ({exc.__class__.__name__}): {exc}",
            secrets=[resolved_key] if resolved_key else None,
        )
        # Never expose verbose third-party response payloads — keep error bounded and clean.
        if len(safe_err) > 220:
            safe_err = safe_err[:219] + "…"
        return {
            "ok": True,
            "provider": name,
            "models": fallback_models_for_provider(name),
            "source": "fallback",
            "error": safe_err,
        }
