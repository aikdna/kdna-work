"""项目对象模型 — 项目 / 员工 / 岗位 / 任职 / 任务 / 产物 + 消息事件。

这一层实现的是 **决策 R18–R25** 的对象模型（设计稿
``docs/integration/project-object-model-20260921.md`` §9–§14）。三条必须记住的口径：

1. **"会话"不是对象。** 用户可见的只有四类东西：**员工 / 项目 / 任务 / 产物**；会话/thread
   是"某个员工在某个项目里的上下文载体"，退到实现层，不进这个模型。
2. **身份与任期分离。** 一个身份（:class:`Agent`）带着 ``tenure``：
   ``resident`` = 用户的资产（跨项目、有个人记忆、**只有用户能创建**）；
   ``project`` = 项目自己的资产（项目结束即归档，**只有项目记忆**）。
   两者**只有任期差、没有等级差**，表现出色可以"转为常驻"（:class:`PromotionProposal`）。
3. **权限不因为"是常驻员工"而放宽。** 这个模型里没有任何字段能解锁动作：
   ``permissions`` 只能**收窄**岗位能力面，``budget`` 的 ``on_exceed`` 只接受 ``"warn"``
   （计划 §1 不变式 #4「不中途要额度」），真正的动作权仍在权限漏斗 + 审批（R18⑤）。

命名（R24）：**界面文案用用户的话**（常驻员工 / 项目员工 / 加入项目 / 移出项目 / 让 TA 常驻 /
休眠 / 归档 / 我的团队 / 项目负责人），**代码与协议用内部词**
（``agent`` + ``tenure`` / ``role`` / ``assignment`` / ``task`` / ``artifact`` / ``run`` /
``archive``），且协调者岗位**只有一个值** ``coordinator``——UI 可以让用户把负责人叫"总指挥"，
但那只是显示名，不改协议。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import math
import uuid
from dataclasses import asdict, dataclass, field, fields as dataclass_fields
from enum import Enum
from typing import Any, Optional

#: 落盘格式版本。改结构必须同时改 ``contracts/project-object-model.schema.json`` 与
#: ``scripts/check_project_contract.py``——契约是版本化的，不许"只写在文档里"。
#: 2 = B8-B 给任务加了 ``isolation``（任务级 worktree 隔离的坐标）。旧文件读得进
#: （``_Serializable.from_dict`` 未知键忽略 / 缺键用默认值），升版本是为了让"结构变过"
#: 这件事在契约门上有一次明确的对齐，而不是悄悄漂移。
#: 9（2026-09-27）：**W24 修订号** ＋ **W25 暂停三件只读** ＋ **F-16③ 可并行组**——
#: 都是"带默认值的新字段"（老文件读回来是 0／""），**v8 及更早仍然可读**（见 `ProjectStore._decode`）。
SCHEMA_VERSION = 15  # project sidebar pin metadata (pinned, pinned_at); earlier projects remain readable

#: id 会成为文件名与路由片段，所以按"每个操作系统都安全"的 slug 规则来。
PROJECT_ID_RE = re.compile(r"^p[0-9a-f]{12}$")
AGENT_ID_RE = re.compile(r"^(r|j)-[a-z0-9][a-z0-9_-]{0,47}$")
ROLE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

# ── 待量常量 ────────────────────────────────────────────────────────────────
# 下面三个数字**不是拍脑袋定的能力**，是**先把行为跑起来、等真实使用数据回来再调的旋钮**。
# 每个都写明"先量再定"（设计稿 §12.5 明确要求），并且**只影响"能不能新建"，绝不影响
# "跑着的活怎么收尾"**——后者会违反「不中途要额度」。

#: 一个项目里同时能有多少个成员。超出时**拒绝创建并给出上限**（不静默截断、不排队起活）。
MAX_PROJECT_AGENTS_PER_PROJECT = 12
#: 成员再建成员的树深上限（§12.6 未定项先给保守值），防递归膨胀。
MAX_AGENT_CREATE_DEPTH = 2
#: 同类项目员工在多少个不同项目里反复出现之后，才**记录**一条转正提议。先量再定。
PROMOTION_THRESHOLD_PROJECTS = 3
#: 同一类提议的冷却期（天）。R25 / §12.5：同类 30 天内**只提议一次**，否则通知变骚扰。
PROMOTION_COOLDOWN_DAYS = 30
#: 同一个常驻员工能同时开几个分身；超出的**排队**（不拒绝、不打断正在跑的）。
MAX_PARALLEL_INSTANCES_PER_RESIDENT = 2

#: budget 唯一允许的动作。额度是"计量 + 可见"，**永远不是打断半成品任务的闸门**。
VALID_BUDGET_ACTIONS = ("warn",)


class ProjectError(ValueError):
    """模型或状态不合法。``problems`` 带上每一条具体问题，供 CLI/UI 一行一条打印。"""

    def __init__(self, message: str, problems: Optional[list[str]] = None) -> None:
        super().__init__(message)
        self.problems = list(problems or [])


class Tenure(str, Enum):
    """任期。**只表达范围与持久性，不表达高低**（R24 原则①）。"""

    RESIDENT = "resident"   # 常驻员工：用户的资产，跨项目，有个人记忆
    PROJECT = "project"     # 项目员工：项目自己的资产，随项目归档，只有项目记忆


class CreatedBy(str, Enum):
    """谁创建了它。**这是权限闸门的依据**，不是审计装饰。"""

    USER = "user"
    AGENT = "agent"


class ProjectStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"   # 归档**不删**：审计要留（§9.6 硬规则 1）
    #: **暂停**（W25 · Owner 2026-09-27 15:4x 裁定二）：**显式用户意图**，不是崩溃、不是归档。
    #: 语义＝**不再派新活**（三个既有的 `status != ACTIVE ⇒ 拒绝` 闸门自动挡住新动作），
    #: **不清数据、不删产物、不撤销身份**；恢复＝显式"继续"。可见形状（徽标/菜单）待 Owner 点头。
    PAUSED = "paused"


class AssignmentStatus(str, Enum):
    ACTIVE = "active"
    QUEUED = "queued"       # 常驻员工的分身已满 → 排队（R25②：超出上限即排队，不打断在跑的）
    ENDED = "ended"         # "移出项目"的结果；身份与产物归属都还在
    #: **员工级暂停**（W25）：这个人**不再领新活**，手上的活走到收口点停；**不是**移出项目
    #: （`ENDED` 才是移出）。别人的活不受影响。
    PAUSED = "paused"


class TaskStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    INTERRUPTED = "interrupted"  # uncertain/failed execution; explicit user retry only
    REPORTED = "reported"     # 干活的报了，但还没被独立复查
    ACCEPTED = "accepted"     # **只有复查通过才到得了这里**
    REJECTED = "rejected"     # 打回；可以再报一次


class MessageKind(str, Enum):
    """会话之间的五件事（§2 关系一）。每条都是**事件**，可回放、可审计。"""

    ASK = "ask"
    ANSWER = "answer"
    DISPATCH = "dispatch"     # 派单
    REPORT = "report"         # 汇报
    REVIEW = "review"         # 复查


class Visibility(str, Enum):
    """R25③ 终局：结论/产物对项目内可见，过程细节只有当事人 + 负责人（用户随时可看全部）。"""

    CONCLUSION = "conclusion"
    PROCESS = "process"


class ViewerRole(str, Enum):
    """按视角取消息时的四类读者（B4 第 2 条 / R25③ 选项①）。

    **"会话"不是对象**（§9.4），但复查要留痕"复查人是另一个会话/员工"，
    所以 :func:`session_ref` 给每个成员一个稳定的**上下文载体坐标**——它只出现在留痕与
    审计里，用户不感知、不命名。
    """

    OWNER = "owner"              # 用户：始终可看全部，且**看它本身不产生推送**
    COORDINATOR = "coordinator"  # 项目负责人：管辖范围内的过程也看得到（否则无法调度/复查）
    MEMBER = "member"            # 项目员工：结论/产物可见，过程默认看不到
    OUTSIDER = "outsider"        # 不在这个项目里的人：什么消息都看不到


class MemoryLayer(str, Enum):
    """三层记忆（§9.3）。**物理隔离**——项目记忆绝不自动回灌个人记忆。"""

    ORGANIZATION = "organization"   # 规范/品牌/口径；只读共享
    PERSONAL = "personal"           # **只有常驻员工**；跨项目经验，越用越值钱
    PROJECT = "project"             # 只在这个项目里有效；结束按策略归档或丢弃


class ProposalStatus(str, Enum):
    RECORDED = "recorded"   # B1 阶段**只记录不弹窗**（本单判据）
    ACCEPTED = "accepted"
    DECLINED = "declined"


class RoleKind(str, Enum):
    COORDINATOR = "coordinator"   # 协议里**只有这一个小写值**，界面可叫"总指挥"
    SPECIALIST = "specialist"
    REVIEWER = "reviewer"


def session_ref(project_id: str, agent_id: str) -> str:
    """一个成员在某个项目里的**上下文载体坐标**（实现层的"会话"，B4 复查留痕用）。

    它**不是对象**：不进名单、不进 UI、不参与权限判定。作用只有一个——让"复查人 != 干活的人"
    这条判据在留痕里**可核**（两条坐标不同，才叫"另一个会话/员工"复查）。
    """

    return f"{project_id}#{agent_id}"


def _now() -> float:
    return time.time()


def _new_id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:12]}"


def new_project_id() -> str:
    return _new_id("p")


def new_resident_id(slug: str) -> str:
    """常驻员工 id：``r-<slug>-<4hex>``。

    尾部四位十六进制是**唯一性**，不是装饰：中文名字 slug 之后会变空，只靠名字会撞号
    ——e2e 第一版就把同项目里的三个成员都生成了同一个 id（那是真缺陷，已修）。
    """

    return f"r-{_slug(slug) or 'agent'}-{uuid.uuid4().hex[:4]}"


def new_project_agent_id(slug: str) -> str:
    """项目员工 id：``j-<slug>-<4hex>``。唯一性理由同上。"""

    return f"j-{_slug(slug) or 'agent'}-{uuid.uuid4().hex[:4]}"


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", (text or "").strip().lower()).strip("-")
    return (cleaned or "agent")[:48]


def _plain(value: Any) -> Any:
    """枚举 → 字符串，其余原样。``to_dict`` 只产出可 JSON 化的东西。"""

    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _hydrate(items: Any, cls: type) -> list[Any]:
    """把 JSON 里的 dict 还原成嵌套对象（``list_role`` / ``list_agent`` …）。

    没有这一步，从磁盘读回来的项目里 ``roles[0]`` 会是 dict，而**代码里它必须是对象**——
    这正是"写得出、读得回"的区别，也是对象模型最容易被悄悄做错的地方。
    """

    return [cls.from_dict(item) if isinstance(item, dict) else item for item in (items or [])]


class _Serializable:
    """``to_dict`` / ``from_dict`` 的公共实现——**未知键忽略、缺失键用默认值**。

    这样加字段是**向后兼容**的（旧文件读得进），而删字段也不会炸旧文件；真正的结构约束由
    契约检查（``scripts/check_project_contract.py``）负责，而不是靠 dataclass 的严格性。
    """

    def to_dict(self) -> dict[str, Any]:
        return _plain(asdict(self))

    @classmethod
    def from_dict(cls, raw: dict[str, Any]):
        names = {f.name for f in dataclass_fields(cls)}
        kwargs: dict[str, Any] = {}
        for key, value in (raw or {}).items():
            if key in names:
                kwargs[key] = value
        try:
            return cls(**kwargs)
        except TypeError as exc:  # pragma: no cover - 只有结构真错时才会到
            raise ProjectError(f"{cls.__name__} 结构不合法: {exc}") from exc


# ── 员工卡（§11.2 六个字段） ────────────────────────────────────────────────
@dataclass
class Charter(_Serializable):
    """岗位说明书 = 员工卡的六字段。

    **为什么是六字段**：它回答"这个员工对我有什么用"（§11.1 三条价值）。没有
    ``domain``/``criteria`` 的员工，就是一次性的项目员工——不该转常驻。
    """

    domain: str = ""                       # 领域
    can: list[str] = field(default_factory=list)      # 能力边界：做什么
    cannot: list[str] = field(default_factory=list)   # 能力边界：不做什么
    solves: str = ""                       # 主要解决的问题
    learns: str = ""                       # 学习方向
    skills: list[str] = field(default_factory=list)   # 技能库（可版本化）
    criteria: list[str] = field(default_factory=list)  # 判据：怎么算做得好


# ── 员工（身份） ────────────────────────────────────────────────────────────
@dataclass
class Agent(_Serializable):
    """:class:`Tenure` 决定它归谁。

    ``permissions`` 是**收窄面**：它只能比岗位声明更小，不能更大（R20 硬规则 2「权限 =
    岗位声明 ∩ 项目授权」）。这个类里**没有任何字段能让动作免于审批**。
    """

    id: str
    name: str
    tenure: str = Tenure.PROJECT.value
    role: str = ""
    kind: str = RoleKind.SPECIALIST.value
    icon: str = ""
    charter: Charter = field(default_factory=Charter)
    permissions: list[str] = field(default_factory=list)
    budget: dict[str, Any] = field(default_factory=dict)
    owner: str = ""
    created_by: str = CreatedBy.AGENT.value
    #: 建它的成员（协调者建专员时是协调者的 id）；根成员为 ""。
    parent_agent_id: str = ""
    depth: int = 0
    #: 项目员工必须带项目；常驻员工为 ""（它的编制是组织级）。
    project_id: str = ""
    #: 常驻员工指向员工名册里的那个人（``coworker.employees``），本层**不复制**它的记录。
    resident_ref: str = ""
    created_at: float = field(default_factory=_now)
    archived: bool = False
    archived_at: Optional[float] = None
    source: str = "explicit"

    def __post_init__(self) -> None:
        if not AGENT_ID_RE.match(self.id or ""):
            raise ProjectError(
                f"agent id 不合法: {self.id!r}（须形如 r-slug / j-slug，小写字母数字与 -_）"
            )
        if not self.name.strip():
            raise ProjectError("agent 必须有名字")
        if self.tenure not in {t.value for t in Tenure}:
            raise ProjectError(f"未知 tenure: {self.tenure!r}")
        if self.created_by not in {c.value for c in CreatedBy}:
            raise ProjectError(f"未知 created_by: {self.created_by!r}")
        if self.kind not in {k.value for k in RoleKind}:
            raise ProjectError(f"未知岗位类型: {self.kind!r}")
        if self.tenure == Tenure.PROJECT.value and not self.project_id:
            raise ProjectError("tenure=project 的成员必须带 project_id")
        if self.tenure == Tenure.RESIDENT.value and self.project_id:
            raise ProjectError("tenure=resident 的成员不挂在单个项目上（编制是组织级）")
        # 红线（R21/R23）：**Agent 永远不能创建常驻员工**——它只能提议。
        if (
            self.tenure == Tenure.RESIDENT.value
            and self.created_by == CreatedBy.AGENT.value
        ):
            raise ProjectError(
                "常驻员工只能由用户创建或由用户批准的转正产生；Agent 只能提议"
                "（决策 R21/R23）"
            )
        if self.budget.get("on_exceed") not in (None, *VALID_BUDGET_ACTIONS):
            raise ProjectError(
                "budget.on_exceed 只接受 'warn'——额度是计量与可见，不是打断半成品任务的闸门"
            )

    @property
    def is_resident(self) -> bool:
        return self.tenure == Tenure.RESIDENT.value

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Agent":
        data = dict(raw or {})
        charter = data.get("charter")
        if isinstance(charter, dict):
            data["charter"] = Charter.from_dict(charter)
        return super().from_dict(data)  # type: ignore[misc,return-value]


# ── 岗位（槽，不是人） ──────────────────────────────────────────────────────
@dataclass
class Role(_Serializable):
    """项目里的**职责槽位**。"角色 ≠ 身份"（R21）：槽是槽，人是人。"""

    id: str
    title: str
    kind: str = RoleKind.SPECIALIST.value
    description: str = ""
    criteria: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not ROLE_ID_RE.match(self.id or ""):
            raise ProjectError(f"role id 不合法: {self.id!r}")
        if self.kind not in {k.value for k in RoleKind}:
            raise ProjectError(f"未知岗位类型: {self.kind!r}")


# ── 任职（把人和项目缝起来的那张表） ────────────────────────────────────────
@dataclass
class Assignment(_Serializable):
    """"**谁**以**什么角色**、**什么任期**、**向谁汇报**、**多少预算**参与这个项目"。"""

    id: str
    project_id: str
    agent_id: str
    role_id: str
    reports_to: str = ""          # 空 = 平等（§9.2：平等是默认，上下级才建线）
    budget: dict[str, Any] = field(default_factory=dict)
    status: str = AssignmentStatus.ACTIVE.value
    joined_at: float = field(default_factory=_now)
    ended_at: Optional[float] = None
    added_by: str = CreatedBy.USER.value

    def __post_init__(self) -> None:
        if self.status not in {s.value for s in AssignmentStatus}:
            raise ProjectError(f"未知任职状态: {self.status!r}")


# ── 产物 ────────────────────────────────────────────────────────────────────
@dataclass
class Artifact(_Serializable):
    """产物。``sha256`` 让它可校验；``produced_by`` 让"谁签的字"可查（§4.8 默认可解释）。"""

    id: str
    project_id: str
    path: str
    kind: str = ""
    sha256: str = ""
    task_id: str = ""
    produced_by: str = ""
    created_at: float = field(default_factory=_now)
    source_session_id: str = ""
    source_turn_id: str = ""
    source_kind: str = ""
    source_path: str = ""


def followup_digest(value: Any) -> str:
    """Canonical UTF-8 JSON digest; matches the existing manifest_digest contract."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_task_followup(value: dict[str, Any], *, project_id: Optional[str] = None) -> None:
    if not isinstance(value, dict):
        raise ProjectError("project_followup_binding_invalid")
    if not value:
        return
    keys = {"kind", "request_id", "request_sha256", "source_task_id", "source_attempt",
            "source_author", "source_author_resident_ref", "source_report_sha256", "source_sha256",
            "source_manifest", "supplemental_manifest", "supplemental_sha256"}
    source_keys = {"source_requirements", "source_requirements_sha256"}
    spec_keys = {"source_task_specs", "source_task_specs_sha256", "source_task_specs_complete"}
    actual = set(value)
    if (not keys <= actual or actual - keys - source_keys - spec_keys - {"target_plan_task_id"}
            or (actual & source_keys and not source_keys <= actual)
            or (actual & spec_keys and not spec_keys <= actual)
            or not isinstance(value["kind"], str) or value["kind"] not in {"review", "revision"}
            or not isinstance(value["request_id"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", value["request_id"])
            or any(not isinstance(value[k], str) or not re.fullmatch(r"[0-9a-f]{64}", value[k])
                   for k in ("request_sha256", "source_report_sha256", "source_sha256", "supplemental_sha256"))
            or any(not isinstance(value[k], str) or not value[k] for k in
                   ("source_task_id", "source_attempt", "source_author"))
            or not AGENT_ID_RE.fullmatch(value["source_author"])
            or not isinstance(value["source_author_resident_ref"], str)
            or ("target_plan_task_id" in value and (value["kind"] != "review"
                or not isinstance(value["target_plan_task_id"], str) or not value["target_plan_task_id"]))):
        raise ProjectError("project_followup_binding_invalid")
    if "source_requirements" in value:
        validate_source_requirements(value["source_requirements"], project_id=project_id)
        if value["source_requirements_sha256"] != followup_digest(value["source_requirements"]):
            raise ProjectError("project_followup_requirements_invalid")
    if "source_task_specs" in value:
        validate_source_task_specs(value["source_task_specs"], project_id=project_id)
        if value["source_task_specs_complete"] is True and (not value["source_task_specs"]
                or value["source_task_specs"][-1]["task_id"] != value["source_task_id"]
                or value["source_task_specs"][-1]["attempt"] != value["source_attempt"]):
            raise ProjectError("project_followup_instructions_invalid")
        if (type(value["source_task_specs_complete"]) is not bool
                or value["source_task_specs_sha256"] != followup_digest(value["source_task_specs"])):
            raise ProjectError("project_followup_instructions_invalid")
    for key in ("source_manifest", "supplemental_manifest"):
        entries = value[key]
        entry_keys = {"path", "bytes", "sha256"} | ({"artifact_id"} if key == "source_manifest" else set())
        if not isinstance(entries, list) or len(entries) > 2000 or (key == "source_manifest" and not entries):
            raise ProjectError("project_followup_manifest_invalid")
        paths, ids, total = [], [], 0
        for item in entries:
            if (not isinstance(item, dict) or set(item) != entry_keys
                    or not isinstance(item["path"], str) or not item["path"]
                    or item["path"].startswith("/") or "\\" in item["path"]
                    or any(part in {"", ".", ".."} for part in item["path"].split("/"))
                    or type(item["bytes"]) is not int or item["bytes"] < 0
                    or not isinstance(item["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                    or (key == "source_manifest" and (not isinstance(item["artifact_id"], str)
                                                    or not item["artifact_id"]))):
                raise ProjectError("project_followup_manifest_invalid")
            paths.append(item["path"])
            total += item["bytes"]
            if key == "source_manifest":
                ids.append(item["artifact_id"])
        if (paths != sorted(set(paths)) or len(ids) != len(set(ids)) or total > 32 * 1024 * 1024
                or followup_digest(entries) != value["source_sha256" if key == "source_manifest" else "supplemental_sha256"]):
            raise ProjectError("project_followup_manifest_invalid")


# ── 任务 ────────────────────────────────────────────────────────────────────
def validate_task_supplements(items: Any, task_id: str, project_id: str) -> None:
    """Bounded associations; original conversation provenance never acquires a task ID."""
    required = {"id", "target_task_id", "quote", "source_session_id", "source_turn_id",
                "source_member_id", "source_text_sha256", "quote_start", "quote_end", "created_at"}
    if not isinstance(items, list) or len(items) > 20:
        raise ProjectError("task_supplement_invalid")
    ids, sources, total = set(), set(), 0
    for row in items:
        if (not isinstance(row, dict) or not required.issubset(row)
                or set(row) - required - {"source_client_message_id"}
                or not isinstance(row["id"], str) or not re.fullmatch(r"s-[0-9a-f]{32}", row["id"])
                or row["target_task_id"] != task_id
                or not isinstance(row["quote"], str) or not row["quote"].strip()
                or not 1 <= len(row["quote"]) <= 4000
                or not isinstance(row["source_member_id"], str)
                or not AGENT_ID_RE.fullmatch(row["source_member_id"])
                or row["source_session_id"] != f'{project_id}#{row["source_member_id"]}#conversation'
                or not isinstance(row["source_turn_id"], str)
                or not re.fullmatch(r"[0-9a-f]{32}", row["source_turn_id"])
                or not isinstance(row["source_text_sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", row["source_text_sha256"])
                or type(row["quote_start"]) is not int or row["quote_start"] < 0
                or type(row["quote_end"]) is not int
                or row["quote_end"] != row["quote_start"] + len(row["quote"])
                or type(row["created_at"]) not in (int, float)
                or not math.isfinite(row["created_at"]) or row["created_at"] <= 0
                or ("source_client_message_id" in row and
                    (not isinstance(row["source_client_message_id"], str)
                     or not 1 <= len(row["source_client_message_id"]) <= 256))):
            raise ProjectError("task_supplement_invalid")
        key = (row["source_session_id"], row["source_turn_id"])
        if row["id"] in ids or key in sources:
            raise ProjectError("task_supplement_duplicate")
        ids.add(row["id"])
        sources.add(key)
        total += len(row["quote"])
    if total > 16000:
        raise ProjectError("task_supplement_limit")


def validate_source_requirements(items: Any, *, project_id: Optional[str] = None) -> None:
    """Original quote rows stay bound to their own tasks; this is no permission grant."""
    if not isinstance(items, list) or len(items) > 20:
        raise ProjectError("project_followup_requirements_invalid")
    ids, groups, total = set(), {}, 0
    for row in items:
        if (not isinstance(row, dict) or not isinstance(row.get("target_task_id"), str)
                or not row["target_task_id"] or not isinstance(row.get("source_session_id"), str)):
            raise ProjectError("project_followup_requirements_invalid")
        origin_project = row["source_session_id"].split("#", 1)[0]
        if not PROJECT_ID_RE.fullmatch(origin_project) or (project_id is not None and origin_project != project_id):
            raise ProjectError("project_followup_requirements_invalid")
        validate_task_supplements([row], row["target_task_id"], origin_project)
        if row["id"] in ids:
            raise ProjectError("project_followup_requirements_conflict")
        ids.add(row["id"])
        groups.setdefault((origin_project, row["target_task_id"]), []).append(row)
        total += len(row["quote"])
    for (origin_project, task_id), rows in groups.items():
        validate_task_supplements(rows, task_id, origin_project)
    if total > 16000:
        raise ProjectError("project_followup_requirements_limit")


def validate_task_spec(value: Any, *, project_id: Optional[str] = None,
                       task_id: Optional[str] = None, attempt: Optional[str] = None) -> None:
    """Exact host-claimed title/instructions, not project charter or permission."""
    keys = {"project_id", "task_id", "attempt", "title", "instructions"}
    if (not isinstance(value, dict) or set(value) != keys
            or any(not isinstance(value[k], str) for k in keys)
            or not PROJECT_ID_RE.fullmatch(value["project_id"])
            or not value["task_id"]):
        raise ProjectError("project_followup_instructions_invalid")
    parts = value["attempt"].split("#")
    if (len(parts) != 4 or parts[0] != value["project_id"] or parts[2] != value["task_id"]
            or not AGENT_ID_RE.fullmatch(parts[1]) or not parts[3]
            or (project_id is not None and value["project_id"] != project_id)
            or (task_id is not None and value["task_id"] != task_id)
            or (attempt is not None and value["attempt"] != attempt)):
        raise ProjectError("project_followup_instructions_invalid")


def validate_source_task_specs(rows: Any, *, project_id: Optional[str] = None) -> None:
    """Bounded chronological task inputs; never truncate or infer missing history."""
    if not isinstance(rows, list) or len(rows) > 32:
        raise ProjectError("project_followup_instructions_limit")
    identities, total = set(), 0
    for row in rows:
        validate_task_spec(row, project_id=project_id)
        key = (row["task_id"], row["attempt"])
        if key in identities:
            raise ProjectError("project_followup_instructions_invalid")
        identities.add(key)
        total += len(row["title"]) + len(row["instructions"])
    if total > 64000:
        raise ProjectError("project_followup_instructions_limit")


def validate_task_run_specs(run: dict, *, project_id: str, task_id: str) -> None:
    """Legacy absence remains absence; every supplied pair must be complete."""
    own_keys = {"input_task_spec", "input_task_spec_sha256"}
    source_keys = {"source_input_task_specs", "source_input_task_specs_sha256",
                   "source_input_task_specs_complete"}
    for keys in (own_keys, source_keys):
        if set(run) & keys and not keys <= set(run):
            raise ProjectError("project_followup_instructions_missing")
    if "input_task_spec" in run:
        if not isinstance(run.get("session_id"), str) or not run["session_id"]:
            raise ProjectError("project_followup_instructions_invalid")
        validate_task_spec(run["input_task_spec"], project_id=project_id,
                           task_id=task_id, attempt=run.get("session_id"))
        if run["input_task_spec_sha256"] != followup_digest(run["input_task_spec"]):
            raise ProjectError("project_followup_instructions_changed")
    if "source_input_task_specs" in run:
        validate_source_task_specs(run["source_input_task_specs"], project_id=project_id)
        if (type(run["source_input_task_specs_complete"]) is not bool
                or run["source_input_task_specs_sha256"] != followup_digest(run["source_input_task_specs"])):
            raise ProjectError("project_followup_instructions_changed")


def validate_task_run_judgment(run: dict, *, project_id: str, task_id: str, number: int) -> None:
    if "judgment_binding" not in run:
        return
    from ..task_judgment import MODE_SELECTED, validate_binding

    binding = run["judgment_binding"]
    try:
        validate_binding(binding)
    except ValueError as exc:
        raise ProjectError("project_task_judgment_binding_invalid") from exc
    attempt_sid = run.get("session_id")
    member = run.get("project_member")
    parts = attempt_sid.split("#") if isinstance(attempt_sid, str) else []
    attempts = binding["attempts"]
    if (len(parts) != 4 or parts[:3] != [project_id, member, task_id]
            or not AGENT_ID_RE.fullmatch(parts[1]) or not re.fullmatch(r"[0-9a-f]{12}", parts[3])
            or not binding["explicit"] or len(attempts) != 1 or not isinstance(attempts[0], dict)):
        raise ProjectError("project_task_judgment_binding_invalid")
    attempt = attempts[0]
    common = {"n", "at", "session_id", "mode"}
    expected = common | {"content_sha256", "prepared_block_sha256", "bytes", "read"} if (
        binding["mode"] == MODE_SELECTED
    ) else common
    if (set(attempt) != expected or type(attempt["n"]) is not int or attempt["n"] != number
            or attempt["session_id"] != attempt_sid or attempt["mode"] != binding["mode"]
            or not isinstance(attempt["at"], str) or not attempt["at"]):
        raise ProjectError("project_task_judgment_binding_invalid")
    if binding["mode"] == MODE_SELECTED:
        read = attempt["read"]
        hashes = binding["hashes"]
        if (any(attempt[k] != hashes[k] for k in ("content_sha256", "prepared_block_sha256", "bytes"))
                or not isinstance(read, dict) or read.get("status") != "ready"
                or not read.get("snapshot_id") or not read.get("receipt_id")):
            raise ProjectError("project_task_judgment_binding_invalid")


def _project_run_judgment_details(runs: list[dict[str, Any]]) -> None:
    from ..task_judgment import binding_detail

    for run in runs:
        run.pop("judgment", None)
        binding = run.pop("judgment_binding", None)
        if binding is not None:
            run["judgment"] = binding_detail(binding)


@dataclass
class TaskRecord(_Serializable):
    """一件被派出去的活。

    **没有判据的任务不许标完成**（本单判据之一）：``criteria`` 为空时
    :meth:`coworker.projects.service.ProjectService.review` 拒绝任何 accept——
    判据是"能不能自动收活"的分水岭，不是可选字段。
    """

    id: str
    project_id: str
    title: str
    instructions: str = ""
    assignee: str = ""
    role_id: str = ""
    criteria: list[str] = field(default_factory=list)
    #: 可机检判据的**库引用**（``coworker.projects.criteria`` 里的 id）。``criteria`` 是人话
    #: 标题（给不看库的人读），``criteria_refs`` 是能算出 pass/fail 的那一条。B5 新增，
    #: **可选**：老项目文件读回来是空列表，语义不变（B1 的判据逐字保留在人话字段里）。
    criteria_refs: list[str] = field(default_factory=list)
    status: str = TaskStatus.QUEUED.value
    #: **可并行组**（F-16 ③ · Owner 2026-09-27 裁定五）：同一组里的活**互不挡住**（同一波并行），
    #: 这一波**要等它前面那些活干完**，它后面的活**要等这一波收口**。空串＝今天的行为（同岗位成链）。
    parallel_group: str = ""
    #: 干活的人最后一次汇报（``summary`` / ``detail`` / ``artifacts``）。
    report: dict[str, Any] = field(default_factory=dict)
    #: 独立复查的结论（``reviewer`` / ``verdict`` / ``reason`` / ``at``）。
    review: dict[str, Any] = field(default_factory=dict)
    #: B8-B：这个任务在**它自己的** git 工作树里干活的坐标（``path`` / ``branch`` /
    #: ``base_commit`` / ``state``）。**空 dict = 这个任务没有走任务级隔离**——它与既有的
    #: "事后快照"（``coworker.recovery``）是**两件事**：快照管的是一份字节改坏了能拿回来，
    #: 这里管的是一个任务跑偏了能不污染主分支。边界表见 ``docs/task-worktree-isolation-1.md``。
    isolation: dict[str, Any] = field(default_factory=dict)
    followup: dict[str, Any] = field(default_factory=dict)  # host-bound ordinary review/revision source
    supplements: list[dict[str, Any]] = field(default_factory=list)
    runs: list[dict[str, Any]] = field(default_factory=list)  # append-only attempt audit
    created_by: str = ""
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    assistant_request_id: str = ""  # private admission binding; never a runtime permit

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result.pop("assistant_request_id", None)
        _project_run_judgment_details(result["runs"])
        return result

    def __post_init__(self) -> None:
        if self.status not in {s.value for s in TaskStatus}:
            raise ProjectError(f"未知任务状态: {self.status!r}")
        validate_task_followup(self.followup, project_id=self.project_id)
        validate_task_supplements(self.supplements, self.id, self.project_id)
        for number, run in enumerate(self.runs, start=1):
            validate_task_run_specs(run, project_id=self.project_id, task_id=self.id)
            validate_task_run_judgment(run, project_id=self.project_id, task_id=self.id, number=number)


# ── 消息事件 ────────────────────────────────────────────────────────────────
@dataclass
class MessageEvent(_Serializable):
    """"会话之间通信"的一等事件（§2 关系一）。``seq`` 单调递增 = 可回放。"""

    id: str
    project_id: str
    seq: int
    kind: str
    frm: str
    to: str
    body: str = ""
    visibility: str = Visibility.CONCLUSION.value
    refs: dict[str, Any] = field(default_factory=dict)
    at: float = field(default_factory=_now)

    def __post_init__(self) -> None:
        if self.kind not in {k.value for k in MessageKind}:
            raise ProjectError(f"未知消息类型: {self.kind!r}")
        if self.visibility not in {v.value for v in Visibility}:
            raise ProjectError(f"未知可见性: {self.visibility!r}")


# ── 转正提议（B1 只记录，不弹窗） ──────────────────────────────────────────
@dataclass
class PromotionProposal(_Serializable):
    """"同类项目员工反复出现"的记录。

    **本单只写不弹**（判据原文）：B1 阶段它只被记录进项目，UI 通知留给 B2/B3——
    因为**阈值必须先量再定**，没量的阈值弹出来就是拍脑袋的骚扰。
    """

    id: str
    project_id: str
    agent_id: str
    domain: str
    role_id: str
    occurrences: int = 1
    projects: list[str] = field(default_factory=list)
    status: str = ProposalStatus.RECORDED.value
    created_at: float = field(default_factory=_now)
    decided_by: str = ""
    decided_at: Optional[float] = None

    def __post_init__(self) -> None:
        if self.status not in {s.value for s in ProposalStatus}:
            raise ProjectError(f"未知提议状态: {self.status!r}")
        # 转正是**单向**的、**只有用户**能拍板（R21/R22/R23）。
        if self.status in {ProposalStatus.ACCEPTED.value, ProposalStatus.DECLINED.value}:
            if self.decided_by != CreatedBy.USER.value:
                raise ProjectError("转正/休眠只能由用户决定（decided_by='user'）")


# ── 记忆与技能版本（三层隔离的骨架） ────────────────────────────────────────
@dataclass
class MemoryEntry(_Serializable):
    """一条记忆。``layer`` 决定它**归谁**，也决定它**能不能跨界**。

    晋升闸门（§11.4 规则 2）：一条 ``PROJECT`` 记忆想变成 ``PERSONAL``，**不能**直接改
    ``layer``——必须走 :class:`SkillPromotion` 并在任务/项目结束之后、经复核或用户确认。
    """

    id: str
    layer: str
    content: str
    agent_id: str = ""
    project_id: str = ""
    created_at: float = field(default_factory=_now)
    promoted_from: str = ""

    def __post_init__(self) -> None:
        if self.layer not in {m.value for m in MemoryLayer}:
            raise ProjectError(f"未知记忆层: {self.layer!r}")
        if self.layer == MemoryLayer.PERSONAL.value and not self.agent_id:
            raise ProjectError("个人记忆必须挂在某个常驻员工上")


@dataclass
class SkillPromotion(_Serializable):
    """"把这条经验带进个人记忆/技能库"的**提案**——单一闸门的载体。

    ``decided_by`` 只接受 ``"user"`` 或 ``"review"``（另一个机制复验）；**干活的人自己批自己的
    提案**会被 :meth:`coworker.projects.service.ProjectService.decide_promotion` 拒绝。
    """

    id: str
    project_id: str
    agent_id: str
    task_id: str
    content: str
    target: str = "personal_memory"   # personal_memory | skill_library
    status: str = ProposalStatus.RECORDED.value
    decided_by: str = ""
    decided_at: Optional[float] = None
    created_at: float = field(default_factory=_now)
    #: 只有"任务/项目已结束"才允许提交（规则 2：**干着活不能改共享记忆**）。
    closed_at: Optional[float] = None


@dataclass
class SkillVersion(_Serializable):
    """技能库的一次升级：**有版本、有理由、可回滚**（规则 3）。"""

    skill: str
    version: int
    reason: str = ""
    source_project: str = ""
    agent_id: str = ""       # source project member; legacy unbound versions are audit only
    resident_ref: str = ""   # personal experience belongs to this employee, never the whole domain
    promotion_id: str = ""   # accepted proposal is the authority, not the version text alone
    created_at: float = field(default_factory=_now)
    rolled_back: bool = False


# ── 项目（一级对象） ────────────────────────────────────────────────────────
@dataclass(frozen=True)
class AssistantProjectOrigin:
    owner_subject: str
    assistant_id: str
    source_session: str
    request_id: str
    request_digest: str
    task_id: str

    def __post_init__(self) -> None:
        if (any(not isinstance(v, str) or not v for v in asdict(self).values())
                or not re.fullmatch(r"[0-9a-f]{64}", self.request_digest)
                or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", self.request_id)):
            raise ProjectError("assistant_project_origin_invalid")


def assistant_continuation_spec(request_id, base_attempt, feedback, reviewed_prior_actions=False,
                                execution_policy=None, input_files=None):
    """Durable idempotency payload; identity/ownership never come from this data."""
    if (not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{64}", request_id)
            or not isinstance(base_attempt, str) or not base_attempt
            or not isinstance(feedback, str) or not feedback.strip() or len(feedback) > 12000
            or not isinstance(reviewed_prior_actions, bool)):
        raise ProjectError("assistant_project_invalid_continuation")
    payload = dict(base_attempt=base_attempt, feedback=feedback,
                   reviewed_prior_actions=reviewed_prior_actions)
    if execution_policy is not None:
        if execution_policy not in {"ask", "project-local-trusted"}:
            raise ProjectError("assistant_project_execution_policy_invalid")
        payload["execution_policy"] = execution_policy
    if input_files:
        if (not isinstance(input_files, (list, tuple)) or len(input_files) > 20
                or any(not isinstance(item, dict) or set(item) != {"path", "bytes", "sha256"}
                       or not isinstance(item["path"], str) or not item["path"]
                       or not isinstance(item["bytes"], int) or item["bytes"] < 0
                       or not isinstance(item["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                       for item in input_files)):
            raise ProjectError("assistant_project_inputs_invalid")
        payload["input_files"] = list(input_files)
    return dict(request_id=request_id, request_digest=hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest(), **payload)


@dataclass
class Project(_Serializable):
    """**一级对象**（R19）：目标 + 工作空间 + 成员 + 检查点 + 产物 + 验收 + 预算。"""

    id: str
    title: str
    goal: str = ""
    workspace: str = ""
    owner: str = ""
    status: str = ProjectStatus.ACTIVE.value
    #: **修订号**（W24 第 1 步 · Owner 2026-09-27 裁定一）：**每次落盘 +1**，由 `ProjectStore.save()`
    #: 统一维护。它的用途是**乐观并发**：写之前把"我读到的那一版"交上去（`expect_revision`），
    #: 不一致就**拒写**（而不是静默覆盖别人的写）⇒ 于是"读—改—写"这一下可以很短，
    #: **模型回合不必再被整把锁罩住**。
    revision: int = 0
    #: **暂停的三件只读审计信息**（W25）：谁按的、什么时候、为什么。只在 `status == "paused"` 时有意义；
    #: 继续之后**不清空**（审计要留——"它被暂停过"是事实），语义上只表示"最近一次暂停"。
    paused_by: str = ""
    paused_at: float = 0.0
    paused_reason: str = ""
    created_by: str = CreatedBy.USER.value
    scope: str = "project"          # "project" | "light-task"（轻任务不项目化，见 service）
    coordinator_agent_id: str = ""
    roles: list[Role] = field(default_factory=list)
    agents: list[Agent] = field(default_factory=list)
    assignments: list[Assignment] = field(default_factory=list)
    tasks: list[TaskRecord] = field(default_factory=list)
    artifacts: list[Artifact] = field(default_factory=list)
    messages: list[MessageEvent] = field(default_factory=list)
    proposals: list[PromotionProposal] = field(default_factory=list)
    promotions: list[SkillPromotion] = field(default_factory=list)
    memories: list[MemoryEntry] = field(default_factory=list)
    skill_versions: list[SkillVersion] = field(default_factory=list)
    checkpoints: list[dict[str, Any]] = field(default_factory=list)
    criteria: list[str] = field(default_factory=list)
    #: 这个项目是从哪个**模板**生成的（``coworker.projects.playbook.TEMPLATES`` 的 id）。
    #: B5 新增，**可选**：手起的项目是空串（B1/B3/B4 的行为逐字不变）。
    template_ref: str = ""
    budget: dict[str, Any] = field(default_factory=dict)
    seq: int = 0
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    archived_at: Optional[float] = None
    pinned: bool = False
    pinned_at: float = 0.0
    #: 负责人自行加人的开关（R25②：**默认允许**，但上限 + 可见 + 可撤销 + 只限本项目）。
    coordinator_may_add_members: bool = True
    schema_version: int = SCHEMA_VERSION
    assistant_origin: Optional[AssistantProjectOrigin] = None
    assistant_admission: str = ""
    assistant_source_workspace: str = ""
    assistant_review_member: str = ""
    assistant_execution_policy: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.assistant_origin, dict):
            try:
                self.assistant_origin = AssistantProjectOrigin(**self.assistant_origin)
            except (TypeError, ValueError) as exc:
                raise ProjectError("assistant_project_origin_invalid") from exc
        if self.assistant_origin is not None and not isinstance(self.assistant_origin, AssistantProjectOrigin):
            raise ProjectError("assistant_project_origin_invalid")
        if self.assistant_origin is not None:
            if self.assistant_execution_policy not in {"", "ask", "project-local-trusted"}:
                raise ProjectError("assistant_project_execution_policy_invalid")
            if self.assistant_review_member and (self.agent(self.assistant_review_member) is None
                    or any(t.assignee == self.assistant_review_member for t in self.tasks)):
                raise ProjectError("assistant_project_reviewer_invalid")
            if self.assistant_admission not in {"preparing", "queued", "failed"}:
                raise ProjectError("assistant_project_origin_invalid")
            if len(self.tasks) > 1 or any(a.resident_ref for a in self.agents):
                raise ProjectError("assistant_project_task_binding_invalid")
            for task in self.tasks:
                if task.followup:
                    raise ProjectError("project_followup_assistant_denied")
                if any("judgment_binding" in run for run in task.runs):
                    raise ProjectError("assistant_project_task_binding_invalid")
                if (task.id != self.assistant_origin.task_id
                        or task.project_id != self.id or self.agent(task.assignee) is None
                        or task.assistant_request_id != self.assistant_origin.request_id
                        or task.status not in {"queued", "running", "reported", "interrupted"}):
                    raise ProjectError("assistant_project_task_binding_invalid")
                if (task.status == "queued" and (task.runs or task.report)
                        or task.status != "queued" and (self.assistant_admission != "queued" or not task.runs)
                        or any(not isinstance(r, dict) or not isinstance(r.get("session_id"), str)
                               or r["session_id"].split("#")[:3] != [self.id,
                                   self.assistant_review_member if r.get("purpose") == "review" else task.assignee, task.id]
                               or len(r["session_id"].split("#")) != 4
                               or not re.fullmatch(r"[0-9a-f]{12}", r["session_id"].split("#")[-1])
                               or r.get("status") not in {"running", "reported", "interrupted"} for r in task.runs)):
                    raise ProjectError("assistant_project_attempt_invalid")
                if task.runs and (task.runs[-1]["status"] != task.status
                        or len({r["session_id"] for r in task.runs}) != len(task.runs)
                        or any(r["status"] not in {"reported", "interrupted"} for r in task.runs[:-1])):
                    raise ProjectError("assistant_project_attempt_invalid")
                requests = set()
                for index, run in enumerate(task.runs):
                    cont = run.get("continuation")
                    if run.get("purpose", "implementation") not in {"implementation", "review"}:
                        raise ProjectError("assistant_project_attempt_invalid")
                    if run.get("purpose") == "review":
                        if (not self.assistant_review_member or index == 0 or cont is not None
                                or task.runs[index - 1].get("purpose") == "review"
                                or task.runs[index - 1]["status"] != "reported"
                                or run.get("review_of") != task.runs[index - 1]["session_id"]
                                or not re.fullmatch(r"[0-9a-f]{64}", run.get("source_sha256", ""))):
                            raise ProjectError("assistant_project_review_binding_invalid")
                        continue
                    if index == 0:
                        if cont is not None:
                            raise ProjectError("assistant_project_invalid_continuation")
                        continue
                    if not isinstance(cont, dict) or not isinstance(cont.get("prior_report"), dict):
                        raise ProjectError("assistant_project_invalid_continuation")
                    spec = assistant_continuation_spec(cont.get("request_id"), cont.get("base_attempt"),
                        cont.get("feedback"), cont.get("reviewed_prior_actions"), cont.get("execution_policy"),
                        cont.get("input_files"))
                    if (cont != {**spec, "prior_report": cont["prior_report"]}
                            or cont["base_attempt"] != task.runs[index - 1]["session_id"]
                            or cont["request_id"] in requests
                            or (task.runs[index - 1]["status"] == "interrupted"
                                and cont["reviewed_prior_actions"] is not True)):
                        raise ProjectError("assistant_project_invalid_continuation")
                    requests.add(cont["request_id"])
            if self.assistant_admission == "queued" and len(self.tasks) != 1:
                raise ProjectError("assistant_project_task_binding_invalid")
        elif self.assistant_admission or any(t.assistant_request_id for t in self.tasks):
            raise ProjectError("assistant_project_origin_invalid")
        for task in self.tasks:
            if not task.followup:
                continue
            binding = task.followup
            plan_target = binding.get("target_plan_task_id")
            source = self.task(binding["source_task_id"])
            parts = binding["source_attempt"].split("#")
            if (source is None or source.id == task.id or len(parts) != 4
                    or parts[:3] != [self.id, binding["source_author"], source.id] or not parts[3]
                    or task.project_id != self.id
                    or (plan_target is None and task.created_by != "user")
                    or (plan_target is not None and plan_target != task.id)):
                raise ProjectError("project_followup_source_invalid")
            for run in task.runs:
                if "source_task_specs" in binding:
                    if ("input_task_spec" not in run
                            or run.get("source_input_task_specs") != binding["source_task_specs"]
                            or run.get("source_input_task_specs_sha256") != binding["source_task_specs_sha256"]
                            or run.get("source_input_task_specs_complete") is not binding["source_task_specs_complete"]):
                        raise ProjectError("project_followup_instructions_changed")
                expected = "review" if binding["kind"] == "review" else "implementation"
                if (run.get("purpose") != expected or run.get("source_task_id") != source.id
                        or run.get("review_of") != binding["source_attempt"]
                        or run.get("source_sha256") != binding["source_sha256"]
                        or run.get("source_manifest") != binding["source_manifest"]
                        or run.get("source_report_sha256") != binding["source_report_sha256"]
                        or run.get("supplemental_sha256") != binding["supplemental_sha256"]
                        or run.get("supplemental_manifest") != binding["supplemental_manifest"]
                        or not isinstance(run.get("session_id"), str)
                        or len(run["session_id"].split("#")) != 4
                        or run["session_id"].split("#")[::2] != [self.id, task.id]
                        or run.get("project_member") != run["session_id"].split("#")[1]):
                    raise ProjectError("project_followup_attempt_invalid")
        if not PROJECT_ID_RE.match(self.id or ""):
            raise ProjectError(f"project id 不合法: {self.id!r}")
        if self.status not in {s.value for s in ProjectStatus}:
            raise ProjectError(f"未知项目状态: {self.status!r}")
        if not self.title.strip():
            raise ProjectError("项目必须有标题")

    def storage_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        if self.assistant_origin is None:
            data.pop("assistant_origin")
            data.pop("assistant_admission")
            data.pop("assistant_source_workspace")
            data.pop("assistant_review_member")
            data.pop("assistant_execution_policy")
        for task in data["tasks"]:
            if not task.get("assistant_request_id"):
                task.pop("assistant_request_id", None)
        return data

    def to_dict(self) -> dict[str, Any]:
        """Public projection never exports account/source-session/request material."""
        data = self.storage_dict()
        data.pop("assistant_origin", None)
        data.pop("assistant_source_workspace", None)
        for task in data["tasks"]:
            task.pop("assistant_request_id", None)
            _project_run_judgment_details(task["runs"])
        return data

    # -- 便捷读取 ----------------------------------------------------------
    def agent(self, agent_id: str) -> Optional[Agent]:
        return next((a for a in self.agents if a.id == agent_id), None)

    def task(self, task_id: str) -> Optional[TaskRecord]:
        return next((t for t in self.tasks if t.id == task_id), None)

    def active_assignments(self) -> list[Assignment]:
        return [a for a in self.assignments if a.status == AssignmentStatus.ACTIVE.value]

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Project":
        """把磁盘上的一个项目**完整还原成对象**（含所有嵌套成员/任务/消息）。

        判别式是"读回来还能继续跑"：只还原顶层、把嵌套留成 dict，会在下一次
        ``plan_roles`` / ``dispatch`` 时才炸——那比读的时候就炸更贵。
        """

        data = dict(raw or {})
        data["roles"] = _hydrate(data.get("roles"), Role)
        data["agents"] = _hydrate(data.get("agents"), Agent)
        data["assignments"] = _hydrate(data.get("assignments"), Assignment)
        data["tasks"] = _hydrate(data.get("tasks"), TaskRecord)
        data["artifacts"] = _hydrate(data.get("artifacts"), Artifact)
        data["messages"] = _hydrate(data.get("messages"), MessageEvent)
        data["proposals"] = _hydrate(data.get("proposals"), PromotionProposal)
        data["promotions"] = _hydrate(data.get("promotions"), SkillPromotion)
        data["memories"] = _hydrate(data.get("memories"), MemoryEntry)
        data["skill_versions"] = _hydrate(data.get("skill_versions"), SkillVersion)
        return super().from_dict(data)  # type: ignore[misc,return-value]


@dataclass
class RosterEntry(_Serializable):
    """"我的团队"里的一行（次级视图，R23）。同类项目员工**聚合成一行**防界面被淹。"""

    key: str
    tenure: str
    label: str
    count: int = 1
    archived: int = 0
    domains: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.tenure not in {t.value for t in Tenure}:
            raise ProjectError(f"未知 tenure: {self.tenure!r}")


# ── "这件事该不该项目化"（R25①） ───────────────────────────────────────────
#: 一句话能做完的活**不建项目**。这里给的是**可测的判据**，不是感觉：
#: 需要多个角色 / 多个步骤 / 有产物要验收 / 跨天，才够格成项目。
def project_worthiness(
    *,
    roles_needed: int = 1,
    steps: int = 1,
    deliverables: int = 0,
    needs_acceptance: bool = False,
    single_sentence: bool = False,
) -> tuple[bool, list[str]]:
    """返回 ``(是否该建项目, 理由清单)``。

    门槛故意**低而可解释**：只要有一条"这不是一句话的活"的证据，就建议项目化；
    反之（一句话 + 单角色 + 无产物 + 无需验收）**明确不建议**——轻任务**直接做**。
    """

    reasons: list[str] = []
    if roles_needed > 1:
        reasons.append(f"需要 {roles_needed} 个角色")
    if steps > 1:
        reasons.append(f"需要 {steps} 个步骤")
    if deliverables > 0:
        reasons.append(f"有 {deliverables} 个要交的产物")
    if needs_acceptance:
        reasons.append("产物需要人验收")
    if single_sentence and not reasons:
        return False, ["一句话的活：直接做，不建项目（R25①）"]
    return (bool(reasons), reasons or ["单一动作、无产物、无需验收"])


#: 字段来源表——由 ``python -m coworker.projects fields`` 渲染，
#: 让证据文档里的"字段归并"是**生成的**而不是手抄的（沿用 ``coworker.employees`` 的先例）。
FIELD_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("Project", "新增", "R19 一级对象：原来只有 individual session，没有项目这层"),
    ("Agent.tenure", "新增", "R20/R24 身份与任期分离：resident | project"),
    ("Agent.charter", "新增", "R22 §11.2 员工卡六字段（原来只有 persona tagline）"),
    ("Role", "新增", "R21 岗位是槽不是人；协调者只有 coordinator 一个值"),
    ("Assignment", "新增", "R20 把 Agent 与 Project 缝起来的参与关系表"),
    ("TaskRecord.criteria", "加强", "R18③ 复查是默认——没判据的任务不许标完成"),
    ("TaskRecord.review", "归并语义", "复用 subagents 的 verdict 先例（完成 ≠ 通过）"),
    ("MessageEvent", "新增", "R19 会话间消息是一等事件（可回放、可审计）"),
    ("Artifact.sha256", "新增", "可校验产物；让「谁签的字、依据什么」可查"),
    ("MemoryEntry.layer", "加强", "R22 §11.4 三层记忆物理隔离（原来只有 global/workspace/session）"),
    ("SkillPromotion", "新增", "§11.4 规则 2 单一晋升闸门（干着活不能改共享记忆）"),
    ("PromotionProposal", "新增", "R23 转正提议；B1 只记录不弹窗"),
    ("Project.coordinator_may_add_members", "新增", "R25② 默认允许，但见 service 的上限与可见性"),
)


def field_provenance_text() -> str:
    rows = ["field/object                  判定        来源", "-" * 78]
    for name, verdict, source in FIELD_SOURCES:
        rows.append(f"{name:<30}{verdict:<12}{source}")
    return "\n".join(rows)
