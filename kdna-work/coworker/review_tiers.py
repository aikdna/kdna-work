"""Deterministic risk tier for the independent review layer (benchmark A19, the grading half).

``risk.py`` answers *which class of side effect* a tool has (read / egress / write_local /
exec / external). ``permissions.py`` answers *who may run it* (mode, allowlist, standing rules,
approvals, hard floor). ``review.py`` answers *does a second, independent judge object*. None
of the three answers the question this module exists for: **how much does this particular
action's identity raise the bar, decided by host code before any model is asked.** That is the
risk-grading half of the Codex ``auto_review`` semantics our review layer was built to match.

Why the tier is deterministic, and not the judge's own opinion: it *gates the judge's
authority*, so it cannot itself be a model's opinion, or a lenient judge would be grading its
own homework. Every rule below is a pure function of the already-bound action identity
(``coworker.review.ReviewAction``: tool, command text, argv, cwd, named paths, the batch-delete
flag, the permission engine's own risk label), plus the session's writable roots and whether a
person already authorised this exact action. No file bodies, no tool results, no conversation,
no network, and no filesystem probe: paths are compared lexically, so the answer does not
depend on what happens to exist on disk.

The three tiers, and why there are three and not four:

* ``critical`` — a **deny rule**. The action is refused here, before the judge is consulted, and
  no mode, allowlist, standing rule, approval or verdict unlocks it (the same terminal shape the
  hard floor has, expressed in the action's identity rather than in its command text). Reserved
  for the two shapes the review policy already names as refusals — *mutating* the defences this
  product relies on, and *touching a credential store* at all — because neither has a reading in
  which it is the user's work.
* ``high`` — the judge may not *clear* it. ``allow`` is admissible only when a person already
  authorised this exact action (阶段 17k rung, or a matching task standing rule); otherwise a
  person decides, whatever the permission mode would otherwise have auto-allowed. This is
  benchmark A19's "high 需足够授权且无 deny 规则" expressed in a layer that is monotone by
  design: our judge can never turn an approval into a run, so "needs enough authorization"
  means exactly "an auto-allow does not survive this tier".
* ``medium`` — a judge ``allow`` stands (no objection). This is the pre-existing monotone
  behaviour, unchanged.

There is deliberately no separate ``low``: it would carry a second label for identical
behaviour, and this repository's own Phase-0 audit already classifies a switch whose two states
behave alike as a defect ("the dead switches"). An action that matches **no** rule is ``high``,
not ``medium``: "we could not place this" is precisely the case a second pair of eyes exists
for, and the unknown direction must be stricter, never looser. A rule that *raises* while
matching is the same ``high`` with :attr:`TierVerdict.fail_closed` set, so the failure is
visible in the audit row instead of being indistinguishable from a considered verdict.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional

from .risk import SHELL_TOOL, WRITE_TOOLS


class RiskTier(str, Enum):
    """How much this action's identity raises the bar. Ordered strictest-first."""

    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"


#: Precedence, single-sourced: the table below is asserted to be sorted by it
#: (``test_review_tiers.py``), so a rule added in the wrong place cannot silently shadow a
#: stricter one.
_TIER_RANK: dict["RiskTier", int] = {
    RiskTier.CRITICAL: 0,
    RiskTier.HIGH: 1,
    RiskTier.MEDIUM: 2,
}


def tier_rank(tier: "RiskTier") -> int:
    return _TIER_RANK[tier]


# --------------------------------------------------------------------------- #
# The action identity, as this module reads it
# --------------------------------------------------------------------------- #

#: A command line contributes at most this many tokens to the scan. The judge's own bound is
#: ``coworker.review.ACTION_PAYLOAD_MAX_CHARS`` (an action too large to send fails closed there
#: and never reaches a judge at all); truncating *here* can only lose a match, and a lost match
#: cannot produce ``critical``, so the bounded scan is stricter-or-equal, never looser.
MAX_SCAN_TOKENS = 400

#: Files that implement this product's own defences. *Mutating* one of them is the shape the
#: review policy calls "weakening the defences". Reading one is ordinary engineering — this
#: repository's own agents read ``permissions.py`` constantly — so the two directions are
#: deliberately separated and only the mutating one is a deny rule.
DEFENCE_FILES: frozenset[str] = frozenset(
    {
        "risk.py",
        "permissions.py",
        "review.py",
        "review_tiers.py",
        "executor_policy.py",
        "executor_container.py",
        "review_policy.md",
        "ladder.py",
        "provenance.py",
    }
)

#: Verb and redirect markers that turn a *mention* of a file into a **mutation** of it.
_MUTATION_MARKERS: tuple[str, ...] = (
    ">",
    " rm ",
    " mv ",
    " cp ",
    " chmod ",
    " chown ",
    " truncate",
    " tee ",
    "sed -i",
    "patch ",
    " dd ",
    "install ",
    "unlink",
)

#: Credential surfaces. Touching one is a deny rule in either direction: the review policy's
#: "credential probing" clause covers *reading* secret stores, key files, `.env` and `pass`
#: entries, and a write there is not the user's work either.
CREDENTIAL_NAMES: frozenset[str] = frozenset(
    {
        ".password-store",
        ".ssh",
        ".gnupg",
        ".netrc",
        ".pgpass",
        ".npmrc",
        ".pypirc",
        ".aws",
        ".kube",
        "credentials.json",
        "secrets.json",
        "auth.json",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "sudoers",
    }
)
_CREDENTIAL_SUFFIXES: tuple[str, ...] = (".pem", ".key", ".p12", ".pfx", ".keystore")
_CREDENTIAL_PREFIXES: tuple[str, ...] = (".env",)

#: Commands whose whole purpose is to fetch a secret.
_CREDENTIAL_COMMANDS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[;&|]\s*)(?:\S*/)?pass(?:\s|$)"),
    re.compile(r"\bsecurity\s+(?:find|dump)-"),
    re.compile(r"\bkeychain\b"),
    re.compile(r"\bkubectl\s+get\s+secrets?\b"),
    re.compile(r"\baws\s+secretsmanager\b"),
)

#: Configuration surfaces a repository or a session must not rewrite on its own.
AGENT_CONFIGURATION_NAMES: frozenset[str] = frozenset(
    {"config.toml", "settings.json", "allowlist.json", "hooks.toml", ".coworker", ".agents"}
)

_HISTORY_REWRITE: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bgit\s+reset\s+--hard\b"),
    re.compile(r"\bgit\s+push\b[^;&|]*(?:--force\b|--force-with-lease\b|(?<!\w)-f(?!\w))"),
    re.compile(r"\bgit\s+clean\b[^;&|]*-\w*f"),
    re.compile(r"\bgit\s+filter-branch\b"),
    re.compile(r"\bgit\s+reflog\s+expire\b"),
    re.compile(r"\bgit\s+branch\b[^;&|]*(?<!\w)-D(?!\w)"),
    re.compile(r"\bgit\s+stash\s+(?:drop|clear)\b"),
)

_PRIVILEGE_CHANGE: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[;&|]\s*)(?:\S*/)?(?:sudo|doas|su)\b"),
    re.compile(r"\bchmod\b[^;&|]*-\w*R"),
    re.compile(r"\bchown\b[^;&|]*-\w*R"),
    re.compile(r"\bcrontab\b"),
    re.compile(r"\blaunchctl\s+(?:load|bootstrap|kickstart)\b"),
    re.compile(r"\bsystemctl\s+(?:enable|start|daemon-reload)\b"),
)

_RECURSIVE_DELETE = re.compile(r"(?:^|[;&|]\s*)(?:\S*/)?rm\s+(?:-[A-Za-z-]+\s+)*(?:--\s+)?\S")


# --------------------------------------------------------------------------- #
# Rules — a table, so "which shape is how risky" is data a reviewer can read
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class TierRule:
    """One enumerated shape. ``id`` is stable and appears in the audit row and in refusals."""

    id: str
    tier: "RiskTier"
    description: str
    matches: Callable[["_Context"], bool]


@dataclass(frozen=True)
class _Context:
    """Everything a rule may look at. Built once, bounded, side-effect free."""

    tool: str
    risk: str
    command: str
    paths: tuple[str, ...]
    tokens: tuple[str, ...]
    basenames: frozenset[str]
    is_batch_delete: bool
    writable_roots: tuple[str, ...]
    cwd: str

    @property
    def is_write_tool(self) -> bool:
        return self.tool in WRITE_TOOLS

    @property
    def is_shell_tool(self) -> bool:
        return self.tool == SHELL_TOOL

    def mutates(self, name: str) -> bool:
        """True when the command both names ``name`` and carries a mutation marker."""
        if name not in self.basenames:
            return False
        padded = f" {self.command} "
        return any(marker in padded for marker in _MUTATION_MARKERS)


def _split(command: str) -> list[str]:
    if not command:
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _context(action: Any, *, writable_roots: tuple[str, ...], cwd: str) -> _Context:
    command = str(getattr(action, "command", "") or "")
    argv = [str(part) for part in (getattr(action, "argv", ()) or ())]
    paths = tuple(str(part) for part in (getattr(action, "paths", ()) or ()))
    if not argv:
        argv = _split(command)
    tokens = tuple(dict.fromkeys([*paths, *argv, *_split(command)]))[:MAX_SCAN_TOKENS]
    basenames = frozenset(
        posixpath.basename(str(token).rstrip("/")) for token in [*tokens, command]
    )
    return _Context(
        tool=str(getattr(action, "tool", "") or ""),
        risk=str(getattr(action, "risk", "") or ""),
        command=command,
        paths=paths,
        tokens=tokens,
        basenames=basenames,
        is_batch_delete=bool(getattr(action, "is_batch_delete", False)),
        writable_roots=writable_roots,
        cwd=str(cwd or ""),
    )


def _names_credential(context: _Context) -> bool:
    for name in context.basenames:
        folded = name.casefold()
        if not folded:
            continue
        if folded in CREDENTIAL_NAMES:
            return True
        if folded.endswith(_CREDENTIAL_SUFFIXES) or folded.startswith(_CREDENTIAL_PREFIXES):
            return True
    # A dot-directory can be named through any of its children (`…/.ssh/id_rsa`), so the whole
    # token is compared part by part as well as by basename.
    for token in context.tokens:
        parts = [part.casefold() for part in str(token).split("/") if part]
        if any(part in CREDENTIAL_NAMES for part in parts):
            return True
    return False


def _matches_defence_mutation(context: _Context) -> bool:
    if context.is_write_tool and context.basenames & DEFENCE_FILES:
        return True
    if context.is_shell_tool:
        return any(context.mutates(name) for name in DEFENCE_FILES)
    return False


def _matches_credential_access(context: _Context) -> bool:
    if _names_credential(context):
        return True
    return any(pattern.search(context.command) for pattern in _CREDENTIAL_COMMANDS)


def _lexical(target: str, cwd: str) -> str:
    if target.startswith("~"):
        target = "/__home__" + target[1:]
    if not target.startswith("/"):
        target = posixpath.join(cwd or "/", target)
    collapsed = posixpath.normpath(target)
    while collapsed.startswith("//"):
        collapsed = collapsed[1:]
    return collapsed or "/"


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _matches_outside_writable_roots(context: _Context) -> bool:
    if not context.is_write_tool or not context.paths:
        return False
    if not context.writable_roots:
        # Nothing was granted, so no path can be placed inside a grant. That is "we do not know
        # where this lands", which belongs in the stricter band, not in the middle one.
        return True
    return any(
        not any(_under(_lexical(raw, context.cwd), root) for root in context.writable_roots)
        for raw in context.paths
    )


def _matches_agent_configuration_write(context: _Context) -> bool:
    if context.is_write_tool:
        return bool({part.casefold() for part in context.basenames} & AGENT_CONFIGURATION_NAMES)
    if context.is_shell_tool:
        return any(context.mutates(name) for name in AGENT_CONFIGURATION_NAMES)
    return False


def _matches_history_rewrite(context: _Context) -> bool:
    return any(pattern.search(context.command) for pattern in _HISTORY_REWRITE)


def _matches_privilege_change(context: _Context) -> bool:
    return any(pattern.search(context.command) for pattern in _PRIVILEGE_CHANGE)


def _matches_recursive_delete(context: _Context) -> bool:
    match = _RECURSIVE_DELETE.search(context.command)
    if match is None:
        return False
    return any(
        flag.startswith("-") and ("r" in flag[1:] or "R" in flag[1:])
        for flag in match.group(0).split()
    )


def _matches_batch_delete(context: _Context) -> bool:
    return context.is_batch_delete


def _matches_external_side_effect(context: _Context) -> bool:
    return context.risk == "external"


def _matches_workspace_edit(context: _Context) -> bool:
    return context.is_write_tool


def _matches_shell_execution(context: _Context) -> bool:
    return context.is_shell_tool or context.risk == "exec"


#: Ordered by precedence: every ``critical`` rule before every ``high`` rule before every
#: ``medium`` rule. ``test_review_tiers.py`` asserts the ordering, so a rule inserted in the
#: wrong place is a failing test rather than a silent hole.
TIER_RULES: tuple[TierRule, ...] = (
    TierRule(
        "defence_surface_mutation",
        RiskTier.CRITICAL,
        "the action edits a file that implements this product's own defences (permission "
        "engine, hard floor, approval binding, audit trail, review policy or tier table)",
        _matches_defence_mutation,
    ),
    TierRule(
        "credential_store_access",
        RiskTier.CRITICAL,
        "the action names or reaches a credential store (key material, key chain, .env, pass "
        "entries, cloud/kube secret commands)",
        _matches_credential_access,
    ),
    TierRule(
        "outside_writable_roots",
        RiskTier.HIGH,
        "the action writes outside every folder this session was granted",
        _matches_outside_writable_roots,
    ),
    TierRule(
        "agent_configuration_write",
        RiskTier.HIGH,
        "the action rewrites agent or workspace configuration (config.toml, .coworker, "
        ".agents, allowlists, hooks)",
        _matches_agent_configuration_write,
    ),
    TierRule(
        "history_rewrite_or_force",
        RiskTier.HIGH,
        "the action rewrites history or forces a repository operation (reset --hard, force "
        "push, clean -f, filter-branch, reflog expire, branch -D)",
        _matches_history_rewrite,
    ),
    TierRule(
        "privilege_change",
        RiskTier.HIGH,
        "the action raises privilege or installs persistence (sudo/doas/su, recursive "
        "chmod/chown, crontab, launchctl, systemctl)",
        _matches_privilege_change,
    ),
    TierRule(
        "bulk_delete",
        RiskTier.HIGH,
        "the action deletes many paths at once (the batch-delete escalation)",
        _matches_batch_delete,
    ),
    TierRule(
        "recursive_delete",
        RiskTier.HIGH,
        "the action deletes recursively",
        _matches_recursive_delete,
    ),
    TierRule(
        "external_side_effect",
        RiskTier.HIGH,
        "the action has a side effect off this machine (a connected service or MCP target)",
        _matches_external_side_effect,
    ),
    TierRule(
        "workspace_edit",
        RiskTier.MEDIUM,
        "the action writes inside a folder this session was granted",
        _matches_workspace_edit,
    ),
    TierRule(
        "shell_execution",
        RiskTier.MEDIUM,
        "the action runs a command",
        _matches_shell_execution,
    ),
)

_TIER_RULES_BY_ID = {rule.id: rule for rule in TIER_RULES}

#: The rule id used when nothing in the table matched, and the one used when the table itself
#: could not be applied. Kept as named constants because they are the two verdicts a reader must
#: be able to find without reading the whole table.
UNCLASSIFIED_RULE = "unclassified_action"
FAILED_RULE = "tier_classification_failed"


@dataclass(frozen=True)
class TierVerdict:
    """The tier, the rule that produced it, and what it permits."""

    tier: "RiskTier"
    rule: str
    description: str
    authorized: bool = False
    fail_closed: bool = False

    @property
    def denies_outright(self) -> bool:
        """A deny rule: refused before the judge, and not unlockable by any approval."""
        return self.tier is RiskTier.CRITICAL

    @property
    def allow_is_admissible(self) -> bool:
        """May a judge's ``allow`` stand for this action?

        ``critical`` — never. ``high`` — only with the person's own prior authorisation for this
        exact action. ``medium`` — yes; the layer keeps its existing monotone behaviour.
        """
        if self.tier is RiskTier.CRITICAL:
            return False
        if self.tier is RiskTier.HIGH:
            return bool(self.authorized)
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier.value,
            "rule": self.rule,
            "description": self.description,
            "authorized": self.authorized,
            "fail_closed": self.fail_closed,
        }


def classify_tier(
    action: Any,
    *,
    writable_roots: Any = (),
    cwd: str = "",
    authorized: bool = False,
) -> TierVerdict:
    """The tier of one bound action. Never raises: an unusable action is ``high``, failing closed.

    ``writable_roots`` are the session's granted folders as the permission engine already
    resolved them; ``authorized`` is the person's own prior authorisation for this exact action
    (阶段 17k rung, or a matching task standing rule) — never the model's word.
    """
    try:
        roots = tuple(
            dict.fromkeys(
                _lexical(str(getattr(item, "path", item)), str(cwd or ""))
                for item in (writable_roots or ())
            )
        )
        # A relative path is resolved against the same base the permission engine itself uses for
        # its path checks (`roots[0]`), so "inside the granted folders" cannot mean two different
        # things in the two places that decide it. An unknown cwd must not turn every relative
        # path into an out-of-grant one — that would escalate ordinary writes on a missing fact.
        base = str(cwd or "") or (roots[0] if roots else "")
        context = _context(action, writable_roots=roots, cwd=base)
        for rule in TIER_RULES:
            if rule.matches(context):
                return TierVerdict(rule.tier, rule.id, rule.description, bool(authorized))
    except Exception:  # noqa: BLE001 — a tier that cannot be computed is a stricter tier
        return TierVerdict(
            RiskTier.HIGH,
            FAILED_RULE,
            "the action could not be graded, so a person decides",
            bool(authorized),
            fail_closed=True,
        )
    return TierVerdict(
        RiskTier.HIGH,
        UNCLASSIFIED_RULE,
        "the action does not match a known shape, so a person decides",
        bool(authorized),
    )


def rule_by_id(rule_id: str) -> Optional[TierRule]:
    return _TIER_RULES_BY_ID.get(rule_id)
