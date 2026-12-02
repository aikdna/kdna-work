"""Add/remove Slack workspace profiles locally without a closed cloud broker."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from coworker.connectors.setup import managed_connect_slack_install
from coworker.server import SessionManager, create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    app = create_app(manager)
    with TestClient(app) as c:
        c.manager = manager
        yield c


def _install(client, team_id: str) -> dict:
    return managed_connect_slack_install(
        client.manager.secrets,
        {
            "connector": "slack",
            "team_id": team_id,
            "access_token": f"xoxb-{team_id}",
            "bot_user_id": "B1",
            "slack_user_id": f"U_{team_id}",
            "account": f"Workspace {team_id}",
            "team_domain": f"dom-{team_id.lower()}",
            "connection_id": f"conn_{team_id}",
        },
    )


def test_disconnect_one_workspace_keeps_the_other(client):
    for t in ("T1", "T2"):
        assert _install(client, t)["ok"] is True

    body = client.post("/v1/connectors/slack/workspaces/T1/disconnect").json()
    assert body["ok"] is True and body["remaining_workspaces"] == 1
    assert client.manager.secrets.get("slack:team:T1") is None
    assert client.manager.secrets.get("slack:team:T2") is not None
    # connector still connected in relay mode for the surviving workspace
    slack = next(c for c in client.manager.list_connectors() if c["name"] == "slack")
    assert slack["connected"] is True
    assert [w["team_id"] for w in slack["workspaces"]] == ["T2"]


def test_disconnect_last_workspace_flips_connector_off(client):
    assert _install(client, "T1")["ok"] is True

    body = client.post("/v1/connectors/slack/workspaces/T1/disconnect").json()
    assert body["ok"] is True and body["remaining_workspaces"] == 0
    assert client.manager.secrets.get("slack:default") is None
    slack = next(c for c in client.manager.list_connectors() if c["name"] == "slack")
    assert slack["connected"] is False


def test_last_disconnect_never_resurrects_manual_creds(client):
    # Manual Socket Mode tokens stored BEFORE the relay switch must stay stored
    # but disabled — removing the last workspace must not start listening on them.
    client.manager.secrets.put(
        "slack:default",
        {"type": "token", "bot_token": "xoxb-manual", "app_token": "xapp-manual"},
    )
    assert _install(client, "T1")["ok"] is True
    client.post("/v1/connectors/slack/workspaces/T1/disconnect")

    default = client.manager.secrets.get("slack:default")
    assert default["bot_token"] == "xoxb-manual"  # creds kept for a manual re-enable
    assert default["enabled"] is False and "mode" not in default
    from coworker.connectors import load_settings

    assert load_settings(client.manager.secrets)["slack"].enabled is False


def test_disconnect_unknown_workspace_errors(client):
    body = client.post("/v1/connectors/slack/workspaces/T_NOPE/disconnect").json()
    assert body["ok"] is False
