"""One-time importer: migrate legacy sqlite memories into the personal asset (Phase 2 §9).

Scope mapping (Owner-approved):
  * ``global``     -> axiom, ``why`` carries the migration provenance.
  * ``workspace``  -> axiom + ``applies_when: ["workspace: <id>"]`` (schema-native;
                      the injection renderer already prints "Applies when:").
  * ``session``    -> skipped (never entered injection; volatile by semantics).

Engineering rules (Owner-approved):
  1. Empty db -> no asset is created (asset exists ⟺ there is memory).
  2. One-way, one-time, idempotent: a marker file proves the import ran; re-running
     is a no-op. The sqlite file is left untouched on disk as a rollback backstop.
  3. Atomic switch in the same release: once imported, the sqlite channel stops
     being the injection source (no dual-source, no dual-write).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Scope
from .personal_asset import IMPORT_MARKER, PersonalMemoryStore


def _content_of(item: Any) -> str:
    content = getattr(item, "content", None)
    if content is None and isinstance(item, dict):
        content = item.get("content")
    return (content or "").strip()


def import_sqlite_memories(
    sqlite_store: Any, personal_store: PersonalMemoryStore
) -> dict[str, Any]:
    """Import legacy sqlite memories into the personal asset, exactly once.

    Returns ``{ok, imported, skipped, already_done}``. ``already_done=True`` when
    the marker already exists (idempotent). ``imported`` counts the axioms written
    (a new asset is committed iff ``imported > 0`` — empty db imports nothing).
    """
    marker = personal_store.asset_path.parent / IMPORT_MARKER
    if marker.is_file():
        return {"ok": True, "already_done": True, "imported": 0, "skipped": 0}

    try:
        items = sqlite_store.list()  # all scopes
    except Exception as exc:  # noqa: BLE001 — a broken sqlite must not block startup
        return {"ok": False, "error": f"sqlite list failed: {exc}"}

    imported = 0
    skipped = 0
    for item in items:
        scope = item.scope if hasattr(item, "scope") else Scope(item["scope"])
        if scope == Scope.SESSION:
            skipped += 1
            continue
        content = _content_of(item)
        if not content:
            skipped += 1
            continue
        applies_when = None
        if scope == Scope.WORKSPACE:
            ws = item.workspace if hasattr(item, "workspace") else item.get("workspace")
            if ws:
                applies_when = [f"workspace: {ws}"]
            else:
                applies_when = [f"workspace: {item.session_id}"] if getattr(item, "session_id", None) else None
        # Dedup is handled by PersonalMemoryStore.remember (one_sentence normalization)
        # when both scopes carry the same fact; a duplicate just collapses. Count only
        # ACTUAL new axioms, not dedup no-ops.
        created_at = getattr(item, "created_at", None)
        origin = f"迁移自 v1 记忆，原 {scope.value}" + (f"，创建于 {created_at}" if created_at else "")
        # A sqlite compaction entry carries key=compaction:<session> — preserve it as
        # a keyed axiom so the post-migration compaction observer UPDATES it in place
        # instead of appending a stale duplicate.
        sqlite_key = item.key if hasattr(item, "key") else item.get("key")
        if sqlite_key and str(sqlite_key).startswith("compaction:"):
            personal_store.remember_keyed(
                str(sqlite_key),
                content,
                applies_when=applies_when,
                why=origin,
            )
            imported += 1
            continue
        result = personal_store.remember(
            content,
            applies_when=applies_when,
            why=origin,
        )
        if result.get("already_present"):
            skipped += 1
        else:
            imported += 1

    if imported == 0:
        # Empty db -> no asset, but STILL mark imported so we don't re-scan forever.
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("done\n", encoding="utf-8")
        return {"ok": True, "already_done": False, "imported": 0, "skipped": skipped}

    commit = personal_store.commit()
    if not commit.get("ok"):
        return {"ok": False, "error": "commit failed", "detail": commit}

    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("done\n", encoding="utf-8")
    return {
        "ok": True,
        "already_done": False,
        "imported": imported,
        "skipped": skipped,
        "version": commit.get("version"),
    }
