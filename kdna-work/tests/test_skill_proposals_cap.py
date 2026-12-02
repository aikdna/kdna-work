"""The bounded proposal store removed the oldest parked idea without saying so anywhere.

Track G · G4 (2026-09-25), read at `bdb53653`. The store is bounded on purpose — `MAX_ROWS = 50`
(`skills/proposals.py:34`) and `_save` keeps `rows[-MAX_ROWS:]` (`:52`) — but the trim was silent.
Measured before this change, against a file with 50 rows: `add(name="idea-51", …)` returned
`{"ok": true, "proposal": {…}}` with no mention of anything, while `idea-01` was gone from the file
and from `skills proposals`. Nothing the user reads states the cap either: no payload field, no
`growth status` field, no line on the list.

The cap is **not** changed here: the producer is a background reflection nobody is watching, and
keeping the newest idea is the useful end of the list. What changes is that the return says what the
trim removed, and the reflection's audit row (`manager._record_reflection`) carries it — so "where
did that idea go" has an answer.

RED before this change, by observation: the `dropped` / `dropped_names` assertions below failed on a
return that carried neither key.
"""

from __future__ import annotations

import json

import pytest

from coworker.growth.reflector import GrowthConfig, TurnReflector
from coworker.memory.bounded import BoundedMemoryStore
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.skills.proposals import SkillProposalStore


class ScriptedProvider(ProviderClient):
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        return AssistantTurn(text=self.text, finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def parked(state, stop: int) -> None:
    (state / "skills-proposals.json").write_text(
        json.dumps(
            {
                "proposals": [
                    {"name": f"idea-{i:02d}", "description": "d", "source": "reflection",
                     "state": "proposed"}
                    for i in range(1, stop + 1)
                ]
            }
        ),
        encoding="utf-8",
    )


def names(store: SkillProposalStore) -> list[str]:
    return [row["name"] for row in store.list()]


@pytest.fixture()
def store(tmp_path) -> SkillProposalStore:
    return SkillProposalStore(tmp_path / "skills-proposals.json")


def test_parking_past_the_cap_says_which_row_it_removed(tmp_path, store):
    parked(tmp_path, SkillProposalStore.MAX_ROWS)

    result = store.add(name="idea-51", description="the newest idea")

    assert result["ok"] is True
    assert result["dropped"] == 1 and result["dropped_names"] == ["idea-01"]
    assert result["cap"] == SkillProposalStore.MAX_ROWS
    kept = names(store)
    assert len(kept) == SkillProposalStore.MAX_ROWS
    assert kept[0] == "idea-02" and kept[-1] == "idea-51", "the newest lands, the oldest goes"


def test_below_the_cap_nothing_is_reported(tmp_path, store):
    parked(tmp_path, 2)

    result = store.add(name="idea-03", description="d")

    assert result["ok"] is True
    assert "dropped" not in result, "a row that was not removed must not be reported as removed"
    assert names(store) == ["idea-01", "idea-02", "idea-03"]


def test_a_duplicate_is_a_no_op_that_drops_nothing(tmp_path, store):
    parked(tmp_path, SkillProposalStore.MAX_ROWS)

    result = store.add(name="idea-01", description="already parked")

    assert result == {"ok": True, "already_present": True, "name": "idea-01"}
    kept = names(store)
    assert len(kept) == SkillProposalStore.MAX_ROWS and kept[0] == "idea-01"


def test_a_write_that_could_not_happen_claims_no_drop(tmp_path):
    """`_save`'s failure path must not produce a confident claim about a file it never touched."""
    directory = tmp_path / "not-a-file"
    directory.mkdir()

    result = SkillProposalStore(directory).add(name="idea-01", description="d")

    assert result["ok"] is True
    assert "dropped" not in result
    assert directory.is_dir(), "nothing was written to, or removed from, the state"


def test_the_reflections_audit_row_carries_the_drop_it_caused(tmp_path):
    """The durable half: `outcome.to_dict()` is what `_record_reflection` writes to the audit."""
    parked(tmp_path, SkillProposalStore.MAX_ROWS)
    reflector = TurnReflector(
        ScriptedProvider(
            "SKILL: weekly-digest | use for a weekly summary\n"
            "REASON: durable\n"
        ),
        memory=BoundedMemoryStore(tmp_path / "memory"),
        proposals=SkillProposalStore(tmp_path / "skills-proposals.json"),
        model="light-model",
        config=GrowthConfig(enabled=True),
    )

    outcome = reflector.reflect(
        {"user": "Please park an idea for me. Thanks a lot.", "assistant": "Done.", "chars": 300},
        session_id="s1",
    )

    assert outcome.ok
    entry = outcome.to_dict()["proposals"][0]
    assert entry["name"] == "weekly-digest"
    assert entry["dropped_older"] == 1 and entry["dropped_names"] == ["idea-01"]
    assert "idea-01" not in names(SkillProposalStore(tmp_path / "skills-proposals.json"))
