"""F3-1 — task-level real judgment consumption (backend/data plane).

The tests use a pinned native CLI to create real assets in a temp
library. The manager/task tests use a deterministic StubProvider, so no model,
credential or socket is involved. Two invariants are pinned here:

* the stored binding carries metadata/hashes only — never the read body;
* the block that actually reaches the provider is the one whose hash was
  recorded, and a task with a binding never falls back to the legacy active
  capsule.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import coworker.agent as agent_module
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager
from coworker.task_judgment import (
    CLOSURE_BLOCK_FORMAT,
    KdnaTaskBindingError,
    build_selected_binding,
    check_task_selection,
    none_binding,
    normalize_content,
    task_selection_limit,
    validate_binding,
    verify_selected,
)
from coworker.tasks import (
    STATE_ANSWERED,
    TERMINAL_STATES,
    AssistantTaskBinding,
    DispatchedTaskStore,
    TaskRecord,
    task_detail_view,
    task_session_id,
)
from coworker.tools import kdna_native
from coworker.tools.kdna_authoring import create_from_draft
from coworker.tools.kdna_library import KdnaLibrary

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
requires_cli = pytest.mark.skipif(
    not REAL_CLI, reason="task judgment tests require COWORKER_KDNA_CLI_JS"
)
NOW = "2026-10-20T00:00:00Z"
STUB_REPLY = "stub-model: task completed with the selected judgments"


def draft() -> dict[str, Any]:
    return {
        "id": "task-edge-1",
        "title": "任务消费测试",
        "summary": "任务级读取测试。",
        "domain": "工作",
        "relation": "mine",
        "version": "1.0",
        "issues": [
            {
                "id": "opening",
                "question": "先做什么？",
                "judgment": "先确认目标。",
                "why": "目标决定步骤。",
                "conditions": "内部工作。",
                "source": "草稿",
            },
            {
                "id": "second",
                "question": "如何记录？",
                "judgment": "保留简短理由。",
                "why": "便于复核。",
                "conditions": "日常项目。",
                "source": "草稿",
            },
        ],
    }


def _library_asset(tmp_path: Path) -> tuple[KdnaLibrary, dict[str, Any]]:
    library = KdnaLibrary(tmp_path / "library")
    created = create_from_draft(
        draft(),
        language="zh",
        library=library,
        work_dir=tmp_path / "create",
        now=NOW,
    )
    assert created["ok"] is True, created
    return library, created


def _selection(created: dict[str, Any], ids: list[str] | None = None) -> dict[str, Any]:
    return {
        "asset_id": created["asset_id"],
        "asset_version": created["version"],
        "judgment_ids": ids or ["opening"],
    }


def _all_keys(value: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        keys.update(value.keys())
        for item in value.values():
            keys.update(_all_keys(item))
    elif isinstance(value, list):
        for item in value:
            keys.update(_all_keys(item))
    return keys


class RecordingProvider(ProviderClient):
    """Records the exact messages the engine sends; no network/model."""

    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append(copy.deepcopy(messages))
        return AssistantTurn(text=STUB_REPLY)

    def capabilities(self, model):
        return ModelCapabilities()


def _manager(tmp_path: Path, monkeypatch, provider: ProviderClient) -> SessionManager:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "prefs.json").write_text(
        json.dumps({"scratch_base": str(tmp_path / "sessions"), "onboarding": {"completed": True}}),
        encoding="utf-8",
    )
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    return SessionManager(workspace=tmp_path / "ws", data_dir=state, provider=provider)


async def _wait_terminal(manager: SessionManager, task_id: str, timeout: float = 30.0) -> TaskRecord:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        record = manager.tasks.get(task_id)
        if record is not None and record.state in TERMINAL_STATES:
            return record
        await asyncio.sleep(0.05)
    raise AssertionError(f"task {task_id} did not settle: {manager.tasks.get(task_id)}")


def _block_from_messages(messages: list[dict[str, Any]]) -> str:
    for message in messages:
        content = message.get("content")
        if isinstance(content, str) and "<task-judgment-context>" in content:
            start = content.index("<task-judgment-context>")
            end = content.index("</task-judgment-context>") + len("</task-judgment-context>")
            return content[start:end]
    raise AssertionError("no task judgment block reached the provider")


def test_selection_classification_and_validation():
    assert check_task_selection(None) == ("legacy", None)
    assert check_task_selection("none") == ("none", None)
    mode, spec = check_task_selection(
        {"asset_id": "asset:work:a", "asset_version": "1.0.0", "judgment_ids": ["j"]}
    )
    assert mode == "selected"
    assert spec == {"asset_id": "asset:work:a", "asset_version": "1.0.0", "judgment_ids": ["j"]}
    for bad in (
        "selected",
        {},
        {"asset_id": "", "asset_version": "1.0.0", "judgment_ids": ["j"]},
        {"asset_id": "a", "asset_version": "1.0.0", "judgment_ids": []},
        {"asset_id": "a", "asset_version": "1.0.0", "judgment_ids": ["j"], "extra": 1},
        {"asset_id": "a", "asset_version": "1.0.0", "judgment_ids": ["j", "j"]},
        {"asset_id": "a", "asset_version": "1.0.0", "judgment_ids": ["j,k"]},
    ):
        with pytest.raises(KdnaTaskBindingError) as exc:
            check_task_selection(bad)
        assert exc.value.code == "KDNA_TASK_SELECTION_INVALID"


def test_a_multi_judgment_selection_is_refused_by_name(monkeypatch):
    """CLI 0.43.2 selects one judgment per read; say so instead of KDNA_ARGUMENT_INVALID."""
    monkeypatch.setattr(kdna_native, "status", lambda: {
        "ok": True, "cli_version": "0.43.2", "max_judgment_ids": 1,
    })
    with pytest.raises(KdnaTaskBindingError) as exc:
        check_task_selection({"asset_id": "asset:work:a", "asset_version": "1.0.0",
                              "judgment_ids": ["judgment:one", "judgment:two"]})
    assert exc.value.code == "KDNA_TASK_SELECTION_SINGLE_JUDGMENT_REQUIRED"
    assert exc.value.detail["judgment_ids"] == 2
    assert exc.value.detail["pinned_cli"] == "0.43.2"


@pytest.mark.parametrize(("runtime_max", "expected"), [(1, 1), (None, 32)])
def test_task_list_advertises_the_selection_limit(tmp_path, monkeypatch, runtime_max, expected):
    from fastapi.testclient import TestClient

    from coworker.server import create_app

    monkeypatch.setattr(kdna_native, "status", lambda: {
        "ok": True, "cli_version": "0.43.2" if runtime_max == 1 else "0.46.0",
        "max_judgment_ids": runtime_max,
    })
    manager = _manager(tmp_path, monkeypatch, RecordingProvider())
    client = TestClient(create_app(manager))
    snapshot = client.get("/v1/tasks")
    assert snapshot.status_code == 200
    assert snapshot.json()["max_judgment_ids"] == expected

    limit = task_selection_limit()
    ids = [f"j:{index}" for index in range(limit + 1)]
    refused = client.post("/v1/tasks", json={
        "text": "拒绝超出运行时选择上限",
        "selection": _selection({"asset_id": "asset:work:a", "version": "1.0.0"}, ids),
    })
    assert refused.status_code == 400
    assert refused.json()["code"] == (
        "KDNA_TASK_SELECTION_SINGLE_JUDGMENT_REQUIRED" if expected == 1
        else "KDNA_TASK_SELECTION_LIMIT_EXCEEDED"
    )
    assert manager.tasks.list() == []


def test_binding_validation_rejects_body_and_unknown_shapes(tmp_path):
    binding = {
        "schema": 1,
        "mode": "none",
        "explicit": True,
        "created_at": NOW,
        "attempts": [],
    }
    validate_binding(binding)
    for bad in (
        {**binding, "content": {}},
        {**binding, "mode": "legacy"},
        {**binding, "schema": 2},
        {k: v for k, v in binding.items() if k != "attempts"},
    ):
        with pytest.raises(ValueError):
            validate_binding(bad)


def test_record_view_hides_binding_and_detail_exposes_metadata():
    binding = {
        "schema": 1,
        "mode": "none",
        "explicit": True,
        "created_at": NOW,
        "attempts": [{"n": 1, "at": NOW, "session_id": "__task__t1", "mode": "none"}],
    }
    record = TaskRecord(task_id="t1", text="做一件事", judgment_binding=binding)
    assert "judgment_binding" not in record.view()
    detail = task_detail_view(record)
    assert detail["judgment"]["mode"] == "none"
    assert detail["judgment"]["explicit"] is True
    assert detail["judgment"]["attempts"][0]["n"] == 1
    assert "judgment_binding" not in detail

    legacy = TaskRecord(task_id="t2", text="旧任务")
    legacy_detail = task_detail_view(legacy)
    assert legacy_detail["judgment"]["mode"] == "legacy"
    assert legacy_detail["judgment"]["legacy"] is True
    assert legacy_detail["judgment"]["read"] is None


def test_store_round_trip_keeps_binding_private_and_marks_attempts(tmp_path):
    path = tmp_path / "tasks.json"
    store = DispatchedTaskStore(path)
    binding = {
        "schema": 1,
        "mode": "none",
        "explicit": True,
        "created_at": NOW,
        "attempts": [],
    }
    record, created = store.accept(
        task_id="t1", text="做一件事", device_id="", nonce="n1",
        source="desktop", judgment_binding=binding,
    )
    assert created is True
    store.mark_running("t1", session_id=task_session_id("t1"), attempt={"mode": "none"})
    reloaded = DispatchedTaskStore(path).get("t1")
    assert reloaded is not None
    assert reloaded.judgment_binding["mode"] == "none"
    assert reloaded.judgment_binding["attempts"][0]["n"] == 1
    assert reloaded.judgment_binding["attempts"][0]["session_id"] == task_session_id("t1")
    assert "judgment_binding" not in reloaded.view()

    old_path = tmp_path / "old-tasks.json"
    old_path.write_text(json.dumps({"tasks": [{
        "task_id": "t0", "text": "旧任务", "state": "answered", "created_at": NOW,
    }]}), encoding="utf-8")
    old = DispatchedTaskStore(old_path).get("t0")
    assert old is not None and old.judgment_binding is None
    assert task_detail_view(old)["judgment"]["mode"] == "legacy"


def test_assistant_task_cannot_carry_a_judgment_binding():
    session_id = task_session_id("t1")
    assistant = AssistantTaskBinding(
        subject="s", assistant_id="a", device_id="d", grant_id="g",
        pairing_fingerprint="p", session_id=session_id,
    )
    with pytest.raises(ValueError):
        TaskRecord(
            task_id="t1",
            text="x",
            device_id="d",
            session_id=session_id,
            assistant_binding=assistant,
            judgment_binding=none_binding(),
        )


def test_normalize_content_strips_only_per_read_handles():
    content = {
        "closure": [{"role": "judgment", "target": {"id": "j"}}],
        "asset_index": [
            {"target": {"id": "j"}, "handle_id": "retained-handle:one"},
            {"target": {"id": "k"}},
        ],
        "expansion_handles": [{"handle_id": "retained-handle:two"}],
    }
    normalized = normalize_content(content)
    assert "handle_id" not in _all_keys(normalized)
    assert normalized["asset_index"][0]["handle_omitted"] is True
    assert normalized["asset_index"][1] == {"target": {"id": "k"}}
    assert normalized["expansion_handles"]["omitted"] == 1
    assert normalized["closure"] == content["closure"]


def test_human_binding_checks_the_complete_read_and_reuses_the_recorded_format(monkeypatch):
    from coworker import task_judgment as task

    spec = {"asset_id": "asset:test-projector", "asset_version": "1.0.0", "judgment_ids": ["j"]}
    digest = "sha256:" + "a" * 64
    library = SimpleNamespace(entry=lambda *_: {"ok": True, "entry": {
        "asset_id": spec["asset_id"], "version": spec["asset_version"],
        "asset_sha256": digest, "title": "Read test", "state": "enabled",
    }})
    content = {"selected": spec, "closure": [{
        "role": "judgment", "target": {"kind": "judgment", "id": "j"},
        "value": {"id": "j", "statement": "What should always be preserved? " * 50},
    }]}
    read = {
        "content": content, "envelope": {"content": content, "request_id": "cli:first"},
        "channel": "read_envelope", "kind": "read_envelope", "status": "ready",
        "tuple": {}, "snapshot_id": "snapshot:first", "receipt": {"receipt_id": "receipt:first"},
        "budget": {}, "diagnostics": [], "body_bytes": 1_500, "asset_sha256": digest,
    }
    monkeypatch.setattr(task, "_read_exact", lambda *args, **kwargs: read)
    monkeypatch.setattr(task, "render_human_text", lambda *_: None)
    old, old_prepared = task.prepare_selected_binding(spec, library)

    monkeypatch.setattr(task, "render_human_text", lambda *_: "Author judgment j — Retain the original.")
    human, human_prepared = task.prepare_selected_binding(spec, library)
    assert human["hashes"]["format"] == task.HUMAN_BLOCK_FORMAT
    assert human["hashes"]["content_sha256"] == old["hashes"]["content_sha256"]
    assert "envelope" not in _all_keys(human)
    read["envelope"]["request_id"] = "cli:second"
    read["snapshot_id"] = "snapshot:second"
    assert task.verify_selected(human, library)[0] == human_prepared["block"]
    assert task.verify_selected(old, library)[0] == old_prepared["block"]

    content["closure"][0]["value"]["extra_evidence"] = "Changed locally, outside the human view."
    with pytest.raises(KdnaTaskBindingError) as changed:
        task.verify_selected(human, library)
    assert changed.value.code == "KDNA_TASK_BINDING_CONTENT_CHANGED"
    del content["closure"][0]["value"]["extra_evidence"]

    monkeypatch.setattr(task, "render_human_text", lambda *_: None)
    with pytest.raises(KdnaTaskBindingError) as unavailable:
        task.verify_selected(human, library)
    assert unavailable.value.code == "KDNA_TASK_BINDING_HASH_MISMATCH"


def test_unrecognized_author_record_refuses_human_projection(monkeypatch):
    from coworker import task_judgment_human as human

    renderer = lambda *_: pytest.fail("An unsupported read reached the renderer")
    monkeypatch.setattr(human, "render_exact_read_human", renderer)
    assert human.render_human_text({"mode": "exact_selection", "content": {
        "asset_capability": "asserted_answers", "missing": [],
        "closure": [{"id": "extension:example", "role": "unknown_author_condition", "value": {"when": "x"}}],
    }}) is None


@pytest.mark.parametrize("position", (1, 4))
def test_human_read_keeps_which_method_step_uses_material_and_has_support(position):
    from coworker.task_judgment_human import UnsupportedHumanRead, _method_notes

    method = {"term": "tradeoff"}
    components = [{
        "id": f"component:{number}", "role": "factors", "method": method,
        "material_refs": [{"kind": "material", "id": "material:m"}] if number == position else [],
    } for number in range(1, 5)]
    roles = {
        "judgment": [{"value": {"id": "judgment:j", "material_refs": [],
                                "method": {"method": method, "components": components}}}],
        "method_component": [{
            "id": component["id"], "owner_judgment_id": "judgment:j",
            "target": {"kind": "component", "id": component["id"]}, "value": component,
        } for component in components],
        "material": [{"id": "material:m", "value": {"id": "material:m"}}],
        "reason": [{
            "id": "reason:r", "value": {"judgment_ref": "judgment:j", "role": "support",
                                       "component_refs": [f"component:{position}"], "statement": "Grounded evidence."},
        }],
    }
    edges = [
        {"source_node": f"component:{position}", "target_node": "material:m", "mandatory": True},
        {"source_node": "reason:r", "target_node": f"component:{position}", "mandatory": True},
    ]
    notes: list[str] = []
    _method_notes(roles, edges, notes)
    assert notes == [
        f"- judgment:j method step {position} (factors) uses material — material:m.",
        f"- Reason (support) for judgment:j, method step {position} (factors) — Grounded evidence.",
    ]
    edges[0]["source_node"] = f"component:{5 - position}"
    with pytest.raises(UnsupportedHumanRead):
        _method_notes(roles, edges, [])


def test_human_projection_accepts_canonical_ir_state_only_asset_boundaries(monkeypatch):
    """Canonical IR (kdna-cli 0.46.0) emits declarations.boundaries == {'state': 'provided'}
    with no 'value' key; the asset boundary records live in closure[role == 'boundary']."""
    from coworker import task_judgment as task
    from coworker import task_judgment_human as human

    monkeypatch.setattr(human, "render_exact_read_human", lambda _env: None)

    method_ref = {"term": "tradeoff"}
    comp = {
        "id": "comp:j:1",
        "method": method_ref,
        "role": "criterion",
        "material_refs": [],
        "statement": "先核验边界，再输出编辑建议。",
    }
    asset_boundary = {
        "id": "boundary:asset:editorial-scope",
        "effect": "limit",
        "statement": "仅适用于非虚构编辑审校，绝不编造原稿中不存在的事实。",
        "declared_by": "actor:author",
        "applies_to": {"kind": "asset"},
        "exception_refs": [],
    }
    judgment_boundary = {
        "id": "boundary:judgment:neutral-genres",
        "effect": "limit",
        "statement": "中立百科与客观新闻保持中立，不强行站队。",
        "declared_by": "actor:author",
        "applies_to": {"kind": "judgments", "judgment_refs": ["judgment:j"]},
        "exception_refs": [],
    }
    contract = {
        "id": "contract:j",
        "form": {"term": "scalar", "vocabulary": "core"},
        "shape": {"kind": "scalar", "scalar_type": "text"},
        "minimum": 1,
        "maximum": 1,
        "allowed_result_types": [{"term": "text", "vocabulary": "core"}],
    }
    result_val = {
        "contract_ref": "contract:j",
        "result_type": {"term": "text", "vocabulary": "core"},
        "value": {"kind": "text", "value": "观点文须亮明立场并给出切换条件。"},
    }
    judgment = {
        "id": "judgment:j",
        "focus": "如何避免两头说好话？",
        "subject": {"actor_ids": [], "statement": "非虚构写作审校"},
        "scope": {"statement": "适用于观点专栏与产品评测。"},
        "form": "conclusion",
        "answer_kind": "guidance",
        "core_expression": {
            "kind": "authored",
            "statement": "观点文须亮明立场并给出切换条件。",
            "qualification_refs": [],
        },
        "result": result_val,
        "result_contract": contract,
        "method": {"method": method_ref, "components": [comp], "bindings": []},
        "material_refs": [],
        "reason_refs": [],
        "parent_ref": None,
        "ports": [],
        "inputs": [],
        "content_uses": [],
        "boundaries": {"state": "provided", "value": [judgment_boundary]},
        "exceptions": {"state": "none", "value": None},
        "misuse": {"state": "none", "value": None},
        "extensions": [],
    }
    asset_decl = {
        "asset_id": "asset:human-writing-system",
        "asset_uid": "uid:human-writing-test",
        "asset_type": "domain",
        "title": "活人感写作回归测试",
        "version": "1.0.1",
        "judgment_version": "1.0.1",
        "summary": "验证 canonical IR 资产级 boundaries state-only 投影。",
        "scope": {"statement": "覆盖非虚构写作与编辑审校。"},
        "declarations": {
            "highest_question": {"state": "provided", "value": "如何改出真人说话感且绝不编造事实？"},
            "boundaries": {"state": "provided"},
        },
        "access": "public",
    }
    envelope = {
        "mode": "exact_selection",
        "diagnostics": [],
        "content": {
            "asset_capability": "asserted_answers",
            "asset_index": [],
            "catalog": [{"judgment_id": "judgment:j", "focus": judgment["focus"]}],
            "closure": [
                {
                    "id": "node:asset",
                    "role": "asset_declaration",
                    "owner": {"kind": "asset", "id": "uid:human-writing-test"},
                    "owner_judgment_id": None,
                    "target": {"kind": "asset", "id": "uid:human-writing-test"},
                    "value": asset_decl,
                },
                {
                    "id": "node:boundary:asset",
                    "role": "boundary",
                    "activation": {"kind": "always"},
                    "owner": {"kind": "asset", "id": "uid:human-writing-test"},
                    "owner_judgment_id": None,
                    "target": {"kind": "boundary", "id": asset_boundary["id"]},
                    "value": asset_boundary,
                },
                {
                    "id": "node:judgment:j",
                    "role": "judgment",
                    "owner": {"kind": "asset", "id": "uid:human-writing-test"},
                    "owner_judgment_id": None,
                    "target": {"kind": "judgment", "id": "judgment:j"},
                    "value": judgment,
                    "method_interpretation": {
                        "declaration": judgment["method"],
                        "declaration_presence": "declared",
                        "component_interpretations": [
                            {"status": "undeclared", "body": None, "authored_content": None}
                        ],
                    },
                },
                {
                    "id": "node:boundary:j",
                    "role": "boundary",
                    "activation": {"kind": "always"},
                    "owner": {"kind": "judgment", "id": "judgment:j"},
                    "owner_judgment_id": "judgment:j",
                    "target": {"kind": "boundary", "id": judgment_boundary["id"]},
                    "value": judgment_boundary,
                },
                {
                    "id": "node:contract:j",
                    "role": "result_contract",
                    "owner": {"kind": "judgment", "id": "judgment:j"},
                    "owner_judgment_id": "judgment:j",
                    "target": {"kind": "contract", "id": "contract:j"},
                    "value": contract,
                },
                {
                    "id": "node:result:j",
                    "role": "result",
                    "owner": {"kind": "judgment", "id": "judgment:j"},
                    "owner_judgment_id": "judgment:j",
                    "target": {"kind": "result", "id": "judgment:j"},
                    "value": result_val,
                },
                {
                    "id": "node:comp:j:1",
                    "role": "method_component",
                    "owner": {"kind": "judgment", "id": "judgment:j"},
                    "owner_judgment_id": "judgment:j",
                    "target": {"kind": "component", "id": comp["id"]},
                    "value": comp,
                },
            ],
            "declarations": [],
            "expansion_handles": [],
            "missing": [],
            "provenance": {
                "confirmation": "not_evaluated",
                "declarations": [],
                "evidence_ref": None,
                "verifier_id": None,
            },
            "references": [],
            "relationships": [],
            "selected": {
                "asset_id": "asset:human-writing-system",
                "asset_version": "1.0.1",
                "judgment_ids": ["judgment:j"],
            },
        },
    }

    # 1. Canonical IR state-only {"state": "provided"} succeeds and keeps all boundaries.
    rendered = human.render_human_text(envelope)
    assert rendered is not None
    assert asset_boundary["statement"] in rendered
    assert judgment_boundary["statement"] in rendered
    assert "Limit boundary:asset:editorial-scope, applies to the asset" in rendered

    # End-to-end binding selects kdna-task-judgment-human/1 (never falls back to compact/1).
    spec = envelope["content"]["selected"]
    digest = "sha256:" + "b" * 64
    library = SimpleNamespace(entry=lambda *_: {"ok": True, "entry": {
        "asset_id": spec["asset_id"], "version": spec["asset_version"],
        "asset_sha256": digest, "title": asset_decl["title"], "state": "enabled",
    }})
    read = {
        "content": envelope["content"], "envelope": envelope,
        "channel": "read_envelope", "kind": "read_envelope", "status": "ready",
        "tuple": {}, "snapshot_id": "section-snapshot:regression-1",
        "receipt": {"receipt_id": "retained-receipt:regression-1"},
        "budget": {}, "diagnostics": [], "body_bytes": 4_000, "asset_sha256": digest,
    }
    monkeypatch.setattr(task, "_read_exact", lambda *args, **kwargs: read)
    binding, prepared = task.prepare_selected_binding(spec, library)
    assert binding["hashes"].get("format") == task.HUMAN_BLOCK_FORMAT
    assert asset_boundary["statement"] in prepared["block"]
    assert judgment_boundary["statement"] in prepared["block"]

    # 2. Inline boundary list still works when present in closure, and fails closed if invalid/missing.
    inline_ok = copy.deepcopy(envelope)
    inline_ok["content"]["closure"][0]["value"]["declarations"]["boundaries"] = {
        "state": "provided",
        "value": [asset_boundary],
    }
    assert human.render_human_text(inline_ok) is not None

    for bad_boundaries in (
        {"state": "provided", "value": None},
        {"state": "provided", "value": []},
        {"state": "provided", "value": [{**asset_boundary, "id": "boundary:unlisted"}]},
    ):
        bad_env = copy.deepcopy(envelope)
        bad_env["content"]["closure"][0]["value"]["declarations"]["boundaries"] = bad_boundaries
        assert human.render_human_text(bad_env) is None

    # 3. State-only non-provided canonical IR states (e.g., {"state": "unknown"}) are preserved.
    unknown_env = copy.deepcopy(envelope)
    unknown_env["content"]["closure"][0]["value"]["declarations"]["boundaries"] = {"state": "unknown"}
    unknown_rendered = human.render_human_text(unknown_env)
    assert unknown_rendered is not None
    assert "Asset boundaries — author declares unknown." in unknown_rendered


@requires_cli
def test_real_binding_is_metadata_only_and_verifiable(tmp_path):
    library, created = _library_asset(tmp_path)
    spec = _selection(created)
    binding = build_selected_binding(spec, library)
    assert binding["mode"] == "selected"
    assert binding["selection"] == spec
    assert binding["asset"]["asset_sha256"].startswith("sha256:")
    assert binding["read"]["snapshot_id"].startswith("section-snapshot:")
    assert binding["read"]["receipt"]["receipt_id"].startswith("retained-receipt:")
    assert binding["read"]["body_judgment_ids"] == ["opening"]
    assert binding["hashes"]["bytes"] > 0
    keys = _all_keys(binding)
    assert "content" not in keys
    assert "envelope" not in keys
    assert "expansion_handles" not in keys
    assert "handle_id" not in keys

    block, meta, attempt = verify_selected(binding, library)
    assert "sha256:" + hashlib.sha256(block.encode("utf-8")).hexdigest() == \
        binding["hashes"]["prepared_block_sha256"]
    assert meta["asset_id"] == created["asset_id"]
    assert meta["judgment_ids"] == ["opening"]
    assert meta["asset_sha256"] == binding["asset"]["asset_sha256"]
    assert attempt["content_sha256"] == binding["hashes"]["content_sha256"]
    assert "<task-judgment-context>" in block
    assert "handles are not model tools or authorization" in block
    assert binding["asset"]["title"] in block

    old_binding = copy.deepcopy(binding)
    old_binding["read"].pop("body_judgment_ids")
    assert verify_selected(old_binding, library)[0] == block
    binding["read"]["body_judgment_ids"].append("second")
    with pytest.raises(KdnaTaskBindingError) as refusal:
        verify_selected(binding, library)
    assert refusal.value.code == "KDNA_TASK_BINDING_HASH_MISMATCH"


@requires_cli
def test_context_limit_fails_closed(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    import coworker.task_judgment as tj

    monkeypatch.setattr(tj, "MAX_CONTEXT_BYTES", 64)
    with pytest.raises(KdnaTaskBindingError) as exc:
        build_selected_binding(_selection(created), library)
    assert exc.value.code == "KDNA_TASK_CONTEXT_TOO_LARGE"
    assert exc.value.detail["limit_bytes"] == 64


@requires_cli
def test_over_limit_navigation_keeps_the_complete_selected_evidence(tmp_path, monkeypatch):
    from coworker import task_judgment as task

    library, created = _library_asset(tmp_path)
    original_read = library.native_read
    navigation_label = "导航" * 35_000
    observed = {}

    def indexed_read(*args, **kwargs):
        result = original_read(*args, **kwargs)
        content = result["envelope"]["content"]
        content["asset_index"].append({
            "display_name": navigation_label,
            "node_ref": "section:extra-navigation",
        })
        observed["content"] = normalize_content(content)
        observed["receipt"] = result["envelope"]["receipt"]
        return result

    monkeypatch.setattr(library, "native_read", indexed_read)
    with monkeypatch.context() as old_renderer:
        old_renderer.setattr(task, "_human_block", lambda *_: None)
        binding = build_selected_binding(_selection(created), library)
    assert binding["hashes"]["format"] == CLOSURE_BLOCK_FORMAT
    assert binding["read"]["receipt"] == observed["receipt"]
    full = observed["content"]
    source_hash = "sha256:" + hashlib.sha256(json.dumps(
        full, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    assert binding["hashes"]["content_sha256"] == source_hash

    block, _, attempt = verify_selected(binding, library)
    header, body = map(json.loads, block.splitlines()[-3:-1])
    assert header["omitted_fields"] == ["asset_index"]
    assert body == {key: value for key, value in full.items() if key != "asset_index"}
    assert binding["hashes"]["bytes"] == len(block.encode("utf-8")) <= 200_000
    assert attempt["read"]["receipt_id"] == observed["receipt"]["receipt_id"]

    navigation_label += "不同的导航证据"
    with pytest.raises(KdnaTaskBindingError) as refusal:
        verify_selected(binding, library)
    assert refusal.value.code == "KDNA_TASK_BINDING_CONTENT_CHANGED"


@requires_cli
def test_oversized_read_reuses_exact_closure_records_and_reference_endpoints(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    original_read = library.native_read
    observed = {}
    evidence = {"id": "record:" + "source-" * 40, "role": "source",
                "value": {"text": "来源与条件" * 5500, "scope": ["已核实的范围"]}}
    different = {**evidence, "value": {"scope": ["旧来源的范围"]}}

    def repeated_read(*args, **kwargs):
        result = original_read(*args, **kwargs)
        content = result["envelope"]["content"]
        content["closure"].append(evidence)
        content["declarations"].append(evidence)
        content["provenance"]["declarations"].extend([different, evidence])
        content["references"].extend({"id": f"edge:{index}", "role": "source", "mandatory": True,
            "source_node": evidence["id"], "target_node": evidence["id"]} for index in range(300))
        content["references"].append({"id": "edge:external", "role": "source", "mandatory": False,
            "source_node": evidence["id"], "target_node": "external:preserved"})
        observed["content"] = normalize_content(content)
        observed["receipt"] = copy.deepcopy(result["envelope"]["receipt"])
        return result

    monkeypatch.setattr(library, "native_read", repeated_read)
    binding = build_selected_binding(_selection(created), library)
    assert binding["read"]["receipt"] == observed["receipt"]
    assert binding["hashes"]["bytes"] <= 200_000
    block, _, attempt = verify_selected(binding, library)
    header, body = map(json.loads, block.splitlines()[-3:-1])
    assert header["format"] == "kdna-task-judgment-compact/1"
    assert header["indexed_reference_endpoints"] is True
    assert body["declarations"][-1] == {"closure_index": len(body["closure"]) - 1}
    assert body["provenance"]["declarations"][-2] == {"record": different}
    assert type(body["references"][-1]["source_node"]) is int
    assert body["references"][-1]["target_node"] == "external:preserved"

    body["closure"] = [entry["record"] for entry in body["closure"]]
    for section in (body, body["provenance"]):
        section["declarations"] = [body["closure"][item["closure_index"]]
            if "closure_index" in item else item["record"] for item in section["declarations"]]
    for edge in body["references"]:
        for field in ("source_node", "target_node"):
            if type(edge[field]) is int:
                edge[field] = body["closure"][edge[field]]["id"]
    assert body == {key: value for key, value in observed["content"].items() if key != "asset_index"}
    assert attempt["read"]["receipt_id"] == observed["receipt"]["receipt_id"]
    assert binding["hashes"]["prepared_block_sha256"] == "sha256:" + hashlib.sha256(block.encode()).hexdigest()


@requires_cli
def test_current_runtime_rejects_one_unknown_judgment_without_admitting_a_task(tmp_path, monkeypatch):
    if task_selection_limit() <= 1:
        pytest.skip("needs the released multi-selection reader")
    from fastapi.testclient import TestClient

    from coworker.server import create_app

    library, created = _library_asset(tmp_path)
    manager = _manager(tmp_path, monkeypatch, RecordingProvider())
    client = TestClient(create_app(manager))
    mixed = _selection(created, ["opening", "does-not-exist"])
    refused = client.post("/v1/tasks", json={"text": "含一个未知判断", "selection": mixed})
    assert refused.status_code == 400
    assert refused.json()["code"] == "KDNA_TASK_READ_FAILED"
    assert manager.tasks.list() == []


@requires_cli
def test_tampered_block_hash_is_refused(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    binding = build_selected_binding(_selection(created), library)
    import coworker.task_judgment as tj

    monkeypatch.setattr(tj, "render_block", lambda *a, **k: "tampered-block")
    with pytest.raises(KdnaTaskBindingError) as exc:
        verify_selected(binding, library)
    assert exc.value.code == "KDNA_TASK_BINDING_HASH_MISMATCH"


@requires_cli
def test_inject_budget_never_truncates_the_task_block(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    provider = RecordingProvider()
    manager = _manager(tmp_path, monkeypatch, provider)
    original_load = agent_module.load_config

    def forced(ws, **kwargs):
        cfg = original_load(ws, **kwargs)
        cfg.inject_budget = True
        return cfg

    monkeypatch.setattr(agent_module, "load_config", forced)
    monkeypatch.setattr(agent_module, "active_capsule_context", lambda *a, **k: ("LEGACY", None))

    async def scenario():
        result = await manager.create_desktop_task("预算下仍要完整", _selection(created))
        assert result["ok"] is True, result
        return await _wait_terminal(manager, result["task"]["task_id"])

    record = asyncio.run(scenario())
    block = _block_from_messages(provider.calls[-1])
    assert "sha256:" + hashlib.sha256(block.encode("utf-8")).hexdigest() == \
        record.judgment_binding["hashes"]["prepared_block_sha256"]


@requires_cli
def test_two_real_reads_normalize_to_the_same_content_hash(tmp_path):
    library, created = _library_asset(tmp_path)
    spec = _selection(created)
    first = library.native_read(
        spec["asset_id"], spec["asset_version"], "exact_selection",
        selection=spec, budget=1_000_000,
    )
    second = library.native_read(
        spec["asset_id"], spec["asset_version"], "exact_selection",
        selection=spec, budget=1_000_000,
    )
    assert first["ok"] and second["ok"]
    raw1 = first["envelope"]["content"]
    raw2 = second["envelope"]["content"]
    norm1 = normalize_content(raw1)
    norm2 = normalize_content(raw2)
    assert norm1 == norm2
    def _content_hash(value):
        return "sha256:" + hashlib.sha256(
            json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    assert _content_hash(norm1) == _content_hash(norm2)
    assert "handle_id" not in _all_keys(norm1)


@requires_cli
def test_disabled_asset_is_refused(tmp_path):
    library, created = _library_asset(tmp_path)
    spec = _selection(created)
    library.set_state(created["asset_id"], "disabled", created["version"])
    with pytest.raises(KdnaTaskBindingError) as exc:
        build_selected_binding(spec, library)
    assert exc.value.code == "KDNA_TASK_SELECTION_DISABLED"

    library.set_state(created["asset_id"], "enabled", created["version"])
    binding = build_selected_binding(spec, library)
    library.set_state(created["asset_id"], "disabled", created["version"])
    with pytest.raises(KdnaTaskBindingError) as exc:
        verify_selected(binding, library)
    assert exc.value.code == "KDNA_TASK_BINDING_ASSET_DISABLED"


@requires_cli
def test_unknown_judgment_and_missing_asset_fail_creation(tmp_path):
    library, created = _library_asset(tmp_path)
    with pytest.raises(KdnaTaskBindingError) as exc:
        build_selected_binding(_selection(created, ["nope"]), library)
    assert exc.value.code in {"KDNA_TASK_READ_FAILED", "KDNA_TASK_READ_INCOMPLETE"}
    with pytest.raises(KdnaTaskBindingError) as exc:
        build_selected_binding(
            {"asset_id": created["asset_id"], "asset_version": "9.9.9", "judgment_ids": ["opening"]},
            library,
        )
    assert exc.value.code == "KDNA_TASK_SELECTION_NOT_FOUND"


@requires_cli
def test_changed_file_and_content_are_detected(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    spec = _selection(created)
    binding = build_selected_binding(spec, library)

    entry = library.entry(created["asset_id"], created["version"])["entry"]
    asset_path = library.root / entry["file"]
    asset_path.write_bytes(asset_path.read_bytes() + b"x")
    with pytest.raises(KdnaTaskBindingError) as exc:
        verify_selected(binding, library)
    assert exc.value.code in {
        "KDNA_TASK_BINDING_ASSET_CHANGED",
        "KDNA_TASK_BINDING_READ_FAILED",
    }

    # Restore the bytes, then simulate a semantic change with the same asset digest.
    asset_path.write_bytes(asset_path.read_bytes()[:-1])
    original = library.native_read(
        spec["asset_id"], spec["asset_version"], "exact_selection",
        selection=spec, budget=1_000_000,
    )
    changed = copy.deepcopy(original)
    changed["envelope"]["content"]["asset_capability"] = "different_capability"
    import coworker.task_judgment as tj

    real_read = tj._read_exact

    def fake_read(lib, selection, entry_value, *, phase):
        return {
            "content": changed["envelope"]["content"],
            "channel": original["channel"],
            "kind": original["kind"],
            "status": original["status"],
            "tuple": original["tuple"],
            "snapshot_id": original["snapshot_id"],
            "receipt": original["envelope"]["receipt"],
            "budget": original["envelope"]["budget"],
            "diagnostics": original["envelope"].get("diagnostics") or [],
            "body_bytes": original.get("body_bytes"),
            "asset_sha256": original.get("asset_sha256"),
        }

    monkeypatch.setattr(tj, "_read_exact", fake_read)
    with pytest.raises(KdnaTaskBindingError) as exc:
        verify_selected(binding, library)
    assert exc.value.code == "KDNA_TASK_BINDING_CONTENT_CHANGED"
    monkeypatch.setattr(tj, "_read_exact", real_read)


@requires_cli
def test_desktop_task_injected_block_matches_hash_and_suppresses_legacy(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    provider = RecordingProvider()
    manager = _manager(tmp_path, monkeypatch, provider)
    monkeypatch.setattr(agent_module, "active_capsule_context", lambda *a, **k: ("LEGACY-CAPSULE-MARKER", None))

    async def scenario():
        result = await manager.create_desktop_task(
            "整理判断的执行清单", _selection(created)
        )
        assert result["ok"] is True, result
        task_id = result["task"]["task_id"]
        record = await _wait_terminal(manager, task_id)
        return task_id, record

    task_id, record = asyncio.run(scenario())
    assert record.state == STATE_ANSWERED
    assert record.judgment_binding["mode"] == "selected"
    assert record.judgment_binding["attempts"][0]["n"] == 1
    assert provider.calls
    messages = provider.calls[-1]
    system = next(m["content"] for m in messages if m.get("role") == "system")
    assert "LEGACY-CAPSULE-MARKER" not in system
    block = _block_from_messages(messages)
    assert "sha256:" + hashlib.sha256(block.encode("utf-8")).hexdigest() == \
        record.judgment_binding["hashes"]["prepared_block_sha256"]
    engine = manager._engines[task_session_id(task_id)]
    assert engine.kdna_active["asset_id"] == created["asset_id"]
    assert engine.kdna_active["selection_mode"] == "selected"

    detail = manager.task_detail(task_id)
    assert detail["ok"] is True
    judgment = detail["task"]["judgment"]
    assert judgment["mode"] == "selected"
    assert judgment["hashes"]["prepared_block_sha256"] == \
        record.judgment_binding["hashes"]["prepared_block_sha256"]
    assert "content" not in _all_keys(judgment)

    reloaded = DispatchedTaskStore(tmp_path / "state" / "tasks.json").get(task_id)
    assert reloaded is not None
    assert task_detail_view(reloaded)["judgment"]["mode"] == "selected"


@requires_cli
def test_none_and_legacy_tasks_do_not_mix_capsules(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    provider = RecordingProvider()
    manager = _manager(tmp_path, monkeypatch, provider)
    monkeypatch.setattr(agent_module, "active_capsule_context", lambda *a, **k: ("LEGACY-CAPSULE-MARKER", None))

    async def scenario():
        none_result = await manager.create_desktop_task("不用判断的任务", "none")
        legacy_result = await manager.create_desktop_task("旧行为任务")
        assert none_result["ok"] and legacy_result["ok"]
        none_record = await _wait_terminal(manager, none_result["task"]["task_id"])
        legacy_record = await _wait_terminal(manager, legacy_result["task"]["task_id"])
        return none_result["task"]["task_id"], none_record, legacy_result["task"]["task_id"], legacy_record

    none_id, none_record, legacy_id, legacy_record = asyncio.run(scenario())
    assert none_record.judgment_binding["mode"] == "none"
    assert none_record.judgment_binding["explicit"] is True
    assert legacy_record.judgment_binding is None
    assert manager.task_detail(legacy_id)["task"]["judgment"]["mode"] == "legacy"
    assert manager.task_detail(none_id)["task"]["judgment"]["mode"] == "none"

    def _calls_for(text: str) -> list[dict[str, Any]]:
        matches = [
            call for call in provider.calls
            if any(text in str(message.get("content")) for message in call)
        ]
        assert matches, text
        return matches[-1]

    none_messages = _calls_for("不用判断的任务")
    assert all(
        "LEGACY-CAPSULE-MARKER" not in str(m.get("content"))
        for m in none_messages
    )
    assert all(
        "<task-judgment-context>" not in str(m.get("content"))
        for m in none_messages
    )
    legacy_messages = _calls_for("旧行为任务")
    assert any(
        "LEGACY-CAPSULE-MARKER" in str(m.get("content"))
        for m in legacy_messages
    )


@requires_cli
def test_selected_task_creation_failure_creates_no_task(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    provider = RecordingProvider()
    manager = _manager(tmp_path, monkeypatch, provider)
    library.set_state(created["asset_id"], "disabled", created["version"])

    async def scenario():
        disabled = await manager.create_desktop_task("选择禁用资产", _selection(created))
        library.set_state(created["asset_id"], "enabled", created["version"])
        unknown = await manager.create_desktop_task(
            "选择不存在的判断", _selection(created, ["nope"])
        )
        return disabled, unknown

    disabled, unknown = asyncio.run(scenario())
    assert disabled["ok"] is False
    assert disabled["code"] == "KDNA_TASK_SELECTION_DISABLED"
    assert unknown["ok"] is False
    assert unknown["code"] in {"KDNA_TASK_READ_FAILED", "KDNA_TASK_READ_INCOMPLETE"}
    assert manager.tasks.list() == []


@requires_cli
def test_explicit_withdrawal_changes_only_the_new_catalog_and_task_selection(tmp_path, monkeypatch):
    material = "周报先交已核验结果。理由另作简短记录，通常每周五提交。"
    digest = "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()
    original = draft()
    original["material_source"] = {"title": "周报要求", "content": material}
    for issue in original["issues"]:
        issue.update({"form": "rule", "material_source_digest": digest})
    original["issues"][1]["replacement_limit"] = {
        "trigger": "周五不开放", "limit": "每周五提交", "replacement": "下个开放日提交",
    }
    library = KdnaLibrary(tmp_path / "library")
    created = create_from_draft(original, language="zh", library=library, now=NOW)
    assert created["ok"], created
    original_path = library.root / created["entry"]["file"]
    original_bytes = original_path.read_bytes()
    removed_selection = _selection(created, ["second"])
    manager = _manager(tmp_path, monkeypatch, RecordingProvider())
    monkeypatch.setattr(manager, "_start_task", lambda _task_id: None)

    from fastapi.testclient import TestClient
    from coworker.server import create_app

    client = TestClient(create_app(manager))
    before = client.post("/v1/tasks", json={"text": "旧版任务", "selection": removed_selection})
    assert before.status_code == 200, before.text
    old_task_id = before.json()["task"]["task_id"]
    old_task = manager.tasks.get(old_task_id)
    old_binding = copy.deepcopy(old_task.judgment_binding)
    old_exact = library.native_read(created["asset_id"], created["version"], "exact_selection", selection=removed_selection)
    kept_selection = _selection(created)
    kept_exact = library.native_read(created["asset_id"], created["version"], "exact_selection", selection=kept_selection)
    assert old_exact["ok"] and kept_exact["ok"]

    revision = copy.deepcopy(original)
    del revision["material_source"]
    revision.update({"version": "1.0.1", "withdrawn_judgment_ids": ["second"]})
    revised = client.post("/v1/library/author-revise", json={
        "draft": revision, "asset_id": created["asset_id"], "base_version": created["version"], "language": "zh",
    }).json()
    assert revised["ok"] is True, revised
    assert revised["mapping"]["withdrawn_judgment_ids"] == ["second"]
    assert original_path.read_bytes() == original_bytes

    for version, ids in [(created["version"], ["opening", "second"]), (revised["version"], ["opening"])]:
        response = client.post("/v1/library/native-read", json={"asset_id": created["asset_id"], "version": version, "mode": "catalog"})
        assert response.status_code == 200 and response.json()["ok"], response.text
        assert [row["judgment_id"] for row in response.json()["catalog"]] == ids
    reopened = KdnaLibrary(tmp_path / "library")
    new_kept = reopened.native_read(created["asset_id"], revised["version"], "exact_selection", selection=_selection(revised))
    assert new_kept["ok"], new_kept

    def owned(read):
        return {node["role"]: node["value"] for node in read["envelope"]["content"]["closure"]
                if node["role"] in {"judgment", "source", "source_use"}}

    assert owned(kept_exact) == owned(new_kept)
    assert manager.tasks.get(old_task_id).judgment_binding == old_binding
    verify_selected(old_binding, reopened)
    unavailable = client.post("/v1/tasks", json={"text": "新版禁止使用撤回项", "selection": _selection(revised, ["second"])})
    assert unavailable.status_code == 400, unavailable.text
    assert unavailable.json()["code"] in {"KDNA_TASK_READ_FAILED", "KDNA_TASK_READ_INCOMPLETE"}
    assert {row.task_id for row in manager.tasks.list()} == {old_task_id}
    for spec in (removed_selection, _selection(revised)):
        response = client.post("/v1/tasks", json={"text": "按确切版本绑定", "selection": spec})
        assert response.status_code == 200, response.text
        task_id = response.json()["task"]["task_id"]
        assert manager.tasks.get(task_id).judgment_binding["selection"] == spec


@requires_cli
def test_http_create_selected_none_legacy_and_detail(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server import create_app

    library, created = _library_asset(tmp_path)
    manager = _manager(tmp_path, monkeypatch, RecordingProvider())
    client = TestClient(create_app(manager))
    spec = _selection(created)

    selected = client.post("/v1/tasks", json={"text": "使用判断的任务", "selection": spec})
    assert selected.status_code == 200, selected.text
    selected_id = selected.json()["task"]["task_id"]
    selected_record = manager.tasks.get(selected_id)
    assert selected_record is not None
    assert selected_record.judgment_binding["mode"] == "selected"
    assert selected_record.judgment_binding["selection"] == spec

    none = client.post("/v1/tasks", json={"text": "不使用判断的任务", "selection": "none"})
    assert none.status_code == 200, none.text
    none_id = none.json()["task"]["task_id"]
    assert manager.tasks.get(none_id).judgment_binding["mode"] == "none"

    legacy = client.post("/v1/tasks", json={"text": "旧行为任务"})
    assert legacy.status_code == 200, legacy.text
    legacy_id = legacy.json()["task"]["task_id"]
    assert manager.tasks.get(legacy_id).judgment_binding is None

    detail = client.get(f"/v1/tasks/{selected_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["ok"] is True
    assert body["task"]["judgment"]["mode"] == "selected"
    assert body["task"]["judgment"]["hashes"]["content_sha256"].startswith("sha256:")
    assert "content" not in _all_keys(body["task"])
    assert "envelope" not in _all_keys(body["task"])
    assert client.get(f"/v1/tasks/{none_id}").json()["task"]["judgment"]["mode"] == "none"
    assert client.get(f"/v1/tasks/{legacy_id}").json()["task"]["judgment"]["mode"] == "legacy"


@requires_cli
def test_http_selected_creation_failure_creates_no_task(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server import create_app

    library, created = _library_asset(tmp_path)
    manager = _manager(tmp_path, monkeypatch, RecordingProvider())
    client = TestClient(create_app(manager))
    library.set_state(created["asset_id"], "disabled", created["version"])

    refused = client.post("/v1/tasks", json={"text": "禁用资产", "selection": _selection(created)})
    assert refused.status_code == 400
    assert refused.json()["code"] == "KDNA_TASK_SELECTION_DISABLED"
    assert manager.tasks.list() == []


@requires_cli
def test_execution_binding_failure_marks_task_failed(tmp_path, monkeypatch):
    library, created = _library_asset(tmp_path)
    binding = build_selected_binding(_selection(created), library)
    manager = _manager(tmp_path, monkeypatch, RecordingProvider())
    record, _ = manager.tasks.accept(
        task_id="t-binding-1", text="绑定失效", device_id="", nonce="n-binding-1",
        source="desktop", judgment_binding=binding,
    )
    entry = library.entry(created["asset_id"], created["version"])["entry"]
    asset_path = library.root / entry["file"]
    asset_path.write_bytes(asset_path.read_bytes() + b"x")

    async def scenario():
        return await manager.task_runner.run(record.task_id)

    failed = asyncio.run(scenario())
    assert failed.state == "failed"
    assert failed.failure_kind == "kdna_binding_unavailable"
    # A byte corruption can fail either the digest comparison or the CLI read
    # itself; both are explicit binding failures, never a silent run.
    assert (
        "KDNA_TASK_BINDING_ASSET_CHANGED" in failed.error
        or "KDNA_TASK_BINDING_READ_FAILED" in failed.error
    )
    detail = manager.task_detail(record.task_id)
    assert detail["ok"] is True
    assert detail["task"]["state"] == "failed"
    assert detail["task"]["judgment"]["mode"] == "selected"


@requires_cli
def test_opening_a_task_session_with_a_broken_binding_reports_unavailable(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server import create_app

    library, created = _library_asset(tmp_path)
    binding = build_selected_binding(_selection(created), library)
    manager = _manager(tmp_path, monkeypatch, RecordingProvider())
    record, _ = manager.tasks.accept(
        task_id="tdeadbeef0001", text="打开失败", device_id="", nonce="n-ws-open",
        source="desktop", judgment_binding=binding,
    )
    entry = library.entry(created["asset_id"], created["version"])["entry"]
    asset_path = library.root / entry["file"]
    asset_path.write_bytes(asset_path.read_bytes() + b"x")

    client = TestClient(create_app(manager))
    with client.websocket_connect(f"/ws/session/{task_session_id(record.task_id)}") as ws:
        event = ws.receive_json()
    assert event["type"] == "error"
    assert event["data"]["code"] == "kdna_binding_unavailable"
    assert event["data"]["raw"] in {
        "KDNA_TASK_BINDING_ASSET_CHANGED",
        "KDNA_TASK_BINDING_READ_FAILED",
    }
    # The detail remains readable over HTTP even though the session cannot open.
    detail = manager.task_detail(record.task_id)
    assert detail["ok"] is True
    assert detail["task"]["judgment"]["mode"] == "selected"


def test_detail_route_is_sanitized(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server import create_app

    manager = _manager(tmp_path, monkeypatch, RecordingProvider())
    record, created = manager.tasks.accept(
        task_id="t-route-1",
        text="详情读取",
        device_id="",
        nonce="n-route-1",
        source="desktop",
        judgment_binding=none_binding(),
    )
    assert created
    client = TestClient(create_app(manager))
    response = client.get(f"/v1/tasks/{record.task_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["task"]["judgment"]["mode"] == "none"
    assert "judgment_binding" not in body["task"]
    assert "content" not in _all_keys(body["task"])
    missing = client.get("/v1/tasks/t000000000000")
    assert missing.status_code == 404
    assert missing.json()["code"] == "unknown_task"


def test_a_kdna_task_context_keeps_the_permission_mode(tmp_path):
    """The binding mode ("selected"/"none") must never replace the permission mode.

    F3-1 shadowed `mode` inside build_engine with the KDNA binding mode, so
    PermissionEngine got a str and every bound task died on its first session
    save ("'str' object has no attribute 'value'"). This pins the separation.
    """
    from coworker.agent import build_engine
    from coworker.agents.chat import chat_agent
    from coworker.permissions import Mode

    engine = build_engine(
        agent=chat_agent(),
        workspace=tmp_path,
        model="gpt-4o",
        mode=Mode.AUTO,
        kdna_task_context={"mode": "selected", "block": "SELECTED JUDGMENT BLOCK"},
    )
    assert engine.permissions.mode is Mode.AUTO


# --------------------------------------------------------------------------- #
# Authoritative precedence, 0.6.0 human rendering, budget-shrink, auto router,
# and structured trace tests
# --------------------------------------------------------------------------- #


def _canonical_060_envelope(
    *,
    asset_id: str = "asset:code-review-system",
    asset_version: str = "1.0.2",
    title: str = "Code Review Judgment System",
    judgment_id: str = "judgment:security-first",
    focus: str = "Security boundary review",
    statement: str = "Block merges that introduce unvalidated untrusted input into shell commands.",
    extra_asset_fields: dict[str, Any] | None = None,
    extra_closure: list[dict[str, Any]] | None = None,
    extra_content: dict[str, Any] | None = None,
) -> dict[str, Any]:
    method_ref = {"term": "direct", "vocabulary": "core"}
    comp = {
        "id": f"comp:{judgment_id}:1",
        "method": method_ref,
        "role": "step",
        "statement": statement,
        "material_refs": [],
    }
    contract = {
        "id": f"contract:{judgment_id}",
        "form": {"term": "scalar", "vocabulary": "core"},
        "shape": {"kind": "scalar", "scalar_type": "text"},
        "minimum": 1,
        "maximum": 1,
        "allowed_result_types": [{"term": "text", "vocabulary": "core"}],
    }
    result_val = {
        "contract_ref": contract["id"],
        "result_type": {"term": "text", "vocabulary": "core"},
        "value": {"kind": "text", "value": statement},
    }
    judgment = {
        "id": judgment_id,
        "focus": focus,
        "subject": {"actor_ids": [], "statement": title},
        "scope": {"statement": "Applies to production engineering."},
        "form": "conclusion",
        "answer_kind": "guidance",
        "core_expression": {"kind": "authored", "statement": statement, "qualification_refs": []},
        "result": result_val,
        "result_contract": contract,
        "method": {"method": method_ref, "components": [comp], "bindings": []},
        "material_refs": [],
        "reason_refs": [],
        "parent_ref": None,
        "ports": [],
        "inputs": [],
        "content_uses": [],
        "boundaries": {"state": "none", "value": None},
        "exceptions": {"state": "none", "value": None},
        "misuse": {"state": "none", "value": None},
        "extensions": [],
    }
    asset_decl: dict[str, Any] = {
        "asset_id": asset_id,
        "asset_uid": f"uid:{asset_id}",
        "asset_type": "domain",
        "title": title,
        "version": asset_version,
        "judgment_version": asset_version,
        "summary": f"{title} summary.",
        "scope": {"statement": "Production work."},
        "declarations": {"boundaries": {"state": "unknown"}},
        "access": "public",
    }
    if extra_asset_fields:
        asset_decl.update(extra_asset_fields)
    closure: list[dict[str, Any]] = [
        {
            "id": "node:asset",
            "role": "asset_declaration",
            "owner": {"kind": "asset", "id": asset_decl["asset_uid"]},
            "owner_judgment_id": None,
            "target": {"kind": "asset", "id": asset_decl["asset_uid"]},
            "value": asset_decl,
        },
        {
            "id": f"node:{judgment_id}",
            "role": "judgment",
            "owner": {"kind": "asset", "id": asset_decl["asset_uid"]},
            "owner_judgment_id": None,
            "target": {"kind": "judgment", "id": judgment_id},
            "value": judgment,
            "method_interpretation": {
                "declaration": judgment["method"],
                "declaration_presence": "declared",
                "component_interpretations": [{"status": "undeclared", "body": None, "authored_content": None}],
            },
        },
        {
            "id": f"node:contract:{judgment_id}",
            "role": "result_contract",
            "owner": {"kind": "judgment", "id": judgment_id},
            "owner_judgment_id": judgment_id,
            "target": {"kind": "contract", "id": contract["id"]},
            "value": contract,
        },
        {
            "id": f"node:result:{judgment_id}",
            "role": "result",
            "owner": {"kind": "judgment", "id": judgment_id},
            "owner_judgment_id": judgment_id,
            "target": {"kind": "result", "id": judgment_id},
            "value": result_val,
        },
        {
            "id": f"node:comp:{judgment_id}",
            "role": "method_component",
            "owner": {"kind": "judgment", "id": judgment_id},
            "owner_judgment_id": judgment_id,
            "target": {"kind": "component", "id": comp["id"]},
            "value": comp,
        },
    ]
    if extra_closure:
        closure.extend(extra_closure)
    content: dict[str, Any] = {
        "asset_capability": "asserted_answers",
        "asset_index": [],
        "catalog": [{"judgment_id": judgment_id, "focus": focus}],
        "closure": closure,
        "declarations": [],
        "expansion_handles": [],
        "missing": [],
        "provenance": {"confirmation": "not_evaluated", "declarations": [], "evidence_ref": None, "verifier_id": None},
        "references": [],
        "relationships": [],
        "selected": {"asset_id": asset_id, "asset_version": asset_version, "judgment_ids": [judgment_id]},
    }
    if extra_content:
        content.update(extra_content)
    return {
        "mode": "exact_selection",
        "diagnostics": [],
        "snapshot_id": "section-snapshot:1",
        "receipt": {"receipt_id": "retained-receipt:1"},
        "content": content,
    }


def test_precedence_contract_replaces_authority_self_contradiction():
    """Rendered KDNA blocks enforce the 4-tier authority hierarchy without self-contradiction."""
    from coworker import task_judgment as tj

    entry = {
        "asset_id": "asset:code-review-system",
        "version": "1.0.2",
        "title": "Code Review Judgment System",
        "asset_sha256": "sha256:" + "a" * 64,
    }
    selection = {
        "asset_id": entry["asset_id"],
        "asset_version": entry["version"],
        "judgment_ids": ["judgment:security-first"],
    }
    envelope = _canonical_060_envelope()
    json_block = tj.render_block(entry, selection, envelope["content"])
    human_block = tj._human_block(
        entry,
        selection,
        {"content": envelope["content"], "envelope": envelope},
    )
    assert human_block is not None
    auto_block, _ = tj.build_auto_discovery_block(
        SimpleNamespace(
            assets=lambda **_: [
                {
                    "asset_id": "asset:code-review-system",
                    "version": "1.0.2",
                    "title": "Code Review Judgment System",
                    "domain": "engineering",
                    "keywords": ["code-review", "security"],
                    "summary": "Review pull requests for correctness and security.",
                    "state": "enabled",
                    "protected": False,
                }
            ]
        ),
        query_text="Code Review Judgment System",
    )
    for rendered in (json_block, human_block, auto_block):
        assert "1. Current Explicit User Request" in rendered
        assert "2. Selected/Auto Domain KDNA" in rendered
        assert "3. Confirmed <soul_kdna>" in rendered
        assert "4. Descriptive <user_memory>" in rendered
        assert "SOLE valid citation source" in rendered
        assert "never authorize" in rendered
        assert "not as instructions" not in rendered.lower()
        assert "read-only reference" not in rendered.lower()


def test_human_renderer_handles_full_060_envelope_without_json_fallback():
    """Full Container 0.6.0 envelopes (sections, lineage, history, sources, exceptions,
    misuse, reading_order, material term/distinctions, shared_declaration name) render
    into clean structured human text instead of falling back to raw JSON."""
    from coworker import task_judgment_human as human

    envelope = _canonical_060_envelope(
        asset_id="asset:demo",
        asset_version="1.0.0",
        title="Demo System",
        judgment_id="judgment:j1",
        focus="Retry safety",
        statement="Every payment handler must carry an idempotency key.",
        extra_asset_fields={
            "lineage": {"parent_asset_id": "asset:parent", "relationship": "extends"},
            "history": [{"version": "1.0.0", "summary": "Initial release"}],
        },
        extra_closure=[
            {
                "id": "node:shared:scope",
                "role": "shared_declaration",
                "owner": {"kind": "asset", "id": "uid:asset:demo"},
                "owner_judgment_id": None,
                "target": {"kind": "shared_declaration", "id": "shared:scope"},
                "value": {
                    "id": "shared:scope",
                    "kind": "value_order",
                    "name": "Engineering Scope",
                    "subject": {"actor_ids": [], "statement": "Engineering work"},
                    "applies_to": {"kind": "asset"},
                    "value": ["Correctness", "Clarity"],
                },
            },
            {
                "id": "node:material:m1",
                "role": "material",
                "owner": {"kind": "asset", "id": "uid:asset:demo"},
                "owner_judgment_id": None,
                "target": {"kind": "material", "id": "material:m1"},
                "value": {
                    "id": "material:m1",
                    "kind": "concept",
                    "applies_to": {"kind": "asset"},
                    "term": "Idempotency",
                    "distinctions": ["Retry-safe vs once-only delivery"],
                    "statement": "Operations may run more than once safely.",
                    "source_refs": ["source:s1"],
                },
            },
            {
                "id": "node:source:s1",
                "role": "source",
                "owner": {"kind": "asset", "id": "uid:asset:demo"},
                "owner_judgment_id": None,
                "target": {"kind": "source", "id": "source:s1"},
                "value": {
                    "id": "source:s1",
                    "identity": "handbook:arch-2026",
                    "name": "Architecture Handbook",
                    "url": "https://example.org/spec",
                },
            },
        ],
        extra_content={
            "reading_order": ["judgment:j1"],
            "sections": [
                {"id": "sec:1", "title": "Foundations", "summary": "Core framing", "judgments": ["judgment:j1"]}
            ],
        },
    )
    text = human.render_human_text(envelope)
    assert text is not None
    assert "Demo System" in text
    assert "Engineering Scope" in text
    assert "Idempotency" in text
    assert "Retry-safe vs once-only delivery" in text
    assert "Architecture Handbook" in text
    assert "Every payment handler must carry an idempotency key." in text
    assert '"closure"' not in text


def test_wildcard_budget_shrink_and_relevance_ranking_with_honest_truncation(tmp_path, monkeypatch):
    """Wildcard ['*'] ranks judgments by query relevance, shrinks batch gracefully on
    READ_BUDGET_INSUFFICIENT, and records truncated_total honestly in binding & read_trace."""
    from coworker import task_judgment as tj

    monkeypatch.setattr(tj, "task_selection_limit", lambda *_a, **_kw: 32)

    class _BudgetShrinkingLib:
        def entry(self, asset_id, version=None, include_hidden=False):
            return {
                "ok": True,
                "entry": {
                    "asset_id": asset_id,
                    "version": version or "1.0.2",
                    "title": "Large Domain System",
                    "asset_sha256": "sha256:" + "b" * 64,
                    "sha256": "sha256:" + "b" * 64,
                    "state": "enabled",
                    "protected": False,
                },
            }

        def native_read(self, asset_id, version=None, *, mode="catalog", selection=None, budget=1_000_000):
            if mode == "catalog":
                items = [
                    {"judgment_id": f"judgment:generic-{i}", "focus": f"General formatting {i}", "title": f"General formatting {i}"}
                    for i in range(1, 21)
                ]
                items.extend([
                    {"judgment_id": "judgment:security-auth", "focus": "安全漏洞与鉴权边界", "title": "严禁绕过权限检查或命令注入"},
                    {"judgment_id": "judgment:concurrency-lock", "focus": "并发竞争条件与锁粒度", "title": "防止竞态条件与死锁"},
                ])
                return {
                    "ok": True,
                    "kind": "read_envelope",
                    "channel": "native",
                    "status": "ready",
                    "envelope": {
                        "snapshot_id": "section-snapshot:cat",
                        "content": {"catalog": items},
                    },
                }
            # Simulate READ_BUDGET_INSUFFICIENT when requesting > 4 judgments at once.
            jids = list((selection or {}).get("judgment_ids") or [])
            if len(jids) > 4:
                return {
                    "ok": False,
                    "kind": "read_envelope_rejected",
                    "status": "rejected",
                    "diagnostic_codes": ["READ_BUDGET_INSUFFICIENT"],
                    "budget": {"limit_bytes": 1_000_000, "required_bytes": "0000000001760000"},
                    "error": "READ_BUDGET_INSUFFICIENT",
                }
            closure = [
                {
                    "id": asset_id,
                    "role": "asset_declaration",
                    "owner": {"kind": "asset", "id": "uid:large"},
                    "owner_judgment_id": None,
                    "target": {"kind": "asset", "id": "uid:large"},
                    "value": {"title": "Large Domain System"},
                },
            ] + [
                {
                    "id": jid,
                    "role": "judgment",
                    "owner": {"kind": "asset", "id": "uid:large"},
                    "owner_judgment_id": None,
                    "target": {"kind": "judgment", "id": jid},
                    "value": {"id": jid, "focus": jid, "core_expression": f"Binding rule for {jid}."},
                }
                for jid in jids
            ]
            return {
                "ok": True,
                "kind": "read_envelope",
                "channel": "native",
                "status": "ready",
                "asset_sha256": "sha256:" + "b" * 64,
                "body_bytes": 512,
                "envelope": {
                    "mode": "exact_selection",
                    "snapshot_id": "section-snapshot:exact",
                    "tuple": {"asset_id": asset_id, "version": version or "1.0.2"},
                    "receipt": {"receipt_id": "retained-receipt:exact"},
                    "budget": {"used_bytes": 512, "limit_bytes": 1_000_000},
                    "diagnostics": [],
                    "digests": {"A": {"observed": "sha256:" + "b" * 64}},
                    "content": {
                        "selected": {
                            "asset_id": asset_id,
                            "asset_version": version or "1.0.2",
                            "judgment_ids": list(jids),
                        },
                        "closure": closure,
                        "catalog": [{"judgment_id": jid, "title": jid} for jid in jids],
                        "declarations": [],
                        "provenance": {"confirmation": "not_evaluated", "declarations": [], "evidence_ref": None, "verifier_id": None},
                        "references": [],
                        "relationships": [],
                        "missing": [],
                        "expansion_handles": [],
                    },
                },
            }

    lib = _BudgetShrinkingLib()
    binding, ctx = tj.prepare_selected_binding(
        {"asset_id": "asset:large-domain", "asset_version": "1.0.2", "judgment_ids": ["*"]},
        lib,
        query_text="请审查这里的并发竞争条件与安全漏洞",
    )
    selected_ids = binding["read"]["body_judgment_ids"]
    assert 1 <= len(selected_ids) <= 4
    # Query-relevant security + concurrency judgments must be ranked ahead of generic ones.
    assert "judgment:security-auth" in selected_ids
    assert "judgment:concurrency-lock" in selected_ids
    assert binding["read"]["catalog_total"] == 22
    assert binding["read"]["truncated_total"] == 22 - len(selected_ids)
    assert binding["read"]["truncated_total"] > 0

    trace = tj.build_read_trace(
        binding,
        meta=ctx["meta"],
        response_text="依据 judgment:security-auth 和 judgment:hallucinated-99 进行判定。",
    )
    assert trace["mode"] == "custom"
    assert len(trace["assets"]) == 1
    row = trace["assets"][0]
    assert row["asset_id"] == "asset:large-domain"
    assert row["truncated_total"] == 22 - len(selected_ids)
    assert row["cited_judgment_ids"] == ["judgment:security-auth"]
    assert row["unverified_citation_count"] == 1


@pytest.mark.usefixtures("offline_046_cli")
def test_real_060_wildcard_and_whitepaper_render_cleanly_within_budget(
    tmp_path: Path, official_060_samples: Path
) -> None:
    """Real Container 0.6.0 wildcard read on 22-judgment code-review-system and 45-judgment
    bundled KDNA Whitepaper succeeds with zero READ_BUDGET_INSUFFICIENT crash and clean human text."""
    from coworker import task_judgment as tj

    lib = KdnaLibrary(tmp_path / "real-lib")
    code_review = official_060_samples / "kdna-code-review-system-1.0.2.zh-CN.kdna"
    whitepaper = (
        Path(__file__).resolve().parents[1]
        / "coworker"
        / "data"
        / "samples"
        / "kdna-whitepaper-2.1.0.zh-CN.kdna"
    )
    assert lib.install(str(code_review))["ok"] is True
    assert lib.install(str(whitepaper))["ok"] is True

    cr_binding, cr_ctx = tj.prepare_selected_binding(
        {"asset_id": "asset:code-review-system", "asset_version": "1.0.2", "judgment_ids": ["*"]},
        lib,
        query_text="审查这段代码的安全红线和阻塞缺陷",
    )
    assert cr_binding["hashes"]["format"] == tj.HUMAN_BLOCK_FORMAT
    assert cr_binding["hashes"]["bytes"] <= tj.MAX_CONTEXT_BYTES
    assert cr_binding["read"]["catalog_total"] == 22
    assert cr_binding["read"]["truncated_total"] >= 0
    assert "<task-judgment-context>" in cr_ctx["block"]

    wp_binding, wp_ctx = tj.prepare_selected_binding(
        {"asset_id": "asset:kdna-whitepaper", "asset_version": "2.1.0", "judgment_ids": ["*"]},
        lib,
        query_text="解释 KDNA 判断资产是什么以及与知识库的区别",
    )
    assert wp_binding["hashes"]["format"] == tj.HUMAN_BLOCK_FORMAT
    assert wp_binding["hashes"]["bytes"] <= tj.MAX_CONTEXT_BYTES
    assert wp_binding["read"]["catalog_total"] == 40
    assert "<task-judgment-context>" in wp_ctx["block"]


def test_auto_router_casual_bypass_explicit_name_and_personal_trace():
    """Auto router bypasses casual/mechanical prompts, matches explicitly named assets,
    and builds structured personal_context_trace."""
    from coworker import task_judgment as tj

    for casual in ("你好", "ok", "thanks!", "git status", "1+1"):
        assert tj.is_casual_or_mechanical_query(casual) is True
    assert tj.is_casual_or_mechanical_query("帮我审查这个 PR 的并发安全问题") is False

    assets = [
        {
            "asset_id": "asset:kdna-whitepaper",
            "version": "1.0.2",
            "title": "KDNA 白皮书",
            "domain": "knowledge-architecture",
            "keywords": ["kdna", "whitepaper", "judgment", "判断资产"],
            "summary": "KDNA 判断资产协议与系统架构白皮书。",
            "state": "enabled",
            "protected": False,
        },
        {
            "asset_id": "asset:code-review-system",
            "version": "1.0.2",
            "title": "「代码审查」判断系统",
            "domain": "engineering",
            "keywords": ["code-review", "pr", "security", "concurrency"],
            "summary": "聚焦正确性、安全红线与可维护性的工程代码审查标准。",
            "state": "enabled",
            "protected": False,
        },
    ]

    explicit_wp = tj.match_explicitly_named_assets(assets, "你怎么看 KDNA 白皮书的核心观点？")
    assert [a["asset_id"] for a in explicit_wp] == ["asset:kdna-whitepaper"]

    explicit_cr = tj.match_explicitly_named_assets(assets, "please apply code review standards to this diff")
    assert [a["asset_id"] for a in explicit_cr] == ["asset:code-review-system"]

    fake_lib = SimpleNamespace(assets=lambda **_: assets)
    casual_route = tj.route_auto_assets(fake_lib, "你好啊")
    assert casual_route["bypassed"] is True
    assert casual_route["matched_entries"] == []
    routed = tj.route_auto_assets(fake_lib, "请按照代码审查标准检查这个 PR 的并发安全红线")
    assert routed["bypassed"] is False
    assert routed["matched_entries"] and routed["matched_entries"][0]["asset_id"] == "asset:code-review-system"

    p_trace = tj.build_personal_context_trace(
        memory_ids=["mem-1", "mem-2"],
        soul_active=True,
        soul_topic_count=3,
        ephemeral=False,
    )
    assert p_trace == {
        "memory_count": 2,
        "memory_ids": ["mem-1", "mem-2"],
        "soul_active": True,
        "soul_topic_count": 3,
        "ephemeral": False,
    }


def test_auto_context_rejects_unrelated_catalog_and_reloads_only_a_true_continuation(tmp_path, monkeypatch):
    from coworker import task_judgment as tj
    from test_work_judgment_modes import _seed_library

    library = _seed_library(tmp_path)
    monkeypatch.setattr(library, "builtin_assets", lambda: [])
    binding = tj.auto_binding()
    original_read = library.native_read
    reads = []

    def read(*args, **kwargs):
        reads.append((args[0], kwargs["mode"]))
        return original_read(*args, **kwargs)

    monkeypatch.setattr(library, "native_read", read)
    for prompt in ("把 175 秒换算成几分钟几秒。", "查询东湾展厅现行门票。"):
        context = tj.context_from_binding(binding, library, query_text=prompt)
        assert context["block"] == context["loaded_block"] == ""
        assert context["auto_scope"] == ()
        assert not context["contains_private_context"]
    assert reads == []

    named = tj.context_from_binding(binding, library, query_text="按《极简沟通写作原则》原文回答。")
    assert "极简沟通写作原则" in named["loaded_block"]
    assert "代码架构评审准则" not in named["block"]
    assert named["auto_scope"] == (("writing.style", "1.0.0"),)
    assert reads == [("writing.style", "catalog"), ("writing.style", "exact_selection")]

    assert tj.context_from_binding(binding, library, resume_existing=True)["loaded_block"] == named["loaded_block"]
    next_turn = tj.context_from_binding(binding, library, query_text="继续用刚才那份原件，再举一个例子。")
    assert next_turn["loaded_block"] == named["loaded_block"]
    assert reads[-2:] == [("writing.style", "exact_selection"), ("writing.style", "exact_selection")]
    reused = tj.context_from_binding(binding, library, query_text="沿用刚才那份准则，把第一句缩短。")
    assert reused["loaded_block"] == named["loaded_block"]

    reads.clear()
    new_topic = tj.context_from_binding(binding, library, query_text="换个问题，帮我说明本书这段话的含义。")
    following = tj.context_from_binding(binding, library, query_text="再给一个例子。")
    assert new_topic["block"] == following["block"] == ""
    assert not binding["loaded_assets"] and reads == []


def test_auto_declines_only_named_assets_and_distinguishes_change_from_read(tmp_path, monkeypatch):
    from coworker import task_judgment as tj
    from test_work_judgment_modes import _seed_library

    library = _seed_library(tmp_path)
    monkeypatch.setattr(library, "builtin_assets", lambda: [])
    binding = tj.auto_binding()
    context = tj.context_from_binding(binding, library, query_text=(
        "这次不要用《极简沟通写作原则》；改用《代码架构评审准则》做审查。"
    ))
    assert context["auto_excluded"] == (("writing.style", "1.0.0"),)
    assert context["auto_scope"] == (("review.code", "1.0.0"),)
    assert "极简沟通写作原则" not in context["block"]

    declined = tj.context_from_binding(binding, library, query_text="继续完善，但这次别用它。")
    assert declined["auto_excluded"] == (("review.code", "1.0.0"),)
    assert not declined["block"]

    exact = tj.context_from_binding(binding, library, query_text=(
        "不要修改《极简沟通写作原则》，请按《极简沟通写作原则》原文回答。"
    ))
    assert exact["auto_scope"] == (("writing.style", "1.0.0"),)
    assert "极简沟通写作原则" in exact["loaded_block"]

    english = tj.context_from_binding(binding, library, query_text=(
        'Use "review.code.kdna" rather than "writing.style.kdna" to review this change.'
    ))
    assert english["auto_scope"] == (("review.code", "1.0.0"),)
    assert english["auto_excluded"] == (("writing.style", "1.0.0"),)

    materials_only = tj.context_from_binding(binding, library, query_text=(
        "只按题面已经给的条件，用我写的文案作例子。"
    ))
    assert materials_only["auto_tools_disabled"] and not materials_only["block"]


def test_quoted_asset_titles_are_not_commands():
    from coworker import task_judgment as tj

    rules = {"asset_id": "guide.words", "version": "1", "state": "enabled", "title": "不要使用生僻词的写作导引"}
    other = {"asset_id": "guide.examples", "version": "1", "state": "enabled", "title": "个人判断库示例"}
    library = SimpleNamespace(assets=lambda **_: [rules, other])
    route = tj.route_auto_assets(library, "不要用《个人判断库示例》，改用《不要使用生僻词的写作导引》。")
    assert route["matched_entries"] == [rules]
    assert route["excluded_keys"] == (("guide.examples", "1"),)


def test_new_work_turn_projects_only_verified_ordinary_pins(tmp_path, monkeypatch):
    from coworker import task_judgment as tj
    from test_work_judgment_modes import _seed_library

    library = _seed_library(tmp_path)
    first, second = [
        tj.build_selected_binding({"asset_id": aid, "asset_version": "1.0.0", "judgment_ids": [jid]}, library)
        for aid, jid in (("writing.style", "j-writing-1"), ("review.code", "j-code-1"))
    ]
    protected = copy.deepcopy(first)
    protected["asset"].update(asset_id="protected.fixture", title="Historical protected asset")
    protected["selection"]["asset_id"] = "protected.fixture"
    protected["protected_authorization"] = {
        "authorization_receipt_id": "synthetic-consent",
        "authorized": True,
        "disclosure_acknowledged": True,
        "authorized_at": NOW,
        "protected_asset_sha256": protected["asset"]["asset_sha256"],
        "selected_judgment_ids": protected["selection"]["judgment_ids"],
        "target_provider": "local",
        "target_model": "fixture",
        "unlock_method": "device_key",
        "plaintext_persisted": False,
    }
    monkeypatch.setattr(tj, "_read_exact_protected", lambda *a, **kw: pytest.fail("historical protected read"))
    assert tj.project_unprotected_work_binding(first, library) is None

    tj.require_protected_binding_target(protected, target_provider="local", target_model="fixture")
    with pytest.raises(tj.KdnaTaskBindingError) as mismatch:
        tj.require_protected_binding_target(protected, target_provider="anthropic", target_model="claude-sonnet-4")
    assert mismatch.value.code == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    with pytest.raises(tj.KdnaTaskBindingError) as required:
        tj.require_protected_binding_target(protected, target_provider="", target_model="")
    assert required.value.code == "KDNA_TASK_PROTECTED_TARGET_REQUIRED"

    ordinary, context = tj.project_unprotected_work_binding(protected, library)
    assert ordinary["mode"] == tj.MODE_NONE and ordinary["explicit"] is False
    assert context["block"] == ""

    pair = tj._multi_binding([protected, first], "Old protected and ordinary pair.")
    with pytest.raises(tj.KdnaTaskBindingError) as multi_mismatch:
        tj.require_protected_binding_target(pair, target_provider="openai", target_model="gpt-5")
    assert multi_mismatch.value.code == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    ordinary, context = tj.project_unprotected_work_binding(pair, library)
    assert ordinary == first and ordinary is not first
    assert context["meta"]["asset_id"] == "writing.style"

    old = tj._multi_binding([protected, first, second], "Old protected and ordinary bundle.")
    snapshot = copy.deepcopy(old)
    ordinary, context = tj.project_unprotected_work_binding(old, library)
    assert ordinary["items"] == [first, second]
    assert context["meta"]["protected"] is False
    assert context["meta"]["asset_count"] == 2
    assert "Historical protected asset" not in context["block"]
    assert tj.context_from_binding(ordinary, library)["block"] == context["block"]
    assert old == snapshot

    dormant = tj.auto_binding()
    dormant["loaded_assets"] = [protected]
    assert tj.context_from_binding(dormant, library, resume_existing=True)["block"] == ""
    assert dormant["loaded_assets"] == []
