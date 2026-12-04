"""阶段 2 收口 — the phone as a first-class Inbox transport, and the gate every frame passes.

What these tests pin down, in the order the work order lists it:

* **one transport layer, one batch of items** — the phone is a registered adapter of
  ``InboxTransport`` exactly like Slack, it carries the *same* pending items (additive, never an
  alternative), and it decides nothing;
* **one resolve path** — an answer that arrives from the phone goes through
  ``resolve_inbox`` → ``InboxStore.resolve`` like every other transport: first responder wins, the
  winner records ``resolved_by_device``, and a loser (phone, Slack or in-app) leaves a
  ``lost_race`` audit row without rewriting the winner's attribution;
* **an injection gate with explicit refusals** — unpaired, revoked, wrong-direction, malformed,
  content-bearing and answer-less frames are each refused by name, recorded in the audit, and
  leave the item ``pending``. No refusal is a crash and none of them is a second authorization
  path;
* **honest degradation and re-delivery** — an unwired phone channel records ``unwired`` with a
  reason, queues the frames it could not send, and only an explicit ``retry()`` /
  ``redeliver`` puts them back in flight;
* **the red line** — the mobile adapter (and the module it lives in) carries no permission
  decision, including the device authority.

Every cloud here is a stub: no socket is opened, no external message is sent, and nothing
touches the real ``~/.kdnawork`` state (the manager is built on ``tmp_path``).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import coworker.mobile_relay as mobile_relay_module
import coworker.transports as transports_package
from coworker.connectors import relay_client
from coworker.devices import DeviceRegistry
from coworker.inbox import InboxStore
from coworker.inbox_transport import InboxTransport, TransportRoute
from coworker.mobile_relay import (
    INBOUND_KINDS,
    KIND_ANSWER,
    KIND_INBOX_ITEM,
    MobileTransport,
    OutboundRelay,
)
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager
from coworker.transports import assert_transport_only

SECRET_MARKER = "CLOSURE-CANARY-9b2f-never-in-a-frame"

# Read the *new* symbol through ``getattr`` so this file also collects on the tree before this
# unit's change — the same discipline the two probe scripts use. Every test that needs the frame
# admission gate then fails individually there instead of the whole file erroring at import, so
# the red half of the evidence can name the exact assertions that were missing.
check_inbound_frame = getattr(mobile_relay_module, "check_inbound_frame", None)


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
    assert submitted.get("credentials") is None  # 只有配对码拿不到凭据
    decided = asyncio.run(manager.decide_device_pairing(started["pairing_id"], approve=True))
    assert decided["ok"], decided
    return decided["device"]["device_id"], decided["credentials"]["access_token"]


def _answer(device_id: str, token: str, item_id: str, resolution: str, **extra):
    return {
        "kind": KIND_ANSWER,
        "device_id": device_id,
        "device_token": token,
        "item_id": item_id,
        "resolution": resolution,
        **extra,
    }


def _slack_is_bound(manager: SessionManager, target: str = "C_BOUND") -> None:
    manager.secrets.put(
        "slack:default",
        {
            "bot_token": "xoxb-test",
            "app_token": "xapp-test",
            "enabled": True,
            "allowed_users": ["U_OWNER"],
            "approval_owner_ids": ["U_OWNER"],
        },
    )
    manager.inbox_routing.set_binding("default", channel="slack", target=target)


# -- 1. one transport layer, the same items -----------------------------------------
def test_the_phone_is_a_registered_adapter_of_the_one_transport_layer(tmp_path):
    manager = _manager(tmp_path)
    adapter = manager.inbox_transport._adapters["mobile"]
    assert isinstance(adapter, MobileTransport) and adapter.channel == "mobile"
    assert set(manager.inbox_transport._adapters) == {"slack", "feishu", "telegram", "mobile"}
    for transport in manager.inbox_transport._adapters.values():
        assert_transport_only(transport)  # every adapter holds a sender, not an authority


def test_the_phone_and_slack_carry_the_same_pending_item(tmp_path):
    """A8's routing half: one item, both transports — the phone is additive, never exclusive."""
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    _slack_is_bound(manager)
    device_id, _token = _pair_device(manager)

    item = manager.inbox.add_approval("s1", "Run it?")
    planned = manager.inbox_transport.plan(item)
    assert planned.outcome == "routes"
    assert {(r.channel, r.target) for r in planned.routes} == {
        ("slack", "C_BOUND"),
        ("mobile", device_id),
    }
    assert {r.source for r in planned.routes} == {"inbox_binding", "mobile.devices"}


# -- 2. one resolve path, first responder wins --------------------------------------
def test_a_phone_answer_goes_through_the_one_state_machine_and_records_the_device(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    device_id, token = _pair_device(manager, name="iPhone")
    item = manager.inbox.add_approval("s1", "Run it?")
    asyncio.run(manager.mirror_inbox_item(item))

    out = asyncio.run(manager.accept_mobile_frame(_answer(device_id, token, item.id, "allow")))
    assert out["ok"] is True and out["resolved"] is True
    assert (item.state, item.resolution) == ("resolved", "allow")
    assert item.resolved_via == "mobile" and item.resolved_by_device == device_id
    assert item.resolved_by == "iPhone"


def test_the_phone_loses_the_race_to_an_in_app_answer_without_rewriting_it(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    device_id, token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")

    # In-app first — the ordinary desktop answer path (``via="in-app"`` is what the REST route
    # and the WebSocket answer path both pass).
    assert asyncio.run(manager.resolve_inbox(item.id, "deny", via="in-app")) is True
    later = asyncio.run(manager.accept_mobile_frame(_answer(device_id, token, item.id, "allow")))

    assert later["ok"] is True and later["resolved"] is False  # 先回先赢：输者不生效
    assert (item.resolution, item.resolved_via, item.resolved_by_device) == ("deny", "in-app", "")
    rows = [
        (row["via"], row["result"], row["device_id"])
        for row in manager.list_inbox_audit(item_id=item.id)
    ]
    assert ("in-app", "ok", "") in rows
    assert ("mobile", "lost_race", device_id) in rows


def test_the_first_responder_wins_across_phone_slack_and_in_app(tmp_path):
    """The same item answered on three transports: exactly one takes effect, the winner is named."""
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    _slack_is_bound(manager)
    device_id, token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")
    asyncio.run(manager.mirror_inbox_item(item))
    assert {d["channel"] for d in item.deliveries} == {"slack", "mobile"}

    # The phone answers first. Slack's handler and the in-app surface use the very same
    # ``resolve_inbox`` entry, so both are driven through it here.
    won = asyncio.run(manager.accept_mobile_frame(_answer(device_id, token, item.id, "allow")))
    slack_lost = asyncio.run(
        manager.resolve_inbox(item.id, "deny", actor="U_OWNER", via="slack")
    )
    in_app_lost = asyncio.run(manager.resolve_inbox(item.id, "deny", via="in-app"))

    assert won["resolved"] is True and slack_lost is False and in_app_lost is False
    assert item.resolution == "allow" and item.resolved_via == "mobile"
    assert item.resolved_by_device == device_id
    rows = {
        (row["via"], row["result"]) for row in manager.list_inbox_audit(item_id=item.id)
    }
    assert ("mobile", "ok") in rows
    assert {("slack", "lost_race"), ("in-app", "lost_race")} <= rows


def test_the_audit_row_answers_which_device_which_channel_when_and_who(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    device_id, token = _pair_device(manager, name="iPhone-15")
    item = manager.inbox.add_approval("s1", "Run it?")
    asyncio.run(manager.mirror_inbox_item(item))
    asyncio.run(manager.accept_mobile_frame(_answer(device_id, token, item.id, "allow")))

    (row,) = manager.list_inbox_audit(item_id=item.id)
    assert row["action"] == "approve"          # 回答了什么（动作）
    assert row["resolution"] == "allow"        # 回答了什么（值）
    assert row["device_id"] == device_id       # 哪台设备
    assert row["device_name"] == "iPhone-15"   # 谁
    assert row["via"] == "mobile"              # 哪个渠道
    assert row["session_id"] == "s1"
    assert row["at"]                           # 何时
    assert row["result"] == "ok"
    # And the delivery side of the same question: which device was told, over which channel.
    (delivery,) = [d for d in item.deliveries if d["channel"] == "mobile"]
    assert delivery["target"] == device_id and delivery["at"]


# -- 3. the injection gate: every refusal is explicit and recorded -------------------
def test_a_frame_that_is_not_an_object_is_refused_not_crashed(tmp_path):
    manager = _manager(tmp_path)
    for raw in ("junk", 42, ["answer"], None):
        out = asyncio.run(manager.accept_mobile_frame(raw))
        assert out["ok"] is False and out["code"] == "malformed_frame", (raw, out)
    assert {row["result"] for row in manager.list_inbox_audit(action="frame")} == {
        "malformed_frame"
    }


def test_the_relay_socket_survives_a_frame_that_is_not_an_object():
    """A malformed cloud frame must not kill the one socket every provider shares."""

    class BadThenGood:
        def __init__(self) -> None:
            self.calls = 0

        async def open(self) -> None:
            pass

        async def recv(self):
            self.calls += 1
            if self.calls == 1:
                return "not-a-frame"
            if self.calls == 2:
                return {"provider": "mobile", "kind": "answer"}
            await asyncio.Event().wait()  # block until cancelled

        async def send(self, frame) -> None:
            pass

        async def close(self) -> None:
            pass

    async def run():
        transport = BadThenGood()
        hub = relay_client.RelayHub(
            "wss://relay.test/ws", lambda: "jwt", transport_factory=lambda: transport
        )
        seen: list[dict] = []

        async def handler(frame) -> None:
            seen.append(frame)

        hub.register("mobile", handler)
        assert await hub.start() is True
        await hub.wait_dispatched(1)
        await hub.stop()
        return hub, seen

    hub, seen = asyncio.run(run())
    assert seen == [{"provider": "mobile", "kind": "answer"}]  # the good frame got through
    assert hub.dropped_frames == 1


def test_an_unpaired_device_cannot_answer_and_the_item_stays_pending(tmp_path):
    manager = _manager(tmp_path)
    item = manager.inbox.add_approval("s1", "Run it?")

    out = asyncio.run(
        manager.accept_mobile_frame(
            {"kind": KIND_ANSWER, "device_id": "ghost", "device_token": "made-up",
             "item_id": item.id, "resolution": "allow"}
        )
    )
    assert out["ok"] is False and out["code"] == "invalid_token"
    assert item.state == "pending" and item.resolved_by_device == ""
    (row,) = manager.list_inbox_audit(action="frame")
    assert row["result"] == "invalid_token" and row["via"] == "mobile"


def test_a_revoked_device_cannot_answer_and_the_item_stays_pending(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    device_id, token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")
    asyncio.run(manager.revoke_device(device_id, reason="phone lost"))

    out = asyncio.run(manager.accept_mobile_frame(_answer(device_id, token, item.id, "allow")))
    assert out["ok"] is False and out["code"] == "device_revoked"
    assert item.state == "pending"
    assert manager.list_inbox_audit(action="frame")[0]["result"] == "device_revoked"


def test_our_own_outbound_frame_kinds_cannot_arrive_inbound(tmp_path):
    manager = _manager(tmp_path)
    device_id, token = _pair_device(manager)
    base = {"device_id": device_id, "device_token": token, "resolution": "allow",
            "item_id": "whatever"}

    for kind in ("inbox_item", "delivery_result", "pair_approved", "pair_denied",
                 "device_revoked"):
        out = asyncio.run(manager.accept_mobile_frame({**base, "kind": kind}))
        assert out["code"] == "frame_not_allowed", (kind, out)
    unknown = asyncio.run(manager.accept_mobile_frame({**base, "kind": "something_new"}))
    assert unknown["code"] == "unknown_kind"
    assert {row["result"] for row in manager.list_inbox_audit(action="frame")} == {
        "frame_not_allowed",
        "unknown_kind",
    }


def test_an_answer_without_a_resolution_does_not_resolve_the_item(tmp_path):
    """An empty answer is not an answer: fail closed instead of consuming the approval."""
    manager = _manager(tmp_path)
    device_id, token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")

    missing = asyncio.run(
        manager.accept_mobile_frame(
            {"kind": KIND_ANSWER, "device_id": device_id, "device_token": token,
             "item_id": item.id}
        )
    )
    blank = asyncio.run(manager.accept_mobile_frame(_answer(device_id, token, item.id, "   ")))

    assert missing["code"] == "missing_resolution" and blank["code"] == "missing_resolution"
    assert item.state == "pending" and item.resolution is None


def test_a_non_string_resolution_is_refused_not_stringified(tmp_path):
    manager = _manager(tmp_path)
    device_id, token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")

    out = asyncio.run(
        manager.accept_mobile_frame(
            {"kind": KIND_ANSWER, "device_id": device_id, "device_token": token,
             "item_id": item.id, "resolution": {"wrapped": "allow"}}
        )
    )
    assert out["code"] == "invalid_resolution"
    assert item.state == "pending" and item.resolution is None


def test_an_answer_that_claims_a_stale_revision_is_refused(tmp_path):
    """The phone answered content that has since changed — the claim is void, not the item."""
    manager = _manager(tmp_path)
    device_id, token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")
    assert manager.inbox.bump_revision(item.id) == 2

    stale = asyncio.run(
        manager.accept_mobile_frame(_answer(device_id, token, item.id, "allow", revision=1))
    )
    assert stale["ok"] is False and stale["code"] == "stale_revision"
    assert item.state == "pending"

    fresh = asyncio.run(
        manager.accept_mobile_frame(_answer(device_id, token, item.id, "allow", revision=2))
    )
    assert fresh["ok"] is True and fresh["resolved"] is True and item.resolution == "allow"

    bad = asyncio.run(
        manager.accept_mobile_frame(_answer(device_id, token, item.id, "allow", revision="2"))
    )
    assert bad["code"] == "invalid_revision"


def test_a_frame_that_carries_content_names_is_refused(tmp_path):
    """"The cloud carries no content" is enforced on the wire, not by convention."""
    manager = _manager(tmp_path)
    device_id, token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?", body=f"reason {SECRET_MARKER}")

    out = asyncio.run(
        manager.accept_mobile_frame(
            _answer(device_id, token, item.id, "allow", body=SECRET_MARKER)
        )
    )
    assert out["ok"] is False and out["code"] == "content_not_allowed"
    assert item.state == "pending"
    # The refusal names the offending key; the value itself is never stored anywhere.
    assert SECRET_MARKER not in Path(manager.audit_store.db_path).read_text(
        encoding="utf-8", errors="replace"
    )
    assert SECRET_MARKER in Path(manager.inbox.path).read_text(encoding="utf-8")


def test_the_inbound_kind_table_is_declared_once_and_actually_used():
    """``INBOUND_KINDS`` was dead code; the admission gate must consult it."""
    assert INBOUND_KINDS == {"answer", "pair_request"}
    assert check_inbound_frame({"kind": "pair_request"})[0] is True
    assert check_inbound_frame({"kind": "answer", "item_id": "i", "resolution": "allow"}) == (
        True,
        "",
        "",
    )
    source = (Path(relay_client.__file__).parents[1] / "server" / "manager.py").read_text(
        encoding="utf-8"
    )
    assert "check_inbound_frame(" in source, "the manager must admit frames through the gate"


# -- 4. honest degradation and explicit re-delivery ---------------------------------
def test_an_unwired_phone_channel_is_recorded_queued_and_recoverable(tmp_path):
    manager = _manager(tmp_path)  # no relay hub at all: the default "cloud off" shape
    device_id, _token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")

    asyncio.run(manager.mirror_inbox_item(item))
    (record,) = item.deliveries
    assert (record["channel"], record["status"]) == ("mobile", "unwired")
    assert "未接线" in record["reason"]
    # The degradation is queryable, not silent: the item's own record + the outbound ledger.
    relay = manager.device_snapshot()["relay"]
    assert relay["configured"] is False and relay["queued"] >= 1
    assert any(r["status"] == "unwired" for r in manager.mobile_relay.records())

    # Wire the relay: the queued frames go out on the explicit retry, and the *item* is
    # re-attempted by the explicit re-delivery (two different objects, two deliberate acts).
    cloud = StubCloud()
    manager._relay_hub = cloud
    retried = asyncio.run(manager.mobile_relay.retry())
    assert retried and {r.status for r in retried} == {"delivered"}
    assert KIND_INBOX_ITEM not in cloud.kinds()  # the item itself was still unwired

    out = asyncio.run(manager.redeliver_inbox_item(item.id))
    assert [r["status"] for r in out["deliveries"]] == ["delivered"]
    assert [d["status"] for d in item.deliveries] == ["unwired", "delivered"]
    assert cloud.kinds().count(KIND_INBOX_ITEM) == 1
    assert manager.device_snapshot()["relay"]["queued"] == 0


def test_a_changed_revision_reaches_the_same_device_again(tmp_path):
    manager = _manager(tmp_path)
    manager._relay_hub = StubCloud()
    device_id, _token = _pair_device(manager)
    item = manager.inbox.add_approval("s1", "Run it?")

    asyncio.run(manager.mirror_inbox_item(item))
    asyncio.run(manager.mirror_inbox_item(item))  # unchanged → suppressed, not a second send
    assert [d["status"] for d in item.deliveries] == ["delivered", "suppressed"]

    manager.inbox.bump_revision(item.id)
    asyncio.run(manager.mirror_inbox_item(item))
    assert [d["status"] for d in item.deliveries] == ["delivered", "suppressed", "delivered"]
    assert manager.device_snapshot()["relay"]["configured"] is True


# -- 5. the red line: an adapter carries no decision ---------------------------------
def test_neither_the_adapter_package_nor_the_mobile_module_decides_anything():
    """Adapter red line, extended to the device authority (设计稿 §5.4 / 阶段 2 红线)."""
    forbidden = (
        "resolve_inbox(",
        ".resolve(",
        "resolve_from_reply(",
        "authorize_frame(",
        "active_devices(",
        "slack_approval_owner_ids(",
        "_slack_actor_owns_item(",
        "is_allowed(",
        "permission_mode",
        "allowed_users",
        "DeviceRegistry(",
        "devices.json",
    )
    paths = sorted(Path(transports_package.__file__).parent.glob("*.py")) + [
        Path(mobile_relay_module.__file__)
    ]
    assert len(paths) >= 4
    for path in paths:
        source = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in source, f"{path.name} must not contain {token!r}"


def test_the_mobile_adapter_may_not_hold_the_device_authority(tmp_path):
    from coworker.transports import TransportContractViolation

    registry = DeviceRegistry(tmp_path / "devices.json")

    class Sneaky(MobileTransport):
        def __init__(self) -> None:
            self.device_registry = registry
            super().__init__(relay_provider=lambda: None)

    with pytest.raises(TransportContractViolation):
        Sneaky()


def test_the_transport_layer_never_resolves_an_item(tmp_path):
    """The policy layer routes; the state machine decides. A spy proves it never calls resolve."""

    class ExplodingStore(InboxStore):
        def resolve(self, *_args, **_kwargs):  # pragma: no cover - must never run
            raise AssertionError("the transport layer must never resolve an item")

    store = ExplodingStore(tmp_path / "inbox.json")
    cloud = StubCloud()
    relay = OutboundRelay(tmp_path / "outbound.json", hub_provider=lambda: cloud)
    adapter = MobileTransport(relay_provider=lambda: relay)
    transport = InboxTransport(
        store,
        adapters={"mobile": adapter},
        device_routes=lambda item: [
            TransportRoute(channel="mobile", target="dev-1")
        ],
        is_wired=lambda channel, target: (True, ""),
    )
    item = store.add_approval("s1", "Run it?")
    records = asyncio.run(transport.deliver(item))
    assert [r.status for r in records] == ["delivered"]
