"""Background output snapshots distinguish process exit from complete capture."""

import os
import shlex
import signal
import sys
import threading
from types import SimpleNamespace

import pytest

from coworker.tools.shell import LocalExecutor, _BackgroundTask


@pytest.fixture
def background(tmp_path):
    tasks = []

    def start(command, limit=20000):
        task = _BackgroundTask("bg-test", command, str(tmp_path), {"PATH": "/usr/bin:/bin"})
        tasks.append(task)
        executor = object.__new__(LocalExecutor)
        executor._bg_tasks = {task.id: task}
        executor.max_output_chars = limit
        return task, executor

    yield start
    for task in tasks:
        if sys.platform != "win32":
            try:
                os.killpg(task.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        else:
            task.kill()
        task.proc.wait(timeout=3)
        task._reader.join(timeout=3)
        assert not task._reader.is_alive(), "owned reader did not finish"
        if task.proc.stdout is not None:
            task.proc.stdout.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX command fixture")
def test_exit_before_reader_finishes_is_nonblocking_draining(monkeypatch, background):
    gate = threading.Event()
    original = _BackgroundTask._read_loop

    def paused(task):
        assert gate.wait(3)
        original(task)

    monkeypatch.setattr(_BackgroundTask, "_read_loop", paused)
    task, executor = background("printf quick_done")
    try:
        assert task.proc.wait(timeout=3) == 0
        # No wait/join is allowed in this product call: gate is released only afterwards.
        result = executor.background_output(task.id)
        assert result["status"] == "draining"
        assert result["exit_code"] == 0 and result["output"] == ""
        assert result["output_complete"] is False
    finally:
        gate.set()
        task._reader.join(timeout=3)
    final = executor.background_output(task.id)
    assert final["status"] == "exited" and final["output_complete"] is True
    assert final["output"] == "quick_done"
    assert executor.background_output(task.id)["output"] == ""


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX command fixture")
@pytest.mark.parametrize("command,code,output", [
    ("printf no_newline", 0, "no_newline"),
    ("printf out; printf err >&2; exit 7", 7, "outerr"),
    ("true", 0, ""),
])
def test_complete_snapshot_captures_real_tail_stderr_and_exit(background, command, code, output):
    task, executor = background(command)
    assert task.proc.wait(timeout=3) == code
    task._reader.join(timeout=3)
    assert not task._reader.is_alive()
    final = executor.background_output(task.id)
    assert final == {"task_id": task.id, "status": "exited", "exit_code": code,
                     "output": output, "truncated": False, "output_complete": True}


def fake_task(lines=(), *, exit_code=0, complete=False, error=None):
    task = object.__new__(_BackgroundTask)
    task.id = "fake"
    task._lock = threading.Lock()
    task._lines = list(lines)
    task._cursor = 0
    task._output_complete = complete
    task._output_error = error
    task.proc = SimpleNamespace(poll=lambda: exit_code)
    executor = object.__new__(LocalExecutor)
    executor._bg_tasks = {task.id: task}
    executor.max_output_chars = 20000
    return task, executor


def test_exit_poll_and_final_buffer_are_captured_under_one_lock():
    task, executor = fake_task()

    def final_append_at_poll():
        # A poll that publishes a final line forces the old read-then-poll order
        # to miss it. The buffer snapshot must happen after the observed exit.
        task._lines.append("last tail")
        task._output_complete = True
        return 0

    task.proc.poll = final_append_at_poll
    result = executor.background_output(task.id)
    assert result["status"] == "exited"
    assert result["output"] == "last tail"
    assert result["output_complete"] is True


def test_snapshot_never_polls_outside_buffer_lock():
    task, executor = fake_task(["tail"], complete=True)

    def checked_poll():
        assert task._lock.locked(), "status was read outside the buffer/cursor lock"
        return 0

    task.proc.poll = checked_poll
    assert executor.background_output(task.id)["output"] == "tail"


@pytest.mark.parametrize("exit_code", [None, 0, 2])
def test_capture_error_is_explicit_without_faking_success_or_killing(exit_code):
    task, executor = fake_task(["partial\n"], exit_code=exit_code)

    class BrokenOutput:
        def __iter__(self):
            yield "last valid\n"
            raise OSError("controlled reader failure")

    task.proc.stdout = BrokenOutput()
    task._read_loop()
    result = executor.background_output(task.id)
    assert result["status"] == "error"
    assert result["exit_code"] == exit_code
    assert result["output_complete"] is False
    assert result["output"] == "partial\nlast valid\n"
    assert "controlled reader failure" in result["error"]
    again = executor.background_output(task.id)
    assert again["output"] == "" and again["error"] == result["error"]


def test_incremental_cursor_and_truncation_keep_new_tail_only():
    task, executor = fake_task(["first\n"], exit_code=None)
    assert executor.background_output(task.id)["output"] == "first\n"
    with task._lock:
        task._lines.extend(["x" * 40, "VERDICT"])
        task._output_complete = True
    task.proc.poll = lambda: 0
    executor.max_output_chars = 12
    final = executor.background_output(task.id)
    assert final["output"] == "xxxxxVERDICT"
    assert final["truncated"] is True and final["output_complete"] is True
    assert final["status"] == "exited"
    assert executor.background_output(task.id)["output"] == ""


def python_command(script):
    return f"exec {shlex.quote(sys.executable)} -c {shlex.quote(script)}"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fork/FIFO fixture")
def test_parent_exit_with_inherited_pipe_reports_draining_without_wait(background, tmp_path):
    fifo = tmp_path / "child-release"
    os.mkfifo(fifo)
    anchor = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    task, executor = background(python_command(
        "import os\n"
        "if os.fork(): os._exit(7)\n"
        f"with open({str(fifo)!r}, 'rb', buffering=0) as gate: gate.read(1)\n"
        "os.write(1, b'child_tail')\n"
    ))
    try:
        assert task.proc.wait(timeout=3) == 7
        result = executor.background_output(task.id)
        assert result["status"] == "draining" and result["exit_code"] == 7
        assert result["output_complete"] is False
    finally:
        os.write(anchor, b"x")
        task._reader.join(timeout=3)
        os.close(anchor)
    assert not task._reader.is_alive()
    final = executor.background_output(task.id)
    assert final["status"] == "exited" and final["exit_code"] == 7
    assert final["output"] == "child_tail" and final["output_complete"] is True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO/fd fixture")
def test_successful_eof_does_not_claim_still_live_process_exited(background, tmp_path):
    fifo = tmp_path / "process-release"
    os.mkfifo(fifo)
    anchor = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    task, executor = background(python_command(
        "import os\nos.close(1)\nos.close(2)\n"
        f"with open({str(fifo)!r}, 'rb', buffering=0) as gate: gate.read(1)\n"
    ))
    try:
        task._reader.join(timeout=3)
        assert not task._reader.is_alive()
        result = executor.background_output(task.id)
        assert result["status"] == "running" and result["exit_code"] is None
        assert result["output_complete"] is True
    finally:
        os.write(anchor, b"x")
        assert task.proc.wait(timeout=3) == 0
        os.close(anchor)
    assert executor.background_output(task.id)["status"] == "exited"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO/fd fixture")
def test_real_incremental_reads_do_not_repeat_or_lose_final_unterminated_tail(monkeypatch, background, tmp_path):
    first, second = threading.Event(), threading.Event()
    original = _BackgroundTask._read_loop

    class ObservedLines(list):
        def append(self, line):
            super().append(line)
            if line == "first\n":
                first.set()
            elif line == "second\n":
                second.set()

    def observed(task):
        task._lines = ObservedLines()
        original(task)

    monkeypatch.setattr(_BackgroundTask, "_read_loop", observed)
    fifo = tmp_path / "increment-release"
    os.mkfifo(fifo)
    anchor = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    task, executor = background(python_command(
        "import os\nos.write(1, b'first\\n')\n"
        f"with open({str(fifo)!r}, 'rb', buffering=0) as gate:\n"
        " gate.read(1)\n os.write(1, b'second\\n')\n gate.read(1)\n"
        "os.write(1, b'final_tail')\n"
    ))
    try:
        assert first.wait(3)
        initial = executor.background_output(task.id)
        assert initial["status"] == "running" and initial["output"] == "first\n"
        assert executor.background_output(task.id)["output"] == ""
        os.write(anchor, b"x")
        assert second.wait(3)
        assert executor.background_output(task.id)["output"] == "second\n"
    finally:
        os.write(anchor, b"xx")
        assert task.proc.wait(timeout=3) == 0
        task._reader.join(timeout=3)
        os.close(anchor)
    final = executor.background_output(task.id)
    assert final["status"] == "exited" and final["output"] == "final_tail"
    assert executor.background_output(task.id)["output"] == ""


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX invalid-byte fixture")
def test_real_decode_failure_is_reported_not_a_thread_exception(background):
    task, executor = background(r"printf '\377'")
    assert task.proc.wait(timeout=3) == 0
    task._reader.join(timeout=3)
    result = executor.background_output(task.id)
    assert result["status"] == "error" and result["exit_code"] == 0
    assert result["output_complete"] is False
    assert "UnicodeDecodeError" in result["error"]


def test_concurrent_snapshot_consumers_cannot_duplicate_output():
    task, executor = fake_task(["one\n", "two\n", "three\n"], complete=True)
    barrier = threading.Barrier(3)
    results = []

    def read():
        barrier.wait(timeout=3)
        results.append(executor.background_output(task.id))

    readers = [threading.Thread(target=read) for _ in range(2)]
    for reader in readers:
        reader.start()
    barrier.wait(timeout=3)
    for reader in readers:
        reader.join(timeout=3)
        assert not reader.is_alive()
    assert sorted(result["output"] for result in results) == ["", "one\ntwo\nthree\n"]
    assert all(result["status"] == "exited" for result in results)
