"""Phase 1 (managed / standalone server): single-owner, attach, headless scheduled runs.

These run the **real** server as a subprocess (uvicorn + the real manager), with:

* an isolated `COWORKER_STATE_DIR` (never the developer's `~/.kdnawork/state`),
* an isolated scratch base (prefs `scratch_base`) so no `~/.kdnawork/sessions` write happens,
* a file-backed login-wall vault (never the machine Keychain),
* a deterministic offline OpenAI-compatible stub (`tests/stub_model_server.py`) so a scheduled
  run really completes without a credential or a network call.

What is proven here (evidence doc: PHASE1_DAEMON_20260918.md):

1. a standalone server owns the state, publishes `service.json`, and runs a due automation
   with no desktop app anywhere in the picture;
2. a second standalone server is **refused** (exit 3, message naming the owner);
3. a desktop-shell sidecar (GUI contract unchanged) **attaches** to the running owner and
   serves the same data without opening the state;
4. `kill -9` on the owner leaves a stale lock that the next server reclaims, with data intact
   and duplicate delivery still refused.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stub_model_server import DEFAULT_REPLY, StubModelServer  # noqa: E402

KDNA_WORK_ROOT = Path(__file__).resolve().parent.parent
STUB_MODEL_ID = "openai:stub-model"
STARTUP_TIMEOUT = 60.0
RUN_TIMEOUT = 90.0


# -- helpers ----------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _child_env(state: Path, token: str, tmp_path: Path, **extra: str) -> dict[str, str]:
    """A hermetic environment: no ambient provider credentials, no real keychain, no proxy."""
    drop_prefixes = (
        "COWORKER_",
        "OPENAI_",
        "ANTHROPIC_",
        "GEMINI_",
        "GOOGLE_",
        "AWS_",
        "DEEPSEEK_",
        "KIMI_",
        "MINIMAX_",
        "QWEN_",
        "XAI_",
        "MISTRAL_",
        "GROQ_",
        "VERTEX_",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(drop_prefixes)
        and key.lower() not in {"http_proxy", "https_proxy", "all_proxy"}
    }
    env.update(
        {
            "COWORKER_STATE_DIR": str(state),
            "COWORKER_API_TOKEN": token,
            "KDNWORK_WALL_VAULT": "file",
            "KDNWORK_WALL_VAULT_FILE": str(tmp_path / "wall-session.json"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join(
                [str(KDNA_WORK_ROOT), env.get("PYTHONPATH", "")]
            ).rstrip(os.pathsep),
        }
    )
    env.update(extra)
    return env


def _write_state(state: Path, tmp_path: Path, *, stub_url: str) -> None:
    state.mkdir(parents=True, exist_ok=True)
    (state / "prefs.json").write_text(
        json.dumps(
            {
                "default_model": STUB_MODEL_ID,
                # keep every scratch dir out of the developer's real ~/.kdnawork/sessions
                "scratch_base": str(tmp_path / "sessions"),
                "onboarding": {"completed": True},
            }
        ),
        encoding="utf-8",
    )
    (state / "secrets.json").write_text(
        json.dumps({"provider:openai": {"type": "api_key", "api_key": "stub-key", "base_url": stub_url}}),
        encoding="utf-8",
    )


def _seed_due_task(state: Path, workspace: Path, *, title: str = "stub routine") -> str:
    """A cron task whose `next_run` already passed — i.e. it came due while nothing ran.

    `next_run` is the persisted due time the scheduler reads, so this is exactly the
    run-once-catch-up case the managed service must handle on startup.
    """
    from coworker.automation import Schedule, ScheduledTask, TaskStore

    workspace.mkdir(parents=True, exist_ok=True)
    store = TaskStore(state / "automation.db")
    task = ScheduledTask(
        title=title,
        instructions="Say hello, then stop.",
        schedule=Schedule(kind="cron", cron="* * * * *", timezone="local"),
        workspace=str(workspace),
        notify_on_completion=False,
    )
    store.save(task)
    store.close()
    conn = sqlite3.connect(state / "automation.db")
    try:
        conn.execute(
            "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (time.time() - 30, task.id)
        )
        conn.commit()
    finally:
        conn.close()
    return task.id


class ServerProcess:
    """A real `coworker.server.run` subprocess with its logs captured for the evidence trail."""

    def __init__(self, argv: list[str], env: dict[str, str], log: Path) -> None:
        self.log_path = log
        self._handle = log.open("wb")
        self.proc = subprocess.Popen(
            argv, cwd=str(KDNA_WORK_ROOT), env=env, stdout=self._handle, stderr=subprocess.STDOUT
        )

    @property
    def pid(self) -> int:
        return int(self.proc.pid)

    def log_text(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def stop(self, *, sig: int = signal.SIGTERM, timeout: float = 15.0) -> int:
        if self.proc.poll() is None:
            try:
                os.kill(self.proc.pid, sig)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=timeout)
        try:
            self._handle.close()
        except OSError:
            pass
        return int(self.proc.returncode or 0)


def _start_server(
    state: Path,
    tmp_path: Path,
    *,
    port: int,
    token: str,
    name: str,
    standalone: bool,
    workspace: Path | None = None,
    gui_parent: bool = False,
    extra_env: dict[str, str] | None = None,
) -> ServerProcess:
    argv = [sys.executable, "-m", "coworker.server.run", "--host", "127.0.0.1", "--port", str(port)]
    if standalone:
        argv.append("--standalone")
    if workspace is not None:
        argv += ["--cwd", str(workspace)]
    env_extra: dict[str, str] = dict(extra_env or {})
    if gui_parent:
        # Exactly the contract the desktop shell uses (src-tauri/src/lib.rs).
        env_extra.update(
            {"COWORKER_EXIT_WITH_PARENT": "1", "COWORKER_PARENT_PID": str(os.getpid())}
        )
    return ServerProcess(
        argv,
        _child_env(state, token, tmp_path, **env_extra),
        tmp_path / f"{name}.log",
    )


def _client(token: str) -> httpx.Client:
    return httpx.Client(headers={"x-kdna-work-token": token}, timeout=15.0)


def _wait_health(server: ServerProcess, port: int, token: str, *, timeout: float = STARTUP_TIMEOUT) -> dict:
    deadline = time.time() + timeout
    last = "no attempt"
    while time.time() < deadline:
        if server.proc.poll() is not None:
            raise AssertionError(
                f"server exited early (code {server.proc.returncode})\n{server.log_text()}"
            )
        try:
            with _client(token) as client:
                response = client.get(f"http://127.0.0.1:{port}/v1/health")
            if response.status_code == 200 and response.json().get("status") == "ok":
                return response.json()
            last = f"HTTP {response.status_code}"
        except Exception as exc:  # noqa: BLE001 - surfaced in the assertion below
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(0.25)
    raise AssertionError(f"server on port {port} never became healthy ({last})\n{server.log_text()}")


def _wait_for_run(port: int, token: str, task_id: str, *, timeout: float = RUN_TIMEOUT) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    with _client(token) as client:
        while time.time() < deadline:
            body = client.get(f"http://127.0.0.1:{port}/v1/automations/{task_id}").json()
            last = body
            runs = body.get("runs") or []
            if runs and runs[0].get("status") in {"ok", "error", "skipped"}:
                return runs[0]
            time.sleep(0.4)
    raise AssertionError(f"no finished run for {task_id} within {timeout}s; last={json.dumps(last)[:2000]}")


def _snapshot(path: Path) -> tuple[bool, bytes]:
    if not path.exists():
        return False, b""
    return True, path.read_bytes()


# -- state witnesses --------------------------------------------------------------
#
# `owner.lock` is NOT byte-stable while the owner is alive: `coworker/state_owner.py` starts a
# heartbeat thread (`start_heartbeat()` -> `refresh()` -> `_write_record`) that rewrites the
# file every `HEARTBEAT_SECONDS` (5.0s) with a fresh `heartbeat_at`. Only that stamp moves;
# every other field is the ownership identity (`pid`, `lock_id` = the lock generation, the
# process-start identity, mode, …).
#
# The invariant the attach case below asserts is "the attach client did not take ownership and
# did not write the state". So `owner.lock` is compared by *identity* — every field except the
# heartbeat stamp, which the owner refreshes itself — and every other state file is compared
# byte-for-byte. A raw byte comparison of `owner.lock` measures the heartbeat *scheduler*
# instead: this case went red on CI (`AssertionError: attach client changed owner.lock`) purely
# because the attach window happened to cross one beat, while it passed locally. Excluding the
# heartbeat stamp keeps the check strictly stronger than "pid unchanged": re-acquiring the same
# pid under a new lock generation is still caught, as is any write to any other state file.
#
# The attach window below additionally *freezes* the owner's heartbeat through the documented
# test seam `COWORKER_OWNER_HEARTBEAT_SECONDS` (see `coworker/state_owner.py`): a controllable
# clock, not a shorter window. That makes the byte comparison exact as well. The identity
# comparison is the assertion that stays correct if the freeze is ever removed, and
# `test_attach_witness_tolerates_a_heartbeat_but_catches_a_real_mutation` pins both halves.
_HEARTBEAT_ONLY_FIELDS = ("heartbeat_at",)
FROZEN_HEARTBEAT_SECONDS = "600"  # the attach window is seconds long; 600s freezes the beat


def _owner_identity(path: Path, *, attempts: int = 50, delay: float = 0.02) -> dict:
    """The owner record minus the heartbeat stamp (see the note above)."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:  # the rewrite is ftruncate-then-write, not atomic
            last = exc
            if attempt == attempts - 1:
                break
            time.sleep(delay)
            continue
        assert isinstance(record, dict), f"{path.name} is not an owner record: {record!r}"
        return {key: value for key, value in record.items() if key not in _HEARTBEAT_ONLY_FIELDS}
    raise AssertionError(f"{path.name} never held a complete owner record: {last}")


def _state_witness(path: Path) -> tuple[str, object]:
    """What "the attach client changed this file" means for one state file."""
    if path.name == "owner.lock":
        try:
            return ("owner-identity", _owner_identity(path))
        except FileNotFoundError:
            return ("missing", None)
    if not path.exists():
        return ("missing", None)
    return ("bytes", path.read_bytes())


def _state_touched_by_attach(before: dict[str, tuple[str, object]], state: Path) -> list[str]:
    """Names of state files whose witness moved — empty means "the attach client wrote nothing"."""
    return [name for name, witness in before.items() if _state_witness(state / name) != witness]


# -- tests ------------------------------------------------------------------------


def test_standalone_is_single_owner_runs_task_and_serves_gui_attach(tmp_path):
    state = tmp_path / "state"
    workspace = tmp_path / "ws"
    stub = StubModelServer()
    stub_port = stub.start()
    owner = attach = None
    try:
        _write_state(state, tmp_path, stub_url=stub.base_url)
        task_id = _seed_due_task(state, workspace)

        owner_port = _free_port()
        owner = _start_server(
            state,
            tmp_path,
            port=owner_port,
            token="owner-token",
            name="owner",
            standalone=True,
            workspace=workspace,
            # Freeze the owner's heartbeat for this test (controllable clock; see the note on
            # `_state_witness`). Without it the byte comparison below would depend on whether
            # the attach window happens to cross one beat — the CI red of 2026-09-19.
            extra_env={"COWORKER_OWNER_HEARTBEAT_SECONDS": FROZEN_HEARTBEAT_SECONDS},
        )
        health = _wait_health(owner, owner_port, "owner-token")
        assert health["model"] == STUB_MODEL_ID, health

        discovery = json.loads((state / "service.json").read_text(encoding="utf-8"))
        assert discovery["pid"] == owner.pid
        assert discovery["mode"] == "standalone" and discovery["standalone"] is True
        assert discovery["port"] == owner_port
        assert oct((state / "service.json").stat().st_mode)[-3:] == "600"

        # 1. the scheduled task runs with no GUI involved, via startup catch-up
        run = _wait_for_run(owner_port, "owner-token", task_id)
        assert run["status"] == "ok", run
        assert run["trigger"] == "catchup", run
        assert DEFAULT_REPLY in (run["result_text"] or ""), run
        assert stub.requests, "the stub model was never called"

        # 2. a second standalone server is refused, with a message naming the owner
        second = subprocess.run(
            [
                sys.executable,
                "-m",
                "coworker.server.run",
                "--standalone",
                "--port",
                str(_free_port()),
            ],
            cwd=str(KDNA_WORK_ROOT),
            env=_child_env(state, "second-token", tmp_path),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert second.returncode == 3, (second.returncode, second.stdout, second.stderr)
        assert f"pid {owner.pid}" in second.stderr, second.stderr
        assert "already owned by" in second.stderr, second.stderr
        assert json.loads((state / "owner.lock").read_text())["pid"] == owner.pid
        # 第 38 回合：**拒绝就只是拒绝**——我们**不去杀**占着锁的那个进程（它是别人的/别的实例）。
        assert owner.proc.poll() is None, "被拒的那一次不许动占用者"

        # 3. the desktop-shell sidecar attaches instead of competing for the state
        #    Two witnesses per file: the owner *identity* (heartbeat stamp excluded — see
        #    `_state_witness`) and, because the heartbeat is frozen above, the exact bytes. The
        #    point is that the attach client wrote nothing and took nothing.
        before = {
            name: _state_witness(state / name)
            for name in ("owner.lock", "service.json", "inbox.json")
        }
        before_bytes = {name: _snapshot(state / name) for name in before}
        attach_port = _free_port()
        attach = _start_server(
            state,
            tmp_path,
            port=attach_port,
            token="gui-token",
            name="attach",
            standalone=False,
            gui_parent=True,
        )
        attach_health = _wait_health(attach, attach_port, "gui-token")
        # A real owner answers with its model/workspace; a bare proxy could not.
        assert attach_health.get("model") == STUB_MODEL_ID, attach_health
        with _client("gui-token") as client:
            through_attach = client.get(f"http://127.0.0.1:{attach_port}/v1/automations/{task_id}").json()
        assert through_attach["task"]["id"] == task_id
        assert (through_attach["runs"][0]["result_text"] or "").startswith("stub-model:")
        # the attach client is not the owner and opened no state file
        assert "attaching to the running kdna work server" in attach.log_text(), attach.log_text()
        held = json.loads((state / "owner.lock").read_text())
        assert held["pid"] == owner.pid
        assert held["lock_id"], "the owner record must carry its lock generation"
        touched = _state_touched_by_attach(before, state)
        assert not touched, f"attach client changed {touched}"
        # With the heartbeat frozen the bytes must match exactly too — the strongest form of
        # "the attach client opened no state file". If the freeze is ever removed this line is
        # the one that turns red, which is why `_state_witness` (not this line) is the rule the
        # case depends on.
        changed_bytes = [name for name in before_bytes if _snapshot(state / name) != before_bytes[name]]
        assert not changed_bytes, f"attach client rewrote {changed_bytes}"

        # the desktop app quitting (attach client dying) leaves the service running
        assert attach.stop() in (0, -signal.SIGTERM, 143, 1)
        attach = None
        assert owner.proc.poll() is None
        with _client("owner-token") as client:
            assert client.get(f"http://127.0.0.1:{owner_port}/v1/health").json()["status"] == "ok"
    finally:
        for server in (attach, owner):
            if server is not None:
                server.stop()
        stub.stop()


def test_graceful_shutdown_bound_defaults_and_is_env_configurable(monkeypatch):
    """关停上限只有**一个**来源：常量 ＋ 那个测试/诊断用的环境变量（收窄只会让升级更早发生）。"""
    from coworker.server.run import GRACEFUL_SHUTDOWN_SECONDS, graceful_shutdown_seconds

    monkeypatch.delenv("COWORKER_GRACEFUL_SHUTDOWN_SECONDS", raising=False)
    assert graceful_shutdown_seconds() == GRACEFUL_SHUTDOWN_SECONDS
    monkeypatch.setenv("COWORKER_GRACEFUL_SHUTDOWN_SECONDS", "3")
    assert graceful_shutdown_seconds() == 3
    monkeypatch.setenv("COWORKER_GRACEFUL_SHUTDOWN_SECONDS", "  7 ")
    assert graceful_shutdown_seconds() == 7
    # 读不懂的值**不猜**：回落到常量（不是 0、也不是 None——一个 0 的窗口会让每次关停都立刻强退）。
    for nonsense in ("nonsense", ""):
        monkeypatch.setenv("COWORKER_GRACEFUL_SHUTDOWN_SECONDS", nonsense)
        assert graceful_shutdown_seconds() == GRACEFUL_SHUTDOWN_SECONDS, nonsense
    # 显式 0 ⇒ 下限 1（"要快"也不能没有收尾窗口）。
    monkeypatch.setenv("COWORKER_GRACEFUL_SHUTDOWN_SECONDS", "0")
    assert graceful_shutdown_seconds() == 1


# -- 第 38 回合（2026-09-27）· 关停升级：SIGTERM 不许被"在飞的响应"拖成永不退 ------------------
#
# 现场（run97）：SIGTERM 之后 uvicorn 停在 `Waiting for connections to close. (CTRL+C to force
# quit)`，进程不退 ⇒ `owner.lock` 一直被握着 ⇒ **紧接着的启动被自己的上一次挡住**
# （`the state directory is already owned by … / the file lock (flock) is held by a live process`），
# 用户看到的就是"打不开"。根因形状：**有一件请求还在飞**——uvicorn 对"响应已经开始、但没完成"的
# 连接**什么都不做**（`h11` 的 `shutdown()` 那一支是空的），于是那条连接永远不进 closed 集合，
# `_wait_tasks_to_complete()` 的 **while connections** 就永远为真。
#
# 这里用一个**慢模型**把"在飞的请求"造出来：`POST /v1/automations/{id}/test-run` 是**同步 await
# 真跑一轮**的端点（`manager.test_run_automation` → `_run_scheduled_task`），模型不回答、这条请求就
# 一直在飞。这是可复现的最小形状，不靠时间赌。
#
# 判据：① 进程**自己退**（不是被测试 KILL 的），且在 `COWORKER_GRACEFUL_SHUTDOWN_SECONDS` 上限
# ＋余量之内；② 日志里**既**有"有连接挂着"**也**有"超时升级"那一行；③ 锁与端口都让出来；
# ④ 紧接着**同一个 state、同一个端口**再起一个 ⇒ 健康。
def _slow_reply(seconds: float):
    """模型的回答要等 `seconds` 秒 ⇒ 那条请求一直在飞（`StubModelServer` 支持 callable）。"""

    def reply(_payload):
        time.sleep(seconds)
        return DEFAULT_REPLY

    return reply


def _pin_next_run_far_away(state: Path, task_id: str) -> None:
    """把这件活的 `next_run` 推到很远的将来：证明"在飞的那条请求"来自**我们这次 POST**，
    而不是调度器的补跑（否则读数会有歧义）。"""
    conn = sqlite3.connect(state / "automation.db")
    try:
        conn.execute(
            "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (time.time() + 3600, task_id)
        )
        conn.commit()
    finally:
        conn.close()


def _port_accepts(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


async def test_sigterm_ends_the_server_even_with_a_request_in_flight(tmp_path):
    from coworker.state_owner import inspect as inspect_lock

    state = tmp_path / "state"
    workspace = tmp_path / "ws"
    stub = StubModelServer(reply=_slow_reply(30.0))
    stub.start()
    server = None
    second = None
    inflight: dict = {}
    try:
        _write_state(state, tmp_path, stub_url=stub.base_url)
        task_id = _seed_due_task(state, workspace)
        _pin_next_run_far_away(state, task_id)
        port = _free_port()
        token = "test-token-38"
        server = _start_server(
            state, tmp_path, port=port, token=token, name="sigterm",
            standalone=True, workspace=workspace,
            extra_env={"COWORKER_GRACEFUL_SHUTDOWN_SECONDS": "3"},
        )
        _wait_health(server, port, token)

        def fire() -> None:
            try:
                with httpx.Client(
                    headers={"x-kdna-work-token": token}, timeout=None, trust_env=False
                ) as client:
                    inflight["response"] = client.post(
                        f"http://127.0.0.1:{port}/v1/automations/{task_id}/test-run"
                    )
            except Exception as exc:  # noqa: BLE001 — the server going away is expected here
                inflight["error"] = exc

        thread = threading.Thread(target=fire, daemon=True)
        thread.start()
        # 等它真的进到服务端：模型请求出现在 stub 上 ⇒ 这一轮已经在跑、响应还没回来。
        deadline = time.time() + 25
        while time.time() < deadline and not stub.requests:
            await asyncio.sleep(0.1)
        assert stub.requests, f"试跑没有被派出去（夹具不成立）\n{server.log_text()}"
        assert "response" not in inflight, "夹具不成立：请求已经回来了（那就不算在飞）"

        started = time.time()
        server.proc.send_signal(signal.SIGTERM)
        deadline = started + 25
        while time.time() < deadline and server.proc.poll() is None:
            await asyncio.sleep(0.1)
        elapsed = time.time() - started
        # ① 自己退（测试**没有** KILL 它），且在上限＋余量之内。
        assert server.proc.poll() is not None, (
            f"SIGTERM 之后 {elapsed:.1f}s 进程仍在跑 —— 关停没有升级\n{server.log_text()}"
        )
        assert elapsed < 12, f"退出用了 {elapsed:.1f}s（上限 3s ＋ 余量）\n{server.log_text()}"
        log = server.log_text()
        # ② 两行都要在：有连接挂着（现场形状）＋ 超时升级（是**升级**收的尾，不是恰好自己退了）
        assert "Waiting for connections to close" in log, log
        assert "graceful shutdown exceeded" in log, log
        # ③ 锁与端口都让出来
        assert inspect_lock(state)["owner_live"] is False, inspect_lock(state)
        assert not _port_accepts(port), "端口还在accept（进程退了但套接字没让出来）"
        # ④ 紧接着**同一个 state、同一个端口**再起一个 ⇒ 健康（重启不被上一次的锁挡住）
        second = _start_server(
            state, tmp_path, port=port, token=token, name="second",
            standalone=True, workspace=workspace,
            extra_env={"COWORKER_GRACEFUL_SHUTDOWN_SECONDS": "3"},
        )
        _wait_health(second, port, token)
        assert inspect_lock(state)["owner_live"] is True
    finally:
        for proc in (second, server):
            if proc is not None:
                proc.stop()
        stub.stop()


def test_attach_witness_tolerates_a_heartbeat_but_catches_a_real_mutation(tmp_path):
    """Negative control for the attach case's final assertion.

    The comparison has to separate the owner's *own* heartbeat churn from an attach client that
    really touched the state. Case A is the CI flake reproduced deterministically (the bytes
    move, the identity does not). Cases B–E are the failures that assertion exists to catch: if
    any of them slipped through, `test_standalone_…` would be green while proving nothing.
    """
    state = tmp_path / "state"
    state.mkdir()
    owner = {
        "pid": 4242,
        "started_at": 1_700_000_000.0,
        "heartbeat_at": 1_700_000_100.0,
        "lock_id": "aaaa",
        "started_clock": "clock-1",
        "host": "test-host",
        "mode": "standalone",
        "version": "0.0.0",
        "ppid": 1,
        "argv": ["run", "--standalone"],
    }
    lock = state / "owner.lock"

    def write_owner() -> None:
        lock.write_text(json.dumps(owner, indent=2), encoding="utf-8")

    write_owner()
    (state / "service.json").write_text('{"pid": 4242}', encoding="utf-8")
    (state / "inbox.json").write_text("[]", encoding="utf-8")

    names = ("owner.lock", "service.json", "inbox.json")
    before = {name: _state_witness(state / name) for name in names}
    heartbeat_before = _snapshot(lock)

    def touched() -> list[str]:
        return _state_touched_by_attach(before, state)

    # A. the owner's own heartbeat rewrites owner.lock with a new stamp and the same identity.
    #    The old byte-exact assertion was red right here — that is the CI failure.
    owner["heartbeat_at"] += 5.0
    write_owner()
    assert _snapshot(lock) != heartbeat_before, "the fixture must really move the bytes"
    assert touched() == [], "a heartbeat is the owner's, not the attach client's"

    # B. a client that takes ownership outright (new pid, new lock generation) is caught.
    owner.update(pid=9999, lock_id="bbbb")
    write_owner()
    assert touched() == ["owner.lock"]
    with pytest.raises(AssertionError):  # …which is exactly what the attach case asserts
        assert not touched(), f"attach client changed {touched()}"

    # C. identity is not just the pid: the same pid re-acquiring under a new lock generation is
    #    still a different owner.
    owner.update(pid=4242, lock_id="cccc")
    write_owner()
    assert touched() == ["owner.lock"]

    # D. an attach client that writes any other state file is caught.
    owner.update(lock_id="aaaa")
    write_owner()
    assert touched() == []
    (state / "service.json").write_text('{"pid": 9999}', encoding="utf-8")
    assert touched() == ["service.json"]

    # E. so is one that deletes a state file.
    (state / "inbox.json").unlink()
    assert touched() == ["service.json", "inbox.json"]


def test_killed_owner_is_reclaimed_and_duplicate_delivery_stays_refused(tmp_path):
    state = tmp_path / "state"
    workspace = tmp_path / "ws"
    stub = StubModelServer()
    stub.start()
    first = second = None
    item_id = "item-phase1-1"
    try:
        _write_state(state, tmp_path, stub_url=stub.base_url)
        state.mkdir(parents=True, exist_ok=True)
        # One pending Inbox item, exactly as an approval/question would be parked.
        (state / "inbox.json").write_text(
            json.dumps(
                {
                    "items": [
                        {
                            "id": item_id,
                            "session_id": "session-phase1",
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

        first_port = _free_port()
        first = _start_server(
            state,
            tmp_path,
            port=first_port,
            token="owner-1",
            name="owner-1",
            standalone=True,
            workspace=workspace,
        )
        _wait_health(first, first_port, "owner-1")
        with _client("owner-1") as client:
            first_answer = client.post(
                f"http://127.0.0.1:{first_port}/v1/inbox/{item_id}/resolve",
                json={"resolution": "allow"},
            ).json()
            duplicate = client.post(
                f"http://127.0.0.1:{first_port}/v1/inbox/{item_id}/resolve",
                json={"resolution": "deny"},
            ).json()
        assert first_answer == {"ok": True}, first_answer
        assert duplicate == {"ok": False}, duplicate

        # crash the owner: the lock file is left behind naming a dead pid
        first.stop(sig=signal.SIGKILL)
        killed_pid = first.pid
        first = None
        stale = json.loads((state / "owner.lock").read_text(encoding="utf-8"))
        assert stale["pid"] == killed_pid, stale
        with pytest.raises(ProcessLookupError):
            os.kill(killed_pid, 0)

        # a new server (e.g. the upgraded build) reclaims it and keeps the data
        second_port = _free_port()
        second = _start_server(
            state,
            tmp_path,
            port=second_port,
            token="owner-2",
            name="owner-2",
            standalone=True,
            workspace=workspace,
        )
        _wait_health(second, second_port, "owner-2")
        reclaimed = json.loads((state / "owner.lock").read_text(encoding="utf-8"))
        assert reclaimed["pid"] == second.pid, reclaimed
        journal = [json.loads(line) for line in (state / "owner_lifecycle.jsonl").read_text().splitlines()]
        reclaim_events = [entry for entry in journal if entry["event"] == "reclaim"]
        assert reclaim_events, journal
        assert reclaim_events[-1]["previous"]["pid"] == killed_pid, reclaim_events
        assert "reclaimed" in second.log_text(), second.log_text()

        stored = json.loads((state / "inbox.json").read_text(encoding="utf-8"))["items"][0]
        assert stored["state"] == "resolved" and stored["resolution"] == "allow", stored
        with _client("owner-2") as client:
            repeat = client.post(
                f"http://127.0.0.1:{second_port}/v1/inbox/{item_id}/resolve",
                json={"resolution": "allow"},
            ).json()
            automations = client.get(f"http://127.0.0.1:{second_port}/v1/automations").json()
        assert repeat == {"ok": False}, repeat  # still one delivery, across the restart
        assert "tasks" in automations
    finally:
        for server in (first, second):
            if server is not None:
                server.stop()
        stub.stop()


async def test_attach_client_bridges_websockets_to_the_owner(tmp_path):
    """The desktop shell's live views ride WebSockets: attaching must bridge them, not only REST.

    The socket is held through the attach port while the event is produced on the *owner*
    (an Inbox resolve broadcasts `data_changed`); receiving it proves both directions of the
    bridge work end to end.
    """
    import websockets

    state = tmp_path / "state"
    workspace = tmp_path / "ws"
    stub = StubModelServer()
    stub.start()
    owner = attach = None
    item_id = "item-phase1-ws"
    try:
        _write_state(state, tmp_path, stub_url=stub.base_url)
        state.mkdir(parents=True, exist_ok=True)
        (state / "inbox.json").write_text(
            json.dumps(
                {
                    "items": [
                        {
                            "id": item_id,
                            "session_id": "session-ws",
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
        owner_port, attach_port = _free_port(), _free_port()
        owner = _start_server(
            state, tmp_path, port=owner_port, token="owner-token", name="owner-ws",
            standalone=True, workspace=workspace,
        )
        _wait_health(owner, owner_port, "owner-token")
        attach = _start_server(
            state, tmp_path, port=attach_port, token="gui-token", name="attach-ws",
            standalone=False, gui_parent=True,
        )
        _wait_health(attach, attach_port, "gui-token")

        async with websockets.connect(
            f"ws://127.0.0.1:{attach_port}/ws/events",
            subprotocols=["kdna-work", "gui-token"],
            open_timeout=15,
        ) as socket_to_attach:
            assert socket_to_attach.subprotocol == "kdna-work"
            with _client("owner-token") as client:
                resolved = client.post(
                    f"http://127.0.0.1:{owner_port}/v1/inbox/{item_id}/resolve",
                    json={"resolution": "allow"},
                ).json()
            assert resolved == {"ok": True}, resolved
            message = json.loads(
                await asyncio.wait_for(socket_to_attach.recv(), timeout=20)
            )
        assert message["type"] == "data_changed", message
        assert message["data"]["scope"] == "inbox", message
    finally:
        for server in (attach, owner):
            if server is not None:
                server.stop()
        stub.stop()
