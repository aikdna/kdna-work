"""Exact owner decisions through the ordinary project HTTP surface, without a model."""
import hashlib
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.assistant_project_review import assessment
from coworker.server import SessionManager, create_app
from test_project_delivery import prepare, prepared_turn, source_check
from test_project_followups import checked_reply, claim, observed_read, review_turn, source_case


def draft_artifact(project, task):
    return next(a for a in project.artifacts if a.task_id == task.id and Path(a.source_path).name == "out.md")


def register_revision(service, pid, revision, content):
    sid, current = claim(service, pid, revision)
    workspace = Path(service.prepare_followup_execution(service.store.get(pid), current, sid))
    file = workspace / "work" / "out.md"
    file.write_bytes(content)
    report = workspace / "host-report.md"
    report.write_text("Updated draft")
    turn_id = "a" * 32
    turn = dict(project_id=pid, member_id=current.assignee, source_session_id=sid, source_turn_id=turn_id,
                source_kind="task_attempt", task_id=current.id, start_write_step=0, end_write_step=2,
                terminal_status="completed", state="completed", write_recording_failed=False,
                raw_final_text="[新版](artifact:work/out.md)", task_report=None)
    writes = {"ok": True, "writes": [dict(session_id=sid, source_turn_id=turn_id, step=1, tool="write_file",
              path="work/out.md", target=str(file), length=len(content), sha256="sha256:" + hashlib.sha256(content).hexdigest())]}
    task_report = dict(summary="Revision delivered", detail=turn["raw_final_text"], evidence={},
                       artifact=dict(path=str(report), kind="text/markdown", sha256=hashlib.sha256(report.read_bytes()).hexdigest()))
    prepared = prepared_turn(turn, prepare(turn, writes, workspace, task_report=task_report))
    assert service.commit_delivery(turn=prepared, source_check=source_check)["status"] == "registered"


@pytest.fixture()
def deliveries(tmp_path):
    service, pid, original, args, workspace = source_case(tmp_path)
    project = service.store.get(pid)
    author, reviewer = project.task(original).report["author"], args["assignee"]
    args["artifact_ids"] = [draft_artifact(project, project.task(original)).id]
    revisions = []
    for count in (1, 2):
        revision = service.create_followup(pid, original, **dict(args, kind="revision", request_id=f"revision-{count}",
                                           assignee=author, feedback=f"Change {count}"))["task"]
        register_revision(service, pid, revision, f"Revised output {count}\n".encode())
        revisions.append(revision.id)
    for count, source_id in enumerate((original, revisions[1])):
        project = service.store.get(pid)
        source = project.task(source_id)
        binding = dict(kind="review", request_id=f"review-{count}", source_attempt=source.report["attempt"],
                       source_report_sha256=service.source_report_digest(source.report),
                       artifact_ids=[draft_artifact(project, source).id], assignee=reviewer)
        review = service.create_followup(pid, source_id, **binding)["task"]
        sid, current = claim(service, pid, review)
        root = Path(service.prepare_followup_execution(service.store.get(pid), current, sid))
        result = assessment(checked_reply(), observed_read(ok=False), source=root / "source",
                            manifest=current.followup["source_manifest"], criteria=current.criteria, require_evidence=True)
        assert service.commit_delivery(turn=review_turn(service, pid, current, root, sid, result),
                                       source_check=source_check)["status"] == "registered"
    data_root = tmp_path / "desktop"
    shutil.copytree(service.store.root, data_root / "projects")
    return workspace, data_root, pid, original, revisions


def decision_body(row, verdict, feedback=""):
    return {key: row[key] for key in ("attempt", "report_sha256", "artifact_sha256", "review_token")} | dict(verdict=verdict, feedback=feedback)


def decision_route(pid, row):
    return f"/v1/projects/{pid}/tasks/{row['task_id']}/deliveries/{row['artifact_id']}/decision"


def test_same_named_revisions_have_distinct_owner_decisions_and_original_reviews_survive_cold_reopen(deliveries):
    workspace, root, pid, original, revisions = deliveries
    manager = SessionManager(workspace=workspace, data_dir=root)
    client = TestClient(create_app(manager))
    url = f"/v1/projects/{pid}"
    before = client.get(url).json()
    assert before["tasks"]["reported"] == 5
    rows = {row["task_id"]: row for row in before["owner_deliveries"]}
    assert list(rows) == [original, *revisions]
    base, first, second = (rows[key] for key in (original, *revisions))
    assert base["status"] == "superseded" and base["review"]["status"] == "unverified"
    assert first["name"] == second["name"] == "out.md"
    assert first["author_name"] == second["author_name"] and first["artifact_sha256"] != second["artifact_sha256"]
    assert (first["revision_number"], second["revision_number"]) == (1, 2)
    assert (first["status"], second["status"]) == ("pending", "pending")
    assert (first["review"]["status"], second["review"]["status"]) == ("not_reviewed", "unverified")
    assert client.get("/v1/needs-you").json()["deliveries"] == 2
    assert {item["id"] for item in before["needs_you"]} == {first["artifact_id"], second["artifact_id"]}

    first_decision = client.post(decision_route(pid, first), json=decision_body(first, "accept")).json()
    assert first_decision["ok"] and first_decision["decision"]["verdict"] == "accept"
    decided_once = (root / "projects" / f"{pid}.json").read_bytes()
    assert client.post(decision_route(pid, first), json=decision_body(first, "accept")).json()["idempotent"]
    assert (root / "projects" / f"{pid}.json").read_bytes() == decided_once
    assert client.post(decision_route(pid, second), json=decision_body(second, "return", "请补上报名截止日。")).json()["ok"]

    reopened = TestClient(create_app(SessionManager(workspace=workspace, data_dir=root)))
    after = reopened.get(url).json()
    reopened_rows = {row["task_id"]: row for row in after["owner_deliveries"]}
    assert reopened_rows[revisions[0]]["status"] == "accepted"
    assert reopened_rows[revisions[1]]["status"] == "returned"
    assert reopened_rows[revisions[1]]["decision"]["feedback"] == "请补上报名截止日。"
    assert after["project"]["tasks"] == before["project"]["tasks"]
    assert after["project"]["artifacts"] == before["project"]["artifacts"]
    assert reopened.get("/v1/needs-you").json()["deliveries"] == 0


def test_wrong_write_targets_review_race_and_changed_bytes_are_refused(deliveries):
    workspace, root, pid, original, revisions = deliveries
    manager = SessionManager(workspace=workspace, data_dir=root)
    client = TestClient(create_app(manager))
    url = f"/v1/projects/{pid}"
    project_file = root / "projects" / f"{pid}.json"
    rows = {row["task_id"]: row for row in client.get(url).json()["owner_deliveries"]}
    base, first, second = (rows[key] for key in (original, *revisions))
    before = project_file.read_bytes()
    assert client.post(decision_route(pid, base), json=decision_body(base, "accept")).status_code == 409
    assert client.post(decision_route(pid, first), json=decision_body(second, "accept")).status_code == 400
    assert client.post(decision_route(pid, dict(first, artifact_id=second["artifact_id"])),
                       json=decision_body(first, "accept")).status_code == 409
    assert client.post(decision_route("p123456789abc", first), json=decision_body(first, "accept")).status_code == 400
    assert client.post(decision_route(pid, first), json=decision_body(first, "return", " ")).status_code == 400
    assert client.post(decision_route(pid, first), json=dict(decision_body(first, "accept"), decided_by="user")).status_code == 400
    assert project_file.read_bytes() == before

    service = manager.project_service()
    project = service.store.get(pid)
    reviewer = next(t for t in project.tasks if t.followup.get("kind") == "review").assignee
    service.create_followup(pid, first["task_id"], kind="review", request_id="review-added-after-reading",
                            source_attempt=first["attempt"], source_report_sha256=first["report_sha256"],
                            artifact_ids=[first["artifact_id"]], assignee=reviewer)
    pending = next(row for row in client.get(url).json()["owner_deliveries"] if row["artifact_id"] == first["artifact_id"])
    assert (pending["status"], pending["review"]["status"]) == ("awaiting_review", "in_progress")
    assert client.get("/v1/needs-you").json()["deliveries"] == 1
    before = project_file.read_bytes()
    assert client.post(decision_route(pid, first), json=decision_body(first, "accept")).status_code == 409
    snapshot = Path(next(a.path for a in service.store.get(pid).artifacts if a.id == second["artifact_id"]))
    snapshot.chmod(0o600)
    snapshot.write_text("A changed snapshot")
    refusal = client.post(decision_route(pid, second), json=decision_body(second, "accept"))
    assert refusal.status_code == 409 and refusal.json()["code"] == "project_owner_delivery_snapshot_changed"
    assert project_file.read_bytes() == before


def test_old_member_acceptance_is_visible_without_standing_in_for_an_owner_receipt(deliveries):
    workspace, root, pid, _, revisions = deliveries
    manager = SessionManager(workspace=workspace, data_dir=root)
    service = manager.project_service()
    reviewer = next(t for t in service.store.get(pid).tasks if t.followup.get("kind") == "review").assignee
    result = service.review(pid, revisions[0], reviewer=reviewer, verdict="accept")
    assert result["task"].status == "accepted" and result["task"].review["reviewer"] == reviewer
    client = TestClient(create_app(manager))
    url = f"/v1/projects/{pid}"
    row = next(row for row in client.get(url).json()["owner_deliveries"] if row["task_id"] == revisions[0])
    assert row["status"] == "pending" and row["review"]["status"] == "member_accepted" and row["decision"] is None
    assert client.post(decision_route(pid, row), json=decision_body(row, "accept")).json()["ok"]
    decided = next(row for row in client.get(url).json()["owner_deliveries"] if row["task_id"] == revisions[0])
    assert decided["status"] == "accepted" and decided["decision"]["decided_by"] == "user"
    assert decided["review"] == row["review"] and service.store.get(pid).task(revisions[0]).review == result["task"].review


def test_sidecar_wall_authority_and_late_account_change_never_record_owner_approval(deliveries, monkeypatch):
    from coworker import account_wall

    workspace, root, pid, _, revisions = deliveries
    manager = SessionManager(workspace=workspace, data_dir=root)
    local_token = "synthetic-project-draft-token"
    monkeypatch.setenv("COWORKER_API_TOKEN", local_token)
    header = {"x-kdna-work-token": local_token}
    client = TestClient(create_app(manager))
    target = next(row for row in client.get(f"/v1/projects/{pid}", headers=header).json()["owner_deliveries"]
                  if row["task_id"] == revisions[0])
    path = decision_route(pid, target)
    body = decision_body(target, "accept")
    file = root / "projects" / f"{pid}.json"
    before = file.read_bytes()
    assert client.post(path, json=body).status_code == 401
    monkeypatch.setenv("KDNWORK_WALL_ENABLED", "1")
    status = {"signed_in": False}
    monkeypatch.setattr(account_wall, "status", lambda: dict(status))
    assert client.post(path, json=body, headers=header).status_code == 401
    status.update(signed_in=True, user_id="owner-a", region="overseas")
    service = manager.project_service()
    original_snapshot = service._followup_snapshot

    def read_and_change_account(*args):
        result = original_snapshot(*args)
        status["user_id"] = "owner-b"
        return result

    monkeypatch.setattr(service, "_followup_snapshot", read_and_change_account)
    refused = client.post(path, json=body, headers=header)
    assert refused.status_code == 403 and refused.json()["code"] == "account_context_changed"
    assert file.read_bytes() == before
    monkeypatch.setattr(service, "_followup_snapshot", original_snapshot)
    assert client.post(path, json=body, headers=header).json()["ok"] is True
    decided = file.read_bytes()
    assert client.post(path, json=decision_body(target, "return", "Different outcome"), headers=header).status_code == 409
    assert file.read_bytes() == decided
