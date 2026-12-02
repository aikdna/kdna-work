"""**W38 下半 · 符号级地图**（第 101 回合，2026-09-28）。

**外部做法（顾问实看 Aider `repomap`）**：**tree-sitter tags** 抽符号 ＋ **`map_tokens=1024` 起**、
**预算随"对话里是否带文件"放大**、**每轮把地图的 token 数打出来**。
**我们这一版是"最小版"**：**用标准库 `ast` 抽 Python 符号**（离线、确定性、零依赖），
**不是 tree-sitter**（多语言那一档留给后续；本件如实标注）。

**有界预算**（预登记）：

* 起点 **`MAP_TOKENS_START = 1024`**（抄 Aider 的起点）；
* **放大规则**：**这一轮里已经带过文件**（读过／改过）⇒ 预算 **×`MAP_TOKENS_WITH_FILES_FACTOR(=4)`**
  （Aider 的"带文件时给更大的地图"）；**没带文件就只用起点**；
* **超预算怎么截**：**从后往前丢**，并在末尾写一行
  `... (map truncated: N more symbols, budget M tokens)`（**机器可判**）。

**每轮报 token**：地图正文末尾固定一行 `(map ≈ N tokens)`（工作清单 §五.8 与验收 (ii) 都要这一行）。
**纯对话回合不带**：只有 `agent.family == "code"` 的回合才会把地图放进 `<system-context>`（装配处见
`coworker/agent.py` 的 `context_provider`）。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

#: **预登记常数**（第 101 回合）：
MAP_TOKENS_START = 1024
MAP_TOKENS_WITH_FILES_FACTOR = 4
#: 扫多少文件（防"大仓一轮扫到天荒地老"）；按路径排序取前这么多。
MAP_MAX_FILES = 300
#: 本版只认 Python（`ast`）；别的后缀**不进地图**（如实标注，不假装支持）。
MAP_SUFFIXES: tuple[str, ...] = (".py",)
#: **非 Python 的源码后缀**（第 111 回合）：**我们解析不了它们**，但**要说清它们存在**
#: ——"诚实降级"：地图里给一行"没解析（没有解析器）"＋文件名（**不是**假装它们不存在）。
UNPARSED_SUFFIXES: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".java",
                                      ".rb", ".c", ".h", ".cpp", ".swift", ".kt")
#: 那一行最多列几个文件名（超了写"还有 N 个"）。
UNPARSED_MAX_NAMES = 12


def _tokens(text: str) -> int:
    from .compaction import estimate_tokens

    return estimate_tokens([{"role": "assistant", "content": text}])


def _signature(node: ast.AST) -> str:
    """参数名 ＋ 默认值 ＋ 返回注解（**只要形状，不要正文**）。"""

    args = getattr(node, "args", None)
    if args is None:
        return ""
    parts: list[str] = []
    for group in (getattr(args, "posonlyargs", []), getattr(args, "args", [])):
        for arg in group:
            text = arg.arg
            parts.append(text)
    if getattr(args, "vararg", None) is not None:
        parts.append(f"*{args.vararg.arg}")
    for arg in getattr(args, "kwonlyargs", []) or []:
        parts.append(arg.arg)
    if getattr(args, "kwarg", None) is not None:
        parts.append(f"**{args.kwarg.arg}")
    returns = getattr(node, "returns", None)
    tail = ""
    if returns is not None:
        try:
            tail = f" -> {ast.unparse(returns)}"
        except Exception:  # noqa: BLE001 — 注解怪就只给形状
            tail = ""
    return f"({', '.join(parts)}){tail}"


def symbols_of(path: str | Path) -> list[str]:
    """一个 `.py` 文件里的**符号行**（模块级类／函数 ＋ 类里的方法，各一层）。"""

    target = Path(path)
    try:
        tree = ast.parse(target.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, OSError):
        return []
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = ""
            try:
                if node.bases:
                    bases = f"({', '.join(ast.unparse(b) for b in node.bases)})"
            except Exception:  # noqa: BLE001
                bases = ""
            out.append(f"class {node.name}{bases}")
            for inner in node.body:
                if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async def" if isinstance(inner, ast.AsyncFunctionDef) else "def"
                    out.append(f"  {prefix} {inner.name}{_signature(inner)}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            out.append(f"{prefix} {node.name}{_signature(node)}")
    return out


def iter_python_files(root: str | Path, *, suffixes: Sequence[str] = MAP_SUFFIXES,
                      max_files: int = MAP_MAX_FILES) -> list[Path]:
    """按路径排序的工作区 Python 文件（**跳过** `.venv`／`node_modules`／`__pycache__` 这些噪音目录）。"""

    base = Path(root)
    skip = {".venv", "node_modules", "__pycache__", ".git", ".coworker", "dist", "build"}
    found: list[Path] = []
    for path in sorted(base.rglob("*")):
        if len(found) >= max_files:
            break
        if path.suffix not in suffixes or not path.is_file():
            continue
        if any(part in skip for part in path.parts):
            continue
        found.append(path)
    return found


def budget_for(*, files_in_chat: Iterable[str] = ()) -> int:
    """**放大规则**：这一轮带过文件 ⇒ ×4（没带就用起点）。"""

    return MAP_TOKENS_START * (MAP_TOKENS_WITH_FILES_FACTOR if list(files_in_chat) else 1)


def unparsed_note(root: str | Path, *, suffixes: Sequence[str] = UNPARSED_SUFFIXES,
                  max_names: int = UNPARSED_MAX_NAMES) -> str:
    """**诚实降级那一行**：**我们解析不了**的非 Python 源码，**列出来说清"没解析"**。

    为什么要有它：地图只抽 Python（标准库 `ast`，**本机没有 tree-sitter**）——
    若一个字都不提，模型会**以为仓库里只有 Python**。这一行**只报文件名**，**不假装有符号**。
    """

    base = Path(root)
    skip = {".venv", "node_modules", "__pycache__", ".git", ".coworker", "dist", "build"}
    names: list[str] = []
    total = 0
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if any(part in skip for part in path.parts):
            continue
        total += 1
        if len(names) < max_names:
            try:
                names.append(str(path.resolve().relative_to(base.resolve())))
            except (ValueError, OSError):
                names.append(str(path))
    if not total:
        return ""
    more = f" (+{total - len(names)} more)" if total > len(names) else ""
    return (f"not parsed (no parser wired for these languages — Python only): "
            f"{', '.join(names)}{more}")


def build_map(root: str | Path, *, files_in_chat: Iterable[str] = (),
              map_tokens: Optional[int] = None,
              max_files: int = MAP_MAX_FILES) -> tuple[str, dict[str, Any]]:
    """`(地图正文, 记账)`。**正文末尾固定一行 `(map ≈ N tokens)`**。

    **有界**：超预算 ⇒ 从后往前丢 ＋ 末尾写 `... (map truncated: N more symbols, budget M tokens)`。
    """

    base = Path(root)
    budget = int(map_tokens if map_tokens is not None else budget_for(files_in_chat=files_in_chat))
    files = iter_python_files(base, max_files=max_files)
    lines: list[str] = []
    kept_symbols = 0
    dropped_symbols = 0
    dropped_files = 0
    for path in files:
        symbols = symbols_of(path)
        if not symbols:
            continue
        try:
            label = str(path.resolve().relative_to(base.resolve()))
        except (ValueError, OSError):
            label = str(path)
        block = [f"{label}:", *symbols]
        # **逐步逼近预算**：整块放不下就**丢掉后面的符号**（先丢符号、再丢文件）。
        candidate = "\n".join(lines + block)
        if _tokens(candidate) <= budget:
            lines.extend(block)
            kept_symbols += len(symbols)
            continue
        room = [f"{label}:"]
        for symbol in symbols:
            if _tokens("\n".join(lines + room + [symbol])) <= budget:
                room.append(symbol)
                kept_symbols += 1
            else:
                dropped_symbols += 1
        if len(room) > 1:
            lines.extend(room)
        else:
            dropped_files += 1
        if _tokens("\n".join(lines)) >= budget:
            dropped_symbols += len(symbols) - (len(room) - 1)
            dropped_files += 1
            break
    text = "\n".join(lines)
    note_unparsed = unparsed_note(base)
    if note_unparsed:
        text = f"{text}\n{note_unparsed}" if text else note_unparsed
    note_bits = []
    if dropped_symbols or dropped_files:
        note_bits.append(f"... (map truncated: {dropped_symbols} more symbols"
                         + (f", {dropped_files} files skipped" if dropped_files else "")
                         + f", budget {budget} tokens)")
    content = "\n".join([text, *note_bits]) if note_bits else text
    # **报的那个数就是"地图正文（不含这一行）"的 token**：`meta` 与正文里那行**同源**，避免两处对不上。
    map_tokens = _tokens(content) if content else 0
    body = f"{content}\n(map ≈ {map_tokens} tokens)" if content else "(map ≈ 0 tokens)"
    meta = {
        "files": len(files),
        "symbols": kept_symbols,
        "dropped_symbols": dropped_symbols,
        "dropped_files": dropped_files,
        "budget_tokens": budget,
        "map_tokens": map_tokens,
    }
    return body, meta
