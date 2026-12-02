"""In-process controls for the opt-in local development restart lease."""
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from coworker.server import local_development
from coworker.server.app import create_app
from coworker.server.manager import SessionManager


@pytest.fixture
def development(tmp_path, monkeypatch):
    profile = tmp_path / "work-local-entry" / "development"
    state = profile / "home" / "state"
    state.mkdir(parents=True)
    (profile / "identity").write_text("isolated-development-subject")
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("KDNWORK_LOCAL_DEV_COORDINATION", "1")
    monkeypatch.setenv("KDNA_ACCOUNT_APP_ID", "kdna-work-local-development")
    status = {"enabled": True, "signed_in": True, "identity_state": "ACTIVATED_LOCAL",
              "region": "overseas", "user_id": "isolated-development-subject"}
    monkeypatch.setattr(local_development.account_wall, "status", lambda: status)
    manager = SessionManager(data_dir=state)
    app = FastAPI()
    local_development.register(app, manager, "local-fixture-token")

    @app.post("/existing-route")
    async def existing_route():
        return {"ok": True}

    return app, manager, status


def test_already_claimed_but_not_yet_persisted_turn_is_busy(development):
    _, manager, _ = development
    assert manager.try_mark_running("not-yet-on-disk")
    assert manager.session_store.load("not-yet-on-disk") is None
    assert manager.local_development_restart.reserve() == {"status": "busy"}


def test_title_and_subagent_activity_are_busy(development, monkeypatch):
    _, manager, _ = development
    manager._autotitle_inflight.add("pending-title")
    assert manager.local_development_restart.reserve() == {"status": "busy"}
    manager._autotitle_inflight.clear()
    monkeypatch.setattr(local_development, "active_session_ids", lambda: ["pending-worker"])
    assert manager.local_development_restart.reserve() == {"status": "busy"}


def test_idle_lease_temporarily_blocks_admission_and_expires(development, monkeypatch):
    app, manager, _ = development
    fake_now = 500.0
    monkeypatch.setattr(local_development, "time", type("Clock", (), {"monotonic": lambda: fake_now}))
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        response = client.post(local_development.LEASE_PATH, headers={"X-Kdna-Work-Token": "local-fixture-token"})
        assert response.json() == {"status": "idle", "lease_seconds": local_development.LEASE_SECONDS}
        assert not manager.try_mark_running("message-during-lease")
        assert client.post("/existing-route").status_code == 409
        fake_now += local_development.LEASE_SECONDS
        assert client.post("/existing-route").json() == {"ok": True}
        assert manager.try_mark_running("message-after-lease")


def test_browser_remote_missing_header_and_signed_out_cannot_reserve(development):
    app, manager, status = development
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        assert client.post(local_development.LEASE_PATH).status_code == 403
        headers = {"X-Kdna-Work-Token": "local-fixture-token", "Origin": "http://127.0.0.1:3496"}
        assert client.post(local_development.LEASE_PATH, headers=headers).status_code == 403
    with TestClient(app, client=("192.0.2.4", 1)) as client:
        assert client.post(local_development.LEASE_PATH, headers={"X-Kdna-Work-Token": "local-fixture-token"}).status_code == 403
    status["signed_in"] = False
    assert manager.local_development_restart.reserve() == {"status": "unknown"}
    status["signed_in"] = True
    status["user_id"] = "different-subject-fixture"
    assert manager.local_development_restart.reserve() == {"status": "unknown"}


def test_real_signed_out_wall_allows_only_explicit_resume_with_durable_intent(development, monkeypatch):
    _, manager, status = development
    status.update(signed_in=False, identity_state="UNVERIFIED", user_id="")
    monkeypatch.setenv("COWORKER_API_TOKEN", "local-fixture-token")
    monkeypatch.setenv("KDNWORK_WALL_ENABLED", "1")
    client = TestClient(create_app(manager), base_url="http://127.0.0.1", client=("127.0.0.1", 1))
    headers = {"X-Kdna-Work-Token": "local-fixture-token"}
    resume = {**headers, local_development.INTENT_HEADER: "resume"}
    assert client.post(local_development.LEASE_PATH, headers=headers).status_code == 401
    assert client.post(local_development.LEASE_PATH, headers=resume).json() == {"status": "unknown"}
    local_development.account_wall._write_intent("deny", "a" * 48)
    assert client.get("/v1/sessions", headers=resume).status_code == 401
    assert client.post(local_development.LEASE_PATH,
                       headers={**resume, "Origin": "http://127.0.0.1:3496"}).status_code == 403
    assert client.post(local_development.LEASE_PATH, headers=resume).json()["status"] == "idle"
    assert local_development.account_wall._read_intent()["state"] == "deny"


def test_nonempty_project_store_is_unknown(development):
    _, manager, _ = development
    projects = manager.data_dir / "projects"
    projects.mkdir()
    (projects / "unseen.json").write_text("{}")
    assert manager.local_development_restart.reserve() == {"status": "unknown"}


def test_default_and_packaged_apps_do_not_register_route(development, monkeypatch):
    _, manager, _ = development
    monkeypatch.delenv("KDNWORK_LOCAL_DEV_COORDINATION")
    app = FastAPI()
    local_development.register(app, manager, "local-fixture-token")
    assert local_development.LEASE_PATH not in [route.path for route in app.routes]
    monkeypatch.setenv("KDNWORK_LOCAL_DEV_COORDINATION", "1")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    local_development.register(app, manager, "local-fixture-token")
    assert local_development.LEASE_PATH not in [route.path for route in app.routes]
