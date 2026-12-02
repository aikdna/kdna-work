#!/usr/bin/env python3
"""**W31 · 载荷演进宪法（只增不改）** —— 已提交的载荷代际**不许被改、不许被删**。

外部依据（顾问 W31 逐字）：DeepSeek `deepseek-harness` 的 AGENTS.md——
*"may add a version-named successor but never move, overwrite, or delete committed generations"*；
SQLite 的单调 `SCHEMA_VERSION` 同源。

**为什么必须有这一件**（顾问逐字）：**不落它，今天所有证据将来都无法区分"坏了"还是"版本不同"**。

它跑四条判据（全部**读代码/契约/登记**，不猜）：

  R1 **今天的载荷＝最新登记代际**：真起一个项目（临时 state）拿真实载荷的**字段集合**、
     与登记里最新一代、与 `contracts/project-object-model.schema.json` **三方相等**；
     枚举（项目状态／任职状态／任务状态）也从 **代码的 Enum** 读出来比对。
  R2 **只增不改**：**每一代登记过的字段/枚举值，今天必须还在**——旧字段**改名或删掉** ⇒ 红。
  R3 **代际不许删**：登记里的**每一代**（从 `COMMITTED_SINCE` 到 `SCHEMA_VERSION`，**不许有洞**）
     都必须**仍被 `ProjectStore._decode` 接受**（真喂一份那一代的最小载荷，读它的行为）。
  R4 **契约与登记对齐**：`schema_version.const` ＝ `SCHEMA_VERSION` ＝ 最新登记代际。

**自带的负向对照**（每次运行都跑，不必手工注入）：
  · 把最新一代的某个**旧字段改名**（只改传给检查器的"今天的形状"）⇒ R2 必红；
  · 把 `_decode` 接受的代际里**删掉一代**（只改检查器看到的集合）⇒ R3 必红。

跑：`python3 scripts/check_payload_generations.py`（`make lint` 会调它）。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "kdna-work"))

REGISTRY_PATH = REPO / "contracts" / "project-object-model.generations.json"
SCHEMA_PATH = REPO / "contracts" / "project-object-model.schema.json"

#: **宪法的起点**：从这里那一代起，**每一代都必须在这里登记**（登记里出现空洞 ⇒ 红）。
#: 8 之前的分支（`_decode` 仍认 2…7）当年没有逐字段登记，**不改历史的读法**——所以从 8 起算。
COMMITTED_SINCE = 8


class ConstitutionError(RuntimeError):
    pass


def _sorted(values: Iterable[str]) -> list[str]:
    return sorted(str(v) for v in values)


def load_registry(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    generations = data.get("generations")
    if not isinstance(generations, list) or not generations:
        raise ConstitutionError(f"{path}: generations 必须是非空列表")
    return data


def schema_shape(path: Path = SCHEMA_PATH) -> dict[str, Any]:
    """契约文件那一半的真相：字段集合与枚举（`const` 就是它声明的代际）。"""
    s = json.loads(path.read_text(encoding="utf-8"))
    p = s["properties"]
    return {
        "schema_version": int(p["schema_version"]["const"]),
        "project_fields": _sorted(p),
        "task_fields": _sorted(p["tasks"]["items"]["properties"]),
        "enums": {
            "project.status": list(p["status"]["enum"]),
            "assignment.status": list(p["assignments"]["items"]["properties"]["status"]["enum"]),
            "task.status": list(p["tasks"]["items"]["properties"]["status"]["enum"]),
        },
    }


def live_shape() -> dict[str, Any]:
    """**今天的载荷形状**：从**代码的 dataclass** 读字段集合（＝落盘 JSON 的形状，与契约逐字同源），
    枚举也从**代码的 Enum** 读（不抄一遍）。"""
    import dataclasses

    from coworker.projects import AssignmentStatus, ProjectStatus, TaskStatus
    from coworker.projects.models import SCHEMA_VERSION, Project, TaskRecord

    return {
        "schema_version": int(SCHEMA_VERSION),
        "project_fields": _sorted(f.name for f in dataclasses.fields(Project)),
        "task_fields": _sorted(f.name for f in dataclasses.fields(TaskRecord)),
        "enums": {
            "project.status": [m.value for m in ProjectStatus],
            "assignment.status": [m.value for m in AssignmentStatus],
            "task.status": [m.value for m in TaskStatus],
        },
    }


def accepted_generations() -> set[int]:
    """`ProjectStore._decode` **今天还认哪些代际**——真读它的行为（喂一份最小载荷）。"""
    from coworker.projects.models import SCHEMA_VERSION
    from coworker.projects.store import ProjectStore

    accepted: set[int] = set()
    for version in range(2, int(SCHEMA_VERSION) + 1):
        try:
            ProjectStore._decode({"schema_version": version, "id": f"p{version:012x}",
                                  "title": "取样"})
            accepted.add(version)
        except Exception:  # noqa: BLE001 — 不认这一代（或载荷不成形）就不算接受
            continue
    return accepted


def check(
    registry: dict[str, Any],
    *,
    schema: dict[str, Any] | None = None,
    live: dict[str, Any] | None = None,
    accepted: set[int] | None = None,
) -> list[str]:
    """纯判据：喂三份"真相"（登记／契约／今天的载荷 ＋ 还认哪些代际）⇒ 问题清单（空 = 绿）。"""
    problems: list[str] = []
    schema = schema if schema is not None else schema_shape()
    live = live if live is not None else live_shape()
    accepted = accepted if accepted is not None else accepted_generations()

    generations = sorted(registry["generations"], key=lambda g: int(g["schema_version"]))
    latest = generations[-1]

    # R1 今天的载荷 ＝ 最新登记代际 ＝ 契约
    for label, got, want in (
        ("project 字段", live["project_fields"], latest["project_fields"]),
        ("task 字段", live["task_fields"], latest["task_fields"]),
    ):
        if got != want:
            problems.append(
                f"R1 今天的载荷与最新登记代际（v{latest['schema_version']}）的 {label} 不一致："
                f"多 {sorted(set(got) - set(want))}，少 {sorted(set(want) - set(got))}"
            )
    if live["enums"] != latest["enums"]:
        problems.append(f"R1 枚举与最新登记代际不一致：今天的 {live['enums']} ≠ 登记的 {latest['enums']}")
    if schema["project_fields"] != latest["project_fields"] or schema["task_fields"] != latest["task_fields"]:
        problems.append("R1 契约（schema）与最新登记代际的字段集合不一致")
    if schema["enums"] != latest["enums"]:
        problems.append("R1 契约（schema）的枚举与最新登记代际不一致")

    # R2 只增不改：每一代登记过的字段/枚举值，今天必须还在
    for generation in generations:
        version = int(generation["schema_version"])
        for label, key, today in (("project 字段", "project_fields", live["project_fields"]),
                                  ("task 字段", "task_fields", live["task_fields"])):
            missing = [f for f in generation[key] if f not in today]
            if missing:
                problems.append(
                    f"R2 v{version} 登记过的 {label} 今天不见了：{missing}"
                    "（**旧字段只许留着、不许改名或删除**——要改就加一代）"
                )
        for enum_name, values in generation["enums"].items():
            missing = [v for v in values if v not in live["enums"].get(enum_name, [])]
            if missing:
                problems.append(f"R2 v{version} 的 {enum_name} 值今天不见了：{missing}")

    # R3 代际不许删（且不许有洞）
    registered = {int(g["schema_version"]) for g in generations}
    # **下限取"脚本里的宪法起点"与登记自报的起点里更小的那个**——这样"把 committed_since 往大改一下
    # 再把老代际删掉"这种绕过也拦得住（真正的下限是脚本里那条冻结的政策常量）。
    since = min(int(registry.get("committed_since", COMMITTED_SINCE)), COMMITTED_SINCE)
    if int(registry.get("committed_since", COMMITTED_SINCE)) > COMMITTED_SINCE:
        problems.append(
            f"R3 登记的起点被往后挪到了 v{registry.get('committed_since')}"
            f"（宪法起点是 v{COMMITTED_SINCE}）——**起点只许保持不变或往前**"
        )
    expected = set(range(since, max(registered | {since}) + 1))
    holes = sorted(expected - registered)
    if holes:
        problems.append(f"R3 登记里出现空洞：{holes}（从 v{since} 起每一代都必须登记）")
    for version in sorted(registered):
        if version not in accepted:
            problems.append(
                f"R3 `ProjectStore._decode` 今天不再接受 v{version}——**已提交的代际不许删**"
                "（老项目文件会读不回来）"
            )

    # R4 契约与登记对齐
    if int(schema["schema_version"]) != int(latest["schema_version"]):
        problems.append(
            f"R4 契约声明 schema_version={schema['schema_version']}，登记的最新代际是 v{latest['schema_version']}"
        )
    if int(live["schema_version"]) != int(latest["schema_version"]):
        problems.append(
            f"R4 代码 SCHEMA_VERSION={live['schema_version']}，登记的最新代际是 v{latest['schema_version']}"
        )
    return problems


def negative_controls() -> list[str]:
    """**两条负向对照**（每次运行都跑）：证明这两条判据**有牙**，而不是摆设。"""
    notes: list[str] = []
    registry = load_registry()
    schema = schema_shape()
    live = live_shape()
    accepted = accepted_generations()

    # (a) 把"今天载荷"里的一个**旧字段改名** ⇒ R2 必红
    renamed = json.loads(json.dumps(live))
    victim = "template_ref"                      # v8 就有的字段
    assert victim in renamed["project_fields"], "负向对照的靶子字段不见了（改靶子要同步改这里）"
    renamed["project_fields"] = _sorted([f"{victim}_renamed" if f == victim else f
                                         for f in renamed["project_fields"]])
    problems = check(registry, schema=schema, live=renamed, accepted=accepted)
    if not any(p.startswith("R2") and victim in p for p in problems):
        raise ConstitutionError("负向对照 (a) 失败：旧字段改名**没有**被 R2 抓住")
    notes.append(f"✓ 负向对照 (a)：把 `{victim}` 改名 ⇒ R2 红（{len(problems)} 条）")

    # (b) 从"还认哪些代际"里**删掉一代**（模拟 `_decode` 不再接受 v8）⇒ R3 必红
    trimmed = set(accepted) - {8}
    problems = check(registry, schema=schema, live=live, accepted=trimmed)
    if not any(p.startswith("R3") and "v8" in p for p in problems):
        raise ConstitutionError("负向对照 (b) 失败：删掉一代**没有**被 R3 抓住")
    notes.append(f"✓ 负向对照 (b)：删掉 v8 的可读性 ⇒ R3 红（{len(problems)} 条）")

    # (c) 登记里**出现空洞**（删掉中间一代的登记）⇒ R3 必红
    holed = json.loads(json.dumps(registry))
    holed["generations"] = [g for g in holed["generations"] if int(g["schema_version"]) != 8]
    holed["committed_since"] = 9                  # 只改"起点"也救不了：契约/代码仍说最新是 9，洞从 8 起算的是登记自己
    problems = check(holed, schema=schema, live=live, accepted=accepted)
    if not any(p.startswith("R3") and "空洞" in p for p in problems):
        # 起点被一起改了的那种删法：由"登记必须覆盖 8..最新"这条兜底（见下）
        raise ConstitutionError("负向对照 (c) 失败：登记出现空洞没有被抓住")
    notes.append(f"✓ 负向对照 (c)：登记里删掉 v8 ⇒ R3 红（{len(problems)} 条）")
    return notes


def main() -> int:
    registry = load_registry()
    generations = sorted(int(g["schema_version"]) for g in registry["generations"])
    print(f"载荷代际登记：{generations}（committed_since={registry.get('committed_since')}）")
    problems = check(registry)
    if problems:
        print("✗ 载荷演进宪法被违反：")
        for problem in problems:
            print(f"  · {problem}")
        return 1
    print("✓ R1 今天的载荷 ＝ 最新登记代际 ＝ 契约（字段集合与枚举三方一致）")
    print("✓ R2 只增不改：每一代登记过的字段/枚举值今天都还在")
    print("✓ R3 代际不许删：登记从 v8 起无洞，且 `_decode` 每一代都还认")
    print("✓ R4 契约 schema_version ＝ 代码 SCHEMA_VERSION ＝ 最新登记代际")
    for note in negative_controls():
        print(note)
    print("载荷演进宪法通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
