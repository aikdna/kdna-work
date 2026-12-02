"""阶段二第 04 线 · 改稿归属 —— **归到正确的员工与尝试，旧版留着**。

路线图 §6 阶段二第 04 行的后半句：「后续改稿要归到正确的员工与尝试，且**保留旧版**」。

反例 ③（本文件）：甲交了第一版 → 用户把活交给乙 → 乙交第二版。修前：``task.report``
被**整只替换**成乙那一版——第一版的正文、谁写的、属于哪次尝试，在项目对象里**没有留下坐标**
（``artifacts`` 记录还在，但"那份报告是谁哪一版"已经不可核）。修后：当前报告自带
``author`` / ``attempt``；被取代的那一版进 ``supersedes``，冷重建后仍可逐字核对。

同一条边界还有"迟到事件"那一面：旧作者在交活之后**再汇报**，不许把当前这一版顶掉
（``report()`` 只认当前接单人）——这里把它钉住，因为"旧尝试迟到事件替换当前报告"
正是"保留旧版"的反面。
"""

from __future__ import annotations

import hashlib

import pytest

from coworker.projects import (
    InMemoryResidentRoster,
    ProjectError,
    ProjectService,
    ProjectStore,
)


@pytest.fixture()
def service(tmp_path):
    return ProjectService(ProjectStore(tmp_path / "projects"), InMemoryResidentRoster(),
                          owner="owner")


def _two_members(service):
    project = service.start_project("课程项目", owner="owner", workspace="/tmp/ws")
    service.plan_roles(project.id, [{"id": "editor", "title": "编辑", "kind": "specialist"}])
    a = service.add_member(project.id, name="编辑甲", role_id="editor", domain="讲稿",
                           by="user", force_new=True)["agent"].id
    b = service.add_member(project.id, name="编辑乙", role_id="editor", domain="讲稿",
                           by="user", force_new=True)["agent"].id
    return service.store.get(project.id), a, b


def _write(tmp_path, name: str, text: str) -> dict:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return {"path": str(path), "kind": "text/markdown",
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def test_a_revision_keeps_the_superseded_version_with_its_author_and_attempt(service, tmp_path):
    project, a, b = _two_members(service)
    task = service.dispatch(project.id, frm=project.coordinator_agent_id, to=a,
                            title="写第一章", criteria=["有来源"])["task"]
    first = _write(tmp_path, "v1.md", "# 第一章\n甲的第一版\n")
    service.report(project.id, task.id, agent_id=a, summary="初版", detail="甲的正文",
                   artifacts=[first])
    service.handoff_task(project.id, task.id, to=b, decided_by="user", reason="甲去休假")

    second = _write(tmp_path, "v2.md", "# 第一章\n乙的修订版\n")
    service.report(project.id, task.id, agent_id=b, summary="修订版", detail="乙的正文",
                   artifacts=[second])

    fresh = service.store.get(project.id)
    now = fresh.task(task.id)
    assert now.report["summary"] == "修订版" and now.report["detail"] == "乙的正文"
    assert now.report["author"] == b, "当前这一版要写清是谁写的（不是靠接单人反推）"

    superseded = list(now.report.get("supersedes") or [])
    assert [row["author"] for row in superseded] == [a], "被取代的那一版要归到它真正的作者"
    assert superseded[0]["summary"] == "初版"
    assert superseded[0]["detail"] == "甲的正文", "旧版正文不许被新报告覆盖掉"
    first_artifact_ids = {art.id for art in fresh.artifacts if art.path == first["path"]}
    assert set(superseded[0]["artifacts"]) == first_artifact_ids, "旧版要带着它那一版的产物"


def test_the_old_version_survives_a_cold_rebuild(service, tmp_path):
    project, a, b = _two_members(service)
    task = service.dispatch(project.id, frm=project.coordinator_agent_id, to=a,
                            title="写第一章", criteria=["有来源"])["task"]
    service.report(project.id, task.id, agent_id=a, summary="初版", detail="甲的正文")
    service.handoff_task(project.id, task.id, to=b, decided_by="user")
    service.report(project.id, task.id, agent_id=b, summary="修订版", detail="乙的正文")

    # 冷重建：换一个 store 实例从磁盘读同一批文件（不是内存里的同一个对象）
    rebuilt = ProjectService(ProjectStore(tmp_path / "projects"), InMemoryResidentRoster(),
                             owner="owner").store.get(project.id)
    record = rebuilt.task(task.id).report
    assert record["author"] == b and record["summary"] == "修订版"
    assert [row["author"] for row in record["supersedes"]] == [a]
    assert record["supersedes"][0]["detail"] == "甲的正文"
    assert rebuilt.task(task.id).assignee == b


def test_a_late_report_from_the_previous_author_cannot_replace_the_current_version(service, tmp_path):
    """旧尝试的迟到汇报**不许顶掉**当前这一版（``report()`` 只认当前接单人）。"""

    project, a, b = _two_members(service)
    task = service.dispatch(project.id, frm=project.coordinator_agent_id, to=a,
                            title="写第一章", criteria=["有来源"])["task"]
    service.report(project.id, task.id, agent_id=a, summary="初版", detail="甲的正文")
    service.handoff_task(project.id, task.id, to=b, decided_by="user")
    service.report(project.id, task.id, agent_id=b, summary="修订版", detail="乙的正文")

    with pytest.raises(ProjectError, match="只有接单的人能汇报"):
        service.report(project.id, task.id, agent_id=a, summary="甲的迟到版本")

    now = service.store.get(project.id).task(task.id)
    assert now.report["summary"] == "修订版" and now.report["author"] == b
    assert [row["author"] for row in now.report["supersedes"]] == [a]
