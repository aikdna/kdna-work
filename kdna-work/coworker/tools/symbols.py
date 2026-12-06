"""On-demand symbol lookup (`find_symbol`) — "where is this defined?" / "who uses it?".

**Why a tool, not a resident map**: a symbol map pasted into every turn is a big constant
context cost and it does not answer the question the caller actually has. This tool is the
opposite shape — **you ask, and it returns only the hit lines** (`path:line`, plus the
signature for definitions). Source: our own `repomap` work (W38 half 2) and the locator
studies (turns 206–208): the model locates by reading whole files; this gives it a single
targeted query instead.

**Scope, stated honestly**:

* **Python only** (stdlib `ast`). Other languages have no parser here, so they are
  **reported, not parsed** (one footer line, same convention as `coworker/repomap.py`).
* **Bounded output**: at most `MAX_LINES` rows; the remainder is summarised as
  `... and N more` so a wide query can never blow up the context.
* **Read-only** and workspace-scoped (a `path` that escapes the workspace is refused).
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterator, Optional

from coworker.tools import schema as ai

# One source of truth for "directories we never walk" (kept in lockstep with `grep`).
from .search import _IGNORE_DIRS as _IGNORE_DIRS  # noqa: PLC2701

#: Hard cap on rows returned by one call (the caller may ask for fewer, never more).
MAX_LINES = 50
#: Cap on files parsed in a single call (a wide tree must not turn into a stall).
MAX_FILES = 400
#: How many unparsed source files to name in the honest-degradation footer.
UNPARSED_MAX_NAMES = 8

UNPARSED_SUFFIXES: tuple[str, ...] = (
    ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".java",
    ".rb", ".c", ".h", ".cpp", ".swift", ".kt",
)

_SCHEMA = {
    "type": "function",
    "function": {
        "name": "find_symbol",
        "description": (
            "Look up a Python symbol without reading whole files. `what='definitions'` "
            "(default) returns where the name is defined as `path:line` plus its signature; "
            "`what='references'` returns every place the name is used, as `path:line` — use it "
            "to answer \"what breaks if I change this?\". Python only: other languages have no "
            "parser here and are reported, never guessed. Output is capped. Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Exact symbol name (function, method or class).",
                },
                "what": {
                    "type": "string",
                    "enum": ["definitions", "references"],
                    "description": (
                        "'definitions' (default) = where it is defined; "
                        "'references' = every place the name is used."
                    ),
                },
                "path": {
                    "type": "string",
                    "description": "Subdirectory or file to search (default: whole workspace).",
                },
                "max_results": {
                    "type": "integer",
                    "description": f"Max rows (default {MAX_LINES}, hard cap {MAX_LINES}).",
                },
            },
            "required": ["name"],
        },
    },
}


def _iter_python(root: Path, base: Path) -> Iterator[Path]:
    """Python files under `base`, skipping generated/dependency directories, capped."""

    seen = 0
    candidates = [base] if base.is_file() else sorted(base.rglob("*.py"))
    for path in candidates:
        if path.suffix != ".py":
            continue
        if any(part in _IGNORE_DIRS for part in path.parts):
            continue
        seen += 1
        if seen > MAX_FILES:
            return
        yield path


def _signature(node: ast.AST) -> str:
    """`def f(a, b=1) -> int` / `class C(Base)` — shape only, never the body."""

    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        return f"class {node.name}({bases})" if bases else f"class {node.name}"
    assert isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    args = node.args

    def render(arg: ast.arg, default: ast.AST | None) -> str:
        text = arg.arg
        if arg.annotation is not None:
            text += f": {ast.unparse(arg.annotation)}"
        if default is not None:
            text += f"={ast.unparse(default)}"
        return text

    positional = [*args.posonlyargs, *args.args]
    defaults: list[ast.AST | None] = [None] * (len(positional) - len(args.defaults))
    defaults += list(args.defaults)
    parts = [render(arg, default) for arg, default in zip(positional, defaults)]
    if args.vararg is not None:
        parts.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        parts.append("*")
    parts.extend(render(arg, default) for arg, default in zip(args.kwonlyargs, args.kw_defaults))
    if args.kwarg is not None:
        parts.append("**" + args.kwarg.arg)
    returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    keyword = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    return f"{keyword} {node.name}({', '.join(parts)}){returns}"


def _definitions(tree: ast.AST, name: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == name:
                out.append((node.lineno, _signature(node)))
    return out


def _references(tree: ast.AST, name: str) -> list[int]:
    out: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id == name:
            out.append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr == name:
            out.append(node.lineno)
    return out


def symbols_tools(workspace: str) -> list:
    root = Path(workspace).resolve()

    def find_symbol(
        name: str,
        what: str = "definitions",
        path: str = ".",
        max_results: int = MAX_LINES,
    ) -> dict[str, Any]:
        symbol = str(name or "").strip()
        if not symbol:
            return {"error": "name is required"}
        mode = str(what or "definitions").strip().lower()
        if mode not in ("definitions", "references"):
            return {"error": "what must be 'definitions' or 'references'"}

        base = (root / (path or ".")).resolve()
        try:
            base.relative_to(root)  # keep the search inside the workspace
        except ValueError:
            return {"error": "path escapes the workspace"}
        if not base.exists():
            return {"error": f"path not found: {path}"}

        cap = max_results if isinstance(max_results, int) and max_results > 0 else MAX_LINES
        cap = min(cap, MAX_LINES)

        rows: list[str] = []
        hits = 0
        for file in _iter_python(root, base):
            try:
                tree = ast.parse(file.read_text(encoding="utf-8", errors="replace"))
            except (SyntaxError, ValueError):
                continue                      # unparseable file: skipped, not guessed
            rel = file.relative_to(root).as_posix()
            found = (_definitions(tree, symbol) if mode == "definitions"
                     else [(line, "") for line in _references(tree, symbol)])
            for line, signature in sorted(found):
                hits += 1
                if len(rows) < cap:
                    rows.append(f"{rel}:{line}" + (f"  {signature}" if signature else ""))

        result: dict[str, Any] = {
            "engine": "ast",
            "name": symbol,
            "what": mode,
            "count": hits,
            "results": rows,
        }
        note: list[str] = []
        if hits > len(rows):
            note.append(f"... and {hits - len(rows)} more")
        scanning_dir = base if base.is_dir() else base.parent
        unparsed = sorted(
            p.relative_to(root).as_posix()
            for p in scanning_dir.rglob("*")
            if p.is_file() and p.suffix in UNPARSED_SUFFIXES
            and not any(part in _IGNORE_DIRS for part in p.parts)
        )
        if unparsed:
            named = ", ".join(unparsed[:UNPARSED_MAX_NAMES])
            more = f" (+{len(unparsed) - UNPARSED_MAX_NAMES} more)" if len(unparsed) > UNPARSED_MAX_NAMES else ""
            note.append(
                f"not parsed: {len(unparsed)} non-Python source file(s) have no parser here "
                f"({named}{more})"
            )
        if note:
            result["note"] = " | ".join(note)
        return result

    find_symbol.__name__ = "find_symbol"
    find_symbol.__doc__ = _SCHEMA["function"]["description"]
    find_symbol.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name="find_symbol",
        category="search",
        risk_level="low",
        capabilities=["search"],
        requires_approval=False,
    )
    find_symbol.__coworker_schema__ = _SCHEMA
    return [find_symbol]
