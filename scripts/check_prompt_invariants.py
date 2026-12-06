#!/usr/bin/env python3
"""**提示层规则的文本级闸门**（第 72 回合，2026-09-27）。

**它拦的是什么口子**：第 61 件把"记账节流"落在**提示层**（`agents/cowork.py`／`agents/code.py`／
`tools/todo.py` 的工具自述）。那几句**当时有效**（thrift5 那趟 T3 只写 1 次），但**当时没有任何看门人**：
下一个人改提示词、或者合并时手滑删掉那句话，**谁都不会红**——它会**静默**回到旧行为，直到下一次跑基准
才被发现。第 70 件把这条定性成"**提示层、不保证**"（负向 B 记 `not_run`）⇒ 本闸门补的就是那道口子。

**⚠️ 它只保证"文本在"，不保证"模型照做"**（`A-0-septies` 第 ③ 条）：本闸门读的是**拼装好的提示词字面**
（`COWORK_INSTRUCTIONS`／`CODE_INSTRUCTIONS`／`todo_write` 的 `description`），断言两件事：

  R1 **现役那句还在**（逐字）；R2 **退役那几句没回来**（逐字）。

**"模型会不会照做"不在本闸门里**，也**不许**因为本闸门存在就把这条说成"有保证"——
那仍然只是提示层，读数在 `bench/harness-parity/README.md`（第 61 件那节 ＋ 第 70 件的定性）。

**为什么读"拼装好的字符串"而不是 grep 源文件**：那几句在源码里是**跨行拼接**的
（相邻字面量连接／`\\` 续行／工具描述里的小括号），按源码 grep 会把"逐字"降级成"逐片段"；
读拼装值才是**模型真正看到的那份字面**。

**自带的负向对照（每次运行都跑，不必手工注入）**：

  · **A**：把退役说法（`update statuses as you finish each step`）加回任一文本 ⇒ **R2 必红**；
  · **B**：把现役说法（`Write the list ONCE per piece of work`）从文本里删掉 ⇒ **R1 必红**。

跑：`python3 scripts/check_prompt_invariants.py`（`make lint` 会调它）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterable

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "kdna-work"))

#: 三份提示词文本的**读法**（键＝给人看的坐标；值＝拼装好的字面）。
TEXT_SOURCES = {
    "coworker/agents/cowork.py": "COWORK_INSTRUCTIONS",
    "coworker/agents/code.py": "CODE_INSTRUCTIONS",
    "coworker/tools/todo.py": "todo_write.description",
}

#: **R1 · 现役那句必须在**（逐字；第 61 件 thrift5 最终版落的那几句）。
REQUIRED: dict[str, tuple[str, ...]] = {
    # cowork：基准跑的就是它（`bench/harness-parity/run_ours.py` 传 agent="cowork"）。
    "coworker/agents/cowork.py": (
        "For substantial multi-step work, use todo_write once to show a short plan after any clarification",
        "Update it alongside meaningful progress, including completed steps; avoid plan-only loops",
        "Do not spend a separate tool round repeating the same file contents",
        # **930 交付完整性（J2 归因 §7-4）**：A 组的读数（明确要成品 ⇒ 首成品 50.5 s → 35.9 s、
        # **先交成品后自检**）说这条次序值得钉住 —— 它同样是"文本在／退役没回来"级的门。
        "When the user asked for a directly readable summary, write the deliverable first "
        "and hand it over, then do any extra self-checks",
    ),
    "coworker/agents/code.py": (
        "write the task list with `todo_write` ONCE, at the start",
        "fold each status tick into the next real action, or into the final reply "
        "— don't spend a turn on a tick by itself",
        "A successful write is your confirmation: don't re-read a file to check it",
    ),
    # 工具自述：模型每次看到工具表都会读它。
    "coworker/tools/todo.py": (
        "Write it once, at the start (write again only if the plan really changes)",
        "fold a status tick into the next real action or the final reply "
        "instead of spending a turn on the tick alone",
    ),
}

#: **R2 · 退役那几句不许回来**（逐字；改前那句与它的小片段——**任意一份文本里出现即红**）。
RETIRED: tuple[str, ...] = (
    "Keep exactly one item in_progress and update statuses as you finish each step.",
    "update statuses as you finish each step",
    "mark items `done` as soon as they're finished",
    "Replace the task list. Provide the full list of todos each call.",
)


def check_texts(texts: dict[str, str]) -> list[str]:
    """纯函数（可注入）⇒ 返回问题清单（空＝绿）。"""
    problems: list[str] = []
    for source, needles in REQUIRED.items():
        text = texts.get(source)
        if text is None:
            problems.append(f"PROMPT_TEXT_UNREADABLE: 读不到 {source} 的提示词文本")
            continue
        for needle in needles:
            if needle not in text:
                problems.append(
                    f"PROMPT_REQUIRED_MISSING: {source} 里少了现役那句（逐字）：{needle!r}"
                )
    for needle in RETIRED:
        for source, text in texts.items():
            if needle in (text or ""):
                problems.append(
                    f"PROMPT_RETIRED_BACK: {source} 里出现了退役说法（逐字）：{needle!r}"
                )
    return problems


def load_texts() -> dict[str, str]:
    """读**拼装好的**字面（不是源文件字节）——这才是模型真正看到的那份。"""
    from coworker.agents.code import CODE_INSTRUCTIONS
    from coworker.agents.cowork import COWORK_INSTRUCTIONS
    from coworker.tools.todo import _TODO_SCHEMA

    return {
        "coworker/agents/cowork.py": COWORK_INSTRUCTIONS,
        "coworker/agents/code.py": CODE_INSTRUCTIONS,
        "coworker/tools/todo.py": _TODO_SCHEMA["function"]["description"],
    }


def negative_controls(texts: dict[str, str]) -> list[str]:
    """**注入式负向对照**（与 `check_payload_generations.py` 同形：每次运行都跑）。

    A：把退役说法加回去 ⇒ R2 必须红；B：把现役说法删掉 ⇒ R1 必须红。
    **跑不红** ⇒ 本闸门自己是坏的（也报红，免得闸门"看着在跑其实没查"）。
    """
    problems: list[str] = []
    victim_key = "coworker/agents/cowork.py"
    current = texts.get(victim_key) or ""

    # A · 退役说法加回去
    injected = dict(texts)
    injected[victim_key] = current + " " + RETIRED[1]
    if not any(p.startswith("PROMPT_RETIRED_BACK") for p in check_texts(injected)):
        problems.append("PROMPT_GATE_SELF_TEST_A: 把退役说法加回去竟然还是绿的（R2 失效）")

    # B · 现役说法删掉
    needle = REQUIRED[victim_key][0]
    if needle not in current:
        problems.append(
            f"PROMPT_GATE_SELF_TEST_B: 注入夹具不成立——{victim_key} 里找不到 {needle!r}"
        )
    else:
        removed = dict(texts)
        removed[victim_key] = current.replace(needle, "", 1)
        if not any(p.startswith("PROMPT_REQUIRED_MISSING") for p in check_texts(removed)):
            problems.append("PROMPT_GATE_SELF_TEST_B: 把现役说法删掉竟然还是绿的（R1 失效）")
    return problems


def _red_shape(problems: Iterable[str], prefix: str) -> str:
    for problem in problems:
        if problem.startswith(prefix):
            return problem
    return ""


def main() -> int:
    texts = load_texts()
    problems = check_texts(texts)
    problems += negative_controls(texts)

    required_total = sum(len(v) for v in REQUIRED.values())
    print(
        f"提示词文本闸门：三份文本 · 现役 {required_total} 条（R1）／退役 {len(RETIRED)} 条（R2）"
        f" · 红的 {len(problems)}"
    )
    if problems:
        print("\n".join(problems))
        return 1

    # 把两条负向的**红的样子**也印出来（人可复核：这两条真的会红）。
    victim_key = "coworker/agents/cowork.py"
    injected = dict(texts)
    injected[victim_key] = (texts[victim_key] or "") + " " + RETIRED[1]
    removed = dict(texts)
    removed[victim_key] = (texts[victim_key] or "").replace(REQUIRED[victim_key][0], "", 1)
    print("✓ R1 现役那句都在（逐字）／✓ R2 退役那几句都没回来（逐字）")
    print(f"✓ 负向 A（把退役说法加回去 ⇒ 必红）：{_red_shape(check_texts(injected), 'PROMPT_RETIRED_BACK')}")
    print(f"✓ 负向 B（把现役说法删掉 ⇒ 必红）："
          f"{_red_shape(check_texts(removed), 'PROMPT_REQUIRED_MISSING')}")
    print("⚠️ 本闸门**只保证文本在，不保证模型照做**（提示层·不保证；读数见 "
          "bench/harness-parity/README.md 的\"记账节流\"那节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
