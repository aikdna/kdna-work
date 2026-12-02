"""The proposal store wrote in place, so a failed write destroyed the user's file.

Track G · G4 (2026-09-25), read at `87d07bc5`. `_save` used ``Path.write_text``
(`skills/proposals.py:55`) while the sibling store for bounded memory uses
``secrets.write_private_text`` (`memory/bounded.py:162-166`). Measured consequences of that
difference, on a file holding one parked idea:

    mode after add                     -> 0o644   (world-readable; the rows carry idea text + session_id)
    a write that dies part-way         -> add returned ok=True, file bytes now ''
    a file that cannot be parsed       -> the next add overwrote it (old bytes unrecoverable)

The first two are what this unit fixes, by using the helper the rest of the state directory already
uses: it writes ``<name>.tmp`` and ``os.replace``-s it in, and applies the user-only protections.
The third is a *different* decision (see the module docstring's closing note) and is left alone.

RED before this change, by observation: with ``write_text`` failing on a scratch file, the old code
truncated the real file first — the byte-identity assertion below failed on an empty file.
"""

from __future__ import annotations

import json
import os
import pathlib
import stat

from coworker.skills.proposals import SkillProposalStore


def _crash_during_write(monkeypatch, target: pathlib.Path) -> None:
    """Make the atomic commit of ``target`` fail (simulating disk full / mid-write crash)."""
    real_replace = os.replace

    def failing_replace(src, dst, *args, **kwargs):
        if pathlib.Path(dst) == target:
            raise OSError("disk full")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", failing_replace)


def test_a_failed_write_cannot_destroy_the_users_file(tmp_path, monkeypatch):
    path = tmp_path / "skills-proposals.json"
    store = SkillProposalStore(path)
    store.add(name="keep-me", description="a parked idea")
    before = path.read_bytes()

    _crash_during_write(monkeypatch, path)
    result = store.add(name="new-idea", description="another parked idea")

    assert path.read_bytes() == before, "a write that failed must leave the user's file untouched"
    assert [row["name"] for row in store.list()] == ["keep-me"]
    assert "dropped" not in result, "and it must not claim a drop either"
    assert list(tmp_path.glob("*.tmp")) == [], "a failed atomic write must clean up its scratch file"


def test_a_successful_write_leaves_no_scratch_file_behind(tmp_path):
    path = tmp_path / "skills-proposals.json"
    SkillProposalStore(path).add(name="idea", description="d")

    assert path.is_file()
    assert not (tmp_path / "skills-proposals.json.tmp").exists()
    assert list(tmp_path.glob("*.tmp")) == []
    assert json.loads(path.read_text(encoding="utf-8"))["proposals"][0]["name"] == "idea"


def test_the_file_is_readable_by_its_owner_only(tmp_path):
    """The rows carry idea text and a session id — they belong to the user, like the memory files."""
    path = tmp_path / "skills-proposals.json"
    SkillProposalStore(path).add(name="idea", description="d")

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
