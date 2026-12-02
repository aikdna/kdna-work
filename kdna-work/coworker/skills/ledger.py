"""Skill provenance + the append-only change ledger (阶段 12 / benchmark §3.1).

Two questions this module makes answerable from data rather than from a claim:

1. **Where did this skill come from?** :func:`provenance_of` resolves a skill folder +
   its frontmatter + its ledger rows into ``{author, upstream, version, digest, origin,
   first_seen_at, last_actor}``.
2. **Who changed it, and what did it look like before?** Every mutation appends one JSONL
   row with the before/after content digests. A rewrite therefore cannot be silent: the
   skill text can never change without a row that names the actor and both hashes.

The disclaimer is load-bearing and travels with every provenance record
(:data:`VERIFICATION_DISCLAIMER`, lifted from OpenClaw's ``skills verify`` wording, which
says out loud what a scanner cannot do): **verified ≠ safe**. A digest proves the bytes did
not change; it says nothing about whether loading those bytes is a good idea, and it is not
an authorisation.

The ledger is **telemetry, not a gate** (Hermes' curator ledger has the same stated property):
a failed append is logged and swallowed, because losing a telemetry row must never block the
user's actual edit. The digest is computed from the files, so provenance stays true even if
the ledger is lost.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..secrets import state_dir

logger = logging.getLogger("coworker.skills.ledger")

#: Carried on every provenance record. OpenClaw's `skills verify` says the same thing about
#: its own scan reports; copying the mechanism means copying the honesty about it.
VERIFICATION_DISCLAIMER = (
    "Verified ≠ safe. A provenance row, a signature or a scan records what was seen at one "
    "moment; it is not a promise that the skill is safe, and it is not an authorisation to "
    "load or run it. Read the instructions before relying on them — a skill is injected into "
    "the model's context as instructions, not executed as code."
)

#: The actor vocabulary. Free-form strings are allowed (they land verbatim in the row), but
#: these are the ones the codebase writes, so "who changed this" is greppable.
ACTOR_USER = "user"
ACTOR_IMPORT = "import"
ACTOR_CURATOR = "curator"
ACTOR_REFLECTION = "reflection"


def agent_actor(session_id: str = "") -> str:
    """The actor string for a change the model made inside a session."""
    sid = (session_id or "").strip()
    return f"agent:{sid}" if sid else "agent"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def content_digest(folder: str | Path) -> str:
    """sha256 over the skill folder: sorted relative paths + bytes.

    Covers every bundled file, not just ``SKILL.md`` — a script swapped out beside an
    unchanged skill file is still a change.
    """
    root = Path(folder)
    sha = hashlib.sha256()
    try:
        files = sorted(p for p in root.rglob("*") if p.is_file())
    except OSError:
        return ""
    for path in files:
        try:
            rel = path.relative_to(root).as_posix()
            data = path.read_bytes()
        except OSError:
            continue
        sha.update(rel.encode("utf-8"))
        sha.update(b"\0")
        sha.update(hashlib.sha256(data).digest())
    return sha.hexdigest()


def file_digest(path: str | Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _frontmatter(skill_md: Path) -> dict[str, str]:
    """The provenance-carrying frontmatter keys, as written by an author or an importer."""
    out: dict[str, str] = {}
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError:
        return out
    if not text.startswith("---"):
        return out
    end = text.find("\n---", 3)
    if end == -1:
        return out
    for line in text[3:end].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = key.strip().lower(), value.strip()
        if key in ("author", "upstream", "version", "source", "license", "homepage"):
            out[key] = value
    return out


class SkillLedger:
    """Append-only JSONL of every skill mutation, plus the provenance read side."""

    def __init__(self, path: Optional[str | Path] = None) -> None:
        self.path = Path(path) if path else state_dir() / "skills-ledger.jsonl"
        self._lock = threading.RLock()

    # -- write ------------------------------------------------------------------
    def append(
        self,
        *,
        actor: str,
        action: str,
        name: str,
        scope: str = "",
        before_sha256: str = "",
        after_sha256: str = "",
        provenance: Optional[dict[str, Any]] = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Append one row. Never raises: the ledger is telemetry, not a gate."""
        row = {
            "at": _now_iso(),
            "actor": str(actor or ""),
            "action": str(action or ""),
            "name": str(name or ""),
            "scope": str(scope or ""),
            "before_sha256": str(before_sha256 or ""),
            "after_sha256": str(after_sha256 or ""),
            "provenance": dict(provenance or {}),
            "note": str(note or ""),
            # The digest is not a safety claim; say so in the row itself.
            "disclaimer": VERIFICATION_DISCLAIMER,
        }
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        except OSError:
            logger.warning("skill ledger append failed for %s", name, exc_info=True)
        return row

    # -- read -------------------------------------------------------------------
    def rows(
        self, *, name: Optional[str] = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        """The most recent rows, newest last (append order). Unreadable → ``[]``."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if name and str(row.get("name") or "") != name:
                continue
            out.append(row)
        if limit and limit > 0:
            return out[-limit:]
        return out

    def last_for(self, name: str) -> Optional[dict[str, Any]]:
        rows = self.rows(name=name, limit=1)
        return rows[-1] if rows else None

    def first_for(self, name: str) -> Optional[dict[str, Any]]:
        rows = self.rows(name=name, limit=0)
        return rows[0] if rows else None


def provenance_of(
    folder: str | Path,
    *,
    ledger: Optional[SkillLedger] = None,
    scope: str = "",
) -> dict[str, Any]:
    """Resolve one skill's provenance from its files + its ledger rows.

    ``origin`` is one of ``upstream`` (the frontmatter names an upstream/author we did not
    write), ``imported`` (a ledger row with actor ``import``), ``local`` (created here), or
    ``unknown`` (no ledger row and no frontmatter — e.g. a folder dropped in by hand).
    ``unknown`` is reported as ``unknown``; it is never quietly upgraded to ``local``.
    """
    path = Path(folder)
    ledger = ledger or SkillLedger()
    name = path.name
    fm = _frontmatter(path / "SKILL.md")
    first = ledger.first_for(name)
    last = ledger.last_for(name)
    author = fm.get("author") or ""
    upstream = fm.get("upstream") or ""
    origin = "unknown"
    first_provenance = dict((first or {}).get("provenance") or {})
    first_actor = str((first or {}).get("actor") or "")
    declared_source = str(fm.get("source") or first_provenance.get("source") or "")
    if upstream or author:
        origin = "upstream"
    elif first is not None:
        origin = "imported" if first_actor == ACTOR_IMPORT or declared_source in (
            "uploaded",
            "imported",
        ) else "local"
    created_at = str((first or {}).get("at") or "")
    digest = content_digest(path)
    ledger_digest = str((last or {}).get("after_sha256") or "")
    return {
        "name": name,
        "scope": scope,
        "path": str(path),
        "origin": origin,
        "author": author,
        "upstream": upstream,
        "version": fm.get("version") or "",
        "license": fm.get("license") or "",
        "homepage": fm.get("homepage") or "",
        "source": declared_source,
        "digest": digest,
        # 阶段 13 (audit fix P1-6): the ledger only records writes that go through the
        # store's API. A folder edited directly on disk (an editor, a sync client, a
        # script) leaves no row — so the provenance payload compares the live digest with
        # the last recorded one and says so (`digest_mismatch`) instead of the difference
        # being invisible.
        "ledger_digest": ledger_digest,
        "digest_mismatch": bool(ledger_digest) and ledger_digest != digest,
        "first_seen_at": created_at,
        "last_actor": str((last or {}).get("actor") or ""),
        "last_action": str((last or {}).get("action") or ""),
        "last_change_at": str((last or {}).get("at") or ""),
        "changes": len(ledger.rows(name=name, limit=0)),
        "disclaimer": VERIFICATION_DISCLAIMER,
    }
