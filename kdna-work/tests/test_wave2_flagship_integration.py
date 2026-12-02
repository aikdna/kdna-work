"""Wave 2 cross-module HTTP integration tests through the real ``create_app()`` surface.

Verifies that all four Wave 1 capabilities are wired end-to-end into
``coworker.server.app.create_app`` and ``coworker.server.manager.SessionManager``
with zero external model requests and zero plaintext leakage:

1. Turn-level checkpoints & safe two-phase rewind (``/v1/recovery/turn-checkpoints*``,
   ``/v1/sessions/{id}/turn-checkpoints``).
2. Project deliverable version stacks, diffs, verified revision content, and
   version-bound accept/rollback decisions (``/v1/projects/{id}`` +
   ``/v1/projects/{id}/deliverables*``).
3. KDNA K14 feedback-to-judgment proposals, bidirectional asset-task attribution,
   and cold-reopen persistent Domains (``/v1/kdna/feedback/*``,
   ``/v1/kdna/attribution/asset-tasks``, ``/v1/kdna/domains*``).
4. Personal encrypted ``.kdna`` single-task explicit authorization
   (``/v1/tasks/protected-authorization/preview``, ``/verify``, and ``POST /v1/tasks``
   passthrough + ephemeral in-memory ``prepare_task_kdna_context`` with zero
   plaintext or credential persistence on disk).
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from coworker.recovery import RecoveryStore
from coworker.server import SessionManager, create_app
from coworker.task_judgment import HUMAN_BLOCK_FORMAT
from coworker.tools import kdna_native
from coworker.tools.kdna_library import KdnaLibrary
from coworker.tools.kdna_protection import InMemoryKeyStore, KdnaProtectionService

from test_project_delivery import prepare, prepared_turn, source_check
from test_project_followups import claim, source_case

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
requires_cli = pytest.mark.skipif(
    not REAL_CLI,
    reason="real encrypted .kdna HTTP integration test requires COWORKER_KDNA_CLI_JS",
)


def _make_manager(tmp_path: Path, *, workspace: Path | None = None, data_dir: Path | None = None) -> SessionManager:
    ws = workspace or (tmp_path / "workspace")
    ws.mkdir(parents=True, exist_ok=True)
    root = data_dir or (tmp_path / "data")
    root.mkdir(parents=True, exist_ok=True)
    manager = SessionManager(workspace=str(ws), data_dir=root)
    manager.recovery = RecoveryStore(root=root / "recovery", enabled=True)
    return manager


def _register_revision(service: Any, pid: str, revision: Any, content: bytes) -> None:
    sid, current = claim(service, pid, revision)
    workspace = Path(service.prepare_followup_execution(service.store.get(pid), current, sid))
    file = workspace / "work" / "out.md"
    file.write_bytes(content)
    report = workspace / "host-report.md"
    report.write_text("Updated draft", encoding="utf-8")
    turn_id = "b" * 32
    turn = dict(
        project_id=pid,
        member_id=current.assignee,
        source_session_id=sid,
        source_turn_id=turn_id,
        source_kind="task_attempt",
        task_id=current.id,
        start_write_step=0,
        end_write_step=2,
        terminal_status="completed",
        state="completed",
        write_recording_failed=False,
        raw_final_text="[新版](artifact:work/out.md)",
        task_report=None,
    )
    writes = {
        "ok": True,
        "writes": [
            dict(
                session_id=sid,
                source_turn_id=turn_id,
                step=1,
                tool="write_file",
                path="work/out.md",
                target=str(file),
                length=len(content),
                sha256="sha256:" + hashlib.sha256(content).hexdigest(),
            )
        ],
    }
    task_report = dict(
        summary="Revision delivered",
        detail=turn["raw_final_text"],
        evidence={},
        artifact=dict(
            path=str(report),
            kind="text/markdown",
            sha256=hashlib.sha256(report.read_bytes()).hexdigest(),
        ),
    )
    prepared = prepared_turn(turn, prepare(turn, writes, workspace, task_report=task_report))
    assert service.commit_delivery(turn=prepared, source_check=source_check)["status"] == "registered"


def test_turn_checkpoint_routes_mounted_and_rewind_end_to_end(tmp_path: Path) -> None:
    manager = _make_manager(tmp_path)
    target = tmp_path / "workspace" / "notes.md"
    original_bytes = b"version one content\n"
    mutated_bytes = b"version two mutated content\n"
    target.write_bytes(original_bytes)

    session_recovery = manager.recovery.for_session("sess-wave2-1")
    session_recovery.begin_turn(turn_index=1)
    snap = session_recovery.snapshot(target, reason="pre-modification", source="write_file")
    assert snap is not None
    target.write_bytes(mutated_bytes)

    client = TestClient(create_app(manager))

    listed = client.get("/v1/sessions/sess-wave2-1/turn-checkpoints")
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 1
    checkpoint = body["checkpoints"][0]
    assert checkpoint["session_id"] == "sess-wave2-1"
    assert checkpoint["turn_index"] == 1
    # Never leak internal recovery store payload destination paths.
    assert str(manager.recovery.snapshots_dir) not in listed.text

    global_list = client.get("/v1/recovery/turn-checkpoints?session_id=sess-wave2-1")
    assert global_list.status_code == 200
    assert global_list.json()["checkpoints"][0]["turn_checkpoint_id"] == checkpoint["turn_checkpoint_id"]

    cid = checkpoint["turn_checkpoint_id"]
    preview = client.post(f"/v1/recovery/turn-checkpoints/{cid}/preview")
    assert preview.status_code == 200
    preview_data = preview.json()
    assert preview_data["ok"] is True
    assert preview_data["dry_run"] is True
    assert preview_data["can_rewind"] is True
    assert target.read_bytes() == mutated_bytes  # dry_run never writes disk

    rewind = client.post(f"/v1/recovery/turn-checkpoints/{cid}/rewind", json={"dry_run": False})
    assert rewind.status_code == 200
    rewind_data = rewind.json()
    assert rewind_data["ok"] is True
    assert rewind_data["backup_checkpoint_id"]
    assert target.read_bytes() == original_bytes


def test_project_deliverables_routes_and_project_detail_stacks(tmp_path: Path) -> None:
    service, pid, original, args, workspace = source_case(tmp_path)
    project = service.store.get(pid)
    author = project.task(original).report["author"]
    orig_art = next(
        a for a in project.artifacts if a.task_id == original and Path(a.source_path).name == "out.md"
    )
    args["artifact_ids"] = [orig_art.id]
    revision = service.create_followup(
        pid,
        original,
        **dict(args, kind="revision", request_id="rev-sunday", assignee=author, feedback="改为周日 15:00"),
    )["task"]
    _register_revision(service, pid, revision, b"Book club moved to Sunday 15:00\nOnline link included\n")

    data_root = tmp_path / "desktop"
    shutil.copytree(service.store.root, data_root / "projects")

    manager = _make_manager(tmp_path, workspace=Path(workspace), data_dir=data_root)
    client = TestClient(create_app(manager))

    # 1. project_detail now surfaces deliverable_stacks directly.
    detail_resp = client.get(f"/v1/projects/{pid}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["ok"] is True
    assert isinstance(detail.get("deliverable_stacks"), list)
    assert len(detail["deliverable_stacks"]) == 1

    # 2. Dedicated deliverable stacks + diff + content + version-bound decision endpoints.
    stacks_resp = client.get(f"/v1/projects/{pid}/deliverables")
    assert stacks_resp.status_code == 200
    stacks_body = stacks_resp.json()
    assert stacks_body["ok"] is True
    stack = stacks_body["stacks"][0]
    deliverable_id = stack["deliverable_id"]
    revisions = stack["revisions"]
    assert len(revisions) == 2
    rev1, rev2 = revisions[0], revisions[1]

    diff_resp = client.get(
        f"/v1/projects/{pid}/deliverables/{deliverable_id}/diff",
        params={"from_revision_id": rev1["revision_id"], "to_revision_id": rev2["revision_id"]},
    )
    assert diff_resp.status_code == 200
    diff_data = diff_resp.json()
    assert diff_data["ok"] is True
    assert diff_data["diff"]["available"] is True
    assert "Sunday 15:00" in diff_data["diff"]["unified_diff"]

    content_resp = client.get(
        f"/v1/projects/{pid}/deliverables/{deliverable_id}/revisions/{rev2['revision_id']}/content"
    )
    assert content_resp.status_code == 200
    assert "Sunday 15:00" in content_resp.json()["revision"]["text"]

    accept_resp = client.post(
        f"/v1/projects/{pid}/deliverables/{deliverable_id}/decision",
        json={
            "action": "accept",
            "revision_id": rev2["revision_id"],
            "attempt_id": rev2["attempt_id"],
            "sha256": rev2["sha256"],
            "feedback": "Confirmed Sunday draft",
        },
    )
    assert accept_resp.status_code == 200
    assert accept_resp.json()["ok"] is True

    rollback_resp = client.post(
        f"/v1/projects/{pid}/deliverables/{deliverable_id}/decision",
        json={
            "action": "rollback",
            "revision_id": rev1["revision_id"],
            "attempt_id": rev1["attempt_id"],
            "sha256": rev1["sha256"],
            "feedback": "Roll back to Draft 1",
        },
    )
    assert rollback_resp.status_code == 200
    assert rollback_resp.json()["ok"] is True

    # Cold reopen persists exact rolled-back revision decision.
    reopened = TestClient(create_app(_make_manager(tmp_path, workspace=Path(workspace), data_dir=data_root)))
    reopened_stack = reopened.get(f"/v1/projects/{pid}/deliverables").json()["stacks"][0]
    assert reopened_stack["active_revision_id"] == rev1["revision_id"]


def test_kdna_feedback_k14_attribution_and_persistent_domains_routes(tmp_path: Path) -> None:
    manager = _make_manager(tmp_path)
    manager._kdna_library = KdnaLibrary(root=tmp_path / "kdna-lib")
    client = TestClient(create_app(manager))

    # 1. Persistent Domains CRUD + cold reopen survival.
    created = client.post(
        "/v1/kdna/domains",
        json={"name": "读书会运营", "focus": "活动改期通知语气与线上入口规则"},
    )
    assert created.status_code == 200
    domain = created.json()["domain"]
    domain_id = domain["id"]

    updated = client.put(
        f"/v1/kdna/domains/{domain_id}",
        json={"focus": "更新后的聚焦说明"},
    )
    assert updated.status_code == 200
    assert updated.json()["domain"]["focus"] == "更新后的聚焦说明"

    reopened_client = TestClient(create_app(_make_manager(tmp_path, data_dir=tmp_path / "data")))
    listed_domains = reopened_client.get("/v1/kdna/domains").json()
    assert listed_domains["ok"] is True
    assert any(d["id"] == domain_id and d["focus"] == "更新后的聚焦说明" for d in listed_domains["domains"])

    deleted = reopened_client.delete(f"/v1/kdna/domains/{domain_id}")
    assert deleted.status_code == 200

    # 2. K14 Feedback -> Judgment draft proposal (must never auto-save without confirmed_by_user=True).
    propose = client.post(
        "/v1/kdna/feedback/propose",
        json={
            "task_id": "task-wave2-feedback",
            "turn_id": "turn-1",
            "feedback_text": "以后读书会改期通知必须温和致歉，并附带线上腾讯会议入口。",
            "language": "zh",
        },
    )
    assert propose.status_code == 200
    proposal = propose.json()["proposal"]
    assert proposal["status"] == "draft_proposal"
    assert proposal["persisted_to_kdna"] is False
    assert proposal["k14_requires_user_confirmation"] is True

    pid = proposal["proposal_id"]
    refused = client.post(
        f"/v1/kdna/feedback/proposals/{pid}/confirm",
        json={"confirmed_by_user": False},
    )
    assert refused.status_code == 400
    assert refused.json()["code"] == "KDNA_K14_USER_CONFIRMATION_REQUIRED"

    discarded = client.post(f"/v1/kdna/feedback/proposals/{pid}/discard")
    assert discarded.status_code == 200
    assert discarded.json()["proposal"]["status"] == "discarded"

    # 3. Asset <-> Task bidirectional attribution endpoint mounted & responds cleanly.
    attr = client.get("/v1/kdna/attribution/asset-tasks", params={"asset_id": "asset:work:sample"})
    assert attr.status_code == 200
    assert attr.json()["ok"] is True
    assert attr.json()["tasks"] == []


def test_protected_task_routes_mounted_and_fail_closed_without_cli(tmp_path: Path) -> None:
    manager = _make_manager(tmp_path)
    manager._kdna_library = KdnaLibrary(root=tmp_path / "kdna-lib")
    manager.model = "openai:gpt-4.1"
    client = TestClient(create_app(manager))

    preview = client.post(
        "/v1/tasks/protected-authorization/preview",
        json={"selection": {"asset_id": "asset:work:missing", "asset_version": "1.0.0", "judgment_ids": ["j1"]}},
    )
    assert preview.status_code == 400
    assert preview.json()["code"] == "KDNA_TASK_SELECTION_NOT_FOUND"

    verify = client.post(
        "/v1/tasks/protected-authorization/verify",
        json={"selection": {"asset_id": "asset:work:missing", "asset_version": "1.0.0", "judgment_ids": ["j1"]}},
    )
    assert verify.status_code == 400
    assert verify.json()["code"] == "KDNA_TASK_PROTECTED_AUTHORIZATION_REQUIRED"

    bad_task = client.post(
        "/v1/tasks",
        json={
            "text": "Do not attach protected auth to none selection",
            "selection": "none",
            "workspace": str(tmp_path / "workspace"),
            "protected_authorization": {"authorized": True, "disclosure_acknowledged": True},
        },
    )
    assert bad_task.status_code == 400
    assert bad_task.json()["code"] == "KDNA_TASK_PROTECTED_AUTHORIZATION_UNSUPPORTED"


@requires_cli
def test_protected_task_full_http_flow_zero_plaintext_and_ephemeral_decrypt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = "WAVE2-ENCRYPTED-SENTINEL-7z3"
    library = KdnaLibrary(tmp_path / "kdna-lib")
    keystore = InMemoryKeyStore()
    work_root = tmp_path / "protection-work"
    protection = KdnaProtectionService(library, key_store=keystore, work_root=work_root)
    created_personal = protection.create_personal(
        {
            "id": "wave2-protected-draft",
            "title": f"Secret Title {sentinel}",
            "summary": f"Secret Summary {sentinel}",
            "domain": "private-work",
            "relation": "mine",
            "version": "1.0",
            "issues": [
                {
                    "id": "j-wave2-secret",
                    "question": f"Secret Question {sentinel}?",
                    "judgment": f"Always apply {sentinel} with care.",
                    "why": f"Because {sentinel} matters.",
                    "conditions": "When writing event notices",
                    "source": f"Source {sentinel}",
                    "answer_kind": "guidance",
                }
            ],
        },
        language="zh",
        recovery=True,
        visibility="hidden",
        label="Wave2 Protected Notice",
        now="2026-11-30T00:00:00Z",
    )
    assert created_personal["ok"] is True, created_personal
    entry = created_personal["entry"]
    asset_id = created_personal["asset_id"]
    asset_version = created_personal["version"]
    asset_sha = entry["asset_sha256"]
    recovery_code = created_personal["recovery_code"]
    assert recovery_code

    manager = _make_manager(tmp_path)
    manager._kdna_library = library
    manager.model = "openai:gpt-4.1"
    started_task_ids: list[str] = []
    monkeypatch.setattr(manager, "_start_task", lambda tid: started_task_ids.append(tid))
    # Route internal protection service to the isolated in-memory keystore.
    monkeypatch.setattr(
        "coworker.server.protected_task_routes.KdnaProtectionService",
        lambda lib=None, **kw: KdnaProtectionService(
            lib or library, key_store=keystore, work_root=work_root
        ),
    )
    monkeypatch.setattr(
        "coworker.tools.kdna_protection.KdnaProtectionService",
        lambda lib=None, **kw: KdnaProtectionService(
            lib or library, key_store=keystore, work_root=work_root
        ),
    )

    client = TestClient(create_app(manager))
    selection = {
        "asset_id": asset_id,
        "asset_version": asset_version,
        "judgment_ids": ["j-wave2-secret"],
    }

    # 1. Preview returns safe metadata without decrypting.
    preview = client.post("/v1/tasks/protected-authorization/preview", json={"selection": selection})
    assert preview.status_code == 200
    preview_json = preview.json()
    assert preview_json["ok"] is True
    assert preview_json["target_provider"] == "openai"
    assert preview_json["target_model"] == "gpt-4.1"
    assert sentinel not in preview.text

    # 2. POST /v1/tasks without explicit authorization fails closed (0 tasks created).
    refused = client.post(
        "/v1/tasks",
        json={"text": "Write event notice", "selection": selection, "workspace": str(tmp_path / "workspace")},
    )
    assert refused.status_code == 400
    assert refused.json()["code"] in {
        "KDNA_TASK_SELECTION_PROTECTED_UNSUPPORTED",
        "KDNA_TASK_PROTECTED_AUTHORIZATION_REQUIRED",
    }
    assert started_task_ids == []

    # 2b. Unconfirmed disclosure fails closed too.
    refused_unconfirmed = client.post(
        "/v1/tasks",
        json={
            "text": "Write event notice",
            "selection": selection,
            "workspace": str(tmp_path / "workspace"),
            "protected_authorization": {"authorized": True, "disclosure_acknowledged": False},
        },
    )
    assert refused_unconfirmed.status_code == 400
    assert refused_unconfirmed.json()["code"] == "KDNA_TASK_PROTECTED_DISCLOSURE_REQUIRED"
    assert started_task_ids == []

    # 3. Verify + dispatch with explicit single-task authorization + recovery code.
    auth_payload = {
        "authorized": True,
        "disclosure_acknowledged": True,
        "asset_id": asset_id,
        "asset_version": asset_version,
        "asset_sha256": asset_sha,
        "selected_judgment_ids": ["j-wave2-secret"],
        "target_provider": "openai",
        "target_model": "gpt-4.1",
        "unlock_method": "recovery_code",
        "recovery_code": recovery_code,
    }
    verified = client.post(
        "/v1/tasks/protected-authorization/verify",
        json={"selection": selection, "protected_authorization": auth_payload},
    )
    assert verified.status_code == 200
    verified_json = verified.json()
    assert verified_json["verified"] is True
    assert verified_json["protected_authorization"]["plaintext_persisted"] is False
    assert sentinel not in verified.text
    assert recovery_code not in verified.text

    created_task = client.post(
        "/v1/tasks",
        json={
            "text": "Draft the rescheduled reading club notice",
            "selection": selection,
            "workspace": str(tmp_path / "workspace"),
            "protected_authorization": auth_payload,
        },
    )
    assert created_task.status_code == 200
    task_body = created_task.json()
    assert task_body["ok"] is True
    assert sentinel not in created_task.text
    assert recovery_code not in created_task.text
    task_id = task_body["task"]["task_id"]
    assert started_task_ids == [task_id]

    # 4. Task detail exposes sanitized receipt; ephemeral execution context decrypts in memory.
    detail = client.get(f"/v1/tasks/{task_id}")
    assert detail.status_code == 200
    assert detail.json()["task"]["judgment"]["protected_authorization"]["plaintext_persisted"] is False
    assert sentinel not in detail.text
    assert recovery_code not in detail.text

    ctx = manager.prepare_task_kdna_context(task_id)
    assert ctx is not None
    assert ctx["meta"]["protected"] is True
    assert ctx["meta"]["plaintext_persisted"] is False
    assert ctx["meta"]["unlock_method"] == "recovery_code"
    assert HUMAN_BLOCK_FORMAT in ctx["block"]
    assert sentinel in ctx["block"]
    # Ephemeral credential was consumed once and wiped from memory.
    assert task_id not in manager._ephemeral_task_credentials

    # 5. Zero plaintext sentinel and zero recovery code anywhere on disk under tmp_path.
    for path in tmp_path.rglob("*"):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        assert sentinel.encode("utf-8") not in raw, f"plaintext leaked in {path}"
        assert recovery_code.encode("utf-8") not in raw, f"recovery code leaked in {path}"


# --------------------------------------------------------------------------- #
# Wave 2 adversarial security hardening regressions (P0-1, P1-1, P1-3, P2-1..3)
# --------------------------------------------------------------------------- #


@requires_cli
@pytest.mark.asyncio
async def test_p0_1_turn2_model_switch_blocks_protected_exfiltration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turn 1 authorized for openai:gpt-5 -> Turn 2 switch_model to anthropic must fail closed with 0 outbound calls."""
    from coworker.agent import build_engine
    from coworker.agents.chat import chat_agent
    from coworker.permissions import Mode
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.task_judgment import KdnaTaskBindingError

    class CountingProvider(ProviderClient):
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def complete(self, *, model, messages, tools=None, **settings):
            self.calls.append({"model": model, "messages": list(messages)})
            return AssistantTurn(text="ok")

        def capabilities(self, model):
            return ModelCapabilities()

    sentinel = "P0-1-TURN2-EXFIL-SENTINEL-8k9"
    library = KdnaLibrary(tmp_path / "kdna-lib")
    keystore = InMemoryKeyStore()
    work_root = tmp_path / "protection-work"
    protection = KdnaProtectionService(library, key_store=keystore, work_root=work_root)
    created = protection.create_personal(
        {
            "id": "p0-1-protected-draft",
            "title": f"Private {sentinel}",
            "summary": f"Summary {sentinel}",
            "domain": "private",
            "relation": "mine",
            "version": "1.0",
            "issues": [
                {
                    "id": "rule-p0",
                    "question": f"Q {sentinel}?",
                    "judgment": f"Apply {sentinel}.",
                    "why": "Protected personal rule.",
                    "conditions": "always",
                    "source": "notes",
                    "answer_kind": "guidance",
                }
            ],
        },
        language="zh",
        recovery=True,
        visibility="hidden",
        label="P0-1 Encrypted Rule",
        now="2026-11-30T00:00:00Z",
    )
    assert created["ok"] is True, created

    monkeypatch.setattr(
        "coworker.tools.kdna_protection.KdnaProtectionService",
        lambda lib=None, **kw: KdnaProtectionService(
            lib or library, key_store=keystore, work_root=work_root
        ),
    )

    manager = _make_manager(tmp_path)
    manager._kdna_library = library
    manager.model = "openai:gpt-5"  # Intentionally stays on openai:gpt-5 even after engine switches model!

    provider = CountingProvider()
    engine = build_engine(
        agent=chat_agent(),
        workspace=str(tmp_path / "workspace"),
        model="openai:gpt-5",
        mode=Mode.INTERACTIVE,
        provider=provider,
    )
    engine.work_judgment_resolver = manager.resolve_work_judgment

    selection = {
        "asset_id": created["asset_id"],
        "asset_version": created["version"],
        "judgment_ids": ["rule-p0"],
    }
    auth_turn1 = {
        "authorized": True,
        "disclosure_acknowledged": True,
        "asset_id": created["asset_id"],
        "asset_version": created["version"],
        "asset_sha256": created["entry"]["asset_sha256"],
        "selected_judgment_ids": ["rule-p0"],
        "target_provider": "openai",
        "target_model": "gpt-5",
        "unlock_method": "device_key",
    }

    # Turn 1 on authorized model openai:gpt-5 succeeds cleanly.
    events_t1 = [
        ev
        async for ev in engine.run(
            "Turn 1 request",
            judgment_selection=selection,
            protected_authorization=auth_turn1,
        )
    ]
    assert events_t1
    assert len(provider.calls) == 1
    assert provider.calls[0]["model"] == "openai:gpt-5"

    # Turn 2: user switches model in Composer (engine.switch_model), while manager.model remains openai:gpt-5.
    engine.switch_model("anthropic:claude-sonnet-4-20250514")
    assert engine.model == "anthropic:claude-sonnet-4-20250514"
    assert manager.model == "openai:gpt-5"

    with pytest.raises(KdnaTaskBindingError) as exc_info:
        async for _ in engine.run("Turn 2 after model switch"):
            pass
    assert exc_info.value.code == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    # Zero outbound model calls after model switch!
    assert len(provider.calls) == 1


@requires_cli
def test_p1_1_empty_target_fails_closed_for_protected_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty expected provider/model must fail closed with KDNA_TASK_PROTECTED_TARGET_REQUIRED everywhere."""
    from coworker.task_judgment import KdnaTaskBindingError, _target_matches

    # Direct unit verification of _target_matches fail-closed behavior on empty targets.
    assert _target_matches("openai", "gpt-5", None, None) is False
    assert _target_matches("openai", "gpt-5", "", "") is False
    assert _target_matches("openai", "gpt-5", "openai", "") is False
    assert _target_matches("openai", "gpt-5", "", "gpt-5") is False
    assert _target_matches("openai", "gpt-5", "openai", "gpt-5") is True

    library = KdnaLibrary(tmp_path / "kdna-lib")
    keystore = InMemoryKeyStore()
    work_root = tmp_path / "protection-work"
    protection = KdnaProtectionService(library, key_store=keystore, work_root=work_root)
    created = protection.create_personal(
        {
            "id": "p1-1-empty-target",
            "title": "Private Rule",
            "summary": "Summary",
            "domain": "private",
            "relation": "mine",
            "version": "1.0",
            "issues": [
                {
                    "id": "rule-empty",
                    "question": "Q?",
                    "judgment": "Apply rule.",
                    "why": "Reason.",
                    "conditions": "always",
                    "source": "notes",
                    "answer_kind": "guidance",
                }
            ],
        },
        language="zh",
        recovery=True,
        visibility="hidden",
        label="P1-1 Rule",
        now="2026-11-30T00:00:00Z",
    )
    assert created["ok"] is True

    monkeypatch.setattr(
        "coworker.tools.kdna_protection.KdnaProtectionService",
        lambda lib=None, **kw: KdnaProtectionService(
            lib or library, key_store=keystore, work_root=work_root
        ),
    )

    selection = {
        "asset_id": created["asset_id"],
        "asset_version": created["version"],
        "judgment_ids": ["rule-empty"],
    }
    auth = {
        "authorized": True,
        "disclosure_acknowledged": True,
        "asset_id": created["asset_id"],
        "asset_version": created["version"],
        "asset_sha256": created["entry"]["asset_sha256"],
        "selected_judgment_ids": ["rule-empty"],
        "target_provider": "openai",
        "target_model": "gpt-5",
        "unlock_method": "device_key",
    }

    manager = _make_manager(tmp_path)
    manager._kdna_library = library
    manager.model = ""
    monkeypatch.setattr(manager, "_start_task", lambda _tid: None)
    client = TestClient(create_app(manager))

    # 1. create_desktop_task with empty manager.model -> fail closed.
    resp = client.post(
        "/v1/tasks",
        json={
            "text": "Run protected task with empty model",
            "selection": selection,
            "workspace": str(tmp_path / "workspace"),
            "protected_authorization": auth,
        },
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_REQUIRED"

    # 2. resolve_work_judgment with empty manager.model -> fail closed.
    with pytest.raises(KdnaTaskBindingError) as exc_rwj:
        manager.resolve_work_judgment(selection, None, protected_authorization=auth)
    assert exc_rwj.value.code == "KDNA_TASK_PROTECTED_TARGET_REQUIRED"

    # 3. Create task with valid model, then clear manager.model -> prepare_task_kdna_context fails closed.
    manager.model = "openai:gpt-5"
    created_resp = client.post(
        "/v1/tasks",
        json={
            "text": "Run protected task",
            "selection": selection,
            "workspace": str(tmp_path / "workspace"),
            "protected_authorization": auth,
        },
    )
    assert created_resp.status_code == 200
    tid = created_resp.json()["task"]["task_id"]

    manager.model = ""
    with pytest.raises(KdnaTaskBindingError) as exc_prep:
        manager.prepare_task_kdna_context(tid)
    assert exc_prep.value.code == "KDNA_TASK_PROTECTED_TARGET_REQUIRED"


def test_p1_3_turn_checkpoint_preview_and_rewind_enforce_assistant_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /v1/recovery/turn-checkpoints/{id}/preview & /rewind must enforce assistant_access and protected_session."""
    from coworker.super_assistant import AssistantIdentityError

    manager = _make_manager(tmp_path)
    target_a = tmp_path / "workspace" / "assistant_secret.txt"
    target_b = tmp_path / "workspace" / "project_protected.txt"
    target_a.write_text("orig-a", encoding="utf-8")
    target_b.write_text("orig-b", encoding="utf-8")

    rec_a = manager.recovery.for_session("sess-assistant-private")
    rec_a.begin_turn(turn_index=1)
    assert rec_a.snapshot(target_a, reason="pre-modification", source="write_file") is not None
    target_a.write_text("mutated-a", encoding="utf-8")

    rec_b = manager.recovery.for_session("sess-protected-project")
    rec_b.begin_turn(turn_index=1)
    assert rec_b.snapshot(target_b, reason="pre-modification", source="write_file") is not None
    target_b.write_text("mutated-b", encoding="utf-8")

    from coworker.turn_checkpoints import list_turn_checkpoints

    chk_a = list_turn_checkpoints(manager.recovery, session_id="sess-assistant-private")["checkpoints"][0][
        "turn_checkpoint_id"
    ]
    chk_b = list_turn_checkpoints(manager.recovery, session_id="sess-protected-project")["checkpoints"][0][
        "turn_checkpoint_id"
    ]

    orig_check = manager.assistant_access.check

    def fake_check(sid: str, lease=None):
        if sid == "sess-assistant-private":
            raise AssistantIdentityError("assistant_session_unavailable")
        return orig_check(sid, lease)

    monkeypatch.setattr(manager.assistant_access, "check", fake_check)
    monkeypatch.setattr(
        manager.assistant_project_runtime,
        "protected_session",
        lambda sid: sid == "sess-protected-project",
    )

    client = TestClient(create_app(manager))

    # 1. Assistant private session without valid lease -> 403 on both preview & rewind; disk unchanged.
    for suffix in ("preview", "rewind"):
        res_a = client.post(f"/v1/recovery/turn-checkpoints/{chk_a}/{suffix}")
        assert res_a.status_code == 403
        assert res_a.json()["code"] == "assistant_session_unavailable"
    assert target_a.read_text(encoding="utf-8") == "mutated-a"

    # 2. Protected project session without lease -> 403 unavailable via real access.check.
    for suffix in ("preview", "rewind"):
        res_b = client.post(f"/v1/recovery/turn-checkpoints/{chk_b}/{suffix}")
        assert res_b.status_code == 403
        assert res_b.json()["code"] == "assistant_project_session_unavailable"
    assert target_b.read_text(encoding="utf-8") == "mutated-b"

    # 3. Protected project session even when access.check passes (valid lease) -> 403 read-only.
    monkeypatch.setattr(manager.assistant_access, "check", lambda sid, lease=None: None)
    for suffix in ("preview", "rewind"):
        res_c = client.post(f"/v1/recovery/turn-checkpoints/{chk_b}/{suffix}")
        assert res_c.status_code == 403
        assert res_c.json()["code"] == "assistant_project_session_read_only"
    assert target_b.read_text(encoding="utf-8") == "mutated-b"


def test_p2_1_concurrent_confirm_proposal_prevents_toctou_and_rolls_back_on_error(tmp_path: Path) -> None:
    """Concurrent /confirm calls on one proposal must execute write at most once; failures roll back confirming."""
    import concurrent.futures
    import threading
    from coworker.kdna_feedback_loop import (
        STATUS_CONFIRMED,
        STATUS_DRAFT_PROPOSAL,
        confirm_judgment_proposal,
        get_judgment_proposal,
        propose_judgment_from_feedback,
    )

    state_dir = tmp_path / "state"
    lib = KdnaLibrary(tmp_path / "lib")
    proposed = propose_judgment_from_feedback(
        state_dir,
        task_id="task-p2-1",
        turn_id="turn-1",
        feedback_text="Always include concrete next steps at the end of status summaries.",
        library=lib,
        language="en",
    )
    assert proposed["ok"] is True
    pid = proposed["proposal"]["proposal_id"]

    # 1. A failing persistence attempt rolls status cleanly back from confirming -> draft_proposal.
    fail_res = confirm_judgment_proposal(
        pid,
        confirmed_by_user=True,
        state_dir=state_dir,
        library=lib,
        create_fn=lambda *a, **kw: {"ok": False, "code": "SIMULATED_WRITE_ERROR", "error": "boom"},
    )
    assert fail_res["ok"] is False
    assert get_judgment_proposal(state_dir, pid)["status"] == STATUS_DRAFT_PROPOSAL

    # 2. Two concurrent confirm calls race: exactly one enters create_fn and succeeds; the other gets ALREADY_FINALIZED.
    entered = threading.Event()
    release = threading.Event()
    call_count = 0
    count_lock = threading.Lock()

    def slow_create(*args, **kwargs):
        nonlocal call_count
        with count_lock:
            call_count += 1
        entered.set()
        release.wait(timeout=3.0)
        return {
            "ok": True,
            "asset_id": kwargs.get("asset_id") or "asset:work:p2-1",
            "version": "1.0.0",
            "entry": {"asset_id": "asset:work:p2-1", "version": "1.0.0"},
        }

    def run_first():
        return confirm_judgment_proposal(
            pid,
            confirmed_by_user=True,
            state_dir=state_dir,
            library=lib,
            create_fn=slow_create,
        )

    def run_second():
        assert entered.wait(timeout=3.0)
        res = confirm_judgment_proposal(
            pid,
            confirmed_by_user=True,
            state_dir=state_dir,
            library=lib,
            create_fn=slow_create,
        )
        release.set()
        return res

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_first)
        f2 = pool.submit(run_second)
        r1, r2 = f1.result(), f2.result()

    assert call_count == 1
    assert r1["ok"] is True
    assert r2["ok"] is False
    assert r2["code"] == "KDNA_PROPOSAL_ALREADY_FINALIZED"
    assert get_judgment_proposal(state_dir, pid)["status"] == STATUS_CONFIRMED


def test_p2_2_domain_id_rejects_url_unsafe_characters(tmp_path: Path) -> None:
    """Custom domain_id with /, ?, #, or traversal characters must be rejected with KDNA_DOMAIN_ID_INVALID."""
    manager = _make_manager(tmp_path)
    client = TestClient(create_app(manager))

    for bad_id in ("../escape", "foo/bar", "foo?x=1", "foo#frag", "-leading-dash", "a" * 65):
        res = client.post("/v1/kdna/domains", json={"id": bad_id, "name": f"Domain {bad_id}"})
        assert res.status_code == 400
        assert res.json()["code"] == "KDNA_DOMAIN_ID_INVALID"

    good = client.post("/v1/kdna/domains", json={"id": "domain_ok-1.a", "name": "Valid Domain"})
    assert good.status_code == 200
    assert good.json()["domain"]["id"] == "domain_ok-1.a"


def test_p2_3_deliverable_decision_checks_runtime_epoch_and_assistant_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ordinary deliverable decision must check access.runtime_epoch and x-assistant-context liveness under account_wall."""
    from coworker import account_wall

    service, pid, original, args, workspace = source_case(tmp_path)
    data_root = tmp_path / "desktop"
    shutil.copytree(service.store.root, data_root / "projects")

    manager = _make_manager(tmp_path, workspace=Path(workspace), data_dir=data_root)
    client = TestClient(create_app(manager))

    stack = client.get(f"/v1/projects/{pid}/deliverables").json()["stacks"][0]
    deliverable_id = stack["deliverable_id"]
    rev1 = stack["revisions"][0]
    payload = {
        "action": "accept",
        "revision_id": rev1["revision_id"],
        "attempt_id": rev1["attempt_id"],
        "sha256": rev1["sha256"],
        "feedback": "Epoch race check",
    }

    monkeypatch.setattr(account_wall, "wall_enabled", lambda: True)
    monkeypatch.setattr(account_wall, "request_allowed", lambda _m, _p: True)

    # 1. Dead x-assistant-context lease -> 403 account_context_changed.
    monkeypatch.setattr(manager.assistant_access, "refresh", lambda: "acct-subject-1")
    monkeypatch.setattr(manager.assistant_access, "live", lambda _lease: False)
    res_dead_ctx = client.post(
        f"/v1/projects/{pid}/deliverables/{deliverable_id}/decision",
        json=payload,
        headers={"x-assistant-context": "stale-context"},
    )
    assert res_dead_ctx.status_code == 403
    assert res_dead_ctx.json()["code"] == "account_context_changed"

    # 2. Same account relogin bumps runtime_epoch between initial check and commit-time authorize() -> 403.
    epoch_counter = {"n": 0}
    orig_refresh = manager.assistant_access.refresh

    def bumping_refresh():
        epoch_counter["n"] += 1
        manager.assistant_access.runtime_epoch = object()
        return "acct-subject-1"

    monkeypatch.setattr(manager.assistant_access, "refresh", bumping_refresh)
    monkeypatch.setattr(manager.assistant_access, "live", lambda _lease: True)
    res_epoch = client.post(
        f"/v1/projects/{pid}/deliverables/{deliverable_id}/decision",
        json=payload,
    )
    assert res_epoch.status_code == 403
    assert res_epoch.json()["code"] == "account_context_changed"
    assert epoch_counter["n"] >= 2
    monkeypatch.setattr(manager.assistant_access, "refresh", orig_refresh)


# ---------------------------------------------------------------------------
# Batch 2 End-to-End Integration Smoke Tests (real create_app + TestClient)
# ---------------------------------------------------------------------------


def test_batch2_workspace_safe_routes_and_protected_session_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET/POST /v1/workspace-safe toggles ordinary sessions cleanly and refuses protected assistant sessions (403)."""
    from coworker.super_assistant import AssistantIdentityError
    from coworker.workspace_safe import detect_engine_profile

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    manager = _make_manager(tmp_path, workspace=ws)

    # Seed an ordinary engine + a scheduled __run__ engine + a protected session marker.
    ordinary_eng = manager.get_engine("sess-ordinary-ws-safe", agent="cowork", workspace=str(ws))
    assert ordinary_eng is not None
    run_eng = manager.get_engine("__run__sched-1", agent="cowork", workspace=str(ws))
    assert run_eng is not None
    assert detect_engine_profile(ordinary_eng) in (None, "standard")

    orig_check = manager.assistant_access.check

    def fake_check(sid: str, lease=None):
        if sid == "sess-assistant-ws-locked":
            raise AssistantIdentityError("assistant_session_unavailable")
        return orig_check(sid, lease)

    monkeypatch.setattr(manager.assistant_access, "check", fake_check)
    monkeypatch.setattr(
        manager.assistant_project_runtime,
        "protected_session",
        lambda sid: sid == "sess-protected-ws-readonly",
    )

    client = TestClient(create_app(manager))

    # 1. Default global GET returns standard.
    r_init = client.get("/v1/workspace-safe")
    assert r_init.status_code == 200
    assert r_init.json()["profile"] == "standard"

    # 2. Global POST switches ordinary live engine to workspace_safe, persists config, skips __run__.
    r_on = client.post("/v1/workspace-safe", json={"profile": "workspace_safe", "persist": True})
    assert r_on.status_code == 200, r_on.text
    assert r_on.json()["profile"] == "workspace_safe"
    assert detect_engine_profile(ordinary_eng) == "workspace_safe"
    assert detect_engine_profile(run_eng) in (None, "standard")

    # 3. Cold-started ordinary engine inherits persisted workspace_safe automatically.
    cold_eng = manager.get_engine("sess-ordinary-cold-start", agent="cowork", workspace=str(ws))
    assert cold_eng is not None
    assert detect_engine_profile(cold_eng) == "workspace_safe"

    # 4. Protected assistant session without lease -> 403 on GET & POST (both query & body).
    assert client.get("/v1/workspace-safe?session_id=sess-assistant-ws-locked").status_code == 403
    r_lock = client.post(
        "/v1/workspace-safe",
        json={"profile": "workspace_safe", "session_id": "sess-assistant-ws-locked"},
    )
    assert r_lock.status_code == 403
    assert r_lock.json()["code"] == "assistant_session_unavailable"

    # 5. Protected project session even with valid access.check -> 403 read-only.
    monkeypatch.setattr(manager.assistant_access, "check", lambda sid, lease=None: None)
    r_ro = client.post(
        "/v1/workspace-safe",
        json={"profile": "workspace_safe", "session_id": "sess-protected-ws-readonly"},
    )
    assert r_ro.status_code == 403
    assert r_ro.json()["code"] == "assistant_project_session_read_only"

    # 6. P1-3: Internal __run__* automation session -> 403 read-only & engine untouched.
    r_run = client.post(
        "/v1/workspace-safe",
        json={"profile": "workspace_safe", "session_id": "__run__sched-1", "persist": False},
    )
    assert r_run.status_code == 403
    assert r_run.json()["code"] == "internal_session_read_only"
    assert detect_engine_profile(run_eng) in (None, "standard")
    assert run_eng.permissions.sandbox_auto_write is False

    # 7. P1-3: Assistant-bound session even with valid lease (access.check passes) -> 403 & engine untouched.
    asst_eng = manager.get_engine("sess-assistant-bound-ws", agent="cowork", workspace=str(ws))
    assert asst_eng is not None
    # Reset back to standard in case global persisted config enabled it above.
    from coworker.workspace_safe import apply_workspace_safe_to_engine

    apply_workspace_safe_to_engine(asst_eng, "standard")
    monkeypatch.setattr(
        manager.assistant_access,
        "binding",
        lambda sid: "assistant-owner-1" if sid == "sess-assistant-bound-ws" else None,
    )
    r_asst_bound = client.post(
        "/v1/workspace-safe",
        json={"profile": "workspace_safe", "session_id": "sess-assistant-bound-ws", "persist": False},
    )
    assert r_asst_bound.status_code == 403
    assert r_asst_bound.json()["code"] == "assistant_session_workspace_safe_forbidden"
    assert detect_engine_profile(asst_eng) == "standard"
    assert asst_eng.permissions.sandbox_auto_write is False


def test_batch2_office_preview_routes_and_protected_session_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /v1/files/office-preview renders real .docx/.pptx with private headers and rejects unleased protected sessions (403)."""
    import json
    import zipfile
    from coworker.super_assistant import AssistantIdentityError

    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    manager = _make_manager(tmp_path, workspace=ws)

    # Create minimal real .docx and .pptx files inside the workspace.
    docx_path = ws / "brief.docx"
    with zipfile.ZipFile(docx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
            "<w:r><w:t>Batch 2 Brief</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Safe office preview body.</w:t></w:r></w:p>"
            "</w:body></w:document>",
        )

    pptx_path = ws / "deck.pptx"
    with zipfile.ZipFile(pptx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
            ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r>"
            "<a:t>Slide One Headline</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
        )

    # Create a real ordinary session bound to `ws`.
    eng = manager.get_engine("sess-office-normal", agent="cowork", workspace=str(ws))
    assert eng is not None
    manager.persist_session("sess-office-normal")

    orig_check = manager.assistant_access.check

    def fake_check(sid: str, lease=None):
        if sid == "sess-office-protected":
            raise AssistantIdentityError("assistant_session_unavailable")
        return orig_check(sid, lease)

    monkeypatch.setattr(manager.assistant_access, "check", fake_check)

    client = TestClient(create_app(manager))

    r_docx = client.get("/v1/files/office-preview", params={"path": "brief.docx", "session_id": "sess-office-normal"})
    assert r_docx.status_code == 200, r_docx.text
    assert r_docx.headers.get("cache-control") == "private, no-store"
    assert r_docx.headers.get("x-content-type-options") == "nosniff"
    body_docx = r_docx.json()
    assert body_docx["ok"] is True
    assert body_docx["kind"] == "docx"
    assert "Batch 2 Brief" in json.dumps(body_docx, ensure_ascii=False)

    r_pptx = client.get("/v1/files/office-preview", params={"path": "deck.pptx", "session_id": "sess-office-normal"})
    assert r_pptx.status_code == 200, r_pptx.text
    body_pptx = r_pptx.json()
    assert body_pptx["ok"] is True
    assert body_pptx["kind"] == "pptx"
    assert "Slide One Headline" in json.dumps(body_pptx, ensure_ascii=False)

    # Protected session without lease -> 403 before touching file content.
    r_denied = client.get(
        "/v1/files/office-preview",
        params={"path": "brief.docx", "session_id": "sess-office-protected"},
    )
    assert r_denied.status_code == 403
    assert r_denied.json()["code"] == "assistant_session_unavailable"


@requires_cli
def test_batch2_account_callback_and_session_turn_protected_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /account/callback is tokenless-reachable; /verify scope='session_turn' allows non-default model & fails closed on empty target."""
    from coworker import account_wall

    monkeypatch.setenv("COWORKER_API_TOKEN", "test-sidecar-secret-token")
    manager = _make_manager(tmp_path)
    manager.model = "openai:gpt-5"
    sentinel = "BATCH2-SESSION-TURN-SECRET-8841"
    library = KdnaLibrary(tmp_path / "kdna-lib")
    keystore = InMemoryKeyStore()
    work_root = tmp_path / "protection-work"
    protection = KdnaProtectionService(library, key_store=keystore, work_root=work_root)
    created = protection.create_personal(
        {
            "id": "batch2-session-turn-secret",
            "title": "Batch 2 Personal Rule",
            "summary": "Preflight rule",
            "domain": "private",
            "relation": "mine",
            "version": "1.0",
            "issues": [
                {
                    "id": "rule-turn",
                    "question": "What rule governs this turn?",
                    "judgment": f"Always apply {sentinel}.",
                    "why": "Keep explicit model binding.",
                    "conditions": "always",
                    "source": "owner notes",
                    "answer_kind": "guidance",
                }
            ],
        },
        language="zh",
        recovery=True,
        visibility="hidden",
        label="Batch 2 Protected",
        now="2026-11-30T00:00:00Z",
    )
    assert created["ok"] is True
    entry = created["entry"]
    spec = {
        "asset_id": entry["asset_id"],
        "asset_version": entry["version"],
        "judgment_ids": ["rule-turn"],
    }
    manager._kdna_library = library
    monkeypatch.setattr(
        "coworker.server.protected_task_routes.KdnaProtectionService",
        lambda lib=None, **kw: KdnaProtectionService(
            lib or library, key_store=keystore, work_root=work_root
        ),
    )
    monkeypatch.setattr(
        "coworker.tools.kdna_protection.KdnaProtectionService",
        lambda lib=None, **kw: KdnaProtectionService(
            lib or library, key_store=keystore, work_root=work_root
        ),
    )

    client = TestClient(create_app(manager))

    # 1. GET /account/callback is reachable without sidecar token (returns browser HTML page, never 401/404).
    cb_res = client.get("/account/callback", params={"error": "access_denied", "state": "unknown-state"})
    assert cb_res.status_code == 400
    assert "text/html" in cb_res.headers.get("content-type", "")
    # Verify protected API routes still require sidecar token.
    assert client.get("/v1/workspace-safe").status_code == 401

    # Account readiness reports clean structured metadata with zero secrets.
    readiness = account_wall.account_readiness()
    assert readiness["contract"]["app_id"] in {"kdnawork", "kdna-work"}
    assert "domestic" in readiness["regions"] and "overseas" in readiness["regions"]
    assert "offline_pins" in readiness["regions"]["domestic"]

    auth_headers = {"X-Kdna-Work-Token": "test-sidecar-secret-token"}

    # 2. scope="session_turn" fails closed on empty target.
    empty_res = client.post(
        "/v1/tasks/protected-authorization/verify",
        headers=auth_headers,
        json={
            "selection": spec,
            "scope": "session_turn",
            "target_provider": "",
            "target_model": "",
            "protected_authorization": {
                "authorized": True,
                "disclosure_acknowledged": True,
                "asset_id": spec["asset_id"],
                "asset_version": spec["asset_version"],
                "asset_sha256": entry["asset_sha256"],
                "selected_judgment_ids": list(spec["judgment_ids"]),
                "target_provider": "anthropic",
                "target_model": "claude-sonnet-4-20250514",
                "unlock_method": "device_key",
            },
        },
    )
    assert empty_res.status_code == 400
    assert empty_res.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_REQUIRED"

    # 3. scope="session_turn" succeeds for explicit Composer-selected non-default model (anthropic),
    #    while default scope ("desktop_task") still enforces manager.model (openai:gpt-5).
    non_default_auth = {
        "authorized": True,
        "disclosure_acknowledged": True,
        "asset_id": spec["asset_id"],
        "asset_version": spec["asset_version"],
        "asset_sha256": entry["asset_sha256"],
        "selected_judgment_ids": list(spec["judgment_ids"]),
        "target_provider": "anthropic",
        "target_model": "claude-sonnet-4-20250514",
        "unlock_method": "device_key",
    }
    desktop_blocked = client.post(
        "/v1/tasks/protected-authorization/verify",
        headers=auth_headers,
        json={
            "selection": spec,
            "target_provider": "anthropic",
            "target_model": "claude-sonnet-4-20250514",
            "protected_authorization": non_default_auth,
        },
    )
    assert desktop_blocked.status_code == 400
    assert desktop_blocked.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"

    turn_ok = client.post(
        "/v1/tasks/protected-authorization/verify",
        headers=auth_headers,
        json={
            "selection": spec,
            "scope": "session_turn",
            "target_provider": "anthropic",
            "target_model": "claude-sonnet-4-20250514",
            "protected_authorization": non_default_auth,
        },
    )
    assert turn_ok.status_code == 200, turn_ok.text
    turn_body = turn_ok.json()
    assert turn_body["ok"] is True
    assert turn_body["verified"] is True
    assert turn_body["scope"] == "session_turn"
    assert turn_body["protected_authorization"]["target_provider"] == "anthropic"
    assert turn_body["protected_authorization"]["target_model"] == "claude-sonnet-4-20250514"
    assert sentinel not in turn_ok.text
    assert created["recovery_code"] not in turn_ok.text
