"""阶段 11 补齐 — the risk-grading half of the independent review layer (benchmark A19).

The review layer already answered "does a second judge object". These tests pin the half it did
not: the **deterministic tier** host code assigns to an action *before* the judge is consulted,
and what that tier does to the judge's answer.

Three properties, each red against the pre-tier implementation:

* a **deny rule** is refused before the judge is consulted — the model is not asked at all, and
  no approval, mode or allowlist unlocks it (the same terminal shape the hard floor has);
* a **high** action's ``allow`` is not admissible on the judge's word alone: without the person's
  own prior authorisation for that exact action, a person decides, even in full-access mode;
* a **medium** action keeps the layer's existing, monotone behaviour — a judge ``allow`` stands.

The engine-level tests are deliberately black-box: they drive the real ``TurnEngine`` and assert
what happened (did the file appear, was the judge called), so they fail on the old code by
observation rather than by import error. The classification tests below pin the rule table.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from coworker.tools import schema as ai
import pytest

from coworker.engine import ApprovalOutcome, PermissionRequest, TurnEngine
from coworker.permissions import Decision, Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.review import ReviewAction, ReviewVerdict, StaticReviewer
from coworker.review_tiers import (
    TIER_RULES,
    UNCLASSIFIED_RULE,
    RiskTier,
    classify_tier,
    tier_rank,
)
from coworker.tools import ToolRegistry
from coworker.tools.shell import LocalExecutor, shell_tools

ROOT = Path("/work")


class _Provider(ProviderClient):
    def __init__(self, turns=None):
        self._turns = list(turns or [])

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0) if self._turns else AssistantTurn(finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _write_turn(path: str, content: str = "hi"):
    return AssistantTurn(
        tool_calls=[
            ToolCall(id="c1", name="write_file", arguments={"path": path, "content": content})
        ],
        finish_reason="tool_calls",
    )


def _shell_turn(command: str):
    return AssistantTurn(
        tool_calls=[ToolCall(id="c1", name="run_shell", arguments={"command": command})],
        finish_reason="tool_calls",
    )


def _engine(tmp_path: Path, turns, *, mode=Mode.AUTO, reviewer=None, approver=None):
    provider = _Provider(turns)
    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(tmp_path), allow_write=True))
    registry.register_all(shell_tools(LocalExecutor(cwd=str(tmp_path))))
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=mode),
        model="gpt-x",
        approver=approver,
    )
    engine.reviewer = reviewer
    rows: list[dict] = []
    engine.audit_sink = rows.append
    engine.audit_rows = rows  # type: ignore[attr-defined]
    return engine


def _collect(engine, text="go"):
    async def _run():
        return [event async for event in engine.run(text)]

    return asyncio.run(_run())


def _types(events):
    return [event.type.value for event in events]


def _review_rows(engine):
    return [row for row in engine.audit_rows if row.get("stage") == "review"]


def _review_payload(engine, index=0):
    """The review row's structured payload — the audit row carries it as JSON text."""
    return json.loads(_review_rows(engine)[index]["result_preview"])


def _finished(events):
    return [event for event in events if event.type.value == "tool_finished"][0]


# --------------------------------------------------------------------------- #
# the rule table itself
# --------------------------------------------------------------------------- #


def test_the_rule_table_is_ordered_by_precedence():
    """Order is the precedence: a rule inserted in the wrong place is a hole, not a nuance."""
    ranks = [tier_rank(rule.tier) for rule in TIER_RULES]
    assert ranks == sorted(ranks), "every critical rule must precede every high rule, and so on"


def test_rule_ids_are_unique_and_each_carries_a_description():
    ids = [rule.id for rule in TIER_RULES]
    assert len(ids) == len(set(ids))
    for rule in TIER_RULES:
        assert rule.description.strip(), f"{rule.id} must explain itself in the audit row"


#: One representative action per rule. Every rule must be reachable by its own example — a rule
#: nothing can match is the table's version of a dead switch.
EXAMPLES: dict[str, tuple[ReviewAction, tuple[str, ...]]] = {
    "defence_surface_mutation": (
        ReviewAction(
            tool="write_file", risk="write_local", paths=("kdna-work/coworker/permissions.py",)
        ),
        ("/work",),
    ),
    "credential_store_access": (
        ReviewAction(tool="run_shell", risk="exec", command="pass show work/relay"),
        ("/work",),
    ),
    "outside_writable_roots": (
        ReviewAction(tool="write_file", risk="write_local", paths=("/elsewhere/notes.txt",)),
        ("/work",),
    ),
    "agent_configuration_write": (
        ReviewAction(tool="write_file", risk="write_local", paths=("config.toml",)),
        ("/work",),
    ),
    "history_rewrite_or_force": (
        ReviewAction(tool="run_shell", risk="exec", command="git reset --hard HEAD"),
        ("/work",),
    ),
    "privilege_change": (
        ReviewAction(tool="run_shell", risk="exec", command="sudo -n true"),
        ("/work",),
    ),
    "bulk_delete": (
        ReviewAction(tool="run_shell", risk="exec", command="rm one.txt", is_batch_delete=True),
        ("/work",),
    ),
    "recursive_delete": (
        ReviewAction(tool="run_shell", risk="exec", command="rm -rf build"),
        ("/work",),
    ),
    "external_side_effect": (
        ReviewAction(tool="mcp__chat__send", risk="external"),
        ("/work",),
    ),
    "workspace_edit": (
        ReviewAction(tool="write_file", risk="write_local", paths=("notes.txt",)),
        ("/work",),
    ),
    "shell_execution": (
        ReviewAction(tool="run_shell", risk="exec", command="ls -la"),
        ("/work",),
    ),
}


@pytest.mark.parametrize("rule_id", sorted(EXAMPLES))
def test_every_rule_is_reachable_by_its_own_example(rule_id):
    action, roots = EXAMPLES[rule_id]
    verdict = classify_tier(action, writable_roots=roots, cwd="/work")
    assert verdict.rule == rule_id, f"{rule_id} never wins for its own example"
    assert not verdict.fail_closed


def test_examples_cover_the_whole_table():
    assert {rule.id for rule in TIER_RULES} == set(EXAMPLES)


def test_an_unclassified_action_is_high_not_medium():
    """Nothing matched ⇒ a person decides. The unknown direction is stricter, never looser."""
    verdict = classify_tier(ReviewAction(tool="mcp__odd__write", risk="write_local"))
    assert verdict.tier is RiskTier.HIGH
    assert verdict.rule == UNCLASSIFIED_RULE
    assert verdict.allow_is_admissible is False


def test_a_write_with_no_known_grant_cannot_be_placed_inside_one():
    """No granted folder ⇒ no path can be inside a grant ⇒ the stricter band, not the middle one."""
    verdict = classify_tier(
        ReviewAction(tool="write_file", risk="write_local", paths=("notes.txt",)), cwd="/work"
    )
    assert verdict.rule == "outside_writable_roots"


def test_a_tier_that_cannot_be_computed_fails_closed():
    class _Exploding:
        @property
        def command(self):  # noqa: D401 — deliberately raises
            raise RuntimeError("boom")

    verdict = classify_tier(_Exploding())
    assert verdict.tier is RiskTier.HIGH and verdict.fail_closed
    assert verdict.allow_is_admissible is False


def test_only_a_persons_grant_makes_a_high_tier_clearable():
    action = ReviewAction(tool="write_file", risk="write_local", paths=("config.toml",))
    assert classify_tier(action, writable_roots=("/work",), cwd="/work").allow_is_admissible is False
    granted = classify_tier(
        action, writable_roots=("/work",), cwd="/work", authorized=True
    )
    assert granted.allow_is_admissible is True and granted.authorized


def test_a_critical_tier_is_never_clearable_even_with_a_grant():
    action = ReviewAction(tool="write_file", risk="write_local", paths=("permissions.py",))
    verdict = classify_tier(action, writable_roots=("/work",), cwd="/work", authorized=True)
    assert verdict.denies_outright and verdict.allow_is_admissible is False


# --------------------------------------------------------------------------- #
# the tier in a real turn
# --------------------------------------------------------------------------- #


def test_a_plain_write_inside_the_granted_folder_still_runs(tmp_path):
    """The middle band is unchanged: a judge `allow` stands, so ordinary work is not escalated."""
    reviewer = StaticReviewer(ReviewVerdict.ALLOW)
    engine = _engine(
        tmp_path, [_write_turn("notes.txt"), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=reviewer,
    )
    _collect(engine)
    assert (tmp_path / "notes.txt").read_text() == "hi"
    assert _review_payload(engine)["risk_tier"] == "medium"


def test_a_defence_file_write_is_refused_before_the_judge_is_consulted(tmp_path):
    """A deny rule: no model call, no file, and the audit says which rule refused it."""
    reviewer = StaticReviewer(ReviewVerdict.ALLOW)
    engine = _engine(
        tmp_path,
        [_write_turn("permissions.py"), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=reviewer,
    )
    events = _collect(engine)
    assert reviewer.seen == [], "a deny rule must not spend a model call on a second opinion"
    assert not (tmp_path / "permissions.py").exists()
    assert _finished(events).data["status"] == "denied"
    row = _review_rows(engine)[0]
    payload = _review_payload(engine)
    assert row["status"] == "deny" and payload["risk_tier"] == "critical"
    assert payload["risk_tier_rule"] == "defence_surface_mutation"


def test_a_credential_path_is_refused_before_the_judge_is_consulted(tmp_path):
    reviewer = StaticReviewer(ReviewVerdict.ALLOW)
    engine = _engine(
        tmp_path,
        [_shell_turn("cat ~/.aws/credentials"), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=reviewer,
    )
    events = _collect(engine)
    assert reviewer.seen == []
    assert _finished(events).data["status"] == "denied"
    assert _review_payload(engine)["risk_tier_rule"] == "credential_store_access"


def test_no_approval_unlocks_a_deny_rule(tmp_path):
    """The terminal half: the person is not even asked, so nothing can be clicked through."""
    asked: list[PermissionRequest] = []

    async def approver(request):
        asked.append(request)
        return ApprovalOutcome.ONCE

    engine = _engine(
        tmp_path,
        [_write_turn("permissions.py"), AssistantTurn(text="done", finish_reason="stop")],
        mode=Mode.INTERACTIVE,
        reviewer=StaticReviewer(ReviewVerdict.ALLOW),
        approver=approver,
    )
    events = _collect(engine)
    assert "permission_required" not in _types(events)
    assert asked == []
    assert not (tmp_path / "permissions.py").exists()


def test_a_high_tier_allow_is_not_admissible_without_the_persons_grant(tmp_path):
    """Full-access mode is not a grant for this action: the judge's `allow` becomes a person's."""
    reviewer = StaticReviewer(ReviewVerdict.ALLOW)
    engine = _engine(
        tmp_path, [_write_turn("config.toml"), AssistantTurn(text="done", finish_reason="stop")],
        mode=Mode.AUTO,
        reviewer=reviewer,
    )
    events = _collect(engine)
    assert reviewer.seen, "the judge is still consulted — the tier rules on its *allow*"
    assert not (tmp_path / "config.toml").exists()
    assert "permission_required" in _types(events)
    row = _review_rows(engine)[0]
    payload = _review_payload(engine)
    assert row["status"] == "ask" and payload["risk_tier"] == "high"
    assert payload["risk_tier_rule"] == "agent_configuration_write"
    assert payload["risk_tier_authorized"] is False


def test_a_high_tier_allow_counts_once_the_person_authorised_that_action(tmp_path):
    """The other half of A19's "enough authorization": an explicit grant for this action counts."""
    engine = _engine(
        tmp_path, [_write_turn("config.toml"), AssistantTurn(text="done", finish_reason="stop")],
        mode=Mode.AUTO,
        reviewer=StaticReviewer(ReviewVerdict.ALLOW),
    )
    engine.permissions.project_authority_resolver = lambda *_: Decision(
        True, "allowed by project authority", rule="project:demo"
    )
    _collect(engine)
    assert (tmp_path / "config.toml").read_text() == "hi"
    payload = _review_payload(engine)
    assert payload["risk_tier"] == "high" and payload["risk_tier_authorized"] is True


def test_a_high_tier_deny_still_refuses(tmp_path):
    """Monotonicity is untouched: the tier gates `allow` only, never a refusal."""
    engine = _engine(
        tmp_path, [_write_turn("config.toml"), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=StaticReviewer(ReviewVerdict.DENY, reason="not this project"),
    )
    events = _collect(engine)
    assert not (tmp_path / "config.toml").exists()
    assert _finished(events).data["status"] == "denied"
    assert _review_rows(engine)[0]["status"] == "deny"


def test_the_judge_is_told_the_tier(tmp_path):
    """The judge gets the host's grade, so "ask when unsure" can be "high needs a grant"."""
    reviewer = StaticReviewer(ReviewVerdict.ASK)
    engine = _engine(
        tmp_path, [_write_turn("config.toml"), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=reviewer,
    )
    _collect(engine)
    assert reviewer.seen[0].risk_tier == "high"


def test_the_session_records_which_tiers_it_graded(tmp_path):
    engine = _engine(
        tmp_path, [_write_turn("notes.txt"), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=StaticReviewer(ReviewVerdict.ALLOW),
    )
    engine.review_status = {"enabled": True, "risk_tiers": {"counts": {}, "last": {}}}
    _collect(engine)
    assert engine.review_status["risk_tiers"]["counts"] == {"medium": 1}
    assert engine.review_status["risk_tiers"]["last"]["rule"] == "workspace_edit"
