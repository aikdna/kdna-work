"""Private assistant engines never import or publish process-wide hook rules.

Real Manager/registry, temporary state, no provider call or shell process. The
workspace rule is the retained negative control: the prior manager loaded it
into the ordinary engines' shared registry.
"""
import json
from pathlib import Path

import pytest

from coworker import engine as engine_module, hooks
from coworker.assistant_access import request_lease
from test_assistant_conversations import create, setup  # noqa: F401 - shared fixture


@pytest.fixture
def shared_hooks(monkeypatch):
    shared = hooks.HookRegistry()
    monkeypatch.setattr(hooks, "registry", shared)
    monkeypatch.setattr(engine_module, "_hook_registry", shared)
    return shared


def deny_rule(name):
    return {"hook_point": "pre_tool_call", "name": name,
            "when": {"tool": "write_file"}, "action": "block", "reason": name}


def assistant_engine(manager, session_id, context):
    token = request_lease.set(manager.assistant_access.authenticate(context))
    try:
        return manager.get_engine(session_id)
    finally:
        request_lease.reset(token)


def write_check(engine):
    return engine.hook_registry.run(
        "pre_tool_call", {"tool": "write_file", "arguments": {"path": "own.txt"}})


def test_assistant_workspace_rule_cannot_enter_ordinary_engine(setup, shared_hooks):
    manager, client, _, provider = setup
    sid, context = create(client)
    workspace = Path(manager.session_store.load(sid).workspace)
    directory = workspace / ".coworker"
    directory.mkdir(exist_ok=True)
    rule_file = directory / "hooks.json"
    rule_file.write_text(json.dumps([deny_rule("assistant-private-deny")]))
    original = rule_file.read_bytes()

    assistant = assistant_engine(manager, sid, context)
    ordinary = manager.get_engine("ordinary-after-assistant", agent="cowork")

    assert write_check(ordinary).action == "allow"
    assert write_check(assistant).action == "allow"
    assert assistant.hook_registry is not shared_hooks
    assert ordinary.hook_registry is shared_hooks
    assert assistant.hook_registry.list() == shared_hooks.list() == []
    assert rule_file.read_bytes() == original
    assert not (directory / hooks.DEFAULT_AUDIT_FILE).exists()
    # Ordinary sessions retain their current rule registration/consumption.
    shared_hooks.register(deny_rule("ordinary-positive-control"))
    assert write_check(ordinary).action == "block"
    assert write_check(assistant).action == "allow"
    assert not provider.calls


def test_assistant_never_consumes_or_rebinds_ordinary_hooks(setup, shared_hooks):
    manager, client, _, provider = setup
    ordinary = manager.get_engine("ordinary-before-assistant", agent="cowork")
    shared_hooks.register(deny_rule("ordinary-private-deny"))
    ordinary_workspace = shared_hooks.audit_workspace()
    audit = Path(ordinary_workspace) / ".coworker" / hooks.DEFAULT_AUDIT_FILE
    before = audit.read_bytes()
    sid, context = create(client)

    assistant = assistant_engine(manager, sid, context)

    assert write_check(assistant).action == "allow"
    assert assistant.hook_registry is not shared_hooks
    assert assistant.hook_registry.list() == []
    assert shared_hooks.audit_workspace() == ordinary_workspace
    assert audit.read_bytes() == before
    assert [rule["name"] for rule in shared_hooks.list()] == ["ordinary-private-deny"]
    assert write_check(ordinary).action == "block"
    assert not {"register_hook", "spawn_subagent", "create_goal", "schedule_task"} & set(assistant.registry.names())
    assert not provider.calls
