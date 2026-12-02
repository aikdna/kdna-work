"""G3 ② — the refusal switch gets a door that is not a terminal.

The key `[executor].interactive_fallback` existed, `executor status` could report it, and
`executor fallback allow|refuse` could write it — but **only the CLI could**, and the GUI had no
route that writes config at all. So "you can refuse the unisolated fallback" was true of the code
and false of the product for anyone who does not live in a terminal.

This unit adds the write half as the *same* write the CLI performs (no new storage, no new
permission path, no execution branch), and pins that a body which is not a boolean is refused
rather than guessed at.

RED before this change, by observation: `POST /v1/executor/fallback` was a **404**, and the global
config never gained `interactive_fallback`.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from coworker.server import SessionManager, create_app


@pytest.fixture()
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    return TestClient(create_app(manager))


def test_refusing_writes_the_same_key_the_cli_writes(client):
    res = client.post("/v1/executor/fallback", json={"allow": False})

    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["interactive_fallback"] == "refuse"

    from coworker.config import executor_settings, global_config_path

    assert executor_settings().get("interactive_fallback") is False
    assert str(global_config_path()) == body["config"]

    # …and the read side a session would get now says so, without launching anything.
    from coworker.tools.executor_policy import policy_from_env

    assert policy_from_env().allow_interactive_local_fallback is False


def test_allowing_is_written_and_named(client):
    res = client.post("/v1/executor/fallback", json={"allow": True})

    assert res.status_code == 200
    assert res.json()["interactive_fallback"] == "allow"

    from coworker.config import executor_settings

    assert executor_settings().get("interactive_fallback") is True


@pytest.mark.parametrize("body", [{}, {"allow": "yes"}, {"allow": 1}, {"decision": "refuse"}])
def test_a_body_that_is_not_a_boolean_is_refused_not_guessed(client, body):
    res = client.post("/v1/executor/fallback", json=body)

    assert res.status_code == 400, body
    assert res.json()["ok"] is False

    from coworker.config import executor_settings

    assert "interactive_fallback" not in (executor_settings() or {})
