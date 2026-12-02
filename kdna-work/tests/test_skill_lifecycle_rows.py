"""G4 ① — the skills listing carries the curator's live lifecycle (its real numbers).

The curator has always computed a skill's lifecycle from real state and the configured
`stale_after_days` / `archive_after_days` (`SkillCurator.classify`), and it *moves* a folder into
the archive when the window passes. The listing the Settings screen reads carried none of it, so
the product could archive a skill the person had never seen flagged.

RED before this change, by observation: the rows have no `lifecycle` key at all, so the numbers
the curator computes never reach the surface that shows them.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


@pytest.fixture()
def manager(tmp_path, monkeypatch):
    from coworker.server import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    instance = SessionManager(workspace=tmp_path)
    instance.skill_store.create(
        name="weekly-review",
        description="每周复盘",
        instructions="按周复盘一次。",
    )
    return instance


def _rows(manager):
    return {row["name"]: row for row in manager.list_skills()}


def _age_the_skill(manager, days: int):
    """Write the curator's own state file: first seen `days` ago, never used."""
    state = Path(manager.skill_curator.state_path)
    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps({"skills": {"weekly-review": {"first_seen_at": when, "use_count": 0}}}),
        encoding="utf-8",
    )


def test_the_listing_carries_the_curators_live_lifecycle(manager):
    row = _rows(manager)["weekly-review"]
    lifecycle = row["lifecycle"]
    assert lifecycle["status"] == "active"
    assert lifecycle["use_count"] == 0
    assert lifecycle["age_days"] >= 0
    # The thresholds are the curator's own configuration, so the surface cannot invent its own.
    assert lifecycle["stale_after_days"] == manager.skill_curator.config.stale_after_days
    assert lifecycle["archive_after_days"] == manager.skill_curator.config.archive_after_days


def test_a_skill_past_the_stale_window_is_reported_stale(manager):
    _age_the_skill(manager, manager.skill_curator.config.stale_after_days + 5)
    assert _rows(manager)["weekly-review"]["lifecycle"]["status"] == "stale"


def test_a_skill_past_the_archive_window_is_reported_as_due(manager):
    _age_the_skill(manager, manager.skill_curator.config.archive_after_days + 5)
    lifecycle = _rows(manager)["weekly-review"]["lifecycle"]
    assert lifecycle["status"] == "stale" and lifecycle["archive_due"] is True


def test_using_a_skill_clears_stale_and_counts(manager):
    _age_the_skill(manager, manager.skill_curator.config.archive_after_days + 5)
    manager.skill_curator.record_use("weekly-review")
    lifecycle = _rows(manager)["weekly-review"]["lifecycle"]
    assert lifecycle["status"] == "active" and lifecycle["use_count"] == 1


def test_a_pinned_skill_is_reported_pinned(manager):
    # Age first, then pin: pinning writes the flag into the same state the ageing rewrites.
    _age_the_skill(manager, manager.skill_curator.config.archive_after_days + 5)
    manager.skill_curator.set_pinned("weekly-review", True)
    lifecycle = _rows(manager)["weekly-review"]["lifecycle"]
    assert lifecycle["status"] == "pinned" and lifecycle["pinned"] is True
    assert lifecycle["archive_due"] is False, "a pinned skill is exempt from archiving"


def test_the_route_serves_the_lifecycle(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager, create_app

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    instance = SessionManager(workspace=tmp_path)
    instance.skill_store.create(name="weekly-review", description="每周复盘", instructions="做一次。")
    with TestClient(create_app(instance)) as client:
        body = client.get("/v1/skills").json()
    row = next(r for r in body["skills"] if r["name"] == "weekly-review")
    assert row["lifecycle"]["status"] == "active"
    assert "stale_after_days" in row["lifecycle"]


def test_the_bulk_read_loads_the_state_once(manager):
    """One file read for the whole listing, not one per skill — the reason the bulk form exists."""
    calls: list[int] = []
    original = manager.skill_curator._load

    def counting():
        calls.append(1)
        return original()

    manager.skill_curator._load = counting  # type: ignore[method-assign]
    rows = manager.list_skills()
    assert rows and len(calls) == 1


def test_a_broken_curator_does_not_break_the_listing(manager, monkeypatch):
    """The listing is a read of the library; curation state must not be able to hide it."""
    def explode(*args, **kwargs):
        raise OSError("state file unreadable")

    monkeypatch.setattr(manager.skill_curator, "lifecycle_rows", explode)
    row = _rows(manager)["weekly-review"]
    assert row["name"] == "weekly-review" and row["lifecycle"] == {}
