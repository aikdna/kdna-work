"""Offline goal accounting: outcomes never decide whether real consumption is billed."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor

import pytest

from coworker.goals import executor
from coworker.goals import core
from coworker.goals.core import GoalStore


TOKENS = {"input": 11, "output": 7, "cache_read": 3, "cache_write": 2}


def child(sid, calls=2, accepted=False):
    return {"subagent_id": sid, "state": "COMPLETED" if accepted else "FAILED",
            "verdict": "ACCEPTED" if accepted else None, "tool_calls": calls,
            "cost": {"tokens": dict(TOKENS)}}


class FakeRunner:
    def __init__(self, workspace, batches):
        self.workspace = workspace
        self.batches = deepcopy(batches)
        self.dispatched = []

    def spawn_many(self, packages):
        self.dispatched.append(deepcopy(packages))
        return {"ok": True, "records": self.batches.pop(0)}


@pytest.fixture
def goal(tmp_path, monkeypatch):
    def no_verification(*args, **kwargs):
        raise AssertionError("this accounting test must never run a verification shell")

    monkeypatch.setattr(executor, "_run_verification", no_verification)
    store = GoalStore(tmp_path)
    created = store.create("offline accounting", {
        "desired_end_state": "a checked result", "verification_evidence": "manual review",
    }, budget={"max_tool_calls": 10, "max_rounds": 3})
    sid = created["goal"]["goal_id"]
    assert store.activate(sid)["ok"]
    return store, sid


def execute(store, sid, runner, count=1):
    return executor.execute_goal(store=store, runner=runner, goal_id=sid,
                                 packages=[{"description": "offline", "budget": {
                                     "max_tool_calls": 3}} for _ in range(count)])


@pytest.mark.parametrize("outcomes", [[False], [False, True], [True]])
def test_every_finished_batch_records_cost_once_and_survives_reopen(goal, outcomes):
    store, sid = goal
    records = [child(f"sub-{i}", accepted=ok) for i, ok in enumerate(outcomes)]
    runner = FakeRunner(store.workspace, [records])
    result = execute(store, sid, runner, len(records))
    assert result["ok"] is all(outcomes)
    loaded = GoalStore(store.workspace).get(sid)
    assert loaded["state"] == ("VERIFY" if all(outcomes) else "PLAN")
    assert loaded["usage"]["tool_calls"] == 2 * len(records)
    assert loaded["usage"]["tokens"] == {k: v * len(records) for k, v in TOKENS.items()}
    assert len(loaded["execution"]["runs"]) == 1
    if all(outcomes):
        assert not loaded.get("flags", {}).get("no_progress_round")


def test_failed_retry_clamps_new_packages_to_persisted_remaining_budget(goal):
    store, sid = goal
    runner = FakeRunner(store.workspace, [[child("first", calls=8)], [child("retry", calls=2)]])
    assert not execute(store, sid, runner)["ok"]
    store = GoalStore(store.workspace)
    assert not execute(store, sid, runner)["ok"]
    assert runner.dispatched[1][0]["budget"]["max_tool_calls"] == 2
    assert store.get(sid)["usage"]["tool_calls"] == 10
    assert store.get(sid)["usage"]["tokens"] == {k: 2 * v for k, v in TOKENS.items()}
    result = execute(store, sid, runner)
    assert not result["ok"] and result["exhausted"]
    assert result["goal"]["state"] == "EXHAUSTED"
    assert len(runner.dispatched) == 2


def test_overlapping_and_duplicate_subagent_reports_never_double_charge(goal):
    store, sid = goal
    one, two = child("one"), child("two")
    runner = FakeRunner(store.workspace, [[one, one], [one, two]])
    assert not execute(store, sid, runner, 2)["ok"]
    assert store.get(sid)["usage"]["tool_calls"] == 2
    assert not execute(store, sid, runner, 2)["ok"]
    loaded = store.get(sid)
    assert loaded["usage"]["tool_calls"] == 4
    assert loaded["usage"]["tokens"] == {k: 2 * v for k, v in TOKENS.items()}
    run = deepcopy(loaded["execution"]["runs"][-1])
    run.pop("accounted_usage", None)
    reopened = GoalStore(store.workspace)
    assert reopened.record_execution(sid, run, account_usage=True)["ok"]
    assert reopened.get(sid)["usage"] == loaded["usage"]


def test_success_from_execute_keeps_prior_record_style_usage(goal):
    store, sid = goal
    assert store.advance(sid, "EXECUTE", tool_calls=1, tokens={"input": 4})["ok"]
    result = execute(store, sid, FakeRunner(store.workspace, [[child("new", accepted=True)]]))
    assert result["ok"]
    assert store.get(sid)["usage"]["tool_calls"] == 3
    assert store.get(sid)["usage"]["tokens"] == {**TOKENS, "input": TOKENS["input"] + 4}


def test_legacy_record_execution_does_not_start_charging_existing_callers(goal):
    store, sid = goal
    before = store.get(sid)["usage"]
    assert store.record_execution(sid, {"subagents": [child("legacy")]})["ok"]
    assert store.get(sid)["usage"] == before


def test_record_and_usage_share_one_persistent_write(goal, monkeypatch):
    store, sid = goal
    before = store._path(sid).read_bytes()
    writes = []

    def fail_write(candidate):
        writes.append(deepcopy(candidate))
        raise OSError("injected persistent write failure")

    monkeypatch.setattr(store, "_write", fail_write)
    with pytest.raises(OSError, match="persistent write"):
        execute(store, sid, FakeRunner(store.workspace, [[child("failed")]]))
    assert len(writes) == 1
    assert writes[0]["usage"]["tool_calls"] == 2
    assert writes[0]["usage"]["tokens"] == TOKENS
    assert len(writes[0]["execution"]["runs"]) == 1
    assert store._path(sid).read_bytes() == before


def test_accounted_zero_tool_run_retains_no_progress_flag(goal):
    store, sid = goal
    result = execute(store, sid, FakeRunner(store.workspace, [[child("zero", calls=0, accepted=True)]]))
    assert result["ok"]
    assert store.get(sid)["flags"]["no_progress_round"] == 1
    assert store.get(sid)["usage"]["tokens"] == TOKENS


def test_duplicate_record_from_concurrent_threads_is_charged_once(goal):
    store, sid = goal
    run = {"subagents": [child("same")], "outcome": "not-accepted"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: store.record_execution(sid, run, account_usage=True), range(8)))
    assert all(r["ok"] for r in results)
    assert store.get(sid)["usage"]["tool_calls"] == 2
    assert store.get(sid)["usage"]["tokens"] == TOKENS


@pytest.mark.parametrize("bad_id", [None, "", 3])
def test_unidentified_consumption_cannot_be_reported_as_success(goal, bad_id):
    store, sid = goal
    before = store._path(sid).read_bytes()
    result = execute(store, sid, FakeRunner(store.workspace, [[child(bad_id, accepted=True)]]))
    assert not result["ok"] and "subagent id" in result["error"]
    assert store._path(sid).read_bytes() == before


def test_conflicting_final_consumption_requires_resolution_not_silent_rebilling(goal):
    store, sid = goal
    assert store.record_execution(sid, {"subagents": [child("same")]}, account_usage=True)["ok"]
    before = store._path(sid).read_bytes()
    result = store.record_execution(sid, {"subagents": [child("same", calls=3)]}, account_usage=True)
    assert not result["ok"] and "conflicting consumption" in result["error"]
    assert store._path(sid).read_bytes() == before


def test_atomic_write_failure_leaves_old_ledger_then_retry_charges_once(goal, monkeypatch):
    store, sid = goal
    before = store._path(sid).read_bytes()
    real_replace = core.os.replace

    def fail_replace(*args, **kwargs):
        raise OSError("injected atomic replacement failure")

    run = {"subagents": [child("same")]}
    monkeypatch.setattr(core.os, "replace", fail_replace)
    with pytest.raises(OSError, match="atomic replacement"):
        store.record_execution(sid, run, account_usage=True)
    assert store._path(sid).read_bytes() == before
    monkeypatch.setattr(core.os, "replace", real_replace)
    reopened = GoalStore(store.workspace)
    assert reopened.record_execution(sid, run, account_usage=True)["ok"]
    assert reopened.record_execution(sid, run, account_usage=True)["ok"]
    assert reopened.get(sid)["usage"]["tool_calls"] == 2
    assert reopened.get(sid)["usage"]["tokens"] == TOKENS


def test_transition_refusal_does_not_erase_completed_consumption(goal):
    store, sid = goal

    class PausingRunner(FakeRunner):
        def spawn_many(self, packages):
            result = super().spawn_many(packages)
            assert store.pause(sid)["ok"]
            return result

    runner = PausingRunner(store.workspace, [[child("finished", accepted=True)]])
    result = execute(store, sid, runner)
    assert not result["ok"] and "paused" in result["error"]
    loaded = GoalStore(store.workspace).get(sid)
    assert loaded["state"] == "PLAN" and loaded["paused"]
    assert loaded["usage"]["tool_calls"] == 2
    assert loaded["usage"]["tokens"] == TOKENS


@pytest.mark.parametrize("error", [
    UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    KeyboardInterrupt("injected verification interruption"),
])
def test_verification_exception_never_loses_already_completed_consumption(goal, monkeypatch, error):
    store, sid = goal
    candidate = store.get(sid)
    candidate["contract"]["verification_command"] = "never-run-this-command"
    store._write(candidate)

    def fail_verification(*args):
        raise error

    monkeypatch.setattr(executor, "_run_verification", fail_verification)
    with pytest.raises(type(error)):
        execute(store, sid, FakeRunner(store.workspace, [[child("completed", accepted=True)]]))
    loaded = GoalStore(store.workspace).get(sid)
    assert loaded["usage"]["tool_calls"] == 2
    assert loaded["usage"]["tokens"] == TOKENS
    assert loaded["state"] == "PLAN"
    assert len(loaded["execution"]["runs"]) == 1
    assert loaded["execution"]["runs"][0]["verify"] is None


@pytest.mark.parametrize("exit_code", [0, 1, None])
def test_verification_sees_durable_consumption_and_updates_the_same_run(goal, monkeypatch, exit_code):
    store, sid = goal
    candidate = store.get(sid)
    candidate["contract"]["verification_command"] = "offline-check"
    store._write(candidate)
    evidence = {"kind": "command", "command": "offline-check", "exit_code": exit_code}

    def verify(command, workspace):
        loaded = GoalStore(workspace).get(sid)
        assert loaded["usage"]["tool_calls"] == 2
        assert loaded["usage"]["tokens"] == TOKENS
        assert len(loaded["execution"]["runs"]) == 1
        assert loaded["execution"]["runs"][0]["verify"] is None
        return evidence

    monkeypatch.setattr(executor, "_run_verification", verify)
    result = execute(store, sid, FakeRunner(store.workspace, [[child("completed", accepted=True)]]))
    assert result["ok"] and result["verify"] == evidence
    loaded = GoalStore(store.workspace).get(sid)
    assert loaded["state"] == "VERIFY"
    assert loaded["verify_status"]["passed"] is (exit_code == 0)
    assert loaded["usage"]["tool_calls"] == 2
    assert loaded["usage"]["tokens"] == TOKENS
    assert len(loaded["execution"]["runs"]) == 1
    assert loaded["execution"]["runs"][0]["verify"] == evidence


def test_verification_evidence_write_failure_preserves_prior_consumption(goal, monkeypatch):
    store, sid = goal
    candidate = store.get(sid)
    candidate["contract"]["verification_command"] = "offline-check"
    store._write(candidate)
    evidence = {"kind": "command", "command": "offline-check", "exit_code": 0}
    monkeypatch.setattr(executor, "_run_verification", lambda *args: evidence)
    real_write = store._write

    def fail_evidence_write(candidate):
        if candidate.get("execution", {}).get("runs", [{}])[0].get("verify") is not None:
            raise OSError("injected verification evidence write failure")
        return real_write(candidate)

    monkeypatch.setattr(store, "_write", fail_evidence_write)
    with pytest.raises(OSError, match="verification evidence"):
        execute(store, sid, FakeRunner(store.workspace, [[child("completed", accepted=True)]]))
    loaded = GoalStore(store.workspace).get(sid)
    assert loaded["state"] == "PLAN"
    assert loaded["usage"]["tool_calls"] == 2
    assert loaded["usage"]["tokens"] == TOKENS
    assert len(loaded["execution"]["runs"]) == 1
    assert loaded["execution"]["runs"][0]["verify"] is None
