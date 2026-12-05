"""ProviderRouter — one `ProviderClient` that dispatches by the `provider:` prefix of a model
string to a per-provider client, built lazily from its SecretStore profile and cached.

This is the single provider the `SessionManager` hands to every engine, so `complete()/stream()`
(which already receive the full model string per-call) route themselves: `ollama:llama3.3` →
the Ollama client (Ollama's OpenAI-compatible `/v1`), bare `gpt-5.5` → the default (OpenAI). The
prefix is stripped before delegating, since the underlying SDKs want the bare model name.

Config changes (a new key, a new Ollama URL) call `invalidate()` to drop cached clients, so
existing engines pick up the change without a rebuild.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from dataclasses import replace
from typing import Any, Callable, Optional

import httpx

from .. import usage as _usage
from .. import request_observation as _request_observation
from .base import AssistantTurn, ProviderClient, ProviderModelSource
from .capabilities import capabilities_for
from .hygiene import (
    call_with_temperature_retry,
    is_temperature_rejection_error,
    prepare_provider_call,
    sanitize_provider_error,
)
from .registry import build_provider_client, get_descriptor

logger = logging.getLogger(__name__)

_NON_RETRYABLE_STATUS_CODES = frozenset({400, 401, 402, 403, 404, 422})
_NON_RETRYABLE_CLASS_NAMES = frozenset(
    {
        "AuthenticationError",
        "PermissionDeniedError",
        "BadRequestError",
        "UnprocessableEntityError",
        "NotFoundError",
        "ConflictError",
    }
)
_TRANSIENT_CLASS_NAMES = frozenset(
    {
        "APIConnectionError",
        "APITimeoutError",
        "RateLimitError",
        "InternalServerError",
        "ServiceUnavailableError",
        "BadGatewayError",
        "GatewayTimeoutError",
        "OverloadedError",
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "RemoteProtocolError",
    }
)
_NON_RETRYABLE_TEXT_MARKERS = (
    "invalid_api_key",
    "authentication_error",
    "permission_error",
    "permission denied",
    "invalid_request_error",
    "bad request",
    "unauthorized",
    "forbidden",
    "model_not_found",
)
_TRANSIENT_STATUS_RE = re.compile(r"\b(?:429|500|502|503|504|529)\b")
_TRANSIENT_TEXT_MARKERS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "timed out",
    "timeout",
    "connection reset",
    "connection refused",
    "connection aborted",
    "temporarily unavailable",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
    "internal server error",
    "overloaded",
)


def _extract_http_status(exc: BaseException) -> Optional[int]:
    for attr in ("status_code", "status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        val = getattr(resp, "status_code", None)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return None


def is_transient_failover_error(exc: BaseException) -> bool:
    """Return True iff ``exc`` is a transient network, timeout, 429, or 5xx error eligible for single-hop failover.

    Auth failures (401/403), invalid-request errors (400/422), missing models (404),
    and non-Exception signals (KeyboardInterrupt/CancelledError) always return False.
    """
    if not isinstance(exc, Exception):
        return False

    status = _extract_http_status(exc)
    if status is not None:
        if status in _NON_RETRYABLE_STATUS_CODES:
            return False
        if status == 429 or 500 <= status <= 599:
            return True
        return False

    cls_name = type(exc).__name__
    if cls_name in _NON_RETRYABLE_CLASS_NAMES:
        return False
    if cls_name in _TRANSIENT_CLASS_NAMES:
        return True
    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ),
    ):
        return True

    text = sanitize_provider_error(exc).lower()
    if any(marker in text for marker in _NON_RETRYABLE_TEXT_MARKERS):
        return False
    if _TRANSIENT_STATUS_RE.search(text) or any(marker in text for marker in _TRANSIENT_TEXT_MARKERS):
        return True
    return False


class ProviderRouter(ProviderClient):
    def __init__(
        self,
        secrets: Any = None,
        *,
        default_provider: str = "openai",
        on_use: Any = None,
        usage_ledger: Any = None,
        fallback_model: Optional[str] = None,
        fallback_model_resolver: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        self._secrets = secrets
        self._default = default_provider
        self._clients: dict[str, ProviderClient] = {}
        self._lock = threading.Lock()
        # Optional callable(provider_name) fired when a completion is dispatched — drives the
        # Settings pane's "Last used" line. Best-effort: its failures never break a model call.
        self._on_use = on_use
        # Metering sink (upgrade plan §7 阶段 0②). None → the process default ledger,
        # resolved per call so a test/CLI state-dir override is picked up.
        self._usage_ledger = usage_ledger
        self._fallback_model = (fallback_model or "").strip() or None
        self._fallback_model_resolver = fallback_model_resolver

    def _resolve_fallback_model(self, primary_model: str) -> Optional[str]:
        candidate = self._fallback_model
        if not candidate and self._fallback_model_resolver is not None:
            try:
                resolved = self._fallback_model_resolver()
                candidate = str(resolved).strip() if resolved else None
            except Exception:
                candidate = None
        if not candidate or candidate == primary_model:
            return None
        return candidate

    # -- metering ---------------------------------------------------------------
    @property
    def usage_ledger(self) -> Any:
        return self._usage_ledger or _usage.default_ledger()

    def _usage_gate(self, scope_info: _usage.CallScope) -> None:
        """Optional configured ceiling, checked BEFORE the call (default: off).

        Raising here means the attempt spends nothing and the caller's turn state is
        untouched — the "loud, resumable" failure the plan requires, never a silent stop.
        """
        _usage.check_limits(self._usage_ledger, scope_info=scope_info)

    def _usage_record(
        self,
        *,
        model: str,
        scope_info: _usage.CallScope,
        usage_counts: Optional[Any],
        outcome: str = "ok",
        latency_ms: Optional[int] = None,
        streamed: bool = False,
        call_id: Optional[str] = None,
    ) -> None:
        _usage.record_provider_call(
            provider=self._provider_name(model),
            model=model,
            usage=usage_counts,
            scope_info=scope_info,
            outcome=outcome,
            latency_ms=latency_ms,
            streamed=streamed,
            ledger=self._usage_ledger,
            call_id=call_id,
        )

    def _bind_model_source(self, turn: Any, *, model: str, call_id: str) -> None:
        if isinstance(turn, AssistantTurn) and isinstance(turn.model_source, ProviderModelSource):
            turn.model_source = replace(
                turn.model_source, call_id=call_id, provider=self._provider_name(model),
                # Wire identity belongs to the innermost SDK boundary. Family
                # wrappers (e.g. Vertex OpenWeight) may route again after _bare.
                request_model=model,
            )

    def _note_use(self, model: str) -> None:
        if self._on_use is None:
            return
        try:
            self._on_use(self._provider_name(model))
        except Exception:
            pass

    # -- routing ----------------------------------------------------------------
    def _provider_name(self, model: str) -> str:
        """The provider for a model: the `prefix` of `prefix:rest` if it's a known provider,
        else the default. (A colon that isn't a known provider — unlikely — falls through.)
        """
        if ":" in model:
            prefix = model.split(":", 1)[0]
            if get_descriptor(prefix) is not None:
                return prefix
        return self._default

    def _client_for(self, model: str) -> ProviderClient:
        name = self._provider_name(model)
        with self._lock:
            client = self._clients.get(name)
            if client is None:
                profile = {}
                if self._secrets is not None:
                    profile = self._secrets.get(f"provider:{name}") or {}
                client = build_provider_client(name, profile, self._secrets)
                self._clients[name] = client
            return client

    @staticmethod
    def _bare(model: str) -> str:
        """Strip a KNOWN provider prefix; the underlying SDK wants the bare model name. A model
        whose first segment isn't a provider (e.g. `qwen2.5-coder:32b` — a version tag, not a
        prefix) is returned unchanged, so the colon isn't mistaken for a provider separator.
        """
        if ":" in model:
            prefix, rest = model.split(":", 1)
            if get_descriptor(prefix) is not None:
                return rest
        return model

    def invalidate(self, name: Optional[str] = None) -> None:
        """Drop cached client(s) so the next call rebuilds with fresh config."""
        with self._lock:
            if name is None:
                self._clients.clear()
            else:
                self._clients.pop(name, None)

    # -- ProviderClient ---------------------------------------------------------
    def _complete_once(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]],
        settings: dict[str, Any],
        scope_info: _usage.CallScope,
    ):
        self._note_use(model)
        started = time.monotonic()
        call_id = uuid.uuid4().hex
        observation = _request_observation.start_call(call_id)
        provider_name = self._provider_name(model)
        bare_model = self._bare(model)
        prepared = prepare_provider_call(
            model=bare_model,
            provider=provider_name,
            messages=messages,
            tools=tools,
            settings=settings,
        )
        client = self._client_for(model)
        try:
            with _request_observation.use_call(observation):
                turn = call_with_temperature_retry(
                    lambda call_settings: client.complete(
                        model=bare_model,
                        messages=prepared.messages,
                        tools=prepared.tools,
                        **call_settings,
                    ),
                    prepared.settings,
                )
        except BaseException:
            # A failed attempt is still an attempt: recorded (with usage UNKNOWN, never 0).
            self._usage_record(
                model=model,
                scope_info=scope_info,
                usage_counts=None,
                outcome="error",
                call_id=call_id,
                latency_ms=int((time.monotonic() - started) * 1000),
            )
            raise
        self._bind_model_source(turn, model=model, call_id=call_id)
        self._usage_record(
            model=model,
            scope_info=scope_info,
            call_id=call_id,
            usage_counts=getattr(turn, "usage", None),
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return turn

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        allow_fallback: bool = True,
        **settings: Any,
    ):
        scope_info = _usage.current_scope()
        self._usage_gate(scope_info)
        try:
            return self._complete_once(
                model=model,
                messages=messages,
                tools=tools,
                settings=settings,
                scope_info=scope_info,
            )
        except Exception as exc:
            fallback = self._resolve_fallback_model(model) if allow_fallback else None
            if fallback and is_transient_failover_error(exc):
                logger.warning(
                    "Primary model %s failed with transient error (%s); failing over once to fallback model %s",
                    model,
                    sanitize_provider_error(exc),
                    fallback,
                )
                return self._complete_once(
                    model=fallback,
                    messages=messages,
                    tools=tools,
                    settings=settings,
                    scope_info=scope_info,
                )
            raise

    def _prepare_stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]],
        settings: dict[str, Any],
    ):
        self._note_use(model)
        call_id = uuid.uuid4().hex
        observation = _request_observation.start_call(call_id)
        provider_name = self._provider_name(model)
        bare_model = self._bare(model)
        prepared = prepare_provider_call(
            model=bare_model,
            provider=provider_name,
            messages=messages,
            tools=tools,
            settings=settings,
        )
        client = self._client_for(model)

        def _open_stream(call_settings: dict[str, Any]) -> Any:
            return client.stream(
                model=bare_model,
                messages=prepared.messages,
                tools=prepared.tools,
                **call_settings,
            )

        with _request_observation.use_call(observation):
            inner = call_with_temperature_retry(_open_stream, prepared.settings)
        retry_factory = None
        if "temperature" in prepared.settings:
            retry_settings = dict(prepared.settings)
            retry_settings.pop("temperature", None)
            retry_factory = lambda: _open_stream(retry_settings)
        return inner, call_id, observation, retry_factory

    def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        allow_fallback: bool = True,
        **settings: Any,
    ):
        scope_info = _usage.current_scope()
        self._usage_gate(scope_info)
        fallback = self._resolve_fallback_model(model) if allow_fallback else None
        active_model = model
        try:
            inner, call_id, observation, retry_factory = self._prepare_stream(
                model=model,
                messages=messages,
                tools=tools,
                settings=settings,
            )
        except Exception as exc:
            if fallback and is_transient_failover_error(exc):
                logger.warning(
                    "Primary model %s failed opening stream with transient error (%s); failing over once to fallback model %s",
                    model,
                    sanitize_provider_error(exc),
                    fallback,
                )
                active_model = fallback
                fallback = None  # single-hop only
                inner, call_id, observation, retry_factory = self._prepare_stream(
                    model=active_model,
                    messages=messages,
                    tools=tools,
                    settings=settings,
                )
            else:
                raise

        fallback_opener = None
        if fallback:
            def _open_fallback() -> tuple[Any, str, str, Any, Any]:
                fb_inner, fb_call_id, fb_obs, fb_retry = self._prepare_stream(
                    model=fallback,
                    messages=messages,
                    tools=tools,
                    settings=settings,
                )
                return fb_inner, fallback, fb_call_id, fb_obs, fb_retry

            fallback_opener = _open_fallback

        return self._metered_stream(
            inner,
            model=active_model,
            scope_info=scope_info,
            call_id=call_id,
            observation=observation,
            retry_without_temperature=retry_factory,
            fallback_opener=fallback_opener,
        )

    def _metered_stream(
        self,
        inner: Any,
        *,
        model: str,
        scope_info: _usage.CallScope,
        call_id: str,
        observation: Any = None,
        retry_without_temperature: Any = None,
        fallback_opener: Any = None,
    ):
        """Count the call behind a stream. Usage is whatever the provider reported on the
        final turn — a stream closed early (user pressed Stop) records UNKNOWN, honestly."""
        started = time.monotonic()
        usage_counts: Optional[Any] = None
        outcome = "ok"
        yielded_any = False
        retried_temp = False
        used_fallback = False
        active_model = model
        active_call_id = call_id
        active_observation = observation
        active_retry = retry_without_temperature
        try:
            iterator = iter(inner)
            while True:
                # Lazy provider execution needs its call context during each next,
                # but outward yield MUST occur after reset (interleaved streams).
                with _request_observation.use_call(active_observation):
                    try:
                        chunk = next(iterator)
                    except StopIteration:
                        break
                    except Exception as exc:
                        if (
                            not yielded_any
                            and not retried_temp
                            and active_retry is not None
                            and is_temperature_rejection_error(exc)
                        ):
                            retried_temp = True
                            iterator = iter(active_retry())
                            continue
                        if (
                            not yielded_any
                            and not used_fallback
                            and fallback_opener is not None
                            and is_transient_failover_error(exc)
                        ):
                            self._usage_record(
                                model=active_model,
                                scope_info=scope_info,
                                usage_counts=None,
                                outcome="error",
                                latency_ms=int((time.monotonic() - started) * 1000),
                                streamed=True,
                                call_id=active_call_id,
                            )
                            used_fallback = True
                            (
                                fb_inner,
                                fb_model,
                                fb_call_id,
                                fb_obs,
                                fb_retry,
                            ) = fallback_opener()
                            logger.warning(
                                "Primary model %s stream failed with transient error (%s); failing over once to fallback model %s",
                                active_model,
                                sanitize_provider_error(exc),
                                fb_model,
                            )
                            active_model = fb_model
                            active_call_id = fb_call_id
                            active_observation = fb_obs
                            active_retry = fb_retry
                            retried_temp = False
                            started = time.monotonic()
                            iterator = iter(fb_inner)
                            continue
                        raise
                yielded_any = True
                turn = getattr(chunk, "turn", None)
                if turn is not None:
                    self._bind_model_source(turn, model=active_model, call_id=active_call_id)
                if turn is not None and getattr(turn, "usage", None) is not None:
                    usage_counts = turn.usage
                yield chunk
        except GeneratorExit:
            # Stop / early close: the call happened, its full usage never arrived.
            outcome = "closed_early"
            raise
        except BaseException:
            outcome = "error"
            raise
        finally:
            self._usage_record(
                model=active_model,
                scope_info=scope_info,
                usage_counts=usage_counts,
                outcome=outcome,
                latency_ms=int((time.monotonic() - started) * 1000),
                streamed=True,
                call_id=active_call_id,
            )

    def capabilities(self, model: str):
        return capabilities_for(model)
