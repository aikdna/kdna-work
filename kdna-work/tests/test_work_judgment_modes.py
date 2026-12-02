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
        # Auto discovery includes confirmed enabled non-protected assets only.
        assert "<kdna-auto-discovery>" in sys_msg
        assert "writing.style@1.0.0" in sys_msg
        assert "review.code@1.0.0" in sys_msg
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
                "text": "帮我改写文案",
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
                    "帮我起草一篇社区通知，写到 draft.md",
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
