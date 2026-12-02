"""Private project admission through real Manager/stores; no new task execution."""
import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from coworker.projects import ProjectError, ProjectStore
from coworker.server import SessionManager, create_app
from coworker.assistant_access import request_lease
from coworker.super_assistant import AssistantIdentityError
from test_assistant_runtime import setup
from test_assistant_task_awareness import scope
from test_assistant_phone_contact import client


def source(s):
    response = client(s).post('/v1/super-assistant/sessions', json={'context': s.ctx})
    assert response.status_code == 200, response.text
    return response.json()['session_id']


def args(s, sid, **changes):
    result = dict(context=s.ctx, source_session=sid, request_id='request-project-001',
                  title='专属课程项目', instructions='写一份准确的课程讲稿', role_title='讲稿研究员',
                  domain='讲稿', criteria=['包含来源说明'])
    result.update(changes)
    return result


def admit(s, sid=None, **changes):
    return s.manager.admit_assistant_project_task(**args(s, sid or source(s), **changes))


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_real_admit_retry_rename_reopen_queued_and_no_execution(setup):
    from coworker.tasks import new_task_id
    s=setup; m=s.manager; sid=source(s)
    m.employees.create({'id':'shared-writer','name':'旧常驻员工','persona':'cowork','role':'specialist','domain':'讲稿'})
    m.tasks.accept(task_id=new_task_id(),text='旧普通派活',device_id='',source='desktop')
    record=m.session_store.load(sid)
    record.messages=[{'role':'user','content':'准入前已有的真实持久消息'}]
    m.session_store.save(record)
    m.inbox.add_notification(sid,'旧待处理通知',body='仍需保留的原内容')
    old=m.project_service().start_project('旧普通项目')
    m.project_service().dispatch(old.id,frm='user',to=old.coordinator_agent_id,title='旧项目任务')
    guarded = [m.employees.path,m.tasks.path,m.inbox.path,m.mobile_relay.path,m.session_store._file(sid),
               m.project_service().store.path_for(old.id)]
    protected = {p: p.read_bytes() if p.exists() else None for p in guarded}
    out=admit(s,sid)
    assert out['ok'] and out['created'] and out['state']=='queued' and not out['execution_enabled']
    assert not m._engines and not m.assistant_runtime.jobs and s.provider.calls==0 and not s.hub.frames
    store=m.project_service().store
    with scope(s):
        p=store.get(out['project_id'])
        assert p.assistant_origin.source_session==sid
        assert p.assistant_origin.assistant_id==s.identity['id']
        assert p.assistant_origin.owner_subject=='account-a'
        assert p.coordinator_agent_id!=s.identity['id']
        assert len(p.tasks)==1 and p.tasks[0].status=='queued'
        assert all(not a.resident_ref for a in p.agents)
        assert not p.memories and not p.skill_versions and not p.artifacts
        assert 'assistant_origin' not in p.to_dict()
        assert 'assistant_request_id' not in p.tasks[0].to_dict()
    before=snapshot(store.root)
    again=admit(s,sid)
    assert again==dict(out,created=False)
    assert snapshot(store.root)==before
    m.assistant_access.store.save('account-a','新名字',rename=True,identity_id=s.identity['id'])
    assert admit(s,sid)==again
    s.manager=SessionManager(data_dir=m.data_dir,provider=s.provider,model='synthetic')
    s.ctx=s.manager.assistant_access.context_for('account-a')
    assert admit(s,sid)==again
    assert not s.manager._engines and s.provider.calls==0 and not s.hub.frames
    after=snapshot(store.root)
    assert {p:after[p] for p in before}==before
    # Existing ordinary-project restart recovery opens its persistent flock file;
    # it does not mutate the old project/task or run the new assistant project.
    assert set(after)-set(before) <= {f'.{old.id}.run.lock'}
    assert {p: p.read_bytes() if p.exists() else None for p in guarded}==protected


def test_no_resident_match_or_experience_read(setup,monkeypatch):
    s=setup
    service=s.manager.project_service()
    monkeypatch.setattr(service,'_match_resident',lambda **kw: pytest.fail('shared roster queried'))
    monkeypatch.setattr(service,'execution_context',lambda *a: pytest.fail('experience queried'))
    assert admit(s)['ok']


@pytest.mark.parametrize('change',[{'instructions':'different'}, {'role_title':'different'}, {'criteria':['different']}])
def test_request_conflict_preserves_original(setup,change):
    s=setup; sid=source(s); admit(s,sid)
    store=s.manager.project_service().store; before=snapshot(store.root)
    with pytest.raises(ProjectError,match='conflict'):
        admit(s,sid,**change)
    assert snapshot(store.root)==before and s.provider.calls==0


def test_concurrent_retry_only_one_project_and_task(setup):
    s=setup; sid=source(s)
    with ThreadPoolExecutor(4) as pool:
        results=list(pool.map(lambda _:admit(s,sid),range(4)))
    assert sum(r['created'] for r in results)==1
    assert len({r['project_id'] for r in results})==1
    with scope(s):
        ps=s.manager.project_service().store.list()
        assert len(ps)==1 and len(ps[0].tasks)==1
    assert s.provider.calls==0


def test_old_project_id_collision_not_adopted(setup):
    s=setup; sid=source(s); service=s.manager.project_service()
    pid='p'+hashlib.sha256(b'request-project-001').hexdigest()[:12]
    old=service.start_project('旧普通项目',_project_id=pid,owner='account-a')
    before=snapshot(service.store.root)
    with pytest.raises(ProjectError,match='conflict'):
        admit(s,sid)
    assert snapshot(service.store.root)==before
    assert old.assistant_origin is None


def test_cross_account_old_context_and_source_refused(setup):
    s=setup; sid=source(s); out=admit(s,sid); old=s.ctx
    before=snapshot(s.manager.project_service().store.root)
    s.current['user_id']='account-b'
    s.manager.assistant_access.store.save('account-b','乙')
    s.ctx=s.manager.assistant_access.context_for('account-b')
    with pytest.raises((ProjectError,AssistantIdentityError)):
        admit(s,sid)
    s.current['user_id']='account-a'
    s.ctx=s.manager.assistant_access.context_for('account-a')
    with pytest.raises(AssistantIdentityError):
        admit(s,sid,context=old)
    assert admit(s,sid)['project_id']==out['project_id']
    assert snapshot(s.manager.project_service().store.root)==before
    assert s.provider.calls==0


def test_ordinary_internal_and_unattended_sources_refused(setup):
    from coworker.sessions import SessionRecord
    from test_assistant_tasks import frame
    s=setup; sid=source(s)
    s.manager.session_store.save(SessionRecord(session_id='ordinary',workspace=str(s.manager.data_dir),model='synthetic',mode='default'))
    internal,_=s.service.admit(frame(s))
    for candidate in ('ordinary',internal.session_id):
        with pytest.raises((ProjectError,AssistantIdentityError)):
            admit(s,candidate)
    s.manager.unattended.set(sid,True)
    with pytest.raises(ProjectError,match='attended'):
        admit(s,sid)
    s.manager.unattended.set(sid,False)
    record=s.manager.session_store.load(sid)
    record.employee_id='foreign-professional'
    s.manager.session_store.save(record)
    with pytest.raises(ProjectError,match='attended'):
        admit(s,sid)
    assert not s.manager.project_service().store.list() and s.provider.calls==0


@pytest.mark.parametrize('mutation',['clear','replace','remove_task','clear_task_binding','alter_task_binding','upgrade_old'])
def test_store_immutable_origins(setup,mutation):
    s=setup; result=admit(s); store=s.manager.project_service().store
    with scope(s):
        project=store.get(result['project_id'])
        if mutation=='upgrade_old':
            old=s.manager.project_service().start_project('旧项目')
            old.assistant_origin=project.assistant_origin; old.assistant_admission='preparing'; project=old
        elif mutation=='clear': project.assistant_origin=None; project.assistant_admission=''; project.tasks=[]
        elif mutation=='replace': project.assistant_origin=replace(project.assistant_origin,owner_subject='account-b')
        elif mutation=='remove_task': project.tasks=[]
        elif mutation=='clear_task_binding': project.tasks[0].assistant_request_id=''
        elif mutation=='alter_task_binding': project.tasks[0].assistant_request_id='another-request'
        before=snapshot(store.root)
        with pytest.raises(ProjectError): store.save(project)
        assert snapshot(store.root)==before


@pytest.mark.parametrize('damage',['remove','null','owner','task','marker'])
def test_cold_damaged_origin_not_downgraded(setup,damage):
    s=setup; out=admit(s); store=s.manager.project_service().store; path=store.path_for(out['project_id'])
    raw=json.loads(path.read_text())
    if damage=='remove': raw.pop('assistant_origin');raw.pop('assistant_admission');raw['tasks'][0].pop('assistant_request_id')
    elif damage=='null':raw['assistant_origin']=None
    elif damage=='owner':raw['assistant_origin']['owner_subject']='account-b'
    elif damage=='task':raw['tasks'][0].pop('assistant_request_id')
    elif damage=='marker':store._origin_path(out['project_id']).unlink()
    path.write_text(json.dumps(raw))
    s.manager=SessionManager(data_dir=s.manager.data_dir,provider=s.provider,model='synthetic')
    s.ctx=s.manager.assistant_access.context_for('account-a')
    with scope(s),pytest.raises(ProjectError):
        s.manager.project_service().store.get(out['project_id'])
    with pytest.raises(ProjectError): s.manager.get_engine(out['project_id']+'#fake#attempt')
    assert s.provider.calls==0 and not s.manager._engines


def test_existing_routes_filtered_and_owner_can_read_not_mutate(setup):
    s=setup; sid=source(s); out=admit(s,sid); pid=out['project_id']; c=client(s)
    old=s.manager.project_service().start_project('普通可见项目')
    routes=[f'/v1/projects/{pid}',f'/v1/projects/{pid}/messages',f'/v1/projects/{pid}/reviews',
            f'/v1/projects/{pid}/battle-map',f'/v1/projects/{pid}/sessions?viewer=owner&contract=1']
    assert c.get(routes[0]).json()['project']['title']=='专属课程项目'
    own=json.dumps(c.get('/v1/projects').json(),ensure_ascii=False)
    assert pid in own and 'account-a' not in own and 'source_session' not in own
    for context in ('','wrong'):
        other=TestClient(create_app(s.manager),headers={'X-Assistant-Context':context})
        for route in routes:
            res=other.get(route)
            assert res.status_code==403 and '专属课程' not in res.text
        listing=other.get('/v1/projects').json()
        assert [p['id'] for p in listing['projects']]==[old.id]
        assert pid not in json.dumps(listing)
        assert pid not in other.get('/v1/needs-you').text
    for suffix,body in [('/tasks/'+out['task_id']+'/run',{}),('/tasks/'+out['task_id']+'/retry',{}),
                        ('/sessions',{'agent_id':'fake','viewer':'owner','contract':'1'}),('/feedback',{})]:
        r=c.post('/v1/projects/'+pid+suffix,json=body)
        assert r.status_code==403 and not r.json()['ok']
    assert s.provider.calls==0 and not s.manager._engines


def test_generic_run_fake_attempt_cache_and_service_side_effects_refused(setup):
    s=setup; out=admit(s); m=s.manager; store=m.project_service().store
    sid=out['project_id']+'#j-fake#'+out['task_id']+'#attempt'
    m._engines[sid]=SimpleNamespace(assistant_id='')
    before=snapshot(store.root)
    with scope(s):
        result=asyncio.run(m.run_project_task(out['project_id'],out['task_id']))
        assert not result['ok'] and result['error']=='assistant_project_execution_not_enabled'
        with pytest.raises(ProjectError):m.get_engine(sid)
        with pytest.raises(ProjectError):m.project_service().run_in_isolation(out['project_id'],out['task_id'],['true'])
    assert snapshot(store.root)==before and s.provider.calls==0
    m._engines.clear()


def test_write_failure_reserves_origin_and_does_not_replay(setup,monkeypatch):
    import coworker.projects.store as module
    s=setup; sid=source(s); real=module._atomic_write
    def fail(path,data):
        if path.name.startswith('p') and path.suffix=='.json': raise OSError('synthetic write failure')
        return real(path,data)
    with monkeypatch.context() as patch:
        patch.setattr(module,'_atomic_write',fail)
        with pytest.raises(OSError):admit(s,sid)
    with pytest.raises(ProjectError):admit(s,sid)
    store=s.manager.project_service().store
    assert len(list(store.root.glob('*.json')))==0
    assert len(list(store.root.glob('.*.assistant-origin')))==1
    assert s.provider.calls==0


def test_late_account_change_before_write_refused(setup,monkeypatch):
    s=setup; sid=source(s); service=s.manager.project_service(); real=service.plan_roles
    def switch(*a,**kw):
        s.current['user_id']='account-b';s.manager.assistant_access.refresh()
        return real(*a,**kw)
    monkeypatch.setattr(service,'plan_roles',switch)
    with pytest.raises((ProjectError,AssistantIdentityError)):admit(s,sid)
    raw=json.loads(next(service.store.root.glob('p*.json')).read_text())
    assert raw['assistant_origin']['owner_subject']=='account-a'
    assert raw['assistant_admission']=='preparing' and raw['tasks']==[]
    assert s.provider.calls==0


def test_plan_reference_cannot_reclassify_or_mutate_project(setup):
    s=setup; out=admit(s); m=s.manager; pb=m.playbook_service()
    plan=pb.draft('制作课程讲稿与课件',workspace=str(m.data_dir),owner='account-a')
    plan.project_id=out['project_id'];plan.status='confirmed';pb.plans.save(plan)
    before=snapshot(m.data_dir/'projects')
    for route in ('confirm','apply'):
        r=client(s).post(f'/v1/projects/plans/{plan.id}/{route}',json={}).json()
        assert not r['ok'] and '专属课程' not in json.dumps(r,ensure_ascii=False)
    assert snapshot(m.data_dir/'projects')==before and s.provider.calls==0


def test_owner_all_read_projections_and_default_store_denial(setup):
    from coworker.projects.session import SESSION_CONTRACT
    s=setup; result=admit(s); pid=result['project_id']; c=client(s)
    for suffix in ('','/messages','/reviews','/battle-map',f'/sessions?viewer=owner&contract={SESSION_CONTRACT}'):
        r=c.get('/v1/projects/'+pid+suffix)
        assert r.status_code==200 and r.json().get('ok',True),r.text
        assert 'owner_subject' not in r.text and 'request_digest' not in r.text
        if not suffix:
            assert r.json()['assistant_managed'] is True
    with pytest.raises(ProjectError,match='unavailable'):
        ProjectStore(s.manager.data_dir/'projects').get(pid)
    assert ProjectStore(s.manager.data_dir/'projects').list()==[]


def test_cold_read_store_preserves_owner_authorization_without_recovery(setup):
    s = setup
    result = admit(s)
    pid = result['project_id']
    store = s.manager.project_service().store
    before = snapshot(store.root)
    s.manager._project_service = None
    with scope(s):
        assert s.manager._project_store_for_read().get(pid).id == pid
    assert s.manager._project_service is None
    assert snapshot(store.root) == before
    assert s.provider.calls == 0 and not s.manager._engines


def test_list_and_detail_late_account_response_dropped(setup,monkeypatch):
    s=setup; out=admit(s); old=s.ctx
    c=client(s); original=s.manager.project_detail
    def detail(pid):
        result=original(pid)
        assert result['ok']
        s.current['user_id']='account-b'
        s.manager.assistant_access.refresh()
        s.current['user_id']='account-a'
        s.manager.assistant_access.refresh()
        return result
    monkeypatch.setattr(s.manager,'project_detail',detail)
    r=c.get('/v1/projects/'+out['project_id'])
    assert r.status_code==403 and '专属课程' not in r.text
    s.ctx=s.manager.assistant_access.context_for('account-a')
    assert s.ctx!=old
    assert c.get('/v1/projects').json()['projects']==[]
    assert len(client(s).get('/v1/projects').json()['projects'])==1


@pytest.mark.parametrize('corrupt',['identity','employee'])
def test_identity_corruption_or_roster_collision_refuses_without_writes(setup,monkeypatch,corrupt):
    s=setup; sid=source(s); out=admit(s,sid); store=s.manager.project_service().store
    before=snapshot(store.root)
    if corrupt=='identity':s.manager.assistant_access.store.path.write_bytes(b'')
    else:
        original=s.manager.employees.get
        monkeypatch.setattr(s.manager.employees,'get',lambda eid: object() if eid==s.identity['id'] else original(eid))
    with pytest.raises((ProjectError,AssistantIdentityError)):
        admit(s,sid,request_id='different-new-request')
    assert client(s).get('/v1/projects/'+out['project_id']).status_code==403
    assert snapshot(store.root)==before and s.provider.calls==0


def test_partial_admission_failure_keeps_bound_record_no_auto_resume(setup,monkeypatch):
    s=setup; sid=source(s); service=s.manager.project_service()
    with monkeypatch.context() as patch:
        patch.setattr(service,'plan_roles',lambda *a,**k: (_ for _ in ()).throw(OSError('controlled failure')))
        with pytest.raises(OSError):admit(s,sid)
    out=admit(s,sid)
    assert not out['ok'] and not out['created'] and out['state']=='failed'
    with scope(s):
        p=service.store.get(out['project_id'])
        assert p.assistant_origin and not p.tasks and p.checkpoints[-1]['name']=='assistant-admission-incomplete'
    assert not asyncio.run(s.manager.run_project_task(out['project_id'],out['task_id']))['ok']
    assert s.provider.calls==0


def test_legacy_bytes_index_repair_and_current_storage_schema(setup):
    import runpy
    s=setup; service=s.manager.project_service()
    old=service.start_project('旧项目版本')
    path=service.store.path_for(old.id)
    data=json.loads(path.read_text());data['schema_version']=4
    path.write_text(json.dumps(data,ensure_ascii=False))
    old_bytes=path.read_bytes()
    out=admit(s)
    service.store.index_path.write_text('broken index')
    assert path.read_bytes()==old_bytes
    with scope(s):
        assert {p.id for p in service.store.list()}=={old.id,out['project_id']}
        p=service.store.get(out['project_id'])
        contract=runpy.run_path(str(Path(__file__).resolve().parents[2]/'scripts/check_project_contract.py'))
        contract['validate'](json.loads(service.store.path_for(p.id).read_text()),json.loads(contract['SCHEMA_PATH'].read_text()))
    assert path.read_bytes()==old_bytes
    assert [p.id for p in ProjectStore(service.store.root).list()]==[old.id]


def test_forged_attempt_read_routes_and_cached_visibility_are_closed(setup):
    from coworker.sessions import SessionRecord
    from urllib.parse import quote
    s=setup; out=admit(s); pid=out['project_id']; m=s.manager
    sid=pid+'#j-fake#attempt'
    # An old/untrusted record in the namespace must not be treated as an ordinary
    # session, even though this admission itself creates no child conversation.
    m.session_store.save(SessionRecord(session_id=sid,workspace=str(m.data_dir),model='synthetic',mode='default',title='protected attempted child'))
    m._engines[sid]=SimpleNamespace(assistant_id='')
    with scope(s):
        assert not m.assistant_access.visible(sid)
    c=client(s)
    assert c.get('/v1/sessions/'+quote(sid,safe='')+'/messages').status_code==403
    assert sid not in c.get('/v1/sessions').text
    with c.websocket_connect('/ws/session/'+quote(sid,safe='')) as ws:
        assert ws.receive()['code']==1008
    m._engines.clear()
    assert s.provider.calls==0
