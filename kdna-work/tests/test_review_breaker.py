"""阶段 15B · 交付 2a：评审层的**连续拒绝断路器**（上游 §3 B7 的前半）。

不变式（三条，都是本文件直接断言的）：

1. **到数就暂停自动评审**：连续 `REVIEW_BREAKER_DENIAL_LIMIT` 次 `deny` 之后，评审者**不再被
   调用**，决定权交还给人；
2. **暂停只收紧、不可能放宽**：暂停期间每个可评审动作都是 `ask`（人决定），**永远不是 allow** ——
   即使用一个"只会说 allow"的评审者，暂停态也不会放行；
3. **可见 + 可恢复**：暂停/恢复各写一行审计（`stage="review_breaker"`）、状态面
   `engine.review_status["breaker"]` 同步；恢复条件 = **人对被升级的那个动作做了决定**
   （`note_human_decision_on_review`），之后计数器归零、自动评审回来。
"""

from __future__ import annotations

import asyncio
import json

from coworker.tools import schema as ai
import pytest

from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.review import (
    REVIEW_BREAKER_DENIAL_LIMIT,
    ReviewerBreaker,
    ReviewVerdict,
    StaticReviewer,
)
from coworker.tools import ToolRegistry
from coworker.tools.shell import LocalExecutor, shell_tools


class _Provider(ProviderClient):
    """Queued session turns (the reviewer is a separate, scripted object)."""

    def __init__(self, turns=None):
        self._turns = list(turns or [])

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0) if self._turns else AssistantTurn(text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _write_turn(index: int = 1) -> AssistantTurn:
    """One consequential call per turn — `run_shell` (exec risk, always reviewed)."""
    return AssistantTurn(
        tool_calls=[
            ToolCall(id=f"c{index}", name="run_shell", arguments={"command": f"echo probe-{index}"})
        ],
        finish_reason="tool_calls",
    )


def _queue(actions: int) -> list[AssistantTurn]:
    """`actions` turns, each = one tool call then a stop, so one `run()` review one action."""
    out: list[AssistantTurn] = []
    for i in range(actions):
        out.append(_write_turn(index=i + 1))
        out.append(AssistantTurn(text=f"done {i + 1}", finish_reason="stop"))
    return out


def _engine(tmp_path, turns, *, reviewer, approver=None):
    registry = ToolRegistry()
    registry.register_all(ai.toolkits.files(root=str(tmp_path), allow_write=True))
    registry.register_all(shell_tools(LocalExecutor(cwd=str(tmp_path))))
    engine = TurnEngine(
        provider=_Provider(turns),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="gpt-x",
        approver=approver,
    )
    engine.reviewer = reviewer
    rows: list[dict] = []
    engine.audit_sink = rows.append
    engine.audit_rows = rows  # type: ignore[attr-defined]
    engine.audit_context = {"session_id": "s1", "agent": "cowork", "workspace": str(tmp_path)}
    return engine


def _run(engine, text: str = "go"):
    async def _drive():
        return [event async for event in engine.run(text)]

    return asyncio.run(_drive())


def _types(events):
    return [event.type.value for event in events]


def _breaker_rows(engine):
    return [r for r in engine.audit_rows if r.get("stage") == "review_breaker"]


def _review_rows(engine):
    return [r for r in engine.audit_rows if r.get("stage") == "review"]


# --------------------------------------------------------------------------- #
# the state machine itself (pure, no engine)
# --------------------------------------------------------------------------- #


def test_the_breaker_trips_on_exactly_the_limit():
    breaker = ReviewerBreaker()
    for _ in range(REVIEW_BREAKER_DENIAL_LIMIT - 1):
        assert breaker.record(ReviewVerdict.DENY) is False
        assert breaker.paused is False
    assert breaker.record(ReviewVerdict.DENY) is True
    assert breaker.paused is True
    assert str(REVIEW_BREAKER_DENIAL_LIMIT) in breaker.reason
    assert breaker.snapshot()["paused"] is True


def test_an_allow_resets_the_counter():
    breaker = ReviewerBreaker()
    for _ in range(REVIEW_BREAKER_DENIAL_LIMIT - 1):
        breaker.record(ReviewVerdict.DENY)
    breaker.record(ReviewVerdict.ALLOW)
    assert breaker.consecutive_denials == 0
    for _ in range(REVIEW_BREAKER_DENIAL_LIMIT - 1):
        assert breaker.record(ReviewVerdict.DENY) is False
    assert breaker.paused is False


def test_ask_also_resets_the_counter():
    """`ask` means the reviewer did its job — the breaker is about *refusals*, not caution."""
    breaker = ReviewerBreaker()
    breaker.record(ReviewVerdict.DENY)
    breaker.record(ReviewVerdict.ASK)
    assert breaker.consecutive_denials == 0


def test_human_decision_lifts_the_pause():
    breaker = ReviewerBreaker()
    for _ in range(REVIEW_BREAKER_DENIAL_LIMIT):
        breaker.record(ReviewVerdict.DENY)
    assert breaker.paused is True
    assert breaker.human_decision() is True
    assert breaker.paused is False and breaker.reason == ""
    assert breaker.human_decision() is False, "no second resume to report"


# --------------------------------------------------------------------------- #
# the engine: paused ⇒ reviewer not consulted, action goes to a person
# --------------------------------------------------------------------------- #


def test_after_the_limit_the_reviewer_is_not_consulted_and_the_action_goes_to_a_person(tmp_path):
    """The load-bearing case: N consecutive refusals, then no more model calls — a human decides."""
    from coworker.engine import PermissionRequest

    calls: list[PermissionRequest] = []

    async def approver(request):
        calls.append(request)
        return ApprovalOutcome.ONCE

    reviewer = StaticReviewer(ReviewVerdict.DENY, reason="outside the request")
    engine = _engine(tmp_path, _queue(REVIEW_BREAKER_DENIAL_LIMIT + 1), reviewer=reviewer, approver=approver)

    for i in range(REVIEW_BREAKER_DENIAL_LIMIT):
        _run(engine, f"turn {i + 1}")
    assert len(reviewer.seen) == REVIEW_BREAKER_DENIAL_LIMIT
    breaker_rows = _breaker_rows(engine)
    assert [r["status"] for r in breaker_rows] == ["paused"], breaker_rows
    assert str(REVIEW_BREAKER_DENIAL_LIMIT) in breaker_rows[0]["reason"]

    seen_before = len(reviewer.seen)
    events = _run(engine, "the action after the breaker tripped")
    assert len(reviewer.seen) == seen_before, "a paused reviewer must not be asked again"
    assert "permission_required" in _types(events), "the action must go to a person"
    assert calls, "the human's approver must be consulted"
    row = _review_rows(engine)[-1]
    assert row["status"] == "ask"
    assert "paused" in row["reason"] and str(REVIEW_BREAKER_DENIAL_LIMIT) in row["reason"]
    # …and answering that card is the documented resume condition.
    assert [r["status"] for r in _breaker_rows(engine)] == ["paused", "resumed"]


def test_a_paused_reviewer_can_never_allow(tmp_path):
    """Even an allow-only reviewer cannot get an action through while the breaker is down."""
    from coworker.engine import PermissionRequest

    async def approver(request):
        return ApprovalOutcome.DENY

    reviewer = StaticReviewer(ReviewVerdict.ALLOW, reason="looks fine")
    engine = _engine(tmp_path, _queue(1), reviewer=reviewer, approver=approver)
    breaker = engine._review_breaker_state()
    for _ in range(REVIEW_BREAKER_DENIAL_LIMIT):
        breaker.record(ReviewVerdict.DENY)
    assert breaker.paused is True

    _run(engine, "while paused")
    assert reviewer.seen == [], "the paused path must not consult the reviewer"
    row = _review_rows(engine)[-1]
    assert row["status"] == "ask", row
    assert "paused" in row["reason"]
    assert "allow" not in row["result_preview"] or '"verdict": "ask"' in row["result_preview"]


def test_the_pause_is_visible_in_the_status_payload(tmp_path):
    reviewer = StaticReviewer(ReviewVerdict.DENY)
    engine = _engine(tmp_path, _queue(REVIEW_BREAKER_DENIAL_LIMIT), reviewer=reviewer)
    engine.review_status = {"enabled": True, "reviewer": {"kind": "static"}}
    for i in range(REVIEW_BREAKER_DENIAL_LIMIT):
        _run(engine, f"turn {i + 1}")
    assert engine.review_status["breaker"]["paused"] is True
    payload = engine.record_review_layer()
    assert payload["breaker"]["paused"] is True
    layer_rows = [r for r in engine.audit_rows if r.get("stage") == "review_layer"]
    assert layer_rows and '"paused": true' in layer_rows[-1]["result_preview"]


def test_a_human_decision_resumes_auto_review(tmp_path):
    from coworker.engine import PermissionRequest

    calls: list[PermissionRequest] = []

    async def approver(request):
        calls.append(request)
        return ApprovalOutcome.ONCE

    reviewer = StaticReviewer(ReviewVerdict.DENY)
    engine = _engine(tmp_path, _queue(REVIEW_BREAKER_DENIAL_LIMIT + 2), reviewer=reviewer, approver=approver)
    for i in range(REVIEW_BREAKER_DENIAL_LIMIT):
        _run(engine, f"turn {i + 1}")
    assert engine._review_breaker_state().paused is True

    # The escalated action: the human answers it → the documented resume condition.
    _run(engine, "escalated to a person")
    assert calls, "the person must have been asked"
    statuses = [r["status"] for r in _breaker_rows(engine)]
    assert "resumed" in statuses, statuses
    assert engine._review_breaker_state().paused is False
    assert engine.review_status["breaker"]["paused"] is False

    seen_before = len(reviewer.seen)
    _run(engine, "after the human answered")
    assert len(reviewer.seen) == seen_before + 1, "auto-review must be back on"


def test_the_breaker_reason_reaches_the_audit_trail_and_the_escalated_row(tmp_path):
    reviewer = StaticReviewer(ReviewVerdict.DENY)
    engine = _engine(tmp_path, _queue(REVIEW_BREAKER_DENIAL_LIMIT), reviewer=reviewer)

    async def noop(request):
        return ApprovalOutcome.DENY

    engine.approver = noop
    for i in range(REVIEW_BREAKER_DENIAL_LIMIT):
        _run(engine, f"turn {i + 1}")
    rows = _breaker_rows(engine)
    assert rows and rows[0]["status"] == "paused"
    payload = json.loads(rows[0]["result_preview"])
    assert payload["paused"] is True and payload["limit"] == REVIEW_BREAKER_DENIAL_LIMIT
    assert payload["consecutive_denials"] >= REVIEW_BREAKER_DENIAL_LIMIT
