"""Stopping an owned root is not proof that every descendant has stopped."""

import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from coworker.tools import shell
from coworker.tools.shell import LocalExecutor, _BackgroundTask


def executor_for(task):
    executor = object.__new__(LocalExecutor)
    executor._bg_tasks = {task.id: task}
    executor.max_output_chars = 20000
    return executor


def fake_task(*, code=None, complete=False, output="tail"):
    task = object.__new__(_BackgroundTask)
    task.id = "controlled"
    task._lock = threading.Lock()
    task._stop_lock = threading.Lock()
    task._lines = [output]
    task._cursor = 0
    task._output_complete = complete
    task._output_error = None
    task.proc = SimpleNamespace(pid=123456, returncode=code)

    def poll():
        assert task._lock.locked(), "root polling must share the signal/capture lock"
        return task.proc.returncode

    task.proc.poll = poll
    return task


def python_command(code, *args):
    return "exec " + " ".join(map(shlex.quote, [sys.executable, "-c", code, *args]))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell control")
def test_natural_exit_is_not_killed_and_never_signals(tmp_path, monkeypatch):
    task = _BackgroundTask("natural", "printf tail; exit 7", str(tmp_path), {"PATH": "/usr/bin:/bin"})
    signals = []
    monkeypatch.setattr(shell.os, "killpg", lambda *args: signals.append(args))
    try:
        assert task.proc.wait(timeout=3) == 7
        task._reader.join(timeout=3)
        result = executor_for(task).background_kill(task.id)
        assert result["status"] == "exited"
        assert result["exit_code"] == 7
        assert result["stop_requested"] is False
        assert result["root_exit_confirmed"] is True
        assert result["descendants_stopped"] == "unknown"
        assert signals == []
        assert executor_for(task).background_output(task.id)["output"] == "tail"
    finally:
        task._reader.join(timeout=3)
        task.proc.stdout.close()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork/FIFO control")
def test_reaped_parent_with_live_descendant_never_claims_killed(tmp_path, monkeypatch):
    fifo = tmp_path / "child-release"
    os.mkfifo(fifo)
    gate = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    code = (
        "import os,sys; child=os.fork(); os._exit(0) if child else None; "
        "fd=os.open(sys.argv[1],os.O_RDONLY); os.read(fd,1); "
        "os.write(1,b'child-still-alive'); os._exit(0)"
    )
    task = _BackgroundTask("descendant", python_command(code, str(fifo)), str(tmp_path), {"PATH": "/usr/bin:/bin"})
    executor = executor_for(task)
    signals = []
    monkeypatch.setattr(shell.os, "killpg", lambda *args: signals.append(args))
    try:
        assert task.proc.wait(timeout=3) == 0
        result = executor.background_kill(task.id)
        assert result["status"] == "draining"
        assert result["stop_requested"] is False
        assert result["root_exit_confirmed"] is True
        assert result["descendants_stopped"] == "unknown"
        assert result["output_complete"] is False
        assert signals == []
    finally:
        os.write(gate, b"x")
        task._reader.join(timeout=3)
        os.close(gate)
    assert not task._reader.is_alive()
    assert executor.background_output(task.id)["output"] == "child-still-alive"
    task.proc.stdout.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal control")
def test_live_root_really_stops_without_claiming_all_descendants(tmp_path):
    task = _BackgroundTask("live", python_command("import os,time; os.write(1,b'ready\\n'); time.sleep(30)"), str(tmp_path), {"PATH": "/usr/bin:/bin"})
    executor = executor_for(task)
    try:
        # The command is guaranteed alive by its sleep; stop need not consume its output.
        result = executor.background_kill(task.id)
        assert result["status"] == "killed"
        assert result["scope"] == "root_process"
        assert result["stop_requested"] is True
        assert result["root_exit_confirmed"] is True
        assert result["descendants_stopped"] == "unknown"
        assert result["exit_code"] == -signal.SIGTERM
        assert task.proc.poll() is not None
        again = executor.background_kill(task.id)
        assert again["status"] == "exited" and again["stop_requested"] is False
    finally:
        if task.proc.poll() is None:
            task.proc.terminate()
        task.proc.wait(timeout=3)
        task._reader.join(timeout=3)
        task.proc.stdout.close()


@pytest.mark.parametrize("failure", [PermissionError("denied"), ProcessLookupError("gone"), OSError("unavailable")])
def test_signal_failures_are_visible_and_do_not_consume_output(monkeypatch, failure):
    task = fake_task()
    monkeypatch.setattr(shell, "_IS_WINDOWS", False)

    def fail(*args):
        assert task._lock.locked()
        raise failure

    monkeypatch.setattr(shell.os, "killpg", fail)
    result = task.kill(timeout=0.01)
    assert result["status"] == "error"
    assert str(failure) in result["error"]
    assert result["stop_requested"] is False
    assert result["root_exit_confirmed"] is False
    assert executor_for(task).background_output(task.id)["output"] == "tail"


def test_unresponsive_root_timeout_is_visible_without_escalation(monkeypatch):
    task = fake_task()
    signals = []
    monkeypatch.setattr(shell, "_IS_WINDOWS", False)
    monkeypatch.setattr(shell.os, "killpg", lambda *args: signals.append(args))
    result = task.kill(timeout=0.01)
    assert result["status"] == "running"
    assert result["timed_out"] is True and result["error"]
    assert result["stop_requested"] is True and result["root_exit_confirmed"] is False
    assert signals == [(task.proc.pid, signal.SIGTERM)]


def test_root_exit_with_open_output_is_incomplete_not_killed(monkeypatch):
    task = fake_task()
    monkeypatch.setattr(shell, "_IS_WINDOWS", False)

    def signal_root(*args):
        assert task._lock.locked()
        task.proc.returncode = -signal.SIGTERM

    monkeypatch.setattr(shell.os, "killpg", signal_root)
    result = task.kill(timeout=0.01)
    assert result["status"] == "draining"
    assert result["timed_out"] is True and result["error"]
    assert result["root_exit_confirmed"] is True
    assert result["descendants_stopped"] == "unknown"


def test_stop_wait_does_not_block_output_or_duplicate_signals(monkeypatch):
    task = fake_task()
    executor = executor_for(task)
    sent = threading.Event()
    results = []
    monkeypatch.setattr(shell, "_IS_WINDOWS", False)
    monkeypatch.setattr(shell.os, "killpg", lambda *args: sent.set())
    worker = threading.Thread(target=lambda: results.append(task.kill(timeout=1)))
    worker.start()
    try:
        assert sent.wait(1)
        assert executor.background_output(task.id)["output"] == "tail"
        duplicate = task.kill(timeout=0.01)
        assert duplicate["stop_requested"] is False
        assert "progress" in duplicate["error"]
        with task._lock:
            task._lines.append("final")
            task.proc.returncode = -signal.SIGTERM
            task._output_complete = True
    finally:
        worker.join(timeout=2)
    assert not worker.is_alive()
    assert results[0]["status"] == "killed"
    assert executor.background_output(task.id)["output"] == "final"
    assert executor.background_output(task.id)["output"] == ""


def test_windows_helper_failure_is_visible_and_wait_is_outside_capture_lock(monkeypatch):
    task = fake_task()
    monkeypatch.setattr(shell, "_IS_WINDOWS", True)

    class Helper:
        returncode = 5

        def communicate(self, *, timeout):
            assert timeout > 0
            assert not task._lock.locked()
            return "", "access denied"

    def launch(*args, **kwargs):
        assert task._lock.locked()
        return Helper()

    monkeypatch.setattr(shell.subprocess, "Popen", launch)
    result = task.kill(timeout=0.1)
    assert result["status"] == "error"
    assert "access denied" in result["error"]
    assert result["root_exit_confirmed"] is False
    assert result["descendants_stopped"] == "unknown"


def test_windows_helper_timeout_is_bounded_and_reported(monkeypatch):
    task = fake_task()
    monkeypatch.setattr(shell, "_IS_WINDOWS", True)
    events = []

    class Helper:
        returncode = None

        def communicate(self, *, timeout):
            assert not task._lock.locked()
            events.append("communicate")
            if self.returncode is None:
                raise subprocess.TimeoutExpired("taskkill", timeout)
            return "", ""

        def kill(self):
            events.append("kill-helper")
            self.returncode = -9

    monkeypatch.setattr(shell.subprocess, "Popen", lambda *args, **kwargs: Helper())
    result = task.kill(timeout=0.01)
    assert result["status"] == "error" and result["timed_out"] is True
    assert result["error"]
    assert events == ["communicate", "kill-helper", "communicate"]
    assert result["descendants_stopped"] == "unknown"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX TERM/FIFO control")
def test_real_term_ignoring_root_remains_alive_after_visible_timeout(tmp_path):
    fifo = tmp_path / "root-release"
    os.mkfifo(fifo)
    gate = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    task = _BackgroundTask("ignores-term", python_command(
        "import os,signal,sys; signal.signal(signal.SIGTERM,signal.SIG_IGN); "
        "os.write(1,b'ready\\n'); fd=os.open(sys.argv[1],os.O_RDONLY); os.read(fd,1)",
        str(fifo),
    ), str(tmp_path), {"PATH": "/usr/bin:/bin"})
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with task._lock:
                if task._lines:
                    break
            time.sleep(0.01)
        else:
            pytest.fail("owned root did not install its TERM handler")
        start = time.monotonic()
        result = task.kill(timeout=0.03)
        assert time.monotonic() - start < 1
        assert result["status"] == "running" and result["timed_out"] is True
        assert result["error"] and result["root_exit_confirmed"] is False
        assert task.proc.poll() is None
        assert executor_for(task).background_output(task.id)["output"] == "ready\n"
    finally:
        os.write(gate, b"x")
        task.proc.wait(timeout=3)
        task._reader.join(timeout=3)
        os.close(gate)
        task.proc.stdout.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX foreground/background control")
def test_foreground_interrupt_and_close_still_leave_background_running(tmp_path):
    executor = LocalExecutor(cwd=tmp_path)
    started = executor.run_background(python_command("import time; time.sleep(30)"))
    task = executor._bg_tasks[started["task_id"]]
    try:
        executor.interrupt_now()
        executor.close()
        assert task.proc.poll() is None
        assert executor.background_output(task.id)["status"] == "running"
        result = executor.background_kill(task.id)
        assert result["root_exit_confirmed"] is True
    finally:
        if task.proc.poll() is None:
            task.proc.terminate()
        task.proc.wait(timeout=3)
        task._reader.join(timeout=3)
        task.proc.stdout.close()
        executor.close()
        executor._proc.wait(timeout=3)
        executor._reader.join(timeout=3)
        executor._proc.stdout.close()
        executor._proc.stdin.close()
