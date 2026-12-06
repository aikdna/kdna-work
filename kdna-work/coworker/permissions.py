"""Permission engine — decides allow / deny / ask-user for each proposed tool call.

Modes: Plan (read-only) · Interactive (auto reads, ask on writes/commands) · Auto
(allow, still path-scoped). Refined by argument patterns (path-under-root, command
prefixes) and a session allowlist. The engine only *decides*; the turn engine routes
`needs_user` decisions to a surface for approval and records the outcome.

Two Phase-0 additions (upgrade plan 2026-09-18 §4.5):

* the **hard floor** — `evaluate` funnels every "allowed" verdict through a single gate
  (`risk.hard_floor_rule`), so no mode, allowlist, session rule, standing rule, risk
  override or approval can *allow* a catastrophic command. The executors and the
  `run_shell` wrapper refuse the same commands again before spawning anything.
* the **approval binding store** — an approval binds the action identity (command, argv,
  cwd, exec-relevant env, executable real path + content hash) and is re-verified
  immediately before execution, so an action edited after approval is refused.

One Phase-2 addition (17l 第二步 / B15, 2026-09-21):

* the **engine permission envelope gate** — a satellite engine self-reports five permission
  classes (``READ / EGRESS / WRITE_LOCAL / EXEC / EXTERNAL``); before the host calls one of that
  engine's tools it must be inside the engine's own declared scope, or the call is refused with
  a named reason. Placed in the funnel next to the hard floor and the protected paths, so no
  mode, allowlist, standing rule or 17k rung can widen it back open. The self-report may only
  *tighten*: this gate never turns a refusal into an allow, and a resolver that returns
  ``allowed=True`` is not honoured. See ``coworker.satellites.permission_envelope``.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import time
import threading
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    from .edge.write_approval import FileCreateSnapshot

# Shell metacharacters that turn one "allowlisted" command into several. Any of these in a
# command disqualifies it from allowlist auto-run — approval is required instead. Covers
# chaining (`;` `&` `&&` `||`), pipes (`|`), redirection (`>` `<`), command substitution
# (`` ` `` `$(`), process substitution / grouping (`(`), and newlines.
_SHELL_OPERATORS = (";", "&", "|", ">", "<", "`", "$(", "(", "\n", "\r")


def _has_shell_operators(command: str) -> bool:
    return any(op in command for op in _SHELL_OPERATORS)

from .risk import (  # re-exported for back-compat (manager.py imports WRITE_TOOLS)
    READ_ONLY_MODE_REFUSED,
    SHELL_TOOL,
    WRITE_TOOLS,
    RiskClass,
    RiskOverrides,
    classify,
    hard_floor_rule,
    is_consequential,
    shell_egress_reason,
)
from .recovery import DEFAULT_BATCH_DELETE_THRESHOLD, batch_delete_reason


class Mode(str, Enum):
    DISCUSS = "discuss"  # read-only conversation: no edits, no planning workflow
    PLAN = (
        "plan"  # read-only + the planning contract (explore → propose_plan → execute)
    )
    INTERACTIVE = "interactive"  # ask for approval (default)
    AUTO = "auto"  # full access
    CUSTOM = "custom"  # interactive + auto-allow the config's `auto_allow` tools


# Modes whose enforcement is read-only. DISCUSS and PLAN share the same gate; they differ
# only in intent — PLAN additionally drives the agent toward a propose_plan approval.
READ_ONLY_MODES = frozenset({Mode.DISCUSS, Mode.PLAN})
EXPLICIT_PROJECT_APPROVAL_TOOLS = frozenset({"delegate_project_task", "continue_project_task"})

# 阶段 17j — why an unattended session cannot simply self-approve an egress call. The wording is
# the card body a person reads later, so it names the class and *why* the class is not guessable.
EGRESS_UNATTENDED_REASON = (
    "unattended session: egress actions are never auto-approved — the destination (URL or "
    "query) is chosen by the model at call time, so nothing here can be pre-authorised; "
    "routed to the Inbox for a person (risk class `egress`, 阶段 17j)"
)

#: **W28 红线①（2026-09-27 第 50 回合）**：**外发类动作永远逐条**——它们**不进入一次授权**
#: （既不入本会话的 `session_allow_*`，也不入会话记录里持久化的 `grants`，重新加载也不放行）。
#: 三类风险里"离开了这台机器"的两类都算（`risk.py` 的定义：`egress`＝目的地由模型挑；
#: `external`＝目的地由宿主配置的已连服务/连接器/MCP）。
OUTBOUND_RISKS = frozenset({RiskClass.EGRESS, RiskClass.EXTERNAL})

#: 机器可读的拒绝原因（审计/卡片的机器侧；**不是**新增的用户可见句子）。
OUTBOUND_NO_STANDING_REASON = (
    "outbound action: never covered by a standing approval (risk class egress/external)"
)


def is_outbound(risk: RiskClass) -> bool:
    """这个风险类是不是"离开了这台机器"（红线① 的判据）。"""
    return risk in OUTBOUND_RISKS


#: **第 51 回合（P1）**：**命令行**层面的外发（`risk.shell_egress_reason` 命中）同样
#: **永远逐条**——它和 `egress`／`external` 一样，不进"一次授权"、不进命令白名单、
#: 不进会话记录里的 `grants`。这一条是**机器可读**的审计原因（**不是**上屏句子）。
OUTBOUND_COMMAND_NO_STANDING_REASON = (
    "outbound shell command: never covered by a standing approval "
    "(URL-bearing or egress program: curl/wget/ssh/git push/...)"
)


#: **W28 红线②（2026-09-27 第 53 回合）**：「致命三件套」那次**再确认**卡上要写的话。
#: 组成＝既有的默认句 `需要你确认` ＋ **Owner W21 原话逐字**「这次要发出去的内容来自外部输入」
#: （**不自创第三种说法**）。它只出现在**那一次**再确认上，不新增常显元素。
EXTERNAL_SOURCE_RECONFIRM_REASON = "需要你确认：这次要发出去的内容来自外部输入"

#: 再确认事件里的机器可读标签（事件的键，**不入持久化载荷**）——供界面/测试区分"那是第几次问"。
EXTERNAL_SOURCE_RECONFIRMATION_TAG = "external_source"


#: Built-in stateless read-only public web research tools.
#: Unlike external connectors (``send_message``, ``publish_report``, MCP/POST actions),
#: shell egress (``curl``/``wget``/``ssh``/``git push``), or shared-browser navigation
#: (which can carry authenticated session cookies), these tools only perform read-only
#: public search/fetch. When a session has NOT read any local private files, credentials,
#: or shell outputs, chaining these tools has no local-private-data exfiltration path.
PUBLIC_READONLY_WEB_TOOLS: frozenset[str] = frozenset(
    {"web_search", "web_fetch", "research"}
)


def is_public_readonly_web_call(
    tool_name: str,
    arguments: dict[str, Any],
    metadata: Any = None,
    overrides: Optional[RiskOverrides] = None,
) -> bool:
    """Return True ONLY for built-in stateless read-only public web research calls.

    Fail-closed: returns False for any connector/MCP tool, any tool declaring
    ``requires_approval=True``, any tool whose effective risk is not ``RiskClass.EGRESS``,
    shared-browser tools (may carry authenticated cookies), and shell egress.
    """
    lowered = str(tool_name or "").strip().lower()
    if lowered not in PUBLIC_READONLY_WEB_TOOLS:
        return False
    if bool(getattr(metadata, "requires_approval", False)):
        return False
    if getattr(metadata, "category", "") in {"connector", "mcp"}:
        return False
    return classify(lowered, metadata, overrides, arguments=arguments) is RiskClass.EGRESS


def is_outbound_call(
    tool_name: str,
    arguments: dict[str, Any],
    metadata: Any = None,
    overrides: Optional[RiskOverrides] = None,
) -> bool:
    """这个**动作**是不是外发？—— 红线① 与红线② 共用同一套判据：
    风险类 `egress`／`external`，**或**命令行带出网意图（第 51 回合那一档）。
    """
    risk = classify(tool_name, metadata, overrides, arguments=arguments)
    if risk is RiskClass.EXEC or tool_name == SHELL_TOOL:
        command = proposed_command(tool_name, arguments)
        if command and shell_egress_reason(command) is not None:
            return True
    return is_outbound(risk)


@dataclass
class Decision:
    allowed: bool
    reason: str = ""
    needs_user: bool = False  # True → surface should prompt the user for approval
    # Set when a task-scoped standing rule allowed the call ("tool → target") so the
    # engine can audit the exact rule and the tool card can say so (§25).
    rule: str = ""
    # 阶段 17k：哪一级授权让这次调用通过（``once`` / ``standing`` / ``allowlist``）。
    # 空串 = 不是阶梯放的。工具卡与审计凭这一格说清"这次为什么没问你"。
    rung: str = ""
    # Set when the hard floor, not the mode, produced this verdict. Non-empty means the
    # call is refused in every mode and no approval can unlock it.
    hard_floor: str = ""
    # Set when 阶段 17i's protected-path layer produced this verdict. Like `hard_floor` it is
    # terminal (no mode, allowlist, standing rule or approval unlocks it), but it is *not* the
    # catastrophic-command floor: it names a read-only surface (`.git` / `.agents` / `.codex`).
    protected_path: str = ""
    # Set when 阶段 17l 第二步's engine permission envelope produced this verdict: the satellite
    # engine whose tool is being called declared a permission envelope (five classes) that does
    # NOT cover this call. Like `hard_floor` / `protected_path` it is terminal — the engine's own
    # self-report may only *tighten*, so no mode, allowlist, standing rule, 17k rung or approval
    # can widen it back open.
    engine_envelope: str = ""
    # Set when the sandbox the command would actually run in is measured to lack the capability its
    # head needs (WG-08). Like the three above it is terminal — no approval could have made the
    # command run, so the funnel refuses *instead of* interrupting the person with a card.
    sandbox_capability: str = ""
    # **「同类覆盖」档（W21 第三句 · 第 221 件）**：非空 ⇒ 这次是**同任务里人点过一次
    # 「始终允许此命令」**之后、由**同类形状**自动放行的，值＝那条形状（`程序 ｜ 子命令 ｜
    # 选项签名 ｜ 位置参数个数`）。引擎凭它落一行 `same_class_auto_allowed` 的**账**
    # （W21 §4）——**⛔ 它不进 `rule`**：那一条会给工具卡挂上"常设审批"徽标，属界面形状。
    same_class: str = ""


def standing_rule_candidate(
    tool_name: str,
    arguments: dict[str, Any],
    metadata: Any = None,
    overrides: Optional[RiskOverrides] = None,
) -> Optional[str]:
    """The target value iff this call is eligible for a task-scoped standing rule
    (UX-DECISIONS §25): external-risk only (never exec/write-local — shell asks forever),
    the tool must declare a target argument, and the call must actually name a target.
    Returns None otherwise — ineligible calls keep parking approvals as today."""
    from .connectors.tool_defs import target_arg_for

    if classify(tool_name, metadata, overrides) is not RiskClass.EXTERNAL:
        return None
    arg = target_arg_for(tool_name)
    if arg is None:
        return None
    value = str((arguments or {}).get(arg) or "").strip()
    return value or None


@dataclass
class PermissionEngine:
    workspace_root: Path
    mode: Mode = Mode.INTERACTIVE
    allowed_commands: list[str] = field(default_factory=list)
    auto_allow_tools: set[str] = field(default_factory=set)
    session_allow_tools: set[str] = field(default_factory=set)
    session_allow_commands: set[str] = field(default_factory=set)
    # Task-scoped standing rules (§25): {tool: {allowed targets}}, seeded from the owning
    # ScheduledTask's target-shaped entries. Kept by reference and re-read every check, so a
    # rule minted mid-run ("Allow every time") applies to the run's next call too.
    task_rules: dict[str, set[str]] = field(default_factory=dict)
    # User-local risk override resolver (Phase 2). None → use the base classification.
    risk_overrides: Optional[RiskOverrides] = None
    # 阶段 17k 授权阶梯（B8-A）：把一次批准升格成常设规则 / 白名单之后，这一格回答
    # "在册规则里有没有一条命中"。None → 阶梯不参与（行为与 B7 逐字相同）。
    # **它只能让"问人"变成"放行"**：硬底线、受保护路径、只读模式、无人值守出网都在
    # `_decide`/_evaluate 更早的位置返回了，所以阶梯拿不到那几种场合。
    approval_resolver: Optional[Callable[[str, Any, dict[str, Any]], Any]] = None
    # 阶段 17l 第二步（B15）引擎权限强制点：宿主在调用某台**卫星引擎**的工具之前，先按它自报的
    # `permissions` 五类判这次调用在不在声明里。None → 本格不参与（没有在册引擎时行为不变）。
    # **它只能拒**：callable 返回的判决若写 allowed=True，本漏斗**不采纳**（见 `evaluate`），
    # 所以一个写错方向的 resolver 不可能变成新的放行口；它返回 None = 不归它管 / 落在声明内。
    engine_envelope: Optional[Callable[[str, dict[str, Any], Any], Any]] = None
    # Track G · WG-08 后续（Owner 摩擦预算 2026-09-25，执行口径 2）：**注定会被拒的命令不该先出卡**。
    # 这一格回答"这条命令在将要执行它的那个沙箱里缺不缺能力"（接 `SandboxedLocalExecutor.
    # capability_gap`，与执行器拒绝用的是**同一个判据**）；None = 没有沙箱结论（容器后端、无沙箱工具、
    # 非 shell 调用），本格不参与，行为与改前逐字相同。**它只能把"问人"变成"拒绝"**：硬底线、
    # 受保护路径、引擎声明都在更外层返回，只读模式 / 已授权路径都在 `_decide` 里放行，本格碰不到；
    # callable 抛错时保持"问人"（fail closed = 既不静默放行，也不静默拒绝）。
    sandbox_gap: Optional[Callable[[str], Any]] = None
    #: **受限执行档（候选 C1 · 第 173 件）**：`True` ⇒ 受限档里那批**只读**命令免掉逐条审批。
    #: **默认 `False`** ⇒ **今天行为逐字不变**（同一条命令照旧要卡）。一键关＝把它设回 `False`。
    sandbox_auto_run: bool = False
    #: **第二档（第 174 件）**：受限档内的**工作区内写**（`mkdir`／`cp`／`mv`／`touch`，且每个
    #: 非开关参数都解析在工作区内）。**默认 `False`** ⇒ 与今天逐字相同（在第一档之上再加一层）。
    sandbox_auto_write: bool = False
    #: 这个会话**实际跑在受限档里吗**（由执行器回答；`None` ⇒ 本格不参与，行为与今天相同）。
    sandbox_backed: Optional[Callable[[], bool]] = None
    #: **「同类覆盖」层（W21 第三句 · 第 221 件）**：`True` ⇒ 人点过「始终允许此命令」的那条执行命令
    #: **按"同类"记一笔**（`task_class_grants`），于是**同任务里再来一条同类的执行命令不再出卡**。
    #: **默认 `False`** ⇒ **今天行为逐字不变**（同一条命令照旧要卡）；**一键关**＝设回 `False`。
    #: 键＝（工具, 风险类, 命令/参数形状），判据在 `coworker/same_class_exec.py`（外发／删除／改结构／
    #: 解密与凭据／解释器／shell 操作符一律不进）。与上面四族同形：**只能把"问人"变成"放行"** ——
    #: 硬底线／受保护路径／无人值守 egress 都在 `evaluate` 更外层，`_decide` 里它也只认白名单里的形状。
    same_class_exec: bool = False
    # Authorization keys include shape, canonical workspace, execution-attempt
    # identity and system executable identities. Syntax-only keys cannot match.
    task_class_grants: set[tuple[str, ...]] = field(default_factory=set)
    # Same-class grants are per execution attempt; exact session grants remain separate.
    task_scope: str = field(default_factory=lambda: uuid.uuid4().hex)
    shell_scope_context: Optional[Callable[[], tuple[str, dict[str, str]]]] = None
    # Shared, possibly-mutable list of roots (RootDir-like / dicts). When omitted, the single
    # `workspace_root` is the sole writable root (back-compat). Kept by reference and re-read on
    # every check, so runtime add/remove of folders takes effect without rebuilding the engine.
    roots: Optional[list] = None
    # 阶段 11 recoverability (benchmark L2): a delete that names more than this many paths at
    # once is escalated to an explicit confirmation, even in a mode that would auto-allow the
    # command. Deterministic and model-free, so it can run on every check. It can only make a
    # decision stricter (add a prompt) — never turn a refusal into a run.
    batch_delete_threshold: int = DEFAULT_BATCH_DELETE_THRESHOLD
    # 阶段 17j: are this session's approvals **deferred** — parked in the Inbox for later instead
    # of answered inline by a live person at the keyboard? True for a scheduled / event-triggered
    # run, a background or resumed run, and a desktop session with Unattended on. It only ever
    # makes a decision stricter: an unattended session must not *auto-approve* an `egress` call,
    # because the whole hazard of that class is that nobody sees what left the machine.
    unattended: bool = False
    # Host-installed capability for one explicitly approved project. It is not a
    # global mode or a model-controlled allowlist; its validator runs per call.
    project_authority_resolver: Optional[Callable[[str, dict[str, Any], Any], Any]] = None
    # WF-22 (Owner 2026-09-25): the folder the *user* granted this session by answering the
    # directory card. That answer is a scope decision, so it also answers the approval question
    # for writes inside it and for read-only / contained-creator commands that name it — instead
    # of asking again for each action ("one file cost five cards"). Installed by the host from the
    # session's user-added roots; like the project authority it is a capability, not a mode: the
    # read-only modes, the path scoping, the hard floor and the protected paths all run earlier.
    directory_authority: Optional[Callable[[str, dict[str, Any], Any], Any]] = None
    # W21 §8/§8.1（第 55 回合）：**回给本回合发起人本人**这一格。`send_message` 且目标就是
    # **本回合入站那条消息所在的私聊对话** ⇒ 按"写"处理（默认档自动，**留账**）；其余一律逐条。
    # 与上面三族同一形状：宿主注入的授权，**只能把"问人"变成"放行"**，位置也相同（在只读模式／
    # 路径约束／项目具名工具**之后**，在各模式与白名单**之前**）。判定在 `coworker/reply_origin.py`；
    # `origin` 由**引擎**持有（属于这一轮，不属于权限策略对象），钩子在判定时读它。
    reply_authority: Optional[Callable[[str, dict[str, Any], Any], Any]] = None
    # W21 三档（第 57 回合）：**这一格只把"写＝自动（限本任务）"落进判定**——
    # 由 `coworker/permission_tiers.py` 的矩阵算出来，宿主（引擎）在**配了档位**时才装。
    # 与上面四族同形状：**只能把"问人"变成"放行"**；**外发那一格永远不返回**（红线）。
    tier_authority: Optional[Callable[[str, dict[str, Any], Any], Any]] = None
    # 930 第 02 线（2026-09-30）：**具名有界工作授权合同**。宿主在用户明确批准一次具名工作
    # （project ＋ member ＋ 真实 task/attempt）之后装上 `coworker/bounded_work.py` 那一格；
    # **作用域＝本次执行尝试**（绑定安装时的 `task_scope`，`end_task_scope` 即失效）。
    # 与上面几族同形状：**只能把"问人"变成"放行"**；硬底线／受保护路径／只读模式／无人值守
    # 外发都在更外层，本格够不着；**外发（egress/external/命令带出网意图）永远逐条**。
    # **它不是**"一次允许"的升格：本格只认具名工作合同，与 `session_allow_*`／`task_class_grants`
    # 互不相干，也不写进它们。
    work_contract_resolver: Optional[Callable[[str, dict[str, Any], Any], Any]] = None

    def __post_init__(self) -> None:
        self.workspace_root = Path(self.workspace_root).expanduser().resolve()
        self.auto_allow_tools = set(self.auto_allow_tools)
        if self.roots is None:
            self.roots = [{"path": self.workspace_root, "writable": True}]

    def _resolved_roots(self) -> list[tuple[Path, bool]]:
        out: list[tuple[Path, bool]] = []
        for r in self.roots or []:
            if isinstance(r, dict):
                p, w = r["path"], bool(r.get("writable", False))
            elif isinstance(r, (str, Path)):
                p, w = r, True
            else:  # duck-typed RootDir-like
                p, w = getattr(r, "path"), bool(getattr(r, "writable", False))
            out.append((Path(p).expanduser().resolve(), w))
        return out

    def writable_roots(self) -> list[Path]:
        """The folders this engine may write in, resolved — the same list every path check uses.

        Public because the risk tier (``coworker/review_tiers.py``) answers "is this write
        outside everything we were granted" from the *same* set the permission engine enforces:
        two independently-derived notions of "inside the workspace" would drift, and the drift
        would be a silent widening of the tier's own middle band.
        """
        return [path for path, writable in self.resolved_roots() if writable]

    def resolved_roots(self) -> list[tuple[Path, bool]]:
        """Every granted folder with its writability, resolved — the engine's own definition.

        The second public reader (Track G · G3 ②: the sandbox profile takes exactly this list, so
        its write set and the path checks' write set are the same set by construction) — hence one
        accessor rather than a third way to spell "inside the workspace".
        """
        return self._resolved_roots()

    def evaluate(
        self, tool_name: str, arguments: dict[str, Any], metadata: Any = None
    ) -> Decision:
        """Public verdict. Every "allowed" answer produced by :meth:`_decide` passes the
        hard-floor gate first, so the gate cannot be skipped by adding a new allow path."""
        # 阶段 17i 受保护路径: a *terminal* refusal that runs before anything else, so no mode /
        # allowlist / session grant / standing rule / approval can open a read-only surface
        # (`.git` / `.agents` / `.codex` inside a writable root). Placed here — the single funnel
        # every verdict passes through — for the same reason the hard floor is: a new allow path
        # added to `_decide` must not be able to bypass it.
        protected = self._protected_path_reason(tool_name, arguments or {})
        if protected is not None:
            return Decision(
                False, protected, needs_user=False, protected_path=protected
            )
        # 阶段 17l 第二步（B15）引擎权限强制点 —— 与硬底线 / 受保护路径同位置：放在
        # `_decide` 之前，所以 mode、会话允许列表、任务常设规则、17k 授权阶梯都够不着它。
        # 这里**只采纳拒绝**：resolver 返回 allowed=True（或 None）都当作"本格没意见"，
        # 继续走原来的漏斗 —— 引擎的自报因此只能收紧，不能放宽。
        if self.engine_envelope is not None:
            envelope = self.engine_envelope(tool_name, arguments or {}, metadata)
            envelope_allowed = getattr(envelope, "allowed", None)
            if envelope is not None and envelope_allowed is False:
                reason = str(
                    getattr(envelope, "text", "")
                    or getattr(envelope, "reason", "")
                    or "engine permission envelope refused this call"
                )
                return Decision(
                    False,
                    reason,
                    needs_user=False,
                    engine_envelope=str(
                        getattr(envelope, "reason", "") or "engine_permission_refused"
                    ),
                )
        decision = self._decide(tool_name, arguments, metadata)
        if decision.allowed:
            # 阶段 17j — the egress gate, in the funnel for the same reason the hard floor and
            # the protected paths are: `_decide`'s allow paths (`Mode.AUTO`, a session
            # allowlist, a config `auto_allow`, a custom mode) must not be able to skip it. It
            # can only turn an *allow* into an *ask* — a terminal refusal returned above (hard
            # floor, protected path) is untouched, and nothing here can unlock one.
            if self.unattended and classify(
                tool_name, metadata, self.risk_overrides, arguments=arguments
            ) is RiskClass.EGRESS:
                return Decision(
                    False, EGRESS_UNATTENDED_REASON, needs_user=True
                )
            prop = self._proposed_command(tool_name, arguments)
            if prop is not None:
                floor = hard_floor_rule(prop)
                if floor is not None:
                    return Decision(
                        False,
                        f"hard floor: {floor.id} — {floor.description}; refused in every "
                        f"mode and not overridable by configuration or approval",
                        needs_user=False,
                        hard_floor=floor.id,
                    )
                # Recoverability (阶段 11): a bulk delete is not refused, but it cannot slip
                # past the human either — it is escalated to a confirmation the same way an
                # unlisted command is. Placed after the hard floor so a floored command keeps
                # its terminal, non-promptable refusal.
                bulk = batch_delete_reason(prop, self.batch_delete_threshold)
                if bulk is not None:
                    # 阶段 11 补齐（G2 ②）: the card is the one moment when "can this be put back?"
                    # can still change the answer, so the person deciding a bulk delete is told
                    # which it is. Shape-only (this check has no cwd and never touches the store),
                    # and it is an added clause — the gate itself is unchanged.
                    from .recovery_delete_signal import card_clause

                    return Decision(
                        False, f"批量删除：{bulk}{card_clause(prop)}", needs_user=True
                    )
        # Track G · WG-08 后续（Owner 摩擦预算 2026-09-25，执行口径 2）：**注定会被拒的卡本身就是一次
        # 不该发生的打断**。到这一格只剩"要问人"的判决（放行在上面各条已返回，硬底线 / 受保护路径 /
        # 引擎声明 / 只读模式都是更早的终局判决），于是问一次执行器：这条命令在将要跑它的那个沙箱里
        # 缺不缺能力？缺 → 直接给"点名拒绝＋下一步"（沿用 `sandbox_capabilities.refusal_sentence` 的
        # 同一句人话），**不出卡**。方向只有一个：把"问"收紧成"拒"，它碰不到任何既有拒绝，也不会
        # 让任何调用变宽松（真正的执行仍由执行器再拒一次，见 `SandboxedLocalExecutor.run`）。
        if decision.needs_user and self.sandbox_gap is not None:
            prop = self._proposed_command(tool_name, arguments)
            if prop:
                try:
                    gap = self.sandbox_gap(prop)
                except Exception:  # noqa: BLE001 — no measurement means the card stays
                    gap = None
                if gap:
                    from .tools.sandbox_capabilities import refusal_sentence

                    raw = (
                        gap.get("capability") if isinstance(gap, dict)
                        else getattr(gap, "capability", "")
                    )
                    capability = str(raw or "")
                    return Decision(
                        False,
                        refusal_sentence(gap),
                        needs_user=False,
                        sandbox_capability=capability,
                    )
        return decision

    def _protected_path_reason(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> Optional[str]:
        """The 阶段 17i refusal reason for this call, or ``None`` when nothing is protected.

        Two shapes are checked: the four file-write tools (their targets come from the shared
        ``recovery.write_targets`` parse, so the files we refuse to write are exactly the files
        we would have snapshotted), and ``run_shell`` (best-effort second line — see
        ``protected_paths.SHELL_PROTECTED_COVERAGE``). Reads are deliberately untouched: the
        protected surface is read-only, not unreadable.
        """
        from .protected_paths import (  # local import keeps the module graph acyclic
            protected_write_reason,
            shell_write_reason,
        )
        from .risk import WRITE_TOOLS

        roots = [p for p, writable in self._resolved_roots() if writable]
        if not roots:
            return None
        if tool_name in WRITE_TOOLS:
            return protected_write_reason(
                tool_name, arguments, roots=roots, base_dir=roots[0]
            )
        if tool_name in {SHELL_TOOL, "execute_goal"}:
            command = self._proposed_command(tool_name, arguments)
            if isinstance(command, str) and command.strip():
                return shell_write_reason(
                    command, cwd=self.workspace_root, roots=roots
                )
        return None

    def _proposed_command(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> Optional[str]:
        roots = self._resolved_roots()
        live_root = roots[0][0] if roots else self.workspace_root
        cmd = proposed_command(tool_name, arguments, workspace_root=live_root)
        if cmd is None and live_root != self.workspace_root:
            cmd = proposed_command(
                tool_name, arguments, workspace_root=self.workspace_root
            )
        return cmd

    def _decide(
        self, tool_name: str, arguments: dict[str, Any], metadata: Any = None
    ) -> Decision:
        arguments = arguments or {}
        is_connector = getattr(metadata, "category", "") == "connector"
        is_mcp = getattr(metadata, "category", "") == "mcp"
        approval_required = bool(getattr(metadata, "requires_approval", False))
        prop_cmd = self._proposed_command(tool_name, arguments)
        risk = classify(tool_name, metadata, self.risk_overrides, arguments=arguments)
        if tool_name == "execute_goal" and prop_cmd is not None:
            risk = RiskClass.EXEC
        is_write = risk is RiskClass.WRITE_LOCAL
        is_shell = risk is RiskClass.EXEC
        consequential = is_consequential(risk)
        # **第 51 回合（P1）**：`run_shell` 这条命令行**带不带出网意图**（`risk.shell_egress_reason`
        # ——URL／出网程序名／`git push` 之类的子命令）。按 `proposed_command` 取命令行，所以它和
        # 硬底线一样**不认风险覆盖**：把 `run_shell` 覆盖成 read 也躲不开这一格。
        shell_command = (
            prop_cmd
            if (is_shell or tool_name == SHELL_TOOL)
            else None
        )
        shell_outbound = shell_egress_reason(shell_command) if shell_command else None

        # Discuss / plan modes: read-only. `egress` is exempt *only* where the channel itself is
        # declared non-gating (the built-in fetch/search tools carry `requires_approval=False`):
        # reading a public URL does not change this machine. An MCP egress tool that is itself
        # gated keeps the very same refusal it had while it classified as `external` (阶段 17j —
        # the exemption is for reads-that-leave, not for a gate the host did not declare away).
        read_only_refused = risk in READ_ONLY_MODE_REFUSED or (
            risk is RiskClass.EGRESS and approval_required
        )
        if self.mode in READ_ONLY_MODES and read_only_refused:
            return Decision(
                False, f"{self.mode.value} mode is read-only", needs_user=False
            )

        # Path scoping for writes that name a path (all modes): must land in a writable root.
        if is_write:
            path = arguments.get("path")
            if path is not None and not self._under_writable_root(path):
                return Decision(False, f"path is not in a writable directory: {path}")

        # Each project/continuation names a new immutable scope. A previous tool-
        # name grant or AUTO mode must not authorize a different project silently.
        if tool_name in EXPLICIT_PROJECT_APPROVAL_TOOLS:
            if self.mode in READ_ONLY_MODES:
                return Decision(False, f"{self.mode.value} mode is read-only")
            return Decision(False, "new project scope needs your approval", needs_user=True)

        # ── 第 51 回合（P1）：**命令层面的外发**落进红线①（外发永远逐条）────────────────
        # 位置在这里是刻意的：它在**项目常设授权／文件夹常设授权／命令白名单／会话"始终允许"／
        # 任务规则／17k 阶梯／配置自动放行**之前，所以这些"一次授权"族一个都盖不住它；
        # 而它在只读模式、路径越界、项目具名工具之后，那些终局判决的形态不受影响。
        # `Mode.AUTO`（full access）是用户显式选的"不问"模式——与工具侧 egress 同口径，
        # **不在本闸门内**（硬底线在漏斗里仍然管住它）。
        # 底线的形态保持不变：命中硬底线 ⇒ 终局拒绝（不问人），否则 ⇒ 逐条问人。
        if shell_outbound is not None and self.mode is not Mode.AUTO:
            floor = hard_floor_rule(shell_command or "")
            if floor is not None:
                return Decision(
                    False,
                    f"hard floor: {floor.id} — {floor.description}; refused in every "
                    f"mode and not overridable by configuration or approval",
                    needs_user=False,
                    hard_floor=floor.id,
                )
            return Decision(False, "需要你确认", needs_user=True)

        # Non-consequential tools always run.
        if not consequential and not (is_mcp and approval_required):
            return Decision(True, "low risk")

        if self.project_authority_resolver is not None:
            project = self.project_authority_resolver(tool_name, arguments, metadata)
            if project is not None:
                return project

        # 930 第 02 线（2026-09-30）：**具名有界工作授权合同**。位置与 `project_authority_resolver`
        # 相邻（都在只读模式、路径越界、具名项目工具**之后**，在各模式/白名单**之前**），所以它
        # 只能把"问人"变成"放行"；`bounded_work` 自己再挡一次外发与删除。作用域＝本次执行尝试，
        # 由 `bounded_work.BoundedWorkAuthority.active` 用 `task_scope` 复核。
        if self.work_contract_resolver is not None:
            bounded = self.work_contract_resolver(tool_name, arguments, metadata)
            if bounded is not None:
                return bounded

        # WF-22: the folder grant the person already gave. Placed here — after the read-only modes,
        # the write path scoping and the explicit project-scope tools, and before the mode/allowlist
        # shortcuts — so it can only turn "ask" into "run inside the folder you named".
        if self.directory_authority is not None:
            granted = self.directory_authority(tool_name, arguments, metadata)
            if granted is not None:
                return granted

        # W21 §8/§8.1（第 55 回合）：**回给本回合发起人本人**（私聊、同一个对话）⇒ 按"写"处理。
        # 放在这里与上面两族同理：只能把"问人"变成"放行"，且**判不准就返回 None ⇒ 照旧逐条**。
        # 红线①／红线② 不受影响：这一格只认"发回发起人自己的私聊"，其它外发仍然逐条。
        if self.reply_authority is not None:
            reply = self.reply_authority(tool_name, arguments, metadata)
            if reply is not None:
                return reply

        # W21 三档（第 57 回合）：**写＝自动（限本任务）**这一格。只认写类动作，且
        # **删除与改项目结构不在内**（`permission_tiers.write_auto_allow` 直接返回 None）；
        # **外发那一格在这一层永远拿不到**（矩阵里 egress 恒为 `ask`，且导入时已断言）。
        if self.tier_authority is not None:
            tier_allowed = self.tier_authority(tool_name, arguments, metadata)
            if tier_allowed is not None:
                return tier_allowed

        # Full access.
        if self.mode is Mode.AUTO:
            return Decision(True, "full access")

        if is_mcp and not approval_required:
            return Decision(True, "MCP service approved by configuration")

        # 阶段 17j — attended egress is deliberately NOT a new prompt: the fetch tools declare
        # `requires_approval=False` on purpose (§36 "reads never gate" for the browser channels
        # too), so asking here would contradict the tool's own declaration and put a card in
        # front of every research fetch. What the class buys is the *unattended* gate (the funnel
        # in `evaluate`); the `not approval_required` half keeps a gated MCP tool asking as it
        # does today.
        if risk is RiskClass.EGRESS and not approval_required:
            return Decision(True, "egress (attended session)")

        # interactive / custom: allowlists (never auto-allow execute_goal via shell allowlist).
        if is_shell and tool_name == SHELL_TOOL:
            command = str(arguments.get("command", ""))
            if self._command_allowed(command):
                return Decision(True, "command on allowlist")
            if command and command in self.session_allow_commands:
                return Decision(True, "command allowed for session")
            # **受限执行档（候选 C1 · 第 173 件）**：**只可能把"要不要问"变宽松**，
            # 且**只在三件事同时成立**时：① 档开着（**默认关**）；② 这个会话**真在受限档里**
            # （由执行器回答）；③ 命令命中 `sandbox_auto.AUTO_RUN_PREFIXES` 的**窄名单**
            # （只读、argv 精确前缀、**无 shell 操作符、无出网意图**）。
            # 位置刻意放在这里：**在所有终端拒绝之后**（硬底线／受保护路径／无人值守 egress
            # 都在 `_decide` 之外或更早返回），**且用同一条 `shell_outbound` 再挡一次红线①** ⇒
            # 它**不可能**覆盖"外发永远单独问"。
            if (self.sandbox_auto_run and not shell_outbound
                    and self.sandbox_backed is not None):
                from .sandbox_auto import auto_run_reason

                reason = auto_run_reason(
                    command, sandboxed=bool(self.sandbox_backed()),
                    workspace=self.workspace_root,
                )
                if reason:
                    return Decision(True, reason)
            # **第二档（第 174 件）**：受限档内的**工作区内写**。同一套硬门，**再加"路径全在
            # 工作区内"那一条**（含通配不放）；`rm`／`chmod`／`ln`／就地覆写**不在名单里**
            # ⇒ 它们照旧走审批（**删除仍走它既有的升级路径**）。
            if (self.sandbox_auto_write and not shell_outbound
                    and self.sandbox_backed is not None):
                from .sandbox_auto import auto_run_write_reason

                reason = auto_run_write_reason(
                    command, sandboxed=bool(self.sandbox_backed()),
                    workspace=self.workspace_root)
                if reason:
                    return Decision(True, reason)
            # **「同类覆盖」层（W21 第三句 · 第 221 件）**：**人点过一次「始终允许此命令」**之后，
            # **同任务里同类的执行命令**不再逐条（键＝（工具, 风险类, 命令/参数形状））。
            # 位置与上面两档同理：**在所有终局拒绝之后**（硬底线／受保护路径／无人值守 egress 都在
            # `evaluate` 的更外层或更早返回），而且**外发／删除／改结构／解密与凭据在"记"与"判"两侧
            # 都被排除**（`same_class_exec.exclusion_reason`）⇒ 它**不可能**覆盖"外发永远单独问"。
            # **默认关**（`same_class_exec=False`）⇒ 逐字回到今天。
            if self.same_class_exec:
                from .same_class_exec import SAME_CLASS_REASON

                key = self.same_class_key(command) if not arguments.get("run_in_background") else None
                if key is not None and key in self.task_class_grants:
                    return Decision(
                        True,
                        SAME_CLASS_REASON,
                        same_class=key[2],
                    )
        # **W28 红线①**：一次授权**不许**覆盖外发类——`egress`／`external` 永远逐条。
        # 这条放在"会话白名单"这一格上：`allow_tool_for_session` 那边也拒绝记录（两道都挡住，
        # 免得旧记录或别的入口把外发塞进来）。
        if (tool_name in self.session_allow_tools and not is_connector
                and not is_outbound(risk)):
            return Decision(True, "tool allowed for session")

        # Task-scoped standing rules (§25): tool + exact target, owned by the automation.
        # Deliberately NOT subject to the connector exclusion above — the exact-target
        # binding is what makes auto-allowing a connector tool safe. Never for exec risk
        # (candidate extraction is external-risk-only), and additive on top of the mode:
        # read-only modes already returned before this point.
        if tool_name in self.task_rules:
            target = standing_rule_candidate(
                tool_name, arguments, metadata, self.risk_overrides
            )
            if target and target in self.task_rules[tool_name]:
                rule = f"{tool_name} → {target}"
                return Decision(True, f"allowed by standing rule: {rule}", rule=rule)

        # 阶段 17k —— 授权阶梯（B8-A）：人把一次批准升格成常设规则/白名单之后，
        # 同一类、同一个具名目的地的下一次调用在这里放行，不再每次点一遍。
        # 位置在这一格的原因：它放在只读模式、路径越界、连接器白名单、会话/任务规则
        # **之后**，所以阶梯只能把「需要你确认」变宽松；它一处已有拒绝都碰不到
        # （`evaluate` 的硬底线、受保护路径、无人值守出网都在更外层）。阶梯自己也不认
        # exec / write_local（permissions.approval.ladder.MAX_RUNG），命令类永远回到审批。
        if self.approval_resolver is not None:
            verdict = self.approval_resolver(tool_name, risk, arguments)
            if verdict is not None and getattr(verdict, "allowed", False):
                return Decision(
                    True,
                    str(getattr(verdict, "reason", "") or "allowed by approval ladder"),
                    rule=str(getattr(verdict, "rule", "") or ""),
                    rung=str(getattr(verdict, "rung", "") or ""),
                )

        # Custom mode auto-approves the configured tools.
        if self.mode is Mode.CUSTOM and tool_name in self.auto_allow_tools:
            return Decision(True, "auto-allowed by config")

        # Otherwise: ask the user.
        # R3-a (2026-09-26): this sentence is not card-only — the audit row carries the same
        # `decision.reason` verbatim (`engine.py` `_audit(..., reason=decision.reason)` →
        # `AuditView.tsx`), so it has to be the product's own language instead of the English
        # boilerplate the card used to hide by literal string matching.
        return Decision(False, "需要你确认", needs_user=True)

    # -- session memory ---------------------------------------------------------
    def allow_tool_for_session(self, tool_name: str, metadata: Any = None) -> bool:
        """记一条"一次授权"。**W28 红线①**：**外发类（egress/external）不记**——
        它们永远逐条问（返回 ``False``；调用方据此知道"这次记住"没生效）。

        ``metadata`` 可省（省了就用名字分类——内置那张 `EGRESS_TOOLS` 表足够认出外发渠道）。
        """
        if tool_name in EXPLICIT_PROJECT_APPROVAL_TOOLS:
            return False
        if is_outbound(classify(tool_name, metadata, self.risk_overrides)):
            return False
        self.session_allow_tools.add(tool_name)
        return True

    def allow_command_for_session(self, command: str) -> bool:
        """记一条"始终允许此命令"。**第 51 回合（P1）**：**带出网意图的命令不记**——
        它永远逐条问（返回 ``False``；调用方据此知道"这次记住"没生效）。

        判据与 `_decide` 的同一格共用一处实现（`risk.shell_egress_reason`）。
        """
        if not command:
            return False
        if shell_egress_reason(command) is not None:
            return False
        self.session_allow_commands.add(command)
        # **「同类覆盖」层（W21 第三句 · 第 221 件，默认关）**：人点的这一笔**也按"同类"记一笔**
        # —— ⛔ 只记"能进同类覆盖"的那些命令（外发／删除／改结构／解密与凭据／解释器／硬底线一律
        # 不记，判据在 `same_class_exec.exclusion_reason`）。**返回值一个字节没改**：记不上＝照旧逐条。
        if self.same_class_exec:
            key = self.same_class_key(command)
            if key is not None:
                self.task_class_grants.add(key)
        return True

    def begin_task_scope(self) -> None:
        """Start a bounded execution attempt, never reusing another attempt's classes."""
        self.task_class_grants.clear()
        self.task_scope = uuid.uuid4().hex

    def end_task_scope(self) -> None:
        self.task_class_grants.clear()
        self.task_scope = ""

    def scoped_shell_context(self) -> tuple[str, dict[str, str]]:
        if self.shell_scope_context is not None:
            return self.shell_scope_context()
        # Direct policy users have no persistent executor; their workspace is cwd.
        import os
        return str(self.workspace_root), {"PATH": os.environ.get("PATH", "")}

    def same_class_key(self, command: str) -> Optional[tuple[str, ...]]:
        from .same_class_exec import scoped_coverage_key

        if not self.task_scope:
            return None
        try:
            cwd, env = self.scoped_shell_context()
            return scoped_coverage_key(command, workspace=self.workspace_root,
                                       task_scope=self.task_scope, cwd=cwd, env=env)
        except Exception:
            return None  # unavailable executor scope cannot mint or reuse a grant

    # -- helpers ----------------------------------------------------------------
    def _candidate(self, path: str) -> Path:
        # Relative paths resolve against the primary (workspace_root); absolute/`~` taken as-is.
        p = Path(path).expanduser()
        return p.resolve() if p.is_absolute() else (self.workspace_root / p).resolve()

    def _under_root(self, path: str) -> bool:
        candidate = self._candidate(path)
        for rp, _ in self._resolved_roots():
            try:
                candidate.relative_to(rp)
                return True
            except ValueError:
                continue
        return False

    def _under_writable_root(self, path: str) -> bool:
        candidate = self._candidate(path)
        for rp, writable in self._resolved_roots():
            if not writable:
                continue
            try:
                candidate.relative_to(rp)
                return True
            except ValueError:
                continue
        return False

    def _command_allowed(self, command: str) -> bool:
        # An allowlist entry auto-runs a command WITHOUT approval, so prefix matching is
        # unsafe: `git status` would auto-approve `git status && rm -rf ~`. Reject anything
        # carrying shell operators (chaining/redirection/substitution) up front, then match
        # the parsed argv against each entry — the entry's own tokens must be an exact
        # prefix of the command's tokens (so `git status` matches `git status -s` but never
        # `git statusfoo` or a bare `git`).
        if _has_shell_operators(command):
            return False
        try:
            argv = shlex.split(command)
        except ValueError:
            return False  # unbalanced quotes etc. — treat as not-allowlisted
        if not argv:
            return False
        for allowed in self.allowed_commands:
            try:
                prefix = shlex.split(allowed)
            except ValueError:
                continue
            if prefix and argv[: len(prefix)] == prefix:
                return True
        return False


# --------------------------------------------------------------------------- #
# Hard-floor helper shared with the executors and the run_shell tool wrapper
# --------------------------------------------------------------------------- #


def _persisted_goal_verification_command(
    goal_id: Any,
    *,
    workspace_root: Optional[Path] = None,
    goal_store: Any = None,
) -> Optional[str]:
    if not isinstance(goal_id, str) or not goal_id.strip():
        return None
    store = goal_store
    if store is None and workspace_root is not None:
        try:
            from .goals.core import GoalStore

            store = GoalStore(workspace_root)
        except Exception:  # noqa: BLE001
            return None
    if store is None:
        return None
    try:
        goal = store.get(goal_id.strip())
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(goal, dict):
        return None
    contract = goal.get("contract")
    if not isinstance(contract, dict):
        return None
    cmd = contract.get("verification_command")
    if isinstance(cmd, str) and cmd.strip():
        return cmd
    return None


def proposed_command(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    workspace_root: Optional[Path] = None,
    goal_store: Any = None,
) -> Optional[str]:
    """The shell command text a proposed call would run, if it proposes one.

    Deliberately independent of the tool's metadata and risk class: a risk override or a
    connector/MCP declaration must not be able to dodge the hard floor by re-labelling
    `run_shell` as read-only. Also inspects goal verification commands (``verify_command`` /
    ``verification_command`` and persisted ``goal.contract.verification_command`` for
    ``execute_goal``).
    """
    arguments = arguments or {}
    for key in ("command", "verify_command", "verification_command"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value
    if tool_name == "execute_goal":
        return _persisted_goal_verification_command(
            arguments.get("goal_id"),
            workspace_root=workspace_root,
            goal_store=goal_store,
        )
    return None


def hard_floor_refusal(command: str, *, cwd: str = "") -> Optional[dict[str, Any]]:
    """A refusal payload in the shape `Executor.run` returns, or ``None`` if the command
    is not floored. Used by every executor and by the `run_shell` wrapper."""
    rule = hard_floor_rule(command)
    if rule is None:
        return None
    return {
        "command": command,
        "cwd": cwd,
        "exit_code": None,
        "output": "",
        "timed_out": False,
        "truncated": False,
        "refused": True,
        "hard_floor": rule.id,
        "error": (
            f"hard floor: {rule.id} — {rule.description}. Refused in every mode "
            f"(including auto/allowlisted/unattended); this rule is not configurable "
            f"and cannot be unlocked by approval."
        ),
    }


# --------------------------------------------------------------------------- #
# Action binding — approvals are bound to the exact action that was approved
# --------------------------------------------------------------------------- #

# Environment variables that change *what a command would execute*. Only these are bound,
# so an unrelated variable (TERM, COLORTERM, proxy prefs) changing under the agent's feet
# does not invalidate a legitimate approval. Credential-shaped names are never bound and
# never logged, even if someone asks for them here.
_EXEC_RELEVANT_ENV = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "OLDPWD", "TMPDIR", "TMP",
        "TEMP", "TZ", "IFS", "BASH_ENV", "ENV", "SHELLOPTS", "LANG", "LC_ALL", "LC_CTYPE",
        "VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP",
        "NODE_OPTIONS", "NODE_PATH", "LD_PRELOAD", "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "JAVA_TOOL_OPTIONS",
        "_JAVA_OPTIONS", "GIT_TERMINAL_PROMPT", "PIP_NO_INPUT", "DEBIAN_FRONTEND",
        "PYTHONUNBUFFERED", "GEM_HOME", "GOPATH", "GOFLAGS", "CARGO_HOME",
        "RUSTUP_HOME", "NPM_CONFIG_PREFIX",
    }
)
_EXEC_RELEVANT_ENV_PREFIXES = ("LD_", "DYLD_", "PYTHON", "NODE_", "PIP_", "GEM_", "GO")

_CREDENTIAL_LIKE = re.compile(
    r"(?:API[_-]?KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE[_-]?KEY|"
    r"AUTH|SESSION[_-]?KEY|ACCESS[_-]?KEY|KEYFILE|BEARER)",
    re.IGNORECASE,
)


def is_credential_like(name: str) -> bool:
    """True for names that look like secrets. Used to keep them out of execution
    environments, bindings and logs — never to log or echo their values."""
    return bool(_CREDENTIAL_LIKE.search(name or ""))


def relevant_env(env: Optional[dict[str, str]]) -> dict[str, str]:
    """The exec-relevant, non-credential subset of ``env`` (deterministically ordered)."""
    out: dict[str, str] = {}
    for key, value in (env or {}).items():
        if not isinstance(key, str) or is_credential_like(key):
            continue
        if key in _EXEC_RELEVANT_ENV or key.startswith(_EXEC_RELEVANT_ENV_PREFIXES):
            out[key] = "" if value is None else str(value)
    return {key: out[key] for key in sorted(out)}


# Commands that delegate to the next token; the binding records the executable that
# actually runs, not the wrapper.
_WRAPPER_COMMANDS = frozenset(
    {"sudo", "doas", "env", "nohup", "setsid", "nice", "ionice", "time", "command", "exec"}
)


def parse_argv(command: str) -> tuple[str, ...]:
    """Best-effort argv for binding purposes. On unbalanced quoting the whole command text
    is still bound (via the content hash), so the fallback stays safe."""
    try:
        return tuple(shlex.split(command))
    except ValueError:
        return tuple(command.split())


def executable_identity(
    argv0: Optional[str], *, cwd: str = "", env: Optional[dict[str, str]] = None
) -> tuple[Optional[str], Optional[str]]:
    """``(real path, sha256)`` of the executable a token would run.

    Resolves through PATH like a shell would, unwrapping single-command wrappers, and
    returns ``(None, None)`` for shell builtins / unresolvable tokens (the command text is
    still bound by the content hash, so nothing is left unbound).
    """
    if not argv0:
        return None, None
    path_entries = [
        entry for entry in str((env or {}).get("PATH", "/usr/bin:/bin")).split(":")
        if entry
    ]
    candidate = argv0
    if "/" in candidate:
        resolved = Path(candidate)
        if not resolved.is_absolute():
            resolved = Path(cwd or ".") / resolved
        found = resolved if resolved.is_file() else None
    else:
        found = None
        for entry in path_entries:
            possible = Path(entry) / candidate
            if possible.is_file():
                found = possible
                break
    if found is None:
        return None, None
    try:
        real = str(found.resolve())
        digest = hashlib.sha256(found.read_bytes()).hexdigest()
    except OSError:
        return str(found), None
    return real, digest


def _basename_of(token: str) -> str:
    return token.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class ActionSnapshot:
    """The exact action an approval was granted for."""

    tool: str
    command: str
    argv: tuple[str, ...]
    cwd: str
    env: tuple[tuple[str, str], ...]
    env_fingerprint: str
    exe_path: Optional[str]
    exe_sha256: Optional[str]
    content_sha256: str

    @classmethod
    def capture(
        cls, tool: str, command: str, *, cwd: str, env: Optional[dict[str, str]] = None
    ) -> "ActionSnapshot":
        argv = parse_argv(command)
        bound_env = relevant_env(env)
        target = argv[0] if argv else None
        if target and _basename_of(target) in _WRAPPER_COMMANDS:
            for token in argv[1:]:
                if not token.startswith("-") and "=" not in token:
                    target = token
                    break
        exe_path, exe_sha256 = executable_identity(target, cwd=cwd, env=env)
        fingerprint = hashlib.sha256(
            json.dumps(bound_env, sort_keys=True).encode("utf-8")
        ).hexdigest()
        content = hashlib.sha256(
            json.dumps(
                {
                    "tool": tool,
                    "command": command,
                    "argv": list(argv),
                    "cwd": str(cwd),
                    "env": [[k, v] for k, v in bound_env.items()],
                    "env_fingerprint": fingerprint,
                    "exe_path": exe_path,
                    "exe_sha256": exe_sha256,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return cls(
            tool=tool,
            command=command,
            argv=argv,
            cwd=str(cwd),
            env=tuple(bound_env.items()),
            env_fingerprint=fingerprint,
            exe_path=exe_path,
            exe_sha256=exe_sha256,
            content_sha256=content,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "command": self.command,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "env": {key: value for key, value in self.env},
            "env_fingerprint": self.env_fingerprint,
            "exe_path": self.exe_path,
            "exe_sha256": self.exe_sha256,
            "content_sha256": self.content_sha256,
        }


class ActionBindingError(RuntimeError):
    """Raised when an action no longer matches the approval that was granted for it."""

    def __init__(self, reason: str, detail: str, *, token: str = "") -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail
        self.token = token


@dataclass
class ApprovalBinding:
    token: str
    snapshot: ActionSnapshot | FileCreateSnapshot
    approved_by: str
    approved_at: float
    ttl_seconds: Optional[float]
    consumed: bool = False

    def expires_at(self) -> Optional[float]:
        return None if self.ttl_seconds is None else self.approved_at + self.ttl_seconds

    def is_expired(self, now: float) -> bool:
        expiry = self.expires_at()
        return expiry is not None and now >= expiry

    def to_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "approved_by": self.approved_by,
            "approved_at": self.approved_at,
            "ttl_seconds": self.ttl_seconds,
            "consumed": self.consumed,
            "binding": self.snapshot.to_dict(),
        }


# Server-owned execution context; never an argument/schema exposed to a model.
# A present context with no binding is distinct from the legacy direct API.
current_action_approval: ContextVar[Optional[tuple[Any, Optional[ApprovalBinding]]]] = ContextVar(
    "current_action_approval", default=None
)


@dataclass
class ActionApprovalStore:
    """Mints approval bindings and re-checks them immediately before execution.

    The store is the approve-side of the plan's §4.5 requirement: the surface (GUI / CLI)
    calls :meth:`approve` when the human says yes, the execution boundary calls
    :meth:`verify` (via ``shell_tools(..., approvals=store)``) before spawning anything.
    A companion file-creation approval binds a separate exact file snapshot. An approval
    is retired after it is used once; a replay of the same action is reported
    as ``already_used``, and any change to the bound identity is reported precisely.
    """

    ttl_seconds: Optional[float] = 900.0
    bindings: list[ApprovalBinding] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    clock: Any = time.monotonic
    _lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    def approve(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        cwd: str,
        env: Optional[dict[str, str]] = None,
        approved_by: str = "user",
        snapshot: Optional[ActionSnapshot] = None,
    ) -> ApprovalBinding:
        """Mint the approval that lets one exact action run.

        ``snapshot`` lets the approval bind the action **as it was reviewed** — the surface
        captures the action identity before it shows the prompt, so a command (or an
        executable at the same path) changed between review and execution is refused rather
        than silently executed. Omitted, the action is bound as it is now.
        """
        command = proposed_command(
            tool, arguments, workspace_root=Path(cwd) if cwd else None
        )
        if command is None:
            raise ActionBindingError(
                "no_command", f"{tool} does not propose a bindable shell command"
            )
        rule = hard_floor_rule(command)
        if rule is not None:
            raise ActionBindingError(
                "hard_floor",
                f"{rule.id} cannot be approved: it is refused in every mode",
            )
        if snapshot is None:
            snapshot = ActionSnapshot.capture(tool, command, cwd=cwd, env=env)
        return self._issue(snapshot, approved_by, self.ttl_seconds)

    def approve_file_create(
        self, snapshot: FileCreateSnapshot, *, binding_id: str, remaining: float,
    ) -> ApprovalBinding:
        if remaining <= 0:
            raise ActionBindingError("expired", "the companion approval expired")
        ttl = remaining if self.ttl_seconds is None else min(self.ttl_seconds, remaining)
        return self._issue(snapshot, "mobile", ttl, token=binding_id)

    def _issue(
        self, snapshot: ActionSnapshot | FileCreateSnapshot, approved_by: str, ttl_seconds: float | None,
        *, token: str | None = None,
    ) -> ApprovalBinding:
        binding = ApprovalBinding(
            token=token if token is not None else uuid.uuid4().hex,
            snapshot=snapshot,
            approved_by=approved_by,
            approved_at=self.clock(),
            ttl_seconds=ttl_seconds,
        )
        with self._lock:
            self.bindings.append(binding)
            self.events.append({
                "event": "approved",
                "token": binding.token,
                "approved_by": approved_by,
                "binding": snapshot.to_dict(),
            })
        return binding

    def verify_file_create(self, binding: ApprovalBinding, snapshot: FileCreateSnapshot | None) -> FileCreateSnapshot:
        """Spend one named binding for precisely the file creation that was approved."""
        with self._lock:
            if not any(candidate is binding for candidate in self.bindings):
                raise ActionBindingError("foreign_approval", "the approval does not belong to this turn")
            if snapshot is None or binding.snapshot != snapshot:
                raise ActionBindingError("action_changed", "the approved file creation changed")
            self._consume(binding, command="")
            return snapshot

    def pending(self, tool: Optional[str] = None) -> list[ApprovalBinding]:
        with self._lock:
            now = self.clock()
            return [binding for binding in self.bindings if not binding.consumed
                    and not binding.is_expired(now)
                    and (tool is None or binding.snapshot.tool == tool)]

    def verify(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        cwd: str,
        env: Optional[dict[str, str]] = None,
        binding: Optional[ApprovalBinding] = None,
    ) -> ApprovalBinding:
        """Re-check the exact action against its approval and retire it on success."""
        with self._lock:
            return self._verify(tool, arguments, cwd=cwd, env=env, binding=binding)

    def _verify(self, tool, arguments, *, cwd, env, binding):
        command = proposed_command(
            tool, arguments, workspace_root=Path(cwd) if cwd else None
        )
        if command is None:
            raise ActionBindingError("no_command", f"{tool} proposes no shell command")
        candidates = [b for b in self.bindings
                      if isinstance(b.snapshot, ActionSnapshot) and b.snapshot.tool == tool]
        if binding is not None:
            if not any(b is binding for b in candidates):
                self._record_refusal(tool, command, "foreign_approval", "")
                raise ActionBindingError("foreign_approval", "the approval does not belong to this store and tool")
        elif len(candidates) > 1:
            # Legacy direct callers may use one unambiguous outstanding approval.
            # Never choose the last entry or borrow one by matching command text.
            outstanding = [b for b in candidates if not b.consumed]
            if len(outstanding) != 1:
                self._record_refusal(tool, command, "ambiguous_approval", "")
                raise ActionBindingError("ambiguous_approval", "select the exact approval for this action")
            binding = outstanding[0]
        if not candidates:
            self._record_refusal(tool, command, "no_approval", "")
            raise ActionBindingError(
                "no_approval", "no approval was granted for this tool call"
            )
        binding = binding or candidates[0]
        current = ActionSnapshot.capture(tool, command, cwd=cwd, env=env)
        reason, detail = _binding_mismatch(binding.snapshot, current)
        if reason:
            self._record_refusal(tool, command, reason, binding.token, detail)
            raise ActionBindingError(reason, detail, token=binding.token)
        return self._consume(binding, command=command)

    def _consume(self, binding: ApprovalBinding, *, command: str) -> ApprovalBinding:
        tool = binding.snapshot.tool
        now = self.clock()
        if binding.is_expired(now):
            self._record_refusal(tool, command, "expired", binding.token)
            raise ActionBindingError(
                "expired", "the approval expired before the action ran", token=binding.token
            )
        if binding.consumed:
            self._record_refusal(tool, command, "already_used", binding.token)
            raise ActionBindingError(
                "already_used",
                "this approval was already used for its action; approve again",
                token=binding.token,
            )
        binding.consumed = True
        self.events.append(
            {
                "event": "verified",
                "token": binding.token,
                "binding": binding.snapshot.to_dict(),
            }
        )
        return binding

    def revoke_all(self) -> None:
        with self._lock:
            for binding in self.bindings:
                binding.consumed = True

    def revoke(self, binding: ApprovalBinding) -> None:
        with self._lock:
            if any(candidate is binding for candidate in self.bindings):
                binding.consumed = True

    def audit_log(self) -> list[dict[str, Any]]:
        return list(self.events)

    def _record_refusal(
        self, tool: str, command: str, reason: str, token: str, detail: str = ""
    ) -> None:
        self.events.append(
            {
                "event": "refused",
                "reason": reason,
                "detail": detail,
                "tool": tool,
                "command": command,
                "token": token,
            }
        )


def _binding_mismatch(
    approved: ActionSnapshot, current: ActionSnapshot
) -> tuple[str, str]:
    """Which part of the approved identity changed (empty reason = identical)."""
    if approved.command != current.command:
        return "command_changed", "the command text changed after approval"
    if approved.cwd != current.cwd:
        return "cwd_changed", "the working directory changed after approval"
    # Environment before executable: a PATH change also changes which executable would
    # resolve, and the more precise cause is the environment.
    if approved.env_fingerprint != current.env_fingerprint:
        return "env_changed", "an execution-relevant environment variable changed"
    if approved.exe_path != current.exe_path:
        return "executable_changed", "the executable resolved to a different path"
    if approved.exe_sha256 != current.exe_sha256:
        return "executable_changed", "the executable content changed after approval"
    if approved.argv != current.argv:
        return "command_changed", "the parsed argv changed after approval"
    if approved.content_sha256 != current.content_sha256:
        return "action_changed", "the bound action identity changed after approval"
    return "", ""
