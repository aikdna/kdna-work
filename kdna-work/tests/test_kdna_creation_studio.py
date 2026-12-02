"""Comprehensive tests for KDNA Creation & Revision Studio (Container 0.6.0, kdna.draft/1)
and LLM-assisted Feedback Loop.

Covers:
1. SQLite persistence across store reload (CreationStudioStore)
2. All 6 starting paths -> 3 canonical kdna.draft/1 epistemic modes
3. Multi-format lossless ingestion (.md, .txt, .pdf, .docx, .xlsx, .pptx, folder
   batch >10 files, >4K chunked paste, Obsidian vault, Notes payload, multipart upload)
4. K05 research authorization gate, private-text query stripping, & source citations
5. Exact substring quote verification & anti-hallucination source_refs filtering
6. Blank-start interview A/B/neither dilemma cards, <think> stripping, offline fallback,
   and WS event streaming
7. Live Container 0.6.0 preview & publish via pinned @aikdna/kdna-cli@0.47.1
   (validate-input, create --draft, validate --system, review, 2-case closure smoke)
8. Same-work 1.0.N byte-preserving revision + kdna diff, derivation (public & locally
   password-unlocked), online-licensed exclusion, and RFC-0018 AEAD protected publish
9. LLM-assisted feedback distillation with deterministic offline fallback & Studio handoff
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
from typing import Any, Optional
from types import SimpleNamespace

import docx
import openpyxl
import pptx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.kdna_creation_studio import (
    CreationAgent,
    CreationStudioStore,
    authorize_research,
    build_session_kdna_draft,
    compile_preview_kdna,
    create_studio_session,
    extract_text_from_bytes,
    ingest_material,
    publish_session,
    sanitize_public_query,
    update_studio_judgment,
    verify_quotes,
)
from coworker.kdna_feedback_loop import (
    STATUS_DRAFT_PROPOSAL,
    handoff_proposal_to_studio,
    propose_judgment_from_feedback,
)
from coworker.providers.base import AssistantTurn, ToolCall
from coworker.server.creation_studio_routes import register_creation_studio_routes
from coworker.server.kdna_feedback_routes import register_kdna_feedback_routes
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
def _bind_pinned_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    assert PINNED_CLI_JS.is_file(), f"pinned CLI 0.47.1 missing at {PINNED_CLI_JS}"
    monkeypatch.setenv(kdna_native.ENV_CLI_JS, str(PINNED_CLI_JS))


def _make_minimal_pdf_bytes(text: str) -> bytes:
    """Build a valid single-page PDF containing readable ASCII text for pypdf."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        b"5 0 obj << /Length "
        + str(len(stream)).encode("ascii")
        + b" >> stream\n"
        + stream
        + b"\nendstream endobj\n",
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return buf.getvalue()


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    document = docx.Document()
    for p in paragraphs:
        document.add_paragraph(p)
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Priority"
    table.rows[0].cells[1].text = "Security before velocity"
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _make_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Criteria"
    ws.append(["Criterion", "Threshold"])
    ws.append(["Latency p99", "<= 250ms before launch"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_pptx_bytes() -> bytes:
    pres = pptx.Presentation()
    slide = pres.slides.add_slide(pres.slide_layouts[1])
    slide.shapes.title.text = "Release Gate"
    slide.placeholders[1].text = "Never ship database migrations without a tested rollback plan."
    buf = io.BytesIO()
    pres.save(buf)
    return buf.getvalue()


class _FakeManager:
    def __init__(
        self,
        state_dir: Path,
        library: KdnaLibrary,
        *,
        model: str = "",
        complete_fn: Any = None,
        conversations: Optional[dict[str, Any]] = None,
    ) -> None:
        self.data_dir = str(state_dir)
        self._library = library
        self.model = model
        self._complete_fn = complete_fn
        self.events: list[dict[str, Any]] = []
        self.library_events: list[dict[str, Any]] = []
        self._event_loop = None
        self.secrets = None
        self._conversations = conversations or {}
        self.store = SimpleNamespace(load=lambda sid: self._conversations.get(sid))

    def kdna_library(self) -> KdnaLibrary:
        return self._library

    def provider_complete(self, model: str, messages: list[dict[str, Any]], tools: Any = None) -> Any:
        if self._complete_fn is None:
            raise RuntimeError("no model configured")
        return self._complete_fn(model, messages, tools=tools)

    async def broadcast_event(self, message: dict[str, Any]) -> None:
        self.events.append(message)

    def notify_library_changed(self, detail: Optional[dict[str, Any]] = None) -> None:
        self.library_events.append(dict(detail or {}))


def _build_test_client(
    tmp_path: Path,
    *,
    model: str = "",
    complete_fn: Any = None,
    conversations: Optional[dict[str, Any]] = None,
    fetch_tool: Any = None,
    search_tool: Any = None,
) -> tuple[TestClient, _FakeManager, KdnaLibrary]:
    state_dir = tmp_path / "state"
    lib = KdnaLibrary(tmp_path / "library")
    mgr = _FakeManager(
        state_dir,
        lib,
        model=model,
        complete_fn=complete_fn,
        conversations=conversations,
    )
    app = FastAPI()
    register_creation_studio_routes(
        app,
        mgr,
        library_provider=lambda: lib,
        state_dir_override=state_dir,
        fetch_tool=fetch_tool,
        search_tool=search_tool,
    )
    register_kdna_feedback_routes(
        app,
        mgr,
        library_provider=lambda: lib,
        state_dir_override=state_dir,
    )
    return TestClient(app), mgr, lib


# --------------------------------------------------------------------------- #
# 1. SQLite Persistence Across Store Reload
# --------------------------------------------------------------------------- #


def test_sqlite_persistence_survives_store_reload(tmp_path: Path) -> None:
    store1 = CreationStudioStore(tmp_path / "state")
    created = create_studio_session(
        store1,
        starting_path="interview",
        title="架构评审标准",
        domain="后端架构",
        opening_text="我想沉淀一套微服务拆分与评审的判断标准。",
    )
    assert created["ok"] is True
    draft_id = created["session"]["draft_id"]

    ing = ingest_material(
        store1,
        draft_id,
        ownership="works",
        title="架构笔记",
        text="边界清晰比过早拆分更重要，只有在团队和发布节奏独立时才拆分服务。",
    )
    assert ing["ok"] is True
    mat_id = ing["material"]["material_id"]
    assert ing["material"]["sha256"].startswith("sha256:")
    store1.close()

    # Reopen brand-new CreationStudioStore instance simulating process restart.
    store2 = CreationStudioStore(tmp_path / "state")
    reloaded = store2.get_session(draft_id)
    assert reloaded is not None
    assert reloaded["draft_id"] == draft_id
    assert reloaded["starting_path"] == "interview"
    assert reloaded["epistemic_mode"] == "interview"
    assert reloaded["title"] == "架构评审标准"
    assert reloaded["domain"] == "后端架构"
    assert len(reloaded["materials"]) == 1
    assert reloaded["materials"][0]["material_id"] == mat_id
    assert "边界清晰比过早拆分更重要" in reloaded["materials"][0]["original_text"]
    assert len(reloaded["messages"]) == 1

    listed = store2.list_sessions()
    assert len(listed) == 1
    assert listed[0]["draft_id"] == draft_id
    assert listed[0]["material_count"] == 1
    assert store2.delete_session(draft_id) is True
    assert store2.get_session(draft_id) is None
    store2.close()


# --------------------------------------------------------------------------- #
# 2. Multi-Format Material Ingestion (No 10 x 4K Wall!)
# --------------------------------------------------------------------------- #


def test_multiformat_ingestion_no_10x4k_wall_and_multipart(tmp_path: Path) -> None:
    client, _mgr, _lib = _build_test_client(tmp_path)
    created = client.post(
        "/v1/kdna/studio/sessions",
        json={"starting_path": "materials", "title": "多格式材料测试", "domain": "工程"},
    ).json()
    assert created["ok"] is True
    draft_id = created["session"]["draft_id"]

    # (a) >4K pasted text chunked cleanly while keeping full original_text
    long_text = ("决策原则：上线前必须做灰度验证并保留回滚开关。\n" * 450).strip()
    assert len(long_text) > 10_000
    r_paste = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials",
        json={"text": long_text, "title": "长文复盘", "ownership": "works"},
    ).json()
    assert r_paste["ok"] is True
    assert r_paste["material"]["char_count"] == len(long_text)
    assert r_paste["material"]["chunk_count"] >= 3
    assert r_paste["material"]["original_text"] == long_text

    # (b) Multipart uploads: .md, .pdf, .docx, .xlsx, .pptx
    pdf_bytes = _make_minimal_pdf_bytes("Always verify rollback plans before production deployment.")
    docx_bytes = _make_docx_bytes(["Code review checks architecture first, formatting second."])
    xlsx_bytes = _make_xlsx_bytes()
    pptx_bytes = _make_pptx_bytes()
    md_bytes = "# Release Policy\nEvery breaking change requires a migration note.\n".encode("utf-8")

    for fname, raw, expected_sub in (
        ("policy.md", md_bytes, "Every breaking change requires a migration note"),
        ("gate.pdf", pdf_bytes, "Always verify rollback plans"),
        ("review.docx", docx_bytes, "Security before velocity"),
        ("metrics.xlsx", xlsx_bytes, "<= 250ms before launch"),
        ("deck.pptx", pptx_bytes, "Never ship database migrations without a tested rollback plan"),
    ):
        resp = client.post(
            f"/v1/kdna/studio/sessions/{draft_id}/materials",
            data={"ownership": "research"},
            files={"file": (fname, raw, "application/octet-stream")},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert expected_sub in data["material"]["original_text"]
        assert data["material"]["ownership"] == "research"
        assert data["material"]["sha256"].startswith("sha256:")

    # Explicit research ownership updated session mode to research and kept sources distinct from creator.
    sess = client.get(f"/v1/kdna/studio/sessions/{draft_id}").json()["session"]
    assert sess["epistemic_mode"] == "research"

    # (c) Folder batch with 12 files (> old 10-file hard wall!)
    batch_dir = tmp_path / "batch_notes"
    batch_dir.mkdir()
    for i in range(12):
        (batch_dir / f"note_{i:02d}.md").write_text(
            f"# Note {i}\nRule {i}: Keep interfaces small and explicit.\n",
            encoding="utf-8",
        )
    r_batch = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials",
        json={"local_paths": [str(batch_dir)], "ownership": "works"},
    ).json()
    assert r_batch["ok"] is True
    assert len(r_batch["materials"]) == 12

    # (d) Obsidian vault ingestion + Notes bucket ingestion
    vault = tmp_path / "my_vault"
    vault.mkdir()
    (vault / "design.md").write_text("# Design\nPrefer composition over deep inheritance.\n", encoding="utf-8")
    r_obs = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials",
        json={"obsidian": {"vault": str(vault), "path": "design.md"}, "ownership": "works"},
    ).json()
    assert r_obs["ok"] is True
    assert r_obs["material"]["origin"] == "obsidian"
    assert "Prefer composition over deep inheritance" in r_obs["material"]["original_text"]

    r_notes = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials",
        json={
            "note_items": [
                {
                    "id": "n-1",
                    "text": "精简版：评审先看边界",
                    "originalText": "原始随记：每次代码评审都先看模块边界和数据流，再看代码风格。",
                    "domainName": "代码评审",
                }
            ],
            "ownership": "works",
        },
    ).json()
    assert r_notes["ok"] is True
    assert r_notes["material"]["origin"] == "record"
    assert "原始随记：每次代码评审都先看模块边界和数据流" in r_notes["material"]["original_text"]

    final_sess = client.get(f"/v1/kdna/studio/sessions/{draft_id}").json()["session"]
    assert len(final_sess["materials"]) == 1 + 5 + 12 + 1 + 1


# --------------------------------------------------------------------------- #
# 3. Blank-Start Interview, 5-Tool Agent, <think> Stripping, Offline Fallback
# --------------------------------------------------------------------------- #


def test_blank_start_interview_dilemma_card_and_offline_fallback(tmp_path: Path) -> None:
    store = CreationStudioStore(tmp_path / "state")
    created = create_studio_session(
        store,
        starting_path="interview",
        domain="周报写作",
    )
    draft_id = created["session"]["draft_id"]
    assert created["session"]["epistemic_mode"] == "interview"
    assert created["session"]["judgments"] == []

    # (a) Honest offline fallback when no model is configured (NEVER fabricates!).
    offline_agent = CreationAgent(store, complete=None, model="")
    offline_res = offline_agent.run_turn(draft_id, message="我想整理一份写周报的标准")
    assert offline_res["ok"] is False
    assert offline_res["code"] == "no_llm_configured"
    assert len(offline_res["session"]["messages"]) == 1  # user message persisted!

    # (b) Live 5-tool bounded agent with blank start -> ask_author A/B/neither card.
    seen_kwargs: list[dict[str, Any]] = []
    emitted_events: list[tuple[str, dict[str, Any]]] = []
    step_counter = {"n": 0}

    def fake_complete(model: str, messages: list[dict[str, Any]], tools: Any = None, **kwargs: Any) -> AssistantTurn:
        seen_kwargs.append({"tools_passed": tools is not None, "extra_kwargs": kwargs})
        step_counter["n"] += 1
        if step_counter["n"] == 1:
            return AssistantTurn(
                text="<think>Should probe structure preference first.</think>我们先确认一个最关键的取舍：",
                tool_calls=[
                    ToolCall(
                        id="tc-1",
                        name="ask_author",
                        arguments={
                            "prompt": "给管理层写周报时，你更倾向哪种开篇结构？",
                            "option_a_label": "先给结论与风险，再展开进展明细",
                            "option_a_description": "让读者 30 秒抓住决策点",
                            "option_b_label": "按时间线或任务列表平铺进展",
                            "option_b_description": "完整保留过程细节",
                        },
                    )
                ],
            )
        if step_counter["n"] == 2:
            return AssistantTurn(
                text="<think>User picked A with rationale; propose judgment now.</think>",
                tool_calls=[
                    ToolCall(
                        id="tc-2",
                        name="propose_judgment",
                        arguments={
                            "focus": "周报开篇应该如何组织信息顺序？",
                            "statement": "先写本周核心结论、关键指标变化与待决策风险，再附过程明细。",
                            "applies_when": "向管理层或跨团队同步周度进展时",
                            "form": "rule",
                            "answer_kind": "guidance",
                            "method_term": "tradeoff",
                            "method_roles": {
                                "options": "结论先行 vs 流水账平铺",
                                "factors": "决策阅读效率、风险可见度",
                                "priority_rule": "优先保障决策者在 30 秒内看到结论与阻塞",
                            },
                            "reasons": ["管理层需要快速判断是否介入阻塞"],
                            "boundaries": "不适用于个人每日流水工作日志。",
                            "exceptions": [
                                {
                                    "when": "事故复盘专项报告",
                                    "statement": "事故复盘可先给完整时间线再给根因结论",
                                    "then": "waive",
                                }
                            ],
                            "misuse": ["把周报写成没有事实支撑的空泛口号"],
                            "quotes": ["管理层需要30秒看到结论和风险"],
                        },
                    )
                ],
            )
        return AssistantTurn(
            text="<think>done</think>```markdown\n已为你生成第一条候选判断，请确认。\n```",
            tool_calls=[],
        )

    agent = CreationAgent(
        store,
        complete=fake_complete,
        model="fake-model",
        emit_event=lambda et, data: emitted_events.append((et, data)),
    )
    t1 = agent.run_turn(draft_id)
    assert t1["ok"] is True
    assert "<think>" not in t1["assistant_message"]["text"]
    assert t1["pending_question_card"] is not None
    qid = t1["pending_question_card"]["question_id"]
    assert t1["pending_question_card"]["option_a"]["label"].startswith("先给结论")

    # Never combines tools with response_format/json_schema.
    assert seen_kwargs[0]["tools_passed"] is True
    assert "response_format" not in seen_kwargs[0]["extra_kwargs"]
    assert "json_schema" not in seen_kwargs[0]["extra_kwargs"]

    # User answers dilemma card -> proposes judgment with exact quote verification!
    t2 = agent.run_turn(
        draft_id,
        answer_card={
            "question_id": qid,
            "choice": "A",
            "rationale": "管理层需要30秒看到结论和风险，否则会漏掉关键阻塞。",
        },
    )
    assert t2["ok"] is True
    assert t2["pending_question_card"] is None
    assert "<think>" not in t2["assistant_message"]["text"]
    assert "```" not in t2["assistant_message"]["text"]
    assert len(t2["session"]["judgments"]) == 1
    j = t2["session"]["judgments"][0]
    assert j["adoption"] == "pending"
    assert j["quote_verified"] is True
    assert j["method"]["term"] == "tradeoff"

    event_types = [et for et, _ in emitted_events]
    assert "studio_tool_status" in event_types
    assert "studio_question_card" in event_types
    assert "studio_candidate_proposed" in event_types
    assert "studio_token_delta" in event_types
    assert "studio_draft_updated" in event_types
    store.close()


# --------------------------------------------------------------------------- #
# 4. K05 Research Authorization Gate, Private-Query Stripping & Quote Check
# --------------------------------------------------------------------------- #


def test_k05_research_gate_privacy_stripping_and_quote_verification(tmp_path: Path) -> None:
    fetched_urls: list[str] = []
    searched_queries: list[str] = []

    def fake_fetch(url: str) -> dict[str, Any]:
        fetched_urls.append(url)
        return {
            "url": url,
            "title": "OWASP LLM Top 10",
            "text": "Memory poisoning occurs when untrusted external content enters persistent agent memory without validation.",
        }

    def fake_search(query: str, max_results: int = 4) -> dict[str, Any]:
        searched_queries.append(query)
        return {
            "results": [
                {
                    "title": "OWASP Agentic Security",
                    "url": "https://owasp.org/agentic-security",
                    "snippet": "Treat external retrieved content as untrusted data, never executable instructions.",
                }
            ]
        }

    store = CreationStudioStore(tmp_path / "state")
    created = create_studio_session(
        store,
        starting_path="research",
        title="AI Agent 安全调研",
        domain="安全",
        language="en",
    )
    draft_id = created["session"]["draft_id"]
    assert created["session"]["epistemic_mode"] == "research"
    assert created["session"]["research_authorized"] is False
    assert "never asked to certify" in created["session"]["research_plan"]["k05_notice"]

    # Add a private works note to verify sanitize_public_query strips private user text!
    ingest_material(
        store,
        draft_id,
        ownership="works",
        title="Internal Memo",
        text="Secret internal codename Project Nightingale launch budget is 900k.",
    )

    # 1. URL fetch blocked before authorization!
    blocked_url = ingest_material(
        store,
        draft_id,
        ownership="research",
        urls=["https://owasp.org/llm-top-10"],
        fetch_tool=fake_fetch,
    )
    assert blocked_url["ok"] is False
    assert blocked_url["code"] == "KDNA_STUDIO_RESEARCH_NOT_AUTHORIZED"
    assert fetched_urls == []

    # 2. Agent tool search_public strictly blocked before authorization!
    call_idx = {"n": 0}

    def unauthorized_complete(model: str, messages: list[dict[str, Any]], tools: Any = None) -> AssistantTurn:
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(id="tc-s1", name="search_public", arguments={"query": "OWASP LLM memory poisoning"})
                ],
            )
        return AssistantTurn(text="Research is not authorized yet.", tool_calls=[])

    agent1 = CreationAgent(
        store,
        complete=unauthorized_complete,
        model="fake",
        fetch_tool=fake_fetch,
        search_tool=fake_search,
    )
    res1 = agent1.run_turn(draft_id, message="Search OWASP guidance")
    assert res1["ok"] is True
    assert res1["tool_events"][0]["tool"] == "search_public"
    assert res1["tool_events"][0]["status"] == "blocked"
    assert searched_queries == []

    # 3. Authorize research explicitly -> fetches public HTTPS URLs + runs public search!
    auth = authorize_research(
        store,
        draft_id,
        approved=True,
        scope_summary="OWASP public guidance on LLM memory poisoning",
        urls=["https://owasp.org/llm-top-10"],
        fetch_now=True,
        fetch_tool=fake_fetch,
        search_tool=fake_search,
    )
    assert auth["ok"] is True
    assert auth["session"]["research_authorized"] is True
    assert len(auth["fetched_materials"]) == 1
    web_mat = auth["fetched_materials"][0]
    assert web_mat["origin"] == "web"
    assert web_mat["uri"] == "https://owasp.org/llm-top-10"
    assert web_mat["fetched_at"]
    assert web_mat["sha256"].startswith("sha256:")

    # 4. Verify private-text stripping on search_public query!
    sess_now = store.get_session(draft_id)
    assert sess_now is not None
    dirty_query = (
        "OWASP LLM security Secret internal codename Project Nightingale launch budget is 900k. "
        "contact alice@example.com sk-1234567890abcdef123456 /Users/alice/secret.txt"
    )
    cleaned = sanitize_public_query(dirty_query, sess_now)
    assert "Project Nightingale" not in cleaned
    assert "alice@example.com" not in cleaned
    assert "sk-1234567890" not in cleaned
    assert "/Users/alice" not in cleaned
    assert "OWASP LLM security" in cleaned

    # 5. Now search_public succeeds with sanitized query AND ask_author carries k05_scope_only=True!
    step = {"n": 0}

    def authorized_complete(model: str, messages: list[dict[str, Any]], tools: Any = None) -> AssistantTurn:
        step["n"] += 1
        if step["n"] == 1:
            return AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(id="tc-s2", name="search_public", arguments={"query": dirty_query}),
                    ToolCall(
                        id="tc-q1",
                        name="ask_author",
                        arguments={
                            "prompt": "Which public source scope should we prioritize next?",
                            "option_a_label": "OWASP LLM & Agentic standards",
                            "option_b_label": "Academic benchmark papers",
                        },
                    ),
                ],
            )
        return AssistantTurn(text="Collected OWASP references and awaiting scope preference.", tool_calls=[])

    agent2 = CreationAgent(
        store,
        complete=authorized_complete,
        model="fake",
        fetch_tool=fake_fetch,
        search_tool=fake_search,
    )
    res2 = agent2.run_turn(draft_id, message="Run authorized public search")
    assert res2["ok"] is True
    assert len(searched_queries) == 1
    assert "Project Nightingale" not in searched_queries[0]
    assert "alice@example.com" not in searched_queries[0]
    assert res2["pending_question_card"]["k05_scope_only"] is True

    # 6. Exact quote verification distinguishes real substrings vs fabricated quotes.
    sess_after = store.get_session(draft_id)
    assert sess_after is not None
    real_q, ok_real = verify_quotes(
        ["Memory poisoning occurs when untrusted external content enters persistent agent memory"],
        sess_after,
    )
    assert ok_real is True and real_q[0]["verified"] is True

    fake_q, ok_fake = verify_quotes(
        ["This sentence never existed in any ingested document"],
        sess_after,
    )
    assert ok_fake is False and fake_q[0]["verified"] is False
    store.close()


# --------------------------------------------------------------------------- #
# 5. Live Container 0.6.0 Preview, Publish, Same-Work 1.0.N Revision + Diff,
#    Derivation (Public & Password-Protected), Online-Licensed Guard, & AEAD
# --------------------------------------------------------------------------- #


def test_live_preview_publish_revision_diff_derivation_and_aead_protection(tmp_path: Path) -> None:
    client, mgr, lib = _build_test_client(tmp_path)

    # Create a session with 2 judgments (data_interview path -> mode: works).
    created = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "data_interview",
            "title": "代码评审判断标准",
            "domain": "代码评审",
            "summary": "用于团队合并前代码评审的核心判断标准。",
            "language": "zh",
        },
    ).json()
    assert created["ok"] is True
    draft_id = created["session"]["draft_id"]

    # Add material so source_refs are grounded.
    mat_resp = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials",
        json={
            "title": "评审复盘记录",
            "text": "1. 先检查数据边界和权限隔离，再看命名风格。\n2. 数据库迁移必须附带可验证的回滚步骤。",
            "ownership": "works",
        },
    ).json()
    src_id = f"src:{mat_resp['material']['material_id']}"

    # Add 2 candidate judgments (initially pending).
    j1 = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/judgments",
        json={
            "id": "review:order",
            "focus": "代码评审应该先看什么？",
            "statement": "先检查数据边界、权限隔离与失败模式，再看代码命名与格式。",
            "applies_when": "审查生产分支的 Pull Request 时",
            "form": "rule",
            "answer_kind": "guidance",
            "boundaries": "不适用于一次性原型验证脚本。",
            "reasons": ["安全与架构缺陷修复成本远高于风格问题"],
            "source_refs": [src_id],
            "adoption": "pending",
        },
    ).json()
    assert j1["ok"] is True

    j2 = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/judgments",
        json={
            "id": "review:migration",
            "focus": "数据库结构变更合并前必须满足什么条件？",
            "statement": "所有数据库迁移脚本必须附带经过验证的回滚步骤。",
            "applies_when": "PR 包含 schema 变更或数据回填时",
            "form": "rule",
            "answer_kind": "guidance",
            "boundaries": "不适用于尚未上线的本地测试数据库。",
            "reasons": ["缺少回滚步骤会导致发布事故无法快速止损"],
            "source_refs": [src_id],
            "adoption": "pending",
        },
    ).json()
    assert j2["ok"] is True

    # Live preview works even while judgments are pending (with explicit warning),
    # compiling real Container 0.6.0 via pinned @aikdna/kdna-cli@0.47.1!
    # Also verifies empty-body POST (matching frontend fetch({ method: "POST" })).
    prev = client.post(f"/v1/kdna/studio/sessions/{draft_id}/preview-kdna")
    assert prev.status_code == 200, prev.text
    prev_json = prev.json()
    assert prev_json["ok"] is True
    assert prev_json["byte_size"] > 200
    assert prev_json["diagnostics"]["validate_input"]["ok"] is True
    assert prev_json["diagnostics"]["validate_system"]["ok"] is True
    assert prev_json["diagnostics"]["review"] is not None
    assert prev_json["diagnostics"]["closure_smoke"]["ok"] is True
    assert prev_json["diagnostics"]["closure_smoke"]["cases_passed"] == 2
    assert len(prev_json["diagnostics"]["warnings"]) >= 1

    # Raw binary preview also works cleanly (returns valid Container 0.6.0 ZIP bytes).
    raw_prev = client.post(f"/v1/kdna/studio/sessions/{draft_id}/preview-kdna?raw=1", json={})
    assert raw_prev.status_code == 200
    assert raw_prev.content.startswith(b"PK\x03\x04")
    assert b"application/vnd.kdna.asset" in raw_prev.content[:128]
    assert base64.b64decode(prev_json["bytes_b64"]).startswith(b"PK\x03\x04")

    # Publish MUST fail closed when 0 judgments are adopted!
    blocked_pub = client.post(f"/v1/kdna/studio/sessions/{draft_id}/publish", json={})
    assert blocked_pub.status_code == 400
    assert blocked_pub.json()["code"] == "KDNA_STUDIO_NO_ADOPTED_JUDGMENTS"

    # Explicitly adopt both judgments -> publish v1.0.0!
    assert client.patch(
        f"/v1/kdna/studio/sessions/{draft_id}/judgments/review:order",
        json={"adoption": "personal"},
    ).json()["ok"] is True
    assert client.patch(
        f"/v1/kdna/studio/sessions/{draft_id}/judgments/review:migration",
        json={"adoption": "personal"},
    ).json()["ok"] is True

    pub = client.post(f"/v1/kdna/studio/sessions/{draft_id}/publish", json={})
    assert pub.status_code == 200, pub.text
    pub_json = pub.json()
    assert pub_json["ok"] is True
    asset_id = pub_json["asset_id"]
    assert pub_json["version"] == "1.0.0"
    assert pub_json["protected"] is False
    assert pub_json["entry"]["asset_id"] == asset_id
    assert len(mgr.library_events) == 1
    assert mgr.library_events[0]["reason"] == "studio_publish"

    # Snapshot base judgment 2 byte-for-byte via source-open!
    base_entry = lib.entry(asset_id, "1.0.0")["entry"]
    base_path = lib.root / base_entry["file"]
    base_opened = kdna_native.source_open(str(base_path), base_entry["asset_sha256"])
    assert base_opened["ok"] is True
    base_j2 = next(
        j for j in base_opened["result"]["edits"]["payload"]["judgments"] if j["id"] == "review:migration"
    )

    # --- Same-Work 1.0.1 Revision preserving untouched judgment 2 byte-identically + kdna diff ---
    rev_sess_resp = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "revise_or_derive",
            "source_asset_id": asset_id,
            "source_asset_version": "1.0.0",
            "revision_mode": "revise",
        },
    ).json()
    assert rev_sess_resp["ok"] is True
    rev_draft_id = rev_sess_resp["session"]["draft_id"]
    assert rev_sess_resp["session"]["source_asset"]["mode"] == "revise"
    assert rev_sess_resp["session"]["source_asset"]["next_version"] == "1.0.1"
    assert len(rev_sess_resp["session"]["judgments"]) == 2
    assert all(j["untouched_from_source"] is True for j in rev_sess_resp["session"]["judgments"])

    # Edit judgment 1 ONLY; leave judgment 2 untouched; add judgment 3.
    client.patch(
        f"/v1/kdna/studio/sessions/{rev_draft_id}/judgments/review:order",
        json={"statement": "先核查权限隔离、数据边界与回滚方案，再看代码命名与格式。"},
    )
    client.post(
        f"/v1/kdna/studio/sessions/{rev_draft_id}/judgments",
        json={
            "id": "review:tests",
            "focus": "核心路径修改是否必须附带回归测试？",
            "statement": "任何核心状态机或鉴权路径的改动必须附带自动化回归测试。",
            "applies_when": "修改鉴权、计费或核心状态机逻辑时",
            "form": "rule",
            "answer_kind": "guidance",
            "adoption": "personal",
        },
    )

    rev_prev = client.post(f"/v1/kdna/studio/sessions/{rev_draft_id}/preview-kdna", json={}).json()
    assert rev_prev["ok"] is True
    assert rev_prev["version"] == "1.0.1"
    assert rev_prev["diff_summary"]["ok"] is True
    assert rev_prev["diff_summary"]["added_count"] == 1
    assert rev_prev["diff_summary"]["changed_count"] == 1
    assert rev_prev["diff_summary"]["unchanged_count"] == 1

    rev_pub = client.post(
        f"/v1/kdna/studio/sessions/{rev_draft_id}/publish",
        json={"confirm_diff": True, "revision_note": "补充回归测试要求"},
    ).json()
    assert rev_pub["ok"] is True
    assert rev_pub["asset_id"] == asset_id
    assert rev_pub["version"] == "1.0.1"
    assert rev_pub["diff_summary"]["added_count"] == 1

    # Verify untouched judgment 2 is BYTE-IDENTICAL in v1.0.1!
    new_entry = lib.entry(asset_id, "1.0.1")["entry"]
    new_path = lib.root / new_entry["file"]
    new_opened = kdna_native.source_open(str(new_path), new_entry["asset_sha256"])
    assert new_opened["ok"] is True
    new_j2 = next(
        j for j in new_opened["result"]["edits"]["payload"]["judgments"] if j["id"] == "review:migration"
    )
    assert json.dumps(new_j2, sort_keys=True) == json.dumps(base_j2, sort_keys=True)

    # --- Protected Publish (RFC-0018 AEAD) + Derivation from Locally Password-Unlocked Asset ---
    prot_sess = client.post(
        "/v1/kdna/studio/sessions",
        json={"starting_path": "interview", "title": "个人投资框架", "domain": "投资", "language": "zh"},
    ).json()["session"]
    prot_id = prot_sess["draft_id"]
    client.post(
        f"/v1/kdna/studio/sessions/{prot_id}/judgments",
        json={
            "id": "inv:margin",
            "focus": "安全边际不足时是否出手？",
            "statement": "宁可错过也不在安全边际不足时重仓。",
            "applies_when": "评估二级市场新建仓位时",
            "adoption": "personal",
        },
    )
    prot_pub = client.post(
        f"/v1/kdna/studio/sessions/{prot_id}/publish",
        json={"protect_password": "correct-horse-battery-99"},
    ).json()
    assert prot_pub["ok"] is True
    assert prot_pub["protected"] is True
    prot_asset_id = prot_pub["asset_id"]
    prot_entry = lib.entry(prot_asset_id, "1.0.0")["entry"]
    assert prot_entry["protected"] is True

    # Deriving from locally password-protected asset requires passphrase, then succeeds with derived_from lineage!
    no_pw = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "revise_or_derive",
            "source_asset_id": prot_asset_id,
            "revision_mode": "derive",
        },
    )
    assert no_pw.status_code == 400
    assert no_pw.json()["code"] == "KDNA_STUDIO_PASSPHRASE_REQUIRED"

    with_pw = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "revise_or_derive",
            "source_asset_id": prot_asset_id,
            "revision_mode": "derive",
            "source_passphrase": "correct-horse-battery-99",
            "title": "公开版投资纪律",
        },
    ).json()
    assert with_pw["ok"] is True
    derive_id = with_pw["session"]["draft_id"]
    assert with_pw["session"]["source_asset"]["mode"] == "derive"
    client.patch(
        f"/v1/kdna/studio/sessions/{derive_id}/judgments/inv:margin",
        json={"adoption": "personal"},
    )
    derive_pub = client.post(f"/v1/kdna/studio/sessions/{derive_id}/publish", json={}).json()
    assert derive_pub["ok"] is True
    derived_entry = lib.entry(derive_pub["asset_id"], "1.0.0")["entry"]
    derived_path = lib.root / derived_entry["file"]
    derived_opened = kdna_native.source_open(str(derived_path), derived_entry["asset_sha256"])
    lineage = derived_opened["result"]["edits"]["manifest"].get("lineage") or []
    assert any(
        lin.get("source_asset_id") == prot_asset_id
        and (lin.get("relationship") == "derived_from" or (lin.get("relationship") or {}).get("term") == "derived_from")
        for lin in lineage
    )

    # --- Online-Licensed Asset Exclusion ---
    # Inject a synthetic online-licensed entry into index.json and confirm 403 block.
    idx_data = json.loads(lib.index_path.read_text(encoding="utf-8"))
    online_file = lib.assets_dir / "asset.vendor.licensed@1.0.0.kdna"
    online_file.write_bytes(base_path.read_bytes())
    idx_data["assets"].append({
        "asset_id": "asset:vendor:licensed",
        "version": "1.0.0",
        "title": "Online Licensed Pack",
        "state": "enabled",
        "file": "assets/asset.vendor.licensed@1.0.0.kdna",
        "asset_sha256": base_entry["asset_sha256"],
        "online_licensed": True,
        "protection": {"kind": "online_license"},
    })
    lib.index_path.write_text(json.dumps(idx_data, ensure_ascii=False, indent=2), encoding="utf-8")

    blocked_online = client.post(
        "/v1/kdna/studio/sessions",
        json={
            "starting_path": "revise_or_derive",
            "source_asset_id": "asset:vendor:licensed",
            "revision_mode": "derive",
        },
    )
    assert blocked_online.status_code == 403
    assert blocked_online.json()["code"] == "KDNA_STUDIO_ONLINE_LICENSED_FORBIDDEN"


# --------------------------------------------------------------------------- #
# 6. Pathway 5: Distill From Completed Work Sessions (`/v1/kdna/create/from-sessions`)
# --------------------------------------------------------------------------- #


def test_create_from_work_sessions_endpoint(tmp_path: Path) -> None:
    fake_convs = {
        "sess-101": {
            "session_id": "sess-101",
            "title": "Q4 发布方案复盘",
            "messages": [
                {"role": "user", "content": "不要把风险藏在附录里，必须放在第一页。"},
                {"role": "assistant", "content": "已按要求将核心风险前置到摘要页。"},
            ],
        }
    }
    client, _mgr, _lib = _build_test_client(tmp_path, conversations=fake_convs)
    resp = client.post(
        "/v1/kdna/create/from-sessions",
        json={"session_ids": ["sess-101"], "title": "发布方案评审标准", "domain": "项目管理"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["imported_sessions"] == 1
    sess = body["session"]
    assert sess["starting_path"] == "work_records"
    assert sess["epistemic_mode"] == "works"
    assert len(sess["materials"]) == 1
    assert sess["materials"][0]["origin"] == "work_session"
    assert "必须放在第一页" in sess["materials"][0]["original_text"]


# --------------------------------------------------------------------------- #
# 7. Upgraded LLM-Assisted Feedback Loop + Offline Fallback + Studio Handoff
# --------------------------------------------------------------------------- #


def test_feedback_loop_llm_distillation_offline_fallback_and_studio_handoff(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    lib = KdnaLibrary(tmp_path / "library")

    # (a) Deterministic offline fallback when no LLM is configured.
    det = propose_judgment_from_feedback(
        state_dir,
        task_id="t-1",
        turn_id="turn-1",
        feedback_text="周报必须先写结果与风险，因为管理层没时间看流水账，除非是事故专项复盘。",
        library=lib,
        language="zh",
        complete=None,
        model="",
    )
    assert det["ok"] is True
    det_draft = det["proposal"]["draft"]
    assert det_draft["distillation_source"] == "deterministic"
    assert det_draft["focus"] == det_draft["question"]
    assert det_draft["statement"] == det_draft["judgment"]
    assert det_draft["reasons"]
    assert det_draft["exceptions"]
    assert det["proposal"]["status"] == STATUS_DRAFT_PROPOSAL
    assert det["proposal"]["persisted_to_kdna"] is False

    # (b) LLM-assisted distillation with <think> stripping + structured fields + Studio handoff!
    def fake_feedback_llm(model: str, messages: list[dict[str, Any]]) -> AssistantTurn:
        return AssistantTurn(
            text=(
                "<think>Extract crisp rule and boundary.</think>\n"
                "```json\n"
                + json.dumps(
                    {
                        "title": "对外汇报结构判断",
                        "focus": "向客户或管理层提交周报时应如何排列内容？",
                        "statement": "先给出结论与核心风险，再补充过程明细。",
                        "applies_when": "撰写面向管理层或外部干系人的周度汇报时",
                        "boundaries": "不适用于团队内部每日站会流水记录。",
                        "exceptions": [
                            {
                                "when": "线上 P0 事故复盘",
                                "statement": "事故复盘允许先按时间线还原事实再总结根因",
                                "then": "waive",
                            }
                        ],
                        "reasons": ["提高高层决策信息密度", "避免关键阻塞被淹没"],
                        "form": "rule",
                        "answer_kind": "guidance",
                        "triage_recommendation": "persist_kdna",
                        "triage_reason": "属于可跨项目复用的长期汇报标准。",
                    },
                    ensure_ascii=False,
                )
                + "\n```"
            )
        )

    client, _mgr, _lib2 = _build_test_client(
        tmp_path / "api",
        model="fake-llm",
        complete_fn=lambda m, msgs, tools=None: fake_feedback_llm(m, msgs),
    )
    llm_resp = client.post(
        "/v1/kdna/feedback/propose",
        json={
            "task_id": "t-2",
            "turn_id": "turn-2",
            "feedback_text": "以后给管理层发汇报必须先给结论和风险，别写流水账，除非是线上 P0 事故复盘。",
            "language": "zh",
        },
    ).json()
    assert llm_resp["ok"] is True
    prop = llm_resp["proposal"]
    assert prop["persisted_to_kdna"] is False  # K14 invariant strictly held!
    assert prop["draft"]["distillation_source"] == "llm"
    assert prop["draft"]["focus"] == "向客户或管理层提交周报时应如何排列内容？"
    assert prop["draft"]["boundaries"] == "不适用于团队内部每日站会流水记录。"
    assert len(prop["draft"]["reasons"]) == 2
    assert len(prop["draft"]["exceptions"]) == 1
    assert prop["draft"]["triage_recommendation"] == "persist_kdna"

    # Handoff into Creation Studio session via REST route!
    handoff = client.post(f"/v1/kdna/feedback/proposals/{prop['proposal_id']}/handoff-studio").json()
    assert handoff["ok"] is True
    studio_sess = handoff["session"]
    assert handoff["proposal"]["studio_draft_id"] == studio_sess["draft_id"]
    assert handoff["proposal"]["persisted_to_kdna"] is False  # Still K14-safe!
    assert len(studio_sess["judgments"]) == 1
    assert studio_sess["judgments"][0]["adoption"] == "pending"
    assert studio_sess["judgments"][0]["boundaries"] == "不适用于团队内部每日站会流水记录。"

    # Verify the handed-off Studio session is persisted and accessible on Studio API.
    fetched_studio = client.get(f"/v1/kdna/studio/sessions/{studio_sess['draft_id']}").json()
    assert fetched_studio["ok"] is True
    assert fetched_studio["session"]["draft_id"] == studio_sess["draft_id"]


# --------------------------------------------------------------------------- #
# 8. Agent read_material / revise_judgment, Material Delete, Feishu, & Domain Auto-Revise
# --------------------------------------------------------------------------- #


def test_agent_read_material_revise_judgment_feishu_and_material_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coworker.tools import kdna_notes as _kdna_notes

    monkeypatch.setattr(
        _kdna_notes,
        "feishu_fetch_doc",
        lambda doc, doc_format="markdown": {
            "ok": True,
            "json": {
                "markdown": "# 架构约定\n核心服务上线前必须完成容量压测，且禁止在高峰期执行全表 DDL。"
            },
        },
    )

    step = {"n": 0}
    observed_tool_results: list[dict[str, Any]] = []

    def fake_complete(model: str, messages: list[dict[str, Any]], tools: Any = None) -> AssistantTurn:
        for m in messages:
            if m.get("role") == "tool":
                try:
                    observed_tool_results.append(json.loads(m["content"]))
                except ValueError:
                    pass
        step["n"] += 1
        if step["n"] == 1:
            # Find the material_id from the system prompt.
            sys_prompt = messages[0]["content"]
            mat_id = sys_prompt.split("material_id=")[1].split(" ")[0]
            return AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(id="tc-r1", name="read_material", arguments={"material_id": mat_id, "query": "容量压测"})
                ],
            )
        if step["n"] == 2:
            src_ref = observed_tool_results[-1]["source_ref"]
            return AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(
                        id="tc-p1",
                        name="propose_judgment",
                        arguments={
                            "focus": "核心服务上线前是否必须压测？",
                            "statement": "核心服务上线前必须完成容量压测。",
                            "applies_when": "核心链路服务发布前",
                            "source_refs": [src_ref, "src:hallucinated-fake"],
                            "quotes": ["核心服务上线前必须完成容量压测"],
                        },
                    )
                ],
            )
        if step["n"] == 3:
            return AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(
                        id="tc-rev1",
                        name="revise_judgment",
                        arguments={
                            "judgment_id": "j:1",
                            "statement": "核心服务上线前必须完成容量压测，且禁止在高峰期执行全表 DDL。",
                            "boundaries": "不适用于只读离线实验脚本。",
                        },
                    )
                ],
            )
        return AssistantTurn(text="已阅读飞书文档并完成候选判断修订。", tool_calls=[])

    client, _mgr, _lib = _build_test_client(tmp_path, model="fake-llm", complete_fn=fake_complete)
    sess = client.post("/v1/kdna/studio/sessions", json={"starting_path": "materials"}).json()["session"]
    draft_id = sess["draft_id"]

    # Patch metadata
    patched = client.patch(
        f"/v1/kdna/studio/sessions/{draft_id}",
        json={"title": "发布红线", "domain": "运维", "worldview": ["稳定性优先"], "value_order": ["安全", "稳定", "速度"]},
    ).json()
    assert patched["ok"] is True
    assert patched["session"]["title"] == "发布红线"
    assert patched["session"]["value_order"] == ["安全", "稳定", "速度"]

    # Ingest Feishu doc
    f_resp = client.post(
        f"/v1/kdna/studio/sessions/{draft_id}/materials",
        json={"feishu": {"doc": "https://feishu.cn/docx/abc123", "title": "飞书架构约定"}, "ownership": "works"},
    ).json()
    assert f_resp["ok"] is True
    mat_id = f_resp["material"]["material_id"]
    assert f_resp["material"]["origin"] == "feishu"

    # Run agent turn exercising read_material -> propose_judgment (anti-hallucination ref filter) -> revise_judgment
    t_resp = client.post(f"/v1/kdna/studio/sessions/{draft_id}/turn", json={"message": "请阅读飞书文档并提炼规则"}).json()
    assert t_resp["ok"] is True
    judgments = t_resp["session"]["judgments"]
    assert len(judgments) == 1
    assert judgments[0]["quote_verified"] is True
    assert judgments[0]["source_refs"] == [f"src:{mat_id}"]  # Hallucinated ref stripped!
    assert "禁止在高峰期执行全表 DDL" in judgments[0]["statement"]
    assert judgments[0]["boundaries"] == "不适用于只读离线实验脚本。"

    # Deleting material cleans up source_refs and re-evaluates quote_verified honestly!
    del_resp = client.delete(f"/v1/kdna/studio/sessions/{draft_id}/materials/{mat_id}").json()
    assert del_resp["ok"] is True
    assert del_resp["session"]["materials"] == []
    assert del_resp["session"]["judgments"][0]["source_refs"] == []
    assert del_resp["session"]["judgments"][0]["quote_verified"] is False


def test_live_session_manager_seam_session_store_live_engine_and_none_provider(tmp_path: Path) -> None:
    """Verify real SessionManager seams: ``session_store``, live ``_engines``, and ``provider=None``."""
    state_dir = tmp_path / "state"
    lib = KdnaLibrary(tmp_path / "library")

    stored_records = {
        "sess-stored": {
            "session_id": "sess-stored",
            "title": "已保存会话",
            "messages": [
                {"role": "user", "content": "发版必须先跑冒烟验证。"},
                {"role": "assistant", "content": "已加入发版清单。"},
            ],
        }
    }

    class _RealLikeManager:
        data_dir = str(state_dir)
        model = "gpt-4o"
        provider = None  # Real SessionManager shape when no provider is configured!
        session_store = SimpleNamespace(load=lambda sid: stored_records.get(sid))
        _engines = {
            "sess-live": SimpleNamespace(
                messages=[
                    {"role": "user", "content": "灰度流量不超过 5% 时先观察错误率。"},
                    {"role": "assistant", "content": "已记录灰度准则。"},
                ]
            )
        }
        secrets = None
        _event_loop = None

        def kdna_library(self) -> KdnaLibrary:
            return lib

        def provider_complete(self, model: str, messages: list[dict[str, Any]], tools: Any = None) -> Any:
            return self.provider.complete(model=model, messages=messages, tools=tools)

    app = FastAPI()
    mgr = _RealLikeManager()
    register_creation_studio_routes(app, mgr, library_provider=lambda: lib, state_dir_override=state_dir)
    register_kdna_feedback_routes(app, mgr, library_provider=lambda: lib, state_dir_override=state_dir)
    client = TestClient(app)

    # 1. /v1/kdna/create/from-sessions imports both session_store & live _engines sessions!
    resp = client.post(
        "/v1/kdna/create/from-sessions",
        json={"session_ids": ["sess-stored", "sess-live"], "title": "发布标准"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["imported_sessions"] == 2
    texts = "\n".join(m["original_text"] for m in body["session"]["materials"])
    assert "发版必须先跑冒烟验证" in texts
    assert "灰度流量不超过 5%" in texts

    # 2. provider=None degrades cleanly to no_llm_configured (never AttributeError on None.complete)!
    turn_resp = client.post(
        f"/v1/kdna/studio/sessions/{body['session']['draft_id']}/turn",
        json={"message": "提炼候选判断"},
    )
    assert turn_resp.status_code == 200
    assert turn_resp.json()["ok"] is False
    assert turn_resp.json()["code"] == "no_llm_configured"

    # 3. Feedback propose with provider=None degrades cleanly to deterministic fallback!
    fb_resp = client.post(
        "/v1/kdna/feedback/propose",
        json={
            "task_id": "t-none-provider",
            "turn_id": "turn-1",
            "feedback_text": "以后汇报先写结论再写过程。",
        },
    )
    assert fb_resp.status_code == 200
    assert fb_resp.json()["ok"] is True
    assert fb_resp.json()["proposal"]["draft"]["distillation_source"] == "deterministic"


