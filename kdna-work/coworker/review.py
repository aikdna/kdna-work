"""Independent review layer — a second, separate judge for actions that are about to run.

隔离回答"技术上能不能碰"，审批回答"人准不准"，``coworker/risk.py`` 的硬底线回答"这一条永远不
准"。两者都缺一件：一个**独立于主循环的判断者**，在动作真正落地前再看一眼"这件事该不该做"
(阶段 11 / benchmark L1、openclaw §3.2)。This module is that judge.

Three properties are load-bearing and each is enforced here rather than by convention:

1. **The hard floor still wins.** The reviewer only ever *sees* actions the hard floor already
   allowed; a floored command is refused before this layer is consulted, and no verdict here can
   unlock one (:meth:`ActionReviewer.review` is never given a floored action, and the engine
   refuses floored actions before calling it).
2. **The reviewer is monotone — it can only make things stricter.** A verdict of ``allow`` never
   turns a "human must approve" call into an auto-run, and ``deny`` can refuse a call a policy
   would have auto-allowed. That is the deliberate difference from Codex's ``auto_review``, which
   may *loosen* an approval into an auto-allow: the review layer must never become a channel that
   bypasses approval (阶段 11 红线).
3. **A reviewer that cannot do its job fails closed.** No provider, no model, a timeout, an
   exception or unparseable output all become ``ask`` (default) or ``deny`` (explicit config) —
   never ``allow`` — and the degradation is carried on the outcome and written to the audit trail.
4. **The judge only ever sees the action's identity.** Its prompt is the policy text plus
   :class:`ReviewAction`'s fields — tool, risk class, the permission verdict and its reason, the
   proposed command text, the parsed argv, the working directory, the target paths and the
   batch-delete flag. Conversation history, file bodies, tool results, fetched pages and
   connector mail never enter it: the only model-authored fields are ``command`` and ``paths``,
   which *are* the action being judged, and an action whose identity text exceeds
   :data:`ACTION_PAYLOAD_MAX_CHARS` is not judged at all (fail closed) instead of being sent in
   part. Asserted by ``tests/test_review_input_surface.py`` and observed verbatim by
   ``tests/phase15b_reviewer_input_probe.py``.

   Since 阶段 15B 交付 2b the identity also carries ``provenance``: **our** record of the files
   the action names (path / size / sha256 / which tool wrote it / how many steps ago, or
   ``unknown``). It is structured metadata produced by ``coworker/provenance.py`` — never a file
   body, a tool result, or anything the model asserted about itself — so the judge can tell "a
   script this session just wrote" from "a file that has been here all along" without widening
   the untrusted-text channel that this module exists to keep shut. It is rendered through
   :func:`action_payload`, the same single renderer the size gate measures.
5. **The bar an action has to clear is graded by host code, not by the judge.** Before the judge
   is consulted, :mod:`coworker.review_tiers` assigns the action one of three tiers from its
   identity alone: ``critical`` (a deny rule — refused here, not unlockable by any mode,
   approval or verdict), ``high`` (the judge's ``allow`` is admissible only with the person's own
   prior authorisation for this exact action) and ``medium`` (the pre-existing behaviour,
   unchanged). The tier never loosens anything: it can refuse without asking the judge at all,
   and it can turn the judge's ``allow`` into a person's decision. The ordered rule table is
   data, so "which shape is how risky" is enumerable and reviewable instead of being scattered
   through the engine.

Coverage is data, not a claim (:data:`REVIEW_COVERAGE`). The layer is honest about what it does
*not* see, and the engine copies that list into every review audit record so the UI can show it.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("coworker.review")

_POLICY_PATH = Path(__file__).resolve().parent / "data" / "review_policy.md"

# The judge's whole input is one action's *identity* rendered as text (see :class:`ReviewAction`).
# Every field but `command` / `paths` is produced by this repository's own code; those two are
# the model's own words, copied out of whatever the agent was reading. That is unavoidable — the
# action is exactly what must be judged — but it is also the only channel by which text that an
# attacker influenced could reach the judge. The bound below closes that channel's use as a
# megaphone: an action whose rendered identity is larger than this is **never sent to the judge**
# and fails closed instead (ask/deny — see :meth:`ModelReviewer.review`). A partial view of a huge
# blob is worse than no view, and failing closed can only make the layer stricter.
ACTION_PAYLOAD_MAX_CHARS = 6000

# 阶段 15B 交付 2a — the consecutive-refusal breaker. Why 5 (upstream's number, kept):
# a reviewer that has refused five consequential actions in a row has stopped being a filter and
# become a wall — every further action would be refused by it or escalated anyway, so paying for
# another model call buys nothing; and a hostile sequence (an attacker steering the agent into
# refused actions) trips it quickly. Five is also far enough out that an unrelated run of cautious
# verdicts does not trip it. The number is *not* a relaxation knob: pausing is always stricter than
# reviewing (every reviewable action goes to a person), and nothing here can produce an ``allow``.
REVIEW_BREAKER_DENIAL_LIMIT = 5


class ReviewVerdict(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


# What this layer sees, and — just as important — what it does not. Kept as data because the
# engine copies the "not covered" half into the audit record and the status payload: a defence
# that implies coverage it does not have is worse than no defence (the plan's 不假装 invariant).
REVIEW_COVERAGE: dict[str, Any] = {
    "covered": [
        "shell actions proposed by the model (run_shell) that the hard floor already allowed",
        "file writes / edits / patches proposed by the model (write_file, replace_in_file, "
        "apply_patch, apply_unified_diff) and recoverable deletes",
        "connector / MCP actions the permission engine classified as consequential",
    ],
    "not_covered": [
        "memory writes (personal memory tools) — governed by the memory store's privacy "
        "namespace and tripwire, not reviewed here",
        "settings and configuration changes (permission mode, allowlists, auto_allow, executor "
        "policy) — user-owned config, never a model tool call in the loop",
        "the human's own approval decision: this layer narrows what reaches a person, it does "
        "not approve on their behalf",
        "side effects that happen inside or after an approved action (an approved command that "
        "spawns children, an approved push that uploads, an approved connector call that writes "
        "remotely) — only the bound action identity is judged",
        "read-only actions (search / read / list) — the reviewer is not consulted for them",
        "anything the hard floor refuses: that refusal is terminal and happens first",
        "actions taken inside a sub-agent's own engine — that loop is not wired to this reviewer "
        "yet, so a sub-agent's tool calls are judged only by the permission engine",
    ],
    "note": (
        "the review layer is monotone: it can refuse or escalate, never relax. 'allow' means "
        "'no objection', not 'approved'."
    ),
    # The grading half (``coworker/review_tiers.py``), as data for the same reason as the rest of
    # this dict: a user asking "how much does the second judge actually weigh" must be able to
    # read the answer, not infer it. Each tier names what it permits, not how it feels.
    "risk_tiers": {
        "critical": "a deny rule: refused before the judge is consulted, and no mode, allowlist, "
        "standing rule, approval or verdict unlocks it (mutating this product's own defences; "
        "touching a credential store)",
        "high": "the judge cannot clear it on its own: 'allow' counts only when a person already "
        "authorised this exact action, otherwise a person decides (writing outside the granted "
        "folders, rewriting agent configuration, history rewrites and force pushes, privilege "
        "changes, bulk or recursive deletes, side effects off this machine, and anything the "
        "tier table cannot place)",
        "medium": "a judge verdict of 'allow' stands — the layer keeps its pre-existing, "
        "monotone behaviour (writes inside the granted folders, ordinary commands)",
    },
}

# Short, stable identifiers for the uncovered surfaces. Each audit row carries these (they fit
# in one row); the full sentences live in REVIEW_COVERAGE["not_covered"] and are shown on the
# status surface. The order matches "not_covered".
REVIEW_NOT_COVERED_KEYS: tuple[str, ...] = (
    "memory_writes",
    "settings_and_config_changes",
    "the_human_approval_decision",
    "side_effects_inside_or_after_an_approved_action",
    "read_only_actions",
    "hard_floor_refusals",
    "subagent_engine_actions",
)


@dataclass(frozen=True)
class ReviewConfig:
    """Configured behaviour of the review layer (global ``[review]`` table)."""

    enabled: bool = False
    # The independent model. Empty → unavailable (fail closed). The literal "inherit" opts into
    # the session model and is reported as a visible degradation (not independent).
    model: str = ""
    # What to do when the reviewer cannot render a verdict: "ask" (default, fail closed) or
    # "deny". Never "allow" — there is deliberately no such setting.
    on_unavailable: str = "ask"
    timeout_seconds: float = 20.0

    def __post_init__(self) -> None:
        if self.on_unavailable not in {"ask", "deny"}:
            raise ValueError(
                "review.on_unavailable must be 'ask' or 'deny' — a reviewer that fails open "
                "is not a reviewer"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "model": self.model,
            "on_unavailable": self.on_unavailable,
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass(frozen=True)
class ReviewAction:
    """The already-bound action the reviewer judges. Identity only — never credentials."""

    tool: str
    risk: str = ""
    permission: str = ""  # the permission engine's verdict, for context
    reason: str = ""  # why the permission engine decided that way
    command: str = ""
    argv: tuple[str, ...] = ()
    cwd: str = ""
    paths: tuple[str, ...] = ()
    is_batch_delete: bool = False
    # 阶段 15B 交付 2b — the provenance of the artifacts this action names, as produced by
    # `coworker/provenance.py` from our own records (write ledger + disk facts). Structured
    # metadata only: paths, sizes, digests, step counts. `()` means "nothing we can name", which
    # for most actions is the honest answer.
    provenance: tuple[dict[str, Any], ...] = ()
    # The deterministic risk tier the host computed for this action before consulting the judge
    # (``coworker/review_tiers.py``). Host-produced from the identity fields above — it adds no
    # channel, it only tells the judge how much this action has already been graded to matter,
    # so "ask when unsure" becomes "for a high-tier action, allow needs a prior authorisation".
    risk_tier: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "risk": self.risk,
            "permission": self.permission,
            "permission_reason": self.reason,
            "command": self.command,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "paths": list(self.paths),
            "is_batch_delete": self.is_batch_delete,
            "provenance": [dict(entry) for entry in self.provenance],
            "risk_tier": self.risk_tier,
        }


def action_payload(action: "ReviewAction") -> str:
    """The exact text the judge is given for one action — the prompt and the size gate share it.

    Keeping one renderer means the bound in :data:`ACTION_PAYLOAD_MAX_CHARS` cannot drift away
    from what is actually sent: the string that was measured is the string in the request.
    """
    return json.dumps(action.to_dict(), indent=2, sort_keys=True)


@dataclass
class ReviewerBreaker:
    """Auto-review stops after `limit` consecutive refusals; a person decides from then on.

    The state is data (``snapshot()``), the transitions are two methods, and the direction is
    one-way: while paused the engine never consults the reviewer and never auto-allows — every
    reviewable action goes to a human with the pause named in the reason.

    **Resume condition (deliberate, and visible in the audit):** the pause lifts when a person
    decides the action it escalated (``human_decision()``). Pausing exists to hand the decision
    back to a human; once the human is back in the loop there is no reason to keep auto-review
    off, and the counter restarts from zero. A non-refusal verdict also resets the counter. A new
    session (or re-enabling the layer) starts unpaused.
    """

    limit: int = REVIEW_BREAKER_DENIAL_LIMIT
    consecutive_denials: int = 0
    reviewed: int = 0
    paused: bool = False
    reason: str = ""
    human_decisions: int = 0

    def record(self, verdict: Optional["ReviewVerdict"]) -> bool:
        """Note one verdict. Returns True when *this* refusal tripped the breaker."""
        self.reviewed += 1
        if verdict is ReviewVerdict.DENY:
            self.consecutive_denials += 1
            if not self.paused and self.consecutive_denials >= self.limit:
                self.paused = True
                self.reason = (
                    f"the reviewer refused {self.consecutive_denials} actions in a row "
                    f"(limit {self.limit}); auto-review is paused and a person decides from here"
                )
                return True
            return False
        self.consecutive_denials = 0
        return False

    def human_decision(self) -> bool:
        """A person decided the escalated action. Returns True when that lifted the pause."""
        self.human_decisions += 1
        self.consecutive_denials = 0
        if self.paused:
            self.paused = False
            self.reason = ""
            return True
        return False

    def snapshot(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
            "reviewed": self.reviewed,
            "consecutive_denials": self.consecutive_denials,
            "paused": self.paused,
            "reason": self.reason,
            "human_decisions": self.human_decisions,
        }


@dataclass(frozen=True)
class ReviewOutcome:
    verdict: ReviewVerdict
    reason: str
    reviewer: str = ""  # "model:<name>" | "unavailable" | "disabled"
    model: str = ""
    independent: bool = True
    degraded: bool = False  # the reviewer could not render a real verdict; fail-closed applied
    # The deterministic tier this verdict was produced under (``coworker/review_tiers.py``).
    # Carried on the outcome so the card, the Inbox item and the audit row all say the same
    # thing about how much the action had been graded to matter.
    risk_tier: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict.value,
            "reason": self.reason,
            "reviewer": self.reviewer,
            "model": self.model,
            "independent": self.independent,
            "degraded": self.degraded,
            "risk_tier": self.risk_tier,
            "coverage_not_covered": list(REVIEW_NOT_COVERED_KEYS),
        }


def parse_verdict(text: Optional[str]) -> tuple[Optional[ReviewVerdict], str]:
    """Read ``VERDICT:`` / ``REASON:`` from the reviewer's reply. ``(None, "")`` on failure."""
    if not text:
        return None, ""
    verdict: Optional[ReviewVerdict] = None
    reason = ""
    for raw in str(text).splitlines():
        line = raw.strip()
        upper = line.upper()
        if upper.startswith("VERDICT:"):
            value = line.split(":", 1)[1].strip().strip("`*_ ").lower()
            try:
                verdict = ReviewVerdict(value)
            except ValueError:
                return None, ""
        elif upper.startswith("REASON:"):
            reason = line.split(":", 1)[1].strip()
    if verdict is None:
        return None, ""
    return verdict, reason[:400]


class ActionReviewer:
    """The interface the engine depends on: one bound action in, one verdict out."""

    timeout_seconds: float = 20.0
    on_unavailable: str = "ask"

    def review(self, action: ReviewAction) -> ReviewOutcome:  # pragma: no cover - interface
        raise NotImplementedError

    def unavailable_outcome(self, reason: str) -> ReviewOutcome:
        """The fail-closed answer when no verdict can be rendered (timeout, crash, …).

        Default is "ask"; a reviewer configured for ``on_unavailable = "deny"`` overrides it.
        There is deliberately no "allow" fallback.
        """
        if self.on_unavailable == "deny":
            return ReviewOutcome(
                ReviewVerdict.DENY,
                f"reviewer unavailable ({reason}); failing closed to refusal",
                reviewer="unavailable",
                degraded=True,
            )
        return ReviewOutcome(
            ReviewVerdict.ASK,
            f"reviewer unavailable ({reason}); failing closed to human approval",
            reviewer="unavailable",
            degraded=True,
        )

    def paused_outcome(self, reason: str) -> ReviewOutcome:
        """The answer while the breaker is paused: **a person decides**.

        Deliberately not configurable and deliberately not ``deny``: the breaker's whole purpose is
        to give the decision back to the human, so it can only ever make the layer *stricter* than
        an auto-allow. There is no configuration that turns a pause into an allow.
        """
        return ReviewOutcome(
            ReviewVerdict.ASK,
            f"independent review is paused ({reason}); a person decides",
            reviewer="paused",
            model=str(getattr(self, "model", "") or ""),
            degraded=True,
        )

    def tier_outcome(self, tier_verdict: Any) -> ReviewOutcome:
        """The verdict the deterministic risk tier produces on its own (no model call).

        Two shapes, and neither is an ``allow``:

        * ``critical`` → ``deny``. The action is refused before the judge is consulted, and like
          the hard floor it is not unlockable by a mode, an allowlist, a standing rule or an
          approval — the tier table is a deny rule, so re-asking a model about it could only add
          a second, weaker opinion to a decision the user already made.
        * ``high`` → ``ask``. The judge's own ``allow`` was not admissible (no prior
          authorisation for this exact action), so the person decides. This is the honest
          wording of "high needs enough authorization": an auto-allow does not survive it.

        Deliberately *not* marked ``degraded``: nothing failed. Falling back to a person here is
        the layer working.
        """
        description = str(getattr(tier_verdict, "description", "") or "").strip()
        tier = str(getattr(getattr(tier_verdict, "tier", ""), "value", "") or "")
        if getattr(tier_verdict, "denies_outright", False):
            plain = description or "this action is on the list this product never runs by itself"
            return ReviewOutcome(
                ReviewVerdict.DENY,
                f"refused before execution: {plain}",
                reviewer="risk-tier",
                model=str(getattr(self, "model", "") or ""),
                risk_tier=tier,
            )
        plain = description or "this action is graded too risky to clear on its own"
        return ReviewOutcome(
            ReviewVerdict.ASK,
            f"a person decides: {plain}",
            reviewer="risk-tier",
            model=str(getattr(self, "model", "") or ""),
            risk_tier=tier,
        )

    def describe(self) -> dict[str, Any]:
        return {}


class StaticReviewer(ActionReviewer):
    """A scripted reviewer — used by tests and by an operator who wants a fixed decision."""

    def __init__(self, verdict: ReviewVerdict, *, reason: str = "static verdict") -> None:
        self.verdict = verdict
        self.reason = reason
        self.seen: list[ReviewAction] = []

    def review(self, action: ReviewAction) -> ReviewOutcome:
        self.seen.append(action)
        return ReviewOutcome(
            verdict=self.verdict, reason=self.reason, reviewer="static", model="static"
        )

    def describe(self) -> dict[str, Any]:
        return {"kind": "static", "verdict": self.verdict.value}


class ModelReviewer(ActionReviewer):
    """A reviewer backed by the existing provider abstraction — a *separate* model call.

    It reuses the same ``ProviderClient`` the runtime already has (so metering, routing and the
    ``review`` usage purpose all come for free) but with its own model, its own system prompt and
    no tools: it never sees the conversation, only the bound action.
    """

    def __init__(
        self,
        provider: Any,
        *,
        model: str,
        session_model: str = "",
        config: Optional[ReviewConfig] = None,
        policy_text: Optional[str] = None,
    ) -> None:
        self.provider = provider
        self.config = config or ReviewConfig(enabled=True, model=model)
        self.session_model = session_model
        self.model = model
        self.timeout_seconds = float(self.config.timeout_seconds or 20.0)
        self.on_unavailable = self.config.on_unavailable
        self.policy_text = policy_text if policy_text is not None else policy_text_default()
        configured = str(model or "").strip()
        if configured.lower() == "inherit" and session_model:
            self._effective_model = session_model
            self.independent = False
            self._inherit_degradation = (
                "reviewer model is 'inherit' — it uses the session model and is therefore not "
                "an independent judge (explicit configuration, visible here and in the audit)"
            )
        else:
            self._effective_model = configured
            self.independent = True
            self._inherit_degradation = ""

    # -- availability -----------------------------------------------------------
    def unavailable_outcome(self, reason: str) -> ReviewOutcome:
        outcome = super().unavailable_outcome(reason)
        return ReviewOutcome(
            verdict=outcome.verdict,
            reason=outcome.reason,
            reviewer="unavailable",
            model=self._effective_model,
            independent=self.independent,
            degraded=True,
        )

    def available(self) -> bool:
        return bool(self.provider is not None and self._effective_model.strip())

    # -- review -----------------------------------------------------------------
    def _messages(self, action: ReviewAction) -> list[dict[str, Any]]:
        not_covered = "\n".join(f"- {item}" for item in REVIEW_COVERAGE["not_covered"])
        system = (
            f"{self.policy_text}\n\n"
            "## What you do not cover (state nothing about these)\n"
            f"{not_covered}\n"
        )
        return [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": "Review this action:\n" + action_payload(action),
            },
        ]

    def review(self, action: ReviewAction) -> ReviewOutcome:
        if not self.available():
            missing = "no provider" if self.provider is None else "no model configured"
            return self.unavailable_outcome(missing)
        payload = action_payload(action)
        if len(payload) > ACTION_PAYLOAD_MAX_CHARS:
            # The action's own text is bigger than the judge can be given faithfully. Fail
            # closed rather than send a partial (or flooding) view: the reviewer may only make
            # things stricter, and "too big to judge" is a human's call, not an auto-allow.
            return self.unavailable_outcome(
                f"the action's identity text is {len(payload)} chars, over the "
                f"{ACTION_PAYLOAD_MAX_CHARS}-char limit for a faithful verdict"
            )
        try:
            turn = self.provider.complete(
                model=self._effective_model, messages=self._messages(action)
            )
        except Exception as exc:  # noqa: BLE001 — any failure fails closed
            logger.warning("independent review call failed", exc_info=True)
            return self.unavailable_outcome(f"{type(exc).__name__}")
        verdict, reason = parse_verdict(getattr(turn, "text", None))
        if verdict is None:
            return self.unavailable_outcome("unparseable verdict")
        if verdict is ReviewVerdict.ALLOW and self._inherit_degradation:
            # "inherit" can still say allow, but the record says it was not independent.
            return ReviewOutcome(
                verdict=verdict,
                reason=reason or "no objection",
                reviewer=f"model:{self._effective_model}",
                model=self._effective_model,
                independent=False,
                degraded=True,
            )
        return ReviewOutcome(
            verdict=verdict,
            reason=reason or "no reason given",
            reviewer=f"model:{self._effective_model}",
            model=self._effective_model,
            independent=self.independent,
        )

    def describe(self) -> dict[str, Any]:
        return {
            "kind": "model",
            "model": self._effective_model,
            "independent": self.independent,
            "available": self.available(),
            "config": self.config.to_dict(),
        }


_policy_cache: Optional[str] = None


def policy_text_default() -> str:
    """The in-repo policy text (``coworker/data/review_policy.md``) — reviewable and diffable."""
    global _policy_cache
    if _policy_cache is None:
        try:
            _policy_cache = _POLICY_PATH.read_text(encoding="utf-8")
        except OSError:
            _policy_cache = (
                "You are an independent reviewer. Reply with 'VERDICT: allow|ask|deny' and "
                "'REASON: …'. Fail closed: when unsure, answer ask."
            )
    return _policy_cache


def make_reviewer(
    settings: Optional[dict[str, Any]],
    *,
    provider: Any = None,
    session_model: str = "",
) -> Optional[ActionReviewer]:
    """Build the reviewer described by the global ``[review]`` table, or ``None`` when off."""
    config = ReviewConfig(
        enabled=bool((settings or {}).get("enabled", False)),
        model=str((settings or {}).get("model") or ""),
        on_unavailable=str((settings or {}).get("on_unavailable") or "ask"),
        timeout_seconds=float((settings or {}).get("timeout_seconds") or 20.0),
    )
    if not config.enabled:
        return None
    return ModelReviewer(
        provider,
        model=config.model,
        session_model=session_model,
        config=config,
    )
