#!/usr/bin/env python3
"""KDNA toolchain compatibility guard (e2e-workspace/verify_toolchain.py).

Single source of truth for "which KDNA toolchain versions does this repo
support?" — used by `make e2e` and readable by CI.

Checks (each non-fatal alone; the aggregate exit code decides):
  1. Python Core: importable, version >= MIN_CORE_VERSION.
  2. JS CLI: check the explicit entry or the CLI installed by source setup
     against the bundled version. Python-only setups may omit the local CLI.

Exit 0 = compatible. Exit 1 = at least one hard requirement unmet.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MIN_CORE_VERSION = (0, 6, 0)
MIN_CLI_VERSION = (0, 47, 2)  # tracks the bundled native-runtime @aikdna/kdna-cli pin
LOCAL_CLI = (Path(__file__).resolve().parents[1]
             / "kdna-work/packaging/native-runtime/node_modules/@aikdna/kdna-cli/src/cli.js")


def _parse_version(text: str) -> tuple[int, int, int] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def check_core() -> bool:
    print("── Python Core ──")
    try:
        import kdna.core  # noqa: F401
    except ImportError as exc:
        print(f"  ✗ kdna.core not importable: {exc}")
        print("    Install: pip install -e vendor/kdna-python-sdk")
        return False

    version = None
    try:
        from importlib.metadata import version as _pkg_version

        version = _parse_version(_pkg_version("kdna"))
    except Exception:
        pass
    if version is None:
        # Fall back to module attribute if the dist metadata is missing.
        import kdna

        version = _parse_version(getattr(kdna, "__version__", ""))

    if version is None:
        print("  ⚠ kdna.core importable but version undetectable — assuming OK")
        return True

    want = ".".join(map(str, MIN_CORE_VERSION))
    got = ".".join(map(str, version))
    if version >= MIN_CORE_VERSION:
        print(f"  ✓ kdna.core {got} (>= {want})")
        return True
    print(f"  ✗ kdna.core {got} is below minimum {want}")
    print("    Upgrade: sync vendor/kdna-python-sdk with the official SDK")
    return False


def check_cli() -> bool:
    print("── JS CLI ──")
    configured = os.environ.get("COWORKER_KDNA_CLI_JS")
    script = Path(configured).expanduser() if configured else LOCAL_CLI
    if not script.is_file():
        if configured:
            print("  ✗ the configured KDNA CLI entry does not exist")
            return False
        print("  · local KDNA CLI not installed (Python-only setup)")
        return True

    node = os.environ.get("COWORKER_KDNA_NODE") or shutil.which("node")
    if not node:
        print("  ✗ configured KDNA CLI needs Node.js")
        return False

    try:
        proc = subprocess.run([node, str(script), "--version"],
                              capture_output=True, text=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        print("  ✗ the selected KDNA CLI could not report its version")
        return False

    version = _parse_version(proc.stdout)
    if version is None:
        print("  ✗ the selected KDNA CLI reported an invalid version")
        return False

    want = ".".join(map(str, MIN_CLI_VERSION))
    got = ".".join(map(str, version))
    if version == MIN_CLI_VERSION:
        print(f"  ✓ KDNA CLI {got} matches the release pin")
        return True
    print(f"  ✗ the selected KDNA CLI is {got}. The release pins {want}.")
    print("    Run make setup and use the explicitly installed CLI entry.")
    return False


def main() -> int:
    print("kdna work — toolchain compatibility check")
    ok_core = check_core()
    ok_cli = check_cli()
    print()
    if ok_core and ok_cli:
        print("✓ toolchain compatible")
        return 0
    print("✗ toolchain incompatible — see failures above")
    return 1


if __name__ == "__main__":
    sys.exit(main())
