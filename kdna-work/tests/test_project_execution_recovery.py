"""Durable intent, real process exclusion, killed executor and explicit retry."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from coworker.projects import ProjectError, TaskStatus
from coworker.projects.playbook import BLOCKED
from coworker.server.manager import SessionManager
from stub_model_server import StubModelServer
from test_project_task_execution import _boot_manager, _apply_course_plan, _no_provider_credentials


CHILD = r'''
import asyncio, json, sys
from pathlib import Path
from coworker.server.manager import SessionManager
manager = SessionManager(data_dir=Path(sys.argv[1]), workspace=sys.argv[2])
pid, tid = sys.argv[3:5]
if sys.argv[5] == "hold":
    original = manager.get_engine
    def engine_for(*args, **kwargs):
        engine = original(*args, **kwargs)
        async def action_then_wait(prompt, **host_context):
            stored = manager.project_service().store.get(pid).task(tid)
            assert stored.status == "running" and stored.runs[-1]["status"] == "running"
            Path(sys.argv[6]).write_text("one-effect\n")
            await asyncio.Event().wait()
            yield
        engine.run = action_then_wait
        return engine
    manager.get_engine = engine_for
print(json.dumps(asyncio.run(manager.run_project_task(pid, tid))), flush=True)
'''


def test_two_processes_then_kill_never_replay_without_explicit_retry(tmp_path):
    with StubModelServer(reply="经用户确认重新执行的成果") as stub:
        ws = tmp_path / "workspace"
        ws.mkdir()
        manager = _boot_manager(tmp_path, stub, workspace=ws)
        applied = _apply_course_plan(manager, ws)
        project_id, task_id = applied["project"].id, applied["tasks"][0]
        marker = tmp_path / "effect.txt"
        env = dict(os.environ, COWORKER_STATE_DIR=str(manager.data_dir),
                   PYTHONPATH=str(Path(__file__).parents[1]))
        args = [sys.executable, "-c", CHILD, str(manager.data_dir), str(ws), project_id, task_id]
        first = subprocess.Popen([*args, "hold", str(marker)], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 15
            while not marker.exists() and first.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert marker.exists(), "child failed before durable claim/action"
            task = manager.project_service().store.get(project_id).task(task_id)
            assert task.status == TaskStatus.RUNNING.value
            assert len(task.runs) == 1
            first_sid = task.runs[0]["session_id"]
            # A separate live Python process contends for the exact same project.
            second = subprocess.run([*args, "compete"], env=env, capture_output=True,
                                    text=True, timeout=15, check=True)
            result = json.loads(second.stdout.strip().splitlines()[-1])
            assert not result["ok"] and not result["run_once"]
            assert "已有执行者" in result["error"]
            assert stub.requests == []
        finally:
            first.kill()
            first.communicate(timeout=5)

        reopened = SessionManager(data_dir=manager.data_dir, workspace=str(ws))
        service = reopened.project_service()
        task = service.store.get(project_id).task(task_id)
        assert task.status == TaskStatus.INTERRUPTED.value
        assert task.runs[0]["status"] == "interrupted"
        assert reopened.project_battle_map(project_id)["stuck"]
        assert reopened.playbook_service().needs_you(project_id)["state"] == BLOCKED
        result = asyncio.run(reopened.run_project_task(project_id, task_id))
        assert not result["run_once"] and result["recovery_required"]
        assert marker.read_text() == "one-effect\n" and stub.requests == []

        # Generic inbox/channel wake must not bypass the project run guard.
        item = SimpleNamespace(session_id=first_sid, tool_call_id="call-before-crash")
        asyncio.run(reopened._durable_resume(item))
        asyncio.run(reopened.deliver_to_session(first_sid, "自动继续"))
        assert stub.requests == []

        with pytest.raises(ProjectError, match="用户检查"):
            service.retry_interrupted_task(project_id, task_id, decided_by="agent",
                                           acknowledge_possible_side_effects=True)
        with pytest.raises(ProjectError, match="用户检查"):
            service.retry_interrupted_task(project_id, task_id, decided_by="user",
                                           acknowledge_possible_side_effects=False)
        service.retry_interrupted_task(project_id, task_id, decided_by="user",
                                       acknowledge_possible_side_effects=True)
        result = asyncio.run(reopened.run_project_task(project_id, task_id))
        assert result["ok"] and result["run_once"]
        task = service.store.get(project_id).task(task_id)
        assert [r["status"] for r in task.runs] == ["interrupted", "reported"]
        assert task.runs[0]["session_id"] != task.runs[1]["session_id"]
        assert marker.read_text() == "one-effect\n"


def test_empty_output_is_interrupted_and_rest_retry_requires_explicit_confirmation(tmp_path):
    from fastapi.testclient import TestClient
    from coworker.server.app import create_app

    with StubModelServer(reply="") as stub:
        ws = tmp_path / "workspace"
        ws.mkdir()
        manager = _boot_manager(tmp_path, stub, workspace=ws)
        applied = _apply_course_plan(manager, ws)
        pid, tid = applied["project"].id, applied["tasks"][0]
        assert not asyncio.run(manager.run_project_task(pid, tid))["ok"]
        assert manager.project_service().store.get(pid).task(tid).status == "interrupted"
        calls = len(stub.requests)
        assert not asyncio.run(manager.run_project_task(pid, tid))["run_once"]
        assert len(stub.requests) == calls
        client = TestClient(create_app(manager))
        endpoint = f"/v1/projects/{pid}/tasks/{tid}/retry"
        assert not client.post(endpoint, json={}).json()["ok"]
        observed = manager.project_service().store.get(pid).task(tid)
        result = client.post(endpoint, json={"decided_by": "user",
                                            "acknowledge_possible_side_effects": True,
                                            "expected_attempt": observed.runs[-1]["session_id"],
                                            "expected_assignee": observed.assignee}).json()
        assert result["ok"] and not result["run_once"]
        assert len(stub.requests) == calls


def test_artifact_write_failure_is_not_returned_to_queue(tmp_path, monkeypatch):
    with StubModelServer() as stub:
        ws = tmp_path / "workspace"
        ws.mkdir()
        manager = _boot_manager(tmp_path, stub, workspace=ws)
        applied = _apply_course_plan(manager, ws)
        pid, tid = applied["project"].id, applied["tasks"][0]

        def fail(*args, **kwargs):
            raise OSError("simulated disk full")

        monkeypatch.setattr(manager, "_write_project_task_artifact", fail)
        result = asyncio.run(manager.run_project_task(pid, tid))
        assert not result["ok"] and result["recovery_required"]
        assert manager.project_service().store.get(pid).task(tid).status == "interrupted"
        calls = len(stub.requests)
        assert not asyncio.run(manager.run_project_task(pid, tid))["run_once"]
        assert len(stub.requests) == calls


def test_report_failure_preserves_unreported_file_across_retry(tmp_path, monkeypatch):
    with StubModelServer(reply="first complete bytes") as stub:
        ws = tmp_path / "workspace"
        ws.mkdir()
        manager = _boot_manager(tmp_path, stub, workspace=ws)
        applied = _apply_course_plan(manager, ws)
        pid, tid = applied["project"].id, applied["tasks"][0]
        service = manager.project_service()
        original = service.commit_delivery

        def fail(*args, **kwargs):
            return {"status": "registration_failed", "artifact_ids": [],
                    "audit_status": "not_applicable", "failure_code": "delivery_save_failed"}

        monkeypatch.setattr(service, "commit_delivery", fail)
        failed = asyncio.run(manager.run_project_task(pid, tid))
        first_path = Path(failed["artifact"])
        assert not failed["ok"] and first_path.read_text() == "first complete bytes"
        saved = manager.session_store.load(failed["session_id"])
        delivery = next(m["_project_delivery"] for m in saved.messages if "_project_delivery" in m)
        assert delivery["task_report"]["artifact"]["path"] == str(first_path)
        assert delivery["prepared_files"] and service.store.get(pid).artifacts == []
        monkeypatch.setattr(service, "commit_delivery", original)
        service.retry_interrupted_task(pid, tid, decided_by="user", acknowledge_possible_side_effects=True)
        stub.reply = "second complete bytes"
        result = asyncio.run(manager.run_project_task(pid, tid))
        assert result["ok"] and Path(result["artifact"]) != first_path
        assert first_path.read_text() == "first complete bytes"
        assert Path(result["artifact"]).read_text() == "second complete bytes"
