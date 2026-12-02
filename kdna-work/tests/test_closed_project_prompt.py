"""Closed ordinary attempts cannot consume answers or resume; durable conversations keep prompts."""
import asyncio

import pytest

from coworker.inbox import InboxStore
from coworker.projects import ProjectError
from coworker.server import SessionManager
from test_project_task_role_boundary import MemoryProvider, setup_project, close_engines


def task_attempt(manager, pid, task_id, *, status="interrupted"):
    service = manager.project_service()
    project = service.store.get(pid)
    task = project.task(task_id)
    sid = f"{pid}#{task.assignee}#{task.id}#0123456789ab"
    task.status = status
    task.runs.append(dict(session_id=sid, status=status, employee_id="", project_member=task.assignee))
    service.store.save(project)
    return sid


@pytest.mark.parametrize("kind", ["approval", "question", "directory", "plan"])
def test_reopen_retires_closed_ordinary_prompt_only_and_preserves_history(tmp_path, monkeypatch, kind):
    provider = MemoryProvider([])
    manager, pid, aid, bid, workspace = setup_project(tmp_path, monkeypatch, provider)
    sid = task_attempt(manager, pid, aid, status="running")
    stale = manager.inbox.add(sid, kind, "closed task", tool_call_id="old-call")
    notification = manager.inbox.add_notification(sid, "history still visible")
    answered = manager.inbox.add(sid, kind, "previous answer", tool_call_id="answered-call")
    manager.inbox.resolve(answered.id, "deny", actor="Owner", via="in-app")
    ordinary = manager.inbox.add("ordinary-chat", kind, "durable ordinary chat")
    member_sid = manager._member_conversation_sid(pid, manager.project_service().store.get(pid).task(bid).assignee)
    member = manager.inbox.add(member_sid, kind, "durable member conversation")
    before = manager.project_service().store.get(pid)
    restored = SessionManager(data_dir=manager.data_dir, workspace=str(workspace), provider=provider)
    try:
        after = restored.project_service().store.get(pid)
        assert after.task(aid).status == "interrupted" and len(after.task(aid).runs) == 1
        assert after.task(aid).report == before.task(aid).report
        assert after.task(bid).to_dict() == before.task(bid).to_dict()
        closed = InboxStore(restored.inbox.path).get(stale.id)
        assert closed.state == "resolved" and "explicit retry required" in closed.resolution
        assert closed.resolved_by == "system" and closed.resolved_via == "project-recovery"
        assert restored.inbox.get(answered.id).resolution == "deny"
        assert all(restored.inbox.get(i.id).state == "pending" for i in (notification, ordinary, member))
        assert restored._retire_closed_ordinary_task_prompts() == 0
        assert provider.requests == []
    finally:
        close_engines(manager); close_engines(restored)


@pytest.mark.parametrize("background", [False, True])
def test_closed_response_refused_before_human_resolution_event_or_resume(tmp_path, monkeypatch, background):
    manager, pid, aid, _, _ = setup_project(tmp_path, monkeypatch, MemoryProvider([]))
    sid = task_attempt(manager, pid, aid)
    item = manager.inbox.add(sid, "approval", "closed", tool_call_id="old-call")
    before = manager.inbox.path.read_bytes()
    emitted = []
    async def broadcast(session_id, message): emitted.append((session_id, message))
    monkeypatch.setattr(manager, "broadcast_session", broadcast)
    monkeypatch.setattr(manager, "spawn_durable_resume", lambda *a, **k: pytest.fail("closed task resumed"))
    async def resume(*a, **k): pytest.fail("closed task resumed")
    monkeypatch.setattr(manager, "_durable_resume", resume)
    with pytest.raises(ProjectError, match="project_task_attempt_closed"):
        asyncio.run(manager.resolve_inbox(item.id, "allow", background=background, actor="Owner", via="in-app"))
    assert manager.inbox.path.read_bytes() == before
    assert manager.inbox.get(item.id).state == "pending" and emitted == []
    assert not manager.is_running(sid)
    close_engines(manager)


def test_live_attempt_prompt_accepts_answer_and_unknown_coordinates_stay_pending(tmp_path, monkeypatch):
    manager, pid, aid, _, _ = setup_project(tmp_path, monkeypatch, MemoryProvider([]))
    sid = task_attempt(manager, pid, aid, status="running")
    item = manager.inbox.add(sid, "approval", "live", tool_call_id="live-call")
    unknown = manager.inbox.add(f"{pid}#member#missing-task#abcdef123456", "approval", "unknown history")
    assert manager.try_mark_running(sid)
    try:
        assert manager._retire_closed_ordinary_task_prompts() == 0
        assert asyncio.run(manager.resolve_inbox(item.id, "deny", actor="Owner", via="in-app"))
        assert manager.inbox.get(item.id).resolved_by == "Owner"
        assert manager.inbox.get(unknown.id).state == "pending"
    finally:
        manager.mark_idle(sid); close_engines(manager)


def test_superseded_attempt_prompt_retired_while_current_running_attempt_kept(tmp_path, monkeypatch):
    manager, pid, aid, _, _ = setup_project(tmp_path, monkeypatch, MemoryProvider([]))
    old_sid = task_attempt(manager, pid, aid, status="running")
    service = manager.project_service(); project = service.store.get(pid); task = project.task(aid)
    new_sid = old_sid[:-12] + "abcdef123456"
    task.runs.append(dict(session_id=new_sid, status="running", employee_id="", project_member=task.assignee))
    service.store.save(project)
    old = manager.inbox.add(old_sid, "question", "old")
    current = manager.inbox.add(new_sid, "question", "current")
    assert manager._retire_closed_ordinary_task_prompts() == 1
    assert manager.inbox.get(old.id).state == "resolved"
    assert manager.inbox.get(current.id).state == "pending"
    close_engines(manager)


def test_assistant_protected_project_prompt_never_retired_by_ordinary_guard(tmp_path, monkeypatch):
    manager, pid, aid, _, _ = setup_project(tmp_path, monkeypatch, MemoryProvider([]))
    sid = task_attempt(manager, pid, aid)
    item = manager.inbox.add(sid, "approval", "protected")
    service = manager.project_service()
    monkeypatch.setattr(service.store, "protected", lambda project_id: project_id == pid)
    assert manager._retire_closed_ordinary_task_prompts(service=service) == 0
    assert manager.inbox.get(item.id).state == "pending"
    close_engines(manager)
