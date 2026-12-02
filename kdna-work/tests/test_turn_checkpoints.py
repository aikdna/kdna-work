"""Tests for turn-level file checkpoints, dry-run preview, atomic SHA-256 rewind,
reverse protective backups, honest boundary declarations, and modular HTTP routes.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from coworker.recovery import RecoveryStore, RetentionPolicy
from coworker.turn_checkpoints import (
    HONEST_SCOPE_NOTICE,
    TURN_CHECKPOINT_COVERAGE,
    TurnCheckpointService,
    list_turn_checkpoints,
    rewind_turn_files,
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _store(tmp_path: Path, **kwargs) -> RecoveryStore:
    return RecoveryStore(tmp_path / "state" / "recovery", **kwargs)


def test_multi_turn_checkpoint_aggregation_and_session_isolation(tmp_path):
    store = _store(tmp_path)
    alpha = tmp_path / "alpha.md"
    beta = tmp_path / "beta.txt"
    gamma = tmp_path / "gamma.bin"
    alpha.write_text("alpha-initial", encoding="utf-8")
    beta.write_text("beta-initial", encoding="utf-8")
    gamma.write_bytes(b"\x00\x01\x02initial")

    sess_a = store.for_session("sess-a")
    sess_b = store.for_session("sess-b")

    # Session A, Turn 1 modifies alpha and beta.
    run_a1 = sess_a.begin_turn("a-turn-1")
    sess_a.snapshot(alpha, reason="pre-modification", source="write_file")
    alpha.write_text("alpha-turn-one", encoding="utf-8")
    sess_a.snapshot(beta, reason="pre-modification", source="replace_in_file")
    beta.write_text("beta-turn-one", encoding="utf-8")
    # Second write to alpha in the SAME turn must not create a duplicate snapshot.
    assert sess_a.snapshot(alpha, reason="pre-modification", source="write_file") is None
    alpha.write_text("alpha-turn-one-second-edit", encoding="utf-8")

    # Session B, Turn 1 modifies gamma.
    sess_b.begin_turn("b-turn-1")
    sess_b.snapshot(gamma, reason="pre-modification", source="write_file")
    gamma.write_bytes(b"\xff\xfechanged")

    # Session A, Turn 2 modifies alpha again.
    run_a2 = sess_a.begin_turn("a-turn-2")
    sess_a.snapshot(alpha, reason="pre-modification", source="apply_patch")
    alpha.write_text("alpha-turn-two", encoding="utf-8")

    listed_a = list_turn_checkpoints(store, session_id="sess-a")
    assert listed_a["ok"] is True
    assert listed_a["session_id"] == "sess-a"
    assert listed_a["total"] == 2
    assert listed_a["truncated"] == 0
    assert [cp["run"] for cp in listed_a["checkpoints"]] == [run_a2, run_a1]
    assert [cp["turn_index"] for cp in listed_a["checkpoints"]] == [2, 1]

    cp_a1 = next(cp for cp in listed_a["checkpoints"] if cp["run"] == run_a1)
    assert cp_a1["turn_checkpoint_id"] == f"chk-{run_a1}"
    assert cp_a1["file_count"] == 2
    assert cp_a1["reverted_at"] is None
    assert {f["path"] for f in cp_a1["modified_files"]} == {
        str(alpha.resolve()),
        str(beta.resolve()),
    }
    # State-dir internal payload path must never leak into checkpoint listings.
    assert str(store.root) not in json.dumps(listed_a)

    listed_b = list_turn_checkpoints(store, session_id="sess-b")
    assert listed_b["total"] == 1
    assert listed_b["checkpoints"][0]["turn_index"] == 1
    assert listed_b["checkpoints"][0]["modified_files"][0]["path"] == str(gamma.resolve())


def test_dry_run_preview_reports_bytes_hashes_and_mutates_nothing(tmp_path):
    store = _store(tmp_path)
    doc = tmp_path / "方案.md"
    notes = tmp_path / "notes.txt"
    orig_doc = "# 原始方案\n核心判断保留。\n".encode("utf-8")
    orig_notes = b"unchanged-content"
    doc.write_bytes(orig_doc)
    notes.write_bytes(orig_notes)

    sess = store.for_session("sess-preview")
    run = sess.begin_turn("preview-run")
    sess.snapshot(doc, reason="pre-modification", source="write_file")
    sess.snapshot(notes, reason="pre-modification", source="write_file")

    updated_doc = "# 改写后的方案\n这里被改写得很长很长。\n".encode("utf-8")
    doc.write_bytes(updated_doc)
    # notes left matching its snapshot

    manifest_before = store.manifest_path.read_text(encoding="utf-8")
    preview = rewind_turn_files(f"chk-{run}", dry_run=True, store=store)

    assert preview["ok"] is True
    assert preview["dry_run"] is True
    assert preview["can_rewind"] is True
    assert preview["summary"]["total_files"] == 2
    assert preview["summary"]["will_restore"] == 1
    assert preview["summary"]["already_matching"] == 1
    assert preview["summary"]["total_snapshot_bytes"] == len(orig_doc) + len(orig_notes)
    assert preview["summary"]["total_current_bytes"] == len(updated_doc) + len(orig_notes)

    by_path = {row["path"]: row for row in preview["files"]}
    doc_row = by_path[str(doc.resolve())]
    assert doc_row["action"] == "restore"
    assert doc_row["snapshot_sha256"] == _sha256(orig_doc)
    assert doc_row["current_sha256"] == _sha256(updated_doc)
    assert doc_row["bytes_delta"] == len(orig_doc) - len(updated_doc)

    notes_row = by_path[str(notes.resolve())]
    assert notes_row["action"] == "unchanged"
    assert notes_row["snapshot_sha256"] == _sha256(orig_notes)

    # Zero mutations to disk or manifest during dry_run.
    assert doc.read_bytes() == updated_doc
    assert notes.read_bytes() == orig_notes
    assert store.manifest_path.read_text(encoding="utf-8") == manifest_before
    # Redacted: no internal recovery store path leaked.
    assert str(store.root) not in json.dumps(preview)
    # Honest boundary statement included.
    assert preview["scope_notice"] == HONEST_SCOPE_NOTICE
    assert "外部终端" in preview["scope_notice"]
    assert any("外部终端" in item for item in preview["coverage"]["not_covered"])


def test_rewind_restores_exact_bytes_and_creates_undoable_protective_backup(tmp_path):
    store = _store(tmp_path)
    doc = tmp_path / "交付稿.md"
    binary = tmp_path / "chart.bin"
    before_doc = "# 交付稿\n第一版正文\n".encode("utf-8")
    before_bin = bytes(range(256))
    doc.write_bytes(before_doc)
    binary.write_bytes(before_bin)

    sess = store.for_session("sess-rewind")
    run = sess.begin_turn("turn-rewind")
    sess.snapshot(doc, reason="pre-modification", source="write_file")
    sess.snapshot(binary, reason="pre-modification", source="write_file")

    after_doc = "# 交付稿\n误改后的内容 + 手工补充\n".encode("utf-8")
    after_bin = b"\xde\xad\xbe\xef" * 16
    doc.write_bytes(after_doc)
    binary.write_bytes(after_bin)

    service = TurnCheckpointService(store)
    result = service.rewind_turn_files(f"chk-{run}", dry_run=False)

    assert result["ok"] is True
    assert result["dry_run"] is False
    assert result["reverted_at"] > 0
    assert result["summary"]["restored_count"] == 2
    assert result["summary"]["backup_count"] == 2
    assert doc.read_bytes() == before_doc
    assert binary.read_bytes() == before_bin
    assert all(f["verified_sha256"] is True for f in result["restored_files"])
    assert str(store.root) not in json.dumps(result)
    assert "外部终端" in result["scope_notice"]

    # The checkpoint list marks reverted_at and hides protective backups from user turns.
    listed = service.list_checkpoints(session_id="sess-rewind")
    assert listed["total"] == 1
    cp = listed["checkpoints"][0]
    assert cp["reverted_at"] == result["reverted_at"]
    assert cp["backup_checkpoint_id"] == result["backup_checkpoint_id"]

    # Reverse protective backup snapshots allow undoing an accidental rewind completely.
    backup_cp_id = result["backup_checkpoint_id"]
    assert backup_cp_id and backup_cp_id.startswith("chk-rewind-backup-")
    undo_rewind = service.rewind_turn_files(backup_cp_id, dry_run=False)
    assert undo_rewind["ok"] is True
    assert doc.read_bytes() == after_doc
    assert binary.read_bytes() == after_bin


def test_rewind_fails_closed_on_corrupted_snapshot_sha256(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "critical.txt"
    target.write_bytes(b"before-good")

    sess = store.for_session("sess-corrupt")
    run = sess.begin_turn("corrupt-run")
    snap = sess.snapshot(target, reason="pre-modification", source="write_file")
    assert snap is not None
    target.write_bytes(b"current-live-content")

    # Tamper with the stored snapshot bytes inside the recovery store.
    Path(snap.dst).write_bytes(b"corrupted-snapshot-bytes")

    preview = rewind_turn_files(f"chk-{run}", dry_run=True, store=store)
    assert preview["ok"] is True
    assert preview["can_rewind"] is False
    assert preview["unrestorable_files"][0]["issue"] == "snapshot_corrupted"

    refused = rewind_turn_files(f"chk-{run}", dry_run=False, store=store)
    assert refused["ok"] is False
    assert refused["reason"] == "snapshot_corrupted"
    assert "SHA-256" in refused["text"]
    # Live file must stay completely untouched.
    assert target.read_bytes() == b"current-live-content"


def test_external_untracked_changes_are_not_touched_and_honestly_disclosed(tmp_path):
    store = _store(tmp_path)
    tracked = tmp_path / "tracked.md"
    untracked = tmp_path / "external_shell.txt"
    tracked.write_text("tracked-before", encoding="utf-8")
    untracked.write_text("before-external", encoding="utf-8")

    sess = store.for_session("sess-honest")
    run = sess.begin_turn("honest-run")
    sess.snapshot(tracked, reason="pre-modification", source="write_file")
    tracked.write_text("tracked-after", encoding="utf-8")
    # External terminal / non-tool shell modifies untracked.txt with no snapshot.
    untracked.write_text("modified-by-external-terminal", encoding="utf-8")

    result = rewind_turn_files(f"chk-{run}", dry_run=False, store=store)
    assert result["ok"] is True
    assert tracked.read_text(encoding="utf-8") == "tracked-before"
    # Untracked file was never touched, and the response explicitly states that boundary.
    assert untracked.read_text(encoding="utf-8") == "modified-by-external-terminal"
    assert "外部终端" in result["scope_notice"]
    assert "非工具 shell" in result["scope_notice"]
    assert result["coverage"] == TURN_CHECKPOINT_COVERAGE


def test_rewind_refuses_when_store_disabled_and_target_exists(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "memo.txt"
    target.write_text("initial-memo", encoding="utf-8")
    run = store.begin_turn("t-disabled")
    store.snapshot(target, reason="pre-modification", source="write_file")
    target.write_text("updated-memo", encoding="utf-8")

    disabled = _store(tmp_path, enabled=False)
    refused = rewind_turn_files(f"chk-{run}", dry_run=False, store=disabled)
    assert refused["ok"] is False
    assert refused["reason"] == "store_disabled"
    assert target.read_text(encoding="utf-8") == "updated-memo"


def test_turn_checkpoint_routes_end_to_end(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager
    from coworker.server.turn_checkpoint_routes import register_turn_checkpoint_routes

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)

    app = FastAPI()
    register_turn_checkpoint_routes(app, manager)

    file_a = tmp_path / "a.txt"
    file_b = tmp_path / "b.txt"
    file_a.write_text("A0", encoding="utf-8")
    file_b.write_text("B0", encoding="utf-8")

    sess = manager.recovery.for_session("http-sess")
    run = sess.begin_turn("http-turn-1")
    sess.snapshot(file_a, reason="pre-modification", source="write_file")
    sess.snapshot(file_b, reason="pre-modification", source="replace_in_file")
    file_a.write_text("A1", encoding="utf-8")
    file_b.write_text("B1", encoding="utf-8")

    with TestClient(app) as client:
        listed = client.get("/v1/sessions/http-sess/turn-checkpoints")
        assert listed.status_code == 200
        body = listed.json()
        assert body["total"] == 1
        cp_id = body["checkpoints"][0]["turn_checkpoint_id"]
        assert cp_id == f"chk-{run}"

        all_listed = client.get("/v1/recovery/turn-checkpoints")
        assert all_listed.status_code == 200
        assert all_listed.json()["total"] == 1

        preview = client.post(f"/v1/recovery/turn-checkpoints/{cp_id}/preview")
        assert preview.status_code == 200
        pbody = preview.json()
        assert pbody["dry_run"] is True
        assert pbody["summary"]["will_restore"] == 2
        assert file_a.read_text(encoding="utf-8") == "A1"

        rewound = client.post(f"/v1/recovery/turn-checkpoints/{cp_id}/rewind")
        assert rewound.status_code == 200
        rbody = rewound.json()
        assert rbody["ok"] is True
        assert rbody["dry_run"] is False
        assert file_a.read_text(encoding="utf-8") == "A0"
        assert file_b.read_text(encoding="utf-8") == "B0"

        missing = client.post("/v1/recovery/turn-checkpoints/chk-does-not-exist/preview")
        assert missing.status_code == 404
        assert missing.json()["reason"] == "unknown_checkpoint"

        # /rewind also supports explicit dry_run=true without mutating files.
        file_a.write_text("A2", encoding="utf-8")
        dry = client.post(
            f"/v1/recovery/turn-checkpoints/{cp_id}/rewind",
            json={"dry_run": True},
        )
        assert dry.status_code == 200
        assert dry.json()["dry_run"] is True
        assert file_a.read_text(encoding="utf-8") == "A2"


def test_rewind_restores_deleted_file_and_rolls_back_atomically_on_partial_failure(tmp_path, monkeypatch):
    import os

    store = _store(tmp_path)
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_bytes(b"first-original")
    second.write_bytes(b"second-original")

    sess = store.for_session("sess-atomic")
    run = sess.begin_turn("atomic-turn")
    sess.snapshot(first, reason="pre-modification", source="write_file")
    sess.snapshot(second, reason="pre-modification", source="write_file")
    first.write_bytes(b"first-modified")
    second.write_bytes(b"second-modified")

    real_replace = os.replace

    def fail_on_second(src, dst):
        if Path(src).name == "replacement" and Path(dst) == second.resolve():
            raise OSError("injected failure on second file")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_on_second)
    failed = rewind_turn_files(f"chk-{run}", dry_run=False, store=store)
    assert failed["ok"] is False
    assert failed["reason"] == "rewind_failed"
    # First file must be rolled back to its pre-rewind content so no half-rewound state remains.
    assert first.read_bytes() == b"first-modified"
    assert second.read_bytes() == b"second-modified"
    assert not list(tmp_path.glob(".kdna-rewind-*"))

    # Restore normal os.replace, delete `second` completely, and confirm rewind restores both cleanly.
    monkeypatch.setattr(os, "replace", real_replace)
    second.unlink()
    assert not second.exists()

    succeeded = rewind_turn_files(f"chk-{run}", dry_run=False, store=store)
    assert succeeded["ok"] is True
    assert first.read_bytes() == b"first-original"
    assert second.read_bytes() == b"second-original"


def test_adversarial_recovery_trash_and_restore_block_parent_and_overwrite_symlinks(tmp_path: Path) -> None:
    """[E3-P0-4] RecoveryStore.trash() and restore(overwrite=True) block parent/overwrite symlinks."""
    from coworker.recovery import RecoveryError

    store = _store(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "secret.txt"
    victim.write_text("DO-NOT-TOUCH", encoding="utf-8")

    # 1. trash() through symlink parent directory must raise RecoveryError and leave victim untouched
    link_dir = ws / "sublink"
    link_dir.symlink_to(outside, target_is_directory=True)
    with pytest.raises(RecoveryError):
        store.trash(link_dir / "secret.txt", reason="test")
    assert victim.read_text(encoding="utf-8") == "DO-NOT-TOUCH"

    # 2. Legitimately trash a file inside a real subdir, then swap subdir -> outside symlink,
    #    then attempt restore(overwrite=True): must fail closed without touching outside/secret.txt
    real_sub = ws / "real_sub"
    real_sub.mkdir()
    real_file = real_sub / "secret.txt"
    real_file.write_text("workspace-file", encoding="utf-8")
    entry = store.trash(real_file, reason="rm")
    real_sub.rmdir()
    real_sub.symlink_to(outside, target_is_directory=True)

    with pytest.raises(RecoveryError):
        store.restore(entry.id, overwrite=True)
    assert victim.read_text(encoding="utf-8") == "DO-NOT-TOUCH"

    # 3. Restore(overwrite=True) when destination leaf is a symlink must also be refused
    real_sub.unlink()
    real_sub.mkdir()
    (real_sub / "secret.txt").symlink_to(victim)
    with pytest.raises(RecoveryError):
        store.restore(entry.id, overwrite=True)
    assert victim.read_text(encoding="utf-8") == "DO-NOT-TOUCH"


def test_adversarial_rewind_target_replaced_by_symlink_writes_no_external_backup(tmp_path: Path) -> None:
    """[E3-P2-6] If target is replaced with a symlink after snapshot, rewind fails closed with zero external backup."""
    store = _store(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_secret = outside / "secret.txt"
    outside_secret.write_text("OUTSIDE-SECRET", encoding="utf-8")

    doc = ws / "doc.txt"
    doc.write_text("original", encoding="utf-8")
    sess = store.for_session("sess-leaf-sym")
    run = sess.begin_turn("turn-leaf-sym")
    sess.snapshot(doc, reason="pre-modification", source="write_file")
    doc.unlink()
    doc.symlink_to(outside_secret)

    snaps_before = len(store.list_snapshots())
    res = rewind_turn_files(f"chk-{run}", dry_run=False, store=store)
    assert res["ok"] is False
    assert res["reason"] == "unsafe_destination"
    # Zero protective backup written for the external symlink!
    assert len(store.list_snapshots()) == snaps_before
    assert outside_secret.read_text(encoding="utf-8") == "OUTSIDE-SECRET"


def test_adversarial_files_and_conversation_phase5_failure_rolls_back_and_returns_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P1-1] Phase 5 SessionStore.save() OSError rolls back file changes and returns structured refusal (never 500)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager
    from coworker.server.turn_checkpoint_routes import register_turn_checkpoint_routes
    from coworker.sessions import SessionRecord

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    doc = ws / "doc.md"
    doc.write_text("before-doc\n", encoding="utf-8")

    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")
    sid = "sess-phase5-err"
    msgs = [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
    ]
    manager.session_store.save(
        SessionRecord(session_id=sid, workspace=str(ws), model="test", mode="auto", messages=list(msgs))
    )

    sess = manager.recovery.for_session(sid)
    run = sess.begin_turn("turn-p5", pre_turn_message_count=2)
    sess.snapshot(doc, reason="pre-modification", source="write_file")
    doc.write_text("after-doc\n", encoding="utf-8")
    created = ws / "created.md"
    sess.record_created_file(created, source="write_file")
    created.write_text("brand-new\n", encoding="utf-8")

    def boom_save(_record):
        raise OSError("simulated disk full on session save")

    monkeypatch.setattr(manager.session_store, "save", boom_save)

    app = FastAPI()
    register_turn_checkpoint_routes(app, manager)
    with TestClient(app) as client:
        resp = client.post(
            f"/v1/recovery/turn-checkpoints/chk-{run}/rewind",
            json={"dry_run": False, "restore_mode": "files_and_conversation"},
        )
        assert resp.status_code == 409  # Structured refusal, NEVER unhandled HTTP 500
        body = resp.json()
        assert body["ok"] is False
        assert body["reason"] == "conversation_rewind_failed"
        assert body["files_rolled_back"] is True
        assert body["files_rewound"] is False
        assert body["backup_checkpoint_id"] is not None

    # Both modified file and created file were rolled back to their pre-rewind states!
    assert doc.read_text(encoding="utf-8") == "after-doc\n"
    assert created.read_text(encoding="utf-8") == "brand-new\n"
    assert len(manager.session_store.load(sid).messages) == 4
    assert not list(ws.glob(".kdna-rewind-*"))


def test_adversarial_conversation_backup_failure_and_disabled_store_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P1-2] Conversation protective backup failure or disabled store refuses truncation fail-closed."""
    from coworker.server import SessionManager
    from coworker.sessions import SessionRecord

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    doc = ws / "notes.md"
    doc.write_text("initial\n", encoding="utf-8")

    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")
    sid = "sess-backup-fail"
    msgs = [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
    ]
    manager.session_store.save(
        SessionRecord(session_id=sid, workspace=str(ws), model="test", mode="auto", messages=list(msgs))
    )

    sess = manager.recovery.for_session(sid)
    run = sess.begin_turn("turn-bkfail", pre_turn_message_count=2)
    sess.snapshot(doc, reason="pre-modification", source="write_file")
    doc.write_text("modified\n", encoding="utf-8")

    # 1. Inject OSError in create_protective_backup ONLY for the conversation log
    real_backup = manager.recovery.create_protective_backup

    def fail_conv_backup(original, **kwargs):
        if str(kwargs.get("run", "")).startswith("rewind-conv-"):
            raise OSError("cannot write conversation backup")
        return real_backup(original, **kwargs)

    monkeypatch.setattr(manager.recovery, "create_protective_backup", fail_conv_backup)
    refused = rewind_turn_files(
        f"chk-{run}", dry_run=False, restore_mode="files_and_conversation", store=manager.recovery, manager=manager
    )
    assert refused["ok"] is False
    assert refused["reason"] == "conversation_rewind_failed"
    assert len(manager.session_store.load(sid).messages) == 4
    assert doc.read_text(encoding="utf-8") == "modified\n"

    # 2. Disabled store with files already unchanged STILL fails closed on files_and_conversation
    monkeypatch.undo()
    doc.write_text("initial\n", encoding="utf-8")
    disabled_store = RecoveryStore(manager.recovery.root, enabled=False)
    refused_disabled = rewind_turn_files(
        f"chk-{run}", dry_run=False, restore_mode="files_and_conversation", store=disabled_store, manager=manager
    )
    assert refused_disabled["ok"] is False
    assert refused_disabled["reason"] == "store_disabled"
    assert len(manager.session_store.load(sid).messages) == 4


def test_adversarial_idempotent_and_concurrent_rewind_preserves_backup_checkpoint_id(tmp_path: Path) -> None:
    """[E3-P1-3] Repeated or concurrent rewind on same checkpoint never overwrites backup_checkpoint_id."""
    import concurrent.futures

    store = _store(tmp_path)
    doc = tmp_path / "report.md"
    doc.write_text("initial-content\n", encoding="utf-8")

    sess = store.for_session("sess-idem")
    run = sess.begin_turn("turn-idem")
    sess.snapshot(doc, reason="pre-modification", source="write_file")
    doc.write_text("user-edited-content\n", encoding="utf-8")

    # First rewind
    first_res = rewind_turn_files(f"chk-{run}", dry_run=False, store=store)
    assert first_res["ok"] is True
    backup_id = first_res["backup_checkpoint_id"]
    assert backup_id and backup_id.startswith("chk-rewind-backup-")
    assert doc.read_text(encoding="utf-8") == "initial-content\n"

    # Second (and concurrent) rewinds must be idempotent and preserve backup_id
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(lambda _: rewind_turn_files(f"chk-{run}", dry_run=False, store=store), range(4))
        )
    for res in results:
        assert res["ok"] is True
        assert res.get("idempotent") is True
        assert res["summary"]["backup_count"] == 0
        assert res["backup_checkpoint_id"] == backup_id

    listed = list_turn_checkpoints(store, session_id="sess-idem")
    assert listed["checkpoints"][0]["backup_checkpoint_id"] == backup_id

    # Undoing the rewind via the preserved backup_id restores the user's pre-rewind edits
    undo = rewind_turn_files(backup_id, dry_run=False, store=store)
    assert undo["ok"] is True
    assert doc.read_text(encoding="utf-8") == "user-edited-content\n"


def test_adversarial_files_and_conversation_running_lock_prevents_toctou_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P1-4] If session transitions to running before Phase 5, _running_sessions_lock catches it and rolls back files."""
    from coworker.server import SessionManager
    from coworker.sessions import SessionRecord

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    doc = ws / "race.md"
    doc.write_text("before-race\n", encoding="utf-8")

    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")
    sid = "sess-toctou"
    msgs = [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
    ]
    manager.session_store.save(
        SessionRecord(session_id=sid, workspace=str(ws), model="test", mode="auto", messages=list(msgs))
    )

    sess = manager.recovery.for_session(sid)
    run = sess.begin_turn("turn-race", pre_turn_message_count=2)
    sess.snapshot(doc, reason="pre-modification", source="write_file")
    doc.write_text("after-race\n", encoding="utf-8")

    # Simulate session starting to run mid-flight (right after Phase 3 replaces the file, before Phase 5)
    import os

    real_replace = os.replace

    def start_session_during_replace(src, dst):
        out = real_replace(src, dst)
        if Path(src).name == "replacement" and Path(dst) == doc.resolve():
            with manager._running_sessions_lock:
                manager._running_sessions.add(sid)
        return out

    monkeypatch.setattr(os, "replace", start_session_during_replace)
    try:
        res = rewind_turn_files(
            f"chk-{run}",
            dry_run=False,
            restore_mode="files_and_conversation",
            store=manager.recovery,
            manager=manager,
        )
    finally:
        manager._running_sessions.discard(sid)

    assert res["ok"] is False
    assert res["reason"] == "session_running"
    assert res["files_rolled_back"] is True
    assert doc.read_text(encoding="utf-8") == "after-race\n"
    assert len(manager.session_store.load(sid).messages) == 4


def test_adversarial_pre_turn_message_count_strict_int_and_no_false_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[E3-P2-1] Reject bool/float pre_turn_message_count and never report conversation_truncated when len <= target."""
    from coworker.server import SessionManager
    from coworker.sessions import SessionRecord
    from coworker.workspace_snapshot import capture_pre_turn

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. Strict int validation rejects bool, float, negative
    store = _store(tmp_path)
    for bad in (True, False, 1.5, -1):
        with pytest.raises(ValueError):
            capture_pre_turn(ws, pre_turn_message_count=bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            store.begin_turn("bad-run", pre_turn_message_count=bad)  # type: ignore[arg-type]

    # 2. Tampered manifest entries with bool/float pre_turn_message_count are ignored
    doc = ws / "note.txt"
    doc.write_text("before\n", encoding="utf-8")
    sess = store.for_session("sess-tampered")
    run_bad = sess.begin_turn("run-tampered")
    sess.snapshot(doc, source="write_file")
    store._append(
        {
            "kind": "turn_checkpoint_summary",
            "id": "tamper1",
            "run": run_bad,
            "session_id": "sess-tampered",
            "workspace": str(ws),
            "pre_turn_message_count": True,
            "added": [],
            "modified": [],
            "deleted": [],
        }
    )
    listed = list_turn_checkpoints(store, session_id="sess-tampered")
    assert listed["checkpoints"][0]["pre_turn_message_count"] is None

    # 3. pre_turn_message_count >= len(messages) must NOT falsely report conversation_truncated: True
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "data")
    sid = "sess-no-trunc"
    msgs = [{"role": "user", "content": "only-one"}, {"role": "assistant", "content": "only-two"}]
    manager.session_store.save(
        SessionRecord(session_id=sid, workspace=str(ws), model="test", mode="auto", messages=list(msgs))
    )
    f_ok = ws / "ok.txt"
    f_ok.write_text("orig\n", encoding="utf-8")
    rec_ok = manager.recovery.for_session(sid)
    run_ok = rec_ok.begin_turn("run-no-trunc", pre_turn_message_count=10)
    rec_ok.snapshot(f_ok, source="write_file")
    f_ok.write_text("mod\n", encoding="utf-8")

    rew = rewind_turn_files(
        f"chk-{run_ok}",
        dry_run=False,
        restore_mode="files_and_conversation",
        store=manager.recovery,
        manager=manager,
    )
    assert rew["ok"] is True
    assert f_ok.read_text(encoding="utf-8") == "orig\n"
    assert rew["conversation_truncated"] is False
    assert rew["conversation_rewound"]["rewound"] is False
    assert rew["conversation_rewound"]["truncated"] is False
    assert len(manager.session_store.load(sid).messages) == 2
