"""Slack as a first-class Inbox transport.

Reuses the mechanism that was already proven as a special case in the manager (outbound mirror,
Block Kit buttons, the ``[ow:<id>]`` inbound token) — the item id still rides in the message so
an inbound reply correlates, and discrete choices still render as buttons. What changed is
*where it lives*: this adapter only renders, sends, and reports.

It deliberately does not know about approval owners, allow-lists, or item state. Whether a Slack
workspace may carry an item at all is a routing rule owned by the manager (passed to the policy
layer as a gate), and who may *resolve* an item stays in ``SessionManager``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from ..interactions import buttons_for, prompt_text
from .base import (
    STATUS_DELIVERED,
    ChannelAdapter,
    DeliveryOutcome,
)


class SlackTransport(ChannelAdapter):
    channel = "slack"

    def __init__(self, gateway_provider: Optional[Callable[[], Any]] = None) -> None:
        # A *provider*, not the gateway: the manager builds the gateway after this layer exists
        # (and rebuilds it on reload), so the adapter resolves it lazily on every send.
        self._gateway_provider = gateway_provider
        self.finalize()

    def _gateway(self):
        if self._gateway_provider is None:
            return None
        return self._gateway_provider()

    async def deliver(self, item, target: str, *, buttons=()) -> DeliveryOutcome:
        gateway = self._gateway()
        if gateway is None:
            return DeliveryOutcome.unwired("Slack 网关未启动（连接器未加载）")
        if not gateway.is_wired(self.channel):
            return DeliveryOutcome.unwired("没有活的 Slack 连接（未连接或连接失败）")
        address = f"{self.channel}:{target}"
        choices = list(buttons) if buttons else list(buttons_for(item))
        text = prompt_text(item, has_buttons=bool(choices))
        try:
            if choices:
                result = await gateway.deliver_interactive(address, text, choices)
            else:
                result = await gateway.deliver(address, text)
        except Exception as exc:  # noqa: BLE001 — a failed send is a record, not a crash
            return DeliveryOutcome.failed(f"发送异常：{exc}")
        if getattr(result, "ok", False):
            return DeliveryOutcome(
                STATUS_DELIVERED,
                "",
                str(getattr(result, "message_id", "") or ""),
            )
        return DeliveryOutcome.failed(
            str(getattr(result, "error", "") or "Slack 发送失败（未返回原因）")
        )
