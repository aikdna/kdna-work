"""Project command isolation. No unconfined fallback and no inherited host secrets.

The macOS profile uses the OS's dyld bootstrap rules (not ``allow default``).
Project files and installed system runtimes are readable; only explicit working
roots are writable. Network access is absent except a host-assigned preview port.
The profile is installed by sandbox-exec before the persistent shell starts, so
child processes inherit it. Other platforms must use the existing container.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .executor_policy import IsolationUnavailable
from .shell import Executor, LocalExecutor

# Never allow /System wholesale: /System/Volumes/Data contains user data.
# Likewise /usr/local/etc and /opt/homebrew/etc can contain private service config.
SYSTEM_READ_ROOTS = (
    "/System/Library", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/usr/share",
    "/bin", "/sbin", "/Library/Apple", "/Library/Developer/CommandLineTools",
    "/opt/homebrew/bin", "/opt/homebrew/sbin", "/opt/homebrew/Cellar",
    "/opt/homebrew/opt", "/opt/homebrew/lib", "/opt/homebrew/share",
)

#: System TLS configuration, read-only. WF-34 (V's run `20260925T084302Z-c3bf9b36`,
#: 2026-09-25): without this the profile refuses `/private/etc/ssl/openssl.cnf`, so `curl` dies at
#: startup ("Auto configuration failed … Operation not permitted") and every health check that uses
#: it reports a failure that has nothing to do with the page being served. It is configuration
#: *data*, never a writable path, and it is already public system material.
SYSTEM_TLS_READ_PATHS = ("/private/etc/ssl", "/private/etc/openssl.cnf")

#: System MIME database, read-only. WF-34 ① (same V run, 2026-09-25): with the port open the page
#: still did not render — `python3 -m http.server` accepted the connection and then died inside the
#: request handler with `PermissionError: [Errno 1] Operation not permitted:
#: '/etc/apache2/mime.types'`, so the client saw "Empty reply from server". The reader is
#: `mimetypes.init()`, which consults these databases when it first needs a content type and
#: **re-raises a permission error** (only a missing file is ignored). Serving a file means reading
#: them; they are public configuration data, never writable, and no secret is reachable this way.
SYSTEM_MIME_READ_PATHS = (
    "/private/etc/mime.types",
    "/private/etc/apache2/mime.types",
    "/private/etc/apache/mime.types",
    "/private/etc/httpd/mime.types",
    "/usr/local/etc/mime.types",
)


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _close_owned_group(proc) -> None:
    """Terminate a freshly held process group, including a departed leader's children.

    The owner consumes this handle exactly once. Callers never reconstruct it from
    a saved PID; sandboxed descendants cannot change session or process group.
    """
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=.3)
    except subprocess.TimeoutExpired:
        pass
    # Waiting for the leader does not establish that its descendants exited.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=.3)
    except subprocess.TimeoutExpired:
        pass


def project_profile(
    workspace: Path,
    writable_roots: list[Path],
    *,
    preview_port: int | None = None,
    read_roots: list[Path] | None = None,
) -> str:
    """Generate a host-bound profile; every path has already been canonicalized.

    ``read_roots`` adds further read-only subtrees beyond the workspace (the general execution
    path passes the session's other granted folders here). The generator is shared on purpose:
    one profile shape means the project path and the general path cannot drift apart.
    """
    # WF-28 (2026-09-25, found by a live journey): a folder the user granted read-write must also be
    # *readable*. The general execution path passes the session's writable grants as
    # ``writable_roots`` and only non-writable ones as ``read_roots``; with the old formula a
    # granted folder landed in the write set but not in the read set, so `ls` / `cat` inside it
    # failed with "Operation not permitted" while write_file / read_file (host-side tools, no
    # sandbox) worked. Every writable root is readable by definition — add them in the one shared
    # generator so the two paths cannot drift.
    readable = [workspace, *(writable_roots or []), *(read_roots or [])]
    # SBPL path literals need UTF-8 bytes: JSON's ASCII \u escapes are not
    # Unicode path escapes in this language and deny the intended directory.
    read = " ".join(f"(subpath {json.dumps(str(p), ensure_ascii=False)})" for p in (*SYSTEM_READ_ROOTS, *readable))
    write = " ".join(f"(subpath {json.dumps(str(p), ensure_ascii=False)})" for p in writable_roots)
    # WF-34: system TLS config is read-only *data* the command line needs to start at all.
    tls = " ".join(f"(subpath {json.dumps(p)})" for p in SYSTEM_TLS_READ_PATHS)
    # WF-34 ①: and the MIME databases a server consults *per request*, not at startup.
    mime = " ".join(f"(subpath {json.dumps(p)})" for p in SYSTEM_MIME_READ_PATHS)
    # .git, .agents and .codex are also read-only to opaque scripts, not merely
    # to the shell command parser. Scratch directories carry no real credentials.
    protected = '(regex #"(^|/)[.](git|agents|codex)(/|$)")'
    profile = f'''(version 1)
(deny default)
(import "dyld-support.sb")
(allow process-exec process-fork)
(deny syscall-unix (syscall-number SYS_setsid SYS_setpgid))
(allow sysctl-read)
(allow file-read-metadata)
(allow file-read* file-map-executable {read} {tls} {mime})
(allow file-read* (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom") (literal "/private/etc/localtime"))
(allow file-write* (require-all (require-any {write}) (require-not {protected})))
(allow file-write-data (literal "/dev/null"))
'''
    if preview_port is not None:
        if not 1024 <= preview_port <= 65535:
            raise ValueError("invalid_project_preview_port")
        profile += f'(allow network-bind network-inbound (local ip "localhost:{preview_port}"))\n'
    return profile


class _MacShell(LocalExecutor):
    # Unknown completion must not enter the legacy group-close/respawn path.
    _restart_after_foreground_failure = False

    def __init__(self, *, profile: str, cwd: Path, env: dict[str, str]):
        self._project_profile = profile
        self._owned_group = None
        super().__init__(cwd=cwd, env=env, inherit_host_env=False, default_timeout=60)

    def _spawn(self) -> None:
        # LocalExecutor may restart an exited shell. Close the old group before
        # replacing its only retained handle, even if its leader already exited.
        self.close()
        super()._spawn()
        self._owned_group = self._proc

    def _spawn_argv(self, argv: list[str]) -> list[str]:
        return ["/usr/bin/sandbox-exec", "-p", self._project_profile, *argv]

    def run_background(self, command: str):
        return {"error": "project_background_requires_preview_tool"}

    def _close_foreground(self) -> None:
        # Only the retained Popen is safe to close here. After unknown completion
        # and reaping, never reuse its old PGID, even during later explicit close.
        # Descendant execution/effects remain unconfirmed; this channel stays blocked.
        self._owned_group = None
        try:
            self._proc.terminate()
        except (OSError, ValueError):
            pass
        self._reap_foreground_client()

    def close(self) -> None:
        proc, self._owned_group = self._owned_group, None
        if proc is not None:
            _close_owned_group(proc)


class ProjectExecutor(Executor):
    """Lazy, revocable shell scoped to one immutable project workspace."""
    def __init__(self, workspace, *, writable_roots=None, validator: Callable[[], object], container=None):
        self.workspace = Path(workspace).resolve(strict=True)
        self.writable_roots = [Path(p).resolve(strict=True) for p in (writable_roots or [self.workspace])]
        if not self.workspace.is_dir() or any(not p.is_dir() or not _under(p, self.workspace) for p in self.writable_roots):
            raise ValueError("project_authority_root_invalid")
        self.cwd = str(self.workspace)
        self._root_identities = {str(p): (p.stat().st_dev, p.stat().st_ino)
                                 for p in {self.workspace, *self.writable_roots}}
        self.validator = validator
        self._inner = None
        self._closed = False
        self._container = container
        self._runtime = self.writable_roots[0] / ".work-runtime"
        self._env = {"PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self._runtime / "home"),
                     "TMPDIR": str(self._runtime / "tmp"), "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        if container is None and (sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file()):
            raise IsolationUnavailable("project_isolation_unavailable: this project needs an isolated executor; no unrestricted local fallback")
        self.profile = project_profile(self.workspace, self.writable_roots)

    def check(self):
        if self._closed:
            raise IsolationUnavailable("project_authority_revoked")
        try:
            self.validator()
        except Exception:
            # The owner closes the preview during settlement. Never synchronously
            # submit a browser close from inside its own request callback.
            self._closed = True
            if self._inner is not None:
                self._inner.close()
            raise
        for name, identity in self._root_identities.items():
            path = Path(name)
            try:
                stat = path.stat()
                valid = path.resolve() == path and (stat.st_dev, stat.st_ino) == identity
            except OSError:
                valid = False
            if not valid:
                self._closed = True
                if self._inner is not None:
                    self._inner.close()
                raise IsolationUnavailable("project_authority_root_replaced")
        if Path(self.cwd).resolve() != Path(self.binding_cwd()).resolve():
            # binding_cwd can legitimately follow a shell cd, but never leave
            # this project's readable tree. The kernel remains the final gate.
            if not _under(Path(self.binding_cwd()).resolve(), self.workspace):
                raise IsolationUnavailable("project_working_directory_outside_scope")

    def _resolve(self):
        self.check()
        if self._inner is None:
            for name in ("home", "tmp"):
                target = self._runtime / name
                if not _under(target.resolve(), self.writable_roots[0]):
                    raise IsolationUnavailable("project_runtime_path_changed")
                target.mkdir(parents=True, exist_ok=True)
            self._inner = self._container or _MacShell(profile=self.profile, cwd=self.workspace, env=self._env)
        return self._inner

    def environment(self):
        # Do not start a shell just to create the exact command approval binding.
        from ..permissions import relevant_env
        return relevant_env(self._env) if self._inner is None else self._inner.environment()

    def binding_cwd(self):
        return self._inner.binding_cwd() if self._inner is not None else self.cwd

    def run(self, command, timeout=None):
        result = self._resolve().run(command, timeout=timeout)
        self.check()
        return result

    def run_background(self, command):
        self.check()
        return {"error": "project_background_requires_preview_tool"}

    def interrupt_now(self):
        if self._inner is not None:
            self._inner.interrupt_now()

    def interrupt(self):
        self.interrupt_now()

    def close(self):
        self._closed = True
        preview = getattr(self, "preview", None)
        if preview is not None:
            preview.close()
        if self._inner is not None:
            self._inner.close()
