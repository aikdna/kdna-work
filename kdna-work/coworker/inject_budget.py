"""**W37 · 注入上下文的预算与优先级**——第 102 回合，2026-09-28。

**要解决的问题**（本件"先量"读数见 `bench/harness-parity/injection_census.py`）：
注入类内容（**工作区指令／判断资产／记忆条目／技能目录／符号地图**）**今天没有硬预算**——
一处大了就把别人的位置挤掉，而且是**按装配顺序**挤的，不是按"谁更具体"。

**外部做法（顾问实看）**：

* **Claude Code 的自动记忆**：**前 200 行 或 25KB，先到先截**；
* **dsh `agent-instructions`**：**字节预算** ＋ **"广的先丢、最具体的最后才截"** ＋ **空链不加** ＋
  **不做文件监视**（文件操作时发现、恢复时对齐）。

**我们选的口径（写清为什么）**：**两个都留，但作用点不同** ——
**单条**用 Claude Code 的"**前 200 行或 25,600 字节，先到先截**"（它是"单份材料怎么截"的经验值）；
**总量**用 dsh 的**字节预算 ＋ 优先级丢弃**（它是"多份材料谁让位"的经验值）。

**优先级表（`INJECT_ORDER`，从"最广"到"最具体"）**：**丢弃从最广的一端开始**，
**最具体的那一条永远留到最后**（必要时只截它、不丢它）。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

#: **预登记常数**（第 102 回合）：
#: 单条：**前 200 行 或 25,600 字节，先到先截**（抄 Claude Code 的"前 200 行或 25KB"）。
INJECT_MAX_LINES_PER_SOURCE = 200
INJECT_SOURCE_MAX_BYTES = 25_600
#: 总量：**注入这一堆的硬预算**（抄 dsh 的字节预算；起点＝与单条同量级）。
INJECT_TOTAL_BYTES = 25_600
#: 每次截断都会在这条材料后面加一行可机器判的记号。
INJECT_TRUNCATION_NOTE = "[… truncated by the injection budget]"

#: **优先级表：从最广 → 最具体**（**丢弃从最广的一端开始**）。
#: 名字是稳定的（测试与账都按它点名）。
INJECT_ORDER: tuple[tuple[str, str], ...] = (
    ("system", "系统提示的基底（最广）"),
    ("workspace", "工作区指令／约定"),
    ("memory", "记忆指引与条目"),
    ("skills", "技能目录"),
    ("directories", "目录清单"),
    ("repomap", "符号地图"),
    ("capsule", "判断资产（KDNA capsule）"),
    ("session_refs", "会话引用／本轮事实（最具体）"),
)

_RANK: dict[str, int] = {name: index for index, (name, _) in enumerate(INJECT_ORDER)}


def rank_of(name: str) -> int:
    """未知来源排在最广那一端（**保守**：先丢它，别挤掉具体的）。"""

    return _RANK.get(str(name), -1)


def _cut_source(text: str, *, max_lines: int, max_bytes: int) -> tuple[str, bool]:
    """单条：**前 `max_lines` 行 或 `max_bytes` 字节，先到先截**（抄 Claude Code 口径）。"""

    body = str(text or "")
    if not body:
        return "", False
    lines = body.splitlines()
    cut = False
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        cut = True
    out = "\n".join(lines)
    encoded = out.encode("utf-8")
    if len(encoded) > max_bytes:
        out = encoded[:max_bytes].decode("utf-8", errors="ignore")
        cut = True
    return out, cut


def _is_empty(text: str) -> bool:
    """**空链判据**（单独成一个函数：测试可以把"放行"那一支钉成负向）。"""

    return not str(text or "").strip()


def fit_injections(
    sources: Mapping[str, str],
    *,
    budget_bytes: int = INJECT_TOTAL_BYTES,
    max_lines_per_source: int = INJECT_MAX_LINES_PER_SOURCE,
    per_source_max_bytes: int = INJECT_SOURCE_MAX_BYTES,
) -> tuple[str, dict[str, Any]]:
    """把注入材料裁进硬预算，返回 `(拼好的正文, 记账)`。

    规则（**顺序是有意的**）：

    1. **空链不加**：空／只有空白的来源**直接不进正文**（也不留标题、不留空行）；
    2. **单条先截**：每条按"前 N 行或 M 字节，先到先截"，截过的加一行记号；
    3. **总量超了就丢**：**从最广的一端开始丢**；**最具体的那一条不丢**，
       它必要时**再截一次**到剩下的额度。
    """

    kept: dict[str, str] = {}
    report: dict[str, Any] = {"sources": {}, "dropped": [], "truncated": []}
    for name, text in (sources or {}).items():
        cut_text, was_cut = _cut_source(str(text or ""), max_lines=max_lines_per_source,
                                       max_bytes=per_source_max_bytes)
        if _is_empty(cut_text):                        # **空链不加**
            report["sources"][str(name)] = {"kept_bytes": 0, "state": "empty"}
            continue
        if was_cut:                                    # **单条截过 ⇒ 加一行可机器判的记号**
            cut_text = "\n".join([cut_text, INJECT_TRUNCATION_NOTE])
        kept[str(name)] = cut_text
        if was_cut:
            report["truncated"].append(str(name))
        report["sources"][str(name)] = {"kept_bytes": len(cut_text.encode("utf-8")),
                                        "state": "truncated" if was_cut else "whole"}

    def total() -> int:
        return len(render(kept).encode("utf-8"))

    # **从最广的一端开始丢**（同 rank 就按名字稳定排序）。
    for name in sorted(list(kept), key=lambda n: (rank_of(n), n)):
        if total() <= budget_bytes:
            break
        # **只剩两条就停手**：最后那一步**宁可截、不要丢**（"最具体的最后才截"）。
        if len(kept) <= 2:
            break
        if rank_of(name) >= max(rank_of(n) for n in kept):
            break                                       # 已经只剩最具体的那条
        kept.pop(name, None)
        report["dropped"].append(name)
        report["sources"][name]["state"] = "dropped"

    # 剩下的还超 ⇒ **只截最具体的那一条**。
    if total() > budget_bytes and kept:
        most_specific = max(kept, key=lambda n: (rank_of(n), n))
        # **硬保证裁进预算**：先按差额算一次，再逐字节兜底（多字节字符也不会把它顶出去）。
        body_bytes = kept[most_specific].encode("utf-8")
        over = total() - budget_bytes
        room = max(0, len(body_bytes) - over - len(INJECT_TRUNCATION_NOTE.encode("utf-8")) - 1)
        while True:
            kept[most_specific] = (body_bytes[:room].decode("utf-8", errors="ignore")
                                   + "\n" + INJECT_TRUNCATION_NOTE)
            if total() <= budget_bytes or room == 0:
                break
            room -= 1
        if most_specific not in report["truncated"]:
            report["truncated"].append(most_specific)
        report["sources"][most_specific]["state"] = "truncated"
        report["sources"][most_specific]["kept_bytes"] = len(kept[most_specific].encode("utf-8"))

    body = render(kept)
    report["bytes"] = len(body.encode("utf-8"))
    report["budget_bytes"] = int(budget_bytes)
    report["kept"] = [n for n in (name for name, _ in INJECT_ORDER) if n in kept]
    return body, report


def render(kept: Mapping[str, str]) -> str:
    """按**优先级表**的顺序拼（**不是**输入顺序）⇒ 同样的材料拼出来是稳定的。"""

    order = [name for name, _ in INJECT_ORDER if name in kept]
    extra = sorted(n for n in kept if n not in order)
    return "\n\n".join(kept[n] for n in [*order, *extra] if kept.get(n))


# --------------------------------------------------------------------------- #
# `reserved` 夹上界（顾问点名的第二条）
# --------------------------------------------------------------------------- #
#: **保留额最多占窗口的这个比例**（默认一半）。
RESERVED_MAX_SHARE = 0.5


def clamp_reserved(reserved: int, *, ceiling: int) -> int:
    """**保留额夹上界**：`reserved ≤ ceiling`（≥0）。

    为什么必须有它：`usable = window - reserved`；**保留额不夹上界 ⇒ `usable` 可能 ≤0 ⇒
    恒判"溢出" ⇒ 每轮都压缩**（那正是"又变成每轮压缩"那种事故）。
    """

    return max(0, min(int(reserved or 0), max(0, int(ceiling or 0))))


def usable_tokens(window: int, reserved: int, *, max_reserved_share: float = RESERVED_MAX_SHARE
                  ) -> tuple[int, dict[str, Any]]:
    """`(可用 token, 记账)`：**先夹保留额、再算可用**；未夹时的数一起给（对照读数用）。"""

    window = max(0, int(window or 0))
    reserved = max(0, int(reserved or 0))
    ceiling = int(window * float(max_reserved_share))
    clamped = clamp_reserved(reserved, ceiling=ceiling)
    return max(0, window - clamped), {
        "window": window, "reserved": reserved, "reserved_ceiling": ceiling,
        "reserved_clamped": clamped, "unclamped_usable": window - reserved,
        "usable": max(0, window - clamped),
    }
