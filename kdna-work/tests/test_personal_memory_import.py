"""Phase 2 — one-time sqlite → asset importer tests (Owner-approved scope mapping)."""

from __future__ import annotations

from coworker.memory import PersonalMemoryStore, Scope, SQLiteMemoryStore
from coworker.memory.importer import import_sqlite_memories


def _import(sq, ps):
    return import_sqlite_memories(sq, ps)


def test_global_scope_becomes_axiom(tmp_path):
    sq = SQLiteMemoryStore(tmp_path / "sqlite.db")
    ps = PersonalMemoryStore(tmp_path / "personal")
    sq.add("use 2-space indent everywhere", scope=Scope.GLOBAL)

    res = _import(sq, ps)
    assert res["ok"] and res["imported"] == 1
    ax = ps.committed_axioms()[0]
    assert ax["one_sentence"] == "use 2-space indent everywhere"
    assert "迁移自 v1 记忆" in ax["why"] and "global" in ax["why"]


def test_workspace_scope_gets_applies_when(tmp_path):
    sq = SQLiteMemoryStore(tmp_path / "sqlite.db")
    ps = PersonalMemoryStore(tmp_path / "personal")
    sq.add("项目 A 用 pnpm", scope=Scope.WORKSPACE, workspace="/proj/a")

    res = _import(sq, ps)
    assert res["ok"] and res["imported"] == 1
    ax = ps.committed_axioms()[0]
    assert ax["applies_when"] == ["workspace: /proj/a"]


def test_session_scope_skipped(tmp_path):
    sq = SQLiteMemoryStore(tmp_path / "sqlite.db")
    ps = PersonalMemoryStore(tmp_path / "personal")
    sq.add("易失的临时状态", scope=Scope.SESSION, session_id="s1")

    res = _import(sq, ps)
    assert res["ok"] and res["imported"] == 0 and res["skipped"] == 1
    assert not ps.asset_exists()  # empty -> no asset


def test_empty_db_creates_no_asset_but_marks_done(tmp_path):
    sq = SQLiteMemoryStore(tmp_path / "sqlite.db")
    ps = PersonalMemoryStore(tmp_path / "personal")

    res = _import(sq, ps)
    assert res["ok"] and res["imported"] == 0
    assert not ps.asset_exists()


def test_idempotent_second_run_is_noop(tmp_path):
    sq = SQLiteMemoryStore(tmp_path / "sqlite.db")
    ps = PersonalMemoryStore(tmp_path / "personal")
    sq.add("唯一记忆", scope=Scope.GLOBAL)

    assert _import(sq, ps)["imported"] == 1
    v1 = ps.committed_version()
    second = _import(sq, ps)
    assert second["already_done"] is True and second["imported"] == 0
    assert ps.committed_version() == v1  # no second version bump
    assert len(ps.committed_axioms()) == 1  # no duplicate


def test_sqlite_file_left_untouched(tmp_path):
    sq = SQLiteMemoryStore(tmp_path / "sqlite.db")
    ps = PersonalMemoryStore(tmp_path / "personal")
    sq.add("回滚底牌", scope=Scope.GLOBAL)
    _import(sq, ps)
    # the sqlite source of truth still has the original row (rollback backstop)
    assert len(sq.list()) == 1


def test_compaction_entries_preserve_key_for_update(tmp_path):
    """A sqlite compaction entry (key=compaction:<session>) imports as a KEYED axiom,
    so the post-migration compaction observer updates it in place, not append."""
    sq = SQLiteMemoryStore(tmp_path / "sqlite.db")
    ps = PersonalMemoryStore(tmp_path / "personal")
    sq.add("mechanical working state", scope=Scope.WORKSPACE, workspace="/proj", key="compaction:s1")

    _import(sq, ps)
    ax = ps.committed_axioms()[0]
    assert ax["key"] == "compaction:s1"
    assert ax["applies_when"] == ["workspace: /proj"]


def test_dedup_does_not_inflate_import_count(tmp_path):
    """The imported count reflects ACTUAL new axioms, not dedup no-ops."""
    sq = SQLiteMemoryStore(tmp_path / "sqlite.db")
    ps = PersonalMemoryStore(tmp_path / "personal")
    sq.add("同一个事实", scope=Scope.GLOBAL)
    sq.add("同一个事实", scope=Scope.GLOBAL)

    res = _import(sq, ps)
    assert res["imported"] == 1
    assert res["skipped"] == 1
    assert len(ps.committed_axioms()) == 1
