"""Retired legacy pre-0.6.0 JSON pack loader shim.

The legacy 101 pre-0.6.0 JSON pack and library definitions (which compiled into
pre-0.6.0 payloads) have been removed as part of unifying KDNA Work strictly on
Container 0.6.0, ``kdna.draft/1``, and the Judgment Asset Library catalog.

This module stays non-crashing for any caller still hitting legacy pack routes:
``list_packs()`` returns an empty list, ``load_pack()`` returns ``None``, and
``build_pack_asset()`` returns a clean structured deprecation error without
invoking any legacy compiler.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Optional

if getattr(sys, "frozen", False):
    _PACK_DIR = Path(sys._MEIPASS) / "coworker" / "data" / "packs"  # type: ignore[attr-defined]
    _LIBRARY_DIR = Path(sys._MEIPASS) / "coworker" / "data" / "library"  # type: ignore[attr-defined]
else:
    _PACK_DIR = Path(__file__).resolve().parent.parent / "data" / "packs"
    _LIBRARY_DIR = Path(__file__).resolve().parent.parent / "data" / "library"

RETIRED_CODE = "KDNA_LEGACY_PACKS_RETIRED"
RETIRED_MESSAGE = (
    "Legacy pre-0.6.0 JSON judgment packs have been retired. "
    "Use Container 0.6.0 assets via the Judgment Asset Library catalog or `kdna.draft/1` authoring."
)


def packs_dir() -> Path:
    return _PACK_DIR


def library_dir() -> Path:
    return _LIBRARY_DIR


def list_packs() -> list[dict[str, Any]]:
    """Return an empty list; legacy pre-0.6.0 JSON packs are retired."""
    return []


def load_pack(name: str) -> Optional[dict[str, Any]]:
    """Return None; legacy pre-0.6.0 JSON packs are retired."""
    _ = name
    return None


def scenario_sha256(pack: dict[str, Any]) -> str:
    """Canonical sha256 of a scenario dict (kept as a pure helper)."""
    return hashlib.sha256(
        json.dumps((pack or {}).get("scenario") or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def build_pack_asset(
    pack: dict[str, Any],
    out: str,
    workspace: Optional[str] = None,
) -> dict[str, Any]:
    """Fail cleanly with a structured deprecation status; never invokes legacy compilers."""
    _ = (pack, out, workspace)
    return {
        "ok": False,
        "code": RETIRED_CODE,
        "error": RETIRED_MESSAGE,
        "deprecated": True,
    }
