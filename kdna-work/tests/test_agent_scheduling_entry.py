"""WF-44 — the capability exists; the prompt must say where scheduled work is created.

Read at `c42c721e`: `create_scheduled_task` exists and is gated for approval
(`coworker/automation/tools.py:151/157/229`), but it is registered only when
`coworker/agent.py:468` sees `task_store is not None and ws is not None and agent.family ==
"knowledge"`, and `coworker/server/manager.py:1004` passes `task_store=None` for a private
session → the tools are NOT registered there → **the assistant's denial is truthful**.

The product's scheduled work is created from the **Automations** entry
(`surfaces/gui/src/components/ScheduledView.tsx`; nav label `automationsNav` = "◷ 自动化", and
`api.ts:createAutomation`). The finding's judgement is "the assistant must not deny a capability
the product has — it either handles it or gives an executable next step". This pins the *pointer
being in place* in the main Cowork prompt (RED before the change: the sentence is absent). It does
not claim the assistant always complies — that needs a real journey.
"""

from __future__ import annotations

from coworker.agents import cowork_agent

RULE = "scheduled tasks live in the Automations entry"


def test_the_cowork_prompt_points_to_the_automations_entry():
    prompt = cowork_agent().system_prompt
    assert RULE in prompt, "the prompt must say where scheduled work is created"
    assert "cannot schedule" in prompt, "and forbid a bare denial of the capability"
