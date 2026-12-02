"""Retired Work production cannot mutate history or execute external engines.

All records are synthetic, written in pytest's isolated workspace. No provider,
engine, browser, renderer, or network is used.
"""
import asyncio
import importlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from coworker.goals.core import GoalStore
from coworker.goals.executor import execute_goal
from coworker.goals.tools import goal_tools
from coworker.satellites.retirement import RETIRED_CODE, SatelliteRetiredError
from coworker.subagents.core import SubagentStore, normalize_package
from coworker.subagents.runner import SubagentRunner, _granted_mcp, build_task_engine


def refused(result):
    assert result["ok"] is False
    assert result["code"] == RETIRED_CODE


def persist(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def forbidden(*args, **kwargs):
    pytest.fail("retired operation reached an execution or mutation boundary")


@pytest.fixture
def history(tmp_path):
    store = GoalStore(tmp_path)
    goal = {
        "goal_id": "goal-retired", "title": "historical production", "state": "REVIEW",
        "paused": False, "contract": {"satellite_production": True},
        "audit": [], "timeline": [], "parking_lot": [],
    }
    persist(store._path(goal["goal_id"]), goal)
    substore = SubagentStore(tmp_path)
    record = {
        "subagent_id": "sub-retired", "kind": "satellite-production",
        "state": "COMPLETED", "verdict": "REJECTED", "goal_id": goal["goal_id"],
        "package": {"description": "legacy", "satellite_attempt": 1},
        "timeline": [], "workspace_info": {"isolation": "git", "path": str(tmp_path / "old-worktree"), "branch": "legacy"},
    }
    persist(substore._path(record["subagent_id"]), record)
    (tmp_path / "old-worktree").mkdir()
    (tmp_path / "old-worktree" / "keep.txt").write_text("old user result")
    runner = SubagentRunner(workspace=tmp_path, provider=None, model="unused", store=substore)
    return store, substore, runner, goal, record


def test_new_satellite_goal_and_subtask_refuse_before_storage(tmp_path, monkeypatch):
    store = GoalStore(tmp_path)
    substore = SubagentStore(tmp_path)
    monkeypatch.setattr(store, "_write", forbidden)
    monkeypatch.setattr(substore, "_write", forbidden)
    refused(store.create("old", {"satellite_production": True}))
    with pytest.raises(SatelliteRetiredError):
        substore.spawn({"description": "old"}, kind="satellite-production", satellite_attempt=1)
    assert not snapshot(tmp_path)


@pytest.mark.parametrize("operation,args", [
    ("activate", ()), ("advance", ("DONE",)), ("pause", ()), ("resume", ()),
    ("report_blocked", ("reason",)), ("cancel", ()),
    ("set_steering_recommendations", ([],)), ("record_recommend_error", ("error",)),
    ("bind_steering_assets", ([],)), ("record_execution", ({},)),
    ("record_execution_verification", ({},)), ("mark_result_card", ()),
    ("mark_result_card_nudged", ()), ("park_item", ("item", "reason")),
    ("unpark_item", ("item", "destination")), ("archive_parking_item", ("item", "reason")),
    ("set_parking_destination", ("item", "destination")), ("remove_parking_item", ("item",)),
])
def test_old_goal_rejections_are_byte_stable(history, monkeypatch, operation, args):
    store, _, _, goal, _ = history
    before = snapshot(store.workspace)
    monkeypatch.setattr(store, "_write", forbidden)
    monkeypatch.setattr(store, "_append_audit", forbidden)
    refused(getattr(store, operation)(goal["goal_id"], *args))
    assert snapshot(store.workspace) == before


def test_executor_and_tool_resume_done_do_not_dispatch(history, monkeypatch):
    store, _, runner, goal, _ = history
    before = snapshot(store.workspace)
    monkeypatch.setattr(runner, "spawn_many", forbidden)
    monkeypatch.setattr(store, "_append_audit", forbidden)
    monkeypatch.setattr(store, "_write", forbidden)
    refused(execute_goal(store=store, runner=runner, goal_id=goal["goal_id"], packages=[]))
    tools = {f.__name__: f for f in goal_tools(store, runner=runner)}
    refused(tools["resume_goal"](goal["goal_id"]))
    refused(tools["advance_goal"](goal["goal_id"], "DONE"))
    refused(tools["cancel_goal"](goal["goal_id"]))
    refused(tools["emit_result_card"](goal["goal_id"], "not a new result"))
    assert snapshot(store.workspace) == before


def test_sidecar_only_goal_cannot_downgrade_to_generic(history):
    store, substore, runner, goal, record = history
    goal["contract"] = {}
    persist(store._path(goal["goal_id"]), goal)
    persist(store.workspace / ".coworker/satellite-stages" / (goal["goal_id"] + ".json"), {"legacy": True})
    record["kind"] = "task"
    record["package"] = {"description": "legacy"}
    persist(substore._path(record["subagent_id"]), record)
    before = snapshot(store.workspace)
    refused(store.resume(goal["goal_id"]))
    refused(runner.review(record["subagent_id"], "ACCEPTED"))
    assert snapshot(store.workspace) == before


@pytest.mark.parametrize("state", ["FAILED", "COMPLETED"])
def test_old_subagent_all_mutating_and_run_entries_are_retired(history, monkeypatch, state):
    store, substore, runner, goal, record = history
    record["state"] = state
    persist(substore._path(record["subagent_id"]), record)
    before = snapshot(store.workspace)
    monkeypatch.setattr(substore, "_write", forbidden)
    monkeypatch.setattr("coworker.subagents.runner.subprocess.run", forbidden)
    for call in [
        lambda: runner.spawn({}, kind="satellite-production"),
        lambda: runner.spawn_satellite({}),
        lambda: runner.spawn_many([{}], kind="satellite-production"),
        lambda: runner.spawn({"description": "bypass", "goal_id": goal["goal_id"]}),
        lambda: runner._satellite_failed_record({}, "old"),
        lambda: runner.review(record["subagent_id"], "ACCEPTED"),
        lambda: substore.set_verdict(record["subagent_id"], "ACCEPTED"),
        lambda: substore.transition(record["subagent_id"], "COMPLETED"),
        lambda: substore.note(record["subagent_id"], "changed"),
        lambda: runner.cleanup(record["subagent_id"], branch_disposition="delete", force=True),
        lambda: runner.cancel(record["subagent_id"]),
        lambda: runner._run(record, {}),
        lambda: runner._resolve_workspace(record["package"], record["subagent_id"]),
        lambda: asyncio.run(runner._run_one_safe(record, {})),
        lambda: asyncio.run(runner._run_async(record, {})),
    ]:
        refused(call())
    with pytest.raises(SatelliteRetiredError):
        build_task_engine({"satellite_attempt": 1}, workspace=store.workspace, provider=None, model="unused")
    assert snapshot(store.workspace) == before


def test_private_writers_cannot_strip_legacy_identity(history):
    store, substore, _, goal, record = history
    before = snapshot(store.workspace)
    downgraded_goal = {**goal, "contract": {}}
    downgraded_sub = {**record, "kind": "task", "package": {}, "goal_id": None}
    with pytest.raises(SatelliteRetiredError):
        store._write(downgraded_goal)
    with pytest.raises(SatelliteRetiredError):
        substore._write(downgraded_sub)
    with pytest.raises(SatelliteRetiredError):
        store._append_audit(goal, "DONE", "new authority")
    with pytest.raises(SatelliteRetiredError):
        store._append_audit(downgraded_goal, "DONE", "new authority")
    assert not store.delete(goal["goal_id"])
    assert snapshot(store.workspace) == before


def test_rest_retirement_precedes_runner_library_notify(history, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from coworker.server.goal_routes import register_goal_routes

    store, _, _, goal, _ = history
    manager = SimpleNamespace(current_workspace=str(store.workspace), notify_data_changed=forbidden)
    app = FastAPI()
    register_goal_routes(app, manager)
    before = snapshot(store.workspace)
    with TestClient(app) as client:
        refused(client.post("/v1/kdna/goals", json={"title": "old", "contract": {"satellite_production": True}}).json())
        for action in ("activate", "advance", "execute", "recommend", "bind", "pause", "resume", "cancel", "block"):
            response = client.post(f"/v1/kdna/goals/{goal['goal_id']}/{action}", json={"confirmed": True, "to_phase": "DONE"})
            assert response.status_code == 200, response.text
            refused(response.json())
        refused(client.delete(f"/v1/kdna/goals/{goal['goal_id']}").json())
        assert client.get(f"/v1/kdna/goals/{goal['goal_id']}").json()["goal"] == goal
    assert snapshot(store.workspace) == before


RETIRED_REMOVED_MODULES = (
    "coworker.satellites.production",
    "coworker.satellites.stage",
    "coworker.satellites.orchestration",
    "coworker.satellites.rework",
    "coworker.satellites.jpg_feedback",
    "coworker.satellites.bundle",
    "coworker.satellites.live_verifier",
    "coworker.satellites.cjk_canary",
    "coworker.satellites.image_project",
    "coworker.satellites.local_project",
    "coworker.satellites.presentation_project",
    "coworker.satellites.visible_text",
    "coworker.satellites.pinned",
)


@pytest.mark.parametrize("module_name", RETIRED_REMOVED_MODULES)
def test_retired_direct_production_and_local_project_modules_removed(module_name):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module_name)


def test_satellites_package_does_not_export_removed_production_symbols():
    import coworker.satellites as satellites

    for removed_attr in (
        "StageTracker",
        "stage_dir",
        "stage_path",
        "SATELLITE_PROD_CONFIG",
        "create_satellite_production_goal",
        "complete_satellite_production",
        "production_package",
        "record_satellite_receipt",
        "satellite_production_tools",
    ):
        assert removed_attr not in satellites.__all__
        with pytest.raises(AttributeError):
            getattr(satellites, removed_attr)


def test_run_cannot_strip_stored_legacy_kind(history):
    _, _, runner, _, record = history
    supplied = {"subagent_id": record["subagent_id"], "kind": "task"}
    refused(runner._run(supplied, {"package": {"description": "forged ordinary"}}))


def test_import_does_not_register_or_load_live_guard():
    import coworker.satellites as satellites
    from coworker.goals.core import _PERSISTENT_DONE_GUARDS
    before = list(_PERSISTENT_DONE_GUARDS)
    importlib.reload(satellites)
    assert _PERSISTENT_DONE_GUARDS == before
    assert not any(getattr(f, "__module__", "").startswith("coworker.satellites") for f in before)
    result = subprocess.run([sys.executable, "-c", (
        "import sys; import coworker.satellites; "
        "assert 'coworker.satellites.live_verifier' not in sys.modules; "
        "from coworker.goals.core import _PERSISTENT_DONE_GUARDS; "
        "assert not _PERSISTENT_DONE_GUARDS; print('no live verifier or DONE guard')"
    )], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_engine_registers_generic_tools_without_six_projects_or_five_production(tmp_path):
    from coworker.agent import build_engine
    from coworker.agents.base import Agent

    engine = build_engine(
        agent=Agent(name="retirement-test", title="test", system_prompt="test", needs_workspace=True),
        workspace=tmp_path, session_id="isolated-test", provider=SimpleNamespace(),
    )
    names = set(engine.registry.names())
    assert {"create_goal", "execute_goal", "spawn_subagent", "review_subagent", "cleanup_subagent_workspace"} <= names
    assert not names & {
        "image_project_capability", "render_image_project", "image_project_status",
        "presentation_project_capability", "render_presentation_project", "presentation_project_status",
        "create_satellite_production_goal", "list_satellite_workflows", "advance_satellite_stage",
        "record_satellite_approval", "record_satellite_rejection",
    }
    assert engine._interrupt_hooks == [engine.executor.interrupt_now]


def test_ordinary_goal_executor_and_done_still_work(tmp_path):
    store = GoalStore(tmp_path)
    goal = store.create("ordinary", {"desired_end_state": "reviewed", "verification_evidence": "manual review"})["goal"]
    gid = goal["goal_id"]
    assert store.activate(gid)["ok"]
    assert store.pause(gid)["ok"]
    assert store.resume(gid)["ok"]
    calls = []
    def spawn_many(packages):
        calls.append(packages)
        return {"ok": True, "records": [{"subagent_id": "sub-normal", "state": "COMPLETED", "verdict": "ACCEPTED", "tool_calls": 1}]}
    result = execute_goal(store=store, runner=SimpleNamespace(spawn_many=spawn_many), goal_id=gid, packages=[{"description": "ordinary"}])
    assert result["ok"], result
    assert len(calls) == 1
    assert store.advance(gid, "REVIEW")["ok"]
    assert store.advance(gid, "DONE", evidence="manual review")["ok"]


def test_ordinary_subagent_review_and_cleanup_still_work(tmp_path, monkeypatch):
    store = SubagentStore(tmp_path)
    record = store.spawn(normalize_package({"description": "ordinary"}))
    sid = record["subagent_id"]
    workspace = tmp_path / "ordinary-worktree"
    workspace.mkdir()
    assert store.transition(sid, "COMPLETED", workspace_info={"isolation": "git", "path": str(workspace), "branch": ""})["ok"]
    runner = SubagentRunner(workspace=tmp_path, provider=None, model="unused", store=store)
    assert runner.review(sid, "ACCEPTED")["ok"]
    calls = []
    def git(args, **kwargs):
        calls.append(args)
        if "remove" in args:
            workspace.rmdir()
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr("coworker.subagents.runner.subprocess.run", git)
    result = runner.cleanup(sid)
    assert result["ok"] and result["cleanup"]["worktree_removed"]
    assert not workspace.exists()
    assert len(calls) == 2
    assert store.get(sid)["verdict"] == "ACCEPTED"


def mcp(name, source=None):
    def fn():
        forbidden()
    fn.__name__ = name
    fn.__aisuite_tool_metadata__ = SimpleNamespace(name=name, metadata={"mcp_source": source} if source is not None else {})
    return fn


def test_mcp_grants_use_exact_trusted_source_not_display_name():
    fn = mcp("mcp__display__truncated_hash", {"server": "raw.server__exact", "tool": "a.b__c"})
    assert _granted_mcp(fn, {"mcp__display__truncated_hash"})
    assert _granted_mcp(fn, {"mcp__raw.server__exact"})
    assert not _granted_mcp(fn, {"mcp__display"})
    assert not _granted_mcp(fn, {"mcp__raw_server__exact"})
    assert not _granted_mcp(fn, {"mcp__raw.server"})
    fn.__aisuite_tool_metadata__.name = "mcp__forged__name"
    assert not _granted_mcp(fn, {"mcp__forged__name"})
    assert _granted_mcp(fn, {"mcp__display__truncated_hash"})
    delimiter_peer = mcp("mcp__display__truncated_hash", {"server": "raw.server", "tool": "exact__a.b__c"})
    assert not _granted_mcp(delimiter_peer, {"mcp__raw.server__exact"})
    assert _granted_mcp(delimiter_peer, {"mcp__raw.server"})
    for source in (None, {}, {"server": "raw.server__exact"}, {"server": "", "tool": "x"}, {"server": "s", "tool": 4}):
        assert not _granted_mcp(mcp("mcp__display__truncated_hash", source), {"mcp__display__truncated_hash", "mcp__s"})
