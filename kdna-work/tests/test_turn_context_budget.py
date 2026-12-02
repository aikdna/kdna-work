"""阶段 15-D — the per-turn context block has a size budget, and the caps that hold it.

Why this file exists: the block is the ONE part of the provider feed that rides *after* the
cached prefix (阶段 15-A), so every byte of it is re-sent AND re-written on every request —
inside a tool loop included. Measured on the 15-D probe (`tests/phase15a_prompt_cache_probe.py
--real-context`), the pre-fix block cost 575 modeled tokens per request and the whole block was
27.1% of that session's prompt-side cost; the skill menu alone was 85.2% of the block.

The fix is size, not silence: session-invariant prose moved into the stable prefix (still read
on every request, but cached), and the two install-sized lists are capped with the full list one
tool call away (`list_skills` / `list_directories`). This file pins both halves:

* the real engine's block fits the budget in the **standard workspace** fixture below;
* the budget assertion actually fires when a list is left uncapped (negative control, in-test);
* everything the cap hid is still reachable (the tools return the full, untrimmed list).

Standard-workspace fixture (the thing the budget is about): 3 directories (a primary scratch +
two granted folders), 12 skills with realistic ~170-character descriptions, interactive mode.
"""

from __future__ import annotations

import json

from coworker.context_block import (
    DIRECTORY_LIMIT,
    SKILL_DESCRIPTION_LIMIT,
    SKILL_MENU_LIMIT,
    TURN_CONTEXT_CHAR_BUDGET,
    TURN_CONTEXT_TOKEN_BUDGET,
    Contribution,
    budget_violation,
    estimate_tokens,
    render_block,
)
from coworker.permissions import Mode
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.roots import DIRECTORIES_GUIDANCE, RootDir, render_context
from coworker.secrets import state_dir
from coworker.skills import SKILLS_GUIDANCE, SkillLoader, skill_catalog_text, skill_tools

ROOT_COUNT = 3
SKILL_COUNT = 12

#: Realistic SKILL.md description length (~170 chars, the size real skills use).
DESCRIPTION = (
    "Run fixture job number {i}: it covers the inputs it expects, the steps it runs, and the "
    "exact conditions under which a session should prefer it over doing that work inline."
)


class _QuietProvider(ProviderClient):
    """A provider that never gets called — these tests only compose/read the request."""

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):  # pragma: no cover
        return AssistantTurn(text="unused", finish_reason="stop")


def _seed_skills(count: int = SKILL_COUNT) -> None:
    skills_dir = state_dir() / "skills"
    for index in range(count):
        folder = skills_dir / f"fixture-skill-{index:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(
            "---\nname: fixture-skill-{i:02d}\ndescription: {description}\n---\nBody.\n".format(
                i=index, description=DESCRIPTION.format(i=index)
            ),
            encoding="utf-8",
        )


def _roots(tmp_path, count: int = ROOT_COUNT) -> list[dict]:
    roots = [{"path": str(tmp_path / "scratch"), "writable": True, "label": "scratch"}]
    (tmp_path / "scratch").mkdir(exist_ok=True)
    for index in range(1, count):
        folder = tmp_path / f"granted-{index:02d}"
        folder.mkdir(exist_ok=True)
        roots.append({"path": str(folder), "writable": index % 2 == 0, "label": folder.name})
    return roots


def _engine(tmp_path, *, roots=None, mode: Mode = Mode.INTERACTIVE):
    from coworker.agent import build_engine
    from coworker.agents import cowork_agent

    engine = build_engine(
        agent=cowork_agent(),
        workspace=tmp_path,
        provider=_QuietProvider(),
        roots=roots if roots is not None else _roots(tmp_path),
        mode=mode,
    )
    return engine


# --------------------------------------------------------------------------- #
# the budget
# --------------------------------------------------------------------------- #


def test_the_real_engine_block_fits_the_budget_in_a_standard_workspace(tmp_path):
    """The acceptance shape: real `build_engine`, standard fixture, block under budget."""
    _seed_skills()
    engine = _engine(tmp_path)
    try:
        block = engine.context_provider()
    finally:
        engine.executor.close()

    assert block, "the block must not be empty — an empty block would pass any budget"
    assert budget_violation(block) is None, budget_violation(block)
    assert len(block) <= TURN_CONTEXT_CHAR_BUDGET
    assert estimate_tokens(block) <= TURN_CONTEXT_TOKEN_BUDGET
    # The two lists really are present (a budget met by sending nothing would be a regression,
    # not a win): every root and the capped skill menu are both in there.
    assert str((tmp_path / "scratch").resolve()) in block
    assert "fixture-skill-00" in block
    assert f"…+{SKILL_COUNT - SKILL_MENU_LIMIT} more skills" in block


def test_the_budget_assertion_goes_red_when_the_lists_are_uncapped(tmp_path):
    """Negative control #1 (permanent): with the caps off, the SAME fixture blows the budget.

    This is what makes the budget above a real assertion instead of a number nobody checks: if
    `budget_violation()` ever became a no-op, this test fails."""
    _seed_skills()
    roots = [RootDir(**entry) for entry in _roots(tmp_path)]
    uncapped = render_block(
        [
            Contribution("directories", render_context(roots, limit=None)),
            Contribution(
                "skills",
                skill_catalog_text(
                    SkillLoader([state_dir() / "skills"]),
                    limit=None,
                    description_limit=10**6,
                ),
            ),
        ]
    )
    violation = budget_violation(uncapped)
    assert violation, (
        "an uncapped 12-skill/3-directory block must exceed the budget — if this passes, the "
        "budget assertion has no teeth"
    )
    assert str(TURN_CONTEXT_CHAR_BUDGET) in violation
    # …and the caps are what made the difference, not some other edit.
    capped = render_block(
        [
            Contribution("directories", render_context(roots)),
            Contribution(
                "skills", skill_catalog_text(SkillLoader([state_dir() / "skills"]))
            ),
        ]
    )
    assert budget_violation(capped) is None
    assert len(uncapped) > len(capped)


# --------------------------------------------------------------------------- #
# the caps keep everything reachable
# --------------------------------------------------------------------------- #


def test_a_capped_menu_still_lists_every_skill_through_the_tool(tmp_path):
    _seed_skills()
    loader = SkillLoader([state_dir() / "skills"])
    menu = skill_catalog_text(loader)
    shown = [line for line in menu.splitlines() if line.startswith("- ")]
    assert len(shown) == SKILL_MENU_LIMIT
    assert f"…+{SKILL_COUNT - SKILL_MENU_LIMIT} more skills" in menu
    assert "list_skills" in menu

    # The tool the overflow line names returns the complete catalog, descriptions untrimmed.
    from coworker.tools import ToolRegistry

    registry = ToolRegistry()
    registry.register_all(skill_tools(loader))
    listed = registry.execute("list_skills", {})["skills"]
    assert len(listed) == SKILL_COUNT
    assert listed[-1]["description"] == DESCRIPTION.format(i=SKILL_COUNT - 1)
    assert len(listed[-1]["description"]) > SKILL_DESCRIPTION_LIMIT


def test_a_capped_directory_list_still_lists_every_root_through_the_tool(tmp_path):
    from coworker.tools import ToolRegistry
    from coworker.tools.directories import list_directories_tool

    roots = [RootDir(**entry) for entry in _roots(tmp_path, count=12)]
    text = render_context(roots)
    assert text.count("\n- ") == DIRECTORY_LIMIT
    assert "…+4 more directories" in text and "list_directories" in text

    registry = ToolRegistry()
    registry.register(list_directories_tool(roots))
    listed = registry.execute("list_directories", {})["directories"]
    assert len(listed) == 12
    assert listed[0]["primary"] is True
    assert str((tmp_path / "granted-11").resolve()) == listed[-1]["path"]


# --------------------------------------------------------------------------- #
# the static half lives in the cached prefix, not in the per-request block
# --------------------------------------------------------------------------- #


def test_the_static_guidance_is_in_the_cached_prefix_not_in_the_block(tmp_path):
    """Same bytes still reach the model on every request — but from the stable prefix, where the
    provider caches them instead of the block re-writing them on every single request."""
    from coworker.engine import split_cache_prefix

    _seed_skills()
    engine = _engine(tmp_path)
    try:
        stable, tail = split_cache_prefix(engine._outbound_messages())
        def _text(messages) -> str:
            return "\n".join(str(message.get("content")) for message in messages)

        prefix_text, tail_text = _text(stable), _text(tail)
        assert DIRECTORIES_GUIDANCE in prefix_text
        assert SKILLS_GUIDANCE in prefix_text
        assert "Relative paths resolve against" not in tail_text
        assert "load one's full instructions" not in tail_text
    finally:
        engine.executor.close()


def test_the_plan_reminder_is_absent_unless_plan_mode_is_active(tmp_path):
    """It was never the big contributor — prove it, so it is explicitly not skipped blind."""
    _seed_skills()
    interactive = _engine(tmp_path)
    try:
        assert "Plan mode is active" not in interactive.context_provider()
    finally:
        interactive.executor.close()
    plan = _engine(tmp_path, roots=[_roots(tmp_path)[0]], mode=Mode.PLAN)
    try:
        assert "Plan mode is active" in plan.context_provider()
    finally:
        plan.executor.close()
