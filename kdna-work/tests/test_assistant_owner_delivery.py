"""The canonical assistant's owner can read and decide on exact, reviewed drafts."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import time
from collections import deque
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from coworker.providers import AssistantTurn, ToolCall
from coworker.server import SessionManager, create_app
from test_assistant_phone_contact import client
from test_assistant_runtime import setup


NAME = "读书会通知.md"
CRITERION = "核对时间和地点"
VERSIONS = (
    "初稿：周六 14:00 到 15:30，地点待定。\n",
    "修订一：改到周日 15:00，地点待定。\n",
    "修订二：改到周日 16:00，地点待定。\n",
)


class ReadingProject:
    def __init__(self, settings, http):
        self.settings, self.http = settings, http
        self.project_id = ""
        self.controller_turn = None
        self.worker_turns = deque()
        self.approvals = []
        response = http.post("/v1/super-assistant/conversation", json={"context": settings.ctx})
        assert response.status_code == 200, response.text
        self.controller = response.json()["session_id"]
        settings.provider.complete = self.complete

    def complete(self, **request):
        self.settings.provider.calls += 1
        messages = request["messages"]
        if "user's named Super Assistant" in str(messages[0].get("content", "")):
            if self.controller_turn is not None:
                turn, self.controller_turn = self.controller_turn, None
                return turn
            return AssistantTurn(text="已委派，完成独立检查后请看当前稿。")
        if messages[0].get("content", "").startswith("你是这个项目唯一的负责人。"):
            return AssistantTurn(text="请编写通知，保存原稿，并由独立检查成员核对时间和地点。")
        assert self.worker_turns, "unexpected repeat of project worker or independent review"
        return self.worker_turns.popleft()

    def detail(self):
        response = self.http.get(f"/v1/projects/{self.project_id}")
        assert response.status_code == 200, response.text
        return response.json()

    def update(self):
        response = self.http.get("/v1/super-assistant/project-updates")
        assert response.status_code == 200, response.text
        return next(row for row in response.json()["updates"] if row["project_id"] == self.project_id)

    def produce(self, index, *, feedback="", content=None, write=True, link_evidence=True):
        content = VERSIONS[index] if content is None else content
        if index:
            prior = self.detail()["project"]["tasks"][0]["runs"][-1]["session_id"]
            name, arguments = "continue_project_task", {
                "project_id": self.project_id, "base_attempt": prior,
                "request_key": f"reading-revision-{index}", "feedback": feedback or content.strip(),
            }
        else:
            name, arguments = "delegate_project_task", {
                "request_key": "reading-project-001", "title": "周末读书会",
                "instructions": f"写出实际文件 {NAME}，由另一位成员独立检查。",
                "role_title": "活动编辑", "criteria": [CRITERION], "independent_review": True,
            }
        self.controller_turn = AssistantTurn(tool_calls=[ToolCall(f"controller-{index}", name, arguments)])
        read_id = f"frozen-read-{index}"
        write_turns = []
        if index:
            write_turns.append(AssistantTurn(tool_calls=[ToolCall(f"read-before-edit-{index}", "read_file", {"path": NAME})]))
        if write:
            write_turns.append(AssistantTurn(tool_calls=[
                ToolCall(f"write-draft-{index}", "write_file", {"path": NAME, "content": content})
            ]))
        assessment = AssistantTurn(text=json.dumps({
            "verdict": "pass", "checks": [{"criterion": CRITERION, "method": "inspection",
                "expected": content.strip(), "observed": content.strip(),
                "evidence_ids": [read_id if link_evidence else "not-a-real-call"]}],
            "findings": [],
        }, ensure_ascii=False))
        self.worker_turns = deque(write_turns + [
            AssistantTurn(text=f"已交付[读书会通知](artifact:{NAME})。"),
            AssistantTurn(tool_calls=[ToolCall(read_id, "read_file", {"path": f"source/{NAME}"})]),
            assessment,
        ])
        if not link_evidence:
            self.worker_turns.append(assessment)  # The reviewer gets one shape-correction turn.
        with self.http.websocket_connect(f"/ws/session/{self.controller}") as websocket:
            websocket.send_json({"type": "assistant_context", "context": self.settings.ctx})
            assert websocket.receive_json()["type"] == "ready"
            websocket.send_json({"type": "user_message", "text": feedback or f"请完成读书会项目，第 {index + 1} 版通知。"})
            for _ in range(80):
                event = websocket.receive_json()
                if event["type"] == "permission_required":
                    prompt = event["data"]
                    assert prompt["name"] == name
                    self.approvals.append(name)
                    websocket.send_json({"type": "approval", "decision": "once", "prompt_id": prompt["prompt_id"]})
                if event["type"] == "turn_done":
                    break
            else:
                raise AssertionError("controller turn did not end")
        if not index:
            projects = self.http.get("/v1/super-assistant/project-updates").json()["updates"]
            self.project_id, = [row["project_id"] for row in projects]
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            for item in self.settings.manager.inbox.pending():
                if item.kind == "approval":
                    response = self.http.post(f"/v1/inbox/{item.id}/resolve", json={"resolution": "once"})
                    assert response.json()["ok"], response.text
            detail = self.detail()
            task, = detail["project"]["tasks"]
            if len(task["runs"]) == 2 * (index + 1) and task["runs"][-1]["status"] == "reported":
                assert not self.worker_turns
                review = task["runs"][-1]["review"]
                assert review["evidence_linked"] is link_evidence
                assert review["verdict"] == ("assessment_recorded" if link_evidence else "unverified")
                assert review["source_reads"] == [NAME] and read_id in review["evidence"]
                assert task["runs"][-1]["session_id"].split("#")[1] != task["runs"][-2]["session_id"].split("#")[1]
                return detail
            time.sleep(0.02)
        raise AssertionError(("project did not finish its real author/reviewer pair", detail))


def _file(http, session, path):
    response = http.get(_artifact_url(session), params={"path": path})
    assert response.status_code == 200 and response.json()["ok"], response.text
    return response.json()["content"]


def _artifact_url(session, endpoint="read"):
    return f"/v1/sessions/{quote(session, safe='')}/artifacts/{endpoint}"


def _frozen_file(detail, reviewer):
    return Path(detail["project"]["workspace"]) / ".reviews" / reviewer["session_id"].split("#")[-1] / "source" / NAME


def _cold(settings):
    manager = SessionManager(data_dir=settings.manager.data_dir, provider=settings.provider, model="synthetic")
    token = manager.assistant_access.context_for("account-a")
    return TestClient(create_app(manager), headers={"X-Assistant-Context": token})


def test_reopened_author_links_read_three_exact_frozen_versions(setup):
    with client(setup) as http:
        project = ReadingProject(setup, http)
        for index in range(3):
            detail = project.produce(index)
        runs = detail["project"]["tasks"][0]["runs"]
        assert project.approvals == ["delegate_project_task", "continue_project_task", "continue_project_task"]
    calls = setup.provider.calls
    with _cold(setup) as reopened:
        verified = tuple(_file(reopened, run["session_id"], f"source/{NAME}") for run in runs[1::2])
        live = Path(detail["project"]["workspace"]) / NAME
        assert live.read_text() == VERSIONS[2]
        author = tuple(_file(reopened, run["session_id"], str(live) if index == 1 else NAME)
                       for index, run in enumerate(runs[::2]))
        print(json.dumps({"reopened": True, "frozen": verified, "author": author}, ensure_ascii=False))
        assert verified == VERSIONS
        assert author == VERSIONS
        for index, run in enumerate(runs[::2]):
            download = reopened.get(_artifact_url(run["session_id"], "stream"), params={"path": NAME, "download": True})
            assert download.status_code == 200 and download.content == VERSIONS[index].encode()
            assert download.headers["X-Kdna-Work-Artifact-History"] == "verified"
            assert download.headers["etag"] == f'"{hashlib.sha256(download.content).hexdigest()}"'
        _frozen_file(detail, runs[1]).write_text("旧冻结文件已被修改。")
        refused = reopened.get(_artifact_url(runs[0]["session_id"]), params={"path": NAME})
        assert refused.json()["error"] == "project_delivery_snapshot_unavailable"
        assert live.read_text() == VERSIONS[2]
    assert setup.provider.calls == calls


def test_reopened_author_read_never_falls_back_to_a_stale_session_workspace(setup, tmp_path):
    with client(setup) as http:
        project = ReadingProject(setup, http)
        first = project.produce(0)
        row, = first["owner_deliveries"]
        stale_root = tmp_path / "previous-workspace"
        stale_root.mkdir()
        (stale_root / NAME).write_text(VERSIONS[2])
    with _cold(setup) as reopened:
        reopened.app.state.manager.session_store.set_workspace(row["attempt"], str(stale_root))
        assert _file(reopened, row["attempt"], NAME) == VERSIONS[0]
        for endpoint in ("read", "stream"):
            stale = reopened.get(_artifact_url(row["attempt"], endpoint), params={"path": str(stale_root / NAME)})
            assert stale.json()["error"] == "project_delivery_snapshot_unavailable"


def test_frozen_author_download_rechecks_owner_before_sending_body(setup):
    from coworker.assistant_access import request_lease
    from coworker.super_assistant import AssistantIdentityError

    with client(setup) as http:
        project = ReadingProject(setup, http)
        first = project.produce(0)
        row, = first["owner_deliveries"]
        access = setup.manager.assistant_access
        lease = access.authenticate(setup.ctx)
        endpoint = next(route.endpoint for route in http.app.routes
                        if getattr(route, "name", "") == "session_artifact_stream")
        events = []

        async def send(message):
            events.append(message)
            if message["type"] == "http.response.start":
                access.invalidate()
                access.context_for("account-a")

        async def receive():
            return {"type": "http.disconnect"}

        async def download():
            token = request_lease.set(lease)
            try:
                scope = {"type": "http", "method": "GET", "headers": [],
                         "assistant_guard": lambda: access.check(row["attempt"], lease)}
                response = endpoint(row["attempt"], NAME, Request(scope), download=True)
                assert response.status_code == 200
                with pytest.raises(AssistantIdentityError):
                    await response(scope, receive, send)
            finally:
                request_lease.reset(token)

        asyncio.run(download())
        assert not any(event.get("body") for event in events)


def test_review_report_opens_only_from_its_own_reviewer_attempt_and_registered_bytes(setup):
    with client(setup) as http:
        project = ReadingProject(setup, http)
        for index in range(3):
            detail = project.produce(index, link_evidence=index != 2)
        runs = detail["project"]["tasks"][0]["runs"]
        reviewers = runs[1::2]
        records = {artifact["id"]: artifact for artifact in detail["project"]["artifacts"]}

    calls = setup.provider.calls
    with _cold(setup) as reopened:
        for run in reversed(reviewers):
            session = run["session_id"]
            target = Path(run["artifact"])
            record, = [records[artifact_id] for artifact_id in run["review"]["artifacts"]]
            raw = target.read_bytes()
            assert target.is_absolute() and record["path"] == str(target)
            assert record["sha256"] == hashlib.sha256(raw).hexdigest()
            response = reopened.get(_artifact_url(session), params={"path": str(target)})
            assert response.status_code == 200 and response.json()["ok"], response.text
            assert response.json()["historical"] is True and response.json()["content"].encode() == raw
            download = reopened.get(_artifact_url(session, "stream"), params={"path": str(target), "download": True})
            assert download.status_code == 200 and download.content == raw
            assert download.headers["etag"] == f'"{record["sha256"]}"'

        latest = reviewers[-1]["session_id"]
        siblings = [Path(reviewers[0]["artifact"]), Path(runs[-2]["artifact"]),
                    Path(detail["project"]["workspace"]) / NAME]
        for refused_path in siblings:
            denied = reopened.get(_artifact_url(latest), params={"path": str(refused_path)})
            assert not denied.json()["ok"], denied.text
        assert _file(reopened, latest, f"source/{NAME}") == VERSIONS[2]

        target = Path(reviewers[-1]["artifact"])
        assert reopened.get(_artifact_url(latest, "stream"), params={"path": str(target)},
                            headers={"X-Assistant-Context": ""}).status_code == 403
        original = target.read_bytes()
        target.write_text("旧复核报告已改变。")
        denied = reopened.get(_artifact_url(latest), params={"path": str(target)})
        assert denied.json()["error"] == "project_delivery_snapshot_unavailable"
        target.write_bytes(original)
        chain = reopened.app.state.manager.data_dir / "projects" / f"{project.project_id}.artifacts.chain.jsonl"
        digest = hashlib.sha256(original).hexdigest()
        chain.write_text(chain.read_text().replace(digest, "0" * 64))
        refused = reopened.get(_artifact_url(latest, "stream"), params={"path": str(target)})
        assert refused.status_code == 404 and refused.json()["error"] == "project_delivery_snapshot_unavailable"
    assert setup.provider.calls == calls


def _decision(http, pid, row, verdict, feedback="", **request):
    body = {key: row[key] for key in ("attempt", "artifact_sha256", "report_sha256", "review_token")}
    path = f"/v1/projects/{pid}/tasks/{row['task_id']}/deliveries/{row['artifact_id']}/decision"
    return http.post(path, json={**body, "verdict": verdict, "feedback": feedback}, **request)


def test_managed_owner_returns_then_accepts_without_rewriting_earlier_review(setup):
    feedback = "改到周日15点，地点待定保持。"
    with client(setup) as http:
        project = ReadingProject(setup, http)
        first = project.produce(0)
        row, = first["owner_deliveries"]
        assert row["draft"] == {"path": NAME, "bytes": len(VERSIONS[0].encode())}
        assert row["artifact_sha256"] == hashlib.sha256(VERSIONS[0].encode()).hexdigest()
        assert all(artifact["id"] != row["artifact_id"] for artifact in first["project"]["artifacts"])
        previous = copy.deepcopy(first["project"]["tasks"][0]["runs"])
        frozen = _frozen_file(first, previous[1])
        frozen.write_text("冻结稿遭到替换。")
        refused = _decision(http, project.project_id, row, "return", feedback)
        assert refused.status_code == 409 and refused.json()["code"] == "project_owner_delivery_snapshot_changed"
        assert project.detail()["owner_deliveries"][0]["decision"] is None
        frozen.write_text(VERSIONS[0])
        response = _decision(http, project.project_id, row, "return", feedback)
        assert response.status_code == 200 and not response.json()["idempotent"], response.text
        first_receipt = response.json()["decision"]
        assert _decision(http, project.project_id, row, "return", feedback).json()["idempotent"]
        assert _decision(http, project.project_id, row, "accept").status_code == 409
        assert project.detail()["project"]["tasks"][0]["runs"] == previous
        assert project.update()["owner_decision"] == {"attempt": row["attempt"], "status": "returned",
                                                       "accepted": 0, "returned": 1, "undecided": 0}

        second = project.produce(1, feedback=feedback)
        later = next(r for r in second["owner_deliveries"] if r["status"] == "pending")
        assert later["artifact_sha256"] == hashlib.sha256(VERSIONS[1].encode()).hexdigest()
        assert later["review"]["status"] == "assessment_recorded"
        assert "owner_decision" not in project.update()
        assert second["project"]["tasks"][0]["runs"][:2] == previous
        response = _decision(http, project.project_id, later, "accept")
        assert response.status_code == 200, response.text
        later_receipt = response.json()["decision"]
        update = project.update()
        assert update["owner_decision"] == {"attempt": later["attempt"], "status": "accepted",
                                            "accepted": 1, "returned": 0, "undecided": 0}
        assert update["accepted"] is False and update["review_status"] == "assessment_recorded"
        assert "待你验收" not in update["summary"]
        latest, = [row for row in project.produce(2)["owner_deliveries"] if row["status"] == "pending"]
        assert "owner_decision" not in project.update()
        before_close = project.detail()

    calls = setup.provider.calls
    with _cold(setup) as reopened:
        cold = reopened.get(f"/v1/projects/{project.project_id}").json()
        assert cold == before_close
        rows = {r["status"]: r for r in cold["owner_deliveries"]}
        assert rows["returned"]["decision"] == first_receipt
        assert rows["accepted"]["decision"] == later_receipt
        assert _file(reopened, row["attempt"], NAME) == VERSIONS[0]
        assert _file(reopened, later["attempt"], NAME) == VERSIONS[1]
        assert _file(reopened, latest["attempt"], NAME) == VERSIONS[2]
    assert setup.provider.calls == calls


def test_identical_or_unwritten_revisions_do_not_create_a_new_draft(setup):
    with client(setup) as http:
        project = ReadingProject(setup, http)
        first = project.produce(0)
        row, = first["owner_deliveries"]
        assert row["status"] == "pending" and row["review"]["status"] == "assessment_recorded"
        for index, write in enumerate((False, True), 1):
            later = project.produce(index, content=VERSIONS[0], write=write)
            unchanged, = later["owner_deliveries"]
            assert unchanged["artifact_id"] == row["artifact_id"] and unchanged["status"] == "superseded"
            assert not any(item["kind"] == "owner-delivery" for item in later["needs_you"])


def test_late_owner_decides_older_reviewed_revision_and_returns_unverified_current_draft(setup):
    with client(setup) as http:
        project = ReadingProject(setup, http)
        for index in range(3):
            detail = project.produce(index, link_evidence=index != 2)
        history = copy.deepcopy(detail["project"]["tasks"][0]["runs"])
        initial, older, latest = sorted(detail["owner_deliveries"], key=lambda row: row["attempt_number"])
        assert not any(row["decision"] for row in (initial, older, latest))
        response = _decision(http, project.project_id, older, "accept")
        assert response.status_code == 200, response.text
        old_receipt = response.json()["decision"]
        assert older["status"] == "superseded" and older["allowed_decisions"] == ["accept", "return"]
        assert latest["status"] == "pending" and latest["allowed_decisions"] == ["return"]
        assert latest["review"]["status"] == "unverified" and latest["review"]["reviewer_session"] == history[-1]["session_id"]
        assert {item["id"] for item in detail["needs_you"] if item["kind"] == "owner-delivery"} == {latest["artifact_id"]}
        assert "owner_decision" not in project.update()
        refused = _decision(http, project.project_id, latest, "accept")
        assert refused.status_code == 409 and refused.json()["code"] == "project_owner_delivery_review_required"
        assert _decision(http, project.project_id, latest, "return").status_code == 400
        response = _decision(http, project.project_id, latest, "return", "复核引用未通过，请补实际证据编号。")
        assert response.status_code == 200, response.text
        latest_receipt = response.json()["decision"]
        assert project.update()["owner_decision"]["status"] == "returned"
        assert project.detail()["project"]["tasks"][0]["runs"] == history

    calls = setup.provider.calls
    with _cold(setup) as reopened:
        cold = reopened.get(f"/v1/projects/{project.project_id}").json()
        rows = {row["attempt"]: row for row in cold["owner_deliveries"]}
        assert rows[initial["attempt"]]["decision"] is None
        for row, receipt in [(older, old_receipt), (latest, latest_receipt)]:
            assert rows[row["attempt"]]["decision"] == receipt
            assert rows[row["attempt"]]["allowed_decisions"] == []
        assert cold["project"]["tasks"][0]["runs"] == history
        assert tuple(_file(reopened, row["attempt"], NAME) for row in (initial, older, latest)) == VERSIONS
    assert setup.provider.calls == calls


def test_managed_delivery_rechecks_identity_at_save_and_keeps_execution_routes_closed(setup, monkeypatch):
    from coworker.assistant_workspace import AssistantWorkspace

    with client(setup) as http:
        project = ReadingProject(setup, http)
        first = project.produce(0)
        row, = first["owner_deliveries"]
        manager = setup.manager
        store = manager.project_service().store
        path = store.path_for(project.project_id)
        before = path.read_bytes()
        calls = setup.provider.calls
        must_deny = {
            f"/v1/projects/{project.project_id}/tasks/{row['task_id']}/run": {},
            f"/v1/projects/{project.project_id}/tasks/{row['task_id']}/followups": {},
        }
        for route, body in must_deny.items():
            assert http.post(route, json=body).status_code == 403
        assert _decision(http, project.project_id, row, "accept", headers={"X-Assistant-Context": ""}).status_code == 403

        with monkeypatch.context() as canonical:
            canonical.setattr(AssistantWorkspace, "conversation", lambda *_: "formerly-canonical")
            assert project.detail()["owner_deliveries"] == []
            assert _decision(http, project.project_id, row, "accept").status_code == 403

        original_save = store.save

        def revoke_while_saving(changed, *, expect_revision=None):
            assert changed.messages[-1].refs["owner_delivery_decision"]["verdict"] == "accept"
            setup.current["user_id"] = "account-b"  # Store's protected callback must recheck after this transition.
            return original_save(changed, expect_revision=expect_revision)

        with monkeypatch.context() as concurrent:
            concurrent.setattr(store, "save", revoke_while_saving)
            assert _decision(http, project.project_id, row, "accept").status_code == 403
        assert path.read_bytes() == before
        foreign = manager.assistant_access.context_for("account-b")
        assert _decision(http, project.project_id, row, "accept", headers={"X-Assistant-Context": foreign}).status_code == 403
        setup.current["user_id"] = "account-a"
        renewed = {"X-Assistant-Context": manager.assistant_access.context_for("account-a")}
        assert _decision(http, project.project_id, row, "accept", headers=renewed).status_code == 200
        assert setup.provider.calls == calls
