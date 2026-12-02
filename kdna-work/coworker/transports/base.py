"""The channel-adapter contract for the Inbox transport layer.

An adapter is a **transport**: it moves an already-decided item to a platform and reports what
happened. It is not a control point. Exactly three things are allowed (设计稿 §5.4 红线):

1. render an item for the platform (title/body, the ``[ow:<id>]`` token, or the item's buttons);
2. send it;
3. report the outcome (``delivered`` / ``failed`` / ``unwired`` + a plain-language reason).

Everything else is decided *before* the adapter is called (the routing policy in
``coworker/inbox_transport.py`` asks whether the transport is wired) or *after* a reply comes
back (``SessionManager._slack_actor_owns_item`` decides who may resolve, and
``InboxStore.resolve`` is the single first-responder-wins state machine). An adapter that held
the permission engine, the session manager, or the inbox store could grow a second
authorization path, so holding one is refused at construction time
(:func:`assert_transport_only`) — a code constraint, not a convention.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass
from typing import Any

STATUS_DELIVERED = "delivered"
STATUS_FAILED = "failed"
STATUS_UNWIRED = "unwired"
STATUS_SUPPRESSED = "suppressed"

# Same vocabulary as the routine delivery records (``coworker/routines/delivery.py``) so one
# word means one thing across the product.
ALL_STATUSES = frozenset(
    {STATUS_DELIVERED, STATUS_FAILED, STATUS_UNWIRED, STATUS_SUPPRESSED}
)
# A record with one of these statuses is an *attempt*: it locks (item, channel, target) against
# an automatic second delivery. Re-attempting is an explicit act (`force=True`).
ATTEMPT_STATUSES = frozenset({STATUS_DELIVERED, STATUS_FAILED, STATUS_UNWIRED})

# Names an adapter must never carry: each one is a handle on a permission decision or on the
# item state machine that a transport has no business owning.
FORBIDDEN_ATTR_NAMES = frozenset(
    {
        "permissions",
        "permission_engine",
        "permissions_engine",
        "authorizer",
        "policy_engine",
        "approver",
        "gateway_handler",
        "inbox",
        "inbox_store",
        "manager",
        "session_manager",
        # 阶段 2: the device authority is a permission decision too — "may this device act?".
        # A transport is told *which* targets to reach by the routing layer; it must never be
        # able to answer that question itself.
        "devices",
        "device_registry",
        "device_store",
    }
)
# Attribute values that expose a decision: if a transport can call any of these it could
# authorize a resolution, so it must not be holding the object at all.
PRIVILEGED_METHODS = (
    "resolve_inbox",
    "slack_approval_owner_ids",
    "is_allowed",
    "permission_for",
    "can_run",
    "authorize_frame",
)
# Types whose whole job is deciding (or holding the decision): an adapter must not stash one under
# any name at all. Name matching alone would be defeated by `self._thing = manager`.
FORBIDDEN_VALUE_TYPES = (
    "InboxStore",
    "SessionManager",
    "PermissionEngine",
    "Approver",
    "DeviceRegistry",
)


class TransportContractViolation(RuntimeError):
    """Raised when a channel adapter carries something that is not transport."""


def assert_transport_only(adapter: Any) -> None:
    """Refuse an adapter that holds a permission engine / manager / inbox store.

    Called from :meth:`ChannelAdapter.finalize` (the last line of a subclass ``__init__``) and
    directly by tests. Both the attribute *name* and the attribute *value* are checked: a new
    channel cannot dodge the contract by naming the manager ``self._x``.
    """
    for name, value in list(vars(adapter).items()):
        if name.startswith("_"):
            continue
        lowered = name.lower()
        if name in FORBIDDEN_ATTR_NAMES or any(
            word in lowered
            for word in ("permission", "authoriz", "approval", "allowlist", "manager")
        ):
            raise TransportContractViolation(
                f"{type(adapter).__name__}.{name} is a permission handle, not transport; "
                "channel adapters may only render, send and report"
            )
    for name, value in list(vars(adapter).items()):
        if type(value).__name__ in FORBIDDEN_VALUE_TYPES:
            raise TransportContractViolation(
                f"{type(adapter).__name__}.{name} holds a {type(value).__name__}; "
                "channel adapters may only render, send and report"
            )
        for method in PRIVILEGED_METHODS:
            if callable(getattr(value, method, None)):
                raise TransportContractViolation(
                    f"{type(adapter).__name__}.{name} exposes {method}(); an adapter must "
                    "never be able to decide who may answer or what an answer means"
                )


@dataclass
class DeliveryOutcome:
    """What one send attempt did. ``status`` is one of :data:`ALL_STATUSES`."""

    status: str
    reason: str = ""
    message_id: str = ""

    @property
    def ok(self) -> bool:
        return self.status == STATUS_DELIVERED

    @classmethod
    def delivered(cls, message_id: str = "") -> "DeliveryOutcome":
        return cls(STATUS_DELIVERED, "", str(message_id or ""))

    @classmethod
    def failed(cls, reason: str) -> "DeliveryOutcome":
        return cls(STATUS_FAILED, str(reason or "send failed"))

    @classmethod
    def unwired(cls, reason: str) -> "DeliveryOutcome":
        return cls(STATUS_UNWIRED, str(reason or "transport is not wired"))


class ChannelAdapter(abc.ABC):
    """Base class of every channel adapter.

    Subclasses implement :meth:`deliver` only. They are handed the item, the platform target
    (without the ``<channel>:`` prefix — that part of the address is the adapter's business)
    and the already-rendered buttons, and they return a :class:`DeliveryOutcome`.
    """

    channel: str = ""

    def __setattr__(self, name: str, value: Any) -> None:
        if not name.startswith("_") and name in FORBIDDEN_ATTR_NAMES:
            raise TransportContractViolation(
                f"{type(self).__name__}.{name} is not a transport attribute"
            )
        object.__setattr__(self, name, value)

    def finalize(self) -> None:
        """Last statement of a subclass ``__init__``: enforce the contract."""
        assert_transport_only(self)

    @abc.abstractmethod
    async def deliver(self, item: Any, target: str, *, buttons=()) -> DeliveryOutcome:
        """Send one inbox item to ``target``. ``buttons`` is the already-derived choice list."""
        raise NotImplementedError
