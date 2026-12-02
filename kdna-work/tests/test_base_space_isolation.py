"""Base-space isolation: `COWORKER_STATE_DIR` must move the WHOLE base space, not just `state/`.

Defect (found 2026-09-19 during the 7-day soak): a second instance started with
`COWORKER_STATE_DIR=~/.kdnawork-soak/state` still created its routines' workspaces in the
SHARED `~/.kdnawork/sessions/__task__…`, because `SessionManager` hardcoded `BASE_SPACE` /
`DEFAULT_SCRATCH_BASE` as literals. Phase 1's single-owner guard therefore only covered
`state/`, and two instances could write into one session tree.

These tests pin, in order:

1. an explicit state dir keeps every base-space write (sessions + automation workspaces)
   inside that state dir — proved against a throwaway `$HOME`, so a write to the developer's
   real `~/.kdnawork` would fail the test rather than hide;
2. without the override the paths are byte-identical to the pre-change defaults;
3. the base space sits inside the single-owner lock's reach, exercised with two REAL server
   processes: the second one is refused and writes nothing.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from coworker.server.app import create_app
from coworker.server.manager import SessionManager
from coworker.state_owner import LOCK_FILENAME, lock_path

KDNA_WORK_ROOT = Path(__file__).resolve().parent.parent


def _isolated_home(tmp_path: Path, monkeypatch) -> Path:
    """A throwaway `$HOME`, so `~/.kdnawork` here is never the developer's real base space."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def _child_env(state: Path, home: Path, *, token: str) -> dict[str, str]:
    """Hermetic environment for a real server process (no ambient state, keys or proxies)."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COWORKER_", "OPENAI_", "ANTHROPIC_", "KDNWORK_"))
        and key.lower() not in {"http_proxy", "https_proxy", "all_proxy"}
    }
    env.update(
        {
            "HOME": str(home),
            "COWORKER_STATE_DIR": str(state),
            "COWORKER_API_TOKEN": token,
            # file-backed login-wall vault: never the machine Keychain
            "KDNWORK_WALL_VAULT": "file",
            "KDNWORK_WALL_VAULT_FILE": str(home / "wall-session.json"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join(
                [str(KDNA_WORK_ROOT), env.get("PYTHONPATH", "")]
            ).rstrip(os.pathsep),
        }
    )
    return env


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(proc: subprocess.Popen, port: int, token: str, *, timeout: float = 60.0) -> None:
    import urllib.error
    import urllib.request

    deadline = time.time() + timeout
    last = "no attempt"
    while time.time() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"server exited early (code {proc.returncode})")
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/health",
                headers={"x-kdna-work-token": token},
            )
            with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310 - loopback
                if json.loads(response.read()).get("status") == "ok":
                    return
                last = "unexpected health body"
        except (urllib.error.URLError, OSError, ValueError) as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(0.25)
    raise AssertionError(f"server on port {port} never became healthy ({last})")


def test_explicit_state_dir_keeps_base_space_and_sessions_inside_state(tmp_path, monkeypatch):
    """The soak scenario: an isolated instance must not write the shared `~/.kdnawork`."""
    home = _isolated_home(tmp_path, monkeypatch)
    state = home / ".kdnawork-soak" / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))

    manager = SessionManager(data_dir=state)
    client = TestClient(create_app(manager))

    settings = client.get("/v1/settings").json()
    assert settings["base_space"] == str(state), settings["base_space"]
    assert settings["scratch_base"] == str(state / "sessions"), settings["scratch_base"]
    # the owner lock that already guards `state/` therefore also guards the base space
    assert lock_path(state).is_relative_to(Path(settings["base_space"])), lock_path(state)

    # 1. the GUI's "new automation" path — the exact writer the soak run caught
    created = client.post(
        "/v1/automations",
        json={"title": "soak", "instructions": "noop", "cron": "0 3 * * *"},
    ).json()
    assert created["ok"] is True, created
    task = created["task"]
    task_workspace = Path(task["workspace"])
    assert task_workspace == (state / "sessions" / f"__task__{task['id']}").resolve()
    assert task_workspace.is_dir()

    # 2. a conversation's auto-provisioned scratch dir (no folder picked yet)
    assert manager.get_engine("sess-soak", agent="cowork") is not None
    assert (state / "sessions" / "sess-soak").is_dir()

    # 3. nothing anywhere near the shared base space, and no shared session tree
    assert not (home / ".kdnawork").exists()
    assert not (home / ".kdnawork" / "sessions").exists()


def test_default_paths_are_byte_identical_without_state_override(tmp_path, monkeypatch):
    """No `COWORKER_STATE_DIR` → the pre-change paths, verbatim, with no new indirection."""
    from coworker.secrets import base_space_text, scratch_base_text, state_dir

    home = _isolated_home(tmp_path, monkeypatch)
    monkeypatch.delenv("COWORKER_STATE_DIR", raising=False)

    assert base_space_text() == "~/.kdnawork"
    assert scratch_base_text() == "~/.kdnawork/sessions"
    assert state_dir() == home / ".kdnawork" / "state"

    manager = SessionManager(data_dir=state_dir())
    settings = manager.get_settings()
    assert settings["base_space"] == "~/.kdnawork"
    assert settings["scratch_base"] == "~/.kdnawork/sessions"
    assert manager.scratch_base() == home / ".kdnawork" / "sessions"
    # default mode: `state/` lives INSIDE the base space, so the lock still covers it
    assert lock_path().parent == home / ".kdnawork" / "state"
    assert lock_path().is_relative_to(home / ".kdnawork")

    # the default session tree is unchanged, byte for byte, in the same place as before
    assert manager.get_engine("sess-default", agent="cowork") is not None
    assert (home / ".kdnawork" / "sessions" / "sess-default").is_dir()


def test_second_instance_with_same_base_space_is_refused_and_writes_nothing(tmp_path):
    """Two REAL instances that would share one base space share one state dir → one owner.

    Instance A owns the isolated state and creates a routine workspace inside it. Instance B
    (same `COWORKER_STATE_DIR`, i.e. the same base space) is refused by the existing
    `state_owner` lock with exit 3 and never creates a session tree — neither in the shared
    `~/.kdnawork` (which must not exist at all on this throwaway HOME) nor in the state dir.
    """
    home = tmp_path / "home"
    home.mkdir()
    state = home / ".kdnawork-soak" / "state"
    owner_port, second_port = _free_port(), _free_port()

    owner = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "coworker.server.run",
            "--standalone",
            "--host",
            "127.0.0.1",
            "--port",
            str(owner_port),
        ],
        cwd=str(KDNA_WORK_ROOT),
        env=_child_env(state, home, token="owner-token"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        try:
            _wait_health(owner, owner_port, "owner-token")
        except AssertionError as exc:
            out, err = owner.communicate(timeout=30)
            raise AssertionError(f"{exc}\nstdout: {out}\nstderr: {err}") from None

        # A creates a routine with no chosen folder → its workspace is provisioned by the owner
        created = subprocess.run(
            [
                sys.executable,
                "-c",
                "import json,sys,urllib.request;"
                "req=urllib.request.Request('http://127.0.0.1:%d/v1/automations',"
                "data=json.dumps({'title':'soak','instructions':'noop','cron':'0 3 * * *'}).encode(),"
                "headers={'Content-Type':'application/json','x-kdna-work-token':'owner-token'});"
                "print(urllib.request.urlopen(req,timeout=20).read().decode())" % owner_port,
            ],
            cwd=str(KDNA_WORK_ROOT),
            env=_child_env(state, home, token="owner-token"),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert created.returncode == 0, (created.stdout, created.stderr)
        task = json.loads(created.stdout)["task"]
        assert Path(task["workspace"]).is_relative_to((state / "sessions").resolve()), task[
            "workspace"
        ]

        owner_lock = json.loads((state / LOCK_FILENAME).read_text(encoding="utf-8"))
        assert owner_lock["pid"] == owner.pid

        second = subprocess.run(
            [
                sys.executable,
                "-m",
                "coworker.server.run",
                "--standalone",
                "--host",
                "127.0.0.1",
                "--port",
                str(second_port),
            ],
            cwd=str(KDNA_WORK_ROOT),
            env=_child_env(state, home, token="second-token"),
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert second.returncode == 3, (second.returncode, second.stdout, second.stderr)
        assert "already owned by" in second.stderr and f"pid {owner.pid}" in second.stderr
        assert json.loads((state / LOCK_FILENAME).read_text())["pid"] == owner.pid

        # the refused instance created no session tree of its own anywhere
        assert sorted(path.name for path in (state / "sessions").iterdir()) == [
            f"__task__{task['id']}"
        ]
        assert not (home / ".kdnawork").exists()
    finally:
        owner.terminate()
        try:
            owner.wait(timeout=20)
        except subprocess.TimeoutExpired:
            owner.kill()
            owner.wait(timeout=20)


def test_isolation_helper_is_reported_in_settings(tmp_path, monkeypatch):
    """The GUI's Space row reads the same derived base space (never a hardcoded literal)."""
    home = _isolated_home(tmp_path, monkeypatch)
    state = home / "one-off-state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    manager = SessionManager(data_dir=state)
    assert manager.get_settings()["base_space"] == str(state)
    assert manager.base_space() == str(state)
    assert manager.default_scratch_base() == str(state / "sessions")
