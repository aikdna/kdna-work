"""阶段 1 ④ — the Inbox transport policy layer.

What these tests pin down, in the order the work order lists it:

* the layer (not the prompt producers, not the channel) decides which items go to which
  transports, and an employee's declared channels win over the named-inbox binding;
* every attempt is recorded on the item itself — ``delivered | failed | unwired | suppressed``
  with a plain-language reason — and one item is never delivered twice to the same transport;
* answers stay first-responder-wins across transports, and the winner's identity + transport are
  recorded;
* an adapter cannot carry permission state (negative assertion, enforced at construction);
* an unwired Slack records ``unwired`` instead of pretending it was delivered.

No test sends a real message: every transport here is a stub.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from coworker.connectors import SendResult
from coworker.connectors.base import InteractionEvent
from coworker.employees.models import ChannelBinding, Employee
from coworker.inbox import InboxStore
from coworker.inbox_routing import InboxRouting
from coworker.inbox_transport import SOURCE_EMPLOYEE, SOURCE_INBOX, InboxTransport
from coworker.interactions import encode
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager
from coworker.transports import (
    ChannelAdapter,
    DeliveryOutcome,
    TransportContractViolation,
    assert_transport_only,
)
from coworker.transports.base import PRIVILEGED_METHODS
from coworker.transports.slack import SlackTransport


class StubAdapter(ChannelAdapter):
    """A transport that sends nothing and remembers what it was asked to send."""

    def __init__(self, channel: str = "stub", *, ok: bool = True, error: str = "") -> None:
        self.channel = channel
        self.sent: list[tuple[str, str]] = []
        self._ok = ok
        self._error = error
        self.finalize()

    async def deliver(self, item, target: str, *, buttons=()) -> DeliveryOutcome:
        self.sent.append((item.id, target))
        if self._ok:
            return DeliveryOutcome.delivered("stub-message")
        return DeliveryOutcome.failed(self._error or "stub failure")


class CountingGateway:
    """Minimal gateway stand-in: records sends, reports whether Slack is live."""

    def __init__(self, *, wired: bool = True) -> None:
        self.calls: list[tuple] = []
        self.updates: list[tuple] = []
        self.rejections: list[str] = []
        self._wired = wired

    def is_wired(self, platform: str) -> bool:
        return self._wired and platform == "slack"

    async def deliver_interactive(self, target, text, buttons):
        self.calls.append(("interactive", target, text, list(buttons)))
        return SendResult(True, message_id="m-1")

    async def deliver(self, target, text):
        self.calls.append(("text", target, text))
        return SendResult(True, message_id="m-2")

    async def update_message(self, *args):
        self.updates.append(args)

    async def reject_interaction(self, event, text=""):
        self.rejections.append(getattr(event, "user_id", ""))


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


def _manager(tmp_path) -> SessionManager:
    return SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider())


def _manual_slack(manager: SessionManager, **extra) -> None:
    manager.secrets.put(
        "slack:default",
        {
            "bot_token": "xoxb-test",
            "app_token": "xapp-test",
            "enabled": True,
            "allowed_users": ["U_OWNER"],
            "approval_owner_ids": ["U_OWNER"],
            **extra,
        },
    )


def _routing(tmp_path, name="default", *, channel="stub", target="chan-1") -> InboxRouting:
    routing = InboxRouting(tmp_path / "inbox_routing.json")
    routing.set_binding(name, channel=channel, target=target)
    return routing


def _transport(
    store: InboxStore,
    routing: InboxRouting,
    adapters: dict,
    *,
    employees: dict | None = None,
    is_wired=None,
    route_gate=None,
) -> InboxTransport:
    people = dict(employees or {})
    return InboxTransport(
        store,
        adapters=adapters,
        inbox_binding=lambda name: routing.binding_for(name),
        employee_for=lambda session_id: people.get(session_id),
        is_wired=is_wired,
        route_gate=route_gate,
    )


# -- routing rules --------------------------------------------------------------
def test_employee_channels_win_over_the_inbox_binding(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, channel="slack", target="C_BOUND")
    stub = StubAdapter("stub")
    employee = Employee(
        id="e1",
        name="Ada",
        channels=[ChannelBinding(channel="stub", target="chan-employee")],
    )
    transport = _transport(store, routing, {"stub": stub}, employees={"s1": employee})

    item = store.add_approval("s1", "Run it?", inbox="default")
    records = asyncio.run(transport.deliver(item))

    assert [r.status for r in records] == ["delivered"]
    assert records[0].source == SOURCE_EMPLOYEE
    assert records[0].employee_id == "e1"
    assert stub.sent == [(item.id, "chan-employee")]


def test_no_employee_declaration_falls_back_to_the_inbox_binding(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, channel="slack", target="C_BOUND")
    transport = _transport(store, routing, {})

    item = store.add_approval("s9", "Run it?", inbox="default")
    records = asyncio.run(transport.deliver(item))

    # Slack is the declared transport but no adapter is registered → unwired, with the reason.
    assert [r.status for r in records] == ["unwired"]
    assert records[0].source == SOURCE_INBOX
    assert records[0].channel == "slack" and records[0].target == "C_BOUND"
    assert "slack" in records[0].reason


def test_in_app_only_declaration_is_recorded_not_faked(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, name="default", channel=None, target="")
    stub = StubAdapter("stub")
    transport = _transport(store, routing, {"stub": stub})

    item = store.add_approval("s1", "Run it?")
    records = asyncio.run(transport.deliver(item))

    assert [r.status for r in records] == ["unwired"]
    assert "应用内收件箱是存储本身" in records[0].reason
    assert stub.sent == []


def test_employee_in_app_binding_is_not_a_transport(tmp_path):
    """`in-app` is the store of record; declaring it must not become an adapter call."""
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, channel=None, target="")
    stub = StubAdapter("stub")
    employee = Employee(
        id="e1", name="Ada", channels=[ChannelBinding(channel="in-app", target="ops")]
    )
    transport = _transport(store, routing, {"stub": stub}, employees={"s1": employee})

    item = store.add_approval("s1", "Run it?", inbox="ops")
    records = asyncio.run(transport.deliver(item))
    assert [r.status for r in records] == ["unwired"]
    assert stub.sent == []


def test_employee_declaration_scoped_to_another_inbox_is_skipped(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, name="default", channel="stub", target="chan-default")
    routing.set_binding("ops", channel="stub", target="chan-ops")
    stub = StubAdapter("stub")
    scoped = Employee(
        id="e1",
        name="Ada",
        channels=[ChannelBinding(channel="stub", target="chan-scoped", inbox="ops")],
    )
    transport = _transport(store, routing, {"stub": stub}, employees={"s1": scoped})

    item = store.add_approval("s1", "Run it?", inbox="default")
    records = asyncio.run(transport.deliver(item))

    # The employee's declaration does not cover the `default` inbox, so the inbox binding wins.
    assert records[0].source == SOURCE_INBOX
    assert records[0].target == "chan-default"


def test_notification_keeps_its_inbox_binding_so_a_routine_result_is_not_posted_twice(tmp_path):
    """A routine result reaches the employee's channels through the routine delivery path; if the
    deposit item were fanned out again here, the same result would land in the same channel
    twice."""
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, channel="stub", target="chan-default")
    stub = StubAdapter("stub")
    employee = Employee(
        id="e1",
        name="Ada",
        channels=[ChannelBinding(channel="stub", target="chan-employee")],
    )
    transport = _transport(store, routing, {"stub": stub}, employees={"s1": employee})

    note = store.add_notification("s1", "✓ Routine done", body="result")
    records = asyncio.run(transport.deliver(note))
    assert records[0].source == SOURCE_INBOX
    assert stub.sent == [(note.id, "chan-default")]

    approval = store.add_approval("s1", "Run it?")
    asyncio.run(transport.deliver(approval))
    assert stub.sent[-1] == (approval.id, "chan-employee")


def test_resolved_and_inline_items_are_never_dispatched(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, channel="stub", target="chan-1")
    stub = StubAdapter("stub")
    transport = _transport(store, routing, {"stub": stub})

    resolved = store.add_approval("s1", "Run it?")
    store.resolve(resolved.id, "allow", actor="U1", via="in-app")
    inline = store.add_question("s1", "Which one?", visibility="inline")

    assert [r.status for r in asyncio.run(transport.deliver(resolved))] == ["suppressed"]
    assert [r.status for r in asyncio.run(transport.deliver(inline))] == ["suppressed"]
    assert stub.sent == []


# -- records + dedup ------------------------------------------------------------
def test_delivery_result_is_persisted_and_a_second_delivery_is_suppressed(tmp_path):
    path = tmp_path / "inbox.json"
    store = InboxStore(path)
    routing = _routing(tmp_path, channel="stub", target="chan-1")
    stub = StubAdapter("stub")
    transport = _transport(store, routing, {"stub": stub})

    item = store.add_approval("s1", "Run it?")
    first = asyncio.run(transport.deliver(item))
    second = asyncio.run(transport.deliver(item))

    assert [r.status for r in first] == ["delivered"]
    assert [r.status for r in second] == ["suppressed"]
    assert "不重复投递" in second[0].reason and "delivered" in second[0].reason
    assert stub.sent == [(item.id, "chan-1")]  # exactly one send

    # "落库可见": the records survive a restart with the item they belong to.
    reloaded = InboxStore(path)
    stored = reloaded.get(item.id).deliveries
    assert [r["status"] for r in stored] == ["delivered", "suppressed"]
    assert stored[0]["message_id"] == "stub-message"
    assert stored[0]["at"] and stored[0]["inbox"] == "default"


def test_failed_delivery_is_recorded_and_retryable_only_explicitly(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, channel="stub", target="chan-1")
    broken = StubAdapter("stub", ok=False, error="network down")
    transport = _transport(store, routing, {"stub": broken})

    item = store.add_approval("s1", "Run it?")
    failed = asyncio.run(transport.deliver(item))
    assert [r.status for r in failed] == ["failed"]
    assert failed[0].reason == "network down"

    again = asyncio.run(transport.deliver(item))
    assert [r.status for r in again] == ["suppressed"]
    assert len(broken.sent) == 1

    healthy = StubAdapter("stub")
    transport._adapters["stub"] = healthy
    forced = asyncio.run(transport.deliver(item, force=True))
    assert [r.status for r in forced] == ["delivered"]
    assert len(healthy.sent) == 1
    assert [r["status"] for r in store.get(item.id).deliveries] == [
        "failed",
        "suppressed",
        "delivered",
    ]


def test_wiring_probe_and_route_gate_are_recorded_verbatim(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, channel="stub", target="chan-1")
    stub = StubAdapter("stub")
    transport = _transport(
        store,
        routing,
        {"stub": stub},
        is_wired=lambda channel, target: (False, f"{channel} 未接线"),
    )
    item = store.add_approval("s1", "Run it?")
    records = asyncio.run(transport.deliver(item))
    assert [r.status for r in records] == ["unwired"]
    assert records[0].reason == "stub 未接线"

    gated = _transport(
        store,
        routing,
        {"stub": stub},
        route_gate=lambda route, item: (False, "没有指定审批人"),
    )
    other = store.add_approval("s1", "Run it again?")
    gated_records = asyncio.run(gated.deliver(other))
    assert [r.status for r in gated_records] == ["suppressed"]
    assert gated_records[0].reason == "没有指定审批人"
    assert stub.sent == []


def test_delivery_records_are_visible_through_the_manager(tmp_path):
    manager = _manager(tmp_path)
    gateway = CountingGateway()
    manager.gateway = gateway
    _manual_slack(manager)
    manager.inbox_routing.set_binding("default", channel="slack", target="C_APPROVALS")
    item = manager.inbox.add_approval("s1", "Run it?")
    asyncio.run(manager.mirror_inbox_item(item))

    stored = manager.inbox.get(item.id).deliveries
    assert [r["status"] for r in stored] == ["delivered"]
    assert stored[0]["channel"] == "slack" and stored[0]["target"] == "C_APPROVALS"
    # The mirror still goes out as a button prompt addressed `slack:<target>`.
    assert gateway.calls[0][0] == "interactive"
    assert gateway.calls[0][1] == "slack:C_APPROVALS"

    # A second mirror is suppressed by the layer itself — not by the caller remembering to.
    asyncio.run(manager.mirror_inbox_item(item))
    assert len(gateway.calls) == 1
    assert [r["status"] for r in manager.inbox.get(item.id).deliveries] == [
        "delivered",
        "suppressed",
    ]


def test_ownerless_legacy_slack_binding_is_suppressed_with_a_reason(tmp_path):
    """The old path silently returned; now the reason is a visible record."""
    manager = _manager(tmp_path)
    gateway = CountingGateway()
    manager.gateway = gateway
    manager.secrets.put("slack:default", {"bot_token": "xoxb-test", "enabled": True})
    manager.inbox_routing.set_binding("default", channel="slack", target="C_APPROVALS")
    item = manager.inbox.add_approval("s1", "Run it?")
    asyncio.run(manager.mirror_inbox_item(item))

    stored = manager.inbox.get(item.id).deliveries
    assert [r["status"] for r in stored] == ["suppressed"]
    assert "审批人" in stored[0]["reason"]
    assert gateway.calls == []


def test_slack_unwired_when_there_is_no_gateway_or_live_connection(tmp_path):
    manager = _manager(tmp_path)
    item = manager.inbox.add_approval("s1", "Run it?")
    manager.inbox_routing.set_binding("default", channel="slack", target="C_APPROVALS")

    # No gateway at all.
    asyncio.run(manager.mirror_inbox_item(item))
    stored = manager.inbox.get(item.id).deliveries
    assert stored[0]["status"] == "unwired" and "网关未启动" in stored[0]["reason"]

    # Gateway present but Slack is not live (adapter never registered / connect failed).
    manager.gateway = CountingGateway(wired=False)
    records = asyncio.run(manager.inbox_transport.deliver(item, force=True))
    assert [r.status for r in records] == ["unwired"]
    assert "没有活的 slack 连接" in records[0].reason
    assert manager.gateway.calls == []


# -- cross-transport answers ----------------------------------------------------
def test_first_responder_wins_across_transports_and_records_the_source(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    item = store.add_approval("s1", "Run it?")

    assert store.resolve(item.id, "allow", actor="U_OWNER", via="slack") is True
    # The in-app answer arrives second: no-op, and it must not rewrite the winner's attribution.
    assert store.resolve(item.id, "deny", actor="", via="in-app") is False
    fresh = store.get(item.id)
    assert fresh.resolution == "allow"
    assert fresh.resolved_by == "U_OWNER"
    assert fresh.resolved_via == "slack"


def test_in_app_answer_then_slack_click_only_takes_effect_once(tmp_path):
    manager = _manager(tmp_path)
    _manual_slack(manager)
    manager.gateway = CountingGateway()
    item = manager.inbox.add_approval("s1", "Run it?")

    assert asyncio.run(manager.resolve_inbox(item.id, "allow", via="in-app")) is True
    asyncio.run(
        manager._on_interaction(
            InteractionEvent(
                platform="slack",
                chat_id="C_APPROVALS",
                message_id="1",
                value=encode(item.id, "deny"),
                user_id="U_OWNER",
            )
        )
    )
    fresh = manager.inbox.get(item.id)
    assert fresh.resolution == "allow"  # the Slack click changed nothing
    assert fresh.resolved_via == "in-app"
    assert fresh.resolved_by == ""


def test_slack_reply_records_the_actor_and_transport(tmp_path):
    from coworker.connectors.base import MessageEvent, SessionSource

    manager = _manager(tmp_path)
    _manual_slack(manager)
    item = manager.inbox.add_approval("s1", "Run it?")
    handled = manager._resolve_inbox_reply(
        MessageEvent(
            text=f"approve [ow:{item.id}]",
            source=SessionSource("slack", "C_APPROVALS", user_id="U_OWNER"),
        )
    )
    assert handled is True
    fresh = manager.inbox.get(item.id)
    assert fresh.resolution == "allow"
    assert fresh.resolved_by == "U_OWNER" and fresh.resolved_via == "slack"


def test_owner_must_click_from_a_channel_the_item_was_delivered_to(tmp_path):
    """Employee-routed items carry no inbox binding, so the delivery record is what constrains
    where a click may come from — same rule the binding gave bound items."""
    manager = _manager(tmp_path)
    manager.secrets.put(
        "slack:team:T1", {"slack_user_id": "U_OWNER", "managed": True}
    )
    item = manager.inbox.add_approval("s1", "Run it?")
    item.deliveries.append(
        {
            "item_id": item.id,
            "channel": "slack",
            "target": "T1/C_GOOD",
            "status": "delivered",
        }
    )
    assert manager._slack_actor_owns_item(
        item, actor_id="U_OWNER", chat_id="T1/C_GOOD", team_id="T1"
    )
    assert not manager._slack_actor_owns_item(
        item, actor_id="U_OWNER", chat_id="T1/C_OTHER", team_id="T1"
    )
    assert not manager._slack_actor_owns_item(
        item, actor_id="U_MEMBER", chat_id="T1/C_GOOD", team_id="T1"
    )


def test_redeliver_retries_past_the_lock(tmp_path):
    manager = _manager(tmp_path)
    gateway = CountingGateway()
    manager.gateway = gateway
    _manual_slack(manager)
    manager.inbox_routing.set_binding("default", channel="slack", target="C_APPROVALS")
    item = manager.inbox.add_approval("s1", "Run it?")
    asyncio.run(manager.mirror_inbox_item(item))

    out = asyncio.run(manager.redeliver_inbox_item(item.id))
    assert out["ok"] is True
    assert [r["status"] for r in out["deliveries"]] == ["delivered"]
    assert len(gateway.calls) == 2


# -- the red line: adapters are transports, not control points -------------------
def test_adapter_cannot_hold_the_permission_engine_or_the_manager():
    class HoldsPermissions(ChannelAdapter):
        def __init__(self, permissions):
            self.permissions = permissions

        async def deliver(self, item, target, *, buttons=()):
            return DeliveryOutcome.delivered()

    with pytest.raises(TransportContractViolation):
        HoldsPermissions(object())

    class LooksLikeAManager:
        def resolve_inbox(self, *args, **kwargs):
            return True

    class HoldsManagerUnderAPrivateName(ChannelAdapter):
        def __init__(self, manager):
            self._thing = manager
            self.finalize()

        async def deliver(self, item, target, *, buttons=()):
            return DeliveryOutcome.delivered()

    with pytest.raises(TransportContractViolation):
        HoldsManagerUnderAPrivateName(LooksLikeAManager())

    class HoldsTheInboxStore(ChannelAdapter):
        def __init__(self, inbox):
            self.storage = inbox
            self.finalize()

        async def deliver(self, item, target, *, buttons=()):
            return DeliveryOutcome.delivered()

    with pytest.raises(TransportContractViolation):
        HoldsTheInboxStore(InboxStore())

    class PlainHolder:
        def __init__(self, blob):
            self.blob = blob  # not an adapter at all — the guard is a function, not a base class

    with pytest.raises(TransportContractViolation):
        assert_transport_only(PlainHolder(InboxStore()))

    class Fine(ChannelAdapter):
        def __init__(self, gateway=None):
            self.channel = "fine"
            self._gateway_provider = gateway
            self.finalize()

        async def deliver(self, item, target, *, buttons=()):
            return DeliveryOutcome.delivered()

    Fine(lambda: object())  # a transport handle is fine; no violation


def test_the_privileged_method_list_covers_the_real_decision_points():
    """If the manager gains a new decision method, this is the reminder to extend the adapter
    contract rather than to route around it."""
    from coworker.server.manager import SessionManager

    for method in ("resolve_inbox", "slack_approval_owner_ids", "_slack_actor_owns_item"):
        assert hasattr(SessionManager, method)
    assert "resolve_inbox" in PRIVILEGED_METHODS
    assert "slack_approval_owner_ids" in PRIVILEGED_METHODS


def test_transport_packages_contain_no_permission_decisions():
    """Negative assertion: the adapter package's source is scanned for calls that would make a
    channel its own authorization path. Adding one fails this test."""
    import coworker.transports as package

    forbidden = (
        "resolve_inbox(",
        ".resolve(",
        "resolve_from_reply(",
        "slack_approval_owner_ids(",
        "_slack_actor_owns_item(",
        "is_allowed(",
        "permission_mode",
        "allowed_users",
    )
    root = Path(package.__file__).parent
    scanned = sorted(root.glob("*.py"))
    assert scanned, "adapter package must have sources to scan"
    for path in scanned:
        source = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in source, f"{path.name} must not contain {token!r}"


def test_policy_layer_never_resolves_an_item(tmp_path):
    """The layer routes; it does not decide. If it ever called the state machine this spy would
    fire."""
    store = InboxStore(tmp_path / "inbox.json")
    routing = _routing(tmp_path, channel="stub", target="chan-1")
    stub = StubAdapter("stub")
    transport = _transport(store, routing, {"stub": stub})
    item = store.add_approval("s1", "Run it?")

    async def spy(*args, **kwargs):
        raise AssertionError("the transport layer must not resolve items")

    store.resolve = spy  # type: ignore[assignment]
    records = asyncio.run(transport.deliver(item))
    assert [r.status for r in records] == ["delivered"]


# -- the Slack adapter itself ---------------------------------------------------
def test_slack_adapter_renders_buttons_and_the_inbound_token(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    gateway = CountingGateway()
    adapter = SlackTransport(gateway_provider=lambda: gateway)

    approval = store.add_approval("s1", "Deploy?", body="prod web-1")
    asyncio.run(adapter.deliver(approval, "C1"))
    kind, target, text, buttons = gateway.calls[0]
    assert kind == "interactive" and target == "slack:C1"
    assert text == "Deploy?\nprod web-1"
    assert [b.label for b in buttons] == ["Approve", "Deny"]
    assert encode(approval.id, "allow") == buttons[0].value

    question = store.add_question("s1", "Which region?")
    asyncio.run(adapter.deliver(question, "C1"))
    kind, target, text = gateway.calls[1]
    assert kind == "text"
    assert f"[ow:{question.id}]" in text and "Open the app to respond" in text


def test_slack_adapter_is_honest_without_a_gateway():
    adapter = SlackTransport(gateway_provider=lambda: None)
    store = InboxStore()
    item = store.add_approval("s1", "Deploy?")
    outcome = asyncio.run(adapter.deliver(item, "C1"))
    assert outcome.status == "unwired" and "网关未启动" in outcome.reason

    none_at_all = SlackTransport()
    assert asyncio.run(none_at_all.deliver(item, "C1")).status == "unwired"
