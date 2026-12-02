"""G5 v1 — "再派单": hand a non-running task to another member (user-initiated only).

Ruled by the commander 2026-09-25 (all three inside the existing model and funnel):

1. **only the user** may hand over — agents must not move work on their own;
2. **no acceptance step** in v1 — no new record type and no new state: the trace reuses the
   existing `MessageKind.DISPATCH` event;
3. **only non-running tasks** — `running` is refused, fail closed, without writing anything.

RED before this change, by observation: the service had no `handoff_task` and the host had no route
(so the HTTP cases 404), and `retry_interrupted_task` deliberately leaves `assignee` alone — the
state `playbook.py:625` already reports as «干活的人已移出项目，这件活没人接» had no way out.
"""

from __future__ import annotations

import pytest

A_ID = "r-editor-a"   # 编辑甲
B_ID = "r-editor-b"   # 编辑乙
MISSING_ID = "r-nobody"
PROJECT_ID = "p0123456789ab"
TASK_ID = "t1"


def _project(*, task_status: str, assignee: str = A_ID) -> object:
    """A real project object with two members and one task, built from the product's own model."""
    from coworker.projects.models import Agent, Assignment, Project, TaskRecord

    return Project(
        id=PROJECT_ID,
        title="课程项目",
        goal="写准确的课程说明",
        workspace="/tmp/ws",
        owner="user",
        coordinator_agent_id=A_ID,
        agents=[
            Agent(id=A_ID, name="编辑甲", project_id=PROJECT_ID),
            Agent(id=B_ID, name="编辑乙", project_id=PROJECT_ID),
        ],
        assignments=[
            Assignment(id="as1", project_id=PROJECT_ID, agent_id=A_ID, role_id="r-editor"),
            Assignment(id="as2", project_id=PROJECT_ID, agent_id=B_ID, role_id="r-editor"),
        ],
        tasks=[
            TaskRecord(
                id=TASK_ID, project_id=PROJECT_ID, title="写第一章", instructions="照着大纲写",
                assignee=assignee, status=task_status, criteria=["说明来源"],
            )
        ],
    )


def _setup(tmp_path, monkeypatch, *, task_status="queued", assignee=A_ID):
    from coworker.server import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    service = manager.project_service()
    service.store.create(_project(task_status=task_status, assignee=assignee))
    return manager, service


def _task(service):
    return service.store.get(PROJECT_ID).task(TASK_ID)


def _dispatches(service):
    return [m for m in service.store.get(PROJECT_ID).messages if m.kind == "dispatch"]


def _battle_map(service):
    from coworker.projects.playbook import PlaybookService

    return PlaybookService(service).battle_map(PROJECT_ID)


# --------------------------------------------------------------------------- #
# the action itself
# --------------------------------------------------------------------------- #


def test_the_user_can_hand_a_queued_task_to_another_member(tmp_path, monkeypatch):
    _manager, service = _setup(tmp_path, monkeypatch)
    before = len(_dispatches(service))

    task = service.handoff_task(PROJECT_ID, TASK_ID, to=B_ID, decided_by="user", reason="甲去休假")

    assert task.assignee == B_ID and _task(service).assignee == B_ID, "the change is persisted"
    events = _dispatches(service)
    assert len(events) == before + 1, "the hand-over leaves exactly one durable DISPATCH event"
    event = events[-1]
    assert event.frm == "user" and event.to == B_ID and event.kind == "dispatch"
    assert event.refs["task_id"] == TASK_ID and event.refs["handoff_from"] == A_ID
    assert event.refs["handoff_to"] == B_ID and "甲去休假" in event.refs["reason"]
    assert A_ID in event.body and B_ID in event.body


def test_a_task_with_no_one_on_it_can_be_given_to_someone(tmp_path, monkeypatch):
    """The case `playbook.py:625` names: «干活的人已移出项目，这件活没人接»."""
    _manager, service = _setup(tmp_path, monkeypatch, assignee="")
    task = service.handoff_task(PROJECT_ID, TASK_ID, to=B_ID, decided_by="user")
    assert task.assignee == B_ID
    assert "（原来没人接）" in _dispatches(service)[-1].body


# --------------------------------------------------------------------------- #
# fail closed: a running task, and nothing written on any refusal
# --------------------------------------------------------------------------- #


def test_a_running_task_is_refused_and_nothing_is_written(tmp_path, monkeypatch):
    from coworker.projects import ProjectError

    _manager, service = _setup(tmp_path, monkeypatch, task_status="running")
    before = len(_dispatches(service))
    with pytest.raises(ProjectError) as caught:
        service.handoff_task(PROJECT_ID, TASK_ID, to=B_ID, decided_by="user")
    assert "不能中途换人" in str(caught.value)
    assert _task(service).assignee == A_ID, "a refused hand-over must not touch the assignee"
    assert len(_dispatches(service)) == before, "…and must not leave an event behind"


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"to": B_ID, "decided_by": "agent"}, "只能由用户发起"),
        ({"to": B_ID, "decided_by": ""}, "只能由用户发起"),
        ({"to": "", "decided_by": "user"}, "必须指定接手的成员"),
        ({"to": MISSING_ID, "decided_by": "user"}, "不在这个项目里"),
        ({"to": A_ID, "decided_by": "user"}, "没有变化"),
    ],
)
def test_refusals_are_named_and_change_nothing(tmp_path, monkeypatch, kwargs, expected):
    from coworker.projects import ProjectError

    _manager, service = _setup(tmp_path, monkeypatch)
    before = len(_dispatches(service))
    with pytest.raises(ProjectError) as caught:
        service.handoff_task(PROJECT_ID, TASK_ID, **kwargs)
    assert expected in str(caught.value)
    assert _task(service).assignee == A_ID and len(_dispatches(service)) == before


def test_an_archived_member_cannot_be_the_receiver(tmp_path, monkeypatch):
    from coworker.projects import ProjectError

    _manager, service = _setup(tmp_path, monkeypatch)
    project = service.store.get(PROJECT_ID)
    project.agent(B_ID).archived = True
    service.store.save(project)
    with pytest.raises(ProjectError) as caught:
        service.handoff_task(PROJECT_ID, TASK_ID, to=B_ID, decided_by="user")
    assert "已经移出项目" in str(caught.value)
    assert _task(service).assignee == A_ID


# --------------------------------------------------------------------------- #
# it closes the state the playbook already reports
# --------------------------------------------------------------------------- #


def test_the_playbook_no_longer_says_nobody_took_it_after_a_handover(tmp_path, monkeypatch):
    _manager, service = _setup(tmp_path, monkeypatch, task_status="rejected")
    # 干活的甲被移出项目 → 作战图说"这件活没人接"（诊断已在，动作才是缺的）
    project = service.store.get(PROJECT_ID)
    project.agent(A_ID).archived = True
    service.store.save(project)
    reasons = [str(row.get("why")) for row in _battle_map(service).get("stuck", [])]
    assert any("没人接" in reason for reason in reasons), reasons

    service.handoff_task(PROJECT_ID, TASK_ID, to=B_ID, decided_by="user", reason="甲已离场")

    reasons = [str(row.get("why")) for row in _battle_map(service).get("stuck", [])]
    assert not any("没人接" in reason for reason in reasons), reasons


# --------------------------------------------------------------------------- #
# the product surface: one route, the same funnel as its neighbours
# --------------------------------------------------------------------------- #


def _client(manager):
    from fastapi.testclient import TestClient

    from coworker.server import create_app

    return TestClient(create_app(manager))


def test_the_route_serves_the_handoff(tmp_path, monkeypatch):
    manager, _service = _setup(tmp_path, monkeypatch)
    with _client(manager) as client:
        ok = client.post(f"/v1/projects/{PROJECT_ID}/tasks/{TASK_ID}/handoff",
                         json={"to": B_ID, "decided_by": "user", "reason": "交接"})
        assert ok.status_code == 200 and ok.json()["ok"] is True, ok.text
        assert ok.json()["task"]["assignee"] == B_ID

        refused = client.post(f"/v1/projects/{PROJECT_ID}/tasks/{TASK_ID}/handoff",
                              json={"to": B_ID, "decided_by": "user"})
        assert refused.status_code == 200 and refused.json()["ok"] is False
        assert "没有变化" in refused.json()["error"]


def test_the_route_refuses_a_running_task(tmp_path, monkeypatch):
    manager, _service = _setup(tmp_path, monkeypatch, task_status="running")
    with _client(manager) as client:
        response = client.post(f"/v1/projects/{PROJECT_ID}/tasks/{TASK_ID}/handoff",
                               json={"to": B_ID, "decided_by": "user"})
        assert response.json()["ok"] is False and "不能中途换人" in response.json()["error"]


# --------------------------------------------------------------------------- #
# the display projection (G5 显示层): the task row carries the hand-over + whether
# an entry may be offered — derived from the existing DISPATCH events, never stored twice
# --------------------------------------------------------------------------- #


def test_the_project_detail_projects_the_latest_handoff_onto_the_task(tmp_path, monkeypatch):
    manager, service = _setup(tmp_path, monkeypatch)
    service.handoff_task(PROJECT_ID, TASK_ID, to=B_ID, decided_by="user", reason="甲去休假")

    detail = manager.project_detail(PROJECT_ID)
    row = next(r for r in detail["project"]["tasks"] if r["id"] == TASK_ID)
    assert row["handoff"]["from"] == A_ID and row["handoff"]["to"] == B_ID
    assert row["handoff"]["reason"] == "甲去休假" and row["handoff"]["at"] > 0
    assert row["handoff"]["by"] == "user"
    assert row["can_handoff"] is True, "a queued task may offer the entry"


def test_a_task_that_was_never_handed_over_carries_no_handoff(tmp_path, monkeypatch):
    manager, _service = _setup(tmp_path, monkeypatch)
    row = next(r for r in manager.project_detail(PROJECT_ID)["project"]["tasks"] if r["id"] == TASK_ID)
    assert "handoff" not in row, "no invented record: the field appears only after a real hand-over"


def test_a_running_task_may_not_offer_a_handoff_entry(tmp_path, monkeypatch):
    """The display rule and the backend rule are one judgement: running ⇒ no entry."""
    manager, _service = _setup(tmp_path, monkeypatch, task_status="running")
    row = next(r for r in manager.project_detail(PROJECT_ID)["project"]["tasks"] if r["id"] == TASK_ID)
    assert row["can_handoff"] is False


def test_a_retry_dispatch_is_not_mistaken_for_a_handoff(tmp_path, monkeypatch):
    """`retry` also appends a DISPATCH event; only events with `handoff_to` are hand-overs."""
    manager, service = _setup(tmp_path, monkeypatch, task_status="interrupted")
    service.retry_interrupted_task(PROJECT_ID, TASK_ID, decided_by="user",
                                  acknowledge_possible_side_effects=True)
    row = next(r for r in manager.project_detail(PROJECT_ID)["project"]["tasks"] if r["id"] == TASK_ID)
    assert "handoff" not in row


def test_no_agent_tool_wraps_the_handoff_route():
    """Rule 1 held mechanically: nothing in the model's tool surface can reach this action."""
    import pathlib

    from coworker.tools.assistant_projects import NAMES

    assert not [name for name in NAMES if "handoff" in name]
    root = pathlib.Path(__file__).resolve().parents[1]
    hits = [
        path for path in root.rglob("*.py")
        if "handoff_task" in path.read_text(encoding="utf-8") and "tests" not in path.parts
    ]
    assert hits, "the service method exists"
    for path in hits:
        assert path.name in {"service.py", "app.py"}, (
            f"handoff_task must stay on the service + host route only, not in {path}"
        )
