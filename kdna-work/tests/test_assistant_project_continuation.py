"""Feedback keeps project/member identity and uses a fresh explicitly approved attempt."""
import asyncio
import copy
import json
from pathlib import Path

import pytest

from coworker.assistant_project_runtime import AssistantProjectRuntime
from coworker.projects import ProjectError
from coworker.providers import AssistantTurn, ToolCall
from coworker.tools.registry import ToolExecutionError
from test_assistant_runtime import setup, until
from test_assistant_project_tools import main, invoke, ARGS
from test_assistant_task_awareness import scope


async def completed(s, engine):
    first = await invoke(s, engine, 'delegate_project_task', ARGS)
    await until(lambda: not s.manager.assistant_project_runtime.jobs)
    return (await invoke(s, engine, 'inspect_owned_projects',
                         {'project_id': first['project']['project_id']}))['project']


def request(p, **changes):
    return dict(project_id=p['project_id'], base_attempt=p['latest_attempt'],
                request_key='feedback-round-001', feedback='保留原稿，改为周日下午，新路径交付。', **changes)


def test_feedback_same_project_employee_history_and_idempotency(setup):
    s=setup; _,engine=main(s)
    async def go():
        p=await completed(s,engine)
        with scope(s): old=s.manager.project_service().store.get(p['project_id'])
        old_bytes={Path(a.path):Path(a.path).read_bytes() for a in old.artifacts}
        prompts=[]; lead_prompts=[]
        def reply(**kwargs):
            s.provider.calls+=1
            messages=kwargs["messages"]
            (lead_prompts if messages[0]["content"].startswith("你是这个项目唯一的负责人。") else prompts).append(str(messages))
            return AssistantTurn(text='周日下午，修订交付；原稿保留。')
        s.provider.complete=reply
        args=request(p)
        out=await invoke(s,engine,'continue_project_task',args)
        await until(lambda:not s.manager.assistant_project_runtime.jobs)
        assert out['started'] is True
        replay=await invoke(s,engine,'continue_project_task',args)
        assert replay['started'] is False
        with scope(s): new=s.manager.project_service().store.get(p['project_id'])
        assert len(prompts)==1 and '保留原稿，改为周日下午' in prompts[0]
        assert len(lead_prompts)==2 and '保留原稿，改为周日下午' in lead_prompts[0]
        assert old.tasks[0].report['detail'] in prompts[0]
        assert new.id==old.id and new.tasks[0].assignee==old.tasks[0].assignee
        assert new.tasks[0].runs[:-1]==old.tasks[0].runs
        assert new.tasks[0].runs[-1]['continuation']['prior_report']==old.tasks[0].report
        assert new.tasks[0].status=='reported' and len(new.tasks[0].runs)==2
        assert new.artifacts[:len(old.artifacts)]==old.artifacts
        assert all(path.read_bytes()==data for path,data in old_bytes.items())
        assert not replay['project']['accepted'] and replay['attempt_id']==new.tasks[0].runs[-1]['session_id']
        # Reconstructed runtime uses durable request identity, not an in-memory replay cache.
        runtime=s.manager.assistant_project_runtime
        runtime._unlisten(); s.manager.assistant_project_runtime=AssistantProjectRuntime(s.manager)
        again=await invoke(s,engine,'continue_project_task',args)
        assert not again['started'] and len(prompts)==1 and len(lead_prompts)==2
        with pytest.raises(ToolExecutionError,match='request_conflict'):
            await invoke(s,engine,'continue_project_task',{**args,'feedback':'changed under same key'})
        with pytest.raises(ToolExecutionError,match='base_changed'):
            await invoke(s,engine,'continue_project_task',{**args,'request_key':'another-feedback'})
    asyncio.run(go())


def test_worker_approval_busy_stop_and_explicit_interrupted_continuation(setup):
    s=setup; _,engine=main(s)
    async def go():
        p=await completed(s,engine)
        s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('new-write','write_file',
                              {'path':'revision.md','content':'new draft'})])]
        await invoke(s,engine,'continue_project_task',request(p))
        pending=await until(lambda: next(iter(s.manager.inbox.pending()),None))
        run=s.manager.assistant_project_runtime.jobs[p['project_id']]
        assert pending.session_id==run.session_id
        assert not (Path(run.fixed['workspace'])/'revision.md').exists()
        live=(await invoke(s,engine,'inspect_owned_projects',{'project_id':p['project_id']}))['project']
        with pytest.raises(ToolExecutionError,match='not_queued'):
            await invoke(s,engine,'continue_project_task',{**request(live),'request_key':'busy-attempt'})
        # Ordinary POST paths cannot bypass this controlled continuation.
        assert not (await s.manager.run_project_task(p['project_id'],run.task_id))['ok']
        with scope(s):
            with s.manager.assistant_project_runtime.scope(run):
                bad=s.manager.project_service().store.get(p['project_id'])
                bad.tasks[0].runs[0]['artifact']='altered-old-report'
                with pytest.raises(ProjectError,match='attempt_mismatch'):
                    s.manager.project_service().store.save(bad)
        await invoke(s,engine,'stop_owned_project',{'project_id':p['project_id']})
        stopped=(await invoke(s,engine,'inspect_owned_projects',{'project_id':p['project_id']}))['project']
        assert stopped['state']=='interrupted' and stopped['attempt_count']==2
        assert not (Path(run.fixed['workspace'])/'revision.md').exists()
        with scope(s),pytest.raises(ProjectError):
            await s.manager.resolve_inbox(pending.id,'allow',via='in_app')
        args={**request(stopped),'request_key':'resume-after-inspection'}
        with pytest.raises(ToolExecutionError,match='prior_actions_review_required'):
            await invoke(s,engine,'continue_project_task',args)
        await invoke(s,engine,'continue_project_task',{**args,'reviewed_prior_actions':True})
        await until(lambda:not s.manager.assistant_project_runtime.jobs)
        done=(await invoke(s,engine,'inspect_owned_projects',{'project_id':p['project_id']}))['project']
        assert done['attempt_count']==3 and done['state']=='reported'
        assert not s.manager.inbox.pending()
    asyncio.run(go())


@pytest.mark.parametrize('change',['account','canonical','unattended'])
def test_stale_controller_cannot_continue(setup,change):
    s=setup; sid,engine=main(s)
    async def go():
        p=await completed(s,engine)
        store=s.manager.project_service().store
        before=store.path_for(p['project_id']).read_bytes(); calls=s.provider.calls
        if change=='account': s.current['user_id']='another-owner'
        elif change=='canonical':
            from coworker.assistant_workspace import AssistantWorkspace
            with AssistantWorkspace(s.manager.data_dir).connect() as db:
                db.execute('UPDATE conversations SET session_id=?',('new-main',))
        else: s.manager.unattended.is_unattended=lambda target:target==sid
        with pytest.raises((ToolExecutionError,ValueError)):
            await invoke(s,engine,'continue_project_task',request(p))
        assert before==store.path_for(p['project_id']).read_bytes()
        assert calls==s.provider.calls and not s.manager.assistant_project_runtime.jobs
    asyncio.run(go())


def test_restart_marks_only_latest_abandoned_attempt_and_keeps_history(setup):
    s=setup; sid,engine=main(s)
    async def go():
        p=await completed(s,engine)
        await invoke(s,engine,'continue_project_task',request(p))
        await until(lambda:not s.manager.assistant_project_runtime.jobs)
        with scope(s): before=s.manager.project_service().store.get(p['project_id'])
        raw=before.storage_dict(); task=raw['tasks'][0]
        # A saved in-flight second attempt, with no living executor or lock.
        task['status']='running'; task['runs'][-1]['status']='running'
        path=s.manager.project_service().store.path_for(p['project_id'])
        path.write_text(json.dumps(raw))
        s.manager.inbox.add_approval(task['runs'][-1]['session_id'],'write_file',data={'path':'never.md'})
        calls=s.provider.calls
        s.manager.assistant_project_runtime.recover()
        with scope(s): after=s.manager.project_service().store.get(p['project_id'])
        assert after.tasks[0].status=='interrupted'
        assert after.tasks[0].runs[0]==before.tasks[0].runs[0]
        assert after.tasks[0].report==before.tasks[0].report
        # WF-20: the run's own pending approval is retired, but the user is told why in their
        # conversation instead of the card vanishing without a word.
        assert not s.manager.inbox.pending(task['runs'][-1]['session_id'])
        notices=[i for i in s.manager.inbox.pending(sid) if i.kind=='notification']
        assert len(notices)==1 and '接着把它做完' in (notices[0].body or '')
        assert calls==s.provider.calls
    asyncio.run(go())


def test_restart_explains_the_retired_approval_instead_of_going_silent(setup):
    """Owner 2026-09-25 (WF-20): restarting Work retired a project session's pending approval with a
    bare log line, so the user saw a parked project and no reason. A restart must now leave one
    notification in the project's own conversation saying what happened and what to say next — while
    the retired item itself stays unanswerable (that contract is unchanged, so this is not a restore)."""
    s=setup; sid,engine=main(s)
    async def go():
        p=await completed(s,engine)
        await invoke(s,engine,'continue_project_task',request(p))
        await until(lambda:not s.manager.assistant_project_runtime.jobs)
        with scope(s): raw=s.manager.project_service().store.get(p['project_id']).storage_dict()
        task=raw['tasks'][0]
        task['status']='running'; task['runs'][-1]['status']='running'
        path=s.manager.project_service().store.path_for(p['project_id'])
        path.write_text(json.dumps(raw))
        item=s.manager.inbox.add_approval(task['runs'][-1]['session_id'],'write_file',data={'path':'never.md'})
        s.manager.assistant_project_runtime.recover()
        assert s.manager.inbox.get(item.id).state=='resolved'
        notices=[i for i in s.manager.inbox.pending(sid) if i.kind=='notification']
        assert len(notices)==1
        assert '重启' in notices[0].title and '失效' in notices[0].title
        assert '接着把它做完' in (notices[0].body or '')
        # WF-29: the same notice carries the machine-readable continuation, so a surface can offer
        # it as one click instead of asking the person to retype the sentence.
        assert notices[0].data.get('action')=='continue_project'
        assert notices[0].data.get('project_id')==p['project_id']
        # a second recovery must not spam the same explanation
        s.manager.assistant_project_runtime.recover()
        assert len([i for i in s.manager.inbox.pending(sid) if i.kind=='notification'])==1
    asyncio.run(go())


def test_process_shutdown_announces_the_interrupted_project_instead_of_going_silent(setup):
    """WF-20, second half (Owner 2026-09-25, from a real restart journey): quitting Work — a
    guard window expiring is the same event — while a project attempt was still running marked
    the attempt 已停止, retired its pending prompts as 「旧审批不能恢复任务」 and told the user
    nothing at all: the conversation only showed a project card that had silently changed state.
    The crash path (`recover()`) already explains itself; the *graceful* shutdown path must leave
    the same sentence, so "接着把它做完" stays one action the user does not have to guess. A live
    stop is not a restart and stays silent — that is the user's own decision."""
    s = setup; sid, engine = main(s)
    async def go():
        p = await completed(s, engine)
        s.provider.block = True
        await invoke(s, engine, 'continue_project_task', request(p))
        await until(s.provider.entered.is_set)
        runtime = s.manager.assistant_project_runtime
        assert runtime.jobs, 'the continued attempt must still be in flight'
        async def release_soon():
            await asyncio.sleep(0.3)
            s.provider.release.set()
        asyncio.ensure_future(release_soon())
        await runtime.close()          # the process going away, not a user stop
        s.provider.release.set()
        with scope(s): after = s.manager.project_service().store.get(p['project_id'])
        assert after.tasks[0].status == 'interrupted'
        notices = [i for i in s.manager.inbox.pending(sid) if i.kind == 'notification']
        assert len(notices) == 1
        assert '接着把它做完' in (notices[0].body or '')
    asyncio.run(go())


@pytest.mark.parametrize('allow',[False,True])
def test_actual_main_turn_requires_approval_for_continuation(setup,allow):
    from coworker.engine import ApprovalOutcome
    s=setup; _,engine=main(s); asked=[]
    async def approve(req):
        asked.append(req.tool_name)
        return ApprovalOutcome.ONCE if allow else ApprovalOutcome.DENY
    engine.approver=approve
    async def go():
        p=await completed(s,engine)
        s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('feedback','continue_project_task',request(p))]),
                          AssistantTurn(text='继续修改' if allow else '没有执行')]
        with scope(s):
            events=[e async for e in engine.run('请让原编辑修改这个项目')]
        assert events[-1].data['status']=='completed'
        await until(lambda:not s.manager.assistant_project_runtime.jobs)
        result=(await invoke(s,engine,'inspect_owned_projects',{'project_id':p['project_id']}))['project']
        assert asked==['continue_project_task']
        assert result['attempt_count']==(2 if allow else 1)
        assert not result['accepted']
    asyncio.run(go())


def test_claim_loss_and_pre_ack_cancellation_preserve_original_attempt(setup,monkeypatch):
    import threading
    from coworker.tools.registry import current_tool_cancellation
    s=setup; _,engine=main(s)
    async def go():
        p=await completed(s,engine)
        original=s.manager.assistant_project_runtime.start
        cancelled=threading.Event()
        def start_then_cancel(*args,**kwargs):
            job=original(*args,**kwargs); cancelled.set(); return job
        monkeypatch.setattr(s.manager.assistant_project_runtime,'start',start_then_cancel)
        calls=s.provider.calls
        token=current_tool_cancellation.set(cancelled.is_set)
        try:
            with pytest.raises(ToolExecutionError,match='cancelled'):
                await invoke(s,engine,'continue_project_task',request(p))
        finally: current_tool_cancellation.reset(token)
        await until(lambda:not s.manager.assistant_project_runtime.jobs)
        end=(await invoke(s,engine,'inspect_owned_projects',{'project_id':p['project_id']}))['project']
        assert end['state']=='interrupted' and end['attempt_count']==2
        assert calls==s.provider.calls
        replay=await invoke(s,engine,'continue_project_task',request(p))
        assert not replay['started'] and replay['project']['state']=='interrupted'
    asyncio.run(go())


def test_legacy_format_and_current_feedback_binding(setup):
    from coworker.projects.models import SCHEMA_VERSION, assistant_continuation_spec
    s=setup; _,engine=main(s)
    async def go():
        p=await completed(s,engine)
        store=s.manager.project_service().store; path=store.path_for(p['project_id'])
        raw=json.loads(path.read_text()); raw['schema_version']=6
        path.write_text(json.dumps(raw))
        s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('w','write_file',{'path':'never.md','content':'x'})])]
        await invoke(s,engine,'continue_project_task',request(p))
        await until(lambda:next(iter(s.manager.inbox.pending()),None))
        run=s.manager.assistant_project_runtime.jobs[p['project_id']]
        # The legacy schema-6 input must be saved in the current schema. The
        # contract gate separately pins that version and legacy read compatibility.
        assert json.loads(path.read_text())['schema_version']==SCHEMA_VERSION
        saved=path.read_bytes(); raw=json.loads(saved)
        cont=raw['tasks'][0]['runs'][-1]['continuation']
        # Even well-shaped/rehashed data cannot replace the admitted feedback mid-run.
        raw['tasks'][0]['runs'][-1]['continuation']={**assistant_continuation_spec(
            cont['request_id'],cont['base_attempt'],'silently replaced',cont['reviewed_prior_actions']),
            'prior_report':cont['prior_report']}
        path.write_text(json.dumps(raw))
        with pytest.raises(ProjectError,match='attempt_mismatch'):
            s.manager.assistant_project_runtime.check(run)
        path.write_bytes(saved)
        await invoke(s,engine,'stop_owned_project',{'project_id':p['project_id']})
    asyncio.run(go())
