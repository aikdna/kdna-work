"""**W40 · 稳定前缀与缓存标记**——第 104 回合，2026-09-28。

**外部对照（顾问实读 opencode pin `b471c2b`）**：它的 prompt caching **默认开**（`CachePolicy=auto`）；
**稳定前缀**（tools 字母序 `request.ts:184`）；**`applyCaching`＝前 2 条 system ＋ 后 2 条非 system**
（`provider/transform.ts:358-359`）。**它最省的地方我们可能正白扔钱**——**我们从没测过自己的缓存命中读数**。

**本模块只做三件事**（**不碰判断层语义、不碰工具集**）：

1. **把前缀钉成可复算的字节**（`prefix_payload()`）——用于"连跑两趟 diff 为空"这条读数；
2. **把 tools 顺序规范化**（`canonical_tools()`）——顺序稳定本身不花钱、不降能力，还能让未来的缓存生效；
3. **登记缓存标记的能力表**（`MARKER_BY_FAMILY`，**形状逐字照外部那张表，不许自造**）
   ＋ `marker_for()`：**只在确认支持时才给标记**（否则返回 `None` 并说清原因）。
"""

from __future__ import annotations

import json
from typing import Any, Optional, Sequence

#: **缓存标记的能力表**（**形状逐字照外部那张表**；键＝provider 家族，值＝标记的字段名/形状说明）。
#: ⚠️ **不许自己发明形状**：这张表里没有的家族 ⇒ `marker_for()` 返回 `None`（**不注**）。
MARKER_BY_FAMILY: dict[str, dict[str, Any]] = {
    # 逐字：anthropic 用 `cacheControl`／其 HTTP 体里写作 `cache_control`（我们的实现见
    # `providers/anthropic_provider.py:_add_cache_breakpoints`：`{"type": "ephemeral"}`）。
    "anthropic": {"field": "cache_control", "value": {"type": "ephemeral"},
                  "positions": "最后一个 system 块 ＋ 最后一条消息的最后一个内容块"},
    # 逐字：openrouter 与 anthropic 同形。
    "openrouter": {"field": "cache_control", "value": {"type": "ephemeral"},
                   "positions": "同 anthropic"},
    # 逐字：bedrock 用 `cachePoint`。
    "bedrock": {"field": "cachePoint", "value": {"type": "default"},
                "positions": "system 块后 ＋ 消息块后"},
    # 逐字：openai-compatible 家族写 `cache_control`。
    "openai-compatible": {"field": "cache_control", "value": {"type": "ephemeral"},
                          "positions": "同 anthropic"},
    # 逐字：copilot 用 `copilot_cache_control`。
    "copilot": {"field": "copilot_cache_control", "value": {"type": "ephemeral"},
                "positions": "同 anthropic"},
    # 逐字：alibaba 与 anthropic 同（供应商自己的兼容层）。
    "alibaba": {"field": "cache_control", "value": {"type": "ephemeral"},
                "positions": "同 anthropic"},
}

#: **不需要标记的家族**（**自动前缀缓存**）：标了也没用 ⇒ `marker_for()` 返回 `None` 并给出这条理由。
AUTOMATIC_PREFIX_FAMILIES: dict[str, str] = {
    "deepseek": "供应商侧**自动**前缀缓存（命中以 `prompt_cache_hit_tokens` 回报）⇒ 无需标记",
    "openai": "供应商侧**自动**前缀缓存 ⇒ 无需标记",
    "ollama": "本地推理，无供应商侧缓存",
}


def family_of(provider: str) -> str:
    """把 provider 名（可能是 `deepseek:deepseek-v4-flash` 这种）归到一个家族键。"""

    name = str(provider or "").split(":", 1)[0].strip().lower()
    if name in MARKER_BY_FAMILY or name in AUTOMATIC_PREFIX_FAMILIES:
        return name
    if name in ("anthropic-compatible", "claude"):
        return "anthropic"
    if name in ("bedrock-runtime",):
        return "bedrock"
    return name


def marker_for(provider: str) -> tuple[Optional[dict[str, Any]], str]:
    """`(标记或 None, 为什么)`。**只在确认支持时才给标记**；否则**明说原因**。"""

    family = family_of(provider)
    if family in AUTOMATIC_PREFIX_FAMILIES:
        return None, AUTOMATIC_PREFIX_FAMILIES[family]
    spec = MARKER_BY_FAMILY.get(family)
    if spec is None:
        return None, f"这个家族不在能力表里（{family!r}）⇒ **不注标记**（不自己发明形状）"
    return dict(spec), "按能力表注入（形状逐字照外部那张表）"


def canonical_tools(schemas: Sequence[dict]) -> list[dict]:
    """**tools 顺序规范化**：按 `function.name` 字母序（**与外部做法一致**）。

    顺序稳定本身**不花钱、不降能力**：同一份工具表每次序列化出**同一串字节** ⇒ 前缀可被缓存。
    （名字重复时保留第一条，与 `outbound_tools` 的去重口径一致。）
    """

    seen: set[str] = set()
    unique: list[dict] = []
    for schema in sorted(schemas or [], key=lambda s: str((s.get("function") or {}).get("name") or "")):
        name = str((schema.get("function") or {}).get("name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        unique.append(schema)
    return unique


def prefix_payload(tools: Optional[list[dict]], system_text: str) -> str:
    """**前缀的逐字节形状**（tools 段 ＋ system 段）——"连跑两趟 diff 为空"就是比它。

    口径：**先 tools、后 system**（我们的 provider 装配就是这个顺序；tools 渲染在前，见
    `engine.py` 顶部那段缓存契约）。**不含**每请求的 `<system-context>` 尾巴（那是**允许变**的那一段）。
    """

    return json.dumps({"tools": tools or [], "system": system_text},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))
