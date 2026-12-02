"""B3 — official vertical judgment packs.

Five curated judgment packs ship with the app (code review / content review /
weekly report / defect triage / email triage). Each pack is a JSON source-of-
truth definition carrying:

* ``pack``     — identity metadata (name, vertical, version, description);
* ``asset``    — the judgment asset (axioms / boundaries / value_order /
                 patterns), authored as PRIVATE, counter-default rules — the
                 耻辱柱 rule ③ bar: valuable only once installed, never generic
                 virtue;
* ``scenario`` — the pack's J-Bench acceptance scenario (task + deterministic
                 checkers);
* ``mock``     — scripted with/without-kdna responses for the CI-safe acceptance
                 (proves prior asymmetry without an LLM).

Why JSON source-of-truth (not committed ``.kdna``): ``kdna_core.create`` is NOT
byte-deterministic (timestamps move), so a committed container could never be
re-verified against its source by digest. The judgment CONTENT — the thing that
matters — lives here, diffable and reproducible; the ``.kdna`` is rebuilt on
demand through the real five-gate pipeline.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional

from . import kdna_core as _core

# Bundled pack definitions (shipped with the app). Frozen builds archive the
# Python code into base_library.zip, so __file__-relative resolution lands inside
# the zip — resolve via sys._MEIPASS when frozen (the spec stages data/packs).
if getattr(sys, "frozen", False):
    _PACK_DIR = Path(sys._MEIPASS) / "coworker" / "data" / "packs"  # type: ignore[attr-defined]
else:
    _PACK_DIR = Path(__file__).resolve().parent.parent / "data" / "packs"

# C3 — the full judgment library (content layer). New assets ship here, separate
# from the 5 official curated packs (demo layer, data/packs). Loaders scan both;
# list_packs() keeps reporting only the official packs so the curated demo
# surface (REST /v1/packs, GUI) stays intact.
if getattr(sys, "frozen", False):
    _LIBRARY_DIR = Path(sys._MEIPASS) / "coworker" / "data" / "library"  # type: ignore[attr-defined]
else:
    _LIBRARY_DIR = Path(__file__).resolve().parent.parent / "data" / "library"


def packs_dir() -> Path:
    return _PACK_DIR


def library_dir() -> Path:
    return _LIBRARY_DIR


def list_packs() -> list[dict[str, Any]]:
    """Metadata for every bundled official pack (no payload — just identity)."""
    out: list[dict[str, Any]] = []
    if not _PACK_DIR.is_dir():
        return out
    for f in sorted(_PACK_DIR.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        meta = data.get("pack") or {}
        if not meta.get("asset_id"):
            continue
        out.append(
            {
                "name": meta.get("name") or f.stem,
                "vertical": meta.get("vertical") or "",
                "version": meta.get("version") or "0.1.0",
                "asset_id": meta["asset_id"],
                "description": meta.get("description") or "",
                "file": f.name,
            }
        )
    return out


def load_pack(name: str) -> Optional[dict[str, Any]]:
    """The full definition for one pack/library asset (by name or asset_id);
    None when absent. Official packs (data/packs) shadow library assets
    (data/library) on name collision — the curated demo layer wins."""
    for source in (_PACK_DIR, _LIBRARY_DIR):
        if not source.is_dir():
            continue
        for f in sorted(source.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            meta = data.get("pack") or {}
            if name in (meta.get("name"), meta.get("asset_id"), f.stem):
                return data
    return None


def scenario_sha256(pack: dict[str, Any]) -> str:
    """Canonical sha256 of a pack's J-Bench scenario (task + checkers) — the
    measured suite coordinate bound by the pack's ``measurement`` field, so a
    reader can verify which exact scenario produced the recorded numbers."""
    import hashlib

    return hashlib.sha256(
        json.dumps(pack.get("scenario") or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def build_pack_asset(pack: dict[str, Any], out: str, workspace: Optional[str] = None) -> dict[str, Any]:
    """Build a real ``.kdna`` from a pack's ``asset`` definition through the real
    five-gate pipeline (kdna_core.create). Returns create()'s result (path +
    digest + validation). Raises nothing — failures come back as ``ok:false``.
    """
    asset = pack.get("asset") or {}
    asset_id = asset.get("asset_id") or (pack.get("pack") or {}).get("asset_id")
    if not asset_id:
        return {"ok": False, "error": "pack has no asset_id"}
    return _core.create(
        asset_id=asset_id,
        title=asset.get("title") or asset_id,
        version=asset.get("version") or (pack.get("pack") or {}).get("version") or "0.1.0",
        asset_type=asset.get("asset_type", "domain"),
        axioms=asset.get("axioms") or [],
        highest_question=asset.get("highest_question"),
        boundaries=asset.get("boundaries"),
        value_order=asset.get("value_order"),
        patterns=asset.get("patterns"),
        summary=asset.get("summary"),
        description=asset.get("description"),
        language=asset.get("language", "zh"),
        keywords=asset.get("keywords"),
        out=out,
        workspace=workspace,
    )
