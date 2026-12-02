"""阶段 4 — the closed loop over real sockets: real relay + real desktop + a stub phone.

This is the one test in the repository that crosses the repository boundary. It starts the
sibling relay checkout as a **subprocess** (the same `python -m kdnawork_relay serve` the relay's
own `scripts/relay.sh start` runs), wires the real ``SessionManager`` to it over a real WebSocket,
and drives a stub phone through the whole handshake:

    桌面向中继要配对码 → 手机拿码 → 中继转发 pair_request → 桌面批准 → 手机领取凭据
    → 桌面投递一条待决项 → 手机回答 → 桌面 resolve（先回先赢）

Everything is on 127.0.0.1: no external request is made, no cloud account is touched, and no
credential is printed. The point of the test is exactly the seam that used to be open — the
desktop admits a credential **it never minted**, because the relay signed it and the desktop
verifies the signature plus its own registry.

Skipped (loudly, with the path) when the relay checkout is not next to this one; set
``KDNWORK_RELAY_CHECKOUT`` to point at it explicitly.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import coworker.relay_tokens as relay_tokens
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager

RELAY_CHECKOUT = Path(
    os.environ.get("KDNWORK_RELAY_CHECKOUT")
    or Path(__file__).resolve().parents[3] / "relay"
)
RELAY_AVAILABLE = (RELAY_CHECKOUT / "kdnawork_relay" / "__main__.py").is_file()

pytestmark = pytest.mark.skipif(
    not RELAY_AVAILABLE,
    reason=(
        f"relay checkout not found at {RELAY_CHECKOUT}; "
        "set KDNWORK_RELAY_CHECKOUT to run the cross-repository loop"
    ),
)

#: The desktop's relay identity for this run (R4: an operator-provisioned token, never a wall
#: session). It is a local development value, generated for one test process.
DESKTOP_TOKEN = "phase4-local-desktop-token"


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


class RelayProcess:
    """The real relay, started the way its own quick start starts it."""

    def __init__(self, checkout: Path, state_dir: Path, token: str) -> None:
        self.checkout = checkout
        self.state_dir = state_dir
        self.token = token
        self.process: subprocess.Popen | None = None
        self.port = 0
        self.output: list[str] = []

    def start(self, *, timeout: float = 20.0) -> None:
        env = dict(os.environ)
        env["KDNWORK_RELAY_DESKTOP_TOKEN"] = self.token
        env.pop("KDNWORK_RELAY_STATE_DIR", None)
        self.process = subprocess.Popen(
            [
                sys.executable, "-m", "kdnawork_relay", "serve",
                "--state-dir", str(self.state_dir),
                "--host", "127.0.0.1",
                "--port", "0",
            ],
            cwd=str(self.checkout),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.time() + timeout
        port_file = self.state_dir / "relay.port"
        while time.time() < deadline:
            if port_file.is_file():
                try:
                    self.port = int(port_file.read_text(encoding="utf-8").strip())
                except ValueError:
                    self.port = 0
                if self.port and self.health() is not None:
                    return
            if self.process.poll() is not None:
                raise AssertionError(f"中继进程提前退出：{self._drain()}")
            time.sleep(0.1)
        raise AssertionError(f"中继 {timeout}s 内未就绪：{self._drain()}")

    def _drain(self) -> str:
        if self.process is not None and self.process.stdout is not None:
            try:
                self.output.append(self.process.stdout.read())
            except Exception:  # noqa: BLE001 - diagnostics only
                pass
        return "".join(self.output)[-2000:]

    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/relay"

    def health(self) -> dict | None:
        try:
            with urllib.request.urlopen(f"{self.base()}/health", timeout=2) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - defensive
            self.process.kill()
            self.process.wait(timeout=5)
        self.process = None


async def http_json(port: int, method: str, path: str, *, token: str = "", body=None):
    def call():
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=data, method=method
        )
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    return await asyncio.to_thread(call)


async def poll(predicate, *, timeout: float = 10.0, label: str = "条件"):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"等待超时：{label}")


async def recv_kind(socket, kind: str, *, timeout: float = 10.0) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise AssertionError(f"没有在 {timeout}s 内收到设备帧 {kind}")
        raw = await asyncio.wait_for(socket.recv(), remaining)
        frame = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        if isinstance(frame, dict) and frame.get("kind") == kind:
            return frame


def test_the_desktop_and_the_relay_handshake_end_to_end(tmp_path, monkeypatch):
    import websockets

    monkeypatch.setenv("KDNWORK_MOBILE_RELAY_TOKEN", DESKTOP_TOKEN)
    relay = RelayProcess(RELAY_CHECKOUT, tmp_path / "relay-state", DESKTOP_TOKEN)
    relay.state_dir.mkdir(parents=True, exist_ok=True)
    relay.start()
    manager = SessionManager(data_dir=tmp_path / "desktop-data", provider=NoTurnsProvider())

    async def scenario():
        from coworker.connectors.relay_client import RelayHub

        hub = RelayHub(relay.ws_url, manager._mobile_relay_token)
        hub.register("mobile", manager._on_mobile_frame)
        manager._mobile_relay_hub = hub

        # 0. connection establishment: the desktop opens the socket and pins the relay's key.
        started = await manager.start_mobile_relay()
        assert started["ok"] is True, started
        anchor = manager.devices.relay_trust()
        assert anchor["installed"] is True and anchor["public_key"]
        assert anchor["key_id"] and anchor["source"] == relay.base()

        # 1. the desktop asks the relay for the pairing challenge it will display.
        challenge = await manager.begin_relay_pairing()
        assert challenge["ok"] is True, challenge
        assert challenge["pairing_id"] and challenge["code"]

        # 2. the phone redeems the code at the relay; a correct code still yields no credential.
        status, submitted = await http_json(
            relay.port,
            "POST",
            "/pairing/requests",
            body={
                "pairing_id": challenge["pairing_id"],
                "code": challenge["code"],
                "device_name": "stub-phone",
                "platform": "ios",
                "public_key": "stub-phone-public-key",
            },
        )
        assert status == 200 and submitted["ok"] is True, submitted
        assert submitted["credentials"] is None

        # 3. the relay forwards the first pair_request, and the desktop's PRE-authority channel
        #    turns it into a request the owner can decide (this is R2).
        await poll(
            lambda: any(
                p["pairing_id"] == challenge["pairing_id"]
                for p in manager.devices.pending_pairings()
            ),
            label="桌面收到配对提示",
        )
        pending = [
            p for p in manager.devices.pending_pairings()
            if p["pairing_id"] == challenge["pairing_id"]
        ][0]
        assert pending["origin"] == "relay" and pending["device_name"] == "stub-phone"
        assert manager.devices.list() == []  # a hint still registers nothing

        # 4. the owner approves: the desktop registers its own roster entry and tells the relay.
        decided = await manager.decide_device_pairing(challenge["pairing_id"], approve=True)
        assert decided["ok"] is True, decided
        assert decided["issuer"] == "relay"
        assert decided["credentials"] is None  # the desktop does not mint
        device_id = decided["device"]["device_id"]
        assert manager.devices.get(device_id).public_key == "stub-phone-public-key"

        # 5. the phone claims its credential from the relay, and it is the relay's signature that
        #    makes it usable -- the desktop has never seen this string before.
        status, claimed = 0, {}
        for _ in range(60):
            status, claimed = await http_json(
                relay.port,
                "POST",
                f"/pairing/requests/{challenge['pairing_id']}/claim",
                body={"claim_token": submitted["claim_token"]},
            )
            if status == 200:
                break
            await asyncio.sleep(0.05)
        assert status == 200 and claimed["ok"] is True, claimed
        device_token = claimed["access_token"]
        parsed = relay_tokens.verify_device_token(
            device_token, anchor["public_key"], now=time.time()
        )
        assert parsed["device_id"] == device_id
        # The payload names the device the desktop approved, and the signed bytes are base64url --
        # the identifier is not sitting in the clear in the credential string.
        assert device_id not in device_token

        # 6. the phone opens its frame socket.
        device = await websockets.connect(
            relay.ws_url, additional_headers={"Authorization": f"Bearer {device_token}"}
        )
        notice = (await recv_kind(device, "notice"))["notice"]
        assert notice["subject"] == "connection" and notice["desktop_online"] is True

        # 7. the desktop delivers one pending item to the phone.
        item = manager.inbox.add_approval("s1", "Run the deploy?")
        await manager.mirror_inbox_item(item)
        assert [d["status"] for d in item.deliveries] == ["delivered"], item.deliveries
        frame = await recv_kind(device, "inbox_item")
        assert frame["item"]["item_id"] == item.id
        assert frame["item"]["title_short"] == "Run the deploy?"
        assert "body" not in json.dumps(frame, ensure_ascii=False)

        await device.send(json.dumps({
            "kind": "ack",
            "device_id": device_id,
            "device_token": device_token,
            "item_id": item.id,
            "revision": 1,
        }))

        # 8. the phone answers; the relay forwards it; the desktop's frame gate admits a credential
        #    it did not mint and the one state machine resolves the item.
        await device.send(json.dumps({
            "kind": "answer",
            "device_id": device_id,
            "device_token": device_token,
            "item_id": item.id,
            "revision": 1,
            "resolution": "allow",
            "client_nonce": "nonce-1",
        }))
        await poll(lambda: item.state == "resolved", label="条目被手机答案 resolve")
        assert item.resolved_by_device == device_id
        assert item.resolution == "allow"

        # 9. first responder wins: the in-app composer answering afterwards changes nothing.
        second = await manager.resolve_inbox(item.id, "deny", actor="composer", via="composer")
        assert second is False
        assert item.resolution == "allow" and item.resolved_by_device == device_id

        await device.close()
        return device_id, item.id

    async def run_scenario():
        return await scenario()

    try:
        device_id, item_id = asyncio.run(run_scenario())
    finally:
        relay.stop()

    # 10. the desktop's own audit trail names the device and the channel, and no credential
    #     appears anywhere the desktop stores.
    assert manager.list_inbox_audit(action="frame") == []  # nothing was refused
    rows = manager.list_inbox_audit()
    assert any(
        r["device_id"] == device_id and r["via"] == "mobile" and r["result"] == "ok"
        for r in rows
    )
    assert any(r["result"] == "lost_race" for r in rows)  # the composer lost, on the record
    assert any(
        r["result"] == "requested" for r in manager.list_inbox_audit(action="pair")
    )
    desktop_state = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in sorted((tmp_path / "desktop-data").rglob("*"))
        if path.is_file()
    )
    assert DESKTOP_TOKEN not in desktop_state  # the relay identity is never written down
    assert item_id in desktop_state  # ... while the item it resolved certainly is


def test_a_credential_from_a_foreign_issuer_is_refused_at_both_gates(tmp_path, monkeypatch):
    """The cross-side negative case, over real sockets rather than in-process objects.

    A **different** relay signs a credential for a device this desktop approved (the frozen
    ``wrong_issuer`` vector, so the bytes are the same ones the relay repository's own test uses).
    Two independent gates then say no: the live relay will not open a device socket for a
    credential it did not issue, and — if such a frame arrived anyway, which is what "the relay is
    compromised" looks like — the desktop refuses it by name and the item stays pending.
    """

    import websockets

    fixtures = Path(__file__).parent / "fixtures"
    vectors = json.loads((fixtures / "device_token_vectors.json").read_text(encoding="utf-8"))
    alien = vectors["wrong_issuer"]["token"]
    device_id = vectors["vectors"][0]["device_id"]

    monkeypatch.setenv("KDNWORK_MOBILE_RELAY_TOKEN", DESKTOP_TOKEN)
    relay = RelayProcess(RELAY_CHECKOUT, tmp_path / "relay-state", DESKTOP_TOKEN)
    relay.state_dir.mkdir(parents=True, exist_ok=True)
    relay.start()
    manager = SessionManager(data_dir=tmp_path / "desktop-data", provider=NoTurnsProvider())

    async def scenario():
        from coworker.connectors.relay_client import RelayHub

        hub = RelayHub(relay.ws_url, manager._mobile_relay_token)
        hub.register("mobile", manager._on_mobile_frame)
        manager._mobile_relay_hub = hub
        started = await manager.start_mobile_relay()
        assert started["ok"] is True, started
        trusted = manager.devices.relay_trust()["public_key"]
        # The live relay's key is not the key that signed the alien token.
        assert trusted != vectors["other_issuer"]["public_key"]

        # Gate 1: the relay refuses the socket (its own registry has no such credential).
        with pytest.raises(Exception) as socket_refused:
            await websockets.connect(
                relay.ws_url, additional_headers={"Authorization": f"Bearer {alien}"}
            )
        assert "401" in str(socket_refused.value)
        status, health = await http_json(relay.port, "GET", "/health")
        assert status == 200 and health["status"]["device_sessions"] == 0

        # Gate 2: the desktop refuses the frame by name; the item is untouched.
        manager.devices.register(device_name="stub-phone", device_id=device_id)
        item = manager.inbox.add_approval("s1", "Run the deploy?")
        out = await manager.accept_mobile_frame(
            {
                "kind": "answer",
                "device_id": device_id,
                "device_token": alien,
                "item_id": item.id,
                "resolution": "allow",
            }
        )
        assert out["ok"] is False and out["code"] == "untrusted_device_token"
        assert item.state == "pending"
        assert manager.list_inbox_audit(action="frame")[0]["result"] == "untrusted_device_token"
        # The alien token really does belong to that device -- it was refused for WHO signed it.
        assert relay_tokens.verify_device_token(
            alien, vectors["other_issuer"]["public_key"], now=1_700_000_000
        )["device_id"] == device_id

    async def run_scenario():
        return await scenario()

    try:
        asyncio.run(run_scenario())
    finally:
        relay.stop()
