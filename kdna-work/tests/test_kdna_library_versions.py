"""F2a — version-aware library operations.

The library coordinate is (asset_id, version). Multi-version operations must
name the version; the library never guesses and never applies a destructive
action to every version. Single-version old calls keep working.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from coworker.tools.kdna_library import KdnaLibrary


def _entry(version: str, priority: int, lifecycle: str = "user") -> dict[str, Any]:
    return {
        "asset_id": "asset:test",
        "version": version,
        "title": f"Test {version}",
        "summary": "",
        "domain": "",
        "language": "",
        "license": "",
        "keywords": [],
        "file": f"assets/asset.test@{version}.kdna",
        "size_bytes": 6,
        "sha256": "sha256:00",
        "state": "enabled",
        "source": "test",
        "added_at": "2026-01-01T00:00:00+00:00",
        "priority": priority,
        "lifecycle": lifecycle,
        "provenance": {},
        "usage": {"last_used": None, "use_count": 0},
        "soul": False,
        "protected": False,
        "requires_decryption": False,
    }


def _seed(
    tmp_path: Path,
    versions: tuple[str, ...] = ("1.0.0", "1.1.0"),
    lifecycles: Optional[dict[str, str]] = None,
) -> tuple[KdnaLibrary, Path]:
    library = KdnaLibrary(tmp_path)
    (tmp_path / "assets").mkdir(parents=True, exist_ok=True)
    entries = []
    for index, version in enumerate(versions):
        entry = _entry(version, index, (lifecycles or {}).get(version, "user"))
        (tmp_path / entry["file"]).write_bytes(f"asset-{version}".encode())
        entries.append(entry)
    (tmp_path / "library.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "updated_at": "2026-01-01T00:00:00+00:00",
                "assets": entries,
            }
        ),
        encoding="utf-8",
    )
    return library, tmp_path


def _entries(library: KdnaLibrary) -> dict[str, dict[str, Any]]:
    return {entry["version"]: entry for entry in library.assets()}


def test_multi_version_operations_require_version(tmp_path):
    library, root = _seed(tmp_path)
    calls = [
        lambda: library.uninstall("asset:test"),
        lambda: library.set_state("asset:test", "disabled"),
        lambda: library.set_lifecycle("asset:test", "one-shot"),
        lambda: library.touch_usage("asset:test"),
        lambda: library.clean("asset:test"),
        lambda: library.restore("asset:test"),
    ]
    for call in calls:
        result = call()
        assert result["ok"] is False
        assert result["code"] == "KDNA_LIBRARY_VERSION_REQUIRED"
        assert set(result["versions"]) == {"1.0.0", "1.1.0"}

    entries = _entries(library)
    assert set(entries) == {"1.0.0", "1.1.0"}
    assert entries["1.0.0"]["state"] == "enabled"
    assert entries["1.1.0"]["state"] == "enabled"
    assert (root / "assets/asset.test@1.0.0.kdna").is_file()
    assert (root / "assets/asset.test@1.1.0.kdna").is_file()


def test_version_specific_uninstall_only_target(tmp_path):
    library, root = _seed(tmp_path)
    removed = library.uninstall("asset:test", "1.0.0")
    assert removed["ok"] is True
    assert removed["removed"]["version"] == "1.0.0"

    entries = _entries(library)
    assert set(entries) == {"1.1.0"}
    assert not (root / "assets/asset.test@1.0.0.kdna").exists()
    assert (root / "assets/asset.test@1.1.0.kdna").is_file()
    assert entries["1.1.0"]["state"] == "enabled"


def test_version_specific_state_lifecycle_and_usage(tmp_path):
    library, _ = _seed(tmp_path)
    assert library.set_state("asset:test", "disabled", "1.0.0")["ok"] is True
    assert library.touch_usage("asset:test", "1.1.0")["ok"] is True
    assert (
        library.set_lifecycle("asset:test", "one-shot", version="1.0.0")["ok"]
        is True
    )

    entries = _entries(library)
    assert entries["1.0.0"]["state"] == "disabled"
    assert entries["1.1.0"]["state"] == "enabled"
    assert entries["1.0.0"]["lifecycle"] == "one-shot"
    assert entries["1.1.0"]["lifecycle"] == "user"
    assert entries["1.0.0"]["usage"]["use_count"] == 0
    assert entries["1.1.0"]["usage"]["use_count"] == 1


def test_version_specific_clean_and_restore_only_target(tmp_path):
    library, root = _seed(
        tmp_path, lifecycles={"1.0.0": "one-shot", "1.1.0": "user"}
    )
    cleaned = library.clean("asset:test", version="1.0.0")
    assert cleaned["ok"] is True, cleaned
    assert not (root / "assets/asset.test@1.0.0.kdna").exists()
    assert (root / ".trash/asset.test@1.0.0.kdna").is_file()
    assert (root / "assets/asset.test@1.1.0.kdna").is_file()
    assert _entries(library)["1.0.0"]["state"] == "cleaned"
    assert _entries(library)["1.1.0"]["state"] == "enabled"

    restored = library.restore("asset:test", version="1.0.0")
    assert restored["ok"] is True, restored
    assert (root / "assets/asset.test@1.0.0.kdna").is_file()
    assert not (root / ".trash/asset.test@1.0.0.kdna").exists()
    assert _entries(library)["1.0.0"]["state"] == "enabled"
    assert _entries(library)["1.1.0"]["state"] == "enabled"


def test_single_version_old_calls_still_work(tmp_path):
    library, root = _seed(tmp_path, versions=("1.0.0",), lifecycles={"1.0.0": "one-shot"})
    assert library.set_state("asset:test", "disabled")["ok"] is True
    assert library.touch_usage("asset:test")["ok"] is True
    assert library.clean("asset:test")["ok"] is True
    assert (root / ".trash/asset.test@1.0.0.kdna").is_file()
    assert library.restore("asset:test")["ok"] is True
    assert library.set_lifecycle("asset:test", "high-frequency")["ok"] is True
    removed = library.uninstall("asset:test")
    assert removed["ok"] is True
    assert library.assets() == []
    assert not (root / "assets/asset.test@1.0.0.kdna").exists()


def test_unknown_version_is_rejected_without_side_effects(tmp_path):
    library, root = _seed(tmp_path)
    result = library.uninstall("asset:test", "9.9.9")
    assert result["ok"] is False
    assert result["code"] == "KDNA_LIBRARY_VERSION_NOT_FOUND"
    assert set(_entries(library)) == {"1.0.0", "1.1.0"}
    assert (root / "assets/asset.test@1.0.0.kdna").is_file()
    assert (root / "assets/asset.test@1.1.0.kdna").is_file()
