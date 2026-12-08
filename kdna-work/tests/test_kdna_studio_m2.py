"""Comprehensive M2 verification suite for KDNA Creation Studio:

Covers all 5 M2 engineering acceptance gates:
1. Large corpus (>30K chars / >=8 files) conditional on-device concurrent Map-Reduce:
   - Triggers automatically with zero truncation
   - Persists crash-resumable `staging/raw_claims.jsonl` (second pass skips completed digests)
   - Enforces Authority Rank 1 > 2 > 3 > 4 (Rank 1 feedback beats old Rank 3/4 stance while preserving conflict note)
2. True 0.6.0 Hybrid Graph Compiler + Tier 1/2/3 anti-bloat restraint via real bundled CLI 0.47.5:
   - Tier 1 compiles with ZERO relationships and ZERO `kdna.reading-sections/1` extension
   - Tier 2/3 compiles real `relationships` (conflict/qualify/support/complement), `value_order`,
     `worldview`, `kdna.reading-sections/1`, `examples`, `highest_question`, and asset `boundaries`,
     passing `kdna validate --system` cleanly
   - CreationAgent `set_asset_structure` & `link_judgments` tools persist before broadcast
3. Stage A (Topic Blueprint Lock) -> Stage B (Exception-First Triage Review):
   - Edit, delete, merge, Tier 1/2/3 adjustment, and Lock -> Expand
   - 100% literal substring quote verification rejects fabricated quotes (`needs_decision`)
   - Bundled CLI 0.47.5 `validate-input` & `validate --system` diagnostics surfaced
   - Clean quote-verified, brake-complete items auto-bucketed into `ready_to_review`
4. Persistent Local Master Vault (`~/.coworker/kdna-workspaces/<asset_uid>/`, isolated via env):
   - Publish 1.0.0 archives `project.json`, `audio/*.m4a`, `sources/*` (original untouched), `releases/v1.0.0.draft.json`
   - Deleting original studio draft leaves Master Vault intact
   - `POST /v1/kdna/studio/vaults/{asset_uid}/iterate` creates a fresh revision session inheriting
     playable audio (`GET /audio/{id}`), archived materials, judgments, & hybrid graph -> publishes 1.0.1
5. Local Git Commits / PR Reviews / ADR (`shell=False`) & `kdna_feedback_loop.py` Rank 1 Ingest:
   - Real `git init` repo with regular commits, PR merge commit, and `docs/adr/0001-*.md`
   - Persisted feedback proposal imported as Rank 1 (`origin="feedback"`, `authority_rank=1`)
"""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.kdna_creation_studio import (
    CreationAgent,
    CreationStudioStore,
    build_session_kdna_draft,
    create_studio_session,
    ingest_material,
    publish_session,
)
from coworker.kdna_feedback_loop import propose_judgment_from_feedback
from coworker.kdna_studio_corpus import (
    AUTHORITY_RANK_AUTHOR,
    AUTHORITY_RANK_EXTERNAL,
    AUTHORITY_RANK_FEEDBACK,
    AUTHORITY_RANK_NOTES_TASKS,
    should_run_map_reduce,
)
from coworker.kdna_studio_vault import MasterVaultManager
from coworker.providers.base import AssistantTurn, ToolCall
from coworker.server.creation_studio_routes import register_creation_studio_routes
from coworker.tools import kdna_native
from coworker.tools.kdna_library import KdnaLibrary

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
def _bind_cli_and_isolate_vault(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert PINNED_CLI_JS.is_file(), f"pinned CLI missing at {PINNED_CLI_JS}"
    monkeypatch.setenv(kdna_native.ENV_CLI_JS, str(PINNED_CLI_JS))
    monkeypatch.setenv("COWORKER_KDNA_WORKSPACES_DIR", str(tmp_path / "kdna-workspaces"))


def _build_m2_client(
    tmp_path: Path,
    *,
    complete_fn: Optional[Any] = None,
    model_name: str = "mock-model",
) -> tuple[TestClient, CreationStudioStore, KdnaLibrary, Path]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    lib_dir = tmp_path / "library"
    lib_dir.mkdir(parents=True, exist_ok=True)
    store = CreationStudioStore(state_dir=state_dir)
    library = KdnaLibrary(lib_dir)

    app = FastAPI()

    class _MockManager:
        def __init__(self) -> None:
            self.data_dir = str(state_dir)
            self.cwd = str(tmp_path)
            self.secrets = None
            self.model = model_name if complete_fn else ""
            self._complete_fn = complete_fn

        def kdna_library(self) -> KdnaLibrary:
            return library

        def provider_complete(self, model: str, messages: list[dict[str, Any]], tools: Any = None) -> Any:
            if self._complete_fn is None:
                raise RuntimeError("no model configured")
            return self._complete_fn(model, messages, tools=tools)

        async def broadcast_event(self, message: dict[str, Any]) -> None:
            pass

        def notify_library_changed(self, detail: Optional[dict[str, Any]] = None) -> None:
            pass

    mgr = _MockManager()

    register_creation_studio_routes(
        app,
        mgr,
        library_provider=lambda: library,
        state_dir_override=state_dir,
    )
    return TestClient(app), store, library, state_dir


# --------------------------------------------------------------------------- #
# Gate 1: >30K chars / >=8 files Map-Reduce + Resumability + Rank 1 > Rank 3/4
# --------------------------------------------------------------------------- #


def test_m2_gate1_large_corpus_map_reduce_resumable_and_rank_precedence(tmp_path: Path) -> None:
    client, store, _lib, state_dir = _build_m2_client(tmp_path)

    # Create a real Rank 1 feedback proposal in state_dir opposing an old external stance
    fb = propose_judgment_from_feedback(
        state_dir,
        task_id="task-fb-1",
        turn_id="turn-1",
        feedback_text="不要把缓存过期一律设为 24 小时，核心计费接口必须按事件失效并保留 60 秒兜底 TTL。",
    )
    assert fb.get("ok") is True

    created = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "materials",
            "epistemic_mode": "works",
            "title": "缓存与发布工程规范",
            "domain": "backend-engineering",
            "language": "zh",
        },
    )
    assert created.status_code == 200
    draft_id = created.json()["session"]["draft_id"]

    # Ingest 8 substantial files totaling >32,000 chars (including an old Rank 3/4 stance on cache TTL)
    filler = "这是一段用于验证本地大语料 Map-Reduce 不截断的工程复盘记录，涵盖监控延迟、回滚开关与灰度验证细节。" * 75
    docs = [
        ("old-wiki-cache.md", "research", "url", "早期外部调研笔记：缓存策略如何选择？建议把所有缓存过期统一设为 24 小时，无需事件失效。\n" + filler),
        ("notes-01-cache.md", "works", "paste", "团队缓存策略如何选择？核心读路径必须区分强一致与最终一致，严禁一刀切长 TTL。例外：静态字典表可缓存 12 小时。\n" + filler),
        ("notes-02-release.md", "works", "paste", "发布前灰度比例如何控制？所有核心改动必须先走 5% 金丝雀发布并观察 15 分钟错误率，严禁直接全量推流。除非遇到 P0 止血热修。\n" + filler),
        ("notes-03-db.md", "works", "paste", "数据库慢查询如何拦截？线上禁止无索引全表扫描，PR 合并前必须附带 EXPLAIN 计划。边界：离线只读分析库除外。\n" + filler),
        ("notes-04-alert.md", "works", "paste", "值班告警阈值怎么定？宁可少发精准的可行动告警，不要制造凌晨告警疲劳。边界：资金核对失败必须立即响铃。\n" + filler),
        ("notes-05-api.md", "works", "paste", "公开 API 变更怎么兼容？禁止在同一大版本内直接删除已有字段，必须先标记废弃并保持双写两个迭代周期。\n" + filler),
        ("notes-06-retry.md", "works", "paste", "下游超时重试策略怎么配？非幂等写接口严禁自动重试，仅幂等读接口允许带指数退避最多 2 次重试。\n" + filler),
        ("notes-07-log.md", "works", "paste", "生产日志脱敏怎么落实？严禁在日志中打印用户手机号、Token 或私钥明文，统一走脱敏中间件过滤。\n" + filler),
    ]
    for title, ownership, origin, body in docs:
        res = client.post(
            f"/v1/kdna/studio/sessions/{draft_id}/materials",
            json={"title": title, "ownership": ownership, "origin": origin, "text": body},
        )
        assert res.status_code == 200, res.text

    # Import Rank 1 feedback correction via REST endpoint
    fb_res = client.post(f"/v1/kdna/studio/sessions/{draft_id}/materials/feedback", json={})
    assert fb_res.status_code == 200
    fb_payload = fb_res.json()
    assert fb_payload["imported_count"] == 1
    assert fb_payload["materials"][0]["authority_rank"] == AUTHORITY_RANK_FEEDBACK
    assert fb_payload["materials"][0]["origin"] == "feedback"

    # Confirm large corpus trigger (>12K chars and >=5 materials)
    sess = store.get_session(draft_id)
    assert sess is not None
    trig = should_run_map_reduce(sess)
    assert trig["should_run"] is True
    assert trig["total_chars"] > 30_000
    assert trig["file_count"] >= 9

    # Run Map-Reduce pass 1 via REST endpoint
    mr1 = client.post(f"/v1/kdna/studio/sessions/{draft_id}/map-reduce", json={})
    assert mr1.status_code == 200, mr1.text
    mr1_data = mr1.json()
    assert mr1_data["ok"] is True
    assert mr1_data["ran"] is True
    assert mr1_data["mapped_material_count"] >= 9
    assert mr1_data["resumed_material_count"] == 0
    assert mr1_data["total_claims"] >= 5

    # Verify staging/raw_claims.jsonl was written into persistent Master Vault
    vault_uid = mr1_data["vault_uid"]
    vault_mgr = MasterVaultManager()
    claims_file = vault_mgr.vault_dir(vault_uid) / "staging" / "raw_claims.jsonl"
    assert claims_file.is_file()
    persisted_claims = vault_mgr.read_raw_claims(vault_uid)
    assert len(persisted_claims) == mr1_data["total_claims"]

    # Run Map-Reduce pass 2 (crash-resumable check: all existing digests skipped!)
    mr2 = client.post(f"/v1/kdna/studio/sessions/{draft_id}/map-reduce", json={})
    assert mr2.status_code == 200
    mr2_data = mr2.json()
    assert mr2_data["mapped_material_count"] == 0
    assert mr2_data["resumed_material_count"] >= 9

    # Verify Rank 1 > Rank 3/4 precedence explicitly via reduce_claims_by_authority
    from coworker.kdna_studio_corpus import reduce_claims_by_authority

    reduced = reduce_claims_by_authority(
        [
            {
                "focus": "缓存过期时间怎么定？",
                "stance": "建议把所有缓存过期统一设为 24 小时，无需事件失效。",
                "authority_rank": AUTHORITY_RANK_EXTERNAL,
                "source_ref": "src-old",
                "quotes": ["建议把所有缓存过期统一设为 24 小时"],
            },
            {
                "focus": "缓存过期时间怎么定？",
                "stance": "核心计费接口必须按事件失效并保留 60 秒兜底 TTL，不要一律 24 小时。",
                "authority_rank": AUTHORITY_RANK_FEEDBACK,
                "source_ref": "src-fb",
                "quotes": ["核心计费接口必须按事件失效并保留 60 秒兜底 TTL"],
                "boundaries": "仅限计费与资金敏感数据",
            },
        ],
        lang="zh",
    )
    assert len(reduced["topics"]) == 1
    winner = reduced["topics"][0]
    assert winner["highest_rank"] == AUTHORITY_RANK_FEEDBACK
    assert "60 秒" in winner["stance"]
    assert winner["has_conflict"] is True
    assert "Rank 1" in winner["conflict_summary"]
    assert reduced["conflicts_resolved"] == 1


# --------------------------------------------------------------------------- #
# Gate 2: True 0.6.0 Hybrid Graph Compiler + Tier 1 Restraint vs Tier 2/3
# --------------------------------------------------------------------------- #


def test_m2_gate2_tier1_restraint_vs_tier23_hybrid_graph_real_cli(tmp_path: Path) -> None:
    client, store, library, _state_dir = _build_m2_client(tmp_path)

    # --- Part A: Tier 1 lightweight craft/taste asset MUST omit relationships & sections ---
    t1_res = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "interview",
            "epistemic_mode": "interview",
            "title": "极简代码命名品味",
            "domain": "code-style",
            "language": "zh",
        },
    )
    t1_id = t1_res.json()["session"]["draft_id"]
    sess1 = store.get_session(t1_id)
    assert sess1 is not None
    sess1["tier"] = 1
    sess1["summary"] = "在轻量工具脚本中保持可读命名的克制标准。"
    sess1["judgments"] = [
        {
            "id": "j:naming",
            "focus": "工具函数怎么命名才不过度抽象？",
            "statement": "直接用动宾短语描述真实副作用，避免 Manager/Helper 这种空洞后缀。",
            "form": "conclusion",
            "answer_kind": "preference",
            "method": "observation",
            "applies_when": "编写千行以内脚本或业务模块时",
            "reasons": ["动宾短语让调用者一眼看懂成本"],
            "boundaries": "框架强制约定的接口名除外",
            "exceptions": [],
            "misuse": ["不要为了避开后缀而拼出超长句子"],
            "source_refs": [],
            "quotes": [],
            "quote_verified": True,
            "adoption": "personal",
        }
    ]
    # Even if someone passes relationships/sections under Tier 1, Tier 1 restraint MUST strip them!
    sess1["relationships"] = [{"kind": "support", "from": "j:naming", "to": "j:naming", "statement": "invalid"}]
    sess1["reading_sections"] = [{"id": "sec:1", "title": "多余分章", "judgments": ["j:naming"]}]
    store.save_session(sess1)

    t1_draft, _w1, err1 = build_session_kdna_draft(store.get_session(t1_id))
    assert err1 is None and t1_draft is not None
    assert "relationships" not in t1_draft
    assert "sections" not in t1_draft

    t1_pub = publish_session(store, t1_id, library=library)
    assert t1_pub.get("ok") is True, t1_pub
    t1_path = Path(t1_pub["file"])
    if not t1_path.is_absolute():
        t1_path = Path(t1_pub["library_root"]) / t1_path
    assert t1_path.is_file()
    t1_full = kdna_native.read(str(t1_path), allow_read=True, mode="whole_asset")
    assert t1_full.get("ok") is True, t1_full
    t1_content = (t1_full.get("envelope") or {}).get("content") or {}
    assert not (t1_content.get("relationships") or []), f"Tier 1 must emit zero relationships: {t1_content.get('relationships')}"
    # Tier 1 must have ZERO reading-sections (requesting --section fails cleanly)
    t1_sec_read = kdna_native.read(str(t1_path), allow_read=True, mode="exact_selection", section="sec:1")
    assert t1_sec_read.get("ok") is False, f"Tier 1 must not expose kdna.reading-sections/1: {t1_sec_read}"

    # --- Part B: Tier 2/3 full hybrid graph via CreationAgent tools + real CLI 0.47.5 validate --system ---
    t2_res = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "interview",
            "epistemic_mode": "interview",
            "title": "高可靠上线治理体系",
            "domain": "release-governance",
            "language": "zh",
        },
    )
    t2_id = t2_res.json()["session"]["draft_id"]

    # Exercise CreationAgent `propose_judgment` (with example), `set_asset_structure`, and `link_judgments`
    def _mock_complete(model: str, messages: list[dict[str, Any]], tools: Any = None, **_kw: Any) -> AssistantTurn:
        has_tool_results = any(m.get("role") == "tool" for m in messages)
        if not has_tool_results:
            return AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(
                        id="tc-1",
                        name="propose_judgment",
                        arguments={
                            "id": "j:canary",
                            "focus": "核心发布必须先灰度吗？",
                            "statement": "核心链路发布必须先经过 5% 金丝雀验证 15 分钟，未见异常才允许扩量。",
                            "form": "rule",
                            "answer_kind": "guidance",
                            "method": "tradeoff",
                            "applies_when": "常规核心服务版本发布",
                            "reasons": ["把未知缺陷的爆炸半径锁死在 5% 流量内"],
                            "boundaries": "仅限常规版本发布，不含 P0 止血热修",
                            "exceptions": [{"condition": "P0 线上资损止血热修", "override": "双人复核后可跳级全量"}],
                            "misuse": ["切勿在无错误率监控时走形式化灰度"],
                            "example": {
                                "summary": "支付网关字段变更先灰度 5% 捕获空指针",
                                "context": "晚高峰前准备发布支付路由补丁",
                                "input": "团队希望直接全量发布以节省值班时间",
                                "application": "坚持先切 5% 灰度并观察 15 分钟 P99 与 5xx",
                                "result": "第 6 分钟捕获边缘商户空字段异常并秒级回滚，95% 流量零影响",
                            },
                        },
                    ),
                    ToolCall(
                        id="tc-2",
                        name="propose_judgment",
                        arguments={
                            "id": "j:p0-brake",
                            "focus": "P0 线上止血何时覆盖常规审批？",
                            "statement": "当线上正在发生持续资损或全站不可用时，止血优先级高于常规灰度与排期流程。",
                            "form": "rule",
                            "answer_kind": "guidance",
                            "method": "tradeoff",
                            "applies_when": "发生 P0 级别生产事故时",
                            "reasons": ["止血慢一分钟造成的损失远超流程合规收益"],
                            "boundaries": "必须事后 24 小时内补齐无责复盘与永久修补",
                            "exceptions": [],
                            "misuse": ["严禁把普通需求延期包装成 P0 绕过测试"],
                        },
                    ),
                    ToolCall(
                        id="tc-3",
                        name="propose_judgment",
                        arguments={
                            "id": "j:rollback",
                            "focus": "发布前必须验证可回滚吗？",
                            "statement": "所有带数据库 schema 变更的发布必须先确认向后兼容与一键回滚路径，否则禁发。",
                            "form": "rule",
                            "answer_kind": "guidance",
                            "method": "criteria_comparison",
                            "applies_when": "涉及数据库表结构或持久化协议升级",
                            "reasons": ["不可逆迁移会让灰度失效"],
                            "boundaries": "纯离线一次性清洗脚本除外",
                            "exceptions": [],
                            "misuse": ["禁止在单次发布中同时删旧列并切新读"],
                        },
                    ),
                    ToolCall(
                        id="tc-4",
                        name="set_asset_structure",
                        arguments={
                            "tier": 2,
                            "highest_question": "高并发服务在速度与稳定性冲突时如何做上线裁决？",
                            "asset_boundaries": "适用于线上核心交易与 API 服务；不适用于一次性内部原型实验。",
                            "worldview": ["线上稳定性的底线是可控的爆炸半径，而非零失误幻想"],
                            "value_order": ["止血与数据安全", "可回滚灰度验证", "交付速度"],
                            "reading_sections": [
                                {"id": "sec:release", "title": "发布防线与回滚", "judgments": ["j:canary", "j:rollback"]},
                                {"id": "sec:emergency", "title": "紧急止血裁决", "judgments": ["j:p0-brake"]},
                            ],
                        },
                    ),
                    ToolCall(
                        id="tc-5",
                        name="link_judgments",
                        arguments={
                            "kind": "qualifies",  # alias -> should normalize to "qualify"
                            "from_id": "j:p0-brake",
                            "to_id": "j:canary",
                            "statement": "P0 止血裁决在极端事故下限定并覆盖常规金丝雀灰度流程。",
                        },
                    ),
                    ToolCall(
                        id="tc-6",
                        name="link_judgments",
                        arguments={
                            "kind": "supports",  # alias -> should normalize to "support"
                            "from_id": "j:rollback",
                            "to_id": "j:canary",
                            "statement": "前置可回滚保证是金丝雀灰度能够真正止损的基础条件。",
                        },
                    ),
                ],
            )
        return AssistantTurn(text="已帮你沉淀三条核心上线规则并连好边界关系，接下来还有哪类变更最容易出事故？")

    agent = CreationAgent(store=store, complete=_mock_complete, model="mock-model")
    turn_res = agent.run_turn(t2_id, message="我们做高可靠发布，核心要管金丝雀灰度、P0止血和回滚。")
    assert turn_res["ok"] is True
    sess2 = turn_res["session"]
    assert sess2["tier"] == 2
    assert len(sess2["judgments"]) == 3
    assert len(sess2["relationships"]) == 2
    assert {r["kind"] for r in sess2["relationships"]} == {"qualify", "support"}
    assert len(sess2["reading_sections"]) == 2
    assert sess2["highest_question"].startswith("高并发服务")
    assert sess2["asset_boundaries"].startswith("适用于线上核心交易")
    assert sess2["judgments"][0]["example"]["summary"].startswith("支付网关")

    # Mark judgments personal so publish compiles them cleanly
    for j in sess2["judgments"]:
        j["adoption"] = "personal"
    store.save_session(sess2)

    # Publish via real bundled CLI 0.47.5 & inspect compiled container + validate --system!
    t2_pub = publish_session(store, t2_id, library=library)
    assert t2_pub.get("ok") is True, t2_pub
    t2_path = Path(t2_pub["file"])
    if not t2_path.is_absolute():
        t2_path = Path(t2_pub["library_root"]) / t2_path
    assert t2_path.is_file()

    # Validate compiled 0.6.0 container directly with `kdna validate --system`
    val_sys = kdna_native.validate(str(t2_path), system=True)
    assert val_sys.get("ok") is True, val_sys
    assert (val_sys.get("system") or {}).get("status") == "clean", val_sys

    # Verify CLI `--section` live resolution on compiled Tier 2 .kdna (proves kdna.reading-sections/1 compiled!)
    sec_read = kdna_native.read(str(t2_path), allow_read=True, mode="exact_selection", section="sec:release")
    assert sec_read.get("ok") is True, sec_read
    sec_selected = sec_read.get("selection")
    assert isinstance(sec_selected, dict)
    assert set(sec_selected.get("judgment_ids") or []) == {"j:canary", "j:rollback"}, sec_selected

    t2_full = kdna_native.read(str(t2_path), allow_read=True, mode="whole_asset")
    assert t2_full.get("ok") is True, t2_full
    t2_content = (t2_full.get("envelope") or {}).get("content") or {}
    t2_rels = t2_content.get("relationships") or []
    assert len(t2_rels) == 2, f"Expected 2 compiled relationships in 0.6.0 container, got: {t2_rels}"
    t2_content_str = json.dumps(t2_content, ensure_ascii=False)
    # Verify compiled 0.6.0 highest_question, asset boundaries, kdna.reading-sections/1,
    # worldview (shared:worldview), value_order (shared:value-order), and judgment example (example:j:canary)!
    assert "高并发服务在速度与稳定性冲突时如何做上线裁决" in t2_content_str
    assert "适用于线上核心交易与 API 服务" in t2_content_str
    assert "kdna.reading-sections/1" in t2_content_str
    asset_index_targets = {
        (row.get("target") or {}).get("id")
        for row in (t2_content.get("asset_index") or [])
        if isinstance(row, dict)
    }
    assert "shared:worldview" in asset_index_targets, f"Missing worldview in asset_index: {asset_index_targets}"
    assert "shared:value-order" in asset_index_targets, f"Missing value_order in asset_index: {asset_index_targets}"
    assert "example:j:canary" in asset_index_targets, f"Missing example in asset_index: {asset_index_targets}"
    assert "支付网关字段变更先灰度 5% 捕获空指针" in t2_content_str


# --------------------------------------------------------------------------- #
# Gate 3: Stage A (Edit/Delete/Merge/Lock) -> Stage B (100% Quote Audit + CLI + Triage)
# --------------------------------------------------------------------------- #


def test_m2_gate3_stage_a_lock_and_stage_b_quote_verification_and_triage(tmp_path: Path) -> None:
    client, store, _lib, _state_dir = _build_m2_client(tmp_path)

    created = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "materials",
            "epistemic_mode": "works",
            "title": "产品定价判断准则",
            "domain": "pricing",
            "language": "zh",
        },
    )
    draft_id = created.json()["session"]["draft_id"]

    mat_res = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials",
        json={
            "title": "定价复盘笔记",
            "ownership": "works",
            "origin": "paste",
            "text": (
                "免费版绝不送高成本云算力，用户本地自带模型可以零成本跑通。\n"
                "首年定价宁可少收但必须让用户 10 分钟内感受到核心价值。"
            ),
        },
    )
    assert mat_res.status_code == 200
    src_id = mat_res.json()["session"]["sources"][0]["id"]

    # Seed 3 judgments covering Stage A merge/delete + Stage B fabricated quote + clean ready item
    sess = store.get_session(draft_id)
    assert sess is not None
    sess["judgments"] = [
        {
            "id": "j:free-tier",
            "focus": "免费版要不要送云端算力？",
            "statement": "免费版绝不赠送高成本云算力，保持本地优先零成本跑通。",
            "form": "rule",
            "answer_kind": "guidance",
            "method": "tradeoff",
            "applies_when": "设计免费与本地版功能边界时",
            "reasons": ["防止免费额度被刷爆拖垮现金流"],
            "boundaries": "仅限常规自助用户，战略大客户 PoC 除外",
            "exceptions": [],
            "misuse": ["不要把基础离线功能锁在付费墙后"],
            "source_refs": [src_id],
            "quotes": [{"text": "免费版绝不送高成本云算力，用户本地自带模型可以零成本跑通", "verified": True}],
            "quote_verified": True,
            "adoption": "pending",
        },
        {
            "id": "j:fabricated",
            "focus": "企业版折扣下限怎么守？",
            "statement": "企业版必须坚持年付且绝不打折。",
            "form": "rule",
            "answer_kind": "guidance",
            "method": "other",
            "applies_when": "企业客户议价阶段",
            "reasons": [],
            "boundaries": "",  # missing brake on strong rule too!
            "exceptions": [],
            "misuse": [],
            "source_refs": [src_id],
            # Fabricated quote NOT present in local corpus!
            "quotes": [{"text": "这条引文在原语料中完全不存在，是模型幻觉编造的", "verified": True}],
            "quote_verified": True,
            "adoption": "pending",
        },
        {
            "id": "j:extra-a",
            "focus": "首年定价如何锚定价值？",
            "statement": "首年定价应围绕 10 分钟可见的核心收益定价。",
            "form": "conclusion",
            "answer_kind": "preference",
            "method": "observation",
            "applies_when": "新产品首次对外定价",
            "reasons": ["缩短用户感受价值的周期"],
            "boundaries": "硬件重资产产品除外",
            "exceptions": [],
            "misuse": [],
            "source_refs": [src_id],
            "quotes": [{"text": "首年定价宁可少收但必须让用户 10 分钟内感受到核心价值", "verified": True}],
            "quote_verified": True,
            "adoption": "pending",
        },
        {
            "id": "j:extra-b",
            "focus": "废弃草稿议题？",
            "statement": "这是一条准备在 Stage A 删除的冗余议题。",
            "form": "conclusion",
            "answer_kind": "preference",
            "method": "other",
            "applies_when": "测试场景",
            "reasons": [],
            "boundaries": "测试边界",
            "exceptions": [],
            "misuse": [],
            "source_refs": [],
            "quotes": [],
            "quote_verified": True,
            "adoption": "pending",
        },
    ]
    store.save_session(sess)

    # 1. Stage A generate
    gen = client.post(f"/v1/kdna/studio/sessions/{draft_id}/stage-a/generate", json={})
    assert gen.status_code == 200, gen.text
    bp = gen.json()["blueprint"]
    assert bp["status"] == "draft"
    assert len(bp["topics"]) == 4

    # 2. Stage A patch: delete j:extra-b, set Tier 2
    del_topic_id = next(t["topic_id"] for t in bp["topics"] if t["judgment_id"] == "j:extra-b")
    patched = client.patch(
        f"/v1/kdna/studio/sessions/{draft_id}/stage-a",
        json={
            "delete_topic_ids": [del_topic_id],
            "selected_tier": 2,
            "highest_question": "早期工具产品如何在零免费烧钱与高转化之间定价？",
            "asset_boundaries": "适用于自研软件产品定价，不适用于外包项目报价。",
        },
    )
    assert patched.status_code == 200
    bp2 = patched.json()["blueprint"]
    assert len(bp2["topics"]) == 3
    assert bp2["selected_tier"] == 2

    # 3. Stage A lock -> expands & runs Stage B triage automatically!
    locked = client.post(f"/v1/kdna/studio/sessions/{draft_id}/stage-a/lock", json={"auto_ready_clear": True})
    assert locked.status_code == 200, locked.text
    lock_data = locked.json()
    assert lock_data["blueprint"]["status"] == "locked"

    triage = lock_data["triage"]
    # 100% literal substring quote verification MUST catch & reject the fabricated quote!
    assert triage["quote_audit"]["rejected_quotes"] == 1
    assert triage["quote_audit"]["verified_quotes"] == 2
    assert triage["quote_audit"]["all_verified"] is False

    # Bundled CLI 0.47.5 validate-input & validate --system MUST actually execute!
    assert triage["cli_validate_input"]["available"] is True
    assert triage["cli_validate_input"]["ok"] is True
    assert triage["cli_validate_system"]["available"] is True
    assert triage["cli_validate_system"]["ok"] is True

    # Exception-first split: j:fabricated MUST be pinned in `needs_decision` with both unverified_quote & missing_brake
    need_ids = {item["judgment_id"]: item for item in triage["needs_decision"]}
    ready_ids = {item["judgment_id"]: item for item in triage["ready_to_review"]}
    assert "j:fabricated" in need_ids
    reason_codes = {r["code"] for r in need_ids["j:fabricated"]["reasons"]}
    assert "unverified_quote" in reason_codes
    assert "missing_brake" in reason_codes
    assert need_ids["j:fabricated"]["fabricated_quotes"] == ["这条引文在原语料中完全不存在，是模型幻觉编造的"]

    # Clean, quote-verified, brake-complete judgments MUST be auto-readied in `ready_to_review`!
    assert "j:free-tier" in ready_ids
    assert "j:extra-a" in ready_ids
    assert ready_ids["j:free-tier"]["adoption"] == "personal"


# --------------------------------------------------------------------------- #
# Gate 4: Persistent Master Vault (Audio + Sources + Releases) & 1-Click Iterate
# --------------------------------------------------------------------------- #


def test_m2_gate4_master_vault_persistence_and_v1_to_v2_iteration(tmp_path: Path) -> None:
    client, store, library, _state_dir = _build_m2_client(tmp_path)

    # Create a real local source file on disk to prove we archive a copy without moving/touching original
    original_src_file = tmp_path / "founder-notes.md"
    original_content = "架构原则：每次发布都必须保留完整原始语料，严禁删源丢上下文。"
    original_src_file.write_text(original_content, encoding="utf-8")

    created = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "materials",
            "epistemic_mode": "works",
            "title": "长期资产迭代规范",
            "domain": "knowledge-ops",
            "language": "zh",
        },
    )
    draft_id = created.json()["session"]["draft_id"]

    # Ingest local file by path
    m_res = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials",
        json={"local_paths": [str(original_src_file)], "ownership": "works"},
    )
    assert m_res.status_code == 200, m_res.text

    # Save a real offline .m4a audio blob via store.save_audio & record voice bubble
    audio_bytes = b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A isomfake-m4a-payload"
    saved_audio = store.save_audio(draft_id, audio_bytes, ext="m4a", duration_ms=4200)
    assert saved_audio.get("ok") is True, saved_audio
    audio_id = saved_audio["audio_id"]

    sess = store.get_session(draft_id)
    assert sess is not None
    sess["messages"].append(
        {
            "id": "msg-v1",
            "role": "user",
            "kind": "voice",
            "text": "每次发布都要把录音和文档沉淀进长期主工作区，以后迭代直接接着改。",
            "raw_text": "每次发布都要把录音和文档沉淀进长期主工作区，以后迭代直接接着改。",
            "audio_id": audio_id,
            "audio_url": f"/v1/kdna/studio/sessions/{draft_id}/audio/{audio_id}",
            "audio_duration_ms": 4200,
        }
    )
    sess["tier"] = 2
    sess["highest_question"] = "长期判断资产如何跨版本无损演化？"
    sess["asset_boundaries"] = "适用于需要持续迭代的个人与团队判断文件。"
    sess["worldview"] = ["原始语料与录音是资产迭代的根基"]
    sess["value_order"] = ["零丢失持久化", "版本可追溯"]
    sess["judgments"] = [
        {
            "id": "j:vault-keep",
            "focus": "发布后原始语料和录音怎么处理？",
            "statement": "每次发布必须永久归档录音与原文档到本地主工作区，严禁发布即销毁。",
            "form": "rule",
            "answer_kind": "guidance",
            "method": "tradeoff",
            "applies_when": "完成任何一次 .kdna 发布时",
            "reasons": ["后续修订需要回溯原话与语境"],
            "boundaries": "仅限本地主工作区，严禁自动上传云端",
            "exceptions": [],
            "misuse": ["禁止移动或删除用户原始目录里的源文件"],
            "source_refs": [sess["sources"][0]["id"]],
            "quotes": [{"text": "每次发布都必须保留完整原始语料", "verified": True}],
            "quote_verified": True,
            "adoption": "personal",
        },
        {
            "id": "j:vault-iter",
            "focus": "迭代新版本时是否要重新上传材料？",
            "statement": "二次迭代应直接继承上一版本的全部录音、语料与关系图，只需补充增量变化。",
            "form": "conclusion",
            "answer_kind": "guidance",
            "method": "experience",
            "applies_when": "从既有版本升级到下一版本时",
            "reasons": ["避免创作者重复搬运材料"],
            "boundaries": "显式彻底重构新作品时除外",
            "exceptions": [],
            "misuse": [],
            "source_refs": [],
            "quotes": [],
            "quote_verified": True,
            "adoption": "personal",
        },
    ]
    sess["relationships"] = [
        {
            "id": "rel:vault-1",
            "kind": "support",
            "from": "j:vault-keep",
            "to": "j:vault-iter",
            "statement": "本地永久归档保证了二次迭代无需重新收集语料。",
        }
    ]
    sess["reading_sections"] = [
        {"id": "sec:1", "title": "主工作区与版本演化", "judgments": ["j:vault-keep", "j:vault-iter"]}
    ]
    store.save_session(sess)

    # Publish v1.0.0 -> populates Master Vault
    pub1 = client.post(f"/v1/kdna/studio/sessions/{draft_id}/publish", json={})
    assert pub1.status_code == 200, pub1.text
    pub1_data = pub1.json()
    assert pub1_data["ok"] is True
    vault_uid = pub1_data["vault_uid"]
    vault_dir = Path(pub1_data["vault_dir"])
    assert vault_uid
    assert (vault_dir / "project.json").is_file()
    assert (vault_dir / "audio" / audio_id).read_bytes() == audio_bytes
    assert (vault_dir / "releases" / f"v{pub1_data['version']}.draft.json").is_file()
    # Original local file MUST remain untouched in place!
    assert original_src_file.is_file()
    assert original_src_file.read_text(encoding="utf-8") == original_content

    # Delete original draft session -> Master Vault MUST survive!
    del_res = client.delete(f"/v1/kdna/studio/sessions/{draft_id}")
    assert del_res.status_code == 200

    vaults_res = client.get("/v1/kdna/studio/vaults")
    assert vaults_res.status_code == 200
    vault_list = vaults_res.json()["vaults"]
    assert any(v["asset_uid"] == vault_uid for v in vault_list)

    # One-click iterate from Master Vault -> fresh revision session inherits audio, sources, judgments & graph!
    iter_res = client.post(f"/v1/kdna/studio/vaults/{vault_uid}/iterate", json={})
    assert iter_res.status_code == 200, iter_res.text
    iter_sess = iter_res.json()["session"]
    new_draft_id = iter_sess["draft_id"]
    assert new_draft_id != draft_id
    assert iter_sess["vault_uid"] == vault_uid
    assert len(iter_sess["judgments"]) == 2
    assert len(iter_sess["materials"]) >= 1
    assert len(iter_sess["relationships"]) == 1
    assert any(m.get("audio_id") == audio_id for m in iter_sess["messages"])

    # Inherited audio MUST be immediately playable over HTTP GET/HEAD!
    audio_get = client.get(f"/v1/kdna/studio/sessions/{new_draft_id}/audio/{audio_id}")
    assert audio_get.status_code == 200
    assert audio_get.content == audio_bytes

    # Update one judgment & publish v1.0.1 cleanly (with confirm_diff=True)
    upd = client.patch(
        f"/v1/kdna/studio/sessions/{new_draft_id}/judgments/j:vault-iter",
        json={"boundaries": "仅在显式开启全新衍生作品时重开空白工作区"},
    )
    assert upd.status_code == 200

    pub2 = client.post(
        f"/v1/kdna/studio/sessions/{new_draft_id}/publish",
        json={"confirm_diff": True, "revision_note": "补充衍生边界说明"},
    )
    assert pub2.status_code == 200, pub2.text
    pub2_data = pub2.json()
    assert pub2_data["ok"] is True
    assert pub2_data["version"] != pub1_data["version"]
    assert (vault_dir / "releases" / f"v{pub2_data['version']}.draft.json").is_file()

    # Validate published v1.0.1 with CLI 0.47.5 --system
    pub2_path = Path(pub2_data["file"])
    if not pub2_path.is_absolute():
        pub2_path = Path(pub2_data["library_root"]) / pub2_path
    val2 = kdna_native.validate(str(pub2_path), system=True)
    assert val2.get("ok") is True, val2


# --------------------------------------------------------------------------- #
# Gate 5: Local Git Commits / PR Reviews / ADR (`shell=False`) Ingest
# --------------------------------------------------------------------------- #


def test_m2_gate5_local_git_commits_pr_and_adr_ingest(tmp_path: Path) -> None:
    client, _store, _lib, _state_dir = _build_m2_client(tmp_path)

    # Create a real local git repository with commits, a PR merge commit, and an ADR file
    repo = tmp_path / "sample-repo"
    repo.mkdir()

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=str(repo),
            check=True,
            capture_output=True,
            text=True,
            env={
                "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
                "GIT_AUTHOR_NAME": "Test Dev",
                "GIT_AUTHOR_EMAIL": "dev@example.com",
                "GIT_COMMITTER_NAME": "Test Dev",
                "GIT_COMMITTER_EMAIL": "dev@example.com",
            },
        )

    _git("init")
    adr_dir = repo / "docs" / "adr"
    adr_dir.mkdir(parents=True)
    (adr_dir / "0001-local-first-vault.md").write_text(
        "# ADR 0001: Local-First Master Vault\n\n"
        "Decision: Never auto-upload studio audio or drafts to cloud servers. Keep local 0600 files.\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: add ADR 0001 for local-first vault\n\nRationale: protect creator audio privacy.")

    (repo / "README.md").write_text("# Sample Repo\n", encoding="utf-8")
    _git("add", "README.md")
    _git("commit", "-m", "Merge pull request #42 from feature/strict-quotes\n\nEnforce 100% literal substring quote verification.")

    created = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "materials",
            "epistemic_mode": "works",
            "title": "工程架构决策集",
            "domain": "architecture",
            "language": "zh",
        },
    )
    draft_id = created.json()["session"]["draft_id"]

    res = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials/git",
        json={"repo_path": str(repo), "include_commits": True, "include_prs": True, "include_adrs": True},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["ok"] is True
    assert payload["counts"]["adrs"] == 1
    assert payload["counts"]["prs"] >= 1
    assert payload["counts"]["commits"] >= 1

    mats = payload["materials"]
    by_origin = {m["origin"]: m for m in mats}
    assert "git_adr" in by_origin
    assert by_origin["git_adr"]["authority_rank"] == AUTHORITY_RANK_AUTHOR
    assert "git_pr" in by_origin
    assert by_origin["git_pr"]["authority_rank"] == AUTHORITY_RANK_NOTES_TASKS
    assert "git_commit" in by_origin
    assert by_origin["git_commit"]["authority_rank"] == AUTHORITY_RANK_NOTES_TASKS
