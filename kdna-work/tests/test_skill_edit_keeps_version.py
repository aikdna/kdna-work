"""WF-51: editing a skill must not drop provenance-carrying frontmatter.

V′ (run `20260925T164257Z-e8943bc9`, two passes): an editor save turned the row's
`provenance.version` from `1.2.0` into empty (`changes=2`, `last_action=update`) because the
rewrite only wrote name/description/source and `provenance_of` reads `version` from the file.
"""
from __future__ import annotations

from pathlib import Path

from coworker.skills.ledger import SkillLedger, provenance_of
from coworker.skills.store import SkillStore

NAME = "proof-skill"


def _store(tmp_path: Path) -> SkillStore:
    return SkillStore(
        global_dir=tmp_path / "skills",
        ledger=SkillLedger(tmp_path / "skills-ledger.jsonl"),
    )


def _install(store: SkillStore) -> Path:
    folder = store.global_dir / NAME
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\n"
        f"name: {NAME}\n"
        "description: 写周报的口径\n"
        "version: 1.2.0\n"
        "author: 小满\n"
        "license: MIT\n"
        "---\n\n先写结论，最多三点。\n",
        encoding="utf-8",
    )
    store.ledger.append(actor="import", action="import", name=NAME, scope="global")
    return folder


def test_editing_a_skill_keeps_its_provenance_version(tmp_path):
    store = _store(tmp_path)
    folder = _install(store)
    assert provenance_of(folder, ledger=store.ledger, scope="global")["version"] == "1.2.0"

    store.update(NAME, description="写周报的口径（改）", instructions="先写结论，最多两点。")

    assert provenance_of(folder, ledger=store.ledger, scope="global")["version"] == "1.2.0", (
        "an editor save must not empty provenance.version"
    )
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    assert "version: 1.2.0" in text and "license: MIT" in text, "the frontmatter must survive"
    row = next(r for r in store.rows() if r["name"] == NAME)
    assert row["provenance"]["version"] == "1.2.0"


def test_a_second_edit_still_carries_the_version(tmp_path):
    store = _store(tmp_path)
    folder = _install(store)
    store.update(NAME, instructions="先写结论，最多两点。")
    store.update(NAME, instructions="先写结论，最多一点。")
    assert provenance_of(folder, ledger=store.ledger, scope="global")["version"] == "1.2.0"
