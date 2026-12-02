"""Bounded zero-model controls: real side effects can precede missing completion.

The EOF/marker/read-failure cases launch only an owned local shell, write once
under tmp_path, and exercise the production foreground tool failure envelope.
The reader failure is deliberately injected at a real received output line;
it is not evidence about the cause of a historical runtime failure.
"""
import sys
import threading

import pytest

from coworker.tools import ToolRegistry
from coworker.tools.registry import ToolExecutionError
from coworker.tools.shell import LocalExecutor, shell_tools


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell fixture")
@pytest.mark.parametrize("shell_exit", [0, 7])
def test_side_effect_before_eof_is_unknown_even_if_shell_exit_is_known(tmp_path, shell_exit):
    executor = LocalExecutor(cwd=tmp_path, default_timeout=3)
    registry = ToolRegistry()
    registry.register_all(shell_tools(executor))
    command = f'printf "once\\n" >> effect.txt; printf "witness\\n"; exit {shell_exit}'
    try:
        with pytest.raises(ToolExecutionError) as caught:
            registry.execute("run_shell", {"command": command})
        payload = caught.value.payload
        assert caught.value.status == "error"
        assert payload["exit_code"] is None and payload["timed_out"] is False
        assert payload["completion_state"] == "unknown"
        assert payload["completion_reason"] == "stream_eof"
        assert "witness" in payload["output"]
        assert "may have run or still be running" in payload["error"]
        assert "before deciding whether to retry" in payload["error"]
        assert executor._proc.wait(timeout=3) == shell_exit
        assert (tmp_path / "effect.txt").read_text().splitlines() == ["once"]
    finally:
        executor.close()
        executor._proc.wait(timeout=3)
        executor._reader.join(timeout=3)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell fixture")
@pytest.mark.parametrize("failure", ["invalid_completion_marker", "output_read_failed", "close-failed"])
def test_failed_completion_keeps_output_and_next_explicit_command_works(tmp_path, monkeypatch, failure):
    import coworker.tools.shell as shell

    class BrokenTrailer(LocalExecutor):
        broken = True

        def _trailer(self):
            if self.broken:
                self.broken = False
                return f'printf "{self._marker} invalid /\\n"\n'
            return super()._trailer()

    class FailingStream:
        def __init__(self, stream): self.stream = stream

        def __iter__(self):
            for line in self.stream:
                yield line
                if "witness" in line:
                    raise OSError("synthetic exception body must not leak")

        def __getattr__(self, name): return getattr(self.stream, name)

    class FailedClose(BrokenTrailer):
        def _close_foreground(self):
            raise OSError("synthetic cleanup body must not leak")

    original_popen = shell.subprocess.Popen
    spawned = []

    def spawn(*args, **kwargs):
        proc = original_popen(*args, **kwargs)
        if failure == "output_read_failed" and not spawned:
            proc.stdout = FailingStream(proc.stdout)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(shell.subprocess, "Popen", spawn)
    kind = {"invalid_completion_marker": BrokenTrailer,
            "output_read_failed": LocalExecutor, "close-failed": FailedClose}[failure]
    executor = kind(cwd=tmp_path, default_timeout=3)
    registry = ToolRegistry()
    registry.register_all(shell_tools(executor))
    try:
        with pytest.raises(ToolExecutionError) as caught:
            registry.execute("run_shell", {
                "command": 'printf "once\\n" >> effect.txt; printf "witness\\n"',
            })
        payload = caught.value.payload
        assert caught.value.status == "error"
        assert payload["exit_code"] is None and payload["timed_out"] is False
        assert payload["completion_state"] == "unknown"
        expected_reason = "invalid_completion_marker" if failure == "close-failed" else failure
        assert payload["completion_reason"] == expected_reason
        assert "witness" in payload["output"]
        assert "synthetic exception body" not in str(payload)
        assert "synthetic cleanup body" not in str(payload)
        if expected_reason == "invalid_completion_marker":
            assert "invalid /" in payload["output"]
        if failure == "close-failed":
            assert payload["foreground_channel_state"] == "close_unconfirmed"
            assert spawned[0].poll() is None
            with pytest.raises(ToolExecutionError) as refused:
                registry.execute("run_shell", {"command": 'printf "new\\n" >> next-effect.txt'})
            assert "this new command was not started" in refused.value.payload["error"]
            assert not (tmp_path / "next-effect.txt").exists()
            assert (tmp_path / "effect.txt").read_text().splitlines() == ["once"]
            assert len(spawned) == 1
            return
        assert payload["foreground_channel_state"] == "closed"
        assert spawned[0].poll() is not None
        assert (tmp_path / "effect.txt").read_text().splitlines() == ["once"]
        # A genuinely new authorized call must work; no copy of the old
        # command is supplied to the engine or silently replayed by recovery.
        next_result = registry.execute("run_shell", {
            "command": 'printf "new\\n" >> next-effect.txt; printf "recovered\\n"',
        })
        assert next_result["exit_code"] == 0 and "recovered" in next_result["output"]
        assert "completion_state" not in next_result
        assert len(spawned) == 2
        assert (tmp_path / "effect.txt").read_text().splitlines() == ["once"]
        assert (tmp_path / "next-effect.txt").read_text().splitlines() == ["new"]
    finally:
        executor.close()
        executor._proc.wait(timeout=3)
        executor._reader.join(timeout=3)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell fixture")
def test_real_old_shell_eof_cannot_complete_the_next_command(tmp_path, monkeypatch):
    """Real producers/readers, deterministic event ordering, no timing sleeps.

    First shell returns a valid marker, then exits. Hold its actual EOF until
    the next shell has produced output. The old EOF must stay on the old queue.
    This exact scheduling fails the old dynamic self._queue reader.
    """
    import coworker.tools.shell as shell

    old_eof, release_old = threading.Event(), threading.Event()
    new_output, release_new = threading.Event(), threading.Event()
    control_errors, spawned = [], []

    class ControlledStream:
        def __init__(self, stream, first):
            self.stream, self.first = stream, first

        def __iter__(self):
            first_line = True
            for line in self.stream:
                if not self.first and first_line:
                    new_output.set()
                    if not release_new.wait(8): control_errors.append("new reader gate timeout")
                    first_line = False
                yield line
            if self.first:
                old_eof.set()
                if not release_old.wait(8): control_errors.append("old reader gate timeout")

        def __getattr__(self, name): return getattr(self.stream, name)

    original_popen = shell.subprocess.Popen

    def spawn(*args, **kwargs):
        proc = original_popen(*args, **kwargs)
        proc.stdout = ControlledStream(proc.stdout, first=not spawned)
        spawned.append(proc)
        return proc

    class ExitAfterFirstMarker(LocalExecutor):
        first = True

        def _trailer(self):
            trailer = super()._trailer()
            if self.first:
                self.first = False
                return trailer + "exit\n"
            return trailer

    monkeypatch.setattr(shell.subprocess, "Popen", spawn)
    executor = ExitAfterFirstMarker(cwd=tmp_path, default_timeout=10)
    results, errors, next_thread = [], [], None
    old_reader = executor._reader
    try:
        first = executor.run('printf "old\\n" >> first-effect.txt; printf "first output\\n"')
        assert first["exit_code"] == 0
        assert old_eof.wait(3), "must observe real EOF before releasing it"
        assert spawned[0].wait(timeout=3) == 0

        def next_command():
            try:
                results.append(executor.run('printf "new\\n" >> next-effect.txt; printf "new output\\n"'))
            except BaseException as error:
                errors.append(type(error).__name__)

        next_thread = threading.Thread(target=next_command, daemon=True)
        next_thread.start()
        assert new_output.wait(3), "second shell must produce real output"
        release_old.set()
        old_reader.join(timeout=3)
        assert not old_reader.is_alive(), "old EOF has now been queued"
        release_new.set()
        next_thread.join(timeout=5)
        assert not next_thread.is_alive() and not errors and not control_errors
        assert len(results) == 1 and results[0]["exit_code"] == 0
        assert "new output" in results[0]["output"]
        assert (tmp_path / "first-effect.txt").read_text().splitlines() == ["old"]
        assert (tmp_path / "next-effect.txt").read_text().splitlines() == ["new"]
    finally:
        release_old.set()
        release_new.set()
        executor.close()
        for proc in spawned:
            proc.wait(timeout=3)
        if next_thread is not None: next_thread.join(timeout=5)
        executor._reader.join(timeout=3)
        old_reader.join(timeout=3)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX host-client fixture")
@pytest.mark.parametrize("failure", ["stream_eof", "invalid_completion_marker"])
def test_container_unknown_closes_only_host_client_and_refuses_respawn(tmp_path, failure):
    """Production container policy with a real local host-client stand-in.

    This control uses no container runtime. Container-only operations are traps,
    not fake successful cleanup. It does not prove in-container work stopped.
    """
    from coworker.tools.executor_container import ContainerExecutor

    class HostClientContainer(ContainerExecutor):
        def __init__(self):
            self.forbidden_calls = []
            self.spawn_count = 0
            # Bind a real owned host shell without creating any container.
            LocalExecutor.__init__(self, cwd=tmp_path, default_timeout=3, inherit_host_env=False)

        def _spawn(self):
            self.spawn_count += 1
            if self.spawn_count > 1:
                raise AssertionError("invalid container foreground must not respawn")
            LocalExecutor._spawn(self)

        def _trailer(self):
            if failure == "invalid_completion_marker":
                return f'printf "{self._marker} invalid /\n"\n'
            return LocalExecutor._trailer(self)

        def _signal_tree(self, *args, **kwargs):
            self.forbidden_calls.append("in-container tree signal")
            raise AssertionError("must not signal a saved in-container tree")

        def _kill_session_shell(self):
            self.forbidden_calls.append("in-container pid-file signal")
            raise AssertionError("must not signal a saved in-container PID")

        def _exec_in_container(self, *args, **kwargs):
            self.forbidden_calls.append("in-container exec")
            raise AssertionError("must not issue an in-container command")

        def close(self):
            self.forbidden_calls.append("whole container close")
            raise AssertionError("must not close the container")

    executor = HostClientContainer()
    client = executor._proc
    try:
        command = 'printf "once\n" >> effect.txt; printf "witness\n"'
        if failure == "stream_eof":
            command += "; exit 0"
        result = executor.run(command)
        assert result["exit_code"] is None and result["timed_out"] is False
        assert result["completion_state"] == "unknown"
        assert result["completion_reason"] == failure
        assert "witness" in result["output"]
        assert result["foreground_channel_state"] == "closed"
        assert result["foreground_recovery"] == "new_executor_required"
        assert result["foreground_cleanup_scope"] == "host_exec_client"
        assert "other command processes may still be running" in result["error"]
        assert not executor.forbidden_calls
        assert client.poll() is not None
        assert executor._proc is client
        for _ in range(2):
            following = executor.run('printf "new\n" >> refused-effect.txt')
            assert following["exit_code"] is None and following["timed_out"] is False
            assert following["foreground_recovery"] == "new_executor_required"
            assert "this new command was not started" in following["error"]
            assert executor.spawn_count == 1 and executor._proc is client
            assert not executor.forbidden_calls
            assert not (tmp_path / "refused-effect.txt").exists()
        assert (tmp_path / "effect.txt").read_text().splitlines() == ["once"]
    finally:
        # Test cleanup owns only the stand-in host client; bypass whole-container close.
        LocalExecutor.close(executor)
        client.wait(timeout=3)
        executor._reader.join(timeout=3)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX host-process fixture")
@pytest.mark.parametrize("failure", ["stream_eof", "invalid_completion_marker"])
def test_mac_unknown_closes_held_process_without_group_cleanup_or_respawn(tmp_path, monkeypatch, failure):
    """Production Mac lifecycle, real host shell, no native sandbox acceptance.

    Only the sandbox launch argv is replaced. Unknown cleanup and later explicit
    close use the production _MacShell methods; group signals/helper are forbidden.
    """
    from coworker.tools import project_executor

    forbidden = []

    def group_helper(*args, **kwargs):
        forbidden.append("group helper")
        raise AssertionError("unknown completion must not call legacy group cleanup")

    def group_signal(*args, **kwargs):
        forbidden.append("group signal")
        raise AssertionError("unknown completion must not signal a process group")

    class HostMacShell(project_executor._MacShell):
        def __init__(self):
            self.spawn_count = 0
            super().__init__(profile="host-control-only", cwd=tmp_path, env={})

        def _spawn(self):
            self.spawn_count += 1
            if self.spawn_count > 1:
                raise AssertionError("invalid Mac foreground must not respawn")
            super()._spawn()

        def _spawn_argv(self, argv):
            return argv  # real owned host shell, no sandbox-exec

        def _trailer(self):
            if failure == "invalid_completion_marker":
                return f'printf "{self._marker} invalid /\n"\n'
            return super()._trailer()

    monkeypatch.setattr(project_executor, "_close_owned_group", group_helper)
    monkeypatch.setattr(project_executor.os, "killpg", group_signal)
    executor = HostMacShell()
    client = executor._proc
    try:
        command = 'printf "once\n" >> effect.txt; printf "witness\n"'
        if failure == "stream_eof":
            command += "; exit 0"
        result = executor.run(command, timeout=3)
        assert not forbidden, "legacy group cleanup must never be entered"
        assert result["exit_code"] is None and result["timed_out"] is False
        assert result["completion_state"] == "unknown"
        assert result["completion_reason"] == failure
        assert "witness" in result["output"]
        assert result["foreground_channel_state"] == "closed"
        assert result["foreground_recovery"] == "new_executor_required"
        assert result["foreground_cleanup_scope"] == "host_shell_process"
        assert "other command processes may still be running" in result["error"]
        assert client.poll() is not None and executor._proc is client
        # A normal later close must not reuse the now-reaped group ID either.
        executor.close()
        assert not forbidden
        for _ in range(2):
            following = executor.run('printf "new\n" >> refused-effect.txt')
            assert following["exit_code"] is None
            assert following["foreground_recovery"] == "new_executor_required"
            assert "this new command was not started" in following["error"]
            assert executor.spawn_count == 1 and executor._proc is client
            assert not forbidden and not (tmp_path / "refused-effect.txt").exists()
        assert (tmp_path / "effect.txt").read_text().splitlines() == ["once"]
    finally:
        # No descendants in this fixture; only its exact held Popen is cleaned up.
        LocalExecutor.close(executor)
        client.wait(timeout=3)
        executor._reader.join(timeout=3)
