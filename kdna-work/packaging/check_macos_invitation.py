#!/usr/bin/env python3
"""Check macOS app channel contents and bundled license resources."""

from __future__ import annotations

import argparse
import sysconfig
from importlib.metadata import PackageNotFoundError
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.loader.pyimod01_archive import ArchiveReadError
from PyInstaller.utils.hooks import copy_metadata


_ZIP_SUFFIXES = {".zip", ".whl", ".egg"}
LICENSE_DISTRIBUTIONS = ("slack-bolt", "slack-sdk", "h11", "idna", "starlette")
_LICENSE_NAMES = ("LICENSE", "LICENSE.txt", "LICENSE.md")


def wheel_license_data(distribution: str) -> list[tuple[str, str]]:
    """Locate the installed wheel's original license files."""
    (metadata, destination), = copy_metadata(distribution)
    for directory in (Path("licenses"), Path(".")):
        sources = [Path(metadata) / directory / name for name in _LICENSE_NAMES]
        target = (Path(destination) / directory).as_posix()
        data = [(str(source), target) for source in sources if source.is_file()]
        if data:
            return data
    raise ValueError(f"{distribution} original LICENSE is missing from the build environment")


def cpython_license_data() -> tuple[str, str]:
    source = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
    if not source.is_file():
        raise ValueError("CPython original LICENSE.txt is missing from the build interpreter")
    return str(source), "third-party-licenses/CPython"


def _check_license(resources: Path, data: tuple[str, str], label: str) -> None:
    source, destination = data
    packaged = resources / "sidecar/_internal" / destination / Path(source).name
    if not packaged.is_file():
        raise ValueError(f"{label} packaged LICENSE is missing at {packaged.relative_to(resources)}")
    if packaged.read_bytes() != Path(source).read_bytes():
        raise ValueError(f"{label} packaged LICENSE is altered at {packaged.relative_to(resources)}")


def _check_bundled_notices(resources: Path, modules: set[str]) -> None:
    notice = resources / "NOTICE"
    contents = notice.read_text(encoding="utf-8") if notice.is_file() else ""
    for distribution in LICENSE_DISTRIBUTIONS:
        module = distribution.replace("-", "_")
        if not any(name == module or name.startswith(f"{module}.") for name in modules):
            continue
        try:
            data = wheel_license_data(distribution)
        except PackageNotFoundError as exc:
            raise ValueError(f"{distribution} original LICENSE requires the build environment") from exc
        for license_data in data:
            _check_license(resources, license_data, distribution)
        if module not in contents:
            raise ValueError(f"{distribution} packaged NOTICE is missing its attribution")
    _check_license(resources, cpython_license_data(), "CPython")
    if "CPython" not in contents:
        raise ValueError("CPython packaged NOTICE is missing its attribution")


def _telegram_resource(name: str) -> bool:
    for part in name.replace("\\", "/").lower().split("/"):
        if part in {"telegram", "telegram.py", "telegram.pyc", "telegram.pyo"}:
            return True
        if part.startswith(("python_telegram_bot-", "python-telegram-bot-", "telegram.cpython-", "telegram.abi3.")):
            return True
    return False


def _check_invitation_contents(resources: Path, archive: CArchiveReader, modules: set[str]) -> None:
    matches = [f"PYZ/{name}" for name in modules if name == "telegram" or name.startswith("telegram.")]
    for name, entry in archive.toc.items():
        if _telegram_resource(name) or (entry[-1] in {"m", "M"} and name.startswith("telegram.")):
            matches.append(f"CArchive/{name}")
        if entry[-1] == "Z" or Path(name).suffix.lower() in _ZIP_SUFFIXES:
            with ZipFile(BytesIO(archive.extract(name))) as bundle:
                matches.extend(f"CArchive/{name}:{member}" for member in bundle.namelist() if _telegram_resource(member))
    for path in resources.rglob("*"):
        name = path.relative_to(resources).as_posix()
        if _telegram_resource(name):
            matches.append(f"Resources/{name}")
        if path.is_file() and path.suffix.lower() in _ZIP_SUFFIXES:
            with ZipFile(path) as bundle:
                matches.extend(f"Resources/{name}:{entry}" for entry in bundle.namelist() if _telegram_resource(entry))
    if matches:
        examples = ", ".join(sorted(matches)[:4])
        raise ValueError(f"Telegram SDK present in {len(matches)} archive or resource entries ({examples})")


_FORBIDDEN_DEV_PACKAGES = ("playwright", "pytest", "_pytest")


def _check_sidecar_hygiene(resources: Path, modules: set[str]) -> None:
    sidecar = resources / "sidecar"
    internal = sidecar / "_internal"
    for pkg in _FORBIDDEN_DEV_PACKAGES:
        if any(name == pkg or name.startswith(f"{pkg}.") for name in modules):
            raise ValueError(f"Forbidden dev/browser package bundled in PYZ: {pkg}")
        if (internal / pkg).exists():
            raise ValueError(f"Forbidden dev/browser directory bundled in sidecar: _internal/{pkg}")
    node_bins = sorted(
        path.relative_to(sidecar).as_posix()
        for path in sidecar.rglob("node")
        if path.is_file()
    )
    if len(node_bins) > 1:
        raise ValueError(f"Multiple Node.js binaries bundled in sidecar ({len(node_bins)}): {', '.join(node_bins)}")
    unexpected_nodes = [rel for rel in node_bins if rel != "_internal/kdna-native/bin/node"]
    if unexpected_nodes:
        raise ValueError(f"Unexpected Node.js binary bundled in sidecar: {', '.join(unexpected_nodes)}")


def check_macos_app(app: Path, *, profile: str = "invitation") -> None:
    resources = app / "Contents/Resources"
    archive = CArchiveReader(str(resources / "sidecar/kdna-work-server"))
    modules: set[str] = set()
    for name, entry in archive.toc.items():
        if entry[-1] == "z":
            modules.update(archive.open_embedded_archive(name).toc)
    if not {"coworker.connectors.senders", "httpx"} <= modules:
        raise ValueError("The packaged Python archive or outbound sender is missing")
    _check_sidecar_hygiene(resources, modules)
    if profile == "invitation":
        _check_invitation_contents(resources, archive, modules)
    _check_bundled_notices(resources, modules)
    print(f"macOS {profile} app verified across {len(modules)} Python modules and bundled resources")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("--profile", choices=("full", "invitation"), default="invitation")
    args = parser.parse_args()
    try:
        check_macos_app(args.app, profile=args.profile)
    except (OSError, ValueError, RuntimeError, ArchiveReadError, BadZipFile) as exc:
        code = "KDNA_INVITATION_ARTIFACT_INVALID" if args.profile == "invitation" else "KDNA_MACOS_ARTIFACT_INVALID"
        raise SystemExit(f"{code}: {exc}") from exc
