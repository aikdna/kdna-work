"""Container (Docker/Podman) execution backend — phase 0 of the 2026-09-18 upgrade plan.

`LocalExecutor` runs commands on the host behind an approval gate. This module adds the
other half of the plan's §4.5 pair: **isolation**, so that "should this run?" and "what can
it touch?" are answered independently. One long-lived container per session:

* the workspace is bind-mounted (path + writability are configuration);
* the container root filesystem is read-only, with bounded tmpfs for `/tmp` and `$HOME`, so
  "out of bounds" writes fail even inside the container;
* CPU / memory / pid / disk limits are declared per session;
* the network is off by default (`--network none`); "open" is an explicit, recorded
  decision and "restricted" installs an in-container destination allowlist or refuses to
  start — it never degrades to an open network silently;
* the execution environment is a positive whitelist of *non-credential* variables, so model
  / provider credentials never enter the execution process;
* cwd and installed packages persist across tool calls because the shell REPL lives inside
  the container for the whole session;
* timeout / cancel / close signal the whole in-container process tree and `close()` removes
  the container, so nothing is left behind.

The same `{marker} {exit_code} {cwd}` trailer protocol as `LocalExecutor` is reused (the
REPL is a `docker exec`-attached bash), so the engine sees an identical result shape.

Not implemented here: a VM backend (the `Executor` interface stays the seam for one) and
multi-tenant container pools. A VM backend would sit next to this class, not replace it.
"""

from __future__ import annotations

import atexit
import os
import shlex
import shutil
import socket
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..permissions import is_credential_like
from .shell import _DEFAULT_TIMEOUT, _BackgroundTask, _hard_floor_refusal, LocalExecutor

DEFAULT_IMAGE = "python:3.12-slim"
CONTAINER_WORKSPACE = "/workspace"
CONTAINER_HOME = "/home/kdna"
_CONTAINER_PATH = (
    "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"
    f"{CONTAINER_HOME}/.local/bin"
)
_SHELL_PID_FILE = "/tmp/.kdna-exec-shell.pid"

# Host variables that may travel into the container. `PATH`/`TMPDIR` are deliberately NOT
# copied: host paths do not exist in the container namespace.
_HOST_ENV_ALLOWLIST = ("LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM")

_DEFAULT_CONTAINER_ENV = {
    "PATH": _CONTAINER_PATH,
    "HOME": CONTAINER_HOME,
    "LANG": "C.UTF-8",
    "TERM": "dumb",
    "TMPDIR": "/tmp",
    "PYTHONUNBUFFERED": "1",
    "PIP_NO_INPUT": "1",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "DEBIAN_FRONTEND": "noninteractive",
}

_RUNTIME_CANDIDATES = ("docker", "podman")
_LIVE_CONTAINERS: dict[str, str] = {}  # name -> runtime, cleaned up at interpreter exit


class ContainerRuntimeUnavailable(RuntimeError):
    """No usable container runtime: the caller must not fall back silently (see
    `executor_policy.IsolationUnavailable`)."""


class ContainerStartError(RuntimeError):
    """The runtime refused to create the session container as specified."""


@dataclass(frozen=True)
class ContainerRuntimeInfo:
    available: bool
    name: Optional[str]
    version: Optional[str]
    detail: str


@dataclass(frozen=True)
class Mount:
    host_path: str
    container_path: str
    writable: bool = True


@dataclass(frozen=True)
class NetworkPolicy:
    """Default is `none`. `open` needs a recorded reason; `restricted` needs destinations
    and is enforced by an in-container `iptables` allowlist (or the start is refused)."""

    mode: str = "none"
    allow_destinations: tuple[str, ...] = ()
    dns_resolvers: tuple[str, ...] = ()
    justification: str = ""

    def __post_init__(self) -> None:
        if self.mode not in {"none", "restricted", "open"}:
            raise ValueError(f"unknown network mode: {self.mode!r}")
        object.__setattr__(self, "allow_destinations", tuple(self.allow_destinations))
        object.__setattr__(self, "dns_resolvers", tuple(self.dns_resolvers))
        if self.mode == "none" and self.allow_destinations:
            raise ValueError("network mode 'none' cannot carry destinations")
        if self.mode == "restricted" and not self.allow_destinations:
            raise ValueError(
                "network mode 'restricted' requires at least one destination; a partial "
                "allowlist with no entries is an open network in disguise"
            )
        if self.mode == "open" and not str(self.justification).strip():
            raise ValueError(
                "network mode 'open' requires a recorded justification (who decided and why)"
            )

    @classmethod
    def none(cls) -> "NetworkPolicy":
        return cls()

    @classmethod
    def restricted(
        cls,
        destinations: list[str] | tuple[str, ...],
        *,
        dns_resolvers: list[str] | tuple[str, ...] = (),
        justification: str = "",
    ) -> "NetworkPolicy":
        return cls(
            mode="restricted",
            allow_destinations=tuple(destinations),
            dns_resolvers=tuple(dns_resolvers),
            justification=justification,
        )

    @classmethod
    def open(cls, justification: str) -> "NetworkPolicy":
        return cls(mode="open", justification=justification)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "allow_destinations": list(self.allow_destinations),
            "dns_resolvers": list(self.dns_resolvers),
            "justification": self.justification,
        }


@dataclass(frozen=True)
class ResourceLimits:
    cpus: Optional[float] = None
    memory_mb: Optional[int] = None
    pids: Optional[int] = 512
    disk_mb: Optional[int] = None
    # "strict": refusing to start is better than running without the declared disk bound.
    # "best_effort": start anyway, and report in session_info() that the bound was dropped.
    disk_enforcement: str = "strict"

    def to_dict(self) -> dict[str, Any]:
        return {
            "cpus": self.cpus,
            "memory_mb": self.memory_mb,
            "pids": self.pids,
            "disk_mb": self.disk_mb,
            "disk_enforcement": self.disk_enforcement,
        }


@dataclass
class ContainerEnvironment:
    """The result of whitelisting a host environment for container execution."""

    env: dict[str, str]
    dropped: tuple[str, ...] = ()  # credential-shaped host keys left behind
    refused: tuple[str, ...] = ()  # credential-shaped keys explicitly requested by config


@dataclass(frozen=True)
class ContainerSpec:
    """Everything that decides the container's isolation surface, as data."""

    name: str
    image: str
    runtime: str
    workspace: Mount
    env: dict[str, str] = field(default_factory=dict)
    network: NetworkPolicy = field(default_factory=NetworkPolicy)
    limits: ResourceLimits = field(default_factory=ResourceLimits)
    extra_mounts: tuple[Mount, ...] = ()
    read_only_root: bool = True
    container_user: Optional[str] = None
    tmpfs_size_mb: int = 512

    def run_argv(self, *, include_disk_limit: bool = True) -> list[str]:
        argv = [self.runtime, "run", "-d", "--rm", "--name", self.name,
                "--hostname", self.name]
        if self.read_only_root:
            argv += ["--read-only",
                     "--tmpfs", f"/tmp:rw,size={self.tmpfs_size_mb}m,mode=1777",
                     "--tmpfs", f"{CONTAINER_HOME}:rw,size={self.tmpfs_size_mb}m,mode=1777"]
        argv += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
        network_mode = {"none": "none", "open": "bridge", "restricted": "bridge"}[
            self.network.mode
        ]
        argv += ["--network", network_mode]
        if self.network.mode == "restricted":
            # Only the in-container destination allowlist needs this capability.
            argv += ["--cap-add", "NET_ADMIN"]
        if self.limits.pids:
            argv += ["--pids-limit", str(self.limits.pids)]
        if self.limits.cpus:
            argv += ["--cpus", _number(self.limits.cpus)]
        if self.limits.memory_mb:
            argv += ["--memory", f"{self.limits.memory_mb}m",
                     "--memory-swap", f"{self.limits.memory_mb}m"]
        if self.limits.disk_mb and include_disk_limit:
            argv += ["--storage-opt", f"size={self.limits.disk_mb}m"]
        if self.container_user:
            argv += ["--user", self.container_user]
        for mount in (self.workspace, *self.extra_mounts):
            spec = f"{mount.host_path}:{mount.container_path}"
            if not mount.writable:
                spec += ":ro"
            argv += ["-v", spec]
        argv += ["-w", self.workspace.container_path]
        for key in sorted(self.env):
            argv += ["-e", f"{key}={self.env[key]}"]
        argv += [
            "--entrypoint", "/bin/sh", self.image, "-c",
            "trap 'exit 0' TERM INT; while true; do sleep 3600; done",
        ]
        return argv

    def session_dict(self) -> dict[str, Any]:
        return {
            "backend": "container",
            "runtime": self.runtime,
            "image": self.image,
            "read_only_root": self.read_only_root,
            "container_user": self.container_user,
            "workspace": {
                "host": self.workspace.host_path,
                "container": self.workspace.container_path,
                "writable": self.workspace.writable,
            },
            "network": self.network.to_dict(),
            "limits": self.limits.to_dict(),
            "env_keys": sorted(self.env),
            "tmpfs_size_mb": self.tmpfs_size_mb if self.read_only_root else None,
        }


def _number(value: float | int) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else str(number)


def container_env(
    host_env: Optional[dict[str, str]] = None, extra: Optional[dict[str, str]] = None
) -> ContainerEnvironment:
    """Build the execution environment: a positive whitelist, then a credential veto.

    Two independent rules keep provider/model credentials out of the execution process:
    (1) only allowlisted names are copied from the host, and (2) any name that looks like a
    secret is dropped even when a caller asks for it — and reported so the caller can see
    the request was refused rather than silently ignored.
    """
    host_env = dict(host_env if host_env is not None else os.environ)
    env = dict(_DEFAULT_CONTAINER_ENV)
    for key in _HOST_ENV_ALLOWLIST:
        value = host_env.get(key)
        if value and not is_credential_like(key):
            env[key] = value
    dropped = tuple(sorted(key for key in host_env if is_credential_like(key)))
    refused: list[str] = []
    for key, value in (extra or {}).items():
        if is_credential_like(key):
            refused.append(key)
            continue
        env[key] = "" if value is None else str(value)
    return ContainerEnvironment(env=env, dropped=dropped, refused=tuple(sorted(refused)))


def client_env(host_env: Optional[dict[str, str]] = None) -> dict[str, str]:
    """Environment for the *host-side* runtime client (docker CLI).

    The client needs the host's docker context but has no business carrying credentials:
    credential-shaped names (`DOCKER_AUTH_CONFIG`, provider keys, ...) are removed. This is
    not the execution process — the container's environment comes from `container_env`.
    """
    return {
        key: value
        for key, value in dict(host_env if host_env is not None else os.environ).items()
        if not is_credential_like(key)
    }


def _sanitize(message: str, limit: int = 240) -> str:
    text = " ".join((message or "").split())
    return text[:limit]


def probe_container_runtime(
    preferred: Optional[str] = None, timeout: float = 20.0
) -> ContainerRuntimeInfo:
    """Is a container runtime usable right now? Never raises; the detail string is the
    diagnosis a test (or a user) reports instead of pretending."""
    candidates: list[str] = []
    for candidate in (preferred, os.environ.get("KDNWORK_CONTAINER_RUNTIME"),
                      *_RUNTIME_CANDIDATES):
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    failures: list[str] = []
    env = client_env()
    for candidate in candidates:
        executable = shutil.which(candidate)
        if not executable:
            failures.append(f"{candidate}: not on PATH")
            continue
        try:
            proc = subprocess.run(
                [executable, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True, text=True, timeout=timeout, env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            failures.append(f"{candidate}: {type(exc).__name__}")
            continue
        if proc.returncode == 0 and proc.stdout.strip():
            version = proc.stdout.strip().splitlines()[0]
            return ContainerRuntimeInfo(
                available=True, name=candidate, version=version,
                detail=f"{candidate} server reachable ({version})",
            )
        failures.append(f"{candidate}: {_sanitize(proc.stderr) or 'server not reachable'}")
    return ContainerRuntimeInfo(
        available=False, name=None, version=None,
        detail="; ".join(failures) or "no docker/podman CLI found",
    )


class ContainerExecutor(LocalExecutor):
    """A persistent shell inside a per-session container (see the module docstring)."""

    # Host-client exit cannot establish the lifetime of the in-container shell.
    # Never enter the legacy pid-file respawn path after completion is unknown.
    _restart_after_foreground_failure = False
    _foreground_cleanup_scope = "host_exec_client"

    def __init__(
        self,
        *,
        cwd: str | Path,
        image: str = DEFAULT_IMAGE,
        runtime: Optional[str] = None,
        container_workspace: str = CONTAINER_WORKSPACE,
        workspace_writable: bool = True,
        extra_mounts: tuple[Mount, ...] | list[Mount] = (),
        network: Optional[NetworkPolicy] = None,
        limits: Optional[ResourceLimits] = None,
        read_only_root: bool = True,
        container_user: Optional[str] = None,
        session_name: Optional[str] = None,
        env_extra: Optional[dict[str, str]] = None,
        host_env: Optional[dict[str, str]] = None,
        tmpfs_size_mb: int = 512,
        verify_workspace_mount: bool = True,
        default_timeout: float | None = None,
        max_output_chars: int = 20_000,
    ) -> None:
        host_workspace = str(Path(cwd).expanduser().resolve())
        if not Path(host_workspace).is_dir():
            raise ValueError(f"workspace directory does not exist: {host_workspace}")
        info = probe_container_runtime(runtime)
        if not info.available:
            raise ContainerRuntimeUnavailable(
                f"no usable container runtime ({info.detail}); refusing to execute without "
                f"isolation — an unattended path must not fall back to local execution"
            )
        self.cwd_host = host_workspace
        self._runtime = info.name or "docker"
        self.runtime_version = info.version
        environment = container_env(host_env, env_extra)
        self.env_report = {
            "keys": sorted(environment.env),
            "dropped_credentials": list(environment.dropped),
            "refused": list(environment.refused),
        }
        self._container_name = session_name or f"kdna-session-{uuid.uuid4().hex[:10]}"
        self._container_id: Optional[str] = None
        self._disk_limit_dropped = False
        self._network_enforcement = "none"
        self._atexit_registered = False
        self._verify_workspace_mount = verify_workspace_mount
        self._mount_verified: Optional[bool] = None
        self._spec = ContainerSpec(
            name=self._container_name,
            image=image,
            runtime=self._runtime,
            workspace=Mount(
                host_path=host_workspace,
                container_path=container_workspace,
                writable=workspace_writable,
            ),
            env=environment.env,
            network=network or NetworkPolicy.none(),
            limits=limits or ResourceLimits(),
            extra_mounts=tuple(extra_mounts),
            read_only_root=read_only_root,
            container_user=container_user,
            tmpfs_size_mb=tmpfs_size_mb,
        )
        self._container_workspace = container_workspace
        self._client_env = client_env()
        timeout_value = _DEFAULT_TIMEOUT if default_timeout is None else default_timeout
        # super().__init__ ends by calling self._spawn(), which starts the container.
        super().__init__(
            cwd=container_workspace,
            env=environment.env,
            inherit_host_env=False,
            default_timeout=timeout_value,
            max_output_chars=max_output_chars,
        )

    # -- container lifecycle ----------------------------------------------------
    @property
    def container_name(self) -> str:
        return self._container_name

    @property
    def container_id(self) -> Optional[str]:
        return self._container_id

    def session_info(self) -> dict[str, Any]:
        info = self._spec.session_dict()
        info.update(
            {
                "container_id": self._container_id,
                "container_name": self._container_name,
                "runtime_version": self.runtime_version,
                "cwd_host": self.cwd_host,
                "cwd_container": self.workspace_cwd,
                "env": self.env_report,
                "network_enforcement": self._network_enforcement,
                "disk_limit_dropped": self._disk_limit_dropped,
                "workspace_mount_verified": self._mount_verified,
            }
        )
        return info

    def _ensure_container(self) -> None:
        if self._container_id and self._container_running():
            return
        if self._container_id:
            self._container_id = None
        argv = self._spec.run_argv()
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, env=self._client_env, timeout=600
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ContainerStartError(f"{type(exc).__name__}: {exc}") from exc
        if proc.returncode != 0 and self._spec.limits.disk_mb:
            detail = _sanitize(proc.stderr)
            if self._spec.limits.disk_enforcement == "best_effort":
                # Report the dropped bound instead of pretending it was applied.
                proc = subprocess.run(
                    self._spec.run_argv(include_disk_limit=False),
                    capture_output=True, text=True, env=self._client_env, timeout=600,
                )
                if proc.returncode == 0:
                    self._disk_limit_dropped = True
            if proc.returncode != 0:
                raise ContainerStartError(_start_error_detail(self._runtime, detail, argv))
        if proc.returncode != 0:
            raise ContainerStartError(
                _start_error_detail(self._runtime, _sanitize(proc.stderr), argv)
            )
        self._container_id = proc.stdout.strip()
        _LIVE_CONTAINERS[self._container_name] = self._runtime
        if not self._atexit_registered:
            atexit.register(self._cleanup_at_exit)
            self._atexit_registered = True
        if self._spec.network.mode == "restricted":
            self._apply_network_allowlist()
        elif self._spec.network.mode == "open":
            self._network_enforcement = "open (explicitly justified)"
        else:
            self._network_enforcement = "none (no network interface)"
        if self._verify_workspace_mount:
            self._check_workspace_mount()

    def _check_workspace_mount(self) -> None:
        """Prove the workspace mount is real, in both directions.

        A container runtime that does not share the host path (colima's virtiofs mounts only
        the home directory by default; a remote docker daemon has no such path at all) leaves
        an *empty directory* in the container. Running the agent there would silently lose
        every file it writes, so the session is refused instead of pretending.
        """
        container_workspace = self._spec.workspace.container_path
        token = uuid.uuid4().hex
        marker_name = f".kdna-mount-check-{token}"
        host_marker = Path(self.cwd_host) / marker_name
        seen = ""
        try:
            host_marker.write_text(token, encoding="utf-8")
            seen = self._exec_in_container(
                f"cat {container_workspace}/{marker_name} 2>/dev/null || true"
            ).strip()
        except OSError as exc:
            self.close()
            raise ContainerStartError(
                f"cannot write a mount-check file in {self.cwd_host}: {exc}"
            ) from exc
        finally:
            try:
                host_marker.unlink()
            except OSError:
                pass
        if seen != token:
            self.close()
            raise ContainerStartError(
                f"the container cannot see the host workspace {self.cwd_host} — the runtime "
                f"does not share that path (it appears empty inside the container). Add the "
                f"path to the container runtime's file sharing, move the workspace under a "
                f"shared directory (colima shares $HOME), or use a runtime that shares it. "
                f"Refusing to run in a directory that is not the workspace."
            )
        if self._spec.workspace.writable:
            write_token = uuid.uuid4().hex
            write_name = f".kdna-write-check-{write_token}"
            self._exec_in_container(
                f"printf %s {write_token} > {container_workspace}/{write_name}"
            )
            host_written = Path(self.cwd_host) / write_name
            try:
                echoed = host_written.read_text(encoding="utf-8") if host_written.exists() else ""
                if echoed != write_token:
                    self.close()
                    raise ContainerStartError(
                        f"writes inside the container do not reach the host workspace "
                        f"{self.cwd_host}; refusing to run where the agent's output would be "
                        f"lost. The mounted path is not the host directory."
                    )
            finally:
                try:
                    host_written.unlink()
                except OSError:
                    pass
        self._mount_verified = True

    def _container_running(self) -> bool:
        try:
            proc = subprocess.run(
                [self._runtime, "inspect", "-f", "{{.State.Running}}", self._container_name],
                capture_output=True, text=True, env=self._client_env, timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return proc.returncode == 0 and proc.stdout.strip() == "true"

    def _apply_network_allowlist(self) -> None:
        policy = self._spec.network
        addresses: list[str] = []
        for destination in policy.allow_destinations:
            host = destination.split(":")[0]
            try:
                resolved = socket.getaddrinfo(host, None)
            except OSError as exc:
                self.close()
                raise ContainerStartError(
                    f"network restricted: cannot resolve {destination!r} "
                    f"({type(exc).__name__}); refusing to start with an unenforced network"
                ) from exc
            for entry in resolved:
                address = entry[4][0]
                if address not in addresses:
                    addresses.append(address)
        probe = self._exec_in_container("command -v iptables >/dev/null 2>&1 && echo yes || echo no")
        if "yes" not in probe:
            self.close()
            raise ContainerStartError(
                "network restricted: iptables is not available in this image, so a "
                "destination allowlist cannot be enforced; refusing to start rather than "
                "run with an open network (use an image that ships iptables, or "
                "NetworkPolicy.open with a recorded justification)"
            )
        rules = [
            "set -e",
            "iptables -P OUTPUT DROP",
            "iptables -A OUTPUT -o lo -j ACCEPT",
            "iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT",
        ]
        for address in addresses:
            rules.append(f"iptables -A OUTPUT -d {address} -j ACCEPT")
        for resolver in policy.dns_resolvers:
            rules.append(f"iptables -A OUTPUT -p udp -d {resolver} --dport 53 -j ACCEPT")
            rules.append(f"iptables -A OUTPUT -p tcp -d {resolver} --dport 53 -j ACCEPT")
        result = self._exec_in_container(" ; ".join(rules))
        # Verify what is actually installed: default-DROP plus at least one destination rule.
        listing = self._exec_in_container("iptables -S OUTPUT 2>/dev/null || true")
        if "-P OUTPUT DROP" not in listing or "-A OUTPUT -d" not in listing:
            self.close()
            raise ContainerStartError(
                "network restricted: the allowlist was not installed "
                f"({_sanitize(result) or _sanitize(listing)}); refusing to run unfiltered"
            )
        self._network_enforcement = f"iptables allowlist: {', '.join(addresses)}"

    def _exec_in_container(self, script: str, timeout: float = 60.0) -> str:
        try:
            proc = subprocess.run(
                [self._runtime, "exec", self._container_name, "/bin/bash", "-c", script],
                capture_output=True, text=True, env=self._client_env, timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return f"error: {type(exc).__name__}"
        return (proc.stdout or "") + (proc.stderr or "")

    @property
    def workspace_cwd(self) -> str:
        """The current cwd in *container* terms (self.cwd tracks the REPL's `$PWD`)."""
        return self.cwd

    def binding_cwd(self) -> str:
        """The host path the approval binding should name (see ``Executor.binding_cwd``).

        The workspace is bind-mounted, so ``/workspace/sub`` inside the container is
        ``<host workspace>/sub`` on the host — the same bytes. Binding the host path lets a
        post-approval re-hash notice that a workspace script was swapped, which a
        container-namespace path could not express.
        """
        cwd = str(self.cwd)
        prefix = str(self._container_workspace).rstrip("/")
        if cwd == prefix:
            return self.cwd_host
        if cwd.startswith(prefix + "/"):
            return str(Path(self.cwd_host) / cwd[len(prefix) + 1 :])
        return cwd

    # -- shell REPL inside the container ---------------------------------------
    def _spawn(self) -> None:
        self._ensure_container()
        self._kill_session_shell()
        argv = [self._runtime, "exec", "-i", "-w", self.cwd]
        if self._spec.container_user:
            argv += ["-u", self._spec.container_user]
        argv += [
            self._container_name, "/bin/bash", "-c",
            f'echo $$ > {_SHELL_PID_FILE}; exec /bin/bash',
        ]
        self._proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=self._client_env,
            start_new_session=True,
        )
        self._start_reader()

    def _kill_session_shell(self) -> None:
        """Drop a previous REPL (self-healing respawn), keeping the container and its
        installed packages: only the shell session is replaced. Pure bash builtins, so it
        works in slim images without `ps`/`pkill`."""
        self._exec_in_container(
            f"pid=$(cat {_SHELL_PID_FILE} 2>/dev/null); "
            '[ -n "$pid" ] && kill -TERM "$pid" 2>/dev/null; true',
            timeout=20,
        )

    def _close_foreground(self) -> None:
        # Only the exact held host exec-client is owned here. A saved in-container
        # PID is not a lifetime-bound identity, so do not signal that PID/tree or
        # remove the container. The failed foreground channel remains blocked.
        try:
            self._proc.terminate()
        except (OSError, ValueError):
            pass
        self._reap_foreground_client()

    def _interrupt(self) -> None:
        """SIGINT the in-container command tree, deepest processes first, so the REPL
        itself survives and can emit the trailer (the same contract as LocalExecutor)."""
        self._signal_tree(_SHELL_PID_FILE, "INT")

    def _signal_tree(self, pid_file: str, signal_name: str) -> None:
        self._exec_in_container(_signal_tree_script(pid_file, signal_name), timeout=20)

    # -- execution --------------------------------------------------------------
    def run_background(self, command: str) -> dict[str, Any]:
        refusal = _hard_floor_refusal(command, cwd=self.cwd)
        if refusal is not None:
            return refusal
        self._bg_counter += 1
        task_id = f"bg-{self._bg_counter}"
        pid_file = f"/tmp/.kdna-bg-{task_id}.pid"
        argv = [self._runtime, "exec", "-i", "-w", self.cwd]
        if self._spec.container_user:
            argv += ["-u", self._spec.container_user]
        argv += [
            self._container_name, "/bin/bash", "-c",
            f"echo $$ > {pid_file}; exec /bin/bash -c {shlex.quote(command)}",
        ]
        try:
            task = _BackgroundTask(
                task_id, command, None, self._client_env, argv=argv,
                spawn_kwargs={"start_new_session": True},
            )
        except OSError as exc:
            return {"error": f"failed to start background task: {exc}"}
        task.pid_file = pid_file  # type: ignore[attr-defined]
        self._bg_tasks[task_id] = task
        return {
            "task_id": task_id,
            "command": command,
            "status": "running",
            "note": "use shell_task_output to read its output, shell_task_kill to stop it",
        }

    def background_kill(self, task_id: str) -> dict[str, Any]:
        task = self._bg_tasks.get(task_id)
        if task is None:
            return {"error": f"unknown task: {task_id}"}
        pid_file = getattr(task, "pid_file", "")
        if pid_file:
            # Kill the in-container process tree first, then the client that reads it.
            self._signal_tree(pid_file, "TERM")
        return {"task_id": task_id, **task.kill()}

    def __del__(self) -> None:  # pragma: no cover - best-effort safety net
        try:
            if getattr(self, "_container_id", None):
                self.close()
        except Exception:
            pass

    def close(self) -> None:
        """End the session: remove the container (killing every process inside it) and stop
        the host-side exec client. Idempotent."""
        name = getattr(self, "_container_name", None)
        runtime = getattr(self, "_runtime", None)
        if name and runtime and getattr(self, "_container_id", None):
            try:
                subprocess.run(
                    [runtime, "rm", "-f", name],
                    capture_output=True, text=True, env=getattr(self, "_client_env", None),
                    timeout=120,
                )
            except (OSError, subprocess.SubprocessError):
                pass
            self._container_id = None
            _LIVE_CONTAINERS.pop(name, None)
        proc = getattr(self, "_proc", None)
        if proc is not None:
            try:
                proc.terminate()
            except (OSError, ValueError):
                pass
        try:
            atexit.unregister(self._cleanup_at_exit)
        except Exception:
            pass

    def _cleanup_at_exit(self) -> None:  # pragma: no cover - process teardown
        try:
            if self._container_id:
                self.close()
        except Exception:
            pass


def _start_error_detail(runtime: str, detail: str, argv: list[str]) -> str:
    hint = ""
    if "credential" in detail.lower():
        hint = (
            " — the host docker CLI could not resolve a credential helper; the executor "
            "never needs registry credentials, so pre-pulling the image with a clean "
            "DOCKER_CONFIG or fixing ~/.docker/config.json resolves this"
        )
    image = argv[argv.index("--entrypoint") + 2] if "--entrypoint" in argv else "?"
    return f"{runtime} could not start the session container for image {image}: {detail}{hint}"


def _signal_tree_script(pid_file: str, signal_name: str) -> str:
    """Bash-only (no `ps`, no `pgrep`) walk of /proc that signals every descendant of the
    pid recorded in `pid_file`, deepest first. Pure builtins so it works in slim images."""
    return (
        f"pid=$(cat {pid_file} 2>/dev/null); "
        '[ -n "$pid" ] || exit 0; '
        'frontier="$pid"; all=""; '
        "for round in 1 2 3 4 5 6; do "
        '  family=""; '
        "  for d in /proc/[0-9]*; do "
        '    [ -r "$d/stat" ] || continue; '
        '    line=$(<"$d/stat"); rest=${line#*\\) }; '
        '    set -- $rest; child=${d#/proc/}; ppid=$2; '
        '    for f in $frontier; do '
        '      if [ "$ppid" = "$f" ]; then family="$family $child"; fi; '
        "    done; "
        "  done; "
        '  [ -n "$family" ] || break; '
        '  all="$all $family"; frontier="$family"; '
        "done; "
        f'set -- $all; for ((i=$#; i>=1; i--)); do kill -{signal_name} "${{!i}}" 2>/dev/null; done; '
        "true"
    )


def cleanup_leftover_containers() -> None:  # pragma: no cover - process teardown
    """Remove any session container this process still owns (module-level safety net)."""
    for name, runtime in list(_LIVE_CONTAINERS.items()):
        try:
            subprocess.run([runtime, "rm", "-f", name], capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
        _LIVE_CONTAINERS.pop(name, None)


atexit.register(cleanup_leftover_containers)
