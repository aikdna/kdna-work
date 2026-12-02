"""**W17 · 行为 golden**（顾问清单 §五 W17，2026-09-27）。

把**既有闭环真跑出来的序列**存成 golden 夹具——**存行为、不存界面**。本脚本取的是项目**记录下来的行为**：

  · **派活序列**：`project.tasks` 按顺序 ⇒ 每件的 `title / assignee / status / role`；
  · **产物登记序列**：`project.artifacts` 按顺序 ⇒ `path / sha256 / task / produced_by`；
  · **事件序列**：`project.messages` 按 seq ⇒ `kind / frm / to`（派单 DISPATCH、汇报 REPORT…）。

**用法**：

    PYTHONPATH=<repo>/kdna-work python scripts/behavior_golden.py --project <state>/projects/<pid>.json --write <golden>
    PYTHONPATH=<repo>/kdna-work python scripts/behavior_golden.py --project <state>/projects/<pid>.json --check <golden>

`--check` 逐行比对：**diff 为空 ⇒ 退出 0**；**任何一行不同 ⇒ 打印 diff 并退出 1**（夹具里人为多加一次
派活/登记 ⇒ diff 非空 ⇒ 非零退出，证明有分辨力）。

**范围（如实）**：这里覆盖的是**派活与登记**这一段真行为；**模型回合里的 tool-call 序列**需要一次
真模型回合（验收基线＝DeepSeek Flash）⇒ 本单**未驱动**，记 `not_run`＋缺哪一段（见 WORKLOG）。
"""

from __future__ import annotations

import argparse
import difflib
import json
from pathlib import Path
from typing import Any


def sequence_of(project: dict[str, Any], *, normalize: bool = True) -> list[str]:
    """项目记录 ⇒ 行为序列（每行一个可比的字符串）。

    **规矩：存"行为"，不存"身份"**（`--raw` 才保留 id/绝对路径）。默认把**易变身份**换成**角色/次序**：
    人 id ⇒ 他在项目里的名字（缺省退回角色）；任务 id ⇒ 它在计划里的**序号**（`#1`/`#2`…）；
    产物路径 ⇒ **文件名**（忽略临时目录）；事件里的 frm/to ⇒ 同样按名字。
    这样**同一场景再跑一次必然逐行一致**（否则每次都会因为 id/临时路径不同而"看起来变了"——
    那不是行为变了，是身份变了）。
    """
    def person(agent_id: str) -> str:
        for member in project.get("agents", []) or []:
            if member.get("id") == agent_id:
                return str(member.get("name") or member.get("role") or agent_id)
        return str(agent_id)

    order = {task.get("id"): index + 1 for index, task in enumerate(project.get("tasks", []) or [])}
    rows: list[str] = []
    for task in project.get("tasks", []) or []:
        ref = order.get(task.get("id")) if normalize else task.get("id")
        rows.append("dispatch " + json.dumps(
            {"task": f"#{ref}" if normalize else ref, "title": task.get("title"),
             "assignee": person(task.get("assignee", "")) if normalize else task.get("assignee"),
             "status": task.get("status"), "role": task.get("role_id")},
            ensure_ascii=False, sort_keys=True))
    for artifact in project.get("artifacts", []) or []:
        path = artifact.get("path") or ""
        ref = order.get(artifact.get("task_id")) if normalize else artifact.get("task_id")
        rows.append("artifact " + json.dumps(
            {"path": (path.rsplit("/", 1)[-1] if normalize else path),
             "sha256": artifact.get("sha256"),
             "task": f"#{ref}" if normalize else ref,
             "produced_by": person(artifact.get("produced_by", "")) if normalize else artifact.get("produced_by")},
            ensure_ascii=False, sort_keys=True))
    for event in project.get("messages", []) or []:
        rows.append("event " + json.dumps(
            {"seq": event.get("seq"), "kind": event.get("kind"),
             "frm": person(event.get("frm", "")) if normalize else event.get("frm"),
             "to": person(event.get("to", "")) if normalize else event.get("to")},
            ensure_ascii=False, sort_keys=True))
    return rows


def diff_lines(golden: list[str], actual: list[str]) -> list[str]:
    return [line for line in difflib.unified_diff(golden, actual, "golden", "actual", lineterm="")
            if line]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="W17 行为 golden（派活/登记/事件序列）")
    parser.add_argument("--project", required=True, help="项目 JSON（state 下的 projects/<id>.json）")
    parser.add_argument("--write", help="把当前序列写成 golden")
    parser.add_argument("--check", help="与 golden 逐行比对")
    parser.add_argument("--raw", action="store_true", help="保留 id/绝对路径（默认做行为化归一）")
    args = parser.parse_args(argv)
    project = json.loads(Path(args.project).read_text(encoding="utf-8"))
    actual = sequence_of(project, normalize=not args.raw)
    if args.write:
        Path(args.write).write_text("\n".join(actual) + "\n", encoding="utf-8")
        print(f"WROTE {args.write}（{len(actual)} 行）")
        return 0
    if not args.check:
        print("\n".join(actual))
        return 0
    golden = [line for line in Path(args.check).read_text(encoding="utf-8").splitlines() if line]
    diff = diff_lines(golden, actual)
    if diff:
        print("\n".join(diff))
        print(f"GOLDEN DIFF: {len(diff)} 行（非空 ⇒ 行为变了）")
        return 1
    print(f"GOLDEN OK: {args.check}（{len(golden)} 行逐行一致）")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
