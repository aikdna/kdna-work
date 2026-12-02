"""Lead/Worker automatic dual-model routing (Wave E · Pillar E2).

Deterministic, fail-closed model routing inspired by Block Goose's Lead/Worker
architecture:

* **Lead model** handles initial planning (``iteration == 1``), KDNA judgment
  reasoning, final synthesis / steering / post-compaction turns, error recovery
  (previous tool or model or format failure), and post-write / post-execution
  verification.
* **Worker model** handles intermediate pure read-only / retrieval / extraction
  steps when every tool call in the preceding step is in
  :data:`WORKER_ELIGIBLE_READ_TOOLS` and succeeded (``status == "ok"``).
* **Explicit fallback (never silent degradation)**: if a Worker provider call
  raises an exception, the engine falls back to the Lead model once and records
  the fallback in :class:`TurnRoutingStats`.
* **Default OFF**: ``DualModelConfig.enabled`` defaults to ``False`` so
  single-model sessions stay byte-identical until opted in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Callable, Mapping, Optional, Sequence

ROLE_LEAD = "lead"
ROLE_WORKER = "worker"

#: Per-turn safety caps for empty-Worker retries and tool-less Worker final-answer handbacks.
MAX_WORKER_EMPTY_FALLBACKS = 1
MAX_WORKER_FINAL_HANDBACKS = 1

#: Pure read-only / retrieval / extraction tools whose successful completion
#: allows the following intermediate step to route to the Worker model.
WORKER_ELIGIBLE_READ_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "read_file_lines",
        "list_files",
        "list_directories",
        "grep",
        "glob",
        "web_search",
        "web_fetch",
        "read_xlsx",
        "search_tools",
        "read_tool_output",
        "find_symbol",
        "search_capabilities",
        "describe_capability",
        "current_time",
    }
)

_KDNA_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "personal_memory_save",
        "personal_memory_forget",
        "personal_memory_list",
        "remember",
    }
)


def _caps_support_tool_calling(caps: Any) -> bool:
    """Inspect a capability descriptor (``ModelCapabilities`` or stub) for tool-calling support."""
    if caps is None:
        return False
    if isinstance(caps, bool):
        return caps
    if isinstance(caps, Mapping):
        has_tc = "tool_calling" in caps
        has_tools = "tools" in caps
        if has_tc and has_tools:
            return bool(caps["tool_calling"]) and bool(caps["tools"])
        if has_tc:
            return bool(caps["tool_calling"])
        if has_tools:
            return bool(caps["tools"])
        return False
    has_tc = hasattr(caps, "tool_calling")
    has_tools = hasattr(caps, "tools")
    if has_tc and has_tools:
        return bool(getattr(caps, "tool_calling")) and bool(getattr(caps, "tools"))
    if has_tc:
        return bool(getattr(caps, "tool_calling"))
    if has_tools:
        return bool(getattr(caps, "tools"))
    return False


def model_supports_tool_calling(
    model: str,
    *,
    provider: Any = None,
    capabilities_lookup: Optional[Callable[[str], Any]] = None,
) -> bool:
    """Return True iff ``model`` advertises tool-calling support (fail-closed on errors)."""
    clean = str(model or "").strip()
    if not clean:
        return False
    if callable(capabilities_lookup):
        try:
            return _caps_support_tool_calling(capabilities_lookup(clean))
        except NotImplementedError:
            pass
        except Exception:  # noqa: BLE001 — unprobeable worker fails closed to Lead
            return False
    if provider is not None:
        probe = getattr(provider, "capabilities", None)
        if callable(probe):
            try:
                return _caps_support_tool_calling(probe(clean))
            except NotImplementedError:
                pass
            except Exception:  # noqa: BLE001 — unprobeable worker fails closed to Lead
                return False
    try:
        from .capabilities import capabilities_for

        return _caps_support_tool_calling(capabilities_for(clean))
    except Exception:  # noqa: BLE001
        return False


def is_empty_worker_turn(
    turn: Any,
    *,
    streamed: Sequence[str] = (),
    streamed_reasoning: Sequence[str] = (),
) -> bool:
    """Whether a Worker provider result produced neither tool calls nor non-empty text."""
    has_streamed = bool("".join(str(s or "") for s in streamed).strip())
    has_reasoning = bool("".join(str(s or "") for s in streamed_reasoning).strip())
    if turn is None:
        return not has_streamed and not has_reasoning
    has_tools = bool(getattr(turn, "tool_calls", None))
    has_text = bool(str(getattr(turn, "text", None) or "").strip())
    return not has_tools and not has_text and not has_streamed


def is_kdna_judgment_tool(name: str) -> bool:
    """Whether ``name`` is a KDNA judgment or personal-preference judgment tool."""
    clean = str(name or "").strip().lower()
    if not clean:
        return False
    return clean.startswith("kdna_") or clean in _KDNA_TOOL_NAMES


def _nonneg_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(num) or num <= 0.0:
        return 0
    return int(num)


def _usage_cost(usage: Any, price: Any) -> Optional[float]:
    """Compute USD cost for one call from ``usage`` and ``price``; None when unknown."""
    if usage is None:
        return 0.0
    if price is None:
        return None
    try:
        delta = float(
            price.cost_usd(
                input_tokens=_nonneg_int(getattr(usage, "input", 0)),
                output_tokens=_nonneg_int(getattr(usage, "output", 0)),
                cache_read=_nonneg_int(getattr(usage, "cache_read", 0)),
                cache_write=_nonneg_int(getattr(usage, "cache_write", 0)),
            )
        )
    except Exception:  # noqa: BLE001 — broken price object means unknown cost
        return None
    if not math.isfinite(delta) or delta < 0.0:
        return None
    return delta


@dataclass
class DualModelConfig:
    """User configuration for Lead/Worker dual-model routing."""

    enabled: bool = False
    lead_model: str = ""
    worker_model: str = ""
    max_consecutive_worker_calls: int = 0

    def __post_init__(self) -> None:
        self.enabled = bool(self.enabled)
        self.lead_model = str(self.lead_model or "").strip()
        self.worker_model = str(self.worker_model or "").strip()
        self.max_consecutive_worker_calls = _nonneg_int(self.max_consecutive_worker_calls)

    def resolve_lead(self, primary_model: str) -> str:
        """Effective Lead model: explicit ``lead_model`` or session ``primary_model``."""
        return self.lead_model or str(primary_model or "").strip()

    def resolve_worker(self) -> str:
        """Configured Worker model (empty string when unset)."""
        return self.worker_model

    def is_active(self, primary_model: str) -> bool:
        """True only when enabled with a distinct non-empty Worker model."""
        lead = self.resolve_lead(primary_model)
        worker = self.resolve_worker()
        return bool(self.enabled and lead and worker and worker != lead)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "lead_model": self.lead_model,
            "worker_model": self.worker_model,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> "DualModelConfig":
        if not isinstance(data, Mapping):
            return cls()
        enabled = (
            bool(data["enabled"])
            if "enabled" in data
            else bool(data.get("dual_model_routing", False))
        )
        return cls(
            enabled=enabled,
            lead_model=str(data.get("lead_model") or "").strip(),
            worker_model=str(data.get("worker_model") or "").strip(),
            max_consecutive_worker_calls=_nonneg_int(
                data.get("max_consecutive_worker_calls", 0)
            ),
        )


@dataclass(frozen=True)
class RoutingDecision:
    """Deterministic model selection for a single provider call."""

    model: str
    role: str
    reason: str
    fallback_model: Optional[str] = None


@dataclass
class TurnRoutingStats:
    """Per-turn Lead/Worker call and savings telemetry."""

    enabled: bool = False
    lead_model: str = ""
    worker_model: str = ""
    lead_calls: int = 0
    worker_calls: int = 0
    worker_fallbacks: int = 0
    worker_empty_fallbacks: int = 0
    worker_final_handbacks: int = 0
    actual_cost_usd: float = 0.0
    lead_baseline_cost_usd: float = 0.0
    estimated_savings_usd: float = 0.0
    actual_cost_known: bool = True
    savings_known: bool = True
    decisions: list[dict[str, Any]] = field(default_factory=list)
    fallback_events: list[dict[str, Any]] = field(default_factory=list)

    def record_worker_empty_fallback(
        self,
        *,
        iteration: int,
        worker_model: str,
        fallback_model: str,
        reason: str = "worker_empty_response",
        count_as_fallback: bool = False,
    ) -> dict[str, Any]:
        """Record an explicit Worker -> Lead fallback triggered by None or empty Worker output."""
        self.worker_empty_fallbacks += 1
        if count_as_fallback:
            self.worker_fallbacks += 1
        event = {
            "iteration": int(iteration),
            "worker_model": str(worker_model or ""),
            "fallback_model": str(fallback_model or ""),
            "reason": str(reason or "worker_empty_response"),
        }
        self.fallback_events.append(event)
        return event

    def record_worker_final_handback(
        self,
        *,
        iteration: int,
        worker_model: str,
        lead_model: str,
        reason: str = "worker_final_answer_handback",
    ) -> dict[str, Any]:
        """Record that a Worker's tool-less final draft was handed back to Lead for synthesis."""
        self.worker_final_handbacks += 1
        event = {
            "iteration": int(iteration),
            "worker_model": str(worker_model or ""),
            "lead_model": str(lead_model or ""),
            "reason": str(reason or "worker_final_answer_handback"),
        }
        self.fallback_events.append(event)
        return event

    def record_call(
        self,
        *,
        iteration: int,
        model: str,
        role: str,
        reason: str,
        usage: Any = None,
        actual_price: Any = None,
        lead_price: Any = None,
        fallback: bool = False,
    ) -> dict[str, Any]:
        """Record one completed model call and update actual vs Lead-baseline cost."""
        if role == ROLE_WORKER:
            self.worker_calls += 1
        else:
            self.lead_calls += 1
        if fallback:
            self.worker_fallbacks += 1

        actual_delta = _usage_cost(usage, actual_price)
        lead_delta = _usage_cost(usage, lead_price)

        if usage is not None:
            if actual_delta is None:
                self.actual_cost_known = False
                self.savings_known = False
            else:
                self.actual_cost_usd += actual_delta
            if lead_delta is None:
                self.savings_known = False
            else:
                self.lead_baseline_cost_usd += lead_delta
            if self.savings_known:
                self.estimated_savings_usd = max(
                    0.0, self.lead_baseline_cost_usd - self.actual_cost_usd
                )
            else:
                self.estimated_savings_usd = 0.0

        entry = {
            "iteration": int(iteration),
            "model": str(model or ""),
            "role": str(role or ROLE_LEAD),
            "reason": str(reason or ""),
            "fallback": bool(fallback),
            "call_cost_usd": round(actual_delta, 6) if actual_delta is not None else None,
        }
        self.decisions.append(entry)
        return entry

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "lead_model": self.lead_model,
            "worker_model": self.worker_model,
            "lead_calls": self.lead_calls,
            "worker_calls": self.worker_calls,
            "worker_fallbacks": self.worker_fallbacks,
            "worker_empty_fallbacks": self.worker_empty_fallbacks,
            "worker_final_handbacks": self.worker_final_handbacks,
            "actual_cost_usd": (
                round(self.actual_cost_usd, 6) if self.actual_cost_known else None
            ),
            "lead_baseline_cost_usd": (
                round(self.lead_baseline_cost_usd, 6) if self.savings_known else None
            ),
            "estimated_savings_usd": (
                round(self.estimated_savings_usd, 6) if self.savings_known else None
            ),
            "savings_known": self.savings_known,
        }


class DualModelRouter:
    """Deterministic Lead/Worker model router."""

    def __init__(self, config: Optional[DualModelConfig] = None) -> None:
        self.config: DualModelConfig = config or DualModelConfig()

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    def choose(
        self,
        *,
        primary_model: str,
        iteration: int,
        previous_tools: Sequence[tuple[str, str]] = (),
        has_kdna_judgment: bool = False,
        previous_model_error: bool = False,
        previous_format_error: bool = False,
        final_synthesis: bool = False,
        force_lead: bool = False,
        consecutive_worker_calls: int = 0,
        worker_supports_tools: Optional[bool] = None,
        capabilities_lookup: Optional[Callable[[str], Any]] = None,
        provider: Any = None,
    ) -> RoutingDecision:
        """Select ``(model, role, reason, fallback_model)`` deterministically."""
        lead = self.config.resolve_lead(primary_model)
        worker = self.config.resolve_worker()

        if not self.config.enabled:
            return RoutingDecision(model=lead, role=ROLE_LEAD, reason="disabled")
        if not worker or worker == lead:
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="worker_not_configured"
            )
        if force_lead:
            return RoutingDecision(model=lead, role=ROLE_LEAD, reason="force_lead")
        if int(iteration) <= 1:
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="initial_planning"
            )
        if has_kdna_judgment:
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="kdna_judgment"
            )
        if final_synthesis:
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="final_synthesis"
            )
        if previous_model_error:
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="previous_model_error"
            )
        if previous_format_error:
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="previous_format_error"
            )
        if not previous_tools:
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="no_previous_tools"
            )

        for raw_name, raw_status in previous_tools:
            name = str(raw_name or "").strip().lower()
            status = str(raw_status or "").strip().lower()
            if status != "ok":
                return RoutingDecision(
                    model=lead, role=ROLE_LEAD, reason="previous_tool_error"
                )
            if is_kdna_judgment_tool(name):
                return RoutingDecision(
                    model=lead, role=ROLE_LEAD, reason="kdna_judgment"
                )
            if name not in WORKER_ELIGIBLE_READ_TOOLS:
                return RoutingDecision(
                    model=lead, role=ROLE_LEAD, reason="post_write_or_exec_review"
                )

        if (
            self.config.max_consecutive_worker_calls > 0
            and int(consecutive_worker_calls) >= self.config.max_consecutive_worker_calls
        ):
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="worker_streak_handoff"
            )

        supports_tools = (
            bool(worker_supports_tools)
            if worker_supports_tools is not None
            else model_supports_tool_calling(
                worker,
                provider=provider,
                capabilities_lookup=capabilities_lookup,
            )
        )
        if not supports_tools:
            return RoutingDecision(
                model=lead, role=ROLE_LEAD, reason="worker_no_tool_calling"
            )

        return RoutingDecision(
            model=worker,
            role=ROLE_WORKER,
            reason="readonly_extraction_step",
            fallback_model=lead,
        )

    def should_fallback_on_empty_worker(
        self,
        *,
        routing_role: str,
        decision: Optional[RoutingDecision],
        turn: Any,
        streamed: Sequence[str] = (),
        streamed_reasoning: Sequence[str] = (),
        cancelled: bool = False,
        empty_fallbacks_used: int = 0,
        max_empty_fallbacks: int = MAX_WORKER_EMPTY_FALLBACKS,
    ) -> tuple[bool, str]:
        """Decide whether a None/empty Worker turn should fall back to Lead once.

        Returns ``(should_fallback, reason)`` where ``reason`` is ``"worker_none_turn"``
        or ``"worker_empty_response"`` when True, else ``""``. Bounded per turn by
        ``max_empty_fallbacks`` to guarantee termination.
        """
        if routing_role != ROLE_WORKER or decision is None or cancelled:
            return False, ""
        if not decision.fallback_model or decision.fallback_model == decision.model:
            return False, ""
        if int(empty_fallbacks_used) >= max(0, int(max_empty_fallbacks)):
            return False, ""
        if any(str(s or "").strip() for s in streamed) or any(
            str(s or "").strip() for s in streamed_reasoning
        ):
            return False, ""
        if not is_empty_worker_turn(
            turn, streamed=streamed, streamed_reasoning=streamed_reasoning
        ):
            return False, ""
        return True, ("worker_none_turn" if turn is None else "worker_empty_response")

    def record_worker_empty_fallback(
        self,
        stats: TurnRoutingStats,
        *,
        iteration: int,
        worker_model: str,
        fallback_model: str,
        reason: str = "worker_empty_response",
        count_as_fallback: bool = False,
    ) -> dict[str, Any]:
        """Convenience wrapper recording an empty-Worker fallback on ``stats``."""
        return stats.record_worker_empty_fallback(
            iteration=iteration,
            worker_model=worker_model,
            fallback_model=fallback_model,
            reason=reason,
            count_as_fallback=count_as_fallback,
        )

    def should_handback_to_lead_for_final_answer(
        self,
        *,
        routing_role: str,
        has_tool_calls: bool,
        has_prior_tool_observations: bool = True,
        handbacks_used: int = 0,
        max_handbacks: int = MAX_WORKER_FINAL_HANDBACKS,
        truncated: bool = False,
        cancelled: bool = False,
        primary_model: str = "",
    ) -> bool:
        """Whether a Worker's tool-less final response after tool observations must hand back to Lead.

        Bounded per turn by ``max_handbacks`` (default 1) so the turn loop can never cycle.
        """
        if not self.config.enabled or routing_role != ROLE_WORKER:
            return False
        if has_tool_calls or not has_prior_tool_observations:
            return False
        if truncated or cancelled:
            return False
        if int(handbacks_used) >= max(0, int(max_handbacks)):
            return False
        worker = self.config.resolve_worker()
        lead = self.config.resolve_lead(primary_model)
        if not worker:
            return False
        if lead and worker == lead:
            return False
        return True


__all__ = [
    "DualModelConfig",
    "DualModelRouter",
    "MAX_WORKER_EMPTY_FALLBACKS",
    "MAX_WORKER_FINAL_HANDBACKS",
    "ROLE_LEAD",
    "ROLE_WORKER",
    "RoutingDecision",
    "TurnRoutingStats",
    "WORKER_ELIGIBLE_READ_TOOLS",
    "is_empty_worker_turn",
    "is_kdna_judgment_tool",
    "model_supports_tool_calling",
]
