"""`kdna-work-service` — run / install / inspect the managed kdna work server.

    kdna-work-service run                     # foreground standalone server (no desktop app)
    kdna-work-service install [--port 8765]   # macOS LaunchAgent, starts at login
    kdna-work-service status [--json]
    kdna-work-service start | stop | restart
    kdna-work-service logs [--lines 40]
    kdna-work-service uninstall

`run` is the same server process as the desktop sidecar minus the parent-death contract:
it clears `COWORKER_EXIT_WITH_PARENT` / `COWORKER_PARENT_PID`, acquires the single-owner state
lock, publishes `<state>/service.json`, and keeps serving after the desktop app quits.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

from ..secrets import state_dir as default_state_dir
from ..state_owner import inspect as inspect_lock, read_lifecycle
from . import discovery, launchd


def default_program_arguments(
    port: int,
    *,
    server_bin: Optional[str] = None,
    cwd: Optional[str] = None,
    model: Optional[str] = None,
    mode: Optional[str] = None,
) -> list[str]:
    """What launchd should exec. Prefers an explicit binary, then the frozen app, then `-m`."""
    if server_bin:
        argv = [server_bin, "--standalone"]
    elif getattr(sys, "frozen", False):
        argv = [sys.executable, "--standalone"]
    else:
        argv = [sys.executable, "-m", "coworker.server.run", "--standalone"]
    argv += ["--host", "127.0.0.1", "--port", str(int(port))]
    if cwd:
        argv += ["--cwd", str(cwd)]
    if model:
        argv += ["--model", str(model)]
    if mode:
        argv += ["--mode", str(mode)]
    return argv


def service_environment(
    *,
    state_dir: Optional[str] = None,
    label: str = launchd.DEFAULT_LABEL,
    extra: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    """Non-secret environment for the LaunchAgent (never carries a token)."""
    env = {
        # launchd's default PATH misses Homebrew/venv tools (docker, git, node) that
        # connectors and the shell tool may need.
        "PATH": os.environ.get("PATH")
        or "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "KDNWORK_SERVICE": "1",
        "KDNWORK_SERVICE_LABEL": label,
    }
    if state_dir:
        env["COWORKER_STATE_DIR"] = str(Path(state_dir).expanduser())
    env.update(extra or {})
    return env


def _resolved_state_dir(state_dir: Optional[str]) -> Path:
    return Path(state_dir).expanduser() if state_dir else default_state_dir()


def _log_discovery_state(state: Path) -> dict[str, Any]:
    record = discovery.read_discovery(state)
    ok, reason = discovery.probe(record) if record else (False, "no discovery record")
    return {
        "record": record.to_dict() if record else None,
        "healthy": ok,
        "reason": reason,
    }


def command_run(args: argparse.Namespace) -> int:
    from ..server.run import main as server_main

    # Standalone: explicit, not inherited. A managed/independent server must not die with a
    # desktop shell that happens to be its parent.
    os.environ.pop("COWORKER_EXIT_WITH_PARENT", None)
    os.environ.pop("COWORKER_PARENT_PID", None)
    if args.state_dir:
        os.environ["COWORKER_STATE_DIR"] = str(Path(args.state_dir).expanduser())
    server_args = ["--standalone", "--host", args.host, "--port", str(args.port)]
    if args.cwd:
        server_args += ["--cwd", args.cwd]
    if args.model:
        server_args += ["--model", args.model]
    if args.mode:
        server_args += ["--mode", args.mode]
    server_main(server_args)
    return 0


def command_install(args: argparse.Namespace) -> int:
    label = args.label
    state = _resolved_state_dir(args.state_dir)
    program_arguments = default_program_arguments(
        args.port,
        server_bin=args.server_bin,
        cwd=args.cwd,
        model=args.model,
        mode=args.mode,
    )
    environment = service_environment(
        state_dir=str(state) if args.state_dir else os.environ.get("COWORKER_STATE_DIR"),
        label=label,
        extra=dict(item.split("=", 1) for item in args.env),
    )
    result = launchd.install(
        label=label,
        program_arguments=program_arguments,
        environment=environment,
        working_directory=args.working_directory,
        home=args.home,
        run_at_load=not args.no_at_login,
        restart_on_crash=not args.no_restart,
        throttle_seconds=args.throttle,
    )
    result["state_dir"] = str(state)
    result["state_owner"] = inspect_lock(state)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0 if result.get("ok") else 1
    if not result.get("ok"):
        print(f"install failed: {result.get('error')}", file=sys.stderr)
        print(json.dumps(result, indent=2), file=sys.stderr)
        return 1
    print(f"installed  : {result['label']} → {result['plist']}")
    print(f"program    : {' '.join(result['program_arguments'] or program_arguments)}")
    print(f"state dir  : {state}")
    print(f"logs       : {result['log_out']}")
    print(f"             {result['log_err']}")
    print("runs while : you are logged in (per-user LaunchAgent, gui domain)")
    print(
        "restart    : on crash / kill -9 (KeepAlive SuccessfulExit=false, "
        f"ThrottleInterval={args.throttle}s); a clean exit stays stopped"
    )
    print(f"check      : kdna-work-service status   (loaded={result.get('loaded')})")
    print("note       : launchd appends to the log files; truncate them by hand if they grow")
    return 0


def command_uninstall(args: argparse.Namespace) -> int:
    result = launchd.uninstall(label=args.label, home=args.home)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0 if result.get("ok") else 1
    if not result.get("ok"):
        print(f"uninstall failed: {result.get('error')}", file=sys.stderr)
        return 1
    print(f"uninstalled: {result['label']}")
    print(f"plist      : {result['plist']} (removed={result['plist_removed']})")
    print(f"loaded     : {result['loaded']}")
    return 0


def command_status(args: argparse.Namespace) -> int:
    state = _resolved_state_dir(args.state_dir)
    service = launchd.status(label=args.label, home=args.home)
    payload = {
        "platform": sys.platform,
        "managed_service_supported": launchd.SUPPORTED,
        "requires_login": True,
        "service": service,
        "state_dir": str(state),
        "state_owner": inspect_lock(state),
        "discovery": _log_discovery_state(state),
        "lifecycle_tail": read_lifecycle(state, limit=args.lifecycle),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    print(f"platform   : {sys.platform} (managed service supported: {launchd.SUPPORTED})")
    print(f"label      : {args.label}")
    print(f"plist      : {service['plist']} (installed={service['plist_installed']})")
    print(f"loaded     : {service['loaded']}")
    if service.get("launchd"):
        print(f"launchd    : {json.dumps(service['launchd'])}")
    elif service.get("raw_print_error"):
        print(f"launchd    : not loaded ({service['raw_print_error']})")
    owner = payload["state_owner"]
    if owner.get("owner"):
        print(
            "state owner: pid {pid} mode={mode} heartbeat {hb}s ago (live={live})".format(
                pid=owner["owner"]["pid"],
                mode=owner["owner"]["mode"],
                hb=owner.get("heartbeat_age_seconds"),
                live=owner.get("owner_live"),
            )
        )
    else:
        print("state owner: none (state dir is free)")
    disc = payload["discovery"]
    print(f"discovery  : healthy={disc['healthy']} ({disc['reason']})")
    if args.lifecycle:
        print("lifecycle  :")
        for entry in payload["lifecycle_tail"]:
            print(f"  {entry.get('at_iso')}  {entry.get('event')}")
    return 0


def command_start(args: argparse.Namespace) -> int:
    result = launchd.start(label=args.label, home=args.home)
    print(json.dumps(result, indent=2) if args.json else _one_line("start", result))
    return 0 if result.get("ok") else 1


def command_stop(args: argparse.Namespace) -> int:
    result = launchd.stop(label=args.label, home=args.home)
    print(json.dumps(result, indent=2) if args.json else _one_line("stop", result))
    return 0 if result.get("ok") else 1


def command_restart(args: argparse.Namespace) -> int:
    result = launchd.restart(label=args.label, home=args.home)
    print(json.dumps(result, indent=2) if args.json else _one_line("restart", result))
    return 0 if result.get("ok") else 1


def command_logs(args: argparse.Namespace) -> int:
    payload = launchd.tail_logs(label=args.label, home=args.home, lines=args.lines)
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    print(f"# {payload['stdout_log']}")
    for line in payload["stdout"]:
        print(line)
    print(f"# {payload['stderr_log']}")
    for line in payload["stderr"]:
        print(line)
    return 0


def _one_line(action: str, result: dict[str, Any]) -> str:
    if result.get("ok"):
        return f"{action}: ok ({result.get('label')})"
    return f"{action}: failed — {result.get('error') or result}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kdna-work-service",
        description="Run or manage the kdna work server as a background service.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser, *, state: bool = True) -> None:
        p.add_argument("--label", default=launchd.DEFAULT_LABEL)
        p.add_argument("--home", default=None, help="override $HOME (tests)")
        if state:
            p.add_argument("--state-dir", default=None, help="state directory (default: platform)")
        p.add_argument("--json", action="store_true")

    run = sub.add_parser("run", help="run the server in the foreground (standalone)")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=launchd.DEFAULT_PORT)
    run.add_argument("--state-dir", default=None, help="state directory (default: platform)")
    run.add_argument("--cwd", default=None)
    run.add_argument("--model", default=None)
    run.add_argument("--mode", default=None, choices=["discuss", "plan", "interactive", "auto"])
    run.set_defaults(func=command_run)

    install = sub.add_parser("install", help="install + load the macOS LaunchAgent")
    common(install)
    install.add_argument("--port", type=int, default=launchd.DEFAULT_PORT)
    install.add_argument("--cwd", default=None)
    install.add_argument("--model", default=None)
    install.add_argument("--mode", default=None, choices=["discuss", "plan", "interactive", "auto"])
    install.add_argument("--server-bin", default=None, help="explicit kdna-work-server path")
    install.add_argument("--working-directory", default=None)
    install.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    install.add_argument("--no-at-login", action="store_true", help="do not RunAtLoad")
    install.add_argument("--no-restart", action="store_true", help="do not keep alive on crash")
    install.add_argument("--throttle", type=int, default=launchd.DEFAULT_THROTTLE_SECONDS)
    install.set_defaults(func=command_install)

    uninstall = sub.add_parser("uninstall", help="stop + remove the LaunchAgent")
    common(uninstall, state=False)
    uninstall.set_defaults(func=command_uninstall)

    status = sub.add_parser("status", help="service + state-owner snapshot")
    common(status)
    status.add_argument("--lifecycle", type=int, default=0, help="also print the last N events")
    status.set_defaults(func=command_status)

    for name, func in (("start", command_start), ("stop", command_stop), ("restart", command_restart)):
        p = sub.add_parser(name, help=f"{name} the LaunchAgent")
        common(p, state=False)
        p.set_defaults(func=func)

    logs = sub.add_parser("logs", help="tail the service logs")
    common(logs, state=False)
    logs.add_argument("--lines", type=int, default=40)
    logs.set_defaults(func=command_logs)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
