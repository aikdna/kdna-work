"""**提示层规则的文本级闸门**（`scripts/check_prompt_invariants.py`）进测试套。

第 61 件把"记账节流"落在**提示层**（`agents/cowork.py`／`agents/code.py`／`tools/todo.py` 的工具自述）；
第 70 件把它定性成"**提示层、不保证**"（负向 B 记 `not_run`）。本闸门补的是那之后剩下的口子：
**没有人看着那几句话**——下一个人改提示词、或者合并时手滑删掉，**谁都不会红**，直到下一次跑基准才发现。

这里把闸门的两条判据钉成 pytest：
  ① **R1**：三份文本里那 8 条**现役说法**逐字都在（"只写一次"＋"打勾并入下一步或最终答复"）；
  ② **R2**：4 条**退役说法**（`update statuses as you finish each step` 一族）**一处都没回来**。
**两条负向**（注入式）：把退役说法加回去 ⇒ R2 必红；把现役说法删掉 ⇒ R1 必红。

⚠️ **它只保证"文本在"，不保证"模型照做"**——这条规则仍然只是提示层，读数在
`bench/harness-parity/README.md` 的"记账节流"那节（五趟表 ＋ 第 70 件的定性）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import check_prompt_invariants as gate  # noqa: E402


def test_r1_and_r2_hold_on_the_real_prompts():
    """真仓三份提示词文本：R1（现役在）＋ R2（退役不在）都成立，且是**逐字**匹配。"""

    texts = gate.load_texts()
    assert set(texts) == set(gate.REQUIRED)
    assert gate.check_texts(texts) == []
    # 三份文本都非空（读错了会在这里先炸，而不是静默"没有可匹配的东西"）。
    assert all(len(text) > 200 for text in texts.values())
    # 逐字：把其中一条现役说法改一个字 ⇒ 立刻红（证明不是模糊匹配）。
    victim = "coworker/agents/cowork.py"
    tweaked = dict(texts)
    tweaked[victim] = tweaked[victim].replace("ONCE per piece of work", "once per piece of work")
    problems = gate.check_texts(tweaked)
    assert any(p.startswith("PROMPT_REQUIRED_MISSING") for p in problems), problems


def test_negative_a_retired_wording_coming_back_must_go_red():
    """**负向 A**：退役说法加回任一文本 ⇒ **R2 必红**（逐字给红的样子）。"""

    texts = dict(gate.load_texts())
    victim = "coworker/agents/cowork.py"
    texts[victim] = texts[victim] + " " + gate.RETIRED[1]
    problems = gate.check_texts(texts)
    assert any(
        p.startswith("PROMPT_RETIRED_BACK") and gate.RETIRED[1] in p for p in problems
    ), problems


def test_negative_b_deleting_the_live_instruction_must_go_red():
    """**负向 B**：把现役说法删掉 ⇒ **R1 必红**（逐字给红的样子）。"""

    texts = dict(gate.load_texts())
    victim = "coworker/agents/cowork.py"
    needle = gate.REQUIRED[victim][0]
    texts[victim] = texts[victim].replace(needle, "", 1)
    problems = gate.check_texts(texts)
    assert any(p.startswith("PROMPT_REQUIRED_MISSING") and needle in p for p in problems), problems


def test_the_gate_has_teeth_even_if_a_source_cannot_be_read():
    """读不到某份文本 ⇒ 也红（闸门不许因为"没东西可查"而变成绿）。"""

    texts = dict(gate.load_texts())
    texts.pop("coworker/tools/todo.py")
    problems = gate.check_texts(texts)
    assert any(p.startswith("PROMPT_TEXT_UNREADABLE") for p in problems), problems
    # 自带的 A／B 两条自测在真仓上也得都过得去（否则闸门自己是坏的）。
    assert gate.negative_controls(gate.load_texts()) == []
