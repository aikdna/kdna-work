"""**W33 补半件 · 截断层（行／字节）**（第 109 回合，2026-09-28）。

**对面有两层**（顾问实读）：**① 截断层**（工具输出超 **`2000 行 / 50KB`** 就落盘、**保留 7 天**，
坐标 `tool/truncate.ts:14-15`）＋ **② prune 层**（`PRUNE_MINIMUM=20_000`／`PRUNE_PROTECT=40_000`／受保护 `["skill"]`）。
**我们原来只有"单条 2,000 字符"那一层**（W33 第 94 回合）——**本件补上①**，**②只登记常数、默认仍关**。

**两层怎么分工（学它、但按我们自己的口径）**：

* **W33 那层（2,000 字符）**：**热路径** —— 大多数"有点长"的结果走它（整条换成 locator）；
* **本层（2,000 行／50KB）**：**兜底** —— 只有**极端长**的输出才会撞到；撞到时**保留开头 `KEEP_LINES` 行**在上下文里，
  **全文落盘**并给定位符（比"整条换 locator"更友好：模型立刻能看到开头，不必先取回一次）。
* **保留期 7 天** ＋ **`purge_expired()`**：过期文件被清（**有一条清理测试**）。
* **fail-safe**：落盘失败 ⇒ **退回原文**（与 W33 同一条纪律：**内容永不丢**）。

**⛔ 红线**：prune 层**不许删工具、不许丢判断**；判定源**必须是 provider 真 usage**（W37 已落 `_last_context_tokens_source`）。
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Optional

#: **预登记常数**（第 109 回合；起点照对面 `tool/truncate.ts:14-15`）。
TRUNCATE_MAX_LINES = 2_000
TRUNCATE_MAX_BYTES = 50_000
RETENTION_DAYS = 7
#: 撞到本层时**留在上下文里的开头行数**（其余落盘）。
KEEP_LINES = 200
# A serialized JSON result can be one physical line, however large its payload.
# Bound the retained prefix independently of the full-result spill threshold.
KEEP_BYTES = 12_000

#: **第 160 件 · 清理白名单（路径形状）**：我们落盘的文件名**只有这一种形状** ——
#: `sha256(内容)[:16] + ".txt"`（与 `spill.locator_for()` 的 16 位十六进制同源）。
#: **⛔ 清理只许删这一种**：第 160 件的负向实测抓到过 —— 原来的实现是 `glob("*.txt")`，
#: **会把用户自己的 `.txt` 产物一起删掉**（只要它够旧）⇒ 这条白名单就是那次事故的修法。
SPILL_FILE_NAME_RE = re.compile(r"^[0-9a-f]{16}\.txt$")


def measure(text: str) -> dict[str, int]:
    body = str(text or "")
    return {"lines": body.count("\n") + (1 if body and not body.endswith("\n") else 0),
            "bytes": len(body.encode("utf-8"))}


def exceeds(text: str, *, max_lines: int = TRUNCATE_MAX_LINES,
            max_bytes: int = TRUNCATE_MAX_BYTES) -> tuple[bool, dict[str, Any]]:
    """**撞到截断层了吗**；返回 `(是否, 读数)`（读数里带**是哪一条**撞的）。"""

    stats = measure(text)
    why = []
    if stats["lines"] > max_lines:
        why.append(f"lines {stats['lines']} > {max_lines}")
    if stats["bytes"] > max_bytes:
        why.append(f"bytes {stats['bytes']} > {max_bytes}")
    return bool(why), {**stats, "why": "; ".join(why), "max_lines": max_lines,
                       "max_bytes": max_bytes}


def truncate_note(locator: str, stats: dict[str, Any], kept_lines: int,
                  kept_bytes: int = KEEP_BYTES) -> str:
    """**回给模型的那一段**：开头若干行 ＋ 定位符 ＋ 取回指引（**说清少了什么**）。"""

    return (
        f"\n… [truncated: this result was {stats['lines']:,} lines / {stats['bytes']:,} bytes "
        f"({stats['why']}); a prefix of up to {kept_lines} lines / {kept_bytes:,} bytes is above]\n"
        f"locator: {locator}\n"
        f"retrieve the whole thing with: read_tool_output(locator=\"{locator}\")   "
        f"# or add start=/max_chars= to page through it\n"
        f"(the full result is on disk; spilled files are kept for {RETENTION_DAYS} days)"
    )


def spill_if_too_big(content: str, *, root: Optional[str | Path], enabled: bool = True,
                     max_lines: int = TRUNCATE_MAX_LINES, max_bytes: int = TRUNCATE_MAX_BYTES,
                     keep_lines: int = KEEP_LINES,
                     keep_bytes: int = KEEP_BYTES) -> tuple[str, Optional[dict[str, Any]]]:
    """`(回给模型的那份, 记账或 None)`。**fail-safe：落盘失败 ⇒ 原样返回**。"""

    body = str(content or "")
    if not enabled or root is None:
        return body, None
    over, stats = exceeds(body, max_lines=max_lines, max_bytes=max_bytes)
    if not over:
        return body, None
    from .spill import maybe_spill

    # **强制走落盘那一条路**（`max_chars=0` ⇒ 一定判"超"）——与 W33 共用同一个写入器与校验。
    _note, meta = maybe_spill(body, root=root, max_chars=0)
    if meta is None:
        return body, None                       # **落盘失败 ⇒ 原文照走**（内容不丢）
    head = "\n".join(body.splitlines()[:keep_lines])
    head = head.encode("utf-8")[:keep_bytes].decode("utf-8", errors="ignore")
    inline = head + truncate_note(meta["locator"], stats, keep_lines, keep_bytes)
    return inline, {"truncated": True, "locator": meta["locator"], "path": meta["path"], "sha256": meta["sha256"],
                    **stats, "inline_chars": len(inline), "total_chars": len(body)}


def purge_expired(root: Optional[str | Path], *, days: int = RETENTION_DAYS,
                  now: Optional[float] = None) -> dict[str, Any]:
    """**清理**：`root` 下**超过 `days` 天**、**且名字形状是我们自己的**（`SPILL_FILE_NAME_RE`）
    落盘文件**删掉**；返回 `(删了几份 / 留了几份 / 跳过了几份不是我们的)`。

    判据用**文件 mtime**（不是名字）——口径简单、可复算；`now` 可注入（测试用假时钟）。
    **⛔ 白名单是硬条件**：名字不匹配 `^[0-9a-f]{16}\\.txt$` 的**一律不动**（用户的产物、
    别人的文件都不许碰）；跳过数会照实回给调用方。
    """

    if root is None:
        return {"removed": 0, "kept": 0, "skipped": 0, "root": ""}
    base = Path(root)
    if not base.is_dir():
        return {"removed": 0, "kept": 0, "skipped": 0, "root": str(base)}
    cutoff = (now if now is not None else time.time()) - days * 86_400
    removed = kept = skipped = 0
    for path in sorted(base.glob("*.txt")):
        # **白名单**：不是我们落盘的那种名字 ⇒ **看都不看**（更不会删）。
        if SPILL_FILE_NAME_RE.match(path.name) is None:
            skipped += 1
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
            else:
                kept += 1
        except OSError:
            kept += 1
    return {"removed": removed, "kept": kept, "skipped": skipped,
            "root": str(base), "days": days}
