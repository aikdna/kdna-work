"""**第 163 件 · 失败分类进产品**（能力主攻表第 7 条）——三类 ＋ 兜底，**一条只进一格**。

* **甲 `environment_side`** 环境/判据侧（判据没跑起来）；
* **乙 `no_artifact`** 没落产物（判据跑了、产物缺/空）；
* **丙 `judged_wrong`** 产物齐但判错（判据跑了、产物在、实质断言没过）；
* **未归类 `unclassified`**（三条都不成立 ⇒ 如实计数，不硬塞）。

两条**必须**成立的边界（派单 §① 逐字）：
**「环境失败不得被记成判错」**（甲先于丙）／**「没落产物不得被记成环境」**（判据跑起来了却报没产物 ⇒ 乙）。
还有一条产品侧的：**⛔ 记账只落字段、不改卡面**（界面冻结）——本件只核 `task.review["failure"]`
与事件 `refs["failure_class"]`，**不碰任何上屏文案**。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.projects import (
    ENVIRONMENT_SIDE,
    FAILURE_CLASSES,
    JUDGED_WRONG,
    NO_ARTIFACT,
    UNCLASSIFIED,
    CreatedBy,
    InMemoryResidentRoster,
    PlanStore,
    PlaybookService,
    ProjectService,
    ProjectStore,
    classify_failure,
    summarize_failures,
)


def _landed_row(path: str = "/tmp/deck.md", size: int = 128) -> dict:
    return {"id": "a-1", "path": path, "exists": True, "bytes": size}


def _missing_row(path: str = "/tmp/gone.md") -> dict:
    return {"id": "a-2", "path": path, "exists": False, "bytes": 0}


def _evaluation(*, all_passed: bool, failed: list[str] | None = None) -> dict:
    return {"results": [], "passed": 0 if not all_passed else 1,
            "failed": list(failed or ([] if all_passed else ["c-no-placeholder"])),
            "all_passed": all_passed}


# ── 分类器：三格 ＋ 兜底，一条只进一格 ─────────────────────────────────────


def test_the_class_set_is_closed_and_every_result_is_exactly_one_of_them():
    rows = [
        classify_failure(artifacts=[_landed_row()], evaluation=_evaluation(all_passed=False)),
        classify_failure(artifacts=[], evaluation=_evaluation(all_passed=True)),
        classify_failure(artifacts=[_landed_row()], evaluation_error="deps missing"),
        classify_failure(artifacts=[_landed_row()], evaluation=_evaluation(all_passed=True)),
    ]
    assert set(FAILURE_CLASSES) == {ENVIRONMENT_SIDE, NO_ARTIFACT, JUDGED_WRONG, UNCLASSIFIED}
    assert [r["class"] for r in rows] == [
        JUDGED_WRONG, NO_ARTIFACT, ENVIRONMENT_SIDE, UNCLASSIFIED,
    ]
    for row in rows:
        assert row["class"] in FAILURE_CLASSES          # **闭集**：没有第五个词
        assert isinstance(row["why"], str) and row["why"]


def test_environment_failure_is_not_recorded_as_judged_wrong():
    """**甲先于丙**：判据侧没跑起来 ⇒ 环境/判据侧，**哪怕产物在、判据也报了不过**。"""

    row = classify_failure(
        artifacts=[_landed_row()],
        evaluation=_evaluation(all_passed=False, failed=["c-no-placeholder"]),
        evaluation_error="uv: dependency could not be fetched",
    )
    assert row["class"] == ENVIRONMENT_SIDE
    assert row["failed_criteria"] == []                  # **不把判据的失败算到这一格头上**
    assert "判据侧没跑起来" in row["why"]


def test_no_artifact_is_not_recorded_as_environment():
    """**乙不得被记成甲**：判据**跑起来了**（没有 evaluation_error）却报"没产物" ⇒ 乙。"""

    row = classify_failure(artifacts=[], evaluation=_evaluation(all_passed=False,
                                                                failed=["c-files-nonempty"]))
    assert row["class"] == NO_ARTIFACT
    assert row["evaluation_ran"] is True                 # ← 这一格恰恰证明"判据跑过"


def test_registered_but_missing_or_empty_artifacts_are_still_no_artifact():
    """产物**登记了**但都不存在／0 字节 ⇒ 还是乙（"登记 ≠ 落地"）。"""

    row = classify_failure(artifacts=[_missing_row(), _landed_row(size=0)],
                           evaluation=_evaluation(all_passed=False))
    assert row["class"] == NO_ARTIFACT
    assert (row["artifacts_total"], row["artifacts_landed"]) == (2, 0)


def test_landed_artifacts_with_failed_criteria_are_judged_wrong():
    row = classify_failure(artifacts=[_landed_row()],
                           evaluation=_evaluation(all_passed=False, failed=["c-no-placeholder"]))
    assert row["class"] == JUDGED_WRONG
    assert row["failed_criteria"] == ["c-no-placeholder"]   # **带读数，不靠猜**


def test_landed_artifacts_with_passing_criteria_fall_to_unclassified():
    """三格都不成立 ⇒ **未归类**（如实记，⛔ 不硬塞进某一格）。"""

    row = classify_failure(artifacts=[_landed_row()], evaluation=_evaluation(all_passed=True))
    assert row["class"] == UNCLASSIFIED
    assert "不硬塞" in row["why"]


def test_summarize_keeps_the_three_buckets_apart_and_counts_unclassified():
    """**"同一趟不再混成一个数"**：三格分开计数，未归类也单独计数（不并进别的格）。"""

    rows = [
        classify_failure(artifacts=[_landed_row()], evaluation_error="env"),
        classify_failure(artifacts=[], evaluation=_evaluation(all_passed=False)),
        classify_failure(artifacts=[_landed_row()], evaluation=_evaluation(all_passed=False)),
        classify_failure(artifacts=[_landed_row()], evaluation=_evaluation(all_passed=False)),
        classify_failure(artifacts=[_landed_row()], evaluation=_evaluation(all_passed=True)),
    ]
    counts = summarize_failures(rows)
    assert counts == {ENVIRONMENT_SIDE: 1, NO_ARTIFACT: 1, JUDGED_WRONG: 2,
                      UNCLASSIFIED: 1, "total": 5}
    assert counts[ENVIRONMENT_SIDE] + counts[NO_ARTIFACT] + counts[JUDGED_WRONG] != counts["total"]


# ── 产品侧接线：复查（记账）＋ 收活读数（审计）────────────────────────────


@pytest.fixture()
def service(tmp_path):
    return ProjectService(ProjectStore(tmp_path / "projects"), InMemoryResidentRoster(),
                          owner="owner")


def _member_task(service, project, *, criteria_refs, tmp_path, name="deco"):
    member = service.add_member(project.id, name=name, role_id="ppt", domain="课件",
                                by=CreatedBy.AGENT.value,
                                actor=project.coordinator_agent_id)
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=member["agent"].id,
        title="做一页", criteria=["一页只讲一个点"], criteria_refs=list(criteria_refs),
    )["task"]
    return member["agent"].id, task


def _roles(service, project):
    service.plan_roles(project.id, [{"id": "ppt", "title": "PPT"}])


def test_reject_records_the_failure_class_on_the_review_record(service, tmp_path):
    """**丙**：产物落了（真文件）、判据跑了但没过 ⇒ 复查记录带上 `failure.class = judged_wrong`。"""

    project = service.start_project("分类样例", owner="owner")
    _roles(service, project)
    agent_id, task = _member_task(service, project, criteria_refs=["c-no-placeholder"],
                                  tmp_path=tmp_path)
    doc = tmp_path / "deck.md"
    doc.write_text("# 页一\n- TODO 补齐\n", encoding="utf-8")   # **命中占位符判据 ⇒ 判据不过**
    service.report(project.id, task.id, agent_id=agent_id, summary="完成",
                   artifacts=[{"path": str(doc), "kind": "text"}])

    result = service.review(project.id, task.id, reviewer=project.coordinator_agent_id,
                            verdict="reject", reason="还有占位符")

    failure = result["task"].review["failure"]
    assert failure["class"] == JUDGED_WRONG
    assert failure["failed_criteria"] == ["c-no-placeholder"]
    assert failure["artifacts_landed"] == 1
    # **审计面**：同类分类也进了那条 review 事件（机器可读；body 那句人话没动）。
    event = [m for m in service.store.get(project.id).messages if m.kind == "review"][-1]
    assert event.refs["failure_class"] == JUDGED_WRONG
    assert event.body == "reject: 还有占位符"


def test_accept_records_no_failure_class(service, tmp_path):
    """**通过不是失败 ⇒ 不写这一格**（也不许在事件 refs 里出现 `failure_class`）。"""

    project = service.start_project("分类样例", owner="owner")
    _roles(service, project)
    agent_id, task = _member_task(service, project, criteria_refs=["c-no-placeholder"],
                                  tmp_path=tmp_path)
    doc = tmp_path / "deck.md"
    doc.write_text("# 页一\n- 一个点\n", encoding="utf-8")
    service.report(project.id, task.id, agent_id=agent_id, summary="完成",
                   artifacts=[{"path": str(doc), "kind": "text"}])

    result = service.review(project.id, task.id, reviewer=project.coordinator_agent_id,
                            verdict="accept", reason="符合判据")

    assert "failure" not in result["task"].review
    event = [m for m in service.store.get(project.id).messages if m.kind == "review"][-1]
    assert "failure_class" not in event.refs


def test_reject_without_machine_criteria_is_environment_side_not_judged_wrong(service, tmp_path):
    """**甲**（负向）：没有可机检判据 ⇒ 判据侧**没跑起来** ⇒ 环境/判据侧，**不许记成判错**。"""

    project = service.start_project("分类样例", owner="owner")
    _roles(service, project)
    agent_id, task = _member_task(service, project, criteria_refs=[], tmp_path=tmp_path)
    doc = tmp_path / "deck.md"
    doc.write_text("# 页一\n- 一个点\n", encoding="utf-8")
    service.report(project.id, task.id, agent_id=agent_id, summary="完成",
                   artifacts=[{"path": str(doc), "kind": "text"}])

    result = service.review(project.id, task.id, reviewer=project.coordinator_agent_id,
                            verdict="reject", reason="说不上来")

    failure = result["task"].review["failure"]
    assert failure["class"] == ENVIRONMENT_SIDE
    assert failure["class"] != JUDGED_WRONG
    assert failure["evaluation_ran"] is False


def test_reject_without_any_artifact_is_no_artifact_not_environment(service, tmp_path):
    """**乙**（负向）：判据**跑起来了**（有 `criteria_refs`），但一条产物都没落 ⇒ 没落产物，**不许记成环境**。"""

    project = service.start_project("分类样例", owner="owner")
    _roles(service, project)
    agent_id, task = _member_task(service, project, criteria_refs=["c-files-nonempty"],
                                  tmp_path=tmp_path)
    service.report(project.id, task.id, agent_id=agent_id, summary="完成")   # **无产物**

    result = service.review(project.id, task.id, reviewer=project.coordinator_agent_id,
                            verdict="reject", reason="没看到东西")

    failure = result["task"].review["failure"]
    assert failure["class"] == NO_ARTIFACT
    assert failure["class"] != ENVIRONMENT_SIDE
    assert failure["evaluation_ran"] is True
    assert failure["artifacts_total"] == 0


def test_playbook_evaluate_task_surfaces_the_failure_class(service, tmp_path):
    """**审计面**：收活读数不再是一个光秃秃的 pass/fail——判据没过时带上失败分类；全过时 `failure=None`。"""

    project = service.start_project("分类样例", owner="owner")
    _roles(service, project)
    agent_id, task = _member_task(service, project, criteria_refs=["c-no-placeholder"],
                                  tmp_path=tmp_path)
    doc = tmp_path / "deck.md"
    doc.write_text("# 页一\n- TODO 补齐\n", encoding="utf-8")
    service.report(project.id, task.id, agent_id=agent_id, summary="完成",
                   artifacts=[{"path": str(doc), "kind": "text"}])
    playbook = PlaybookService(service, PlanStore(tmp_path / "plans"))

    failing = playbook.evaluate_task(project.id, task.id)
    assert failing["all_passed"] is False
    assert failing["failure"]["class"] == JUDGED_WRONG

    doc.write_text("# 页一\n- 一个点\n", encoding="utf-8")     # 换掉占位符 ⇒ 判据全过
    passing = playbook.evaluate_task(project.id, task.id)
    assert passing["all_passed"] is True
    assert passing["failure"] is None
