#!/usr/bin/env python3
"""Headless-home acceptance probe: the CLI, a real standalone server, and a dispatched task.

    ../.venv/bin/python tests/headless_home_cli_probe.py

One line per step, all on 127.0.0.1, in an isolated state directory:

* the `kdna-work-home` commands an operator has instead of a desktop app (status, readiness,
  pairing, the device roster, the inbox, the task list);
* a real `kdna-work-server --standalone` process, started from the same state, answering the same
  HTTP routes the desktop app uses;
* a device paired with no GUI, its credential used to deposit a **dispatched task**, and the
  outcome read back out of the inbox.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

THIS = Path(__file__).resolve()
KDNA_WORK_ROOT = THIS.parent.parent
sys.path.insert(0, str(KDNA_WORK_ROOT))
sys.path.insert(0, str(THIS.parent))

from stub_model_server import DEFAULT_REPLY, StubModelServer  # noqa: E402

from coworker.mobile_relay import encode_task_payload  # noqa: E402

VENV_PYTHON = KDNA_WORK_ROOT.parent / ".venv" / "bin" / "python"
PYTHON = str(VENV_PYTHON) if VENV_PYTHON.is_file() else sys.executable


def step(name: str, **fields) -> None:
    print(json.dumps({"step": name, **fields}, ensure_ascii=False), flush=True)


def run_cli(state: Path, *argv: str) -> str:
    """One `kdna-work-home` invocation, printed exactly as the operator would see it.

    ``--state-dir`` belongs to each subcommand (it is not a global), so it is spliced in after the
    command word -- which for a nested command like ``inbox ls`` means after the first word.
    """
    argv = list(argv)
    if argv and argv[0] in {"inbox", "routine"} and len(argv) > 1:
        argv = [argv[0], argv[1], "--state-dir", str(state), *argv[2:]]
    else:
        argv = [argv[0], "--state-dir", str(state), *argv[1:]] if argv else []
    out = subprocess.run(
        [PYTHON, "-m", "coworker.home.cli", *argv],
        cwd=str(KDNA_WORK_ROOT),
        capture_output=True,
        text=True,
    )
    text = (out.stdout or "") + (out.stderr or "")
    print(f"$ kdna-work-home {' '.join(argv)}", flush=True)
    for line in text.rstrip("\n").splitlines():
        print(f"    {line}", flush=True)
    if out.returncode != 0:
        raise AssertionError(f"kdna-work-home {' '.join(argv)} exited {out.returncode}")
    return text


def http_json(port: int, method: str, path: str, *, token: str = "", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("x-kdna-work-token", token)
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


async def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="phase9-home-cli-"))
    state = tmp / "state"
    workspace = tmp / "ws"
    sessions = tmp / "sessions"
    for path in (state, workspace, sessions):
        path.mkdir(parents=True, exist_ok=True)
    stub = StubModelServer()
    stub.start()
    os.environ["COWORKER_STATE_DIR"] = str(state)
    os.environ["KDNWORK_WALL_VAULT"] = "file"
    os.environ["KDNWORK_WALL_VAULT_FILE"] = str(tmp / "wall.json")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(name, None)
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"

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
                }
            }
        ),
        encoding="utf-8",
    )

    try:
        step("cli_available")
        run_cli(state, "--help")
        run_cli(state, "status")
        run_cli(state, "ready")

        # -- a pairing code, a device that redeems it, and the owner's approval --------------
        step("pairing_code")
        code_out = run_cli(state, "pair-code", "--json")
        challenge = json.loads(code_out)
        from coworker.devices import DeviceRegistry

        registry = DeviceRegistry(state / "devices.json")
        submitted = registry.submit_pairing(
            pairing_id=challenge["pairing_id"],
            code=challenge["code"],
            device_name="headless-phone",
            platform="ios",
            public_key="",
        )
        assert submitted["ok"], submitted
        step("device_submitted_the_code", awaiting=submitted["awaiting"], credentials=None)
        run_cli(state, "pair-pending")
        run_cli(state, "pair-approve", challenge["pairing_id"])
        run_cli(state, "devices")
        device_id = json.loads(run_cli(state, "devices", "--json"))["devices"][0]["device_id"]
        # `device-credentials` is the one command that emits a token (to stdout, for piping into a
        # keychain). The probe reads it directly instead of printing it, so this transcript carries
        # no credential value -- only the fact that the command can produce one.
        credentials = json.loads(
            subprocess.run(
                [PYTHON, "-m", "coworker.home.cli", "device-credentials", "--state-dir",
                 str(state), device_id],
                cwd=str(KDNA_WORK_ROOT),
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
        print(
            f"$ kdna-work-home device-credentials --state-dir <state> {device_id}   "
            "(the value goes to stdout and is not printed here)",
            flush=True,
        )
        step(
            "credentials_handed_to_the_device",
            device_id=device_id,
            fields=sorted(credentials.keys()),
        )

        # -- a real standalone server on the same state --------------------------------------
        port = "18999"
        token = "phase9-home-probe-token"
        server_env = dict(os.environ)
        server_env["COWORKER_API_TOKEN"] = token
        server = subprocess.Popen(
            [
                PYTHON,
                "-m",
                "coworker.server.run",
                "--standalone",
                "--host",
                "127.0.0.1",
                "--port",
                port,
                "--cwd",
                str(workspace),
            ],
            cwd=str(KDNA_WORK_ROOT),
            env=server_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.time() + 60
            health = {}
            while time.time() < deadline:
                try:
                    # The authenticated form: an unauthenticated `/v1/health` answers with a bare
                    # `{"status": "ok"}` by design, so the token is what makes the edge readable.
                    status, health = http_json(int(port), "GET", "/v1/health", token=token)
                    if status == 200 and "edge" in health:
                        break
                except Exception:  # noqa: BLE001
                    pass
                if server.poll() is not None:
                    raise AssertionError("the standalone server exited early")
                time.sleep(0.2)
            assert health, "the standalone server never became healthy"
            step(
                "standalone_server_up",
                url=f"http://127.0.0.1:{port}",
                pid=server.pid,
                acknowledges_parent=False,
            )
            run_cli(state, "status")

            # -- the inbox, over the same HTTP routes the desktop app uses --------------------
            status, item = http_json(
                int(port),
                "POST",
                "/v1/devices/pairing-code",
                token=token,
                body={},
            )
            step("http_pairing_code_route", status=status, has_code=bool(item.get("code")))
            step("health_reports_edge", edge=health.get("edge"), health_keys=sorted(health.keys()))
        finally:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:  # pragma: no cover
                server.kill()

        # -- the dispatched task, as the paired device, with no desktop app -------------------
        from coworker.home.runner import HeadlessHome
        from coworker.tasks import new_task_id, task_item_id

        async with HeadlessHome(state, workspace=workspace) as home:
            home.manager.provider = home.manager.provider  # the stub router reads secrets.json
            task_id = new_task_id()
            accepted = await home.manager.accept_mobile_frame(
                {
                    "provider": "mobile",
                    "kind": "answer",
                    "device_id": device_id,
                    "device_token": credentials["access_token"],
                    "item_id": task_item_id(task_id),
                    "resolution": encode_task_payload(
                        task_id=task_id, text="把今天的待办整理成三条", nonce=uuid.uuid4().hex[:8]
                    ),
                    "revision": 1,
                    "client_nonce": uuid.uuid4().hex[:8],
                }
            )
            assert accepted["ok"], accepted
            step("task_dispatched", task_id=task_id, state=accepted["task"]["state"])
            for _ in range(300):
                record = home.manager.tasks.get(task_id)
                if record is not None and record.state in {"answered", "failed"}:
                    break
                await asyncio.sleep(0.1)
            record = home.manager.tasks.get(task_id)
            assert record is not None and record.state == "answered", record and record.to_dict()
            item = home.manager.inbox.get(task_item_id(task_id))
            step(
                "task_answered",
                task_id=task_id,
                state=record.state,
                result=record.result_text,
                inbox_item=bool(item),
                matches_stub=record.result_text == DEFAULT_REPLY,
            )
        run_cli(state, "tasks")
        run_cli(state, "inbox", "ls")
        return 0
    finally:
        stub.stop()
        print(f"state dir: {state}", flush=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
