"""W-7 T3-pre — kdna diff mechanism (feedback-driven new asset versions).

Covers: ``create(..., derived_from=...)`` stamping the parent version pointer
onto ``manifest.lineage.derived_from`` (type stays "original"), the
``bump_version`` minor/patch helper, and two negative gates — the vendored
schema must reject ``lineage.type="derived"`` (proving the enum is closed and
this package never touches it), and ``bump_version`` must refuse garbage
instead of silently coercing.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from coworker.tools import kdna_core


def _make_asset(
    tmp_path: Path,
    asset_id: str,
    *,
    title: str = "T",
    version: str = "0.1.0",
    derived_from: str | None = None,
) -> str:
    out = tmp_path / f"src-{asset_id.replace(':', '.')}.kdna"
    res = kdna_core.create(
        asset_id=asset_id,
        title=title,
        version=version,
        axioms=[{"one_sentence": "公理", "full_statement": "公理的完整陈述。"}],
        highest_question="问题?",
        boundaries=["不做范围外的事"],
        derived_from=derived_from,
        out=str(out),
    )
    assert res.get("ok"), res
    return res["path"]


def _five_gates(res: dict) -> dict:
    """Pull the run_validate gate booleans out of a create() result."""
    return res["validation"]["validation"]


def test_create_derived_from_stamps_parent_pointer_and_passes_five_gates(tmp_path):
    parent = "mp4:visual_judgment@0.1.0"
    res = kdna_core.create(
        asset_id="mp4:visual_judgment",
        title="视觉判断 v2",
        version="0.2.0",
        axioms=[{"one_sentence": "公理", "full_statement": "公理的完整陈述。"}],
        highest_question="问题?",
        boundaries=["不做范围外的事"],
        derived_from=parent,
        out=str(tmp_path / "v2.kdna"),
    )
    assert res["ok"] is True, res
    gates = _five_gates(res)
    assert gates["overall_valid"] is True, gates
    for gate in (
        "format_valid",
        "schema_valid",
        "payload_valid",
        "checksums_valid",
        "load_contract_valid",
    ):
        assert gates[gate] is True, (gate, gates)

    path = res["path"]
    assert Path(path).is_file()

    view = kdna_core.lineage(path)
    assert view["ok"] is True, view
    assert view["lineage"]["type"] == "original"
    assert view["lineage"]["derived_from"] == parent
    assert view["lineage"]["fork_of"] is None


def test_create_without_derived_from_keeps_none(tmp_path):
    # backward compatibility: the default path must still stamp derived_from=None
    path = _make_asset(tmp_path, "kdna:t:no-parent")
    view = kdna_core.lineage(path)
    assert view["ok"] is True
    assert view["lineage"]["type"] == "original"
    assert view["lineage"]["derived_from"] is None


def test_bump_version_minor_and_patch():
    assert kdna_core.bump_version("0.1.0", "minor") == "0.2.0"
    assert kdna_core.bump_version("0.1.0", "patch") == "0.1.1"
    assert kdna_core.bump_version("0.2.3", "patch") == "0.2.4"


def test_bump_version_rejects_invalid_kind():
    for bad in ("major", "micro", "", "minor ", "MINOR"):
        with pytest.raises(ValueError):
            kdna_core.bump_version("0.1.0", bad)


def test_bump_version_rejects_invalid_version():
    for bad in ("0.1", "0.1.0.1", "a.b.c", "0.1.x", "0.1.0-beta", "", "1..0"):
        with pytest.raises(ValueError):
            kdna_core.bump_version(bad, "patch")


def test_vendored_schema_rejects_lineage_type_derived(tmp_path):
    """Prove the protocol enum is closed: ``type="derived"`` fails the schema
    gate, so the only sanctioned route is ``derived_from`` + ``type="original"``.
    We do NOT touch vendor — we feed a hand-built manifest to vendor's
    ``run_validate`` and assert it is rejected."""
    from coworker.tools import kdna_legacy_container as container
    from coworker.tools.kdna_legacy_container import run_validate

    path = _make_asset(tmp_path, "kdna:t:derived-probe")
    layout = container.read_layout_file(path)

    bad_manifest = dict(layout.manifest)
    bad_manifest["lineage"] = {
        "type": "derived",
        "fork_of": None,
        "derived_from": "kdna:t:derived-probe@0.1.0",
    }
    bad_layout = dataclasses.replace(layout, manifest=bad_manifest)

    result = run_validate(bad_layout)
    assert result["schema_valid"] is False, result
    assert result["overall_valid"] is False
    assert any("derived" in p for p in result["problems"]), result["problems"]
