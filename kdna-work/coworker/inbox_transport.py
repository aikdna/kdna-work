"""The Inbox transport layer — one place decides which pending items go to which transports.

Until now the only transport was a special case: ``SessionManager.mirror_inbox_item`` read the
named inbox's binding, checked Slack approval ownership inline, and called the gateway. That path
worked, but every new channel would have copied it — and ``deliver()``'s bool was thrown away, so
nothing recorded whether an item actually reached anybody. This module is the one place that
answers "which transports, by what rules", records the answer on the item, and dispatches through
channel adapters (:mod:`coworker.transports`).

Rules, in order (each one is a recorded outcome, never a silent skip):

``R1 state``   only ``pending`` items are dispatched; a resolved item is ``suppressed``.
``R2 visibility`` ``inline`` items belong to an attended session's composer — ``suppressed``.
``R3 employee``  when the item's session runs as an employee that declares remote channels
                 (``Employee.channels``), those declarations are the routing table for the
                 employee's attention items (approval / question / directory / plan). A
                 notification keeps its named-inbox binding: the routine delivery path already
                 posts run results to ``Employee.channels`` itself, so both would double-post.
``R4 inbox``     otherwise the named inbox's binding — the pre-existing default behavior.
``R5 wiring``    a route with no credentials / no live gateway / no registered adapter is
                 recorded ``unwired`` with the reason. Nothing is ever reported delivered that
                 was not sent.
``R6 dedup``     one *attempt* per ``(item, revision, channel, target)``. A second call records
                 ``suppressed`` naming the prior attempt instead of sending again; an explicit
                 ``force=True`` retry is the only automatic way past it, and a genuinely changed
                 item (``InboxStore.bump_revision``) is a new delivery identity rather than a
                 repeat.
``R7 devices``   the paired devices are an **additional** fan-out, never an alternative: an item
                 that goes to Slack also goes to the phones, because the acceptance is "the same
                 item is visible on the phone and in Slack, and answering on either resolves it
                 once" (design §6 A8). R7 is skipped for notifications, which are run-result
                 deposits rather than attention requests (the same reasoning as R3).

Two boundaries are deliberate and load-bearing:

* the policy layer never calls ``InboxStore.resolve``. It routes; it does not decide who may
  answer or what an answer means. Resolution authorization stays in ``SessionManager``
  (approval-owner checks) and the state machine stays in ``InboxStore.resolve``;
* adapters never decide anything (:mod:`coworker.transports.base`). A channel admitted to this
  layer can therefore not grow its own authorization path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from .inbox import KIND_NOTIFICATION, STATE_PENDING, VIS_INBOX, InboxItem
from .transports import (
    ATTEMPT_STATUSES,
    STATUS_DELIVERED,
    STATUS_FAILED,
    STATUS_SUPPRESSED,
    STATUS_UNWIRED,
    ChannelAdapter,
)

# Where the route came from — recorded on every delivery record so "why did this go there" is
# answerable after the fact.
SOURCE_EMPLOYEE = "employee.channels"
SOURCE_INBOX = "inbox_binding"
SOURCE_MOBILE = "mobile.devices"
SOURCE_ORIGIN = "channel.origin"

# (channel, target) -> (wired, why_not). Injected so this module stays testable without a
# gateway, credentials or a network — the same discipline as ``routines/delivery.py``.
WiredCheck = Callable[[str, str], "tuple[bool, str]"]
# (route, item) -> (allowed, why_not): a transport-eligibility rule owned by the manager (today
# only "a Slack workspace with no designated approval owner cannot carry an answerable item").
# It is a routing rule, NOT a resolution authorization — that stays where it always was.
RouteGate = Callable[["TransportRoute", InboxItem], "tuple[bool, str]"]
# item -> the paired devices this item should also reach (阶段 2). Owned by the manager's device
# registry (the authority on which devices exist); this layer only records and dispatches them.
DeviceRoutes = Callable[[InboxItem], "list[TransportRoute]"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TransportRoute:
    """One transport this item should reach."""

    channel: str
    target: str  # platform address WITHOUT the "<channel>:" prefix
    source: str = SOURCE_INBOX
    inbox: str = "default"
    employee_id: str = ""

    @property
    def address(self) -> str:
        return f"{self.channel}:{self.target}"

    def key(self, item_id: str) -> str:
        return f"{item_id}|{self.channel}|{self.target}"


@dataclass
class PlannedDelivery:
    """What the policy decided before any adapter was called."""

    outcome: str  # "routes" | "not_pending" | "inline" | "in_app_only"
    reason: str = ""
    routes: list[TransportRoute] = field(default_factory=list)


@dataclass
class DeliveryRecord:
    """One recorded delivery attempt (或一次''没投递''的如实说明)。"""

    item_id: str
    channel: str
    target: str
    status: str
    reason: str = ""
    source: str = ""
    inbox: str = ""
    employee_id: str = ""
    message_id: str = ""
    # The item revision this attempt carried (阶段 2). Dedup is per (item, revision, target), so
    # an unchanged item is sent once and a genuinely changed one may be sent again — the design's
    # "每条目每 revision 只投一次" (§3.4) with the revision recorded on the attempt itself.
    revision: int = 1
    at: str = field(default_factory=_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "channel": self.channel,
            "target": self.target,
            "status": self.status,
            "reason": self.reason,
            "source": self.source,
            "inbox": self.inbox,
            "employee_id": self.employee_id,
            "message_id": self.message_id,
            "revision": self.revision,
            "at": self.at,
        }


def _binding_parts(binding: Any) -> tuple[str, str, str]:
    """``(channel, target, inbox)`` from an ``Employee.channels`` binding (object or dict)."""
    if isinstance(binding, dict):
        return (
            str(binding.get("channel", "") or "").strip().lower(),
            str(binding.get("target", "") or "").strip(),
            str(binding.get("inbox", "") or "").strip(),
        )
    return (
        str(getattr(binding, "channel", "") or "").strip().lower(),
        str(getattr(binding, "target", "") or "").strip(),
        str(getattr(binding, "inbox", "") or "").strip(),
    )


class InboxTransport:
    """The single place that routes pending Inbox items to channel adapters."""

    def __init__(
        self,
        store,
        *,
        adapters: Optional[dict[str, ChannelAdapter]] = None,
        inbox_binding: Optional[Callable[[str], Any]] = None,
        employee_for: Optional[Callable[[str], Any]] = None,
        is_wired: Optional[WiredCheck] = None,
        route_gate: Optional[RouteGate] = None,
        device_routes: Optional[DeviceRoutes] = None,
        origin_routes: Optional[DeviceRoutes] = None,
    ) -> None:
        self._store = store
        self._adapters = dict(adapters or {})
        self._inbox_binding = inbox_binding
        self._employee_for = employee_for
        self._is_wired = is_wired
        self._route_gate = route_gate
        self._device_routes = device_routes
        self._origin_routes = origin_routes

    # -- rules ------------------------------------------------------------------
    def plan(self, item: InboxItem) -> PlannedDelivery:
        """Decide the item's transport routes. Pure: no I/O, no credentials, no sending."""
        if item.state != STATE_PENDING:
            return PlannedDelivery(
                "not_pending",
                f"条目已是 {item.state}（只投递 pending 条目）",
            )
        if item.visibility != VIS_INBOX:
            return PlannedDelivery(
                "inline",
                "该条目属于在场会话的输入框（visibility=inline），不进跨会话传输",
            )

        routes = self._employee_routes(item)
        if not routes:
            routes = self._inbox_routes(item)
        origin = self._extra_origin_routes(item)
        if origin:
            existing_keys = {(r.channel, r.target) for r in routes}
            for r in origin:
                if (r.channel, r.target) not in existing_keys:
                    routes.append(r)
                    existing_keys.add((r.channel, r.target))
        routes = list(routes) + self._extra_device_routes(item)
        if not routes:
            return PlannedDelivery(
                "in_app_only",
                "没有声明任何远端传输（员工渠道与应用内绑定都为空）；"
                "应用内收件箱是存储本身，不需要投递",
            )
        return PlannedDelivery("routes", "", routes)

    def _extra_origin_routes(self, item: InboxItem) -> list[TransportRoute]:
        """Mirror active IM-triggered attention items back to the verified owner's DM channel."""
        if self._origin_routes is None or item.kind == KIND_NOTIFICATION:
            return []
        try:
            routes = list(self._origin_routes(item) or [])
        except Exception:  # noqa: BLE001
            return []
        out: list[TransportRoute] = []
        seen: set[tuple[str, str]] = set()
        for route in routes:
            key = (str(route.channel), str(route.target))
            if not route.target or key in seen:
                continue
            seen.add(key)
            out.append(route)
        return out

    def _extra_device_routes(self, item: InboxItem) -> list[TransportRoute]:
        """R7: the paired devices, as an additive fan-out (never an alternative to R3/R4)."""
        if self._device_routes is None:
            return []
        try:
            routes = list(self._device_routes(item) or [])
        except Exception:  # noqa: BLE001 — an unresolvable device list is not a send failure
            return []
        out: list[TransportRoute] = []
        seen: set[tuple[str, str]] = set()
        for route in routes:
            key = (str(route.channel), str(route.target))
            if not route.target or key in seen:
                continue
            seen.add(key)
            out.append(route)
        return out

    def _employee_routes(self, item: InboxItem) -> list[TransportRoute]:
        """R3: the item's employee declared channels, when there are any remote ones.

        Applies to the *attention* items — what the employee needs the human to decide
        (approval / question / directory / plan). A ``notification`` is a run-result deposit:
        the routine delivery path already resolves ``Employee.channels`` itself
        (``routines/delivery.py``) and posts the result there, so fanning the same item out again
        here would put one run result in one channel twice. A notification therefore keeps its
        named inbox's binding — exactly the behavior it has always had.
        """
        if item.kind == KIND_NOTIFICATION:
            return []
        employee = self._employee(item.session_id)
        if employee is None:
            return []
        out: list[TransportRoute] = []
        seen: set[tuple[str, str]] = set()
        for binding in getattr(employee, "channels", None) or []:
            channel, target, binding_inbox = _binding_parts(binding)
            if not channel or channel == "in-app":
                continue  # the in-app Inbox is the store of record, not a transport
            if not target:
                continue  # a declaration with no address cannot be delivered to
            # A declaration scoped to a named inbox only carries that inbox's items; an
            # unscoped (default) declaration carries every item this employee produces.
            if binding_inbox and binding_inbox not in ("default", item.inbox):
                continue
            if (channel, target) in seen:
                continue
            seen.add((channel, target))
            out.append(
                TransportRoute(
                    channel=channel,
                    target=target,
                    source=SOURCE_EMPLOYEE,
                    inbox=item.inbox,
                    employee_id=str(getattr(employee, "id", "") or ""),
                )
            )
        return out

    def _inbox_routes(self, item: InboxItem) -> list[TransportRoute]:
        """R4: the named inbox's binding — the pre-existing default behavior."""
        if self._inbox_binding is None:
            return []
        binding = self._inbox_binding(item.inbox)
        channel = str(getattr(binding, "channel", "") or "").strip().lower()
        target = str(getattr(binding, "target", "") or "").strip()
        if not channel or channel == "in-app" or not target:
            return []
        return [
            TransportRoute(
                channel=channel, target=target, source=SOURCE_INBOX, inbox=item.inbox
            )
        ]

    def _employee(self, session_id: str) -> Any:
        if self._employee_for is None:
            return None
        try:
            return self._employee_for(session_id)
        except Exception:  # noqa: BLE001 — an unresolvable employee is not a delivery failure
            return None

    def _employee_id(self, item: InboxItem) -> str:
        employee = self._employee(item.session_id)
        return str(getattr(employee, "id", "") or "")

    # -- dispatch ---------------------------------------------------------------
    async def deliver(
        self, item: InboxItem, *, force: bool = False
    ) -> list[DeliveryRecord]:
        """Route + send + record. Never raises: a failure is a recorded fact."""
        planned = self.plan(item)
        if planned.outcome != "routes":
            record = DeliveryRecord(
                item_id=item.id,
                channel="",
                target="",
                status=STATUS_SUPPRESSED
                if planned.outcome in ("not_pending", "inline")
                else STATUS_UNWIRED,
                reason=planned.reason,
                source="in-app" if planned.outcome == "in_app_only" else "",
                inbox=item.inbox,
                employee_id=self._employee_id(item),
                revision=int(getattr(item, "revision", 1) or 1),
            )
            self._record(record)
            return [record]

        records: list[DeliveryRecord] = []
        for route in planned.routes:
            record = await self._deliver_one(item, route, force=force)
            records.append(record)
            self._record(record)
        return records

    async def _deliver_one(
        self, item: InboxItem, route: TransportRoute, *, force: bool
    ) -> DeliveryRecord:
        base = DeliveryRecord(
            item_id=item.id,
            channel=route.channel,
            target=route.target,
            status=STATUS_FAILED,
            source=route.source,
            inbox=route.inbox or item.inbox,
            employee_id=route.employee_id or self._employee_id(item),
            revision=int(getattr(item, "revision", 1) or 1),
        )

        # R6 dedup — before anything can reach a platform, and before the wiring probe, so a
        # re-run cannot turn a recorded attempt into a second send.
        if not force:
            prior = self._prior_attempt(item, route)
            if prior is not None:
                base.status = STATUS_SUPPRESSED
                base.reason = (
                    f"同一条目对该传输已投递过（{prior.get('status')} @ {prior.get('at')}）；"
                    "不重复投递（要重投需显式 force）"
                )
                return base

        # R5 wiring — a transport fact, reported honestly.
        if self._is_wired is not None:
            wired, why_not = self._is_wired(route.channel, route.target)
            if not wired:
                base.status = STATUS_UNWIRED
                base.reason = str(why_not or "传输未接线")
                return base

        if self._route_gate is not None:
            allowed, why_not = self._route_gate(route, item)
            if not allowed:
                base.status = STATUS_SUPPRESSED
                base.reason = str(why_not or "路由被策略抑制")
                return base

        adapter = self._adapters.get(route.channel)
        if adapter is None:
            base.status = STATUS_UNWIRED
            base.reason = (
                f"没有注册 {route.channel} 适配器"
                f"（已注册：{sorted(self._adapters) or '无'}）"
            )
            return base

        try:
            outcome = await adapter.deliver(item, route.target)
        except Exception as exc:  # noqa: BLE001 — a transport crash is a record
            base.status = STATUS_FAILED
            base.reason = f"适配器异常：{exc}"
            return base
        base.status = outcome.status
        base.reason = outcome.reason
        base.message_id = outcome.message_id
        return base

    def _prior_attempt(
        self, item: InboxItem, route: TransportRoute
    ) -> Optional[dict[str, Any]]:
        revision = int(getattr(item, "revision", 1) or 1)
        for raw in self._records_for(item):
            if (
                str(raw.get("channel", "")) == route.channel
                and str(raw.get("target", "")) == route.target
                and str(raw.get("status", "")) in ATTEMPT_STATUSES
                # Same revision only: a changed item is legitimately delivered again.
                and int(raw.get("revision", 1) or 1) == revision
            ):
                return raw
        return None

    def _records_for(self, item: InboxItem) -> list[dict[str, Any]]:
        stored = getattr(item, "deliveries", None) or []
        return [r for r in stored if isinstance(r, dict)]

    def records(self, item_id: str) -> list[dict[str, Any]]:
        """The recorded delivery attempts for one item (the store of record's copy)."""
        item = self._store.get(item_id)
        if item is None:
            return []
        return list(self._records_for(item))

    def _record(self, record: DeliveryRecord) -> None:
        self._store.record_delivery(record.item_id, record.to_dict())
