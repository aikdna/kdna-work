"""阶段 12 ③ — skill lifecycle: idle-triggered, archive-only, pinned exempt.

What is pinned here:
  * the clock starts when the curator first sees a skill (no day-one sweep of an existing
    library);
  * unused → stale, unused for longer → archived, and **nothing is ever deleted**;
  * pinned skills are exempt from both steps and from auto-merge;
  * auto-merge is off by default and, even when on, only merges identical content;
  * a project (in-repo) skill is never moved;
  * every move leaves a ledger row and a state file that the CLI / endpoint can read.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from coworker.skills.curator import CuratorConfig, SkillCurator
from coworker.skills.ledger import SkillLedger
from coworker.skills.store import SkillStore


def _store(tmp_path) -> SkillStore:
    return SkillStore(
        global_dir=tmp_path / "skills", ledger=SkillLedger(tmp_path / "skills-ledger.jsonl")
    )


def _make(store: SkillStore, name: str, body: str = "Do the thing.") -> None:
    store.create(name=name, description=f"{name} description", instructions=body)


def _curator(store: SkillStore, tmp_path, workspace_provider=None, **kwargs) -> SkillCurator:
    config = CuratorConfig(**kwargs)
    return SkillCurator(
        store,
        state_path=tmp_path / "skills" / ".curator_state.json",
        archive_dir=tmp_path / "skills-archive",
        ledger=store.ledger,
        config=config,
        workspace_provider=workspace_provider,
    )


def _age(state_path, name: str, days: float) -> None:
    """Backdate a skill's last use in the state file (the equivalent of 100 quiet days)."""
    data = json.loads(state_path.read_text(encoding="utf-8"))
    stamp = datetime.now(timezone.utc) - timedelta(days=days)
    data["skills"].setdefault(name, {})["last_used_at"] = stamp.strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    data["last_curation_at"] = ""  # make a pass due again
    state_path.write_text(json.dumps(data), encoding="utf-8")


def test_disabled_curator_does_nothing(tmp_path):
    store = _store(tmp_path)
    _make(store, "alpha")
    curator = _curator(store, tmp_path, enabled=False)
    report = curator.maybe_curate(force=True)
    assert report == {"ok": False, "skipped": "disabled"}
    assert (store.global_dir / "alpha" / "SKILL.md").is_file()


def test_first_pass_never_sweeps_an_existing_library(tmp_path):
    store = _store(tmp_path)
    _make(store, "old-but-new-to-the-curator")
    curator = _curator(store, tmp_path)
    report = curator.maybe_curate()
    assert report["ok"] and report["archived"] == []
    assert (store.global_dir / "old-but-new-to-the-curator" / "SKILL.md").is_file()
    # the clock started now, so the skill is not instantly stale either
    assert curator.classify("old-but-new-to-the-curator")["status"] == "active"


def test_unused_skill_goes_stale_then_archived(tmp_path):
    store = _store(tmp_path)
    _make(store, "quiet")
    curator = _curator(store, tmp_path)
    curator.maybe_curate()  # seed first_seen_at
    _age(curator.state_path, "quiet", 40)
    assert curator.classify("quiet")["status"] == "stale"
    assert (store.global_dir / "quiet" / "SKILL.md").is_file()  # stale is a label, not a move
    _age(curator.state_path, "quiet", 120)
    report = curator.maybe_curate()
    assert [a["name"] for a in report["archived"]] == ["quiet"]
    # moved, not deleted
    assert not (store.global_dir / "quiet").exists()
    assert (tmp_path / "skills-archive" / "quiet" / "SKILL.md").is_file()
    rows = store.ledger.rows(name="quiet")
    assert rows[-1]["action"] == "archive" and rows[-1]["actor"] == "curator"


def test_archived_skill_restores_byte_identical(tmp_path):
    store = _store(tmp_path)
    _make(store, "quiet", body="Step one.\nStep two.")
    curator = _curator(store, tmp_path)
    curator.maybe_curate()
    _age(curator.state_path, "quiet", 120)
    before = (store.global_dir / "quiet" / "SKILL.md").read_text(encoding="utf-8")
    curator.maybe_curate()
    restored = curator.restore("quiet")
    assert restored["ok"]
    assert (store.global_dir / "quiet" / "SKILL.md").read_text(encoding="utf-8") == before
    assert curator.classify("quiet")["status"] == "active"
    assert store.ledger.rows(name="quiet")[-1]["action"] == "restore"


def test_restore_refuses_when_the_skill_is_back(tmp_path):
    store = _store(tmp_path)
    _make(store, "alpha")
    curator = _curator(store, tmp_path)
    assert curator.restore("alpha") == {
        "ok": False,
        "error": "not_archived",
        "name": "alpha",
    }


def test_pinned_skill_is_exempt(tmp_path):
    store = _store(tmp_path)
    _make(store, "kept")
    curator = _curator(store, tmp_path)
    curator.maybe_curate()
    curator.set_pinned("kept", True)
    _age(curator.state_path, "kept", 365)
    report = curator.maybe_curate()
    assert "kept" in report["exempt_pinned"]
    assert report["archived"] == []
    assert (store.global_dir / "kept" / "SKILL.md").is_file()
    assert curator.classify("kept")["status"] == "pinned"
    # and the direct call refuses too, naming the reason
    refused = curator.archive("kept")
    assert refused["ok"] is False and refused["error"] == "pinned"
    # unpinning frees it again
    curator.set_pinned("kept", False)
    _age(curator.state_path, "kept", 365)
    assert [a["name"] for a in curator.maybe_curate()["archived"]] == ["kept"]


def test_project_skill_is_never_moved(tmp_path):
    store = _store(tmp_path)
    _make(store, "global-one")
    ws = tmp_path / "proj"
    ws.mkdir()
    store.create(
        name="repo-one",
        description="lives in the repo",
        instructions="Do repo things.",
        scope="project",
        workspace=ws,
    )
    curator = _curator(store, tmp_path, workspace_provider=lambda: ws)
    curator.maybe_curate()
    _age(curator.state_path, "repo-one", 365)
    report = curator.maybe_curate()
    assert "repo-one" in report["in_repo_untouched"]
    assert (ws / ".coworker" / "skills" / "repo-one" / "SKILL.md").is_file()
    assert (tmp_path / "skills-archive" / "repo-one").exists() is False


def test_interval_gate(tmp_path):
    store = _store(tmp_path)
    _make(store, "alpha")
    curator = _curator(store, tmp_path, min_interval_hours=24)
    assert curator.due() is True
    curator.maybe_curate()
    assert curator.due() is False
    second = curator.maybe_curate()
    assert second["skipped"] == "too_soon"
    assert curator.maybe_curate(force=True)["ok"] is True


def test_auto_merge_is_off_by_default(tmp_path):
    store = _store(tmp_path)
    _make(store, "first", body="Identical body.")
    _make(store, "second", body="Identical body.")
    curator = _curator(store, tmp_path)  # auto_merge defaults to False
    report = curator.maybe_curate()
    assert report["auto_merge_enabled"] is False and report["auto_merged"] == []
    assert (store.global_dir / "first").is_dir() and (store.global_dir / "second").is_dir()


def test_auto_merge_archives_only_identical_content(tmp_path):
    store = _store(tmp_path)
    _make(store, "first", body="Identical body.")
    _make(store, "second", body="Identical body.")
    _make(store, "third", body="A DIFFERENT body.")
    curator = _curator(store, tmp_path, auto_merge=True)
    report = curator.maybe_curate()
    merged = {row["name"] for row in report["auto_merged"]}
    assert len(merged) == 1  # exactly one of the identical pair went to the archive
    assert (store.global_dir / "third" / "SKILL.md").is_file()  # different content: untouched
    assert (tmp_path / "skills-archive" / next(iter(merged)) / "SKILL.md").is_file()


def test_pinned_skill_is_not_auto_merged(tmp_path):
    store = _store(tmp_path)
    _make(store, "first", body="Identical body.")
    _make(store, "second", body="Identical body.")
    curator = _curator(store, tmp_path, auto_merge=True)
    curator.set_pinned("second", True)
    report = curator.maybe_curate()
    # The pinned copy is never the one archived; the unpinned duplicate is.
    assert [row["name"] for row in report["auto_merged"]] == ["first"]
    assert (store.global_dir / "second" / "SKILL.md").is_file()
    assert (store.global_dir / "first").exists() is False


def test_record_use_sets_the_state(tmp_path):
    store = _store(tmp_path)
    _make(store, "alpha")
    curator = _curator(store, tmp_path)
    curator.record_use("alpha")
    curator.record_use("alpha")
    row = curator.classify("alpha")
    assert row["use_count"] == 2 and row["last_used_at"]
    assert row["status"] == "active"  # using it clears "stale"


def test_status_shape_for_the_cli_and_endpoint(tmp_path):
    store = _store(tmp_path)
    _make(store, "alpha")
    curator = _curator(store, tmp_path)
    status = curator.status()
    assert status["state_path"].endswith(".curator_state.json")
    assert status["archive_dir"].endswith("skills-archive")
    assert status["config"]["auto_merge"] is False
    assert status["skills"][0]["name"] == "alpha"
    assert "never deletes" in status["note"]


def test_state_file_is_written_where_the_cli_looks(tmp_path):
    store = _store(tmp_path)
    _make(store, "alpha")
    curator = _curator(store, tmp_path)
    curator.maybe_curate()
    data = json.loads(curator.state_path.read_text(encoding="utf-8"))
    assert data["last_curation_at"]
    assert data["skills"]["alpha"]["first_seen_at"]


def test_summary_is_the_cheap_view(tmp_path):
    """Session build calls summary(): config + state path only, no per-skill scan."""
    store = _store(tmp_path)
    _make(store, "alpha")
    curator = _curator(store, tmp_path)
    curator.maybe_curate()
    summary = curator.summary()
    assert summary["enabled"] is True
    assert summary["skills_tracked"] == 1
    assert "skills" not in summary and "archived" not in summary
    assert summary["detail"] == "GET /v1/skills/curator"
