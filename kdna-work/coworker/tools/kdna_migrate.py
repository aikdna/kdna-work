#!/usr/bin/env python3
"""kdna_migrate — protocol-evolution migration tool (A2).

Detects and one-click migrates OLD-TOOLCHAIN (0.35-era) .kdna assets to the
current KDNA container format, so they pass the five-gate validation again
instead of failing silently.

Migration surface (authoritative source: the vendored Python Core's validate
rules — field aliases from validate.REMOVED_ALIASES, the manifest schema's
`compatibility` coordinate, and the payload-profile `profile`/`profile_version`
contract):

  manifest:
    kdna_version / kdna_spec / spec_version  -> format_version (0.1.0)
    compatibility.min_loader_version (1.0.0)  -> current loader coordinate
    compatibility.profile (judgment-profile-v1) -> kdna.payload.judgment
    compatibility.profile_version             -> 0.1.0 (added when missing)
    authoring.conformance.kdna_version        -> format_version
  payload:
    profile (judgment-profile-v1)             -> kdna.payload.judgment
    profile_version                           -> 0.1.0 (added when missing)
  checksums.json: recomputed against the transformed entries.

Migration is NON-destructive by default: the original file is copied to a
backup (--backup-dir, or `path.migrated-backup`) before the migrated asset is
written, so rollback is always reproducible (restore the backup byte-for-byte).

This is an APPLICATION-layer tool. It never writes to the protocol repo and
never adds protocol fields — it only upgrades already-declared coordinates to
their current values.

Usage:
    python3 -m coworker.tools.kdna_migrate <asset.kdna> [--out <path>] [--backup-dir <dir>]
    python3 -m coworker.tools.kdna_migrate <asset.kdna> --dry-run     # detect + report only
    python3 -m coworker.tools.kdna_migrate <asset.kdna> --verify-only # is it migratable?
"""

from __future__ import annotations

import copy
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

# The vendored Python Core (importable as `kdna.core`) is the migration's only
# protocol authority (read-only). Like kdna_core.py, this module runs in the
# app process where the SDK is installed editable.
from kdna.core import container  # noqa: E402
from kdna.core.pack import build_checksums  # noqa: E402
from kdna.core.pack import pack as pack_container  # noqa: E402
from kdna.core.validate import REMOVED_ALIASES, run_validate  # noqa: E402

CURRENT_FORMAT_VERSION = "0.1.0"
CURRENT_PROFILE = "kdna.payload.judgment"
CURRENT_PROFILE_VERSION = "0.1.0"
# The loader coordinate current toolchains support (matches the reference assets
# rebuilt by kdna-assets; safe lower bound for the consumer).
CURRENT_LOADER_VERSION = "0.20.0"
# Old compatibility coordinates that predate the current schema.
LEGACY_PROFILES = {"judgment-profile-v1", "judgment-v1", "domain-judgment-v1"}
LEGACY_LOADER_VERSIONS = {"1.0.0", "1.0"}


@dataclass
class MigrationReport:
    migratable: bool
    issues: List[str] = field(default_factory=list)
    applied: List[str] = field(default_factory=list)
    validated: bool = False
    original_digest: Optional[str] = None
    migrated_digest: Optional[str] = None


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #

def _sha256(value: bytes) -> str:
    import hashlib

    return f"sha256:{hashlib.sha256(value).hexdigest()}"


def detect(data: bytes) -> MigrationReport:
    """Analyze a container; return what needs migrating (non-mutating)."""
    layout = container.read_layout(data)
    manifest = layout.manifest
    payload = layout.payload
    issues: List[str] = []

    for old, replacement in REMOVED_ALIASES.items():
        if old in manifest:
            issues.append(
                f"manifest field '{old}' is obsolete; use '{replacement}'"
            )

    compat = manifest.get("compatibility") or {}
    profile = compat.get("profile")
    if profile in LEGACY_PROFILES:
        issues.append(
            f"compatibility.profile '{profile}' is legacy; use '{CURRENT_PROFILE}'"
        )
    if "profile_version" not in compat:
        issues.append(
            "compatibility.profile_version is missing; add '0.1.0'"
        )
    min_loader = compat.get("min_loader_version")
    if min_loader in LEGACY_LOADER_VERSIONS or not min_loader:
        issues.append(
            f"compatibility.min_loader_version '{min_loader}' is too old; set a current coordinate"
        )

    authoring = manifest.get("authoring") or {}
    for old, replacement in REMOVED_ALIASES.items():
        if old in (authoring.get("conformance") or {}):
            issues.append(
                f"authoring.conformance.{old} is obsolete; use '{replacement}'"
            )

    if isinstance(payload, dict):
        payload_profile = payload.get("profile")
        if payload_profile in LEGACY_PROFILES:
            issues.append(
                f"payload.profile '{payload_profile}' is legacy; use '{CURRENT_PROFILE}'"
            )
        if "profile_version" not in payload:
            issues.append("payload.profile_version is missing; add '0.1.0'")

    report = MigrationReport(migratable=len(issues) > 0, issues=issues)
    report.original_digest = _sha256(data)
    return report


# --------------------------------------------------------------------------- #
# Transformation
# --------------------------------------------------------------------------- #

def _transform_manifest(manifest: Dict[str, Any]) -> List[str]:
    applied: List[str] = []
    for old, replacement in REMOVED_ALIASES.items():
        if old in manifest:
            manifest[replacement] = CURRENT_FORMAT_VERSION
            del manifest[old]
            applied.append(f"manifest {old} -> {replacement}")

    compat = manifest.setdefault("compatibility", {})
    if compat.get("profile") in LEGACY_PROFILES or compat.get("profile") is None:
        compat["profile"] = CURRENT_PROFILE
        applied.append("compatibility.profile -> kdna.payload.judgment")
    if "profile_version" not in compat:
        compat["profile_version"] = CURRENT_PROFILE_VERSION
        applied.append("compatibility.profile_version -> 0.1.0")
    if compat.get("min_loader_version") in LEGACY_LOADER_VERSIONS or not compat.get(
        "min_loader_version"
    ):
        compat["min_loader_version"] = CURRENT_LOADER_VERSION
        applied.append(
            f"compatibility.min_loader_version -> {CURRENT_LOADER_VERSION}"
        )

    authoring = manifest.get("authoring") or {}
    conformance = authoring.get("conformance") or {}
    for old, replacement in REMOVED_ALIASES.items():
        if old in conformance:
            conformance[replacement] = CURRENT_FORMAT_VERSION
            del conformance[old]
            applied.append(f"authoring.conformance.{old} -> {replacement}")
    if authoring:
        manifest["authoring"] = authoring

    return applied


def _transform_payload(payload: Dict[str, Any]) -> List[str]:
    applied: List[str] = []
    if payload.get("profile") in LEGACY_PROFILES or payload.get("profile") is None:
        payload["profile"] = CURRENT_PROFILE
        applied.append("payload.profile -> kdna.payload.judgment")
    if "profile_version" not in payload:
        payload["profile_version"] = CURRENT_PROFILE_VERSION
        applied.append("payload.profile_version -> 0.1.0")
    return applied


def migrate(data: bytes) -> MigrationReport:
    """Transform an old-toolchain container to the current format."""
    layout = container.read_layout(data)
    report = detect(data)
    if not report.migratable:
        report.validated = run_validate(layout)["overall_valid"]
        report.migrated_digest = _sha256(data)
        return report

    manifest = copy.deepcopy(layout.manifest)
    payload = copy.deepcopy(layout.payload)

    report.applied.extend(_transform_manifest(manifest))
    if isinstance(payload, dict):
        report.applied.extend(_transform_payload(payload))

    # Re-serialize the transformed entries, then rebuild the container via the
    # SDK's deterministic pack (same byte contract as the authoring toolchain).
    import json

    import cbor2

    manifest_bytes = json.dumps(
        manifest, indent=2, ensure_ascii=False
    ).encode("utf-8") + b"\n"
    payload_bytes = cbor2.dumps(payload, canonical=True)

    # Stage a source dir for the SDK pack (it rebuilds checksums + zip layout).
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp)
        (src / "mimetype").write_bytes(container.MIMETYPE.encode("utf-8"))
        (src / "kdna.json").write_bytes(manifest_bytes)
        (src / "payload.kdnab").write_bytes(payload_bytes)
        (src / "checksums.json").write_text(
            json.dumps(build_checksums(src), indent=2, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        # Carry any extra entries (signature, components, …) verbatim.
        for name in layout.entries:
            if name in {"mimetype", "kdna.json", "payload.kdnab", "checksums.json"}:
                continue
            (src / name).write_bytes(layout.entries[name].data)

        with tempfile.NamedTemporaryFile(suffix=".kdna", delete=False) as handle:
            out_path = handle.name
        try:
            pack_container(str(src), out_path)
            migrated = Path(out_path).read_bytes()
        finally:
            Path(out_path).unlink(missing_ok=True)

    report.migrated_digest = _sha256(migrated)
    report.validated = run_validate(container.read_layout(migrated))["overall_valid"]
    return report


# --------------------------------------------------------------------------- #
# File-level entry points
# --------------------------------------------------------------------------- #

def migrate_file(
    path: str,
    *,
    out: Optional[str] = None,
    backup_dir: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Detect + (optionally) migrate + verify a .kdna file.

    Non-destructive: the original bytes are preserved (backup or left in place)
    so rollback is always reproducible.
    """
    source = Path(path).resolve()
    if not source.is_file():
        return {"ok": False, "error": f"not a file: {path}"}

    data = source.read_bytes()
    report = detect(data)
    if not report.migratable:
        return {
            "ok": True,
            "migratable": False,
            "digest": report.original_digest,
            "validated": run_validate(container.read_layout(data))["overall_valid"],
            "message": "asset is already in the current format",
        }

    if dry_run:
        return {
            "ok": True,
            "migratable": True,
            "issues": report.issues,
            "message": f"dry-run: {len(report.issues)} migration issue(s) detected",
        }

    # Transform and verify in memory before touching the filesystem.
    migrated = migrate(data)
    if not migrated.validated:
        return {
            "ok": False,
            "migratable": True,
            "applied": migrated.applied,
            "error": "migration produced an asset that still fails validation — not written",
        }

    # Backup the original before overwriting (rollback = restore this file).
    backup_target: Optional[Path] = None
    if backup_dir:
        backup_target = Path(backup_dir).resolve() / (source.name + ".migrated-backup")
        backup_target.parent.mkdir(parents=True, exist_ok=True)
    elif out is None:
        backup_target = source.with_name(source.name + ".migrated-backup")
    if backup_target is not None:
        shutil.copy2(source, backup_target)

    migrated_bytes = _migrate_to_bytes(data)

    target = Path(out).resolve() if out else source
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(migrated_bytes)

    return {
        "ok": True,
        "migratable": True,
        "applied": migrated.applied,
        "validated": migrated.validated,
        "original_digest": report.original_digest,
        "migrated_digest": migrated.migrated_digest,
        "output": str(target),
        "backup": str(backup_target) if backup_target else None,
        "rollback": (
            f"restore {backup_target} over {target}"
            if backup_target and str(target) != str(backup_target)
            else None
        ),
    }


def _migrate_to_bytes(data: bytes) -> bytes:
    """Return the migrated container bytes (shared by migrate_file)."""
    layout = container.read_layout(data)
    manifest = copy.deepcopy(layout.manifest)
    payload = copy.deepcopy(layout.payload)
    _transform_manifest(manifest)
    if isinstance(payload, dict):
        _transform_payload(payload)

    import json

    import cbor2

    manifest_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode(
        "utf-8"
    ) + b"\n"
    payload_bytes = cbor2.dumps(payload, canonical=True)

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp)
        (src / "mimetype").write_bytes(container.MIMETYPE.encode("utf-8"))
        (src / "kdna.json").write_bytes(manifest_bytes)
        (src / "payload.kdnab").write_bytes(payload_bytes)
        (src / "checksums.json").write_text(
            json.dumps(build_checksums(src), indent=2, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        for name in layout.entries:
            if name in {"mimetype", "kdna.json", "payload.kdnab", "checksums.json"}:
                continue
            (src / name).write_bytes(layout.entries[name].data)

        with tempfile.NamedTemporaryFile(suffix=".kdna", delete=False) as handle:
            out_path = handle.name
        try:
            pack_container(str(src), out_path)
            return Path(out_path).read_bytes()
        finally:
            Path(out_path).unlink(missing_ok=True)
