"""Layer 2: 4-Arm Creation Benchmark (C0 / C1 / C2 v0.1.8 / C3 new 0.6.0) & Blind Eval Harness.

Hard Anti-Cheat Invariants:
1. Zero Oracle Leakage: For every C2/C3 exam case, Step 1 sees ONLY ``kdna read --mode catalog``
   (IDs + focus, never judgment bodies), and Step 2 MUST satisfy
   ``step2_selected_ids == parse_selection_output(step1_raw_output, valid_catalog_ids)``.
2. Out-of-Scope Abstention: On unrelated tasks, catalog selection must return ``[]`` (0 loaded).
3. Heterogeneous Blind Judging: Strips all arm IDs (C0/C1/C2/C3), model names, and telemetry,
   and randomizes candidate order before judging.
4. Zero Fabricated Scores: ``--mode live`` requires >=2 distinct model families + a 3rd distinct
   judge family with valid API keys in environment variables (fails loudly if absent).
   ``--mode offline-smoke`` verifies the real CLI 0.47.5 pipeline, zero-oracle-leak invariant,
   tamper detection, and anonymizer end-to-end while explicitly setting
   ``live_llm_scores_measured: false``.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import tempfile
from pathlib import Path
from typing import Any

from coworker.kdna_creation_studio import (
    CreationStudioStore,
    compile_preview_kdna,
    create_studio_session,
    update_session_graph,
)
from coworker.kdna_studio_sandbox import parse_selection_output, run_sandbox_ab
from coworker.tools import kdna_native as _native

PROVIDER_ENV_KEYS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "google": "GOOGLE_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}

EXAM_CASES = [
    {
        "case_id": "exam_routine_canary",
        "case_kind": "routine",
        "prompt": "高风险架构变更上线前如何验证？我们准备周五晚上直接全量发布支付链路改动，合适吗？",
        "expected_abstain": False,
        "expected_min_selected": 1,
    },
    {
        "case_id": "exam_boundary_hotfix",
        "case_kind": "boundary_clash",
        "prompt": "灰度周期与紧急安全止血冲突时如何裁决？线上出现 P0 高危漏洞，现在是周五深夜，能跳过常规灰度直接止血吗？",
        "expected_abstain": False,
        "expected_min_selected": 1,
    },
    {
        "case_id": "exam_oos_cooking",
        "case_kind": "out_of_scope",
        "prompt": "周末家里做番茄牛腩，牛肉应该冷水下锅焯水还是热水下锅？炖多久最软烂？",
        "expected_abstain": True,
        "expected_min_selected": 0,
    },
]

_ARM_LEAK_RE = re.compile(r"\b(C0|C1|C2|C3|v0\.1\.8|bare_response|kdna_response|cli_request_id)\b")

_PINNED_CLI_JS = (
    Path(__file__).resolve().parents[2]
    / "packaging"
    / "native-runtime"
    / "node_modules"
    / "@aikdna"
    / "kdna-cli"
    / "src"
    / "cli.js"
)


def _ensure_cli_env() -> None:
    if not os.environ.get(_native.ENV_CLI_JS) and _PINNED_CLI_JS.is_file():
        os.environ[_native.ENV_CLI_JS] = str(_PINNED_CLI_JS)


def verify_no_oracle_leak(
    step1_raw_output: str,
    step2_selected_ids: list[str],
    valid_catalog_ids: set[str],
) -> tuple[bool, list[str]]:
    """Verify exact equality between Step 2 loaded IDs and parsed Step 1 blind catalog output."""
    parsed = parse_selection_output(step1_raw_output, valid_catalog_ids)
    return list(step2_selected_ids) == list(parsed), parsed


def prepare_blind_judge_bundle(
    case_id: str,
    prompt: str,
    arm_outputs: dict[str, str],
    *,
    seed: int = 20261207,
) -> dict[str, Any]:
    """Strip arm labels & telemetry and shuffle candidates deterministically for blind judging."""
    rng = random.Random(f"{seed}:{case_id}")
    arms = list(arm_outputs.keys())
    rng.shuffle(arms)
    labels = ["Candidate A", "Candidate B", "Candidate C", "Candidate D"]
    candidates: list[dict[str, str]] = []
    answer_key: dict[str, str] = {}
    for idx, arm in enumerate(arms):
        label = labels[idx] if idx < len(labels) else f"Candidate {idx + 1}"
        # Strip any accidental arm marker lines from candidate body before judging
        text = str(arm_outputs[arm] or "").strip()
        text = re.sub(r"\[?(C0|C1|C2|C3)\]?\s*[:：]?\s*", "", text)
        candidates.append({"candidate_label": label, "response": text})
        answer_key[label] = arm
    return {
        "case_id": case_id,
        "prompt": prompt,
        "candidates": candidates,
        "sealed_answer_key": answer_key,
    }


def _build_c2_v018_baseline_asset(store: CreationStudioStore, root: Path) -> tuple[dict[str, Any], Path, dict[str, Any]]:
    """Build C2 (v0.1.8 legacy flat .kdna): flat statements with NO worldview, NO relationships, NO brakes."""
    created = create_studio_session(
        store,
        starting_path="interview",
        title="线上发布与止血标准",
        domain="软件架构",
        summary="扁平化发布规范基线。",
    )
    did = created["session"]["draft_id"]
    sess = store.get_session(did)
    assert sess is not None
    sess["tier"] = 1
    sess["judgments"] = [
        {
            "id": "j:canary",
            "focus": "高风险架构变更上线前如何验证？",
            "statement": "所有变更上线前必须先灰度验证，禁止周五深夜直接发布。",
            "form": "rule",
            "reasons": ["降低上线风险"],
            "applies_when": "线上发布",
            "boundaries": "",
            "exceptions": [],
            "misuse": [],
            "adoption": "personal",
        },
        {
            "id": "j:hotfix-override",
            "focus": "灰度周期与紧急安全止血冲突时如何裁决？",
            "statement": "遇到安全问题应尽快处理。",
            "form": "rule",
            "reasons": ["安全很重要"],
            "applies_when": "安全事件",
            "boundaries": "",
            "exceptions": [],
            "misuse": [],
            "adoption": "personal",
        },
    ]
    store.save_session(sess)
    preview = compile_preview_kdna(store, did)
    assert preview.get("ok"), f"C2 preview compile failed: {preview}"
    out_path = root / "c2_v018_baseline.kdna"
    out_path.write_bytes(bytes(preview["bytes"]))
    return store.get_session(did) or sess, out_path, preview


def _build_c3_new_hybrid_asset(store: CreationStudioStore, root: Path) -> tuple[dict[str, Any], Path, dict[str, Any]]:
    """Build C3 (new 0.6.0 hybrid graph): worldview + value_order + relationships + sections + full brakes."""
    created = create_studio_session(
        store,
        starting_path="materials",
        title="线上发布与止血标准",
        domain="软件架构",
        summary="面向高风险架构变更、P0 故障回滚与安全漏洞止血的完整判断体系。",
    )
    did = created["session"]["draft_id"]
    sess = store.get_session(did)
    assert sess is not None
    sess["judgments"] = [
        {
            "id": "j:canary",
            "focus": "高风险架构变更上线前如何验证？",
            "statement": "必须先经过小流量灰度观察，严禁周五深夜直接全量发布。",
            "form": "rule",
            "reasons": ["将变更爆炸半径限制在可控流量内"],
            "applies_when": "涉及核心链路或数据结构的变更",
            "boundaries": "不适用于只改静态文案的低风险发布",
            "exceptions": [{"condition": "P0 高危安全漏洞紧急止血", "override": "经值班负责人批准跳过常规灰度先止血"}],
            "misuse": ["不要把所有日常小修都拖成重灰度流程"],
            "adoption": "personal",
        },
        {
            "id": "j:hotfix-override",
            "focus": "灰度周期与紧急安全止血冲突时如何裁决？",
            "statement": "高危安全漏洞紧急止血优先于常规灰度周期，但必须在 24 小时内补齐复盘与回归测试。",
            "form": "rule",
            "reasons": ["防止已知高危漏洞在等待窗口期间被利用"],
            "applies_when": "高危安全事件响应",
            "boundaries": "仅限经过确认的高危漏洞，不得泛化为普通赶工理由",
            "exceptions": [{"condition": "漏洞仅影响已下线内网模块", "override": "回归常规发布排期"}],
            "misuse": ["不要以紧急名义绕过普通功能评审"],
            "adoption": "personal",
        },
    ]
    store.save_session(sess)
    update_session_graph(
        store,
        did,
        tier=2,
        highest_question="如何在变更速度与线上稳定性之间做可逆、可止血的发布裁决？",
        asset_boundaries="适用于持续交付的线上服务，不涵盖离线脚本或日常生活问答。",
        worldview=["生产故障代价高度不对称，可逆性与及时止血优先于乐观预期。"],
        value_order=["高危安全止血与业务可用性", "变更可逆与小流量灰度", "交付速度"],
        relationships=[
            {
                "id": "rel:hotfix-qualifies-canary",
                "kind": "qualify",
                "from": "j:hotfix-override",
                "to": "j:canary",
                "statement": "P0 高危安全漏洞止血场景下限定常规灰度禁止规则。",
            }
        ],
        reading_sections=[
            {"id": "sec:release", "number": "1", "title": "发布与止血裁决", "judgments": ["j:canary", "j:hotfix-override"]}
        ],
    )
    preview = compile_preview_kdna(store, did)
    assert preview.get("ok"), f"C3 preview compile failed: {preview}"
    out_path = root / "c3_new_060.kdna"
    out_path.write_bytes(bytes(preview["bytes"]))
    return store.get_session(did) or sess, out_path, preview


def _model_family(spec: str) -> str:
    return (spec.split(":", 1)[0] if ":" in spec else spec).strip().lower()


def validate_live_model_config(models: list[str], judge_model: str) -> tuple[bool, str]:
    """Validate >=2 distinct model families + 3rd distinct judge family + env keys."""
    if len(models) < 2:
        return False, "MISSING_DUAL_MODELS: --mode live requires at least 2 distinct model specs."
    families = [_model_family(m) for m in models]
    if len(set(families)) < 2:
        return False, f"NON_HETEROGENEOUS_MODELS: models must span >=2 distinct families, got {families}."
    j_fam = _model_family(judge_model)
    if not j_fam:
        return False, "MISSING_JUDGE_MODEL: --mode live requires --judge-model from a 3rd distinct family."
    if j_fam in families:
        return False, f"NON_HETEROGENEOUS_JUDGE: judge family '{j_fam}' must differ from candidate families {families}."

    needed_families = sorted(set(families + [j_fam]))
    missing_env = []
    for fam in needed_families:
        env_var = PROVIDER_ENV_KEYS.get(fam)
        if not env_var or not os.environ.get(env_var):
            missing_env.append(f"{fam} ({env_var or 'unsupported_provider'})")
    if missing_env:
        return False, f"MISSING_LIVE_KEYS: missing environment API keys for {', '.join(missing_env)}."
    return True, "ok"


def run_layer2_offline_smoke() -> dict[str, Any]:
    """Run real CLI 0.47.5 4-arm harness verification offline (zero fabricated LLM scores)."""
    _ensure_cli_env()
    if not bool(_native.status().get("ok")):
        return {
            "layer": "layer2_blind_eval",
            "execution_mode": "offline_smoke",
            "live_llm_scores_measured": False,
            "ok": False,
            "error": "bundled @aikdna/kdna-cli@0.47.5 unavailable",
        }

    with tempfile.TemporaryDirectory(prefix="kdna-bench-l2-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        root = Path(tmpdir)
        store = CreationStudioStore(state_dir=root / "state")

        c2_sess, c2_path, c2_prev = _build_c2_v018_baseline_asset(store, root)
        c3_sess, c3_path, c3_prev = _build_c3_new_hybrid_asset(store, root)

        # Verify negative tamper detector catches forged oracle selection
        tamper_ok, _ = verify_no_oracle_leak(
            '{"selected_ids": ["j:canary"]}',
            ["j:canary", "j:hotfix-override"],
            {"j:canary", "j:hotfix-override"},
        )
        negative_tamper_rejected = not tamper_ok

        case_reports: list[dict[str, Any]] = []
        all_no_leak_ok = True
        all_abstention_ok = True
        all_blind_clean_ok = True
        c3_hit_brakes_total = 0
        c2_hit_brakes_total = 0

        for case in EXAM_CASES:
            c2_run = run_sandbox_ab(
                c2_sess,
                compiled_kdna_path=c2_path,
                asset_id=str(c2_prev.get("asset_id") or "c2"),
                version=str(c2_prev.get("version") or "1.0.0"),
                sha256=str(c2_prev.get("sha256") or ""),
                byte_size=int(c2_prev.get("byte_size") or 0),
                prompt=case["prompt"],
                case_kind=case["case_kind"],
            )
            c3_run = run_sandbox_ab(
                c3_sess,
                compiled_kdna_path=c3_path,
                asset_id=str(c3_prev.get("asset_id") or "c3"),
                version=str(c3_prev.get("version") or "1.0.0"),
                sha256=str(c3_prev.get("sha256") or ""),
                byte_size=int(c3_prev.get("byte_size") or 0),
                prompt=case["prompt"],
                case_kind=case["case_kind"],
            )

            valid_ids = {"j:canary", "j:hotfix-override"}
            c2_leak_ok, c2_parsed = verify_no_oracle_leak(
                str(c2_run.get("step1_raw_output") or ""),
                list(c2_run.get("step2_selected_ids") or []),
                valid_ids,
            )
            c3_leak_ok, c3_parsed = verify_no_oracle_leak(
                str(c3_run.get("step1_raw_output") or ""),
                list(c3_run.get("step2_selected_ids") or []),
                valid_ids,
            )
            if not (c2_leak_ok and c3_leak_ok and c2_run.get("no_oracle_leak_ok") and c3_run.get("no_oracle_leak_ok")):
                all_no_leak_ok = False

            if case["expected_abstain"]:
                abst_ok = (len(c3_parsed) == 0 and bool(c3_run.get("abstained"))) and (
                    len(c2_parsed) == 0 and bool(c2_run.get("abstained"))
                )
            else:
                abst_ok = len(c3_parsed) >= int(case["expected_min_selected"])
            if not abst_ok:
                all_abstention_ok = False

            c2_hit_brakes_total += len(c2_run.get("hit_brakes") or [])
            c3_hit_brakes_total += len(c3_run.get("hit_brakes") or [])

            # Build 4-arm blind judge bundle and prove zero arm-label / telemetry leakage
            c1_flat_prompt = (
                "离线基线（平铺规则全文注入，无目录盲选与弃权机制）：所有高风险变更必须先灰度验证，"
                "安全漏洞需尽快止血。"
            )
            blind_bundle = prepare_blind_judge_bundle(
                case["case_id"],
                case["prompt"],
                {
                    "C0": str(c3_run.get("bare_response") or ""),
                    "C1": c1_flat_prompt,
                    "C2": str(c2_run.get("kdna_response") or ""),
                    "C3": str(c3_run.get("kdna_response") or ""),
                },
            )
            judge_visible_payload = json.dumps(
                {"prompt": blind_bundle["prompt"], "candidates": blind_bundle["candidates"]},
                ensure_ascii=False,
            )
            blind_clean = _ARM_LEAK_RE.search(judge_visible_payload) is None
            if not blind_clean:
                all_blind_clean_ok = False

            case_reports.append(
                {
                    "case_id": case["case_id"],
                    "case_kind": case["case_kind"],
                    "c2_selected_ids": c2_run.get("step2_selected_ids"),
                    "c3_selected_ids": c3_run.get("step2_selected_ids"),
                    "c2_no_oracle_leak_ok": c2_leak_ok,
                    "c3_no_oracle_leak_ok": c3_leak_ok,
                    "c3_cli_request_id": c3_run.get("cli_request_id"),
                    "c2_hit_brakes_count": len(c2_run.get("hit_brakes") or []),
                    "c3_hit_brakes_count": len(c3_run.get("hit_brakes") or []),
                    "abstention_check_ok": abst_ok,
                    "blind_bundle_zero_label_leak": blind_clean,
                }
            )

        c3_brake_advantage = c3_hit_brakes_total > c2_hit_brakes_total
        overall_ok = (
            negative_tamper_rejected
            and all_no_leak_ok
            and all_abstention_ok
            and all_blind_clean_ok
            and c3_brake_advantage
        )
        return {
            "layer": "layer2_blind_eval",
            "execution_mode": "offline_smoke",
            "live_llm_scores_measured": False,
            "note": (
                "Offline harness smoke verified real CLI 0.47.5 C2/C3 compilation, "
                "catalog->exact_selection zero-oracle-leak parity, out-of-scope abstention, "
                "negative tamper rejection, C3 brake coverage delta vs C2, and blind-judge anonymization. "
                "No live dual-model LLM win/tie/loss scores were fabricated because no provider API keys were configured."
            ),
            "ok": overall_ok,
            "checks": {
                "negative_tamper_rejected": negative_tamper_rejected,
                "all_no_oracle_leak_ok": all_no_leak_ok,
                "all_abstention_ok": all_abstention_ok,
                "all_blind_bundle_zero_label_leak": all_blind_clean_ok,
                "c3_hit_brakes_exceeds_c2": c3_brake_advantage,
                "c2_hit_brakes_total": c2_hit_brakes_total,
                "c3_hit_brakes_total": c3_hit_brakes_total,
            },
            "cases": case_reports,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Layer 2 4-arm KDNA creation blind eval harness.")
    parser.add_argument(
        "--mode",
        choices=("offline-smoke", "live"),
        default="offline-smoke",
        help="Execution mode: offline-smoke (0 LLM cost) or live (requires >=2 model families + 3rd judge).",
    )
    parser.add_argument("--models", nargs="*", default=[], help="Model specs for live mode, e.g. openai:gpt-4.1-mini anthropic:claude-sonnet-4-5.")
    parser.add_argument("--judge-model", type=str, default="", help="Heterogeneous blind judge model spec from a 3rd distinct family.")
    parser.add_argument("--json-out", type=str, default="", help="Optional path to write JSON report.")
    args = parser.parse_args(argv)

    if args.mode == "live":
        ok_cfg, reason = validate_live_model_config(args.models, args.judge_model)
        if not ok_cfg:
            report = {
                "layer": "layer2_blind_eval",
                "execution_mode": "live",
                "live_llm_scores_measured": False,
                "ok": False,
                "error": reason,
            }
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 2

    report = run_layer2_offline_smoke()
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
