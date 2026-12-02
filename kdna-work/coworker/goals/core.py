"""C1 — goal-engineering loop core: contract, state machine, store, audit.

Implements Wave 10 §4 (docs/wave10-council-and-goal-loop.md) as a skeleton:

* **Goal contract = Codex six elements + KDNA seventh** (§4.1). The seventh
  ("steering judgment") names which judgment assets govern which decisions; its
  recommendations come from the B2 library ``recommend`` hook — this module does
  NOT invent a second recommender, it only stores what the caller (route/tool
  layer) fetched from B2.
* **Phase state machine** (§4.2): DRAFT → PLAN → EXECUTE → VERIFY → REVIEW,
  then REVIEW → PLAN (next round) | DONE | BLOCKED | EXHAUSTED. BLOCKED resumes
  to PLAN. DONE and EXHAUSTED are terminal.
* **Continuation discipline** (Codex, §4.2): budget caps (rounds + tool calls),
  zero-tool-call rounds are flagged and never auto-continued, and
  budget-exhausted is EXHAUSTED — never DONE ("预算尽≠完成").
* **Decision audit** (§4.3): every transition appends an audit entry (what was
  done / evidence / which judgment governed); on DONE a decision-audit record is
  materialized — "under which judgments and which evidence was this result made".

Persistence is file-first under ``.coworker/goals/<goal_id>.json`` (B2 precedent:
inspectable, Drive-syncable, atomic writes). Execution within EXECUTE is recorded,
not autonomous here — autonomous single-agent execution is W10.1's next increment;
the skeleton proves the contract + machine + audit end-to-end.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..hooks import registry as _hook_registry
from ..satellites.retirement import (
    is_retired_goal, reject_retired_goal, retired_result, refuse_retired,
)

# The eight contract elements: Codex six + KDNA seventh + W10.4 eighth.
CONTRACT_ELEMENTS = [
    "desired_end_state",      # 期望终态
    "verification_evidence",  # 验证证据
    "inviolable_constraints", # 不可破坏约束
    "allowed_scope",          # 允许范围
    "iteration_strategy",     # 迭代策略
    "blocked_report",         # 受阻报告
    "steering_judgment",      # 掌舵判断（KDNA 第七元）
    "non_goals",              # 显式「故意不做」清单（W10.4 第八元，过度开发防线）
]
# Elements 1+2 gate DONE (§4.2: 证据满足 1+2).
DONE_GATE = ("desired_end_state", "verification_evidence")

GOALS_DIR = "goals"

# Phase state machine (§4.2). BLOCKED resumes to PLAN; DONE/EXHAUSTED terminal.
# W10.3: CANCELLED added — the first machine extension since C1. 受阻≠取消:
# BLOCKED is "stuck, waiting on something outside, resumable"; CANCELLED is
# "the user explicitly decided to stop" — an irreversible terminal, and its
# decision is audited like any other (负结果也是决策史).
TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"PLAN", "CANCELLED"},
    "PLAN": {"EXECUTE", "BLOCKED", "EXHAUSTED", "CANCELLED"},
    "EXECUTE": {"VERIFY", "BLOCKED", "EXHAUSTED", "CANCELLED"},
    "VERIFY": {"REVIEW", "BLOCKED", "EXHAUSTED", "CANCELLED"},
    "REVIEW": {"PLAN", "DONE", "BLOCKED", "EXHAUSTED", "CANCELLED"},
    "BLOCKED": {"PLAN", "CANCELLED"},
    "DONE": set(),
    "EXHAUSTED": set(),
    "CANCELLED": set(),
}
ACTIVE_PHASES = {"PLAN", "EXECUTE", "VERIFY", "REVIEW"}
TERMINAL = {"DONE", "EXHAUSTED", "CANCELLED"}

DEFAULT_BUDGET = {"max_rounds": 6, "max_tool_calls": 200}

# W-8a.2 persistent DONE guards — the dual-path chokepoint for machine rules
# that must survive a restart on BOTH the agent-tool and REST paths. Guards are
# registered once at module import and must be disk-first (no per-goal memory
# state): they receive the goal record + workspace and return "" (pass) or a
# block reason. Contrast with the W10.6 hook registry, which is deliberately
# in-memory and therefore not restart-proof.
_PERSISTENT_DONE_GUARDS: list[Callable[[dict[str, Any], Path], str]] = []


def register_persistent_done_guard(
    guard: Callable[[dict[str, Any], Path], str],
) -> None:
    """Register a disk-first DONE guard. Guards run on every DONE transition at
    the GoalStore.advance chokepoint, before the in-memory hooks."""
    _PERSISTENT_DONE_GUARDS.append(guard)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _command_passed(evidence: Any) -> Optional[bool]:
    """Classify only the top-level command record, never nested receipts.

    Legacy bare exit_code records are commands too. Python bool/float equality
    is deliberately insufficient: only an integer zero without an execution
    error proves that a command passed. None means non-machine record-style.
    """
    if not isinstance(evidence, dict) or not (
        evidence.get("kind") == "command" or "exit_code" in evidence
        or ("command" in evidence and not evidence.get("kind"))
    ):
        return None
    code = evidence.get("exit_code")
    return (type(code) is int and code == 0
            and not evidence.get("error")
            and not evidence.get("timed_out")
            and not evidence.get("timeout"))


def _verify_status_from(evidence: Any) -> dict[str, Any]:
    """W10.4 hard-closure substrate: what the VERIFY evidence deterministically
    proves. ``passed`` is True ONLY on command evidence with exit_code 0;
    anything else (non-command/manual evidence) is ``None`` — 未证明不收束,
    and the machine never asserts what it cannot prove."""
    passed = _command_passed(evidence)
    if passed is not None:
        return {
            # Legacy bare exit_code=0 remains record-style for hard closure:
            # accepting its DONE evidence must not newly prohibit another round.
            "passed": passed if evidence.get("kind") == "command" or not passed else None,
            "kind": "command",
            "command": evidence.get("command"),
            "exit_code": evidence.get("exit_code"),
            "error": evidence.get("error"),
            "timed_out": evidence.get("timed_out"),
            "timeout": evidence.get("timeout"),
            "at": _now_iso(),
        }
    return {"passed": None, "kind": None, "at": _now_iso()}


def validate_contract(contract: dict[str, Any]) -> list[str]:
    """Return a list of problems (empty = valid). Elements 1+2 are required —
    they are the DONE gate; the rest are optional but must be the right type."""
    problems: list[str] = []
    for el in DONE_GATE:
        if not (contract.get(el) or "").strip() if isinstance(contract.get(el), str) else not contract.get(el):
            problems.append(f"missing required element: {el}")
    constraints = contract.get("inviolable_constraints")
    if constraints is not None and not isinstance(constraints, list):
        problems.append("inviolable_constraints must be a list")
    steering = contract.get("steering_judgment")
    if steering is not None and not isinstance(steering, dict):
        problems.append("steering_judgment must be an object")
    verify_cmd = contract.get("verification_command")
    if verify_cmd is not None and not isinstance(verify_cmd, str):
        problems.append("verification_command must be a string")
    non_goals = contract.get("non_goals")
    if non_goals is not None and not isinstance(non_goals, list):
        problems.append("non_goals must be a list")
    criteria = contract.get("acceptance_criteria")
    if criteria is not None:
        if not isinstance(criteria, list):
            problems.append("acceptance_criteria must be a list")
        else:
            for i, c in enumerate(criteria):
                if not isinstance(c, dict) or not (c.get("id") or "").strip() \
                        or not (c.get("statement") or "").strip():
                    problems.append(
                        f"acceptance_criteria[{i}] needs an id and a statement"
                    )
    required_text = contract.get("required_visible_text")
    if required_text is not None:
        if not isinstance(required_text, list) or not required_text:
            problems.append("required_visible_text must be a non-empty list of strings")
        else:
            for i, t in enumerate(required_text):
                if not isinstance(t, str) or not t.strip():
                    problems.append(
                        f"required_visible_text[{i}] must be a non-empty string"
                    )
    return problems


class GoalStore:
    """File-first goal store rooted at ``<workspace>/.coworker/goals/``."""

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace)
        self.dir = self.workspace / ".coworker" / GOALS_DIR
        self._lock = threading.RLock()

    # -- persistence ----------------------------------------------------------- #
    def _path(self, goal_id: str) -> Path:
        return self.dir / f"{goal_id}.json"

    def _write(self, goal: dict[str, Any]) -> None:
        with self._lock:
            if is_retired_goal(goal, self.workspace) or is_retired_goal(
                self._read(goal.get("goal_id", "")), self.workspace
            ):
                refuse_retired()
            self.dir.mkdir(parents=True, exist_ok=True)
            goal["updated_at"] = _now_iso()
            tmp = self._path(goal["goal_id"]).with_name(
                f".{goal['goal_id']}.json.tmp.{os.getpid()}"
            )
            tmp.write_text(json.dumps(goal, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._path(goal["goal_id"]))

    def _read(self, goal_id: str) -> Optional[dict[str, Any]]:
        p = self._path(goal_id)
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    # -- lifecycle ------------------------------------------------------------- #
    def create(
        self,
        title: str,
        contract: dict[str, Any],
        budget: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if is_retired_goal({"contract": contract}):
            return retired_result()
        problems = validate_contract(contract)
        if problems:
            return {"ok": False, "error": "invalid contract", "problems": problems}
        goal_id = f"goal-{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        steering = contract.get("steering_judgment") or {}
        goal = {
            "goal_id": goal_id,
            "title": title,
            "state": "DRAFT",
            "paused": False,
            "contract": {**{el: contract.get(el) for el in CONTRACT_ELEMENTS},
                         "steering_judgment": {"assets": steering.get("assets", []),
                                               "recommendations": steering.get("recommendations", []),
                                               "source": steering.get("source", "manual")},
                         # Executable form of element 2 (W10.1): when present the
                         # executor runs it as the deterministic VERIFY evidence
                         # (a real subprocess exit code). Not an eighth element.
                         "verification_command": contract.get("verification_command"),
                         # W10.4: the enumerable form of element 2 — the scope
                         # guard resolves every task package's acceptance_ref
                         # against these ids (over-development defense line 1).
                         "acceptance_criteria": contract.get("acceptance_criteria"),
                         # W-8a.2: durable goal-side marker for satellite
                         # production goals — the persistent DONE guard reads it
                         # to fail closed when the stage tracker is lost.
                         "satellite_production": bool(contract.get("satellite_production")),
                         # W-8b BJ: goal-bound requiredVisibleText acceptance —
                         # preview acceptance fails closed when any required
                         # text is absent. Separate from the source-content
                         # verifier (lineage/fidelity) semantics.
                         "required_visible_text": contract.get("required_visible_text"),
                         },
            "budget": {**DEFAULT_BUDGET, **(budget or {})},
            "usage": {"rounds": 0, "tool_calls": 0,
                      "tokens": {"input": 0, "output": 0,
                                 "cache_read": 0, "cache_write": 0}},
            "iteration": 0,
            # W10.4 verification hard-closure substrate: set at each VERIFY
            # transition from the evidence shape. passed=True only on a
            # deterministic command exit_code 0 — 未证明不收束.
            "verify_status": None,
            # W10.4 over-engineering defense: shelved-but-visible work that
            # maps to no acceptance criterion (never silently executed).
            "parking_lot": [],
            # Telemetry: how many REVIEW→PLAN attempts the hard-closure guard
            # stopped (the defense's own proof of effect).
            "blocked_improvement_attempts": 0,
            "timeline": [{"phase": "DRAFT", "at": now, "note": "goal drafted"}],
            "audit": [],
            "created_at": now,
            "updated_at": now,
        }
        self._write(goal)
        return {"ok": True, "goal": goal}

    def get(self, goal_id: str) -> Optional[dict[str, Any]]:
        return self._read(goal_id)

    def list(self) -> list[dict[str, Any]]:
        if not self.dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for p in sorted(self.dir.glob("goal-*.json")):
            try:
                g = json.loads(p.read_text(encoding="utf-8"))
                parked = len(g.get("parking_lot") or [])
                flags = g.get("flags") or {}
                steering = (g.get("contract") or {}).get("steering_judgment") or {}
                rec_ids = {r.get("asset_id") for r in
                           (steering.get("recommendations") or [])}
                bound_ids = {a.get("asset_id") for a in
                             (steering.get("assets") or [])}
                out.append({**{k: g.get(k) for k in
                               ("goal_id", "title", "state", "iteration", "paused", "updated_at")},
                            "waste_suspect": bool(flags.get("waste_suspect")),
                            "parked_count": parked,
                            "blocked_improvement_attempts": g.get(
                                "blocked_improvement_attempts", 0),
                            # W10.5 adoption telemetry: of the recommendations
                            # offered, how many were actually bound (交集口径 —
                            # 随便绑了别的不算采纳).
                            "recommended_count": len(rec_ids),
                            "adopted_count": len(rec_ids & bound_ids)})
            except (json.JSONDecodeError, OSError):
                continue
        return out

    def delete(self, goal_id: str) -> bool:
        with self._lock:
            if is_retired_goal(self.get(goal_id), self.workspace):
                return False
            p = self._path(goal_id)
            if p.is_file():
                p.unlink()
                return True
            return False

    # -- steering (7th element) — recommendations come FROM B2, set here ------- #
    @reject_retired_goal
    def set_steering_recommendations(
        self, goal_id: str, recommendations: list[dict[str, Any]], source: str = "b2-recommend"
    ) -> dict[str, Any]:
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        goal["contract"]["steering_judgment"]["recommendations"] = recommendations
        goal["contract"]["steering_judgment"]["source"] = source
        self._write(goal)
        return {"ok": True, "goal_id": goal_id, "recommendations": recommendations}

    @reject_retired_goal
    def record_recommend_error(self, goal_id: str, error: str) -> dict[str, Any]:
        """W10.5 (硬要求 2): an auto-recommend failure must land in the audit —
        recommendation is an enhancement, but an enhancement that fails is
        visible, never swallowed."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        self._append_audit(goal, goal["state"], "auto-recommend failed",
                           evidence={"error": error})
        self._write(goal)
        return {"ok": True, "goal_id": goal_id}

    @reject_retired_goal
    def bind_steering_assets(
        self, goal_id: str, assets: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Bind the governing judgment assets (each: {asset_id, governs})."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        goal["contract"]["steering_judgment"]["assets"] = assets
        self._write(goal)
        return {"ok": True, "goal_id": goal_id, "assets": assets}

    # -- execution body (W10.1) — subagent runs recorded on the goal ---------- #
    @reject_retired_goal
    def record_execution(
        self, goal_id: str, run: dict[str, Any], *, account_usage: bool = False,
    ) -> dict[str, Any]:
        """Append one EXECUTE run (the subagent dispatch + its outcome) to the
        goal's execution section. Ordinary dispatches opt into accounting here:
        the run and consumption then share one write, independently of acceptance.
        Legacy/satellite callers retain record-only behavior by default."""
        with self._lock:
            goal = self._read(goal_id)
            if goal is None:
                return {"ok": False, "error": f"no such goal: {goal_id}"}
            runs = goal.setdefault("execution", {"runs": []})["runs"]
            if account_usage:
                if run.get("run_id"):
                    for previous in runs:
                        if previous.get("run_id") == run["run_id"]:
                            old_payload = {k: v for k, v in previous.items() if k != "accounted_usage"}
                            new_payload = {k: v for k, v in run.items() if k != "accounted_usage"}
                            if old_payload != new_payload:
                                return {"ok": False, "error": "conflicting execution record"}
                            return {"ok": True, "goal_id": goal_id, "run": previous, "duplicate": True}
                # Final subagent ids identify consumption, even when a report is
                # repeated in another batch. Only opt-in records are authoritative;
                # historical record-style/satellite usage is not retroactively billed.
                recorded = {}
                for previous in runs:
                    recorded.update(previous.get("accounted_usage", {}))
                pending = {}
                for sub in run.get("subagents", []):
                    sid = sub.get("subagent_id")
                    if not isinstance(sid, str) or not sid.strip():
                        return {"ok": False, "error": "usage accounting requires a subagent id"}
                    tokens = (sub.get("cost") or {}).get("tokens") or {}
                    consumption = {
                        "tool_calls": max(0, int(sub.get("tool_calls") or 0)),
                        "tokens": {k: max(0, int(tokens.get(k, 0))) for k in
                                   ("input", "output", "cache_read", "cache_write")},
                    }
                    previous = recorded.get(sid, pending.get(sid))
                    if previous is not None and previous != consumption:
                        return {"ok": False, "error": f"conflicting consumption for subagent {sid}"}
                    if sid not in recorded:
                        pending[sid] = consumption
                goal["usage"]["tool_calls"] += sum(v["tool_calls"] for v in pending.values())
                token_usage = goal["usage"].setdefault("tokens", {})
                for key in ("input", "output", "cache_read", "cache_write"):
                    token_usage[key] = token_usage.get(key, 0) + sum(
                        v["tokens"][key] for v in pending.values()
                    )
                run = {**run, "run_id": run.get("run_id") or f"run-{uuid.uuid4().hex}",
                       "accounted_usage": pending}
            runs.append(run)
            self._write(goal)
            return {"ok": True, "goal_id": goal_id, "run": run}

    @reject_retired_goal
    def record_execution_verification(
        self, goal_id: str, run_id: str, evidence: Any,
    ) -> dict[str, Any]:
        """Attach verification to an already-accounted run without rebilling it."""
        with self._lock:
            goal = self._read(goal_id)
            if goal is None:
                return {"ok": False, "error": f"no such goal: {goal_id}"}
            run = next((r for r in goal.get("execution", {}).get("runs", [])
                        if r.get("run_id") == run_id), None)
            if run is None:
                return {"ok": False, "error": f"no such execution: {run_id}"}
            if run.get("verify") is not None and run["verify"] != evidence:
                return {"ok": False, "error": "execution verification already recorded"}
            run["verify"] = evidence
            self._write(goal)
            return {"ok": True, "goal_id": goal_id, "run": run}

    # -- W-7 T2 delivery result card markers ----------------------------------- #
    @reject_retired_goal
    def mark_result_card(self, goal_id: str) -> dict[str, Any]:
        """Record that a delivery result card was emitted for this goal. The
        W-7 failure-mode nudge keys off this: a DONE goal without this marker
        is nudged ONCE (never auto-filled, never blocking DONE)."""
        with self._lock:
            goal = self._read(goal_id)
            if goal is None:
                return {"ok": False, "error": f"no such goal: {goal_id}"}
            if goal.get("state") != "DONE":
                return {"ok": False, "error": "result cards require a DONE goal"}
            if not goal.get("result_card_emitted_at"):
                goal["result_card_emitted_at"] = _now_iso()
                self._append_audit(
                    goal, goal["state"], "result card emitted",
                    judgment_refs=self._steering_refs(goal),
                )
                self._write(goal)
            return {"ok": True, "goal_id": goal_id}

    @reject_retired_goal
    def mark_result_card_nudged(self, goal_id: str) -> dict[str, Any]:
        """Record that the failure-mode notice was fired, so it fires once."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if not goal.get("result_card_nudged_at"):
            goal["result_card_nudged_at"] = _now_iso()
            self._write(goal)
        return {"ok": True, "goal_id": goal_id}

    # -- state machine --------------------------------------------------------- #
    def _append_audit(
        self, goal: dict[str, Any], phase: str, action: str,
        evidence: Any = None, judgment_refs: Optional[list[str]] = None,
    ) -> None:
        with self._lock:
            if is_retired_goal(goal, self.workspace) or is_retired_goal(
                self._read(goal.get("goal_id", "")), self.workspace
            ):
                refuse_retired()
            goal["audit"].append(
                {
                    "phase": phase,
                    "action": action,
                    "evidence": evidence,
                    "judgment_refs": judgment_refs or [],
                    "at": _now_iso(),
                }
            )

    def _steering_refs(self, goal: dict[str, Any]) -> list[str]:
        return [a.get("asset_id", "") for a in
                goal["contract"]["steering_judgment"].get("assets", []) if a.get("asset_id")]

    def activate(self, goal_id: str, note: str = "") -> dict[str, Any]:
        return self.advance(goal_id, "PLAN", note=note or "goal activated")

    @reject_retired_goal
    def advance(
        self,
        goal_id: str,
        to_phase: str,
        *,
        note: str = "",
        evidence: Any = None,
        tool_calls: int = 0,
        tokens: Optional[dict[str, int]] = None,
        usage_recorded: bool = False,
        judgment_refs: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Transition to ``to_phase``, enforcing the machine + continuation
        discipline, and recording an audit entry. Returns ``{ok, goal}`` or
        ``{ok:False, error}``."""
        with self._lock:
            goal = self._read(goal_id)
            if goal is None:
                return {"ok": False, "error": f"no such goal: {goal_id}"}
            state = goal["state"]
            if goal.get("paused"):
                return {"ok": False, "error": "goal is paused — resume it first"}
            if to_phase not in TRANSITIONS.get(state, set()):
                return {
                    "ok": False,
                    "error": f"invalid transition {state} → {to_phase}",
                    "allowed": sorted(TRANSITIONS.get(state, set())),
                }

            # W-8a.2 persistent DONE guards — the restart-proof DONE chokepoint
            # shared by every path (agent tool AND REST both land here). Guards
            # are disk-first and registered at import time, so a process restart
            # cannot drop them; a blocked transition is audited like any refusal.
            if to_phase == "DONE":
                for guard in _PERSISTENT_DONE_GUARDS:
                    reason = guard(goal, self.workspace)
                    if reason:
                        self._append_audit(
                            goal, state,
                            f"persistent_done_guard_blocked: {reason}",
                        )
                        self._write(goal)
                        return {"ok": False, "error": reason, "goal": goal}

            # W10.6 goal_transition hook: machine rules at the transition
            # chokepoint (same layer as the DONE gate / hard closure / budget —
            # extendable, not a second mechanism). A matching rule refuses the
            # transition; a rule error at this gate point also refuses (fail-
            # closed: 不知道能不能转就不转).
            hook_res = _hook_registry.run(
                "goal_transition",
                {"goal_id": goal_id, "from_state": state, "to_state": to_phase,
                 "note": note},
            )
            if hook_res.action == "block":
                reason = (hook_res.rule or {}).get("reason", "hook blocked")
                if hook_res.hook_error:
                    reason = f"hook_error: {reason} (blocked)"
                else:
                    reason = f"hook_blocked: {reason}"
                self._append_audit(goal, state, reason)
                self._write(goal)
                return {"ok": False, "error": reason, "goal": goal}

            # Continuation discipline: budget caps. Tool calls are accounted where
            # the work is reported: entering EXECUTE (record-style, C1) or entering
            # VERIFY for existing record-style callers. Ordinary executor usage
            # already lives in record_execution; transitions must not bill it again.
            # Zero-tool-call round entering EXECUTE → flag, never auto-continue.
            if to_phase in ("EXECUTE", "VERIFY"):
                if not usage_recorded:
                    goal["usage"]["tool_calls"] += max(0, int(tool_calls))
                if to_phase == "EXECUTE" and int(tool_calls) <= 0:
                    goal.setdefault("flags", {})["no_progress_round"] = goal["iteration"]
                if tokens and not usage_recorded:
                    usage = goal["usage"].setdefault(
                        "tokens",
                        {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0},
                    )
                    for key in ("input", "output", "cache_read", "cache_write"):
                        usage[key] = usage.get(key, 0) + max(0, int(tokens.get(key, 0)))

            # W10.4 defense line 2 — verification hard closure. VERIFY records
            # whether acceptance deterministically passed (command evidence with
            # exit_code 0); REVIEW→PLAN is then refused — a passed goal may only
            # go DONE/BLOCKED/CANCELLED. 未证明 (non-command evidence) is NOT
            # treated as passed — the machine never asserts what it can't prove
            # (机器不替人断言); looping without proof flags waste_suspect.
            if to_phase == "VERIFY":
                goal["verify_status"] = _verify_status_from(evidence)
            elif state == "REVIEW" and to_phase == "PLAN":
                verify = goal.get("verify_status") or {}
                if verify.get("passed") is True and _command_passed(verify) is True:
                    goal["blocked_improvement_attempts"] = \
                        goal.get("blocked_improvement_attempts", 0) + 1
                    self._append_audit(
                        goal, "REVIEW", "hard-closure refused REVIEW→PLAN "
                                        "(acceptance already passed)",
                        evidence={"verify_status": verify},
                        judgment_refs=self._steering_refs(goal),
                    )
                    self._write(goal)
                    return {
                        "ok": False,
                        "error": (
                            "hard closure (W10.4): acceptance already passed — "
                            "REVIEW may only go DONE/BLOCKED/CANCELLED. "
                            "Improvements are shelved via park_item or become a "
                            "NEW goal proposal (DRAFT); they do not extend this "
                            "goal's rounds."
                        ),
                        "verify_status": verify,
                        "goal": goal,
                    }
                if verify.get("passed") is None and verify:
                    # Acceptance not proven, round added anyway — the anti-overwork
                    # warning lamp, visible in the audit + task card.
                    goal.setdefault("flags", {})["waste_suspect"] = True
                    self._append_audit(
                        goal, "REVIEW",
                        "waste_suspect: round started without proven acceptance",
                        evidence={"verify_status": verify},
                        judgment_refs=self._steering_refs(goal),
                    )

            # Activation begins iteration 1; a new iteration begins when REVIEW loops
            # back to PLAN. `max_rounds` caps total iterations — exceeding it is
            # EXHAUSTED, never DONE (预算尽≠完成).
            if state == "DRAFT" and to_phase == "PLAN":
                goal["iteration"] = 1
                goal["usage"]["rounds"] = 1
            elif state == "REVIEW" and to_phase == "PLAN":
                next_iteration = goal["iteration"] + 1
                if next_iteration > goal["budget"]["max_rounds"]:
                    goal["state"] = "EXHAUSTED"
                    goal["timeline"].append({"phase": "EXHAUSTED", "at": _now_iso(),
                                             "note": "round budget exhausted (预算尽≠完成)"})
                    self._append_audit(goal, "EXHAUSTED", "round budget exhausted",
                                       evidence=goal["usage"])
                    self._write(goal)
                    return {"ok": True, "goal": goal, "exhausted": True}
                goal["iteration"] = next_iteration
                goal["usage"]["rounds"] = next_iteration

            if goal["usage"]["tool_calls"] > goal["budget"]["max_tool_calls"]:
                goal["state"] = "EXHAUSTED"
                goal["timeline"].append({"phase": "EXHAUSTED", "at": _now_iso(),
                                         "note": "tool-call budget exhausted (预算尽≠完成)"})
                self._append_audit(goal, "EXHAUSTED", "tool-call budget exhausted",
                                   evidence=goal["usage"])
                self._write(goal)
                return {"ok": True, "goal": goal, "exhausted": True}

            # Refuse before materializing DONE: a rejected completion is an
            # audit event in REVIEW, never a fictitious DONE timeline/receipt.
            if to_phase == "DONE":
                gate = self._done_gate(goal, evidence)
                if not gate["satisfied"]:
                    self._append_audit(goal, state, "DONE refused — evidence gate",
                                       evidence=gate)
                    self._write(goal)
                    return {"ok": False, "error": "DONE refused: " + gate["reason"],
                            "gate": gate, "goal": goal}

            refs = judgment_refs if judgment_refs is not None else self._steering_refs(goal)
            goal["state"] = to_phase
            goal["timeline"].append({"phase": to_phase, "at": _now_iso(), "note": note})
            self._append_audit(goal, to_phase, note or f"entered {to_phase}",
                               evidence=evidence, judgment_refs=refs)

            if to_phase == "DONE":
                goal["decision_audit"] = self._decision_audit(goal)
            self._write(goal)
            return {"ok": True, "goal": goal}

    def _done_gate(self, goal: dict[str, Any], evidence: Any) -> dict[str, Any]:
        """Completion cannot override known command failure with a new claim.

        Manual/string evidence remains record-style, not machine proof. An
        executable contract additionally requires successful VERIFY evidence;
        asserting success only in the DONE request cannot substitute for it.
        """
        c = goal["contract"]
        has_end_state = bool((c.get("desired_end_state") or "").strip())
        has_evidence_spec = bool((c.get("verification_evidence") or "").strip())
        has_evidence = bool(evidence)
        current_verify = goal.get("verify_status") or {}
        current_command = _command_passed(current_verify)
        # Consult top-level VERIFY entries, not arbitrary satellite evidence or
        # caller-provided `passed` booleans. A later manual round cannot erase
        # known command failure; a later successful command can resolve it.
        last_command = None
        for entry in reversed(goal.get("audit", [])):
            if entry.get("phase") == "VERIFY":
                last_command = _command_passed(entry.get("evidence"))
                if last_command is not None:
                    break
        failed_command = current_command is False or last_command is False
        incoming_command = _command_passed(evidence)
        requires_command = bool(c.get("verification_command"))
        command_verified = current_command is True
        reason = ""
        if not (has_end_state and has_evidence_spec and has_evidence):
            reason = "verification evidence missing"
        elif failed_command:
            reason = "recorded command verification failed or is invalid; run a new verification round"
        elif incoming_command is False:
            reason = "completion command evidence failed or is invalid"
        elif requires_command and not command_verified:
            reason = "verification_command requires a successful command in VERIFY"
        return {
            "satisfied": not reason,
            "reason": reason,
            "desired_end_state": has_end_state,
            "verification_evidence_specified": has_evidence_spec,
            "evidence_recorded": has_evidence,
            "recorded_command_failed": failed_command,
            "command_required": requires_command,
            "command_verified": command_verified,
        }

    def _decision_audit(self, goal: dict[str, Any]) -> dict[str, Any]:
        """The §4.3 deliverable: under which judgments and which evidence was this
        result made."""
        steering = goal["contract"]["steering_judgment"]
        # Which subagents produced the result, under which judgment bytes, and
        # every cited deviation — digests included so the audit matches exact
        # bytes (审计要能对到具体字节).
        subagent_trail: list[dict[str, Any]] = []
        receipts: list[dict[str, Any]] = []
        for run in goal.get("execution", {}).get("runs", []):
            for sub in run.get("subagents", []):
                subagent_trail.append({
                    "subagent_id": sub.get("subagent_id"),
                    "state": sub.get("state"),
                    "verdict": sub.get("verdict"),
                    "tool_calls": sub.get("tool_calls"),
                    "compliance_assets": sub.get("compliance_assets", []),
                    "deviations": sub.get("deviations", []),
                })
            if run.get("receipt"):
                receipts.append({
                    "satellite": run.get("satellite"),
                    "receipt": run.get("receipt"),
                })
        return {
            "goal_id": goal["goal_id"],
            "title": goal["title"],
            "completed_at": _now_iso(),
            "iterations": goal["iteration"],
            "usage": goal["usage"],
            "steering_judgments": steering.get("assets", []),
            "recommendation_source": steering.get("source"),
            "subagent_trail": subagent_trail,
            "receipts": receipts,
            # W10.4 strategic discipline telemetry rides the audit: how many
            # hard-closure stops, whether waste was flagged, what was shelved.
            "blocked_improvement_attempts": goal.get(
                "blocked_improvement_attempts", 0),
            "waste_suspect": bool((goal.get("flags") or {}).get("waste_suspect")),
            "parking_lot": goal.get("parking_lot", []),
            "evidence_trail": [
                {"phase": a["phase"], "action": a["action"], "evidence": a["evidence"],
                 "judgment_refs": a["judgment_refs"], "at": a["at"]}
                for a in goal["audit"] if a.get("evidence") is not None
            ],
            "statement": (
                "This goal reached DONE under the steering judgments and evidence "
                "listed above (决策审计：本结果在下列判断与证据下做出)."
            ),
        }

    # -- pause / resume -------------------------------------------------------- #
    @reject_retired_goal
    def pause(self, goal_id: str) -> dict[str, Any]:
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if goal["state"] in TERMINAL:
            return {"ok": False, "error": f"cannot pause a terminal goal ({goal['state']})"}
        goal["paused"] = True
        goal["timeline"].append({"phase": goal["state"], "at": _now_iso(), "note": "paused"})
        self._write(goal)
        return {"ok": True, "goal": goal}

    @reject_retired_goal
    def resume(self, goal_id: str) -> dict[str, Any]:
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        goal["paused"] = False
        goal["timeline"].append({"phase": goal["state"], "at": _now_iso(), "note": "resumed"})
        self._write(goal)
        return {"ok": True, "goal": goal}

    @reject_retired_goal
    def report_blocked(self, goal_id: str, reason: str) -> dict[str, Any]:
        """受阻协议 (§4.1 blocked_report): move to BLOCKED with a reason."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if goal["state"] not in ACTIVE_PHASES:
            return {"ok": False, "error": f"cannot block from state {goal['state']}"}
        goal["state"] = "BLOCKED"
        goal["blocked_reason"] = reason
        goal["timeline"].append({"phase": "BLOCKED", "at": _now_iso(), "note": reason})
        self._append_audit(goal, "BLOCKED", reason, judgment_refs=self._steering_refs(goal))
        self._write(goal)
        return {"ok": True, "goal": goal}

    @reject_retired_goal
    def cancel(
        self,
        goal_id: str,
        reason: str = "",
        cascade_results: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """W10.3 取消协议: an explicit user decision to stop — irreversible,
        terminal, and audited (负结果也是决策史). Distinct from BLOCKED
        (stuck-but-resumable): 受阻≠取消.

        ``cascade_results`` is the per-subagent outcome list from the
        execution-body cancel (each ``{subagent_id, result}`` with result ∈
        cancelled | already-terminal | not-found). It rides the audit entry
        and the cancellation record verbatim — a cascade miss is acceptable,
        a silent skip is not (Owner 硬要求).
        """
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        state = goal["state"]
        if state in TERMINAL:
            return {"ok": False,
                    "error": f"cannot cancel a terminal goal ({state})"}
        note = reason or "cancelled by explicit user decision"
        goal["state"] = "CANCELLED"
        goal["timeline"].append({"phase": "CANCELLED", "at": _now_iso(), "note": note})
        self._append_audit(
            goal, "CANCELLED", note,
            evidence={"cascade": cascade_results} if cascade_results is not None else None,
            judgment_refs=self._steering_refs(goal),
        )
        goal["decision_audit"] = self._cancellation_audit(goal, state, reason,
                                                          cascade_results)
        self._write(goal)
        return {"ok": True, "goal": goal}

    def _cancellation_audit(
        self,
        goal: dict[str, Any],
        cancelled_from: str,
        reason: str,
        cascade_results: Optional[list[dict[str, Any]]],
    ) -> dict[str, Any]:
        """The §4.3 deliverable for a negative outcome: a cancellation is also
        decision history — under which judgments, at which state, with which
        execution-body cascade was this goal stopped."""
        steering = goal["contract"]["steering_judgment"]
        subagent_trail: list[dict[str, Any]] = []
        for run in goal.get("execution", {}).get("runs", []):
            for sub in run.get("subagents", []):
                subagent_trail.append({
                    "subagent_id": sub.get("subagent_id"),
                    "state": sub.get("state"),
                    "verdict": sub.get("verdict"),
                    "tool_calls": sub.get("tool_calls"),
                    "compliance_assets": sub.get("compliance_assets", []),
                    "deviations": sub.get("deviations", []),
                })
        return {
            "goal_id": goal["goal_id"],
            "title": goal["title"],
            "cancelled": True,
            "cancelled_at": _now_iso(),
            "cancelled_from": cancelled_from,
            "reason": reason,
            "iterations": goal["iteration"],
            "usage": goal["usage"],
            "steering_judgments": steering.get("assets", []),
            "recommendation_source": steering.get("source"),
            "subagent_trail": subagent_trail,
            "cascade": cascade_results or [],
            "statement": (
                f"This goal was CANCELLED by explicit user decision at state "
                f"{cancelled_from} — cancellation is also decision history "
                f"(本目标在状态 {cancelled_from} 被显式取消——取消也是决策史)."
            ),
        }

    # -- W10.4 parking_lot: shelved-but-visible work (never silently executed) #
    # Entries are NOT a black hole: every item has an EXIT — either consumed by
    # a new goal proposal (unpark + destination recorded) or explicitly
    # archived (archive, reason required). A lot that only accepts becomes a
    # dump; the GUI shows dwell time so nothing rots unseen (Owner 硬要求 2).

    @reject_retired_goal
    def park_item(self, goal_id: str, item: str, reason: str,
                  source: str = "") -> dict[str, Any]:
        """Shelve an item that maps to no acceptance criterion. Visible,
        recorded, NOT executed in this goal's rounds."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if not (item or "").strip() or not (reason or "").strip():
            return {"ok": False,
                    "error": "park_item needs an item and a reason"}
        now = _now_iso()
        entry = {
            "item_id": f"park-{uuid.uuid4().hex[:8]}",
            "item": item,
            "source": source,
            "reason": reason,
            "parked_at": now,
            "status": "parked",  # parked | consumed | archived
            "destination": None,
            "archived_at": None,
        }
        goal["parking_lot"].append(entry)
        goal["timeline"].append({"phase": goal["state"], "at": now,
                                 "note": f"parked: {item}"})
        self._append_audit(goal, goal["state"], f"parked: {item}",
                           evidence={"item_id": entry["item_id"],
                                     "reason": reason},
                           judgment_refs=self._steering_refs(goal))
        self._write(goal)
        return {"ok": True, "goal": goal, "entry": entry}

    def _parking_entry(self, goal: dict[str, Any],
                       item_id: str) -> Optional[dict[str, Any]]:
        for e in goal["parking_lot"]:
            if e.get("item_id") == item_id:
                return e
        return None

    @reject_retired_goal
    def unpark_item(self, goal_id: str, item_id: str,
                    destination: str) -> dict[str, Any]:
        """EXIT 1 — consume the item into a new goal proposal: record where it
        went. The item is no longer shelved; it is now that goal's concern."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if not (destination or "").strip():
            return {"ok": False,
                    "error": "unpark needs a destination (the new goal proposal)"}
        entry = self._parking_entry(goal, item_id)
        if entry is None:
            return {"ok": False, "error": f"no such parking item: {item_id}"}
        if entry.get("status") != "parked":
            return {"ok": False,
                    "error": f"parking item already {entry.get('status')}"}
        now = _now_iso()
        entry["status"] = "consumed"
        entry["destination"] = destination
        goal["timeline"].append(
            {"phase": goal["state"], "at": now,
             "note": f"unparked → {destination}"})
        self._append_audit(goal, goal["state"], f"unparked {item_id}",
                           evidence={"destination": destination},
                           judgment_refs=self._steering_refs(goal))
        self._write(goal)
        return {"ok": True, "goal": goal, "entry": entry}

    @reject_retired_goal
    def archive_parking_item(self, goal_id: str, item_id: str,
                             reason: str) -> dict[str, Any]:
        """EXIT 2 — explicitly archive the item as no longer wanted. Reason is
        REQUIRED (硬要求 2): an archived item is a decision, not an accident."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if not (reason or "").strip():
            return {"ok": False,
                    "error": "archive_parking_item needs a reason"}
        entry = self._parking_entry(goal, item_id)
        if entry is None:
            return {"ok": False, "error": f"no such parking item: {item_id}"}
        if entry.get("status") != "parked":
            return {"ok": False,
                    "error": f"parking item already {entry.get('status')}"}
        now = _now_iso()
        entry["status"] = "archived"
        entry["archived_at"] = now
        goal["timeline"].append(
            {"phase": goal["state"], "at": now,
             "note": f"archived: {entry['item']} ({reason})"})
        self._append_audit(goal, goal["state"], f"archived parking item {item_id}",
                           evidence={"reason": reason},
                           judgment_refs=self._steering_refs(goal))
        self._write(goal)
        return {"ok": True, "goal": goal, "entry": entry}

    @reject_retired_goal
    def set_parking_destination(self, goal_id: str, item_id: str,
                                destination: str) -> dict[str, Any]:
        """Record where a parked item's material lives (W-7 T3-A.5 feedback-inbox
        file path). Does NOT change ``status`` — the item is still parked until
        consumed/archived. ``destination`` is a workspace-relative path."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if not (destination or "").strip():
            return {"ok": False,
                    "error": "set_parking_destination needs a destination"}
        entry = self._parking_entry(goal, item_id)
        if entry is None:
            return {"ok": False, "error": f"no such parking item: {item_id}"}
        entry["destination"] = destination
        self._append_audit(goal, goal["state"],
                           f"parking destination set {item_id}",
                           evidence={"destination": destination},
                           judgment_refs=self._steering_refs(goal))
        self._write(goal)
        return {"ok": True, "goal": goal, "entry": entry}

    @reject_retired_goal
    def remove_parking_item(self, goal_id: str, item_id: str,
                            reason: str = "") -> dict[str, Any]:
        """Hard-remove a parked item (rollback path — e.g. the inbox write that
        backs it failed). Audited, never silent: ``reason`` is REQUIRED so a
        removal is a recorded decision, not an accident."""
        goal = self._read(goal_id)
        if goal is None:
            return {"ok": False, "error": f"no such goal: {goal_id}"}
        if not (reason or "").strip():
            return {"ok": False,
                    "error": "remove_parking_item needs a reason"}
        entry = self._parking_entry(goal, item_id)
        if entry is None:
            # 已不存在：仍落 audit（回滚目标消失不是静默事件），返回可区分错误。
            self._append_audit(goal, goal["state"],
                               f"remove_parking_item: {item_id} already absent",
                               evidence={"reason": reason},
                               judgment_refs=self._steering_refs(goal))
            self._write(goal)
            return {"ok": False, "error": f"no such parking item: {item_id}",
                    "already_absent": True}
        goal["parking_lot"] = [e for e in goal["parking_lot"]
                               if e.get("item_id") != item_id]
        self._append_audit(goal, goal["state"],
                           f"removed parking item {item_id}",
                           evidence={"reason": reason},
                           judgment_refs=self._steering_refs(goal))
        self._write(goal)
        return {"ok": True, "goal": goal, "entry": entry}
