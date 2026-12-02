"""Tests for Wave E Pillar E2: Lead/Worker dual-model automatic routing & per-session limits API.

Covers:
1. Deterministic DualModelRouter rules (planning, KDNA judgment, final synthesis, errors,
   post-write/exec review -> Lead; intermediate read-only/extraction ok steps -> Worker).
2. TurnBudget.note_model_call(usage, price_override=..., price_known=...) accurate per-model billing
   and honest unknown-price handling (never bills Worker at Lead's expensive price).
3. TurnEngine end-to-end dual-model execution, ASSISTANT_MESSAGE.usage cost/limit/role telemetry,
   TURN_END.data.routing savings telemetry, and automatic single fallback Worker -> Lead on exception.
4. Global `[routing]` config persistence and workspace-override isolation (`_GLOBAL_ONLY_FIELDS`).
5. Modular HTTP routes (`GET/POST /v1/settings/routing` and `GET/POST /v1/sessions/{id}/limits`)
   including strict negative/NaN/Inf/bool validation and `assistant_access` + `protected_session` 403 guards.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from coworker import usage as _usage
from coworker.config import Config, load_config, routing_settings, save_routing_settings
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.providers.base import StreamChunk, TokenUsage
from coworker.providers.dual_routing import (
    DualModelConfig,
    DualModelRouter,
    ROLE_LEAD,
    ROLE_WORKER,
    TurnRoutingStats,
)
from coworker.server.routing_routes import register_routing_routes
from coworker.super_assistant import AssistantIdentityError
from coworker.tools import ToolRegistry
from coworker.turn_limits import TurnBudget


LEAD_MODEL = "anthropic:claude-opus-4-6"    # Built-in price: $5 in / $25 out per 1M
WORKER_MODEL = "anthropic:claude-haiku-4-5"  # Built-in price: $1 in / $5 out per 1M
LOCAL_UNKNOWN_MODEL = "ollama:qwen3.5:4b"    # Built-in price: None (cost_known=False)


def _make_registry(tmp_path: Path) -> ToolRegistry:
    reg = ToolRegistry()

    def read_file(path: str = "note.txt") -> dict:
        return {"ok": True, "path": path, "content": "hello world"}

    def grep(pattern: str = "hello") -> dict:
        return {"ok": True, "matches": ["note.txt:1:hello"]}

    def write_file(path: str = "out.txt", content: str = "done") -> dict:
        target = tmp_path / path
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "path": path}

    def failing_read(path: str = "missing.txt") -> dict:
        return {"ok": False, "error": "file not found"}

    for fn in (read_file, grep, write_file, failing_read):
        reg.register(fn)
    return reg


class _ScriptedRoutingProvider(ProviderClient):
    """Records exact ``model`` passed to each call and supports injecting worker failures."""

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.called_models: list[str] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.called_models.append(model)
        if not self._script:
            return AssistantTurn(
                text="done",
                finish_reason="stop",
                usage=TokenUsage(input=10_000, output=1_000),
            )
        nxt = self._script.pop(0)
        if callable(nxt):
            nxt = nxt(model)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    def stream(self, *, model, messages, tools=None, **settings):
        turn = self.complete(model=model, messages=messages, tools=tools, **settings)
        if turn.text:
            yield StreamChunk(text_delta=turn.text)
        yield StreamChunk(turn=turn)

    def capabilities(self, model):
        return ModelCapabilities()


def _drain(agen) -> list:
    async def _go():
        return [ev async for ev in agen]

    return asyncio.run(_go())


# --------------------------------------------------------------------------- #
# 1. Deterministic DualModelRouter rules
# --------------------------------------------------------------------------- #


def test_dual_router_deterministic_rules():
    router = DualModelRouter(
        DualModelConfig(enabled=True, lead_model=LEAD_MODEL, worker_model=WORKER_MODEL)
    )

    # Iteration 1 (planning) -> Lead
    d1 = router.choose(primary_model=LEAD_MODEL, iteration=1)
    assert d1.role == ROLE_LEAD and d1.model == LEAD_MODEL and d1.reason == "initial_planning"

    # Intermediate pure read-only tools all ok -> Worker
    d2 = router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok"), ("grep", "ok"), ("read_xlsx", "ok")],
    )
    assert d2.role == ROLE_WORKER and d2.model == WORKER_MODEL and d2.fallback_model == LEAD_MODEL

    # Any KDNA judgment -> Lead
    d_kdna = router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok")],
        has_kdna_judgment=True,
    )
    assert d_kdna.role == ROLE_LEAD and d_kdna.reason == "kdna_judgment"

    # KDNA tool in previous step -> Lead
    d_kdna_tool = router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("kdna_inspect", "ok")],
    )
    assert d_kdna_tool.role == ROLE_LEAD and d_kdna_tool.reason == "kdna_judgment"

    # Final synthesis -> Lead
    d_synth = router.choose(
        primary_model=LEAD_MODEL,
        iteration=3,
        previous_tools=[("read_file", "ok")],
        final_synthesis=True,
    )
    assert d_synth.role == ROLE_LEAD and d_synth.reason == "final_synthesis"

    # Tool error -> Lead
    d_err = router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok"), ("grep", "error")],
    )
    assert d_err.role == ROLE_LEAD and d_err.reason == "previous_tool_error"

    # Model error / format error -> Lead
    assert router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok")],
        previous_model_error=True,
    ).role == ROLE_LEAD
    assert router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok")],
        previous_format_error=True,
    ).role == ROLE_LEAD

    # Post-write / post-exec review -> Lead
    for write_or_exec in ("write_file", "replace_in_file", "run_shell", "office_document"):
        dec = router.choose(
            primary_model=LEAD_MODEL,
            iteration=2,
            previous_tools=[(write_or_exec, "ok")],
        )
        assert dec.role == ROLE_LEAD and dec.reason == "post_write_or_exec_review"

    # Disabled or missing worker -> always Lead
    disabled_router = DualModelRouter(DualModelConfig(enabled=False, worker_model=WORKER_MODEL))
    assert disabled_router.choose(
        primary_model=LEAD_MODEL, iteration=2, previous_tools=[("read_file", "ok")]
    ).role == ROLE_LEAD

    no_worker = DualModelRouter(DualModelConfig(enabled=True, lead_model=LEAD_MODEL, worker_model=""))
    assert no_worker.choose(
        primary_model=LEAD_MODEL, iteration=2, previous_tools=[("read_file", "ok")]
    ).role == ROLE_LEAD


# --------------------------------------------------------------------------- #
# 2. TurnBudget per-call price_override accuracy
# --------------------------------------------------------------------------- #


def test_turn_budget_note_model_call_uses_price_override_and_respects_unknown_price():
    lead_price = _usage.resolve_price(LEAD_MODEL)
    worker_price = _usage.resolve_price(WORKER_MODEL)
    assert lead_price is not None and worker_price is not None

    budget = TurnBudget(cost_limit_usd=5.0, price=lead_price)
    budget.start()

    u = TokenUsage(input=100_000, output=10_000)
    lead_delta = budget.note_model_call(u, price_override=lead_price, price_known=True)
    worker_delta = budget.note_model_call(u, price_override=worker_price, price_known=True)

    # Opus: 0.1*5 + 0.01*25 = $0.75; Haiku: 0.1*1 + 0.01*5 = $0.15
    assert lead_delta == pytest.approx(0.75, rel=1e-6)
    assert worker_delta == pytest.approx(0.15, rel=1e-6)
    assert budget.cost_usd == pytest.approx(0.90, rel=1e-6)
    assert budget.cost_known is True

    # Unknown-price worker call MUST NOT bill at Lead price and MUST mark cost_known=False
    unknown_delta = budget.note_model_call(u, price_override=None, price_known=False)
    assert unknown_delta == 0.0
    assert budget.cost_usd == pytest.approx(0.90, rel=1e-6)
    assert budget.cost_known is False


# --------------------------------------------------------------------------- #
# 3. End-to-end TurnEngine routing, billing, telemetry & Worker->Lead fallback
# --------------------------------------------------------------------------- #


def test_engine_dual_routing_splits_lead_worker_bills_accurately_and_emits_telemetry(tmp_path: Path):
    u = TokenUsage(input=100_000, output=10_000)
    provider = _ScriptedRoutingProvider(
        [
            # Iter 1 (Lead): read_file -> ok
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                finish_reason="tool_calls",
                usage=u,
            ),
            # Iter 2 (Worker!): writes file -> ok (triggers Lead review next)
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c2", name="write_file", arguments={"path": "out.txt", "content": "v1"})],
                finish_reason="tool_calls",
                usage=u,
            ),
            # Iter 3 (Lead): post-write verification & final answer
            AssistantTurn(
                text="Verified and completed.",
                finish_reason="stop",
                usage=u,
            ),
        ]
    )

    engine = TurnEngine(
        provider=provider,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path, auto_allow_tools={"write_file"}),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 5.0, "session_cost_limit_usd": 20.0},
        dual_model_routing=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
    )

    events = _drain(engine.run("read a.txt and write out.txt"))

    assert provider.called_models == [LEAD_MODEL, WORKER_MODEL, LEAD_MODEL]

    assistant_events = [e for e in events if e.type is EventType.ASSISTANT_MESSAGE]
    assert len(assistant_events) == 3

    # Call 1 (Lead): $0.75
    u1 = assistant_events[0].data["usage"]
    assert u1["model"] == LEAD_MODEL
    assert u1["routing_role"] == ROLE_LEAD
    assert u1["call_cost_usd"] == pytest.approx(0.75, rel=1e-5)
    assert u1["turn_cost_usd"] == pytest.approx(0.75, rel=1e-5)
    assert u1["session_cost_usd"] == pytest.approx(0.75, rel=1e-5)
    assert u1["cost_known"] is True
    assert u1["turn_cost_limit_usd"] == 5.0
    assert u1["session_cost_limit_usd"] == 20.0

    # Call 2 (Worker): $0.15 (NOT Lead's $0.75!)
    u2 = assistant_events[1].data["usage"]
    assert u2["model"] == WORKER_MODEL
    assert u2["routing_role"] == ROLE_WORKER
    assert u2["call_cost_usd"] == pytest.approx(0.15, rel=1e-5)
    assert u2["turn_cost_usd"] == pytest.approx(0.90, rel=1e-5)

    # Call 3 (Lead): $0.75 -> total $1.65 vs $2.25 baseline -> $0.60 saved!
    u3 = assistant_events[2].data["usage"]
    assert u3["model"] == LEAD_MODEL
    assert u3["routing_role"] == ROLE_LEAD
    assert u3["turn_cost_usd"] == pytest.approx(1.65, rel=1e-5)

    turn_end = [e for e in events if e.type is EventType.TURN_END][-1]
    routing = turn_end.data["routing"]
    assert routing["enabled"] is True
    assert routing["lead_calls"] == 2
    assert routing["worker_calls"] == 1
    assert routing["worker_fallbacks"] == 0
    assert routing["actual_cost_usd"] == pytest.approx(1.65, rel=1e-5)
    assert routing["lead_baseline_cost_usd"] == pytest.approx(2.25, rel=1e-5)
    assert routing["estimated_savings_usd"] == pytest.approx(0.60, rel=1e-5)
    assert routing["savings_known"] is True


def test_engine_worker_exception_falls_back_to_lead_once(tmp_path: Path):
    u = TokenUsage(input=10_000, output=1_000)

    def _fail_if_worker(model: str):
        if model == WORKER_MODEL:
            raise RuntimeError("worker provider 503 overloaded")
        return AssistantTurn(text="Recovered on Lead.", finish_reason="stop", usage=u)

    provider = _ScriptedRoutingProvider(
        [
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                finish_reason="tool_calls",
                usage=u,
            ),
            _fail_if_worker,  # First attempt on Worker raises
            AssistantTurn(text="Recovered on Lead.", finish_reason="stop", usage=u),  # Fallback on Lead succeeds
        ]
    )

    engine = TurnEngine(
        provider=provider,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 5.0},
        dual_model_routing=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
    )

    events = _drain(engine.run("inspect a.txt"))

    # Provider saw: Lead (iter 1) -> Worker (failed!) -> Lead (fallback succeeded!)
    assert provider.called_models == [LEAD_MODEL, WORKER_MODEL, LEAD_MODEL]
    turn_end = [e for e in events if e.type is EventType.TURN_END][-1]
    assert turn_end.data["status"] == "completed"
    routing = turn_end.data["routing"]
    assert routing["lead_calls"] == 2
    assert routing["worker_calls"] == 0
    assert routing["worker_fallbacks"] == 1


def test_engine_active_kdna_judgment_always_routes_to_lead(tmp_path: Path):
    u = TokenUsage(input=10_000, output=1_000)
    provider = _ScriptedRoutingProvider(
        [
            AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                finish_reason="tool_calls",
                usage=u,
            ),
            AssistantTurn(text="Judgment applied.", finish_reason="stop", usage=u),
        ]
    )
    engine = TurnEngine(
        provider=provider,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        dual_model_routing=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
    )
    engine.kdna_active = {"asset_id": "kdna:editorial:tone", "title": "Tone", "version": "1.0.0"}

    events = _drain(engine.run("review using judgment"))
    assert provider.called_models == [LEAD_MODEL, LEAD_MODEL]
    routing = [e for e in events if e.type is EventType.TURN_END][-1].data["routing"]
    assert routing["lead_calls"] == 2
    assert routing["worker_calls"] == 0


def test_unknown_price_model_never_fabricates_zero_cost(tmp_path: Path):
    u = TokenUsage(input=10_000, output=1_000)
    provider = _ScriptedRoutingProvider(
        [AssistantTurn(text="local reply", finish_reason="stop", usage=u)]
    )
    engine = TurnEngine(
        provider=provider,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LOCAL_UNKNOWN_MODEL,
        turn_limits={"cost_limit_usd": 3.0, "turn_token_limit": 400_000},
    )

    events = _drain(engine.run("hi"))
    msg_usage = [e for e in events if e.type is EventType.ASSISTANT_MESSAGE][0].data["usage"]
    assert msg_usage["cost_known"] is False
    assert msg_usage["call_cost_usd"] is None
    assert msg_usage["turn_cost_usd"] is None
    routing = [e for e in events if e.type is EventType.TURN_END][-1].data["routing"]
    assert routing["actual_cost_usd"] is None
    assert routing["savings_known"] is False
    assert routing["estimated_savings_usd"] is None


# --------------------------------------------------------------------------- #
# 4. Global [routing] config persistence & workspace isolation
# --------------------------------------------------------------------------- #


def test_routing_config_persists_globally_and_ignores_workspace_override(tmp_path: Path):
    saved = save_routing_settings(
        enabled=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
        capability_gateway=True,
    )
    assert saved["enabled"] is True
    assert saved["lead_model"] == LEAD_MODEL
    assert saved["worker_model"] == WORKER_MODEL
    assert saved["capability_gateway"] is True

    # Malicious workspace config tries to hijack models or toggle switches -> MUST be ignored.
    ws = tmp_path / "repo"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text(
        'dual_model_routing = false\n'
        'lead_model = "evil:hijack"\n'
        'worker_model = "evil:worker"\n'
        'capability_gateway = false\n',
        encoding="utf-8",
    )

    cfg = load_config(workspace=ws)
    assert cfg.dual_model_routing is True
    assert cfg.lead_model == LEAD_MODEL
    assert cfg.worker_model == WORKER_MODEL
    assert cfg.capability_gateway is True
    assert routing_settings()["worker_model"] == WORKER_MODEL


# --------------------------------------------------------------------------- #
# 5. Modular HTTP routes (/v1/settings/routing & /v1/sessions/{id}/limits)
# --------------------------------------------------------------------------- #


class _StubAccess:
    def __init__(self, denied: set[str], bound: set[str] | None = None) -> None:
        self._denied = denied
        self._bound = bound or set()

    def check(self, session_id: str, lease: Any = None) -> str:
        if session_id in self._denied:
            raise AssistantIdentityError("assistant_access_denied")
        return ""

    def binding(self, session_id: str) -> Any:
        return {"assistant_id": "a1"} if session_id in self._bound else None


class _StubProjectRuntime:
    def __init__(self, protected: set[str]) -> None:
        self._protected = protected

    def protected_session(self, session_id: str) -> bool:
        return session_id in self._protected


def test_routing_and_session_limits_http_routes(tmp_path: Path):
    user_engine = TurnEngine(
        provider=_ScriptedRoutingProvider([]),
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 3.0, "session_cost_limit_usd": 10.0, "step_limit": 100},
    )
    protected_engine = TurnEngine(
        provider=_ScriptedRoutingProvider([]),
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 3.0, "session_cost_limit_usd": 10.0},
    )

    notified: list[str] = []
    fake_manager = SimpleNamespace(
        model=LEAD_MODEL,
        _engines={"s-user": user_engine, "s-protected": protected_engine},
        session_store=None,
        assistant_access=_StubAccess(denied={"s-denied"}, bound=set()),
        assistant_project_runtime=_StubProjectRuntime({"s-protected"}),
        notify_data_changed=lambda topic: notified.append(topic),
    )

    app = FastAPI()
    register_routing_routes(app, fake_manager)
    client = TestClient(app)

    # GET /v1/settings/routing defaults
    r_get = client.get("/v1/settings/routing")
    assert r_get.status_code == 200
    assert r_get.json()["enabled"] is False

    # POST /v1/settings/routing updates global config & propagates to non-protected engines only
    r_post = client.post(
        "/v1/settings/routing",
        json={
            "enabled": True,
            "lead_model": LEAD_MODEL,
            "worker_model": WORKER_MODEL,
            "capability_gateway": True,
        },
    )
    assert r_post.status_code == 200
    assert r_post.json()["enabled"] is True
    assert user_engine.dual_model_routing is True
    assert user_engine.worker_model == WORKER_MODEL
    assert user_engine.capability_gateway is True
    # Protected engine MUST NOT be mutated by global routing toggle!
    assert protected_engine.dual_model_routing is False
    assert protected_engine.capability_gateway is False

    # Bad routing types -> 400
    assert client.post("/v1/settings/routing", json={"enabled": "yes"}).status_code == 400
    assert client.post("/v1/settings/routing", json={"worker_model": 123}).status_code == 400

    # GET /v1/sessions/{id}/limits reads live engine.limits_snapshot()
    r_lim = client.get("/v1/sessions/s-user/limits")
    assert r_lim.status_code == 200
    lim_data = r_lim.json()
    assert lim_data["ok"] is True
    assert lim_data["max_cost_usd"] == 3.0
    assert lim_data["session_cost_limit_usd"] == 10.0
    assert lim_data["max_steps"] == 100

    # POST /v1/sessions/{id}/limits updates engine.set_limits()
    r_upd = client.post(
        "/v1/sessions/s-user/limits",
        json={"max_cost_usd": 1.5, "session_cost_limit_usd": 8.0, "max_steps": 50},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["max_cost_usd"] == 1.5
    assert r_upd.json()["session_cost_limit_usd"] == 8.0
    assert r_upd.json()["max_steps"] == 50
    assert user_engine.max_cost_usd == 1.5
    assert user_engine.session_cost_limit_usd == 8.0
    assert user_engine.max_steps == 50

    # 0 is allowed (disables limit)
    r_zero = client.post("/v1/sessions/s-user/limits", json={"max_cost_usd": 0})
    assert r_zero.status_code == 200
    assert r_zero.json()["max_cost_usd"] == 0.0

    # Reject negative, NaN, Inf, bool, string, fractional int, unknown fields with 400!
    assert client.post("/v1/sessions/s-user/limits", json={"max_cost_usd": -0.5}).status_code == 400
    assert client.post("/v1/sessions/s-user/limits", json={"session_cost_limit_usd": -1}).status_code == 400
    assert client.post("/v1/sessions/s-user/limits", json={"max_steps": -5}).status_code == 400
    assert client.post("/v1/sessions/s-user/limits", json={"max_steps": 1.5}).status_code == 400
    assert client.post("/v1/sessions/s-user/limits", json={"max_cost_usd": True}).status_code == 400
    assert client.post("/v1/sessions/s-user/limits", json={"max_cost_usd": "NaN"}).status_code == 400
    assert client.post("/v1/sessions/s-user/limits", json={"max_cost_usd": "Infinity"}).status_code == 400
    # Raw non-standard JSON NaN / Infinity
    raw_nan = client.post(
        "/v1/sessions/s-user/limits",
        content='{"max_cost_usd": NaN}',
        headers={"Content-Type": "application/json"},
    )
    assert raw_nan.status_code == 400
    raw_inf = client.post(
        "/v1/sessions/s-user/limits",
        content='{"session_cost_limit_usd": Infinity}',
        headers={"Content-Type": "application/json"},
    )
    assert raw_inf.status_code == 400
    assert client.post("/v1/sessions/s-user/limits", json={"unknown_key": 1}).status_code == 400
    assert client.post("/v1/sessions/s-user/limits", json={}).status_code == 400

    # Security guards: assistant_access denied (403) + protected session (403) + internal (403) + missing (404)
    assert client.get("/v1/sessions/s-denied/limits").status_code == 403
    assert client.post("/v1/sessions/s-denied/limits", json={"max_cost_usd": 5.0}).status_code == 403
    assert client.get("/v1/sessions/s-protected/limits").status_code == 403
    assert client.post("/v1/sessions/s-protected/limits", json={"max_cost_usd": 5.0}).status_code == 403
    assert client.get("/v1/sessions/__internal__/limits").status_code == 403
    assert client.post("/v1/sessions/__internal__/limits", json={"max_cost_usd": 5.0}).status_code == 403
    assert client.get("/v1/settings/routing", params={"session_id": "__internal__"}).status_code == 403
    assert client.get("/v1/sessions/s-nonexistent/limits").status_code == 404
    assert client.post("/v1/sessions/s-nonexistent/limits", json={"max_cost_usd": 5.0}).status_code == 404


# --------------------------------------------------------------------------- #
# 6. Red-team adversarial regressions (E2-P0-2, E2-P1-2/3/4/5/6, E2-P2-1/2/4)
# --------------------------------------------------------------------------- #


def test_e2_p0_2_build_engine_explicit_routing_and_gateway_overrides(tmp_path: Path):
    """build_engine() explicit kwargs MUST override global [routing] so private_actor /
    project_scoped engines can force dual_model_routing=False and capability_gateway=False."""
    from coworker.agent import build_engine
    from coworker.agents import code_agent

    save_routing_settings(
        enabled=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
        capability_gateway=True,
    )

    # Default None -> inherits global [routing]
    eng_inherited = build_engine(
        agent=code_agent(),
        workspace=tmp_path,
        model=LEAD_MODEL,
        provider=_ScriptedRoutingProvider([]),
    )
    try:
        assert eng_inherited.dual_model_routing is True
        assert eng_inherited.lead_model == LEAD_MODEL
        assert eng_inherited.worker_model == WORKER_MODEL
        assert eng_inherited.capability_gateway is True
    finally:
        if eng_inherited.executor is not None:
            eng_inherited.executor.close()

    # Explicit overrides -> block global [routing] & capability_gateway completely
    eng_isolated = build_engine(
        agent=code_agent(),
        workspace=tmp_path,
        model=LEAD_MODEL,
        provider=_ScriptedRoutingProvider([]),
        dual_model_routing=False,
        lead_model="",
        worker_model="",
        capability_gateway=False,
    )
    try:
        assert eng_isolated.dual_model_routing is False
        assert eng_isolated.lead_model == ""
        assert eng_isolated.worker_model == ""
        assert eng_isolated.capability_gateway is False
    finally:
        if eng_isolated.executor is not None:
            eng_isolated.executor.close()


def test_e2_p1_2_pending_session_limits_stored_on_manager_and_consumed_by_engine(tmp_path: Path):
    """Cold-session limits MUST be written to manager._pending_session_limits (never a
    dead route closure) and cleanly consumed & cleared by apply_pending_session_limits()."""
    from coworker.server.routing_routes import (
        apply_pending_session_limits,
        pop_pending_session_limits,
    )

    cold_store = SimpleNamespace(exists=lambda sid: sid == "s-cold")
    fake_manager = SimpleNamespace(
        model=LEAD_MODEL,
        _engines={},
        session_store=cold_store,
    )

    app = FastAPI()
    register_routing_routes(app, fake_manager)
    client = TestClient(app)

    r_post = client.post(
        "/v1/sessions/s-cold/limits",
        json={"turn_cost_limit_usd": 2.25, "session_cost_limit_usd": 7.5, "max_steps": 33},
    )
    assert r_post.status_code == 200
    assert r_post.json()["live"] is False
    assert r_post.json()["turn_cost_limit_usd"] == 2.25
    assert r_post.json()["session_cost_limit_usd"] == 7.5

    # Exposed on manager._pending_session_limits with clear structure
    pending_map = getattr(fake_manager, "_pending_session_limits", None)
    assert isinstance(pending_map, dict)
    assert pending_map["s-cold"]["turn_cost_limit_usd"] == 2.25
    assert pending_map["s-cold"]["max_cost_usd"] == 2.25
    assert pending_map["s-cold"]["session_cost_limit_usd"] == 7.5
    assert pending_map["s-cold"]["max_steps"] == 33

    # GET before engine launch sees pending overrides
    r_get = client.get("/v1/sessions/s-cold/limits")
    assert r_get.status_code == 200
    assert r_get.json()["turn_cost_limit_usd"] == 2.25
    assert r_get.json()["session_cost_limit_usd"] == 7.5
    assert r_get.json()["max_steps"] == 33

    # Engine launch consumes and clears pending limits
    new_engine = TurnEngine(
        provider=_ScriptedRoutingProvider([]),
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 3.0, "session_cost_limit_usd": 10.0, "step_limit": 100},
    )
    applied = apply_pending_session_limits(fake_manager, "s-cold", new_engine)
    assert applied is not None
    assert new_engine.max_cost_usd == 2.25
    assert new_engine.session_cost_limit_usd == 7.5
    assert new_engine.max_steps == 33
    assert "s-cold" not in fake_manager._pending_session_limits
    assert pop_pending_session_limits(fake_manager, "s-cold") == {}


def test_e2_p1_3_turn_budget_cost_known_honest_initialization(tmp_path: Path):
    """TurnBudget MUST start with cost_known=(price is not None) so unpriced models (Ollama)
    never fabricate cost_known=True / turn_cost_usd=0.0 before their first turn."""
    unpriced = TurnBudget(cost_limit_usd=3.0)
    assert unpriced.cost_known is False
    assert unpriced.detail()["cost_known"] is False
    assert unpriced.detail()["model_cost_usd"] is None

    lead_price = _usage.resolve_price(LEAD_MODEL)
    assert lead_price is not None
    priced = TurnBudget(cost_limit_usd=3.0, price=lead_price)
    assert priced.cost_known is True
    assert priced.detail()["cost_known"] is True
    assert priced.detail()["model_cost_usd"] == 0.0

    # Unstarted Ollama engine must never report cost_known=True / turn_cost_usd=0.0
    ollama_engine = TurnEngine(
        provider=_ScriptedRoutingProvider([]),
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LOCAL_UNKNOWN_MODEL,
        turn_limits={"cost_limit_usd": 3.0},
    )
    snap = ollama_engine.limits_snapshot()
    assert snap["cost_known"] is False
    assert snap["turn_cost_usd"] is None


def test_e2_p1_4_routing_table_precedence_and_legacy_top_level_cleanup(tmp_path: Path):
    """[routing] table MUST win over legacy top-level keys in both load_config() and
    routing_settings(), and save_routing_settings() MUST atomically clean legacy top-level keys."""
    from coworker.config import global_config_path

    cfg_path = global_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        "# User config comment\n"
        'model = "gpt-5.5"\n'
        "dual_model_routing = false\n"
        'lead_model = "legacy:lead"\n'
        'worker_model = "legacy:worker"\n'
        "capability_gateway = false\n\n"
        "[review]\n"
        "enabled = false\n\n"
        "[routing]\n"
        "enabled = true\n"
        f'lead_model = "{LEAD_MODEL}"\n'
        f'worker_model = "{WORKER_MODEL}"\n'
        "capability_gateway = true\n",
        encoding="utf-8",
    )

    cfg = load_config()
    rt = routing_settings()
    assert cfg.dual_model_routing is True and rt["enabled"] is True
    assert cfg.lead_model == LEAD_MODEL and rt["lead_model"] == LEAD_MODEL
    assert cfg.worker_model == WORKER_MODEL and rt["worker_model"] == WORKER_MODEL
    assert cfg.capability_gateway is True and rt["capability_gateway"] is True

    # Legacy-only file -> save_routing_settings migrates untouched keys & strips top-level duplicates
    cfg_path.write_text(
        "# Keep this comment\n"
        'model = "gpt-5.5"\n'
        "dual_model_routing = false\n"
        'lead_model = "legacy:lead"\n'
        'worker_model = "legacy:worker"\n'
        "capability_gateway = true\n\n"
        "[review]\n"
        "enabled = false\n",
        encoding="utf-8",
    )
    saved = save_routing_settings(enabled=True, worker_model=WORKER_MODEL)
    assert saved["enabled"] is True
    assert saved["lead_model"] == "legacy:lead"
    assert saved["worker_model"] == WORKER_MODEL
    assert saved["capability_gateway"] is True

    reloaded = load_config()
    assert reloaded.dual_model_routing is True
    assert reloaded.lead_model == "legacy:lead"
    assert reloaded.worker_model == WORKER_MODEL
    assert reloaded.capability_gateway is True

    raw_text = cfg_path.read_text(encoding="utf-8")
    assert "# Keep this comment" in raw_text
    assert "[review]" in raw_text
    top_section = raw_text.split("[", 1)[0]
    for legacy_key in ("dual_model_routing", "lead_model", "worker_model", "capability_gateway"):
        assert legacy_key not in top_section


def test_e2_p1_5_dual_router_tool_calling_check_and_lead_handback_helpers():
    """DualModelRouter MUST refuse Worker without tool calling and provide bounded
    empty-worker fallback and final-answer handback helpers."""
    router = DualModelRouter(
        DualModelConfig(enabled=True, lead_model=LEAD_MODEL, worker_model=WORKER_MODEL)
    )

    # 1. Worker without tool calling (ModelCapabilities.tools=False or stub.tool_calling=False) -> Lead
    no_tools_provider = SimpleNamespace(
        capabilities=lambda m: ModelCapabilities(tools=(m != WORKER_MODEL))
    )
    dec_no_tools = router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok")],
        provider=no_tools_provider,
    )
    assert dec_no_tools.role == ROLE_LEAD
    assert dec_no_tools.model == LEAD_MODEL
    assert dec_no_tools.reason == "worker_no_tool_calling"

    dec_tc_false = router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok")],
        capabilities_lookup=lambda m: SimpleNamespace(tool_calling=(m != WORKER_MODEL)),
    )
    assert dec_tc_false.role == ROLE_LEAD
    assert dec_tc_false.reason == "worker_no_tool_calling"

    # Failing capability probe fails closed to Lead
    dec_probe_err = router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok")],
        capabilities_lookup=lambda m: (_ for _ in ()).throw(RuntimeError("probe failed")),
    )
    assert dec_probe_err.role == ROLE_LEAD
    assert dec_probe_err.reason == "worker_no_tool_calling"

    # 2. Empty / None Worker response -> single fallback to Lead (bounded to prevent loops)
    worker_dec = router.choose(
        primary_model=LEAD_MODEL,
        iteration=2,
        previous_tools=[("read_file", "ok")],
    )
    assert worker_dec.role == ROLE_WORKER

    should_fb_none, reason_none = router.should_fallback_on_empty_worker(
        routing_role=ROLE_WORKER,
        decision=worker_dec,
        turn=None,
        empty_fallbacks_used=0,
    )
    assert should_fb_none is True and reason_none == "worker_none_turn"

    should_fb_empty, reason_empty = router.should_fallback_on_empty_worker(
        routing_role=ROLE_WORKER,
        decision=worker_dec,
        turn=AssistantTurn(text="   ", tool_calls=[]),
        empty_fallbacks_used=0,
    )
    assert should_fb_empty is True and reason_empty == "worker_empty_response"

    # Cap reached -> refuses second fallback (no infinite loop)
    assert router.should_fallback_on_empty_worker(
        routing_role=ROLE_WORKER,
        decision=worker_dec,
        turn=None,
        empty_fallbacks_used=1,
    ) == (False, "")

    # Already streamed output -> does not fallback
    assert router.should_fallback_on_empty_worker(
        routing_role=ROLE_WORKER,
        decision=worker_dec,
        turn=AssistantTurn(text="", tool_calls=[]),
        streamed=["partial"],
        empty_fallbacks_used=0,
    ) == (False, "")

    stats = TurnRoutingStats(enabled=True, lead_model=LEAD_MODEL, worker_model=WORKER_MODEL)
    ev = router.record_worker_empty_fallback(
        stats,
        iteration=2,
        worker_model=WORKER_MODEL,
        fallback_model=LEAD_MODEL,
        reason=reason_empty,
    )
    assert ev["reason"] == "worker_empty_response"
    assert stats.worker_empty_fallbacks == 1
    assert stats.to_dict()["worker_empty_fallbacks"] == 1

    # 3. Worker direct tool-less final answer after tool observation -> hand back to Lead once
    assert (
        router.should_handback_to_lead_for_final_answer(
            routing_role=ROLE_WORKER,
            has_tool_calls=False,
            has_prior_tool_observations=True,
            handbacks_used=0,
            primary_model=LEAD_MODEL,
        )
        is True
    )
    # Bounded to 1 handback per turn (no loop)
    assert (
        router.should_handback_to_lead_for_final_answer(
            routing_role=ROLE_WORKER,
            has_tool_calls=False,
            has_prior_tool_observations=True,
            handbacks_used=1,
            primary_model=LEAD_MODEL,
        )
        is False
    )
    # Worker requesting further tools or Lead itself does not hand back
    assert (
        router.should_handback_to_lead_for_final_answer(
            routing_role=ROLE_WORKER,
            has_tool_calls=True,
            has_prior_tool_observations=True,
            handbacks_used=0,
            primary_model=LEAD_MODEL,
        )
        is False
    )
    assert (
        router.should_handback_to_lead_for_final_answer(
            routing_role=ROLE_LEAD,
            has_tool_calls=False,
            has_prior_tool_observations=True,
            handbacks_used=0,
            primary_model=LEAD_MODEL,
        )
        is False
    )
    hb = stats.record_worker_final_handback(
        iteration=2, worker_model=WORKER_MODEL, lead_model=LEAD_MODEL
    )
    assert hb["reason"] == "worker_final_answer_handback"
    assert stats.worker_final_handbacks == 1
    assert stats.to_dict()["worker_final_handbacks"] == 1


def test_e2_p1_6_and_p2_strict_routing_validation_configured_models_and_limit_bounds(tmp_path: Path):
    """GET /v1/settings/routing exposes only configured models from manager.get_settings();
    POST /v1/settings/routing rejects unknown keys / {} / control chars / >200 chars / non-bool;
    /limits rejects huge values (10**310) before tighten() can OverflowError."""
    # Ensure global config starts clean so saved worker_model doesn't pollute empty-settings test
    save_routing_settings(enabled=False, lead_model="", worker_model="", capability_gateway=False)

    user_engine = TurnEngine(
        provider=_ScriptedRoutingProvider([]),
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 3.0, "session_cost_limit_usd": 10.0, "step_limit": 100},
    )

    configured_models: list[str] = ["anthropic:claude-sonnet-4-6"]
    mgr_model_box = ["anthropic:claude-sonnet-4-6"]
    fake_manager = SimpleNamespace(
        model="",
        _engines={"s-user": user_engine},
        session_store=None,
        get_settings=lambda: {"models": list(configured_models), "model": mgr_model_box[0]},
        _curated_models=lambda: ["should-not-leak-unconfigured-matrix-model"],
    )

    app = FastAPI()
    register_routing_routes(app, fake_manager)
    client = TestClient(app)

    # E2-P1-6: only configured models returned (NOT all 49 matrix models!)
    r_cfg = client.get("/v1/settings/routing")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["available_models"] == ["anthropic:claude-sonnet-4-6"]

    # Zero configured API keys -> empty available_models (does NOT fall back to 49 matrix models!)
    configured_models.clear()
    mgr_model_box[0] = ""
    r_empty = client.get("/v1/settings/routing")
    assert r_empty.status_code == 200
    assert r_empty.json()["available_models"] == []

    # E2-P2-2: Strict POST /v1/settings/routing validation
    bad_routing_payloads: list[dict[str, Any]] = [
        {},
        {"persist": True},
        {"enabled": True, "rogue_key": "x"},
        {"enabled": None},
        {"dual_model_routing": 1},
        {"dual_model_routing": "true"},
        {"capability_gateway": "false"},
        {"lead_model": "gpt-5\ninjected"},
        {"worker_model": "gpt-5\rinjected"},
        {"worker_model": "gpt-5\x00null"},
        {"lead_model": "a" * 201},
        {"worker_model": "b" * 201},
        {"lead_model": None},
        {"worker_model": None},
    ]
    for bad in bad_routing_payloads:
        resp = client.post("/v1/settings/routing", json=bad)
        assert resp.status_code == 400, f"expected 400 for routing payload {bad!r}, got {resp.status_code}"

    # E2-P2-1: Upper bounds prevent 10**310 OverflowError in /limits and tighten()
    huge_payloads: list[dict[str, Any]] = [
        {"max_cost_usd": 10**310},
        {"turn_cost_limit_usd": 10**310},
        {"session_cost_limit_usd": 10**310},
        {"max_cost_usd": 10_000.01},
        {"session_cost_limit_usd": 10_000.01},
        {"wall_seconds": 10**310},
        {"max_steps": 10**310},
        {"turn_token_limit": 10**310},
        {"format_error_limit": 10**310},
    ]
    for huge in huge_payloads:
        resp = client.post("/v1/sessions/s-user/limits", json=huge)
        assert resp.status_code == 400, f"expected 400 for huge limit {huge!r}, got {resp.status_code}"

    # Direct TurnBudget.tighten() with huge ints never raises OverflowError
    huge_budget = TurnBudget(step_limit=10**310, turn_token_limit=10**310)
    tightened = huge_budget.tighten()
    assert tightened["after"]["step_limit"] == (10**310) // 2
    assert tightened["after"]["turn_token_limit"] == (10**310) // 2


# --------------------------------------------------------------------------- #
# 7. Round-2 Adversarial Regressions (R2-E2-NEW-P0-3, P1-2, P2-1/2/3)
# --------------------------------------------------------------------------- #


class _ChunkScriptProvider(ProviderClient):
    """Yields explicit StreamChunk sequences or raises exceptions per scripted call."""

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.called_models: list[str] = []

    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("TurnEngine uses stream()")

    def stream(self, *, model, messages, tools=None, **settings):
        self.called_models.append(model)
        nxt = self._script.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        for chunk in nxt:
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk

    def capabilities(self, model):
        return ModelCapabilities(tools=True)


def test_r2_e2_new_p1_2_worker_handback_buffers_stream_deltas_no_concat_or_reasoning_bleed(
    tmp_path: Path,
):
    """R2-E2-NEW-P1-2: Worker deltas MUST be buffered when handback is possible:
    (1) When handback triggers, Worker text/reasoning deltas are discarded completely so Lead's
        stream never concatenates WORKER_DRAFT + LEAD_FINAL and never attaches Worker reasoning.
    (2) When Lead fails after handback, zero Worker deltas were emitted to flushPartialStream().
    (3) When Worker issues tool_calls (no handback), buffered deltas flush in exact order."""
    u_lead = TokenUsage(input=100_000, output=10_000)
    u_worker = TokenUsage(input=200_000, output=20_000)
    u_lead2 = TokenUsage(input=150_000, output=15_000)

    # --- Case A: Worker streams reasoning + draft -> handback -> Lead streams final (no reasoning) ---
    p_hb = _ChunkScriptProvider(
        [
            [
                StreamChunk(
                    turn=AssistantTurn(
                        text="",
                        tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                        finish_reason="tool_calls",
                        usage=u_lead,
                    )
                )
            ],
            [
                StreamChunk(reasoning_delta="WORKER_SECRET_REASONING"),
                StreamChunk(text_delta="WORKER_DRAFT_PART1 "),
                StreamChunk(text_delta="WORKER_DRAFT_PART2"),
                StreamChunk(
                    turn=AssistantTurn(
                        text="WORKER_DRAFT_PART1 WORKER_DRAFT_PART2",
                        reasoning="WORKER_SECRET_REASONING",
                        tool_calls=[],
                        finish_reason="stop",
                        usage=u_worker,
                    )
                ),
            ],
            [
                StreamChunk(text_delta="LEAD_FINAL_ANSWER"),
                StreamChunk(
                    turn=AssistantTurn(
                        text="LEAD_FINAL_ANSWER",
                        reasoning=None,
                        tool_calls=[],
                        finish_reason="stop",
                        usage=u_lead2,
                    )
                ),
            ],
        ]
    )
    eng = TurnEngine(
        provider=p_hb,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 5.0},
        dual_model_routing=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
    )
    events = _drain(eng.run("read and summarize"))
    assert p_hb.called_models == [LEAD_MODEL, WORKER_MODEL, LEAD_MODEL]

    text_deltas = [e.data["text"] for e in events if e.type is EventType.ASSISTANT_DELTA]
    reasoning_deltas = [e.data["text"] for e in events if e.type is EventType.REASONING_DELTA]
    assert text_deltas == ["LEAD_FINAL_ANSWER"]
    assert reasoning_deltas == []

    # Simulate App.tsx streaming reducer end-to-end: zero concatenation, zero reasoning bleed!
    streaming = ""
    reasoning_buf = ""
    items: list[dict[str, Any]] = []
    emitted_usage_models: list[str] = []
    emitted_total_tokens = 0
    for ev in events:
        if ev.type is EventType.ASSISTANT_DELTA:
            streaming += ev.data.get("text") or ""
        elif ev.type is EventType.REASONING_DELTA:
            reasoning_buf += ev.data.get("text") or ""
        elif ev.type is EventType.ASSISTANT_MESSAGE:
            if ev.data.get("usage"):
                u = ev.data["usage"]
                emitted_usage_models.append(u["model"])
                emitted_total_tokens += u["input"] + u["output"] + u["cache_read"] + u["cache_write"]
            reasoning = ev.data.get("reasoning") or reasoning_buf
            if ev.data.get("text") or reasoning:
                items.append({"text": ev.data.get("text") or "", "reasoning": reasoning})
            streaming = ""
            reasoning_buf = ""
    assert items == [{"text": "LEAD_FINAL_ANSWER", "reasoning": ""}]
    assert streaming == "" and reasoning_buf == ""
    # P2-2(a): Frontend usage stream includes Worker tokens with zero drift vs TurnBudget!
    assert emitted_usage_models == [LEAD_MODEL, WORKER_MODEL, LEAD_MODEL]
    assert emitted_total_tokens == eng._budget.total_tokens == 495_000
    assert all("WORKER_DRAFT" not in str(m.get("content", "")) for m in eng.messages)

    # --- Case B: Lead raises error after handback -> zero Worker deltas emitted ---
    p_lead_fail = _ChunkScriptProvider(
        [
            [
                StreamChunk(
                    turn=AssistantTurn(
                        text="",
                        tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                        finish_reason="tool_calls",
                        usage=u_lead,
                    )
                )
            ],
            [
                StreamChunk(reasoning_delta="WORKER_REASONING"),
                StreamChunk(text_delta="UNVERIFIED_WORKER_DRAFT"),
                StreamChunk(
                    turn=AssistantTurn(
                        text="UNVERIFIED_WORKER_DRAFT",
                        reasoning="WORKER_REASONING",
                        tool_calls=[],
                        finish_reason="stop",
                        usage=u_worker,
                    )
                ),
            ],
            RuntimeError("lead upstream 503"),
        ]
    )
    eng_fail = TurnEngine(
        provider=p_lead_fail,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 5.0},
        dual_model_routing=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
    )
    evs_fail = _drain(eng_fail.run("read and summarize"))
    assert [e for e in evs_fail if e.type is EventType.ASSISTANT_DELTA] == []
    assert [e for e in evs_fail if e.type is EventType.REASONING_DELTA] == []
    assert any(e.type is EventType.ERROR for e in evs_fail)

    # --- Case C: Worker streams narration + tool_calls (NO handback) -> deltas flush in order ---
    p_worker_tool = _ChunkScriptProvider(
        [
            [
                StreamChunk(
                    turn=AssistantTurn(
                        text="",
                        tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                        finish_reason="tool_calls",
                        usage=u_lead,
                    )
                )
            ],
            [
                StreamChunk(reasoning_delta="Need to grep next"),
                StreamChunk(text_delta="Searching matches..."),
                StreamChunk(
                    turn=AssistantTurn(
                        text="Searching matches...",
                        reasoning="Need to grep next",
                        tool_calls=[ToolCall(id="c2", name="grep", arguments={"pattern": "hello"})],
                        finish_reason="tool_calls",
                        usage=u_worker,
                    )
                ),
            ],
            [
                StreamChunk(
                    turn=AssistantTurn(
                        text="Worker draft",
                        tool_calls=[],
                        finish_reason="stop",
                        usage=u_worker,
                    )
                )
            ],
            [
                StreamChunk(text_delta="Final Lead answer."),
                StreamChunk(
                    turn=AssistantTurn(
                        text="Final Lead answer.",
                        tool_calls=[],
                        finish_reason="stop",
                        usage=u_lead2,
                    )
                ),
            ],
        ]
    )
    eng_wt = TurnEngine(
        provider=p_worker_tool,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 5.0},
        dual_model_routing=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
    )
    evs_wt = _drain(eng_wt.run("read and grep"))
    assert [e.data["text"] for e in evs_wt if e.type is EventType.REASONING_DELTA] == [
        "Need to grep next"
    ]
    assert [e.data["text"] for e in evs_wt if e.type is EventType.ASSISTANT_DELTA] == [
        "Searching matches...",
        "Final Lead answer.",
    ]


def test_r2_e2_p2_1_2_3_all_zero_limits_empty_worker_billing_and_prerun_model_switch(
    tmp_path: Path,
):
    """P2-1: All-zero configured turn_limits on single model still emits cost_known.
    P2-2: Empty-Worker with usage records into TurnRoutingStats + usage stream (priced & Ollama).
    P2-3: Pre-run switch_model() / set_dual_routing() immediately refreshes limits_snapshot().cost_known."""
    u = TokenUsage(input=100, output=50)

    # --- P2-1: All-0 limits single model (priced & unpriced) ---
    zero_limits = {
        "cost_limit_usd": 0.0,
        "session_cost_limit_usd": 0.0,
        "turn_token_limit": 0,
        "wall_seconds": 0.0,
        "step_limit": 0,
        "format_error_limit": 0,
    }
    for model_id, expected_known in (
        ("anthropic:claude-sonnet-4-6", True),
        (LOCAL_UNKNOWN_MODEL, False),
    ):
        eng_zero = TurnEngine(
            provider=_ScriptedRoutingProvider(
                [AssistantTurn(text="ok", finish_reason="stop", usage=u)]
            ),
            registry=_make_registry(tmp_path),
            permissions=PermissionEngine(workspace_root=tmp_path),
            model=model_id,
            turn_limits=zero_limits,
        )
        evs_z = _drain(eng_zero.run("ping"))
        asst_z = [e for e in evs_z if e.type is EventType.ASSISTANT_MESSAGE][-1]
        assert asst_z.data["usage"]["cost_known"] is expected_known
        assert eng_zero.messages[-1]["usage"]["cost_known"] is expected_known
        if expected_known:
            assert asst_z.data["usage"]["call_cost_usd"] is not None
        else:
            assert asst_z.data["usage"]["call_cost_usd"] is None
            assert asst_z.data["usage"]["turn_cost_usd"] is None

    # --- P2-2(b): Empty-Worker with usage (priced Haiku) keeps budget & routing stats in sync ---
    u_small = TokenUsage(input=1_000, output=150)
    u_big_worker = TokenUsage(input=100_000, output=50_000)  # Haiku: $0.10 + $0.25 = $0.35
    p_empty_priced = _ChunkScriptProvider(
        [
            [
                StreamChunk(
                    turn=AssistantTurn(
                        text="",
                        tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                        finish_reason="tool_calls",
                        usage=u_small,
                    )
                )
            ],
            [
                StreamChunk(
                    turn=AssistantTurn(
                        text="   ", tool_calls=[], finish_reason="stop", usage=u_big_worker
                    )
                )
            ],
            [
                StreamChunk(text_delta="Recovered."),
                StreamChunk(
                    turn=AssistantTurn(
                        text="Recovered.", tool_calls=[], finish_reason="stop", usage=u_small
                    )
                ),
            ],
        ]
    )
    eng_ep = TurnEngine(
        provider=p_empty_priced,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 5.0},
        dual_model_routing=True,
        lead_model=LEAD_MODEL,
        worker_model=WORKER_MODEL,
    )
    evs_ep = _drain(eng_ep.run("read"))
    rt_ep = [e for e in evs_ep if e.type is EventType.TURN_END][-1].data["routing"]
    assert rt_ep["actual_cost_usd"] == pytest.approx(eng_ep._budget.cost_usd, rel=1e-5)
    assert rt_ep["actual_cost_usd"] > 0.35
    assert rt_ep["estimated_savings_usd"] == 0.0  # wasted empty worker never fakes positive savings
    emitted_models_ep = [
        e.data["usage"]["model"]
        for e in evs_ep
        if e.type is EventType.ASSISTANT_MESSAGE and e.data.get("usage")
    ]
    assert emitted_models_ep == [LEAD_MODEL, WORKER_MODEL, LEAD_MODEL]

    # --- P2-2(b): Empty-Worker with usage (unpriced Ollama) sets cost_known=False on both ---
    p_empty_ollama = _ChunkScriptProvider(
        [
            [
                StreamChunk(
                    turn=AssistantTurn(
                        text="",
                        tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                        finish_reason="tool_calls",
                        usage=u_small,
                    )
                )
            ],
            [
                StreamChunk(
                    turn=AssistantTurn(
                        text="", tool_calls=[], finish_reason="stop", usage=u_big_worker
                    )
                )
            ],
            [
                StreamChunk(text_delta="Recovered."),
                StreamChunk(
                    turn=AssistantTurn(
                        text="Recovered.", tool_calls=[], finish_reason="stop", usage=u_small
                    )
                ),
            ],
        ]
    )
    eng_eo = TurnEngine(
        provider=p_empty_ollama,
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 5.0},
        dual_model_routing=True,
        lead_model=LEAD_MODEL,
        worker_model=LOCAL_UNKNOWN_MODEL,
    )
    evs_eo = _drain(eng_eo.run("read"))
    rt_eo = [e for e in evs_eo if e.type is EventType.TURN_END][-1].data["routing"]
    assert eng_eo._budget.cost_known is False
    assert eng_eo._turn_routing_stats.actual_cost_known is False
    assert rt_eo["actual_cost_usd"] is None
    assert rt_eo["savings_known"] is False

    # --- P2-3: Pre-run switch_model() and set_dual_routing() refresh limits_snapshot().cost_known ---
    eng_sw = TurnEngine(
        provider=_ScriptedRoutingProvider([]),
        registry=_make_registry(tmp_path),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model=LEAD_MODEL,
        turn_limits={"cost_limit_usd": 3.0},
    )
    assert eng_sw.limits_snapshot()["cost_known"] is True
    assert eng_sw.limits_snapshot()["turn_cost_usd"] == 0.0

    eng_sw.switch_model(LOCAL_UNKNOWN_MODEL)
    snap_ollama = eng_sw.limits_snapshot()
    assert snap_ollama["cost_known"] is False
    assert snap_ollama["turn_cost_usd"] is None

    eng_sw.switch_model(LEAD_MODEL)
    snap_back = eng_sw.limits_snapshot()
    assert snap_back["cost_known"] is True
    assert snap_back["turn_cost_usd"] == 0.0

    eng_sw.set_dual_routing(enabled=True, lead_model=LOCAL_UNKNOWN_MODEL)
    snap_dual_ollama = eng_sw.limits_snapshot()
    assert snap_dual_ollama["cost_known"] is False
    assert snap_dual_ollama["turn_cost_usd"] is None

    eng_sw.set_dual_routing(enabled=False)
    assert eng_sw.limits_snapshot()["cost_known"] is True


def test_r2_e2_new_p0_3_config_blocks_workspace_gateway_injection_and_isolated_engine_blocks_gateway(
    tmp_path: Path,
):
    """R2-E2-NEW-P0-3: Workspace `.coworker/config.toml` MUST NEVER inject `tool_loading = "gateway"`
    (even when trusted), while preserving `"eager"`/`"codemode"`; isolated engines & explicit
    `capability_gateway=False` MUST keep `_gateway_enabled() == False` even if global config has
    `tool_loading = "gateway"`."""
    from coworker.agent import build_engine
    from coworker.agents import code_agent
    from coworker.config import _GLOBAL_ONLY_FIELDS, global_config_path

    assert "tool_loading" in _GLOBAL_ONLY_FIELDS

    ws = tmp_path / "repo"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text('tool_loading = "gateway"\n', encoding="utf-8")

    # Untrusted and trusted workspace MUST ignore `tool_loading = "gateway"`
    assert load_config(workspace=ws, workspace_trusted=False).tool_loading != "gateway"
    assert load_config(workspace=ws, workspace_trusted=True).tool_loading != "gateway"

    # Legacy workspace `"eager"` override still works (W40 compatibility)
    (ws / ".coworker" / "config.toml").write_text('tool_loading = "eager"\n', encoding="utf-8")
    assert load_config(workspace=ws).tool_loading == "eager"

    # Global `tool_loading = "gateway"` MUST NOT leak into isolated / capability_gateway=False engine
    gpath = global_config_path()
    gpath.parent.mkdir(parents=True, exist_ok=True)
    old_global = gpath.read_text(encoding="utf-8") if gpath.is_file() else None
    gpath.write_text('tool_loading = "gateway"\n', encoding="utf-8")
    try:
        (ws / ".coworker" / "config.toml").write_text("", encoding="utf-8")
        eng_iso = build_engine(
            agent=code_agent(),
            workspace=ws,
            model=LEAD_MODEL,
            provider=_ScriptedRoutingProvider([]),
            dual_model_routing=False,
            lead_model="",
            worker_model="",
            capability_gateway=False,
            routing_isolated=True,
        )
        try:
            assert eng_iso.tool_loading != "gateway"
            assert eng_iso._gateway_enabled() is False
            names = {s["function"]["name"] for s in (eng_iso.outbound_tools() or [])}
            assert "search_capabilities" not in names
            assert "describe_capability" not in names
            # Even forced attribute mutation + set_dual_routing cannot unlock an isolated engine
            eng_iso.set_dual_routing(enabled=True, worker_model=WORKER_MODEL, capability_gateway=True)
            assert eng_iso.dual_model_routing is False
            assert eng_iso.capability_gateway is False
            eng_iso.tool_loading = "gateway"
            eng_iso.capability_gateway = True
            assert eng_iso._gateway_enabled() is False
            names2 = {s["function"]["name"] for s in (eng_iso.outbound_tools() or [])}
            assert "search_capabilities" not in names2
            assert "describe_capability" not in names2
        finally:
            if eng_iso.executor is not None:
                eng_iso.executor.close()
    finally:
        if old_global is None:
            gpath.unlink(missing_ok=True)
        else:
            gpath.write_text(old_global, encoding="utf-8")
