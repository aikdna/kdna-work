"""Offline completion gates: reported failure cannot become a successful DONE."""

import pytest

from coworker.goals.core import GoalStore
from coworker.goals.tools import goal_tools


BAD_COMMANDS = [
    {"kind": "command", "exit_code": value}
    for value in (1, -1, False, True, 0.0, "0", None)
] + [
    {"kind": "command"},
    {"kind": "command", "exit_code": 0, "error": "timeout"},
    {"kind": "command", "exit_code": 0, "timed_out": True},
    {"exit_code": False},
]


def review(tmp_path, evidence, *, command=False):
    store = GoalStore(tmp_path)
    contract = {"desired_end_state": "checked result", "verification_evidence": "review"}
    if command:
        contract["verification_command"] = "never-executed-by-this-test"
    created = store.create("completion", contract, budget={"max_rounds": 4, "max_tool_calls": 10})
    gid = created["goal"]["goal_id"]
    assert store.activate(gid)["ok"]
    assert store.advance(gid, "EXECUTE", tool_calls=1)["ok"]
    assert store.advance(gid, "VERIFY", evidence=evidence)["ok"]
    assert store.advance(gid, "REVIEW")["ok"]
    return store, gid


def assert_refused(store, gid, evidence):
    before = store.get(gid)
    result = store.advance(gid, "DONE", evidence=evidence)
    assert not result["ok"], result
    after = GoalStore(store.workspace).get(gid)
    assert after["state"] == "REVIEW"
    assert after["timeline"] == before["timeline"]
    assert not any(a["phase"] == "DONE" for a in after["audit"])
    assert not after.get("decision_audit")


@pytest.mark.parametrize("evidence", BAD_COMMANDS)
def test_invalid_command_is_not_passed_or_washable_at_done(tmp_path, evidence):
    store, gid = review(tmp_path, evidence)
    assert store.get(gid)["verify_status"]["passed"] is False
    store = GoalStore(tmp_path)
    assert_refused(store, gid, "looks done")
    assert_refused(store, gid, {"kind": "command", "exit_code": 0})


@pytest.mark.parametrize("evidence", BAD_COMMANDS)
def test_bad_done_command_is_refused_even_after_success(tmp_path, evidence):
    store, gid = review(tmp_path, {"kind": "command", "exit_code": 0})
    assert_refused(store, gid, evidence)


def test_missing_evidence_does_not_leave_false_done_history(tmp_path):
    store, gid = review(tmp_path, {"exit_code": 0})
    assert_refused(store, gid, None)


@pytest.mark.parametrize("evidence", ["reviewed by a person", {"kind": "manual", "note": "reviewed"}])
def test_record_style_is_not_machine_proof(tmp_path, evidence):
    store, gid = review(tmp_path, evidence)
    assert store.advance(gid, "DONE", evidence=evidence)["ok"]
    assert store.get(gid)["verify_status"]["passed"] is None


@pytest.mark.parametrize("evidence", ["looks good", {"kind": "manual", "passed": True}, None])
def test_executable_contract_needs_verify_command_not_done_assertion(tmp_path, evidence):
    store, gid = review(tmp_path, evidence, command=True)
    assert_refused(store, gid, {"kind": "command", "exit_code": 0})


@pytest.mark.parametrize("evidence", [{"kind": "command", "exit_code": 0}, {"exit_code": 0}])
def test_integer_zero_keeps_compatibility(tmp_path, evidence):
    store, gid = review(tmp_path, evidence, command=True)
    assert store.advance(gid, "DONE", evidence="recorded check passed")["ok"]


def test_next_real_verification_can_clear_failure_but_manual_cannot(tmp_path):
    store, gid = review(tmp_path, {"kind": "command", "exit_code": 1})
    for evidence in ({"kind": "manual", "note": "reviewed"}, {"kind": "command", "exit_code": 0}):
        assert store.advance(gid, "PLAN")["ok"]
        assert store.advance(gid, "EXECUTE", tool_calls=1)["ok"]
        assert store.advance(gid, "VERIFY", evidence=evidence)["ok"]
        assert store.advance(gid, "REVIEW")["ok"]
        if evidence["kind"] == "manual":
            assert_refused(store, gid, "looks done")
    assert store.advance(gid, "DONE", evidence="passed this time")["ok"]


def test_tool_string_cannot_override_recorded_failure(tmp_path):
    store, gid = review(tmp_path, {"kind": "command", "exit_code": 1})
    tool = next(t for t in goal_tools(store) if t.__name__ == "advance_goal")
    assert not tool(gid, "DONE", evidence="looks done")["ok"]
    assert GoalStore(tmp_path).get(gid)["state"] == "REVIEW"


def test_bare_zero_keeps_record_style_hard_closure_compatibility(tmp_path):
    store, gid = review(tmp_path, {"exit_code": 0})
    assert store.get(gid)["verify_status"]["passed"] is None
    assert store.advance(gid, "PLAN")["ok"]


def test_legacy_boolean_zero_cannot_lock_out_a_repair_round(tmp_path):
    store, gid = review(tmp_path, {"kind": "command", "exit_code": False})
    old = store.get(gid)
    old["verify_status"]["passed"] = True  # old Python False == 0 bug on disk
    store._write(old)
    store = GoalStore(tmp_path)
    assert_refused(store, gid, "looks done")
    assert store.advance(gid, "PLAN")["ok"]
