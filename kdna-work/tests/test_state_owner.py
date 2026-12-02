"""Single-owner state lock: two-process competition, crash reclaim, heartbeat, pidfile fallback.

The refusal path is exercised through a **real second process** (`python -m coworker.state_owner
hold`), not by driving the class twice in one interpreter — the whole point is cross-process
exclusion, and in-process calls would prove nothing about it.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from coworker.state_owner import (
    LOCK_FILENAME,
    StateOwnerLock,
    StateOwnedByOther,
    inspect,
    read_lifecycle,
    read_owner,
)

KDNA_WORK_ROOT = Path(__file__).resolve().parent.parent


def _spawn_holder(state: Path, seconds: float, *, backend: str | None = None) -> subprocess.Popen:
    env = dict(os.environ)
    env["COWORKER_STATE_DIR"] = str(state)
    if backend:
        env["COWORKER_STATE_LOCK_BACKEND"] = backend
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "coworker.state_owner",
            "hold",
            "--seconds",
            str(seconds),
            "--state",
            str(state),
            "--mode",
            "held",
        ],
        cwd=str(KDNA_WORK_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_lock(state: Path, pid: int, *, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            record = json.loads((state / LOCK_FILENAME).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            time.sleep(0.1)
            continue
        if record.get("pid") == pid:
            return record
        time.sleep(0.1)
    raise AssertionError(f"holder pid {pid} never appeared in {state / LOCK_FILENAME}")


def _try_second_process(state: Path, *, backend: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["COWORKER_STATE_DIR"] = str(state)
    if backend:
        env["COWORKER_STATE_LOCK_BACKEND"] = backend
    return subprocess.run(
        [sys.executable, "-m", "coworker.state_owner", "hold", "--seconds", "0", "--state", str(state)],
        cwd=str(KDNA_WORK_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("backend", ["flock", "pidfile"])
def test_second_process_is_refused_then_crash_is_reclaimed(tmp_path, backend):
    state = tmp_path / "state"
    state.mkdir()

    holder = _spawn_holder(state, 30, backend=backend)
    try:
        record = _wait_for_lock(state, holder.pid)
        assert record["mode"] == "held"
        assert record["started_clock"], "the lock must carry a process-start identity"

        # 1. competition: the second process refuses and names the live owner
        second = _try_second_process(state, backend=backend)
        assert second.returncode == 3, (second.returncode, second.stdout, second.stderr)
        assert "refused to start" in second.stderr, second.stderr
        assert f"pid {holder.pid}" in second.stderr, second.stderr
        assert "state dir" in second.stderr and str(state) in second.stderr, second.stderr
        assert json.loads((state / LOCK_FILENAME).read_text())["pid"] == holder.pid

        refusals = [entry for entry in read_lifecycle(state, limit=50) if entry["event"] == "refuse"]
        assert refusals and refusals[-1]["owner"]["pid"] == holder.pid, refusals

        # 2. crash (kill -9, no chance to clean up) leaves a stale lock …
        os.kill(holder.pid, signal.SIGKILL)
        holder.wait(timeout=20)
        stale = json.loads((state / LOCK_FILENAME).read_text(encoding="utf-8"))
        assert stale["pid"] == holder.pid
        with pytest.raises(ProcessLookupError):
            os.kill(holder.pid, 0)

        # … which the next process reclaims instead of being locked out forever
        recovered = _try_second_process(state, backend=backend)
        assert recovered.returncode == 0, (recovered.returncode, recovered.stdout, recovered.stderr)
        assert json.loads(recovered.stdout)["acquired"] is True
        reclaims = [entry for entry in read_lifecycle(state, limit=50) if entry["event"] == "reclaim"]
        assert reclaims, read_lifecycle(state, limit=50)
        assert reclaims[-1]["previous"]["pid"] == holder.pid, reclaims
        # the short-lived recovery holder released cleanly → state is free again
        assert read_owner(state) is None
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=20)


def test_heartbeat_advances_and_inspect_creates_nothing(tmp_path):
    state = tmp_path / "state"
    snapshot = inspect(state)
    assert snapshot["lock_present"] is False
    assert not (state / LOCK_FILENAME).exists(), "inspect() must not create a lock file"

    lock = StateOwnerLock(state, mode="standalone", heartbeat_seconds=0.4)
    with lock:
        first = json.loads((state / LOCK_FILENAME).read_text(encoding="utf-8"))
        time.sleep(1.2)
        second = json.loads((state / LOCK_FILENAME).read_text(encoding="utf-8"))
        assert second["pid"] == first["pid"] == os.getpid()
        assert second["heartbeat_at"] > first["heartbeat_at"]
        assert second["started_at"] == first["started_at"]
        assert inspect(state)["owner_live"] is True
        assert oct((state / LOCK_FILENAME).stat().st_mode)[-3:] == "600"

    assert not (state / LOCK_FILENAME).exists(), "release() must free the state for the next owner"
    events = [entry["event"] for entry in read_lifecycle(state, limit=10)]
    assert events[:2] == ["acquire", "release"], events
    with StateOwnerLock(state, mode="standalone") as again:
        assert again.owner is not None and again.owner.pid == os.getpid()


def test_reentrant_acquire_in_one_process_is_an_error(tmp_path):
    lock = StateOwnerLock(tmp_path / "state")
    lock.acquire()
    try:
        with pytest.raises(RuntimeError):
            lock.acquire()
    finally:
        lock.release()


def test_pidfile_fallback_refuses_a_live_record(tmp_path):
    """The portable fallback (no flock) refuses a live record — for the same pid this process
    cannot distinguish "myself" from a live sibling, which is exactly why it is the fallback."""
    state = tmp_path / "state"
    first = StateOwnerLock(state, backend="pidfile")
    second = StateOwnerLock(state, backend="pidfile")
    first.acquire()
    try:
        with pytest.raises(StateOwnedByOther) as excinfo:
            second.acquire()
        assert excinfo.value.owner is not None
        assert excinfo.value.owner.pid == os.getpid()
        assert "already owned by" in excinfo.value.human_message()
    finally:
        first.release()
    second.acquire()  # released → free again
    second.release()


def test_pidfile_fallback_reclaims_a_dead_foreign_record(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / LOCK_FILENAME).write_text(
        json.dumps(
            {
                "pid": 999_999,  # certainly dead, certainly not us
                "started_at": time.time() - 600,
                "heartbeat_at": time.time() - 600,
                "lock_id": "previous-run",
                "started_clock": "",
                "mode": "standalone",
            }
        ),
        encoding="utf-8",
    )
    lock = StateOwnerLock(state, backend="pidfile")
    record = lock.acquire()
    try:
        assert record.pid == os.getpid()
        assert lock.reclaimed_from is not None and lock.reclaimed_from.pid == 999_999
    finally:
        lock.release()
