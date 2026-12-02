#!/usr/bin/env python3
"""kdna_migrate — CLI entry point for the protocol-evolution migration tool (A2).

The implementation lives in ``coworker.tools.kdna_migrate`` (importable by the
validate backend); this thin wrapper exposes it as a one-shot command so a
migration can be run from the shell without the GUI.

Usage:
    python3 scripts/kdna_migrate.py <asset.kdna> [--out <path>] [--backup-dir <dir>]
    python3 scripts/kdna_migrate.py <asset.kdna> --dry-run     # detect + report only
    python3 scripts/kdna_migrate.py <asset.kdna> --verify-only # is it migratable?
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kdna-work"))

from coworker.tools.kdna_migrate import migrate_file  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("asset", help="path to a .kdna asset")
    ap.add_argument("--out", help="write the migrated asset to this path")
    ap.add_argument("--backup-dir", help="directory for the original-file backup")
    ap.add_argument("--dry-run", action="store_true", help="detect only, do not migrate")
    ap.add_argument(
        "--verify-only",
        action="store_true",
        help="report migratability and current validation, write nothing",
    )
    args = ap.parse_args()

    result = migrate_file(
        args.asset,
        out=args.out,
        backup_dir=args.backup_dir,
        dry_run=args.dry_run or args.verify_only,
    )
    print(f"asset: {args.asset}")
    if not result.get("ok"):
        print(f"error: {result.get('error', 'unknown')}", file=sys.stderr)
        for issue in result.get("issues", []):
            print(f"  - {issue}", file=sys.stderr)
        return 1
    if not result.get("migratable"):
        print(f"  status: already current-format (validated={result.get('validated')})")
        return 0 if result.get("validated") else 1
    if args.verify_only or args.dry_run:
        print("  status: MIGRATABLE")
        for issue in result.get("issues", []):
            print(f"  - {issue}")
        return 0
    print(f"  applied: {len(result.get('applied', []))} transformation(s)")
    for a in result.get("applied", []):
        print(f"    + {a}")
    print(f"  validated: {result.get('validated')}")
    print(f"  original digest: {result.get('original_digest')}")
    print(f"  migrated digest: {result.get('migrated_digest')}")
    print(f"  output: {result.get('output')}")
    if result.get("rollback"):
        print(f"  rollback: {result.get('rollback')}")
    return 0 if result.get("validated") else 1


if __name__ == "__main__":
    raise SystemExit(main())
