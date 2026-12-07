"""Project sidebar lifecycle tests: rename, pin, archive/unarchive, workspace reveal, and safe delete.

Verifies both ordinary projects and Super Assistant-managed (`assistant_origin`) projects:
- User authority is supreme on local desktop (owner can rename, pin, archive, unarchive, reveal, delete).
- Cross-account / unauthenticated isolation stays fail-closed (403).
- Deleting a project NEVER deletes any files inside `project.workspace` (0 bytes touched) and
  NEVER removes resident employees or the Super Assistant main conversation.
- Running tasks and dirty/unmerged git worktrees block deletion safely (409).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from coworker.projects.models import TaskStatus
from coworker.server import create_app
from test_assistant_phone_contact import client
from test_assistant_project_admission import admit, source
from test_assistant_runtime import setup


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=path, check=True, capture_output=True)
    (path / "README.md").write_text("# Main project\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True)


def test_ordinary_project_rename_pin_archive_unarchive_and_safe_delete(setup, tmp_path, monkeypatch):
    s = setup
    m = s.manager
    c = client(s)

    # Create user workspace with precious deliverables that must NEVER be deleted.
    ws_a = tmp_path / "user-book-draft"
    ws_a.mkdir()
    article = ws_a / "chapter-1.md"
    article.write_text("# Chapter 1\nPrecious user writing.", encoding="utf-8")
    nested = ws_a / "deliverables" / "report.txt"
    nested.parent.mkdir()
    nested.write_text("Verified deliverable content.", encoding="utf-8")

    ws_b = tmp_path / "second-workspace"
    ws_b.mkdir()

    # Create resident employee to prove deleting a project never touches resident roster.
    resident = m.employees.create(
        {"id": "res-editor", "name": "常驻主编", "persona": "cowork", "role": "editor", "domain": "写作"}
    )

    service = m.project_service()
    proj_a = service.start_project("写作课项目", workspace=str(ws_a))
    proj_b = service.start_project("第二项目", workspace=str(ws_b))

    # 1. Rename + validation
    bad = c.patch(f"/v1/projects/{proj_a.id}", json={"title": "   "})
    assert bad.status_code == 400 and bad.json()["code"] == "project_title_invalid"

    renamed = c.patch(f"/v1/projects/{proj_a.id}", json={"title": "写作课·修订版"})
    assert renamed.status_code == 200 and renamed.json()["project"]["title"] == "写作课·修订版"

    # 2. Pin ordering: pin proj_a -> appears ahead of newer proj_b
    pinned = c.patch(f"/v1/projects/{proj_a.id}", json={"pinned": True})
    assert pinned.status_code == 200 and pinned.json()["project"]["pinned"] is True
    listing = c.get("/v1/projects?include_archived=true").json()["projects"]
    assert listing[0]["id"] == proj_a.id and listing[0]["pinned"] is True

    # Unpin proj_a
    unpinned = c.patch(f"/v1/projects/{proj_a.id}", json={"pinned": False})
    assert unpinned.status_code == 200 and unpinned.json()["project"]["pinned"] is False

    # 3. Archive & Unarchive (never touches workspace files)
    arch = c.post(f"/v1/projects/{proj_a.id}/archive")
    assert arch.status_code == 200 and arch.json()["project"]["status"] == "archived"
    active_ids = [p["id"] for p in c.get("/v1/projects").json()["projects"]]
    assert proj_a.id not in active_ids
    all_rows = {p["id"]: p for p in c.get("/v1/projects?include_archived=true").json()["projects"]}
    assert all_rows[proj_a.id]["status"] == "archived"
    assert article.read_text(encoding="utf-8") == "# Chapter 1\nPrecious user writing."

    unarch = c.post(f"/v1/projects/{proj_a.id}/unarchive")
    assert unarch.status_code == 200 and unarch.json()["project"]["status"] == "active"
    again_unarch = c.post(f"/v1/projects/{proj_a.id}/unarchive")
    assert again_unarch.status_code == 409 and again_unarch.json()["code"] == "project_not_archived"

    # 4. Workspace reveal launches OS opener with exact folder path
    launched: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: launched.append(list(args)))
    reveal = c.post(f"/v1/projects/{proj_a.id}/workspace/reveal")
    assert reveal.status_code == 200 and reveal.json()["workspace"] == str(ws_a)
    assert launched and str(ws_a) in launched[0]

    # 5. Seed project member session + pending inbox + project-sessions registry entry
    from coworker.sessions import SessionRecord

    member_sid = f"{proj_a.id}#{proj_a.coordinator_agent_id}#conversation"
    m.session_store.save(
        SessionRecord(
            session_id=member_sid,
            workspace=str(ws_a),
            model="synthetic",
            mode="default",
            project_id=proj_a.id,
            project_member_id=proj_a.coordinator_agent_id,
            messages=[{"role": "user", "content": "你好"}],
        ),
        _create_project_member=True,
    )
    m.inbox.add_notification(member_sid, "待处理项目审批", body="确认草稿")
    m.project_session_create(
        proj_a.id, agent_id=proj_a.coordinator_agent_id, viewer="owner", contract="session-contract@1"
    )
    assert m.session_service().store.list_for(proj_a.id)

    # 6. Safe Delete: removes control-plane records, NEVER touches workspace files or resident employees!
    deleted = c.delete(f"/v1/projects/{proj_a.id}")
    assert deleted.status_code == 200
    body = deleted.json()
    assert body["ok"] is True
    assert body["workspace_preserved"] is True
    assert body["workspace"] == str(ws_a)
    assert body["deleted_sessions"] >= 1

    # Control-plane records are gone
    assert not service.store.exists(proj_a.id)
    assert m.session_store.load(member_sid) is None
    assert not m.session_service().store.list_for(proj_a.id)
    assert not any(item.session_id == member_sid and item.state == "pending" for item in m.inbox.list())

    # User workspace & deliverables are 100% preserved byte-for-byte
    assert ws_a.is_dir()
    assert article.read_text(encoding="utf-8") == "# Chapter 1\nPrecious user writing."
    assert nested.read_text(encoding="utf-8") == "Verified deliverable content."

    # Resident employee is 100% preserved
    assert m.employees.get(resident.id) is not None


def test_running_project_refuses_archive_and_delete(setup, tmp_path):
    s = setup
    m = s.manager
    c = client(s)

    ws = tmp_path / "running-ws"
    ws.mkdir()
    service = m.project_service()
    proj = service.start_project("运行中项目", workspace=str(ws))
    task = service.dispatch(proj.id, frm="user", to=proj.coordinator_agent_id, title="正在跑的活")["task"]
    loaded = service.store.get(proj.id)
    loaded.task(task.id).status = TaskStatus.RUNNING.value
    service.store.save(loaded)

    arch = c.post(f"/v1/projects/{proj.id}/archive")
    assert arch.status_code == 409 and arch.json()["code"] == "project_running"

    deleted = c.delete(f"/v1/projects/{proj.id}")
    assert deleted.status_code == 409 and deleted.json()["code"] == "project_running"
    assert service.store.exists(proj.id)


def test_dirty_or_unmerged_worktree_refuses_project_delete(setup, tmp_path):
    s = setup
    m = s.manager
    c = client(s)

    repo = tmp_path / "git-proj"
    _init_git_repo(repo)
    service = m.project_service()
    proj = service.start_project("带隔离区的项目", workspace=str(repo))
    task = service.dispatch(proj.id, frm="user", to=proj.coordinator_agent_id, title="改代码")["task"]

    created = c.post(f"/v1/projects/{proj.id}/tasks/{task.id}/worktree", json={})
    assert created.status_code == 200, created.text
    wt_path = Path(created.json()["worktree"]["path"])
    # Create uncommitted work inside the worktree
    dirty_file = wt_path / "draft.py"
    dirty_file.write_text("print('unsaved work')\n", encoding="utf-8")

    refused = c.delete(f"/v1/projects/{proj.id}")
    assert refused.status_code == 409
    assert refused.json()["code"] == "project_worktree_unmerged"
    assert str(wt_path) in refused.json()["error"]
    assert dirty_file.exists()
    assert service.store.exists(proj.id)


def test_assistant_project_owner_supremacy_and_cross_account_isolation(setup, monkeypatch):
    s = setup
    m = s.manager
    sid = source(s)
    out = admit(s, sid)
    pid = out["project_id"]
    c = client(s)

    # Read workspace of assistant project and plant a deliverable inside `.assistant-projects/<id>`
    detail = c.get(f"/v1/projects/{pid}").json()
    assert detail["ok"] is True
    ws = Path(detail["project"]["workspace"])
    ws.mkdir(parents=True, exist_ok=True)
    deliverable = ws / "verification-report.md"
    deliverable.write_text("# Verification Report\nMust survive project deletion.", encoding="utf-8")

    # 1. Cross-account / unauthenticated callers are STILL blocked (403) on EVERY management route
    for bad_ctx in ("", "wrong"):
        other = TestClient(create_app(m), headers={"X-Assistant-Context": bad_ctx})
        assert other.patch(f"/v1/projects/{pid}", json={"title": "hacked"}).status_code == 403
        assert other.patch(f"/v1/projects/{pid}", json={"pinned": True}).status_code == 403
        assert other.post(f"/v1/projects/{pid}/archive").status_code == 403
        assert other.post(f"/v1/projects/{pid}/unarchive").status_code == 403
        assert other.post(f"/v1/projects/{pid}/workspace/reveal").status_code == 403
        assert other.delete(f"/v1/projects/{pid}").status_code == 403

    # 2. Unconsented generic execution routes remain blocked (403) even for owner
    assert c.post(f"/v1/projects/{pid}/tasks/{out['task_id']}/run", json={}).status_code == 403

    # 3. Authenticated owner CAN take over and organize: rename, pin, archive, unarchive, reveal, delete!
    r_rename = c.patch(f"/v1/projects/{pid}", json={"title": "用户接手后的课程项目"})
    assert r_rename.status_code == 200, r_rename.text
    assert r_rename.json()["project"]["title"] == "用户接手后的课程项目"

    r_pin = c.patch(f"/v1/projects/{pid}", json={"pinned": True})
    assert r_pin.status_code == 200 and r_pin.json()["project"]["pinned"] is True

    r_arch = c.post(f"/v1/projects/{pid}/archive")
    assert r_arch.status_code == 200 and r_arch.json()["project"]["status"] == "archived"

    r_unarch = c.post(f"/v1/projects/{pid}/unarchive")
    assert r_unarch.status_code == 200 and r_unarch.json()["project"]["status"] == "active"

    launched: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: launched.append(list(args)))
    r_reveal = c.post(f"/v1/projects/{pid}/workspace/reveal")
    assert r_reveal.status_code == 200 and r_reveal.json()["workspace"] == str(ws)

    # While an assistant runtime job is active, delete is refused (409 project_running)
    m.assistant_project_runtime.jobs[pid] = SimpleNamespace(coordinating=False)
    try:
        r_busy = c.delete(f"/v1/projects/{pid}")
        assert r_busy.status_code == 409 and r_busy.json()["code"] == "project_running"
    finally:
        m.assistant_project_runtime.jobs.pop(pid, None)

    # Owner deletes the assistant project record
    r_del = c.delete(f"/v1/projects/{pid}")
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["workspace_preserved"] is True

    # Project JSON AND `.assistant-origin` marker are cleanly removed
    store = m.project_service().store
    assert not store.exists(pid)
    assert not store._origin_path(pid).exists()

    # CRITICAL: `.assistant-projects/<id>` deliverables AND Super Assistant main chat stay 100% intact!
    assert deliverable.read_text(encoding="utf-8") == "# Verification Report\nMust survive project deletion."
    assert m.session_store.load(sid) is not None
