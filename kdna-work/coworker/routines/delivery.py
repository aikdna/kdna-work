"""Where a routine run's result goes — resolved, recorded, and honestly degraded.

A run's outcome is delivered to zero or more targets, and the *record* of that attempt is
part of the run (``TaskRun.delivery``) so "no duplicate delivery" is a checkable claim rather
than a hope. Resolution order (阶段 1 ③ deliverable 6):

1. **in-app Inbox** — always the store of record (``task.deliver_inbox``);
2. **an explicit target on the routine** (``ScheduledTask.notify_target``, the pre-existing
   field: ``"slack:T…/C…"``);
3. **the owning employee's declared channels** (``Employee.channels``).

Channel entries are only planned as *deliverable* when a transport is actually wired; when
it is not, the entry is recorded with status ``unwired`` and a plain-language reason. Nothing
here ever invents a channel, and nothing here is a permission check — delivery transports
are resolved by the caller (the server), which owns the gateway and the secret store.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

# (channel, target) -> (wired, why_not). Injected so this module stays testable without a
# gateway, credentials or a network.
WiredCheck = Callable[[str, str], "tuple[bool, str]"]


@dataclass
class DeliveryTarget:
    """One delivery destination, before the attempt is made."""

    kind: str  # inbox | channel | note | degradation
    target: str  # "inbox:default" | "slack:T/C" | "telegram:123" | "-"
    channel: str = ""  # slack | telegram | in-app | ""
    source: str = ""  # what declared it: in-app | task.notify_target | employee.channels
    status: str = "planned"  # planned | unwired | skipped | delivered | failed
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "channel": self.channel,
            "source": self.source,
            "status": self.status,
            "detail": self.detail,
        }


def _binding_channel_target(binding: Any) -> tuple[str, str]:
    """(channel, target) for an Employee.channels binding — tolerant of dicts and objects."""
    if isinstance(binding, dict):
        return str(binding.get("channel", "") or ""), str(binding.get("target", "") or "")
    return (
        str(getattr(binding, "channel", "") or ""),
        str(getattr(binding, "target", "") or ""),
    )


def plan_delivery(
    task: Any,
    employee: Any = None,
    *,
    is_wired: Optional[WiredCheck] = None,
    channel_labels: Optional[dict[str, str]] = None,
) -> list[DeliveryTarget]:
    """Resolve a routine's delivery targets. Pure: no I/O, no credentials, no network.

    ``is_wired(channel, target)`` answers "can this run actually reach that channel?" with a
    reason when it cannot. Omitted → every declared channel is reported ``unwired`` with the
    reason "没有传入可达性探针" (fail-honest: never claim a channel works when unknown).
    """
    labels = dict(channel_labels or {})
    targets: list[DeliveryTarget] = []
    seen: set[tuple[str, str]] = set()

    def add(entry: DeliveryTarget) -> None:
        # Two declarations that resolve to the same destination (the routine's inbox and the
        # employee's in-app binding; the same channel named twice) are one target, not two.
        if (entry.kind, entry.target) in seen:
            return
        seen.add((entry.kind, entry.target))
        targets.append(entry)

    # 1. in-app Inbox — the store of record.
    if bool(getattr(task, "deliver_inbox", True)):
        inbox = str(getattr(task, "delivery_inbox", "") or "default")
        add(
            DeliveryTarget(
                kind="inbox",
                target=f"inbox:{inbox}",
                channel="in-app",
                source="in-app",
                detail=f"应用内收件箱 {inbox}（结果是唯一凭据，渠道只是传输层）",
            )
        )

    # 2. the routine's own explicit target.
    explicit = str(getattr(task, "notify_target", "") or "").strip()
    if explicit:
        channel = explicit.split(":", 1)[0]
        add(
            DeliveryTarget(
                kind="channel",
                target=explicit,
                channel=channel,
                source="task.notify_target",
            )
        )

    # 3. the owning employee's declared channels.
    bindings: Iterable[Any] = list(getattr(employee, "channels", []) or []) if employee else []
    for binding in bindings:
        channel, target = _binding_channel_target(binding)
        if not channel:
            continue
        if channel == "in-app":
            inbox = target or str(getattr(task, "delivery_inbox", "") or "default")
            add(
                DeliveryTarget(
                    kind="inbox",
                    target=f"inbox:{inbox}",
                    channel="in-app",
                    source="employee.channels",
                    detail=f"员工 {getattr(employee, 'id', '')} 声明的应用内收件箱",
                )
            )
            continue
        if not target:
            # An employee binding to a real channel with no address can't be planned — say so
            # instead of silently dropping it.
            add(
                DeliveryTarget(
                    kind="note",
                    target=f"{channel}:",
                    channel=channel,
                    source="employee.channels",
                    status="skipped",
                    detail=(
                        f"员工 {getattr(employee, 'id', '')} 声明了渠道 {channel} 但没有目标地址，"
                        "无法投递（@收件箱或补上目标地址）"
                    ),
                )
            )
            continue
        add(
            DeliveryTarget(
                kind="channel",
                target=f"{channel}:{target}",
                channel=channel,
                source="employee.channels",
            )
        )

    channel_entries = [t for t in targets if t.kind == "channel" and t.status == "planned"]
    for entry in channel_entries:
        if is_wired is None:
            entry.status = "unwired"
            entry.detail = (
                "没有可达性探针，按未接线处理（宁可如实降级，也不假装已投递）"
            )
            continue
        wired, why_not = is_wired(entry.channel, entry.target.split(":", 1)[1])
        if wired:
            entry.detail = labels.get(entry.channel, f"{entry.channel} 渠道已接线")
        else:
            entry.status = "unwired"
            entry.detail = (
                f"{labels.get(entry.channel, entry.channel)} 渠道未接线：{why_not or '原因未提供'}；"
                "结果只落应用内收件箱"
            )
    if not channel_entries:
        targets.append(
            DeliveryTarget(
                kind="note",
                target="-",
                source="in-app",
                status="skipped",
                detail=(
                    "没有声明任何渠道（routine 与员工都没有），结果只落应用内收件箱"
                ),
            )
        )
    return targets


@dataclass
class DeliveryRecord:
    """The outcome of one attempt, as stored on the run."""

    kind: str
    target: str
    status: str
    detail: str = ""
    at: float = 0.0
    message_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "target": self.target,
            "status": self.status,
            "detail": self.detail,
            "at": self.at,
        }
        if self.message_id:
            out["message_id"] = self.message_id
        out.update(self.extra)
        return out
