#!/usr/bin/env python3
"""Automated gate for repository credential-handling rules.

Verifies three checks backed by `scripts/secret_mask.py`:

- **R-a**: No script under `scripts/**/*.py` or `e2e-workspace/**/*.py` accepts
  credentials via CLI flags (`add_argument("--<*key|token|secret|password*>")`).
- **R-b**: Optional log-directory scan (`--logs-dir`, default `/private/tmp`)
  reports zero true credential hits (prints file:line only, never secret text;
  cleanly skips when no matching logs exist).
- **R-c**: `secret_mask.py --self-test` passes and `--scan` output distinguishes
  `true_hits` from `false_positives` using `VENDOR_PREFIX_RE` for redaction.

Usage: `python3 scripts/check_credential_rules.py` (invoked by `make lint` and
`scripts/run_python_gates.py`).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SECRET_MASK = REPO / "scripts" / "secret_mask.py"
#: 扫 argv 面的范围（本仓的脚本；产品代码不在本闸门里——它不接收凭据参数）。
ARGV_SCAN_DIRS = ("scripts", "e2e-workspace")
ARGV_PATTERN = re.compile(r"""add_argument\(\s*["']--[A-Za-z0-9_-]*(?:key|token|secret|password)""", re.I)


def check_argv_discipline() -> list[str]:
    problems: list[str] = []
    for sub in ARGV_SCAN_DIRS:
        root = REPO / sub
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            text = path.read_text(encoding="utf-8", errors="replace")
            for match in ARGV_PATTERN.finditer(text):
                line = text[: match.start()].count("\n") + 1
                problems.append(
                    f"CRED_ARGV: {path.relative_to(REPO)}:{line} 把疑似凭据当成命令行参数收"
                    "（凭据只许从 stdin 或 0600 临时文件进）"
                )
    return problems


def scan_turn_logs(logs_dir: str, pattern: str = "c12-turn*.log") -> tuple[dict, list[str]]:
    """跑一次遮蔽器的扫描（**只拿计数与命中坐标，不拿内容**）⇒ `(汇总, 问题)`。"""

    root = Path(logs_dir)
    files = sorted(root.glob(pattern)) if root.is_dir() else []
    if not files:
        return {"scanned_files": 0, "true_hits": 0, "false_positives": 0}, []
    proc = subprocess.run(
        [sys.executable, str(SECRET_MASK), "--scan", *[str(f) for f in files]],
        cwd=str(REPO), capture_output=True, text=True,
    )
    text = proc.stdout or ""
    # 汇总就是第一段 JSON（其后是逐条 `文件:行 规则 判决`）。
    end = text.find("}")
    summary = json.loads(text[: end + 1]) if end > 0 else {}
    problems: list[str] = []
    if summary.get("true_hits"):
        for line in text.splitlines():
            if line.startswith("  ") and line.rstrip().endswith(" true"):
                problems.append(f"CRED_IN_LOG: 回合日志里还有真命中 → {line.strip()}")
    return summary, problems


def check_scanner_reports_two_numbers() -> tuple[list[str], str]:
    problems: list[str] = []
    self_test = subprocess.run(
        [sys.executable, str(SECRET_MASK), "--self-test"],
        cwd=str(REPO), capture_output=True, text=True,
    )
    if self_test.returncode != 0:
        problems.append("CRED_SCANNER_SELFTEST: `secret_mask.py --self-test` 没过（两条负向有牙才算数）")
    probe = subprocess.run(
        [sys.executable, str(SECRET_MASK), "--scan", str(SECRET_MASK)],
        cwd=str(REPO), capture_output=True, text=True,
    )
    out = probe.stdout or ""
    missing = [name for name in ("true_hits", "false_positives") if name not in out]
    if missing:
        problems.append(f"CRED_SCANNER_COUNTS: `--scan` 没有分开报这两个数：{'、'.join(missing)}")
    reading = "（两个数都在）" if not missing else "（缺数）"
    return problems, reading


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--logs-dir", default="/private/tmp")
    parser.add_argument("--pattern", default="c12-turn*.log")
    args = parser.parse_args(argv)

    problems = check_argv_discipline()
    summary, log_problems = scan_turn_logs(args.logs_dir, args.pattern)
    problems.extend(log_problems)
    count_problems, reading = check_scanner_reports_two_numbers()
    problems.extend(count_problems)

    print(
        f"凭据三条纪律："
        f"(a) argv 扫描 {len(ARGV_SCAN_DIRS)} 个目录 · "
        f"(b) 回合日志 扫了 {summary.get('scanned_files', 0)} 份 / 真命中 {summary.get('true_hits', 0)} "
        f"/ 假阳性 {summary.get('false_positives', 0)} · "
        f"(c) 扫描器两个数 {reading} · 红的 {len(problems)}"
    )
    if problems:
        print("\n".join(problems))
        return 1
    print("✓ (a) 本仓脚本没有把凭据当 argv 收／✓ (b) 手上的回合日志真命中 = 0／✓ (c) 扫描器分报真命中与假阳性")
    print(
        '⚠️ 边界：**"捕获器出栈那一刻调不调遮蔽"取决于产日志的那个工具（不在本仓）**——'
        '本闸门只保证"我们手上的日志是干净的 ＋ 工具与规则在"'
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
