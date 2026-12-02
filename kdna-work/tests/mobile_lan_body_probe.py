#!/usr/bin/env python3
"""阶段 7 evidence probe: the LAN body listener, over a real **non-loopback** socket.

``tests/test_mobile_body_lan.py`` pins the mechanism on ``127.0.0.1`` (so the suite is hermetic and
portable). This probe adds the one thing a unit test cannot: it binds the address the switch would
really publish on — this machine's own LAN address, as ``resolve_direct_bind()`` derives it — and
then talks to it with a real HTTP client, from the *other* side of the interface.

Every check prints PASS/FAIL; the exit code is 0 only when all of them hold.

    python3 tests/mobile_lan_body_probe.py        # 0 = the LAN listener behaves as documented

It prints the address it used so the result can be reproduced, and it names each refusal code
instead of collapsing them. Never touches ``~/.kdnawork``: a temporary ``COWORKER_STATE_DIR`` is
used, and the listener is stopped before the process exits.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_STATE = tempfile.mkdtemp(prefix="lan-body-probe-")
os.environ["COWORKER_STATE_DIR"] = os.path.join(_STATE, "state")
os.environ.pop("KDNWORK_MOBILE_DIRECT_BIND", None)

from coworker.devices import DeviceRegistry  # noqa: E402
from coworker.providers import ModelCapabilities, ProviderClient  # noqa: E402
from coworker.server import SessionManager  # noqa: E402
from coworker.server import direct_body  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
VECTORS = json.loads((FIXTURES / "device_token_vectors.json").read_text(encoding="utf-8"))
ISSUER_KEY = VECTORS["issuer"]["public_key"]
CLAIM = VECTORS["vectors"][0]
DEVICE_ID = CLAIM["device_id"]
BEFORE_EXPIRY = 1_700_000_000.0

#: The body must come out of the response and appear nowhere else.
CANARY = "局域网探针正文 canary-7e51：只有这台电脑拥有它。"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


def _get(address: str, port: int, path: str, headers: dict | None = None):
    connection = http.client.HTTPConnection(address, port, timeout=5)
    try:
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8")
    finally:
        connection.close()


def main() -> int:
    # 1. The switch: unset ⇒ closed, with the port it would have used still known.
    closed = direct_body.resolve_direct_bind({})
    check(
        "默认关：不设开关时解析结果就是 loopback，且不猜地址",
        closed.enabled is False and closed.address is None and closed.mode == direct_body.BIND_LOOPBACK,
        closed.reason,
    )

    # 2. The same resolver, this time asked for `lan`: where would the desktop publish?
    opened = direct_body.resolve_direct_bind({direct_body.ENV_BIND: "lan"})
    if not opened.enabled:
        check("本机有可发布的非回环地址", False, opened.reason)
        return _report()
    address = opened.address or ""
    check(
        "lan 打开：解析出的地址是本机非回环地址",
        bool(address) and not address.startswith("127."),
        f"address={address} port={opened.port}",
    )

    # 3. A real desktop with one paired device and one pending item carrying the canary.
    manager = SessionManager(data_dir=Path(_STATE) / "data", provider=NoTurnsProvider())
    manager.devices = DeviceRegistry(
        Path(_STATE) / "data" / "devices.json", clock=lambda: BEFORE_EXPIRY
    )
    manager.devices.register(device_name="iPhone", platform="ios", device_id=DEVICE_ID)
    manager.install_relay_trust(ISSUER_KEY, source="ws://127.0.0.1:9/relay")
    item = manager.inbox.add_approval("s1", "Run the deploy?", body=CANARY)

    lines: list[str] = []
    bind = direct_body.resolve_direct_bind(
        {direct_body.ENV_BIND: "lan", direct_body.ENV_PORT: "0"}
    )
    # Port 0 is refused by the parser (it wants 1–65535); pin a free one instead.
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((address, 0))
        port = int(probe.getsockname()[1])
    bind = direct_body.DirectBind(
        requested="lan", mode=direct_body.BIND_LAN, address=address, port=port, reason="probe"
    )
    listener = direct_body.start_direct_lan_listener(manager, bind=bind, log=lines.append)
    if listener is None:
        check("局域网监听真的起来了", False, " | ".join(lines))
        return _report()
    check(
        "局域网监听真的起来了，并打印了手机该填的地址",
        any("手机端配 direct.base_url" in line for line in lines),
        listener.base_url,
    )

    try:
        # 4. The same port, seen from the LAN side: reachable, and it answers exactly one route.
        status, _headers, text = _get(
            address, port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
        )
        payload = json.loads(text) if status == 200 else {}
        check(
            "非回环地址上真取到正文（真 HTTP 往返）",
            status == 200 and payload.get("body") == CANARY,
            f"status={status} source={payload.get('source')}",
        )
        _status, headers, _text = _get(
            address, port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
        )
        check(
            "响应仍是 no-store",
            headers.get("cache-control") == "no-store",
            f"cache-control={headers.get('cache-control')}",
        )

        # 5. The gate is unchanged: no token / a foreign issuer's token are refused **by name**.
        no_token, _headers, no_token_text = _get(
            address, port, f"/mobile/inbox/items/{item.id}/body"
        )
        check(
            "无 bearer ⇒ invalid_token",
            no_token == 401 and json.loads(no_token_text)["code"] == "invalid_token",
            f"status={no_token}",
        )
        alien, _headers, alien_text = _get(
            address, port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {VECTORS['wrong_issuer']['token']}"},
        )
        check(
            "陌生签发者的令牌 ⇒ untrusted_device_token（不是新码）",
            alien == 401 and json.loads(alien_text)["code"] == "untrusted_device_token",
            f"status={alien}",
        )

        # 6. One route and nothing else: the control plane does not exist on this listener.
        probes = {}
        for path in ("/v1/sessions", "/v1/devices", "/openapi.json", "/docs"):
            probes[path] = _get(
                address, port, path, {"Authorization": f"Bearer {CLAIM['token']}"}
            )[0]
        check(
            "这一个监听上只有正文那一条路由（控制面全是 404）",
            set(probes.values()) == {404},
            " ".join(f"{path}={code}" for path, code in probes.items()),
        )

        # 7. Revocation is re-read per request, on this listener too.
        manager.devices.revoke(DEVICE_ID, reason="phone lost")
        revoked, _headers, revoked_text = _get(
            address, port, f"/mobile/inbox/items/{item.id}/body",
            {"Authorization": f"Bearer {CLAIM['token']}"},
        )
        check(
            "监听开着时撤销设备，下一次请求就被拒（device_revoked）",
            revoked == 401 and json.loads(revoked_text)["code"] == "device_revoked",
            f"status={revoked}",
        )
    finally:
        listener.stop()

    # 8. The socket is gone again, and the body never reached a file or an audit row.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        check(
            "stop() 之后那个端口不再可达",
            probe.connect_ex((address, port)) != 0,
            f"{address}:{port}",
        )
    rows = manager.list_inbox_audit(action="body")
    check(
        "审计只有元数据行（device/item/result），没有正文",
        bool(rows)
        and all("body" not in row for row in rows)
        and CANARY not in json.dumps(rows, ensure_ascii=False),
        f"results={[row['result'] for row in rows]}",
    )
    written = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in sorted(Path(_STATE).rglob("*"))
        if path.is_file()
    )
    check(
        "正文没落盘（canary 在 state 目录 0 命中，条目 id 可见）",
        CANARY not in written and item.id in written,
        f"item={item.id}",
    )
    return _report()


def _report() -> int:
    passed = sum(1 for _name, ok, _detail in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} checks passed")
    return 0 if passed == total and total > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
