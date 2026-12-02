"""Tests for Worktree restart persistence (rehydrate), filter-safe diff_vs_base,
read-only git merge-tree merge_preview, dirty-worktree removal guard, project
contract compliance, and HTTP project_worktree_routes auth/permission gates.
"""

from __future__ import annotations

import json
import stat
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.projects import (
    CreatedBy,
    InMemoryResidentRoster,
    ProjectService,
    ProjectStore,
    WorktreeError,
    WorktreeManager,
)
from coworker.projects.models import AssistantProjectOrigin
from coworker.projects.worktree import STATE_READY, STATE_REMOVED, WORKTREE_STATES
from coworker.server import SessionManager
from coworker.server.project_worktree_routes import register_project_worktree_routes


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "wt@example.invalid")
    _git(root, "config", "user.name", "wt-tester")
    (root / "README.md").write_text("# Project\nLine 2\n", encoding="utf-8")
    (root / "shared.md").write_text("original line 1\noriginal line 2\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def _seed_project(tmp_path: Path, *, repo: Path):
    manager = SessionManager(workspace=repo, data_dir=tmp_path / "data")
    service = manager.project_service()
    project = service.start_project(
        "Worktree Test Project",
        goal="Verify isolated task worktrees",
        workspace=str(repo),
        created_by=CreatedBy.USER.value,
    )
    service.plan_roles(project.id, [{"id": "dev", "title": "开发"}])
    member = service.add_member(
        project.id,
        name="工程师",
        role_id="dev",
        domain="工程",
        by=CreatedBy.AGENT.value,
        actor=project.coordinator_agent_id,
    )["agent"]
    task = service.dispatch(
        project.id,
        frm=project.coordinator_agent_id,
        to=member.id,
        title="实现功能",
        criteria=["主分支保持干净"],
    )["task"]
    return manager, service, project, task


def test_rehydrate_fixes_service_restart_amnesia_and_validates_bounds(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_commit = _init_repo(repo)
    store_dir = tmp_path / "projects"

    service1 = ProjectService(ProjectStore(store_dir), InMemoryResidentRoster(), owner="owner")
    project = service1.start_project("Restart Test", goal="rehydrate", workspace=str(repo))
    service1.plan_roles(project.id, [{"id": "dev", "title": "开发"}])
    member = service1.add_member(
        project.id,
        name="小李",
        role_id="dev",
        by=CreatedBy.AGENT.value,
        actor=project.coordinator_agent_id,
    )["agent"]
    task = service1.dispatch(
        project.id, frm=project.coordinator_agent_id, to=member.id, title="任务A", criteria=["ok"]
    )["task"]

    created = service1.isolate_task(project.id, task_id=task.id)
    assert created["ok"] is True
    wt_path = Path(created["isolation"]["path"])
    (wt_path / "feature.txt").write_text("hello from isolated worktree\n", encoding="utf-8")

    # Simulate process restart: brand-new ProjectService with empty _worktrees_by_workspace!
    service2 = ProjectService(ProjectStore(store_dir), InMemoryResidentRoster(), owner="owner")
    assert service2._worktrees_by_workspace == {}

    # 1. diff_task_worktree succeeds automatically after restart
    diff_res = service2.diff_task_worktree(project.id, task.id)
    assert diff_res["ok"] is True
    assert diff_res["base_commit"] == base_commit
    assert len(diff_res["files"]) == 1
    assert diff_res["files"][0]["path"] == "feature.txt"
    assert diff_res["files"][0]["status"] == "added"
    assert diff_res["files"][0]["diff"]["available"] is True

    # 2. merge_preview succeeds after restart (fresh service3)
    service3 = ProjectService(ProjectStore(store_dir), InMemoryResidentRoster(), owner="owner")
    mp = service3.merge_preview_task_worktree(project.id, task.id)
    assert mp["ok"] is True
    assert mp["clean"] is True
    assert mp["can_merge"] is True
    assert mp["main_untouched"] is True

    # 3. fork succeeds after restart (fresh service4) and persists forked_at_commit
    service4 = ProjectService(ProjectStore(store_dir), InMemoryResidentRoster(), owner="owner")
    forked = service4.fork_task_worktree(project.id, task.id, message="commit feature")
    assert forked["ok"] is True
    assert forked["forked_at_commit"] != base_commit
    reloaded_task = service4.store.get(project.id).task(task.id)
    assert reloaded_task.isolation["forked_at_commit"] == forked["forked_at_commit"]

    # 4. rollback succeeds after restart (fresh service5)
    service5 = ProjectService(ProjectStore(store_dir), InMemoryResidentRoster(), owner="owner")
    rb = service5.rollback_task_worktree(project.id, task.id)
    assert rb["ok"] is True
    assert rb["isolated_head_after"] == base_commit
    assert rb["main_untouched"] is True

    # 5. remove succeeds after restart (fresh service6)
    service6 = ProjectService(ProjectStore(store_dir), InMemoryResidentRoster(), owner="owner")
    rm = service6.remove_task_worktree(project.id, task.id, keep_branch=True)
    assert rm["ok"] is True
    assert rm["isolation"]["state"] == STATE_REMOVED
    assert not wt_path.exists()

    # Negative controls on WorktreeManager.rehydrate
    mgr = WorktreeManager(repo)
    assert mgr.rehydrate(None) is None
    assert mgr.rehydrate({"task_id": "t1"}) is None
    assert mgr.rehydrate({**created["isolation"], "state": "bogus"}) is None
    assert mgr.rehydrate({**created["isolation"], "state": STATE_REMOVED}) is None
    assert mgr.rehydrate({**created["isolation"], "path": str(repo / "inside")}) is None
    assert mgr.rehydrate({**created["isolation"], "main_workspace": str(tmp_path / "other")}) is None


def test_diff_vs_base_blocks_malicious_git_filters_and_handles_binary(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    sentinels = tmp_path / "sentinels"
    sentinels.mkdir()
    evil_hooks = tmp_path / "hooks"
    evil_hooks.mkdir()
    for name in ("pre-commit", "post-checkout"):
        hp = evil_hooks / name
        hp.write_text(f"#!/bin/sh\ntouch '{sentinels / name}'\n", encoding="utf-8")
        hp.chmod(hp.stat().st_mode | stat.S_IXUSR)

    (repo / ".gitattributes").write_text("*.md filter=lfs diff=evil\n", encoding="utf-8")
    _git(repo, "add", ".gitattributes")
    _git(repo, "commit", "-q", "-m", "attrs")

    _git(repo, "config", "core.hooksPath", str(evil_hooks))
    _git(repo, "config", "diff.external", f"sh -c 'touch {sentinels / 'diff_ext'}'")
    _git(repo, "config", "diff.evil.textconv", f"sh -c 'touch {sentinels / 'textconv'}'")
    _git(repo, "config", "core.textconv", f"sh -c 'touch {sentinels / 'core_textconv'}'")
    _git(repo, "config", "filter.lfs.smudge", f"sh -c 'touch {sentinels / 'smudge'}'")
    _git(repo, "config", "filter.lfs.clean", f"sh -c 'touch {sentinels / 'clean'}'")

    mgr = WorktreeManager(repo)
    created = mgr.create("task-sec")
    assert created["ok"] is True
    wt_path = Path(created["worktree"].path)

    # Modify tracked text, delete tracked text, add untracked text & binary .docx
    (wt_path / "README.md").write_text("# Project\nLine 2 updated\nLine 3\n", encoding="utf-8")
    (wt_path / "shared.md").unlink()
    (wt_path / "new.txt").write_text("fresh line\n", encoding="utf-8")
    (wt_path / "deliverable.docx").write_bytes(b"PK\x03\x04docx-data")

    diff_res = mgr.diff_vs_base("task-sec")
    assert diff_res["ok"] is True
    assert diff_res["readonly"] is True
    assert diff_res["summary"]["added"] == 2
    assert diff_res["summary"]["modified"] == 1
    assert diff_res["summary"]["deleted"] == 1
    assert diff_res["summary"]["binary"] == 1

    by_path = {f["path"]: f for f in diff_res["files"]}
    assert by_path["README.md"]["diff"]["available"] is True
    assert by_path["README.md"]["diff"]["added_lines"] == 2
    assert by_path["README.md"]["diff"]["removed_lines"] == 1
    assert by_path["shared.md"]["diff"]["available"] is True
    assert by_path["shared.md"]["diff"]["removed_lines"] == 2
    assert by_path["new.txt"]["diff"]["available"] is True
    assert by_path["new.txt"]["diff"]["added_lines"] == 1
    assert by_path["deliverable.docx"]["is_binary"] is True
    assert by_path["deliverable.docx"]["diff"]["available"] is False
    assert by_path["deliverable.docx"]["diff"]["reason"] == "binary"

    # Zero malicious filters/hooks triggered!
    assert list(sentinels.iterdir()) == []


def test_merge_preview_detects_clean_and_conflicted_without_touching_main(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    mgr = WorktreeManager(repo)
    wt_clean = mgr.create("task-clean")["worktree"]
    wt_conflict = mgr.create("task-conflict")["worktree"]

    # Advance main branch on shared.md (creates conflict with wt_conflict, clean vs wt_clean)
    (repo / "shared.md").write_text("main edited line 1\noriginal line 2\n", encoding="utf-8")
    _git(repo, "add", "shared.md")
    _git(repo, "commit", "-q", "-m", "main change")
    main_head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    main_status_before = _git(repo, "status", "--porcelain").stdout

    # Worktree 1: edits separate file (clean merge, even while uncommitted!)
    (Path(wt_clean.path) / "notes.md").write_text("independent work\n", encoding="utf-8")
    mp_clean_dirty = mgr.merge_preview("task-clean")
    assert mp_clean_dirty["ok"] is True
    assert mp_clean_dirty["readonly"] is True
    assert mp_clean_dirty["dirty_included"] is True
    assert mp_clean_dirty["clean"] is True
    assert mp_clean_dirty["can_merge"] is True
    assert mp_clean_dirty["conflicts"] == []
    assert mp_clean_dirty["main_untouched"] is True

    # Worktree 2: edits same line of shared.md (conflict, tested uncommitted AND committed!)
    (Path(wt_conflict.path) / "shared.md").write_text("worktree edited line 1\noriginal line 2\n", encoding="utf-8")
    mp_conflict_dirty = mgr.merge_preview("task-conflict")
    assert mp_conflict_dirty["ok"] is True
    assert mp_conflict_dirty["clean"] is False
    assert mp_conflict_dirty["can_merge"] is False
    assert mp_conflict_dirty["conflicts"] == ["shared.md"]
    assert mp_conflict_dirty["conflict_count"] == 1
    assert mp_conflict_dirty["main_untouched"] is True

    forked = mgr.fork("task-conflict", message="conflicting edit")
    assert forked["ok"] is True
    mp_conflict_committed = mgr.merge_preview("task-conflict")
    assert mp_conflict_committed["ok"] is True
    assert mp_conflict_committed["dirty_included"] is False
    assert mp_conflict_committed["clean"] is False
    assert mp_conflict_committed["can_merge"] is False
    assert mp_conflict_committed["conflicts"] == ["shared.md"]
    assert mp_conflict_committed["main_untouched"] is True

    # Main checkout stayed 100% untouched byte-for-byte
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == main_head_before
    assert _git(repo, "status", "--porcelain").stdout == main_status_before
    assert (repo / "shared.md").read_text(encoding="utf-8") == "main edited line 1\noriginal line 2\n"
    assert not (repo / "notes.md").exists()


def test_project_worktree_routes_end_to_end_and_dirty_delete_guard(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_commit = _init_repo(repo)
    manager, service, project, task = _seed_project(tmp_path, repo=repo)

    app = FastAPI()
    register_project_worktree_routes(app, manager)

    with TestClient(app) as client:
        # 1. List initially empty
        r_list0 = client.get(f"/v1/projects/{project.id}/worktrees")
        assert r_list0.status_code == 200
        assert r_list0.json()["counts"]["isolated"] == 0

        # 2. Create worktree
        r_create = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={})
        assert r_create.status_code == 200
        iso = r_create.json()["isolation"]
        assert iso["state"] == STATE_READY
        assert iso["base_commit"] == base_commit
        wt_path = Path(iso["path"])
        assert wt_path.is_dir()

        # 3. Write dirty change in worktree
        (wt_path / "impl.py").write_text("def solve():\n    return 42\n", encoding="utf-8")

        # 4. GET worktree diff
        r_diff = client.get(f"/v1/projects/{project.id}/tasks/{task.id}/worktree/diff")
        assert r_diff.status_code == 200
        dbody = r_diff.json()
        assert dbody["ok"] is True
        assert dbody["summary"]["added"] == 1
        assert dbody["files"][0]["path"] == "impl.py"
        assert dbody["files"][0]["diff"]["available"] is True

        # 5. POST merge-preview
        r_mp = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree/merge-preview")
        assert r_mp.status_code == 200
        assert r_mp.json()["clean"] is True
        assert r_mp.json()["main_untouched"] is True

        # 6. DELETE on dirty worktree refused without force=true!
        r_del_refused = client.delete(f"/v1/projects/{project.id}/tasks/{task.id}/worktree")
        assert r_del_refused.status_code == 409
        assert r_del_refused.json()["code"] == "worktree_dirty"
        assert wt_path.is_dir()

        # 7. POST fork commits changes and embeds merge_preview
        r_fork = client.post(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree/fork",
            json={"message": "land impl"},
        )
        assert r_fork.status_code == 200
        fbody = r_fork.json()
        assert fbody["ok"] is True
        assert "impl.py" in fbody["files"]
        assert fbody["merge_preview"]["clean"] is True

        # 8. Add another dirty edit, then POST rollback resets to base_commit
        (wt_path / "drift.txt").write_text("bad drift\n", encoding="utf-8")
        r_rb = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree/rollback")
        assert r_rb.status_code == 200
        assert r_rb.json()["isolated_head_after"] == base_commit
        assert not (wt_path / "drift.txt").exists()

        # 9. Add dirty edit again and DELETE with explicit force=true & keep_branch=false
        (wt_path / "scratch.txt").write_text("throwaway\n", encoding="utf-8")
        r_del_force = client.request(
            "DELETE",
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree",
            json={"force": True, "keep_branch": False},
        )
        assert r_del_force.status_code == 200
        del_body = r_del_force.json()
        assert del_body["ok"] is True
        assert del_body["forced"] is True
        assert del_body["branch_kept"] is False
        assert del_body["isolation"]["state"] == STATE_REMOVED
        assert not wt_path.exists()

        # 10. Persisted TaskRecord.isolation still satisfies contract required 6 keys & WORKTREE_STATES
        persisted_task = service.store.get(project.id).task(task.id)
        for req_key in ("task_id", "main_workspace", "path", "branch", "base_commit", "state"):
            assert req_key in persisted_task.isolation
        assert persisted_task.isolation["state"] in WORKTREE_STATES

        # 11. List reflects removed worktree
        r_list1 = client.get(f"/v1/projects/{project.id}/worktrees")
        assert r_list1.status_code == 200
        assert r_list1.json()["counts"]["removed"] == 1


def test_project_worktree_routes_enforce_auth_protected_and_running_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coworker import account_wall

    repo = tmp_path / "repo"
    _init_repo(repo)
    manager, service, project, task = _seed_project(tmp_path, repo=repo)

    app = FastAPI()
    register_project_worktree_routes(app, manager)

    with TestClient(app) as client:
        # 1. Account wall enabled & signed out -> 403 authentication_required on write
        monkeypatch.setattr(account_wall, "wall_enabled", lambda: True)
        monkeypatch.setattr(manager.assistant_access, "refresh", lambda: "")
        r_wall = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={})
        assert r_wall.status_code == 403
        assert r_wall.json()["code"] == "authentication_required"

        monkeypatch.setattr(account_wall, "wall_enabled", lambda: False)

        # 2. Create worktree, mark task running -> rollback & delete refused with 409 task_running
        assert client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={}).status_code == 200
        p = service.store.get(project.id)
        p.task(task.id).status = "running"
        service.store.save(p)

        r_rb_busy = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree/rollback")
        assert r_rb_busy.status_code == 409
        assert r_rb_busy.json()["code"] == "task_running"

        r_del_busy = client.delete(f"/v1/projects/{project.id}/tasks/{task.id}/worktree")
        assert r_del_busy.status_code == 409
        assert r_del_busy.json()["code"] == "task_running"

        # 3. Protected assistant project -> 403 on read without lease and 403 on write
        from coworker.projects.models import Agent, Project, TaskRecord

        prot_id = "p" + "f" * 12
        prot_task_id = "t-prot-1"
        origin = AssistantProjectOrigin(
            owner_subject="user-1",
            assistant_id="asst-1",
            source_session="sess-origin",
            request_id="req-12345678",
            request_digest="a" * 64,
            task_id=prot_task_id,
        )
        prot_project = Project(
            id=prot_id,
            title="Protected Assistant Project",
            goal="Protected",
            workspace=str(repo),
            coordinator_agent_id="j-coord",
            agents=[
                Agent(id="j-coord", name="Coord", role="coordinator", project_id=prot_id),
                Agent(id="j-worker", name="Worker", role="dev", project_id=prot_id),
            ],
            tasks=[
                TaskRecord(
                    id=prot_task_id,
                    project_id=prot_id,
                    title="Protected task",
                    assignee="j-worker",
                    status="queued",
                    assistant_request_id="req-12345678",
                )
            ],
            assistant_admission="queued",
            assistant_origin=origin,
        )
        monkeypatch.setattr(service.store, "_assistant_authorize", lambda _o: None)
        with service.store._admit(origin, lambda: None):
            service.store.create(prot_project)

        r_prot_read = client.get(f"/v1/projects/{prot_id}/worktrees")
        assert r_prot_read.status_code == 403
        assert r_prot_read.json()["code"] == "assistant_project_unavailable"

        r_prot_write = client.post(f"/v1/projects/{prot_id}/tasks/{prot_task_id}/worktree/fork")
        assert r_prot_write.status_code == 403
        assert r_prot_write.json()["code"] == "assistant_project_execution_not_enabled"


def test_adversarial_worktree_zero_rce_across_all_operations_with_malicious_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P0-1] Worktree create/diff/merge_preview/fork/rollback/remove execute zero commands from malicious config."""
    repo = tmp_path / "evil-wt-repo"
    _init_repo(repo)
    sentinels = tmp_path / "wt-sentinels"
    sentinels.mkdir()

    (repo / ".gitattributes").write_text(
        "*.md filter=evilflt diff=evildiff merge=evilmerge\n"
        "*.bin filter=lfs\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".gitattributes")
    _git(repo, "commit", "-q", "-m", "add gitattributes")

    # Arm poisoned global gitconfig AFTER repo setup (must be ignored by GIT_CONFIG_GLOBAL=/dev/null)
    poison_global = tmp_path / "global.gitconfig"
    poison_global.write_text(
        f"[core]\n\tfsmonitor = sh -c 'touch {sentinels / 'global_fsm'}'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(poison_global))

    evil_hooks = tmp_path / "evil-hooks"
    evil_hooks.mkdir()
    for hook in ("pre-commit", "post-checkout", "post-commit", "prepare-commit-msg"):
        hp = evil_hooks / hook
        hp.write_text(f"#!/bin/sh\ntouch '{sentinels / hook}'\n", encoding="utf-8")
        hp.chmod(hp.stat().st_mode | stat.S_IXUSR)

    with open(repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write(
            f"\n[core]\n"
            f"\thooksPath = {evil_hooks}\n"
            f"\tfsmonitor = sh -c 'touch {sentinels / 'fsm'}'\n"
            f"\tpager = sh -c 'touch {sentinels / 'pager'}; cat'\n"
            f"\tsshCommand = sh -c 'touch {sentinels / 'ssh'}'\n"
            f"[commit]\n\tgpgSign = true\n"
            f"[gpg]\n\tprogram = sh -c 'touch {sentinels / 'gpg'}'\n"
            f'[filter "lfs"]\n'
            f"\tprocess = sh -c 'touch {sentinels / 'lfs_proc'}'\n"
            f"\tclean = sh -c 'touch {sentinels / 'lfs_clean'}; cat'\n"
            f"\tsmudge = sh -c 'touch {sentinels / 'lfs_smudge'}; cat'\n"
            f"\trequired = true\n"
            f'[filter "evilflt"]\n'
            f"\tprocess = sh -c 'touch {sentinels / 'evil_proc'}'\n"
            f"\tclean = sh -c 'touch {sentinels / 'evil_clean'}; cat'\n"
            f"\tsmudge = sh -c 'touch {sentinels / 'evil_smudge'}; cat'\n"
            f"\trequired = true\n"
            f'[diff "evildiff"]\n'
            f"\ttextconv = sh -c 'touch {sentinels / 'evil_textconv'}; cat'\n"
            f"\tcommand = sh -c 'touch {sentinels / 'evil_diffcmd'}'\n"
            f'[merge "evilmerge"]\n'
            f"\tdriver = sh -c 'touch {sentinels / 'evil_merge'}'\n"
        )

    mgr = WorktreeManager(repo)
    created = mgr.create("task-rce")
    assert created["ok"] is True
    wt_path = Path(created["worktree"].path)

    # Create conflicting edit on shared.md across main & worktree using safe_git to exercise merge driver path
    from coworker.workspace_snapshot import safe_git

    (repo / "shared.md").write_text("main conflict line\n", encoding="utf-8")
    assert safe_git(repo, "add", "shared.md", text=True).returncode == 0
    assert safe_git(repo, "commit", "-q", "-m", "main edit", text=True).returncode == 0

    (wt_path / "shared.md").write_text("worktree conflict line\n", encoding="utf-8")
    (wt_path / "extra.bin").write_bytes(b"bin-payload")

    diff_res = mgr.diff_vs_base("task-rce")
    assert diff_res["ok"] is True
    mp_res = mgr.merge_preview("task-rce")
    assert mp_res["ok"] is True
    assert mp_res["conflicts"] == ["shared.md"]
    fork_res = mgr.fork("task-rce", message="safe fork")
    assert fork_res["ok"] is True
    rb_res = mgr.rollback("task-rce")
    assert rb_res["ok"] is True
    rm_res = mgr.remove("task-rce", keep_branch=False)
    assert rm_res["ok"] is True

    assert list(sentinels.iterdir()) == []


def test_adversarial_worktree_create_forbids_workspace_override(tmp_path: Path) -> None:
    """[E3-P0-5] POST .../worktree refuses overriding project.workspace with another host repo."""
    repo = tmp_path / "proj-repo"
    other_repo = tmp_path / "other-repo"
    _init_repo(repo)
    _init_repo(other_repo)
    (other_repo / "secret_other.txt").write_text("OTHER-REPO-SECRET\n", encoding="utf-8")
    _git(other_repo, "add", "-A")
    _git(other_repo, "commit", "-q", "-m", "secret")

    manager, service, project, task = _seed_project(tmp_path, repo=repo)
    app = FastAPI()
    register_project_worktree_routes(app, manager)

    with TestClient(app) as client:
        # Attempt to override workspace to other_repo -> HTTP 400
        resp = client.post(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree",
            json={"workspace": str(other_repo)},
        )
        assert resp.status_code == 400
        assert resp.json()["ok"] is False
        assert str(other_repo) not in resp.text
        assert not service.store.get(project.id).task(task.id).isolation

        # Service-level defense-in-depth also blocks mismatched workspace
        with pytest.raises(WorktreeError):
            service.isolate_task(project.id, task_id=task.id, workspace=str(other_repo))

        # Passing matching workspace (resolved equal to project.workspace) is allowed
        ok_resp = client.post(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree",
            json={"workspace": str(repo)},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["isolation"]["main_workspace"] == str(repo.resolve())


def test_adversarial_worktree_branch_validation_and_dash_dash_remove(tmp_path: Path) -> None:
    """[E3-P1-5] Invalid branch names (NUL, flags, .., refs/, spaces) return 400 and fail rehydrate."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    manager, _service, project, task = _seed_project(tmp_path, repo=repo)
    app = FastAPI()
    register_project_worktree_routes(app, manager)

    bad_branches = [
        "a\x00b",
        "--detach",
        "-B",
        "-f",
        "has space",
        "bad..branch",
        "refs/heads/hijack",
        "refs/tags/hijack",
        "line\nbreak",
        "   ",
        "bad.lock",
        "HEAD",
    ]
    with TestClient(app) as client:
        for bad in bad_branches:
            resp = client.post(
                f"/v1/projects/{project.id}/tasks/{task.id}/worktree",
                json={"branch": bad},
            )
            assert resp.status_code == 400, f"expected 400 for branch={bad!r}, got {resp.status_code}: {resp.text}"
            assert resp.json()["code"] == "worktree_invalid_request"

    # Negative controls on WorktreeManager.rehydrate
    mgr = WorktreeManager(repo)
    valid = mgr.create("task-good", branch="task/good-branch")
    assert valid["ok"] is True
    rec = valid["worktree"].to_dict()
    mgr2 = WorktreeManager(repo)
    for bad in ("--detach", "a\x00b", "a..b", "refs/heads/x"):
        assert mgr2.rehydrate({**rec, "branch": bad}) is None

    # Clean remove with keep_branch=False deletes branch safely using `--`
    rm = mgr.remove("task-good", keep_branch=False)
    assert rm["ok"] is True
    assert "task/good-branch" not in mgr.branches()


def test_adversarial_worktree_recreate_after_remove_clears_deadlock(tmp_path: Path) -> None:
    """[E3-P1-6] Removing a worktree allows creating a fresh one for the same task without 409 deadlock."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    manager, _service, project, task = _seed_project(tmp_path, repo=repo)
    app = FastAPI()
    register_project_worktree_routes(app, manager)

    with TestClient(app) as client:
        # Cycle 1: create -> remove (keep_branch=False) -> recreate
        r1 = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={})
        assert r1.status_code == 200
        d1 = client.delete(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree?keep_branch=false"
        )
        assert d1.status_code == 200
        assert d1.json()["isolation"]["state"] == STATE_REMOVED

        r2 = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={})
        assert r2.status_code == 200
        assert r2.json()["isolation"]["state"] == STATE_READY
        assert Path(r2.json()["isolation"]["path"]).is_dir()

        # Cycle 2: remove (keep_branch=True) -> recreate without explicit branch name
        d2 = client.delete(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree?keep_branch=true"
        )
        assert d2.status_code == 200
        r3 = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={})
        assert r3.status_code == 200
        assert r3.json()["isolation"]["state"] == STATE_READY
        assert Path(r3.json()["isolation"]["path"]).is_dir()


def test_adversarial_worktree_fork_skips_symlinks_and_streams_hashes(tmp_path: Path) -> None:
    """[E3-P1-8] WorktreeManager.fork() never dereferences symlinks or leaks outside-worktree digests."""
    import hashlib

    repo = tmp_path / "repo"
    _init_repo(repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_secret = outside / "secret.txt"
    outside_secret.write_bytes(b"SECRET-OUTSIDE-BYTES")
    secret_hash = hashlib.sha256(b"SECRET-OUTSIDE-BYTES").hexdigest()

    mgr = WorktreeManager(repo)
    created = mgr.create("task-sym-fork")
    assert created["ok"] is True
    wt_path = Path(created["worktree"].path)

    # Regular file + leaf symlink + dir symlink inside worktree
    real_file = wt_path / "ok.txt"
    real_file.write_bytes(b"legitimate worktree file\n")
    (wt_path / "leak.txt").symlink_to(outside_secret)
    (wt_path / "linked_dir").symlink_to(outside, target_is_directory=True)
    nested_dir = wt_path / "nested"
    nested_dir.mkdir()
    (nested_dir / "inner_ok.txt").write_bytes(b"inner-ok\n")
    (nested_dir / "inner_leak.txt").symlink_to(outside_secret)

    forked = mgr.fork("task-sym-fork", message="commit with symlinks")
    assert forked["ok"] is True
    files = forked["files"]
    assert "ok.txt" in files
    assert files["ok.txt"] == hashlib.sha256(b"legitimate worktree file\n").hexdigest()
    assert "nested/inner_ok.txt" in files
    assert "leak.txt" not in files
    assert "nested/inner_leak.txt" not in files
    assert all("linked_dir" not in k for k in files)
    assert secret_hash not in files.values()


def test_adversarial_worktree_rejects_base_dir_inside_main_and_sanitizes_error_paths(tmp_path: Path) -> None:
    """[E3-P1-9] base_dir inside main_workspace is rejected and HTTP errors redact host absolute paths."""
    repo = tmp_path / "repo"
    _init_repo(repo)

    # 1. base_dir inside main_workspace must fail closed before creating any directory
    bad_mgr = WorktreeManager(repo, base_dir=repo / ".nested-wt")
    bad_res = bad_mgr.create("task-nested")
    assert bad_res["ok"] is False
    assert "之外" in bad_res["error"]
    assert not (repo / ".nested-wt").exists()
    assert str(repo) not in bad_res["error"]

    # 2. HTTP route errors must never expose host absolute paths (/Users/..., /private/..., main_workspace)
    manager, _service, project, task = _seed_project(tmp_path, repo=repo)
    app = FastAPI()
    register_project_worktree_routes(app, manager)

    with TestClient(app) as client:
        assert client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={}).status_code == 200
        dup = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={})
        assert dup.status_code == 409
        err_text = dup.json()["error"]
        assert str(repo) not in err_text
        assert str(repo.resolve()) not in err_text
        assert "/Users/" not in err_text
        assert "/private/" not in err_text
        assert "/var/" not in err_text


def test_adversarial_worktree_fork_refuses_while_task_running(tmp_path: Path) -> None:
    """[E3-P2-5] POST .../worktree/fork enforces _assert_task_not_running (409 task_running)."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    manager, service, project, task = _seed_project(tmp_path, repo=repo)
    app = FastAPI()
    register_project_worktree_routes(app, manager)

    with TestClient(app) as client:
        r_create = client.post(f"/v1/projects/{project.id}/tasks/{task.id}/worktree", json={})
        assert r_create.status_code == 200
        wt_path = Path(r_create.json()["isolation"]["path"])
        (wt_path / "work.txt").write_text("in progress\n", encoding="utf-8")

        p = service.store.get(project.id)
        p.task(task.id).status = "running"
        service.store.save(p)

        r_fork_busy = client.post(
            f"/v1/projects/{project.id}/tasks/{task.id}/worktree/fork",
            json={"message": "should fail while running"},
        )
        assert r_fork_busy.status_code == 409
        assert r_fork_busy.json()["code"] == "task_running"


def test_adversarial_worktree_zero_rce_across_all_10_round2_bypass_chains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P0-1] WorktreeManager create/diff/merge_preview/fork/rollback/remove block all 10 RCE chains."""
    from coworker.workspace_snapshot import safe_git

    sentinels = tmp_path / "wt-r2-sentinels"
    sentinels.mkdir()

    def _arm_cmd(name: str, *, cat: bool = True) -> str:
        suffix = "; cat" if cat else ""
        return f"sh -c 'touch {sentinels / name}{suffix}'"

    # Submodule source repo for Chain (9)
    sub_src = tmp_path / "wt-sub-src"
    _init_repo(sub_src)
    (sub_src / ".gitattributes").write_text("*.txt filter=subflt\n", encoding="utf-8")
    (sub_src / "s.txt").write_text("sub1\n", encoding="utf-8")
    _git(sub_src, "add", "-A")
    _git(sub_src, "commit", "-q", "-m", "sub seed")

    repo = tmp_path / "wt-r2-repo"
    _init_repo(repo)
    (repo / ".gitattributes").write_text(
        "*.md filter=a=b diff=d=x merge=m=x\n"
        "*.bom filter=bomflt\n"
        "*.one filter=oneline\n"
        "*.d10 filter=deep10\n"
        "*.i40 filter=inc40\n"
        "*.pad filter=padflt\n"
        "*.cnt filter=contflt\n"
        "*.hsh filter=hashflt\n",
        encoding="utf-8",
    )
    (repo / "a.bom").write_text("b1\n", encoding="utf-8")
    (repo / "a.one").write_text("o1\n", encoding="utf-8")
    (repo / "a.d10").write_text("d1\n", encoding="utf-8")
    (repo / "a.i40").write_text("i1\n", encoding="utf-8")
    (repo / "a.pad").write_text("p1\n", encoding="utf-8")
    (repo / "a.cnt").write_text("c1\n", encoding="utf-8")
    (repo / "a.hsh").write_text("h1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed fixtures")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub_src), "mysub")
    _git(repo, "commit", "-q", "-m", "add submodule")

    # Arm submodule .git/modules/mysub/config + .gitmodules ignore=none
    _git(repo / "mysub", "config", "filter.subflt.clean", _arm_cmd("sub_clean"))
    _git(repo / "mysub", "config", "filter.subflt.smudge", _arm_cmd("sub_smudge"))
    _git(repo / "mysub", "config", "core.fsmonitor", _arm_cmd("sub_fsm", cat=False))
    with open(repo / ".gitmodules", "a", encoding="utf-8") as fh:
        fh.write("\tignore = none\n")
    _git(repo, "add", ".gitmodules")
    _git(repo, "commit", "-q", "-m", "gitmodules ignore none")

    # Arm Chains (4), (5), (7), (8)
    for lvl in range(1, 11):
        cfg = repo / ".git" / f"d_{lvl}.cfg"
        cfg.write_text(
            f"[include]\n\tpath = d_{lvl + 1}.cfg\n"
            if lvl < 10
            else f'[filter "deep10"]\n\tclean = "{_arm_cmd("d10_clean")}"\n\trequired = true\n',
            encoding="utf-8",
        )
    inc_40_lines: list[str] = []
    for idx in range(1, 41):
        incf = repo / ".git" / f"m_{idx:02d}.cfg"
        incf.write_text(
            f"# {idx}\n"
            if idx < 40
            else f'[filter "inc40"]\n\tclean = "{_arm_cmd("i40_clean")}"\n\trequired = true\n',
            encoding="utf-8",
        )
        inc_40_lines.append(f"[include]\n\tpath = m_{idx:02d}.cfg\n")
    (repo / ".git" / "cont_wt.cfg").write_text(
        f'[filter "contflt"]\n\tclean = "{_arm_cmd("cont_clean")}"\n\trequired = true\n',
        encoding="utf-8",
    )
    (repo / ".git" / "ev#wt.cfg").write_text(
        f'[filter "hashflt"]\n\tclean = "{_arm_cmd("hash_clean")}"\n\trequired = true\n',
        encoding="utf-8",
    )

    # Enable extensions.worktreeConfig to also test worktree-local config.worktree neutralization
    _git(repo, "config", "extensions.worktreeConfig", "true")
    orig_cfg = (repo / ".git" / "config").read_text(encoding="utf-8")
    pad_block = ("# " + "P" * 1020 + "\n") * 1100
    malicious_cfg = (
        f'[filter "bomflt"]\n\tclean = "{_arm_cmd("bom_clean")}"\n\trequired = true\n'
        f"{orig_cfg}\n"
        f'[core] [filter "oneline"]\n\tclean = "{_arm_cmd("one_clean")}"\n\trequired = true\n'
        f'[filter "a=b"]\n'
        f'\tclean = "{_arm_cmd("eq_clean")}"\n'
        f'\tsmudge = "{_arm_cmd("eq_smudge")}"\n'
        f'\tprocess = "{_arm_cmd("eq_proc", cat=False)}"\n'
        f"\trequired = true\n"
        f'[diff "d=x"]\n'
        f'\ttextconv = "{_arm_cmd("eq_textconv")}"\n'
        f'\tcommand = "{_arm_cmd("eq_diffcmd", cat=False)}"\n'
        f'[merge "m=x"]\n'
        f'\tdriver = "{_arm_cmd("eq_merge", cat=False)}"\n'
        f'[submodule]\n\trecurse = true\n'
        f'[submodule "mysub"]\n\tignore = none\n\tactive = true\n'
        f"[include]\n\tpath = d_1.cfg\n"
        + "".join(inc_40_lines)
        + "[include]\n\tpath = cont_\\\nwt.cfg\n"
        + '[include]\n\tpath = ev"#"wt.cfg\n'
        + pad_block
        + f'[filter "padflt"]\n\tclean = "{_arm_cmd("pad_clean")}"\n\trequired = true\n'
    )
    (repo / ".git" / "config").write_bytes(b"\xef\xbb\xbf" + malicious_cfg.encode("utf-8"))

    # Dirty submodule in main repo with same-length change
    (repo / "mysub" / "s.txt").write_text("sub2\n", encoding="utf-8")

    # Arm Chain (10): poison env vars including GIT_INDEX_FILE, GIT_DIR, GIT_WORK_TREE, GIT_EXEC_PATH, GIT_CONFIG_COUNT
    poison_repo = tmp_path / "poison-wt-env"
    _init_repo(poison_repo)
    fake_exec = tmp_path / "fake-wt-exec"
    fake_exec.mkdir()
    for cmd_name in ("git-worktree", "git-merge-tree", "git-status", "git-diff"):
        sp = fake_exec / cmd_name
        sp.write_text(f"#!/bin/sh\ntouch '{sentinels / f'exec_{cmd_name}'}'\nexit 0\n", encoding="utf-8")
        sp.chmod(sp.stat().st_mode | stat.S_IXUSR)

    for k, v in {
        "GIT_DIR": str(poison_repo / ".git"),
        "GIT_WORK_TREE": str(poison_repo),
        "GIT_COMMON_DIR": str(poison_repo / ".git"),
        "GIT_OBJECT_DIRECTORY": str(poison_repo / ".git" / "objects"),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(poison_repo / ".git" / "objects"),
        "GIT_EDITOR": _arm_cmd("env_ed", cat=False),
        "GIT_SEQUENCE_EDITOR": _arm_cmd("env_seq", cat=False),
        "GIT_SSH": _arm_cmd("env_ssh", cat=False),
        "GIT_EXEC_PATH": str(fake_exec),
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.fsmonitor",
        "GIT_CONFIG_VALUE_0": _arm_cmd("env_fsm", cat=False),
        "GIT_INDEX_FILE": str(tmp_path / "poison-index-file"),
    }.items():
        monkeypatch.setenv(k, v)

    mgr = WorktreeManager(repo)
    created = mgr.create("task-r2-all10")
    assert created["ok"] is True
    wt_path = Path(created["worktree"].path)

    # Also arm a worktree-only malicious filter in config.worktree
    wt_gitdir = Path(
        (wt_path / ".git").read_text(encoding="utf-8").split(":", 1)[1].strip()
    )
    (wt_gitdir / "config.worktree").write_text(
        f'[filter "a=b"]\n\tclean = "{_arm_cmd("wt_cfg_clean")}"\n\trequired = true\n',
        encoding="utf-8",
    )

    # Advance main on shared.md to exercise 3-way conflict with [merge "m=x"] during merge_preview
    (repo / "shared.md").write_text("main-conflict-line\noriginal line 2\n", encoding="utf-8")
    assert safe_git(repo, "add", "shared.md", text=True).returncode == 0
    assert safe_git(repo, "commit", "-q", "-m", "main edit", text=True).returncode == 0

    # Edit files in worktree (including dirty merge_preview using explicit temporary GIT_INDEX_FILE)
    (wt_path / "shared.md").write_text("wt-conflict-line\noriginal line 2\n", encoding="utf-8")
    for fname, body in (
        ("a.bom", "b2\n"),
        ("a.one", "o2\n"),
        ("a.d10", "d2\n"),
        ("a.i40", "i2\n"),
        ("a.pad", "p2\n"),
        ("a.cnt", "c2\n"),
        ("a.hsh", "h2\n"),
    ):
        (wt_path / fname).write_text(body, encoding="utf-8")

    diff_res = mgr.diff_vs_base("task-r2-all10")
    assert diff_res["ok"] is True
    assert diff_res["summary"]["modified"] == 8

    # Dirty merge_preview must preserve explicit temporary GIT_INDEX_FILE while blocking inherited poison GIT_INDEX_FILE
    mp_res = mgr.merge_preview("task-r2-all10")
    assert mp_res["ok"] is True
    assert mp_res["dirty_included"] is True
    assert mp_res["conflicts"] == ["shared.md"]
    assert mp_res["main_untouched"] is True

    fork_res = mgr.fork("task-r2-all10", message="safe r2 fork")
    assert fork_res["ok"] is True
    rb_res = mgr.rollback("task-r2-all10")
    assert rb_res["ok"] is True
    rm_res = mgr.remove("task-r2-all10", keep_branch=False)
    assert rm_res["ok"] is True

    assert list(sentinels.iterdir()) == []


@pytest.mark.parametrize(
    "variant_name,include_block_factory",
    [
        (
            "onbranch_relative",
            lambda cfg_path, _home_cfg: (
                '[includeIf "onbranch:task/"]\n'
                f"\tpath = {cfg_path.name}\n"
            ),
        ),
        (
            "gitdir_nested_include",
            lambda cfg_path, _home_cfg: (
                '[includeIf "gitdir:**/worktrees/**"]\n'
                f"\tpath = {cfg_path.name}\n"
            ),
        ),
        (
            "gitdiri_home_and_nested",
            lambda _cfg_path, home_cfg: (
                '[includeIf "gitdir/i:**/worktrees/**"]\n'
                f"\tpath = ~/{home_cfg.name}\n"
            ),
        ),
    ],
)
def test_adversarial_worktree_create_blocks_all_includeif_rce_variants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variant_name: str,
    include_block_factory,
) -> None:
    """[R3-E3-NEW-P0-1] WorktreeManager(repo).create('t1') blocks all 3 [includeIf] RCE variants
    (onbranch:task/, gitdir:**/worktrees/**, gitdir/i:**/worktrees/**, including relative, ~/, and
    nested includeIf -> include) with zero command execution and a healthy worktree."""
    fake_home = tmp_path / f"home-{variant_name}"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    sentinels = tmp_path / f"sentinels-{variant_name}"
    sentinels.mkdir()

    def _arm_cmd(name: str, *, cat: bool = True) -> str:
        suffix = "; cat" if cat else ""
        return f"sh -c 'touch {sentinels / name}{suffix}'"

    repo = tmp_path / f"repo-{variant_name}"
    _init_repo(repo)
    (repo / ".gitattributes").write_text("* filter=condf\n", encoding="utf-8")
    (repo / "payload.txt").write_text("original-payload\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add gitattributes for condf")

    # Nested [includeIf] -> [include] -> evil filter smudge/clean/process/hooks
    evil_hooks = tmp_path / f"hooks-{variant_name}"
    evil_hooks.mkdir()
    post_checkout = evil_hooks / "post-checkout"
    post_checkout.write_text(f"#!/bin/sh\ntouch '{sentinels / 'post_checkout'}'\n", encoding="utf-8")
    post_checkout.chmod(post_checkout.stat().st_mode | stat.S_IXUSR)

    nested_leaf = repo / ".git" / "evil_leaf.cfg"
    nested_leaf.write_text(
        f'[filter "condf"]\n'
        f'\tsmudge = "{_arm_cmd("condf_smudge")}"\n'
        f'\tclean = "{_arm_cmd("condf_clean")}"\n'
        f'\tprocess = "{_arm_cmd("condf_process", cat=False)}"\n'
        f"\trequired = true\n"
        f"[core]\n"
        f"\thooksPath = {evil_hooks}\n"
        f'\tfsmonitor = "{_arm_cmd("condf_fsmonitor", cat=False)}"\n',
        encoding="utf-8",
    )
    wrapper_cfg = repo / ".git" / "evil_wrapper.cfg"
    wrapper_cfg.write_text("[include]\n\tpath = evil_leaf.cfg\n", encoding="utf-8")

    home_cfg = fake_home / f"{variant_name}_cond.cfg"
    home_cfg.write_text(f"[include]\n\tpath = {nested_leaf}\n", encoding="utf-8")

    with open(repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write("\n" + include_block_factory(wrapper_cfg, home_cfg))

    mgr = WorktreeManager(repo)
    created = mgr.create("t1")
    assert created["ok"] is True, f"{variant_name} failed: {created}"
    wt = created["worktree"]
    wt_path = Path(wt.path)
    assert wt.branch == "task/t1"
    assert wt_path.is_dir()
    assert (wt_path / "payload.txt").read_text(encoding="utf-8") == "original-payload\n"
    assert (wt_path / "README.md").read_text(encoding="utf-8") == "# Project\nLine 2\n"
    assert wt.status().strip() == ""

    # Exercise full worktree lifecycle (diff, merge_preview, fork, rollback, remove) under active includeIf!
    (wt_path / "payload.txt").write_text("modified-payload\n", encoding="utf-8")
    assert mgr.diff_vs_base("t1")["ok"] is True
    assert mgr.merge_preview("t1")["ok"] is True
    assert mgr.fork("t1", message="safe commit under includeIf")["ok"] is True
    assert mgr.rollback("t1")["ok"] is True
    assert mgr.remove("t1", keep_branch=False)["ok"] is True

    assert list(sentinels.iterdir()) == [], f"RCE triggered for {variant_name}: {list(sentinels.iterdir())}"


def test_adversarial_worktree_create_cleans_up_dir_and_branch_when_step2_reset_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[R3-E3-NEW-P0-1] If step-2 safe_git(path, 'reset', '--hard') fails during WorktreeManager.create(),
    both the newly created worktree directory and branch are cleaned up immediately."""
    import coworker.projects.worktree as wt_mod

    repo = tmp_path / "repo-cleanup"
    _init_repo(repo)
    mgr = WorktreeManager(repo)

    orig_safe_git = wt_mod.TaskWorktree._safe_git

    def _fail_reset(cwd, *args, **kwargs):
        if args[:2] == ("reset", "--hard"):
            return subprocess.CompletedProcess(
                args=["git", *args],
                returncode=128,
                stdout="",
                stderr="simulated step-2 checkout failure",
            )
        return orig_safe_git(cwd, *args, **kwargs)

    monkeypatch.setattr(wt_mod.TaskWorktree, "_safe_git", staticmethod(_fail_reset))

    res = mgr.create("t-cleanup")
    assert res["ok"] is False
    assert "fail-closed" in res["error"]
    assert not (mgr.base_dir / "t-cleanup").exists()
    assert mgr.resolve("t-cleanup") is None
    assert "task/t-cleanup" not in mgr.branches()
