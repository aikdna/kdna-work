"""阶段 1 ② — the employee object, the roster file, migration, and the CLI surface.

These tests are the "old data keeps working / nothing is lost" half of the deliverable:
every case starts from a *legacy* install (no ``employees.json``) and proves the roster lives
beside the existing state instead of rewriting it.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from coworker.conversations import ConversationStore
from coworker.employees import Employee, EmployeeError, EmployeeStore
from coworker.inbox import InboxStore
from coworker.personas import PersonaRegistry
from coworker.sessions import SessionRecord

REPO = Path(__file__).resolve().parent.parent


def _store(state: Path) -> EmployeeStore:
    personas = PersonaRegistry(state_path=state / "personas.json")
    return EmployeeStore(state / "employees.json", personas=personas)


# --------------------------------------------------------------------------- #
# CRUD
# --------------------------------------------------------------------------- #
def test_create_read_update_archive_roundtrip(tmp_path):
    state = tmp_path / "state"
    store = _store(state)

    created = store.create(
        {
            "id": "ops-desk",
            "name": "Ops Desk",
            "persona": "ops",
            "workspace": str(tmp_path),
            "model": "ollama:qwen3.5:4b",
            "permission_mode": "interactive",
            "channels": ["slack:C0123@ops"],
            "work_hours": {"enabled": True, "windows": [
                {"days": ["mon", "tue"], "start": "09:00", "end": "12:30"}]},
            "budget": {"max_tokens": 1000, "window": "day"},
        }
    )
    assert created.id == "ops-desk"
    assert created.memory_scope == "employee:ops-desk"  # convention, not a new authority

    # A fresh store over the same file sees the same record (real persistence).
    reloaded = _store(state).get("ops-desk")
    assert reloaded is not None
    assert reloaded.model == "ollama:qwen3.5:4b"
    assert [c.channel for c in reloaded.channels] == ["slack"]
    assert reloaded.channels[0].target == "C0123"
    assert reloaded.channels[0].inbox == "ops"
    assert reloaded.work_hours.windows[0].start == "09:00"

    updated = store.update("ops-desk", {"name": "Ops Night", "model": "ollama:qwen3-moe:30b"})
    assert updated.name == "Ops Night"
    assert updated.model == "ollama:qwen3-moe:30b"
    assert updated.created_at == created.created_at  # identity of the record is stable
    assert store.update("ops-desk", {"model": None}).model == ""  # explicit clear

    archived = store.archive("ops-desk")
    assert archived.archived is True and archived.enabled is False
    assert store.list() == []
    assert [e.id for e in store.list(include_archived=True)] == ["ops-desk"]
    # Archiving keeps the record — a session that ran as this employee stays explainable.
    assert _store(state).get("ops-desk").archived is True

    with pytest.raises(EmployeeError):
        store.archive("ops-desk")  # already archived
    with pytest.raises(EmployeeError):
        store.update("nobody", {"name": "x"})
    with pytest.raises(EmployeeError):
        store.create({"id": "ops-desk", "name": "dup", "persona": "ops"})


def test_roster_file_is_private_json_with_one_backup(tmp_path):
    state = tmp_path / "state"
    store = _store(state)
    store.create({"id": "a", "name": "A", "persona": "cowork"})
    assert not store.path.with_name("employees.json.bak").exists()
    store.update("a", {"name": "A2"})
    backup = store.path.with_name("employees.json.bak")
    assert backup.exists()
    previous = json.loads(backup.read_text(encoding="utf-8"))
    assert previous["employees"][0]["name"] == "A"  # the previous generation, recoverable
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    assert payload["version"] == 1 and payload["employees"][0]["name"] == "A2"
    assert (store.path.stat().st_mode & 0o777) == 0o600


def test_broken_roster_reports_where_to_recover(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "employees.json").write_text("{ not json", encoding="utf-8")
    with pytest.raises(EmployeeError) as excinfo:
        _store(state).list()
    assert "employees.json" in str(excinfo.value) and ".bak" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "payload, expected",
    [
        ({"id": "Bad Id", "name": "x", "persona": "ops"}, "id 'Bad Id' is invalid"),
        ({"id": "ok1", "name": "", "persona": "ops"}, "name is required"),
        ({"id": "ok2", "name": "x", "persona": "nope"}, "not installed"),
        ({"id": "ok3", "name": "x", "persona": "ops", "workspace": "relative/dir"},
         "must be an absolute path"),
        ({"id": "ok4", "name": "x", "persona": "ops", "model": "bogus:model"},
         "unknown provider prefix"),
        ({"id": "ok5", "name": "x", "persona": "ops", "permission_mode": "chaos"},
         "permission_mode 'chaos'"),
        ({"id": "ok6", "name": "x", "persona": "ops", "tools": ["no-such-capability"]},
         "unknown capabilities"),
        ({"id": "ok7", "name": "x", "persona": "ops", "channels": ["slack"]},
         "needs a target"),
        ({"id": "ok8", "name": "x", "persona": "ops", "channels": ["pigeon:C1"]},
         "not one of"),
        ({"id": "ok9", "name": "x", "persona": "ops", "memory_namespace": " bad"},
         "memory_namespace"),
        ({"id": "ok10", "name": "x", "persona": "ops",
          "work_hours": {"enabled": True,
                         "windows": [{"days": ["funday"], "start": "09:00", "end": "10:00"}]}},
         "unknown days"),
        ({"id": "ok11", "name": "x", "persona": "ops",
          "work_hours": {"enabled": True,
                         "windows": [{"days": ["mon"], "start": "10:00", "end": "09:00"}]}},
         "must start before it ends"),
        ({"id": "ok12", "name": "x", "persona": "ops",
          "work_hours": {"enabled": True, "timezone": "Mars/Olympus"}},
         "timezone"),
        ({"id": "ok13", "name": "x", "persona": "ops",
          "budget": {"max_tokens": 0}}, "positive integer"),
        ({"id": "ok14", "name": "x", "persona": "ops",
          "budget": {"window": "hour"}}, "budget.window"),
        ({"id": "ok15", "name": "x", "persona": "ops",
          "budget": {"on_exceed": "block"}}, "never gate a turn"),
    ],
)
def test_validation_messages_are_specific(tmp_path, payload, expected):
    with pytest.raises(EmployeeError) as excinfo:
        _store(tmp_path / "state").create(payload)
    assert any(expected in problem for problem in excinfo.value.problems), excinfo.value.problems


def test_employee_can_only_narrow_the_persona_tool_face(tmp_path):
    """Identity grants no capability: a tool the persona never declared is rejected."""
    state = tmp_path / "state"
    store = _store(state)
    entry = store.persona_entry("cowork")
    assert entry is not None and entry.tools, "cowork must declare a capability face"

    # A subset is accepted (narrowing) …
    narrowed = store.create({"id": "narrow", "name": "Narrow", "persona": "cowork",
                             "tools": list(entry.tools)[:1]})
    assert narrowed.tools == list(entry.tools)[:1]

    # … widening is refused with an explanation that names the persona's face.
    with pytest.raises(EmployeeError) as excinfo:
        store.create({"id": "wide", "name": "Wide", "persona": "cowork",
                      "tools": [*entry.tools, "unreleased_superpower"]})
    assert "no capabilities" not in str(excinfo.value)  # guard: message is the real one
    assert any("outside persona" in p or "unknown capabilities" in p
               for p in excinfo.value.problems), excinfo.value.problems


def test_budget_cannot_be_a_gate(tmp_path):
    """Plan §1 invariant #4 is encoded in the object: warn is the only action."""
    store = _store(tmp_path / "state")
    assert Employee(id="e", name="E").budget.on_exceed == "warn"
    with pytest.raises(EmployeeError) as excinfo:
        store.create({"id": "e", "name": "E", "persona": "cowork",
                      "budget": {"max_calls": 10, "on_exceed": "deny"}})
    assert any("never gate a turn" in p for p in excinfo.value.problems)


# --------------------------------------------------------------------------- #
# legacy data + migration
# --------------------------------------------------------------------------- #
def _legacy_install(state: Path, tmp_path: Path) -> dict[str, bytes]:
    """A pre-roster install: personas state, a session, an inbox item. No employees.json."""
    state.mkdir(parents=True, exist_ok=True)
    registry = PersonaRegistry(state_path=state / "personas.json")
    registry.set_enabled("ops", True)
    sessions = ConversationStore(state)
    sessions.save(
        SessionRecord(
            session_id="legacy-1",
            workspace=str(tmp_path),
            model="gpt-5.5",
            mode="interactive",
            agent="ops",
        )
    )
    inbox = InboxStore(state / "inbox.json")
    inbox.add("legacy-1", "approval", "legacy item")
    assert not (state / "employees.json").exists()
    return {
        name: (state / name).read_bytes()
        for name in ("personas.json", "inbox.json", "coworker.db")
    }


def test_legacy_session_resolves_to_a_derived_default_employee(tmp_path):
    state = tmp_path / "state"
    _legacy_install(state, tmp_path)
    store = _store(state)

    resolved = store.resolve("ops")
    assert resolved.id == "ops" and resolved.source == "derived"
    # Reading a legacy session's employee writes nothing at all.
    assert not store.path.exists()
    sessions = ConversationStore(state)
    record = sessions.load("legacy-1")
    assert record.employee_id == "" and record.agent == "ops"
    assert store.resolve(record.agent or "code").id == "ops"

    # An unknown handle is a readable error listing what does exist.
    with pytest.raises(EmployeeError) as excinfo:
        store.resolve("ghost")
    assert "unknown employee or persona 'ghost'" in str(excinfo.value)
    assert "ops" in str(excinfo.value)


def test_migration_is_additive_idempotent_and_touches_nothing_else(tmp_path):
    state = tmp_path / "state"
    before = _legacy_install(state, tmp_path)
    store = _store(state)

    plan = store.migrate(dry_run=True)
    assert "cowork" in plan["created"] and not store.path.exists()  # dry run writes nothing

    created = store.migrate()
    assert set(created["created"]) >= {"cowork", "code", "ops", "chat"}
    assert created["roster_size"] == len(created["created"])
    again = store.migrate()
    assert again["created"] == []  # idempotent
    assert set(again["skipped_existing"]) >= {"cowork", "ops"}

    # Materialized defaults change no behavior: no pin, no mode override, same persona.
    cowork = store.get("cowork")
    assert cowork.model == "" and cowork.permission_mode == "" and cowork.persona == "cowork"

    # Nothing else on disk moved: byte-identical everywhere except the new roster file.
    after = {
        name: (state / name).read_bytes()
        for name in ("personas.json", "inbox.json", "coworker.db")
    }
    assert after == before
    assert (state / "employees.json").exists()
    # …and the legacy session still loads with an empty employee id.
    assert ConversationStore(state).load("legacy-1").employee_id == ""


def test_migrate_never_overwrites_an_existing_employee(tmp_path):
    state = tmp_path / "state"
    _legacy_install(state, tmp_path)
    store = _store(state)
    store.create({"id": "ops", "name": "My Ops", "persona": "ops", "model": "openai:gpt-5.6-sol"})
    result = store.migrate()
    assert "ops" in result["skipped_existing"]
    assert store.get("ops").model == "openai:gpt-5.6-sol"  # untouched


def test_creating_an_employee_does_not_touch_sessions_or_personas(tmp_path):
    state = tmp_path / "state"
    before = _legacy_install(state, tmp_path)
    store = _store(state)
    store.create({"id": "new-hire", "name": "New Hire", "persona": "cowork"})
    store.update("new-hire", {"model": "openai:gpt-5.6-sol"})
    store.archive("new-hire")
    after = {
        name: (state / name).read_bytes()
        for name in ("personas.json", "inbox.json", "coworker.db")
    }
    assert after == before
    assert ConversationStore(state).load("legacy-1") is not None


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _cli(state: Path, *args: str) -> subprocess.CompletedProcess:
    # A scrubbed env: no provider credential may leak in from the developer shell, or a
    # "pinned model whose provider is not configured" test would silently pass/fail by machine.
    env = dict(os.environ)
    for name in _provider_env_keys():
        env.pop(name, None)
    env["COWORKER_STATE_DIR"] = str(state)
    return subprocess.run(
        [sys.executable, "-m", "coworker.employees", *args],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
    )


def _provider_env_keys() -> list[str]:
    from coworker.providers.registry import provider_descriptors

    return [d.env_key for d in provider_descriptors() if getattr(d, "env_key", None)]


@contextlib.contextmanager
def _stub_ollama_server(state: Path):
    """Run an ephemeral loopback Ollama `/api/version` stub and point the isolated
    state dir at it so CLI tests never depend on a host Ollama daemon."""
    import http.server
    import threading
    from coworker.secrets import SecretStore

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"version":"0.0.0-test"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        state.mkdir(parents=True, exist_ok=True)
        SecretStore(state / "secrets.json").put(
            "provider:ollama", {"base_url": f"http://127.0.0.1:{port}"}
        )
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def test_cli_list_show_create_update_archive(tmp_path):
    state = tmp_path / "state"

    with _stub_ollama_server(state):
        empty = _cli(state, "list")
        assert empty.returncode == 0 and "no employees" in empty.stdout

        created = _cli(state, "create", "--name", "Ops Desk", "--persona", "ops",
                       "--model", "ollama:qwen3.5:4b", "--channel", "slack:C1@ops",
                       "--work-hours", "mon-fri 09:00-18:00", "--budget-tokens", "500")
        assert created.returncode == 0, created.stderr
        assert "created employee 'ops-desk'" in created.stdout

        listing = _cli(state, "list")
        assert "ops-desk" in listing.stdout and "ollama:qwen3.5:4b" in listing.stdout

        shown = _cli(state, "show", "ops-desk")
        assert shown.returncode == 0, shown.stdout + shown.stderr
        assert "Ops Desk" in shown.stdout and "on duty" in shown.stdout
        assert "slack:C1" in shown.stdout

        updated = _cli(state, "update", "ops-desk", "--name", "Ops Night", "--clear", "model")
        assert updated.returncode == 0, updated.stderr
        assert "Ops Night" in _cli(state, "show", "ops-desk").stdout
        assert "unpinned" not in _cli(state, "show", "ops-desk").stdout

        archived = _cli(state, "archive", "ops-desk")
        assert archived.returncode == 0 and "archived" in archived.stdout
        assert "ops-desk" not in _cli(state, "list").stdout
        assert "ops-desk" in _cli(state, "list", "--all").stdout


def test_cli_errors_are_human_readable_with_stable_exit_codes(tmp_path):
    state = tmp_path / "state"
    bad = _cli(state, "create", "--name", "Bad", "--persona", "ops", "--mode", "chaos")
    assert bad.returncode == 2
    assert "permission_mode 'chaos'" in bad.stderr

    unknown_persona = _cli(state, "create", "--name", "X", "--persona", "ghost")
    assert unknown_persona.returncode == 2
    assert "not installed" in unknown_persona.stderr

    missing = _cli(state, "show", "nobody")
    assert missing.returncode == 3
    assert "unknown employee" in missing.stderr


def test_cli_resolve_reports_pin_failure_with_exit_4(tmp_path):
    state = tmp_path / "state"
    with _stub_ollama_server(state):
        # anthropic has no credentials in the isolated state dir → a strict pin cannot resolve.
        _cli(state, "create", "--name", "Pinned", "--persona", "ops",
             "--model", "anthropic:claude-fable-5")
        resolved = _cli(state, "resolve", "pinned")
        assert resolved.returncode == 4
        assert "pinned model" in resolved.stdout

        # The explicit fallback is opt-in: with a global default configured it resolves there and
        # the output says so (the pin is still shown, so the substitution is never silent).
        (state / "prefs.json").write_text(
            json.dumps({"default_model": "ollama:qwen3.5:4b"}), encoding="utf-8"
        )
        _cli(state, "update", "pinned", "--model-fallback", "global_default")
        fallback = _cli(state, "resolve", "pinned", "--json")
        assert fallback.returncode == 0, fallback.stderr
        payload = json.loads(fallback.stdout)
        assert payload["model"]["source"] == "pinned_fallback_global_default"
        assert payload["model"]["model"] == "ollama:qwen3.5:4b"
        assert payload["model"]["pinned"] == "anthropic:claude-fable-5"


def test_cli_fields_command_renders_the_design_table(tmp_path):
    out = _cli(tmp_path / "state", "fields")
    assert out.returncode == 0
    for field in ("id", "model", "tools", "channels", "memory_namespace", "routines",
                  "work_hours", "budget"):
        assert field in out.stdout


def test_cli_migrate_dry_run_then_real(tmp_path):
    state = tmp_path / "state"
    dry = _cli(state, "migrate", "--dry-run")
    assert dry.returncode == 0 and "would create" in dry.stdout
    assert not (state / "employees.json").exists()
    real = _cli(state, "migrate")
    assert real.returncode == 0 and "created" in real.stdout
    assert (state / "employees.json").exists()
