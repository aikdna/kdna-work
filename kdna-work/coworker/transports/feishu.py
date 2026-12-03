"""Feishu / Lark as a first-class Inbox transport.

Transport-only (``assert_transport_only``): renders pending Inbox items into an interactive
Feishu card carrying clear reply-approve instructions (``[ow:<id>]``) and discrete action
buttons, sends via the live gateway, and reports a :class:`DeliveryOutcome`.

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


def _feishu_buttons_for(item: Any, buttons) -> list[Button]:
    if buttons:
        return list(buttons)
    if getattr(item, "kind", "") == KIND_APPROVAL:
        return [
            Button("批准", encode(item.id, "allow")),
            Button("拒绝", encode(item.id, "deny")),
        ]
    return list(buttons_for(item))


def _feishu_prompt_body(item: Any, choices: list[Button]) -> str:
    """Render body text carrying both human-readable details and the ``[ow:<id>]`` fallback token."""
    base = "\n".join(
        p for p in (getattr(item, "title", ""), getattr(item, "body", "")) if p
    ).strip()
    if getattr(item, "kind", "") == KIND_APPROVAL:
        hint = f"回复「批准 [ow:{item.id}]」允许，或回复「拒绝 [ow:{item.id}]」拒绝。"
        return f"{base}\n\n{hint}".strip()
    if choices:
        return f"{base}\n\n[ow:{item.id}]".strip()
    return prompt_text(item, has_buttons=False)


class FeishuTransport(ChannelAdapter):
    channel = "feishu"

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
            return DeliveryOutcome.unwired("飞书网关未启动（连接器未加载）")
        if not gateway.is_wired(self.channel):
            return DeliveryOutcome.unwired("没有活的飞书连接（未连接或连接失败）")
        address = f"{self.channel}:{target}"
        choices = _feishu_buttons_for(item, buttons)
        text = _feishu_prompt_body(item, choices)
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
            str(getattr(result, "error", "") or "飞书发送失败（未返回原因）")
        )
