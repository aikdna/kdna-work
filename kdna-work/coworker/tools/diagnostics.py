"""**W38 第一步 · 编辑后诊断块（最小版）**——第 99 回合，2026-09-28。

**照抄的语义**（顾问实看 opencode `packages/opencode/src/lsp/diagnostic.ts` 那约 40 行）：
**只报 ERROR／每个文件最多 20 条／单文件作用域／超时即放弃**；**结果是"一条结果"进上下文**
（**不是一件新工具** —— 顾问原话"不动 kdnawork 工具面"，所以 `spill` 那一层才是它的落点：
挂在**编辑类工具的结果**后面，**工具池仍是 94 件**）。

**先量**（本件）：今天改完文件，**模型眼前一条诊断都没有**（`bench/harness-parity/diagnostics_census.py`）。

**边界（照写）**：

* 本版只跑**语法级**检查（`python -m py_compile`，永远是"error"档）；
  **类型级**（mypy／pyright）与 **TS**（tsc）留给"真实语言服务"那一件——**本件记 `not_run`**。
* **单文件作用域**：只对**刚被编辑的那一个文件**取诊断（改 A 不报 B）。
* **超时即放弃**：默认 5 s；超时 ⇒ **一行都不报**，只在留痕里记 `timed_out`（**不许把回合挂住**）。
* **封顶**：每文件最多 `MAX_PER_FILE = 20` 条；超了报前 20 条并注明"还有 N 条"。
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

#: **预登记常数**（第 99 回合；照抄 opencode 那 40 行的语义，**不是我们测出来的最优**）。
MAX_PER_FILE = 20
TIMEOUT_SECONDS = 5.0
SEVERITY = "error"
#: **单文件作用域**：只挂在**编辑类工具**后面。**第 203 件逐一钉清"算/不算"**：
#:
#: * `write_file` ✅ —— 改的就是文件内容，参数里就有 `path`；
#: * `replace_in_file` ✅ —— 同上；
#: * **`apply_patch` ✅（第 203 件新增）** —— 它**同样在改文件内容**，只是**路径写在补丁体里**
#:   （`*** Update File: <path>`／`*** Add File: <path>`）⇒ 本件**从补丁体里解析**；
#:   **为什么以前不在名单里**：`:31` 那条注释把范围定成"带 `path` 参数的编辑工具"，而它不是
#:   ⇒ **用 `apply_patch` 改 `.py` 时一个诊断块都不触发**（第 202 件实测：出厂档四趟 **9/57＝16%** 的编辑走它）；
#: * **`apply_unified_diff` ✅（第 203 件新增）** —— 同上，路径取 `+++ b/<path>` 那一行；
#: * **`run_shell` ⛔ 不算** —— 它**可以**写文件，但**今天读不出"改了哪个文件"**（命令是自由文本）
#:   ⇒ **算进去只会产出假诊断**；如实留在边界外（这条边界写在第 200 件的读数里）。
EDIT_TOOLS: tuple[str, ...] = ("write_file", "replace_in_file", "apply_patch", "apply_unified_diff")

#: **补丁类工具里"改了哪个文件"的两条写法**（第 203 件）。
_PATCH_FILE_RE = re.compile(r"^\*\*\*\s+(?:Update|Add) File:\s*(?P<path>\S+)\s*$", re.M)
_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+b/(?P<path>\S+)\s*$", re.M)


def editable_targets(tool_name: str, arguments: dict) -> list[str]:
    """这次编辑**改了哪些文件**（**单文件作用域** ⇒ 调用方只取第一件）。

    `write_file`／`replace_in_file` 走 `path`；`apply_patch`／`apply_unified_diff` **从补丁体解析**
    （第 203 件新增；⛔ 不猜、读不出一律回空）。
    """

    args = arguments or {}
    if tool_name in ("write_file", "replace_in_file"):
        raw = args.get("path")
        return [raw] if isinstance(raw, str) and raw.strip() else []
    if tool_name == "apply_patch":
        return [m.group("path") for m in _PATCH_FILE_RE.finditer(str(args.get("patch") or ""))]
    if tool_name == "apply_unified_diff":
        text = str(args.get("diff") or args.get("patch") or "")
        return [m.group("path") for m in _DIFF_FILE_RE.finditer(text) if m.group("path") != "/dev/null"]
    return []
#: 本版唯一可靠的检查器（`py_compile` 是标准库、永远在）；`mypy` 是**可选**的升级项。
CHECKERS = ("py_compile", "mypy")

_PY_COMPILE_RE = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+)')
#: py_compile 的**错误那一行**长这样：`SyntaxError: invalid syntax` / `IndentationError: …`。
_ERROR_LINE_RE = re.compile(r"^(?P<kind>[A-Za-z_][A-Za-z0-9_.]*Error):\s*(?P<text>.*)$")


def _tokens(text: str) -> int:
    from ..compaction import estimate_tokens

    return estimate_tokens([{"role": "assistant", "content": text}])


def _relative(path: Path, workspace: Optional[Path]) -> str:
    if workspace is not None:
        try:
            return str(path.resolve().relative_to(workspace.resolve()))
        except (ValueError, OSError):
            pass
    return str(path)


def collect(
    path: str | Path,
    *,
    workspace: Optional[str | Path] = None,
    timeout: float = TIMEOUT_SECONDS,
    checker: str = "py_compile",
) -> dict[str, Any]:
    """**单文件**取诊断 ⇒ `{"errors": [...], "timed_out": bool, "checker": …, "reason": …}`。

    **永不抛**：检查器缺失／超时／任何异常 ⇒ 返回**空 errors ＋ 留痕原因**（`reason`）。
    """

    target = Path(path)
    ws = Path(workspace) if workspace is not None else None
    report: dict[str, Any] = {"errors": [], "timed_out": False, "checker": checker,
                              "reason": "", "file": _relative(target, ws)}
    if not target.is_file():
        report["reason"] = "not_a_file"
        return report
    if target.suffix != ".py":
        report["reason"] = "no_checker_for_this_extension"
        return report
    if checker not in CHECKERS:
        report["reason"] = "unknown_checker"
        return report
    # **单文件作用域**：越界（不在工作区里）不查。
    if ws is not None:
        try:
            target.resolve().relative_to(ws.resolve())
        except (ValueError, OSError):
            report["reason"] = "outside_workspace"
            return report

    if checker == "py_compile":
        command = [sys.executable, "-m", "py_compile", str(target)]
    else:
        command = ["mypy", "--no-error-summary", "--hide-error-context", str(target)]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        report["timed_out"] = True
        report["reason"] = "timeout"
        return report
    except FileNotFoundError:
        report["reason"] = "checker_not_installed"
        return report
    except Exception as exc:  # noqa: BLE001 — 诊断永远不许弄坏一轮
        report["reason"] = f"checker_error: {type(exc).__name__}"
        return report

    output = f"{proc.stderr or ''}{proc.stdout or ''}"
    lines = [ln for ln in output.splitlines() if ln.strip()]
    errors = _parse(lines, report["file"])
    report["errors"] = errors[:MAX_PER_FILE]
    report["dropped"] = max(0, len(errors) - MAX_PER_FILE)
    return report


def _parse(lines: list[str], file_label: str) -> list[dict[str, Any]]:
    """**只报 ERROR**：本版把 py_compile 的报错行归一成 `{line, message}`。"""

    errors: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        match = _PY_COMPILE_RE.search(line)
        if match is None:
            continue
        # 往后找**错误那一行**（不是源码行、也不是 caret 行）。
        message = ""
        column = 0
        for follow in lines[index + 1: index + 7]:
            found = _ERROR_LINE_RE.match(follow.strip())
            if found is not None:
                message = f"{found.group('kind')}: {found.group('text')}".strip()
                break
            # **列号**：py_compile 用一行 caret（`^`）指位置 ⇒ 取它的 1-based 列。
            caret = follow.find("^")
            if caret >= 0 and column == 0:
                column = caret + 1
        errors.append({
            "severity": SEVERITY,
            "file": file_label,
            "line": int(match.group("line")),
            "column": column,
            "message": message[:200],
        })
    return errors


def format_block(report: dict[str, Any]) -> str:
    """**回给模型的那一段**（一条结果，**不是一件工具**）。

    **渲染形状照顾问给的逐字格式**（第 101 回合对齐）：

        <diagnostics file="…">
        ERROR [line:col] message
        ... and N more
        </diagnostics>

    **唯一的一处我们自己的补充**：末尾那行 `(diagnostics block ≈ N tokens)` —— 工作清单与第 99／101 件
    的验收都要求"**每轮报 token**"；它**在元素之外**，不污染上面那套可机器解析的形状。
    """

    errors = report.get("errors") or []
    if report.get("timed_out"):
        return ""  # 超时即放弃：一行都不报（只在留痕里记）
    if not errors:
        return ""  # **无错不加噪音**（连"无错误"那一行都不加，见测试）
    body = [f'<diagnostics file="{report.get("file")}">']
    for item in errors:
        body.append(f"ERROR [{item['line']}:{item.get('column', 0)}] {item['message']}")
    if report.get("dropped"):
        body.append(f"... and {report['dropped']} more")
    body.append("</diagnostics>")
    text = "\n".join(body)
    return text + f"\n(diagnostics block ≈ {_tokens(text)} tokens)"


def attach_to_result(content: str, tool_name: str, arguments: dict, *, workspace, enabled: bool,
                     timeout: float = TIMEOUT_SECONDS, checker: str = "py_compile"
                     ) -> tuple[str, Optional[dict[str, Any]]]:
    """**编辑类工具的结果 ⇒ 附上诊断块**（`(新内容, 留痕或 None)`）。

    * **没开**／不是编辑类工具／参数里没有 `path` ⇒ **原样返回**（`None`）；
    * **无错／超时／检查器缺失** ⇒ 也**原样返回**，但**留痕**仍然给出（`reason` 在里面）。
    """

    if not enabled or tool_name not in EDIT_TOOLS:
        return content, None
    targets = editable_targets(tool_name, arguments)
    if not targets:
        return content, None
    raw_path = targets[0]          # **单文件作用域**（第 99 件的口径，第 203 件没动它）
    ws = Path(workspace) if workspace is not None else None
    target = Path(raw_path)
    if ws is not None and not target.is_absolute():
        target = ws / target
    report = collect(target, workspace=ws, timeout=timeout, checker=checker)
    block = format_block(report)
    trace = {
        "file": report.get("file"),
        "errors": len(report.get("errors") or []),
        "dropped": report.get("dropped", 0),
        "timed_out": bool(report.get("timed_out")),
        "reason": report.get("reason", ""),
        "checker": report.get("checker"),
        "block_chars": len(block),
        "block_tokens": _tokens(block) if block else 0,
    }
    if not block:
        return content, trace
    return f"{content}\n\n{block}", trace


# ── 第 203 件 · **项目级检查**（默认关；以 N 尺为验收）────────────────────────────────
#:
#: **它补的是第 200 件量到的那个窄边界**：原来的块**只 `.py`／只语法级／单文件**；
#: 这一层**跑工作区里「现成的自检入口」**（测试／构建／类型检查）⇒ **改完当轮就知道活到底成不成**。
#: **代价有界**（三条硬上限）：**每轮最多跑一次**（引擎侧）、**墙钟上限 20 s（超时即放弃）**、
#: **只回喂失败行 ≤20**；**成功 ⇒ 不加一个字节**（沿用第 165 件的净账口径）。
#: **一键关**：`config.edit_diagnostics_project_check = False`（**默认关**）⇒ **逐字回今天**。
PROJECT_CHECK_TIMEOUT_SECONDS = 20.0
PROJECT_CHECK_MAX_LINES = 20


def project_check_entry(workspace: Any) -> Optional[list[str]]:
    """**只认工作区里"现成的自检入口"**，按**固定优先级**取**一个**（⛔ 不自己发明命令）。

    优先级（第 203 件写死）：`pytest.ini` 或 `tests/` 目录 ⇒ `python -m pytest -x -q`；
    `package.json` 里有 `scripts.test` ⇒ `npm test --silent`；`tsconfig.json` ⇒ `npx tsc --noEmit`；
    **都没有 ⇒ `None`**（回落今天：只走 `py_compile` 那条，**一个字节都不加**）。
    """

    try:
        ws = Path(workspace)
        if (ws / "pytest.ini").is_file() or (ws / "tests").is_dir():
            return [sys.executable, "-m", "pytest", "-x", "-q"]
        pkg = ws / "package.json"
        if pkg.is_file():
            try:
                scripts = (json.loads(pkg.read_text(encoding="utf-8")) or {}).get("scripts") or {}
            except Exception:  # noqa: BLE001 — 读不动就当没有
                scripts = {}
            if "test" in scripts:
                return ["npm", "test", "--silent"]
        if (ws / "tsconfig.json").is_file():
            return ["npx", "tsc", "--noEmit"]
    except Exception:  # noqa: BLE001 — 这只是"有没有现成入口"，绝不许把回合弄坏
        return None
    return None


def project_check(workspace: Any, *, timeout: float = PROJECT_CHECK_TIMEOUT_SECONDS) -> dict[str, Any]:
    """**跑一次**那个现成入口 ⇒ 一份可核报告（`ran`/`ok`/`exit`/`lines`/`command_text`/`dropped`）。

    **超时即放弃**（`timed_out=True`，**不许把回合挂住**）；**没有入口 ⇒ `ran=False`**（不表态）。
    """

    ws = Path(workspace)
    cmd = project_check_entry(ws)
    if cmd is None:
        return {"ran": False, "ok": False, "reason": "工作区里没有现成的自检入口（pytest／npm test／tsc）"}
    text = " ".join(shlex.quote(str(c)) for c in cmd)
    try:
        proc = subprocess.run(cmd, cwd=str(ws), capture_output=True, text=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"ran": True, "ok": False, "timed_out": True, "exit": None,
                "cmd": cmd, "command_text": text, "lines": [], "dropped": 0}
    except OSError as exc:
        return {"ran": False, "ok": False, "reason": f"跑不起来：{type(exc).__name__}",
                "cmd": cmd, "command_text": text}
    raw = f"{proc.stdout or ''}{proc.stderr or ''}"
    lines = [line for line in raw.splitlines() if line.strip()]
    return {"ran": True, "ok": proc.returncode == 0, "timed_out": False, "exit": proc.returncode,
            "cmd": cmd, "command_text": text, "lines": lines[:PROJECT_CHECK_MAX_LINES],
            "dropped": max(0, len(lines) - PROJECT_CHECK_MAX_LINES)}


def format_project_block(report: dict[str, Any]) -> str:
    """**只回喂失败行 ≤20** ＋ 一句"看全量自己跑 `<命令>`"。**成功／没跑 ⇒ 空串**（⛔ 不加一个字节）。"""

    if not report.get("ran") or report.get("ok"):
        return ""
    if report.get("timed_out"):
        head = (f"(项目级检查超过 {int(PROJECT_CHECK_TIMEOUT_SECONDS)}s 被放弃；要看全量自己跑："
                f" `{report.get('command_text', '')}`)")
    else:
        head = (f"(项目级检查没过（exit {report.get('exit')}）；下面是最多 {PROJECT_CHECK_MAX_LINES} 行；"
                f"要看全量自己跑：`{report.get('command_text', '')}`)")
    lines = list(report.get("lines") or [])
    if report.get("dropped"):
        lines.append(f"… 另有 {report['dropped']} 行")
    return "\n".join([head, *lines])
