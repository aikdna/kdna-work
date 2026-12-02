"""Phase 0 - container execution backend (plan section 4.5 / 7 stage 0).

Tests that do not need a container runtime always run (environment whitelist, run
argv, refusal to fall back). Tests that need one are gated on a live probe and
``skip`` with the probe's own diagnosis when this machine has no usable runtime -
a skip here is an honest "not verified on this host", never a pass.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path

import pytest

IMAGE = os.environ.get("KDNWORK_CONTAINER_TEST_IMAGE", "python:3.12-slim")


def _mod():
    from coworker.tools import executor_container

    assert hasattr(executor_container, "ContainerExecutor"), (
        "container backend missing (RED before the Phase 0 implementation)"
    )
    return executor_container


def _probe():
    return _mod().probe_container_runtime()


# --------------------------------------------------------------------------- #
# Always-run tests: no runtime needed
# --------------------------------------------------------------------------- #

HOST_ENV_WITH_CREDENTIALS = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/Users/someone",
    "LANG": "en_US.UTF-8",
    "TERM": "xterm-256color",
    "TMPDIR": "/var/folders/tmp",
    "ANTHROPIC_API_KEY": "sk-ant-fake",
    "OPENAI_API_KEY": "sk-fake",
    "AWS_SECRET_ACCESS_KEY": "fake",
    "AWS_ACCESS_KEY_ID": "AKIAFAKE",
    "GITHUB_TOKEN": "ghp_fake",
    "COWORKER_STATE_DIR": "/Users/someone/.kdnawork/state",
    "KDNWORK_STATE_DIR": "/Users/someone/.kdnawork/state",
    "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
    "HISTFILE": "/Users/someone/.zsh_history",
}

CREDENTIAL_NAMES = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "GITHUB_TOKEN",
)


def test_container_env_is_a_positive_whitelist():
    mod = _mod()
    env = mod.container_env(HOST_ENV_WITH_CREDENTIALS).env
    assert env["HOME"] == mod.CONTAINER_HOME
    assert env["LANG"] == "en_US.UTF-8"
    assert env["TERM"] == "xterm-256color"
    assert mod.CONTAINER_HOME in env["PATH"]
    # Host-only state and agent plumbing never travel into the execution process.
    for name in ("COWORKER_STATE_DIR", "KDNWORK_STATE_DIR", "SSH_AUTH_SOCK", "HISTFILE"):
        assert name not in env, name
    assert "TMPDIR" not in env or env["TMPDIR"].startswith("/tmp")


def test_container_env_never_carries_model_or_provider_credentials():
    mod = _mod()
    result = mod.container_env(HOST_ENV_WITH_CREDENTIALS)
    for name in CREDENTIAL_NAMES:
        assert name not in result.env, name
        assert name in result.dropped, name
    # Defence in depth: an explicit request cannot smuggle one in either.
    forced = mod.container_env(
        HOST_ENV_WITH_CREDENTIALS,
        extra={"ANTHROPIC_API_KEY": "leak", "KDNWORK_EXTRA": "ok"},
    )
    assert "ANTHROPIC_API_KEY" not in forced.env
    assert "ANTHROPIC_API_KEY" in forced.refused
    assert forced.env["KDNWORK_EXTRA"] == "ok"


def test_network_policy_defaults_to_none_and_needs_an_explicit_decision():
    mod = _mod()
    default = mod.NetworkPolicy()
    assert default.mode == "none"
    assert default.allow_destinations == ()
    with pytest.raises(ValueError):
        mod.NetworkPolicy(mode="restricted")  # restricted without destinations is not a policy
    with pytest.raises(ValueError):
        mod.NetworkPolicy.open("")  # an open network needs a recorded reason
    opened = mod.NetworkPolicy.open("Owner-approved dependency install")
    assert opened.mode == "open"
    assert opened.justification
    assert mod.NetworkPolicy.restricted(["pypi.org"]).allow_destinations == ("pypi.org",)


def test_run_argv_carries_isolation_limits_mounts_and_whitelist(tmp_path):
    mod = _mod()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    spec = mod.ContainerSpec(
        name="kdna-test-spec",
        image=IMAGE,
        runtime="docker",
        workspace=mod.Mount(host_path=str(workspace), container_path="/workspace", writable=True),
        env={"PATH": "/usr/bin:/bin", "HOME": mod.CONTAINER_HOME},
        network=mod.NetworkPolicy(),
        limits=mod.ResourceLimits(cpus=2, memory_mb=2048, pids=256, disk_mb=4096),
    )
    argv = spec.run_argv()
    joined = " ".join(argv)
    assert argv[:2] == ["docker", "run"]
    assert "--network" in argv and argv[argv.index("--network") + 1] == "none"
    assert "--read-only" in argv
    assert "--cap-drop" in argv and "ALL" in argv
    assert "--security-opt" in argv and "no-new-privileges" in argv
    assert f"{workspace}:/workspace" in joined
    assert "--cpus" in argv and argv[argv.index("--cpus") + 1] == "2"
    assert "--memory" in argv and argv[argv.index("--memory") + 1] == "2048m"
    assert "--pids-limit" in argv and argv[argv.index("--pids-limit") + 1] == "256"
    assert "--storage-opt" in argv and "size=4096m" in joined
    assert "PATH=/usr/bin:/bin" in argv  # whitelisted env only
    for name in CREDENTIAL_NAMES:
        assert name not in joined
    # The docker socket is never handed to the container.
    assert "docker.sock" not in joined


def test_executor_refuses_to_start_without_a_runtime(tmp_path, monkeypatch):
    mod = _mod()
    unavailable = mod.ContainerRuntimeInfo(
        available=False, name=None, version=None, detail="probe disabled for this test"
    )
    monkeypatch.setattr(mod, "probe_container_runtime", lambda *a, **k: unavailable)
    with pytest.raises(mod.ContainerRuntimeUnavailable) as exc:
        mod.ContainerExecutor(cwd=tmp_path, image=IMAGE)
    assert "probe disabled" in str(exc.value)


# --------------------------------------------------------------------------- #
# Runtime-gated tests
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def runtime():
    info = _probe()
    if not info.available:
        pytest.skip(f"container runtime unavailable on this host: {info.detail}")
    return info


@pytest.fixture(scope="module")
def workspace_root():
    """A workspace the container runtime actually shares.

    colima's virtiofs (and Docker Desktop) share the user's home directory; `$TMPDIR`
    (`/private/var/folders/...`) is NOT shared by colima, so a "workspace" there would be an
    empty directory inside the container. `KDNWORK_CONTAINER_TEST_ROOT` overrides the root.
    """
    root = Path(
        os.environ.get(
            "KDNWORK_CONTAINER_TEST_ROOT",
            str(Path.home() / ".kdna-phase0-container-tests"),
        )
    ) / f"run-{uuid.uuid4().hex[:8]}"
    root.mkdir(parents=True, exist_ok=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(scope="module")
def workspace(workspace_root):
    path = workspace_root / "ws"
    path.mkdir(parents=True)
    (path / "hello.txt").write_text("from the workspace\n", encoding="utf-8")
    return path


@pytest.fixture
def executor(runtime, workspace):
    mod = _mod()
    ex = mod.ContainerExecutor(
        cwd=workspace, image=IMAGE, session_name=f"kdna-phase0-{uuid.uuid4().hex[:8]}"
    )
    try:
        yield ex
    finally:
        ex.close()


def test_container_is_a_fresh_namespace_without_host_paths(executor):
    result = executor.run(
        "ls / ; echo '---' ; test -e /Users && echo has-users || echo no-users ; "
        "test -e /var/run/docker.sock && echo has-socket || echo no-socket"
    )
    assert result["exit_code"] == 0, result
    assert "no-users" in result["output"]
    assert "no-socket" in result["output"]
    assert "workspace" in result["output"]


def test_writes_outside_the_workspace_are_blocked_and_the_host_is_untouched(executor, tmp_path):
    sentinel = Path("/tmp") / f"kdna-phase0-sentinel-{uuid.uuid4().hex}"
    sentinel.write_text("host file\n", encoding="utf-8")
    try:
        result = executor.run(
            "echo probe > /etc/kdna-probe ; echo exit=$? ; "
            f"echo probe > {sentinel} ; echo outer=$? ; cat {sentinel} ; "
            "echo inside > ./written-in-workspace.txt ; echo inner=$?"
        )
        output = result["output"]
        assert "exit=1" in output or "exit=2" in output, output  # read-only rootfs
        # The same path inside the container is the container's own tmpfs: the write
        # succeeds there and the host file keeps its original bytes.
        assert "outer=0" in output, output
        assert "inner=0" in output, output
        assert "host file" not in output, "the container must not read the host file"
        assert sentinel.read_text(encoding="utf-8") == "host file\n"
        # Workspace writes really land on the host workspace (the mount is verified at start).
        assert (Path(executor.cwd_host) / "written-in-workspace.txt").exists()
    finally:
        sentinel.unlink(missing_ok=True)


def test_reads_outside_the_workspace_do_not_reach_the_host(executor):
    import socket

    host_secret = Path("/tmp") / f"kdna-phase0-secret-{uuid.uuid4().hex}"
    host_secret.write_text("host-only\n", encoding="utf-8")
    try:
        result = executor.run(
            f"cat {host_secret} > /dev/null 2>&1 ; echo read=$? ; "
            "ls /tmp | grep -c kdna-phase0-secret || true ; "
            "cat /etc/hostname"
        )
        output = result["output"]
        assert "host-only" not in output
        assert "read=1" in output, output  # the host file is not there at all
        assert "0" in output.splitlines(), output  # nothing of it in the container's /tmp
        # The container has its own hostname (/etc/hostname is the container's, not ours).
        assert result["exit_code"] == 0
        assert output.strip().splitlines()[-1] != socket.gethostname()
    finally:
        host_secret.unlink(missing_ok=True)


def test_symlink_escape_is_confined_to_the_container_namespace(executor):
    host_secret = Path("/tmp") / f"kdna-phase0-symlink-{uuid.uuid4().hex}"
    host_secret.write_text("host-only\n", encoding="utf-8")
    try:
        result = executor.run(
            "ln -sfn /tmp ./tmp-link ; ls ./tmp-link | grep -c kdna-phase0-symlink ; echo ls=$? ; "
            "cat ./tmp-link/" + host_secret.name + " ; echo cat=$? ; "
            "ln -sfn / ./root-link ; cat ./root-link/workspace/hello.txt"
        )
        output = result["output"]
        assert "host-only" not in output
        assert "cat=1" in output, output
        assert "from the workspace" in output  # symlink to / stays inside the container
    finally:
        host_secret.unlink(missing_ok=True)


def test_default_network_is_unreachable(executor):
    result = executor.run(
        "python3 - <<'PY'\n"
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 443), timeout=3)\n"
        "    print('CONNECTED')\n"
        "except OSError as exc:\n"
        "    print('BLOCKED', type(exc).__name__)\n"
        "PY"
    )
    assert "BLOCKED" in result["output"], result
    assert "CONNECTED" not in result["output"]


def test_subprocesses_and_persistent_state_work_inside_the_container(executor, workspace):
    mod = _mod()
    first = executor.run("pwd ; mkdir -p sub && cd sub && pwd ; python3 -c 'print(6*7)'")
    assert first["exit_code"] == 0, first
    assert "42" in first["output"]
    # Session persistence: cwd survives into the next tool call, same container.
    second = executor.run("pwd")
    assert second["output"].strip().endswith("sub"), second
    session_id = executor.session_info()["container_id"]
    third = executor.run("echo still-here")
    assert executor.session_info()["container_id"] == session_id
    assert "still-here" in third["output"]
    assert mod.CONTAINER_WORKSPACE in second["output"]

    # Installed packages persist across calls: install an offline wheel built here.
    wheel = workspace / "kdna_probe-0.0.1-py3-none-any.whl"
    _write_probe_wheel(wheel)
    install = executor.run(
        "python3 -m pip install --no-index --quiet "
        f"--target {mod.CONTAINER_WORKSPACE}/.kdna-pkgs "
        f"{mod.CONTAINER_WORKSPACE}/{wheel.name}"
    )
    assert install["exit_code"] == 0, install
    # ... and the next tool call can import what the previous call installed.
    use = executor.run(
        f"PYTHONPATH={mod.CONTAINER_WORKSPACE}/.kdna-pkgs "
        "python3 -c 'import kdna_probe; print(kdna_probe.HELLO)'"
    )
    assert use["exit_code"] == 0, use
    assert "phase0-probe" in use["output"]


@pytest.fixture
def foreground_executor(runtime, workspace):
    # This additional control never causes a missing image to be pulled.
    available = subprocess.run(
        [runtime.name, "image", "inspect", IMAGE], capture_output=True, timeout=10,
    )
    if available.returncode != 0:
        pytest.skip("foreground control requires an already installed container image")
    ex = _mod().ContainerExecutor(
        cwd=workspace, image=IMAGE, session_name=f"kdna-foreground-{uuid.uuid4().hex[:8]}",
    )
    try:
        yield ex
    finally:
        ex.close()


@pytest.mark.skipif(
    os.environ.get("KDNWORK_TEST_SHELL_CONTAINER") != "1",
    reason="additional real-container control requires explicit opt-in",
)
def test_unknown_foreground_preserves_container_and_separate_background(foreground_executor, workspace, monkeypatch):
    """Real container/background boundary; a skip is not acceptance."""
    executor = foreground_executor
    container_id = executor.container_id
    started = executor.run_background("printf 'background-ready\\n'; sleep 60")
    task_id = started["task_id"]
    try:
        result = executor.run("printf 'once\\n' >> foreground-effect.txt; printf 'witness\\n'; exit")
        assert result["exit_code"] is None
        assert result["completion_reason"] == "stream_eof"
        assert result["foreground_channel_state"] == "closed"
        assert executor.container_id == container_id
        assert executor.background_output(task_id)["status"] == "running"
        assert result["foreground_recovery"] == "new_executor_required"
        assert result["foreground_cleanup_scope"] == "host_exec_client"
        assert "other command processes may still be running" in result["error"]
        assert executor._proc.poll() is not None
        spawns = []

        def forbidden_spawn():
            spawns.append(True)
            raise AssertionError("invalid container foreground must not respawn")

        monkeypatch.setattr(executor, "_spawn", forbidden_spawn)
        following = executor.run("printf 'explicit-new\\n' >> refused-effect.txt")
        assert following["exit_code"] is None
        assert following["foreground_recovery"] == "new_executor_required"
        assert "this new command was not started" in following["error"]
        assert not spawns and not (workspace / "refused-effect.txt").exists()
        assert (workspace / "foreground-effect.txt").read_text().splitlines() == ["once"]
        assert executor.container_id == container_id
        assert executor.background_output(task_id)["status"] == "running"
    finally:
        executor.background_kill(task_id)


def test_timeout_cancel_leaves_no_residual_processes_and_close_removes_the_container(
    runtime, workspace
):
    mod = _mod()
    name = f"kdna-phase0-cancel-{uuid.uuid4().hex[:8]}"
    ex = mod.ContainerExecutor(cwd=workspace, image=IMAGE, session_name=name)
    try:
        result = ex.run("sleep 293 & sleep 293 & wait", timeout=2)
        assert result["timed_out"] is True, result
        leftovers = ex.run("ps -eo args | grep -v grep | grep -c 'sleep 293' || true")
        assert leftovers["output"].strip().splitlines()[-1] == "0", leftovers
        listing = _docker_output(runtime.name, ["exec", ex.container_name, "sh", "-c",
                                                "ps -eo args"])
        assert "sleep 293" not in listing, listing
    finally:
        ex.close()
    running = _docker_output(runtime.name, ["ps", "-a", "--filter", f"name={name}", "--format",
                                            "{{.Names}}"])
    assert name not in running, running


def test_declared_limits_and_isolation_flags_reach_the_runtime(runtime, workspace):
    mod = _mod()
    ex = mod.ContainerExecutor(
        cwd=workspace,
        image=IMAGE,
        session_name=f"kdna-phase0-limits-{uuid.uuid4().hex[:8]}",
        limits=mod.ResourceLimits(cpus=2, memory_mb=2048, pids=128, disk_mb=None),
    )
    try:
        ex.run("echo warm")
        inspect = _docker_output(
            runtime.name,
            ["inspect", "-f",
             "{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}} {{.HostConfig.PidsLimit}} "
             "{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}}",
             ex.container_name],
        )
        memory, nanocpus, pids, network, readonly = inspect.split()
        assert memory == str(2048 * 1024 * 1024), inspect
        assert nanocpus == str(2 * 1_000_000_000), inspect
        assert pids == "128", inspect
        assert network == "none", inspect
        assert readonly == "true", inspect
    finally:
        ex.close()


def test_two_sessions_do_not_share_a_container(runtime, workspace):
    mod = _mod()
    one = mod.ContainerExecutor(cwd=workspace, image=IMAGE,
                                session_name=f"kdna-phase0-a-{uuid.uuid4().hex[:6]}")
    two = mod.ContainerExecutor(cwd=workspace, image=IMAGE,
                                session_name=f"kdna-phase0-b-{uuid.uuid4().hex[:6]}")
    try:
        assert one.container_id != two.container_id
        # Separate containers: a file on one session's root filesystem is not in the other
        # (they do share the workspace mount, which is a per-session configuration choice).
        one.run("mkdir -p /only-in-one")
        two.run("mkdir -p /only-in-two")
        assert "separate" in one.run("test -e /only-in-two && echo shared || echo separate")["output"]
        assert "separate" in two.run("test -e /only-in-one && echo shared || echo separate")["output"]
    finally:
        one.close()
        two.close()


def test_unshared_workspace_is_refused_instead_of_running_empty(runtime, tmp_path, monkeypatch):
    """The mount is verified at start: if the runtime does not actually share the host
    workspace, the session is refused rather than run against an empty directory."""
    mod = _mod()
    monkeypatch.setattr(
        mod.ContainerExecutor, "_exec_in_container", lambda self, script, timeout=60.0: "\n"
    )
    name = f"kdna-phase0-nomount-{uuid.uuid4().hex[:6]}"
    with pytest.raises(mod.ContainerStartError) as exc:
        mod.ContainerExecutor(cwd=tmp_path, image=IMAGE, session_name=name)
    assert "cannot see the host workspace" in str(exc.value)
    leftover = _docker_output(runtime.name, ["ps", "-a", "--filter", f"name={name}",
                                             "--format", "{{.Names}}"])
    assert name not in leftover, leftover


def test_real_unshared_path_refuses_or_proves_a_verified_mount(runtime, tmp_path):
    """Real-host check: `pytest`'s tmp_path is under `$TMPDIR`, which colima does not share.
    Either the start is refused (this host), or the runtime shares it and the verification
    proves that container writes reach the host directory."""
    mod = _mod()
    name = f"kdna-phase0-tmp-{uuid.uuid4().hex[:6]}"
    try:
        ex = mod.ContainerExecutor(cwd=tmp_path, image=IMAGE, session_name=name)
    except mod.ContainerStartError as exc:
        assert "cannot see the host workspace" in str(exc) or "do not reach" in str(exc)
        return
    try:
        assert ex.session_info()["workspace_mount_verified"] is True
        ex.run("echo proof > ./proof.txt")
        assert (tmp_path / "proof.txt").read_text(encoding="utf-8").strip() == "proof"
    finally:
        ex.close()


def test_restricted_network_is_enforced_or_the_start_is_refused(runtime, workspace):
    mod = _mod()
    policy = mod.NetworkPolicy.restricted(["1.1.1.1"])
    try:
        ex = mod.ContainerExecutor(
            cwd=workspace,
            image=IMAGE,
            session_name=f"kdna-phase0-net-{uuid.uuid4().hex[:6]}",
            network=policy,
        )
    except mod.ContainerStartError as exc:
        # A host/image that cannot enforce a destination allowlist must refuse to
        # start rather than run with an open network.
        assert "restricted" in str(exc) or "iptables" in str(exc), str(exc)
        return
    try:
        rules = ex.run("iptables -S OUTPUT || true")
        assert "DROP" in rules["output"], rules
        assert ex.session_info()["network"]["mode"] == "restricted"
    finally:
        ex.close()


def test_open_network_is_an_explicit_recorded_decision(runtime, workspace):
    mod = _mod()
    policy = mod.NetworkPolicy.open("Owner-approved dependency install (test)")
    ex = mod.ContainerExecutor(
        cwd=workspace,
        image=IMAGE,
        session_name=f"kdna-phase0-open-{uuid.uuid4().hex[:6]}",
        network=policy,
    )
    try:
        info = ex.session_info()
        assert info["network"]["mode"] == "open"
        assert policy.justification in info["network"]["justification"]
    finally:
        ex.close()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _docker_output(runtime_name: str, argv: list[str]) -> str:
    proc = subprocess.run(
        [runtime_name, *argv], capture_output=True, text=True, timeout=60
    )
    return (proc.stdout or "") + (proc.stderr or "")


def _write_probe_wheel(path: Path) -> None:
    """A minimal offline-installable pure-python wheel, so the persistence test never
    needs the network (which is off by default)."""
    import base64
    import csv
    import hashlib
    import io

    dist_info = "kdna_probe-0.0.1.dist-info"
    files = {
        "kdna_probe/__init__.py": "HELLO = 'phase0-probe'\n",
        f"{dist_info}/METADATA": (
            "Metadata-Version: 2.1\nName: kdna-probe\nVersion: 0.0.1\n"
        ),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: kdna-phase0\nRoot-Is-Purelib: true\n"
            "Tag: py3-none-any\n"
        ),
    }
    record = io.StringIO()
    writer = csv.writer(record, lineterminator="\n")
    for name, body in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(body.encode()).digest())
        writer.writerow([name, f"sha256={digest.rstrip(b'=').decode()}", len(body)])
    writer.writerow([f"{dist_info}/RECORD", "", ""])
    files[f"{dist_info}/RECORD"] = record.getvalue()
    with zipfile.ZipFile(path, "w") as archive:
        for name, body in files.items():
            archive.writestr(name, body)
