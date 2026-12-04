"""Independent review uses real project identities/files and frozen source evidence.

The routing tests replace only the authority configurator; the sandbox's actual
write/egress refusal is tested separately by project_authority's tests.
"""
import asyncio
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from coworker.assistant_project_review import (
    CONTRACT_REMINDER,
    assessment,
    contract_reminder,
    needs_contract_correction,
    prepare_review,
    source_manifest,
)
from coworker.providers import AssistantTurn, ToolCall
from coworker.projects import ProjectError
from test_assistant_runtime import setup, until
from test_assistant_project_tools import main, invoke, ARGS
from test_assistant_task_awareness import scope


def assert_contract(project):
    import importlib.util
    path = Path(__file__).resolve().parents[2] / "scripts" / "check_project_contract.py"
    spec = importlib.util.spec_from_file_location("review_project_schema_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.validate(project.storage_dict(), json.loads(module.SCHEMA_PATH.read_text()))
    if any(task.review for task in project.tasks):
        module.check_review_records(project.storage_dict())


@pytest.fixture
def routing_authority(monkeypatch):
    seen = []
    def configure(engine, **kwargs):
        seen.append(kwargs)
    monkeypatch.setitem(sys.modules, "coworker.project_authority", SimpleNamespace(configure_project_authority=configure))
    return seen


async def settle(s):
    for _ in range(400):
        for item in s.manager.inbox.pending():
            if item.kind == "approval":
                with scope(s):
                    await s.manager.resolve_inbox(item.id, "allow", via="in_app")
        if not s.manager.assistant_project_runtime.jobs:
            return
        await asyncio.sleep(.01)
    raise AssertionError("project did not settle")


def implementation_and_review(text="def total(items):\n    return sum(items)\n"):
    return [
        AssistantTurn(tool_calls=[ToolCall("write", "write_file", {"path": "tool.py", "content": text})]),
        AssistantTurn(text="已实现费用汇总。"),
        AssistantTurn(tool_calls=[ToolCall("read", "read_file", {"path": "source/tool.py"})]),
        # Actual tiny subprocess, no packages/server/model/network.
        AssistantTurn(tool_calls=[ToolCall("check", "run_shell", {"command":
            "python3 -c \"import runpy; m=runpy.run_path('source/tool.py'); assert m['total']([3, 7]) == 10\""})]),
        AssistantTurn(text=json.dumps({"verdict": "pass", "checks": [{"criterion": "说明来源", "method": "execution", "expected": "3+7=10",
            "observed": "独立运行结果10", "evidence_ids": ["read", "check"]}], "findings": []})),
    ]


def test_serial_review_has_distinct_identity_and_byte_binding(setup, routing_authority):
    s = setup
    sid, engine = main(s)
    s.provider.turns = implementation_and_review()
    async def go():
        out = await invoke(s, engine, "delegate_project_task", {**ARGS, "independent_review": True})
        await settle(s)
        return (await invoke(s, engine, "inspect_owned_projects", {"project_id": out["project"]["project_id"]}))["project"]
    result = asyncio.run(go())
    with scope(s):
        project = s.manager.project_service().store.get(result["project_id"])
    task = project.tasks[0]
    assert_contract(project)
    assert len(task.runs) == 2
    assert task.runs[0]["session_id"].split("#")[1] == task.assignee
    assert task.runs[1]["session_id"].split("#")[1] == project.assistant_review_member != task.assignee
    assert task.review["assignee_session"] == task.runs[0]["session_id"]
    assert task.review["source_sha256"] == task.runs[1]["source_sha256"]
    assert task.review["source_reads"] == ["tool.py"]
    assert len(task.review["validation_commands"]) == 1
    assert task.review["verdict"] == "assessment_recorded" and not task.review["accepted"]
    assert task.review["declared_verdict"] == "pass" and not task.review["machine_verified"]
    assert task.status == "reported" and task.report["detail"].startswith("已实现")
    assert Path(project.workspace).parent.name == ".assistant-projects"
    assert project.assistant_source_workspace == s.manager.session_store.load(sid).workspace
    assert routing_authority[0]["reviewer"] and not routing_authority[0]["trusted"]
    review_record = s.manager.session_store.load(task.runs[1]["session_id"])
    assert review_record.employee_id == project.assistant_review_member
    assert not s.manager.employees.list()  # project-scoped roles, not fake resident employees


def test_a_reviewer_that_wrote_prose_gets_exactly_one_contract_turn(setup, routing_authority):
    """WF-21 first half (Owner 2026-09-25, live delivery chain): the reviewer read the frozen
    sources and ran the tool, then wrote its conclusion as prose. The gate refused it (nothing to
    link) and the person saw only 独立验证不足 — the conclusion was fine, its packaging was not. The
    host now asks once, in the same reviewer session, for the same conclusion in the contract; a
    second prose answer still refuses with its named reason (no nagging, no shape relaxation of the
    contents)."""
    s = setup
    sid, engine = main(s)
    turns = implementation_and_review()
    turns[-1] = AssistantTurn(text="我读了 source/tool.py，也独立跑了一遍 3+7=10，结论是没问题。")
    turns.append(AssistantTurn(text=json.dumps({"verdict": "pass", "checks": [
        {"criterion": "说明来源", "method": "execution", "expected": "3+7=10", "observed": "独立运行结果10",
         "evidence_ids": ["read", "check"]}], "findings": []})))
    s.provider.turns = turns
    async def go():
        out = await invoke(s, engine, "delegate_project_task", {**ARGS, "independent_review": True})
        await settle(s)
        return out["project"]["project_id"]
    project_id = asyncio.run(go())
    with scope(s):
        project = s.manager.project_service().store.get(project_id)
    review = project.tasks[0].review
    assert review["verdict"] == "assessment_recorded"
    assert review["evidence_linked"] is True
    assert review["link_reason"] is None
    assert review["source_reads"] == ["tool.py"] and review["validation_commands"]
    assert [turn for turn in s.provider.turns] == []          # exactly one corrective turn, consumed


def test_claimed_pass_without_reading_or_running_is_unverified(setup, routing_authority):
    s = setup
    _, engine = main(s)
    s.provider.turns = [AssistantTurn(text="已实现"),
                        AssistantTurn(text='{"verdict":"pass","checks":["作者说已通过"],"findings":[]}')]
    async def go():
        out = await invoke(s, engine, "delegate_project_task", {**ARGS, "independent_review": True})
        await settle(s)
        return (await invoke(s, engine, "inspect_owned_projects", {"project_id": out["project"]["project_id"]}))["project"]
    result = asyncio.run(go())
    assert result["review"]["verdict"] == "unverified"
    assert not result["accepted"] and not result["review"]["source_reads"]


def test_feedback_keeps_implementer_and_marks_previous_check_stale(setup, routing_authority):
    s = setup
    _, engine = main(s)
    s.provider.turns = implementation_and_review()
    async def go():
        out = await invoke(s, engine, "delegate_project_task", {**ARGS, "independent_review": True})
        await settle(s)
        pid = out["project"]["project_id"]
        with scope(s):
            before = s.manager.project_service().store.get(pid)
        old = copy.deepcopy(before.tasks[0].runs)
        s.provider.turns = implementation_and_review("def total(items):\n    return sum(items)\n# revised\n")
        await invoke(s, engine, "continue_project_task", dict(project_id=pid,
            base_attempt=old[-1]["session_id"], request_key="revision-001", feedback="保留汇总，补修订说明"))
        with scope(s):
            running = s.manager.project_service().store.get(pid)
        assert running.tasks[0].review["stale"] is True
        assert running.tasks[0].runs[-1]["session_id"].split("#")[1] == before.tasks[0].assignee
        await settle(s)
        with scope(s):
            after = s.manager.project_service().store.get(pid)
        assert after.tasks[0].runs[:2] == old
        assert len(after.tasks[0].runs) == 4
        assert after.tasks[0].review["stale"] is False
        assert after.tasks[0].review["assignee_session"] == after.tasks[0].runs[2]["session_id"]
        assert_contract(after)
    asyncio.run(go())


def test_manifest_refuses_symlink_and_preserves_source(tmp_path):
    (tmp_path / "tool.py").write_text("original")
    workspace, manifest, digest = prepare_review(tmp_path, "attempt")
    assert len(digest) == 64 and source_manifest(Path(workspace) / "source") == manifest
    (Path(workspace) / "source" / "tool.py").write_text("changed")
    assert source_manifest(Path(workspace) / "source") != manifest
    assert (tmp_path / "tool.py").read_text() == "original"
    (tmp_path / "outside").symlink_to("/etc/passwd")
    with pytest.raises(ProjectError, match="symlink"):
        prepare_review(tmp_path, "second")


def test_input_copy_refuses_symlink_in_destination_without_outside_write(tmp_path):
    from coworker.assistant_project_review import input_manifest, copy_inputs
    original, destination, outside = (tmp_path / name for name in ("original", "destination", "outside"))
    (original / "nested").mkdir(parents=True)
    (original / "nested" / "data.csv").write_text("amount\n10\n")
    destination.mkdir()
    outside.mkdir()
    (destination / "nested").symlink_to(outside, target_is_directory=True)
    manifest = input_manifest(original, ["nested/data.csv"])
    with pytest.raises(ProjectError, match="copy_target"):
        copy_inputs(original, destination, manifest)
    assert not list(outside.iterdir())


def test_report_only_and_failed_commands_cannot_supply_check_evidence(tmp_path):
    manifest = [{"path": "tool.py", "bytes": 1, "sha256": "x"}]
    messages = [{"role": "assistant", "tool_calls": [
        {"id": "read", "function": {"name": "read_file", "arguments": '{"path":"report.md"}'}},
        {"id": "run", "function": {"name": "run_shell", "arguments": '{"command":"false"}'}}]},
        {"role": "tool", "tool_call_id": "read", "_display": {"tool_status": "ok"}, "content": '{"content":"author passed"}'},
        {"role": "tool", "tool_call_id": "run", "_display": {"tool_status": "ok"}, "content": '{"exit_code":1}'}]
    result = assessment('{"verdict":"pass"}', messages, source=tmp_path / "source", manifest=manifest)
    assert result["verdict"] == "unverified" and not result["source_reads"] and not result["validation_commands"]


def test_readme_plus_true_is_not_verified_and_inspection_is_not_forced_to_run(tmp_path):
    source = tmp_path / "source"
    manifest = [{"path": "README.md", "bytes": 1, "sha256": "x"}]
    messages = [{"role": "assistant", "tool_calls": [
        {"id": "read", "function": {"name": "read_file", "arguments": '{"path":"source/README.md"}'}},
        {"id": "run", "function": {"name": "run_shell", "arguments": '{"command":"true"}'}}]},
        {"role": "tool", "tool_call_id": "read", "_display": {"tool_status": "ok"}, "content": "author says passed"},
        {"role": "tool", "tool_call_id": "run", "_display": {"tool_status": "ok"}, "content": '{"exit_code":0}'}]
    counterexample = assessment('{"verdict":"pass","checks":[]}', messages,
                               source=source, manifest=manifest, criteria=["说明来源"])
    assert counterexample["verdict"] == "unverified" and not counterexample["machine_verified"]
    report = {"verdict": "pass", "checks": [{"criterion": "说明来源", "method": "inspection",
              "expected": "来源标注可追溯", "observed": "页尾列出来源", "evidence_ids": ["read"]}]}
    inspected = assessment(json.dumps(report), messages[:-1], source=source, manifest=manifest, criteria=["说明来源"])
    assert inspected["verdict"] == "assessment_recorded" and not inspected["machine_verified"]
    assert not inspected["validation_commands"]  # content review need not run a meaningless command
    report["checks"][0]["evidence_ids"] = ["made-up-call"]
    assert assessment(json.dumps(report), messages, source=source, manifest=manifest,
                      criteria=["说明来源"])["verdict"] == "unverified"


def test_a_contract_wrapped_in_prose_still_links(tmp_path):
    """WF-21, second half (Owner 2026-09-25, from the live delivery chain): the reviewer really did
    read the sources and run the tool, and the review still landed on `unverified` because the link
    gate could only see a reply that was *exactly* JSON. A person reading that sees only 独立验证不足
    — the evidence existed and was thrown away on packaging. The contract is now harvested from a
    fenced block or a brace-balanced object anywhere in the reply; what the object must contain is
    unchanged (so a shape-relaxed reply with no `checks` still refuses, with its named reason)."""
    source = tmp_path / "source"
    manifest = [{"path": "README.md", "bytes": 1, "sha256": "x"}]
    messages = [{"role": "assistant", "tool_calls": [
        {"id": "read", "function": {"name": "read_file", "arguments": '{"path":"source/README.md"}'}}]},
        {"role": "tool", "tool_call_id": "read", "_display": {"tool_status": "ok"}, "content": "来源：官网"}]
    contract = {"verdict": "pass", "checks": [{"criterion": "说明来源", "method": "inspection",
                "expected": "来源标注可追溯", "observed": "页尾列出来源", "evidence_ids": ["read"]}]}
    wrapped = (
        "我读完了 source/README.md，来源标注可追溯。\n\n```json\n"
        + json.dumps(contract, ensure_ascii=False) + "\n```\n以上为本次结论。"
    )
    linked = assessment(wrapped, messages, source=source, manifest=manifest, criteria=["说明来源"])
    assert linked["verdict"] == "assessment_recorded" and linked["evidence_linked"]
    bare = assessment("结论如下：" + json.dumps(contract, ensure_ascii=False),
                      messages, source=source, manifest=manifest, criteria=["说明来源"])
    assert bare["verdict"] == "assessment_recorded"
    silent = assessment("我读了 README.md，感觉没问题。",
                        messages, source=source, manifest=manifest, criteria=["说明来源"])
    assert silent["verdict"] == "unverified" and silent["link_reason"] == "no_checks"
    assert silent["link_reason_text"]


def test_unverified_review_names_the_missing_evidence_class(tmp_path):
    """WF-21: a review that really ran can still be recorded unverified — and then the record must
    say which class of evidence is missing. Old behaviour carried no reason at all, so the user only
    saw 独立验证不足 and could not tell whether to chase the reviewer, the contract or the evidence."""
    source = tmp_path / "source"
    manifest = [{"path": "README.md", "bytes": 1, "sha256": "x"}]
    messages = [{"role": "assistant", "tool_calls": [
        {"id": "read", "function": {"name": "read_file", "arguments": '{"path":"source/README.md"}'}}]},
        {"role": "tool", "tool_call_id": "read", "_display": {"tool_status": "ok"},
         "content": "author says passed"}]

    def review(check):
        return json.dumps({"verdict": "pass", "checks": [check], "findings": []})

    # contract-shaped check: links, records an assessment, and carries no complaint
    good = assessment(review({"criterion": "说明来源", "method": "inspection", "expected": "可追溯",
                              "observed": "页尾列出来源", "evidence_ids": ["read"]}),
                      messages, source=source, manifest=manifest, criteria=["说明来源"])
    assert good["evidence_linked"] is True and good["verdict"] == "assessment_recorded"
    assert good["link_reason"] is None and good["link_reason_text"] == ""

    # evidence ids that this attempt never produced: the record must name that class
    unresolved = assessment(review({"criterion": "说明来源", "method": "inspection", "expected": "可追溯",
                                    "observed": "页尾列出来源", "evidence_ids": ["made-up-call"]}),
                            messages, source=source, manifest=manifest, criteria=["说明来源"])
    assert unresolved["verdict"] == "unverified" and unresolved["evidence_linked"] is False
    assert unresolved["link_reason"] == "unresolved_evidence"
    assert "证据编号" in unresolved["link_reason_text"]

    # no contract-shaped checks at all: also explained, in its own terms
    no_checks = assessment('{"verdict":"pass"}', messages, source=source, manifest=manifest,
                           criteria=["说明来源"])
    assert no_checks["link_reason"] == "no_checks"
    assert "核对项" in no_checks["link_reason_text"]


def test_explicit_inputs_and_feedback_materials_keep_originals(setup, routing_authority):
    s = setup
    sid, engine = main(s)
    original = Path(s.manager.session_store.load(sid).workspace)
    (original / "invoice.csv").write_text("category,amount\nfood,10\n")
    (original / "feedback.csv").write_text("category,amount\nfood,20\n")
    async def go():
        out = await invoke(s, engine, "delegate_project_task", {**ARGS, "input_files": ["invoice.csv"]})
        await settle(s)
        pid = out["project"]["project_id"]
        first = (await invoke(s, engine, "inspect_owned_projects", {"project_id": pid}))["project"]
        target = Path(first["workspace"])
        assert (target / "inputs/invoice.csv").read_bytes() == (original / "invoice.csv").read_bytes()
        args = dict(project_id=pid, base_attempt=first["latest_attempt"], request_key="materials-feedback",
                    feedback="追加第二份数据，保留第一份", input_files=["feedback.csv"])
        await invoke(s, engine, "continue_project_task", args)
        await settle(s)
        with scope(s):
            task = s.manager.project_service().store.get(pid).tasks[0]
        manifest = task.runs[-1]["continuation"]["input_files"]
        with scope(s):
            assert_contract(s.manager.project_service().store.get(pid))
        destination = target / "inputs/updates" / task.runs[-1]["continuation"]["request_id"] / "feedback.csv"
        assert manifest[0]["sha256"] and destination.read_bytes() == (original / "feedback.csv").read_bytes()
        assert (target / "inputs/invoice.csv").read_bytes() == (original / "invoice.csv").read_bytes()
        replay = await invoke(s, engine, "continue_project_task", args)
        assert not replay["started"]
    asyncio.run(go())


@pytest.mark.parametrize("kind", ["missing", "outside", "symlink", "secret"])
def test_input_refusals_have_no_project_side_effect(setup, kind, tmp_path):
    s = setup
    sid, engine = main(s)
    root = Path(s.manager.session_store.load(sid).workspace)
    relative = {"missing": "missing.csv", "outside": "../outside.csv", "symlink": "escape.csv", "secret": ".env"}[kind]
    (root / ".env").write_text("synthetic-secret-fixture")
    (tmp_path / "outside.csv").write_text("outside")
    (root / "escape.csv").symlink_to(tmp_path / "outside.csv")
    from coworker.tools.registry import ToolExecutionError
    async def go():
        with pytest.raises(ToolExecutionError, match="input_"):
            await invoke(s, engine, "delegate_project_task", {**ARGS, "input_files": [relative]})
    asyncio.run(go())
    assert not list(s.manager.project_service().store.root.glob("p*.json"))


def test_authority_http_revoke_is_durable_and_updates_are_unique(setup, routing_authority):
    from test_assistant_phone_contact import client
    s = setup
    _, engine = main(s)
    async def go():
        out = await invoke(s, engine, "delegate_project_task", {**ARGS, "execution_policy": "project-local-trusted"})
        await settle(s)
        return out["project"]["project_id"]
    pid = asyncio.run(go())
    api = client(s)
    response = api.get("/v1/super-assistant/project-authorities")
    assert response.status_code == 200
    assert response.json()["projects"][0]["can_revoke"]
    denied = api.post(f"/v1/super-assistant/project-authorities/{pid}/revoke", json={"context": "not-owner"})
    assert denied.status_code == 409
    revoked = api.post(f"/v1/super-assistant/project-authorities/{pid}/revoke", json={"context": s.ctx})
    assert revoked.status_code == 200, revoked.text
    assert api.get("/v1/super-assistant/project-authorities").json()["projects"][0]["execution_policy"] == "ask"
    updates = api.get("/v1/super-assistant/project-updates").json()["updates"]
    assert len(updates) == 1 and updates[0]["id"] == pid and not updates[0]["accepted"]
    assert api.get("/v1/super-assistant/project-updates").json()["updates"] == updates
    s.current["user_id"] = "another-owner"
    assert api.post(f"/v1/super-assistant/project-authorities/{pid}/revoke", json={"context": s.ctx}).status_code >= 400


def test_review_start_failure_remains_visible_in_main_conversation(setup, routing_authority, monkeypatch):
    s = setup
    _, engine = main(s)
    def unavailable(*args):
        raise ProjectError("assistant_review_source_limit")
    monkeypatch.setattr("coworker.assistant_project_review.prepare_review", unavailable)
    s.provider.turns = [AssistantTurn(text="实现已返回")]
    async def go():
        out = await invoke(s, engine, "delegate_project_task", {**ARGS, "independent_review": True})
        await settle(s)
        return out["project"]["project_id"]
    pid = asyncio.run(go())
    updates = s.manager.assistant_project_runtime.project_updates(s.ctx)["updates"]
    assert len(updates) == 1 and updates[0]["project_id"] == pid
    assert updates[0]["review_status"] == "unverified"
    assert "独立检查尚未完成" in updates[0]["summary"]
    assert not updates[0]["accepted"]


def test_source_changed_during_review_is_not_accepted(setup, routing_authority):
    s = setup
    sid, engine = main(s)
    root = Path(s.manager.session_store.load(sid).workspace)
    s.provider.turns = implementation_and_review()
    original_complete = s.provider.complete
    def complete(**kwargs):
        if s.provider.calls == 2 and not kwargs["messages"][0]["content"].startswith("你是这个项目唯一的负责人。"):
            next((root / ".assistant-projects").glob("*/tool.py")).write_text("changed by another writer")
        return original_complete(**kwargs)
    s.provider.complete = complete
    async def go():
        out = await invoke(s, engine, "delegate_project_task", {**ARGS, "independent_review": True})
        await settle(s)
        return (await invoke(s, engine, "inspect_owned_projects", {"project_id": out["project"]["project_id"]}))["project"]
    result = asyncio.run(go())
    assert result["state"] == "interrupted" and result["review"]["verdict"] == "unverified"
    assert result["report"]["detail"].startswith("已实现")
    assert not result["accepted"]
    with scope(s):
        assert_contract(s.manager.project_service().store.get(result["project_id"]))


def test_actual_preview_observations_are_execution_evidence_but_paths_or_failures_are_not(tmp_path):
    messages = [
        {"role": "assistant", "tool_calls": [
            {"id": "read", "function": {"name": "read_file", "arguments": '{"path":"source/app.py"}'}},
            {"id": "browser", "function": {"name": "project_preview", "arguments": '{"action":"click","target":"text=汇总"}'}}]},
        {"role": "tool", "tool_call_id": "read", "_display": {"tool_status": "ok"}, "content": "actual application source"},
        {"role": "tool", "tool_call_id": "browser", "_display": {"tool_status": "ok"}, "content": json.dumps({
            "ok": True, "url": "http://127.0.0.1:56789/", "text": "餐饮 10", "controls": [], "screenshot": "preview.png"})},
    ]
    report = json.dumps({"verdict": "pass", "checks": [{"criterion": "显示汇总", "method": "execution",
        "expected": "餐饮10", "observed": "点击汇总后显示餐饮10", "evidence_ids": ["read", "browser"]}]})
    def check(rows):
        return assessment(report, rows, source=tmp_path / "source", manifest=[{"path": "app.py"}], criteria=["显示汇总"])
    result = check(messages)
    assert result["verdict"] == "assessment_recorded" and not result["machine_verified"]
    assert result["evidence"]["browser"]["observed_text"] == "餐饮 10"
    failed = copy.deepcopy(messages)
    failed[-1]["_display"]["tool_status"] = "error"
    assert check(failed)["verdict"] == "unverified"
    path_only = copy.deepcopy(messages)
    path_only[-1]["content"] = '{"ok":true,"screenshot":"preview.png"}'
    assert check(path_only)["verdict"] == "unverified"


def test_worker_activity_is_event_bound_deduplicated_and_throttled():
    from coworker.assistant_project_runtime import AssistantProjectRuntime
    from coworker.events import Event, EventType
    notices = []
    run = SimpleNamespace(project_id="p-test", purpose="implementation", released=False,
                          activity={"active": {}, "finished": {}, "stage": "starting"},
                          activity_notice_at=0, activity_notice_handle=None)
    runtime = object.__new__(AssistantProjectRuntime)
    runtime.jobs = {run.project_id: run}
    runtime.manager = SimpleNamespace(notify_data_changed=lambda scope: notices.append(scope))
    async def go():
        runtime.observe_event(run, Event(EventType.TURN_START))
        for i in range(3):
            runtime.observe_event(run, Event(EventType.TOOL_STARTED, {"tool_call_id": str(i), "name": "read_file"}))
            assert "正在读取文件" in runtime.activity_summary(run)
            runtime.observe_event(run, Event(EventType.TOOL_FINISHED, {"tool_call_id": str(i), "name": "read_file", "status": "ok"}))
        runtime.observe_event(run, Event(EventType.TOOL_FINISHED, {"tool_call_id": "2", "name": "read_file", "status": "ok"}))
        runtime.observe_event(run, Event(EventType.REASONING_DELTA, {"text": "private thinking must not be projected"}))
        assert "已完成 3 项操作" in runtime.activity_summary(run)
        assert len(notices) == 1
        await asyncio.sleep(.55)
        assert len(notices) == 2
        runtime.observe_event(run, Event(EventType.QUESTION_REQUESTED, {"question": "private detail"}))
        assert "等待你补充信息" in runtime.activity_summary(run)
        assert len(notices) == 3
        runtime.observe_event(run, Event(EventType.TOOL_FINISHED, {"tool_call_id": "3", "name": "run_shell", "status": "error"}))
        assert "1 项未成功" in runtime.activity_summary(run) and len(notices) == 4
        assert "private" not in repr(run.activity)
        run.released = True
        runtime.observe_event(run, Event(EventType.TOOL_STARTED, {"tool_call_id": "stale", "name": "write_file"}))
        assert "stale" not in run.activity["active"]
    asyncio.run(go())


def test_real_worker_progress_reaches_main_project_card_before_completion(setup):
    s = setup
    _, engine = main(s)
    s.provider.turns = [AssistantTurn(tool_calls=[ToolCall("write", "write_file", {"path": "progress.txt", "content": "done"})]),
                        AssistantTurn(text="交付完成")]
    original = s.provider.complete
    def complete(**kwargs):
        if s.provider.calls == 1:
            s.provider.block = True
        return original(**kwargs)
    s.provider.complete = complete
    async def go():
        out = await invoke(s, engine, "delegate_project_task", ARGS)
        pid = out["project"]["project_id"]
        item = await until(lambda: next(iter(s.manager.inbox.pending()), None))
        assert "等待你确认" in s.manager.assistant_project_runtime.project_updates(s.ctx)["updates"][0]["summary"]
        with scope(s):
            await s.manager.resolve_inbox(item.id, "allow", via="in_app")
        try:
            await until(lambda: s.provider.calls == 2)
            row = s.manager.assistant_project_runtime.project_updates(s.ctx)["updates"][0]
            assert row["id"] == pid and row["state"] == "running"
            assert "写入文件已完成" in row["summary"] and "已完成 1 项操作" in row["summary"]
        finally:
            s.provider.release.set()
            await settle(s)
    asyncio.run(go())
