"""Pytest coverage for Container 0.6.0 agent tools in ``coworker/tools/kdna.py``."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from coworker.tools import kdna as K
from coworker.tools import kdna_native as N


def test_kdna_tools_expose_native_060_surface_without_retired_studio(tmp_path: Path) -> None:
    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}
    assert set(tools) == {
        "kdna_inspect",
        "kdna_validate",
        "kdna_catalog",
        "kdna_read",
        "kdna_exact_selection",
        "kdna_diff",
        "kdna_review",
        "kdna_create",
        "kdna_revise",
        "kdna_pack",
        "kdna_unpack",
    }
    assert "kdna_studio_create" not in tools
    assert "kdna_studio_export" not in tools

    for name in ("kdna_inspect", "kdna_validate", "kdna_catalog", "kdna_read", "kdna_exact_selection", "kdna_diff", "kdna_review"):
        meta = tools[name].__aisuite_tool_metadata__
        assert meta.risk_level == "low" and meta.requires_approval is False
    for name in ("kdna_create", "kdna_revise", "kdna_pack", "kdna_unpack"):
        meta = tools[name].__aisuite_tool_metadata__
        assert meta.risk_level == "medium" and meta.requires_approval is True


def test_kdna_create_enforces_protocol_neutrality_and_workspace_bounds(tmp_path: Path) -> None:
    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}
    sample_judgments = [
        {"id": "j:1", "focus": "Focus", "statement": "Statement", "applies_when": "Scope"}
    ]
    bad_type = tools["kdna_create"](
        asset_id="test-asset",
        title="Test",
        asset_type="soul",
        judgments=sample_judgments,
    )
    assert bad_type["ok"] is False
    assert bad_type["error"] == "KDNA_AUTHORING_ASSET_TYPE_INVALID"

    escape = tools["kdna_create"](
        asset_id="test-asset",
        title="Test",
        judgments=sample_judgments,
        out="../escape.kdna",
    )
    assert escape["ok"] is False
    assert escape["error"] == "KDNA_PATH_OUTSIDE_WORKSPACE"

    nul = tools["kdna_create"](
        asset_id="test-asset",
        title="Test",
        judgments=sample_judgments,
        out="bad\x00.kdna",
    )
    assert nul["ok"] is False
    assert nul["error"] == "KDNA_PATH_INVALID"


@pytest.mark.usefixtures("offline_046_cli")
def test_real_kdna_create_review_diff_end_to_end(tmp_path: Path) -> None:
    assert os.environ.get(N.ENV_CLI_JS)
    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}

    first = tools["kdna_create"](
        asset_id="agent-tool-demo",
        title="Agent Tool Demo",
        summary="End-to-end 0.6.0 creation through kdna_create.",
        version="0.1.0",
        language="en",
        keywords=["engineering", "demo"],
        boundaries="Applies only to test verification.",
        judgments=[
            {
                "id": "demo:check",
                "focus": "Verification gate",
                "statement": "Run targeted tests before claiming completion.",
                "applies_when": "Finishing any code change.",
                "method": "feeling",
            }
        ],
        out="first.kdna",
    )
    assert first["ok"] is True, first
    assert (tmp_path / "first.kdna").is_file()

    second = tools["kdna_create"](
        asset_id="agent-tool-demo",
        title="Agent Tool Demo",
        summary="End-to-end 0.6.0 creation through kdna_create.",
        version="0.2.0",
        language="en",
        keywords=["engineering", "demo"],
        boundaries="Applies only to test verification.",
        judgments=[
            {
                "id": "demo:check",
                "focus": "Verification gate",
                "statement": "Run targeted tests and CI gates before claiming completion.",
                "applies_when": "Finishing any code change.",
                "method": "feeling",
            }
        ],
        out="second.kdna",
    )
    assert second["ok"] is True, second

    review_md = tools["kdna_review"]("first.kdna", format="markdown")
    assert review_md["ok"] is True and "Agent Tool Demo" in review_md["content"], review_md

    diff_res = tools["kdna_diff"]("first.kdna", "second.kdna")
    assert diff_res["ok"] is True and diff_res["diff"]["format"] == "kdna.diff/1", diff_res


def test_kdna_read_schema_and_exact_selection_delegation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """kdna_read exposes canonical single- and multi-asset schema; kdna_exact_selection delegates to it."""
    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}
    schema = tools["kdna_read"].__coworker_schema__
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "kdna_read"
    props = schema["function"]["parameters"]["properties"]
    assert {
        "asset",
        "judgment_ids",
        "section",
        "all",
        "selections",
        "wire_dedup",
        "cache_stable",
        "max_brake_hops",
        "compact",
        "password_env",
    } <= set(props)

    calls: list[tuple[str, dict]] = []

    def fake_read(asset, mode="catalog", **kwargs):
        calls.append((mode, {"asset": asset, **kwargs}))
        if mode == "catalog":
            return {
                "ok": True,
                "asset": {"asset_id": "asset:demo", "asset_version": "1.0.0"},
                "catalog": [{"judgment_id": "j:1"}],
            }
        return {"ok": True, "kind": "compact_view", "loaded_judgment_ids": ["j:1"]}

    monkeypatch.setattr(N, "read", fake_read)
    res_canonical = tools["kdna_read"](asset="demo.kdna", judgment_ids=["j:1"], max_brake_hops=2)
    res_compat = tools["kdna_exact_selection"](asset="demo.kdna", judgment_ids=["j:1"])
    assert res_canonical["ok"] is True and res_compat["ok"] is True

    exact_calls = [payload for mode, payload in calls if mode == "exact_selection"]
    assert len(exact_calls) == 2
    assert exact_calls[0]["cache_stable"] is True
    assert exact_calls[0]["wire_dedup"] is True
    assert exact_calls[0]["max_brake_hops"] == 2
    assert exact_calls[1]["cache_stable"] is True
    assert exact_calls[1]["wire_dedup"] is True
    assert exact_calls[1]["max_brake_hops"] is None
    assert exact_calls[0]["selection"] == exact_calls[1]["selection"]


def test_kdna_read_version_gates_050_cli_flags_and_batch_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI 0.49.2 omits 0.50.0-only flags and falls back cleanly on selections[]; CLI 0.50.0 forwards all flags."""
    import json
    from test_kdna_native_adapter import _channel, _envelope, _fake_install, _write_contract_binding

    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}

    # --- 1) Currently vendored 0.49.2 CLI: zero 0.50.0-only flags emitted ---
    _, cli_src_49, scenario_49 = _fake_install(
        tmp_path / "v49",
        monkeypatch,
        cli_version="0.49.2",
        core_version="0.39.2",
        read_version="0.15.2",
    )
    scenario_49({"read": _channel("read_envelope", _envelope()), "read_exit": 0})
    r49_section = tools["kdna_read"](
        asset="a.kdna",
        section="sec-1",
        cache_stable=True,
        wire_dedup=True,
        max_brake_hops=1,
    )
    assert r49_section["ok"] is True, r49_section
    argv_49 = json.loads((cli_src_49 / "argv.json").read_text(encoding="utf-8"))
    assert "--section" in argv_49 and "sec-1" in argv_49
    for flag in ("--cache-stable", "--wire-dedup", "--max-brake-hops", "--batch-json"):
        assert flag not in argv_49

    # Multi-asset selections on 0.49.2 gracefully executes single-asset reads without --batch-json.
    r49_batch = tools["kdna_read"](
        selections=[
            {"asset": "a.kdna", "section": "sec-1"},
            {"asset": "b.kdna", "section": "sec-2"},
        ]
    )
    assert r49_batch["ok"] is True, r49_batch
    assert r49_batch["kind"] == "multi_selection"
    assert r49_batch["asset_count"] == 2
    argv_49_last = json.loads((cli_src_49 / "argv.json").read_text(encoding="utf-8"))
    assert "--batch-json" not in argv_49_last

    # --- 2) CLI 0.50.0 / Core 0.39.3 / Read 0.16.0: forwards 0.50.0 flags & --batch-json ---
    cli_js_50, cli_src_50, scenario_50 = _fake_install(
        tmp_path / "v50",
        monkeypatch,
        cli_version="0.50.0",
        core_version="0.39.3",
        read_version="0.16.0",
    )
    _write_contract_binding(
        cli_js_50.parent.parent,
        cli_version="0.50.0",
        core_version="0.39.3",
        read_version="0.16.0",
    )
    scenario_50({"read": _channel("read_envelope", _envelope()), "read_exit": 0})
    r50_section = tools["kdna_read"](
        asset="a.kdna",
        section="sec-1",
        cache_stable=True,
        wire_dedup=True,
        max_brake_hops=2,
    )
    assert r50_section["ok"] is True, r50_section
    argv_50 = json.loads((cli_src_50 / "argv.json").read_text(encoding="utf-8"))
    assert "--cache-stable" in argv_50
    assert "--wire-dedup" in argv_50
    assert "--max-brake-hops" in argv_50 and argv_50[argv_50.index("--max-brake-hops") + 1] == "2"

    # Single-asset kdna.read.wire/2 projection (emitted by CLI 0.50.0 --wire-dedup).
    scenario_50(
        {
            "read": {
                "wire": "kdna.read.wire/2",
                "status": "ready",
                "asset_id": "asset:a",
                "asset_version": "1.0.0",
                "artifact_digest": "sha256:aaa",
                "trust_badge": {"integrity": "verified"},
                "judgments": [{"id": "j:1", "claim": "test"}],
                "loaded_judgment_ids": ["j:1"],
                "truncated": False,
                "omitted_fields": [],
            },
            "read_exit": 0,
        }
    )
    r50_wire = tools["kdna_read"](
        asset="a.kdna",
        section="sec-1",
        cache_stable=True,
        wire_dedup=True,
        max_brake_hops=2,
    )
    assert r50_wire["ok"] is True, r50_wire
    assert r50_wire["kind"] == "compact_view"
    assert r50_wire["wire"] == "kdna.read.wire/2"
    assert r50_wire["loaded_judgment_ids"] == ["j:1"]
    assert r50_wire["asset"] == {"asset_id": "asset:a", "asset_version": "1.0.0"}

    # Multi-asset batch on 0.50.0 passes positional asset files + `--batch-json -` + stdin JSON object.
    a_file = tmp_path / "a.kdna"
    b_file = tmp_path / "b.kdna"
    a_file.write_bytes(b"fake-kdna-a")
    b_file.write_bytes(b"fake-kdna-b")
    scenario_50(
        {
            "read": {
                "multi_asset": "kdna.read.multi-selection/1",
                "wire": "kdna.read.wire/2",
                "status": "ready",
                "asset_count": 2,
                "assets": [
                    {"asset_id": "asset:a", "loaded_judgment_ids": ["j:1"]},
                    {"asset_id": "asset:b", "loaded_judgment_ids": ["j:2"]},
                ],
                "truncated": False,
                "omitted_fields": [],
            },
            "read_exit": 0,
        }
    )
    r50_batch = tools["kdna_read"](
        selections=[
            {"asset": "a.kdna", "judgment_ids": ["j:1"]},
            {"asset": "b.kdna", "section": "sec-2"},
        ],
        max_brake_hops=1,
    )
    assert r50_batch["ok"] is True, r50_batch
    assert r50_batch["kind"] == "multi_selection"
    assert r50_batch["wire"] == "kdna.read.wire/2"
    assert r50_batch["asset_count"] == 2
    argv_50_batch = json.loads((cli_src_50 / "argv.json").read_text(encoding="utf-8"))
    assert str(a_file.resolve()) in argv_50_batch
    assert str(b_file.resolve()) in argv_50_batch
    assert "--batch-json" in argv_50_batch and argv_50_batch[argv_50_batch.index("--batch-json") + 1] == "-"
    assert "--cache-stable" in argv_50_batch
    assert "--wire-dedup" in argv_50_batch
    assert "--max-brake-hops" in argv_50_batch
    parsed_stdin = json.loads((cli_src_50 / "stdin.txt").read_text(encoding="utf-8"))
    assert isinstance(parsed_stdin, dict) and isinstance(parsed_stdin["selections"], list)
    assert len(parsed_stdin["selections"]) == 2
    assert parsed_stdin["selections"][0]["judgment_ids"] == ["j:1"]
    assert parsed_stdin["selections"][0]["artifact_digest"].startswith("sha256:")
    assert "asset" not in parsed_stdin["selections"][0]
    assert parsed_stdin["selections"][1]["section"] == "sec-2"
    assert parsed_stdin["selections"][1]["artifact_digest"].startswith("sha256:")
    assert parsed_stdin["selections"][0]["artifact_digest"] != parsed_stdin["selections"][1]["artifact_digest"]

    # Non-wire-dedup multi_asset payload (carries BOTH `multi_asset` and `compact`) still projects as multi_selection!
    scenario_50(
        {
            "read": {
                "multi_asset": "kdna.read.multi-selection/1",
                "compact": "kdna.read.compact/1",
                "status": "ready",
                "asset_count": 2,
                "assets": [{"asset_id": "asset:a"}, {"asset_id": "asset:b"}],
            },
            "read_exit": 0,
        }
    )
    r50_batch_nodedup = tools["kdna_read"](
        selections=[
            {"asset": "a.kdna", "judgment_ids": ["j:1"]},
            {"asset": "b.kdna", "section": "sec-2"},
        ],
        wire_dedup=False,
    )
    assert r50_batch_nodedup["ok"] is True, r50_batch_nodedup
    assert r50_batch_nodedup["kind"] == "multi_selection"
    assert r50_batch_nodedup["compact"] == "kdna.read.compact/1"


def test_kdna_catalog_and_overview_forward_cache_stable_on_050_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-12: kdna_catalog (catalog + overview views) and kdna_native.overview() forward
    --cache-stable on CLI >= 0.50.0 while omitting it cleanly on CLI 0.49.2."""
    import json
    from test_kdna_native_adapter import _channel, _envelope, _fake_install

    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}

    # 0.49.2: neither catalog nor overview emits --cache-stable
    _, cli_src_49, scenario_49 = _fake_install(
        tmp_path / "cat49",
        monkeypatch,
        cli_version="0.49.2",
        core_version="0.39.2",
        read_version="0.15.2",
    )
    scenario_49({"read": _channel("read_envelope", _envelope(status="catalog_only")), "read_exit": 0})
    assert tools["kdna_catalog"]("a.kdna")["ok"] is True
    assert "--cache-stable" not in json.loads((cli_src_49 / "argv.json").read_text(encoding="utf-8"))
    scenario_49({"read": {"overview": "kdna.read.overview/1.0.0", "status": "ready"}, "read_exit": 0})
    assert tools["kdna_catalog"]("a.kdna", view="overview")["ok"] is True
    assert "--cache-stable" not in json.loads((cli_src_49 / "argv.json").read_text(encoding="utf-8"))

    # 0.50.0: both catalog and overview emit --cache-stable by default
    _, cli_src_50, scenario_50 = _fake_install(
        tmp_path / "cat50",
        monkeypatch,
        cli_version="0.50.0",
        core_version="0.39.3",
        read_version="0.16.0",
    )
    scenario_50({"read": _channel("read_envelope", _envelope(status="catalog_only")), "read_exit": 0})
    assert tools["kdna_catalog"]("a.kdna")["ok"] is True
    argv_cat_50 = json.loads((cli_src_50 / "argv.json").read_text(encoding="utf-8"))
    assert "--cache-stable" in argv_cat_50

    scenario_50({"read": {"overview": "kdna.read.overview/1.0.0", "status": "ready"}, "read_exit": 0})
    assert tools["kdna_catalog"]("a.kdna", view="overview")["ok"] is True
    argv_ov_50 = json.loads((cli_src_50 / "argv.json").read_text(encoding="utf-8"))
    assert "--mode" in argv_ov_50 and "overview" in argv_ov_50
    assert "--cache-stable" in argv_ov_50


def test_kdna_read_all_measures_payload_once_without_double_counting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-12: kdna_read(all=True) measures res['payload'] once instead of double-counting
    projected keys + res['payload'] against the 32 KiB ceiling."""
    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}

    # ~20 KiB payload duplicated across projected `judgments` and `payload` (~40 KiB combined)
    # MUST succeed because actual payload is under 32,768 bytes!
    medium_body = "x" * 20_000
    medium_payload = {
        "compact": "kdna.read.compact/1",
        "status": "ready",
        "judgments": [{"id": "j:1", "statement": medium_body}],
    }

    def fake_read_medium(asset, mode="catalog", **kwargs):
        if mode == "catalog":
            return {
                "ok": True,
                "asset": {"asset_id": "asset:demo", "asset_version": "1.0.0"},
                "catalog": [{"judgment_id": "j:1"}],
            }
        return {
            "ok": True,
            "kind": "compact_view",
            "judgments": medium_payload["judgments"],
            "payload": medium_payload,
        }

    monkeypatch.setattr(N, "read", fake_read_medium)
    res_ok = tools["kdna_read"](asset="demo.kdna", all=True)
    assert res_ok["ok"] is True, res_ok

    # Actual payload > 32,768 bytes MUST still reject with KDNA_READ_ALL_TOO_LARGE.
    oversized_payload = {
        "compact": "kdna.read.compact/1",
        "status": "ready",
        "judgments": [{"id": "j:1", "statement": "y" * 34_000}],
    }

    def fake_read_oversized(asset, mode="catalog", **kwargs):
        if mode == "catalog":
            return {
                "ok": True,
                "asset": {"asset_id": "asset:demo", "asset_version": "1.0.0"},
                "catalog": [{"judgment_id": "j:1"}],
            }
        return {
            "ok": True,
            "kind": "compact_view",
            "judgments": oversized_payload["judgments"],
            "payload": oversized_payload,
        }

    monkeypatch.setattr(N, "read", fake_read_oversized)
    res_big = tools["kdna_read"](asset="demo.kdna", all=True)
    assert res_big["ok"] is False
    assert res_big["error"] == "KDNA_READ_ALL_TOO_LARGE"
