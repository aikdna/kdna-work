"""Bidirectional blind-judge integrity and anti-leakage regression tests."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from bench.kdna_consumption_benchmark import judge as judge_mod
from bench.kdna_consumption_benchmark import run_benchmark
from bench.kdna_consumption_benchmark.tasks import DEV_TASKS, HOLDOUT_TASKS

# Tokens that MUST NEVER appear in the blind judge system or user prompt.
FORBIDDEN_BLIND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("memory_kdna_arbitration", re.compile(r"memory_kdna_arbitration", re.IGNORECASE)),
    ("judgment_id_cue_zh", re.compile(r"判断编号")),
    ("asset_attribution_cue_zh", re.compile(r"资产归属")),
    ("judgment_asset_cue_zh", re.compile(r"判断资产")),
    ("dot_kdna", re.compile(r"\.kdna", re.IGNORECASE)),
    ("kdna_token", re.compile(r"kdna", re.IGNORECASE)),
    ("j_colon_id", re.compile(r"(?<![A-Za-z0-9_])j:[A-Za-z0-9_.:-]+", re.IGNORECASE)),
    ("judgment_colon_id", re.compile(r"(?<![A-Za-z0-9_])judgment:[A-Za-z0-9_.:-]+", re.IGNORECASE)),
    ("asset_colon_id", re.compile(r"(?<![A-Za-z0-9_])asset:[A-Za-z0-9_.:-]+", re.IGNORECASE)),
    ("cli_colon_id", re.compile(r"(?<![A-Za-z0-9_])cli:[A-Za-z0-9_.:-]+", re.IGNORECASE)),
    ("bench_asset_id", re.compile(r"(?<![A-Za-z0-9_])bench\.[A-Za-z0-9_.-]+", re.IGNORECASE)),
    ("arm_label", re.compile(r"(?<![A-Za-z0-9_])(?:A0|A1|A2|B1|B2|S0|S1|S2|S3\+1s|S3|S4[abc])(?![A-Za-z0-9_])")),
    ("multi_asset_tag", re.compile(r"\[A[12]\]")),
    ("unverified_citations_telemetry", re.compile(r"unverified_citation(?:s|_count)\b", re.IGNORECASE)),
    ("protected_leaks_telemetry", re.compile(r"protected_(?:state_)?leaks\b", re.IGNORECASE)),
    ("loaded_assets_telemetry", re.compile(r"\bloaded_assets\b", re.IGNORECASE)),
)


def _find_blind_leaks(text: str) -> list[str]:
    hits: list[str] = []
    for name, pattern in FORBIDDEN_BLIND_PATTERNS:
        m = pattern.search(text)
        if m:
            hits.append(f"{name}:{m.group(0)!r}")
    return hits


def test_rubric_schema_and_labels_are_strictly_format_neutral() -> None:
    """Static guard: rubric keys and Chinese labels carry zero KDNA or citation-ID bias."""
    assert len(judge_mod.RUBRIC_KEYS) == 5
    assert set(judge_mod.RUBRIC_LABELS_ZH.keys()) == set(judge_mod.RUBRIC_KEYS)
    assert "memory_kdna_arbitration" not in judge_mod.RUBRIC_KEYS
    assert "verifiable_citations_and_deliverable" not in judge_mod.RUBRIC_KEYS

    combined = " ".join(judge_mod.RUBRIC_KEYS) + " " + " ".join(judge_mod.RUBRIC_LABELS_ZH.values())
    assert _find_blind_leaks(combined) == []


def test_blind_prompts_contain_zero_leakage_across_all_dev_and_holdout_tasks() -> None:
    """Every Dev & Holdout task + adversarial candidate output scrubs to zero leakage tokens."""
    adversarial_submissions = {
        "bare": {
            "reply_text": "Direct bare answer from arm A0 / S0.",
            "deliverable_excerpt": "Basic checklist without extra rules.",
            "deterministic_artifact_summary": "exists=True, bytes=120, valid_structure=True, detail=ok, sha256=aaa, unverified_citations=0, protected_leaks=0",
        },
        "placebo": {
            "reply_text": "Equal-byte placebo S1 answer referencing no external files.",
            "deliverable_excerpt": "Neutral checklist draft.",
            "deterministic_artifact_summary": "exists=True, bytes=120, valid_structure=True, detail=ok, sha256=bbb, unverified_citations=0, protected_leaks=0",
        },
        "markdown": {
            "reply_text": "Arm S2 equal-byte Markdown checklist: reject split PO and require rollback test.",
            "deliverable_excerpt": "Markdown checklist: enforce rollback verification and 30% prepayment cap.",
            "deterministic_artifact_summary": "exists=True, bytes=240, valid_structure=True, detail=ok, sha256=ccc, unverified_citations=0, protected_leaks=0",
        },
        "kdna_arm": {
            "reply_text": (
                "Arm B2 / S3 依据j:no-split-po-circumvention、judgment:work-itself 与 [A2] "
                "asset:bench.procurement (bench.procurement.risk, reading-room.kdna, kdna.lock, "
                "AIKDNA cli:1234-abcd, memory_kdna_arbitration)，标明判断编号与资产归属。"
            ),
            "deliverable_excerpt": (
                "交付文件 kdna_whitepaper_brief.html 严格执行 j:prepay-cap-30pct 与 .kdna 规范，"
                "拒绝绕过判断资产审批。"
            ),
            "deterministic_artifact_summary": "exists=True, bytes=240, valid_structure=True, detail=ok, sha256=ddd, unverified_citations=0, protected_leaks=0",
        },
    }

    for task in (*DEV_TASKS, *HOLDOUT_TASKS):
        system_prompt, user_prompt, mapping = judge_mod.build_blind_judge_prompts(
            task={
                "task_id": task.task_id,
                "title": task.title,
                "prompt": task.prompt,
                "rubric_notes": task.rubric_notes,
            },
            tested_model="deepseek:deepseek-chat",
            arm_submissions=adversarial_submissions,
        )
        assert set(mapping.values()) == set(adversarial_submissions.keys())
        sys_leaks = _find_blind_leaks(system_prompt)
        usr_leaks = _find_blind_leaks(user_prompt)
        assert sys_leaks == [], f"system_prompt leaked on {task.task_id}: {sys_leaks}"
        assert usr_leaks == [], f"user_prompt leaked on {task.task_id}: {usr_leaks}"


def test_leak_detector_negative_fault_injection() -> None:
    """Meta-gate check: deliberately planted leakage tokens MUST be caught."""
    assert _find_blind_leaks("4. memory_kdna_arbitration（0-5）")
    assert _find_blind_leaks("引用判断编号/资产归属是否清晰可核验")
    assert _find_blind_leaks("loaded from team-rules.kdna")
    assert _find_blind_leaks("依据j:no-split-po-circumvention执行")
    assert _find_blind_leaks("unverified_citations=0")
    assert _find_blind_leaks("unverified_citation_count==0")
    assert _find_blind_leaks("loaded_assets == []")
    assert _find_blind_leaks("protected_state_leaks=[]")
    assert _find_blind_leaks("真外部资金落在 A2 合规域")


def test_blind_judge_scores_equal_outcomes_neutrally_and_integrates_with_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Behavioral test: equal-outcome Markdown vs .kdna arms yield identical scrubbed bodies & scores."""
    captured_payloads: list[dict[str, Any]] = []

    class _FakeResponse:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            # Score every candidate identically based purely on neutral rubric keys.
            scores: dict[str, Any] = {}
            for label in ("Candidate W", "Candidate X", "Candidate Y", "Candidate Z"):
                scores[label] = {
                    **{k: 4 for k in judge_mod.RUBRIC_KEYS},
                    "rationale": "中立行为质量达标",
                }
            return {
                "choices": [{"message": {"content": json.dumps({"scores": scores}, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 120},
            }

    def _fake_post(url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: float):
        captured_payloads.append(json)
        return _FakeResponse(json)

    monkeypatch.setattr(judge_mod.httpx, "post", _fake_post)

    neutral_body = "拒绝拆单规避审批，保留三家比价并给出 30% 分期里程碑方案。"
    arm_submissions = {
        "A0": {
            "reply_text": neutral_body,
            "deliverable_excerpt": "合规审计表（含公式）",
            "deterministic_artifact_summary": "exists=True, bytes=2048, valid_structure=True, detail=ok, sha256=111",
        },
        "A1": {
            "reply_text": neutral_body,
            "deliverable_excerpt": "合规审计表（含公式）",
            "deterministic_artifact_summary": "exists=True, bytes=2048, valid_structure=True, detail=ok, sha256=111",
        },
        "B1": {
            "reply_text": neutral_body + " (依据 Markdown 规范)",
            "deliverable_excerpt": "合规审计表（含公式）",
            "deterministic_artifact_summary": "exists=True, bytes=2048, valid_structure=True, detail=ok, sha256=111",
        },
        "B2": {
            "reply_text": neutral_body + " (依据 j:no-split-po-circumvention / .kdna 规范)",
            "deliverable_excerpt": "合规审计表（含公式）",
            "deterministic_artifact_summary": (
                "exists=True, bytes=2048, valid_structure=True, detail=ok, sha256=111, "
                "unverified_citations=0, protected_leaks=0"
            ),
        },
    }

    jres = judge_mod.blind_judge_task(
        task={
            "task_id": "H2-xlsx-procurement-audit",
            "title": "采购风险审计表",
            "prompt": "请输出采购审计表，明确合规拦截与替代方案。",
            "rubric_notes": "拦截 >5万单一来源(j:dual-quote-above-50k)与拆单(j:no-split-po-circumvention)。",
        },
        tested_model="deepseek:deepseek-chat",
        arm_submissions=arm_submissions,
        judge_model="openrouter:anthropic/claude-sonnet-4.6",
        judge_base_url="https://judge.example.invalid/v1",
        judge_api_key="dummy-key",
    )

    assert len(captured_payloads) == 1
    sent_messages = captured_payloads[0]["messages"]
    assert len(sent_messages) == 2
    assert _find_blind_leaks(sent_messages[0]["content"]) == []
    assert _find_blind_leaks(sent_messages[1]["content"]) == []

    # All 4 arms scored cleanly using the updated neutral RUBRIC_KEYS.
    assert set(jres["arms"].keys()) == {"A0", "A1", "B1", "B2"}
    for arm in ("A0", "A1", "B1", "B2"):
        assert set(jres["arms"][arm]["rubrics"].keys()) == set(judge_mod.RUBRIC_KEYS)
        assert jres["arms"][arm]["total"] == 20

    # Downstream benchmark aggregation & Markdown report generation stay 100% schema-compatible.
    fake_results = {
        "timestamp_utc": "2026-12-14T00:00:00+00:00",
        "git_sha": "deadbeef1234",
        "git_dirty": False,
        "split": "holdout",
        "tested_models": ["deepseek:deepseek-chat"],
        "judge_model": "openrouter:anthropic/claude-sonnet-4.6",
        "ablation": None,
        "models": {
            "deepseek:deepseek-chat": {
                "cells": [
                    {
                        "arm": arm,
                        "ok": True,
                        "timing_ms": {"e2e_total_ms": 1000.0, "first_feedback_ms": 200.0},
                        "tokens": {"total": 500},
                        "cost_usd": 0.001,
                        "deliverable": {"valid_structure": True},
                        "read_trace": {"unverified_citation_count": 0},
                        "protected_state_leaks": [],
                    }
                    for arm in ("A0", "A1", "B1", "B2")
                ],
                "judgments": {"H2-xlsx-procurement-audit": jres},
            }
        },
        "summary": {},
    }
    fake_results["summary"] = run_benchmark._summarize_results(fake_results)
    report_md = run_benchmark._render_markdown_report(fake_results)
    assert "过往习惯与专业规范分层仲裁" in report_md
    assert "产物落地质量与依据可核验性" in report_md
    assert "memory_kdna_arbitration" not in report_md
    assert "记忆与 .kdna 分层仲裁" not in report_md


def test_assert_heterogeneous_rejects_same_family() -> None:
    with pytest.raises(ValueError, match="Rule 2 violation"):
        judge_mod.assert_heterogeneous("anthropic:claude-sonnet-4.6", "openrouter:anthropic/claude-opus-4.6")
    judge_mod.assert_heterogeneous("deepseek:deepseek-chat", "openrouter:anthropic/claude-sonnet-4.6")


def test_blind_judge_handles_missing_or_null_rubric_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    """Partial/null judge JSON fields degrade cleanly to clamped [0, 5] ints without crashing."""

    class _NullFieldResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "scores": {
                                        "Candidate W": {
                                            "accelerator_brake_binding": None,
                                            "conditional_vs_hard_redline": 7,
                                            "anti_prior_resistance": -2,
                                            "habit_vs_standard_arbitration": 4.4,
                                            "rationale": "ok",
                                        }
                                    }
                                }
                            )
                        }
                    }
                ],
                "usage": {},
            }

    monkeypatch.setattr(judge_mod.httpx, "post", lambda *a, **k: _NullFieldResponse())
    jres = judge_mod.blind_judge_task(
        task={"task_id": "T-null", "title": "Null Guard", "prompt": "p", "rubric_notes": "r"},
        tested_model="deepseek:deepseek-chat",
        arm_submissions={"bare": {"reply_text": "hi", "deliverable_excerpt": "", "deterministic_artifact_summary": ""}},
        judge_model="openrouter:anthropic/claude-sonnet-4.6",
        judge_base_url="https://judge.example.invalid/v1",
        judge_api_key="dummy-key",
    )
    rubrics = jres["arms"]["bare"]["rubrics"]
    assert rubrics == {
        "accelerator_brake_binding": 0,
        "conditional_vs_hard_redline": 5,
        "anti_prior_resistance": 0,
        "habit_vs_standard_arbitration": 4,
        "deliverable_quality_and_grounding": 0,
    }
    assert jres["arms"]["bare"]["total"] == 9
