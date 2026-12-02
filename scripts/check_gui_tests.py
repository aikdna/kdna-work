#!/usr/bin/env python3
"""**GUI 测试的"按路径条件化"门**（第 123 件，2026-09-28；纯效率，不改判据）。

**为什么**：`npm test`（`kdna-work/surfaces/gui`，127 files / 1247 条）≈ **91 s**，是一跳里**唯一
"真白跑"的大件**——**没动 `surfaces/gui/**` 的一跳根本不必跑它**（第 120 件实测：`make lint` 66 s／
`make test` 66 s／`npm test` 91 s）。

**口径（写死）**：**只看"本次改动是否触及 `kdna-work/surfaces/gui/**`"**：

* **改动集** = `git diff --name-only <base> HEAD` **∪** 工作区脏文件（`git status --porcelain`），
  其中 `<base>` = 上一次跑门时记下的提交（戳文件 ``.build/gui-test-stamp.json``，`.build/` 已 gitignore）。
* **没有一条落在 `kdna-work/surfaces/gui/` 下 ⇒ 跳过**，并且**打一行"跳过＋依据"**（⛔ 不许静默跳过）。
* **判不出 base**（戳文件缺失／提交不认识／不是 HEAD 的祖先）⇒ **跑**（fail-safe：不确定就不省）。
* **跑过之后**（不论红绿）**把戳推进到 HEAD**，这样"下一跳"的改动集从这一跳之后算起。
* **`--force`**：无视改动集**必跑**——留给**收口点（当日最后一跳）**。

跑：`python3 scripts/check_gui_tests.py`（`--force` 必跑；`--dry-run` 只报"会跑／会跳"不真跑）。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GUI_DIR = REPO / "kdna-work" / "surfaces" / "gui"
#: GUI 的路径前缀（**判据只有这一条**）。
GUI_PREFIX = "kdna-work/surfaces/gui/"
STAMP = REPO / ".build" / "gui-test-stamp.json"
#: 工作区里**恒在的工具产物**（不是"本次改动"）：`playwright-cli` 的临时目录每次都挂着
#: （每一跳的 `status` 都是 `?? kdna-work/surfaces/gui/.playwright-cli/`），不排除它就会**永远判"触及 GUI"**。
NOISE_SUBSTRINGS = (".playwright-cli/",)


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(REPO), capture_output=True, text=True
    )


def _head() -> str:
    return _git("rev-parse", "HEAD").stdout.strip()


def _is_ancestor(sha: str) -> bool:
    return _git("merge-base", "--is-ancestor", sha, "HEAD").returncode == 0


def _stamp_commit() -> str | None:
    try:
        data = json.loads(STAMP.read_text(encoding="utf-8"))
    except Exception:
        return None
    commit = str(data.get("commit") or "")
    if not commit or _git("cat-file", "-e", commit).returncode != 0 or not _is_ancestor(commit):
        return None
    return commit


def changed_paths(base: str | None) -> set[str] | None:
    """这一跳的改动集；**判不出 base ⇒ None**（调用方据此 fail-safe 去跑）。"""
    if base is None:
        return None
    out = set()
    diff = _git("diff", "--name-only", base, "HEAD")
    out.update(p for p in diff.stdout.splitlines() if p.strip())
    status = _git("status", "--porcelain")
    for line in status.stdout.splitlines():
        if not line.strip():
            continue
        path = line[3:].strip()
        # 改名行 "R  old -> new"：两半都算。
        if " -> " in path:
            old, new = path.split(" -> ", 1)
            candidates = {old.strip(), new.strip()}
        else:
            candidates = {path}
        # 恒在的工具产物不算"本次改动"（否则永远判"触及 GUI"）。
        out.update(p for p in candidates if p and not any(n in p for n in NOISE_SUBSTRINGS))
    return out


def _write_stamp(commit: str) -> None:
    STAMP.parent.mkdir(parents=True, exist_ok=True)
    STAMP.write_text(
        json.dumps({"commit": commit, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, indent=2)
        + "\n",
        encoding="utf-8",
    )


def _run_npm_test() -> int:
    return subprocess.run(["npm", "test"], cwd=str(GUI_DIR)).returncode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="path-conditioned GUI test gate")
    ap.add_argument("--force", action="store_true", help="无视改动集，必跑（收口点用）")
    ap.add_argument("--dry-run", action="store_true", help="只报会跑/会跳，不真跑")
    args = ap.parse_args(argv)

    head = _head()
    base = _stamp_commit()
    touched = changed_paths(base)

    if args.force:
        reason = "--force（收口点：必跑一次全套）"
        will_run = True
    elif touched is None:
        reason = "判不出 base（戳缺失／提交不认识）⇒ fail-safe 跑"
        will_run = True
    else:
        gui = sorted(p for p in touched if p.startswith(GUI_PREFIX))
        if gui:
            reason = f"本次改动触及 {GUI_PREFIX}（{len(gui)} 个文件，例：{gui[0]}）"
            will_run = True
        else:
            reason = f"本次改动**未**触及 {GUI_PREFIX}（base={base[:8]}..HEAD ＋ 工作区，共 {len(touched)} 个改动文件）"
            will_run = False

    if not will_run:
        print(f"skip gui-tests：{reason}")
        if not args.dry_run:
            _write_stamp(head)  # 推进戳（这一跳没动 GUI ⇒ 下一跳从这算起）
        return 0

    print(f"run  gui-tests：{reason}")
    if args.dry_run:
        return 0
    rc = _run_npm_test()
    print(f"gate gui-tests exit={rc}（npm test in {GUI_DIR.relative_to(REPO)}）")
    _write_stamp(head)  # 不论红绿都推进（下一跳的改动集从这之后算起）
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
