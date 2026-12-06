#!/usr/bin/env python3
"""Prepare the pinned native KDNA runtime (macOS, Linux, Windows) for a release build."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import stage_kdna_native as stage


PACKAGING = Path(__file__).resolve().parent
LOCKED_PACKAGES = PACKAGING / "native-runtime"


def _archive_distribution_name(archive_name: str) -> str:
    for suffix in (".tar.gz", ".tar.xz", ".zip"):
        if archive_name.endswith(suffix):
            return archive_name[: -len(suffix)]
    raise SystemExit(f"KDNA_NATIVE_NODE_ARCHIVE_UNSUPPORTED: {archive_name}")


def _extract_node(
    archive_path: Path,
    distribution: str,
    destination: Path,
    node_binary_name: str,
) -> Path:
    if archive_path.name.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as archive:
            for member_rel in (node_binary_name, "LICENSE"):
                member_name = f"{distribution}/{member_rel}"
                try:
                    info = archive.getinfo(member_name)
                except KeyError as exc:
                    raise SystemExit(
                        f"KDNA_NATIVE_NODE_ARCHIVE_INVALID: missing {member_name}"
                    ) from exc
                if info.is_dir():
                    raise SystemExit(
                        f"KDNA_NATIVE_NODE_ARCHIVE_INVALID: {member_rel} is not a regular file"
                    )
                target = destination / member_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
        return destination / node_binary_name

    mode = "r:xz" if archive_path.name.endswith(".tar.xz") else "r:gz"
    with tarfile.open(archive_path, mode) as archive:
        for name in (f"bin/{node_binary_name}", "LICENSE"):
            member = archive.getmember(f"{distribution}/{name}")
            if not member.isfile():
                raise SystemExit(
                    f"KDNA_NATIVE_NODE_ARCHIVE_INVALID: {name} is not a regular file"
                )
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
    node = destination / "bin" / node_binary_name
    node.chmod(0o755)
    return node


def prepare(out: Path, node_archive: Path | None = None) -> None:
    pins, _target = stage._pins_target(stage.DEFAULT_PINS)
    archive_name = str(pins.get("node_archive_name") or "")
    node_binary_name = str(
        pins.get("node_binary_name") or ("node.exe" if os.name == "nt" else "node")
    )
    if not archive_name:
        raise SystemExit("KDNA_NATIVE_PINS_INVALID: missing node_archive_name")
    distribution = _archive_distribution_name(archive_name)
    if out.exists():
        raise SystemExit(f"Native runtime output already exists: {out}")

    with tempfile.TemporaryDirectory(prefix="kdna-native-release-") as scratch:
        root = Path(scratch)
        if node_archive is None:
            node_archive = root / archive_name
            url = f"https://nodejs.org/dist/{stage.EXPECTED_NODE_VERSION}/{archive_name}"
            with urllib.request.urlopen(url, timeout=120) as response, node_archive.open("wb") as output:
                shutil.copyfileobj(response, output)
        stage.verify_node_archive(node_archive, pins)
        node = _extract_node(node_archive, distribution, root / distribution, node_binary_name)

        modules = root / "packages"
        modules.mkdir()
        for name in ("package.json", "package-lock.json"):
            shutil.copy2(LOCKED_PACKAGES / name, modules / name)
        npm_bin = shutil.which("npm") or "npm"
        subprocess.run(
            [npm_bin, "ci", "--ignore-scripts", "--no-audit", "--no-fund",
             "--registry", "https://registry.npmjs.org", "--userconfig", os.devnull],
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
