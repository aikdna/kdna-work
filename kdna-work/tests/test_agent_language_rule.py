"""WF-24 ① — the main conversational prompt must state the language rule, not only the aux prompts.

V's R3 observation: in a Chinese conversation the assistant's own prose switched to English mid
reply. Read at `811546d8`: the two auxiliary prompts already carry the rule
(`coworker/kdna_creation_studio.py` / `coworker/kdna_draft.py` — "Write in the same language the user
used"), while the **main** Cowork prompt (`coworker/agents/cowork.py`, 56 lines) did not mention
language at all. One product rule, three prompts, only two of them had it.

This pins the rule being *in place* (RED before the change: the sentence is absent). It does not
claim the model never drifts — whether the prose still switches needs a real journey (V/V2).
"""

from __future__ import annotations

import inspect

from coworker import kdna_creation_studio, kdna_draft
from coworker.agents import cowork_agent

RULE = "same language the user used"


def test_the_main_cowork_prompt_states_the_language_rule():
    prompt = cowork_agent().system_prompt
    assert RULE in prompt, "the main conversational prompt must carry the same language rule"
    assert "zh-first" in prompt, "and say which language the product defaults to"


def test_the_auxiliary_prompts_keep_the_same_wording():
    """One rule, three prompts: if the aux prompts' wording changes, this pin says so."""
    for module in (kdna_creation_studio, kdna_draft):
        source = inspect.getsource(module)
        assert RULE in source, f"{module.__name__} lost the shared wording"
