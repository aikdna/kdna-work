"""Attended dispatch of a named existing plan through the actual project runner."""

from __future__ import annotations

import os
import threading
from urllib.parse import quote

import pytest

import test_member_task_supplement_contract as fixtures
from coworker.permissions import Mode
from coworker.providers import AssistantTurn
from coworker.risk import RiskClass
from coworker.tools.kdna_library import KdnaLibrary
from coworker.tools.member_planned_tasks import _judgment_request
from coworker.tools.registry import ToolExecutionError
from test_task_judgment import NOW, draft, requires_cli


harness = fixtures.harness
LIST = "list_planned_project_tasks"
START = "start_planned_project_task"
ASSET_TITLE = "纸质杂志归还约定"
ASSET_REQUEST = f"请让钱畅根据《{ASSET_TITLE}》1.0.0 里关于杂志归还时间的规定，启动《聊天试排》"


def _seed(h, title="读书会", *, more=False):
    service = h["manager"].project_service()
    project = service.start_project(title, workspace=str(h["workspace"]))
    service.plan_roles(project.id, [
        {"id": "writer", "title": "整理材料", "kind": "specialist"},
        {"id": "reader", "title": "摘录", "kind": "specialist"},
        {"id": "review", "title": "独立复核", "kind": "reviewer"},
    ])
    author = service.add_member(project.id, name="林青", role_id="writer", force_new=True)["agent"]
    alternate = service.add_member(project.id, name="赵宁", role_id="reader", force_new=True)["agent"]
    reviewer = service.add_member(project.id, name="顾山", role_id="review", force_new=True)["agent"]
    tasks = [service.dispatch(project.id, frm="user", to=author.id, title="整理提纲",
                              instructions="整理本轮读书会提纲。", criteria=["可逐条打开提纲"])["task"]]
    tasks.append(service.dispatch(project.id, frm="user", to=reviewer.id, title="核对提纲")["task"])
    if more:
        tasks.append(service.dispatch(project.id, frm="user", to=alternate.id, title="摘录原文")["task"])
    return project, tasks, alternate


def _conversation(h, project, member_id=None):
    manager = h["manager"]
    sid = manager.project_member_conversation(project.id, member_id or project.coordinator_agent_id)["session_id"]
    engine = manager.get_engine(sid)
    return sid, engine


def _args(task):
    return {"task_id": task.id, "expected_assignee": task.assignee, "expected_attempt": ""}


def _turn(h, client, sid, text, script, *, approval="once", before_approval=None):
    h["provider"].queue = list(script)
    approvals = []
    with client.websocket_connect(f"/ws/session/{quote(sid, safe='')}") as ws:
        assert ws.receive_json()["data"]["session_id"] == sid
        ws.send_json({"type": "user_message", "text": text, "client_message_id": "coordinator-launch"})
        for _ in range(160):
            frame = ws.receive_json()
            assert frame["type"] not in {"input_rejected", "error"}, frame
            data = frame.get("data", {})
            if frame["type"] == "permission_required" and data.get("prompt_id"):
                approvals.append(data)
                if before_approval:
                    before_approval(data)
                ws.send_json({"type": "approval", "decision": approval, "prompt_id": data["prompt_id"]})
            if frame["type"] == "turn_done":
                break
        else:
            pytest.fail("coordinator turn did not end")
    history = h["manager"].session_store.load(sid).messages
    return history, approvals


def test_only_the_named_coordinator_conversation_offers_planned_task_tools(harness):
    h = harness
    project, tasks, _ = _seed(h)
    _, coordinator = _conversation(h, project)
    _, writer = _conversation(h, project, tasks[0].assignee)
    assert {LIST, START} <= set(coordinator.registry.names())
    assert not {LIST, START} & set(writer.registry.names())
    assert {fixtures.DISCOVER, fixtures.RECORD} <= set(writer.registry.names())


def test_auto_mode_still_asks_once_and_returns_only_the_durable_named_claim(harness):
    h = harness
    project, (author, review, second), _ = _seed(h, more=True)
    sid, engine = _conversation(h, project)
    assert {LIST, START} <= set(engine.registry.names())
    engine.permissions.mode = Mode.AUTO
    release_author = threading.Event()
    original_complete = h["provider"].complete

    def complete(**request):
        if any(m.get("role") == "user" and str(m.get("content", "")).startswith("完成以下项目任务。")
               for m in request["messages"]):
            assert release_author.wait(5), "the coordinator waited for the model instead of the claim"
            return AssistantTurn(text="读书会提纲：先阅读，再按议题讨论。", finish_reason="stop")
        return original_complete(**request)

    h["provider"].complete = complete

    def choose(messages, tools):
        assert START in {tool["function"]["name"] for tool in tools}
        rows = {row["task_id"]: row for row in fixtures.tool_result(messages, "plans")["tasks"]}
        assert rows[author.id]["assignee"] == author.assignee and rows[author.id]["startable"] is True
        assert rows[review.id]["reason"] == "project_review_source_required"
        with pytest.raises(ToolExecutionError) as refused:
            engine.registry.execute(START, _args(author))
        assert refused.value.payload["error"] == "project_planned_task_one_confirmation_required"
        return fixtures.call(START, _args(author), "start")

    def acknowledge(messages, _tools):
        result = fixtures.tool_result(messages, "start")
        stored = fixtures.project(h, project.id).task(author.id)
        assert result["started"] is True and result["attempt"] == stored.runs[-1]["session_id"]
        assert stored.status == "running" and not stored.report
        assert not fixtures.project(h, project.id).task(review.id).runs
        release_author.set()
        return fixtures.call(START, _args(second), "second")

    def done(messages, _tools):
        result = fixtures.tool_result(messages, "second")
        assert "project_planned_task_already_launched_this_turn" in str(result)
        return AssistantTurn(text="任务已启动。", finish_reason="stop")

    def before_approval(data):
        assert data["name"] == START and data["arguments"] == _args(author)
        assert not fixtures.project(h, project.id).task(author.id).runs

    with h["client"] as client:
        try:
            _, approvals = _turn(h, client, sid, f"启动已排的整理提纲 {author.id}。",
                [fixtures.call(LIST, {}, "plans"), choose, acknowledge, done], before_approval=before_approval)
            assert len(approvals) == 1
        finally:
            release_author.set()
        client.portal.call(h["manager"].wait_for_chain_jobs)

    finished = fixtures.project(h, project.id)
    stored = finished.task(author.id)
    assert len(stored.runs) == 1 and stored.status == "reported" and not stored.review
    assert stored.report["author"] == author.assignee
    assert stored.report["attempt"] == stored.runs[0]["session_id"]
    assert not finished.task(review.id).runs
    assert not finished.task(second.id).runs


@pytest.mark.parametrize("case", ["other-project", "review", "ambiguous", "stale-attempt", "handoff", "always", "read-only"])
def test_unsafe_launches_do_not_create_attempts(harness, case):
    h = harness
    project, tasks, alternate = _seed(h, more=case == "ambiguous")
    author, review = tasks[:2]
    sid, engine = _conversation(h, project)
    assert START in engine.registry.names()
    engine.permissions.mode = Mode.AUTO
    if case == "read-only":
        engine.permissions.mode = Mode.DISCUSS
        engine.permissions.risk_overrides = lambda name: RiskClass.READ if name == START else None
    target = review if case == "review" else author
    if case == "other-project":
        _, foreign, _ = _seed(h, "另一个项目")
        target = foreign[0]
    args = _args(target)
    if case == "stale-attempt":
        args["expected_attempt"] = "stale-attempt"
    expected = 1 if case in {"always", "handoff"} else 0

    def before_approval(_data):
        if case == "handoff":
            h["manager"].project_service().handoff_task(project.id, author.id, to=alternate.id,
                                                         decided_by="user", reason="确认前主办人已变更")

    with h["client"] as client:
        history, approvals = _turn(h, client, sid, "从这个计划启动一项任务。",
            [fixtures.call(START, args, "rejected"), AssistantTurn(text="请核对任务。", finish_reason="stop")],
            approval="always_tool" if case == "always" else "once", before_approval=before_approval)
        assert len(approvals) == expected
    assert fixtures.tool_result(history, "rejected").get("error")
    assert all(not task.runs for task in fixtures.project(h, project.id).tasks)
    assert START not in engine.permissions.session_allow_tools


@pytest.mark.parametrize("change", ["assignee", "coordinator", "blocker"])
def test_claim_rechecks_the_current_plan_after_confirming(harness, monkeypatch, change):
    h = harness
    manager = h["manager"]
    project, tasks, alternate = _seed(h, more=True)
    author, _, next_task = tasks
    sid, engine = _conversation(h, project)
    engine.permissions.mode = Mode.AUTO
    real_get_engine = manager.get_engine
    changed = False

    def get_engine(session_id, *args, **kwargs):
        nonlocal changed
        if session_id.split("#")[:3] == [project.id, author.assignee, author.id]:
            assert not changed

            def update(current):
                if change == "assignee":
                    current.task(author.id).assignee = alternate.id
                elif change == "coordinator":
                    current.coordinator_agent_id = alternate.id
                else:
                    blocker = current.task(next_task.id)
                    blocker.role_id = current.task(author.id).role_id
                    current.tasks.remove(blocker)
                    current.tasks.insert(0, blocker)

            manager.project_service().store.save_with_retry(project.id, update)
            changed = True
        return real_get_engine(session_id, *args, **kwargs)

    monkeypatch.setattr(manager, "get_engine", get_engine)
    with h["client"] as client:
        history, approvals = _turn(h, client, sid, f"请启动 {author.id}。", [
            fixtures.call(START, _args(author), "stale-claim"),
            AssistantTurn(text="请核对计划。", finish_reason="stop"),
        ])
        assert len(approvals) == 1 and changed
    result = fixtures.tool_result(history, "stale-claim")
    assert result.get("error") and not result.get("started")
    assert all(not row.runs for row in fixtures.project(h, project.id).tasks)


def _manual_wizard(h, client, *, same_title=False, author_name="李岚", author_duty="起草一页交接简报"):
    review_duty = author_duty if same_title else "独立核对实际初稿"
    response = client.post("/v1/projects/plan", json={
        "requirement": f"由{author_name}起草实际初稿，陈实独立核对这份初稿。",
        "title": "读书会交接简报",
        "workspace": str(h["workspace"]),
        "employees": [
            {"name": author_name, "duty": author_duty, "tenure": "project"},
            {"name": "陈实", "duty": review_duty, "tenure": "project"},
        ],
    }).json()
    assert response["ok"], response
    plan_id = response["plan"]["id"]
    assert client.post(f"/v1/projects/plans/{plan_id}/confirm").json()["ok"]
    applied = client.post(f"/v1/projects/plans/{plan_id}/apply").json()
    assert applied["ok"], applied
    project = fixtures.project(h, applied["project"]["id"])
    assert [project.agent(row.assignee).kind for row in project.tasks] == ["specialist", "specialist"]
    return project, project.tasks


def _check_versioned_approval(h, library, text, *, require_selection, after_card=None, reference=None, model_hint=False):
    h["manager"]._kdna_library = library
    with h["client"] as client:
        project, (target, _) = _manual_wizard(h, client, author_name="钱畅", author_duty="聊天试排")
        sid, engine = _conversation(h, project)
        engine.permissions.mode = Mode.AUTO
        args = _args(target)
        if model_hint:
            args["choose_judgment"] = True

        def verify_card(card):
            assert card["name"] == START and card["arguments"] == args
            if require_selection:
                assert card["reason"] == "project_planned_task_judgment_selection_required"
                if reference is not None:
                    assert card["planned_judgment"] == reference
            else:
                assert card["reason"].startswith("确认让 钱畅")
                assert "planned_judgment" not in card
            if after_card:
                after_card()

        history, approvals = _turn(h, client, sid, text, [
            fixtures.call(START, args, "title-and-version"),
            AssistantTurn(text="已处理。", finish_reason="stop"),
        ], approval="once" if require_selection else "deny", before_approval=verify_card)
        assert len(approvals) == 1
        assert not fixtures.tool_result(history, "title-and-version").get("started")
        assert all(row.status == "queued" and not row.runs for row in fixtures.project(h, project.id).tasks)


@requires_cli
def test_natural_title_and_exact_version_with_a_real_public_asset(harness, tmp_path):
    from coworker.tools.kdna_authoring import create_from_draft

    library = KdnaLibrary(tmp_path / "created-public-assets")
    created = create_from_draft(dict(draft(), title=ASSET_TITLE, version="1.0.0"), language="zh",
                                library=library, work_dir=tmp_path / "create", now=NOW)
    assert created["ok"], created
    entry, = library.assets()
    assert entry["title"] == ASSET_TITLE and entry["version"] == "1.0.0" and not entry.get("protected")
    _check_versioned_approval(harness, library, ASSET_REQUEST, require_selection=True,
                              reference={"title": ASSET_TITLE, "version_mode": "exact", "version": "1.0.0"})


@requires_cli
@pytest.mark.parametrize(("suffix", "version_mode"), [("", "choose"), ("最新版", "latest"), ("1.9.0", "exact")])
def test_named_public_asset_enters_picker_without_a_model_hint(harness, tmp_path, suffix, version_mode):
    from coworker.tools.kdna_authoring import create_from_draft

    library = KdnaLibrary(tmp_path / "public-assets")
    published = os.environ.get("COWORKER_TEST_NAMED_PUBLIC_ASSET")
    if published:
        installed = library.install(published, source="official-pack", validator="native")
    else:
        installed = create_from_draft(dict(draft(), title=ASSET_TITLE, version="1.0.0"), language="zh",
                                      library=library, work_dir=tmp_path / "create", now=NOW)
    assert installed["ok"], installed
    entry, = library.assets()
    catalog = library.native_read(entry["asset_id"], entry["version"], mode="catalog")
    assert catalog["ok"] and catalog["catalog"]
    assert not entry.get("protected") and entry["version"] != "1.9.0"
    title = entry["title"]
    reference = {"title": title, "version_mode": version_mode}
    if version_mode == "exact":
        reference["version"] = suffix
    text = f"请让钱畅根据《{title}》{suffix}的规定，启动《聊天试排》。"
    _check_versioned_approval(harness, library, text, require_selection=True, reference=reference)


@pytest.mark.parametrize(("text", "version", "protected", "model_hint"), [
    (ASSET_REQUEST, "1.0.0", False, False),
    (f"请让钱畅根据{ASSET_TITLE} v1.0.0 里的规定启动《聊天试排》。", "1.0.0", False, False),
    (ASSET_REQUEST.replace("1.0.0", "1.0.0-preview"), "1.0.0-preview", False, False),
    (ASSET_REQUEST.replace(ASSET_TITLE, f"草案{ASSET_TITLE}"), "", False, False),
    (ASSET_REQUEST, "", True, False),
    (f"请让钱畅启动《聊天试排》，这次不使用判断，只提一下《{ASSET_TITLE}》1.0.0。", "", False, True),
    (f"请让钱畅启动《聊天试排》，这次不使用《{ASSET_TITLE}》的规定。", "", False, True),
    (f"请让钱畅启动《聊天试排》。项目背景里提到《{ASSET_TITLE}》。", "", False, False),
])
def test_natural_title_matching_in_the_local_public_catalog(harness, tmp_path, text, version, protected, model_hint):
    library = KdnaLibrary(tmp_path / "indexed-assets")
    entries = [{"title": ASSET_TITLE, "version": "1.0.0", "asset_id": f"asset:fixture-{index}",
                "protected": protected, "state": "enabled"} for index in range(2)]
    library._write_index(dict(library._blank_index(), assets=entries))
    # Ambiguous coordinates still enter the picker. Once shown, an index
    # change cannot turn that prompt into a usable direct approval.
    reference = {"title": ASSET_TITLE, "version_mode": "exact", "version": version} if version else None
    _check_versioned_approval(harness, library, text, require_selection=bool(version), reference=reference,
                              after_card=(lambda: library._write_index(library._blank_index())) if version else None,
                              model_hint=model_hint)


def test_plain_launch_does_not_open_the_asset_library():
    def unexpected_library():
        pytest.fail("ordinary task wording should not open the judgment library")

    assert _judgment_request("请让钱畅启动《聊天试排》。", False, unexpected_library) == (False, None)
    assert _judgment_request("请启动这条任务并汇总用户需求。", False, unexpected_library) == (False, None)
    assert _judgment_request("请启动这条任务，这次不使用判断。", True, unexpected_library) == (False, None)


def test_latest_can_precede_the_named_title(tmp_path):
    library = KdnaLibrary(tmp_path / "indexed-assets")
    title = "Magazine returns"
    entries = [{"title": title, "version": "1.0.0", "asset_id": "asset:fixture", "state": "enabled"}]
    library._write_index(dict(library._blank_index(), assets=entries))
    required, reference = _judgment_request(
        f'Please start the task using the latest version of "{title}".', False, lambda: library)
    assert required and reference == {"title": title, "version_mode": "latest"}


@pytest.mark.parametrize(("text", "selection_hint"), [
    ("请按我在对话中提到的版本 1.0.0 和判断 judgment:return-time 让李岚从正式计划启动。", False),
    ("请李岚使用指定的 KDNA 判断再启动。", False),
    ("Please let 李岚 start with a KDNA judgment.", False),
    ("请李岚先起草，按刚说过的那套约定来。", True),
])
def test_named_launch_with_a_requested_judgment_needs_the_exact_task_picker(harness, text, selection_hint):
    h = harness
    with h["client"] as client:
        project, (author, review) = _manual_wizard(h, client)
        sid, engine = _conversation(h, project)
        engine.permissions.mode = Mode.AUTO
        args = _args(author)
        if selection_hint:
            args["choose_judgment"] = True

        def verify_card(card):
            assert card["name"] == START and card["arguments"] == args
            assert card["reason"] == "project_planned_task_judgment_selection_required"
            assert not fixtures.project(h, project.id).task(author.id).runs

        # Simulate an old client or direct WS answer trying the formerly allowed route.
        history, approvals = _turn(h, client, sid, text, [
            fixtures.call(START, args, "named-judgment"),
            AssistantTurn(text="请选择该任务的准确判断版本。", finish_reason="stop"),
        ], approval="once", before_approval=verify_card)
        assert len(approvals) == 1
        result = fixtures.tool_result(history, "named-judgment")
        assert not result.get("started")
        stored = fixtures.project(h, project.id)
        assert [task.id for task in stored.tasks] == [author.id, review.id]
        assert all(task.status == "queued" and not task.runs for task in stored.tasks)


@pytest.mark.parametrize("reference", ["member", "title", "skip-zh", "skip-en", "skip-named", "background-title"])
def test_manual_wizard_starts_only_the_uniquely_named_task_after_one_confirmation(harness, reference):
    h = harness
    manager = h["manager"]
    original_complete = h["provider"].complete

    def complete(**request):
        if any(m.get("role") == "user" and str(m.get("content", "")).startswith("完成以下项目任务。")
               for m in request["messages"]):
            return AssistantTurn(text="交接简报：周五四点，材料准备齐全。", finish_reason="stop")
        return original_complete(**request)

    h["provider"].complete = complete
    if reference in {"skip-named", "background-title"}:
        library = KdnaLibrary(h["state"] / "indexed-assets")
        entries = [{"title": ASSET_TITLE, "version": "1.0.0", "asset_id": "asset:fixture", "state": "enabled"}]
        library._write_index(dict(library._blank_index(), assets=entries))
        manager._kdna_library = library
    with h["client"] as client:
        project, (author, review) = _manual_wizard(h, client)
        sid, engine = _conversation(h, project)
        engine.permissions.mode = Mode.AUTO
        text = {"member": "请李岚先起草。", "title": f"请启动《{author.title}》。",
                "skip-zh": "请李岚先起草，这次不使用判断。",
                "skip-en": "Please let 李岚 start without a KDNA judgment.",
                "skip-named": f"请李岚先起草，这次不使用《{ASSET_TITLE}》。",
                "background-title": f"请李岚先起草。项目背景里提到《{ASSET_TITLE}》。"}[reference]
        args = _args(author)
        if reference.startswith("skip-"):
            args["choose_judgment"] = True  # An over-eager model cannot override the user's explicit choice.
        history, approvals = _turn(h, client, sid, text, [
            fixtures.call(START, args, "named-start"),
            AssistantTurn(text="已处理。", finish_reason="stop"),
        ])
        assert len(approvals) == 1 and approvals[0]["arguments"] == args
        assert approvals[0]["reason"].startswith("确认让 李岚")
        assert fixtures.tool_result(history, "named-start")["started"] is True
        client.portal.call(manager.wait_for_chain_jobs)
        finished = fixtures.project(h, project.id)
        assert len(finished.task(author.id).runs) == 1 and finished.task(author.id).status == "reported"
        assert not finished.task(review.id).runs


@pytest.mark.parametrize("ambiguous", ["two-members", "same-name", "same-title", "other-member"])
def test_manual_wizard_ambiguous_labels_cannot_reach_approval(harness, ambiguous):
    h = harness
    manager = h["manager"]
    with h["client"] as client:
        project, (author, review) = _manual_wizard(h, client, same_title=ambiguous == "same-title")
        if ambiguous == "same-name":
            # Older project data may contain this even though today's wizard rejects it.
            manager.project_service().store.save_with_retry(
                project.id, lambda current: setattr(current.agent(review.assignee), "name", "李岚"))
        text = {"two-members": "请李岚和陈实开始。", "same-name": "请李岚开始。",
                "same-title": f"请启动《{author.title}》。", "other-member": "请陈实开始。"}[ambiguous]
        sid, engine = _conversation(h, project)
        engine.permissions.mode = Mode.AUTO
        history, approvals = _turn(h, client, sid, text, [
            fixtures.call(START, _args(author), "ambiguous-start"),
            AssistantTurn(text="请明确一个任务。", finish_reason="stop"),
        ])
        assert not approvals
        refusal = fixtures.tool_result(history, "ambiguous-start")
        assert "project_planned_task_user_selection_required" in str(refusal)
    assert all(not row.runs for row in fixtures.project(h, project.id).tasks)


def test_named_selection_remains_unique_at_formal_claim(harness, monkeypatch):
    h = harness
    manager = h["manager"]
    with h["client"] as client:
        project, (author, review) = _manual_wizard(h, client)
        sid, engine = _conversation(h, project)
        engine.permissions.mode = Mode.AUTO
        original_get_engine = manager.get_engine

        def get_engine(session_id, *args, **kwargs):
            if session_id.split("#")[:3] == [project.id, author.assignee, author.id]:
                manager.project_service().store.save_with_retry(
                    project.id, lambda current: setattr(current.agent(review.assignee), "name", "李岚"))
            return original_get_engine(session_id, *args, **kwargs)

        monkeypatch.setattr(manager, "get_engine", get_engine)
        history, approvals = _turn(h, client, sid, "请李岚先起草。", [
            fixtures.call(START, _args(author), "named-race"),
            AssistantTurn(text="请重新选择。", finish_reason="stop"),
        ])
        assert len(approvals) == 1
    assert fixtures.tool_result(history, "named-race")["error"] == "project_planned_task_user_selection_required"
    assert all(not row.runs for row in fixtures.project(h, project.id).tasks)
