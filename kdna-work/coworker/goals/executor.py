"""W10.1 — real EXECUTE for the goal loop: the execution body is the C2
subagent system.

Upgrades C1's recorded EXECUTE to real execution without touching the state
machine: the executor runs subagents FIRST, then reports honestly through the
existing ``advance`` transitions.

Discipline inherited verbatim from C1 (Codex continuation rules):

* **double budget caps** — the goal's remaining tool-call budget clamps every
  package budget (``min(package, remaining)``), so subagents cannot burn
  through the goal contract;
* **budget-exhausted = EXHAUSTED, never DONE** (预算尽≠完成) — when nothing
  remains, the goal is advanced to EXHAUSTED by the machine itself;
* **VERIFY evidence standard unchanged** — for coding-type goals the evidence
  is a REAL subprocess exit code: the contract's ``verification_command``
  (element 2's executable form) is run in the workspace and its exit code is
  the evidence. No verification command → the record-style path is preserved
  (the caller supplies evidence manually), never fabricated.

Dispatch semantics:

* state PLAN  — first dispatch: subagents run and their consumption is recorded,
  then PLAN→EXECUTE and EXECUTE→VERIFY (carrying the evidence);
* state EXECUTE — re-dispatch after a rejection/failure: subagents run again,
  then EXECUTE→VERIFY without a second charge;
* any subagent EXHAUSTED / FAILED / REJECTED — the run is recorded and the
  consumption is still recorded, and the goal stays put: the main agent decides
  between re-dispatch and BLOCKED, subject to the updated remaining budget.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..permissions import hard_floor_refusal, is_credential_like
from ..subagents.core import ACCEPTED, COMPLETED
from ..subagents.runner import SubagentRunner
from .core import GoalStore
from ..satellites.retirement import is_retired_goal, retired_result


_VERIFY_TIMEOUT = 300  # seconds — a verification command must be a check, not a build
_SENSITIVE_ENV_PREFIXES = (
    "COWORKER_",
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
    "GOOGLE_",
    "DEEPSEEK_",
    "DASHSCOPE_",
    "AWS_",
    "AZURE_",
    "GITHUB_",
    "GH_",
    "HF_",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def execute_goal(
    *,
    store: GoalStore,
    runner: SubagentRunner,
    goal_id: str,
    packages: list[dict[str, Any]],
    verify_command: Optional[str] = None,
    executor: Optional[Any] = None,
) -> dict[str, Any]:
    """Run one EXECUTE round of ``goal_id`` over the given task packages.

    Returns ``{ok: True, goal, records, verify}`` on a fully accepted run,
    ``{ok: False, error, ...}`` when the run (or the goal) cannot proceed.
    """
    goal = store.get(goal_id)
    if goal is None:
        return {"ok": False, "error": f"no such goal: {goal_id}"}
    if is_retired_goal(goal, store.workspace):
        return retired_result()
    if goal.get("paused"):
        return {"ok": False, "error": "goal is paused — resume it first"}
    if goal["state"] not in ("PLAN", "EXECUTE"):
        return {
            "ok": False,
            "error": f"cannot execute from state {goal['state']} (need PLAN|EXECUTE)",
        }

    # Normal goals still require caller-supplied packages.
    if not packages:
        return {"ok": False, "error": "execute_goal needs at least one task package"}

    command = verify_command or goal["contract"].get("verification_command")
    if isinstance(command, str) and command.strip():
        refusal = hard_floor_refusal(command, cwd=str(store.workspace))
        if refusal is not None:
            return {
                "ok": False,
                "refused": True,
                "hard_floor": refusal.get("hard_floor"),
                "error": refusal["error"],
                "goal": goal,
            }

    # -- budget clamp: subagents eat the goal's remaining budget, never more -- #
    remaining = goal["budget"]["max_tool_calls"] - goal["usage"]["tool_calls"]
    if remaining <= 0:
        exhausted = store.advance(
            goal_id, "EXHAUSTED", note="tool-call budget exhausted before dispatch"
        )
        return {"ok": False, "exhausted": True, "goal": exhausted.get("goal"),
                "error": "tool-call budget exhausted (预算尽≠完成)"}

    # W10.4 scope guard (over-development defense line 1): when the goal's
    # contract enumerates acceptance_criteria, EVERY task package must declare
    # which criterion it serves. Unmapped work is refused whole and handed back
    # to the main agent to re-scope or park — the machine never silently
    # re-scopes (不映射≠自动搁置). Legacy goals without criteria stay unguarded.
    criteria = goal["contract"].get("acceptance_criteria")
    if criteria:
        criterion_ids = {c["id"] for c in criteria}
        unmapped = []
        for i, pkg in enumerate(packages):
            ref = (pkg.get("acceptance_ref") or "").strip()
            if not ref or ref not in criterion_ids:
                unmapped.append({
                    "package": i,
                    "description": pkg.get("description", ""),
                    "acceptance_ref": ref or None,
                    "known_criteria": sorted(criterion_ids),
                })
        if unmapped:
            return {
                "ok": False,
                "error": (
                    "scope guard (W10.4): every package must reference an "
                    "acceptance_criteria id — unmapped work is refused, never "
                    "silently re-scoped or auto-parked"
                ),
                "unmapped": unmapped,
                "goal": store.get(goal_id),
            }

    # Distribute the remaining budget across packages (sequentially, so the
    # SUM never exceeds it); a plan the goal cannot afford is refused whole.
    clamped: list[dict[str, Any]] = []
    left = remaining
    for pkg in packages:
        pkg = dict(pkg)
        budget = dict(pkg.get("budget") or {})
        requested = budget.get("max_tool_calls")
        share = min(requested, left) if isinstance(requested, int) else left
        if share <= 0:
            exhausted = store.advance(
                goal_id, "EXHAUSTED",
                note="remaining budget cannot cover the execution plan",
            )
            return {"ok": False, "exhausted": True, "goal": exhausted.get("goal"),
                    "error": "tool-call budget cannot cover the plan (预算尽≠完成)"}
        budget["max_tool_calls"] = share
        left -= share
        pkg["budget"] = budget
        pkg["goal_id"] = goal_id
        clamped.append(pkg)

    # -- run first, transition after: the machine only sees real numbers ----- #
    batch = runner.spawn_many(clamped)
    if not batch.get("ok"):
        return batch  # validation / compliance resolution refused the batch
    records = batch["records"]

    total_calls = sum(r.get("tool_calls") or 0 for r in records)
    succeeded = all(
        r.get("state") == COMPLETED and r.get("verdict") == ACCEPTED
        for r in records
    )

    # Persist completed work before verification can fail, be interrupted, or
    # terminate the process. Acceptance of children is not verification success.
    evidence: Optional[dict[str, Any]] = None
    command = verify_command or goal["contract"].get("verification_command")

    run = {
        "at": _now_iso(),
        "iteration": goal["iteration"],
        "subagents": [
            {
                "subagent_id": r.get("subagent_id"),
                "state": r.get("state"),
                "verdict": r.get("verdict"),
                "tool_calls": r.get("tool_calls"),
                "cost": r.get("cost") or {},
                "compliance_assets": r.get("compliance_assets", []),
                "deviations": r.get("deviations", []),
            }
            for r in records
        ],
        "verify": evidence,
        "outcome": "accepted" if succeeded else "not-accepted",
    }
    recorded = store.record_execution(goal_id, run, account_usage=True)
    if not recorded["ok"]:
        return {**recorded, "records": records}

    if succeeded and command:
        evidence = (
            _run_verification(command, runner.workspace, executor)
            if executor is not None
            else _run_verification(command, runner.workspace)
        )
        verified = store.record_execution_verification(
            goal_id, recorded["run"]["run_id"], evidence,
        )
        if not verified["ok"]:
            return {**verified, "records": records}

    if not succeeded:
        rejected = [
            f"{r.get('subagent_id')}({r.get('state')}/{r.get('verdict')})"
            for r in records
            if not (r.get("state") == COMPLETED and r.get("verdict") == ACCEPTED)
        ]
        return {
            "ok": False,
            "error": f"execution not accepted: {', '.join(rejected)}",
            "records": records,
            "goal": store.get(goal_id),
        }

    # -- honest transitions with the real numbers ----------------------------- #
    dispatched_from = goal["state"]
    if dispatched_from == "PLAN":
        entered = store.advance(
            goal_id, "EXECUTE",
            note=f"executed {len(records)} subagent(s)", tool_calls=total_calls,
            usage_recorded=True,
        )
        if not entered["ok"]:
            return entered

    # Consumption is durable before either transition, including on failure or
    # a transition refusal. The total remains useful for no-progress reporting.
    advanced = store.advance(
        goal_id, "VERIFY", evidence=evidence,
        usage_recorded=True,
    )
    if not advanced["ok"]:
        return advanced
    result = {"ok": True, "goal": advanced["goal"], "records": records,
              "verify": evidence}
    if evidence is None:
        # No verification command: VERIFY carries no evidence and the DONE gate
        # will still demand it — the evidence standard is never relaxed, and
        # callers may still drive the record-style path themselves.
        result["note"] = "no verification_command — DONE still requires evidence"
    return result


def _is_redacted_verification_env_key(name: str) -> bool:
    upper = (name or "").upper()
    if any(upper.startswith(prefix) for prefix in _SENSITIVE_ENV_PREFIXES):
        return True
    return is_credential_like(name)


def _sanitized_verification_env(host_env: Optional[dict[str, str]] = None) -> dict[str, str]:
    """Strip COWORKER_* and all API/credential variables before spawning verification."""
    source = dict(os.environ if host_env is None else host_env)
    return {
        key: value
        for key, value in source.items()
        if not _is_redacted_verification_env_key(key)
    }


def _executor_matches_workspace(executor: Any, workspace: Path) -> bool:
    raw_cwd = ""
    hook = getattr(executor, "binding_cwd", None)
    if callable(hook):
        try:
            raw_cwd = str(hook() or "")
        except Exception:  # noqa: BLE001
            raw_cwd = ""
    if not raw_cwd:
        raw_cwd = str(getattr(executor, "cwd", "") or "")
    if not raw_cwd:
        return True
    try:
        return Path(raw_cwd).expanduser().resolve() == workspace
    except OSError:
        return False


def _can_reuse_session_executor(executor: Any, workspace: Path) -> bool:
    """True when the session executor is workspace-aligned and enforces sanitized isolation."""
    if executor is None or not _executor_matches_workspace(executor, workspace):
        return False
    from ..tools.executor_container import ContainerExecutor
    from ..tools.executor_policy import Backend, PolicyExecutor
    from ..tools.local_sandbox import SandboxedLocalExecutor
    from ..tools.shell import LocalExecutor

    if isinstance(executor, PolicyExecutor):
        decision = executor.backend_decision
        if decision.refused:
            return True
        if decision.backend is Backend.CONTAINER or decision.sandboxed_local:
            return True
        return False
    if isinstance(executor, (SandboxedLocalExecutor, ContainerExecutor)):
        return True
    if isinstance(executor, LocalExecutor):
        env = getattr(executor, "_env", {}) or {}
        return not any(_is_redacted_verification_env_key(k) for k in env)
    # Custom/mock Executor passed explicitly by a caller or test.
    return hasattr(executor, "run")


def _build_verification_executor(workspace: Path) -> Any:
    """Build an ephemeral sandboxed/sanitized Executor for one verification command."""
    from ..tools.local_sandbox import build_sandboxed_local_executor, sandbox_available
    from ..tools.shell import LocalExecutor

    if sandbox_available():
        return build_sandboxed_local_executor(
            cwd=workspace,
            roots=[(workspace, True)],
            default_timeout=_VERIFY_TIMEOUT,
        )
    return LocalExecutor(
        cwd=workspace,
        env=_sanitized_verification_env(),
        inherit_host_env=False,
        default_timeout=_VERIFY_TIMEOUT,
    )


def _run_verification(
    command: str,
    workspace,
    executor: Optional[Any] = None,
) -> dict[str, Any]:
    """Run the contract's verification command inside a sandboxed, sanitized Executor."""
    ws = Path(workspace).expanduser().resolve()
    refusal = hard_floor_refusal(command, cwd=str(ws))
    if refusal is not None:
        return {
            "kind": "command",
            "command": command,
            "exit_code": None,
            "refused": True,
            "hard_floor": refusal.get("hard_floor"),
            "error": refusal["error"],
        }

    owned_executor = None
    active_executor = executor if _can_reuse_session_executor(executor, ws) else None
    try:
        if active_executor is None:
            owned_executor = _build_verification_executor(ws)
            active_executor = owned_executor
        result = active_executor.run(command, timeout=_VERIFY_TIMEOUT)
    except OSError as exc:
        return {"kind": "command", "command": command, "exit_code": None, "error": str(exc)}
    finally:
        if owned_executor is not None:
            try:
                owned_executor.close()
            except Exception:  # noqa: BLE001
                pass

    if not isinstance(result, dict):
        return {
            "kind": "command",
            "command": command,
            "exit_code": None,
            "error": "verification executor returned an invalid result",
        }
    if result.get("refused"):
        evidence: dict[str, Any] = {
            "kind": "command",
            "command": command,
            "exit_code": None,
            "refused": True,
            "error": str(
                result.get("error")
                or result.get("reason")
                or "verification command refused by executor"
            ),
        }
        if result.get("hard_floor"):
            evidence["hard_floor"] = result["hard_floor"]
        return evidence
    if result.get("timed_out"):
        return {
            "kind": "command",
            "command": command,
            "exit_code": None,
            "error": f"verification timed out after {_VERIFY_TIMEOUT}s",
        }
    if result.get("exit_code") is None and result.get("error"):
        return {
            "kind": "command",
            "command": command,
            "exit_code": None,
            "error": str(result["error"]),
        }
    output = str(result.get("output") or "")
    return {
        "kind": "command",
        "command": command,
        "exit_code": result.get("exit_code"),
        "stdout_tail": output[-500:],
        "stderr_tail": "",
    }
