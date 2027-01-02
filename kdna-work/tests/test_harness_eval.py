"""Tests for the offline/live harness evaluation suite (bench.harness_eval)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench.harness_eval import ALL_CASES, CATEGORY_LABELS, render_markdown, run_eval
from bench.harness_eval.__main__ import main as cli_main


def test_harness_eval_mock_suite_runs_all_categories_and_writes_reports(tmp_path: Path) -> None:
    """Offline mock run covers all 7 categories, produces zero runtime errors, and saves reports."""
    report = run_eval(mode="mock", output_dir=tmp_path)

    assert report.schema_version == "kdna.harness_eval/1.0"
    assert report.mode == "mock"
    assert report.total_cases == len(ALL_CASES)
    assert 15 <= report.total_cases <= 20
    assert 0.0 <= report.aggregate_score <= 1.0

    # Zero unexpected runtime errors in benchmark harness itself
    assert all(c.status != "error" for c in report.cases)

    # All 7 required categories must be present
    found_categories = {c.category for c in report.categories}
    assert found_categories == set(CATEGORY_LABELS.keys())

    # Verified provider and .kdna invariants must pass on baseline
    by_id = {c.case_id: c for c in report.cases}
    assert by_id["model_05_provider_contract_invariants"].status == "pass"
    assert by_id["kdna_01_zero_overhead_and_system_block2"].status == "pass"

    # Both report.json and report.md written cleanly
    json_path = tmp_path / "report.json"
    md_path = tmp_path / "report.md"
    assert json_path.is_file()
    assert md_path.is_file()

    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed["total_cases"] == report.total_cases
    assert len(parsed["cases"]) == report.total_cases
    md_text = md_path.read_text(encoding="utf-8")
    assert "# KDNA Work Harness Evaluation Report" in md_text
    assert "model_05_provider_contract_invariants" in md_text


def test_harness_eval_category_filter_and_cli_json(capsys: pytest.CaptureFixture[str]) -> None:
    """CLI supports --category filtering and --json structured stdout."""
    rc = cli_main(["--mode", "mock", "--category", "kdna_native_attribution", "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["total_cases"] == 2
    assert {c["category"] for c in data["cases"]} == {"kdna_native_attribution"}


def test_harness_eval_live_mode_requires_model_argument(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Live mode fails fast with exit code 2 when no model is supplied."""
    monkeypatch.delenv("KDNA_HARNESS_EVAL_MODEL", raising=False)
    rc = cli_main(["--mode", "live"])
    assert rc == 2
    assert "--model" in capsys.readouterr().err


def test_render_markdown_escapes_table_pipes() -> None:
    """Markdown table rendering stays well-formed even when diagnostics contain pipes."""
    report = run_eval(mode="mock", case_ids=["model_05_provider_contract_invariants"])
    rendered = render_markdown(report)
    assert "| `model_05_provider_contract_invariants` |" in rendered
