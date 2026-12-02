"""审批按能力分级（W21 · Owner 授权顾问代决）——**三档的后端语义**（2026-09-27 第 57 回合）。

Owner 的三档逐字（决定文 `owner-decisions-20260925-permission-tiers-20260927.md`）：

* **读 ＝ 自动**（读外部内容也自动，但**打标记** —— 那条标记第 50 回合已落）；
* **写 ＝ 自动（限本任务范围）**；**删除与"改项目结构"仍逐条**；
* **执行 ＝ 逐条**，但同任务内可"**一次授权覆盖同类**"（放手档才"自动（白名单内）"）；
* **外发 ＝ 永远逐条、不可被任何档位覆盖**（三档里**唯一**在任何档位都不动的一格）。

**覆盖优先级（从高到低，高者不许被低者放宽）**：
`红线 ＞ 项目档 ＞ 用户档 ＞ 员工档 ＞ 单次授权（作用域＝本任务）＞ 机器规则层（只能收紧）`。
**自动化默认不得高于用户档**（§2.7）。

**⚠️ "单次授权（作用域＝本任务）"这句只指"运行／自动化"档**（第 121-b 件按指挥裁定加限定）。
**交互档（用户在界面上显式点的那枚「总是允许」）另写**：
**作用域＝本会话 ＋ 本项目**——**用户显式授予、可一键撤、必须留痕**（判定在 `permissions.py` 的
`session_allow_*`；"本会话 ⊆ 本项目"由"会话的工作区开聊后不移动"保证，见 `server/manager.py::add_root`）。
**别让一处口径管两件事**：运行＝**任务级**（`task_rules`）；交互＝**本会话＋本项目的工具级授权**。
**三类红线（外发／解密与凭据／致命三件套）在任何档下都不被覆盖。**

**本模块做两件事，都只做这两件**：

1. 把上面那张表变成**数据**（`CAPABILITY_MATRIX`：可枚举、可测、可审）；
2. 算**有效档**（`resolve_effective_tier`）——**下位想放宽上位就拒**（稳定 code），**绝不静默夹紧**。

真正"把问人变成放行"的那一格不在这里，而在 `permissions.PermissionEngine.tier_authority`
（与 `project_authority`／`directory_authority`／`reply_authority` 同形状：**只能收紧，或把 ask 变 auto**）。

**如实写下的边界**：本单落的是"**放宽**"那一半（写＝自动）；"收紧"那一半里，**保守档要忽略
命令白名单/同类授权**这类"下位否决"今天没有钩子形状（既有四族钩子都只能 allow），
**本单不做**（要加一道**否决**钩子＝改漏斗结构 ⇒ 按派单属"停下报我"的范围），
所以保守档今天靠的是**既有闸门**（只读模式／路径约束／硬底线／外发逐条）＋ 配置里不写白名单来实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Optional


class Tier(str, Enum):
    """三档。**越靠前越紧**（`tightest` 就取最靠前的那个）。"""

    CONSERVATIVE = "conservative"   # 保守档
    DEFAULT = "default"             # 默认档（推荐）
    RELAXED = "relaxed"             # 放手档（给"非常讨厌审批"的用户）


class TierRefused(ValueError):
    """下位想把上位放宽 —— **拒**（不是静默夹紧）。``code`` 是稳定标识，供测试与上报。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


#: 四类能力（`egress` 就是 Owner 说的"外发"）。
CAPABILITIES: tuple[str, ...] = ("read", "write", "exec", "egress")

#: **三档 × 四类能力**——这张表就是 Owner 那张表，写在这里当数据。
#: `auto`＝不问（默认档自动）；`ask`＝逐条；`ask+same`＝逐条，但同任务内可"一次授权覆盖同类"。
CAPABILITY_MATRIX: dict[Tier, dict[str, str]] = {
    Tier.CONSERVATIVE: {"read": "auto", "write": "ask", "exec": "ask", "egress": "ask"},
    Tier.DEFAULT: {"read": "auto", "write": "auto", "exec": "ask+same", "egress": "ask"},
    Tier.RELAXED: {"read": "auto", "write": "auto", "exec": "auto", "egress": "ask"},
}

#: **红线**：这几类**任何档位都不动**（Owner：「三档里唯一在任何档位都不动的一格」）。
RED_LINE_CAPABILITIES: frozenset[str] = frozenset({"egress"})

#: 三档的共同约束，写成断言（**代码而不是文档**）：谁把红线那一列改成自动，导入就炸。
for _tier, _row in CAPABILITY_MATRIX.items():          # pragma: no cover - import-time guard
    for _cap in RED_LINE_CAPABILITIES:
        if _row.get(_cap) != "ask":
            raise AssertionError(
                f"red line: {_tier.value}.{_cap} must stay `ask` (W21 红线：外发永远逐条)"
            )

#: 写＝自动**限本任务**：这两件仍然逐条（Owner：「删除与改项目结构仍逐条」）。
WRITE_EXEMPT: frozenset[str] = frozenset({"delete", "project_structure"})

#: 写类里**能走自动**的只有这两个：它们只改文件内容。**打补丁那两个工具（`apply_patch`／
#: `apply_unified_diff`）可能删掉内容**，所以**不进自动**（原话"删除仍逐条"）——宁可多问一次。
WRITE_AUTO_TOOLS: frozenset[str] = frozenset({"write_file", "replace_in_file"})


def _index(tier: "Tier | str") -> int:
    return list(Tier).index(_as_tier(tier))


def _as_tier(tier: "Tier | str") -> Tier:
    """任何"像档位"的输入 → `Tier`；**认不出来就拒**（配置写错时别猜）。"""
    if isinstance(tier, Tier):
        return tier
    try:
        return Tier(str(tier))
    except ValueError as exc:
        raise TierRefused("unknown_tier", f"unknown permission tier: {tier!r}") from exc


def tightest(tiers: Iterable["Tier | str"]) -> Optional[Tier]:
    """一组档位里**最紧**的那个（空 ⇒ None）。"""
    found = [Tier(t) if not isinstance(t, Tier) else t for t in tiers if t]
    if not found:
        return None
    return min(found, key=_index)


def resolve_effective_tier(
    *,
    user: "Tier | str",
    project: Optional["Tier | str"] = None,
    employee: Optional["Tier | str"] = None,
    automation: Optional["Tier | str"] = None,
) -> Tier:
    """算**有效档**：下位只能更紧；**想放宽就拒**（稳定 code）。优先级链见模块头。

    * `project` 比 `user` 松 ⇒ `project_cannot_exceed_user`
    * `employee` 比（已算出的）项目/用户松 ⇒ `employee_cannot_exceed_project`
    * `automation` 比 `user` 松 ⇒ `automation_cannot_exceed_user`（§2.7）
    """
    effective = _as_tier(user)
    if project is not None:
        candidate = _as_tier(project)
        if _index(candidate) > _index(effective):
            raise TierRefused(
                "project_cannot_exceed_user",
                f"project tier {candidate.value!r} is looser than the user tier {effective.value!r}",
            )
        effective = candidate
    if employee is not None:
        candidate = _as_tier(employee)
        if _index(candidate) > _index(effective):
            raise TierRefused(
                "employee_cannot_exceed_project",
                f"employee tier {candidate.value!r} is looser than {effective.value!r}",
            )
        effective = candidate
    if automation is not None:
        candidate = _as_tier(automation)
        if _index(candidate) > _index(_as_tier(user)):
            raise TierRefused(
                "automation_cannot_exceed_user",
                f"automation tier {candidate.value!r} is looser than the user tier {user!r}",
            )
        effective = tightest([effective, candidate]) or effective
    return effective


def capability_of(tool_name: str, arguments: dict[str, Any], metadata: Any = None) -> str:
    """这个动作属于哪一类能力（读／写／执行／外发）。用既有那套风险类翻，不另立判据。"""
    from .permissions import is_outbound_call
    from .risk import SHELL_TOOL, WRITE_TOOLS, RiskClass, classify

    if is_outbound_call(tool_name, arguments or {}, metadata):
        return "egress"
    risk = classify(tool_name, metadata)
    if risk is RiskClass.EXEC or tool_name == SHELL_TOOL:
        return "exec"
    if risk is RiskClass.WRITE_LOCAL or tool_name in WRITE_TOOLS:
        return "write"
    return "read"


def tier_auto_allowed(capability: str, tier: "Tier | str") -> bool:
    """这一档愿不愿意"不问就做"这一类。**红线那一列永远 False**（且矩阵导入时已断言）。"""
    if capability in RED_LINE_CAPABILITIES:
        return False
    row = CAPABILITY_MATRIX.get(Tier(tier))
    return bool(row) and row.get(capability) == "auto"


@dataclass(frozen=True)
class AutoAllow:
    """一次自动放行的**账**（W21 §4：谁／哪一类／哪一档／依据／时间）。"""

    capability: str
    tier: str
    basis: str
    action: str
    target: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "tier": self.tier,
            "basis": self.basis,
            "action": self.action,
            "target": self.target,
        }


def write_auto_allow(
    tool_name: str, arguments: dict[str, Any], metadata: Any, tier: "Tier | str"
) -> Optional[AutoAllow]:
    """写类动作能不能由这一档自动放行？能 ⇒ 返回那条**账**；否则 None。

    **删除与改项目结构永远返回 None**（Owner 逐字"仍逐条"）。改项目结构那两个工具在漏斗里
    更早就被 `EXPLICIT_PROJECT_APPROVAL_TOOLS` 拦成"需要你确认"，这里再显式挡一次（不靠顺序）。
    """
    capability = capability_of(tool_name, arguments or {}, metadata)
    if capability != "write":
        return None
    if tool_name not in WRITE_AUTO_TOOLS:
        return None
    if tool_name in WRITE_EXEMPT or tool_name in ("delete_file", "remove_file"):
        return None
    from .permissions import EXPLICIT_PROJECT_APPROVAL_TOOLS

    if tool_name in EXPLICIT_PROJECT_APPROVAL_TOOLS:
        return None
    if not tier_auto_allowed(capability, tier):
        return None
    return AutoAllow(
        capability=capability,
        tier=(tier.value if isinstance(tier, Tier) else str(tier)),
        basis="write_auto_in_task",
        action=tool_name,
        target=str((arguments or {}).get("path") or (arguments or {}).get("target") or ""),
    )
