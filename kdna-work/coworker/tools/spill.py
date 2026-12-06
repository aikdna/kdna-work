"""**W33 · 工具结果外溢**（落盘 ＋ 定位符 ＋ 取回指引）——第 94 回合，2026-09-28。

**要解决的问题**（第 94 件的"先量"读数，`bench/harness-parity/tool_output_census.py`）：
**一次 `read_file` 就能把 166,685 字符（≈42,466 token）原样塞进上下文**——那是同一批读数里最肥的一处；
`run_shell`（`cat`）也有 20,564 字符（≈5,150 token）。**上下文是为"判断"花钱的地方，不是为"搬运全文"**。

**外部做法（顾问实看 dsh）**：`spill` ＝ **全文存到上下文之外，只回"定位符＋取回指引"**；
**存储失败＝保留原文**（不许因为落盘没成功就把内容弄丢）。

**本模块的形状**：

  * `maybe_spill()` —— 结果超过 `TOOL_OUTPUT_MAX_CHARS` ⇒ **落盘**，回给模型的是
    **定位符 ＋ 取回指引 ＋ 尺寸**（**不带正文**）；
  * **fail-safe**：落盘路上**任何一步出问题 ⇒ 原样返回原文**（`(content, None)`），**内容永不丢**；
  * `read_spilled()` —— 按定位符**取回原文**；**错定位符／文件不在 ⇒ 显式报错**（**绝不静默返回空**）；
  * **默认开**：`config.tool_output_spill = True`（`root=None` 或 `enabled=False` 时显式退回原样返回）。

**不动的**：W27① 的"有界切片"语义（`tools/bounded_read.py`）——**本件是在它外面再包一层**，
取回时照样是那段"带 `start`/`end`/`has_more`/`next_start`"的可续切片。

**⚠️ 边界**：外溢**不改变**任何一次工具**执行**的结果，只改**进上下文的那份**；全文**一定在盘上**（否则退回原文）。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Optional

# --------------------------------------------------------------------------- #
# **预登记常数**（第 94 回合，**先落盘后跑**）：起始值＝顾问给的那组，**不是我们测出来的最优**。
# --------------------------------------------------------------------------- #
#: 单条工具结果超过这个字符数 ⇒ 外溢（落盘、只回定位符）。**顾问起始值 2,000**。
TOOL_OUTPUT_MAX_CHARS = 2_000
# Retrieval is deliberately larger than an inline result, but always bounded.
# The engine keeps these pages inline so following a locator cannot spill again.
SPILL_READ_MAX_CHARS = 20_000
#: 剪枝常数（由 `coworker/context_prune.py` 消费，`config.context_prune = True` 默认启用）。
PRUNE_MINIMUM = 20_000
PRUNE_PROTECT = 40_000
PRUNE_PROTECT_RECENT_MIN = 2_000
PRUNE_PROTECT_RECENT_MAX = 15_000
PRUNE_PROTECTED_TOOLS: tuple[str, ...] = ("skill",)

#: 定位符形状（**唯一被接受的形状**；别的一律拒）。
LOCATOR_RE = re.compile(r"^spill:([0-9a-f]{16})$")
LOCATOR_PREFIX = "spill:"


def _safe_name(session_id: str) -> str:
    """会话 id ⇒ 安全目录名（只留字母数字与 `-_.`，其余换成 `_`）。"""

    return re.sub(r"[^A-Za-z0-9._-]", "_", str(session_id or ""))[:120] or "default"


def spill_root_for(base: str | Path, session_id: str) -> Path:
    """这一会话的外溢目录：`<base>/<session 名>`。"""

    return Path(base) / _safe_name(session_id)


def locator_for(content: str) -> str:
    """内容 ⇒ 定位符。**按内容定名**（同一份内容重复外溢＝同一个定位符，不会堆文件）。"""

    digest = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{LOCATOR_PREFIX}{digest}"


def resolve_locator(locator: Any, *, root: str | Path) -> Optional[Path]:
    """定位符 ⇒ 盘上的文件。**形状不对或越界一律 `None`**（调用方据此报错，不许兜底成空）。"""

    match = LOCATOR_RE.match(str(locator or "").strip())
    if match is None:
        return None
    base = Path(root)
    target = base / f"{match.group(1)}.txt"
    try:
        if not target.resolve().is_relative_to(base.resolve()):
            return None
    except OSError:
        return None
    return target


def spill_note(locator: str, content: str, *, max_chars: int = TOOL_OUTPUT_MAX_CHARS) -> str:
    """**回给模型的那一段**：定位符 ＋ 取回指引 ＋ 尺寸。**一个字节的正文都不带。**"""

    return (
        f"[tool result spilled to disk — {len(content):,} chars were NOT carried inline]\n"
        f"locator: {locator}\n"
        f"retrieve with: read_tool_output(locator=\"{locator}\")   "
        f"# bounded page; follow next_start with start= to continue\n"
        f"(the full result is on disk unchanged; this note replaces it inline above {max_chars:,} chars)"
    )


def maybe_spill(
    content: str,
    *,
    root: Optional[str | Path],
    enabled: bool = True,
    max_chars: int = TOOL_OUTPUT_MAX_CHARS,
) -> tuple[str, Optional[dict[str, Any]]]:
    """`(回给模型的那份, 元数据或 None)`。

    **fail-safe**：没开（`root is None`／`enabled=False`）、没超阈值、或**落盘路上任何一步失败**
    ⇒ **原样返回 `content`**（第二项 `None`）——**内容永远不丢**。
    """

    body = content if isinstance(content, str) else str(content)
    if not enabled or root is None or len(body) <= max_chars:
        return body, None
    try:
        target = Path(root)
        target.mkdir(parents=True, exist_ok=True)
        locator = locator_for(body)
        path = resolve_locator(locator, root=target)
        if path is None:
            return body, None
        body_bytes = body.encode("utf-8")
        path.write_bytes(body_bytes)
        # **写回校验**：读回来逐字比一次 —— 不相等就当没落盘（退回原文）。
        if path.read_bytes() != body_bytes:
            return body, None
    except Exception:  # noqa: BLE001 — 落盘失败**不是**工具失败：原文照走
        return body, None
    return spill_note(locator, body, max_chars=max_chars), {
        "spilled": True,
        "locator": locator,
        "path": str(path),
        "total_chars": len(body),
        "inline_chars": len(spill_note(locator, body, max_chars=max_chars)),
        "bytes": len(body_bytes),
        "sha256": hashlib.sha256(body_bytes).hexdigest(),
    }


def read_spilled(
    locator: Any, *, root: Optional[str | Path], start: Any = 0, max_chars: Any = None
) -> dict[str, Any]:
    """**按定位符取回原文**（可续：`start`/`max_chars` 沿用 W27① 的那段切片语义）。

    **错定位符／文件不在 ⇒ 显式报错**（`{"error": …}`），**绝不静默返回空**。
    """

    if root is None:
        return {"error": "tool result spill is not enabled in this session", "locator": str(locator)}
    raw = str(locator or "").strip()
    if LOCATOR_RE.match(raw) is None:
        return {
            "error": "invalid locator",
            "locator": raw,
            "expected": "spill:<16 hex chars> (the value printed in the spill note)",
        }
    path = resolve_locator(raw, root=root)
    if path is None or not path.is_file():
        return {
            "error": "no such spilled tool result",
            "locator": raw,
            "hint": "the locator must come from a spill note in this session; spilled files are per-session",
        }
    body = path.read_bytes().decode("utf-8", errors="replace")
    from .bounded_read import bounded_read, cap_of

    piece = bounded_read(body, start=start,
                         max_chars=min(cap_of(max_chars), SPILL_READ_MAX_CHARS),
                         what="spilled tool result")
    return {"locator": raw, **piece}


def spill_tools(root: str | Path) -> list:
    """`read_tool_output` —— 取回那一件（**只在开了外溢的会话里注册**）。"""

    from coworker.tools import schema as ai

    def read_tool_output(locator: str, start: int = 0, max_chars: int = 20000) -> dict:
        """Read back a tool result that was spilled to disk. Pass the exact `locator` string from
        the spill note (shape `spill:<16 hex>`). Returns a bounded text page (at most
        20000 characters) plus `has_more`/`next_start`; pass next_start as start to continue.

        Args:
            locator (str): the locator printed in the spill note.
            start (int): character offset to start from (default 0 = the beginning).
            max_chars (int): how many characters to return (default and maximum 20000).
        """

        return read_spilled(locator, root=root, start=start, max_chars=max_chars)

    return [
        ai.tool(
            read_tool_output,
            metadata=ai.ToolMetadata(
                category="read",
                risk_level="low",
                capabilities=["read"],
                requires_approval=False,
            ),
        )
    ]
