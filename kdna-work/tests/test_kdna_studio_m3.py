"""Comprehensive M3 backend verification suite:

1. M2 Micro-Hardening #1: Same-work revision clearing relationships or downgrading Tier 2 -> Tier 1
   actively strips old relationships & `kdna.reading-sections/1` (zero stale residual).
2. M2 Micro-Hardening #2: Git read-only scan passes `-c core.fsmonitor=false` on every subprocess call.
3. Full field-level diff (`before` vs `after`, `field_diffs`) with >6 modified judgments (zero cap)
   and `affected_by_change` surfacing.
4. 4 Deterministic Brake Health Metrics (brake coverage, blind selection clarity, isolated nodes,
   live CLI 0.47.5 `floor_bytes`) + 3 grounded exam questions.
5. Real `POST /v1/kdna/studio/sessions/{draft_id}/sandbox-ab` executing bundled CLI 0.47.5
   `catalog -> exact_selection` with verifiable zero-oracle-leak invariant
   (`step2_selected_ids == parse(step1_raw_output)`), out-of-scope abstention, local file context,
   and 1-click write-back counterexample into boundaries/exceptions/misuse.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.kdna_creation_studio import CreationStudioStore, publish_session
from coworker.kdna_studio_corpus import extract_git_repo_corpus
from coworker.kdna_studio_sandbox import parse_selection_output
from coworker.providers.base import AssistantTurn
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
def _bind_cli_and_vault(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert PINNED_CLI_JS.is_file(), f"pinned CLI missing at {PINNED_CLI_JS}"
    monkeypatch.setenv(kdna_native.ENV_CLI_JS, str(PINNED_CLI_JS))
    monkeypatch.setenv("COWORKER_KDNA_WORKSPACES_DIR", str(tmp_path / "kdna-workspaces"))


def _build_m3_client(
    tmp_path: Path,
    *,
    complete_fn: Optional[Any] = None,
    model: str = "",
) -> tuple[TestClient, CreationStudioStore, KdnaLibrary]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    lib_dir = tmp_path / "library"
    lib_dir.mkdir(parents=True, exist_ok=True)
    store = CreationStudioStore(state_dir=state_dir)
    library = KdnaLibrary(lib_dir)
    app = FastAPI()

    class _MockMgr:
        def __init__(self) -> None:
            self.data_dir = str(state_dir)
            self.secrets = None
            self.model = model
            self._complete_fn = complete_fn

        def kdna_library(self) -> KdnaLibrary:
            return library

        def provider_complete(self, mdl: str, messages: list[dict[str, Any]], tools: Any = None) -> Any:
            if self._complete_fn is None:
                raise RuntimeError("no model")
            return self._complete_fn(mdl, messages, tools=tools)

        async def broadcast_event(self, message: dict[str, Any]) -> None:
            pass

        def notify_library_changed(self, detail: Optional[dict[str, Any]] = None) -> None:
            pass

    register_creation_studio_routes(
        app,
        _MockMgr(),
        library_provider=lambda: library,
        state_dir_override=state_dir,
    )
    return TestClient(app), store, library


def _resolve_pub_path(pub: dict[str, Any]) -> Path:
    p = Path(pub["file"])
    return p if p.is_absolute() else Path(pub["library_root"]) / p


# --------------------------------------------------------------------------- #
# 1. M2 Micro-Hardening #1: Tier 2 -> Tier 1 Downgrade / Empty Graph Cleanup
# --------------------------------------------------------------------------- #


def test_m3_microhardening_same_work_revision_clears_stale_relationships_and_sections(tmp_path: Path) -> None:
    client, store, library = _build_m3_client(tmp_path)

    created = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "interview",
            "epistemic_mode": "interview",
            "title": "发布治理与降级测试",
            "domain": "release-ops",
            "language": "zh",
        },
    )
    draft_id = created.json()["session"]["draft_id"]
    sess = store.get_session(draft_id)
    assert sess is not None
    sess["tier"] = 2
    sess["judgments"] = [
        {
            "id": "j:canary",
            "focus": "核心发布必须先灰度吗？",
            "statement": "核心服务必须先做 5% 金丝雀灰度观察 15 分钟。",
            "form": "rule",
            "answer_kind": "guidance",
            "method": "tradeoff",
            "applies_when": "常规线上版本发布",
            "reasons": ["缩小故障爆炸半径"],
            "boundaries": "P0 止血热修除外",
            "exceptions": [],
            "misuse": ["禁止无监控形式化灰度"],
            "source_refs": [],
            "quotes": [],
            "quote_verified": True,
            "adoption": "personal",
        },
        {
            "id": "j:rollback",
            "focus": "变更上线前必须验可回滚吗？",
            "statement": "所有数据库结构变更必须先验一键回滚方案，否则禁发。",
            "form": "rule",
            "answer_kind": "guidance",
            "method": "tradeoff",
            "applies_when": "涉及表结构或持久化变更",
            "reasons": ["不可逆迁移会摧毁灰度价值"],
            "boundaries": "离线只读分析库除外",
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
            "id": "rel:1",
            "kind": "support",
            "from": "j:rollback",
            "to": "j:canary",
            "statement": "可回滚保障了金丝雀灰度的止损能力。",
        }
    ]
    sess["reading_sections"] = [
        {"id": "sec:main", "title": "发布防线", "judgments": ["j:canary", "j:rollback"]}
    ]
    store.save_session(sess)

    # Publish 1.0.0 as Tier 2 with relationships + reading sections
    pub1 = publish_session(store, draft_id, library=library)
    assert pub1.get("ok") is True, pub1
    p1 = _resolve_pub_path(pub1)
    r1_sec = kdna_native.read(str(p1), allow_read=True, mode="exact_selection", section="sec:main")
    assert r1_sec.get("ok") is True, "v1.0.0 must have kdna.reading-sections/1"

    # Start same-work revision -> downgrade to Tier 1 (clears relationships & sections!)
    rev_res = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "revise_or_derive",
            "source_asset_id": pub1["asset_id"],
            "source_asset_version": pub1["version"],
            "revision_mode": "revise",
            "language": "zh",
        },
    )
    assert rev_res.status_code == 200
    rev_id = rev_res.json()["session"]["draft_id"]

    # Downgrade to Tier 1 via PATCH /graph
    g_res = client.patch(f"/v1/kdna/studio/sessions/{rev_id}/graph", json={"tier": 1})
    assert g_res.status_code == 200
    assert g_res.json()["session"]["tier"] == 1
    assert g_res.json()["session"]["relationships"] == []
    assert g_res.json()["session"]["reading_sections"] == []

    # Publish v1.0.1 -> old relationships AND old kdna.reading-sections/1 MUST be gone!
    pub2 = publish_session(store, rev_id, library=library, confirm_diff=True, revision_note="降级回轻量 Tier 1")
    assert pub2.get("ok") is True, pub2
    p2 = _resolve_pub_path(pub2)

    val2 = kdna_native.validate(str(p2), system=True)
    assert val2.get("ok") is True, val2
    full2 = kdna_native.read(str(p2), allow_read=True, mode="whole_asset")
    assert full2.get("ok") is True
    c2 = (full2.get("envelope") or {}).get("content") or {}
    assert not (c2.get("relationships") or []), f"Stale relationships leaked into Tier 1 revision: {c2.get('relationships')}"
    sec2 = kdna_native.read(str(p2), allow_read=True, mode="exact_selection", section="sec:main")
    assert sec2.get("ok") is False, f"Stale reading-sections leaked into Tier 1 revision: {sec2}"


# --------------------------------------------------------------------------- #
# 2. M2 Micro-Hardening #2: Git `-c core.fsmonitor=false` Guard
# --------------------------------------------------------------------------- #


def test_m3_microhardening_git_scan_disables_fsmonitor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    repo = tmp_path / "guarded-repo"
    repo.mkdir()
    captured_cmds: list[list[str]] = []
    real_run = subprocess.run

    def _spy_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, list) and cmd and cmd[0] == "git":
            captured_cmds.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    # Init repo before spying
    real_run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
        "GIT_AUTHOR_NAME": "Dev",
        "GIT_AUTHOR_EMAIL": "dev@example.com",
        "GIT_COMMITTER_NAME": "Dev",
        "GIT_COMMITTER_EMAIL": "dev@example.com",
    }
    real_run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True, env=env)
    real_run(["git", "commit", "-m", "feat: initial"], cwd=str(repo), check=True, capture_output=True, env=env)

    monkeypatch.setattr("coworker.kdna_studio_corpus.subprocess.run", _spy_run)
    res = extract_git_repo_corpus(repo)
    assert res.get("ok") is True
    assert len(captured_cmds) >= 2
    for cmd in captured_cmds:
        assert "-c" in cmd and "core.fsmonitor=false" in cmd, f"Missing fsmonitor guard in {cmd}"


# --------------------------------------------------------------------------- #
# 3. Full Field-Level Diff (>6 Modified Items, Zero Truncation) + Health + A/B
# --------------------------------------------------------------------------- #


def test_m3_health_meter_sandbox_ab_no_oracle_leak_and_writeback(tmp_path: Path) -> None:
    llm_calls: list[str] = []

    def _mock_llm(model: str, messages: list[dict[str, Any]], tools: Any = None) -> AssistantTurn:
        sys_txt = messages[0]["content"] if messages else ""
        user_txt = messages[-1]["content"] if messages else ""
        llm_calls.append(sys_txt[:40])
        if "strict KDNA catalog router" in sys_txt:
            # Blind selector sees ONLY catalog focus (must abstain on sourdough baking!)
            if "酸种" in user_txt or "sourdough" in user_txt.lower():
                return AssistantTurn(text='{"selected_ids": [], "reason": "out of domain"}')
            if "灰度" in user_txt or "金丝雀" in user_txt:
                return AssistantTurn(text='{"selected_ids": ["j:canary"], "reason": "matches canary focus"}')
            return AssistantTurn(text='{"selected_ids": ["j:rollback"], "reason": "matches rollback focus"}')
        if "exact_selection" in sys_txt:
            return AssistantTurn(text="【挂载 .kdna】必须先走 5% 金丝雀灰度观察 15 分钟；若触发 P0 资损止血例外，双人复核后可跳级。")
        return AssistantTurn(text="【裸模型】一般可以视进度直接全量上线，或者抽查一下日志即可。")

    client, store, _lib = _build_m3_client(tmp_path, complete_fn=_mock_llm, model="mock-eval-model")
    created = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "interview",
            "epistemic_mode": "interview",
            "title": "线上发布防线准则",
            "domain": "backend-release",
            "language": "zh",
        },
    )
    draft_id = created.json()["session"]["draft_id"]
    sess = store.get_session(draft_id)
    assert sess is not None
    sess["tier"] = 2
    sess["judgments"] = [
        {
            "id": "j:canary",
            "focus": "核心发布必须先灰度吗？",
            "statement": "核心服务必须先做 5% 金丝雀灰度观察 15 分钟。",
            "form": "rule",
            "answer_kind": "guidance",
            "method": "tradeoff",
            "applies_when": "常规线上版本发布",
            "reasons": ["缩小爆炸半径"],
            "boundaries": "仅限常规版本发布",
            "exceptions": [{"condition": "P0 线上资损止血热修", "override": "双人复核后跳级全量"}],
            "misuse": ["禁止无监控形式化灰度"],
            "source_refs": [],
            "quotes": [],
            "quote_verified": True,
            "adoption": "personal",
        },
        {
            "id": "j:rollback",
            "focus": "数据库变更上线前必须验可回滚吗？",
            "statement": "所有数据库结构变更必须先验一键回滚方案，否则禁发。",
            "form": "rule",
            "answer_kind": "guidance",
            "method": "tradeoff",
            "applies_when": "涉及表结构或持久化升级",
            "reasons": ["不可逆迁移会让灰度失效"],
            "boundaries": "",  # Intentionally missing brake to verify Health Meter catches it!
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
            "id": "rel:1",
            "kind": "support",
            "from": "j:rollback",
            "to": "j:canary",
            "statement": "可回滚保障了灰度的止损能力。",
        }
    ]
    sess["reading_sections"] = [
        {"id": "sec:release", "title": "发布防线", "judgments": ["j:canary", "j:rollback"]}
    ]
    store.save_session(sess)

    # 1. Deterministic 4-Metric Health Meter + 3 Grounded Exam Questions
    h_res = client.get(f"/v1/kdna/studio/sessions/{draft_id}/health")
    assert h_res.status_code == 200, h_res.text
    h_data = h_res.json()
    assert h_data["ok"] is True
    metrics = h_data["health_metrics"]
    assert metrics["brake_coverage"]["total"] == 2
    assert metrics["brake_coverage"]["covered"] == 1
    assert metrics["brake_coverage"]["strong_unbraked_ids"] == ["j:rollback"]
    assert metrics["brake_coverage"]["status"] == "risk"
    assert metrics["blind_selection_clarity"]["clear"] == 2
    assert metrics["isolated_nodes"]["count"] == 0
    assert metrics["isolated_nodes"]["status"] == "good"
    # Real CLI 0.47.5 floor_bytes probed deterministically!
    assert metrics["budget_floor"]["available"] is True
    assert metrics["budget_floor"]["overview_ok"] is True
    assert isinstance(metrics["budget_floor"]["floor_bytes"], int) and metrics["budget_floor"]["floor_bytes"] > 0

    questions = h_data["suggested_questions"]
    assert [q["kind"] for q in questions] == ["routine", "boundary_clash", "out_of_scope"]

    # 2. Sandbox A/B on in-scope boundary question + real local attached file
    sample_doc = tmp_path / "release-plan.txt"
    sample_doc.write_text("今晚 21:00 计划直接全量发布支付网关新版本，不走灰度。", encoding="utf-8")

    ab1 = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/sandbox-ab",
        json={
            "prompt": "今晚想直接全量发布支付网关，跳过金丝雀灰度可以吗？",
            "case_kind": "boundary_clash",
            "local_file_path": str(sample_doc),
        },
    )
    assert ab1.status_code == 200, ab1.text
    ab1_data = ab1.json()
    assert ab1_data["ok"] is True
    assert ab1_data["mode"] == "live_llm"
    assert ab1_data["no_oracle_leak_ok"] is True
    assert ab1_data["abstained"] is False
    assert ab1_data["step2_selected_ids"] == ["j:canary"]
    assert ab1_data["step2_selected_ids"] == parse_selection_output(
        ab1_data["step1_raw_output"], {"j:canary", "j:rollback"}
    )
    assert ab1_data["cli_request_id"]
    assert len(ab1_data["hit_brakes"]) >= 2
    assert "金丝雀" in ab1_data["kdna_response"]
    assert ab1_data["bare_response"] != ab1_data["kdna_response"]

    # 3. Sandbox A/B on out-of-scope question MUST cleanly abstain (`selected_ids == []`)!
    ab_out = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/sandbox-ab",
        json={"prompt": questions[2]["prompt"], "case_kind": "out_of_scope"},
    )
    assert ab_out.status_code == 200, ab_out.text
    ab_out_data = ab_out.json()
    assert ab_out_data["ok"] is True
    assert ab_out_data["no_oracle_leak_ok"] is True
    assert ab_out_data["abstained"] is True
    assert ab_out_data["step2_selected_ids"] == []

    # 4. One-click write-back counterexample -> attaches brake to j:rollback -> Health flips to 100% good!
    wb = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/sandbox-ab/writeback",
        json={
            "judgment_id": "j:rollback",
            "field": "boundaries",
            "note": "仅限生产主库，不含临时离线清洗任务",
            "prompt": "临时数据清洗脚本要不要写回滚？",
        },
    )
    assert wb.status_code == 200, wb.text
    assert wb.json()["ok"] is True
    h2 = client.get(f"/v1/kdna/studio/sessions/{draft_id}/health").json()["health_metrics"]
    assert h2["brake_coverage"]["covered"] == 2
    assert h2["brake_coverage"]["strong_unbraked_ids"] == []
    assert h2["brake_coverage"]["status"] == "good"


def test_m3_full_field_level_diff_over_8_modified_judgments_no_truncation(tmp_path: Path) -> None:
    client, store, library = _build_m3_client(tmp_path)
    created = client.post(
        "/v1/kdna/studio/sessions",
        json={"starting_path": "interview", "epistemic_mode": "interview", "title": "全字段差异验证", "domain": "ops", "language": "zh"},
    )
    draft_id = created.json()["session"]["draft_id"]
    sess = store.get_session(draft_id)
    assert sess is not None
    sess["judgments"] = [
        {
            "id": f"j:item-{i}",
            "focus": f"运维防线第 {i} 项怎么定？",
            "statement": f"第 {i} 项初始立场：必须遵守旧阈值 {i}。",
            "form": "rule",
            "answer_kind": "guidance",
            "method": "tradeoff",
            "applies_when": f"场景 {i}",
            "reasons": [f"理由 {i}"],
            "boundaries": f"旧边界 {i}",
            "exceptions": [],
            "misuse": [],
            "source_refs": [],
            "quotes": [],
            "quote_verified": True,
            "adoption": "personal",
        }
        for i in range(1, 9)
    ]
    store.save_session(sess)
    pub1 = publish_session(store, draft_id, library=library)
    assert pub1.get("ok") is True

    # Open revision & modify ALL 8 judgments (>6 old cap!)
    rev_res = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "revise_or_derive",
            "source_asset_id": pub1["asset_id"],
            "source_asset_version": pub1["version"],
            "revision_mode": "revise",
            "language": "zh",
        },
    )
    rev_id = rev_res.json()["session"]["draft_id"]
    for i in range(1, 9):
        p = client.patch(
            f"/v1/kdna/studio/sessions/{rev_id}/judgments/j:item-{i}",
            json={"statement": f"第 {i} 项新立场：收紧为新阈值 {i * 10}。", "boundaries": f"新边界 {i * 10}"},
        )
        assert p.status_code == 200

    prev = client.post(f"/v1/kdna/studio/sessions/{rev_id}/preview-kdna", json={})
    assert prev.status_code == 200, prev.text
    diff_sum = prev.json()["diff_summary"]
    assert diff_sum["ok"] is True
    assert len(diff_sum["changed"]) == 8, f"Must not truncate changed items at 6: {len(diff_sum['changed'])}"
    first_item = diff_sum["changed"][0]
    assert first_item.get("before") and first_item.get("after")
    assert first_item["before"] != first_item["after"]
    assert any(fd["field"] == "statement" for fd in first_item.get("field_diffs") or [])
    assert any(fd["field"] == "boundaries" for fd in first_item.get("field_diffs") or [])


def test_m3_lossless_revision_preserves_and_reconciles_core_qualification_refs(tmp_path: Path) -> None:
    """Real Container 0.6.0 assets (Whitepaper 2.1.0 + exemplars) carry core_expression.qualification_refs
    pointing at judgment boundary IDs (e.g., boundary:origins). Revising statement-only must preserve
    original boundary/exception IDs losslessly; editing boundaries or exceptions must reconcile
    qualification_refs so kdna-core source-pack never fails with READ_CORE_INVALID."""
    repo_root = Path(__file__).resolve().parents[1]
    real_assets = [
        repo_root / "coworker" / "data" / "samples" / "kdna-whitepaper-2.1.0.zh-CN.kdna",
        repo_root / "tests" / "fixtures" / "native-060-samples" / "kdna-human-writing-system-1.0.1.zh-CN.kdna",
        repo_root / "tests" / "fixtures" / "native-060-samples" / "kdna-code-review-system-1.0.2.zh-CN.kdna",
    ]
    for idx, sample_path in enumerate(real_assets):
        assert sample_path.is_file(), f"missing in-repo sample fixture: {sample_path}"
        sub_dir = tmp_path / f"case-{idx}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        client, store, library = _build_m3_client(sub_dir)
        installed = library.install(str(sample_path), source="local")
        assert installed.get("ok") is True, installed
        entry = installed["entry"]

        rev_res = client.post(
            "/v1/kdna/studio/sessions",
            json={
                "starting_path": "revise_or_derive",
                "source_asset_id": entry["asset_id"],
                "source_asset_version": entry["version"],
                "revision_mode": "revise",
            },
        )
        assert rev_res.status_code == 200, rev_res.text
        sess = rev_res.json()["session"]
        rev_id = sess["draft_id"]
        j0 = sess["judgments"][0]

        # 1. Statement-only edit preserves original boundary IDs & qualification_refs losslessly
        p_stmt = client.patch(
            f"/v1/kdna/studio/sessions/{rev_id}/judgments/{j0['id']}",
            json={"statement": f"{j0['statement']}（声明修订回归）"},
        )
        assert p_stmt.status_code == 200, p_stmt.text
        prev1 = client.post(f"/v1/kdna/studio/sessions/{rev_id}/preview-kdna", json={})
        assert prev1.status_code == 200, f"{sample_path.name} stmt-edit failed: {prev1.text}"
        assert prev1.json().get("ok") is True

        # 2. Boundary edit replaces boundary IDs and reconciles core_expression.qualification_refs
        p_bnd = client.patch(
            f"/v1/kdna/studio/sessions/{rev_id}/judgments/{j0['id']}",
            json={"boundaries": f"{j0.get('boundaries') or '默认边界'}（边界修订回归）"},
        )
        assert p_bnd.status_code == 200, p_bnd.text
        prev2 = client.post(f"/v1/kdna/studio/sessions/{rev_id}/preview-kdna", json={})
        assert prev2.status_code == 200, f"{sample_path.name} boundary-edit failed: {prev2.text}"
        assert prev2.json().get("ok") is True

        # 3. Exception edit on a judgment carrying conditional exceptions succeeds cleanly
        je = next((x for x in sess["judgments"] if x.get("exceptions")), None)
        if je is not None:
            updated_excs = list(je["exceptions"])
            updated_excs[0] = {**updated_excs[0], "statement": f"{updated_excs[0].get('statement') or '例外'}（例外修订回归）"}
            p_exc = client.patch(
                f"/v1/kdna/studio/sessions/{rev_id}/judgments/{je['id']}",
                json={"exceptions": updated_excs},
            )
            assert p_exc.status_code == 200, p_exc.text
            prev3 = client.post(f"/v1/kdna/studio/sessions/{rev_id}/preview-kdna", json={})
            assert prev3.status_code == 200, f"{sample_path.name} exception-edit failed: {prev3.text}"
            assert prev3.json().get("ok") is True

