"""阶段 10: the desktop as the first-class surface for work a phone dispatched.

Owner's direction (2026-09-19): the desktop is the core workbench, phones are an entrance --
so a task a phone sends must be **an object the desktop owns**, not something that only exists on
the phone. This file pins the four facts that make that true, and the one that keeps it honest:

1. **one store, two entries.** The desktop can dispatch a sentence too, through the same payload
   rules, the same ``DispatchedTaskStore`` and the same runner. Neither entry is the privileged
   one, and neither creates a second chain;
2. **visible, with its source and its time.** A phone task shows up in the tasks read surface with
   ``source == "mobile"`` and in the session list as the real session it ran in;
3. **operable.** ``takeover`` / ``cancel`` end a live task on the desktop's say-so, stop the
   unattended run, and are idempotent -- a task that already has an outcome keeps it;
4. **the phone is told the truth.** The outcome item says *which* outcome it was, so "the desktop
   took this over" never arrives on the phone as "here is a result".

Everything here is offline: a stub provider, no socket, no credential, and a state directory under
``tmp_path`` (never ``~/.kdnawork``).
"""

from __future__ import annotations

import asyncio
import json
import threading
import time

from coworker.conversations import ConversationStore
from coworker.mobile_relay import encode_task_payload
from coworker.provenance import ProvenanceLedger
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.sessions import SessionRecord
from coworker.server.manager import SessionManager
from coworker.tasks import (
    OUTCOME_TITLES,
    STATE_ANSWERED,
    STATE_CANCELLED,
    STATE_FAILED,
    STATE_TAKEN_OVER,
    TASK_SOURCE_DESKTOP,
    TASK_SOURCE_MOBILE,
    new_task_id,
    task_item_id,
    task_item_title,
)

STUB_REPLY = "stub-model: dispatched task completed (offline, deterministic)"


class StubProvider(ProviderClient):
    """One canned assistant turn: no network, no credential, deterministic."""

    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text=STUB_REPLY)

    def capabilities(self, model):
        return ModelCapabilities()


class HangingProvider(StubProvider):
    """A turn that stays inside the provider until the test lets it go.

    The engine runs provider calls in a worker thread (``asyncio.to_thread``), so blocking here
    leaves the event loop free -- which is exactly the situation ``takeover`` has to survive: a
    live unattended run that must be stopped by a *different* request.
    """

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def complete(self, *, model, messages, tools=None, **settings):
        self.entered.set()
        self.release.wait(timeout=15)
        return AssistantTurn(text=STUB_REPLY)


# --------------------------------------------------------------------------- #
# helpers (same shapes the phase-9 file uses)
# --------------------------------------------------------------------------- #
def _manager(tmp_path, monkeypatch, *, provider=None) -> SessionManager:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "prefs.json").write_text(
        json.dumps({"scratch_base": str(tmp_path / "sessions"), "onboarding": {"completed": True}}),
        encoding="utf-8",
    )
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    return SessionManager(workspace=tmp_path / "ws", data_dir=state, provider=provider)


def _pair_local(manager: SessionManager) -> tuple[dict, dict]:
    challenge = manager.begin_device_pairing()
    submitted = manager.submit_device_pairing(
        pairing_id=challenge["pairing_id"],
        code=challenge["code"],
        device_name="单位里的手机",
        platform="ios",
        public_key="",
    )
    assert submitted["ok"], submitted
    decision = asyncio.run(manager.decide_device_pairing(challenge["pairing_id"], approve=True))
    assert decision["ok"], decision
    return dict(decision["device"]), dict(decision["credentials"])


def _task_frame(device_id: str, token: str, task_id: str, text: str) -> dict:
    return {
        "provider": "mobile",
        "kind": "answer",
        "device_id": device_id,
        "device_token": token,
        "item_id": task_item_id(task_id),
        "resolution": encode_task_payload(task_id=task_id, text=text, nonce=task_id),
        "revision": 1,
        "client_nonce": task_id,
    }


def _pump(loop, predicate, *, seconds: float = 10.0, what: str = "condition"):
    """Run the loop until ``predicate()`` is true; fail loudly with the state that was seen."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return
        loop.run_until_complete(asyncio.sleep(0.05))
    raise AssertionError(f"timed out waiting for {what}")


def _wait_state(manager: SessionManager, task_id: str, states: set[str], loop) -> None:
    _pump(
        loop,
        lambda: (manager.tasks.get(task_id) is not None and manager.tasks.get(task_id).state in states),
        what=f"task {task_id} to reach {sorted(states)} (saw {manager.tasks.get(task_id)})",
    )


def _wait_item(manager: SessionManager, task_id: str, loop):
    _pump(
        loop,
        lambda: manager.inbox.get(task_item_id(task_id)) is not None,
        what=f"the result item of {task_id}",
    )
    return manager.inbox.get(task_item_id(task_id))


# --------------------------------------------------------------------------- #
# ① one store, two entries
# --------------------------------------------------------------------------- #
def test_the_desktop_entry_dispatches_the_same_object_the_phone_does(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    loop = asyncio.new_event_loop()
    try:
        created = loop.run_until_complete(manager.create_desktop_task("把今天的待办整理成三条"))
        assert created["ok"] is True and created["created"] is True
        task_id = created["task"]["task_id"]
        assert created["task"]["state"] == "queued"
        assert created["task"]["source"] == TASK_SOURCE_DESKTOP
        assert manager.tasks.get(task_id).device_id == ""

        _wait_state(manager, task_id, {STATE_ANSWERED, STATE_FAILED}, loop)
        record = manager.tasks.get(task_id)
        assert record.state == STATE_ANSWERED, record.error
        assert record.result_text == STUB_REPLY

        # The outcome is the same ordinary Inbox item the phone's task produces -- one projection,
        # whichever entry dispatched it.
        item = _wait_item(manager, task_id, loop)
        assert item.data["state"] == STATE_ANSWERED
        assert item.data["result"] == STUB_REPLY
        assert item.data["device_id"] == ""
        assert item.title.startswith(f"{OUTCOME_TITLES[STATE_ANSWERED]}：")

        surface = manager.tasks_view()
        assert surface["ok"] is True
        assert [t["task_id"] for t in surface["tasks"]] == [task_id]
        assert surface["counts"] == {STATE_ANSWERED: 1}
    finally:
        loop.close()


def test_the_desktop_entry_refuses_a_bad_sentence_with_the_shared_word(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    loop = asyncio.new_event_loop()
    for bad in ("", "   ", "字" * 121):
        result = loop.run_until_complete(manager.create_desktop_task(bad))
        assert result["ok"] is False, bad
        # The same vocabulary the phone's frame is refused with -- a second word for "that is not
        # a sentence" would be a second contract.
        assert result["code"] == "malformed_frame"
    loop.close()
    assert manager.tasks.list() == []


def test_the_two_entries_write_one_store_and_the_source_says_which_one(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    device, credentials = _pair_local(manager)
    loop = asyncio.new_event_loop()
    try:
        phone_task = new_task_id()
        accepted = loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(device["device_id"], credentials["access_token"], phone_task, "手机派的活")
            )
        )
        assert accepted["ok"] is True and accepted["task"]["source"] == TASK_SOURCE_MOBILE
        desktop = loop.run_until_complete(manager.create_desktop_task("桌面派的活"))
        assert desktop["ok"] is True
        _wait_state(manager, phone_task, {STATE_ANSWERED, STATE_FAILED}, loop)
        _wait_state(manager, desktop["task"]["task_id"], {STATE_ANSWERED, STATE_FAILED}, loop)

        rows = {t["task_id"]: t for t in manager.tasks_view()["tasks"]}
        assert set(rows) == {phone_task, desktop["task"]["task_id"]}
        assert rows[phone_task]["source"] == TASK_SOURCE_MOBILE
        # The phone's task carries the device it came from *by name* -- that is the "which device"
        # half of 来源, and it is a stored fact rather than something the GUI infers.
        assert rows[phone_task]["source_label"] == "单位里的手机"
        assert rows[phone_task]["device_id"] == device["device_id"]
        assert rows[desktop["task"]["task_id"]]["source"] == TASK_SOURCE_DESKTOP
        assert rows[desktop["task"]["task_id"]]["source_label"] == ""
    finally:
        loop.close()


# --------------------------------------------------------------------------- #
# ② the task is a first-class session on the desktop
# --------------------------------------------------------------------------- #
def test_a_phone_task_carries_the_thread_it_ran_in_and_a_real_transcript(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    device, credentials = _pair_local(manager)
    task_id = new_task_id()
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(device["device_id"], credentials["access_token"], task_id, "看一眼昨天的日志")
            )
        )
        _wait_state(manager, task_id, {STATE_ANSWERED, STATE_FAILED}, loop)
        _wait_item(manager, task_id, loop)

        # The read surface names the thread and the two facts a session row would need to open it
        # (the desktop's own `selectSession` takes exactly workspace + agent + id).
        row = next(t for t in manager.tasks_view()["tasks"] if t["task_id"] == task_id)
        assert row["session_id"] == f"__task__{task_id}"
        assert row["session_workspace"] == str(tmp_path / "ws")
        assert row["session_agent"]

        # The thread is a real session, with a real transcript the desktop can read.
        messages = manager.session_messages(f"__task__{task_id}")
        assert [m["content"] for m in messages if m["role"] == "user"] == ["看一眼昨天的日志"]
        assert any(m["role"] == "assistant" and m["content"] == STUB_REPLY for m in messages)
        # ...and its own record says where it came from (a stored fact, not an inference).
        record = manager.session_store.load(f"__task__{task_id}")
        assert record.origin == TASK_SOURCE_MOBILE
        assert record.origin_label == "单位里的手机"
    finally:
        loop.close()


def test_the_session_list_still_hides_every_internal_thread(tmp_path, monkeypatch):
    """Stage 10 added no row to 最近: a task's thread is internal like an automation run's, and the
    desktop reaches it through the 派活 list (which is why that list carries the thread's path)."""
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    store: ConversationStore = manager.session_store
    store.save(
        SessionRecord(
            session_id="__run__r1",
            workspace=str(tmp_path / "ws"),
            model="stub",
            mode="code",
            messages=[{"role": "user", "content": "scheduled"}],
        )
    )
    store.save(
        SessionRecord(
            session_id="__task__t0123456789ab",
            workspace=str(tmp_path / "ws"),
            model="stub",
            mode="code",
            messages=[{"role": "user", "content": "dispatched"}],
        )
    )
    assert manager.list_sessions() == []


# --------------------------------------------------------------------------- #
# ③ operable: takeover / cancel
# --------------------------------------------------------------------------- #
def test_takeover_stops_a_running_task_and_the_phone_learns_it_was_a_takeover(tmp_path, monkeypatch):
    provider = HangingProvider()
    manager = _manager(tmp_path, monkeypatch, provider=provider)
    device, credentials = _pair_local(manager)
    task_id = new_task_id()
    loop = asyncio.new_event_loop()
    try:
        accepted = loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(device["device_id"], credentials["access_token"], task_id, "把周报写出来")
            )
        )
        assert accepted["ok"] is True
        _pump(loop, provider.entered.is_set, what="the unattended run to reach the model")
        _wait_state(manager, task_id, {"running"}, loop)

        result = loop.run_until_complete(manager.takeover_task(task_id))
        assert result["ok"] is True and result["changed"] is True
        assert result["task"]["state"] == STATE_TAKEN_OVER
        assert manager.tasks.get(task_id).handled_by == "desktop"
        assert manager.task_runner.running() == []

        item = _wait_item(manager, task_id, loop)
        # The phone reads a *takeover*, spelled in the home's own words -- never "here is a result".
        assert item.title.startswith(f"{OUTCOME_TITLES[STATE_TAKEN_OVER]}：")
        assert item.data["state"] == STATE_TAKEN_OVER
        assert item.data["handled_by"] == "desktop"
        assert item.body == ""

        # Let the stopped turn finish in its worker thread: a late answer must not overwrite the
        # owner's own decision.
        provider.release.set()
        for _ in range(20):
            loop.run_until_complete(asyncio.sleep(0.05))
        assert manager.tasks.get(task_id).state == STATE_TAKEN_OVER
        assert manager.tasks.get(task_id).result_text == ""
    finally:
        provider.release.set()
        loop.close()


def test_cancel_records_the_task_as_dropped_and_tells_the_phone(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    device, credentials = _pair_local(manager)
    task_id = new_task_id()
    loop = asyncio.new_event_loop()
    try:
        accepted = loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(device["device_id"], credentials["access_token"], task_id, "算了")
            )
        )
        assert accepted["ok"] is True
        result = loop.run_until_complete(manager.cancel_task(task_id))
        assert result["ok"] is True
        assert result["task"]["state"] == STATE_CANCELLED
        item = _wait_item(manager, task_id, loop)
        assert item.title.startswith(f"{OUTCOME_TITLES[STATE_CANCELLED]}：")
        assert item.data["state"] == STATE_CANCELLED
        # Let the stopped run finish unwinding before the loop goes away.
        for _ in range(10):
            loop.run_until_complete(asyncio.sleep(0.02))
    finally:
        loop.close()


def _parked_desktop_task(manager, workspace):
    task_id = new_task_id()
    session_id = f"__task__{task_id}"
    manager.tasks.accept(task_id=task_id, text="Write an announcement.", device_id="")
    manager.tasks.mark_running(task_id, session_id=session_id)
    manager.session_store.save(SessionRecord(
        session_id=session_id, workspace=str(workspace), model="stub", agent="code",
        mode="interactive", messages=[{"role": "user", "content": "Write an announcement."}],
    ))
    target = workspace / "notice.md"
    target.write_text("# Published draft\n", encoding="utf-8")
    ledger = ProvenanceLedger(session_id=session_id, root=manager.data_dir / "provenance")
    assert ledger.record_write(tool="write_file", path=target.name, target=target, step=1)
    denied = manager.inbox.add_approval(session_id, "Run a command", tool_call_id="denied")
    manager.inbox.resolve(denied.id, "deny", via="in-app")
    overwrite = manager.inbox.add_approval(session_id, "Overwrite draft", tool_call_id="overwrite",
        data={"tool": "write_file", "arguments": {"path": target.name, "overwrite": True, "content": "different"}})
    return task_id, session_id, target, denied, overwrite


def test_parked_dispatch_reports_waiting_and_saved_versions_without_a_result(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    task_id, session_id, target, _, overwrite = _parked_desktop_task(manager, tmp_path / "ws")
    (target.parent / "unrelated.txt").write_text("Unrelated file.", encoding="utf-8")

    row = manager.tasks_view()["tasks"][0]
    detail = manager.task_detail(task_id)["task"]
    assert row["state"] == detail["state"] == "running" and detail["result"] == ""
    assert row["pending_prompt"] == detail["pending_prompt"] == {
        "id": overwrite.id, "kind": "approval", "path": "notice.md", "overwrite": True,
    }
    assert [(entry["path"], entry["history_status"]) for entry in detail["saved_artifacts"]] == [
        ("notice.md", "recorded"),
    ]
    assert manager.checked_task_artifact(session_id, "notice.md")["bytes"] == target.read_bytes()
    asyncio.run(manager.aclose())


async def test_cancelled_dispatch_retires_cold_approval_without_replaying_or_losing_files(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    task_id, session_id, target, denied, overwrite = _parked_desktop_task(manager, tmp_path / "ws")
    original = target.read_bytes()
    other = manager.inbox.add_approval("other-session", "Keep waiting")

    async def unexpected_resume(*args, **kwargs):
        raise AssertionError("a stopped dispatch must never resume")

    monkeypatch.setattr(manager, "_durable_resume", unexpected_resume)
    result = await manager.cancel_task(task_id)
    assert result["changed"] and result["task"]["state"] == STATE_CANCELLED
    assert result["task"]["attempts"] == 1 and not result["task"]["result"]
    assert manager.inbox.get(overwrite.id).state == "resolved"
    assert manager.inbox.get(overwrite.id).resolved_via == "task-stop"
    assert manager.inbox.get(denied.id).resolution == "deny"
    assert manager.inbox.get(denied.id).resolved_via == "in-app"
    assert manager.inbox.get(other.id).state == "pending"
    assert not await manager.resolve_inbox(overwrite.id, "once", via="in-app")
    assert target.read_bytes() == original
    assert manager.checked_task_artifact(session_id, target.name)["bytes"] == original
    assert manager.inbox.get(task_item_id(task_id)).data["state"] == STATE_CANCELLED
    await manager.aclose()

    reopened = _manager(tmp_path, monkeypatch, provider=StubProvider())
    detail = reopened.task_detail(task_id)["task"]
    assert detail["state"] == STATE_CANCELLED and not detail.get("pending_prompt")
    assert detail["saved_artifacts"][0]["name"] == "notice.md"
    assert reopened.checked_task_artifact(session_id, target.name)["bytes"] == original
    assert reopened.inbox.get(overwrite.id).resolved_via == "task-stop"
    await reopened.aclose()


async def test_cancelled_dispatch_reconciles_an_old_pending_card_and_skips_an_already_answered_resume(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    task_id, session_id, _, denied, overwrite = _parked_desktop_task(manager, tmp_path / "ws")
    approved = manager.inbox.add_approval(session_id, "An earlier approved step", tool_call_id="approved")
    manager.inbox.resolve(approved.id, "once", via="in-app")
    # The previous release could commit the cancellation with an outstanding prompt.
    manager.tasks.mark_cancelled(task_id)
    await manager.aclose()

    reopened = _manager(tmp_path, monkeypatch, provider=StubProvider())
    assert reopened.inbox.get(overwrite.id).resolved_via == "task-stop"
    assert reopened.inbox.get(denied.id).resolution == "deny"
    assert reopened.inbox.get(approved.id).resolution == "once"
    engine_lookups = []
    monkeypatch.setattr(reopened, "get_engine", lambda *args, **kwargs: engine_lookups.append(args))
    assert reopened.try_mark_running(session_id)
    await reopened._durable_resume(reopened.inbox.get(approved.id), claimed=True)
    assert not reopened.is_running(session_id)
    assert engine_lookups == []
    await reopened.aclose()


def test_the_two_actions_are_idempotent_and_never_rewrite_an_outcome(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    device, credentials = _pair_local(manager)
    task_id = new_task_id()
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(device["device_id"], credentials["access_token"], task_id, "一句话")
            )
        )
        _wait_state(manager, task_id, {STATE_ANSWERED, STATE_FAILED}, loop)
        settled = manager.tasks.get(task_id).state

        taken = loop.run_until_complete(manager.takeover_task(task_id))
        assert taken["ok"] is True and taken["changed"] is False and taken["stopped"] is False
        assert taken["task"]["state"] == settled
        dropped = loop.run_until_complete(manager.cancel_task(task_id))
        assert dropped["ok"] is True and dropped["changed"] is False
        assert dropped["task"]["state"] == settled

        missing = loop.run_until_complete(manager.takeover_task("t000000000000"))
        assert missing["ok"] is False and missing["code"] == "unknown_item"
    finally:
        loop.close()


# --------------------------------------------------------------------------- #
# ④ the outcome words both ends spell
# --------------------------------------------------------------------------- #
def test_every_terminal_state_has_one_word_and_the_title_is_bounded():
    assert set(OUTCOME_TITLES) == {STATE_ANSWERED, STATE_FAILED, STATE_TAKEN_OVER, STATE_CANCELLED}
    title = task_item_title(STATE_TAKEN_OVER, "  " + "字" * 120)
    assert title.startswith(f"{OUTCOME_TITLES[STATE_TAKEN_OVER]}：")
    # The label is never the part that gets truncated away by a long instruction.
    assert title.count("字") == 60
    assert "字" * 61 not in title
    # A state with no word keeps the pre-stage-10 title (a live task's item says nothing extra).
    assert task_item_title("running", "还在跑") == "还在跑"
    assert task_item_title("running", "") == ""
