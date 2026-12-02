"""C2 — spawn_subagent core: task-package contract + subagent store.

Implements Wave 10 §3.1/§3.4 (docs/wave10-council-and-goal-loop.md): the main
agent spawns configurable subagents — model × persona × skills × judgment
compliance × tools × budget × workspace — as internal execution units. The
user only ever faces the main agent (§2.2); subagents are observable records,
not conversation participants.

* **Task package** (``validate_package``): ``description`` is required; the
  tool grant is an explicit allow-list (default = read-only, writes hard-
  blocked); ``judgment_compliance`` asset refs must RESOLVE against the
  library or the spawn is refused (fail-closed, never silent skip).
* **Subagent record** (``SubagentStore``): file-first under
  ``.coworker/subagents/<subagent_id>.json`` (B2 precedent: inspectable,
  Drive-syncable, atomic writes). Lifecycle: SPAWNED → RUNNING →
  COMPLETED | FAILED | EXHAUSTED (budget-exhausted is never COMPLETED —
  预算尽≠完成), plus a separate REVIEW ``verdict`` (ACCEPTED | REJECTED):
  a subagent that ran fine can still be rejected for an uncited judgment
  deviation (打回).
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from ..satellites.retirement import (
    is_retired_subagent, reject_retired_subagent, refuse_retired,
)

SUBAGENTS_DIR = "subagents"

# The write/shell capabilities a task package may explicitly grant. Anything
# outside this list is refused at validation time — the grant surface is a
# closed set, not free-form (显式可撤销 task_rules, §7).
GRANTABLE_TOOLS = {
    "write_file",
    "replace_in_file",
    "run_shell",
}

DEFAULT_BUDGET = {"max_rounds": 10, "max_tool_calls": 50}

# Workspace isolation tiers (Wave 10 §3.4): shared = the main workspace;
# dir = an independent directory (explicit path or auto-created); git = a git
# worktree on its own branch (fail-closed when the workspace is not a repo —
# the isolation promise never degrades silently). An explicit ``workspace``
# path implies ``dir``.
ISOLATION_TIERS = ("shared", "dir", "git")

# Public general-path contract. Reserved server-only fields (kind, goal_id,
# satellite_attempt) are deliberately absent; executor supplies goal_id.
TASK_PACKAGE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "description": {"type": "string", "minLength": 1},
        "acceptance_ref": {"type": "string", "description": "Required when the goal lists acceptance_criteria: use one exact criterion id."},
        "model": {"type": "string"}, "persona": {"type": "string"},
        "skills": {"type": "array", "items": {"type": "string"}},
        "judgment_compliance": {"type": "array", "items": {
            "type": "object", "properties": {"asset_id": {"type": "string"}, "governs": {"type": "string"}},
            "required": ["asset_id"], "additionalProperties": False}},
        "tools": {"type": "object", "additionalProperties": False,
            "description": "Default read-only. Nonempty grant requires mode=auto; never grant unrelated tools.",
            "properties": {"grant": {"type": "array", "items": {"type": "string", "enum": sorted(GRANTABLE_TOOLS)}},
                           "mode": {"type": "string", "enum": ["plan", "auto"]}}},
        "budget": {"type": "object", "additionalProperties": False,
            "description": "Set explicit small budgets for EACH package. An omitted max_tool_calls consumes all remaining goal budget before later packages.",
            "properties": {key: {"type": "integer", "minimum": 1} for key in DEFAULT_BUDGET}},
        "workspace": {"type": "string", "description": "An explicit directory implies isolation=dir; omit to use the goal workspace."},
        "isolation": {"type": "string", "enum": list(ISOLATION_TIERS)},
        "browser": {"type": "object", "properties": {"mode": {"type": "string", "enum": ["headless", "cdp"]},
                      "endpoint": {"type": "string"}}, "additionalProperties": False},
    },
    "required": ["description"],
}

# Subagent lifecycle states (distinct from the goal state machine — the goal
# loop only CONSUMES these outcomes, §4.2 execution-body generalization).
SPAWNED = "SPAWNED"
RUNNING = "RUNNING"
COMPLETED = "COMPLETED"
FAILED = "FAILED"
EXHAUSTED = "EXHAUSTED"  # budget-exhausted — never COMPLETED (预算尽≠完成)
CANCELLED = "CANCELLED"  # stopped by explicit user decision (W10.3) — the
# three "did not finish" states each keep their own name: EXHAUSTED = budget,
# FAILED = crash, CANCELLED = user.
TERMINAL_STATES = {COMPLETED, FAILED, EXHAUSTED, CANCELLED}

# REVIEW verdicts (two-gate compliance, §3.2): the deterministic format gate
# sets the first verdict; the main agent's semantic REVIEW may override it.
ACCEPTED = "ACCEPTED"
REJECTED = "REJECTED"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_package(package: dict[str, Any], library: Any = None) -> list[str]:
    """Return a list of problems (empty = valid).

    General-path validation: the package comes from an LLM/caller. It can never
    carry MCP privileges or a self-declared ``kind``.

    ``library`` (a KdnaLibrary) turns judgment-compliance resolution into a
    fail-closed gate: every referenced asset must exist in the library and be
    enabled. Without a library the refs are shape-checked only (unit contexts).
    """
    problems: list[str] = []
    if not isinstance(package, dict):
        return ["package must be an object"]
    if not (package.get("description") or "").strip():
        problems.append("missing required field: description")

    # D1: LLM self-declared kind never confers privilege; normalize drops it,
    # but we also reject it at validation time so tests can observe the refusal.
    if "kind" in package:
        problems.append("package must not declare 'kind' (privilege cannot be self-claimed)")

    # W-8b P0: satellite_attempt is a server-injected satellite-production
    # binding. A caller-declared value on the generic path is an authorization
    # spoof and must be rejected at validation time.
    if "satellite_attempt" in package:
        problems.append(
            "package must not declare 'satellite_attempt' "
            "(satellite privilege cannot be self-claimed)"
        )

    tools = package.get("tools")
    if tools is not None:
        if not isinstance(tools, dict):
            problems.append("tools must be an object")
        else:
            grant = tools.get("grant", [])
            mode = tools.get("mode", "plan")
            if not isinstance(grant, list):
                problems.append("tools.grant must be a list")
            else:
                # D1: mcp__* grants are never grantable on the general path.
                mcp_grants = [g for g in grant if isinstance(g, str) and g.startswith("mcp__")]
                if mcp_grants:
                    problems.append(f"tools.grant contains MCP grants on general path: {sorted(set(mcp_grants))}")
                unknown = sorted(set(grant) - GRANTABLE_TOOLS)
                if unknown:
                    problems.append(f"tools.grant contains ungrantable tools: {unknown}")
            if mode not in ("plan", "auto"):
                problems.append("tools.mode must be plan|auto")
            elif grant and mode != "auto":
                problems.append(
                    "tools.grant requires mode=auto (plan mode hard-blocks writes)"
                )

    budget = package.get("budget")
    if budget is not None:
        if not isinstance(budget, dict):
            problems.append("budget must be an object")
        else:
            for key in ("max_rounds", "max_tool_calls"):
                if key in budget and (
                    not isinstance(budget[key], int) or budget[key] <= 0
                ):
                    problems.append(f"budget.{key} must be a positive integer")

    compliance = package.get("judgment_compliance")
    if compliance is not None:
        if not isinstance(compliance, list):
            problems.append("judgment_compliance must be a list")
        else:
            for i, ref in enumerate(compliance):
                if not isinstance(ref, dict) or not (ref.get("asset_id") or "").strip():
                    problems.append(f"judgment_compliance[{i}] needs an asset_id")
                    continue
                if library is not None:
                    entry = _find_library_entry(library, ref["asset_id"])
                    if entry is None:
                        problems.append(
                            f"judgment_compliance[{i}] asset not in library "
                            f"(fail-closed): {ref['asset_id']}"
                        )
                    elif entry.get("state") == "disabled":
                        problems.append(
                            f"judgment_compliance[{i}] asset is disabled in the "
                            f"library (fail-closed): {ref['asset_id']}"
                        )

    skills = package.get("skills")
    if skills is not None and not isinstance(skills, list):
        problems.append("skills must be a list")

    isolation = package.get("isolation")
    if isolation is not None:
        if isolation not in ISOLATION_TIERS:
            problems.append("isolation must be shared|dir|git")
        elif isolation == "git" and package.get("workspace"):
            problems.append(
                "isolation=git isolates the main workspace itself — it takes "
                "no explicit workspace path"
            )
        elif isolation == "shared" and package.get("workspace"):
            problems.append(
                "an explicit workspace path implies isolation=dir, not shared"
            )
    return problems


def _find_library_entry(library: Any, asset_id: str) -> Optional[dict[str, Any]]:
    for entry in library.assets():
        if entry.get("asset_id") == asset_id:
            return entry
    return None


def normalize_package(package: dict[str, Any]) -> dict[str, Any]:
    """Fill defaults so downstream code sees the full contract shape. An
    explicit ``workspace`` path implies the ``dir`` isolation tier.

    D1: ``kind`` is NOT in the normalized shape — a self-declared kind is
    dropped and cannot produce privilege.
    """
    tools = package.get("tools") or {}
    workspace = package.get("workspace")
    isolation = package.get("isolation") or ("dir" if workspace else "shared")
    return {
        "description": package["description"],
        "model": package.get("model"),
        "persona": package.get("persona"),
        "skills": list(package.get("skills") or []),
        "judgment_compliance": [
            {"asset_id": r["asset_id"], "governs": r.get("governs", "")}
            for r in (package.get("judgment_compliance") or [])
        ],
        "tools": {
            "grant": list(tools.get("grant", [])),
            "mode": tools.get("mode", "plan"),
        },
        "budget": {**DEFAULT_BUDGET, **(package.get("budget") or {})},
        "workspace": workspace,
        "isolation": isolation,
        "goal_id": package.get("goal_id"),
        "acceptance_ref": package.get("acceptance_ref"),
        # W-8b P0: satellite_attempt is NEVER in the general normalized shape.
        # It is injected server-side by spawn_satellite() and written by
        # SubagentStore.spawn() only for kind="satellite-production".
        # B5 §10.2 — browser mode declaration (headless | cdp + optional endpoint).
        "browser": dict(package.get("browser") or {}),
    }


def validate_satellite_production_package(
    package: dict[str, Any],
    allowed_grants: set[str],
) -> list[str]:
    """Server-side-only validation for satellite production packages.

    The package is constructed by ``satellites/orchestration.py`` from the
    tracker/manifest/pin; no LLM input reaches its privilege surface. This
    validator checks the constructed package against the narrow stage grant set.

    Rules (D1/D3):
      * grants ⊆ allowed_grants
      * if source stage: write_file may be present (it is added server-side)
      * isolation must be 'dir' (per-goal project directory)
      * run_shell is forbidden
      * kind is forbidden
    """
    problems: list[str] = []
    if not isinstance(package, dict):
        return ["package must be an object"]
    if "kind" in package:
        problems.append("satellite package must not declare 'kind'")
    if not (package.get("description") or "").strip():
        problems.append("missing required field: description")

    isolation = package.get("isolation")
    if isolation != "dir":
        problems.append(f"satellite package isolation must be 'dir', got {isolation!r}")

    tools = package.get("tools")
    if not isinstance(tools, dict):
        problems.append("tools must be an object")
    else:
        grant = tools.get("grant", [])
        mode = tools.get("mode", "plan")
        if not isinstance(grant, list):
            problems.append("tools.grant must be a list")
        else:
            bad = sorted(set(grant) - allowed_grants)
            if bad:
                problems.append(f"tools.grant contains disallowed satellite grants: {bad}")
        if mode != "auto":
            problems.append("satellite package tools.mode must be 'auto'")

    if "run_shell" in (package.get("tools") or {}).get("grant", []):
        problems.append("run_shell is forbidden on satellite packages")
    return problems


class SubagentStore:
    """File-first subagent store rooted at ``<workspace>/.coworker/subagents/``."""

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace)
        self.dir = self.workspace / ".coworker" / SUBAGENTS_DIR
        self._lock = threading.RLock()

    # -- persistence ----------------------------------------------------------- #
    def _path(self, subagent_id: str) -> Path:
        return self.dir / f"{subagent_id}.json"

    def _write(self, record: dict[str, Any]) -> None:
        with self._lock:
            if is_retired_subagent(record, self.workspace) or is_retired_subagent(
                self._read(record.get("subagent_id", "")), self.workspace
            ):
                refuse_retired()
            self.dir.mkdir(parents=True, exist_ok=True)
            record["updated_at"] = _now_iso()
            tmp = self._path(record["subagent_id"]).with_name(
                f".{record['subagent_id']}.json.tmp.{os.getpid()}"
            )
            tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._path(record["subagent_id"]))

    def _read(self, subagent_id: str) -> Optional[dict[str, Any]]:
        p = self._path(subagent_id)
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    # -- lifecycle ------------------------------------------------------------- #
    def spawn(
        self,
        package: dict[str, Any],
        kind: str = "task",
        satellite_attempt: Optional[int] = None,
    ) -> dict[str, Any]:
        """Persist a SPAWNED record for a validated, normalized package.

        ``kind`` distinguishes preset runs (``explore``) from spawned task
        packages (``task``) in the shared store — the task card filters on it.

        ``satellite_attempt`` is reserved for ``kind="satellite-production"``.
        A new satellite-production record MUST have a legal positive int attempt
        written both at the record top-level and inside ``record["package"]``
        so that audit/idempotency lookups never depend on LLM-authored content.
        Booleans, strings, floats, zero and negatives are rejected at write time.
        """
        if is_retired_subagent({"kind": kind, "package": package}, self.workspace) or satellite_attempt is not None:
            refuse_retired()
        # W-8b P1-C: use exact type int (bool is a subclass of int and must be
        # rejected). P1-D: a new satellite-production record must carry a legal
        # positive int attempt on both top-level and package.
        if kind != "satellite-production":
            satellite_attempt = None
        elif satellite_attempt is None:
            raise ValueError(
                "satellite_attempt is required for kind='satellite-production'"
            )
        elif type(satellite_attempt) is not int or satellite_attempt < 1:
            raise ValueError(
                f"satellite_attempt must be a positive int, got {satellite_attempt!r}"
            )

        subagent_id = f"sub-{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        # The persisted package must mirror the top-level attempt binding.
        # P1-D: for satellite-production the package must already match or be
        # overwritten with the trusted value; conflicting caller-supplied values
        # in the package are replaced by the validated parameter.
        persisted_package = dict(package)
        if satellite_attempt is not None:
            persisted_package["satellite_attempt"] = satellite_attempt
        else:
            persisted_package.pop("satellite_attempt", None)

        record: dict[str, Any] = {
            "subagent_id": subagent_id,
            "kind": kind,
            "goal_id": package.get("goal_id"),
            "acceptance_ref": package.get("acceptance_ref"),
            "package": persisted_package,
        }
        if satellite_attempt is not None:
            record["satellite_attempt"] = satellite_attempt

        record.update({
            "state": SPAWNED,
            "verdict": None,
            "verdict_reason": None,
            "model": None,  # the model actually used, stamped at RUNNING
            # {isolation, path, branch?} — where the child ran. Always present
            # once running so the user can find the scene (worktree included).
            "workspace_info": None,
            # W10.3 worktree-cleanup decision record: None until cleaned, then
            # {at, worktree_removed, branch_disposition, branch_deleted,
            #  forced, dirty_at_cleanup}. Cleanup is a data decision — recorded,
            # never silent.
            "cleanup": None,
            "report": None,
            "tool_calls": 0,
            # W10.4 cost telemetry: token usage accumulated from TURN_END
            # usage events (0 when the provider reports none — honest degrade).
            "cost": {"tokens": {"input": 0, "output": 0,
                                "cache_read": 0, "cache_write": 0}},
            "deviations": [],
            "compliance_assets": [],  # [{asset_id, version, digest}] resolved at spawn
            # D6: runtime identity + heartbeat for orphan recovery across restarts.
            "runtime_info": {
                "pid": None,
                "hostname": None,
                "started_at": None,
                "heartbeat_at": None,
                "heartbeat_timeout": 60.0,
            },
            "timeline": [{"state": SPAWNED, "at": now, "note": "spawned"}],
            "created_at": now,
            "updated_at": now,
        })
        self._write(record)
        return record

    def get(self, subagent_id: str) -> Optional[dict[str, Any]]:
        return self._read(subagent_id)

    def list(self) -> list[dict[str, Any]]:
        if not self.dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for p in sorted(self.dir.glob("sub-*.json")):
            try:
                r = json.loads(p.read_text(encoding="utf-8"))
                out.append(
                    {
                        k: r.get(k)
                        for k in (
                            "subagent_id",
                            "kind",
                            "goal_id",
                            "acceptance_ref",
                            "state",
                            "verdict",
                            "model",
                            "tool_calls",
                            "updated_at",
                        )
                    }
                    | {"budget": (r.get("package") or {}).get("budget")}
                )
            except (json.JSONDecodeError, OSError):
                continue
        return out

    @reject_retired_subagent
    def transition(
        self,
        subagent_id: str,
        state: str,
        *,
        note: str = "",
        **fields: Any,
    ) -> dict[str, Any]:
        """Move the lifecycle state and patch record fields atomically."""
        with self._lock:
            record = self._read(subagent_id)
            if record is None:
                return {"ok": False, "error": f"no such subagent: {subagent_id}"}
            record["state"] = state
            record["timeline"].append({"state": state, "at": _now_iso(), "note": note})
            for key, value in fields.items():
                record[key] = value
            self._write(record)
            return {"ok": True, "record": record}

    @reject_retired_subagent
    def set_verdict(
        self, subagent_id: str, verdict: str, reason: str = ""
    ) -> dict[str, Any]:
        """The REVIEW gate: ACCEPTED | REJECTED, with a reason for the audit."""
        if verdict not in (ACCEPTED, REJECTED):
            return {"ok": False, "error": "verdict must be ACCEPTED|REJECTED"}
        with self._lock:
            record = self._read(subagent_id)
            if record is None:
                return {"ok": False, "error": f"no such subagent: {subagent_id}"}
            record["verdict"] = verdict
            record["verdict_reason"] = reason
            record["timeline"].append(
                {"state": record["state"], "at": _now_iso(),
                 "note": f"verdict {verdict}: {reason}".rstrip(": ")}
            )
            self._write(record)
            return {"ok": True, "record": record}

    @reject_retired_subagent
    def note(self, subagent_id: str, text: str, **fields: Any) -> dict[str, Any]:
        """Append a timeline note without changing state (e.g. a cancel
        request whose state change lands when the engine settles).

        Additional ``fields`` are patched onto the record (used for heartbeat
        updates without a full state transition).
        """
        with self._lock:
            record = self._read(subagent_id)
            if record is None:
                return {"ok": False, "error": f"no such subagent: {subagent_id}"}
            record["timeline"].append(
                {"state": record["state"], "at": _now_iso(), "note": text}
            )
            for key, value in fields.items():
                record[key] = value
            self._write(record)
            return {"ok": True, "record": record}
