"""Phase 2 Slice B3 tests: out-of-band POSIX hard killswitch, pending approval revocation,
built-in model price table, $3.0 cost circuit breaker, unknown-model token fallback,
cumulative session cost ceiling, decoupled step/attempt counters, and workspace_safe updates.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from coworker import usage
from coworker.config import VALID_WEB_SEARCH_PROVIDERS, Config
from coworker.engine import ATTEMPT_ROUNDS_CODE, TurnEngine
from coworker.events import EventType
from coworker.permissions import ActionApprovalStore, Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.providers.base import TokenUsage
from coworker.tools import ToolRegistry
from coworker.tools.shell import (
    LocalExecutor,
    _is_safe_posix_pgid,
    _kill_posix_pgid,
    shell_tools,
)
from coworker.turn_limits import (
    DEFAULT_SESSION_COST_LIMIT_USD,
    DEFAULT_TURN_TOKEN_LIMIT,
    STOP_CODE_COST,
    STOP_CODE_SESSION_COST,
    STOP_CODE_STEP,
    STOP_CODE_TOKEN,
    TurnBudget,
)
from coworker.workspace_safe import (
    PROFILE_WORKSPACE_SAFE,
    _WORKSPACE_SAFE_WRITE_TOOLS,
    evaluate_workspace_safe_action,
)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _wait_for_pid_file(path: Path, *, timeout: float = 5.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            raw = path.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                return int(raw)
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for pid file {path}")


def _wait_pid_dead(pid: int, *, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.02)
    return not _pid_alive(pid)


def _grandchild_script_cmd(child_pid_file: Path, grandchild_pid_file: Path) -> str:
    """Spawn a child + grandchild process that BOTH ignore SIGTERM and sleep 60s."""
    grandchild_code = (
        "import os, signal, sys, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "open(sys.argv[1], 'w').write(str(os.getpid())); "
        "time.sleep(60)"
    )
    child_code = (
        "import os, signal, subprocess, sys, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "open(sys.argv[1], 'w').write(str(os.getpid())); "
        "p = subprocess.Popen([sys.executable, '-c', sys.argv[3], sys.argv[2]]); "
        "p.wait()"
    )
    return " ".join(
        map(
            shlex.quote,
            [
                sys.executable,
                "-c",
                child_code,
                str(child_pid_file),
                str(grandchild_pid_file),
                grandchild_code,
            ],
        )
    )


def _make_tool_registry(tmp_path: Path) -> tuple[ToolRegistry, list[str]]:
    registry = ToolRegistry()
    executed: list[str] = []

    def read_file(path: str = "a.txt") -> dict:
        executed.append(f"read:{path}")
        return {"path": path, "content": f"body-{len(executed)}"}

    def write_file(path: str = "out.txt", content: str = "ok") -> dict:
        executed.append(f"write:{path}")
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"path": path, "written_bytes": len(content)}

    for fn, props in (
        (read_file, {"path": {"type": "string"}}),
        (write_file, {"path": {"type": "string"}, "content": {"type": "string"}}),
    ):
        registry.register(
            fn,
            schema={
                "type": "function",
                "function": {
                    "name": fn.__name__,
                    "parameters": {"type": "object", "properties": props},
                },
            },
        )
    return registry, executed


class _ScriptedUsageProvider(ProviderClient):
    """Deterministic scripted provider that emits tool calls with explicit TokenUsage."""

    def __init__(self, turns: list[AssistantTurn]):
        self._turns = list(turns)
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        if self._turns:
            return self._turns.pop(0)
        return AssistantTurn(text="finished", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _drain(agen) -> list:
    async def _go():
        return [ev async for ev in agen]

    return asyncio.run(_go())


def _turn_end(events: list) -> dict:
    ends = [e for e in events if e.type is EventType.TURN_END]
    assert ends, f"expected TURN_END event, got {[e.type for e in events]}"
    return ends[-1].data or {}


# =============================================================================
# 1. POSIX Process-Group Hard Killswitch (Foreground + Grandchildren + Background)
# =============================================================================


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-group kill test")
def test_local_executor_hard_stop_kills_sigterm_ignoring_grandchild_group(tmp_path):
    """hard_stop() escalates SIGTERM -> SIGKILL across the entire POSIX PGID, killing
    SIGTERM-ignoring child AND grandchild processes and reaping the shell cleanly."""
    executor = LocalExecutor(cwd=tmp_path, default_timeout=30)
    child_pid_file = tmp_path / "fg_child.pid"
    grandchild_pid_file = tmp_path / "fg_grandchild.pid"
    cmd = _grandchild_script_cmd(child_pid_file, grandchild_pid_file)
    outcome: dict = {}

    def _run_fg():
        outcome["result"] = executor.run(cmd, timeout=30)

    worker = threading.Thread(target=_run_fg, daemon=True)
    worker.start()
    child_pid = 0
    grandchild_pid = 0
    try:
        child_pid = _wait_for_pid_file(child_pid_file)
        grandchild_pid = _wait_for_pid_file(grandchild_pid_file)
        assert _pid_alive(child_pid), "child must be alive before hard_stop"
        assert _pid_alive(grandchild_pid), "grandchild must be alive before hard_stop"

        res = executor.hard_stop(kill_background=False)
        assert res["killed_foreground"] is True
        assert res["killed_background"] == 0
        assert len(res["killed_pids"]) == 1

        worker.join(timeout=4.0)
        assert not worker.is_alive(), "foreground run() did not exit promptly after hard_stop"
        assert outcome["result"].get("error") == "interrupted by user"
        assert "completion_state" not in outcome["result"]
        assert executor._proc.poll() is not None, "shell process must be reaped"
        assert _wait_pid_dead(child_pid), f"child pid {child_pid} survived hard_stop"
        assert _wait_pid_dead(grandchild_pid), f"grandchild pid {grandchild_pid} survived hard_stop"

        # Executor self-heals on the next explicit command.
        recovered = executor.run("echo recovered_ok")
        assert recovered["exit_code"] == 0
        assert "recovered_ok" in recovered["output"]
    finally:
        for pid in (grandchild_pid, child_pid):
            if pid > 0 and _pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        executor.hard_stop(kill_background=True)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-group kill test")
def test_hard_stop_kill_background_escalates_sigkill_on_sigterm_ignoring_bg_task(tmp_path):
    """hard_stop(kill_background=True) escalates SIGKILL on SIGTERM-ignoring background tasks
    and their grandchildren, returning accurate {killed_foreground, killed_background, killed_pids}."""
    executor = LocalExecutor(cwd=tmp_path, default_timeout=15)
    bg_child_file = tmp_path / "bg_child.pid"
    bg_grand_file = tmp_path / "bg_grand.pid"
    bg_cmd = _grandchild_script_cmd(bg_child_file, bg_grand_file)
    bg_child_pid = 0
    bg_grand_pid = 0
    try:
        started = executor.run_background(bg_cmd)
        assert started["status"] == "running"
        bg_child_pid = _wait_for_pid_file(bg_child_file)
        bg_grand_pid = _wait_for_pid_file(bg_grand_file)
        assert _pid_alive(bg_child_pid) and _pid_alive(bg_grand_pid)

        # kill_background=False kills foreground only, leaving background alive.
        fg_only = executor.hard_stop(kill_background=False)
        assert fg_only["killed_foreground"] is True
        assert fg_only["killed_background"] == 0
        assert _pid_alive(bg_child_pid) and _pid_alive(bg_grand_pid)

        # Respawn foreground shell, then kill both foreground and background together.
        assert executor.run("echo alive")["exit_code"] == 0
        both = executor.hard_stop(kill_background=True)
        assert both["killed_foreground"] is True
        assert both["killed_background"] == 1
        assert len(both["killed_pids"]) == 2
        assert _wait_pid_dead(bg_child_pid), "background child survived hard_stop(kill_background=True)"
        assert _wait_pid_dead(bg_grand_pid), "background grandchild survived hard_stop(kill_background=True)"
    finally:
        for pid in (bg_grand_pid, bg_child_pid):
            if pid > 0 and _pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        executor.hard_stop(kill_background=True)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PGID safety guard test")
def test_posix_pgid_guard_never_kills_own_process_group_and_handles_os_errors(monkeypatch):
    """Safety: _kill_posix_pgid must never signal os.getpgrp() and must survive
    ProcessLookupError / PermissionError without crashing."""
    own_pgrp = os.getpgrp()
    assert _is_safe_posix_pgid(own_pgrp) is False
    assert _is_safe_posix_pgid(os.getpid()) is False
    assert _is_safe_posix_pgid(0) is False
    assert _is_safe_posix_pgid(-1) is False

    signals_sent: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: signals_sent.append((pgid, sig)))
    fake_self = SimpleNamespace(pid=own_pgrp, poll=lambda: None, wait=lambda timeout=None: 0)
    assert _kill_posix_pgid(fake_self, grace_seconds=0.01) is False
    assert signals_sent == []

    # PermissionError / ProcessLookupError must never crash cleanup.
    for exc_cls in (ProcessLookupError, PermissionError):
        def _raise(_pgid, _sig, _exc=exc_cls):
            raise _exc("simulated")

        monkeypatch.setattr(os, "killpg", _raise)
        fake_other = SimpleNamespace(
            pid=own_pgrp + 99999,
            poll=lambda: None,
            terminate=lambda: (_ for _ in ()).throw(exc_cls("simulated")),
            kill=lambda: (_ for _ in ()).throw(exc_cls("simulated")),
            wait=lambda timeout=None: 0,
        )
        _kill_posix_pgid(fake_other, grace_seconds=0.0)


# =============================================================================
# 2. Engine request_interrupt(): Pending Approval Revocation + Hard Executor Stop
# =============================================================================


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-group kill test")
def test_request_interrupt_revokes_pending_approvals_and_hard_kills_executor(tmp_path):
    """request_interrupt(hard=True) revokes all unconsumed approval tokens on BOTH
    engine.approvals and engine.permissions.approvals, and hard-kills the executor."""
    executor = LocalExecutor(cwd=tmp_path, default_timeout=15)
    store = ActionApprovalStore()
    perm_store = ActionApprovalStore()
    perms = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    perms.approvals = perm_store  # type: ignore[attr-defined]

    registry = ToolRegistry()
    registry.register_all(shell_tools(executor, approvals=store))
    engine = TurnEngine(
        provider=_ScriptedUsageProvider([]),
        registry=registry,
        permissions=perms,
        model="fake",
    )
    engine.executor = executor  # type: ignore[attr-defined]
    engine.approvals = store

    bg_pid_file = tmp_path / "eng_bg.pid"
    bg_grand_file = tmp_path / "eng_bg_grand.pid"
    try:
        # Mint unconsumed approvals in both stores.
        env = executor.environment()
        token1 = store.approve("run_shell", {"command": "echo should_not_run"}, cwd=executor.cwd, env=env)
        token2 = perm_store.approve("run_shell", {"command": "echo also_revoked"}, cwd=executor.cwd, env=env)
        assert len(store.pending()) == 1
        assert len(perm_store.pending()) == 1

        # Launch a SIGTERM-ignoring background job on the engine's executor.
        started = executor.run_background(_grandchild_script_cmd(bg_pid_file, bg_grand_file))
        assert started["status"] == "running"
        bg_pid = _wait_for_pid_file(bg_pid_file)
        grand_pid = _wait_for_pid_file(bg_grand_file)
        assert _pid_alive(bg_pid) and _pid_alive(grand_pid)

        summary = engine.request_interrupt(hard=True)
        assert summary["interrupted"] is True
        assert summary["hard"] is True
        assert summary["revoked_approvals"] == 2
        assert store.pending() == []
        assert perm_store.pending() == []
        assert token1.consumed is True
        assert token2.consumed is True

        # Pre-stop approval token MUST now be refused if execution is attempted.
        with pytest.raises(Exception) as caught:
            store.verify("run_shell", {"command": "echo should_not_run"}, cwd=executor.cwd, env=env, binding=token1)
        assert getattr(caught.value, "reason", "") == "already_used"

        # Executor foreground + background + grandchild are all dead.
        assert summary["hard_stop"]["killed_foreground"] is True
        assert summary["hard_stop"]["killed_background"] == 1
        assert _wait_pid_dead(bg_pid)
        assert _wait_pid_dead(grand_pid)
    finally:
        executor.hard_stop(kill_background=True)


# =============================================================================
# 3. Built-in Mainstream Price Table & Out-of-the-Box $3.0 Cost Circuit Breaker
# =============================================================================


@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic:claude-sonnet-4-6",
        "claude-3-5-sonnet-20241022",
        "anthropic:claude-opus-4-8",
        "claude-haiku-4-5",
        "bedrock:claude/anthropic.claude-sonnet-4-6-v1:0",
        "gpt-4o",
        "gpt-4o-mini-2024-07-18",
        "gpt-5.6-sol",
        "o3",
        "o4-mini",
        "deepseek:deepseek-chat",
        "deepseek:deepseek-reasoner",
        "deepseek-v3",
        "deepseek-r1",
        "together:deepseek-ai/DeepSeek-V4-Pro",
        "kimi:kimi-k2.6",
        "moonshot-v1-32k",
        "qwen:qwen3-max",
        "qwen2.5-72b-instruct",
        "zai:glm-5.2",
        "openrouter:z-ai/glm-5.2",
        "gemini:gemini-2.5-pro",
        "vertex:gemini/gemini-3.6-flash",
    ],
)
def test_builtin_price_table_matches_mainstream_models_without_env(monkeypatch, model_id):
    monkeypatch.delenv("COWORKER_PRICING_FILE", raising=False)
    monkeypatch.delenv("KDNWORK_USAGE_PRICING_FILE", raising=False)
    assert len(usage.BUILTIN_PRICE_TABLE) >= 40
    price = usage.resolve_price(model_id)
    assert price is not None, f"expected built-in reference price for {model_id}"
    assert price.input_per_mtok > 0 and price.output_per_mtok > 0


def test_hydrogen_prices_only_the_direct_gemini_model():
    price = usage.resolve_price("gemini:gemini-4-hydrogen", env={})
    assert price == usage.Price(1.5, 7.5, 0.075)
    assert usage.resolve_price("vertex:gemini/gemini-4-hydrogen", env={}) is None


def test_builtin_price_excludes_unknown_and_ollama_and_respects_coworker_pricing_file(tmp_path, monkeypatch):
    monkeypatch.delenv("COWORKER_PRICING_FILE", raising=False)
    monkeypatch.delenv("KDNWORK_USAGE_PRICING_FILE", raising=False)

    assert usage.resolve_price("my-unlisted-custom-llm") is None
    assert usage.resolve_price("ollama:qwen3.5:4b") is None
    assert usage.resolve_price("") is None

    # COWORKER_PRICING_FILE takes highest precedence over BUILTIN_PRICE_TABLE.
    override_file = tmp_path / "coworker_prices.json"
    override_file.write_text(
        json.dumps(
            {
                "claude-sonnet-4-6": {"input": 99.0, "output": 199.0},
                "*": {"input": 50.0, "output": 100.0},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("COWORKER_PRICING_FILE", str(override_file))
    p_sonnet = usage.resolve_price("anthropic:claude-sonnet-4-6")
    assert p_sonnet is not None and p_sonnet.input_per_mtok == 99.0
    p_custom = usage.resolve_price("my-unlisted-custom-llm")
    assert p_custom is not None and p_custom.input_per_mtok == 50.0


def test_builtin_price_triggers_3usd_cost_circuit_breaker_out_of_the_box(tmp_path, monkeypatch):
    """Zero pricing env vars -> built-in Claude Sonnet price makes TurnBudget.cost_known True
    and trips the default $3.0 turn cost limit cleanly and resumably."""
    monkeypatch.delenv("COWORKER_PRICING_FILE", raising=False)
    monkeypatch.delenv("KDNWORK_USAGE_PRICING_FILE", raising=False)

    registry, _ = _make_tool_registry(tmp_path)
    # Claude Sonnet 4.6: $3/1M in, $15/1M out.
    # 400k in ($1.20) + 150k out ($2.25) = $3.45 > $3.00!
    expensive_usage = TokenUsage(input=400_000, output=150_000)
    provider = _ScriptedUsageProvider(
        [
            AssistantTurn(
                tool_calls=[ToolCall("c1", "read_file", {"path": "a.txt"})],
                finish_reason="tool_calls",
                usage=expensive_usage,
            ),
            AssistantTurn(text="resumed after raising limit", finish_reason="stop"),
        ]
    )
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="anthropic:claude-sonnet-4-6",
        turn_limits={"cost_limit_usd": 3.0, "step_limit": 100},
    )
    events = _drain(engine.run("analyze big repo"))
    end = _turn_end(events)

    assert engine._budget.cost_known is True
    assert end["status"] == STOP_CODE_COST
    assert end["stop_code"] == STOP_CODE_COST
    assert end["resumable"] is True
    assert end["cost_usd"] == pytest.approx(3.45, rel=1e-3)
    assert end["limit_usd"] == 3.0
    assert provider.calls == 1, "must stop before making a second model call"
    assert engine.session_cost_usd == pytest.approx(3.45, rel=1e-3)

    # Resumable: raising the limit and calling retry() continues and completes.
    engine.set_limits(max_cost_usd=10.0)
    resumed = _drain(engine.retry())
    assert _turn_end(resumed)["status"] == "completed"
    assert provider.calls == 2


# =============================================================================
# 4. Unknown-Model Conservative Token Fallback Circuit Breaker
# =============================================================================


def test_unknown_model_triggers_token_fallback_circuit_breaker(tmp_path, monkeypatch):
    """When no price table matches, TurnBudget falls back to turn_token_limit (default 400k)
    so unpriced models cannot burn unbounded tokens."""
    monkeypatch.delenv("COWORKER_PRICING_FILE", raising=False)
    monkeypatch.delenv("KDNWORK_USAGE_PRICING_FILE", raising=False)

    registry, _ = _make_tool_registry(tmp_path)
    # 220,000 tokens per call -> 2 calls = 440,000 >= 400,000 default turn_token_limit.
    big_tokens = TokenUsage(input=180_000, output=40_000)
    provider = _ScriptedUsageProvider(
        [
            AssistantTurn(
                tool_calls=[ToolCall("c1", "read_file", {"path": "p1.txt"})],
                finish_reason="tool_calls",
                usage=big_tokens,
            ),
            AssistantTurn(
                tool_calls=[ToolCall("c2", "read_file", {"path": "p2.txt"})],
                finish_reason="tool_calls",
                usage=big_tokens,
            ),
            AssistantTurn(text="should only run after retry", finish_reason="stop"),
        ]
    )
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="unlisted-custom-model",
        turn_limits={"cost_limit_usd": 3.0, "step_limit": 100},
    )
    assert engine.turn_token_limit == DEFAULT_TURN_TOKEN_LIMIT == 400_000

    events = _drain(engine.run("burn tokens"))
    end = _turn_end(events)
    assert engine._budget.cost_known is False
    assert end["status"] == STOP_CODE_TOKEN
    assert end["stop_code"] == STOP_CODE_TOKEN
    assert end["resumable"] is True
    assert end["total_tokens"] == 440_000
    assert end["limit_tokens"] == 400_000
    assert provider.calls == 2

    # Resumable after raising turn_token_limit.
    engine.set_limits(turn_token_limit=1_000_000)
    resumed = _drain(engine.retry())
    assert _turn_end(resumed)["status"] == "completed"
    assert provider.calls == 3


# =============================================================================
# 5. Session-Level Cumulative Cost Circuit Breaker Across Multiple Turns
# =============================================================================


def test_session_cumulative_cost_triggers_across_multiple_turns(tmp_path, monkeypatch):
    """Per-turn budget resets on each turn, while engine._session_cost_usd accumulates
    across turns and trips STOP_CODE_SESSION_COST when session_cost_limit_usd is reached."""
    monkeypatch.delenv("COWORKER_PRICING_FILE", raising=False)
    monkeypatch.delenv("KDNWORK_USAGE_PRICING_FILE", raising=False)

    registry, _ = _make_tool_registry(tmp_path)
    # Claude Sonnet 4.6 ($3/1M in, $15/1M out):
    # 200k in ($0.60) + 100k out ($1.50) = $2.10 per call (< $3.0 turn limit).
    turn_usage = TokenUsage(input=200_000, output=100_000)
    half_usage = TokenUsage(input=100_000, output=50_000)  # $1.05
    provider = _ScriptedUsageProvider(
        [
            # Turn 1: $2.10 -> completes
            AssistantTurn(text="turn 1 done", finish_reason="stop", usage=turn_usage),
            # Turn 2: $2.10 (session total $4.20 < $5.00) -> completes
            AssistantTurn(text="turn 2 done", finish_reason="stop", usage=turn_usage),
            # Turn 3 call 1: $1.05 (turn $1.05 < $3.00, session total $5.25 >= $5.00) -> requests tool
            AssistantTurn(
                tool_calls=[ToolCall("c3", "read_file", {"path": "x.txt"})],
                finish_reason="tool_calls",
                usage=half_usage,
            ),
            # Should NOT run until session limit is raised and retried
            AssistantTurn(text="turn 3 resumed", finish_reason="stop"),
        ]
    )
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="anthropic:claude-sonnet-4-6",
        max_cost_usd=3.0,
        session_cost_limit_usd=5.0,
        max_steps=20,
    )

    ev1 = _drain(engine.run("turn 1"))
    assert _turn_end(ev1)["status"] == "completed"
    assert engine._session_cost_usd == pytest.approx(2.10, rel=1e-3)

    ev2 = _drain(engine.run("turn 2"))
    assert _turn_end(ev2)["status"] == "completed"
    assert engine._session_cost_usd == pytest.approx(4.20, rel=1e-3)

    ev3 = _drain(engine.run("turn 3"))
    end3 = _turn_end(ev3)
    assert end3["status"] == STOP_CODE_SESSION_COST
    assert end3["stop_code"] == STOP_CODE_SESSION_COST
    assert end3["resumable"] is True
    assert end3["session_cost_usd"] == pytest.approx(5.25, rel=1e-3)
    assert end3["limit_usd"] == 5.0
    assert provider.calls == 3

    # Raise session ceiling -> retry resumes cleanly.
    engine.set_limits(session_cost_limit_usd=10.0)
    resumed = _drain(engine.retry())
    assert _turn_end(resumed)["status"] == "completed"
    assert provider.calls == 4


# =============================================================================
# 6. Decoupled Counters, Runtime Overrides, Config Defaults & workspace_safe
# =============================================================================


def test_attempt_round_limit_is_decoupled_from_turn_step_limit(tmp_path):
    """Progress resets the stalled attempt-round counter while total steps continue
    counting toward turn_step_limit — so productive multi-step work is not falsely
    killed by attempt_round_limit before reaching turn_step_limit."""
    registry, _ = _make_tool_registry(tmp_path)
    # 8 alternating read + write calls (progress every 2 steps) with attempt_round_limit=3, max_steps=6.
    productive_turns = []
    for i in range(8):
        if i % 2 == 0:
            productive_turns.append(
                AssistantTurn(
                    tool_calls=[ToolCall(f"r{i}", "read_file", {"path": f"f{i}.txt"})],
                    finish_reason="tool_calls",
                )
            )
        else:
            productive_turns.append(
                AssistantTurn(
                    tool_calls=[
                        ToolCall(f"w{i}", "write_file", {"path": f"out{i}.txt", "content": f"v{i}"})
                    ],
                    finish_reason="tool_calls",
                )
            )
    provider = _ScriptedUsageProvider(productive_turns)
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        attempt_round_limit=3,
        max_steps=6,
        max_iterations=50,
    )
    events = _drain(engine.run("build 6 steps"))
    end = _turn_end(events)
    assert end["stop_code"] == STOP_CODE_STEP
    assert end["steps"] == 6 and end["limit"] == 6
    assert provider.calls == 6

    # Contrast: zero-progress loop still trips attempt_round_limit=3!
    stalled_turns = [
        AssistantTurn(
            tool_calls=[ToolCall(f"s{i}", "read_file", {"path": f"only_read_{i}.txt"})],
            finish_reason="tool_calls",
        )
        for i in range(10)
    ]
    stalled_provider = _ScriptedUsageProvider(stalled_turns)
    stalled_engine = TurnEngine(
        provider=stalled_provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        attempt_round_limit=3,
        max_steps=6,
        max_iterations=50,
    )
    stalled_events = _drain(stalled_engine.run("spin"))
    stalled_end = _turn_end(stalled_events)
    assert stalled_end["status"] == ATTEMPT_ROUNDS_CODE
    assert stalled_end["rounds"] == 3
    assert stalled_provider.calls == 3


def test_runtime_overrides_config_defaults_and_office_document_workspace_safe(tmp_path):
    cfg = Config()
    assert cfg.context_prune is True
    assert cfg.session_cost_limit_usd == DEFAULT_SESSION_COST_LIMIT_USD == 10.0
    assert cfg.turn_token_limit == DEFAULT_TURN_TOKEN_LIMIT == 400_000
    assert "auto" in VALID_WEB_SEARCH_PROVIDERS
    assert cfg.web_search_provider == "auto"

    # Per-turn run(max_steps=...) overrides and restores cleanly.
    registry, _ = _make_tool_registry(tmp_path)
    turns = [
        AssistantTurn(
            tool_calls=[ToolCall(f"w{i}", "write_file", {"path": f"a{i}.txt", "content": "x"})],
            finish_reason="tool_calls",
        )
        for i in range(5)
    ]
    engine = TurnEngine(
        provider=_ScriptedUsageProvider(turns),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        max_steps=10,
        max_cost_usd=3.0,
    )
    events = _drain(engine.run("capped turn", max_steps=2))
    assert _turn_end(events)["stop_code"] == STOP_CODE_STEP
    assert _turn_end(events)["limit"] == 2
    assert engine.max_steps == 10  # restored after turn

    # TurnBudget session cost helpers
    budget = TurnBudget(session_cost_limit_usd=2.0)
    assert budget.add_session_cost(1.25) == pytest.approx(1.25)
    assert budget.exceeded(steps=0) is None
    assert budget.add_session_cost(0.85) == pytest.approx(2.10)
    tripped = budget.exceeded(steps=0)
    assert tripped is not None and tripped[0] == STOP_CODE_SESSION_COST

    # workspace_safe includes office_document inside workspace and fails closed outside/credentials.
    assert "office_document" in _WORKSPACE_SAFE_WRITE_TOOLS
    ws = tmp_path / "ws"
    ws.mkdir()
    ok = evaluate_workspace_safe_action(
        PROFILE_WORKSPACE_SAFE,
        "office_document",
        {"action": "create_xlsx", "path": "reports/q4.xlsx"},
        workspace=ws,
        sandboxed=True,
    )
    assert ok.allowed is True and ok.requires_approval is False

    esc = evaluate_workspace_safe_action(
        PROFILE_WORKSPACE_SAFE,
        "office_document",
        {"action": "create_docx", "path": "../escape.docx"},
        workspace=ws,
        sandboxed=True,
    )
    assert esc.allowed is False and esc.requires_approval is True
    assert esc.invariant == "outside_workspace"

    cred = evaluate_workspace_safe_action(
        PROFILE_WORKSPACE_SAFE,
        "office_document",
        {"action": "create_docx", "path": ".env"},
        workspace=ws,
        sandboxed=True,
    )
    assert cred.allowed is False and cred.requires_approval is True
    assert cred.invariant == "credential_env"
