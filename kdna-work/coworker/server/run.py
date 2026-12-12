"""Launch the server with uvicorn. Used by the desktop GUI sidecar and `kdna-work-server`.

Ownership (upgrade plan §4.3 P-state): every server process first takes the single-owner lock
on the state directory (`coworker/state_owner.py`).

* `--standalone` (or any launch that is not a desktop shell's sidecar) becomes the **owner**:
  it clears `COWORKER_EXIT_WITH_PARENT`/`COWORKER_PARENT_PID`, publishes
  `<state>/service.json`, and keeps running after any desktop app quits.
* a desktop sidecar that finds the state already owned by a *healthy* server becomes an
  attach client (`coworker/server/attach.py`) on its own port — no state file is opened, so
  the invariant still holds and the app keeps working.
* otherwise the process **refuses to start** (exit 3) with a message naming the owner and what
  to do about it.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import time
from pathlib import Path

from ..config import load_config
from ..permissions import Mode
from ..secrets import state_dir, write_private_text
from ..service.discovery import (
    ServiceRecord,
    clear_discovery,
    probe,
    read_discovery,
    write_discovery,
)
from ..state_owner import StateOwnerLock, StateOwnedByOther, process_start_identity
from .app import _WS_MAX_FRAME_BYTES, create_app
from .direct_body import start_direct_lan_listener
from .manager import SessionManager

# The state directory is owned by another live process and no attach path is available.
EXIT_STATE_OWNED = 3

# **关停升级（2026-09-27 第 38 回合）**：uvicorn 收到 SIGTERM 后默认**无限等**在开的连接/任务收尾
# ——日志里就是那句 `Waiting for connections to close. (CTRL+C to force quit)`。run97 的现场正是
# 这一句：进程不退 ⇒ `owner.lock` 一直被握着 ⇒ **紧接着的启动被自己的上一次挡住**
# （`the state directory is already owned by pid … / the file lock (flock) is held by a live
# process`），用户看到的就是"打不开"。
#
# **可复现的最小形状（本件实测，别记错）**：**一件请求还在飞**——例：`POST
# /v1/automations/{id}/test-run` 同步 `await` 真跑一轮。uvicorn 对"响应已经开始、但没完成"的连接
# **什么都不做**（`h11_impl.shutdown()` 那一支是空的），于是那条连接永远不进 closed 集合。
# **空转的 WebSocket 反而不复现**（实测 0.2s 就退）⇒ 判据要用"在飞的请求"，不要用"挂着一条 WS"。
#
# `timeout_graceful_shutdown` 是 uvicorn **自带**的升级机制：到点就把剩下的任务取消掉，继续走
# lifespan shutdown、关连接、从 `run()` 返回 ⇒ 进程退、锁在 `finally` 里放掉、端口让出来。
# 这是关停路径里最小的那一处改动：**不动锁的语义、不动附着/拒绝、不动任何界面**。
GRACEFUL_SHUTDOWN_SECONDS = 10
_GRACEFUL_SHUTDOWN_ENV = "COWORKER_GRACEFUL_SHUTDOWN_SECONDS"


def graceful_shutdown_seconds() -> int:
    """优雅退出的上限（秒）。测试/诊断可以用 `COWORKER_GRACEFUL_SHUTDOWN_SECONDS` 收紧窗口
    ——收紧只会让升级**更早**发生，不会让"锁"变得更不安全（锁的释放由进程退出驱动）。"""
    raw = os.environ.get(_GRACEFUL_SHUTDOWN_ENV, "").strip()
    if not raw:
        return GRACEFUL_SHUTDOWN_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return GRACEFUL_SHUTDOWN_SECONDS
    return max(1, int(value))


def _exit_when_orphaned() -> None:
    """When launched as a desktop sidecar (`COWORKER_EXIT_WITH_PARENT=1`), exit if the parent
    process dies — even on an abrupt kill (e.g. the Tauri dev watcher restarting the app, or a
    crash) that skips the shell's graceful child-kill. Standalone `kdna-work-server` runs are
    unaffected.

    The GUI passes its own PID in `COWORKER_PARENT_PID`. Watching that explicit PID (not
    getppid) is what makes this work under PyInstaller onefile, where this process is a
    *grandchild* of the GUI — the bootloader sits in between, so getppid() points at the
    bootloader and a re-parenting check never fires when the GUI dies (the bug that leaked
    a server pair on every app quit).

    POSIX: poll the PID with kill(pid, 0). Windows: no re-parenting semantics at all, so
    block on a process handle and exit the moment it signals (i.e. the parent exited).
    """
    if os.environ.get("COWORKER_EXIT_WITH_PARENT") != "1":
        return
    import threading

    try:
        parent = int(os.environ.get("COWORKER_PARENT_PID") or 0)
    except ValueError:
        parent = 0
    parent = parent or os.getppid()  # standalone fallback: our direct spawner

    if sys.platform == "win32":
        _watch_parent_windows(parent)
        return

    import time

    original_ppid = os.getppid()

    def watch() -> None:
        while True:
            time.sleep(1.5)
            try:
                os.kill(parent, 0)  # liveness probe only; signal 0 delivers nothing
            except ProcessLookupError:
                os._exit(0)
            except PermissionError:
                pass  # alive, but owned by someone else (shouldn't happen) — keep waiting
            # Secondary signal: our direct parent died (covers PID-reuse edge cases).
            if os.getppid() != original_ppid:
                os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


def _watch_parent_windows(parent: int) -> None:
    """Block on a handle to the parent process; exit only when it actually terminates.

    Best-effort — any failure leaves the parent's RunEvent::ExitRequested kill as the primary
    cleanup path. Two correctness points that bit us before:
      - `OpenProcess` returns a 64-bit HANDLE; ctypes defaults the return type to a 32-bit int,
        which truncates the handle to garbage. Declare restype/argtypes so the handle is valid.
      - Only `os._exit` on WAIT_OBJECT_0 (the parent genuinely died). A bad handle yields
        WAIT_FAILED immediately — treating that as "parent died" would kill a perfectly healthy
        server seconds after startup (exactly the freeze we saw)."""
    import ctypes
    import threading
    from ctypes import wintypes

    SYNCHRONIZE = 0x0010_0000
    INFINITE = 0xFFFF_FFFF
    WAIT_OBJECT_0 = 0x0000_0000

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    handle = kernel32.OpenProcess(SYNCHRONIZE, False, parent)
    if not handle:
        return

    def watch() -> None:
        if kernel32.WaitForSingleObject(handle, INFINITE) == WAIT_OBJECT_0:
            os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


def build_manager(workspace: str | None, model: str, mode: str) -> SessionManager:
    """The one state owner for this process.

    Kept separate from :func:`build_app` because 阶段 7's optional LAN listener serves a *second*,
    much narrower app (one route) from the same manager: one process, one state, two listeners.
    """
    return SessionManager(
        workspace=Path(workspace).expanduser().resolve() if workspace else None,
        data_dir=state_dir(),
        model=model,
        mode=Mode(mode),
    )


def build_app(manager: SessionManager):
    """The GUI app for ``manager``. The launch path builds the manager first so the same state can
    also back the optional narrow LAN listener; ``build_app`` stays the single app-construction
    seam, which is what the launch tests pin."""
    return create_app(manager)


def _ensure_ca_bundle() -> None:
    """Point SSL at certifi's CA bundle if the interpreter has none configured. macOS framework
    Python ships without a usable system trust store for `aiohttp` (it builds an `ssl` context with
    no CAs), so the Slack Socket-Mode client fails with CERTIFICATE_VERIFY_FAILED. `httpx`/`requests`
    bundle certifi already; aiohttp honours the SSL_CERT_FILE env var, so set it once at startup.
    """
    if os.environ.get("SSL_CERT_FILE"):
        return
    try:
        import certifi

        os.environ["SSL_CERT_FILE"] = certifi.where()
    except Exception:
        pass


def _ensure_api_token(port: int) -> Path | None:
    """Set launch auth; standalone/dev tokens use a user-only, port-specific file."""
    if os.environ.get("COWORKER_API_TOKEN"):
        return None  # Tauri supplied an in-memory token; never persist it.
    token = secrets.token_hex(32)
    os.environ["COWORKER_API_TOKEN"] = token
    return write_private_text(
        state_dir() / f"sidecar-{port}.token", token + "\n"
    )


def _publish_discovery(port: int, host: str, mode: str) -> None:
    """Tell local clients where the owner is listening (the record holds the sidecar token,
    so it stays `0600` inside the state dir and is never logged)."""
    record = ServiceRecord(
        pid=os.getpid(),
        port=port,
        host=host,
        token=os.environ.get("COWORKER_API_TOKEN", ""),
        mode=mode,
        standalone=mode == "standalone",
        state_dir=str(state_dir()),
        pid_started_at=process_start_identity(os.getpid()),
        started_at=time.time(),
        log_file=os.environ.get("COWORKER_SERVER_LOG", ""),
        label=os.environ.get("KDNWORK_SERVICE_LABEL", ""),
    )
    try:
        write_discovery(record)
    except OSError as exc:  # a missing discovery file degrades attach, never the server
        print(f"[coworker] could not publish {record.state_dir}/service.json: {exc}", file=sys.stderr)


def _serve_attach(args, reason: str) -> bool:
    """Serve the desktop app by forwarding to the process that owns the state.

    Returns True once the attach server has finished (it blocks); False when there is no
    healthy owner to attach to, so the caller can refuse to start.
    """
    # The owner writes `service.json` a moment before uvicorn accepts connections, so give a
    # booting owner a few seconds before refusing (a second app launch during startup).
    deadline = time.time() + 10.0
    record = read_discovery()
    ok, why = probe(record)
    while not ok and record is not None and record.pid_alive() and time.time() < deadline:
        time.sleep(0.5)
        record = read_discovery() or record
        ok, why = probe(record)
    if record is None or not ok:
        print(
            "[coworker] no healthy owner to attach to "
            f"({why}); refusing to start a second server: {reason}",
            file=sys.stderr,
        )
        return False
    print(
        "[coworker] attaching to the running kdna work server "
        f"(pid {record.pid}, port {record.port}, mode {record.mode}); this process owns no state",
        flush=True,
    )
    from .attach import create_attach_app

    import uvicorn

    uvicorn.run(
        create_attach_app(upstream=record),
        host=args.host,
        port=args.port,
        ws_max_size=_WS_MAX_FRAME_BYTES,
        # 附着客户端同样有长连接（它把前端的 WebSocket 转发给 owner）⇒ 同样要上限，
        # 否则关掉窗口时这个进程也会卡在 "Waiting for connections to close"。
        timeout_graceful_shutdown=graceful_shutdown_seconds(),
    )
    return True


def main(argv=None) -> None:
    _ensure_ca_bundle()
    cfg = load_config()  # global config supplies defaults
    parser = argparse.ArgumentParser(prog="kdna-work-server")
    parser.add_argument("--cwd", default=None, help="optional seed/default workspace")
    parser.add_argument("--model", default=cfg.model)
    parser.add_argument(
        "--mode",
        default=cfg.mode,
        choices=["discuss", "plan", "interactive", "auto"],
    )
    parser.add_argument("--host", default=cfg.host)
    parser.add_argument("--port", type=int, default=cfg.port)
    parser.add_argument(
        "--standalone",
        action="store_true",
        help=(
            "run as an independent/owned server: never inherit the desktop shell's "
            "parent-death contract, own the state directory, publish service.json"
        ),
    )
    args = parser.parse_args(argv)

    gui_launched = os.environ.get("COWORKER_EXIT_WITH_PARENT") == "1"
    if args.standalone:
        # Explicit decoupling (plan §4.3 ③): a managed service must not die with the desktop
        # shell that happened to launch it.
        os.environ.pop("COWORKER_EXIT_WITH_PARENT", None)
        os.environ.pop("COWORKER_PARENT_PID", None)
        gui_launched = False
    mode = "sidecar" if gui_launched else "standalone"

    # Publish the ACTUAL bound port so loopback URLs (the managed-OAuth callback)
    # target this process, not config.port. The desktop shell runs the sidecar on
    # a random free port (to coexist with a hand-run server on 8765), so the
    # managed-connect redirect must follow the real port, not the 8765 default.
    os.environ["COWORKER_PORT"] = str(args.port)
    generated_token_path = _ensure_api_token(args.port)
    _exit_when_orphaned()

    lock = StateOwnerLock(mode=mode)
    acquired = False
    try:
        try:
            lock.acquire()
            acquired = True
        except StateOwnedByOther as exc:
            # A desktop sidecar whose state is already owned by a healthy server becomes an
            # attach client; anything else refuses to start.
            if gui_launched and _serve_attach(args, exc.reason):
                return
            print(exc.human_message(), file=sys.stderr, flush=True)
            raise SystemExit(EXIT_STATE_OWNED) from None
        lock.start_heartbeat()
        _publish_discovery(args.port, args.host, mode)
        if lock.reclaimed_from is not None:
            previous = lock.reclaimed_from
            print(
                "[coworker] reclaimed the state lock left by "
                f"pid {previous.pid} (mode {previous.mode or 'unknown'}, "
                f"last heartbeat {previous.heartbeat_age():.0f}s ago) — the previous owner is "
                "gone; data files were kept as they were",
                flush=True,
            )
        print(
            f"[coworker] {mode} server owns {lock.state} "
            f"(pid {os.getpid()}, port {args.port})",
            flush=True,
        )
        import uvicorn

        manager = build_manager(args.cwd, args.model, args.mode)
        app = build_app(manager)
        # 阶段 7: opt-in and **closed by default**. Publishes exactly one route (the item body) on
        # one local interface, from the same manager, with the same device gate. Returns None —
        # having logged why — for every value of KDNWORK_MOBILE_DIRECT_BIND except the literal
        # "lan". Only the owning process starts it; an attach client inherits the owner's.
        lan_listener = start_direct_lan_listener(manager)
        manager.lan_listener = lan_listener
        try:
            uvicorn.run(
                app,
                host=args.host,
                port=args.port,
                ws_max_size=_WS_MAX_FRAME_BYTES,
                # 关停升级：长连接（前端那条 `/ws/events`）不许把 SIGTERM 拖成无限等待。
                timeout_graceful_shutdown=graceful_shutdown_seconds(),
            )
        finally:
            manager.lan_listener = None
            if lan_listener is not None:
                lan_listener.stop()
    finally:
        if acquired:
            clear_discovery(pid=os.getpid())
            lock.release()
        if generated_token_path is not None:
            generated_token_path.unlink(missing_ok=True)
            os.environ.pop("COWORKER_API_TOKEN", None)


if __name__ == "__main__":
    main()
