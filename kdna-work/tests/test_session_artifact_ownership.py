"""Task files and directory inventory keep their real session owners, without a model."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from coworker.provenance import ProvenanceLedger
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.roots import RootDir
from coworker.secrets import state_dir
from coworker.server import SessionManager, create_app
from coworker.session_artifacts import SessionArtifactProjectionError
from coworker.sessions import SessionRecord
from coworker.tasks import task_session_id


class OfflineProvider(ProviderClient):
    def complete(self, **kwargs):
        raise AssertionError("artifact navigation must not call a model")

    def capabilities(self, model):
        return ModelCapabilities()


def manager_for(tmp_path, workspace):
    return SessionManager(workspace=workspace, data_dir=tmp_path / "records",
                          provider=OfflineProvider())


def bind(manager, sid, workspace, *, text="", extra_roots=()):
    manager.session_store.save(SessionRecord(
        session_id=sid, workspace=str(workspace), model="", mode="interactive", agent="cowork",
        messages=[{"role": "assistant", "content": text}] if text else [],
        extra_roots=list(extra_roots),
    ))


def note_write(sid, target, *, existed_before=False):
    ledger = ProvenanceLedger(session_id=sid, root=state_dir() / "provenance")
    ledger.record_write(tool="write_file", path=target.name, target=str(target), step=1,
                        existed_before=existed_before)
    assert ledger.last_write_persisted


def test_unknown_session_never_borrows_default_folder_or_launches_a_file(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "old.md").write_text("an old task's file")
    manager = manager_for(tmp_path, workspace)
    launches = []
    monkeypatch.setattr("coworker.server.manager.subprocess.Popen", lambda *a, **kw: launches.append(a))
    with TestClient(create_app(manager)) as client:
        assert client.get("/v1/sessions/new/artifacts").json() == {"artifacts": []}
        for path in ("old.md", str(workspace / "old.md"), "."):
            response = client.get("/v1/sessions/new/artifacts/read", params={"path": path})
            assert response.json() == {"ok": False, "error": "unknown session"}
        assert client.post("/v1/sessions/new/artifacts/reveal", json={"path": "old.md", "mode": "open"}).json()["ok"] is False
        for method in ("GET", "HEAD"):
            assert client.request(method, "/v1/sessions/new/artifacts/stream",
                                  params={"path": "old.md"}).status_code == 404
    assert launches == []
    assert manager.session_store.load("new") is None
    assert "new" not in manager._engines


def test_task_list_uses_its_writes_and_references_but_directory_keeps_all_files(tmp_path):
    workspace = tmp_path / "shared"
    workspace.mkdir()
    for name in ("created.md", "modified.md", "reference.md", "other-task.md", "input.md"):
        (workspace / name).write_text(name)
    manager = manager_for(tmp_path, workspace)
    bind(manager, "A", workspace, text="[Created](artifact:created.md) [Reference](artifact:reference.md)")
    bind(manager, "B", workspace)
    note_write("A", workspace / "created.md")
    note_write("A", workspace / "modified.md", existed_before=True)
    note_write("B", workspace / "other-task.md")
    rows = {row["path"]: row for row in manager.list_artifacts("A")}
    assert set(rows) == {"created.md", "modified.md", "reference.md"}
    assert rows["created.md"]["task_source"] == rows["modified.md"]["task_source"] == "write"
    assert rows["reference.md"]["task_source"] == "reference"
    assert [row["path"] for row in manager.list_artifacts("B")] == ["other-task.md"]
    assert {row["name"] for row in manager.read_artifact("A", ".")["entries"]} == {
        "created.md", "modified.md", "reference.md", "other-task.md", "input.md"}
    # Reload the durable conversation and ledger in a new manager; no in-memory list survives.
    reopened = manager_for(tmp_path, workspace)
    assert {row["path"] for row in reopened.list_artifacts("A")} == set(rows)
    bind(reopened, "C", workspace)
    assert reopened.list_artifacts("C") == []


def test_old_unrecorded_files_remain_browsable_without_becoming_task_files(tmp_path):
    workspace = tmp_path / "old"
    workspace.mkdir()
    (workspace / "old.md").write_text("old bytes")
    manager = manager_for(tmp_path, workspace)
    bind(manager, "old", workspace)
    assert manager.list_artifacts("old") == []
    assert manager.read_artifact("old", "old.md")["content"] == "old bytes"
    bind(manager, "old", workspace, text="[Old result](artifact:old.md)")
    assert manager.list_artifacts("old")[0]["task_source"] == "reference"


def test_active_unsaved_engine_uses_its_own_roots_not_server_default(tmp_path):
    default, active, extra = (tmp_path / name for name in ("default", "active", "extra"))
    for folder in (default, active, extra):
        folder.mkdir()
    (default / "private.md").write_text("not this session")
    (active / "draft.md").write_text("current")
    (extra / "source.md").write_text("permitted source")
    manager = manager_for(tmp_path, default)
    manager._engines["connected"] = SimpleNamespace(
        roots=[RootDir(path=active, writable=True), RootDir(path=extra, writable=False)],
        messages=[{"role": "assistant", "content": "[unsaved](artifact:draft.md)"}],
    )
    assert manager.read_artifact("connected", "draft.md")["content"] == "current"
    assert manager.read_artifact("connected", str(extra / "source.md"))["ok"] is True
    assert manager.read_artifact("connected", str(default / "private.md"))["ok"] is False
    assert manager.list_artifacts("connected") == []  # unsaved text is not durable evidence
    assert manager.session_store.load("connected") is None


def test_recorded_paths_do_not_grant_external_access_and_current_bytes_are_not_a_snapshot(tmp_path):
    workspace, extra = tmp_path / "workspace", tmp_path / "extra"
    workspace.mkdir()
    extra.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("outside")
    (workspace / "escape.md").symlink_to(outside)
    permitted = extra / "permitted.md"
    permitted.write_text("permitted")
    current = workspace / "current.md"
    current.write_text("initial")
    manager = manager_for(tmp_path, workspace)
    bind(manager, "A", workspace,
         text=f"[escape](artifact:escape.md) [outside](artifact:{outside}) [missing](artifact:missing.md)",
         extra_roots=[{"path": str(extra), "writable": False, "label": "Source"}])
    for target in (outside, permitted, current):
        note_write("A", target)
    current.write_text("later bytes")
    rows = {row["path"] for row in manager.list_artifacts("A")}
    assert rows == {str(permitted), "current.md"}
    assert manager.read_artifact("A", "current.md")["content"] == "later bytes"


def test_evidence_failure_remains_a_failed_list_instead_of_empty_success(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "fallback.md").write_text("must not hide a damaged ledger")
    manager = manager_for(tmp_path, workspace)
    bind(manager, "A", workspace, text="[fallback](artifact:fallback.md)")
    path = ProvenanceLedger(session_id="A", root=state_dir() / "provenance").path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("broken ledger\n")
    with pytest.raises(SessionArtifactProjectionError, match="ledger_corrupt"):
        manager.list_artifacts("A")
    with TestClient(create_app(manager), raise_server_exceptions=False) as client:
        assert client.get("/v1/sessions/A/artifacts").status_code == 500


def test_replacing_a_written_path_with_an_internal_symlink_cannot_transfer_authorship(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    original, other = workspace / "a.md", workspace / "other-task.md"
    original.write_text("A wrote this")
    other.write_text("B wrote this")
    manager = manager_for(tmp_path, workspace)
    bind(manager, "A", workspace)
    note_write("A", original)
    assert [row["path"] for row in manager.list_artifacts("A")] == ["a.md"]
    original.unlink()
    original.symlink_to(other)
    assert manager.list_artifacts("A") == []
    # It is still a permitted directory file, just not evidence of A writing B's file.
    assert manager.read_artifact("A", "other-task.md")["content"] == "B wrote this"


def _task_history_session(manager, task_id, workspace, messages=()):
    task, _ = manager.tasks.accept(task_id=task_id, text="write the notice", device_id="")
    sid = task_session_id(task.task_id)
    manager.tasks.mark_running(task_id, session_id=sid)
    manager.session_store.save(SessionRecord(
        session_id=sid, workspace=str(workspace), model="", mode="interactive",
        agent="cowork", messages=list(messages),
    ))
    return sid


def _history(client, sid, suffix, path="notice.md"):
    return client.get(f"/v1/sessions/{sid}/artifacts{suffix}", params={"path": path, "history": "true"})


def test_dispatched_task_reopens_its_own_same_name_delivery_after_another_task_and_manual_edit(tmp_path):
    workspace = tmp_path / "shared"
    workspace.mkdir()
    manager = manager_for(tmp_path, workspace)
    notice = workspace / "notice.md"
    first, second, manual = "第一轮正式通知\n", "第二轮不同长度正式通知\n", "用户自己修改过的当前原件\n"
    a = _task_history_session(manager, "t111111111111", workspace)
    notice.write_text(first, encoding="utf-8")
    note_write(a, notice)
    manager.tasks.mark_answered("t111111111111")

    b = _task_history_session(manager, "t222222222222", workspace, [
        {"role": "assistant", "tool_calls": [{"id": "call-2", "type": "function", "function": {
            "name": "write_file", "arguments": json.dumps({"path": "notice.md", "content": second}),
        }}]},
        {"role": "tool", "tool_call_id": "call-2", "content": '{"written": "notice.md"}'},
    ])
    recovery = manager.recovery.for_session(b)
    recovery.begin_turn()
    recovery.snapshot(notice, reason="pre-modification", source="write_file")
    notice.write_text(second, encoding="utf-8")
    note_write(b, notice, existed_before=True)
    manager.tasks.mark_answered("t222222222222")
    notice.write_text(manual, encoding="utf-8")

    reopened = manager_for(tmp_path, workspace)
    with TestClient(create_app(reopened)) as client:
        for sid, expected in ((a, first), (b, second)):
            row = _history(client, sid, "").json()["artifacts"][0]
            assert row["path"] == "notice.md" and row["size"] == len(expected.encode())
            preview = _history(client, sid, "/read").json()
            assert preview["content"] == expected and preview["historical"] is True
            download = _history(client, sid, "/stream")
            assert download.status_code == 200 and download.content == expected.encode()
            assert download.headers["X-Kdna-Work-Artifact-History"] == "verified"
            assert "abs_path" not in preview
            current = client.get(f"/v1/sessions/{sid}/artifacts/read", params={"path": "notice.md"}).json()
            assert current["content"] == manual
    assert notice.read_text(encoding="utf-8") == manual


def test_a_later_write_in_the_continued_conversation_does_not_rebind_the_dispatched_result(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = manager_for(tmp_path, workspace)
    sid = _task_history_session(manager, "t555555555555", workspace)
    notice = workspace / "notice.md"
    first, later = "delivered before completion", "continuation in the same conversation"
    notice.write_text(first)
    note_write(sid, notice)
    manager.tasks.mark_answered("t555555555555")
    manager.recovery.snapshot(notice, reason="pre-modification", source="write_file")
    notice.write_text(later)
    note_write(sid, notice)
    with TestClient(create_app(manager)) as client:
        assert _history(client, sid, "/read").json()["content"] == first
        current = client.get(f"/v1/sessions/{sid}/artifacts/read", params={"path": "notice.md"}).json()
        assert current["content"] == later


def test_history_refuses_an_unverifiable_current_file_or_same_name_other_path(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = manager_for(tmp_path, workspace)
    sid = _task_history_session(manager, "t333333333333", workspace, [
        {"role": "assistant", "content": "[Only a link](artifact:reference.md)"},
    ])
    notice = workspace / "notice.md"
    notice.write_text("written version")
    note_write(sid, notice)
    manager.tasks.mark_answered("t333333333333")
    other = workspace / "other"
    other.mkdir()
    other_notice = other / notice.name
    other_notice.write_text("written version")
    manager.recovery.snapshot(other_notice, reason="pre-modification", source="write_file")
    notice.write_text("changed version")
    (workspace / "reference.md").write_text("current reference bytes")
    with TestClient(create_app(manager)) as client:
        rows = {row["path"]: row for row in _history(client, sid, "").json()["artifacts"]}
        assert rows["reference.md"]["history_status"] == "unknown" and rows["reference.md"]["size"] is None
        for path in ("notice.md", "reference.md", "other/notice.md"):
            result = _history(client, sid, "/read", path).json()
            assert result["ok"] is False and result["code"] == "task_artifact_version_unknown"
            assert "content" not in result
            assert _history(client, sid, "/stream", path).status_code == 404


def test_verified_history_does_not_follow_a_current_path_symlink_and_remains_read_only(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = manager_for(tmp_path, workspace)
    sid = _task_history_session(manager, "t444444444444", workspace)
    notice = workspace / "notice.md"
    notice.write_text("historical bytes")
    note_write(sid, notice)
    manager.tasks.mark_answered("t444444444444")
    other = tmp_path / "ungranted"
    other.mkdir()
    replacement = other / notice.name
    replacement.write_text("historical bytes")
    notice.unlink()
    notice.symlink_to(replacement)
    with TestClient(create_app(manager)) as client:
        assert _history(client, sid, "/read").json()["code"] == "task_artifact_version_unknown"
        assert _history(client, sid, "/read", str(replacement)).json()["code"] == "task_artifact_version_unknown"
        assert _history(client, "missing", "/read").json()["code"] == "task_artifact_version_unknown"
