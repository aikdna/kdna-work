"""WF-29 — a refused "继续这个项目" click must be explained, and the explanation must survive a reload.

Owner 口径 (2026-09-25): a failure says it in plain words / never echoes a machine code / **stays
visible after a reload** / gives the reason plus one next step / never widens any other permission.

The route already answered with a human sentence and left the project untouched
(`test_assistant_project_continue_route.py`); what was missing is durability — the sentence lived
only in the HTTP response, while the notice that offered the action is the durable thing
(`InboxItemCard.tsx` kept its note in component state, so a reload dropped it). RED before the
change: `notice.data` carried no refusal at all.

Harness: the same real fixtures the route tests use (real ASGI client, real manager, real stores,
real project file). No model, no journey, no network.
"""

from __future__ import annotations

import asyncio
import copy

from coworker.inbox import InboxStore
from coworker.projects import ProjectError
from test_assistant_phone_contact import client
from test_assistant_project_continue_route import parked
from test_assistant_project_tools import main
from test_assistant_runtime import setup  # noqa: F401 — pytest fixture
from test_assistant_task_awareness import scope

REFUSAL = "assistant_project_unavailable：等待你确认这项授权后才能继续"


def _add_continue_notice(s, sid, project_id, task_id):
    """The notice the restart path leaves behind — same data shape as `_announce_restart`."""
    return s.manager.inbox.add_notification(
        sid, "项目已因 Work 重启停止，之前等你确认的项已失效",
        body="要接着做，请在对话里说「接着把它做完」——项目文件和已完成的部分都还在。",
        data={"action": "continue_project", "project_id": project_id, "task_id": task_id})


def _refuse(*_args, **_kwargs):
    raise ProjectError(REFUSAL)


def test_a_refused_click_is_explained_and_survives_a_reload(setup, monkeypatch):
    s = setup
    sid, engine = main(s)

    async def go():
        project_id, task_id = await parked(s, engine)
        notice = _add_continue_notice(s, sid, project_id, task_id)
        with scope(s):
            before = copy.deepcopy(
                s.manager.project_service().store.get(project_id).storage_dict())

        monkeypatch.setattr(s.manager, "start_assistant_project_task", _refuse)
        response = client(s).post(f"/v1/projects/{project_id}/continue", json={"task_id": task_id})

        # 1) the person reads a sentence with a way forward, never a machine code
        assert response.status_code == 403, response.text
        body = response.json()
        assert body["code"] == "continue_refused"
        assert "接着把它做完" in body["error"], body
        assert "assistant_project_" not in body["error"], body
        assert body["reason"].startswith("assistant_project_unavailable"), body

        # 2) the same sentence is on the notice the click came from (display data only)
        item = s.manager.inbox.get(notice.id)
        assert item.state == "pending", "a refusal must not resolve the notice"
        refusal = item.data.get("last_refusal") or {}
        assert refusal.get("text") == body["error"], refusal
        assert str(refusal.get("reason") or "").startswith("assistant_project_unavailable"), refusal
        assert refusal.get("at"), refusal

        # 3) it survives a reload: the store file is the durable source, so a fresh store over the
        #    same file still has it (this is what the card renders after a refresh)
        reopened = InboxStore(s.manager.inbox.path)
        again = reopened.get(notice.id)
        assert (again.data.get("last_refusal") or {}).get("text") == body["error"], again.data

        # 4) nothing else moved: the project is byte-identical (no authority widen, no state change)
        with scope(s):
            after = s.manager.project_service().store.get(project_id).storage_dict()
        assert after == before
    asyncio.run(go())


def test_a_refusal_without_a_notice_still_answers_the_person(setup, monkeypatch):
    """No notice to write on (a client that called the route directly) must not turn into a blank
    click: the route still answers with the sentence, and nothing raises."""
    s = setup
    _sid, engine = main(s)

    async def go():
        project_id, task_id = await parked(s, engine)
        monkeypatch.setattr(s.manager, "start_assistant_project_task", _refuse)
        response = client(s).post(f"/v1/projects/{project_id}/continue", json={"task_id": task_id})
        assert response.status_code == 403, response.text
        assert "接着把它做完" in response.json()["error"], response.json()
        assert not [i for i in s.manager.inbox.list(state="pending")
                    if (i.data or {}).get("action") == "continue_project"]
    asyncio.run(go())
