"""Tests for F6 feedback-to-judgment loop (K14), bidirectional attribution, persistent Domains, and routes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.kdna_domains_store import DOMAINS_FILENAME, KdnaDomainsStore
from coworker.kdna_feedback_loop import (
    ATTRIBUTION_AUTHORIZED_ONLY,
    ATTRIBUTION_EFFECTIVE,
    MODE_CREATE_NEW,
    MODE_REVISE_EXISTING,
    STATUS_CONFIRMED,
    STATUS_DISCARDED,
    STATUS_DRAFT_PROPOSAL,
    confirm_judgment_proposal,
    discard_judgment_proposal,
    get_judgment_proposal,
    list_judgment_proposals,
    list_tasks_using_asset,
    propose_judgment_from_feedback,
)
from coworker.server.kdna_feedback_routes import register_kdna_feedback_routes
from coworker.tools.kdna_library import KdnaLibrary


def _seed_library(tmp_path: Path) -> tuple[KdnaLibrary, Path]:
    lib = KdnaLibrary(tmp_path / "library")
    lib.assets_dir.mkdir(parents=True, exist_ok=True)
    raw_bytes = b"synthetic-kdna-1.0.0-immutable-bytes"
    digest = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
    asset_file = lib.assets_dir / "asset.work.report@1.0.0.kdna"
    asset_file.write_bytes(raw_bytes)
    lib.index_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "updated_at": "2026-11-30T00:00:00Z",
                "assets": [
                    {
                        "asset_id": "asset:work:report",
                        "version": "1.0.0",
                        "title": "周报写作判断",
                        "summary": "周报结构与优先顺序",
                        "state": "enabled",
                        "file": "assets/asset.work.report@1.0.0.kdna",
                        "asset_sha256": digest,
                        "read_status": "ready",
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return lib, asset_file


def _seed_tasks(state_dir: Path) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    digest_a = "sha256:" + "a" * 64
    digest_b = "sha256:" + "b" * 64
    digest_c = "sha256:" + "c" * 64
    tasks = [
        # 1. Effectively executed with exact_selection ready read on 1.0.0
        {
            "task_id": "t000000000001",
            "text": "整理本周项目进展周报",
            "source": "desktop",
            "state": "answered",
            "created_at": "2026-11-29T08:00:00Z",
            "started_at": "2026-11-29T08:00:02Z",
            "finished_at": "2026-11-29T08:00:15Z",
            "result_text": "已按先结果后背景的规则生成周报。",
            "attempts": 1,
            "judgment_binding": {
                "schema": 1,
                "mode": "selected",
                "explicit": True,
                "created_at": "2026-11-29T08:00:00Z",
                "selection": {
                    "asset_id": "asset:work:report",
                    "asset_version": "1.0.0",
                    "judgment_ids": ["j:opening"],
                },
                "asset": {
                    "asset_id": "asset:work:report",
                    "version": "1.0.0",
                    "title": "周报写作判断",
                    "state": "enabled",
                    "asset_sha256": digest_a,
                },
                "read": {
                    "channel": "read_envelope",
                    "kind": "read_envelope",
                    "status": "ready",
                    "tuple": {},
                    "snapshot_id": "section-snapshot:1",
                    "receipt": {"receipt_id": "retained-receipt:1"},
                    "budget": {},
                    "diagnostics": [],
                    "body_bytes": 4096,
                    "asset_sha256": digest_a,
                    "body_judgment_ids": ["j:opening"],
                },
                "hashes": {
                    "content_sha256": digest_b,
                    "prepared_block_sha256": digest_c,
                    "bytes": 2400,
                    "format": "kdna-task-judgment-human/1",
                },
                "attempts": [
                    {
                        "n": 1,
                        "at": "2026-11-29T08:00:03Z",
                        "session_id": "__task__t000000000001",
                        "mode": "selected",
                        "content_sha256": digest_b,
                        "prepared_block_sha256": digest_c,
                        "bytes": 2400,
                        "read": {
                            "channel": "read_envelope",
                            "status": "ready",
                            "snapshot_id": "section-snapshot:1",
                            "receipt_id": "retained-receipt:1",
                        },
                    }
                ],
            },
        },
        # 2. Authorized/selected at creation, cancelled before execution (attempts=[]) -> authorized_only
        {
            "task_id": "t000000000002",
            "text": "草拟月度总结框架",
            "source": "desktop",
            "state": "cancelled",
            "created_at": "2026-11-29T09:00:00Z",
            "attempts": 0,
            "judgment_binding": {
                "schema": 1,
                "mode": "selected",
                "explicit": True,
                "created_at": "2026-11-29T09:00:00Z",
                "selection": {
                    "asset_id": "asset:work:report",
                    "asset_version": "1.0.0",
                    "judgment_ids": ["j:opening"],
                },
                "asset": {
                    "asset_id": "asset:work:report",
                    "version": "1.0.0",
                    "title": "周报写作判断",
                    "state": "enabled",
                    "asset_sha256": digest_a,
                },
                "read": {
                    "channel": "read_envelope",
                    "kind": "read_envelope",
                    "status": "ready",
                    "tuple": {},
                    "snapshot_id": "section-snapshot:2",
                    "receipt": {"receipt_id": "retained-receipt:2"},
                    "budget": {},
                    "diagnostics": [],
                    "body_bytes": 4096,
                    "asset_sha256": digest_a,
                },
                "hashes": {
                    "content_sha256": digest_b,
                    "prepared_block_sha256": digest_c,
                    "bytes": 2400,
                },
                "attempts": [],
            },
        },
        # 3. Effectively executed on 1.0.1
        {
            "task_id": "t000000000003",
            "text": "复核发布周报",
            "source": "desktop",
            "state": "answered",
            "created_at": "2026-11-30T00:10:00Z",
            "finished_at": "2026-11-30T00:11:00Z",
            "result_text": "使用 1.0.1 版本生成完成。",
            "attempts": 1,
            "judgment_binding": {
                "schema": 1,
                "mode": "selected",
                "explicit": True,
                "created_at": "2026-11-30T00:10:00Z",
                "selection": {
                    "asset_id": "asset:work:report",
                    "asset_version": "1.0.1",
                    "judgment_ids": ["j:opening"],
                },
                "asset": {
                    "asset_id": "asset:work:report",
                    "version": "1.0.1",
                    "title": "周报写作判断",
                    "state": "enabled",
                    "asset_sha256": digest_a,
                },
                "read": {
                    "channel": "read_envelope",
                    "kind": "read_envelope",
                    "status": "ready",
                    "tuple": {},
                    "snapshot_id": "section-snapshot:3",
                    "receipt": {"receipt_id": "retained-receipt:3"},
                    "budget": {},
                    "diagnostics": [],
                    "body_bytes": 4096,
                    "asset_sha256": digest_a,
                },
                "hashes": {
                    "content_sha256": digest_b,
                    "prepared_block_sha256": digest_c,
                    "bytes": 2400,
                },
                "attempts": [
                    {
                        "n": 1,
                        "at": "2026-11-30T00:10:05Z",
                        "session_id": "__task__t000000000003",
                        "mode": "selected",
                        "content_sha256": digest_b,
                        "prepared_block_sha256": digest_c,
                        "bytes": 2400,
                        "read": {
                            "channel": "read_envelope",
                            "status": "ready",
                            "snapshot_id": "section-snapshot:3",
                            "receipt_id": "retained-receipt:3",
                        },
                    }
                ],
            },
        },
        # 4. Private assistant task must never appear in ordinary asset attribution
        {
            "task_id": "t000000000004",
            "text": "私密助手任务",
            "state": "answered",
            "assistant_binding": {"assistant_id": "sa-1"},
            "judgment_binding": {
                "schema": 1,
                "mode": "selected",
                "selection": {
                    "asset_id": "asset:work:report",
                    "asset_version": "1.0.0",
                    "judgment_ids": ["j:opening"],
                },
                "attempts": [],
            },
        },
    ]
    (state_dir / "tasks.json").write_text(json.dumps({"tasks": tasks}, ensure_ascii=False, indent=2), encoding="utf-8")


def test_k14_propose_never_writes_kdna_and_confirm_requires_explicit_user_flag(tmp_path: Path):
    state_dir = tmp_path / "state"
    lib, original_file = _seed_library(tmp_path)
    original_bytes = original_file.read_bytes()
    library_before = list(lib.assets(include_disabled=True))

    proposed = propose_judgment_from_feedback(
        state_dir,
        task_id="t000000000001",
        turn_id="turn-3",
        feedback_text="不要再先写背景，以后周报必须先写可核验结果，除非发生未定性故障。",
        asset_id="asset:work:report",
        asset_version="1.0.0",
        judgment_id="j:opening",
        library=lib,
        existing_judgment={
            "id": "j:opening",
            "title": "周报写作判断",
            "question": "周报开头先写什么？",
            "judgment": "总是先写背景再写进展。",
            "conditions": "常规项目周报",
            "form": "rule",
            "answer_kind": "guidance",
        },
        now="2026-11-30T01:00:00Z",
    )
    assert proposed["ok"] is True
    proposal = proposed["proposal"]
    assert proposal["status"] == STATUS_DRAFT_PROPOSAL
    assert proposal["mode"] == MODE_REVISE_EXISTING
    assert proposal["k14_requires_user_confirmation"] is True
    assert proposal["persisted_to_kdna"] is False
    assert proposal["target"]["base_version"] == "1.0.0"
    assert proposal["target"]["target_version"] == "1.0.1"
    assert proposal["provenance"]["task_id"] == "t000000000001"
    assert proposal["provenance"]["turn_id"] == "turn-3"
    assert proposal["provenance"]["recorded_at"] == "2026-11-30T01:00:00Z"

    # Conflict + exception warnings detected
    alert_kinds = {item["kind"] for item in proposal["conflicts"]}
    assert "potential_conflict" in alert_kinds
    assert "exception_detected" in alert_kinds

    # Field diff exposes before & after clearly
    judgment_diff = next(item for item in proposal["diff"] if item["field"] == "judgment")
    assert judgment_diff["before"] == "总是先写背景再写进展。"
    assert judgment_diff["changed"] is True

    # Library & original file completely untouched!
    assert lib.assets(include_disabled=True) == library_before
    assert original_file.read_bytes() == original_bytes
    assert list(lib.assets_dir.glob("*.kdna")) == [original_file]

    # K14 gate: refusing confirmed_by_user=False / omitted / truthy string
    for bad_flag in (False, "true", 1, None):
        refused = confirm_judgment_proposal(
            proposal["proposal_id"],
            confirmed_by_user=bad_flag,  # type: ignore[arg-type]
            state_dir=state_dir,
            library=lib,
        )
        assert refused["ok"] is False
        assert refused["code"] == "KDNA_K14_USER_CONFIRMATION_REQUIRED"

    assert get_judgment_proposal(state_dir, proposal["proposal_id"])["status"] == STATUS_DRAFT_PROPOSAL
    assert original_file.read_bytes() == original_bytes


def test_confirm_revision_bumps_version_preserves_old_and_blocks_double_confirm(tmp_path: Path):
    state_dir = tmp_path / "state"
    lib, original_file = _seed_library(tmp_path)
    original_bytes = original_file.read_bytes()

    proposed = propose_judgment_from_feedback(
        state_dir,
        task_id="t000000000001",
        turn_id="turn-5",
        feedback_text="周报必须先写核心结论，因为管理层只有两分钟看第一屏。",
        asset_id="asset:work:report",
        asset_version="1.0.0",
        judgment_id="j:opening",
        library=lib,
        existing_judgment={
            "id": "j:opening",
            "title": "周报写作判断",
            "question": "周报开头先写什么？",
            "judgment": "先写背景说明。",
            "form": "rule",
            "answer_kind": "guidance",
        },
        now="2026-11-30T01:05:00Z",
    )
    pid = proposed["proposal"]["proposal_id"]

    recorded_calls: list[dict[str, Any]] = []

    def fake_revise(draft, *, asset_id, base_version, language, library, note, now):
        recorded_calls.append({
            "draft": draft,
            "asset_id": asset_id,
            "base_version": base_version,
            "language": language,
            "note": note,
            "now": now,
        })
        new_version = draft["version"]
        new_file = library.assets_dir / f"asset.work.report@{new_version}.kdna"
        new_bytes = f"synthetic-revised-{new_version}".encode("utf-8")
        new_file.write_bytes(new_bytes)
        new_digest = "sha256:" + hashlib.sha256(new_bytes).hexdigest()
        entry = {
            "asset_id": asset_id,
            "version": new_version,
            "title": draft["title"],
            "file": f"assets/{new_file.name}",
            "asset_sha256": new_digest,
            "state": "enabled",
        }
        return {"ok": True, "asset_id": asset_id, "base_version": base_version, "version": new_version, "entry": entry}

    confirmed = confirm_judgment_proposal(
        pid,
        confirmed_by_user=True,
        edited_fields={"judgment": "周报首段先写可核验结论，再附关键依据。"},
        state_dir=state_dir,
        library=lib,
        note="经用户确认修订",
        now="2026-11-30T01:06:00Z",
        revise_fn=fake_revise,
    )
    assert confirmed["ok"] is True
    assert confirmed["status"] == STATUS_CONFIRMED
    assert confirmed["base_version"] == "1.0.0"
    assert confirmed["version"] == "1.0.1"
    assert confirmed["asset_id"] == "asset:work:report"
    assert len(recorded_calls) == 1
    assert recorded_calls[0]["draft"]["issues"][0]["judgment"] == "周报首段先写可核验结论，再附关键依据。"
    assert "task:t000000000001" in recorded_calls[0]["note"]
    assert "turn:turn-5" in recorded_calls[0]["note"]

    # Old version file is byte-for-byte untouched and new file exists separately!
    assert original_file.read_bytes() == original_bytes
    assert (lib.assets_dir / "asset.work.report@1.0.1.kdna").is_file()

    # Double confirmation is safely refused
    second = confirm_judgment_proposal(pid, confirmed_by_user=True, state_dir=state_dir, library=lib, revise_fn=fake_revise)
    assert second["ok"] is False
    assert second["code"] == "KDNA_PROPOSAL_ALREADY_FINALIZED"


def test_create_new_proposal_and_discard_flow(tmp_path: Path):
    state_dir = tmp_path / "state"
    lib = KdnaLibrary(tmp_path / "library")

    created_prop = propose_judgment_from_feedback(
        state_dir,
        task_id="t000000000099",
        turn_id="turn-1",
        feedback_text="写对外邮件时保持三段以内，避免堆砌技术细节。",
        library=lib,
        now="2026-11-30T01:10:00Z",
    )
    assert created_prop["ok"] is True
    prop = created_prop["proposal"]
    assert prop["mode"] == MODE_CREATE_NEW
    assert prop["target"]["base_version"] is None
    assert prop["target"]["target_version"] == "1.0.0"

    def fake_create(draft, *, language, library, asset_id, now):
        return {
            "ok": True,
            "asset_id": asset_id,
            "version": draft["version"],
            "entry": {"asset_id": asset_id, "version": draft["version"], "title": draft["title"]},
        }

    confirmed = confirm_judgment_proposal(
        prop["proposal_id"],
        confirmed_by_user=True,
        state_dir=state_dir,
        library=lib,
        create_fn=fake_create,
    )
    assert confirmed["ok"] is True
    assert confirmed["version"] == "1.0.0"

    # Discard a separate draft proposal without touching library
    discardable = propose_judgment_from_feedback(
        state_dir,
        task_id="t000000000099",
        turn_id="turn-2",
        feedback_text="临时要求，不需要沉淀。",
        library=lib,
    )["proposal"]
    discarded = discard_judgment_proposal(state_dir, discardable["proposal_id"])
    assert discarded["ok"] is True
    assert discarded["proposal"]["status"] == STATUS_DISCARDED
    assert len(list_judgment_proposals(state_dir, task_id="t000000000099")) == 2


def test_bidirectional_attribution_distinguishes_effective_vs_authorized_only(tmp_path: Path):
    state_dir = tmp_path / "state"
    _seed_tasks(state_dir)

    all_versions = list_tasks_using_asset(state_dir, "asset:work:report")
    assert all_versions["ok"] is True
    assert all_versions["summary"]["total_tasks"] == 3  # excludes private assistant task
    assert all_versions["summary"]["effective_count"] == 2
    assert all_versions["summary"]["authorized_only_count"] == 1
    assert all_versions["summary"]["versions"] == ["1.0.0", "1.0.1"]

    by_id = {row["task_id"]: row for row in all_versions["tasks"]}
    assert by_id["t000000000001"]["attribution_kind"] == ATTRIBUTION_EFFECTIVE
    assert by_id["t000000000001"]["effective"] is True
    assert by_id["t000000000001"]["rerun_payload"]["selection"] == {
        "asset_id": "asset:work:report",
        "asset_version": "1.0.0",
        "judgment_ids": ["j:opening"],
    }
    assert by_id["t000000000002"]["attribution_kind"] == ATTRIBUTION_AUTHORIZED_ONLY
    assert by_id["t000000000002"]["effective"] is False
    assert "t000000000004" not in by_id

    # Filter to exact version 1.0.0
    only_100 = list_tasks_using_asset(state_dir, "asset:work:report", asset_version="1.0.0")
    assert only_100["summary"]["total_tasks"] == 2
    assert only_100["summary"]["effective_count"] == 1
    assert only_100["summary"]["authorized_only_count"] == 1
    assert [row["task_id"] for row in only_100["effective_tasks"]] == ["t000000000001"]
    assert [row["task_id"] for row in only_100["authorized_only_tasks"]] == ["t000000000002"]


def test_persistent_domains_crud_asset_binding_and_cold_restart(tmp_path: Path):
    state_dir = tmp_path / "state"
    store = KdnaDomainsStore(state_dir)
    assert store.list_domains() == []

    created = store.create_domain({
        "name": "写作",
        "focus": "如何让读者在开头抓住重点？",
        "sources": [{"id": "src-1", "kind": "folder", "name": "写作笔记", "location": "/notes/writing"}],
        "documentIds": ["work-1"],
        "assetIds": ["asset:work:report"],
    })
    assert created["ok"] is True
    domain_id = created["domain"]["id"]
    assert (state_dir / DOMAINS_FILENAME).is_file()

    # NFKC normalized duplicate check
    dup = store.create_domain({"name": " 写作 "})
    assert dup["ok"] is False
    assert dup["code"] == "KDNA_DOMAIN_DUPLICATE"

    # Update + bind additional asset
    updated = store.update_domain(domain_id, {"focus": "如何让开头更有说服力？", "documentIds": ["work-1", "work-2"]})
    assert updated["ok"] is True
    bound = store.bind_assets(domain_id, ["asset:work:email"])
    assert bound["ok"] is True
    assert bound["domain"]["assetIds"] == ["asset:work:report", "asset:work:email"]

    # Cold restart: construct brand new store instance from disk
    reloaded_store = KdnaDomainsStore(state_dir)
    reloaded = reloaded_store.get_domain(domain_id)
    assert reloaded is not None
    assert reloaded["name"] == "写作"
    assert reloaded["focus"] == "如何让开头更有说服力？"
    assert reloaded["documentIds"] == ["work-1", "work-2"]
    assert reloaded["assetIds"] == ["asset:work:report", "asset:work:email"]
    assert reloaded["sources"][0]["location"] == "/notes/writing"

    # Unbind + Delete
    unbound = reloaded_store.unbind_asset(domain_id, "asset:work:report")
    assert unbound["ok"] is True
    assert unbound["domain"]["assetIds"] == ["asset:work:email"]

    deleted = reloaded_store.delete_domain(domain_id)
    assert deleted["ok"] is True
    assert KdnaDomainsStore(state_dir).list_domains() == []


def test_feedback_routes_end_to_end(tmp_path: Path):
    state_dir = tmp_path / "state"
    lib, _ = _seed_library(tmp_path)
    _seed_tasks(state_dir)

    app = FastAPI()
    register_kdna_feedback_routes(
        app,
        library_provider=lambda: lib,
        state_dir_override=state_dir,
    )
    client = TestClient(app)

    # 1. Domains HTTP CRUD
    assert client.get("/v1/kdna/domains").json() == {"ok": True, "domains": []}
    res_create = client.post("/v1/kdna/domains", json={"name": "产品评审", "focus": "聚焦用户核心痛点"})
    assert res_create.status_code == 200
    did = res_create.json()["domain"]["id"]
    assert client.post("/v1/kdna/domains", json={"name": "产品评审"}).status_code == 409
    assert client.post(f"/v1/kdna/domains/{did}/assets", json={"asset_ids": ["asset:work:report"]}).status_code == 200
    assert client.get("/v1/kdna/domains").json()["domains"][0]["assetIds"] == ["asset:work:report"]
    assert client.put(f"/v1/kdna/domains/{did}", json={"name": "产品评审", "focus": "聚焦核心价值"}).status_code == 200
    assert client.delete(f"/v1/kdna/domains/{did}").status_code == 200
    assert client.get("/v1/kdna/domains").json()["domains"] == []

    # 2. Attribution HTTP endpoint
    attr = client.get("/v1/kdna/attribution/asset-tasks", params={"asset_id": "asset:work:report", "asset_version": "1.0.0"})
    assert attr.status_code == 200
    body = attr.json()
    assert body["summary"]["effective_count"] == 1
    assert body["summary"]["authorized_only_count"] == 1

    # 3. Feedback propose & K14 confirm refusal over HTTP
    prop_res = client.post(
        "/v1/kdna/feedback/propose",
        json={
            "task_id": "t000000000001",
            "turn_id": "turn-1",
            "feedback_text": "必须先写核验结论。",
            "asset_id": "asset:work:report",
            "asset_version": "1.0.0",
        },
    )
    assert prop_res.status_code == 200
    pid = prop_res.json()["proposal"]["proposal_id"]
    assert prop_res.json()["proposal"]["status"] == STATUS_DRAFT_PROPOSAL

    confirm_refused = client.post(f"/v1/kdna/feedback/proposals/{pid}/confirm", json={"confirmed_by_user": False})
    assert confirm_refused.status_code == 400
    assert confirm_refused.json()["code"] == "KDNA_K14_USER_CONFIRMATION_REQUIRED"

    assert client.get(f"/v1/kdna/feedback/proposals/{pid}").status_code == 200
    assert client.post(f"/v1/kdna/feedback/proposals/{pid}/discard").status_code == 200
