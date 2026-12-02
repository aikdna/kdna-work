"""G2 ③ — the batch-delete threshold's default, and the half of it that must not move with it.

The Owner spec (Track G · G2 ③) sets this default to 50. Two things are worth pinning, and they
are different in kind:

* the **number** governs one narrow band — a strictly enumerated `rm` whose target count the
  parser can establish — and that band is the one the shell path turns into a recoverable trash
  move, so raising it to 50 does not hand anything irreversible to an auto-allow;
* the **fail-closed half** does not move with the number at all: a delete whose targets cannot be
  established statically (wildcards, chaining, pipes, substitution, a nested shell,
  `find -delete`) is escalated to a person whatever the threshold is.

RED against the old default of 10: the literal-50 case was interrupted and the card named 10.
These tests drive the real permission engine and the real shell tool, so they fail by observation.
"""

from __future__ import annotations

from pathlib import Path

from coworker.permissions import Mode, PermissionEngine
from coworker.recovery import DEFAULT_BATCH_DELETE_THRESHOLD, RecoveryStore, batch_delete_reason
from coworker.tools.shell import LocalExecutor, shell_tools


def _engine(tmp_path: Path, **kwargs) -> PermissionEngine:
    return PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO, **kwargs)


def _literal_delete(count: int) -> str:
    return "rm " + " ".join(f"f{index}.txt" for index in range(count))


# --------------------------------------------------------------------------- #
# the number, and the band it actually governs
# --------------------------------------------------------------------------- #


def test_the_default_is_the_number_the_owner_spec_names():
    """A value the spec states is a requirement, not an implementation detail.

    Deliberately absolute: every other test in this file is symbolic so it survives a change of
    policy, and that robustness is exactly why the one policy value itself needs pinning — nothing
    else would notice a silent revert to the older, stricter default.
    """
    assert DEFAULT_BATCH_DELETE_THRESHOLD == 50, "Owner spec (Track G · G2 ③) names 50"


def test_a_twelve_path_delete_no_longer_asks(tmp_path):
    """The absolute band the spec opens: twelve enumerable paths used to be interrupted."""
    decision = _engine(tmp_path).evaluate("run_shell", {"command": _literal_delete(12)}, None)
    assert decision.allowed and not decision.needs_user, decision


def test_fifty_one_paths_ask(tmp_path):
    decision = _engine(tmp_path).evaluate("run_shell", {"command": _literal_delete(51)}, None)
    assert decision.needs_user and not decision.allowed


def test_a_literal_delete_at_the_threshold_still_runs(tmp_path):
    """The band 11–50 is what the spec's number opens up; at the number itself it must not ask."""
    decision = _engine(tmp_path).evaluate(
        "run_shell", {"command": _literal_delete(DEFAULT_BATCH_DELETE_THRESHOLD)}, None
    )
    assert decision.allowed and not decision.needs_user, decision


def test_one_path_over_the_threshold_asks_and_names_the_number(tmp_path):
    decision = _engine(tmp_path).evaluate(
        "run_shell", {"command": _literal_delete(DEFAULT_BATCH_DELETE_THRESHOLD + 1)}, None
    )
    assert not decision.allowed and decision.needs_user
    assert f"超过批量删除阈值 {DEFAULT_BATCH_DELETE_THRESHOLD}" in decision.reason


def test_the_default_is_ninety_nine_percent_useless_without_its_config_escape(tmp_path):
    """A one-line rollback for an operator who wants the older, stricter behaviour."""
    stricter = _engine(tmp_path, batch_delete_threshold=10)
    decision = stricter.evaluate("run_shell", {"command": _literal_delete(11)}, None)
    assert decision.needs_user and not decision.allowed


# --------------------------------------------------------------------------- #
# the half that must not move with the number
# --------------------------------------------------------------------------- #


def test_an_uncountable_delete_is_escalated_whatever_the_number_is(tmp_path):
    for threshold in (1, DEFAULT_BATCH_DELETE_THRESHOLD, 10_000):
        engine = _engine(tmp_path, batch_delete_threshold=threshold)
        decision = engine.evaluate("run_shell", {"command": "rm -f *.log"}, None)
        assert decision.needs_user and not decision.allowed, (
            f"a wildcard delete must not become auto-runnable at threshold {threshold}"
        )
        assert not decision.hard_floor, "it is a prompt, not a terminal refusal"


def test_the_uncountable_reason_does_not_depend_on_the_number(tmp_path):
    reason = batch_delete_reason("rm -f *.log", DEFAULT_BATCH_DELETE_THRESHOLD)
    assert reason and "无法与批量删除阈值" in reason


# --------------------------------------------------------------------------- #
# why the wider band is still safe: those bytes are recoverable, and say so
# --------------------------------------------------------------------------- #


def _run_shell(cwd: Path, store):
    tools = shell_tools(LocalExecutor(cwd=str(cwd)), recovery=store)
    return next(t for t in tools if getattr(t, "__name__", "") == "run_shell")


def test_the_band_the_number_opens_is_a_recoverable_move(tmp_path):
    """The band's delete really is a trash move, not an erase — this is what makes it safe."""
    store = RecoveryStore(tmp_path / "recovery")
    for index in range(DEFAULT_BATCH_DELETE_THRESHOLD):
        (tmp_path / f"f{index}.txt").write_text("x")
    result = _run_shell(tmp_path, store)(_literal_delete(DEFAULT_BATCH_DELETE_THRESHOLD))

    assert result["recoverable"] is True and result["exit_code"] == 0
    assert not list(tmp_path.glob("f*.txt"))
    assert len(store.list_trash()) == DEFAULT_BATCH_DELETE_THRESHOLD
    # Newest-first ordering means index 0 is the last file trashed, so pick the entry by name.
    entry = next(row for row in store.list_trash() if str(row["src"]).endswith("f0.txt"))
    store.restore(entry["id"])
    assert (tmp_path / "f0.txt").read_text() == "x"


def test_the_band_says_so_when_the_bytes_are_not_recoverable(tmp_path):
    """With the recovery layer off the band is unrecoverable — and the result must say that."""
    store = RecoveryStore(tmp_path / "recovery", enabled=False)
    victim = tmp_path / "f0.txt"
    victim.write_text("x")
    result = _run_shell(tmp_path, store)("rm f0.txt")

    assert result["delete_recovery"]["reason"] == "recovery_disabled"
    assert result["delete_recovery"]["recoverable"] is False
    assert not victim.exists()


# WF-24／WF-16 家族（2026-09-26）：批量删除的**审批卡正文**曾把英文句与中文句拼在一起
# （`batch delete: delete with uncountable targets …；另外，这类删除可以移进回收站（…）`）。
# 人读的那句话必须是产品自己的语言，同时**保住**数字与"要确认"的语义。
def test_the_bulk_delete_card_speaks_one_language(tmp_path):
    import re as _re
    engine = _engine(tmp_path, batch_delete_threshold=3)
    decision = engine.evaluate("run_shell", {"command": "rm -f a.txt b.txt c.txt d.txt"}, None)
    assert decision.needs_user and not decision.allowed and decision.reason
    text = decision.reason
    assert "4" in text and "3" in text, text              # 数量与阈值仍在（不是把话说丢了）
    assert "确认" in text, text                            # 仍然明确要求确认
    assert not _re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{3,}\s+[A-Za-z]{3,}", text), text   # ← 旧实现红
