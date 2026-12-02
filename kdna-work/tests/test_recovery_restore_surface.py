"""G2 — the human half of recoverability: see what was set aside, and put one thing back.

The store could always do this (``recovery.py``: snapshots, a trash, ``restore``); the product
could not. ``GET /v1/recovery`` reported counts and ``POST /v1/recovery/empty`` erased the
trash, so a person could learn *how much* had been set aside and could destroy it, but had
nowhere to see *what* was there and no way to undo one delete or one bad change. These tests
drive the real HTTP surface, so they fail on the old product by observation (no ``entries`` key;
the restore routes do not exist) rather than by import error.

They also pin the three properties the surface must not lose: bounded lists, no window into the
state directory, and a refusal that names its own reason instead of saying "恢复失败".
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coworker.recovery_surface import MAX_SURFACE_ENTRIES


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager, create_app

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    with TestClient(create_app(manager)) as test_client:
        test_client.manager = manager  # type: ignore[attr-defined]
        yield test_client


def _trash(client, path: Path, reason: str = "run_shell rm (recoverable)"):
    path.write_text("original")
    return client.manager.recovery.trash(path, reason=reason)


# --------------------------------------------------------------------------- #
# seeing what was set aside
# --------------------------------------------------------------------------- #


def test_the_surface_lists_what_was_set_aside(client, tmp_path):
    entry = _trash(client, tmp_path / "notes.txt")
    snapshot_target = tmp_path / "report.md"
    snapshot_target.write_text("before")
    client.manager.recovery.begin_turn("t1")
    snapshot = client.manager.recovery.snapshot(
        snapshot_target, reason="pre-modification", source="write_file"
    )

    body = client.get("/v1/recovery").json()
    trash = body["entries"]["trash"]
    snapshots = body["entries"]["snapshots"]
    assert [row["id"] for row in trash] == [entry.id]
    assert trash[0]["path"] == str((tmp_path / "notes.txt").resolve())
    assert trash[0]["bytes"] == len("original")
    assert trash[0]["at"] > 0 and trash[0]["reason"].startswith("run_shell rm")
    assert [row["id"] for row in snapshots] == [snapshot.id]
    assert snapshots[0]["path"] == str((tmp_path / "report.md").resolve())
    assert body["entries"]["truncated"] == {"trash": 0, "snapshots": 0}
    # The counts the surface already had must not regress.
    assert body["trash_entries"] == 1 and body["snapshot_entries"] == 1


def test_the_surface_is_not_a_window_into_the_state_dir(client, tmp_path):
    """The *new* rows must not leak the store's layout.

    Scoped to `entries` on purpose: the pre-existing status blob already reports the store's own
    `root` (that is the surface's own choice about itself and not this change's business), but a
    row that names a file to restore has no reason to carry the path inside the state directory —
    that would turn "see what was set aside" into a way to read the machine's layout.
    """
    _trash(client, tmp_path / "notes.txt")
    entries = client.get("/v1/recovery").json()["entries"]
    rendered = json.dumps(entries)
    assert str(client.manager.recovery.root) not in rendered
    for row in entries["trash"] + entries["snapshots"]:
        assert set(row) == {"id", "kind", "path", "bytes", "at", "reason", "is_dir", "run"}


def test_the_lists_are_bounded_and_say_what_is_hidden(client, tmp_path):
    for index in range(MAX_SURFACE_ENTRIES + 10):
        _trash(client, tmp_path / f"f{index:03d}.txt")
    entries = client.get("/v1/recovery").json()["entries"]
    assert len(entries["trash"]) == MAX_SURFACE_ENTRIES
    assert entries["truncated"]["trash"] == 10


# --------------------------------------------------------------------------- #
# putting one thing back
# --------------------------------------------------------------------------- #


def test_a_trashed_file_can_be_put_back(client, tmp_path):
    entry = _trash(client, tmp_path / "notes.txt")
    assert not (tmp_path / "notes.txt").exists()

    response = client.post(f"/v1/recovery/trash/{entry.id}/restore")
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert (tmp_path / "notes.txt").read_text() == "original"
    assert client.get("/v1/recovery").json()["entries"]["trash"] == []


def test_putting_one_back_never_overwrites_unless_asked(client, tmp_path):
    entry = _trash(client, tmp_path / "notes.txt")
    (tmp_path / "notes.txt").write_text("something newer")

    refusal = client.post(f"/v1/recovery/trash/{entry.id}/restore")
    assert refusal.status_code == 409, refusal.text
    body = refusal.json()
    assert body["ok"] is False and body["reason"] == "target_exists"
    assert body["text"].strip(), "a refusal must say why, not just that it failed"
    assert (tmp_path / "notes.txt").read_text() == "something newer"

    accepted = client.post(f"/v1/recovery/trash/{entry.id}/restore", json={"overwrite": True})
    assert accepted.status_code == 200, accepted.text
    assert (tmp_path / "notes.txt").read_text() == "original"


def test_putting_one_back_refuses_a_dangling_symlink_in_the_way(client, tmp_path):
    """G2: the same promise, one shape further. A *dangling* symlink occupies the original path,
    but ``Path.exists()`` is False for it, so the old guard let the restore run straight over it
    and still report success — the link was destroyed while the refusal text promised it could
    not be. An occupied path is occupied whether or not its target still resolves."""
    entry = _trash(client, tmp_path / "notes.txt")
    original = tmp_path / "notes.txt"
    original.symlink_to(tmp_path / "gone")
    assert original.is_symlink() and not original.exists()

    refusal = client.post(f"/v1/recovery/trash/{entry.id}/restore")

    assert refusal.status_code == 409, refusal.text
    assert refusal.json()["reason"] == "target_exists"
    assert original.is_symlink() and not original.exists(), "the link was clobbered"
    # the entry is still in the trash, so the person can retry once the path is clear
    listed = client.get("/v1/recovery").json()["entries"]["trash"]
    assert [row["id"] for row in listed] == [entry.id]


def test_deleting_a_shortcut_moves_the_link_not_the_file_it_points_at(client, tmp_path):
    """G2: the recoverable delete stands in for `rm`, so it must remove what `rm` removes.
    ``rm link`` removes the link and leaves its target alone — but ``_guarded`` resolved the
    final path component, so trashing a shortcut quietly carried the *real file* off to the
    trash and left a dangling link behind. Deleting a shortcut must not move the file it
    points at."""
    real = tmp_path / "real.txt"
    real.write_text("real data")
    link = tmp_path / "shortcut.txt"
    link.symlink_to(real)

    entry = client.manager.recovery.trash(link, reason="run_shell rm (recoverable)")

    assert not link.is_symlink() and not link.exists(), "the link should be gone"
    assert real.exists() and real.read_text() == "real data", "the target was carried away"
    assert Path(entry.dst).is_symlink(), "the trash must hold the link, not the target"


def test_a_shortcut_whose_target_is_gone_can_be_deleted_and_put_back(client, tmp_path):
    """The other half of the same rule: a dangling symlink is still something `rm` deletes, so
    the bin must accept it — and therefore the undo must be able to put that exact shape back
    instead of reporting the payload as gone."""
    link = tmp_path / "shortcut.txt"
    link.symlink_to(tmp_path / "gone")

    entry = client.manager.recovery.trash(link, reason="run_shell rm (recoverable)")
    assert not link.is_symlink(), "the link should have been moved into the trash"

    restored = client.post(f"/v1/recovery/trash/{entry.id}/restore")
    body = restored.json()

    assert restored.status_code == 200, body
    assert body["ok"] is True, body
    assert link.is_symlink() and link.readlink() == tmp_path / "gone"


def test_a_snapshot_can_be_put_back_over_the_change(client, tmp_path):
    target = tmp_path / "budget.csv"
    target.write_text("before")
    client.manager.recovery.begin_turn("t1")
    snapshot = client.manager.recovery.snapshot(
        target, reason="pre-modification", source="write_file"
    )
    target.write_text("after")

    response = client.post(f"/v1/recovery/snapshots/{snapshot.id}/restore")
    assert response.status_code == 200, response.text
    assert target.read_text() == "before"
    rows = client.get("/v1/recovery").json()["entries"]["snapshots"]
    backup, original = rows
    assert backup["reason"] == "pre-restore"
    assert backup["path"] == original["path"] == str(target.resolve())
    assert original["id"] == snapshot.id
    assert backup["id"] != snapshot.id

    response = client.post(f"/v1/recovery/snapshots/{backup['id']}/restore")
    assert response.status_code == 200, response.text
    assert target.read_text() == "after"


def test_an_unknown_id_names_its_own_reason(client):
    for route in ("/v1/recovery/trash/nope/restore", "/v1/recovery/snapshots/nope/restore"):
        response = client.post(route)
        assert response.status_code == 409, response.text
        body = response.json()
        assert body["ok"] is False and body["reason"] == "unknown_entry"
        assert body["text"].strip()
