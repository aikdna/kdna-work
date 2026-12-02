"""Deterministic record/delete lock controls. AUTHOR STATIC ONLY / NOT_RUN.

Collect beside the permanent contract helper in a complete source-bound checkout.
Real WS tools, host source_check and file locks run unchanged; Events only order
those operations. Two managers share synthetic persistent state in the reverse
case. This does not accept other archive writers or real model/UI behavior.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import threading

import test_member_task_supplement_contract as contract

if Path(contract.__file__).resolve() != (
    contract.REPO / "kdna-work/tests/test_member_task_supplement_contract.py"
).resolve():
    raise RuntimeError("race controls require the permanent source-bound contract helper")

harness = contract.harness
WAIT_SECONDS = 10


def launch(action, name):
    outcome = {"done": threading.Event(), "result": None, "error": None}

    def run():
        try:
            outcome["result"] = action()
        except BaseException as exc:
            outcome["error"] = exc
        finally:
            outcome["done"].set()

    thread = threading.Thread(target=run, name=name, daemon=True)
    thread.start()
    return thread, outcome


def joined(thread):
    thread.join(WAIT_SECONDS)
    assert not thread.is_alive(), "synthetic operation did not leave its bounded event gate"


def completed(outcome):
    if outcome["error"] is not None:
        raise outcome["error"]
    return outcome["result"]


def write_observation(h, name, data):
    # Only explicit primitives; no Path-valued task result or arbitrary serializer.
    (h["tmp"] / (name + ".json")).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def test_delete_is_refused_while_real_record_source_check_holds_project_lock(harness, monkeypatch):
    h = harness
    pid, mid, _, tid = contract.make_project(h)
    sid, engine = contract.open_member(h, pid, mid)
    service = h["manager"].project_service()
    real_record = service.record_task_supplement
    entered, release = threading.Event(), threading.Event()
    checks = []

    def record_with_event(*args, source_check, **kwargs):
        def check_under_real_lock():
            entered.set()
            assert release.wait(WAIT_SECONDS), "source_check event was not released"
            value = source_check()  # original bound tool guard, in its real execution context
            checks.append(value["source_turn_id"])
            return value
        return real_record(*args, source_check=check_under_real_lock, **kwargs)

    monkeypatch.setattr(service, "record_task_supplement", record_with_event)
    worker, outcome = launch(lambda: contract.direct_action(
        h, pid, mid, {"target_task_id": tid, "quote": contract.UPDATE},
        client_id="record-first-race-047"), "record-first")
    observed = None
    try:
        assert entered.wait(WAIT_SECONDS), "actual record did not enter source_check"
        before = deepcopy(h["manager"].session_store.load(sid).messages)
        deletion = h["manager"].delete_session(sid)
        record = h["manager"].session_store.load(sid)
        observed = {
            "classification": "OFFLINE_EVENT_ORDERED_REAL_RECORD_DELETE_CONTROL",
            "order": "record_source_check_holds_project_lock_then_delete",
            "delete": deletion, "source_present": record is not None,
            "source_unchanged": record is not None and record.messages == before,
            "engine_retained": h["manager"]._engines.get(sid) is engine,
            "cancelled": engine._cancel.is_set(),
            "held_source_sha256": hashlib.sha256(
                json.dumps(before, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        }
    finally:
        release.set()
        joined(worker)
        # Baseline deletion detaches this owned test executor; clean it only after
        # the actual WS operation has left the gate, without changing its outcome.
        if h["manager"]._engines.get(sid) is not engine:
            engine.executor.close()
    write_observation(h, "record-first-race-observation", observed)
    assert observed["source_present"], "TARGET_SOURCE_LOSS: delete raced the real source_check"
    assert observed["source_unchanged"] and observed["engine_retained"]
    assert not observed["cancelled"]
    assert observed["delete"].get("ok") is False and observed["delete"].get("error")
    source, result = completed(outcome)
    assert result.get("ok") is True, result
    rows = contract.supplements(h, pid, tid)
    assert len(checks) == 1 and checks[0] == source["turn"]
    assert len(rows) == 1 and rows[0]["id"] == result["supplement_id"]
    assert rows[0]["source_session_id"] == sid and rows[0]["source_turn_id"] == source["turn"]
    assert rows[0]["source_text_sha256"] == hashlib.sha256(source["text"].encode()).hexdigest()
    history = deepcopy(h["manager"].session_store.load(sid).messages)
    later_delete = h["manager"].delete_session(sid)
    assert later_delete.get("ok") is False and later_delete.get("code") == "task_supplement_source_retained"
    assert h["manager"].session_store.load(sid).messages == history
    assert contract.supplements(h, pid, tid) == rows
    task = contract.project(h, pid).task(tid)
    assert task.instructions == contract.ORIGINAL and task.status == "queued" and not task.runs
    observed.update(record_ok=True, source_checks=len(checks), supplement_ids=[rows[0]["id"]],
                    later_delete=later_delete, all_behavior_assertions_passed=True)
    write_observation(h, "record-first-race-observation", observed)


def test_record_is_refused_while_other_manager_real_delete_holds_project_lock(harness, monkeypatch):
    h = harness
    pid, mid, _, tid = contract.make_project(h)
    sid, _ = contract.open_member(h, pid, mid)
    # Same synthetic disk state, separate managers and independent ProjectStores.
    # construct appends its owned client/manager to the shared teardown list.
    deleting = dict(h)
    contract.construct(deleting)
    assert deleting["manager"].session_store is not h["manager"].session_store
    service = h["manager"].project_service()
    real_record = service.record_task_supplement
    before_record, delete_entered, release_delete = (threading.Event() for _ in range(3))
    checks = []

    def record_after_delete_enters(*args, source_check, **kwargs):
        # The real bound tool has already checked its live source. Pause before
        # service acquisition; do not fabricate or bypass its inner source_check.
        before_record.set()
        assert delete_entered.wait(WAIT_SECONDS), "actual delete did not enter its original body"
        def counted_check():
            value = source_check()
            checks.append(value["source_turn_id"])
            return value
        return real_record(*args, source_check=counted_check, **kwargs)

    monkeypatch.setattr(service, "record_task_supplement", record_after_delete_enters)
    delete_store = deleting["manager"].session_store
    real_load = delete_store.load
    delete_thread_name = "delete-first-real-operation"

    def load_inside_real_delete(session_id, *args, **kwargs):
        if session_id == sid and threading.current_thread().name == delete_thread_name:
            delete_entered.set()
            assert release_delete.wait(WAIT_SECONDS), "actual delete event was not released"
        return real_load(session_id, *args, **kwargs)

    monkeypatch.setattr(delete_store, "load", load_inside_real_delete)
    worker, outcome = launch(lambda: contract.direct_action(
        h, pid, mid, {"target_task_id": tid, "quote": contract.UPDATE},
        client_id="delete-first-race-048"), "record-after-delete")
    deleter = None
    deletion_outcome = None
    observed = None
    try:
        assert before_record.wait(WAIT_SECONDS), "actual tool did not reach service call"
        deleter, deletion_outcome = launch(
            lambda: deleting["manager"].delete_session(sid), delete_thread_name)
        assert delete_entered.wait(WAIT_SECONDS), "actual delete did not reach source-store load"
        assert outcome["done"].wait(WAIT_SECONDS), "record did not refuse the held project lock"
        joined(worker)
        source, result = completed(outcome)
        rows = contract.supplements(h, pid, tid)
        held_record = h["manager"].session_store.load(sid)
        observed = {
            "classification": "OFFLINE_TWO_MANAGER_REAL_RECORD_DELETE_CONTROL",
            "order": "delete_holds_project_lock_then_record",
            "record": result, "source_check_count": len(checks),
            "supplement_count_before_delete_release": len(rows),
            "source_present_before_delete_release": held_record is not None,
            "source_turn_id": source["turn"],
        }
    finally:
        release_delete.set()
        joined(worker)
        if deleter is not None:
            joined(deleter)
    deletion = completed(deletion_outcome)
    observed.update(delete=deletion,
        source_present_after_delete=h["manager"].session_store.load(sid) is not None,
        supplement_count_after_delete=len(contract.supplements(h, pid, tid)))
    write_observation(h, "delete-first-race-observation", observed)
    assert observed["record"].get("ok") is not True and observed["record"].get("error"), (
        "TARGET_DANGLING_SOURCE: record bypassed the real deletion critical section", observed)
    assert observed["source_check_count"] == 0, "source_check must not run without acquiring the lock"
    assert observed["source_present_before_delete_release"]
    assert observed["supplement_count_before_delete_release"] == 0
    assert deletion.get("ok") is True, deletion
    assert not observed["source_present_after_delete"] and observed["supplement_count_after_delete"] == 0
    task = contract.project(h, pid).task(tid)
    assert task.instructions == contract.ORIGINAL and task.status == "queued" and not task.runs
    observed["all_behavior_assertions_passed"] = True
    write_observation(h, "delete-first-race-observation", observed)
