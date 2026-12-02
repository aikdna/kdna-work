#!/usr/bin/env python3
"""Read an asset from the delivered native runtime before wrapping the DMG."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import subprocess
import tempfile
from pathlib import Path

import stage_kdna_native as stage
from coworker.tools.kdna_authoring import authoring_from_draft


_MACH_O_MAGICS = {
    b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
}


def _os_version(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+){1,2}", value):
        raise SystemExit(f"KDNA_MACOS_DEPLOYMENT_INVALID: malformed system version {value!r}")
    parts = [int(part) for part in value.split(".")]
    return parts[0], parts[1], parts[2] if len(parts) == 3 else 0


def _macos_build_versions(output: str) -> list[str]:
    versions = []
    for command in re.split(r"(?m)^Load command \d+\s*$", output):
        if re.search(r"(?im)^\s*cmd LC_BUILD_VERSION\s*$", command):
            if not re.search(r"(?im)^\s*platform MACOS\s*$", command):
                continue
            field = "minos"
        elif re.search(r"(?m)^\s*cmd LC_VERSION_MIN_MACOSX\s*$", command):
            field = "version"
        else:
            continue
        match = re.search(rf"(?m)^\s*{field}\s+(\S+)", command)
        if match:
            versions.append(match[1])
    return versions


def check_macos_deployment(app: Path) -> None:
    contents = app / "Contents"
    with (contents / "Info.plist").open("rb") as handle:
        info = plistlib.load(handle)
    declared = info.get("LSMinimumSystemVersion")
    declared_min = _os_version(declared)
    executable = contents / "MacOS" / info.get("CFBundleExecutable", "")
    checked = set()
    for path in sorted(contents.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as handle:
            if handle.read(4) not in _MACH_O_MAGICS:
                continue
        result = subprocess.run(["/usr/bin/xcrun", "vtool", "-show-build", str(path)],
                                env={"PATH": os.defpath}, capture_output=True, text=True, timeout=10)
        versions = _macos_build_versions(result.stdout)
        if result.returncode or not versions:
            raise SystemExit(f"KDNA_MACOS_DEPLOYMENT_INVALID: cannot read deployment metadata for {path.relative_to(contents)}")
        for version in versions:
            minimum = _os_version(version)
            if minimum > declared_min:
                raise SystemExit(f"KDNA_MACOS_DEPLOYMENT_INVALID: {path.relative_to(contents)} requires macOS {version}; Info.plist declares {declared}")
        checked.add(path)
    if executable not in checked:
        raise SystemExit("KDNA_MACOS_DEPLOYMENT_INVALID: the app executable was not checked")
    print(f"macOS {declared} deployment declaration verified across {len(checked)} Mach-O files")


def _node(runtime: Path, work: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(runtime / "bin" / "node"), *args],
        cwd=work,
        env={"PATH": os.defpath, "HOME": str(work), "TMPDIR": str(work)},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _cli(runtime: Path, work: Path, *args: str) -> dict:
    entry = runtime / "node_modules" / stage.CLI_PACKAGE / "src" / "cli.js"
    process = _node(runtime, work, str(entry), *args)
    if process.returncode:
        raise SystemExit(f"KDNA_NATIVE_ARTIFACT_INVALID: {args[0]} exited {process.returncode}")
    try:
        return json.loads(process.stdout)
    except ValueError as exc:
        raise SystemExit(f"KDNA_NATIVE_ARTIFACT_INVALID: {args[0]} produced invalid JSON") from exc


def smoke(runtime: Path, reference: Path) -> None:
    reference = stage.verify_bundle(reference)
    manifest_path = runtime / "manifest.json"
    node = runtime / "bin" / "node"
    if not node.is_file() or not os.access(node, os.X_OK) or not manifest_path.is_file():
        raise SystemExit("KDNA_NATIVE_ARTIFACT_INVALID: packaged Node or manifest is missing")
    if manifest_path.read_bytes() != (reference / "manifest.json").read_bytes():
        raise SystemExit("KDNA_NATIVE_ARTIFACT_INVALID: packaged manifest differs from the stage manifest")

    # PyInstaller and codesign rewrite Mach-O signatures. The JS package trees
    # should match the staged hashes exactly, and the packaged Node must run.
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for label, package in (("cli", stage.CLI_PACKAGE), ("core", stage.CORE_PACKAGE), ("read", stage.READ_PACKAGE)):
        key = f"{label}_tree_sha256"
        stage._check(key, manifest[key], stage._tree_sha256(runtime / "node_modules" / package))

    with tempfile.TemporaryDirectory(prefix="kdna-native-smoke-") as scratch:
        work = Path(scratch)
        version = _node(runtime, work, "--version")
        if version.returncode:
            raise SystemExit(f"KDNA_NATIVE_ARTIFACT_INVALID: packaged Node --version exited {version.returncode}")
        stage._check("packaged Node version", manifest["node_version"], version.stdout.strip())
        asset_id = "asset:work-release-smoke"
        statement = "Keep the evidence alongside the summary."
        draft = {
            "id": "release-smoke", "title": "Release smoke", "summary": "Verify delivery.",
            "relation": "mine", "version": "1.0.0",
            "issues": [{"id": "summary", "question": "What goes with the summary?",
                        "judgment": statement, "why": "The next reader can verify it."}],
        }
        authored = authoring_from_draft(draft, language="en", asset_id=asset_id)["authored"]
        source = work / "author.json"
        source.write_text(json.dumps(authored), encoding="utf-8")
        asset = work / "smoke.kdna"
        _cli(reference, work, "create", str(source), "--output", str(asset), "--allow-create")
        judgment_id = authored["payload"]["judgments"][0]["id"]
        result = _cli(runtime, work, "read", str(asset), "--mode", "exact_selection",
                      "--asset-id", asset_id, "--asset-version", "1.0.0",
                      "--judgment-id", judgment_id, "--allow-read", "--view", "raw")
        envelope = result.get("envelope") or {}
        content = envelope.get("content") or {}
        selection = content.get("selected") or {}
        digest = "sha256:" + hashlib.sha256(asset.read_bytes()).hexdigest()
        if (result.get("channel") != "read_envelope" or envelope.get("status") != "ready"
                or selection.get("judgment_ids") != [judgment_id]
                or envelope.get("digests", {}).get("A", {}).get("observed") != digest
                or statement not in json.dumps(content.get("closure"))):
            raise SystemExit("KDNA_NATIVE_ARTIFACT_INVALID: packaged exact read did not return the fixture")
    print(f"KDNA native artifact read verified ({manifest['cli_version']})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    entry = parser.add_mutually_exclusive_group(required=True)
    entry.add_argument("--runtime", type=Path)
    entry.add_argument("--app", type=Path)
    parser.add_argument("--reference", type=Path, required=True)
    args = parser.parse_args()
    if args.app is not None:
        from check_macos_kdna_associations import check_macos_kdna_associations

        app = args.app.resolve()
        check_macos_kdna_associations(app)
        check_macos_deployment(app)
        runtime = app / "Contents/Resources/sidecar/_internal/kdna-native"
    else:
        runtime = args.runtime.resolve()
    smoke(runtime, args.reference)
