#!/usr/bin/env python3
"""B2 layout validator — proves a judgment library directory is Drive-syncable.

Usage: python3 scripts/check_library_layout.py [library-dir]
       (default: $COWORKER_LIBRARY_DIR or ~/kdna-library)

A library is syncable when it is PURE: exactly one ``library.json`` at the root
plus ``assets/*.kdna`` — no hidden files, no nesting, no locks, no databases.
Any sync tool (Drive/Dropbox/Syncthing/BYO) carries that as-is. The index may
be missing or corrupt — that is recoverable (reindex) and reported, not failed;
anything ELSE inside the library is a layout violation.

Exit 0 = layout valid (index health reported); exit 1 = layout violation.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.tools.kdna_library import ASSETS_DIR, INDEX_NAME, SCHEMA_VERSION  # noqa: E402


def main() -> int:
    root = Path(
        sys.argv[1]
        if len(sys.argv) > 1
        else os.environ.get("COWORKER_LIBRARY_DIR", "~/kdna-library")
    ).expanduser()

    if not root.is_dir():
        print(f"library root does not exist yet: {root}")
        print("(empty libraries are created on first install — nothing to sync)")
        return 0

    violations: list[str] = []
    entries = sorted(root.iterdir(), key=lambda p: p.name)
    for p in entries:
        if p.name == INDEX_NAME and p.is_file():
            continue
        if p.name == ASSETS_DIR and p.is_dir():
            continue
        violations.append(f"unexpected entry at root: {p.name}")

    assets_dir = root / ASSETS_DIR
    n_assets = 0
    if assets_dir.is_dir():
        for p in sorted(assets_dir.iterdir()):
            if p.is_file() and p.suffix == ".kdna":
                n_assets += 1
            else:
                violations.append(f"unexpected entry under assets/: {p.name}")
    elif any(p.name != INDEX_NAME for p in entries):
        violations.append("assets/ directory missing while other files exist")

    # index health — reported, not a layout violation (reindex recovers it)
    index_health = "missing"
    index_path = root / INDEX_NAME
    if index_path.is_file():
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
            if (
                isinstance(data, dict)
                and isinstance(data.get("assets"), list)
                and data.get("schema_version") == SCHEMA_VERSION
            ):
                index_health = f"ok ({len(data['assets'])} indexed)"
            else:
                index_health = "corrupt (wrong schema — reindex)"
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            index_health = "corrupt (unreadable — reindex)"

    if violations:
        print(f"library layout INVALID at {root}:")
        for v in violations:
            print(f"  ✗ {v}")
        return 1

    print(f"library layout VALID at {root}")
    print(f"  assets: {n_assets} .kdna file(s) under {ASSETS_DIR}/")
    print(f"  index:  {INDEX_NAME} — {index_health}")
    if index_health.startswith("corrupt"):
        print("  hint: POST /v1/library/reindex rebuilds the index from the files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
