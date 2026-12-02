#!/usr/bin/env python3
"""Prepare the pinned macOS runtime for a local or CI release build."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

import stage_kdna_native as stage


PACKAGING = Path(__file__).resolve().parent
LOCKED_PACKAGES = PACKAGING / "native-runtime"


def _extract_node(archive_path: Path, distribution: str, destination: Path) -> Path:
    with tarfile.open(archive_path, "r:gz") as archive:
        for name in ("bin/node", "LICENSE"):
            member = archive.getmember(f"{distribution}/{name}")
            if not member.isfile():
                raise SystemExit(f"KDNA_NATIVE_NODE_ARCHIVE_INVALID: {name} is not a regular file")
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
    node = destination / "bin" / "node"
    node.chmod(0o755)
    return node


def prepare(out: Path, node_archive: Path | None = None) -> None:
    pins, target = stage._pins_target(stage.DEFAULT_PINS)
    distribution = f"node-{stage.EXPECTED_NODE_VERSION}-{target}"
    if out.exists():
        raise SystemExit(f"Native runtime output already exists: {out}")

    with tempfile.TemporaryDirectory(prefix="kdna-native-release-") as scratch:
        root = Path(scratch)
        if node_archive is None:
            node_archive = root / f"{distribution}.tar.gz"
            url = f"https://nodejs.org/dist/{stage.EXPECTED_NODE_VERSION}/{node_archive.name}"
            with urllib.request.urlopen(url, timeout=120) as response, node_archive.open("wb") as output:
                shutil.copyfileobj(response, output)
        stage.verify_node_archive(node_archive, pins)
        node = _extract_node(node_archive, distribution, root / distribution)

        modules = root / "packages"
        modules.mkdir()
        for name in ("package.json", "package-lock.json"):
            shutil.copy2(LOCKED_PACKAGES / name, modules / name)
        subprocess.run(
            ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund",
             "--registry", "https://registry.npmjs.org", "--userconfig", "/dev/null"],
            cwd=modules,
            check=True,
        )
        subprocess.run(
            [sys.executable, str(PACKAGING / "stage_kdna_native.py"),
             "--cli-root", str(modules / "node_modules" / stage.CLI_PACKAGE),
             "--node", str(node), "--node-archive", str(node_archive), "--out", str(out)],
            check=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--node-archive", type=Path, help="reuse a local copy of the official archive")
    args = parser.parse_args()
    node_archive = args.node_archive.expanduser().resolve() if args.node_archive else None
    prepare(args.out.expanduser().resolve(), node_archive)


if __name__ == "__main__":
    main()
