"""Recovery respects real task ownership; isolated state, no server or model.

Cross-process cases use spawn and a pipe handshake, never timing sleeps. These
tests deliberately call the store/service boundary without the server's outer
state-owner singleton; they do not claim normal desktop launches bypass it.
"""
from __future__ import annotations

import copy
import multiprocessing
from contextlib import contextmanager

import pytest

from coworker.projects import ProjectError, ProjectService, ProjectStore, TaskStatus


pytest.importorskip("fcntl", reason="Project execution locks require POSIX flock")


def _hold_in_process(root, project_id, task_id, pipe):
    try:
        with ProjectStore(root).task_run_lock(project_id, task_id):
            pipe.send("held")
            if not pipe.poll(30):
                raise AssertionError("parent did not release the synthetic task lock")
            assert pipe.recv() == "release"
    finally:
        pipe.close()


@contextmanager
def _held_task_lock(store, project_id, task_id, holder):
    if holder == "same-process":
        with store.task_run_lock(project_id, task_id):
            yield
        return
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=_hold_in_process,
                          args=(store.root, project_id, task_id, child))
    process.start()
    child.close()
    try:
        assert parent.poll(15), "child did not acquire the task lock"
        assert parent.recv() == "held"
        yield
    finally:
        try:
            if process.is_alive():
                parent.send("release")
            process.join(15)
            if process.is_alive():
                process.terminate()
                process.join(5)
        finally:
            parent.close()
        assert process.exitcode == 0, "synthetic lock holder did not close normally"


@pytest.fixture
def services(tmp_path):
    root = tmp_path / "projects"
    first = ProjectService(ProjectStore(root))
    project = first.start_project("Recovery lock regression")
    return first, ProjectService(ProjectStore(root)), project.id


def _add_task(service, project_id, *, status=TaskStatus.RUNNING.value):
    project = service.store.get(project_id)
    task = service.dispatch(project_id, frm=project.coordinator_agent_id,
                            to=project.coordinator_agent_id, title="Synthetic task")["task"]
    project = service.store.get(project_id)
    task = project.task(task.id)
    task.status = status
    task.runs = [
        {"session_id": f"{task.id}-old", "status": "reported", "ended_at": 1.0},
        {"session_id": f"{task.id}-current", "status": status, "started_at": 2.0},
    ]
    service.store.save(project)
    return task.id


@pytest.mark.parametrize("holder", ["same-process", "spawned-process"])
def test_live_task_is_untouched_then_recovers_after_release(services, holder):
    first, recovering, project_id = services
    task_id = _add_task(first, project_id)
    path = first.store.path_for(project_id)
    original = path.read_bytes()
    old_attempt = copy.deepcopy(first.store.get(project_id).task(task_id).runs[0])
    with _held_task_lock(first.store, project_id, task_id, holder):
        # Establish real ownership, not an in-memory "running" flag alone.
        with pytest.raises(ProjectError):
            with recovering.store.task_run_lock(project_id, task_id):
                pass
        recovering.recover_interrupted_runs(project_id)
        assert path.read_bytes() == original
        # Recovery must not hold the project write lock while skipping live work.
        with first.store.execution_lock(project_id):
            pass
    recovering.recover_interrupted_runs(project_id)
    current = first.store.get(project_id).task(task_id)
    assert current.status == TaskStatus.INTERRUPTED.value
    assert current.runs[0] == old_attempt
    assert current.runs[-1]["session_id"] == f"{task_id}-current"
    assert current.runs[-1]["status"] == "interrupted"
    assert "ended_at" in current.runs[-1]
    recovered = path.read_bytes()
    recovering.recover_interrupted_runs(project_id)
    assert path.read_bytes() == recovered  # No duplicate recovery report/history.


def test_busy_task_does_not_prevent_recovery_of_another_stale_task(services):
    first, recovering, project_id = services
    live_id = _add_task(first, project_id)
    stale_id = _add_task(first, project_id)
    live_before = first.store.get(project_id).task(live_id).to_dict()
    with first.store.task_run_lock(project_id, live_id):
        recovering.recover_interrupted_runs(project_id)
        current = first.store.get(project_id)
        assert current.task(live_id).to_dict() == live_before
        assert current.task(stale_id).status == TaskStatus.INTERRUPTED.value


@pytest.mark.parametrize("status", ["queued", "reported", "accepted", "rejected", "interrupted"])
def test_nonrunning_tasks_and_attempt_history_are_preserved(services, status):
    first, recovering, project_id = services
    _add_task(first, project_id, status=status)
    path = first.store.path_for(project_id)
    before = path.read_bytes()
    recovering.recover_interrupted_runs(project_id)
    assert path.read_bytes() == before


@pytest.mark.parametrize("change", ["completed", "new-attempt", "removed"])
def test_rereads_task_and_attempt_after_acquiring_ownership(services, monkeypatch, change):
    first, recovering, project_id = services
    task_id = _add_task(first, project_id)
    path = first.store.path_for(project_id)
    real_lock = recovering.store.task_run_lock
    changed_bytes = []

    @contextmanager
    def change_before_claim(pid, tid):
        # Deterministic interleaving after recovery's initial read and before
        # its task claim; the simulated executor uses the actual lock order.
        with first.store.task_run_lock(pid, tid):
            with first.store.execution_lock(pid):
                current = first.store.get(pid)
                task = current.task(tid)
                if change == "removed":
                    current.tasks = [row for row in current.tasks if row.id != tid]
                elif change == "completed":
                    task.status = "reported"
                    task.runs[-1].update(status="reported", ended_at=3.0)
                else:
                    task.runs[-1].update(status="interrupted", ended_at=3.0)
                    task.runs.append({"session_id": f"{tid}-new", "status": "running"})
                first.store.save(current)
                changed_bytes.append(path.read_bytes())
        with real_lock(pid, tid):
            yield

    monkeypatch.setattr(recovering.store, "task_run_lock", change_before_claim)
    recovering.recover_interrupted_runs(project_id)
    assert len(changed_bytes) == 1
    assert path.read_bytes() == changed_bytes[0]


def test_task_lock_precedes_project_lock_and_survives_the_recovery_write(services, monkeypatch):
    first, recovering, project_id = services
    task_id = _add_task(first, project_id)
    real_project_lock = recovering.store.execution_lock
    real_finish = recovering.finish_execution
    published = []

    def assert_task_owned():
        with pytest.raises(ProjectError):
            with first.store.task_run_lock(project_id, task_id):
                pass

    @contextmanager
    def checked_project_lock(pid):
        # The task must be claimed before recovery even attempts the write lock.
        assert_task_owned()
        with real_project_lock(pid):
            yield

    def checked_finish(*args, **kwargs):
        assert_task_owned()
        with pytest.raises(ProjectError):
            with first.store.execution_lock(project_id):
                pass
        real_finish(*args, **kwargs)
        assert_task_owned()  # A new executor cannot claim during publication.
        published.append(first.store.get(project_id).task(task_id).status)

    monkeypatch.setattr(recovering.store, "execution_lock", checked_project_lock)
    monkeypatch.setattr(recovering, "finish_execution", checked_finish)
    recovering.recover_interrupted_runs(project_id)
    assert published == [TaskStatus.INTERRUPTED.value]
    with first.store.task_run_lock(project_id, task_id):
        with first.store.execution_lock(project_id):
            pass  # Both locks released after recovery.


def test_busy_project_write_lock_skips_without_leaking_task_claim(services):
    first, recovering, project_id = services
    task_id = _add_task(first, project_id)
    path = first.store.path_for(project_id)
    before = path.read_bytes()
    with first.store.execution_lock(project_id):
        recovering.recover_interrupted_runs(project_id)
        assert path.read_bytes() == before
        with first.store.task_run_lock(project_id, task_id):
            pass
    recovering.recover_interrupted_runs(project_id)
    assert first.store.get(project_id).task(task_id).status == TaskStatus.INTERRUPTED.value
