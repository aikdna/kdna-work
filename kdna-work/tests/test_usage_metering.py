"""Upgrade plan phase-0 §7② — model-call metering and budget visibility.

Owner invariant (plan §1 #4 「不中途要额度」): a user with tokens gets the whole task, so
the ledger counts every real model call and the optional ceiling is a LOUD, RESUMABLE
failure — never a silent abort and never a mid-task quota prompt.

Every test drives a REAL ``ProviderRouter`` whose client is a stub, so the path under test
is exactly the production wiring (the router is the single provider the manager hands to
engine / title / compaction / subagent code) and no external model is called.

Five call paths are covered, one test each:

* main session turn      — ``test_main_turn_counted``
* title generation       — ``test_title_path_counted_and_red_to_green``
* context compaction     — ``test_compaction_path_counted``
* retry after an error   — ``test_retry_path_counted``
* durable resume         — ``test_resume_path_counted``
* subagent child run     — ``test_subagent_path_counted``
"""

from __future__ import annotations

import asyncio
import time

import pytest

from coworker import usage
from coworker.compaction import summarize_span
from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ProviderRouter,
    StreamChunk,
    ToolCall,
)
from coworker.providers.base import TokenUsage
from coworker.server.manager import SessionManager
from coworker.subagents.core import COMPLETED, SubagentStore
from coworker.subagents.runner import SubagentRunner
from coworker.tools import ToolRegistry


# --------------------------------------------------------------------------- #
# stubs + helpers
# --------------------------------------------------------------------------- #


class StubClient(ProviderClient):
    """Scripted provider client: chat turns, title turns, summarizer turns.

    ``usage_on`` controls what the model "reports": a TokenUsage (metered) or None
    (provider silent → the ledger must record the call as unknown, never as free).
    """

    def __init__(self, turns, *, titles=None, summaries=None, usage_on=True):
        self._turns = list(turns)
        self._titles = list(titles or [])
        self._summaries = list(summaries or [])
        self.usage_on = usage_on
        self.calls: list[dict] = []

    def _usage(self):
        if not self.usage_on:
            return None
        # Fixed, deterministic counters: every stub call reports the same four numbers.
        return TokenUsage(input=100, output=20, cache_read=5, cache_write=0)

    def complete(self, *, model, messages, tools=None, **settings):
        head = str((messages or [{}])[0].get("content", ""))
        kind = "chat"
        if "title chat sessions" in head:
            kind = "title"
        elif "compacting an AI coworker" in head:
            kind = "summary"
        self.calls.append({"kind": kind, "model": model})
        if kind == "title":
            text = self._titles.pop(0) if self._titles else "Stub Title"
        elif kind == "summary":
            text = self._summaries.pop(0) if self._summaries else "## summary\nstub"
        else:
            if not self._turns:
                raise RuntimeError("stub provider ran out of scripted turns")
            turn = self._turns.pop(0)
            if isinstance(turn, Exception):
                raise turn
            if turn.usage is None:
                turn.usage = self._usage()
            return turn
        return AssistantTurn(text=text, finish_reason="stop", usage=self._usage())

    def stream(self, *, model, messages, tools=None, **settings):
        turn = self.complete(model=model, messages=messages, tools=tools, **settings)
        yield StreamChunk(text_delta=turn.text or "")
        yield StreamChunk(turn=turn)

    def capabilities(self, model):
        return ModelCapabilities()


def _router(monkeypatch, client) -> ProviderRouter:
    """A real router whose lazily-built client is the stub (the production choke point)."""
    monkeypatch.setattr(
        "coworker.providers.router.build_provider_client",
        lambda name, profile, secrets: client,
    )
    return ProviderRouter(secrets=None, default_provider="openai")


def _ledger() -> usage.UsageLedger:
    """The process ledger for this test's isolated state dir (set by conftest)."""
    return usage.default_ledger()


def _engine(tmp_path, provider, *, session_id="s1", messages=None, agent="code"):
    engine = TurnEngine(
        provider=provider,
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="stub-model",
        messages=messages,
    )
    # agent.build_engine stamps exactly these fields post-construction (agent.py); do the
    # same here so the session/employee attribution is exercised, not faked.
    engine.audit_context = {
        "session_id": session_id,
        "agent": agent,
        "workspace": str(tmp_path),
    }
    engine.agent_name = agent
    return engine


async def _arun(engine, text="hello"):
    """Drive one turn on the test's own event loop — the same shape the server uses.

    Deliberately NOT one ``asyncio.run`` per turn: ``asyncio.Event`` is loop-bound, so
    driving a live engine from two different loops trips the engine's stop-race (a
    pre-existing property, unrelated to metering)."""
    return [event async for event in engine.run(text)]


async def _manager_turn(mgr: SessionManager, sid: str, text: str) -> None:
    """One user turn the way the server drives it, then wait out the fire-and-forget
    title call (copied from tests/test_autotitle.py)."""
    engine = mgr.get_engine(sid, agent="chat")
    mgr.mark_running(sid)
    async for _ in engine.run(text):
        pass
    mgr.save(sid, engine)
    mgr.mark_idle(sid)
    deadline = time.time() + 5.0
    while sid in mgr._autotitle_inflight and time.time() < deadline:
        await asyncio.sleep(0.005)


# --------------------------------------------------------------------------- #
# path 1 — main session turn
# --------------------------------------------------------------------------- #


async def test_main_turn_counted(tmp_path, monkeypatch):
    client = StubClient([AssistantTurn(text="hi", finish_reason="stop")])
    engine = _engine(tmp_path, _router(monkeypatch, client), session_id="s-main")
    assert _ledger().totals(session_id="s-main")["calls"] == 0

    await _arun(engine)

    totals = _ledger().totals(session_id="s-main")
    assert client.calls == [{"kind": "chat", "model": "stub-model"}]
    assert totals["calls"] == 1
    assert totals["by_purpose"] == {usage.PURPOSE_MAIN: 1}
    call = _ledger().rows(session_id="s-main")[0]
    assert call["provider"] == "openai"
    assert call["model"] == "stub-model"
    assert call["employee"] == "code"
    assert call["scope"] == str(tmp_path)
    assert call["input_tokens"] == 100 and call["output_tokens"] == 20
    assert call["cache_read_tokens"] == 5 and call["total_tokens"] == 125
    assert call["usage_known"] and call["outcome"] == "ok" and call["streamed"]


# --------------------------------------------------------------------------- #
# path 2 — title generation (the named red→green case)
# --------------------------------------------------------------------------- #


async def test_title_path_counted_and_red_to_green(tmp_path, monkeypatch):
    client = StubClient(
        [AssistantTurn(text="sure", finish_reason="stop")], titles=["Japan Trip Planning"]
    )
    mgr = SessionManager(workspace=tmp_path, provider=_router(monkeypatch, client))
    ledger = _ledger()
    assert ledger.totals(session_id="s-title")["calls"] == 0  # RED before the wiring

    await _manager_turn(mgr, "s-title", "help me plan a trip to japan")

    totals = ledger.totals(session_id="s-title")
    # Exactly two real calls: the turn itself + the auto-title completion.
    assert [c["kind"] for c in client.calls] == ["chat", "title"]
    assert totals["calls"] == 2
    assert totals["by_purpose"] == {usage.PURPOSE_MAIN: 1, usage.PURPOSE_TITLE: 1}
    title_rows = ledger.rows(session_id="s-title", purpose=usage.PURPOSE_TITLE)
    assert len(title_rows) == 1
    assert title_rows[0]["usage_known"] == 1
    assert mgr.session_store.title_state("s-title")["auto_title"] == "Japan Trip Planning"


# --------------------------------------------------------------------------- #
# path 3 — context compaction (summarizer call)
# --------------------------------------------------------------------------- #


def _long_history(turns=8, bulk=1500):
    msgs = [{"role": "system", "content": "be helpful"}]
    for i in range(turns):
        msgs.append({"role": "user", "content": f"request {i}"})
        msgs.append({"role": "assistant", "content": f"answer {i} " + "x" * bulk})
    return msgs


async def test_compaction_path_counted(tmp_path, monkeypatch):
    client = StubClient(
        [AssistantTurn(text="done", finish_reason="stop")],
        summaries=["## Primary request\nkeep going"],
    )
    engine = _engine(
        tmp_path, _router(monkeypatch, client), session_id="s-compact",
        messages=_long_history(), agent="cowork",
    )
    engine.compaction_settings = lambda: {
        "cap_tokens": 400,
        "threshold_pct": 0.8,
        "context_window": 100_000,
    }

    events = await _arun(engine, "continue")

    assert any(e.type == EventType.COMPACTED for e in events)
    assert [c["kind"] for c in client.calls] == ["summary", "chat"]
    totals = _ledger().totals(session_id="s-compact")
    assert totals["calls"] == 2
    assert totals["by_purpose"] == {usage.PURPOSE_COMPACTION: 1, usage.PURPOSE_MAIN: 1}
    summary_row = _ledger().rows(session_id="s-compact", purpose=usage.PURPOSE_COMPACTION)[0]
    assert summary_row["model"] == "stub-model"
    assert summary_row["employee"] == "cowork"  # inherits the turn's attribution


def test_compaction_summarizer_counts_when_called_directly(tmp_path, monkeypatch):
    """`summarize_span` is also called by other surfaces — the compaction tag is
    self-contained there, not dependent on the engine's ambient scope."""
    client = StubClient([], summaries=["## summary\nok"])
    router = _router(monkeypatch, client)
    with usage.scope(session_id="s-direct", purpose=usage.PURPOSE_MAIN):
        text = summarize_span(router, "stub-model", [{"role": "user", "content": "x"}])
    assert text.startswith("## summary")
    totals = _ledger().totals(session_id="s-direct")
    assert totals["by_purpose"] == {usage.PURPOSE_COMPACTION: 1}


# --------------------------------------------------------------------------- #
# path 4 — retry after a provider error
# --------------------------------------------------------------------------- #


async def test_retry_path_counted(tmp_path, monkeypatch):
    client = StubClient([AssistantTurn(text="recovered", finish_reason="stop")])
    engine = _engine(tmp_path, _router(monkeypatch, client), session_id="s-retry")
    # The state a retry starts from: the failed turn's error notice is the tail.
    engine.messages.append({"role": "notice", "kind": "error", "text": "boom"})
    assert _ledger().totals(session_id="s-retry")["calls"] == 0

    events = [event async for event in engine.retry()]

    assert any(e.type == EventType.TURN_END for e in events)
    totals = _ledger().totals(session_id="s-retry")
    assert totals["calls"] == 1
    assert totals["by_purpose"] == {usage.PURPOSE_RETRY: 1}


# --------------------------------------------------------------------------- #
# path 5 — durable resume of a suspended turn
# --------------------------------------------------------------------------- #


async def test_resume_path_counted(tmp_path, monkeypatch):
    client = StubClient([AssistantTurn(text="finished", finish_reason="stop")])
    engine = _engine(tmp_path, _router(monkeypatch, client), session_id="s-resume")
    # A suspended turn: trailing assistant tool_call with no tool result (the durable
    # resume anchor). `ask_user` is intercepted before the permission engine, so this
    # test isolates the resume→model-call path from the permission layer.
    engine.messages.extend(
        [
            {"role": "user", "content": "do the thing"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "ask_user",
                            "arguments": '{"question": "which one?"}',
                        },
                    }
                ],
            },
        ]
    )

    events = [event async for event in engine.resume()]

    assert any(e.type == EventType.TURN_END for e in events)
    totals = _ledger().totals(session_id="s-resume")
    assert totals["calls"] == 1
    assert totals["by_purpose"] == {usage.PURPOSE_RESUME: 1}


# --------------------------------------------------------------------------- #
# path 6 — subagent child run
# --------------------------------------------------------------------------- #


def test_subagent_path_counted(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir()
    client = StubClient([AssistantTurn(text="subagent done", finish_reason="stop")])
    runner = SubagentRunner(
        workspace=tmp_path / "ws",
        provider=_router(monkeypatch, client),
        model="stub-model",
        store=SubagentStore(tmp_path / "ws"),
    )

    record = runner.spawn({"description": "review the change"})

    assert record["state"] == COMPLETED
    rows = _ledger().rows(purpose=usage.PURPOSE_SUBAGENT)
    assert len(rows) == 1
    assert rows[0]["scope"] == f"subagent:{record['subagent_id']}"
    assert rows[0]["employee"] == f"subagent:{record['subagent_id']}"
    assert rows[0]["usage_known"] == 1


# --------------------------------------------------------------------------- #
# "missing usage ≠ free"
# --------------------------------------------------------------------------- #


async def test_silent_provider_recorded_as_unknown_not_free(tmp_path, monkeypatch):
    client = StubClient(
        [
            AssistantTurn(text="no usage reported", finish_reason="stop"),
            AssistantTurn(text="with usage", finish_reason="stop"),
        ],
        usage_on=False,
    )
    engine = _engine(tmp_path, _router(monkeypatch, client), session_id="s-unknown")
    await _arun(engine, "first")

    totals = _ledger().totals(session_id="s-unknown")
    assert totals["calls"] == 1
    assert totals["unknown_calls"] == 1
    assert totals["known_calls"] == 0
    assert totals["total_tokens"] == 0
    assert totals["tokens_exclude_unknown_calls"] is True
    row = _ledger().rows(session_id="s-unknown")[0]
    assert row["usage_known"] == 0
    assert row["input_tokens"] is None and row["total_tokens"] is None

    # A second call whose provider DOES report usage must not absorb the unknown one.
    client.usage_on = True
    await _arun(engine, "second")
    totals = _ledger().totals(session_id="s-unknown")
    assert totals["calls"] == 2 and totals["unknown_calls"] == 1
    assert totals["total_tokens"] == 125  # only the known call contributes


# --------------------------------------------------------------------------- #
# queries + exports (per-session / today / per-employee)
# --------------------------------------------------------------------------- #


async def test_summary_and_export_by_session_day_employee(tmp_path, monkeypatch):
    client = StubClient(
        [
            AssistantTurn(text="a", finish_reason="stop"),
            AssistantTurn(text="b", finish_reason="stop"),
        ]
    )
    router = _router(monkeypatch, client)
    await _arun(_engine(tmp_path, router, session_id="s-x", agent="code"), "one")
    await _arun(_engine(tmp_path, router, session_id="s-y", agent="cowork"), "two")
    ledger = _ledger()

    session = ledger.summary(session_id="s-x")
    assert session["totals"]["calls"] == 1
    today = ledger.summary(window="day")
    assert today["totals"]["calls"] == 2
    by_employee = ledger.summary(window="total", group_by="employee")
    assert {g["key"]: g["totals"]["calls"] for g in by_employee["groups"]} == {
        "code": 1,
        "cowork": 1,
    }
    by_purpose = ledger.summary(window="total", group_by="purpose")
    assert {g["key"]: g["totals"]["calls"] for g in by_purpose["groups"]} == {
        usage.PURPOSE_MAIN: 2
    }

    as_json = ledger.export(fmt="json", session_id="s-y")
    assert '"session_id": "s-y"' in as_json
    as_csv = ledger.export(fmt="csv", session_id="s-y")
    assert as_csv.splitlines()[0].startswith("ts,at,call_id,day,session_id")
    assert "s-y" in as_csv and as_csv.count("\n") == 2


async def test_cli_summary_and_export(tmp_path, monkeypatch, capsys):
    client = StubClient([AssistantTurn(text="hi", finish_reason="stop")])
    await _arun(_engine(tmp_path, _router(monkeypatch, client), session_id="s-cli"), "hello")

    assert usage.main(["summary", "--session", "s-cli"]) == 0
    out = capsys.readouterr().out
    assert "model calls for s-cli: 1" in out
    assert "in 100 / out 20" in out

    assert usage.main(["export", "--session", "s-cli", "--format", "csv"]) == 0
    assert "s-cli" in capsys.readouterr().out

    assert usage.main(["limits"]) == 0
    assert "off (default" in capsys.readouterr().out


async def test_cost_estimates_only_when_a_price_table_is_configured(tmp_path, monkeypatch):
    client = StubClient(
        [
            AssistantTurn(text="hi", finish_reason="stop"),
            AssistantTurn(text="again", finish_reason="stop"),
        ]
    )
    await _arun(_engine(tmp_path, _router(monkeypatch, client), session_id="s-cost"), "hello")
    ledger = _ledger()
    assert ledger.totals(session_id="s-cost")["cost_known"] is False

    price_file = tmp_path / "prices.json"
    price_file.write_text(
        '{"stub-model": {"input": 3.0, "output": 15.0, "cache_read": 0.3}}',
        encoding="utf-8",
    )
    ledger.set_price_table(usage.load_price_table(price_file))
    totals = ledger.totals(session_id="s-cost")
    assert totals["cost_known"] is False  # already-recorded rows keep their NULL cost

    await _arun(_engine(tmp_path, _router(monkeypatch, client), session_id="s-cost"), "again")
    totals = ledger.totals(session_id="s-cost")
    assert totals["cost_known"] is True
    # 100 in @3.0 + 20 out @15.0 + 5 cache-read @0.3, per 1M tokens (sums are rounded to
    # 6 decimals at the aggregate level).
    assert totals["cost_usd"] == pytest.approx(
        (100 * 3.0 + 20 * 15.0 + 5 * 0.3) / 1e6, abs=5e-7
    )


# --------------------------------------------------------------------------- #
# optional ceiling — off by default; when on: loud, resumable, never mid-task
# --------------------------------------------------------------------------- #


async def test_limit_defaults_to_off(tmp_path, monkeypatch):
    monkeypatch.delenv("KDNWORK_USAGE_LIMIT_TOKENS", raising=False)
    monkeypatch.delenv("KDNWORK_USAGE_LIMIT_CALLS", raising=False)
    monkeypatch.delenv("KDNWORK_USAGE_LIMIT_ENABLED", raising=False)
    client = StubClient(
        [
            AssistantTurn(text="one", finish_reason="stop"),
            AssistantTurn(text="two", finish_reason="stop"),
        ]
    )
    engine = _engine(tmp_path, _router(monkeypatch, client), session_id="s-off")
    await _arun(engine, "one")
    await _arun(engine, "two")
    ledger = _ledger()
    assert ledger.limits().active is False
    assert ledger.limits().enabled is False
    assert ledger.totals(session_id="s-off")["calls"] == 2  # nothing was gated


def test_limit_from_env_and_toml(tmp_path, monkeypatch):
    monkeypatch.setenv("KDNWORK_USAGE_LIMIT_CALLS", "5")
    monkeypatch.setenv("KDNWORK_USAGE_LIMIT_WINDOW", "session")
    limits = usage.UsageLimits.from_sources()
    assert limits.enabled and limits.max_calls == 5 and limits.window == "session"

    monkeypatch.delenv("KDNWORK_USAGE_LIMIT_CALLS")
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        "[usage.limit]\nenabled = true\nmax_tokens = 1000\nwindow = \"day\"\n",
        encoding="utf-8",
    )
    limits = usage.UsageLimits.from_sources(env={}, config_path=cfg)
    assert limits.enabled and limits.max_tokens == 1000 and limits.window == "day"


async def test_limit_blocks_loudly_and_is_resumable(tmp_path, monkeypatch):
    """Reaching the ceiling must be a visible, resumable failure — not a silent stop
    and not a mid-task quota prompt (plan §1 #4)."""
    client = StubClient(
        [
            AssistantTurn(text="one", finish_reason="stop"),
            AssistantTurn(text="two", finish_reason="stop"),
        ]
    )
    engine = _engine(tmp_path, _router(monkeypatch, client), session_id="s-limit")
    asked: list[dict] = []
    approvals: list[object] = []

    async def _asker(question, _meta):
        asked.append(question)
        return None

    async def _approver(request):
        approvals.append(request)
        return ApprovalOutcome.DENY

    engine.question_asker = _asker
    engine.approver = _approver

    await _arun(engine, "first")
    ledger = _ledger()
    assert ledger.totals(session_id="s-limit")["calls"] == 1
    ledger.set_limits(usage.UsageLimits(enabled=True, max_calls=1, window="session"))

    events = await _arun(engine, "second")

    errors = [e for e in events if e.type == EventType.ERROR]
    assert len(errors) == 1, "the gate must surface as a visible ERROR event"
    message = errors[0].data["error"]
    assert "usage limit reached" in message.lower()
    assert "no model call was made" in message
    assert "Resume path" in message
    assert str(ledger.path) in message
    # Nothing was sent to the model and nothing interrupted the task silently.
    assert len(client.calls) == 1
    assert ledger.totals(session_id="s-limit")["calls"] == 1
    # It must never pop a mid-task "give me more quota" prompt.
    assert asked == []
    assert approvals == []

    # Resume path: lift the ceiling, re-run the same session → it continues and counts.
    ledger.set_limits(usage.UsageLimits(enabled=False))
    await _arun(engine, "second")
    assert len(client.calls) == 2
    assert ledger.totals(session_id="s-limit")["calls"] == 2
    assert "second" in " ".join(
        str(m.get("content")) for m in engine.messages if m.get("role") == "user"
    )

def test_limit_error_is_not_rewritten_by_the_friendly_error_layer():
    from coworker.providers.errors import friendly_model_error

    exc = usage.UsageLimitExceeded("Configured usage limit reached for window 'day'")
    assert friendly_model_error("stub-model", exc) is None


# --------------------------------------------------------------------------- #
# first-run local demo turn — audit fix 2026-09-19 P0-2
# --------------------------------------------------------------------------- #


class _DemoManager:
    """The slice of `SessionManager` the local-setup routes read (no server needed)."""

    def __init__(self, workspace, provider, *, model="ollama:fake"):
        self.current_workspace = str(workspace)
        self.provider = provider
        self.model = model
        self.secrets = {"provider:ollama": {"base_url": "http://127.0.0.1:11434"}}


def _demo_endpoint(manager):
    from fastapi import FastAPI

    from coworker.server.local_setup_routes import register_local_setup_routes

    app = FastAPI()
    register_local_setup_routes(app, manager)
    route = next(r for r in app.routes if getattr(r, "path", "") == "/v1/local-setup/demo")
    return route.endpoint


def test_local_setup_demo_turn_is_metered_through_the_router(tmp_path, monkeypatch):
    """RED before the fix: the endpoint built its own `OllamaProvider` and called
    `complete()` directly, so the ledger gained 0 rows (probe_metering measured
    `after - before = 0`). GREEN: the same call through the manager's provider — the
    single metered chokepoint — adds exactly one row, tagged `purpose=local_setup`.
    """
    client = StubClient([AssistantTurn(text="事实准确性优先", finish_reason="stop")])
    router = _router(monkeypatch, client)
    manager = _DemoManager(tmp_path, router)
    monkeypatch.setattr(
        "coworker.server.local_setup_routes.active_capsule_block",
        lambda ws, compact=False: "CAPSULE BLOCK",
    )
    ledger = _ledger()
    before = len(ledger.rows())

    payload = _demo_endpoint(manager)({"model": "ollama:fake"})

    after = len(ledger.rows())
    assert payload["ok"] is True, payload
    assert payload["reply"] == "事实准确性优先"
    assert after - before == 1, "the demo turn spent a real model call off the ledger"
    row = ledger.rows(limit=1)[0]
    assert row["purpose"] == usage.PURPOSE_LOCAL_SETUP, row
    assert row["usage_known"] == 1, row
    assert row["input_tokens"] == 100 and row["output_tokens"] == 20, row
    # The measured B1 path is unchanged: the router still strips the `ollama:` prefix and
    # hands the bare model name to the native Ollama client.
    assert client.calls == [{"kind": "chat", "model": "fake"}], client.calls
