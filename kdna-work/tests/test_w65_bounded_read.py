"""W27① 有界阅读包（第 65 回合）：大读入不再"静默砍掉 96%"，改成**有界切片＋讲清少了什么、怎么取下一段**。

改前（两处同名形状，逐字）：连接器 `integration_tools.py:577` 的
`cap = max(1, min(int(max_chars or 20000), 100000))` ⇒ `{"text": text[:cap], "truncated": len(text) > cap}`；
邮件 `email_tools.py:303` 的 `text[:_BODY_CHAR_LIMIT] + "\\n…[truncated]"`。
**同一份真输入（496,236 字，与 W19 同一量级）⇒ 进去 20,000 字、丢掉 476,236 字＝96.0%，而模型只看到一句 `truncated=true`。**

本文件钉住三件事：**① 改前/改后的"进去/丢掉/可见"三个数**；**② 模型知不知道它少看了什么**（逐字）；
**③ 关键信息不丢**（**尾部那一段必须仍能取到**——可续读**真的**能取到）。
"""

from __future__ import annotations

from pathlib import Path

from coworker.tools.bounded_read import (
    BOUNDED_READ_DEFAULT_CHARS,
    BOUNDED_READ_MAX_CHARS,
    bounded_read,
    cap_of,
)

REPO = Path(__file__).resolve().parents[2]

#: 同一份"真输入"：拿本仓一份**真实的长文本**（WORKLOG）截成与 W19 同一量级的长度，
#: 并在**尾部**放一个唯一标记（"必须读到的那一段"）。
_REAL_TEXT_CHARS = 496_236
_MARKER = "关键段落：唯一标记 KDNA-W65-TAIL-MARKER"


def _real_input() -> str:
    raw = (REPO / "WORKLOG.md").read_text(encoding="utf-8")
    body = (raw * 4)[:_REAL_TEXT_CHARS]
    return body[: _REAL_TEXT_CHARS - len(_MARKER)] + _MARKER


def _old_read(text: str, max_chars: int = 20_000) -> dict:
    """**改前口径逐字**（连接器那句）：`cap = max(1, min(int(max_chars or 20000), 100000))`。"""
    cap = max(1, min(int(max_chars or 20000), 100000))
    return {"text": text[:cap], "truncated": len(text) > cap}


# -- ① 三个数（改前/改后） --------------------------------------------------------------


def test_the_three_numbers_before_and_after():
    text = _real_input()
    total = len(text)
    assert total == _REAL_TEXT_CHARS
    before = _old_read(text)
    after = bounded_read(text, max_chars=BOUNDED_READ_DEFAULT_CHARS)

    assert len(before["text"]) == 20_000 and before["truncated"] is True
    dropped = total - len(before["text"])
    assert dropped == 476_236
    assert round(dropped / total * 100, 1) == 96.0                 # ← 复现 W19 的 96.0%
    # **本件没有把界放宽**（"有界"≠"压缩"）：第一段仍然是同样 20,000 字。
    assert len(after["text"]) == len(before["text"]) == 20_000
    assert after["start"] == 0 and after["end"] == 20_000 and after["total_chars"] == total
    assert after["has_more"] is True and after["next_start"] == 20_000


def test_the_cap_formula_is_unchanged():
    """界**逐字没动**：默认 20,000、上限 100,000。"""
    assert cap_of(None) == 20_000 == BOUNDED_READ_DEFAULT_CHARS
    assert cap_of(10 ** 9) == 100_000 == BOUNDED_READ_MAX_CHARS
    assert cap_of(0) == 20_000        # 0 是 falsy ⇒ `max_chars or 20000` 走默认（与改前逐字同）
    assert cap_of(-5) == 1            # `max(1, …)`


# -- ② 模型知不知道它少看了什么 --------------------------------------------------------


def test_the_model_is_told_what_it_did_not_see():
    """改前：只有 `truncated: true`（一句机器标记）。改后：**逐字**说明少了多少、下一段怎么取。"""
    text = _real_input()
    assert set(_old_read(text)) == {"text", "truncated"}            # 改前就这两个键
    pack = bounded_read(text)
    assert pack["note"] == (
        "[bounded read] showing characters 0-20000 of 496236 (4.0%) of this content; "
        "476236 characters were NOT shown (this read is bounded at 20000). "
        "To read the next part, call this tool again with start=20000."
    )


def test_a_content_that_fits_gets_no_extra_words():
    """短内容**一个字的额外话都没有**（与今天逐字相同：`{"text", "truncated"}` 两个键）。"""
    pack = bounded_read("short text")
    assert pack == {"text": "short text", "truncated": False, "start": 0, "end": 10,
                    "total_chars": 10, "has_more": False, "next_start": None}
    assert "note" not in pack


# -- ③ 关键信息不丢（可续读**真的**能取到） ---------------------------------------------


def test_the_tail_marker_is_still_reachable():
    """尾部那个唯一标记：改前口径**拿不到**（没有可续通路），改后**按 next_start 一段段读就能拿到**。"""
    text = _real_input()
    assert _MARKER not in _old_read(text)["text"]                     # 改前：第一段里没有它，也没有下一段可读

    seen: list[str] = []
    start = 0
    while True:
        pack = bounded_read(text, start=start, max_chars=50_000)
        seen.append(pack["text"])
        if not pack["has_more"]:
            break
        start = pack["next_start"]
        assert len(seen) <= 20, "可续读必须收敛"
    joined = "".join(seen)
    assert _MARKER in joined, "**必须读到的那一段**在改后仍然拿得到"
    assert joined == text, "**两段首尾相接＝原文** ⇒ 可续读不是假通路（负向 B）"
    assert len(seen) == 10                                            # 496,236 / 50,000 ⇒ 10 段


def test_negative_a_going_back_to_the_old_shape_reproduces_the_silent_cut():
    """**负向 A**：把界恢复成改前那种"只给一段、不给续读"的形状 ⇒ 复现 96% 的静默丢失。"""
    text = _real_input()
    old = _old_read(text)
    assert old["truncated"] is True
    assert "note" not in old and "next_start" not in old and "start" not in old
    assert _MARKER not in old["text"] and len(old["text"]) / len(text) < 0.05
    # 对照：同一个界、同一个公式，**有界包**能续
    assert bounded_read(text)["next_start"] == 20_000


def test_negative_b_a_fake_resume_would_be_caught():
    """**负向 B**：如果 `next_start` 是假的（回填拿不到新东西）⇒ 上面那条首尾相接的断言必红。"""
    text = _real_input()
    pack = bounded_read(text, max_chars=50_000)
    same = bounded_read(text, start=0, max_chars=50_000)
    assert pack["text"] == same["text"]
    tail = bounded_read(text, start=pack["next_start"], max_chars=50_000)
    assert tail["text"] != pack["text"]              # 回填必须真的往前走
    assert tail["start"] == 50_000
