"""Regression tests for Bug 3B: multi-turn Prompt Caching prefix stability.

When a native 0.6.0 workspace `.kdna` asset is active, per-turn selective reading
(`active_capsule_context(..., query=turn_query)`) resolves different `exact_selection`
judgment closures + conflict brakes for each turn's query.

Hard cache invariants enforced across 3 consecutive turns with 3 distinct queries:
  1. `turn1_system == turn2_system == turn3_system` (100% byte-identical slot 0);
  2. Turn 2's outbound message prefix preserves Turn 1's persisted history 100%
     byte-for-byte, and Turn 3's outbound message prefix preserves Turn 1 + Turn 2's
     persisted history 100% byte-for-byte (zero retroactive rewriting);
  3. Each turn's outbound request carries that turn's query-specific `exact_selection`
     judgment prose and conflict brake in the ephemeral current-turn tail, while
     `engine.kdna_active`, `engine._last_workspace_capsule_meta`,
     `engine._turn_timing_ms["kdna_read_ms"]`, `engine.has_preloaded_private_context`,
     and `engine._turn_read_trace` accurately reflect each turn's loaded judgment IDs.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
from pathlib import Path
from typing import Any

import pytest

from coworker.agent import build_engine
from coworker.agents import code_agent
from coworker.engine import is_ephemeral_context, split_cache_prefix
from coworker.events import EventType
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.providers.anthropic_provider import AnthropicProvider
from coworker.tools.kdna_activation import KdnaActivationStore

WHITEPAPER_SAMPLE = (
    Path(__file__).resolve().parents[1]
    / "coworker"
    / "data"
    / "samples"
    / "kdna-whitepaper-2.2.2.zh-CN.kdna"
)


class _CapturingProvider(ProviderClient):
    """Records deep copies of every outbound `(system, messages)` sent by TurnEngine."""

    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        captured = copy.deepcopy(messages)
        system = next(
            (m.get("content", "") for m in captured if m.get("role") == "system"),
            "",
        )
        stable, tail = split_cache_prefix(captured)
        self.calls.append(
            {
                "model": model,
                "system": system,
                "messages": captured,
                "stable": stable,
                "tail": tail,
                "tools": copy.deepcopy(tools),
            }
        )
        reply = self._replies.pop(0) if self._replies else "acknowledged"
        return AssistantTurn(text=reply, finish_reason="stop")


def _run_turn(engine, prompt: str) -> dict[str, Any]:
    async def _drive():
        turn_start = None
        async for ev in engine.run(prompt):
            if ev.type is EventType.TURN_START:
                turn_start = ev
        return {
            "turn_start": turn_start,
            "kdna_active": copy.deepcopy(engine.kdna_active),
            "last_meta": copy.deepcopy(engine._last_workspace_capsule_meta),
            "read_trace": copy.deepcopy(engine._turn_read_trace),
            "kdna_read_ms": float(engine._turn_timing_ms.get("kdna_read_ms") or 0.0),
            "has_private": bool(engine.has_preloaded_private_context),
            "system_instructions": engine.system_instructions,
        }

    return asyncio.run(_drive())


def test_three_turn_distinct_queries_preserve_system_and_history_prefix_on_real_whitepaper(
    tmp_path: Path, offline_046_cli
) -> None:
    """Real 44-judgment / 7-conflict-brake 0.6.0 Whitepaper: 3 distinct queries hit
    3 distinct conflict-brake judgments while system + prior history stay byte-frozen."""
    if not WHITEPAPER_SAMPLE.is_file():
        pytest.skip(f"missing sample: {WHITEPAPER_SAMPLE}")

    ws = tmp_path / "ws"
    ws.mkdir()
    activation = KdnaActivationStore(ws).activate(str(WHITEPAPER_SAMPLE), confirmed=True)
    assert activation.get("ok") is True, activation
    expected_sha256 = hashlib.sha256(WHITEPAPER_SAMPLE.read_bytes()).hexdigest()

    provider = _CapturingProvider(
        replies=[
            "Turn 1 reply on local protection and access.",
            "Turn 2 reply on version upgrade consent.",
            "Turn 3 reply on open ecosystem principles.",
        ]
    )
    engine = build_engine(
        agent=code_agent(),
        workspace=ws,
        model="anthropic:claude-sonnet-4-6",
        provider=provider,
    )
    engine.compaction_settings = lambda: {"enabled": False, "strip_tool_results": False}

    try:
        # Three distinct queries targeting three disjoint conflict-brake judgments in 2.2.2:
        # 1) judgment:local-protection-and-access (has_conflict=true)
        # 2) judgment:version-upgrade-consent (has_conflict=true)
        # 3) judgment:evidence (has_conflict=true)
        turns_spec = [
            (
                "免账号本地加密",
                "judgment:local-protection-and-access",
            ),
            (
                "拒绝静默覆盖",
                "judgment:version-upgrade-consent",
            ),
            (
                "代码验证与证据夸大",
                "judgment:evidence",
            ),
        ]

        turn_snapshots: list[dict[str, Any]] = []
        for query, _expected_jid in turns_spec:
            turn_snapshots.append(_run_turn(engine, query))

        assert len(provider.calls) == 3
        c1, c2, c3 = provider.calls
        s1, s2, s3 = turn_snapshots

        # 1. System prompt (slot 0) is 100% byte-identical across all 3 turns.
        assert c1["system"] == c2["system"] == c3["system"]
        assert s1["system_instructions"] == s2["system_instructions"] == s3["system_instructions"]
        assert "## Active KDNA judgment asset" not in c1["system"]
        for _, expected_jid in turns_spec:
            assert f"[{expected_jid}]" not in c1["system"]

        # 2. History prefix stability: zero retroactive mutation across Turn 1 -> 2 -> 3.
        # Turn 1 stable prefix: [system, user1]
        turn1_messages_base = c1["stable"]
        assert len(c1["tail"]) == 1
        assert c2["messages"][: len(turn1_messages_base)] == turn1_messages_base
        assert c2["stable"][: len(turn1_messages_base)] == turn1_messages_base

        # Turn 2 stable prefix: [system, user1, assistant1, user2]
        turn2_messages_base = c2["stable"]
        assert len(turn2_messages_base) == len(turn1_messages_base) + 2
        assert len(c2["tail"]) == 1
        assert c3["messages"][: len(turn2_messages_base)] == turn2_messages_base
        assert c3["stable"][: len(turn2_messages_base)] == turn2_messages_base
        assert len(c3["tail"]) == 1

        # Persisted engine.messages never stores any per-turn ephemeral capsule tail.
        assert not any(is_ephemeral_context(m) for m in engine.messages)
        for persisted in engine.messages:
            content = str(persisted.get("content") or "")
            assert "## Active KDNA judgment asset" not in content
            if persisted.get("role") != "system":
                assert "<system-context>" not in content

        # Anthropic cache-breakpoint conversion keeps identical system block & history prefix.
        ap = AnthropicProvider(api_key="test-key")
        k1 = ap._request_kwargs(
            model="claude-sonnet-4-6", messages=c1["messages"], tools=c1["tools"], settings={}
        )
        k2 = ap._request_kwargs(
            model="claude-sonnet-4-6", messages=c2["messages"], tools=c2["tools"], settings={}
        )
        k3 = ap._request_kwargs(
            model="claude-sonnet-4-6", messages=c3["messages"], tools=c3["tools"], settings={}
        )
        assert k1["system"] == k2["system"] == k3["system"]
        assert k1["system"][0]["cache_control"] == {"type": "ephemeral"}
        # Turn 2's Turn-1 user/assistant history matches Turn 3's Turn-1 user/assistant byte-for-byte.
        assert k3["messages"][:2] == k2["messages"][:2]
        # Turn 2's user-2 text block matches Turn 3's user-2 text block byte-for-byte.
        assert k3["messages"][2]["content"][0] == k2["messages"][2]["content"][0]

        # 3. Each turn's tail carries THAT turn's exact_selection prose + conflict brake,
        # and telemetry (kdna_active, _last_workspace_capsule_meta, _turn_read_trace) matches.
        seen_primary_sets: list[set[str]] = []
        for idx, ((_, expected_jid), call, snap) in enumerate(
            zip(turns_spec, provider.calls, turn_snapshots), start=1
        ):
            tail_text = "\n".join(str(m.get("content") or "") for m in call["tail"])
            assert f"[{expected_jid}]" in tail_text, f"Turn {idx} missing {expected_jid}"
            assert "**Boundaries (do not cross):**" in tail_text
            # Conflict-brake closure: exact_selection on a conflict-brake judgment
            # must carry Tier-0 brake relationships (`[conflict]`) and/or related brake judgments.
            assert "**Brake relationships (conflict / qualify):**" in tail_text, (
                f"Turn {idx} missing brake relationships section for {expected_jid}"
            )
            assert "[conflict]" in tail_text, (
                f"Turn {idx} missing [conflict] brake edge for {expected_jid}"
            )

            # Earlier/other turns' primary judgment is not leaked from a stale system prompt.
            other_jids = {jid for _, jid in turns_spec if jid != expected_jid}
            active_meta = snap["kdna_active"]
            assert active_meta is not None
            assert active_meta["injection_mode"] == "exact_selection"
            assert active_meta["file_sha256"] == expected_sha256
            loaded_ids = list(active_meta.get("loaded_judgment_ids") or [])
            assert expected_jid in loaded_ids
            assert snap["last_meta"] == active_meta
            assert snap["has_private"] is True
            assert snap["kdna_read_ms"] >= 0.0

            trace = snap["read_trace"]
            assert trace is not None and trace["assets"]
            trace_ids = trace["assets"][0]["read_judgment_ids"]
            assert expected_jid in trace_ids
            assert trace_ids == loaded_ids
            assert snap["turn_start"].data["kdna"] == active_meta
            assert snap["turn_start"].data["read_trace"]["assets"][0]["read_judgment_ids"] == loaded_ids

            seen_primary_sets.append(set(loaded_ids))
            # Verify the 3 turns actually resolved distinct judgment selections.
            assert not (other_jids <= set(loaded_ids))

        assert seen_primary_sets[0] != seen_primary_sets[1]
        assert seen_primary_sets[1] != seen_primary_sets[2]
        assert seen_primary_sets[0] != seen_primary_sets[2]
    finally:
        engine.executor.close()


def test_fixture_three_turn_prefix_stability_and_conflict_brake_switching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fast hermetic fixture test (runs even without native CLI) verifying 3-turn
    prefix freeze, conflict-brake tail isolation, and telemetry accuracy."""
    ws = tmp_path / "ws"
    ws.mkdir()

    fake_sha = "a" * 64
    fixtures: dict[str, tuple[str, dict[str, Any]]] = {
        "database migration rollback": (
            "## Active KDNA judgment asset\n"
            "**Boundaries (do not cross):**\n"
            "- Never drop production columns without a tested rollback.\n\n"
            "**Judgments:**\n"
            "1. [judgment:db-rollback] Require reversible migration scripts.\n\n"
            "**Related brake judgments:**\n"
            "- [judgment:zero-downtime-brake] Coordinate dual-write before schema drop.\n\n"
            "**Brake relationships (conflict / qualify):**\n"
            "- [conflict] (side_a:judgment:db-rollback, side_b:judgment:zero-downtime-brake): "
            "Speed vs safety brake.",
            {
                "asset_id": "asset:fixture-ops",
                "title": "Fixture Ops",
                "version": "1.0.0",
                "file_sha256": fake_sha,
                "injection_mode": "exact_selection",
                "adopted": [
                    {"section": "judgments", "index": 1, "digest": "111111111111", "judgment_id": "judgment:db-rollback"},
                    {"section": "judgments", "index": 2, "digest": "222222222222", "judgment_id": "judgment:zero-downtime-brake"},
                ],
            },
        ),
        "pricing page discount copy": (
            "## Active KDNA judgment asset\n"
            "**Boundaries (do not cross):**\n"
            "- Never promise permanent zero-fee pricing.\n\n"
            "**Judgments:**\n"
            "1. [judgment:pricing-headroom] Preserve future pricing headroom.\n\n"
            "**Related brake judgments:**\n"
            "- [judgment:transparent-billing-brake] Disclose current costs plainly.\n\n"
            "**Brake relationships (conflict / qualify):**\n"
            "- [conflict] (side_a:judgment:pricing-headroom, side_b:judgment:transparent-billing-brake): "
            "Transparency vs future optionality brake.",
            {
                "asset_id": "asset:fixture-ops",
                "title": "Fixture Ops",
                "version": "1.0.0",
                "file_sha256": fake_sha,
                "injection_mode": "exact_selection",
                "adopted": [
                    {"section": "judgments", "index": 1, "digest": "333333333333", "judgment_id": "judgment:pricing-headroom"},
                    {"section": "judgments", "index": 2, "digest": "444444444444", "judgment_id": "judgment:transparent-billing-brake"},
                ],
            },
        ),
        "security secret redaction": (
            "## Active KDNA judgment asset\n"
            "**Boundaries (do not cross):**\n"
            "- Never log plaintext credentials.\n\n"
            "**Judgments:**\n"
            "1. [judgment:secret-redaction] Mask all bearer tokens in logs.\n\n"
            "**Related brake judgments:**\n"
            "- [judgment:debug-traceability-brake] Keep hashed fingerprints for incident triage.\n\n"
            "**Brake relationships (conflict / qualify):**\n"
            "- [conflict] (side_a:judgment:secret-redaction, side_b:judgment:debug-traceability-brake): "
            "Redaction vs debuggability brake.",
            {
                "asset_id": "asset:fixture-ops",
                "title": "Fixture Ops",
                "version": "1.0.0",
                "file_sha256": fake_sha,
                "injection_mode": "exact_selection",
                "adopted": [
                    {"section": "judgments", "index": 1, "digest": "555555555555", "judgment_id": "judgment:secret-redaction"},
                    {"section": "judgments", "index": 2, "digest": "666666666666", "judgment_id": "judgment:debug-traceability-brake"},
                ],
            },
        ),
    }

    def _fake_active_capsule_context(_ws, *, compact=False, query=None, **_kwargs):
        if query is None:
            return "## Active KDNA judgment asset (default)\ninitial default block", {
                "asset_id": "asset:fixture-ops",
                "title": "Fixture Ops",
                "version": "1.0.0",
                "file_sha256": fake_sha,
                "injection_mode": "default",
                "adopted": [],
            }
        block, meta = fixtures[query]
        return block, copy.deepcopy(meta)

    import coworker.agent as agent_mod

    monkeypatch.setattr(agent_mod, "active_capsule_context", _fake_active_capsule_context)

    provider = _CapturingProvider(["reply-1", "reply-2", "reply-3"])
    engine = build_engine(
        agent=code_agent(),
        workspace=ws,
        model="anthropic:claude-sonnet-4-6",
        provider=provider,
    )
    engine.compaction_settings = lambda: {"enabled": False, "strip_tool_results": False}

    try:
        snaps = [
            _run_turn(engine, "database migration rollback"),
            _run_turn(engine, "pricing page discount copy"),
            _run_turn(engine, "security secret redaction"),
        ]
        c1, c2, c3 = provider.calls

        # 1. Byte-identical system prompt across all 3 turns, free of query-bound capsules.
        assert c1["system"] == c2["system"] == c3["system"]
        assert "initial default block" not in c1["system"]
        assert "judgment:db-rollback" not in c1["system"]
        assert "judgment:pricing-headroom" not in c1["system"]
        assert "judgment:secret-redaction" not in c1["system"]

        # 2. Byte-identical conversation history prefix across Turn 1 -> 2 -> 3.
        assert c2["messages"][: len(c1["stable"])] == c1["stable"]
        assert c3["messages"][: len(c2["stable"])] == c2["stable"]

        # 3. Turn-specific exact_selection prose + conflict brakes + telemetry.
        expected = [
            ("judgment:db-rollback", "judgment:zero-downtime-brake"),
            ("judgment:pricing-headroom", "judgment:transparent-billing-brake"),
            ("judgment:secret-redaction", "judgment:debug-traceability-brake"),
        ]
        for (primary, brake), call, snap in zip(expected, provider.calls, snaps):
            tail_text = "\n".join(str(m.get("content") or "") for m in call["tail"])
            assert f"[{primary}]" in tail_text
            assert f"[{brake}]" in tail_text
            assert "**Brake relationships (conflict / qualify):**" in tail_text
            assert "[conflict]" in tail_text
            assert snap["kdna_active"]["loaded_judgment_ids"] == [primary, brake]
            assert snap["kdna_active"]["injection_mode"] == "exact_selection"
            assert snap["kdna_active"]["file_sha256"] == fake_sha
            assert snap["read_trace"]["assets"][0]["read_judgment_ids"] == [primary, brake]
    finally:
        engine.executor.close()
