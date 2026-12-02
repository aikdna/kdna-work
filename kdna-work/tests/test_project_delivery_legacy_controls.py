"""Controls using only pre-existing APIs, suitable for genuine before/after runs."""
import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest

from coworker.projects.artifact_chain import append_record, chain_path_for, read_chain, verify_chain
from coworker.projects.criteria import collect_evidence
from coworker.projects.models import Artifact, TaskRecord
from coworker.projects.service import ProjectService
from coworker.projects.store import ProjectStore


def test_taskless_artifact_is_not_evidence_for_an_unrelated_task(tmp_path):
    service = ProjectService(ProjectStore(tmp_path / "state"))
    project = service.start_project("Evidence", workspace=str(tmp_path))
    project.artifacts.append(Artifact(id="a-global", project_id=project.id, path=str(tmp_path / "out.md")))
    task = TaskRecord(id="t-one", project_id=project.id, title="Unrelated")
    assert collect_evidence(project, task)["artifacts"] == []


def test_repeated_chain_notification_is_idempotent_and_conflict_refused(tmp_path):
    source = tmp_path / "file.md"
    source.write_text("original")
    path = tmp_path / "chain.jsonl"
    args = dict(project_id="p123456789abc", task_id="", artifact_id="a-stable", artifact_path=str(source),
                sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    one = append_record(path, **args)
    two = append_record(path, **args)
    assert one == two and len(read_chain(path)) == 1
    with pytest.raises(ValueError):
        append_record(path, **dict(args, sha256="f" * 64))


def test_failed_project_save_emits_no_artifact_chain(tmp_path, monkeypatch):
    service = ProjectService(ProjectStore(tmp_path / "state"))
    project = service.start_project("Failure", workspace=str(tmp_path))
    task = TaskRecord(id="t-one", project_id=project.id, title="One", assignee=project.coordinator_agent_id)
    project.tasks.append(task)
    service.store.save(project)
    source = tmp_path / "file.md"
    source.write_text("output")
    monkeypatch.setattr(service.store, "save", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        service.report(project.id, task.id, agent_id=task.assignee, summary="done", artifacts=[{"path": str(source)}])
    assert not chain_path_for(service.store.root, project.id).exists()


def test_parallel_chain_writers_keep_one_sequence(tmp_path):
    source = tmp_path / "file.md"
    source.write_text("output")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    path = tmp_path / "chain.jsonl"
    def write(index):
        try:
            append_record(path, project_id="p123456789abc", task_id="", artifact_id=f"a-{index}",
                          artifact_path=str(source), sha256=digest)
            return None
        except BlockingIOError:
            return index  # caller retries audit only after contention clears
    with ThreadPoolExecutor(max_workers=4) as pool:
        deferred = list(pool.map(write, list(range(8)) * 2))
    for index in deferred:
        if index is not None:
            assert write(index) is None
    assert len(read_chain(path)) == 8
    assert verify_chain(path) == []
