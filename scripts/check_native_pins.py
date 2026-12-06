#!/usr/bin/env python3
"""Single-source consistency gate for KDNA native runtime & CLI pins.

Canonical source of truth: ``kdna-work/packaging/kdna-native-pins.json``.
Verifies that every consumer across packaging, runtime, dev setup, and
toolchain verification stays aligned to the exact pinned coordinates:

  1. kdna-work/packaging/kdna-native-pins.json (cross-target agreement)
  2. kdna-work/packaging/native-runtime/package.json & package-lock.json
  3. kdna-work/packaging/stage_kdna_native.py (EXPECTED + EXPECTED_NODE_VERSION)
  4. kdna-work/coworker/tools/kdna_native.py (CLI_VERSION, CORE_VERSION, READ_VERSION)
  5. scripts/setup_dev.sh (MIN_CLI_VERSION)
  6. e2e-workspace/verify_toolchain.py (MIN_CLI_VERSION)
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PINS_JSON = ROOT / "kdna-work" / "packaging" / "kdna-native-pins.json"
NATIVE_PKG_JSON = ROOT / "kdna-work" / "packaging" / "native-runtime" / "package.json"
NATIVE_LOCK_JSON = ROOT / "kdna-work" / "packaging" / "native-runtime" / "package-lock.json"
STAGE_PY = ROOT / "kdna-work" / "packaging" / "stage_kdna_native.py"
KDNA_NATIVE_PY = ROOT / "kdna-work" / "coworker" / "tools" / "kdna_native.py"
SETUP_DEV_SH = ROOT / "scripts" / "setup_dev.sh"
VERIFY_TOOLCHAIN_PY = ROOT / "e2e-workspace" / "verify_toolchain.py"
GUI_PKG_JSON = ROOT / "kdna-work" / "surfaces" / "gui" / "package.json"

REQUIRED_TARGETS = ("darwin-arm64", "darwin-x64", "linux-x64", "win32-x64")


def _extract_python_assignments(path: Path) -> dict[str, object]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    values: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                continue
    return values


def check_pins() -> list[str]:
    errors: list[str] = []

    try:
        pins_doc = json.loads(PINS_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"cannot parse {PINS_JSON.relative_to(ROOT)}: {exc}"]

    if pins_doc.get("format") != "kdna-work.native-pins/1":
        errors.append(f"{PINS_JSON.relative_to(ROOT)}: unexpected format {pins_doc.get('format')!r}")

    targets = pins_doc.get("targets")
    if not isinstance(targets, dict) or not targets:
        return errors + [f"{PINS_JSON.relative_to(ROOT)}: missing targets map"]

    for target in REQUIRED_TARGETS:
        if target not in targets:
            errors.append(f"{PINS_JSON.relative_to(ROOT)}: missing required target {target!r}")

    canonical: tuple[str, str, str, str] | None = None
    for target, row in sorted(targets.items()):
        if not isinstance(row, dict):
            errors.append(f"{PINS_JSON.relative_to(ROOT)}: target {target!r} is not an object")
            continue
        coords = (
            str(row.get("cli_version") or ""),
            str(row.get("core_version") or ""),
            str(row.get("read_version") or ""),
            str(row.get("node_version") or ""),
        )
        if not all(coords):
            errors.append(f"{PINS_JSON.relative_to(ROOT)}: target {target!r} has empty version fields: {coords!r}")
            continue
        if canonical is None:
            canonical = coords
        elif coords != canonical:
            errors.append(
                f"{PINS_JSON.relative_to(ROOT)}: target {target!r} coords {coords!r} "
                f"!= canonical {canonical!r}"
            )
        archive_name = str(row.get("node_archive_name") or "")
        if coords[3] not in archive_name:
            errors.append(
                f"{PINS_JSON.relative_to(ROOT)}: target {target!r} node_archive_name {archive_name!r} "
                f"does not match node_version {coords[3]!r}"
            )

    if canonical is None:
        return errors + [f"{PINS_JSON.relative_to(ROOT)}: no valid canonical target coordinates"]

    cli_ver, core_ver, read_ver, node_ver = canonical

    # 2. packaging/native-runtime/package.json & package-lock.json
    pkg = json.loads(NATIVE_PKG_JSON.read_text(encoding="utf-8"))
    pkg_cli = (pkg.get("dependencies") or {}).get("@aikdna/kdna-cli")
    if pkg_cli != cli_ver:
        errors.append(
            f"{NATIVE_PKG_JSON.relative_to(ROOT)}: @aikdna/kdna-cli={pkg_cli!r} != {cli_ver!r}"
        )

    lock = json.loads(NATIVE_LOCK_JSON.read_text(encoding="utf-8"))
    lock_pkgs = lock.get("packages") or {}
    for pkg_name, expected_ver in (
        ("node_modules/@aikdna/kdna-cli", cli_ver),
        ("node_modules/@aikdna/kdna-core", core_ver),
        ("node_modules/@aikdna/kdna-read", read_ver),
    ):
        observed = (lock_pkgs.get(pkg_name) or {}).get("version")
        if observed != expected_ver:
            errors.append(
                f"{NATIVE_LOCK_JSON.relative_to(ROOT)}: {pkg_name}={observed!r} != {expected_ver!r}"
            )

    # 3. packaging/stage_kdna_native.py
    stage_vars = _extract_python_assignments(STAGE_PY)
    if stage_vars.get("EXPECTED") != (cli_ver, core_ver, read_ver):
        errors.append(
            f"{STAGE_PY.relative_to(ROOT)}: EXPECTED={stage_vars.get('EXPECTED')!r} "
            f"!= {(cli_ver, core_ver, read_ver)!r}"
        )
    if stage_vars.get("EXPECTED_NODE_VERSION") != node_ver:
        errors.append(
            f"{STAGE_PY.relative_to(ROOT)}: EXPECTED_NODE_VERSION={stage_vars.get('EXPECTED_NODE_VERSION')!r} "
            f"!= {node_ver!r}"
        )

    # 4. coworker/tools/kdna_native.py
    native_vars = _extract_python_assignments(KDNA_NATIVE_PY)
    for var_name, expected_ver in (
        ("CLI_VERSION", cli_ver),
        ("CORE_VERSION", core_ver),
        ("READ_VERSION", read_ver),
    ):
        if native_vars.get(var_name) != expected_ver:
            errors.append(
                f"{KDNA_NATIVE_PY.relative_to(ROOT)}: {var_name}={native_vars.get(var_name)!r} != {expected_ver!r}"
            )

    # 5. scripts/setup_dev.sh
    setup_text = SETUP_DEV_SH.read_text(encoding="utf-8")
    m = re.search(r'^MIN_CLI_VERSION="([^"]+)"', setup_text, re.M)
    if not m:
        errors.append(f"{SETUP_DEV_SH.relative_to(ROOT)}: MIN_CLI_VERSION not found")
    elif m.group(1) != cli_ver:
        errors.append(
            f"{SETUP_DEV_SH.relative_to(ROOT)}: MIN_CLI_VERSION={m.group(1)!r} != {cli_ver!r}"
        )

    # 6. e2e-workspace/verify_toolchain.py
    vt_vars = _extract_python_assignments(VERIFY_TOOLCHAIN_PY)
    expected_tuple = tuple(int(part) for part in cli_ver.split("."))
    if vt_vars.get("MIN_CLI_VERSION") != expected_tuple:
        errors.append(
            f"{VERIFY_TOOLCHAIN_PY.relative_to(ROOT)}: MIN_CLI_VERSION={vt_vars.get('MIN_CLI_VERSION')!r} "
            f"!= {expected_tuple!r}"
        )

    # 7. surfaces/gui/package.json (@aikdna/kdna-core & @aikdna/kdna-read)
    gui_pkg = json.loads(GUI_PKG_JSON.read_text(encoding="utf-8"))
    gui_deps = gui_pkg.get("dependencies") or {}
    for pkg_name, expected_ver in (
        ("@aikdna/kdna-core", core_ver),
        ("@aikdna/kdna-read", read_ver),
    ):
        observed = gui_deps.get(pkg_name)
        if observed != expected_ver:
            errors.append(
                f"{GUI_PKG_JSON.relative_to(ROOT)}: {pkg_name}={observed!r} != {expected_ver!r}"
            )

    return errors


def main() -> int:
    errors = check_pins()
    if errors:
        print("✗ KDNA native runtime pin mismatch:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    pins_doc = json.loads(PINS_JSON.read_text(encoding="utf-8"))
    row = next(iter(pins_doc["targets"].values()))
    print(
        "✓ KDNA native pins consistent across all 7 manifests/consumers "
        f"(cli={row['cli_version']}, core={row['core_version']}, "
        f"read={row['read_version']}, node={row['node_version']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
