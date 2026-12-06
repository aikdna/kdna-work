"""The general execution path, inside the sandbox we already owned (Track G · G3 ②).

`executor_policy` already refuses to *silently* hand an unattended session a local executor, and
names the interactive fallback in the decision — but the fallback itself was an unrestricted
`LocalExecutor`: on this machine the container runtime is unavailable, so **every interactive
session ran with no OS sandbox at all**, while a strict macOS profile existed and was wired only
to project sessions (`tools/project_executor.py`).

This module closes that gap with the same profile shape, not a second one. The semantics are the
owner-decided ones (2026-09-25) and are what make the reuse safe:

* **no network by default** — the profile is `deny default`, so outbound connections are refused
  unless a caller explicitly grants a local preview port, exactly as the project path and the
  container's `NetworkPolicy(mode="none")` default already behave;
* **writable scope is the permission engine's own roots** — the same list the path checks use
  (`roots[0]` as the base), so "inside the workspace" has one definition in the product;
* **no silent fallback** — where the sandbox cannot cover something it is *refused by name*, not
  run anyway. Today that is background execution: the profile denies `setsid`/`setpgid` (the
  project path denies it too, and the sample in the evidence pack shows `start_new_session=True`
  failing under the profile), and a background run that cannot start a new session would either
  fail opaquely or, worse, be tempted to run unconfined. It is refused with a reason instead.

Two limits are *named* here rather than implied, because a defence that implies coverage it does
not have is worse than no defence:

* the environment is still inherited (`LocalExecutor`'s default): a credential in the host
  environment is visible to a sandboxed command. The container path is the one that passes
  `inherit_host_env=False`; changing the local path's environment is a separate decision, so this
  unit reports it in the status payload instead of making it silently;
* a platform without the macOS tool, or a machine where applying the profile fails, keeps the
  pre-existing **visible and refusable** local fallback (the decision says `sandboxed_local` is
  false and the status text says the session is unisolated). It is not silently upgraded into a
  claim of isolation.
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from .project_executor import project_profile
from .shell import LocalExecutor

#: Where the macOS sandbox tool lives. Not looked up on PATH first: the profile is applied by the
#: host, and a `sandbox-exec` from an arbitrary PATH entry is not the OS's own tool.
SANDBOX_EXECUTABLE = "/usr/bin/sandbox-exec"

BACKGROUND_REFUSAL = (
    "background execution is refused by the sandboxed local fallback: the macOS profile denies "
    "setsid/setpgid, so a background task cannot start its own session — run it in the foreground "
    "or use the container backend instead of running it unconfined"
)

#: Host keys worth carrying into a sandboxed local command: locale and terminal only. Everything
#: else — PATH, HOME, TMPDIR — comes from this module's own defaults below, and **any name that
#: looks like a credential is vetoed** (`is_credential_like`, the same veto the container path
#: uses). The container's `_HOST_ENV_ALLOWLIST` is deliberately the same list.
LOCAL_ENV_ALLOWLIST = ("LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM")

#: Use the declared host runtime path rather than inheriting a host venv or user-runtime
#: PATH whose executables may fall outside the profile's read/execute roots. This is not the
#: container image's layout. An explicit `extra` PATH request can still override this default.
_FALLBACK_PATH = "/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


@dataclass(frozen=True)
class SandboxEnvironment:
    """The environment a sandboxed local command actually gets, and what was left behind.

    ``dropped`` and ``refused`` exist so the decision and the status surface can *say* what was
    hidden instead of the person having to guess why a variable is missing.
    """

    env: dict[str, str]
    dropped: tuple[str, ...] = ()   # credential-shaped host keys left out
    refused: tuple[str, ...] = ()   # credential-shaped keys a caller explicitly asked for


def _is_blocked_env_key(name: str) -> bool:
    from ..permissions import is_credential_like

    upper = (name or "").upper()
    return upper.startswith("COWORKER_") or is_credential_like(name)


def local_env(
    host_env: Optional[dict[str, str]] = None, extra: Optional[dict[str, str]] = None
) -> SandboxEnvironment:
    """Whitelist + credential veto for a *local* command (Track G · G3 ①'s first named limit).

    Same two rules as the container path — only allowlisted host names are copied, and a
    credential-shaped or `COWORKER_*` name is dropped even when asked for — but with
    host-shaped defaults, because the container's `PATH`/`HOME` describe an image that does
    not exist here.
    """
    host = dict(host_env if host_env is not None else os.environ)
    env: dict[str, str] = {
        "PATH": _FALLBACK_PATH,
        "TMPDIR": host.get("TMPDIR") or "/tmp",
        "TERM": "dumb",
    }
    if host.get("HOME"):
        env["HOME"] = host["HOME"]
    for key in LOCAL_ENV_ALLOWLIST:
        value = host.get(key)
        if value and not _is_blocked_env_key(key):
            env[key] = value
    dropped = tuple(sorted(key for key in host if _is_blocked_env_key(key)))
    refused: list[str] = []
    for key, value in (extra or {}).items():
        if _is_blocked_env_key(key):
            refused.append(key)
            continue
        env[key] = "" if value is None else str(value)
    return SandboxEnvironment(env=env, dropped=dropped, refused=tuple(sorted(refused)))


def sandbox_available() -> bool:
    """Whether this machine can apply the profile at all (macOS with the OS tool present)."""
    return sys.platform == "darwin" and Path(SANDBOX_EXECUTABLE).is_file()


def profile_digest(profile: str) -> str:
    """A stable short fingerprint of the exact bytes that will be applied."""
    return hashlib.sha256(profile.encode("utf-8")).hexdigest()[:16]


def _roots(pairs: Iterable[Any]) -> tuple[list[Path], list[Path]]:
    """Split the permission engine's resolved root pairs into (read-only extras, writable).

    The pairs come straight from `PermissionEngine.resolved_roots()`, so this module never forms
    its own opinion about what "the workspace" is.
    """
    read: list[Path] = []
    write: list[Path] = []
    for pair in pairs or ():
        if isinstance(pair, (tuple, list)):
            path, writable = pair[0], bool(pair[1]) if len(pair) > 1 else True
        else:
            # Duck-typed like `PermissionEngine._resolved_roots` does, so a `RootDir` and a
            # `(path, writable)` pair mean the same thing here as they do in the path checks.
            path = getattr(pair, "path", pair)
            writable = bool(getattr(pair, "writable", True))
        resolved = Path(path).expanduser().resolve()
        (write if writable else read).append(resolved)
    return read, write


class SandboxedLocalExecutor(LocalExecutor):
    """`LocalExecutor` with every shell spawn wrapped in the macOS sandbox profile.

    Only foreground execution is wrapped; `run_background` refuses by name (see
    :data:`BACKGROUND_REFUSAL`) rather than running a task whose session it cannot confine.
    """

    def __init__(self, *, profile: str, cwd: str | Path, **kwargs: Any) -> None:
        self._sandbox_profile = profile
        super().__init__(cwd=cwd, **kwargs)
        # WG-08: measure, per profile, which known capabilities this profile cannot carry on this
        # host (today: `git`). Measured by running the capability's own probe *inside* the profile,
        # cached per profile+cwd in `sandbox_capabilities` — never inferred from a platform guess.
        from .sandbox_capabilities import probe_capabilities

        self._sandbox_gaps = probe_capabilities(profile, cwd=self.cwd)

    @property
    def sandbox_gaps(self) -> list[dict[str, Any]]:
        """Capabilities this sandbox refuses by name (each with its measured detail)."""
        return [dict(gap) for gap in getattr(self, "_sandbox_gaps", ())]

    @property
    def sandbox_env(self) -> dict[str, Any]:
        """What the command's environment is, and what was left out of it."""
        keys = sorted(self._env)
        return {
            "mode": "whitelist+credential-veto",
            "inherit_host_env": False,
            "keys": keys,
            "dropped": list(getattr(self, "_sandbox_dropped", ())),
            "refused": list(getattr(self, "_sandbox_refused", ())),
        }

    def _spawn_argv(self, argv: list[str]) -> list[str]:
        return [SANDBOX_EXECUTABLE, "-p", self._sandbox_profile, *argv]

    def capability_gap(self, command: str) -> Optional[dict[str, Any]]:
        """The measured gap this command's head needs here, or ``None``.

        The same judgement :meth:`run` refuses on, exposed so the permission funnel can skip a
        card for a command that could only be refused (WG-08 follow-up, Owner 摩擦预算
        2026-09-25). One judgement, two callers — a second copy could drift.
        """
        from .sandbox_capabilities import command_capability

        needed = command_capability(command)
        if needed is None:
            return None
        for gap in getattr(self, "_sandbox_gaps", ()):
            if gap.get("capability") == needed:
                return dict(gap)
        return None

    def run(self, command: str, timeout: Optional[float] = None) -> dict[str, Any]:
        """Refuse a command whose head needs a capability this profile cannot carry (WG-08).

        Fail closed: the command does not run, nothing is handed to an unsandboxed path, and the
        refusal carries the *measured* reason plus the way forward. Everything else is unchanged.
        """
        from .sandbox_capabilities import refusal_payload

        gap = self.capability_gap(command)
        if gap is not None:
            return refusal_payload(command, self.cwd, gap)
        return super().run(command, timeout=timeout)

    def run_background(self, command: str) -> dict[str, Any]:
        return {
            "command": command,
            "cwd": self.cwd,
            "error": "sandbox_background_refused",
            "reason": BACKGROUND_REFUSAL,
            "refused": True,
        }

    def session_info(self) -> dict[str, Any]:
        info = super().session_info() if hasattr(super(), "session_info") else {}
        info.update(
            {
                "backend": "macos-sandbox",
                "sandbox_profile_digest": profile_digest(self._sandbox_profile),
                "environment": self.sandbox_env,
                "refused_capabilities": self.sandbox_gaps,
            }
        )
        return info


def build_sandboxed_local_executor(
    *,
    cwd: str | Path,
    roots: Optional[Iterable[Any]] = None,
    preview_port: Optional[int] = None,
    env_extra: Optional[dict[str, str]] = None,
    **executor_kwargs: Any,
) -> SandboxedLocalExecutor:
    """Build the sandboxed local executor for one session.

    ``roots`` are the permission engine's resolved ``(path, writable)`` pairs: writable entries
    become the profile's write set and non-writable entries its extra read set. ``preview_port``
    is the only network the profile can carry, and a caller must ask for it explicitly.

    The command's environment is a **whitelist plus a credential veto** and never the host's: the
    pre-G3 fallback handed a sandboxed command every host variable, so a credential in the
    environment stayed visible inside the sandbox. ``env_extra`` is how a caller asks for more —
    and a credential-shaped request is refused and named rather than honoured.
    """
    read_only, writable = _roots(roots or ())
    workspace = Path(cwd).expanduser().resolve()
    if workspace not in writable:
        writable.insert(0, workspace)
    profile = project_profile(
        workspace,
        writable,
        preview_port=preview_port,
        read_roots=[p for p in read_only if p != workspace],
    )
    environment = local_env(executor_kwargs.pop("host_env", None), env_extra)
    executor_kwargs.pop("env", None)  # the sandbox's environment wins; a caller cannot bypass it
    executor = SandboxedLocalExecutor(
        profile=profile, cwd=workspace, env=environment.env, inherit_host_env=False,
        **executor_kwargs,
    )
    executor._sandbox_dropped = environment.dropped  # type: ignore[attr-defined]
    executor._sandbox_refused = environment.refused  # type: ignore[attr-defined]
    return executor
