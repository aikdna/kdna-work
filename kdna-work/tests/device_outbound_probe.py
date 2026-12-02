#!/usr/bin/env python3
"""Device identity + desktop→cloud outbound probe (阶段 2 evidence) — the red→green witness.

Deliberately reads every new capability through ``importlib`` / ``getattr`` / ``TypeError`` so the
**same file** runs against a pre-change checkout and against this one. Every check prints
PASS/FAIL; the exit code is 0 only when every capability claim holds.

    python3 tests/device_outbound_probe.py        # 0 = all capabilities present

Run it in a checkout at the previous HEAD to see every line FAIL — that is the red half of the
evidence (there was no device concept, no outbound relay direction, no ``resolved_by_device``,
and nothing constrained what an outbound frame may carry).

Never touches the real ``~/.kdnawork/state``: the whole probe runs under a temporary
``COWORKER_STATE_DIR`` and a stub cloud, so no message can leave the machine.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_STATE = tempfile.mkdtemp(prefix="device-probe-")
os.environ["COWORKER_STATE_DIR"] = os.path.join(_STATE, "state")

from coworker.providers import ModelCapabilities, ProviderClient  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

MARKER = "PROBE-CANARY-never-in-the-cloud"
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


def _module(name: str):
    """The module, or None when it does not exist (the pre-change state)."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError:
        return None


def main() -> int:
    manager = SessionManager(data_dir=os.path.join(_STATE, "data"), provider=NoTurnsProvider())
    cloud = StubCloud()
    manager._relay_hub = cloud
    ctx: dict = {}

    # 1. Device identity exists and reuses the machine's own registry (no second identity).
    devices_module = _module("coworker.devices")
    probe(
        "设备身份与注册表存在（coworker.devices）",
        lambda: (devices_module is not None and hasattr(manager, "devices"), ""),
    )

    # 2. Pairing is two-sided: the code alone yields nothing, approval mints the credential.
    def _pair():
        started = manager.begin_device_pairing()
        submitted = manager.submit_device_pairing(
            pairing_id=started["pairing_id"], code=started["code"], device_name="probe-phone"
        )
        ctx["started"] = started
        ctx["submitted"] = submitted
        return (
            submitted.get("ok") is True and submitted.get("credentials") is None,
            f"submitted.ok={submitted.get('ok')} credentials={submitted.get('credentials')!r}",
        )

    probe("只有配对码拿不到 token（配对需双侧批准）", _pair)

    def _approve():
        decided = asyncio.run(manager.decide_device_pairing(ctx["started"]["pairing_id"], approve=True))
        device = decided.get("device") or {}
        credentials = decided.get("credentials") or {}
        ctx["device_id"] = str(device.get("device_id") or "")
        ctx["token"] = str(credentials.get("access_token") or "")
        ctx["refresh_token"] = str(credentials.get("refresh_token") or "")
        return (
            bool(ctx["device_id"]) and bool(ctx["token"]) and bool(ctx["refresh_token"]),
            f"device_id={'set' if ctx['device_id'] else 'missing'}",
        )

    probe("桌面批准后才签发设备凭据", _approve)

    # 3. The desktop → cloud direction exists on the same relay socket.
    relay = _module("coworker.connectors.relay_client")
    probe(
        "中继出站方向存在（RelayTransport.send / RelayHub.send）",
        lambda: (
            relay is not None
            and hasattr(relay.RelayTransport, "send")
            and hasattr(relay.RelayHub, "send"),
            f"transport_send={relay is not None and hasattr(relay.RelayTransport, 'send')} "
            f"hub_send={relay is not None and hasattr(relay.RelayHub, 'send')}",
        ),
    )

    # 4. An item reaches the phone as a whitelisted summary — never the body or arguments.
    def _deliver():
        item = manager.inbox.add_approval(
            "s1",
            "Run `write_file`?",
            body=f"reason {MARKER}",
            data={"arguments": {"path": f"/tmp/{MARKER}"}},
        )
        ctx["item"] = item
        asyncio.run(manager.mirror_inbox_item(item))
        mobile = [d for d in item.deliveries if d.get("channel") == "mobile"]
        ctx["mobile"] = mobile
        return (
            bool(mobile)
            and mobile[0].get("status") == "delivered"
            and mobile[0].get("target") == ctx.get("device_id"),
            f"records={[(d.get('channel'), d.get('target'), d.get('status')) for d in item.deliveries]}",
        )

    probe(
        "待决定项按设备投递并留下投递记录（含设备维度）",
        _deliver,
    )

    def _summary_boundary():
        item_frames = [f for f in cloud.frames if f.get("kind") == "inbox_item"]
        summary = (item_frames[0].get("item") if item_frames else {}) or {}
        ctx["item_frames"] = item_frames
        ctx["summary"] = summary
        return (
            bool(item_frames)
            and "body" not in summary
            and "data" not in summary
            and MARKER not in json.dumps(cloud.frames, ensure_ascii=False),
            f"summary keys={sorted(summary)}",
        )

    probe(
        "出站帧只带条目摘要与 id（无正文 / 无全量工具参数）",
        _summary_boundary,
    )

    def _whitelist():
        boundary = _module("coworker.mobile_relay")
        if boundary is None:
            raise AttributeError("coworker.mobile_relay 不存在")
        frame = ctx["item_frames"][0]
        try:
            boundary.assert_frame_allowed({**frame, "item": {**ctx["summary"], "body": "x"}})
        except Exception:  # noqa: BLE001 — refusal is the point
            return True, "白名单外字段被拒"
        return False, "白名单外字段竟然通过"

    probe("帧白名单可执行（出现白名单外字段即失败）", _whitelist)

    # 5. An answer from the phone lands on the ordinary state machine and records its device.
    def _answer():
        answered = asyncio.run(
            manager.accept_mobile_frame(
                {
                    "kind": "answer",
                    "device_id": ctx["device_id"],
                    "device_token": ctx["token"],
                    "item_id": ctx["item"].id,
                    "resolution": "allow",
                }
            )
        )
        ctx["answered"] = answered
        resolved = manager.inbox.get(ctx["item"].id)
        return (
            answered.get("resolved") is True
            and resolved.state == "resolved"
            and getattr(resolved, "resolved_by_device", "") == ctx["device_id"]
            and getattr(resolved, "resolved_via", "") == "mobile",
            f"resolved_via={getattr(resolved, 'resolved_via', None)!r}",
        )

    probe(
        "手机回答生效并记录「哪台设备」",
        _answer,
    )

    def _audit():
        rows = manager.list_inbox_audit(item_id=ctx["item"].id)
        return (
            bool(rows)
            and rows[0].get("device_id") == ctx["device_id"]
            and rows[0].get("action") == "approve",
            f"rows={(rows[0] if rows else {})!r}",
        )

    probe(
        "审计可回答「哪台设备/哪个渠道、何时、谁回答了什么」",
        _audit,
    )

    # 6. Revocation is immediate: the old access token *and* the old refresh token both fail.
    def _revoke():
        asyncio.run(manager.revoke_device(ctx["device_id"], reason="probe"))
        revoked = asyncio.run(
            manager.accept_mobile_frame(
                {"kind": "answer", "device_id": ctx["device_id"], "device_token": ctx["token"],
                 "item_id": ctx["item"].id, "resolution": "deny"}
            )
        )
        refresh_out = manager.devices.refresh(ctx["refresh_token"])
        return (
            revoked.get("code") == "device_revoked" and refresh_out.get("code") == "device_revoked",
            f"frame={revoked.get('code')!r} refresh={refresh_out.get('code')!r}",
        )

    probe(
        "撤销后 access 与 refresh 立即失效（device_revoked）",
        _revoke,
    )
    probe(
        "撤销会通知云端（device_revoked 帧已记录）",
        lambda: (any(f.get("kind") == "device_revoked" for f in cloud.frames), ""),
    )

    # 7. The cloud-side record contains no session content, while the desktop's own store does.
    def _canary():
        outbound = manager.mobile_relay.path
        inbox = manager.inbox.path
        cloud_blob = outbound.read_text(encoding="utf-8") if outbound and outbound.is_file() else ""
        local_blob = inbox.read_text(encoding="utf-8") if inbox and inbox.is_file() else ""
        return (
            MARKER not in cloud_blob and MARKER in local_blob,
            f"outbound_hits={cloud_blob.count(MARKER)} local_hits={local_blob.count(MARKER)}",
        )

    probe(
        "出站侧零内容命中，本机 inbox.json 可见（链路确实走过）",
        _canary,
    )

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
