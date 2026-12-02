"""The single-file memory read surfaces could not show one line of memory.

Track G · G4 (2026-09-25), read at `3609ac8b`. Both single-file read surfaces built their
payload the same way, splatting the status dict next to the lines:

    manager.bounded_memory_list(kind)  ->  {"kind": …, "entries": target.entries(), **target.status()}
    cli command_memory_show            ->  {"kind": target.kind, "entries": target.entries(), **target.status()}

and ``BoundedFile.status()`` (``coworker/memory/bounded.py:129``) names the entry **count**
``entries`` too (``"entries": len(self.entries())``) — so the splat replaced the list of lines
with an integer. Measured before the change, on a two-line ``user_profile.md`` (34 chars):

    GET /v1/memory/bounded/user_profile    ->  {"ok": true, …, "entries": 2}   (no text at all)
    kdna-work-home memory show user_profile ->  TypeError: 'int' object is not iterable
                                                (non-zero exit, not one line printed)

``memory ls`` was fine (it reads lines through ``store.file(kind).entries()``) and so was the
resident prompt block — so the growth loop's writes were readable everywhere *except* on the
two surfaces a person uses to look at ONE file. ``file_read_payload`` keeps the lines under
``entries`` and the count under ``entry_count``, and carries the disclaimer the module's own
invariant requires with every rendering (``bounded.py`` docstring, invariant "Not authoritative").

What is NOT changed here: ``GET /v1/memory/bounded`` (the two-file status route) still reports
counts only and keeps its ``entries``-as-count shape; whether that route should also carry the
lines is a separate question, not a fix. That shape is asserted by the guard test at the bottom.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from coworker.home import cli as home_cli
from coworker.memory.bounded import NON_AUTHORITATIVE_DISCLAIMER
from coworker.server import SessionManager, create_app

SEED_PROFILE = ["likes terse answers", "writes Chinese"]
SEED_NOTES = ["machine is a mac"]


@pytest.fixture()
def state(tmp_path, monkeypatch):
    """A state dir whose two capped files are seeded at exactly the lines above."""
    root = tmp_path / "state"
    (root / "memory").mkdir(parents=True, exist_ok=True)
    (root / "memory" / "user_profile.md").write_text(
        "\n".join(SEED_PROFILE) + "\n", encoding="utf-8"
    )
    (root / "memory" / "agent_notes.md").write_text(
        "\n".join(SEED_NOTES) + "\n", encoding="utf-8"
    )
    monkeypatch.setenv("COWORKER_STATE_DIR", str(root))
    return root


@pytest.fixture()
def client(state):
    return TestClient(create_app(SessionManager(data_dir=state.parent / "data")))


@pytest.fixture()
def manager(state):
    return SessionManager(data_dir=state.parent / "data")


def _run(argv, capsys):
    code = home_cli.main(argv)
    return code, capsys.readouterr().out


def test_cli_show_prints_the_lines_numbered(state, capsys):
    """RED before: `enumerate` over `entries` (an int) raised TypeError and printed nothing."""
    code, out = _run(["memory", "show", "user_profile", "--state-dir", str(state)], capsys)

    assert code == home_cli.EXIT_OK
    assert "1. likes terse answers" in out
    assert "2. writes Chinese" in out


def test_cli_show_carries_the_disclaimer(state, capsys):
    """The invariant says every rendering carries it; this one showed the lines without it."""
    code, out = _run(["memory", "show", "user_profile", "--state-dir", str(state)], capsys)
    assert code == home_cli.EXIT_OK
    assert NON_AUTHORITATIVE_DISCLAIMER in out

    code_json, out_json = _run(
        ["memory", "show", "user_profile", "--json", "--state-dir", str(state)], capsys
    )
    assert code_json == home_cli.EXIT_OK
    payload = json.loads(out_json)
    assert payload["entries"] == SEED_PROFILE
    assert payload["entry_count"] == len(SEED_PROFILE)
    assert payload["disclaimer"] == NON_AUTHORITATIVE_DISCLAIMER


def test_cli_show_says_empty_instead_of_crashing_on_an_empty_file(state, capsys, tmp_path):
    (state / "memory" / "user_profile.md").write_text("", encoding="utf-8")

    code, out = _run(["memory", "show", "user_profile", "--state-dir", str(state)], capsys)

    assert code == home_cli.EXIT_OK
    assert out.splitlines()[0] == "(empty)"
    assert NON_AUTHORITATIVE_DISCLAIMER in out


def test_single_file_route_returns_the_lines_and_the_count_separately(client):
    """RED before: the payload answered `"entries": 2` and carried no text at all."""
    body = client.get("/v1/memory/bounded/user_profile").json()

    assert body["ok"] is True
    assert body["entries"] == SEED_PROFILE
    assert body["entry_count"] == len(SEED_PROFILE)
    assert body["disclaimer"] == NON_AUTHORITATIVE_DISCLAIMER
    assert body["chars"] == len("\n".join(SEED_PROFILE)), "the numbers are still the store's"


def test_manager_list_for_both_files_carries_the_lines_too(manager):
    """The sibling branch (`kind=""`) had the same collision and is reachable programmatically."""
    body = manager.bounded_memory_list("")

    assert body["ok"] is True
    assert body["disclaimer"] == NON_AUTHORITATIVE_DISCLAIMER
    by_kind = {f["kind"]: f for f in body["files"]}
    assert by_kind["user_profile"]["entries"] == SEED_PROFILE
    assert by_kind["user_profile"]["entry_count"] == len(SEED_PROFILE)
    assert by_kind["agent_notes"]["entries"] == SEED_NOTES


def test_the_two_file_status_route_is_unchanged(client):
    """Guard, not a discriminator: it passes in both shapes. It pins what this unit did NOT touch —
    the status route keeps reporting counts (a candidate, not part of this fix) — so a later unit
    that changes it has to change this line on purpose."""
    body = client.get("/v1/memory/bounded").json()

    assert body["disclaimer"] == NON_AUTHORITATIVE_DISCLAIMER
    assert [f["kind"] for f in body["files"]] == ["user_profile", "agent_notes"]
    assert [f["entries"] for f in body["files"]] == [
        len(SEED_PROFILE),
        len(SEED_NOTES),
    ], "the two-file status route reports counts; the per-file read route reports lines"
    assert body["total_chars"] == len("\n".join(SEED_PROFILE)) + len("\n".join(SEED_NOTES))
