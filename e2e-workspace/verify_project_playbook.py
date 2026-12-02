"""B5 / P4 端到端证据 —— **模板库 / 岗位库 / 判据库 + 作战图 + "需要你"四态**。

判据（施工单原文）：

1. 三个库（数据 + 加载器）落进对象模型，可被项目引用（模板 → 岗位 → 判据）；
2. **一句需求** → 计划 → **一次确认** → 落成项目 / 任职 / 任务；确认之后到验收之间不再要人；
3. **作战图**一次读取回答：谁在跑 / 卡在哪 / 产物在哪 / 谁签的字 / 下一步等谁（与对象模型同源）；
4. **"需要你"四态**：``running`` 安静（**不产生任何投递**），另外三态各说清等你做什么。

本脚本给四样**原始读数**，并跑 **5 条负向对照**（打坏 → 必红 → **按字节还原** + sha256 前后值）。

跑：``python e2e-workspace/verify_project_playbook.py``；退出码 0 = 每一行都是 PASS。
它**不开端口、不读凭据、不碰 ``~/.kdnawork``**：状态全在 ``COWORKER_STATE_DIR`` 的临时目录
（本脚本自己也把它设成一个临时目录）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))

_STATE = tempfile.mkdtemp(prefix="kdna-b5-playbook-")
os.environ["COWORKER_STATE_DIR"] = _STATE

from coworker.projects import (  # noqa: E402
    CRITERIA,
    CreatedBy,
    Criterion,
    PlaybookService,
    ProjectError,
    ProjectService,
    ProjectStore,
    TaskStatus,
    TEMPLATES,
    evaluate,
    library,
    validate_criterion,
)
from coworker.projects import criteria as criteria_lib  # noqa: E402
from coworker.projects.plans import PlanStore  # noqa: E402

_CRITERIA_PATH = _REPO / "kdna-work" / "coworker" / "projects" / "criteria.py"
_PLAYBOOK_PATH = _REPO / "kdna-work" / "coworker" / "projects" / "playbook.py"
_B1_PROBE = _REPO / "e2e-workspace" / "verify_project_object_model.py"
_B16_PROBE = _REPO / "e2e-workspace" / "verify_resident_matching.py"
_B4_PROBE = _REPO / "e2e-workspace" / "verify_project_messages_review.py"

#: 负向对照①的锚点：模板引用的岗位必须在岗位库里。
_ROLE_GATE = """        if stage["role"] not in ROLE_LIBRARY:
            raise ProjectError(
                f"模板 {template_id!r} 的岗位 {stage['role']!r} 不在岗位库里——"
                "缺岗位的模板必须被拒（B5 负向对照①）"
            )"""
_ROLE_BYPASS = """        if False:  # B5 负向对照①：缺岗位的模板不再被拒
            raise ProjectError("缺岗位的模板必须被拒")"""

#: 负向对照②的锚点：判据必须有确定判定形态（criteria.py）。
_FORM_GATE = '''    if not (criterion.form or "").strip():
        raise ProjectError(
            f"判据 {criterion.id!r} 只有自然语言、没有机检形态——"
            "判据必须能算出 pass/fail 的读数（B5：判据库不许只写愿望）"
        )
    if criterion.form not in FORMS:
        raise ProjectError(
            f"判据 {criterion.id!r} 的形态 {criterion.form!r} 不在 FORMS 里: {list(FORMS)}"
        )'''
_FORM_BYPASS = "    return  # B5 负向对照②：判据形态闸门被拆掉"

#: 负向对照③的锚点：验收必须有复查签字。
_SIGNATURE_GATE = """            if task.status == TaskStatus.ACCEPTED.value and not record.get("reviewer"):
                unsigned.append(task.id)"""
_SIGNATURE_BYPASS = """            if False:  # B5 负向对照③：拆掉"签过字才算验收"的检查
                unsigned.append(task.id)"""

#: 负向对照④的锚点：running 必须安静（不产生任何投递）。
_QUIET_GATE = (
    "        deliveries: list[dict[str, Any]] = [] if state == RUNNING "
    "else [dict(row) for row in items]"
)
_QUIET_BYPASS = """        deliveries: list[dict[str, Any]] = (
            [{"kind": "status-update", "id": project.id, "text": "项目有更新"}] + list(items)
        )"""

#: 负向对照⑤的锚点：计划未经确认不许落成项目。
_CONFIRM_GATE = """        if plan.status != "confirmed":
            raise ProjectError(
                f"计划还没经用户确认（当前 {plan.status}）——"
                "一次确认之后才自运转，不许跳过确认直接执行"
            )"""
_CONFIRM_BYPASS = """        if False:  # B5 负向对照⑤：拆掉"未经确认不许执行"的闸门
            raise ProjectError("未经确认不许执行")"""

_REPORT: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


def _banner(text: str) -> None:
    print(f"\n──── {text} ────")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def cli(*args: str) -> tuple[int, str, str]:
    """跑一条真 CLI（``python -m coworker.projects``），状态仍在 ``COWORKER_STATE_DIR``。"""

    proc = subprocess.run(
        [sys.executable, "-m", "coworker.projects", *args],
        capture_output=True, text=True, cwd=str(_REPO / "kdna-work"),
        env={**os.environ, "COWORKER_STATE_DIR": _STATE}, check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _service(root: str | Path = "") -> PlaybookService:
    """每次都在**自己的目录**里建服务——探针要能重复跑而不共享上一次的计划。"""

    base = Path(root or tempfile.mkdtemp(prefix="kdna-b5-probe-"))
    return PlaybookService(
        ProjectService(ProjectStore(base / "projects"), None, owner="owner"),
        PlanStore(base / "plans"),
    )


def run_probe() -> dict:
    """把 B5 的五条判据在**一个自足的临时项目**里量一遍（负向对照在全新解释器里重跑它）。"""

    from coworker.projects import resolve_template

    probe_root = Path(tempfile.mkdtemp(prefix="kdna-b5-probe-"))
    playbook = _service(probe_root)
    workspace = probe_root / "probe-ws"
    workspace.mkdir(parents=True, exist_ok=True)

    # ① 缺岗位的模板必须当场被拒（临时往库里塞一个坏模板，量完就撤）。
    TEMPLATES["__probe-missing-role__"] = {
        "id": "__probe-missing-role__",
        "title": "缺岗位的模板",
        "goal_shape": "x",
        "keywords": [],
        "stages": [{"id": "s1", "title": "s1", "role": "no-such-role",
                    "deliverable": "x", "criteria": ["c-no-placeholder"]}],
        "checkpoints": [],
        "acceptance": [],
    }
    try:
        resolve_template("__probe-missing-role__")
        missing_role_refused = False
    except ProjectError:
        missing_role_refused = True
    finally:
        TEMPLATES.pop("__probe-missing-role__", None)

    # ② 只有自然语言、没有机检形态的"判据"必须被拒。
    try:
        validate_criterion(Criterion(id="c-wish", title="做得好看一点", form="", params={}))
        formless_refused = False
    except ProjectError:
        formless_refused = True

    # ⑤ 没经确认的计划不许落成项目。
    plan = playbook.draft("做一套 6 讲的课程，配讲稿与课件", workspace=str(workspace))
    unconfirmed_refused = True
    try:
        landed = playbook.apply(plan.id)
    except ProjectError:
        pass  # 正常世界：未经确认 → 当场拒
    else:
        unconfirmed_refused = False  # 打坏的世界：没确认也落了项目（读数就是"没拒住"）
    if unconfirmed_refused:
        # 正式走一遍：一次确认 → 落成项目。
        playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
        landed = playbook.apply(plan.id)
    project_id = landed["project"].id

    # ④ running 必须安静：正常跑的项目不产生任何"需要你"投递。
    running_view = playbook.needs_you(project_id)
    running_deliveries = len(running_view["deliveries"])

    # ③ "标了已验收但没有复查签字"必须被作战图抓住。
    project = playbook.projects.store.get(project_id)
    project.task(project.tasks[0].id).status = TaskStatus.ACCEPTED.value
    playbook.projects.store.save(project)
    audit = playbook.battle_map(project_id)["acceptance_audit"]
    unsigned_caught = (not audit["ok"]) and len(audit["unsigned"]) >= 1

    return {
        "missing_role_refused": missing_role_refused,
        "formless_refused": formless_refused,
        "unconfirmed_refused": unconfirmed_refused,
        "running_state": running_view["state"],
        "running_deliveries": running_deliveries,
        "unsigned_caught": unsigned_caught,
        # 读数里只放**稳定**的量：任务 id 带时间戳，放进来会让"还原后与基线逐字一致"这条
        # 判据每次都假红（那是判据在量时间，不是在量行为）。
        "unsigned_count": len(audit["unsigned"]),
    }


def _run_frozen_probe() -> dict:
    state = tempfile.mkdtemp(prefix="kdna-b5-frozen-")
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--probe-json"],
        capture_output=True, text=True,
        env={**os.environ, "COWORKER_STATE_DIR": state},
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"冻结子进程跑探针失败（exit {proc.returncode}）：\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def negative_control(path: Path, label: str, anchor: str, broken: str, assertion, baseline: dict) -> None:
    """把一个判据按字节打坏 → 断言必须**变红** → 按字节还原 → sha256 前后一致。"""

    original = path.read_bytes()
    before = hashlib.sha256(original).hexdigest()
    text = original.decode("utf-8")
    if anchor not in text:
        raise SystemExit(f"负向对照「{label}」在 {path.name} 里找不到判据原文——形状变了")
    try:
        path.write_bytes(text.replace(anchor, broken, 1).encode("utf-8"))
        drifted = _run_frozen_probe()
        ok, detail = assertion(drifted)
        check(f"负向对照：{label} → 判据变红", ok, detail)
    finally:
        path.write_bytes(original)
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    check(f"负向对照「{label}」按字节还原", before == after,
          f"{path.name} sha256 {before[:16]} → {after[:16]}")
    check(f"还原后 {label} 回到绿（读数与基线逐字一致）",
          _run_frozen_probe() == baseline, "还原后的探针读数 == 打坏前的基线读数")


def run_negative_controls(baseline: dict) -> None:
    check("基线：合格模板直接通过、缺岗位模板被拒",
          baseline["missing_role_refused"] is True, str(baseline["missing_role_refused"]))
    check("基线：没有机检形态的判据被拒",
          baseline["formless_refused"] is True, str(baseline["formless_refused"]))
    check("基线：未确认的计划被拒（不许跳过确认执行）",
          baseline["unconfirmed_refused"] is True, str(baseline["unconfirmed_refused"]))
    check("基线：running 态不产生任何投递",
          baseline["running_state"] == "running" and baseline["running_deliveries"] == 0,
          f"state={baseline['running_state']} deliveries={baseline['running_deliveries']}")
    check("基线：无复查签字却标验收会被作战图抓住",
          baseline["unsigned_caught"] is True and baseline["unsigned_count"] == 1,
          f"unsigned_count={baseline['unsigned_count']}")

    negative_control(
        _PLAYBOOK_PATH, "①模板缺岗位",
        _ROLE_GATE, _ROLE_BYPASS,
        lambda probe: (
            probe["missing_role_refused"] is False,
            "缺岗位的模板不再被拒（missing_role_refused=False）",
        ),
        baseline,
    )
    negative_control(
        _CRITERIA_PATH, "②判据只有自然语言、无机检形态",
        _FORM_GATE, _FORM_BYPASS,
        lambda probe: (
            probe["formless_refused"] is False,
            "「做得好看一点」这种愿望被当成了判据（formless_refused=False）",
        ),
        baseline,
    )
    negative_control(
        _PLAYBOOK_PATH, "③跳到已验收但没有复查签字",
        _SIGNATURE_GATE, _SIGNATURE_BYPASS,
        lambda probe: (
            probe["unsigned_caught"] is False,
            "没签字的「已验收」不再被作战图抓住（unsigned_caught=False）",
        ),
        baseline,
    )
    negative_control(
        _PLAYBOOK_PATH, "④running 态硬造出「需要你」投递",
        _QUIET_GATE, _QUIET_BYPASS,
        lambda probe: (
            probe["running_deliveries"] >= 1,
            f"正常跑的项目开始推送（deliveries={probe['running_deliveries']}）",
        ),
        baseline,
    )
    negative_control(
        _PLAYBOOK_PATH, "⑤计划未经确认就被执行",
        _CONFIRM_GATE, _CONFIRM_BYPASS,
        lambda probe: (
            probe["unconfirmed_refused"] is False,
            "没确认的计划直接落成了项目（unconfirmed_refused=False）",
        ),
        baseline,
    )


def _accept_all(playbook: PlaybookService, project_id: str, workspace: Path) -> int:
    """让项目走到"全部通过复查"（每一件活都真汇报 + 真由**另一个员工**复查签字）。"""

    project = playbook.projects.store.get(project_id)
    reviewer_for = {}
    members = [agent for agent in project.agents if not agent.archived]
    reviewer_member = next(a.id for a in members if a.role == "reviewer")
    accepted = 0
    for task in list(project.tasks):
        project = playbook.projects.store.get(project_id)
        task = project.task(task.id)
        if task.status == TaskStatus.ACCEPTED.value:
            accepted += 1
            continue
        artifact = _write(
            workspace / f"产物/{task.id}.md",
            f"# {task.title}\n\n- 一个点\n",
        )
        playbook.projects.report(
            project_id, task.id, agent_id=task.assignee, summary=f"{task.title} 完成",
            artifacts=[{"path": str(artifact), "kind": "text/markdown"}],
            evidence={"duration_minutes": 9},
        )
        reviewer = reviewer_member if task.assignee != reviewer_member \
            else project.coordinator_agent_id
        reviewer_for[task.id] = reviewer
        playbook.projects.review(project_id, task.id, reviewer=reviewer, verdict="accept",
                                 reason="按判据复算通过")
        accepted += 1
    return accepted


def main() -> int:  # noqa: C901 - 证据脚本，顺序直白比抽象重要
    playbook = _service(_STATE)
    workspace = Path(_STATE) / "课程项目"
    workspace.mkdir(parents=True, exist_ok=True)

    _banner("1. 三个库（模板 / 岗位 / 判据）")
    lib = library()
    print(json.dumps(
        {"templates": [t["id"] for t in lib["templates"]],
         "roles": [r["id"] for r in lib["roles"]],
         "criteria": [c["id"] for c in lib["criteria"]],
         "judgment_asset_slot": lib["judgment_asset_slot"],
         "needs_you_states": lib["needs_you_states"]}, ensure_ascii=False, indent=2))
    course = next(t for t in lib["templates"] if t["id"] == "course-development")
    course_flow = [stage["title"] for stage in course["stages"]]
    print(f"课程模板的阶段流：{' → '.join(course_flow)}")
    check("模板库 ≥2 条且课程模板在", len(lib["templates"]) >= 2
          and "course-development" in {t["id"] for t in lib["templates"]},
          str([t["id"] for t in lib["templates"]]))
    check("课程模板的阶段 = 体系设计→逐讲设计→讲稿→PPT→素材/图→审校",
          course_flow == ["体系设计", "逐讲设计", "讲稿", "PPT", "素材与图", "审校"],
          " → ".join(course_flow))
    check("岗位库 ≥5 条，五条课程岗位都在",
          len(lib["roles"]) >= 5
          and {"course-designer", "script-writer", "deck-maker", "asset-visual", "reviewer"}
          <= {r["id"] for r in lib["roles"]},
          str([r["id"] for r in lib["roles"]]))
    check("判据库每条都有确定判定形态",
          all(c["form"] in criteria_lib.FORMS for c in lib["criteria"]),
          str({c["form"] for c in lib["criteria"]}))
    check("判断资产只留槽位、不装 KDNA 内容（R9）",
          lib["judgment_asset_slot"]["filled"] is None
          and all(r["judgment_asset_slot"]["filled"] is None for r in lib["roles"]),
          str(lib["judgment_asset_slot"]))

    _banner("2. 一句需求 → 计划（还没落成项目）")
    requirement = "我要做一套 6 讲的课程，配讲稿和课件，封面要统一"
    plan = playbook.draft(requirement, workspace=str(workspace))
    print(json.dumps(
        {"plan": plan.id, "status": plan.status, "template_ref": plan.template_id,
         "requirement": plan.requirement, "match": plan.match_reasons,
         "stages": [s["title"] for s in plan.stages],
         "tasks": [{"title": t["title"], "role": t["role_id"],
                    "criteria": t["criteria"], "criteria_refs": t["criteria_refs"]}
                   for t in plan.tasks]}, ensure_ascii=False, indent=2))
    check("一句需求匹配到课程模板", plan.template_id == "course-development", plan.template_id)
    check("计划里每件任务都有判据（人话 + 库引用）",
          all(t["criteria"] and t["criteria_refs"] for t in plan.tasks)
          and len(plan.tasks) == 6,
          f"{len(plan.tasks)} 件任务")
    check("计划还没落成项目（等一次确认）",
          plan.status == "draft" and not playbook.projects.store.list(),
          f"status={plan.status} projects={len(playbook.projects.store.list())}")

    _banner("3. 判据库可机检：同一份产物 → 可复算的 pass/fail 读数")
    two_points = "<h1>第 1 页</h1>\n- 点一\n- 点二\n"
    one_point = "<h1>第 1 页</h1>\n- 点一\n"
    evidence_two = {"artifacts": [{"id": "a1", "path": "x.md", "kind": "text/markdown",
                                   "sha256": "deadbeef", "exists": True, "bytes": 40}],
                    "texts": {"a1": two_points}, "declared": {"duration_minutes": 15}}
    evidence_one = {"artifacts": evidence_two["artifacts"],
                    "texts": {"a1": one_point}, "declared": {"duration_minutes": 9}}
    print(json.dumps({"两页两个点": evaluate(["c-page-single-point"], evidence_two)},
                     ensure_ascii=False))
    print(json.dumps({"两页一个点": evaluate(["c-page-single-point"], evidence_one)},
                     ensure_ascii=False))
    print(json.dumps({"时长 15 分钟": evaluate(["c-lesson-duration"], evidence_two)},
                     ensure_ascii=False))
    print(json.dumps({"时长 9 分钟": evaluate(["c-lesson-duration"], evidence_one)},
                     ensure_ascii=False))
    placeholder = {"artifacts": evidence_two["artifacts"], "texts": {"a1": "- 点一\nTODO 补图"},
                   "declared": {}}
    verdict_bad = evaluate(["c-page-single-point"], evidence_two)
    verdict_good = evaluate(["c-page-single-point"], evidence_one)
    duration_bad = evaluate(["c-lesson-duration"], evidence_two)
    duration_good = evaluate(["c-lesson-duration"], evidence_one)
    placeholder_bad = evaluate(["c-no-placeholder"], placeholder)
    check("「每页只有一个点」：2 个点不过、1 个点过（读数是数出来的）",
          verdict_bad["results"][0]["passed"] is False
          and verdict_bad["results"][0]["reading"]["max_points"] == 2
          and verdict_good["results"][0]["passed"] is True,
          f"{verdict_bad['results'][0]['reading']}")
    check("「每讲 8–12 分钟」：15 分钟不过、9 分钟过",
          duration_bad["results"][0]["passed"] is False
          and duration_good["results"][0]["passed"] is True,
          f"{duration_bad['results'][0]['reading']} / {duration_good['results'][0]['reading']}")
    check("占位符判据：含 TODO 不过",
          placeholder_bad["results"][0]["passed"] is False
          and placeholder_bad["results"][0]["reading"]["hits"] == 1,
          str(placeholder_bad["results"][0]["reading"]))

    _banner("4. 一次确认 → 落成项目 / 任职 / 任务")
    confirmed = playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    landed = playbook.apply(plan.id)
    project = landed["project"]
    print(json.dumps(
        {"plan": landed["plan"].id, "plan_status": landed["plan"].status,
         "project": project.id, "template_ref": project.template_ref,
         "roles": [r.id for r in project.roles],
         "members": [{"id": a.id, "name": a.name, "role": a.role} for a in project.agents],
         "tasks": [{"id": t.id, "title": t.title, "criteria": t.criteria,
                    "criteria_refs": t.criteria_refs} for t in project.tasks],
         "checkpoints": [c["name"] for c in project.checkpoints]},
        ensure_ascii=False, indent=2))
    check("确认后落成项目（模板 / 岗位 / 任职 / 任务都在）",
          confirmed.status == "confirmed" and project.template_ref == "course-development"
          and len(project.tasks) == 6 and len(project.roles) == 6,
          f"{project.id} roles={len(project.roles)} tasks={len(project.tasks)}")
    check("每件任务都带判据库引用（可机检）",
          all(t.criteria_refs and all(cid in CRITERIA for cid in t.criteria_refs)
              for t in project.tasks),
          str([t.criteria_refs for t in project.tasks]))
    check("落成记了\"计划已确认\"检查点",
          any(c["name"] == "plan-confirmed" for c in project.checkpoints),
          str([c["name"] for c in project.checkpoints]))

    _banner("5. 作战图（一次读取回答五件事，且与对象模型同源）")
    battle = playbook.battle_map(project.id)
    print(json.dumps(
        {"who_running": battle["running"], "stuck": battle["stuck"],
         "artifacts": battle["artifacts"], "signatures": battle["signatures"],
         "next_waits_on": battle["next_waits_on"],
         "acceptance_audit": battle["acceptance_audit"],
         "counts": battle["counts"], "sources": battle["sources"]},
        ensure_ascii=False, indent=2))
    raw_project = json.loads(
        (Path(_STATE) / "projects" / f"{project.id}.json").read_text(encoding="utf-8")
    )
    running_from_raw = [t for t in raw_project["tasks"] if t["status"] in {"queued", "running"}]
    signatures_from_raw = [t for t in raw_project["tasks"] if (t.get("review") or {}).get("reviewer")]
    check("作战图与对象模型同源（从项目文件复算得出同一批数）",
          battle["counts"]["running"] == len(running_from_raw)
          and battle["counts"]["signatures"] == len(signatures_from_raw)
          and battle["counts"]["artifacts"] == len(raw_project["artifacts"])
          and battle["counts"]["tasks"] == len(raw_project["tasks"]),
          f"running={battle['counts']['running']} signatures={battle['counts']['signatures']}")
    check("作战图五件事都答得出（谁在跑/卡在哪/产物在哪/谁签的字/下一步等谁）",
          battle["running"] and battle["next_waits_on"]["who"]
          and set(battle["sources"]) == {"assignment", "task", "artifact", "review"},
          f"next={battle['next_waits_on']}")

    _banner("6. 「需要你」四态（running 安静；另外三态各说清等你做什么）")
    states: dict[str, dict] = {}
    states["running"] = playbook.needs_you(project.id)
    print(json.dumps({"state": states["running"]["state"],
                      "deliveries": states["running"]["deliveries"],
                      "quiet": states["running"]["quiet"]}, ensure_ascii=False))

    first = playbook.projects.store.get(project.id).tasks[0]
    artifact = _write(workspace / "产物/退回件.md", "# 退回件\n\n- 一个点\n")
    playbook.projects.report(project.id, first.id, agent_id=first.assignee,
                             summary="先交一版", artifacts=[{"path": str(artifact),
                                                             "kind": "text/markdown"}])
    reviewer_member = next(a.id for a in playbook.projects.store.get(project.id).agents
                           if a.role == "reviewer" and not a.archived)
    playbook.projects.review(project.id, first.id, reviewer=reviewer_member,
                             verdict="reject", reason="还需要补一版")
    states["blocked_needs_help"] = playbook.needs_you(project.id)
    print(json.dumps({"state": states["blocked_needs_help"]["state"],
                      "items": states["blocked_needs_help"]["items"]}, ensure_ascii=False))

    accepted = _accept_all(playbook, project.id, workspace)
    states["ready_for_review"] = playbook.needs_you(project.id)
    print(json.dumps({"state": states["ready_for_review"]["state"],
                      "items": states["ready_for_review"]["items"],
                      "accepted_tasks": accepted}, ensure_ascii=False))

    requester = playbook.projects.store.get(project.id).tasks[0].assignee
    playbook.projects.request_action(
        project.id, frm=requester, action="network",
        target="https://example.com/report", rationale="把报告发到外部地址",
    )
    states["needs_decision"] = playbook.needs_you(project.id)
    print(json.dumps({"state": states["needs_decision"]["state"],
                      "items": states["needs_decision"]["items"]}, ensure_ascii=False))
    # 再落一个**正常跑**的项目：聚合里它必须出现，但**一条投递都不贡献**。
    running_plan = playbook.draft("再做一个调研报告，配图表", workspace=str(workspace / "第二个"))
    playbook.confirm(running_plan.id, approved_by=CreatedBy.USER.value)
    running_project = playbook.apply(running_plan.id)["project"]
    print(json.dumps({"second_project": running_project.id,
                      "its_state": playbook.needs_you(running_project.id)["state"],
                      "its_deliveries": playbook.needs_you(running_project.id)["deliveries"]},
                     ensure_ascii=False))
    overview = playbook.needs_you_overview()
    print(json.dumps({"overview_totals": overview["totals"],
                      "overview_deliveries": overview["deliveries"]}, ensure_ascii=False))
    check("四态都真实读到过",
          {states[key]["state"] for key in states}
          == {"running", "blocked_needs_help", "ready_for_review", "needs_decision"},
          str({key: states[key]["state"] for key in states}))
    check("running 态**零投递**（正常跑必须安静）",
          states["running"]["deliveries"] == [] and states["running"]["quiet"] is True,
          f"deliveries={states['running']['deliveries']}")
    check("另外三态各有一条投递，且聚合里 running 不计入",
          all(states[key]["deliveries"] for key in
              ("blocked_needs_help", "ready_for_review", "needs_decision"))
          and overview["totals"]["running"] >= 1
          and overview["deliveries"] == 1
          and overview["deliveries"] == sum(row["deliveries"] for row in overview["attention"]),
          f"totals={overview['totals']} deliveries={overview['deliveries']}")

    _banner("7. 后端 API + CLI 入口（同一套语义：库 / 计划 / 确认 / 落成 / 作战图 / 需要你）")
    os.environ["COWORKER_API_TOKEN"] = ""  # 本机测试：关掉鉴权，端点还是同一个
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager, create_app

    client = TestClient(create_app(SessionManager(workspace=Path(_STATE), data_dir=Path(_STATE))))
    api_lib = client.get("/v1/projects/library").json()
    drafted = client.post(
        "/v1/projects/plan",
        json={"requirement": "我要做一套 3 讲的课程，配课件", "workspace": str(workspace / "api")},
    ).json()
    api_plan = drafted["plan"]["id"]
    blocked_apply = client.post(f"/v1/projects/plans/{api_plan}/apply").json()
    confirmed = client.post(
        f"/v1/projects/plans/{api_plan}/confirm", json={"approved_by": "user"}
    ).json()
    applied = client.post(f"/v1/projects/plans/{api_plan}/apply").json()
    api_project = applied["project"]["id"]
    api_battle = client.get(f"/v1/projects/{api_project}/battle-map").json()
    api_needs = client.get("/v1/needs-you").json()
    print(json.dumps(
        {"library": {"templates": len(api_lib["templates"]), "roles": len(api_lib["roles"]),
                     "criteria": len(api_lib["criteria"])},
         "POST /v1/projects/plan": {"plan": api_plan, "template": drafted["plan"]["template_id"],
                                    "awaiting": drafted["awaiting"]},
         "POST .../apply（未确认）": {"ok": blocked_apply["ok"], "error": blocked_apply["error"]},
         "POST .../confirm": {"ok": confirmed["ok"], "status": confirmed["plan"]["status"]},
         "POST .../apply（已确认）": {"ok": applied["ok"], "project": api_project,
                                     "tasks": len(applied["tasks"])},
         "GET /v1/projects/{id}/battle-map": {"running": api_battle["counts"]["running"],
                                              "next": api_battle["next_waits_on"]["why"]},
         "GET /v1/needs-you": {"totals": api_needs["totals"], "deliveries": api_needs["deliveries"]}},
        ensure_ascii=False, indent=2))

    cli_draft = cli("draft-plan", "--requirement", "做一个研究报告，配图表",
                    "--workspace", str(workspace / "cli"), "--json")
    cli_plan = json.loads(cli_draft[1])["plan"]["id"]
    cli_confirm = cli("confirm-plan", "--plan", cli_plan, "--by", "user", "--json")
    cli_apply = cli("apply-plan", "--plan", cli_plan, "--json")
    cli_map = cli("battle-map", "--project", json.loads(cli_apply[1])["project"], "--json")
    cli_needs = cli("needs-you", "--json")
    print(f"$ python -m coworker.projects draft-plan …\n{cli_draft[1].rstrip()}")
    print(f"$ python -m coworker.projects confirm-plan …\n{cli_confirm[1].rstrip()}")
    print(f"$ python -m coworker.projects apply-plan …\n{cli_apply[1].rstrip()}")
    print(f"$ python -m coworker.projects battle-map …\n"
          f"{json.dumps(json.loads(cli_map[1])['next_waits_on'], ensure_ascii=False)}")
    print(f"$ python -m coworker.projects needs-you --json\n"
          f"{json.dumps(json.loads(cli_needs[1])['totals'], ensure_ascii=False)}")
    check("HTTP 入口可用：库 → 计划 → 未确认被拒 → 确认 → 落成 → 作战图 → 需要你",
          api_lib["templates"] and drafted["plan"]["template_id"] == "course-development"
          and blocked_apply["ok"] is False and confirmed["plan"]["status"] == "confirmed"
          and applied["ok"] is True and api_battle["ok"] is True and api_needs["ok"] is True,
          f"未确认时 error={blocked_apply['error']}")
    check("CLI 入口可用：draft-plan → confirm-plan → apply-plan → battle-map → needs-you",
          cli_draft[0] == 0 and cli_confirm[0] == 0 and cli_apply[0] == 0
          and cli_map[0] == 0 and cli_needs[0] == 0
          and json.loads(cli_apply[1])["tasks"],
          f"exit={[cli_draft[0], cli_confirm[0], cli_apply[0], cli_map[0], cli_needs[0]]}")

    _banner("8. 五条负向对照（打坏 → 必红 → 按字节还原）")
    baseline = _run_frozen_probe()
    run_negative_controls(baseline)

    _banner("9. 回归：既有三条证据脚本的条数不得减少")
    for label, probe_path, floor in (
        ("verify_project_object_model", _B1_PROBE, 37),
        ("verify_resident_matching", _B16_PROBE, 19),
        ("verify_project_messages_review", _B4_PROBE, 23),
    ):
        proc = subprocess.run(
            [sys.executable, str(probe_path)], capture_output=True, text=True,
            env={**os.environ, "COWORKER_STATE_DIR": tempfile.mkdtemp(prefix="kdna-reg-")},
            check=False,
        )
        match = re.search(r"(\d+)/(\d+) 通过", proc.stdout)
        passed, total = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
        check(f"回归：{label} 条数不少于 {floor}", passed >= floor,
              f"{passed}/{total}（exit {proc.returncode}）")

    failures = [row for row in _REPORT if not row["ok"]]
    print(f"\n{'─' * 60}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过"
          f"（状态目录 {_STATE}）")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--probe-json" in sys.argv:
        print(json.dumps(run_probe(), ensure_ascii=False))
        raise SystemExit(0)
    raise SystemExit(main())
