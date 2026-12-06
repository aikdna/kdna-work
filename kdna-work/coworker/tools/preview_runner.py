"""Host-side runner for a session's one loopback preview (Track R · WF-42 后半).

The assistant cannot start this itself: `run_shell run_in_background` is refused by name
(`assistant_background_shell_not_enabled`, `server/manager.py:1052/1064`) and the session's
profile denies `setsid`/`setpgid` (`tools/project_executor.py:120`). So Work starts the
session's preview **on the session's behalf**, in the host process, and keeps the handle —
the lifetime belongs to whoever started it, which is what makes "关掉后端口也不可达" true by
construction instead of by the model remembering to clean up.

Port authority (WF-34 ①): the session reserved exactly one loopback port when its executor was
built (`tools/executor_policy.py:852`), the same number is in the profile that already allows
`(local ip "localhost:<port>")`, and in `$KDNAWORK_PREVIEW_PORT` (`agent.py:341-342`). This
runner reuses the session's **frozen** profile and binds **that** port or refuses: it never
reserves a second one, so the profile and the listener cannot drift apart.

Not the project path: an approved project keeps `project_preview_start` / `project_preview`
(`tools/project_preview.py`). This module deliberately does not reuse `ProjectPreview` — that
class is built around a `ProjectExecutor` (`check()`, `workspace`, `writable_roots`), none of
which a `PolicyExecutor` has, and an approved project's preview is a different authority than a
plain session's.
"""
from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from coworker.tools import schema as ai

from ..permissions import current_action_approval
from .local_sandbox import SANDBOX_EXECUTABLE
from .project_executor import _close_owned_group
from .registry import ToolExecutionError, current_tool_execution


def listener_owned_by(proc, port: int) -> bool:
    """Whether every listener on `port` belongs to this runner's process group.

    The same judgement as the project path's `ProjectPreview._owned_listener`
    (`tools/project_preview.py:96-107`): a competing service that won the port race must not be
    mistaken for ours. Re-pointing that copy at this function is a named follow-up, not a silent
    duplicate — but it is out of this minimal slice, which touches exactly one existing module.
    """
    if proc is None or proc.poll() is not None:
        return False
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"],
        capture_output=True, text=True, timeout=2, env={"PATH": "/usr/bin:/bin:/usr/sbin"})
    pids = [int(line[1:]) for line in result.stdout.splitlines()
            if line.startswith("p") and line[1:].isdigit()]
    try:
        return bool(pids) and all(os.getpgid(pid) == proc.pid for pid in pids)
    except ProcessLookupError:
        return False


class SessionPreviewRunner:
    """One host-owned preview server for one session, at the port the session already holds."""

    def __init__(self, executor):
        self.executor = executor
        self.proc = None
        self.logs = deque(maxlen=60)
        self._closed = False

    # -- the session's own port, or nothing -------------------------------------
    @property
    def port(self) -> int:
        port = getattr(self.executor, "preview_port", None)
        if not isinstance(port, int) or not 1024 <= port <= 65535:
            raise RuntimeError("session_preview_port_not_allocated")
        return port

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _materialize(self) -> None:
        # A PolicyExecutor builds its local backend lazily; asking for the profile materializes it
        # exactly once. `refresh_sandbox_roots` rebuilds that backend with the same preview port
        # (`executor_policy.py:587`), so the number this runner binds cannot drift under it.
        resolve = getattr(self.executor, "_resolve", None)
        if callable(resolve):
            resolve()

    def _sandbox(self):
        """The session's own frozen profile + environment, or a refusal that names the gap."""
        self._materialize()
        inner = getattr(self.executor, "_inner", None)
        profile = getattr(inner, "_sandbox_profile", None)
        env = getattr(inner, "_env", None)
        if not isinstance(profile, str) or not profile:
            raise RuntimeError("session_preview_sandbox_unavailable")
        if not isinstance(env, dict) or not env:
            raise RuntimeError("session_preview_environment_unavailable")
        cwd = getattr(inner, "cwd", None) or getattr(self.executor, "cwd", ".")
        return profile, dict(env), Path(cwd)

    def status(self) -> dict:
        port = getattr(self.executor, "preview_port", None)
        known = isinstance(port, int)
        return {
            "available": known,
            "port": port if known else None,
            "running": self.running,
            "url": f"http://127.0.0.1:{port}/" if self.running and known else None,
            "owned_listener": listener_owned_by(self.proc, port) if self.running else False,
            "started_by": "host",
            "logs_tail": list(self.logs)[-10:],
        }

    def start(self, command: str) -> dict:
        if self._closed:
            raise RuntimeError("session_preview_closed")
        if self.running:
            raise RuntimeError("session_preview_already_running")
        if "{port}" not in command:
            raise ValueError("session_preview_command_requires_port_placeholder")
        port = self.port
        profile, env, cwd = self._sandbox()
        # The profile was frozen around this number, so a port that is taken right now is a
        # refusal, not a reason to serve a different one: only this port is allowed through, and
        # only by the process group we are about to create.
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError as exc:
                raise RuntimeError(f"session_preview_port_unavailable: {exc}") from exc
        self.proc = subprocess.Popen(
            [SANDBOX_EXECUTABLE, "-p", profile, "/bin/bash", "-c",
             command.replace("{port}", str(port))],
            cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            start_new_session=True)
        proc = self.proc

        def consume():
            for line in proc.stdout:
                self.logs.append(line[:1000])

        threading.Thread(target=consume, daemon=True).start()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                self.stop()
                raise RuntimeError("session_preview_server_exited")
            if listener_owned_by(proc, port):
                return {"ok": True, "port": port, "url": f"http://127.0.0.1:{port}/",
                        "scope": "session-owned preview only", "started_by": "host",
                        "lifetime": "until session_preview stop / session close"}
            time.sleep(.1)
        self.stop()
        raise RuntimeError("session_preview_listener_not_owned_or_not_ready")

    def stop(self) -> dict:
        """End this server and free the port; the runner stays reusable (same port)."""
        proc, self.proc = self.proc, None
        if proc is not None:
            _close_owned_group(proc)
        return {"ok": True, "stopped": True,
                "port": getattr(self.executor, "preview_port", None)}

    def close(self) -> dict:
        """Session-scoped shutdown: terminal, no restart."""
        result = self.stop()
        self._closed = True
        return result


def bind_session_preview_tools(engine, executor) -> SessionPreviewRunner:
    """Give one session the host-side way to start and stop its own preview (WF-42 后半)."""
    runner = SessionPreviewRunner(executor)
    engine.session_preview = runner
    bound = {}

    def guard(name):
        current = current_tool_execution.get()
        if not current or current[0] is not engine.registry or current[1].func is not bound[name]:
            raise ToolExecutionError({"error": "session_preview_bound_context_required"})
        if getattr(engine, "project_authority", None):
            # An approved project owns `project_preview_start` / `project_preview`. This runner
            # must not become a second, differently-shaped way into the same session, and the
            # ordering that would decide it statically (build_engine before
            # `configure_project_authority` swaps the executor) is not one this tool can rely on.
            raise ToolExecutionError({"error": "session_preview_not_available_in_project"})

    def session_preview_start(command: str):
        """Start this session's local web page so the user can look at it inside Work.

        Work runs the server, not you: there is no background shell to reach for, and nothing
        here changes that. Write `{port}` where the port belongs and Work substitutes the one
        loopback port this session may bind, then returns the URL to show the user. Example:
        `python3 -m http.server {port} --bind 127.0.0.1` (run it in the folder that holds the
        page). Stop it with `session_preview`.
        """
        guard("session_preview_start")
        context = current_action_approval.get()
        if engine.approvals is not None:
            if context is None or context[0] is not engine.approvals:
                raise ToolExecutionError({"error": "session_preview_approval_binding_required"})
            engine.approvals.verify("session_preview_start", {"command": command},
                                    cwd=str(getattr(executor, "cwd", "")),
                                    env=getattr(executor, "_env", None), binding=context[1])
        try:
            return runner.start(command)
        except Exception as exc:  # noqa: BLE001 — the caller gets the reason, not a traceback
            runner.stop()
            raise ToolExecutionError({"error": str(exc)[:200]}) from exc

    def session_preview(action: str = "status"):
        """Look at, or stop, the preview started by `session_preview_start`.

        `status` reports the URL and whether the server is still listening; `stop` shuts it down
        and frees the port. No URL is accepted here: a session's preview is always its own one
        loopback origin.
        """
        guard("session_preview")
        if action == "stop":
            return runner.stop()
        if action != "status":
            raise ToolExecutionError({"error": "session_preview_action_invalid"})
        return runner.status()

    for fn in (session_preview_start, session_preview):
        fn.__aisuite_tool_metadata__ = ai.ToolMetadata(
            name=fn.__name__, category="session-preview", risk_level="medium",
            requires_approval=True)
        bound[fn.__name__] = fn
        engine.registry.register(fn)
    return runner
