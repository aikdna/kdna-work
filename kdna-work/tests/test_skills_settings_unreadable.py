"""A torn `skills-settings.json` used to read as "nothing was ever switched off" — and then got replaced.

Track G · G4 (2026-09-26, 指挥裁决：解析失败不许静默回落成"没设过"), read at `6fe4a371`.
Measured before this change (2026-09-26 00:44, probe in `docs/evidence/d4-second-bucket-triage-20260926/`):
with a truncated settings file in place, the product's next write raised nothing, replaced the file,
and the torn bytes survived nowhere (no `.bak`, no `.corrupt-*`, no leftover `.tmp`). So "unreadable
means nothing was set" did not just misreport the mute state — it made the loss permanent on the
next unrelated write.

RED before this change, by observation: `test_a_torn_settings_file_is_not_read_as_nothing_switched_off`
failed with `DID NOT RAISE`, and the write-over test lost the user's bytes (the file came back as a
fresh valid JSON instead of the torn one).
"""

from __future__ import annotations

import json
import pathlib

import pytest

from coworker.skills.store import SkillStore, SkillsSettingsUnreadable


def _store(tmp_path, monkeypatch) -> SkillStore:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    return SkillStore(global_dir=tmp_path / "lib")


def test_a_torn_settings_file_is_not_read_as_nothing_switched_off(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.set_enabled("weekly-digest", False)  # the user's OFF switch
    path = pathlib.Path(store._settings_path)
    assert json.loads(path.read_text(encoding="utf-8"))["disabled"] == ["weekly-digest"]

    path.write_bytes(b'{"disabled": ["weekly-digest"')  # what an interrupted write leaves
    torn = path.read_bytes()

    with pytest.raises(SkillsSettingsUnreadable):
        store.disabled_names()
    assert path.read_bytes() == torn, "a refused read must not touch the user's bytes"


def test_a_write_over_a_torn_file_refuses_instead_of_replacing_it(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.set_enabled("weekly-digest", False)
    path = pathlib.Path(store._settings_path)
    path.write_bytes(b'{"disabled": ')
    torn = path.read_bytes()

    with pytest.raises(SkillsSettingsUnreadable):
        store.set_enabled("another-skill", False)
    assert path.read_bytes() == torn, "the next write must not quietly drop the user's file"


def test_a_missing_settings_file_is_still_an_empty_set(tmp_path, monkeypatch):
    """First run: absent means nothing was ever switched off — that half is unchanged."""
    store = _store(tmp_path, monkeypatch)
    assert store.disabled_names() == set()
