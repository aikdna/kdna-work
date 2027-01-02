"""**C2 · 上下文侧 prune（旧工具输出清理）**——第 175 件（2026-09-29）。

**它是什么**：**把出站历史里"旧工具输出"的正文换成一行占位**（`PRUNE_MINIMUM` 以上才开始、
留最近 `PRUNE_PROTECT` 那一段），**旧的部分不再占上下文**。**⛔ 它不删消息**：
**消息条数不变**、占位写清楚"清了多少字符、原件还在会话记录里"——**只是这一次请求不带它**。

**⛔ 它不碰什么**（红线）：

* **只清 `role == "tool"` 的正文**；**assistant/user/system 一个字不动**；
* **受保护工具的输出一条都不清**（`:data:`PROTECTED_TOOLS`＝外部登记的 `("skill",)` ＋ **我们自己的判断资产那几件**）；
* **判定源＝provider 真 usage**（`engine._last_context_tokens` 且 `_last_context_tokens_source == "provider"`）；
  **拿不到真 usage ⇒ 一律不清**（⛔ 不拿估算当判据）；
* **默认关**：`config.context_prune = False` ⇒ **逐字回到今天**（这条出站历史跟没这回事一样）。

**常数沿用外部登记的那一组**（`coworker/tools/spill.py:37-41` 一直只有常数、没有消费者；
**本件第一次把它们接上**）：`PRUNE_MINIMUM = 20_000`／`PRUNE_PROTECT = 40_000`。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional, Sequence

from .tools.spill import PRUNE_MINIMUM, PRUNE_PROTECT, PRUNE_PROTECTED_TOOLS

#: **受保护的工具**：外部登记的那一组（`("skill",)`）＋ **我们自己的"判断资产"那一类**。
#: 后三件是**把判断/协议材料读进来**的工具——它们的内容**就是判断本身**，清掉等于丢判断。
PROTECTED_TOOLS: tuple[str, ...] = tuple(PRUNE_PROTECTED_TOOLS) + (
    "kdna_catalog",          # 读取判断目录与路由线索（KDNA）
    "kdna_read",             # 规范选读与多资产批量选读（KDNA）
    "kdna_exact_selection",  # 精确选读判断与刹车闭包（兼容别名，KDNA）
    "kdna_load",             # 兼容旧会话回放：装载判断资产（KDNA）
    "kdna_plan_load",        # 兼容旧会话回放：装载判断计划
    "read_receipt",          # 读回交付回执（判断资产链）
)

#: 被清那一处的**占位**（**可机器判**、也告诉模型"原件还在"）。
PLACEHOLDER = ("[old tool output pruned from THIS request: {chars:,} chars removed; "
               "the full result is still in the session record]")


def _tool_name_index(messages: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """`tool_call_id → 工具名`（从 assistant 消息的 `tool_calls` 里建索引）。"""

    index: dict[str, str] = {}
    for message in messages:
        for call in (message.get("tool_calls") or []):
            if not isinstance(call, Mapping):
                continue
            call_id = str(call.get("id") or "")
            fn = call.get("function") or {}
            name = str((fn or {}).get("name") or call.get("name") or "")
            if call_id and name:
                index[call_id] = name
    return index


def _is_tool_message(message: Mapping[str, Any]) -> bool:
    return str(message.get("role") or "") == "tool"


def prune_outbound(
    messages: Sequence[Mapping[str, Any]],
    *,
    context_tokens: Optional[int],
    minimum: int = PRUNE_MINIMUM,
    protect: int = PRUNE_PROTECT,
    protected: Iterable[str] = PROTECTED_TOOLS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """`(清过的那份出站历史, 记账)`。**永不改输入、永不动非 tool 消息、消息条数不变。**

    **口径**（写死，别自由发挥）：

    * `context_tokens` 为 `None` 或 `< minimum` ⇒ **原样返回**（`pruned=0`）——**判定源必须是真 usage**；
    * 否则：**从最旧的一端开始**把 `role=="tool"` 的正文换成占位，**直到"还没被清的尾部"只剩
      `protect` 个字符以内**；**受保护工具的输出永远跳过**（跳过也计入"保住"）；
    * 已经清过（正文已是占位）的不重复计数。
    """

    kept: list[dict[str, Any]] = [dict(message) for message in messages]
    if context_tokens is None or int(context_tokens) < int(minimum):
        return kept, {"pruned": 0, "pruned_chars": 0, "skipped_protected": 0,
                      "messages": len(kept), "reason": "below_minimum_or_no_provider_usage"}

    index = _tool_name_index(messages)
    protected_names = set(protected)
    # 尾部要保住多少字符：从最后一条往回数
    tail_chars = 0
    tail_start = len(kept)
    for position in range(len(kept) - 1, -1, -1):
        message = kept[position]
        if not _is_tool_message(message):
            continue
        content = str(message.get("content") or "")
        if content.startswith("[old tool output pruned"):
            continue
        tail_chars += len(content)
        tail_start = position
        if tail_chars >= protect:
            break

    pruned = pruned_chars = skipped = 0
    for position in range(0, max(tail_start, 0)):
        message = kept[position]
        if not _is_tool_message(message):
            continue
        content = str(message.get("content") or "")
        if not content or content.startswith("[old tool output pruned"):
            continue
        name = index.get(str(message.get("tool_call_id") or ""), "")
        if name in protected_names:
            skipped += 1
            continue
        kept[position] = {**message, "content": PLACEHOLDER.format(chars=len(content)),
                          "_pruned": {"chars": len(content), "tool": name}}
        pruned += 1
        pruned_chars += len(content)
    return kept, {"pruned": pruned, "pruned_chars": pruned_chars,
                  "skipped_protected": skipped, "messages": len(kept),
                  "minimum": minimum, "protect": protect,
                  "context_tokens": int(context_tokens)}


__all__ = ["PLACEHOLDER", "PROTECTED_TOOLS", "prune_outbound"]
