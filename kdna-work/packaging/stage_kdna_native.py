#!/usr/bin/env python3
"""Stage the pinned native KDNA runtime for a desktop build.

F4-2b1 packaging: the packaged app must not rely on a machine-wide Node.js or
``~/.kdnawork/kdna-native``. This script copies one pinned Node runtime and one
pinned CLI/core/read tree into a build-local ``kdna-native`` directory; the
PyInstaller spec places that directory at ``_MEIPASS/kdna-native``.

The output is a build artifact, never committed:

    python packaging/stage_kdna_native.py \
      --cli-root /path/to/node_modules/@aikdna/kdna-cli \
      --node /path/to/node \
      --node-archive /path/to/node-v26.5.0.tar.gz \
      --out build/kdna-native

``--cli-root`` is an installed ``@aikdna/kdna-cli`` package root. Both npm
layouts are supported:

* hoisted: ``<root>/node_modules/@aikdna/kdna-cli`` with core/read and the
  ordinary dependencies beside it under ``<root>/node_modules``;
* nested: ``<cli>/node_modules/@aikdna/kdna-core`` plus the CLI's ordinary
  dependencies under ``<cli>/node_modules``;
* pnpm-style links resolve to the same package roots and are searched upward.

The effective ``node_modules`` root can also be passed explicitly with
``--node-modules-root``. The staged tree is checked against
``packaging/kdna-native-pins.json`` before any staged JavaScript runs; a
mismatch fails closed and no bundle is published. ``--print-pins`` records
hashes from a verified cold install, for maintaining the pins file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CLI_PACKAGE = "@aikdna/kdna-cli"
CORE_PACKAGE = "@aikdna/kdna-core"
READ_PACKAGE = "@aikdna/kdna-read"
EXPECTED = ("0.48.0", "0.38.0", "0.14.0")
EXPECTED_NODE_VERSION = "v22.23.5"
PINS_FORMAT = "kdna-work.native-pins/1"
BUNDLE_FORMAT = "kdna-work.native-bundle/1"
DEFAULT_PINS = Path(__file__).with_name("kdna-native-pins.json")
IGNORE = shutil.ignore_patterns(
    ".git", ".github", "test", "tests", "__tests__", "coverage", "*.test.js",
    "*.spec.js", "*.md", "*.map",
)
SKIP_TOP_LEVEL = {".bin", ".package-lock.json", "@aikdna"}


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _tree_sha256(root: Path, *, skip=None) -> str:
    """Deterministic tree hash: sorted POSIX relpath, size and file hash.

    Each record is ``relpath NUL size-decimal NUL sha256-hex LF``. Only files
    are included, so empty directories and copy order cannot change the result.
    """
    digest = hashlib.sha256()
    records = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if skip is not None and skip(rel):
            continue
        records.append((rel, path))
    for rel, path in sorted(records, key=lambda row: row[0]):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(path.stat().st_size).encode("ascii"))
        digest.update(b"\0")
        digest.update(_sha256(path).removeprefix("sha256:").encode("ascii"))
        digest.update(b"\n")
    return "sha256:" + digest.hexdigest()


def _copy(source: Path, target: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, target, ignore=IGNORE)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _version(package_root: Path, expected_name: str) -> str:
    manifest = _read_json(package_root / "package.json")
    if manifest.get("name") != expected_name:
        raise SystemExit(f"{package_root} is not {expected_name}")
    return str(manifest.get("version") or "")


def _node_version(node: Path) -> str:
    run = subprocess.run(
        [str(node), "--version"], capture_output=True, text=True, timeout=30
    )
    if run.returncode != 0:
        raise SystemExit(f"Node runtime does not run: {node}")
    version = (run.stdout or "").strip()
    if version != EXPECTED_NODE_VERSION:
        raise SystemExit(
            f"Node {EXPECTED_NODE_VERSION} is required (found {version!r})"
        )
    return version


def _target_id() -> str:
    system = {"darwin": "darwin", "linux": "linux", "win32": "win32"}.get(
        sys.platform, sys.platform
    )
    machine = platform.machine().lower()
    arch = {
        "x86_64": "x64", "amd64": "x64",
        "aarch64": "arm64", "arm64": "arm64",
    }.get(machine, machine)
    return f"{system}-{arch}"


def _is_package(root: Path, name: str) -> bool:
    return _read_json(root / name / "package.json").get("name") == name


def _resolve_node_modules_root(
    cli_root: Path, explicit: Path | None = None
) -> Path:
    """Find the ``node_modules`` directory that owns core/read and the deps.

    In an npm hoisted install the CLI lives at
    ``<root>/node_modules/@aikdna/kdna-cli`` and core/read at
    ``<root>/node_modules/@aikdna/``; in a nested install they are under
    ``<cli>/node_modules/@aikdna/``. pnpm links resolve to one of those shapes
    or to a store node_modules; both are searched upward.
    """
    if explicit is not None:
        candidates = [explicit.expanduser().resolve()]
    else:
        candidates = []
        # Nested layout first; then the scope parent (hoisted layout).
        candidates.append(cli_root / "node_modules")
        parent = cli_root.parent.parent
        if parent.name == "node_modules" or (parent / CLI_PACKAGE).is_dir():
            candidates.append(parent)
        # pnpm / unusual layouts: walk toward the filesystem root.
        for ancestor in cli_root.parents:
            if ancestor.name == "node_modules":
                candidates.append(ancestor)
            candidates.append(ancestor / "node_modules")
    seen = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if _is_package(candidate, CORE_PACKAGE) and _is_package(
            candidate, READ_PACKAGE
        ):
            return candidate
    if explicit is not None:
        raise SystemExit(
            f"--node-modules-root {explicit} does not contain {CORE_PACKAGE} "
            f"and {READ_PACKAGE}"
        )
    raise SystemExit(
        f"cannot find {CORE_PACKAGE} and {READ_PACKAGE} from {cli_root}; "
        "pass --node-modules-root"
    )


def _copy_licenses(cli_root: Path, node_modules_root: Path, node: Path, out: Path) -> None:
    licenses = out / "licenses"
    licenses.mkdir(parents=True, exist_ok=True)
    for source, name in (
        (cli_root / "LICENSE", "kdna-cli-LICENSE"),
        (cli_root / "NOTICE", "kdna-cli-NOTICE"),
        (node_modules_root / CORE_PACKAGE / "LICENSE", "kdna-core-LICENSE"),
        (node_modules_root / READ_PACKAGE / "LICENSE", "kdna-read-LICENSE"),
        (node.parent.parent / "LICENSE", "node-LICENSE"),
    ):
        if source.is_file():
            shutil.copy2(source, licenses / name)


def _pins_target(pins_path: Path) -> tuple[dict, str]:
    try:
        document = json.loads(pins_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"KDNA_NATIVE_PINS_INVALID: cannot read {pins_path}") from exc
    if not isinstance(document, dict) or document.get("format") != PINS_FORMAT:
        raise SystemExit(f"KDNA_NATIVE_PINS_INVALID: {pins_path}")
    targets = document.get("targets")
    if not isinstance(targets, dict):
        raise SystemExit(f"KDNA_NATIVE_PINS_INVALID: {pins_path}")
    target = _target_id()
    row = targets.get(target)
    if not isinstance(row, dict):
        raise SystemExit(f"KDNA_NATIVE_PINS_MISSING: no pins for {target}")
    return row, target


def _mismatch(field: str, expected, observed) -> SystemExit:
    return SystemExit(
        f"KDNA_NATIVE_PIN_MISMATCH: {field}: expected {expected!r}, "
        f"observed {observed!r}"
    )


def _check(field: str, expected, observed) -> None:
    if expected != observed:
        raise _mismatch(field, expected, observed)


def verify_node_archive(archive: Path, pins: dict) -> str:
    """Verify the official archive before extracting or running its contents."""
    digest = _sha256(archive)
    _check("node_archive_sha256", pins.get("node_archive_sha256"), digest)
    return digest


def _verify_pins(pins: dict, actual: dict) -> None:
    for field in (
        "node_version", "node_sha256",
        "cli_version", "core_version", "read_version",
        "source_cli_tree_sha256", "source_core_tree_sha256",
        "source_read_tree_sha256",
        "cli_tree_sha256", "core_tree_sha256", "read_tree_sha256",
        "dependencies_tree_sha256",
        "cli_manifest_sha256", "core_manifest_sha256", "read_manifest_sha256",
        "binding_sha256",
    ):
        if field not in pins or field not in actual:
            raise _mismatch(
                field,
                pins.get(field, "<missing in pins>"),
                actual.get(field, "<missing in actual>"),
            )
        _check(field, pins.get(field), actual.get(field))


def _stage(
    cli_root: Path,
    node_modules_root: Path,
    node: Path,
    out: Path,
) -> None:
    package_target = out / "node_modules" / "@aikdna" / "kdna-cli"
    _copy(cli_root / "src", package_target / "src")
    _copy(cli_root / "schema", package_target / "schema")
    _copy(cli_root / "package.json", package_target / "package.json")
    _copy(
        cli_root / "public-contract-binding.json",
        package_target / "public-contract-binding.json",
    )
    sibling = out / "node_modules" / "@aikdna"
    sibling.mkdir(parents=True, exist_ok=True)
    for name in (CORE_PACKAGE, READ_PACKAGE):
        _copy(node_modules_root / name, sibling / name.split("/")[-1])
    for entry in sorted(node_modules_root.iterdir(), key=lambda row: row.name):
        if entry.name in SKIP_TOP_LEVEL or entry.name.startswith("."):
            continue
        _copy(entry, out / "node_modules" / entry.name)
    (out / "bin").mkdir()
    node_name = "node.exe" if os.name == "nt" else "node"
    shutil.copy2(node, out / "bin" / node_name)
    if os.name != "nt":
        os.chmod(out / "bin" / node_name, 0o755)
    _copy_licenses(cli_root, node_modules_root, node, out)


def _source_hashes(cli_root: Path, node_modules_root: Path) -> dict:
    """Hashes of the full installed packages (the staged tree is checked too)."""
    skip = lambda rel: rel.split("/", 1)[0] in {"node_modules", ".git"}
    return {
        "source_cli_tree_sha256": _tree_sha256(cli_root, skip=skip),
        "source_core_tree_sha256": _tree_sha256(
            (node_modules_root / CORE_PACKAGE).resolve(), skip=skip
        ),
        "source_read_tree_sha256": _tree_sha256(
            (node_modules_root / READ_PACKAGE).resolve(), skip=skip
        ),
    }


def _actual_hashes(
    out: Path, node_name: str, versions: tuple[str, str, str], node_version: str
) -> dict:
    package_target = out / "node_modules" / "@aikdna" / "kdna-cli"
    core_target = out / "node_modules" / "@aikdna" / "kdna-core"
    read_target = out / "node_modules" / "@aikdna" / "kdna-read"
    return {
        "node_version": node_version,
        "node_sha256": _sha256(out / "bin" / node_name),
        "cli_version": versions[0],
        "core_version": versions[1],
        "read_version": versions[2],
        "cli_tree_sha256": _tree_sha256(package_target),
        "core_tree_sha256": _tree_sha256(core_target),
        "read_tree_sha256": _tree_sha256(read_target),
        "dependencies_tree_sha256": _tree_sha256(
            out / "node_modules",
            skip=lambda rel: rel.split("/", 1)[0] == "@aikdna",
        ),
        "cli_manifest_sha256": _sha256(package_target / "package.json"),
        "core_manifest_sha256": _sha256(core_target / "package.json"),
        "read_manifest_sha256": _sha256(read_target / "package.json"),
        "binding_sha256": _sha256(
            package_target / "public-contract-binding.json"
        ),
    }


def verify_bundle(bundle: Path, pins_path: Path = DEFAULT_PINS) -> Path:
    """Recheck a staged tree against platform pins without executing it."""
    bundle = bundle.expanduser().resolve()
    manifest = _read_json(bundle / "manifest.json")
    if (
        manifest.get("format") != BUNDLE_FORMAT
        or manifest.get("pins_format") != PINS_FORMAT
        or manifest.get("pins_verified") is not True
        or manifest.get("node_archive_verified") is not True
    ):
        raise SystemExit("KDNA_NATIVE_BUNDLE_INVALID: missing or invalid stage manifest")

    pins, target = _pins_target(pins_path)
    _check("target", target, manifest.get("target"))
    _check("node_archive_sha256", pins.get("node_archive_sha256"), manifest.get("node_archive_sha256"))
    _verify_pins(pins, manifest)

    node_name = "node.exe" if os.name == "nt" else "node"
    node = bundle / "bin" / node_name
    node_modules = bundle / "node_modules"
    if not node.is_file() or not os.access(node, os.X_OK) or not node_modules.is_dir():
        raise SystemExit("KDNA_NATIVE_BUNDLE_INVALID: executable Node or node_modules is missing")
    for path in bundle.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise SystemExit(f"KDNA_NATIVE_BUNDLE_INVALID: unexpected entry {path.relative_to(bundle)}")

    # These packages have individual tree hashes. Reject extra packages in the
    # scope before verifying the hash of dependencies outside that scope.
    packages = (CLI_PACKAGE, CORE_PACKAGE, READ_PACKAGE)
    scope = node_modules / "@aikdna"
    if not scope.is_dir() or {item.name for item in scope.iterdir()} != {
        name.split("/")[-1] for name in packages
    }:
        raise SystemExit("KDNA_NATIVE_BUNDLE_INVALID: unexpected @aikdna package set")
    versions = tuple(_version(node_modules / name, name) for name in packages)
    _check("native package versions", EXPECTED, versions)
    try:
        actual = _actual_hashes(bundle, node_name, versions, EXPECTED_NODE_VERSION)
    except OSError as exc:
        raise SystemExit(f"KDNA_NATIVE_BUNDLE_INVALID: cannot hash the staged runtime ({exc})") from exc
    _verify_pins(pins, {**manifest, **actual})
    return bundle


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-bundle", type=Path, help="verify an existing staged runtime")
    parser.add_argument("--cli-root", type=Path)
    parser.add_argument("--node", type=Path)
    parser.add_argument("--node-archive", type=Path)
    parser.add_argument("--node-modules-root", type=Path)
    parser.add_argument("--pins", type=Path, default=DEFAULT_PINS)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--print-pins", action="store_true",
        help="print hashes for a pins file; never used by a release build",
    )
    args = parser.parse_args()
    if args.verify_bundle is not None:
        print(verify_bundle(args.verify_bundle, args.pins))
        return 0
    if args.cli_root is None or args.node is None or args.out is None:
        parser.error("staging requires --cli-root, --node and --out")

    cli_root = args.cli_root.expanduser().resolve()
    node = args.node.expanduser().resolve()
    out = args.out.expanduser().resolve()
    if not (cli_root / "src" / "cli.js").is_file():
        raise SystemExit(f"{cli_root} does not contain src/cli.js")
    if not (cli_root / "public-contract-binding.json").is_file():
        raise SystemExit(f"{cli_root} does not contain public-contract-binding.json")
    if not node.is_file():
        raise SystemExit(f"Node runtime not found: {node}")
    if out.exists():
        if not args.force:
            raise SystemExit(f"{out} already exists; pass --force to replace it")
    out.parent.mkdir(parents=True, exist_ok=True)

    node_modules_root = _resolve_node_modules_root(
        cli_root, args.node_modules_root
    )
    cli_version = _version(cli_root, CLI_PACKAGE)
    core_version = _version(node_modules_root / CORE_PACKAGE, CORE_PACKAGE)
    read_version = _version(node_modules_root / READ_PACKAGE, READ_PACKAGE)
    versions = (cli_version, core_version, read_version)
    if versions != EXPECTED:
        raise SystemExit(
            "version mismatch: "
            f"{cli_version}/{core_version}/{read_version} != "
            f"{EXPECTED[0]}/{EXPECTED[1]}/{EXPECTED[2]}"
        )

    node_sha = _sha256(node)
    archive_sha = None
    pins = None
    target = _target_id()
    if not args.print_pins:
        if args.node_archive is None:
            raise SystemExit(
                "KDNA_NATIVE_NODE_ARCHIVE_REQUIRED: pass --node-archive so the "
                "pinned official Node archive can be verified"
            )
        pins, target = _pins_target(args.pins.expanduser())
        # Check the executable and archive before running either of them.
        _check("node_sha256", pins.get("node_sha256"), node_sha)
        _check("cli_version", pins.get("cli_version"), cli_version)
        _check("core_version", pins.get("core_version"), core_version)
        _check("read_version", pins.get("read_version"), read_version)
        archive_sha = verify_node_archive(args.node_archive.expanduser().resolve(), pins)
    elif args.node_archive is not None:
        archive_sha = _sha256(args.node_archive.expanduser().resolve())
    source_actual = _source_hashes(cli_root, node_modules_root)
    if pins is not None:
        for field in (
            "source_cli_tree_sha256", "source_core_tree_sha256",
            "source_read_tree_sha256",
        ):
            if field not in pins:
                raise _mismatch(field, "<missing in pins>", source_actual[field])
            _check(field, pins.get(field), source_actual[field])
    node_version = _node_version(node)
    _check("node_version", EXPECTED_NODE_VERSION, node_version)
    if pins is not None:
        _check("node_version", pins.get("node_version"), node_version)

    tmp = Path(tempfile.mkdtemp(prefix=out.name + ".tmp-", dir=out.parent))
    try:
        _stage(cli_root, node_modules_root, node, tmp)
        node_name = "node.exe" if os.name == "nt" else "node"
        actual = {
            **source_actual,
            **_actual_hashes(tmp, node_name, versions, node_version),
        }
        if args.print_pins:
            if archive_sha is not None:
                actual["node_archive_sha256"] = archive_sha
            document = {
                "format": PINS_FORMAT,
                "targets": {target: actual},
            }
            print(json.dumps(document, indent=2, sort_keys=True))
            return 0
        _verify_pins(pins, actual)
        manifest = {
            "format": BUNDLE_FORMAT,
            "target": target,
            "pins_format": PINS_FORMAT,
            "pins_verified": True,
            **actual,
            "node_archive_sha256": archive_sha,
            "node_archive_verified": archive_sha is not None,
        }
        # The manifest is written only after the pins passed; the probe then
        # runs the exact pinned staged tree.
        (tmp / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        probe = subprocess.run(
            [
                str(tmp / "bin" / node_name),
                "-e",
                (
                    "require(process.argv[1]); require(process.argv[2]);"
                    "console.log('ok')"
                ),
                str(
                    tmp / "node_modules" / "@aikdna" / "kdna-core" / "src"
                    / "public-contract" / "source-sections-node.js"
                ),
                str(
                    tmp / "node_modules" / "@aikdna" / "kdna-read" / "src"
                    / "protected-sections-node.js"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if probe.returncode != 0 or "ok" not in (probe.stdout or ""):
            raise SystemExit(
                "staged runtime failed its module probe: "
                + (probe.stderr or probe.stdout or "")[:500]
            )
        if out.exists():
            shutil.rmtree(out)
        os.replace(tmp, out)
        print(json.dumps(manifest, indent=2))
        return 0
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
