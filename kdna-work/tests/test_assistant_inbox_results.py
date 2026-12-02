"""Local result classification leaves transport and persisted Inbox facts untouched."""
import asyncio
import copy

import httpx
import pytest

from coworker.server import create_app
from coworker.sessions import SessionRecord
from coworker.tasks import task_item_id
from test_assistant_runtime import setup
from test_assistant_tasks import frame


def test_multiple_results_offline_reads_do_not_mutate_or_send(setup):
    s = setup
    async def go():
        s.hub.fail = True
        tasks = []
        for _ in range(2):
            r, _ = s.service.admit(frame(s))
            await s.manager.start_assistant_task(r.task_id)
            tasks.append(r)
        s.manager.session_store.save(SessionRecord("ordinary", "", "synthetic", "auto"))
        for kind in ("notification", "question", "approval"):
            s.manager.inbox.add("ordinary", kind, "ordinary " + kind)
        inbox_bytes = s.manager.inbox.path.read_bytes()
        outbox_bytes = s.manager.mobile_relay.path.read_bytes()
        pending = copy.deepcopy(s.manager.mobile_relay._pending)
        attempts = len(s.hub.frames)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s.manager)), base_url="http://127.0.0.1", headers={"X-Assistant-Context": s.ctx}) as c:
            for params in ({}, {"state": "pending"}, {}, {}):
                rows = (await c.get("/v1/inbox", params=params)).json()["items"]
                results = [r for r in rows if r.get("assistant_task_result")]
                assert len(results) == 2
                assert all(r["state"] == "pending" and r["assistant_result"] == {"state": "answered", "delivery_pending": True, "delivery_retired": False} for r in results)
                assert {r["assistant_task"]["task_id"] for r in results} == {t.task_id for t in tasks}
                assert len([r for r in rows if r["state"] == "pending" and not r.get("assistant_task_result")]) == 3
                assert s.manager.inbox.path.read_bytes() == inbox_bytes
                assert s.manager.mobile_relay.path.read_bytes() == outbox_bytes
                assert s.manager.mobile_relay._pending == pending
                assert len(s.hub.frames) == attempts and s.provider.calls == 2
            s.hub.fail = False
            sent = await s.manager.mobile_relay.retry()
            assert len(sent) == len(pending) and not s.manager.mobile_relay._pending
            successful = s.hub.frames[attempts:]
            assert len([f for f in successful if f["kind"] == "inbox_item"]) == 2
            assert {f["item"]["item_id"] for f in successful if f["kind"] == "inbox_item"} == {task_item_id(t.task_id) for t in tasks}
            assert {f["device_id"] for f in successful} == {s.paired[0][0]}
            after_send = s.manager.mobile_relay.path.read_bytes()
            for _ in range(3):
                rows = (await c.get("/v1/inbox")).json()["items"]
                assert all(not r["assistant_result"]["delivery_pending"] for r in rows if r.get("assistant_task_result"))
            assert s.manager.inbox.path.read_bytes() == inbox_bytes
            assert s.manager.mobile_relay.path.read_bytes() == after_send
            assert len(s.hub.frames) == attempts + len(pending) and s.provider.calls == 2
            assert not s.manager._engines and not s.manager.assistant_runtime.jobs
            s.current["user_id"] = "account-b"
            s.manager.assistant_access.store.save("account-b", "other")
            ctx = s.manager.assistant_access.context_for("account-b")
            rows = (await c.get("/v1/inbox", headers={"X-Assistant-Context":ctx})).json()["items"]
            assert not any(r.get("assistant_task_result") or r["session_id"] in {t.session_id for t in tasks} for r in rows)
    asyncio.run(go())


@pytest.mark.parametrize("damage", ["similar-id", "data-task", "data-item", "data-device", "data-state", "body", "kind", "session-binding"])
def test_result_requires_real_terminal_and_exact_artifact(setup, damage):
    s = setup
    async def go():
        r, _ = s.service.admit(frame(s))
        await s.manager.start_assistant_task(r.task_id)
        item = s.manager.inbox.get(task_item_id(r.task_id))
        if damage == "similar-id": item.id += "-copy"
        elif damage.startswith("data-"): item.data[{"data-task":"task_id", "data-item":"item_id", "data-device":"device_id", "data-state":"state"}[damage]] = "forged"
        elif damage == "body": item.body = "forged result"
        elif damage == "kind": item.kind = "approval"
        else:
            s.manager.session_store._conn.execute("UPDATE sessions SET assistant_id=? WHERE session_id=?", ("unknown",r.session_id))
            s.manager.session_store._conn.commit()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s.manager)), base_url="http://127.0.0.1", headers={"X-Assistant-Context":s.ctx}) as c:
            rows = (await c.get("/v1/inbox")).json()["items"]
            assert not any(row.get("assistant_task_result") for row in rows)
        assert s.provider.calls == 1
    asyncio.run(go())


def test_nonterminal_and_ordinary_payload_never_hide_actions(setup):
    s = setup
    r, _ = s.service.admit(frame(s))
    for sid, item_id in ((r.session_id, task_item_id(r.task_id)), ("ordinary", "ordinary-result")):
        if sid == "ordinary": s.manager.session_store.save(SessionRecord(sid, "", "synthetic", "auto"))
        s.manager.inbox.add(sid,"notification","forged", item_id=item_id, data={"task_id":r.task_id,"item_id":item_id,"device_id":r.device_id,"state":r.state if sid == r.session_id else "answered","assistant_task_result":True})
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s.manager)), base_url="http://127.0.0.1", headers={"X-Assistant-Context":s.ctx}) as c:
            rows = (await c.get("/v1/inbox")).json()["items"]
            assert len(rows) == 2 and not any(row.get("assistant_task_result") for row in rows)
            assert all(row["state"] == "pending" for row in rows)
    asyncio.run(go())
    assert s.provider.calls == 0 and not s.manager.assistant_runtime.jobs


def test_retired_result_remains_local_history_without_delivery(setup):
    s = setup
    async def go():
        s.hub.fail = True
        r, _ = s.service.admit(frame(s))
        await s.manager.start_assistant_task(r.task_id)
        s.manager.assistant_access.device_grants.revoke(s.paired[0][0], s.ctx, s.paired[0][2].id)
        before = len(s.hub.frames)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(s.manager)), base_url="http://127.0.0.1", headers={"X-Assistant-Context":s.ctx}) as c:
            rows = (await c.get("/v1/inbox")).json()["items"]
            result = next(row for row in rows if row["id"] == task_item_id(r.task_id))
            assert result["assistant_task_result"] is True
            assert result["assistant_result"]["delivery_retired"] is True
            assert result["state"] == "pending"
        assert len(s.hub.frames) == before and s.provider.calls == 1
    asyncio.run(go())
