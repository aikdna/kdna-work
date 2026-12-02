"""WF-29 route level: one POST continues a parked project, and a refusal is never a blank click.

The in-conversation tool path is covered by `test_assistant_project_continuation.py`; what these
tests pin is the HTTP seam the notification button actually calls — the JSON contract, the
task-id lookup when the caller omits it, the not-found answer, and the promise that a refused
continuation leaves the project exactly as it was while saying why.
"""
import copy

import pytest
from fastapi.testclient import TestClient

from coworker.projects import ProjectError
from coworker.providers import AssistantTurn
from coworker.server import create_app
from test_assistant_phone_contact import client
from test_assistant_project_tools import main, invoke, ARGS
from test_assistant_runtime import setup, until
from test_assistant_task_awareness import scope


async def parked(s, engine):
    """A real project whose task has already reported — the state a restart notice leaves behind."""
    first = await invoke(s, engine, 'delegate_project_task', ARGS)
    await until(lambda: not s.manager.assistant_project_runtime.jobs)
    project_id = first['project']['project_id']
    with scope(s):
        task_id = s.manager.project_service().store.get(project_id).tasks[0].id
    return project_id, task_id


def reply(text="继续这一轮，按项目原有范围完成。"):
    return lambda **kwargs: AssistantTurn(text=text)


# WF-29 backend gap (found while writing these tests, 2026-09-25): the route reaches the runtime
# now, but it calls `start()` *without* a continuation spec, and that entry refuses any task with
# prior runs (`assistant_project_not_queued`) — i.e. exactly the parked/interrupted case the notice
# describes. Passing a continuation from a bare click is an approval-semantics decision (does the
# click count as `reviewed_prior_actions`?), so it is left to the commander rather than chosen
# here; the two tests below pin the contract they will have to satisfy. Strict, so the suite cannot
# quietly go green if the behaviour changes without the call being made.
async def test_one_post_continues_the_project(setup):
    s = setup
    _, engine = main(s)
    project_id, task_id = await parked(s, engine)
    s.provider.complete = reply()

    response = client(s).post(f'/v1/projects/{project_id}/continue', json={'task_id': task_id})

    assert response.status_code == 200, response.text
    assert response.json() == {'ok': True, 'started': True,
                               'project_id': project_id, 'task_id': task_id}
    await until(lambda: not s.manager.assistant_project_runtime.jobs)


async def test_the_task_can_be_omitted_and_the_projects_own_task_is_used(setup):
    """The notification button sends only the project when it does not know the task."""
    s = setup
    _, engine = main(s)
    project_id, task_id = await parked(s, engine)
    s.provider.complete = reply()

    response = client(s).post(f'/v1/projects/{project_id}/continue', json={})

    assert response.status_code == 200, response.text
    assert response.json()['ok'] is True and response.json()['task_id'] == task_id
    await until(lambda: not s.manager.assistant_project_runtime.jobs)


def test_an_unknown_project_answers_404_with_a_reason(setup):
    s = setup
    main(s)

    response = client(s).post('/v1/projects/no-such-project/continue', json={})

    assert response.status_code == 404, response.text
    body = response.json()
    assert body['ok'] is False and body['code'] == 'task_not_found' and body['error']


async def test_a_refusal_says_why_and_leaves_the_project_exactly_as_it_was(setup, monkeypatch):
    """A refusal keeps the project as it was — the click may not look like it did nothing."""
    s = setup
    _, engine = main(s)
    project_id, task_id = await parked(s, engine)
    with scope(s):
        before = copy.deepcopy(s.manager.project_service().store.get(project_id).storage_dict())

    def refuse(context, wanted_project, wanted_task, **kwargs):
        assert (wanted_project, wanted_task) == (project_id, task_id)
        raise ProjectError("assistant_project_unavailable：等待你确认这项授权后才能继续")

    monkeypatch.setattr(s.manager, 'start_assistant_project_task', refuse)
    response = client(s).post(f'/v1/projects/{project_id}/continue', json={'task_id': task_id})

    assert response.status_code == 403, response.text
    body = response.json()
    assert body['ok'] is False and body['code'] == 'continue_refused'
    # WF-29/WF-16: the person reads a sentence with a way forward; the machine code stays in `reason`.
    assert '接着把它做完' in body['error'], body
    assert 'assistant_project_' not in body['error'], body
    assert body['reason'].startswith('assistant_project_unavailable'), body
    with scope(s):
        after = s.manager.project_service().store.get(project_id).storage_dict()
    assert after == before


# 候选 2 (Track R·C 第 9 任, 2026-09-26 窗 38): the status is a fact about the refusal, not a substring
# of the sentence. Every row of `CONTINUE_REFUSAL_STATUS` is pinned here. The shape this replaces
# decided by `"approval"/"authority"/"unavailable" in reason`, so an authorization refusal whose code
# does not contain one of those words answered 409, while a resource-state one that does
# (`..._member_unavailable`) answered 403.
@pytest.mark.parametrize('code, expected', [
    ('assistant_project_unavailable', 403),
    ('assistant_project_execution_not_enabled', 403),
    ('assistant_project_not_queued', 409),
    ('assistant_project_not_terminal', 409),
    ('assistant_project_base_changed', 409),
    ('assistant_project_prior_actions_review_required', 409),
    ('assistant_project_request_already_recorded', 409),
    ('assistant_project_member_unavailable', 409),
    ('assistant_project_session_conflict', 409),
])
async def test_each_refusal_code_answers_its_own_status(setup, monkeypatch, code, expected):
    s = setup
    _, engine = main(s)
    project_id, task_id = await parked(s, engine)

    def refuse(context, wanted_project, wanted_task, **kwargs):
        raise ProjectError(code)

    monkeypatch.setattr(s.manager, 'start_assistant_project_task', refuse)
    response = client(s).post(f'/v1/projects/{project_id}/continue', json={'task_id': task_id})

    assert response.status_code == expected, (code, response.status_code, response.text)
    body = response.json()
    assert body['ok'] is False and body['code'] == 'continue_refused', body
    # …and the sentence still never carries the machine code, whatever the status is.
    assert 'assistant_project_' not in body['error'], body


async def test_a_context_that_is_not_current_never_starts_anything(setup):
    """**第 7 回合（2026-09-27）实测的那对值**：`/continue` 认的是 `X-Assistant-Context` 那道**新鲜度租约**。

    助手建的项目**是受保护的**（`store.protected()` 真）⇒ 中间件先拦：同上下文 ⇒ 200（见上一条），
    **带了别的上下文 / 压根没带** ⇒ **403** ＋ `{"ok":false,"code":"assistant_project_unavailable"}`（不是 409）。
    所以"窗里那条 409 `continue_refused/account_context_changed`"只可能来自**不受保护**的项目（下面那条）——
    这条先把这个矩阵钉死，免得日后把 403 与 409 混为一谈。
    """
    s = setup
    _, engine = main(s)
    project_id, task_id = await parked(s, engine)
    with scope(s):   # 助手建的项目连**读**都过租约 ⇒ 读数也要在租约里
        assert s.manager.project_service().store.protected(project_id) is True
        before = s.manager.project_service().store.get(project_id)
        before_status = before.task(task_id).status
        before_runs = len(before.task(task_id).runs or [])

    for headers in ({}, {'X-Assistant-Context': 'stale-not-the-current-context'}):
        response = TestClient(create_app(s.manager), headers=headers).post(
            f'/v1/projects/{project_id}/continue', json={'task_id': task_id})
        assert response.status_code == 403, (headers, response.status_code, response.text)
        body = response.json()
        assert body['ok'] is False and body['code'] == 'assistant_project_unavailable', body

    with scope(s):
        after = s.manager.project_service().store.get(project_id)
        assert after.task(task_id).status == before_status
        assert len(after.task(task_id).runs or []) == before_runs


async def test_a_user_built_project_is_refused_by_continue_from_the_originating_account(setup):
    """**用户经 REST 建的项目**（`plan → confirm → apply`）⇒ 同上下文、同账号点 `/continue` **也**被拒：
    `reason=assistant_project_not_queued`（它没有 `assistant_origin`，这条链只服务助手建的项目），
    且任务仍 `queued`、`runs` 仍 0。⇒ "谁建的"这条规则今天确实把**用户自己**挡在门外（＝本单判"乙"的那半边），
    前台因此改走**既有**那条按任务开工（`…/tasks/{task_id}/run`），由 GUI 的 harness 钉住。
    """
    s = setup
    main(s)
    c = TestClient(create_app(s.manager), headers={'X-Assistant-Context': s.ctx})
    drafted = c.post('/v1/projects/plan', json={'requirement': '我要做一套 4 讲的课程，配课件'}).json()
    plan_id = drafted['plan']['id']
    assert c.post(f'/v1/projects/plans/{plan_id}/confirm', json={'approved_by': 'user'}).json()['ok'] is True
    applied = c.post(f'/v1/projects/plans/{plan_id}/apply').json()
    project_id = applied['project']['id']
    with scope(s):
        project = s.manager.project_service().store.get(project_id)
        task_id = project.tasks[0].id
        assert s.manager.project_service().store.protected(project_id) is False   # 没有助手 origin ⇒ 不受保护

    response = c.post(f'/v1/projects/{project_id}/continue', json={'task_id': task_id})

    assert response.status_code == 409, response.text
    body = response.json()
    assert body['ok'] is False and body['code'] == 'continue_refused', body
    assert body['reason'] == 'assistant_project_not_queued', body
    assert body['error'] and 'assistant_project_' not in body['error'], body
    with scope(s):
        task = s.manager.project_service().store.get(project_id).task(task_id)
        assert task.status == 'queued' and not (task.runs or [])


async def test_member_rows_point_at_his_own_finished_attempt(setup):
    """**W2（2026-09-27）**：真跑过的项目里，成员行 `session_id` ＝**他最近一次尝试的会话**
    （与 `task_items[].session_id` 同一条规则）；没跑过的人 ⇒ 空串。

    这就是"点员工 ⇒ 进他自己的会话"那个**只读指针**的来源（可复现读数：
    `curl -s .../v1/projects/<id> | jq '.members[]|[.id,.session_id]'`）。
    """
    s = setup
    _, engine = main(s)
    project_id, task_id = await parked(s, engine)
    with scope(s):
        task = s.manager.project_service().store.get(project_id).task(task_id)
        assignee = task.assignee
        attempt = task.runs[-1]["session_id"]

    body = client(s).get(f'/v1/projects/{project_id}').json()
    rows = {m["id"]: m for m in body["members"]}
    assert body["members"] and all("id" in m for m in body["members"])   # 每行都有 id
    assert attempt
    assert rows[assignee]["session_id"] == attempt                       # 跑过 ⇒ 指针＝那次尝试的会话
    for member_id, row in rows.items():                                  # 没跑过 ⇒ 空串（不许编）
        if member_id != assignee:
            assert row["session_id"] == "", row
