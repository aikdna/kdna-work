"""The work contract's real local routes bind a current project attempt, never a SID alone."""

import asyncio
import json
from urllib.parse import quote

import pytest

from coworker.bounded_work import close_bounded_work
from coworker.permissions import Decision
from coworker.providers import AssistantTurn, ToolCall
from test_project_member_conversations import direct_member  # noqa: F401


@pytest.fixture(autouse=True)
def cleanup_contract(direct_member):
    yield
    for engine in direct_member[1]._engines.values():
        close_bounded_work(engine)


def _url(sid, suffix=""):
    return f"/v1/sessions/{quote(sid, safe='')}/bounded-work{suffix}"


def _pending(direct_member, command="cat material.txt"):
    client, manager, provider, pid, member = direct_member
    sid = manager.project_member_conversation(pid, member)["session_id"]
    engine = manager.get_engine(sid)
    item = _park_current_call(manager, engine, sid, command)
    return client, manager, engine, sid, item


def _park_current_call(manager, engine, sid, command="cat material.txt"):
    engine.permissions.begin_task_scope()
    manager.mark_running(sid)
    engine.messages = [
        {"role": "user", "content": "整理材料并写好结果，保留原稿。"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "current-call", "type": "function", "function": {
                "name": "run_shell", "arguments": json.dumps({"command": command})}}
        ]},
    ]
    item = manager.inbox.add_approval(sid, "待批准", tool_call_id="current-call",
        data={"tool": "run_shell", "arguments": {"command": command}})
    return item


def _pending_task(direct_member):
    client, manager, _provider, pid, member = direct_member
    service = manager.project_service()
    task = service.dispatch(pid, frm="user", to=member, title="整理本次任务材料")["task"]
    sid = f"{pid}#{member}#{task.id}#111111111111"
    project = service.store.get(pid)
    stored = project.task(task.id)
    stored.status = "running"
    stored.runs.append({"session_id": sid, "status": "running"})
    service.store.save(project)
    engine = manager.get_engine(sid, workspace=project.workspace, agent="cowork", project_scoped=True)
    item = _park_current_call(manager, engine, sid)
    return client, manager, engine, sid, item, task.id


def _quote(client, sid):
    response = client.get(_url(sid))
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["available"], payload
    return {k: payload["offer"][k] for k in ("attempt_id", "context_id", "prompt_id")}


def test_read_never_creates_engine_or_revives_authority(direct_member):
    client, manager, _provider, pid, member = direct_member
    sid = manager.project_member_conversation(pid, member)["session_id"]
    result = client.get(_url(sid)).json()
    assert not result["available"] and result["bounded_work"] is None
    assert manager._engines == {}
    assert client.get(f"/v1/projects/{pid}/bounded-work").json()["rows"] == []


@pytest.mark.parametrize("surface", ["project", "task_session", "member_session"])
def test_cold_status_get_does_not_run_recovery_or_write_project(direct_member, surface):
    client, manager, _provider, pid, member = direct_member
    member_sid = manager.project_member_conversation(pid, member)["session_id"]
    service = manager.project_service()
    task = service.dispatch(pid, frm="user", to=member, title="应保留的中断现场")["task"]
    project = service.store.get(pid)
    stored = project.task(task.id)
    stored.status = "running"
    old_sid = f"{pid}#{member}#{task.id}#old"
    stored.runs.append({"session_id": old_sid, "status": "running"})
    service.store.save(project)
    before = {str(path.relative_to(service.store.root)): path.read_bytes()
              for path in service.store.root.rglob("*") if path.is_file()}
    manager._project_service = None
    url = (f"/v1/projects/{pid}/bounded-work" if surface == "project"
           else _url(member_sid if surface == "member_session" else old_sid))
    response = client.get(url)
    assert response.status_code == 200
    if surface == "project":
        assert response.json()["rows"] == []
    else:
        assert not response.json()["available"] and response.json()["bounded_work"] is None
    assert manager._project_service is None
    after = {str(path.relative_to(service.store.root)): path.read_bytes()
             for path in service.store.root.rglob("*") if path.is_file()}
    assert after == before


def test_readonly_status_lookup_still_refuses_a_protected_member_source(direct_member):
    client, manager, provider, pid, member = direct_member
    sid = manager.project_member_conversation(pid, member)["session_id"]
    store = manager.project_service().store
    # A durable protection marker remains fail-closed even when its origin is damaged.
    marker = store.root / f".{pid}.assistant-origin"
    marker.write_text("synthetic damaged origin")
    before = {str(path.relative_to(store.root)): path.read_bytes()
              for path in store.root.rglob("*") if path.is_file()}
    manager._project_service = None

    response = client.get(_url(sid))
    assert response.status_code == 403
    assert response.json()["code"] == "assistant_project_session_unavailable"
    assert manager._engines == {} and provider.inputs == []
    after = {str(path.relative_to(store.root)): path.read_bytes()
             for path in store.root.rglob("*") if path.is_file()}
    assert after == before


def test_offer_requires_actual_unanswered_call_and_live_attempt(direct_member):
    client, manager, engine, sid, item = _pending(direct_member)
    _quote(client, sid)
    item.data["arguments"] = {"command": "rm material.txt"}
    assert not client.get(_url(sid)).json()["available"]
    item.data["arguments"] = {"command": "cat material.txt"}
    manager.mark_idle(sid)
    assert not client.get(_url(sid)).json()["available"]
    manager.mark_running(sid)
    engine.permissions.end_task_scope()
    assert not client.get(_url(sid)).json()["available"]


def test_changed_project_workspace_invalidates_displayed_offer_without_installing(direct_member, tmp_path):
    client, manager, engine, sid, _item = _pending(direct_member)
    body = _quote(client, sid)
    prior = engine.executor
    project = manager.project_service().store.get(sid.split("#")[0])
    elsewhere = tmp_path / "another-project-root"
    elsewhere.mkdir()
    project.workspace = str(elsewhere)
    manager.project_service().store.save(project)
    response = client.post(_url(sid, "/grant"), json=body)
    assert response.status_code == 409
    assert engine.executor is prior and getattr(engine, "_bounded_work_install", None) is None


def test_cached_engine_alias_cannot_offer_another_sessions_work(direct_member):
    client, manager, engine, sid, _item = _pending(direct_member)
    alias = sid.rsplit("#", 1)[0] + "#made-up-task#made-up-attempt"
    manager._engines[alias] = engine
    manager.mark_running(alias)
    state = client.get(_url(alias)).json()
    assert not state["available"] and state["reason"] == "engine_session_mismatch"
    assert state["bounded_work"] is None


@pytest.mark.parametrize("change", ["extra_root", "attempt_id", "prompt_id", "context_id"])
def test_no_client_paths_or_stale_offer_can_install(direct_member, change):
    client, manager, engine, sid, _item = _pending(direct_member)
    body = _quote(client, sid)
    if change == "extra_root":
        body["root"] = "/"
    else:
        body[change] += "-old"
    response = client.post(_url(sid, "/grant"), json=body)
    assert response.status_code in (400, 409)
    assert getattr(engine, "_bounded_work_install", None) is None


def test_named_attempt_grant_resolves_only_bounded_current_action(direct_member):
    client, manager, engine, sid, item = _pending(direct_member)
    body = _quote(client, sid)
    response = client.post(_url(sid, "/grant"), json=body)
    assert response.status_code == 200, response.json()
    result = response.json()
    assert result["approval_resolved"] and item.resolution == "once"
    assert result["bounded_work"]["active"]
    assert result["bounded_work"]["attempt_id"] == body["attempt_id"]
    assert result["bounded_work"]["context_id"] == body["context_id"]
    assert len(manager.project_bounded_work(sid.split("#")[0])["rows"]) == 1
    close_bounded_work(engine)


@pytest.mark.parametrize("change", ["charter", "engine_envelope"])
def test_quote_then_narrowed_permission_never_installs_or_consumes_prompt(direct_member, change):
    client, manager, engine, sid, item = _pending(direct_member)
    body = _quote(client, sid)  # Proves the same actual parked action was eligible.
    previous_executor = engine.executor
    previous_roots = engine.permissions.roots
    previous_shell = engine.registry.get("run_shell").func
    if change == "charter":
        store = manager.project_service().store
        project = store.get(sid.split("#")[0])
        project.agent(sid.split("#")[1]).charter.cannot.append("run_shell")
        store.save(project)
    else:
        engine.permissions.engine_envelope = lambda *_args: Decision(
            False, "the current pending action was withdrawn", needs_user=False,
        )

    state = client.get(_url(sid)).json()
    assert not state["available"] and state["offer"] is None
    assert state["reason"] == "pending_action_requires_separate_approval"
    response = client.post(_url(sid, "/grant"), json=body)
    assert response.status_code == 409
    assert response.json()["code"] == "bounded_work_offer_stale"
    assert item.state == "pending" and item.resolution is None
    assert engine.executor is previous_executor
    assert engine.permissions.roots is previous_roots
    assert engine.registry.get("run_shell").func is previous_shell
    assert engine.permissions.work_contract_resolver is None
    assert getattr(engine, "_bounded_work_install", None) is None


@pytest.mark.parametrize("failure", ["deny", "exception"])
def test_final_install_preflight_failure_restores_exact_host_state(direct_member, monkeypatch, failure):
    from coworker.tools.executor_policy import IsolationUnavailable

    client, manager, engine, sid, item = _pending(direct_member)
    body = _quote(client, sid)
    prior = {
        "executor": engine.executor, "roots": engine.permissions.roots,
        "envelope": engine.permissions.engine_envelope,
        "resolver": engine.permissions.work_contract_resolver,
        "hooks": engine._interrupt_hooks,
        "shell": engine.registry.get("run_shell").func,
    }
    installed = []
    install = manager.install_bounded_work

    def install_then_fail_final_check(*args, **kwargs):
        result = install(*args, **kwargs)
        assert result["ok"]
        installed.append(engine._bounded_work_install)

        def changed_boundary(*_args):
            if failure == "exception":
                raise IsolationUnavailable("project_authority_root_replaced")
            return Decision(False, "the installed boundary no longer permits this action", needs_user=False)

        engine.permissions.engine_envelope = changed_boundary
        return result

    monkeypatch.setattr(manager, "install_bounded_work", install_then_fail_final_check)
    response = client.post(_url(sid, "/grant"), json=body)

    assert response.status_code == 409
    assert response.json()["code"] == "bounded_work_offer_stale"
    assert "accepted_work" not in response.json()
    assert item.state == "pending" and item.resolution is None
    assert engine.executor is prior["executor"]
    assert engine.permissions.roots is prior["roots"]
    assert engine.permissions.engine_envelope is prior["envelope"]
    assert engine.permissions.work_contract_resolver is prior["resolver"]
    assert engine._interrupt_hooks is prior["hooks"]
    assert engine.registry.get("run_shell").func is prior["shell"]
    assert engine._bounded_work_install is None and engine.bounded_work is None
    assert len(installed) == 1 and installed[0].authority.revoked
    assert installed[0].executor._closed


def test_four_part_task_sid_grants_only_its_actual_live_scope(direct_member):
    client, manager, engine, sid, item, task_id = _pending_task(direct_member)
    state = client.get(_url(sid)).json()
    assert state["available"]
    assert state["offer"]["task_id"] == task_id
    body = _quote(client, sid)
    assert body["attempt_id"] == engine.permissions.task_scope
    assert body["attempt_id"] != sid.split("#")[3]  # A persistent SID suffix is not a permission attempt.

    response = client.post(_url(sid, "/grant"), json=body)
    assert response.status_code == 200, response.json()
    result = response.json()
    assert result["approval_resolved"] and item.resolution == "once"
    assert result["bounded_work"]["active"]
    receipt = result["accepted_work"]
    assert receipt["contract"]["task_id"] == task_id
    assert receipt["contract"]["project_id"] == sid.split("#")[0]
    assert receipt["contract"]["member_id"] == sid.split("#")[1]
    assert receipt["contract"]["attempt_id"] == engine.permissions.task_scope


@pytest.mark.parametrize("change", ["latest_run", "run_status", "assignee"])
def test_four_part_task_quote_cannot_follow_old_run_or_changed_assignee(direct_member, change):
    client, manager, engine, sid, item, task_id = _pending_task(direct_member)
    body = _quote(client, sid)
    prior = engine.executor
    store = manager.project_service().store
    project = store.get(sid.split("#")[0])
    task = project.task(task_id)
    if change == "latest_run":
        newer_sid = sid.rsplit("#", 1)[0] + "#222222222222"
        task.runs.append({"session_id": newer_sid, "status": "running"})
    elif change == "run_status":
        task.runs[-1]["status"] = "interrupted"
    else:
        task.assignee = project.coordinator_agent_id
        assert task.assignee != sid.split("#")[1]
    store.save(project)

    state = client.get(_url(sid)).json()
    assert not state["available"] and state["reason"] == "project_task_attempt_mismatch"
    response = client.post(_url(sid, "/grant"), json=body)
    assert response.status_code == 409
    assert item.state == "pending" and item.resolution is None
    assert engine.executor is prior and getattr(engine, "_bounded_work_install", None) is None


@pytest.mark.parametrize("command", ["python3 -c 'print(1)'", "rm material.txt", "curl https://example.com", "cp material.txt result.txt"])
def test_scripts_deletes_and_network_still_wait_for_exact_approval(direct_member, command):
    client, manager, engine, sid, item = _pending(direct_member, command)
    previous_executor = engine.executor
    state = client.get(_url(sid)).json()
    assert not state["available"] and state["offer"] is None
    assert state["reason"] == "pending_action_requires_separate_approval"
    response = client.post(_url(sid, "/grant"), json={"attempt_id": engine.permissions.task_scope,
                          "context_id": "made-up", "prompt_id": item.id})
    assert response.status_code == 409 and item.state == "pending"
    assert engine.executor is previous_executor and getattr(engine, "_bounded_work_install", None) is None


def test_revoke_stale_attempt_cannot_stop_current_work(direct_member):
    client, manager, engine, sid, _item = _pending(direct_member)
    body = _quote(client, sid)
    assert client.post(_url(sid, "/grant"), json=body).json()["ok"]
    wrong = client.post(_url(sid, "/revoke"), json={"attempt_id": "previous-attempt"})
    assert wrong.status_code == 409 and not engine._cancel.is_set()
    revoked = client.post(_url(sid, "/revoke"), json={"attempt_id": body["attempt_id"]})
    assert revoked.status_code == 200 and revoked.json()["bounded_work"] is None
    assert engine._cancel.is_set() and engine.permissions.work_contract_resolver is None


def test_revoke_through_cached_alias_cannot_cancel_source_engine(direct_member):
    client, manager, engine, sid, _item = _pending(direct_member)
    body = _quote(client, sid)
    assert client.post(_url(sid, "/grant"), json=body).status_code == 200
    install = engine._bounded_work_install
    alias = sid.rsplit("#", 1)[0] + "#made-up-task#made-up-attempt"
    manager._engines[alias] = engine
    manager.mark_running(alias)

    response = client.post(_url(alias, "/revoke"), json={"attempt_id": body["attempt_id"]})
    assert response.status_code == 409
    assert not engine._cancel.is_set()
    assert engine._bounded_work_install is install and not install.authority.revoked
    assert client.get(_url(sid)).json()["bounded_work"]["active"]


def test_old_installed_attempt_cannot_cancel_a_different_running_scope(direct_member):
    client, manager, engine, sid, _item = _pending(direct_member)
    body = _quote(client, sid)
    assert client.post(_url(sid, "/grant"), json=body).status_code == 200
    install = engine._bounded_work_install
    engine.permissions.begin_task_scope()
    assert engine.permissions.task_scope != body["attempt_id"] and manager.is_running(sid)

    response = client.post(_url(sid, "/revoke"), json={"attempt_id": body["attempt_id"]})
    assert response.status_code == 409
    assert not engine._cancel.is_set() and engine._bounded_work_install is install


def test_cancelled_but_not_yet_idle_contract_is_reported_inactive(direct_member):
    client, manager, engine, sid, _item = _pending(direct_member)
    body = _quote(client, sid)
    assert client.post(_url(sid, "/grant"), json=body).status_code == 200
    engine.request_interrupt()
    assert manager.is_running(sid) and engine.permissions.task_scope == body["attempt_id"]
    assert engine._bounded_work_install.authority.active(engine.permissions)

    state = client.get(_url(sid)).json()
    assert not state["available"] and state["reason"] == "attempt_not_running"
    assert state["bounded_work"]["active"] is False


def test_fast_close_keeps_install_receipt_without_reporting_live_authority(direct_member, monkeypatch):
    client, manager, engine, sid, item = _pending(direct_member)
    state = client.get(_url(sid)).json()
    offer = state["offer"]
    body = _quote(client, sid)
    resolve = manager.resolve_inbox

    async def resolve_then_finish(*args, **kwargs):
        resolved = await resolve(*args, **kwargs)
        assert close_bounded_work(engine, reason="attempt_closed")
        engine.permissions.end_task_scope()
        manager.mark_idle(sid)
        return resolved

    monkeypatch.setattr(manager, "resolve_inbox", resolve_then_finish)
    response = client.post(_url(sid, "/grant"), json=body)

    assert response.status_code == 200, response.json()
    result = response.json()
    assert result["approval_resolved"] and item.resolution == "once"
    assert not result["available"] and result["bounded_work"] is None
    assert engine._bounded_work_install is None and not manager.is_running(sid)
    receipt = result["accepted_work"]
    assert receipt["attempt_id"] == body["attempt_id"]
    assert receipt["context_id"] == body["context_id"]
    assert receipt["work_title"] == offer["work_title"] and receipt["member_name"] == offer["member_name"]
    assert receipt["contract"]["root"] == offer["root"]
    assert receipt["contract"]["project_id"] == offer["project_id"]
    assert receipt["contract"]["member_id"] == offer["member_id"]
    assert receipt["contract"]["attempt_id"] == body["attempt_id"]
    assert set(receipt["contract"]["action_classes"]) == set(offer["action_classes"])
    assert receipt["approved_by"] == "user" and receipt["revoked"] is False
    assert receipt["active"] is True  # Historical installation receipt; the live result above is empty.


def test_expiry_is_reported_from_live_permission_scope(direct_member):
    client, manager, engine, sid, _item = _pending(direct_member)
    body = _quote(client, sid)
    assert client.post(_url(sid, "/grant"), json=body).json()["ok"]
    engine._bounded_work_install.authority._clock = lambda: float("inf")
    assert not client.get(_url(sid)).json()["bounded_work"]["active"]
    close_bounded_work(engine)


def test_actual_pending_grant_executes_first_isolated_call_and_closes(direct_member):
    client, manager, provider, pid, member = direct_member
    sid = manager.project_member_conversation(pid, member)["session_id"]
    engine = manager.get_engine(sid, approver=manager.inbox_approver(sid, "cowork"))
    root = engine.permissions.workspace_root
    (root / "material.txt").write_text("original material\n")
    turns = iter([
        AssistantTurn(tool_calls=[ToolCall(id="first", name="run_shell",
                                          arguments={"command": "cat material.txt"})]),
        AssistantTurn(tool_calls=[ToolCall(id="write", name="write_file", arguments={
            "path": "result.txt", "content": "original material\n"})]),
        AssistantTurn(text="结果已整理好。", finish_reason="stop"),
    ])
    provider.complete = lambda **_kwargs: next(turns)

    async def scenario():
        manager.mark_running(sid)
        async def run():
            return [event async for event in engine.run("把材料整理成结果，保留原稿。")]
        task = asyncio.create_task(run())
        try:
            for _ in range(300):
                state = manager.session_bounded_work(sid)
                if state["available"]:
                    break
                if task.done():
                    pytest.fail(f"turn ended without a work offer: {await task}")
                await asyncio.sleep(.01)
            else:
                pytest.fail("the current approval never offered bounded work")
            body = {k: state["offer"][k] for k in ("attempt_id", "context_id", "prompt_id")}
            result = await manager.grant_session_bounded_work(sid, body)
            assert result["ok"] and result["approval_resolved"]
            events = await asyncio.wait_for(task, 8)
            assert (root / "result.txt").read_text() == "original material\n", events
            assert (root / "material.txt").read_text() == "original material\n"
        finally:
            engine.request_interrupt()
            manager._interrupt_session_prompts(sid)
            if not task.done():
                await asyncio.wait_for(task, 3)
            close_bounded_work(engine)
            manager.mark_idle(sid)
    asyncio.run(scenario())
    assert client.get(_url(sid)).json()["bounded_work"] is None
