"""F1 — native-first library install/read tests.

These tests exercise the exact CLI 0.43.2 path and therefore require
``COWORKER_KDNA_CLI_JS`` plus ``KDNA_NATIVE_EXAMPLE_DIR`` (the directory that
holds ``team-update-1.0.0.kdna``/``1.1.0.kdna``). They write only to pytest's
temporary library root, never to the user's ``~/kdna-library``.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from coworker.tools import kdna_library as library_module
from coworker.tools import kdna_native
from coworker.tools.kdna_library import KdnaLibrary

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
EXAMPLE_DIR = os.environ.get("KDNA_NATIVE_EXAMPLE_DIR")
pytestmark = pytest.mark.skipif(
    not (REAL_CLI and EXAMPLE_DIR),
    reason="native library tests require COWORKER_KDNA_CLI_JS + KDNA_NATIVE_EXAMPLE_DIR",
)


def _asset(version: str) -> Path:
    return Path(EXAMPLE_DIR) / f"team-update-{version}.kdna"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_native_install_and_read(tmp_path):
    source = _asset("1.1.0")
    before = _sha(source)
    library = KdnaLibrary(tmp_path)

    installed = library.install(str(source), validator="auto")
    assert installed["ok"] is True, installed
    entry = installed["entry"]
    assert entry["asset_id"] == "asset:team-update-format"
    assert entry["version"] == "1.1.0"
    assert entry["asset_sha256"] == "sha256:" + before
    assert entry["tuple"]["read"] == "kdna.read/0.7.0-candidate"
    assert entry["snapshot_id"].startswith("section-snapshot:")
    assert entry["read_status"] == "catalog_only"
    assert entry["read_channel"] == "read_envelope"
    assert (tmp_path / entry["file"]).is_file()
    assert _sha(source) == before

    catalog = library.native_read("asset:team-update-format", "1.1.0", "catalog")
    assert catalog["ok"] is True, catalog
    assert catalog["channel"] == "read_envelope"
    assert catalog["status"] == "catalog_only"
    assert catalog["asset_sha256"] == "sha256:" + before
    assert [row["judgment_id"] for row in catalog["catalog"]] == [
        "update:order",
        "update:evidence",
        "update:rationale",
    ]

    exact = library.native_read(
        "asset:team-update-format",
        "1.1.0",
        "exact_selection",
        selection={
            "asset_id": "asset:team-update-format",
            "asset_version": "1.1.0",
            "judgment_ids": ["update:order"],
        },
    )
    assert exact["ok"] is True, exact
    assert exact["selection"]["judgment_ids"] == ["update:order"]
    assert exact["expansion_handles"]


def test_auto_prefers_native_and_legacy_still_works(tmp_path):
    library = KdnaLibrary(tmp_path)

    native = library.install(str(_asset("1.0.0")), validator="auto")
    assert native["ok"] is True, native
    forced_legacy = library.install(str(_asset("1.0.0")), validator="legacy")
    assert forced_legacy["ok"] is False
    assert "legacy" in forced_legacy["probe"]

    # Build a synthetic legacy 0.1.0 .kdna fixture (bundled 0.1.0 judgment.kdna was retired in favor of 0.6.0 Whitepaper).
    from coworker.tools.kdna import create as legacy_create
    sample = tmp_path / "legacy-sample.kdna"
    legacy_built = legacy_create(
        output_path=str(sample),
        title="Legacy Fixture",
        asset_id="kdna:test:legacy-sample",
        version="0.1.0",
        highest_question="Keep legacy compatibility?",
        axioms=["Preserve backward compatibility for existing legacy files."],
    )
    assert legacy_built.get("ok") is True, legacy_built
    assert sample.is_file()
    old_auto = library.install(str(sample), validator="auto")
    assert old_auto["ok"] is True, old_auto
    old_legacy = library.install(str(sample), validator="legacy")
    assert old_legacy["ok"] is True, old_legacy
    assert old_legacy.get("already_present") is True


def test_same_version_different_bytes_rejected(tmp_path):
    library = KdnaLibrary(tmp_path)
    first = library.install(str(_asset("1.0.0")), validator="auto")
    assert first["ok"] is True, first
    original_sha = first["entry"]["asset_sha256"]

    author = Path(kdna_native.resolve_cli()["cli_dir"]) / "examples" / "team-update" / "author.json"
    authored = json.loads(author.read_text(encoding="utf-8"))
    authored["manifest"]["title"] = authored["manifest"]["title"] + " (variant)"
    variant_json = tmp_path / "author-variant.json"
    variant_json.write_text(json.dumps(authored, ensure_ascii=False), encoding="utf-8")
    variant_asset = tmp_path / "variant.kdna"
    created = kdna_native.create(str(variant_json), str(variant_asset))
    assert created["ok"] is True, created
    assert _sha(variant_asset) != original_sha.split(":", 1)[1]

    collision = library.install(str(variant_asset), validator="auto")
    assert collision["ok"] is False
    assert "version collision" in collision["error"]
    assert library.assets()[0]["asset_sha256"] == original_sha


def test_native_read_updates_entry_status(tmp_path, monkeypatch):
    library = KdnaLibrary(tmp_path)
    installed = library.install(str(_asset("1.1.0")), validator="auto")
    assert installed["ok"] is True, installed

    # Force the pre-read state so the transition is explicit in the test.
    index_path = tmp_path / "library.json"
    data = json.loads(index_path.read_text(encoding="utf-8"))
    data["assets"][0]["read_status"] = "not_read"
    data["assets"][0]["snapshot_id"] = None
    data["assets"][0]["tuple"] = None
    index_path.write_text(json.dumps(data), encoding="utf-8")
    assert library.assets()[0]["read_status"] == "not_read"

    catalog = library.native_read("asset:team-update-format", "1.1.0", "catalog")
    assert catalog["ok"] is True, catalog
    assert library.assets()[0]["read_status"] == "catalog_only"

    exact = library.native_read(
        "asset:team-update-format",
        "1.1.0",
        "exact_selection",
        selection={
            "asset_id": "asset:team-update-format",
            "asset_version": "1.1.0",
            "judgment_ids": ["update:order"],
        },
    )
    assert exact["ok"] is True, exact
    assert exact["read_recorded"] is True

    entry = library.assets()[0]
    assert entry["read_status"] == "ready"
    assert entry["snapshot_id"] == exact["snapshot_id"]
    assert entry["read_channel"] == "read_envelope"
    assert entry["tuple"]["read"] == "kdna.read/0.7.0-candidate"
    assert entry["read_budget"] == exact["budget"]
    assert entry["read_diagnostics"] == exact["diagnostics"]

    # A later catalog read records the latest action without downgrading ready.
    catalog_again = library.native_read("asset:team-update-format", "1.1.0", "catalog")
    assert catalog_again["ok"] is True, catalog_again
    entry = library.assets()[0]
    assert entry["read_status"] == "ready"
    assert entry["snapshot_id"] == exact["snapshot_id"]
    assert entry["last_read_status"] == "catalog_only"
    assert entry["last_snapshot_id"] == catalog_again["snapshot_id"]
    assert entry["last_read_at"]

    # A failed read writes nothing.
    before = dict(entry)
    monkeypatch.setattr(
        library_module._native,
        "read",
        lambda *args, **kwargs: {"ok": False, "error": "KDNA_CLI_UNAVAILABLE"},
    )
    failed = library.native_read("asset:team-update-format", "1.1.0", "catalog")
    assert failed["ok"] is False
    assert failed["read_recorded"] is False
    after = library.assets()[0]
    assert after["read_status"] == "ready"
    assert after["snapshot_id"] == before["snapshot_id"]
    assert after["last_read_status"] == before["last_read_status"]
    assert after["last_snapshot_id"] == before["last_snapshot_id"]


def test_install_two_versions_keeps_both(tmp_path):
    library = KdnaLibrary(tmp_path)
    first = library.install(str(_asset("1.0.0")), validator="auto")
    second = library.install(str(_asset("1.1.0")), validator="auto")
    assert first["ok"] is True, first
    assert second["ok"] is True, second

    entries = {(e["asset_id"], e["version"]): e for e in library.assets()}
    assert set(entries) == {
        ("asset:team-update-format", "1.0.0"),
        ("asset:team-update-format", "1.1.0"),
    }
    assert entries[("asset:team-update-format", "1.0.0")]["asset_sha256"] == (
        "sha256:1482397a3b27ebd6164b3568f2dd2de445ca399c4695771e12177b49affde47b"
    )
    assert entries[("asset:team-update-format", "1.1.0")]["asset_sha256"] == (
        "sha256:5f72c09990a2b0dfd2a61c57faf24e82d00f2ba11245c0ab76ad94fae5dc72bf"
    )
    assert all((tmp_path / entry["file"]).is_file() for entry in entries.values())

    read_10 = library.native_read("asset:team-update-format", "1.0.0", "catalog")
    read_11 = library.native_read("asset:team-update-format", "1.1.0", "catalog")
    assert read_10["ok"] is True, read_10
    assert read_11["ok"] is True, read_11
    assert read_10["asset_sha256"] == entries[("asset:team-update-format", "1.0.0")]["asset_sha256"]
    assert read_11["asset_sha256"] == entries[("asset:team-update-format", "1.1.0")]["asset_sha256"]
    assert read_10["asset_sha256"] != read_11["asset_sha256"]

    rebuilt = library.reindex()
    assert rebuilt["ok"] is True, rebuilt
    assert rebuilt["rebuilt"] == 2
    assert len(library.assets()) == 2


def test_reindex_preserves_native_entry(tmp_path):
    library = KdnaLibrary(tmp_path)
    installed = library.install(str(_asset("1.1.0")), validator="auto")
    assert installed["ok"] is True, installed
    entry = installed["entry"]

    rebuilt = library.reindex()
    assert rebuilt["ok"] is True, rebuilt
    assert rebuilt["rebuilt"] == 1
    assets = library.assets()
    assert len(assets) == 1
    assert assets[0]["asset_id"] == entry["asset_id"]
    assert assets[0]["version"] == entry["version"]
    assert assets[0]["asset_sha256"] == entry["asset_sha256"]
    assert assets[0]["snapshot_id"] == entry["snapshot_id"]
    assert assets[0]["read_status"] == entry["read_status"]
