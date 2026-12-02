"""B3 — official vertical judgment pack service tests.

Covers discovery (list/load), the five-gate build from the JSON source-of-truth,
and the authoring invariants that make a pack a PACK (not a demo): private
judgment content + a J-Bench acceptance scenario + scripted mock arms.
"""

from __future__ import annotations

from pathlib import Path

from coworker.tools import kdna_packs

EXPECTED = {
    "code-review": "kdna:pack:code-review",
    "content-review": "kdna:pack:content-review",
    "weekly-report": "kdna:pack:weekly-report",
    "defect-triage": "kdna:pack:defect-triage",
    "email-triage": "kdna:pack:email-triage",
    "work-priority": "kdna:pack:work-priority",
}


def test_list_packs_returns_all_six():
    packs = kdna_packs.list_packs()
    by_name = {p["name"]: p for p in packs}
    assert set(by_name) == set(EXPECTED)
    for name, asset_id in EXPECTED.items():
        assert by_name[name]["asset_id"] == asset_id
        assert by_name[name]["vertical"]  # every pack names its vertical
        assert by_name[name]["description"]  # and carries a description


def test_load_pack_by_name_and_asset_id():
    by_name = kdna_packs.load_pack("code-review")
    by_id = kdna_packs.load_pack("kdna:pack:code-review")
    assert by_name is not None and by_id is not None
    assert by_name["pack"]["asset_id"] == by_id["pack"]["asset_id"]
    assert kdna_packs.load_pack("does-not-exist") is None


def test_every_pack_definition_is_well_formed():
    """Authoring invariants: a pack must carry private judgment content + a
    J-Bench acceptance scenario + both scripted mock arms."""
    for name in EXPECTED:
        pack = kdna_packs.load_pack(name)
        assert pack is not None, name
        asset = pack["asset"]
        # private judgment content: axioms with one_sentence + full_statement,
        # boundaries, and a value order
        assert asset.get("axioms"), f"{name}: no axioms"
        for ax in asset["axioms"]:
            assert ax.get("one_sentence"), f"{name}: axiom missing one_sentence"
        assert asset.get("boundaries"), f"{name}: no boundaries"
        assert asset.get("highest_question"), f"{name}: no highest_question"
        # acceptance scenario with deterministic checkers
        scen = pack["scenario"]
        assert scen.get("task", {}).get("prompt"), f"{name}: no task prompt"
        assert scen.get("checkers"), f"{name}: no checkers"
        # both mock arms present (CI-safe prior-asymmetry proof)
        assert pack["mock"].get("with_kdna"), f"{name}: no with_kdna mock"
        assert pack["mock"].get("without_kdna"), f"{name}: no without_kdna mock"


def test_build_pack_asset_produces_a_valid_kdna(tmp_path):
    pack = kdna_packs.load_pack("weekly-report")
    out = str(tmp_path / "weekly-report.kdna")
    res = kdna_packs.build_pack_asset(pack, out)
    assert res.get("ok"), res
    assert Path(out).is_file()
    # the built container carries the pack's identity through the five-gate pipeline
    from coworker.tools import kdna_core

    inspected = kdna_core.inspect(out)
    manifest = (inspected.get("layout") or {}).get("manifest") or {}
    assert manifest.get("asset_id") == "kdna:pack:weekly-report"
    assert manifest.get("title") == pack["asset"]["title"]


def test_build_pack_asset_refuses_pack_without_asset_id():
    res = kdna_packs.build_pack_asset({"pack": {}, "asset": {}}, "/tmp/x.kdna")
    assert not res["ok"]
