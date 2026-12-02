"""Temporary real Manager/runtime/HTTP: aggregate attention without broadening authority."""
import asyncio
from pathlib import Path

import httpx
import pytest

from coworker.assistant_workspace import AssistantWorkspace
from coworker.providers import AssistantTurn, ToolCall
from coworker.server import create_app
from test_assistant_runtime import setup, until
from test_assistant_project_tools import main, invoke, ARGS
from test_assistant_project_admission import source, admit
from test_assistant_task_awareness import scope


def test_current_source_pending_and_navigation_are_real_ownership(setup, monkeypatch):
    s = setup
    sid, engine = main(s)
    historical = source(s)
    events = []
    monkeypatch.setattr(s.manager, 'notify_data_changed', events.append)
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall('write', 'write_file', {'path':'proof.txt','content':'accepted action'})])]
    own = s.manager.inbox.add_notification(sid, '主会话原有事项')
    ordinary = s.manager.get_engine('ordinary', agent='cowork')
    s.manager.save('ordinary', ordinary)
    s.manager.inbox.add('ordinary', 'notification', '普通事项', data={'source_session':sid})

    async def go():
        result = await invoke(s, engine, 'delegate_project_task', ARGS)
        pid = result['project']['project_id']
        run = s.manager.assistant_project_runtime.jobs[pid]
        item = await until(lambda: next(iter(s.manager.inbox.pending(run.session_id)), None))
        # Same account, a different source; its real run must not enter this source's panel.
        s.provider.turns = [AssistantTurn(tool_calls=[ToolCall('other', 'write_file', {'path':'other.txt','content':'other'})])]
        foreign = admit(s, historical, request_id='historical-project-001')
        s.manager.start_assistant_project_task(s.ctx, foreign['project_id'], foreign['task_id'])
        other_run = s.manager.assistant_project_runtime.jobs[foreign['project_id']]
        other_item = await until(lambda: next(iter(s.manager.inbox.pending(other_run.session_id)), None))
        forged = s.manager.inbox.add(pid+'#not-a-durable-run', 'notification', '伪造来源', data={'source_session':sid})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s.manager)), base_url='http://127.0.0.1', headers={'X-Assistant-Context':s.ctx}) as c:
            plain = (await c.get('/v1/inbox', params={'session_id':sid,'state':'pending'})).json()['items']
            assert [i['id'] for i in plain] == [own.id]
            response = await c.get('/v1/inbox', params={'session_id':sid,'state':'pending','include_owned_projects':'true'})
            assert response.status_code == 200, response.text
            rows = response.json()['items']
            assert {i['id'] for i in rows} == {own.id,item.id}
            projected = next(i for i in rows if i['id'] == item.id)
            assert projected['session_navigation'] == 'project'
            assert projected['assistant_project'] == dict(project_id=pid,task_id=run.task_id,project_title=ARGS['title'],task_title=ARGS['title'],member_name=ARGS['role_title'],source_session=sid)
            all_rows = (await c.get('/v1/inbox')).json()['items']
            assert next(i for i in all_rows if i['id'] == item.id)['session_navigation'] == 'project'
            sessions = (await c.get('/v1/sessions')).json()['sessions']
            assert 'ordinary' in {r['session_id'] for r in sessions}
            assert run.session_id not in {r['session_id'] for r in sessions}
            assert other_run.session_id not in {r['session_id'] for r in sessions}
            for wrong in [historical, 'ordinary', run.session_id, '']:
                r = await c.get('/v1/inbox', params={'session_id':wrong,'include_owned_projects':'true'})
                assert r.status_code == 403, r.text
            resolved = await c.post('/v1/inbox/'+item.id+'/resolve',json={'resolution':'allow'})
            assert resolved.status_code == 200 and resolved.json()['ok']
            await until(lambda: pid not in s.manager.assistant_project_runtime.jobs)
            assert (Path(run.fixed['workspace'])/'proof.txt').read_text() == 'accepted action'
            assert own.state == other_item.state == forged.state == 'pending'
            remaining = (await c.get('/v1/inbox',params={'session_id':sid,'include_owned_projects':'true','state':'pending'})).json()['items']
            assert [i['id'] for i in remaining] == [own.id]
            with scope(s):
                await s.manager.stop_assistant_project_task(s.ctx,foreign['project_id'],foreign['task_id'])
            assert (await c.post('/v1/inbox/'+other_item.id+'/resolve',json={'resolution':'allow'})).status_code == 409
        assert events.count('projects') >= 3 and 'inbox' in events
        assert not s.manager.assistant_project_runtime.jobs
        assert ordinary is s.manager._engines['ordinary']
    asyncio.run(go())


def test_replaced_canonical_and_account_cannot_aggregate_old_source(setup):
    s = setup
    sid, _ = main(s)
    from test_assistant_phone_contact import client
    c = client(s)
    with AssistantWorkspace(s.manager.data_dir).connect() as db:
        db.execute('UPDATE conversations SET session_id=?', ('new-source',))
    response = c.get('/v1/inbox',params={'session_id':sid,'include_owned_projects':'true'})
    assert response.status_code == 403
    s.current['user_id'] = 'account-b'
    assert c.get('/v1/inbox',params={'session_id':sid,'include_owned_projects':'true'}).status_code == 403
    assert not s.provider.calls

@pytest.mark.parametrize('change',['canonical','account'])
def test_late_attention_response_cannot_publish_former_source(setup, monkeypatch, change):
    s=setup
    sid,_=main(s)
    from test_assistant_phone_contact import client
    c=client(s)
    original=s.manager.assistant_project_inbox_sessions
    def delayed(source_session):
        value=original(source_session)
        if change=='canonical':
            with AssistantWorkspace(s.manager.data_dir).connect() as db:
                db.execute('UPDATE conversations SET session_id=?',('different',))
        else:
            s.current['user_id']='different-account'
        return value
    monkeypatch.setattr(s.manager,'assistant_project_inbox_sessions',delayed)
    assert c.get('/v1/inbox',params={'session_id':sid,'include_owned_projects':'true'}).status_code==403
    assert not s.provider.calls
