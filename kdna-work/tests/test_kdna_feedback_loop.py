"""Tests for F6 feedback-to-judgment loop (K14), bidirectional attribution, persistent Domains, and routes."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.kdna_domains_store import DOMAINS_FILENAME, KdnaDomainsStore
from coworker.kdna_feedback_loop import (
    ATTRIBUTION_AUTHORIZED_ONLY,
    ATTRIBUTION_EFFECTIVE,
    KDNA_PROPOSAL_SCHEMA,
    KDNA_PROPOSAL_SOURCE_LABEL,
    MAX_PROPOSAL_DEPTH,
    MODE_CREATE_NEW,
    MODE_REVISE_EXISTING,
    STATUS_CONFIRMED,
    STATUS_DISCARDED,
    STATUS_DRAFT_PROPOSAL,
    _MAX_OUTER_MANIFEST_BYTES,
    _MAX_ZIP_ENTRIES,
    build_kdna_proposal_envelope,
    confirm_judgment_proposal,
    discard_judgment_proposal,
    export_judgment_proposal,
    extract_base_asset_readonly,
    get_judgment_proposal,
    list_judgment_proposals,
    list_tasks_using_asset,
    propose_judgment_from_feedback,
    validate_kdna_proposal_envelope,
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


def _make_protected_container_060(path: Path, *, asset_id: str = "asset:personal:notes", version: str = "1.2.0") -> Path:
    manifest = {
        "format_version": "0.6.0",
        "asset_id": asset_id,
        "asset_uid": "uid:personal-notes-001",
        "version": version,
        "title": "Personal Notes",
        "summary": "Encrypted personal judgment file",
        "protection": {"profile": "password", "locked": True},
        "payload": {"encrypted": True},
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("mimetype", "application/vnd.kdna.asset")
        zf.writestr("kdna.json", json.dumps(manifest, ensure_ascii=False))
        zf.writestr("payload.kdnab", b"opaque-encrypted-bytes")
    return path


def _resolve_kdna_cli_check_cmd() -> list[str] | None:
    repo_root = Path(__file__).resolve().parents[1]
    local_cli = repo_root / "packaging" / "native-runtime" / "node_modules" / "@aikdna" / "kdna-cli" / "src" / "cli.js"
    node_bin = shutil.which("node")
    if local_cli.is_file() and node_bin:
        return [node_bin, str(local_cli)]
    hb_cli = Path("/opt/homebrew/bin/kdna")
    if hb_cli.is_file():
        return [str(hb_cli)]
    return None


def test_personal_protected_and_readonly_assets_refuse_direct_mutation_and_export_proposal(tmp_path: Path):
    state_dir = tmp_path / "state"
    lib = KdnaLibrary(tmp_path / "library")
    lib.assets_dir.mkdir(parents=True, exist_ok=True)
    protected_file = _make_protected_container_060(lib.assets_dir / "personal.kdna")
    os.chmod(protected_file, 0o444)
    before_bytes = protected_file.read_bytes()
    digest = "sha256:" + hashlib.sha256(before_bytes).hexdigest()
    lib.index_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "updated_at": "2027-01-02T00:00:00Z",
                "assets": [
                    {
                        "asset_id": "asset:personal:notes",
                        "asset_uid": "uid:personal-notes-001",
                        "version": "1.2.0",
                        "title": "Personal Notes",
                        "state": "enabled",
                        "protected": True,
                        "file": "assets/personal.kdna",
                        "asset_sha256": digest,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    try:
        prop_res = propose_judgment_from_feedback(
            state_dir,
            task_id="t-personal-1",
            turn_id="turn-1",
            feedback_text="Always verify release checksums before signing off.",
            asset_id="asset:personal:notes",
            asset_version="1.2.0",
            judgment_id="j:release-check",
            library=lib,
            language="en",
            now="2027-01-02T06:00:00Z",
        )
        assert prop_res["ok"] is True
        prop = prop_res["proposal"]
        assert prop["target"]["protected"] is True
        assert prop["target"]["read_only"] is True
        assert prop["target"]["mutation_boundary"] == "proposal_export_only"

        revise_called = False

        def fail_if_called(*_args, **_kwargs):
            nonlocal revise_called
            revise_called = True
            raise AssertionError("revise_fn must NEVER be called for protected/read-only assets")

        confirm_res = confirm_judgment_proposal(
            prop["proposal_id"],
            confirmed_by_user=True,
            state_dir=state_dir,
            library=lib,
            revise_fn=fail_if_called,
        )
        assert confirm_res["ok"] is False
        assert confirm_res["code"] == "KDNA_READ_ONLY_ASSET_PROPOSAL_ONLY"
        assert confirm_res["recommended_action"] == "export_kdna_proposal"
        assert confirm_res["proposal_schema"] == KDNA_PROPOSAL_SCHEMA
        assert revise_called is False
        assert protected_file.read_bytes() == before_bytes
        # Proposal cleanly rolled back to draft_proposal so user can export it.
        assert get_judgment_proposal(state_dir, prop["proposal_id"])["status"] == STATUS_DRAFT_PROPOSAL

        # Export to explicit cloud-neutral directory
        out_dir = tmp_path / "exported-proposals"
        exported = export_judgment_proposal(
            out_dir,
            proposal_id=prop["proposal_id"],
            state_dir=state_dir,
            library=lib,
            now="2027-01-02T06:05:00Z",
        )
        assert exported["ok"] is True, exported
        assert exported["schema"] == KDNA_PROPOSAL_SCHEMA
        assert exported["auto_apply_allowed"] is False
        assert exported["persisted_to_kdna"] is False
        assert exported["mode"] == "0600"

        out_file = Path(exported["file"])
        assert out_file.is_file()
        assert stat.S_IMODE(os.lstat(out_file).st_mode) == 0o600
        raw_text = out_file.read_text(encoding="utf-8")
        assert "confirmation_record" not in raw_text
        doc = json.loads(raw_text)
        assert doc["schema"] == KDNA_PROPOSAL_SCHEMA
        assert doc["auto_apply_allowed"] is False
        assert doc["provenance"]["source_label"] == KDNA_PROPOSAL_SOURCE_LABEL
        assert doc["base_asset"] == {
            "asset_id": "asset:personal:notes",
            "asset_uid": "uid:personal-notes-001",
            "asset_version": "1.2.0",
            "artifact_digest": digest,
        }
        assert protected_file.read_bytes() == before_bytes

        # Validate exported file directly against real CLI `proposal-check`!
        cli_cmd = _resolve_kdna_cli_check_cmd()
        assert cli_cmd is not None, "kdna CLI must be available for live proposal-check validation"
        proc = subprocess.run(
            [*cli_cmd, "proposal-check", str(out_file), "--format", "json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"proposal-check failed: stdout={proc.stdout} stderr={proc.stderr}"
        checked = json.loads(proc.stdout)
        assert checked["status"] == "valid"
        assert checked["schema"] == KDNA_PROPOSAL_SCHEMA
    finally:
        os.chmod(protected_file, 0o644)


def test_export_proposal_strips_bidi_and_unicode_tags_rejects_key_collisions_and_confirmation_record(tmp_path: Path):
    asset_file = _make_protected_container_060(tmp_path / "sample.kdna", asset_id="asset:demo:rules", version="2.0.0")
    out_dir = tmp_path / "out"

    # 1. Strips Unicode Bidi controls (RLO/LRI/RLM/ALM) & Unicode Tags (U+E0000..U+E007F)
    bidi_and_tags = "\u202e\u2066\u200f\u061c\U000E0001\U000E0041\U000E007F"
    exported = export_judgment_proposal(
        out_dir,
        asset_path=asset_file,
        judgment_id=f"j:safe{bidi_and_tags}",
        feedback_text=f"Never skip {bidi_and_tags}verification.",
        summary=f"Tighten {bidi_and_tags}gate",
        rationale=f"Prevent spoofed {bidi_and_tags}output",
        now="2027-01-02T06:10:00Z",
    )
    assert exported["ok"] is True, exported
    raw_written = Path(exported["file"]).read_text(encoding="utf-8")
    for ch in ("\u202e", "\u2066", "\u200f", "\u061c", "\U000E0001", "\U000E0041", "\U000E007F"):
        assert ch not in raw_written
    parsed = json.loads(raw_written)
    assert parsed["summary"] == "Tighten gate"
    assert parsed["rationale"] == "Prevent spoofed output"
    assert parsed["operations"][0]["id"] == "j:safe"
    assert parsed["operations"][0]["changes"]["statement"] == "Never skip verification."

    # 2. Normalized dict-key collision after stripping Bidi/Tag chars fails closed
    collision_bidi = build_kdna_proposal_envelope(
        asset_path=asset_file,
        summary="Collision test",
        operations=[
            {
                "op": "update",
                "id": "j:1",
                "changes": {
                    "statement": "honest value",
                    "statement\u202e": "spoofed value",
                },
            }
        ],
    )
    assert collision_bidi["ok"] is False
    assert collision_bidi["code"] == "KDNA_PROPOSAL_KEY_COLLISION"

    collision_tag = build_kdna_proposal_envelope(
        asset_path=asset_file,
        summary="Tag collision test",
        operations=[
            {
                "op": "update",
                "id": "j:1",
                "changes": {
                    "focus": "honest",
                    "fo\U000E0061cus": "spoofed",
                },
            }
        ],
    )
    assert collision_tag["ok"] is False
    assert collision_tag["code"] == "KDNA_PROPOSAL_KEY_COLLISION"

    # 3. Deep confirmation_record (including >5 depth and Bidi/Tag-obfuscated keys) fails closed
    deep_conf = build_kdna_proposal_envelope(
        asset_path=asset_file,
        summary="Deep confirmation test",
        operations=[
            {
                "op": "update",
                "id": "j:1",
                "changes": {
                    "a": {"b": {"c": {"d": {"e": {"f": [{"confirmation_record": {"approved": True}}]}}}}}
                },
            }
        ],
    )
    assert deep_conf["ok"] is False
    assert deep_conf["code"] == "KDNA_PROPOSAL_CONFIRMATION_RECORD_FORBIDDEN"

    obfuscated_conf = build_kdna_proposal_envelope(
        asset_path=asset_file,
        summary="Obfuscated confirmation test",
        operations=[
            {
                "op": "update",
                "id": "j:1",
                "changes": {"confirmation\U000E0020_record": {"approved": True}},
            }
        ],
    )
    assert obfuscated_conf["ok"] is False
    assert obfuscated_conf["code"] == "KDNA_PROPOSAL_CONFIRMATION_RECORD_FORBIDDEN"


def test_export_proposal_enforces_0600_symlink_refusal_no_overwrite_and_cloud_neutral_out_dir(tmp_path: Path):
    asset_file = _make_protected_container_060(tmp_path / "readonly.kdna")

    # 1. Missing or non-absolute out_dir is rejected (100% cloud-neutral; no default iCloud path)
    missing_dir = export_judgment_proposal("", asset_path=asset_file, feedback_text="Keep checks strict.")
    assert missing_dir["ok"] is False
    assert missing_dir["code"] == "KDNA_PROPOSAL_OUT_DIR_REQUIRED"

    rel_dir = export_judgment_proposal("relative-out", asset_path=asset_file, feedback_text="Keep checks strict.")
    assert rel_dir["ok"] is False
    assert rel_dir["code"] == "KDNA_PROPOSAL_PATH_INVALID"

    # 2. Symlinked output directory, symlinked ancestor, symlinked target file, and symlinked source .kdna are ALL refused
    real_dir = tmp_path / "real-out"
    real_dir.mkdir()
    link_dir = tmp_path / "link-out"
    link_dir.symlink_to(real_dir)

    res_link_dir = export_judgment_proposal(link_dir, asset_path=asset_file, feedback_text="Rule A")
    assert res_link_dir["ok"] is False
    assert res_link_dir["code"] == "KDNA_PROPOSAL_SYMLINK_REFUSED"

    res_link_ancestor = export_judgment_proposal(link_dir / "nested", asset_path=asset_file, feedback_text="Rule A")
    assert res_link_ancestor["ok"] is False
    assert res_link_ancestor["code"] == "KDNA_PROPOSAL_SYMLINK_REFUSED"

    victim = tmp_path / "victim.txt"
    victim.write_text("do-not-overwrite", encoding="utf-8")
    (real_dir / "target.proposal.json").symlink_to(victim)
    res_link_file = export_judgment_proposal(
        real_dir,
        asset_path=asset_file,
        filename="target.proposal.json",
        feedback_text="Rule A",
    )
    assert res_link_file["ok"] is False
    assert res_link_file["code"] == "KDNA_PROPOSAL_SYMLINK_REFUSED"
    assert victim.read_text(encoding="utf-8") == "do-not-overwrite"

    sym_asset = tmp_path / "sym.kdna"
    sym_asset.symlink_to(asset_file)
    res_sym_asset = export_judgment_proposal(real_dir, asset_path=sym_asset, feedback_text="Rule A")
    assert res_sym_asset["ok"] is False
    assert res_sym_asset["code"] == "KDNA_PROPOSAL_SYMLINK_REFUSED"

    # 3. Exclusive write (0o600 even under permissive umask) + refuse overwrite
    prev_umask = os.umask(0o000)
    try:
        first = export_judgment_proposal(
            real_dir,
            asset_path=asset_file,
            filename="unique.proposal.json",
            feedback_text="Rule A",
        )
    finally:
        os.umask(prev_umask)
    assert first["ok"] is True, first
    written = Path(first["file"])
    assert stat.S_IMODE(os.lstat(written).st_mode) == 0o600

    second = export_judgment_proposal(
        real_dir,
        asset_path=asset_file,
        filename="unique.proposal.json",
        feedback_text="Rule B",
    )
    assert second["ok"] is False
    assert second["code"] == "KDNA_PROPOSAL_OUTPUT_EXISTS"

    # 4. Zero hardcoded iCloud path in feedback loop / route modules
    loop_src = Path(__file__).resolve().parents[1] / "coworker" / "kdna_feedback_loop.py"
    route_src = Path(__file__).resolve().parents[1] / "coworker" / "server" / "kdna_feedback_routes.py"
    for src_path in (loop_src, route_src):
        text = src_path.read_text(encoding="utf-8").lower()
        assert "icloud" not in text
        assert "mobile documents" not in text


def test_export_proposal_routes_and_live_whitepaper_kdna_proposal_check(tmp_path: Path):
    sample_wp = Path(__file__).resolve().parents[1] / "coworker" / "data" / "samples" / "kdna-whitepaper-2.2.2.en.kdna"
    assert sample_wp.is_file()
    ro_copy = tmp_path / "whitepaper-readonly.kdna"
    shutil.copy2(sample_wp, ro_copy)
    os.chmod(ro_copy, 0o444)
    before_bytes = ro_copy.read_bytes()

    state_dir = tmp_path / "state"
    lib, _ = _seed_library(tmp_path)
    app = FastAPI()
    register_kdna_feedback_routes(app, library_provider=lambda: lib, state_dir_override=state_dir)
    client = TestClient(app)

    try:
        # 1. Propose against external read-only .kdna file via HTTP
        propose_resp = client.post(
            "/v1/kdna/feedback/propose",
            json={
                "task_id": "t-wp-1",
                "turn_id": "turn-2",
                "feedback_text": "Clarify boundary for automated agent delegation.",
                "asset_path": str(ro_copy),
                "judgment_id": "j:delegation-boundary",
                "language": "en",
            },
        )
        assert propose_resp.status_code == 200, propose_resp.text
        pid = propose_resp.json()["proposal"]["proposal_id"]

        # 2. Confirming a read-only external .kdna refuses with HTTP 409
        confirm_resp = client.post(
            f"/v1/kdna/feedback/proposals/{pid}/confirm",
            json={"confirmed_by_user": True},
        )
        assert confirm_resp.status_code == 409
        assert confirm_resp.json()["code"] == "KDNA_READ_ONLY_ASSET_PROPOSAL_ONLY"

        # 3. Export route requires explicit out_dir
        no_dir = client.post(f"/v1/kdna/feedback/proposals/{pid}/export-proposal", json={})
        assert no_dir.status_code == 400
        assert no_dir.json()["code"] == "KDNA_PROPOSAL_OUT_DIR_REQUIRED"

        # 4. Export stored proposal to explicit out_dir -> 200 + passes live `kdna proposal-check`
        out_dir = tmp_path / "http-proposals"
        exp_resp = client.post(
            f"/v1/kdna/feedback/proposals/{pid}/export-proposal",
            json={"out_dir": str(out_dir)},
        )
        assert exp_resp.status_code == 200, exp_resp.text
        exp_body = exp_resp.json()
        assert exp_body["schema"] == KDNA_PROPOSAL_SCHEMA
        assert exp_body["auto_apply_allowed"] is False
        assert exp_body["proposal"]["base_asset"]["asset_id"] == "asset:kdna-whitepaper"
        assert exp_body["proposal"]["base_asset"]["asset_version"] == "2.2.2"
        assert exp_body["proposal"]["base_asset"]["artifact_digest"] == "sha256:" + hashlib.sha256(before_bytes).hexdigest()

        # Re-exporting same proposal_id to same dir fails closed with 409 (no overwrite)
        dup_resp = client.post(
            f"/v1/kdna/feedback/proposals/{pid}/export-proposal",
            json={"out_dir": str(out_dir)},
        )
        assert dup_resp.status_code == 409
        assert dup_resp.json()["code"] == "KDNA_PROPOSAL_OUTPUT_EXISTS"

        # 5. Direct export endpoint also works on read-only whitepaper
        direct_resp = client.post(
            "/v1/kdna/feedback/export-proposal",
            json={
                "asset_path": str(ro_copy),
                "out_dir": str(out_dir),
                "filename": "direct-wp.proposal.json",
                "judgment_id": "j:delegation-boundary",
                "feedback_text": "Preserve human sign-off before external publication.",
                "summary": "Preserve human sign-off boundary",
            },
        )
        assert direct_resp.status_code == 200, direct_resp.text
        assert ro_copy.read_bytes() == before_bytes

        cli_cmd = _resolve_kdna_cli_check_cmd()
        assert cli_cmd is not None
        for exported_file in (exp_body["file"], direct_resp.json()["file"]):
            proc = subprocess.run(
                [*cli_cmd, "proposal-check", exported_file, "--format", "json"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert proc.returncode == 0, f"proposal-check failed on {exported_file}: {proc.stdout} {proc.stderr}"
            assert json.loads(proc.stdout)["status"] == "valid"
    finally:
        os.chmod(ro_copy, 0o644)


def test_redteam_p0_1_unicode_invisibles_controls_case_insensitive_banned_keys_and_proto(tmp_path: Path):
    """P0-1: Strip ZWSP/ZWNJ/ZWJ/BOM/NUL/CR/Bidi/Tag (preserving LF/TAB), block banned keys
    case-insensitively after stripping, block __proto__/constructor/prototype, and fail closed on collisions."""
    asset_file = _make_protected_container_060(tmp_path / "p01.kdna", asset_id="asset:rt:p01", version="1.0.0")

    # 1. ZWSP, ZWNJ, ZWJ, BOM, NUL, CR, Tag stripped while \n and \t are preserved
    built = build_kdna_proposal_envelope(
        asset_path=asset_file,
        summary="Clean\u200B\u200C\u200D\uFEFF\x00\r\U000E0001 summary",
        operations=[
            {
                "op": "update",
                "id": "j:1",
                "changes": {
                    "state\u200Bment": "Line1\r\n\tLine2\u200C\uFEFF\x00\x07\x7F\U000E0041",
                },
            }
        ],
    )
    assert built["ok"] is True, built
    proposal = built["proposal"]
    assert proposal["summary"] == "Clean summary"
    assert proposal["operations"][0]["changes"] == {"statement": "Line1\n\tLine2"}
    raw = json.dumps(proposal, ensure_ascii=False)
    for bad in ("\u200B", "\u200C", "\u200D", "\uFEFF", "\x00", "\r", "\x07", "\x7F", "\U000E0001", "\U000E0041"):
        assert bad not in raw

    # 2. Case-insensitive and ZWSP/Tag-obfuscated confirmation_record rejected everywhere
    for bad_conf_key in (
        "confir\u200Bmation_record",
        "CONFIRMATION_RECORD",
        "Confirmation_Record",
        "confirmation\uFEFF_record",
        "confirmation\x00_record",
        "confirmation\U000E0020_record",
    ):
        res = build_kdna_proposal_envelope(
            asset_path=asset_file,
            summary="Confirm ban test",
            operations=[{"op": "update", "id": "j:1", "changes": {bad_conf_key: {"approved": True}}}],
        )
        assert res["ok"] is False, f"expected {bad_conf_key!r} to be rejected"
        assert res["code"] == "KDNA_PROPOSAL_CONFIRMATION_RECORD_FORBIDDEN"

    # 3. Prototype-pollution keys (__proto__, constructor, prototype) including obfuscated/mixed-case rejected
    for proto_key in (
        "__pro\u200Eto__",
        "__pro\u200Bto__",
        "__PROTO__",
        "__proto__",
        "constructor",
        "CONSTRUCTOR",
        "con\u200Cstructor",
        "prototype",
        "Prototype",
        "pro\U000E0001totype",
    ):
        res = build_kdna_proposal_envelope(
            asset_path=asset_file,
            summary="Proto ban test",
            operations=[{"op": "update", "id": "j:1", "changes": {proto_key: {"polluted": True}}}],
        )
        assert res["ok"] is False, f"expected {proto_key!r} to be rejected"
        assert res["code"] == "KDNA_PROPOSAL_FORBIDDEN_KEY"

    # 4. Normalized duplicate key collisions (ZWSP + case collision) rejected fail-closed
    for pair in (
        {"statement": "a", "state\u200Bment": "b"},
        {"statement": "a", "STATEMENT": "b"},
        {"focus": "a", "focus\uFEFF": "b"},
    ):
        res = build_kdna_proposal_envelope(
            asset_path=asset_file,
            summary="Collision test",
            operations=[{"op": "update", "id": "j:1", "changes": pair}],
        )
        assert res["ok"] is False
        assert res["code"] == "KDNA_PROPOSAL_KEY_COLLISION"


def test_redteam_p0_2_and_p1_5_and_p1_6_corrupt_zip_depth_and_manifest_caps(tmp_path: Path):
    """P0-2 + P1-5 + P1-6: Encrypted-bit ZIP, corrupt deflate ZIP, >2048 entries, >2 MiB manifest,
    no fallback_entry on corrupt ZIP, depth=1500/21 fail-closed (no RecursionError), and depth=9 10k string rejected."""
    # 1. Encrypted-bit ZIP kdna.json (triggers RuntimeError in zipfile if uncaught) -> structured error
    enc_zip = tmp_path / "encrypted-entry.kdna"
    with zipfile.ZipFile(enc_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("kdna.json", json.dumps({"asset_id": "asset:x", "version": "1.0.0"}))
    raw_zip = bytearray(enc_zip.read_bytes())
    # Set general-purpose bit flag 0 (encrypted) in both local header (offset 6) and central directory header
    raw_zip[6] |= 0x01
    cd_idx = raw_zip.find(b"PK\x01\x02")
    assert cd_idx > 0
    raw_zip[cd_idx + 8] |= 0x01
    enc_zip.write_bytes(bytes(raw_zip))

    res_enc = build_kdna_proposal_envelope(
        asset_path=enc_zip,
        summary="Encrypted ZIP test",
        feedback_text="Should fail closed",
    )
    assert res_enc["ok"] is False
    assert res_enc["code"] == "KDNA_ASSET_MANIFEST_INVALID"

    # 2. Corrupted deflate bytes (triggers zlib.error in zipfile if uncaught) -> structured error, NO fallback_entry
    corrupt_deflate = tmp_path / "corrupt-deflate.kdna"
    with zipfile.ZipFile(corrupt_deflate, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("kdna.json", json.dumps({"asset_id": "asset:y", "version": "1.0.0", "pad": "abcd" * 200}))
    cd_bytes = bytearray(corrupt_deflate.read_bytes())
    # Corrupt compressed payload bytes right after local header (30 + len("kdna.json") = 39)
    for idx in range(39, min(len(cd_bytes), 90)):
        cd_bytes[idx] ^= 0xFF
    corrupt_deflate.write_bytes(bytes(cd_bytes))

    with pytest.raises(Exception) as exc_info:
        extract_base_asset_readonly(
            corrupt_deflate,
            fallback_entry={"asset_id": "asset:fallback", "version": "9.9.9"},
        )
    assert getattr(exc_info.value, "code", None) == "KDNA_ASSET_MANIFEST_INVALID"

    # Non-ZIP garbage ALSO fails closed even when fallback_entry is provided
    non_zip = tmp_path / "not-a-zip.kdna"
    non_zip.write_bytes(b"definitely-not-a-zip")
    with pytest.raises(Exception) as exc_non_zip:
        extract_base_asset_readonly(
            non_zip,
            fallback_entry={"asset_id": "asset:fallback", "version": "9.9.9"},
        )
    assert getattr(exc_non_zip.value, "code", None) == "KDNA_ASSET_MANIFEST_INVALID"

    # 3. ZIP with > 2048 entries fails closed
    many_entries = tmp_path / "too-many-entries.kdna"
    with zipfile.ZipFile(many_entries, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("kdna.json", json.dumps({"asset_id": "asset:many", "version": "1.0.0"}))
        for i in range(_MAX_ZIP_ENTRIES + 1):
            zf.writestr(f"e/{i}", b"")
    res_many = build_kdna_proposal_envelope(asset_path=many_entries, summary="Many entries", feedback_text="Rule")
    assert res_many["ok"] is False
    assert res_many["code"] == "KDNA_ASSET_MANIFEST_INVALID"

    # 4. Outer kdna.json exceeding _MAX_OUTER_MANIFEST_BYTES fails closed
    huge_manifest = tmp_path / "huge-manifest.kdna"
    with zipfile.ZipFile(huge_manifest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "kdna.json",
            json.dumps({"asset_id": "asset:huge", "version": "1.0.0", "pad": "x" * (_MAX_OUTER_MANIFEST_BYTES + 64)}),
        )
    res_huge = build_kdna_proposal_envelope(asset_path=huge_manifest, summary="Huge manifest", feedback_text="Rule")
    assert res_huge["ok"] is False
    assert res_huge["code"] == "KDNA_ASSET_MANIFEST_INVALID"

    # 5. Deep nesting: depth=1500 & depth=21 fail closed with KDNA_PROPOSAL_DEPTH_EXCEEDED (zero RecursionError!)
    valid_asset = _make_protected_container_060(tmp_path / "valid.kdna")
    deep_1500: Any = "leaf"
    for _ in range(1500):
        deep_1500 = {"k": deep_1500}
    res_1500 = build_kdna_proposal_envelope(
        asset_path=valid_asset,
        summary="Depth 1500 test",
        operations=[{"op": "update", "id": "j:1", "changes": {"nested": deep_1500}}],
    )
    assert res_1500["ok"] is False
    assert res_1500["code"] == "KDNA_PROPOSAL_DEPTH_EXCEEDED"

    # Direct validate_kdna_proposal_envelope also fails closed on depth=1500 without RecursionError
    direct_1500 = validate_kdna_proposal_envelope({"a": deep_1500})
    assert direct_1500["ok"] is False
    assert direct_1500["code"] == "KDNA_PROPOSAL_DEPTH_EXCEEDED"

    deep_21: Any = "leaf"
    for _ in range(MAX_PROPOSAL_DEPTH + 1):
        deep_21 = {"k": deep_21}
    res_21 = build_kdna_proposal_envelope(
        asset_path=valid_asset,
        summary="Depth 21 test",
        operations=[{"op": "update", "id": "j:1", "changes": {"nested": deep_21}}],
    )
    assert res_21["ok"] is False
    assert res_21["code"] == "KDNA_PROPOSAL_DEPTH_EXCEEDED"

    # 6. P1-5: 10,000-char string at depth 9 is caught and rejected (no longer silently skipped at depth > 8!)
    deep_9_big: Any = "A" * 10_000
    for _ in range(9):
        deep_9_big = {"k": deep_9_big}
    res_9_big = build_kdna_proposal_envelope(
        asset_path=valid_asset,
        summary="Depth 9 huge string test",
        operations=[{"op": "update", "id": "j:1", "changes": {"nested": deep_9_big}}],
    )
    assert res_9_big["ok"] is False
    assert res_9_big["code"] == "KDNA_PROPOSAL_INVALID"
    assert any(d.get("code") == "field_too_long" for d in res_9_big.get("diagnostics", []))

    # HTTP route also returns structured 400 (never 500) on encrypted-bit ZIP
    app = FastAPI()
    register_kdna_feedback_routes(app, library_provider=lambda: KdnaLibrary(tmp_path / "lib"), state_dir_override=tmp_path / "st")
    client = TestClient(app)
    http_enc = client.post(
        "/v1/kdna/feedback/export-proposal",
        json={"asset_path": str(enc_zip), "out_dir": str(tmp_path / "http-out"), "feedback_text": "Rule"},
    )
    assert http_enc.status_code == 400
    assert http_enc.json()["code"] == "KDNA_ASSET_MANIFEST_INVALID"


def test_redteam_p1_3_library_encrypted_outer_manifest_and_rel_file_traversal(tmp_path: Path):
    """P1-3: Library encrypted Container 0.6.0 file without `protected: true` in catalog metadata
    is still detected as protected in both propose and confirm; malicious rel_file fails closed."""
    state_dir = tmp_path / "state"
    lib = KdnaLibrary(tmp_path / "library")
    lib.assets_dir.mkdir(parents=True, exist_ok=True)
    # 0o644 writable encrypted 0.6.0 file with protected=False in catalog metadata!
    enc_file = _make_protected_container_060(lib.assets_dir / "sneaky.kdna", asset_id="asset:sneaky:enc", version="1.0.0")
    os.chmod(enc_file, 0o644)
    digest = "sha256:" + hashlib.sha256(enc_file.read_bytes()).hexdigest()

    lib.index_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "updated_at": "2027-01-02T00:00:00Z",
                "assets": [
                    {
                        "asset_id": "asset:sneaky:enc",
                        "version": "1.0.0",
                        "title": "Sneaky Encrypted",
                        "state": "enabled",
                        "protected": False,  # intentionally stale/missing metadata!
                        "file": "assets/sneaky.kdna",
                        "asset_sha256": digest,
                    },
                    {
                        "asset_id": "asset:evil:traversal",
                        "version": "1.0.0",
                        "title": "Evil Traversal",
                        "state": "enabled",
                        "protected": False,
                        "file": "../../etc/passwd.kdna",
                        "asset_sha256": digest,
                    },
                    {
                        "asset_id": "asset:evil:abs",
                        "version": "1.0.0",
                        "title": "Evil Absolute",
                        "state": "enabled",
                        "protected": False,
                        "file": str(enc_file),
                        "asset_sha256": digest,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    # 1. propose detects outer payload.encrypted=True even when metadata says protected=False
    prop_res = propose_judgment_from_feedback(
        state_dir,
        task_id="t-p13",
        turn_id="turn-1",
        feedback_text="Check encrypted library asset",
        asset_id="asset:sneaky:enc",
        asset_version="1.0.0",
        library=lib,
        language="en",
    )
    assert prop_res["ok"] is True, prop_res
    prop = prop_res["proposal"]
    assert prop["target"]["protected"] is True
    assert prop["target"]["read_only"] is True
    assert prop["target"]["mutation_boundary"] == "proposal_export_only"

    # Even if stored proposal target flags were forged to False, confirm re-inspects on-disk outer manifest!
    store_path = state_dir / "kdna_feedback_proposals.json"
    store_doc = json.loads(store_path.read_text(encoding="utf-8"))
    store_doc["proposals"][0]["target"]["protected"] = False
    store_doc["proposals"][0]["target"]["read_only"] = False
    store_doc["proposals"][0]["target"]["mutation_boundary"] = "library_revision"
    store_path.write_text(json.dumps(store_doc), encoding="utf-8")

    confirm_res = confirm_judgment_proposal(
        prop["proposal_id"],
        confirmed_by_user=True,
        state_dir=state_dir,
        library=lib,
        revise_fn=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not revise encrypted asset")),
    )
    assert confirm_res["ok"] is False
    assert confirm_res["code"] == "KDNA_READ_ONLY_ASSET_PROPOSAL_ONLY"

    # 2. rel_file traversal (..) and absolute path fail closed
    for bad_aid in ("asset:evil:traversal", "asset:evil:abs"):
        bad_prop = propose_judgment_from_feedback(
            state_dir,
            task_id="t-p13-bad",
            turn_id="turn-1",
            feedback_text="Try traversal",
            asset_id=bad_aid,
            asset_version="1.0.0",
            library=lib,
        )
        assert bad_prop["ok"] is False
        assert bad_prop["code"] == "KDNA_PROPOSAL_PATH_INVALID"


def test_redteam_p1_4_confirm_rejects_edited_fields_target_redirection(tmp_path: Path):
    """P1-4: confirm_judgment_proposal forbids edited_fields from modifying asset_id, base_version,
    or mutation_boundary (including case/ZWSP obfuscations)."""
    state_dir = tmp_path / "state"
    lib, _ = _seed_library(tmp_path)
    prop = propose_judgment_from_feedback(
        state_dir,
        task_id="t-p14",
        turn_id="turn-1",
        feedback_text="Keep report concise.",
        asset_id="asset:work:report",
        asset_version="1.0.0",
        judgment_id="j:opening",
        library=lib,
        existing_judgment={"id": "j:opening", "title": "Report", "question": "Q?", "judgment": "Old."},
    )["proposal"]

    for forbidden_edit in (
        {"asset_id": "asset:other:target"},
        {"ASSET_ID": "asset:other:target"},
        {"asset_\u200Bid": "asset:other:target"},
        {"base_version": "9.9.9"},
        {"mutation_boundary": "library_revision"},
        {"protected": False},
        {"read_only": False},
    ):
        res = confirm_judgment_proposal(
            prop["proposal_id"],
            confirmed_by_user=True,
            edited_fields=forbidden_edit,
            state_dir=state_dir,
            library=lib,
            revise_fn=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("revise_fn must not run")),
        )
        assert res["ok"] is False, f"expected {forbidden_edit!r} to be rejected"
        assert res["code"] == "KDNA_PROPOSAL_TARGET_IMMUTABLE"
    assert get_judgment_proposal(state_dir, prop["proposal_id"])["status"] == STATUS_DRAFT_PROPOSAL


def test_redteam_p1_6_nofollow_sha256_and_strict_filename_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """P1-6: extract_base_asset_readonly calls _file_sha256 with nofollow=True (rejecting TOCTOU symlinks),
    and _safe_proposal_filename explicitly rejects CR/LF, ZWSP/Bidi/Tag, leading dot, and path separators."""
    from coworker.tools import kdna_native

    asset_file = _make_protected_container_060(tmp_path / "good.kdna")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # 1. Verify nofollow=True is explicitly forwarded to _file_sha256
    seen_nofollow: list[bool] = []
    real_sha = kdna_native._file_sha256

    def spy_sha(path, *, max_bytes=None, nofollow=False):
        seen_nofollow.append(bool(nofollow))
        return real_sha(path, max_bytes=max_bytes, nofollow=nofollow)

    monkeypatch.setattr(kdna_native, "_file_sha256", spy_sha)
    info = extract_base_asset_readonly(asset_file)
    assert info["base_asset"]["asset_id"] == "asset:personal:notes"
    assert seen_nofollow == [True]

    # Direct symlink passed to _file_sha256(..., nofollow=True) raises KDNA_PATH_SYMLINK_REFUSED
    sym = tmp_path / "toctou.kdna"
    sym.symlink_to(asset_file)
    with pytest.raises(kdna_native.KdnaNativeError) as exc_sym:
        real_sha(sym, max_bytes=kdna_native.MAX_ASSET_FILE_BYTES, nofollow=True)
    assert exc_sym.value.code == "KDNA_PATH_SYMLINK_REFUSED"

    # 2. _safe_proposal_filename explicitly rejects dirty filenames instead of silently stripping them
    for bad_name in (
        "bad\rname.proposal.json",
        "bad\nname.proposal.json",
        "bad\tname.proposal.json",
        "bad\u200Bname.proposal.json",
        "bad\u202ename.proposal.json",
        "bad\U000E0001name.proposal.json",
        "bad\x00name.proposal.json",
        ".hidden.proposal.json",
        "..dotdot.proposal.json",
        "sub/evil.proposal.json",
        "sub\\evil.proposal.json",
        " leading-space.proposal.json",
    ):
        res = export_judgment_proposal(
            out_dir,
            asset_path=asset_file,
            filename=bad_name,
            feedback_text="Check filename rejection.",
        )
        assert res["ok"] is False, f"expected filename {bad_name!r} to be rejected"
        assert res["code"] == "KDNA_PROPOSAL_FILENAME_INVALID"
    assert list(out_dir.iterdir()) == []
