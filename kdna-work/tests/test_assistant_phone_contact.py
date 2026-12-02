"""Real private HTTP/Manager/Store/runtime, synthetic devices and deterministic provider."""
import asyncio
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from coworker.assistant_access import request_lease
from coworker.providers import AssistantTurn, ToolCall
from coworker.server import SessionManager, create_app
from coworker.tasks import new_task_id, task_item_id
from test_assistant_runtime import setup, until
from test_assistant_tasks import frame


def client(s):
    return TestClient(create_app(s.manager), headers={"X-Assistant-Context": s.ctx})


def device(c, s, index=0):
    result = c.get('/v1/super-assistant/devices')
    assert result.status_code == 200, result.text
    return next(d for d in result.json()['devices'] if d['device_id'] == s.paired[index][0])


def payload(d, text='电脑请求，结果给手机', task_id=None):
    return dict(device_id=d['device_id'], revision=d['revision'], task_id=task_id or new_task_id(), text=text)


def test_projection_current_account_only_and_mutation_cas(setup):
    s = setup; c = client(s); d = device(c, s)
    assert set(d) == {'device_id','display_name','platform','state','consent_state','revision'}
    assert d['consent_state'] == 'authorized'
    path = f'/v1/super-assistant/devices/{d["device_id"]}/grant'
    r = c.request('DELETE', path, json={'revision': d['revision']})
    assert r.status_code == 200 and r.json()['device']['consent_state'] == 'revoked'
    assert c.post(path, json={'revision': d['revision']}).status_code == 409
    fresh = device(c, s)
    r = c.post(path, json={'revision': fresh['revision']})
    assert r.status_code == 200 and r.json()['device']['consent_state'] == 'authorized'
    assert c.request('DELETE', path, json={'revision': fresh['revision']}).status_code == 409
    assert c.post(path, json={'revision': d['revision'], 'subject':'account-a'}).status_code == 400
    s.current['user_id'] = 'account-b'
    s.manager.assistant_access.store.save('account-b', '另一助手')
    assert c.get('/v1/super-assistant/devices').status_code == 403
    ctx = s.manager.assistant_access.context_for('account-b')
    other = TestClient(create_app(s.manager), headers={'X-Assistant-Context':ctx})
    assert other.get('/v1/super-assistant/devices').json()['devices'] == []
    assert other.get('/v1/super-assistant/tasks', params={'device_id': d['device_id']}).status_code == 409
    assert s.provider.calls == 0


def test_concurrent_revoke_and_repair_observation_refusal(setup):
    s=setup; c=client(s); d=device(c,s); service=s.manager.assistant_access.device_grants
    def revoke():
        try:
            return service.change_observed(d['device_id'],s.ctx,d['revision'],revoke=True)['consent_state']
        except Exception as exc: return str(exc)
    with ThreadPoolExecutor(2) as pool:
        answers=list(pool.map(lambda _:revoke(),range(2)))
    assert sorted(answers)==['assistant_device_revision_changed','revoked']
    fresh=device(c,s)
    original=s.manager.devices.get(d['device_id'])
    s.manager.devices.register(device_name=original.display_name,device_id=original.device_id,account_id='account-a')
    assert c.post(f'/v1/super-assistant/devices/{d["device_id"]}/grant',json={'revision':fresh['revision']}).status_code==409
    assert s.provider.calls==0


def test_real_http_dispatch_retry_approval_result_origin_once(setup):
    s=setup; s.provider.turns=[AssistantTurn(tool_calls=[ToolCall('w','write_file',{'path':'sample.txt','content':'approved'})]),AssistantTurn(text='已完成受控文件')]
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s.manager)),base_url='http://127.0.0.1',headers={'X-Assistant-Context':s.ctx}) as c:
            d=(await c.get('/v1/super-assistant/devices')).json()['devices'][0]; p=payload(d)
            first=await c.post('/v1/super-assistant/tasks',json=p)
            assert first.status_code==200,first.text
            assert first.json()['created'] and first.json()['task']['source']=='desktop'
            again=await c.post('/v1/super-assistant/tasks',json=p)
            assert not again.json()['created']
            item=await until(lambda:next((i for i in s.manager.inbox.list() if i.kind=='approval'),None))
            listing=(await c.get('/v1/super-assistant/tasks',params={'device_id':d['device_id']})).json()['tasks']
            assert listing[0]['inbox_item_id']==item.id
            token=request_lease.set(s.manager.assistant_access.authenticate(s.ctx))
            try: await s.manager.resolve_inbox(item.id,'allow',via='desktop')
            finally:request_lease.reset(token)
            await until(lambda:s.manager.tasks.get(p['task_id']).state=='answered')
            await until(lambda:p['task_id'] not in s.manager.assistant_runtime.jobs)
            result=(await c.get('/v1/super-assistant/tasks',params={'device_id':d['device_id']})).json()['tasks'][0]
            assert result['result']=='已完成受控文件' and result['inbox_item_id']==task_item_id(p['task_id'])
            assert len([f for f in s.hub.frames if f['kind']=='inbox_item' and f['item']['item_id']==task_item_id(p['task_id'])])==1
            assert {f['device_id'] for f in s.hub.frames}=={d['device_id']}
            assert s.provider.calls==2
            again=await c.post('/v1/super-assistant/tasks',json=p)
            assert not again.json()['created'] and s.provider.calls==2
            assert (await c.get('/v1/super-assistant/tasks',params={'device_id':s.paired[1][0]})).json()['tasks']==[]
    asyncio.run(go())


@pytest.mark.parametrize('case',['source','text','device','grant','identity-field','model'])
def test_dispatch_negatives_no_provider(setup,case):
    s=setup;c=client(s);d=device(c,s);p=payload(d)
    if case=='source': s.service.admit(frame(s,task_id=p['task_id'],text=p['text']))
    elif case in {'text','device','grant'}:
        s.service.admit_desktop(context=s.ctx,**p)
        if case=='text':p['text']='换过的内容'
        if case=='device':p.update(device_id=s.paired[1][0],revision=device(c,s,1)['revision'])
        if case=='grant':
            grants=s.manager.assistant_access.device_grants
            grants.revoke(d['device_id'],s.ctx,s.paired[0][2].id);grants.create(d['device_id'],s.ctx)
            p['revision']=device(c,s)['revision']
    elif case=='identity-field':p['assistant_id']=s.identity['id']
    elif case=='model':s.manager.model=''
    before=s.manager.tasks.path.read_bytes() if s.manager.tasks.path.exists() else b''
    result=c.post('/v1/super-assistant/tasks',json=p)
    if case=='model':
        assert result.status_code==200 and result.json()['task']['state']=='failed'
        assert result.json()['task']['failure_kind']=='assistant_model_unavailable'
    else:
        assert result.status_code in {400,409},result.text
        after=s.manager.tasks.path.read_bytes() if s.manager.tasks.path.exists() else b''
        assert before==after
    assert s.provider.calls==0 and not s.manager.assistant_runtime.jobs


def test_restart_only_local_desktop_window_no_replay(setup):
    s=setup;c=client(s);p=payload(device(c,s))
    desktop,_=s.service.admit_desktop(context=s.ctx,**p)
    mobile,_=s.service.admit(frame(s))
    other=SessionManager(data_dir=s.manager.data_dir,provider=s.provider,model='synthetic')
    assert other.tasks.get(desktop.task_id).state=='failed'
    assert other.tasks.get(desktop.task_id).failure_kind=='assistant_desktop_not_started'
    assert other.tasks.get(mobile.task_id).state=='queued'
    ctx=other.assistant_access.context_for('account-a')
    c=TestClient(create_app(other),headers={'X-Assistant-Context':ctx})
    r=c.post('/v1/super-assistant/tasks',json=p)
    assert r.status_code==200 and not r.json()['created'] and r.json()['task']['state']=='failed'
    assert s.provider.calls==0 and not other.assistant_runtime.jobs


def test_session_write_failure_is_honest_and_not_retried(setup,monkeypatch):
    s=setup;c=client(s);p=payload(device(c,s))
    def fail(*args,**kwargs):raise OSError('synthetic private detail')
    monkeypatch.setattr(s.manager.session_store,'create_assistant_session',fail)
    r=c.post('/v1/super-assistant/tasks',json=p)
    assert r.status_code==409 and 'synthetic private detail' not in r.text
    assert s.manager.tasks.get(p['task_id']).state=='failed'
    assert s.provider.calls==0


def test_damaged_identity_and_grant_write_failures_never_authorize(setup,monkeypatch):
    s=setup;c=client(s);d=device(c,s);grants=s.manager.assistant_access.device_grants
    grants.revoke(d['device_id'],s.ctx,s.paired[0][2].id);d=device(c,s)
    original=grants.path.read_bytes()
    def fail(*args):raise OSError('private synthetic error')
    monkeypatch.setattr(grants,'_write',fail)
    r=c.post(f'/v1/super-assistant/devices/{d["device_id"]}/grant',json={'revision':d['revision']})
    assert r.status_code==409 and 'private synthetic error' not in r.text
    assert grants.path.read_bytes()==original and device(c,s)['consent_state']=='revoked'
    s.manager.employees.create({'id':s.identity['id'],'name':'ordinary','persona':'cowork'})
    assert c.get('/v1/super-assistant/devices').status_code==409
    assert s.provider.calls==0


def test_revoke_during_local_task_blocks_result_and_old_request_rebind(setup):
    s=setup;s.provider.block=True
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s.manager)),base_url='http://127.0.0.1',headers={'X-Assistant-Context':s.ctx}) as c:
            d=(await c.get('/v1/super-assistant/devices')).json()['devices'][0];p=payload(d)
            assert (await c.post('/v1/super-assistant/tasks',json=p)).status_code==200
            await until(s.provider.entered.is_set)
            r=await c.request('DELETE',f'/v1/super-assistant/devices/{d["device_id"]}/grant',json={'revision':d['revision']})
            assert r.status_code==200
            regrant=await c.post(f'/v1/super-assistant/devices/{d["device_id"]}/grant',json={'revision':r.json()['device']['revision']})
            assert regrant.status_code==200
            p['revision']=regrant.json()['device']['revision']
            assert (await c.post('/v1/super-assistant/tasks',json=p)).status_code==409
            s.provider.release.set();await until(lambda:not s.manager.assistant_runtime.jobs)
            assert s.hub.frames==[] and s.manager.tasks.get(p['task_id']).state=='cancelled'
            assert s.provider.calls==1
    asyncio.run(go())


def test_failed_prepare_retry_does_not_create_session_or_execute(setup,monkeypatch):
    s=setup;c=client(s);p=payload(device(c,s));original=s.manager.session_store.create_assistant_session
    monkeypatch.setattr(s.manager.session_store,'create_assistant_session',lambda *_:(_ for _ in ()).throw(OSError('no write')))
    assert c.post('/v1/super-assistant/tasks',json=p).status_code==409
    monkeypatch.setattr(s.manager.session_store,'create_assistant_session',original)
    r=c.post('/v1/super-assistant/tasks',json=p)
    assert r.status_code==200 and not r.json()['created'] and r.json()['task']['state']=='failed'
    assert s.manager.session_store.load(r.json()['task']['session_id']) is None
    assert s.provider.calls==0


@pytest.mark.parametrize('revision',['汉'*64,'x'*64,'',None,10])
def test_bad_revision_is_named_refusal(setup,revision):
    s=setup;c=client(s);did=s.paired[0][0]
    r=c.post(f'/v1/super-assistant/devices/{did}/grant',json={'revision':revision})
    assert r.status_code in {400,409}
    assert set(r.json())=={'ok','code'} and s.provider.calls==0


def test_task_persistence_and_start_failures_do_not_report_running(setup,monkeypatch):
    s=setup;c=client(s);p=payload(device(c,s))
    original=s.manager.tasks._save
    monkeypatch.setattr(s.manager.tasks,'_save',lambda:(_ for _ in ()).throw(OSError('private-error')))
    r=c.post('/v1/super-assistant/tasks',json=p)
    assert r.status_code==409 and 'private-error' not in r.text and not s.manager.assistant_runtime.jobs
    monkeypatch.setattr(s.manager.tasks,'_save',original)
    # A fresh store in its own state tests start failure without repairing failed persistence.
    m=SessionManager(data_dir=s.manager.data_dir,provider=s.provider,model='synthetic')
    ctx=m.assistant_access.context_for('account-a'); c=TestClient(create_app(m),headers={'X-Assistant-Context':ctx})
    d=c.get('/v1/super-assistant/devices').json()['devices'][0]
    monkeypatch.setattr(m,'start_assistant_task',lambda *_:(_ for _ in ()).throw(RuntimeError('private-start')))
    r=c.post('/v1/super-assistant/tasks',json=payload(d))
    assert r.status_code==200 and r.json()['task']['state']=='failed'
    assert r.json()['task']['failure_kind']=='assistant_task_start_failed' and 'private-start' not in r.text
    assert s.provider.calls==0
