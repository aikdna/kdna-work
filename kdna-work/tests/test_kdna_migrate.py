"""A2 — kdna_migrate unit tests (protocol-evolution migration tool).

Covers detect / migrate / migrate_file on old-toolchain (0.35-era) assets:
  - detection of removed aliases, legacy compatibility coordinates, missing
    profile_version;
  - migration that produces a five-gate-valid container while preserving
    identity (asset_id/version) and the payload's judgment content;
  - non-destructive rollback (original bytes preserved);
  - version coexistence via --out + explicit upgrade.
"""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path

import pytest

from coworker.tools import kdna_legacy_container as container
from coworker.tools import kdna_legacy_container as validate
from coworker.tools.kdna_legacy_container import build_checksums
from coworker.tools.kdna_legacy_container import pack as pack_container

from coworker.tools.kdna_migrate import (
    _migrate_to_bytes,
    detect,
    migrate,
    migrate_file,
)
from coworker.tools import kdna_core

# A real current-format asset bundled with the repo.
SAMPLE = Path(__file__).resolve().parents[2] / "e2e-workspace" / "judgment.kdna"


def _legacy_manifest(manifest: dict) -> dict:
    m = copy.deepcopy(manifest)
    if "format_version" in m:
        m["kdna_version"] = "1.0"
        del m["format_version"]
    compat = dict(m.get("compatibility") or {})
    compat["profile"] = "judgment-profile-v1"
    compat["min_loader_version"] = "1.0.0"
    compat.pop("profile_version", None)
    m["compatibility"] = compat
    if m.get("authoring", {}).get("conformance"):
        conf = dict(m["authoring"]["conformance"])
        if "format_version" in conf:
            conf["kdna_version"] = "1.0"
            del conf["format_version"]
        m["authoring"]["conformance"] = conf
    return m


@pytest.fixture
def old_asset(tmp_path: Path) -> Path:
    import cbor2

    data = SAMPLE.read_bytes()
    layout = container.read_layout(data)
    manifest = _legacy_manifest(layout.manifest)
    payload = copy.deepcopy(layout.payload)
    payload["profile"] = "judgment-profile-v1"
    payload.pop("profile_version", None)

    src = tmp_path / "src"
    src.mkdir()
    (src / "mimetype").write_bytes(container.MIMETYPE.encode("utf-8"))
    (src / "kdna.json").write_bytes(
        json.dumps(manifest, indent=2, ensure_ascii=False).encode() + b"\n"
    )
    (src / "payload.kdnab").write_bytes(cbor2.dumps(payload, canonical=True))
    (src / "checksums.json").write_text(
        json.dumps(build_checksums(src)) + "\n", encoding="utf-8"
    )

    old = tmp_path / "old.kdna"
    pack_container(str(src), str(old))
    return old


def test_detect_flags_old_asset(old_asset: Path) -> None:
    report = detect(old_asset.read_bytes())
    assert report.migratable is True
    text = "\n".join(report.issues)
    assert "kdna_version" in text
    assert "judgment-profile-v1" in text
    assert "profile_version" in text
    assert "min_loader_version" in text


def test_detect_clean_on_current_asset() -> None:
    report = detect(SAMPLE.read_bytes())
    assert report.migratable is False
    assert report.issues == []


def test_migrate_passes_five_gates_and_preserves_identity(old_asset: Path) -> None:
    data = old_asset.read_bytes()
    orig_manifest = container.read_layout(data).manifest

    report = migrate(data)
    assert report.validated is True, report.applied
    assert report.migrated_digest is not None
    assert report.original_digest != report.migrated_digest

    # Re-read from a freshly repacked byte string to prove the round-trip.
    migrated = _migrate_to_bytes(data)
    layout = container.read_layout(migrated)
    v = validate.run_validate(layout)
    assert v["overall_valid"] is True, v["problems"]
    assert layout.manifest.get("asset_id") == orig_manifest.get("asset_id")
    assert layout.manifest.get("version") == orig_manifest.get("version")
    assert layout.manifest.get("format_version") == "0.1.0"
    assert (layout.manifest.get("compatibility") or {}).get("profile") == "kdna.payload.judgment"


def test_migrate_preserves_payload_content(old_asset: Path) -> None:
    data = old_asset.read_bytes()
    orig = container.read_layout(data).payload
    migrated = _migrate_to_bytes(data)
    new_payload = container.read_layout(migrated).payload
    # Judgment content must survive (core body unchanged; only coordinates moved).
    assert new_payload.get("profile") == "kdna.payload.judgment"
    assert new_payload.get("profile_version") == "0.1.0"
    assert new_payload.get("core") == orig.get("core")
    assert new_payload.get("scenarios") == orig.get("scenarios")


def test_migrate_file_rollback_and_version_coexistence(old_asset: Path, tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    out = tmp_path / "upgraded.kdna"
    original = old_asset.read_bytes()

    r = migrate_file(str(old_asset), out=str(out), backup_dir=str(backup_dir))
    assert r["ok"] is True
    assert r["validated"] is True
    assert r["output"] == str(out)

    # Version coexistence: original untouched, upgrade written to a new path.
    assert old_asset.read_bytes() == original
    assert out.is_file()

    # Rollback reproducible: backup == original bytes.
    backup = backup_dir / (old_asset.name + ".migrated-backup")
    assert backup.is_file()
    assert backup.read_bytes() == original
    assert r["rollback"] is not None


def test_validate_backend_migration_hint(old_asset: Path) -> None:
    result = kdna_core.validate(str(old_asset))
    v = result["validation"]
    assert v["overall_valid"] is False
    assert v["migratable"] is True
    assert v["migration_issues"]
    assert "kdna_migrate" in v["migration_hint"]
