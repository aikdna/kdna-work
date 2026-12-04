"""Post-edit single-file and bounded project diagnostics (`edit_diagnostics`).

Design invariants (matching OpenCode/Codex single-file post-edit diagnostics):
- ERROR-only reporting, capped at ``MAX_PER_FILE = 20`` per file.
- Single-file scope: editing A only reports diagnostics belonging to A.
- Strictly bounded timeouts: on timeout, emit zero lines and record ``timed_out=True``.
- Never raises and never blocks a turn when a language tool is missing.

Supported languages in ``auto`` mode:
- Python (``.py``): ``python -m py_compile`` (plus explicit ``mypy`` option)
- TypeScript (``.ts``/``.tsx``/``.mts``/``.cts``): ``tsc --noEmit`` when
  ``tsconfig.json`` and ``tsc`` exist; fast Node TypeScript syntax fallback for
  non-JSX ``.ts``/``.mts``/``.cts`` when ``tsc`` is absent
- JavaScript (``.js``/``.mjs``/``.cjs``/``.jsx``): ``node --check`` for
  ``.js``/``.mjs``/``.cjs`` (or ``tsc --noEmit`` when ``tsconfig.json`` + ``tsc`` exist)
- Rust (``.rs``): ``cargo check --message-format=short`` when ``Cargo.toml`` &
  ``cargo`` exist
- Go (``.go``): ``gofmt -e`` fast syntax check followed by ``go vet`` when
  ``go.mod`` & ``go`` exist
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

MAX_PER_FILE = 20
TIMEOUT_SECONDS = 5.0
SEVERITY = "error"

EDIT_TOOLS: tuple[str, ...] = ("write_file", "replace_in_file", "apply_patch", "apply_unified_diff")

_PATCH_FILE_RE = re.compile(r"^\*\*\*\s+(?:Update|Add) File:\s*(?P<path>\S+)\s*$", re.M)
_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+b/(?P<path>\S+)\s*$", re.M)


def editable_targets(tool_name: str, arguments: dict) -> list[str]:
    """Extract edited file paths from edit/patch tool arguments (single-file scope takes [0])."""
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


CHECKERS = ("auto", "py_compile", "mypy", "tsc", "node", "cargo", "gofmt", "go_vet")

_PY_EXTS = frozenset({".py"})
_TS_EXTS = frozenset({".ts", ".tsx", ".mts", ".cts"})
_JS_EXTS = frozenset({".js", ".jsx", ".mjs", ".cjs"})
_RUST_EXTS = frozenset({".rs"})
_GO_EXTS = frozenset({".go"})
_SUPPORTED_EXTS = _PY_EXTS | _TS_EXTS | _JS_EXTS | _RUST_EXTS | _GO_EXTS

_PY_COMPILE_RE = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+)')
_ERROR_LINE_RE = re.compile(r"^(?P<kind>[A-Za-z_][A-Za-z0-9_.]*Error):\s*(?P<text>.*)$")
_MYPY_LINE_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+)(?::(?P<col>\d+))?:\s*error:\s*(?P<msg>.+)$"
)
_TSC_PAREN_RE = re.compile(
    r"^(?P<file>.+?)\((?P<line>\d+),(?P<col>\d+)\):\s*error\s+(?P<code>TS\d+):\s*(?P<msg>.+)$"
)
_TSC_COLON_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+)\s*-\s*error\s+(?P<code>TS\d+):\s*(?P<msg>.+)$"
)
_CARGO_SHORT_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+):\s*error(?:\[(?P<code>[^\]]+)\])?:\s*(?P<msg>.+)$"
)
_GO_DIAG_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+)(?::(?P<col>\d+))?:\s*(?P<msg>.+)$"
)
_NODE_CHECK_LOC_RE = re.compile(r"^(?P<file>.+?):(?P<line>\d+)$")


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


def _find_upward(start_dir: Path, filename: str, stop_at: Optional[Path] = None) -> Optional[Path]:
    """Walk upward from ``start_dir`` for ``filename``, stopping at ``stop_at`` (inclusive)."""
    cur = start_dir.resolve()
    boundary = stop_at.resolve() if stop_at is not None else None
    while True:
        cand = cur / filename
        if cand.is_file():
            return cand
        if boundary is not None and cur == boundary:
            return None
        parent = cur.parent
        if parent == cur:
            return None
        if boundary is not None:
            try:
                parent.relative_to(boundary)
            except ValueError:
                return None
        cur = parent


def _matches_target(raw_file: str, target: Path, base_dir: Optional[Path]) -> bool:
    """Single-file scope guard: True iff diagnostic path resolves to ``target``."""
    try:
        target_res = target.resolve()
        cand = Path(raw_file.strip())
        if not cand.is_absolute() and base_dir is not None:
            cand = base_dir / cand
        if cand.resolve() == target_res:
            return True
    except OSError:
        pass
    return Path(raw_file.strip()).name == target.name and raw_file.strip() == target.name


def _find_tsc(tsconfig_dir: Path, workspace: Optional[Path]) -> Optional[str]:
    candidates: list[Path] = [tsconfig_dir / "node_modules" / ".bin" / "tsc"]
    if workspace is not None:
        candidates.append(workspace / "node_modules" / ".bin" / "tsc")
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("tsc")


def _find_cargo() -> Optional[str]:
    found = shutil.which("cargo")
    if found:
        return found
    homebrew = Path("/opt/homebrew/bin/cargo")
    if homebrew.is_file() and os.access(homebrew, os.X_OK):
        return str(homebrew)
    return None


def _run_bounded(
    command: list[str],
    *,
    cwd: Optional[Path] = None,
    timeout: float = TIMEOUT_SECONDS,
    env: Optional[dict[str, str]] = None,
) -> tuple[Optional[subprocess.CompletedProcess[str]], str, bool]:
    """Run one diagnostic command with strict timeout; returns ``(proc, reason, timed_out)``."""
    try:
        proc = subprocess.run(
            command,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc, "", False
    except subprocess.TimeoutExpired:
        return None, "timeout", True
    except FileNotFoundError:
        return None, "checker_not_installed", False
    except Exception as exc:  # noqa: BLE001 — diagnostics must never break a turn
        return None, f"checker_error: {type(exc).__name__}", False


def _parse(lines: list[str], file_label: str) -> list[dict[str, Any]]:
    """Parse ``py_compile`` stderr lines into normalized ``{severity, file, line, column, message}``."""
    errors: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        match = _PY_COMPILE_RE.search(line)
        if match is None:
            continue
        message = ""
        column = 0
        for follow in lines[index + 1 : index + 7]:
            found = _ERROR_LINE_RE.match(follow.strip())
            if found is not None:
                message = f"{found.group('kind')}: {found.group('text')}".strip()
                break
            caret = follow.find("^")
            if caret >= 0 and column == 0:
                column = caret + 1
        errors.append(
            {
                "severity": SEVERITY,
                "file": file_label,
                "line": int(match.group("line")),
                "column": column,
                "message": message[:200],
            }
        )
    return errors


def _parse_mypy(lines: list[str], target: Path, file_label: str, base_dir: Optional[Path]) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for line in lines:
        m = _MYPY_LINE_RE.match(line.strip())
        if not m:
            continue
        if not _matches_target(m.group("file"), target, base_dir):
            continue
        errors.append(
            {
                "severity": SEVERITY,
                "file": file_label,
                "line": int(m.group("line")),
                "column": int(m.group("col") or 0),
                "message": m.group("msg").strip()[:200],
            }
        )
    return errors


def _parse_tsc(lines: list[str], target: Path, file_label: str, base_dir: Path) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for line in lines:
        stripped = line.strip()
        m = _TSC_PAREN_RE.match(stripped) or _TSC_COLON_RE.match(stripped)
        if not m:
            continue
        if not _matches_target(m.group("file"), target, base_dir):
            continue
        errors.append(
            {
                "severity": SEVERITY,
                "file": file_label,
                "line": int(m.group("line")),
                "column": int(m.group("col")),
                "message": f"{m.group('code')}: {m.group('msg').strip()}"[:200],
            }
        )
    return errors


def _parse_node_check(lines: list[str], file_label: str) -> list[dict[str, Any]]:
    line_num = 1
    column = 0
    message = ""
    for line in lines:
        m = _NODE_CHECK_LOC_RE.match(line.strip())
        if m and line_num == 1:
            line_num = int(m.group("line"))
            continue
        caret = line.find("^")
        if caret >= 0 and column == 0 and line.strip().startswith("^"):
            column = caret + 1
            continue
        err = _ERROR_LINE_RE.match(line.strip())
        if err:
            message = f"{err.group('kind')}: {err.group('text')}".strip()
            break
    if not message:
        return []
    return [
        {
            "severity": SEVERITY,
            "file": file_label,
            "line": line_num,
            "column": column,
            "message": message[:200],
        }
    ]


def _parse_cargo_short(lines: list[str], target: Path, file_label: str, base_dir: Path) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for line in lines:
        m = _CARGO_SHORT_RE.match(line.strip())
        if not m:
            continue
        if not _matches_target(m.group("file"), target, base_dir):
            continue
        code = m.group("code")
        msg = f"{code}: {m.group('msg').strip()}" if code else m.group("msg").strip()
        errors.append(
            {
                "severity": SEVERITY,
                "file": file_label,
                "line": int(m.group("line")),
                "column": int(m.group("col")),
                "message": msg[:200],
            }
        )
    return errors


def _parse_go_lines(lines: list[str], target: Path, file_label: str, base_dir: Optional[Path]) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _GO_DIAG_RE.match(stripped)
        if not m:
            continue
        if not _matches_target(m.group("file"), target, base_dir):
            continue
        errors.append(
            {
                "severity": SEVERITY,
                "file": file_label,
                "line": int(m.group("line")),
                "column": int(m.group("col") or 0),
                "message": m.group("msg").strip()[:200],
            }
        )
    return errors


def _check_ts_with_node_strip(
    target: Path,
    *,
    file_label: str,
    timeout: float,
) -> tuple[list[dict[str, Any]], str, bool]:
    node_bin = shutil.which("node")
    if not node_bin:
        return [], "checker_not_installed", False
    script = (
        "const fs=require('fs'), m=require('module');"
        "if(typeof m.stripTypeScriptTypes!=='function'){process.exit(2);}"
        "try{m.stripTypeScriptTypes(fs.readFileSync(process.argv[1],'utf8'));}"
        "catch(e){console.error(JSON.stringify({code:e.code||'',msg:e.message||String(e)}));process.exit(1);}"
    )
    env = {**os.environ, "NODE_NO_WARNINGS": "1"}
    proc, reason, timed_out = _run_bounded(
        [node_bin, "-e", script, str(target)], timeout=timeout, env=env
    )
    if proc is None:
        return [], reason, timed_out
    if proc.returncode == 0:
        return [], "", False
    if proc.returncode == 2:
        return [], "checker_not_installed", False
    raw = (proc.stderr or proc.stdout or "").strip()
    msg = ""
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                if data.get("code") == "ERR_INVALID_TYPESCRIPT_SYNTAX" or data.get("msg"):
                    msg = f"SyntaxError: {data.get('msg') or raw}"
                    break
            except json.JSONDecodeError:
                pass
    if not msg:
        return [], "", False
    return (
        [
            {
                "severity": SEVERITY,
                "file": file_label,
                "line": 1,
                "column": 0,
                "message": msg[:200],
            }
        ],
        "",
        False,
    )


def _finalize_report(
    report: dict[str, Any],
    errors: list[dict[str, Any]],
    *,
    reason: str = "",
    timed_out: bool = False,
) -> dict[str, Any]:
    report["timed_out"] = timed_out
    report["reason"] = reason
    report["errors"] = errors[:MAX_PER_FILE]
    report["dropped"] = max(0, len(errors) - MAX_PER_FILE)
    return report


def collect(
    path: str | Path,
    *,
    workspace: Optional[str | Path] = None,
    timeout: float = TIMEOUT_SECONDS,
    checker: str = "auto",
) -> dict[str, Any]:
    """Collect single-file error diagnostics (never raises; bounded timeout)."""
    target = Path(path)
    ws = Path(workspace) if workspace is not None else None
    file_label = _relative(target, ws)
    report: dict[str, Any] = {
        "errors": [],
        "timed_out": False,
        "checker": checker,
        "reason": "",
        "file": file_label,
    }
    if not target.is_file():
        report["reason"] = "not_a_file"
        return report
    if checker not in CHECKERS:
        report["reason"] = "unknown_checker"
        return report
    suffix = target.suffix.lower()
    if suffix not in _SUPPORTED_EXTS:
        report["reason"] = "no_checker_for_this_extension"
        return report

    # Single-file workspace scope check.
    if ws is not None:
        try:
            target.resolve().relative_to(ws.resolve())
        except (ValueError, OSError):
            report["reason"] = "outside_workspace"
            return report

    # Python (.py)
    if suffix in _PY_EXTS:
        eff = "py_compile" if checker == "auto" else checker
        if eff not in {"py_compile", "mypy"}:
            report["reason"] = "no_checker_for_this_extension"
            return report
        report["checker"] = eff
        if eff == "py_compile":
            command = [sys.executable, "-m", "py_compile", str(target)]
        else:
            command = ["mypy", "--no-error-summary", "--hide-error-context", str(target)]
        proc, reason, timed_out = _run_bounded(command, timeout=timeout)
        if proc is None:
            return _finalize_report(report, [], reason=reason, timed_out=timed_out)
        output = f"{proc.stderr or ''}{proc.stdout or ''}"
        lines = [ln for ln in output.splitlines() if ln.strip()]
        errors = (
            _parse(lines, file_label)
            if eff == "py_compile"
            else _parse_mypy(lines, target, file_label, ws or target.parent)
        )
        return _finalize_report(report, errors)

    # TypeScript / JavaScript (.ts/.tsx/.mts/.cts/.js/.jsx/.mjs/.cjs)
    if suffix in (_TS_EXTS | _JS_EXTS):
        tsconfig = _find_upward(target.parent, "tsconfig.json", stop_at=ws)
        if checker in {"auto", "tsc"} and tsconfig is not None:
            tsc_bin = _find_tsc(tsconfig.parent, ws)
            if tsc_bin is not None:
                report["checker"] = "tsc"
                proc, reason, timed_out = _run_bounded(
                    [tsc_bin, "--noEmit", "--pretty", "false", "-p", str(tsconfig)],
                    cwd=tsconfig.parent,
                    timeout=timeout,
                )
                if proc is None:
                    return _finalize_report(report, [], reason=reason, timed_out=timed_out)
                output = f"{proc.stdout or ''}\n{proc.stderr or ''}"
                lines = [ln for ln in output.splitlines() if ln.strip()]
                return _finalize_report(
                    report, _parse_tsc(lines, target, file_label, tsconfig.parent)
                )
            if checker == "tsc":
                report["checker"] = "tsc"
                report["reason"] = "checker_not_installed"
                return report
        elif checker == "tsc":
            report["checker"] = "tsc"
            report["reason"] = "no_project_config"
            return report

        if checker in {"auto", "node"}:
            if suffix in {".js", ".mjs", ".cjs"}:
                node_bin = shutil.which("node")
                report["checker"] = "node"
                if not node_bin:
                    report["reason"] = "checker_not_installed"
                    return report
                proc, reason, timed_out = _run_bounded([node_bin, "--check", str(target)], timeout=timeout)
                if proc is None:
                    return _finalize_report(report, [], reason=reason, timed_out=timed_out)
                if proc.returncode == 0:
                    return _finalize_report(report, [])
                output = f"{proc.stderr or ''}\n{proc.stdout or ''}"
                return _finalize_report(report, _parse_node_check(output.splitlines(), file_label))
            if suffix in {".ts", ".mts", ".cts"}:
                report["checker"] = "node"
                errors, reason, timed_out = _check_ts_with_node_strip(
                    target, file_label=file_label, timeout=timeout
                )
                return _finalize_report(report, errors, reason=reason, timed_out=timed_out)
            report["checker"] = "tsc"
            report["reason"] = "checker_not_installed"
            return report

        report["reason"] = "no_checker_for_this_extension"
        return report

    # Rust (.rs)
    if suffix in _RUST_EXTS:
        if checker not in {"auto", "cargo"}:
            report["reason"] = "no_checker_for_this_extension"
            return report
        report["checker"] = "cargo"
        cargo_toml = _find_upward(target.parent, "Cargo.toml", stop_at=ws)
        if cargo_toml is None:
            report["reason"] = "no_project_config"
            return report
        cargo_bin = _find_cargo()
        if cargo_bin is None:
            report["reason"] = "checker_not_installed"
            return report
        proc, reason, timed_out = _run_bounded(
            [cargo_bin, "check", "--message-format=short", "--manifest-path", str(cargo_toml)],
            cwd=cargo_toml.parent,
            timeout=timeout,
        )
        if proc is None:
            return _finalize_report(report, [], reason=reason, timed_out=timed_out)
        output = f"{proc.stderr or ''}\n{proc.stdout or ''}"
        lines = [ln for ln in output.splitlines() if ln.strip()]
        return _finalize_report(
            report, _parse_cargo_short(lines, target, file_label, cargo_toml.parent)
        )

    # Go (.go)
    if suffix in _GO_EXTS:
        if checker not in {"auto", "gofmt", "go_vet"}:
            report["reason"] = "no_checker_for_this_extension"
            return report
        started = time.monotonic()
        if checker in {"auto", "gofmt"}:
            gofmt_bin = shutil.which("gofmt")
            if gofmt_bin is not None:
                report["checker"] = "gofmt"
                proc, reason, timed_out = _run_bounded(
                    [gofmt_bin, "-e", str(target)],
                    cwd=target.parent,
                    timeout=min(timeout, 3.0),
                )
                if proc is None:
                    return _finalize_report(report, [], reason=reason, timed_out=timed_out)
                if proc.returncode != 0:
                    output = f"{proc.stderr or ''}\n{proc.stdout or ''}"
                    lines = [ln for ln in output.splitlines() if ln.strip()]
                    return _finalize_report(
                        report, _parse_go_lines(lines, target, file_label, target.parent)
                    )
                if checker == "gofmt":
                    return _finalize_report(report, [])
            elif checker == "gofmt":
                report["checker"] = "gofmt"
                report["reason"] = "checker_not_installed"
                return report

        go_bin = shutil.which("go")
        go_mod = _find_upward(target.parent, "go.mod", stop_at=ws)
        if go_bin is not None and go_mod is not None:
            remaining = max(0.5, timeout - (time.monotonic() - started))
            report["checker"] = "go_vet"
            try:
                rel_pkg = target.parent.resolve().relative_to(go_mod.parent.resolve())
                pkg_arg = "." if str(rel_pkg) in {"", "."} else f"./{rel_pkg.as_posix()}"
            except ValueError:
                pkg_arg = "."
            proc, reason, timed_out = _run_bounded(
                [go_bin, "vet", pkg_arg],
                cwd=go_mod.parent,
                timeout=remaining,
            )
            if proc is None:
                return _finalize_report(report, [], reason=reason, timed_out=timed_out)
            if proc.returncode == 0:
                return _finalize_report(report, [])
            output = f"{proc.stderr or ''}\n{proc.stdout or ''}"
            lines = [ln for ln in output.splitlines() if ln.strip()]
            return _finalize_report(
                report, _parse_go_lines(lines, target, file_label, go_mod.parent)
            )
        if checker == "go_vet":
            report["checker"] = "go_vet"
            report["reason"] = "checker_not_installed" if go_bin is None else "no_project_config"
            return report
        if report["checker"] == "auto":
            report["checker"] = "gofmt"
            report["reason"] = "checker_not_installed"
        return _finalize_report(report, [])

    report["reason"] = "no_checker_for_this_extension"
    return report


def format_block(report: dict[str, Any]) -> str:
    """Format diagnostic block appended to edit tool results (empty on clean/timeout)."""
    errors = report.get("errors") or []
    if report.get("timed_out"):
        return ""
    if not errors:
        return ""
    body = [f'<diagnostics file="{report.get("file")}">']
    for item in errors:
        body.append(f"ERROR [{item['line']}:{item.get('column', 0)}] {item['message']}")
    if report.get("dropped"):
        body.append(f"... and {report['dropped']} more")
    body.append("</diagnostics>")
    text = "\n".join(body)
    return text + f"\n(diagnostics block ≈ {_tokens(text)} tokens)"


def attach_to_result(
    content: str,
    tool_name: str,
    arguments: dict,
    *,
    workspace,
    enabled: bool,
    timeout: float = TIMEOUT_SECONDS,
    checker: str = "auto",
) -> tuple[str, Optional[dict[str, Any]]]:
    """Append post-edit diagnostics to an edit tool result if any errors exist."""
    if not enabled or tool_name not in EDIT_TOOLS:
        return content, None
    targets = editable_targets(tool_name, arguments)
    if not targets:
        return content, None
    raw_path = targets[0]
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


# ── Project-level bounded check (opt-in via edit_diagnostics_project_check) ──

PROJECT_CHECK_TIMEOUT_SECONDS = 20.0
PROJECT_CHECK_MAX_LINES = 20


def project_check_entry(workspace: Any) -> Optional[list[str]]:
    """Detect existing project check command by fixed priority without inventing scripts."""
    try:
        ws = Path(workspace)
        if (ws / "pytest.ini").is_file() or (ws / "tests").is_dir():
            return [sys.executable, "-m", "pytest", "-x", "-q"]
        pkg = ws / "package.json"
        if pkg.is_file():
            try:
                scripts = (json.loads(pkg.read_text(encoding="utf-8")) or {}).get("scripts") or {}
            except Exception:  # noqa: BLE001
                scripts = {}
            if "test" in scripts:
                return ["npm", "test", "--silent"]
        if (ws / "tsconfig.json").is_file():
            return ["npx", "tsc", "--noEmit"]
        if (ws / "Cargo.toml").is_file():
            cargo_bin = _find_cargo() or "cargo"
            return [cargo_bin, "check", "--message-format=short"]
        if (ws / "go.mod").is_file():
            return ["go", "vet", "./..."]
    except Exception:  # noqa: BLE001
        return None
    return None


def project_check(workspace: Any, *, timeout: float = PROJECT_CHECK_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Run the detected project self-check once with strict wall-clock cap."""
    ws = Path(workspace)
    cmd = project_check_entry(ws)
    if cmd is None:
        return {
            "ran": False,
            "ok": False,
            "reason": "工作区里没有现成的自检入口（pytest／npm test／tsc／cargo／go vet）",
        }
    text = " ".join(shlex.quote(str(c)) for c in cmd)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ws),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ran": True,
            "ok": False,
            "timed_out": True,
            "exit": None,
            "cmd": cmd,
            "command_text": text,
            "lines": [],
            "dropped": 0,
        }
    except OSError as exc:
        return {
            "ran": False,
            "ok": False,
            "reason": f"跑不起来：{type(exc).__name__}",
            "cmd": cmd,
            "command_text": text,
        }
    raw = f"{proc.stdout or ''}{proc.stderr or ''}"
    lines = [line for line in raw.splitlines() if line.strip()]
    return {
        "ran": True,
        "ok": proc.returncode == 0,
        "timed_out": False,
        "exit": proc.returncode,
        "cmd": cmd,
        "command_text": text,
        "lines": lines[:PROJECT_CHECK_MAX_LINES],
        "dropped": max(0, len(lines) - PROJECT_CHECK_MAX_LINES),
    }


def format_project_block(report: dict[str, Any]) -> str:
    """Format failing project-check lines (<=20); empty string when passing or not run."""
    if not report.get("ran") or report.get("ok"):
        return ""
    if report.get("timed_out"):
        head = (
            f"(项目级检查超过 {int(PROJECT_CHECK_TIMEOUT_SECONDS)}s 被放弃；要看全量自己跑："
            f" `{report.get('command_text', '')}`)"
        )
    else:
        head = (
            f"(项目级检查没过（exit {report.get('exit')}）；下面是最多 {PROJECT_CHECK_MAX_LINES} 行；"
            f"要看全量自己跑：`{report.get('command_text', '')}`)"
        )
    lines = list(report.get("lines") or [])
    if report.get("dropped"):
        lines.append(f"… 另有 {report['dropped']} 行")
    return "\n".join([head, *lines])
