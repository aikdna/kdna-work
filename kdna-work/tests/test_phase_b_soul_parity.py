"""Phase B Soul KDNA parity tests:
1. Stable Keychain `vault_id` migration & folder relocation survival
2. 3-Gate Anti-AI-Echo attribution (`passes_user_quote_grounding`, asymmetric envelope, manager callsite)
3. Calibration Deck (cap 24, confirm with boundary edits/chips, snooze, ignore+undo, settings)
4. 3 Growth Sources (bounded corpus chunker + 1-chunk cursor + PDF/DOCX/MD/URL SSRF, mine-notes, mine-conversations dedup)
5. Cross-device encrypted `.kdna` 4-bucket semantic diff (`added`/`identical`/`boundary_enrichment`/`conflict`) + apply (`calibration_deck`, `direct_restore`, `keep_both_scoped`, New-Mac migration)
6. Clickable `soul_topics` attribution preserved in `resolve_personal_context`, live WS turn events, and persisted assistant messages
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import secrets
import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server.app import create_app
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord
from coworker.soul_kdna import (
    KEYCHAIN_SERVICE,
    MAX_PENDING_CANDIDATES,
    SoulKdnaService,
    _derive_keys,
    _encrypt_state,
    mint_os_auth_receipt,
    passes_user_quote_grounding,
)
from coworker.tools import kdna_authoring, kdna_native
from coworker.tools.kdna_protection import InMemoryKeyStore


class _ScriptedProvider(ProviderClient):
    def __init__(self, turns: list[AssistantTurn]) -> None:
        self._turns = list(turns)
        self.inputs: list[list[dict[str, Any]]] = []

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(tools=True)

    def complete(self, *, model, messages, tools=None, **settings) -> AssistantTurn:
        self.inputs.append(list(messages))
        if self._turns:
            return self._turns.pop(0)
        return AssistantTurn(text="完成。", finish_reason="stop")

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
    if PINNED_CLI_JS.is_file():
        monkeypatch.setenv(kdna_native.ENV_CLI_JS, str(PINNED_CLI_JS))


def _make_manager_and_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, token: str = "phase-b-test-token"
) -> tuple[SessionManager, TestClient, dict[str, str]]:
    monkeypatch.setenv("COWORKER_API_TOKEN", token)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path))
    manager = SessionManager(data_dir=tmp_path, model="test-model")
    manager._soul_service = SoulKdnaService(
        tmp_path,
        key_store=InMemoryKeyStore(),
        debounce_seconds=0.05,
        auth_secret_provider=lambda: token,
    )
    app = create_app(manager)
    headers = {"X-Kdna-Work-Token": token}
    return manager, TestClient(app), headers


def _drain_ws(ws: Any) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    while True:
        frame = ws.receive_json()
        frames.append(frame)
        if frame.get("type") == "turn_end":
            return frames


# --------------------------------------------------------------------------- #
# 1. Stable Keychain `vault_id` Migration & Folder Relocation Survival
# --------------------------------------------------------------------------- #


def test_keychain_vault_id_migration_and_folder_relocation(tmp_path: Path) -> None:
    ks = InMemoryKeyStore()
    old_dir = tmp_path / "old-mac-home"
    soul_dir = old_dir / "soul"
    soul_dir.mkdir(parents=True, exist_ok=True)

    # Seed a legacy pre-Phase-B vault: key ONLY under sha256(old_dir.resolve())[:12], NO vault_id in meta.json!
    master_key = secrets.token_bytes(32)
    encoded_key = base64.urlsafe_b64encode(master_key).decode("ascii")
    legacy_digest = hashlib.sha256(str(old_dir.resolve()).encode("utf-8")).hexdigest()[:12]
    legacy_acct = f"device-master-key:{legacy_digest}"
    ks.set(KEYCHAIN_SERVICE, legacy_acct, encoded_key)

    state_key, _, fp = _derive_keys(master_key)
    legacy_state = {
        "schema_version": 1,
        "asset_id": "aikdna-soul-deadbeef",
        "version": "1.0.3",
        "language": "zh",
        "auto_extract": True,
        "initialized_at": "2026-10-01T00:00:00Z",
        "updated_at": "2026-10-01T00:00:00Z",
        "topics": [
            {
                "id": "topic-legacy1",
                "question": "如何评估技术债偿还时机？",
                "created_at": "2026-10-01T00:00:00Z",
                "updated_at": "2026-10-01T00:00:00Z",
                "judgments": [
                    {
                        "id": "j-legacy1",
                        "statement": "核心主链路的技术债必须在拖慢迭代前主动清偿。",
                        "applies_when": "核心模块",
                        "boundary": "一次性原型例外",
                        "rationale": "",
                        "source_quote": "",
                        "confirmed_at": "2026-10-01T00:00:00Z",
                    }
                ],
            }
        ],
        "candidates": [],
        "ignored_fingerprints": [],
        "export_receipts": [],
    }
    (soul_dir / "soul-state.enc").write_bytes(_encrypt_state(state_key, legacy_state))
    (soul_dir / "meta.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "initialized": True,
                "asset_id": "aikdna-soul-deadbeef",
                "version": "1.0.3",
                "key_fingerprint": fp,
            }
        ),
        encoding="utf-8",
    )

    # The old vault is recognized from disk and opens with one explicit legacy key lookup.
    svc_old = SoulKdnaService(old_dir, key_store=ks, debounce_seconds=0.05)
    original = svc_old.state_path.read_bytes()
    assert svc_old.status()["locked"]
    st_old = svc_old.unlock()["status"]
    assert st_old["initialized"] is True
    assert st_old["topic_count"] == 1
    assert st_old["vault_id"] and st_old["vault_id"].startswith("vault-")
    migrated_vid = st_old["vault_id"]

    # Keep the old entry and record its account for future folder relocation.
    meta_after = json.loads((soul_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta_after["vault_id"] == migrated_vid
    assert meta_after["legacy_keychain_account"] == legacy_acct
    assert ks.values == {(KEYCHAIN_SERVICE, legacy_acct): encoded_key}
    assert svc_old.state_path.read_bytes() == original

    # Relocation changes the computed legacy account, but retains the verified account hint.
    new_dir = tmp_path / "renamed-user-home"
    shutil.copytree(old_dir, new_dir)

    svc_new = SoulKdnaService(new_dir, key_store=ks, debounce_seconds=0.05)
    assert svc_new.status()["locked"]
    st_new = svc_new.unlock()["status"]
    assert st_new["initialized"] is True
    assert st_new["vault_id"] == migrated_vid
    assert st_new["asset_id"] == "aikdna-soul-deadbeef"
    assert st_new["topic_count"] == 1
    assert "核心主链路的技术债" in st_new["topics"][0]["judgments"][0]["statement"]

    # An older partial migration may have added a stable ID without saving the stable entry.
    del meta_after["legacy_keychain_account"]
    svc_old.meta_path.write_text(json.dumps(meta_after), encoding="utf-8")
    partial = SoulKdnaService(old_dir, key_store=ks)
    assert partial.unlock()["code"] == "SOUL_LEGACY_KEY_AVAILABLE"
    assert partial.status()["locked"]
    assert partial.unlock(legacy_key=True)["status"]["vault_id"] == migrated_vid
    assert partial.state_path.read_bytes() == original


# --------------------------------------------------------------------------- #
# 2. 3-Gate Anti-AI-Echo Attribution
# --------------------------------------------------------------------------- #


def test_three_gate_anti_ai_echo_grounding_and_signal_routing(tmp_path: Path) -> None:
    buffett_prior = (
        "巴菲特的投资理念核心包括三点：第一，寻找具备长期护城河的优秀企业；"
        "第二，坚持足够的安全边际以防范下行风险；第三，长期持有并让复利发挥作用。"
    )

    # Gate 3 rejects AI-echo quotes copied from prior_context when user only asked a question
    user_q = "你怎么看巴菲特的投资理念？"
    echo_cand = {
        "signal_kind": "direct_expression",
        "proposed_question": "如何选择长期投资标的？",
        "proposed_statement": "投资必须寻找具备长期护城河的企业并坚持长期复利。",
        "source_quote": "寻找具备长期护城河的优秀企业，让复利发挥作用",
    }
    assert passes_user_quote_grounding(echo_cand, user_q, buffett_prior) is False

    # Also rejects tricky echo where quote is a fragment of user question but statement copies AI prior reply
    sneaky_echo = {
        "signal_kind": "direct_expression",
        "proposed_question": "巴菲特投资理念",
        "proposed_statement": "寻找具备长期护城河的优秀企业并坚持足够的安全边际以防范下行风险",
        "source_quote": "巴菲特的投资理念",
    }
    assert passes_user_quote_grounding(sneaky_echo, user_q, buffett_prior) is False

    # Rejects explicit info_seeking signal even with verbatim user quote
    assert (
        passes_user_quote_grounding(
            {"signal_kind": "info_seeking", "source_quote": "你怎么看巴菲特的投资理念"},
            user_q,
            buffett_prior,
        )
        is False
    )

    # Rejects hallucinated quote not present in user_utterance
    assert (
        passes_user_quote_grounding(
            {"signal_kind": "direct_expression", "source_quote": "完全编造的不存在的原话"},
            "我觉得产品体验要克制简洁",
            None,
        )
        is False
    )

    # Accepts explicit_endorsement when user genuinely adopts a concept from prior_context!
    endorse_user = "我很喜欢你刚才讲的安全边际，我觉得以后看合作和投资项目都得先算最坏情况的承受力。"
    endorse_cand = {
        "signal_kind": "explicit_endorsement",
        "proposed_question": "评估合作与投资项目的首要前提是什么？",
        "proposed_statement": "评估合作与投资项目必须先算最坏情况的承受力，坚持安全边际。",
        "source_quote": "我很喜欢你刚才讲的安全边际，以后看合作和投资项目都得先算最坏情况的承受力",
    }
    assert passes_user_quote_grounding(endorse_cand, endorse_user, buffett_prior) is True

    # Accepts contrastive correction (highest-SNR signal!)
    draft_prior = "尊敬的合作伙伴：非常荣幸向您隆重介绍我们的全新方案！期待携手共创辉煌！"
    correct_user = "这段写得太官方了，以后给我写对外沟通千万别用感叹号和套话。"
    correct_cand = {
        "signal_kind": "correction",
        "proposed_question": "对外沟通文案的语气标准是什么？",
        "proposed_statement": "对外沟通应克制直白，避免官方套话和感叹号。",
        "source_quote": "这段写得太官方了，以后给我写对外沟通千万别用感叹号和套话",
    }
    assert passes_user_quote_grounding(correct_cand, correct_user, draft_prior) is True

    # End-to-end service test with asymmetric prompt inspection + Gate 3 enforcement
    svc = SoulKdnaService(tmp_path, key_store=InMemoryKeyStore(), debounce_seconds=0.05)
    svc.bootstrap(compile_immediately=False)

    # Offline deterministic extractor hard-abstains on pure info-seeking question
    assert svc.extract_candidates(user_q, prior_context=buffett_prior)["added"] == []

    captured_prompts: list[str] = []

    def _echoing_llm(msgs: list[dict[str, str]]) -> str:
        captured_prompts.append(msgs[1]["content"])
        return json.dumps({"candidates": [echo_cand]}, ensure_ascii=False)

    res_echo = svc.extract_candidates(
        user_q,
        prior_context=buffett_prior,
        llm_complete=_echoing_llm,
    )
    assert res_echo["added"] == []
    assert res_echo.get("skipped") == "grounding_rejected"
    assert '<prior_context role="READ_ONLY_REFERENCE">' in captured_prompts[0]
    assert '<user_utterance role="SOLE_AUTHORITY">' in captured_prompts[0]

    # Endorsement passes and populates suggested_boundaries + prior_context_excerpt + target_topic_hint
    def _endorse_llm(_msgs: list[dict[str, str]]) -> str:
        return json.dumps(
            {
                "candidates": [
                    {
                        **endorse_cand,
                        "suggested_boundaries": ["仅限重大投资与长期合作", "小额试错允许例外"],
                    }
                ]
            },
            ensure_ascii=False,
        )

    res_ok = svc.extract_candidates(
        endorse_user,
        prior_context=buffett_prior,
        llm_complete=_endorse_llm,
    )
    assert len(res_ok["added"]) == 1
    c = res_ok["added"][0]
    assert c["signal_kind"] == "explicit_endorsement"
    assert len(c["suggested_boundaries"]) >= 2
    assert c["prior_context_excerpt"]
    assert c["target_topic_hint"]["mode"] == "new"
    assert c["status"] == "pending"


def test_manager_passive_extraction_passes_prior_context_never_current_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path))
    monkeypatch.setattr("coworker.account_wall.production_allowed", lambda: True)
    manager = SessionManager(data_dir=tmp_path, model="test-model")
    svc = SoulKdnaService(tmp_path, key_store=InMemoryKeyStore(), debounce_seconds=0.05)
    svc.bootstrap(compile_immediately=False)
    manager._soul_service = svc

    sid = "sess-anti-echo-1"
    prior_ai = "巴菲特认为安全边际是长期投资的基石。"
    current_user = "我很认同你刚才讲的安全边际，以后做项目都先评估最坏情况的承受力。"
    current_ai = "CURRENT_TURN_AI_REPLY_SENTINEL_NEVER_PASS 好的，我们可以进一步讨论。"
    manager.session_store.save(
        SessionRecord(
            session_id=sid,
            workspace=str(tmp_path),
            model="test-model",
            mode="interactive",
            messages=[
                {"role": "user", "content": "你怎么看巴菲特的投资理念？"},
                {"role": "assistant", "content": prior_ai},
                {"role": "user", "content": current_user, "_client_message_id": "m-turn-2"},
                {"role": "assistant", "content": current_ai},
            ],
            title="投资原则探讨",
        )
    )

    seen_calls: list[dict[str, Any]] = []
    orig_extract = svc.extract_candidates

    def _spy_extract(text: str, **kwargs: Any) -> dict[str, Any]:
        seen_calls.append({"text": text, "prior_context": kwargs.get("prior_context")})
        return orig_extract(text, **kwargs)

    monkeypatch.setattr(svc, "extract_candidates", _spy_extract)
    res = manager.run_personal_learning_sync(sid, source_kind="chat")
    assert res["ok"] is True
    assert len(seen_calls) == 1
    assert seen_calls[0]["text"] == current_user
    assert seen_calls[0]["prior_context"] == prior_ai
    assert "CURRENT_TURN_AI_REPLY_SENTINEL_NEVER_PASS" not in str(seen_calls[0]["prior_context"])


# --------------------------------------------------------------------------- #
# 3. Calibration Deck: Cap 24, Boundary Edits, Snooze, Undo, Terminal Settings
# --------------------------------------------------------------------------- #


def test_calibration_deck_confirm_edits_snooze_undo_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, client, headers = _make_manager_and_client(tmp_path, monkeypatch)
    with client:
        assert client.post("/v1/soul/bootstrap", headers=headers).status_code == 200
        st = client.get("/v1/soul/status", headers=headers).json()
        assert st["candidate_cap"] == 24
        assert st["terminal_label"] == "本机工作端"

        # Rename terminal_label via PATCH /v1/soul/settings (without requiring auto_extract!)
        p1 = client.patch(
            "/v1/soul/settings",
            headers=headers,
            json={"terminal_label": "MacBook Studio 主力机"},
        )
        assert p1.status_code == 200
        assert p1.json()["terminal_label"] == "MacBook Studio 主力机"

        # Seed 3 candidates
        svc = manager.soul_service()
        c1 = svc.extract_candidates("我认为代码评审必须优先检查并发安全与数据一致性。")["added"][0]
        c2 = svc.extract_candidates("我坚持重要对外文档绝不使用空洞的营销词汇。")["added"][0]
        c3 = svc.extract_candidates("我宁愿推迟上线也不愿带着未验证的迁移脚本发布。")["added"][0]
        assert len(c1["suggested_boundaries"]) >= 2

        # Snooze c1 -> moves to back of deck with status="snoozed"
        snz = client.post(f"/v1/soul/candidates/{c1['id']}/snooze", headers=headers)
        assert snz.status_code == 200
        assert snz.json()["candidate_id"] == c1["id"]
        st_snz = snz.json()["status"]
        assert st_snz["snoozed_count"] == 1
        assert st_snz["pending_candidate_count"] == 2
        assert st_snz["candidates"][-1]["id"] == c1["id"]
        assert st_snz["candidates"][-1]["status"] == "snoozed"

        # Ignore c2 -> then Undo restores c2 to pending and clears rejected fingerprint!
        ign = client.post(f"/v1/soul/candidates/{c2['id']}/ignore", headers=headers)
        assert ign.status_code == 200
        assert ign.json()["status"]["pending_candidate_count"] == 1

        undo = client.post(f"/v1/soul/candidates/{c2['id']}/undo", headers=headers)
        assert undo.status_code == 200
        assert undo.json()["candidate"]["id"] == c2["id"]
        assert undo.json()["candidate"]["status"] == "pending"
        assert undo.json()["status"]["pending_candidate_count"] == 2

        # Confirm c3 with edited_conclusion + selected_suggested_boundaries + custom edited_boundaries
        chosen_chip = c3["suggested_boundaries"][0]
        conf = client.post(
            f"/v1/soul/candidates/{c3['id']}/confirm",
            headers=headers,
            json={
                "edited_conclusion": "任何未经演练验证的迁移脚本不得上线，宁可延期交付。",
                "selected_suggested_boundaries": [chosen_chip],
                "edited_boundaries": ["零号安全紧急漏洞修复可走双人复核通道"],
            },
        )
        assert conf.status_code == 200
        j = conf.json()["judgment"]
        assert j["statement"] == "任何未经演练验证的迁移脚本不得上线，宁可延期交付。"
        assert chosen_chip in j["boundary"]
        assert "零号安全紧急漏洞修复" in j["boundary"]
        assert conf.json()["topic"]["origin_terminal"] == "MacBook Studio 主力机"

        # Global mute setting suppresses build_prompt_block cleanly
        assert svc.build_prompt_block("迁移脚本")[0] != ""
        m_on = client.patch("/v1/soul/settings", headers=headers, json={"muted": True})
        assert m_on.status_code == 200 and m_on.json()["muted"] is True
        assert svc.build_prompt_block("迁移脚本") == ("", [])
        m_off = client.patch("/v1/soul/settings", headers=headers, json={"muted": False})
        assert m_off.status_code == 200 and m_off.json()["muted"] is False
        assert svc.build_prompt_block("迁移脚本")[0] != ""


# --------------------------------------------------------------------------- #
# 4. 3 Growth Sources: Corpus Chunker (MD/DOCX/PDF/URL SSRF), Mine Notes & Convs
# --------------------------------------------------------------------------- #


def test_corpus_chunking_cursor_formats_and_ssrf_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, client, headers = _make_manager_and_client(tmp_path, monkeypatch)

    md_doc = (
        "# 第一章 产品哲学\n\n"
        "我认为真正克制的产品设计优先于堆砌功能，宁愿砍掉一半按钮也不让用户困惑。\n\n"
        + ("这是关于克制设计的展开阐述段落。" * 130)
        + "\n\n# 第二章 团队协作\n\n"
        "我坚持关键技术决策必须先写一页纸权衡文档再开会讨论，绝不靠嗓门拍板。\n\n"
        "我的底线是绝不为短期交付速度牺牲核心数据的一致性保障。\n"
    )

    with client:
        assert client.post("/v1/soul/bootstrap", headers=headers).status_code == 200
        # 1. Paste Markdown -> zero-token chunking + immediate chunk 1 extraction!
        r1 = client.post(
            "/v1/soul/grow/corpus",
            headers=headers,
            json={
                "title": "我的产品与工程笔记",
                "source_type": "paste",
                "text": md_doc,
            },
        )
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["ok"] is True
        job = body1["job"]
        assert job["total_chunks"] >= 2
        assert job["completed_chunks"] == 1
        assert job["has_more"] is True
        assert body1["candidates_added"] >= 1
        job_id = job["job_id"]

        # Verify status exposes corpus_jobs summary (without raw chunk blobs)
        st = client.get("/v1/soul/status", headers=headers).json()
        assert any(j["job_id"] == job_id and "chunks" not in j for j in st["corpus_jobs"])
        assert any(c["signal_kind"] == "authored_corpus" for c in st["candidates"])

        # 2. Extract next chunk via cursor endpoint
        r2 = client.post(f"/v1/soul/grow/corpus/{job_id}/next-chunk", headers=headers)
        assert r2.status_code == 200
        assert r2.json()["job"]["completed_chunks"] == 2

        # 3. Delete corpus job cleanly
        r_del = client.delete(f"/v1/soul/grow/corpus/{job_id}", headers=headers)
        assert r_del.status_code == 200
        st_after_del = client.get("/v1/soul/status", headers=headers).json()
        assert not any(j["job_id"] == job_id for j in st_after_del["corpus_jobs"])

        # 4. DOCX file ingestion via content_b64
        from docx import Document

        doc = Document()
        doc.add_heading("投资与风险原则", level=1)
        doc.add_paragraph("我的原则是任何重大资源投入之前必须先量化最坏情况的下行风险。")
        doc.add_heading("长期主义", level=1)
        doc.add_paragraph("我一直相信长期信任复利远比一次性的短期交易收益更重要。")
        buf = io.BytesIO()
        doc.save(buf)
        docx_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        r_docx = client.post(
            "/v1/soul/grow/corpus",
            headers=headers,
            json={
                "source_type": "file",
                "filename": "principles.docx",
                "content_b64": docx_b64,
            },
        )
        assert r_docx.status_code == 200
        assert r_docx.json()["job"]["total_chunks"] == 2
        assert r_docx.json()["job"]["completed_chunks"] == 1
        assert r_docx.json()["candidates_added"] >= 1

        # 4b. Minimal real PDF file ingestion via content_b64
        pdf_stream = b"BT /F1 12 Tf 72 720 Td (My principle is that clarity always matters more than clever abstractions.) Tj ET"
        pdf_objs = [
            b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
            b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
            f"4 0 obj << /Length {len(pdf_stream)} >> stream\n".encode("ascii") + pdf_stream + b"\nendstream endobj\n",
            b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        ]
        pdf_buf = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for obj in pdf_objs:
            offsets.append(len(pdf_buf))
            pdf_buf.extend(obj)
        xref_pos = len(pdf_buf)
        pdf_buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
        for off in offsets[1:]:
            pdf_buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        pdf_buf.extend(
            f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        r_pdf = client.post(
            "/v1/soul/grow/corpus",
            headers=headers,
            json={
                "source_type": "file",
                "filename": "clarity-essay.pdf",
                "content_b64": base64.b64encode(bytes(pdf_buf)).decode("ascii"),
            },
        )
        assert r_pdf.status_code == 200
        assert r_pdf.json()["job"]["total_chunks"] == 1
        assert r_pdf.json()["candidates_added"] >= 1

        # 5. SSRF protection on URL corpus ingest MUST block loopback/private/metadata/non-http
        for bad_url in (
            "http://127.0.0.1:8080/internal",
            "http://localhost:3000/secret",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/admin",
            "http://192.168.1.1/router",
            "file:///etc/passwd",
        ):
            r_bad = client.post(
                "/v1/soul/grow/corpus",
                headers=headers,
                json={"source_type": "url", "url": bad_url},
            )
            assert r_bad.status_code >= 400
            assert r_bad.json()["code"] == "SOUL_CORPUS_SSRF_BLOCKED"

    # 6. Public URL ingestion with mocked fetcher (bypassing live DNS in offline CI via monkeypatch)
    monkeypatch.setattr("coworker.soul_corpus.check_url", lambda url, **_: None)
    url_res = manager.soul_service().create_corpus_job(
        source_type="url",
        url="https://example.org/writing/minimalism",
        url_fetcher=lambda _u: (
            "text/html",
            "<html><head><title>极简写作原则</title></head>"
            "<body><p>我认为好文章的核心在于删去所有无信息量的修饰词，只保留清晰判断。</p></body></html>",
        ),
    )
    assert url_res["ok"] is True
    assert url_res["job"]["title"] == "极简写作原则"
    assert url_res["candidates_added"] >= 1


def test_mine_notes_and_mine_conversations_deduplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, client, headers = _make_manager_and_client(tmp_path, monkeypatch)

    # Seed fragmented notes: 2 normal + 1 protected + 1 withdrawn
    ns = manager.notes_store()
    ns.create_note("我认为架构评审必须优先暴露边界条件与失败恢复路径。")
    ns.create_note("我坚持每季度清理一次过期的临时脚本和无效告警规则。")
    ns.create_note("我的原则是绝不泄露私密备份方案。", protected=True)
    w_note = ns.create_note("我觉得应该撤回的旧想法记录。")["note"]
    ns.delete_note(w_note["id"])

    # Seed desktop conversations: 1 normal multi-turn + 1 ephemeral turn
    manager.session_store.save(
        SessionRecord(
            session_id="conv-mine-1",
            workspace=str(tmp_path),
            model="test-model",
            mode="interactive",
            messages=[
                {"role": "user", "content": "你怎么看巴菲特的投资理念？"},
                {"role": "assistant", "content": "巴菲特强调护城河、安全边际与长期复利。"},
                {
                    "role": "user",
                    "content": "我很认同你刚才讲的安全边际，我觉得重大决策前必须先算清楚兜底承受力。",
                    "_client_message_id": "m2",
                },
                {"role": "assistant", "content": "确实，先算最坏情况能帮你稳住节奏。"},
                {
                    "role": "user",
                    "content": "我绝不在临时对话里沉淀这条秘密原则。",
                    "_ephemeral": True,
                    "_client_message_id": "m3-eph",
                },
                {"role": "assistant", "content": "明白。"},
            ],
            title="战略复盘",
        )
    )

    with client:
        assert client.post("/v1/soul/bootstrap", headers=headers).status_code == 200
        # First mine-notes scans ONLY the 2 eligible notes (skips protected & withdrawn)
        mn1 = client.post("/v1/soul/grow/mine-notes", headers=headers)
        assert mn1.status_code == 200
        assert mn1.json()["scanned"] == 2
        assert mn1.json()["candidates_added"] == 2
        cand_texts = " ".join(c["proposed_statement"] for c in mn1.json()["status"]["candidates"])
        assert "私密备份" not in cand_texts
        assert "撤回" not in cand_texts

        # Second mine-notes is deduplicated via mined_note_ids -> 0 scanned!
        mn2 = client.post("/v1/soul/grow/mine-notes", headers=headers)
        assert mn2.status_code == 200
        assert mn2.json()["scanned"] == 0
        assert mn2.json()["candidates_added"] == 0

        # First mine-conversations skips ephemeral turn & info-seeking question, extracts grounded endorsement!
        mc1 = client.post("/v1/soul/grow/mine-conversations", headers=headers)
        assert mc1.status_code == 200
        assert mc1.json()["scanned"] == 2  # turn 1 (question -> abstains) + turn 2 (endorsement -> extracted)
        assert mc1.json()["candidates_added"] == 1
        all_cands = mc1.json()["status"]["candidates"]
        assert any(c["signal_kind"] == "explicit_endorsement" for c in all_cands)
        assert not any("秘密原则" in c["proposed_statement"] for c in all_cands)

        # Second mine-conversations is deduplicated via mined_turn_keys -> 0 scanned!
        mc2 = client.post("/v1/soul/grow/mine-conversations", headers=headers)
        assert mc2.status_code == 200
        assert mc2.json()["scanned"] == 0
        assert mc2.json()["candidates_added"] == 0


# --------------------------------------------------------------------------- #
# 5. Cross-Device Encrypted .kdna 4-Bucket Diff Preview & Selective Apply
# --------------------------------------------------------------------------- #


def _build_encrypted_ios_style_kdna(tmp_path: Path, passphrase: str) -> bytes:
    """Compile an iOS Build 18-shaped AEAD-encrypted Container 0.6.0 `.kdna`."""
    draft = {
        "format": "kdna.draft/1",
        "timestamp": "2026-12-03T01:00:00Z",
        "asset": {
            "id": "aikdna-soul-ios18001",
            "type": "domain",
            "provenance_mode": "personal",
            "title": "Soul KDNA",
            "summary": "iPhone 端加密个人认知底稿",
            "language": "zh-CN",
            "version": "1.0.7",
            "keywords": ["personal-judgment", "terminal:iPhone 16 Pro"],
        },
        "scope": "仅覆盖本人在手机端明确确认的个人判断。",
        "actors": [{"id": "author", "name": "本人", "kind": "person"}],
        "creator": "author",
        "highest_question": "如何权衡代码清晰度与性能优化？",
        "boundaries": "独立分叉副本，不自动回流手机端。",
        "sections": [
            {"id": "topic:t-ident", "title": "如何权衡代码清晰度与性能优化？", "judgments": ["judgment:j-ident"]},
            {"id": "topic:t-enrich", "title": "对外沟通文案的语气标准是什么？", "judgments": ["judgment:j-enrich"]},
            {"id": "topic:t-conflict", "title": "周五下午是否允许做生产发布？", "judgments": ["judgment:j-conflict"]},
            {"id": "topic:t-added", "title": "选择长期合作伙伴的首要标准是什么？", "judgments": ["judgment:j-added"]},
        ],
        "judgments": [
            {
                "id": "judgment:j-ident",
                "focus": "如何权衡代码清晰度与性能优化？",
                "form": "conclusion",
                "statement": "默认优先保证代码清晰可维护，仅在实测瓶颈处做针对性优化。",
                "applies_when": "常规软件工程开发时",
                "boundaries": "高频交易核心路径除外",
                "answer_kind": "guidance",
                "reasons": [{"statement": "清晰的代码更易演进与排错", "role": "support"}],
            },
            {
                "id": "judgment:j-enrich",
                "focus": "对外沟通文案的语气标准是什么？",
                "form": "conclusion",
                "statement": "对外沟通坚持克制直白，避免官方套话和夸张感叹号。",
                "applies_when": "对外发声或写给客户时",
                "boundaries": "面向大众节日祝福活动可适当放宽语气",
                "answer_kind": "guidance",
                "reasons": [{"statement": "克制更有长期信任感", "role": "support"}],
            },
            {
                "id": "judgment:j-conflict",
                "focus": "周五下午是否允许做生产发布？",
                "form": "conclusion",
                "statement": "只要自动化测试与一键回滚链路完备，周五下午也可以正常发布。",
                "applies_when": "个人小项目快速迭代时",
                "boundaries": "核心计费系统除外",
                "answer_kind": "guidance",
                "reasons": [{"statement": "小步快跑降低单次变更半径", "role": "support"}],
            },
            {
                "id": "judgment:j-added",
                "focus": "选择长期合作伙伴的首要标准是什么？",
                "form": "conclusion",
                "statement": "合作前优先考察对方在逆境中的诚信记录，而非顺境里的承诺。",
                "applies_when": "决定长期业务合作时",
                "boundaries": "一次性标准采购不适用",
                "answer_kind": "guidance",
                "reasons": [{"statement": "逆境最能检验真实底线", "role": "support"}],
            },
        ],
    }
    plain = tmp_path / "ios-plain.kdna"
    enc = tmp_path / "ios-enc.kdna"
    created = kdna_authoring.create_from_kdna_draft(draft, install=False, work_dir=tmp_path, output_file=plain)
    assert created["ok"] is True
    prot = kdna_native.protect(str(plain), str(enc), passphrase=passphrase)
    assert prot["ok"] is True
    return enc.read_bytes()


def test_encrypted_kdna_import_4_bucket_diff_and_apply_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, client, headers = _make_manager_and_client(tmp_path, monkeypatch)
    svc = manager.soul_service()
    svc.bootstrap(compile_immediately=False)

    # Seed local desktop topics matching identical, boundary_enrichment, and conflict
    boot = svc.bootstrap(
        cold_start_answers=[
            {
                "question": "如何权衡代码清晰度与性能优化？",
                "statement": "默认优先保证代码清晰可维护，仅在实测瓶颈处做针对性优化。",
                "boundary": "高频交易核心路径除外",
            },
            {
                "question": "对外沟通文案的语气标准是什么？",
                "statement": "对外沟通坚持克制直白，避免官方套话和夸张感叹号。",
                "boundary": "",
            },
            {
                "question": "周五下午是否允许做生产发布？",
                "statement": "原则上周五下午绝不做生产环境发布，避免周末值班风险。",
                "boundary": "严重故障紧急止血除外",
            },
        ],
        compile_immediately=False,
    )
    for c in boot["candidates"]:
        svc.confirm_candidate(c["id"])

    ios_pass = "PhoneForkPass!2026"
    ios_bytes = _build_encrypted_ios_style_kdna(tmp_path / "ios_build", ios_pass)
    ios_b64 = base64.b64encode(ios_bytes).decode("ascii")

    with client:
        # Missing passphrase -> 400 SOUL_IMPORT_PASSPHRASE_REQUIRED
        r_nopass = client.post(
            "/v1/soul/import/preview",
            headers=headers,
            json={"filename": "iphone-soul.kdna", "content_b64": ios_b64},
        )
        assert r_nopass.status_code == 400
        assert r_nopass.json()["code"] == "SOUL_IMPORT_PASSPHRASE_REQUIRED"

        # Wrong passphrase -> 400 SOUL_IMPORT_DECRYPT_FAILED
        r_badpass = client.post(
            "/v1/soul/import/preview",
            headers=headers,
            json={"filename": "iphone-soul.kdna", "content_b64": ios_b64, "passphrase": "WrongPassword99"},
        )
        assert r_badpass.status_code == 400
        assert r_badpass.json()["code"] == "SOUL_IMPORT_DECRYPT_FAILED"

        # Valid passphrase -> exact 4-bucket classification!
        r_prev = client.post(
            "/v1/soul/import/preview",
            headers=headers,
            json={"filename": "iphone-soul.kdna", "content_b64": ios_b64, "passphrase": ios_pass},
        )
        assert r_prev.status_code == 200
        prev = r_prev.json()
        assert prev["source_terminal"] == "iPhone 16 Pro"
        assert prev["source_asset_id"] == "asset:aikdna-soul-ios18001"
        assert prev["source_version"] == "1.0.7"
        assert prev["counts"] == {
            "added": 1,
            "identical": 1,
            "boundary_enrichment": 1,
            "conflict": 1,
        }
        by_bucket = {it["bucket"]: it for it in prev["items"]}
        assert by_bucket["conflict"]["local_conclusion"]
        assert "面向大众节日祝福" in " ".join(by_bucket["boundary_enrichment"]["incoming_boundaries"])

        # Apply mode 1: calibration_deck (queue added + boundary_enrichment; keep_local on conflict!)
        r_deck = client.post(
            "/v1/soul/import/apply",
            headers=headers,
            json={
                "preview_id": prev["preview_id"],
                "mode": "calibration_deck",
                "decisions": [
                    {"item_id": by_bucket["added"]["item_id"], "action": "accept"},
                    {"item_id": by_bucket["boundary_enrichment"]["item_id"], "action": "accept"},
                    {"item_id": by_bucket["conflict"]["item_id"], "action": "keep_local"},
                ],
            },
        )
        assert r_deck.status_code == 200
        assert r_deck.json()["queued"] == 2
        assert r_deck.json()["skipped"] == 1
        assert r_deck.json()["applied"] == 0
        # Confirming one queued import candidate stamps merged_from provenance!
        added_cand = next(
            c for c in r_deck.json()["status"]["candidates"] if "逆境中的诚信记录" in c["proposed_statement"]
        )
        assert added_cand["source_terminal"] == "iPhone 16 Pro"
        assert added_cand["source_asset_id"] == "asset:aikdna-soul-ios18001"
        c_res = client.post(f"/v1/soul/candidates/{added_cand['id']}/confirm", headers=headers)
        assert c_res.status_code == 200
        assert c_res.json()["topic"]["merged_from"] == {
            "source_asset_id": "asset:aikdna-soul-ios18001",
            "source_terminal": "iPhone 16 Pro",
        }

        # Apply mode 2: direct_restore with keep_both_scoped on the conflict item!
        r_prev2 = client.post(
            "/v1/soul/import/preview",
            headers=headers,
            json={"filename": "iphone-soul.kdna", "content_b64": ios_b64, "passphrase": ios_pass},
        )
        prev2 = r_prev2.json()
        by_b2 = {it["bucket"]: it for it in prev2["items"]}
        r_direct = client.post(
            "/v1/soul/import/apply",
            headers=headers,
            json={
                "preview_id": prev2["preview_id"],
                "mode": "direct_restore",
                "decisions": [
                    {
                        "item_id": by_b2["conflict"]["item_id"],
                        "action": "keep_both_scoped",
                        "local_scope": "仅限团队核心工作项目",
                        "incoming_scope": "仅限个人独立小项目",
                    },
                    {
                        "item_id": by_b2["boundary_enrichment"]["item_id"],
                        "action": "accept",
                    },
                ],
            },
        )
        assert r_direct.status_code == 200
        assert r_direct.json()["applied"] == 2
        topics_after = r_direct.json()["status"]["topics"]
        friday_topic = next(t for t in topics_after if "周五下午" in t["question"])
        assert len(friday_topic["judgments"]) == 2
        assert "仅限团队核心工作项目" in friday_topic["judgments"][0]["boundary"]
        assert "仅限个人独立小项目" in friday_topic["judgments"][1]["boundary"]
        assert friday_topic["merged_from"]["source_terminal"] == "iPhone 16 Pro"

        # Compiled container remains 100% Protocol Neutral (asset_type == "domain") and validates cleanly!
        svc.flush_pending_compile()
        raw = svc.read_raw_kdna_bytes()
        assert raw["ok"] is True
        plain_verify = tmp_path / "verify-merged.kdna"
        plain_verify.write_bytes(raw["raw_bytes"])
        with zipfile.ZipFile(plain_verify) as zf:
            manifest = json.loads(zf.read("kdna.json"))
        assert manifest["asset_type"] == "domain"
        assert kdna_native.validate(str(plain_verify), system=True)["ok"] is True

    # New-Mac Migration end-to-end: export encrypted fork from Desktop A -> direct_restore on brand-new Desktop B!
    receipt = mint_os_auth_receipt("biometric", secret="phase-b-test-token")
    fork_exp = svc.fork_export(
        export_passphrase="NewMacMigration!2026",
        os_auth_receipt=receipt,
        confirmed_risk=True,
    )
    assert fork_exp["ok"] is True

    new_mac_svc = SoulKdnaService(tmp_path / "new-mac-fresh", key_store=InMemoryKeyStore(), debounce_seconds=0.05)
    assert new_mac_svc.is_initialized() is False
    mig_prev = new_mac_svc.preview_import(
        content_b64=fork_exp["bytes_b64"],
        passphrase="NewMacMigration!2026",
        filename=fork_exp["filename"],
    )
    assert mig_prev["ok"] is True
    assert mig_prev["counts"]["added"] >= 4
    decisions = [{"item_id": it["item_id"], "action": "accept"} for it in mig_prev["items"]]
    absent_opt_in = new_mac_svc.apply_import(
        preview_id=mig_prev["preview_id"], mode="direct_restore", decisions=decisions,
    )
    assert absent_opt_in["code"] == "SOUL_NOT_INITIALIZED"
    assert not new_mac_svc.soul_dir.exists()
    mig_apply = new_mac_svc.apply_import(
        preview_id=mig_prev["preview_id"],
        mode="direct_restore",
        decisions=decisions,
        initialize_if_missing=True,
    )
    assert mig_apply["ok"] is True
    assert mig_apply["applied"] == len(mig_prev["items"])
    assert new_mac_svc.status()["topic_count"] >= 4


# --------------------------------------------------------------------------- #
# 6. Clickable Soul Attribution (`soul_topics`) in Chat & WS Turn Events
# --------------------------------------------------------------------------- #


def test_clickable_soul_topics_preserved_in_personal_context_and_ws_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path))
    provider = _ScriptedProvider(
        [
            AssistantTurn(text="基于你的架构原则，建议先补齐边界测试。", finish_reason="stop"),
            AssistantTurn(text="静默灵魂模式下的中性回复。", finish_reason="stop"),
        ]
    )
    manager = SessionManager(data_dir=tmp_path, provider=provider, model="test-model")
    svc = SoulKdnaService(tmp_path, key_store=InMemoryKeyStore(), debounce_seconds=0.05)
    boot = svc.bootstrap(
        cold_start_answers=[
            {
                "question": "如何权衡代码清晰度与性能优化？",
                "statement": "默认优先保证代码清晰可维护，仅在实测瓶颈处做针对性优化。",
            },
            {
                "question": "线上数据库迁移的底线是什么？",
                "statement": "生产库变更必须先准备可验证的回滚脚本再上线。",
            },
        ],
        compile_immediately=False,
    )
    confirmed_ids: list[str] = []
    for c in boot["candidates"]:
        res = svc.confirm_candidate(c["id"])
        confirmed_ids.append(res["topic"]["id"])
    manager._soul_service = svc

    # 1. resolve_personal_context preserves soul_topics alongside soul_topic_count!
    ctx = manager.resolve_personal_context("s-attr", query="代码清晰度与数据库迁移")
    assert ctx["soul_active"] is True
    assert ctx["soul_topic_count"] == 2
    assert len(ctx["soul_topics"]) == 2
    returned_tids = {t["topic_id"] for t in ctx["soul_topics"]}
    assert returned_tids == set(confirmed_ids)
    for topic_ref in ctx["soul_topics"]:
        assert topic_ref["title"]
        assert topic_ref["judgment_count"] == 1
        assert topic_ref["summary"]

    # 2. Live WebSocket turn events + persisted assistant messages carry soul_topics!
    with TestClient(create_app(manager)).websocket_connect("/ws/session/s-attr?agent=cowork") as ws:
        assert ws.receive_json()["type"] == "ready"

        ws.send_json(
            {
                "type": "user_message",
                "client_message_id": "m-soul-1",
                "text": "请帮我评估这次数据库迁移和代码清晰度权衡",
                "judgment_selection": "none",
            }
        )
        f1 = _drain_ws(ws)
        t1_start = next(f["data"] for f in f1 if f["type"] == "turn_start")
        t1_msg = next(f["data"] for f in f1 if f["type"] == "assistant_message")
        t1_end = next(f["data"] for f in f1 if f["type"] == "turn_end")

        for payload in (t1_start, t1_msg, t1_end):
            trace = payload["personal_context_trace"]
            assert trace["soul_active"] is True
            assert trace["soul_topic_count"] == 2
            assert {t["topic_id"] for t in trace["soul_topics"]} == set(confirmed_ids)

        # Turn 2 with soul_muted=True clears soul_topics cleanly
        ws.send_json(
            {
                "type": "user_message",
                "client_message_id": "m-soul-2",
                "text": "本轮静默灵魂",
                "soul_muted": True,
                "judgment_selection": "none",
            }
        )
        f2 = _drain_ws(ws)
        t2_end = next(f["data"] for f in f2 if f["type"] == "turn_end")
        assert t2_end["personal_context_trace"]["soul_active"] is False
        assert t2_end["personal_context_trace"]["soul_topic_count"] == 0
        assert t2_end["personal_context_trace"]["soul_topics"] == []

    # Persisted snapshot keeps soul_topics on assistant message!
    snap = manager.session_messages_snapshot("s-attr")
    assistant_msgs = [m for m in snap["messages"] if m.get("role") == "assistant" and not m.get("tool_calls")]
    assert len(assistant_msgs) == 2
    assert {t["topic_id"] for t in assistant_msgs[0]["personal_context_trace"]["soul_topics"]} == set(confirmed_ids)
    assert assistant_msgs[1]["personal_context_trace"]["soul_topics"] == []


# --------------------------------------------------------------------------- #
# 7. Regression: read_raw_kdna_bytes & flush_pending_compile Never Serve Stale
# --------------------------------------------------------------------------- #


def test_read_raw_kdna_bytes_waits_for_inflight_compile_never_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calling read_raw_kdna_bytes() right after confirm_candidate() — including while a
    debounced background compile is mid-flight after clearing _compile_pending — MUST wait
    for compilation to finish and return the fresh compiled .kdna bytes (never stale v1.0.0)."""
    import threading

    svc = SoulKdnaService(tmp_path, key_store=InMemoryKeyStore(), debounce_seconds=0.05)
    boot = svc.bootstrap(compile_immediately=True)
    assert boot["version"] == "1.0.0"

    # Case 1: Immediate read right after confirm_candidate() (before debounce timer fires)
    ext1 = svc.extract_candidates("我认为每次重大上线必须保留独立可验证的回滚方案。")
    c1 = ext1["added"][0]
    conf1 = svc.confirm_candidate(c1["id"])
    assert conf1["status"]["version"] == "1.0.1"

    raw1 = svc.read_raw_kdna_bytes()
    assert raw1["ok"] is True
    assert raw1["version"] == "1.0.1"
    with zipfile.ZipFile(io.BytesIO(raw1["raw_bytes"])) as zf:
        manifest1 = json.loads(zf.read("kdna.json"))
    assert manifest1["version"] == "1.0.1"
    assert manifest1["asset_type"] == "domain"

    # Case 2: Mid-flight debounced compile race — background timer has already cleared
    # _compile_pending = False and is mid-way inside Node create_from_kdna_draft.
    entered_compile = threading.Event()
    release_compile = threading.Event()
    real_create = kdna_authoring.create_from_kdna_draft

    def _slow_create(*args: Any, **kwargs: Any) -> dict[str, Any]:
        entered_compile.set()
        release_compile.wait(timeout=5.0)
        return real_create(*args, **kwargs)

    monkeypatch.setattr(kdna_authoring, "create_from_kdna_draft", _slow_create)

    ext2 = svc.extract_candidates("我坚持对外公开承诺宁可保守评估也不透支长期信任。")
    c2 = ext2["added"][0]
    conf2 = svc.confirm_candidate(c2["id"])
    assert conf2["status"]["version"] == "1.0.2"

    # Wait until the background debounce thread has entered Node compile (so _compile_pending is False!)
    assert entered_compile.wait(timeout=3.0), "background debounced compile did not start"
    assert svc._compile_pending is False

    # Call read_raw_kdna_bytes() concurrently while compile is STILL mid-flight
    raw_holder: dict[str, Any] = {}

    def _reader() -> None:
        raw_holder["result"] = svc.read_raw_kdna_bytes()

    reader_thread = threading.Thread(target=_reader)
    reader_thread.start()

    # Reader MUST be blocked waiting on _compile_lock, NOT returning stale v1.0.1!
    reader_thread.join(timeout=0.15)
    assert reader_thread.is_alive(), "read_raw_kdna_bytes returned early with stale bytes during in-flight compile"

    # Release the in-flight compile -> reader wakes up and returns fresh v1.0.2 bytes!
    release_compile.set()
    reader_thread.join(timeout=15.0)
    assert not reader_thread.is_alive()

    raw2 = raw_holder["result"]
    assert raw2["ok"] is True
    assert raw2["version"] == "1.0.2"
    with zipfile.ZipFile(io.BytesIO(raw2["raw_bytes"])) as zf:
        manifest2 = json.loads(zf.read("kdna.json"))
    assert manifest2["version"] == "1.0.2"
    assert manifest2["asset_type"] == "domain"
