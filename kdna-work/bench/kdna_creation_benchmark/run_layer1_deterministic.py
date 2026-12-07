"""Layer 1 (0 LLM cost, CI-required): Deterministic Protocol & Anti-Bloat Gate.

Exercises real bundled ``@aikdna/kdna-cli@0.47.5`` through KDNA Work's Studio
compiler & verifier across both Tier 1 (lightweight restraint) and Tier 2
(hybrid graph with relationships & reading sections) fixtures.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from coworker.kdna_creation_studio import (
    CreationStudioStore,
    compile_preview_kdna,
    create_studio_session,
    run_stage_b_triage,
    update_session_graph,
)
from coworker.kdna_studio_sandbox import compute_asset_health_metrics, probe_budget_floor_cli
from coworker.tools import kdna_native as _native

_PRIVATE_LEAK_PATTERNS = [
    re.compile(r"/Users/[A-Za-z0-9._-]+/"),
    re.compile(r"/home/[A-Za-z0-9._-]+/"),
    re.compile(r"C:\\\\Users\\\\[A-Za-z0-9._-]+\\\\"),
    re.compile(r"\bKDNA ID\b"),
]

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


def _read_kdna_archive_text(kdna_bytes: bytes) -> str:
    """Return concatenated UTF-8 text of all JSON/text members in a .kdna zip container."""
    chunks: list[str] = []
    with tempfile.NamedTemporaryFile(suffix=".kdna", delete=False) as tf:
        tf.write(kdna_bytes)
        tmp_path = Path(tf.name)
    try:
        with zipfile.ZipFile(tmp_path, "r") as zf:
            for name in zf.namelist():
                if name.endswith((".json", ".txt", ".md")):
                    chunks.append(zf.read(name).decode("utf-8", errors="replace"))
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    return "\n".join(chunks)


def _check_archive_leaks(kdna_bytes: bytes) -> list[str]:
    text = _read_kdna_archive_text(kdna_bytes)
    hits: list[str] = []
    for pat in _PRIVATE_LEAK_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(f"{pat.pattern} -> {m.group(0)}")
    return hits


def _build_tier1_fixture(store: CreationStudioStore) -> dict[str, Any]:
    created = create_studio_session(
        store,
        starting_path="materials",
        title="表达取舍轻量标准",
        domain="内容创作",
        summary="面向不同读者调整开头方式与精简原则。",
    )
    did = created["session"]["draft_id"]
    sess = store.get_session(did)
    assert sess is not None
    sess["tier"] = 1
    sess["materials"] = [
        {
            "material_id": "m-t1",
            "title": "编辑复盘笔记",
            "origin": "paste",
            "ownership": "works",
            "authority_rank": 2,
            "original_text": (
                "给熟悉同事写汇报直接先给结论；给陌生读者写文章先讲具体处境。"
                "精简稿件时可以删重复解释，但不能删改变结论的限定条件。"
            ),
        }
    ]
    sess["judgments"] = [
        {
            "id": "j:opening",
            "focus": "开头先给结论还是先给处境？",
            "statement": "熟悉主题先给结论；陌生读者先用具体处境建立共同问题。",
            "form": "rule",
            "answer_kind": "guidance",
            "reasons": ["陌生读者缺少共同前提时直接抛结论容易产生抗拒"],
            "applies_when": "文章开头或对外沟通",
            "boundaries": "不适用于线上紧急事故通报",
            "exceptions": [{"condition": "P0 故障通报", "override": "必须第一句给结论与影响范围"}],
            "misuse": ["不要把铺垫写成故弄玄虚的悬念"],
            "source_refs": ["m-t1"],
            "quotes": ["给熟悉同事写汇报直接先给结论；给陌生读者写文章先讲具体处境"],
            "adoption": "personal",
        },
        {
            "id": "j:trimming",
            "focus": "精简篇幅时什么内容绝不能删？",
            "statement": "严禁删除会改变结论成立范围的限定条件，只能删重复解释。",
            "form": "rule",
            "answer_kind": "guidance",
            "reasons": ["去掉前提会把有条件判断变成错误绝对论"],
            "applies_when": "二稿压缩或摘要改写",
            "boundaries": "仅限逻辑限定词，不保护堆砌的修辞",
            "exceptions": [{"condition": "标题字数受限", "override": "副标题或首段必须补全前提"}],
            "misuse": ["不要借保留前提之名保留冗长废话"],
            "source_refs": ["m-t1"],
            "quotes": ["精简稿件时可以删重复解释，但不能删改变结论的限定条件"],
            "adoption": "personal",
        },
    ]
    store.save_session(sess)
    return sess


def _build_tier2_fixture(store: CreationStudioStore) -> dict[str, Any]:
    created = create_studio_session(
        store,
        starting_path="materials",
        title="线上发布与止血体系",
        domain="软件架构",
        summary="高风险变更灰度验证、止血回滚与安全补丁裁决标准。",
    )
    did = created["session"]["draft_id"]
    sess = store.get_session(did)
    assert sess is not None
    sess["materials"] = [
        {
            "material_id": "m-t2",
            "title": "发布事故复盘",
            "origin": "git_adr",
            "ownership": "works",
            "authority_rank": 1,
            "original_text": (
                "高风险架构变更必须先经过灰度验证，严禁周五深夜直接全量发布。"
                "遇到 P0 故障时先回滚恢复业务，再做根因定位，禁止在线上边查边改。"
                "当灰度要求与安全漏洞紧急止血冲突时，以止血优先并留存事后复盘记录。"
            ),
        }
    ]
    sess["judgments"] = [
        {
            "id": "j:canary",
            "focus": "高风险架构变更上线前如何验证？",
            "statement": "必须先经过小流量灰度观察，严禁周五深夜直接全量发布。",
            "form": "rule",
            "answer_kind": "guidance",
            "reasons": ["将变更爆炸半径限制在可控流量内"],
            "applies_when": "涉及核心链路或数据结构的变更",
            "boundaries": "不适用于只改静态文案的低风险发布",
            "exceptions": [{"condition": "P0 安全漏洞止血", "override": "经值班负责人批准走应急通道"}],
            "misuse": ["不要把所有日常小修都拖成重灰度流程"],
            "example": {
                "summary": "支付网关协议升级",
                "context": "周五晚间完成联调准备上线",
                "application": "推迟至周一上午按 5% -> 25% -> 100% 灰度放量",
                "result": "在 5% 阶段捕获序列化边界 bug，避免全量故障",
            },
            "source_refs": ["m-t2"],
            "quotes": ["高风险架构变更必须先经过灰度验证，严禁周五深夜直接全量发布"],
            "adoption": "personal",
        },
        {
            "id": "j:rollback-first",
            "focus": "线上发生 P0 故障时先查根因还是先回滚？",
            "statement": "先回滚恢复业务，再做根因定位，禁止在线上边查边改。",
            "form": "rule",
            "answer_kind": "guidance",
            "reasons": ["降低 MTTR 比当场验证猜测更重要"],
            "applies_when": "核心可用性受损的 P0 故障",
            "boundaries": "若回滚会破坏不可逆数据迁移则改走隔离降级",
            "exceptions": [{"condition": "不可逆 schema 变更", "override": "先切只读或特征开关止损"}],
            "misuse": ["不要在回滚恢复后省略根因复盘与监控补洞"],
            "source_refs": ["m-t2"],
            "quotes": ["遇到 P0 故障时先回滚恢复业务，再做根因定位，禁止在线上边查边改"],
            "adoption": "personal",
        },
        {
            "id": "j:hotfix-override",
            "focus": "灰度周期与紧急安全止血冲突时如何裁决？",
            "statement": "安全漏洞紧急止血优先于常规灰度周期，但必须在 24 小时内补齐复盘与回归测试。",
            "form": "rule",
            "answer_kind": "stance",
            "reasons": ["防止已知高危漏洞在等待窗口期间被利用"],
            "applies_when": "高危安全事件响应",
            "boundaries": "仅限经过确认的高危漏洞，不得泛化为普通赶工理由",
            "exceptions": [{"condition": "漏洞仅影响已下线内网模块", "override": "回归常规发布排期"}],
            "misuse": ["不要以紧急名义绕过普通功能评审"],
            "source_refs": ["m-t2"],
            "quotes": ["当灰度要求与安全漏洞紧急止血冲突时，以止血优先并留存事后复盘记录"],
            "adoption": "personal",
        },
    ]
    store.save_session(sess)
    update_session_graph(
        store,
        did,
        tier=2,
        highest_question="如何在变更速度与线上稳定性之间做可逆、可止血的发布裁决？",
        asset_boundaries="适用于持续交付的线上服务，不涵盖一次性离线脚本。",
        worldview=["生产故障代价高度不对称，可逆性优先于乐观预期。"],
        value_order=["业务可用性与安全止血", "变更可逆与可观测", "交付速度"],
        relationships=[
            {
                "id": "rel:hotfix-qualifies-canary",
                "kind": "qualify",
                "from": "j:hotfix-override",
                "to": "j:canary",
                "statement": "高危安全止血场景下限定常规灰度要求，走值班审批与 24h 补复盘。",
            },
            {
                "id": "rel:rollback-supports-canary",
                "kind": "support",
                "from": "j:rollback-first",
                "to": "j:canary",
                "statement": "灰度放量与快速回滚共同构成低爆炸半径发布闭环。",
            },
        ],
        reading_sections=[
            {"id": "sec:pre-release", "number": "1", "title": "发布前控险", "judgments": ["j:canary"]},
            {
                "id": "sec:incident",
                "number": "2",
                "title": "故障与应急裁决",
                "judgments": ["j:rollback-first", "j:hotfix-override"],
            },
        ],
    )
    reloaded = store.get_session(did)
    assert reloaded is not None
    return reloaded


def run_layer1() -> dict[str, Any]:
    """Run all Layer 1 deterministic checks against real bundled CLI 0.47.5."""
    _ensure_cli_env()
    checks: list[dict[str, Any]] = []

    def record(name: str, passed: bool, detail: dict[str, Any]) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    cli_status = _native.status()
    cli_ok = bool(cli_status.get("ok"))
    record(
        "cli_0_47_5_available",
        cli_ok,
        {
            "ok": cli_ok,
            "cli_version": cli_status.get("cli_version"),
            "core_version": cli_status.get("core_version"),
            "read_version": cli_status.get("read_version"),
        },
    )
    if not cli_ok:
        return {
            "layer": "layer1_deterministic",
            "ok": False,
            "passed_count": 0,
            "total_count": len(checks),
            "checks": checks,
        }

    with tempfile.TemporaryDirectory(prefix="kdna-bench-l1-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        root = Path(tmpdir)
        store = CreationStudioStore(state_dir=root / "state")

        # ── 1. Tier 1 Lightweight Anti-Bloat Restraint ────────────────────
        t1 = _build_tier1_fixture(store)
        t1_preview = compile_preview_kdna(store, t1["draft_id"])
        t1_bytes = bytes(t1_preview.get("bytes") or b"")
        t1_path = root / "tier1.kdna"
        t1_path.write_bytes(t1_bytes)
        t1_health = t1_preview.get("health_metrics") or compute_asset_health_metrics(
            t1, compiled_kdna_path=t1_path
        )
        t1_archive_text = _read_kdna_archive_text(t1_bytes) if t1_bytes else ""
        t1_no_forced_sections = "kdna.reading-sections/1" not in t1_archive_text
        t1_restraint_exempt = bool(t1_health["isolated_nodes"]["tier1_restraint_exempt"])
        t1_val_sys = _native.validate(str(t1_path), system=True)
        record(
            "tier1_anti_bloat_restraint",
            bool(t1_preview.get("ok"))
            and bool(t1_val_sys.get("ok"))
            and t1_no_forced_sections
            and t1_restraint_exempt
            and int(t1_health["relationship_count"]) == 0,
            {
                "compile_ok": bool(t1_preview.get("ok")),
                "validate_system_ok": bool(t1_val_sys.get("ok")),
                "no_forced_reading_sections": t1_no_forced_sections,
                "tier1_restraint_exempt": t1_restraint_exempt,
                "relationship_count": t1_health["relationship_count"],
                "floor_bytes": t1_health["budget_floor"]["floor_bytes"],
            },
        )

        # ── 2. Tier 2 Hybrid Graph Protocol & Cold-Reopen Closure ─────────
        t2 = _build_tier2_fixture(store)
        t2_stage_b = run_stage_b_triage(store, t2["draft_id"])
        t2_preview = compile_preview_kdna(store, t2["draft_id"])
        t2_bytes = bytes(t2_preview.get("bytes") or b"")
        t2_path = root / "tier2.kdna"
        t2_path.write_bytes(t2_bytes)

        val_sys = _native.validate(str(t2_path), system=True)
        overview_32k = _native.read(
            str(t2_path), mode="overview", budget=32000, budget_strategy="degrade", allow_read=True
        )
        catalog_res = _native.read(str(t2_path), mode="catalog", allow_read=True)
        cat_rows = catalog_res.get("catalog") if isinstance(catalog_res.get("catalog"), list) else []
        cat_asset = catalog_res.get("asset") if isinstance(catalog_res.get("asset"), dict) else {}
        cat_ids = [r.get("judgment_id") for r in cat_rows if isinstance(r, dict) and r.get("judgment_id")]
        exact_res = _native.read(
            str(t2_path),
            mode="exact_selection",
            selection={
                "asset_id": str(cat_asset.get("asset_id") or t2_preview.get("asset_id") or ""),
                "asset_version": str(cat_asset.get("asset_version") or cat_asset.get("version") or "1.0.0"),
                "judgment_ids": ["j:canary", "j:hotfix-override"],
            },
            allow_read=True,
        )
        receipt = exact_res.get("receipt") if isinstance(exact_res.get("receipt"), dict) else {}
        envelope = exact_res.get("envelope") if isinstance(exact_res.get("envelope"), dict) else {}
        content = envelope.get("content") if isinstance(envelope.get("content"), dict) else {}
        closure = content.get("closure") if isinstance(content.get("closure"), list) else []
        loaded_ids: list[str] = []
        for node in closure:
            if not isinstance(node, dict) or node.get("role") != "judgment":
                continue
            val = node.get("value") if isinstance(node.get("value"), dict) else {}
            target = node.get("target") if isinstance(node.get("target"), dict) else {}
            jid = str(val.get("id") or target.get("id") or "").strip()
            if jid and jid not in loaded_ids:
                loaded_ids.append(jid)
        cli_req_id = receipt.get("request_id") or exact_res.get("request_id")
        floor_probe = probe_budget_floor_cli(t2_path)
        t2_health = compute_asset_health_metrics(store.get_session(t2["draft_id"]) or t2, compiled_kdna_path=t2_path)

        record(
            "tier2_cli_protocol_and_cold_reopen_closure",
            bool(t2_preview.get("ok"))
            and bool(val_sys.get("ok"))
            and bool(overview_32k.get("ok"))
            and set(cat_ids) == {"j:canary", "j:rollback-first", "j:hotfix-override"}
            and bool(exact_res.get("ok"))
            and {"j:canary", "j:hotfix-override"}.issubset(set(loaded_ids))
            and "j:rollback-first" in loaded_ids
            and bool(floor_probe.get("available"))
            and isinstance(floor_probe.get("floor_bytes"), int)
            and floor_probe["floor_bytes"] > 0
            and bool(floor_probe.get("safe_under_32k")),
            {
                "compile_ok": bool(t2_preview.get("ok")),
                "validate_system_ok": bool(val_sys.get("ok")),
                "overview_32k_ok": bool(overview_32k.get("ok")),
                "catalog_ids": cat_ids,
                "exact_selection_requested_ids": ["j:canary", "j:hotfix-override"],
                "exact_selection_closure_ids": loaded_ids,
                "relationship_closure_pulled_support_node": "j:rollback-first" in loaded_ids,
                "cli_request_id": cli_req_id,
                "floor_bytes": floor_probe.get("floor_bytes"),
                "required_bytes": floor_probe.get("required_bytes"),
                "safe_under_32k": floor_probe.get("safe_under_32k"),
                "stage_b_cli_input_ok": (t2_stage_b.get("triage") or {}).get("cli_validate_input", {}).get("ok"),
            },
        )

        # ── 3. Brake Coverage & Zero Unbraked Strong Rules ────────────────
        brake_cov = t2_health["brake_coverage"]
        record(
            "brake_coverage_zero_unbraked_strong_rules",
            int(brake_cov["pct"]) == 100 and len(brake_cov["strong_unbraked_ids"]) == 0,
            {
                "brake_coverage_pct": brake_cov["pct"],
                "strong_unbraked_ids": brake_cov["strong_unbraked_ids"],
                "blind_selection_clarity_pct": t2_health["blind_selection_clarity"]["pct"],
                "isolated_nodes_count": t2_health["isolated_nodes"]["count"],
            },
        )

        # ── 4. Verbatim Quote Audit + Negative Fabricated Quote Rejection ─
        quote_audit_ok = (t2_stage_b.get("triage") or {}).get("quote_audit") or {}
        # Inject a fabricated quote into a copy to prove Stage B catches it
        t2_tamper = store.get_session(t2["draft_id"])
        assert t2_tamper is not None
        t2_tamper["judgments"][0]["quotes"].append("这是一段完全编造且原文中不存在的假引文")
        store.save_session(t2_tamper)
        tamper_res = run_stage_b_triage(store, t2["draft_id"])
        tamper_audit = (tamper_res.get("triage") or {}).get("quote_audit") or {}
        tamper_needs = (tamper_res.get("triage") or {}).get("needs_decision") or []
        tamper_caught = (
            int(tamper_audit.get("rejected_quotes") or 0) >= 1
            and any(item.get("judgment_id") == "j:canary" for item in tamper_needs)
        )
        record(
            "verbatim_quote_verification_and_hallucination_rejection",
            bool(quote_audit_ok.get("all_verified"))
            and int(quote_audit_ok.get("verified_quotes") or 0) == 3
            and tamper_caught,
            {
                "clean_verified_quotes": quote_audit_ok.get("verified_quotes"),
                "clean_rejected_quotes": quote_audit_ok.get("rejected_quotes"),
                "injected_fabricated_rejected": tamper_audit.get("rejected_quotes"),
                "routed_to_needs_decision": tamper_caught,
            },
        )

        # ── 5. Zero Private Path or Retired Brand Term Leaks ──────────────
        leaks_t1 = _check_archive_leaks(t1_bytes)
        leaks_t2 = _check_archive_leaks(t2_bytes)
        record(
            "zero_private_path_and_retired_brand_leaks",
            len(leaks_t1) == 0 and len(leaks_t2) == 0,
            {"tier1_leaks": leaks_t1, "tier2_leaks": leaks_t2},
        )

    passed_count = sum(1 for c in checks if c["passed"])
    return {
        "layer": "layer1_deterministic",
        "ok": passed_count == len(checks),
        "passed_count": passed_count,
        "total_count": len(checks),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Layer 1 deterministic KDNA creation protocol & anti-bloat gate.")
    parser.add_argument("--json-out", type=str, default="", help="Optional path to write JSON report.")
    args = parser.parse_args(argv)

    report = run_layer1()
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
