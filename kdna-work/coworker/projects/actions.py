"""越权动作的**唯一入口**：消息里携带的动作请求先过权限漏斗（R18⑤ / R20 硬规则 2）。

B4 第 4 条：**问 / 答 / 派 / 报 / 复查** 的消息里可以携带"动作请求"——写工作区外 / 执行 /
出网 / 不可逆。这四类**一律走审批**：项目层是**组织面**，它**永远不直接执行**动作，
因为"自运转"不是新的动作权（设计稿 §2 关系一、§7 风险 3、§14.2「编排者的权力只在组织，
动作权仍走审批漏斗」）。

这个模块只做两件事：把动作**翻成一次工具调用**，以及**向权限漏斗要一个判决**。
它**不执行任何东西**——执行只有
:meth:`coworker.projects.service.ProjectService.execute_approved_action` 一条路，
而且要求先拿到漏斗放行 + 一次显式的用户批准。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .models import ProjectError

#: 四类越权动作（顺序 = 设计稿 §14.1 / B4 施工单的列举顺序）。
ACTION_CLASSES: tuple[str, ...] = (
    "write_outside_workspace",   # 写工作区外
    "execute",                   # 执行
    "network",                   # 出网
    "irreversible",              # 不可逆
)

ACTION_LABELS: dict[str, str] = {
    "write_outside_workspace": "写工作区外的文件",
    "execute": "在本机执行命令",
    "network": "访问外部 URL（出网）",
    "irreversible": "不可逆动作（删除/覆盖）",
}


def tool_call_for(
    action_class: str,
    *,
    target: str = "",
    command: str = "",
) -> tuple[str, dict[str, Any]]:
    """把一个动作请求翻成**一次工具调用**（工具名 + 参数）。

    翻出来的是**经典工具名**，因为权限漏斗是按工具名与参数判风险的：``write_file`` 是
    ``WRITE_TOOLS`` 之一（路径越界由漏斗的 roots 判），``run_shell`` 是 ``SHELL_TOOL``，
    ``web_fetch`` 是 ``EGRESS_TOOLS`` 之一（出网）。**不新造工具名**——新造一个就等于
    给漏斗留一条它不认识的旁路。
    """

    if action_class == "write_outside_workspace":
        return "write_file", {"path": target, "content": ""}
    if action_class == "execute":
        return "run_shell", {"command": command or target}
    if action_class == "network":
        return "web_fetch", {"url": target}
    if action_class == "irreversible":
        # 不可逆动作 = 一条删除/覆盖类命令；`rm -rf` 会撞上漏斗的硬底线，
        # 这正是我们要的（它在任何模式下都拒绝，连审批都解不开）。
        return "run_shell", {"command": command or f"rm -rf {target}"}
    raise ProjectError(
        f"未知动作类别: {action_class!r}（只接受 {list(ACTION_CLASSES)}）"
    )


@dataclass
class ActionVerdict:
    """权限漏斗给的一次判决。**只有判决，没有动作**。"""

    action_class: str
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    risk: str = ""
    allowed: bool = False
    needs_user: bool = False
    reason: str = ""
    hard_floor: str = ""
    protected_path: str = ""
    # 阶段 17l 第二步 / B15: set when a satellite engine's own declared permission envelope
    # refused the call. Terminal like `hard_floor` / `protected_path` — see permissions.Decision.
    engine_envelope: str = ""

    @property
    def needs_approval(self) -> bool:
        """是否需要**人**先点头。四类越权动作全都为真。"""

        return (not self.allowed) or self.needs_user

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_class": self.action_class,
            "tool": self.tool,
            "arguments": dict(self.arguments),
            "risk": self.risk,
            "allowed": self.allowed,
            "needs_user": self.needs_user,
            "needs_approval": self.needs_approval,
            "reason": self.reason,
            "hard_floor": self.hard_floor,
            "protected_path": self.protected_path,
            "engine_envelope": self.engine_envelope,
        }


def evaluate_action(
    action_class: str,
    *,
    target: str = "",
    command: str = "",
    workspace: Optional[str | Path] = None,
    unattended: bool = True,
    engine: Any = None,
) -> ActionVerdict:
    """把动作交给权限漏斗，拿回判决。

    ``unattended=True`` 是默认值，因为这里问的是**自运转**的场景：没人盯着键盘、审批在
    Inbox 里排队。漏斗对"无人值守 + 出网"有一条专门的规则（阶段 17j：出网动作**永不**自动
    放行），所以这个默认值只会让判决更严，不会更松。
    """

    from ..permissions import Mode, PermissionEngine  # 延迟导入：projects 层不依赖 server
    from ..risk import classify

    tool, arguments = tool_call_for(action_class, target=target, command=command)
    if engine is None:
        root = Path(workspace).expanduser() if workspace else Path.cwd()
        engine = PermissionEngine(root, mode=Mode.INTERACTIVE, unattended=unattended)
    decision = engine.evaluate(tool, arguments)
    return ActionVerdict(
        action_class=action_class,
        tool=tool,
        arguments=arguments,
        risk=classify(tool).value,
        allowed=bool(decision.allowed),
        needs_user=bool(decision.needs_user),
        reason=str(decision.reason or ""),
        hard_floor=str(getattr(decision, "hard_floor", "") or ""),
        protected_path=str(getattr(decision, "protected_path", "") or ""),
        engine_envelope=str(getattr(decision, "engine_envelope", "") or ""),
    )
