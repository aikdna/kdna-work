"""Legacy archive reads are explicit, isolated and reversible."""

from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from coworker.conversations import ConversationStore
from coworker.server import create_app
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord


ROUTE = "/v1/recovery/legacy-archive"
SESSION_ID = "shared-fixture-id"


def _save(root, text):
    store = ConversationStore(root)
    try:
        store.save(SessionRecord(
            session_id=SESSION_ID, workspace="", model="", mode="interactive",
            title=text, messages=[{"role": "user", "content": text}],
        ))
    finally:
        store.close()


def _files(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_open_and_return_use_distinct_conversations_without_writing_either_root(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    archive = tmp_path / ".config" / "coworker"
    current = tmp_path / "current"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(current))
    monkeypatch.setenv("COWORKER_API_TOKEN", "synthetic-archive-token")
    _save(archive, "Synthetic old conversation")
    _save(current, "Synthetic current conversation")
    (archive / ".env").write_text("SYNTHETIC_SECRET=never copied", encoding="utf-8")
    (tmp_path / "kdna-work").mkdir()
    assets = tmp_path / "kdna-library" / "assets"
    assets.mkdir(parents=True)
    (assets / "synthetic.kdna").touch()
    manager = SessionManager(data_dir=current)
    client = TestClient(create_app(manager))
    copies = tmp_path / "copies"
    copies.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(copies))
    before = _files(archive), _files(current)
    history = f"/v1/sessions/{SESSION_ID}/messages"

    assert client.post(f"{ROUTE}/open").status_code == 401
    client.headers["x-kdna-work-token"] = "synthetic-archive-token"
    status = client.get(ROUTE)
    assert status.status_code == 200, status.text
    info = status.json()
    assert info["state"] == "available"
    assert info["legacy_files"]["available"] and info["local_assets"]["available"]
    assert "sessions" not in info and "messages" not in info
    assert not list(copies.iterdir())
    assert client.get(history).json()["messages"][0]["content"] == "Synthetic current conversation"

    opened = client.post(f"{ROUTE}/open")
    assert opened.status_code == 200, opened.text
    handle = opened.json()["handle"]
    copy, = copies.iterdir()
    assert set(_files(copy)) == {"coworker.db", f"conversations/{SESSION_ID}.jsonl"}
    assert opened.json()["sessions"] == [{"id": SESSION_ID, "title": "Synthetic old conversation"}]
    old_history = f"{ROUTE}/{handle}/sessions/{SESSION_ID}"
    selected = client.get(old_history)
    assert selected.status_code == 200, selected.text
    assert selected.json()["messages"] == [{"role": "user", "text": "Synthetic old conversation"}]
    assert client.get(f"{ROUTE}/{handle}/sessions/unknown").status_code == 404
    assert client.delete(f"{ROUTE}/{handle}").status_code == 200
    assert not list(copies.iterdir())
    assert client.get(old_history).status_code == 404
    assert client.get(history).json()["messages"][0]["content"] == "Synthetic current conversation"
    assert (_files(archive), _files(current)) == before


def test_state_override_pointing_at_legacy_never_creates_an_archive_of_active_data(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    current = tmp_path / ".config" / "coworker"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(current))
    _save(current, "Synthetic active conversation")
    client = TestClient(create_app(SessionManager(data_dir=current)))

    assert client.get(ROUTE).json()["state"] == "already_current"
    opened = client.post(f"{ROUTE}/open")
    assert opened.status_code == 409
    assert opened.json()["code"] == "legacy_archive_already_current"


def test_local_archive_ignores_unrelated_files_and_refuses_symlinked_chat_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    archive = tmp_path / ".config" / "coworker"
    current = tmp_path / "current"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(current))
    _save(archive, "Synthetic original")
    external = tmp_path / "outside.jsonl"
    external.write_text('{"role":"user","content":"synthetic outside root"}\n', encoding="utf-8")
    chat = archive / "conversations" / f"{SESSION_ID}.jsonl"
    chat.unlink()
    chat.symlink_to(external)
    client = TestClient(create_app(SessionManager(data_dir=current)))

    opened = client.post(f"{ROUTE}/open")
    assert opened.status_code == 409, opened.text
    assert opened.json()["code"] == "legacy_archive_source_unavailable"
    assert chat.is_symlink()
