#!/usr/bin/env python3
"""**引擎面测试的"常设门"**（全量 0 红基线）。

**它扫什么**：`kdna-work/tests/test_w*.py`（W 族＋引擎面）**全部现存文件，零排除**，逐条跑完，
用 `-q` 把 `FAILED` / `ERROR` 行**原样点名**；任何红 ⇒ 退出码 1。

历史退役的 5 个 `test_w8b_*` 红测文件已物理移除，本门不再维护排除列表，要求全部现存
`test_w*.py` 达到 **0 failed / 0 error**。冻结历史证据文件
``docs/checkpoints/work-general-correction-20260910/retirement/full-suite-contract-map.json``
原字节保留仅作历史归档，不再作为运行排除依据。

跑：`python3 scripts/check_engine_tests_sweep.py`（`--list` 只列清单；
`--verbose` 贴完整输出；`--self-test` 跑内置负向：故意弄红一处 ⇒ 必点名，且确认零排除）。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TESTS = REPO / "kdna-work" / "tests"


def all_test_w() -> list[Path]:
    return sorted(TESTS.glob("test_w*.py"))


def sweep_files() -> list[Path]:
    """全部现存 `test_w*.py`（零排除，要求 0 failed / 0 error）。"""
    return all_test_w()


def _env() -> dict[str, str]:
    env = dict(os.environ)
    roots = [str(REPO / "kdna-work")]
    existing = env.get("PYTHONPATH")
    if existing:
        roots.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(roots)
    return env


def run_pytest(paths: list[Path]) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *[str(p) for p in paths], "-q", "--no-header", "-rfE"],
        cwd=str(REPO),
        env=_env(),
        capture_output=True,
        text=True,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def failed_ids(output: str) -> list[str]:
    return [
        line.strip()
        for line in (output or "").splitlines()
        if line.startswith(("FAILED ", "ERROR "))
    ]


def _tail(output: str, n: int = 15) -> str:
    lines = [line for line in (output or "").splitlines() if line.strip()]
    return "\n".join(lines[-n:])


def _self_test() -> int:
    """内置自检：① 故意弄红一处 ⇒ 门必须点名；② 清单非空且与 `all_test_w()` 零排除一致。"""
    code = 0

    with tempfile.TemporaryDirectory(prefix="w117-gate-sentinel-") as td:
        sentinel = Path(td) / "test_w_engine_gate_sentinel.py"
        sentinel.write_text(
            "def test_sentinel_green():\n"
            "    assert True\n"
            "\n"
            "\n"
            "def test_sentinel_red():\n"
            "    assert False, 'deliberately red sentinel'\n",
            encoding="utf-8",
        )
        rc, output = run_pytest([sentinel])
        fails = failed_ids(output)
        if rc != 0 and any("test_sentinel_red" in f for f in fails):
            print(f"✓ 负向 ①：故意弄红一处 ⇒ 门点名了它 —— {fails[0]}")
        else:
            print(f"✗ 负向 ① 失败：门没把注入的红点名（pytest 退出码={rc}，FAILED 行={fails}）")
            print(_tail(output))
            code = 1

    files = sweep_files()
    all_files = all_test_w()
    if files and files == all_files:
        print(f"✓ 负向 ②：零排除核对通过 —— 现存 {len(files)} 个 test_w*.py 全部纳入")
    else:
        print(f"✗ 负向 ② 失败：sweep_files({len(files)}) 与 all_test_w({len(all_files)}) 不一致或为空")
        code = 1

    return code


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])

    if "--self-test" in args:
        return _self_test()

    files = sweep_files()
    if not files:
        print(f"✗ 引擎面测试门：未在 {TESTS} 找到任何 test_w*.py 文件")
        return 1

    if "--list" in args:
        for p in files:
            print(p.relative_to(REPO))
        print(f"# 共 {len(files)} 个现存 test_w*.py 文件（零排除，要求 0 failed / 0 error）")
        return 0

    rc, output = run_pytest(files)
    fails = failed_ids(output)
    if rc != 0 or fails:
        if fails:
            for line in fails:
                print(f"✗ {line}")
            print(f"引擎面测试门：红了 {len(fails)} 条用例 / 扫了 {len(files)} 个文件 —— 点名如上")
        else:
            print("✗ 引擎面测试门：pytest 非 0 退出但没解析到 FAILED/ERROR 行（多半是收集/导入错误）：")
            print(_tail(output))
        if "--verbose" in args and output:
            print(output)
        return 1

    print(f"✓ 引擎面测试门：全部现存 {len(files)} 个 test_w*.py 全绿（零排除，0 failed / 0 error）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
