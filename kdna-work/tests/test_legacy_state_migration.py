"""The macOS/Linux compatibility migration must keep independent state roots separate."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from coworker.secrets import state_dir


pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the legacy merge is a POSIX default only")


@pytest.fixture
def state_roots(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("COWORKER_STATE_DIR", raising=False)
    legacy = tmp_path / ".config" / "coworker"
    current = tmp_path / ".kdnawork" / "state"
    legacy.mkdir(parents=True)
    current.mkdir(parents=True)
    return legacy, current


def _write_chat(root: Path, session_id: str) -> None:
    database = sqlite3.connect(root / "coworker.db")
    try:
        database.execute("CREATE TABLE sessions (session_id TEXT PRIMARY KEY)")
        database.execute("INSERT INTO sessions VALUES (?)", (session_id,))
        database.commit()
    finally:
        database.close()
    logs = root / "conversations"
    logs.mkdir()
    (logs / f"{session_id}.jsonl").write_text('{"role":"user","content":"fixture"}\n', encoding="utf-8")


def _file_snapshot(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_two_initialized_roots_are_kept_wholly_separate(state_roots):
    legacy, current = state_roots
    _write_chat(legacy, "old")
    _write_chat(current, "new")
    (legacy / "legacy-only-child").write_text("fixture", encoding="utf-8")
    before = _file_snapshot(legacy), _file_snapshot(current)

    assert state_dir() == current
    assert (_file_snapshot(legacy), _file_snapshot(current)) == before


@pytest.mark.parametrize("destination_file", ["coworker.db", "coworker.db-wal", "coworker.db-shm"])
def test_destination_database_family_blocks_moving_any_legacy_family_member(state_roots, destination_file):
    legacy, current = state_roots
    _write_chat(legacy, "old")
    writer = sqlite3.connect(legacy / "coworker.db")
    try:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO sessions VALUES ('old-wal')")
        writer.commit()
        assert (legacy / "coworker.db-wal").is_file() and (legacy / "coworker.db-shm").is_file()
        (current / destination_file).write_bytes(b"synthetic destination marker")
        before = _file_snapshot(legacy), _file_snapshot(current)

        assert state_dir() == current
        assert (_file_snapshot(legacy), _file_snapshot(current)) == before
    finally:
        writer.close()


def test_legacy_sqlite_companion_without_main_remains_available_in_legacy(state_roots):
    legacy, current = state_roots
    (legacy / "coworker.db-wal").write_bytes(b"synthetic orphaned journal")
    before = _file_snapshot(legacy), _file_snapshot(current)

    assert state_dir() == current
    assert (_file_snapshot(legacy), _file_snapshot(current)) == before


def test_an_existing_conversation_log_directory_blocks_index_migration(state_roots):
    legacy, current = state_roots
    _write_chat(legacy, "old")
    (current / "conversations").mkdir()
    (current / "conversations" / "new.jsonl").write_text('{"role":"user","content":"fixture"}\n', encoding="utf-8")
    before = _file_snapshot(legacy), _file_snapshot(current)

    assert state_dir() == current
    assert (_file_snapshot(legacy), _file_snapshot(current)) == before


@pytest.mark.parametrize("with_journals", [False, True])
def test_uninitialized_state_with_shell_files_still_migrates_once(state_roots, with_journals):
    legacy, current = state_roots
    _write_chat(legacy, "old")
    if with_journals:
        (legacy / "coworker.db-wal").write_bytes(b"synthetic WAL file")
        (legacy / "coworker.db-shm").write_bytes(b"synthetic SHM file")
    (current / "desktop.json").write_text("desktop preference fixture", encoding="utf-8")
    before = _file_snapshot(legacy) | _file_snapshot(current)

    assert state_dir() == current
    assert not legacy.exists()
    assert _file_snapshot(current) == before
    assert state_dir() == current and _file_snapshot(current) == before


def test_explicit_state_never_moves_a_default_root(state_roots, tmp_path, monkeypatch):
    legacy, current = state_roots
    explicit = tmp_path / "candidate"
    explicit.mkdir()
    monkeypatch.setenv("COWORKER_STATE_DIR", str(explicit))
    _write_chat(legacy, "old")
    _write_chat(current, "new")
    before = _file_snapshot(legacy), _file_snapshot(current)

    assert state_dir() == explicit
    assert (_file_snapshot(legacy), _file_snapshot(current)) == before
    assert not list(explicit.iterdir())
