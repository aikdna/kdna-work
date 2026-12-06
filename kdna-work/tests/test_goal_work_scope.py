"""Goal continuity: existing work survives formal verification and UI scope."""
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from coworker.goals.core import GoalStore
from coworker.goals.tools import goal_tools, _EXECUTE_SCHEMA
from coworker.server import SessionManager, create_app
from coworker.subagents.core import SubagentStore, TASK_PACKAGE_SCHEMA, GRANTABLE_TOOLS
from coworker.subagents.runner import SubagentRunner
from coworker.tools.local_sandbox import sandbox_available
from test_goal_executor import ScriptedProvider, _text_turn

_VERIFY_PYTHON = "python3" if sandbox_available() else sys.executable


def contract():
    return {"desired_end_state": "preserve proof.txt", "verification_evidence": "proof is still correct",
            "verification_command": f'{_VERIFY_PYTHON} -c "from pathlib import Path; assert Path(\'proof.txt\').read_text()==\'done\'"',
            "acceptance_criteria": [{"id": "preserved", "statement": "proof remains correct"}]}


def test_execute_contract_exposes_real_required_inputs():
    schema = _EXECUTE_SCHEMA["function"]["parameters"]["properties"]["packages"]
    assert schema["minItems"] == 1 and schema["items"] is TASK_PACKAGE_SCHEMA
    props = schema["items"]["properties"]
    assert {"acceptance_ref", "tools", "budget", "isolation", "workspace"} <= props.keys()
    assert set(props["tools"]["properties"]["grant"]["items"]["enum"]) == GRANTABLE_TOOLS
    assert "kind" not in props and "satellite_attempt" not in props


def test_unverified_review_recovers_without_rewriting_work(tmp_path):
    proof = tmp_path / "proof.txt"
    proof.write_text("done")
    original = proof.stat().st_mtime_ns
    store = GoalStore(tmp_path)
    provider = ScriptedProvider([_text_turn("Checked the existing proof.\n## Judgment Compliance\n")])
    runner = SubagentRunner(workspace=tmp_path, provider=provider, model="synthetic", store=SubagentStore(tmp_path))
    tools = {t.__name__: t for t in goal_tools(store, runner=runner)}
    created = tools["create_goal"](title="Existing proof", **contract())
    assert created["completion_gate"]["evidence_recorded"] is False
    assert created["completion_gate"]["satisfied"] is False
    gid = created["goal"]["goal_id"]
    assert created["next_actions"][0]["arguments"]["to_phase"] == "PLAN"
    for state in ("PLAN", "EXECUTE", "VERIFY", "REVIEW"):
        assert tools["advance_goal"](gid, state, evidence="shell succeeded")["ok"]
    refused = tools["advance_goal"](gid, "DONE", evidence="I ran it, exit_code=0")
    assert not refused["ok"] and not refused["completion_gate"]["command_verified"]
    assert refused["next_actions"][0]["arguments"]["to_phase"] == "PLAN"
    assert not tools["execute_goal"](gid, [{"description": "check"}])["ok"]
    assert tools["advance_goal"](gid, "PLAN")["ok"]
    bad = tools["execute_goal"](gid, [{"description": "check"}])
    assert not bad["ok"] and bad["next_actions"][0]["acceptance_refs"] == ["preserved"]
    result = tools["execute_goal"](gid, [{"description": "Check already completed proof; do not modify it.",
        "acceptance_ref": "preserved", "tools": {"grant": [], "mode": "plan"},
        "budget": {"max_rounds": 2, "max_tool_calls": 2}}])
    assert result["ok"] and result["verify"]["exit_code"] == 0
    assert result["goal"]["execution"]["runs"][-1]["verify"]["exit_code"] == 0
    assert result["next_actions"][0]["arguments"]["to_phase"] == "REVIEW"
    reviewed = tools["advance_goal"](gid, "REVIEW")
    assert reviewed["next_actions"][0]["arguments"]["to_phase"] == "DONE"
    assert tools["advance_goal"](gid, "DONE", evidence="The server verification passed")["ok"]
    store.mark_result_card(gid)
    assert tools["get_goal"](gid)["next_actions"] == []
    assert tools["get_goal"](gid)["completion_gate"]["satisfied"] is True
    assert proof.read_text() == "done" and proof.stat().st_mtime_ns == original


def test_paused_failed_and_terminal_guidance_never_claims_done(tmp_path):
    store = GoalStore(tmp_path)
    tools = {t.__name__: t for t in goal_tools(store)}
    gid = store.create("bad", contract())["goal"]["goal_id"]
    store.activate(gid)
    store.pause(gid)
    assert tools["get_goal"](gid)["next_actions"][0]["tool"] == "resume_goal"
    store.resume(gid)
    store.advance(gid, "EXECUTE")
    store.advance(gid, "VERIFY", evidence={"kind": "command", "command": "false", "exit_code": 1})
    store.advance(gid, "REVIEW")
    next_ = tools["get_goal"](gid)
    assert next_["completion_gate"]["recorded_command_failed"]
    assert next_["next_actions"][0]["arguments"]["to_phase"] == "PLAN"
    store.cancel(gid)
    assert tools["get_goal"](gid)["next_actions"] == []


@pytest.fixture
def scoped(tmp_path, monkeypatch):
    from coworker.server import goal_routes
    monkeypatch.setattr(goal_routes, "KdnaLibrary", lambda: SimpleNamespace(
        recommend=lambda query: {"recommendations": []}, assets=lambda: [], touch_usage=lambda _: None))
    global_ws = tmp_path / "global"
    global_ws.mkdir()
    manager = SessionManager(workspace=None, data_dir=tmp_path / "state", provider=ScriptedProvider([]))
    engines = {sid: manager.get_engine(sid, agent="cowork") for sid in ("alpha", "beta")}
    for sid, engine in engines.items():
        manager.save(sid, engine)
    manager.default_workspace = str(global_ws)
    return manager, TestClient(create_app(manager)), global_ws, engines


def test_all_goal_reads_and_writes_use_session_store(scoped):
    manager, client, global_ws, engines = scoped
    query = "?session_id=alpha"
    created = client.post('/v1/kdna/goals' + query, json={"title": "alpha proof", "contract": contract()}).json()
    assert created["ok"]
    gid = created["goal"]["goal_id"]
    base = '/v1/kdna/goals/' + gid
    assert GoalStore(engines["alpha"].executor.cwd).get(gid)
    assert not GoalStore(global_ws).get(gid)
    assert client.get('/v1/kdna/goals?session_id=beta').json()["goals"] == []
    assert not client.get(base + '?session_id=beta').json()["ok"]
    assert client.get(base + query).json()["goal"]["goal_id"] == gid
    assert client.get(base + '/audit' + query).json()["goal_id"] == gid
    for suffix, body in [('activate', {}), ('pause', {"confirmed": True}), ('resume', {"confirmed": True}),
                         ('recommend', {"query": "proof"}), ('bind', {"assets": []}),
                         ('block', {"reason": "waiting"}), ('advance', {"to_phase": "PLAN"}),
                         ('cancel', {"confirmed": True})]:
        result = client.post(base + '/' + suffix + query, json=body).json()
        assert result["ok"], (suffix, result)
    assert client.delete(base + query).json()["ok"]
    assert not GoalStore(engines["alpha"].executor.cwd).get(gid)


def test_scoped_execute_uses_same_store_workspace_and_current_session_model(scoped, monkeypatch):
    manager, client, _, engines = scoped
    engine = engines["alpha"]
    store = GoalStore(engine.executor.cwd)
    (store.workspace / "proof.txt").write_text("done")
    gid = store.create("proof", contract())["goal"]["goal_id"]
    store.activate(gid)
    engine.provider = ScriptedProvider([_text_turn("Checked.\n## Judgment Compliance\n")])
    engine.model = "session-model"
    engine.model_settings = {"temperature": 0.25}
    original = SubagentRunner.spawn_many
    seen = []
    def observe(self, packages):
        seen.append((self.workspace, self.model, self.model_settings))
        return original(self, packages)
    monkeypatch.setattr(SubagentRunner, "spawn_many", observe)
    result = client.post(f'/v1/kdna/goals/{gid}/execute?session_id=alpha', json={"confirmed": True, "packages": [{
        "description": "Check proof", "acceptance_ref": "preserved", "tools": {"grant": [], "mode": "plan"},
        "budget": {"max_rounds": 2, "max_tool_calls": 2}}]}).json()
    assert result["ok"] and result["verify"]["exit_code"] == 0, result
    assert seen == [(store.workspace, "session-model", {"temperature": 0.25})]
    subs = client.get('/v1/kdna/subagents?session_id=alpha').json()["subagents"]
    assert len(subs) == 1
    subid = subs[0]["subagent_id"]
    assert client.get('/v1/kdna/subagents?session_id=beta').json()["subagents"] == []
    assert client.get(f'/v1/kdna/subagents/{subid}?session_id=alpha').json()["ok"]
    assert not client.post(f'/v1/kdna/subagents/{subid}/cancel?session_id=beta', json={"confirmed": True}).json()["ok"]
    assert client.get(f'/v1/kdna/subagents/{subid}/diff?session_id=alpha').json().get("error") != "no such subagent: " + subid


def test_unknown_session_cannot_fall_back_to_global_and_legacy_remains(scoped):
    manager, client, global_ws, _ = scoped
    gid = GoalStore(global_ws).create("global", contract())["goal"]["goal_id"]
    assert len(client.get('/v1/kdna/goals').json()["goals"]) == 1
    for path, method in [('/v1/kdna/goals', 'get'), ('/v1/kdna/subagents', 'get'),
                         (f'/v1/kdna/goals/{gid}', 'delete')]:
        response = getattr(client, method)(path + '?session_id=missing')
        assert response.status_code == 404 and 'unavailable' in response.json()["detail"]
    assert GoalStore(global_ws).get(gid)
    assert manager.session_store.load('missing') is None


def test_restart_resolves_persisted_scratch_without_creating_engine(scoped):
    manager, client, _, engines = scoped
    ws = engines['alpha'].executor.cwd
    gid = GoalStore(ws).create("persisted", contract())["goal"]["goal_id"]
    manager._engines.pop('alpha')
    assert client.get(f'/v1/kdna/goals/{gid}?session_id=alpha').json()["ok"]
    assert 'alpha' not in manager._engines


def test_folder_choice_before_first_turn_rebinds_model_and_rest_together(scoped, tmp_path):
    manager, client, _, engines = scoped
    manager.default_workspace = None
    engine = manager.get_engine('fresh', agent='cowork')
    scratch = engine.executor.cwd
    selected = tmp_path / 'chosen'
    selected.mkdir()
    assert manager.add_root('fresh', str(selected))["ok"]
    assert engine.roots[0].path == selected.resolve()
    result = engine.registry.get('create_goal').func(title="chosen proof", **contract())
    gid = result['goal']['goal_id']
    assert GoalStore(selected).get(gid)
    assert not GoalStore(scratch).get(gid)
    assert client.get(f'/v1/kdna/goals/{gid}?session_id=fresh').json()["ok"]
    # Ordinary subagent records follow the same root and retain current model.
    engine.provider = ScriptedProvider([_text_turn('Checked.\n## Judgment Compliance\n')])
    engine.model = 'changed-model'
    result = engine.registry.get('spawn_subagent').func(description='Read-only check', tools={"grant": [], "mode": "plan"})
    assert result.get('subagent_id'), result
    record = SubagentStore(selected).get(result['subagent_id'])
    assert record and record['model'] == 'changed-model'
    assert not SubagentStore(scratch).get(result['subagent_id'])


def test_private_assistant_scope_does_not_unlock_generic_goal_execution(setup):
    from test_assistant_project_tools import main
    from test_assistant_phone_contact import client as assistant_client
    sid, _ = main(setup)
    response = assistant_client(setup).get('/v1/kdna/goals', params={"session_id": sid})
    assert response.status_code == 403
    assert response.json()["detail"] == 'goal-private-session-unavailable'


# Existing synthetic account fixture; no account/key/model access.
from test_assistant_runtime import setup  # noqa: E402,F401
