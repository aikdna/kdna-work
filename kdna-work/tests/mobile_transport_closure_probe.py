#!/usr/bin/env python3
"""阶段 2 收口 probe — the red→green witness for the mobile frame admission gate.

Run it in a checkout at the **previous HEAD** to see every line FAIL: there was no frame
admission gate at all, so a malformed cloud frame raised out of the socket loop, an answer
without a resolution resolved the item with an empty string, a structured resolution was
stringified into an answer, one of our own outbound frame kinds arriving inbound was only
generically "unknown", and a frame carrying content field names was accepted. This tree refuses
each of them by name and records the refusal.

    python3 tests/mobile_transport_closure_probe.py     # 0 = every capability claim holds

What this probe does **not** re-witness: the phone already being a registered adapter of
``InboxTransport``, cross-transport first-responder-wins and the unwired→retry path — those
landed in the previous unit and are pinned by ``tests/device_outbound_probe.py`` (12/12),
``tests/test_mobile_relay.py`` and ``tests/test_mobile_transport_closure.py``.

Everything runs under a temporary ``COWORKER_STATE_DIR`` with a stub cloud: no socket is opened,
no external message is sent, and the real ``~/.kdnawork/state`` is never touched.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_STATE = tempfile.mkdtemp(prefix="mobile-closure-probe-")
os.environ["COWORKER_STATE_DIR"] = os.path.join(_STATE, "state")

from coworker.providers import ModelCapabilities, ProviderClient  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

MARKER = "PROBE-CANARY-never-in-a-frame"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


def probe(name: str, fn) -> None:
    """Run one capability check. A missing capability raises — that is a FAIL, not a crash."""
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 — the pre-change tree is exactly this case
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    check(name, ok, detail)


class StubCloud:
    """A cloud relay stand-in: records frames, answers state(), never opens a socket."""

    def __init__(self) -> None:
        self.frames: list[dict] = []

    def state(self) -> str:
        return "live"

    async def send(self, frame: dict) -> bool:
        self.frames.append(json.loads(json.dumps(frame)))
        return True


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


_N = [0]


def _manager() -> SessionManager:
    _N[0] += 1
    return SessionManager(
        data_dir=Path(_STATE) / f"data-{_N[0]}", provider=NoTurnsProvider()
    )


def _paired(manager: SessionManager) -> tuple[str, str]:
    started = manager.begin_device_pairing()
    manager.submit_device_pairing(
        pairing_id=started["pairing_id"],
        code=started["code"],
        device_name="probe-phone",
        platform="ios",
        public_key="pk-probe",
    )
    decided = asyncio.run(manager.decide_device_pairing(started["pairing_id"], approve=True))
    return decided["device"]["device_id"], decided["credentials"]["access_token"]


# -- the checks ---------------------------------------------------------------------
def c1_gate_exists():
    module = importlib.import_module("coworker.mobile_relay")
    gate = getattr(module, "check_inbound_frame", None)
    codes = [
        getattr(module, name, None)
        for name in (
            "CODE_MALFORMED_FRAME",
            "CODE_FRAME_NOT_ALLOWED",
            "CODE_CONTENT_NOT_ALLOWED",
            "CODE_MISSING_RESOLUTION",
            "CODE_STALE_REVISION",
        )
    ]
    return (
        callable(gate) and all(codes),
        f"check_inbound_frame={callable(gate)} codes={codes}",
    )


def c2_malformed_frame_is_refused():
    manager = _manager()
    out = asyncio.run(manager.accept_mobile_frame("not-a-frame"))
    return (
        out.get("ok") is False and out.get("code") == "malformed_frame",
        f"code={out.get('code')!r}",
    )


def c3_answer_without_resolution():
    manager = _manager()
    device_id, token = _paired(manager)
    item = manager.inbox.add_approval("s1", "Run it?")
    out = asyncio.run(
        manager.accept_mobile_frame(
            {"kind": "answer", "device_id": device_id, "device_token": token,
             "item_id": item.id}
        )
    )
    state = getattr(manager.inbox.get(item.id), "state", "")
    return (
        out.get("code") == "missing_resolution" and state == "pending",
        f"code={out.get('code')!r} state={state!r}",
    )


def c4_non_string_resolution():
    module = importlib.import_module("coworker.mobile_relay")
    gate = getattr(module, "check_inbound_frame", None)
    if gate is None:
        return False, "no gate"
    ok, code, reason = gate(
        {"kind": "answer", "item_id": "i", "resolution": {"wrapped": "allow"}}
    )
    return (ok is False and code == "invalid_resolution", f"{code}: {reason}")


def c5_outbound_kind_inbound():
    module = importlib.import_module("coworker.mobile_relay")
    gate = getattr(module, "check_inbound_frame", None)
    if gate is None:
        return False, "no gate"
    out = {kind: gate({"kind": kind})[1] for kind in
           ("inbox_item", "delivery_result", "pair_approved", "device_revoked")}
    return (
        set(out.values()) == {"frame_not_allowed"},
        f"{out}",
    )


def c6_content_names_refused():
    module = importlib.import_module("coworker.mobile_relay")
    gate = getattr(module, "check_inbound_frame", None)
    if gate is None:
        return False, "no gate"
    ok, code, _reason = gate(
        {"kind": "answer", "item_id": "i", "resolution": "allow", "body": MARKER}
    )
    return (ok is False and code == "content_not_allowed", f"code={code}")


def c7_stale_revision_reads_the_item():
    manager = _manager()
    device_id, token = _paired(manager)
    item = manager.inbox.add_approval("s1", "Run it?")
    manager.inbox.bump_revision(item.id)
    out = asyncio.run(
        manager.accept_mobile_frame(
            {"kind": "answer", "device_id": device_id, "device_token": token,
             "item_id": item.id, "resolution": "allow", "revision": 1}
        )
    )
    return (
        out.get("code") == "stale_revision"
        and getattr(manager.inbox.get(item.id), "state", "") == "pending",
        f"code={out.get('code')!r} state={getattr(item, 'state', None)!r}",
    )


def c8_refusals_are_audited():
    manager = _manager()
    asyncio.run(manager.accept_mobile_frame("not-a-frame"))
    rows = manager.list_inbox_audit(action="frame")
    codes = {row["result"] for row in rows}
    return ("malformed_frame" in codes, f"audit codes={sorted(codes)}")


def c9_manager_uses_the_gate():
    manager_source = (
        Path(__file__).resolve().parents[1] / "coworker" / "server" / "manager.py"
    ).read_text(encoding="utf-8")
    devices_source = (
        Path(__file__).resolve().parents[1] / "coworker" / "devices.py"
    ).read_text(encoding="utf-8")
    return (
        "check_inbound_frame(" in manager_source and "isinstance(frame, dict)" in devices_source,
        "manager gate + device guard present",
    )


def c10_relay_survives_a_non_object_frame():
    from coworker.connectors import relay_client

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
            await asyncio.Event().wait()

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
        await hub.start()
        await hub.wait_dispatched(1)
        await hub.stop()
        return hub, seen

    hub, seen = asyncio.run(run())
    dropped = getattr(hub, "dropped_frames", None)
    return (
        seen == [{"provider": "mobile", "kind": "answer"}] and dropped == 1,
        f"dispatched={len(seen)} dropped_frames={dropped}",
    )


CHECKS = [
    ("帧准入表存在且可执行（check_inbound_frame + 拒绝码）", c1_gate_exists),
    ("非对象帧被明确拒绝（malformed_frame），不抛异常", c2_malformed_frame_is_refused),
    ("回答帧缺 resolution 被拒，条目保持 pending", c3_answer_without_resolution),
    ("本机出站帧类型不得作为入站帧（frame_not_allowed）", c5_outbound_kind_inbound),
    ("resolution 非字符串被拒（不被字符串化）", c4_non_string_resolution),
    ("入站帧带内容字段名被拒（content_not_allowed）", c6_content_names_refused),
    ("声称落后的 revision 被拒（stale_revision），条目保持 pending", c7_stale_revision_reads_the_item),
    ("每次拒绝都写本机审计（inbox_events）", c8_refusals_are_audited),
    ("准入表由 manager 真正使用（不是死代码）", c9_manager_uses_the_gate),
    ("共享中继 socket 不被非对象帧打死（dropped_frames）", c10_relay_survives_a_non_object_frame),
]


def main() -> int:
    for name, fn in CHECKS:
        probe(name, fn)
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
