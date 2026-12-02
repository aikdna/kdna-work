"""R4 first slice — the roster page can create an employee (`POST /v1/employees`).

V's `employee-project` runs (`5b9f8fd3` / `26885b2b`) both failed `create-via-ui` with the page's
own words: 「员工由命令行创建（界面这一版只读）」. Read at `c2a9e7b1`: `EmployeeRosterView.tsx:18-21`
is read-only *by construction* while `EmployeeStore.create` (the CLI's own function,
`employees/cli.py:404`) already existed — the write surface was the missing half.

RED before the change: the route does not exist, so the POST answers 405 and nothing is created.
This pins the thin-seam choice: the route reuses the CLI's function, so both entry points cannot
drift; refusals come back as a sentence the page can show.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app


class _StubProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):  # pragma: no cover
        raise AssertionError("no model call is expected in these tests")

    def capabilities(self, model):
        return ModelCapabilities()


def _client(tmp_path):
    manager = SessionManager(data_dir=tmp_path / "data", provider=_StubProvider())
    return TestClient(create_app(manager)), manager


PAYLOAD = {"name": "Ops Desk", "persona": "cowork"}


def test_the_roster_page_creates_an_employee_through_the_same_store_the_cli_uses(tmp_path):
    client, manager = _client(tmp_path)
    before = set(manager.employees.known_ids())

    response = client.post("/v1/employees", json={**PAYLOAD, "workspace": str(tmp_path)})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["employee"]["name"] == "Ops Desk"
    # The store is the authority (同一个 store：CLI 与页面不会各写一份名册)
    created = manager.employees.get(body["employee"]["id"])
    assert created is not None and created.name == "Ops Desk" and created.persona == "cowork"
    assert set(manager.employees.known_ids()) - before == {body["employee"]["id"]}
    # And the read surface the page refreshes shows it.
    roster = client.get("/v1/employees")
    assert roster.status_code == 200 and "Ops Desk" in roster.text


def test_a_refused_create_answers_with_a_sentence_and_writes_nothing(tmp_path):
    client, manager = _client(tmp_path)
    before = set(manager.employees.known_ids())

    # Empty name → the store's own validation refuses; the page gets the reason, not a blank click.
    response = client.post("/v1/employees", json={"name": "", "persona": "cowork"})

    assert response.status_code == 400, response.text
    body = response.json()
    assert body["ok"] is False and body["error"]
    assert set(manager.employees.known_ids()) == before


def test_a_duplicate_name_is_refused_with_the_stores_own_reason(tmp_path):
    client, manager = _client(tmp_path)
    manager.employees.create({**PAYLOAD, "workspace": str(tmp_path)})

    again = client.post("/v1/employees", json={**PAYLOAD, "workspace": str(tmp_path)})

    assert again.status_code == 400, again.text
    assert "already exists" in again.json()["error"]
