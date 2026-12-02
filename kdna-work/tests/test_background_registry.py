"""Independent executors may reuse local task IDs without losing HUD entries."""
import shlex
import sys
import time
from collections import OrderedDict

import pytest
from fastapi.testclient import TestClient

from coworker.server import SessionManager, create_app
from coworker.tools import ToolRegistry, shell
from coworker.tools.executor_policy import Backend, BackendPolicy, PolicyExecutor
from coworker.tools.registry import ToolExecutionError


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(shell, "_BG_ENTRIES", OrderedDict())


def toolset(executor, session):
    registry = ToolRegistry()
    registry.register_all(shell.shell_tools(executor, session_id=session))
    return registry


def start_background(registry, command):
    """Start a background task through the registered tool, keeping the refusal payload.

    A refusal is raised as `ToolExecutionError` by the registry (the tool's own diagnostic
    payload survives on `.payload`), so the caller can tell "refused by design" from "started".
    """
    try:
        return registry.execute(
            "run_shell", {"command": command, "run_in_background": True}
        ), None
    except ToolExecutionError as exc:
        return None, dict(exc.payload)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX command fixture")
@pytest.mark.parametrize("wrapped", [False, True], ids=["local", "policy-local"])
@pytest.mark.parametrize("same_session", [False, True], ids=["two-sessions", "replacement-executor"])
def test_colliding_local_ids_remain_distinct_and_stop_only_their_owner(tmp_path, wrapped, same_session):
    factory = (lambda: PolicyExecutor(cwd=tmp_path, policy=BackendPolicy(preferred=Backend.LOCAL))) if wrapped else (lambda: shell.LocalExecutor(cwd=tmp_path))
    executors = [factory(), factory()]
    sessions = ["session-A", "session-A" if same_session else "session-B"]
    registries = [toolset(executor, sid) for executor, sid in zip(executors, sessions)]
    commands = [f"exec {shlex.quote(sys.executable)} -u -c {shlex.quote('import time; print(' + repr(label) + '); time.sleep(30)')}" for label in ("A-only", "B-only")]
    try:
        results = [start_background(registry, command)
                   for registry, command in zip(registries, commands)]
        # 裁定 2026-09-25 (WG-06 / G3 ② 邻域). A `PolicyExecutor` whose local path is the macOS
        # sandbox **refuses background execution by design** — the profile denies setsid/setpgid, so
        # a background task cannot start its own session, and the answer is a named refusal rather
        # than running it unconfined (`local_sandbox.BACKGROUND_REFUSAL`). This test used to assert
        # that both executors started (`task_id == "bg-1"`), which is only true where the local path
        # is *not* sandboxed (a host without the sandbox tool). So the expectation is split by what
        # the backend actually did, instead of being cut down to "refused" everywhere: where
        # background execution exists the whole registry journey below still runs, and where the
        # sandbox refuses we assert the refusal itself — its name, its human reason, and that
        # nothing entered the HUD.
        refusals = [payload for _started, payload in results]
        sandboxed_local = [
            bool(getattr(getattr(executor, "backend_decision", None), "sandboxed_local", False))
            for executor in executors
        ]
        if any(sandboxed_local):
            assert all(sandboxed_local), "same policy, same host → the same backend for both"
            assert all(payload is not None for payload in refusals), (
                "the sandboxed local path must refuse background execution, never run it unconfined"
            )
        if any(payload is not None for payload in refusals):
            assert all(payload is not None for payload in refusals), (
                "the two executors must answer the same way: same policy, same host"
            )
            assert {payload["error"] for payload in refusals} == {"sandbox_background_refused"}
            assert all(payload.get("refused") is True for payload in refusals)
            for payload in refusals:
                assert "setsid" in payload["reason"] and "foreground" in payload["reason"], (
                    "the refusal must say what cannot be confined and what to do instead"
                )
            assert shell.background_snapshot() == [], "a refused task must not enter the HUD"
            return
        started = [result for result, _payload in results]
        assert [result["task_id"] for result in started] == ["bg-1", "bg-1"]
        client = TestClient(create_app(SessionManager(data_dir=tmp_path / "state")))
        rows = client.get("/v1/background-tasks").json()["tasks"]
        assert len(rows) == 2, "the second executor replaced the first executor's live entry"
        assert {row["command"] for row in rows} == set(commands)
        assert {row["status"] for row in rows} == {"running"}
        for session in set(sessions):
            scoped = client.get("/v1/background-tasks", params={"session_id": session}).json()
            assert {row["command"] for row in scoped["tasks"]} == {
                command for command, sid in zip(commands, sessions) if sid == session}
            assert scoped["unscoped"] == 0

        for registry, label in zip(registries, ("A-only", "B-only")):
            output = ""
            deadline = time.monotonic() + 5
            while label not in output and time.monotonic() < deadline:
                output += registry.execute("shell_task_output", {"task_id": "bg-1"})["output"]
                time.sleep(0.01)
            assert label in output, "registry observation consumed the owner's output"
            assert ("B-only" if label == "A-only" else "A-only") not in output

        stopped = registries[0].execute("shell_task_kill", {"task_id": "bg-1"})
        assert stopped["root_exit_confirmed"] is True
        rows = shell.background_snapshot()
        by_command = {row["command"]: row for row in rows}
        assert by_command[commands[0]]["status"] == "exited"
        assert by_command[commands[1]]["status"] == "running"
        assert registries[1].execute("shell_task_kill", {"task_id": "bg-1"})["root_exit_confirmed"] is True
        assert {row["status"] for row in shell.background_snapshot()} == {"exited"}
        assert len(shell.background_snapshot()) == 2
    finally:
        for executor in executors:
            executor.close()


def test_repeated_note_for_one_executor_is_idempotent_and_unknown_is_not_started(tmp_path):
    executor = shell.LocalExecutor(cwd=tmp_path)
    try:
        result = {"task_id": "synthetic", "status": "running"}
        for _ in range(2):
            shell._note_background_started(executor, result, command="synthetic", cwd=str(tmp_path), session_id="A")
        assert len(shell.background_snapshot()) == 1
        shell._note_background_started(executor, {"error": "refused"}, command="refused", cwd=str(tmp_path), session_id="B")
        assert len(shell.background_snapshot()) == 1
    finally:
        executor.close()


def test_policy_observation_does_not_resolve_or_start_backend(monkeypatch):
    # The local backend is eager; use the unresolved state of a lazy sandbox
    # without probing or starting a real container on the test host.
    executor = object.__new__(PolicyExecutor)
    executor._inner = None
    monkeypatch.setattr(executor, "_resolve", lambda: pytest.fail("read resolved a backend"))
    try:
        assert executor._inner is None
        assert executor.background_task("missing") is None
        assert executor._inner is None
        assert shell.background_snapshot() == []
    finally:
        executor.close()
