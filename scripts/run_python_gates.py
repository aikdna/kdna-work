#!/usr/bin/env python3
"""**门族的"每天都跑 ＋ 红了点名"入口**（第 74 回合，2026-09-27）。

**为什么需要它**（本件查出来的实锤）：`make lint` 里那一串 `check_*.py` 是**顺序执行**的，
而 `make` 在**第一条红处就停**——所以排在它后面的门**一次都没跑过**。第 72 件顺手查出来的
那条既有红（`check_session_contract.py`：代码里 `PROJECT_PAUSED` 进了 `REFUSAL_HTTP`、
契约 JSON 没跟上，**自 `44699c32`（第 45 回合）起就在红**）正是这么**活了 29 个回合没人知道**：
它把 `check_i18n.py` 与 `check_upstream_drift.py` 一起挡在后面，而本地每一轮的门清单里
**根本没有 `make lint`**（那条纪律只写在散文与 CI 里）。

**它做什么**：把同一族门**逐条跑完**（**不在第一条红处停下**），给每条门一行读数，
失败时**点名到脚本 ＋ 那一条门自己的失败首行**；最后报"红了 K 条：…"，任何一条红 ⇒ 退出码 1。

**它的落点**：`make test`（＝本地每一轮**都会跑**的那个后端入口）。它**不替代** `make lint`
（CI 仍然跑 `make lint`）；它只是让"红了"这件事**在每天都跑的地方出现一次，并且点名**。

跑：`python3 scripts/run_python_gates.py`（`--list` 只列门；`--verbose` 连每一条门的完整输出）。

**耗时读数（第 120 件，纯仪器）**：每道门打完自己的 `✓`／`✗` 行后，各打一行
`gate <名字> <秒>`（名字＝脚本名去掉 `.py`），末尾再打一行 `gate-total <门数> gates <秒>`。
**它只加打印，不动门集合／判据／负向／通过语义**（同一批门、同样判据、同样负向；
`run_gates(..., runner=...)` 的注入式自测照跑）。用途：给"哪几道门可以按路径条件化、
能省多少"提供有数依据（Owner 问的"提速"）。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

REPO = Path(__file__).resolve().parent.parent

#: 门族（与 `make lint` 末尾那一串**同一族**；顺序照抄 Makefile，便于两边对照）。
GATES: tuple[str, ...] = (
    "scripts/check_project_contract.py",
    "scripts/check_payload_generations.py",
    "scripts/check_prompt_invariants.py",
    "scripts/check_declared_consumers.py",
    "scripts/check_credential_rules.py",
    "scripts/check_session_contract.py",
    "scripts/check_i18n.py",
    "scripts/check_upstream_drift.py",
    # 引擎面测试的"常设门"（第 117 件立／第 118 件接成单一来源）：W 族＋引擎面的 pytest
    # （`test_w*.py`）**逐条跑完、红了点名到用例**——补上"几百个 pytest 文件不在任何常规门里、
    # 红了没人知道"那个洞（`test_w4_stop` 的红从 09-24 挂到 09-28 才被偶然发现）。
    # 排除口径**从 CI 冻结台账导出**（不在这里定义）；口径逐字＝
    # "W 族全绿（不含已退役卫星线 `test_w8b_*` 中由 CI 台账归因的那批；其红由 CI 台账归因）"。
    # 自带两条负向（故意弄红必点名／排除口径不一致必红）。
    "scripts/check_engine_tests_sweep.py",
    # **第 215 件 · 声明面迁移门**：改了"能力表／工具池声明面"就必须把钉它的测试一起迁
    # （同一形状第二次复发 ⇒ 升级成机器闸门）。它钉的是 `test_catalog.py` 的**冻结等价集合**
    # 与 persona 的 `tools:` 声明 —— 这两类**不在 `test_w*.py` 的引擎测试门里**，
    # 所以第 209 件漏迁的 4 条钉子能一直红着没人知道。自带一条负向（拿掉声明面 ⇒ 当场红）。
    # 与引擎测试门同样**只在 runner 这侧**（⛔ 不在 `make lint` 再放一遍，免得一跳跑两遍）。
    "scripts/check_declaration_surface_migration.py",
)

#: 一眼能看出"这是这条门的失败行"的前缀/子串（门族自己的输出风格：✗ / MISMATCH / FAILED / 门红）。
_FAILURE_MARKERS = ("✗", "MISMATCH", "FAILED", "门红", "Traceback (most recent call last)")


def _failure_line(output: str) -> str:
    """这条门的**失败首行**（点名用）——找不到就退回最后一行非空。"""
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    for line in lines:
        if any(marker in line for marker in _FAILURE_MARKERS):
            return line
    return lines[-1] if lines else "（这条门没有任何输出）"


def _readable_tail(output: str) -> str:
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def run_gates(
    gates: Iterable[str],
    *,
    runner: Optional[Callable[[str], tuple[int, str]]] = None,
    verbose: bool = False,
    out: Optional[Callable[[str], None]] = None,
) -> tuple[int, list[dict]]:
    """**逐条跑完**（不在第一条红处停），返回 `(退出码, 每条的读数)`。

    `runner` 可注入（自测用：塞一条假的红门 ⇒ 必须点名）。
    """

    say = out or print
    run = runner or _subprocess_runner
    rows: list[dict] = []
    for gate in gates:
        _started = time.monotonic()
        code, output = run(gate)
        seconds = time.monotonic() - _started
        red = code != 0
        rows.append(
            {
                "gate": gate,
                "code": code,
                "red": red,
                "seconds": seconds,
                "detail": _failure_line(output) if red else _readable_tail(output),
                "output": output,
            }
        )
        if red:
            say(f"✗ {gate}  ← 门红：{_failure_line(output)}")
            if verbose and output:
                say(output)
        else:
            say(f"✓ {gate}  {_readable_tail(output)}")
        # **第 120 件（纯仪器）**：每道门各打一行耗时，机器可读，供"该怎么切门"取数。
        say(f"gate {Path(gate).stem} {seconds:.1f}")
    reds = [row["gate"] for row in rows if row["red"]]
    total = sum(row["seconds"] for row in rows)
    if reds:
        say(f"门族：红了 {len(reds)} 条 / 共 {len(rows)} 条 —— " + "、".join(reds))
        say(f"gate-total {len(rows)} gates {total:.1f} seconds")
        return 1, rows
    say(f"门族全绿（{len(rows)} 条；逐条跑完，不在第一条红处停）")
    say(f"gate-total {len(rows)} gates {total:.1f} seconds")
    return 0, rows


def _subprocess_runner(gate: str) -> tuple[int, str]:
    """在仓库根跑一条门（用它自己的解释器，与 `make lint` 同一条命令的等价物）。"""
    proc = subprocess.run(
        [sys.executable, str(REPO / gate)],
        cwd=str(REPO),
        capture_output=True,
        text=True,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    if "--list" in args:
        for gate in GATES:
            print(gate)
        return 0
    code, _rows = run_gates(GATES, verbose="--verbose" in args)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
