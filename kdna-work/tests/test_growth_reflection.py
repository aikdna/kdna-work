"""阶段 12 ② — the per-turn background reflection: bounded, off by default, inert on failure.

What is pinned here:
  * the digest is a bounded *copy* of the last turn, and building it mutates nothing;
  * the call is metered under its own purpose (``reflection``), never inside ``main``;
  * disabled / trivial / unavailable / crashed / unparseable all end as a stated no-op;
  * a memory write that hits a cap is reported as a refusal, never worked around;
  * a skill idea lands in the proposal store — which installs nothing.

This module tests the reflector in isolation; ``phase12_growth_probe.py`` drives the same
path through a real engine turn.
"""

from __future__ import annotations

import pytest

from coworker import usage as _usage
from coworker.growth.reflector import (
    GrowthConfig,
    TurnReflector,
    build_turn_digest,
    make_reflector,
    parse_reflection,
)
from coworker.memory.bounded import BoundedMemoryStore
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.skills.proposals import SkillProposalStore


class ScriptedProvider(ProviderClient):
    def __init__(self, text=None, *, exc=None):
        self.text = text
        self.exc = exc
        self.calls = 0
        self.purposes: list[str] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        self.purposes.append(_usage.current_scope().purpose)
        if self.exc is not None:
            raise self.exc
        return AssistantTurn(text=self.text or "NONE", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture()
def memory(tmp_path):
    return BoundedMemoryStore(tmp_path / "memory")


@pytest.fixture()
def proposals(tmp_path):
    return SkillProposalStore(tmp_path / "skills-proposals.json")


def _reflector(provider, memory, proposals, **config_kwargs):
    config = GrowthConfig(enabled=True, **config_kwargs)
    return TurnReflector(
        provider,
        memory=memory,
        proposals=proposals,
        model="light-model",
        config=config,
    )


def _digest(**overrides):
    base = {
        "user": "Please always answer in Chinese from now on. Thanks.",
        "assistant": "Understood — I will answer in Chinese.",
        "tools": ["write_file"],
        "chars": 300,
    }
    base.update(overrides)
    return base


# -- parsing ---------------------------------------------------------------------


def test_parse_none_and_garbage():
    assert parse_reflection("NONE")["profile"] == []
    assert parse_reflection("I could not decide what to keep.")["profile"] == []
    assert parse_reflection(None)["notes"] == []


def test_parse_full_answer():
    parsed = parse_reflection(
        "PROFILE: The user prefers replies in Chinese.\n"
        "NOTES: This project runs its tests with `python -m pytest`.\n"
        "SKILL: weekly-digest | use when a weekly summary is asked for\n"
        "REASON: both are durable.\n"
    )
    assert parsed["profile"] == ["The user prefers replies in Chinese."]
    assert parsed["notes"] == ["This project runs its tests with `python -m pytest`."]
    assert parsed["skills"] == [
        {"name": "weekly-digest", "description": "use when a weekly summary is asked for"}
    ]
    assert parsed["reason"] == "both are durable."


# -- digest ----------------------------------------------------------------------


def test_digest_is_bounded_and_uses_the_last_turn_only():
    messages = [
        {"role": "user", "content": "first message that must not be quoted at all"},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "the actual last user message, long enough to count"},
        {
            "role": "assistant",
            "content": "final answer",
            "tool_calls": [{"function": {"name": "write_file"}}],
        },
    ]
    digest = build_turn_digest(messages, max_chars=60)
    assert "first message" not in digest["user"]
    assert digest["user"].startswith("the actual last user message")
    assert len(digest["user"]) + len(digest["assistant"]) <= 60
    assert digest["tools"] == ["write_file"]


def test_digest_does_not_mutate_messages():
    messages = [{"role": "user", "content": "x" * 100}, {"role": "assistant", "content": "y"}]
    snapshot = [dict(m) for m in messages]
    build_turn_digest(messages, max_chars=10)
    assert messages == snapshot


# -- gating ----------------------------------------------------------------------


def test_disabled_makes_no_call(memory, proposals):
    provider = ScriptedProvider("PROFILE: something")
    reflector = TurnReflector(
        provider,
        memory=memory,
        proposals=proposals,
        model="light-model",
        config=GrowthConfig(enabled=False),
    )
    outcome = reflector.reflect(_digest())
    assert outcome.skipped == "disabled" and provider.calls == 0
    assert memory.profile.entries() == []


def test_unavailable_model_makes_no_call(memory, proposals):
    provider = ScriptedProvider("PROFILE: something")
    reflector = TurnReflector(
        provider,
        memory=memory,
        proposals=proposals,
        model="",
        config=GrowthConfig(enabled=True),
    )
    outcome = reflector.reflect(_digest())
    assert outcome.skipped == "unavailable" and provider.calls == 0


def test_trivial_turn_is_skipped(memory, proposals):
    provider = ScriptedProvider("PROFILE: something")
    reflector = _reflector(provider, memory, proposals)
    outcome = reflector.reflect(_digest(tools=[], chars=20))
    assert outcome.skipped == "trivial_turn" and provider.calls == 0


def test_make_reflector_is_none_when_off(tmp_path):
    assert make_reflector({}, provider=ScriptedProvider(), memory=BoundedMemoryStore(tmp_path)) is None
    assert make_reflector({"enabled": False}, provider=ScriptedProvider(), memory=BoundedMemoryStore(tmp_path)) is None
    made = make_reflector(
        {"enabled": True, "every_n_turns": 3},
        provider=ScriptedProvider(),
        memory=BoundedMemoryStore(tmp_path),
    )
    assert made is not None and made.config.every_n_turns == 3


# -- the happy path ---------------------------------------------------------------


def test_writes_memory_and_parks_a_skill_proposal(memory, proposals):
    provider = ScriptedProvider(
        "PROFILE: The user prefers replies in Chinese.\n"
        "NOTES: The repo's tests run with `python -m pytest`.\n"
        "SKILL: weekly-digest | use for a weekly summary\n"
        "REASON: durable\n"
    )
    reflector = _reflector(provider, memory, proposals)
    outcome = reflector.reflect(_digest(), session_id="s1")
    assert outcome.ok and outcome.attempted
    assert memory.profile.entries() == ["The user prefers replies in Chinese."]
    assert memory.notes.entries() == ["The repo's tests run with `python -m pytest`."]
    parked = proposals.list()
    assert [p["name"] for p in parked] == ["weekly-digest"]
    assert parked[0]["state"] == "proposed"
    # The outcome says out loud that it did not touch the conversation or install anything.
    payload = outcome.to_dict()
    assert payload["writes_to_conversation"] == 0
    assert payload["installs_skills"] is False


def test_proposal_store_never_creates_a_skill_folder(memory, proposals, tmp_path):
    provider = ScriptedProvider("SKILL: invented | use whenever\n")
    reflector = _reflector(provider, memory, proposals)
    reflector.reflect(_digest(), session_id="s1")
    # The proposal store wrote one JSON file and nothing else: no skills dir at all.
    assert proposals.path.is_file()
    assert not (tmp_path / "skills").exists()


def test_nothing_worth_keeping_is_a_clean_noop(memory, proposals):
    provider = ScriptedProvider("NONE")
    reflector = _reflector(provider, memory, proposals)
    outcome = reflector.reflect(_digest(), session_id="s1")
    assert outcome.attempted and outcome.ok is False
    assert outcome.skipped == "" and memory.profile.entries() == []


# -- refusal, not workaround ------------------------------------------------------


def test_memory_full_is_reported_not_worked_around(memory, proposals):
    memory.profile.add_many(["a" * 1_300])
    provider = ScriptedProvider("PROFILE: " + "b" * 200 + "\n")
    reflector = _reflector(provider, memory, proposals)
    before = memory.profile.read()
    outcome = reflector.reflect(_digest(), session_id="s1")
    assert outcome.memory_writes == []
    assert outcome.memory_refusals and outcome.memory_refusals[0]["error"] == "memory_full"
    assert memory.profile.read() == before  # nothing dropped, nothing truncated


# -- failure is a no-op -----------------------------------------------------------


def test_provider_crash_is_a_noop(memory, proposals):
    provider = ScriptedProvider(exc=RuntimeError("model down"))
    reflector = _reflector(provider, memory, proposals)
    outcome = reflector.reflect(_digest(), session_id="s1")  # must not raise
    assert outcome.attempted and outcome.ok is False
    assert outcome.error == "RuntimeError"
    assert memory.status()["total_chars"] == 0


def test_unparseable_output_writes_nothing(memory, proposals):
    provider = ScriptedProvider("Sure! Here are some things I noticed about the turn...")
    reflector = _reflector(provider, memory, proposals)
    outcome = reflector.reflect(_digest(), session_id="s1")
    assert outcome.ok is False
    assert memory.status()["total_chars"] == 0 and proposals.list() == []


# -- metering ---------------------------------------------------------------------


def test_call_is_metered_under_the_reflection_purpose(memory, proposals):
    provider = ScriptedProvider("NOTES: something durable.\n")
    reflector = _reflector(provider, memory, proposals)
    reflector.reflect(_digest(), session_id="s1")
    assert provider.purposes == [_usage.PURPOSE_REFLECTION]


def test_reflection_does_not_disturb_an_outer_main_scope(memory, proposals):
    provider = ScriptedProvider("NOTES: something durable.\n")
    reflector = _reflector(provider, memory, proposals)
    with _usage.scope(session_id="s1", purpose=_usage.PURPOSE_MAIN):
        reflector.reflect(_digest(), session_id="s1")
        assert _usage.current_scope().purpose == _usage.PURPOSE_MAIN
    assert provider.purposes == [_usage.PURPOSE_REFLECTION]


# -- cadence ----------------------------------------------------------------------


def test_cadence_counts_turns(memory, proposals):
    reflector = _reflector(ScriptedProvider("NONE"), memory, proposals, every_n_turns=3)
    assert reflector.due() is False
    reflector.note_turn()
    assert reflector.due() is False
    reflector.note_turn()
    assert reflector.due() is True
