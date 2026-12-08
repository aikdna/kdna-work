"""Pytest wrapper ensuring all 3 anti-cheat creation benchmark layers pass cleanly."""

from __future__ import annotations

from pathlib import Path
import pytest

from bench.kdna_creation_benchmark.run_layer1_deterministic import run_layer1
from bench.kdna_creation_benchmark.run_layer2_blind_eval import (
    run_layer2_offline_smoke,
    validate_live_model_config,
)
from bench.kdna_creation_benchmark.run_layer3_interview_discipline import run_layer3
from coworker.tools import kdna_native as _native

PINNED_CLI_JS = (
    Path(__file__).resolve().parents[1]
    / "packaging"
    / "native-runtime"
    / "node_modules"
    / "@aikdna"
    / "kdna-cli"
    / "src"
    / "cli.js"
)


@pytest.fixture(autouse=True)
def _bind_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    if PINNED_CLI_JS.is_file():
        monkeypatch.setenv(_native.ENV_CLI_JS, str(PINNED_CLI_JS))


def test_creation_benchmark_layer1_deterministic_protocol_and_antibloat():
    assert _native.status().get("ok") is True
    report = run_layer1()
    assert report["ok"] is True, report
    assert report["passed_count"] == report["total_count"]
    assert report["total_count"] >= 6


def test_creation_benchmark_layer2_offline_smoke_zero_oracle_leak_and_live_gate():
    assert _native.status().get("ok") is True
    report = run_layer2_offline_smoke()
    assert report["ok"] is True, report
    assert report["execution_mode"] == "offline_smoke"
    assert report["live_llm_scores_measured"] is False
    checks = report["checks"]
    assert checks["negative_tamper_rejected"] is True
    assert checks["all_no_oracle_leak_ok"] is True
    assert checks["all_abstention_ok"] is True
    assert checks["all_blind_bundle_zero_label_leak"] is True
    assert checks["c3_hit_brakes_exceeds_c2"] is True

    # Live mode refuses same-family models or same-family judge loudly
    ok_same, msg_same = validate_live_model_config(
        ["openai:gpt-4.1-mini", "openai:gpt-4.1"], "anthropic:claude-sonnet-4-5"
    )
    assert ok_same is False and "NON_HETEROGENEOUS_MODELS" in msg_same

    ok_judge, msg_judge = validate_live_model_config(
        ["openai:gpt-4.1-mini", "anthropic:claude-sonnet-4-5"], "openai:gpt-4.1"
    )
    assert ok_judge is False and "NON_HETEROGENEOUS_JUDGE" in msg_judge


def test_creation_benchmark_layer3_cross_domain_interview_discipline():
    report = run_layer3()
    assert report["ok"] is True, report
    assert report["domains_tested"] >= 4
    m = report["metrics"]
    assert m["reply_zh_p95"] <= 60
    assert m["reply_zh_max"] <= 60
    assert m["max_questions_per_turn"] <= 1
    assert m["forced_ab_cards"] == 0
    assert m["redundant_double_confirmations"] == 0
    assert m["forbidden_metaphors"] == 0
