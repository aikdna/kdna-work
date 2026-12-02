from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
from coworker import account_wall
from coworker.assistant_workspace import AssistantWorkspace, WorkspaceError
from coworker.server import SessionManager, create_app
from coworker.assistant_access import request_lease


def draft(kind="memory", **extra):
    return dict(kind=kind, title="明确推荐并解释取舍", content="不要只列选项", due_at="", status="active", **extra)


def test_reopen_revisions_tombstones_and_owner_scope(tmp_path):
    store=AssistantWorkspace(tmp_path)
    row=store.save("a",draft())
    assert AssistantWorkspace(tmp_path).entries("a")==[row]
    assert store.entries("b")==[]
    changed=store.save("a",{**draft(),"content":"新约定","revision":row["revision"]},entry_id=row["id"])
    with pytest.raises(WorkspaceError,match="entry_changed"):
        store.save("a",{**draft(),"revision":row["revision"]},entry_id=row["id"])
    with pytest.raises(WorkspaceError,match="entry_missing"):
        store.delete("b",row["id"],changed["revision"])
    assert "新约定" in store.context("a")
    store.delete("a",row["id"],changed["revision"])
    assert "新约定" not in store.context("a")
    assert store.entries("a")==[]
    with pytest.raises(WorkspaceError,match="entry_missing"):
        store.save("a",{**draft(),"revision":changed["revision"]},entry_id=row["id"])
    assert store.path.stat().st_mode & 0o777 == 0o600


def test_failed_authority_check_rolls_back_save_and_delete(tmp_path):
    store=AssistantWorkspace(tmp_path)
    def refuse(): raise WorkspaceError("expired")
    with pytest.raises(WorkspaceError,match="expired"): store.save("a",draft(),guard=refuse)
    assert store.entries("a")==[]
    row=store.save("a",draft())
    with pytest.raises(WorkspaceError,match="expired"):store.delete("a",row["id"],row["revision"],guard=refuse)
    assert store.entries("a")==[row]


@pytest.mark.parametrize("change",[{"status":"typo"},{"title":" "},{"due_at":"tomorrow"},{"due_at":"2026-09-24T12:00"},{"kind":"other"},{"owner":"b"}])
def test_invalid_record_is_not_written(tmp_path,change):
    store=AssistantWorkspace(tmp_path)
    with pytest.raises(WorkspaceError):store.save("a",{**draft(),**change})
    assert store.entries("a")==[]


def test_finished_plan_and_damaged_store_are_not_empty(tmp_path):
    store=AssistantWorkspace(tmp_path)
    row=store.save("a",{**draft("plan"),"status":"completed","due_at":"2026-09-24T12:00:00+08:00"})
    assert store.entries("a")[0]["status"]=="completed"
    store.path.write_bytes(b"broken")
    with pytest.raises(WorkspaceError,match="workspace_unavailable"):store.entries("a")


def test_api_isolation_continuous_conversation_and_live_context(tmp_path,monkeypatch):
    current={"enabled":True,"signed_in":True,"user_id":"account-a"}
    monkeypatch.setattr(account_wall,"status",lambda:dict(current))
    manager=SessionManager(data_dir=tmp_path)
    client=TestClient(create_app(manager))
    first=client.get('/v1/super-assistant').json()
    client.post('/v1/super-assistant',json={"name":"小零","context":first["context"]})
    headers={"X-Assistant-Context":first["context"]}
    def open_chat(_):return client.post('/v1/super-assistant/conversation',headers=headers,json={"context":first["context"]}).json()
    with ThreadPoolExecutor(max_workers=4) as pool: opened=list(pool.map(open_chat,range(4)))
    assert len({r['session_id'] for r in opened})==1,opened
    sid=opened[0]['session_id']
    # A later legacy dedicated thread must not replace the stable main conversation.
    newer=client.post('/v1/super-assistant/sessions',headers=headers,json={"context":first["context"]}).json()
    assert newer['session_id'] != sid
    assert open_chat(None)['session_id'] == sid
    assert AssistantWorkspace(tmp_path).conversation(client.get('/v1/super-assistant').json()['identity']['id']) == sid
    row=client.post('/v1/super-assistant/workspace',headers=headers,json=draft()).json()['entry']
    lease=manager.assistant_access.authenticate(first['context'])
    token=request_lease.set(lease)
    try:
        engine=manager.get_engine(sid)
        assert '不要只列选项' in engine.context_provider()
        client.post('/v1/super-assistant/workspace',headers=headers,json={**draft('plan'),'content':'先检查两条水路，再标雨水口'})
        assert '先检查两条水路，再标雨水口' in engine.context_provider()
        changed=client.patch('/v1/super-assistant/workspace/'+row['id'],headers=headers,json={**draft(),'content':'调整后的约定','revision':row['revision']}).json()['entry']
        assert '调整后的约定' in engine.context_provider()
        assert '不要只列选项' not in engine.context_provider()
        assert client.request('DELETE','/v1/super-assistant/workspace/'+row['id'],headers=headers,json={'revision':changed['revision']}).status_code==200
        assert '调整后的约定' not in engine.context_provider()
    finally:request_lease.reset(token)
    row=client.post('/v1/super-assistant/workspace',headers=headers,json=draft()).json()['entry']
    current['user_id']='account-b'
    second=client.get('/v1/super-assistant').json()
    client.post('/v1/super-assistant',json={'name':'小一','context':second['context']})
    hb={'X-Assistant-Context':second['context']}
    assert client.get('/v1/super-assistant/workspace',headers=hb).json()['entries']==[]
    assert client.patch('/v1/super-assistant/workspace/'+row['id'],headers=hb,json={**draft(),'revision':row['revision']}).status_code==409
    assert client.get('/v1/super-assistant/workspace',headers=headers).status_code==403
    assert client.post('/v1/super-assistant/workspace',headers=headers,json=draft()).status_code==403
