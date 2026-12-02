"""阶段 9: dispatched tasks — the payload, the state machine, and the four gates they pass.

What this file pins, in order of how badly each one would hurt if it stopped being true:

1. **a task is not a second door.** A dispatched frame goes through ``accept_mobile_frame``, so an
   unpaired or revoked device is refused by the device authority *before* the payload is even
   looked at. There is no task-specific authorization;
2. **one nonce, one execution.** A retried frame returns the task that already exists; a reused
   nonce under a different task id is refused by name. Neither runs the sentence twice;
3. **the state words are the home's.** ``queued`` means "we have it and have not started";
   ``answered``/``failed`` come from the turn, and a run that produced no text is a failure rather
   than an empty success;
4. **a task is content, so the sealed edge is where it belongs.** The plaintext boundary refuses
   content-bearing names by construction, and the sealed path gets its own end-to-end case.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import pytest

from coworker.automation import Schedule, ScheduledTask
from coworker.automation.store import TaskStore as AutomationStore
from coworker.edge import DIRECTION_TO_DESKTOP, EdgeKeyRing, EdgeParty, seal_content_frame
from coworker.edge.service import encode_bundle
from coworker.edge.wire import b64u_encode, is_sealed
from coworker.home.runner import HeadlessHome
from coworker.mobile_relay import decode_task_payload, encode_task_payload
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager
from coworker.tasks import (
    DispatchedTaskStore,
    TaskRefused,
    check_task_payload,
    new_task_id,
    task_id_from_item_id,
    task_item_id,
)

STUB_REPLY = "stub-model: dispatched task completed (offline, deterministic)"


class StubProvider(ProviderClient):
    """One canned assistant turn: no network, no credential, deterministic."""

    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text=STUB_REPLY)

    def capabilities(self, model):
        return ModelCapabilities()


class SilentProvider(ProviderClient):
    """A turn that produces no assistant text at all."""

    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="")

    def capabilities(self, model):
        return ModelCapabilities()


class RecordingCloud:
    """An outbound hub that records instead of connecting (the ``OutboundRelay`` port)."""

    def __init__(self) -> None:
        self.frames: list[dict] = []

    def state(self) -> str:
        return "live"

    async def send(self, frame: dict) -> bool:
        self.frames.append(json.loads(json.dumps(frame, default=str)))
        return True


def _attach_relay(manager: SessionManager, cloud: RecordingCloud) -> None:
    """Make the manager behave as if a mobile relay socket were configured and live.

    Two questions, two hooks: ``_outbound_hub`` is where frames are written, and ``_inbox_channel_wired``
    independently asks whether the relay is configured at all. A test that only set the first would
    see every delivery recorded ``unwired`` -- which is exactly the honest answer for "no relay",
    so the fixture has to say both.
    """
    manager.mobile_relay._hub_provider = lambda: cloud  # noqa: SLF001 -- the port, not the state
    manager._mobile_relay_hub = cloud  # noqa: SLF001 -- same seam the manager sets on connect


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _manager(tmp_path, monkeypatch, *, provider=None, edge_mode: str = "plain") -> SessionManager:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KDNWORK_EDGE_MODE", edge_mode)
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "prefs.json").write_text(
        json.dumps({"scratch_base": str(tmp_path / "sessions"), "onboarding": {"completed": True}}),
        encoding="utf-8",
    )
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    return SessionManager(workspace=tmp_path / "ws", data_dir=state, provider=provider)


def _pair_local(manager: SessionManager, *, public_key: str = "") -> tuple[dict, dict]:
    """Pair one device through the real three-step flow. Returns (device, credentials)."""
    challenge = manager.begin_device_pairing()
    submitted = manager.submit_device_pairing(
        pairing_id=challenge["pairing_id"],
        code=challenge["code"],
        device_name="单位里的手机",
        platform="ios",
        public_key=public_key,
    )
    assert submitted["ok"], submitted
    decision = asyncio.run(manager.decide_device_pairing(challenge["pairing_id"], approve=True))
    assert decision["ok"], decision
    return dict(decision["device"]), dict(decision["credentials"])


def _task_frame(device_id: str, token: str, task_id: str, text: str, *, nonce: str = "") -> dict:
    return {
        "provider": "mobile",
        "kind": "answer",
        "device_id": device_id,
        "device_token": token,
        "item_id": task_item_id(task_id),
        "resolution": encode_task_payload(task_id=task_id, text=text, nonce=nonce),
        "revision": 1,
        "client_nonce": nonce or task_id,
    }


def _party(ring: EdgeKeyRing, name: str) -> EdgeParty:
    primary = ring.primary
    return EdgeParty(
        signer_id=name,
        identity_ikm=ring.identity_private_ikm(),
        dh_ikm=primary.ikm,
        epoch=primary.epoch,
        epoch_until=int(ring.now() + ring.window_seconds),
    )


def _wait_terminal(manager: SessionManager, task_id: str, loop, *, seconds: float = 10.0) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        record = manager.tasks.get(task_id)
        if record is not None and record.state in {"answered", "failed"}:
            return
        loop.run_until_complete(asyncio.sleep(0.05))
    raise AssertionError(f"task {task_id} never finished: {manager.tasks.get(task_id)}")


def _wait_projection(manager: SessionManager, task_id: str, loop, *, seconds: float = 10.0):
    """The result item the settle callback deposits once the run is over.

    Waited for explicitly rather than assumed: the item is written by a done-callback on the run
    job, so "the record is answered" and "the phone can see it" are two instants, and a test that
    conflated them would be flaky in exactly the way the phone would be broken.
    """
    deadline = time.time() + seconds
    while time.time() < deadline:
        item = manager.inbox.get(task_item_id(task_id))
        if item is not None:
            return item
        loop.run_until_complete(asyncio.sleep(0.05))
    raise AssertionError(f"task {task_id} never produced a result item")


# --------------------------------------------------------------------------- #
# the payload
# --------------------------------------------------------------------------- #
def test_the_task_id_shape_is_the_same_on_both_sides_of_the_prefix():
    task_id = new_task_id()
    assert task_id_from_item_id(task_item_id(task_id)) == task_id
    # Anything that does not name one of our tasks is not a task, so an ordinary answer keeps its
    # ordinary meaning -- the namespace cannot swallow somebody else's item.
    for value in ("", "task:", "task:tZZ", "task:t0123456789ab!", "t0123456789ab", "item-1"):
        assert task_id_from_item_id(value) == "", value


def test_the_payload_check_refuses_every_malformed_shape_by_name():
    task_id = new_task_id()
    good = {"v": 1, "task_id": task_id, "text": "看看今天的日程", "nonce": "n1"}
    assert check_task_payload(good) == (True, "", "")
    cases = [
        ("not an object", ["no"]),
        ("wrong version", {**good, "v": 2}),
        ("bad id", {**good, "task_id": "tnot-hex"}),
        ("id is not a string", {**good, "task_id": 7}),
        ("empty sentence", {**good, "text": "   "}),
        ("text is not a string", {**good, "text": {"a": 1}}),
        ("too long", {**good, "text": "字" * 121}),
        ("long nonce", {**good, "nonce": "y" * 65}),
        ("undeclared field", {**good, "extra": 1}),
    ]
    for name, payload in cases:
        ok, code, reason = check_task_payload(payload)
        assert ok is False, name
        assert code == "malformed_frame", name
        assert reason, name


def test_the_encoder_and_decoder_round_trip_and_ignore_non_tasks():
    task_id = new_task_id()
    encoded = encode_task_payload(task_id=task_id, text="看一下昨天的日志", nonce="n-1")
    assert decode_task_payload(encoded) == {
        "v": 1,
        "task_id": task_id,
        "text": "看一下昨天的日志",
        "nonce": "n-1",
    }
    # An ordinary answer is not a task payload; the dispatcher must treat it as an answer.
    for value in ("allow", "", "  ", "[1,2]", "not json"):
        assert decode_task_payload(value) is None


# --------------------------------------------------------------------------- #
# the store
# --------------------------------------------------------------------------- #
def test_the_store_is_idempotent_by_task_and_by_nonce(tmp_path):
    store = DispatchedTaskStore(tmp_path / "tasks.json")
    task_id = new_task_id()
    record, created = store.accept(task_id=task_id, text="一句话", device_id="d1", nonce="n1")
    assert created is True and record.state == "queued"
    again, created_again = store.accept(task_id=task_id, text="一句话", device_id="d1", nonce="n1")
    assert created_again is False and again.task_id == task_id
    # A changed task id is not an exact retry. Reject rather than hand back another record.
    with pytest.raises(TaskRefused) as refused:
        store.accept(task_id=new_task_id(), text="另一句", device_id="d1", nonce="n1")
    assert refused.value.code == "duplicate_answer"
    assert store.peek_by_nonce("d1", "n1") is not None
    assert store.peek_by_nonce("d2", "n1") is None
    assert store.peek_by_nonce("d1", "") is None


def test_the_store_records_the_lifecycle_and_never_downgrades_a_terminal_state(tmp_path):
    path = tmp_path / "tasks.json"
    store = DispatchedTaskStore(path)
    task_id = new_task_id()
    store.accept(task_id=task_id, text="一句话", device_id="d1")
    assert store.mark_running(task_id, session_id="__task__x").state == "running"
    assert store.get(task_id).attempts == 1
    assert store.mark_answered(task_id, result_text="结果").state == "answered"
    # A late "running" report cannot walk the record backwards.
    assert store.mark_running(task_id).state == "answered"

    reloaded = DispatchedTaskStore(path)
    assert reloaded.get(task_id).state == "answered"
    assert reloaded.get(task_id).result_text == "结果"
    assert reloaded.snapshot()["by_state"] == {"answered": 1}


def test_the_store_file_is_written_with_the_owner_only_permissions(tmp_path):
    path = tmp_path / "tasks.json"
    store = DispatchedTaskStore(path)
    store.accept(task_id=new_task_id(), text="一句话", device_id="d1")
    assert path.is_file()
    assert (path.stat().st_mode & 0o777) == 0o600


# --------------------------------------------------------------------------- #
# the gates
# --------------------------------------------------------------------------- #
def test_an_unknown_device_cannot_dispatch_a_task(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch)
    task_id = new_task_id()
    result = asyncio.run(
        manager.accept_mobile_frame(_task_frame("nobody", "nope", task_id, "一句话"))
    )
    assert result["ok"] is False
    assert result["code"] in {"unknown_device", "invalid_token"}
    assert manager.tasks.get(task_id) is None


def test_a_revoked_device_cannot_dispatch(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch)
    device, credentials = _pair_local(manager)
    manager.devices.revoke(device["device_id"], reason="测试")
    task_id = new_task_id()
    result = asyncio.run(
        manager.accept_mobile_frame(
            _task_frame(device["device_id"], credentials["access_token"], task_id, "一句话")
        )
    )
    assert result["ok"] is False
    assert result["code"] == "device_revoked"
    assert manager.tasks.get(task_id) is None


def test_a_pairing_hint_may_not_smuggle_a_task_field(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch)
    result = asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": "pair_request",
                "pairing_id": "p-1",
                "device_name": "x",
                "resolution": encode_task_payload(task_id=new_task_id(), text="一句话"),
            }
        )
    )
    assert result["ok"] is False
    assert result["code"] == "frame_not_allowed"
    assert manager.tasks.list() == []


def test_a_plaintext_frame_may_not_carry_a_content_field(tmp_path, monkeypatch):
    """The refusal that makes "dispatch needs the sealed edge" a fact rather than a preference."""
    manager = _manager(tmp_path, monkeypatch)
    device, credentials = _pair_local(manager)
    leaked = {**_task_frame(device["device_id"], credentials["access_token"], new_task_id(), "一句话"), "text": "一句话"}
    result = asyncio.run(manager.accept_mobile_frame(leaked))
    assert result["ok"] is False
    assert result["code"] == "content_not_allowed"
    assert manager.tasks.list() == []


# --------------------------------------------------------------------------- #
# acceptance: dispatch → execute → result
# --------------------------------------------------------------------------- #
def test_a_dispatched_task_runs_and_its_result_lands_in_the_inbox(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    device, credentials = _pair_local(manager)
    task_id = new_task_id()
    frame = _task_frame(
        device["device_id"], credentials["access_token"], task_id, "把今天的待办整理成三条"
    )

    loop = asyncio.new_event_loop()
    try:
        accepted = loop.run_until_complete(manager.accept_mobile_frame(frame))
        assert accepted["ok"] is True and accepted["created"] is True
        assert accepted["task"]["state"] == "queued"
        _wait_terminal(manager, task_id, loop)
        record = manager.tasks.get(task_id)
        assert record.state == "answered", record.error
        assert record.result_text == STUB_REPLY

        # ... and the outcome is an ordinary Inbox item addressed to the dispatching device, which
        # is what puts it on the phone over the transport that was already wired.
        item = _wait_projection(manager, task_id, loop)
        assert item.data["state"] == "answered"
        assert item.data["result"] == STUB_REPLY

        # A second delivery of the same frame does not run the sentence again.
        again = loop.run_until_complete(manager.accept_mobile_frame(frame))
        assert again["ok"] is True and again["created"] is False
        assert manager.tasks.get(task_id).attempts == 1
    finally:
        loop.close()


def test_an_empty_turn_is_a_failure_not_an_empty_answer(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=SilentProvider())
    device, credentials = _pair_local(manager)
    task_id = new_task_id()
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(device["device_id"], credentials["access_token"], task_id, "一句话")
            )
        )
        _wait_terminal(manager, task_id, loop)
        record = manager.tasks.get(task_id)
        assert record.state == "failed"
        assert record.failure_kind == "empty_result"
        assert "没有产出任何回答文本" in record.error
    finally:
        loop.close()


def test_the_same_nonce_under_a_different_task_id_is_refused_by_name(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    device, credentials = _pair_local(manager)
    task_id = new_task_id()
    loop = asyncio.new_event_loop()
    try:
        first = loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(
                    device["device_id"], credentials["access_token"], task_id, "一句话", nonce="n-7"
                )
            )
        )
        assert first["ok"] is True
        second = loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(
                    device["device_id"],
                    credentials["access_token"],
                    new_task_id(),
                    "另一句话",
                    nonce="n-7",
                )
            )
        )
        assert second["ok"] is False and second["code"] == "duplicate_answer"
        assert task_id not in json.dumps(second)
        assert len(manager.tasks.list()) == 1
        # The first dispatch still owns a real turn; settle it before closing this test loop.
        _wait_terminal(manager, task_id, loop)
        _wait_projection(manager, task_id, loop)
    finally:
        loop.close()


# --------------------------------------------------------------------------- #
# the sealed edge
# --------------------------------------------------------------------------- #
def test_a_sealed_task_from_a_paired_phone_dispatches_and_runs(tmp_path, monkeypatch):
    """The encrypted edge, end to end inside one process: seal → four gates → run → result."""
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider(), edge_mode="sealed")
    # The phone's own edge material -- a stable identity plus one epoch key. It is what the pairing
    # hint publishes, so the desktop can verify the sealing signature on every later frame.
    phone = EdgeKeyRing(identity_ikm=b"\x71" * 32, window_seconds=96 * 3600.0)
    bundle = encode_bundle(phone.identity_public, phone.primary.public)
    device, credentials = _pair_local(manager, public_key=bundle)
    assert manager.edge.enabled is True

    task_id = new_task_id()
    inner = {
        "kind": "answer",
        "device_id": device["device_id"],
        "device_token": credentials["access_token"],
        "item_id": task_item_id(task_id),
        "resolution": encode_task_payload(
            task_id=task_id, text="把今天的待办整理成三条", nonce="n9"
        ),
        "revision": 1,
        "client_nonce": "n9",
    }
    recipient = manager.edge.ring.primary.ikm  # the desktop's epoch private key
    from coworker.edge import crypto as edge_crypto

    recipient_public = edge_crypto.derive_public(recipient)
    sealed = seal_content_frame(
        inner,
        {
            "provider": "mobile",
            "device_id": device["device_id"],
            "device_token": credentials["access_token"],
            "item_id": inner["item_id"],
            "revision": 1,
            "client_nonce": "n9",
        },
        party=_party(phone, "phone"),
        recipient_public=recipient_public,
        direction=DIRECTION_TO_DESKTOP,
    )
    assert is_sealed(sealed)

    loop = asyncio.new_event_loop()
    try:
        result = loop.run_until_complete(manager.accept_mobile_frame(sealed))
        assert result["ok"] is True, result
        assert result["created"] is True
        _wait_terminal(manager, task_id, loop)
        assert manager.tasks.get(task_id).state == "answered"
    finally:
        loop.close()

    # Tampering with a routing field is refused by name rather than dispatched: the AAD covers it.
    tampered = {**sealed, "item_id": task_item_id(new_task_id())}
    loop = asyncio.new_event_loop()
    try:
        refused = loop.run_until_complete(manager.accept_mobile_frame(tampered))
    finally:
        loop.close()
    assert refused["ok"] is False
    assert refused["code"] == "edge_unauthenticated"


def test_the_sealed_result_frame_carries_the_task_identity_back_to_the_phone(tmp_path, monkeypatch):
    """The reply half: the outcome is an item whose id *is* the task, and it leaves sealed."""
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider(), edge_mode="sealed")
    phone = EdgeKeyRing(identity_ikm=b"\x73" * 32, window_seconds=96 * 3600.0)
    bundle = encode_bundle(phone.identity_public, phone.primary.public)
    device, credentials = _pair_local(manager, public_key=bundle)
    task_id = new_task_id()
    cloud = RecordingCloud()
    # The relay has to look configured *before* the task finishes: a result deposited while it was
    # not is recorded `unwired` (the honest state) and R6 dedup stops a later second attempt.
    _attach_relay(manager, cloud)

    loop = asyncio.new_event_loop()
    try:
        accepted = loop.run_until_complete(
            manager.accept_mobile_frame(
                _task_frame(
                    device["device_id"], credentials["access_token"], task_id, "整理一下待办"
                )
            )
        )
        assert accepted["ok"] is True, accepted
        _wait_terminal(manager, task_id, loop)
        item = _wait_projection(manager, task_id, loop)
        records = loop.run_until_complete(manager.mirror_inbox_item(item))
    finally:
        loop.close()

    assert item.data["task_id"] == task_id
    assert item.data["state"] == "answered"
    assert item.data["result"] == STUB_REPLY
    assert any(record.channel == "mobile" for record in records)
    assert any(is_sealed(frame) for frame in cloud.frames)


def test_sealed_mode_refuses_a_device_that_never_published_an_edge_key(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider(), edge_mode="sealed")
    device, credentials = _pair_local(manager)  # no bundle in the pairing hint
    task_id = new_task_id()
    sealed = {
        "enc": "sealed/1",
        "kind": "answer",
        "device_id": device["device_id"],
        "device_token": credentials["access_token"],
        "item_id": task_item_id(task_id),
        "epoch": "e1",
        "kdh": b64u_encode(b"d" * 32),
        "ksig": b64u_encode(b"s" * 64),
        "eph": b64u_encode(b"e" * 32),
        "ct": b64u_encode(b"ciphertext"),
    }
    result = asyncio.run(manager.accept_mobile_frame(sealed))
    assert result["ok"] is False
    assert result["code"] == "edge_unauthenticated"
    assert "未公布边缘密钥" in result["error"]
    assert manager.tasks.list() == []


# --------------------------------------------------------------------------- #
# headless home
# --------------------------------------------------------------------------- #
def _seed_state(tmp_path) -> object:
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    (state / "prefs.json").write_text(
        json.dumps({"scratch_base": str(tmp_path / "sessions"), "onboarding": {"completed": True}}),
        encoding="utf-8",
    )
    return state


def _routine_runs(state, task_id: str) -> list[dict]:
    """The stored run history for one routine, oldest first (the CLI reads the same rows)."""
    conn = sqlite3.connect(state / "automation.db")
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT data FROM task_runs ORDER BY started_at").fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        run = json.loads(row["data"])
        if run.get("task_id") == task_id:
            out.append(run)
    return out


def test_the_headless_home_pairs_dispatches_and_runs_a_routine(tmp_path, monkeypatch):
    """The H1 loop with no GUI: pair → dispatch → execute → result, plus a due routine."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "wall.json"))
    state = _seed_state(tmp_path)
    workspace = tmp_path / "ws"
    # A routine that came due while nothing was running.
    store = AutomationStore(state / "automation.db")
    routine = ScheduledTask(
        title="hello routine",
        instructions="Say hello, then stop.",
        schedule=Schedule(kind="cron", cron="* * * * *", timezone="local"),
        workspace=str(workspace),
        notify_on_completion=False,
    )
    store.save(routine)
    store.close()
    conn = sqlite3.connect(state / "automation.db")
    conn.execute(
        "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (time.time() - 30, routine.id)
    )
    conn.commit()
    conn.close()

    async def run() -> None:
        async with HeadlessHome(state, workspace=workspace) as home:
            home.manager.provider = StubProvider()
            device = await home.pair_device(device_name="headless phone", remember_as_default=True)
            assert device["issuer"] == "local"
            token = device["credentials"]["access_token"]
            assert token
            # The credential the CLI hands a device really works, and it authenticates as *that*
            # device -- the dispatch below is not a shortcut around the device gate.
            assert home.manager.devices.verify_access(token).device_id == device["device_id"]

            result = await home.dispatch_and_wait("把今天的待办整理成三条")
            assert result["state"] == "answered", result
            assert result["result"] == STUB_REPLY

            # The routine came due before the home started. The home's own catch-up tick and the
            # explicit pass are two ways to the same place, so the test asserts the *outcome* --
            # a completed run in the history -- rather than which of the two got there first.
            await home.run_due_routines()
            deadline = time.time() + 20.0
            while time.time() < deadline:
                runs = _routine_runs(state, routine.id)
                if runs and runs[-1]["status"] in {"ok", "error"}:
                    break
                await asyncio.sleep(0.1)
            runs = _routine_runs(state, routine.id)
            assert runs, "the due routine never ran"
            assert runs[-1]["status"] == "ok", runs[-1]
            assert runs[-1]["result_text"] == STUB_REPLY
            # A second identical pass runs nothing: the routine's dedupe key already exists.
            assert await home.run_due_routines() == []

    asyncio.run(run())


def test_a_second_home_is_refused_while_the_first_holds_the_state(tmp_path, monkeypatch):
    """The P-state invariant, for the headless surface: one owner, or a named refusal."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "wall.json"))
    state = _seed_state(tmp_path)

    async def run() -> None:
        async with HeadlessHome(state, workspace=tmp_path / "ws"):
            with pytest.raises(RuntimeError) as refusal:
                async with HeadlessHome(state, workspace=tmp_path / "ws"):
                    pass
            assert "already owned" in str(refusal.value)

    asyncio.run(run())


# Regression: the same task id is not authority to read or mutate another dispatch.
def test_other_device_cannot_read_existing_task_by_id(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    owner, _ = _pair_local(manager)
    other, credentials = _pair_local(manager)
    task_id = new_task_id()
    manager.tasks.accept(task_id=task_id, text="private original dispatch", device_id=owner["device_id"], nonce="original")
    before = manager.tasks.path.read_bytes()
    started = []
    monkeypatch.setattr(manager, "_start_task", started.append)
    result = asyncio.run(manager.accept_mobile_frame(_task_frame(
        other["device_id"], credentials["access_token"], task_id, "different request", nonce="other"
    )))
    assert result["ok"] is False
    assert result["code"] == "duplicate_answer"
    assert "private original dispatch" not in json.dumps(result)
    assert owner["device_id"] not in json.dumps(result)
    assert "task" not in result
    assert manager.tasks.path.read_bytes() == before
    assert not started


@pytest.mark.parametrize("state", ["queued", "running", "answered"])
@pytest.mark.parametrize("same_device", [False, True])
def test_malformed_collision_cannot_change_or_publish_existing_task(tmp_path, monkeypatch, state, same_device):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    owner, owner_credentials = _pair_local(manager)
    other, other_credentials = _pair_local(manager)
    sender, credentials = (owner, owner_credentials) if same_device else (other, other_credentials)
    task_id = new_task_id()
    manager.tasks.accept(task_id=task_id, text="original dispatch", device_id=owner["device_id"])
    if state == "running":
        manager.tasks.mark_running(task_id)
    elif state == "answered":
        manager.tasks.mark_answered(task_id, result_text="private original result")
    before = manager.tasks.path.read_bytes()
    published = []
    async def capture(task_id):
        published.append(task_id)
    monkeypatch.setattr(manager, "_publish_task_result", capture)
    frame = _task_frame(sender["device_id"], credentials["access_token"], task_id, "original dispatch")
    payload = decode_task_payload(frame["resolution"])
    payload["extra"] = "malformed"
    frame["resolution"] = json.dumps(payload)
    result = asyncio.run(manager.accept_mobile_frame(frame))
    assert result["ok"] is False
    assert "private original result" not in json.dumps(result)
    assert manager.tasks.path.read_bytes() == before
    assert not published


@pytest.mark.parametrize("change", [
    {"device_id": "other-device"}, {"source": "desktop"}, {"text": "changed"},
    {"text": "two lines"}, {"nonce": "changed"}, {"nonce": ""},
])
def test_store_compares_full_dispatch_without_mutating_on_conflict(tmp_path, change):
    store = DispatchedTaskStore(tmp_path / "tasks.json")
    fields = dict(task_id=new_task_id(), device_id="original-device", source="mobile", text="two\nlines", nonce="opaque")
    store.accept(**fields)
    before = store.path.read_bytes()
    with pytest.raises(TaskRefused) as refused:
        store.accept(**{**fields, **change})
    assert refused.value.code == "duplicate_answer"
    assert "original-device" not in str(refused.value)
    assert "two" not in str(refused.value)
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("device_id,source", [("device", "mobile"), ("", "desktop")])
def test_legacy_missing_nonce_source_retry_is_read_only_after_restart(tmp_path, device_id, source):
    store = DispatchedTaskStore(tmp_path / "tasks.json")
    tid = new_task_id()
    store.accept(task_id=tid, text="  preserved sentence  ", device_id=device_id)
    data = json.loads(store.path.read_text())
    del data["tasks"][0]["nonce"]
    del data["tasks"][0]["source"]
    data["tasks"][0]["text"] = "  preserved sentence  "
    store.path.write_text(json.dumps(data))
    before = store.path.read_bytes()
    reopened = DispatchedTaskStore(store.path)
    record, created = reopened.accept(task_id=tid, text="preserved sentence", device_id=device_id, source=source)
    assert created is False and record.text == "  preserved sentence  "
    assert reopened.path.read_bytes() == before


@pytest.mark.parametrize("collision", ["task_id", "nonce", "malformed"])
def test_store_collisions_are_atomic_across_threads(tmp_path, collision):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    store = DispatchedTaskStore(tmp_path / "tasks.json")
    barrier = Barrier(2)
    tid = new_task_id()
    def accept(index):
        fields = dict(task_id=tid, device_id="device", text="sentence", nonce="nonce")
        if collision == "task_id":
            fields["device_id"] = f"device-{index}"
        elif collision == "nonce" and index:
            fields["task_id"] = new_task_id()
        barrier.wait(timeout=5)
        try:
            if collision == "malformed" and index:
                record = store.accept_failed(**fields, failure_kind="malformed_frame", error="bad envelope")
                return record.task_id, "failed"
            record, created = store.accept(**fields)
            return record.task_id, "created" if created else "retry"
        except TaskRefused:
            return None, "refused"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(accept, [0, 1]))
    assert len(store.list()) == 1
    outcomes = [outcome for _, outcome in results]
    if collision == "malformed":
        # Valid retry may observe a failed record, but never starts a new dispatch.
        assert sorted(outcomes) in [["created", "refused"], ["failed", "retry"]]
    else:
        assert sorted(outcomes) == ["created", "refused"]
    assert len(DispatchedTaskStore(store.path).list()) == 1


@pytest.mark.parametrize("malformed_first", [False, True])
def test_async_dispatch_collision_runs_and_projects_at_most_once(tmp_path, monkeypatch, malformed_first):
    class CountProvider(StubProvider):
        calls = 0
        def complete(self, **kwargs):
            self.calls += 1
            return super().complete(**kwargs)
    provider = CountProvider()
    manager = _manager(tmp_path, monkeypatch, provider=provider)
    device, credentials = _pair_local(manager)
    other, other_credentials = _pair_local(manager)
    cloud = RecordingCloud()
    _attach_relay(manager, cloud)
    counts = {"run": 0, "publish": 0}
    run = manager.task_runner.run
    publish = manager._publish_task_result
    async def counted_run(task_id):
        counts["run"] += 1
        return await run(task_id)
    async def counted_publish(task_id):
        counts["publish"] += 1
        return await publish(task_id)
    monkeypatch.setattr(manager.task_runner, "run", counted_run)
    monkeypatch.setattr(manager, "_publish_task_result", counted_publish)
    tid = new_task_id()
    good = _task_frame(device["device_id"], credentials["access_token"], tid, "private sentence", nonce="nonce")
    bad = dict(good)
    payload = decode_task_payload(good["resolution"])
    bad["resolution"] = json.dumps({**payload, "extra": "invalid"})
    foreign = _task_frame(other["device_id"], other_credentials["access_token"], tid, "foreign", nonce="foreign")
    async def scenario():
        order = [bad, good, good, foreign] if malformed_first else [good, bad, good, foreign]
        results = await asyncio.gather(*(manager.accept_mobile_frame(frame) for frame in order))
        for _ in range(100):
            if manager.tasks.get(tid).state in {"answered", "failed"} and counts["publish"] == 1:
                await asyncio.sleep(.01)
                break
            await asyncio.sleep(.01)
        assert results[-1]["ok"] is False
        assert "private sentence" not in json.dumps(results[-1])
        assert counts == {"run": 0 if malformed_first else 1, "publish": 1}
        assert provider.calls == (0 if malformed_first else 1)
        before = manager.tasks.path.read_bytes()
        inbox_before = manager.inbox.path.read_bytes()
        frames_before = json.dumps(cloud.frames, sort_keys=True)
        # Exact valid retries expose only their own result. Invalid retries publish nothing.
        assert (await manager.accept_mobile_frame(good))["created"] is False
        assert (await manager.accept_mobile_frame(bad))["ok"] is False
        changed = dict(good)
        changed["resolution"] = encode_task_payload(task_id=tid, text="changed", nonce="nonce")
        assert (await manager.accept_mobile_frame(changed))["ok"] is False
        changed["resolution"] = encode_task_payload(task_id=tid, text="private sentence", nonce="new-nonce")
        assert (await manager.accept_mobile_frame(changed))["ok"] is False
        await asyncio.sleep(.01)
        assert manager.tasks.path.read_bytes() == before
        assert manager.inbox.path.read_bytes() == inbox_before
        assert json.dumps(cloud.frames, sort_keys=True) == frames_before
        assert counts["publish"] == 1
        # A fresh manager reads the persisted dispatch rather than rerunning it.
        reopened = _manager(tmp_path, monkeypatch, provider=provider)
        restarted = []
        monkeypatch.setattr(reopened, "_start_task", restarted.append)
        assert (await reopened.accept_mobile_frame(good))["created"] is False
        assert (await reopened.accept_mobile_frame(foreign))["ok"] is False
        assert not restarted and reopened.tasks.path.read_bytes() == before
    asyncio.run(scenario())


def test_malformed_nonce_collision_cannot_create_or_publish_second_task(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch, provider=StubProvider())
    device, credentials = _pair_local(manager)
    original_id, colliding_id = new_task_id(), new_task_id()
    manager.tasks.accept(task_id=original_id, text="original private", device_id=device["device_id"], nonce="nonce")
    before = manager.tasks.path.read_bytes()
    published = []
    async def capture(task_id):
        published.append(task_id)
    monkeypatch.setattr(manager, "_publish_task_result", capture)
    frame = _task_frame(device["device_id"], credentials["access_token"], colliding_id, "invalid new", nonce="nonce")
    frame["resolution"] = json.dumps({**decode_task_payload(frame["resolution"]), "v": 99})
    result = asyncio.run(manager.accept_mobile_frame(frame))
    assert result["ok"] is False and result["code"] == "duplicate_answer"
    assert original_id not in json.dumps(result) and "original private" not in json.dumps(result)
    assert manager.tasks.path.read_bytes() == before
    assert manager.tasks.get(colliding_id) is None and not published
