"""Source deletion controls. AUTHOR STATIC ONLY / NOT_RUN.

Use the reviewed permanent contract helpers; no fabricated supplement or source.
This module must be collected beside that helper, or with its tests directory
on PYTHONPATH. Importing this module does not collect the helper's 21 cases.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from urllib.parse import quote as urlquote

import pytest
import test_member_task_supplement_contract as contract


if Path(contract.__file__).resolve() != (
    contract.REPO / "kdna-work/tests/test_member_task_supplement_contract.py"
).resolve():
    raise RuntimeError("deletion control requires the permanent contract helper")

harness = contract.harness


def delete_contact(h, sid, *, via):
    """Invoke only the real deletion entry; close an otherwise detached test executor."""
    manager = h["manager"]
    engine = manager._engines.get(sid)
    status = None
    detached_cleanup = False
    try:
        if via == "rest":
            response = h["client"].delete(f"/v1/sessions/{urlquote(sid, safe='')}")
            status = response.status_code
            payload = response.json()
        elif via == "manager":
            payload = manager.delete_session(sid)
        else:
            raise AssertionError("unknown synthetic deletion path")
    finally:
        # Current successful deletion pops its engine from the manager. The
        # shared harness otherwise cannot find that owned executor at teardown.
        # This is test cleanup, not proof of product lifecycle correctness.
        if engine is not None and manager._engines.get(sid) is not engine:
            executor = getattr(engine, "executor", None)
            if executor is not None:
                executor.close()
                detached_cleanup = True
    return {"via": via, "http_status": status, "payload": payload,
            "detached_test_executor_closed": detached_cleanup}


def save_observation(h, data):
    (h["tmp"] / "source-deletion-observation.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


@pytest.mark.parametrize("via,handoff,cold", [
    pytest.param("rest", False, False, id="rest-same-task"),
    pytest.param("manager", True, True, id="manager-handoff-cold"),
])
def test_deleting_referenced_contact_keeps_source_and_task_runnable(harness, via, handoff, cold):
    h = harness
    pid, first, second, tid = contract.make_project(h)
    source, seen = contract.record_via_discovery(h, pid, first)
    rows = contract.supplements(h, pid, tid)
    assert seen["target"] == tid and len(rows) == 1
    assert rows[0]["id"] == seen["result"]["supplement_id"]
    assert rows[0]["source_session_id"] == source["sid"]
    assert rows[0]["source_turn_id"] == source["turn"]
    assert rows[0]["quote"] == contract.UPDATE
    before = contract.original_contract(h, pid)
    assert contract.project(h, pid).task(tid).status == "queued"
    assert not contract.project(h, pid).task(tid).runs

    deletion = delete_contact(h, source["sid"], via=via)
    record = h["manager"].session_store.load(source["sid"])
    data = {
        "classification": "SYNTHETIC_SCRIPTED_SOURCE_DELETION_CONTROL_NOT_MODEL_OR_UI_ACCEPTANCE",
        "stage": "real_delete_returned",
        "source": {key: source[key] for key in ("sid", "turn", "text")},
        "source_history_sha256": hashlib.sha256(
            json.dumps(source["history"], sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest(),
        "deletion": deletion,
        "source_present_after_delete": record is not None,
        "source_history_unchanged": record is not None and record.messages == source["history"],
        "task_before_delete": before,
        "task_after_delete": contract.original_contract(h, pid),
        "supplements_after_delete": contract.supplements(h, pid, tid),
        "handoff": handoff, "cold": cold,
        "task_start_attempted": False,
    }
    save_observation(h, data)
    assert deletion["http_status"] in (None, 200, 409), deletion
    payload = deletion["payload"]
    assert isinstance(payload, dict), payload
    assert record is not None, (
        "TARGET_SOURCE_LOSS: deleting a referenced member contact removed the canonical "
        "source needed by the queued task; actual deletion and task state were saved"
    )
    if payload.get("ok") is not True:
        assert payload.get("error") or payload.get("detail"), (
            "refusing deletion needs an explicit reason", deletion
        )
    assert record.messages == source["history"], "deletion must not rewrite the source"
    assert contract.original_contract(h, pid) == before, "deletion must not run or rewrite a task"
    assert contract.supplements(h, pid, tid) == rows, "deletion must not silently detach the requirement"

    if handoff:
        h["manager"].project_service().handoff_task(
            pid, tid, to=second, decided_by="user", reason="同一任务在删除请求后交接"
        )
    if cold:
        contract.restart(h)
    record = h["manager"].session_store.load(source["sid"])
    assert record is not None and record.messages == source["history"]
    assert contract.supplements(h, pid, tid) == rows
    data.update(stage="before_real_task_start", task_start_attempted=None)
    save_observation(h, data)
    result, request, rendered = contract.run_task(h, pid, tid)
    task = contract.project(h, pid).task(tid)
    data.update(stage="real_task_returned", task_start_attempted=True,
                task_result={**result, "artifact": (str(result["artifact"])
                    if isinstance(result["artifact"], Path) else result["artifact"])},
                actual_task_user_payloads=[m for m in request if m.get("role") == "user"],
                actual_input_supplement_ids=deepcopy(task.runs[-1].get("input_supplement_ids")),
                formal_approval_count=len(h["approvals"]))
    save_observation(h, data)
    assert all(token in rendered for token in (
        contract.ORIGINAL, contract.UPDATE, rows[0]["id"], source["sid"], source["turn"]
    ))
    assert task.instructions == contract.ORIGINAL
    assert task.assignee == (second if handoff else first)
    assert task.runs[-1]["input_supplement_ids"] == [rows[0]["id"]]
    assert h["manager"].session_store.load(source["sid"]).messages == source["history"]
    engine = h["manager"]._engines[result["session_id"]]
    assert not {contract.DISCOVER, contract.RECORD} & set(engine.registry.names())
    data["stage"] = "all_behavior_assertions_passed"
    save_observation(h, data)


def test_unreferenced_contact_can_still_be_deleted(harness):
    h = harness
    pid, first, _, tid = contract.make_project(h)
    sid, _ = contract.open_member(h, pid, first)
    contract.send(h, sid, "早上好。仅聊天，不追加任务要求。", "unreferenced-delete-043", [
        contract.AssistantTurn(text=contract.ACK, finish_reason="stop")
    ])
    before = contract.original_contract(h, pid)
    assert not contract.supplements(h, pid, tid)
    deletion = delete_contact(h, sid, via="rest")
    record = h["manager"].session_store.load(sid)
    data = {"classification": "UNREFERENCED_DELETE_CONTROL", "deletion": deletion,
            "source_present_after_delete": record is not None,
            "task_after_delete": contract.original_contract(h, pid)}
    save_observation(h, data)
    assert deletion["http_status"] == 200 and deletion["payload"].get("ok") is True, deletion
    assert record is None, "do not repair references by blocking deletion of all member chats"
    assert contract.original_contract(h, pid) == before
    assert not contract.supplements(h, pid, tid)
