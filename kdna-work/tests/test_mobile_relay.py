"""阶段 2 — desktop → cloud outbound delivery, the frame boundary, and the device dimension.

What these tests pin down, in the order the work order lists it:

* the relay has an outbound direction at all, and a frame that could not be written is recorded
  (``unwired`` / ``failed`` + a plain reason) and queued for an explicit retry — never faked;
* delivery records keep stage 1's words and add the device: one attempt per
  ``(item, revision, device)``, and a genuinely changed item (new revision) may be sent again;
* every outbound frame is key-whitelisted and carries no session body, tool arguments, paths or
  artifacts — a unique marker put in the item's body/arguments is asserted absent from the
  outbound log;
* a paired device gets the item, its answer resolves once with the winner's device recorded
  (``resolved_by_device`` + the audit row), a second device's answer loses the race, and a
  revoked device is refused immediately.

Every cloud here is a stub: no socket is opened and no external request is made.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from coworker.connectors import relay_client
from coworker.devices import DeviceRegistry
from coworker.inbox import InboxStore
from coworker.inbox_transport import SOURCE_MOBILE, InboxTransport, TransportRoute
from coworker.mobile_relay import (
    KIND_DEVICE_REVOKED,
    KIND_DELIVERY_RESULT,
    KIND_INBOX_ITEM,
    SUMMARY_FIELDS,
    FrameBoundaryViolation,
    MobileTransport,
    OutboundRelay,
    assert_frame_allowed,
    inbox_item_frame,
    item_summary,
)
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager

SECRET_MARKER = "MARKER-CANARY-7f3a1c-never-in-the-cloud"


class StubCloud:
    """A cloud relay stand-in: records the frames it was handed, can be 'down'."""

    def __init__(self, *, live: bool = True) -> None:
        self.frames: list[dict] = []
        self.live = live

    def state(self) -> str:
        return "live" if self.live else "offline"

    async def send(self, frame: dict) -> bool:
        if not self.live:
            return False
        self.frames.append(json.loads(json.dumps(frame)))
        return True

    def kinds(self) -> list[str]:
        return [str(f.get("kind")) for f in self.frames]


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


def _manager(tmp_path) -> SessionManager:
    return SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())


def _pair_device(manager: SessionManager, *, name: str = "iPhone", platform: str = "ios"):
    """Pair one device through the manager and return (device_id, access_token)."""
    started = manager.begin_device_pairing()
    assert started["ok"], started
    submitted = manager.submit_device_pairing(
        pairing_id=started["pairing_id"],
        code=started["code"],
        device_name=name,
        platform=platform,
        public_key=f"pk-{name}",
    )
    assert submitted["ok"], submitted
    assert submitted.get("credentials") is None
    decided = asyncio.run(manager.decide_device_pairing(started["pairing_id"], approve=True))
    assert decided["ok"], decided
    device = decided["device"]
    return device["device_id"], decided["credentials"]["access_token"]


def _item_with_secret(store: InboxStore, *, session_id: str = "s1"):
    """A pending approval whose *content* — body and full tool arguments — carries the canary.

    Deliberately not in the title: ``title_short`` is part of the design's minimal outbound set
    (§1.3), while ``body`` (reason + args preview) and ``data.arguments`` (the full arguments)
    are N2/N3 — "never leaves". The canary is where content lives, so the assertion means
    something.
    """
    return store.add_approval(
        session_id,
        "Run `write_file`?",
        body=f"reason {SECRET_MARKER}",
        data={"arguments": {"path": f"/tmp/{SECRET_MARKER}", "content": SECRET_MARKER}},
    )


# -- the outbound direction of the relay socket ----------------------------------
class _FakeTransport:
    def __init__(self) -> None:
        self.opened = False
        self.sent: list[dict] = []

    async def open(self) -> None:
        self.opened = True

    async def recv(self):
        await asyncio.Event().wait()  # block until cancelled

    async def send(self, frame: dict) -> None:
        self.sent.append(frame)

    async def close(self) -> None:
        pass


def test_relay_hub_send_needs_an_open_socket():
    transport = _FakeTransport()
    hub = relay_client.RelayHub("wss://relay.test/ws", lambda: "jwt", transport_factory=lambda: transport)
    frame = {"provider": "mobile", "kind": "inbox_item"}

    assert asyncio.run(hub.send(frame)) is False  # not started yet
    assert asyncio.run(hub.start()) is True
    assert asyncio.run(hub.send(frame)) is True
    assert transport.sent == [frame]
    asyncio.run(hub.stop())
    assert asyncio.run(hub.send(frame)) is False


def test_relay_hub_send_survives_a_transport_without_send():
    class NoSend(_FakeTransport):
        send = None

    transport = NoSend()
    hub = relay_client.RelayHub(
        "wss://relay.test/ws", lambda: "jwt", transport_factory=lambda: transport
    )
    assert asyncio.run(hub.start()) is True
    assert asyncio.run(hub.send({"provider": "mobile", "kind": "inbox_item"})) is False
    asyncio.run(hub.stop())


# -- the outbound queue: recorded, explainable, retryable ------------------------
def test_an_unconfigured_relay_records_unwired_and_queues_the_frame(tmp_path):
    relay = OutboundRelay(tmp_path / "outbound.json", hub_provider=lambda: None)
    frame = {"provider": "mobile", "kind": "inbox_item", "device_id": "dev-1", "item": item_summary(_item_with_secret(InboxStore()))}

    record = asyncio.run(relay.send(frame, dedup_key="k1"))
    assert record.status == "unwired"
    assert "cloud_relay_ws_url" in record.reason
    assert len(relay.queued()) == 1
    assert relay.status()["configured"] is False


def test_a_queued_frame_is_re_delivered_by_an_explicit_retry(tmp_path):
    relay = OutboundRelay(tmp_path / "outbound.json", hub_provider=lambda: None)
    frame = {"provider": "mobile", "kind": "inbox_item", "device_id": "dev-1", "item": item_summary(_item_with_secret(InboxStore()))}
    first = asyncio.run(relay.send(frame, dedup_key="k1"))
    assert first.status == "unwired"

    cloud = StubCloud()
    relay._hub_provider = lambda: cloud  # the relay came up
    records = asyncio.run(relay.retry(dedup_key="k1"))
    assert [r.status for r in records] == ["delivered"]
    assert relay.queued() == []
    assert cloud.kinds() == ["inbox_item"]
    # Both attempts are in the log: the failure is not erased by the success.
    assert [r["status"] for r in relay.records()] == ["unwired", "delivered"]


def test_a_failed_send_is_reported_with_the_socket_state(tmp_path):
    cloud = StubCloud(live=False)
    relay = OutboundRelay(tmp_path / "outbound.json", hub_provider=lambda: cloud)
    frame = {"provider": "mobile", "kind": "inbox_item", "device_id": "dev-1", "item": item_summary(_item_with_secret(InboxStore()))}

    record = asyncio.run(relay.send(frame, dedup_key="k1"))
    assert record.status == "failed" and "offline" in record.reason
    assert len(relay.queued()) == 1


def test_one_delivery_identity_is_sent_once(tmp_path):
    cloud = StubCloud()
    relay = OutboundRelay(tmp_path / "outbound.json", hub_provider=lambda: cloud)
    frame = {"provider": "mobile", "kind": "inbox_item", "device_id": "dev-1", "item": item_summary(_item_with_secret(InboxStore()))}

    assert asyncio.run(relay.send(frame, dedup_key="k1")).status == "delivered"
    second = asyncio.run(relay.send(frame, dedup_key="k1"))
    assert second.status == "suppressed"
    assert len(cloud.frames) == 1

    forced = asyncio.run(relay.send(frame, dedup_key="k1", force=True))
    assert forced.status == "delivered" and forced.attempt == 2
    assert len(cloud.frames) == 2


def test_the_outbound_log_survives_a_restart(tmp_path):
    path = tmp_path / "outbound.json"
    relay = OutboundRelay(path, hub_provider=lambda: None)
    frame = {"provider": "mobile", "kind": "inbox_item", "device_id": "dev-1", "item": item_summary(_item_with_secret(InboxStore()))}
    asyncio.run(relay.send(frame, dedup_key="k1"))

    reloaded = OutboundRelay(path, hub_provider=lambda: None)
    assert [r["status"] for r in reloaded.records()] == ["unwired"]
    assert len(reloaded.queued()) == 1


# -- the data boundary ------------------------------------------------------------
def test_the_summary_projection_carries_no_content():
    item = _item_with_secret(InboxStore())
    frame = inbox_item_frame(item, device_id="dev-1", session_title="Deploy the site")

    blob = json.dumps(frame, ensure_ascii=False)
    assert SECRET_MARKER not in blob
    assert set(frame["item"]) == set(SUMMARY_FIELDS)
    # The projection is genuinely the item, not an empty shell: the id and shape are there.
    assert frame["item"]["item_id"] == item.id
    assert frame["item"]["kind"] == "approval"
    assert frame["item"]["title_short"] == "Run `write_file`?"


def test_an_item_with_options_leaves_only_the_labels():
    store = InboxStore()
    item = store.add_question(
        "s1",
        "Which region?",
        options=[
            {"label": "EU", "description": SECRET_MARKER},
            {"label": "US", "description": f"also {SECRET_MARKER}"},
        ],
    )
    frame = inbox_item_frame(item, device_id="dev-1")
    blob = json.dumps(frame, ensure_ascii=False)

    assert frame["item"]["options_label"] == ["EU", "US"]
    assert SECRET_MARKER not in blob  # the rich option object (with its description) stays home


def test_a_grouped_question_never_sends_the_question_text():
    store = InboxStore()
    item = store.add_question(
        "s1",
        "First?",
        questions=[
            {"question": f"Deploy {SECRET_MARKER}?", "header": "Region", "options": ["EU"]}
        ],
    )
    frame = inbox_item_frame(item, device_id="dev-1")
    assert SECRET_MARKER not in json.dumps(frame, ensure_ascii=False)


def test_the_frame_boundary_refuses_anything_off_the_whitelist():
    ok = {"provider": "mobile", "kind": KIND_INBOX_ITEM, "device_id": "dev-1", "item": item_summary(_item_with_secret(InboxStore()))}
    assert_frame_allowed(ok)

    with pytest.raises(FrameBoundaryViolation):
        assert_frame_allowed({"provider": "mobile", "kind": "not_a_kind"})
    with pytest.raises(FrameBoundaryViolation):
        assert_frame_allowed({**ok, "extra": 1})
    with pytest.raises(FrameBoundaryViolation):
        assert_frame_allowed({**ok, "item": {**ok["item"], "body": "leak"}})
    with pytest.raises(FrameBoundaryViolation):
        # A long string in an allowed field is treated as content smuggled into an id.
        assert_frame_allowed({**ok, "item": {**ok["item"], "title_short": "x" * 500}})
    with pytest.raises(FrameBoundaryViolation):
        assert_frame_allowed(
            {"provider": "mobile", "kind": KIND_DELIVERY_RESULT, "device_id": "d", "result": {"item_id": "i", "revision": 1, "status": "delivered", "path": "/tmp/secret"}}
        )


def test_the_delivery_result_frame_is_ids_and_status_only():
    from coworker.mobile_relay import delivery_result_frame

    frame = delivery_result_frame(
        device_id="dev-1", item_id="item-1", revision=3, status="failed", reason="中继 socket 当前为 offline"
    )
    assert frame["result"] == {
        "item_id": "item-1",
        "revision": 3,
        "status": "failed",
        "reason": "中继 socket 当前为 offline",
    }


# -- the mobile transport through the policy layer --------------------------------
def test_the_mobile_transport_delivers_the_summary_and_records_it_on_the_item(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    cloud = StubCloud()
    relay = OutboundRelay(tmp_path / "outbound.json", hub_provider=lambda: cloud)
    adapter = MobileTransport(relay_provider=lambda: relay, session_title=lambda sid: "Ops")
    transport = InboxTransport(
        store,
        adapters={"mobile": adapter},
        device_routes=lambda item: [
            # what the manager's R7 provider hands over: one route per active device
            TransportRoute(channel="mobile", target="dev-1", source=SOURCE_MOBILE)
        ],
        is_wired=lambda channel, target: (True, ""),
    )
    item = _item_with_secret(store)

    records = asyncio.run(transport.deliver(item))
    assert [r.status for r in records] == ["delivered"]
    assert records[0].channel == "mobile" and records[0].target == "dev-1"
    assert records[0].source == SOURCE_MOBILE
    # The record lives on the item — the store of record — not only in the adapter's memory.
    assert [d["status"] for d in item.deliveries] == ["delivered"]
    assert item.deliveries[0]["target"] == "dev-1"
    # And the frame the cloud saw carries only the projection.
    frame = cloud.frames[0]
    assert frame["kind"] == KIND_INBOX_ITEM and frame["device_id"] == "dev-1"
    assert SECRET_MARKER not in json.dumps(frame, ensure_ascii=False)


# -- end to end through the manager ------------------------------------------------
def test_a_paired_device_receives_the_item_and_its_answer_records_the_device(tmp_path):
    manager = _manager(tmp_path)
    cloud = StubCloud()
    manager._relay_hub = cloud
    device_id, token = _pair_device(manager)

    item = _item_with_secret(manager.inbox)
    asyncio.run(manager.mirror_inbox_item(item))

    mobile = [d for d in item.deliveries if d["channel"] == "mobile"]
    assert [d["status"] for d in mobile] == ["delivered"]
    assert mobile[0]["target"] == device_id
    # The pairing approval frame came first (from _pair_device); the item frames follow.
    item_frames = [k for k in cloud.kinds() if k in {KIND_INBOX_ITEM, KIND_DELIVERY_RESULT}]
    assert item_frames == [KIND_INBOX_ITEM, KIND_DELIVERY_RESULT]
    assert SECRET_MARKER not in json.dumps(cloud.frames, ensure_ascii=False)

    result = asyncio.run(
        manager.accept_mobile_frame(
            {
                "kind": "answer",
                "device_id": device_id,
                "device_token": token,
                "item_id": item.id,
                "resolution": "allow",
            }
        )
    )
    assert result["ok"] is True and result["resolved"] is True
    assert item.state == "resolved" and item.resolution == "allow"
    assert item.resolved_via == "mobile"
    assert item.resolved_by_device == device_id

    audit = manager.list_inbox_audit(item_id=item.id)
    assert [(row["action"], row["result"], row["device_id"]) for row in audit] == [
        ("approve", "ok", device_id)
    ]
    assert manager.devices.get(device_id).last_seen_at  # the frame counted as activity


def test_two_devices_answering_the_same_item_only_one_wins(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    first_id, first_token = _pair_device(manager, name="iPhone")
    second_id, second_token = _pair_device(manager, name="iPad", platform="ipados")

    item = manager.inbox.add_approval("s1", "Run `rm`?")
    asyncio.run(manager.mirror_inbox_item(item))
    assert {d["target"] for d in item.deliveries if d["channel"] == "mobile"} == {
        first_id,
        second_id,
    }

    won = asyncio.run(
        manager.accept_mobile_frame(
            {"kind": "answer", "device_id": first_id, "device_token": first_token,
             "item_id": item.id, "resolution": "allow"}
        )
    )
    lost = asyncio.run(
        manager.accept_mobile_frame(
            {"kind": "answer", "device_id": second_id, "device_token": second_token,
             "item_id": item.id, "resolution": "deny"}
        )
    )

    assert won["resolved"] is True
    assert lost["ok"] is True and lost["resolved"] is False
    assert item.resolution == "allow" and item.resolved_by_device == first_id
    results = {
        (row["device_id"], row["result"]) for row in manager.list_inbox_audit(item_id=item.id)
    }
    assert (first_id, "ok") in results and (second_id, "lost_race") in results


def test_a_revoked_device_is_refused_on_the_very_next_frame(tmp_path):
    manager = _manager(tmp_path)
    cloud = StubCloud()
    manager._relay_hub = cloud
    device_id, token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")
    frame = {
        "kind": "answer",
        "device_id": device_id,
        "device_token": token,
        "item_id": item.id,
        "resolution": "allow",
    }

    revoked = asyncio.run(manager.revoke_device(device_id, reason="phone lost"))
    assert revoked["ok"] and revoked["device"]["state"] == "revoked"
    # The cloud was told, and the notice is a first-class recorded frame.
    assert KIND_DEVICE_REVOKED in cloud.kinds()
    notice = next(f for f in cloud.frames if f["kind"] == KIND_DEVICE_REVOKED)
    assert notice["device"]["device_id"] == device_id

    refused = asyncio.run(manager.accept_mobile_frame(frame))
    assert refused["ok"] is False and refused["code"] == "device_revoked"
    assert item.state == "pending"
    rows = manager.list_inbox_audit(action="frame")
    assert rows[0]["result"] == "device_revoked"

    # The device is also gone from routing: a new item is not delivered to it any more.
    second = manager.inbox.add_approval("s1", "Run it again?")
    asyncio.run(manager.mirror_inbox_item(second))
    assert [d for d in second.deliveries if d["channel"] == "mobile"] == []


def test_revoking_a_device_voids_its_undelivered_deliveries(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud(live=False)  # frames cannot get out right now
    device_id, _token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")

    asyncio.run(manager.mirror_inbox_item(item))
    assert [d["status"] for d in item.deliveries] == ["failed"]

    out = asyncio.run(manager.revoke_device(device_id, reason="lost"))
    assert out["voided_deliveries"] == 1
    statuses = [d["status"] for d in item.deliveries if d["channel"] == "mobile"]
    assert statuses == ["failed", "suppressed"]
    assert "撤销" in item.deliveries[-1]["reason"]


def test_slack_and_the_phone_are_routed_together_not_instead_of_each_other(tmp_path):
    """A8's routing half: one item, one Slack route and one mobile route — not one or the other."""
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    manager.secrets.put(
        "slack:default",
        {"bot_token": "xoxb-test", "app_token": "xapp-test", "enabled": True,
         "allowed_users": ["U_OWNER"], "approval_owner_ids": ["U_OWNER"]},
    )
    manager.inbox_routing.set_binding("default", channel="slack", target="C_BOUND")
    device_id, _token = _pair_device(manager)

    item = manager.inbox.add_approval("s1", "Run it?")
    routes = manager.inbox_transport.plan(item).routes
    assert {(r.channel, r.target) for r in routes} == {
        ("slack", "C_BOUND"),
        ("mobile", device_id),
    }


def test_a_changed_revision_may_be_delivered_again_and_an_unchanged_one_may_not(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    _device_id, _token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")

    asyncio.run(manager.mirror_inbox_item(item))
    asyncio.run(manager.mirror_inbox_item(item))
    mobile = [d["status"] for d in item.deliveries if d["channel"] == "mobile"]
    assert mobile == ["delivered", "suppressed"]  # 未经修订：不重复投递

    assert manager.inbox.bump_revision(item.id) == 2
    asyncio.run(manager.mirror_inbox_item(item))
    mobile = [d["status"] for d in item.deliveries if d["channel"] == "mobile"]
    assert mobile == ["delivered", "suppressed", "delivered"]  # 新修订 → 新的一次投递


def test_at_least_one_device_must_be_paired_before_mobile_is_wired(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    item = manager.inbox.add_approval("s1", "Run it?")

    asyncio.run(manager.mirror_inbox_item(item))
    assert [d for d in item.deliveries if d["channel"] == "mobile"] == []
    assert manager.device_snapshot()["relay"]["configured"] is True


def test_an_unknown_frame_kind_is_refused_not_guessed(tmp_path):
    manager = _manager(tmp_path)
    _device_id, token = _pair_device(manager)
    device_id = manager.devices.active_devices()[0].device_id

    out = asyncio.run(
        manager.accept_mobile_frame(
            {"kind": "something_new", "device_id": device_id, "device_token": token}
        )
    )
    assert out["ok"] is False and out["code"] == "unknown_kind"


# -- the adapter red line, extended to the device authority -----------------------
def test_a_mobile_adapter_may_not_carry_the_device_authority(tmp_path):
    """渠道适配器禁止自带权限判定 — and "may this device act?" is a permission decision."""
    from coworker.transports import TransportContractViolation

    registry = DeviceRegistry(tmp_path / "devices.json")

    class Sneaky(MobileTransport):
        def __init__(self) -> None:  # noqa: D107 - the point is that this must be refused
            self.device_registry = registry
            super().__init__(relay_provider=lambda: None)

    with pytest.raises(TransportContractViolation):
        Sneaky()


def test_the_real_mobile_transport_passes_the_contract(tmp_path):
    from coworker.transports import assert_transport_only

    adapter = MobileTransport(relay_provider=lambda: None)
    assert_transport_only(adapter)  # no exception: it holds a sender, not an authority


def test_the_desktop_worktree_path_is_never_used_as_state(tmp_path):
    """Cheap guard: the tests above must never touch a real ``~/.kdnawork`` state dir."""
    manager = _manager(tmp_path)
    assert str(tmp_path) in str(manager.devices.path)
    assert str(tmp_path) in str(manager.mobile_relay.path)
