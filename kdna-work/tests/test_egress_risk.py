"""阶段 17j — the `egress` risk class: classification, and the unattended gate.

Three things this file is the contract for:

1. **the class exists and is data.** Which tools are egress channels is a table
   (`risk.EGRESS_TOOLS`), the vocabulary has one source (`risk.RISK_VALUES`, read by
   `mcp.config.TOOL_EFFECTS`), and a missing / unknown MCP declaration still fails closed.
2. **attended behaviour is unchanged** — an *equivalence*, not an improvement: the fetch and
   search tools declared `requires_approval=False` on purpose, so they run without a card in
   every attended mode, including the read-only ones. Pinned case by case below.
3. **an unattended session never auto-approves one** — no mode, allowlist, `auto_allow` or
   `Mode.AUTO` can. That is the whole reason the class exists; the end-to-end form of it (a real
   turn, a real Inbox item, no execution while pending) is `tests/phase17j_egress_probe.py`.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from coworker.permissions import EGRESS_UNATTENDED_REASON, Mode, PermissionEngine
from coworker.risk import (
    EGRESS_TOOLS,
    READ_ONLY_MODE_REFUSED,
    RISK_VALUES,
    RiskClass,
    classify,
    is_consequential,
)

# The metadata the built-in fetch / search / browser tools actually carry: `category="web"` (or
# `connector` for the browser channels) with an explicit `requires_approval=False`.
WEB_META = SimpleNamespace(category="web", requires_approval=False)
CONNECTOR_READ_META = SimpleNamespace(category="connector", requires_approval=False)
EXTERNAL_META = SimpleNamespace(category="connector", requires_approval=True)
MCP_META = SimpleNamespace(category="mcp", requires_approval=True, metadata={})

ALL_MODES = [Mode.DISCUSS, Mode.PLAN, Mode.INTERACTIVE, Mode.CUSTOM, Mode.AUTO]


# -- 1. the class is data --------------------------------------------------------
@pytest.mark.parametrize("name", sorted(EGRESS_TOOLS))
def test_every_egress_channel_classifies_as_egress(name):
    assert classify(name, WEB_META) == RiskClass.EGRESS
    assert classify(name, CONNECTOR_READ_META) == RiskClass.EGRESS
    # By name, not by metadata: a tool carrying no metadata at all is still the channel.
    assert classify(name, None) == RiskClass.EGRESS


def test_the_egress_table_says_why_each_entry_is_one():
    assert EGRESS_TOOLS, "the table is the contract — an empty table classifies nothing"
    for name, why in EGRESS_TOOLS.items():
        assert isinstance(why, str) and len(why.strip()) > 10, name


def test_the_table_covers_the_known_channels():
    """The shape, spelled out literally (like the retirement ledger's "449 entries" check).

    The parametrized tests above are derived from the table, so on their own they agree with a
    table that silently shrinks — this is the one that disagrees. Adding a real channel means
    updating this line, which is the point: the set of ways work can leave this machine is not
    something that should change by accident.
    """
    assert set(EGRESS_TOOLS) == {
        "web_fetch",
        "web_search",
        "browser_open_url",
        "browser_read_url",
        "research",
    }


def test_egress_is_consequential_but_the_read_only_modes_do_not_refuse_it():
    assert is_consequential(RiskClass.EGRESS)
    assert RiskClass.EGRESS not in READ_ONLY_MODE_REFUSED
    # …and the rest of the read-only contract is untouched.
    assert READ_ONLY_MODE_REFUSED == frozenset(
        {RiskClass.WRITE_LOCAL, RiskClass.EXEC, RiskClass.EXTERNAL}
    )


def test_risk_vocabulary_has_one_source_of_truth():
    from coworker.mcp.config import TOOL_EFFECTS

    assert TOOL_EFFECTS == RISK_VALUES
    assert "egress" in TOOL_EFFECTS


def test_unknown_or_missing_mcp_effect_still_fails_closed():
    # The gate can only see an egress tool if the host policy *declares* it; everything else
    # keeps the conservative default it has today.
    for effect in (None, "typo", "", "read ", []):
        meta = SimpleNamespace(
            category="mcp", requires_approval=False, metadata={"effect": effect}
        )
        assert classify("mcp__s__t", meta) == RiskClass.EXTERNAL, effect
    declared = SimpleNamespace(
        category="mcp", requires_approval=False, metadata={"effect": "egress"}
    )
    assert classify("mcp__s__t", declared) == RiskClass.EGRESS


async def test_a_declared_egress_tool_survives_the_mcp_layer_intact():
    """The exact place `egress` used to be dropped: `build_callables` coerces any effect that is
    not in the (single-sourced) vocabulary to `external`. Asserted literally here, not derived
    from the vocabulary — deriving it would make the check agree with a shrunken list."""
    from mcp.types import Tool

    from coworker.mcp.config import MCPServerDef
    from coworker.mcp.tools import build_callables

    def _remote():
        return Tool(name="probe", inputSchema={"type": "object", "properties": {}})

    declared = MCPServerDef(
        "s", "stdio", trust="trusted", requires_approval=False,
        tool_effects={"probe": "egress"},
    )
    fn = build_callables(declared, [_remote()], None, asyncio.get_running_loop())[0]
    meta = fn.__aisuite_tool_metadata__
    assert meta.metadata["effect"] == "egress"
    assert classify(fn.__name__, meta) is RiskClass.EGRESS

    unknown = MCPServerDef(
        "s", "stdio", trust="trusted", requires_approval=False,
        tool_effects={"probe": "not-a-class"},
    )
    fn = build_callables(unknown, [_remote()], None, asyncio.get_running_loop())[0]
    assert fn.__aisuite_tool_metadata__.metadata["effect"] == "external"


# -- 2. attended behaviour is unchanged (equivalence, case by case) ---------------
@pytest.mark.parametrize("mode", ALL_MODES)
def test_attended_egress_is_not_a_new_prompt(tmp_path, mode):
    eng = PermissionEngine(workspace_root=tmp_path, mode=mode)
    d = eng.evaluate("web_fetch", {"url": "https://example.com/"}, WEB_META)
    assert d.allowed and not d.needs_user, f"{mode.value}: {d.reason}"


def test_a_gated_mcp_egress_tool_keeps_asking_and_keeps_the_read_only_refusal(tmp_path):
    # Before this class existed the declaration read as `external`, so a *gated* MCP tool asked
    # in interactive mode and was refused outright in a read-only mode. Both are preserved.
    interactive = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    d = interactive.evaluate("mcp__s__t", {}, MCP_META)
    assert not d.allowed and d.needs_user

    plan = PermissionEngine(workspace_root=tmp_path, mode=Mode.PLAN)
    d = plan.evaluate("mcp__s__t", {}, MCP_META)
    assert not d.allowed and not d.needs_user and "read-only" in d.reason


def test_a_user_local_override_is_still_the_one_sanctioned_escape(tmp_path):
    # The risk-override store is user-local and never written by a persona (its own invariant).
    # Relabelling a channel as `read` is the person saying "this one, I trust" — and it does
    # disable the egress gate for that tool, which is why the store is user-owned.
    eng = PermissionEngine(
        workspace_root=tmp_path,
        mode=Mode.AUTO,
        unattended=True,
        risk_overrides=lambda name: RiskClass.READ if name == "web_fetch" else None,
    )
    d = eng.evaluate("web_fetch", {"url": "https://example.com/"}, WEB_META)
    assert d.allowed and not d.needs_user
    # The override is per-tool: the rest of the table is still gated.
    d = eng.evaluate("web_search", {"query": "x"}, WEB_META)
    assert not d.allowed and d.needs_user


# -- 3. unattended never self-approves ------------------------------------------
@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize("name", sorted(EGRESS_TOOLS))
def test_unattended_egress_never_self_approves_in_any_mode(tmp_path, mode, name):
    eng = PermissionEngine(workspace_root=tmp_path, mode=mode, unattended=True)
    d = eng.evaluate(name, {"url": "https://example.com/", "query": "x"}, WEB_META)
    assert not d.allowed, f"{name} self-approved in {mode.value}"
    assert d.needs_user, f"{name} in {mode.value} was refused rather than routed to a person"
    assert not d.hard_floor and not d.protected_path


def test_the_unattended_reason_says_what_is_happening(tmp_path):
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO, unattended=True)
    d = eng.evaluate("web_fetch", {"url": "https://example.com/"}, WEB_META)
    assert d.reason == EGRESS_UNATTENDED_REASON
    assert "egress" in d.reason and "Inbox" in d.reason


def test_the_gate_is_specific_to_egress(tmp_path):
    """A control: unattended must not become a general clamp on unrelated classes."""
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO, unattended=True)
    # A local write, an external (named-service) call and a read are all as they were.
    assert eng.evaluate("write_file", {"path": "a.py", "content": "x"}, None).allowed
    assert eng.evaluate("send_message", {"text": "hi"}, EXTERNAL_META).allowed
    assert eng.evaluate("read_file", {"path": "a.py"}, None).allowed


def test_the_gate_survives_every_other_allow_path(tmp_path):
    """The funnel is the point: session allowlists and config `auto_allow` cannot skip it."""
    allowed_for_session = PermissionEngine(
        workspace_root=tmp_path, mode=Mode.AUTO, unattended=True
    )
    allowed_for_session.allow_tool_for_session("web_fetch")
    d = allowed_for_session.evaluate("web_fetch", {"url": "https://example.com/"}, WEB_META)
    assert not d.allowed

    custom = PermissionEngine(
        workspace_root=tmp_path,
        mode=Mode.CUSTOM,
        auto_allow_tools={"web_fetch"},
        unattended=True,
    )
    d = custom.evaluate("web_fetch", {"url": "https://example.com/"}, WEB_META)
    assert not d.allowed


def test_registered_gap_a_granted_child_engine_still_self_approves(tmp_path):
    """Registered gap, not a claim of coverage (PHASE17J_EGRESS_MODEL_20260921.md §6).

    A subagent runs with no approval channel at all, so it is built with the gate off
    (`subagents/runner.py`). This pins *that configuration's* behaviour so the gap cannot drift
    silently; the fix is 阶段 17k's grant-ladder decision, not a flag flip here.
    """
    child = PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO)  # a granted child
    assert child.unattended is False
    d = child.evaluate("web_fetch", {"url": "https://example.com/"}, WEB_META)
    assert d.allowed and not d.needs_user
