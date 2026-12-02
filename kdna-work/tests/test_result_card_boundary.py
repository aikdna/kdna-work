"""Delivery state and identity gates, without certifying artifact provenance."""

import threading

import pytest

from coworker.conversations import ConversationStore
from coworker.engine import TurnEngine
from coworker.goals.core import GoalStore
from coworker.goals.result_card import build_result_card
from coworker.goals.tools import goal_tools
from coworker.permissions import PermissionEngine
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.sessions import SessionRecord
from coworker.tools import ToolRegistry


NON_DONE = ["DRAFT", "PLAN", "EXECUTE", "VERIFY", "REVIEW", "BLOCKED",
            "EXHAUSTED", "CANCELLED", "MISSING"]


class OfflineProvider(ProviderClient):
    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, **kwargs):
        raise AssertionError("This boundary test must not call a model")


def make_goal(tmp_path, state="DONE"):
    store = GoalStore(tmp_path / "workspace")
    created = store.create("Deliver a local file", {
        "desired_end_state": "a checked output", "verification_evidence": "check output",
    })
    assert created["ok"]
    gid = created["goal"]["goal_id"]
    if state == "MISSING":
        assert store.delete(gid)
    elif state == "CANCELLED":
        assert store.cancel(gid, "User stopped this task")["ok"]
    elif state != "DRAFT":
        assert store.activate(gid)["ok"]
        if state in {"BLOCKED", "EXHAUSTED"}:
            assert store.advance(gid, state)["ok"]
        else:
            for phase in ["EXECUTE", "VERIFY", "REVIEW", "DONE"]:
                if store.get(gid)["state"] == state:
                    break
                assert store.advance(gid, phase,
                                     evidence={"kind": "command", "exit_code": 0})["ok"]
    return store, gid


def emit(store, gid, sink, full=True):
    tool = next(t for t in goal_tools(store, message_sink=sink.append)
                if t.__name__ == "emit_result_card")
    fields = {"artifact_path": "result.svg", "receipt_path": "receipt.json",
              "gate_result": "passed"} if full else {}
    return tool(gid, "Delivery summary", **fields)


@pytest.mark.parametrize("state", NON_DONE)
@pytest.mark.parametrize("direct", [False, True])
def test_non_done_refusal_has_no_delivery_or_persistent_side_effects(tmp_path, state, direct):
    store, gid = make_goal(tmp_path, state)
    before = store._path(gid).read_bytes() if store.get(gid) else None
    sink = []
    result = store.mark_result_card(gid) if direct else emit(store, gid, sink)
    assert result["ok"] is False
    assert result.get("error")
    assert sink == []
    after = store._path(gid).read_bytes() if store.get(gid) else None
    assert after == before


@pytest.mark.parametrize("full", [False, True])
def test_done_card_identity_survives_save_and_reopen(tmp_path, full):
    store, gid = make_goal(tmp_path)
    sink = []
    result = emit(store, gid, sink, full)
    assert result["ok"] is True
    assert result["card"]["goal_id"] == gid
    assert result["card"]["degraded"] is (not full)
    assert sink == [{"role": "result", **result["card"]}]
    assert store.get(gid)["result_card_emitted_at"]
    with_store = ConversationStore(tmp_path / "conversations")
    try:
        with_store.save(SessionRecord("delivery", str(tmp_path), "offline", "chat",
                                      messages=sink))
    finally:
        with_store.close()
    reopened = ConversationStore(tmp_path / "conversations")
    try:
        assert reopened.load("delivery").messages == sink
    finally:
        reopened.close()


def test_store_refusal_prevents_delivery(tmp_path, monkeypatch):
    store, gid = make_goal(tmp_path)
    before = store._path(gid).read_bytes()
    failure = {"ok": False, "error": "store refused marker"}
    monkeypatch.setattr(store, "mark_result_card", lambda _: failure)
    sink = []
    assert emit(store, gid, sink) == failure
    assert sink == [] and store._path(gid).read_bytes() == before


@pytest.mark.parametrize("change", ["delete", "invalidate"])
def test_change_after_initial_read_is_rechecked_before_delivery(tmp_path, monkeypatch, change):
    store, gid = make_goal(tmp_path)
    original = store.mark_result_card

    def changed(goal_id):
        if change == "delete":
            assert store.delete(goal_id)
        else:
            goal = store.get(goal_id)
            goal["state"] = "CANCELLED"
            store._write(goal)
        return original(goal_id)

    monkeypatch.setattr(store, "mark_result_card", changed)
    sink = []
    assert emit(store, gid, sink)["ok"] is False
    assert sink == []
    goal = store.get(gid)
    assert goal is None if change == "delete" else not goal.get("result_card_emitted_at")


def test_repeated_done_marker_is_idempotent(tmp_path):
    store, gid = make_goal(tmp_path)
    assert store.mark_result_card(gid)["ok"]
    before = store._path(gid).read_bytes()
    assert store.mark_result_card(gid)["ok"]
    assert store._path(gid).read_bytes() == before


def test_store_holds_same_instance_lock_across_marker_read_and_write(tmp_path, monkeypatch):
    store, gid = make_goal(tmp_path)
    observed = []
    for name in ("_read", "_append_audit", "_write"):
        original = getattr(store, name)

        def checked(*args, _name=name, _original=original, **kwargs):
            observed.append((_name, store._lock._is_owned()))
            return _original(*args, **kwargs)

        monkeypatch.setattr(store, name, checked)
    assert store.mark_result_card(gid)["ok"]
    assert observed and all(owned for _, owned in observed), observed


def test_same_instance_delete_cannot_resurrect_marked_goal(tmp_path, monkeypatch):
    store, gid = make_goal(tmp_path)
    original = store._read
    read_done, release, delete_done = threading.Event(), threading.Event(), threading.Event()
    errors = []

    def paused_read(goal_id):
        goal = original(goal_id)
        read_done.set()
        if not release.wait(2):
            raise TimeoutError("marker test was not released")
        return goal

    def mark():
        try:
            store.mark_result_card(gid)
        except Exception as exc:
            errors.append(exc)

    def delete():
        try:
            store.delete(gid)
        except Exception as exc:
            errors.append(exc)
        finally:
            delete_done.set()

    monkeypatch.setattr(store, "_read", paused_read)
    marker = threading.Thread(target=mark)
    deleter = threading.Thread(target=delete)
    marker.start()
    assert read_done.wait(1)
    deleter.start()
    try:
        deleted_during_marker = delete_done.wait(0.1)
    finally:
        release.set()
        marker.join(2)
        deleter.join(2)
    assert not errors and not marker.is_alive() and not deleter.is_alive()
    assert not deleted_during_marker
    assert original(gid) is None


def test_legacy_unbound_card_reopens_without_entering_provider_context(tmp_path):
    legacy = {"role": "result", **build_result_card(None, "Legacy delivery", explicit={
        "artifact_path": "old.svg", "receipt_path": "old.json", "gate_result": "passed",
    })}
    assert "goal_id" not in legacy and not legacy["degraded"]
    messages = [{"role": "user", "content": "Original request"}, legacy]
    store = ConversationStore(tmp_path / "conversations")
    try:
        store.save(SessionRecord("legacy", str(tmp_path), "offline", "chat", messages=messages))
        restored = store.load("legacy").messages
    finally:
        store.close()
    assert restored == messages
    engine = TurnEngine(provider=OfflineProvider(), registry=ToolRegistry(), model="offline",
                        permissions=PermissionEngine(workspace_root=tmp_path), messages=restored)
    engine.compaction_settings = lambda: {"enabled": False}
    assert engine._outbound_messages() == messages[:1]
    assert engine.messages == messages
