#!/usr/bin/env python3
"""Inbox transport policy probe (阶段 1 ④ evidence) — the red→green witness.

Deliberately imports **only** APIs that already existed before this change, and reads the new
facts through ``getattr`` so the same file runs against a pre-change checkout and against this
one. Every check prints PASS/FAIL; the exit code is 0 only when every capability claim holds.

    python3 tests/transport_policy_probe.py        # 0 = all capabilities present

Run it in a checkout at the previous HEAD to see every line FAIL — that is the red half of the
evidence (the pre-change mirror had no policy layer, dropped ``deliver()``'s bool, could send the
same item twice, and a resolution had no author). Never touches the real
``~/.kdnawork/state``: the whole probe runs under a temporary ``COWORKER_STATE_DIR`` and a stub
gateway, so no message can leave the machine.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_STATE = tempfile.mkdtemp(prefix="transport-probe-")
os.environ["COWORKER_STATE_DIR"] = os.path.join(_STATE, "state")

from coworker.connectors import SendResult  # noqa: E402
from coworker.providers import ModelCapabilities, ProviderClient  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402
from coworker.sessions import SessionRecord  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


class StubGateway:
    """Counts sends. Never talks to Slack."""

    def __init__(self, *, wired: bool = True) -> None:
        self.calls: list[tuple] = []
        self._wired = wired

    def is_wired(self, platform: str) -> bool:
        return self._wired and platform == "slack"

    async def deliver_interactive(self, target, text, buttons):
        self.calls.append(("interactive", target, text))
        return SendResult(True, message_id="stub-1")

    async def deliver(self, target, text):
        self.calls.append(("text", target, text))
        return SendResult(True, message_id="stub-2")

    async def reject_interaction(self, event, text=""):
        return None

    async def update_message(self, *args):
        return None


def _manager(root: str) -> SessionManager:
    manager = SessionManager(data_dir=os.path.join(root, "data"), provider=NoTurnsProvider())
    manager.secrets.put(
        "slack:default",
        {
            "bot_token": "xoxb-probe",
            "app_token": "xapp-probe",
            "enabled": True,
            "allowed_users": ["U_OWNER"],
            "approval_owner_ids": ["U_OWNER"],
        },
    )
    return manager


def _records(manager: SessionManager, item_id: str) -> list[dict]:
    item = manager.inbox.get(item_id)
    return [r for r in (getattr(item, "deliveries", None) or []) if isinstance(r, dict)]


def main() -> int:
    root = tempfile.mkdtemp(prefix="transport-probe-run-")

    # 1. The routing policy exists as one named place on the manager.
    manager = _manager(root)
    check(
        "通用传输策略层存在（SessionManager.inbox_transport）",
        getattr(manager, "inbox_transport", None) is not None,
    )

    # 2. A mirror is recorded on the item: delivered + where it went.
    gateway = StubGateway()
    manager.gateway = gateway
    manager.inbox_routing.set_binding("default", channel="slack", target="C_PROBE")
    item = manager.inbox.add_approval("s1", "Run it?")
    asyncio.run(manager.mirror_inbox_item(item))
    records = _records(manager, item.id)
    check(
        "投递结果落库（status=delivered + 渠道/目标）",
        bool(records) and records[0].get("status") == "delivered"
        and records[0].get("channel") == "slack"
        and records[0].get("target") == "C_PROBE",
        "" if records else "条目上没有 deliveries 字段（旧路径丢掉了 deliver() 的 bool）",
    )

    # 3. The same item is never delivered twice to the same transport.
    before = len(gateway.calls)
    asyncio.run(manager.mirror_inbox_item(item))
    check(
        "同一条目对同一传输不重复投递",
        len(gateway.calls) == before,
        f"第二次镜像又发了 {len(gateway.calls) - before} 次",
    )

    # 4. Unwired Slack degrades honestly and says why.
    bare = _manager(os.path.join(root, "bare"))
    bare.inbox_routing.set_binding("default", channel="slack", target="C_PROBE")
    item2 = bare.inbox.add_approval("s1", "Run it?")
    asyncio.run(bare.mirror_inbox_item(item2))
    records2 = _records(bare, item2.id)
    check(
        "未接线时如实降级（status=unwired + 原因）",
        bool(records2)
        and records2[0].get("status") == "unwired"
        and "网关未启动" in str(records2[0].get("reason", "")),
        "" if records2 else "没有任何降级记录",
    )

    # 5. An employee's declared channels are the routing table for its sessions.
    staffed = _manager(os.path.join(root, "staffed"))
    staffed.gateway = StubGateway()
    staffed.inbox_routing.set_binding("default", channel="slack", target="C_PROBE")
    staffed.employees.create(
        {
            "id": "emp-probe",
            "name": "Probe Employee",
            "channels": [{"channel": "slack", "target": "C_EMPLOYEE"}],
        }
    )
    staffed.session_store.save(
        SessionRecord(
            session_id="s-emp",
            workspace="",
            model="stub",
            mode="interactive",
            agent="cowork",
            employee_id="emp-probe",
        )
    )
    item3 = staffed.inbox.add_approval("s-emp", "Run it?")
    asyncio.run(staffed.mirror_inbox_item(item3))
    records3 = _records(staffed, item3.id)
    check(
        "按员工路由（Employee.channels 声明生效）",
        bool(records3) and records3[0].get("target") == "C_EMPLOYEE"
        and records3[0].get("source") == "employee.channels",
    )

    # 6. The answer's author and transport are recorded, and the loser cannot overwrite them.
    item4 = manager.inbox.add_approval("s1", "Run it?")
    try:
        won = manager.inbox.resolve(item4.id, "allow", actor="U_OWNER", via="slack")
        lost = manager.inbox.resolve(item4.id, "deny", actor="U_LOCAL", via="in-app")
        author = getattr(manager.inbox.get(item4.id), "resolved_by", "")
        via = getattr(manager.inbox.get(item4.id), "resolved_via", "")
        attribution_ok = author == "U_OWNER" and via == "slack"
    except TypeError as exc:  # the pre-change signature had no attribution at all
        won, lost, attribution_ok = f"TypeError: {exc}", None, False
    check(
        "回答来源可追溯（resolved_by / resolved_via）",
        won is True and lost is False and attribution_ok,
        f"winner={won!r} attribution_recorded={attribution_ok}",
    )

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
