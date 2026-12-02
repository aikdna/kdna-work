"""Legacy pre-0.6.0 JSON pack retirement tests.

Verifies that all 101 legacy pre-0.6.0 JSON files under ``coworker/data/packs``
and ``coworker/data/library`` have been deleted and that ``kdna_packs`` stays
clean and non-crashing for any legacy caller without invoking legacy compilers.
"""

from __future__ import annotations

from coworker.tools import kdna_packs


def test_legacy_pack_and_library_json_files_are_deleted():
    packs_dir = kdna_packs.packs_dir()
    library_dir = kdna_packs.library_dir()
    packs_jsons = list(packs_dir.glob("*.json")) if packs_dir.is_dir() else []
    library_jsons = list(library_dir.glob("*.json")) if library_dir.is_dir() else []
    assert packs_jsons == []
    assert library_jsons == []


def test_list_packs_returns_empty_list():
    assert kdna_packs.list_packs() == []


def test_load_pack_returns_none_for_retired_names():
    for name in ("code-review", "content-review", "weekly-report", "work-priority", "kdna:pack:code-review"):
        assert kdna_packs.load_pack(name) is None


def test_build_pack_asset_returns_clean_deprecation_status(tmp_path):
    res = kdna_packs.build_pack_asset(
        {"pack": {"asset_id": "kdna:pack:weekly-report"}, "asset": {"axioms": ["legacy"]}},
        str(tmp_path / "weekly-report.kdna"),
    )
    assert res["ok"] is False
    assert res["code"] == kdna_packs.RETIRED_CODE
    assert res["deprecated"] is True
    assert not (tmp_path / "weekly-report.kdna").exists()


def test_scenario_sha256_still_hashes_deterministically():
    a = kdna_packs.scenario_sha256({"scenario": {"b": 2, "a": 1}})
    b = kdna_packs.scenario_sha256({"scenario": {"a": 1, "b": 2}})
    assert a == b
    assert len(a) == 64
