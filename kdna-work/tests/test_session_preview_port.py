"""WF-34 ① — the session path hands its sandbox exactly one preview port.

V's run `20260925T084302Z-c3bf9b36` (case `software-permission`, finding WF-14): in a super
assistant session where the user had just granted a folder, Work built a page and tried to serve
it — `nohup python3 -m http.server 8814 …` — and the sandbox refused the bind at `socket.bind()`
with `PermissionError: [Errno 1] Operation not permitted`; port 8814 never listened. Only the
*project* path ever passed a `preview_port` (`485e1791`), so the general session path's macOS
profile carried no network rule at all.

The repair reserves one loopback port when the session's executor is built and threads it into
the same profile generator the project path uses. Four constraints had to hold, and each is
pinned below: loopback-intent (never a wildcard rule), **that one port only**, egress untouched,
and no card added (this unit does not touch `docs/acceptance-lab/scenarios.json`).

Two limits are pinned as tests rather than left to a reader's assumption — see the named-limit
tests at the bottom: the profile can scope the **port** but not the **bind address**, and it
grants no outbound, so a health check run *inside* the sandbox cannot connect to the very port it
serves (the product's own preview browser runs on the host, outside the profile).
"""

from __future__ import annotations

import socket
import subprocess
import threading
import time

import pytest

from coworker.tools.executor_policy import allocate_preview_port, build_policy_executor
from coworker.tools.local_sandbox import build_sandboxed_local_executor, sandbox_available


class _StubProvider:
    def complete(self, *args, **kwargs):  # pragma: no cover - never called here
        raise AssertionError("no model call in this test")


def _session_engine(tmp_path, monkeypatch):
    """The real session path: `build_engine` decides the executor for a workspace session."""
    from coworker import agent as agent_module
    from coworker.agents import cowork_agent

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    return agent_module.build_engine(
        agent=cowork_agent(), workspace=tmp_path, provider=_StubProvider()
    )


def _network_lines(profile: str) -> list[str]:
    return [line for line in profile.splitlines() if "network" in line]


# --------------------------------------------------------------------------- #
# the reservation itself: loopback, and a permission rather than a listener
# --------------------------------------------------------------------------- #


def test_the_reserved_port_is_a_free_loopback_port():
    port = allocate_preview_port()
    assert 1024 <= port <= 65535, "project_profile refuses ports below 1024 / above 65535"
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
    # Nothing was left listening: the reservation is released immediately, so the number is a
    # permission the profile hands out, not a service the product started behind the user's back.
    with socket.socket() as client:
        client.settimeout(0.5)
        with pytest.raises(OSError):
            client.connect(("127.0.0.1", port))


# --------------------------------------------------------------------------- #
# the session path carries it into the profile (the actual repair)
# --------------------------------------------------------------------------- #


def test_the_session_path_reserves_a_preview_port(tmp_path, monkeypatch):
    engine = _session_engine(tmp_path, monkeypatch)
    port = engine.executor.preview_port
    assert isinstance(port, int) and 1024 <= port <= 65535, (
        "a workspace session must come up with the one port its profile may open"
    )
    assert engine.executor.session_info()["preview_port"] == port, (
        "the port is reported (session info) so a reader can audit which port was granted"
    )


def test_the_session_can_find_the_port_it_may_use(tmp_path, monkeypatch):
    """WF-42 entry half: a reserved port nobody can find is not an entry point.

    V's run `20260925T125623Z-a74fad79` proved exactly that: the profile carried the port, the
    assistant still had to guess `8814` (and got refused). The same number now rides the sandbox
    environment as a fact a command can read — no prompt sentence, no second source.
    """
    engine = _session_engine(tmp_path, monkeypatch)
    port = engine.executor.preview_port
    inner = engine.executor._inner
    env = getattr(inner, "_env", {}) or {}
    if not env:
        pytest.skip("this host has no sandboxed local environment to inspect")
    assert env.get("KDNAWORK_PREVIEW_PORT") == str(port), (
        "the session's own commands must be able to read the port they are allowed to bind"
    )


def test_the_session_profile_opens_that_port_and_nothing_else(tmp_path, monkeypatch):
    engine = _session_engine(tmp_path, monkeypatch)
    profile = getattr(engine.executor._inner, "_sandbox_profile", None)
    if profile is None:
        pytest.skip("this host has no macOS profile to inspect")
    port = engine.executor.preview_port

    assert _network_lines(profile) == [
        f'(allow network-bind network-inbound (local ip "localhost:{port}"))'
    ], "exactly one network rule, naming the session's own port"
    assert "network-outbound" not in profile, "egress is untouched by this unit"
    assert "0.0.0.0" not in profile and 'ip "*' not in profile


# --------------------------------------------------------------------------- #
# it really works in a real sandbox (host client, like the product's own browser)
# --------------------------------------------------------------------------- #


def _fetch_until_ready(port: int, deadline: float = 6.0) -> str | None:
    """A **host-side** client: the product's preview browser runs outside the profile."""
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.5) as conn:
                conn.sendall(
                    b"GET /index.html HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
                )
                chunks = []
                while True:
                    block = conn.recv(4096)
                    if not block:
                        break
                    chunks.append(block)
                return b"".join(chunks).decode("utf-8", "replace")
        except OSError:
            time.sleep(0.2)
    return None


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_the_session_port_serves_the_page_and_an_unassigned_port_is_still_refused(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    port = allocate_preview_port()
    executor = build_policy_executor(cwd=workspace, preview_port=port)
    try:
        served: dict = {}
        # One request, then the server exits **by itself**: `kill` is refused inside this profile
        # (see the signal limit pinned at the bottom), so a test that relied on it would leave a
        # listener behind on every run — measured, not assumed.
        server = (
            "python3 -c \"import functools,http.server,socketserver,time;"
            "h=functools.partial(http.server.SimpleHTTPRequestHandler,directory='%s');"
            "s=socketserver.TCPServer(('127.0.0.1',%d),h);s.timeout=20;"
            "s.handle_request();time.sleep(3)\""
            % (workspace, port)
        )

        def serve():
            served.update(executor.run(f"{server} & srv=$!; wait $srv", timeout=60))

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        body = _fetch_until_ready(port)
        # The listener address is read the way the acceptance criterion words it: `lsof` from the
        # host, while the server the sandbox started is still up.
        listeners = subprocess.run(
            ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
            capture_output=True, text=True,
        ).stdout
        thread.join(timeout=30)

        assert body is not None, "the granted port must be reachable from the host"
        assert "200 OK" in body and "ok" in body, (
            "the page itself has to render: the profile must also carry the system MIME database "
            "`python3 -m http.server` reads through `mimetypes.init()` on the first request"
        )
        assert f"127.0.0.1:{port}" in listeners, listeners
        assert "0.0.0.0" not in listeners, "the served listener is loopback, not the wildcard"

        # The other port is *not* the one this session's profile names: it stays refused.
        other = allocate_preview_port()
        refused = executor.run(
            "python3 -c \"import socket;socket.socket().bind(('127.0.0.1',%d))\"" % other
        )
        assert refused["exit_code"] != 0
        assert "not permitted" in str(refused.get("output", "")).lower()
    finally:
        executor.close()


# --------------------------------------------------------------------------- #
# named limits (pinned so a later reader cannot assume them away)
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_named_limit_the_profile_scopes_the_port_but_not_the_bind_address(tmp_path):
    """seatbelt's address filter takes only `*` or `localhost` as a host — measured, not assumed.

    `(local ip "127.0.0.1:PORT")` is rejected by `sandbox-exec` with "host must be * or localhost
    in network address", so the loopback-only half of the constraint has to be carried by the
    caller's own `bind(("127.0.0.1", …))` (the product's preview path does exactly that). What the
    kernel *does* enforce is the port: a wildcard bind on the granted port is permitted, and every
    other port is refused.
    """
    workspace = tmp_path / "ws"
    workspace.mkdir()
    port = allocate_preview_port()
    executor = build_sandboxed_local_executor(
        cwd=workspace, roots=[(workspace, True)], preview_port=port
    )
    try:
        wildcard = executor.run(
            "python3 -c \"import socket;s=socket.socket();"
            "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);"
            "s.bind(('0.0.0.0',%d));print('bound-ok');s.close()\"" % port
        )
        assert wildcard["exit_code"] == 0, wildcard

        loopback = executor.run(
            "python3 -c \"import socket;s=socket.socket();"
            "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);"
            "s.bind(('127.0.0.1',%d));print('bound-ok');s.close()\"" % port
        )
        assert loopback["exit_code"] == 0, loopback
    finally:
        executor.close()


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_named_limit_an_in_sandbox_health_check_cannot_reach_the_port(tmp_path):
    """No outbound is granted (constraint ③), so a check inside the sandbox still fails.

    `python3 -c "socket.create_connection(('127.0.0.1', <port>))"` is refused by policy — the
    failure says *no outbound*, not *the page is down*. V's run was misled exactly here (the
    assistant read a refused in-sandbox check as a broken preview); a host-side check, or the
    product's own preview tool, is the way to look.
    """
    workspace = tmp_path / "ws"
    workspace.mkdir()
    port = allocate_preview_port()
    executor = build_sandboxed_local_executor(
        cwd=workspace, roots=[(workspace, True)], preview_port=port
    )
    try:
        attempt = executor.run(
            "python3 -c \"import socket;socket.create_connection(('127.0.0.1',%d),2)\"" % port
        )
        assert attempt["exit_code"] != 0
        assert "not permitted" in str(attempt.get("output", "")).lower()
    finally:
        executor.close()


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_named_limit_a_sandboxed_command_cannot_signal_its_own_child(tmp_path):
    """`kill` is refused inside the profile, so a preview started here cannot be stopped here.

    Measured: `/bin/bash: line 1: kill: (…) - Operation not permitted`. That is why the serve test
    above lets its server exit by itself, and it is a named limit for the "close the preview" half
    of the same journey (`preview-port-unreachable-after-close`): the product's own preview path
    stops its server **from the host**, outside the profile (`project_preview` → `_close_owned_group`),
    which is where stopping has to happen until this is decided on purpose.
    """
    workspace = tmp_path / "ws"
    workspace.mkdir()
    executor = build_sandboxed_local_executor(
        cwd=workspace, roots=[(workspace, True)], preview_port=allocate_preview_port()
    )
    try:
        probe = executor.run("sleep 2 & p=$!; sleep 0.3; kill $p; echo kill_exit=$?")
        output = str(probe.get("output", ""))
        assert "kill_exit=0" not in output, probe
        assert "not permitted" in output.lower(), probe
    finally:
        executor.close()
