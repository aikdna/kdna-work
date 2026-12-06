#!/usr/bin/env python3
"""Wave 3 (W3.1) — upstream-fixture conformance matrix.

Runs the kdna work Python Core consumption path against the OFFICIAL fixture
set from the upstream protocol repo (aikdna/kdna) and emits a fixture ×
pass/fail compatibility matrix, saved as ``kdna-conformance-last-run.json``.

The upstream CONFORMANCE.md "Public Claim Format" requires publishing:
  1. the conformance command used
  2. implementation version
  3. KDNA spec version
  4. the kdna-conformance-last-run.json summary
  5. known deviations

This script produces item 4 deterministically (pinned upstream commit).

Usage:
  python3 scripts/conformance_matrix.py           # run and write kdna-conformance-last-run.json
  python3 scripts/conformance_matrix.py --check   # read-only CI mode (do not write to repo)
  python3 scripts/conformance_matrix.py --out PATH
Environment:
  KDNA_UPSTREAM_PATH  — path to an aikdna/kdna checkout (default: shallow
                        clone into .conformance-upstream/, pinned to the
                        commit recorded below).
Exit code: 0 iff every matrix cell matches the expected outcome.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "kdna-work"))

from coworker.tools.kdna_legacy_container import (  # noqa: E402
    KDNAFormatError,
    pack,
    plan_load_file,
    validate_file,
)

# Pin the upstream protocol snapshot this matrix was built against, so the
# evidence is reproducible (spec says: publish exact version coordinates).
UPSTREAM_REPO = "https://github.com/aikdna/kdna.git"
UPSTREAM_COMMIT = "32aa3ff8e633291d4bb9e01de5a70181c8415d93"

# Implementation coordinates (read from the vendored SDK + repo HEAD).
def impl_version() -> str:
    try:
        head = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True
        ).strip()
        return head[:12]
    except Exception:
        return "unknown"


def ensure_upstream() -> Path:
    env_path = os.environ.get("KDNA_UPSTREAM_PATH")
    if env_path:
        return Path(env_path)
    dest = REPO_ROOT / ".conformance-upstream"
    if not (dest / "fixtures").exists():
        if dest.exists():
            shutil.rmtree(dest)
        subprocess.run(
            ["git", "clone", "--depth", "1", UPSTREAM_REPO, str(dest)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(dest), "fetch", "--depth", "1", "origin", UPSTREAM_COMMIT],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(dest), "checkout", UPSTREAM_COMMIT],
            check=True,
            capture_output=True,
        )
    return dest


# ── cells ──────────────────────────────────────────────────────────────────
# Each cell: (name, expected, check) — expected is what a SPEC-conforming
# consumption path MUST do; the matrix reports pass only on exact match.

def _validate_expect(path: str, expect_overall: bool) -> dict:
    try:
        v = validate_file(path)
        got = bool(v.get("overall_valid"))
        return {"ok": got == expect_overall, "observed": f"overall_valid={got}"}
    except KDNAFormatError as e:
        # Format rejection is the expected outcome when expect_overall is
        # False for a container-level violation.
        return {
            "ok": not expect_overall,
            "observed": f"KDNAFormatError: {str(e)[:80]}",
        }


def run_matrix(upstream: Path) -> list[dict]:
    fx = upstream / "fixtures"
    cells: list[dict] = []

    # 1) Packaged fixtures validate + gate honestly.
    for name, expected_plan in [
        ("test_licensed_entry.kdna", "needs_account"),
        ("test_protected_entry.kdna", "needs_password"),
    ]:
        path = str(fx / name)

        def cell(path=path, expected_plan=expected_plan):
            v = validate_file(path)
            if not v.get("overall_valid"):
                return {"ok": False, "observed": f"validate problems={v.get('problems')}"}
            p = plan_load_file(path)
            got_state = p.get("state")
            return {
                "ok": got_state == expected_plan,
                "observed": f"validate ok, plan state={got_state}",
            }

        cells.append({"name": name, "expected": f"validate ok; plan state={expected_plan}", "result": cell()})

    # 2) Legacy flat fixtures (pre-packaging mimetype) must be rejected at the
    # format gate — the packaged contract's mimetype is normative (SPEC §2,
    # specs/container.md). Upstream's own conformance harness does not consume
    # these flat files.
    for name in ("test_conformance.kdna", "test_conformance-with-authoring-digest.kdna"):
        path = str(fx / name)

        def cell(path=path):
            try:
                v = validate_file(path)
                return {"ok": not v.get("overall_valid"), "observed": f"overall_valid={v.get('overall_valid')}"}
            except KDNAFormatError as e:
                return {"ok": True, "observed": f"rejected: {str(e)[:70]}"}

        cells.append({
            "name": name,
            "expected": "rejected (legacy mimetype, non-packaged layout)",
            "result": cell(),
        })

    # 3) Negative container fixtures: pack-time rejection or validate failure.
    negatives = {
        "invalid-bad-checksum": "pack ok, validate fails (checksum mismatch)",
        "invalid-missing-manifest": "rejected at pack (missing kdna.json)",
        "invalid-missing-payload": "rejected at pack (missing payload.kdnab)",
    }
    for name, expected in negatives.items():
        src = str(fx / "container" / name)

        def cell(src=src, name=name):
            with tempfile.NamedTemporaryFile(suffix=".kdna", delete=False) as tmp:
                out = tmp.name
            try:
                try:
                    pack(src, out)
                except ValueError as e:
                    # Rejected at pack — correct for missing required entries.
                    ok = name in ("invalid-missing-manifest", "invalid-missing-payload")
                    return {"ok": ok, "observed": f"pack rejected: {str(e)[:60]}"}
                v = validate_file(out)
                got = bool(v.get("overall_valid"))
                ok = (name == "invalid-bad-checksum") and not got
                return {"ok": ok, "observed": f"pack ok, overall_valid={got}"}
            finally:
                try:
                    os.unlink(out)
                except OSError:
                    pass

        cells.append({"name": f"container/{name}", "expected": expected, "result": cell()})

    return cells


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the upstream KDNA conformance matrix.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Read-only check mode: verify all cells without writing kdna-conformance-last-run.json.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional explicit path for the JSON report (ignored when --check is set).",
    )
    args = parser.parse_args(argv)

    upstream = ensure_upstream()
    cells = run_matrix(upstream)
    passed = all(c["result"]["ok"] for c in cells)

    report = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "command": "python3 scripts/conformance_matrix.py" + (" --check" if args.check else ""),
        "implementation": {
            "name": "kdna work native CLI + legacy container adapter",
            "repo_commit": impl_version(),
        },
        "upstream": {
            "repo": UPSTREAM_REPO,
            "pinned_commit": UPSTREAM_COMMIT,
            "spec_contract": "packaged .kdna Runtime contract (mimetype application/vnd.kdna.asset)",
        },
        "matrix": cells,
        "summary": {
            "total": len(cells),
            "passed": sum(1 for c in cells if c["result"]["ok"]),
            "all_pass": passed,
        },
    }

    for c in cells:
        mark = "✅" if c["result"]["ok"] else "❌"
        print(f"{mark} {c['name']}\n   expected: {c['expected']}\n   observed: {c['result']['observed']}")
    print(f"\n{'PASS' if passed else 'FAIL'} — {report['summary']['passed']}/{report['summary']['total']} cells")

    if args.check:
        print("Check mode (--check): report not written to disk.")
    else:
        out = args.out if args.out is not None else (REPO_ROOT / "kdna-conformance-last-run.json")
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Report → {out}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
