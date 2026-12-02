"""「回给本回合发起人本人」这一格：私聊里把答复发回**同一个人、同一个对话** ⇒ 按"写"处理。

**依据**：W21 §8／§8.1（Owner 授权顾问代决）——`send_message` 且 `kind == "dm"` 且目标就是
**本回合入站那条消息所在的对话**，且受话人就是发起人本人 ⇒ 按"写"处理（默认档自动，**必须留账**）；
**其余一律逐条**（红线① 不变）；**判不准就按外发处理（fail closed）——不许猜**。

**判定放在哪一层、为什么**：

* 判定＝**宿主注入的授权钩子** `PermissionEngine.reply_authority`，与既有三族
  （`project_authority_resolver`／`directory_authority`／`approval_resolver`）**同一形状**：
  **只能把"问人"变成"放行"**，位置也相同（只读模式、路径约束、项目具名工具**之后**，
  各模式与白名单**之前**）⇒ 受保护路径／硬底线／引擎声明这些*更早的终局判决*一格都碰不到。
* `origin` 属于**这一轮**、不属于权限策略对象 ⇒ 由**引擎**持有（`TurnEngine.turn_origin`），
  生命周期与 `turn_external_content` 一致：`TURN_START` 起、`TURN_END` 止；钩子判定时现读。
* **域的一致性**：`target` 与 `origin.channel_id` 用**发送侧同一个解析器**（`connectors.base.parse_target`）
  比 —— 只比解析出来的 `(platform, chat_id)` 是否与 origin 同一个，**不做字符串近似、不解析别名、不猜**。
"""

from __future__ import annotations

from typing import Any, Optional

from .permissions import Decision

#: 审计用的规则名（机器可读；`Decision.rule` 特意留空——那条通路的界面徽标会把"规则"说成
#: "自动化的常设审批"，与本格无关。留账改由引擎写一行专属审计，见 `engine._authorize`）。
REPLY_ORIGIN_RULE = "reply_to_origin"

#: `Decision.reason`：沿用既有 allow 理由的英文风格（只进审计，不上卡）。
REPLY_ORIGIN_REASON = "reply to this turn's origin (dm)"

_DM = "dm"


def reply_to_origin_target(
    tool_name: str, arguments: dict[str, Any], origin: Any
) -> str:
    """这通调用是不是"回给本回合发起人本人"？是 ⇒ 返回那个 `target`；否则返回 `""`。

    **成立要五件同时满足**（缺一即 `""` ⇒ 照旧逐条）：

    1. 工具就是 `send_message`（别的外发工具一格都不放松）；
    2. `origin` 是本回合入站那条消息的结构化来源（`MessageSource` 的形状），且
       `kind == "dm"`（群／频道 **不是**"回给本人"）；
    3. `connector`／`channel_id`／`sender_id` 三件都在（**缺一＝判不准**）；
    4. 参数里有非空 `target`，且**用发送侧同一个解析器**能解析出来；
    5. 解析出来的 `(platform, chat_id)` **逐字等于** `(origin.connector, origin.channel_id)`
       —— 同一渠道、**同一个对话**（私聊里那就是发起人本人）；thread 后缀不影响这一判定。

    **fail closed**：`origin` 缺失／不是 dict／不可解析、`kind` 非 `dm`、任一件缺失、`target` 解析不出、
    平台或对话对不上 —— 全部返回 `""`（＝按外发处理，逐条问）。**任何近似匹配都会变成"猜"，这里没有。**
    """
    if tool_name != "send_message":
        return ""
    if not isinstance(origin, dict) or not origin:
        return ""
    if str(origin.get("kind") or "").strip().lower() != _DM:
        return ""
    connector = str(origin.get("connector") or "").strip()
    channel_id = str(origin.get("channel_id") or "").strip()
    sender_id = str(origin.get("sender_id") or "").strip()
    if not connector or not channel_id or not sender_id:
        return ""
    target = str((arguments or {}).get("target") or "").strip()
    if not target:
        return ""
    try:
        from .connectors.base import parse_target

        platform, chat_id, _thread = parse_target(target)
    except Exception:  # noqa: BLE001 — 解析不出来就是"判不准"（fail closed）
        return ""
    if str(platform) != connector or str(chat_id) != channel_id:
        return ""
    return target


def configure_reply_origin_authority(engine) -> bool:
    """把这一格装到引擎上（**宿主已装则不覆盖**）。返回是否安装。

    钩子读的是**引擎当下的** `turn_origin`——生命周期是"这一轮"，所以判定时现取，不缓存。
    """
    permissions = getattr(engine, "permissions", engine)
    if getattr(permissions, "reply_authority", None) is not None:
        return False

    def resolve(
        tool_name: str, arguments: dict[str, Any], metadata: Any = None
    ) -> Optional[Decision]:
        target = reply_to_origin_target(
            tool_name, arguments, getattr(engine, "turn_origin", None)
        )
        if not target:
            return None
        return Decision(True, REPLY_ORIGIN_REASON)

    permissions.reply_authority = resolve
    return True
