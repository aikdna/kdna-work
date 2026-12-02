"""Per-turn background reflection — "was anything here worth keeping?" (阶段 12 / 方案 §4.4).

After a turn finishes, a **separate, lightweight judgement** reads a small digest of what
just happened and answers one question: is there a durable fact about the user, a working
note, or a reusable skill worth keeping? It then writes to storage. It is the growth loop's
only autonomous writer.

Six properties are load-bearing. Each is enforced here, and each is asserted in
``tests/test_growth_reflection.py`` / ``tests/phase12_growth_probe.py``:

1. **Off the main path.** The reflection runs as a background task *after* the turn's events
   are exhausted. It is never awaited by the turn, it cannot raise into it, and it reads a
   copy of the digest rather than the engine's live message list.
2. **It never touches the conversation or the system prompt.** It appends nothing to
   ``engine.messages`` and mutates no instruction string — so the prompt prefix (and the
   provider's prompt cache) is byte-identical before and after. What it writes is memory;
   memory is injected at the *next* session build as a frozen snapshot.
3. **It cannot install a skill.** The only skill-shaped output it has is a row in the
   proposal store, which is inert (``coworker/skills/proposals.py``). Promotion stays on the
   human doors, so a skill can never rewrite itself silently.
4. **It is bounded and honest.** Memory writes go through the capped files; a refusal
   (``memory_full``) is reported in the outcome and never worked around by dropping or
   truncating a line.
5. **Default off, and never silently spending.** ``[growth].enabled`` defaults to false: we
   meter the call (``usage.PURPOSE_REFLECTION``) but a background model call the user did not
   ask for is still spending, so it is opt-in (the same posture as 不变式 2's 默认关).
   Codex's own memory generation is also off by default; here the reason is the same.
6. **Failure is a no-op, not a failure of the turn.** No provider, no model, a timeout, a
   crash or unparseable output all end as ``ok: False`` with a reason and zero writes. For an
   optional background job the fail-closed answer is "do nothing", which is what happens.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .. import usage as _usage
from ..memory.bounded import BoundedMemoryStore
from ..skills.proposals import SkillProposalStore

logger = logging.getLogger("coworker.growth.reflector")

_POLICY_PATH = Path(__file__).resolve().parent.parent / "data" / "reflection_policy.md"

#: One reflection per this many turns, when it is switched on (Hermes forks its background
#: review "about every 10 turns"; the same cadence keeps the cost visible and bounded).
DEFAULT_EVERY_N_TURNS = 10

#: Turns shorter than this and with no tool calls are treated as chatter, not material
#: (Codex's generator skips short/active sessions; a one-line "thanks" is not a lesson).
DEFAULT_MIN_TURN_CHARS = 200

#: The digest is bounded so the extra call stays cheap and can never become a second full
#: context: the last user message and the assistant's final answer, clipped.
DEFAULT_MAX_DIGEST_CHARS = 4_000

#: Below this many characters the user message is not quoted at all.
_MIN_QUOTED_CHARS = 20


@dataclass(frozen=True)
class GrowthConfig:
    """The ``[growth]`` table (global-only — see :func:`coworker.config.growth_settings`)."""

    enabled: bool = False
    # Empty → the session's own model. It does not need to be independent (this is not a
    # reviewer), but it must be *named* to be switched on at all.
    model: str = ""
    every_n_turns: int = DEFAULT_EVERY_N_TURNS
    timeout_seconds: float = 20.0
    min_turn_chars: int = DEFAULT_MIN_TURN_CHARS
    max_digest_chars: int = DEFAULT_MAX_DIGEST_CHARS

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "model": self.model,
            "every_n_turns": self.every_n_turns,
            "timeout_seconds": self.timeout_seconds,
            "min_turn_chars": self.min_turn_chars,
            "max_digest_chars": self.max_digest_chars,
            "default_note": (
                "off by default: the reflection is a background model call the user did not "
                "ask for, so it is opt-in even though it is metered separately as 'reflection'"
            ),
        }


@dataclass
class ReflectionOutcome:
    """What one reflection pass did. Serialisable — this is what lands in the audit row."""

    attempted: bool = False
    ok: bool = False
    reason: str = ""
    skipped: str = ""
    model: str = ""
    digest_chars: int = 0
    memory_writes: list[dict[str, Any]] = field(default_factory=list)
    memory_refusals: list[dict[str, Any]] = field(default_factory=list)
    proposals: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        # Order matters: the audit row is truncated at 500 characters, so the two structural
        # claims the growth loop must be able to prove ("it wrote no conversation line" and
        # "it installed no skill") come first, where truncation cannot reach them.
        return {
            "writes_to_conversation": 0,
            "installs_skills": False,
            "ok": self.ok,
            "attempted": self.attempted,
            "skipped": self.skipped,
            "reason": self.reason,
            "model": self.model,
            "digest_chars": self.digest_chars,
            "memory_writes": self.memory_writes,
            "memory_refusals": self.memory_refusals,
            "proposals": self.proposals,
            "error": self.error,
        }


# --------------------------------------------------------------------------- #
# digest
# --------------------------------------------------------------------------- #
def _text_of(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


#: Credential-shaped **values** in free text. The audit table (`audit._sanitize_value`) redacts by
#: dict *key*; a chat message is one string, so the same intent needs a value mask here. Each
#: pattern uses ASCII boundaries ``(?<![A-Za-z0-9_])`` instead of ``\b`` because Python 3's
#: Unicode ``\w`` treats CJK characters as word chars (so ``\bsk-`` misses ``用sk-...``). The
#: replacement is the word the rest of the product already uses (`audit.py`: ``[redacted]``).
_REDACTED = "[redacted]"

_SECRET_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Complete PEM / PGP private key blocks first (preserves any safe text between two closed blocks).
    (
        re.compile(
            r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
        ),
        _REDACTED,
    ),
    # Truncated / unclosed PEM / PGP private key blocks (no closing END line required).
    (
        re.compile(r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*"),
        _REDACTED,
    ),
    # Embedded credentials in URLs (`scheme://user:pass@host` and empty-user `scheme://:pass@host`).
    (
        re.compile(r"://[^/\s:@]*:[^/\s@]+@"),
        f"://{_REDACTED}@",
    ),
    # OpenAI / Anthropic / DeepSeek keys (case-insensitive to cover uppercase `SK-`).
    (
        re.compile(r"(?i)(?<![A-Za-z0-9_])sk-(?:ant-)?[A-Za-z0-9_\-]{12,}"),
        _REDACTED,
    ),
    # Stripe-style secret / restricted / publishable keys (`sk_live_`, `sk_test_`, `rk_live_`, `pk_live_`).
    (
        re.compile(r"(?i)(?<![A-Za-z0-9_])(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9_\-]{8,}"),
        _REDACTED,
    ),
    # GitHub personal access / OAuth / app / fine-grained tokens.
    (
        re.compile(
            r"(?i)(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,})"
        ),
        _REDACTED,
    ),
    # Google API keys (`AIza...`).
    (
        re.compile(r"(?i)(?<![A-Za-z0-9_])AIza[0-9A-Za-z_\-]{20,}"),
        _REDACTED,
    ),
    # Slack tokens (`xoxb-`, `xoxa-`, `xoxp-`, `xoxr-`, `xoxs-`).
    (
        re.compile(r"(?i)(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9_\-]{8,}"),
        _REDACTED,
    ),
    # AWS access key IDs (`AKIA...` / `ASIA...`).
    (
        re.compile(r"(?i)(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{12,}(?![A-Za-z0-9_])"),
        _REDACTED,
    ),
    # HTTP Bearer authorization headers / inline Bearer tokens (before standalone JWT so `Bearer <jwt>` collapses cleanly).
    (
        re.compile(r"(?i)(?<![A-Za-z0-9_])Bearer\s+(?!\[redacted\])[A-Za-z0-9._\-+/=]{8,}"),
        _REDACTED,
    ),
    # HTTP Basic authorization headers / inline Basic base64 credentials (avoids prose like `Basic formatting`).
    (
        re.compile(
            r"(?<![A-Za-z0-9_])"
            r"(?:(?i:Authorization)\s*[:：=]\s*(?i:Basic)\s+(?!\[redacted\])[A-Za-z0-9+/=]{8,}"
            r"|(?i:Basic)\s+(?!\[redacted\])(?=[A-Za-z0-9+/=]*(?:[0-9+/=]|[A-Za-z0-9+/=][A-Z]))[A-Za-z0-9+/=]{8,})"
        ),
        _REDACTED,
    ),
    # Standalone JWTs (`eyJ... . eyJ... . sig`).
    (
        re.compile(
            r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-=]{8,}"
        ),
        _REDACTED,
    ),
    # Sensitive host credential paths at any depth (`/.password-store/...`, `/Users/alice/backup/.ssh/id_rsa`,
    # `/Users/alice/.kdnawork/state/secrets.json`, `~/.ssh/...`, `$HOME/...`, Windows paths, etc.).
    (
        re.compile(
            r"(?i)(?:(?<![A-Za-z0-9_])(?:~|[A-Za-z]:)|\$HOME)?"
            r"(?:[/\\][^/\\\s，；。！？、\"'”’`()（）\[\]【】<>]*)*"
            r"[/\\]\.(?:ssh|gnupg|aws|password-store|kube|netrc|npmrc|pypirc"
            r"|kdnawork[/\\]state[/\\]secrets\.json)"
            r"[^\s，；。！？、\"'”’`()（）\[\]【】<>]*"
        ),
        _REDACTED,
    ),
    # English & Chinese credential key-value assignments (halfwidth/fullwidth colon or `=`,
    # supporting paired quotes with spaces as well as unquoted symbol passwords).
    (
        re.compile(
            r"(?i)(?<![A-Za-z0-9])"
            r"(?P<prefix>(?:aws[_-]?secret[_-]?access[_-]?key|secret[_-]?access[_-]?key|"
            r"api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|"
            r"client[_-]?secret|secret[_-]?key|private[_-]?key|"
            r"token|secret|password|passwd|密码|口令|密钥|秘钥|令牌|私钥)"
            r"[\"']?\s*[:：=]\s*)"
            r"(?!\[redacted\](?:$|[\s，；。！？、\"'”’`()（）\[\]【】{}<>,.;:]))"
            r"(?:\"(?:\\.|[^\"\\\r\n])+\"|'(?:\\.|[^'\\\r\n])+'|“[^”\r\n]+”|‘[^’\r\n]+’|`[^`\r\n]+`|[^\s，；。！？、]+)"
        ),
        rf"\g<prefix>{_REDACTED}",
    ),
)
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = tuple(p for p, _ in _SECRET_REPLACEMENTS)


def redact_text(text: str) -> tuple[str, int]:
    """Mask credential-shaped values in one string. ``(masked, count)``; count is observable.

    This is a mask, not a guarantee: it exists so a *background* call never re-sends a key the
    person pasted into the conversation, and so a lesson cannot carry it into bounded memory. The
    count travels with the digest so "N spans were masked" is a fact, not a claim.
    """
    if not text:
        return "", 0
    masked = text
    count = 0
    for pattern, replacement in _SECRET_REPLACEMENTS:
        masked, hits = pattern.subn(replacement, masked)
        count += hits
    return masked, count


def build_turn_digest(
    messages: list[dict[str, Any]], *, max_chars: int = DEFAULT_MAX_DIGEST_CHARS
) -> dict[str, Any]:
    """A bounded digest of the LAST turn: the user's message + the final answer + tool names.

    Deliberately not a transcript. The reflector cannot re-read the conversation later, so
    feeding it one keeps this call's cost bounded and stops the reflection from becoming a
    second context window that has to be kept in sync.
    """
    last_user = ""
    last_assistant = ""
    tools: list[str] = []
    for message in messages or []:
        role = message.get("role")
        if role == "user":
            last_user = _text_of(message)
        elif role == "assistant":
            text = _text_of(message)
            if text.strip():
                last_assistant = text
            for call in message.get("tool_calls") or []:
                name = str(((call or {}).get("function") or {}).get("name") or "")
                if name and name not in tools:
                    tools.append(name)
    budget = max(0, int(max_chars or 0))
    # The *size* verdicts are taken on the text the person actually produced: masking shortens a
    # secret to `[redacted]`, and letting that shrink a real turn below the length gate would turn a
    # sensitive turn into "trivial" — the opposite of the intent.
    raw_user, raw_assistant = last_user, last_assistant
    chars = len(raw_user) + len(raw_assistant)
    user = raw_user if len(raw_user) >= _MIN_QUOTED_CHARS else ""
    half = max(0, budget // 2)
    assistant = raw_assistant
    if len(user) > half:
        user = user[:half]
    remaining = max(0, budget - len(user))
    if len(assistant) > remaining:
        assistant = assistant[:remaining]
    # 生成前脱敏: only what is actually sent is masked, and the count is carried so "N spans were
    # masked" is an observable fact rather than a claim.
    user, user_hits = redact_text(user)
    assistant, assistant_hits = redact_text(assistant)
    return {
        "user": user,
        "assistant": assistant,
        "tools": tools[:20],
        "chars": chars,
        "redactions": user_hits + assistant_hits,
    }


def _trivial(digest: dict[str, Any], *, min_turn_chars: int) -> bool:
    """A turn with no tool use and a short answer is chatter, not material."""
    if digest.get("tools"):
        return False
    return int(digest.get("chars") or 0) < int(min_turn_chars or 0)


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #
def parse_reflection(text: Optional[str]) -> dict[str, Any]:
    """Read ``PROFILE:`` / ``NOTES:`` / ``SKILL:`` / ``REASON:`` lines out of the reply.

    Unparseable input yields an empty result — the caller records a no-op outcome, so a model
    that wanders off-format cannot write anything at all.
    """
    parsed: dict[str, Any] = {"profile": [], "notes": [], "skills": [], "reason": ""}
    if not text:
        return parsed
    for raw in str(text).splitlines():
        line = raw.strip().lstrip("-*").strip()
        if not line:
            continue
        upper = line.upper()
        if upper in ("NONE", "NONE."):
            continue
        if upper.startswith("PROFILE:"):
            value = line.split(":", 1)[1].strip()
            if value:
                parsed["profile"].append(value)
        elif upper.startswith("NOTES:"):
            value = line.split(":", 1)[1].strip()
            if value:
                parsed["notes"].append(value)
        elif upper.startswith("SKILL:"):
            value = line.split(":", 1)[1].strip()
            if not value:
                continue
            name, _, rest = value.partition("|")
            name = name.strip()
            if name:
                parsed["skills"].append({"name": name, "description": rest.strip()})
        elif upper.startswith("REASON:"):
            parsed["reason"] = line.split(":", 1)[1].strip()[:400]
    return parsed


_policy_cache: Optional[str] = None


def policy_text_default() -> str:
    """The in-repo reflection policy (``coworker/data/reflection_policy.md``)."""
    global _policy_cache
    if _policy_cache is None:
        try:
            _policy_cache = _POLICY_PATH.read_text(encoding="utf-8")
        except OSError:
            _policy_cache = (
                "You review one finished turn. Reply with at most one 'PROFILE: <fact about "
                "the user>' line, one 'NOTES: <working note>' line and one 'SKILL: <name> | "
                "<when to use>' line, or the single word NONE. Never repeat what the turn "
                "already recorded. Never record credentials or one-off task details."
            )
    return _policy_cache


def budget_blocked() -> str:
    """The configured usage ceiling as a skip reason — ``""`` when there is room.

    低额度不做: reuses the product's own gate (`usage.check_limits` — the same call the main path
    makes before a model call), so "out of budget" has one definition. Off by default: metering
    never gates unless the user configured `[usage.limit]`.
    """
    try:
        _usage.check_limits()
    except _usage.UsageLimitExceeded as exc:
        return str(exc) or "usage limit reached"
    except Exception:  # noqa: BLE001 — a broken ledger means "no gate" (default off)
        return ""
    return ""


class TurnReflector:
    """The background judgement itself. One provider call, one bounded result."""

    def __init__(
        self,
        provider: Any,
        *,
        memory: BoundedMemoryStore,
        proposals: Optional[SkillProposalStore] = None,
        model: str = "",
        session_model: str = "",
        config: Optional[GrowthConfig] = None,
        policy_text: Optional[str] = None,
    ) -> None:
        self.provider = provider
        self.memory = memory
        self.proposals = proposals or SkillProposalStore()
        self.config = config or GrowthConfig(enabled=True)
        self.session_model = session_model
        self.policy_text = policy_text if policy_text is not None else policy_text_default()
        self._effective_model = (model or session_model or "").strip()
        self._turns_seen = 0

    # -- availability -----------------------------------------------------------
    def available(self) -> bool:
        return bool(self.provider is not None and self._effective_model)

    def enabled(self) -> bool:
        return bool(self.config.enabled and self.available())

    def due(self) -> bool:
        """Cadence gate: one reflection per ``every_n_turns`` turns."""
        n = max(1, int(self.config.every_n_turns or 1))
        return (self._turns_seen + 1) % n == 0

    def note_turn(self) -> int:
        self._turns_seen += 1

    def budget_blocked(self) -> str:
        """Instance view of :func:`budget_blocked` (same answer, callable from a reflector)."""
        return budget_blocked()
        return self._turns_seen

    def describe(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled(),
            "configured": bool(self.config.enabled),
            "available": self.available(),
            "model": self._effective_model,
            "own_model": bool((self.config.model or "").strip()),
            "config": self.config.to_dict(),
        }

    # -- the call ---------------------------------------------------------------
    def _messages(self, digest: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {"role": "system", "content": self.policy_text},
            {
                "role": "user",
                "content": (
                    "One finished turn. Decide what, if anything, is worth keeping.\n\n"
                    + json.dumps(digest, indent=2, ensure_ascii=False)
                ),
            },
        ]

    def reflect(
        self, digest: dict[str, Any], *, session_id: str = "", apply: bool = True
    ) -> ReflectionOutcome:
        """One pass. Never raises; every failure mode is a no-op with a stated reason."""
        outcome = ReflectionOutcome(digest_chars=int(digest.get("chars") or 0))
        if not self.config.enabled:
            outcome.skipped = "disabled"
            return outcome
        if not self.available():
            outcome.skipped = "unavailable"
            return outcome
        if _trivial(digest, min_turn_chars=self.config.min_turn_chars):
            outcome.skipped = "trivial_turn"
            return outcome
        blocked = self.budget_blocked()
        if blocked:
            # 低额度不做: the person's own ceiling outranks a background nicety.
            outcome.skipped = "budget"
            outcome.reason = blocked
            return outcome
        outcome.attempted = True
        outcome.model = self._effective_model
        try:
            # The extra call carries its own purpose, so it can never hide inside "main".
            with _usage.scope(session_id=session_id, purpose=_usage.PURPOSE_REFLECTION):
                turn = self.provider.complete(
                    model=self._effective_model, messages=self._messages(digest)
                )
        except Exception as exc:  # noqa: BLE001 — background work never raises into a turn
            logger.warning("reflection call failed", exc_info=True)
            outcome.error = type(exc).__name__
            outcome.reason = "reflection call failed"
            return outcome
        parsed = parse_reflection(getattr(turn, "text", None))
        outcome.reason = parsed.get("reason") or ""
        if not (parsed["profile"] or parsed["notes"] or parsed["skills"]):
            outcome.reason = outcome.reason or "nothing worth keeping"
            return outcome
        if not apply:
            outcome.ok = True
            outcome.reason = outcome.reason or "parsed (not applied)"
            return outcome
        self._apply(parsed, outcome, session_id=session_id)
        outcome.ok = True
        return outcome

    def _apply(
        self, parsed: dict[str, Any], outcome: ReflectionOutcome, *, session_id: str
    ) -> None:
        """Write the accepted lines. A full file refuses; the refusal is reported as-is."""
        for kind, key in (("user_profile", "profile"), ("agent_notes", "notes")):
            lines = parsed.get(key) or []
            if not lines:
                continue
            result = self.memory.file(kind).add_many(lines)
            if result.get("ok"):
                outcome.memory_writes.append({"kind": kind, **result})
            else:
                # Never worked around: the cap is the cap (模块 docstring, property 4).
                outcome.memory_refusals.append({"kind": kind, **result})
        for skill in parsed.get("skills") or []:
            result = self.proposals.add(
                name=skill.get("name", ""),
                description=skill.get("description", ""),
                source="reflection",
                session_id=session_id,
            )
            if result.get("ok"):
                entry = {"name": skill.get("name", ""), "state": "proposed"}
                if result.get("dropped"):
                    # Track G · G4 (2026-09-25): the proposal store is bounded at 50 and keeps the
                    # newest, so parking an idea past the cap removes the oldest one. That used to
                    # happen with nothing anywhere recording it; the reflection's audit row
                    # (`_record_reflection`) is where it becomes answerable, so name what went.
                    entry["dropped_older"] = int(result["dropped"])
                    entry["dropped_names"] = list(result.get("dropped_names") or [])
                outcome.proposals.append(entry)


def make_reflector(
    settings: Optional[dict[str, Any]],
    *,
    provider: Any = None,
    memory: BoundedMemoryStore,
    proposals: Optional[SkillProposalStore] = None,
    session_model: str = "",
) -> Optional[TurnReflector]:
    """Build the reflector described by the global ``[growth]`` table, or ``None`` when off."""
    table = dict(settings or {})
    config = GrowthConfig(
        enabled=bool(table.get("enabled", False)),
        model=str(table.get("model") or ""),
        every_n_turns=int(table.get("every_n_turns") or DEFAULT_EVERY_N_TURNS),
        timeout_seconds=float(table.get("timeout_seconds") or 20.0),
        min_turn_chars=int(table.get("min_turn_chars") or DEFAULT_MIN_TURN_CHARS),
        max_digest_chars=int(table.get("max_digest_chars") or DEFAULT_MAX_DIGEST_CHARS),
    )
    if not config.enabled:
        return None
    return TurnReflector(
        provider,
        memory=memory,
        proposals=proposals,
        model=config.model,
        session_model=session_model,
        config=config,
    )
