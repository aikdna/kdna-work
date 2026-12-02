#!/usr/bin/env python3
"""Run the existing visual gates in one owned, keyless POSIX process scope.

No product imports. Service/group leaders are deliberately NOT polled or waited
before group cleanup: their unreaped child PIDs reserve the process-group IDs.
Never use a persisted PID receipt, command-name match, or a port owner as a kill
target. ps/lsof are observations; only this invocation's Popen groups are owned.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


GATES = (
    ("Visual regression check (dual-theme)", "scripts/gui_visual_check.cjs"),
    ("Accessibility audit (axe-core)", "scripts/gui_axe_audit.cjs"),
    ("Full activation journey (dual-theme)", "scripts/gui_journey_check.cjs"),
)

# Liveness bound only, never a performance contract: a starved runner must not
# turn two trivial `git` calls into an unattributable TimeoutExpired before any
# evidence exists. The judgement below (exact source SHA + clean tree) is
# unchanged by this number, and a timeout still refuses.
CHECKOUT_PROBE_TIMEOUT = 60.0

# Liveness bound for read-only process/listener observations (`ps`/`lsof`).
# Heavy CI runner load (Playwright + Chromium + Vite) can stall a 3s probe;
# raising the bound and allowing one brief retry avoids spurious cleanup aborts
# while keeping ownership validation strict.
PROCESS_PROBE_TIMEOUT = 15.0
PROCESS_PROBE_ATTEMPTS = 2
PROCESS_PROBE_RETRY_DELAY = 0.2

# A failing gate is otherwise only "exit 1": its own log lives in the run
# directory, which is normally uploaded as an artifact. An exhausted artifact
# quota or a cancelled job must not make the reason unknowable, so the job log
# carries a bounded, token-redacted tail of that gate's log.
GATE_LOG_TAIL_LINES = 40
GATE_LOG_TAIL_BYTES = 8000


def gate_log_tail(path: Path, token: str = "") -> list[str]:
    """The last few lines of one gate log, capped and safe to print."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if token:
        text = text.replace(token, "<redacted>")
    lines: list[str] = []
    total = 0
    for line in text.splitlines()[-GATE_LOG_TAIL_LINES:]:
        line = line[:2000]
        total += len(line)
        if total > GATE_LOG_TAIL_BYTES:
            break
        lines.append(line)
    return lines


class Refusal(RuntimeError):
    """Messages contain only fixed diagnostic labels, never provider responses."""


class Cancellation:
    """Defer the Python exception until an explicit safe point in the parent.

    No OS signal mask is changed: exec children must receive ordinary TERM.
    The handler never raises between Popen creation and cleanup registration,
    or while a group is being stopped and its leader reaped.
    """

    def __init__(self):
        self.requested = False

    def request(self, _signum, _frame):
        self.requested = True

    def checkpoint(self):
        if self.requested:
            raise KeyboardInterrupt


def private_json(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
    path.chmod(0o600)


def _run_probe(argv: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    last_error: subprocess.TimeoutExpired | None = None
    for attempt in range(PROCESS_PROBE_ATTEMPTS):
        try:
            return subprocess.run(
                argv, capture_output=True, text=True,
                timeout=PROCESS_PROBE_TIMEOUT, check=check,
            )
        except subprocess.TimeoutExpired as exc:
            last_error = exc
            if attempt + 1 < PROCESS_PROBE_ATTEMPTS:
                time.sleep(PROCESS_PROBE_RETRY_DELAY)
    assert last_error is not None
    raise last_error


def process_table() -> dict[int, tuple[int, str]]:
    result = _run_probe(["ps", "-axo", "pid=,pgid=,stat="], check=True)
    return {int(pid): (int(group), state)
            for pid, group, state in (line.split() for line in result.stdout.splitlines())}


def listeners(port: int) -> set[int]:
    result = _run_probe(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"])
    if result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
        return set()
    if result.returncode != 0 or result.stderr.strip():
        raise Refusal("listener inventory unavailable")
    return {int(line) for line in result.stdout.split()}


def require_free(ports: tuple[int, ...]) -> None:
    # Refuse before spawning anything. The later ownership checks close the
    # check/bind race; a server winning that race is never adopted or stopped.
    for port in ports:
        if listeners(port):
            raise Refusal(f"port {port} is occupied; foreign process untouched")
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                raise Refusal(f"port {port} cannot be reserved") from None


def select_loopback_ports() -> tuple[int, int]:
    # Hold both bindings while asking the kernel for two different ports.
    # execute still checks for foreign listeners after these sockets are closed.
    with socket.socket() as backend, socket.socket() as frontend:
        backend.bind(("127.0.0.1", 0))
        frontend.bind(("127.0.0.1", 0))
        return backend.getsockname()[1], frontend.getsockname()[1]


class OwnedProcess:
    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str], log: Path):
        with log.open("xb") as output:
            self.child = subprocess.Popen(
                argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
            )
        self.name = log.stem
        self.reaped = False
        self.receipt: dict[str, object] = {"name": self.name, "pid": self.child.pid}

    def table(self) -> dict[int, tuple[int, str]]:
        rows = process_table()
        leader = rows.get(self.child.pid)
        if self.reaped or leader is None or leader[0] != self.child.pid:
            raise Refusal("owned unreaped group leader is unavailable; no signal sent")
        return rows

    def exited(self) -> bool:
        return "Z" in self.table()[self.child.pid][1]

    def require_listener(self, port: int) -> bool:
        rows = self.table()
        owners = listeners(port)
        if any(rows.get(pid, (None, ""))[0] != self.child.pid for pid in owners):
            raise Refusal(f"port {port} belongs to a foreign process; no request sent")
        if "Z" in rows[self.child.pid][1]:
            raise Refusal(f"{self.name} exited during startup")
        return bool(owners)

    def _signal_if_live(self, signum: int) -> bool:
        try:
            rows = self.table()  # also revalidates the strongly held, unreaped leader
        except subprocess.TimeoutExpired:
            # `ps` timed out under heavy runner load. Because `self.child` is our
            # unreaped `start_new_session=True` leader, its PID/PGID cannot be
            # recycled; verify group identity via kernel syscall before signalling
            # so cleanup still terminates the owned group instead of leaking orphans.
            if self.reaped:
                raise Refusal("owned unreaped group leader is unavailable; no signal sent") from None
            try:
                if os.getpgid(self.child.pid) != self.child.pid:
                    raise Refusal("owned unreaped group leader is unavailable; no signal sent") from None
            except ProcessLookupError:
                raise Refusal("owned unreaped group leader is unavailable; no signal sent") from None
            try:
                os.killpg(self.child.pid, signum)
            except (ProcessLookupError, PermissionError):
                return False
            return True
        if not any(group == self.child.pid and "Z" not in state
                   for group, state in rows.values()):
            return False
        try:
            os.killpg(self.child.pid, signum)
        except (ProcessLookupError, PermissionError):
            # A live member may exit between inventory and killpg. Darwin can
            # report EPERM for a group containing only zombies. Accept either
            # error only after fresh ownership validation and no live members.
            rows = self.table()
            if any(group == self.child.pid and "Z" not in state
                   for group, state in rows.values()):
                raise
            return False
        return True

    def finish(self) -> int:
        if self.reaped:
            if self.receipt.get("residual_count"):
                raise Refusal("previous cleanup retained residual processes")
            return int(self.receipt["exit_code"])
        # SIGCHLD is not ignored; the single parent retains this Popen strongly.
        # Even a dead leader remains an unreaped child, so no other group can
        # reuse its pid while TERM/KILL are delivered to its remaining children.
        self._signal_if_live(signal.SIGTERM)
        forced = False
        deadline = time.monotonic() + 12
        while True:
            rows = self.table()
            live = [pid for pid, (group, state) in rows.items()
                    if group == self.child.pid and "Z" not in state]
            if not live:
                break
            if time.monotonic() >= deadline:
                if forced:
                    raise Refusal("owned group did not stop within cleanup bound")
                forced = self._signal_if_live(signal.SIGKILL)
                deadline = time.monotonic() + 3
            time.sleep(0.05)
        code = self.child.wait(timeout=2)
        self.reaped = True
        deadline = time.monotonic() + 3
        while True:
            residual = [pid for pid, (group, _) in process_table().items()
                        if group == self.child.pid]
            if not residual or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        self.receipt.update(exit_code=code, forced=forced, residual_count=len(residual))
        if residual:
            raise Refusal("owned group has residual processes; no further signal sent")
        return code


def prepare_environment(root: Path, repo: Path, sha: str, ports: tuple[int, int]) -> dict[str, str]:
    backend_port, frontend_port = ports
    for name in ("state", "workspace", "scratch", "tmp", "cache", "logs"):
        (root / name).mkdir(mode=0o700)
    private_json(root / "wall-session.json", {})
    private_json(root / "state/prefs.json", {"scratch_base": str(root / "scratch")})
    backend = f"http://127.0.0.1:{backend_port}"
    # Reuse the existing live-environment no-model probe contract; never discover
    # a developer's local Ollama by falling back to its default port.
    private_json(root / "state/secrets.json", {"provider:ollama": {"base_url": backend}})
    token = secrets.token_hex(32)  # synthetic, per-run API auth; never logged
    env = {key: os.environ[key] for key in (
        "PATH", "LANG", "LC_ALL", "RUNNER_TRACKING_ID", "PLAYWRIGHT_BROWSERS_PATH",
    ) if key in os.environ}
    env.update(
        CI="true", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
        PYTHONPATH=str(repo / "kdna-work"), TMPDIR=str(root / "tmp"),
        COWORKER_STATE_DIR=str(root / "state"), COWORKER_API_TOKEN=token,
        KDNWORK_WALL_VAULT="file", KDNWORK_WALL_VAULT_FILE=str(root / "wall-session.json"),
        VITE_COWORKER_HTTP=backend, VITE_COWORKER_WS=backend.replace("http:", "ws:"),
        VITE_COWORKER_API_TOKEN=token, BACKEND_URL=backend, BACKEND_TOKEN=token,
        GUI_URL=f"http://127.0.0.1:{frontend_port}", CI_EXPECTED_SHA=sha,
        AUDIT_WORKSPACE=str(root / "workspace"), RUNNER_TEMP=str(root),
        GUI_VISUAL_OUT_EXT=str(root / "visual-evidence"),
        GUI_VISUAL_VITE_LOG=str(root / "logs/frontend.log"),
        GUI_VISUAL_BACKEND_LOG=str(root / "logs/backend.log"),
    )
    return env


def request_json(url: str, token: str | None = None) -> tuple[int, object]:
    headers = {"X-Kdna-Work-Token": token} if token else {}
    # Bypass ambient HTTP proxy discovery (including the OS proxy settings).
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=1) as response:
            return response.status, json.loads(response.read(65536))
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        return status, None  # never read, print or persist an error body


def ready(backend: OwnedProcess, frontend: OwnedProcess, env: dict[str, str],
          ports: tuple[int, int], cancellation: Cancellation) -> None:
    backend_port, frontend_port = ports
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        cancellation.checkpoint()
        back = backend.require_listener(backend_port)
        front = frontend.require_listener(frontend_port)
        if back and front:
            try:
                code, settings = request_json(env["BACKEND_URL"] + "/v1/settings", env["BACKEND_TOKEN"])
                mark_code, marker = request_json(env["GUI_URL"] + "/ci-build.json")
                if code == 200 and mark_code == 200:
                    if not isinstance(settings, dict) or settings.get("scratch_base") != str(Path(env["COWORKER_STATE_DIR"]).parent / "scratch") or settings.get("model_ready") is not False:
                        raise Refusal("backend isolated no-model settings mismatch")
                    if marker != {"sha": env["CI_EXPECTED_SHA"]}:
                        raise Refusal("frontend source fingerprint mismatch")
                    if request_json(env["BACKEND_URL"] + "/v1/settings")[0] != 401:
                        raise Refusal("backend authentication boundary missing")
                    wall_code, wall = request_json(env["BACKEND_URL"] + "/v1/wall/status", env["BACKEND_TOKEN"])
                    if wall_code != 200 or not isinstance(wall, dict) or wall.get("signed_in") is not False or wall.get("vault_unavailable") is not False:
                        raise Refusal("isolated empty file vault is not readable and signed out")
                    cancellation.checkpoint()
                    return
            except (OSError, ValueError, urllib.error.URLError):
                pass
        time.sleep(0.2)
    raise Refusal("owned services readiness timed out")


def frontend_script(root: Path, repo: Path, sha: str, port: int) -> Path:
    gui = repo / "kdna-work/surfaces/gui"
    # Keep the actual Vite config/plugins. Only run paths, listener and build
    # fingerprint are supplied here; no repo public/ file or shared /tmp log.
    script = root / "frontend.mjs"
    script.write_text(
        "import {createServer} from " + json.dumps((gui / "node_modules/vite/dist/node/index.js").as_uri()) + ";\n"
        "const server=await createServer(" + json.dumps({
            "root": str(gui), "configFile": str(gui / "vite.config.ts"),
            "envDir": str(root), "cacheDir": str(root / "cache"),
            "server": {"host": "127.0.0.1", "port": port, "strictPort": True},
        })[:-1] + ",plugins:[{name:'ci-build-fingerprint',configureServer(server){"
        "server.middlewares.use((req,res,next)=>{if(req.url!='/ci-build.json')return next();"
        "res.setHeader('Content-Type','application/json');res.end(" + json.dumps(json.dumps({"sha": sha})) + ");});}}]});\n"
        "await server.listen();\n", encoding="utf-8",
    )
    return script


def execute(repo: Path, root: Path, sha: str, node: str, ports: tuple[int, int]) -> int:
    backend_port, frontend_port = ports
    children: list[OwnedProcess] = []
    report: dict[str, object] = {"sha": sha, "stages": [],
                               "ports": {"backend": backend_port, "frontend": frontend_port},
                               "model_credentials": "NOT_INHERITED", "natural_task_acceptance": "NOT_RUN",
                               "cleanup_scope": "owned_process_groups",
                               "detached_descendant_cleanup": "NOT_VERIFIED"}
    exit_code = 1
    previous_signals = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    cancellation = Cancellation()

    def launch(argv: list[str], cwd: Path, name: str) -> OwnedProcess:
        cancellation.checkpoint()
        child = OwnedProcess(argv, cwd, env, root / "logs" / f"{name}.log")
        children.append(child)
        # The signal handler records intent only. Raise after this exact child
        # has a strong reference in the cleanup list, with no inherited mask.
        cancellation.checkpoint()
        return child

    try:
        for sig in previous_signals:
            signal.signal(sig, cancellation.request)
        env = prepare_environment(root, repo, sha, ports)
        cancellation.checkpoint()
        require_free(ports)
        backend = launch([sys.executable, "-m", "coworker.server.run", "--cwd", env["AUDIT_WORKSPACE"],
                          "--model", "", "--host", "127.0.0.1", "--port", str(backend_port)], root / "workspace", "backend")
        frontend = launch([node, str(frontend_script(root, repo, sha, frontend_port))],
                          repo / "kdna-work/surfaces/gui", "frontend")
        ready(backend, frontend, env, ports, cancellation)
        report["readiness"] = "owned_ports_source_keyless_state_empty_wall_verified"
        for index, (title, relative) in enumerate(GATES):
            cancellation.checkpoint()
            print(f"::group::{title}", flush=True)
            output = root / f"gate-{index + 1}-screenshots"
            stage: dict[str, object] = {"name": title, "script": relative,
                                      "output_path": str(output)}
            report["stages"].append(stage)
            try:
                if not backend.require_listener(backend_port) or not frontend.require_listener(frontend_port):
                    raise Refusal("owned listener lost before gate")
                # Every gate receives a fresh directory owned by this run. Never
                # discover, read or clear a checkout's historical default output.
                output.mkdir(mode=0o700)
                gate = launch([node, str(repo / relative), str(output)], repo, f"gate-{index + 1}")
                # Existing per-action/browser limits remain intact. The workflow's
                # original 45-minute job limit remains the outer interruption gate.
                while not gate.exited():
                    cancellation.checkpoint()
                    time.sleep(1)
                code = gate.finish()
                stage["exit_code"] = code
                cancellation.checkpoint()
                print(f"{title}: exit {code}; log retained in run directory", flush=True)
                if code != 0:
                    exit_code = code if 0 < code < 256 else 1
                    tail = gate_log_tail(root / "logs" / f"gate-{index + 1}.log",
                                         env.get("COWORKER_API_TOKEN", ""))
                    stage["log_tail_lines"] = len(tail)
                    print(f"{title}: last {len(tail)} log line(s), token redacted:", flush=True)
                    for line in tail:
                        print(f"  | {line}", flush=True)
                    break
            finally:
                print("::endgroup::", flush=True)
        else:
            exit_code = 0
    except (KeyboardInterrupt, SystemExit):
        report["interrupted"] = True
        exit_code = 130
    except Refusal as error:
        report["refusal"] = str(error)
        print(f"::error::{error}", flush=True)
    except Exception as error:
        report["failure_type"] = type(error).__name__
        print(f"::error::visual scope failed ({type(error).__name__}); body omitted", flush=True)
    finally:
        # Keep recording even the first cancellation received during cleanup.
        # The installed handler never raises, and finish has no checkpoint, so
        # repeated signals cannot interrupt ownership, reaping, or receipts.
        clean = True
        for child in reversed(children):
            try:
                child.finish()
            except Exception as error:
                child.receipt["cleanup_failure_type"] = type(error).__name__
                clean = False
        report["processes"] = [child.receipt for child in children]
        try:
            report["remaining_port_listeners"] = {str(port): len(listeners(port)) for port in ports}
            # A late foreign listener is recorded, never killed. It still prevents
            # an unqualified success/empty-port claim for this run.
            report["ports_clear"] = not any(report["remaining_port_listeners"].values())
        except Exception as error:
            report["port_check_failure_type"] = type(error).__name__
            clean = False
        report["cleanup"] = "CLOSED" if clean else "FAILED"
        if cancellation.requested:
            report["interrupted"] = True
            if exit_code == 0:
                exit_code = 130
        if not clean:
            print("::error::visual cleanup incomplete; evidence retained", flush=True)
            if exit_code == 0:
                exit_code = 1
        if not report.get("ports_clear", False) and exit_code == 0:
            print("::error::visual ports are not clear; no foreign process was stopped", flush=True)
            exit_code = 1
        report["exit_code"] = exit_code
        pending = root / ".result.pending.json"
        try:
            # Keep the first serialization private until the cancellation
            # handlers have handed control back to the caller. A first TERM
            # during json.dump or that handoff must not seal a zero receipt.
            private_json(pending, report)
        finally:
            for sig, previous in previous_signals.items():
                signal.signal(sig, previous)
        # Sample AFTER every nonraising owned handler is removed. A later
        # signal belongs to the caller (main installs raising handlers), so
        # it cannot silently set a flag after this final sample. No masking
        # is needed, and no child can inherit a changed signal mask.
        if cancellation.requested and (
            not report.get("interrupted") or exit_code == 0
        ):
            report["interrupted"] = True
            if exit_code == 0:
                exit_code = 130
            report["exit_code"] = exit_code
            corrected = root / ".result.cancelled.json"
            private_json(corrected, report)
            pending.unlink()
            pending = corrected
        # The final result appears only after serialization and handoff.
        # Signals after this publication are a new caller interruption;
        # the receipt is evidence of this completed scope, not future work.
        os.link(pending, root / "result.json")  # publish exclusively; never replace an old receipt
        pending.unlink()
    return exit_code


def verify_checkout(repo: Path, sha: str, timeout: float = CHECKOUT_PROBE_TIMEOUT,
                    run=subprocess.run) -> None:
    """Refuse unless this checkout is exactly `sha` and has no tracked change.

    The timeout is a liveness bound (see CHECKOUT_PROBE_TIMEOUT); slow, hanging
    and unavailable probes each get their own fixed refusal label so a future
    failure is attributable without printing a command body. `GIT_OPTIONAL_LOCKS`
    keeps the probe read-only: it never takes the index lock or rewrites the
    index, which is what made it wait behind a busy machine.
    """
    probe_env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        actual = run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True,
                     text=True, timeout=timeout, check=True, env=probe_env)
        dirty = run(["git", "diff", "--quiet", "HEAD"], cwd=repo, capture_output=True,
                    timeout=timeout, env=probe_env)
    except subprocess.TimeoutExpired:
        raise Refusal("checkout probe timed out") from None
    except (OSError, subprocess.SubprocessError):
        raise Refusal("checkout probe unavailable") from None
    if actual.stdout.strip() != sha or dirty.returncode != 0:
        raise Refusal("CI checkout differs from the declared source SHA")


def main() -> int:
    if os.name != "posix" or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise Refusal("POSIX child ownership with default SIGCHLD required")
    repo = Path(__file__).resolve().parents[1]
    sha = os.environ.get("GITHUB_SHA", "")
    temp = Path(os.environ.get("RUNNER_TEMP", ""))
    if not re.fullmatch(r"[a-fA-F0-9]{40,64}", sha) or not temp.is_absolute() or not temp.is_dir():
        raise Refusal("explicit CI source SHA and runner temp are required")
    for command in ("node", "ps", "lsof"):
        if not shutil.which(command):
            raise Refusal("required CI executable unavailable")
    # Evidence first: a refusal must leave a receipt for the upload step instead
    # of failing before the directory it would be read from exists.
    os.umask(0o077)
    root = Path(tempfile.mkdtemp(prefix="kdna-visual-", dir=temp.resolve()))
    print(f"visual CI evidence: {root}", flush=True)
    # This path alone is shared with later artifact upload steps; never a token/PID.
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as stream:
            stream.write(f"KDNWORK_VISUAL_EVIDENCE={root}\n")
    try:
        verify_checkout(repo, sha)
    except Refusal as error:
        # Fixed labels only; never a command body, token or PID.
        private_json(root / "refusal.json",
                     {"sha": sha, "stage": "checkout_probe", "refusal": str(error)})
        raise
    try:
        ports = select_loopback_ports()
    except OSError:
        reason = "could not allocate two loopback ports"
        private_json(root / "refusal.json", {"sha": sha, "stage": "port_selection", "refusal": reason})
        raise Refusal(reason) from None

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    return execute(repo, root, sha, str(Path(shutil.which("node")).resolve()), ports)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Refusal as error:
        print(f"::error::{error}", flush=True)
        raise SystemExit(1)
    except Exception as error:
        print(f"::error::visual scope setup failed ({type(error).__name__}); body omitted", flush=True)
        raise SystemExit(1)
