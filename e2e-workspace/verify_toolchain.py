#!/usr/bin/env python3
"""KDNA toolchain compatibility guard (e2e-workspace/verify_toolchain.py).

Single source of truth for "which KDNA toolchain versions does this repo
support?" — used by `make e2e` and readable by CI.

Checks (each non-fatal alone; the aggregate exit code decides):
  1. Python Core: importable, version >= MIN_CORE_VERSION.
  2. JS CLI: use the explicit pinned entry when provided, then an optional PATH
     CLI. Require version >= MIN_CLI_VERSION for either one.
     Absence is NOT a failure (Python Core covers the core operations);
     an *outdated* CLI is, because it would silently produce
     pre-CBOR assets that the Python Core cannot read (see
     docs/e2e-verification.md, "问题 1").

Exit 0 = compatible. Exit 1 = at least one hard requirement unmet.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

MIN_CORE_VERSION = (0, 6, 0)
MIN_CLI_VERSION = (0, 47, 1)  # tracks the bundled native-runtime @aikdna/kdna-cli pin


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
    script = os.environ.get("COWORKER_KDNA_CLI_JS")
    if script:
        node = os.environ.get("COWORKER_KDNA_NODE") or shutil.which("node")
        if not node:
            print("  ✗ configured KDNA CLI needs Node.js")
            return False
        argv = [node, script, "--version"]
    else:
        binary = shutil.which("kdna")
        if binary is None:
            print("  · kdna CLI not on PATH — OK (bundled native runtime handles 0.6.0 operations)")
            return True
        argv = [binary, "--version"]

    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=30, check=True
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  ⚠ 'kdna --version' failed ({exc}) — treating as incompatible")
        return False

    version = _parse_version((proc.stdout or "") + (proc.stderr or ""))
    if version is None:
        print(f"  ⚠ could not parse version from 'kdna --version' output: "
              f"{(proc.stdout or proc.stderr or '').strip()[:120]}")
        return False

    want = ".".join(map(str, MIN_CLI_VERSION))
    got = ".".join(map(str, version))
    if version >= MIN_CLI_VERSION:
        print(f"  ✓ kdna CLI {got} (>= {want})")
        return True
    print(f"  ✗ kdna CLI {got} is below minimum {want}")
    print(f"    KDNA Work expects @aikdna/kdna-cli >= {want}.")
    print("    Upgrade:")
    print("      npm install -g @aikdna/kdna-cli@latest")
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
