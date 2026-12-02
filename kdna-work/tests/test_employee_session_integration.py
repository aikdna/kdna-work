"""阶段 1 ② — the employee object wired into the real session path, without a bypass.

The point of these tests: an employee id is a valid ``agent`` selector for a NEW session, the
pin/mode/tool-face actually govern that session, the employee is recorded on the session (and
therefore on the phase-0 usage ledger), and a session that predates the roster is unaffected.
"""

from __future__ import annotations

import json

import pytest

from coworker.employees import EmployeeStore
from coworker.permissions import Mode
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord


class _StubProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):  # pragma: no cover
        raise AssertionError("no model call is expected in these tests")

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture(autouse=True)
def _no_provider_credentials(monkeypatch):
    """Hermetic provider availability: no credential from the developer shell may make a
    'strict pin cannot resolve' case pass or fail by machine."""
    from coworker.providers.registry import provider_descriptors

    for descriptor in provider_descriptors():
        env_key = getattr(descriptor, "env_key", None)
        if env_key:
            monkeypatch.delenv(env_key, raising=False)


def _manager(tmp_path, **kw) -> SessionManager:
    return SessionManager(data_dir=tmp_path / "data", provider=_StubProvider(), **kw)


def _make_employee(manager: SessionManager, tmp_path, **fields):
    payload = {
        "id": "ops-desk",
        "name": "Ops Desk",
        "persona": "cowork",
        "workspace": str(tmp_path),
        "model": "ollama:qwen3.5:4b",
        "permission_mode": "plan",
    }
    return manager.employees.create({**payload, **fields})


def test_an_employee_id_governs_a_new_session_and_is_recorded(tmp_path):
    manager = _manager(tmp_path)
    _make_employee(manager, tmp_path)

    engine = manager.get_engine("emp-session", agent="ops-desk", workspace=str(tmp_path))
    assert engine is not None
    assert engine.model == "ollama:qwen3.5:4b"          # the pin, verbatim
    assert engine.permissions.mode is Mode.PLAN          # the employee's default mode
    assert engine.agent_name == "cowork"                 # the persona binding is unchanged
    assert engine.employee_id == "ops-desk"
    assert engine.usage_employee == "ops-desk"           # ledger attribution

    manager.save("emp-session", engine)
    record = manager.session_store.load("emp-session")
    assert record.agent == "cowork" and record.employee_id == "ops-desk"
    listed = next(s for s in manager.list_sessions() if s["session_id"] == "emp-session")
    assert listed["employee"] == "ops-desk"


def test_a_pinned_model_is_never_silently_swapped(tmp_path):
    manager = _manager(tmp_path)
    manager.model = "openai:gpt-5.6-sol"
    # Nothing in the isolated state dir configures anthropic, so the strict pin cannot resolve.
    _make_employee(manager, tmp_path, model="anthropic:claude-fable-5")
    engine = manager.get_engine("strict-session", agent="ops-desk", workspace=str(tmp_path))
    assert engine.model == "anthropic:claude-fable-5"

    # The opt-in fallback is the only path that substitutes, and it says which model it used.
    manager.employees.update("ops-desk", {"model_fallback": "global_default"})
    fallback_engine = manager.get_engine("fb-session", agent="ops-desk", workspace=str(tmp_path))
    assert fallback_engine.model == "openai:gpt-5.6-sol"


def test_an_employee_can_only_narrow_the_tool_face_in_the_live_engine(tmp_path):
    manager = _manager(tmp_path)
    full = manager.get_engine("full", agent="cowork", workspace=str(tmp_path))
    full_tools = {s["function"]["name"] for s in full.registry.schemas()}

    _make_employee(manager, tmp_path, model="", permission_mode="", tools=["files"])
    narrowed = manager.get_engine("narrow", agent="ops-desk", workspace=str(tmp_path))
    narrowed_tools = {s["function"]["name"] for s in narrowed.registry.schemas()}

    assert narrowed_tools and narrowed_tools < full_tools  # strictly fewer, never more


def test_unpinned_employee_behaves_like_every_session_before_it(tmp_path):
    manager = _manager(tmp_path)
    manager.model = "openai:gpt-5.6-sol"
    manager.employees.create({"id": "plain", "name": "Plain", "persona": "cowork"})
    engine = manager.get_engine("plain-session", agent="plain", workspace=str(tmp_path))
    assert engine.model == "openai:gpt-5.6-sol"
    assert engine.permissions.mode is Mode.INTERACTIVE


def test_legacy_session_without_an_employee_keeps_its_own_binding(tmp_path):
    """A record written before the roster existed: no employee field, no roster file."""
    manager = _manager(tmp_path)
    manager.session_store.save(
        SessionRecord(
            session_id="legacy",
            workspace=str(tmp_path),
            model="offline-model",
            mode="auto",
            agent="cowork",
        )
    )
    assert not manager.employees.path.exists()

    engine = manager.get_engine("legacy")
    assert engine is not None
    assert engine.model == "offline-model"               # the record wins, untouched
    assert engine.permissions.mode is Mode.AUTO
    assert engine.employee_id == ""
    assert not manager.employees.path.exists()           # reading migrated nothing

    # …and the roster can still *name* that session's identity afterwards, with no rewrite.
    derived = manager.employees.resolve("cowork")
    assert derived.source == "derived" and derived.id == "cowork"
    assert manager.session_store.load("legacy").employee_id == ""


def test_an_archived_employee_still_resolves_for_its_existing_sessions(tmp_path):
    manager = _manager(tmp_path)
    _make_employee(manager, tmp_path)
    engine = manager.get_engine("emp-session", agent="ops-desk", workspace=str(tmp_path))
    manager.save("emp-session", engine)
    manager.employees.archive("ops-desk")

    # The session keeps its identity (and its pin) even though the roster hides the employee.
    rebuilt = _manager(tmp_path).get_engine("emp-session")
    assert rebuilt.employee_id == "ops-desk"
    assert rebuilt.model == "ollama:qwen3.5:4b"

    # But an archived employee is not selectable for a NEW session: the name falls back to the
    # ordinary persona resolution (no employee, no pin) instead of reviving the archived identity.
    fresh = manager.get_engine("after-archive", agent="ops-desk", workspace=str(tmp_path))
    assert fresh.employee_id == ""
    assert fresh.model != "ollama:qwen3.5:4b"


def test_a_routine_can_be_owned_by_an_employee(tmp_path):
    manager = _manager(tmp_path)
    _make_employee(manager, tmp_path)

    created = manager.create_automation(
        {
            "title": "Morning inbox digest",
            "instructions": "summarize unread mail",
            "cron": "0 9 * * 1-5",
            "employee": "ops-desk",
        }
    )
    assert created["ok"] is True
    task = created["task"]
    assert task["employee"] == "ops-desk"
    assert task["agent"] == "cowork"                     # the owner's persona, not its id

    # The reverse direction is visible from the employee too.
    assert task["id"] in manager.employees.routines_for(manager.employees.get("ops-desk"))

    unknown = manager.create_automation(
        {"title": "x", "instructions": "y", "cron": "0 9 * * *", "employee": "ghost"}
    )
    assert unknown["ok"] is False and "unknown employee 'ghost'" in unknown["error"]


def test_employee_store_round_trips_through_the_managers_state_dir(tmp_path):
    manager = _manager(tmp_path)
    _make_employee(manager, tmp_path, channels=["slack:C0123@ops"], budget={"max_calls": 25})
    manager.save("emp-session", manager.get_engine("emp-session", agent="ops-desk",
                                                  workspace=str(tmp_path)))

    payload = json.loads(manager.employees.path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert payload["employees"][0]["id"] == "ops-desk"
    # A fresh manager over the same data dir sees the same roster.
    again = _manager(tmp_path)
    assert again.employees.get("ops-desk").budget.max_calls == 25
    assert isinstance(again.employees, EmployeeStore)
