"""Two-owner hazard check — the red/green probe for the single-owner invariant.

Deliberately written so the *same* script runs against the pre-change checkout and the changed
one:

* it starts two servers on one state directory with the plain command line both revisions
  accept (`python -m coworker.server.run --host … --port …`),
* the second one carries the desktop shell's own contract
  (`COWORKER_EXIT_WITH_PARENT=1` + `COWORKER_PARENT_PID`), so on the changed revision it is
  expected to become an attach client rather than a second owner,
* it then answers **the same Inbox item twice**, once through each port, and reports what the
  two processes accepted and what ended up on disk.

Before the change both answers are accepted (`ok: true`) and the second write wins — the
cross-process "first responder wins" guarantee is silently false. After the change exactly one
answer is accepted and the stored resolution is the first one.

    python tests/two_owner_hazard.py [--json-out FILE]

Exit status is 0 in both worlds (this is a probe): read `single_owner_invariant` in the output.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ITEM_ID = "hazard-item-1"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def post(url: str, token: str, payload: dict, *, timeout: float = 15.0) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json", "x-kdna-work-token": token},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def wait_health(port: int, proc: subprocess.Popen, *, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=2) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.25)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tests/two_owner_hazard.py")
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--keep-running", action="store_true")
    args = parser.parse_args(argv)

    checkout_root = Path(__file__).resolve().parent.parent
    tmp = Path(tempfile.mkdtemp(prefix="kdna-two-owner-"))
    state = tmp / "state"
    workspace = tmp / "ws"
    state.mkdir(parents=True)
    workspace.mkdir(parents=True)
    (state / "inbox.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "id": ITEM_ID,
                        "session_id": "hazard-session",
                        "kind": "approval",
                        "title": "Run a command?",
                        "state": "pending",
                        "visibility": "inbox",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def env_for(token: str, *, gui: bool) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("COWORKER_", "OPENAI_", "ANTHROPIC_"))
        }
        env.update(
            {
                "COWORKER_STATE_DIR": str(state),
                "COWORKER_API_TOKEN": token,
                "KDNWORK_WALL_VAULT": "file",
                "KDNWORK_WALL_VAULT_FILE": str(tmp / "wall.json"),
                "PYTHONPATH": str(checkout_root),
            }
        )
        if gui:
            env["COWORKER_EXIT_WITH_PARENT"] = "1"
            env["COWORKER_PARENT_PID"] = str(os.getpid())
        return env

    def spawn(port: int, token: str, name: str, *, gui: bool) -> tuple[subprocess.Popen, Path]:
        log = tmp / f"{name}.log"
        handle = log.open("wb")
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "coworker.server.run",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--cwd",
                str(workspace),
            ],
            cwd=str(checkout_root),
            env=env_for(token, gui=gui),
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
        return proc, log

    port_a, port_b = free_port(), free_port()
    first, log_a = spawn(port_a, "token-a", "server-a", gui=False)
    verdict: dict = {"state_dir": str(state), "ports": {"a": port_a, "b": port_b}}
    second = None
    try:
        verdict["first_healthy"] = wait_health(port_a, first)
        second, log_b = spawn(port_b, "token-b", "server-b", gui=True)
        verdict["second_healthy"] = wait_health(port_b, second)
        verdict["second_alive"] = second.poll() is None
        if verdict["first_healthy"] and verdict["second_healthy"]:
            verdict["resolve_via_a"] = post(
                f"http://127.0.0.1:{port_a}/v1/inbox/{ITEM_ID}/resolve",
                "token-a",
                {"resolution": "allow"},
            )
            verdict["resolve_via_b"] = post(
                f"http://127.0.0.1:{port_b}/v1/inbox/{ITEM_ID}/resolve",
                "token-b",
                {"resolution": "deny"},
            )
            stored = json.loads((state / "inbox.json").read_text(encoding="utf-8"))["items"][0]
            verdict["stored"] = {"state": stored.get("state"), "resolution": stored.get("resolution")}
            verdict["both_answers_accepted"] = bool(
                verdict["resolve_via_a"].get("ok") and verdict["resolve_via_b"].get("ok")
            )
            verdict["single_owner_invariant"] = not verdict["both_answers_accepted"]
        else:
            verdict["single_owner_invariant"] = None
        verdict["second_process_log"] = log_b.read_text(encoding="utf-8", errors="replace")[-2000:]
        verdict["first_process_log"] = log_a.read_text(encoding="utf-8", errors="replace")[-2000:]
        if second is not None:
            verdict["second_exit_code"] = second.poll()
    finally:
        if args.keep_running:
            print("(processes left running for inspection:)", first.pid, second.pid if second else None)
        for proc in (second, first):
            if proc is not None and proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
        verdict["first_exit_code"] = first.poll()
    print(json.dumps(verdict, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(verdict, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
