#!/usr/bin/env python3
"""Phase 9 acceptance driver: a real relay process, a headless home, a stub phone — no desktop app.

Run it with:

    ../.venv/bin/python tests/headless_dispatch_e2e.py --json-out /tmp/phase9.json

What it drives, on 127.0.0.1 only (no external request, no credential):

1. starts the **relay** from the sibling checkout as a subprocess in `sealed` mode (its own state
   directory, its own port, its own token);
2. starts a **headless home** — ``SessionManager`` in this process, holding the single-owner state
   lock — pointed at that relay. There is no desktop application anywhere in the picture;
3. walks the relay pairing flow with a stub phone: challenge → submit (with the phone's edge
   bundle) → the home records the hint → the home approves → the phone claims its credential;
4. sends one **task dispatch** from the phone over the relay, sealed to the home's published edge
   key, and waits for the home to run it;
5. checks the three things the phase is judged on: the home produced an answer, the *phone* sees
   the result as an item addressed to the task, and the relay's disk never held the sentence.

The output is one JSON object per step plus a final summary, so the evidence document can quote
real command output instead of prose.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional

THIS = Path(__file__).resolve()
# <repo>/kdna-work/tests/this.py  →  <repo>/kdna-work  →  <repo>  →  the sibling applications
KDNA_WORK_ROOT = THIS.parent.parent
REPO_ROOT = KDNA_WORK_ROOT.parent
DEFAULT_RELAY_CHECKOUT = Path(os.environ.get("KDNWORK_RELAY_CHECKOUT") or (REPO_ROOT.parent / "relay"))

sys.path.insert(0, str(KDNA_WORK_ROOT))
sys.path.insert(0, str(THIS.parent))

from stub_model_server import DEFAULT_REPLY, StubModelServer  # noqa: E402

from coworker.edge.service import encode_bundle  # noqa: E402
from coworker.edge import EdgeKeyRing, EdgeParty  # noqa: E402
from coworker.edge.keys import desktop_identity_fingerprint  # noqa: E402
from coworker.edge.sealed import (  # noqa: E402
    DIRECTION_TO_DESKTOP,
    DIRECTION_TO_DEVICE,
    open_content_frame,
    seal_content_frame,
)
from coworker.edge.wire import is_sealed  # noqa: E402
from coworker.home.runner import HeadlessHome  # noqa: E402
from coworker.mobile_relay import encode_task_payload  # noqa: E402
from coworker.tasks import new_task_id, task_item_id  # noqa: E402

RELAY_DESKTOP_TOKEN = "phase9-headless-dispatch-token"
SENTENCE = "把今天的待办整理成三条（阶段 9 验收句）"

#: Nothing here leaves the loopback, so any ambient proxy would only break the local sockets (the
#: desktop's relay client honours `HTTP(S)_PROXY`, and a proxy genuinely cannot reach 127.0.0.1).
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _strip_proxies() -> None:
    """Drop ambient proxies and exempt loopback, because every socket here is 127.0.0.1.

    Done at import time and not only in ``main``: the *desktop's* relay client honours the
    environment, and a caller that imports this module and runs it in-process must get the same
    hermetic socket behaviour the command line does.
    """
    for name in PROXY_VARS:
        os.environ.pop(name, None)
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"


_strip_proxies()


def step(name: str, **fields: Any) -> dict[str, Any]:
    row = {"step": name, **fields}
    print(json.dumps(row, ensure_ascii=False), flush=True)
    return row


# --------------------------------------------------------------------------- #
# the relay process
# --------------------------------------------------------------------------- #
class RelayProcess:
    """The real relay, in its own process, in sealed mode."""

    def __init__(self, checkout: Path, state_dir: Path) -> None:
        self.checkout = Path(checkout)
        self.state_dir = Path(state_dir)
        self.process: Optional[subprocess.Popen] = None
        self.port = 0
        self.output: list[str] = []
        self._reader: Optional[threading.Thread] = None

    def start(self, *, timeout: float = 30.0) -> "RelayProcess":
        env = dict(os.environ)
        env["KDNWORK_RELAY_DESKTOP_TOKEN"] = RELAY_DESKTOP_TOKEN
        env["KDNWORK_RELAY_EDGE_MODE"] = "sealed"
        env.pop("KDNWORK_RELAY_STATE_DIR", None)
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "kdnawork_relay",
                "serve",
                "--state-dir",
                str(self.state_dir),
                "--host",
                "127.0.0.1",
                "--port",
                "0",
            ],
            cwd=str(self.checkout),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()
        deadline = time.time() + timeout
        port_file = self.state_dir / "relay.port"
        while time.time() < deadline:
            if port_file.is_file():
                try:
                    self.port = int(port_file.read_text(encoding="utf-8").strip())
                except ValueError:
                    self.port = 0
                if self.port and self.health() is not None:
                    return self
            if self.process.poll() is not None:
                raise AssertionError(f"relay exited early: {self.drain()}")
            time.sleep(0.1)
        raise AssertionError(f"relay was not ready in {timeout}s: {self.drain()}")

    def health(self) -> Optional[dict]:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/health", timeout=2
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def _pump(self) -> None:
        stream = self.process.stdout if self.process is not None else None
        if stream is None:  # pragma: no cover - Popen was given a pipe
            return
        try:
            for line in stream:
                self.output.append(line)
        except Exception:  # noqa: BLE001 - diagnostics only
            pass

    def drain(self) -> str:
        return "".join(self.output)

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - defensive
            self.process.kill()
            self.process.wait(timeout=5)
        if self._reader is not None:
            self._reader.join(timeout=5)
        self.process = None

    def disk_text(self) -> str:
        """Everything the relay wrote, as one string -- the canary search surface."""
        chunks: list[str] = []
        for path in sorted(self.state_dir.rglob("*")):
            if path.is_file():
                try:
                    chunks.append(path.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
        return "\n".join(chunks)

    def audit_tail(self, limit: int = 30) -> list[dict]:
        """The relay's own audit rows, newest last -- the cross-process half of a diagnosis."""
        path = self.state_dir / "audit.jsonl"
        if not path.is_file():
            return []
        rows: list[dict] = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows[-limit:]


# --------------------------------------------------------------------------- #
# the stub phone
# --------------------------------------------------------------------------- #
async def http_json(port: int, method: str, path: str, *, token: str = "", body: Any = None):
    def call():
        data = json.dumps(body).encode("utf-8") if body is not None else None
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


async def recv_frames(ws, *, timeout: float = 10.0) -> list[dict]:
    """Every frame the socket hands us inside the window (never raises on a timeout)."""
    out: list[dict] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        try:
            raw = await asyncio.wait_for(ws.recv(), max(0.05, remaining))
        except asyncio.TimeoutError:
            break
        try:
            frame = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(frame, dict):
            out.append(frame)
    return out


async def recv_kind(ws, kind: str, *, timeout: float = 10.0) -> Optional[dict]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        try:
            raw = await asyncio.wait_for(ws.recv(), max(0.05, deadline - loop.time()))
        except asyncio.TimeoutError:
            return None
        try:
            frame = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(frame, dict) and frame.get("kind") == kind:
            return frame
    return None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# --------------------------------------------------------------------------- #
# the run
# --------------------------------------------------------------------------- #
async def run(args: argparse.Namespace) -> dict[str, Any]:
    summary: dict[str, Any] = {"ok": False, "steps": []}
    tmp = Path(tempfile.mkdtemp(prefix="phase9-headless-"))
    state = tmp / "state"
    workspace = tmp / "ws"
    relay_state = tmp / "relay-state"
    sessions = tmp / "sessions"
    for path in (state, workspace, relay_state, sessions):
        path.mkdir(parents=True, exist_ok=True)

    stub = StubModelServer()
    stub.start()
    relay = RelayProcess(args.relay_checkout, relay_state)
    home: Optional[HeadlessHome] = None
    try:
        # The home's own settings: a loopback stub model (no credential, no network) and the relay
        # endpoint. `KDNWORK_EDGE_MODE=sealed` is what makes the edge an encrypted one.
        (state / "prefs.json").write_text(
            json.dumps(
                {
                    "default_model": "openai:stub-model",
                    "scratch_base": str(sessions),
                    "onboarding": {"completed": True},
                }
            ),
            encoding="utf-8",
        )
        (state / "secrets.json").write_text(
            json.dumps(
                {
                    "provider:openai": {
                        "type": "api_key",
                        "api_key": "stub-key",
                        "base_url": stub.base_url,
                    },
                    "mobile-relay": {"token": RELAY_DESKTOP_TOKEN},
                }
            ),
            encoding="utf-8",
        )
        os.environ["COWORKER_STATE_DIR"] = str(state)
        os.environ["KDNWORK_EDGE_MODE"] = "sealed"
        os.environ["KDNWORK_WALL_VAULT"] = "file"
        os.environ["KDNWORK_WALL_VAULT_FILE"] = str(tmp / "wall.json")
        os.environ["KDNWORK_MOBILE_RELAY_TOKEN"] = RELAY_DESKTOP_TOKEN

        # The relay first, because its port is a fact the home's configuration has to carry: the
        # home reads `config.toml` when it is constructed, so writing the URL before the relay has
        # an address would configure a socket to port 0.
        relay.start()
        (state / "config.toml").write_text(
            f'mobile_relay_ws_url = "ws://127.0.0.1:{relay.port}/relay"\n', encoding="utf-8"
        )
        health = relay.health() or {}
        summary["steps"].append(
            step(
                "relay_started",
                port=relay.port,
                edge_mode=(health.get("config") or {}).get("edge", {}).get("edge_mode"),
                desktop_app_processes=0,
            )
        )

        home = await HeadlessHome(state, workspace=workspace).__aenter__()
        # The stub provider replaces the router so the turn needs no credential. The *dispatch*,
        # the gates and the transports are the real ones.
        from stub_model_server import DEFAULT_REPLY as _reply

        from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient

        class StubProvider(ProviderClient):
            def complete(self, *, model, messages, tools=None, **settings):
                return AssistantTurn(text=_reply)

            def capabilities(self, model):
                return ModelCapabilities()

        home.manager.provider = StubProvider()
        # The relay socket is opened explicitly, the way the desktop's own "connect the phone
        # channel" path does it. Merely having a hub object is not the same as being connected, and
        # a pairing request announced before the desktop is listening would (correctly) be recorded
        # `unannounced` on the relay.
        started = await home.manager.start_mobile_relay()
        if not started.get("connected"):  # pragma: no cover - setup diagnostics
            step(
                "relay_connect_failed",
                relay_base=home.manager._relay_base(),  # noqa: SLF001 -- diagnostics only
                error=started.get("error"),
            )
        for _ in range(80):
            if home.relay_wired:
                break
            await asyncio.sleep(0.1)
        summary["steps"].append(
            step(
                "headless_home_started",
                relay_wired=home.relay_wired,
                relay_connected=bool(started.get("connected")),
                trust_ok=bool((started.get("trust") or {}).get("ok")),
                edge_mode=home.manager.edge.mode,
                fingerprint=home.manager.edge.fingerprint(),
            )
        )
        if not (home.relay_wired and started.get("connected")):  # pragma: no cover
            raise AssertionError(f"the headless home never connected to the relay: {started}")

        import websockets

        phone = EdgeKeyRing(identity_ikm=b"p" * 32, window_seconds=96 * 3600.0)
        bundle = encode_bundle(phone.identity_public, phone.primary.public)
        #: Everything the phone socket hands over, in arrival order. Collected by one background
        #: reader from the moment the socket opens, so "the relay wrote it" and "the phone read it"
        #: are two separately observable facts instead of one timing guess.
        phone_frames: list[dict] = []
        phone_errors: list[str] = []

        # -- pairing: the relay holds the challenge, the home approves, the relay issues --------
        challenge = await home.manager.begin_relay_pairing()
        assert challenge.get("ok") and challenge["relay_url"] == f"http://127.0.0.1:{relay.port}"
        status, submitted = await http_json(
            relay.port,
            "POST",
            "/pairing/requests",
            body={
                "pairing_id": challenge["pairing_id"],
                "code": challenge["code"],
                "account_id": challenge["account_id"],
                "device_name": "stub-phone",
                "platform": "ios",
                "public_key": bundle,
            },
        )
        assert status == 200, submitted
        # The home records the hint on its relay socket; wait until its registry has the request.
        for _ in range(100):
            pending = home.manager.devices.pending_pairings()
            if pending:
                break
            await asyncio.sleep(0.05)
        assert pending, "the headless home never recorded the pairing hint"
        decision = await home.manager.decide_device_pairing(
            challenge["pairing_id"], approve=True
        )
        assert decision.get("ok"), decision
        assert decision["identity_notice"] == "sent"
        device_id = str((decision.get("device") or {}).get("device_id") or "")
        assert device_id, decision
        for _ in range(80):
            status, claimed = await http_json(
                relay.port,
                "POST",
                f"/pairing/requests/{challenge['pairing_id']}/claim",
                body={"claim_token": submitted["claim_token"]},
            )
            if status == 200:
                break
            await asyncio.sleep(0.05)
        assert status == 200, claimed
        access_token = str(claimed["access_token"])
        summary["steps"].append(
            step(
                "paired_without_gui",
                device_id=device_id,
                device_token_present=bool(access_token),
                pairing_issuer=decision.get("issuer"),
            )
        )
        assert home.manager.devices.is_active(device_id)

        async with websockets.connect(
            f"ws://127.0.0.1:{relay.port}/relay",
            additional_headers={"Authorization": f"Bearer {access_token}"},
        ) as phone_ws:
            async def pump_phone() -> None:
                try:
                    while True:
                        raw = await phone_ws.recv()
                        try:
                            parsed = json.loads(raw)
                        except (TypeError, ValueError) as exc:
                            phone_errors.append(f"undecodable frame: {exc}")
                            continue
                        if isinstance(parsed, dict):
                            phone_frames.append(parsed)
                except Exception as exc:  # noqa: BLE001 - the socket ending is a fact to report
                    phone_errors.append(f"{type(exc).__name__}: {exc}")

            pump = asyncio.create_task(pump_phone())
            await asyncio.sleep(0.3)

            # The real approval sends the phone's first signed message, even before it connects.
            delivered = None
            for _ in range(100):
                delivered = next(
                    (f for f in phone_frames if f.get("kind") == "inbox_item"), None
                )
                if delivered is not None:
                    break
                await asyncio.sleep(0.05)
            assert delivered is not None and is_sealed(delivered), (delivered, phone_errors)
            displayed_fingerprint = home.manager.device_snapshot()["edge"]["ring"]["identity_fingerprint"]
            inner_notice = open_content_frame(
                delivered,
                ring=phone,
                direction=DIRECTION_TO_DEVICE,
                now=phone.now(),
                trust_identity=lambda identity: desktop_identity_fingerprint(identity) == displayed_fingerprint,
            )
            assert inner_notice["device_id"] == device_id
            assert inner_notice["item"]["item_id"] == f"pairing-identity:{challenge['pairing_id']}"
            assert inner_notice["item"]["kind"] == "notification"
            assert inner_notice["item"]["state"] == "resolved"
            assert inner_notice["item"]["session_id"] == ""
            assert home.manager.inbox.get(inner_notice["item"]["item_id"]) is None
            desktop_epoch = str(delivered["epoch"])
            desktop_dh = str(delivered["kdh"])
            summary["steps"].append(
                step(
                    "phone_learned_the_home_key",
                    epoch=desktop_epoch,
                    sealed=is_sealed(delivered),
                    identity_published=bool(delivered.get("kds")),
                    identity_verified=True,
                )
            )

            # -- the dispatch: one sentence, sealed, addressed to the task namespace -----------
            task_id = new_task_id()
            inner = {
                "kind": "answer",
                "device_id": device_id,
                "device_token": access_token,
                "item_id": task_item_id(task_id),
                "resolution": encode_task_payload(
                    task_id=task_id, text=SENTENCE, nonce="n-" + uuid.uuid4().hex[:8]
                ),
                "revision": 1,
                "client_nonce": "n-" + uuid.uuid4().hex[:8],
            }
            sealed_task = seal_content_frame(
                inner,
                {
                    "provider": "mobile",
                    "device_id": device_id,
                    "device_token": access_token,
                    "item_id": inner["item_id"],
                    "revision": 1,
                    "client_nonce": inner["client_nonce"],
                },
                party=EdgeParty(
                    signer_id="stub-phone",
                    identity_ikm=phone.identity_private_ikm(),
                    dh_ikm=phone.primary.ikm,
                    epoch=phone.primary.epoch,
                    epoch_until=int(phone.now() + phone.window_seconds),
                ),
                recipient_public=b64u(desktop_dh),
                direction=DIRECTION_TO_DESKTOP,
            )
            sent_bytes = json.dumps(sealed_task, sort_keys=True)
            await phone_ws.send(sent_bytes)
            # The relay acknowledges with a notice; the task's own progress comes back as an item.
            await asyncio.sleep(1.0)
            notices = [f for f in phone_frames if f.get("kind") == "notice"]
            summary["steps"].append(
                step(
                    "task_dispatched_over_the_encrypted_edge",
                    task_id=task_id,
                    sealed=is_sealed(sealed_task),
                    notices=[
                        n.get("notice", {}).get("status") for n in notices
                    ],
                )
            )

            started_wait = time.time()
            for _ in range(300):
                record = home.manager.tasks.get(task_id)
                if record is not None and record.state in {"answered", "failed"}:
                    break
                await asyncio.sleep(0.1)
            finished_wait = time.time()
            record = home.manager.tasks.get(task_id)
            assert record is not None and record.state == "answered", record.to_dict() if record else None
            step(
                "task_wait_finished",
                waited_seconds=round(finished_wait - started_wait, 3),
                record_state=record.state,
            )

            # The result comes back to the *phone* as an item whose id is the task. Everything the
            # socket hands over is collected and reported, so "nothing arrived" and "something
            # arrived that we did not look for" are different answers.
            result_frame = None
            for _ in range(300):
                result_frame = next(
                    (
                        frame
                        for frame in phone_frames
                        if frame.get("kind") == "inbox_item"
                        and str(frame.get("item_id")) == task_item_id(task_id)
                    ),
                    None,
                )
                if result_frame is not None:
                    break
                await asyncio.sleep(0.05)
            step(
                "relay_audit_after_dispatch",
                rows=[
                    {
                        "action": row.get("action"),
                        "status": row.get("status"),
                        "code": row.get("code"),
                        "item_id": row.get("item_id"),
                        "via": row.get("via"),
                    }
                    for row in relay.audit_tail(12)
                ],
            )
            summary["steps"].append(
                step(
                    "the_home_answered",
                    task_id=task_id,
                    state=record.state,
                    result=record.result_text,
                    phone_received=bool(result_frame),
                    phone_item_id=(result_frame or {}).get("item_id"),
                    phone_frames=[
                        {"kind": f.get("kind"), "item_id": f.get("item_id"), "enc": f.get("enc")}
                        for f in phone_frames
                    ],
                    phone_errors=phone_errors,
                    item_deliveries=[
                        {"channel": d.get("channel"), "status": d.get("status"), "reason": str(d.get("reason"))[:80]}
                        for d in (home.manager.inbox.get(task_item_id(task_id)).deliveries or [])
                    ],
                )
            )
            assert record.result_text == DEFAULT_REPLY, record.result_text
            assert result_frame is not None, f"the phone never received the result: {phone_errors}"
            assert str(result_frame.get("item_id")) == task_item_id(task_id), result_frame

            # -- negative: an unpaired device cannot dispatch ----------------------------------
            stranger = EdgeKeyRing(identity_ikm=b"z" * 32, window_seconds=96 * 3600.0)
            stranger_task = new_task_id()
            stranger_frame = seal_content_frame(
                {
                    "kind": "answer",
                    "device_id": "not-a-device",
                    "device_token": "not-a-token",
                    "item_id": task_item_id(stranger_task),
                    "resolution": encode_task_payload(
                        task_id=stranger_task, text="不该被执行的一句话"
                    ),
                    "revision": 1,
                },
                {
                    "provider": "mobile",
                    "device_id": "not-a-device",
                    "device_token": "not-a-token",
                    "item_id": task_item_id(stranger_task),
                    "revision": 1,
                },
                party=EdgeParty(
                    signer_id="stranger",
                    identity_ikm=stranger.identity_private_ikm(),
                    dh_ikm=stranger.primary.ikm,
                    epoch=stranger.primary.epoch,
                    epoch_until=int(stranger.now() + stranger.window_seconds),
                ),
                recipient_public=b64u(desktop_dh),
                direction=DIRECTION_TO_DESKTOP,
            )
            await phone_ws.send(json.dumps(stranger_frame, sort_keys=True))
            await asyncio.sleep(1.0)
            refused_notices = [f for f in phone_frames if f.get("kind") == "notice"]
            summary["steps"].append(
                step(
                    "an_unpaired_device_is_refused",
                    task_created=home.manager.tasks.get(stranger_task) is not None,
                    notices=[n.get("notice", {}).get("code") for n in refused_notices],
                )
            )
            assert home.manager.tasks.get(stranger_task) is None
            pump.cancel()

        # -- negative: a revoked device cannot dispatch ------------------------------------------
        home.manager.devices.revoke(device_id, reason="阶段 9 验收：撤销后不得派活")
        revoked_task = new_task_id()
        revoked_result = await home.manager.accept_mobile_frame(
            {
                "provider": "mobile",
                "kind": "answer",
                "device_id": device_id,
                "device_token": access_token,
                "item_id": task_item_id(revoked_task),
                "resolution": encode_task_payload(task_id=revoked_task, text="撤销后不该派出的活"),
                "revision": 1,
            }
        )
        summary["steps"].append(
            step(
                "a_revoked_device_is_refused",
                code=revoked_result.get("code"),
                task_created=home.manager.tasks.get(revoked_task) is not None,
            )
        )
        assert revoked_result.get("ok") is False
        assert revoked_result.get("code") == "device_revoked"
        assert home.manager.tasks.get(revoked_task) is None

        # -- the relay never held the sentence ----------------------------------------------------
        disk = relay.disk_text() + relay.drain()
        summary["steps"].append(
            step(
                "the_relay_never_held_the_sentence",
                sentence_hits=disk.count(SENTENCE),
                canary_hits=disk.count("不该被执行的一句话"),
            )
        )
        assert SENTENCE not in disk
        assert "不该被执行的一句话" not in disk

        summary["ok"] = True
        summary["result"] = {
            "task_id": task_id,
            "state": record.state,
            "result": record.result_text,
            "phone_item_id": task_item_id(task_id),
        }
        summary["desktop_processes"] = 0
        summary["state_dir"] = str(state)
        return summary
    finally:
        if home is not None:
            await home.__aexit__()
        relay.stop()
        stub.stop()


def b64u(value: str) -> bytes:
    from coworker.edge.wire import b64u_decode

    return b64u_decode(value)


async def recv_kinds(ws, *, timeout: float) -> list[dict]:
    return await recv_frames(ws, timeout=timeout)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="阶段 9 headless + dispatch acceptance driver")
    parser.add_argument(
        "--relay-checkout",
        type=Path,
        default=DEFAULT_RELAY_CHECKOUT,
        help="the relay repository to start (default: the sibling checkout)",
    )
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)
    if not (args.relay_checkout / "kdnawork_relay").is_dir():
        print(f"relay checkout not found at {args.relay_checkout}", file=sys.stderr)
        return 2
    summary = asyncio.run(run(args))
    print(json.dumps({"summary": summary}, ensure_ascii=False, indent=2), flush=True)
    if args.json_out:
        args.json_out.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
