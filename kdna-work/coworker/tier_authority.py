"""把三档的"写＝自动（限本任务）"接到判定点上（W21 · 第 57 回合）。

与既有四族（project／directory／reply／approval）**同一形状**：宿主注入的授权，
**只能把"问人"变成"放行"**，放在 `_decide` 的同一段里（只读模式、路径约束、项目具名工具之后）。

**装的条件**：配了档位（`TurnEngine.set_permission_tier(...)`）才装；**没配＝今天的语义**（一问一答）。

**为什么由引擎持有档位、而不是权限对象**：档位是"谁在用这个会话"的属性（用户/项目/员工三级算出来的
有效档），与 `turn_origin` 一样属于**会话**那一层；判定时现读，不缓存。
"""

from __future__ import annotations

from typing import Any, Optional

from .permission_tiers import Tier, write_auto_allow
from .permissions import Decision

#: `Decision.reason`：沿用既有 allow 理由的英文风格（只进审计，不上卡）。
TIER_AUTO_REASON = "write auto-allowed by the permission tier (in-task)"


def configure_tier_authority(engine, *, tier: "Tier | str") -> bool:
    """把这一格装到引擎上（**宿主已装则不覆盖**）。返回是否安装。"""
    permissions = getattr(engine, "permissions", engine)
    if getattr(permissions, "tier_authority", None) is not None:
        return False

    def resolve(
        tool_name: str, arguments: dict[str, Any], metadata: Any = None
    ) -> Optional[Decision]:
        record = write_auto_allow(
            tool_name, arguments or {}, metadata, getattr(engine, "permission_tier", tier)
        )
        if record is None:
            return None
        return Decision(True, TIER_AUTO_REASON)

    permissions.tier_authority = resolve
    return True
