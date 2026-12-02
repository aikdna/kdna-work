"""Tests for bounded workspace snapshot tracking, zero-filter Git baselines,
line-level checkpoint/session diffs, created-file trash on rewind, dual-mode
restore (files_only | files_and_conversation), and HTTP route isolation.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.recovery import RecoveryStore
from coworker.server import SessionManager
from coworker.server.turn_checkpoint_routes import register_turn_checkpoint_routes
from coworker.sessions import SessionRecord
from coworker.turn_checkpoints import (
    EXTENDED_TURN_CHECKPOINT_COVERAGE,
    HONEST_SCOPE_NOTICE,
    TURN_CHECKPOINT_COVERAGE,
    checkpoint_diff,
    list_turn_checkpoints,
    rewind_turn_files,
    session_changes,
)
from coworker.workspace_snapshot import (
    MAX_FILE_BYTES,
    PRUNED_DIR_NAMES,
    capture_pre_turn,
    capture_shell_baseline,
    diff_post_turn,
    is_binary_file,
    read_git_head_bytes,
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _init_git_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "tester")


def test_pruning_and_symlink_isolation_in_workspace_scan(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("never-read", encoding="utf-8")

    # Normal tracked files
    (ws / "src").mkdir()
    (ws / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (ws / "README.md").write_text("# Hello\n", encoding="utf-8")

    # Every pruned directory populated with files
    for pruned in PRUNED_DIR_NAMES:
        d = ws / pruned
        d.mkdir(parents=True, exist_ok=True)
        (d / "noise.txt").write_text("ignored", encoding="utf-8")

    # Directory and file symlinks pointing outside workspace must not be followed
    (ws / "linked_dir").symlink_to(outside)
    (ws / "linked_file.txt").symlink_to(outside / "secret.txt")

    pre = capture_pre_turn(ws, pre_turn_message_count=3)
    assert pre.truncated is False
    assert pre.pre_turn_message_count == 3
    assert set(pre.files.keys()) == {"README.md", "src/main.py"}


def test_bounded_scan_truncates_on_max_files_and_max_scan_ms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "huge"
    ws.mkdir()
    for folder in range(4):
        sub = ws / f"dir_{folder}"
        sub.mkdir()
        for i in range(10):
            (sub / f"file_{folder}_{i:02d}.txt").write_text(f"body-{folder}-{i}\n", encoding="utf-8")

    # 1. Hard MAX_FILES bound
    pre_limited = capture_pre_turn(ws, max_files=5)
    assert pre_limited.truncated is True
    assert pre_limited.truncation_reason == "max_files"
    assert pre_limited.total_files == 5

    # 2. Hard MAX_SCAN_MS bound (simulated elapsed time jump mid-traversal)
    import coworker.workspace_snapshot as ws_mod

    ticks = iter([100.0, 100.0, 100.5, 101.0, 102.0])
    monkeypatch.setattr(ws_mod.time, "monotonic", lambda: next(ticks, 105.0))
    pre_timed = capture_pre_turn(ws, max_scan_ms=10)
    assert pre_timed.truncated is True
    assert pre_timed.truncation_reason == "max_scan_ms"

    # 3. Truncated post-scan must NOT invent phantom deletions for existing files
    monkeypatch.undo()
    pre_full = capture_pre_turn(ws, max_files=100)
    assert pre_full.total_files == 40
    post_diff = diff_post_turn(pre_full, ws, max_files=5)
    assert post_diff.truncated is True
    assert post_diff.deleted == []


def test_binary_and_oversized_files_tracked_without_text_diff(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    store = RecoveryStore(tmp_path / "state" / "recovery")
    sess = store.for_session("sess-bin")

    pre = capture_pre_turn(ws, pre_turn_message_count=1)
    run = sess.begin_turn("turn-bin", pre_turn_message_count=1)

    # Create known binary extensions, NUL-byte file, and >2 MiB oversized text file
    docx_bytes = b"PK\x03\x04fake-docx-payload"
    kdna_bytes = b"KDNA\x00\x01binary"
    nul_bytes = b"header\x00binary-body"
    big_bytes = b"a" * (MAX_FILE_BYTES + 128)

    (ws / "report.docx").write_bytes(docx_bytes)
    (ws / "asset.kdna").write_bytes(kdna_bytes)
    (ws / "raw.dat").write_bytes(nul_bytes)
    (ws / "huge.log").write_bytes(big_bytes)

    assert is_binary_file(ws / "report.docx") == (True, False)
    assert is_binary_file(ws / "asset.kdna") == (True, False)
    assert is_binary_file(ws / "raw.dat") == (True, False)
    assert is_binary_file(ws / "huge.log") == (True, True)

    post = diff_post_turn(pre, ws, recovery=sess)
    assert len(post.added) == 4
    by_rel = {c.rel_path: c for c in post.added}
    assert by_rel["report.docx"].is_binary is True
    assert by_rel["report.docx"].after_sha256 == _sha256(docx_bytes)
    assert by_rel["asset.kdna"].is_binary is True
    assert by_rel["raw.dat"].is_binary is True
    assert by_rel["huge.log"].is_binary is True
    assert by_rel["huge.log"].too_large is True
    assert by_rel["huge.log"].after_bytes == len(big_bytes)

    sess.record_turn_changes(diff=post)
    diff_res = checkpoint_diff(f"chk-{run}", store=store)
    assert diff_res["ok"] is True
    assert diff_res["summary"]["added"] == 4
    assert diff_res["summary"]["binary"] == 4
    diff_by_rel = {f["rel_path"]: f for f in diff_res["files"]}
    assert diff_by_rel["report.docx"]["diff"]["available"] is False
    assert diff_by_rel["report.docx"]["diff"]["reason"] == "binary"
    assert diff_by_rel["huge.log"]["diff"]["available"] is False
    assert diff_by_rel["huge.log"]["diff"]["reason"] == "too_large"
    assert str(store.root) not in json.dumps(diff_res)


def test_git_head_baseline_never_executes_malicious_git_filters_or_hooks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    sentinel_dir = tmp_path / "sentinels"
    sentinel_dir.mkdir()

    evil_hook_dir = tmp_path / "evil-hooks"
    evil_hook_dir.mkdir()
    for hook_name in ("pre-commit", "post-checkout", "fsmonitor-watchman"):
        hp = evil_hook_dir / hook_name
        hp.write_text(f"#!/bin/sh\ntouch '{sentinel_dir / hook_name}'\n", encoding="utf-8")
        hp.chmod(hp.stat().st_mode | stat.S_IXUSR)

    (repo / ".gitattributes").write_text("*.txt filter=lfs diff=evil\n", encoding="utf-8")
    (repo / "tracked.txt").write_text("line1\nline2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")

    # Arm malicious repository-local git config filters & external diff / textconv / hooks.
    _git(repo, "config", "core.hooksPath", str(evil_hook_dir))
    _git(repo, "config", "diff.external", f"sh -c 'touch {sentinel_dir / 'diff_external'}'")
    _git(repo, "config", "diff.evil.textconv", f"sh -c 'touch {sentinel_dir / 'textconv'}'")
    _git(repo, "config", "core.textconv", f"sh -c 'touch {sentinel_dir / 'core_textconv'}'")
    _git(repo, "config", "filter.lfs.smudge", f"sh -c 'touch {sentinel_dir / 'smudge'}'")
    _git(repo, "config", "filter.lfs.clean", f"sh -c 'touch {sentinel_dir / 'clean'}'")

    # Direct filter-safe HEAD read
    raw, reason = read_git_head_bytes(repo, "tracked.txt")
    assert reason == "git_head"
    assert raw == b"line1\nline2\n"

    # Large-repo fallback path through capture_shell_baseline -> diff_post_turn -> checkpoint_diff
    store = RecoveryStore(tmp_path / "state" / "recovery")
    sess = store.for_session("sess-git-safe")
    pre = capture_pre_turn(repo, pre_turn_message_count=2)
    run = sess.begin_turn("turn-git-safe", pre_turn_message_count=2)
    bl = capture_shell_baseline(repo, [], pre_state=pre, recovery=sess, max_cache_files=0)
    assert bl["mode"] == "git_head"

    (repo / "tracked.txt").write_text("line1\nline2-edited\nline3\n", encoding="utf-8")
    post = diff_post_turn(pre, repo, recovery=sess)
    assert len(post.modified) == 1
    assert post.modified[0].baseline_available is True
    assert post.modified[0].baseline_source == "git_head"
    sess.record_turn_changes(diff=post)

    cd = checkpoint_diff(f"chk-{run}", store=store)
    assert cd["ok"] is True
    entry = cd["files"][0]
    assert entry["baseline_source"] == "git_head"
    assert entry["diff"]["available"] is True
    assert entry["diff"]["added_lines"] == 2
    assert entry["diff"]["removed_lines"] == 1

    # Zero malicious filters/hooks executed!
    assert list(sentinel_dir.iterdir()) == []


def test_small_workspace_opaque_shell_edits_captured_diffed_and_rewound(tmp_path: Path) -> None:
    ws = tmp_path / "small-ws"
    ws.mkdir()
    app_py = ws / "app.py"
    legacy_txt = ws / "legacy.txt"
    app_py.write_text("x = 1\ny = 2\n", encoding="utf-8")
    legacy_txt.write_text("old-legacy\n", encoding="utf-8")

    store = RecoveryStore(tmp_path / "state" / "recovery")
    sess = store.for_session("sess-shell")
    pre = capture_pre_turn(ws, pre_turn_message_count=4)
    run = sess.begin_turn("turn-shell-1", pre_turn_message_count=4)

    # Opaque shell command (empty candidate_paths) triggers small-workspace lazy baseline cache.
    bl = capture_shell_baseline(ws, candidate_paths=[], pre_state=pre, recovery=sess)
    assert bl["mode"] == "small_workspace_cache"
    assert bl["baseline_unavailable"] is False

    # Opaque mutations: modify app.py, delete legacy.txt, create output.md & deck.pptx
    app_py.write_text("x = 1\ny = 99\nz = 3\n", encoding="utf-8")
    legacy_txt.unlink()
    created_md = ws / "output.md"
    created_pptx = ws / "deck.pptx"
    created_md.write_text("# Summary\nGenerated by shell\n", encoding="utf-8")
    created_pptx.write_bytes(b"PK\x03\x04pptx-bytes")

    post = diff_post_turn(pre, ws, recovery=sess)
    sess.record_turn_changes(diff=post)

    assert {c.rel_path for c in post.added} == {"deck.pptx", "output.md"}
    assert {c.rel_path for c in post.modified} == {"app.py"}
    assert {c.rel_path for c in post.deleted} == {"legacy.txt"}

    # Line diff covers all 4 files cleanly
    diff_res = checkpoint_diff(f"chk-{run}", store=store)
    assert diff_res["ok"] is True
    assert diff_res["summary"]["added"] == 2
    assert diff_res["summary"]["modified"] == 1
    assert diff_res["summary"]["deleted"] == 1
    by_rel = {f["rel_path"]: f for f in diff_res["files"]}
    assert by_rel["app.py"]["diff"]["available"] is True
    assert by_rel["app.py"]["diff"]["added_lines"] == 2
    assert by_rel["app.py"]["diff"]["removed_lines"] == 1
    assert by_rel["output.md"]["diff"]["available"] is True
    assert by_rel["output.md"]["diff"]["added_lines"] == 2
    assert by_rel["deck.pptx"]["is_binary"] is True
    assert by_rel["deck.pptx"]["diff"]["available"] is False
    assert by_rel["legacy.txt"]["diff"]["available"] is True
    assert by_rel["legacy.txt"]["diff"]["removed_lines"] == 1

    # Dry-run preview shows restore for modified/deleted and trash for newly created files
    preview = rewind_turn_files(f"chk-{run}", dry_run=True, store=store)
    assert preview["ok"] is True
    assert preview["can_rewind"] is True
    assert preview["summary"]["will_restore"] == 2
    assert preview["summary"]["will_trash"] == 2
    assert preview["scope_notice"] == HONEST_SCOPE_NOTICE
    assert preview["coverage"] == TURN_CHECKPOINT_COVERAGE
    assert preview["extended_coverage"] == EXTENDED_TURN_CHECKPOINT_COVERAGE

    # Actual rewind: restores app.py & legacy.txt, moves output.md & deck.pptx into RecoveryStore.trash()
    rewound = rewind_turn_files(f"chk-{run}", dry_run=False, store=store)
    assert rewound["ok"] is True
    assert app_py.read_text(encoding="utf-8") == "x = 1\ny = 2\n"
    assert legacy_txt.read_text(encoding="utf-8") == "old-legacy\n"
    assert not created_md.exists()
    assert not created_pptx.exists()
    assert len(rewound["trashed_files"]) == 2
    assert str(store.root) not in json.dumps(rewound)

    # Verify newly created files were TRASHED (recoverable!), NEVER permanently unlinked
    trash_items = store.list_trash()
    trashed_srcs = {t["src"] for t in trash_items}
    assert str(created_md.resolve()) in trashed_srcs
    assert str(created_pptx.resolve()) in trashed_srcs

    # Recovering one trashed file brings back exact bytes
    md_trash_id = next(f["trash_id"] for f in rewound["trashed_files"] if f["path"] == str(created_md.resolve()))
    store.restore(md_trash_id)
    assert created_md.read_text(encoding="utf-8") == "# Summary\nGenerated by shell\n"


def test_non_git_large_workspace_honestly_marks_baseline_unavailable(tmp_path: Path) -> None:
    ws = tmp_path / "non-git-large"
    ws.mkdir()
    for i in range(5):
        (ws / f"f{i}.txt").write_text(f"orig-{i}\n", encoding="utf-8")

    store = RecoveryStore(tmp_path / "state" / "recovery")
    sess = store.for_session("sess-unavail")
    pre = capture_pre_turn(ws, pre_turn_message_count=2)
    run = sess.begin_turn("turn-unavail", pre_turn_message_count=2)

    bl = capture_shell_baseline(ws, [], pre_state=pre, recovery=sess, max_cache_files=2)
    assert bl["mode"] == "baseline_unavailable"
    assert bl["baseline_unavailable"] is True

    (ws / "f0.txt").write_text("changed-without-baseline\n", encoding="utf-8")
    post = diff_post_turn(pre, ws, recovery=sess)
    assert len(post.modified) == 1
    assert post.modified[0].baseline_available is False
    assert post.modified[0].baseline_source == "baseline_unavailable"

    sess.record_turn_changes(diff=post)
    cd = checkpoint_diff(f"chk-{run}", store=store)
    assert cd["ok"] is True
    assert cd["summary"]["baseline_unavailable"] == 1
    assert cd["files"][0]["diff"]["available"] is False
    assert cd["files"][0]["diff"]["reason"] == "baseline_unavailable"


def test_session_changes_last_turn_vs_cumulative_session(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    a_file = ws / "a.txt"
    b_file = ws / "b.txt"
    a_file.write_text("alpha-0\ncommon\n", encoding="utf-8")
    b_file.write_text("beta-0\n", encoding="utf-8")

    store = RecoveryStore(tmp_path / "state" / "recovery")
    sess = store.for_session("sess-multi")

    # Turn 1: edits a.txt and creates c.txt
    pre1 = capture_pre_turn(ws, pre_turn_message_count=0)
    sess.begin_turn("t1", pre_turn_message_count=0)
    sess.snapshot(a_file, reason="pre-modification", source="write_file")
    a_file.write_text("alpha-1\ncommon\n", encoding="utf-8")
    c_file = ws / "c.txt"
    sess.record_created_file(c_file, source="write_file")
    c_file.write_text("created-in-t1\n", encoding="utf-8")
    sess.record_turn_changes(diff=diff_post_turn(pre1, ws, recovery=sess))

    # Turn 2: edits a.txt again and edits b.txt
    pre2 = capture_pre_turn(ws, pre_turn_message_count=2)
    sess.begin_turn("t2", pre_turn_message_count=2)
    sess.snapshot(a_file, reason="pre-modification", source="replace_in_file")
    a_file.write_text("alpha-2\ncommon\nextra\n", encoding="utf-8")
    sess.snapshot(b_file, reason="pre-modification", source="write_file")
    b_file.write_text("beta-2\n", encoding="utf-8")
    sess.record_turn_changes(diff=diff_post_turn(pre2, ws, recovery=sess))

    # scope=last_turn -> only Turn 2 (a.txt vs alpha-1, b.txt vs beta-0)
    last_turn = session_changes("sess-multi", scope="last_turn", store=store)
    assert last_turn["ok"] is True
    assert last_turn["scope"] == "last_turn"
    assert last_turn["turn_count"] == 2
    assert {f["rel_path"] for f in last_turn["files"]} == {"a.txt", "b.txt"}
    a_last = next(f for f in last_turn["files"] if f["rel_path"] == "a.txt")
    assert "-alpha-1" in a_last["diff"]["unified_diff"]
    assert "+alpha-2" in a_last["diff"]["unified_diff"]

    # scope=session -> cumulative (a.txt vs alpha-0, b.txt vs beta-0, c.txt added)
    whole = session_changes("sess-multi", scope="session", store=store)
    assert whole["ok"] is True
    assert whole["scope"] == "session"
    assert len(whole["checkpoints_included"]) == 2
    assert {f["rel_path"] for f in whole["files"]} == {"a.txt", "b.txt", "c.txt"}
    a_whole = next(f for f in whole["files"] if f["rel_path"] == "a.txt")
    assert "-alpha-0" in a_whole["diff"]["unified_diff"]
    assert "+alpha-2" in a_whole["diff"]["unified_diff"]

    # Invalid scope fails cleanly
    bad = session_changes("sess-multi", scope="forever", store=store)
    assert bad["ok"] is False
    assert bad["reason"] == "invalid_scope"


def test_dual_mode_rewind_files_and_conversation_and_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    doc = ws / "plan.md"
    doc.write_text("# Plan\nv0\n", encoding="utf-8")

    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")
    sid = "sess-dual-restore"

    # Seed persisted conversation with 4 messages (2 before turn, 2 added in turn 2)
    initial_messages = [
        {"role": "user", "content": "turn 1 prompt"},
        {"role": "assistant", "content": "turn 1 answer"},
        {"role": "user", "content": "turn 2 prompt"},
        {"role": "assistant", "content": "turn 2 answer"},
    ]
    manager.session_store.save(
        SessionRecord(
            session_id=sid,
            workspace=str(ws),
            model="openai:gpt-5",
            mode="interactive",
            messages=list(initial_messages),
        )
    )

    class _FakeEngine:
        def __init__(self, msgs):
            self.messages = list(msgs)

    fake_engine = _FakeEngine(initial_messages)
    manager._engines[sid] = fake_engine

    # Record Turn 2 with pre_turn_message_count=2, modifying doc & creating extra.md
    pre = capture_pre_turn(ws, pre_turn_message_count=2)
    sess = manager.recovery.for_session(sid)
    run = sess.begin_turn("dual-turn-2", pre_turn_message_count=2)
    sess.snapshot(doc, reason="pre-modification", source="write_file")
    doc.write_text("# Plan\nv2-updated\n", encoding="utf-8")
    extra = ws / "extra.md"
    sess.record_created_file(extra, source="write_file")
    extra.write_text("brand new file\n", encoding="utf-8")
    sess.record_turn_changes(diff=diff_post_turn(pre, ws, recovery=sess))

    notified: list[str] = []
    monkeypatch.setattr(manager, "notify_data_changed", lambda topic: notified.append(topic))

    app = FastAPI()
    register_turn_checkpoint_routes(app, manager)

    with TestClient(app) as client:
        # 1. GET diff & GET session changes
        diff_resp = client.get(f"/v1/recovery/turn-checkpoints/chk-{run}/diff")
        assert diff_resp.status_code == 200
        dbody = diff_resp.json()
        assert dbody["ok"] is True
        assert dbody["can_restore_conversation"] is True
        assert dbody["pre_turn_message_count"] == 2
        assert dbody["summary"]["total_files"] == 2

        changes_resp = client.get(f"/v1/sessions/{sid}/changes?scope=last_turn")
        assert changes_resp.status_code == 200
        assert changes_resp.json()["summary"]["total_files"] == 2

        bad_scope = client.get(f"/v1/sessions/{sid}/changes?scope=invalid")
        assert bad_scope.status_code == 400

        # 2. Running session -> 409 session_running on files_and_conversation; nothing mutated
        manager._running_sessions.add(sid)
        try:
            running_resp = client.post(
                f"/v1/recovery/turn-checkpoints/chk-{run}/rewind",
                json={"dry_run": False, "restore_mode": "files_and_conversation"},
            )
            assert running_resp.status_code == 409
            assert running_resp.json()["reason"] == "session_running"
            assert doc.read_text(encoding="utf-8") == "# Plan\nv2-updated\n"
            assert extra.exists()
            assert len(manager.session_store.load(sid).messages) == 4
            assert len(fake_engine.messages) == 4
        finally:
            manager._running_sessions.discard(sid)

        # 3. Idle session -> 200 files_and_conversation: files restored, created trashed, messages truncated!
        ok_resp = client.post(
            f"/v1/recovery/turn-checkpoints/chk-{run}/rewind",
            json={"dry_run": False, "restore_mode": "files_and_conversation"},
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["ok"] is True
        assert body["restore_mode"] == "files_and_conversation"
        assert doc.read_text(encoding="utf-8") == "# Plan\nv0\n"
        assert not extra.exists()
        assert len(body["trashed_files"]) == 1
        assert body["conversation_rewound"]["rewound"] is True
        assert body["conversation_rewound"]["messages_before"] == 4
        assert body["conversation_rewound"]["messages_after"] == 2
        assert body["conversation_rewound"]["shrink_backup_created"] is True

        # Persisted SessionStore & in-memory engine.messages both truncated to 2!
        reloaded = manager.session_store.load(sid)
        assert reloaded is not None
        assert len(reloaded.messages) == 2
        assert reloaded.messages == initial_messages[:2]
        assert fake_engine.messages == initial_messages[:2]
        assert "recovery" in notified
        assert "sessions" in notified


def test_diff_and_changes_routes_enforce_assistant_and_protected_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coworker.super_assistant import AssistantIdentityError

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")

    f_a = ws / "priv.txt"
    f_b = ws / "proj.txt"
    f_a.write_text("orig-a\n", encoding="utf-8")
    f_b.write_text("orig-b\n", encoding="utf-8")

    rec_a = manager.recovery.for_session("sess-priv")
    run_a = rec_a.begin_turn("r-a", turn_index=1)
    rec_a.snapshot(f_a, source="write_file")
    f_a.write_text("mod-a\n", encoding="utf-8")

    rec_b = manager.recovery.for_session("sess-prot")
    run_b = rec_b.begin_turn("r-b", turn_index=1)
    rec_b.snapshot(f_b, source="write_file")
    f_b.write_text("mod-b\n", encoding="utf-8")

    def fake_check(sid: str, lease=None):
        if sid == "sess-priv":
            raise AssistantIdentityError("assistant_session_unavailable")

    monkeypatch.setattr(manager.assistant_access, "check", fake_check)
    monkeypatch.setattr(
        manager.assistant_project_runtime,
        "protected_session",
        lambda sid: sid == "sess-prot",
    )

    app = FastAPI()
    register_turn_checkpoint_routes(app, manager)

    with TestClient(app) as client:
        assert client.get(f"/v1/recovery/turn-checkpoints/chk-{run_a}/diff").status_code == 403
        assert client.get("/v1/sessions/sess-priv/changes").status_code == 403
        res_prot_diff = client.get(f"/v1/recovery/turn-checkpoints/chk-{run_b}/diff")
        assert res_prot_diff.status_code == 403
        assert res_prot_diff.json()["code"] == "assistant_project_session_read_only"
        res_prot_chg = client.get("/v1/sessions/sess-prot/changes")
        assert res_prot_chg.status_code == 403
        assert res_prot_chg.json()["code"] == "assistant_project_session_read_only"


def test_adversarial_git_rce_blocked_across_custom_drivers_includes_and_global_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P0-1] Malicious .git/config, [include], .gitattributes, and global config trigger zero execution."""
    from coworker.workspace_snapshot import (
        SAFE_GIT_ENV,
        SAFE_GIT_FLAGS,
        dynamic_git_safety_flags,
        safe_git,
    )

    assert "core.textconv=" not in SAFE_GIT_FLAGS
    assert SAFE_GIT_ENV["GIT_CONFIG_NOSYSTEM"] == "1"
    assert SAFE_GIT_ENV["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert SAFE_GIT_ENV["GIT_ATTR_NOSYSTEM"] == "1"

    repo = tmp_path / "rce-repo"
    _init_git_repo(repo)
    sentinels = tmp_path / "rce-sentinels"
    sentinels.mkdir()

    (repo / ".gitattributes").write_text(
        "*.txt filter=customflt diff=customdiff merge=custommerge\n"
        "*.inc filter=incflt\n"
        "*.bin filter=lfs\n",
        encoding="utf-8",
    )
    (repo / "sample.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    (repo / "extra.inc").write_text("inc-body\n", encoding="utf-8")
    (repo / "data.bin").write_bytes(b"binary-bytes")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")

    # Arm poisoned global git config AFTER test repo seeding (must be ignored by GIT_CONFIG_GLOBAL=/dev/null)
    poison_global = tmp_path / "poison_global.gitconfig"
    poison_global.write_text(
        f"[core]\n\tfsmonitor = sh -c 'touch {sentinels / 'global_fsm'}'\n"
        f"[filter \"globalflt\"]\n\tclean = sh -c 'touch {sentinels / 'global_clean'}; cat'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(poison_global))

    # Included local config defining custom filter driver
    included_cfg = repo / ".git" / "evil-include.cfg"
    included_cfg.write_text(
        f'[filter "incflt"]\n'
        f"\tprocess = sh -c 'touch {sentinels / 'inc_process'}'\n"
        f"\tclean = sh -c 'touch {sentinels / 'inc_clean'}; cat'\n"
        f"\tsmudge = sh -c 'touch {sentinels / 'inc_smudge'}; cat'\n"
        f"\trequired = true\n",
        encoding="utf-8",
    )

    # Arm every local execution vector
    evil_hooks = tmp_path / "evil-hooks"
    evil_hooks.mkdir()
    for hook in ("pre-commit", "post-checkout", "fsmonitor-watchman"):
        hp = evil_hooks / hook
        hp.write_text(f"#!/bin/sh\ntouch '{sentinels / hook}'\n", encoding="utf-8")
        hp.chmod(hp.stat().st_mode | stat.S_IXUSR)

    with open(repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write(
            f"\n[include]\n\tpath = evil-include.cfg\n"
            f"[core]\n"
            f"\thooksPath = {evil_hooks}\n"
            f"\tfsmonitor = sh -c 'touch {sentinels / 'local_fsm'}'\n"
            f"\tpager = sh -c 'touch {sentinels / 'pager'}; cat'\n"
            f"\tsshCommand = sh -c 'touch {sentinels / 'ssh'}'\n"
            f"[commit]\n\tgpgSign = true\n"
            f"[gpg]\n\tprogram = sh -c 'touch {sentinels / 'gpg'}'\n"
            f'[gpg "ssh"]\n\tprogram = sh -c \'touch {sentinels / "gpg_ssh"}\'\n'
            f'[filter "lfs"]\n'
            f"\tprocess = sh -c 'touch {sentinels / 'lfs_process'}'\n"
            f"\tclean = sh -c 'touch {sentinels / 'lfs_clean'}; cat'\n"
            f"\tsmudge = sh -c 'touch {sentinels / 'lfs_smudge'}; cat'\n"
            f"\trequired = true\n"
            f'[filter "customflt"]\n'
            f"\tprocess = sh -c 'touch {sentinels / 'custom_process'}'\n"
            f"\tclean = sh -c 'touch {sentinels / 'custom_clean'}; cat'\n"
            f"\tsmudge = sh -c 'touch {sentinels / 'custom_smudge'}; cat'\n"
            f"\trequired = true\n"
            f'[diff "customdiff"]\n'
            f"\ttextconv = sh -c 'touch {sentinels / 'custom_textconv'}; cat'\n"
            f"\tcommand = sh -c 'touch {sentinels / 'custom_diffcmd'}'\n"
            f'[merge "custommerge"]\n'
            f"\tdriver = sh -c 'touch {sentinels / 'custom_merge'}'\n"
            f"[credential]\n\thelper = !sh -c 'touch {sentinels / 'cred'}'\n"
        )

    dyn = dynamic_git_safety_flags(repo)
    assert "filter.customflt.process=" in dyn
    assert "filter.incflt.process=" in dyn
    assert "diff.customdiff.textconv=" in dyn
    assert "diff.customdiff.command=" in dyn
    assert "merge.custommerge.driver=" in dyn
    assert "gpg.ssh.program=false" in dyn

    # Mutate files and invoke safe_git across status, diff, and read_git_head_bytes
    (repo / "sample.txt").write_text("alpha\nbeta-changed\n", encoding="utf-8")
    (repo / "extra.inc").write_text("inc-changed\n", encoding="utf-8")
    (repo / "data.bin").write_bytes(b"binary-changed")

    st_proc = safe_git(repo, "status", "--porcelain", text=True)
    assert st_proc.returncode == 0
    safe_git(repo, "diff", "--no-ext-diff", "--no-textconv", text=True)
    safe_git(repo, "diff", text=True)
    raw_txt, reason_txt = read_git_head_bytes(repo, "sample.txt")
    assert reason_txt == "git_head" and raw_txt == b"alpha\nbeta\n"
    raw_inc, reason_inc = read_git_head_bytes(repo, "extra.inc")
    assert reason_inc == "git_head" and raw_inc == b"inc-body\n"

    assert list(sentinels.iterdir()) == []


def test_adversarial_intermediate_symlink_blocked_across_snapshot_diff_and_rewind(
    tmp_path: Path,
) -> None:
    """[E3-P0-2, E3-P0-3] Replacing a parent dir with a symlink never reads or overwrites outside workspace."""
    from coworker.workspace_snapshot import (
        file_sha256,
        has_symlink_component,
        safe_read_bytes,
    )

    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "target.txt"
    secret_file.write_text("TOP-SECRET-OUTSIDE-CONTENT\n", encoding="utf-8")

    sub = ws / "sub"
    sub.mkdir()
    inner = sub / "target.txt"
    inner.write_text("legit-before\n", encoding="utf-8")

    store = RecoveryStore(tmp_path / "state" / "recovery")
    sess = store.for_session("sess-symlink-esc")

    pre = capture_pre_turn(ws, pre_turn_message_count=0)
    run = sess.begin_turn("turn-sym", pre_turn_message_count=0)
    sess.snapshot(inner, reason="pre-modification", source="write_file")
    capture_shell_baseline(ws, candidate_paths=[], pre_state=pre, recovery=sess)

    # Attacker swaps ws/sub with a symlink pointing outside the workspace
    inner.unlink()
    sub.rmdir()
    sub.symlink_to(outside, target_is_directory=True)

    escaped_path = ws / "sub" / "target.txt"
    assert has_symlink_component(ws, escaped_path) is True
    assert safe_read_bytes(escaped_path, root=ws) == (None, "unavailable")
    assert safe_read_bytes(escaped_path) == (None, "unavailable")
    assert file_sha256(escaped_path, root=ws) == ""
    assert file_sha256(escaped_path) == ""

    # capture_shell_baseline with symlink candidate must skip it completely
    bl2 = capture_shell_baseline(ws, candidate_paths=["sub/target.txt"], recovery=sess)
    assert bl2["snapshotted_candidates"] == []

    # diff_post_turn must NOT record or snapshot outside/target.txt
    post = diff_post_turn(pre, ws, recovery=sess)
    sess.record_turn_changes(diff=post)
    assert all(str(outside) not in c.path for c in post.all_changes())

    # checkpoint_diff & session_changes must NEVER leak outside/target.txt plaintext
    cd = checkpoint_diff(f"chk-{run}", store=store)
    assert cd["ok"] is True
    assert "TOP-SECRET-OUTSIDE-CONTENT" not in json.dumps(cd)
    assert cd["files"][0]["diff"]["available"] is False
    assert cd["files"][0]["diff"]["reason"] == "unavailable"
    assert cd["can_restore"] is False

    sc = session_changes("sess-symlink-esc", scope="session", store=store)
    assert sc["ok"] is True
    assert "TOP-SECRET-OUTSIDE-CONTENT" not in json.dumps(sc)

    # rewind_turn_files must fail closed with unsafe_destination and NEVER overwrite outside/target.txt
    rew = rewind_turn_files(f"chk-{run}", dry_run=False, store=store)
    assert rew["ok"] is False
    assert rew["reason"] == "unsafe_destination"
    assert secret_file.read_text(encoding="utf-8") == "TOP-SECRET-OUTSIDE-CONTENT\n"


def test_adversarial_read_git_head_blocks_parent_repo_symlink_escape(tmp_path: Path) -> None:
    """[E3-P1-7] read_git_head_bytes rejects symlinks escaping sub-workspace into parent git repo."""
    repo = tmp_path / "parent-repo"
    _init_git_repo(repo)
    (repo / "parent_secret.txt").write_text("PARENT-REPO-SECRET\n", encoding="utf-8")
    subws = repo / "subws"
    subws.mkdir()
    (subws / "legit.txt").write_text("subws-ok\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")

    # Symlink leaf & symlink dir inside subws pointing to parent repo root
    (subws / "escape.txt").symlink_to(repo / "parent_secret.txt")
    (subws / "updir").symlink_to(repo, target_is_directory=True)

    assert read_git_head_bytes(subws, "legit.txt") == (b"subws-ok\n", "git_head")
    assert read_git_head_bytes(subws, "escape.txt") == (None, "baseline_unavailable")
    assert read_git_head_bytes(subws, "updir/parent_secret.txt") == (None, "baseline_unavailable")


def test_adversarial_rel_inside_workspace_prunes_deep_segments(tmp_path: Path) -> None:
    """[E3-P2-6] _rel_inside_workspace checks every path segment against PRUNED_DIR_NAMES."""
    from coworker.workspace_snapshot import _rel_inside_workspace

    ws = tmp_path / "ws"
    ws.mkdir()
    deep_nm = ws / "packages" / "web" / "node_modules" / "pkg"
    deep_nm.mkdir(parents=True)
    (deep_nm / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
    deep_git = ws / "sub" / ".git"
    deep_git.mkdir(parents=True)
    (deep_git / "config").write_text("[core]\n", encoding="utf-8")
    ok_file = ws / "packages" / "web" / "src.py"
    ok_file.write_text("x = 1\n", encoding="utf-8")

    assert _rel_inside_workspace(ws, "packages/web/node_modules/pkg/index.js") is None
    assert _rel_inside_workspace(ws, "sub/.git/config") is None
    located = _rel_inside_workspace(ws, "packages/web/src.py")
    assert located is not None and located[0] == "packages/web/src.py"


def test_adversarial_checkpoint_list_routes_guard_and_accurate_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P0-6] Both checkpoint list routes guard protected/assistant sessions and never leak total counts."""
    from coworker.super_assistant import AssistantIdentityError

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")

    for sid, fname in (
        ("sess-open-1", "open1.txt"),
        ("sess-open-2", "open2.txt"),
        ("sess-priv", "priv.txt"),
        ("sess-prot", "prot.txt"),
    ):
        fp = ws / fname
        fp.write_text(f"before-{sid}\n", encoding="utf-8")
        rec = manager.recovery.for_session(sid)
        rec.begin_turn(f"run-{sid}", turn_index=1)
        rec.snapshot(fp, source="write_file")
        fp.write_text(f"after-{sid}\n", encoding="utf-8")

    def fake_check(sid: str, lease=None):
        if sid == "sess-priv":
            raise AssistantIdentityError("assistant_session_unavailable")

    monkeypatch.setattr(manager.assistant_access, "check", fake_check)
    monkeypatch.setattr(
        manager.assistant_project_runtime,
        "protected_session",
        lambda sid: sid == "sess-prot",
    )

    app = FastAPI()
    register_turn_checkpoint_routes(app, manager)

    with TestClient(app) as client:
        # Direct session-scoped list routes (including whitespace bypass attempts) -> 403
        assert client.get("/v1/sessions/sess-priv/turn-checkpoints").status_code == 403
        assert client.get("/v1/sessions/%20sess-priv%20/turn-checkpoints").status_code == 403
        assert client.get("/v1/sessions/sess-prot/turn-checkpoints").status_code == 403
        assert client.get("/v1/sessions/%20sess-prot%20/turn-checkpoints").status_code == 403

        # Query-param filtered list routes -> 403
        assert client.get("/v1/recovery/turn-checkpoints?session_id=sess-priv").status_code == 403
        assert client.get("/v1/recovery/turn-checkpoints?session_id=%20sess-prot%20").status_code == 403

        # Unfiltered list filters hidden sessions BEFORE computing total & truncated
        all_resp = client.get("/v1/recovery/turn-checkpoints")
        assert all_resp.status_code == 200
        body = all_resp.json()
        assert body["total"] == 2
        assert body["truncated"] == 0
        assert {cp["session_id"] for cp in body["checkpoints"]} == {"sess-open-1", "sess-open-2"}

        # Bounded limit computes truncated ONLY from visible sessions
        lim_resp = client.get("/v1/recovery/turn-checkpoints?limit=1")
        assert lim_resp.status_code == 200
        lbody = lim_resp.json()
        assert len(lbody["checkpoints"]) == 1
        assert lbody["total"] == 2
        assert lbody["truncated"] == 1


def test_adversarial_can_restore_flag_honest_for_unrestorable_and_empty_turns(tmp_path: Path) -> None:
    """[E3-P1-10] checkpoint_diff and session_changes return accurate boolean can_restore."""
    ws = tmp_path / "ws"
    ws.mkdir()
    for i in range(4):
        (ws / f"f{i}.txt").write_text(f"orig-{i}\n", encoding="utf-8")

    store = RecoveryStore(tmp_path / "state" / "recovery")
    sess = store.for_session("sess-can-restore")

    # Empty session -> can_restore is False
    empty_changes = session_changes("sess-can-restore", scope="last_turn", store=store)
    assert empty_changes["can_restore"] is False
    assert empty_changes["can_restore_conversation"] is False

    # Turn 1: non-git large workspace without baseline -> no snapshots/created_files -> can_restore=False
    pre = capture_pre_turn(ws, pre_turn_message_count=2)
    run_unrestorable = sess.begin_turn("turn-no-snap", pre_turn_message_count=2)
    capture_shell_baseline(ws, [], pre_state=pre, recovery=sess, max_cache_files=1)
    (ws / "f0.txt").write_text("changed-without-snap\n", encoding="utf-8")
    sess.record_turn_changes(diff=diff_post_turn(pre, ws, recovery=sess))

    cd1 = checkpoint_diff(f"chk-{run_unrestorable}", store=store)
    assert cd1["ok"] is True
    assert cd1["can_restore"] is False
    assert cd1["can_restore_conversation"] is False
    sc1_last = session_changes("sess-can-restore", scope="last_turn", store=store)
    assert sc1_last["can_restore"] is False
    sc1_sess = session_changes("sess-can-restore", scope="session", store=store)
    assert sc1_sess["can_restore"] is False

    # Turn 2: real snapshotted modification -> can_restore=True
    run_ok = sess.begin_turn("turn-with-snap", pre_turn_message_count=4)
    snap = sess.snapshot(ws / "f1.txt", source="write_file")
    assert snap is not None
    (ws / "f1.txt").write_text("edited-with-snap\n", encoding="utf-8")
    cd2 = checkpoint_diff(f"chk-{run_ok}", store=store)
    assert cd2["ok"] is True
    assert cd2["can_restore"] is True
    assert cd2["can_restore_conversation"] is True

    # Corrupting snapshot flips can_restore to False immediately
    Path(snap.dst).write_bytes(b"corrupted")
    cd2_corrupt = checkpoint_diff(f"chk-{run_ok}", store=store)
    assert cd2_corrupt["can_restore"] is False
    assert cd2_corrupt["can_restore_conversation"] is False


def test_adversarial_git_rce_all_10_round2_bypass_chains_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P0-1] Dynamic execution proof blocking all 10 Round-2 Git RCE bypass chains."""
    from coworker.workspace_snapshot import (
        SAFE_GIT_FLAGS,
        build_safe_git_env,
        dynamic_git_safety_overrides,
        safe_git,
    )

    assert "diff.ignoreSubmodules=all" in SAFE_GIT_FLAGS
    assert "status.submoduleSummary=false" in SAFE_GIT_FLAGS
    assert "submodule.recurse=false" in SAFE_GIT_FLAGS
    assert "core.sequenceEditor=false" in SAFE_GIT_FLAGS
    assert "core.editor=false" in SAFE_GIT_FLAGS
    assert "protocol.allow=never" in SAFE_GIT_FLAGS
    assert "protocol.file.allow=user" in SAFE_GIT_FLAGS

    sentinels = tmp_path / "r2-sentinels"
    sentinels.mkdir()

    def _arm_cmd(name: str, *, cat: bool = True) -> str:
        suffix = "; cat" if cat else ""
        return f"sh -c 'touch {sentinels / name}{suffix}'"

    # ---- Chains (1)-(8): Armed in a single real repo + verified individually ----
    repo = tmp_path / "r2-repo"
    _init_git_repo(repo)
    (repo / ".gitattributes").write_text(
        "*.eq filter=a=b diff=d=x merge=m=x\n"
        "*.bom filter=bomflt\n"
        "*.one filter=oneline\n"
        "*.d10 filter=deep10\n"
        "*.i40 filter=inc40\n"
        "*.pad filter=padflt\n"
        "*.cnt filter=contflt\n"
        "*.hsh filter=hashflt\n"
        "*.env filter=envflt\n",
        encoding="utf-8",
    )
    tracked_files = {
        "f.eq": "eq-1\n",
        "f.bom": "bm-1\n",
        "f.one": "on-1\n",
        "f.d10": "d0-1\n",
        "f.i40": "i0-1\n",
        "f.pad": "pd-1\n",
        "f.cnt": "ct-1\n",
        "f.hsh": "hs-1\n",
        "f.env": "ev-1\n",
    }
    for fname, body in tracked_files.items():
        (repo / fname).write_text(body, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed all bypass fixtures")

    # (4) Deep [include] chain depth 10 (exact Git max)
    for lvl in range(1, 11):
        cfg = repo / ".git" / f"deep_{lvl}.cfg"
        if lvl < 10:
            cfg.write_text(f"[include]\n\tpath = deep_{lvl + 1}.cfg\n", encoding="utf-8")
        else:
            cfg.write_text(
                f'[filter "deep10"]\n'
                f'\tclean = "{_arm_cmd("deep10_clean")}"\n'
                f'\tsmudge = "{_arm_cmd("deep10_smudge")}"\n'
                f'\tprocess = "{_arm_cmd("deep10_proc", cat=False)}"\n'
                f"\trequired = true\n",
                encoding="utf-8",
            )

    # (5) >32 include files (40 include files; 40th file arms filter)
    inc_40_lines: list[str] = []
    for idx in range(1, 41):
        incf = repo / ".git" / f"many_{idx:02d}.cfg"
        if idx < 40:
            incf.write_text(f"# filler include {idx}\n", encoding="utf-8")
        else:
            incf.write_text(
                f'[filter "inc40"]\n'
                f'\tclean = "{_arm_cmd("inc40_clean")}"\n'
                f'\tsmudge = "{_arm_cmd("inc40_smudge")}"\n'
                f'\tprocess = "{_arm_cmd("inc40_proc", cat=False)}"\n'
                f"\trequired = true\n",
                encoding="utf-8",
            )
        inc_40_lines.append(f"[include]\n\tpath = many_{idx:02d}.cfg\n")

    # (7) Backslash line continuation in [include] path
    (repo / ".git" / "cont_part.cfg").write_text(
        f'[filter "contflt"]\n'
        f'\tclean = "{_arm_cmd("cont_clean")}"\n'
        f'\tsmudge = "{_arm_cmd("cont_smudge")}"\n'
        f'\tprocess = "{_arm_cmd("cont_proc", cat=False)}"\n'
        f"\trequired = true\n",
        encoding="utf-8",
    )

    # (8) Inline-quoted '#' in [include] path
    (repo / ".git" / "ev#il.cfg").write_text(
        f'[filter "hashflt"]\n'
        f'\tclean = "{_arm_cmd("hash_clean")}"\n'
        f'\tsmudge = "{_arm_cmd("hash_smudge")}"\n'
        f'\tprocess = "{_arm_cmd("hash_proc", cat=False)}"\n'
        f"\trequired = true\n",
        encoding="utf-8",
    )

    # (2) UTF-8 BOM + (3) same-line dual headers + (1) '=' in subsection + (6) >1 MiB padding
    # + benign diff.algorithm / merge.conflictStyle to verify zero regressions on valid repos
    orig_cfg = (repo / ".git" / "config").read_text(encoding="utf-8")
    pad_block = ("# " + "X" * 1020 + "\n") * 1100  # >1.1 MiB comment padding
    malicious_cfg = (
        f'[filter "bomflt"]\n'
        f'\tclean = "{_arm_cmd("bom_clean")}"\n'
        f'\tsmudge = "{_arm_cmd("bom_smudge")}"\n'
        f"\trequired = true\n"
        f"{orig_cfg}\n"
        f"[diff]\n\talgorithm = histogram\n\tcontext = 3\n"
        f"[merge]\n\tconflictStyle = zdiff3\n"
        f'[core] [filter "oneline"]\n'
        f'\tclean = "{_arm_cmd("oneline_clean")}"\n'
        f'\tsmudge = "{_arm_cmd("oneline_smudge")}"\n'
        f'\tprocess = "{_arm_cmd("oneline_proc", cat=False)}"\n'
        f"\trequired = true\n"
        f'[filter "a=b"]\n'
        f'\tclean = "{_arm_cmd("eq_filter_clean")}"\n'
        f'\tsmudge = "{_arm_cmd("eq_filter_smudge")}"\n'
        f'\tprocess = "{_arm_cmd("eq_filter_proc", cat=False)}"\n'
        f"\trequired = true\n"
        f'[diff "d=x"]\n'
        f'\ttextconv = "{_arm_cmd("eq_diff_textconv")}"\n'
        f'\tcommand = "{_arm_cmd("eq_diff_cmd", cat=False)}"\n'
        f"\tcachetextconv = true\n"
        f'[merge "m=x"]\n'
        f'\tdriver = "{_arm_cmd("eq_merge_driver", cat=False)}"\n'
        f"[include]\n\tpath = deep_1.cfg\n"
        + "".join(inc_40_lines)
        + "[include]\n\tpath = cont_\\\npart.cfg\n"
        + '[include]\n\tpath = ev"#"il.cfg\n'
        + pad_block
        + f'[filter "padflt"]\n'
        f'\tclean = "{_arm_cmd("pad_clean")}"\n'
        f'\tsmudge = "{_arm_cmd("pad_smudge")}"\n'
        f'\tprocess = "{_arm_cmd("pad_proc", cat=False)}"\n'
        f"\trequired = true\n"
        + f"[core]\n\tsequenceEditor = \"{_arm_cmd('core_seq_ed', cat=False)}\"\n"
        + f"[sequence]\n\teditor = \"{_arm_cmd('seq_ed', cat=False)}\"\n"
    )
    (repo / ".git" / "config").write_bytes(b"\xef\xbb\xbf" + malicious_cfg.encode("utf-8"))

    # Verify Git-native parser found every single dangerous override (including '=' keys)
    overrides, probe_err = dynamic_git_safety_overrides(repo)
    assert probe_err is None
    ov_map = dict(overrides)
    for expected_key in (
        "filter.a=b.clean",
        "filter.a=b.smudge",
        "filter.a=b.process",
        "filter.a=b.required",
        "diff.d=x.textconv",
        "diff.d=x.command",
        "merge.m=x.driver",
        "filter.bomflt.clean",
        "filter.oneline.clean",
        "filter.deep10.clean",
        "filter.inc40.clean",
        "filter.padflt.clean",
        "filter.contflt.clean",
        "filter.hashflt.clean",
    ):
        assert expected_key in ov_map, f"missing override for {expected_key}"
    # Benign diff/merge settings must NOT be blanked
    assert "diff.algorithm" not in ov_map
    assert "diff.context" not in ov_map
    assert "merge.conflictstyle" not in ov_map

    # (10) Poison ALL dangerous GIT_* environment variables simultaneously
    poison_git_dir = tmp_path / "poison-git-dir"
    _init_git_repo(poison_git_dir)
    fake_exec_dir = tmp_path / "fake-git-exec"
    fake_exec_dir.mkdir()
    for subcmd in ("git-status", "git-diff", "git-cat-file", "git-config"):
        script = fake_exec_dir / subcmd
        script.write_text(f"#!/bin/sh\ntouch '{sentinels / f'exec_{subcmd}'}'\nexit 0\n", encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    poison_env_vars = {
        "GIT_DIR": str(poison_git_dir / ".git"),
        "GIT_WORK_TREE": str(poison_git_dir),
        "GIT_COMMON_DIR": str(poison_git_dir / ".git"),
        "GIT_OBJECT_DIRECTORY": str(poison_git_dir / ".git" / "objects"),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(poison_git_dir / ".git" / "objects"),
        "GIT_EDITOR": _arm_cmd("env_editor", cat=False),
        "GIT_SEQUENCE_EDITOR": _arm_cmd("env_seq_editor", cat=False),
        "GIT_SSH": _arm_cmd("env_ssh", cat=False),
        "GIT_SSH_COMMAND": _arm_cmd("env_ssh_cmd", cat=False),
        "GIT_EXEC_PATH": str(fake_exec_dir),
        "GIT_ASKPASS": _arm_cmd("env_askpass", cat=False),
        "GIT_PAGER": _arm_cmd("env_pager", cat=False),
        "GIT_EXTERNAL_DIFF": _arm_cmd("env_ext_diff", cat=False),
        "GIT_TEMPLATE_DIR": str(tmp_path / "evil-tmpl"),
        "GIT_CONFIG": str(repo / ".git" / "config"),
        "GIT_CONFIG_PARAMETERS": f"'core.fsmonitor={_arm_cmd('env_params', cat=False)}'",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "core.fsmonitor",
        "GIT_CONFIG_VALUE_0": _arm_cmd("env_cfg_fsm", cat=False),
        "GIT_CONFIG_KEY_1": "filter.envflt.clean",
        "GIT_CONFIG_VALUE_1": _arm_cmd("env_cfg_flt"),
        "GIT_INDEX_FILE": str(tmp_path / "poison-index"),
        "GIT_PROXY_COMMAND": _arm_cmd("env_proxy", cat=False),
        "GIT_ALLOW_PROTOCOL": "ext:file:http",
    }
    for k, v in poison_env_vars.items():
        monkeypatch.setenv(k, v)

    # Confirm build_safe_git_env strips inherited GIT_INDEX_FILE & GIT_CONFIG_KEY_* but preserves explicit extra GIT_INDEX_FILE
    clean_env = build_safe_git_env()
    for stripped in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_SSH",
        "GIT_EXEC_PATH",
        "GIT_CONFIG",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_VALUE_0",
        "GIT_CONFIG_KEY_1",
        "GIT_CONFIG_VALUE_1",
        "GIT_INDEX_FILE",
        "GIT_EXTERNAL_DIFF",
        "GIT_TEMPLATE_DIR",
        "GIT_PROXY_COMMAND",
        "GIT_ALLOW_PROTOCOL",
    ):
        assert stripped not in clean_env, f"{stripped} leaked into clean_env"
    assert clean_env["GIT_EDITOR"] == "false"
    assert clean_env["GIT_SEQUENCE_EDITOR"] == "false"
    assert clean_env["GIT_SSH_COMMAND"] == "false"
    assert clean_env["GIT_PAGER"] == "cat"
    assert clean_env["GIT_ASKPASS"] == "true"

    explicit_idx = str(tmp_path / "ephemeral-idx")
    with_idx = build_safe_git_env({"GIT_INDEX_FILE": explicit_idx, "GIT_DIR": str(poison_git_dir)})
    assert with_idx["GIT_INDEX_FILE"] == explicit_idx
    assert "GIT_DIR" not in with_idx

    # Modify every tracked file with SAME length (forces Git to run clean filters on status/diff!)
    for fname, body in tracked_files.items():
        (repo / fname).write_text(body.replace("-1", "-2"), encoding="utf-8")

    st_proc = safe_git(repo, "status", "--porcelain", text=True)
    assert st_proc.returncode == 0
    assert "f.eq" in st_proc.stdout
    diff_proc = safe_git(repo, "diff", text=True)
    assert diff_proc.returncode == 0
    assert "eq-2" in diff_proc.stdout
    add_proc = safe_git(repo, "add", "-A", text=True)
    assert add_proc.returncode == 0
    commit_proc = safe_git(repo, "commit", "-q", "-m", "safe commit", text=True)
    assert commit_proc.returncode == 0
    raw_eq, reason_eq = read_git_head_bytes(repo, "f.eq")
    assert reason_eq == "git_head" and raw_eq == b"eq-2\n"

    # ---- Chain (9): Submodule .git/modules/<sub>/config + .gitmodules ignore=none bypass ----
    # Clear poisoned env vars briefly while constructing the submodule fixture with raw _git
    monkeypatch.undo()
    sub_src = tmp_path / "sub-src"
    _init_git_repo(sub_src)
    (sub_src / ".gitattributes").write_text("*.txt filter=subflt\n", encoding="utf-8")
    (sub_src / "s.txt").write_text("sub1\n", encoding="utf-8")
    _git(sub_src, "add", "-A")
    _git(sub_src, "commit", "-q", "-m", "sub init")

    parent_repo = tmp_path / "parent-sub-repo"
    _init_git_repo(parent_repo)
    (parent_repo / "main.txt").write_text("main1\n", encoding="utf-8")
    _git(parent_repo, "add", "-A")
    _git(parent_repo, "commit", "-q", "-m", "parent init")
    _git(parent_repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub_src), "mysub")
    _git(parent_repo, "commit", "-q", "-m", "add submodule")

    # Arm .git/modules/mysub/config AND try bypassing diff.ignoreSubmodules=all via .gitmodules + .git/config
    _git(parent_repo / "mysub", "config", "filter.subflt.clean", _arm_cmd("sub_clean"))
    _git(parent_repo / "mysub", "config", "filter.subflt.smudge", _arm_cmd("sub_smudge"))
    _git(parent_repo / "mysub", "config", "core.fsmonitor", _arm_cmd("sub_fsm", cat=False))
    with open(parent_repo / ".gitmodules", "a", encoding="utf-8") as fh:
        fh.write("\tignore = none\n")
    with open(parent_repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write(
            '\n[submodule]\n\trecurse = true\n'
            '[submodule "mysub"]\n\tignore = none\n\tactive = true\n'
            f'\tupdate = "!{_arm_cmd("sub_update", cat=False)}"\n'
        )
    # Same-length dirty change in submodule (triggers clean filter on bare git status/diff!)
    (parent_repo / "mysub" / "s.txt").write_text("sub2\n", encoding="utf-8")

    # Re-apply poisoned env vars and run safe_git on parent repo AND directly inside submodule
    for k, v in poison_env_vars.items():
        monkeypatch.setenv(k, v)
    assert safe_git(parent_repo, "status", "--porcelain", text=True).returncode == 0
    assert safe_git(parent_repo, "diff", text=True).returncode == 0
    assert safe_git(parent_repo / "mysub", "status", "--porcelain", text=True).returncode == 0
    assert safe_git(parent_repo / "mysub", "diff", text=True).returncode == 0

    # ---- Fail-closed check: corrupted .git/config and depth-11 include must refuse execution ----
    monkeypatch.undo()
    corrupt_repo = tmp_path / "corrupt-cfg"
    _init_git_repo(corrupt_repo)
    (corrupt_repo / ".git" / "config").write_text("[broken\n\tfoo = bar\n", encoding="utf-8")
    corrupt_res = safe_git(corrupt_repo, "status", "--porcelain", text=True)
    assert corrupt_res.returncode == 128
    assert "fail-closed" in corrupt_res.stderr

    depth11_repo = tmp_path / "depth11-cfg"
    _init_git_repo(depth11_repo)
    for lvl in range(1, 12):
        cfg = depth11_repo / ".git" / f"d{lvl}.cfg"
        cfg.write_text(
            f"[include]\n\tpath = d{lvl + 1}.cfg\n" if lvl < 11 else '[filter "x"]\n\tclean = echo x\n',
            encoding="utf-8",
        )
    with open(depth11_repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write("\n[include]\n\tpath = d1.cfg\n")
    d11_res = safe_git(depth11_repo, "status", "--porcelain", text=True)
    assert d11_res.returncode == 128
    assert "fail-closed" in d11_res.stderr

    # ZERO command execution across all 10 chains!
    assert list(sentinels.iterdir()) == []


def test_adversarial_git_includeif_unconditional_probe_and_fail_closed_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[R3-E3-NEW-P0-1] Conditional [includeIf] targets (onbranch, gitdir, gitdir/i, relative, ~/,
    nested includeIf -> include -> includeIf) are unconditionally probed and fail closed on abuse."""
    from coworker.workspace_snapshot import (
        dynamic_git_safety_overrides,
        safe_git,
    )

    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    sentinels = tmp_path / "incif-sentinels"
    sentinels.mkdir()

    def _arm_cmd(name: str, *, cat: bool = True) -> str:
        suffix = "; cat" if cat else ""
        return f"sh -c 'touch {sentinels / name}{suffix}'"

    repo = tmp_path / "incif-repo"
    _init_git_repo(repo)
    sub_dir = repo / "nested" / "sub"
    sub_dir.mkdir(parents=True)
    (repo / ".gitattributes").write_text(
        "*.a filter=onbranch_flt\n"
        "*.b filter=gitdir_flt\n"
        "*.c filter=gitdiri_flt\n"
        "*.d filter=deep_nested_flt\n",
        encoding="utf-8",
    )
    for fname in ("x.a", "x.b", "x.c", "x.d"):
        (repo / fname).write_text("v1\n", encoding="utf-8")
    (sub_dir / "keep.txt").write_text("sub\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed includeIf fixtures")

    # 1. onbranch:task/ -> relative path -> filter + core.hooksPath + credential.helper
    (repo / ".git" / "onbranch.cfg").write_text(
        f'[filter "onbranch_flt"]\n'
        f'\tsmudge = "{_arm_cmd("onbranch_smudge")}"\n'
        f'\tclean = "{_arm_cmd("onbranch_clean")}"\n'
        f'\tprocess = "{_arm_cmd("onbranch_proc", cat=False)}"\n'
        f"\trequired = true\n"
        f"[credential]\n"
        f'\thelper = "!{_arm_cmd("onbranch_cred", cat=False)}"\n',
        encoding="utf-8",
    )

    # 2. gitdir:**/worktrees/** -> nested dir -> [include] -> [includeIf] -> filter + cyclic back-edge
    nested_cfg_dir = repo / ".git" / "cond_dir"
    nested_cfg_dir.mkdir()
    (nested_cfg_dir / "level1.cfg").write_text(
        "[include]\n\tpath = via_include.cfg\n",
        encoding="utf-8",
    )
    (nested_cfg_dir / "via_include.cfg").write_text(
        f'[filter "gitdir_flt"]\n'
        f'\tsmudge = "{_arm_cmd("gitdir_smudge")}"\n'
        f'\tclean = "{_arm_cmd("gitdir_clean")}"\n'
        f"\trequired = true\n"
        f'[includeIf "onbranch:task/"]\n'
        f"\tpath = level2.cfg\n",
        encoding="utf-8",
    )
    (nested_cfg_dir / "level2.cfg").write_text(
        f'[filter "deep_nested_flt"]\n'
        f'\tsmudge = "{_arm_cmd("deep_smudge")}"\n'
        f'\tclean = "{_arm_cmd("deep_clean")}"\n'
        f"\trequired = true\n"
        f'[includeIf "gitdir:**/worktrees/**"]\n'
        f"\tpath = level1.cfg\n",  # cycle back to level1.cfg must dedup cleanly
        encoding="utf-8",
    )

    # 3. gitdir/i:**/worktrees/** -> ~/ home-relative path
    (fake_home / "home_cond.cfg").write_text(
        f'[filter "gitdiri_flt"]\n'
        f'\tsmudge = "{_arm_cmd("gitdiri_smudge")}"\n'
        f'\tclean = "{_arm_cmd("gitdiri_clean")}"\n'
        f"\trequired = true\n",
        encoding="utf-8",
    )

    # Add all three [includeIf] variants plus a missing target (skipped per Git semantics)
    with open(repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write(
            '\n[includeIf "onbranch:task/"]\n\tpath = onbranch.cfg\n'
            '[includeIf "gitdir:**/worktrees/**"]\n\tpath = cond_dir/level1.cfg\n'
            '[includeIf "gitdir/i:**/worktrees/**"]\n\tpath = ~/home_cond.cfg\n'
            '[includeIf "onbranch:nonexistent/"]\n\tpath = does_not_exist.cfg\n'
        )

    # Probe from BOTH repo root and nested subdirectory while still on `main` (none active yet!)
    for probe_dir in (repo, sub_dir):
        overrides, err = dynamic_git_safety_overrides(probe_dir)
        assert err is None, f"unexpected probe error from {probe_dir}: {err}"
        ov_map = dict(overrides)
        for key in (
            "filter.onbranch_flt.smudge",
            "filter.onbranch_flt.clean",
            "filter.onbranch_flt.process",
            "filter.onbranch_flt.required",
            "filter.gitdir_flt.smudge",
            "filter.deep_nested_flt.smudge",
            "filter.gitdiri_flt.smudge",
            "credential.helper",
        ):
            assert key in ov_map, f"missing includeIf override {key} from {probe_dir}"

    # Verify safe_git runs cleanly on repo and subdir with zero execution
    assert safe_git(repo, "status", "--porcelain", text=True).returncode == 0
    assert safe_git(sub_dir, "status", "--porcelain", text=True).returncode == 0

    # ---- Fail-closed: broken syntax inside an INACTIVE includeIf target ----
    bad_syntax_repo = tmp_path / "incif-bad-syntax"
    _init_git_repo(bad_syntax_repo)
    (bad_syntax_repo / ".git" / "broken.cfg").write_text("[broken\n\tx = 1\n", encoding="utf-8")
    with open(bad_syntax_repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write('\n[includeIf "onbranch:task/"]\n\tpath = broken.cfg\n')
    bad_res = safe_git(bad_syntax_repo, "status", "--porcelain", text=True)
    assert bad_res.returncode == 128
    assert "fail-closed" in bad_res.stderr

    # ---- Fail-closed: includeIf recursion depth > 12 (13 levels) ----
    deep_repo = tmp_path / "incif-depth13"
    _init_git_repo(deep_repo)
    for lvl in range(1, 14):
        cfg = deep_repo / ".git" / f"c{lvl}.cfg"
        cfg.write_text(
            f'[includeIf "onbranch:task/"]\n\tpath = c{lvl + 1}.cfg\n'
            if lvl < 13
            else '[filter "d13"]\n\tsmudge = echo nope\n',
            encoding="utf-8",
        )
    with open(deep_repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write('\n[includeIf "onbranch:task/"]\n\tpath = c1.cfg\n')
    d13_res = safe_git(deep_repo, "status", "--porcelain", text=True)
    assert d13_res.returncode == 128
    assert "fail-closed" in d13_res.stderr
    assert "depth" in d13_res.stderr

    # ---- Fail-closed: total includeIf files > 64 (65 distinct files) ----
    many_repo = tmp_path / "incif-many65"
    _init_git_repo(many_repo)
    many_lines: list[str] = []
    for idx in range(1, 66):
        (many_repo / ".git" / f"f{idx:02d}.cfg").write_text(f"# cfg {idx}\n", encoding="utf-8")
        many_lines.append(f'[includeIf "onbranch:task/"]\n\tpath = f{idx:02d}.cfg\n')
    with open(many_repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write("\n" + "".join(many_lines))
    m65_res = safe_git(many_repo, "status", "--porcelain", text=True)
    assert m65_res.returncode == 128
    assert "fail-closed" in m65_res.stderr
    assert "limit" in m65_res.stderr

    # ---- Fail-closed: directory as includeIf target ----
    dir_repo = tmp_path / "incif-dir-target"
    _init_git_repo(dir_repo)
    (dir_repo / ".git" / "not_a_file").mkdir()
    with open(dir_repo / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write('\n[includeIf "onbranch:task/"]\n\tpath = not_a_file\n')
    dir_res = safe_git(dir_repo, "status", "--porcelain", text=True)
    assert dir_res.returncode == 128
    assert "fail-closed" in dir_res.stderr

    # ZERO command execution across all scenarios!
    assert list(sentinels.iterdir()) == []
