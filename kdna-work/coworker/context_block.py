"""The per-turn ``<system-context>`` block: what goes in it, its caps, and its size budget.

The block is the ONE part of the provider feed allowed to differ from request to request (see
``engine.split_cache_prefix``): it rides *after* the cached prefix, so every byte of it is
re-written on every request — including inside a tool loop. 阶段 15-A moved it out of the
cached prefix (that part was right); 阶段 15-D is about its **size**, which is what actually
shows up on the bill once the block is priced per request.

Two rules keep the size honest without hiding anything from the model:

1. **Session-invariant prose belongs in the stable prefix, not in the block.** Guidance that
   never changes ("relative paths resolve against the primary", "call load_skill …") is part of
   the system instructions — the provider caches it, so it is paid for once instead of once per
   request. Only the per-turn *facts* (this turn's directories, this turn's skill names) stay
   in the block.
2. **Every growing list is capped and reachable.** Capped lists end with ``…+N more`` plus the
   tool that returns the full list (``list_skills`` / ``list_directories``), so the information
   is still one tool call away — it is no longer re-sent on every single request.

``budget_violation()`` is the measurable ceiling for the whole composed block; the test suite
asserts the real engine's block against it (and asserts it goes red when a list is uncapped).
The estimate is a deterministic chars/4 heuristic, NOT a provider tokenizer: it exists to catch
regressions in shape ("this block quietly doubled"), not to predict a bill.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

#: Contributions the block can carry. Names are used by tests and by the 15-D probe to price
#: each contributor separately; they are not user-visible.
CONTRIBUTOR_MODE = "mode-reminder"
CONTRIBUTOR_DIRECTORIES = "directories"
CONTRIBUTOR_SKILLS = "skills"
CONTRIBUTOR_STOPPED_SKILLS = "stopped-skills"
#: **W38 下半（第 101 回合）**：代码类回合的**符号级地图**（有界预算、每轮报 token）。
CONTRIBUTOR_REPOMAP = "repomap"

#: Separator between contributions inside the block (unchanged from the pre-15-D shape).
SEPARATOR = "\n\n"

#: Caps for the two lists that grow with the install (阶段 15-D). Both are per-request costs,
#: so they are bounded; the overflow is reachable through the tool named in the ``…+N more`` line.
SKILL_MENU_LIMIT = 8
SKILL_DESCRIPTION_LIMIT = 96
DIRECTORY_LIMIT = 8

#: Size budget for the composed block in a standard workspace (measured fixture in
#: `tests/test_turn_context_budget.py`: 3 directories + 12 skills + no mode reminder).
#: The block is re-sent (and re-written) on every request, so this is a per-request cost.
#: The suite asserts both: the real block stays under it, and an uncapped list blows past it.
TURN_CONTEXT_CHAR_BUDGET = 1600
#: The same budget in the chars/4 estimate the tests and the probe print.
TURN_CONTEXT_TOKEN_BUDGET = (TURN_CONTEXT_CHAR_BUDGET + 3) // 4


@dataclass(frozen=True)
class Contribution:
    """One named piece of the block (``name`` = contributor, ``text`` = what the model sees)."""

    name: str
    text: str


def estimate_tokens(text: str) -> int:
    """Deterministic size estimate (≈4 chars/token). Not a provider tokenizer."""
    return (len(text) + 3) // 4


def budget_violation(block: str) -> Optional[str]:
    """Return why `block` exceeds the budget, or None when it fits.

    Used by the test suite (and by any caller that wants to assert the shape); it never raises
    on its own — a caller decides what to do.
    """
    chars = len(block)
    if chars <= TURN_CONTEXT_CHAR_BUDGET:
        return None
    return (
        f"per-turn context block is {chars} chars "
        f"(≈{estimate_tokens(block)} tokens) > budget {TURN_CONTEXT_CHAR_BUDGET} chars "
        f"(≈{TURN_CONTEXT_TOKEN_BUDGET} tokens)"
    )


def cap_entries(
    entries: Sequence[str],
    *,
    limit: Optional[int],
    overflow_noun: str,
    overflow_tool: str,
) -> list[str]:
    """`entries`, capped to `limit`, with a reachable ``…+N more`` line when it truncates.

    ``limit=None`` (or 0/negative) means "no cap" — that is the negative control the budget test
    uses; the shipping callers always pass a positive limit.
    """
    items = list(entries)
    if limit is None or limit <= 0 or len(items) <= limit:
        return items
    hidden = len(items) - limit
    return [
        *items[:limit],
        f"…+{hidden} more {overflow_noun} — call {overflow_tool} for the full list.",
    ]


def render_block(contributions: Iterable[Contribution]) -> str:
    """Join the non-empty contributions — the exact text `engine` wraps in the block."""
    return SEPARATOR.join(item.text for item in contributions if item.text)


def trim_description(text: str, limit: int) -> str:
    """Word-boundary trim for a menu line; the full text stays available via the tool."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    head = collapsed[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.—-")
    return f"{head}…" if head else f"{collapsed[:limit]}…"
