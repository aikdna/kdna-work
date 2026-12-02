"""C7 — the two legitimate shapes of an unattended subagent's ``run_shell``, as one contract.

An unattended subagent (scheduled / event / webhook work — and a spawned child, which has no
human in the loop) must run its shell commands in the isolated backend or not at all
(plan §4.5). That gives exactly two legitimate outcomes, and BOTH are first-class results:

* an isolated backend is present → the child MUST really run (the strong criterion stays: the
  command is mid-flight, the cancel is a real interrupt, the goal cascade sees a live child);
* no isolated backend is present → the product MUST refuse, by design, naming the reason
  (``coworker/tools/executor_policy.py::select_backend`` raises ``IsolationUnavailable``, the
  runner records it as a FAILED child, and ``coworker/tools/shell.py`` refuses the tool call) —
  and the command MUST NOT have run on the host.

What this module exists to prevent is the third, illegitimate outcome this gate used to fall into
on a runner with no container runtime: a child that failed within ~35ms (so the "poll RUNNING"
window missed it) reading as a red gate. Neither the refusal nor the real run may be skipped, and
neither may be loosened into "some failure happened".

The path a host takes is answered by the product's own decision function
(``policy_from_env`` + ``select_backend`` + the live ``probe_container_runtime``) — the same call
the child engine's preflight makes — never by this file's own guess about the machine.

``stubbed_runtime`` lets one machine cover BOTH paths: only the host probe and the sandbox
construction are replaced, while the decision, the executor policy, the child engine, the
interrupt path and the store stay the product's. Every caller prints that it is stubbed, so a run
against a stand-in can never be mistaken for a run against a real container runtime.
"""

from __future__ import annotations

import contextlib
import time
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

#: ``select_backend`` answers (plus the refusal) as names a caller can branch on.
PATH_ISOLATED = "isolated"
PATH_LOCAL_OPTIN = "local-optin"
PATH_REFUSED = "refused"

#: The product's own refusal contract, asserted literally. The prefix is what the subagent
#: runner writes into the FAILED child's timeline note (``coworker/subagents/runner.py``); the
#: reason sentence is ``select_backend``'s unattended refusal
#: (``coworker/tools/executor_policy.py``).
REFUSAL_PREFIX = "refused: isolated execution backend unavailable"
REFUSAL_REASON = "no container runtime available for an unattended path"


def unattended_path(policy: Any = None, probe: Any = None) -> tuple[str, str]:
    """Which legitimate path an unattended ``run_shell`` takes here, and why.

    Returns ``(PATH_ISOLATED | PATH_LOCAL_OPTIN | PATH_REFUSED, reason)``. The refused case is a
    return value, not an exception: refusing IS the expected product behaviour on a host with no
    container runtime, and the caller grades it.
    """
    from coworker.tools.executor_policy import (
        Backend,
        IsolationUnavailable,
        policy_from_env,
        select_backend,
    )

    policy = policy_from_env() if policy is None else policy
    try:
        decision = select_backend(policy, unattended=True, probe=probe)
    except IsolationUnavailable as exc:
        return PATH_REFUSED, str(exc)
    if decision.backend is Backend.CONTAINER:
        return PATH_ISOLATED, decision.reason
    # `local` for an unattended path only resolves when the policy explicitly opted in with a
    # recorded justification (see `BackendPolicy.__post_init__`), so the command still runs —
    # that is the opt-in shape, never a silent fallback.
    return PATH_LOCAL_OPTIN, decision.reason


@contextlib.contextmanager
def stubbed_runtime(*, available: bool, detail: str) -> Iterator[None]:
    """Force the product's backend decision for the duration of the block.

    Only two seams are replaced, both inside ``coworker/tools/executor_policy.py``'s namespace:

    * ``probe_container_runtime`` — the host probe ``select_backend`` resolves at call time, so
      the *decision* (and therefore the refusal) is still the product's own code path;
    * ``ContainerExecutor`` — the sandbox the policy starts lazily on first use. The stand-in is
      a plain ``LocalExecutor``, so the command really runs and a real interrupt really lands;
      only the isolation boundary is faked.

    ``available=False`` needs no stand-in at all: the refusal happens before a sandbox is built.
    """
    from coworker.tools import executor_policy as ep
    from coworker.tools.executor_container import ContainerRuntimeInfo
    from coworker.tools.shell import LocalExecutor

    real_probe = ep.probe_container_runtime
    real_executor = ep.ContainerExecutor

    def probe(*_args: Any, **_kwargs: Any) -> Any:
        return ContainerRuntimeInfo(
            available=available,
            name="stub-docker" if available else None,
            version="0.0-stub" if available else None,
            detail=detail,
        )

    def executor(*, cwd: Any, **_kwargs: Any) -> Any:
        return LocalExecutor(cwd=cwd)

    ep.probe_container_runtime = probe
    ep.ContainerExecutor = executor
    try:
        yield
    finally:
        ep.probe_container_runtime = real_probe
        ep.ContainerExecutor = real_executor


def await_running(
    store: Any,
    *,
    timeout: float = 15.0,
    interval: float = 0.05,
    exclude: Sequence[str] = (),
) -> Optional[dict]:
    """The first child in RUNNING, bounded in time (the state a cancel must catch).

    A dropped child never becomes RUNNING, so the caller's ``assert`` is the honest failure —
    this helper only decides *when* to stop looking.
    """
    from coworker.subagents.core import RUNNING

    skip = set(exclude)
    deadline = time.time() + timeout
    while True:
        for summary in store.list():
            subagent_id = summary["subagent_id"]
            if subagent_id in skip:
                continue
            record = store.get(subagent_id)
            if record and record["state"] == RUNNING:
                return record
        if time.time() >= deadline:
            return None
        time.sleep(interval)


def refusal_note(record: dict) -> Optional[str]:
    """The product's named refusal from the child's timeline, or None."""
    for entry in record.get("timeline") or []:
        note = entry.get("note") or ""
        if REFUSAL_PREFIX in note:
            return note
    return None


def assert_refused_by_design(record: dict, *, marker: Optional[Path] = None) -> str:
    """Grade the no-isolation path: FAILED *by design*, with the product's named reason.

    This is not "any failure passes": the child must be FAILED, the timeline must carry the
    product's own refusal sentence *and* its reason for having no isolated backend, nothing may
    have executed (no tool call, and — when ``marker`` is given — the command's own would-be side
    effect must be absent from the host). Returns the refusal note for the caller to print.
    """
    from coworker.subagents.core import FAILED

    assert record, "the refused child left no record"
    assert record["state"] == FAILED, (
        f"expected the child to be refused (FAILED), got {record['state']!r} — "
        "an unattended run_shell must never run outside the isolated backend"
    )
    note = refusal_note(record)
    assert note is not None, (
        "the child failed without the product's named refusal; timeline was: "
        f"{[entry.get('note') for entry in record.get('timeline') or []]}"
    )
    assert REFUSAL_REASON in note, (
        f"the refusal does not name why the isolated backend is unavailable: {note!r}"
    )
    assert record.get("tool_calls", 0) == 0, (
        f"the refused child still recorded {record.get('tool_calls')} tool call(s)"
    )
    if marker is not None:
        assert not Path(marker).exists(), (
            f"the refused command ran on the host after all ({marker} exists) — fail-closed is broken"
        )
    return note
