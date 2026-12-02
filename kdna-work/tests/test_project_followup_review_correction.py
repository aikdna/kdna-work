"""Ordinary review correction uses only the evidence from the same real tool turn."""

import asyncio
import json
from copy import deepcopy
from pathlib import Path

import pytest

from coworker.providers import AssistantTurn, ToolCall
from coworker.server import SessionManager
from test_project_authority import Executor
from test_project_task_role_boundary import MemoryProvider, close_engines, setup_project


REAL_CALL = "observed-notice"
FAKE_CALL = "invented-notice"
SOURCE_TEXT = "The reading group meets on Sunday at 15:00. The room is still pending."


class ReviewProvider(MemoryProvider):
    def __init__(self):
        super().__init__([
            AssistantTurn(tool_calls=[ToolCall("write-notice", "write_file", {
                "path": "notice.md", "content": SOURCE_TEXT,
            })]),
            AssistantTurn(text="[Notice](artifact:notice.md)", finish_reason="stop"),
        ])
        self.calls = []
        self.before_next = None

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append((model, deepcopy(tools)))
        if self.before_next and len(self.turns) == 1:
            self.before_next()
        return super().complete(model=model, messages=messages, tools=tools, **settings)


def review_reply(criteria, key):
    return AssistantTurn(text=json.dumps({
        "verdict": "pass",
        "checks": [{
            "criterion": criterion, "method": "inspection", "expected": "the notice gives the current information",
            "observed": "the selected notice includes the Sunday time and says the room is pending",
            "evidence_ids": [key],
        } for criterion in criteria],
        "findings": [],
    }), finish_reason="stop")


@pytest.fixture
def planned_review(tmp_path, monkeypatch):
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)
    provider = ReviewProvider()
    manager, pid, author_id, review_id, _ = setup_project(tmp_path, monkeypatch, provider)
    try:
        delivered = asyncio.run(manager.run_project_task(pid, author_id))
        assert delivered["ok"] and delivered["delivery"]["status"] == "registered", delivered
        service = manager.project_service()
        project = service.store.get(pid)
        author, reviewer = project.task(author_id), project.task(review_id)
        artifact = next(row for row in project.artifacts if Path(row.source_path).name == "notice.md")
        task = service.create_followup(
            pid, author_id, kind="review", request_id="review-notice", source_attempt=author.report["attempt"],
            source_report_sha256=service.source_report_digest(author.report),
            artifact_ids=[artifact.id], assignee=reviewer.assignee, target_plan_task_id=review_id,
        )["task"]
        assert task.id == review_id and task.status == "queued" and not task.runs
        yield manager, provider, pid, author, task, artifact
    finally:
        close_engines(manager)


@pytest.mark.parametrize(("scenario", "verdict", "review_calls"), [
    ("corrected", "assessment_recorded", 3),
    ("ignored_tool_request", "unverified", 3),
    ("still_invented", "unverified", 3),
    ("never_read", "unverified", 1),
    ("already_linked", "assessment_recorded", 2),
])
def test_one_correction_can_only_link_existing_real_evidence(planned_review, scenario, verdict, review_calls):
    manager, provider, pid, author, task, artifact = planned_review
    if scenario != "never_read":
        provider.turns.append(AssistantTurn(tool_calls=[
            ToolCall(REAL_CALL, "read_file", {"path": "source/notice.md"}),
        ]))
    provider.turns.append(review_reply(task.criteria, REAL_CALL if scenario == "already_linked" else FAKE_CALL))
    if review_calls == 3:
        reply = review_reply(task.criteria, FAKE_CALL if scenario == "still_invented" else REAL_CALL)
        if scenario == "ignored_tool_request":
            reply.tool_calls = [ToolCall("never-executed", "write_file", {"path": "scratch/bogus.md", "content": "new"})]
        provider.turns.append(reply)

    calls_before = len(provider.calls)
    result = asyncio.run(manager.run_project_task(pid, task.id))
    assert result["ok"] and result["delivery"]["status"] == "registered", result
    assert len(provider.calls) - calls_before == review_calls and not provider.turns
    project = manager.project_service().store.get(pid)
    recorded = project.task(task.id)
    assert len(recorded.runs) == 1
    review = recorded.runs[0]["review"]
    assert review["verdict"] == verdict
    assert review["reviewer_session"] == result["session_id"]
    assert review["reviewer"] == task.assignee != author.assignee
    assert review["assignee_session"] == author.report["attempt"]
    assert review["source_sha256"] == task.followup["source_sha256"]
    assert review["criteria"] == task.criteria
    assert review["evidence_linked"] is (verdict == "assessment_recorded")
    assert review["source_reads"] == ([] if scenario == "never_read" else ["notice.md"])
    assert "never-executed" not in review["evidence"]
    assert not review["accepted"] and not review["machine_verified"]
    assert project.task(author.id).report == author.report
    assert Path(artifact.path).read_text(encoding="utf-8") == SOURCE_TEXT
    if review_calls == 3:
        assert provider.calls[-1] == (provider.calls[-2][0], None)
        prompt = provider.requests[-1]
        assert any(f"- {REAL_CALL}" in message["content"] for message in prompt)
        assert all(f"- {FAKE_CALL}" not in message["content"] for message in prompt)
        session = manager.session_store.load(result["session_id"])
        assert not (Path(session.workspace) / "scratch" / "bogus.md").exists()


def test_changed_frozen_source_during_correction_cannot_register_an_assessment(planned_review):
    manager, provider, pid, author, task, artifact = planned_review
    provider.turns.extend([
        AssistantTurn(tool_calls=[ToolCall(REAL_CALL, "read_file", {"path": "source/notice.md"})]),
        review_reply(task.criteria, FAKE_CALL),
        review_reply(task.criteria, REAL_CALL),
    ])

    def change_frozen_copy():
        root = manager.project_service().store.root / ".followups" / pid / task.id
        copied = next(root.glob("*/source/notice.md"))
        copied.write_text("Replaced draft", encoding="utf-8")

    provider.before_next = change_frozen_copy
    result = asyncio.run(manager.run_project_task(pid, task.id))
    assert not result["ok"] and result["run_once"] and result["recovery_required"], result
    project = manager.project_service().store.get(pid)
    recorded = project.task(task.id)
    assert recorded.status == "interrupted" and len(recorded.runs) == 1
    assert not recorded.review and not recorded.runs[0].get("review")
    assert project.task(author.id).report == author.report
    assert Path(artifact.path).read_text(encoding="utf-8") == SOURCE_TEXT


def test_correction_preserves_omissions_and_explicit_withdrawals_in_cold_project_detail(planned_review, monkeypatch):
    manager, provider, pid, author, task, artifact = planned_review
    missing = "The notice explains how to register"
    obsolete = "The notice requires a printed pass"
    original = review_reply([*task.criteria, missing, obsolete], FAKE_CALL).text
    corrected = json.loads(review_reply(task.criteria, REAL_CALL).text)
    reason = "I mistakenly treated the optional handout as an entry pass."
    corrected["withdrawn_checks"] = [
        {"criterion": obsolete, "reason": reason},
        {"criterion": task.criteria[0], "reason": "Attempt to withdraw a required criterion"},
        {"criterion": "Never listed", "reason": "Unknown check"},
    ]
    corrected_text = json.dumps(corrected)
    provider.turns.extend([
        AssistantTurn(tool_calls=[ToolCall(REAL_CALL, "read_file", {"path": "source/notice.md"})]),
        AssistantTurn(text=original, finish_reason="stop"),
        AssistantTurn(text=corrected_text, finish_reason="stop"),
    ])
    result = asyncio.run(manager.run_project_task(pid, task.id))
    assert result["ok"], result
    workspace = manager.project_service().store.get(pid).workspace
    cold = SessionManager(data_dir=manager.data_dir, workspace=workspace, provider=provider)
    store = cold.project_service().store
    original_project_bytes = store.path_for(pid).read_bytes()
    call_count = len(provider.calls)

    def review_detail():
        detail = cold.project_detail(pid)
        reviewed = next(row for row in detail["project"]["tasks"] if row["id"] == task.id)
        return reviewed, next(row for row in detail["owner_deliveries"] if row["artifact_id"] == artifact.id)

    reviewed, owner = review_detail()
    assert reviewed["review_correction"] == {
        "initial_detail": original, "pending_checks": [missing],
        "withdrawn_checks": [{"criterion": obsolete, "reason": reason}],
    }
    assert any("withdrawn_checks" in message["content"] for message in provider.requests[-1])
    assert reviewed["report"]["detail"] == corrected_text
    assert reviewed["review"]["evidence_linked"] and owner["status"] == "pending" and owner["decision"] is None
    assert not reviewed["review"]["accepted"] and not reviewed["review"]["machine_verified"]
    assert store.get(pid).task(author.id).report == author.report
    assert Path(artifact.path).read_text(encoding="utf-8") == SOURCE_TEXT

    actual_load = cold.session_store.load
    record = actual_load(result["session_id"])
    checkpoint = next(m["_project_delivery"] for m in record.messages if "_project_delivery" in m)
    for control in ("unavailable", "wrong_turn", "wrong_initial"):
        # The raw assistant text survives all controls. It cannot stand in for
        # the registered attempt's host checkpoint when that binding is missing.
        candidate = None if control == "unavailable" else deepcopy(record)
        if candidate is not None:
            turn = next(m["_project_delivery"] for m in candidate.messages if "_project_delivery" in m)
            if control == "wrong_turn":
                turn["source_turn_id"] = "0" * 32
            else:
                turn["task_report"]["detail"] = original
        monkeypatch.setattr(cold.session_store, "load", lambda _sid: candidate)
        assert "review_correction" not in review_detail()[0]
    assert checkpoint["raw_final_text"] == original
    assert store.path_for(pid).read_bytes() == original_project_bytes
    assert len(provider.calls) == call_count
