#!/usr/bin/env python3
"""**声明面迁移门**（第 215 件，2026-09-29）：改了"能力表／工具池声明面"，就必须把钉它的测试一起迁。

**为什么立它（同一形状第二次复发）**：

* **第 181 件**：改工具装载声明面时漏迁了 **3 条**钉子；
* **第 209 件**：加 `find_symbol`（池 `95→96`）时，**12 个 `test_w*` 文件里的 22 处钉子都迁了**，
  但 **`test_catalog.py`／`test_builtin_personas.py` 这 4 条漏了** —— 因为它们**不在任何门里**
  （`test_w*` 的引擎测试门只收 `test_w*.py`）。⇒ **主检出今天就红**（`4 failed, 9 passed`），没人知道。

**纪律**：**同一形状第二次复发 ⇒ 升级成机器闸门**（不靠人记）。这条门就是那一下。

**它做什么**：把**钉"能力表展开出的工具集合"**的那两类测试真跑一遍：

* `kdna-work/tests/test_catalog.py`（`CODE_TOOLS`／`COWORK_TOOLS` 两个**冻结的等价契约集合**）；
* `kdna-work/tests/test_builtin_personas.py`（persona 的 `tools:` 声明必须与它镜像的 surface 一致）。

**⛔ 它不替谁做迁移**（那是人的决定）；它只保证"**改了声明面却忘了迁钉子**"这件事**当场红、有人知道**。
**⛔ 它的存在不许被用来放宽/删掉任何钉子。**

跑：`python3 scripts/check_declaration_surface_migration.py`（`--verbose` 贴完整输出；
`--self-test` 跑内置负向：**把声明面故意改一处 ⇒ 必须红**）。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

#: 钉"声明面展开结果"的两类测试（⛔ 不许在此处放宽：它们就是钉子本体）。
DECLARATION_TESTS: tuple[str, ...] = (
    "kdna-work/tests/test_catalog.py",
    "kdna-work/tests/test_builtin_personas.py",
)

#: 自证负向要动的那个声明面（改它 ⇒ 上面那份冻结集合必然对不上）。
_SURFACE = "kdna-work/coworker/agents/code.py"
_INJECT_FROM = 'CODE_CAPABILITIES = ["code_files", "git", "search", "symbols", "shell", "todo"]'
_INJECT_TO = 'CODE_CAPABILITIES = ["code_files", "git", "search", "shell", "todo"]'


def _run_pytest(root: Path) -> tuple[int, list[str], str]:
    """在 `root` 下真跑那两类测试 ⇒ `(退出码, FAILED 用例名, 输出)`。"""

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--no-header", "-rf", "-p", "no:cacheprovider",
         *[str(root / rel) for rel in DECLARATION_TESTS]],
        cwd=str(root), capture_output=True, text=True,
    )
    failed = [line.split(" ", 2)[1] for line in proc.stdout.splitlines()
              if line.startswith("FAILED ") and len(line.split(" ", 2)) > 1]
    return proc.returncode, failed, proc.stdout + proc.stderr


def _tail(output: str, lines: int = 12) -> str:
    return "\n".join(output.strip().splitlines()[-lines:])


def _self_test() -> int:
    """**一条负向**：把声明面故意改一处 ⇒ 这条门必须当场红。"""

    with tempfile.TemporaryDirectory(prefix="w215-gate-sentinel-") as td:
        root = Path(td) / "copy"
        # **整棵 `kdna-work/` 照抄**（⛔ 不挑着抄）：persona／conftest／pytest 配置的解析路径
        # 必须与真仓一致，否则"未改的副本"自己就先红了（⛔ 那会把负向变成噪声）。
        root.mkdir(parents=True, exist_ok=True)
        shutil.copytree(REPO / "kdna-work", root / "kdna-work",
                        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))

        rc_clean, _, out_clean = _run_pytest(root)
        if rc_clean != 0:
            print("✗ 负向准备失败：把**未改**的副本交进来时门就是红的（基线不干净？）")
            print(_tail(out_clean))
            return 1
        print("✓ 基线：**未改**的副本 ⇒ 门绿")

        surface = root / _SURFACE
        text = surface.read_text(encoding="utf-8")
        assert _INJECT_FROM in text, "自证负向的锚点没找到（声明面改过？）"
        surface.write_text(text.replace(_INJECT_FROM, _INJECT_TO), encoding="utf-8")
        rc_bad, failed, out_bad = _run_pytest(root)
        if rc_bad != 0 and failed:
            print(f"✓ 负向：**故意从声明面拿掉 symbols** ⇒ 门当场红，并点名 —— {failed[0]}")
            return 0
        print(f"✗ 负向失败：拿掉声明面后门没红（退出码={rc_bad}，FAILED={failed}）")
        print(_tail(out_bad))
        return 1


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    if "--self-test" in args:
        return _self_test()

    rc, failed, output = _run_pytest(REPO)
    if rc == 0:
        print("✓ 声明面迁移门通过：能力表展开出的工具集合与两类钉子一致（"
              + "／".join(Path(r).name for r in DECLARATION_TESTS) + "）")
        return 0
    print("✗ 声明面迁移门红了：**改了能力表／工具池声明面，但没把钉它的测试一起迁**。")
    print("  钉子（逐条）：")
    for name in failed:
        print(f"    - {name}")
    print("  口径：⛔ 不许删钉子／⛔ 不许把数字改小／⛔ 不许放宽成'无论加多少工具都过'；")
    print("        ⛔ 也不许把 persona 那条改成'只比子集'——照事实把声明与钉子对齐。")
    if "--verbose" in args:
        print(_tail(output, lines=40))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
