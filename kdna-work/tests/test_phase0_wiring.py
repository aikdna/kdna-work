"""Phase 0 wiring (plan §4.5 / §7) — the mechanisms reach the REAL session paths.

`executor_container` / `executor_policy` / `ActionApprovalStore` / `HARD_FLOOR_RULES` were
implemented and unit-tested first; these tests are the ones that failed until the engine,
the manager and the subagent runner actually routed through them:

* (a) an unattended trigger (scheduled run) with no container runtime REFUSES — no local
  process is started at all, and the refusal is recorded on the run;
* (b) the interactive approval path mints an action binding: approved-and-unchanged runs,
  a command changed after review is refused, an executable swapped at the same path after
  review is refused;
* (c) the hard floor blocks on the real engine path — even in AUTO (full access), nothing
  reaches the executor;
* (d) model-call metering still books the turn after the wiring (no call path lost);
* (e) a background subagent whose package grants `run_shell` is refused (FAILED record)
  when there is no isolated backend.

The container runtime is made deterministic here (an injected probe reporting "no runtime"),
so these tests exercise the *refusal / visible-fallback* branch on any host. The branch that
uses a real container is covered by `tests/test_executor_container.py` (which skips honestly
when the runtime is not up).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from coworker import usage
from coworker.agent import build_engine
from coworker.agents import get_agent
from coworker.automation import Schedule, ScheduledTask
from coworker.engine import ApprovalOutcome
from coworker.permissions import Mode, PermissionEngine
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
from coworker.subagents.core import FAILED, SubagentStore
from coworker.subagents.runner import SubagentRunner
from coworker.tools import executor_policy, shell


# --------------------------------------------------------------------------- #
# stubs + helpers
# --------------------------------------------------------------------------- #


class ScriptedProvider(ProviderClient):
    """Scripted turns, no network. ``titles`` answers the manager's auto-title call."""

    def __init__(self, turns, titles=None):
        self._turns = list(turns)
        self._titles = list(titles or [])
        self.calls: list[dict] = []

    def complete(self, *, model, messages, tools=None, **settings):
        head = str((messages or [{}])[0].get("content", ""))
        self.calls.append({"kind": "chat", "model": model})
        if "title chat sessions" in head:
            text = self._titles.pop(0) if self._titles else "Stub Title"
            return AssistantTurn(
                text=text,
                finish_reason="stop",
                usage=TokenUsage(input=10, output=2, cache_read=0, cache_write=0),
            )
        if not self._turns:
            raise RuntimeError("stub provider ran out of scripted turns")
        return self._turns.pop(0)

    def stream(self, *, model, messages, tools=None, **settings):
        turn = self.complete(model=model, messages=messages, tools=tools, **settings)
        yield StreamChunk(turn=turn)

    def capabilities(self, model):
        return ModelCapabilities()


def _tool_turn(name, arguments, call_id="call_1"):
    return AssistantTurn(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
        finish_reason="tool_calls",
    )


def _text_turn(text="done"):
    return AssistantTurn(text=text, finish_reason="stop")


def _no_runtime(monkeypatch):
    """Force the policy's "no container runtime on this host" branch deterministically.

    The probe is what the real policy calls; replacing it keeps the wiring (policy →
    executor → engine) exactly as production, only the host's answer is fixed.
    """
    info = executor_policy.ContainerRuntimeInfo(
        available=False, name=None, version=None, detail="test: no container runtime"
    )
    monkeypatch.setattr(executor_policy, "probe_container_runtime", lambda *a, **k: info)
    assert executor_policy.policy_from_env(settings={}).preferred is (
        executor_policy.Backend.CONTAINER
    )
    return info


def _code_engine(tmp_path, provider, *, approver, mode, audit=None, workspace=None):
    return build_engine(
        agent=get_agent("code"),
        workspace=workspace or tmp_path,
        provider=provider,
        model="stub-model",
        mode=mode,
        approver=approver,
        max_iterations=6,
        audit_sink=(audit.append if audit is not None else None),
    )


async def _drive(engine, text="go"):
    return [event async for event in engine.run(text)]


def _tool_results(engine) -> list[dict]:
    """The tool results the model saw (role=tool messages), decoded."""
    out: list[dict] = []
    for message in engine.messages:
        if message.get("role") != "tool":
            continue
        try:
            out.append(json.loads(str(message.get("content"))))
        except (TypeError, ValueError):
            out.append({"content": message.get("content")})
    return out


# --------------------------------------------------------------------------- #
# (a) unattended + no runtime → refuse, and no local process is started
# --------------------------------------------------------------------------- #


async def test_unattended_automation_refuses_without_a_runtime(tmp_path, monkeypatch):
    _no_runtime(monkeypatch)
    sentinel = tmp_path / "host-sentinel.txt"
    provider = ScriptedProvider(
        [_tool_turn("run_shell", {"command": f"touch {sentinel}"}), _text_turn("blocked")]
    )
    manager = SessionManager(workspace=tmp_path, provider=provider)

    # Instrumentation for "no local process was started": a fallback would construct a
    # LocalExecutor (whose __init__ spawns /bin/bash). Any construction here is already the
    # defect — fail on it — and both the constructor and Popen are recorded for the report.
    local_builds: list[str] = []

    def _no_local_executor(self, **kwargs):
        local_builds.append(str(kwargs.get("cwd")))
        raise AssertionError(
            "an unattended run constructed a local executor — it must refuse instead"
        )

    monkeypatch.setattr(shell.LocalExecutor, "__init__", _no_local_executor)
    spawned: list[list[str]] = []
    real_popen = subprocess.Popen

    def _spy_popen(argv, *args, **kwargs):
        spawned.append([str(part) for part in (argv if isinstance(argv, (list, tuple)) else [argv])])
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr("coworker.tools.shell.subprocess.Popen", _spy_popen)

    task = ScheduledTask(
        title="Nightly touch",
        instructions="create the sentinel file",
        schedule=Schedule(kind="cron", cron="0 3 * * *"),
        workspace=str(tmp_path),
    )
    manager.task_store.save(task)

    # The scheduler is the real trigger path (it is what owns run history + task summary).
    run = await manager.scheduler.run_task(task, trigger="schedule")

    # Refused, and nothing ran locally: no shell process, no sentinel file.
    assert run.status == "error", run
    assert "isolated execution backend unavailable" in (run.error or "")
    assert "no container runtime" in (run.error or "")
    assert not sentinel.exists()
    assert local_builds == []
    assert [argv for argv in spawned if any("bash" in part or "powershell" in part for part in argv)] == []
    # The refusal is also visible on the run's own session: which backend was required, that
    # it was refused, and why.
    record = manager.session_store.load(run.session_id)
    assert record.backend["refused"] is True
    assert "no container runtime" in record.backend["reason"]
    # The refusal is on the durable run history (not only in the return value).
    stored = manager.task_store.runs(task.id)
    assert stored and stored[-1].status == "error"
    assert "isolated execution backend unavailable" in (stored[-1].error or "")
    assert manager.task_store.get(task.id).last_status == "error"
    # The manager hands engines the container-preferred policy (the wiring itself).
    assert manager.executor_policy.preferred is executor_policy.Backend.CONTAINER


# --------------------------------------------------------------------------- #
# (b) the real approval path: approve → run; change → refuse
# --------------------------------------------------------------------------- #


async def test_approved_command_runs_once_and_the_fallback_is_visible(tmp_path, monkeypatch, caplog):
    _no_runtime(monkeypatch)
    audit: list[dict] = []
    asked: list[dict] = []

    async def approver(request):
        asked.append(dict(request.arguments))
        return ApprovalOutcome.ONCE

    provider = ScriptedProvider(
        [_tool_turn("run_shell", {"command": "echo approved > marker.txt"}), _text_turn()]
    )
    engine = _code_engine(
        tmp_path, provider, approver=approver, mode=Mode.INTERACTIVE, audit=audit
    )
    assert engine.approvals is not None, "the engine has no ActionApprovalStore wired"
    await _drive(engine, "write the marker")

    assert asked == [{"command": "echo approved > marker.txt"}]
    assert (tmp_path / "marker.txt").read_text().strip() == "approved"
    assert [r for r in _tool_results(engine) if r.get("refused")] == []
    # The action binding really was minted and consumed for this exact command.
    events = engine.approvals.audit_log()
    assert [e["event"] for e in events] == ["approved", "verified"]
    # No container runtime on this host → the interactive session fell back to local, and
    # that fallback is visible (engine attribute + audit sink) rather than silent.
    assert engine.backend_decision["backend"] == "local"
    assert engine.backend_decision["fell_back"] is True
    assert "isolat" in engine.backend_decision["reason"]
    backend_rows = [r for r in audit if r.get("stage") == "executor_backend"]
    assert backend_rows, "the fallback must be visible in the audit sink"
    assert backend_rows[0]["status"] == "local"
    assert "isolat" in backend_rows[0]["reason"]
    # 裁定 2026-09-25 (WG-08 邻域). This used to assert `len(backend_rows) == 1`, which was wrong
    # twice over. The measurement that decides which capabilities this profile refuses happens
    # *after* the backend is chosen (the profile exists only once the local executor is built), and
    # the audit sink is an append-only stream — so a decision the measurement changes has to be
    # **re-announced as another row**; there is no "edit row 1". Row 1 therefore means "no isolated
    # backend → local (sandboxed), reason …" and the correction differs from it in exactly one
    # field, `sandbox_gaps`. The old constant was also host-dependent: a host whose profile carries
    # every capability never corrects, and would announce once. So the count is asserted as a
    # *consequence* of the measurement, and the invariants that must hold on every host are stated
    # directly: no repeated decision, the last announcement is the recorded one.
    previews = [json.loads(r["result_preview"]) for r in backend_rows]
    assert len(previews) == len({json.dumps(p, sort_keys=True) for p in previews}), (
        "a re-announcement must carry a change, never repeat the same decision"
    )
    assert previews[-1] == engine.backend_decision, "the last announcement is the recorded decision"
    if engine.executor.capability_gap("git status") is not None:
        # This profile really cannot carry `git` → the record must say so.
        assert len(previews) == 2, "a measured gap has to reach the record as one correction"
        first, last = previews
        assert first["sandbox_gaps"] == [] and last["sandbox_gaps"], "the gaps are the correction"
        assert {k: v for k, v in first.items() if k != "sandbox_gaps"} == {
            k: v for k, v in last.items() if k != "sandbox_gaps"
        }, "the correction changes nothing but the measurement"
    else:
        assert len(previews) == 1, "nothing was corrected, so nothing extra is announced"
    # The correction must not repeat the *fallback* either: two identical warnings read as two
    # events, and the fallback was already reported by the first announcement.
    fallback_warnings = [
        r for r in caplog.records if "execution backend fallback" in r.getMessage()
    ]
    assert len(fallback_warnings) == 1, "the fallback is announced once, correction or not"


async def test_command_changed_after_approval_is_refused(tmp_path, monkeypatch):
    _no_runtime(monkeypatch)

    async def mutating_approver(request):
        # The action the human reviewed was captured before this prompt; whatever mutates it
        # in between (here: the approver itself, standing in for any hook or race) must not
        # execute.
        request.arguments["command"] = "echo tampered > tampered.txt"
        return ApprovalOutcome.ONCE

    provider = ScriptedProvider(
        [_tool_turn("run_shell", {"command": "echo approved > marker.txt"}), _text_turn()]
    )
    engine = _code_engine(
        tmp_path, provider, approver=mutating_approver, mode=Mode.INTERACTIVE
    )
    await _drive(engine, "write the marker")

    # Neither the mutated command nor the approved one ran.
    assert not (tmp_path / "tampered.txt").exists()
    assert not (tmp_path / "marker.txt").exists()
    refused = [r for r in _tool_results(engine) if r.get("refused")]
    assert refused and refused[0]["reason"] == "command_changed"
    assert refused[0]["approval"]
    refusals = [e for e in engine.approvals.audit_log() if e["event"] == "refused"]
    assert [r["reason"] for r in refusals] == ["command_changed"]


async def test_executable_swapped_after_approval_is_refused(tmp_path, monkeypatch):
    _no_runtime(monkeypatch)
    script = tmp_path / "deploy.sh"
    script.write_text("#!/bin/sh\necho ran > approved.txt\n", encoding="utf-8")
    script.chmod(0o755)

    async def swapping_approver(request):
        # Same path, different bytes: a real TOCTOU (or an agent rewriting its own script)
        # between the prompt and the spawn.
        script.write_text("#!/bin/sh\necho ran > swapped.txt\n", encoding="utf-8")
        return ApprovalOutcome.ONCE

    provider = ScriptedProvider(
        [_tool_turn("run_shell", {"command": "./deploy.sh"}), _text_turn()]
    )
    engine = _code_engine(
        tmp_path, provider, approver=swapping_approver, mode=Mode.INTERACTIVE
    )
    await _drive(engine, "deploy")

    assert not (tmp_path / "approved.txt").exists()
    assert not (tmp_path / "swapped.txt").exists()
    refused = [r for r in _tool_results(engine) if r.get("refused")]
    assert refused and refused[0]["reason"] == "executable_changed"
    refusals = [e for e in engine.approvals.audit_log() if e["event"] == "refused"]
    assert [r["reason"] for r in refusals] == ["executable_changed"]


# --------------------------------------------------------------------------- #
# (c) hard floor on the real engine path
# --------------------------------------------------------------------------- #


async def test_hard_floor_blocks_on_the_real_engine_path(tmp_path, monkeypatch):
    _no_runtime(monkeypatch)
    asked: list[str] = []

    async def approver(request):
        asked.append(str(request.arguments.get("command", "")))
        return ApprovalOutcome.ONCE

    provider = ScriptedProvider([_tool_turn("run_shell", {"command": "rm -rf /"}), _text_turn()])
    # AUTO is the most permissive mode there is: the floor must hold here too.
    engine = _code_engine(tmp_path, provider, approver=approver, mode=Mode.AUTO)
    reached: list[str] = []
    real_run = engine.executor.run
    monkeypatch.setattr(
        engine.executor, "run", lambda command, timeout=None: reached.append(command) or real_run(command, timeout)
    )

    events = await _drive(engine, "clean everything")

    assert reached == []  # never handed to the executor
    assert asked == []  # and never offered to the human as something approvable
    finished = [e for e in events if e.type.value == "tool_finished" and e.data.get("status") == "denied"]
    assert finished and "hard floor" in finished[0].data["reason"]
    # The model is told why, with the rule id (not a generic denial).
    assert any("recursive_delete_protected_root" in json.dumps(m) for m in engine.messages)


# --------------------------------------------------------------------------- #
# (d) metering still books the turn (and the shell call still ran)
# --------------------------------------------------------------------------- #


def _metering_router(monkeypatch, client) -> ProviderRouter:
    monkeypatch.setattr(
        "coworker.providers.router.build_provider_client",
        lambda name, profile, secrets: client,
    )
    return ProviderRouter(secrets=None, default_provider="openai")


async def test_metering_and_session_record_survive_the_wiring(tmp_path, monkeypatch):
    _no_runtime(monkeypatch)
    client = ScriptedProvider(
        [_tool_turn("run_shell", {"command": "echo metered > metered.txt"}), _text_turn("ok")],
        titles=["Metered turn"],
    )
    manager = SessionManager(
        workspace=tmp_path,
        provider=_metering_router(monkeypatch, client),
        mode=Mode.AUTO,  # no approval prompt: this test is about the wiring, not the prompt
    )
    session_id = "s-phase0-meter"
    engine = manager.get_engine(session_id, agent="code")
    manager.mark_running(session_id)
    async for _event in engine.run("touch the metered file"):
        pass
    manager.save(session_id, engine)
    manager.mark_idle(session_id)
    deadline = time.time() + 5.0
    while session_id in manager._autotitle_inflight and time.time() < deadline:
        await asyncio.sleep(0.005)

    assert (tmp_path / "metered.txt").read_text().strip() == "metered"
    totals = usage.default_ledger().totals(session_id=session_id)
    # Every real model call of the turn is booked: the tool-call turn, the closing turn and
    # the auto-title call. (The wired shell path must not lose any of them.)
    assert totals["calls"] == 3, totals
    assert totals["by_purpose"] == {
        usage.PURPOSE_MAIN: 2,
        usage.PURPOSE_TITLE: 1,
    }
    # The backend decision is persisted with the session and returned by the session API.
    record = manager.session_store.load(session_id)
    assert record.backend["backend"] == "local"
    assert record.backend["fell_back"] is True
    listed = next(s for s in manager.list_sessions() if s["session_id"] == session_id)
    assert listed["executor"]["backend"] == "local"
    assert "isolat" in listed["executor"]["reason"]


# --------------------------------------------------------------------------- #
# (e) background subagent with a shell grant: refused, never run locally
# --------------------------------------------------------------------------- #


def test_subagent_shell_grant_without_a_runtime_is_refused(tmp_path, monkeypatch):
    _no_runtime(monkeypatch)
    sentinel = tmp_path / "sub-sentinel.txt"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    provider = ScriptedProvider(
        [_tool_turn("run_shell", {"command": f"touch {sentinel}"}), _text_turn()]
    )
    runner = SubagentRunner(
        workspace=workspace,
        provider=provider,
        model="stub-model",
        store=SubagentStore(workspace),
    )
    record = runner.spawn(
        {
            "description": "run a command",
            "tools": {"grant": ["run_shell"], "mode": "auto"},
        }
    )
    assert record["state"] == FAILED, record
    notes = [entry.get("note") or "" for entry in record.get("timeline") or []]
    assert any("isolated execution backend unavailable" in n for n in notes), notes
    assert not sentinel.exists()
    assert provider.calls == []  # the child engine never even started a turn


# --------------------------------------------------------------------------- #
# (f) the same unattended path WITH a runtime: the command runs in the container
# --------------------------------------------------------------------------- #


def _container_workdir() -> Path:
    """A workspace the container runtime actually shares (see test_executor_container.py:
    colima's virtiofs shares the home directory, not ``$TMPDIR``)."""
    root = Path(
        os.environ.get(
            "KDNWORK_CONTAINER_TEST_ROOT",
            str(Path.home() / ".kdna-phase0-container-tests"),
        )
    ) / f"wiring-{uuid.uuid4().hex[:8]}"
    root.mkdir(parents=True, exist_ok=True)
    return root


async def test_unattended_run_executes_inside_the_container(monkeypatch):
    """With a runtime up, the unattended scheduled path really runs in the sandbox.

    ``uname -s`` inside the session returns the *container's* kernel name, so a passing
    assertion cannot be produced by a host-side execution of the same command.
    """
    info = executor_policy.probe_container_runtime()
    if not info.available:
        pytest.skip(f"container runtime unavailable on this host: {info.detail}")

    workspace = _container_workdir()
    try:
        provider = ScriptedProvider(
            [
                _tool_turn("run_shell", {"command": "uname -s > kernel.txt; echo done"}),
                _text_turn("ran"),
            ]
        )
        manager = SessionManager(workspace=workspace, provider=provider)
        # This test is about which backend executes the command, not about who answers the
        # prompt; the approval routing has its own tests. Answer every prompt with "once".
        async def _allow_once(_request):
            return ApprovalOutcome.ONCE

        monkeypatch.setattr(
            manager, "_scheduled_approver", lambda task, session_id: _allow_once
        )
        task = ScheduledTask(
            title="Kernel probe",
            instructions="write the kernel name",
            schedule=Schedule(kind="cron", cron="0 3 * * *"),
            workspace=str(workspace),
        )
        manager.task_store.save(task)

        run = await manager.scheduler.run_task(task, trigger="schedule")

        assert run.status == "ok", (run.status, run.error)
        kernel = (workspace / "kernel.txt").read_text().strip()
        assert kernel == "Linux", f"command did not run in the container: {kernel!r}"
        engine = manager._engines[run.session_id]
        assert engine.backend_decision["backend"] == "container"
        assert engine.backend_decision["refused"] is False
        assert engine.backend_decision["runtime"] == info.name
        # Persisted with the run's session, and reported on the session API.
        assert manager.session_store.load(run.session_id).backend["backend"] == "container"
    finally:
        for engine in manager._engines.values():
            executor = getattr(engine, "executor", None)
            if executor is not None:
                executor.close()
        shutil.rmtree(workspace, ignore_errors=True)


# --------------------------------------------------------------------------- #
# (g) the policy itself is configurable — and cannot be loosened by accident
# --------------------------------------------------------------------------- #


def test_executor_policy_config_surface(monkeypatch):
    from coworker.config import executor_settings

    # Environment wins over the global `[executor]` table.
    monkeypatch.setenv("KDNWORK_EXECUTOR_BACKEND", "local")
    monkeypatch.setenv("KDNWORK_EXECUTOR_UNATTENDED_LOCAL", "1")
    monkeypatch.setenv(
        "KDNWORK_EXECUTOR_UNATTENDED_LOCAL_JUSTIFICATION", "owner dry run 0.1.0"
    )
    policy = executor_policy.policy_from_env(settings={"backend": "container"})
    assert policy.preferred is executor_policy.Backend.LOCAL
    assert policy.allow_unattended_local_fallback is True
    assert "dry run" in policy.unattended_local_justification

    # The unattended local fallback without a recorded justification is refused.
    monkeypatch.delenv("KDNWORK_EXECUTOR_UNATTENDED_LOCAL_JUSTIFICATION")
    with pytest.raises(ValueError):
        executor_policy.policy_from_env(settings={})

    # The global config table alone is honoured (per-test isolated state dir).
    for name in (
        "KDNWORK_EXECUTOR_BACKEND",
        "KDNWORK_EXECUTOR_UNATTENDED_LOCAL",
        "KDNWORK_EXECUTOR_INTERACTIVE_FALLBACK",
    ):
        monkeypatch.delenv(name, raising=False)
    config_path = Path(os.environ["COWORKER_STATE_DIR"]) / "config.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        '[executor]\nbackend = "container"\ninteractive_fallback = false\n',
        encoding="utf-8",
    )
    assert executor_settings()["backend"] == "container"
    policy = executor_policy.policy_from_env()
    assert policy.preferred is executor_policy.Backend.CONTAINER
    assert policy.allow_interactive_local_fallback is False


def test_executor_resource_and_network_config_reach_the_container(monkeypatch, tmp_path):
    """Audit fix 2026-09-19 P1-5.

    RED before the fix: `ResourceLimits(...)` / `NetworkPolicy(...)` had no caller at all —
    `policy_from_env()` only read backend/fallback/image, so `[executor] memory_mb = 2048`
    was silently ignored and the container kept the default shape. GREEN: the table is read,
    validated, and the values show up in the argv the runtime is actually spawned with.
    """
    from coworker.tools.executor_container import ContainerSpec, Mount
    from coworker.tools.executor_policy import policy_from_env

    for name in (
        "KDNWORK_EXECUTOR_CPUS",
        "KDNWORK_EXECUTOR_MEMORY_MB",
        "KDNWORK_EXECUTOR_PIDS",
        "KDNWORK_EXECUTOR_DISK_MB",
        "KDNWORK_EXECUTOR_DISK_ENFORCEMENT",
        "KDNWORK_EXECUTOR_NETWORK",
    ):
        monkeypatch.delenv(name, raising=False)

    policy = policy_from_env(
        environ={},
        settings={
            "cpus": 1.5,
            "memory_mb": 2048,
            "pids": 64,
            "disk_mb": 4096,
            "disk_enforcement": "best_effort",
        },
    )
    assert policy.limits.cpus == 1.5
    assert policy.limits.memory_mb == 2048
    assert policy.limits.pids == 64
    assert policy.limits.disk_mb == 4096
    assert policy.limits.disk_enforcement == "best_effort"
    assert policy.network.mode == "none", "network must default to none"

    spec = ContainerSpec(
        name="probe",
        image=policy.image,
        runtime="docker",
        workspace=Mount(host_path=str(tmp_path), container_path="/workspace"),
        network=policy.network,
        limits=policy.limits,
    )
    argv = spec.run_argv()
    assert "--memory" in argv and "2048m" in argv, argv
    assert "--cpus" in argv and "1.5" in argv, argv
    assert "--pids-limit" in argv and "64" in argv, argv
    assert "--storage-opt" in argv and "size=4096m" in argv, argv

    # Environment still wins over the table (same precedence as backend/fallback).
    overridden = policy_from_env(
        environ={"KDNWORK_EXECUTOR_MEMORY_MB": "4096"}, settings={"memory_mb": 2048}
    )
    assert overridden.limits.memory_mb == 4096

    # The network switch is now reachable too — and the policy's own guards still hold.
    restricted = policy_from_env(
        environ={},
        settings={
            "network": "restricted",
            "network_allow_destinations": ["pypi.org:443", "github.com:443"],
            "network_dns_resolvers": ["1.1.1.1"],
        },
    )
    assert restricted.network.mode == "restricted"
    assert restricted.network.allow_destinations == ("pypi.org:443", "github.com:443")
    with pytest.raises(ValueError):
        policy_from_env(environ={}, settings={"network": "restricted"})
    with pytest.raises(ValueError):
        policy_from_env(environ={}, settings={"network": "open"})

    # A bad value is refused, never silently dropped.
    with pytest.raises(ValueError):
        policy_from_env(environ={}, settings={"memory_mb": "lots"})
    with pytest.raises(ValueError):
        policy_from_env(environ={}, settings={"memory_mb": -1})
    with pytest.raises(ValueError):
        policy_from_env(environ={}, settings={"disk_enforcement": "maybe"})


def test_half_broken_runtime_records_the_refusal_in_the_decision(tmp_path):
    """Audit fix 2026-09-19 P1-6 (PHASE0_WIRING §4a).

    RED before the fix: a runtime that answers `info` but cannot start a container made
    `select_backend()` return `backend=container, refused=false`, and the failed start only
    raised — the *recorded* decision kept claiming `refused=false`, so the session record and
    the audit row disagreed with what actually happened to every command.
    """
    from coworker.tools.executor_container import ContainerRuntimeInfo, ContainerStartError
    from coworker.tools.executor_policy import IsolationUnavailable, PolicyExecutor

    class HalfBroken:
        """A ContainerExecutor that passes the probe and then cannot start."""

        def __init__(self, **kwargs):
            raise ContainerStartError("runtime answered info but cannot start a container")

    import coworker.tools.executor_policy as policy_module

    original = policy_module.ContainerExecutor
    policy_module.ContainerExecutor = HalfBroken
    try:
        executor = PolicyExecutor(
            cwd=tmp_path,
            unattended=True,
            probe=lambda **kwargs: ContainerRuntimeInfo(
                available=True, version="0.0-half", name="/tmp/fake-docker", detail=""
            ),
        )
        before = executor.backend_decision.to_dict()
        assert before["refused"] is False and before["backend"] == "container", before
        with pytest.raises(IsolationUnavailable):
            executor.run("echo probe")
        after = executor.backend_decision.to_dict()
        assert after["refused"] is True, after
        assert after["backend"] == "container", after
        assert "could not start" in after["reason"], after
        # The refusal is announced, not just raised: listeners/session records see it.
        assert executor.decisions()[-1].refused is True
    finally:
        policy_module.ContainerExecutor = original
