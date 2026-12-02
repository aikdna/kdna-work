"""C1 — goal-loop core unit tests: contract, state machine, continuation
discipline, decision audit, and the seventh-element steering surface.

The e2e (verify_goals.py) proves the full DRAFT→DONE dogfood over REST + tools;
these tests pin the machine's rules so a regression is caught at unit scope.
"""

from __future__ import annotations

import tempfile

import pytest

from coworker.goals.core import (
    CONTRACT_ELEMENTS,
    TRANSITIONS,
    GoalStore,
    validate_contract,
)


def _contract(**over) -> dict:
    base = {
        "desired_end_state": "a done thing",
        "verification_evidence": "a deterministic check passes",
        "inviolable_constraints": ["do no harm"],
        "allowed_scope": "only the target files",
        "iteration_strategy": "test first",
        "blocked_report": "report blockers",
    }
    base.update(over)
    return base


def _mk(store: GoalStore, budget=None) -> str:
    r = store.create("g", _contract(), budget=budget)
    assert r["ok"], r
    return r["goal"]["goal_id"]


def test_contract_has_eight_elements():
    assert len(CONTRACT_ELEMENTS) == 8
    assert CONTRACT_ELEMENTS[-2] == "steering_judgment"  # KDNA seventh
    assert CONTRACT_ELEMENTS[-1] == "non_goals"  # W10.4 eighth (over-development defense)


def test_contract_validation_requires_done_gate_elements():
    assert validate_contract(_contract()) == []
    probs = validate_contract(_contract(desired_end_state=""))
    assert any("desired_end_state" in p for p in probs)
    probs = validate_contract(_contract(verification_evidence=""))
    assert any("verification_evidence" in p for p in probs)
    assert any("list" in p for p in validate_contract(_contract(inviolable_constraints="x")))


def test_create_refuses_invalid_contract(tmp_path):
    s = GoalStore(tmp_path)
    r = s.create("bad", {"desired_end_state": "", "verification_evidence": ""})
    assert not r["ok"] and r["problems"]


def test_transition_table_shape():
    # terminal states have no outgoing transitions (W10.3: +CANCELLED)
    assert TRANSITIONS["DONE"] == set() and TRANSITIONS["EXHAUSTED"] == set()
    assert TRANSITIONS["CANCELLED"] == set()
    # REVIEW can loop, finish, block, exhaust, or be cancelled
    assert TRANSITIONS["REVIEW"] == {"PLAN", "DONE", "BLOCKED", "EXHAUSTED", "CANCELLED"}
    # BLOCKED resumes to PLAN or is cancelled (受阻≠取消)
    assert TRANSITIONS["BLOCKED"] == {"PLAN", "CANCELLED"}


def test_invalid_transition_refused(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    r = s.advance(g, "EXECUTE")  # DRAFT cannot skip PLAN
    assert not r["ok"] and "invalid transition" in r["error"]
    assert s.get(g)["state"] == "DRAFT"


def test_done_requires_evidence(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=1)
    s.advance(g, "VERIFY", evidence={"exit_code": 0})
    s.advance(g, "REVIEW")
    r = s.advance(g, "DONE")  # no evidence
    assert not r["ok"] and s.get(g)["state"] == "REVIEW"
    r = s.advance(g, "DONE", evidence={"exit_code": 0})
    assert r["ok"] and s.get(g)["state"] == "DONE"


def test_decision_audit_materialized_on_done(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    s.bind_steering_assets(g, [{"asset_id": "kdna:pack:code-review", "governs": "x"}])
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=2)
    s.advance(g, "VERIFY", evidence={"exit_code": 0})
    s.advance(g, "REVIEW")
    s.advance(g, "DONE", evidence={"exit_code": 0})
    da = s.get(g)["decision_audit"]
    assert da["goal_id"] == g
    assert da["steering_judgments"][0]["asset_id"] == "kdna:pack:code-review"
    assert da["evidence_trail"], "evidence trail must be non-empty"


def test_budget_exhausted_not_done(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s, budget={"max_rounds": 1, "max_tool_calls": 10})
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=1)
    s.advance(g, "VERIFY", evidence={"ok": 1})
    s.advance(g, "REVIEW")
    r = s.advance(g, "PLAN")  # iteration 2 > max_rounds 1
    assert r.get("exhausted") and s.get(g)["state"] == "EXHAUSTED"
    assert not s.advance(g, "EXECUTE")["ok"]  # terminal


def test_zero_tool_round_flagged(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=0)
    assert s.get(g)["flags"]["no_progress_round"] is not None


def test_blocked_and_resume(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    s.activate(g)
    assert s.report_blocked(g, "need credential")["ok"]
    assert s.get(g)["state"] == "BLOCKED"
    assert s.get(g)["blocked_reason"] == "need credential"
    assert s.advance(g, "PLAN")["ok"] and s.get(g)["state"] == "PLAN"


def test_pause_blocks_until_resume(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    s.activate(g)
    s.pause(g)
    assert not s.advance(g, "EXECUTE")["ok"]
    s.resume(g)
    assert s.advance(g, "EXECUTE", tool_calls=1)["ok"]


def test_steering_recommendations_stored(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    recs = [{"asset_id": "kdna:pack:code-review", "score": 5}]
    assert s.set_steering_recommendations(g, recs)["ok"]
    steering = s.get(g)["contract"]["steering_judgment"]
    assert steering["recommendations"] == recs
    assert steering["source"] == "b2-recommend"


def test_goal_persists_to_goals_dir(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    assert (tmp_path / ".coworker" / "goals" / f"{g}.json").is_file()
    assert s.delete(g) is True
    assert s.get(g) is None


# --------------------------------------------------------------------------- #
# W10.3 — CANCELLED: the first machine extension since C1 (受阻≠取消)
# --------------------------------------------------------------------------- #

def test_cancelled_is_terminal_and_reachable_from_active_phases():
    assert "CANCELLED" in TRANSITIONS
    assert TRANSITIONS["CANCELLED"] == set()  # terminal
    for src in ("DRAFT", "PLAN", "EXECUTE", "VERIFY", "REVIEW", "BLOCKED"):
        assert "CANCELLED" in TRANSITIONS[src], src


def test_cancel_from_plan_materializes_cancellation_audit(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    s.activate(g)  # DRAFT → PLAN
    r = s.cancel(g, reason="owner reprioritized")
    assert r["ok"], r
    goal = s.get(g)
    assert goal["state"] == "CANCELLED"
    da = goal["decision_audit"]
    assert da["cancelled"] is True
    assert da["cancelled_from"] == "PLAN"
    assert da["reason"] == "owner reprioritized"
    assert "CANCELLED" in da["statement"] and "PLAN" in da["statement"]
    # the cancel lands in the audit trail with the reason
    assert any(a["phase"] == "CANCELLED" and "owner reprioritized" in a["action"]
               for a in goal["audit"])


def test_cancel_records_cascade_verbatim(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    s.activate(g)
    cascade = [
        {"subagent_id": "sub-a", "result": "cancelled"},
        {"subagent_id": "sub-b", "result": "already-terminal"},
        {"subagent_id": "sub-c", "result": "not-found"},
    ]
    r = s.cancel(g, cascade_results=cascade)
    assert r["ok"], r
    da = s.get(g)["decision_audit"]
    assert da["cascade"] == cascade  # verbatim — nothing skipped
    # the cascade also rides the audit entry's evidence
    entry = [a for a in s.get(g)["audit"] if a["phase"] == "CANCELLED"][0]
    assert entry["evidence"]["cascade"] == cascade


def test_cancel_refused_for_terminal_goals(tmp_path):
    s = GoalStore(tmp_path)
    # DONE
    g = _mk(s)
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=1)
    s.advance(g, "VERIFY", evidence={"exit_code": 0})
    s.advance(g, "REVIEW")
    assert s.advance(g, "DONE", evidence={"exit_code": 0})["ok"]
    assert not s.cancel(g)["ok"]
    # EXHAUSTED
    g2 = _mk(s, budget={"max_rounds": 1, "max_tool_calls": 10})
    s.activate(g2)
    s.advance(g2, "EXECUTE", tool_calls=1)
    s.advance(g2, "VERIFY", evidence={"ok": 1})
    s.advance(g2, "REVIEW")
    s.advance(g2, "PLAN")  # exceeds max_rounds → EXHAUSTED
    assert s.get(g2)["state"] == "EXHAUSTED"
    assert not s.cancel(g2)["ok"]
    # already CANCELLED
    g3 = _mk(s)
    s.activate(g3)
    assert s.cancel(g3)["ok"]
    assert not s.cancel(g3)["ok"]


def test_cancel_from_blocked_and_draft(tmp_path):
    s = GoalStore(tmp_path)
    # from BLOCKED (stuck-but-resumable is still cancellable)
    g = _mk(s)
    s.activate(g)
    assert s.report_blocked(g, "waiting on key")["ok"]
    assert s.cancel(g, reason="no longer needed")["ok"]
    assert s.get(g)["state"] == "CANCELLED"
    # from DRAFT (before any activation)
    g2 = _mk(s)
    assert s.cancel(g2)["ok"]
    assert s.get(g2)["state"] == "CANCELLED"


def test_cancelled_goal_refuses_pause_and_transitions(tmp_path):
    s = GoalStore(tmp_path)
    g = _mk(s)
    s.activate(g)
    assert s.cancel(g)["ok"]
    assert not s.pause(g)["ok"]          # terminal refuses pause
    assert not s.advance(g, "PLAN")["ok"]  # terminal refuses transitions
    assert not s.report_blocked(g, "x")["ok"]  # not an active phase


# --------------------------------------------------------------------------- #
# W10.4 — goal-loop strategic discipline (over-development defense)
# --------------------------------------------------------------------------- #

def _contract_w104(**over) -> dict:
    base = _contract(
        non_goals=["不做与 add 无关的重构", "不补文档"],
        acceptance_criteria=[
            {"id": "criterion-1", "statement": "src/calc.py 提供 add(a,b)"},
            {"id": "criterion-2", "statement": "tests/test_calc.py 全绿"},
        ],
        verification_command="true",
    )
    base.update(over)
    return base


def _pass_verify(store, g):
    store.advance(g, "EXECUTE", tool_calls=2)
    store.advance(g, "VERIFY", evidence={"kind": "command", "command": "true",
                                         "exit_code": 0})


def test_contract_validates_non_goals_and_acceptance_criteria():
    problems = validate_contract(
        {**_contract(), "non_goals": "not a list"})
    assert any("non_goals" in p for p in problems)
    problems = validate_contract(
        {**_contract(), "acceptance_criteria": [{"id": "c1"}]})
    assert any("acceptance_criteria[0]" in p for p in problems)
    assert validate_contract(_contract_w104()) == []


def test_verify_status_only_command_exit_zero_is_passed():
    s = GoalStore(tempfile.mkdtemp())
    g = _mk(s)
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=1)
    s.advance(g, "VERIFY", evidence={"kind": "command", "exit_code": 1})
    assert s.get(g)["verify_status"]["passed"] is False
    assert s.advance(g, "REVIEW")["ok"]
    assert s.advance(g, "PLAN")["ok"]  # not passed → loop allowed
    # non-command evidence → None (未证明不收束)
    s.advance(g, "EXECUTE", tool_calls=1)
    s.advance(g, "VERIFY", evidence={"kind": "manual", "note": "looks good"})
    assert s.get(g)["verify_status"]["passed"] is None


def test_hard_closure_refuses_review_to_plan_after_pass():
    s = GoalStore(tempfile.mkdtemp())
    g = _mk(s)
    s.activate(g)
    _pass_verify(s, g)
    assert s.advance(g, "REVIEW")["ok"]
    r = s.advance(g, "PLAN")
    assert not r["ok"] and "hard closure" in r["error"]
    assert s.get(g)["blocked_improvement_attempts"] == 1
    # the refusal is audited
    assert any("hard-closure refused" in a["action"] for a in s.get(g)["audit"])
    # DONE is still allowed
    assert s.advance(g, "DONE", evidence={"kind": "command", "exit_code": 0})["ok"]
    assert s.get(g)["state"] == "DONE"


def test_hard_closure_counts_every_attempt():
    s = GoalStore(tempfile.mkdtemp())
    g = _mk(s)
    s.activate(g)
    _pass_verify(s, g)
    s.advance(g, "REVIEW")
    for _ in range(3):
        assert not s.advance(g, "PLAN")["ok"]
    assert s.get(g)["blocked_improvement_attempts"] == 3


def test_waste_suspect_flags_loop_without_proven_acceptance():
    s = GoalStore(tempfile.mkdtemp())
    g = _mk(s)
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=1)
    s.advance(g, "VERIFY", evidence={"kind": "manual", "note": "seems fine"})
    s.advance(g, "REVIEW")
    assert s.advance(g, "PLAN")["ok"]
    goal = s.get(g)
    assert goal["flags"]["waste_suspect"] is True
    assert any("waste_suspect" in a["action"] for a in goal["audit"])


def test_parking_lot_lifecycle_with_exits():
    """parking_lot has EXIT semantics (Owner 硬要求 2): consume into a new goal
    proposal (unpark + destination) or archive with a REQUIRED reason — a lot
    that only accepts becomes a dump."""
    s = GoalStore(tempfile.mkdtemp())
    g = _mk(s)
    entry = s.park_item(g, "重构 add 为更优雅的实现", "验收已满足，不再做",
                        source="review")["entry"]
    assert entry["status"] == "parked" and entry["item_id"].startswith("park-")
    assert s.get(g)["parking_lot"][0]["source"] == "review"
    # archive requires a reason
    assert not s.archive_parking_item(g, entry["item_id"], "")["ok"]
    # exit 1: unpark into a new goal proposal
    r = s.unpark_item(g, entry["item_id"], "goal-add-refactor")
    assert r["ok"] and r["entry"]["status"] == "consumed"
    assert r["entry"]["destination"] == "goal-add-refactor"
    # double-exit refused
    assert not s.unpark_item(g, entry["item_id"], "goal-other")["ok"]
    # exit 2: archive with reason
    e2 = s.park_item(g, "补注释文档", "不服务验收标准")["entry"]
    r = s.archive_parking_item(g, e2["item_id"], "团队用别的文档工具")
    assert r["ok"] and r["entry"]["status"] == "archived"
    # parked items are visible in the record, never executed
    assert len(s.get(g)["parking_lot"]) == 2


def test_parking_destination_and_rollback():
    """W-7 T3-A.5: a parked item can carry a destination pointer (feedback-inbox
    file path), and a failed backing write can roll the item back hard — both
    audited, never silent."""
    s = GoalStore(tempfile.mkdtemp())
    g = _mk(s)
    e = s.park_item(g, "调阈值", "需校准", source="feedback")["entry"]
    # destination 指针（inbox 文件相对路径），不改 status。
    assert s.set_parking_destination(
        g, e["item_id"], ".coworker/feedback-inbox/foo.json")["ok"]
    assert s.get(g)["parking_lot"][0]["destination"] == \
        ".coworker/feedback-inbox/foo.json"
    assert s.get(g)["parking_lot"][0]["status"] == "parked"
    # 回滚必须给 reason（响亮失败，不静默）。
    assert not s.remove_parking_item(g, e["item_id"])["ok"]
    r = s.remove_parking_item(g, e["item_id"], reason="inbox write failed")
    assert r["ok"] and r["entry"]["item_id"] == e["item_id"]
    assert s.get(g)["parking_lot"] == []
    assert any("removed parking item" in a["action"] for a in s.get(g)["audit"])
    # 回滚目标已消失 → 仍落 audit（不能静默），返回可区分错误。
    r2 = s.remove_parking_item(g, e["item_id"], reason="double rollback")
    assert not r2["ok"] and r2.get("already_absent") is True
    assert any("already absent" in a["action"] for a in s.get(g)["audit"])


def test_token_telemetry_accumulates_in_usage():
    s = GoalStore(tempfile.mkdtemp())
    g = _mk(s)
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=2, tokens={"input": 100, "output": 50})
    s.advance(g, "VERIFY", evidence={"kind": "command", "exit_code": 0},
              tokens={"input": 30, "output": 20, "cache_read": 10})
    usage = s.get(g)["usage"]["tokens"]
    assert usage == {"input": 130, "output": 70, "cache_read": 10, "cache_write": 0}


def test_decision_audit_carries_strategy_telemetry():
    s = GoalStore(tempfile.mkdtemp())
    g = _mk(s)
    s.activate(g)
    _pass_verify(s, g)
    s.advance(g, "REVIEW")
    assert not s.advance(g, "PLAN")["ok"]  # blocked attempt
    s.park_item(g, "改边界值", "已过验收，开新目标")
    assert s.advance(g, "DONE", evidence={"kind": "command", "exit_code": 0})["ok"]
    da = s.get(g)["decision_audit"]
    assert da["blocked_improvement_attempts"] == 1
    assert da["waste_suspect"] is False
    assert len(da["parking_lot"]) == 1
    assert da["usage"]["tokens"]["input"] == 0  # tokens via executor only


# --------------------------------------------------------------------------- #
# W10.5 — flywheel: auto-recommend into element 7, adoption telemetry
# --------------------------------------------------------------------------- #

def _lib_with_work_priority(tmp_path):
    from coworker.tools.kdna_authoring import create_from_draft
    from coworker.tools.kdna_library import KdnaLibrary

    lib = KdnaLibrary(root=tmp_path / "library")
    draft = {
        "id": "work-priority",
        "title": "工作优先级判断",
        "summary": "指导目标执行回路的战略纪律与任务优先级取舍。",
        "version": "1.0.0",
        "issues": [
            {
                "id": "priority:focus",
                "question": "多项任务并行时先推进哪一项？",
                "judgment": "优先完成阻塞验收证据的关键路径，暂缓非阻塞美化。",
                "conditions": "适用于目标执行与多步骤任务调度。",
            }
        ],
    }
    created = create_from_draft(
        draft,
        language="zh",
        asset_id="kdna:pack:work-priority",
        library=lib,
    )
    assert created.get("ok"), created
    return lib


@pytest.mark.usefixtures("offline_046_cli")
def test_auto_recommend_offers_work_priority_and_records_source(tmp_path):
    from coworker.goals.recommend import auto_recommend_for_goal

    lib = _lib_with_work_priority(tmp_path)
    s = GoalStore(tmp_path)
    g = s.create("计算器 add", {
        "desired_end_state": "add 实现",
        "verification_evidence": "测试绿",
    })["goal"]["goal_id"]
    r = auto_recommend_for_goal(s, lib, g)
    assert r["ok"], r
    steering = s.get(g)["contract"]["steering_judgment"]
    assert steering["source"] == "auto-recommend"
    # work-priority is always offered (it governs the loop, not the domain)
    assert steering["recommendations"][0]["asset_id"] == "kdna:pack:work-priority"
    assert r["recommendations"]


def test_auto_recommend_silent_skip_without_library(tmp_path):
    from coworker.goals.recommend import auto_recommend_for_goal

    s = GoalStore(tmp_path)
    g = s.create("x", {"desired_end_state": "d", "verification_evidence": "v"})[
        "goal"]["goal_id"]
    r = auto_recommend_for_goal(s, None, g)
    assert r["ok"] and r.get("skipped")  # enhancement, not a gate


def test_auto_recommend_failure_is_audited(tmp_path):
    """硬要求 2: recommend 抛异常必须落 audit (recommend_error)，不静默吞掉。"""
    from coworker.goals.recommend import auto_recommend_for_goal

    class BoomLib:
        def recommend(self, query):
            raise RuntimeError("gateway down")

        def assets(self):
            return []

    s = GoalStore(tmp_path)
    g = s.create("x", {"desired_end_state": "d", "verification_evidence": "v"})[
        "goal"]["goal_id"]
    r = auto_recommend_for_goal(s, BoomLib(), g)
    assert not r["ok"] and r.get("audited")
    assert any(
        a["action"] == "auto-recommend failed"
        and "gateway down" in str(a["evidence"]["error"])
        for a in s.get(g)["audit"]
    )


@pytest.mark.usefixtures("offline_046_cli")
def test_adoption_counts_intersection_semantics(tmp_path):
    from coworker.goals.recommend import auto_recommend_for_goal

    lib = _lib_with_work_priority(tmp_path)
    s = GoalStore(tmp_path)
    # goal A: binds the recommended work-priority → adopted 1
    g_a = s.create("a", {"desired_end_state": "d", "verification_evidence": "v"})[
        "goal"]["goal_id"]
    auto_recommend_for_goal(s, lib, g_a)
    s.bind_steering_assets(g_a, [{"asset_id": "kdna:pack:work-priority",
                                  "governs": "x"}])
    # goal B: binds a NON-recommended asset → adopted 0 (随便绑了别的不算采纳)
    g_b = s.create("b", {"desired_end_state": "d", "verification_evidence": "v"})[
        "goal"]["goal_id"]
    auto_recommend_for_goal(s, lib, g_b)
    s.bind_steering_assets(g_b, [{"asset_id": "kdna:some-other", "governs": "x"}])

    by_id = {x["goal_id"]: x for x in s.list()}
    assert by_id[g_a]["adopted_count"] == 1
    assert by_id[g_b]["adopted_count"] == 0  # intersection only
    assert by_id[g_a]["recommended_count"] >= 1
