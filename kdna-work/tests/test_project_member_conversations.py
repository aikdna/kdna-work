"""A member's direct conversation is durable, distinct from every task attempt."""

import asyncio
from dataclasses import replace
from functools import partial
from threading import Event
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from coworker.permissions import Mode
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app
from coworker.server.manager import MemberConversationError
from coworker.server.message_receipts import message_receipts
from coworker.sessions import SessionRecord


class FixtureProvider(ProviderClient):
    def __init__(self):
        self.inputs = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.inputs.append(messages)
        return AssistantTurn(text="已收到这条消息。", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture()
def direct_member(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    workspace = tmp_path / "project"
    workspace.mkdir()
    provider = FixtureProvider()
    manager = SessionManager(workspace=tmp_path, data_dir=state, provider=provider)
    manager._maybe_autotitle = lambda *_: None
    service = manager.project_service()
    project = service.start_project("合成项目", goal="编写一份说明", workspace=str(workspace))
    service.plan_roles(project.id, [{"id": "writer", "title": "撰写", "kind": "specialist"}])
    member = service.add_member(project.id, name="小林", role_id="writer", force_new=True)["agent"]
    client = TestClient(create_app(manager))
    yield client, manager, provider, project.id, member.id
    for engine in manager._engines.values():
        if getattr(engine, "executor", None):
            engine.executor.close()


def endpoint(project_id, member_id):
    return f"/v1/projects/{project_id}/members/{member_id}/conversation"


def test_create_member_conversation_is_durable_without_model_task_or_attempt(direct_member):
    client, manager, provider, pid, member_id = direct_member
    original = manager.project_service().store.get(pid).to_dict()
    response = client.post(endpoint(pid, member_id))
    assert response.status_code == 200
    created = response.json()
    assert created["ok"] and created["created"]
    assert created["session_id"] == f"{pid}#{member_id}#conversation"
    assert (created["project_id"], created["member_id"], created["agent"]) == (pid, member_id, "cowork")
    record = manager.session_store.load(created["session_id"])
    assert (record.project_id, record.project_member_id) == (pid, member_id)
    assert record.messages == [] and record.grants == {}
    assert provider.inputs == [] and manager._engines == {}
    assert manager.project_service().store.get(pid).to_dict() == original
    again = client.post(endpoint(pid, member_id)).json()
    assert again == {**created, "created": False}
    rows = manager.project_detail(pid)["members"]
    row = next(item for item in rows if item["id"] == member_id)
    assert row["conversation_session_id"] == created["session_id"]
    assert row["conversation_writable"] is True
    assert row["session_id"] == ""


def test_coordinator_gets_own_conversation_without_borrowing_worker_history(direct_member):
    client, manager, provider, pid, member_id = direct_member
    project = manager.project_service().store.get(pid)
    worker = client.post(endpoint(pid, member_id)).json()
    coordinator = client.post(endpoint(pid, project.coordinator_agent_id)).json()
    assert coordinator["ok"] and coordinator["session_id"] != worker["session_id"]
    assert coordinator["member_id"] == project.coordinator_agent_id
    assert provider.inputs == [] and manager.project_service().store.get(pid).tasks == []


def test_task_attempt_projection_is_not_replaced_by_direct_conversation(direct_member):
    client, manager, _provider, pid, member_id = direct_member
    service = manager.project_service()
    task = service.dispatch(pid, frm="user", to=member_id, title="原任务")["task"]
    project = service.store.get(pid)
    attempt = f"{pid}#{member_id}#{task.id}#aaaaaaaaaaaa"
    project.task(task.id).runs.append({"session_id": attempt, "status": "reported"})
    service.store.save(project)
    created = client.post(endpoint(pid, member_id)).json()
    assert created["session_id"] != attempt
    row = next(item for item in manager.project_detail(pid)["members"] if item["id"] == member_id)
    assert row["session_id"] == attempt
    assert row["conversation_session_id"] == created["session_id"]
    assert service.store.get(pid).task(task.id).runs == project.task(task.id).runs


def test_project_member_binding_cannot_be_dropped_or_reassigned(direct_member):
    client, manager, _provider, pid, member_id = direct_member
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    record = manager.session_store.load(sid)
    for candidate in (replace(record, project_member_id="j-other"), replace(record, project_id="")):
        with pytest.raises(ValueError, match="project_member_binding_immutable"):
            manager.session_store.save(candidate)
    kept = manager.session_store.load(sid)
    assert (kept.project_id, kept.project_member_id) == (pid, member_id)


def test_resident_mode_cannot_upgrade_new_project_contact_or_rebuilt_record(direct_member):
    client, manager, provider, pid, member_id = direct_member
    employee = manager.employees.create({"id": "broad-resident", "name": "合成常驻",
                                         "persona": "cowork", "permission_mode": "auto"})
    project = manager.project_service().store.get(pid)
    project.agent(member_id).resident_ref = employee.id
    manager.project_service().store.save(project)
    assert manager.mode is Mode.INTERACTIVE
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    record = manager.session_store.load(sid)
    assert record.mode == "interactive" and record.grants == {}
    engine = manager.get_engine(sid)
    assert engine.permissions.mode is Mode.INTERACTIVE
    engine.permissions.mode = Mode.PLAN  # An explicit choice in this contact persists.
    manager.save(sid, engine)
    manager._engines.pop(sid)
    if getattr(engine, "executor", None):
        engine.executor.close()
    assert not manager.project_member_conversation(pid, member_id)["created"]
    assert manager.get_engine(sid).permissions.mode is Mode.PLAN
    assert provider.inputs == []


def test_unregistered_or_colliding_conversation_is_not_adopted(direct_member):
    client, manager, _provider, pid, member_id = direct_member
    sid = f"{pid}#{member_id}#conversation"
    with pytest.raises(MemberConversationError) as refused:
        manager.get_engine(sid, agent="cowork")
    assert refused.value.code == "project_member_conversation_conflict"
    manager.session_store.save(SessionRecord(
        session_id=sid, workspace="", model=manager.model, mode="interactive",
        agent="cowork", messages=[{"role": "user", "content": "unrelated"}],
    ))
    response = client.post(endpoint(pid, member_id))
    assert response.status_code == 409
    assert response.json()["code"] == "project_member_conversation_conflict"
    assert manager.session_store.load(sid).messages == [{"role": "user", "content": "unrelated"}]


@pytest.mark.parametrize("inactive", ["project", "archived_project", "member", "assignment", "paused_assignment"])
def test_inactive_member_cannot_create_or_reopen_conversation(direct_member, inactive):
    client, manager, _provider, pid, member_id = direct_member
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    record = manager.session_store.load(sid)
    record.messages = [{"role": "user", "content": "应保留的历史"}]
    manager.session_store.save(record)
    service = manager.project_service()
    project = service.store.get(pid)
    if inactive == "project":
        project.status = "paused"
    elif inactive == "archived_project":
        project.status = "archived"
    elif inactive == "member":
        project.agent(member_id).archived = True
    else:
        for assignment in project.assignments:
            if assignment.agent_id == member_id:
                assignment.status = "paused" if inactive == "paused_assignment" else "ended"
    service.store.save(project)
    response = client.post(endpoint(pid, member_id))
    assert response.status_code == 409
    assert response.json()["code"] == ("project_not_active" if inactive in {"project", "archived_project"} else "project_member_inactive")
    with pytest.raises(MemberConversationError) as refused:
        manager.get_engine(sid)
    assert refused.value.code in {"project_not_active", "project_member_inactive"}
    overview = manager.projects_overview(include_archived=True)
    summary = next(item for item in overview["projects"] if item["id"] == pid)
    row = next(item for item in summary["members"] + summary["archived_members"] if item["id"] == member_id)
    assert row["conversation_session_id"] == sid and row["conversation_writable"] is False
    if inactive in {"member", "assignment"}:
        assert row["status"] == "ended"
    history = client.get(f"/v1/sessions/{quote(sid, safe='')}/messages")
    assert history.status_code == 200 and "应保留的历史" in str(history.json())
    with client.websocket_connect(f"/ws/session/{quote(sid, safe='')}") as ws:
        rejection = ws.receive_json()
        assert rejection["type"] == "input_rejected"
        assert rejection["data"]["code"] == response.json()["code"]


def test_direct_message_preserves_attachments_and_dedupes_after_restart(direct_member):
    client, manager, provider, pid, member_id = direct_member
    data = client.post(endpoint(pid, member_id)).json()
    sid = data["session_id"]
    payload = {"type": "user_message", "text": "你好，先确认材料，不要开始项目任务。",
               "client_message_id": "member-first-message", "attachments": [
                   {"kind": "text", "name": "材料.txt", "text": "合成人数：16。"},
               ]}
    with client.websocket_connect(f"/ws/session/{quote(sid, safe='')}?agent=code") as ws:
        ready = ws.receive_json()["data"]
        assert ready["session_id"] == sid and ready["agent"] == "cowork"
        assert ready["snapshot"]["running"] is False
        assert not any(message.get("role") == "user" for message in ready["snapshot"]["messages"])
        ws.send_json(payload)
        first = ws.receive_json()
        assert first["type"] == "user_message_accepted"
        assert "member-first-message" in message_receipts(manager.session_store.load(sid).messages)
        while ws.receive_json()["type"] != "turn_done":
            pass
    assert len(provider.inputs) == 1
    persisted = manager.session_store.load(sid)
    users = [message for message in persisted.messages if message.get("role") == "user"]
    assert len(users) == 1 and "16" in str(users[0]) and "材料.txt" in str(users[0])
    assert payload["text"] in str(users[0])
    assert "完成以下项目任务" not in str(provider.inputs[0])
    assert manager.project_service().store.get(pid).tasks == []
    restarted_provider = FixtureProvider()
    restarted = SessionManager(data_dir=manager.data_dir, provider=restarted_provider)
    restarted._maybe_autotitle = lambda *_: None
    try:
        repeated = restarted.project_member_conversation(pid, member_id)
        assert repeated["session_id"] == sid and not repeated["created"]
        with TestClient(create_app(restarted)).websocket_connect(f"/ws/session/{quote(sid, safe='')}") as ws:
            assert "member-first-message" in ws.receive_json()["data"]["accepted_client_message_ids"]
            ws.send_json(payload)
            assert ws.receive_json()["type"] == "user_message_accepted"
            ws.send_json({**payload, "attachments": [{"kind": "text", "name": "材料.txt", "text": "different"}]})
            assert ws.receive_json()["data"]["code"] == "client_message_id_conflict"
        assert restarted_provider.inputs == []
    finally:
        for engine in restarted._engines.values():
            if getattr(engine, "executor", None):
                engine.executor.close()


def test_member_claim_is_mutual_and_loser_cannot_release_winner(direct_member):
    client, manager, _provider, pid, member_id = direct_member
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    member_key = f"{pid}#{member_id}"
    assert manager.try_mark_running(sid)
    assert not manager.try_mark_running(member_key)
    manager.mark_idle(sid)
    assert manager.try_mark_running(member_key)
    assert not manager.try_mark_running(sid)
    manager.mark_idle(sid)  # A refused chat owns nothing; task stays busy.
    assert manager.is_running(member_key)
    manager.mark_idle(member_key)
    assert manager.try_mark_running(sid)
    manager.mark_idle(sid)
    assert not manager.is_running(member_key)


def test_old_attempt_ws_is_read_only_and_cannot_release_current_member_claim(direct_member):
    client, manager, provider, pid, member_id = direct_member
    service = manager.project_service()
    task = service.dispatch(pid, frm="user", to=member_id, title="已结束的任务")["task"]
    run = client.post(f"/v1/projects/{pid}/tasks/{task.id}/run").json()
    assert run["ok"] and run["run_once"]
    attempt = run["session_id"]
    before = manager.session_store.load(attempt).messages
    calls = len(provider.inputs)
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    assert manager.try_mark_running(sid)
    with client.websocket_connect(f"/ws/session/{quote(attempt, safe='')}") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["data"]["session_id"] == attempt
        assert ready["data"]["snapshot"]["messages"]  # Historical work remains readable.
        ws.send_json({"type": "user_message", "text": "修改旧执行", "client_message_id": "old-input"})
        refusal = ws.receive_json()
        assert refusal["data"]["code"] == "project_attempt_read_only"
        assert refusal["data"]["client_message_id"] == "old-input"
        ws.send_json({"type": "retry"})
        assert ws.receive_json()["data"]["code"] == "project_attempt_read_only"
    assert manager.is_running(sid) and manager.is_running(f"{pid}#{member_id}")
    assert manager.session_store.load(attempt).messages == before
    assert len(provider.inputs) == calls
    manager.mark_idle(sid)
    next_task = service.dispatch(pid, frm="user", to=member_id, title="新的明确任务")["task"]
    next_run = client.post(f"/v1/projects/{pid}/tasks/{next_task.id}/run").json()
    assert next_run["ok"] and next_run["run_once"] and next_run["session_id"] != attempt
    assert len(provider.inputs) == calls + 1


def test_old_attempt_live_approval_still_completes_its_original_task(direct_member, monkeypatch):
    client, manager, provider, pid, member_id = direct_member
    service = manager.project_service()
    target = service.store.get(pid).workspace + "/approved.txt"
    task = service.dispatch(pid, frm="user", to=member_id, title="写入合成文件")["task"]
    original_complete = provider.complete

    def complete(**kwargs):
        if not provider.inputs:
            provider.inputs.append(kwargs["messages"])
            return AssistantTurn(tool_calls=[ToolCall(id="old_write", name="write_file",
                arguments={"path": target, "content": "approved fixture"})])
        return original_complete(**kwargs)

    monkeypatch.setattr(provider, "complete", complete)
    pending = Event()
    prompts = []
    original_add = manager.inbox.add_approval

    def added(*args, **kwargs):
        item = original_add(*args, **kwargs)
        prompts.append(item)
        pending.set()
        return item

    monkeypatch.setattr(manager.inbox, "add_approval", added)
    with client:
        future = client.portal.start_task_soon(partial(manager.run_project_task, pid, task.id, frm="user"))
        assert pending.wait(5), "original task did not reach its approval"
        item = prompts[0]
        with client.websocket_connect(f"/ws/session/{quote(item.session_id, safe='')}") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "approval", "prompt_id": item.id, "decision": "once"})
            accepted = ws.receive_json()
            assert accepted["type"] == "prompt_response_accepted"
            outcome = future.result(timeout=5)
        assert outcome["ok"] and outcome["session_id"] == item.session_id
    from pathlib import Path
    assert Path(target).read_text() == "approved fixture"
    assert len(provider.inputs) == 2


def test_rest_prompt_busy_keeps_answer_pending_and_task_claim_owned(direct_member):
    client, manager, provider, pid, member_id = direct_member
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    item = manager.inbox.add_question(sid, "继续？", tool_call_id="busy_question")
    member_key = f"{pid}#{member_id}"
    assert manager.try_mark_running(member_key)
    response = client.post(f"/v1/inbox/{item.id}/resolve", json={"resolution": "继续"})
    assert response.status_code == 409 and response.json()["code"] == "project_member_busy"
    assert manager.inbox.get(item.id).state == "pending"
    assert manager.is_running(member_key) and not manager.is_running(sid)
    assert provider.inputs == []
    manager.mark_idle(member_key)


def test_members_with_same_name_in_different_projects_have_separate_records(direct_member):
    client, manager, _provider, pid, member_id = direct_member
    service = manager.project_service()
    other = service.start_project("另一个合成项目")
    service.plan_roles(other.id, [{"id": "writer", "title": "撰写", "kind": "specialist"}])
    second = service.add_member(other.id, name="小林", role_id="writer", force_new=True)["agent"]
    first_sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    second_sid = client.post(endpoint(other.id, second.id)).json()["session_id"]
    assert first_sid != second_sid
    assert manager.session_store.load(second_sid).workspace != manager.default_workspace
    assert manager.session_store.load(second_sid).project_id == other.id
    assert client.post(endpoint(pid, second.id)).status_code == 404


def test_resolved_prompt_reserves_member_before_broadcast_and_resumes_once(direct_member):
    client, manager, provider, pid, member_id = direct_member
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    engine = manager.get_engine(sid)
    call = {"id": "member_question", "type": "function", "function": {
        "name": "ask_user", "arguments": '{"question":"选择哪一个？","options":["甲","乙"]}',
    }}
    engine.messages.extend([
        {"role": "user", "content": "先问我"},
        {"role": "assistant", "content": None, "tool_calls": [call]},
    ])
    manager.save(sid, engine)
    item = manager.inbox.add_question(sid, "选择哪一个？", options=["甲", "乙"],
                                      tool_call_id="member_question")
    manager._engines.pop(sid)
    if getattr(engine, "executor", None):
        engine.executor.close()
    claims = []
    original = manager.broadcast_session

    async def observed(session_id, event):
        if event["type"] == "prompt_response_accepted":
            claims.append(manager.try_mark_running(f"{pid}#{member_id}"))
        await original(session_id, event)

    manager.broadcast_session = observed
    asyncio.run(manager.resolve_inbox(item.id, "甲"))
    assert claims == [False]
    assert len(provider.inputs) == 1
    assert not manager.is_running(sid) and not manager.is_running(f"{pid}#{member_id}")
    assert any(message.get("role") == "tool" and message.get("tool_call_id") == "member_question"
               for message in manager.session_store.load(sid).messages)


def test_failed_resume_releases_only_its_member_claim(direct_member, monkeypatch):
    client, manager, _provider, pid, member_id = direct_member
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    item = manager.inbox.add_question(sid, "继续？", tool_call_id="q")
    assert manager.try_mark_running(sid)
    def unavailable(*_args, **_kwargs):
        raise ValueError("fixture engine unavailable")
    monkeypatch.setattr(manager, "get_engine", unavailable)
    asyncio.run(manager._durable_resume(item, claimed=True))
    assert not manager.is_running(sid) and not manager.is_running(f"{pid}#{member_id}")


def test_runtime_rechecks_member_after_engine_creation(direct_member):
    client, manager, provider, pid, member_id = direct_member
    sid = client.post(endpoint(pid, member_id)).json()["session_id"]
    engine = manager.get_engine(sid)
    project = manager.project_service().store.get(pid)
    project.agent(member_id).archived = True
    manager.project_service().store.save(project)
    with pytest.raises(MemberConversationError) as refused:
        engine.check_runtime()
    assert refused.value.code == "project_member_inactive"
    assert provider.inputs == []


def test_creation_endpoint_does_not_accept_message_payload(direct_member):
    client, manager, provider, pid, member_id = direct_member
    response = client.post(endpoint(pid, member_id), json={"text": "hello", "attachments": []})
    assert response.status_code == 400 and response.json()["code"] == "conversation_input_not_accepted"
    assert manager.session_store.load(f"{pid}#{member_id}#conversation") is None
    assert provider.inputs == []


def test_task_attempt_is_still_excluded_from_generic_durable_resume(direct_member, monkeypatch):
    _client, manager, provider, pid, member_id = direct_member
    sid = f"{pid}#{member_id}#some-task#123456789abc"
    item = manager.inbox.add_question(sid, "旧任务？", tool_call_id="old_q")
    def forbidden(*_args, **_kwargs):
        pytest.fail("task attempt must not rebuild through ordinary durable resume")
    monkeypatch.setattr(manager, "get_engine", forbidden)
    assert manager.spawn_durable_resume(item) is None
    asyncio.run(manager._durable_resume(item))
    assert provider.inputs == [] and not manager.is_running(sid)


def test_protected_project_cannot_initialize_member_chat(direct_member, monkeypatch):
    client, manager, provider, pid, member_id = direct_member
    store = manager.project_service().store
    original = store.protected
    monkeypatch.setattr(store, "protected", lambda project_id: project_id == pid or original(project_id))
    response = client.post(endpoint(pid, member_id))
    assert response.status_code == 403
    assert response.json()["code"] == "assistant_project_execution_not_enabled"
    assert manager.session_store.load(f"{pid}#{member_id}#conversation") is None
    assert provider.inputs == []
