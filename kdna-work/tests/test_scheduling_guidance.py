"""WF-44 §2 (Owner 2026-09-26, option ii): a session without scheduling tools must be told where
scheduling happens, so it answers with a next step instead of "I can't".

Negation: drop the `_with_scheduling_guidance(...)` call at the instructions assembly (or make the
helper return `instructions` unconditionally) and case 1 goes red.
"""
from __future__ import annotations

from coworker.agent import _SCHEDULING_ELSEWHERE_GUIDANCE, _with_scheduling_guidance


def test_a_session_without_the_tools_is_told_where_scheduling_lives():
    text = _with_scheduling_guidance("base", scheduling_available=False)
    assert _SCHEDULING_ELSEWHERE_GUIDANCE in text
    assert "scheduled tasks" in text
    assert "instruction" in text
    assert "do not claim the capability is missing" in text


def test_a_session_with_the_tools_is_left_alone():
    assert _with_scheduling_guidance("base", scheduling_available=True) == "base"
