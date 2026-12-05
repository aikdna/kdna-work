"""Model-call metering + budget visibility (upgrade plan §7 阶段 0 第②项).

Owner decision (2026-09-18, plan §1 不变式 #4 「不中途要额度」): a user with tokens gets
the whole task. Budget is therefore **measurement and visibility**, never an approval
gate that interrupts a half-finished task. Concretely:

* **default: no limit at all** — the ledger only counts;
* **every real model call is counted** — a provider that reports no usage is recorded
  as ``usage_known = False`` (shown separately as ``unknown_calls``), never as 0 tokens
  ("missing usage ⇒ free" is not an acceptable reading);
* an **optional** configured limit (enterprise / compliance) fails LOUD and RESUMABLE
  before the call — it never silently aborts a turn and never pops a mid-task quota
  prompt.

What one row carries: wall-clock time, session, employee/scope, provider, model,
purpose (main/title/compaction/retry/resume/subagent), input/output/cache-read/
cache-write tokens, estimated cost (only when a price table is configured), outcome.
No prompt text, no model output, no credentials — metering must not become a second
copy of the conversation.

Storage: a dedicated SQLite file (``state_dir()/usage/ledger.sqlite3``), one append-only
row per call. It is deliberately NOT the session store, so metering can never mutate or
bloat conversation content. Override the location with ``$KDNWORK_USAGE_LEDGER``.

CLI (no GUI in this phase)::

    python -m coworker.usage summary --session <id>
    python -m coworker.usage summary --day 2026-09-18 --by purpose
    python -m coworker.usage summary --employee code --json
    python -m coworker.usage export --session <id> --format csv
    python -m coworker.usage limits
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import csv
import io
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence

__all__ = [
    "PURPOSE_MAIN",
    "PURPOSE_TITLE",
    "PURPOSE_COMPACTION",
    "PURPOSE_RETRY",
    "PURPOSE_RESUME",
    "PURPOSE_SUBAGENT",
    "PURPOSE_REVIEW",
    "PURPOSE_REFLECTION",
    "PURPOSE_UNSCOPED",
    "BUILTIN_PRICE_TABLE",
    "CallScope",
    "Price",
    "UsageCall",
    "UsageLedger",
    "UsageLimitExceeded",
    "UsageLimits",
    "current_scope",
    "default_ledger",
    "ledger_path",
    "load_price_table",
    "record_provider_call",
    "resolve_price",
    "scope",
    "use_scope",
]

# Purpose tags — the "用途" axis of the ledger. Values are stable identifiers (they are
# persisted); the CLI/report layer shows them verbatim so an operator can see which call
# path spent the tokens.
PURPOSE_MAIN = "main"
PURPOSE_TITLE = "title"
PURPOSE_COMPACTION = "compaction"
PURPOSE_RETRY = "retry"
PURPOSE_RESUME = "resume"
PURPOSE_SUBAGENT = "subagent"
# 阶段 11: the independent action-review model call (coworker.review). Its own tag so the
# extra call the review layer adds is visible in the ledger instead of hiding inside "main".
PURPOSE_REVIEW = "review"
# 阶段 12: the per-turn background reflection (coworker.growth.reflector). Optional and off by
# default, but when it is on, the call it adds is attributable on its own row.
PURPOSE_REFLECTION = "reflection"
# A call that reached the provider with no ambient scope (e.g. a helper that builds its
# own client). Recorded as-is — visible, never silently attributed to "main".
PURPOSE_UNSCOPED = "unscoped"
# The first-run "run locally" demo turn (`POST /v1/local-setup/demo`). It is a real model
# call on the user's machine, so it gets the same treatment as every other call path: its
# own tag on its own ledger row (audit fix 2026-09-19 P0-2 replaced the off-ledger direct
# provider call with the router).
PURPOSE_LOCAL_SETUP = "local_setup"

_ENV_LEDGER = "KDNWORK_USAGE_LEDGER"
_ENV_LIMIT_ENABLED = "KDNWORK_USAGE_LIMIT_ENABLED"
_ENV_LIMIT_TOKENS = "KDNWORK_USAGE_LIMIT_TOKENS"
_ENV_LIMIT_CALLS = "KDNWORK_USAGE_LIMIT_CALLS"
_ENV_LIMIT_WINDOW = "KDNWORK_USAGE_LIMIT_WINDOW"
_ENV_PRICING = "KDNWORK_USAGE_PRICING_FILE"
_ENV_PRICING_COWORKER = "COWORKER_PRICING_FILE"

_WINDOWS = ("day", "session", "employee", "total")
_GROUP_KEYS = ("session", "employee", "scope", "purpose", "provider", "model", "day")


# --------------------------------------------------------------------------- #
# call scope — who/why is spending, carried implicitly into the provider layer
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CallScope:
    """Attribution for the model call(s) made inside a ``with scope(...)`` block.

    Empty string means "unknown at this layer"; callers fill in what they know and the
    outer block's fields are inherited (``scope()`` merges, it does not replace).
    """

    session_id: str = ""
    employee: str = ""
    scope: str = ""
    purpose: str = ""
    extra: Mapping[str, Any] = field(default_factory=dict)

    def merged(self, **fields: Any) -> "CallScope":
        """Override only the fields the caller actually provided (None = inherit)."""
        current = {
            "session_id": self.session_id,
            "employee": self.employee,
            "scope": self.scope,
            "purpose": self.purpose,
        }
        for key, value in fields.items():
            if value is None:
                continue
            if key == "extra":
                merged_extra = dict(self.extra)
                merged_extra.update(value or {})
                current["extra"] = merged_extra  # type: ignore[assignment]
            elif key in current:
                current[key] = str(value)
        return CallScope(**current)  # type: ignore[arg-type]


_current_scope: contextvars.ContextVar[CallScope] = contextvars.ContextVar(
    "kdna_work_usage_scope", default=CallScope()
)


def current_scope() -> CallScope:
    """The ambient attribution for a provider call (empty when nobody tagged it)."""
    return _current_scope.get()


@contextlib.contextmanager
def scope(
    *,
    session_id: Optional[str] = None,
    employee: Optional[str] = None,
    scope: Optional[str] = None,
    purpose: Optional[str] = None,
    extra: Optional[Mapping[str, Any]] = None,
) -> Iterator[CallScope]:
    """Tag every provider call made inside the block. Merge-only, ``None`` = inherit.

    contextvars-based, so it survives ``asyncio.to_thread`` / ``run_in_executor`` (both
    copy the calling context into the worker thread), which is exactly where the engine's
    streaming producer and the compaction summarizer run.
    """
    merged = current_scope().merged(
        session_id=session_id, employee=employee, scope=scope, purpose=purpose, extra=extra
    )
    token = _current_scope.set(merged)
    try:
        yield merged
    finally:
        _current_scope.reset(token)


@contextlib.contextmanager
def use_scope(scope_info: CallScope) -> Iterator[CallScope]:
    """Install a COMPLETE scope (no merging). Used when a call site captured the scope
    on one side of a thread boundary (``run_in_executor``/``to_thread``) and must re-apply
    it deterministically on the other side."""
    token = _current_scope.set(scope_info)
    try:
        yield scope_info
    finally:
        _current_scope.reset(token)


# --------------------------------------------------------------------------- #
# cost estimation (only when a price table is configured — never invented)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Price:
    """USD per 1M tokens for one model."""

    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: Optional[float] = None
    cache_write_per_mtok: Optional[float] = None

    def __post_init__(self) -> None:
        import math

        for field_name in (
            "input_per_mtok",
            "output_per_mtok",
            "cache_read_per_mtok",
            "cache_write_per_mtok",
        ):
            val = getattr(self, field_name)
            if val is None:
                continue
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(f"invalid price rate for {field_name}: {val!r}")
            fval = float(val)
            if not math.isfinite(fval) or fval < 0.0:
                raise ValueError(f"price rate for {field_name} must be finite and >= 0: {val!r}")

    def cost_usd(
        self, *, input_tokens: int, output_tokens: int, cache_read: int, cache_write: int
    ) -> float:
        in_tok = max(0, int(input_tokens or 0))
        out_tok = max(0, int(output_tokens or 0))
        cr_tok = max(0, int(cache_read or 0))
        cw_tok = max(0, int(cache_write or 0))
        read = self.cache_read_per_mtok
        if read is None:
            read = self.input_per_mtok * 0.1  # vendor-conventional cache-read discount
        write = self.cache_write_per_mtok
        if write is None:
            write = self.input_per_mtok
        total = (
            in_tok * self.input_per_mtok
            + out_tok * self.output_per_mtok
            + cr_tok * read
            + cw_tok * write
        )
        return total / 1_000_000


#: Built-in reference price table (USD per 1M tokens) for mainstream cloud models so
#: per-turn and per-session USD budget circuit breakers work out of the box without
#: requiring an external pricing file. User-supplied pricing files (``COWORKER_PRICING_FILE``
#: or ``KDNWORK_USAGE_PRICING_FILE``) ALWAYS take highest precedence and override these
#: reference rates. Unknown / custom / local (``ollama:*``) models stay ``None`` so they
#: fall back to the conservative token ceiling instead of guessed costs.
BUILTIN_PRICE_TABLE: dict[str, Price] = {
    # -- Anthropic Claude ------------------------------------------------------
    "claude-fable-5": Price(15.0, 75.0, 1.5, 18.75),
    "claude-opus-4-8": Price(5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-6": Price(5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-5": Price(5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-1": Price(15.0, 75.0, 1.5, 18.75),
    "claude-opus-4": Price(15.0, 75.0, 1.5, 18.75),
    "claude-3-opus": Price(15.0, 75.0, 1.5, 18.75),
    "claude-opus": Price(15.0, 75.0, 1.5, 18.75),
    "claude-sonnet-4-6": Price(3.0, 15.0, 0.3, 3.75),
    "claude-sonnet-4-5": Price(3.0, 15.0, 0.3, 3.75),
    "claude-sonnet-4": Price(3.0, 15.0, 0.3, 3.75),
    "claude-3-7-sonnet": Price(3.0, 15.0, 0.3, 3.75),
    "claude-3-5-sonnet": Price(3.0, 15.0, 0.3, 3.75),
    "claude-3-sonnet": Price(3.0, 15.0, 0.3, 3.75),
    "claude-sonnet": Price(3.0, 15.0, 0.3, 3.75),
    "claude-haiku-4-5": Price(1.0, 5.0, 0.1, 1.25),
    "claude-3-5-haiku": Price(0.8, 4.0, 0.08, 1.0),
    "claude-3-haiku": Price(0.25, 1.25, 0.03, 0.3),
    "claude-haiku": Price(1.0, 5.0, 0.1, 1.25),
    # -- OpenAI GPT-4o / GPT-4.1 / GPT-5 / o1 / o3 / o4 -----------------------
    "gpt-4o-mini": Price(0.15, 0.6, 0.075),
    "gpt-4o": Price(2.5, 10.0, 1.25),
    "gpt-4.1-nano": Price(0.1, 0.4, 0.025),
    "gpt-4.1-mini": Price(0.4, 1.6, 0.1),
    "gpt-4.1": Price(2.0, 8.0, 0.5),
    "gpt-5-nano": Price(0.05, 0.4, 0.005),
    "gpt-5-mini": Price(0.25, 2.0, 0.025),
    "gpt-5-pro": Price(15.0, 120.0, 1.5),
    "gpt-5.6-sol": Price(1.25, 10.0, 0.125),
    "gpt-5.6-terra": Price(1.25, 10.0, 0.125),
    "gpt-5.6-luna": Price(0.25, 2.0, 0.025),
    "gpt-5.6": Price(1.25, 10.0, 0.125),
    "gpt-5.5": Price(1.25, 10.0, 0.125),
    "gpt-5": Price(1.25, 10.0, 0.125),
    "o1-mini": Price(1.1, 4.4, 0.55),
    "o1": Price(15.0, 60.0, 7.5),
    "o3-pro": Price(20.0, 80.0, 2.0),
    "o3-mini": Price(1.1, 4.4, 0.55),
    "o3": Price(2.0, 8.0, 0.5),
    "o4-mini": Price(1.1, 4.4, 0.275),
    "o4": Price(2.0, 8.0, 0.5),
    # -- DeepSeek --------------------------------------------------------------
    "deepseek-reasoner": Price(0.55, 2.19, 0.14),
    "deepseek-r1": Price(0.55, 2.19, 0.14),
    "deepseek-v4-pro": Price(0.55, 2.19, 0.14),
    "deepseek-v4-flash": Price(0.27, 1.1, 0.07),
    "deepseek-v3.2": Price(0.27, 1.1, 0.07),
    "deepseek-v3.1": Price(0.27, 1.1, 0.07),
    "deepseek-v3": Price(0.27, 1.1, 0.07),
    "deepseek-chat": Price(0.27, 1.1, 0.07),
    "deepseek-flash": Price(0.27, 1.1, 0.07),
    "deepseek": Price(0.27, 1.1, 0.07),
    # -- Kimi / Moonshot -------------------------------------------------------
    "kimi-k3": Price(0.6, 2.5, 0.15),
    "kimi-k2.7": Price(0.6, 2.5, 0.15),
    "kimi-k2.6": Price(0.6, 2.5, 0.15),
    "kimi-k2.5": Price(0.6, 2.5, 0.15),
    "kimi-k2": Price(0.6, 2.5, 0.15),
    "kimi": Price(0.6, 2.5, 0.15),
    "moonshot-v1-128k": Price(0.84, 0.84, 0.2),
    "moonshot-v1-32k": Price(0.34, 0.34, 0.08),
    "moonshot-v1-8k": Price(0.17, 0.17, 0.04),
    "moonshot-v1": Price(0.6, 2.5, 0.15),
    "moonshot": Price(0.6, 2.5, 0.15),
    # -- Qwen (Alibaba) --------------------------------------------------------
    "qwen3-max": Price(1.6, 6.4, 0.4),
    "qwen-max": Price(1.6, 6.4, 0.4),
    "qwen3-plus": Price(0.4, 1.2, 0.1),
    "qwen-plus": Price(0.4, 1.2, 0.1),
    "qwen3-coder": Price(0.4, 1.6, 0.1),
    "qwen-coder": Price(0.4, 1.6, 0.1),
    "qwen-turbo": Price(0.05, 0.2, 0.01),
    "qwen-flash": Price(0.05, 0.2, 0.01),
    "qwen3": Price(0.4, 1.2, 0.1),
    "qwen2.5": Price(0.4, 1.2, 0.1),
    "qwen2": Price(0.4, 1.2, 0.1),
    "qwq": Price(0.4, 1.2, 0.1),
    "qwen": Price(0.4, 1.2, 0.1),
    # -- GLM (Zhipu / Z AI) ----------------------------------------------------
    "glm-5.2": Price(0.6, 2.2, 0.15),
    "glm-5": Price(0.6, 2.2, 0.15),
    "glm-4.5-air": Price(0.15, 0.6, 0.04),
    "glm-4.5-flash": Price(0.05, 0.2, 0.01),
    "glm-4.5": Price(0.6, 2.2, 0.15),
    "glm-4-plus": Price(0.7, 0.7, 0.15),
    "glm-4-air": Price(0.15, 0.6, 0.04),
    "glm-4-flash": Price(0.05, 0.2, 0.01),
    "glm-4": Price(0.6, 2.2, 0.15),
    "glm": Price(0.6, 2.2, 0.15),
    # -- Google Gemini ---------------------------------------------------------
    # Developer API standard paid rates: https://aistudio.google.com/docs/pricing#gemini-4-hydrogen
    "gemini:gemini-4-hydrogen": Price(1.5, 7.5, 0.075),
    "gemini-3.1-pro": Price(1.25, 10.0, 0.3125),
    "gemini-2.5-pro": Price(1.25, 10.0, 0.3125),
    "gemini-2.0-pro": Price(1.25, 10.0, 0.3125),
    "gemini-1.5-pro": Price(1.25, 5.0, 0.3125),
    "gemini-pro": Price(1.25, 10.0, 0.3125),
    "gemini-3.6-flash": Price(0.3, 2.5, 0.075),
    "gemini-2.5-flash-lite": Price(0.1, 0.4, 0.025),
    "gemini-2.5-flash": Price(0.3, 2.5, 0.075),
    "gemini-2.0-flash-lite": Price(0.075, 0.3, 0.02),
    "gemini-2.0-flash": Price(0.1, 0.4, 0.025),
    "gemini-1.5-flash": Price(0.075, 0.3, 0.02),
    "gemini-flash": Price(0.3, 2.5, 0.075),
    # -- Other catalog vendors -------------------------------------------------
    "grok-4": Price(3.0, 15.0, 0.75),
    "grok-3": Price(3.0, 15.0, 0.75),
    "mistral-large": Price(2.0, 6.0, 0.5),
    "minimax-m2.5": Price(0.3, 1.2, 0.08),
    "minimax": Price(0.3, 1.2, 0.08),
}

_VENDOR_DOT_PREFIXES = (
    "anthropic.",
    "openai.",
    "google.",
    "deepseek.",
    "meta.",
    "mistral.",
    "amazon.",
    "moonshotai.",
    "qwen.",
    "zhipu.",
)


def _model_lookup_candidates(model: str) -> list[str]:
    """Normalized candidate names for ``model``, most specific first."""
    raw = str(model or "").strip().lower()
    if not raw:
        return []
    candidates: list[str] = [raw]

    def _add(item: str) -> None:
        item = item.strip()
        if item and item not in candidates:
            candidates.append(item)

    if ":" in raw:
        _add(raw.split(":", 1)[1])
    for cand in list(candidates):
        if "/" in cand:
            _add(cand.rsplit("/", 1)[-1])
    for cand in list(candidates):
        for prefix in _VENDOR_DOT_PREFIXES:
            if cand.startswith(prefix):
                _add(cand[len(prefix) :])
    return candidates


def _prefix_boundary_match(candidate: str, key: str) -> bool:
    if candidate == key:
        return True
    if not candidate.startswith(key):
        return False
    if key.endswith(("-", "_", ".", ":", "/")):
        return True
    next_char = candidate[len(key)]
    return next_char in "-_.:/@ "


def _lookup_in_table(
    model: str,
    table: Mapping[str, Price],
    *,
    allow_wildcard: bool = True,
) -> Optional[Price]:
    """Match ``model`` against ``table`` using exact, bare/reseller alias, longest
    boundary-safe prefix match, and optionally ``"*"`` wildcard."""
    if not table:
        return None
    candidates = _model_lookup_candidates(model)
    if not candidates:
        return table.get("*") if allow_wildcard else None
    lowered = {str(k).strip().lower(): v for k, v in table.items()}
    # 1. Exact match on any normalized candidate
    for cand in candidates:
        hit = lowered.get(cand)
        if hit is not None:
            return hit
    # 2. Longest boundary-safe prefix match across candidates
    best_key_len = -1
    best_price: Optional[Price] = None
    for cand in candidates:
        for key, price in lowered.items():
            if not key or key == "*":
                continue
            if len(key) > best_key_len and _prefix_boundary_match(cand, key):
                best_key_len = len(key)
                best_price = price
    if best_price is not None:
        return best_price
    if allow_wildcard:
        return lowered.get("*")
    return None


def _load_user_price_table(
    path: Optional[str | Path] = None, *, env: Optional[Mapping[str, str]] = None
) -> dict[str, Price]:
    """Read ONLY user-supplied pricing overrides (explicit ``path``, ``COWORKER_PRICING_FILE``,
    or ``KDNWORK_USAGE_PRICING_FILE``). Absent/unreadable ⇒ ``{}``."""
    env = env if env is not None else os.environ
    raw_path = str(
        path
        or env.get(_ENV_PRICING_COWORKER)
        or env.get(_ENV_PRICING)
        or ""
    ).strip()
    if not raw_path:
        return {}
    file_path = Path(raw_path).expanduser()
    if not file_path.is_file():
        return {}
    try:
        text = file_path.read_text(encoding="utf-8")
        data: Any
        if file_path.suffix.lower() == ".toml":
            try:
                import tomllib  # stdlib ≥ 3.11
            except ModuleNotFoundError:  # 3.10 floor
                import tomli as tomllib  # type: ignore[no-redef]
            data = tomllib.loads(text)
        else:
            data = json.loads(text)
    except Exception:  # noqa: BLE001 — a bad price file must never break a model call
        return {}
    table: dict[str, Price] = {}
    if isinstance(data, Mapping) and isinstance(data.get("prices"), Mapping):
        data = data["prices"]
    if not isinstance(data, Mapping):
        return {}
    import math

    for model_id, row in data.items():
        if not isinstance(row, Mapping):
            continue
        try:
            raw_in = row["input"]
            raw_out = row["output"]
            raw_cr = row.get("cache_read")
            raw_cw = row.get("cache_write")
            if any(isinstance(v, bool) for v in (raw_in, raw_out, raw_cr, raw_cw)):
                continue
            inp = float(raw_in)
            out = float(raw_out)
            cr = float(raw_cr) if raw_cr is not None else None
            cw = float(raw_cw) if raw_cw is not None else None
            rates = [inp, out]
            if cr is not None:
                rates.append(cr)
            if cw is not None:
                rates.append(cw)
            if any((not math.isfinite(r) or r < 0.0) for r in rates):
                continue
            table[str(model_id)] = Price(
                input_per_mtok=inp,
                output_per_mtok=out,
                cache_read_per_mtok=cr,
                cache_write_per_mtok=cw,
            )
        except (KeyError, TypeError, ValueError):
            continue
    return table


def load_price_table(
    path: Optional[str | Path] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    include_builtin: bool = True,
) -> dict[str, Price]:
    """Load effective price table (``BUILTIN_PRICE_TABLE`` + optional JSON/TOML overrides).

    Precedence: explicit ``path`` / ``COWORKER_PRICING_FILE`` / ``KDNWORK_USAGE_PRICING_FILE``
    overrides ``BUILTIN_PRICE_TABLE``. Shape:
    ``{"<model id>": {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75}}``
    (USD per 1M tokens; cache fields optional; ``"*"`` is a user fallback row).
    """
    user = _load_user_price_table(path=path, env=env)
    if not include_builtin:
        return user
    merged = dict(BUILTIN_PRICE_TABLE)
    merged.update(user)
    return merged


def resolve_price(
    model: str,
    *,
    path: Optional[str | Path] = None,
    env: Optional[Mapping[str, str]] = None,
    table: Optional[Mapping[str, Price]] = None,
    include_builtin: bool = True,
) -> Optional[Price]:
    """Resolve one model's :class:`Price`, with user pricing file always taking top priority.

    Local ``ollama:*`` models do not fall back to cloud API reference rates (they match only
    when explicitly listed in a user pricing file). Unknown/custom models return ``None``.
    """
    if table is not None:
        return _lookup_in_table(model, table, allow_wildcard=True)
    user = _load_user_price_table(path=path, env=env)
    if user:
        hit = _lookup_in_table(model, user, allow_wildcard=True)
        if hit is not None:
            return hit
    if not include_builtin:
        return None
    raw = str(model or "").strip().lower()
    if not raw or raw.startswith("ollama:"):
        return None
    return _lookup_in_table(raw, BUILTIN_PRICE_TABLE, allow_wildcard=False)


# --------------------------------------------------------------------------- #
# limits — OFF by default; when on: loud, resumable, never silent
# --------------------------------------------------------------------------- #


class UsageLimitExceeded(RuntimeError):
    """A configured usage limit was reached, checked BEFORE the model call."""

    def __init__(self, message: str, *, details: Optional[Mapping[str, Any]] = None) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = dict(details or {})


@dataclass(frozen=True)
class UsageLimits:
    """Optional ceiling. ``enabled=False`` (the default) means "meter, never gate"."""

    enabled: bool = False
    max_tokens: Optional[int] = None
    max_calls: Optional[int] = None
    window: str = "day"

    @property
    def active(self) -> bool:
        return bool(self.enabled and (self.max_tokens is not None or self.max_calls is not None))

    @classmethod
    def from_sources(
        self,
        *,
        env: Optional[Mapping[str, str]] = None,
        config_path: Optional[str | Path] = None,
    ) -> "UsageLimits":
        """Environment first, then the global ``config.toml`` ``[usage.limit]`` table.

        Both are optional; nothing here is required for metering to work.
        """
        env = env if env is not None else os.environ
        enabled: Optional[bool] = None
        max_tokens: Optional[int] = None
        max_calls: Optional[int] = None
        window: Optional[str] = None

        cfg = _read_limit_table(config_path)
        if cfg is not None:
            if isinstance(cfg.get("enabled"), bool):
                enabled = bool(cfg["enabled"])
            max_tokens = _as_positive_int(cfg.get("max_tokens"), max_tokens)
            max_calls = _as_positive_int(cfg.get("max_calls"), max_calls)
            if isinstance(cfg.get("window"), str) and cfg["window"].strip():
                window = cfg["window"].strip().lower()

        raw_enabled = str(env.get(_ENV_LIMIT_ENABLED) or "").strip().lower()
        if raw_enabled in ("1", "true", "yes", "on"):
            enabled = True
        elif raw_enabled in ("0", "false", "no", "off"):
            enabled = False
        max_tokens = _as_positive_int(env.get(_ENV_LIMIT_TOKENS), max_tokens)
        max_calls = _as_positive_int(env.get(_ENV_LIMIT_CALLS), max_calls)
        raw_window = str(env.get(_ENV_LIMIT_WINDOW) or "").strip().lower()
        if raw_window:
            window = raw_window

        resolved_window = window or "day"
        if resolved_window not in _WINDOWS:
            resolved_window = "day"
        # A number without an explicit switch still means "on" — a configured ceiling
        # that silently did nothing would be the worst of both worlds.
        if enabled is None:
            enabled = max_tokens is not None or max_calls is not None
        return UsageLimits(
            enabled=bool(enabled),
            max_tokens=max_tokens,
            max_calls=max_calls,
            window=resolved_window,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "max_tokens": self.max_tokens,
            "max_calls": self.max_calls,
            "window": self.window,
            "active": self.active,
        }


def _as_positive_int(value: Any, fallback: Optional[int]) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return fallback
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _read_limit_table(config_path: Optional[str | Path]) -> Optional[Mapping[str, Any]]:
    """``[usage.limit]`` from the global config TOML. Missing/unreadable ⇒ None.

    Read directly (not through ``config.load_config``) so the metering module stays a
    leaf: it must not pull the whole configuration surface into every provider call.
    """
    path = Path(config_path).expanduser() if config_path else _global_config_path()
    if path is None or not path.is_file():
        return None
    try:
        try:
            import tomllib
        except ModuleNotFoundError:  # 3.10 floor
            import tomli as tomllib  # type: ignore[no-redef]
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    usage = data.get("usage") if isinstance(data, Mapping) else None
    limit = usage.get("limit") if isinstance(usage, Mapping) else None
    return limit if isinstance(limit, Mapping) else None


def _global_config_path() -> Optional[Path]:
    try:
        from .secrets import state_dir

        return state_dir() / "config.toml"
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# ledger
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class UsageCall:
    """One metered model call. ``None`` token fields mean UNKNOWN, not zero."""

    ts: float
    call_id: str
    day: str
    session_id: str = ""
    employee: str = ""
    scope: str = ""
    purpose: str = ""
    provider: str = ""
    model: str = ""
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    cache_write_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    usage_known: bool = False
    outcome: str = "ok"
    latency_ms: Optional[int] = None
    streamed: bool = False

    @property
    def total_tokens(self) -> Optional[int]:
        if not self.usage_known:
            return None
        return (
            (self.input_tokens or 0)
            + (self.output_tokens or 0)
            + (self.cache_read_tokens or 0)
            + (self.cache_write_tokens or 0)
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "at": _iso(self.ts),
            "call_id": self.call_id,
            "day": self.day,
            "session_id": self.session_id,
            "employee": self.employee,
            "scope": self.scope,
            "purpose": self.purpose,
            "provider": self.provider,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": self.cost_usd,
            "usage_known": self.usage_known,
            "outcome": self.outcome,
            "latency_ms": self.latency_ms,
            "streamed": self.streamed,
        }


_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT NOT NULL,
    ts REAL NOT NULL,
    day TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    employee TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_tokens INTEGER,
    cost_usd REAL,
    usage_known INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT 'ok',
    latency_ms INTEGER,
    streamed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS usage_calls_day ON usage_calls (day);
CREATE INDEX IF NOT EXISTS usage_calls_session ON usage_calls (session_id);
CREATE INDEX IF NOT EXISTS usage_calls_employee ON usage_calls (employee);
"""

_COLUMNS = (
    "call_id",
    "ts",
    "day",
    "session_id",
    "employee",
    "scope",
    "purpose",
    "provider",
    "model",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cost_usd",
    "usage_known",
    "outcome",
    "latency_ms",
    "streamed",
)


class UsageLedger:
    """Append-only call ledger + read-side summaries/exports.

    Every write opens its own short-lived connection (WAL), so providers called from
    engine threads, the async loop, or a sidecar process can all write safely. Metering
    failures are swallowed by the callers — accounting must never break a task.
    """

    def __init__(
        self,
        path: Optional[str | Path] = None,
        *,
        limits: Optional[UsageLimits] = None,
        price_table: Optional[Mapping[str, Price]] = None,
    ) -> None:
        self.path = Path(path).expanduser() if path else ledger_path()
        self._limits = limits if limits is not None else UsageLimits.from_sources()
        if price_table is not None:
            self._user_prices: dict[str, Price] = dict(price_table)
            self._use_builtin = False
            self._prices = dict(price_table)
        else:
            self._user_prices = _load_user_price_table()
            self._use_builtin = True
            self._prices = {**BUILTIN_PRICE_TABLE, **self._user_prices}
        self._lock = threading.Lock()
        self._ready = False

    # -- limits --------------------------------------------------------------- #
    def limits(self) -> UsageLimits:
        return self._limits

    def set_limits(self, limits: UsageLimits) -> UsageLimits:
        self._limits = limits
        return self._limits

    def set_price_table(self, table: Mapping[str, Price]) -> None:
        self._user_prices = dict(table)
        self._use_builtin = False
        self._prices = dict(table)

    # -- write side ----------------------------------------------------------- #
    def record(
        self,
        *,
        provider: str,
        model: str,
        scope_info: Optional[CallScope] = None,
        purpose: Optional[str] = None,
        session_id: Optional[str] = None,
        employee: Optional[str] = None,
        scope_name: Optional[str] = None,
        usage: Optional[Any] = None,
        outcome: str = "ok",
        latency_ms: Optional[int] = None,
        streamed: bool = False,
        ts: Optional[float] = None,
        call_id: Optional[str] = None,
    ) -> UsageCall:
        """Append one row. ``usage`` is a ``TokenUsage``-shaped object or ``None``.

        ``None`` means the provider did not report usage → the row is stored with NULL
        token columns and ``usage_known = False`` so summaries can show it as unknown.
        """
        ambient = scope_info if scope_info is not None else current_scope()
        stamp = float(ts if ts is not None else time.time())
        call = UsageCall(
            ts=stamp,
            # Host correlation only; the model column remains the requested model.
            call_id=call_id if call_id is not None else uuid.uuid4().hex,
            day=_local_day(stamp),
            session_id=session_id if session_id is not None else ambient.session_id,
            employee=employee if employee is not None else ambient.employee,
            scope=scope_name if scope_name is not None else ambient.scope,
            purpose=(purpose if purpose is not None else ambient.purpose) or PURPOSE_UNSCOPED,
            provider=provider or "",
            model=model or "",
            outcome=outcome,
            latency_ms=latency_ms,
            streamed=streamed,
            **_usage_fields(usage),
        )
        if call.usage_known:
            call = replace(call, cost_usd=self._estimate_cost(call))
        self._insert(call)
        return call

    def _estimate_cost(self, call: UsageCall) -> Optional[float]:
        price: Optional[Price] = None
        if self._user_prices:
            price = _lookup_in_table(call.model, self._user_prices, allow_wildcard=True)
        if price is None and self._use_builtin:
            raw = str(call.model or "").strip().lower()
            if raw and not raw.startswith("ollama:"):
                price = _lookup_in_table(raw, BUILTIN_PRICE_TABLE, allow_wildcard=False)
        if price is None:
            return None
        return price.cost_usd(
            input_tokens=call.input_tokens or 0,
            output_tokens=call.output_tokens or 0,
            cache_read=call.cache_read_tokens or 0,
            cache_write=call.cache_write_tokens or 0,
        )

    def _insert(self, call: UsageCall) -> None:
        row = {
            "call_id": call.call_id,
            "ts": call.ts,
            "day": call.day,
            "session_id": call.session_id,
            "employee": call.employee,
            "scope": call.scope,
            "purpose": call.purpose,
            "provider": call.provider,
            "model": call.model,
            "input_tokens": call.input_tokens,
            "output_tokens": call.output_tokens,
            "cache_read_tokens": call.cache_read_tokens,
            "cache_write_tokens": call.cache_write_tokens,
            "cost_usd": call.cost_usd,
            "usage_known": 1 if call.usage_known else 0,
            "outcome": call.outcome,
            "latency_ms": call.latency_ms,
            "streamed": 1 if call.streamed else 0,
        }
        placeholders = ", ".join("?" for _ in _COLUMNS)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    f"INSERT INTO usage_calls ({', '.join(_COLUMNS)}) VALUES ({placeholders})",
                    [row[name] for name in _COLUMNS],
                )
                conn.commit()
            finally:
                conn.close()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        if not self._ready:
            conn.executescript(_SCHEMA)
            conn.commit()
            self._ready = True
        return conn

    # -- gate ----------------------------------------------------------------- #
    def enforce(self, *, limits: Optional[UsageLimits] = None, scope_info: Optional[CallScope] = None) -> None:
        """Raise ``UsageLimitExceeded`` when the configured ceiling is already reached.

        Called BEFORE the provider call, so a blocked attempt spends nothing and the
        turn's state is untouched — the defined "resumable failure" behaviour.
        """
        limits = limits if limits is not None else self._limits
        if not limits.active:
            return
        ambient = scope_info if scope_info is not None else current_scope()
        # One window = one filter dimension. Empty identifiers are the unscoped bucket,
        # not "everything"; the day/total windows are deliberately account-wide.
        totals = self.totals(
            session_id=(ambient.session_id or "") if limits.window == "session" else None,
            employee=(ambient.employee or "") if limits.window == "employee" else None,
            day=_local_day(time.time()) if limits.window == "day" else None,
        )
        breaches: list[str] = []
        if limits.max_calls is not None and totals["calls"] >= limits.max_calls:
            breaches.append(f"calls {totals['calls']} ≥ max_calls {limits.max_calls}")
        if limits.max_tokens is not None and totals["total_tokens"] >= limits.max_tokens:
            breaches.append(
                f"known tokens {totals['total_tokens']} ≥ max_tokens {limits.max_tokens}"
            )
        if not breaches:
            return
        raise UsageLimitExceeded(
            _limit_message(limits, totals, breaches, self.path),
            details={
                "window": limits.window,
                "limits": limits.as_dict(),
                "totals": totals,
                "ledger": str(self.path),
            },
        )

    # -- read side ------------------------------------------------------------ #
    def rows(
        self,
        *,
        session_id: Optional[str] = None,
        employee: Optional[str] = None,
        day: Optional[str] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
        purpose: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        where, params = _where(
            session_id=session_id, employee=employee, day=day, since=since, until=until,
            purpose=purpose,
        )
        sql = f"SELECT * FROM usage_calls{where} ORDER BY ts ASC, id ASC"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        if not self.path.is_file():
            return []
        conn = self._connect()
        try:
            return [_enrich_row(dict(r)) for r in conn.execute(sql, params).fetchall()]
        except sqlite3.DatabaseError:
            return []
        finally:
            conn.close()

    def totals(
        self,
        *,
        session_id: Optional[str] = None,
        employee: Optional[str] = None,
        day: Optional[str] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
        purpose: Optional[str] = None,
        window: Optional[str] = None,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """Aggregate row(s). Unknown-usage calls are counted separately — never as 0."""
        day = _window_day(window, day, now)
        return _aggregate(
            self.rows(
                session_id=session_id,
                employee=employee,
                day=day,
                since=since,
                until=until,
                purpose=purpose,
            )
        )

    def summary(
        self,
        *,
        session_id: Optional[str] = None,
        employee: Optional[str] = None,
        day: Optional[str] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
        purpose: Optional[str] = None,
        window: Optional[str] = None,
        group_by: Optional[str] = None,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """Totals for a window, optionally grouped by session/employee/purpose/…"""
        day = _window_day(window, day, now)
        rows = self.rows(
            session_id=session_id,
            employee=employee,
            day=day,
            since=since,
            until=until,
            purpose=purpose,
        )
        result: dict[str, Any] = {
            "generated_at": _iso(time.time()),
            "ledger": str(self.path),
            "window": {
                "kind": window or ("day" if day else "filtered"),
                "day": day,
                "session_id": session_id,
                "employee": employee,
                "purpose": purpose,
            },
            "limits": self._limits.as_dict(),
            "totals": _aggregate(rows),
            "groups": [],
        }
        if group_by:
            key = group_by if group_by in _GROUP_KEYS else "day"
            buckets: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                buckets.setdefault(str(row.get(key) or "(none)"), []).append(row)
            result["group_by"] = key
            result["groups"] = [
                {"key": bucket, "totals": _aggregate(members)}
                for bucket, members in sorted(buckets.items())
            ]
        return result

    def export(
        self,
        *,
        fmt: str = "json",
        session_id: Optional[str] = None,
        employee: Optional[str] = None,
        day: Optional[str] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
        purpose: Optional[str] = None,
    ) -> str:
        """Row-level export (``json`` | ``csv``) for the same filters as ``rows``."""
        rows = self.rows(
            session_id=session_id, employee=employee, day=day, since=since, until=until,
            purpose=purpose,
        )
        records = [_row_as_call(row).as_dict() for row in rows]
        if fmt == "csv":
            buffer = io.StringIO()
            fieldnames = list(records[0].keys()) if records else [
                "ts", "at", "call_id", "day", "session_id", "employee", "scope", "purpose",
                "provider", "model", "input_tokens", "output_tokens", "cache_read_tokens",
                "cache_write_tokens", "total_tokens", "cost_usd", "usage_known", "outcome",
                "latency_ms", "streamed",
            ]
            writer = csv.DictWriter(buffer, fieldnames=fieldnames)
            writer.writeheader()
            for record in records:
                writer.writerow(record)
            return buffer.getvalue()
        return json.dumps(records, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------- #
# module-level plumbing used by the provider layer
# --------------------------------------------------------------------------- #


_ledgers: dict[str, UsageLedger] = {}
_ledgers_lock = threading.Lock()


def ledger_path() -> Path:
    explicit = str(os.environ.get(_ENV_LEDGER) or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    base = _global_state_dir()
    return base / "usage" / "ledger.sqlite3"


def _global_state_dir() -> Path:
    try:
        from .secrets import state_dir

        return state_dir()
    except Exception:  # noqa: BLE001 — fall back to the documented default base space
        explicit = os.environ.get("COWORKER_STATE_DIR")
        if explicit:
            return Path(explicit).expanduser()
        return Path.home() / ".kdnawork" / "state"


def default_ledger() -> UsageLedger:
    """The process-wide ledger for the currently resolved state dir (test-isolatable)."""
    path = ledger_path()
    key = str(path)
    with _ledgers_lock:
        ledger = _ledgers.get(key)
        if ledger is None:
            ledger = UsageLedger(path)
            _ledgers[key] = ledger
        return ledger


def record_provider_call(
    *,
    provider: str,
    model: str,
    usage: Optional[Any],
    scope_info: Optional[CallScope] = None,
    outcome: str = "ok",
    latency_ms: Optional[int] = None,
    streamed: bool = False,
    ledger: Optional[UsageLedger] = None,
    call_id: Optional[str] = None,
) -> Optional[UsageCall]:
    """Best-effort meter write used by ``ProviderRouter`` after a call. Never raises.

    The limit gate is a separate, eager call (``check_limits``) made BEFORE the
    provider call, so a blocked attempt never reaches the model.
    """
    try:
        target = ledger or default_ledger()
        return target.record(
            provider=provider,
            model=model,
            usage=usage,
            scope_info=scope_info,
            outcome=outcome,
            latency_ms=latency_ms,
            streamed=streamed,
            call_id=call_id,
        )
    except Exception:  # noqa: BLE001 — metering must never break a model call
        return None


def check_limits(ledger: Optional[UsageLedger] = None, *, scope_info: Optional[CallScope] = None) -> None:
    """Raise ``UsageLimitExceeded`` when the configured ceiling is reached (best-effort
    on the ledger side: a broken ledger means "no gate", matching 'default off')."""
    try:
        (ledger or default_ledger()).enforce(scope_info=scope_info)
    except UsageLimitExceeded:
        raise
    except Exception:  # noqa: BLE001
        return


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _usage_fields(usage: Optional[Any]) -> dict[str, Any]:
    """Pull the four normalized counters off a provider ``TokenUsage`` (or None)."""
    if usage is None:
        return {
            "usage_known": False,
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
            "cache_write_tokens": None,
        }
    def _int(name: str) -> int:
        try:
            return max(0, int(getattr(usage, name, 0) or 0))
        except (TypeError, ValueError):
            return 0

    return {
        "usage_known": True,
        "input_tokens": _int("input"),
        "output_tokens": _int("output"),
        "cache_read_tokens": _int("cache_read"),
        "cache_write_tokens": _int("cache_write"),
    }


def _local_day(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _row_as_call(row: Mapping[str, Any]) -> UsageCall:
    return UsageCall(
        ts=float(row.get("ts") or 0.0),
        call_id=str(row.get("call_id") or ""),
        day=str(row.get("day") or ""),
        session_id=str(row.get("session_id") or ""),
        employee=str(row.get("employee") or ""),
        scope=str(row.get("scope") or ""),
        purpose=str(row.get("purpose") or ""),
        provider=str(row.get("provider") or ""),
        model=str(row.get("model") or ""),
        input_tokens=_opt_int(row.get("input_tokens")),
        output_tokens=_opt_int(row.get("output_tokens")),
        cache_read_tokens=_opt_int(row.get("cache_read_tokens")),
        cache_write_tokens=_opt_int(row.get("cache_write_tokens")),
        cost_usd=(None if row.get("cost_usd") is None else float(row["cost_usd"])),
        usage_known=bool(row.get("usage_known")),
        outcome=str(row.get("outcome") or "ok"),
        latency_ms=_opt_int(row.get("latency_ms")),
        streamed=bool(row.get("streamed")),
    )


def _enrich_row(row: dict[str, Any]) -> dict[str, Any]:
    """Add the derived read-side fields the raw table doesn't store."""
    call = _row_as_call(row)
    row["at"] = _iso(call.ts)
    row["total_tokens"] = call.total_tokens
    return row


def _opt_int(value: Any) -> Optional[int]:
    return None if value is None else int(value)


def _aggregate(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    calls = 0
    known = 0
    unknown = 0
    failed = 0
    tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    cost = 0.0
    cost_known = False
    by_purpose: dict[str, int] = {}
    for row in rows:
        calls += 1
        purpose = str(row.get("purpose") or PURPOSE_UNSCOPED)
        by_purpose[purpose] = by_purpose.get(purpose, 0) + 1
        # "closed_early" is a real, counted call whose usage never arrived (Stop) — it is
        # not a failure, and its tokens stay unknown.
        if str(row.get("outcome") or "ok") == "error":
            failed += 1
        if row.get("usage_known"):
            known += 1
            tokens["input"] += int(row.get("input_tokens") or 0)
            tokens["output"] += int(row.get("output_tokens") or 0)
            tokens["cache_read"] += int(row.get("cache_read_tokens") or 0)
            tokens["cache_write"] += int(row.get("cache_write_tokens") or 0)
            if row.get("cost_usd") is not None:
                cost += float(row["cost_usd"])
                cost_known = True
        else:
            unknown += 1
    total = sum(tokens.values())
    return {
        "calls": calls,
        "known_calls": known,
        # Separate on purpose: a call with no provider-reported usage is NOT free, and
        # must not be folded into the token sums as 0.
        "unknown_calls": unknown,
        "failed_calls": failed,
        "input_tokens": tokens["input"],
        "output_tokens": tokens["output"],
        "cache_read_tokens": tokens["cache_read"],
        "cache_write_tokens": tokens["cache_write"],
        "total_tokens": total,
        "tokens_exclude_unknown_calls": unknown > 0,
        "cost_usd": (round(cost, 6) if cost_known else None),
        "cost_known": cost_known,
        "by_purpose": by_purpose,
    }


def _where(
    *,
    session_id: Optional[str] = None,
    employee: Optional[str] = None,
    day: Optional[str] = None,
    since: Optional[float] = None,
    until: Optional[float] = None,
    purpose: Optional[str] = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if session_id is not None:
        clauses.append("session_id = ?")
        params.append(session_id)
    if employee is not None:
        clauses.append("employee = ?")
        params.append(employee)
    if day is not None:
        clauses.append("day = ?")
        params.append(day)
    if since is not None:
        clauses.append("ts >= ?")
        params.append(float(since))
    if until is not None:
        clauses.append("ts < ?")
        params.append(float(until))
    if purpose is not None:
        clauses.append("purpose = ?")
        params.append(purpose)
    return (f" WHERE {' AND '.join(clauses)}" if clauses else ""), params


def _window_day(window: Optional[str], day: Optional[str], now: Optional[float]) -> Optional[str]:
    """The ``day`` window means the local calendar day; every other window is defined by
    its own filter (session / employee / no filter at all)."""
    if day is not None:
        return day
    if window == "day":
        return _local_day(now if now is not None else time.time())
    return None


def _limit_message(
    limits: UsageLimits, totals: Mapping[str, Any], breaches: Sequence[str], path: Path
) -> str:
    joined = "; ".join(breaches)
    return (
        f"Configured usage limit reached for window '{limits.window}': {joined}. "
        "This is a budget gate you configured (metering itself never stops a task), "
        "and it is checked BEFORE the model call: no model call was made, no tokens "
        "were spent, and nothing was silently dropped or half-run. "
        f"Accounting so far — calls {totals['calls']}, known tokens "
        f"{totals['total_tokens']}, calls without provider-reported usage "
        f"{totals['unknown_calls']} (unknown calls are never counted as 0 tokens). "
        "Resume path: raise or clear the limit (env KDNWORK_USAGE_LIMIT_TOKENS / "
        "KDNWORK_USAGE_LIMIT_CALLS / KDNWORK_USAGE_LIMIT_ENABLED=0, or "
        "SessionManager.set_usage_limits(enabled=False)), then re-send the message or "
        "press Retry — the session keeps its state and the task continues where it "
        f"stopped. Ledger: {path}"
    )


# --------------------------------------------------------------------------- #
# CLI (this phase's query/export surface; the GUI is out of scope)
# --------------------------------------------------------------------------- #


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m coworker.usage",
        description="kdnawork model-call metering: per-session / daily / per-employee summary and export.",
    )
    parser.add_argument("--ledger", default=None, help="ledger sqlite path (default: state dir)")
    sub = parser.add_subparsers(dest="command")

    summary = sub.add_parser("summary", help="token/call totals, unknown calls shown separately")
    _add_filters(summary)
    summary.add_argument("--day", default=None, help="local date YYYY-MM-DD")
    summary.add_argument("--session", dest="session_id", default=None)
    summary.add_argument("--employee", default=None)
    summary.add_argument("--today", action="store_true", help="local-calendar-day window")
    summary.add_argument("--by", default=None, choices=list(_GROUP_KEYS))
    summary.add_argument("--json", action="store_true")

    export = sub.add_parser("export", help="row-level export (json/csv)")
    _add_filters(export)
    export.add_argument("--day", default=None)
    export.add_argument("--session", dest="session_id", default=None)
    export.add_argument("--employee", default=None)
    export.add_argument("--format", default="json", choices=["json", "csv"])

    limits = sub.add_parser("limits", help="show the configured (default: disabled) ceiling")
    limits.add_argument("--json", action="store_true")
    return parser


def _add_filters(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--purpose", default=None)
    parser.add_argument("--since", type=float, default=None, help="epoch seconds (inclusive)")
    parser.add_argument("--until", type=float, default=None, help="epoch seconds (exclusive)")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    ledger = UsageLedger(args.ledger) if getattr(args, "ledger", None) else default_ledger()
    command = args.command or "summary"
    if command == "limits":
        payload = {"ledger": str(ledger.path), "limits": ledger.limits().as_dict()}
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            limits = ledger.limits()
            state = "ON" if limits.active else "off (default: metering only, no ceiling)"
            print(f"usage limit: {state}")
            if limits.active:
                print(f"  window: {limits.window}")
                print(f"  max_tokens: {limits.max_tokens}")
                print(f"  max_calls: {limits.max_calls}")
            print(f"  ledger: {ledger.path}")
        return 0
    if command == "export":
        text = ledger.export(
            fmt=args.format,
            session_id=args.session_id,
            employee=args.employee,
            day=args.day,
            since=args.since,
            until=args.until,
            purpose=args.purpose,
        )
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        return 0

    summary = ledger.summary(
        session_id=args.session_id,
        employee=args.employee,
        day=args.day,
        since=args.since,
        until=args.until,
        purpose=args.purpose,
        window="day" if args.today else None,
        group_by=args.by,
    )
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
        return 0
    totals = summary["totals"]
    scope = args.session_id or args.employee or (args.day or ("today" if args.today else "all"))
    print(f"model calls for {scope}: {totals['calls']} (failed: {totals['failed_calls']})")
    if totals["unknown_calls"]:
        print(
            f"  calls without provider-reported usage: {totals['unknown_calls']} "
            "(UNKNOWN — not counted as 0 tokens)"
        )
    print(
        "  tokens: "
        f"in {totals['input_tokens']} / out {totals['output_tokens']} / "
        f"cache-read {totals['cache_read_tokens']} / cache-write {totals['cache_write_tokens']}"
        f" — total {totals['total_tokens']}"
    )
    print(
        "  estimated cost: "
        + (f"${totals['cost_usd']:.4f}" if totals["cost_known"] else "unknown (no price table configured)")
    )
    if totals["by_purpose"]:
        print("  by purpose: " + ", ".join(f"{k}={v}" for k, v in sorted(totals["by_purpose"].items())))
    for group in summary.get("groups") or []:
        print(f"  [{summary['group_by']}={group['key']}] calls={group['totals']['calls']} tokens={group['totals']['total_tokens']}")
    return 0


if __name__ == "__main__":  # pragma: no cover — exercised via subprocess in the evidence run
    raise SystemExit(main())
