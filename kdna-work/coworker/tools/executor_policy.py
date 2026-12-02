"""Which execution backend a session gets — and, for unattended paths, whether it runs at all.

Plan §4.5 / §7 stage 0: "unattended (scheduled / event / webhook) execution must never fall
back to local execution silently — it either uses the isolated backend or refuses with an
error." This module is that decision, as a small frozen policy object plus the functions the
real session paths call:

* :func:`select_backend` — returns a :class:`BackendDecision` (backend + reason + runtime
  version) or raises :class:`IsolationUnavailable`.
* :func:`policy_from_env` — the configured policy (env first, then the global ``config.toml``
  ``[executor]`` table), so a user can require/strictly forbid a backend without a code edit.
* :func:`build_executor` — eager builder (constructs the selected backend right away).
* :func:`build_policy_executor` — the builder the real call sites use
  (``coworker/agent.py::build_engine``, ``coworker/subagents/runner.py::build_task_engine``):
  a :class:`PolicyExecutor` that resolves the *decision* now (cheap runtime probe, so an
  unattended path with no runtime fails immediately) but only starts the sandbox on the
  session's first execution. A session that never runs a command never pays for one, and an
  interactive session whose isolated backend cannot start falls back to local **visibly**
  (the decision on the executor, the engine's audit record and the session record all carry
  the reason) instead of silently.

The policy has no switch that relaxes the hard floor (see ``coworker.risk``), and the only
way to run unattended work locally is an explicit opt-in *plus* a recorded justification.
"""

from __future__ import annotations

import logging
import os
import socket
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .executor_container import (
    DEFAULT_IMAGE,
    ContainerExecutor,
    ContainerRuntimeInfo,
    ContainerRuntimeUnavailable,
    ContainerStartError,
    NetworkPolicy,
    ResourceLimits,
    probe_container_runtime,
)
from .shell import Executor, LocalExecutor

logger = logging.getLogger("coworker.executor")

Probe = Callable[..., ContainerRuntimeInfo]


class Backend(str, Enum):
    CONTAINER = "container"
    LOCAL = "local"


class IsolationUnavailable(RuntimeError):
    """No isolated backend is available and the policy does not permit local execution."""


@dataclass(frozen=True)
class BackendPolicy:
    preferred: Backend = Backend.CONTAINER
    allow_interactive_local_fallback: bool = True
    allow_unattended_local_fallback: bool = False
    unattended_local_justification: str = ""
    image: str = DEFAULT_IMAGE
    network: NetworkPolicy = NetworkPolicy()
    limits: ResourceLimits = ResourceLimits()
    workspace_writable: bool = True

    def __post_init__(self) -> None:
        if self.allow_unattended_local_fallback and not self.unattended_local_justification.strip():
            raise ValueError(
                "allow_unattended_local_fallback requires unattended_local_justification: a "
                "fallback that runs scheduled work unisolated must be a recorded decision"
            )


@dataclass(frozen=True)
class BackendDecision:
    backend: Backend
    reason: str
    runtime: Optional[str] = None
    runtime_version: Optional[str] = None
    fell_back: bool = False
    unattended: bool = False
    # The required backend is not available and this path has no fallback: the session keeps
    # working (tools that don't execute are unaffected) but every execution is refused.
    refused: bool = False
    # Track G · G3 ②: when this decision is LOCAL, whether that local execution lands inside the
    # macOS sandbox we already own (the general path reuses the project profile). False means the
    # session runs with no OS sandbox — which is exactly what a status surface must be able to
    # say, so it is a field rather than an inference from the platform.
    sandboxed_local: bool = False
    # Track G · G3 ①: when the local path is sandboxed, what environment the sandboxed command
    # actually gets — the allowlist's keys, and the credential-shaped host names left out of it.
    # `None` means "not the sandboxed local path", so a reader cannot mistake an absent field for
    # "nothing was hidden".
    sandbox_env: Optional[dict[str, Any]] = None
    # WG-08: capabilities this sandbox refuses **by name** on this host (each with its measured
    # detail and the way forward). Empty means "measured, nothing missing" — `None` would be
    # indistinguishable from "not the sandboxed path", so this stays a tuple.
    sandbox_gaps: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend.value,
            "reason": self.reason,
            "runtime": self.runtime,
            "runtime_version": self.runtime_version,
            "fell_back": self.fell_back,
            "unattended": self.unattended,
            "refused": self.refused,
            "sandboxed_local": self.sandboxed_local,
            "sandbox_env": self.sandbox_env,
            "sandbox_gaps": [dict(gap) for gap in self.sandbox_gaps],
        }


def select_backend(
    policy: Optional[BackendPolicy] = None,
    *,
    unattended: bool = False,
    probe: Optional[Probe] = None,
) -> BackendDecision:
    """Decide the backend, or refuse. Never returns LOCAL for an unattended path unless the
    policy explicitly opted in with a justification (and says so in the reason).

    ``probe`` defaults to the live host probe, resolved at call time.
    """
    from .local_sandbox import local_env, sandbox_available

    policy = policy or BackendPolicy()
    probe = probe or probe_container_runtime
    # Track G · G3 ②: a LOCAL decision on a machine that can apply the macOS profile is not the
    # unconfined local path it used to be. The fact belongs in the decision (not only in the
    # executor that acts on it), so every reader — session record, status surface, audit — sees
    # the same answer to "was this session sandboxed?".
    sandboxed = sandbox_available()
    # What a sandboxed local command would see, and what the host keeps back. One call, so the
    # decision's own report cannot drift from the environment the executor will build.
    environment = local_env() if sandboxed else None
    sandbox_report = (
        {
            "mode": "whitelist+credential-veto",
            "inherit_host_env": False,
            "keys": sorted(environment.env),
            "dropped": list(environment.dropped),
            "refused": list(environment.refused),
        }
        if environment is not None
        else None
    )
    if policy.preferred is Backend.LOCAL:
        if unattended and not policy.allow_unattended_local_fallback:
            raise IsolationUnavailable(
                "unattended execution requires the isolated backend, and this policy prefers "
                "local execution without permitting an unattended local fallback"
            )
        return BackendDecision(
            backend=Backend.LOCAL,
            reason="local backend selected explicitly by policy",
            unattended=unattended,
            sandboxed_local=sandboxed,
            sandbox_env=sandbox_report,
        )

    info = probe()
    if info.available:
        return BackendDecision(
            backend=Backend.CONTAINER,
            reason=(
                f"container runtime {info.name} is available; isolation is the preferred "
                f"backend for every session"
            ),
            runtime=info.name,
            runtime_version=info.version,
            unattended=unattended,
        )

    if unattended:
        if policy.allow_unattended_local_fallback:
            return BackendDecision(
                backend=Backend.LOCAL,
                reason=(
                    f"unattended local fallback was explicitly enabled: "
                    f"{policy.unattended_local_justification} ({info.detail})"
                ),
                fell_back=True,
                unattended=True,
                sandboxed_local=sandboxed,
                sandbox_env=sandbox_report,
            )
        raise IsolationUnavailable(
            f"no container runtime available for an unattended path ({info.detail}); "
            f"refusing to fall back to local execution — scheduled/event/webhook work never "
            f"runs outside the isolated backend"
        )

    if not policy.allow_interactive_local_fallback:
        raise IsolationUnavailable(
            f"no container runtime available ({info.detail}) and interactive local fallback "
            f"is disabled by policy"
        )
    return BackendDecision(
        backend=Backend.LOCAL,
        reason=(
            f"container runtime unavailable ({info.detail}); falling back to local execution "
            f"for this interactive session, which is NOT isolated — the fallback is visible "
            f"here and in the session record"
            + (
                "; the macOS sandbox profile is applied to this local execution"
                if sandboxed
                else "; no OS sandbox is available on this host"
            )
        ),
        fell_back=True,
        unattended=False,
        sandboxed_local=sandboxed,
        sandbox_env=sandbox_report,
    )


def build_executor(
    policy: Optional[BackendPolicy] = None,
    *,
    cwd: str | Path,
    unattended: bool = False,
    probe: Optional[Probe] = None,
    **executor_kwargs: Any,
) -> Executor:
    """Build the executor the policy selects. Raises `IsolationUnavailable` rather than
    quietly handing back a local executor for unattended work."""
    policy = policy or BackendPolicy()
    decision = select_backend(policy, unattended=unattended, probe=probe)
    executor: Executor
    if decision.backend is Backend.CONTAINER:
        executor = ContainerExecutor(
            cwd=cwd,
            image=policy.image,
            network=policy.network,
            limits=policy.limits,
            workspace_writable=policy.workspace_writable,
            **executor_kwargs,
        )
    else:
        executor = LocalExecutor(cwd=cwd, **executor_kwargs)
    executor.backend_decision = decision  # type: ignore[attr-defined]
    return executor


# --------------------------------------------------------------------------- #
# Configured policy
# --------------------------------------------------------------------------- #

# Configuration surface (env var overrides the global `[executor]` table). Every key is
# optional; the built-in default is "container preferred", which is the plan's §4.5 shape.
_ENV_BACKEND = "KDNWORK_EXECUTOR_BACKEND"
_ENV_INTERACTIVE_FALLBACK = "KDNWORK_EXECUTOR_INTERACTIVE_FALLBACK"
_ENV_UNATTENDED_LOCAL = "KDNWORK_EXECUTOR_UNATTENDED_LOCAL"
_ENV_UNATTENDED_LOCAL_JUSTIFICATION = "KDNWORK_EXECUTOR_UNATTENDED_LOCAL_JUSTIFICATION"
_ENV_IMAGE = "KDNWORK_EXECUTOR_IMAGE"
# Resource / network shape of the sandbox (audit fix 2026-09-19 P1-5). These used to have
# no caller at all: `ResourceLimits(...)` and `NetworkPolicy(...)` existed and were honoured
# by `ContainerSpec.run_argv`, but nothing read them from `[executor]`, so a user writing
# `[executor] memory_mb = 2048` was silently ignored (the container kept the default shape).
_ENV_CPUS = "KDNWORK_EXECUTOR_CPUS"
_ENV_MEMORY_MB = "KDNWORK_EXECUTOR_MEMORY_MB"
_ENV_PIDS = "KDNWORK_EXECUTOR_PIDS"
_ENV_DISK_MB = "KDNWORK_EXECUTOR_DISK_MB"
_ENV_DISK_ENFORCEMENT = "KDNWORK_EXECUTOR_DISK_ENFORCEMENT"
_ENV_NETWORK = "KDNWORK_EXECUTOR_NETWORK"
_ENV_NETWORK_ALLOW_DESTINATIONS = "KDNWORK_EXECUTOR_NETWORK_ALLOW_DESTINATIONS"
_ENV_NETWORK_DNS_RESOLVERS = "KDNWORK_EXECUTOR_NETWORK_DNS_RESOLVERS"
_ENV_NETWORK_JUSTIFICATION = "KDNWORK_EXECUTOR_NETWORK_JUSTIFICATION"

_DISK_ENFORCEMENT_MODES = frozenset({"strict", "best_effort"})


def _as_bool(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"expected a boolean, got {value!r}")


def _as_positive_number(value: Any, *, key: str, cast: Any) -> Optional[Any]:
    """A positive number from config/env, an explicit ``None`` for "not set", else a loud
    ``ValueError``. Silent coercion is exactly what made the dead switches hard to notice."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        number = cast(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"[executor].{key} must be a number, got {value!r}") from exc
    if number <= 0:
        raise ValueError(f"[executor].{key} must be positive, got {value!r}")
    return number


def _as_destinations(value: Any, *, key: str) -> tuple[str, ...]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return ()
    if isinstance(value, str):
        items = [part.strip() for part in value.replace(",", " ").split()]
    elif isinstance(value, (list, tuple)):
        items = [str(part).strip() for part in value]
    else:
        raise ValueError(f"[executor].{key} must be a list of destinations, got {value!r}")
    return tuple(item for item in items if item)


def limits_from_settings(settings: Mapping[str, Any]) -> ResourceLimits:
    """The `[executor].{cpus,memory_mb,pids,disk_mb,disk_enforcement}` table as a
    :class:`ResourceLimits` (audit fix P1-5)."""
    enforcement = str(settings.get("disk_enforcement") or "strict").strip().lower()
    if enforcement not in _DISK_ENFORCEMENT_MODES:
        raise ValueError(
            "[executor].disk_enforcement must be 'strict' or 'best_effort', "
            f"got {enforcement!r}"
        )
    pids = _as_positive_number(settings.get("pids"), key="pids", cast=int)
    return ResourceLimits(
        cpus=_as_positive_number(settings.get("cpus"), key="cpus", cast=float),
        memory_mb=_as_positive_number(settings.get("memory_mb"), key="memory_mb", cast=int),
        # `pids` keeps its built-in default when the key is absent; the others stay unset
        # (unset means "do not pass the flag", not "no limit imposed").
        pids=ResourceLimits().pids if pids is None else pids,
        disk_mb=_as_positive_number(settings.get("disk_mb"), key="disk_mb", cast=int),
        disk_enforcement=enforcement,
    )


def network_from_settings(settings: Mapping[str, Any]) -> NetworkPolicy:
    """The `[executor].network*` table as a :class:`NetworkPolicy` (audit fix P1-5).

    No new leniency: the policy's own constructor still refuses `restricted` without
    destinations and `open` without a recorded justification.
    """
    mode = str(settings.get("network") or "none").strip().lower()
    if mode not in {"none", "restricted", "open"}:
        raise ValueError(f"[executor].network must be none/restricted/open, got {mode!r}")
    return NetworkPolicy(
        mode=mode,
        allow_destinations=_as_destinations(
            settings.get("network_allow_destinations"), key="network_allow_destinations"
        ),
        dns_resolvers=_as_destinations(
            settings.get("network_dns_resolvers"), key="network_dns_resolvers"
        ),
        justification=str(settings.get("network_justification") or ""),
    )


def policy_from_env(
    environ: Optional[Mapping[str, str]] = None,
    *,
    settings: Optional[Mapping[str, Any]] = None,
) -> BackendPolicy:
    """The configured backend policy: environment variables first, then the global
    ``[executor]`` table from ``config.toml``, then the built-in defaults.

    Recognised keys (env var / TOML key): ``backend`` = ``container|local``;
    ``interactive_fallback`` / ``unattended_local`` (bools) and
    ``unattended_local_justification`` (required with ``unattended_local``);
    ``image`` for the container image; and the sandbox shape —
    ``cpus`` / ``memory_mb`` / ``pids`` / ``disk_mb`` / ``disk_enforcement`` and
    ``network`` (+ ``network_allow_destinations``, ``network_dns_resolvers``,
    ``network_justification``). Every value is validated here: an unreadable or
    contradictory `[executor]` table raises instead of being silently ignored.
    """
    env = os.environ if environ is None else environ
    if settings is None:
        from ..config import executor_settings

        try:
            settings = executor_settings()
        except Exception:  # noqa: BLE001 — a broken config must not break session start
            logger.warning("could not read the [executor] config table", exc_info=True)
            settings = {}
    settings = settings or {}

    def pick(env_name: str, key: str) -> Any:
        value = env.get(env_name)
        return settings.get(key) if value is None else value

    backend_raw = str(pick(_ENV_BACKEND, "backend") or Backend.CONTAINER.value).strip().lower()
    if backend_raw in {"container", "docker", "podman", "isolated"}:
        preferred = Backend.CONTAINER
    elif backend_raw in {"local", "host", "none"}:
        preferred = Backend.LOCAL
    else:
        raise ValueError(
            f"{_ENV_BACKEND}/[executor].backend must be 'container' or 'local', "
            f"got {backend_raw!r}"
        )
    return BackendPolicy(
        preferred=preferred,
        allow_interactive_local_fallback=_as_bool(
            pick(_ENV_INTERACTIVE_FALLBACK, "interactive_fallback"), default=True
        ),
        allow_unattended_local_fallback=_as_bool(
            pick(_ENV_UNATTENDED_LOCAL, "unattended_local"), default=False
        ),
        unattended_local_justification=str(
            pick(_ENV_UNATTENDED_LOCAL_JUSTIFICATION, "unattended_local_justification")
            or ""
        ),
        image=str(pick(_ENV_IMAGE, "image") or DEFAULT_IMAGE),
        limits=limits_from_settings(
            {
                "cpus": pick(_ENV_CPUS, "cpus"),
                "memory_mb": pick(_ENV_MEMORY_MB, "memory_mb"),
                "pids": pick(_ENV_PIDS, "pids"),
                "disk_mb": pick(_ENV_DISK_MB, "disk_mb"),
                "disk_enforcement": pick(_ENV_DISK_ENFORCEMENT, "disk_enforcement"),
            }
        ),
        network=network_from_settings(
            {
                "network": pick(_ENV_NETWORK, "network"),
                "network_allow_destinations": pick(
                    _ENV_NETWORK_ALLOW_DESTINATIONS, "network_allow_destinations"
                ),
                "network_dns_resolvers": pick(
                    _ENV_NETWORK_DNS_RESOLVERS, "network_dns_resolvers"
                ),
                "network_justification": pick(
                    _ENV_NETWORK_JUSTIFICATION, "network_justification"
                ),
            }
        ),
    )


# --------------------------------------------------------------------------- #
# The executor the session paths actually get
# --------------------------------------------------------------------------- #


def roots_key(roots: Optional[list]) -> tuple[tuple[str, bool], ...]:
    """A comparison key for the roots a sandbox profile was built from (Track R · WF-32).

    Accepts exactly the shapes the sandbox builder accepts — ``(path, writable)`` pairs, the
    permission engine's dicts, and duck-typed ``RootDir``-likes — so "did the grants change?" is
    answered by value, not by list identity (the manager mutates one list in place and, before a
    conversation has context, may also rebind it).
    """
    key: list[tuple[str, bool]] = []
    for root in roots or ():
        if isinstance(root, dict):
            path, writable = root.get("path"), root.get("writable")
        elif isinstance(root, (tuple, list)) and len(root) >= 1:
            path = root[0]
            writable = root[1] if len(root) > 1 else True
        else:
            path = getattr(root, "path", root)
            writable = getattr(root, "writable", True)
        if path is None:
            continue
        key.append((str(Path(path).expanduser()), bool(writable)))
    return tuple(key)


class PolicyExecutor(Executor):
    """A policy-selected executor that starts the sandbox on first use.

    The decision (container vs local, and why) is made when the executor is built, so an
    unattended path with no container runtime is refused *before* a run starts. The isolated
    backend itself is created lazily: a session that never runs a command never starts a
    container, and a session that does pays for one container start, not one per command.

    Failure policy is the plan's §4.5 rule, enforced here rather than left to callers:

    * unattended — a sandbox that cannot start is an :class:`IsolationUnavailable`; local
      execution is never used unless the policy explicitly opted in with a justification;
    * interactive — a sandbox that cannot start is a **visible** fallback to local: the
      reason replaces the decision (``fell_back=True``) and is reported through
      ``on_decision``, the engine's audit record and the session record.
    """

    def __init__(
        self,
        *,
        cwd: str | Path,
        policy: Optional[BackendPolicy] = None,
        unattended: bool = False,
        probe: Optional[Probe] = None,
        preview_port: Optional[int] = None,
        on_decision: Optional[Callable[[BackendDecision], None]] = None,
        sandbox_roots: Optional[list] = None,
        roots_provider: Optional[Callable[[], Optional[list]]] = None,
        sandbox_env_extra: Optional[dict[str, str]] = None,
        **executor_kwargs: Any,
    ) -> None:
        self.policy = policy or BackendPolicy()
        self.unattended = bool(unattended)
        self.cwd = str(Path(cwd).expanduser().resolve())
        # Resolved at call time (not at import time) so a host/daemon probe can be
        # substituted — that is how the refusal paths are tested without a real sandbox.
        self._probe: Probe = probe or probe_container_runtime
        self._decision_listeners: list[Callable[[BackendDecision], None]] = (
            [on_decision] if on_decision is not None else []
        )
        self._decisions: list[BackendDecision] = []
        self._executor_kwargs = dict(executor_kwargs)
        # Track G · G3 ②: the permission engine's own resolved roots, handed in by the builder.
        # `None` keeps the pre-G3 shape (the workspace alone), so an embedder that has no engine
        # still gets a valid profile.
        #
        # Track R · WF-32 (2026-09-25, found by a live journey): the roots are a **live list**, not
        # a value. The session has one list and `manager.add_root` mutates it in place when a
        # folder is granted mid-conversation. Copying it here froze the profile's write/read set at
        # construction, so the grant answered `auto_allowed` while the next `ls`/`cat` inside that
        # folder still failed with `Operation not permitted` — until the backend restarted. Keep
        # the source (a callable is preferred when a caller can *rebind* its root list) and rebuild
        # the local backend whenever the roots it was built from no longer match.
        self._sandbox_roots = list(sandbox_roots) if sandbox_roots else None
        self._roots_source: Optional[Any] = roots_provider or sandbox_roots or None
        self._built_roots_key = roots_key(self._sandbox_roots)
        # A superseded local executor still owns a persistent shell that may be mid-command, so a
        # rebuild retires it here instead of killing it; `close()` is where they are released.
        self._retired: list[Executor] = []
        # WF-14: the project preview port, when a caller asked for one. The shared profile
        # generator can open exactly this port; without threading it here the sandboxed local
        # path had no network at all, so Work could start a preview server and never reach it.
        self._preview_port = preview_port
        # Extra variables the embedder explicitly wants inside the sandbox. The sandbox's own
        # allowlist still applies: a credential-shaped request is refused and named, never added.
        self._sandbox_env_extra = dict(sandbox_env_extra or {}) or None
        self._inner: Optional[Executor] = None
        self._refusal: Optional[str] = None
        # The decision is taken now (a cheap runtime probe), which is what lets an unattended
        # path know *before* the first command that it has no isolated backend at all.
        try:
            self._decision = select_backend(
                self.policy, unattended=self.unattended, probe=self._probe
            )
        except IsolationUnavailable as exc:
            if not self.unattended:
                raise
            # No fallback exists for this path: record the refusal and fail on use.
            self._refusal = str(exc)
            self._decision = BackendDecision(
                backend=self.policy.preferred,
                reason=str(exc),
                refused=True,
                unattended=True,
            )
        self._announce()
        if self._refusal is None and self._decision.backend is Backend.LOCAL:
            # Interactive fallback (or an explicit local policy): the sandboxed local executor
            # when this host can apply the macOS profile, otherwise the pre-Phase-0 LocalExecutor
            # — with the decision recording which of the two it was.
            self._inner = self._build_local(self._decision)
            self._adopt_local_gaps()

    def _adopt_local_gaps(self) -> None:
        """Put the sandbox's own refused capabilities onto the decision (WG-08).

        The probe lives with the executor (it needs the profile), so the fact is adopted here
        rather than guessed in `select_backend`. A changed decision is re-announced, exactly like a
        fallback: every listener and record sees the same answer to "what will this session refuse?"
        """
        from dataclasses import replace

        gaps = tuple(getattr(self._inner, "sandbox_gaps", ()) or ())
        if not gaps or gaps == tuple(self._decision.sandbox_gaps):
            return
        self._decision = replace(self._decision, sandbox_gaps=gaps)
        self._announce()

    def _build_local(self, decision: BackendDecision) -> Executor:
        """The local executor the current decision calls for (sandboxed when it says so)."""
        if getattr(decision, "sandboxed_local", False):
            from .local_sandbox import build_sandboxed_local_executor

            return build_sandboxed_local_executor(
                cwd=self.cwd, roots=self._sandbox_roots, preview_port=self._preview_port,
                env_extra=self._sandbox_env_extra, **self._executor_kwargs,
            )
        return LocalExecutor(cwd=self.cwd, **self._executor_kwargs)

    # -- live roots (Track R · WF-32) -------------------------------------------
    def _live_sandbox_roots(self) -> Optional[list]:
        """The permission engine's roots, read from the live source.

        A source that fails, or that answers nothing at all, keeps the last known-good set: the
        session's root list always carries its workspace, so a blank answer means "not ready"
        rather than "no roots" — and a sandbox profile must never be narrowed by a read error.
        """
        source = getattr(self, "_roots_source", None)
        if source is None:
            return self._sandbox_roots
        try:
            roots = source() if callable(source) else source
        except Exception:  # noqa: BLE001 — an unreadable source must not break execution
            logger.warning("sandbox roots source failed", exc_info=True)
            return self._sandbox_roots
        return roots or self._sandbox_roots

    def refresh_sandbox_roots(self) -> bool:
        """Put a root granted mid-conversation into the sandbox now (Track R · WF-32).

        Idempotent and cheap: it compares the roots the current backend was built from with the
        live ones and rebuilds only when they differ. The grant path calls it so "granted now" and
        "usable now" are the same moment, and `_resolve` calls it before every execution so a root
        that changed by any other route is picked up by the very next command rather than the next
        backend restart. Returns whether the backend was rebuilt.
        """
        if self._inner is None or self._refusal is not None:
            return False
        if not getattr(self._decision, "sandboxed_local", False):
            return False
        current = self._live_sandbox_roots()
        key = roots_key(current)
        if key == getattr(self, "_built_roots_key", None):
            return False
        self._sandbox_roots = current
        previous = self._inner
        self._inner = self._build_local(self._decision)
        self._built_roots_key = key
        self._adopt_local_gaps()
        if isinstance(previous, Executor):
            self._retired.append(previous)
        return True

    # -- policy state -----------------------------------------------------------
    @property
    def backend_decision(self) -> BackendDecision:
        return self._decision

    def decisions(self) -> list[BackendDecision]:
        """Every decision this executor made, in order (the initial one, then any fallback)."""
        return list(self._decisions)

    def add_decision_listener(
        self, listener: Callable[[BackendDecision], None]
    ) -> None:
        """Observe decision changes (the interactive fallback happens on first use)."""
        self._decision_listeners.append(listener)

    def capability_gap(self, command: str) -> Optional[dict[str, Any]]:
        """The measured gap for this command in the sandbox that would run it, or ``None``.

        WG-08 follow-up (Owner 摩擦预算 2026-09-25): the permission funnel asks this *before* it
        can decide to show a card, so a command that could only be refused stops interrupting the
        person. It answers from the **already-built** inner executor — the local fallback is built
        in ``__init__`` — and deliberately never resolves a container: a permission check must not
        start a container as a side effect, and a container backend has no such measurement, which
        is exactly the ``None`` that keeps today's behaviour.
        """
        inner = getattr(self, "_inner", None)
        measure = getattr(inner, "capability_gap", None)
        if not callable(measure):
            return None
        try:
            return measure(command)
        except Exception:  # noqa: BLE001 — an unmeasurable gap is a question, not a refusal
            return None

    @property
    def backend_name(self) -> str:
        return self._decision.backend.value

    @property
    def preview_port(self) -> Optional[int]:
        """The one loopback port this session's sandbox profile carries (Track R · WF-34 ①).

        Read-only on purpose: the number is decided when the session is built and the profile
        that allows it is derived from the same value, so a later caller can *report* the port
        (a session record, `session_info`, a preview tool) but cannot silently widen the profile.
        """
        return self._preview_port

    def session_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {"backend": self._decision.to_dict(), "resolved": False,
                                "preview_port": self._preview_port}
        inner = getattr(self, "_inner", None)
        if inner is not None:
            inner_info = getattr(inner, "session_info", None)
            info["resolved"] = True
            if callable(inner_info):
                info["executor"] = inner_info()
            else:
                info["executor"] = {"cwd": str(getattr(inner, "cwd", "")),
                                    "backend": getattr(inner, "backend_name", "local")}
        return info

    def _announce(self) -> None:
        previous = self._decisions[-1] if self._decisions else None
        self._decisions.append(self._decision)
        # The fallback is announced once. A *correction* to an already-announced decision
        # (`_adopt_local_gaps`) re-announces the decision but must not repeat the fallback warning:
        # the log line reports "this session fell back", which was already said, and a duplicated
        # warning reads like a second event. A later, genuinely different fallback still warns.
        if self._decision.fell_back and (
            previous is None
            or not previous.fell_back
            or previous.reason != self._decision.reason
        ):
            logger.warning("execution backend fallback: %s", self._decision.reason)
        for listener in self._decision_listeners:
            try:
                listener(self._decision)
            except Exception:  # noqa: BLE001 — reporting a decision never breaks a session
                logger.warning("execution-backend decision sink failed", exc_info=True)

    # -- resolution -------------------------------------------------------------
    def _resolve(self) -> Executor:
        if self._refusal is not None:
            # No local fallback, by policy: the refusal is the answer, every time it is asked.
            raise IsolationUnavailable(self._refusal)
        # WF-32: the roots are live, so check them here rather than trusting the build-time set.
        self.refresh_sandbox_roots()
        if self._inner is not None:
            return self._inner
        decision = self._decision
        assert decision.backend is Backend.CONTAINER  # LOCAL is built in __init__
        try:
            self._inner = ContainerExecutor(
                cwd=self.cwd,
                image=self.policy.image,
                network=self.policy.network,
                limits=self.policy.limits,
                workspace_writable=self.policy.workspace_writable,
                **self._executor_kwargs,
            )
        except (ContainerRuntimeUnavailable, ContainerStartError, OSError, ValueError) as exc:
            if self.unattended:
                # The probe answered `info` but the container could not start ("half-broken
                # runtime"). The refusal must be visible in the *recorded* decision too —
                # otherwise the session record said `backend=container, refused=false` while
                # every execution was actually refused (audit 2026-09-19 P1-6, PHASE0_WIRING §4a).
                self._refusal = (
                    f"the isolated backend could not start this session's sandbox ({exc}); "
                    f"refusing to run unattended work outside the isolated backend"
                )
                self._decision = BackendDecision(
                    backend=self.policy.preferred,
                    reason=self._refusal,
                    runtime=decision.runtime,
                    runtime_version=decision.runtime_version,
                    fell_back=False,
                    unattended=True,
                    refused=True,
                )
                self._announce()
                raise IsolationUnavailable(self._refusal) from exc
            from .local_sandbox import local_env, sandbox_available

            _env = local_env() if sandbox_available() else None
            _env_report = (
                {
                    "mode": "whitelist+credential-veto",
                    "inherit_host_env": False,
                    "keys": sorted(_env.env),
                    "dropped": list(_env.dropped),
                    "refused": list(_env.refused),
                }
                if _env is not None
                else None
            )
            self._inner = self._build_local(
                BackendDecision(backend=Backend.LOCAL, reason="", sandboxed_local=sandbox_available())
            )
            self._sandbox_roots = self._live_sandbox_roots()
            self._built_roots_key = roots_key(self._sandbox_roots)
            _gaps = tuple(getattr(self._inner, "sandbox_gaps", ()) or ())
            self._decision = BackendDecision(
                backend=Backend.LOCAL,
                reason=(
                    f"container runtime {decision.runtime or 'container'} was selected but "
                    f"the sandbox could not start ({exc}); falling back to local execution "
                    f"for this interactive session, which is NOT isolated — the fallback is "
                    f"visible here, in the engine's audit record and in the session record"
                    + (
                        "; the macOS sandbox profile is applied to this local execution"
                        if sandbox_available()
                        else "; no OS sandbox is available on this host"
                    )
                ),
                runtime=decision.runtime,
                runtime_version=decision.runtime_version,
                fell_back=True,
                unattended=False,
                sandboxed_local=sandbox_available(),
                sandbox_env=_env_report,
                sandbox_gaps=_gaps,
            )
            self._announce()
        return self._inner

    def binding_cwd(self) -> str:
        """The cwd the approval binding should name (host-side view — see ``Executor``)."""
        inner = self._inner
        if inner is None:
            return self.cwd
        hook = getattr(inner, "binding_cwd", None)
        return str(hook()) if callable(hook) else str(getattr(inner, "cwd", self.cwd))

    # -- Executor surface (delegating) ------------------------------------------
    def environment(self) -> dict[str, str]:
        return self._resolve().environment()

    def run(self, command: str, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._resolve().run(command, timeout=timeout)

    def run_background(self, command: str) -> dict[str, Any]:
        return self._resolve().run_background(command)

    def background_output(self, task_id: str) -> dict[str, Any]:
        return self._resolve().background_output(task_id)

    def background_kill(self, task_id: str) -> dict[str, Any]:
        return self._resolve().background_kill(task_id)

    def background_task(self, task_id: str) -> Any:
        # Observing an existing task must not resolve/start a backend. A policy
        # wrapper owns the same handle as its already-selected executor.
        return self._inner.background_task(task_id) if self._inner is not None else None

    def interrupt(self) -> None:
        if self._inner is not None:
            self._inner.interrupt()

    def interrupt_now(self) -> None:
        if self._inner is not None:
            hook = getattr(self._inner, "interrupt_now", None)
            if callable(hook):
                hook()

    def close(self) -> None:
        if self._inner is not None:
            self._inner.close()
        for retired in getattr(self, "_retired", ()):
            try:
                retired.close()
            except Exception:  # noqa: BLE001 — releasing one handle must not hide the others
                logger.warning("retired execution backend could not be closed", exc_info=True)
        self._retired = []


def allocate_preview_port() -> int:
    """Reserve one loopback port for a session's local preview (Track R · WF-34 ①).

    V's run `20260925T084302Z-c3bf9b36` had Work start a preview server in the general session
    path and get `PermissionError: [Errno 1] Operation not permitted` at `socket.bind()`: that
    path's macOS profile carried **no** network rule at all, because only the project path ever
    passed a `preview_port` (WF-14). The profile is built before any command runs, so the number
    has to exist up front and both sides have to agree on it.

    This reserves exactly one port and releases the socket immediately — it is a *permission*,
    not a listener: nothing is served until someone binds it. The address is `127.0.0.1`, so the
    profile can only ever name a loopback endpoint (`project_profile` writes
    `(local ip "localhost:<port>")`), and outbound network stays denied.
    """
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return int(reservation.getsockname()[1])


def build_policy_executor(
    policy: Optional[BackendPolicy] = None,
    *,
    cwd: str | Path,
    unattended: bool = False,
    probe: Optional[Probe] = None,
    on_decision: Optional[Callable[[BackendDecision], None]] = None,
    sandbox_roots: Optional[list] = None,
    roots_provider: Optional[Callable[[], Optional[list]]] = None,
    sandbox_env_extra: Optional[dict[str, str]] = None,
    **executor_kwargs: Any,
) -> PolicyExecutor:
    """Build the policy-selected executor real sessions use (see :class:`PolicyExecutor`).

    ``preview_port`` (keyword-only, forwarded to the class) is how a session hands its sandbox the
    one loopback port it may bind; see :func:`allocate_preview_port`.
    """
    return PolicyExecutor(
        cwd=cwd,
        policy=policy or BackendPolicy(),
        unattended=unattended,
        probe=probe,
        on_decision=on_decision,
        sandbox_roots=sandbox_roots,
        roots_provider=roots_provider,
        sandbox_env_extra=sandbox_env_extra,
        **executor_kwargs,
    )
