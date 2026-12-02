"""End-to-end verification of the Project Object Model (headless, no UI).

Scenario: a multi-course curriculum design workflow where a project coordinator
inspects shared materials, defines specialized roles, delegates one course per
member agent in a shared workspace, collects reports, and reviews deliverables.

Runs against the real project object model and prints structured outputs
(message event stream, review records, deliverable manifest, archive round-trip).

Usage: `python3 e2e-workspace/verify_project_object_model.py` (exit 0 = all PASS).
Opens no ports, reads no credentials, and keeps all state inside temporary
directories via `COWORKER_STATE_DIR`.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))

_STATE = tempfile.mkdtemp(prefix="kdna-project-probe-")
os.environ["COWORKER_STATE_DIR"] = _STATE

from coworker.projects import (  # noqa: E402
    MAX_PROJECT_AGENTS_PER_PROJECT,
    CreatedBy,
    InMemoryResidentRoster,
    ProjectError,
    ProjectService,
    ProjectStore,
    ResidentRecord,
    TaskStatus,
)

_REPORT: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


def expect_refusal(name: str, fn, *args, **kwargs) -> None:
    """负向对照：**这件事必须被拒**。拒不了才是缺陷。"""

    try:
        fn(*args, **kwargs)
    except ProjectError as exc:
        check(name, True, f"已拒绝：{exc}")
        return
    check(name, False, "本该被拒，却成功了")


def _refuses(fn) -> bool:
    try:
        fn()
    except ProjectError:
        return True
    return False


def _banner(text: str) -> None:
    print(f"\n──── {text} ────")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def main() -> int:  # noqa: C901 - 这是证据脚本，顺序直白比抽象重要
    workspace = Path(_STATE) / "课程项目"
    store = ProjectStore(Path(_STATE) / "projects")

    # 名册里有一位"平面设计"——用来验证"优先雇佣已有常驻员工"（R23 §12.3）。
    residents = InMemoryResidentRoster(
        [
            ResidentRecord(
                id="r-design-lead",
                name="设计负责人",
                role="design",
                domain="平面设计",
                skills=["封面版式", "配色", "信息图"],
                tags=["design"],
            )
        ]
    )
    service = ProjectService(store, residents, owner="owner")

    # ── 0. 先判断"该不该项目化"（R25①：轻任务不项目化） ─────────────────
    _banner("0. 该不该项目化")
    worth, reasons = ProjectService.should_start_project(
        roles_needed=1, steps=1, deliverables=0, single_sentence=True
    )
    check("一句话的活不建项目", worth is False, str(reasons))
    worth, reasons = ProjectService.should_start_project(
        roles_needed=4, steps=6, deliverables=6, needs_acceptance=True
    )
    check("课程项目该建项目", worth is True, str(reasons))

    # ── 1. 材料进工作区 ──────────────────────────────────────────────────
    _banner("1. 材料")
    materials = _write(workspace / "材料" / "课程大纲.md", "第 1–6 讲：从判断到交付\n")
    check("材料已落工作区", materials.is_file(), str(materials))

    # ── 2. 起项目（第一个成员默认是负责人） ─────────────────────────────
    _banner("2. 起项目")
    project = service.start_project(
        "课程开发",
        goal="设计一套课程体系，并交付 6 门课的 PPT",
        workspace=str(workspace),
        criteria=["每门课都有讲稿与 PPT", "封面与版式统一"],
    )
    coordinator = project.agent(project.coordinator_agent_id)
    check("项目已建", project.id.startswith("p"), project.id)
    check(
        "负责人自动就位（它就是一个项目员工）",
        coordinator is not None and coordinator.kind == "coordinator",
        f"{coordinator.id} / {coordinator.tenure}",
    )

    # ── 3. 负责人产出岗位清单 ────────────────────────────────────────────
    _banner("3. 岗位清单")
    project = service.plan_roles(
        project.id,
        [
            {"id": "script", "title": "讲稿", "criteria": ["每讲有逐页要点"]},
            {"id": "ppt", "title": "PPT 制作", "criteria": ["每页只讲一个点"]},
            {"id": "design", "title": "平面设计", "criteria": ["封面/版式统一"]},
            {"id": "review", "title": "审校", "criteria": ["术语一致、无事实错"]},
        ],
    )
    check(
        "岗位 5 项（含 coordinator）",
        len(project.roles) == 5,
        str([r.id for r in project.roles]),
    )

    # ── 4. 自动建项目员工（R23：优先用已有常驻员工） ─────────────────────
    _banner("4. 加成员")
    script_member = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="课程讲稿",
        by=CreatedBy.AGENT.value, actor=coordinator.id,
    )
    ppt_member = service.add_member(
        project.id, name="PPT 制作员", role_id="ppt", domain="课件制作",
        by=CreatedBy.AGENT.value, actor=coordinator.id,
    )
    design_member = service.add_member(
        project.id, name="设计", role_id="design", domain="平面设计",
        tags=["design"], by=CreatedBy.AGENT.value, actor=coordinator.id,
    )
    reviewer = service.add_member(
        project.id, name="审校员", role_id="review", domain="课程审校",
        by=CreatedBy.AGENT.value, actor=coordinator.id,
    )
    live_members = [a for a in store.get(project.id).agents if not a.archived]
    check(
        "负责人可自行加人（R25② 默认允许）",
        all(m["agent"].tenure == "project"
            for m in (script_member, ppt_member, design_member, reviewer)),
        f"成员 {len(live_members)} 人",
    )
    check(
        "平面设计命中已有常驻员工（优先雇佣）",
        design_member["matched_resident"] is True
        and design_member["resident"] is not None
        and design_member["agent"].resident_ref == "r-design-lead",
        f"resident_ref={design_member['agent'].resident_ref}",
    )
    check(
        "讲稿岗没有同类常驻员工 → 新建项目员工",
        script_member["matched_resident"] is False
        and script_member["agent"].resident_ref == "",
        script_member["agent"].id,
    )
    overridden = service.add_member(
        project.id, name="设计（临时）", role_id="design", domain="平面设计",
        by=CreatedBy.USER.value, force_new=True,
    )
    check(
        "用户可覆盖（这次别用常驻，另开一个）",
        overridden["matched_resident"] is False,
        overridden["agent"].id,
    )

    # ── 5. 派单 → 汇报 → 复查 ────────────────────────────────────────────
    _banner("5. 派单 / 汇报 / 复查")
    design_agent = design_member["agent"].id
    dispatched = service.dispatch(
        project.id,
        frm=coordinator.id,
        to=design_agent,
        title="第 1 讲封面与版式",
        instructions="按课程大纲做第 1 讲封面与版式",
        criteria=["尺寸 16:9", "封面含课程名与讲师名"],
    )
    task = dispatched["task"]
    check("派单带判据", task.criteria == ["尺寸 16:9", "封面含课程名与讲师名"])

    cover = _write(workspace / "产物" / "第1讲-封面.svg", "<svg>第 1 讲</svg>")
    report = service.report(
        project.id,
        task.id,
        agent_id=design_agent,
        summary="第 1 讲封面与版式完成",
        detail="版式沿用设计负责人的配色",
        artifacts=[{"path": str(cover), "kind": "image/svg"}],
    )
    digest = hashlib.sha256(cover.read_bytes()).hexdigest()
    check(
        "汇报登记产物且带校验和",
        report["artifacts"][0].sha256 == digest
        and report["artifacts"][0].produced_by == design_agent,
        report["artifacts"][0].sha256[:16],
    )

    # 负向对照 1：干活的人自己复查自己 —— 必须被拒（R18③）
    expect_refusal(
        "修的人不能当唯一检查者（自审被拒）",
        service.review,
        project.id, task.id, reviewer=design_agent, verdict="accept",
    )
    # 负向对照 2：没有判据的任务不许标完成
    no_criteria_task = service.dispatch(
        project.id, frm=coordinator.id, to=ppt_member["agent"].id, title="随便做点 PPT"
    )["task"]
    _write(workspace / "产物" / "草稿.pptx", "draft")
    service.report(
        project.id, no_criteria_task.id, agent_id=ppt_member["agent"].id, summary="做完了"
    )
    expect_refusal(
        "没有判据的任务不许标完成",
        service.review,
        project.id, no_criteria_task.id, reviewer=reviewer["agent"].id, verdict="accept",
    )

    accepted = service.review(
        project.id,
        task.id,
        reviewer=reviewer["agent"].id,
        verdict="accept",
        reason="尺寸与封面元素齐备",
    )
    check(
        "换一个人复查 → 验收通过",
        accepted["accepted"] is True
        and store.get(project.id).task(task.id).status == TaskStatus.ACCEPTED.value,
        store.get(project.id).task(task.id).status,
    )

    # ── 6. 可见性（R25③ 选项①） ─────────────────────────────────────────
    _banner("6. 可见性")
    project = store.get(project.id)
    report_event = next(m for m in project.messages if m.kind == "report")
    check("过程细节：当事人看得到",
          service.visible_to(project.id, report_event.id, design_agent) is True)
    check("过程细节：负责人看得到（要调度）",
          service.visible_to(project.id, report_event.id, coordinator.id) is True)
    check("过程细节：无关成员默认看不到",
          service.visible_to(project.id, report_event.id, script_member["agent"].id) is False)
    check("用户永远看得到全部过程",
          service.visible_to(project.id, report_event.id, "owner") is True)
    review_event = next(m for m in project.messages if m.kind == "review")
    check("结论：项目内成员都看得到",
          service.visible_to(project.id, review_event.id, script_member["agent"].id) is True)

    # ── 7. 记忆三层 + 单向闸门 ───────────────────────────────────────────
    _banner("7. 记忆")
    expect_refusal(
        "项目员工没有个人记忆（要先转常驻）",
        service.remember,
        project.id, layer="personal", content="我喜欢蓝色",
        agent_id=script_member["agent"].id,
    )
    expect_refusal(
        "组织记忆不由项目改写（只读共享）",
        service.remember,
        project.id, layer="organization", content="品牌色是蓝",
    )
    entry = service.remember(project.id, layer="project", content="本课程配色用深蓝")
    check("项目记忆可写", entry.layer == "project")
    expect_refusal(
        "干着活不能改共享记忆（任务未结束）",
        service.propose_promotion,
        project.id, agent_id=design_agent, task_id=no_criteria_task.id, content="版式三原则",
    )
    promotion = service.propose_promotion(
        project.id, agent_id=design_agent, task_id=task.id, content="封面留白 ≥30%"
    )
    decided = service.decide_promotion_proposal(
        project.id, promotion.id, decision="accept", decided_by="user"
    )
    check(
        "任务结束后可晋升，且落到常驻员工的个人记忆",
        decided["memory"] is not None and decided["memory"].agent_id == "r-design-lead",
        decided["memory"].id if decided["memory"] else "—",
    )

    # ── 8. 转正提议：只记录、不弹窗（B1 判据） ───────────────────────────
    _banner("8. 转正提议")
    # 第二期/第三期各起一个**同类、但没有常驻员工可用**的"课程审校"岗——这才是
    # "同类员工被反复创建"的真实形态（设计岗命中的是常驻员工的分身，不触发转正）。
    other = service.start_project("第二期课程", goal="再一套课程", owner="owner")
    service.plan_roles(
        other.id,
        [{"id": "design", "title": "平面设计"}, {"id": "review", "title": "审校"}],
    )
    service.add_member(
        other.id, name="设计", role_id="design", domain="平面设计",
        by=CreatedBy.AGENT.value, actor=other.coordinator_agent_id,
    )
    service.add_member(
        other.id, name="审校员", role_id="review", domain="课程审校",
        by=CreatedBy.AGENT.value, actor=other.coordinator_agent_id,
    )
    third = service.start_project("第三期课程", goal="第三套课程", owner="owner")
    service.plan_roles(
        third.id,
        [{"id": "design", "title": "平面设计"}, {"id": "review", "title": "审校"}],
    )
    service.add_member(
        third.id, name="设计", role_id="design", domain="平面设计",
        by=CreatedBy.AGENT.value, actor=third.coordinator_agent_id,
    )
    service.add_member(
        third.id, name="审校员", role_id="review", domain="课程审校",
        by=CreatedBy.AGENT.value, actor=third.coordinator_agent_id,
    )
    recorded = service.record_promotion_proposals(other.id)
    check(
        "同类跨 3 个项目 → 记下转正提议（课程审校）",
        len(recorded) == 1
        and recorded[0].status == "recorded"
        and recorded[0].role_id == "review",
        f"{recorded[0].domain}/{recorded[0].role_id} ×{recorded[0].occurrences}"
        if recorded else "没有记录",
    )
    check(
        "负责人不产生转正提议（结构性岗位，不是反复雇人）",
        all(p.role_id != "coordinator" for p in store.get(other.id).proposals),
        "提议里没有 coordinator",
    )
    check(
        "只记录不弹窗（没有通知副作用）",
        all(p.status == "recorded" for p in store.get(other.id).proposals),
        "status 全是 recorded",
    )
    again = service.record_promotion_proposals(other.id)
    check("冷却期内不重复记录（同类 30 天只一次）", again == [], f"第二次记录 {len(again)} 条")
    expect_refusal(
        "Agent 不能批准转正（只有用户能拍板）",
        service.decide_promotion,
        other.id, recorded[0].id, decision="accept", decided_by="agent",
    )
    decided_promotion = service.decide_promotion(
        other.id, recorded[0].id, decision="accept", decided_by="user"
    )
    check(
        "用户批准 → 产生常驻身份",
        decided_promotion["resident"] is not None
        and decided_promotion["resident"].tenure == "resident",
        decided_promotion["resident"].id if decided_promotion["resident"] else "—",
    )

    # ── 9. 归档不删 ──────────────────────────────────────────────────────
    _banner("9. 归档（前后对比）")
    before = store.get(project.id)
    service.move_out(project.id, overridden["agent"].id)
    after = store.get(project.id)
    check(
        "移出项目 = 归档，记录仍在",
        overridden["agent"].id in [a.id for a in after.agents]
        and after.agent(overridden["agent"].id).archived is True,
        f"成员条数 {len(before.agents)} → {len(after.agents)}",
    )
    assignment = next(a for a in after.assignments if a.agent_id == overridden["agent"].id)
    check("任职已结束", assignment.status == "ended" and assignment.ended_at is not None)
    service.archive_project(project.id)
    archived = store.get(project.id)
    check(
        "项目归档后仍可读（默认列表隐藏，--all 可见）",
        archived.status == "archived"
        and project.id not in [p.id for p in store.list()]
        and project.id in [p.id for p in store.list(include_archived=True)],
    )
    check(
        "归档项目不再接受新动作",
        _refuses(lambda: service.add_member(
            project.id, name="x", role_id="design", domain="平面设计")),
    )

    # ── 10. 花名册聚合（防界面被淹） ─────────────────────────────────────
    _banner("10. 我的团队（聚合成一行）")
    rows = service.roster(key="domain")
    design_row = next((r for r in rows if r["label"] == "平面设计"), None)
    check(
        "同类项目员工聚合成一行",
        design_row is not None and design_row["count"] >= 3
        and len(design_row["projects"]) >= 3,
        f"平面设计 ×{design_row['count']}（{len(design_row['projects'])} 个项目）"
        if design_row else "没有聚合行",
    )

    # ── 11. 具名常量 ─────────────────────────────────────────────────────
    _banner("11. 上限常量（先量再定）")
    check(
        f"成员上限是具名常量（{MAX_PROJECT_AGENTS_PER_PROJECT}）",
        MAX_PROJECT_AGENTS_PER_PROJECT > 0,
    )

    # ── 原始输出（回执要引用的三样） ─────────────────────────────────────
    final = store.get(project.id)
    _banner("原始输出 · 消息事件流")
    for event in final.messages:
        print(json.dumps(
            {"seq": event.seq, "kind": event.kind, "frm": event.frm, "to": event.to,
             "visibility": event.visibility, "body": event.body, "refs": event.refs},
            ensure_ascii=False))
    _banner("原始输出 · 复查记录")
    for item in final.tasks:
        if item.review:
            print(json.dumps(
                {"task": item.id, "status": item.status, **item.review}, ensure_ascii=False))
    _banner("原始输出 · 产物清单")
    for artifact in final.artifacts:
        print(json.dumps(
            {"id": artifact.id, "path": os.path.relpath(artifact.path, _STATE),
             "kind": artifact.kind, "sha256": artifact.sha256[:16],
             "produced_by": artifact.produced_by, "task": artifact.task_id},
            ensure_ascii=False))
    _banner("原始输出 · 归档前后")
    print(json.dumps(
        {"before": {"status": before.status, "members": len(before.agents)},
         "after": {"status": archived.status, "members": len(after.agents),
                   "archived_members": sum(1 for a in after.agents if a.archived)}},
        ensure_ascii=False))

    failures = [row for row in _REPORT if not row["ok"]]
    print(f"\n{'─' * 60}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过"
          f"（状态目录 {_STATE}）")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
