"""B4 #441 — context-overflow 400→trim→400 dead loop.

Upstream: a small-context model (4-8k) that compaction can NEVER fit would cycle
``400 → compact → 400 → compact …`` all the way to max_iterations — a summarizer
LLM call wasted per pass and a confusing "max iterations exceeded" at the end
instead of a clean "context too small" error. The overflow recovery must:

  1. be PROGRESS-BOUNDED — surface a clean, explicit error after a small number
     of forced-compaction attempts (never spin the whole turn budget);
  2. honor a per-model context-window override so the FIRST compaction already
     keeps a budget that fits the model (the 128k default guess keeps too much).

Scenario A (pathological never-fits model) proves (1); Scenario B proves the
per-model override shrinks the compaction budget, and scenario C proves the
override reaches the engine's compaction config.
"""

import asyncio
from copy import deepcopy
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.tools import schema as ai  # noqa: E402
from coworker.engine import TurnEngine  # noqa: E402
from coworker.events import EventType  # noqa: E402
from coworker.permissions import PermissionEngine  # noqa: E402
from coworker.providers import (  # noqa: E402
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
)
from coworker.providers.matrix import OLLAMA_CONTEXT_BUDGET  # noqa: E402
from coworker.tools import ToolRegistry  # noqa: E402


class NeverFitsProvider(ProviderClient):
    """Every completion call — main or summarizer — overflows. Simulates a model whose
    context is too small for the history no matter how much we compact."""

    def __init__(self):
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        raise ValueError(
            "This model's maximum context length is 4096 tokens. However, you requested "
            "20000 tokens. Reduce the length of the messages or max_tokens."
        )

    def capabilities(self, model):
        return ModelCapabilities()


class FitsAfterCompactProvider(ProviderClient):
    """Check each model's real input plus its output allowance independently.

    The main model has a small window; a separate summarizer can read the old
    history in its larger window. Neither call may borrow the other's budget.
    """

    def __init__(self, windows: dict[str, int]):
        self.windows = windows
        self.calls = 0
        self.requests: list[dict] = []

    def complete(self, *, model, messages, tools=None, **settings):
        from coworker.compaction import estimate_tokens

        self.calls += 1
        window = self.windows[model]
        input_tokens = estimate_tokens(messages)
        if tools:
            input_tokens += estimate_tokens(tools)
        limits = [settings.get(key) for key in
                  ("max_tokens", "max_completion_tokens", "max_output_tokens")]
        known_limits = [value for value in limits if type(value) is int and value > 0]
        output_reserve = max(known_limits, default=window - int(0.8 * window))
        self.requests.append({"model": model, "input_tokens": input_tokens,
                              "output_reserve": output_reserve, "window": window})
        if input_tokens + output_reserve > window:
            raise ValueError("This model's maximum context length is exceeded.")
        return AssistantTurn(text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


async def _collect(engine, user_input):
    return [ev async for ev in engine.run(user_input)]


def _big_history(n: int = 10) -> list[dict]:
    # each message ≈ 2800 chars ≈ 700 tokens → 10 messages ≈ 7000 tokens
    return [{"role": "user", "content": ("padding text for message " + str(i)) * 130}
            for i in range(n)]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="b4-overflow-e2e-"))

    # ---- Scenario A: pathological never-fits model → clean bounded error ----
    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(tmp), allow_write=False))
    permissions = PermissionEngine(workspace_root=tmp)
    provider = NeverFitsProvider()
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=permissions,
        model="ollama:tiny:1b",
        max_iterations=12,
        messages=_big_history(),
    )
    events = asyncio.run(_collect(engine, "hi"))
    types = [ev.type.value for ev in events]
    # it must terminate with a clean ERROR, not the max-iterations spin
    assert EventType.ERROR.value in types, f"no clean error; types={types}"
    err = next(e.data.get("error", "") for e in events if e.type == EventType.ERROR)
    assert "context" in err.lower() or "small" in err.lower(), f"unhelpful error: {err}"
    # and it did NOT burn the whole turn budget on 400→trim→400 cycles
    assert provider.calls < 12, f"overflow loop spun the whole budget: {provider.calls} calls"
    print(f"✓ A: never-fits model → clean error after {provider.calls} calls (bounded, not a spin)")

    # ---- Scenario B: with a per-model context override the FIRST compaction fits ----
    # A 16k main model with ~17k history (> 0.8×16000 trigger → auto-compact).
    # That history cannot fit a same-window summary request plus its output reserve.
    # Use the supported independent 128k summarizer, keeping both production budget
    # gates enabled. ONE accepted compaction must leave the actual main request room.
    window_b = 16_000
    summary_window_b = 128_000
    main_model_b = "ollama:qwen:8b"
    summary_model_b = "offline-summary"
    hist_b = [
        {"role": "user", "content": ("padding text for message " + str(i)) * 330}
        for i in range(8)
    ]
    from coworker.compaction import estimate_tokens as _et

    assert _et(hist_b) > 0.8 * window_b, "history must exceed the trigger"
    provider_b = FitsAfterCompactProvider(windows={
        main_model_b: window_b, summary_model_b: summary_window_b,
    })
    engine_b = TurnEngine(
        provider=provider_b,
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp),
        model=main_model_b,
        max_iterations=12,
        messages=hist_b,
    )
    engine_b.compaction_settings = lambda: {
        "model": summary_model_b,
        "context_window_overrides": {
            main_model_b: window_b, summary_model_b: summary_window_b,
        },
    }
    canonical_before = deepcopy(engine_b.messages)
    events_b = asyncio.run(_collect(engine_b, "hi"))
    types_b = [e.type.value for e in events_b]
    assert EventType.ERROR.value not in types_b, types_b
    assert types_b.count(EventType.COMPACTED.value) == 1, types_b
    assert any(e.type == EventType.TURN_END and e.data.get("status") == "completed"
               for e in events_b), types_b
    summaries = [r for r in provider_b.requests if r["model"] == summary_model_b]
    main_requests = [r for r in provider_b.requests if r["model"] == main_model_b]
    assert len(summaries) == len(main_requests) == 1, provider_b.requests
    assert all(r["input_tokens"] + r["output_reserve"] <= r["window"]
               for r in provider_b.requests), provider_b.requests
    assert engine_b.compaction_state is not None and not engine_b.compaction_state.trimmed
    assert engine_b.compaction_state.model_used == summary_model_b
    assert engine_b.messages[:len(canonical_before)] == canonical_before
    print(f"✓ B: separate summary/main budgets → one compaction, one main call "
          f"({provider_b.calls} calls total; no error, replay, or canonical-history loss)")

    # ---- Scenario C: the engine's compaction config honors the override ----
    cfg = engine_b._compaction_config()
    assert cfg.get("context_window") == window_b, cfg
    # A local Ollama model still has its own bounded budget after removing the override.
    engine_b.compaction_settings = lambda: {"context_window_overrides": {}}
    cfg_local = engine_b._compaction_config()
    assert cfg_local.get("context_window") == OLLAMA_CONTEXT_BUDGET < window_b, cfg_local

    # A model without a registered budget still uses the generic default guess.
    # Its retained tail alone would exceed the example's small 16k window.
    cfg_default = engine_b._compaction_config(model="offline-unprofiled")
    import coworker.compaction as _comp

    default_keep_budget = int(
        _comp.KEEP_RECENT_FRACTION * _comp.trigger_tokens(None, cap_tokens=10_000_000)
    )
    assert cfg_default.get("context_window") is None, cfg_default
    assert default_keep_budget > window_b, (
        f"default keep budget {default_keep_budget} exceeds the {window_b} window"
    )
    print(f"✓ C: explicit override {window_b}, local default {OLLAMA_CONTEXT_BUDGET}, "
          f"unprofiled default retains {default_keep_budget} tokens")

    print("\nALL CONTEXT-OVERFLOW RECOVERY E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
