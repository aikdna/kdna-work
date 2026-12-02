"""**有界阅读包（W27①）**：大读入不再"静默砍掉 96%"，改成**有界切片 ＋ 讲清少了什么、怎么取下一段**。

**改前（两处同名形状，逐字）**：

* 连接器 `connectors/integration_tools.py:577`：`cap = max(1, min(int(max_chars or 20000), 100000))`
  ⇒ `{"text": text[:cap], "truncated": len(text) > cap}`——**96% 的内容没了，模型只看到一句 `truncated=true`**；
* 邮件 `connectors/email_tools.py:303`：`text[:_BODY_CHAR_LIMIT] + "\\n…[truncated]"`——同一形状、同一个 20,000 的界。

**改后（本模块）**：**界不偷偷放宽**（默认仍是 20,000、上限仍是 100,000，与今天逐字相同），
但把那一刀**变成"可续的一段"**：

* 切片带 `start`/`end`/`total_chars`/`has_more`/`next_start` ⇒ **可机器判**；
* 附一句 `note` **告诉模型：这是全文的哪一段、还有多少字没看、下一段怎么取**；
* **可续读＝真的能取到下一段**：把 `next_start` 原样回填进 `start` 再调一次，**切片首尾相接就是原文**
  （有测试逐字验：`concat(slices) == text`）。

**"有界"不等于"压缩"**：本件**没有减少**一次读入进模型的量（默认界不变）；它把"丢掉 96% 且不说"
改成"**明说自己只给了哪一段、怎么接着读**"。**不许把它算成"输入下降"**。
"""

from __future__ import annotations

from typing import Any, Optional

#: 与今天**逐字相同**的两个数（不偷偷放宽）：默认界 20,000、硬上限 100,000。
BOUNDED_READ_DEFAULT_CHARS = 20_000
BOUNDED_READ_MAX_CHARS = 100_000


def cap_of(max_chars: Any = None) -> int:
    """今天那条公式**逐字**：`max(1, min(int(max_chars or 20000), 100000))`。"""
    try:
        value = int(max_chars or BOUNDED_READ_DEFAULT_CHARS)
    except (TypeError, ValueError):
        value = BOUNDED_READ_DEFAULT_CHARS
    return max(1, min(value, BOUNDED_READ_MAX_CHARS))


def bounded_read(
    text: Any, *, start: Any = 0, max_chars: Any = None, what: str = "content"
) -> dict[str, Any]:
    """把长内容切成**有界的一段**，并讲清"少了什么／怎么取下一段"。

    ``start`` 由调用方（模型）给：**上次拿到的 `next_start` 原样回填** ⇒ 接着读。
    ``truncated`` 保留旧义（"这次没把全部给你"），老调用方与老断言照旧能读。
    """
    body = str(text if text is not None else "")
    total = len(body)
    cap = cap_of(max_chars)
    try:
        begin = max(0, int(start or 0))
    except (TypeError, ValueError):
        begin = 0
    begin = min(begin, total)
    end = min(total, begin + cap)
    piece = body[begin:end]
    has_more = end < total
    shown = len(piece)
    percent = (shown / total * 100.0) if total else 100.0
    if total <= cap and begin == 0:
        note = ""                                  # 一次给全 ⇒ **不加任何话**（与今天逐字相同）
    elif has_more:
        note = (
            f"[bounded read] showing characters {begin}-{end} of {total} ({percent:.1f}%) of this "
            f"{what}; {total - end} characters were NOT shown (this read is bounded at {cap}). "
            f"To read the next part, call this tool again with start={end}."
        )
    else:
        note = (
            f"[bounded read] showing characters {begin}-{end} of {total} ({percent:.1f}%) of this "
            f"{what}; this is the end of the content."
        )
    out: dict[str, Any] = {
        "text": piece,
        "truncated": shown < total,
        "start": begin,
        "end": end,
        "total_chars": total,
        "has_more": has_more,
        "next_start": end if has_more else None,
    }
    if note:
        out["note"] = note
    return out
