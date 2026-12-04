"""Canonical local assistant tools exercise the existing project lifecycle."""
import asyncio
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest

from coworker.engine import ApprovalOutcome
from coworker.providers import AssistantTurn, ToolCall
from coworker.tools.assistant_projects import NAMES
from coworker.tools.registry import ToolExecutionError, current_tool_cancellation
from test_assistant_runtime import setup, until
from test_assistant_phone_contact import client
from test_assistant_task_awareness import scope
from test_assistant_project_admission import source, admit

ARGS = dict(request_key="editor-task-001", title="课程项目", instructions="写准确的课程说明",
            role_title="编辑", criteria=["说明来源"], independent_review=False)


def main(s):
    response = client(s).post('/v1/super-assistant/conversation', json={'context': s.ctx})
    assert response.status_code == 200, response.text
    sid = response.json()['session_id']
    with scope(s):
        engine = s.manager.get_engine(sid)
    assert set(NAMES) <= set(engine.registry.names())
    return sid, engine


async def invoke(s, engine, name, args=None):
    s.manager.set_event_loop(asyncio.get_running_loop())
    with scope(s):
        return await asyncio.to_thread(engine.registry.execute, name, args or {})


def test_delegate_report_retry_and_only_original_source_can_read(setup):
    s = setup
    sid, engine = main(s)
    s.manager.employees.create({'id': 'editor', 'name': '已有编辑', 'persona': 'cowork'})
    ordinary = s.manager.get_engine('ordinary', agent='cowork')
    assert not set(NAMES) & set(ordinary.registry.names())
    other = source(s)
    with scope(s):
        historical = s.manager.get_engine(other)
    assert not set(NAMES) & set(historical.registry.names())
    async def go():
        roster = await invoke(s, engine, 'list_project_employees')
        assert roster['employees'][0]['name'] == '已有编辑'
        first = await invoke(s, engine, 'delegate_project_task', ARGS)
        pid = first['project']['project_id']
        await until(lambda: not s.manager.assistant_project_runtime.jobs)
        details = await invoke(s, engine, 'inspect_owned_projects', {'project_id': pid})
        assert details['project']['state'] == 'reported'
        assert details['project']['report'] and details['project']['artifacts']
        assert details['project']['accepted'] is False
        again = await invoke(s, engine, 'delegate_project_task', ARGS)
        assert again['created'] is False and again['project']['attempt_count'] == 1
        assert s.provider.calls == 1
        with pytest.raises(ToolExecutionError, match='request_conflict'):
            await invoke(s, engine, 'delegate_project_task', {**ARGS, 'instructions': 'changed'})
        foreign = admit(s, other, request_id='other-source-001')
        with pytest.raises(ToolExecutionError, match='unavailable'):
            await invoke(s, engine, 'inspect_owned_projects', {'project_id': foreign['project_id']})
        with pytest.raises(ToolExecutionError, match='unavailable'):
            await invoke(s, engine, 'stop_owned_project', {'project_id': foreign['project_id']})
        listing = await invoke(s, engine, 'inspect_owned_projects')
        assert listing['total'] == 1 and listing['projects'][0]['project_id'] == pid
        with scope(s):
            p = s.manager.project_service().store.get(pid)
        assert p.assistant_origin.source_session == sid
        assert all(not member.resident_ref for member in p.agents)
        assert len(s.manager.employees.list()) == 1
    asyncio.run(go())


def test_worker_approval_remains_pending_and_stop_only_own_attempt(setup):
    s = setup
    _, engine = main(s)
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall('write', 'write_file', {
        'path': 'awaiting.txt', 'content': 'only after approval'})])]
    async def go():
        first = await invoke(s, engine, 'delegate_project_task', ARGS)
        pid = first['project']['project_id']
        item = await until(lambda: next(iter(s.manager.inbox.pending()), None))
        run = s.manager.assistant_project_runtime.jobs[pid]
        worker = s.manager._engines[run.session_id]
        assert not set(NAMES) & set(worker.registry.names())
        view = await invoke(s, engine, 'inspect_owned_projects', {'project_id': pid})
        assert view['project']['waiting_for'][0]['item_id'] == item.id
        assert not (Path(run.fixed['workspace']) / 'awaiting.txt').exists()
        stopped = await invoke(s, engine, 'stop_owned_project', {'project_id': pid})
        assert stopped['project']['state'] == 'interrupted'
        assert not s.manager.assistant_project_runtime.jobs
        assert not (Path(run.fixed['workspace']) / 'awaiting.txt').exists()
        again = await invoke(s, engine, 'stop_owned_project', {'project_id': pid})
        assert again['project']['state'] == 'interrupted'
    asyncio.run(go())


@pytest.mark.parametrize('change', ['account', 'epoch', 'canonical', 'engine', 'unattended'])
def test_stale_or_wrong_main_context_refuses_before_admission(setup, change):
    s = setup
    sid, engine = main(s)
    if change == 'account':
        s.current['user_id'] = 'other-account'
    elif change == 'epoch':
        s.manager.assistant_access.invalidate()
    elif change == 'canonical':
        from coworker.assistant_workspace import AssistantWorkspace
        with AssistantWorkspace(s.manager.data_dir).connect() as db:
            db.execute('UPDATE conversations SET session_id=?', ('changed',))
    elif change == 'engine':
        s.manager._engines[sid] = object()
    else:
        s.manager.unattended.is_unattended = lambda target: target == sid
    async def go():
        with pytest.raises((ToolExecutionError, ValueError)):
            await invoke(s, engine, 'delegate_project_task', ARGS)
    asyncio.run(go())
    assert not s.manager.assistant_project_runtime.jobs and not s.provider.calls
    assert not list(s.manager.project_service().store.root.glob('p*.json'))


def test_direct_callback_and_forged_identity_arguments_refused(setup):
    s = setup
    _, engine = main(s)
    with scope(s), pytest.raises(ToolExecutionError, match='context_required'):
        engine.registry.get('delegate_project_task').func(**ARGS)
    for name in ('owner', 'context', 'source_session', 'assistant_id'):
        with scope(s), pytest.raises(ValueError, match='additionalProperties'):
            engine.registry.execute('delegate_project_task', {**ARGS, name: 'forged'})
    assert not s.provider.calls and not s.manager.assistant_project_runtime.jobs


def test_cancel_between_admission_and_start_never_calls_provider(setup, monkeypatch):
    s = setup
    _, engine = main(s)
    cancelled = threading.Event()
    admit_original = s.manager.admit_assistant_project_task
    def cancel_after_admission(**kwargs):
        out = admit_original(**kwargs)
        cancelled.set()
        return out
    monkeypatch.setattr(s.manager, 'admit_assistant_project_task', cancel_after_admission)
    async def go():
        token = current_tool_cancellation.set(cancelled.is_set)
        try:
            with pytest.raises(ToolExecutionError, match='cancelled'):
                await invoke(s, engine, 'delegate_project_task', ARGS)
        finally:
            current_tool_cancellation.reset(token)
    asyncio.run(go())
    assert not s.provider.calls and not s.manager.assistant_project_runtime.jobs
    with scope(s):
        projects = s.manager.project_service().store.list()
    assert len(projects) == 1 and projects[0].tasks[0].status == 'queued'


def test_tool_permission_denial_does_not_create_project(setup):
    s = setup
    _, engine = main(s)
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall('delegate', 'delegate_project_task', ARGS)]),
                        AssistantTurn(text='The requested delegation was denied.')]
    asked = []
    async def deny(request):
        asked.append(request.tool_name)
        return ApprovalOutcome.DENY
    engine.approver = deny
    async def go():
        s.manager.set_event_loop(asyncio.get_running_loop())
        with scope(s):
            return [event async for event in engine.run('创建课程项目，安排编辑')]
    asyncio.run(go())
    assert asked == ['delegate_project_task']
    assert not s.manager.assistant_project_runtime.jobs
    assert not list(s.manager.project_service().store.root.glob('p*.json'))


def test_real_main_turn_approval_delegates_to_existing_worker_runtime(setup):
    s = setup
    _, engine = main(s)
    asked = []
    async def approve(request):
        asked.append(request.tool_name)
        return ApprovalOutcome.ONCE
    engine.approver = approve
    steps = []
    def complete(**kwargs):
        s.provider.calls += 1
        messages = kwargs['messages']
        if messages[0]["content"].startswith("你是这个项目唯一的负责人。"):
            if "向执行专员派单" in messages[0]["content"]:
                steps.append("lead dispatch")
                return AssistantTurn(text="先完成课程说明，再对照验收要求。")
            steps.append("lead reply")
            return AssistantTurn(text="收到来源说明和课程报告。")
        main_turn = "user's named Super Assistant" in str(messages[0].get('content'))
        if main_turn and not any(m['role'] == 'tool' for m in messages):
            return AssistantTurn(tool_calls=[ToolCall('delegate', 'delegate_project_task', ARGS)])
        if not main_turn:
            steps.append("specialist")
        return AssistantTurn(text='已委派，尚未验收。' if main_turn else '专业编辑完成，来源说明已核对。')
    s.provider.complete = complete
    async def go():
        s.manager.set_event_loop(asyncio.get_running_loop())
        with scope(s):
            events = [event async for event in engine.run('创建课程项目，安排编辑，保留专业成员的执行记录')]
        assert events[-1].data['status'] == 'completed'
        await until(lambda: not s.manager.assistant_project_runtime.jobs)
        listing = await invoke(s, engine, 'inspect_owned_projects')
        assert listing['total'] == 1
        out = await invoke(s, engine, 'inspect_owned_projects', {'project_id': listing['projects'][0]['project_id']})
        assert out['project']['state'] == 'reported'
        assert '来源说明' in str(out['project']['report']) and not out['project']['accepted']
        summary = listing["projects"][0]
        with scope(s):
            project = s.manager.project_service().store.get(summary["project_id"])
        assert summary["coordinator_id"] == project.coordinator_agent_id
        assert "recent_messages" not in out["project"]
        messages = project.messages
        assert [row.kind for row in messages] == ["ask", "dispatch", "report", "answer"]
        assert messages[0].to == messages[1].frm == messages[2].to == messages[3].frm
        assert messages[1].to == messages[2].frm == messages[3].to
        assert messages[1].body == "先完成课程说明，再对照验收要求。"
        assert messages[3].refs["in_reply_to"] == messages[2].id
    asyncio.run(go())
    assert asked == ['delegate_project_task'] and s.provider.calls == 5
    assert steps == ["lead dispatch", "specialist", "lead reply"]


def test_project_conversations_keep_member_and_project_boundaries(setup):
    s = setup
    sid, engine = main(s)
    with scope(s):
        other_project = admit(s, sid, request_id="second-project-123")
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall("write", "write_file", {"path": "notes.txt", "content": "synth"})])]

    async def go():
        out = await invoke(s, engine, "delegate_project_task", ARGS)
        pid = out["project"]["project_id"]
        await until(lambda: next(iter(s.manager.inbox.pending()), None))
        run = s.manager.assistant_project_runtime.jobs[pid]
        worker = s.manager._engines[run.session_id]
        with scope(s):
            service = s.manager.project_service()
            lead = service.store.get(pid).coordinator_agent_id
            other_lead = service.store.get(other_project["project_id"]).coordinator_agent_id
        question = await invoke(s, worker, "send_project_message",
                                {"member_id": lead, "message": "第一步已核对，请确认下一步范围。", "request_key": "progress-001"})
        await until(lambda: len(s.provider.coordinator_calls) == 2)
        for _ in range(20):
            conversation = await invoke(s, worker, "read_project_conversation")
            if any(row["refs"].get("in_reply_to") == question["message_id"] for row in conversation["messages"]):
                break
            await asyncio.sleep(.025)
        assert any(row["frm"] == lead and row["to"] == run.member_id
                   and row["refs"].get("in_reply_to") == question["message_id"] for row in conversation["messages"])
        with pytest.raises(ToolExecutionError):
            await invoke(s, worker, "send_project_message",
                         {"member_id": other_lead, "message": "不能越项目发送", "request_key": "rejected-001"})
        target = {"project_id": other_project["project_id"], "member_id": other_lead,
                  "message": "请跟进这个项目的准备情况。", "request_key": "cross-project-001"}
        first = await invoke(s, engine, "send_project_member_message", target)
        assert await invoke(s, engine, "send_project_member_message", target) == first
        with scope(s):
            record = service.store.get(target["project_id"])
            assert record.messages[-1].frm == "assistant" and record.messages[-1].to == other_lead
            assert not record.tasks[0].runs
        await invoke(s, engine, "stop_owned_project", {"project_id": pid})

    asyncio.run(go())


def test_owner_can_message_each_managed_member_without_starting_work(setup):
    s = setup
    sid, _ = main(s)
    with scope(s):
        pid = admit(s, sid, independent_review=True, coordinator_first=True)["project_id"]
        project = s.manager.project_service().store.get(pid)
    recipients = (project.coordinator_agent_id, project.tasks[0].assignee, project.assistant_review_member)
    assert all(recipients) and len(set(recipients)) == 3
    calls = []

    def complete(**kwargs):
        assert kwargs["tools"] is None
        calls.append(kwargs["messages"])
        return AssistantTurn(text="收到。我会根据当前记录向你说明。")

    s.provider.complete = complete
    http = client(s)
    for index, recipient in enumerate(recipients):
        route = f"/v1/projects/{pid}/members/{recipient}/messages"
        payload = {"text": f"请说明第 {index + 1} 项的当前进展", "request_key": f"member-chat-{index}"}
        assert http.post(route, json={**payload, "frm": "assistant"}).status_code == 400
        assert http.post(route, json=payload, headers={"X-Assistant-Context": ""}).status_code == 403
        response = http.post(route, json=payload)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["reply_status"] == "replied"
        assert data["message"]["to"] == recipient and data["message"]["frm"] == "user"
        assert http.post(route, json=payload).json() == data
        assert http.post(route, json={**payload, "text": "changed"}).status_code == 409
        assert project.agent(recipient).name in calls[-1][-1]["content"]
        detail = http.get(f"/v1/projects/{pid}").json()
        messages = detail["project"]["messages"]
        assert len([row for row in messages if row["id"] == data["message"]["id"]]) == 1
        reply = [row for row in messages if row["refs"].get("in_reply_to") == data["message"]["id"]]
        assert len(reply) == 1 and reply[0]["frm"] == recipient and reply[0]["to"] == "user"
        assert not detail["project"]["tasks"][0]["runs"]
        assert http.post(f"/v1/projects/{pid}/members/{recipient}/conversation").status_code == 403
    assert len(calls) == 3
    assert not s.manager.assistant_project_runtime.jobs
    assert s.manager.inbox.pending() == []


def test_owner_message_survives_unavailable_model(setup):
    s = setup
    sid, _ = main(s)
    with scope(s):
        pid = admit(s, sid, coordinator_first=True)["project_id"]
        lead = s.manager.project_service().store.get(pid).coordinator_agent_id
    s.provider.turns = [AssistantTurn(text="")]
    http = client(s)
    route = f"/v1/projects/{pid}/members/{lead}/messages"
    payload = {"text": "目前还有哪些材料要确认？", "request_key": "member-chat-unavailable"}
    first = http.post(route, json=payload).json()
    assert first["reply_status"] == "unavailable"
    second = http.post(route, json=payload).json()
    assert second["reply_status"] == "replied"
    assert first["message"] == second["message"]
    messages = http.get(f"/v1/projects/{pid}").json()["project"]["messages"]
    assert len([m for m in messages if m["body"] == payload["text"]]) == 1


def test_existing_legacy_engine_gets_controls_only_after_canonical_selection(setup):
    s = setup
    sid = source(s)
    with scope(s):
        engine = s.manager.get_engine(sid)
    assert not set(NAMES) & set(engine.registry.names())
    selected, cached = main(s)
    assert selected == sid and cached is engine


def test_cancel_after_start_before_ack_stops_new_run_without_provider(setup, monkeypatch):
    s = setup
    _, engine = main(s)
    cancelled = threading.Event()
    start = s.manager.start_assistant_project_task
    def cancel_after_start(*args):
        result = start(*args)
        cancelled.set()
        return result
    monkeypatch.setattr(s.manager, 'start_assistant_project_task', cancel_after_start)
    async def go():
        token = current_tool_cancellation.set(cancelled.is_set)
        try:
            with pytest.raises(ToolExecutionError, match='cancelled'):
                await invoke(s, engine, 'delegate_project_task', ARGS)
        finally:
            current_tool_cancellation.reset(token)
        await until(lambda: not s.manager.assistant_project_runtime.jobs)
    asyncio.run(go())
    assert not s.provider.calls
    with scope(s):
        assert s.manager.project_service().store.list()[0].tasks[0].status == 'interrupted'


def test_timeout_cannot_later_admit_when_event_loop_callback_runs(setup, monkeypatch):
    from coworker.tools import assistant_projects
    s = setup
    _, engine = main(s)
    scheduled = []
    def delay(coro, loop):
        scheduled.append(coro)
        return Future()
    monkeypatch.setattr(assistant_projects, 'BRIDGE_TIMEOUT', .03)
    monkeypatch.setattr(assistant_projects.asyncio, 'run_coroutine_threadsafe', delay)
    async def go():
        with pytest.raises(ToolExecutionError, match='timeout'):
            await invoke(s, engine, 'delegate_project_task', ARGS)
        # Simulate a delayed callback that still runs after the worker timed out.
        with scope(s):
            await scheduled.pop()
    asyncio.run(go())
    assert not s.provider.calls and not s.manager.assistant_project_runtime.jobs
    assert not list(s.manager.project_service().store.root.glob('p*.json'))


def test_super_assistant_prompt_forbids_internal_ids_and_sleep_polling(setup):
    """Owner 2026-09-25: the named assistant's own replies leaked project ids, paths and tool
    names, and it polled the project with sleep commands. Both rules live in the assembled
    prompt, so dropping either is a user-visible regression."""
    s = setup
    _, engine = main(s)
    prompt = engine.system_instructions
    assert "never print project ids, item ids, request keys" in prompt
    assert "Never poll with sleep, loop or wait commands" in prompt
    assert "inspect_owned_projects" in prompt


def test_process_shutdown_keeps_a_parked_prompt_answerable(setup):
    """Owner 2026-09-25 (found in a real cost-summary journey): quitting the desktop app while
    an approval card was parked retired the prompt on the way out. The process then died before
    the turn could append the interrupted tool result, so the session kept an unanswered
    trailing tool call *and* had no card left to answer — every later message was refused with
    "Resume or dismiss it", and no control could do either. A shutdown must keep the prompt so
    the next start restores the card and answering it durably resumes the turn; only a live,
    explicit stop retires it."""
    s = setup
    sid, engine = main(s)

    stopped = s.manager.inbox.add_approval(sid, "启动项目 “课程项目”", tool_call_id="call-stop")
    engine.request_interrupt()
    assert s.manager.inbox.get(stopped.id).state == "resolved"
    assert s.manager.inbox.get(stopped.id).resolution == "interrupted by user"
    engine._cancel.clear()

    parked = s.manager.inbox.add_approval(sid, "启动项目 “课程项目”", tool_call_id="call-shutdown")
    s.manager.assistant_access.invalidate(process_shutdown=True)

    assert s.manager.inbox.get(parked.id).state == "pending"
    assert s.manager.pending_prompt_item(sid) is not None
    assert s.manager.pending_prompt_item(sid).id == parked.id
    conflict = s.manager.pending_prompt_conflict(sid)
    assert conflict is not None and "Answer or dismiss the pending prompt" in conflict


def test_once_does_not_overwrite_an_explicit_project_scope_answer(setup):
    """Owner 2026-09-25 (found in a real journey): after the first delegate call failed validation, its
    retry asked for approval again and the user answered "allow once" — which silently replaced the
    "authorize this project" answer they had just given for the same request_key, so the project landed
    on per-action permissions. A later, narrower answer must not overwrite an explicit scope decision;
    revocation has its own surface (More -> project permissions). Fixed in this round: before the fix
    the assertion below failed, because _record_project_scope_grant wrote 'ask' over an existing
    'project-local-trusted' for the same (session, tool, request_key).
    """
    from types import SimpleNamespace

    s = setup
    sid, _engine = main(s)
    request = SimpleNamespace(
        tool_name="delegate_project_task",
        arguments={"request_key": "expense-summary-cli-v1"},
        metadata=None,
    )
    assert s.manager._record_project_scope_grant(sid, request, "project-local-trusted")
    assert s.manager.consume_project_scope_grant(
        sid, "delegate_project_task", "expense-summary-cli-v1") == "project-local-trusted"
    # Re-record the scope answer, then let the retry card be answered "allow once" for the same key.
    assert s.manager._record_project_scope_grant(sid, request, "project-local-trusted")
    s.manager.approval_outcome("once", request, sid)
    assert s.manager.consume_project_scope_grant(
        sid, "delegate_project_task", "expense-summary-cli-v1") == "project-local-trusted"
