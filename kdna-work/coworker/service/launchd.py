"""macOS LaunchAgent management for the kdna work server (LaunchAgent, not LaunchDaemon).

Decision (recorded in the Phase-1 evidence): a **per-user LaunchAgent** in the `gui/<uid>`
domain, not a LaunchDaemon.

* The state lives in the user's home (`~/.kdnawork/state`): `secrets.json` `0600`, the token
  vault, `inbox.json`, `automation.db`, per-conversation working dirs. A LaunchDaemon runs as
  root without that user's home, login keychain, or connector credentials — it would either
  fail to read the state or, worse, create a second one as root.
* The server is a local-first personal service: connectors authenticate from the user's own
  account, the desktop app talks to it over loopback, and both must agree on one state dir.
* Consequence, stated plainly: **the service runs only while that user is logged in.** Boot
  without login (headless `launchd`) is a different product decision (privileges, keychain,
  or a real remote host) and is not implemented here.

The LaunchAgent is configured `RunAtLoad` (start at login when `--at-login`, the default) and
`KeepAlive {SuccessfulExit: false, Crashed: true}` with a `ThrottleInterval`, so a crash or a
`kill -9` is restarted by launchd while a clean `exit 0` is not (and `launchctl bootout` is
the operator's "stop and stay stopped").

No credential is ever written into the plist: the standalone server generates its own API
token and publishes it in `<state>/service.json` (`0600`) for local clients.
"""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional, Sequence

DEFAULT_LABEL = "com.kdna.work.server"
DEFAULT_PORT = 8765
DEFAULT_THROTTLE_SECONDS = 10
LAUNCHCTL_ENV = "KDNWORK_LAUNCHCTL"
LAUNCH_AGENTS_ENV = "KDNWORK_LAUNCH_AGENTS_DIR"
LOGS_ENV = "KDNWORK_LOGS_DIR"
SUPPORTED = sys.platform == "darwin"


def home_dir(home: Optional[str | Path] = None) -> Path:
    return Path(home) if home is not None else Path(os.path.expanduser("~"))


def launch_agents_dir(home: Optional[str | Path] = None) -> Path:
    override = os.environ.get(LAUNCH_AGENTS_ENV)
    if override:
        return Path(override).expanduser()
    return home_dir(home) / "Library" / "LaunchAgents"


def logs_dir(home: Optional[str | Path] = None) -> Path:
    override = os.environ.get(LOGS_ENV)
    if override:
        return Path(override).expanduser()
    return home_dir(home) / "Library" / "Logs" / "kdnawork"


def plist_path(label: str = DEFAULT_LABEL, home: Optional[str | Path] = None) -> Path:
    return launch_agents_dir(home) / f"{label}.plist"


def stdout_log_path(label: str = DEFAULT_LABEL, home: Optional[str | Path] = None) -> Path:
    return logs_dir(home) / f"{label}.log"


def stderr_log_path(label: str = DEFAULT_LABEL, home: Optional[str | Path] = None) -> Path:
    return logs_dir(home) / f"{label}.err.log"


def launchctl_bin() -> str:
    return os.environ.get(LAUNCHCTL_ENV) or shutil.which("launchctl") or "/bin/launchctl"


def launchctl(
    args: Sequence[str],
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Run `launchctl` and return a structured result. Never raises on a non-zero status."""
    binary = launchctl_bin()
    try:
        proc = subprocess.run(
            [binary, *args], capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError:
        return {"ok": False, "code": 127, "stdout": "", "stderr": f"{binary}: not found", "argv": list(args)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": 124, "stdout": "", "stderr": "launchctl timed out", "argv": list(args)}
    return {
        "ok": proc.returncode == 0,
        "code": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
        "argv": list(args),
    }


def _unsupported_subcommand(result: dict[str, Any]) -> bool:
    text = f"{result.get('stderr', '')}\n{result.get('stdout', '')}".lower()
    return "unrecognized" in text or "unknown subcommand" in text or "usage:" in text


def build_plist(
    *,
    label: str = DEFAULT_LABEL,
    program_arguments: Sequence[str],
    environment: Optional[dict[str, str]] = None,
    working_directory: Optional[str] = None,
    log_out: Optional[Path] = None,
    log_err: Optional[Path] = None,
    run_at_load: bool = True,
    restart_on_crash: bool = True,
    throttle_seconds: int = DEFAULT_THROTTLE_SECONDS,
) -> dict[str, Any]:
    if not program_arguments:
        raise ValueError("program_arguments must not be empty")
    payload: dict[str, Any] = {
        "Label": label,
        "ProgramArguments": [str(a) for a in program_arguments],
        "RunAtLoad": bool(run_at_load),
        # Restart on an unclean exit (crash / kill -9 / refused start), never after a clean 0.
        "KeepAlive": (
            {"SuccessfulExit": False, "Crashed": True} if restart_on_crash else False
        ),
        "ThrottleInterval": int(throttle_seconds),
        "EnvironmentVariables": dict(environment or {}),
    }
    if working_directory:
        payload["WorkingDirectory"] = str(working_directory)
    if log_out is not None:
        payload["StandardOutPath"] = str(log_out)
    if log_err is not None:
        payload["StandardErrorPath"] = str(log_err)
    return payload


def render_plist(payload: dict[str, Any]) -> bytes:
    return plistlib.dumps(payload, sort_keys=True)


def write_plist(payload: dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_plist(payload))
    try:
        os.chmod(path, 0o644)
    except OSError:
        pass
    return path


def read_plist(path: Path) -> Optional[dict[str, Any]]:
    try:
        return plistlib.loads(path.read_bytes())
    except (OSError, plistlib.InvalidFileException):
        return None


def service_target(label: str = DEFAULT_LABEL, *, uid: Optional[int] = None) -> str:
    return f"gui/{uid if uid is not None else os.getuid()}/{label}"


def install(
    *,
    label: str = DEFAULT_LABEL,
    program_arguments: Sequence[str],
    environment: Optional[dict[str, str]] = None,
    working_directory: Optional[str] = None,
    home: Optional[str | Path] = None,
    run_at_load: bool = True,
    restart_on_crash: bool = True,
    throttle_seconds: int = DEFAULT_THROTTLE_SECONDS,
    uid: Optional[int] = None,
) -> dict[str, Any]:
    """Write the plist and load it into the user's `gui` domain. Idempotent."""
    if not SUPPORTED:
        return {
            "ok": False,
            "error": "the managed LaunchAgent is implemented for macOS only (this platform is "
            f"{sys.platform}); Windows service / Linux systemd user units are designed but not implemented",
        }
    path = plist_path(label, home)
    out, err = stdout_log_path(label, home), stderr_log_path(label, home)
    err.parent.mkdir(parents=True, exist_ok=True)
    payload = build_plist(
        label=label,
        program_arguments=program_arguments,
        environment=environment,
        working_directory=working_directory,
        log_out=out,
        log_err=err,
        run_at_load=run_at_load,
        restart_on_crash=restart_on_crash,
        throttle_seconds=throttle_seconds,
    )
    write_plist(payload, path)

    target = service_target(label, uid=uid)
    # Idempotent: drop a previous bootstrap of the same label before re-loading.
    bootout = launchctl(["bootout", target])
    bootstrapped = launchctl(["bootstrap", f"gui/{uid if uid is not None else os.getuid()}", str(path)])
    legacy = False
    if not bootstrapped["ok"] and _unsupported_subcommand(bootstrapped):
        bootstrapped = launchctl(["load", "-w", str(path)])
        legacy = True
    state = status(label=label, home=home, uid=uid)
    result: dict[str, Any] = {
        "ok": bool(bootstrapped["ok"]),
        "label": label,
        "plist": str(path),
        "program_arguments": [str(a) for a in program_arguments],
        "log_out": str(out),
        "log_err": str(err),
        "loaded": bool(state.get("loaded")),
        "run_at_load": bool(run_at_load),
        "restart_on_crash": bool(restart_on_crash),
        "requires_login": True,
        "legacy_load": legacy,
        "bootstrap": bootstrapped,
        "previous_bootout_code": bootout.get("code"),
        "launchd": state.get("launchd"),
    }
    if not bootstrapped["ok"]:
        result["error"] = (
            bootstrapped.get("stderr")
            or bootstrapped.get("stdout")
            or f"launchctl bootstrap exited {bootstrapped.get('code')}"
        )
    return result


def uninstall(
    *,
    label: str = DEFAULT_LABEL,
    home: Optional[str | Path] = None,
    uid: Optional[int] = None,
) -> dict[str, Any]:
    """Stop and remove the LaunchAgent. Safe to run when nothing is installed."""
    path = plist_path(label, home)
    target = service_target(label, uid=uid)
    bootout = launchctl(["bootout", target])
    legacy = False
    if not bootout["ok"] and path.exists() and _unsupported_subcommand(bootout):
        bootout = launchctl(["unload", "-w", str(path)])
        legacy = True
    removed = False
    try:
        path.unlink()
        removed = True
    except FileNotFoundError:
        removed = False
    except OSError as exc:
        return {"ok": False, "label": label, "error": f"could not remove {path}: {exc}"}
    # `bootout` returns before launchd has finished tearing the job down; report the settled
    # state instead of a racy snapshot (an operator reading "loaded: True" would think it failed).
    unloaded = _wait_until_unloaded(label, home=home, uid=uid)
    return {
        "ok": True,
        "label": label,
        "plist": str(path),
        "plist_removed": removed,
        "bootout": bootout,
        "legacy_unload": legacy,
        "loaded": not unloaded,
    }


def start(
    *,
    label: str = DEFAULT_LABEL,
    home: Optional[str | Path] = None,
    uid: Optional[int] = None,
) -> dict[str, Any]:
    path = plist_path(label, home)
    target = service_target(label, uid=uid)
    current = status(label=label, home=home, uid=uid)
    if current.get("loaded"):
        result = launchctl(["kickstart", "-k", target])
        action = "kickstart"
    else:
        if not path.exists():
            return {
                "ok": False,
                "label": label,
                "error": f"not installed ({path} does not exist) — run `kdna-work-service install`",
            }
        result = launchctl(["bootstrap", f"gui/{uid if uid is not None else os.getuid()}", str(path)])
        action = "bootstrap"
        if not result["ok"] and _unsupported_subcommand(result):
            result = launchctl(["load", "-w", str(path)])
            action = "load"
    return {"ok": bool(result["ok"]), "label": label, "action": action, "launchctl": result,
            **({"error": result.get("stderr") or result.get("stdout")} if not result["ok"] else {})}


def stop(
    *,
    label: str = DEFAULT_LABEL,
    home: Optional[str | Path] = None,
    uid: Optional[int] = None,
) -> dict[str, Any]:
    """Stop and stay stopped (bootout), so KeepAlive cannot bring it back."""
    path = plist_path(label, home)
    target = service_target(label, uid=uid)
    result = launchctl(["bootout", target])
    if not result["ok"] and path.exists() and _unsupported_subcommand(result):
        result = launchctl(["unload", "-w", str(path)])
    unloaded = _wait_until_unloaded(label, home=home, uid=uid)
    return {
        "ok": bool(result["ok"]),
        "label": label,
        "loaded": not unloaded,
        "launchctl": result,
        **({"error": result.get("stderr") or result.get("stdout")} if not result["ok"] else {}),
    }


def restart(
    *,
    label: str = DEFAULT_LABEL,
    home: Optional[str | Path] = None,
    uid: Optional[int] = None,
) -> dict[str, Any]:
    stopped = stop(label=label, home=home, uid=uid)
    started = start(label=label, home=home, uid=uid)
    return {"ok": bool(started.get("ok")), "label": label, "stop": stopped, "start": started}


_STATE_RE = re.compile(r"^\s*state\s*=\s*(.+)$", re.MULTILINE)
_PID_RE = re.compile(r"^\s*pid\s*=\s*(\d+)$", re.MULTILINE)
_LAST_EXIT_RE = re.compile(r"^\s*last exit code\s*=\s*(-?\d+)$", re.MULTILINE)
_PROGRAM_RE = re.compile(r"^\s*program\s*=\s*(.+)$", re.MULTILINE)


def parse_print(output: str) -> dict[str, Any]:
    """Pull the few fields a human cares about out of `launchctl print`."""
    parsed: dict[str, Any] = {}
    if (match := _STATE_RE.search(output)) is not None:
        parsed["state"] = match.group(1).strip()
    if (match := _PID_RE.search(output)) is not None:
        parsed["pid"] = int(match.group(1))
    if (match := _LAST_EXIT_RE.search(output)) is not None:
        parsed["last_exit_code"] = int(match.group(1))
    if (match := _PROGRAM_RE.search(output)) is not None:
        parsed["program"] = match.group(1).strip()
    return parsed


def _wait_until_unloaded(
    label: str = DEFAULT_LABEL,
    *,
    home: Optional[str | Path] = None,
    uid: Optional[int] = None,
    timeout: float = 6.0,
) -> bool:
    """True once `launchctl print` no longer finds the job (launchd's tear-down is async)."""
    target = service_target(label, uid=uid)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not launchctl(["print", target])["ok"]:
            return True
        time.sleep(0.25)
    return False


def status(
    *,
    label: str = DEFAULT_LABEL,
    home: Optional[str | Path] = None,
    uid: Optional[int] = None,
) -> dict[str, Any]:
    """Read-only: is the plist installed, is the job loaded, is it running?"""
    path = plist_path(label, home)
    payload = read_plist(path) if path.exists() else None
    target = service_target(label, uid=uid)
    printed = launchctl(["print", target])
    loaded = bool(printed["ok"])
    parsed = parse_print(printed.get("stdout", "")) if loaded else {}
    return {
        "label": label,
        "plist": str(path),
        "plist_installed": path.exists(),
        "loaded": loaded,
        "service_target": target,
        "launchd": parsed or None,
        "program_arguments": (payload or {}).get("ProgramArguments"),
        "run_at_load": (payload or {}).get("RunAtLoad"),
        "keep_alive": (payload or {}).get("KeepAlive"),
        "stdout_log": (payload or {}).get("StandardOutPath") or str(stdout_log_path(label, home)),
        "stderr_log": (payload or {}).get("StandardErrorPath") or str(stderr_log_path(label, home)),
        "raw_print_error": None if loaded else (printed.get("stderr") or printed.get("stdout")),
    }


def tail_logs(
    *,
    label: str = DEFAULT_LABEL,
    home: Optional[str | Path] = None,
    lines: int = 40,
) -> dict[str, Any]:
    out_path, err_path = stdout_log_path(label, home), stderr_log_path(label, home)

    def tail(path: Path) -> list[str]:
        try:
            content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        return content[-lines:]

    return {
        "stdout_log": str(out_path),
        "stderr_log": str(err_path),
        "stdout": tail(out_path),
        "stderr": tail(err_path),
    }
