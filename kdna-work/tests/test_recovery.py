"""阶段 11 recoverability gate — pre-change snapshots, trash-style delete, batch-delete threshold.

The three mechanisms are orthogonal to isolation and approval (they answer "how do I get it
back"), so each is asserted on its own: a snapshot can be restored over a change, a delete moves
bytes instead of erasing them, and a bulk delete cannot slip past the human. The shell path is
exercised through the real ``run_shell`` tool so the test proves the wiring, not just the store.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

from coworker.tools import schema as ai
import pytest

from coworker.engine import TurnEngine
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.recovery import (
    DEFAULT_BATCH_DELETE_THRESHOLD,
    RecoveryError,
    RecoveryStore,
    RetentionPolicy,
    batch_delete_reason,
    delete_targets,
    make_recovery_store,
    simple_rm_targets,
    write_targets,
)
from coworker.tools import ToolRegistry
from coworker.tools.shell import LocalExecutor, shell_tools


def _store(tmp_path: Path, **kwargs) -> RecoveryStore:
    return RecoveryStore(tmp_path / "recovery", **kwargs)


def test_snapshot_through_file_link_restores_target_and_keeps_link(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "original.txt"
    target.write_text("before")
    link = tmp_path / "shortcut.txt"
    link.symlink_to(target)
    store.begin_turn("linked-write")
    snapshot = store.snapshot(link, source="write_file")
    link.write_text("after")

    store.restore_snapshot(snapshot.id)

    assert target.read_text() == "before"
    assert link.is_symlink() and link.readlink() == target
    assert link.read_text() == "before"


def test_snapshot_through_directory_link_restores_target_and_keeps_link(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "original-dir"
    target.mkdir()
    (target / "notes.txt").write_text("before")
    link = tmp_path / "shortcut-dir"
    link.symlink_to(target, target_is_directory=True)
    store.begin_turn("linked-directory-write")
    snapshot = store.snapshot(link, source="run_shell")
    (link / "notes.txt").write_text("after")

    store.restore_snapshot(snapshot.id)

    assert (target / "notes.txt").read_text() == "before"
    assert link.is_symlink() and link.readlink() == target


def test_snapshot_target_and_link_share_first_write_snapshot(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "original.txt"
    target.write_text("before")
    link = tmp_path / "shortcut.txt"
    link.symlink_to(target)
    store.begin_turn("same-target")
    first = store.snapshot(target)
    target.write_text("after")

    assert store.snapshot(link) is None
    store.restore_snapshot(first.id)
    assert target.read_text() == "before" and link.is_symlink()


async def _collect(engine: TurnEngine, text: str):
    return [event async for event in engine.run(text)]


# --------------------------------------------------------------------------- #
# snapshots
# --------------------------------------------------------------------------- #


def test_snapshot_is_restorable(tmp_path):
    store = _store(tmp_path)
    store.begin_turn("t1")
    target = tmp_path / "notes.txt"
    target.write_text("before")
    record = store.snapshot(target, reason="pre-modification", source="write_file")
    assert record is not None and record.bytes == len("before")
    target.write_text("after")
    assert target.read_text() == "after"
    store.restore_snapshot(record.id)
    assert target.read_text() == "before"
    # Where it lands is the point: inside the recovery store (state-dir data), not next to the
    # file it protects.
    assert Path(record.dst).is_relative_to(store.root)


def test_restore_preserves_an_external_edit_across_reopen(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "简报.md"
    first = "# 活动简报\n周六 14:00\n地点待定\n".encode()
    target.write_bytes(first)
    snapshot = store.snapshot(target, reason="pre-modification", source="write_file")
    target.write_bytes(first.replace(b"14:00", b"16:30"))
    edited = target.read_bytes() + "我的备注：先在门口签到。\n".encode()
    target.write_bytes(edited)

    _store(tmp_path).restore_snapshot(snapshot.id)

    assert target.read_bytes() == first
    reopened = _store(tmp_path)
    backups = [row for row in reopened.list_snapshots() if row["id"] != snapshot.id]
    assert len(backups) == 1
    backup = backups[0]
    assert backup["reason"] == "pre-restore"
    assert backup["src"] == str(target.resolve())
    assert Path(backup["dst"]).read_bytes() == edited
    reopened.restore_snapshot(backup["id"])
    assert target.read_bytes() == edited
    assert Path(snapshot.dst).read_bytes() == first


def test_failed_snapshot_copy_leaves_current_file_untouched(tmp_path, monkeypatch):
    store = _store(tmp_path)
    target = tmp_path / "notes.txt"
    target.write_bytes(b"before")
    snapshot = store.snapshot(target)
    target.write_bytes(b"after with a manual edit")
    copy_file = shutil.copy2

    def failing_copy(source, destination, **kwargs):
        if Path(source) == Path(snapshot.dst):
            Path(destination).write_bytes(b"partial copy")
            raise OSError("injected copy failure")
        return copy_file(source, destination, **kwargs)

    monkeypatch.setattr(shutil, "copy2", failing_copy)

    with pytest.raises((OSError, RecoveryError), match="injected copy failure"):
        store.restore_snapshot(snapshot.id)

    assert target.read_bytes() == b"after with a manual edit"
    assert Path(snapshot.dst).read_bytes() == b"before"
    assert not list(tmp_path.glob(".kdna-restore-*"))


def test_restore_refuses_when_the_current_file_changes_while_being_saved(tmp_path, monkeypatch):
    store = _store(tmp_path)
    target = tmp_path / "notes.txt"
    target.write_bytes(b"before")
    snapshot = store.snapshot(target)
    target.write_bytes(b"after")
    copy_file = shutil.copy2

    def copy_during_edit(source, destination, **kwargs):
        copied = copy_file(source, destination, **kwargs)
        if Path(source) == target:
            target.write_bytes(b"a newer manual edit during restore")
        return copied

    monkeypatch.setattr(shutil, "copy2", copy_during_edit)

    with pytest.raises(RecoveryError, match="destination changed"):
        store.restore_snapshot(snapshot.id)

    assert target.read_bytes() == b"a newer manual edit during restore"


def test_failed_directory_install_puts_current_directory_back(tmp_path, monkeypatch):
    store = _store(tmp_path)
    target = tmp_path / "drafts"
    target.mkdir()
    draft = target / "notes.txt"
    draft.write_bytes(b"before")
    snapshot = store.snapshot(target)
    draft.write_bytes(b"after with a manual edit")
    replace = os.replace

    def fail_to_install(source, destination):
        if Path(source).name == "replacement" and Path(destination) == target:
            raise PermissionError("injected directory install failure")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_to_install)

    with pytest.raises(PermissionError, match="injected directory install failure"):
        store.restore_snapshot(snapshot.id)

    assert draft.read_bytes() == b"after with a manual edit"
    assert (Path(snapshot.dst) / "notes.txt").read_bytes() == b"before"
    assert not list(tmp_path.glob(".kdna-restore-*"))


def test_restore_does_not_overwrite_when_recovery_is_disabled(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "notes.txt"
    target.write_bytes(b"before")
    snapshot = store.snapshot(target)
    target.write_bytes(b"after with a manual edit")
    disabled = _store(tmp_path, enabled=False)

    with pytest.raises(RecoveryError, match="store disabled"):
        disabled.restore_snapshot(snapshot.id)

    assert target.read_bytes() == b"after with a manual edit"
    assert len(disabled.list_snapshots()) == 1
    target.unlink()
    disabled.restore_snapshot(snapshot.id)
    assert target.read_bytes() == b"before"


def test_snapshot_is_taken_once_per_turn(tmp_path):
    store = _store(tmp_path)
    store.begin_turn("t1")
    target = tmp_path / "a.txt"
    target.write_text("v1")
    assert store.snapshot(target) is not None
    # Same turn, same path: no second copy (WorkBuddy's "每轮首次改前快照").
    assert store.snapshot(target) is None
    # A new turn snapshots again, because the file may have moved on.
    store.begin_turn("t2")
    assert store.snapshot(target) is not None


def test_missing_path_has_nothing_to_snapshot(tmp_path):
    store = _store(tmp_path)
    store.begin_turn("t1")
    assert store.snapshot(tmp_path / "does-not-exist.txt") is None


def test_snapshot_refuses_to_copy_the_recovery_root(tmp_path):
    store = _store(tmp_path)
    store.begin_turn("t1")
    with pytest.raises(RecoveryError):
        store.snapshot(store.root)


def test_snapshot_retention_prunes_oldest_runs(tmp_path):
    store = _store(tmp_path, retention=RetentionPolicy(keep_snapshot_runs=2))
    for index in range(4):
        store.begin_turn(f"run{index}")
        (tmp_path / f"f{index}.txt").write_text("x")
        store.snapshot(tmp_path / f"f{index}.txt")
    runs = {p.name for p in store.snapshots_dir.iterdir() if p.is_dir()}
    assert runs == {"run3", "run2"}, runs


# --------------------------------------------------------------------------- #
# trash + restore + empty
# --------------------------------------------------------------------------- #


def test_delete_moves_to_trash_and_can_be_restored(tmp_path):
    store = _store(tmp_path)
    victim = tmp_path / "report.md"
    victim.write_text("important")
    entry = store.trash(victim, reason="rm")
    assert not victim.exists()  # moved, not erased
    assert store.list_trash()[0]["id"] == entry.id
    store.restore(entry.id)
    assert victim.read_text() == "important"
    assert store.list_trash() == []


def test_delete_moves_a_directory_too(tmp_path):
    store = _store(tmp_path)
    folder = tmp_path / "build"
    folder.mkdir()
    (folder / "out.bin").write_text("data")
    entry = store.trash(folder)
    assert entry.is_dir and not folder.exists()
    store.restore(entry.id)
    assert (folder / "out.bin").read_text() == "data"


def test_restore_refuses_to_clobber_a_new_file(tmp_path):
    store = _store(tmp_path)
    victim = tmp_path / "x.txt"
    victim.write_text("old")
    entry = store.trash(victim)
    victim.write_text("new")
    with pytest.raises(RecoveryError):
        store.restore(entry.id)
    assert victim.read_text() == "new"  # untouched
    store.restore(entry.id, overwrite=True)
    assert victim.read_text() == "old"


def test_empty_trash_is_the_only_thing_that_erases(tmp_path):
    store = _store(tmp_path)
    a = tmp_path / "a.txt"
    a.write_text("a")
    store.trash(a)
    assert store.status()["trash_entries"] == 1
    result = store.empty_trash()
    assert result["ok"] and result["removed"] == 1
    assert store.list_trash() == []
    assert not a.exists()


def test_trash_is_never_auto_pruned(tmp_path):
    store = _store(tmp_path, retention=RetentionPolicy(keep_snapshot_runs=1))
    victim = tmp_path / "keep.txt"
    victim.write_text("keep")
    entry = store.trash(victim)
    for index in range(3):
        store.begin_turn(f"r{index}")
        (tmp_path / f"f{index}").write_text("x")
        store.snapshot(tmp_path / f"f{index}")
    assert [e["id"] for e in store.list_trash()] == [entry.id]


def test_disabled_store_refuses_a_plain_delete(tmp_path):
    store = _store(tmp_path, enabled=False)
    victim = tmp_path / "x.txt"
    victim.write_text("x")
    with pytest.raises(RecoveryError):
        store.trash(victim)
    assert victim.exists()


# --------------------------------------------------------------------------- #
# batch-delete threshold
# --------------------------------------------------------------------------- #


def test_delete_target_counting():
    assert delete_targets("ls -la") is None
    assert delete_targets("rm -rf build").count == 1
    assert delete_targets("rm a b c").count == 3
    assert delete_targets("rm *.log").unknown is True
    assert delete_targets("find . -delete").unknown is True


def test_batch_delete_reason_over_and_under_threshold():
    under = "rm " + " ".join(f"f{i}" for i in range(DEFAULT_BATCH_DELETE_THRESHOLD))
    over = "rm " + " ".join(f"f{i}" for i in range(DEFAULT_BATCH_DELETE_THRESHOLD + 1))
    assert batch_delete_reason(under, DEFAULT_BATCH_DELETE_THRESHOLD) is None
    reason = batch_delete_reason(over, DEFAULT_BATCH_DELETE_THRESHOLD)
    assert reason and "超过批量删除阈值" in reason
    assert batch_delete_reason("rm *.log", DEFAULT_BATCH_DELETE_THRESHOLD) is not None


def test_engine_escalates_a_bulk_delete_even_in_auto_mode(tmp_path):
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO)
    # Symbolic on purpose: this test is about the gate existing, not about the number, so it must
    # not bake the default in. (It did, and Track G · G2 ③ moving the default to 50 is what found
    # it — the fix is here rather than a second literal.)
    over = "rm " + " ".join(f"f{i}" for i in range(DEFAULT_BATCH_DELETE_THRESHOLD + 1))
    decision = eng.evaluate("run_shell", {"command": over}, None)
    assert not decision.allowed and decision.needs_user, decision
    assert not decision.hard_floor, "a bulk delete is a prompt, not a terminal refusal"


def test_within_threshold_delete_still_runs_in_auto_mode(tmp_path):
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO)
    assert eng.evaluate("run_shell", {"command": "rm -rf build dist"}, None).allowed
    assert not eng.evaluate("run_shell", {"command": "rm -rf build dist"}, None).needs_user


def test_threshold_is_configurable(tmp_path):
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO, batch_delete_threshold=1)
    assert eng.evaluate("run_shell", {"command": "rm a b"}, None).needs_user


def test_hard_floor_still_wins_over_the_batch_rule(tmp_path):
    # `rm -rf /` is one target, so the batch rule says nothing; the hard floor must still refuse
    # it terminally (no prompt) — the recoverability layer never weakens that.
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO)
    decision = eng.evaluate("run_shell", {"command": "rm -rf /"}, None)
    assert not decision.allowed
    assert decision.hard_floor == "recursive_delete_protected_root"
    assert decision.needs_user is False


# --------------------------------------------------------------------------- #
# shell path: `rm` becomes a trash move
# --------------------------------------------------------------------------- #


def _run_shell(store: RecoveryStore, cwd: Path):
    tools = shell_tools(LocalExecutor(cwd=str(cwd)), recovery=store)
    return next(t for t in tools if getattr(t, "__name__", "") == "run_shell")


def test_simple_rm_is_recoverable(tmp_path):
    store = _store(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("bye")
    run_shell = _run_shell(store, tmp_path)
    result = run_shell("rm victim.txt")
    assert result["recoverable"] is True
    assert result["exit_code"] == 0
    assert not victim.exists()
    entries = store.list_trash()
    assert len(entries) == 1 and entries[0]["src"].endswith("victim.txt")
    store.restore(entries[0]["id"])
    assert victim.read_text() == "bye"


def test_rm_with_a_wildcard_is_not_reported_as_recoverable(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.log").write_text("a")
    run_shell = _run_shell(store, tmp_path)
    # The wildcard shape is outside SHELL_TRASH_COVERAGE: it must not be claimed as recoverable.
    result = run_shell("rm -f *.log")
    assert not result.get("recoverable")
    assert store.list_trash() == []


def test_rm_outside_the_command_cwd_is_not_rewritten(tmp_path):
    store = _store(tmp_path)
    outside = Path(tempfile.mkdtemp()) / "outside.txt"
    outside.write_text("x")
    run_shell = _run_shell(store, tmp_path)
    result = run_shell(f"rm -f {outside}")
    assert not result.get("recoverable")
    assert store.list_trash() == []
    assert not outside.exists()  # the normal (non-recoverable) path ran


def test_simple_rm_targets_only_covers_the_plain_shape():
    assert simple_rm_targets("rm -rf build dist") == ["build", "dist"]
    assert simple_rm_targets("rm *.log") is None
    assert simple_rm_targets("rm a && rm b") is None
    assert simple_rm_targets("echo hi") is None


# --------------------------------------------------------------------------- #
# engine: snapshot before a write tool runs
# --------------------------------------------------------------------------- #


class _Provider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _write_engine(tmp_path: Path, store: RecoveryStore) -> TurnEngine:
    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(tmp_path), allow_write=True))
    engine = TurnEngine(
        provider=_Provider(
            [
                AssistantTurn(
                    tool_calls=[
                        ToolCall(
                            id="c1",
                            name="write_file",
                            arguments={"path": "notes.txt", "content": "new"},
                        )
                    ],
                    finish_reason="tool_calls",
                ),
                AssistantTurn(text="done", finish_reason="stop"),
            ]
        ),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="gpt-x",
    )
    engine.recovery = store
    return engine


def test_engine_snapshots_a_file_before_overwriting_it(tmp_path):
    target = tmp_path / "notes.txt"
    target.write_text("old")
    store = _store(tmp_path)
    engine = _write_engine(tmp_path, store)
    asyncio.run(_collect(engine, "rewrite notes"))
    assert target.read_text() == "new"
    snapshots = store.list_snapshots()
    assert len(snapshots) == 1 and snapshots[0]["src"].endswith("notes.txt")
    store.restore_snapshot(snapshots[0]["id"])
    assert target.read_text() == "old"


def test_write_targets_parses_patch_envelopes_and_diffs():
    assert write_targets("write_file", {"path": "a/b.py"}) == ["a/b.py"]
    assert write_targets("replace_in_file", {"path": "x.py"}) == ["x.py"]
    envelope = "\n".join(
        [
            "*** " + "Begin Patch",
            "*** " + "Update File: a/b.py",
            "*** " + "Add File: c.txt",
            "*** " + "End Patch",
            "",
        ]
    )
    assert write_targets("apply_patch", {"patch": envelope}) == ["a/b.py", "c.txt"]
    diff = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n"
    assert write_targets("apply_unified_diff", {"diff": diff}) == ["x.py"]
    assert write_targets("run_shell", {"command": "rm x"}) == []


# --------------------------------------------------------------------------- #
# configuration + the surface
# --------------------------------------------------------------------------- #


def test_make_recovery_store_reads_settings(tmp_path, monkeypatch):
    store = make_recovery_store({"root": str(tmp_path / "r"), "enabled": False})
    assert store.enabled is False
    assert store.root == (tmp_path / "r").resolve()
    # Default root is the state dir, never the workspace (snapshots must not pollute a repo).
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    from coworker.secrets import state_dir

    assert make_recovery_store({}).root == (state_dir() / "recovery").resolve()


def test_recovery_routes_expose_status_and_empty(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager, create_app

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    # Put one entry in the trash so the surface has something to report and then clear.
    victim = tmp_path / "stale.txt"
    victim.write_text("x")
    manager.recovery.trash(victim)
    with TestClient(create_app(manager)) as client:
        body = client.get("/v1/recovery").json()
        assert body["trash_entries"] == 1
        assert body["batch_delete_threshold"] == DEFAULT_BATCH_DELETE_THRESHOLD
        assert body["trash_never_auto_pruned"] is True
        assert body["review"]["enabled"] is False
        assert len(body["review"]["coverage"]["not_covered"]) >= 1
        # The recovery layer also discloses its own scope (including what it does not cover).
        assert body["recovery_coverage"]["not_covered"]
        assert body["shell_trash_coverage"]["not_recoverable"]
        assert client.post("/v1/recovery/empty").json()["removed"] == 1
        assert client.get("/v1/recovery").json()["trash_entries"] == 0


# --------------------------------------------------------------------------- #
# 阶段 13 audit fix P0-3 — retry/resume snapshot, per-session isolation,
# the second permanent-delete path
# --------------------------------------------------------------------------- #


def _engine_with_turns(tmp_path: Path, store: RecoveryStore, turns) -> TurnEngine:
    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(tmp_path), allow_write=True))
    engine = TurnEngine(
        provider=_Provider(turns),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="gpt-x",
    )
    engine.recovery = store
    engine.audit_sink = lambda row: None
    return engine


def _write_call(content: str, *, call_id: str = "c1") -> AssistantTurn:
    return AssistantTurn(
        tool_calls=[
            ToolCall(
                id=call_id,
                name="write_file",
                arguments={"path": "note.txt", "content": content},
            )
        ],
        finish_reason="tool_calls",
    )


async def _drain(agen):
    return [event async for event in agen]


def test_retry_opens_its_own_snapshot_run(tmp_path):
    """RED before the fix: `retry()` re-drove the tool loop without `begin_turn()`, so the
    retried write had no pre-change snapshot (probe_recovery_turns: snapshots stayed at 1).
    """
    note = tmp_path / "note.txt"
    note.write_text("original")
    store = _store(tmp_path)
    engine = _engine_with_turns(
        tmp_path,
        store,
        [
            _write_call("turn-one"),
            AssistantTurn(text="done", finish_reason="stop"),
            _write_call("turn-two"),
            AssistantTurn(text="done", finish_reason="stop"),
        ],
    )
    asyncio.run(_drain(engine.run("go")))
    assert note.read_text() == "turn-one"
    assert len(store.list_snapshots()) == 1

    engine.messages.append({"role": "notice", "kind": "error", "text": "boom"})
    asyncio.run(_drain(engine.retry()))

    assert note.read_text() == "turn-two"
    snapshots = store.list_snapshots()
    assert len(snapshots) == 2, "the retried turn took no pre-change snapshot"
    assert len({s["run"] for s in snapshots}) == 2, "retry reused the previous run id"
    store.restore_snapshot(snapshots[-1]["id"])
    assert note.read_text() == "turn-one", "the retry snapshot captured the wrong content"


def test_resume_opens_its_own_snapshot_run(tmp_path):
    """The same gap existed on the durable-resume path, which also executes tool-calls."""
    import json

    note = tmp_path / "note.txt"
    note.write_text("original")
    store = _store(tmp_path)
    engine = _engine_with_turns(
        tmp_path, store, [AssistantTurn(text="done", finish_reason="stop")]
    )
    engine.messages.extend(
        [
            {"role": "user", "content": "go"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps(
                                {"path": "note.txt", "content": "resumed"}
                            ),
                        },
                    }
                ],
            },
        ]
    )
    asyncio.run(_drain(engine.resume()))
    assert note.read_text() == "resumed"
    snapshots = store.list_snapshots()
    assert len(snapshots) == 1, "the resumed turn took no pre-change snapshot"
    store.restore_snapshot(snapshots[0]["id"])
    assert note.read_text() == "original"


def test_two_sessions_do_not_clobber_each_others_snapshot_bookkeeping(tmp_path):
    """RED before the fix: one shared store meant session B's `begin_turn()` cleared session
    A's already-snapshotted set, so A re-snapshotted an already-modified file and a "restore"
    put the *modified* bytes back (probe_recovery_turns, second half).
    """
    store = _store(tmp_path)
    shared = tmp_path / "shared.txt"
    shared.write_text("v0")

    session_a = store.for_session("session-A")
    session_b = store.for_session("session-B")
    assert session_a is not session_b
    assert store.for_session("session-A") is session_a, "one view per session id"

    session_a.begin_turn("A-turn1")
    first = session_a.snapshot(shared, reason="A first write")
    assert first is not None
    shared.write_text("v1")

    # B starts its turn *while* A's is still open.
    session_b.begin_turn("B-turn1")
    b_snapshot = session_b.snapshot(shared, reason="B first write")

    # A writes again inside the SAME turn: the path is already covered, whatever B did.
    again = session_a.snapshot(shared, reason="A second write")
    assert again is None, "another session's begin_turn cleared A's snapshot bookkeeping"

    session_a.restore_snapshot(first.id)
    assert shared.read_text() == "v0", "restore put the modified bytes back"
    # B's own snapshot is its own view of the same file, in its own run.
    assert b_snapshot is not None and b_snapshot.run == "B-turn1"
    assert {s["run"] for s in store.list_snapshots()} >= {"A-turn1", "B-turn1"}


def test_the_manager_hands_each_session_its_own_recovery_view(tmp_path, monkeypatch):
    """The wiring, not just the class: two engines from one manager must not share state."""
    from coworker.server import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    engine_a = manager.get_engine("sess-a", agent="chat")
    engine_b = manager.get_engine("sess-b", agent="chat")

    assert engine_a.recovery is not engine_b.recovery
    assert engine_a.recovery._seen is not engine_b.recovery._seen
    # …while the bytes, the manifest and the lock stay home-wide.
    assert engine_a.recovery.root == engine_b.recovery.root == manager.recovery.root
    assert engine_a.recovery._lock is manager.recovery._lock
    # A rebuilt engine for the same session keeps that session's turn bookkeeping.
    assert manager.get_engine("sess-a", agent="chat").recovery is engine_a.recovery


def test_prune_names_itself_as_a_permanent_delete_path(tmp_path):
    """The second permanent-delete path is recorded, not silent, and documented as such."""
    from coworker.recovery import RECOVERY_COVERAGE

    store = _store(tmp_path, retention=RetentionPolicy(keep_snapshot_runs=1))
    for index in range(3):
        victim = tmp_path / f"f{index}.txt"
        victim.write_text("x")
        store.begin_turn(f"run{index}")
        store.snapshot(victim)

    prunes = [e for e in store._events() if e.get("kind") == "prune"]
    assert prunes, "retention deleted snapshot runs without recording it"
    removed = {run for row in prunes for run in row["removed_runs"]}
    on_disk = {p.name for p in store.snapshots_dir.iterdir() if p.is_dir()}
    assert removed and not (removed & on_disk), (removed, on_disk)

    paths = RECOVERY_COVERAGE["permanent_delete_paths"]
    assert any("empty_trash" in entry for entry in paths)
    assert any("prune" in entry for entry in paths)
    # The trash is still never auto-pruned — only the snapshot store is bounded.
    assert store.retention.trash_auto_prune is False
