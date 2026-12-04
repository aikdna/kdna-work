"""Telegram as a first-class Inbox transport with Inline Keyboard approval buttons.

Transport-only (``assert_transport_only``): renders pending Inbox items with Telegram
Inline Keyboard buttons (``批准`` / ``拒绝`` for approvals, or option buttons for discrete
questions), sends via the live gateway, and reports a :class:`DeliveryOutcome`.

Authorization and approval ownership stay strictly in ``SessionManager`` and ``InboxStore``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from ..inbox import KIND_APPROVAL
from ..interactions import Button, buttons_for, encode, prompt_text
from .base import (
    STATUS_DELIVERED,
    ChannelAdapter,
    DeliveryOutcome,
)


def _telegram_buttons_for(item: Any, buttons) -> list[Button]:
    if buttons:
        return list(buttons)
    if getattr(item, "kind", "") == KIND_APPROVAL:
        return [
            Button("批准", encode(item.id, "allow")),
            Button("拒绝", encode(item.id, "deny")),
        ]
    return list(buttons_for(item))


class TelegramTransport(ChannelAdapter):
    channel = "telegram"

    def __init__(self, gateway_provider: Optional[Callable[[], Any]] = None) -> None:
        self._gateway_provider = gateway_provider
        self.finalize()

    def _gateway(self):
        if self._gateway_provider is None:
            return None
        return self._gateway_provider()

    async def deliver(self, item: Any, target: str, *, buttons=()) -> DeliveryOutcome:
        gateway = self._gateway()
        if gateway is None:
            return DeliveryOutcome.unwired("Telegram 网关未启动（连接器未加载）")
        if not gateway.is_wired(self.channel):
            return DeliveryOutcome.unwired("没有活的 Telegram 连接（未连接或连接失败）")
        address = f"{self.channel}:{target}"
        choices = _telegram_buttons_for(item, buttons)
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
            str(getattr(result, "error", "") or "Telegram 发送失败（未返回原因）")
        )
