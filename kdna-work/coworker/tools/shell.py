"""Persistent shell behind an `Executor` boundary.

`LocalExecutor` keeps one long-lived shell process, so `cd`, `export`, activated venvs,
etc. persist across `run_shell` calls (unlike a per-call `subprocess.run`). The `Executor`
interface is the hedge for a future `ContainerExecutor`/`VMExecutor` (sandboxing) without
touching the engine.

The shell is OS-native: `/bin/bash` on POSIX, `powershell.exe` (`-Command -` REPL) on
Windows. Each backend has its own marker/exit-code protocol and interrupt mechanism, but
the `Executor` contract (and the parsed `{marker} {exit_code} {cwd}` trailer) is identical.

Safety here is permission-gating (high-risk tool → approval) + per-command timeout +
best-effort non-interactive enforcement. A timed-out command is interrupted (SIGINT to the
foreground child on POSIX, Ctrl-Break to the child group on Windows); the shell survives so
session state is preserved.

Background tasks (`run_shell` with `run_in_background`) get their own detached process —
NOT the persistent shell — so a dev server can run while the session keeps working. They
are deliberately not killed by `close()` (which the timeout-recovery path calls); they end
when they exit or via `shell_task_kill`.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, TextIO

from coworker.tools import schema as ai

_IS_WINDOWS = sys.platform == "win32"

# Identity marker owned by this module, never serialized as a result/body field.
_SHELL_RECEIPT_PRODUCER = object()


# ── 阶段 17m: the background-task registry ────────────────────────────────────────────────
# Background commands already exist (`run_shell run_in_background`), but they lived only inside
# their session's executor, so **no surface could state "what is running"** — which is exactly the
# fact the right rail's HUD needs. This is a process-wide, read-only view of those SAME task
# objects: it never starts, stops, restarts or reorders a task, and it never consumes output
# (`status_only`, unlike `read_snapshot`, leaves the agent's incremental-read cursor alone).
#
# Bounded: at most `_BG_LIMIT` entries are kept, oldest **finished** first to go — a running task
# is never evicted. In-memory by design, so a server restart empties the list (recorded as an
# 未验范围 in the 17m evidence: the HUD states what this process knows, not what it remembers).
_BG_LOCK = threading.Lock()
_BG_ENTRIES: "OrderedDict[str | tuple[str, str, str], dict[str, Any]]" = OrderedDict()
_BG_LIMIT = 64


def _register_background(entry: dict[str, Any], *, executor: Any = None) -> None:
    """Record one started background task. Called by the executor, never by the read path."""
    with _BG_LOCK:
        key = entry["task_id"]
        if executor is not None:
            # bg-N is deliberately local to an executor, not a global process
            # handle. Keep the tool contract while separating sessions AND a
            # replacement executor for the same session. Assign under this lock
            # so concurrent registration cannot give one executor two identities.
            identity = getattr(executor, "_background_registry_id", None)
            if identity is None:
                identity = uuid.uuid4().hex
                executor._background_registry_id = identity
            key = (entry.get("session_id", ""), identity, entry["task_id"])
        _BG_ENTRIES[key] = entry
        while len(_BG_ENTRIES) > _BG_LIMIT:
            victim = next(
                (
                    key
                    for key, item in _BG_ENTRIES.items()
                    if getattr(item.get("task"), "proc", None) is None
                    or item["task"].proc.poll() is not None
                ),
                None,
            )
            if victim is None:
                break  # everything is still running — keep them all
            _BG_ENTRIES.pop(victim, None)


def background_snapshot() -> list[dict[str, Any]]:
    """The HUD's read path: running tasks first, then the most recently started ones."""
    with _BG_LOCK:
        entries = list(_BG_ENTRIES.values())
    out: list[dict[str, Any]] = []
    for entry in entries:
        task = entry.get("task")
        probe = getattr(task, "status_only", None)
        live = probe() if callable(probe) else {}
        out.append(
            {
                key: value
                for key, value in entry.items()
                if key != "task"
            }
            | {"status": live.get("status", "unknown"), "exit_code": live.get("exit_code")}
        )
    running_first = sorted(
        out,
        key=lambda item: (0 if item["status"] == "running" else 1, -float(item["started_at"])),
    )
    return running_first


def background_lines_for_session(
    session_id: str, cursors: dict[str, int]
) -> list[dict[str, Any]]:
    """**W39②（第 124 件）**：**本会话**每条后台任务"自 `cursors[task_id]` 之后的新行"——
    **只 peek**（`_BackgroundTask.peek_since`，**不消费**模型那条读游标）。

    返回每条一行：`{task_id, command, status, exit_code, text, cursor}`；`text` 空＝这条没新行。
    **它只读**：既不启动、不停止、不排序任何任务，也不吃掉 `shell_task_output` 的输出。
    """
    with _BG_LOCK:
        entries = list(_BG_ENTRIES.items())
    out: list[dict[str, Any]] = []
    for _key, entry in entries:
        if str(entry.get("session_id") or "") != str(session_id):
            continue
        task = entry.get("task")
        if task is None:
            continue
        task_id = str(entry.get("task_id") or "")
        text, new_cursor = _peek_after(task, int(cursors.get(task_id, 0)))
        probe = getattr(task, "status_only", None)
        live = probe() if callable(probe) else {}
        out.append(
            {
                "task_id": task_id,
                "command": str(entry.get("command") or ""),
                "status": live.get("status", "unknown"),
                "exit_code": live.get("exit_code"),
                "text": text,
                "cursor": new_cursor,
            }
        )
    return out


def _peek_after(task: Any, cursor: int) -> tuple[str, int]:
    """`peek_since` 若在（真任务）就走它；不在（桩）就什么都不给、游标不动。"""
    peek = getattr(task, "peek_since", None)
    if callable(peek):
        return peek(cursor)
    return "", cursor


def _note_background_started(
    executor: Any, result: Any, *, command: str, cwd: str, session_id: Optional[str]
) -> None:
    """Publish one started task to the registry the HUD reads.

    Only a task that really started is recorded: a refusal comes back as ``{"error": …}`` with no
    ``task_id``, and a *refused* command is not running work — the HUD must not count it as one.
    """
    task_id = str((result or {}).get("task_id") or "") if isinstance(result, dict) else ""
    if not task_id:
        return
    lookup = getattr(executor, "background_task", None)
    task = lookup(task_id) if callable(lookup) else getattr(executor, "_bg_tasks", {}).get(task_id)
    _register_background(
        {
            "task_id": task_id,
            "command": command,
            "cwd": cwd,
            "session_id": session_id or "",
            "started_at": time.time(),
            "task": task,
        },
        executor=executor,
    )

# Foreground timeout bounds: long enough for installs/builds/test runs by default, capped so
# a model-requested timeout can't wedge the turn for more than ten minutes.
_DEFAULT_TIMEOUT = 120.0
_MAX_TIMEOUT = 600.0

# Env defaults that discourage commands from blocking on a prompt.
_NONINTERACTIVE_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "DEBIAN_FRONTEND": "noninteractive",
    "PYTHONUNBUFFERED": "1",
    "PIP_NO_INPUT": "1",
}


def _hard_floor_refusal(command: str, *, cwd: str = "") -> Optional[dict[str, Any]]:
    """Refusal payload when `command` is one of the non-bypassable catastrophic classes
    (coworker.risk.HARD_FLOOR_RULES). Checked before anything is spawned; there is no
    parameter or executor setting that switches it off."""
    from ..permissions import hard_floor_refusal

    return hard_floor_refusal(command, cwd=cwd)


def _protected_path_refusal(
    command: str, *, cwd: str = "", roots: Optional[list] = None
) -> Optional[dict[str, Any]]:
    """Refusal payload when `command` names a write into a 阶段 17i read-only surface
    (`.git` / `.agents` / `.codex` inside a writable root).

    Re-checked here, next to the hard floor, for the same reason: the engine's verdict is not the
    last line of defence. `roots` is the session's writable roots; when a caller does not supply
    them the executor's cwd is used as the single root (the persistent shell starts in the
    workspace, so this is the available approximation — see
    `coworker.protected_paths.SHELL_PROTECTED_COVERAGE`)."""
    from ..protected_paths import shell_refusal_payload

    return shell_refusal_payload(command, cwd=cwd, roots=roots)


def _approval_refusal(command: str, cwd: str, exc: Any) -> dict[str, Any]:
    """Refusal payload for an action whose approval binding no longer matches."""
    return {
        "command": command,
        "cwd": cwd,
        "exit_code": None,
        "output": "",
        "timed_out": False,
        "truncated": False,
        "refused": True,
        "reason": exc.reason,
        "approval": getattr(exc, "token", ""),
        "error": (
            f"refused: {exc.reason} — {exc.detail}. The action no longer matches the "
            f"approval that was granted for it."
        ),
    }


def _isolation_refusal(command: str, cwd: str, exc: Any) -> dict[str, Any]:
    """Refusal payload when the session's execution backend refuses to run at all.

    An unattended path with no isolated backend must not quietly execute locally
    (plan §4.5): the call fails closed, names the reason, and surfaces the backend's own
    ``IsolationUnavailable`` message. Nothing is spawned.
    """
    return {
        "command": command,
        "cwd": cwd,
        "exit_code": None,
        "output": "",
        "timed_out": False,
        "truncated": False,
        "refused": True,
        "reason": "isolation_unavailable",
        "error": (
            f"refused: isolated execution backend unavailable — {exc}. This session's "
            f"execution backend refuses to run the command outside isolation."
        ),
    }


class Executor(ABC):
    @abstractmethod
    def run(self, command: str, timeout: Optional[float] = None) -> dict[str, Any]: ...

    def environment(self) -> dict[str, str]:
        """The exec-relevant environment this executor runs commands in.

        Used by the approval binding (coworker.permissions) so an approval is bound to the
        environment the command would actually see, and so a container backend can expose
        exactly the whitelisted variables. Credential-shaped names must never be returned.
        """
        return {}

    def binding_cwd(self) -> str:
        """The working directory an approval binding should name.

        Host-side view by design: the binding's job is to pin the exact action a human
        reviewed and to notice that the file it would run changed between approval and
        execution, and the host is where that file can be re-hashed. A backend that runs in
        another namespace (the container) maps its own cwd back to the host path it came from.
        """
        return str(getattr(self, "cwd", "") or "")

    def run_background(self, command: str) -> dict[str, Any]:
        return {"error": "background execution is not supported by this executor"}

    def background_output(self, task_id: str) -> dict[str, Any]:
        return {"error": "background execution is not supported by this executor"}

    def background_kill(self, task_id: str) -> dict[str, Any]:
        return {"error": "background execution is not supported by this executor"}

    def background_task(self, task_id: str) -> Any:
        """Existing task handle for read-only registry observation; never start one."""
        return getattr(self, "_bg_tasks", {}).get(task_id)

    def interrupt(self) -> None:  # pragma: no cover - default no-op
        pass

    def close(self) -> None:  # pragma: no cover - default no-op
        pass

    def hard_stop(self, kill_background: bool = False) -> dict[str, Any]:
        """Out-of-band hard stop. Wrapper executors delegate to ``_inner`` when present."""
        inner = getattr(self, "_inner", None)
        if inner is not None and inner is not self:
            hook = getattr(inner, "hard_stop", None)
            if callable(hook):
                return hook(kill_background=kill_background)
        hook = getattr(self, "interrupt_now", None)
        if callable(hook):
            hook()
        self.close()
        return {"killed_foreground": False, "killed_background": 0, "killed_pids": []}


def _is_safe_posix_pgid(pgid: Any) -> bool:
    """True when ``pgid`` is a safe int > 1 (not bool, <= 1, PID 1, or our own PGID/PID)."""
    if isinstance(pgid, bool) or not isinstance(pgid, int) or pgid <= 1:
        return False
    try:
        if pgid == os.getpgrp():
            return False
    except OSError:
        return False
    try:
        if pgid == os.getpid():
            return False
    except OSError:
        return False
    return True


def _posix_group_alive(pgid: int) -> bool:
    """Probe whether any process still exists in POSIX process group ``pgid``."""
    if not _is_safe_posix_pgid(pgid):
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _posix_group_has_live_member(pgid: int) -> bool:
    """True when ``os.killpg(pgid, 0)`` succeeds without error (live process in our group).

    On macOS XNU, a process group whose leader is an unreaped zombie with zero live
    descendants raises ``PermissionError`` (EPERM) on ``killpg(pgid, 0)``, whereas any
    live descendant succeeds. Treating only an error-free probe as live prevents waiting
    out the full grace period for an already-empty zombie group.
    """
    if not _is_safe_posix_pgid(pgid):
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except OSError:
        return False


class _DarwinSiginfo(ctypes.Structure):
    _fields_ = [
        ("si_signo", ctypes.c_int),
        ("si_errno", ctypes.c_int),
        ("si_code", ctypes.c_int),
        ("si_pid", ctypes.c_int),
        ("_pad", ctypes.c_byte * 128),
    ]


_DARWIN_LIBC: Any = None


def _darwin_waitid_no_reap(pgid: int) -> Optional[bool]:
    """macOS ``waitid(P_PID, pgid, &info, WEXITED|WNOHANG|WNOWAIT)`` without reaping."""
    global _DARWIN_LIBC
    if sys.platform != "darwin":
        return None
    try:
        if _DARWIN_LIBC is None:
            _DARWIN_LIBC = ctypes.CDLL(None)
        info = _DarwinSiginfo()
        flags = (
            getattr(os, "WEXITED", 4)
            | getattr(os, "WNOHANG", 1)
            | getattr(os, "WNOWAIT", 0x20)
        )
        # macOS <sys/wait.h>: P_PID == 1
        rc = int(_DARWIN_LIBC.waitid(1, int(pgid), ctypes.byref(info), int(flags)))
        if rc != 0:
            return None
        return info.si_pid != 0
    except OSError:
        return None


def _posix_leader_exited_no_reap(proc: Any, pgid: int) -> Optional[bool]:
    """Inspect whether child process ``pgid`` has exited WITHOUT reaping it.

    Returns:
    * ``False`` — child is still alive (not exited, not reaped);
    * ``True``  — child has exited to zombie state and is STILL unreaped (so the kernel
      pins ``pgid`` and cannot recycle it to an unrelated process);
    * ``None``  — child was already reaped (``returncode is not None`` or ``ECHILD``);
      callers MUST NOT signal ``pgid`` when ``None`` is returned.
    """
    if getattr(proc, "returncode", None) is not None:
        return None
    waitid_fn = getattr(os, "waitid", None)
    if (
        callable(waitid_fn)
        and hasattr(os, "P_PID")
        and hasattr(os, "WEXITED")
        and hasattr(os, "WNOHANG")
        and hasattr(os, "WNOWAIT")
    ):
        try:
            info = waitid_fn(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            return info is not None
        except (ChildProcessError, OSError):
            if isinstance(proc, subprocess.Popen):
                return None
    elif sys.platform == "darwin":
        darwin_state = _darwin_waitid_no_reap(pgid)
        if darwin_state is not None:
            return darwin_state
        if isinstance(proc, subprocess.Popen):
            return None

    # Fallback for non-Popen test stubs only (never for a real Popen that already ECHILD'd).
    if not isinstance(proc, subprocess.Popen):
        try:
            return False if proc.poll() is None else None
        except OSError:
            return None
    return None


def _kill_posix_pgid(proc: Any, *, grace_seconds: float = 0.5) -> bool:
    """Terminate a POSIX session/process group owned by ``proc`` (``start_new_session=True``):
    ``SIGTERM`` -> non-reaping ``waitid(WNOWAIT)`` grace wait -> ``SIGKILL`` while leader is
    still unreaped (preventing PID/PGID reuse) -> bounded ``wait()`` reap.

    Never signals PID <= 1, booleans, or our own process group (``os.getpgrp()``) and handles
    ``ProcessLookupError`` / ``PermissionError`` / ``OSError`` without crashing.
    Returns True if a live process/group was signaled or reaped from alive state.
    """
    pgid = getattr(proc, "pid", None)
    if not _is_safe_posix_pgid(pgid):
        return False
    assert isinstance(pgid, int)

    initial_exited = _posix_leader_exited_no_reap(proc, pgid)
    # Never signal a PGID whose leader was already reaped before this call (the kernel
    # could have recycled the PID). If the leader already exited before hard_stop was
    # called, reap it without signaling.
    if initial_exited is None:
        return False
    if initial_exited is True:
        try:
            proc.wait(timeout=2.0)
        except (subprocess.TimeoutExpired, OSError):
            pass
        return False

    signaled = False
    try:
        os.killpg(pgid, signal.SIGTERM)
        signaled = True
    except ProcessLookupError:
        pass
    except (PermissionError, OSError):
        try:
            if _posix_leader_exited_no_reap(proc, pgid) is False:
                proc.terminate()
                signaled = True
        except (ProcessLookupError, PermissionError, OSError):
            pass

    deadline = time.monotonic() + max(float(grace_seconds), 0.0)
    leader_exited: Optional[bool] = False
    while True:
        leader_exited = _posix_leader_exited_no_reap(proc, pgid)
        if leader_exited is None:
            # Another path reaped the leader; stop signaling immediately.
            break
        if leader_exited is True and not _posix_group_has_live_member(pgid):
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(remaining, 0.02))

    # Send SIGKILL BEFORE reaping proc so the unreaped zombie leader pins pgid against reuse.
    if leader_exited is not None:
        need_kill = (leader_exited is False) or _posix_group_has_live_member(pgid)
        if need_kill:
            try:
                os.killpg(pgid, signal.SIGKILL)
                signaled = True
            except ProcessLookupError:
                pass
            except (PermissionError, OSError):
                try:
                    if _posix_leader_exited_no_reap(proc, pgid) is False:
                        proc.kill()
                        signaled = True
                except (ProcessLookupError, PermissionError, OSError):
                    pass

    try:
        proc.wait(timeout=2.0)
    except (subprocess.TimeoutExpired, OSError):
        pass
    return signaled or True


class _BackgroundTask:
    """One detached background command: its own process (not the persistent shell), a
    reader thread draining output into a buffer, and an incremental-read cursor."""

    _no_reap: bool = False

    def __init__(
        self,
        task_id: str,
        command: str,
        cwd: Optional[str],
        env: dict[str, str],
        *,
        argv: Optional[list[str]] = None,
        spawn_kwargs: Optional[dict[str, Any]] = None,
    ):
        self.id = task_id
        self.command = command
        if argv is None:
            if _IS_WINDOWS:
                argv = ["powershell.exe", "-NoProfile", "-Command", command]
                spawn_kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            else:
                argv = ["/bin/bash", "-c", command]
                spawn_kwargs = {"start_new_session": True}
        spawn_kwargs = dict(spawn_kwargs or {})
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            text=True,
            bufsize=1,
            env=env,
            **spawn_kwargs,
        )
        self._lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._no_reap = False
        self._lines: list[str] = []
        self._cursor = 0
        self._output_complete = False
        self._output_error: Optional[str] = None
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        complete = False
        error = None
        try:
            assert self.proc.stdout is not None
            for line in self.proc.stdout:
                with self._lock:
                    self._lines.append(line)
            complete = True
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            with self._lock:
                self._output_complete = complete
                self._output_error = error

    def read_new(self) -> str:
        with self._lock:
            new = "".join(self._lines[self._cursor :])
            self._cursor = len(self._lines)
        return new

    def peek_since(self, cursor: int) -> tuple[str, int]:
        """**W39②（第 124 件）**：自 `cursor` 之后的新行 —— **只读**，**绝不移动**
        `read_new`／`read_snapshot` 用的那条读游标（模型仍然要用 `shell_task_output` 读它们）。
        回喂那条通路用它，所以"回喂"与"模型读取"**互不吃掉对方的输出**。"""
        with self._lock:
            total = len(self._lines)
            start = max(0, min(int(cursor), total))
            return "".join(self._lines[start:]), total

    def status_only(self) -> dict[str, Any]:
        """阶段 17m: status WITHOUT consuming output.

        `read_snapshot` advances the incremental-read cursor, so calling it from a read-only
        surface (the HUD) would silently eat the output the agent still has to read via
        `shell_task_output`. This probe reads the same process state and touches nothing else.
        """
        with self._lock:
            exit_code = self.proc.returncode if self._no_reap else self.proc.poll()
            if self._output_error is not None:
                status = "error"
            elif exit_code is None:
                status = "running"
            else:
                status = "exited" if self._output_complete else "draining"
        return {"status": status, "exit_code": exit_code}

    def read_snapshot(self) -> dict[str, Any]:
        """Nonblocking process/output state, consuming the cursor in the same snapshot."""
        with self._lock:
            exit_code = self.proc.returncode if self._no_reap else self.proc.poll()
            output = "".join(self._lines[self._cursor :])
            self._cursor = len(self._lines)
            if self._output_error is not None:
                status = "error"
            elif exit_code is None:
                status = "running"
            else:
                status = "exited" if self._output_complete else "draining"
            result = {
                "status": status, "exit_code": exit_code, "output": output,
                "output_complete": self._output_complete,
            }
            if self._output_error is not None:
                result["error"] = self._output_error
            return result

    def _stop_snapshot(self, requested: bool, error: Optional[str] = None) -> dict[str, Any]:
        """Stop facts without consuming output or asserting descendant termination."""
        with self._lock:
            exit_code = self.proc.poll()
            complete = self._output_complete
            error = error or self._output_error
        if error:
            status = "error"
        elif exit_code is None:
            status = "running"
        elif not complete:
            status = "draining"
        else:
            status = "killed" if requested else "exited"
        result = {
            "status": status,
            "scope": "root_process",
            "stop_requested": requested,
            "root_exit_confirmed": exit_code is not None,
            "descendants_stopped": "unknown",
            "exit_code": exit_code,
            "output_complete": complete,
            "note": "Root exit and output EOF do not prove that all descendants stopped.",
        }
        if error:
            result["error"] = error
        return result

    def kill(
        self,
        *,
        timeout: float = 5.0,
        force: bool = False,
        escalate_after: float = 0.5,
    ) -> dict[str, Any]:
        """Request a bounded stop; never signal a root that has already been reaped.

        With ``force=False`` (the default bounded ``shell_task_kill`` contract), only
        ``SIGTERM`` is sent on POSIX so unresponsive processes remain visible as timed out
        without escalation. With ``force=True`` (out-of-band ``hard_stop``), escalates
        ``os.killpg(pgid, SIGKILL)`` after ``escalate_after`` seconds if the root or its
        process group is still alive.
        """
        if not self._stop_lock.acquire(blocking=False):
            return self._stop_snapshot(False, "A stop request is already in progress.")
        requested = False
        clamped_timeout = min(max(timeout, 0.0), 5.0)
        now = time.monotonic()
        deadline = now + clamped_timeout
        if force:
            grace = max(float(escalate_after), 0.0)
            if clamped_timeout < grace:
                grace = clamped_timeout * 0.5
            sigkill_at = now + grace
        else:
            sigkill_at = float("inf")
        escalated = False
        pgid = getattr(self.proc, "pid", None)
        posix_force = bool(force and not _IS_WINDOWS)
        try:
            helper = None
            with self._lock:
                if posix_force:
                    if not _is_safe_posix_pgid(pgid):
                        raise PermissionError(f"refused to signal unsafe pgid {pgid!r}")
                    assert isinstance(pgid, int)
                    initial_exited = _posix_leader_exited_no_reap(self.proc, pgid)
                    alive = initial_exited is False
                    if alive:
                        # Hold leader unreaped across SIGTERM -> SIGKILL so the kernel
                        # pins pgid and cannot recycle it before SIGKILL fires.
                        self._no_reap = True
                        os.killpg(pgid, signal.SIGTERM)
                        requested = True
                else:
                    alive = self.proc.poll() is None
                    if alive:
                        if _IS_WINDOWS:
                            # Keep the root Popen handle; only helper creation is under the
                            # capture lock. Waiting must not block output polling/draining.
                            helper = subprocess.Popen(
                                ["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            )
                        else:
                            # start_new_session made this root the process-group leader.
                            # Our poll/send lock prevents concurrent polling from reaping
                            # it between the live check and signal (an exited child remains
                            # unreaped meanwhile). Never reuse this PGID after a reap, and
                            # never signal our own process group.
                            if not _is_safe_posix_pgid(pgid):
                                raise PermissionError(f"refused to signal unsafe pgid {pgid!r}")
                            os.killpg(pgid, signal.SIGTERM)
                        requested = True
            if not alive:
                return self._stop_snapshot(False)
            if helper is not None:
                try:
                    stdout, stderr = helper.communicate(timeout=max(deadline - time.monotonic(), 0.001))
                except (subprocess.TimeoutExpired, OSError) as exc:
                    error = f"Stop helper failed: {type(exc).__name__}: {exc}"
                    try:
                        helper.kill()  # Only our taskkill helper, never an escalated root signal.
                        helper.communicate(timeout=1.0)
                    except (OSError, subprocess.SubprocessError) as cleanup_error:
                        error += f"; helper cleanup failed: {cleanup_error}"
                    result = self._stop_snapshot(requested, error)
                    if isinstance(exc, subprocess.TimeoutExpired):
                        result["timed_out"] = True
                    return result
                if helper.returncode != 0:
                    return self._stop_snapshot(
                        requested, f"Stop helper exited {helper.returncode}: {(stderr or stdout).strip()}",
                    )
            while True:
                if posix_force and not escalated:
                    assert isinstance(pgid, int)
                    leader_exited = _posix_leader_exited_no_reap(self.proc, pgid)
                    with self._lock:
                        complete = self._output_complete
                        out_err = self._output_error
                    if leader_exited is None:
                        # Leader was already reaped externally; never signal pgid again.
                        with self._lock:
                            self._no_reap = False
                        escalated = True
                        continue
                    if leader_exited is True and (complete or out_err is not None):
                        if _is_safe_posix_pgid(pgid) and _posix_group_has_live_member(pgid):
                            # Root exited to zombie (still unreaped -> pgid pinned), yet a
                            # detached descendant still lingers — kill the group BEFORE reaping.
                            try:
                                os.killpg(pgid, signal.SIGKILL)
                            except (ProcessLookupError, PermissionError, OSError):
                                pass
                        with self._lock:
                            self._no_reap = False
                        escalated = True
                        try:
                            self.proc.wait(timeout=1.0)
                        except (subprocess.TimeoutExpired, OSError):
                            pass
                        return self._stop_snapshot(requested)
                    now = time.monotonic()
                    if now >= sigkill_at:
                        escalated = True
                        if _is_safe_posix_pgid(pgid) and (
                            leader_exited is False or _posix_group_has_live_member(pgid)
                        ):
                            try:
                                os.killpg(pgid, signal.SIGKILL)
                            except (ProcessLookupError, PermissionError, OSError):
                                pass
                        with self._lock:
                            self._no_reap = False
                        # Leave bounded room for the kernel to reap the SIGKILLed group and
                        # for the reader thread to observe stdout EOF.
                        deadline = max(deadline, time.monotonic() + 0.5)
                        continue
                    remaining = deadline - now
                    if remaining <= 0:
                        with self._lock:
                            self._no_reap = False
                        escalated = True
                        result = self._stop_snapshot(requested)
                        result["timed_out"] = True
                        result["error"] = result.get("error") or (
                            "Root exited but output remains open; descendant stop is unconfirmed."
                            if result["root_exit_confirmed"] else "Root exit was not confirmed before the stop timeout."
                        )
                        return result
                    next_wake = min(remaining, 0.01)
                    if sigkill_at > now:
                        next_wake = min(next_wake, sigkill_at - now)
                    time.sleep(max(next_wake, 0.001))
                    continue

                result = self._stop_snapshot(requested)
                if result["root_exit_confirmed"] and (result["output_complete"] or "error" in result):
                    return result
                now = time.monotonic()
                remaining = deadline - now
                if remaining <= 0:
                    result["timed_out"] = True
                    result["error"] = result.get("error") or (
                        "Root exited but output remains open; descendant stop is unconfirmed."
                        if result["root_exit_confirmed"] else "Root exit was not confirmed before the stop timeout."
                    )
                    return result
                time.sleep(max(min(remaining, 0.01), 0.001))
        except (OSError, subprocess.SubprocessError) as exc:
            with self._lock:
                self._no_reap = False
            return self._stop_snapshot(requested, f"Failed to request stop: {type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._no_reap = False
            self._stop_lock.release()


@dataclass(frozen=True)
class _ShellStreamEnd:
    reason: str


class LocalExecutor(Executor):
    # Backends may require a new executor after losing completion evidence.
    _restart_after_foreground_failure = True
    _foreground_cleanup_scope = "host_shell_process"

    def __init__(
        self,
        *,
        cwd: str | Path,
        env: Optional[dict[str, str]] = None,
        shell_path: Optional[str] = None,
        default_timeout: float = _DEFAULT_TIMEOUT,
        max_output_chars: int = 20_000,
        inherit_host_env: bool = True,
    ) -> None:
        self.cwd = str(Path(cwd).expanduser().resolve())
        self.default_timeout = default_timeout
        self.max_output_chars = max_output_chars
        self._marker = f"__COWORKER_DONE_{uuid.uuid4().hex}__"
        self._is_windows = _IS_WINDOWS
        self._bg_tasks: dict[str, _BackgroundTask] = {}
        self._bg_counter = 0
        self._proc_lock = threading.RLock()
        self._fg_group_closed = False
        # Set by interrupt_now() / hard_stop() (user Stop) — run()'s read loop treats it
        # like an early deadline, so the in-flight foreground command dies immediately.
        self._abort = threading.Event()

        # Pick a native shell per-OS. POSIX drives bash line-by-line; Windows drives
        # PowerShell in `-Command -` mode, which is a true stdin REPL (executes
        # incrementally, and cwd/env persist across commands).
        if shell_path is None:
            shell_path = "powershell.exe" if self._is_windows else "/bin/bash"
        self._shell_path = shell_path
        # `inherit_host_env=False` is how the container backend keeps the host environment
        # (and therefore any credential in it) out of the execution process entirely.
        base_env = dict(os.environ) if inherit_host_env else {}
        self._env = {**base_env, **_NONINTERACTIVE_ENV, **(env or {})}
        self._spawn()

    def environment(self) -> dict[str, str]:
        """Exec-relevant, credential-free view of the session environment (never the raw
        host environment, which may carry provider credentials)."""
        from ..permissions import relevant_env

        return relevant_env(self._env)

    def _spawn(self) -> None:
        """Start (or restart) the shell process and its reader. Reused for self-healing:
        if a command times out and the shell is hard-closed, the next `run` respawns here
        in the last known `cwd` (in-shell env/vars are lost, but the session continues).
        """
        if self._is_windows:
            argv = [
                self._shell_path,
                "-NoProfile",
                "-NoLogo",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "-",
            ]
            # New process group so a timeout can deliver Ctrl-Break to the child (and only
            # the child), without signaling our own process.
            spawn_kwargs: dict[str, Any] = {
                "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
            }
        else:
            argv = [self._shell_path]
            spawn_kwargs = {"start_new_session": True}

        lock = getattr(self, "_proc_lock", None) or contextlib.nullcontext()
        with lock:
            self._proc = subprocess.Popen(
                self._spawn_argv(argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=self.cwd,
                text=True,
                bufsize=1,
                env=self._env,
                **spawn_kwargs,
            )
            self._fg_group_closed = False
            self._start_reader()

        if self._is_windows and self._proc.stdin is not None:
            # Silence the REPL prompt so it never pollutes captured command output.
            self._proc.stdin.write("function prompt { '' }\n")
            self._proc.stdin.flush()

    def _spawn_argv(self, argv: list[str]) -> list[str]:
        """Host-owned executor adapter; never populated from tool arguments."""
        return argv

    def _start_reader(self) -> None:
        # Bind one stream and queue to this process generation. A late reader
        # from an exited shell must not report EOF into a replacement queue.
        self._queue: queue.Queue[str | _ShellStreamEnd] = queue.Queue()
        self._foreground_invalid = False
        self._reader = threading.Thread(
            target=self._read_loop, args=(self._proc.stdout, self._queue), daemon=True,
        )
        self._reader.start()

    @staticmethod
    def _read_loop(stream: Optional[TextIO], output_queue: queue.Queue) -> None:
        reason = "stream_eof"
        try:
            if stream is None:
                raise OSError("shell output unavailable")
            for line in stream:
                output_queue.put(line)
        except Exception:
            # Do not expose an exception body or lose already received output.
            reason = "output_read_failed"
        finally:
            output_queue.put(_ShellStreamEnd(reason))

    def run(self, command: str, timeout: Optional[float] = None) -> dict[str, Any]:
        refusal = _hard_floor_refusal(command, cwd=self.cwd)
        if refusal is not None:
            return refusal
        if self._foreground_invalid and not self._restart_after_foreground_failure:
            result = self._result(
                command, None, "", timed_out=False,
                error=(
                    "Foreground completion is unconfirmed; this new command was not started. "
                    "A new executor/session is required before further foreground commands. "
                    "Previously started work may still be running; inspect its state and effects."
                ),
            )
            result["foreground_recovery"] = "new_executor_required"
            return result
        if self._foreground_invalid and self._proc.poll() is None:
            return self._result(
                command, None, "", timed_out=False,
                error="foreground shell closure is unconfirmed; this new command was not started",
            )
        if self._proc.poll() is not None:
            # Shell exited (e.g. hard-closed after a prior command's timeout). Respawn so
            # the session self-heals rather than wedging every future command.
            self._spawn()
        if self._proc.stdin is None:
            return self._result(
                command, None, "", timed_out=False, error="shell not running"
            )

        timeout = timeout or self.default_timeout
        self._abort.clear()
        # Run the command, then emit a marker line with exit code + cwd.
        self._proc.stdin.write(command + "\n")
        self._proc.stdin.write(self._trailer())
        self._proc.stdin.flush()

        deadline = time.monotonic() + timeout
        interrupted = False
        timed_out = False
        aborted = False
        exit_code: Optional[int] = None
        completion_reason: Optional[str] = None
        lines: list[str] = []

        while True:
            if self._abort.is_set():
                # User Stop: reuse the deadline path this tick (interrupt-and-resync on
                # POSIX, decisive shell kill on Windows) instead of waiting out the timeout.
                aborted = True
                deadline = time.monotonic()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if self._is_windows:
                    # PowerShell has no reliable "interrupt one command, keep the REPL"
                    # primitive, so don't try to resync — kill the shell tree decisively.
                    # The next run() respawns in the last cwd (session continues).
                    timed_out = True
                    self.close()
                    break
                if not interrupted:
                    # First deadline: interrupt the running command and keep reading
                    # until ITS marker arrives, so the stream stays in sync for the
                    # next command. SIGINT makes the command exit and the trailer
                    # printf emit the marker.
                    interrupted = True
                    timed_out = True
                    self._interrupt()
                    deadline = time.monotonic() + 3.0  # grace to resync on the marker
                    continue
                # Grace expired and still no marker: the shell is wedged. Hard-kill
                # so future commands don't desync (session state is lost).
                self.close()
                break
            try:
                item = self._queue.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                continue
            if isinstance(item, _ShellStreamEnd):
                if self._abort.is_set():
                    aborted = True
                else:
                    completion_reason = item.reason
                break
            if self._marker in item:
                exit_code = _parse_exit_code(item, self._marker)
                if exit_code is None:
                    completion_reason = "invalid_completion_marker"
                    lines.append(item)
                    break
                cwd = _parse_cwd(item, self._marker)
                if cwd:
                    self.cwd = cwd
                break
            lines.append(item)

        output = "".join(lines)
        truncated = len(output) > self.max_output_chars
        if truncated:
            # Keep the TAIL: builds and test runners put the verdict at the end.
            output = output[-self.max_output_chars :]
        result = self._result(
            command,
            exit_code,
            output,
            timed_out=timed_out,
            truncated=truncated,
            error="interrupted by user" if aborted else None,
        )
        if exit_code is None and not timed_out and not aborted:
            explanations = {
                "stream_eof": "The shell output stream ended before a completion marker was received.",
                "output_read_failed": "Reading shell output failed before a completion marker was received.",
                "invalid_completion_marker": "The shell completion marker did not contain a valid exit code.",
            }
            # Completion is unknown, not evidence that execution never started
            # or that any process/side effect has been stopped or rolled back.
            result.update(
                completion_state="unknown",
                completion_reason=completion_reason,
                error=(
                    explanations[completion_reason]
                    + " Command completion is unconfirmed; it may have run or still be running. "
                    "Inspect process state and any affected files before deciding whether to retry. "
                    "No retry was started automatically."
                ),
            )
        if completion_reason is not None and exit_code is None:
            # Do not reuse a live shell with a dead reader, or a stream whose
            # completion protocol is out of sync. Close only this backend's
            # foreground scope; background tasks keep their existing lifetime.
            self._foreground_invalid = True
            try:
                self._close_foreground()
                closed = self._proc.poll() is not None
            except Exception:
                closed = False
            result["foreground_channel_state"] = "closed" if closed else "close_unconfirmed"
            if not self._restart_after_foreground_failure:
                result["foreground_recovery"] = "new_executor_required"
                result["foreground_cleanup_scope"] = self._foreground_cleanup_scope
                if result.get("completion_state") == "unknown":
                    result["error"] += (
                        " Cleanup concerns only the held host process; other command processes may still be running."
                        " Further foreground commands are blocked until a new executor/session is created."
                    )
            elif result.get("completion_state") == "unknown":
                result["error"] += (
                    " The foreground channel was closed; the next explicit command will use a fresh shell."
                    if closed else
                    " Foreground closure is unconfirmed; new commands are blocked while it remains live."
                )
        return result

    def _close_foreground(self) -> None:
        # Default local cleanup. Backends with separate group/container lifetimes
        # override this hook rather than entering their legacy whole-scope close.
        self.close()
        self._reap_foreground_client()

    def _reap_foreground_client(self) -> None:
        # Keep the exact child handle until reaped. This confirms only the shell
        # client, not that all possible descendants or side effects are gone.
        try:
            self._proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=3)

    def interrupt_now(self) -> None:
        """User Stop: make an in-flight foreground `run()` bail on its next read tick
        (≤0.5s). Thread-safe; a no-op when nothing is running. Background tasks are
        left alone — they're explicitly fire-and-forget."""
        self._abort.set()

    # -- background tasks ---------------------------------------------------------
    def run_background(self, command: str) -> dict[str, Any]:
        refusal = _hard_floor_refusal(command, cwd=self.cwd)
        if refusal is not None:
            return refusal
        self._bg_counter += 1
        task_id = f"bg-{self._bg_counter}"
        try:
            task = _BackgroundTask(task_id, command, self.cwd, self._env)
        except OSError as exc:
            return {"error": f"failed to start background task: {exc}"}
        self._bg_tasks[task_id] = task
        return {
            "task_id": task_id,
            "command": command,
            "status": "running",
            "note": "use shell_task_output to read its output, shell_task_kill to stop it",
        }

    def background_output(self, task_id: str) -> dict[str, Any]:
        task = self._bg_tasks.get(task_id)
        if task is None:
            return {"error": f"unknown task: {task_id}"}
        snapshot = task.read_snapshot()
        output = snapshot["output"]
        truncated = len(output) > self.max_output_chars
        if truncated:
            output = output[-self.max_output_chars :]
        return {
            "task_id": task_id,
            **snapshot,
            "output": output,
            "truncated": truncated,
        }

    def background_kill(self, task_id: str, *, force: bool = False) -> dict[str, Any]:
        task = self._bg_tasks.get(task_id)
        if task is None:
            return {"error": f"unknown task: {task_id}"}
        return {"task_id": task_id, **task.kill(force=force)}

    def _trailer(self) -> str:
        """Command appended after each user command. Emits one line `<marker> <exit> <cwd>`
        parsed by `_parse_exit_code` / `_parse_cwd`. Reads the exit status of the *preceding*
        command, so it must run as its own statement right after it."""
        if self._is_windows:
            # PowerShell: `$?` is the success bool; `$LASTEXITCODE` is the exit code of the
            # last native program. Success → 0; else the program's code, falling back to 1.
            return (
                f'"`n{self._marker} '
                f"$(if ($?) {{0}} else {{ if ($LASTEXITCODE) {{$LASTEXITCODE}} else {{1}} }}) "
                f'$($PWD.Path)"\n'
            )
        return f'printf "\\n%s %s %s\\n" "{self._marker}" "$?" "$PWD"\n'

    def _interrupt(self) -> None:
        # Interrupt the running command, not the shell itself, so the session survives; the
        # queued trailer then emits the marker and the stream resyncs.
        if self._is_windows:
            # Ctrl-Break to the child's process group (best-effort). If the marker never
            # resyncs, run()'s grace timeout hard-closes the shell.
            try:
                self._proc.send_signal(signal.CTRL_BREAK_EVENT)
            except (OSError, ValueError):
                pass
            return
        try:
            found = subprocess.run(
                ["pgrep", "-P", str(self._proc.pid)],
                capture_output=True,
                text=True,
            )
            for pid in found.stdout.split():
                try:
                    os.kill(int(pid), signal.SIGINT)
                except (ProcessLookupError, ValueError, OSError):
                    pass
        except (FileNotFoundError, OSError):
            pass

    def interrupt(self) -> None:
        self._interrupt()

    def _kill_foreground(self, *, grace_seconds: float = 0.5) -> tuple[bool, Optional[int]]:
        """Terminate the foreground shell process group under ``_proc_lock`` (idempotent)."""
        lock = getattr(self, "_proc_lock", None) or contextlib.nullcontext()
        with lock:
            proc = getattr(self, "_proc", None)
            if proc is None or getattr(self, "_fg_group_closed", False):
                return False, None
            pid = getattr(proc, "pid", None)
            is_windows = getattr(self, "_is_windows", _IS_WINDOWS)
            if is_windows:
                # Kill the whole tree — a timed-out command may have spawned children that
                # `terminate()` (the shell only) would orphan. Then reap so `poll()` reliably
                # reports the exit, which the next run()'s respawn check depends on.
                was_alive = proc.poll() is None
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
                try:
                    proc.wait(timeout=5)
                except (subprocess.TimeoutExpired, OSError):
                    pass
                self._fg_group_closed = True
                return was_alive, (pid if was_alive and isinstance(pid, int) else None)
            killed = _kill_posix_pgid(proc, grace_seconds=grace_seconds)
            self._fg_group_closed = True
            return killed, (pid if killed and isinstance(pid, int) else None)

    def close(self) -> None:
        self._kill_foreground(grace_seconds=0.5)

    def hard_stop(self, kill_background: bool = False) -> dict[str, Any]:
        """Out-of-band hard stop: abort any in-flight foreground command, terminate and
        SIGKILL-escalate the entire foreground POSIX process group (reaping the shell),
        and when ``kill_background=True`` force-kill every background task owned by this
        executor as well.
        """
        abort = getattr(self, "_abort", None)
        if abort is not None:
            abort.set()
        killed_pids: list[int] = []
        killed_foreground, fg_pid = self._kill_foreground(grace_seconds=0.5)
        if killed_foreground and isinstance(fg_pid, int) and fg_pid > 0:
            killed_pids.append(fg_pid)
        killed_background = 0
        if kill_background:
            tasks = list((getattr(self, "_bg_tasks", None) or {}).values())
            for task in tasks:
                pid = getattr(getattr(task, "proc", None), "pid", None)
                res = task.kill(timeout=2.0, force=True, escalate_after=0.5)
                if res.get("stop_requested"):
                    killed_background += 1
                    if isinstance(pid, int) and pid > 0 and pid not in killed_pids:
                        killed_pids.append(pid)
        return {
            "killed_foreground": killed_foreground,
            "killed_background": killed_background,
            "killed_pids": killed_pids,
        }

    def _result(
        self, command, exit_code, output, *, timed_out, truncated=False, error=None
    ):
        result = {
            "command": command,
            "cwd": self.cwd,
            "exit_code": exit_code,
            "output": output,
            "timed_out": timed_out,
            "truncated": truncated,
        }
        if error:
            result["error"] = error
        return result


def _parse_exit_code(line: str, marker: str) -> Optional[int]:
    parts = line.strip().split()
    try:
        return int(parts[parts.index(marker) + 1])
    except (ValueError, IndexError):
        return None


def _parse_cwd(line: str, marker: str) -> Optional[str]:
    parts = line.strip().split()
    try:
        return " ".join(parts[parts.index(marker) + 2 :]) or None
    except (ValueError, IndexError):
        return None


_RUN_SHELL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "run_shell",
        "description": (
            "Run a shell command in the persistent session (cwd and env persist across "
            "calls). Output longer than the limit keeps the END (where test/build verdicts "
            "are). Set run_in_background for long-running processes like dev servers, then "
            "poll with shell_task_output."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The command to run.",
                },
                "description": {
                    "type": "string",
                    "description": (
                        "Short human-readable summary of what the command does (e.g. "
                        "'Install dependencies'), shown in approval prompts and logs."
                    ),
                },
                "timeout_seconds": {
                    "type": "integer",
                    "description": (
                        f"Max seconds to wait (default {int(_DEFAULT_TIMEOUT)}, "
                        f"max {int(_MAX_TIMEOUT)}). Ignored for background tasks."
                    ),
                },
                "run_in_background": {
                    "type": "boolean",
                    "description": (
                        "Run detached and return a task_id immediately instead of waiting. "
                        "Use for servers, watchers, and very long builds."
                    ),
                },
            },
            "required": ["command"],
        },
    },
}

_TASK_OUTPUT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "shell_task_output",
        "description": (
            "Read NEW output (since the last read) from a background task started with "
            "run_shell run_in_background=true, plus its status and exit code. "
            "Keep polling running or draining (process exited, output still arriving). "
            "exited means process exit AND successful output EOF. error means output capture "
            "failed; inspect error and exit_code, as the process may still be running. "
            "output_complete means successful EOF, not untruncated output; truncated keeps the tail."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "The task_id returned by run_shell.",
                }
            },
            "required": ["task_id"],
        },
    },
}

_TASK_KILL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "shell_task_kill",
        "description": (
            "Request a bounded stop of a background task started with run_shell run_in_background=true. "
            "stop_requested records this request; root_exit_confirmed concerns only the root process. "
            "killed has root_process scope, not proof that descendants stopped (always unknown). "
            "An already exited root is not signaled; draining means its output remains open. "
            "Inspect error/timed_out and keep reading shell_task_output; stopping does not consume output."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "The task_id returned by run_shell.",
                }
            },
            "required": ["task_id"],
        },
    },
}


def _recoverable_delete(
    command: str, cwd: str, recovery: Any
) -> Optional[dict]:
    """Run a *simple* ``rm`` as a trash move instead of an erase. ``None`` = not covered.

    阶段 11 (benchmark L2 删除保护): "delete becomes recoverable". Only the shapes
    :func:`coworker.recovery.simple_rm_targets` recognises are rewritten — one ``rm``, literal
    path targets, no chaining/substitution/wildcards, every target inside the command's own
    working directory. Anything else is left to the batch-delete threshold and normal approval
    path and is **not** recoverable; :data:`coworker.recovery.SHELL_TRASH_COVERAGE` says so
    explicitly rather than implying every delete can be undone.
    """
    if recovery is None or not getattr(recovery, "enabled", False):
        return None
    from ..recovery import simple_rm_targets

    raw_targets = simple_rm_targets(command)
    if raw_targets is None:
        return None
    base = Path(cwd).expanduser() if cwd else Path.cwd()
    try:
        root = base.resolve()
    except OSError:
        return None
    resolved: list[Path] = []
    for raw in raw_targets:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            target = candidate.resolve()
        except OSError:
            return None
        try:
            target.relative_to(root)
        except ValueError:
            # Outside this command's own working directory (e.g. `rm /tmp/probe`): the trash
            # move is a host-side operation we cannot guarantee matches the executor's view, so
            # fall through to the normal, non-recoverable path.
            return None
        resolved.append(target)
    moved = []
    for target in resolved:
        if not target.exists() and not target.is_symlink():
            continue  # `rm -f` on a missing path is a no-op
        try:
            moved.append(recovery.trash(target, reason="run_shell rm (recoverable)"))
        except Exception as exc:  # noqa: BLE001 — refuse loudly rather than erase silently
            return {
                "command": command,
                "cwd": cwd,
                "exit_code": 1,
                "output": "",
                "timed_out": False,
                "truncated": False,
                "recoverable": False,
                "error": (
                    f"recoverable delete failed ({type(exc).__name__}); the command was NOT run "
                    f"and nothing was erased"
                ),
            }
    if moved:
        lines = [
            f"moved {len(moved)} path(s) to the recovery trash (recoverable — not erased):",
            *[f"  {entry.src} -> trash:{entry.id} ({entry.bytes} bytes)" for entry in moved],
            "restore or empty the trash from the recovery surface when you are sure.",
        ]
    else:
        lines = ["nothing to delete: none of the named paths existed (no-op)."]
    return {
        "command": command,
        "cwd": cwd,
        "exit_code": 0,
        "output": "\n".join(lines),
        "timed_out": False,
        "truncated": False,
        "recoverable": True,
        "trash_ids": [entry.id for entry in moved],
    }


def _shell_refusal(payload: dict) -> dict:
    """Keep direct-call diagnostics; registered shell execution must report failure."""
    from .registry import ToolExecutionError, current_tool_execution

    if current_tool_execution.get() is not None:
        raise ToolExecutionError(payload, status="error")
    return payload


def shell_tools(
    executor: Executor,
    approvals: Optional[Any] = None,
    recovery: Optional[Any] = None,
    roots: Optional[list] = None,
    session_id: Optional[str] = None,
) -> list:
    """Return the shell tools (`run_shell` + background-task helpers) bound to a
    persistent executor.

    `approvals` is an optional `coworker.permissions.ActionApprovalStore`. When given, every
    exec must be covered by an approval bound to the exact action (command, argv, cwd,
    exec-relevant env, executable real path + content hash) and the binding is re-verified
    here immediately before the command reaches the executor — so an action edited after
    approval, or an executable swapped at the same path, is refused. TurnEngine supplies
    its server-owned per-call binding; direct callers may use one unambiguous outstanding
    approval. Omitted keeps the standalone executor's behaviour: no binding requirement.

    `roots` is the session's writable-root list, used only by the 阶段 17i protected-path
    re-check (the engine already refuses those commands; this is the second line, so
    ``run_shell`` is not safe to bypass the engine with).

    `session_id` is carried **only** into the 阶段 17m background-task registry, so the right
    rail's HUD can say which conversation a running command belongs to. It changes nothing about
    how a command is authorised or run.
    """

    def run_shell(
        command: str,
        description: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        run_in_background: bool = False,
    ) -> dict:
        # `description` is not used here on purpose: it rides along in the call arguments
        # so approval prompts and the audit log can show intent, not just the raw command.
        binding_cwd = getattr(executor, "binding_cwd", None)
        cwd = str(binding_cwd() if callable(binding_cwd) else getattr(executor, "cwd", "") or "")
        refusal = _hard_floor_refusal(command, cwd=cwd)
        if refusal is not None:
            return _shell_refusal(refusal)
        # 阶段 17i: a command that names a write into `.git` / `.agents` / `.codex` is refused
        # *here* as well, so bypassing the engine does not make the surface writable. Terminal,
        # like the hard floor above — there is no approval that unlocks it.
        refusal = _protected_path_refusal(command, cwd=cwd, roots=roots)
        if refusal is not None:
            return _shell_refusal(refusal)
        try:
            if approvals is not None:
                from ..permissions import ActionBindingError, current_action_approval

                context = current_action_approval.get()
                binding = None
                if context is not None:
                    if context[0] is not approvals:
                        raise ActionBindingError("foreign_approval", "the call belongs to a different approval store")
                    binding = context[1]
                    if binding is None:
                        raise ActionBindingError("no_approval", "no approval was granted for this call instance")
                approvals.verify(
                    "run_shell", {"command": command}, cwd=cwd,
                    env=executor.environment(), binding=binding,
                )
            # A recovery trash move is a write, so verify BEFORE it touches any source.
            # This changes only how an authorized delete is performed.
            if not run_in_background:
                recoverable = _recoverable_delete(command, cwd, recovery)
                if recoverable is not None:
                    if recoverable.get("exit_code") != 0 or recoverable.get("error"):
                        return _shell_refusal(recoverable)
                    return recoverable
            if run_in_background:
                started = executor.run_background(command)
                if started.get("error") or started.get("refused"):
                    return _shell_refusal(started)
                _note_background_started(
                    executor, started, command=command, cwd=cwd, session_id=session_id
                )
                return started
            timeout = None
            if isinstance(timeout_seconds, (int, float)) and timeout_seconds > 0:
                timeout = min(float(timeout_seconds), _MAX_TIMEOUT)
            result = executor.run(command, timeout=timeout)
            # 阶段 11 补齐（G2 ②）: a delete that could **not** be made recoverable is the one a
            # person most needs told about — the covered shape announces itself ("recoverable —
            # not erased"), so silence here reads as "this was undoable too". The note is
            # host-computed from the command text and the store's readiness, adds a fact to a
            # result the command has already produced, and changes nothing about whether it ran
            # (the permission engine's batch-delete gate is untouched).
            if not result.get("refused"):
                from ..recovery_delete_signal import delete_recovery_note

                note = delete_recovery_note(command, cwd=cwd, recovery=recovery)
                if note is not None and not note["recoverable"]:
                    result["delete_recovery"] = note
                    result["recoverable"] = False
                    text = str(result.get("output") or "")
                    separator = "" if not text or text.endswith("\n") else "\n"
                    result["output"] = f"{text}{separator}{note['text']}"
            # The executor returns execution evidence even when the command failed.
            # Translate only this foreground shell contract into the engine's explicit
            # runtime status; do not interpret arbitrary tools' business JSON. An EOF
            # without an exit marker (None) is not confirmed success either.
            if result.get("exit_code") != 0 or result.get("timed_out") or result.get("error"):
                from .registry import ToolExecutionError

                status = "interrupted" if result.get("error") == "interrupted by user" else "error"
                raise ToolExecutionError(result, status=status)
            return result
        except Exception as exc:  # noqa: BLE001 — the refusal must carry the backend's reason
            from ..permissions import ActionBindingError
            from .executor_policy import IsolationUnavailable

            if isinstance(exc, ActionBindingError):
                return _shell_refusal(_approval_refusal(command, cwd, exc))
            if isinstance(exc, IsolationUnavailable):
                return _shell_refusal(_isolation_refusal(command, cwd, exc))
            raise

    def shell_task_output(task_id: str) -> dict:
        return executor.background_output(task_id)

    def shell_task_kill(task_id: str) -> dict:
        return executor.background_kill(task_id)

    wrapped_run = ai.tool(
        run_shell,
        metadata=ai.ToolMetadata(
            category="shell",
            risk_level="high",
            capabilities=["run_command"],
            requires_approval=True,
        ),
    )
    wrapped_run.__coworker_schema__ = _RUN_SHELL_SCHEMA
    wrapped_run.__coworker_shell_receipt_producer__ = _SHELL_RECEIPT_PRODUCER
    wrapped_output = ai.tool(
        shell_task_output,
        metadata=ai.ToolMetadata(
            category="shell",
            risk_level="low",
            capabilities=["run_command"],
            requires_approval=False,
        ),
    )
    wrapped_output.__coworker_schema__ = _TASK_OUTPUT_SCHEMA
    wrapped_kill = ai.tool(
        shell_task_kill,
        metadata=ai.ToolMetadata(
            category="shell",
            risk_level="low",
            capabilities=["run_command"],
            requires_approval=False,
        ),
    )
    wrapped_kill.__coworker_schema__ = _TASK_KILL_SCHEMA
    return [wrapped_run, wrapped_output, wrapped_kill]
