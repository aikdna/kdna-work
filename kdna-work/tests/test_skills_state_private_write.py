"""Three more skills-surface state files were written in place, so a failed write emptied them.

Track G · G4 (2026-09-25), read at `d9da46f9`. Same root as the proposal store fixed in `b2fbd8f4`,
found by auditing the rest of this surface: `Path.write_text` (which truncates the real file before
it writes) instead of the `secrets.write_private_text` the state directory already uses everywhere
else. Measured on each file, before this change:

    skills-settings.json   mode 0o644   a torn file -> disabled_names() == set()
    skills-sessions.json   mode 0o644   a torn file -> the session's overrides == {}
    .curator_state.json    mode 0o644   a torn file -> _load() == blank slate

This unit fixes the first half of each problem — an interrupted write can no longer touch the real
file, and the file is owner-only. The *second* half (each reader treats "unreadable" as "nothing
set", so a torn file still resets) is a separate decision, measured above and handed over, not
assumed here.

RED before this change, by observation: the byte-identity assertions failed on empty files, and the
mode assertions failed on `0o644`.
"""

from __future__ import annotations

import contextlib
import pathlib
import stat

import pytest

from coworker.skills.curator import SkillCurator
from coworker.skills.store import SessionSkillStore, SkillStore


def _crash_during_write(monkeypatch, target: pathlib.Path) -> None:
    """Make a write of the store's own file (or its ``.tmp`` sibling) die after truncating it."""
    real = pathlib.Path.write_text

    def torn(self, *args, **kwargs):
        if self == target or self.name == target.name + ".tmp":
            self.open("w").close()  # what an interrupted in-place write leaves behind
            raise OSError("simulated crash mid-write")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "write_text", torn)


def _state_file(case: str, tmp_path, monkeypatch):
    """Build one of the three files (by writing it once), returning ``(path, write_again)``."""
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    root = tmp_path / "lib"
    root.mkdir()

    if case == "settings":
        store = SkillStore(global_dir=root)
        path = state / "skills-settings.json"
        write = lambda: store.set_enabled("weekly-digest", False)  # noqa: E731
    elif case == "sessions":
        overrides = SessionSkillStore(state / "skills-sessions.json")
        path = state / "skills-sessions.json"
        write = lambda: overrides.set("sess-1", "weekly-digest", False)  # noqa: E731
    elif case == "curator":
        curator = SkillCurator(root, state_path=state / ".curator_state.json")
        path = state / ".curator_state.json"
        write = lambda: curator._save(  # noqa: E731
            {"skills": {}, "last_curation_at": "2026-01-02T00:00:00Z"}
        )
    else:
        raise AssertionError(case)

    write()
    return path, write


CASES = ["settings", "sessions", "curator"]


@pytest.mark.parametrize("case", CASES)
def test_a_failed_write_cannot_destroy_the_state_file(case, tmp_path, monkeypatch):
    path, write_again = _state_file(case, tmp_path, monkeypatch)
    before = path.read_bytes()
    assert before, "the fixture must have written something to protect"

    _crash_during_write(monkeypatch, path)
    with contextlib.suppress(OSError):  # a caller that sees the failure is fine; silent loss is not
        write_again()

    assert path.read_bytes() == before, f"{case}: an interrupted write must not touch the file"


@pytest.mark.parametrize("case", CASES)
def test_the_state_file_is_owner_only(case, tmp_path, monkeypatch):
    path, _ = _state_file(case, tmp_path, monkeypatch)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
