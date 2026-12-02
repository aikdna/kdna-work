"""The first ordinary task uses its own explicitly selected directory."""

from __future__ import annotations

import asyncio
import hashlib

import httpx
import pytest

from coworker.server import create_app
from coworker.server.manager import SessionManager
from test_task_desktop_surface import STUB_REPLY, StubProvider
from test_task_judgment import _block_from_messages, _library_asset, _selection, requires_cli


class CountingProvider(StubProvider):
    def __init__(self):
        self.requests = []

    def complete(self, **request):
        self.requests.append(request)
        return super().complete(**request)


def _client(manager):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(manager)), base_url="http://127.0.0.1")


async def _completed(client, task_id):
    for _ in range(200):
        details = await client.get(f"/v1/tasks/{task_id}")
        assert details.status_code == 200
        row = details.json()["task"]
        if row["state"] in {"answered", "failed"}:
            return row
        await asyncio.sleep(0.02)
    pytest.fail("ordinary task never settled")


@pytest.mark.asyncio
async def test_missing_or_invalid_folder_does_not_create_a_failed_task(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    provider = CountingProvider()
    manager = SessionManager(data_dir=state, provider=provider)
    try:
        async with _client(manager) as client:
            payload = {"text": "将活动安排概括成三条。", "selection": "none"}
            response = await client.post("/v1/tasks", json=payload)
            assert response.status_code == 400
            assert response.json()["code"] == "task_workspace_required"
            regular_file = tmp_path / "ordinary.txt"
            regular_file.write_text("fixture", encoding="utf-8")
            for invalid in (str(tmp_path / "removed"), str(regular_file), ".", 3):
                response = await client.post("/v1/tasks", json={**payload, "workspace": invalid})
                assert response.status_code == 400
                assert response.json()["code"] == "task_workspace_invalid"
            snapshot = (await client.get("/v1/tasks")).json()
            assert snapshot["desktop_workspace"] is None
            assert snapshot["tasks"] == [] and manager.session_store.list() == []
            assert not provider.requests
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_selected_folder_stays_task_local_and_survives_cold_reopen(tmp_path, monkeypatch):
    state = tmp_path / "state"
    chosen = tmp_path / "task-folder"
    ordinary = tmp_path / "conversation-folder"
    chosen.mkdir()
    ordinary.mkdir()
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    provider = CountingProvider()
    manager = SessionManager(data_dir=state, provider=provider)
    draft = "将本次活动安排概括成三条。"
    try:
        async with _client(manager) as client:
            opened = await client.post("/v1/workspaces/open", json={"path": str(ordinary)})
            assert opened.json()["ok"]
            response = await client.post("/v1/tasks", json={"text": draft, "selection": "none", "workspace": str(chosen)})
            assert response.status_code == 200 and response.json()["created"]
            task_id = response.json()["task"]["task_id"]
            row = await _completed(client, task_id)
            assert row["state"] == "answered" and row["result"] == STUB_REPLY
            assert row["text"] == draft and row["judgment"]["mode"] == "none"
            assert row["session_workspace"] == str(chosen.resolve()) and row["attempts"] == 1
            assert manager.current_workspace == str(ordinary.resolve())
            assert len(provider.requests) == 1
    finally:
        await manager.aclose()

    reopened = SessionManager(data_dir=state, provider=provider)
    try:
        async with _client(reopened) as client:
            row = await _completed(client, task_id)
            assert row["session_workspace"] == str(chosen.resolve()) and row["attempts"] == 1
            assert row["text"] == draft and row["judgment"]["mode"] == "none"
            assert row["state"] == "answered" and row["result"] == STUB_REPLY
            assert len(provider.requests) == 1
    finally:
        await reopened.aclose()


@pytest.mark.asyncio
async def test_a_refused_task_store_write_rolls_back_the_prepared_session(tmp_path, monkeypatch):
    state = tmp_path / "state"
    chosen = tmp_path / "task-folder"
    chosen.mkdir()
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    provider = CountingProvider()
    manager = SessionManager(data_dir=state, provider=provider)

    def fail_commit():
        raise OSError("isolated task store fixture")

    try:
        monkeypatch.setattr(manager.tasks, "_save", fail_commit)
        async with _client(manager) as client:
            response = await client.post("/v1/tasks", json={
                "text": "概括活动安排。", "selection": "none", "workspace": str(chosen),
            })
            assert response.status_code == 400 and response.json()["code"] == "task_create_unavailable"
            assert manager.tasks.list() == [] and manager.session_store.list() == []
            assert not provider.requests
    finally:
        await manager.aclose()


@requires_cli
@pytest.mark.asyncio
async def test_first_task_retains_real_judgment_and_chosen_folder_after_reopen(tmp_path, monkeypatch):
    state = tmp_path / "state"
    chosen = tmp_path / "task-folder"
    chosen.mkdir()
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    library, created = _library_asset(tmp_path)
    selection = _selection(created)
    provider = CountingProvider()
    manager = SessionManager(data_dir=state, provider=provider)
    manager._kdna_library = library
    draft = "使用判断整理活动安排。"
    try:
        async with _client(manager) as client:
            assert manager.current_workspace is None
            response = await client.post("/v1/tasks", json={
                "text": draft, "selection": selection, "workspace": str(chosen),
            })
            assert response.status_code == 200 and response.json()["created"], response.text
            task_id = response.json()["task"]["task_id"]
            row = await _completed(client, task_id)
            assert row["state"] == "answered" and row["result"] == STUB_REPLY
            assert row["text"] == draft and row["session_workspace"] == str(chosen.resolve())
            judgment = row["judgment"]
            assert judgment["selection"] == selection and judgment["mode"] == "selected"
            assert [attempt["n"] for attempt in judgment["attempts"]] == [1]
            assert row["attempts"] == 1 and len(provider.requests) == 1
            block = _block_from_messages(provider.requests[0]["messages"])
            assert "sha256:" + hashlib.sha256(block.encode("utf-8")).hexdigest() == judgment["hashes"]["prepared_block_sha256"]
            assert manager.current_workspace is None
    finally:
        await manager.aclose()

    reopened = SessionManager(data_dir=state, provider=provider)
    try:
        async with _client(reopened) as client:
            cold = await _completed(client, task_id)
            assert cold == row
            history = await client.get(f"/v1/sessions/{row['session_id']}/messages")
            assert history.status_code == 200
            assert any(item.get("role") == "user" and item.get("content") == draft for item in history.json()["messages"])
            assert len(provider.requests) == 1
    finally:
        await reopened.aclose()
