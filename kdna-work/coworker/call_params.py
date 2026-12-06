"""**W41 · 输出上限与推理强度档位**——第 105 回合，2026-09-28。

**外部做法**（顾问实读）：opencode 把输出上限写成 **`min(limit.output, 32000)`**，推理强度**默认 `medium`**。
**本模块只做两件事**（**不碰判断层语义、不碰工具集**）：

1. **把每次调用的"输出上限 ＋ 推理档位"显式装配**，并**给出可打印的一行真实输出**（验收 (a)）；
2. **推理档位只在 provider 能力表说支持时才发**（形状照表，**不自己发明**）。

**我们自己的取值与理由（预登记）**：

| 常数 | 值 | 理由（对着我们自己的读数） |
| --- | --- | --- |
| `OUTPUT_LIMIT_DEFAULT` | **32_000** | 抄 `min(output, 32000)` 的量级；**我们的长活实测单条输出**在万级以内（见 `call_params_census.py`），32k **不会阉割**但对"跑飞"有一道显式上界 |
| `OUTPUT_LIMIT_FLOOR` | **1_024** | 允许显式调低时的**硬下限**（再低就是"故意阉割"；负向测试用它证明"上限真的接在线上"） |
| `REASONING_DEFAULT` | **`"medium"`** | 抄外部默认值；**只在能力表说支持时才发** |

**⚠️ 边界**：**"哪些环节可以交给小模型"本件只登记候选，不许顶替主模型的活**（那会降能力）。
"""

from __future__ import annotations

from typing import Any, Optional

#: **预登记常数**（见模块头）。
OUTPUT_LIMIT_DEFAULT = 32_000
OUTPUT_LIMIT_FLOOR = 1_024
#: 我们自己的硬上限（不许被配置顶到天上去）。
OUTPUT_LIMIT_CEILING = 64_000
REASONING_DEFAULT = "medium"
REASONING_LEVELS = ("minimal", "low", "medium", "high")

#: **推理档位的能力表**（**只在表里说支持的家族才发**；形状照外部口径，不自己发明）。
REASONING_BY_FAMILY: dict[str, str] = {
    "openai": "reasoning_effort",          # OpenAI：`reasoning_effort`
    "openai-compatible": "reasoning_effort",
    "anthropic": "thinking_budget",        # Anthropic：走 thinking 预算（不是 effort 字符串）
}

#: **可交给小模型的候选**（**只登记，不许顶替主模型的活**）——**照我们自己的实情列**：
SMALL_MODEL_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("image_caption", "图片说明的预计算（`_ensure_image_captions`）——喂给视觉小模型即可，属边角活"),
    ("compaction_summary", "压缩摘要（`_compact_now`）——它已经有自己的 purpose 标记，可单独配小模型"),
    ("subagent_title", "子代理记录的标题/备注——纯文案，判断层不依赖它"),
    ("probe_model", "可达性探针（`bench/harness-parity/probe_model.py`）——只回一个短响应"),
)


def family_of(provider: str) -> str:
    """provider 名 ⇒ 家族键（`deepseek:xxx` ⇒ `deepseek`）。"""

    return str(provider or "").split(":", 1)[0].strip().lower()


def reasoning_field_for(provider: str) -> Optional[str]:
    """这个家族**支持哪种推理档位字段**；不支持 ⇒ `None`（**不发这个参数**）。"""

    return REASONING_BY_FAMILY.get(family_of(provider))


def clamp_output_limit(value: Any) -> int:
    """把配置来的输出上限**夹进 [下限, 上限]**；非法值用默认。"""

    try:
        number = int(value)
    except (TypeError, ValueError):
        return OUTPUT_LIMIT_DEFAULT
    return max(OUTPUT_LIMIT_FLOOR, min(number, OUTPUT_LIMIT_CEILING))


def call_params(*, provider: str, max_tokens: Any = None,
                reasoning_effort: Any = None) -> tuple[dict[str, Any], str]:
    """`(要发出去的参数, 那一行真实输出)`。

    * **输出上限**：`max_tokens` 为空／`0` ⇒ **不显式发**（＝今天的行为；那一行如实写 `provider-default`）；
      **给了值**才发，并**夹**在 [1,024, 64,000]（**下限就是"不许把它阉割掉"**）；
    * **推理档位**：`reasoning_effort` 非空**且家族支持**才发；否则**只在那一行里说明**
      （`reasoning=unsupported`／`reasoning=provider-default`）。
    """

    params: dict[str, Any] = {}
    if max_tokens in (None, "", 0, "0"):
        limit_text = "provider-default"
    else:
        limit_text = str(clamp_output_limit(max_tokens))
        params["max_tokens"] = int(limit_text)

    family = family_of(provider)
    field = reasoning_field_for(provider)
    explicit_effort = bool(str(reasoning_effort or "").strip())
    effort = str(reasoning_effort or "").strip() or REASONING_DEFAULT
    if effort not in REASONING_LEVELS:
        effort = REASONING_DEFAULT
    if not explicit_effort:
        detail = "reasoning=provider-default"
    elif field is None:
        detail = "reasoning=unsupported"
    elif field == "thinking_budget":
        # Anthropic 那条路走 thinking 预算（本件**只登记**，不在这里拼预算数字）。
        detail = f"reasoning={effort}（走 thinking 预算，字段 {field}）"
    else:
        params[field] = effort
        detail = f"reasoning={effort}"
    return params, f"[call params] max_tokens={limit_text} {detail} (provider={family})"


#: Lower thinking budget for internal non-user-facing steps (compaction, JSON review,
#: routing/selection). Main user-facing replies MUST NEVER default to `"low"` here.
INTERMEDIATE_ANTHROPIC_THINKING_BUDGET = 1024


def intermediate_low_thinking_settings(*, provider: str) -> dict[str, Any]:
    """Low-thinking provider hints for internal intermediate steps ONLY.

    Applies to structured JSON review, compaction summary, and routing/selection
    passes so providers do not burn full main-turn reasoning budgets (e.g.
    Anthropic's 8192-token default) on internal bookkeeping. Never call this for
    main user-facing replies (`REASONING_DEFAULT` remains `"medium"` / provider-default).
    """
    family = family_of(provider)
    if family in ("openai", "openai-compatible", "openrouter"):
        return {"reasoning_effort": "low"}
    if family in ("gemini", "google"):
        return {"_intermediate_low_thinking": True}
    if family == "anthropic":
        return {"_intermediate_low_thinking": True}
    return {}
