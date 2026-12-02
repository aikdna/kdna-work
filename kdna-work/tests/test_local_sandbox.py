"""G3 ② — the general execution path lands in the macOS sandbox we already own.

Owner-decided semantics (2026-09-25): the general path defaults to **no network** (the project
profile and the container's `NetworkPolicy(mode="none")` already behave this way), the writable
scope is **the permission engine's own roots**, and a place the sandbox cannot cover is
**refused by name** — never run unconfined behind a silent fallback.

RED before this change, and the red is the defect: with no container runtime on this machine the
fallback was an unrestricted `LocalExecutor`, so a command could write anywhere and reach the
network, and the decision carried no field saying so.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from coworker.tools.local_sandbox import (
    BACKGROUND_REFUSAL,
    SANDBOX_EXECUTABLE,
    build_sandboxed_local_executor,
    profile_digest,
    sandbox_available,
)


def _pairs(*specs) -> list[tuple[Path, bool]]:
    return [(Path(path).resolve(), writable) for path, writable in specs]


@pytest.fixture()
def roots(tmp_path: Path):
    workspace = tmp_path / "ws"
    shared = tmp_path / "shared"
    readonly = tmp_path / "readonly"
    for path in (workspace, shared, readonly):
        path.mkdir()
    return _pairs((workspace, True), (shared, True), (readonly, False))


# --------------------------------------------------------------------------- #
# the profile: one generator, the owner-decided shape
# --------------------------------------------------------------------------- #


def test_the_profile_writes_only_the_granted_roots(roots):
    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)
    profile = executor._sandbox_profile
    assert "(deny default)" in profile
    for path, writable in roots:
        assert str(path) in profile
    assert "network-outbound" not in profile and "network-inbound" not in profile


def test_a_preview_port_is_the_only_network_the_profile_can_carry(roots):
    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots, preview_port=4321)
    profile = executor._sandbox_profile
    assert "network-bind network-inbound" in profile and "localhost:4321" in profile
    assert "network-outbound" not in profile


def test_the_digest_is_stable_and_changes_with_the_scope(roots, tmp_path):
    first = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)._sandbox_profile
    again = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)._sandbox_profile
    wider = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots).__class__(
        profile=first + "\n", cwd=roots[0][0]
    )
    assert profile_digest(first) == profile_digest(again)
    assert profile_digest(first) != profile_digest(wider._sandbox_profile)


# --------------------------------------------------------------------------- #
# the executor really applies it (real shell, real file system)
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_a_command_can_work_inside_a_granted_root_and_not_outside(roots, tmp_path):
    workspace, shared = roots[0][0], roots[1][0]
    executor = build_sandboxed_local_executor(cwd=workspace, roots=roots)
    try:
        inside = executor.run("echo hi > inside.txt && cat inside.txt")
        assert inside["exit_code"] == 0 and (workspace / "inside.txt").exists()

        # The second *granted* root is writable even though it is not the cwd: the profile comes
        # from the permission engine's roots, not from "the workspace".
        granted = executor.run(f"echo hi > {shared}/shared.txt")
        assert granted["exit_code"] == 0 and (shared / "shared.txt").exists()

        outside = tmp_path / "outside.txt"
        denied = executor.run(f"echo evil > {outside}")
        assert denied["exit_code"] != 0
        assert not outside.exists(), "the sandbox must refuse a write outside the granted roots"
    finally:
        executor.close()


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_the_general_path_has_no_network_by_default(roots):
    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)
    try:
        attempt = executor.run(
            "python3 -c \"import socket;socket.create_connection(('1.1.1.1',80),2)\""
        )
        assert attempt["exit_code"] != 0, "the profile must not carry outbound network"
    finally:
        executor.close()


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_a_sandboxed_command_can_read_the_system_tls_config(roots):
    """WF-34: `curl` must be able to start inside the profile.

    V's run `20260925T084302Z-c3bf9b36`: the profile refused `/private/etc/ssl/openssl.cnf`, so
    `curl` died with "Auto configuration failed … Operation not permitted" and the health check
    reported a failure that had nothing to do with the page. With the read set fixed, `curl` gets
    as far as printing its version (network is still denied by default — that is the next test).
    """
    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)
    try:
        version = executor.run("curl --version")
        assert version["exit_code"] == 0, version
        assert "Operation not permitted" not in str(version.get("output", ""))
    finally:
        executor.close()


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_an_ungranted_home_read_is_refused(roots):
    """Reads are scoped too: the profile is not "read anything, write a little"."""
    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)
    try:
        probe = Path.home() / ".zshrc"
        if not probe.exists():
            pytest.skip("no home dotfile to probe with")
        attempt = executor.run(f"head -c 5 {probe}")
        assert attempt["exit_code"] != 0
        assert "Operation not permitted" in attempt["output"] or "not permitted" in attempt["output"]
    finally:
        executor.close()


def test_background_execution_is_refused_by_name(roots):
    """The one place the sandbox cannot cover: refused, not run unconfined."""
    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)
    refusal = executor.run_background("sleep 1")
    assert refusal["refused"] is True and refusal["error"] == "sandbox_background_refused"
    assert refusal["reason"] == BACKGROUND_REFUSAL
    executor.close()


# --------------------------------------------------------------------------- #
# the environment: white list plus credential veto (G3 ①'s first named limit)
# --------------------------------------------------------------------------- #


def test_the_sandbox_does_not_inherit_the_host_environment(roots, monkeypatch):
    """The limit this unit closes: a host credential used to stay visible inside the sandbox."""
    monkeypatch.setenv("KDNWORK_FAKE_API_KEY", "sk-not-for-the-sandbox")

    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)
    try:
        # Black box first: the process the command runs in simply does not have the variable.
        assert executor._env.get("KDNWORK_FAKE_API_KEY") is None
        probe = executor.run("printenv | grep -c KDNWORK_FAKE_API_KEY || true")
        assert probe["exit_code"] == 0 and probe["output"].strip() == "0"
    finally:
        executor.close()


def test_an_explicit_request_is_honoured_unless_it_is_credential_shaped(monkeypatch):
    from coworker.tools.local_sandbox import local_env

    monkeypatch.setenv("HOST_ONLY", "host")
    environment = local_env(extra={"MY_FLAG": "1", "OPENAI_API_KEY": "sk-x", "PATH": "/custom/bin"})
    assert environment.env["MY_FLAG"] == "1"
    assert environment.env["PATH"] == "/custom/bin", "an explicit request may override a default"
    assert "HOST_ONLY" not in environment.env, "only the allowlist crosses the boundary"
    assert environment.refused == ("OPENAI_API_KEY",), "a credential-shaped request is named"


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_ordinary_work_still_runs_without_the_host_environment(roots):
    """The sample's point: the tightened environment must not break the ordinary commands."""
    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)
    try:
        # `git` is deliberately **not** in this battery any more: WG-08 refuses capabilities the
        # profile cannot carry on this host, and it is asserted there (with its measured reason)
        # rather than smuggled in as "ordinary work".
        for command in ("python3 -V", "node -v"):
            result = executor.run(command)
            assert result["exit_code"] == 0, (command, result)
        written = executor.run(
            "python3 -c \"import tempfile;f=tempfile.NamedTemporaryFile(delete=False);print('ok')\""
        )
        assert written["exit_code"] == 0 and "ok" in written["output"]
    finally:
        executor.close()


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_default_sandbox_runtime_ignores_host_only_path_entries(roots, monkeypatch):
    """An inherited PATH must not silently select an unrelated host runtime."""
    import shlex

    workspace = roots[0][0]
    host_only_bin = workspace / "host-only-bin"
    host_only_bin.mkdir()
    fake_python = host_only_bin / "python3"
    fake_python.write_text("#!/bin/sh\nexit 73\n", encoding="utf-8")
    fake_python.chmod(0o755)
    monkeypatch.setenv("PATH", str(host_only_bin), prepend=":")

    executor = build_sandboxed_local_executor(cwd=workspace, roots=roots)
    try:
        # The fake is inside an authorized root: its rejection is runtime selection, not a
        # denied file read/exec that could make this control pass for the wrong reason.
        allowed_fake = executor.run(shlex.quote(str(fake_python)))
        assert allowed_fake["exit_code"] == 73, allowed_fake
        ordinary = executor.run("python3 -V")
        assert ordinary["exit_code"] == 0, ordinary
        assert ordinary["output"].strip().startswith("Python "), ordinary
    finally:
        executor.close()

    # A caller's explicit request still overrides the default; the profile is unchanged.
    explicit = build_sandboxed_local_executor(
        cwd=workspace, roots=roots, env_extra={"PATH": str(host_only_bin)},
    )
    try:
        requested = explicit.run("python3 -V")
        assert requested["exit_code"] == 73, requested
    finally:
        explicit.close()


def test_the_decision_says_what_the_sandbox_hides(monkeypatch):
    from coworker.tools.executor_policy import Backend, BackendPolicy, select_backend

    monkeypatch.setenv("KDNWORK_FAKE_API_KEY", "sk-not-for-the-sandbox")
    decision = select_backend(BackendPolicy(preferred=Backend.LOCAL))
    reported = decision.to_dict()["sandbox_env"]
    assert reported["inherit_host_env"] is False
    assert "PATH" in reported["keys"]
    assert "KDNWORK_FAKE_API_KEY" in reported["dropped"]


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_the_real_tool_surface_refuses_a_background_run(roots):
    """Through the product's own `run_shell(run_in_background=True)`, not just the method."""
    from coworker.tools.shell import shell_tools

    executor = build_sandboxed_local_executor(cwd=roots[0][0], roots=roots)
    try:
        run_shell = next(
            tool for tool in shell_tools(executor) if getattr(tool, "__name__", "") == "run_shell"
        )
        # The shell tool reports a refusal either way: a registered (engine) call raises
        # `ToolExecutionError`, a direct call returns the same diagnostic payload — both are the
        # refusal, so the test accepts the tool's own contract instead of one of its two shapes.
        try:
            outcome = run_shell("sleep 30", run_in_background=True)
            payload = outcome if isinstance(outcome, dict) else {}
        except Exception as exc:  # registered-execution shape
            payload = getattr(exc, "payload", {}) or {}
        assert payload.get("error") == "sandbox_background_refused"
        assert BACKGROUND_REFUSAL in str(payload.get("reason") or "")
        assert payload.get("refused") is True
    finally:
        executor.close()


# --------------------------------------------------------------------------- #
# the decision and the wiring say the same thing
# --------------------------------------------------------------------------- #


def test_the_decision_carries_whether_the_local_path_is_sandboxed(monkeypatch):
    from coworker.tools.executor_policy import Backend, BackendPolicy, select_backend

    class _Info:
        available = False
        name = ""
        version = ""
        detail = "stub: no runtime"

    decision = select_backend(BackendPolicy(preferred=Backend.CONTAINER), probe=lambda **_: _Info())
    assert decision.backend is Backend.LOCAL and decision.fell_back
    assert decision.sandboxed_local is sandbox_available()
    assert "sandbox" in decision.reason

    # …and on a host that cannot apply it, the same decision says so instead of implying safety.
    from coworker.tools import local_sandbox

    monkeypatch.setattr(local_sandbox, "sandbox_available", lambda: False)
    bare = select_backend(BackendPolicy(preferred=Backend.CONTAINER), probe=lambda **_: _Info())
    assert bare.sandboxed_local is False and "no OS sandbox" in bare.reason


def test_the_policy_executor_builds_the_sandboxed_executor_when_the_decision_says_so(tmp_path):
    from coworker.tools.executor_policy import BackendPolicy, build_policy_executor
    from coworker.tools.local_sandbox import SandboxedLocalExecutor

    class _Info:
        available = False
        name = ""
        version = ""
        detail = "stub: no runtime"

    workspace = tmp_path / "ws"
    workspace.mkdir()
    executor = build_policy_executor(
        BackendPolicy(), cwd=workspace, probe=lambda **_: _Info(),
        sandbox_roots=_pairs((workspace, True)),
    )
    inner = executor._inner
    assert isinstance(inner, SandboxedLocalExecutor) is sandbox_available()
    if sandbox_available():
        assert str(workspace) in inner._sandbox_profile
    executor.close()


def test_the_roots_the_engine_hands_in_are_the_ones_in_the_profile(tmp_path):
    """`agent.build_engine` passes its existing `root_list`; the profile must show exactly it."""
    from coworker.tools.executor_policy import BackendPolicy, build_policy_executor

    class _Info:
        available = False
        name = ""
        version = ""
        detail = "stub: no runtime"

    workspace = tmp_path / "ws"
    extra = tmp_path / "extra"
    readonly = tmp_path / "ro"
    for path in (workspace, extra, readonly):
        path.mkdir()

    class _Root:  # duck-typed exactly like permissions.RootDir
        def __init__(self, path: Path, writable: bool) -> None:
            self.path = str(path)
            self.writable = writable

    executor = build_policy_executor(
        BackendPolicy(), cwd=workspace, probe=lambda **_: _Info(),
        sandbox_roots=[_Root(workspace, True), _Root(extra, True), _Root(readonly, False)],
    )
    if not sandbox_available():
        executor.close()
        pytest.skip("needs the macOS sandbox tool")
    profile = executor._inner._sandbox_profile

    def group(marker: str) -> str:
        """The balanced parenthesised group that starts at ``marker``."""
        start = profile.index(marker) + len(marker)
        depth, out = 1, []
        for char in profile[start:]:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    break
            out.append(char)
        return "".join(out)

    write_group = group("(allow file-write*")
    read_group = group("(allow file-read* file-map-executable")
    assert str(extra) in write_group and str(workspace) in write_group
    assert str(readonly) not in write_group, "a read-only root must not become writable"
    assert str(readonly) in read_group, "a read-only root must still be readable"
    executor.close()


def test_a_folder_granted_after_construction_reaches_the_profile_now(tmp_path):
    """WF-32 — a root granted mid-conversation reaches the sandbox without a restart.

    The session has ONE shared root list and `manager.add_root` mutates it in place. Copying that
    list in `PolicyExecutor.__init__` froze the profile's write (and read) set at build time, so a
    folder granted mid-conversation was answered `auto_allowed` while the very next `ls`/`cat`
    inside it still failed with `Operation not permitted` — until the backend restarted. RED
    before the fix: nothing re-read the list, so the new root never entered this profile.
    """
    from coworker.tools.executor_policy import BackendPolicy, build_policy_executor

    class _Info:
        available = False
        name = ""
        version = ""
        detail = "stub: no runtime"

    workspace = tmp_path / "ws"
    granted = tmp_path / "granted"
    for path in (workspace, granted):
        path.mkdir()

    class _Root:  # duck-typed exactly like permissions.RootDir
        def __init__(self, path: Path, writable: bool) -> None:
            self.path = str(path)
            self.writable = writable

    roots = [_Root(workspace, True)]
    executor = build_policy_executor(
        BackendPolicy(), cwd=workspace, probe=lambda **_: _Info(), sandbox_roots=roots,
    )
    if not sandbox_available():
        executor.close()
        pytest.skip("needs the macOS sandbox tool")
    before = executor._inner._sandbox_profile
    assert str(granted) not in before

    # The grant, performed exactly the way `manager.add_root` performs it: the one shared list
    # the permission engine and the executor both hold is mutated in place.
    roots.append(_Root(granted, True))

    assert executor.refresh_sandbox_roots() is True
    after = executor._inner._sandbox_profile
    assert str(granted) in after, "the new root must be in the rebuilt profile"
    assert profile_digest(after) != profile_digest(before)
    # Idempotent: a second ask has nothing left to do (and must not rebuild again).
    assert executor.refresh_sandbox_roots() is False
    executor.close()


def test_a_rebound_root_list_is_followed_too(tmp_path):
    """WF-32 (the rebind half) — the pre-conversation folder choice can REPLACE the root list.

    `manager.remove_root` rebinds (`engine.roots = [promoted, *rest]`) rather than mutating in
    place, so an executor that only watched the original list object would keep a profile for
    grants the session no longer has. The live source is what the session actually holds.
    """
    from coworker.tools.executor_policy import BackendPolicy, build_policy_executor

    class _Info:
        available = False
        name = ""
        version = ""
        detail = "stub: no runtime"

    workspace = tmp_path / "ws"
    granted = tmp_path / "granted"
    for path in (workspace, granted):
        path.mkdir()

    class _Root:
        def __init__(self, path: Path, writable: bool) -> None:
            self.path = str(path)
            self.writable = writable

    current: dict = {"roots": [_Root(workspace, True)]}
    executor = build_policy_executor(
        BackendPolicy(), cwd=workspace, probe=lambda **_: _Info(),
        sandbox_roots=current["roots"],
        # The shape `agent.build_engine` wires: the source reads whatever the session holds now.
        roots_provider=lambda: current["roots"],
    )
    if not sandbox_available():
        executor.close()
        pytest.skip("needs the macOS sandbox tool")
    assert str(granted) not in executor._inner._sandbox_profile

    current["roots"] = [_Root(workspace, True), _Root(granted, True)]  # a rebind, not a mutation

    assert executor.refresh_sandbox_roots() is True
    assert str(granted) in executor._inner._sandbox_profile
    executor.close()
