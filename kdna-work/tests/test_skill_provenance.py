"""阶段 12 ④ — skill provenance and the "never rewrites itself silently" ledger.

What is pinned here:
  * every mutation (create / update / delete / move / import) appends a ledger row carrying
    the actor and the before/after content digest — a rewrite cannot be silent;
  * a skill's provenance record answers origin / author / upstream / version / digest / last
    actor, and an unrecognised folder is reported as ``unknown``, never upgraded to ``local``;
  * the "verified ≠ safe" disclaimer travels with the record;
  * the background reflection has no write path into the skill library at all.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from coworker.skills.ledger import (
    VERIFICATION_DISCLAIMER,
    SkillLedger,
    agent_actor,
    content_digest,
    provenance_of,
)
from coworker.skills.store import SkillStore


@pytest.fixture()
def ledger(tmp_path):
    return SkillLedger(tmp_path / "skills-ledger.jsonl")


@pytest.fixture()
def store(tmp_path, ledger):
    return SkillStore(global_dir=tmp_path / "skills", ledger=ledger)


def test_create_is_ledgered_with_a_digest(store, ledger):
    store.create(name="alpha", description="d", instructions="Do it.")
    rows = ledger.rows(name="alpha")
    assert len(rows) == 1
    row = rows[0]
    assert row["action"] == "create" and row["actor"] == "user"
    assert row["after_sha256"] == content_digest(store.global_dir / "alpha")
    assert row["disclaimer"] == VERIFICATION_DISCLAIMER


def test_update_records_who_changed_it_and_both_digests(store, ledger):
    store.create(name="alpha", description="d", instructions="Do it.")
    before = content_digest(store.global_dir / "alpha")
    store.update("alpha", instructions="Do it differently.", actor=agent_actor("s1"))
    row = ledger.rows(name="alpha")[-1]
    assert row["action"] == "update"
    assert row["actor"] == "agent:s1"  # the model, not the user
    assert row["before_sha256"] == before
    assert row["after_sha256"] != before


def test_delete_and_move_are_ledgered(store, ledger, tmp_path):
    store.create(name="alpha", description="d", instructions="Do it.")
    store.create(name="beta", description="d", instructions="Do that.")
    ws = tmp_path / "proj"
    ws.mkdir()
    store.move("beta", to_scope="project", workspace=ws)
    assert ledger.rows(name="beta")[-1]["action"] == "move"
    store.delete("alpha")
    assert ledger.rows(name="alpha")[-1]["action"] == "delete"


def test_upload_is_imported_not_local(store, ledger, tmp_path):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("SKILL.md", "---\nname: shipped\ndescription: from elsewhere\n---\n\nBody\n")
    preview = store.stage_upload(buf.getvalue(), "shipped.zip")
    store.confirm_upload(preview["token"])
    record = provenance_of(store.global_dir / "shipped", ledger=ledger, scope="global")
    assert record["origin"] == "imported"
    assert record["source"] == "uploaded"
    assert record["disclaimer"] == VERIFICATION_DISCLAIMER


def test_declared_upstream_wins(store, ledger):
    folder = store.global_dir / "vendored"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: vendored\ndescription: d\nauthor: someone else\n"
        "upstream: https://example.invalid/repo\nversion: 2.0.1\n---\n\nBody\n",
        encoding="utf-8",
    )
    record = provenance_of(folder, ledger=ledger)
    assert record["origin"] == "upstream"
    assert record["author"] == "someone else"
    assert record["version"] == "2.0.1"


def test_unknown_folder_is_not_upgraded_to_local(store, ledger):
    folder = store.global_dir / "dropped-in"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("no frontmatter at all\n", encoding="utf-8")
    record = provenance_of(folder, ledger=ledger)
    assert record["origin"] == "unknown"
    assert record["last_actor"] == ""
    assert record["changes"] == 0


def test_digest_covers_bundled_files(store, ledger):
    store.create(name="alpha", description="d", instructions="Do it.")
    folder = store.global_dir / "alpha"
    first = content_digest(folder)
    (folder / "helper.sh").write_text("echo hi\n", encoding="utf-8")
    assert content_digest(folder) != first  # a swapped script is a change


def test_rows_carry_provenance(store, ledger):
    store.create(name="alpha", description="d", instructions="Do it.")
    row = store.rows(None)[0]
    assert row["provenance"]["origin"] == "local"
    assert row["provenance"]["digest"] == content_digest(store.global_dir / "alpha")
    assert row["provenance"]["last_actor"] == "user"


def test_ledger_is_append_only_and_survives_garbage(store, ledger, tmp_path):
    store.create(name="alpha", description="d", instructions="Do it.")
    with open(ledger.path, "a", encoding="utf-8") as fh:
        fh.write("this is not json\n")
    store.update("alpha", instructions="Changed.")
    rows = ledger.rows(name="alpha")
    assert [r["action"] for r in rows] == ["create", "update"]  # the junk line is skipped


def test_ledger_failure_never_blocks_a_change(store, ledger, monkeypatch):
    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("builtins.open", boom)
    result = store.create(name="alpha", description="d", instructions="Do it.")
    assert result["name"] == "alpha"
    assert (store.global_dir / "alpha" / "SKILL.md").is_file()


def test_reflection_has_no_write_path_into_the_skill_library():
    """Structural assertion for 'a skill never rewrites itself silently'.

    The background reflection is the one autonomous writer in the growth loop. It may park a
    proposal; it may not reach the skill store or the curator.
    """
    root = Path(__file__).resolve().parent.parent / "coworker"
    for name in ("growth/reflector.py",):
        source = (root / name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = ("." * (node.level or 0)) + (node.module or "")
                imported.add(base)
                imported.update(f"{base}.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
        for imported_name in imported:
            assert "skills.store" not in imported_name, imported_name
            assert "skills.curator" not in imported_name, imported_name


def test_a_change_made_outside_the_store_api_is_visible_not_silent(store, ledger):
    """Audit fix 2026-09-19 P1-6.

    RED before the fix: editing `SKILL.md` on disk directly left no ledger row *and* the
    provenance payload reported nothing wrong — the mismatch between the live digest and the
    last recorded one was invisible (probe_skills §2 printed
    `does the provenance payload flag the mismatch? False`). The ledger still cannot record
    an out-of-band edit (nothing runs to notice it), but the payload now says so, which is
    what makes the corrected wording in PHASE12 §5.1 checkable.
    """
    store.create(name="demo", description="d", instructions="do the thing", actor="user")
    folder = Path(store.global_dir) / "demo"
    before = store.provenance("demo")
    assert before["digest_mismatch"] is False
    assert before["ledger_digest"] == before["digest"]

    rows_before = len(ledger.rows(name="demo", limit=0))
    md = folder / "SKILL.md"
    md.write_text(md.read_text().replace("do the thing", "do something else"))
    after = store.provenance("demo")

    assert len(ledger.rows(name="demo", limit=0)) == rows_before, "no row is expected"
    assert after["digest"] != before["digest"], "the live digest must follow the bytes"
    assert after["ledger_digest"] == before["digest"], "the recorded digest must not move"
    assert after["digest_mismatch"] is True, "an out-of-band edit must be flagged"
