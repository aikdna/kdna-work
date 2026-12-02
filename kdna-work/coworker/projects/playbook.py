"""模板库 / 岗位库 / 判据库 + 一句需求起项目 + 作战图 + "需要你"四态（B5 / P4）。

**这一单要解决的事**：普通人**只说一句需求**，系统按最专业的方法把活组织起来——匹配模板 →
生成计划（岗位 + 任务 + 每条任务的判据）→ **人批一次** → 落成项目对象；**确认之后到验收之间
不再需要人介入**（除非撞"需要你"或越权）。

四件东西的边界：

1. **三个库**（本模块 + :mod:`coworker.projects.criteria`）：模板 = 目标形状 + 阶段 + 岗位 +
   默认判据；岗位 = 职责 + 工具 + 检查点 + 交付契约 + **判据槽位**；判据 = **可机检**的条目。
   **判断资产槽位只留槽位、不装 KDNA 内容**（R9）——``judgment_asset_slot`` 恒为空槽。
2. **计划不是项目**：草稿落在 :class:`~coworker.projects.plans.PlanStore`，**只有用户确认过**
   才允许 :meth:`PlaybookService.apply` 落成对象（未确认即拒，见负向对照⑤）。
3. **作战图**一次读取回答五件事（谁在跑 / 卡在哪 / 产物在哪 / 谁签的字 / 下一步等谁），全部
   从既有的 ``assignment`` / ``task`` / ``artifact`` / 复查记录**现算**，不另存一份状态。
4. **"需要你"四态**：``running`` 是**安静**的（正常跑不产生任何投递），另外三态各说清"等你
   做什么"。
"""

from __future__ import annotations

import json
import hashlib
import time
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from . import criteria as criteria_lib
from .models import (
    MAX_PROJECT_AGENTS_PER_PROJECT,
    CreatedBy,
    ProjectError,
    ProjectStatus,
    RoleKind,
    TaskStatus,
)
from .plans import PlanDraft, PlanStore, new_plan_id
from .rolepack import RolePackCatalog
from .service import ProjectService

# ── 判据槽位（R9：只留槽位，不装内容） ──────────────────────────────────────
JUDGMENT_ASSET_SLOT: dict[str, Any] = {
    "slot": "judgment_asset",
    "filled": None,
    "note": "R9：判断资产槽位只留位置，不装任何 KDNA 内容",
}

# ── 岗位库（≥5 条内建；每条 = 职责 + 工具 + 检查点 + 交付契约 + 判据槽位） ──
ROLE_LIBRARY: dict[str, dict[str, Any]] = {
    "course-designer": {
        "id": "course-designer",
        "title": "课程设计师",
        "domain": "课程设计",
        "kind": RoleKind.SPECIALIST.value,
        "responsibilities": [
            "把学习目标拆成阶段、检查点与每讲的结构",
            "定每讲的量与验收判据（时长、要点数）",
        ],
        "tools": ["大纲模板", "课程结构清单"],
        "checkpoints": ["体系设计过审", "每讲设计过审"],
        "deliverable": {
            "kind": "课程体系设计",
            "path_hint": "设计/课程体系.md",
            "contract": "阶段 + 检查点 + 每讲目标与结构，可直接照着写讲稿",
        },
        "criteria": ["c-no-placeholder"],
        "judgment_asset_slot": dict(JUDGMENT_ASSET_SLOT),
    },
    "script-writer": {
        "id": "script-writer",
        "title": "讲稿撰写",
        "domain": "课程讲稿",
        "kind": RoleKind.SPECIALIST.value,
        "responsibilities": ["按每讲结构写可照读的讲稿", "控制每讲体量在 8–12 分钟"],
        "tools": ["讲稿模板", "口播口径清单"],
        "checkpoints": ["讲稿初稿", "讲稿定稿"],
        "deliverable": {
            "kind": "讲稿",
            "path_hint": "讲稿/第N讲.md",
            "contract": "每讲一页一个点；时长落在 8–12 分钟；不留占位",
        },
        "criteria": ["c-lesson-duration", "c-no-placeholder"],
        "judgment_asset_slot": dict(JUDGMENT_ASSET_SLOT),
    },
    "deck-maker": {
        "id": "deck-maker",
        "title": "PPT 制作",
        "domain": "课件制作",
        "kind": RoleKind.SPECIALIST.value,
        "responsibilities": ["把讲稿翻成每页一个点的课件", "交付可复算的课件文件"],
        "tools": ["课件模板", "版式清单"],
        "checkpoints": ["课件初稿", "课件定稿"],
        "deliverable": {
            "kind": "课件",
            "path_hint": "课件/第N讲.md",
            "contract": "每页只有一个点；文件存在且带校验和",
        },
        "criteria": ["c-page-single-point", "c-deck-artifact", "c-artifact-hash"],
        "judgment_asset_slot": dict(JUDGMENT_ASSET_SLOT),
    },
    "asset-visual": {
        "id": "asset-visual",
        "title": "素材与图像",
        "domain": "平面设计",
        "kind": RoleKind.SPECIALIST.value,
        "responsibilities": ["封面与配图", "素材齐备可用（不是占位图）"],
        "tools": ["配色清单", "版式规范"],
        "checkpoints": ["素材齐备"],
        "deliverable": {
            "kind": "素材",
            "path_hint": "素材/",
            "contract": "文件都在、非空、带校验和；封面含课程名",
        },
        "criteria": ["c-files-nonempty", "c-artifact-hash"],
        "judgment_asset_slot": dict(JUDGMENT_ASSET_SLOT),
    },
    "reviewer": {
        "id": "reviewer",
        "title": "审校",
        "domain": "课程审校",
        "kind": RoleKind.REVIEWER.value,
        "responsibilities": ["按判据逐条复算别人的产物", "给出可复查的结论"],
        "tools": ["判据库", "复算命中的读数"],
        "checkpoints": ["每讲复查"],
        "deliverable": {
            "kind": "审校结论",
            "path_hint": "审校/结论.md",
            "contract": "写明依据的判据与读数；签字的人不是干活的人",
        },
        "criteria": ["c-no-placeholder", "c-artifact-hash"],
        "judgment_asset_slot": dict(JUDGMENT_ASSET_SLOT),
    },
    "analyst": {
        "id": "analyst",
        "title": "调研分析",
        "domain": "调研",
        "kind": RoleKind.SPECIALIST.value,
        "responsibilities": ["把问题界定成可回答的问题", "给出有出处的结论"],
        "tools": ["问题清单", "资料来源登记表"],
        "checkpoints": ["问题界定过审", "资料盘点完成"],
        "deliverable": {
            "kind": "调研笔记",
            "path_hint": "调研/笔记.md",
            "contract": "每条结论有出处；不留占位",
        },
        "criteria": ["c-no-placeholder"],
        "judgment_asset_slot": dict(JUDGMENT_ASSET_SLOT),
    },
}

# ── 模板库（≥2 条；课程模板按"体系设计 → 逐讲设计 → 讲稿 → PPT → 素材/图 → 审校"） ──
TEMPLATES: dict[str, dict[str, Any]] = {
    "course-development": {
        "id": "course-development",
        "title": "课程开发",
        "goal_shape": "设计一套课程体系，并交付每一讲的讲稿与课件",
        "keywords": ["课程", "课件", "课", "讲稿", "ppt", "讲座", "培训", "教学", "讲义"],
        "stages": [
            {"id": "system-design", "title": "体系设计", "role": "course-designer",
             "deliverable": "课程体系与阶段计划", "criteria": ["c-no-placeholder"]},
            # **F-16 ③（Owner 2026-09-27 裁定五）**：这四件是**同一波**（可并行组 `wave-2`）——
            # 形状＝**先 1 件（体系设计）→ 4 件并行 → 1 件收口（审校）**。同组内互不挡住；
            # 这一波要等体系设计干完，审校要等这一波收口。
            {"id": "lesson-design", "title": "逐讲设计", "role": "course-designer",
             "parallel_group": "wave-2",
             "deliverable": "每讲目标与结构", "criteria": ["c-lesson-duration", "c-no-placeholder"]},
            {"id": "script", "title": "讲稿", "role": "script-writer",
             "parallel_group": "wave-2",
             "deliverable": "每讲讲稿", "criteria": ["c-lesson-duration", "c-no-placeholder"]},
            {"id": "deck", "title": "PPT", "role": "deck-maker",
             "parallel_group": "wave-2",
             "deliverable": "每讲课件",
             "criteria": ["c-page-single-point", "c-deck-artifact", "c-artifact-hash"]},
            {"id": "assets", "title": "素材与图", "role": "asset-visual",
             "parallel_group": "wave-2",
             "deliverable": "封面与配图", "criteria": ["c-files-nonempty", "c-artifact-hash"]},
            {"id": "review", "title": "审校", "role": "reviewer",
             "deliverable": "审校结论（逐条判据 + 读数）",
             "criteria": ["c-no-placeholder", "c-artifact-hash"]},
        ],
        "checkpoints": ["体系设计过审", "每讲交付齐", "全部产物由另一个员工复查过"],
        "acceptance": [
            "每一讲的讲稿与课件都有产物文件",
            "每个产物都由**另一个员工**复查过（自审不算）",
            "每讲时长 8–12 分钟；每页只有一个点",
        ],
    },
    "research-report": {
        "id": "research-report",
        "title": "研究报告",
        "goal_shape": "把一个开放问题调研成一份有出处、可交付的报告",
        "keywords": ["调研", "报告", "研究", "分析", "白皮书", "综述"],
        "stages": [
            {"id": "scoping", "title": "盘点与界定", "role": "analyst",
             "deliverable": "要回答的问题与边界", "criteria": ["c-no-placeholder"]},
            {"id": "fieldwork", "title": "调研", "role": "analyst",
             "deliverable": "有出处的调研笔记", "criteria": ["c-no-placeholder"]},
            {"id": "draft", "title": "撰稿", "role": "script-writer",
             "deliverable": "报告初稿", "criteria": ["c-no-placeholder", "c-lesson-duration"]},
            {"id": "figures", "title": "图表与插图", "role": "asset-visual",
             "deliverable": "图表与配图", "criteria": ["c-files-nonempty", "c-artifact-hash"]},
            {"id": "review", "title": "审校", "role": "reviewer",
             "deliverable": "审校结论（逐条判据 + 读数）",
             "criteria": ["c-no-placeholder", "c-artifact-hash"]},
        ],
        "checkpoints": ["问题界定过审", "资料盘点完成", "全部产物由另一个员工复查过"],
        "acceptance": [
            "报告有产物文件，且每个产物都由**另一个员工**复查过",
            "每个结论有出处；没有占位符",
        ],
    },
}


def list_templates() -> list[dict[str, Any]]:
    return [dict(TEMPLATES[key]) for key in sorted(TEMPLATES)]


def list_roles() -> list[dict[str, Any]]:
    return [dict(ROLE_LIBRARY[key]) for key in sorted(ROLE_LIBRARY)]


def match_template(
    requirement: str,
    *,
    template_id: str = "",
    templates: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """把一句需求匹配到一个模板（**确定性**关键词打分，不调模型）。

    显式给了 ``template_id`` 就用它（用户的覆盖权）；否则按命中关键词数排序，全不命中时
    退回第一个模板并**如实说明**"没命中，用的是默认模板"。

    ``templates`` 缺省是内置模板库；D1 的岗位包会把自己的模板**并进来**（``catalog`` 传），
    于是"装上一个包 → 说一句需求 → 这个包的岗位落到计划里"不需要另造一条匹配路径。
    """

    table = TEMPLATES if templates is None else templates
    if template_id:
        if template_id not in table:
            raise ProjectError(f"模板库里没有这个模板: {template_id!r}")
        return {"template_id": template_id, "score": 0,
                "reasons": [f"用户指定模板 {template_id}"], "candidates": []}
    text = (requirement or "").lower()
    scored: list[tuple[int, str, list[str]]] = []
    for key in sorted(table):
        hits = [kw for kw in table[key]["keywords"] if kw and kw.lower() in text]
        scored.append((len(hits), key, hits))
    scored.sort(key=lambda row: (-row[0], row[1]))
    best = scored[0]
    if best[0] == 0:
        return {"template_id": best[1], "score": 0,
                "reasons": ["需求里没有命中任何模板关键词 → 用默认模板"],
                "candidates": [{"template_id": key, "score": score} for score, key, _ in scored]}
    return {
        "template_id": best[1],
        "score": best[0],
        "reasons": [f"命中关键词 {hits}" for hits in [best[2]]],
        "candidates": [{"template_id": key, "score": score} for score, key, _ in scored],
    }


def resolve_template(template_id: str) -> dict[str, Any]:
    """取出模板并**校验它自己站得住**：岗位在岗位库里、判据在判据库里且都有机检形态。

    模板引用一个不存在的岗位，就等于把"要什么岗位"这件事留给了运行时——这是 B5 的
    负向对照①要打的线：**缺岗位的模板必须当场拒掉**，不许生成一份没人能接的计划。
    """

    template = TEMPLATES.get(template_id)
    if template is None:
        raise ProjectError(f"模板库里没有这个模板: {template_id!r}")
    stages = template.get("stages") or []
    if not stages:
        raise ProjectError(f"模板 {template_id!r} 没有阶段——计划无从来")
    for stage in stages:
        if stage["role"] not in ROLE_LIBRARY:
            raise ProjectError(
                f"模板 {template_id!r} 的岗位 {stage['role']!r} 不在岗位库里——"
                "缺岗位的模板必须被拒（B5 负向对照①）"
            )
        for criterion_id in stage.get("criteria") or []:
            criteria_lib.validate_criterion(criteria_lib.get_criterion(criterion_id))
    return template


def _role_specs(template: dict[str, Any], *, catalog: Any = None) -> list[dict[str, Any]]:
    """模板用到的岗位（按首次出现的顺序去重）——计划的"编制"。"""

    specs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for stage in template["stages"]:
        role_id = stage["role"]
        if role_id in seen:
            continue
        seen.add(role_id)
        source = catalog.role(role_id) if catalog is not None else ROLE_LIBRARY[role_id]
        if source is None:  # 目录里没有 = 这个岗位不在（包被卸载/包坏了）
            raise ProjectError(f"岗位 {role_id!r} 不在岗位库里")
        # 判据标题：包可以带一条还没进判据库的新判据（已在装包时验过机检形态），
        # 所以优先用岗位自己记的标题；内置岗位没有这个字段，走 B5 的原路。
        titles = source.get("criteria_titles")
        if not titles:
            titles = criteria_lib.human_titles(source.get("criteria", []))
        specs.append(
            {
                "id": role_id,
                "title": source["title"],
                "kind": source.get("kind", RoleKind.SPECIALIST.value),
                "description": "；".join(source.get("responsibilities", [])),
                "criteria": list(titles),
                "criteria_refs": list(source.get("criteria", [])),
                "domain": source.get("domain", ""),
                "deliverable": dict(source.get("deliverable", {})),
                "origin": dict(source.get("origin") or {"kind": "builtin", "role_id": role_id}),
            }
        )
    return specs


def _unmatched_role(text: str) -> dict[str, Any]:
    """未匹配模板的项目内岗位；岗位名与任务标题分开，完整需求留在职责里。"""

    return {
        "id": "domain-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:8],
        "title": "项目执行专员",
        "kind": RoleKind.SPECIALIST.value,
        "description": text,
        "criteria": [],
        "criteria_refs": [],
        "domain": "",
        "deliverable": {},
        # 来路写清楚：这条岗位**不是**从任何模板/岗位库来的，是**按这句需求**留出来的。
        "origin": {"kind": "generated-for-requirement"},
    }


def _manual_employees(employees: Any) -> list[dict[str, str]]:
    """验证向导的项目成员；在写计划或创建项目之前拒绝不支持的任职。"""
    if employees is None:
        return []
    if not isinstance(employees, list):
        raise ProjectError("员工列表格式不正确，请重新填写")
    rows: list[dict[str, str]] = []
    names = {"项目负责人"}
    for employee in employees:
        if not isinstance(employee, dict):
            raise ProjectError("员工信息格式不正确，请重新填写")
        name, duty = employee.get("name", ""), employee.get("duty", "")
        if not isinstance(name, str) or not isinstance(duty, str):
            raise ProjectError("员工姓名和职责须为文字")
        name, duty = name.strip(), duty.strip()
        if not name and not duty:
            continue
        if not name:
            raise ProjectError("请为填写了职责的员工补上姓名")
        tenure = employee.get("tenure", "project")
        if tenure == "resident":
            raise ProjectError("新建项目暂不支持在此添加常驻员工，请改选项目员工；已填写内容会保留")
        if tenure != "project":
            raise ProjectError("员工任职类型不正确，请改选项目员工")
        if name in names:
            raise ProjectError(f"员工姓名重复：{name}，请使用不同姓名")
        names.add(name)
        rows.append({"name": name, "tenure": "project", "duty": duty,
                     "role_id": f"manual-{len(rows) + 1}"})
    if len(rows) >= MAX_PROJECT_AGENTS_PER_PROJECT:
        raise ProjectError(f"项目员工最多填写 {MAX_PROJECT_AGENTS_PER_PROJECT - 1} 人（另有项目负责人）")
    return rows


def _manual_plan(
    text: str,
    employees: list[dict[str, str]],
    custom_role: str,
    *,
    workspace: str,
    owner: str,
    title: str,
) -> PlanDraft:
    roles, stages, tasks = [], [], []
    criteria_refs = ["c-no-placeholder"]
    criteria = criteria_lib.human_titles(criteria_refs)
    constraint = f"\n共有角色约束：{custom_role}" if custom_role else ""
    for employee in employees:
        role_id = employee["role_id"]
        duty = employee["duty"] or text
        roles.append({
            "id": role_id, "title": "项目执行专员", "kind": RoleKind.SPECIALIST.value,
            "description": duty + constraint, "criteria": list(criteria),
            "criteria_refs": list(criteria_refs), "domain": "", "deliverable": {},
            "origin": {"kind": "user-defined"},
        })
        stages.append({
            "id": role_id, "title": duty[:24], "role": role_id,
            "parallel_group": "", "deliverable": duty,
            "criteria": list(criteria_refs), "criteria_titles": list(criteria),
        })
        tasks.append({
            "title": duty[:24], "role_id": role_id, "parallel_group": "",
            # The full goal is project background, not every member's to-do list.
            # A blank duty retains the existing explicit goal fallback above.
            "instructions": f"当前员工：{employee['name']}\n本员工职责：{duty}{constraint}",
            "criteria": list(criteria), "criteria_refs": list(criteria_refs), "role_origin": {},
        })
    return PlanDraft(
        id=new_plan_id(), requirement=text, workspace=workspace, owner=owner,
        title=title.strip() or text[:24], goal=text,
        employees=employees, custom_role=custom_role,
        match_reasons=["按用户填写的项目员工与职责制定计划"],
        roles=roles, stages=stages, tasks=tasks, created_at=time.time(),
    )


def draft_plan(
    requirement: str,
    *,
    workspace: str,
    owner: str = "",
    template_id: str = "",
    title: str = "",
    employees: Any = None,
    custom_role: str = "",
    catalog: Any = None,
) -> PlanDraft:
    """"一句需求" → 一份**计划草稿**（还没落成项目，也没派给任何人）。

    ``catalog`` 非空时（D1 岗位包），模板与岗位都从**目录**里取（内置库 ∪ 已装包）——
    "装上就能被 B5 的流程取用"这句话，落在这两行上。
    """

    text = (requirement or "").strip()
    if not text:
        raise ProjectError("需求不能为空——说一句需求就能起项目的前提是**真的有一句需求**")
    manual = _manual_employees(employees)
    if not isinstance(custom_role, str):
        raise ProjectError("共有角色约束须为文字")
    custom_role = custom_role.strip()
    workspace = str(Path(workspace).expanduser()) if workspace else ""
    if manual:
        return _manual_plan(text, manual, custom_role, workspace=workspace, owner=owner, title=title)
    if catalog is not None:
        matched = catalog.match_template(text, template_id=template_id)
        template = catalog.template(matched["template_id"])
    else:
        matched = match_template(text, template_id=template_id)
        template = resolve_template(matched["template_id"])
    # **W9（2026-09-27）：模板未命中 ⇒ 不许静默兜底。** 上面那句 `resolve_template(best[1])` 在
    # `score == 0` 时用的是**字典序第一个模板**（＝course-development）——需求与它毫不相干也照套。
    # 现在：**没有任何关键词命中、且用户也没点名模板** ⇒ 换成一份"无模板"的计划骨架：
    #   ① 如实标注（`match_reasons`）；② `goal` 直接用**需求原话**；③ 岗位＝**一条领域岗位**，
    #   "该领域有哪些岗位、怎么分活"显式留成第一件活；④ 判据不借模板那一套（`acceptance=[]`）。
    # **用户点名模板**（`template_id` 非空）是明确选择，不算兜底 ⇒ 照旧走模板。
    unmatched = not template_id and int(matched["score"]) == 0
    if unmatched:
        role = _unmatched_role(text)
        template = {
            "id": "",
            "title": text[:24],
            "goal_shape": text,
            "stages": [
                {
                    "id": "domain-plan",
                    "title": text[:24],
                    "role": role["id"],
                    "deliverable": text,
                    "criteria": ["c-no-placeholder"],
                }
            ],
            "acceptance": [],
        }
    stages = [
        {
            "id": stage["id"],
            "title": stage["title"],
            "role": stage["role"],
            # **可并行组**（F-16 ③）：模板声明了就带上；没声明＝空串（今天的行为逐字不变）。
            "parallel_group": str(stage.get("parallel_group") or ""),
            "deliverable": stage["deliverable"],
            "criteria": list(stage["criteria"]),
            "criteria_titles": (
                list(stage["criteria_titles"])
                if stage.get("criteria_titles")
                else criteria_lib.human_titles(stage["criteria"])
            ),
        }
        for stage in template["stages"]
    ]
    # 未命中 ⇒ 岗位**只有那一条领域岗位**（不借模板的岗位库）；命中 ⇒ 照旧按模板取（逐字不变）。
    roles = [role] if unmatched else _role_specs(template, catalog=catalog)
    # 岗位**来自包**的，把来路随计划带到派单那一步（内置岗位不带——既有行为逐字不变）。
    origins: dict[str, dict[str, Any]] = {}
    for role in roles:
        origin = dict(role.get("origin") or {})
        if origin.get("kind") == "pack":
            origins[role["id"]] = {"role_id": role["id"], **origin}
    tasks = [
        {
            "title": stage["title"],
            "role_id": stage["role"],
            "parallel_group": str(stage.get("parallel_group") or ""),
            "instructions": f"交付：{stage['deliverable']}",
            "criteria": list(stage["criteria_titles"]),
            "criteria_refs": list(stage["criteria"]),
            "role_origin": dict(origins.get(stage["role"], {})),
        }
        for stage in stages
    ]
    if custom_role:
        constraint = f"\n共有角色约束：{custom_role}"
        for role in roles:
            role["description"] += constraint
        for task in tasks:
            task["instructions"] += constraint
    return PlanDraft(
        id=new_plan_id(),
        requirement=text,
        workspace=workspace,
        owner=owner,
        template_id=template["id"],
        # **用户给的名字优先**（2026-09-27：三步向导第 1 步填的"名字"要成为项目名）；
        # 空 ⇒ 保持今天的行为（模板标题）。
        title=str(title or "").strip() or template["title"],
        goal=template["goal_shape"],
        custom_role=custom_role,
        # 未命中时**如实标注**"需生成领域岗位"（不再说"用的是默认模板"）；命中时逐字不变。
        match_reasons=(["未命中任何模板 → 需生成领域岗位"] if unmatched else list(matched["reasons"])),
        stages=stages,
        roles=roles,
        tasks=tasks,
        acceptance=list(template["acceptance"]),
        status="draft",
        created_at=time.time(),
    )


# ── "需要你"四态 ────────────────────────────────────────────────────────────
RUNNING = "running"
NEEDS_DECISION = "needs_decision"
BLOCKED = "blocked_needs_help"
READY_FOR_REVIEW = "ready_for_review"
NEEDS_YOU_STATES: tuple[str, ...] = (RUNNING, NEEDS_DECISION, BLOCKED, READY_FOR_REVIEW)


class PlaybookService:
    """三个库 + 计划 + 作战图 + "需要你"。它**不含任何动作权**：派单/复查都还是 B1 的那一套。"""

    def __init__(
        self,
        projects: ProjectService,
        plans: Optional[PlanStore] = None,
        packs: Optional[RolePackCatalog] = None,
    ) -> None:
        self.projects = projects
        self.plans = plans if plans is not None else PlanStore()
        # D1：岗位包的目录（内置岗位库 ∪ 已装包）。**没有装任何包时，它与内置库逐字等价**。
        self.packs = packs if packs is not None else RolePackCatalog()

    # -- 计划 ──────────────────────────────────────────────────────────────
    def draft(
        self,
        requirement: str,
        *,
        workspace: str,
        owner: str = "",
        template_id: str = "",
        title: str = "",
        employees: Any = None,
        custom_role: str = "",
    ) -> PlanDraft:
        plan = draft_plan(
            requirement,
            workspace=workspace,
            owner=owner or self.projects.owner,
            template_id=template_id,
            title=title,
            employees=employees,
            custom_role=custom_role,
            catalog=self.packs,
        )
        return self.plans.save(plan)

    def confirm(self, plan_id: str, *, approved_by: str = "") -> PlanDraft:
        """"一次确认"——**只有用户**能批（Agent 只能提议，R21/R23 的创建权分级）。"""

        plan = self.plans.get(plan_id)
        if plan.project_id and self.projects.store.protected(plan.project_id):
            raise ProjectError("assistant_project_read_only")
        if approved_by != CreatedBy.USER.value:
            raise ProjectError("计划的确认只有用户能批（Agent 不能替人点头）")
        if plan.status == "applied":
            raise ProjectError(f"计划已经落成项目了: {plan.project_id}")
        plan.status = "confirmed"
        plan.confirmed_at = time.time()
        plan.confirmed_by = approved_by
        return self.plans.save(plan)

    def apply(self, plan_id: str) -> dict[str, Any]:
        """把**已确认**的计划落成对象模型里的项目 / 任职 / 任务。"""

        plan = self.plans.get(plan_id)
        if plan.project_id and self.projects.store.protected(plan.project_id):
            raise ProjectError("assistant_project_read_only")
        # ── B5 第 2 条：没经用户确认的计划不许落成项目（负向对照⑤打的就是这条） ──
        if plan.status != "confirmed":
            raise ProjectError(
                f"计划还没经用户确认（当前 {plan.status}）——"
                "一次确认之后才自运转，不许跳过确认直接执行"
            )
        manual = _manual_employees(plan.employees)
        manual_by_role = {employee["role_id"]: employee for employee in manual}
        if manual and (
            manual != plan.employees
            or [role["id"] for role in plan.roles] != list(manual_by_role)
            or [task["role_id"] for task in plan.tasks] != list(manual_by_role)
            or len(plan.stages) != len(manual)
        ):
            raise ProjectError("计划中的员工与岗位、任务不一致，请重新生成计划")
        # 在创建项目之前解析岗位；手工成员只使用项目内定义，不借用常驻身份。
        sources: dict[str, dict[str, Any]] = {}
        for role in plan.roles:
            source = None if role["id"] in manual_by_role else self.packs.role(role["id"])
            if source is None:
                kind = dict(role.get("origin") or {}).get("kind")
                local_role = kind == "generated-for-requirement" or (
                    kind == "user-defined" and role["id"] in manual_by_role
                )
                if not local_role:
                    raise ProjectError(
                        f"计划的岗位 {role['id']!r} 现在不在岗位库里（包被卸载了？）——"
                        "计划落不下去。下一步：把那个岗位包装回来，或者点名一个模板重新起项目"
                    )
                source = {
                    "title": str(role.get("title") or role["id"]),
                    "domain": str(role.get("domain") or ""),
                    "criteria": [],
                    "criteria_titles": list(role.get("criteria") or []),
                }
            sources[role["id"]] = source
        if any(task["role_id"] not in sources for task in plan.tasks):
            raise ProjectError("计划中的任务缺少对应岗位，请重新生成计划")
        project = self.projects.start_project(
            plan.title or plan.requirement[:24],
            goal=plan.goal or plan.requirement,
            workspace=plan.workspace,
            owner=plan.owner,
            criteria=plan.acceptance,
            template_ref=plan.template_id,
        )
        coordinator = project.coordinator_agent_id
        project.checkpoints.append(
            {
                "name": "plan-confirmed",
                "detail": f"模板 {plan.template_id}；计划 {plan.id}；确认人 {plan.confirmed_by}；"
                          f"需求「{plan.requirement}」",
                "at": time.time(),
                "seq": project.seq,
            }
        )
        # 计划里用到**岗位包**的，把来路也记成一个检查点：谁按哪个版本的包组了这个班子。
        pack_origins = [
            {
                "role_id": role["id"],
                "pack_id": role["origin"]["pack_id"],
                "version": role["origin"]["version"],
                "manifest_sha256": role["origin"]["manifest_sha256"],
            }
            for role in plan.roles
            if (role.get("origin") or {}).get("kind") == "pack"
        ]
        if pack_origins:
            project.checkpoints.append(
                {
                    "name": "role-pack-origins",
                    "detail": json.dumps(pack_origins, ensure_ascii=False),
                    "at": time.time(),
                    "seq": project.seq,
                }
            )
        self.projects.store.save(project)
        self.projects.plan_roles(
            project.id,
            [
                {
                    "id": role["id"],
                    "title": role["title"],
                    "kind": role["kind"],
                    "description": role["description"],
                    "criteria": role["criteria"],
                }
                for role in plan.roles
            ],
        )
        project = self.projects.store.get(project.id)

        # 负责人按计划加人（R25②：负责人可自行加人，计入本项目范围）→ 再按阶段派活。
        members: dict[str, str] = {}
        for role in plan.roles:
            source = sources[role["id"]]
            employee = manual_by_role.get(role["id"])
            titles = source.get("criteria_titles") or criteria_lib.human_titles(
                source.get("criteria", [])
            )
            hired = self.projects.add_member(
                project.id,
                name=employee["name"] if employee else source["title"],
                role_id=role["id"],
                domain=source.get("domain", ""),
                criteria=list(titles),
                by=CreatedBy.USER.value if employee else CreatedBy.AGENT.value,
                actor=coordinator,
                force_new=bool(employee),
            )
            members[role["id"]] = hired["agent"].id

        # 岗位来自包的，把**来路**落在两处：计划确认检查点（人可读）+ 派单事件流（可回放）。
        dispatched: list[str] = []
        for stage, task_spec in zip(plan.stages, plan.tasks):
            origin = dict(task_spec.get("role_origin") or {})
            result = self.projects.dispatch(
                project.id,
                frm=coordinator,
                to=members[task_spec["role_id"]],
                title=task_spec["title"],
                instructions=task_spec["instructions"],
                criteria=task_spec["criteria"],
                criteria_refs=task_spec["criteria_refs"],
                role_origin=origin or None,
                # **可并行组**（F-16 ③）：同一波的活落同一个组名 ⇒ 它们互不挡住（并行），
                # 但这波要等前面的活、后面的活要等这波收口。
                parallel_group=str(task_spec.get("parallel_group") or ""),
            )
            dispatched.append(result["task"].id)

        plan.status = "applied"
        plan.project_id = project.id
        self.plans.save(plan)
        # 返回**重新读出来的**项目（`add_member` / `dispatch` 都各自落盘，早先那个快照是旧的）。
        return {
            "plan": plan,
            "project": self.projects.store.get(project.id),
            "tasks": dispatched,
            "members": members,
        }

    def run_requirement(
        self,
        requirement: str,
        *,
        workspace: str,
        owner: str = "",
        template_id: str = "",
        confirm: bool = False,
        approved_by: str = "",
    ) -> dict[str, Any]:
        """"说一句需求就起项目"的**一条命令形态**：draft →（可选）一次确认 → apply。"""

        plan = self.draft(requirement, workspace=workspace, owner=owner, template_id=template_id)
        if not confirm:
            return {"plan": plan, "project": None, "awaiting": "user-confirmation"}
        self.confirm(plan.id, approved_by=approved_by or CreatedBy.USER.value)
        return self.apply(plan.id)

    # -- 判据复算（收活时用的读数） ────────────────────────────────────────
    def evaluate_task(self, project_id: str, task_id: str) -> dict[str, Any]:
        """把一件活的判据**逐条复算**，给出 pass/fail 与读数（判据库的兑现处）。"""

        project = self.projects.store.get(project_id)
        task = project.task(task_id)
        if task is None:
            raise ProjectError(f"任务不存在: {task_id}")
        refs = list(task.criteria_refs)
        if not refs:
            raise ProjectError(
                f"任务 {task_id!r} 没有可机检判据（criteria_refs 为空）——"
                "没有判据的活不该被收（B1 的水岭 + B5 的判据库）"
            )
        evidence = criteria_lib.collect_evidence(project, task)
        verdict = criteria_lib.evaluate(refs, evidence)
        # **第 163 件 · 失败分类进产品**：这条读数**不再是一个光秃秃的 pass/fail**——
        # 判据没过时，附一格**机器可读**的失败分类（甲 环境/判据侧／乙 没落产物／丙 产物齐但判错／未归类）。
        # **判据全过 ⇒ `failure=None`**（没有失败就没有格）。⛔ 只加字段，**不改任何上屏文案**。
        from .failure_classes import classify_failure

        failure = None if verdict["all_passed"] else classify_failure(
            artifacts=evidence["artifacts"], evaluation=verdict)
        return {"task_id": task.id, "criteria_refs": refs, "evidence": {
            "artifacts": evidence["artifacts"], "declared": evidence["declared"],
        }, "failure": failure, **verdict}

    # -- 作战图 ────────────────────────────────────────────────────────────
    def battle_map(self, project_id: str) -> dict[str, Any]:
        """一次读取回答五件事：谁在跑 / 卡在哪 / 产物在哪 / 谁签的字 / 下一步等谁。

        **全部现算**：``running`` 来自任务状态 + 任职，``stuck`` 来自被复查打回或人已移出，
        ``artifacts`` 来自产物表，``signatures`` 来自复查记录，``next_waits_on`` 由前三样推出来。
        这个函数**不写任何状态**——作战图是读，不是另一份真相。
        """

        project = self.projects.store.get(project_id)
        coordinator = project.coordinator_agent_id
        live = {agent.id: agent for agent in project.agents if not agent.archived}

        running, stuck = [], []
        for task in project.tasks:
            assignee = project.agent(task.assignee)
            if task.status in {TaskStatus.QUEUED.value, TaskStatus.RUNNING.value}:
                running.append(
                    {
                        "task": task.id,
                        "title": task.title,
                        "assignee": task.assignee,
                        "assignee_name": assignee.name if assignee else "",
                        "role": task.role_id,
                        "status": task.status,
                    }
                )
            if task.status == TaskStatus.REJECTED.value:
                stuck.append(
                    {"task": task.id, "title": task.title, "assignee": task.assignee,
                     "why": "复查打回，等干活的人改"}
                )
            if task.status == TaskStatus.INTERRUPTED.value:
                stuck.append({"task": task.id, "title": task.title, "assignee": task.assignee,
                              "why": "执行中断，已有动作结果可能未知；等用户检查并确认重新执行"})
            if assignee is not None and assignee.archived and task.status != TaskStatus.ACCEPTED.value:
                stuck.append(
                    {"task": task.id, "title": task.title, "assignee": task.assignee,
                     "why": "干活的人已移出项目，这件活没人接"}
                )

        artifacts = [
            {
                "id": artifact.id,
                "path": artifact.path,
                "kind": artifact.kind,
                "sha256": artifact.sha256,
                "produced_by": artifact.produced_by,
                "task": artifact.task_id,
                "exists": bool(artifact.path) and Path(artifact.path).is_file(),
            }
            for artifact in project.artifacts
        ]

        signatures, unsigned = [], []
        for task in project.tasks:
            record = dict(task.review or {})
            if record.get("reviewer"):
                signatures.append(
                    {
                        "task": task.id,
                        "title": task.title,
                        "reviewer": record["reviewer"],
                        "reviewer_name": record.get("reviewer_name", ""),
                        "verdict": record.get("verdict", ""),
                        "independent": bool(record.get("independent")),
                        "at": record.get("at"),
                    }
                )
            if task.status == TaskStatus.ACCEPTED.value and not record.get("reviewer"):
                unsigned.append(task.id)

        awaiting_review = [
            task for task in project.tasks if task.status == TaskStatus.REPORTED.value
        ]
        open_tasks = [task for task in project.tasks if task.status != TaskStatus.ACCEPTED.value]
        if stuck:
            next_waits_on = {"who": stuck[0]["assignee"], "why": "打回重做 / 没人接"}
        elif unsigned:
            next_waits_on = {"who": coordinator, "why": "有任务被标了已验收却没有复查签字"}
        elif awaiting_review:
            next_waits_on = {"who": "another-employee", "why": "有汇报等待另一个员工复查"}
        elif project.tasks and not open_tasks:
            next_waits_on = {"who": project.owner or "owner", "why": "全部通过复查，等验收"}
        else:
            next_waits_on = {"who": coordinator, "why": "在跑"}

        needs = self.needs_you(project_id)
        # ② W14（2026-09-27）：**按成员聚合**（只读，现算）——"**≥2 名成员经手**"因此有可复制读数。
        #    只做聚合，**不引入任何运行时选发言人**：谁经手了哪些活、交了几件产物，逐条列出来。
        by_member = [
            {
                "id": agent.id,
                "name": agent.name,
                "role": agent.role,
                "archived": bool(agent.archived),
                "tasks": [
                    {"task": task.id, "title": task.title, "status": task.status}
                    for task in project.tasks
                    if task.assignee == agent.id
                ],
                "artifacts": sum(1 for a in project.artifacts if a.produced_by == agent.id),
            }
            for agent in project.agents
        ]
        # ③ W14（2026-09-27）：**同一处给"无主"**（`assignee` 为空的活）。于是这条恒等式**一处可核**：
        #    `counts.tasks == Σ by_member[].tasks + len(unassigned)`（进度读数不再各算一套）。
        unassigned = [
            {"task": task.id, "title": task.title, "status": task.status}
            for task in project.tasks
            if not task.assignee
        ]
        return {
            "ok": True,
            "readonly": True,
            "project": {
                "id": project.id,
                "title": project.title,
                "status": project.status,
                "goal": project.goal,
                "template_ref": project.template_ref,
                "coordinator_agent_id": coordinator,
                "acceptance": list(project.criteria),
            },
            "running": running,
            "stuck": stuck,
            "artifacts": artifacts,
            "signatures": signatures,
            "next_waits_on": next_waits_on,
            "acceptance_audit": {
                "tasks": len(project.tasks),
                "accepted": len(signatures),
                "unsigned": unsigned,
                "ok": not unsigned,
            },
            "needs_you": needs,
            "by_member": by_member,
            "unassigned": unassigned,
            "counts": {
                "members": len(live),
                "tasks": len(project.tasks),
                "unassigned": len(unassigned),
                "running": len(running),
                "stuck": len(stuck),
                "artifacts": len(artifacts),
                "signatures": len(signatures),
            },
            "sources": ["assignment", "task", "artifact", "review"],
        }

    # -- "需要你" ──────────────────────────────────────────────────────────
    def needs_you(self, project_id: str) -> dict[str, Any]:
        """项目级的"需要你"四态之一 + 条目。**running 必须安静**。"""

        from .owner_delivery import attention, owner_deliveries

        project = self.projects.store.get(project_id)
        decisions: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []
        ready: list[dict[str, Any]] = []

        for proposal in project.proposals:
            if proposal.status == "recorded":
                decisions.append(
                    {"kind": "promotion-proposal", "id": proposal.id,
                     "text": f"{proposal.domain} 在 {proposal.occurrences} 个项目里出现过，要不要转常驻？"}
                )
        for message in project.messages:
            approval = dict((message.refs or {}).get("approval") or {})
            request = dict((message.refs or {}).get("action_request") or {})
            if request and approval.get("needs_approval"):
                decisions.append(
                    {"kind": "action-request", "id": message.id,
                     "text": f"{message.frm} 请求{request.get('label', '一个动作')}，等你批"}
                )
        for task in project.tasks:
            if task.status == TaskStatus.INTERRUPTED.value:
                blocked.append({"kind": "task-interrupted", "id": task.id,
                                "text": f"「{task.title}」执行中断；请检查已有结果和外部动作后确认重新执行"})
            if task.status == TaskStatus.REJECTED.value:
                blocked.append(
                    {"kind": "task-rejected", "id": task.id,
                     "text": f"「{task.title}」被复查打回，等 {task.assignee} 改"}
                )
            assignee = project.agent(task.assignee)
            if (assignee is not None and assignee.archived
                    and task.status != TaskStatus.ACCEPTED.value):
                blocked.append(
                    {"kind": "task-orphaned", "id": task.id,
                     "text": f"「{task.title}」的干活的人已移出项目，没人接"}
                )
        registered_drafts = owner_deliveries(self.projects, project)
        ready.extend(attention(registered_drafts))
        if not registered_drafts and project.tasks and all(
            task.status == TaskStatus.ACCEPTED.value for task in project.tasks
        ):
            ready.append(
                {"kind": "project-acceptance", "id": project.id,
                 "text": f"「{project.title}」全部通过复查，等你验收"}
            )

        if decisions:
            state, items = NEEDS_DECISION, decisions
        elif blocked:
            state, items = BLOCKED, blocked
        elif ready:
            state, items = READY_FOR_REVIEW, ready
        else:
            state, items = RUNNING, []
        # running 是"正常跑"——它必须安静：**不产生任何投递**（B5 第 4 条 / 负向对照④）。
        deliveries: list[dict[str, Any]] = [] if state == RUNNING else [dict(row) for row in items]
        return {
            "ok": True,
            "readonly": True,
            "project": project.id,
            "state": state,
            "items": items,
            "deliveries": deliveries,
            "quiet": state == RUNNING,
            "counts": {
                NEEDS_DECISION: len(decisions),
                BLOCKED: len(blocked),
                READY_FOR_REVIEW: len(ready),
                RUNNING: 0 if (decisions or blocked or ready) else 1,
            },
        }

    def needs_you_overview(self) -> dict[str, Any]:
        """跨项目聚合四态：**running 的项目不计入"需要你"**（它们本来就该安静）。"""

        rows: list[dict[str, Any]] = []
        totals = {state: 0 for state in NEEDS_YOU_STATES}
        for project in self.projects.store.list(include_archived=False):
            view = self.needs_you(project.id)
            totals[view["state"]] += 1
            rows.append(
                {"project": project.id, "title": project.title, "state": view["state"],
                 "deliveries": len(view["deliveries"])}
            )
        attention = [row for row in rows if row["state"] != RUNNING]
        return {
            "ok": True,
            "readonly": True,
            "states": list(NEEDS_YOU_STATES),
            "totals": totals,
            "projects": rows,
            "attention": attention,
            "deliveries": sum(row["deliveries"] for row in rows),
        }

    # -- 岗位包（D1）：可安装 / 可列出 / 可卸载 ──────────────────────────────
    def install_role_pack(self, source: str, *, actor: str = "user", reason: str = "") -> dict[str, Any]:
        """装一个岗位包进本地岗位库（装的时候就把红线把住，不等用的时候）。"""

        return self.packs.store.install(source, actor=actor, reason=reason)

    def list_role_packs(self, *, include_archived: bool = False,
                        actor: str = "user") -> list[dict[str, Any]]:
        """列本地岗位库（**坏包与已归档的都列出来**——不藏事），并在台账上留一行。"""

        return self.packs.store.list(include_archived=include_archived, actor=actor)

    def archive_role_pack(self, pack_id: str, *, actor: str = "user",
                          reason: str = "") -> dict[str, Any]:
        """卸载一个岗位包（= **归档**，不删；台账留一行）。"""

        return self.packs.store.archive(pack_id, actor=actor, reason=reason)

    def role_packs(self) -> dict[str, Any]:
        """目录一览：内置岗位 + 已装包岗位 + 包带的模板 + 工具面 + 槽位读数。"""

        view = self.packs.library()
        view["ok"] = True
        view["readonly"] = True
        view["events"] = self.packs.store.events()
        view["events_intact"] = self.packs.store.events_intact()
        view["broken_packs"] = self.packs.broken()
        return view

    def judgment_slots(self) -> dict[str, Any]:
        """判断资产槽位读数：**已装包的槽位现在是空的吗**（R9 红线的日常读数）。"""

        return self.packs.judgment_slots()

    def role_provenance(self, project_id: str, role_id: str = "") -> dict[str, Any]:
        """这个项目里的岗位**从哪来**（包 / 内置库），以及事件流里的派单留痕。

        判据是"用上了包里的岗位，而不是内置库里的"——所以这里同时给三样：

        1. ``in_builtin_library``：这个岗位 id **在不在**内置岗位库里（不在 = 只能来自包）；
        2. ``origin``：解析出来的来路（``kind`` = ``pack`` 时有 id / 版本 / 清单摘要 / 来源）；
        3. ``dispatch_events``：项目事件流里那些**带着岗位来路**的派单事件（可回放）。
        """

        project = self.projects.store.get(project_id)
        wanted = [role_id] if role_id else [role.id for role in project.roles]
        rows: list[dict[str, Any]] = []
        for rid in wanted:
            role = next((r for r in project.roles if r.id == rid), None)
            if role is None:
                raise ProjectError(f"项目 {project_id} 里没有这个岗位: {rid!r}")
            origin = self.packs.role_origin(rid)
            events = [
                {
                    "seq": message.seq,
                    "kind": message.kind,
                    "frm": message.frm,
                    "to": message.to,
                    "task_id": (message.refs or {}).get("task_id", ""),
                    "role_origin": dict((message.refs or {}).get("role_origin") or {}),
                }
                for message in project.messages
                if (dict((message.refs or {}).get("role_origin") or {}).get("role_id")) == rid
            ]
            rows.append(
                {
                    "role_id": rid,
                    "title": role.title,
                    "in_builtin_library": rid in ROLE_LIBRARY,
                    "origin": origin,
                    "tasks": [
                        {"task": task.id, "title": task.title, "status": task.status,
                         "assignee": task.assignee}
                        for task in project.tasks
                        if task.role_id == rid
                    ],
                    "dispatch_events": events,
                }
            )
        return {
            "ok": True,
            "readonly": True,
            "project": project_id,
            "roles": rows,
            "pack_roles": [row["role_id"] for row in rows if row["origin"].get("kind") == "pack"],
            "builtin_roles": [
                row["role_id"] for row in rows if row["origin"].get("kind") == "builtin"
            ],
        }


def library() -> dict[str, Any]:
    """三个库的一览（给 CLI / HTTP 读面用）。"""

    return {
        "templates": list_templates(),
        "roles": list_roles(),
        "criteria": criteria_lib.list_criteria(),
        "judgment_asset_slot": dict(JUDGMENT_ASSET_SLOT),
        "needs_you_states": list(NEEDS_YOU_STATES),
    }
