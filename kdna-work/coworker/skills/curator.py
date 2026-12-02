"""Skill lifecycle — idle-triggered curation, archive-only, pinned exempt (阶段 12 / 方案 §4.4).

The lifecycle is three states and no deletions:

``active`` → ``stale`` → ``archived``
    A skill that has not been loaded for ``stale_after_days`` (default 30) is marked
    **stale** — a label in the state file, nothing moves. One that has not been used for
    ``archive_after_days`` (default 90) is **archived**: its folder moves from the global
    skills dir to ``<state>/skills-archive/<name>``. Archiving is a move, so ``restore``
    brings it back byte-identical, and **nothing is ever deleted** (Hermes' curator rule;
    方案 §4.4 wrote it down before any code existed).

Four properties that are enforced here rather than promised:

1. **Idle-triggered, never a timer.** :meth:`SkillCurator.maybe_curate` is *called* at an
   idle boundary (a turn finished and nothing is running) and refuses to do anything when
   the last curation is younger than ``min_interval_hours`` (default 24h). There is no
   scheduler, no background thread and no sleep in this module — that is what keeps it off
   the "定时器" side of 方案 §4.4.
2. **Pinned skills are exempt** from both transitions (and from auto-merge).
3. **Auto-merge is off by default** and needs an explicit ``[skills] auto_merge = true``.
   When it is on, the only merge it performs is *identical-content de-duplication*
   (the same instructions + bundled files under two folders, whatever each is named): it
   archives the redundant copy and records the digest on both sides of the ledger row.
   Merging two skills whose instructions differ stays a human decision, because that is a
   content decision, not bookkeeping.
4. **The repo is never touched.** Project-scoped skills live in a git repository, so the
   curator reports them as ``in_repo`` and leaves them alone; only ``<state>/skills`` is
   eligible for a move. (A tool that silently moved files inside the user's repo would be a
   repo mutation nobody asked for.)

The clock starts when the curator **first sees** a skill: a skill that predates this feature
gets ``first_seen_at = now`` and ``last_used_at = None``, so enabling the curator can never
sweep a machine's existing library into the archive on day one.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from ..secrets import state_dir, write_private_text
from .ledger import ACTOR_CURATOR, SkillLedger, content_digest

logger = logging.getLogger("coworker.skills.curator")

DEFAULT_STALE_AFTER_DAYS = 30
DEFAULT_ARCHIVE_AFTER_DAYS = 90
DEFAULT_MIN_INTERVAL_HOURS = 24.0

#: Written into the state file so an operator can tell a configured default from a decision.
_STATE_NOTE = (
    "Lifecycle bookkeeping only: this file records when each skill was last loaded and "
    "whether it was pinned, stale or archived. Archiving moves a folder into "
    "<state>/skills-archive — it never deletes, and `skills restore` brings it back."
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str) -> Optional[datetime]:
    text = (value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def instructions_digest(folder: str | Path) -> str:
    """A digest of what a skill *does*: its instruction body plus every bundled file.

    Deliberately excludes the name and the description — the same procedure saved twice under
    two names is the duplicate this de-duplicates, and a folder name is just a label.
    """
    from .base import _parse_skill

    root = Path(folder)
    try:
        skill = _parse_skill(root / "SKILL.md")
    except OSError:
        return ""
    sha = hashlib.sha256()
    sha.update(" ".join((skill.instructions or "").split()).encode("utf-8"))
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.name != "SKILL.md"):
        try:
            rel = path.relative_to(root).as_posix()
            data = path.read_bytes()
        except OSError:
            continue
        sha.update(b"\0")
        sha.update(rel.encode("utf-8"))
        sha.update(hashlib.sha256(data).digest())
    return sha.hexdigest()


@dataclass(frozen=True)
class CuratorConfig:
    """The ``[skills]`` table's lifecycle half (global-only — see :func:`coworker.config`)."""

    enabled: bool = True
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS
    archive_after_days: int = DEFAULT_ARCHIVE_AFTER_DAYS
    min_interval_hours: float = DEFAULT_MIN_INTERVAL_HOURS
    auto_merge: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "stale_after_days": self.stale_after_days,
            "archive_after_days": self.archive_after_days,
            "min_interval_hours": self.min_interval_hours,
            "auto_merge": self.auto_merge,
            "auto_merge_note": (
                "auto_merge is off by default. When on, the curator only archives "
                "identical-content duplicates; different content is never merged."
            ),
        }


class SkillCurator:
    """Lifecycle state for the global skill library (see the module docstring)."""

    def __init__(
        self,
        store: Any,
        *,
        state_path: Optional[str | Path] = None,
        archive_dir: Optional[str | Path] = None,
        ledger: Optional[SkillLedger] = None,
        config: Optional[CuratorConfig] = None,
        workspace_provider: Optional[Any] = None,
    ) -> None:
        self.store = store
        self.ledger = ledger or getattr(store, "ledger", None) or SkillLedger()
        base = Path(state_dir())
        self.state_path = (
            Path(state_path) if state_path else base / "skills" / ".curator_state.json"
        )
        self.archive_dir = (
            Path(archive_dir) if archive_dir else base / "skills-archive"
        )
        self.config = config or CuratorConfig()
        # Read-only: lets the report name the in-repo skills it deliberately leaves alone.
        self._workspace_provider = workspace_provider
        self._lock = threading.RLock()

    def _workspace(self) -> Optional[str]:
        if self._workspace_provider is None:
            return None
        try:
            value = (
                self._workspace_provider()
                if callable(self._workspace_provider)
                else self._workspace_provider
            )
        except Exception:  # noqa: BLE001 — a missing workspace only narrows the report
            return None
        return str(value) if value else None

    # -- state I/O --------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        try:
            import json

            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("skills", {})
                return data
        except (OSError, ValueError):
            pass
        return {"skills": {}, "last_curation_at": ""}

    def _save(self, data: dict[str, Any]) -> None:
        try:
            import json

            # Track G · G4 (2026-09-25): atomic + user-only, as in `skills/proposals.py::_save`.
            # This file is what keeps the curator from re-sweeping: an interrupted in-place write
            # left it empty and `_load()` (which reads an unreadable file as "never curated")
            # handed the curator a blank slate.
            write_private_text(
                self.state_path, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True)
            )
        except OSError:
            logger.warning("curator state write failed", exc_info=True)

    def _entry(self, data: dict[str, Any], name: str) -> dict[str, Any]:
        row = data.setdefault("skills", {}).setdefault(name, {})
        if not row.get("first_seen_at"):
            # Start the clock now: a pre-existing library must not be swept on day one.
            row["first_seen_at"] = _iso(_now())
        row.setdefault("use_count", 0)
        row.setdefault("pinned", False)
        row.setdefault("status", "active")
        return row

    def _touch(self, name: str) -> None:
        """Persist a first sighting (no other effect) so the clock is durable."""
        with self._lock:
            data = self._load()
            self._entry(data, name)
            self._save(data)

    # -- use tracking -----------------------------------------------------------
    def record_use(self, name: str, *, at: Optional[datetime] = None) -> dict[str, Any]:
        """Note that a skill was loaded. Called from the load path — never raises."""
        if not (name or "").strip():
            return {"ok": False, "error": "empty_name"}
        with self._lock:
            data = self._load()
            row = self._entry(data, name)
            row["last_used_at"] = _iso(at or _now())
            row["use_count"] = int(row.get("use_count") or 0) + 1
            # Using a skill is the definition of not-stale.
            if row.get("status") != "archived":
                row["status"] = "active"
            self._save(data)
        return {"ok": True, "name": name, "use_count": row["use_count"]}

    def set_pinned(self, name: str, pinned: bool = True) -> dict[str, Any]:
        with self._lock:
            data = self._load()
            row = self._entry(data, name)
            row["pinned"] = bool(pinned)
            row["pinned_at"] = _iso(_now()) if pinned else ""
            self._save(data)
        self.ledger.append(
            actor=ACTOR_CURATOR,
            action="pin" if pinned else "unpin",
            name=name,
            note="pinned skills are exempt from stale/archive and from auto-merge",
        )
        return {"ok": True, "name": name, "pinned": bool(pinned)}

    # -- archive / restore (moves, never deletes) --------------------------------
    def _global_folder(self, name: str) -> Optional[Path]:
        folder = Path(self.store.global_dir) / name
        return folder if (folder / "SKILL.md").is_file() else None

    def archive(self, name: str, *, reason: str = "", actor: str = ACTOR_CURATOR) -> dict[str, Any]:
        """Move one global skill into the archive. Refused for pinned skills."""
        with self._lock:
            data = self._load()
            row = self._entry(data, name)
            if row.get("pinned"):
                return {
                    "ok": False,
                    "error": "pinned",
                    "name": name,
                    "hint": "Unpin the skill first — a pinned skill is exempt by design.",
                }
            folder = self._global_folder(name)
            if folder is None:
                return {"ok": False, "error": "unknown_skill", "name": name}
            target = self.archive_dir / name
            if target.exists():
                return {
                    "ok": False,
                    "error": "archive_target_exists",
                    "name": name,
                    "path": str(target),
                }
            digest = content_digest(folder)
            try:
                self.archive_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(folder), str(target))
            except OSError as exc:
                return {"ok": False, "error": f"archive failed: {exc}", "name": name}
            row["status"] = "archived"
            row["archived_at"] = _iso(_now())
            row["archive_reason"] = reason
            row["digest"] = digest
            self._save(data)
        self.ledger.append(
            actor=actor,
            action="archive",
            name=name,
            scope="global",
            before_sha256=digest,
            after_sha256=digest,
            note=reason or "idle curation",
        )
        return {
            "ok": True,
            "name": name,
            "status": "archived",
            "from": str(folder),
            "to": str(target),
            "reason": reason,
        }

    def restore(self, name: str) -> dict[str, Any]:
        """Move an archived skill back into the global library."""
        with self._lock:
            source = self.archive_dir / name
            if not (source / "SKILL.md").is_file():
                return {"ok": False, "error": "not_archived", "name": name}
            target = Path(self.store.global_dir) / name
            if target.exists():
                return {
                    "ok": False,
                    "error": "skill_exists",
                    "name": name,
                    "path": str(target),
                }
            digest = content_digest(source)
            try:
                Path(self.store.global_dir).mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(target))
            except OSError as exc:
                return {"ok": False, "error": f"restore failed: {exc}", "name": name}
            data = self._load()
            row = self._entry(data, name)
            row["status"] = "active"
            row["restored_at"] = _iso(_now())
            # Restoring is an interaction: give the skill a fresh idle window instead of
            # archiving it again on the very next pass.
            row["last_used_at"] = _iso(_now())
            self._save(data)
        self.ledger.append(
            actor=ACTOR_CURATOR,
            action="restore",
            name=name,
            scope="global",
            before_sha256=digest,
            after_sha256=digest,
            note="restored from the archive",
        )
        return {"ok": True, "name": name, "status": "active", "path": str(target)}

    # -- classification ---------------------------------------------------------
    def classify(self, name: str, *, now: Optional[datetime] = None) -> dict[str, Any]:
        """The live lifecycle row for one skill (state + age), without writing anything."""
        return self._lifecycle_row(self._load(), name, now or _now())

    def lifecycle_rows(
        self, names: Optional[Iterable[str]] = None, *, now: Optional[datetime] = None
    ) -> dict[str, dict[str, Any]]:
        """The same live rows for many skills, from **one** load of the state file.

        Track G · G4: the curator has always computed this (``classify``) and the Skills listing
        has never carried it, so the product could archive a skill without the person ever seeing
        which skills were at risk. A listing asks about every skill at once, so the bulk form
        exists to keep that one file read instead of one per row — same numbers, same code path.
        """
        data = self._load()
        moment = now or _now()
        wanted = list(names) if names is not None else sorted((data.get("skills") or {}).keys())
        return {name: self._lifecycle_row(data, name, moment) for name in wanted}

    def _lifecycle_row(
        self, data: dict[str, Any], name: str, moment: datetime
    ) -> dict[str, Any]:
        """One skill's live lifecycle row: state + age. Read-only by construction."""
        row = dict((data.get("skills") or {}).get(name) or {})
        reference = _parse_iso(str(row.get("last_used_at") or "")) or _parse_iso(
            str(row.get("first_seen_at") or "")
        )
        age_days = (
            (moment - reference).total_seconds() / 86400.0 if reference is not None else 0.0
        )
        status = str(row.get("status") or "active")
        if row.get("pinned"):
            status = "pinned"
        elif status != "archived":
            if age_days >= self.config.stale_after_days:
                status = "stale"
        archive_due = (
            (not row.get("pinned"))
            and status != "archived"
            and age_days >= self.config.archive_after_days
        )
        return {
            "name": name,
            "status": status,
            "archive_due": archive_due,
            "pinned": bool(row.get("pinned")),
            "last_used_at": str(row.get("last_used_at") or ""),
            "use_count": int(row.get("use_count") or 0),
            "age_days": round(age_days, 2),
            "archived_at": str(row.get("archived_at") or ""),
            "archive_reason": str(row.get("archive_reason") or ""),
            "stale_after_days": self.config.stale_after_days,
            "archive_after_days": self.config.archive_after_days,
        }

    def status(self, *, now: Optional[datetime] = None) -> dict[str, Any]:
        """Everything the CLI / endpoint shows: config, state file, per-skill rows, archive."""
        moment = now or _now()
        data = self._load()
        rows = [
            self.classify(r["name"], now=moment)
            for r in self.store.rows(self._workspace())
            if r.get("scope") == "global"
        ]
        archived = []
        if self.archive_dir.is_dir():
            for sub in sorted(self.archive_dir.iterdir()):
                if (sub / "SKILL.md").is_file():
                    archived.append(
                        {
                            "name": sub.name,
                            "path": str(sub),
                            "digest": content_digest(sub),
                        }
                    )
        return {
            "enabled": self.config.enabled,
            "config": self.config.to_dict(),
            "state_path": str(self.state_path),
            "archive_dir": str(self.archive_dir),
            "last_curation_at": str(data.get("last_curation_at") or ""),
            "skills": rows,
            "archived": archived,
            "note": _STATE_NOTE,
        }

    def summary(self) -> dict[str, Any]:
        """The cheap half of :meth:`status` — no per-skill scan, no content digests.

        Session build calls this: computing a digest for every installed skill on every engine
        construction would make opening a session pay for the whole library. The per-skill view
        stays one explicit request away (``GET /v1/skills/curator``).
        """
        data = self._load()
        return {
            "enabled": self.config.enabled,
            "config": self.config.to_dict(),
            "state_path": str(self.state_path),
            "archive_dir": str(self.archive_dir),
            "last_curation_at": str(data.get("last_curation_at") or ""),
            "skills_tracked": len(data.get("skills") or {}),
            "detail": "GET /v1/skills/curator",
            "note": _STATE_NOTE,
        }

    # -- the idle trigger -------------------------------------------------------
    def due(self, *, now: Optional[datetime] = None) -> bool:
        """True when a curation pass is allowed at this idle moment (cheap check)."""
        if not self.config.enabled:
            return False
        last = _parse_iso(str(self._load().get("last_curation_at") or ""))
        if last is None:
            return True
        return (now or _now()) - last >= timedelta(hours=self.config.min_interval_hours)

    def maybe_curate(self, *, now: Optional[datetime] = None, force: bool = False) -> dict[str, Any]:
        """Run one pass if it is due. Returns a report either way (never raises)."""
        moment = now or _now()
        if not self.config.enabled:
            return {"ok": False, "skipped": "disabled"}
        if not force and not self.due(now=moment):
            return {
                "ok": False,
                "skipped": "too_soon",
                "last_curation_at": str(self._load().get("last_curation_at") or ""),
                "min_interval_hours": self.config.min_interval_hours,
            }
        try:
            report = self._pass(now=moment)
        except Exception as exc:  # noqa: BLE001 — a curation crash must never reach a turn
            logger.exception("skill curation failed")
            return {"ok": False, "skipped": "error", "error": f"{type(exc).__name__}: {exc}"}
        with self._lock:
            data = self._load()
            data["last_curation_at"] = _iso(moment)
            data["last_report"] = report
            self._save(data)
        return report

    def _pass(self, *, now: datetime) -> dict[str, Any]:
        marks: list[dict[str, Any]] = []
        archived: list[dict[str, Any]] = []
        exempt: list[str] = []
        in_repo: list[str] = []
        merged: list[dict[str, Any]] = []
        for row in self.store.rows(self._workspace()):
            name = str(row.get("name") or "")
            if not name:
                continue
            if row.get("scope") != "global":
                # Never move a file inside the user's repository (module docstring, point 4).
                in_repo.append(name)
                continue
            # First sighting starts this skill's clock (module docstring, last paragraph).
            self._touch(name)
            entry = self.classify(name, now=now)
            if entry["pinned"]:
                exempt.append(name)
                continue
            marks.append(entry)
            if entry["age_days"] >= self.config.archive_after_days:
                outcome = self.archive(
                    name, reason=f"unused for {entry['age_days']:.0f} days"
                )
                if outcome.get("ok"):
                    archived.append(outcome)
        if self.config.auto_merge:
            merged = self._auto_merge(now=now)
        return {
            "ok": True,
            "at": _iso(now),
            "checked": len(marks),
            "stale": [m["name"] for m in marks if m["status"] == "stale"],
            "archived": archived,
            "exempt_pinned": exempt,
            "in_repo_untouched": in_repo,
            "auto_merged": merged,
            "auto_merge_enabled": self.config.auto_merge,
        }

    def _auto_merge(self, *, now: datetime) -> list[dict[str, Any]]:
        """Archive identical-content duplicates. Only identical content — nothing else.

        A pinned member is never archived: it is ranked first, so it is the copy that survives,
        and any *other* pinned member in the same group is left where it is too.
        """
        state = self._load().get("skills") or {}
        groups: dict[str, list[tuple[str, Path]]] = {}
        for row in self.store.rows(self._workspace()):
            if row.get("scope") != "global":
                continue
            name = str(row.get("name") or "")
            folder = self._global_folder(name)
            if not name or folder is None:
                continue
            self._touch(name)
            groups.setdefault(instructions_digest(folder), []).append((name, folder))
        state = self._load().get("skills") or {}
        out: list[dict[str, Any]] = []
        for digest, members in groups.items():
            if len(members) < 2 or not digest:
                continue
            ranked = sorted(
                members,
                key=lambda m: (
                    bool((state.get(m[0]) or {}).get("pinned")),
                    str((state.get(m[0]) or {}).get("last_used_at") or ""),
                ),
                reverse=True,
            )
            keeper = ranked[0][0]
            for name, _folder in ranked[1:]:
                if (state.get(name) or {}).get("pinned"):
                    continue  # pinned is exempt from the merge too
                outcome = self.archive(
                    name,
                    reason=f"identical content to '{keeper}' (digest {digest[:12]})",
                )
                if outcome.get("ok"):
                    out.append({"name": name, "kept": keeper, "digest": digest})
        return out
