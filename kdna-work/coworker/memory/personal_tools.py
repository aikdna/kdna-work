"""Personal-memory asset tools — the asset-backed remember/forget write path.

Distinct from ``memory_tools`` (the legacy sqlite adapter). These tools write
into the ``PersonalMemoryStore`` session buffer; the buffer is flushed to the
asset by the manager at session end (batch commit, Phase 2 §5). Reading is not
a tool here — it rides the resident channel via ``kdna_load``.
"""

from __future__ import annotations

from typing import Optional

from coworker.tools import schema as ai

from .personal_asset import PersonalMemoryStore

_META = dict(category="memory", risk_level="low", capabilities=["remember"])


def personal_memory_tools(store: PersonalMemoryStore) -> list:
    def remember(
        statement: str,
        elaboration: Optional[str] = None,
        category: Optional[str] = None,
    ) -> dict:
        """Save a durable fact or preference about the user into personal memory.
        Check your current knowledge first: if you already hold this, don't save a
        near-duplicate.

        Args:
            statement (str): The fact/preference, one sentence (e.g. "默认用中文回复").
            elaboration (str, optional): A fuller statement if one sentence is not enough.
            category (str, optional): Hint only ("fact" / "preference" / "prohibition").
                Facts and preferences land in axioms; explicit prohibitions are handled
                by the boundary path. Defaults to a fact.
        """
        return store.remember(
            statement, elaboration=elaboration, category=category
        )

    def forget(subject: str) -> dict:
        """Remove a personal memory that turned out wrong or obsolete.

        Args:
            subject (str): A phrase matching the memory to remove.
        """
        return store.forget(subject)

    return [
        ai.tool(fn, metadata=ai.ToolMetadata(**_META))
        for fn in (remember, forget)
    ]
