"""Existing HTTP read models route actual assistant-owned tasks, never payload hints."""
import asyncio

import httpx
import pytest

from coworker.providers import AssistantTurn, ToolCall
from coworker.server import create_app
from coworker.sessions import SessionRecord
from coworker.tasks import task_item_id
from test_assistant_runtime import setup, until
from test_assistant_phone_contact import client, device, payload


def test_http_approval_question_result_original_task_reads_only(setup):
    s = setup
    s.provider.turns = [
        AssistantTurn(tool_calls=[ToolCall('w', 'write_file', {'path': 'proof.txt', 'content': 'proof'})]),
        AssistantTurn(tool_calls=[ToolCall('q', 'ask_user', {'question': '继续哪一版？'})]),
        AssistantTurn(text='保留确认版，合成完成'),
    ]
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s.manager)), base_url='http://127.0.0.1', headers={'X-Assistant-Context': s.ctx}) as c:
            d = (await c.get('/v1/super-assistant/devices')).json()['devices'][0]
            p = payload(d)
            created = await c.post('/v1/super-assistant/tasks', json=p)
            assert created.status_code == 200
            for kind, answer, expected_calls in [('approval', 'allow', 1), ('question', '确认版', 2)]:
                item = await until(lambda: next((i for i in s.manager.inbox.list() if i.kind == kind and i.state == 'pending'), None))
                # Forged payload does not determine navigation identity or destination.
                item.data.update(task_id='tffffffffffff', assistant_name='伪造', recipient_name='另一手机')
                before = s.provider.calls
                for _ in range(2):
                    rows = (await c.get('/v1/inbox', params={'state': 'pending'})).json()['items']
                    row = next(i for i in rows if i['id'] == item.id)
                    assert row['session_navigation'] == 'task'
                    assert row['assistant_task'] == dict(task_id=p['task_id'], assistant_name='向北', source='desktop', recipient_name=d['display_name'])
                    tasks = (await c.get('/v1/tasks')).json()['tasks']
                    task = next(t for t in tasks if t['task_id'] == p['task_id'])
                    assert task['assistant_task'] == row['assistant_task'] and task['inbox_item_id'] == item.id
                    assert not any(k in row['assistant_task'] for k in ('subject', 'grant_id', 'pairing_fingerprint', 'context', 'assistant_id'))
                assert s.provider.calls == before == expected_calls
                response = await c.post(f'/v1/inbox/{item.id}/resolve', json={'resolution': answer})
                assert response.status_code == 200 and response.json()['ok']
                resolved = next(i for i in (await c.get('/v1/inbox')).json()['items'] if i['id'] == item.id)
                assert resolved['state'] == 'resolved' and resolved['resolution'] == answer
                assert resolved['assistant_task']['task_id'] == p['task_id']
            await until(lambda: not s.manager.assistant_runtime.jobs)
            rows = (await c.get('/v1/tasks')).json()['tasks']
            row = next(t for t in rows if t['task_id'] == p['task_id'])
            assert row['state'] == 'answered' and row['inbox_item_id'] == task_item_id(p['task_id'])
            assert s.provider.calls == 3 and row['attempts'] == 1
            refused = await c.post(f'/v1/inbox/{task_item_id(p["task_id"])}/resolve', json={'resolution':'dismiss'})
            assert refused.status_code == 409 and refused.json()['code'] == 'assistant_runtime_unavailable'
            assert s.provider.calls == 3
            assert {f['device_id'] for f in s.hub.frames} == {d['device_id']}
            assert len([f for f in s.hub.frames if f['kind'] == 'inbox_item' and f['item']['item_id'] == task_item_id(p['task_id'])]) == 1
            # Revocation does not erase same-owner history or redirect it elsewhere.
            await c.request('DELETE', f'/v1/super-assistant/devices/{d["device_id"]}/grant', json={'revision': d['revision']})
            s.manager.assistant_access.store.save('account-a', '新名字', rename=True, identity_id=s.identity['id'])
            task = next(t for t in (await c.get('/v1/tasks')).json()['tasks'] if t['task_id'] == p['task_id'])
            assert task['assistant_task']['assistant_name'] == '新名字'
            assert task['assistant_task']['recipient_name'] == d['display_name']
            assert s.provider.calls == 3
            s.current['user_id'] = 'account-b'
            s.manager.assistant_access.store.save('account-b', '另一个名字')
            other_context = s.manager.assistant_access.context_for('account-b')
            for path, key in [('/v1/inbox', 'items'), ('/v1/tasks', 'tasks')]:
                response = await c.get(path, headers={'X-Assistant-Context': other_context})
                assert response.status_code == 200 and response.json()[key] == []
    asyncio.run(go())


@pytest.mark.parametrize('kind', ['ordinary', 'ordinary-assistant'])
def test_fake_payload_does_not_reclassify_chat(setup, kind):
    s = setup
    sid = '__task__ordinary' if kind == 'ordinary' else 'normal-assistant-chat'
    record = SessionRecord(sid, '', 'synthetic', 'auto', agent='cowork', assistant_id=s.identity['id'] if kind == 'ordinary-assistant' else '')
    if record.assistant_id: s.manager.session_store.create_assistant_session(record)
    else: s.manager.session_store.save(record)
    item = s.manager.inbox.add(sid, 'notification', 'ordinary notice', data={'task_id':'tffffffffffff', 'assistant_name':'fake'})
    c = client(s)
    row = next(i for i in c.get('/v1/inbox').json()['items'] if i['id'] == item.id)
    assert 'session_navigation' not in row and 'assistant_task' not in row
    assert row['session_exists'] and s.provider.calls == 0


@pytest.mark.parametrize('damage', ['missing-session', 'wrong-binding', 'missing-task'])
def test_damaged_association_never_falls_back_to_chat(setup, damage):
    s = setup; c = client(s); p = payload(device(c, s))
    task, _ = s.service.admit_desktop(context=s.ctx, **p)
    item = s.manager.inbox.add(task.session_id, 'question', 'private question')
    if damage == 'missing-session':
        s.manager.session_store._conn.execute('DELETE FROM sessions WHERE session_id=?', (task.session_id,))
        s.manager.session_store._conn.commit()
    elif damage == 'wrong-binding':
        s.manager.session_store._conn.execute('UPDATE sessions SET assistant_id=? WHERE session_id=?', ('unknown', task.session_id))
        s.manager.session_store._conn.commit()
    else:
        s.manager.tasks._tasks.pop(task.task_id)
    from coworker.assistant_access import request_lease
    token = request_lease.set(s.manager.assistant_access.authenticate(s.ctx))
    try: assert s.manager.assistant_task_navigation(task.session_id) == {'session_navigation':'unavailable'}
    finally: request_lease.reset(token)
    response = c.get('/v1/inbox')
    assert response.status_code == 200
    rows = [row for row in response.json()['items'] if row['id'] == item.id]
    assert not rows or rows[0]['session_navigation'] == 'unavailable'
    assert s.provider.calls == 0 and not s.manager.assistant_runtime.jobs
