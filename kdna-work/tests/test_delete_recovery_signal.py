"""G2 ② — every delete says whether it can be put back, and why not when it cannot.

RED before this change, and the red is the defect itself: the covered shape (one ``rm`` with
literal paths) returned ``recoverable: True`` and said so in its output, while a wildcard or
chained delete returned plain success with **no** signal at all — so the reader learned "deletes
here can be undone" and never saw the counterexample. These tests drive the real ``run_shell``
tool, so they fail on the old result by observation (``KeyError: 'delete_recovery'``) rather than
by import error.

They also pin what the unit must not become: a second gate. The command still runs, the trash is
still created for the covered shape, and no reason contradicts the behaviour.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from coworker.recovery import RecoveryStore
from coworker.recovery_delete_signal import REASON_TEXT, delete_recovery_note
from coworker.tools.shell import LocalExecutor, shell_tools


def _run_shell(cwd: Path, store):
    tools = shell_tools(LocalExecutor(cwd=str(cwd)), recovery=store)
    return next(t for t in tools if getattr(t, "__name__", "") == "run_shell")


def _store(tmp_path: Path, *, enabled: bool = True) -> RecoveryStore:
    return RecoveryStore(tmp_path / "recovery", enabled=enabled)


# --------------------------------------------------------------------------- #
# the silence that was the defect
# --------------------------------------------------------------------------- #


def test_a_wildcard_delete_says_it_cannot_be_put_back(tmp_path):
    store = _store(tmp_path)
    for name in ("a.log", "b.log", "c.log"):
        (tmp_path / name).write_text("x")
    result = _run_shell(tmp_path, store)("rm -f *.log")

    note = result["delete_recovery"]
    assert note["recoverable"] is False and result["recoverable"] is False
    assert note["reason"] == "shape_not_covered"
    assert note["unknown_count"] is True, "the target set could not be established statically"
    assert note["text"] == REASON_TEXT["shape_not_covered"]
    assert note["text"] in result["output"], "the person-visible text must carry it too"
    # Disclosure, not a gate: the delete really happened and nothing was set aside.
    assert not list(tmp_path.glob("*.log")) and store.list_trash() == []


def test_a_chained_delete_says_it_cannot_be_put_back(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b.txt").write_text("b")
    result = _run_shell(tmp_path, store)("rm a.txt && rm b.txt")

    note = result["delete_recovery"]
    assert note["reason"] == "shape_not_covered" and note["recoverable"] is False
    assert not (tmp_path / "a.txt").exists() and not (tmp_path / "b.txt").exists()
    assert store.list_trash() == []


def test_an_erase_without_rm_names_that_reason(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "junk.tmp").write_text("x")
    result = _run_shell(tmp_path, store)("find . -name '*.tmp' -delete")

    note = result["delete_recovery"]
    assert note["reason"] == "erase_without_rm" and note["recoverable"] is False
    assert not (tmp_path / "junk.tmp").exists()


def test_a_delete_outside_the_working_directory_names_that_reason(tmp_path):
    store = _store(tmp_path)
    outside = Path(tempfile.mkdtemp()) / "outside.txt"
    outside.write_text("x")
    result = _run_shell(tmp_path, store)(f"rm -f {outside}")

    note = result["delete_recovery"]
    assert note["reason"] == "target_outside_working_directory"
    assert note["paths"] == [str(outside)]
    assert not outside.exists(), "the ordinary, non-recoverable path still ran"


def test_a_disabled_recovery_layer_is_named_as_the_reason(tmp_path):
    """The most actionable refusal: the shape may be coverable and the fix is turning it on."""
    store = _store(tmp_path, enabled=False)
    (tmp_path / "victim.txt").write_text("bye")
    result = _run_shell(tmp_path, store)("rm victim.txt")

    note = result["delete_recovery"]
    assert note["reason"] == "recovery_disabled" and note["recoverable"] is False
    assert not (tmp_path / "victim.txt").exists()


# --------------------------------------------------------------------------- #
# what the unit must not change
# --------------------------------------------------------------------------- #


def test_the_covered_shape_keeps_its_own_signal(tmp_path):
    """Deliberately asymmetric: the covered path already announces itself (`recoverable: true`
    plus the "moved … (recoverable — not erased)" line), so this unit adds nothing there."""
    store = _store(tmp_path)
    (tmp_path / "victim.txt").write_text("bye")
    result = _run_shell(tmp_path, store)("rm victim.txt")

    assert result["recoverable"] is True and result["trash_ids"]
    assert "delete_recovery" not in result
    assert "recoverable" in result["output"]
    assert len(store.list_trash()) == 1


def test_a_command_that_deletes_nothing_gets_no_note(tmp_path):
    result = _run_shell(tmp_path, _store(tmp_path))("ls -la")
    assert "delete_recovery" not in result
    assert delete_recovery_note("ls -la", cwd=str(tmp_path)) is None
    assert delete_recovery_note("", cwd=str(tmp_path)) is None


def test_the_note_does_not_touch_the_batch_delete_gate(tmp_path):
    """The permission layer's bulk gate is a different mechanism and stays untouched."""
    from coworker.recovery import DEFAULT_BATCH_DELETE_THRESHOLD, batch_delete_reason

    command = "rm " + " ".join(f"f{index}.txt" for index in range(DEFAULT_BATCH_DELETE_THRESHOLD + 1))
    assert batch_delete_reason(command, DEFAULT_BATCH_DELETE_THRESHOLD)
    # …and the note for that same command is the happy one: bulk and recoverable are orthogonal.
    note = delete_recovery_note(command, cwd="/work", recovery=_store(tmp_path))
    assert note["recoverable"] is True and note["reason"] == "trashed"
    assert note["count"] == DEFAULT_BATCH_DELETE_THRESHOLD + 1


# --------------------------------------------------------------------------- #
# the decision point — the card, where the fact can still change the answer
# --------------------------------------------------------------------------- #


def _bulk_decision(command: str):
    """What the permission engine tells the person about a bulk delete it will not auto-run."""
    from coworker.permissions import Mode, PermissionEngine

    engine = PermissionEngine(workspace_root=Path("/work"), mode=Mode.AUTO)
    return engine.evaluate("run_shell", {"command": command})


def test_the_card_says_a_wildcard_delete_cannot_be_put_back():
    decision = _bulk_decision("rm -f *.log")
    assert decision.needs_user is True and decision.allowed is False
    assert "批量删除：" in decision.reason, "the existing bulk reason must stay"
    assert "不能放回" in decision.reason


def test_the_card_says_a_bulk_literal_delete_can_be_put_back():
    # Symbolic rather than "12": the gate's number is a configurable default (Track G · G2 ③ moved
    # it to 50), and this test is about the clause, not about the threshold.
    from coworker.recovery import DEFAULT_BATCH_DELETE_THRESHOLD

    command = "rm " + " ".join(
        f"f{i}.txt" for i in range(DEFAULT_BATCH_DELETE_THRESHOLD + 1)
    )
    decision = _bulk_decision(command)
    assert decision.needs_user is True
    # The positive clause carries its own condition, because a permission check has no cwd and the
    # trash rewrite also requires the targets to be inside the command's working directory.
    assert "可以移进回收站" in decision.reason and "前提是目标都在命令自己的工作目录内" in decision.reason


def test_the_card_clause_is_silent_for_a_command_that_deletes_nothing():
    from coworker.recovery_delete_signal import card_clause

    assert card_clause("ls -la") == ""
    assert card_clause("echo hi") == ""


# --------------------------------------------------------------------------- #
# the reason table itself
# --------------------------------------------------------------------------- #


def test_every_reason_the_note_can_return_has_one_sentence(tmp_path):
    store = _store(tmp_path)
    covered = delete_recovery_note("rm a.txt", cwd="/work", recovery=store)
    disabled = delete_recovery_note("rm a.txt", cwd="/work", recovery=_store(tmp_path, enabled=False))
    shapes = delete_recovery_note("rm *.log", cwd="/work", recovery=store)
    erases = delete_recovery_note("find . -delete", cwd="/work", recovery=store)
    outside = delete_recovery_note("rm /elsewhere/x", cwd="/work", recovery=store)
    for note in (covered, disabled, shapes, erases, outside):
        assert note["reason"] in REASON_TEXT
        assert note["text"].strip() == REASON_TEXT[note["reason"]]
        assert note["text"].strip().endswith(("。", "."))
    assert {note["reason"] for note in (covered, disabled, shapes, erases, outside)} == set(REASON_TEXT)
