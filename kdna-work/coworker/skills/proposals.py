"""Skill proposals — where a background review parks an idea, NOT a place a skill appears.

阶段 12 requires that a skill **never rewrites itself silently**. The background reflection
job is the most likely place for that to happen accidentally, so it has no access to the
skill folders at all: it can only append a row here, and a row here is inert. Nothing in
this module writes ``SKILL.md``, moves a folder, or calls :class:`coworker.skills.store.SkillStore`.

Promotion is a human action on the existing doors (Settings ▸ Skills, or the approval card
behind ``save_skill``), which are already ledgered with the actor that made the change.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..secrets import state_dir, write_private_text

logger = logging.getLogger("coworker.skills.proposals")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SkillProposalStore:
    """A bounded JSON list of skill ideas awaiting a human decision."""

    MAX_ROWS = 50

    def __init__(self, path: Optional[str | Path] = None) -> None:
        self.path = Path(path) if path else state_dir() / "skills-proposals.json"
        self._lock = threading.RLock()

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows = data.get("proposals") if isinstance(data, dict) else data
        return [r for r in (rows or []) if isinstance(r, dict)]

    def _save(self, rows: list[dict[str, Any]]) -> int:
        """Write the list, keeping the newest ``MAX_ROWS``. Returns how many rows were written —
        the caller needs that to say whether the cap removed anything — or ``-1`` when the write
        failed, so nothing is claimed about a file that was not touched.

        Track G · G4 (2026-09-25): this writes through ``write_private_text`` — the same helper
        ``memory/bounded.py:162`` uses — instead of ``Path.write_text``. Two measured consequences
        of the old form, both of them silent:

        * ``Path.write_text`` opens the user's file for writing (truncating it) before it writes,
          so a crash / full disk / killed process mid-write left the file **empty**: measured, an
          ``add`` returned ``ok: True`` while the previous row was gone. ``write_private_text``
          writes ``<name>.tmp`` and ``os.replace``-s it in, so a failed write cannot touch the
          real file.
        * the file was created with the process umask (measured ``0o644``, world-readable) while
          everything else this store keeps — the user's idea descriptions and their ``session_id``
          — belongs to the user alone. The helper applies the SecretStore's user-only protections
          (``0600`` on POSIX, an ACL on Windows).
        """
        kept = rows[-self.MAX_ROWS :]
        try:
            write_private_text(
                self.path, json.dumps({"proposals": kept}, indent=2, ensure_ascii=False)
            )
        except OSError:
            logger.warning("skill proposal write failed", exc_info=True)
            return -1
        return len(kept)

    def add(
        self,
        *,
        name: str,
        description: str,
        source: str = "reflection",
        session_id: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """Park one proposal. Deduplicated by name; never installs anything."""
        clean = (name or "").strip()
        if not clean:
            return {"ok": False, "error": "empty_name"}
        with self._lock:
            rows = self._load()
            for row in rows:
                if str(row.get("name") or "") == clean:
                    return {"ok": True, "already_present": True, "name": clean}
            row = {
                "id": uuid.uuid4().hex[:12],
                "at": _now_iso(),
                "name": clean,
                "description": " ".join((description or "").split())[:400],
                "source": source,
                "session_id": session_id,
                "note": note,
                "state": "proposed",
            }
            rows.append(row)
            written = self._save(rows)
            removed = rows[: len(rows) - written] if written >= 0 else []
        result: dict[str, Any] = {"ok": True, "proposal": row}
        if removed:
            # 阶段 12 / Track G · G4 (2026-09-25): the store is bounded on purpose — that is its
            # documented property and it stays that way. But the bound used to drop the oldest
            # parked idea without a word anywhere (measured at `bdb53653`: 50 rows + one more =
            # the oldest gone from the file and from `skills proposals`, with `{"ok": true, …}`
            # back and no mention of it). The trim still happens; it now says what it trimmed,
            # which is what lets the reflection's audit row answer "where did that idea go".
            result["dropped"] = len(removed)
            result["dropped_names"] = [str(r.get("name") or "") for r in removed]
            result["cap"] = self.MAX_ROWS
        return result

    def list(self) -> list[dict[str, Any]]:
        return self._load()

    def dismiss(self, name: str) -> dict[str, Any]:
        with self._lock:
            rows = self._load()
            kept = [r for r in rows if str(r.get("name") or "") != name]
            if len(kept) == len(rows):
                return {"ok": False, "error": "no_match", "name": name}
            self._save(kept)
        return {"ok": True, "name": name, "remaining": len(kept)}
