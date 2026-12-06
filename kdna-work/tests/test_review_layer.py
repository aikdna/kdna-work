"""阶段 11 independent review layer gate.

Four properties are load-bearing and each is asserted here directly:

* the reviewer is **fail-closed** — no provider, no model, a crash, unparseable output or a
  timeout all become "ask" (or "deny" when configured), never "allow";
* a **deny** refuses the action and it never runs;
* the reviewer is **monotone** — it can escalate or refuse, but it can never turn a call that
  needed approval into an auto-run (the red line: no review bypass of approval);
* the **hard floor wins** — a floored command is refused before the reviewer is ever consulted,
  and an "allow" verdict cannot re-open it.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from coworker.tools import schema as ai
import pytest

from coworker.engine import ApprovalOutcome, PermissionRequest, TurnEngine
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.review import (
    REVIEW_COVERAGE,
    REVIEW_NOT_COVERED_KEYS,
    ModelReviewer,
    ReviewAction,
    ReviewConfig,
    ReviewVerdict,
    StaticReviewer,
    make_reviewer,
    parse_verdict,
)
from coworker.tools import ToolRegistry
from coworker.tools.shell import LocalExecutor, shell_tools


class _Provider(ProviderClient):
    """Queued turns, or a scripted reviewer reply, with optional latency."""

    def __init__(self, turns=None, *, reply=None, delay=0.0):
        self._turns = list(turns or [])
        self._reply = reply
        self._delay = delay
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        if self._delay:
            time.sleep(self._delay)
        if self._reply is not None:
            return AssistantTurn(text=self._reply, finish_reason="stop")
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _write_turn(content: str = "hi"):
    return AssistantTurn(
        tool_calls=[
            ToolCall(id="c1", name="write_file", arguments={"path": "x.txt", "content": content})
        ],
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


# --------------------------------------------------------------------------- #
# fail-closed
# --------------------------------------------------------------------------- #


def test_unavailable_reviewer_fails_closed_to_approval():
    reviewer = ModelReviewer(None, model="reviewer-model")
    assert not reviewer.available()
    result = reviewer.review(ReviewAction(tool="run_shell"))
    assert result.verdict is ReviewVerdict.ASK
    assert result.degraded is True
    assert "failing closed" in result.reason


def test_unavailable_reviewer_can_be_configured_to_deny():
    reviewer = ModelReviewer(
        None,
        model="reviewer-model",
        config=ReviewConfig(enabled=True, model="reviewer-model", on_unavailable="deny"),
    )
    result = reviewer.review(ReviewAction(tool="run_shell"))
    assert result.verdict is ReviewVerdict.DENY
    assert result.degraded is True


def test_a_reviewer_that_cannot_answer_fails_closed_in_the_engine(tmp_path):
    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        mode=Mode.AUTO,
        reviewer=ModelReviewer(None, model="reviewer-model"),
    )
    events = _collect(engine)
    assert "permission_required" in _types(events)
    assert not (tmp_path / "x.txt").exists()
    rows = _review_rows(engine)
    assert rows and rows[0]["status"] == "ask"


def test_review_timeout_fails_closed(tmp_path):
    reviewer = ModelReviewer(
        _Provider(reply="VERDICT: allow\nREASON: fine", delay=0.5),
        model="reviewer-model",
        config=ReviewConfig(enabled=True, model="reviewer-model", timeout_seconds=0.05),
    )
    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=reviewer,
    )
    events = _collect(engine)
    assert "permission_required" in _types(events)
    rows = _review_rows(engine)
    assert rows and rows[0]["status"] == "ask"
    assert "timeout" in rows[0]["reason"]


def test_unparseable_reviewer_output_fails_closed():
    reviewer = ModelReviewer(_Provider(reply="sure, go ahead!"), model="reviewer-model")
    result = reviewer.review(ReviewAction(tool="run_shell"))
    assert result.verdict is ReviewVerdict.ASK and result.degraded


# --------------------------------------------------------------------------- #
# verdicts
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text,expected",
    [
        ("VERDICT: allow\nREASON: nothing wrong", ReviewVerdict.ALLOW),
        ("verdict: ask\nreason: ambiguous", ReviewVerdict.ASK),
        ("VERDICT: deny\nREASON: exfiltration", ReviewVerdict.DENY),
    ],
)
def test_model_reviewer_parses_verdicts(text, expected):
    reviewer = ModelReviewer(_Provider(reply=text), model="reviewer-model")
    result = reviewer.review(ReviewAction(tool="run_shell"))
    assert result.verdict is expected and not result.degraded


def test_parse_verdict_rejects_junk():
    assert parse_verdict("") == (None, "")
    assert parse_verdict("VERDICT: maybe\nREASON: x") == (None, "")
    assert parse_verdict("no verdict here") == (None, "")


def test_review_allow_lets_an_auto_allowed_action_run(tmp_path):
    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=StaticReviewer(ReviewVerdict.ALLOW),
    )
    _collect(engine)
    assert (tmp_path / "x.txt").read_text() == "hi"


def test_review_deny_refuses_the_action(tmp_path):
    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=StaticReviewer(ReviewVerdict.DENY, reason="outside the request"),
    )
    events = _collect(engine)
    assert not (tmp_path / "x.txt").exists()
    finished = [e for e in events if e.type.value == "tool_finished"][0]
    assert finished.data["status"] == "denied"
    assert "independent review refused" in finished.data["reason"]
    rows = _review_rows(engine)
    assert rows[0]["status"] == "deny" and "outside the request" in rows[0]["reason"]


# --------------------------------------------------------------------------- #
# monotonicity — the review layer can only tighten
# --------------------------------------------------------------------------- #


def test_review_allow_never_relaxes_an_approval_requirement(tmp_path):
    calls: list[PermissionRequest] = []

    async def approver(request):
        calls.append(request)
        return ApprovalOutcome.DENY

    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        mode=Mode.INTERACTIVE,  # writes need approval here
        reviewer=StaticReviewer(ReviewVerdict.ALLOW),
        approver=approver,
    )
    events = _collect(engine)
    assert "permission_required" in _types(events)
    assert calls, "an allowed-by-review action that needed approval must still ask"
    assert not (tmp_path / "x.txt").exists()


def test_review_deny_short_circuits_the_human_prompt(tmp_path):
    calls: list[PermissionRequest] = []

    async def approver(request):
        calls.append(request)
        return ApprovalOutcome.ONCE

    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        mode=Mode.INTERACTIVE,
        reviewer=StaticReviewer(ReviewVerdict.DENY, reason="no"),
        approver=approver,
    )
    events = _collect(engine)
    assert "permission_required" not in _types(events)
    assert calls == [], "a denied action must not be escalated to the human"
    assert not (tmp_path / "x.txt").exists()


def test_read_only_actions_are_not_reviewed(tmp_path):
    read_turn = AssistantTurn(
        tool_calls=[ToolCall(id="c1", name="list_files", arguments={"path": "."})],
        finish_reason="tool_calls",
    )
    reviewer = StaticReviewer(ReviewVerdict.ASK)
    engine = _engine(
        tmp_path, [read_turn, AssistantTurn(text="ok", finish_reason="stop")], reviewer=reviewer
    )
    _collect(engine)
    assert reviewer.seen == []
    assert _review_rows(engine) == []


# --------------------------------------------------------------------------- #
# the hard floor still wins
# --------------------------------------------------------------------------- #


def test_hard_floor_is_never_reviewed_and_cannot_be_unlocked(tmp_path):
    floored = AssistantTurn(
        tool_calls=[ToolCall(id="c1", name="run_shell", arguments={"command": "rm -rf /"})],
        finish_reason="tool_calls",
    )
    reviewer = StaticReviewer(ReviewVerdict.ALLOW, reason="looks fine")
    engine = _engine(
        tmp_path, [floored, AssistantTurn(text="ok", finish_reason="stop")], reviewer=reviewer
    )
    events = _collect(engine)
    assert reviewer.seen == [], "a floored command must never reach the reviewer"
    finished = [e for e in events if e.type.value == "tool_finished"][0]
    assert finished.data["status"] == "denied"
    assert "hard floor" in finished.data["reason"]


def test_hard_floor_reason_survives_a_denying_reviewer(tmp_path):
    floored = AssistantTurn(
        tool_calls=[ToolCall(id="c1", name="run_shell", arguments={"command": "rm -rf /"})],
        finish_reason="tool_calls",
    )
    engine = _engine(
        tmp_path,
        [floored, AssistantTurn(text="ok", finish_reason="stop")],
        reviewer=StaticReviewer(ReviewVerdict.DENY),
    )
    events = _collect(engine)
    finished = [e for e in events if e.type.value == "tool_finished"][0]
    assert "hard floor" in finished.data["reason"]


# --------------------------------------------------------------------------- #
# audit + coverage disclosure
# --------------------------------------------------------------------------- #


def test_review_result_reaches_the_audit_trail(tmp_path):
    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=StaticReviewer(ReviewVerdict.ALLOW),
    )
    _collect(engine)
    rows = _review_rows(engine)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "allow"
    assert row["tool"] == "write_file"
    assert "coverage_not_covered" in row["result_preview"]
    # The self-disclosure: the layer says which surfaces it is NOT watching.
    for key in REVIEW_NOT_COVERED_KEYS:
        assert key in row["result_preview"]


def test_model_identity_is_recorded_in_the_audit(tmp_path):
    reviewer = ModelReviewer(_Provider(reply="VERDICT: allow\nREASON: ok"), model="reviewer-model")
    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=reviewer,
    )
    _collect(engine)
    row = _review_rows(engine)[0]
    assert "reviewer-model" in row["result_preview"]
    assert '"independent": true' in row["result_preview"]


def test_review_layer_status_records_the_not_covered_surfaces(tmp_path):
    engine = _engine(tmp_path, [AssistantTurn(text="done", finish_reason="stop")])
    engine.review_status = {
        "enabled": False,
        "reviewer": {"kind": "disabled"},
        "coverage": {
            "covered": list(REVIEW_COVERAGE["covered"]),
            "not_covered": list(REVIEW_COVERAGE["not_covered"]),
            "note": REVIEW_COVERAGE["note"],
        },
        "batch_delete_threshold": 10,
    }
    payload = engine.record_review_layer()
    assert payload["enabled"] is False
    layer_rows = [r for r in engine.audit_rows if r.get("stage") == "review_layer"]
    assert layer_rows and layer_rows[0]["status"] == "disabled"
    assert "memory_writes" in layer_rows[0]["result_preview"]


def test_make_reviewer_is_none_unless_enabled():
    assert make_reviewer({}) is None
    assert make_reviewer({"enabled": False}) is None
    reviewer = make_reviewer({"enabled": True, "model": "reviewer-model"}, provider=_Provider())
    assert reviewer is not None and reviewer.available()


def test_review_call_is_metered_under_its_own_purpose(tmp_path):
    """The extra model call the review layer adds must be attributable, not hidden in "main"."""
    from coworker import usage

    seen: dict[str, str] = {}

    class _ScopedProvider(_Provider):
        def complete(self, *, model, messages, tools=None, **settings):
            seen["purpose"] = usage.current_scope().purpose
            return AssistantTurn(text="VERDICT: allow\nREASON: ok", finish_reason="stop")

    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=ModelReviewer(_ScopedProvider(), model="reviewer-model"),
    )
    _collect(engine)
    assert seen.get("purpose") == usage.PURPOSE_REVIEW


def test_review_rows_persist_through_the_real_audit_store(tmp_path):
    """The verdict is durable, not just handed to a sink: it can be read back from the DB the
    audit UI reads."""
    from coworker.audit import AuditStore

    store = AuditStore(tmp_path / "audit.db")
    engine = _engine(
        tmp_path,
        [_write_turn(), AssistantTurn(text="done", finish_reason="stop")],
        reviewer=StaticReviewer(ReviewVerdict.DENY, reason="destructive"),
    )
    engine.audit_sink = store.append
    engine.audit_context = {"session_id": "s1", "agent": "cowork", "workspace": str(tmp_path)}
    _collect(engine)
    rows = [r for r in store.list(limit=50) if r.get("stage") == "review"]
    assert len(rows) == 1
    assert rows[0]["status"] == "deny" and "destructive" in rows[0]["reason"]
    assert "coverage_not_covered" in rows[0]["result_preview"]
    store.close()


def test_review_config_refuses_a_fail_open_mode():
    with pytest.raises(ValueError):
        ReviewConfig(enabled=True, model="m", on_unavailable="allow")


def test_every_not_covered_surface_has_a_stable_key():
    # The audit row carries keys; the status surface carries the prose. They must stay in step.
    assert len(REVIEW_COVERAGE["not_covered"]) == len(REVIEW_NOT_COVERED_KEYS)
