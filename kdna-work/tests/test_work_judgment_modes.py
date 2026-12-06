"""End-to-end tests for Auto, Custom Multi-Asset, and Custom Pure-LLM judgment modes."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from coworker.engine import ApprovalOutcome
from coworker.events import EventType
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app
from coworker.task_judgment import (
    ALL_JUDGMENTS_SENTINEL,
    MODE_AUTO,
    MODE_NONE,
    MODE_SELECTED,
    binding_detail,
    check_task_selection,
)
from coworker.tools.kdna_library import KdnaLibrary
from test_message_receipts import close_engines, drain


def _sha256_hex(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fake_exact_envelope(asset_id: str, version: str, title: str, jids: list[str], asset_sha: str) -> dict[str, Any]:
    closure = [
        {
            "id": f"decl:{asset_id}",
            "role": "asset_declaration",
            "owner": {"kind": "asset"},
            "owner_judgment_id": None,
            "target": {"kind": "asset", "id": asset_id},
            "value": {
                "asset_id": asset_id,
                "version": version,
                "title": title,
                "summary": f"Summary for {title}",
                "declarations": {
                    "highest_question": {"state": "provided", "value": f"How should {title} guide work?"},
                    "boundaries": {"state": "none", "value": None},
                },
            },
        },
        *[
            {
                "id": f"node:{jid}",
                "role": "judgment",
                "owner": {"kind": "judgment"},
                "owner_judgment_id": jid,
                "target": {"kind": "judgment", "id": jid},
                "value": {
                    "id": jid,
                    "form": "principle",
                    "answer_kind": "guidance",
                    "focus": f"Focus of {jid}",
                    "subject": {"actor_ids": [], "statement": f"Subject for {jid}"},
                    "core_expression": {
                        "kind": "authored",
                        "statement": f"Core judgment rule from {title} ({jid})",
                        "qualification_refs": [],
                    },
                    "method": {
                        "method": {"term": "direct", "vocabulary": "core"},
                        "components": [
                            {
                                "id": f"comp:{jid}:1",
                                "method": {"term": "direct", "vocabulary": "core"},
                                "role": "step",
                                "statement": f"Apply {jid} strictly",
                                "material_refs": [],
                            }
                        ],
                        "bindings": [],
                    },
                    "material_refs": [],
                    "content_uses": [],
                },
            }
            for jid in jids
        ],
        *[
            {
                "id": f"comp_node:{jid}:1",
                "role": "method_component",
                "owner": {"kind": "judgment"},
                "owner_judgment_id": jid,
                "target": {"kind": "component", "id": f"comp:{jid}:1"},
                "value": {
                    "id": f"comp:{jid}:1",
                    "method": {"term": "direct", "vocabulary": "core"},
                    "role": "step",
                    "statement": f"Apply {jid} strictly",
                    "material_refs": [],
                },
            }
            for jid in jids
        ],
    ]
    return {
        "ok": True,
        "kind": "read_envelope",
        "channel": "native",
        "status": "ready",
        "asset_sha256": asset_sha,
        "body_bytes": 512,
        "envelope": {
            "mode": "exact_selection",
            "snapshot_id": f"snap-{asset_id}-{version}",
            "tuple": {"asset_id": asset_id, "version": version},
            "receipt": {"receipt_id": f"rcpt-{asset_id}"},
            "budget": {"used_bytes": 512, "limit_bytes": 1_000_000},
            "diagnostics": [],
            "digests": {"A": {"observed": asset_sha}},
            "content": {
                "asset_capability": "asserted_answers",
                "selected": {
                    "asset_id": asset_id,
                    "asset_version": version,
                    "judgment_ids": list(jids),
                },
                "closure": closure,
                "catalog": [{"judgment_id": jid, "title": f"Title {jid}"} for jid in jids],
                "declarations": [],
                "provenance": {"confirmation": "not_evaluated", "declarations": [], "evidence_ref": None, "verifier_id": None},
                "references": [],
                "relationships": [],
                "missing": [],
                "asset_index": [],
                "expansion_handles": [],
            },
        },
    }


def _seed_library(tmp_path: Path) -> KdnaLibrary:
    lib_root = tmp_path / "library"
    lib = KdnaLibrary(lib_root)
    lib._ensure_layout()
    assets_spec = [
        ("writing.style", "1.0.0", "极简沟通写作原则", "writing", ["写作", "沟通", "公众号"], "enabled", False, ["j-writing-1"]),
        ("review.code", "1.0.0", "代码架构评审准则", "engineering", ["代码", "架构", "评审"], "enabled", False, ["j-code-1"]),
        ("disabled.old", "1.0.0", "已停用的旧判断", "writing", ["写作"], "disabled", False, ["j-old-1"]),
        ("personal.secret", "1.0.0", "个人加密判断", "personal", ["秘密"], "enabled", True, ["j-secret-1"]),
    ]
    entries = []
    sha_by_key: dict[tuple[str, str], str] = {}
    jids_by_key: dict[tuple[str, str], list[str]] = {}
    title_by_key: dict[tuple[str, str], str] = {}
    for aid, ver, title, domain, kws, state, protected, jids in assets_spec:
        file_path = lib.assets_dir / f"{aid}@{ver}.kdna"
        file_path.write_bytes(f"fixture-{aid}-{ver}".encode("utf-8"))
        sha = _sha256_hex(f"fixture-{aid}-{ver}")
        sha_by_key[(aid, ver)] = sha
        jids_by_key[(aid, ver)] = jids
        title_by_key[(aid, ver)] = title
        entries.append({
            "asset_id": aid,
            "version": ver,
            "title": title,
            "summary": f"{title} 摘要",
            "domain": domain,
            "language": "zh",
            "keywords": kws,
            "file": f"assets/{aid}@{ver}.kdna",
            "size_bytes": file_path.stat().st_size,
            "sha256": sha,
            "asset_sha256": sha,
            "state": state,
            "protected": protected,
            "requires_decryption": protected,
            "visibility": "visible",
            "lifecycle": "user",
            "usage": {"last_used": None, "use_count": 0},
        })
    lib._write_index({"schema_version": 2, "updated_at": "2026-12-02T00:00:00Z", "assets": entries})

    def fake_native_read(asset_id: str, version: str | None = None, mode: str = "catalog", selection=None, budget: int = 1_000_000, **_kw):
        key = (asset_id, version or "1.0.0")
        sha = sha_by_key[key]
        all_jids = jids_by_key[key]
        if mode == "catalog":
            return {
                "ok": True,
                "status": "ready",
                "asset_sha256": sha,
                "catalog": [{"judgment_id": jid, "title": f"Title {jid}"} for jid in all_jids],
            }
        req_jids = list((selection or {}).get("judgment_ids") or all_jids)
        return _fake_exact_envelope(asset_id, key[1], title_by_key[key], req_jids, sha)

    lib.native_read = fake_native_read  # type: ignore[method-assign]
    return lib


class ScriptedProvider(ProviderClient):
    """Provider that records outbound prompts and replays scripted tool calls + text."""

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


def test_check_task_selection_supports_auto_none_single_and_multi():
    assert check_task_selection("auto") == (MODE_AUTO, None)
    assert check_task_selection("none") == (MODE_NONE, None)
    assert check_task_selection({"selections": []}) == (MODE_NONE, None)
    mode, spec = check_task_selection({
        "selections": [
            {"asset_id": "a.one", "asset_version": "1.0.0", "judgment_ids": [ALL_JUDGMENTS_SENTINEL]},
            {"asset_id": "b.two", "asset_version": "2.0.0", "judgment_ids": ["j1"]},
        ]
    })
    assert mode == MODE_SELECTED
    assert spec is not None and len(spec["selections"]) == 2


def test_auto_mode_discovers_and_loads_confirmed_judgment_via_tool(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _seed_library(tmp_path)
    provider = ScriptedProvider([
        AssistantTurn(
            text="",
            tool_calls=[
                ToolCall(
                    id="tc-1",
                    name="kdna_library_load",
                    arguments={"asset_id": "writing.style", "asset_version": "1.0.0"},
                )
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="已按极简沟通写作原则完成润色。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/auto-s1?agent=cowork") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m1",
                "text": "帮我改写这篇公众号写作稿件",
                "judgment_selection": "auto",
            })
            frames = drain(ws)
        sys_msg = str(provider.inputs[0][0]["content"])
        # Auto discovery includes the confirmed asset relevant to this request.
        assert "<kdna-auto-discovery>" in sys_msg
        assert "writing.style@1.0.0" in sys_msg
        assert "review.code@1.0.0" not in sys_msg
        assert "disabled.old" not in sys_msg
        assert "personal.secret" not in sys_msg

        # Tool result carried the verified judgment block to the model on step 2.
        tool_messages = [m for m in provider.inputs[1] if m.get("role") == "tool"]
        assert tool_messages
        tool_payload = json.loads(tool_messages[-1]["content"])
        assert tool_payload["ok"] is True
        assert "Core judgment rule from 极简沟通写作原则 (j-writing-1)" in tool_payload["rendered_context"]

        # turn_end + persisted snapshot both reflect the auto-loaded asset!
        turn_end = next(f["data"] for f in frames if f["type"] == "turn_end")
        assert turn_end["work_judgment"]["mode"] == MODE_AUTO
        assert len(turn_end["work_judgment"]["loaded_assets"]) == 1
        assert turn_end["work_judgment"]["loaded_assets"][0]["asset"]["asset_id"] == "writing.style"

        snap = manager.session_messages_snapshot("auto-s1")
        assert snap["work_judgment"]["mode"] == MODE_AUTO
        assert snap["work_judgment"]["loaded_assets"][0]["asset"]["asset_id"] == "writing.style"

        # Usage tracking (touch_usage) incremented for the loaded asset only.
        loaded_usage = lib.entry("writing.style", "1.0.0")["entry"]["usage"]
        untouched_usage = lib.entry("review.code", "1.0.0")["entry"]["usage"]
        assert loaded_usage["use_count"] == 1
        assert loaded_usage["last_used"] is not None
        assert untouched_usage["use_count"] == 0
    finally:
        close_engines(manager)


def test_custom_multi_asset_binds_and_verifies_multiple_assets(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _seed_library(tmp_path)
    provider = ScriptedProvider([
        AssistantTurn(text="已综合两份判断完成输出。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    multi_selection = {
        "selections": [
            {"asset_id": "writing.style", "asset_version": "1.0.0", "judgment_ids": [ALL_JUDGMENTS_SENTINEL]},
            {"asset_id": "review.code", "asset_version": "1.0.0", "judgment_ids": [ALL_JUDGMENTS_SENTINEL]},
        ]
    }
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/multi-s1?agent=cowork") as ws:
            ws.receive_json()
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-multi",
                "text": "请同时用写作与代码架构原则评审技术博客",
                "judgment_selection": multi_selection,
            })
            frames = drain(ws)
        sys_msg = str(provider.inputs[0][0]["content"])
        assert "Core judgment rule from 极简沟通写作原则 (j-writing-1)" in sys_msg
        assert "Core judgment rule from 代码架构评审准则 (j-code-1)" in sys_msg
        assert "<kdna-auto-discovery>" not in sys_msg

        turn_start = next(f["data"] for f in frames if f["type"] == "turn_start")
        wj = turn_start["work_judgment"]
        assert wj["mode"] == MODE_SELECTED
        assert wj["multi"] is True
        assert [a["asset_id"] for a in wj["assets"]] == ["writing.style", "review.code"]

        snap = manager.session_messages_snapshot("multi-s1")
        assert snap["work_judgment"]["multi"] is True
        assert len(snap["work_judgment"]["items"]) == 2

        # Both selected assets had touch_usage recorded on successful bind.
        for aid in ("writing.style", "review.code"):
            usage = lib.entry(aid, "1.0.0")["entry"]["usage"]
            assert usage["use_count"] == 1
            assert usage["last_used"] is not None
    finally:
        close_engines(manager)


def test_custom_zero_assets_runs_pure_llm_and_blocks_library_tools(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _seed_library(tmp_path)
    # Even if the model tries to call kdna_library_load in pure-LLM mode, it is refused!
    provider = ScriptedProvider([
        AssistantTurn(
            text="",
            tool_calls=[
                ToolCall(
                    id="tc-blocked",
                    name="kdna_library_load",
                    arguments={"asset_id": "writing.style"},
                )
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="纯大模型直接回答。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/pure-s1?agent=cowork") as ws:
            ws.receive_json()
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-pure",
                "text": "直接按大模型本身的能力写一段介绍",
                "judgment_selection": "none",
            })
            frames = drain(ws)
        sys_msg = str(provider.inputs[0][0]["content"])
        assert "<kdna-auto-discovery>" not in sys_msg
        assert "<task-judgment-context>" not in sys_msg
        assert "writing.style" not in sys_msg

        tool_messages = [m for m in provider.inputs[1] if m.get("role") == "tool"]
        assert tool_messages
        blocked = json.loads(tool_messages[-1]["content"])
        assert blocked["ok"] is False
        assert blocked["code"] == "KDNA_DISABLED_BY_USER"

        snap = manager.session_messages_snapshot("pure-s1")
        assert snap["work_judgment"]["mode"] == MODE_NONE
    finally:
        close_engines(manager)


def test_selected_and_auto_usage_tracking_tolerates_read_only_library(tmp_path, monkeypatch):
    """touch_usage errors on a read-only library must never abort Selected or Auto turns."""
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _seed_library(tmp_path)

    def _boom(*_args, **_kwargs):
        raise PermissionError("read-only library index")

    lib.touch_usage = _boom  # type: ignore[method-assign]
    provider = ScriptedProvider([
        AssistantTurn(text="只读库下选中模式正常运行。", finish_reason="stop"),
        AssistantTurn(
            text="",
            tool_calls=[
                ToolCall(
                    id="tc-ro-auto",
                    name="kdna_library_load",
                    arguments={"asset_id": "writing.style", "asset_version": "1.0.0"},
                )
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="只读库下自动模式正常运行。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    try:
        app = create_app(manager)
        with TestClient(app).websocket_connect("/ws/session/ro-selected?agent=cowork") as ws:
            ws.receive_json()
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-ro-sel",
                "text": "请评审文案",
                "judgment_selection": {
                    "asset_id": "writing.style",
                    "asset_version": "1.0.0",
                    "judgment_ids": ["j-writing-1"],
                },
            })
            frames = drain(ws)
        assert any(f["type"] == "turn_end" and f["data"]["status"] == "completed" for f in frames)

        with TestClient(app).websocket_connect("/ws/session/ro-auto?agent=cowork") as ws:
            ws.receive_json()
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-ro-auto",
                "text": "请用《极简沟通写作原则》帮我改写文案",
                "judgment_selection": "auto",
            })
            frames_auto = drain(ws)
        turn_end = next(f["data"] for f in frames_auto if f["type"] == "turn_end")
        assert turn_end["status"] == "completed"
        assert turn_end["work_judgment"]["loaded_assets"][0]["asset"]["asset_id"] == "writing.style"
    finally:
        close_engines(manager)


@pytest.mark.parametrize("empty_model", ["", "   "])
def test_kdna_routes_empty_model_returns_no_llm_configured(tmp_path, monkeypatch, empty_model):
    """When manager.model is blank, draft/extract/interview pass complete=None and never invoke provider."""
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))

    class _PoisonProvider(ProviderClient):
        def __init__(self) -> None:
            self.called = 0

        def capabilities(self, model: str) -> ModelCapabilities:
            return ModelCapabilities(tools=True)

        def complete(self, *, model, messages, tools=None, **settings) -> AssistantTurn:
            self.called += 1
            raise RuntimeError("provider must not be called when model is empty")

    provider = _PoisonProvider()
    manager = SessionManager(data_dir=state, provider=provider, model=empty_model)
    manager._maybe_autotitle = lambda *_: None
    try:
        client = TestClient(create_app(manager))

        extract_res = client.post(
            "/v1/kdna/create/extract",
            json={
                "intent": "提炼写作判断",
                "materials": [{"source": "obsidian", "title": "笔记1", "content": "不要空话套话，先给结论。"}],
            },
        )
        assert extract_res.status_code == 200
        extract_body = extract_res.json()
        assert extract_body["ok"] is False
        assert extract_body["error"] == "no_llm_configured"

        draft_res = client.post("/v1/kdna/create/draft", json={"intent": "团队代码评审标准"})
        assert draft_res.status_code == 200
        draft_body = draft_res.json()
        assert draft_body["ok"] is True
        assert draft_body["source"] == "template"
        assert "no LLM configured" in draft_body.get("note", "")

        start_res = client.post(
            "/v1/kdna/interview/start",
            json={
                "intent": "代码评审标准",
                "materials": [{"title": "笔记1"}],
                "candidates": [{"kind": "axiom", "statement": "先看正确性再看风格"}],
            },
        )
        assert start_res.status_code == 200
        start_body = start_res.json()
        assert start_body["ok"] is True
        assert start_body["question_source"] == "template"

        ans_res = client.post(
            "/v1/kdna/interview/answer",
            json={"session_id": start_body["session_id"], "answer": "在所有后端 PR 中都适用"},
        )
        assert ans_res.status_code == 200
        ans_body = ans_res.json()
        assert ans_body["ok"] is True
        assert ans_body["question_source"] == "template"
        assert ans_body["candidates"][0]["applies_when"] == "在所有后端 PR 中都适用"

        assert provider.called == 0
    finally:
        close_engines(manager)


# --------------------------------------------------------------------------- #
# Real Container 0.6.0 non-mocked integration tests (pinned 0.46.0 native CLI)
# --------------------------------------------------------------------------- #

_REAL_WRITING_ASSET = "asset:human-writing-system"
_REAL_WRITING_VER = "1.0.1"
_REAL_WRITING_JIDS = [
    "judgment:reject-false-balance-and-fence-sitting",
    "judgment:vary-rhythm-without-chopping-to-drumbeat-fragments",
]
_REAL_REVIEW_ASSET = "asset:code-review-system"
_REAL_REVIEW_VER = "1.0.2"
_REAL_REVIEW_JIDS = [
    "judgment:approve-on-net-code-health-improvement",
    "judgment:hard-triage-blocking-defects-vs-nit-polish",
]


def _install_real_060_library(tmp_path: Path, official_060_samples: Path) -> KdnaLibrary:
    """Install real 0.6.0 .kdna containers into a fresh KdnaLibrary with NO mocked native_read."""
    lib = KdnaLibrary(tmp_path / "real-library")
    for filename in (
        "kdna-human-writing-system-1.0.1.zh-CN.kdna",
        "kdna-code-review-system-1.0.2.zh-CN.kdna",
    ):
        src = official_060_samples / filename
        assert src.is_file(), f"missing real 0.6.0 fixture: {src}"
        installed = lib.install(str(src))
        assert installed.get("ok") is True, installed
    return lib


@pytest.mark.usefixtures("offline_046_cli")
def test_real_060_auto_mode_touches_usage_and_runs_post_write_artifact_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    official_060_samples: Path,
) -> None:
    """Real 0.6.0 non-mocked Auto-mode flow:
    1. Discovers real installed 0.6.0 assets;
    2. Loads via kdna_library_load -> increments touch_usage on disk;
    3. Writes a deliverable file -> _selected_work_artifact_turn activates in Auto mode
       and runs post-write artifact readback + review comparison."""
    state = tmp_path / "state"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _install_real_060_library(tmp_path, official_060_samples)

    provider = ScriptedProvider([
        AssistantTurn(
            text="",
            tool_calls=[
                ToolCall(
                    id="tc-real-auto-load",
                    name="kdna_library_load",
                    arguments={
                        "asset_id": _REAL_WRITING_ASSET,
                        "asset_version": _REAL_WRITING_VER,
                        "judgment_ids": _REAL_WRITING_JIDS,
                    },
                )
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            text="",
            tool_calls=[
                ToolCall(
                    id="tc-real-auto-write",
                    name="write_file",
                    arguments={
                        "path": "draft.md",
                        "content": "# 社区通知\n\n东岸服务点自本周六起调整开放时间，明确取舍，不打官腔。\n",
                    },
                )
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="已完成初稿并写入 draft.md。", finish_reason="stop"),
        # Post-write artifact review comparison turn triggered automatically by Auto-mode review.
        AssistantTurn(text="已逐项对照「活人感写作」判断系统与保存版本，表述直接明确。", finish_reason="stop"),
    ])
    manager = SessionManager(workspace=workspace, data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    try:
        engine = manager.get_engine("real-auto-review", agent="cowork", workspace=str(workspace))
        assert engine.reply_artifact_history is True

        async def _approve(_request):
            return ApprovalOutcome.ONCE

        engine.approver = _approve

        async def _run():
            return [
                ev async for ev in engine.run(
                    "请按《活人感写作》判断系统起草一篇社区通知，写到 draft.md",
                    judgment_selection="auto",
                )
            ]

        events = asyncio.run(_run())
        assert events[-1].type is EventType.TURN_END
        assert events[-1].data["status"] == "completed"

        # 1. Real 0.6.0 asset loaded and usage recorded on disk via touch_usage.
        writing_usage = lib.entry(_REAL_WRITING_ASSET, _REAL_WRITING_VER)["entry"]["usage"]
        review_usage = lib.entry(_REAL_REVIEW_ASSET, _REAL_REVIEW_VER)["entry"]["usage"]
        assert writing_usage["use_count"] == 1
        assert writing_usage["last_used"] is not None
        assert review_usage["use_count"] == 0

        # 2. _selected_work_artifact_turn activated in Auto mode after record_auto_judgment_load.
        assert engine.kdna_active is not None
        assert engine.kdna_active["selection_mode"] == MODE_AUTO
        assert engine._work_review_judgment.strip() != ""
        assert _REAL_WRITING_ASSET in engine._work_review_judgment
        active_turn = engine._selected_work_artifact_turn()
        assert active_turn is not None
        assert active_turn.get("_artifact_review_attempted") is True

        # 3. Post-write artifact review actually executed an automatic read_file + compare turn.
        tools = [ev.data for ev in events if ev.type is EventType.TOOL_FINISHED]
        assert [(t["name"], t["status"]) for t in tools] == [
            ("kdna_library_load", "ok"),
            ("write_file", "ok"),
            ("read_file", "ok"),
        ]
        assert len(provider.inputs) == 4
        compare_messages = provider.inputs[3]
        assert any("For each criterion" in str(m.get("content") or "") for m in compare_messages)
        final_text = [ev.data["text"] for ev in events if ev.type is EventType.ASSISTANT_MESSAGE][-1]
        assert "已完整读回本次写入的 1 份文本" in final_text

        # 4. Turn receipt records the real auto-loaded 0.6.0 asset.
        turn_end_wj = events[-1].data["work_judgment"]
        assert turn_end_wj["mode"] == MODE_AUTO
        assert len(turn_end_wj["loaded_assets"]) == 1
        assert turn_end_wj["loaded_assets"][0]["asset"]["asset_id"] == _REAL_WRITING_ASSET
    finally:
        close_engines(manager)


@pytest.mark.usefixtures("offline_046_cli")
def test_real_060_custom_multi_asset_and_pure_llm_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    official_060_samples: Path,
) -> None:
    """Real 0.6.0 non-mocked verification for Custom multi-asset (selected) and Pure-LLM (none)."""
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _install_real_060_library(tmp_path, official_060_samples)

    provider = ScriptedProvider([
        # Turn 1: Custom multi-asset over two real 0.6.0 containers
        AssistantTurn(text="已综合写作与代码审查两套判断系统给出评审意见。", finish_reason="stop"),
        # Turn 2 (separate session): Pure-LLM tries to load a real 0.6.0 asset and is refused
        AssistantTurn(
            text="",
            tool_calls=[
                ToolCall(
                    id="tc-real-pure-blocked",
                    name="kdna_library_load",
                    arguments={
                        "asset_id": _REAL_WRITING_ASSET,
                        "asset_version": _REAL_WRITING_VER,
                        "judgment_ids": _REAL_WRITING_JIDS,
                    },
                )
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="已按纯大模型直接回答。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    multi_selection = {
        "selections": [
            {
                "asset_id": _REAL_WRITING_ASSET,
                "asset_version": _REAL_WRITING_VER,
                "judgment_ids": _REAL_WRITING_JIDS,
            },
            {
                "asset_id": _REAL_REVIEW_ASSET,
                "asset_version": _REAL_REVIEW_VER,
                "judgment_ids": _REAL_REVIEW_JIDS,
            },
        ]
    }
    try:
        app = create_app(manager)
        with TestClient(app).websocket_connect("/ws/session/real-multi-s1?agent=cowork") as ws:
            ws.receive_json()
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-real-multi",
                "text": "请结合写作与代码审查标准评估这篇工程复盘",
                "judgment_selection": multi_selection,
            })
            frames_multi = drain(ws)

        sys_multi = str(provider.inputs[0][0]["content"])
        assert "「活人感写作」判断系统" in sys_multi
        assert "「代码审查」判断系统" in sys_multi
        assert "<kdna-auto-discovery>" not in sys_multi

        turn_start_multi = next(f["data"] for f in frames_multi if f["type"] == "turn_start")
        wj_multi = turn_start_multi["work_judgment"]
        assert wj_multi["mode"] == MODE_SELECTED
        assert wj_multi["multi"] is True
        assert [a["asset_id"] for a in wj_multi["assets"]] == [_REAL_WRITING_ASSET, _REAL_REVIEW_ASSET]

        # Both real 0.6.0 assets recorded usage in Selected mode.
        assert lib.entry(_REAL_WRITING_ASSET, _REAL_WRITING_VER)["entry"]["usage"]["use_count"] == 1
        assert lib.entry(_REAL_WRITING_ASSET, _REAL_WRITING_VER)["entry"]["usage"]["last_used"] is not None
        assert lib.entry(_REAL_REVIEW_ASSET, _REAL_REVIEW_VER)["entry"]["usage"]["use_count"] == 1
        assert lib.entry(_REAL_REVIEW_ASSET, _REAL_REVIEW_VER)["entry"]["usage"]["last_used"] is not None

        # Pure-LLM session against the exact same real library blocks tool load and leaves usage unchanged.
        with TestClient(app).websocket_connect("/ws/session/real-pure-s1?agent=cowork") as ws:
            ws.receive_json()
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-real-pure",
                "text": "直接用纯大模型概括什么是幂等性",
                "judgment_selection": "none",
            })
            frames_pure = drain(ws)

        sys_pure = str(provider.inputs[1][0]["content"])
        assert "<kdna-auto-discovery>" not in sys_pure
        assert "<task-judgment-context>" not in sys_pure
        assert _REAL_WRITING_ASSET not in sys_pure

        tool_messages = [m for m in provider.inputs[2] if m.get("role") == "tool"]
        assert tool_messages
        blocked = json.loads(tool_messages[-1]["content"])
        assert blocked["ok"] is False
        assert blocked["code"] == "KDNA_DISABLED_BY_USER"

        assert any(f["type"] == "turn_end" and f["data"]["status"] == "completed" for f in frames_pure)
        snap_pure = manager.session_messages_snapshot("real-pure-s1")
        assert snap_pure["work_judgment"]["mode"] == MODE_NONE

        # Pure-LLM must not increment usage counts.
        assert lib.entry(_REAL_WRITING_ASSET, _REAL_WRITING_VER)["entry"]["usage"]["use_count"] == 1
        assert lib.entry(_REAL_REVIEW_ASSET, _REAL_REVIEW_VER)["entry"]["usage"]["use_count"] == 1
    finally:
        close_engines(manager)


# --------------------------------------------------------------------------- #
# Mid-session switching, ephemeral & soul_muted, auto pre-turn fast-path,
# and Super Assistant reconnection
# --------------------------------------------------------------------------- #


def test_mid_session_judgment_switching_and_read_trace_provenance(tmp_path, monkeypatch):
    """Turn 2+ may switch Auto -> Custom -> Pure-LLM -> Custom freely without
    KDNA_WORK_SELECTION_LOCKED, preserving immutable per-turn provenance while
    conversation_binding() reads the latest turn delta."""
    from coworker.task_judgment import conversation_binding

    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _seed_library(tmp_path)
    provider = ScriptedProvider([
        AssistantTurn(text="回合1：自动模式回答。", finish_reason="stop"),
        AssistantTurn(text="回合2：已依据 j-writing-1 改写完成。", finish_reason="stop"),
        AssistantTurn(text="回合3：纯大模型直接回答。", finish_reason="stop"),
        AssistantTurn(text="回合4：已依据 j-code-1 完成架构评审。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/switch-s1?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"

            # Turn 1: Auto mode (casual greeting)
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-sw-1",
                "text": "你好",
                "judgment_selection": "auto",
            })
            f1 = drain(ws)
            assert any(f["type"] == "turn_end" and f["data"]["status"] == "completed" for f in f1)
            assert not any(f["type"] == "error" for f in f1)

            # Turn 2: Switch to Custom (writing.style)
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-sw-2",
                "text": "按写作标准润色这一段",
                "judgment_selection": {
                    "asset_id": "writing.style",
                    "asset_version": "1.0.0",
                    "judgment_ids": ["j-writing-1"],
                },
            })
            f2 = drain(ws)
            t2_end = next(f["data"] for f in f2 if f["type"] == "turn_end")
            assert t2_end["status"] == "completed"
            assert t2_end["read_trace"]["mode"] == "custom"
            assert t2_end["read_trace"]["assets"][0]["asset_id"] == "writing.style"
            assert t2_end["read_trace"]["assets"][0]["cited_judgment_ids"] == ["j-writing-1"]
            assert t2_end["read_trace"]["assets"][0]["unverified_citation_count"] == 0

            # Turn 3: Switch to Pure-LLM ("none")
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-sw-3",
                "text": "现在切到纯大模型解释一下事务隔离级别",
                "judgment_selection": "none",
            })
            f3 = drain(ws)
            t3_end = next(f["data"] for f in f3 if f["type"] == "turn_end")
            assert t3_end["status"] == "completed"
            assert t3_end["read_trace"]["mode"] == "none"
            assert t3_end["read_trace"]["assets"] == []

            # Turn 4: Switch to Custom (review.code)
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-sw-4",
                "text": "再切到代码架构评审准则",
                "judgment_selection": {
                    "asset_id": "review.code",
                    "asset_version": "1.0.0",
                    "judgment_ids": ["j-code-1"],
                },
            })
            f4 = drain(ws)
            t4_end = next(f["data"] for f in f4 if f["type"] == "turn_end")
            assert t4_end["status"] == "completed"
            assert t4_end["read_trace"]["mode"] == "custom"
            assert t4_end["read_trace"]["assets"][0]["asset_id"] == "review.code"

        # Earlier user turns preserve immutable per-turn bindings; latest wins for conversation_binding().
        engine = manager.get_engine("switch-s1")
        user_bindings = [m.get("_work_judgment") for m in engine.messages if m.get("role") == "user"]
        assert [b["mode"] for b in user_bindings] == [MODE_AUTO, MODE_SELECTED, MODE_NONE, MODE_SELECTED]
        assert user_bindings[1]["asset"]["asset_id"] == "writing.style"
        assert user_bindings[3]["asset"]["asset_id"] == "review.code"
        latest = conversation_binding(engine.messages)
        assert latest is not None and latest["asset"]["asset_id"] == "review.code"

        # Persisted assistant messages carry structured read_trace.
        snap = manager.session_messages_snapshot("switch-s1")
        assistant_msgs = [m for m in snap["messages"] if m.get("role") == "assistant"]
        assert len(assistant_msgs) == 4
        assert assistant_msgs[1]["read_trace"]["mode"] == "custom"
        assert assistant_msgs[2]["read_trace"]["mode"] == "none"
        assert assistant_msgs[3]["read_trace"]["assets"][0]["asset_id"] == "review.code"
    finally:
        close_engines(manager)


def test_ephemeral_and_soul_muted_turn_contract(tmp_path, monkeypatch):
    """The first user message fixes temporary mode and later turns keep its memory boundary."""
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _seed_library(tmp_path)

    provider = ScriptedProvider([
        # Turn 1 (ephemeral=True, soul_muted=False): model tries to call remember -> blocked!
        AssistantTurn(
            text="",
            tool_calls=[
                ToolCall(
                    id="tc-eph-mem",
                    name="remember",
                    arguments={"content": "Should never be saved in ephemeral mode"},
                )
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="临时对话已完成（保持 Soul，不读写记忆）。", finish_reason="stop"),
        # Turn 2 (ephemeral=True, soul_muted=True): neither Memory nor Soul active
        AssistantTurn(text="临时对话且已静音 Soul。", finish_reason="stop"),
        AssistantTurn(text="这仍然是临时对话。", finish_reason="stop"),
        # A separate normal conversation restores Memory and Soul.
        AssistantTurn(text="正常对话已恢复记忆与 Soul。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    consolidated: list[str] = []
    manager._maybe_consolidate_memory = (
        lambda sid, *a, **kw: consolidated.append(sid)
        if not bool((manager._engines.get(sid) and manager._engines[sid]._turn_ephemeral))
        else None
    )

    # Inject deterministic personal_context_resolver representing live Memory + confirmed Soul KDNA.
    def _fake_personal_context(session_id: str, *, ephemeral: bool = False, soul_muted: bool = False):
        return {
            "memory_ids": [] if ephemeral else ["mem-pref-1", "mem-pref-2"],
            "memory_count": 0 if ephemeral else 2,
            "memory_block": "" if ephemeral else "<user_memory>\nUSER_MEMORY_SENTINEL_XYZ\n</user_memory>",
            "soul_active": not soul_muted,
            "soul_topic_count": 0 if soul_muted else 2,
            "soul_block": "" if soul_muted else "<soul_kdna>\nSOUL_KDNA_SENTINEL_ABC\n</soul_kdna>",
            "ephemeral": ephemeral,
        }

    manager.resolve_personal_context = _fake_personal_context  # type: ignore[method-assign]
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/eph-s1?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"

            # Turn 1: ephemeral=True, soul_muted=False
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-eph-1",
                "text": "这是一条临时对话",
                "ephemeral": True,
                "soul_muted": False,
                "judgment_selection": "none",
            })
            f1 = drain(ws)
            t1_start = next(f["data"] for f in f1 if f["type"] == "turn_start")
            t1_end = next(f["data"] for f in f1 if f["type"] == "turn_end")
            assert t1_start["personal_context_trace"] == {
                "memory_count": 0,
                "memory_ids": [],
                "soul_active": True,
                "soul_topic_count": 2,
                "ephemeral": True,
            }
            assert t1_end["personal_context_trace"]["ephemeral"] is True
            assert t1_end["personal_context_trace"]["soul_active"] is True

            # Verify system prompt omitted Memory but kept Soul KDNA, and remember tool was blocked.
            sys1 = str(provider.inputs[0][0]["content"])
            assert "USER_MEMORY_SENTINEL_XYZ" not in sys1
            assert "SOUL_KDNA_SENTINEL_ABC" in sys1
            tool_msgs_1 = [m for m in provider.inputs[1] if m.get("role") == "tool"]
            assert tool_msgs_1 and "ephemeral" in str(tool_msgs_1[-1]["content"]).lower()

            # Turn 2: ephemeral=True, soul_muted=True
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-eph-2",
                "text": "临时对话且暂时关闭 Soul",
                "ephemeral": True,
                "soul_muted": True,
                "judgment_selection": "none",
            })
            f2 = drain(ws)
            t2_end = next(f["data"] for f in f2 if f["type"] == "turn_end")
            assert t2_end["personal_context_trace"] == {
                "memory_count": 0,
                "memory_ids": [],
                "soul_active": False,
                "soul_topic_count": 0,
                "ephemeral": True,
            }
            sys2 = str(provider.inputs[2][0]["content"])
            assert "USER_MEMORY_SENTINEL_XYZ" not in sys2
            assert "SOUL_KDNA_SENTINEL_ABC" not in sys2

        with TestClient(create_app(manager)).websocket_connect("/ws/session/eph-s1?agent=cowork") as ws:
            assert ws.receive_json()["data"]["snapshot"]["temporary"] is True
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-eph-3",
                "text": "继续临时对话，不再传模式字段",
                "soul_muted": False,
                "judgment_selection": "none",
            })
            f3 = drain(ws)
            t3_end = next(f["data"] for f in f3 if f["type"] == "turn_end")
            assert t3_end["personal_context_trace"] == {
                "memory_count": 0,
                "memory_ids": [],
                "soul_active": True,
                "soul_topic_count": 2,
                "ephemeral": True,
            }
            sys3 = str(provider.inputs[3][0]["content"])
            assert "USER_MEMORY_SENTINEL_XYZ" not in sys3
            assert "SOUL_KDNA_SENTINEL_ABC" in sys3

        with TestClient(create_app(manager)).websocket_connect("/ws/session/normal-s1?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-normal-1",
                "text": "这是独立的常规对话",
                "judgment_selection": "none",
            })
            normal_frames = drain(ws)
            normal = next(f["data"] for f in normal_frames if f["type"] == "turn_end")
            assert normal["personal_context_trace"]["memory_count"] == 2
            assert normal["personal_context_trace"]["ephemeral"] is False
            assert "USER_MEMORY_SENTINEL_XYZ" in str(provider.inputs[4][0]["content"])
            ws.send_json({"type": "user_message", "text": "中途尝试切换", "ephemeral": True})
            refused = ws.receive_json()
            assert refused["type"] == "input_rejected"
            assert refused["data"]["code"] == "client_temporary_mode_locked"
            assert len(provider.inputs) == 5

        # Snapshot strips internal _ephemeral/_soul_muted markers but preserves personal_context_trace.
        snap = manager.session_messages_snapshot("eph-s1")
        for msg in snap["messages"]:
            assert "_ephemeral" not in msg
            assert "_soul_muted" not in msg
        assistant_msgs = [
            m for m in snap["messages"]
            if m.get("role") == "assistant" and not m.get("tool_calls")
        ]
        assert len(assistant_msgs) == 3
        assert assistant_msgs[0]["personal_context_trace"]["ephemeral"] is True
        assert assistant_msgs[1]["personal_context_trace"]["soul_active"] is False
        assert assistant_msgs[2]["personal_context_trace"]["memory_count"] == 0
    finally:
        close_engines(manager)


def test_auto_mode_preturn_fastpath_preloads_match_and_bypasses_casual(tmp_path, monkeypatch):
    """Auto mode bypasses casual turns with zero preloaded assets, and preloads high-confidence
    domain/explicitly-named matches directly into Turn-1 context while keeping discovery tools."""
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = _seed_library(tmp_path)
    provider = ScriptedProvider([
        AssistantTurn(text="你好！有什么需要帮忙的？", finish_reason="stop"),
        AssistantTurn(text="已按 j-writing-1 极简沟通写作原则优化完毕。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/auto-fast-1?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"

            # Casual greeting -> zero preloaded assets.
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-af-1",
                "text": "你好",
                "judgment_selection": "auto",
            })
            f1 = drain(ws)
            t1_end = next(f["data"] for f in f1 if f["type"] == "turn_end")
            assert t1_end["read_trace"]["mode"] == "auto"
            assert t1_end["read_trace"]["assets"] == []

            # Explicit asset/domain prompt -> pre-turn fast-path preloads writing.style directly!
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-af-2",
                "text": "请用极简沟通写作原则帮我改写这篇公众号写作稿件",
                "judgment_selection": "auto",
            })
            f2 = drain(ws)
            t2_end = next(f["data"] for f in f2 if f["type"] == "turn_end")
            assert t2_end["status"] == "completed"
            assert t2_end["read_trace"]["mode"] == "auto"
            assert [a["asset_id"] for a in t2_end["read_trace"]["assets"]] == ["writing.style"]
            assert t2_end["read_trace"]["assets"][0]["cited_judgment_ids"] == ["j-writing-1"]

            sys2 = str(provider.inputs[1][0]["content"])
            assert "<kdna-auto-discovery>" in sys2
            assert "<task-judgment-context>" in sys2
            assert "极简沟通写作原则" in sys2
    finally:
        close_engines(manager)


def test_super_assistant_reconnected_to_memory_soul_and_work_kdna(tmp_path, monkeypatch):
    """Super Assistant has unified Memory, Soul KDNA, work_judgment_resolver, and KDNA library
    tools without the retired 'not yet connected' disclaimer, while keeping private boundaries."""
    from coworker import account_wall
    from coworker.assistant_access import request_lease

    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setattr(
        account_wall,
        "status",
        lambda: {"enabled": True, "signed_in": True, "user_id": "sa-user-1"},
    )
    lib = _seed_library(tmp_path)
    provider = ScriptedProvider([
        AssistantTurn(text="超级助手已依据 j-writing-1 完成审校。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    try:
        client = TestClient(create_app(manager))
        snap = client.get("/v1/super-assistant").json()
        ctx = snap["context"]
        assert client.post("/v1/super-assistant", json={"name": "向北", "context": ctx}).status_code == 200
        created = client.post("/v1/super-assistant/sessions", json={"context": ctx})
        assert created.status_code == 200, created.text
        sid = created.json()["session_id"]

        lease = manager.assistant_access.authenticate(ctx)
        token = request_lease.set(lease)
        try:
            engine = manager.get_engine(sid)
            assert engine.work_judgment_resolver is not None
            assert engine.personal_context_resolver is not None
            names = set(engine.registry.names())
            assert {"remember", "forget", "kdna_library_search", "kdna_library_load"} <= names
            assert not (names & {"spawn_subagent", "create_goal", "register_hook", "schedule_task"})
            assert "not yet connected" not in (engine._directory_base_instructions or "").lower()
            assert "尚未接入" not in (engine._directory_base_instructions or "")
        finally:
            request_lease.reset(token)

        # Verify Super Assistant WS turn consumes Custom KDNA selection cleanly.
        with client.websocket_connect(f"/ws/session/{sid}") as ws:
            ws.send_json({"type": "assistant_context", "context": ctx})
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-sa-1",
                "text": "请帮我审校这篇文章",
                "judgment_selection": {
                    "asset_id": "writing.style",
                    "asset_version": "1.0.0",
                    "judgment_ids": ["j-writing-1"],
                },
            })
            frames = drain(ws)
        t_end = next(f["data"] for f in frames if f["type"] == "turn_end")
        assert t_end["status"] == "completed"
        assert t_end["read_trace"]["mode"] == "custom"
        assert t_end["read_trace"]["assets"][0]["asset_id"] == "writing.style"
        sys_msg = str(provider.inputs[0][0]["content"])
        assert "极简沟通写作原则" in sys_msg
        assert "not yet connected" not in sys_msg.lower()
    finally:
        close_engines(manager)


@pytest.mark.usefixtures("offline_046_cli")
def test_builtin_whitepaper_selectable_deduped_and_consumable_in_custom_and_auto_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue 3 regression: built-in bundled KDNA Whitepaper is exposed as a selectable
    asset on a brand-new empty library, deduplicated cleanly when installed locally,
    readable via native-read/raw-bytes, and consumable end-to-end in Custom & Auto turns."""
    import hashlib
    from urllib.parse import quote

    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = KdnaLibrary(tmp_path / "empty-library")

    provider = ScriptedProvider([
        AssistantTurn(text="已依据内置 KDNA 白皮书通篇判断完成阐述。", finish_reason="stop"),
        AssistantTurn(text="已依据内置 KDNA 白皮书 judgment:origins 完成阐述。", finish_reason="stop"),
        AssistantTurn(text="第二轮复用同一内置白皮书绑定通过校验。", finish_reason="stop"),
        AssistantTurn(text="自动模式已发现并预载内置 KDNA 白皮书。", finish_reason="stop"),
    ])
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = lib
    manager._maybe_autotitle = lambda *_: None
    try:
        app = create_app(manager)
        client = TestClient(app)

        # 1. Backward compatibility: default GET /v1/library/assets keeps empty user index empty.
        default_list = client.get("/v1/library/assets").json()
        assert default_list["ok"] is True
        assert default_list["assets"] == []

        # 2. Selectable / include_builtin=true exposes built-in KDNA Whitepaper with clear markers.
        with_builtin = client.get("/v1/library/assets?include_disabled=true&include_builtin=true").json()
        assert with_builtin["ok"] is True
        wp_rows = [a for a in with_builtin["assets"] if a["asset_id"] == "asset:kdna-whitepaper"]
        assert len(wp_rows) == 1
        wp = wp_rows[0]
        assert wp["version"] == "2.1.0"
        assert wp["builtin"] is True
        assert wp["official"] is True
        assert wp["source"] == "builtin"
        assert wp["state"] == "enabled"
        assert wp["protected"] is False
        assert wp["title"] == "KDNA 白皮书"
        assert wp["title_en"] == "KDNA Whitepaper"
        assert wp["asset_sha256"].startswith("sha256:")

        # Language localization keeps canonical asset_sha256 consistent.
        en_list = client.get("/v1/library/selectable?lang=en").json()
        assert en_list["ok"] is True
        wp_en = next(a for a in en_list["assets"] if a["asset_id"] == "asset:kdna-whitepaper")
        assert wp_en["title"] == "KDNA Whitepaper"
        assert wp_en["asset_sha256"] == wp["asset_sha256"]

        # 3. native-read (catalog) and raw-bytes work directly on the built-in asset without mutating library.json.
        cat_res = client.post(
            "/v1/library/native-read",
            json={"asset_id": "asset:kdna-whitepaper", "version": "2.1.0", "mode": "catalog"},
        ).json()
        assert cat_res["ok"] is True
        assert len(cat_res["catalog"]) == 40
        assert cat_res["read_recorded"] is False
        assert lib.status()["index_health"] == "missing"

        raw_res = client.get(
            f"/v1/library/assets/{quote('asset:kdna-whitepaper', safe='')}/2.1.0/raw-bytes"
        )
        assert raw_res.status_code == 200
        assert f"sha256:{hashlib.sha256(raw_res.content).hexdigest()}" == wp["asset_sha256"]

        # 4a. Custom Mode WS turn selecting built-in Whitepaper via wildcard ["*"] (multi-select modal default)!
        with client.websocket_connect("/ws/session/builtin-custom-wildcard?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-builtin-wild",
                "text": "请用 KDNA 白皮书说明判断资产与普通文档的区别",
                "judgment_selection": {
                    "asset_id": "asset:kdna-whitepaper",
                    "asset_version": "2.1.0",
                    "judgment_ids": [ALL_JUDGMENTS_SENTINEL],
                },
            })
            fw = drain(ws)
            tw_start = next(f["data"] for f in fw if f["type"] == "turn_start")
            tw_end = next(f["data"] for f in fw if f["type"] == "turn_end")
            assert tw_start["work_judgment"]["mode"] == MODE_SELECTED
            assert tw_start["work_judgment"]["asset"]["asset_id"] == "asset:kdna-whitepaper"
            assert tw_end["status"] == "completed"
            assert tw_end["read_trace"]["mode"] == "custom"
            assert tw_end["read_trace"]["assets"][0]["asset_id"] == "asset:kdna-whitepaper"
            assert len(tw_end["read_trace"]["assets"][0]["read_judgment_ids"]) >= 1

        # 4b. Custom Mode WS turn selecting built-in Whitepaper with explicit judgment_id + Turn 2 verify!
        with client.websocket_connect("/ws/session/builtin-custom?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-builtin-1",
                "text": "请用 KDNA 白皮书解释判断作品的起源",
                "judgment_selection": {
                    "asset_id": "asset:kdna-whitepaper",
                    "asset_version": "2.1.0",
                    "judgment_ids": ["judgment:origins"],
                },
            })
            f1 = drain(ws)
            t1_start = next(f["data"] for f in f1 if f["type"] == "turn_start")
            t1_end = next(f["data"] for f in f1 if f["type"] == "turn_end")
            assert t1_start["work_judgment"]["mode"] == MODE_SELECTED
            assert t1_start["work_judgment"]["asset"]["asset_id"] == "asset:kdna-whitepaper"
            assert t1_end["status"] == "completed"
            assert t1_end["read_trace"]["mode"] == "custom"
            assert t1_end["read_trace"]["assets"][0]["asset_id"] == "asset:kdna-whitepaper"
            assert "judgment:origins" in t1_end["read_trace"]["assets"][0]["cited_judgment_ids"]

            # Turn 2 re-verifies the existing built-in binding cleanly.
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-builtin-2",
                "text": "继续补充一个例子",
            })
            f2 = drain(ws)
            assert any(f["type"] == "turn_end" and f["data"]["status"] == "completed" for f in f2)

        sys_custom = str(provider.inputs[0][0]["content"])
        assert "<task-judgment-context>" in sys_custom
        assert "asset:kdna-whitepaper" in sys_custom

        # 5. Auto Mode WS turn on an empty user library discovers & preloads built-in Whitepaper.
        with client.websocket_connect("/ws/session/builtin-auto?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({
                "type": "user_message",
                "client_message_id": "m-builtin-auto-1",
                "text": "请根据 KDNA 白皮书解释什么是判断系统",
                "judgment_selection": "auto",
            })
            fa = drain(ws)
            ta_end = next(f["data"] for f in fa if f["type"] == "turn_end")
            assert ta_end["status"] == "completed"
            assert ta_end["read_trace"]["mode"] == "auto"
            assert [a["asset_id"] for a in ta_end["read_trace"]["assets"]] == ["asset:kdna-whitepaper"]

        # 6. Deduplication: installing a local copy keeps one entry and preserves user state.
        wp_src = (
            Path(__file__).resolve().parents[1]
            / "coworker"
            / "data"
            / "samples"
            / "kdna-whitepaper-2.1.0.zh-CN.kdna"
        )
        installed = lib.install(str(wp_src), source="local")
        assert installed["ok"] is True
        deduped = client.get("/v1/library/assets?include_disabled=true&include_builtin=true").json()
        wp_after = [a for a in deduped["assets"] if a["asset_id"] == "asset:kdna-whitepaper"]
        assert len(wp_after) == 1
        assert wp_after[0]["source"] == "local"
        assert wp_after[0].get("builtin") is not True

        # Disabling the user-installed copy must not resurrect a duplicate built-in entry.
        assert lib.set_state("asset:kdna-whitepaper", "disabled", "2.1.0")["ok"] is True
        selectable_after_disable = client.get("/v1/library/selectable").json()
        assert not any(
            a["asset_id"] == "asset:kdna-whitepaper" for a in selectable_after_disable["assets"]
        )
    finally:
        close_engines(manager)
