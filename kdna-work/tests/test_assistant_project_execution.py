"""Real private project admission/execution/approval, deterministic provider only."""
import asyncio
import json
from dataclasses import asdict
from pathlib import Path
import pytest

from coworker.assistant_access import request_lease
from coworker.projects import ProjectError
from coworker.providers import AssistantTurn, ToolCall
from coworker.server import SessionManager
from test_assistant_project_admission import admit, source, snapshot
from test_assistant_runtime import setup, until
from test_assistant_task_awareness import scope


def project(s, out):
    with scope(s):
        return s.manager.project_service().store.get(out['project_id'])


def start(s,out):
    return s.manager.start_assistant_project_task(s.ctx,out['project_id'],out['task_id'])


def test_real_project_file_approval_report_and_original_supervisor(setup):
    s=setup; sid=source(s); out=admit(s,sid)
    from coworker.tasks import new_task_id
    s.manager.tasks.accept(task_id=new_task_id(), text='preserved ordinary task', device_id='', source='desktop')
    old_item=s.manager.inbox.add_notification('ordinary-history','preserved prior notice',body='original pending body')
    old_item_before=json.dumps(asdict(old_item),sort_keys=True)
    s.manager.employees.create({'id':'preserved-specialist','name':'Existing professional','persona':'cowork'})
    original=s.manager.session_store._file(sid).read_bytes()
    untouched={p:p.read_bytes() if p.exists() else None for p in (s.manager.tasks.path,s.manager.mobile_relay.path,s.manager.employees.path)}
    s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('write','write_file',{'path':'project-proof.txt','content':'approved project result'})]),AssistantTurn(text='完成讲稿，来源说明已核对')]
    async def go():
        job=start(s,out)
        item=await until(lambda:next((i for i in s.manager.inbox.list() if i.kind=='approval'),None))
        run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        engine=s.manager._engines[run.session_id]
        assert engine.employee_id==project(s,out).tasks[0].assignee
        assert not getattr(engine,'assistant_id','') and engine.employee_id!=s.identity['id']
        assert not (Path(engine.roots[0].path)/'project-proof.txt').exists()
        with scope(s):
            with pytest.raises(ProjectError):
                await s.manager.resolve_inbox(item.id,'allow',via='mobile',device_id=s.paired[0][0])
            assert await s.manager.resolve_inbox(item.id,'allow',via='in_app')
        result=await asyncio.wait_for(job,6)
        assert result['ok'], result
        return result
    result=asyncio.run(go())
    p=project(s,out); t=p.tasks[0]
    assert t.status=='reported' and t.runs[0]['status']=='reported' and len(t.runs)==1
    assert p.assistant_origin.source_session==sid and p.assistant_origin.assistant_id==s.identity['id']
    assert (Path(p.workspace)/'project-proof.txt').read_text()=='approved project result'
    assert Path(result['artifact']).is_file() and '来源说明' in Path(result['artifact']).read_text()
    assert '来源说明' in t.report['detail'] and s.provider.calls==2
    assert not s.hub.frames and not s.manager.assistant_project_runtime.jobs and not s.manager._engines
    assert s.manager.session_store._file(sid).read_bytes()==original
    assert json.dumps(asdict(s.manager.inbox.get(old_item.id)),sort_keys=True)==old_item_before
    assert {p:p.read_bytes() if p.exists() else None for p in untouched}==untouched
    with scope(s):
        assert s.manager.assistant_access.visible(result['session_id'])
        with pytest.raises(ProjectError):s.manager.get_engine(result['session_id'])


def test_simple_real_turn_and_generic_rejection(setup):
    s=setup;out=admit(s)
    async def go():
        before=s.provider.calls
        assert not (await s.manager.run_project_task(out['project_id'],out['task_id']))['ok']
        assert s.provider.calls==before
        return await start(s,out)
    result=asyncio.run(go())
    assert result['ok'],result
    assert project(s,out).tasks[0].status=='reported'


@pytest.mark.parametrize('change',['other_account','same_account_new_epoch','source_binding','identity_corrupt','employee_collision'])
def test_start_authority_refusal_zero_provider_and_unchanged_project(setup,change):
    s=setup;out=admit(s); before=snapshot(s.manager.project_service().store.root)
    if change=='other_account':
        s.current['user_id']='account-b';s.manager.assistant_access.refresh()
    elif change=='same_account_new_epoch':
        s.manager.assistant_access.invalidate();s.manager.assistant_access.context_for('account-a')
    elif change=='source_binding':
        p=project(s,out);record=s.manager.session_store.load(p.assistant_origin.source_session)
        record.employee_id='foreign';s.manager.session_store.save(record)
    elif change=='identity_corrupt':
        s.manager.assistant_access.store.path.write_bytes(b'not sqlite')
    else:
        s.manager.employees.create({'id':s.identity['id'],'name':'collision','persona':'cowork'})
    async def go():
        with pytest.raises((ValueError,OSError)):
            start(s,out)
    asyncio.run(go())
    # Creating the flock after otherwise valid admission can add a lock leaf; no project/marker bytes change.
    after=snapshot(s.manager.project_service().store.root)
    assert all(after[k]==v for k,v in before.items())
    assert not s.provider.calls and not s.manager._engines and not s.manager.assistant_project_runtime.jobs


@pytest.mark.parametrize('when',['immediate','provider','approval'])
@pytest.mark.parametrize('action',['stop','logout','switch_back'])
def test_stop_and_revoke_own_attempt_no_late_side_effect(setup,when,action):
    s=setup;out=admit(s)
    if when=='provider':s.provider.block=True
    if when=='approval':
        s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('write','write_file',{'path':'forbidden.txt','content':'late'})]),AssistantTurn(text='late result')]
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        received=[]
        s.manager.register_session_client(run.session_id,lambda msg: _capture(received,msg))
        item=None
        if when=='provider':await until(s.provider.entered.is_set)
        if when=='approval':item=await until(lambda:next(iter(s.manager.inbox.pending(run.session_id)),None))
        calls=s.provider.calls
        if action=='stop':
            await s.manager.stop_assistant_project_task(s.ctx,out['project_id'],out['task_id'])
        else:
            s.current['signed_in']=False;s.manager.assistant_access.invalidate()
            if action=='switch_back':
                s.current['signed_in']=True
                s.ctx=s.manager.assistant_access.context_for('account-a')
            await asyncio.gather(job,return_exceptions=True)
        s.provider.release.set()
        await asyncio.sleep(.02)  # Observe the blocked provider's late completion, never used for product ordering.
        assert s.provider.calls==calls
        assert not any('late result' in str(event) for event in received)
        assert not s.manager._engines and not s.manager.assistant_project_runtime.jobs
        assert not s.manager.is_running(run.session_id) and not s.manager.is_running(out['project_id']+'#'+run.member_id)
        if item:
            with pytest.raises(ValueError),scope(s):
                await s.manager.resolve_inbox(item.id,'allow',via='in_app')
        assert not (Path(run.fixed['workspace'])/'forbidden.txt').exists()
        return run
    run=asyncio.run(go())
    if not s.current['signed_in']:
        s.current['signed_in']=True;s.ctx=s.manager.assistant_access.context_for('account-a')
    p=project(s,out)
    assert p.tasks[0].status=='interrupted' and p.tasks[0].runs[0]['session_id']==run.session_id
    assert not p.artifacts and not s.hub.frames
    assert (s.provider.calls==0) if when=='immediate' else s.provider.calls==1


async def _capture(items,message):
    items.append(message)


def test_concurrent_start_old_permit_and_cancelled_stop_caller(setup):
    s=setup;out=admit(s);s.provider.block=True
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        with pytest.raises(ProjectError):start(s,out)
        await until(s.provider.entered.is_set)
        stop=asyncio.create_task(s.manager.stop_assistant_project_task(s.ctx,out['project_id'],out['task_id']))
        await asyncio.sleep(0)
        stop.cancel()
        await asyncio.gather(stop,job,return_exceptions=True)
        assert run.released and not run.held_sessions
        with pytest.raises(ProjectError):s.manager.assistant_project_runtime.check(run)
        with pytest.raises(ProjectError):s.manager.get_engine(run.session_id,_project_permit=run)
        with pytest.raises(ProjectError):start(s,out)
        s.provider.release.set()
    asyncio.run(go())
    assert project(s,out).tasks[0].status=='interrupted' and s.provider.calls==1


def test_fake_or_wrong_cached_attempt_and_foreign_reads(setup):
    from coworker.sessions import SessionRecord
    s=setup;out=admit(s)
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        fake=out['project_id']+'#fake#fake#fake'
        s.manager.session_store.save(SessionRecord(session_id=fake,workspace=run.fixed['workspace'],model='synthetic',mode='default'))
        s.manager._engines[fake]=object()
        with scope(s):
            assert not s.manager.assistant_access.visible(fake)
            with pytest.raises(ProjectError):s.manager.get_engine(fake,_project_permit=run)
            with pytest.raises(ProjectError):s.manager.get_engine(run.session_id)
        s.manager._engines.pop(fake)
        s.manager._engines[run.session_id]=object()
        with pytest.raises(ProjectError):s.manager.get_engine(run.session_id,_project_permit=run)
        s.manager._engines.pop(run.session_id)
        result=await job
        assert result['ok']
        return result
    result=asyncio.run(go())
    assert s.provider.calls==1
    s.current['user_id']='account-b';s.ctx=s.manager.assistant_access.context_for('account-b')
    with scope(s):
        assert not s.manager.assistant_access.visible(result['session_id'])
        assert not s.manager.project_detail(out['project_id'])['ok']


def test_pending_approval_is_local_even_direct_transport_retry(setup):
    from coworker.transports import ChannelAdapter
    from coworker.inbox_transport import TransportRoute
    s=setup;out=admit(s)
    s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('ask','ask_user',{'question':'请确认范围'})])]
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        item=await until(lambda:next(iter(s.manager.inbox.pending(run.session_id)),None))
        assert not s.manager._inbox_device_routes(item)
        assert not s.manager._inbox_route_gate(TransportRoute(channel='slack',target='any'),item)[0]
        assert not s.manager._inbox_route_gate(TransportRoute(channel='mobile',target=s.paired[0][0]),item)[0]
        await s.manager.inbox_transport.deliver(item,force=True)
        assert not s.hub.frames
        with scope(s):
            with pytest.raises(ProjectError):await s.manager.resolve_inbox(item.id,'yes',via='slack')
            await s.manager.stop_assistant_project_task(s.ctx,out['project_id'],out['task_id'])
        await asyncio.gather(job,return_exceptions=True)
    asyncio.run(go())


def test_reopen_running_marks_interrupted_queued_unchanged_no_provider(setup):
    s=setup;out=admit(s)
    queued=admit(s,request_id='another-queued-request')
    store=s.manager.project_service().store
    queued_bytes=store.path_for(queued['project_id']).read_bytes()
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        # Capture the durable pre-provider crash state; no second process is launched.
        crash=store.path_for(out['project_id']).read_bytes()
        job.cancel();await asyncio.gather(job,return_exceptions=True)
        return crash,run
    crash,run=asyncio.run(go())
    store.path_for(out['project_id']).write_bytes(crash)
    s.manager=SessionManager(data_dir=s.manager.data_dir,provider=s.provider,model='synthetic')
    s.ctx=s.manager.assistant_access.context_for('account-a')
    assert project(s,out).tasks[0].status=='interrupted'
    assert store.path_for(queued['project_id']).read_bytes()==queued_bytes
    assert not s.provider.calls and not s.manager.assistant_project_runtime.jobs
    with pytest.raises(ProjectError):s.manager.assistant_project_runtime.check(run)


@pytest.mark.parametrize('stage',['claim','report'])
def test_write_failure_never_returns_a_runnable_unowned_task(setup,monkeypatch,stage):
    s=setup;out=admit(s);store=s.manager.project_service().store
    original=store.save
    def save(project):
        status=project.tasks[0].status if project.tasks else ''
        if status==('running' if stage=='claim' else 'reported'):raise OSError('synthetic write failure')
        return original(project)
    monkeypatch.setattr(store,'save',save)
    async def go():
        if stage=='claim':
            with pytest.raises(OSError):start(s,out)
        else:
            result=await start(s,out)
            assert not result['ok']
    asyncio.run(go())
    assert project(s,out).tasks[0].status==('queued' if stage=='claim' else 'interrupted')
    assert not s.manager._engines and not s.manager.assistant_project_runtime.jobs
    assert s.provider.calls==(0 if stage=='claim' else 1)


def test_no_shared_growth_or_new_execution_tools(setup,monkeypatch):
    s=setup;out=admit(s)
    for name in ('_maybe_autotitle','_commit_personal_memory','_maybe_reflect','_maybe_curate_skills'):
        monkeypatch.setattr(s.manager,name,lambda *a:pytest.fail('shared growth invoked'))
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        engine=s.manager.get_engine(run.session_id,agent='cowork',workspace=run.fixed['workspace'],_project_permit=run)
        assert not {'create_goal','spawn_subagent','schedule_task','subscribe_channel'} & set(engine.registry.names())
        s.manager.assistant_access.refresh()  # same subject refresh must preserve the run
        return await job
    assert asyncio.run(go())['ok']


def test_revoke_after_approval_before_real_worker_has_zero_tool_calls(setup,monkeypatch):
    import threading
    from coworker.engine import TurnEngine
    s=setup;out=admit(s);entered=threading.Event();release=threading.Event();calls=[]
    original=TurnEngine._execute_sync
    def paused(engine,call):
        entered.set();assert release.wait(5)
        return original(engine,call)
    monkeypatch.setattr(TurnEngine,'_execute_sync',paused)
    s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('write','write_file',{'path':'late-forbidden','content':'bad'})])]
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        item=await until(lambda:next(iter(s.manager.inbox.pending(run.session_id)),None))
        engine=s.manager._engines[run.session_id];execute=engine.registry.execute
        def counted(*a,**kw):calls.append(a);return execute(*a,**kw)
        engine.registry.execute=counted
        with scope(s):await s.manager.resolve_inbox(item.id,'allow',via='in_app')
        await until(entered.is_set)
        s.manager.assistant_access.invalidate();release.set()
        await asyncio.gather(job,return_exceptions=True)
        assert not calls and not (Path(run.fixed['workspace'])/'late-forbidden').exists()
        assert s.provider.calls==1
    try:asyncio.run(go())
    finally:release.set()


def test_invalid_old_provider_and_stream_compaction_never_called(setup):
    from coworker import compaction
    s=setup;out=admit(s)
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        guarded=s.manager.assistant_project_runtime.provider(run)
        s.manager.assistant_access.invalidate()
        with pytest.raises(ValueError):guarded.complete(model='synthetic',messages=[])
        with pytest.raises(ValueError):list(guarded.stream(model='synthetic',messages=[]))
        try:
            compaction.build_state([{'role':'user','content':'x '*4000}],provider=guarded,model='synthetic',keep_tokens=1,prior=None)
        except Exception:pass
        await asyncio.gather(job,return_exceptions=True)
    asyncio.run(go())
    assert not s.provider.calls


def test_owned_scope_cannot_reassign_or_write_after_completion(setup):
    from dataclasses import replace
    s=setup;out=admit(s);store=s.manager.project_service().store
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        with s.manager.assistant_project_runtime.scope(run):
            p=store.get(out['project_id']);p.workspace='/tmp/foreign'
            with pytest.raises(ProjectError):store.save(p)
        with scope(s):
            p=store.get(out['project_id'])
            p.tasks[0].status='interrupted';p.tasks[0].runs[0]['status']='interrupted'
            with pytest.raises(ProjectError):store.save(p)
        result=await job
        with pytest.raises(ProjectError):
            with s.manager.assistant_project_runtime.scope(run,settling=True):pass
        assert store._execution.get() is None
        return result
    assert asyncio.run(go())['ok']


def test_shutdown_drains_run_and_does_not_clear_foreign_member_lock(setup):
    s=setup;out=admit(s);p=project(s,out);member=out['project_id']+'#'+p.tasks[0].assignee
    async def go():
        assert s.manager.try_mark_running(member)
        with pytest.raises(ProjectError):start(s,out)
        assert s.manager.is_running(member)
        s.manager.mark_idle(member)
        job=start(s,out)
        await s.manager.assistant_project_runtime.close()
        await asyncio.gather(job,return_exceptions=True)
        assert not s.manager.assistant_project_runtime.jobs and not s.manager.is_running(member)
    asyncio.run(go())
    assert not s.provider.calls and project(s,out).tasks[0].status=='interrupted'


def test_completed_owner_reads_survive_rename_and_restart_ordinary_jsonl_unchanged(setup):
    from test_assistant_phone_contact import client
    from coworker.sessions import SessionRecord
    s=setup;out=admit(s);m=s.manager
    old=m.project_service().start_project('unchanged ordinary project')
    m.session_store.save(SessionRecord(session_id='ordinary-saved',workspace=str(m.data_dir),model='synthetic',mode='default',messages=[{'role':'user','content':'ordinary original'}]))
    files=[m.project_service().store.path_for(old.id),m.session_store._file('ordinary-saved')]
    before={p:p.read_bytes() for p in files}
    async def go():return await start(s,out)
    result=asyncio.run(go());sid=result['session_id']
    m.assistant_access.store.save('account-a','改名保持监督身份',rename=True,identity_id=s.identity['id'])
    s.manager=SessionManager(data_dir=m.data_dir,provider=s.provider,model='synthetic')
    s.ctx=s.manager.assistant_access.context_for('account-a')
    with scope(s):assert s.manager.assistant_access.visible(sid)
    assert s.provider.calls==1 and not s.manager.assistant_project_runtime.jobs
    assert {p:p.read_bytes() for p in files}==before


def test_project_does_not_load_or_write_process_global_hooks(setup,monkeypatch):
    from coworker import hooks, engine as engine_module
    import coworker.agent as agent_module
    s=setup;out=admit(s);workspace=Path(project(s,out).workspace)
    shared=hooks.HookRegistry()
    monkeypatch.setattr(hooks,'registry',shared)
    monkeypatch.setattr(engine_module,'_hook_registry',shared)
    rule={'hook_point':'pre_tool_call','name':'project-private-rule','when':{'tool':'write_file'},'action':'block','reason':'must not become global'}
    (workspace/'.coworker').mkdir(exist_ok=True)
    hookfile=workspace/'.coworker'/'hooks.json';hookfile.write_text(json.dumps([rule]))
    before=snapshot(workspace)
    async def go():return await start(s,out)
    result=asyncio.run(go())
    assert result['ok']
    assert shared._rules=={} and shared.audit_workspace() is None
    assert not (workspace/'.coworker'/hooks.DEFAULT_AUDIT_FILE).exists()
    assert hookfile.read_bytes()==before['.coworker/hooks.json']


def test_existing_http_approval_reads_and_generic_writes_ws_fail_closed(setup):
    import httpx
    from urllib.parse import quote
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from coworker.server import create_app
    s=setup;out=admit(s)
    s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('w','write_file',{'path':'http-approved','content':'ok'})]),AssistantTurn(text='http finished')]
    async def go():
        app=create_app(s.manager)
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        item=await until(lambda:next(iter(s.manager.inbox.pending(run.session_id)),None))
        path='/v1/sessions/'+quote(run.session_id,safe='')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://127.0.0.1',headers={'X-Assistant-Context':s.ctx}) as c:
            assert (await c.get(path+'/messages')).status_code==200
            assert (await c.get('/v1/inbox')).status_code==200
            response=await c.post(path+'/unattended',json={'unattended':True})
            assert response.status_code==403,response.text
            assert not s.manager.unattended.is_unattended(run.session_id)
            assert (await c.delete(path)).status_code==403
            assert s.manager.session_store.load(run.session_id) is not None
            other=await c.post('/v1/inbox/'+item.id+'/resolve',json={'resolution':'allow'},headers={'X-Assistant-Context':'wrong'})
            assert other.status_code==403 and item.state=='pending'
            accepted=await c.post('/v1/inbox/'+item.id+'/resolve',json={'resolution':'allow'})
            assert accepted.status_code==200 and accepted.json()['ok'],accepted.text
            result=await job
            assert result['ok']
            stale=await c.post('/v1/inbox/'+item.id+'/resolve',json={'resolution':'allow'})
            assert stale.status_code==409 and not stale.json()['ok']
            s.current['user_id']='account-b';s.manager.assistant_access.refresh()
            assert (await c.get(path+'/messages')).status_code==403
            rows=await c.get('/v1/sessions')
            assert run.session_id not in rows.text
        with TestClient(app).websocket_connect('/ws/session/'+quote(run.session_id,safe='')) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:ws.receive_json()
            assert exc.value.code==1008
        assert s.provider.calls==2 and not s.hub.frames
    asyncio.run(go())


def test_artifact_body_guard_rechecks_after_headers(setup,tmp_path):
    from coworker.server.app import ArtifactFileResponse
    from coworker.super_assistant import AssistantIdentityError
    s=setup;out=admit(s)
    async def go():return await start(s,out)
    result=asyncio.run(go());sid=result['session_id'];f=tmp_path/'large-artifact';f.write_bytes(b'x'*140000)
    lease=s.manager.assistant_access.authenticate(s.ctx)
    sent=[]
    async def send(msg):
        sent.append(msg)
        if msg['type']=='http.response.start':
            s.manager.assistant_access.invalidate()
            s.manager.assistant_access.context_for('account-a')
    async def receive():
        await asyncio.Event().wait()
        return {'type':'http.disconnect'}
    async def stream():
        await ArtifactFileResponse(f)({'type':'http','method':'GET','headers':[],
            'assistant_guard':lambda:s.manager.assistant_access.check(sid,lease)},receive,send)
    with pytest.raises(AssistantIdentityError):asyncio.run(stream())
    assert not any(m.get('body') for m in sent)


def test_account_changed_during_settlement_cannot_return_private_result(setup,monkeypatch):
    s=setup;out=admit(s);runtime=s.manager.assistant_project_runtime
    finish=runtime.finish
    def finalizer(run):
        finish(run)
        if s.manager.assistant_access.live(run.lease):
            s.manager.assistant_access.invalidate()
            s.manager.assistant_access.context_for('account-a')
    monkeypatch.setattr(runtime,'finish',finalizer)
    async def go():return await start(s,out)
    result=asyncio.run(go())
    assert result=={'ok':False,'error':'assistant_project_authority_changed'}
    s.ctx=s.manager.assistant_access.context_for('account-a')
    assert project(s,out).tasks[0].status=='reported'


def test_project_tools_do_not_consume_other_workspaces_shared_hooks(setup,tmp_path,monkeypatch):
    from coworker import hooks, engine as engine_module
    s=setup;out=admit(s);foreign=tmp_path/'foreign';foreign.mkdir()
    shared=hooks.HookRegistry();shared.bind_workspace(foreign)
    shared.register({'hook_point':'pre_tool_call','name':'foreign-rule','when':{'tool':'write_file'},'action':'block','reason':'foreign'})
    monkeypatch.setattr(hooks,'registry',shared);monkeypatch.setattr(engine_module,'_hook_registry',shared)
    before=snapshot(foreign)
    s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('w','write_file',{'path':'own-file','content':'own result'})]),AssistantTurn(text='finished')]
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        item=await until(lambda:next(iter(s.manager.inbox.pending(run.session_id)),None))
        with scope(s):await s.manager.resolve_inbox(item.id,'allow',via='in-app')
        result=await job
        assert result['ok'] and (Path(run.fixed['workspace'])/'own-file').read_text()=='own result'
    asyncio.run(go())
    assert snapshot(foreign)==before and shared.audit_workspace()==str(foreign)


def test_real_owned_runtime_payload_matches_versioned_schema(setup):
    import importlib.util
    s=setup;out=admit(s)
    path=Path(__file__).resolve().parents[2]/'scripts'/'check_project_contract.py'
    spec=importlib.util.spec_from_file_location('owned_project_schema_check',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    schema=json.loads(module.SCHEMA_PATH.read_text())
    async def go():
        job=start(s,out)
        module.validate(project(s,out).storage_dict(),schema)
        result=await job
        assert result['ok']
    asyncio.run(go())
    module.validate(project(s,out).storage_dict(),schema)


def test_inbox_write_failure_cannot_keep_old_permit_or_execution_lock(setup,monkeypatch):
    s=setup;out=admit(s)
    def fail(*a):raise OSError('synthetic Inbox write failed')
    monkeypatch.setattr(s.manager.inbox,'resolve_session',fail)
    async def go():
        job=start(s,out);run=s.manager.assistant_project_runtime.jobs[out['project_id']]
        await s.manager.stop_assistant_project_task(s.ctx,out['project_id'],out['task_id'])
        await asyncio.gather(job,return_exceptions=True)
        assert run.released and not run.held_sessions and not s.manager.assistant_project_runtime.jobs
        with s.manager.project_service().store.execution_lock(out['project_id']):pass
        with pytest.raises(ProjectError):s.manager.assistant_project_runtime.check(run)
    asyncio.run(go())
    assert not s.provider.calls and project(s,out).tasks[0].status=='interrupted'


# WF-41 (读码于 bfe9dc0b): the project page renders `run.reason`, but that field is only written when
# an attempt ENDS (`finish_execution`) — a running attempt showed an empty row while WF-39's digest sat
# on the assistant projection only. This drives a REAL admitted attempt, holds it inside the provider,
# feeds the runtime one failed tool event through its own entry point, and asks the project payload.
def test_a_running_attempt_shows_what_failed_on_the_project_page(setup):
    from coworker.events import Event, EventType
    s = setup; out = admit(s)
    s.provider.block = True
    async def go():
        job = start(s, out)
        await until(s.provider.entered.is_set)                    # the attempt is running now
        runtime = s.manager.assistant_project_runtime
        run = runtime.jobs[out['project_id']]
        runtime.observe_event(run, Event(EventType.TOOL_FINISHED, {
            'tool_call_id': 'wf41', 'name': 'read_file', 'status': 'error',
            'result_preview': json.dumps({'error': 'no such file: 计划.md'}, ensure_ascii=False)}))
        with scope(s):   # 保护项目的读取要带助手租约（与本文件其它读取同一写法）
            attempt = s.manager.project_detail(out['project_id'])['project']['tasks'][0]['runs'][-1]
        assert attempt.get('live_failures'), attempt               # ← 旧实现这一格是空的（红）
        assert attempt['live_failures'][0]['name'] == 'read_file'
        assert attempt['live_failures'][0]['reason'], attempt      # 工具自己的原因，不是编的
        assert not attempt.get('reason'), attempt                  # 还没结束 ⇒ 结束原因那格仍空
        s.provider.release.set()
        await asyncio.gather(job, return_exceptions=True)
    asyncio.run(go())
