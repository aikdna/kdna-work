"""930 整合 · 04 线提案①：失败面写下的复查记录也要按 04 的同一判据绑定。

`task.review` 的第一处写者是 `projects/service.py::review()`（04 线已按"待审那一版的**作者**"
判，转派改变不了作者）。但 `manager.py::_note_project_task_failure()` 是**第二处写者**：
一次**复查运行失败**（`task.runs[-1]["purpose"] == "review"`）时，它把 `assignee` 写成
**现在的接单人**、且无条件 `independent=True`。

于是"甲写完 → 用户转派给乙 → 甲来复查、这一轮复查失败"会留下一条
`independent=True / assignee=乙` 的假独立凭据——与 04 线刚修掉的那一条同源。

修法：按 04 线的**同一判据**（复查人不能是待审那一版的作者）绑定 `assignee` 与 `independent`；
待审那一版的作者取自**复查运行绑定的那次尝试坐标**（`runs[-1]["review_of"]`）＋报告侧证据。
"""

from __future__ import annotations

from pathlib import Path

from coworker.server.manager import SessionManager


def _project(tmp_path: Path, name: str):
    ws = tmp_path / name / "ws"
    ws.mkdir(parents=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    service = manager.project_service()
    project = service.start_project("复查项目", goal="写一章", workspace=str(ws), owner="owner")
    service.plan_roles(project.id, [
        {"id": "editor", "title": "编辑", "kind": "specialist"},
        {"id": "review", "title": "审校", "kind": "reviewer"},
    ])
    a = service.add_member(project.id, name="编辑甲", role_id="editor",
                           domain="讲稿", by="user", force_new=True)["agent"].id
    b = service.add_member(project.id, name="编辑乙", role_id="editor",
                           domain="讲稿", by="user", force_new=True)["agent"].id
    c = service.add_member(project.id, name="审校丙", role_id="review",
                           domain="审校", by="user", force_new=True)["agent"].id
    return manager, service, service.store.get(project.id), a, b, c


def _author_reported_a_version(service, project, author):
    """甲交出一版（当前报告的作者＝甲）——待审那一版就是甲的。"""

    task = service.dispatch(project.id, frm=project.coordinator_agent_id, to=author,
                            title="写第一章", instructions="照着大纲写",
                            criteria=["有来源"])["task"]
    service.report(project.id, task.id, agent_id=author, summary="第一章写好了",
                   detail="正文在稿里")
    return task.id


def _stage_failed_review(service, project, task_id, *, reviewer, reviewed_attempt):
    """把现场摆成"一次复查运行正在跑、且失败"：`runs[-1]` 是复查那次尝试。"""

    stored = service.store.get(project.id)
    task = stored.task(task_id)
    task.runs.append({
        "session_id": f"{project.id}#{reviewer}#{task_id}#review-failed",
        "status": "running",
        "started_at": 0.0,
        "purpose": "review",
        "review_of": reviewed_attempt,
        "source_sha256": "cafe" * 16,
    })
    service.store.save(stored)


def _review_record(service, project, task_id):
    return dict(service.store.get(project.id).task(task_id).review or {})


# ── 反例：作者自己复查、这一轮复查失败 ⇒ 不许留下"独立"凭据 ────────────────


def test_a_failed_self_review_of_a_handed_over_task_is_not_independent(tmp_path):
    manager, service, project, a, b, c = _project(tmp_path, "self-review")
    task_id = _author_reported_a_version(service, project, a)
    impl_attempt = f"{project.id}#{a}#{task_id}#impl"

    service.handoff_task(project.id, task_id, to=b, decided_by="user", reason="甲去休假")
    assert service.store.get(project.id).task(task_id).assignee == b
    _stage_failed_review(service, project, task_id, reviewer=a, reviewed_attempt=impl_attempt)

    manager._note_project_task_failure(project.id, task_id, a, "复查这一轮没跑完")

    record = _review_record(service, project, task_id)
    assert record["reviewer"] == a
    assert record["independent"] is False, "作者的自审不许写成独立复查"
    assert record["assignee"] == a, "绑到待审那一版的作者，而不是转派之后的接单人"


def test_a_handover_cannot_relabel_the_author_as_independent_on_the_failure_path(tmp_path):
    """转派让作者与接单人分家**不能**成为"假独立"的通道（04 线反例①的失败面同款）。"""

    manager, service, project, a, b, c = _project(tmp_path, "relabeled")
    task_id = _author_reported_a_version(service, project, a)
    impl_attempt = f"{project.id}#{a}#{task_id}#impl"
    service.handoff_task(project.id, task_id, to=b, decided_by="user")
    _stage_failed_review(service, project, task_id, reviewer=a, reviewed_attempt=impl_attempt)

    manager._note_project_task_failure(project.id, task_id, a, "复查失败")

    record = _review_record(service, project, task_id)
    assert record["assignee"] == a and record["independent"] is False
    # 转派本身没被顶替：接单人仍是乙
    assert service.store.get(project.id).task(task_id).assignee == b


# ── 正向控制：真正独立的复查失败，照旧留下独立凭据、且归属正确 ─────────────


def test_a_failed_independent_review_keeps_the_independent_credential(tmp_path):
    manager, service, project, a, b, c = _project(tmp_path, "independent")
    task_id = _author_reported_a_version(service, project, a)
    impl_attempt = f"{project.id}#{a}#{task_id}#impl"
    service.handoff_task(project.id, task_id, to=b, decided_by="user")
    _stage_failed_review(service, project, task_id, reviewer=c, reviewed_attempt=impl_attempt)

    manager._note_project_task_failure(project.id, task_id, c, "复查失败")

    record = _review_record(service, project, task_id)
    assert record["reviewer"] == c
    assert record["independent"] is True, "真正独立的复查失败照旧留下独立凭据"
    assert record["assignee"] == a, "归属仍是待审那一版的作者"
    assert record["reviewer_session"] != record["assignee_session"]
    # 既有留痕形状一个字没动
    assert record["verdict"] == "unverified" and record["stale"] is False
    assert record["machine_verified"] is False and record["accepted"] is False
    assert record["criteria"] == ["有来源"]


def test_the_failure_record_still_marks_the_task_interrupted_and_reports(tmp_path):
    """失败面既有行为（消息 ＋ interrupted ＋ run 状态）逐字保留。"""

    manager, service, project, a, b, c = _project(tmp_path, "behaviour")
    task_id = _author_reported_a_version(service, project, a)
    impl_attempt = f"{project.id}#{a}#{task_id}#impl"
    _stage_failed_review(service, project, task_id, reviewer=c, reviewed_attempt=impl_attempt)

    manager._note_project_task_failure(project.id, task_id, c, "复查失败：超时")

    stored = service.store.get(project.id)
    task = stored.task(task_id)
    assert task.status == "interrupted"
    assert task.runs[-1]["status"] == "interrupted" and task.runs[-1]["reason"] == "复查失败：超时"
    failures = [m for m in stored.messages
                if m.kind == "report" and (m.refs or {}).get("execution") == "failed"]
    assert len(failures) == 1 and failures[0].body == "执行失败：复查失败：超时"
    assert failures[0].refs["task_id"] == task_id
