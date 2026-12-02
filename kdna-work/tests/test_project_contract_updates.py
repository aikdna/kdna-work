"""User-confirmed project requirements reach the next real task attempt."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.projects import PlaybookService, PlanStore, ProjectStore
from coworker.providers import AssistantTurn, ToolCall
from coworker.server import create_app

from test_project_task_role_boundary import MemoryProvider, approve_once, task_prompt
from test_task_judgment import _manager


OLD_GOAL = "社区读书会周六 14:00–15:30，无需发言稿。"
NEW_GOAL = "社区读书会周日 15:00–16:30，发言稿要求待确认。"
AUTHOR_INSTRUCTIONS = "用周日 15:00–16:30 写更新后的活动通知，发言稿要求列为待确认。"
AUTHOR_CRITERIA = ["通知使用新时间", "发言稿要求列为待确认"]
REVIEW_INSTRUCTIONS = "仅核对新版活动通知的时间以及发言稿是否仍待确认。"


@pytest.fixture()
def project_case(tmp_path, monkeypatch):
    provider = MemoryProvider([
        AssistantTurn(tool_calls=[ToolCall("write-notice", "write_file", {
            "path": "notice.md", "content": NEW_GOAL,
        })]),
        AssistantTurn(text="[活动通知](artifact:notice.md)", finish_reason="stop"),
    ])
    manager = _manager(tmp_path, monkeypatch, provider)
    manager._maybe_autotitle = lambda *_: None
    manager.inbox_approver = lambda *_: approve_once
    service = manager.project_service()
    workspace = tmp_path / "ws"
    playbook = PlaybookService(service, PlanStore(manager.data_dir / "plans"))
    plan = playbook.draft(
        OLD_GOAL, title="社区读书会", workspace=str(workspace),
        employees=[{"name": "李岚", "duty": "撰写活动通知"},
                   {"name": "陈实", "duty": "独立核对活动通知"}],
    )
    playbook.confirm(plan.id, approved_by="user")
    project = playbook.apply(plan.id)["project"]
    author, reviewer = project.tasks
    original = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=author.assignee,
        title="上一次活动记录", instructions=OLD_GOAL, criteria=["核对原记录"],
    )["task"]
    old_file = workspace / "previous.md"
    old_file.write_text(OLD_GOAL, encoding="utf-8")
    service.report(project.id, original.id, agent_id=author.assignee, summary="原通知已登记",
                   artifacts=[{"path": str(old_file), "kind": "text/markdown"}])
    service.review(project.id, original.id, reviewer=reviewer.assignee, verdict="accept", reason="原记录已核对")
    return manager, provider, service.store.get(project.id), author, reviewer, original


def test_user_confirmation_updates_live_contract_author_input_and_review_source(project_case):
    manager, provider, before, author, reviewer, original = project_case
    route = f"/v1/projects/{before.id}"
    project_criteria = ["时间已更新为周日", "可确认事项与待确认事项分列"]
    change = {
        "expected_revision": before.revision, "goal": NEW_GOAL, "criteria": project_criteria,
        "tasks": [{"task_id": author.id, "instructions": AUTHOR_INSTRUCTIONS, "criteria": AUTHOR_CRITERIA},
                  {"task_id": reviewer.id, "instructions": REVIEW_INSTRUCTIONS}],
    }

    with TestClient(create_app(manager)) as client:
        response = client.patch(f"{route}/contract", json=change)
        assert response.status_code == 200, response.text
        assert response.json() == {"ok": True, "changed": True, "revision": before.revision + 1}
        detail = client.get(route).json()["project"]
        display_tasks = {row["id"]: row for row in detail["tasks"]}
        assert detail["goal"] == NEW_GOAL and detail["criteria"] == project_criteria
        assert display_tasks[author.id]["instructions"] == AUTHOR_INSTRUCTIONS
        assert display_tasks[reviewer.id]["instructions"] == REVIEW_INSTRUCTIONS
        assert display_tasks[author.id]["can_edit_contract"] is True
        assert display_tasks[original.id]["can_edit_contract"] is False
        assert provider.requests == []

        store = ProjectStore(manager.data_dir / "projects")
        reopened = store.get(before.id)
        assert reopened.task(original.id).to_dict() == before.task(original.id).to_dict()
        assert reopened.artifacts == before.artifacts
        assert Path(before.artifacts[0].path).read_text(encoding="utf-8") == OLD_GOAL
        assert reopened.agents == before.agents and reopened.assignments == before.assignments
        assert reopened.task(author.id).criteria_refs == before.task(author.id).criteria_refs
        assert reopened.task(reviewer.id).criteria == before.task(reviewer.id).criteria
        assert reopened.checkpoints[-1]["name"] == "project-contract-updated"

        run = client.post(f"{route}/tasks/{author.id}/run", json={}).json()
        assert run["ok"] and run["run_once"], run
        prompt = task_prompt(provider.requests[0])
        assert all(text in prompt for text in [NEW_GOAL, AUTHOR_INSTRUCTIONS, *project_criteria, *AUTHOR_CRITERIA])
        assert "周六 14:00–15:30" not in prompt and "无需发言稿" not in prompt
        source = store.get(before.id).task(author.id)
        assert source.runs[-1]["input_task_spec"]["instructions"] == AUTHOR_INSTRUCTIONS
        assert source.report["author"] == author.assignee

        service = manager.project_service()
        followup = client.post(f"{route}/tasks/{author.id}/followups", json={
            "kind": "review", "request_id": "review-new-reading-club-notice",
            "source_attempt": source.report["attempt"], "assignee": reviewer.assignee,
            "source_report_sha256": service.source_report_digest(source.report),
            "artifact_ids": source.report["artifacts"], "feedback": REVIEW_INSTRUCTIONS,
        })
        assert followup.status_code == 200, followup.text
        review = store.get(before.id).task(followup.json()["task"]["id"])
        assert review.assignee != author.assignee and review.criteria == AUTHOR_CRITERIA
        assert review.followup["source_task_specs"][-1]["instructions"] == AUTHOR_INSTRUCTIONS
        assert review.followup["source_attempt"] == run["session_id"]
        assert review.status == "queued" and review.runs == []
        assert store.get(before.id).task(original.id).to_dict() == before.task(original.id).to_dict()


def test_stale_or_started_task_refuses_the_whole_confirmation_without_writing(project_case):
    manager, provider, before, author, _, original = project_case
    store = manager.project_service().store
    path = store.path_for(before.id)
    raw_before = path.read_bytes()
    route = f"/v1/projects/{before.id}/contract"
    with TestClient(create_app(manager)) as client:
        stale = client.patch(route, json={"expected_revision": before.revision - 1, "goal": NEW_GOAL})
        assert stale.status_code == 409 and stale.json()["code"] == "project_revision_conflict"
        answer = client.patch(route, json={
            "expected_revision": before.revision, "goal": NEW_GOAL,
            "tasks": [{"task_id": author.id, "instructions": AUTHOR_INSTRUCTIONS},
                      {"task_id": original.id, "criteria": ["重写旧记录的判据"]}],
        })
        assert answer.status_code == 409 and answer.json()["code"] == "project_contract_task_changed"
        invalid = client.patch(route, json={"expected_revision": True, "goal": NEW_GOAL})
        assert invalid.status_code == 400 and invalid.json()["code"] == "project_contract_invalid"
    assert path.read_bytes() == raw_before and provider.requests == []


def test_concurrent_save_uses_the_reviewed_revision(project_case, monkeypatch):
    manager, provider, before, _, _, _ = project_case
    store = manager.project_service().store
    save = store.save

    def concurrent_save(candidate, *, expect_revision=None):
        current = store.get(candidate.id)
        current.title = "用户在另一窗口先改了标题"
        save(current, expect_revision=current.revision)
        return save(candidate, expect_revision=expect_revision)

    monkeypatch.setattr(store, "save", concurrent_save)
    client = TestClient(create_app(manager))
    answer = client.patch(f"/v1/projects/{before.id}/contract",
                          json={"expected_revision": before.revision, "goal": NEW_GOAL})
    assert answer.status_code == 409 and answer.json()["code"] == "project_revision_conflict"
    current = store.get(before.id)
    assert current.goal == OLD_GOAL and current.title != before.title and provider.requests == []


def test_only_the_standard_sidecar_user_channel_can_confirm(project_case, monkeypatch):
    manager, provider, before, _, _, _ = project_case
    monkeypatch.setenv("COWORKER_API_TOKEN", "test-project-contract-channel")
    client = TestClient(create_app(manager))
    route = f"/v1/projects/{before.id}/contract"
    change = {"expected_revision": before.revision, "goal": NEW_GOAL}
    store = manager.project_service().store
    assert client.patch(route, json=change).status_code == 401
    assert store.get(before.id).revision == before.revision
    result = client.patch(route, json=change, headers={"x-kdna-work-token": "test-project-contract-channel"})
    assert result.status_code == 200 and result.json()["changed"] is True
    assert store.get(before.id).goal == NEW_GOAL and provider.requests == []


def test_run_does_not_claim_old_criteria_if_confirmation_wins_race(project_case, monkeypatch):
    manager, provider, before, author, _, _ = project_case
    service = manager.project_service()
    get_engine = manager.get_engine

    def get_engine_after_confirmation(*args, **kwargs):
        service.update_contract(before.id, {
            "expected_revision": before.revision,
            "tasks": [{"task_id": author.id, "criteria": AUTHOR_CRITERIA}],
        })
        return get_engine(*args, **kwargs)

    monkeypatch.setattr(manager, "get_engine", get_engine_after_confirmation)
    client = TestClient(create_app(manager))
    answer = client.post(f"/v1/projects/{before.id}/tasks/{author.id}/run", json={}).json()
    assert answer["ok"] is False and answer["run_once"] is False and provider.requests == []
    current = service.store.get(before.id).task(author.id)
    assert current.status == "queued" and current.runs == [] and current.criteria == AUTHOR_CRITERIA
