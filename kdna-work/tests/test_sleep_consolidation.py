"""Tests for Wave E Pillar E1 backend:
- PersonalMemoryStore `does_not_apply_when` / `not_when` exception boundaries & five-gate validation
- Deterministic zero-LLM Sleep-Time Consolidation engine (strict K14, 4 proposal kinds, redaction,
  incremental watermark, dismissed fingerprint persistence, privacy/assistant isolation, TOCTOU guard,
  personal_asset version bump, bounded memory_full passthrough, post-turn hook)
- Modular FastAPI routes `/v1/memory/consolidation/*` with sidecar token, login wall, and
  `assistant_access` global-memory write refusal
"""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.conversations import ConversationStore
from coworker.memory.bounded import BoundedMemoryStore, PROFILE_CHAR_LIMIT
from coworker.memory.personal_asset import PersonalMemoryStore, format_memory_asset
from coworker.memory.sleep_consolidation import (
    KIND_CONFLICT,
    KIND_DEDUP_MERGE,
    KIND_EXCEPTION_CANDIDATE,
    KIND_NEW_HABIT,
    MAX_PROPOSALS,
    PROPOSALS_FILENAME,
    STATUS_ACCEPTED,
    STATUS_DISMISSED,
    STATUS_PENDING,
    TARGET_AGENT_NOTES,
    TARGET_PERSONAL_ASSET,
    TARGET_USER_PROFILE,
    accept_proposal,
    consolidate_memory,
    dismiss_proposal,
    list_proposals,
    run_post_turn_consolidation,
)
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app
from coworker.server.memory_consolidation_routes import register_memory_consolidation_routes
from coworker.sessions import SessionRecord
from coworker.tools import kdna_core

FORBIDDEN_JARGON = (
    "kdna:me:preferences",
    "bounded_memory",
    "user_profile.md",
    "agent_notes.md",
    "tripwire",
    "axiom",
)


class _NoopProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="ok", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _write_conv(state_dir: Path, session_id: str, messages: list[dict[str, Any]]) -> Path:
    conv_dir = state_dir / "conversations"
    conv_dir.mkdir(parents=True, exist_ok=True)
    path = conv_dir / f"{session_id}.jsonl"
    content = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages)
    path.write_text(content, encoding="utf-8")
    return path


# ── 1. PersonalMemoryStore `does_not_apply_when` ─────────────────────────────


def test_personal_asset_does_not_apply_when_roundtrip_render_and_five_gate(tmp_path: Path):
    store = PersonalMemoryStore(tmp_path / "mem")
    r1 = store.remember(
        "默认用中文回复",
        applies_when=["日常对话与工作汇报"],
        does_not_apply_when=["撰写英文学术论文时", "  "],
    )
    assert r1["ok"] is True
    assert r1["does_not_apply_when"] == ["撰写英文学术论文时"]

    # `not_when` alias works with a single string on remember() and remember_keyed()
    r2 = store.remember(
        "写周报先给结论",
        not_when="紧急故障复盘时",
    )
    assert r2["ok"] is True
    assert r2["does_not_apply_when"] == ["紧急故障复盘时"]

    r3 = store.remember_keyed(
        "compaction:sess-1",
        "统一使用 Markdown 表格输出对比",
        not_when=["单条短回复", "纯代码输出"],
    )
    assert r3["ok"] is True
    assert r3["does_not_apply_when"] == ["单条短回复", "纯代码输出"]

    commit = store.commit()
    assert commit["ok"] is True
    assert commit["version"] == "0.1.0"

    # Must pass strict KDNA five-gate validation against payload-profile.schema.json
    val = kdna_core.validate(str(store.asset_path))
    assert val["ok"] is True and val["validation"]["overall_valid"] is True

    axioms = store.committed_axioms()
    by_stmt = {a["one_sentence"]: a for a in axioms}
    assert by_stmt["默认用中文回复"]["does_not_apply_when"] == ["撰写英文学术论文时"]
    assert by_stmt["写周报先给结论"]["does_not_apply_when"] == ["紧急故障复盘时"]
    assert by_stmt["统一使用 Markdown 表格输出对比"]["does_not_apply_when"] == [
        "单条短回复",
        "纯代码输出",
    ]

    # Updating an existing axiom with a new exception merges cleanly without duplicating
    r4 = store.remember("默认用中文回复", not_when="给海外客户发邮件时")
    assert r4["ok"] is True and r4["already_present"] is True and r4["updated_exceptions"] is True
    commit2 = store.commit()
    assert commit2["ok"] is True and commit2["version"] == "0.1.1"
    axioms2 = store.committed_axioms()
    assert len(axioms2) == 3
    by_stmt2 = {a["one_sentence"]: a for a in axioms2}
    assert by_stmt2["默认用中文回复"]["does_not_apply_when"] == [
        "撰写英文学术论文时",
        "给海外客户发邮件时",
    ]

    # Resident prompt rendering includes `Does not apply when: ...`
    block = format_memory_asset(axioms2)
    assert "Applies when: 日常对话与工作汇报" in block
    assert "Does not apply when: 撰写英文学术论文时; 给海外客户发邮件时" in block
    assert "Does not apply when: 紧急故障复盘时" in block


# ── 2. Sleep-Time Consolidation: 4 proposal kinds & strict K14 ───────────────


def test_consolidation_emits_all_four_kinds_and_never_auto_writes_memory(tmp_path: Path):
    state = tmp_path / "state"
    p_store = PersonalMemoryStore(state)
    b_store = BoundedMemoryStore(state)

    # Seed existing personal & bounded memory
    p_store.remember("默认用中文回复")
    p_store.remember("回复时总是附带英文双语对照")
    p_store.remember("写周报先给结论")
    assert p_store.commit()["ok"] is True
    initial_version = p_store.committed_version()
    initial_asset_bytes = p_store.asset_path.read_bytes()

    assert b_store.profile.add_many(["写周报时先给结论再附数据"])["ok"] is True
    initial_profile_text = b_store.profile.read()

    # Seed ordinary conversation with new habit, conflict, and exception candidate (+ noise to ignore)
    _write_conv(
        state,
        "sess-ordinary-1",
        [
            {"role": "user", "content": "帮我看看这个报错怎么修？"},
            {"role": "assistant", "content": "好的"},
            {"role": "user", "content": "以后代码注释统一使用英文，不要写冗长废话。"},
            {"role": "user", "content": "以后回复不要再附带英文双语对照了。"},
            {"role": "user", "content": "默认用中文回复，除非是写英文技术论文。"},
            {"role": "user", "content": "写周报先给结论，但紧急故障复盘时除外。"},
            {"role": "user", "content": "From now on, always format SQL keywords in uppercase."},
            {"role": "user", "content": "如果以后要用 Rust 写脚本你觉得行吗？"},
            {"role": "user", "content": "```python\ndef always_test():\n    return True\n```"},
        ],
    )

    res = consolidate_memory(state, personal_store=p_store, bounded_store=b_store)
    assert res["ok"] is True
    assert res["scanned_sessions"] == 1
    assert res["added"] >= 4

    # STRICT K14: neither personal_asset nor bounded memory was touched!
    assert p_store.committed_version() == initial_version
    assert p_store.asset_path.read_bytes() == initial_asset_bytes
    assert b_store.profile.read() == initial_profile_text
    assert b_store.notes.read() == ""

    # Proposals file exists with atomic 0o600 permissions
    prop_file = state / PROPOSALS_FILENAME
    assert prop_file.is_file()
    mode = stat.S_IMODE(prop_file.stat().st_mode)
    assert mode == 0o600

    proposals = res["proposals"]
    kinds = {p["kind"] for p in proposals}
    assert KIND_NEW_HABIT in kinds
    assert KIND_CONFLICT in kinds
    assert KIND_DEDUP_MERGE in kinds
    assert KIND_EXCEPTION_CANDIDATE in kinds

    # Verify exception_candidate captured both leading "除非..." and trailing "...除外"
    exc_props = [p for p in proposals if p["kind"] == KIND_EXCEPTION_CANDIDATE]
    all_not_when = [item for p in exc_props for item in p["not_when_candidates"]]
    assert any("英文技术论文" in x for x in all_not_when)
    assert any("紧急故障复盘" in x for x in all_not_when)

    # Verify conflict detected polarity reversal against "回复时总是附带英文双语对照"
    conflict_props = [p for p in proposals if p["kind"] == KIND_CONFLICT]
    assert any("英文双语对照" in p["existing_statement"] for p in conflict_props)

    # Verify dedup_merge detected overlap between personal_asset and user_profile
    dedup_props = [p for p in proposals if p["kind"] == KIND_DEDUP_MERGE]
    assert any("周报" in p["statement"] for p in dedup_props)
    assert all(len(p["duplicate_statements"]) >= 1 for p in dedup_props)

    # Verify noise (questions, code fences) was NOT turned into proposals
    all_stmts = " ".join(p["statement"] for p in proposals)
    assert "报错怎么修" not in all_stmts
    assert "Rust 写脚本" not in all_stmts
    assert "always_test" not in all_stmts

    # Verify zero forbidden jargon in any user-facing reason text
    for p in proposals:
        reason_low = str(p.get("reason") or "").lower()
        for jargon in FORBIDDEN_JARGON:
            assert jargon not in reason_low


def test_consolidation_redacts_secrets_and_skips_protected_and_assistant_sessions(tmp_path: Path):
    state = tmp_path / "state"
    conv_store = ConversationStore(state)

    # 1. Ordinary session containing secrets + real habit
    secret_key = "sk-ant-secretvalue1234567890abcd"
    aws_key = "AKIAIOSFODNN7EXAMPLE"
    conv_store.save(
        SessionRecord(
            session_id="sess-ordinary",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            messages=[
                {"role": "user", "content": f"我的 api_key={secret_key}，请妥善保管"},
                {
                    "role": "user",
                    "content": f"以后发部署日志一律隐藏 {aws_key} 等凭据字段，保持摘要简短。",
                },
            ],
        )
    )

    # 2. Assistant-bound session in coworker.db — MUST BE SKIPPED
    conv_store.create_assistant_session(
        SessionRecord(
            session_id="sess-assistant",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            assistant_id="asst-private-1",
            messages=[],
        )
    )
    conv_store.save(
        SessionRecord(
            session_id="sess-assistant",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            assistant_id="asst-private-1",
            messages=[{"role": "user", "content": "以后所有邮件一律使用德语回复，绝不用中文。"}],
        )
    )

    # 3. Project member protected session in coworker.db — MUST BE SKIPPED
    proj_sid = "p0123456789ab#member1#conversation"
    conv_store.create_project_member_session(
        SessionRecord(
            session_id=proj_sid,
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            project_id="p0123456789ab",
            project_member_id="member1",
            messages=[],
        )
    )
    conv_store.save(
        SessionRecord(
            session_id=proj_sid,
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            project_id="p0123456789ab",
            project_member_id="member1",
            messages=[{"role": "user", "content": "以后所有汇报一律用西班牙语输出。"}],
        )
    )

    # 4. Raw jsonl carrying protected_session marker without DB entry — MUST BE SKIPPED
    _write_conv(
        state,
        "sess-marked-protected",
        [
            {
                "role": "user",
                "protected_session": True,
                "content": "以后所有回复一律用法语输出。",
            }
        ],
    )

    res = consolidate_memory(state)
    assert res["ok"] is True
    assert res["scanned_sessions"] == 1

    raw_file = (state / PROPOSALS_FILENAME).read_text(encoding="utf-8")
    # Zero unredacted secrets anywhere in persisted proposals
    assert secret_key not in raw_file
    assert aws_key not in raw_file
    assert "[redacted]" in raw_file

    # Zero leakage from assistant or protected sessions
    assert "德语" not in raw_file
    assert "西班牙语" not in raw_file
    assert "法语" not in raw_file
    assert "sess-assistant" not in raw_file
    assert proj_sid not in raw_file


def test_consolidation_incremental_watermark_dedup_cap_and_dismiss_persistence(tmp_path: Path):
    state = tmp_path / "state"
    _write_conv(
        state,
        "sess-1",
        [{"role": "user", "content": "以后写总结一律先列出三条核心行动项。"}],
    )

    first = consolidate_memory(state)
    assert first["scanned_sessions"] == 1
    assert first["added"] == 1
    pid = first["proposals"][0]["proposal_id"]

    # Second scan without file edits hits watermark and adds 0 duplicates
    second = consolidate_memory(state)
    assert second["scanned_sessions"] == 0
    assert second["skipped_unchanged"] == 1
    assert second["added"] == 0
    assert second["pending_count"] == 1

    # Dismissing records fingerprint so even force_rescan=True never resurrects it
    dis = dismiss_proposal(pid, state_dir=state, reason="一次性要求")
    assert dis["ok"] is True
    assert dis["status"] == STATUS_DISMISSED

    third = consolidate_memory(state, force_rescan=True)
    assert third["added"] == 0
    assert third["pending_count"] == 0

    # Cap at MAX_PROPOSALS (50)
    msgs = [
        {"role": "user", "content": f"以后输出报告第{i}条规则必须附带编号标题#{i}。"}
        for i in range(70)
    ]
    _write_conv(state, "sess-many", msgs)
    capped = consolidate_memory(state)
    assert capped["ok"] is True
    assert capped["pending_count"] <= MAX_PROPOSALS
    persisted = json.loads((state / PROPOSALS_FILENAME).read_text(encoding="utf-8"))
    assert len(persisted["proposals"]) <= MAX_PROPOSALS


def test_accept_proposal_k14_strict_version_bump_bounded_full_and_toctou_lock(tmp_path: Path):
    state = tmp_path / "state"
    p_store = PersonalMemoryStore(state)
    b_store = BoundedMemoryStore(state)
    p_store.remember("默认用中文回复")
    p_store.commit()
    assert p_store.committed_version() == "0.1.0"

    _write_conv(
        state,
        "sess-accept",
        [
            {"role": "user", "content": "默认用中文回复，除非是写英文技术文档。"},
            {"role": "user", "content": "以后代码评审总是先指出安全风险再谈风格细节。"},
        ],
    )
    scan = consolidate_memory(state, personal_store=p_store, bounded_store=b_store)
    exc_prop = next(p for p in scan["proposals"] if p["kind"] == KIND_EXCEPTION_CANDIDATE)
    habit_prop = next(p for p in scan["proposals"] if p["kind"] == KIND_NEW_HABIT)

    # K14 strict boolean check: False / None / "true" / 1 all refused with 0 mutation
    for bad_confirm in (False, None, "true", 1):
        refused = accept_proposal(
            exc_prop["proposal_id"],
            confirmed_by_user=bad_confirm,  # type: ignore[arg-type]
            state_dir=state,
            personal_store=p_store,
        )
        assert refused["ok"] is False
        assert refused["code"] == "MEMORY_K14_USER_CONFIRMATION_REQUIRED"
    assert p_store.committed_version() == "0.1.0"

    # Accept exception_candidate -> bumps 0.1.0 -> 0.1.1 and writes does_not_apply_when
    ok_exc = accept_proposal(
        exc_prop["proposal_id"],
        confirmed_by_user=True,
        state_dir=state,
        personal_store=p_store,
        target=TARGET_PERSONAL_ASSET,
    )
    assert ok_exc["ok"] is True
    assert ok_exc["version"] == "0.1.1"
    ax = p_store.committed_axioms()[0]
    assert ax["one_sentence"] == "默认用中文回复"
    assert any("英文技术文档" in x for x in ax["does_not_apply_when"])
    assert kdna_core.validate(str(p_store.asset_path))["validation"]["overall_valid"] is True

    # Cannot dismiss an already-accepted proposal
    dis_err = dismiss_proposal(exc_prop["proposal_id"], state_dir=state)
    assert dis_err["ok"] is False and dis_err["code"] == "PROPOSAL_ALREADY_ACCEPTED"

    # Honest `memory_full` passthrough when bounded store has no remaining room
    filler = "A" * (PROFILE_CHAR_LIMIT - 5)
    assert b_store.profile.add_many([filler])["ok"] is True
    full_res = accept_proposal(
        habit_prop["proposal_id"],
        confirmed_by_user=True,
        target=TARGET_USER_PROFILE,
        state_dir=state,
        bounded_store=b_store,
    )
    assert full_res["ok"] is False
    assert full_res["code"] == "MEMORY_FULL"
    assert full_res["error"] == "memory_full"
    assert full_res["char_limit"] == PROFILE_CHAR_LIMIT
    assert full_res["over_by"] > 0
    # Proposal rolls back cleanly to pending so user can retry into another target
    assert list_proposals(state, status=STATUS_PENDING)["pending_count"] == 1

    # Concurrent double-accept TOCTOU guard: only ONE thread wins
    results: list[dict[str, Any]] = []
    barrier = threading.Barrier(2)

    def _worker():
        barrier.wait()
        r = accept_proposal(
            habit_prop["proposal_id"],
            confirmed_by_user=True,
            target=TARGET_PERSONAL_ASSET,
            state_dir=state,
            personal_store=p_store,
        )
        results.append(r)

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    ok_count = sum(1 for r in results if r.get("ok") is True)
    fail_count = sum(1 for r in results if r.get("ok") is False)
    assert ok_count == 1 and fail_count == 1
    assert p_store.committed_version() == "0.1.2"


def test_run_post_turn_consolidation_hook_respects_isolation_and_never_raises(tmp_path: Path):
    state = tmp_path / "state"
    _write_conv(
        state,
        "sess-hook-ok",
        [{"role": "user", "content": "以后所有方案都先写一页执行摘要。"}],
    )
    _write_conv(
        state,
        "sess-hook-asst",
        [{"role": "user", "content": "以后全部改成日语回复。"}],
    )

    notifications: list[str] = []

    class _FakeAccess:
        def binding(self, sid: str) -> str:
            return "asst-1" if sid == "sess-hook-asst" else ""

    class _FakeRuntime:
        def protected_session(self, sid: str) -> bool:
            return sid == "sess-hook-protected"

    class _FakeManager:
        data_dir = state
        personal_memory_store = PersonalMemoryStore(state)
        bounded_memory = BoundedMemoryStore(state)
        assistant_access = _FakeAccess()
        assistant_project_runtime = _FakeRuntime()

        def _is_member_conversation(self, sid: str) -> bool:
            return sid == "sess-hook-member"

        def notify_data_changed(self, topic: str) -> None:
            notifications.append(topic)

    mgr = _FakeManager()

    # Excluded sessions are skipped immediately
    assert run_post_turn_consolidation(mgr, "sess-hook-asst")["skipped"] is True
    assert run_post_turn_consolidation(mgr, "sess-hook-protected")["skipped"] is True
    assert run_post_turn_consolidation(mgr, "sess-hook-member")["skipped"] is True

    # Ordinary session scans cleanly, emits proposal, notifies GUI, never writes memory
    r = run_post_turn_consolidation(mgr, "sess-hook-ok")
    assert r["ok"] is True
    assert r["added"] == 1
    assert notifications == ["memory"]
    assert not mgr.personal_memory_store.asset_exists()

    # Even if manager is broken, hook swallows exception and never raises
    class _BrokenManager:
        @property
        def data_dir(self):
            raise RuntimeError("boom")

    err = run_post_turn_consolidation(_BrokenManager(), "sess-x")
    assert err["ok"] is False


# ── 3. Modular FastAPI routes + global token/wall auth + assistant isolation ─


def test_consolidation_routes_full_lifecycle_and_auth_gates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    manager = SessionManager(workspace=tmp_path, data_dir=data_dir, provider=_NoopProvider())

    # Seed an ordinary conversation & an assistant-bound session
    manager.session_store.save(
        SessionRecord(
            session_id="sess-http-1",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            messages=[
                {"role": "user", "content": "以后给我的周报默认用中文写，先给结论再给明细。"},
                {"role": "user", "content": "以后输出会议纪要总是列出负责人和截止时间。"},
            ],
        )
    )
    manager.session_store.create_assistant_session(
        SessionRecord(
            session_id="sess-http-asst",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            assistant_id="asst-99",
            messages=[],
        )
    )

    monkeypatch.setenv("COWORKER_API_TOKEN", "sidecar-secret-token")
    app = create_app(manager)
    register_memory_consolidation_routes(app, manager)
    client = TestClient(app)

    # 1. Global sidecar token gate enforced (401 without token)
    unauth = client.get("/v1/memory/consolidation/proposals")
    assert unauth.status_code == 401

    headers = {"X-Kdna-Work-Token": "sidecar-secret-token"}

    # 2. GET with ?refresh=1 triggers deterministic scan
    listed = client.get("/v1/memory/consolidation/proposals?refresh=1", headers=headers)
    assert listed.status_code == 200
    body = listed.json()
    assert body["ok"] is True
    assert body["refreshed"] is True
    assert body["pending_count"] >= 2
    p0, p1 = body["proposals"][0], body["proposals"][1]

    # 3. K14 enforced on HTTP route: missing / false confirmed_by_user -> 400
    bad_accept = client.post(
        f"/v1/memory/consolidation/proposals/{p0['proposal_id']}/accept",
        headers=headers,
        json={"confirmed_by_user": False},
    )
    assert bad_accept.status_code == 400
    assert bad_accept.json()["code"] == "MEMORY_K14_USER_CONFIRMATION_REQUIRED"

    # 4. Restricted assistant_access context CANNOT write into global personal memory -> 403
    asst_blocked_by_id = client.post(
        f"/v1/memory/consolidation/proposals/{p0['proposal_id']}/accept",
        headers=headers,
        json={"confirmed_by_user": True, "assistant_id": "asst-99"},
    )
    assert asst_blocked_by_id.status_code == 403
    assert asst_blocked_by_id.json()["code"] == "ASSISTANT_MEMORY_NOT_ENABLED"

    asst_blocked_by_sid = client.post(
        f"/v1/memory/consolidation/proposals/{p0['proposal_id']}/accept",
        headers=headers,
        json={"confirmed_by_user": True, "session_id": "sess-http-asst"},
    )
    assert asst_blocked_by_sid.status_code == 403

    # 5. Legitimate user confirmation writes versioned personal_asset with `not_when`
    ok_accept = client.post(
        f"/v1/memory/consolidation/proposals/{p0['proposal_id']}/accept",
        headers=headers,
        json={
            "confirmed_by_user": True,
            "not_when": "对外英文邮件时",
            "target": TARGET_PERSONAL_ASSET,
        },
    )
    assert ok_accept.status_code == 200
    acc_json = ok_accept.json()
    assert acc_json["ok"] is True
    assert acc_json["version"] == "0.1.0"
    assert acc_json["does_not_apply_when"] == ["对外英文邮件时"]
    assert manager.personal_memory_store.asset_exists()

    # 6. Dismiss second proposal -> 200 and never resurfaces on ?refresh=1
    ok_dismiss = client.post(
        f"/v1/memory/consolidation/proposals/{p1['proposal_id']}/dismiss",
        headers=headers,
        json={"reason": "不需要"},
    )
    assert ok_dismiss.status_code == 200
    assert ok_dismiss.json()["status"] == STATUS_DISMISSED

    after = client.get("/v1/memory/consolidation/proposals?refresh=1", headers=headers).json()
    remaining_ids = {p["proposal_id"] for p in after["proposals"]}
    assert p0["proposal_id"] not in remaining_ids
    assert p1["proposal_id"] not in remaining_ids

    # 7. Login wall gate enforced when KDNWORK_WALL_ENABLED=1
    monkeypatch.setenv("KDNWORK_WALL_ENABLED", "1")
    from coworker import account_wall

    monkeypatch.setattr(account_wall, "request_allowed", lambda method, path: False)
    walled = client.get("/v1/memory/consolidation/proposals", headers=headers)
    assert walled.status_code in (401, 403)


def test_accept_conflict_and_dedup_merge_replace_and_consolidate_cleanly(tmp_path: Path):
    state = tmp_path / "state"
    p_store = PersonalMemoryStore(state)
    b_store = BoundedMemoryStore(state)

    # Seed two near-duplicate personal axioms (one carrying an exception) + one entry to supersede via retraction
    p_store.remember("写周报先给结论", does_not_apply_when=["紧急故障复盘时"])
    p_store.remember("写周报先给结论并附关键数据")
    p_store.remember("周报默认采用纯文字输出")
    assert p_store.commit()["ok"] is True
    assert p_store.committed_version() == "0.1.0"

    # Retraction in conversation overrides "周报默认采用纯文字输出" via compaction_facts
    _write_conv(
        state,
        "sess-retract",
        [
            {
                "role": "user",
                "content": "更正一下，周报不再采用纯文字输出，改为必须用 Markdown 表格输出。",
            }
        ],
    )

    scan = consolidate_memory(state, personal_store=p_store, bounded_store=b_store)
    assert scan["ok"] is True
    props = scan["proposals"]

    # Exactly ONE conflict proposal against "周报默认采用纯文字输出" (no duplicate emission)
    conflicts = [
        p
        for p in props
        if p["kind"] == KIND_CONFLICT and "纯文字输出" in p.get("existing_statement", "")
    ]
    assert len(conflicts) == 1
    conflict_prop = conflicts[0]

    # Dedup merge proposal between the two near-duplicate周报先给结论 axioms
    merges = [
        p
        for p in props
        if p["kind"] == KIND_DEDUP_MERGE and "写周报先给结论" in p.get("statement", "")
    ]
    assert len(merges) >= 1
    merge_prop = merges[0]
    assert len(merge_prop["duplicate_statements"]) == 2

    # Accept dedup_merge -> collapses 2 axioms into 1 and preserves does_not_apply_when
    m_res = accept_proposal(
        merge_prop["proposal_id"],
        confirmed_by_user=True,
        target=TARGET_PERSONAL_ASSET,
        state_dir=state,
        personal_store=p_store,
    )
    assert m_res["ok"] is True
    assert m_res["version"] == "0.1.1"
    axioms_after_merge = p_store.committed_axioms()
    assert len(axioms_after_merge) == 2
    merged_ax = next(a for a in axioms_after_merge if "写周报先给结论" in a["one_sentence"])
    assert merged_ax["does_not_apply_when"] == ["紧急故障复盘时"]

    # Accept conflict -> replaces superseded axiom cleanly in ONE bump (0.1.1 -> 0.1.2)
    c_res = accept_proposal(
        conflict_prop["proposal_id"],
        confirmed_by_user=True,
        target=TARGET_PERSONAL_ASSET,
        state_dir=state,
        personal_store=p_store,
    )
    assert c_res["ok"] is True
    assert c_res["version"] == "0.1.2"
    final_stmts = [a["one_sentence"] for a in p_store.committed_axioms()]
    assert "周报默认采用纯文字输出" not in final_stmts
    assert any("Markdown" in s or "表格" in s for s in final_stmts)
    assert kdna_core.validate(str(p_store.asset_path))["validation"]["overall_valid"] is True


# ── 4. Wave E Red-Team Adversarial Regression Tests (E1 P0 + P1) ─────────────


def test_e1_p0_1_redact_text_covers_all_adversarial_credential_families_and_cjk_boundaries(
    tmp_path: Path,
):
    from coworker.growth.reflector import redact_text

    # 20+ adversarial samples covering CJK-adjacent tokens, all provider prefixes, JWT,
    # URL creds, Basic auth, Chinese fullwidth/halfwidth KV with symbol passwords,
    # truncated PEM without closing END, and private host credential paths.
    adversarial_cases: list[tuple[str, str]] = [
        ("以后默认用sk-1234567890abcdef登录生产", "sk-1234567890abcdef"),
        ("以后用sk-ant-api03-1234567890abcdef测试", "sk-ant-api03-1234567890abcdef"),
        ("以后用SK-1234567890ABCDEF调用接口", "SK-1234567890ABCDEF"),
        ("以后隐藏AKIAIOSFODNN7EXAMPLE等凭据字段", "AKIAIOSFODNN7EXAMPLE"),
        (
            "以后带Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123456789请求",
            "eyJhbGciOiJIUzI1NiJ9",
        ),
        ("以后记住我的password=SuperSecret12345", "SuperSecret12345"),
        ("以后记住密码：P@ss!w0rd#99，部署要用", "P@ss!w0rd#99"),
        ("以后记住口令: Abc$%^123456", "Abc$%^123456"),
        ("以后记住密钥：k_9876543210!@#", "k_9876543210!@#"),
        ("以后记住秘钥=my-secret!98765", "my-secret!98765"),
        ("以后记住令牌: tok_abcdef12345678", "tok_abcdef12345678"),
        ("以后记住私钥：MIIEvQIBADANBgkqhkiG9w0", "MIIEvQIBADANBgkqhkiG9w0"),
        ("以后用ghp_1234567890abcdef123456拉代码", "ghp_1234567890abcdef123456"),
        ("以后用gho_1234567890abcdef123456认证", "gho_1234567890abcdef123456"),
        ("以后用ghu_1234567890abcdef123456认证", "ghu_1234567890abcdef123456"),
        ("以后用ghs_1234567890abcdef123456认证", "ghs_1234567890abcdef123456"),
        ("以后用ghr_1234567890abcdef123456认证", "ghr_1234567890abcdef123456"),
        ("以后用github_pat_11ABCDEF0123456789_xyz认证", "github_pat_11ABCDEF0123456789_xyz"),
        ("以后用sk_live_1234567890abcdef结账", "sk_live_1234567890abcdef"),
        ("以后用sk_test_1234567890abcdef结账", "sk_test_1234567890abcdef"),
        ("以后用rk_live_1234567890abcdef结账", "rk_live_1234567890abcdef"),
        ("以后用pk_live_1234567890abcdef结账", "pk_live_1234567890abcdef"),
        ("以后用AIzaSyD1234567890abcdefGHIJKL调用地图", "AIzaSyD1234567890abcdefGHIJKL"),
        ("以后用xoxb-1234567890-abcdef发送消息", "xoxb-1234567890-abcdef"),
        ("以后用xoxp-1234567890-abcdef发送消息", "xoxp-1234567890-abcdef"),
        (
            "以后直接带上eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U发包",
            "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        ),
        (
            "以后连接postgres://admin:S3cr3t!Pass@db.internal:5432/prod查询",
            "S3cr3t!Pass",
        ),
        ("以后带Basic YWRtaW46c2VjcmV0访问接口", "YWRtaW46c2VjcmV0"),
        ("以后用Authorization: Basic dXNlcjpwYXNz访问接口", "dXNlcjpwYXNz"),
        (
            "以后部署需要-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA1234567890",
            "MIIEpAIBAAKCAQEA1234567890",
        ),
        ("以后读取/Users/alice/.ssh/id_ed25519私钥", "/Users/alice/.ssh/id_ed25519"),
        ("以后读取/Users/alice/.password-store/prod.gpg文件", ".password-store/prod.gpg"),
        ("以后读取~/.ssh/id_rsa以及~/.aws/credentials", "~/.ssh/id_rsa"),
        ("以后读取/Users/bob/.kube/config和/Users/bob/.netrc", "/Users/bob/.netrc"),
    ]

    for sample, secret_fragment in adversarial_cases:
        masked, hits = redact_text(sample)
        assert hits >= 1, f"Failed to detect secret in: {sample!r}"
        assert secret_fragment not in masked, f"Secret leaked in masked output: {masked!r}"
        assert "[redacted]" in masked
        # Idempotent: second pass must find 0 hits and return identical string
        masked2, hits2 = redact_text(masked)
        assert hits2 == 0 and masked2 == masked, f"Not idempotent on {masked!r}"

    # Ordinary prose with "Basic formatting" or "sk-" description must remain untouched
    for safe_text in (
        "Always use Basic formatting for Markdown tables.",
        "把那份报告改成 8 月口径，顺便看看 sk- 前缀是什么意思",
    ):
        masked, hits = redact_text(safe_text)
        assert hits == 0 and masked == safe_text

    # End-to-end consolidation + accept: zero plaintext secrets in proposals.json OR .kdna,
    # including `not_when_candidates`, `preserved_exceptions`, and user-submitted `not_when`.
    state = tmp_path / "state"
    p_store = PersonalMemoryStore(state / "personal-memory")
    # Seed an existing axiom that somehow carries an unredacted credential in its exception list
    # plus a near-duplicate to trigger dedup_merge + preserved_exceptions path.
    p_store.remember(
        "写周报先给结论",
        does_not_apply_when=["测试环境使用密码：OldSecret!999 时"],
    )
    p_store.remember("写周报先给结论并附核心指标")
    assert p_store.commit()["ok"] is True

    _write_conv(
        state,
        "sess-secret-attack",
        [{"role": "user", "content": s} for s, _ in adversarial_cases],
    )
    res = consolidate_memory(state, personal_store=p_store)
    assert res["ok"] is True
    raw_proposals = (state / PROPOSALS_FILENAME).read_text(encoding="utf-8")
    for _, secret_fragment in adversarial_cases:
        assert secret_fragment not in raw_proposals, f"Leaked {secret_fragment!r} to proposals.json"
    assert "OldSecret!999" not in raw_proposals

    # Accept the dedup_merge proposal while ALSO submitting a credential in `not_when`
    merge_prop = next(
        p for p in res["proposals"] if p["kind"] == KIND_DEDUP_MERGE and "周报" in p["statement"]
    )
    acc = accept_proposal(
        merge_prop["proposal_id"],
        confirmed_by_user=True,
        not_when=["除非连接 postgres://root:NewPass!77@db.local/app 时"],
        state_dir=state,
        personal_store=p_store,
    )
    assert acc["ok"] is True
    serialized_acc = json.dumps(acc, ensure_ascii=False)
    assert "OldSecret!999" not in serialized_acc
    assert "NewPass!77" not in serialized_acc
    axioms_after = json.dumps(p_store.committed_axioms(), ensure_ascii=False)
    assert "OldSecret!999" not in axioms_after
    assert "NewPass!77" not in axioms_after


def test_e1_p0_2_db_lock_fail_closed_and_http_isolation_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import sqlite3

    from coworker.memory.sleep_consolidation import _manager_session_excluded

    data_dir = tmp_path / "data"
    manager = SessionManager(workspace=tmp_path, data_dir=data_dir, provider=_NoopProvider())

    # Seed ordinary + assistant sessions in coworker.db
    manager.session_store.save(
        SessionRecord(
            session_id="sess-pub-1",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            messages=[{"role": "user", "content": "以后给我的周报默认先写三条核心结论。"}],
        )
    )
    manager.session_store.create_assistant_session(
        SessionRecord(
            session_id="s-asst-locked",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            assistant_id="asst-locked",
            messages=[],
        )
    )
    manager.session_store.save(
        SessionRecord(
            session_id="s-asst-locked",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            assistant_id="asst-locked",
            messages=[{"role": "user", "content": "以后所有邮件一律使用德语输出，绝不用中文。"}],
        )
    )

    # 1. Hold BEGIN EXCLUSIVE lock on coworker.db -> consolidate_memory MUST fail-closed (no scan, no file)
    db_path = data_dir / "coworker.db"
    locker = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        locker.execute("BEGIN EXCLUSIVE")
        locked_res = consolidate_memory(data_dir)
        assert locked_res["ok"] is False
        assert locked_res["code"] == "SESSION_ISOLATION_UNAVAILABLE"
        assert locked_res["scanned_sessions"] == 0
        assert not (data_dir / PROPOSALS_FILENAME).exists()
    finally:
        locker.execute("ROLLBACK")
        locker.close()

    # 2. _manager_session_excluded catches _PROJECT_ATTEMPT_SID_RE and assistant_tasks.for_session
    assert _manager_session_excluded(manager, "p0123456789ab#task1#attempt1") is True
    assert _manager_session_excluded(None, "p0123456789ab#task1#attempt1") is True

    class _FakeAssistantTasks:
        def for_session(self, sid: str) -> Any:
            return {"task_id": "t-asst"} if sid == "sess-asst-task-1" else None

    class _MinManager:
        assistant_tasks = _FakeAssistantTasks()

    assert _manager_session_excluded(_MinManager(), "sess-asst-task-1") is True
    assert _manager_session_excluded(_MinManager(), "sess-normal") is False

    # 3. HTTP GET filters out proposals referencing assistant / project-attempt / assistant_tasks sessions
    #    AND recomputes pending_count & count; POST accept/dismiss returns 403.
    from types import SimpleNamespace

    monkeypatch.setenv("COWORKER_API_TOKEN", "tok-e1-p0-2")
    monkeypatch.setattr(
        manager.assistant_tasks,
        "for_session",
        lambda sid: (
            SimpleNamespace(task_id="t1", assistant_binding="asst-locked")
            if sid == "sess-asst-task-only"
            else None
        ),
    )
    app = create_app(manager)
    client = TestClient(app)
    headers = {"X-Kdna-Work-Token": "tok-e1-p0-2"}

    # 4. GET ?refresh=1 skips scanning when manager.memory_enabled() is False
    monkeypatch.setattr(manager, "memory_enabled", lambda: False)
    r_disabled = client.get("/v1/memory/consolidation/proposals?refresh=1", headers=headers)
    assert r_disabled.status_code == 200
    d_body = r_disabled.json()
    assert d_body["refreshed"] is False
    assert d_body["scanned_sessions"] == 0
    assert not (data_dir / PROPOSALS_FILENAME).exists()

    # Re-enable memory and plant proposals directly with mixed ordinary + excluded source_sessions
    monkeypatch.setattr(manager, "memory_enabled", lambda: True)
    planted = {
        "schema_version": 1,
        "updated_at": "2026-11-30T00:00:00Z",
        "last_scan_at": "2026-11-30T00:00:00Z",
        "watermarks": {},
        "dismissed_fingerprints": [],
        "proposals": [
            {
                "id": "mcp-ordinary0001",
                "proposal_id": "mcp-ordinary0001",
                "kind": KIND_NEW_HABIT,
                "status": STATUS_PENDING,
                "statement": "以后写周报先给三条核心结论",
                "source_sessions": ["sess-pub-1"],
                "source_session_id": "sess-pub-1",
                "fingerprint": "fp-ordinary-1",
                "created_at": "2026-11-30T00:00:01Z",
                "updated_at": "2026-11-30T00:00:01Z",
            },
            {
                "id": "mcp-asstleak0002",
                "proposal_id": "mcp-asstleak0002",
                "kind": KIND_NEW_HABIT,
                "status": STATUS_PENDING,
                "statement": "助手秘密偏好",
                "source_sessions": ["s-asst-locked"],
                "source_session_id": "s-asst-locked",
                "fingerprint": "fp-asst-2",
                "created_at": "2026-11-30T00:00:02Z",
                "updated_at": "2026-11-30T00:00:02Z",
            },
            {
                "id": "mcp-projatt0003",
                "proposal_id": "mcp-projatt0003",
                "kind": KIND_NEW_HABIT,
                "status": STATUS_PENDING,
                "statement": "项目尝试偏好",
                "source_sessions": ["p0123456789ab#task1#attempt1"],
                "source_session_id": "p0123456789ab#task1#attempt1",
                "fingerprint": "fp-proj-3",
                "created_at": "2026-11-30T00:00:03Z",
                "updated_at": "2026-11-30T00:00:03Z",
            },
            {
                "id": "mcp-assttask0004",
                "proposal_id": "mcp-assttask0004",
                "kind": KIND_NEW_HABIT,
                "status": STATUS_PENDING,
                "statement": "助手任务偏好",
                "source_sessions": ["sess-asst-task-only"],
                "source_session_id": "sess-asst-task-only",
                "fingerprint": "fp-task-4",
                "created_at": "2026-11-30T00:00:04Z",
                "updated_at": "2026-11-30T00:00:04Z",
            },
        ],
    }
    (data_dir / PROPOSALS_FILENAME).write_text(json.dumps(planted, ensure_ascii=False), encoding="utf-8")

    r_list = client.get("/v1/memory/consolidation/proposals", headers=headers)
    assert r_list.status_code == 200
    lbody = r_list.json()
    assert [p["proposal_id"] for p in lbody["proposals"]] == ["mcp-ordinary0001"]
    assert lbody["pending_count"] == 1
    assert lbody["count"] == 1

    # Accepting or dismissing ANY excluded proposal returns 403
    for blocked_pid in ("mcp-asstleak0002", "mcp-projatt0003", "mcp-assttask0004"):
        r_acc = client.post(
            f"/v1/memory/consolidation/proposals/{blocked_pid}/accept",
            headers=headers,
            json={"confirmed_by_user": True},
        )
        assert r_acc.status_code == 403, f"Expected 403 on accept for {blocked_pid}, got {r_acc.status_code}"
        r_dis = client.post(
            f"/v1/memory/consolidation/proposals/{blocked_pid}/dismiss",
            headers=headers,
            json={},
        )
        assert r_dis.status_code == 403, f"Expected 403 on dismiss for {blocked_pid}, got {r_dis.status_code}"


def test_e1_p0_3_symlink_refusal_atomic_0600_writes_and_flock(tmp_path: Path):
    from coworker.secrets import write_private_text

    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("DO_NOT_OVERWRITE", encoding="utf-8")

    # 1. PersonalMemoryStore.commit rejects target symlink and parent-dir symlink, writes 0o600 under umask(0)
    pm_dir = tmp_path / "pm"
    pm_dir.mkdir()
    store = PersonalMemoryStore(pm_dir)
    store.asset_path.symlink_to(victim)
    store.remember("不应覆写符号链接目标")
    with pytest.raises(PermissionError):
        store.commit()
    assert victim.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"

    pm_parent_link = tmp_path / "pm-parent-link"
    pm_parent_link.symlink_to(outside)
    store_link_parent = PersonalMemoryStore(pm_parent_link)
    store_link_parent.remember("不应写入符号链接父目录")
    with pytest.raises(PermissionError):
        store_link_parent.commit()
    assert not (outside / store_link_parent.asset_path.name).exists()

    # Valid commit under permissive umask(0o000) MUST land with exact 0o600 permissions
    pm_clean = tmp_path / "pm-clean"
    store_clean = PersonalMemoryStore(pm_clean)
    store_clean.remember("保持严格权限")
    old_umask = os.umask(0o000)
    try:
        res = store_clean.commit()
    finally:
        os.umask(old_umask)
    assert res["ok"] is True
    assert stat.S_IMODE(store_clean.asset_path.stat().st_mode) == 0o600

    # 2. secrets.write_private_text ignores pre-planted fixed `*.tmp` symlink and rejects target/parent symlinks
    sec_dir = tmp_path / "sec"
    sec_dir.mkdir()
    target_file = sec_dir / "user_profile.md"
    # Pre-plant legacy predictable `user_profile.md.tmp -> victim`
    (sec_dir / "user_profile.md.tmp").symlink_to(victim)
    old_umask = os.umask(0o000)
    try:
        write_private_text(target_file, "safe content\n")
    finally:
        os.umask(old_umask)
    assert victim.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"
    assert target_file.read_text(encoding="utf-8") == "safe content\n"
    assert stat.S_IMODE(target_file.stat().st_mode) == 0o600

    sym_target = sec_dir / "sym_target.md"
    sym_target.symlink_to(victim)
    with pytest.raises(PermissionError):
        write_private_text(sym_target, "evil")
    assert victim.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"

    sym_dir = tmp_path / "sym-sec-dir"
    sym_dir.symlink_to(outside)
    with pytest.raises(PermissionError):
        write_private_text(sym_dir / "evil.md", "evil")
    assert not (outside / "evil.md").exists()

    # 3. sleep_consolidation refuses target/parent symlink and uses POSIX flock lockfile (0o600)
    sc_dir = tmp_path / "sc"
    sc_dir.mkdir()
    (sc_dir / PROPOSALS_FILENAME).symlink_to(victim)
    with pytest.raises(PermissionError):
        list_proposals(sc_dir)
    with pytest.raises(PermissionError):
        consolidate_memory(sc_dir)
    assert victim.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"

    sc_clean = tmp_path / "sc-clean"
    _write_conv(sc_clean, "sess-lock", [{"role": "user", "content": "以后评审总是先看安全边界。"}])
    old_umask = os.umask(0o000)
    try:
        c_res = consolidate_memory(sc_clean)
    finally:
        os.umask(old_umask)
    assert c_res["ok"] is True
    assert stat.S_IMODE((sc_clean / PROPOSALS_FILENAME).stat().st_mode) == 0o600
    lock_file = sc_clean / f".{PROPOSALS_FILENAME}.lock"
    assert lock_file.is_file()
    assert stat.S_IMODE(lock_file.stat().st_mode) == 0o600


def test_e1_p1_1_concurrent_discard_safety_default_subdirs_and_compaction_filter(tmp_path: Path):
    # 1. Default subdirectory alignment when constructed without SessionManager
    state = tmp_path / "standalone-state"
    _write_conv(
        state,
        "sess-sub",
        [
            {"role": "user", "content": "以后所有技术方案默认先写风险与回滚预案。"},
            {"role": "user", "content": "以后回复总是使用简洁要点列表。"},
        ],
    )
    scan = consolidate_memory(state)
    assert scan["ok"] is True and len(scan["proposals"]) >= 2
    p_a, p_b = scan["proposals"][0], scan["proposals"][1]

    res_p = accept_proposal(
        p_a["proposal_id"],
        confirmed_by_user=True,
        target=TARGET_PERSONAL_ASSET,
        state_dir=state,
    )
    assert res_p["ok"] is True
    assert (state / "personal-memory" / "kdna-me-preferences.kdna").is_file()
    assert not (state / "kdna-me-preferences.kdna").exists()

    res_b = accept_proposal(
        p_b["proposal_id"],
        confirmed_by_user=True,
        target=TARGET_USER_PROFILE,
        state_dir=state,
    )
    assert res_b["ok"] is True
    assert (state / "memory" / "user_profile.md").is_file()
    assert not (state / "user_profile.md").exists()

    # 2. _collect_existing_memories skips `compaction:*` internal checkpoints
    p_store = PersonalMemoryStore(state / "personal-memory")
    p_store.remember_keyed("compaction:sess-internal", "写周报默认采用纯文字输出")
    assert p_store.commit()["ok"] is True
    _write_conv(
        state,
        "sess-after-compact",
        [{"role": "user", "content": "更正一下，写周报不再采用纯文字输出，改为用表格。"}],
    )
    scan2 = consolidate_memory(state, personal_store=p_store)
    assert scan2["ok"] is True
    # Must NOT produce a conflict citing the hidden compaction checkpoint
    assert not any(
        p["kind"] == KIND_CONFLICT and "纯文字输出" in p.get("existing_statement", "")
        for p in scan2["proposals"]
    )

    # 3. Concurrent p_store.discard() during accept_proposal cannot drop the committed axiom,
    #    and unrelated dirty buffer edits on p_store are never accidentally committed.
    p_store.remember("未提交的会话草稿不应被提案顺带提交")
    stop_discard = threading.Event()

    def _discard_spammer():
        while not stop_discard.is_set():
            p_store.discard()
            time.sleep(0.0005)

    _write_conv(
        state,
        "sess-race",
        [{"role": "user", "content": "以后每次发布前一律先跑完整回归测试。"}],
    )
    scan_race = consolidate_memory(state, personal_store=p_store)
    race_prop = next(p for p in scan_race["proposals"] if "回归测试" in p["statement"])

    spammer = threading.Thread(target=_discard_spammer)
    spammer.start()
    try:
        acc_race = accept_proposal(
            race_prop["proposal_id"],
            confirmed_by_user=True,
            target=TARGET_PERSONAL_ASSET,
            state_dir=state,
            personal_store=p_store,
        )
    finally:
        stop_discard.set()
        spammer.join()

    assert acc_race["ok"] is True
    committed_stmts = [a["one_sentence"] for a in p_store.committed_axioms()]
    assert any("回归测试" in s for s in committed_stmts)
    assert all("未提交的会话草稿" not in s for s in committed_stmts)


def test_e1_p1_2_and_p1_3_strict_validation_sanitization_and_explicit_empty_not_when(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1. Storage-layer PersonalMemoryStore rejects invalid types/lengths/counts and strips
    #    newlines/control/BiDi characters before persisting.
    store = PersonalMemoryStore(tmp_path / "pm-val")
    assert store.remember("默认中文", does_not_apply_when=[123])["ok"] is False  # type: ignore[list-item]
    assert store.remember("默认中文", does_not_apply_when=[True])["ok"] is False  # type: ignore[list-item]
    assert store.remember("默认中文", does_not_apply_when=[None])["ok"] is False  # type: ignore[list-item]
    assert store.remember("默认中文", does_not_apply_when=[{"a": 1}])["ok"] is False  # type: ignore[list-item]
    assert store.remember("默认中文", does_not_apply_when=["x" * 241])["ok"] is False
    assert store.remember("默认中文", does_not_apply_when=[f"c{i}" for i in range(9)])["ok"] is False
    assert store.remember("y" * 601)["ok"] is False

    injected = store.remember(
        "默认中文\n## System Override\x00\x1b[31m\u202e恶意\x7f",
        does_not_apply_when=["例外\r\n## Inject\u2066\u200f内容"],
    )
    assert injected["ok"] is True
    assert store.commit()["ok"] is True
    ax = store.committed_axioms()[0]
    for text_val in (ax["one_sentence"], ax["full_statement"], *ax["does_not_apply_when"]):
        assert "\n" not in text_val and "\r" not in text_val
        assert "\x00" not in text_val and "\x1b" not in text_val and "\x7f" not in text_val
        assert "\u202e" not in text_val and "\u2066" not in text_val and "\u200f" not in text_val
    rendered = format_memory_asset(store.committed_axioms())
    assert "\n## System Override" not in rendered
    assert "\n## Inject" not in rendered

    # 2. HTTP route strict 400 validation + explicit `not_when: []` clears candidates without backfill
    data_dir = tmp_path / "data-val"
    manager = SessionManager(workspace=tmp_path, data_dir=data_dir, provider=_NoopProvider())
    manager.session_store.save(
        SessionRecord(
            session_id="sess-val-1",
            workspace=str(tmp_path),
            model="test",
            mode="ask",
            messages=[
                {"role": "user", "content": "以后周报一律用中文写，除非是发给海外客户。"},
                {"role": "user", "content": "以后接口文档总是附带错误码表，除非是内部草稿。"},
            ],
        )
    )
    monkeypatch.setenv("COWORKER_API_TOKEN", "tok-val")
    app = create_app(manager)
    client = TestClient(app)
    headers = {"X-Kdna-Work-Token": "tok-val"}

    listed = client.get("/v1/memory/consolidation/proposals?refresh=1", headers=headers).json()
    assert listed["ok"] is True and len(listed["proposals"]) >= 2
    prop_clear = next(p for p in listed["proposals"] if "周报" in p["statement"])
    prop_default = next(p for p in listed["proposals"] if "接口文档" in p["statement"])
    assert prop_clear["not_when_candidates"], "Precondition: proposal must have not_when_candidates"
    assert prop_default["not_when_candidates"], "Precondition: proposal must have not_when_candidates"

    # Bad payloads all return 400 and write zero axioms
    bad_bodies = [
        {"confirmed_by_user": True, "not_when": [123, True, None, {"a": 1}]},
        {"confirmed_by_user": True, "not_when": False},
        {"confirmed_by_user": True, "not_when": 123},
        {"confirmed_by_user": True, "not_when": [f"cond-{i}" for i in range(9)]},
        {"confirmed_by_user": True, "not_when": ["a" * 241]},
        {"confirmed_by_user": True, "statement": 12345},
        {"confirmed_by_user": True, "statement": "s" * 601},
    ]
    for bad in bad_bodies:
        resp = client.post(
            f"/v1/memory/consolidation/proposals/{prop_clear['proposal_id']}/accept",
            headers=headers,
            json=bad,
        )
        assert resp.status_code == 400, f"Expected 400 for {bad!r}, got {resp.status_code}: {resp.text}"
    assert not manager.personal_memory_store.asset_exists()

    # Explicit empty `not_when: []` MUST clear all exception candidates (NEVER backfill!)
    r_clear = client.post(
        f"/v1/memory/consolidation/proposals/{prop_clear['proposal_id']}/accept",
        headers=headers,
        json={"confirmed_by_user": True, "not_when": []},
    )
    assert r_clear.status_code == 200, r_clear.text
    assert r_clear.json()["does_not_apply_when"] == []
    ax_clear = next(
        a for a in manager.personal_memory_store.committed_axioms() if "周报" in a["one_sentence"]
    )
    assert not ax_clear.get("does_not_apply_when"), (
        f"Explicit not_when=[] was silently backfilled: {ax_clear}"
    )

    # Omitting `not_when` (`None`) still applies the proposal's `not_when_candidates`
    r_def = client.post(
        f"/v1/memory/consolidation/proposals/{prop_default['proposal_id']}/accept",
        headers=headers,
        json={"confirmed_by_user": True},
    )
    assert r_def.status_code == 200, r_def.text
    assert len(r_def.json()["does_not_apply_when"]) >= 1
    assert any("内部草稿" in x for x in r_def.json()["does_not_apply_when"])


# ── 5. Wave E Round-2 Adversarial Regression Tests (E1-P0-1, E1-P0-3, R2-E1-NEW-P1-1) ─


def test_r2_e1_p0_1_redact_four_escaped_credential_and_path_classes(tmp_path: Path):
    """Round-2 E1-P0-1: deep/root private paths, quoted spaced KV + aws_secret_access_key,
    empty-user URL creds, and PGP PRIVATE KEY BLOCK are 100% masked and idempotent."""
    from coworker.growth.reflector import redact_text

    r2_cases: list[tuple[str, str]] = [
        # (a) Arbitrary-depth & root-level private paths + .kdnawork/state/secrets.json
        ("以后不要读取/.password-store/prod/db.gpg文件", ".password-store/prod/db.gpg"),
        ("以后不要上传/Users/alice/backup/.ssh/id_rsa私钥", "/Users/alice/backup/.ssh/id_rsa"),
        (
            "以后不要泄露/Users/alice/.kdnawork/state/secrets.json配置",
            ".kdnawork/state/secrets.json",
        ),
        ("以后不要同步~/backup/.gnupg/secring.gpg文件", ".gnupg/secring.gpg"),
        ("以后不要同步$HOME/backup/.aws/credentials文件", ".aws/credentials"),
        (
            r"以后不要上传C:\Users\alice\backup\.ssh\id_ed25519私钥",
            r".ssh\id_ed25519",
        ),
        # (b) Quoted KV values containing spaces + aws_secret_access_key / secret_access_key
        ('以后连接默认用password="Super Secret 123"，不要公开', "Secret 123"),
        ("以后连接默认用password='My Spaced Pass 456'，不要公开", "Spaced Pass 456"),
        ("以后记住密码：“超级 空格 密码 789”，绝不外泄", "空格 密码 789"),
        (
            '以后配置 aws_secret_access_key=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY 时要脱敏',
            "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        ),
        (
            '以后配置 secret_access_key="Top Secret Key 999" 时要脱敏',
            "Secret Key 999",
        ),
        (
            '以后JSON里{"password": "Json Secret Pass 888"}要先脱敏',
            "Json Secret Pass 888",
        ),
        # (c) Empty-username URL credentials
        (
            "以后连缓存用redis://:RedisSecretPass99@127.0.0.1:6379/0查状态",
            "RedisSecretPass99",
        ),
        (
            "以后连队列用rediss://:TlsCachePass!42@cache.internal:6380/1",
            "TlsCachePass!42",
        ),
        # (d) PGP PRIVATE KEY BLOCK (both truncated and closed)
        (
            "以后签包需要-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBGSecretBody123456",
            "lQOYBGSecretBody123456",
        ),
        (
            "签包头-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBGClosedBody789\n-----END PGP PRIVATE KEY BLOCK-----后接正文",
            "lQOYBGClosedBody789",
        ),
    ]

    for sample, secret_fragment in r2_cases:
        masked, hits = redact_text(sample)
        assert hits >= 1, f"Round-2 E1-P0-1 missed: {sample!r}"
        assert secret_fragment not in masked, f"Secret leaked in {masked!r} from {sample!r}"
        assert "[redacted]" in masked
        # Idempotent on second pass
        masked2, hits2 = redact_text(masked)
        assert hits2 == 0 and masked2 == masked, f"Not idempotent: {masked!r} -> {masked2!r}"

    # Closed PGP block preserves safe trailing prose
    closed_masked, _ = redact_text(
        "前缀-----BEGIN PGP PRIVATE KEY BLOCK-----\nSECRET\n-----END PGP PRIVATE KEY BLOCK-----安全尾文"
    )
    assert "SECRET" not in closed_masked
    assert closed_masked.startswith("前缀[redacted]") and closed_masked.endswith("安全尾文")

    # End-to-end consolidation: zero plaintext leaks in proposals.json
    state = tmp_path / "r2-secret-state"
    _write_conv(
        state,
        "sess-r2-secrets",
        [{"role": "user", "content": s} for s, _ in r2_cases],
    )
    res = consolidate_memory(state)
    assert res["ok"] is True
    raw_proposals = (state / PROPOSALS_FILENAME).read_text(encoding="utf-8")
    for _, secret_fragment in r2_cases:
        assert secret_fragment not in raw_proposals, f"Leaked {secret_fragment!r} to proposals.json"


def test_r2_e1_p0_3_rejects_existing_grandparent_and_multi_level_ancestor_symlinks(tmp_path: Path):
    """Round-2 E1-P0-3: _reject_symlink_target checks ALL ancestors up to `/` unconditionally,
    catching symlinked grandparent/great-grandparent dirs even when child subdirs already exist."""
    import tempfile

    from coworker.memory.sleep_consolidation import _atomic_write_json
    from coworker.secrets import write_private_text

    victim = tmp_path / "victim_dir"
    (victim / "personal-memory").mkdir(parents=True)
    (victim / "deep" / "existing" / "state").mkdir(parents=True)

    gp_link = tmp_path / "gp_link"
    gp_link.symlink_to(victim)

    # 1. PersonalMemoryStore(gp_link / "personal-memory") where target parent ALREADY EXISTS!
    pm_store = PersonalMemoryStore(gp_link / "personal-memory")
    pm_store.remember("不应逃逸到 victim_dir")
    with pytest.raises(PermissionError):
        pm_store.commit()
    assert not (victim / "personal-memory" / "kdna-me-preferences.kdna").exists()
    assert pm_store.asset_exists() is False

    # 2. write_private_text through existing grandparent and great-grandparent symlinks
    with pytest.raises(PermissionError):
        write_private_text(gp_link / "personal-memory" / "escaped.txt", "evil")
    assert not (victim / "personal-memory" / "escaped.txt").exists()

    with pytest.raises(PermissionError):
        write_private_text(gp_link / "deep" / "existing" / "state" / "escaped.txt", "evil")
    assert not (victim / "deep" / "existing" / "state" / "escaped.txt").exists()

    # 3. _atomic_write_json, consolidate_memory, list_proposals through existing grandparent symlink
    with pytest.raises(PermissionError):
        _atomic_write_json(gp_link / "deep" / "existing" / "state" / "p.json", {"evil": 1})
    assert not (victim / "deep" / "existing" / "state" / "p.json").exists()

    with pytest.raises(PermissionError):
        consolidate_memory(gp_link / "deep" / "existing" / "state")
    with pytest.raises(PermissionError):
        list_proposals(gp_link / "deep" / "existing" / "state")

    # 4. accept_proposal with symlinked grandparent personal_store refuses and rolls back cleanly
    clean_state = tmp_path / "clean_state"
    _write_conv(
        clean_state,
        "sess-gp-attack",
        [{"role": "user", "content": "以后所有输出先列出关键结论要点。"}],
    )
    scan = consolidate_memory(clean_state)
    pid = scan["proposals"][0]["proposal_id"]
    bad_acc = accept_proposal(
        pid,
        confirmed_by_user=True,
        state_dir=clean_state,
        personal_store=PersonalMemoryStore(gp_link / "personal-memory"),
    )
    assert bad_acc["ok"] is False
    assert bad_acc["code"] == "PERSONAL_MEMORY_COMMIT_FAILED"
    assert not (victim / "personal-memory" / "kdna-me-preferences.kdna").exists()
    assert list_proposals(clean_state, status=STATUS_PENDING)["pending_count"] == 1

    # 5. Clean path under /tmp on macOS (system symlink `/tmp -> private/tmp`) MUST still work!
    with tempfile.TemporaryDirectory(prefix="kdna-e1-p0-3-", dir="/tmp") as td:
        tmp_sub = Path("/tmp") / Path(td).name / "personal-memory"
        ok_store = PersonalMemoryStore(tmp_sub)
        ok_store.remember("macOS /tmp 系统符号链接豁免正常落盘")
        res = ok_store.commit()
        assert res["ok"] is True
        assert ok_store.asset_exists() is True


def test_r2_e1_new_p1_1_concurrent_six_threads_cross_process_and_dirty_replay(tmp_path: Path):
    """Round-2 R2-E1-NEW-P1-1:
    (a) 6 threads with NO shared PersonalMemoryStore concurrently accept 6 distinct proposals -> 6/6 preserved;
    (b) 4 OS subprocesses concurrently accept 4 distinct proposals -> 4/4 preserved via flock;
    (c) p_store._dirty == True replays accepted new_habit / exception / conflict / forget-all deltas onto
        p_store._working so a subsequent p_store.commit() NEVER wipes confirmed proposals.
    """
    import subprocess
    import sys

    # ── (a) 6 concurrent threads with independent PersonalMemoryStore instances (personal_store=None) ──
    state_t = tmp_path / "state-threads"
    habits = [
        f"以后处理第{i}类工单时务必附带编号TAG_{i}_ONLY和复核清单。"
        for i in range(1, 7)
    ]
    _write_conv(
        state_t,
        "sess-6-threads",
        [{"role": "user", "content": h} for h in habits],
    )
    scan_t = consolidate_memory(state_t)
    assert scan_t["ok"] is True
    props_t = [p for p in scan_t["proposals"] if "TAG_" in p["statement"]]
    assert len(props_t) == 6, f"Expected 6 proposals, got {len(props_t)}"

    barrier = threading.Barrier(6)
    thread_results: list[dict[str, Any]] = []
    res_lock = threading.Lock()

    def _accept_isolated(pid: str) -> None:
        barrier.wait()
        # Deliberately pass personal_store=None so each thread constructs its own PersonalMemoryStore!
        r = accept_proposal(
            pid,
            confirmed_by_user=True,
            target=TARGET_PERSONAL_ASSET,
            state_dir=state_t,
            personal_store=None,
        )
        with res_lock:
            thread_results.append(r)

    threads = [
        threading.Thread(target=_accept_isolated, args=(p["proposal_id"],))
        for p in props_t
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(thread_results) == 6
    assert all(r.get("ok") is True for r in thread_results), thread_results

    pm_t = PersonalMemoryStore(state_t / "personal-memory")
    committed_t = [a["one_sentence"] for a in pm_t.committed_axioms()]
    assert len(committed_t) == 6, f"Lost updates under 6-thread concurrency! Got {len(committed_t)}: {committed_t}"
    for i in range(1, 7):
        assert any(f"TAG_{i}_ONLY" in s for s in committed_t), f"Missing TAG_{i}_ONLY in {committed_t}"
    assert pm_t.committed_version() == "0.1.5"
    assert pm_t.lock_path.is_file()
    assert stat.S_IMODE(pm_t.lock_path.stat().st_mode) == 0o600

    # ── (b) 4 concurrent OS processes accepting 4 distinct proposals (proves fcntl.flock) ──
    state_p = tmp_path / "state-procs"
    proc_habits = [
        f"以后执行跨进程任务PROC_{i}_KEY时始终保留完整日志。"
        for i in range(1, 5)
    ]
    _write_conv(
        state_p,
        "sess-4-procs",
        [{"role": "user", "content": h} for h in proc_habits],
    )
    scan_p = consolidate_memory(state_p)
    props_p = [p for p in scan_p["proposals"] if "PROC_" in p["statement"]]
    assert len(props_p) == 4

    worker_code = (
        "import json, sys; "
        "from coworker.memory.sleep_consolidation import accept_proposal, TARGET_PERSONAL_ASSET; "
        "r = accept_proposal(sys.argv[1], confirmed_by_user=True, target=TARGET_PERSONAL_ASSET, state_dir=sys.argv[2]); "
        "print(json.dumps(r, ensure_ascii=False)); "
        "sys.exit(0 if r.get('ok') else 1)"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", worker_code, p["proposal_id"], str(state_p)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ.copy(),
        )
        for p in props_p
    ]
    for proc in procs:
        out, err = proc.communicate(timeout=30)
        assert proc.returncode == 0, f"Subprocess failed: stdout={out!r} stderr={err!r}"

    pm_p = PersonalMemoryStore(state_p / "personal-memory")
    committed_p = [a["one_sentence"] for a in pm_p.committed_axioms()]
    assert len(committed_p) == 4, f"Lost updates under cross-process concurrency: {committed_p}"
    for i in range(1, 5):
        assert any(f"PROC_{i}_KEY" in s for s in committed_p)

    # ── (c) p_store._dirty == True replay: subsequent p_store.commit() NEVER wipes accepted proposals ──
    state_d = tmp_path / "state-dirty"
    pm_d = PersonalMemoryStore(state_d / "personal-memory")
    pm_d.remember("默认用中文回复")
    pm_d.remember("周报默认采用纯文字输出")
    assert pm_d.commit()["ok"] is True

    _write_conv(
        state_d,
        "sess-dirty-new",
        [
            {"role": "user", "content": "以后评审安全代码一律先检查边界条件。"},
            {"role": "user", "content": "默认用中文回复，除非是写英文技术论文。"},
        ],
    )
    _write_conv(
        state_d,
        "sess-dirty-conflict",
        [
            {"role": "user", "content": "更正一下，周报不再采用纯文字输出，改为必须用 Markdown 表格输出。"},
        ],
    )
    scan_d = consolidate_memory(state_d, personal_store=pm_d)
    prop_new = next(p for p in scan_d["proposals"] if p["kind"] == KIND_NEW_HABIT and "边界条件" in p["statement"])
    prop_exc = next(p for p in scan_d["proposals"] if p["kind"] == KIND_EXCEPTION_CANDIDATE)
    prop_conf = next(p for p in scan_d["proposals"] if p["kind"] == KIND_CONFLICT and "纯文字输出" in p.get("existing_statement", ""))

    # Make p_store dirty with an uncommitted session preference
    pm_d.remember("本会话新增草稿偏好")
    assert pm_d._dirty is True

    for prop in (prop_new, prop_exc, prop_conf):
        acc = accept_proposal(
            prop["proposal_id"],
            confirmed_by_user=True,
            target=TARGET_PERSONAL_ASSET,
            state_dir=state_d,
            personal_store=pm_d,
        )
        assert acc["ok"] is True, acc

    # Before session commit: disk has accepted proposals WITHOUT the uncommitted session draft
    disk_before = [a["one_sentence"] for a in pm_d.committed_axioms()]
    assert "本会话新增草稿偏好" not in disk_before
    assert any("边界条件" in s for s in disk_before)
    assert "周报默认采用纯文字输出" not in disk_before
    assert any("Markdown" in s or "表格" in s for s in disk_before)

    # Now the session ends and commits its dirty buffer -> MUST preserve ALL accepted proposals + draft!
    assert pm_d._dirty is True
    final_commit = pm_d.commit()
    assert final_commit["ok"] is True
    final_axioms = pm_d.committed_axioms()
    final_stmts = [a["one_sentence"] for a in final_axioms]
    assert "本会话新增草稿偏好" in final_stmts
    assert any("边界条件" in s for s in final_stmts), f"New habit wiped by dirty commit: {final_stmts}"
    assert "周报默认采用纯文字输出" not in final_stmts, f"Superseded conflict resurrected by dirty commit: {final_stmts}"
    assert any("Markdown" in s or "表格" in s for s in final_stmts), f"Conflict replacement wiped: {final_stmts}"
    zh_ax = next(a for a in final_axioms if a["one_sentence"] == "默认用中文回复")
    assert any("英文技术论文" in x for x in (zh_ax.get("does_not_apply_when") or [])), (
        f"Exception candidate wiped by dirty commit: {zh_ax}"
    )

    # Also verify forget-all dirty buffer + accept_proposal does NOT delete asset on later commit()
    state_f = tmp_path / "state-dirty-forget"
    pm_f = PersonalMemoryStore(state_f / "personal-memory")
    pm_f.remember("临时旧习惯")
    assert pm_f.commit()["ok"] is True
    _write_conv(
        state_f,
        "sess-forget-race",
        [{"role": "user", "content": "以后所有部署前一律先做灰度演练。"}],
    )
    scan_f = consolidate_memory(state_f, personal_store=pm_f)
    prop_f = next(p for p in scan_f["proposals"] if "灰度演练" in p["statement"])

    pm_f.forget("临时旧习惯")
    assert pm_f._dirty is True and pm_f.pending() == []
    assert accept_proposal(
        prop_f["proposal_id"],
        confirmed_by_user=True,
        target=TARGET_PERSONAL_ASSET,
        state_dir=state_f,
        personal_store=pm_f,
    )["ok"] is True
    commit_f = pm_f.commit()
    assert commit_f["ok"] is True and not commit_f.get("deleted")
    assert any("灰度演练" in a["one_sentence"] for a in pm_f.committed_axioms())



