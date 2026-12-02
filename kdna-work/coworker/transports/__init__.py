"""Channel adapters — transports of the Inbox, never control points.

See ``coworker/transports/base.py`` for the contract and ``coworker/inbox_transport.py`` for
the policy layer that decides which items go to which transport.
"""

from __future__ import annotations

from .base import (
    ALL_STATUSES,
    ATTEMPT_STATUSES,
    STATUS_DELIVERED,
    STATUS_FAILED,
    STATUS_SUPPRESSED,
    STATUS_UNWIRED,
    ChannelAdapter,
    DeliveryOutcome,
    TransportContractViolation,
    assert_transport_only,
)

__all__ = [
    "ALL_STATUSES",
    "ATTEMPT_STATUSES",
    "STATUS_DELIVERED",
    "STATUS_FAILED",
    "STATUS_SUPPRESSED",
    "STATUS_UNWIRED",
    "ChannelAdapter",
    "DeliveryOutcome",
    "TransportContractViolation",
    "assert_transport_only",
]
