"""阶段 1 ② GUI read surface — `GET /v1/employees` and `GET /v1/employees/{id}`.

The roster's GUI needs exactly two facts the CLI already had: what employees exist (with the
pinned-vs-recommended model distinction intact) and what one employee owns. These tests pin that
both endpoints are READ-ONLY (the roster bytes do not change), that attention/liveness come from
the stored session+inbox facts rather than from a name match, and that an unknown employee is
reported as unknown instead of rendered as an empty roster row.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord


class _StubProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):  # pragma: no cover
        raise AssertionError("no model call is expected in these tests")

    def capabilities(self, model):
        return ModelCapabilities()


def _client(tmp_path, **kw) -> tuple[TestClient, SessionManager]:
    manager = SessionManager(data_dir=tmp_path / "data", provider=_StubProvider(), **kw)
    return TestClient(create_app(manager)), manager


def _make_employee(manager: SessionManager, tmp_path, **fields):
    payload = {
        "id": "ops-desk",
        "name": "Ops Desk",
        "persona": "cowork",
        "workspace": str(tmp_path),
    }
    return manager.employees.create({**payload, **fields})


def test_roster_is_empty_when_no_employee_was_ever_created(tmp_path):
    client, _ = _client(tmp_path)
    body = client.get("/v1/employees").json()
    assert body["ok"] is True
    assert body["readonly"] is True
    assert body["count"] == 0
    assert body["employees"] == []


def test_roster_keeps_pinned_and_recommended_models_apart(tmp_path, monkeypatch):
    """A pin is a pin: the row says where the model CAME FROM, and the persona's recommendation
    stays a separate, clearly-advisory field."""
    from coworker.providers.registry import provider_descriptors

    for descriptor in provider_descriptors():
        env_key = getattr(descriptor, "env_key", None)
        if env_key:
            monkeypatch.delenv(env_key, raising=False)

    client, manager = _client(tmp_path)
    _make_employee(manager, tmp_path, model="anthropic:claude-fable-5", model_fallback="strict")
    _make_employee(manager, tmp_path, id="no-pin", name="No Pin")

    rows = {e["id"]: e for e in client.get("/v1/employees").json()["employees"]}
    pinned = rows["ops-desk"]
    assert pinned["model"]["pinned"] == "anthropic:claude-fable-5"
    # The provider is unconfigured in this hermetic test, so a strict pin fails closed instead
    # of silently becoming another model.
    assert pinned["model"]["ok"] is False
    assert pinned["model"]["source"] == "pinned_unresolved"
    # Fail-closed is the visible proof that nothing advisory (a persona recommendation, a
    # connected provider's default) was silently substituted for the pin.
    assert pinned["model"]["model"] == ""
    assert isinstance(pinned["recommended_models"], list)
    unpinned = rows["no-pin"]
    assert unpinned["model"]["pinned"] == ""
    assert unpinned["model"]["source"] != "pinned"


def test_attention_and_liveness_come_from_the_session_store(tmp_path):
    client, manager = _client(tmp_path)
    _make_employee(manager, tmp_path)
    # A session belongs to this employee because its RECORD says so — nothing here matches on a
    # name or a persona.
    manager.session_store.save(
        SessionRecord(
            session_id="sess-1",
            workspace=str(tmp_path),
            model="",
            mode="interactive",
            agent="cowork",
            employee_id="ops-desk",
            title="Ops session",
        )
    )
    manager.inbox.add("sess-1", "approval", "Run `send_message`?")
    # A second session with no employee must not borrow the count.
    manager.session_store.save(
        SessionRecord(session_id="sess-2", workspace=str(tmp_path), model="", mode="interactive")
    )
    manager.inbox.add("sess-2", "approval", "Unrelated approval")

    row = client.get("/v1/employees").json()["employees"][0]
    assert row["attention"] == 1
    assert row["liveness"] == "idle"
    assert row["sessions"] == 1


def test_detail_reports_owned_routines_and_pending_decisions(tmp_path):
    client, manager = _client(tmp_path)
    _make_employee(manager, tmp_path)
    created = manager.create_automation(
        {
            "title": "Morning brief",
            "instructions": "brief me",
            "cron": "0 9 * * *",
            "employee": "ops-desk",
        }
    )
    assert created["ok"] is True
    task_id = created["task"]["id"]

    manager.session_store.save(
        SessionRecord(
            session_id="sess-1",
            workspace=str(tmp_path),
            model="",
            mode="interactive",
            agent="cowork",
            employee_id="ops-desk",
            title="Ops session",
        )
    )
    manager.inbox.add("sess-1", "question", "Which inbox should this go to?")

    detail = client.get("/v1/employees/ops-desk").json()
    assert detail["ok"] is True and detail["readonly"] is True
    assert detail["employee"]["id"] == "ops-desk"
    assert detail["employee"]["attention"] == 1
    assert [r["id"] for r in detail["routines"]] == [task_id]
    assert detail["routines"][0]["employee"] == "ops-desk"
    assert detail["routines"][0]["state"] in {"ok", "idle", "failing", "degraded", "disabled"}
    item = detail["attention_items"][0]
    assert item["session_id"] == "sess-1"
    assert item["session_title"] == "Ops session"
    assert item["kind"] == "question"
    # Channels ride the same resolved view the CLI prints.
    assert detail["employee"]["channels"] == []


def test_unknown_employee_is_reported_unknown(tmp_path):
    client, _ = _client(tmp_path)
    body = client.get("/v1/employees/does-not-exist").json()
    assert body["ok"] is False
    assert body["error"] == "not found"
    assert body["employee"] is None


def test_archived_employee_is_hidden_unless_explicitly_requested(tmp_path):
    client, manager = _client(tmp_path)
    _make_employee(manager, tmp_path)
    manager.employees.archive("ops-desk")
    assert client.get("/v1/employees").json()["count"] == 0
    with_archived = client.get("/v1/employees", params={"include_archived": "true"}).json()
    assert with_archived["count"] == 1
    assert with_archived["employees"][0]["archived"] is True
    assert with_archived["employees"][0]["enabled"] is False


def test_roster_reads_write_nothing(tmp_path):
    """The two endpoints are read-only: the roster bytes on disk must be byte-identical after a
    list + detail read (阶段 1 ② leaves every write on the CLI)."""
    client, manager = _client(tmp_path)
    _make_employee(manager, tmp_path)
    before = manager.employees.path.read_bytes()
    client.get("/v1/employees")
    client.get("/v1/employees", params={"include_archived": "true"})
    client.get("/v1/employees/ops-desk")
    assert manager.employees.path.read_bytes() == before
