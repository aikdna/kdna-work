#!/usr/bin/env python3
"""A2 — protocol-evolution migration e2e (kdna_migrate).

Proves the migration tool turns an old-toolchain (0.35-era) .kdna asset into one
that passes the five-gate validation again, gives migration guidance on
validate, and keeps rollback reproducible.

A real 0.35-era asset (laozi-wuwei 0.1.0 from the kdna-assets reference tree) is
used as the authoritative input when present; otherwise one is constructed by
degrading a current-format asset to the old coordinates (format_version ->
kdna_version, judgment-profile-v1, legacy min_loader_version, missing
profile_version), which is exactly the migration's inverse.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kdna-work"))

from coworker.tools import kdna_legacy_container as container  # noqa: E402
from coworker.tools import kdna_legacy_container as validate  # noqa: E402
from coworker.tools.kdna_legacy_container import build_checksums, pack, read_layout  # noqa: E402
from coworker.tools.kdna_migrate import detect, migrate_file  # noqa: E402
from coworker.tools import kdna_core  # noqa: E402

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, cond, detail))


def _legacy_coordinates(manifest: dict) -> dict:
    """Degrade a current manifest back to 0.35-era coordinates."""
    m = dict(manifest)
    if "format_version" in m:
        m["kdna_version"] = "1.0"
        del m["format_version"]
    compat = dict(m.get("compatibility") or {})
    compat["profile"] = "judgment-profile-v1"
    compat["min_loader_version"] = "1.0.0"
    compat.pop("profile_version", None)
    m["compatibility"] = compat
    return m


def build_old_asset(source_bytes: bytes) -> bytes:
    """Construct a 0.35-era container by degrading a current-format one."""
    import copy
    import json

    import cbor2

    layout = container.read_layout(source_bytes)
    manifest = _legacy_coordinates(copy.deepcopy(layout.manifest))
    payload = copy.deepcopy(layout.payload)
    payload["profile"] = "judgment-profile-v1"
    payload.pop("profile_version", None)

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp)
        (src / "mimetype").write_bytes(container.MIMETYPE.encode("utf-8"))
        (src / "kdna.json").write_bytes(
            json.dumps(manifest, indent=2, ensure_ascii=False).encode() + b"\n"
        )
        (src / "payload.kdnab").write_bytes(cbor2.dumps(payload, canonical=True))
        (src / "checksums.json").write_text(
            json.dumps(build_checksums(src)) + "\n", encoding="utf-8"
        )
        with tempfile.NamedTemporaryFile(suffix=".kdna", delete=False) as handle:
            out_path = handle.name
        try:
            pack(str(src), out_path)
            return Path(out_path).read_bytes()
        finally:
            Path(out_path).unlink(missing_ok=True)


def main() -> int:
    # 1. Source: a real 0.35-era asset if present, else construct one.
    old_candidate = (
        ROOT.parent
        / "kdna-assets"
        / "references"
        / "public"
        / "laozi-wuwei"
        / "laozi-wuwei-0.1.0.kdna"
    )
    current_source = ROOT / "e2e-workspace" / "judgment.kdna"

    if old_candidate.is_file():
        old_bytes = old_candidate.read_bytes()
        source_label = f"kdna-assets {old_candidate.name}"
    elif current_source.is_file():
        old_bytes = build_old_asset(current_source.read_bytes())
        source_label = "constructed 0.35-era asset (from judgment.kdna)"
    else:
        print("SKIP: no source asset available", file=sys.stderr)
        return 0

    # Confirm the input really is old-toolchain (fails current validation).
    old_layout = container.read_layout(old_bytes)
    old_validate = validate.run_validate(old_layout)
    check(
        f"source ({source_label}) fails current validation",
        old_validate["overall_valid"] is False,
        f"overall={old_validate['overall_valid']}",
    )
    report = detect(old_bytes)
    check(
        "detect() flags the old asset as migratable",
        report.migratable and len(report.issues) >= 3,
        f"{len(report.issues)} issue(s)",
    )

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        asset = work / "old.kdna"
        asset.write_bytes(old_bytes)
        backup_dir = work / "backups"
        out = work / "migrated.kdna"

        # 2. validate backend gives migration guidance on the old asset.
        v = kdna_core.validate(str(asset))
        vv = v.get("validation", {})
        check(
            "validate backend emits migration hint on old asset",
            vv.get("migratable") is True and vv.get("migration_issues"),
            f"hint={bool(vv.get('migration_hint'))}",
        )

        # 3. Migrate (via the same API the CLI/validate use).
        r = migrate_file(str(asset), out=str(out), backup_dir=str(backup_dir))
        check(
            "migrate_file succeeds",
            r.get("ok") and r.get("validated"),
            f"applied={len(r.get('applied', []))}",
        )

        # 4. Migrated asset passes all five gates.
        migrated_bytes = out.read_bytes()
        m_v = validate.run_validate(container.read_layout(migrated_bytes))
        gates = {
            "format_valid": m_v["format_valid"],
            "schema_valid": m_v["schema_valid"],
            "payload_valid": m_v["payload_valid"],
            "checksums_valid": m_v["checksums_valid"],
            "load_contract_valid": m_v["load_contract_valid"],
        }
        check(
            "migrated asset passes all five gates",
            m_v["overall_valid"] is True,
            f"gates={gates}",
        )
        check(
            "migrated asset has no problems",
            m_v["problems"] == [],
            f"{m_v['problems'][:2]}",
        )

        # 5. Identity preserved (same asset_id/version after migration).
        m_manifest = container.read_layout(migrated_bytes).manifest
        check(
            "migrated asset preserves asset_id + version",
            m_manifest.get("asset_id") == old_layout.manifest.get("asset_id")
            and m_manifest.get("version") == old_layout.manifest.get("version"),
            f"{m_manifest.get('asset_id')}@{m_manifest.get('version')}",
        )
        check(
            "migrated asset uses current coordinates",
            m_manifest.get("format_version") == "0.1.0"
            and (m_manifest.get("compatibility") or {}).get("profile")
            == "kdna.payload.judgment",
        )

        # 6. Rollback reproducible: backup bytes == original bytes.
        backup = backup_dir / (asset.name + ".migrated-backup")
        check(
            "backup file written",
            backup.is_file(),
            str(backup),
        )
        check(
            "rollback reproducible (backup == original)",
            backup.read_bytes() == old_bytes,
        )

    failed = [(n, d) for n, ok, d in CHECKS if not ok]
    for name, ok, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
