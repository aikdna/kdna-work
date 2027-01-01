"""Targeted tests for:
1. `kdna_quality_contract.py` full parity with `coworker/data/quality-contract.json` (1.1.0):
   - `no_near_duplicate_focus` (exact + near-duplicate + clean passes)
   - `highest_question_form` (missing ?, non-trailing ?, single & compound clean passes)
   - `when` routing diagnostics (`KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER` & `KDNA_CRAFT_WHEN_DUPLICATE_PREFIX`)
   - `check_asset_craft` & `compute_asset_health_metrics` integration
2. Master Vault zero-plaintext-staging invariant on private/locked forging:
   - `MasterVaultManager(allow_disk_staging=False)` RAM-only claims & zero disk writes
   - Fail-closed `PrivateStagingBlockedError` when pre-existing `staging/raw_claims.jsonl` or `sources/*.txt` exists
   - `run_map_reduce_corpus` under `private_forging=True` and locked/encrypted materials
   - End-to-end Studio REST routes (`/map-reduce`, `/stage-a/generate`, `/stage-a/lock`, `/stage-b/triage`, `/publish`)
   - Unprotected session regression check (normal disk checkpointing & resume intact)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker import config as cfg_mod
from coworker import kdna_quality_contract as qc
from coworker.kdna_creation_studio import (
    CreationAgent,
    CreationStudioStore,
    create_studio_session,
    generate_stage_a,
    ingest_feedback_materials,
    ingest_material,
    iterate_from_vault,
    lock_stage_a,
    publish_session,
    run_stage_b_triage,
    run_studio_map_reduce,
)
from coworker.kdna_feedback_loop import propose_judgment_from_feedback
from coworker.kdna_studio_corpus import run_map_reduce_corpus
from coworker.kdna_studio_sandbox import compute_asset_health_metrics
from coworker.kdna_studio_vault import (
    MasterVaultManager,
    PrivateStagingBlockedError,
    derive_asset_uid,
    should_allow_disk_staging,
)
from coworker.providers.base import AssistantTurn
from coworker.server.creation_studio_routes import register_creation_studio_routes
from coworker.tools import kdna_native
from coworker.tools.kdna_library import KdnaLibrary


# --------------------------------------------------------------------------- #
# Part 1: quality-contract.json (1.1.0) Full Parity
# --------------------------------------------------------------------------- #


def test_quality_contract_110_rule_list_and_catalog_routing_config() -> None:
    contract = qc.load_quality_contract()
    assert contract["version"] == "1.1.0"
    contract_rule_ids = tuple(r["id"] for r in contract["craft_rules"])
    assert qc.IMPLEMENTED_CRAFT_RULE_IDS == contract_rule_ids
    routing = qc.get_catalog_routing_config()
    assert routing["when_max_weighted_units"] == 12
    assert routing["when_duplicate_prefix_min_units"] == 6
    assert routing["when_truncated_trigger_warn"] is True


def test_no_near_duplicate_focus_exact_near_and_clean_passes() -> None:
    # 1. Exact duplicate after punctuation & whitespace normalization (ZH & EN)
    exact_zh = qc.check_near_duplicate_focuses(
        [
            {"id": "j:a", "focus": "核心接口发布前如何做灰度？"},
            {"id": "j:b", "focus": "核心接口发布前，如何做灰度?"},
        ],
        lang_hint="zh",
    )
    assert len(exact_zh) == 1
    assert exact_zh[0]["code"] == "KDNA_CRAFT_NO_NEAR_DUPLICATE_FOCUS"
    assert exact_zh[0]["rule_id"] == "no_near_duplicate_focus"
    assert exact_zh[0]["severity"] == "warning"
    assert exact_zh[0]["reason"] == "exact_duplicate_focus"
    assert exact_zh[0]["judgment_id"] == "j:b"
    assert exact_zh[0]["duplicate_of"] == "j:a"

    exact_en = qc.check_near_duplicate_focuses(
        [
            {"id": "j:e1", "focus": "When should schema migrations require a rollback drill?"},
            {"id": "j:e2", "focus": "when should schema migrations require a rollback drill ?"},
        ],
        lang_hint="en",
    )
    assert len(exact_en) == 1
    assert exact_en[0]["reason"] == "exact_duplicate_focus"

    # 2. Near-duplicate ZH (>=6 bigrams, Jaccard >= 0.72)
    near_zh = qc.check_near_duplicate_focuses(
        [
            {"id": "j:n1", "focus": "核心支付接口发布前如何执行灰度流量验证？"},
            {"id": "j:n2", "focus": "核心支付接口发布前如何执行灰度流量检查？"},
        ],
        lang_hint="zh",
    )
    assert len(near_zh) == 1
    assert near_zh[0]["reason"] == "near_duplicate_focus"
    assert near_zh[0]["similarity"] >= 0.72

    # 3. Near-duplicate EN (>=4 non-stopword tokens, Jaccard >= 0.72)
    near_en = qc.check_near_duplicate_focuses(
        [
            {"id": "j:en1", "focus": "How do teams validate payment webhook signature rotation safely?"},
            {"id": "j:en2", "focus": "How do teams validate payment webhook signature rotation reliably?"},
        ],
        lang_hint="en",
    )
    assert len(near_en) == 1
    assert near_en[0]["reason"] == "near_duplicate_focus"
    assert near_en[0]["similarity"] >= 0.72

    # 4. Clean passes (distinct questions, short below min_size, cross-language)
    clean = qc.check_near_duplicate_focuses(
        [
            {"id": "j:c1", "focus": "核心支付接口发布前如何做灰度？"},
            {"id": "j:c2", "focus": "数据库慢查询告警阈值应该定在多少毫秒？"},
            {"id": "j:c3", "focus": "值班告警静音窗口怎么设？"},
            {"id": "j:c4", "focus": "How should API deprecation notices be staged?"},
            {"id": "j:c5", "focus": "When does a hotfix bypass standard canary soak?"},
        ],
        lang_hint="zh",
    )
    assert clean == []


def test_highest_question_form_positives_and_clean_passes() -> None:
    # Missing question mark
    missing = qc.check_highest_question_craft("保障核心发布稳定性与回滚能力的工程原则。")
    assert len(missing) == 1
    assert missing[0]["code"] == "KDNA_CRAFT_HIGHEST_QUESTION_FORM"
    assert missing[0]["rule_id"] == "highest_question_form"
    assert missing[0]["severity"] == "warning"
    assert missing[0]["reason"] == "missing_question_mark"

    # Question mark not trailing
    non_trailing = qc.check_highest_question_craft("上线节奏与质量冲突怎么办？必须优先守住回滚底线。")
    assert len(non_trailing) == 1
    assert non_trailing[0]["reason"] == "question_mark_not_trailing"

    # Clean single ZH question
    assert qc.check_highest_question_craft("当发布进度与资金安全冲突时，先守住哪条底线？") == []
    # Clean single EN question
    assert qc.check_highest_question_craft("When speed collides with durability, what boundary holds?") == []
    # Clean compound multi-question framing (explicitly allowed by 1.1.0!)
    assert (
        qc.check_highest_question_craft(
            "当进度、安全与用户意图冲突时，哪一步最值得做？出现什么信号会让我们立即刹车？"
        )
        == []
    )
    assert (
        qc.check_highest_question_craft(
            "What trade-off comes first during an outage, and which signal forces an immediate halt?"
        )
        == []
    )
    # Empty / None is silent
    assert qc.check_highest_question_craft("") == []
    assert qc.check_highest_question_craft(None) == []


def test_when_routing_diagnostics_truncated_trigger_and_duplicate_prefix() -> None:
    # 1. clip_when_cue respects <= 12 weighted units (0.5 per CJK char == 24 CJK chars)
    assert qc.clip_when_cue("生产回滚与资金对账异常时") == "生产回滚与资金对账异常时"
    clipped = qc.clip_when_cue("在日常团队协作和跨部门评审推进中，一旦遇到生产回滚或资金对账异常")
    assert clipped.endswith("…")
    assert qc.catalog_when_weighted_units(clipped) <= 12
    assert qc.clip_when_cue("相同内容？", focus="相同内容？") == ""

    # 2. KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER (ZH + EN positive)
    trunc_findings = qc.evaluate_when_routing_diagnostics(
        [
            {
                "id": "j:zh-trunc",
                "focus": "线上遇到异常怎么处置？",
                "applies_when": "在日常团队协作、周会同步和跨部门常规项目沟通推进中，一旦触发生产回滚或资金对账异常",
            },
            {
                "id": "j:en-trunc",
                "focus": "How should incidents be triaged?",
                "applies_when": (
                    "When working across ordinary engineering teams and standard weekly meetings "
                    "during database failover or ledger reconciliation"
                ),
            },
        ]
    )
    trunc_by_id = {
        d["judgment_id"]: d for d in trunc_findings if d["code"] == "KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER"
    }
    assert "j:zh-trunc" in trunc_by_id
    assert len(trunc_by_id["j:zh-trunc"]["dropped_terms"]) >= 2
    assert trunc_by_id["j:zh-trunc"]["severity"] == "warning"
    assert "j:en-trunc" in trunc_by_id
    assert any(t in ("failover", "ledger", "reconciliation", "database") for t in trunc_by_id["j:en-trunc"]["dropped_terms"])

    # 3. Truncation clean passes (front-loaded <=12 units, terms already in focus, or filler-only tail)
    trunc_clean = qc.evaluate_when_routing_diagnostics(
        [
            {
                "id": "j:frontloaded",
                "focus": "资金异常怎么止血？",
                "applies_when": "生产回滚与资金对账异常时",
            },
            {
                "id": "j:filler-tail",
                "focus": "核心回滚如何演练？",
                "applies_when": "生产回滚与资金对账异常的时候，一般都会遇到这种情况",
            },
            {
                "id": "j:already-visible",
                "focus": "生产回滚和资金对账异常怎么处理？",
                "applies_when": "在日常团队协作中涉及生产回滚或资金对账异常",
            },
        ]
    )
    assert [d for d in trunc_clean if d["code"] == "KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER"] == []

    # 4. KDNA_CRAFT_WHEN_DUPLICATE_PREFIX (ZH >=6 units, EN >=6 units, short exact match)
    dup_findings = qc.evaluate_when_routing_diagnostics(
        [
            {
                "id": "j:dp1",
                "focus": "迁移脚本上线前怎么验？",
                "applies_when": "发布前检查数据库迁移脚本",
            },
            {
                "id": "j:dp2",
                "focus": "回滚预案上线前怎么验？",
                "applies_when": "发布前检查数据库回滚预案",
            },
            {
                "id": "j:en-dp1",
                "focus": "How should payment retries be bounded?",
                "applies_when": "Before deploying backend payment gateway production worker changes",
            },
            {
                "id": "j:en-dp2",
                "focus": "How should payment timeouts be tuned?",
                "applies_when": "Before deploying backend payment gateway production ledger rules",
            },
            {
                "id": "j:short1",
                "focus": "评审粒度怎么定？",
                "applies_when": "代码评审时",
            },
            {
                "id": "j:short2",
                "focus": "评审时限怎么定？",
                "applies_when": "代码评审时",
            },
        ]
    )
    dup_groups = [d for d in dup_findings if d["code"] == "KDNA_CRAFT_WHEN_DUPLICATE_PREFIX"]
    dup_id_sets = [set(d["judgment_ids"]) for d in dup_groups]
    assert {"j:dp1", "j:dp2"} in dup_id_sets
    assert {"j:en-dp1", "j:en-dp2"} in dup_id_sets
    assert {"j:short1", "j:short2"} in dup_id_sets

    # 5. Clean distinct prefixes (zero false positives)
    distinct_when = qc.evaluate_when_routing_diagnostics(
        [
            {"id": "j:u1", "focus": "灰度比例怎么定？", "applies_when": "灰度发布放量前"},
            {"id": "j:u2", "focus": "慢查询怎么拦？", "applies_when": "合并数据库变更前"},
            {"id": "j:u3", "focus": "告警怎么分级？", "applies_when": "配置值班告警规则时"},
            # Shares only 5 units (< 6 min threshold), differs at 6th unit:
            {"id": "j:u4", "focus": "缓存怎么失效？", "applies_when": "上线前核对缓存策略"},
            {"id": "j:u5", "focus": "权限怎么收敛？", "applies_when": "上线前核对密钥权限"},
            {"id": "j:u6", "focus": "How should payment retries be bounded?", "applies_when": "Before deploying backend payment gateway worker changes"},
            {"id": "j:u7", "focus": "How should payment timeouts be tuned?", "applies_when": "Before deploying backend payment gateway ledger rules"},
        ]
    )
    assert distinct_when == []


def test_check_asset_craft_and_health_meter_surface_110_warnings_without_blocking() -> None:
    clean_draft = {
        "language": "zh",
        "highest_question": "当上线速度与数据安全冲突时，应先守住哪条底线？",
        "judgments": [
            {
                "id": "j:canary",
                "focus": "核心接口上线前怎么安排灰度？",
                "statement": "核心接口必须先做 5% 金丝雀灰度观察 15 分钟。",
                "applies_when": "核心接口常规发布前",
                "boundaries": "P0 资损止血热修除外。",
            },
            {
                "id": "j:rollback",
                "focus": "数据库结构变更如何保证可回退？",
                "statement": "所有表结构变更合入前必须附带演练通过的回滚脚本。",
                "applies_when": "表结构或持久化迁移前",
                "boundaries": "离线只读分析库除外。",
            },
        ],
    }
    clean_res = qc.check_asset_craft(clean_draft)
    assert clean_res["status"] == "clean"
    assert clean_res["error_count"] == 0
    assert clean_res["warning_count"] == 0
    assert clean_res["contract_version"] == "1.1.0"

    noisy_draft = {
        "language": "zh",
        "highest_question": "核心线上发布与数据库变更规范。",
        "judgments": [
            {
                "id": "j:1",
                "focus": "核心支付接口发布前如何执行灰度流量验证？",
                "statement": "必须先放 5% 灰度并观察 15 分钟。",
                "applies_when": "发布前检查数据库迁移和常规协作流程并防范生产回滚或资金对账异常",
                "boundaries": "P0 止血除外。",
                "adoption": "personal",
            },
            {
                "id": "j:2",
                "focus": "核心支付接口发布前如何执行灰度流量检查？",
                "statement": "必须确认回滚脚本可秒级恢复。",
                "applies_when": "发布前检查数据库回滚预案",
                "boundaries": "离线只读库除外。",
                "adoption": "personal",
            },
        ],
    }
    noisy_res = qc.check_asset_craft(noisy_draft)
    assert noisy_res["status"] == "warnings"
    assert noisy_res["error_count"] == 0
    codes = {w.get("code") for w in noisy_res["warnings"]}
    assert "KDNA_CRAFT_HIGHEST_QUESTION_FORM" in codes
    assert "KDNA_CRAFT_NO_NEAR_DUPLICATE_FOCUS" in codes
    assert "KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER" in codes
    assert "KDNA_CRAFT_WHEN_DUPLICATE_PREFIX" in codes

    # Redacted mode hides raw text while preserving codes & counts
    redacted_res = qc.check_asset_craft(noisy_draft, allow_read=False)
    assert redacted_res["warning_count"] == noisy_res["warning_count"]
    assert all(w.get("redacted") is True for w in redacted_res["when_diagnostics"])

    # Studio health meter surfaces the 1.1.0 warnings while keeping passed=True (0 errors)
    health = compute_asset_health_metrics(noisy_draft)
    assert health["craft_check"]["passed"] is True
    health_codes = {w.get("code") for w in health["craft_check"]["warnings"]}
    assert "KDNA_CRAFT_HIGHEST_QUESTION_FORM" in health_codes
    assert "KDNA_CRAFT_NO_NEAR_DUPLICATE_FOCUS" in health_codes
    assert "KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER" in health_codes
    assert "KDNA_CRAFT_WHEN_DUPLICATE_PREFIX" in health_codes


# --------------------------------------------------------------------------- #
# Part 2: Private/Locked Forging Zero-Plaintext-Staging Invariant
# --------------------------------------------------------------------------- #


def _assert_no_plaintext_files_on_disk(root: Path) -> None:
    if not root.exists():
        return
    raw_claims_files = list(root.rglob("raw_claims.jsonl"))
    source_txt_files = [p for p in root.rglob("*.txt") if p.parent.name == "sources"]
    draft_json_files = [p for p in root.rglob("*.draft.json") if p.parent.name == "releases"]
    assert raw_claims_files == [], f"Unexpected plaintext raw_claims.jsonl on disk: {raw_claims_files}"
    assert source_txt_files == [], f"Unexpected plaintext sources/*.txt on disk: {source_txt_files}"
    assert draft_json_files == [], f"Unexpected plaintext releases/*.draft.json on disk: {draft_json_files}"


def test_master_vault_allow_disk_staging_false_keeps_claims_in_memory_and_fails_closed(tmp_path: Path) -> None:
    vault_root = tmp_path / "vaults"
    vault = MasterVaultManager(root=vault_root, allow_disk_staging=False)
    uid = "private-asset-01"

    # 1. All vault write operations write ZERO files/dirs on disk while claims flow in RAM
    manifest = vault.ensure_vault(uid, title="Private Asset", language="zh")
    assert manifest["disk_staging_disabled"] is True
    assert vault.archive_sources(uid, [{"unit_id": "u1", "original_text": "SECRET_TEXT_XYZ"}]) == []
    audio_src = tmp_path / "audio_in"
    audio_src.mkdir()
    (audio_src / "clip.m4a").write_bytes(b"fake-m4a-secret")
    assert vault.archive_audio_from_dir(uid, audio_src) == []

    count = vault.append_raw_claims(
        uid,
        [
            {"claim_id": "c1", "material_sha256": "sha256:aaa", "stance": "SECRET_STANCE_1"},
            {"claim_id": "c2", "material_sha256": "sha256:bbb", "stance": "SECRET_STANCE_2"},
        ],
    )
    assert count == 2
    # Even explicit per-call allow_disk_staging=True cannot override manager-level False (fail-closed!)
    count2 = vault.append_raw_claims(
        uid,
        [{"claim_id": "c3", "material_sha256": "sha256:ccc", "stance": "SECRET_STANCE_3"}],
        allow_disk_staging=True,
    )
    assert count2 == 3
    claims = vault.read_raw_claims(uid)
    assert [c["claim_id"] for c in claims] == ["c1", "c2", "c3"]
    assert vault.completed_material_digests(uid) == {"sha256:aaa", "sha256:bbb", "sha256:ccc"}

    rel = vault.record_release(uid, version="1.0.0", draft_doc={"secret": "draft"})
    assert rel["disk_staging_disabled"] is True
    assert rel["release_draft_file"] is None
    assert not (vault_root / uid).exists()
    _assert_no_plaintext_files_on_disk(vault_root)

    # 2. Normal manager still blocks archive_sources if any material is marked locked/encrypted/protected
    normal_vault = MasterVaultManager(root=vault_root, allow_disk_staging=True)
    for locked_flag in ({"protected": True}, {"locked": True}, {"encrypted": True}, {"asset_id": "kdna:me:diary"}):
        assert normal_vault.archive_sources("locked-mat-uid", [{"unit_id": "u-lock", "original_text": "SECRET", **locked_flag}]) == []
    _assert_no_plaintext_files_on_disk(vault_root)

    # 3. Fail closed if pre-existing plaintext staging/raw_claims.jsonl exists under private session!
    stale_staging = vault_root / uid / "staging" / "raw_claims.jsonl"
    stale_staging.parent.mkdir(parents=True, exist_ok=True)
    stale_staging.write_text('{"claim_id":"stale"}\n', encoding="utf-8")

    with pytest.raises(PrivateStagingBlockedError) as exc_info:
        vault.append_raw_claims(uid, [{"claim_id": "c4", "stance": "x"}])
    assert exc_info.value.code == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS"

    with pytest.raises(PrivateStagingBlockedError) as exc_info2:
        vault.read_raw_claims(uid)
    assert exc_info2.value.code == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS"

    with pytest.raises(PrivateStagingBlockedError) as exc_info3:
        vault.completed_material_digests(uid)
    assert exc_info3.value.code == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS"

    # 4. Fail closed if pre-existing plaintext sources/*.txt exists under private session!
    stale_staging.unlink()
    stale_src = vault_root / uid / "sources" / "u1.txt"
    stale_src.parent.mkdir(parents=True, exist_ok=True)
    stale_src.write_text("LEAKED_SOURCE_TEXT", encoding="utf-8")
    with pytest.raises(PrivateStagingBlockedError) as exc_info4:
        vault.assert_no_plaintext_staging(uid)
    assert exc_info4.value.code == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS"


def test_map_reduce_private_and_locked_materials_zero_disk_staging_vs_normal_checkpoint(tmp_path: Path) -> None:
    filler = "这是一段用于测试私密锻造零明文落盘不变量的详细语料记录，包含关键边界与反例约束。" * 60

    def _make_materials(extra: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        mats = []
        for idx in range(5):
            m = {
                "material_id": f"m-{idx}",
                "source_id": f"src-{idx}",
                "title": f"doc-{idx}.md",
                "origin": "paste",
                "ownership": "works",
                "original_text": f"规则 {idx} 必须先核验边界，禁止在未复核时直接放行。例外：仅紧急演练除外。\n{filler}",
            }
            if extra and idx == 0:
                m.update(extra)
            mats.append(m)
        return mats

    # Case A: private_forging=True -> full Map-Reduce succeeds in RAM with ZERO files on disk
    priv_root = tmp_path / "vault-private"
    priv_vault = MasterVaultManager(root=priv_root)
    priv_session = {
        "draft_id": "draft-priv-1",
        "language": "zh",
        "title": "私密资产",
        "domain": "ops",
        "private_forging": True,
        "materials": _make_materials(),
        "messages": [],
    }
    assert should_allow_disk_staging(priv_session) is False
    res1 = run_map_reduce_corpus(priv_session, vault=priv_vault, asset_uid="priv-uid-1")
    assert res1["ok"] is True
    assert res1["ran"] is True
    assert res1["disk_staging_disabled"] is True
    assert res1["raw_claims_path"] is None
    assert res1["total_claims"] >= 5
    assert len(res1["topics"]) >= 1
    assert not (priv_root / "priv-uid-1").exists()
    _assert_no_plaintext_files_on_disk(priv_root)

    # Second call on the same in-memory vault resumes from RAM without touching disk!
    res2 = run_map_reduce_corpus(priv_session, vault=priv_vault, asset_uid="priv-uid-1")
    assert res2["ok"] is True
    assert res2["mapped_material_count"] == 0
    assert res2["resumed_material_count"] == 5
    assert res2["disk_staging_disabled"] is True
    _assert_no_plaintext_files_on_disk(priv_root)

    # Case B: locked/encrypted material WITHOUT session.private_forging -> ALSO forces RAM-only!
    for lock_attr in ({"locked": True}, {"encrypted": True}, {"protected": True}, {"asset_id": "kdna:me:secret"}):
        lock_root = tmp_path / f"vault-lock-{next(iter(lock_attr))}"
        lock_vault = MasterVaultManager(root=lock_root)
        lock_session = {
            "draft_id": "draft-lock-1",
            "language": "zh",
            "title": "加密材料资产",
            "domain": "ops",
            "materials": _make_materials(lock_attr),
            "messages": [],
        }
        r_lock = run_map_reduce_corpus(lock_session, vault=lock_vault, asset_uid="lock-uid-1")
        assert r_lock["ok"] is True
        assert r_lock["ran"] is True
        assert r_lock["disk_staging_disabled"] is True
        assert r_lock["raw_claims_path"] is None
        assert r_lock["total_claims"] >= 5
        _assert_no_plaintext_files_on_disk(lock_root)

    # Case C: Pre-existing plaintext staging/raw_claims.jsonl under private session -> FAILS CLOSED!
    stale_root = tmp_path / "vault-stale"
    stale_vault = MasterVaultManager(root=stale_root)
    stale_file = stale_root / "stale-uid" / "staging" / "raw_claims.jsonl"
    stale_file.parent.mkdir(parents=True, exist_ok=True)
    stale_file.write_text('{"claim_id":"old-plaintext"}\n', encoding="utf-8")
    with pytest.raises(PrivateStagingBlockedError) as exc_stale:
        run_map_reduce_corpus(priv_session, vault=stale_vault, asset_uid="stale-uid")
    assert exc_stale.value.code == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS"

    # Case D: Normal unprotected session STILL checkpoints to disk and resumes across fresh vault instances!
    norm_root = tmp_path / "vault-normal"
    norm_vault = MasterVaultManager(root=norm_root)
    norm_session = {
        "draft_id": "draft-norm-1",
        "language": "zh",
        "title": "公开规范",
        "domain": "ops",
        "materials": _make_materials(),
        "messages": [],
    }
    assert should_allow_disk_staging(norm_session) is True
    nr1 = run_map_reduce_corpus(norm_session, vault=norm_vault, asset_uid="norm-uid-1")
    assert nr1["ok"] is True
    assert nr1["ran"] is True
    assert nr1["disk_staging_disabled"] is False
    assert nr1["raw_claims_path"] is not None
    assert Path(nr1["raw_claims_path"]).is_file()
    assert list((norm_root / "norm-uid-1" / "sources").glob("*.txt"))

    # Fresh vault instance resumes seamlessly from disk checkpoint
    nr2 = run_map_reduce_corpus(norm_session, vault=MasterVaultManager(root=norm_root), asset_uid="norm-uid-1")
    assert nr2["mapped_material_count"] == 0
    assert nr2["resumed_material_count"] == 5


def test_studio_routes_private_forging_zero_plaintext_staging_and_fail_closed_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspaces_dir = tmp_path / "kdna-workspaces"
    monkeypatch.setenv("COWORKER_KDNA_WORKSPACES_DIR", str(workspaces_dir))

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    class _LocalMockManager:
        def __init__(self) -> None:
            self.data_dir = str(state_dir)
            self.model = "ollama:aikdna-forge:9b"
            self.secrets = None

        def forge_config(self) -> cfg_mod.ForgeConfig:
            return cfg_mod.ForgeConfig(forge_model="ollama:aikdna-forge:9b", forge_privacy_lock=True)

        def provider_complete(self, model: str, messages: Any, tools: Any = None, **kwargs: Any) -> AssistantTurn:
            # Return empty JSON so deterministic extractor grounds verbatim quotes offline.
            return AssistantTurn(text="{}")

    app = FastAPI()
    register_creation_studio_routes(app, manager=_LocalMockManager(), state_dir_override=state_dir)
    client = TestClient(app)

    # 1. Create private_forging session and ingest 5 large materials
    created = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "materials",
            "title": "私密锻造端到端校验",
            "domain": "private-ops",
            "language": "zh",
            "private_forging": True,
        },
    )
    assert created.status_code == 200
    draft_id = created.json()["session"]["draft_id"]
    assert created.json()["session"]["private_forging"] is True

    filler = "私密内部记录正文用于触发大语料映射并校验全链路零明文落盘。" * 60
    for idx in range(5):
        m_resp = client.post(
            f"/v1/kdna/studio/sessions/{draft_id}/materials",
            json={
                "title": f"secret-{idx}.md",
                "ownership": "works",
                "origin": "paste",
                "text": f"私密规则 {idx} 必须先在本地验证，严禁把未加密草稿落盘。例外：显式公开演示除外。\n{filler}",
            },
        )
        assert m_resp.status_code == 200

    # 2. Run /map-reduce -> /stage-a/generate -> /stage-a/lock -> /stage-b/triage: ZERO plaintext files on disk!
    mr_resp = client.post(f"/v1/kdna/studio/sessions/{draft_id}/map-reduce", json={"force": True})
    assert mr_resp.status_code == 200, mr_resp.text
    mr_data = mr_resp.json()
    assert mr_data["ok"] is True
    assert mr_data["disk_staging_disabled"] is True
    assert mr_data["raw_claims_path"] is None
    assert mr_data["total_claims"] >= 5
    _assert_no_plaintext_files_on_disk(workspaces_dir)

    sa_resp = client.post(f"/v1/kdna/studio/sessions/{draft_id}/stage-a/generate", json={})
    assert sa_resp.status_code == 200, sa_resp.text
    assert sa_resp.json()["map_reduce"]["disk_staging_disabled"] is True
    _assert_no_plaintext_files_on_disk(workspaces_dir)

    lock_resp = client.post(f"/v1/kdna/studio/sessions/{draft_id}/stage-a/lock", json={})
    assert lock_resp.status_code == 200, lock_resp.text
    assert lock_resp.json()["ok"] is True
    _assert_no_plaintext_files_on_disk(workspaces_dir)

    sb_resp = client.post(f"/v1/kdna/studio/sessions/{draft_id}/stage-b/triage", json={})
    assert sb_resp.status_code == 200, sb_resp.text
    assert sb_resp.json()["ok"] is True
    _assert_no_plaintext_files_on_disk(workspaces_dir)

    # 3. Plant a pre-existing plaintext staging/raw_claims.jsonl for this private session -> HTTP 409 fail-closed!
    derived_uid = derive_asset_uid(None, draft_id)
    planted = workspaces_dir / derived_uid / "staging" / "raw_claims.jsonl"
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text('{"claim_id":"planted-leak"}\n', encoding="utf-8")

    for endpoint in ("map-reduce", "stage-a/generate", "stage-a/lock", "stage-b/triage"):
        blocked = client.post(f"/v1/kdna/studio/sessions/{draft_id}/{endpoint}", json={})
        assert blocked.status_code == 409, f"{endpoint} failed to block stale plaintext staging: {blocked.status_code} {blocked.text}"
        assert blocked.json()["code"] == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS"

    # Also verify /publish fails closed BEFORE any compilation or library write when stale plaintext staging exists!
    store = CreationStudioStore(state_dir)
    sess = store.get_session(draft_id)
    assert sess is not None
    sess["judgments"] = [
        {
            "id": "j:priv1",
            "focus": "私密规则上线前如何校验？",
            "statement": "必须在本地完成零明文检查后再发布。",
            "applies_when": "发布私密判断资产前",
            "boundaries": "公开示例除外。",
            "adoption": "personal",
        }
    ]
    store.save_session(sess)
    pub_blocked = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/publish",
        json={"protect_password": "correct-horse-battery-99"},
    )
    assert pub_blocked.status_code == 409, pub_blocked.text
    assert pub_blocked.json()["code"] == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS"

    # 4. Ingesting a material with locked=True via REST latches session private_forging=True
    created2 = client.post(
        "/v1/kdna/studio/sessions",
        json={"starting_path": "materials", "title": "加密材料触发测试", "domain": "ops", "language": "zh"},
    ).json()
    d2 = created2["session"]["draft_id"]
    m_lock = client.post(
        f"/v1/kdna/studio/sessions/{d2}/materials",
        json={"title": "locked-doc.md", "text": "必须严格保护加密源材料明文。", "locked": True},
    )
    assert m_lock.status_code == 200
    assert m_lock.json()["session"]["private_forging"] is True
    mr_lock = client.post(f"/v1/kdna/studio/sessions/{d2}/map-reduce", json={"force": True})
    assert mr_lock.status_code == 200
    assert mr_lock.json()["disk_staging_disabled"] is True
    assert mr_lock.json()["raw_claims_path"] is None
    assert not (workspaces_dir / derive_asset_uid(None, d2)).exists()


def test_direct_service_functions_private_forging_zero_disk_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspaces_dir = tmp_path / "svc-workspaces"
    monkeypatch.setenv("COWORKER_KDNA_WORKSPACES_DIR", str(workspaces_dir))
    store = CreationStudioStore(tmp_path / "svc-state")

    res = create_studio_session(
        store,
        starting_path="materials",
        title="直调服务层私密测试",
        domain="ops",
        language="zh",
    )
    assert res["ok"] is True
    draft_id = res["session"]["draft_id"]
    sess = store.get_session(draft_id)
    assert sess is not None
    sess["private_forging"] = True
    store.save_session(sess)

    ingest_material(
        store,
        draft_id,
        title="private-note.md",
        text="所有私钥操作必须离线签名，严禁明文落盘。边界：测试环境虚拟密钥除外。",
    )
    mr = run_studio_map_reduce(store, draft_id, force=True)
    assert mr["ok"] is True
    assert mr["disk_staging_disabled"] is True
    assert mr["raw_claims_path"] is None
    assert mr["total_claims"] >= 1
    _assert_no_plaintext_files_on_disk(workspaces_dir)

    sa = generate_stage_a(store, draft_id, force_map_reduce=True)
    assert sa["ok"] is True
    assert sa["map_reduce"]["disk_staging_disabled"] is True
    _assert_no_plaintext_files_on_disk(workspaces_dir)

    locked = lock_stage_a(store, draft_id)
    assert locked["ok"] is True
    triaged = run_stage_b_triage(store, draft_id)
    assert triaged["ok"] is True
    _assert_no_plaintext_files_on_disk(workspaces_dir)

    # Plant stale plaintext staging -> direct Python publish_session raises fail-closed BEFORE side effects
    sess2 = store.get_session(draft_id)
    assert sess2 is not None
    sess2["judgments"][0]["adoption"] = "personal"
    store.save_session(sess2)
    planted = workspaces_dir / derive_asset_uid(None, draft_id) / "staging" / "raw_claims.jsonl"
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text('{"claim_id":"stale"}\n', encoding="utf-8")
    with pytest.raises(PrivateStagingBlockedError):
        publish_session(store, draft_id)


# --------------------------------------------------------------------------- #
# Part 3: Adversarial Audit Regression Suite (All 12 P0/P1/P2 Findings)
# --------------------------------------------------------------------------- #


def _pin_cli_if_available(monkeypatch: pytest.MonkeyPatch) -> bool:
    cli_js = (
        Path(__file__).resolve().parents[1]
        / "packaging"
        / "native-runtime"
        / "node_modules"
        / "@aikdna"
        / "kdna-cli"
        / "src"
        / "cli.js"
    )
    if cli_js.is_file():
        monkeypatch.setenv(kdna_native.ENV_CLI_JS, str(cli_js))
        return True
    return False


def test_audit_p0_publish_fails_closed_before_library_mutation_on_final_vault_uid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _pin_cli_if_available(monkeypatch):
        pytest.skip("requires bundled @aikdna/kdna-cli")
    workspaces_dir = tmp_path / "workspaces"
    monkeypatch.setenv("COWORKER_KDNA_WORKSPACES_DIR", str(workspaces_dir))
    store = CreationStudioStore(tmp_path / "state")
    lib = KdnaLibrary(tmp_path / "lib")

    created = create_studio_session(
        store,
        starting_path="interview",
        title="Secret Ops Policy",
        domain="ops",
        language="zh",
        private_forging=True,
    )
    draft_id = created["session"]["draft_id"]
    sess = store.get_session(draft_id)
    assert sess is not None
    sess["judgments"] = [
        {
            "id": "j:sec1",
            "focus": "私密策略上线前如何验收？",
            "statement": "必须在本地完成零明文核验后再发布。",
            "applies_when": "发布私密策略资产前",
            "boundaries": "公开演练除外。",
            "adoption": "personal",
        }
    ]
    store.save_session(sess)

    # Plant stale plaintext staging under the FINAL slug UID (`secret-ops-policy`), NOT `draft-<draft_id>`!
    stale_final = workspaces_dir / "secret-ops-policy" / "staging" / "raw_claims.jsonl"
    stale_final.parent.mkdir(parents=True, exist_ok=True)
    stale_final.write_text('{"claim_id":"stale-final"}\n', encoding="utf-8")

    assert lib.assets() == []
    with pytest.raises(PrivateStagingBlockedError) as exc_info:
        publish_session(store, draft_id, library=lib, protect_password="correct-horse-battery-99")
    assert exc_info.value.code == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS"
    # ZERO library side effects on fail-closed reject!
    assert lib.assets() == []
    after_sess = store.get_session(draft_id)
    assert after_sess is not None and after_sess.get("published_asset") is None


def test_audit_p0_post_protect_password_publish_latches_privacy_and_blocks_subsequent_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _pin_cli_if_available(monkeypatch):
        pytest.skip("requires bundled @aikdna/kdna-cli")
    workspaces_dir = tmp_path / "workspaces"
    monkeypatch.setenv("COWORKER_KDNA_WORKSPACES_DIR", str(workspaces_dir))
    store = CreationStudioStore(tmp_path / "state")
    lib = KdnaLibrary(tmp_path / "lib")

    # Initially unprotected session published with protect_password
    created = create_studio_session(
        store,
        starting_path="materials",
        title="Protected Continuity Policy",
        domain="ops",
        language="zh",
    )
    draft_id = created["session"]["draft_id"]
    ingest_material(store, draft_id, title="m1.md", text="所有核心凭证必须离线加密保存，严禁明文外泄。")
    sess = store.get_session(draft_id)
    assert sess is not None
    sess["judgments"] = [
        {
            "id": "j:cred",
            "focus": "核心凭证如何保管？",
            "statement": "必须离线加密保存，严禁明文落盘。",
            "applies_when": "管理生产凭证时",
            "boundaries": "测试环境虚拟密钥除外。",
            "adoption": "personal",
        }
    ]
    store.save_session(sess)

    pub = publish_session(store, draft_id, library=lib, protect_password="correct-horse-battery-99")
    assert pub["ok"] is True
    assert pub["protected"] is True
    assert pub["disk_staging_disabled"] is True
    _assert_no_plaintext_files_on_disk(workspaces_dir)

    reloaded = store.get_session(draft_id)
    assert reloaded is not None
    assert reloaded.get("private_forging") is True
    assert should_allow_disk_staging(reloaded) is False

    # Subsequent Map-Reduce on this same session MUST stay strictly RAM-only (zero disk writes!)
    mr = run_studio_map_reduce(store, draft_id, force=True)
    assert mr["ok"] is True
    assert mr["disk_staging_disabled"] is True
    assert mr["raw_claims_path"] is None
    _assert_no_plaintext_files_on_disk(workspaces_dir)


def test_audit_p0_private_revise_and_from_sessions_and_voice_audio_and_materials_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _pin_cli_if_available(monkeypatch):
        pytest.skip("requires bundled @aikdna/kdna-cli")
    workspaces_dir = tmp_path / "workspaces"
    monkeypatch.setenv("COWORKER_KDNA_WORKSPACES_DIR", str(workspaces_dir))
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    lib = KdnaLibrary(tmp_path / "lib")
    store = CreationStudioStore(state_dir)

    class _MockMgr:
        def __init__(self) -> None:
            self.data_dir = str(state_dir)
            self.model = "ollama:aikdna-forge:9b"
            self.secrets = None

        def forge_config(self) -> cfg_mod.ForgeConfig:
            return cfg_mod.ForgeConfig(forge_model="ollama:aikdna-forge:9b", forge_privacy_lock=True)

        def provider_complete(self, model: str, messages: Any, tools: Any = None, **kwargs: Any) -> AssistantTurn:
            return AssistantTurn(text="{}")

    app = FastAPI()
    register_creation_studio_routes(app, manager=_MockMgr(), library_provider=lambda: lib, state_dir_override=state_dir)
    client = TestClient(app)

    # 1. Publish a normal unprotected asset WITH audio & sources into Master Vault
    base_res = client.post(
        "/v1/kdna/studio/sessions",
        json={"starting_path": "materials", "title": "Base Work", "domain": "ops", "language": "zh"},
    ).json()
    base_id = base_res["session"]["draft_id"]
    audio_bytes = b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A isombase-clip"
    store.save_audio(base_id, audio_bytes, ext="m4a", duration_ms=1000)
    ingest_material(store, base_id, title="base.md", text="基础公开规范：发布前必须验证回滚脚本。")
    bs = store.get_session(base_id)
    assert bs is not None
    bs["judgments"] = [
        {
            "id": "j:base",
            "focus": "发布前如何验回滚？",
            "statement": "必须先演练回滚脚本。",
            "applies_when": "常规发布前",
            "boundaries": "无状态静态页除外。",
            "adoption": "personal",
        }
    ]
    store.save_session(bs)
    base_pub = publish_session(store, base_id, library=lib)
    assert base_pub["ok"] is True
    assert base_pub["vault_uid"]

    # P0 #3: Revise with private_forging=True MUST NOT attach vault_uid or restore plaintext audio to disk!
    priv_rev = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "revise_or_derive",
            "source_asset_id": base_pub["asset_id"],
            "revision_mode": "revise",
            "private_forging": True,
        },
    ).json()
    assert priv_rev["ok"] is True
    priv_rev_sess = priv_rev["session"]
    assert priv_rev_sess.get("private_forging") is True
    assert not priv_rev_sess.get("vault_uid")
    assert not store.audio_dir(priv_rev_sess["draft_id"]).exists()

    # P0 #4: POST /v1/kdna/create/from-sessions with private_forging=True persists lock & keeps Map-Reduce in RAM!
    from_sess = client.post(
        "/v1/kdna/create/from-sessions",
        json={
            "session_ids": ["s1"],
            "private_forging": True,
            "records": {
                "s1": {
                    "session_id": "s1",
                    "title": "Secret Work Session",
                    "messages": [{"role": "user", "content": "严禁泄露客户私有数据，必须仅在本地处理。"}],
                }
            },
        },
    ).json()
    assert from_sess["ok"] is True
    fs_id = from_sess["session"]["draft_id"]
    assert from_sess["session"].get("private_forging") is True
    mr_fs = run_studio_map_reduce(store, fs_id, force=True)
    assert mr_fs["disk_staging_disabled"] is True
    assert mr_fs["raw_claims_path"] is None
    assert not (workspaces_dir / derive_asset_uid(None, fs_id)).exists()

    # P1 #5: Direct CreationAgent.run_turn with voice.private=True preserves msg.private & latches session!
    v_sess = create_studio_session(store, starting_path="interview", title="Voice Private", domain="ops", language="zh")
    v_id = v_sess["session"]["draft_id"]
    agent = CreationAgent(store, complete=lambda *_a, **_kw: AssistantTurn(text="收到，已记下。"), model="mock")
    agent.run_turn(v_id, voice={"raw_text": "这是私密语音规则：严禁明文落盘。", "private": True})
    v_after = store.get_session(v_id)
    assert v_after is not None
    assert v_after.get("private_forging") is True
    assert any(m.get("private") is True for m in v_after["messages"])
    assert should_allow_disk_staging(v_after) is False

    # P1 #6: POST /audio under private_forging=True stores strictly in RAM (zero files on disk) & plays back!
    import base64

    aud_resp = client.post(
        f"/v1/kdna/studio/sessions/{v_id}/audio",
        json={"audio_b64": base64.b64encode(audio_bytes).decode("ascii"), "ext": "m4a", "duration_ms": 2000},
    )
    assert aud_resp.status_code == 200
    aud_data = aud_resp.json()
    assert aud_data["disk_staging_disabled"] is True
    assert not store.audio_dir(v_id).exists()
    play_resp = client.get(f"/v1/kdna/studio/sessions/{v_id}/audio/{aud_data['audio_id']}")
    assert play_resp.status_code == 200
    assert play_resp.content == audio_bytes

    # MasterVaultManager.assert_no_plaintext_staging ALSO detects releases/*.draft.json & audio/*.m4a
    v_check = MasterVaultManager(root=tmp_path / "vault-4surface", allow_disk_staging=False)
    rel_file = tmp_path / "vault-4surface" / "u-rel" / "releases" / "v1.0.0.draft.json"
    rel_file.parent.mkdir(parents=True, exist_ok=True)
    rel_file.write_text('{"secret":true}\n', encoding="utf-8")
    with pytest.raises(PrivateStagingBlockedError):
        v_check.assert_no_plaintext_staging("u-rel")
    aud_file = tmp_path / "vault-4surface" / "u-aud" / "audio" / "clip.m4a"
    aud_file.parent.mkdir(parents=True, exist_ok=True)
    aud_file.write_bytes(b"secret-audio")
    with pytest.raises(PrivateStagingBlockedError):
        v_check.assert_no_plaintext_staging("u-aud")

    # P1 #7: studio_add_materials does NOT corrupt prior public material & supports multipart privacy flags!
    mix_id = client.post(
        "/v1/kdna/studio/sessions",
        json={"starting_path": "materials", "title": "Mixed", "domain": "ops", "language": "zh"},
    ).json()["session"]["draft_id"]
    client.post(f"/v1/kdna/studio/sessions/{mix_id}/materials", json={"title": "public.md", "text": "公开说明文档。"})
    m2 = client.post(
        f"/v1/kdna/studio/sessions/{mix_id}/materials",
        json={"title": "secret.md", "text": "机密补充文档。", "locked": True},
    ).json()
    mats = m2["session"]["materials"]
    pub_mat = next(m for m in mats if m["title"] == "public.md")
    sec_mat = next(m for m in mats if m["title"] == "secret.md")
    assert pub_mat.get("locked") is not True
    assert sec_mat.get("locked") is True
    assert m2["session"].get("private_forging") is True

    mp_id = client.post(
        "/v1/kdna/studio/sessions",
        json={"starting_path": "materials", "title": "Multipart Priv", "domain": "ops", "language": "zh"},
    ).json()["session"]["draft_id"]
    mp_resp = client.post(
        f"/v1/kdna/studio/sessions/{mp_id}/materials",
        data={"is_protected": "true", "allow_disk_staging": "false", "requires_passphrase": "true", "text": "加密上传内容。"},
        files={"file": ("enc.txt", b"encrypted source content", "text/plain")},
    )
    assert mp_resp.status_code == 200
    assert mp_resp.json()["session"].get("private_forging") is True
    assert should_allow_disk_staging(mp_resp.json()["session"]) is False

    # P1 #8: iterate_from_vault fallback path with source_passphrase fails closed if vault has plaintext!
    empty_lib = KdnaLibrary(tmp_path / "empty-lib")
    with pytest.raises(PrivateStagingBlockedError):
        iterate_from_vault(store, base_pub["vault_uid"], library=empty_lib, source_passphrase="my-secret-pass")

    # P1/P2 #11: Persisted kdna:me:* feedback proposal latches private_forging on BOTH unfiltered REST and direct call!
    import json as _json

    proposals_path = state_dir / "kdna_feedback_proposals.json"
    proposals_path.write_text(
        _json.dumps(
            {
                "version": 1,
                "proposals": [
                    {
                        "proposal_id": "prop-me-1",
                        "status": "pending",
                        "target_asset": {"asset_id": "kdna:me:diary"},
                        "feedback_text": "个人私有记忆纠偏：严禁把私密草稿落盘到共享目录。",
                        "draft": {
                            "focus": "私密草稿应如何处理？",
                            "statement": "必须仅在内存处理，严禁明文落盘。",
                            "boundaries": "显式公开文档除外。",
                        },
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # Path A: Unfiltered REST POST /materials/feedback (json={}) imports prop-me-1 -> latches private_forging!
    fb_id = client.post(
        "/v1/kdna/studio/sessions",
        json={"starting_path": "materials", "title": "Feedback Priv REST", "domain": "ops", "language": "zh"},
    ).json()["session"]["draft_id"]
    fb_resp = client.post(f"/v1/kdna/studio/sessions/{fb_id}/materials/feedback", json={})
    assert fb_resp.status_code == 200
    fb_data = fb_resp.json()
    assert fb_data["imported_count"] == 1
    assert fb_data["session"].get("private_forging") is True
    assert should_allow_disk_staging(fb_data["session"]) is False
    mr_fb_a = run_studio_map_reduce(store, fb_id, force=True)
    assert mr_fb_a["disk_staging_disabled"] is True
    assert not (workspaces_dir / derive_asset_uid(None, fb_id)).exists()

    # Path B: Direct Python ingest_feedback_materials(..., asset_id="kdna:me:diary") -> latches & zero disk writes!
    fb_id2 = create_studio_session(store, starting_path="materials", title="Feedback Priv Direct")["session"]["draft_id"]
    fb_direct = ingest_feedback_materials(store, fb_id2, asset_id="kdna:me:diary")
    assert fb_direct["ok"] is True
    assert fb_direct["imported_count"] == 1
    assert fb_direct["session"].get("private_forging") is True
    assert should_allow_disk_staging(fb_direct["session"]) is False
    mr_fb_b = run_studio_map_reduce(store, fb_id2, force=True)
    assert mr_fb_b["disk_staging_disabled"] is True
    assert not (workspaces_dir / derive_asset_uid(None, fb_id2)).exists()

    # P2 #12: lock_stage_a fails closed BEFORE invoking LLM when stale plaintext staging exists!
    llm_called = []
    ls_id = create_studio_session(store, starting_path="materials", title="Lock Precheck", private_forging=True)["session"]["draft_id"]
    stale_ls = workspaces_dir / derive_asset_uid(None, ls_id) / "staging" / "raw_claims.jsonl"
    stale_ls.parent.mkdir(parents=True, exist_ok=True)
    stale_ls.write_text('{"claim_id":"stale"}\n', encoding="utf-8")
    with pytest.raises(PrivateStagingBlockedError):
        lock_stage_a(store, ls_id, complete=lambda *a, **kw: llm_called.append(True), model="mock")
    assert llm_called == []


def test_audit_p1_p2_quality_contract_lint_core_parity_and_defensive_inputs() -> None:
    # P1 #9: ZH trigger extraction preserves multi-char domain nouns (`配置文件`, `数据备份`, `文件`, `备份`, `证据`, `数据库变更`, `会议功能`)
    dropped = qc.extract_dropped_trigger_terms("不要把配置文件和数据备份直接放进公共目录")
    assert "配置文件" in dropped
    assert "数据备份" in dropped
    assert "配置文" not in dropped
    assert "数据备" not in dropped
    dropped_edge = qc.extract_dropped_trigger_terms("涉及数据变更与会议功能")
    assert "数据变更" in dropped_edge
    assert "会议功能" in dropped_edge

    trunc = qc.evaluate_when_routing_diagnostics(
        [
            {
                "id": "j:zh-nouns",
                "focus": "配置如何防护？",
                "applies_when": "在日常团队协作、周会同步和跨部门项目联调常规推进过程中，涉及文件和备份与证据",
            }
        ]
    )
    assert any(d["code"] == "KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER" for d in trunc)
    hit = next(d for d in trunc if d["code"] == "KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER")
    assert any(w in hit["dropped_terms"] for w in ("文件", "备份", "证据"))

    # P1 #10 Rule 2: ZH declarative statement with `？` -> statement_with_question_mark
    r2 = qc.check_focus_craft("数据库变更上线前先做回滚演练？", lang_hint="zh")
    assert any(f["rule_id"] == "no_imperative_question" and f["reason"] == "statement_with_question_mark" for f in r2)

    # P1 #10 Rule 5: Legitimate compound boundaries (`在在线`, `把把握`) do NOT false-positive, real typos DO!
    assert qc.check_focus_craft("核心服务在在线扩容前如何评估容量？", lang_hint="zh") == []
    assert qc.check_focus_craft("团队评审时如何把把握好反馈节奏？", lang_hint="zh") == []
    r5_bad = qc.check_focus_craft("这是的的规则应该怎么写？", lang_hint="zh")
    assert any(f["rule_id"] == "no_repeated_substring_or_typo" for f in r5_bad)

    # P1 #10 Rule 6: EN comma-clause qa_polarity_consistency matches lint-core.js
    assert (
        qc.check_focus_craft(
            "When an incident occurs, should we halt releases?",
            lang_hint="en",
            statement="No. Continue canary checks until error budget triggers.",
        )
        == []
    )
    r6_bad = qc.check_focus_craft(
        "During an incident, how should we triage alerts?",
        lang_hint="en",
        statement="Yes. Triage by customer impact first.",
    )
    assert any(f["rule_id"] == "qa_polarity_consistency" for f in r6_bad)

    # P1 #10 Rule 7 (internal ID leak + soft non-tech domain jargon + boilerplate in example) + compiled highest_question
    soft_asset = {
        "title": "日常人际沟通品味",
        "domain": "人际沟通",
        "language": "zh",
        "payload": {
            "highest_question": {"state": "provided", "value": "人际沟通里守住分寸的声明。"},
            "judgments": [
                {
                    "id": "j:eval_tone",
                    "focus": "对方情绪激动时如何回应？",
                    "statement": "先接住对方的感受，严禁立刻讲道理，也不要急着核实所有细节。",
                    "applies_when": "面对情绪激动的沟通对象时",
                    "boundaries": "不要把用户当成工单对象，也要尊重用户当下的处境。",
                    "example": {"context": "说明性情境：朋友抱怨工作压力大。"},
                }
            ],
        },
    }
    res = qc.check_asset_craft(soft_asset)
    warn_reasons = {w.get("reason") for w in res["warnings"]}
    assert "missing_question_mark" in warn_reasons
    assert "internal_eval_id_token" in warn_reasons
    assert "boilerplate_template_prefix" in warn_reasons
    assert "domain_register_jargon_yonghu" in warn_reasons
    assert "domain_register_jargon_yanjin" in warn_reasons
    assert "domain_register_jargon_heshi" in warn_reasons

    # Round-2 P2: exceptions[*].statement and shared_declarations[*].statement MUST NOT be skipped by core-field filter!
    nested_stmt_asset = {
        "language": "zh",
        "shared_declarations": [
            {"id": "sd:1", "kind": "worldview", "statement": "说明性情境：这是的的共享声明。"}
        ],
        "judgments": [
            {
                "id": "j:exc-check",
                "focus": "发布前如何处理例外窗口？",
                "statement": "核心发布必须走完整审批流程。",
                "applies_when": "常规线上发布前",
                "boundaries": "仅限生产主干分支。",
                "exceptions": [{"when": "演练窗口", "statement": "说明性情境：这是的的例外语句。"}],
            }
        ],
    }
    nested_res = qc.check_asset_craft(nested_stmt_asset)
    err_fields = {e.get("field") for e in nested_res["errors"]}
    warn_fields = {w.get("field") for w in nested_res["warnings"] if w.get("reason") == "boilerplate_template_prefix"}
    assert "shared_declarations[0].statement" in err_fields
    assert "judgments[0].exceptions[0].statement" in err_fields
    assert "shared_declarations[0].statement" in warn_fields
    assert "judgments[0].exceptions[0].statement" in warn_fields

    # P2 #12: Non-string & bool defensive handling never crashes or treats bool as int=1
    assert qc.weighted_focus_units(123) == 0
    assert qc.normalize_focus_for_sim(None) == ""
    assert qc.clip_when_cue("a b c d e", max_units=True) == "a b c d e"
    assert qc.compute_when_truncation(123, 456) == {"truncated": False, "truncated_tail": ""}
    assert qc.extract_dropped_trigger_terms(123, 456, 789) == []
    assert qc.extract_when_weighted_units(123) == {"raw": "", "units": []}
    assert qc.evaluate_when_routing_diagnostics([{"id": "j:1", "focus": "Why?", "when": 123}]) == []
    assert qc.check_asset_craft(None)["status"] == "clean"

    # 0.49.1 parity: CJK 0.5 when weight + quoted 的的不休 pun + natural Chinese 核实/严禁/用户 precision
    assert qc.catalog_when_weighted_units("高压交谈现场需要收束杂乱思绪、事前准备时使用。") == 10.5
    assert qc.clip_when_cue("高压交谈现场需要收束杂乱思绪、事前准备时使用。") == "高压交谈现场需要收束杂乱思绪、事前准备时使用。"
    clean_interpersonal = {
        "title": "日常沟通指南",
        "domain": "人际沟通",
        "language": "zh",
        "judgments": [
            {
                "id": "j:natural",
                "focus": "陌生对话中不确定对方身份或事实时如何把握分寸？",
                "statement": "单凭对话无法核实身份，也不把未经核实的猜测当成定论；拆掉“的的不休”的译文腔。",
                "applies_when": "面对线索不足、尚需核实客观事实的沟通场景时",
                "boundaries": "真实对话中不要动辄把身边亲友称为「用户」或甩出「严禁」之类的冷硬官话。",
            }
        ],
    }
    clean_res = qc.check_asset_craft(clean_interpersonal)
    assert clean_res["error_count"] == 0, clean_res["errors"]
    clean_reasons = {w.get("reason") for w in clean_res["warnings"]}
    assert "domain_register_jargon_heshi" not in clean_reasons
    assert "domain_register_jargon_yanjin" not in clean_reasons
    assert "domain_register_jargon_yonghu" not in clean_reasons


