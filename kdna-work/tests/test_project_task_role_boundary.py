"""Ordinary task identity stays host-bound when project goals involve other members.

The ee30dce2 journey let A write B-labelled independent-review text while B was
still queued. These tests inspect actual provider inputs and real durable task
reports with an in-memory provider; no model, HTTP server or shell is used.
A's self-check remains allowed and attributed to A, never counted as B's review.
"""
from copy import deepcopy
import asyncio
import json
from pathlib import Path

import pytest

from coworker.engine import ApprovalOutcome
from coworker.projects import PlanStore, PlaybookService, ProjectStore
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager


GOAL = "A预算分析员制作活动预算报告；B独立核算员另行复核A的报告，保留待确认信息。"
A_NAME, B_NAME = "A预算分析员", "B独立核算员"
A_DUTY = "根据活动材料制作预算报告，并检查自己的计算与待确认项"
B_DUTY = "独立核对预算分析员的报告，另存复核记录，不代写初稿"
CONSTRAINT = "事实与待确认项分开，保留材料出处"


class MemoryProvider(ProviderClient):
    def __init__(self, turns):
        self.turns = list(turns)
        self.requests = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.requests.append(deepcopy(messages))
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture(autouse=True)
def no_provider_credentials(monkeypatch):
    from coworker.providers.registry import provider_descriptors
    for descriptor in provider_descriptors():
        if descriptor.env_key:
            monkeypatch.delenv(descriptor.env_key, raising=False)


async def approve_once(_request):
    return ApprovalOutcome.ONCE


def setup_project(tmp_path, monkeypatch, provider, *, legacy=False):
    state, workspace = tmp_path / "state", tmp_path / "workspace"
    state.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    (state / "prefs.json").write_text(json.dumps({
        "default_model": "openai:role-boundary-fixture",
        "scratch_base": str(tmp_path / "sessions"),
        "onboarding": {"completed": True},
    }), encoding="utf-8")
    manager = SessionManager(data_dir=state, workspace=str(workspace), provider=provider)
    manager._maybe_autotitle = lambda *_: None
    manager.inbox_approver = lambda *_: approve_once
    service = manager.project_service()
    playbook = PlaybookService(service, PlanStore(state / "plans"))
    plan = playbook.draft(GOAL, workspace=str(workspace), employees=[
        {"name": A_NAME, "duty": A_DUTY}, {"name": B_NAME, "duty": B_DUTY},
    ], custom_role=CONSTRAINT)
    playbook.confirm(plan.id, approved_by="user")
    project = playbook.apply(plan.id)["project"]
    a, b = project.tasks
    if legacy:
        # The saved old task stays readable, unchanged. Only runtime context is
        # clarified; no migration or keyword-based rewriting changes its intent.
        a.instructions = f"项目目标：{GOAL}\n员工：{A_NAME}\n职责：{A_DUTY}\n共有角色约束：{CONSTRAINT}"
        service.store.save(project)
    return manager, project.id, a.id, b.id, workspace


def close_engines(manager):
    for engine in manager._engines.values():
        if getattr(engine, "executor", None):
            engine.executor.close()


def task_prompt(request):
    prompts = [m["content"] for m in request if m.get("role") == "user"
               and isinstance(m.get("content"), str)
               and m["content"].startswith("完成以下项目任务。")]
    assert len(prompts) == 1
    return prompts[0]


@pytest.mark.parametrize("legacy", [False, True])
def test_actual_task_provider_input_scopes_the_host_member_without_losing_background(tmp_path, monkeypatch, legacy):
    provider = MemoryProvider([AssistantTurn(text="本人完成预算说明并自检，待另一员工独立检查。", finish_reason="stop")])
    manager, pid, aid, bid, _workspace = setup_project(tmp_path, monkeypatch, provider, legacy=legacy)
    before = manager.project_service().store.get(pid)
    original_instructions = before.task(aid).instructions
    member = before.agent(before.task(aid).assignee)
    try:
        result = asyncio.run(manager.run_project_task(pid, aid))
        assert result["ok"] and result["run_once"], result
        prompt = task_prompt(provider.requests[0])
        identity = json.loads(prompt.split("宿主绑定身份：\n", 1)[1].split("\n本员工职责：\n", 1)[0])
        assert identity["project_id"] == pid and identity["task_id"] == aid
        assert identity["member_id"] == member.id and identity["member_name"] == A_NAME
        assert identity["role_id"] == member.role
        duty = prompt.split("\n本员工职责：\n", 1)[1].split("\n项目背景与已有记录", 1)[0]
        assert A_DUTY in duty and CONSTRAINT in duty and B_DUTY not in duty
        assert GOAL in prompt and original_instructions in prompt
        assert "项目目标仅作背景" in prompt and "不能扮演其他员工" in prompt
        assert "允许检查和修正自己的工作" in prompt
        assert "同一工作会话内更换角色不构成独立复核" in prompt
        fresh = ProjectStore(manager.project_service().store.root).get(pid)
        assert fresh.goal == GOAL and fresh.task(aid).instructions == original_instructions
        assert fresh.task(aid).report["author"] == member.id
        assert "自检" in fresh.task(aid).report["detail"]
        assert fresh.task(aid).review == {} and fresh.task(bid).runs == []
    finally:
        close_engines(manager)


def test_b_labelled_self_check_cannot_become_bs_execution_or_independent_review(tmp_path, monkeypatch):
    filename = "独立核算复核记录_18人.md"
    claimed = f"复核角色：{B_NAME}；本复核在同一工作会话内以不同角色完成。"
    provider = MemoryProvider([
        AssistantTurn(tool_calls=[ToolCall(id="a-self-check", name="write_file", arguments={
            "path": filename, "content": claimed})]),
        AssistantTurn(text=f"{claimed}\n[自检记录](artifact:{filename})", finish_reason="stop"),
    ])
    manager, pid, aid, bid, workspace = setup_project(tmp_path, monkeypatch, provider)
    project = manager.project_service().store.get(pid)
    author, reviewer = project.task(aid).assignee, project.task(bid).assignee
    try:
        result = asyncio.run(manager.run_project_task(pid, aid))
        assert result["ok"] and result["run_once"], result
        assert (workspace / filename).read_text(encoding="utf-8") == claimed
        assert len(provider.requests) == 2
        assert all("不能扮演其他员工" in task_prompt(request) for request in provider.requests)
        fresh = ProjectStore(manager.project_service().store.root).get(pid)
        a, b = fresh.task(aid), fresh.task(bid)
        assert a.report["author"] == author and a.report["attempt"] == result["session_id"]
        assert claimed in a.report["detail"]  # preserve the text; do not guess its author from prose
        assert a.review == {} and b.status == "queued" and b.runs == [] and b.report == {} and b.review == {}
        records = [artifact for artifact in fresh.artifacts if artifact.task_id == aid]
        assert records and all(artifact.produced_by == author for artifact in records)
        assert all(artifact.source_session_id == result["session_id"] for artifact in records)
        assert not any(artifact.produced_by == reviewer for artifact in fresh.artifacts)
        rows = manager.project_detail(pid)["members"]
        b_row = next(row for row in rows if row["id"] == reviewer)
        assert b_row["session_id"] == "" and b_row["progress"]["done"] == 0
        assert not manager.project_service().reviews(pid)["reviews"]
    finally:
        close_engines(manager)
