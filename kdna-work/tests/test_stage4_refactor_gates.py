"""Stage 4 regression gates for KDNA Work creation and consumption refactors.

Covers all 6 mandatory proofs:
  1. Single-source ``quality-contract.json`` SHA-256 parity with sibling ``kdna``.
  2. Zero mechanical character slicing on Stage A >25-char Chinese ``focus``
     and >60-char Chinese single-sentence interview replies.
  3. Zero fabricated ``relationships`` and zero injected jargon ``value_order``
     when offline / LLM returns empty structure.
  4. ``auto_ready_clear`` defaults to ``False`` across graph, studio, and routes.
  5. ``kdna_injection.py`` retains ``related_judgments``, ``conflict``/``qualify``
     brake edges, and per-judgment ``boundaries``/``exceptions``/``misuse``,
     and reads small assets (<=25 judgments, <=32 KiB) via single-step full read
     without silent 2-char bigram drops.
  6. ``kdna_core.load()`` passes ``password`` through to real encrypted ``0.6.0``
     ``.kdna`` files (no password and wrong password fail closed; right password
     decrypts statement and brakes).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker import kdna_creation_studio as studio
from coworker import kdna_injection as injection
from coworker import kdna_quality_contract as qc
from coworker import kdna_studio_corpus as corpus
from coworker import kdna_studio_graph as graph
from coworker import kdna_studio_sandbox as sandbox
from coworker.server import app as server_app
from coworker.server.creation_studio_routes import register_creation_studio_routes
from coworker.tools import kdna_authoring as authoring
from coworker.tools import kdna_core as core
from coworker.tools import kdna_native as native

REPO_ROOT = Path(__file__).resolve().parents[2]
SIBLING_QC = REPO_ROOT.parent / "kdna" / "schema" / "quality-contract.json"
MIRROR_QC = REPO_ROOT / "kdna-work" / "coworker" / "data" / "quality-contract.json"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_01_single_source_quality_contract_sha256_parity() -> None:
    assert MIRROR_QC.is_file()
    loaded = qc.load_quality_contract()
    assert loaded["schema"] == "kdna.quality-contract/1"
    assert loaded["focus_limits"]["zh"]["error_above_units"] == 38
    assert loaded["focus_limits"]["zh"]["max_chars"] == 64
    assert loaded["focus_limits"]["en"]["error_above_words"] == 24
    assert loaded["focus_limits"]["en"]["error_above_chars"] == 150
    if SIBLING_QC.is_file():
        assert _sha256(MIRROR_QC) == _sha256(SIBLING_QC)


def test_02_zero_mechanical_chinese_truncation() -> None:
    long_focus = "当核心架构升级和紧急线上故障抢占同一批开发人力且必须保证数据零丢失时究竟应当怎样确定先后顺序？"
    assert len(long_focus) > 25
    assert graph._short_focus(long_focus, "zh") == long_focus

    long_single_q = (
        "你在上次面对跨部门需求不断插队而且核心骨干同时请假的复杂项目节点时，"
        "最终是根据哪一条最真实的经验判断决定先暂停新功能并守住交付底线的呢？"
    )
    assert len(long_single_q) > 60
    assert studio.enforce_concise_interview_reply(long_single_q, lang="zh") == long_single_q

    # Multi-sentence input still keeps only 1st complete question without chopping inside it.
    multi = f"好的我明白了你的顾虑。{long_single_q} 另外你还想补充团队分工吗？"
    assert studio.enforce_concise_interview_reply(multi, lang="zh") == long_single_q

    # Deterministic corpus fallback must not slice [:18] or wrap in templated questions.
    claims = corpus._deterministic_extract_claims_from_chunk(
        "关于非常长的中文主题标题超过了十八个字而且完全不应被机械砍断：必须保留完整语义边界才能方便作者自己改写。",
        unit_id="u1",
        material_id="m1",
        material_sha256="abc",
        source_ref="src:m1",
        title="超长示例文档名称测试不应该被截断",
        authority_rank=1,
        lang="zh",
    )
    assert claims
    assert claims[0]["focus_needs_authoring"] is True
    assert "关于「" not in claims[0]["focus_hint"]
    assert "涉及「" not in claims[0]["applies_when"]


def test_03_zero_fabricated_edges_and_value_order_offline() -> None:
    session = {
        "draft_id": "d-offline",
        "language": "zh",
        "tier": 2,
        "title": "离线空边验证",
        "judgments": [
            {
                "id": "j:a",
                "focus": "常规功能发布前要做什么？",
                "statement": "先跑完关键回归测试。",
                "boundaries": "只适用于非紧急变更。",
                "adoption": "pending",
            },
            {
                "id": "j:b",
                "focus": "紧急故障发生时先做什么？",
                "statement": "先回滚止血。",
                "has_conflict": True,
                "adoption": "pending",
            },
        ],
        "stage_a_blueprint": {
            "status": "draft",
            "selected_tier": 2,
            "topics": [
                {"topic_id": "t-a", "judgment_id": "j:a", "focus": "常规功能发布前要做什么？", "stance": "先跑完关键回归测试。"},
                {"topic_id": "t-b", "judgment_id": "j:b", "focus": "紧急故障发生时先做什么？", "stance": "先回滚止血。"},
            ],
        },
        "relationships": [],
        "value_order": [],
    }
    graph.expand_locked_stage_a_into_session(session, complete=None, model="")
    assert session["relationships"] == []
    assert session["value_order"] == []


def test_04_auto_ready_clear_defaults_false_everywhere(tmp_path: Path) -> None:
    assert inspect.signature(graph.compute_stage_b_triage).parameters["auto_ready_clear"].default is False
    assert inspect.signature(studio.lock_stage_a).parameters["auto_ready_clear"].default is False
    assert inspect.signature(studio.run_stage_b_triage).parameters["auto_ready_clear"].default is False

    store = studio.CreationStudioStore(tmp_path)
    try:
        created = studio.create_studio_session(store, starting_path="interview", language="zh", title="测试")
        sess = created["session"] if isinstance(created, dict) and isinstance(created.get("session"), dict) else created
        sess["judgments"] = [
            {
                "id": "j:clean",
                "focus": "开头先给结论还是先讲处境？",
                "statement": "先给核心结论。",
                "boundaries": "不含悬疑叙事。",
                "applies_when": "分析型写作",
                "adoption": "pending",
                "quotes": [],
                "quote_verified": True,
            }
        ]
        store.save_session(sess)
        res = studio.run_stage_b_triage(store, sess["draft_id"])
        assert res["ok"] is True
        saved_j = res["session"]["judgments"][0]
        assert saved_j["adoption"] == "pending"

        # FastAPI route must also default auto_ready_clear to False
        class _DummyManager:
            model = ""
            provider_complete = None
            data_dir = tmp_path

        from fastapi import FastAPI

        fastapi_app = FastAPI()
        register_creation_studio_routes(fastapi_app, _DummyManager(), state_dir_override=tmp_path)
        _ = server_app  # keep import validated
        client = TestClient(fastapi_app)
        resp = client.post(f"/v1/kdna/studio/sessions/{sess['draft_id']}/stage-b/triage", json={})
        assert resp.status_code == 200
        assert resp.json()["session"]["judgments"][0]["adoption"] == "pending"
    finally:
        store.close()


def test_05_injection_preserves_brakes_and_reads_small_assets_full(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # (a) _compact_view_to_compact_dict + render_compact_block preserve Tier-0 safety floor
    exact_res = {
        "ok": True,
        "declarations": {"boundaries": ["资产级硬边界不可越过"], "misuse": ["禁止无证据外推"]},
        "judgments": [
            {
                "id": "j:deploy",
                "focus": "常规变更何时可以上线？",
                "body": {
                    "core_expression": {"statement": "先通过核心测试再灰度发布。" + ("冗余背景说明" * 80)},
                    "boundaries": {"value": [{"statement": "单条边界：高危数据库变更除外"}]},
                    "exceptions": {"value": [{"when": {"statement": "正在发生严重故障"}, "statement": "允许先止血回滚", "effect": {"kind": "replace_limit"}}]},
                    "misuse": {"value": [{"statement": "不得跳过事后复盘"}]},
                },
            }
        ],
        "related_judgments": [
            {
                "id": "j:rollback",
                "focus": "故障时如何止血？",
                "body": {
                    "core_expression": {"statement": "优先回滚至上一稳定版本。"},
                    "boundaries": {"value": [{"statement": "关联刹车边界：不可破坏账本"}]},
                },
            }
        ],
        "relationships": [
            {
                "kind": {"term": "conflict"},
                "participants": [
                    {"role": {"term": "side_a"}, "judgment_ref": "j:deploy"},
                    {"role": {"term": "side_b"}, "judgment_ref": "j:rollback"},
                ],
                "statement": "常规灰度与紧急止血存在冲突，须优先保全线上可用性。",
            }
        ],
    }
    compact_dict = injection._compact_view_to_compact_dict({"boundaries": []}, exact_res)
    assert compact_dict["related_judgments"][0]["id"] == "j:rollback"
    assert compact_dict["relationships"][0]["kind"] == "conflict"
    rendered = injection.render_compact_block(
        {"state": "active", "identity": {"asset_id": "asset:t", "version": "1.0.0"}, "capsule_summary": {"context": compact_dict}}
    )
    assert "单条边界：高危数据库变更除外" in rendered
    assert "正在发生严重故障" in rendered
    assert "不得跳过事后复盘" in rendered
    assert "关联刹车边界：不可破坏账本" in rendered
    assert "常规灰度与紧急止血存在冲突" in rendered
    assert "[j:rollback]" in rendered

    # (b) Small asset (<=25 judgments) uses read_all so cross-language query is NEVER dropped to ""
    asset_file = tmp_path / "small.kdna"
    asset_file.write_bytes(b"placeholder")
    ledger_dir = tmp_path / ".coworker"
    ledger_dir.mkdir(parents=True)
    record = {
        "state": "active",
        "engine": "kdna-native",
        "path": str(asset_file),
        "identity": {"asset_id": "asset:small", "version": "1.0.0", "digest": "sha256:x"},
        "capsule_summary": {"context": {}},
    }
    (ledger_dir / "kdna-activation.json").write_text(
        json.dumps({"assets": {str(asset_file): record}, "active": str(asset_file)}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        native,
        "overview",
        lambda *_a, **_kw: {
            "ok": True,
            "asset": {"asset_id": "asset:small", "asset_version": "1.0.0", "title": "Small"},
            "catalog": [{"judgment_id": "j:deploy", "focus": "When may routine changes ship?"}],
            "boundaries": ["No unverified migrations."],
        },
    )
    monkeypatch.setattr(
        native,
        "read",
        lambda *_a, **_kw: {"ok": True, "artifact_digest": "sha256:123", **exact_res},
    )
    block, meta = injection.active_capsule_context(tmp_path, compact=True, query="数据库发版怎么办")
    assert block != ""
    assert meta is not None and meta["injection_mode"] == "read_all"
    assert "j:deploy" in block

    # (c) Large asset (>25 judgments) with 0 overlap emits explicit routing notice (never silent "")
    big_catalog = [{"judgment_id": f"j:{i}", "focus": f"Topic {i}?"} for i in range(30)]
    monkeypatch.setattr(
        native,
        "overview",
        lambda *_a, **_kw: {
            "ok": True,
            "asset": {"asset_id": "asset:big", "asset_version": "1.0.0", "title": "Big"},
            "catalog": big_catalog,
            "boundaries": ["Keep safety checks."],
        },
    )
    big_block, big_meta = injection.active_capsule_context(tmp_path, compact=True, query="完全无关跨语问句")
    assert "kdna_catalog" in big_block
    assert big_meta is not None and big_meta["injection_mode"] == "catalog_unmatched"

    # (d) Health meter enforces CRAFT_CHECKED rules (catches imperative+? and strawman binary)
    metrics = sandbox.compute_asset_health_metrics(
        {
            "language": "zh",
            "tier": 1,
            "judgments": [
                {"id": "j:bad1", "focus": "发布前必须完成回滚演练？", "statement": "需要。", "boundaries": "无"},
                {"id": "j:bad2", "focus": "先测试还是看退出码 0 就收工？", "statement": "先测试。", "boundaries": "无"},
                {"id": "j:good", "focus": "汇报方案时，先给结论还是先铺垫背景？", "statement": "先给核心结论。", "boundaries": "悬疑故事除外"},
            ],
        }
    )
    assert metrics["craft_check"]["passed"] is False
    bad_rules = {(e["judgment_id"], e["rule_id"]) for e in metrics["craft_check"]["errors"]}
    assert ("j:bad1", "no_imperative_question") in bad_rules
    assert ("j:bad2", "no_strawman_binary") in bad_rules
    assert all(e["judgment_id"] != "j:good" for e in metrics["craft_check"]["errors"])


def test_06_kdna_core_load_passes_password_to_encrypted_060_asset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cli_candidates = [
        REPO_ROOT / "kdna-work" / "packaging" / "native-runtime" / "node_modules" / "@aikdna" / "kdna-cli" / "src" / "cli.js",
        REPO_ROOT.parent / "kdna-cli" / "src" / "cli.js",
    ]
    cli_js = next((p for p in cli_candidates if p.is_file()), None)
    if cli_js is None:
        pytest.skip("requires bundled @aikdna/kdna-cli")
    monkeypatch.setenv(native.ENV_CLI_JS, str(cli_js))

    draft_doc = {
        "format": "kdna.draft/1",
        "asset": {
            "id": "enc-test",
            "type": "domain",
            "title": "Encrypted Test Asset",
            "summary": "Verify password pass-through.",
            "language": "en",
            "version": "1.0.0",
        },
        "scope": "Testing encrypted 0.6.0 load.",
        "actors": [{"id": "author", "name": "Test Author", "kind": "person"}],
        "highest_question": "Does password pass-through decrypt cleanly?",
        "boundaries": "Stops outside test suite.",
        "judgments": [
            {
                "id": "j:secret-rule",
                "focus": "When should secrets stay out of argv?",
                "statement": "Always deliver passphrases via fd or env, never argv.",
                "applies_when": "Opening password-protected 0.6.0 archives.",
                "boundaries": "Does not apply to public unencrypted assets.",
            }
        ],
    }
    plain = tmp_path / "plain.kdna"
    locked = tmp_path / "locked.kdna"
    created = authoring.create_from_kdna_draft(draft_doc, install=False, output_file=str(plain))
    assert created["ok"] is True, created

    pw = "s3cr3t-stage4-test!"
    prot = native.protect(str(plain), str(locked), passphrase=pw, workspace=str(tmp_path))
    assert prot["ok"] is True, prot

    # 1. No password -> fail closed
    no_pw = core.load(str(locked), workspace=str(tmp_path))
    assert no_pw["ok"] is False

    # 2. Wrong password -> fail closed
    bad_pw = core.load(str(locked), workspace=str(tmp_path), password="wrong-password!")
    assert bad_pw["ok"] is False

    # 3. Correct password -> decrypts statement & boundary intact!
    ok_pw = core.load(str(locked), workspace=str(tmp_path), password=pw)
    assert ok_pw["ok"] is True, ok_pw
    blob = json.dumps(ok_pw, ensure_ascii=False)
    assert "Always deliver passphrases via fd or env" in blob
    assert "Does not apply to public unencrypted assets" in blob
    os.unlink(locked)


def test_07_real_cli_compact_view_promotes_brakes_and_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-mock end-to-end proof against real bundled CLI (fixes P0 #1)."""
    from coworker.tools import kdna as kdna_tools_mod
    from coworker.tools.kdna_activation import KdnaActivationStore

    cli_candidates = [
        REPO_ROOT / "kdna-work" / "packaging" / "native-runtime" / "node_modules" / "@aikdna" / "kdna-cli" / "src" / "cli.js",
        REPO_ROOT.parent / "kdna-cli" / "src" / "cli.js",
    ]
    cli_js = next((p for p in cli_candidates if p.is_file()), None)
    if cli_js is None:
        pytest.skip("requires bundled @aikdna/kdna-cli")
    monkeypatch.setenv(native.ENV_CLI_JS, str(cli_js))

    draft_doc = {
        "format": "kdna.draft/1",
        "asset": {
            "id": "real-brake-e2e",
            "type": "domain",
            "title": "Real Brake E2E",
            "summary": "Verify real CLI compact projection retains brakes and catalog.",
            "language": "zh",
            "version": "1.0.0",
        },
        "scope": "常规线上发布与应急止血。",
        "actors": [{"id": "author", "name": "Author", "kind": "person"}],
        "highest_question": "常规发布与紧急止血冲突时怎么取舍？",
        "boundaries": "不适用于个人离线草稿。",
        "relationships": [
            {
                "kind": "conflict",
                "from": "j:canary",
                "to": "j:rollback",
                "statement": "常规灰度与紧急止血冲突，必须优先保全线上可用性。",
            },
            {
                "kind": "qualify",
                "from": "j:backup",
                "to": "j:canary",
                "statement": "涉及数据库迁移时必须先验证可回滚备份。",
            },
        ],
        "judgments": [
            {
                "id": "j:canary",
                "focus": "常规功能上线要不要先走灰度？",
                "statement": "常规服务上线先走 5% 金丝雀灰度观察。",
                "applies_when": "常规线上版本发布",
                "boundaries": "高危库表变更须走双人复核。",
                "exceptions": [{"when": "正在发生严重线上故障", "statement": "允许先止血回滚", "then": "waive"}],
            },
            {
                "id": "j:rollback",
                "focus": "线上故障时先保什么？",
                "statement": "优先回滚止血以保全线上可用性。",
                "applies_when": "线上 P0/P1 紧急故障",
                "boundaries": "不得破坏账本一致性。",
            },
            {
                "id": "j:backup",
                "focus": "数据库迁移前要准备什么？",
                "statement": "必须先确认可恢复备份与回滚脚本。",
                "applies_when": "包含数据库 schema 变更",
                "boundaries": "仅针对生产库。",
            },
        ],
    }
    asset_path = tmp_path / "real-brakes.kdna"
    created = authoring.create_from_kdna_draft(draft_doc, install=False, output_file=str(asset_path))
    assert created["ok"] is True, created

    # (a) kdna_catalog(compact=True) promotes top-level catalog cleanly (not None!)
    tools = {t.__name__: t for t in kdna_tools_mod.kdna_tools(workspace=str(tmp_path))}
    cat = tools["kdna_catalog"](str(asset_path), view="catalog", compact=True)
    assert cat["ok"] is True, cat
    assert isinstance(cat.get("catalog"), list) and len(cat["catalog"]) == 3

    # (b) real exact_selection compact promotes related_judgments + relationships
    ex = tools["kdna_exact_selection"](str(asset_path), judgment_ids=["j:canary"], compact=True)
    assert ex["ok"] is True, ex
    assert isinstance(ex.get("relationships"), list) and len(ex["relationships"]) >= 2
    assert isinstance(ex.get("related_judgments"), list) and len(ex["related_judgments"]) >= 2

    # (c) active_capsule_context end-to-end against real CLI (<=25 asset -> read_all)
    # retains brake relationships, per-judgment limits/exceptions, and all 3 bodies
    ws = tmp_path / "ws"
    ws.mkdir()
    act = KdnaActivationStore(ws).activate(str(asset_path), confirmed=True)
    assert act["ok"] is True, act
    block, meta = injection.active_capsule_context(ws, compact=True, query="常规功能上线要不要先走灰度？")
    assert meta is not None and meta.get("ok", True)
    assert meta.get("injection_mode") == "read_all"
    assert "Brake relationships" in block
    assert "Judgment limits, exceptions & misuse" in block
    assert "常规灰度与紧急止血冲突" in block
    assert "优先回滚止血以保全线上可用性" in block
    assert "必须先确认可恢复备份与回滚脚本" in block

    # (d) Real CLI selective exact_selection envelope (only j:canary selected) renders
    # Related brake judgments alongside Brake relationships and both neighbor bodies
    compact_sel = injection._compact_view_to_compact_dict(cat, ex)
    sel_block = injection.render_compact_block(
        {
            "identity": {"asset_id": "asset:real-brake-e2e", "version": "1.0.0"},
            "capsule_summary": {"context": compact_sel},
        }
    )
    assert "Brake relationships" in sel_block
    assert "Related brake judgments" in sel_block
    assert "常规灰度与紧急止血冲突" in sel_block
    assert "优先回滚止血以保全线上可用性" in sel_block
    assert "必须先确认可恢复备份与回滚脚本" in sel_block


def test_08_stage_b_triage_blocks_craft_errors_and_same_lang_synonym_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # (a) Stage B triage MUST route craft_error items into needs_decision (never ready_to_review!)
    session = {
        "draft_id": "d-craft",
        "language": "zh",
        "tier": 1,
        "title": "工艺分诊测试",
        "judgments": [
            {
                "id": "j:imp",
                "focus": "发布前必须完成回滚演练？",
                "statement": "需要。",
                "boundaries": "仅适用于常规变更。",
                "applies_when": "发布前",
                "adoption": "pending",
                "quotes": [],
                "quote_verified": True,
            },
            {
                "id": "j:straw",
                "focus": "先测试还是看退出码 0 就收工？",
                "statement": "先测试。",
                "boundaries": "紧急热修除外。",
                "applies_when": "验收时",
                "adoption": "pending",
                "quotes": [],
                "quote_verified": True,
            },
            {
                "id": "j:clean",
                "focus": "开头先给结论还是先铺垫背景？",
                "statement": "先给核心结论。",
                "boundaries": "悬疑故事除外。",
                "applies_when": "分析型写作",
                "adoption": "pending",
                "quotes": [],
                "quote_verified": True,
            },
        ],
    }
    triage = graph.compute_stage_b_triage(
        session,
        build_draft_fn=lambda *_a, **_kw: (None, [], None),
        auto_ready_clear=False,
    )
    need_map = {item["judgment_id"]: item for item in triage["needs_decision"]}
    ready_ids = {item["judgment_id"] for item in triage["ready_to_review"]}
    assert "j:imp" in need_map and any(r["code"] == "craft_error" for r in need_map["j:imp"]["reasons"])
    assert "j:straw" in need_map and any(r["code"] == "craft_error" for r in need_map["j:straw"]["reasons"])
    assert "j:clean" in ready_ids
    assert session["judgments"][2]["adoption"] == "pending"

    # (b) >25-judgment asset with same-language colloquial synonym returns <=320-char routing pointer
    asset_file = tmp_path / "minicomm.kdna"
    asset_file.write_bytes(b"placeholder")
    ledger_dir = tmp_path / ".coworker"
    ledger_dir.mkdir(parents=True)
    record = {
        "state": "active",
        "engine": "kdna-native",
        "path": str(asset_file),
        "identity": {"asset_id": "asset:minicomm", "version": "1.1.0", "title": "极简沟通系统"},
        "capsule_summary": {"context": {}},
    }
    (ledger_dir / "kdna-activation.json").write_text(
        json.dumps({"assets": {str(asset_file): record}, "active": str(asset_file)}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        native,
        "overview",
        lambda *_a, **_kw: {
            "ok": True,
            "asset": {"asset_id": "asset:minicomm", "asset_version": "1.1.0", "title": "极简沟通系统", "summary": "职场与亲密关系沟通判断"},
            "catalog": [{"judgment_id": f"j:{i}", "focus": f"沟通边界议题{i}是什么？"} for i in range(32)],
            "boundaries": ["不应替代心理诊疗。"],
        },
    )
    ptr, meta = injection.active_capsule_context(tmp_path, compact=True, query="同事总是推卸责任不认错，我忍不住想怼他")
    assert ptr != ""
    assert len(ptr) <= 320, ptr
    assert "kdna_catalog" in ptr and "kdna_exact_selection" in ptr
    assert "**Boundaries" not in ptr
    assert meta is not None and meta["injection_mode"] == "catalog_unmatched"
    assert meta["adopted"] == []
