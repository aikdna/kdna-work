#!/usr/bin/env python3
"""Upstream divergence ledger (post-fork drift guard).

2026-08-04: kdna work executed the full fork (FORK_PHILOSOPHY §9). The
upstream baseline is frozen at `01b6f83`; upstream is now a REFERENCE
source, not a base. This ledger is the permanent record of which baseline
files we have modified — i.e. the cherry-pick cost table: the larger the
divergence surface, the more expensive upstream code-level reuse becomes
(idea-level reuse stays free forever).

The ledger is SELF-CONTAINED: `baseline_hashes` stores the sha256 of every
baseline file, so the check needs no upstream git objects. It therefore runs
identically on a fresh CI checkout, and would still run if the upstream
repository disappeared.

Rules, enforced against scripts/upstream-divergence.json (the ledger):

  1. Any baseline-tracked file whose current content differs from its
     recorded baseline hash MUST be listed in `modified`.
  2. Any ledgered file whose current content hash differs from the ledger
     hash means it was modified without updating the ledger — fail.
  3. New files (not present in the baseline) are always allowed: append-only
     additions are the sanctioned pattern.

When you intentionally modify an upstream-derived file, regenerate the ledger
in the same commit:

  python3 scripts/check_upstream_drift.py --update

`--update` is the only mode that needs upstream git objects (the baseline
commit must be reachable locally, e.g. via the `openworker-upstream` remote).

Usage: python3 scripts/check_upstream_drift.py [--update]   (exit 1 on violation)
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER_PATH = ROOT / "scripts" / "upstream-divergence.json"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def baseline_files(base: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", base],
        capture_output=True, text=True, cwd=ROOT, check=True,
    )
    return out.stdout.split()


def upstream_hash(base: str, path: str) -> str | None:
    proc = subprocess.run(
        ["git", "show", f"{base}:{path}"], capture_output=True, cwd=ROOT
    )
    return sha(proc.stdout) if proc.returncode == 0 else None


def main() -> int:
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    base = ledger["baseline"]
    recorded: dict[str, str] = ledger["modified"]
    update = "--update" in sys.argv

    # --update: update `modified` against self-contained `baseline_hashes`.
    # Only rebuild `baseline_hashes` from git objects when missing or when
    # `--rebuild-baseline` is explicitly passed (clean-history clones do not
    # carry the historical upstream baseline commit).
    rebuild_baseline = "--rebuild-baseline" in sys.argv
    if update and (rebuild_baseline or not ledger.get("baseline_hashes")):
        print(f"regenerating baseline_hashes from {base[:12]} (needs local objects)...")
        baseline_hashes: dict[str, str] = {}
        for path in baseline_files(base):
            h = upstream_hash(base, path)
            if h is not None:
                baseline_hashes[path] = h
        ledger["baseline_hashes"] = dict(sorted(baseline_hashes.items()))

    baseline_hashes = ledger.get("baseline_hashes")
    if not baseline_hashes:
        print("ledger has no baseline_hashes — run "
              "`python3 scripts/check_upstream_drift.py --update` on a machine "
              "where the baseline commit is reachable, then commit the ledger")
        return 1

    current_modified: dict[str, str] = {}
    hash_drift: list[str] = []
    for path, base_hash in baseline_hashes.items():
        local_path = ROOT / "kdna-work" / path
        if not local_path.is_file():
            continue  # deleted by us — allowed only if ledgered
        local_hash = sha(local_path.read_bytes())
        if local_hash != base_hash:
            current_modified[path] = local_hash
            if path in recorded and recorded[path] != local_hash:
                hash_drift.append(path)

    unrecorded = sorted(set(current_modified) - set(recorded))
    stale = sorted(set(recorded) - set(current_modified))

    if update:
        ledger["modified"] = dict(sorted(current_modified.items()))
        LEDGER_PATH.write_text(
            json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"ledger updated: {len(baseline_hashes)} baseline files tracked, "
              f"{len(current_modified)} modified upstream files "
              f"(+{len(unrecorded)} new, -{len(stale)} reverted)")
        return 0

    failures: list[str] = []
    if unrecorded:
        failures.append(
            "upstream-derived files modified WITHOUT a ledger entry (silent drift):\n"
            + "\n".join(f"  {p}" for p in unrecorded)
        )
    if hash_drift:
        failures.append(
            "ledgered files changed again without updating the ledger:\n"
            + "\n".join(f"  {p}" for p in hash_drift)
        )
    if stale:
        failures.append(
            "ledger entries whose files are back at baseline (run --update to prune):\n"
            + "\n".join(f"  {p}" for p in stale)
        )

    if failures:
        print("\n\n".join(failures))
        print("\ndivergence ledger FAILED — if the modification is intentional, "
              "run: python3 scripts/check_upstream_drift.py --update and commit the ledger")
        return 1
    print(f"divergence ledger PASSED ({len(current_modified)} diverged files, all ledgered; "
          f"baseline {base[:9]}, self-contained)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
