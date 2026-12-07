"""编排 —— 把对象模型跑起来的那条路径（无 UI）。

这个模块是 **B1 的判据所在**：一条真实任务能跑完
（自动建项目员工 → 优先用已有常驻员工 → 转正提议只记录不弹窗 → 归档可见），
并且"消息与复查有据可查"。它同时把三条红线做成**会拒绝的代码**：

1. **Agent 永远不能创建常驻员工**（只能提议）——:meth:`ProjectService.add_member` 与
   :meth:`ProjectService.decide_promotion` 都会拒；
2. **修的人不是唯一检查者**——复查人不能是干活的人，且**没有判据的任务不许标完成**；
3. **记忆不串味**——项目记忆不会自动变成个人记忆，个人记忆只能经
   :meth:`ProjectService.decide_promotion` 这条**单向闸门**、在任务结束之后进来。

**它不碰动作权。** 这个 service 只做"组织"：建成员、派单、收活、复查、归档、记账。
真正动手（写文件 / 执行 / 出网 / 调外部服务）仍然走权限漏斗 + 审批——这里是**另一个平面**，
不是第二条权力路径（R18⑤ / R20 硬规则 2）。
"""

from __future__ import annotations

import copy
import hashlib
import logging
import json
import os
import re
import uuid
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from .actions import ACTION_CLASSES, ACTION_LABELS, ActionVerdict, evaluate_action

logger = logging.getLogger(__name__)
from .models import (
    AGENT_ID_RE,
    MAX_AGENT_CREATE_DEPTH,
    MAX_PARALLEL_INSTANCES_PER_RESIDENT,
    MAX_PROJECT_AGENTS_PER_PROJECT,
    PROMOTION_COOLDOWN_DAYS,
    PROMOTION_THRESHOLD_PROJECTS,
    VALID_BUDGET_ACTIONS,
    Agent,
    Artifact,
    Assignment,
    AssignmentStatus,
    Charter,
    CreatedBy,
    MemoryEntry,
    MemoryLayer,
    MessageEvent,
    MessageKind,
    Project,
    ProjectError,
    ProjectStatus,
    PromotionProposal,
    ProposalStatus,
    Role,
    RoleKind,
    SkillPromotion,
    SkillVersion,
    TaskRecord,
    TaskStatus,
    Tenure,
    ViewerRole,
    Visibility,
    new_project_agent_id,
    new_project_id,
    new_resident_id,
    project_worthiness,
    session_ref,
    followup_digest,
    validate_task_followup,
    validate_task_supplements,
    validate_source_requirements,
    validate_task_run_specs,
    validate_source_task_specs,
)
from .roster import ResidentRecord, ResidentRoster
from .store import ProjectStore
from .worktree import (
    STATE_READY,
    WorktreeError,
    WorktreeManager,
    isolation_view,
)

_COORDINATOR_ROLE_ID = "coordinator"
_SECONDS_PER_DAY = 86_400.0
#: 一次批准升格时的默认依据：**谁批的 + 依据**缺一不可（见 approval.ladder）。
APPROVAL_RUNG_ORDER = ("once", "standing", "allowlist")
#: 用户无法从界面创建、也无法被 Agent 创建的角色（协调者由 start_project 指定）。
PROTECTED_ROLE_IDS = (_COORDINATOR_ROLE_ID,)
#: "用户"视角的保留写法（R25③：用户始终可看全部，只是默认不推送）。成员 id 是
#: ``r-…`` / ``j-…``，与这两个词不可能相撞，所以不需要额外的转义。
OWNER_VIEWERS = frozenset({"owner", "user"})


class ProjectService:
    """项目编排。构造时注入 store 与常驻员工名册（默认都用真实实现）。"""

    def __init__(
        self,
        store: Optional[ProjectStore] = None,
        residents: Optional[ResidentRoster] = None,
        *,
        owner: str = "",
    ) -> None:
        self.store = store or ProjectStore()
        self.residents = residents
        self.owner = owner
        # Manager installs its canonical, plain-text, single-turn source verifier.
        self._source_requirement_check = None
        #: 动作请求的"工作区根"兜底目录。项目没写 workspace 时用它，保证"工作区外"这句话
        #: 有明确边界——否则 `Path("")` 会悄悄把 cwd 当成工作区，判据就跟着启动了目录漂移。
        self._action_root_path: Optional[str] = None
        #: B8-A 授权阶梯。惰性建：只有真用到时才落 `<state-dir>/approval/ladder.json`
        #: （不碰 ~/.kdnawork / 不写协调仓；测试显式给 COWORKER_STATE_DIR）。
        self._ladder: Optional[Any] = None
        #: B8-B 任务级 worktree 隔离：一个主工作树一个管理器（懒建，键是 resolve 后的路径）。
        self._worktrees_by_workspace: dict[str, Any] = {}

    # ── 轻任务不项目化（R25①） ─────────────────────────────────────────────
    @staticmethod
    def should_start_project(**kwargs: Any) -> tuple[bool, list[str]]:
        """"这件事该不该变成一个项目"的可测判据。见 :func:`project_worthiness`。"""

        return project_worthiness(**kwargs)

    # ── 起项目 ────────────────────────────────────────────────────────────
    def start_project(
        self,
        title: str,
        *,
        goal: str = "",
        workspace: str = "",
        owner: str = "",
        created_by: str = CreatedBy.USER.value,
        coordinator_name: str = "项目负责人",
        coordinator_charter: Optional[Charter] = None,
        budget: Optional[dict[str, Any]] = None,
        criteria: Sequence[str] = (),
        coordinator_may_add_members: bool = True,
        template_ref: str = "",
        _assistant_origin=None,
        _project_id: str = "",
    ) -> Project:
        """建项目，并**默认给一个负责人**（R19：项目第一个会话默认是总指挥）。

        负责人**不是第三种身份**——它就是"被指定为协调者的那个 Agent"（R21），所以它和别的
        成员走同一张表、同一套归档规则。
        """

        if created_by not in {c.value for c in CreatedBy}:
            raise ProjectError(f"未知 created_by: {created_by!r}")
        project = Project(
            id=_project_id or new_project_id(),
            title=title,
            goal=goal,
            workspace=str(Path(workspace).expanduser()) if workspace else "",
            owner=owner or self.owner,
            created_by=created_by,
            criteria=list(criteria),
            budget=self._clean_budget(budget),
            coordinator_may_add_members=bool(coordinator_may_add_members),
            template_ref=str(template_ref or ""),
            assistant_origin=_assistant_origin,
            assistant_admission="preparing" if _assistant_origin is not None else "",
        )
        coordinator = self._add_coordinator(
            project,
            name=coordinator_name,
            charter=coordinator_charter,
            created_by=created_by,
        )
        project.checkpoints.append(
            self._checkpoint(project, "project-started", f"负责人 {coordinator.name} 已就位")
        )
        return self.store.create(project)

    @staticmethod
    def task_contract_editable(task: TaskRecord) -> bool:
        """Only a pending task with no earlier execution or frozen source can change in place."""
        return task.status == TaskStatus.QUEUED.value and not (
            task.runs or task.report or task.review or task.followup
        )

    def update_contract(self, project_id: str, payload: dict[str, Any]) -> tuple[Project, bool]:
        """Apply one user-confirmed project contract through the sidecar user channel."""
        def valid_criteria(value: Any) -> bool:
            return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)

        def invalid() -> ProjectError:
            return ProjectError("project_contract_invalid：请检查项目需求与待开始任务，再确认保存。")

        revision = payload.get("expected_revision")
        if (type(revision) is not int or revision < 0
                or set(payload) - {"expected_revision", "goal", "criteria", "tasks"}
                or ("goal" in payload and not isinstance(payload["goal"], str))
                or ("criteria" in payload and not valid_criteria(payload["criteria"]))):
            raise invalid()
        task_rows = payload.get("tasks", [])
        if not isinstance(task_rows, list) or not ({"goal", "criteria"} & payload.keys() or task_rows):
            raise invalid()
        task_ids = set()
        for row in task_rows:
            if (not isinstance(row, dict) or set(row) - {"task_id", "instructions", "criteria"}
                    or not ({"instructions", "criteria"} & row.keys())
                    or not isinstance(row.get("task_id"), str) or not row["task_id"].strip()
                    or row["task_id"] in task_ids
                    or ("instructions" in row and not isinstance(row["instructions"], str))
                    or ("criteria" in row and not valid_criteria(row["criteria"]))):
                raise invalid()
            task_ids.add(row["task_id"])

        try:
            with self.store.execution_lock(project_id):
                if self.store.protected(project_id):
                    raise ProjectError("assistant_project_execution_not_enabled：此入口只更新普通项目。")
                if not self.store.exists(project_id):
                    raise ProjectError("project_missing：找不到这个项目。")
                project = self.store.get(project_id)
                if project.status != ProjectStatus.ACTIVE.value:
                    raise ProjectError("project_contract_closed：只能编辑进行中的项目需求。")
                if project.revision != revision:
                    raise ProjectError("project_revision_conflict：项目已更新，请刷新并重新确认需求。")

                goal = payload.get("goal", project.goal)
                criteria = payload.get("criteria", project.criteria)
                changed = goal != project.goal or criteria != project.criteria
                for row in task_rows:
                    task = project.task(row["task_id"])
                    if task is None or not self.task_contract_editable(task):
                        raise ProjectError(
                            "project_contract_task_changed：待编辑任务已开工或有锁定来源，请刷新项目后重新确认。"
                        )
                    instructions = row.get("instructions", task.instructions)
                    task_criteria = row.get("criteria", task.criteria)
                    if task.instructions != instructions or task.criteria != task_criteria:
                        task.instructions = instructions
                        task.criteria = list(task_criteria)
                        task.updated_at = time.time()
                        changed = True
                if not changed:
                    return project, False
                project.goal = goal
                project.criteria = list(criteria)
                project.checkpoints.append(self._checkpoint(
                    project, "project-contract-updated", "用户在项目设置确认更新需求"
                ))
                return self.store.save(project, expect_revision=revision), True
        except ProjectError as exc:
            if str(exc).startswith("项目已有执行者；"):
                raise ProjectError("project_revision_conflict：项目正在更新，请刷新并重新确认需求。") from exc
            raise

    def _add_coordinator(
        self,
        project: Project,
        *,
        name: str,
        charter: Optional[Charter],
        created_by: str,
    ) -> Agent:
        role = Role(
            id=_COORDINATOR_ROLE_ID,
            title="项目负责人",
            kind=RoleKind.COORDINATOR.value,
            description="定计划、派单、汇总、复查——权力只在「组织」，动作权仍走审批",
            criteria=["每个产物都有判据", "每个产物都由另一个机制复查过"],
        )
        project.roles.append(role)
        agent = Agent(
            id=new_project_agent_id(f"{name}-{project.id[-4:]}"),
            name=name,
            tenure=Tenure.PROJECT.value,
            role=_COORDINATOR_ROLE_ID,
            kind=RoleKind.COORDINATOR.value,
            charter=charter or Charter(domain="编排", solves="把这件事推到可验收"),
            project_id=project.id,
            created_by=created_by,
            owner=project.owner,
            depth=0,
        )
        project.agents.append(agent)
        project.assignments.append(
            Assignment(
                id=f"as-{agent.id}",
                project_id=project.id,
                agent_id=agent.id,
                role_id=_COORDINATOR_ROLE_ID,
                added_by=created_by,
            )
        )
        project.coordinator_agent_id = agent.id
        return agent

    # ── 岗位 ──────────────────────────────────────────────────────────────
    def plan_roles(self, project_id: str, roles: Iterable[dict[str, Any]]) -> Project:
        """"总指挥产出岗位清单"这一步的落点。重复的 id 会被拒——岗位是槽，不是流水。"""

        project = self.store.get(project_id)
        existing = {r.id for r in project.roles}
        for spec in roles:
            role = Role(
                id=str(spec.get("id", "")),
                title=str(spec.get("title", "")),
                kind=str(spec.get("kind", RoleKind.SPECIALIST.value)),
                description=str(spec.get("description", "")),
                criteria=[str(c) for c in spec.get("criteria", [])],
            )
            if role.id in PROTECTED_ROLE_IDS:
                raise ProjectError(f"岗位 {role.id} 由 start_project 负责，不能在计划里重复定义")
            if role.id in existing:
                raise ProjectError(f"岗位已存在: {role.id}")
            existing.add(role.id)
            project.roles.append(role)
        project.checkpoints.append(
            self._checkpoint(project, "roles-planned", f"岗位清单 {len(project.roles)} 项")
        )
        return self.store.save(project)

    # ── 成员 ──────────────────────────────────────────────────────────────
    def add_member(
        self,
        project_id: str,
        *,
        name: str,
        role_id: str,
        domain: str = "",
        tags: Sequence[str] = (),
        skills: Sequence[str] = (),
        criteria: Sequence[str] = (),
        by: str = CreatedBy.USER.value,
        actor: str = "",
        reports_to: str = "",
        resident_id: Optional[str] = None,
        force_new: bool = False,
        budget: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """"加入项目"。**这是 R23 那条优先规则落地的地方。**

        顺序：**先找同类常驻员工**（域 + 岗位 + 标签命中）→ 命中就让它在这里开一个**分身**；
        **没命中才建项目员工**。``force_new=True`` 是用户的覆盖权（"这次别用老王"）。

        四道闸门（都会拒，不是告警）：
        ① 成员数超上限；② Agent 想创建**常驻**员工；③ 负责人自行加人但开关是关的；
        ④ 建成员的树太深。

        **外加一道命名闸门（F-23，2026-09-27）**：**同一个项目里不许重名**——Owner 命名规则写死的那条。
        判的是**最终那个名字**（常驻员工命中时用的是 `match.name`，不是请求里那个字符串），所以闸门
        放在两支都算完之后、落盘之前；改名走同一个判定（`update_member`）。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        if by not in {c.value for c in CreatedBy}:
            raise ProjectError(f"未知 created_by: {by!r}")
        role = next((r for r in project.roles if r.id == role_id), None)
        if role is None:
            raise ProjectError(f"岗位不存在: {role_id!r}（先 plan_roles 或让负责人定岗位）")

        # 闸门 ③：负责人自行加人受项目开关约束（R25② 默认允许，但开关是可关的）。
        if by == CreatedBy.AGENT.value and not project.coordinator_may_add_members:
            raise ProjectError(
                "本项目未允许负责人自行加人（coordinator_may_add_members=false）——"
                "需要用户确认一次"
            )

        # 闸门 ④：树深。
        if actor:
            parent = project.agent(actor)
            depth = (parent.depth + 1) if parent else 0
            if depth > MAX_AGENT_CREATE_DEPTH:
                raise ProjectError(
                    f"成员再建成员的深度超过上限 {MAX_AGENT_CREATE_DEPTH}"
                    "（防递归膨胀，设计稿 §12.6）"
                )
        else:
            depth = 0

        # 闸门 ①：成员数上限。
        live = [a for a in project.agents if not a.archived]
        if len(live) >= MAX_PROJECT_AGENTS_PER_PROJECT:
            raise ProjectError(
                f"本项目成员已达上限 {MAX_PROJECT_AGENTS_PER_PROJECT}（常量先量再定）——"
                "请移出不再需要的成员，或调高上限"
            )

        match = (
            None
            if force_new or project.assistant_origin is not None
            else self._match_resident(
                domain=domain,
                role=role_id,
                tags=tags,
                role_titles=(role.title,),
            )
        )
        queued = False
        if match is not None:
            live_instances = self._resident_instance_count(match.id)
            queued = live_instances >= MAX_PARALLEL_INSTANCES_PER_RESIDENT
            agent = Agent(
                id=new_project_agent_id(f"{match.id}-{project.id[-4:]}"),
                name=match.name,
                tenure=Tenure.PROJECT.value,
                role=role_id,
                kind=RoleKind.SPECIALIST.value,
                icon=match.icon,
                charter=Charter(
                    domain=domain or match.domain,
                    can=list(skills) or list(match.skills),
                    solves="",
                    skills=list(match.skills),
                    criteria=list(criteria) or list(match.criteria),
                ),
                project_id=project.id,
                created_by=by,
                parent_agent_id=actor,
                depth=depth,
                resident_ref=match.id,
                owner=project.owner,
            )
            matched = True
        else:
            agent = Agent(
                id=new_project_agent_id(f"{name}-{project.id[-4:]}"),
                name=name,
                tenure=Tenure.PROJECT.value,
                role=role_id,
                kind=RoleKind.SPECIALIST.value,
                charter=Charter(
                    domain=domain,
                    can=list(skills),
                    skills=list(skills),
                    criteria=list(criteria),
                ),
                project_id=project.id,
                created_by=by,
                parent_agent_id=actor,
                depth=depth,
                owner=project.owner,
            )
            matched = False

        # 闸门 ⑤（F-23）：**同项目不许重名**。判"最终名字"，所以放在这里——常驻员工那一支用的是
        # `match.name`，请求里那个名字根本不会落盘（闸门放早了会拦错，也放漏）。
        # 判"最终名字"（常驻员工那一支用的是 `match.name`）＋带上 `resident_ref`——同一个常驻
        # 员工的另一个分身同名是**设计里就有的**（见 `_reject_duplicate_member_name` 的说明）。
        self._reject_duplicate_member_name(
            project, agent.name, resident_ref=str(agent.resident_ref or "")
        )

        assignment = Assignment(
            id=f"as-{agent.id}",
            project_id=project.id,
            agent_id=agent.id,
            role_id=role_id,
            reports_to=reports_to,
            budget=self._clean_budget(budget),
            status=(
                AssignmentStatus.QUEUED.value if queued else AssignmentStatus.ACTIVE.value
            ),
            added_by=by,
        )
        project.agents.append(agent)
        project.assignments.append(assignment)
        project.checkpoints.append(
            self._checkpoint(
                project,
                "member-added",
                f"{agent.name} 以 {role_id} 加入"
                + (f"（用的是常驻员工 {match.id} 的分身）" if matched else "（新建项目员工）")
                + ("（排队：分身已满）" if queued else ""),
            )
        )
        self.store.save(project)
        return {
            "agent": agent,
            "assignment": assignment,
            "matched_resident": matched,
            "resident": match,
            "queued": queued,
        }

    # ── 员工的两件事（W3 后端半边，2026-09-27）：**改**（部分更新）与**删**（软删＝归档） ──────
    # 文案约定沿用 `/continue` 那条：`ProjectError("<code>：<人话>")` —— 路由按 code 翻状态码、只把
    # 人话给用户（机器码不进人话）。**只在服务端判**，界面无论谁调都拦得住。

    def _reject_duplicate_member_name(
        self,
        project: Project,
        name: str,
        *,
        exclude_agent_id: str = "",
        resident_ref: str = "",
    ) -> None:
        """**F-23（2026-09-27）**：同一个项目里**不许重名**（Owner 命名规则）。

        · 只比**在册**的人（`archived` 的不算——他已经移出项目了，名字可以让回来）；
        · 比较前两端去空白（`"  小王 "` 与 `"小王"` 是同一个名字）；
        · **例外（不是漏洞，是设计里承认的概念）**：**同一个常驻员工的另一个分身同名是允许的**
          ——§11.4／B4 的判据面正是"两个分身不算'另一个人'"
          （`tests/test_project_object_model.py::test_review_requires_another_employee_not_a_second_instance`，
          那条既有用例把"两个分身都建得出来"钉住了）。所以同名者与新成员的 `resident_ref` **相同**
          时放行；剩下的同名一律拒——那才是"分不清谁是谁"的重名；
        · **判定只有这一处**（服务端）：REST 的加人／改名、负责人工具、剧本／运行时那条生成侧
          都从这里过——界面无论谁调都拦得住；
        · 报错按本仓约定 `ProjectError("<code>：<人话>")`：code 进状态码表，人话原样给用户。
        """

        target = str(name or "").strip()
        if not target:
            return
        for agent in project.agents:
            if agent.archived or agent.id == exclude_agent_id:
                continue
            if str(agent.name or "").strip() != target:
                continue
            if resident_ref and agent.resident_ref == resident_ref:
                continue          # 同一个常驻员工的两个分身：同名是设计里承认的（B4／§11.4）
            raise ProjectError(
                f"member_name_taken：本项目已经有「{target}」这个人了——"
                "换一个名字再加（同一个项目里名字要能分清谁是谁）"
            )

    def update_member(
        self,
        project_id: str,
        agent_id: str,
        *,
        name: Optional[str] = None,
        role_id: Optional[str] = None,
        by: str = CreatedBy.USER.value,
    ) -> dict[str, Any]:
        """"改一个人"＝**部分更新**：**只改给到的字段**，没给的一个都不动。

        今天认 `name` ／ `role`；以后加字段（职责／判据…）**只加参数，不改协议形状**。
        空 patch（两个都没给）⇒ 不改、不写盘、`changed` 为空（不是错误）。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        agent = project.agent(agent_id) if agent_id else None
        if agent is None:
            raise ProjectError(f"member_missing：这个人不是本项目成员（{agent_id!r}）")
        if agent.archived:
            raise ProjectError(f"member_archived：{agent.name} 已经移出项目了（先恢复再加入才谈得上改）")
        changed: list[str] = []
        if name is not None:
            cleaned = str(name).strip()
            if not cleaned:
                raise ProjectError("member_name_invalid：名字不能是空的")
            if cleaned != agent.name:
                # **F-23**：改名同样要过"同项目不许重名"这道闸门（否则绕开加人那条就白挡了）。
                self._reject_duplicate_member_name(
                    project, cleaned, exclude_agent_id=agent_id,
                    resident_ref=str(agent.resident_ref or ""),
                )
                agent.name = cleaned
                changed.append("name")
        if role_id is not None:
            role = next((r for r in project.roles if r.id == role_id), None)
            if role is None:
                raise ProjectError(f"member_role_unknown：岗位不存在（{role_id!r}）——先加这个岗位")
            if role_id != agent.role:
                agent.role = role_id
                changed.append("role")
            assignment = next(
                (a for a in project.assignments
                 if a.agent_id == agent_id and a.status != AssignmentStatus.ENDED.value),
                None,
            )
            if assignment is not None:
                assignment.role_id = role_id
        if not changed:
            return {"agent": agent, "assignment": None, "changed": []}
        project.checkpoints.append(
            self._checkpoint(project, "member-updated", f"{agent.name}：改了 {'、'.join(changed)}")
        )
        self.store.save(project)
        assignment = next(
            (a for a in project.assignments if a.agent_id == agent_id), None
        )
        return {"agent": agent, "assignment": assignment, "changed": changed}

    def archive_member(
        self,
        project_id: str,
        agent_id: str,
        *,
        by: str = CreatedBy.USER.value,
        reason: str = "",
    ) -> dict[str, Any]:
        """"移出项目"＝**软删（归档，可恢复）**，**不是真删**：身份、产物归属、事件都在。

        守卫（服务端，fail closed）：**他手上有活正在跑 ⇒ 拒绝**（`member_busy`）——不改任何状态。
        **归属写清**：他名下**未完成**的活（不是 accepted 的都算）⇒ `assignee` 置空（＝未指派，
        既有载荷与界面本来就这么读），并**逐条列在返回值里**（`unassigned_tasks`）——**不许静默丢**。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        agent = project.agent(agent_id) if agent_id else None
        if agent is None:
            raise ProjectError(f"member_missing：这个人不是本项目成员（{agent_id!r}）")
        if agent.archived:
            raise ProjectError(f"member_archived：{agent.name} 已经移出项目了")
        running = [
            t for t in project.tasks
            if t.assignee == agent_id and t.status == TaskStatus.RUNNING.value
        ]
        if running:
            raise ProjectError(
                f"member_busy：{agent.name} 手上有 {len(running)} 件活正在跑——"
                "先等它跑完或先停止它，再移出项目"
            )
        unfinished = [
            t for t in project.tasks
            if t.assignee == agent_id and t.status != TaskStatus.ACCEPTED.value
        ]
        for task in unfinished:
            task.assignee = ""
        agent.archived = True
        agent.archived_at = time.time()
        assignment = next(
            (a for a in project.assignments
             if a.agent_id == agent_id and a.status != AssignmentStatus.ENDED.value),
            None,
        )
        if assignment is not None:
            assignment.status = AssignmentStatus.ENDED.value
            assignment.ended_at = time.time()
        detail = f"{agent.name} 已移出项目（归档，可恢复）"
        if reason:
            detail += f"；原因：{reason}"
        detail += (
            f"；名下未完成的活改判为**未指派**：" + "、".join(t.title for t in unfinished)
            if unfinished else "；名下没有未完成的活"
        )
        project.checkpoints.append(self._checkpoint(project, "member-archived", detail))
        self.store.save(project)
        return {
            "agent": agent,
            "assignment": assignment,
            "unassigned_tasks": [t.to_dict() for t in unfinished],
            "reason": reason,
        }

    @classmethod
    def source_report_digest(cls, report: dict[str, Any]) -> str:
        return followup_digest(cls.report_version(report))

    def _followup_member(self, project, binding, assignee):
        member = project.agent(assignee)
        if (member is None or member.archived or member.tenure != Tenure.PROJECT.value
                or not any(a.agent_id == assignee and a.status == AssignmentStatus.ACTIVE.value
                           for a in project.assignments)):
            raise ProjectError("project_followup_member_unavailable")
        if binding["kind"] == "review" and (
                member.id == binding["source_author"] or (member.resident_ref
                    and member.resident_ref == binding["source_author_resident_ref"])):
            raise ProjectError("project_followup_independent_member_required")
        return member

    def _followup_source_report(self, project, binding, *, current=False):
        source = project.task(binding["source_task_id"])
        if source is None:
            raise ProjectError("project_followup_source_missing")
        versions = [source.report] if current else [source.report, *(source.report.get("supersedes") or [])]
        matches = [self.report_version(row) for row in versions
                   if self.source_report_digest(row) == binding["source_report_sha256"]]
        if len(matches) != 1:
            raise ProjectError("project_followup_source_changed")
        report = matches[0]
        author = project.agent(binding["source_author"])
        runs = [r for r in source.runs if r.get("session_id") == binding["source_attempt"]]
        if (report["author"] != binding["source_author"] or report["attempt"] != binding["source_attempt"]
                or author is None or author.resident_ref != binding["source_author_resident_ref"]
                or len(runs) != 1 or runs[0].get("status") != "reported"
                or runs[0].get("project_member", author.id) != author.id
                or runs[0].get("employee_id", "") != author.resident_ref
                or (report["evidence"].get("session_id") is not None
                    and report["evidence"]["session_id"] != binding["source_attempt"])
                or any(item["artifact_id"] not in report["artifacts"] for item in binding["source_manifest"])):
            raise ProjectError("project_followup_author_conflict")
        if current:
            truth = self.pending_version_truth(project, source, attempt_session=binding["source_attempt"])
            if source.status not in {"reported", "accepted"} or truth["conflict"] or truth["fallback"]:
                raise ProjectError("project_followup_source_unverified")
        return source, report

    def _followup_snapshot(self, project, binding, artifact_id):
        from .delivery import read_checked_snapshot
        matches = [a for a in project.artifacts if a.id == artifact_id]
        if len(matches) != 1:
            raise ProjectError("project_followup_artifact_missing")
        artifact = matches[0]
        base = self._followup_artifact_base(project, binding, artifact)
        try:
            data = read_checked_snapshot(artifact.path, sha256=artifact.sha256, readable_roots=(base,))
        except ValueError as exc:
            raise ProjectError("project_followup_snapshot_changed") from exc
        return artifact, data

    @staticmethod
    def _followup_artifact_base(project, binding, artifact):
        from .delivery import artifact_id_for

        path = Path(artifact.path)
        source_path = Path(artifact.source_path)
        if (artifact.project_id != project.id or artifact.task_id != binding["source_task_id"]
                or artifact.produced_by != binding["source_author"]
                or artifact.source_session_id != binding["source_attempt"]
                or artifact.source_kind != "task_attempt" or not artifact.source_turn_id
                or not path.is_absolute() or len(path.parents) < 6 or ".." in path.parts
                or not source_path.is_absolute() or ".." in source_path.parts):
            raise ProjectError("project_followup_artifact_provenance_invalid")
        base = path.parents[5]
        expected = (base / ".project-artifacts" / project.id / "deliveries" / artifact.source_turn_id
                    / hashlib.sha256(str(source_path).encode()).hexdigest() / source_path.name)
        turn = dict(project_id=project.id, member_id=binding["source_author"],
                    source_session_id=binding["source_attempt"], source_turn_id=artifact.source_turn_id)
        if (path != expected or not re.fullmatch(r"[0-9a-f]{32}", artifact.source_turn_id)
                or artifact.id != artifact_id_for(turn, str(source_path), artifact.sha256)):
            raise ProjectError("project_followup_artifact_provenance_invalid")
        return base

    def _followup_input_path(self, project, artifact):
        from ..assistant_project_review import sensitive_input
        try:
            relative = str(Path(artifact.source_path).relative_to(Path(project.workspace).expanduser().resolve()))
        except ValueError:
            try:
                # Registration base preserves sibling paths for isolated revision
                # deliveries as well as task worktrees; only the host report gets
                # an artifact-id folder when its private path is unsuitable.
                relative = str(Path(artifact.source_path).relative_to(Path(artifact.path).parents[5]))
            except (ValueError, IndexError):
                relative = ""
        if not relative or sensitive_input(relative):
            relative = artifact.id + "/" + Path(artifact.source_path).name
        return relative

    def _followup_directory(self, *parts):
        """Host-only state subtree, with every component opened without following links."""
        root = self.store.root.absolute()
        if root.resolve() != root:
            raise ProjectError("project_followup_workspace_changed")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in (".followups", *parts):
                if not isinstance(part, str) or not part or Path(part).name != part or part in {".", ".."}:
                    raise ProjectError("project_followup_workspace_invalid")
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            return root.joinpath(".followups", *parts)
        except OSError as exc:
            raise ProjectError("project_followup_workspace_changed") from exc
        finally:
            os.close(fd)

    def _supplemental_root(self, project_id, request_id):
        return self.store.root.absolute() / ".followups" / project_id / request_id / "supplemental"

    def _clear_uncommitted_followup_supplemental(self, project_id, request_id):
        """Caller holds execution_lock and proved no persisted task owns request_id.

        Only unlink regular files in this host state subtree. Every directory is
        opened relative to a no-follow descriptor; links/special files fail closed.
        User material paths are never opened or removed here.
        """
        import stat
        root = self.store.root.absolute()
        if root.resolve() != root:
            raise ProjectError("project_followup_workspace_changed")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        budget = [10000]
        def clear(directory, depth=0):
            if depth > 128:
                raise ProjectError("project_followup_freeze_cleanup_refused")
            for entry in os.listdir(directory):
                budget[0] -= 1
                if budget[0] < 0:
                    raise ProjectError("project_followup_freeze_cleanup_refused")
                mode = os.stat(entry, dir_fd=directory, follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    child = os.open(entry, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    try:
                        clear(child, depth + 1)
                    finally:
                        os.close(child)
                    os.rmdir(entry, dir_fd=directory)
                elif stat.S_ISREG(mode):
                    os.unlink(entry, dir_fd=directory)
                else:
                    raise ProjectError("project_followup_freeze_cleanup_refused")
        try:
            for part in (".followups", project_id, request_id):
                if not isinstance(part, str) or not part or Path(part).name != part or part in {".", ".."}:
                    raise ProjectError("project_followup_workspace_invalid")
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            child = os.open("supplemental", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                clear(child)
            finally:
                os.close(child)
            os.rmdir("supplemental", dir_fd=fd)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ProjectError("project_followup_freeze_cleanup_refused") from exc
        finally:
            os.close(fd)

    def _selected_source_requirements(self, project, binding, *, _seen=()):
        """Read only the reported attempt's own selection and frozen inherited rows."""
        source, _report = self._followup_source_report(project, binding)
        if source.project_id != project.id or len([t for t in project.tasks if t.id == source.id]) != 1:
            raise ProjectError("project_followup_requirements_changed")
        key = (source.id, binding["source_attempt"])
        if key in _seen or len(_seen) >= 32:
            raise ProjectError("project_followup_requirements_cycle")
        run = next(row for row in source.runs if row.get("session_id") == binding["source_attempt"])
        validate_task_supplements(source.supplements, source.id, project.id)
        ids = run.get("input_supplement_ids")
        if ids is None:
            if source.supplements:
                raise ProjectError("project_followup_requirements_missing")
            ids = []  # legacy with no quote rows; never infer every current row
        if (not isinstance(ids, list) or len(ids) > 20
                or any(not isinstance(i, str) or not re.fullmatch(r"s-[0-9a-f]{32}", i) for i in ids)
                or len(set(ids)) != len(ids)):
            raise ProjectError("project_followup_requirements_invalid")
        own = []
        for identity in ids:
            rows = [row for row in source.supplements if row["id"] == identity]
            if len(rows) != 1:
                raise ProjectError("project_followup_requirements_missing")
            own.append(rows[0])
        if ("input_supplements_sha256" in run
                and run["input_supplements_sha256"] != followup_digest(own)):
            raise ProjectError("project_followup_requirements_changed")
        inherited = run.get("source_input_requirements")
        if source.followup:
            validate_task_followup(source.followup, project_id=project.id)
            expected = source.followup.get("source_requirements")
            if expected is None:
                # An older chain may only prove empty inputs, not recover lost quotes.
                expected = self._selected_source_requirements(project, source.followup, _seen=(*_seen, key))
                if expected:
                    raise ProjectError("project_followup_requirements_missing")
                if inherited is None:
                    inherited = []
            elif inherited is None:
                raise ProjectError("project_followup_requirements_missing")
            validate_source_requirements(expected, project_id=project.id)
            if (inherited != expected or ("source_requirements" in source.followup
                    and run.get("source_input_requirements_sha256") != followup_digest(expected))):
                raise ProjectError("project_followup_requirements_changed")
        else:
            if inherited is None:
                inherited = []
            if inherited or ("source_input_requirements_sha256" in run
                    and run["source_input_requirements_sha256"] != followup_digest([])):
                raise ProjectError("project_followup_requirements_changed")
        validate_source_requirements(inherited, project_id=project.id)
        selected, by_id = [], {}
        for row in [*inherited, *own]:
            if row["id"] in by_id:
                if by_id[row["id"]] != row:
                    raise ProjectError("project_followup_requirements_conflict")
                continue  # same immutable identity and exact row, shared across carry
            by_id[row["id"]] = row
            selected.append(copy.deepcopy(row))
        validate_source_requirements(selected, project_id=project.id)
        return selected

    def _check_source_requirement_rows(self, project, rows):
        validate_source_requirements(rows, project_id=project.id)
        for row in rows:
            origins = [t for t in project.tasks if t.id == row["target_task_id"]]
            if len(origins) != 1 or origins[0].project_id != project.id:
                raise ProjectError("project_followup_requirements_changed")
            matches = [r for r in origins[0].supplements if r["id"] == row["id"]]
            if len(matches) != 1 or matches[0] != row:
                raise ProjectError("project_followup_requirements_changed")
        if rows:
            if self._source_requirement_check is None:
                raise ProjectError("project_followup_source_check_unavailable")
            self._source_requirement_check(project.id, rows)

    def read_followup_requirements(self, project, task):
        """Frozen source-version quotes, distinct from this task's own supplements."""
        binding = task.followup
        validate_task_followup(binding, project_id=project.id)
        selected = self._selected_source_requirements(project, binding)
        frozen = binding.get("source_requirements")
        if frozen is None:
            if selected:
                raise ProjectError("project_followup_requirements_missing")
            frozen = []
        elif frozen != selected or binding["source_requirements_sha256"] != followup_digest(selected):
            raise ProjectError("project_followup_requirements_changed")
        self._check_source_requirement_rows(project, frozen)
        return copy.deepcopy(frozen)

    def _selected_source_task_specs(self, project, binding):
        """Use only the selected attempt's frozen input, never current task text."""
        source, _report = self._followup_source_report(project, binding)
        run = next(row for row in source.runs if row.get("session_id") == binding["source_attempt"])
        validate_task_run_specs(run, project_id=project.id, task_id=source.id)
        inherited, complete = [], not bool(source.followup)
        if source.followup:
            validate_task_followup(source.followup, project_id=project.id)
            if "source_task_specs" in source.followup:
                inherited = source.followup["source_task_specs"]
                complete = source.followup["source_task_specs_complete"]
                if (run.get("source_input_task_specs") != inherited
                        or run.get("source_input_task_specs_sha256") != followup_digest(inherited)
                        or run.get("source_input_task_specs_complete") is not complete
                        or "input_task_spec" not in run):
                    raise ProjectError("project_followup_instructions_missing")
            else:
                # Old bindings never claimed an exact ancestor instruction input.
                complete = False
                if "source_input_task_specs" in run and (run["source_input_task_specs"]
                        or run["source_input_task_specs_complete"] is not False):
                    raise ProjectError("project_followup_instructions_changed")
        elif "source_input_task_specs" in run and (run["source_input_task_specs"]
                or run["source_input_task_specs_complete"] is not True):
            raise ProjectError("project_followup_instructions_changed")
        own = run.get("input_task_spec")
        if own is None:
            # No reconstruction of an unknown legacy attempt from today's text.
            complete = False
        rows = [*inherited, *([own] if own is not None else [])]
        validate_source_task_specs(rows, project_id=project.id)
        for row in rows:
            origins = [t for t in project.tasks if t.id == row["task_id"] and t.project_id == project.id]
            if len(origins) != 1:
                raise ProjectError("project_followup_instructions_changed")
            original_runs = [r for r in origins[0].runs if r.get("session_id") == row["attempt"]]
            if len(original_runs) != 1 or original_runs[0].get("status") != "reported":
                raise ProjectError("project_followup_instructions_changed")
            original_run = original_runs[0]
            validate_task_run_specs(original_run, project_id=project.id, task_id=row["task_id"])
            if (original_run.get("input_task_spec") != row
                    or original_run.get("input_task_spec_sha256") != followup_digest(row)):
                raise ProjectError("project_followup_instructions_changed")
        return copy.deepcopy(rows), complete

    def read_followup_task_specs(self, project, task):
        binding = task.followup
        validate_task_followup(binding, project_id=project.id)
        if "source_task_specs" not in binding:
            return [], False  # legacy direct-source compatibility, not proven history
        rows, complete = self._selected_source_task_specs(project, binding)
        if (binding["source_task_specs"] != rows
                or binding["source_task_specs_sha256"] != followup_digest(rows)
                or binding["source_task_specs_complete"] is not complete):
            raise ProjectError("project_followup_instructions_changed")
        return rows, complete

    def read_followup_inputs(self, project, task, *, reviewer_id=None):
        from ..assistant_project_review import input_manifest, open_input
        binding = task.followup
        validate_task_followup(binding)
        self._require_active(project)
        if not binding or project.assistant_origin is not None or self.store.protected(project.id):
            raise ProjectError("project_followup_assistant_denied")
        self._followup_source_report(project, binding)
        self.read_followup_requirements(project, task)
        self.read_followup_task_specs(project, task)
        self._followup_member(project, binding, task.assignee if reviewer_id is None else reviewer_id)
        data = {}
        for item in binding["source_manifest"]:
            artifact, content = self._followup_snapshot(project, binding, item["artifact_id"])
            if (len(content) != item["bytes"] or artifact.sha256 != item["sha256"]
                    or self._followup_input_path(project, artifact) != item["path"]):
                raise ProjectError("project_followup_snapshot_changed")
            data[item["path"]] = content
        supplemental = {}
        entries = binding["supplemental_manifest"]
        if entries:
            root = self._supplemental_root(project.id, binding["request_id"])
            if root.resolve() != root or input_manifest(root, [i["path"] for i in entries]) != entries:
                raise ProjectError("project_followup_supplemental_changed")
            for item in entries:
                with open_input(root, item["path"]) as stream:
                    content = stream.read(item["bytes"] + 1)
                if len(content) != item["bytes"] or hashlib.sha256(content).hexdigest() != item["sha256"]:
                    raise ProjectError("project_followup_supplemental_changed")
                supplemental[item["path"]] = content
        return data, supplemental

    def create_followup(self, project_id, source_task_id, *, kind, request_id, source_attempt,
                        source_report_sha256, artifact_ids, assignee, feedback="", supplemental_paths=(),
                        target_plan_task_id=None):
        """Queue a followup or bind a review to an untouched planned task."""
        from ..assistant_project_review import copy_inputs, input_manifest
        if (not isinstance(kind, str) or kind not in {"review", "revision"} or not isinstance(request_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", request_id)
                or not isinstance(source_attempt, str) or not source_attempt
                or not isinstance(source_report_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_report_sha256)
                or not isinstance(assignee, str) or not isinstance(feedback, str) or len(feedback) > 12000
                or (kind == "revision" and not feedback.strip())
                or not isinstance(artifact_ids, list) or not 1 <= len(artifact_ids) <= 2000
                or any(not isinstance(a, str) or not a for a in artifact_ids)
                or len(set(artifact_ids)) != len(artifact_ids)
                or not isinstance(supplemental_paths, (list, tuple)) or len(supplemental_paths) > 20
                or any(not isinstance(p, str) or not p for p in supplemental_paths)
                or (target_plan_task_id is not None and (kind != "review" or not isinstance(target_plan_task_id, str)
                    or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", target_plan_task_id)))):
            raise ProjectError("project_followup_request_invalid")
        payload = dict(kind=kind, source_task_id=source_task_id, source_attempt=source_attempt,
                       source_report_sha256=source_report_sha256, artifact_ids=sorted(artifact_ids),
                       assignee=assignee, feedback=feedback, supplemental_paths=sorted(set(supplemental_paths)))
        if target_plan_task_id is not None:
            payload["target_plan_task_id"] = target_plan_task_id
        request_sha256 = followup_digest(payload)
        # Match the runner's lock order so an original task cannot begin preparing
        # its ordinary workspace while this confirmation changes its execution mode.
        task_lock = self.store.task_run_lock(project_id, target_plan_task_id) if target_plan_task_id else nullcontext()
        with task_lock, self.store.execution_lock(project_id):
            project = self.store.get(project_id)
            self._require_active(project)
            if project.assistant_origin is not None or self.store.protected(project.id):
                raise ProjectError("project_followup_assistant_denied")
            existing = [t for t in project.tasks if t.followup.get("request_id") == request_id]
            if existing:
                if len(existing) != 1 or existing[0].followup["request_sha256"] != request_sha256:
                    raise ProjectError("project_followup_request_conflict")
                task = existing[0]
                # The exact request already created this task. Replay returns that
                # persisted result; current source files/assignee are execution gates.
                validate_task_followup(task.followup)
                return {"task": task, "idempotent": True}
            task = project.task(target_plan_task_id) if target_plan_task_id else None
            if target_plan_task_id and (task is None or task.project_id != project.id
                    or task.id == source_task_id or task.assignee != assignee
                    or not self.task_contract_editable(task)):
                raise ProjectError("project_followup_target_changed")
            source = project.task(source_task_id)
            if source is None or not source.report.get("author"):
                raise ProjectError("project_followup_source_unverified")
            author = project.agent(source.report["author"])
            if author is None:
                raise ProjectError("project_followup_author_conflict")
            binding = dict(kind=kind, request_id=request_id, request_sha256=request_sha256,
                           source_task_id=source_task_id, source_attempt=source_attempt,
                           source_author=author.id, source_author_resident_ref=author.resident_ref,
                           source_report_sha256=source_report_sha256, source_manifest=[])
            if target_plan_task_id:
                binding["target_plan_task_id"] = target_plan_task_id
            self._followup_source_report(project, binding, current=True)
            member = self._followup_member(project, binding, assignee)
            requirements = self._selected_source_requirements(project, binding)
            self._check_source_requirement_rows(project, requirements)
            binding.update(source_requirements=requirements, source_requirements_sha256=followup_digest(requirements))
            task_specs, specs_complete = self._selected_source_task_specs(project, binding)
            binding.update(source_task_specs=task_specs, source_task_specs_sha256=followup_digest(task_specs),
                           source_task_specs_complete=specs_complete)
            entries = []
            for artifact_id in sorted(artifact_ids):
                if artifact_id not in source.report.get("artifacts", []):
                    raise ProjectError("project_followup_artifact_not_in_report")
                artifact, content = self._followup_snapshot(project, binding, artifact_id)
                entries.append(dict(artifact_id=artifact_id, path=self._followup_input_path(project, artifact),
                                    bytes=len(content), sha256=artifact.sha256))
            entries.sort(key=lambda item: item["path"])
            workspace = Path(project.workspace).expanduser().resolve(strict=True)
            supplemental = input_manifest(workspace, payload["supplemental_paths"])
            supplemental.sort(key=lambda item: item["path"])
            binding.update(source_manifest=entries, source_sha256=followup_digest(entries),
                           supplemental_manifest=supplemental, supplemental_sha256=followup_digest(supplemental))
            validate_task_followup(binding)
            if supplemental:
                # No persisted followup owns this request (checked above under the
                # execution lock), so remove only its host-owned unfinished freeze.
                # A crash/material race must not permanently poison this request ID.
                self._clear_uncommitted_followup_supplemental(project.id, request_id)
                destination = self._followup_directory(project.id, request_id, "supplemental")
                try:
                    copy_inputs(workspace, destination, supplemental)
                    if input_manifest(workspace, payload["supplemental_paths"]) != supplemental:
                        raise ProjectError("project_followup_supplemental_changed")
                except BaseException:
                    self._clear_uncommitted_followup_supplemental(project.id, request_id)
                    raise
            if task is None:
                task = TaskRecord(id="t-followup-" + uuid.uuid4().hex[:12], project_id=project.id,
                                  title=("检查：" if kind == "review" else "修改：") + source.title,
                                  instructions=feedback, assignee=assignee, role_id=member.role,
                                  criteria=list(source.criteria), criteria_refs=list(source.criteria_refs),
                                  created_by="user", followup=binding)
                project.tasks.append(task)
            else:
                task.followup = binding
                if feedback.strip():
                    task.instructions = f"{task.instructions or task.title}\n\n本次版本检查要求：\n{feedback}"
                task.updated_at = time.time()
            self._emit(project, kind=MessageKind.DISPATCH, frm="user", to=assignee, body=task.title,
                       visibility=Visibility.CONCLUSION,
                       refs=dict(task_id=task.id, source_task_id=source.id, followup_kind=kind,
                                 request_id=request_id, source_attempt=source_attempt,
                                 source_report_sha256=source_report_sha256, source_sha256=binding["source_sha256"]))
            if target_plan_task_id is None:
                self.store.save(project)
            else:
                try:
                    self.store.save(project, expect_revision=project.revision)
                except ProjectError as exc:
                    if str(exc).startswith("project_revision_conflict"):
                        raise ProjectError("project_followup_target_changed") from exc
                    raise
            return {"task": task, "idempotent": False}

    def prepare_followup_execution(self, project, task, session_id):
        from ..assistant_project_review import open_output
        source, supplemental = self.read_followup_inputs(project, task)
        workspace = self._followup_directory(project.id, task.id, session_id.split("#")[-1])
        self._followup_directory(project.id, task.id, session_id.split("#")[-1], "source")
        self._followup_directory(project.id, task.id, session_id.split("#")[-1], "supplemental")
        writable = "scratch" if task.followup["kind"] == "review" else "work"
        self._followup_directory(project.id, task.id, session_id.split("#")[-1], writable)
        for folder, contents in (("source", source), ("supplemental", supplemental)):
            for relative, data in contents.items():
                with open_output(workspace / folder, relative) as stream:
                    stream.write(data)
        if writable == "work":
            for relative, data in source.items():
                with open_output(workspace / "work", relative) as stream:
                    stream.write(data)
        return str(workspace)

    def _check_followup_copy(self, project, task, session_id):
        from ..assistant_project_review import input_manifest
        root = self.store.root.absolute() / ".followups" / project.id / task.id / session_id.split("#")[-1]
        if root.resolve() != root:
            raise ProjectError("project_followup_workspace_changed")
        for key, folder in (("source_manifest", "source"), ("supplemental_manifest", "supplemental")):
            target = root / folder
            expected = [{k: item[k] for k in ("path", "bytes", "sha256")} for item in task.followup[key]]
            if (target.resolve() != target or input_manifest(target, [i["path"] for i in expected],
                                                           max_files=2000 if folder == "source" else 20) != expected):
                raise ProjectError("project_followup_snapshot_changed")
        return root

    def check_followup_execution(self, project_id, task_id, session_id, workspace):
        project = self.store.get(project_id)
        task = project.task(task_id)
        if task is None or task.status != "running" or not task.runs:
            raise ProjectError("project_followup_attempt_inactive")
        run = task.runs[-1]
        if (run.get("session_id") != session_id or session_id.split("#")[:3] != [project.id, task.assignee, task.id]
                or run.get("project_member") != task.assignee
                or run.get("employee_id", "") != project.agent(task.assignee).resident_ref):
            raise ProjectError("project_followup_attempt_changed")
        self.read_followup_inputs(project, task)
        requirements = self.read_followup_requirements(project, task)
        run_requirements = run.get("source_input_requirements")
        if "source_input_requirements" not in run and "source_requirements" not in task.followup:
            run_requirements = []  # legacy binding with proven empty inherited inputs
        if (run_requirements != requirements
                or (("source_requirements" in task.followup or "source_input_requirements_sha256" in run)
                    and run.get("source_input_requirements_sha256") != followup_digest(requirements))):
            raise ProjectError("project_followup_requirements_changed")
        specs, complete = self.read_followup_task_specs(project, task)
        validate_task_run_specs(run, project_id=project.id, task_id=task.id)
        if "source_task_specs" in task.followup:
            if (run.get("source_input_task_specs") != specs
                    or run.get("source_input_task_specs_sha256") != followup_digest(specs)
                    or run.get("source_input_task_specs_complete") is not complete
                    or "input_task_spec" not in run):
                raise ProjectError("project_followup_instructions_changed")
        if "input_task_spec" in run and (run["input_task_spec"]["title"] != task.title
                or run["input_task_spec"]["instructions"] != task.instructions):
            raise ProjectError("project_followup_instructions_changed")
        root = self._check_followup_copy(project, task, session_id)
        if str(root) != workspace:
            raise ProjectError("project_followup_workspace_changed")
        return project, task

    def _record_followup_assessment(self, project, task, attempt, assessment):
        if not task.followup or task.followup["kind"] != "review":
            raise ProjectError("project_followup_review_required")
        binding = task.followup
        reviewer_id = attempt.get("project_member", "")
        reviewer = self._followup_member(project, binding, reviewer_id)
        self.read_followup_inputs(project, task, reviewer_id=reviewer_id)
        sid = attempt.get("session_id", "")
        if (not task.runs or not any(run is attempt for run in task.runs)
                or (attempt is not task.runs[-1] and not attempt.get("review")) or attempt.get("purpose") != "review"
                or sid.split("#")[:3] != [project.id, reviewer.id, task.id] or len(sid.split("#")) != 4
                or attempt.get("employee_id", "") != reviewer.resident_ref
                or attempt.get("source_sha256") != binding["source_sha256"]
                or attempt.get("source_report_sha256") != binding["source_report_sha256"]
                or attempt.get("supplemental_sha256") != binding["supplemental_sha256"]
                or attempt.get("review_of") != binding["source_attempt"]
                or not isinstance(assessment, dict)
                or assessment.get("verdict") not in {"assessment_recorded", "needs_work", "unverified"}
                or assessment.get("accepted") is not False or assessment.get("machine_verified") is not False):
            raise ProjectError("project_followup_assessment_invalid")
        self._check_followup_copy(project, task, sid)
        existing = attempt.get("review")
        if existing:
            if (existing.get("reviewer_session") != sid or existing.get("source_sha256") != binding["source_sha256"]
                    or any(existing.get(k) != v for k, v in assessment.items())):
                raise ProjectError("project_followup_assessment_conflict")
            return False
        # Even the linked form is only an assessment; all nonempty references must
        # name this completed engine turn's host-collected successful evidence.
        evidence = assessment.get("evidence", {})
        checks = assessment.get("checks", [])
        if assessment.get("evidence_linked") and (not evidence or not checks
                or not assessment.get("source_reads")
                or any(not isinstance(c, dict) or not c.get("evidence_ids")
                       or any(key not in evidence for key in c["evidence_ids"]) for c in checks)):
            raise ProjectError("project_followup_assessment_invalid")
        source = project.task(binding["source_task_id"])
        stale = self.source_report_digest(source.report) != binding["source_report_sha256"]
        label = {"assessment_recorded": "评估已记录", "needs_work": "发现问题", "unverified": "验证不足"}[assessment["verdict"]]
        record = dict(copy.deepcopy(assessment), reviewer=reviewer.id, reviewer_name=reviewer.name,
                      reviewer_tenure=reviewer.tenure, reviewer_session=sid,
                      assignee=binding["source_author"], assignee_session=binding["source_attempt"],
                      source_task_id=source.id, review_task_id=task.id,
                      source_report_sha256=binding["source_report_sha256"], source_sha256=binding["source_sha256"],
                      supplemental_sha256=binding["supplemental_sha256"],
                      supplemental_manifest=copy.deepcopy(binding["supplemental_manifest"]),
                      independent=True, stale=stale, reason=label + "，等待你验收。",
                      criteria=list(task.criteria), artifacts=list(task.report.get("artifacts") or []),
                      at=time.time(), accepted=False, machine_verified=False)
        attempt["review"] = copy.deepcopy(record)
        task.review = copy.deepcopy(record)
        if not stale:
            history = copy.deepcopy(source.review.get("history") or [])
            if source.review:
                history.append({k: copy.deepcopy(v) for k, v in source.review.items() if k != "history"})
            source.review = dict(copy.deepcopy(record), history=history)
        self._emit(project, kind=MessageKind.REVIEW, frm=reviewer.id, to=binding["source_author"],
                   body=label + "（等待你验收）", visibility=Visibility.CONCLUSION,
                   refs=dict(task_id=source.id, review_task_id=task.id, reviewer_session=sid,
                             source_sha256=binding["source_sha256"], source_report_sha256=binding["source_report_sha256"]))
        return True

    def _invalidate_followup_reviews(self, project, source):
        digest = self.source_report_digest(source.report)
        for task in project.tasks:
            if task.followup.get("source_task_id") != source.id:
                continue
            for run in task.runs:
                record = run.get("review")
                if record:
                    record["stale"] = record.get("source_report_sha256") != digest
            if task.review:
                task.review["stale"] = task.review.get("source_report_sha256") != digest
        if source.review.get("source_report_sha256"):
            source.review["stale"] = source.review["source_report_sha256"] != digest

    # ── 派单 / 汇报 / 复查 ────────────────────────────────────────────────
    def dispatch(
        self,
        project_id: str,
        *,
        frm: str,
        to: str,
        title: str,
        instructions: str = "",
        criteria: Sequence[str] = (),
        criteria_refs: Sequence[str] = (),
        role_origin: Optional[dict[str, Any]] = None,
        parallel_group: str = "",
        announce: bool = True,
    ) -> dict[str, Any]:
        """派单。派单本身**不检查判据**（判据在"标完成"那一步才有牙），但会提示。

        ``role_origin``（D1，可选）：这个岗位**从哪来**（岗位包 id / 版本 / 清单摘要）。
        只有岗位来自包时才写进事件 ``refs``——不传时事件流逐字与既有行为相同。

        ``parallel_group``（F-16 ③，可选）：**可并行组**——同一组里的活互不挡住（一波并行），
        这一波等它前面的活、它后面的活等这一波收口。**不传＝空串＝今天的行为逐字不变**。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        if not AGENT_ID_RE.match(to or ""):
            raise ProjectError(f"接单人 id 不合法: {to!r}")
        assignee = project.agent(to)
        if assignee is None or assignee.archived:
            raise ProjectError(f"接单的成员不存在或已归档: {to!r}")
        if assignee.tenure != Tenure.PROJECT.value:
            # 常驻员工不直接挂在项目上——它在项目里的身份是分身（resident_ref）。
            raise ProjectError(
                f"{to!r} 是常驻员工；请派给它在项目里的分身（resident_ref={to}）"
            )
        task = TaskRecord(
            id=(project.assistant_origin.task_id if project.assistant_origin is not None
                else f"t-{int(time.time() * 1000):x}-{len(project.tasks) + 1}"),
            project_id=project.id,
            title=title,
            instructions=instructions,
            assignee=to,
            role_id=assignee.role,
            criteria=[str(c) for c in criteria],
            criteria_refs=[str(c) for c in criteria_refs],
            parallel_group=str(parallel_group or ""),
            created_by=frm,
            assistant_request_id=(project.assistant_origin.request_id if project.assistant_origin else ""),
        )
        project.tasks.append(task)
        refs: dict[str, Any] = {
            "task_id": task.id,
            "criteria": task.criteria,
            "criteria_refs": task.criteria_refs,
        }
        if role_origin:
            refs["role_origin"] = dict(role_origin)
        if announce:
            self._emit(project, kind=MessageKind.DISPATCH, frm=frm, to=to, body=title,
                       visibility=Visibility.CONCLUSION, refs=refs)
        self.store.save(project)
        return {
            "task": task,
            "criteria_missing": not task.criteria,
        }

    def report(
        self,
        project_id: str,
        task_id: str,
        *,
        agent_id: str,
        summary: str,
        detail: str = "",
        artifacts: Sequence[dict[str, Any]] = (),
        evidence: Optional[dict[str, Any]] = None,
        followup_assessment: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """汇报。**过程细节默认只有当事人 + 负责人可见**（R25③ 选项①）。"""

        project = self.store.get(project_id)
        self._require_active(project)
        task = project.task(task_id)
        if task is None:
            raise ProjectError(f"任务不存在: {task_id}")
        if task.assignee != agent_id:
            raise ProjectError(f"只有接单的人能汇报：任务属于 {task.assignee!r}，不是 {agent_id!r}")
        if task.status in {TaskStatus.ACCEPTED.value}:
            raise ProjectError("任务已验收，不能再汇报（要改就开新任务）")

        recorded: list[Artifact] = []
        for spec in artifacts:
            artifact = self._record_artifact(project, task, spec, produced_by=agent_id)
            recorded.append(artifact)

        task.status = TaskStatus.REPORTED.value
        if task.runs and task.runs[-1].get("status") == "running":
            task.runs[-1].update(status="reported", ended_at=time.time())
        # **第 04 线 · 改稿归属**：这一版**是谁写的、属于哪一次尝试**必须落在报告自己身上。
        # 只看 `task.assignee` 反推会把"转派之后的接单人"当成"作者"；被取代的旧版也要留下
        # 逐字坐标（摘要/正文/产物/作者/尝试），否则"保留旧版"只剩产物字节、报告本身没了。
        previous = dict(task.report or {})
        supersedes = list(previous.get("supersedes") or [])
        if previous.get("summary") or previous.get("detail") or previous.get("artifacts"):
            supersedes.append(self.report_version(previous))
        attempt_session = self._attempt_session_for(project, task)
        task.report = {
            "summary": summary,
            "detail": detail,
            "artifacts": [a.id for a in recorded],
            # 汇报里可以带**可复算的读数**（例如 duration_minutes）——判据库直接吃它。
            "evidence": dict(evidence or {}),
            "at": time.time(),
            "author": agent_id,
            "attempt": attempt_session,
            "supersedes": supersedes,
        }
        task.updated_at = time.time()
        self._emit(
            project,
            kind=MessageKind.REPORT,
            frm=agent_id,
            to=task.created_by or project.coordinator_agent_id,
            body=summary,
            visibility=Visibility.PROCESS,
            refs={"task_id": task.id, "artifacts": [a.id for a in recorded],
                  "author": agent_id, "attempt": attempt_session,
                  "supersedes": len(supersedes)},
        )
        self._invalidate_followup_reviews(project, task)
        if task.followup.get("kind") == "review":
            self._record_followup_assessment(project, task, task.runs[-1], followup_assessment)
        self.store.save(project)
        self._notify_artifacts(project, recorded)
        return {"task": task, "artifacts": recorded}

    # ── 「这一版是谁写的」——按证据算，不按接单人反推（第 04 线） ────────────
    @staticmethod
    def report_version(report: dict[str, Any]) -> dict[str, Any]:
        """一份报告的**版本视图**（进 ``supersedes`` 的那份）：摘要、正文、产物、作者、尝试。

        只取"这一版是什么"的字段，**不带嵌套的 ``supersedes``**——历史是平铺的版本表，
        不是越滚越深的树。
        """
        raw = dict(report or {})
        return {
            "summary": str(raw.get("summary") or ""),
            "detail": str(raw.get("detail") or ""),
            "artifacts": [str(a) for a in (raw.get("artifacts") or [])],
            "evidence": dict(raw.get("evidence") or {}),
            "at": float(raw.get("at") or 0.0),
            "author": str(raw.get("author") or ""),
            "attempt": str(raw.get("attempt") or ""),
        }

    @staticmethod
    def _attempt_session_for(project: Project, task: TaskRecord) -> str:
        """这件**这一次尝试**的会话坐标（``项目#成员#任务#随机``）；没有就不编。"""
        if not task.runs:
            return ""
        last = task.runs[-1] if isinstance(task.runs[-1], dict) else {}
        candidate = str(last.get("session_id") or "")
        parts = candidate.split("#")
        if len(parts) == 4 and parts[0] == project.id and parts[2] == task.id:
            return candidate
        return ""

    def _report_event_author(self, project: Project, task: TaskRecord) -> str:
        """最近一条**成果汇报**事件是谁发的（执行失败/中断那条不算一版成果）。"""
        for message in reversed(project.messages):
            if message.kind != MessageKind.REPORT.value:
                continue
            refs = message.refs or {}
            if str(refs.get("task_id") or "") != task.id:
                continue
            if refs.get("execution"):
                continue
            return str(message.frm or "")
        return ""

    def pending_version_truth(self, project: Project, task: TaskRecord, *,
                              attempt_session: str = "") -> dict[str, Any]:
        """**待审那一版是谁写的、属于哪一次尝试**——三处证据，都不看 ``assignee``。

        * 最近一条成果汇报事件的 ``frm``；
        * 当前尝试 ``runs[-1]`` 的会话坐标与 ``project_member``；
        * 当前报告 ``artifacts`` 指向的产物记录上的 ``produced_by``。

        外加报告自己写的 ``author`` / ``attempt``（新写入的报告都带）。**证据互相冲突**时
        ``conflict=True``：宁可说"证明不了独立"，也不许默认成现在的接单人。

        ``attempt_session``：调用方**点名**"待审那一版的尝试坐标"时用它，**不再读** ``runs[-1]``
        ——复查运行进行中 / 失败时，``runs[-1]`` 是**复查**那次尝试（成员是复查人，不是作者），
        拿它当作者证据会把作者与复查人算成互相冲突。失败面（``manager._note_project_task_failure``）
        从 ``runs[-1]["review_of"]`` 把那个坐标递进来。
        """
        evidence: list[dict[str, str]] = []
        report = dict(task.report or {})
        declared_author = str(report.get("author") or "")
        if declared_author:
            evidence.append({"source": "report_field", "member": declared_author})
        event_author = self._report_event_author(project, task)
        if event_author:
            evidence.append({"source": "report_event", "member": event_author})
        attempt_member = ""
        last_run = task.runs[-1] if task.runs and isinstance(task.runs[-1], dict) else {}
        attempt_session = str(attempt_session or "") or self._attempt_session_for(project, task)
        if attempt_session:
            parts = attempt_session.split("#")
            if len(parts) == 4:
                attempt_member = parts[1]
        elif str(last_run.get("project_member") or ""):
            attempt_member = str(last_run["project_member"])
        if attempt_member:
            evidence.append({"source": "attempt", "member": attempt_member})
        for artifact_id in report.get("artifacts") or []:
            artifact = next((a for a in project.artifacts if a.id == str(artifact_id)), None)
            if artifact is not None and artifact.produced_by:
                evidence.append({"source": "artifact", "member": str(artifact.produced_by)})
        members: list[str] = []
        for row in evidence:
            if row["member"] not in members:
                members.append(row["member"])
        fallback = not members
        author = str(report.get("author") or "") or (members[0] if members else "")
        if not author:
            # 老记录（没有作者证据）：退回现在的接单人——这一支**不会**放宽自审，
            # 因为"复查人不能是接单人"本来就在前面拦着。跨员工转派时由调用方另行 fail closed。
            author = str(task.assignee or "")
        return {
            "author": author,
            "attempt": attempt_session,
            "members": members,
            "evidence": evidence,
            "conflict": len(members) > 1,
            "fallback": fallback,
        }

    def _registered_followup_delivery(self, project, turn):
        """Historical replay authority comes from one reported run + all registered artifacts.

        This narrow exception never admits an unregistered/new execution and does
        not reinterpret a delivery's author as the task's later current assignee.
        """
        task = project.task(turn.get("task_id", ""))
        runs = [r for r in (task.runs if task else []) if r.get("session_id") == turn.get("source_session_id")]
        specs = turn.get("prepared_files")
        member = project.agent(turn.get("member_id", ""))
        if (turn.get("source_kind") != "task_attempt" or task is None or task.followup.get("kind") != "review"
                or len(runs) != 1 or runs[0].get("status") != "reported" or runs[0].get("purpose") != "review"
                or member is None or runs[0].get("project_member") != member.id
                or runs[0].get("employee_id", "") != member.resident_ref
                or turn.get("source_session_id", "").split("#")[:3] != [project.id, member.id, task.id]
                or len(turn.get("source_session_id", "").split("#")) != 4
                or runs[0].get("source_sha256") != task.followup["source_sha256"]
                or runs[0].get("review_of") != task.followup["source_attempt"]
                or (runs[0] is not task.runs[-1] and not runs[0].get("review"))
                or not isinstance(specs, list) or not specs):
            return False
        ids = set()
        for spec in specs:
            if not isinstance(spec, dict) or spec.get("artifact_id") in ids:
                return False
            ids.add(spec.get("artifact_id"))
            matches = [a for a in project.artifacts if a.id == spec.get("artifact_id")]
            if len(matches) != 1:
                return False
            artifact = matches[0]
            if (artifact.project_id != project.id or artifact.task_id != task.id
                    or artifact.produced_by != member.id or artifact.source_session_id != turn["source_session_id"]
                    or artifact.source_turn_id != turn.get("source_turn_id") or artifact.source_kind != "task_attempt"
                    or any(getattr(artifact, key) != spec.get(key) for key in ("path", "source_path", "sha256", "kind"))):
                return False
        versions = [task.report, *(task.report.get("supersedes") or [])]
        reports = [row for row in versions if row.get("author") == member.id
                   and row.get("attempt") == turn["source_session_id"]
                   and row.get("evidence", {}).get("source_turn_id") == turn.get("source_turn_id")
                   and set(row.get("artifacts", [])) == ids and len(row.get("artifacts", [])) == len(ids)]
        return len(reports) == 1

    def followup_review_correction(self, project: Project, task: TaskRecord, load_session: Callable) -> dict | None:
        """Read both reports from the exact registered followup without rewriting old records."""
        binding, review, report = task.followup, task.review, task.report
        if (project.assistant_origin is not None or binding.get("kind") != "review"
                or review.get("evidence_linked") is not True or review.get("independent") is not True):
            return None
        sid = report.get("attempt")
        evidence = report.get("evidence")
        turn_id = evidence.get("source_turn_id") if isinstance(evidence, dict) else None
        if (not isinstance(sid, str) or sid != review.get("reviewer_session")
                or not isinstance(turn_id, str) or not re.fullmatch(r"[a-f0-9]{32}", turn_id)
                or evidence.get("session_id") != sid or report.get("author") != review.get("reviewer")
                or review.get("review_task_id") != task.id or review.get("assignee_session") != binding.get("source_attempt")
                or any(review.get(key) != binding.get(key) for key in
                       ("source_task_id", "source_sha256", "source_report_sha256", "supplemental_sha256"))):
            return None
        runs = [run for run in task.runs if run.get("session_id") == sid]
        if (len(runs) != 1 or runs[0].get("review") != review
                or any(runs[0].get(key) != binding.get(key) for key in ("source_report_sha256", "supplemental_sha256"))):
            return None
        try:
            session = load_session(sid)
        except (OSError, ValueError):
            return None  # Keep the registered report readable if the original conversation is unavailable.
        if (session is None or session.session_id != sid or session.assistant_id
                or session.employee_id != runs[0].get("employee_id", "")):
            return None
        turns = [turn for message in session.messages if message.get("role") == "user"
                 and isinstance(turn := message.get("_project_delivery"), dict) and turn.get("source_turn_id") == turn_id]
        if len(turns) != 1:
            return None
        turn = turns[0]
        if (turn.get("terminal_status") != "completed" or turn.get("state") not in {"prepared", "registered"}
                or turn.get("source_session_id") != sid or turn.get("project_id") != project.id
                or turn.get("task_id") != task.id or turn.get("member_id") != report.get("author")
                or not self._registered_followup_delivery(project, turn)):
            return None
        checkpoint = turn.get("task_report")
        corrected = checkpoint.get("followup_assessment") if isinstance(checkpoint, dict) else None
        initial, detail = turn.get("raw_final_text"), report.get("detail")
        if (not isinstance(initial, str) or not initial.strip() or initial == detail or not isinstance(detail, str)
                or not isinstance(corrected, dict) or not isinstance(corrected.get("checks"), list)
                or detail != checkpoint.get("detail") or detail != corrected.get("detail")
                or any(review.get(key) != value for key, value in corrected.items())):
            return None
        from ..assistant_project_review import review_correction_scope

        return review_correction_scope(initial, corrected, task.criteria)

    def commit_delivery(self, *, turn: dict,
                        source_check: Callable[[Project, dict], None]) -> dict:
        """Commit a durable host-prepared turn, under one short project lock.

        No engine work happens here. The caller retains the member claim and must
        persist the prepared manifest before entering; source_check revalidates its
        real session/binding/workspace against the freshly loaded project.
        """
        from .delivery import DeliveryError, artifact_id_for, checked_digest, read_checked_snapshot, validate_turn

        failed = {"status": "registration_failed", "artifact_ids": [],
                  "audit_status": "not_applicable", "failure_code": ""}
        try:
            validate_turn(turn)
            if turn.get("state") not in {"prepared", "registration_failed", "registered"}:
                raise DeliveryError("delivery_not_prepared")
            specs = turn.get("prepared_files")
            if not isinstance(specs, list) or not specs:
                raise DeliveryError("delivery_not_prepared")
            with self.store.execution_lock(turn["project_id"]):
                if self.store.protected(turn["project_id"]):
                    raise DeliveryError("delivery_protected_project")
                project = self.store.get(turn["project_id"])
                self._require_active(project)
                member = project.agent(turn["member_id"])
                if (member is None or member.archived or not any(
                        a.agent_id == member.id and a.status == AssignmentStatus.ACTIVE.value
                        for a in project.assignments)):
                    raise DeliveryError("delivery_member_unavailable")
                source_check(project, turn)
                task = project.task(turn["task_id"]) if turn["task_id"] else None
                attempt = None
                if turn["source_kind"] == "task_attempt":
                    matches = [run for run in task.runs if run.get("session_id") == turn["source_session_id"]] if task else []
                    if (not task or len(matches) != 1
                            or (task.assignee != member.id and not self._registered_followup_delivery(project, turn))):
                        raise DeliveryError("delivery_task_mismatch")
                    attempt = matches[0]
                elif turn.get("task_report") is not None:
                    raise DeliveryError("delivery_task_report_invalid")

                artifacts, bases, ids, reports = [], set(), set(), []
                for spec in specs:
                    if not isinstance(spec, dict):
                        raise DeliveryError("delivery_manifest_invalid")
                    if any(not isinstance(spec.get(k), str) or not spec[k]
                           for k in ("path", "source_path", "artifact_id", "sha256", "kind")):
                        raise DeliveryError("delivery_manifest_invalid")
                    source, snapshot = Path(spec["source_path"]), Path(spec["path"])
                    if (not source.is_absolute() or ".." in source.parts or not snapshot.is_absolute()
                            or ".." in snapshot.parts or len(snapshot.parents) < 6):
                        raise DeliveryError("delivery_manifest_invalid")
                    base = snapshot.parents[5]
                    expected = (base / ".project-artifacts" / project.id / "deliveries" / turn["source_turn_id"]
                                / hashlib.sha256(str(source).encode("utf-8")).hexdigest() / source.name)
                    digest = checked_digest(spec["sha256"])
                    if (snapshot != expected or spec["sha256"] != digest
                            or spec["artifact_id"] != artifact_id_for(turn, str(source), digest)
                            or spec["artifact_id"] in ids
                            or type(spec.get("size_bytes")) is not int or spec["size_bytes"] < 0):
                        raise DeliveryError("delivery_manifest_invalid")
                    kind, step = spec.get("evidence_kind"), spec.get("write_step")
                    if kind == "execution_report" and step is None and task is not None:
                        reports.append(spec)
                    elif (kind not in {"engine_write", "shell_write"} or type(step) is not int
                          or not turn["start_write_step"] < step <= turn["end_write_step"]):
                        raise DeliveryError("delivery_manifest_invalid")
                    read_checked_snapshot(snapshot, sha256=digest, size_bytes=spec["size_bytes"], readable_roots=(base,))
                    bases.add(str(base))
                    ids.add(spec["artifact_id"])
                    artifacts.append(Artifact(
                        id=spec["artifact_id"], project_id=project.id, path=str(snapshot), kind=spec["kind"],
                        sha256=digest, task_id=turn["task_id"], produced_by=member.id,
                        source_session_id=turn["source_session_id"], source_turn_id=turn["source_turn_id"],
                        source_kind=turn["source_kind"], source_path=str(source)))
                if len(bases) != 1:
                    raise DeliveryError("delivery_manifest_invalid")
                report = turn.get("task_report")
                if task is not None:
                    if (len(reports) != 1 or not isinstance(report, dict)
                            or not isinstance(report.get("summary"), str) or not isinstance(report.get("detail"), str)
                            or not isinstance(report.get("evidence"), dict) or not isinstance(report.get("artifact"), dict)
                            or report["artifact"].get("path") != reports[0]["source_path"]
                            or report["artifact"].get("sha256") != reports[0]["sha256"]
                            or report["artifact"].get("kind") != "text/markdown"):
                        raise DeliveryError("delivery_task_report_invalid")
                elif reports:
                    raise DeliveryError("delivery_task_report_invalid")

                def existing_state(current: Project) -> str:
                    found = [a for a in current.artifacts if a.id in ids]
                    if not found:
                        return "absent"
                    if len(found) != len(artifacts):
                        return "conflict"
                    by_id = {a.id: a for a in found}
                    for wanted in artifacts:
                        actual = by_id.get(wanted.id)
                        if actual is None or any(getattr(actual, k) != v for k, v in wanted.to_dict().items() if k != "created_at"):
                            return "conflict"
                    return "present"

                state = existing_state(project)
                if state == "conflict":
                    raise DeliveryError("delivery_registration_conflict")
                storage_complete = True
                if state == "absent":
                    if task is not None and (attempt is not task.runs[-1]
                            or task.status not in {TaskStatus.RUNNING.value, TaskStatus.INTERRUPTED.value}
                            or attempt.get("status") not in {"running", "completed", "interrupted", "error"}):
                        # A saved prepared turn can recover its failed finalizer, but
                        # cannot replace a report after a newer attempt or review.
                        raise DeliveryError("delivery_task_superseded")
                    revision = project.revision
                    project.artifacts.extend(artifacts)
                    if task is not None:
                        now = time.time()
                        # **第 04 线 · 改稿归属（同一写集内的最小改动）**：交付链这一版也要写清
                        # "谁写的 / 哪一次尝试 / 它取代了哪一版"。这里**只加报告的版本坐标**——
                        # 交付的持久化、来源校验与链语义一行不动；判定该由父整合的话可直接摘除这四行。
                        previous_report = dict(task.report or {})
                        superseded = list(previous_report.get("supersedes") or [])
                        if previous_report.get("summary") or previous_report.get("detail"):
                            superseded.append(self.report_version(previous_report))
                        task.status = TaskStatus.REPORTED.value
                        task.updated_at = now
                        task.report = {"summary": report["summary"], "detail": report["detail"],
                                       "artifacts": [a.id for a in artifacts], "at": now,
                                       "evidence": dict(report["evidence"], session_id=turn["source_session_id"],
                                                        project_member=member.id, source_turn_id=turn["source_turn_id"]),
                                       "author": member.id,
                                       "attempt": turn["source_session_id"],
                                       "supersedes": superseded}
                        attempt.update(status="reported", ended_at=now, artifact=reports[0]["source_path"])
                        self._emit(project, kind=MessageKind.REPORT, frm=member.id,
                                   to=task.created_by or project.coordinator_agent_id, body=report["summary"],
                                   visibility=Visibility.PROCESS, refs={"task_id": task.id, "artifacts": [a.id for a in artifacts]})
                    if task is not None:
                        self._invalidate_followup_reviews(project, task)
                        if task.followup.get("kind") == "review":
                            self._record_followup_assessment(project, task, attempt, report.get("followup_assessment"))
                    try:
                        self.store.save(project, expect_revision=revision)
                    except Exception:
                        # The project JSON is committed before its index. Re-read
                        # the source of truth rather than equating every raise to rollback.
                        recovered = self.store.get(project.id)
                        persisted = existing_state(recovered)
                        if (persisted == "present" and task is not None and task.followup.get("kind") == "review"
                                and not next((r.get("review") for r in recovered.task(task.id).runs
                                              if r.get("session_id") == turn["source_session_id"]), None)):
                            persisted = "conflict"
                        if persisted != "present":
                            raise DeliveryError("delivery_registration_conflict" if persisted == "conflict" else "delivery_save_failed")
                        project, storage_complete = recovered, False
                else:
                    if task is not None and task.followup.get("kind") == "review":
                        revision = project.revision
                        repaired = self._record_followup_assessment(project, task, attempt, report.get("followup_assessment"))
                        if repaired:
                            self.store.save(project, expect_revision=revision)
                    # Retry after JSON succeeded but index/sidecar did not. No report,
                    # message or task mutation is replayed, and no model is invoked.
                    try:
                        self.store._rewrite_index()
                    except Exception:
                        storage_complete = False
                notification_complete = self._notify_artifacts(project, artifacts)
                from .artifact_chain import chain_path_for, contains_record
                audit_complete = storage_complete and notification_complete
                for artifact in artifacts:
                    try:
                        audit_complete = contains_record(
                            chain_path_for(self.store.root, project.id), project_id=project.id,
                            task_id=artifact.task_id, artifact_id=artifact.id,
                            artifact_path=artifact.path, sha256=artifact.sha256) and audit_complete
                    except Exception:
                        audit_complete = False
                return {"status": "registered", "artifact_ids": [a.id for a in artifacts],
                        "audit_status": "complete" if audit_complete else "incomplete",
                        "failure_code": "" if audit_complete else "delivery_audit_incomplete"}
        except DeliveryError as exc:
            return dict(failed, failure_code=exc.code)
        except Exception:
            return dict(failed, failure_code="delivery_registration_failed")

    def review(
        self,
        project_id: str,
        task_id: str,
        *,
        reviewer: str,
        verdict: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """复查 —— **修的人不是唯一检查者**（R18③），且**复查人是另一个会话/员工**（B4 第 3 条）。

        三道**会拒**的闸门：
        ① 复查人不能是干活的人（自己批自己无效）；
        ② **没有判据的任务不许标完成**——``accept`` 在 ``criteria`` 为空时被直接拒绝，
           理由写进返回里，不是静默失败；
        ③ **跨会话**：同一个常驻员工的两个分身也不算"另一个人"——那还是自审
           （R22 §11.4「分身之间不共享中间态」，自己的分身替自己签字就是自审的变体）。

        通过后，复查记录里留下**可核的留痕**：复查人是谁（id / 名字 / 任期）、
        复查人的上下文载体坐标（``reviewer_session``）、干活的人的坐标（``assignee_session``），
        以及 ``independent=True``。这三条一起构成"这次收活是另一个机制复验的"证据。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        task = project.task(task_id)
        if task is None:
            raise ProjectError(f"任务不存在: {task_id}")
        if verdict not in {"accept", "reject"}:
            raise ProjectError(f"未知复查结论: {verdict!r}（accept | reject）")
        if reviewer == task.assignee:
            raise ProjectError(
                "复查人不能是干活的人——修的人不是唯一检查者（R18③）"
            )
        reviewer_agent = project.agent(reviewer)
        if reviewer_agent is None:
            raise ProjectError(f"复查人不是本项目成员: {reviewer!r}")
        assignee_agent = project.agent(task.assignee)
        if (
            reviewer_agent.resident_ref
            and assignee_agent is not None
            and reviewer_agent.resident_ref == assignee_agent.resident_ref
        ):
            raise ProjectError(
                "复查人要来自**另一个员工**：同一个常驻员工的两个分身不能互相复查"
                "（自审不算——R18③ / §11.4 分身不共享中间态）"
            )
        if task.status != TaskStatus.REPORTED.value:
            raise ProjectError(f"任务还没汇报，不能复查（当前 {task.status}）")
        if verdict == "accept" and not task.criteria:
            raise ProjectError(
                "没有判据的任务不许标完成——先补 criteria"
                "（判据是「能不能自动收活」的分水岭）"
            )

        # ── 第 04 线：**转派改变不了作者** ────────────────────────────────────
        # `assignee` 是"现在谁接的活"；上面那道闸门只比它，于是"甲写完 → 用户交给乙 →
        # 乙还没动手 → 甲再来自审"就能把作者的自审签成 independent=True。这里按**待审
        # 那一版的实际作者**（报告事件 / 尝试坐标 / 产物 produced_by）再判一次，并把复查
        # 记录绑到那个作者与那一次尝试上，而不是绑到现在的接单人。
        truth = self.pending_version_truth(project, task)
        if truth["conflict"]:
            raise ProjectError(
                "这次复查**无法证明独立**：这件任务的作者证据互相冲突（"
                + "、".join(truth["members"])
                + "）——先核对待审报告的实际作者与那次尝试，再复查"
            )
        if truth["fallback"] and task.id in self.task_handoffs(project):
            raise ProjectError(
                "这件任务**转派过**，但记录里找不到待审那一版的作者证据——"
                "无法证明这次复查独立（不许把作者默认成现在的接单人）"
            )
        author_id = str(truth["author"] or task.assignee or "")
        author_agent = project.agent(author_id) if author_id else None
        if author_id and reviewer == author_id:
            raise ProjectError(
                f"复查人不能是这一版的**作者**：{author_id!r} 写了待审的报告——"
                "转派改变接单人，不改变作者；请换一个没写过这一版的人复查"
            )
        if (
            author_id != task.assignee
            and reviewer_agent.resident_ref
            and author_agent is not None
            and reviewer_agent.resident_ref == author_agent.resident_ref
        ):
            raise ProjectError(
                "复查人要来自**另一个员工**：同一个常驻员工的两个分身不能互相复查"
                "（待审那一版的作者也是同一个常驻员工——R18③ / §11.4）"
            )

        reviewer_session = session_ref(project.id, reviewer)
        # 有真实尝试坐标时绑到那一次尝试（"归到正确员工**与尝试**"）；没有就退回成员坐标，
        # 既有的会话留痕形状逐字不变。
        assignee_session = (
            truth["attempt"] if truth["attempt"] else session_ref(project.id, author_id or task.assignee)
        )
        task.status = (
            TaskStatus.ACCEPTED.value if verdict == "accept" else TaskStatus.REJECTED.value
        )
        task.review = {
            "reviewer": reviewer,
            "reviewer_name": reviewer_agent.name,
            "reviewer_tenure": reviewer_agent.tenure,
            "reviewer_session": reviewer_session,
            # `assignee` = **待审那一版的作者**（"干活的人"）。转派之后它与 `current_assignee`
            # 可能不是同一个人——两件事分开写，不互相顶替。
            "assignee": author_id,
            "assignee_session": assignee_session,
            "author": author_id,
            "author_evidence": [row["source"] for row in truth["evidence"]],
            "review_of": truth["attempt"] or "",
            "current_assignee": str(task.assignee or ""),
            # 判据打到这类动作上：只有"另一个会话/员工"复查过的记录才会被写下来，
            # 所以写下来的记录**恒为独立**。契约门会逐条核这个形状（scripts/check_project_contract.py）。
            "independent": True,
            "verdict": verdict,
            "reason": reason,
            "at": time.time(),
            "criteria": list(task.criteria),
        }
        # **第 163 件 · 失败分类进产品（能力主攻表第 7 条）**：**打回**是一次"没收成" ——
        # 给它一格**机器可读**的失败分类（甲 环境/判据侧／乙 没落产物／丙 产物齐但判错／未归类），
        # **一条只进一格**，判据与兜底见 `coworker/projects/failure_classes.py`。
        # **通过（accept）不是失败 ⇒ 不写这一格。** ⛔ 这里只记账，**不改任何卡面文案**（界面冻结）。
        if verdict != "accept":
            task.review["failure"] = self._classify_task_failure(project, task, reason=reason)
        task.updated_at = time.time()
        self._emit(
            project,
            kind=MessageKind.REVIEW,
            frm=reviewer,
            to=task.assignee,
            body=f"{verdict}: {reason}".strip(": "),
            visibility=Visibility.CONCLUSION,
            refs={
                "task_id": task.id,
                "verdict": verdict,
                "independent": True,
                "reviewer_session": reviewer_session,
                "assignee_session": assignee_session,
                "author": author_id,
                "review_of": truth["attempt"] or "",
                # **审计面**：把失败分类带进事件 refs（机器可读的留痕；⛔ 不改 body 那句人话）。
                **({"failure_class": task.review["failure"]["class"]} if verdict != "accept" else {}),
            },
        )
        if verdict == "accept":
            project.checkpoints.append(
                self._checkpoint(project, "task-accepted", f"{task.title} 通过复查")
            )
        self.store.save(project)
        return {"task": task, "accepted": verdict == "accept"}

    def _classify_task_failure(self, project, task, *, reason: str = "") -> dict[str, Any]:
        """**第 163 件**：把一次"没收成"按**三格 ＋ 兜底**归一 —— **只归一格**，不靠猜。

        原料**只有两样**（都在产品侧、可复算）：

        * **产物**：`criteria.collect_evidence(project, task)` 的行（`exists`／`bytes`）；
        * **判据**：`criteria.evaluate(task.criteria_refs, evidence)` 的 pass/fail。

        **判据侧没跑起来**（没有可机检判据 / 求值抛错 / 证据收不上来）⇒ 记 `evaluation_error` ⇒ **甲**；
        否则交给 `failure_classes.classify_failure`（秩序：甲 → 乙 → 丙 → 未归类）。
        **⛔ 任何一支都不许抛**：分类失败是记账问题，**不许弄坏复查本身**（兜底⇒未归类）。
        """

        from . import criteria as criteria_lib
        from .failure_classes import UNCLASSIFIED, classify_failure

        artifacts: list[dict[str, Any]] = []
        evaluation: dict[str, Any] | None = None
        evaluation_error = ""
        try:
            evidence = criteria_lib.collect_evidence(project, task)
            artifacts = list(evidence.get("artifacts") or [])
        except Exception as exc:  # noqa: BLE001 — 证据收不上来＝判据侧没跑起来
            evaluation_error = f"{type(exc).__name__}: {exc}"
        if not evaluation_error:
            try:
                evaluation = criteria_lib.evaluate(list(task.criteria_refs), evidence)
            except Exception as exc:  # noqa: BLE001 — 没有可机检判据 / 求值错，都算判据侧没跑起来
                evaluation_error = f"{type(exc).__name__}: {exc}"
        try:
            return classify_failure(artifacts=artifacts, evaluation=evaluation,
                                    evaluation_error=evaluation_error, reason=reason)
        except Exception as exc:  # noqa: BLE001 — 分类器本身出错也不许弄坏复查
            return {"class": UNCLASSIFIED, "label": "未归类",
                    "why": f"分类器出错：{type(exc).__name__}: {exc}", "failed_criteria": [],
                    "artifacts_total": len(artifacts), "artifacts_landed": 0,
                    "evaluation_ran": False}

    def record_assistant_review(self, project_id, task_id, *, reviewer, assessment, artifacts=()):
        """Record a real review attempt without converting it to Owner acceptance."""
        project = self.store.get(project_id)
        self._require_active(project)
        task = project.task(task_id)
        if (project.assistant_origin is None or task is None or task.status != "running"
                or reviewer != project.assistant_review_member or reviewer == task.assignee
                or not task.runs or task.runs[-1].get("purpose") != "review"
                or task.runs[-1]["session_id"].split("#")[1] != reviewer):
            raise ProjectError("assistant_project_review_attempt_required")
        attempt = task.runs[-1]
        recorded = [self._record_artifact(project, task, spec, produced_by=reviewer) for spec in artifacts]
        reviewer_agent = project.agent(reviewer)
        label = {"assessment_recorded": "评估已记录", "needs_work": "发现问题", "unverified": "验证不足"}[assessment["verdict"]]
        # WF-21: a refused link must say which evidence class is missing; "独立验证不足" alone gave
        # the user nothing to act on.
        link_help = str(assessment.get("link_reason_text") or "")
        reason = (f"独立{label}：{link_help}" if link_help
                  else f"独立{label}，待核查证据与用户验收。")
        record = dict(assessment, reviewer=reviewer, reviewer_name=reviewer_agent.name,
                      reviewer_tenure=reviewer_agent.tenure, reviewer_session=attempt["session_id"],
                      assignee=task.assignee, assignee_session=attempt["review_of"],
                      source_sha256=attempt["source_sha256"], independent=True, stale=False,
                      reason=reason, criteria=list(task.criteria),
                      artifacts=[a.id for a in recorded], at=time.time(), accepted=False)
        task.review = record
        task.status = "reported"
        task.updated_at = time.time()
        attempt.update(status="reported", ended_at=time.time(), review=copy.deepcopy(record))
        findings = [str(item)[:500] for item in record.get("findings", [])[:5] if isinstance(item, str)]
        summary = "\n".join([reason, *findings])
        refs = {"task_id": task.id, "review_of": attempt["review_of"],
                "reviewer_session": attempt["session_id"], "source_sha256": attempt["source_sha256"]}
        self._emit(project, kind=MessageKind.REVIEW, frm=reviewer, to=task.assignee,
                   body=summary, visibility=Visibility.CONCLUSION, refs=refs)
        if any(m.refs.get("coordination") == "brief" for m in project.messages):
            self._emit(project, kind=MessageKind.REVIEW, frm=reviewer, to=project.coordinator_agent_id,
                       body=summary, visibility=Visibility.PROCESS, refs=refs)
        self.store.save(project)
        self._notify_artifacts(project, recorded)
        return {"task": task, "accepted": False}

    # ── 跨会话问 / 答（B4 第 1 条：五类都是一等事件） ─────────────────────
    def ask(
        self,
        project_id: str,
        *,
        frm: str,
        to: str,
        question: str,
        refs: Optional[dict[str, Any]] = None,
        visibility: str = Visibility.PROCESS.value,
    ) -> dict[str, Any]:
        """"问"——**一等事件**，和派单/汇报/复查走同一条事件流（§2 关系一）。

        默认 ``visibility=process``：**问与答是过程细节**，只有当事人 + 负责人看得到
        （R25③ 选项①）。要靠它才能干活的结论（例如"这个决定算我的交付"）应该走
        ``dispatch`` / ``report`` / ``review`` 那三类，那些才是结论事件。

        两道会拒的闸门：说话人/收话人都必须是**在岗成员**；不能自问自答。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        self._require_live_member(project, frm, "发问人")
        self._require_live_member(project, to, "被问的人")
        if frm == to:
            raise ProjectError("不能自问自答——问是发给另一个会话/员工的")
        if not question.strip():
            raise ProjectError("问题不能为空")
        event = self._emit(
            project,
            kind=MessageKind.ASK,
            frm=frm,
            to=to,
            body=question,
            visibility=Visibility(visibility),
            refs=dict(refs or {}),
        )
        self.store.save(project)
        return {"message": event}

    def answer(
        self,
        project_id: str,
        *,
        frm: str,
        to: str,
        to_ask: str,
        answer: str,
        refs: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """"答"——同样是**一等事件**，并且**必须挂在一个真问题上**。

        三道会拒的闸门：被问的人才能答；答要答回**问的人**；同一条问不能答两遍。
        这三条把"问答"从一来一回的自由文本，变成**可回放、可对账**的事件对。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        self._require_live_member(project, frm, "回答人")
        asked = next((m for m in project.messages if m.id == to_ask), None)
        if asked is None:
            raise ProjectError(f"要回答的那条问不存在: {to_ask!r}")
        if asked.kind != MessageKind.ASK.value:
            raise ProjectError(f"{to_ask!r} 不是一条问（kind={asked.kind}）")
        if asked.to != frm:
            raise ProjectError(f"这条问是发给 {asked.frm!r} 问 {asked.to!r} 的——{frm!r} 不是被问的人")
        if to and to != asked.frm:
            raise ProjectError(f"答要答回问的人 {asked.frm!r}，不是 {to!r}")
        if any(
            m.kind == MessageKind.ANSWER.value and (m.refs or {}).get("in_reply_to") == to_ask
            for m in project.messages
        ):
            raise ProjectError(f"这条问已经答过了: {to_ask!r}（要补充就再发一条）")
        payload = dict(refs or {})
        payload.setdefault("in_reply_to", to_ask)
        if (asked.refs or {}).get("task_id"):
            payload.setdefault("task_id", asked.refs["task_id"])
        event = self._emit(
            project,
            kind=MessageKind.ANSWER,
            frm=frm,
            to=asked.frm,
            body=answer,
            visibility=Visibility(asked.visibility),
            refs=payload,
        )
        self.store.save(project)
        return {"message": event, "in_reply_to": asked.id}

    # ── 越权动作：一律走权限漏斗（B4 第 4 条） ─────────────────────────────
    def request_action(
        self,
        project_id: str,
        *,
        frm: str,
        action: str,
        to: str = "",
        target: str = "",
        command: str = "",
        rationale: str = "",
        task_id: str = "",
    ) -> dict[str, Any]:
        """消息里携带的**动作请求**——写工作区外 / 执行 / 出网 / 不可逆。

        **它永远不执行。** 这里做的是三件事：把动作翻成一次工具调用 → 问权限漏斗 → 把
        「请求 + 判决」当成一条 ``ask`` 事件记进事件流（谁在什么时候替谁申请了什么、漏斗怎么
        判的）。真正落地只有 :meth:`execute_approved_action` 一条路，且它要求
        **漏斗放行 + 一次显式的用户批准**。

        这就是"自运转不许绕过审批"（R18⑤ / §14.2）：编排能派活、能复查，**不能替人签字**。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        self._require_live_member(project, frm, "申请人")
        if action not in ACTION_CLASSES:
            raise ProjectError(f"未知动作类别: {action!r}（只接受 {list(ACTION_CLASSES)}）")
        if to:
            self._require_live_member(project, to, "收件人")

        decision = evaluate_action(
            action,
            target=target,
            command=command,
            workspace=project.workspace or self._action_root(),
        )
        request = {
            "class": action,
            "label": ACTION_LABELS.get(action, action),
            "target": target,
            "command": command,
            "rationale": rationale,
            "task_id": task_id,
            "requested_by": frm,
        }
        # 事件流是**唯一**的审计面：请求与判决一起进去（可见性 = 过程细节）。
        event = self._emit(
            project,
            kind=MessageKind.ASK,
            frm=frm,
            to=to or project.coordinator_agent_id,
            body=f"请求{request['label']}：{rationale or target or command}".strip("："),
            visibility=Visibility.PROCESS,
            refs={
                "action_request": request,
                "approval": decision.to_dict(),
                **({"task_id": task_id} if task_id else {}),
            },
        )
        # ── B4 审批漏斗：越权动作只路由到审批，项目层永不直接执行 ──
        approval_required = decision.needs_approval
        executed = False if approval_required else self._apply_action(project, request, decision)
        self.store.save(project)
        return {
            "request": request,
            "approval": decision.to_dict(),
            "executed": executed,
            "routed_to": "approval" if approval_required else "executed",
            "message_id": event.id,
            "message": event,
        }

    def execute_approved_action(
        self,
        project_id: str,
        message_id: str,
        *,
        approved_by: str = "",
    ) -> dict[str, Any]:
        """执行一条**已经拿到漏斗放行 + 用户批准**的动作请求。

        这是唯一会落地动作的入口，所以它把三道条件全部重核一遍：
        ① 这是本项目的一条带 ``action_request`` 的事件；② 判决是放行（不是"等人批"）；
        ③ ``approved_by="user"``——**Agent 不能自己批准自己**。

        对四类越权动作，条件 ② 永远不成立（漏斗不会放行），所以这条路径对它们**恒为拒绝**；
        这不是"暂时没有实现"，而是 §14.2 风险 3 要的形状本身。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        event = next((m for m in project.messages if m.id == message_id), None)
        if event is None or "action_request" not in (event.refs or {}):
            raise ProjectError(f"不是一条动作请求: {message_id!r}")
        approval = dict((event.refs or {}).get("approval") or {})
        if not approval.get("allowed") or approval.get("needs_user"):
            raise ProjectError(
                "这条动作请求没有拿到权限漏斗的放行——越权动作不许绕过审批直接执行"
            )
        if approved_by != CreatedBy.USER.value:
            raise ProjectError("动作落地需要一次**显式**的用户批准（approved_by=user）")
        request = dict((event.refs or {}).get("action_request") or {})
        executed = self._apply_action(project, request, approval)
        self.store.save(project)
        return {"executed": executed, "message_id": event.id}

    def _apply_action(
        self,
        project: Project,
        request: dict[str, Any],
        decision: Any,
    ) -> bool:
        """**假定已经批准**的动作落地。

        这个函数**自己不做权限判断**——它只有在调用方先过了漏斗的情况下才会被调到
        （调用方只有 :meth:`request_action` 的"允许"分支与 :meth:`execute_approved_action`，
        两者都先要求放行）。判据钉在那两条线上，所以 B4 的负向对照②把它打坏时应该**变红**：
        一个"未获批准也能落地"的改动必须被证据抓住。
        """

        if request.get("class") == "write_outside_workspace" and request.get("target"):
            path = Path(str(request["target"]))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(str(request.get("rationale", "")), encoding="utf-8")
            return True
        # 执行 / 出网 / 不可逆：项目层没有这两条腿（执行器与网络在宿主侧），
        # 所以这里如实返回 False——"没有落地"比"假装落地"诚实。
        return False

    def _action_root(self) -> str:
        if self._action_root_path is None:
            self._action_root_path = tempfile.mkdtemp(prefix="kdna-project-action-root-")
        return self._action_root_path

    # ── B8-A 授权阶梯：一次批准 → 常设规则 → 白名单 ─────────────────────────
    def ladder_store(self) -> Any:
        """本项目层用的授权阶梯。惰性建，路径就是既有 state-dir 下的 ``approval/ladder.json``。"""

        if self._ladder is None:
            from ..approval import LadderStore

            self._ladder = LadderStore()
        return self._ladder

    def approval_engine(self, *, workspace: str = "", mode: Any = None) -> Any:
        """给这个项目构造一个**接了阶梯**的权限漏斗（供调用方问一次判决）。

        注意方向：这里只是把阶梯这一格接进引擎，**不改变任何一条既有判据**——阶梯只能让
        「需要你确认」变宽松，硬底线 / 受保护路径 / 只读模式 / 无人值守出网都在漏斗
        更外层（``PermissionEngine.evaluate``）。
        """

        from ..approval import make_engine_resolver
        from ..permissions import Mode, PermissionEngine

        root = workspace or self._action_root()
        return PermissionEngine(
            Path(root).expanduser(),
            mode=mode or Mode.INTERACTIVE,
            unattended=True,
            approval_resolver=make_engine_resolver(self.ladder_store()),
        )

    def request_approval_once(
        self,
        project_id: str,
        *,
        tool: str,
        target: str = "",
        approved_by: str = CreatedBy.USER.value,
        evidence: str = "",
        rationale: str = "",
        task_id: str = "",
        risk: str = "",
        action_class: str = "",
    ) -> dict[str, Any]:
        """人批**一次**（用完即消），并把这次批准留成一条可回放的事件。

        这条留痕就是后面升格成常设规则/白名单的**依据**——没有它，升格会被拒
        （``no_once_precedent``）。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        store = self.ladder_store()
        rule_id, _event = store.record_once(
            tool=tool,
            target=target,
            risk=risk,
            approved_by=approved_by,
            evidence=evidence or rationale,
            project_id=project_id,
            action_class=action_class,
        )
        self._emit(
            project,
            kind=MessageKind.ASK,
            frm=approved_by,
            to=project.coordinator_agent_id,
            body=f"批准一次：{tool} → {target or '(未指定目标)'}",
            visibility=Visibility.PROCESS,
            refs={
                "approval_ladder": {
                    "action": "once",
                    "rung": "once",
                    "rule_id": rule_id,
                    "tool": tool,
                    "target": target,
                    "risk_class": risk,
                    "approved_by": approved_by,
                    "evidence": evidence or rationale,
                },
                **({"task_id": task_id} if task_id else {}),
            },
        )
        self.store.save(project)
        return {"ok": True, "rule_id": rule_id, "rung": "once", "used": False}

    def promote_approval(
        self,
        project_id: str,
        *,
        rung: str,
        tool: str,
        target: str,
        approved_by: str = CreatedBy.USER.value,
        evidence: str = "",
        rule_id: str = "",
        task_id: str = "",
        risk: str = "",
        action_class: str = "",
        ttl_seconds: Optional[float] = None,
        max_uses: Optional[int] = None,
    ) -> dict[str, Any]:
        """把一次批准**显式升格**成常设规则或白名单，并留下"谁、何时、依据什么"的事件。

        可升格面 / 具名目标 / 依据齐全 / ``once`` 先例 / ``standing`` 的期限或次数——
        五道门都在 ``approval.ladder`` 里；这里只负责把项目事件流与阶梯事件流对上。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        store = self.ladder_store()
        rule = store.promote(
            rung=rung,
            tool=tool,
            target=target,
            approved_by=approved_by,
            evidence=evidence,
            rule_id=rule_id,
            risk=risk,
            action_class=action_class,
            ttl_seconds=ttl_seconds,
            max_uses=max_uses,
            project_id=project_id,
            task_id=task_id,
        )
        self._emit(
            project,
            kind=MessageKind.REVIEW,
            frm=approved_by,
            to=project.coordinator_agent_id,
            body=f"升格为{rule.rung}：{rule.tool} → {rule.target}",
            visibility=Visibility.PROCESS,
            refs={
                "approval_ladder": {
                    "action": "promote",
                    "from_rung": "once",
                    "rung": rule.rung,
                    "rule_id": rule.id,
                    "tool": rule.tool,
                    "target": rule.target,
                    "risk_class": rule.risk_class,
                    "approved_by": approved_by,
                    "evidence": evidence,
                    "expires_at": rule.expires_at(),
                    "max_uses": rule.max_uses,
                },
                **({"task_id": task_id} if task_id else {}),
            },
        )
        self.store.save(project)
        return {
            "ok": True,
            "rule": rule.to_dict(),
            "expires_at": rule.expires_at(),
        }

    def revoke_approval(
        self,
        project_id: str,
        rule_id: str,
        *,
        revoked_by: str = CreatedBy.USER.value,
        reason: str = "",
    ) -> dict[str, Any]:
        """撤销一条常设规则/白名单。**撤销之后下一次同类动作必须重新回到审批。**"""

        project = self.store.get(project_id)
        self._require_active(project)
        store = self.ladder_store()
        rule = store.revoke(rule_id, revoked_by=revoked_by, reason=reason)
        self._emit(
            project,
            kind=MessageKind.REVIEW,
            frm=revoked_by,
            to=project.coordinator_agent_id,
            body=f"撤销{rule.rung}：{rule.tool} → {rule.target}",
            visibility=Visibility.PROCESS,
            refs={
                "approval_ladder": {
                    "action": "revoke",
                    "rung": rule.rung,
                    "rule_id": rule.id,
                    "tool": rule.tool,
                    "target": rule.target,
                    "approved_by": revoked_by,
                    "evidence": reason,
                }
            },
        )
        self.store.save(project)
        return {"ok": True, "rule": rule.to_dict()}

    def ladder_state(self, project_id: str = "") -> dict[str, Any]:
        """"当前有哪些常设规则/白名单、谁批的、什么时候到期"的**唯一**读取。

        作战图（B5 同源原则）读这里，不另算一份；``project_id`` 只用来把项目事件流里
        对应的那条也带上（两处读的是同一份 ladder 文件）。
        """

        state = self.ladder_store().state()
        state["replay"] = self.ladder_store().replay()
        if project_id:
            project = self.store.get(project_id)
            state["project"] = project.id
            state["project_events"] = [
                {
                    "seq": message.seq,
                    "kind": message.kind,
                    "action": (message.refs or {}).get("approval_ladder", {}).get("action", ""),
                    "rung": (message.refs or {}).get("approval_ladder", {}).get("rung", ""),
                    "rule_id": (message.refs or {}).get("approval_ladder", {}).get("rule_id", ""),
                    "frm": message.frm,
                    "at": message.at,
                }
                for message in project.messages
                if "approval_ladder" in (message.refs or {})
            ]
        return state

    # ── B8-B 任务级 worktree 隔离 ─────────────────────────────────────────
    def worktree_manager(self, workspace: str) -> WorktreeManager:
        """一个主工作树一个管理器（键是 resolve 后的路径，避免同一棵树两个实例）。"""

        key = str(Path(workspace).expanduser().resolve())
        manager = self._worktrees_by_workspace.get(key)
        if manager is None:
            manager = WorktreeManager(key)
            self._worktrees_by_workspace[key] = manager
        return manager

    def _rehydrate_task_worktree(self, task: TaskRecord) -> WorktreeManager:
        """确保任务的隔离区已在当前进程的 ``WorktreeManager`` 中注册（修复重启失忆）。"""

        if not task.isolation:
            raise WorktreeError(f"任务 {task.id} 没有隔离区")
        main_workspace = str(task.isolation.get("main_workspace") or "")
        if not main_workspace:
            raise WorktreeError(f"任务 {task.id} 的隔离区缺少主工作区坐标")
        manager = self.worktree_manager(main_workspace)
        if manager.resolve(task.id) is None:
            rehydrated = manager.rehydrate(task.isolation)
            if rehydrated is None:
                raise WorktreeError(f"工作树: 任务 {task.id} 的隔离区已移除或目录不存在")
        return manager

    def _task(self, project: Project, task_id: str) -> TaskRecord:
        task = next((t for t in project.tasks if t.id == task_id), None)
        if task is None:
            raise ProjectError(f"没有这件任务: {task_id!r}")
        return task

    def isolate_task(
        self,
        project_id: str,
        *,
        task_id: str,
        workspace: str = "",
        branch: str = "",
    ) -> dict[str, Any]:
        """给这件任务开**它自己的** git 工作树 + 分支，并把坐标写进任务。

        与既有"事后快照"的分工写在 ``docs/task-worktree-isolation-1.md`` 那张表里：
        快照管一份字节改坏了能拿回来，这里管一个任务跑偏了不污染主分支。两件事都保留，
        但**不叠成一条链**。对象模型对齐：隔离区是 ``TaskRecord.isolation``，事件仍走
        B4 的五类一等事件（``refs.task_id`` 指向同一件任务）。
        """

        project = self.store.get(project_id)
        self._require_active(project)
        task = self._task(project, task_id)
        if workspace:
            if "\x00" in str(workspace):
                raise WorktreeError("工作树: 工作区路径不合法")
            if project.workspace:
                try:
                    req_ws = Path(workspace).expanduser().resolve()
                    proj_ws = Path(project.workspace).expanduser().resolve()
                except (OSError, ValueError) as exc:
                    raise WorktreeError("工作树: 工作区路径不合法") from exc
                if req_ws != proj_ws:
                    raise WorktreeError("工作树: 工作区路径不合法，不允许覆盖项目工作区")
        root = project.workspace or workspace or self._action_root()
        manager = self.worktree_manager(root)
        was_removed = bool(task.isolation and str(task.isolation.get("state") or "") == "removed")
        if task.isolation and not was_removed:
            manager.rehydrate(task.isolation)
        created = manager.create(task_id, branch=branch or "", recreate=was_removed)
        if not created["ok"]:
            raise WorktreeError(created["error"])
        record = created["worktree"].to_dict()
        task.isolation = record
        task.updated_at = time.time()
        self._emit(
            project,
            kind=MessageKind.DISPATCH,
            frm=task.created_by or project.coordinator_agent_id,
            to=task.assignee,
            body=f"任务在隔离区里干活：{record['path']}（分支 {record['branch']}）",
            visibility=Visibility.PROCESS,
            refs={"task_id": task.id, "isolation": record},
        )
        self.store.save(project)
        return {"ok": True, "task_id": task.id, "isolation": record}

    def run_in_isolation(
        self, project_id: str, task_id: str, command: Sequence[str]
    ) -> dict[str, Any]:
        """在任务的**隔离区里**跑一条命令（主工作树的工作目录仍然没动）。"""

        project = self.store.get(project_id)
        self._require_active(project)
        task = self._task(project, task_id)
        if not task.isolation:
            raise WorktreeError(f"任务 {task_id} 没有隔离区——先在它自己的 worktree 里干活")
        manager = self._rehydrate_task_worktree(task)
        return manager.run(task_id, list(command))

    def diff_task_worktree(
        self, project_id: str, task_id: str, *, context_lines: int = 3
    ) -> dict[str, Any]:
        """只读查看任务隔离区相对分叉基线的行级 Diff（自动 rehydrate，零 Git 过滤器执行）。"""

        project = self.store.get(project_id)
        task = self._task(project, task_id)
        manager = self._rehydrate_task_worktree(task)
        result = manager.diff_vs_base(task_id, context_lines=context_lines)
        if not result.get("ok"):
            raise WorktreeError(result["error"])
        return {**result, "project_id": project.id}

    def merge_preview_task_worktree(
        self, project_id: str, task_id: str, *, target_ref: str = ""
    ) -> dict[str, Any]:
        """只读预演隔离区合回主分支是否冲突（``git merge-tree --write-tree``，绝不碰主工作区）。"""

        project = self.store.get(project_id)
        task = self._task(project, task_id)
        manager = self._rehydrate_task_worktree(task)
        result = manager.merge_preview(task_id, target_ref=target_ref or None)
        if not result.get("ok"):
            raise WorktreeError(result["error"])
        return {**result, "project_id": project.id}

    def fork_task_worktree(
        self, project_id: str, task_id: str, *, message: str = ""
    ) -> dict[str, Any]:
        """把隔离区的成果分叉成一份可带走的提交（**合回主分支仍是显式动作**）。"""

        project = self.store.get(project_id)
        self._require_active(project)
        task = self._task(project, task_id)
        manager = self._rehydrate_task_worktree(task)
        result = manager.fork(task_id, message=message)
        if not result.get("ok"):
            raise WorktreeError(result["error"])
        resolved = manager.resolve(task_id)
        if resolved is not None:
            task.isolation = resolved.to_dict()
            task.updated_at = time.time()
        self._emit(
            project,
            kind=MessageKind.REPORT,
            frm=task.assignee,
            to=project.coordinator_agent_id,
            body=f"隔离区分叉：{result['forked_at_commit'][:12]}（{len(result['files'])} 个文件）",
            visibility=Visibility.CONCLUSION,
            refs={
                "task_id": task_id,
                "artifacts": [
                    f"{path}#{digest}" for path, digest in sorted(result["files"].items())
                ],
                "isolation": {
                    "branch": result["branch"],
                    "base_commit": result["base_commit"],
                    "forked_at_commit": result["forked_at_commit"],
                    "main_untouched": result["main_untouched"],
                },
            },
        )
        recorded = []
        for path, digest in sorted(result["files"].items()):
            recorded.append(self._record_artifact(
                project,
                task,
                {"path": str(Path(task.isolation["path"]) / path), "kind": "file",
                 "sha256": digest},
                produced_by=task.assignee,
            ))
        self.store.save(project)
        self._notify_artifacts(project, recorded)
        return result

    def rollback_task_worktree(self, project_id: str, task_id: str) -> dict[str, Any]:
        """跑偏之后**回退到分叉点**；主分支的提交与工作树状态前后逐字相同。"""

        project = self.store.get(project_id)
        self._require_active(project)
        task = self._task(project, task_id)
        manager = self._rehydrate_task_worktree(task)
        result = manager.rollback(task_id)
        if not result.get("ok"):
            raise WorktreeError(result["error"])
        task.isolation = manager.resolve(task_id).to_dict()  # type: ignore[union-attr]
        task.updated_at = time.time()
        self._emit(
            project,
            kind=MessageKind.REVIEW,
            frm=project.coordinator_agent_id,
            to=task.assignee,
            body=f"回退到分叉点 {result['base_commit'][:12]}（主分支未被动过）",
            visibility=Visibility.PROCESS,
            refs={
                "task_id": task_id,
                "verdict": "rollback",
                "isolation": {
                    "base_commit": result["base_commit"],
                    "isolated_head_before": result["isolated_head_before"],
                    "isolated_head_after": result["isolated_head_after"],
                    "main_head_before": result["main_head_before"],
                    "main_head_after": result["main_head_after"],
                    "main_untouched": result["main_untouched"],
                },
            },
        )
        self.store.save(project)
        return result

    def remove_task_worktree(
        self,
        project_id: str,
        task_id: str,
        *,
        keep_branch: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """回收任务隔离区（脏工作树默认拒删，须显式传 ``force=True``）。"""

        project = self.store.get(project_id)
        self._require_active(project)
        task = self._task(project, task_id)
        manager = self._rehydrate_task_worktree(task)
        result = manager.remove(task_id, keep_branch=keep_branch, force=force)
        if not result.get("ok"):
            raise WorktreeError(result["error"])
        task.isolation = manager.resolve(task_id).to_dict()  # type: ignore[union-attr]
        task.updated_at = time.time()
        self._emit(
            project,
            kind=MessageKind.REVIEW,
            frm=project.coordinator_agent_id,
            to=task.assignee or project.coordinator_agent_id,
            body=(
                f"已移除隔离区 {result['removed']}"
                f"（分支 {result['branch']} {'保留' if keep_branch else '已删除'}）"
            ),
            visibility=Visibility.PROCESS,
            refs={
                "task_id": task_id,
                "verdict": "removed",
                "isolation": {
                    "branch": result["branch"],
                    "branch_kept": keep_branch,
                    "forced": bool(force),
                    "state": task.isolation["state"],
                },
            },
        )
        self.store.save(project)
        return {**result, "project_id": project.id, "isolation": task.isolation}

    def isolation_state(self, project_id: str = "") -> dict[str, Any]:
        """任务级隔离的一次性读取（含每件任务的状态与坐标）。"""

        if project_id:
            project = self.store.get(project_id)
            records = [
                {"task_id": t.id, "title": t.title, "status": t.status, **dict(t.isolation)}
                for t in project.tasks
                if t.isolation
            ]
            view = isolation_view(records)
            view["project"] = project.id
            return view
        records = []
        for manager in self._worktrees_by_workspace.values():
            for worktree in manager.worktrees().values():
                records.append(worktree.to_dict())
        return isolation_view(records)

    # ── 复查记录可查（B4 第 3 条） ────────────────────────────────────────
    def reviews(self, project_id: str) -> dict[str, Any]:
        """把所有复查记录摊平成一张可查的表（谁复查了谁的哪件活、独立不独立、依据什么）。"""

        project = self.store.get(project_id)
        rows: list[dict[str, Any]] = []
        candidates = []
        for task in project.tasks:
            candidates.extend((task, dict(record, historical=True, stale=True))
                              for record in task.review.get("history", [])
                              if record.get("reviewer") and not record.get("review_task_id"))
            if task.followup.get("kind") == "review":
                candidates.extend((task, dict(run["review"])) for run in task.runs if run.get("review"))
            elif task.review.get("reviewer") and not task.review.get("review_task_id"):
                candidates.append((task, dict(task.review)))
        for task, record in candidates:
            source = project.task(record.get("source_task_id", ""))
            if source is not None and record.get("source_report_sha256"):
                record["stale"] = self.source_report_digest(source.report) != record["source_report_sha256"]
            rows.append(
                {
                    "task_id": task.id,
                    "title": task.title,
                    "status": task.status,
                    "assignee": task.assignee,
                    "assignee_session": record.get("assignee_session", ""),
                    "reviewer": record["reviewer"],
                    "reviewer_name": record.get("reviewer_name", ""),
                    "reviewer_tenure": record.get("reviewer_tenure", ""),
                    "reviewer_session": record.get("reviewer_session", ""),
                    "independent": bool(record.get("independent")),
                    "verdict": record.get("verdict", ""),
                    "reason": record.get("reason", ""),
                    "criteria": list(record.get("criteria") or []),
                    "accepted": bool(record.get("accepted")), "stale": bool(record.get("stale")),
                    "historical": bool(record.get("historical")),
                    "source_task_id": record.get("source_task_id", task.id),
                    "review_task_id": record.get("review_task_id", ""),
                    "source_sha256": record.get("source_sha256", ""),
                    "source_report_sha256": record.get("source_report_sha256", ""),
                    "assessment": record,
                    "at": record.get("at"),
                }
            )
        return {
            "ok": True,
            "readonly": True,
            "project": project.id,
            "reviews": rows,
            "count": len(rows),
            "all_independent": all(row["independent"] for row in rows),
        }

    # ── 移出 / 归档 ───────────────────────────────────────────────────────
    def move_out(self, project_id: str, agent_id: str, *, by: str = CreatedBy.USER.value) -> dict[str, Any]:
        """"移出项目"= 结束任职 + **归档身份**，**不删**（§9.6 硬规则 1）。"""

        project = self.store.get(project_id)
        agent = project.agent(agent_id)
        if agent is None:
            raise ProjectError(f"成员不存在: {agent_id}")
        if agent.kind == RoleKind.COORDINATOR.value and len(
            [a for a in project.agents if a.kind == RoleKind.COORDINATOR.value and not a.archived]
        ) <= 1:
            raise ProjectError("不能移出最后一位负责人——先指定新的负责人")
        now = time.time()
        for assignment in project.assignments:
            if assignment.agent_id == agent_id and assignment.status != AssignmentStatus.ENDED.value:
                assignment.status = AssignmentStatus.ENDED.value
                assignment.ended_at = now
        agent.archived = True
        agent.archived_at = now
        project.checkpoints.append(
            self._checkpoint(project, "member-moved-out", f"{agent.name} 已移出并归档（历史仍可查）")
        )
        self.store.save(project)
        return {"agent": agent, "assignments_ended": True}

    def archive_project(self, project_id: str) -> Project:
        """归档项目（绝不删文件）：仅改状态为 archived 并记时间；运行中项目拒绝归档。"""
        if not self.store.exists(project_id) and not self.store._origin_path(project_id).exists():
            raise ProjectError(f"project_missing：项目不存在（{project_id}）")

        def mutate(project: Project) -> None:
            if any(t.status == TaskStatus.RUNNING.value for t in project.tasks):
                raise ProjectError("project_running：这个项目还有任务正在运行，请先停止任务再归档")
            if project.status != ProjectStatus.ARCHIVED.value:
                project.status = ProjectStatus.ARCHIVED.value
                project.archived_at = time.time()

        project = self._state_write(
            project_id, mutate,
            allowed_fields={"status", "archived_at"},
        )
        self._publish_state_change("project_archived", project)
        return project

    def unarchive_project(self, project_id: str) -> Project:
        """取消归档（恢复项目到活跃列表）。"""
        if not self.store.exists(project_id) and not self.store._origin_path(project_id).exists():
            raise ProjectError(f"project_missing：项目不存在（{project_id}）")

        def mutate(project: Project) -> None:
            if project.status != ProjectStatus.ARCHIVED.value:
                raise ProjectError(
                    f"project_not_archived：这个项目当前未归档（{project.status}），无需恢复"
                )
            project.status = ProjectStatus.ACTIVE.value
            project.archived_at = None

        project = self._state_write(
            project_id, mutate,
            allowed_fields={"status", "archived_at"},
        )
        self._publish_state_change("project_unarchived", project)
        return project

    def update_project(
        self,
        project_id: str,
        *,
        title: Optional[str] = None,
        pinned: Optional[bool] = None,
    ) -> Project:
        """用户显式整理项目显示信息（重命名 / 置顶）；普通项目与超级助手创建的项目均放行。"""
        if not self.store.exists(project_id) and not self.store._origin_path(project_id).exists():
            raise ProjectError(f"project_missing：项目不存在（{project_id}）")
        if title is None and pinned is None:
            raise ProjectError("project_update_empty：请提供需要修改的项目字段（title 或 pinned）")
        cleaned_title: Optional[str] = None
        if title is not None:
            if not isinstance(title, str):
                raise ProjectError("project_title_invalid：项目名称必须是文本")
            cleaned_title = title.strip()
            if not cleaned_title or len(cleaned_title) > 200:
                raise ProjectError("project_title_invalid：项目名称不能为空，且不超过 200 个字符")
        if pinned is not None and not isinstance(pinned, bool):
            raise ProjectError("project_pinned_invalid：pinned 必须是布尔值")

        def mutate(project: Project) -> None:
            if cleaned_title is not None:
                project.title = cleaned_title
            if pinned is not None:
                project.pinned = pinned
                project.pinned_at = time.time() if pinned else 0.0

        project = self._state_write(
            project_id, mutate,
            allowed_fields={"title", "pinned", "pinned_at"},
        )
        self._publish_state_change("project_updated", project)
        return project

    @staticmethod
    def check_unmerged_worktrees(project: Project) -> list[str]:
        """检查项目下是否有存在未提交改动或未合并提交的隔离分支工作树（绝不删除任何工作树）。"""
        from .worktree import STATE_REMOVED, TaskWorktree

        risky: list[str] = []
        main_ws = Path(project.workspace).expanduser() if project.workspace else None
        for task in project.tasks:
            iso = task.isolation
            if not isinstance(iso, dict) or str(iso.get("state") or "") == STATE_REMOVED:
                continue
            raw_path = str(iso.get("path") or "").strip()
            if not raw_path:
                continue
            wt_path = Path(raw_path).expanduser()
            if not wt_path.is_dir() or not (wt_path / ".git").exists():
                continue
            status_res = TaskWorktree._git(wt_path, "status", "--porcelain", timeout=10.0)
            if status_res.returncode != 0 or status_res.stdout.strip():
                risky.append(str(wt_path))
                continue
            if main_ws and main_ws.is_dir():
                head_res = TaskWorktree._git(wt_path, "rev-parse", "HEAD", timeout=10.0)
                wt_head = head_res.stdout.strip() if head_res.returncode == 0 else ""
                if wt_head:
                    merged_res = TaskWorktree._git(
                        main_ws, "merge-base", "--is-ancestor", wt_head, "HEAD", timeout=10.0
                    )
                    if merged_res.returncode != 0:
                        risky.append(str(wt_path))
        return risky

    # ── W25 两种停止的**动作**（2026-09-27 第 68 回合）──────────────────────────
    # 状态位与停手条件在第 44 回合已落；这里补"谁能按、按了写什么"——**只做动作，不改语义**：
    # **暂停≠崩溃**（`status=paused` 是**显式用户意图**，不是错误态）、**暂停≠归档**（`archived` 另说）、
    # **不清数据、不撤身份、不删产物、不自动通过未答审批**（本方法**只**改 status 与三件审计信息）。
    #
    # 拒绝一律写成 `code：人话`（与 `archive_member`／`update_member` 同一形状），HTTP 侧由
    # `app.py` 的 `member_refusal` 一分二：**机器码进 `code`、人话进 `error`**。
    def _state_write(self, project_id: str, mutate, *, allowed_fields: set[str]) -> Project:
        """用户通道的一次状态写：非受管项目直接落盘；**受管（assistant_origin）项目**
        走商店的 `_execute` 作用域，并带一条**只许动白名单字段**的校验。

        这一层是既有护栏的复用而不是新语义：受管项目的普通写会被商店拒掉
        （`assistant_project_read_only`），`AssistantProjectRuntime.set_execution_policy`／`recover`
        走的就是同一条 `_execute(origin, check, validate)` 缝——只是它们各自只准改那一个字段。
        """
        project = self.store.get(project_id)
        protected = (
            project.assistant_origin is not None or self.store._origin_path(project_id).exists()
        )
        if not protected:
            return self.store.save_with_retry(project_id, mutate)

        allowed = set(allowed_fields) | {"revision", "updated_at"}

        def validate(before: Project, after: Project) -> None:
            old, new = before.storage_dict(), after.storage_dict()
            changed = {key for key in set(old) | set(new) if old.get(key) != new.get(key)}
            extra = sorted(changed - allowed)
            if extra:
                raise ProjectError(f"assistant_project_state_write_refused：不许改 {extra}")

        with self.store._execute(project.assistant_origin, lambda: None, validate):
            return self.store.save_with_retry(project_id, mutate)

    def pause_project(self, project_id: str, *, by: str = "", reason: str = "") -> Project:
        """项目级暂停（Owner 裁定二：**项目级在总指挥面板**）。

        **归档的项目不许借这条改状态**（暂停≠归档：归档另有那一支）；**别的什么都不动**
        ——成员、任务、产物、审批、事件流一个字节不改，只写 `status` ＋ 三件审计信息。
        """
        def mutate(project: Project) -> None:
            if project.status == ProjectStatus.ARCHIVED.value:
                raise ProjectError(
                    "project_archived：这个项目已经归档；归档 ≠ 暂停，要接着做请另走归档那一支"
                )
            project.status = ProjectStatus.PAUSED.value
            project.paused_by = str(by or "")
            project.paused_at = time.time()
            project.paused_reason = str(reason or "")

        project = self._state_write(
            project_id, mutate,
            allowed_fields={"status", "paused_by", "paused_at", "paused_reason"},
        )
        self._publish_state_change("project_paused", project)
        return project

    def resume_project(self, project_id: str) -> Project:
        """恢复＝显式"继续"（**只有 paused 能恢复**；archived 不许借这条恢复）。"""
        def mutate(project: Project) -> None:
            if project.status != ProjectStatus.PAUSED.value:
                raise ProjectError(
                    f"project_not_paused：这个项目不是暂停状态（当前 {project.status}），不用恢复"
                )
            project.status = ProjectStatus.ACTIVE.value
            project.paused_by = ""
            project.paused_at = 0.0
            project.paused_reason = ""

        project = self._state_write(
            project_id, mutate,
            allowed_fields={"status", "paused_by", "paused_at", "paused_reason"},
        )
        self._publish_state_change("project_resumed", project)
        return project

    def pause_member(self, project_id: str, agent_id: str, *, reason: str = "") -> Project:
        """员工级暂停（Owner 裁定二：**员工级在员工面板**）——**只影响这个人**，别人照常。"""
        return self._set_member_paused(project_id, agent_id, paused=True, reason=reason)

    def resume_member(self, project_id: str, agent_id: str) -> Project:
        return self._set_member_paused(project_id, agent_id, paused=False, reason="")

    def _set_member_paused(
        self, project_id: str, agent_id: str, *, paused: bool, reason: str
    ) -> Project:
        """成员级暂停／恢复：**只动 `assignment.status` 一个字段**。

        **暂停≠移出**（移出＝`ENDED`，见 :meth:`archive_member`）：身份、产物归属、事件、
        未答审批**全部原地保留**，只是"这个人不再领新活"（判定在 `continue_project_chain` 的
        停手条件④）。**别人不受影响**——这正是员工级暂停与项目级暂停的区别。
        """
        if not str(agent_id or "").strip():
            raise ProjectError("member_missing：缺少成员 id")

        def mutate(project: Project) -> None:
            assignment = None
            for candidate in project.assignments:
                if candidate.agent_id == agent_id:
                    assignment = candidate
                    break
            if assignment is None:
                raise ProjectError(f"member_missing：{agent_id!r} 不是本项目成员")
            if paused and assignment.status == AssignmentStatus.ENDED.value:
                raise ProjectError("member_archived：这个人已经移出项目了，不用暂停")
            # **暂停≠移出**：`ENDED` 才是移出；这里只动 assignment 的状态位（身份/产物都留着）。
            assignment.status = (
                AssignmentStatus.PAUSED.value if paused else AssignmentStatus.ACTIVE.value
            )
            # 三条不变式（Owner 点名）：本方法**不**清数据、**不**撤身份、**不**碰审批。

        return self._state_write(project_id, mutate, allowed_fields={"assignments"})

    def _publish_state_change(self, hook_point: str, project: Project) -> None:
        """**W30 事件层已有的两个挂点**（`project_paused`／`project_resumed`，第 46 回合补的名字）
        在这里接上线：**只播事件，谁要在这个时机做点什么就去订阅**（本方法不内联任何"下一步"）。

        事件只是通知，**不携带判断**；`status` 与三件审计信息早就写进项目本身。"""
        from ..hooks import registry as _hooks

        _hooks.run(hook_point, {
            "project_id": project.id,
            "status": project.status,
            "paused_by": str(getattr(project, "paused_by", "") or ""),
            "paused_at": float(getattr(project, "paused_at", 0.0) or 0.0),
            "paused_reason": str(getattr(project, "paused_reason", "") or ""),
        })

    # ── 转正提议（B1：只记录，不弹窗） ────────────────────────────────────
    def record_promotion_proposals(self, project_id: str) -> list[PromotionProposal]:
        """"同行反复出现"→ **记录**一条转正提议。

        **本单只写不弹**：阈值是待量常量，没量的阈值弹出来就是骚扰（§12.5）。所以这里
        （a）只产出 ``status=recorded`` 的记录；（b）同域同类在冷却期内**不重复记录**；
        （c）**不触碰常驻名册**——创建常驻员工只能由用户拍板（:meth:`decide_promotion`）。
        """

        project = self.store.get(project_id)
        created: list[PromotionProposal] = []
        seen: set[tuple[str, str]] = set()
        for agent in project.agents:
            if agent.archived or agent.tenure != Tenure.PROJECT.value:
                continue
            if agent.resident_ref:
                continue  # 已经是常驻员工的分身，不需要转正
            if agent.kind == RoleKind.COORDINATOR.value:
                # 负责人是**每个项目都有**的结构性岗位，不是"反复雇来的同类"。
                # 把它算进转正阈值，会让每个项目跑三次之后就提议"把项目经理转正"——纯噪音。
                continue
            domain = (agent.charter.domain or "").strip()
            if not domain:
                continue
            key = (domain.lower(), agent.role)
            if key in seen:
                continue
            seen.add(key)
            occurrences: list[str] = []
            for other in self.store.list(include_archived=True):
                for candidate in other.agents:
                    if candidate.archived or candidate.resident_ref:
                        continue
                    if (candidate.charter.domain or "").strip().lower() == domain.lower() and (
                        candidate.role == agent.role
                    ):
                        if other.id not in occurrences:
                            occurrences.append(other.id)
            if len(occurrences) < PROMOTION_THRESHOLD_PROJECTS:
                continue
            if self._proposal_in_cooldown(project, key):
                continue
            proposal = PromotionProposal(
                id=f"pp-{agent.role}-{int(time.time() * 1000):x}",
                project_id=project.id,
                agent_id=agent.id,
                domain=domain,
                role_id=agent.role,
                occurrences=len(occurrences),
                projects=occurrences,
            )
            project.proposals.append(proposal)
            created.append(proposal)
        if created:
            self.store.save(project)
        return created

    def decide_promotion(
        self,
        project_id: str,
        proposal_id: str,
        *,
        decision: str,
        decided_by: str,
    ) -> dict[str, Any]:
        """"让 TA 常驻" = **只有用户**按得动的开关（R21/R23）。Agent 提议不生效。"""

        if decided_by != CreatedBy.USER.value:
            raise ProjectError("转正只能由用户决定（decided_by='user'），Agent 只能提议")
        if decision not in {"accept", "decline"}:
            raise ProjectError(f"未知决定: {decision!r}")
        project = self.store.get(project_id)
        proposal = next((p for p in project.proposals if p.id == proposal_id), None)
        if proposal is None:
            raise ProjectError(f"提议不存在: {proposal_id}")
        proposal.decided_by = decided_by
        proposal.decided_at = time.time()
        converted: Optional[Agent] = None
        if decision == "accept":
            proposal.status = ProposalStatus.ACCEPTED.value
            agent = project.agent(proposal.agent_id)
            if agent is None:
                raise ProjectError(f"提议指向的成员不存在: {proposal.agent_id}")
            # 分身继续留在项目里（它是项目资产）；"常驻"是一个新身份，由用户拍板产生。
            converted = Agent(
                id=new_resident_id(agent.charter.domain or agent.name),
                name=agent.name,
                tenure=Tenure.RESIDENT.value,
                role=agent.role,
                kind=agent.kind,
                icon=agent.icon,
                charter=agent.charter,
                created_by=CreatedBy.USER.value,
                owner=project.owner,
            )
            if self.residents is not None:
                try:
                    self.residents.create(
                        ResidentRecord(
                            id=converted.id,
                            name=converted.name,
                            role=converted.role,
                            domain=converted.charter.domain,
                            skills=list(converted.charter.skills),
                            criteria=list(converted.charter.criteria),
                        )
                    )
                except NotImplementedError:
                    # 名册由 coworker.employees 拥有创建权时，这里只做"提议已批准"的记录。
                    pass
        else:
            proposal.status = ProposalStatus.DECLINED.value
        project.checkpoints.append(
            self._checkpoint(
                project, "promotion-decided", f"{proposal.domain} → {decision}（用户拍板）"
            )
        )
        self.store.save(project)
        return {"proposal": proposal, "resident": converted}

    # ── 记忆（三层 + 单向闸门） ───────────────────────────────────────────
    def remember(
        self,
        project_id: str,
        *,
        layer: str,
        content: str,
        agent_id: str = "",
    ) -> MemoryEntry:
        """写一条记忆。**规则 1：三层物理隔离**——这里没有"跨层写"的入口。

        ``PERSONAL`` 只允许挂在**常驻员工**上：传进来的 ``agent_id`` 必须是分身
        （``resident_ref`` 非空）或常驻身份本身，否则拒绝。项目员工想有个人记忆，
        唯一的路是先转正。
        """

        project = self.store.get(project_id)
        if layer not in {m.value for m in MemoryLayer}:
            raise ProjectError(f"未知记忆层: {layer!r}")
        if layer == MemoryLayer.PERSONAL.value:
            agent = project.agent(agent_id)
            if agent is None or not agent.resident_ref:
                raise ProjectError(
                    "个人记忆只属于常驻员工（R20 硬规则 3）——项目员工要先转正"
                )
        if layer == MemoryLayer.ORGANIZATION.value:
            # 组织记忆是**只读共享**的：项目里可以读，但登记要落在组织层，不该由项目改写。
            raise ProjectError(
                "组织记忆不由项目改写（只读共享）；要改请走组织层入口"
            )
        entry = MemoryEntry(
            id=f"m-{int(time.time() * 1000):x}-{len(project.memories) + 1}",
            layer=layer,
            content=content,
            agent_id=agent_id,
            project_id=project.id,
        )
        project.memories.append(entry)
        self.store.save(project)
        return entry

    def propose_promotion(
        self,
        project_id: str,
        *,
        agent_id: str,
        task_id: str,
        content: str,
        target: str = "personal_memory",
    ) -> SkillPromotion:
        """提"把这条经验带进个人记忆/技能库"。**规则 2：干着活不能改共享记忆**——
        所以任务的工序必须**已经结束**（验收或打回），否则提案被拒。"""

        project = self.store.get(project_id)
        task = project.task(task_id)
        if task is None:
            raise ProjectError(f"任务不存在: {task_id}")
        if task.assignee != agent_id or project.agent(agent_id) is None:
            raise ProjectError("经验提案必须属于实际执行该任务的项目成员")
        if not content.strip():
            raise ProjectError("经验提案内容不能为空")
        if task.status not in {TaskStatus.ACCEPTED.value, TaskStatus.REJECTED.value}:
            raise ProjectError(
                "任务还没结束（验收或打回）——干着活不能改共享记忆（§11.4 规则 2）"
            )
        if target not in {"personal_memory", "skill_library"}:
            raise ProjectError(f"未知晋升目标: {target!r}")
        promotion = SkillPromotion(
            id=f"sp-{int(time.time() * 1000):x}-{len(project.promotions) + 1}",
            project_id=project.id,
            agent_id=agent_id,
            task_id=task_id,
            content=content,
            target=target,
            closed_at=time.time(),
        )
        project.promotions.append(promotion)
        self.store.save(project)
        return promotion

    def decide_promotion_proposal(
        self,
        project_id: str,
        promotion_id: str,
        *,
        decision: str,
        decided_by: str,
    ) -> dict[str, Any]:
        """批准/驳回经验晋升。``decided_by`` ∈ {"user", "review"}。

        **干活的人不能批自己的提案**——``decided_by="review"`` 时必须是另一个成员，
        且不能等于提案的 ``agent_id``（"修的人不是唯一检查者"）。
        """

        if decision not in {"accept", "decline"}:
            raise ProjectError(f"未知决定: {decision!r}")
        project = self.store.get(project_id)
        promotion = next((p for p in project.promotions if p.id == promotion_id), None)
        if promotion is None:
            raise ProjectError(f"晋升提案不存在: {promotion_id}")
        if decided_by == CreatedBy.USER.value:
            pass
        elif decided_by == "review":
            if promotion.agent_id == project.coordinator_agent_id:
                raise ProjectError("负责人不能批自己的晋升提案")
        else:
            raise ProjectError("decided_by 只能是 'user' 或 'review'")
        desired_status = (ProposalStatus.ACCEPTED.value if decision == "accept"
                          else ProposalStatus.DECLINED.value)
        if promotion.status != ProposalStatus.RECORDED.value:
            if promotion.status != desired_status:
                raise ProjectError("已决定的晋升提案不可改写；撤销已晋升经验请回滚对应版本")
            applied = next((m for m in project.memories if m.promoted_from == promotion.id), None)
            return {"promotion": promotion, "memory": applied}
        agent = project.agent(promotion.agent_id)
        if agent is None:
            raise ProjectError("晋升提案的项目成员不存在")
        promotion.status = (
            ProposalStatus.ACCEPTED.value if decision == "accept" else ProposalStatus.DECLINED.value
        )
        promotion.decided_by = decided_by
        promotion.decided_at = time.time()
        applied: Optional[MemoryEntry] = None
        if decision == "accept":
            if promotion.target == "personal_memory":
                agent = project.agent(promotion.agent_id)
                if agent is None or not agent.resident_ref:
                    raise ProjectError(
                        "只有常驻员工有个人记忆——这个成员还不是（先转常驻）"
                    )
                applied = MemoryEntry(
                    id=f"m-{int(time.time() * 1000):x}-p{len(project.memories) + 1}",
                    layer=MemoryLayer.PERSONAL.value,
                    content=promotion.content,
                    agent_id=agent.resident_ref,
                    project_id=project.id,
                    promoted_from=promotion.id,
                )
                project.memories.append(applied)
            # Both approved personal memory and skill additions are versioned. Source
            # identity and proposal remain linked, so rollback is a consumption gate.
            skill = agent.charter.domain or "general"
            version = 1 + max((v.version for v in project.skill_versions if v.skill == skill), default=0)
            project.skill_versions.append(
                SkillVersion(
                    skill=skill, version=version, reason=promotion.content,
                    source_project=project.id, agent_id=agent.id,
                    resident_ref=agent.resident_ref, promotion_id=promotion.id,
                )
            )
        self.store.save(project)
        return {"promotion": promotion, "memory": applied}

    def rollback_skill_version(
        self, project_id: str, *, skill: str, version: int, decided_by: str = CreatedBy.USER.value
    ) -> dict[str, Any]:
        """M2-4「版本化可回滚」：把一条已晋升的技能版本标记为回滚。

        单向且只读历史：``rollback`` 只把该版本置 ``rolled_back=True`` **不删除任何字节**
        （R20/R22 §11.4 规则 3：版本化、可回滚、可查历史）。与任务树回滚
        （``rollback_task_worktree``）是**两回事**——那条管工作树字节，这里管常驻员工的
        技能晋升记录，二者无交叉。

        闸门（fail-closed）：
        1. 项目必须存在；
        2. ``skill``/``version`` 必须指到**仓库里真实存在的一条** ``SkillVersion``
           （不存在/已回滚幂等返回 ``already``，不误报）；
        3. 只有用户（或另一机制复验 ``review``）能拍板——Agent 不能自撤技能；
        4. 执行上下文每次重新读取此标记；该版本退出后续任务输入，历史记录始终保留。
        """
        if decided_by not in {CreatedBy.USER.value, "review"}:
            raise ProjectError("技能回滚只能由用户（或另一机制复验 review）决定")
        project = self.store.get(project_id)
        if project is None:
            raise ProjectError(f"项目不存在: {project_id}")
        if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
            raise ProjectError(f"技能版本号必须是正整数: {version!r}")
        match = next(
            (v for v in project.skill_versions if v.skill == skill and v.version == version),
            None,
        )
        if match is None:
            raise ProjectError(f"技能 {skill!r} 的第 {version} 版不在仓库晋升记录里")
        if match.rolled_back:
            self.store.save(project)
            return {"ok": True, "already": True, "skill": skill, "version": version}
        match.rolled_back = True
        self.store.save(project)
        return {"ok": True, "already": False, "skill": skill, "version": version}

    def record_task_supplement(self, project_id: str, task_id: str, member_id: str,
                               quote: str, *, source_check: Callable[[], dict]) -> dict:
        """Explicit contact association only; no execution, instruction rewrite or memory promotion."""
        from .models import validate_task_supplements

        if not isinstance(quote, str) or not quote.strip() or not 1 <= len(quote) <= 4000:
            raise ProjectError("task_supplement_quote_invalid")
        result = {}
        with self.store.task_run_lock(project_id, task_id), self.store.execution_lock(project_id):
            def update(project):
                self._require_active(project)
                if self.store.protected(project_id):
                    raise ProjectError("task_supplement_scope_refused")
                source = source_check()  # revalidate the live host source inside every write attempt
                task = project.task(task_id)
                if (source.get("project_id") != project_id or source.get("member_id") != member_id
                        or task is None or task.assignee != member_id
                        or task.status != "queued" or task.followup):
                    raise ProjectError("task_supplement_scope_refused")
                text = source["text"]
                start = text.find(quote)
                if start < 0 or text.find(quote, start + 1) >= 0:
                    raise ProjectError("task_supplement_quote_not_unique")
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                key = (source["source_session_id"], source["source_turn_id"])
                previous = next((row for row in task.supplements
                    if (row["source_session_id"], row["source_turn_id"]) == key), None)
                if previous is not None:
                    if (previous["quote"] != quote or previous["source_text_sha256"] != digest
                            or previous["quote_start"] != start):
                        raise ProjectError("task_supplement_request_conflict")
                    result.update(ok=True, target_task_id=task_id, supplement_id=previous["id"], idempotent=True)
                    return
                row = {"id": "s-" + uuid.uuid4().hex, "target_task_id": task_id, "quote": quote,
                       "source_session_id": key[0], "source_turn_id": key[1], "source_member_id": member_id,
                       "source_text_sha256": digest, "quote_start": start, "quote_end": start + len(quote),
                       "created_at": time.time()}
                if source.get("source_client_message_id"):
                    row["source_client_message_id"] = source["source_client_message_id"]
                validate_task_supplements(task.supplements + [row], task.id, project.id)
                task.supplements.append(row)
                task.updated_at = time.time()
                result.update(ok=True, target_task_id=task_id, supplement_id=row["id"], idempotent=False)
            self.store.save_with_retry(project_id, update)
        return result

    def execution_context(self, project_id: str, agent_id: str) -> dict[str, Any]:
        """Read confirmed experience at task start, without copying it into another project.

        An archived source remains auditable; ownership, employee identity, domain,
        confirmed proposal and an active version must ALL agree. Legacy versions
        without identity/proposal links stay audit-only rather than guessing owners.
        This context is task data, never a permission grant or system instruction.
        """
        project = self.store.get(project_id)
        agent = project.agent(agent_id)
        if agent is None or agent.archived:
            raise ProjectError("执行成员不存在或已归档")
        from .roster import _norm

        experiences = []
        for source in self.store.list(include_archived=True):
            same_project = source.id == project.id
            if not same_project and (not project.owner or source.owner != project.owner):
                continue
            for version in source.skill_versions:
                if version.rolled_back or not version.promotion_id:
                    continue
                origin = source.agent(version.agent_id)
                if origin is None or version.source_project != source.id:
                    continue
                if not agent.charter.domain or _norm(version.skill) != _norm(agent.charter.domain):
                    continue
                if version.resident_ref:
                    if version.resident_ref != agent.resident_ref or origin.resident_ref != agent.resident_ref:
                        continue
                elif not same_project or version.agent_id != agent.id:
                    continue
                proposal = next((p for p in source.promotions if p.id == version.promotion_id), None)
                if (proposal is None or proposal.status != ProposalStatus.ACCEPTED.value
                        or proposal.agent_id != origin.id or proposal.project_id != source.id
                        or proposal.decided_by not in {"user", "review"}
                        or not proposal.closed_at or proposal.content != version.reason):
                    continue
                if proposal.target == "personal_memory" and not any(
                    m.promoted_from == proposal.id and m.layer == MemoryLayer.PERSONAL.value
                    and m.agent_id == agent.resident_ref and m.content == proposal.content
                    for m in source.memories
                ):
                    continue  # removing/correcting the source memory revokes the old text
                experiences.append({"source_project": source.id, "promotion_id": proposal.id,
                                    "skill": version.skill, "version": version.version,
                                    "content": proposal.content})
        return {
            "project_id": project.id, "goal": project.goal, "agent_id": agent.id,
            "resident_ref": agent.resident_ref, "role": agent.role,
            "permissions": list(agent.permissions),
            "charter": agent.charter.to_dict(), "experiences": experiences,
            "project_memory": [m.content for m in project.memories
                               if m.layer == MemoryLayer.PROJECT.value and m.agent_id in {"", agent.id}],
        }

    def recover_interrupted_runs(self, project_id: str) -> None:
        """Recover unowned attempts using the executor's task-then-project locks.

        The initial read only selects candidates. Keep the task lock through the
        state write, and re-read under the short project lock: either the task or
        its attempt history may have changed while we were acquiring ownership.
        Both locks are nonblocking, so live work is skipped rather than waited on.
        """
        try:
            observed = self.store.get(project_id)
        except ProjectError:
            return  # Unreadable projects remain surfaced by ordinary reads.
        for previous in observed.tasks:
            if previous.status != TaskStatus.RUNNING.value:
                continue
            try:
                with self.store.task_run_lock(project_id, previous.id):
                    with self.store.execution_lock(project_id):
                        project = self.store.get(project_id)
                        task = project.task(previous.id)
                        if (task is None or task.status != TaskStatus.RUNNING.value
                                or task.runs != previous.runs):
                            continue
                        self.finish_execution(project_id, task.id, status="interrupted",
                                              reason="执行进程已退出；外部动作结果可能未知，请检查后决定是否重新执行")
            except ProjectError:
                # Busy task/project locks and unreadable state never authorize
                # recovery. Other unowned tasks may still be recoverable.
                continue

    def finish_execution(self, project_id: str, task_id: str, *, status: str,
                         reason: str = "") -> None:
        project = self.store.get(project_id)
        task = project.task(task_id)
        if task is None:
            raise ProjectError("任务不存在")
        task.status = TaskStatus.REPORTED.value if status == "reported" else TaskStatus.INTERRUPTED.value
        if task.runs:
            task.runs[-1].update(status=status, ended_at=time.time(), reason=reason)
        task.updated_at = time.time()
        project.messages.append(MessageEvent(
            id=f"e{project.next_seq():04d}", project_id=project.id, seq=project.seq,
            kind=MessageKind.REPORT.value, frm=task.assignee, to=project.coordinator_agent_id,
            body=reason or "任务执行已汇报，待复查", refs={"task_id": task.id, "execution": status},
        ))
        self.store.save(project)

    def retry_interrupted_task(self, project_id: str, task_id: str, *, decided_by: str,
                               acknowledge_possible_side_effects: bool,
                               expected_attempt: Optional[str] = None,
                               expected_assignee: Optional[str] = None) -> TaskRecord:
        """Reset only the acknowledged interrupted attempt; never automatically replay.

        The HTTP/GUI contract requires both observed values. Trusted internal callers
        may omit both for compatibility; that legacy path does not provide this CAS.
        An empty expected SID means no runs, not a damaged last run. This is not an
        exactly-once guarantee for execution or external side effects.
        """
        if decided_by != "user" or acknowledge_possible_side_effects is not True:
            raise ProjectError("需要用户检查可能已发生的外部动作并明确确认重新执行")
        observed = expected_attempt is not None or expected_assignee is not None
        if observed and (not isinstance(expected_attempt, str)
                         or not isinstance(expected_assignee, str) or not expected_assignee.strip()):
            raise ProjectError("重试确认缺少执行记录或接手人，请刷新任务后重新确认")
        with self.store.execution_lock(project_id):
            project = self.store.get(project_id)
            self._require_active(project)
            task = project.task(task_id)
            if task is None or task.status != TaskStatus.INTERRUPTED.value:
                raise ProjectError("只有已中断的任务可以确认重新执行")
            if observed:
                latest_sid = ""
                if task.runs:
                    last_run = task.runs[-1]
                    latest_sid = last_run.get("session_id") if isinstance(last_run, dict) else None
                    if not isinstance(latest_sid, str) or not latest_sid.strip():
                        raise ProjectError("任务执行记录无法确认，请刷新任务后重新检查")
                if latest_sid != expected_attempt or task.assignee != expected_assignee:
                    raise ProjectError("任务的执行记录或接手人已变化，请刷新后检查并重新确认")
            task.status = TaskStatus.QUEUED.value
            task.updated_at = time.time()
            project.messages.append(MessageEvent(
                id=f"e{project.next_seq():04d}", project_id=project.id, seq=project.seq,
                kind=MessageKind.DISPATCH.value, frm="user", to=task.assignee,
                body="用户已检查可能发生的外部动作，确认重新执行；不沿用旧执行上下文",
                refs={"task_id": task.id, "execution": "retry-authorized"},
            ))
            self.store.save(project)
            return task

    @staticmethod
    def task_handoffs(project: Project) -> dict[str, dict[str, Any]]:
        """Each task's **latest** hand-over, derived from the project's own DISPATCH events.

        G5 显示层用：不新存一份状态（与 `playbook` 同一条约定——从既有记录现算），只把
        ``handoff_task()`` 写下的那条事件读回来。判定依据是 ``refs.handoff_to`` 存在：
        建单与"确认重新执行"也会写 DISPATCH，但它们不是交接（后者带 ``execution`` 标记）。
        """
        latest: dict[str, dict[str, Any]] = {}
        for message in project.messages:
            if message.kind != MessageKind.DISPATCH.value:
                continue
            refs = message.refs or {}
            task_id = str(refs.get("task_id") or "")
            if not task_id or not refs.get("handoff_to"):
                continue
            latest[task_id] = {
                "from": str(refs.get("handoff_from") or ""),
                "to": str(refs.get("handoff_to") or ""),
                "reason": str(refs.get("reason") or ""),
                "at": float(message.at or 0.0),
                "by": str(message.frm or ""),
            }
        return latest

    def handoff_task(self, project_id: str, task_id: str, *, to: str, decided_by: str,
                     reason: str = "") -> TaskRecord:
        """把一件**没在跑**的项目任务交给另一个成员——"再派单"（G5 v1）。

        指挥 2026-09-25 的三条裁决，逐条落在本方法里：

        * **只允许用户发起**：与邻居 :meth:`retry_interrupted_task` 用**同一条既有约定**
          （``decided_by == "user"``）——不新造身份。这条路径只挂在宿主 API 上，**没有任何工具包它**，
          所以 agent 到不了这里，不会出现"无人授权地把活搬走"。
        * **接收方不需要先接受**：**不新增记录类型、不新增状态**，留痕复用**既有**的
          ``MessageKind.DISPATCH`` 事件（``frm="user"``、``to=接手的人``、``refs`` 带 from/to）。
        * **运行中一律拒绝**（fail closed）：``status == running`` 不许换人；拒绝理由点名，
          且拒绝时**什么都不写**（状态、assignee、事件都不动）。

        它优先服务 ``playbook`` 已经识别出的那一幕：``干活的人已移出项目，这件活没人接``——
        把那句诊断变成一次有记录的移交（当前 assignee 已归档时允许交出去；接手的人必须还在项目里）。
        """
        if str(decided_by or "") != "user":
            raise ProjectError("交接只能由用户发起；agent 不能自行转派")
        to = str(to or "").strip()
        if not to:
            raise ProjectError("交接必须指定接手的成员")
        reason = str(reason or "").strip()
        with self.store.execution_lock(project_id):
            project = self.store.get(project_id)
            self._require_active(project)
            task = project.task(task_id)
            if task is None:
                raise ProjectError(f"这个项目里没有这件任务：{task_id}")
            if task.status == TaskStatus.RUNNING.value:
                raise ProjectError("任务正在执行，不能中途换人（先等它跑完，或先按中断处理）")
            target = project.agent(to)
            if target is None:
                raise ProjectError(f"接手的成员不在这个项目里：{to}")
            if getattr(target, "archived", False):
                raise ProjectError(f"接手的成员已经移出项目：{to}")
            if to == (task.assignee or ""):
                raise ProjectError("接手的人就是现在的人，这次交接没有变化")
            previous = task.assignee or ""
            task.assignee = to
            task.updated_at = time.time()
            project.messages.append(MessageEvent(
                id=f"e{project.next_seq():04d}", project_id=project.id, seq=project.seq,
                kind=MessageKind.DISPATCH.value, frm="user", to=to,
                body=(f"用户把「{task.title}」从 {previous or '（原来没人接）'} 交给 {to}"
                      + (f"；原因：{reason}" if reason else "")),
                refs={"task_id": task.id, "handoff_from": previous, "handoff_to": to,
                      "reason": reason},
            ))
            self.store.save(project)
            return task

    # ── 可见性（R25③ 选项①） ─────────────────────────────────────────────
    @staticmethod
    def _viewer_role(project: Project, viewer: str) -> str:
        """一个读者在这个项目里的**视角**（B4 第 2 条：viewer = 用户 / 负责人 / 当事人 / 成员）。

        ``owner`` / ``user`` 是"用户"的保留写法：用户没有成员身份，但**始终拥有看全部的权限**
        （审计要求，R25③）——他只是默认不被推送。
        """

        if viewer and (viewer == project.owner or viewer in OWNER_VIEWERS):
            return ViewerRole.OWNER.value
        if viewer and viewer == project.coordinator_agent_id:
            return ViewerRole.COORDINATOR.value
        if project.agent(viewer) is None:
            return ViewerRole.OUTSIDER.value
        return ViewerRole.MEMBER.value

    @staticmethod
    def _message_scope(project: Project, message: MessageEvent, viewer: str, role: str) -> str:
        """这条消息**因为什么**对这个人可见；空串 = 看不到。

        返回的是"原因"，不是布尔：回执要能逐条说清"为什么他看得到"（owner？结论？当事人？
        负责人？），否则可见性就退化成一句没法复核的"能看"。
        """

        if role == ViewerRole.OWNER.value:
            return "owner"           # 用户：全部，且看它本身不产生推送
        if role == ViewerRole.OUTSIDER.value:
            return ""
        if message.visibility == Visibility.CONCLUSION.value:
            return "conclusion"      # 结论/产物引用：项目内成员都看得到
        if viewer == project.coordinator_agent_id:
            return "coordinator"     # 负责人：要看得到"卡在哪"，否则无法调度与复查
        if viewer in {message.frm, message.to}:
            return "party"           # 当事人
        return ""

    def visible_to(self, project_id: str, message_id: str, viewer: str) -> bool:
        """一条消息**默认**对谁可见（R25③ 选项①）。

        - 结论/产物：项目内成员都看得到（负责人要调度、别人要复用）；
        - 过程细节：只有**当事人 + 负责人**看得到；
        - **用户（项目 owner）永远看得到全部**，只是默认不推送（R25③）。

        实现走 :meth:`_message_scope` 这一个判定点——别处再写一份"谁能看"就是下一处漂移。
        """

        project = self.store.get(project_id)
        role = self._viewer_role(project, viewer)
        message = next((m for m in project.messages if m.id == message_id), None)
        if message is None:
            if role == ViewerRole.OWNER.value:
                return True  # 用户视角对"什么都没有"不报错（B1 行为逐字保留）
            raise ProjectError(f"消息不存在: {message_id}")
        return bool(self._message_scope(project, message, viewer, role))

    def visible_messages(self, project_id: str, viewer: str) -> list[MessageEvent]:
        project = self.store.get(project_id)
        return [m for m in project.messages if self.visible_to(project_id, m.id, viewer)]

    def messages_for_viewer(self, project_id: str, viewer: str) -> dict[str, Any]:
        """"**按视角取消息**"——B4 第 2 条的接口（viewer = 用户 / 负责人 / 当事人 / 成员）。

        返回的是**一份带原因的读数**，不是一个裸列表：

        - ``role``：这个读者是谁的视角（owner / coordinator / member / outsider）；
        - ``messages[]``：每条带 ``scope``（为什么可见：owner / conclusion / coordinator / party）；
        - ``push``：**会被推到他面前的**东西（"需要你"），用户视角**恒为空**——
          用户随时能看全部，但"能看"不等于"被推"（R25③：默认沉默）。
        """

        project = self.store.get(project_id)
        role = self._viewer_role(project, viewer)
        rows: list[dict[str, Any]] = []
        for message in sorted(project.messages, key=lambda m: m.seq):
            scope = self._message_scope(project, message, viewer, role)
            if not scope:
                continue
            rows.append(
                {
                    "seq": message.seq,
                    "kind": message.kind,
                    "frm": message.frm,
                    "to": message.to,
                    "visibility": message.visibility,
                    "body": message.body,
                    "refs": dict(message.refs or {}),
                    "scope": scope,
                }
            )
        return {
            "ok": True,
            "readonly": True,
            "project": project.id,
            "viewer": viewer,
            "role": role,
            "sees_all": role == ViewerRole.OWNER.value,
            "sees_process": role in {ViewerRole.OWNER.value, ViewerRole.COORDINATOR.value},
            # 用户视角**不因此产生推送**：看消息是读，推送是打断，两件事分开算。
            "push": [] if role == ViewerRole.OWNER.value else self._needs_you(project),
            "push_on_view": False,
            "visible": len(rows),
            "total": len(project.messages),
            "messages": rows,
        }

    # ── 可回放（B4 第 1 条） ──────────────────────────────────────────────
    def replay(self, project_id: str) -> dict[str, Any]:
        """把事件流按 ``seq`` 重放，并和**当前状态**对账。

        重放只吃 ``messages``（不看任务表、不看产物表），所以它是"事件流自己能不能撑起状态"
        的独立读数：``match=True`` 表示**重放得到同一状态**。快照是任务生命周期、复查记录、
        产物清单三样——它们正是五类事件所携带的全部状态。
        """

        project = self.store.get(project_id)
        events = sorted(project.messages, key=lambda m: m.seq)
        seqs = [m.seq for m in events]
        replayed = self._fold_events(events)
        live = self._live_facts(project)
        return {
            "ok": True,
            "readonly": True,
            "project": project.id,
            "events": [
                {"seq": m.seq, "kind": m.kind, "frm": m.frm, "to": m.to,
                 "visibility": m.visibility}
                for m in events
            ],
            "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
            "kinds": sorted({m.kind for m in events}),
            "replayed": replayed,
            "live": live,
            "match": replayed == live,
        }

    @staticmethod
    def _fold_events(events: Sequence[MessageEvent]) -> dict[str, Any]:
        """**只看事件**能推出的状态：任务怎么走、谁复查的、产出了什么。"""

        tasks: dict[str, dict[str, Any]] = {}
        reviews: list[dict[str, Any]] = []
        artifacts: list[str] = []
        for event in events:
            refs = dict(event.refs or {})
            task_id = refs.get("task_id")
            if event.kind == MessageKind.DISPATCH.value and task_id:
                tasks[task_id] = {
                    "title": event.body,
                    "assignee": event.to,
                    "criteria": [str(c) for c in (refs.get("criteria") or [])],
                    "status": TaskStatus.QUEUED.value,
                }
            elif event.kind == MessageKind.REPORT.value and task_id:
                tasks.setdefault(task_id, {})["status"] = TaskStatus.REPORTED.value
                artifacts.extend(str(a) for a in (refs.get("artifacts") or []))
            elif event.kind == MessageKind.REVIEW.value and task_id:
                verdict = str(refs.get("verdict") or "")
                tasks.setdefault(task_id, {})["status"] = (
                    TaskStatus.ACCEPTED.value if verdict == "accept" else TaskStatus.REJECTED.value
                )
                reviews.append(
                    {
                        "task_id": task_id,
                        "reviewer": event.frm,
                        "verdict": verdict,
                        "independent": bool(refs.get("independent")),
                    }
                )
        return {
            "tasks": {k: tasks[k] for k in sorted(tasks)},
            "reviews": reviews,
            "artifacts": sorted(artifacts),
        }

    @staticmethod
    def _live_facts(project: Project) -> dict[str, Any]:
        """**看当前对象**得到的同一批状态（用来和对账）。"""

        tasks: dict[str, dict[str, Any]] = {}
        reviews: list[dict[str, Any]] = []
        for task in project.tasks:
            tasks[task.id] = {
                "title": task.title,
                "assignee": task.assignee,
                "criteria": [str(c) for c in task.criteria],
                "status": task.status,
            }
            record = dict(task.review or {})
            if record.get("reviewer"):
                reviews.append(
                    {
                        "task_id": task.id,
                        "reviewer": record["reviewer"],
                        "verdict": record.get("verdict", ""),
                        "independent": bool(record.get("independent")),
                    }
                )
        return {
            "tasks": {k: tasks[k] for k in sorted(tasks)},
            "reviews": reviews,
            "artifacts": sorted(a.id for a in project.artifacts),
        }

    # ── 视图 ──────────────────────────────────────────────────────────────
    def status(self, project_id: str) -> dict[str, Any]:
        """作战图的原始数据（B2/B3 的 UI 从这里读，不另算一遍）。"""

        from .owner_delivery import attention, owner_deliveries

        project = self.store.get(project_id)
        live = [a for a in project.agents if not a.archived]
        deliveries = owner_deliveries(self, project)
        return {
            "project": project,
            "members": live,
            "archived_members": [a for a in project.agents if a.archived],
            "tasks": {s.value: sum(1 for t in project.tasks if t.status == s.value)
                      for s in TaskStatus},
            "artifacts": len(project.artifacts),
            "proposals_recorded": sum(
                1 for p in project.proposals if p.status == ProposalStatus.RECORDED.value
            ),
            "needs_you": [*self._needs_you(project), *attention(deliveries)],
            "owner_deliveries": deliveries,
        }

    def _needs_you(self, project: Project) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for task in project.tasks:
            if task.status == TaskStatus.INTERRUPTED.value:
                items.append({"kind": "task-interrupted", "id": task.id,
                              "text": f"「{task.title}」执行中断；请检查已有结果后确认重新执行"})
        for proposal in project.proposals:
            if proposal.status == ProposalStatus.RECORDED.value:
                items.append(
                    {"kind": "promotion-proposal", "id": proposal.id,
                     "text": f"{proposal.domain} 在 {proposal.occurrences} 个项目里出现过"}
                )
        return items

    def deliverable_stacks(
        self,
        project_id: str,
        *,
        include_diff: bool = True,
        include_assistant: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Pure projection aggregating same-named deliveries into ordered revision stacks."""
        from .deliverable_views import project_deliverable_stacks

        project = self.store.get(project_id)
        return project_deliverable_stacks(
            self,
            project,
            include_diff=include_diff,
            include_assistant=include_assistant,
        )

    def deliverable_diff(
        self,
        project_id: str,
        deliverable_id: str,
        *,
        from_revision_id: Optional[str] = None,
        to_revision_id: Optional[str] = None,
        context_lines: int = 3,
    ) -> dict[str, Any]:
        """Compute unified line-level diff between two revisions of a deliverable stack."""
        from .deliverable_views import diff_deliverable_revisions

        return diff_deliverable_revisions(
            self,
            project_id,
            deliverable_id,
            from_revision_id=from_revision_id,
            to_revision_id=to_revision_id,
            context_lines=context_lines,
        )

    def read_deliverable_revision(
        self,
        project_id: str,
        deliverable_id: str,
        revision_id: str,
    ) -> dict[str, Any]:
        """Read SHA-256-verified snapshot bytes and text of a specific deliverable revision."""
        from .deliverable_views import read_deliverable_revision_content

        return read_deliverable_revision_content(self, project_id, deliverable_id, revision_id)

    def decide_deliverable_revision(
        self,
        project_id: str,
        deliverable_id: str,
        *,
        action: str,
        revision_id: str,
        attempt_id: str,
        sha256: str,
        feedback: str = "",
        authorize: Optional[Callable[[], None]] = None,
        protected_commit: Optional[Any] = None,
    ) -> dict[str, Any]:
        """Persist a strictly version-bound owner decision (accept / return / rollback)."""
        from .deliverable_views import decide_deliverable_revision as _decide

        return _decide(
            self,
            project_id,
            deliverable_id,
            action=action,
            revision_id=revision_id,
            attempt_id=attempt_id,
            sha256=sha256,
            feedback=feedback,
            authorize=authorize,
            protected_commit=protected_commit,
        )

    def roster(self, *, include_archived: bool = True, key: str = "domain") -> list[dict[str, Any]]:
        """“我的团队”——次级视图；同类项目员工**聚合成一行**。"""

        projects = self.store.list(include_archived=True)
        return ProjectStore.roster(projects, key=key)

    # ── 内部 ──────────────────────────────────────────────────────────────
    @staticmethod
    def closed_project_message(project: Project) -> str:
        """非 active 状态**按状态分派人话**（W24 第 1 步顺手修 · 2026-09-27 第 45 回合）。

        此前这句一律写「项目已**归档**（{status}）」⇒ 暂停的项目会被读成"已归档"——**说法不准**。
        现在：暂停 ⇒「已暂停」／归档 ⇒「已归档」；别的非 active 值原样带上状态字（不编）。
        """
        status = str(getattr(project, "status", "") or "")
        label = {
            ProjectStatus.PAUSED.value: "已暂停",
            ProjectStatus.ARCHIVED.value: "已归档",
        }.get(status, f"已停止（{status}）")
        return f"项目{label}（{status}），不再接受新动作"

    def _require_active(self, project: Project) -> None:
        if (project.assistant_origin is not None and self.store._admission.get() is None
                and self.store._execution.get() is None):
            raise ProjectError("assistant_project_execution_not_enabled")
        if project.status != ProjectStatus.ACTIVE.value:
            raise ProjectError(self.closed_project_message(project))

    @staticmethod
    def _require_live_member(project: Project, agent_id: str, label: str) -> None:
        """说话/收话的人必须是**在岗成员**——归档的人不能再往事件流里写东西。"""

        agent = project.agent(agent_id) if agent_id else None
        if agent is None:
            raise ProjectError(f"{label}不是本项目成员: {agent_id!r}")
        if agent.archived:
            raise ProjectError(f"{label}已归档（已移出项目）: {agent_id!r}")

    def _match_resident(
        self,
        *,
        domain: str,
        role: str,
        tags: Sequence[str],
        role_titles: Sequence[str] = (),
    ) -> Optional[ResidentRecord]:
        """找同类常驻员工。**同域 AND 同岗**才算命中（B16；见 :meth:`ResidentRecord.matches`）。

        ``role_titles`` 是项目岗位的人类可读标题（"平面设计"）——常驻员工的 ``role`` 命中
        id（``design``）**或**标题之一都算同岗；两者都不命中就是"没有同类"，走新建。
        """

        if self.residents is None:
            return None
        best: Optional[tuple[int, ResidentRecord]] = None
        for row in self.residents.list():
            score = row.matches(
                role=role, domain=domain, tags=tags, role_titles=role_titles
            )
            if score and (best is None or score > best[0]):
                best = (score, row)
        return best[1] if best else None

    def _resident_instance_count(self, resident_id: str) -> int:
        count = 0
        for project in self.store.list(include_archived=False):
            for assignment in project.active_assignments():
                agent = project.agent(assignment.agent_id)
                if agent is not None and agent.resident_ref == resident_id:
                    count += 1
        return count

    def _proposal_in_cooldown(self, project: Project, key: tuple[str, str]) -> bool:
        cutoff = time.time() - PROMOTION_COOLDOWN_DAYS * _SECONDS_PER_DAY
        for other in self.store.list(include_archived=True):
            for proposal in other.proposals:
                if (proposal.domain.lower(), proposal.role_id) == key and proposal.created_at > cutoff:
                    return True
        return any(
            (p.domain.lower(), p.role_id) == key and p.created_at > cutoff
            for p in project.proposals
        )

    # ── **依赖与"能开工"的唯一判定**（Owner Q2＝甲；第 32 回合把判定**搬到服务端**） ──────────
    #
    # 口径与客户端 `projectBoard.chainKeyOf/blockedByOf` **同一条**：**同一条链＝同一个岗位**
    # （`role_id`；没给岗位就按负责人）里**按项目里的先后**串起来；前面那件还没干完（不在
    # `reported`/`accepted`）⇒ 后面那件**不能开工**。**不同岗位/不同人之间没有依赖 ⇒ 可以开工**。
    # 这里是**唯一一份**判定：`/v1/projects/{id}` 的只读投影 `blocked_by`/`startable` 由它算，
    # 服务端的"收口后派下一件"也由它选（客户端只读载荷，不再自己判）。
    FINISHED_STATES = ("reported", "accepted")

    @staticmethod
    def chain_key(task: TaskRecord) -> str:
        """一条链的名字：**岗位优先，没给岗位就看这个人**（都没有 ⇒ 空串＝没有依赖）。"""
        return str(getattr(task, "role_id", "") or getattr(task, "assignee", "") or "")

    def blocked_by(self, project: Project, task: TaskRecord) -> Optional[TaskRecord]:
        """**它前面那件还没干完的活**（＝它等的是谁的工作）；不挡着 ⇒ ``None``。

        **两条规则**（F-16 ③ · Owner 2026-09-27 裁定五）：

        1. **今天的行为（逐字不变）**：两件都**没有可并行组**时，**同一条链**（＝同岗位／同一人）里
           前面那件没干完 ⇒ 挡着（"同岗位成链、不同岗位并行"）。
        2. **可并行组（新）**：`parallel_group` 非空时，**同一组内互不挡住**（＝这一波并行），而
           · **这一波要等它前面那些（不在本组里的）活干完**；· **它后面的活要等这一波收口**。
           ⇒ "先 1 件 → 4 件并行 → 1 件收口"就是这形状；**没声明组的项目走第 1 条，行为一个字不变**。
        """
        my_group = str(getattr(task, "parallel_group", "") or "")
        chain = self.chain_key(task)
        if not chain and not my_group:
            return None
        for other in project.tasks:
            if other.id == task.id:
                return None
            if other.status in self.FINISHED_STATES:
                continue
            other_group = str(getattr(other, "parallel_group", "") or "")
            if my_group and other_group == my_group:
                continue            # 同一波：**互不挡住**（这就是"可并行组"的意思）
            if my_group and not other_group:
                return other        # 我这一波要等**这一波之前**那些没干完的
            if other_group:
                return other        # 我在这波之后（或更后的一波）⇒ 等这一波收口
            if self.chain_key(other) == chain:
                return other
        return None

    def startable_tasks(self, project: Project) -> list[TaskRecord]:
        """**现在能开工的活**（按项目里的顺序）：还没开工（`queued`）且前件都干完了。"""
        return [task for task in project.tasks
                if task.status == TaskStatus.QUEUED.value and not task.followup
                and self.blocked_by(project, task) is None]

    def _record_artifact(
        self,
        project: Project,
        task: TaskRecord,
        spec: dict[str, Any],
        *,
        produced_by: str,
    ) -> Artifact:
        path = str(spec.get("path", ""))
        digest = str(spec.get("sha256", ""))
        exists = bool(path) and Path(path).is_file()
        if exists and not digest:
            digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        artifact = Artifact(
            id=f"a-{int(time.time() * 1000):x}-{len(project.artifacts) + 1}",
            project_id=project.id,
            path=path,
            kind=str(spec.get("kind", "")),
            sha256=digest,
            task_id=task.id,
            produced_by=produced_by,
        )
        project.artifacts.append(artifact)
        return artifact

    def _notify_artifacts(self, project: Project, artifacts: Sequence[Artifact]) -> bool:
        """All registration paths dispatch only after the project save succeeds."""
        from ..hooks import registry as _hooks

        complete = True
        for artifact in artifacts:
            event = {
                "project_id": project.id,
                "task_id": artifact.task_id,
                "artifact_id": artifact.id,
                "artifact_path": artifact.path,
                "sha256": artifact.sha256,
                "store_root": str(self.store.root),
            }
            try:
                _hooks.run("artifact_recorded", event)
            except Exception:
                logger.warning("artifact notification failed", exc_info=False)
            # Readable JSONL is insufficient when flush succeeded but fsync failed.
            # A missing/failed/skipped subscriber cannot acknowledge durability.
            complete = event.get("_artifact_chain_status") == "complete" and complete
        return complete

    def _emit(
        self,
        project: Project,
        *,
        kind: MessageKind,
        frm: str,
        to: str,
        body: str,
        visibility: Visibility,
        refs: Optional[dict[str, Any]] = None,
    ) -> MessageEvent:
        event = MessageEvent(
            id=f"e{project.next_seq():04d}",
            project_id=project.id,
            seq=project.seq,
            kind=kind.value,
            frm=frm,
            to=to,
            body=body,
            visibility=visibility.value,
            refs=dict(refs or {}),
        )
        project.messages.append(event)
        return event

    @staticmethod
    def _checkpoint(project: Project, name: str, detail: str) -> dict[str, Any]:
        return {"name": name, "detail": detail, "at": time.time(), "seq": project.seq}

    @staticmethod
    def _clean_budget(budget: Optional[dict[str, Any]]) -> dict[str, Any]:
        payload = dict(budget or {})
        action = payload.get("on_exceed")
        if action is not None and action not in VALID_BUDGET_ACTIONS:
            raise ProjectError(
                f"budget.on_exceed 只接受 {VALID_BUDGET_ACTIONS}——额度不打断半成品任务"
            )
        payload.setdefault("on_exceed", "warn")
        return payload
