"""Single-task explicit authorization tests for personal encrypted .kdna assets.

Covers:
* Fail-closed refusal on missing authorization, unacknowledged disclosure,
  asset/selection/target mismatches, wrong recovery code/password, and missing
  or locked Keychain entries — always with 0 model calls.
* Ephemeral in-memory decryption + compact human projection via
  ``task_judgment_human.render_human_text``.
* 0600 ephemeral private temp file wipe-and-unlink guarantee in ``finally``.
* Zero plaintext & zero secret persistence across the entire state directory,
  library index, work root, HTTP responses, and Python logs.
* Cold-restart auditability of the sanitized cryptographic receipt in
  ``tasks.json`` and ``task_detail_view``.
* Standalone ``protected_task_routes`` preview & verify endpoints.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.agent import build_engine
from coworker.agents.chat import chat_agent
from coworker.permissions import Mode
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server.protected_task_routes import register_protected_task_routes
from coworker.task_judgment import (
    HUMAN_BLOCK_FORMAT,
    KdnaTaskBindingError,
    binding_detail,
    build_selected_binding,
    context_from_binding,
    prepare_selected_binding,
    resolve_target_model,
    task_context,
    validate_binding,
    verify_selected,
)
from coworker.tasks import DispatchedTaskStore, task_detail_view
from coworker.tools import kdna_native
from coworker.tools.kdna_authoring import create_from_draft
from coworker.tools.kdna_library import KdnaLibrary
from coworker.tools.kdna_protection import (
    SERVICE,
    InMemoryKeyStore,
    KdnaProtectionService,
)

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
requires_cli = pytest.mark.skipif(
    not REAL_CLI, reason="protected task tests require COWORKER_KDNA_CLI_JS"
)
NOW = "2026-11-30T00:00:00Z"

SENTINELS = (
    "PRIVATE-TITLE-SENTINEL-9x4",
    "PRIVATE-SUMMARY-SENTINEL-9x4",
    "PRIVATE-QUESTION-SENTINEL-9x4",
    "PRIVATE-JUDGMENT-SENTINEL-9x4",
    "PRIVATE-WHY-SENTINEL-9x4",
    "PRIVATE-SOURCE-SENTINEL-9x4",
)


class FakeKeyStore(InMemoryKeyStore):
    def __init__(self) -> None:
        super().__init__()
        self.fail_get = False

    def get(self, service: str, account: str):
        if self.fail_get:
            raise RuntimeError("keychain locked")
        return super().get(service, account)


class CountingProvider(ProviderClient):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append({"model": model, "messages": copy.deepcopy(messages)})
        return AssistantTurn(text="completed")

    def capabilities(self, model):
        return ModelCapabilities()


def _protected_draft() -> dict[str, Any]:
    return {
        "id": "personal-task-auth-draft",
        "title": SENTINELS[0],
        "summary": SENTINELS[1],
        "domain": "private-work",
        "relation": "mine",
        "version": "1.0",
        "issues": [
            {
                "id": "rule-alpha",
                "question": SENTINELS[2],
                "judgment": SENTINELS[3],
                "why": SENTINELS[4],
                "conditions": "internal private advisory",
                "source": SENTINELS[5],
                "answer_kind": "guidance",
            },
            {
                "id": "rule-beta",
                "question": "Secondary private check?",
                "judgment": "Always verify boundaries first.",
                "why": "Avoid irreversible commitments.",
                "conditions": "internal",
                "source": "notes",
                "answer_kind": "guidance",
            },
        ],
    }


def _make_protected_env(tmp_path: Path, *, recovery: bool = True):
    library = KdnaLibrary(tmp_path / "library")
    store = FakeKeyStore()
    service = KdnaProtectionService(
        library, key_store=store, work_root=tmp_path / "work"
    )
    created = service.create_personal(
        _protected_draft(),
        language="zh",
        recovery=recovery,
        visibility="hidden",
        label="我的加密工作判断",
        now=NOW,
    )
    assert created["ok"] is True, created
    entry = created["entry"]
    spec = {
        "asset_id": created["asset_id"],
        "asset_version": created["version"],
        "judgment_ids": ["rule-alpha"],
    }
    return library, store, service, created, entry, spec


def _auth_payload(
    spec: dict[str, Any],
    entry: dict[str, Any],
    *,
    target_provider: str = "openai",
    target_model: str = "gpt-4o",
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "authorized": True,
        "disclosure_acknowledged": True,
        "asset_id": spec["asset_id"],
        "asset_version": spec["asset_version"],
        "asset_sha256": entry["asset_sha256"],
        "selected_judgment_ids": list(spec["judgment_ids"]),
        "target_provider": target_provider,
        "target_model": target_model,
        "unlock_method": "device_key",
    }
    payload.update(overrides)
    return payload


def _scan_dir_for_leaks(root: Path, secrets_to_forbid: tuple[str, ...]) -> list[str]:
    hits: list[str] = []
    if not root.exists():
        return hits
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        raw = path.read_bytes().decode("latin-1", errors="ignore")
        for needle in secrets_to_forbid:
            if needle and needle in raw:
                hits.append(f"{path}: leaked {needle!r}")
    return hits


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


def test_resolve_target_model_parses_provider_prefixes():
    assert resolve_target_model("openai:gpt-4o") == ("openai", "gpt-4o")
    assert resolve_target_model("anthropic:claude-3-7-sonnet") == ("anthropic", "claude-3-7-sonnet")
    assert resolve_target_model("gpt-4o") == ("openai", "gpt-4o")
    assert resolve_target_model("gpt-4o", provider="openai") == ("openai", "gpt-4o")
    assert resolve_target_model("openai:gpt-4o", provider="openai") == ("openai", "gpt-4o")
    assert resolve_target_model("") == ("", "")


def test_ephemeral_private_file_uses_0600_and_wipes_in_finally(tmp_path):
    library = KdnaLibrary(tmp_path / "library")
    service = KdnaProtectionService(
        library, key_store=FakeKeyStore(), work_root=tmp_path / "work"
    )
    secret_bytes = "EPHEMERAL-PLAINTEXT-SENTINEL-0600"
    observed_path: Path | None = None

    with service.ephemeral_private_file(secret_bytes, suffix=".json") as temp_path:
        observed_path = temp_path
        assert temp_path.is_file()
        assert stat.S_IMODE(temp_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(temp_path.parent.stat().st_mode) == 0o700
        assert temp_path.read_text(encoding="utf-8") == secret_bytes

    assert observed_path is not None and not observed_path.exists()
    assert list((tmp_path / "work").iterdir()) == []

    # Exception inside context must still wipe and remove the file cleanly.
    with pytest.raises(RuntimeError, match="boom"):
        with service.ephemeral_private_file(secret_bytes, suffix=".kdna") as failing_path:
            observed_path = failing_path
            assert stat.S_IMODE(failing_path.stat().st_mode) == 0o600
            raise RuntimeError("boom")

    assert not observed_path.exists()
    assert list((tmp_path / "work").iterdir()) == []


def test_validate_binding_enforces_sanitized_protected_receipt():
    digest = "sha256:" + "a" * 64
    valid = {
        "schema": 1,
        "mode": "selected",
        "explicit": True,
        "created_at": NOW,
        "selection": {"asset_id": "asset:work:test", "asset_version": "1.0.0", "judgment_ids": ["j1"]},
        "asset": {
            "asset_id": "asset:work:test",
            "version": "1.0.0",
            "title": "Personal judgment",
            "state": "enabled",
            "asset_sha256": digest,
        },
        "read": {
            "channel": "protected",
            "kind": "protected_read",
            "status": "ready",
            "tuple": {},
            "snapshot_id": "section-snapshot:1",
            "receipt": {"receipt_id": "retained-receipt:1"},
            "budget": {},
            "diagnostics": [],
            "body_bytes": 100,
            "asset_sha256": digest,
        },
        "hashes": {
            "content_sha256": digest,
            "prepared_block_sha256": digest,
            "bytes": 100,
            "format": HUMAN_BLOCK_FORMAT,
        },
        "protected_authorization": {
            "authorization_receipt_id": "protected-auth:1234",
            "authorized": True,
            "disclosure_acknowledged": True,
            "authorized_at": NOW,
            "protected_asset_sha256": digest,
            "selected_judgment_ids": ["j1"],
            "target_provider": "openai",
            "target_model": "gpt-4o",
            "unlock_method": "device_key",
            "plaintext_persisted": False,
        },
        "attempts": [],
    }
    validate_binding(valid)

    bad_cases = [
        # Plaintext persisted must always be false
        {**valid, "protected_authorization": {**valid["protected_authorization"], "plaintext_persisted": True}},
        # Extra secret keys must be rejected
        {**valid, "protected_authorization": {**valid["protected_authorization"], "password": "secret"}},
        {**valid, "protected_authorization": {**valid["protected_authorization"], "recovery_code": "AAAA-BBBB"}},
        # Unacknowledged disclosure or unauthorized
        {**valid, "protected_authorization": {**valid["protected_authorization"], "disclosure_acknowledged": False}},
        {**valid, "protected_authorization": {**valid["protected_authorization"], "authorized": False}},
        # Digest mismatch
        {**valid, "protected_authorization": {**valid["protected_authorization"], "protected_asset_sha256": "sha256:" + "b" * 64}},
        # Judgment selection mismatch
        {**valid, "protected_authorization": {**valid["protected_authorization"], "selected_judgment_ids": ["j2"]}},
        # Invalid unlock method
        {**valid, "protected_authorization": {**valid["protected_authorization"], "unlock_method": "magic"}},
    ]
    for bad in bad_cases:
        with pytest.raises(ValueError, match="invalid_task_judgment_binding"):
            validate_binding(bad)


@requires_cli
def test_fail_closed_matrix_blocks_decryption_and_model_calls(tmp_path, monkeypatch):
    library, store, service, created, entry, spec = _make_protected_env(tmp_path)
    provider = CountingProvider()
    host_calls = 0
    real_run_host = service._run_host

    def spy_host(req):
        nonlocal host_calls
        host_calls += 1
        return real_run_host(req)

    monkeypatch.setattr(service, "_run_host", spy_host)

    # 1. Missing protected_authorization -> fail closed, 0 host calls, 0 model calls
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(spec, library, protection_service=service)
    assert exc.value.code == "KDNA_TASK_SELECTION_PROTECTED_UNSUPPORTED"
    assert exc.value.detail.get("authorization_required") is True
    assert host_calls == 0

    # 2. authorized=False -> fail closed
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(spec, entry, authorized=False),
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o",
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_AUTHORIZATION_REQUIRED"
    assert host_calls == 0

    # 3. disclosure_acknowledged=False -> fail closed
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(spec, entry, disclosure_acknowledged=False),
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o",
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_DISCLOSURE_REQUIRED"
    assert host_calls == 0

    # 4. Target provider/model mismatch at creation -> fail closed
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(spec, entry, target_provider="openai", target_model="gpt-4o"),
            protection_service=service,
            target_provider="anthropic",
            target_model="claude-3-7-sonnet",
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    assert host_calls == 0

    # 5. Asset digest mismatch -> fail closed
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(spec, entry, asset_sha256="sha256:" + "0" * 64),
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o",
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_ASSET_MISMATCH"
    assert host_calls == 0

    # 6. Judgment selection mismatch -> fail closed
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(spec, entry, selected_judgment_ids=["rule-beta"]),
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o",
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_SELECTION_MISMATCH"
    assert host_calls == 0

    # 7. Missing target_model -> fail closed
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(spec, entry, target_model=""),
            protection_service=service,
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_TARGET_REQUIRED"
    assert host_calls == 0

    # 8. Locked Keychain -> fail closed (never silently decrypts, 0 model calls)
    store.fail_get = True
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(spec, entry),
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o",
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_UNLOCK_FAILED"
    assert host_calls == 0
    store.fail_get = False

    # 9. Wrong recovery code -> fail closed, secret never echoed in error
    wrong_code = "WRON-GCOD-E123-4567"
    with pytest.raises(KdnaTaskBindingError) as exc:
        prepare_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(
                spec,
                entry,
                unlock_method="recovery_code",
                recovery_code=wrong_code,
            ),
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o",
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_UNLOCK_FAILED"
    assert wrong_code not in json.dumps(exc.value.as_dict(), ensure_ascii=False)
    assert provider.calls == []


@requires_cli
def test_authorized_protected_task_projects_human_context_zero_plaintext_on_disk_and_cold_restart(
    tmp_path, caplog
):
    caplog.set_level(logging.DEBUG)
    library, store, service, created, entry, spec = _make_protected_env(tmp_path)
    recovery_code = created["recovery_code"]
    device_key = store.get(SERVICE, f"{created['asset_id']}@{created['version']}:slot0")
    assert recovery_code and device_key

    auth = _auth_payload(
        spec,
        entry,
        target_provider="openai",
        target_model="gpt-4o",
        unlock_method="device_key",
    )
    binding, prepared = prepare_selected_binding(
        spec,
        library,
        protected_authorization=auth,
        protection_service=service,
        target_provider="openai",
        target_model="gpt-4o",
    )

    # Compact human projection via task_judgment_human.render_human_text
    assert binding["hashes"]["format"] == HUMAN_BLOCK_FORMAT
    assert "<task-judgment-context>" in prepared["block"]
    assert SENTINELS[3] in prepared["block"]
    assert SENTINELS[2] in prepared["block"]
    assert "sha256:" + hashlib.sha256(prepared["block"].encode("utf-8")).hexdigest() == (
        binding["hashes"]["prepared_block_sha256"]
    )

    # Sanitized cryptographic receipt in persisted binding
    receipt = binding["protected_authorization"]
    assert receipt["authorization_receipt_id"].startswith("protected-auth:")
    assert receipt["authorized"] is True
    assert receipt["disclosure_acknowledged"] is True
    assert receipt["authorized_at"]
    assert receipt["protected_asset_sha256"] == entry["asset_sha256"]
    assert receipt["selected_judgment_ids"] == ["rule-alpha"]
    assert receipt["target_provider"] == "openai"
    assert receipt["target_model"] == "gpt-4o"
    assert receipt["unlock_method"] == "device_key"
    assert receipt["plaintext_persisted"] is False
    assert "content" not in _all_keys(binding)
    assert "envelope" not in _all_keys(binding)
    assert "password" not in _all_keys(binding)
    assert "recovery_code" not in _all_keys(binding)

    # Persist into tasks.json (state dir)
    state_dir = tmp_path / "state"
    tasks_path = state_dir / "tasks.json"
    task_store = DispatchedTaskStore(tasks_path)
    record, was_created = task_store.accept(
        task_id="tprotected001",
        text="按个人加密判断审校方案",
        device_id="",
        nonce="nonce-prot-1",
        source="desktop",
        judgment_binding=binding,
    )
    assert was_created is True

    # Build real engine context & verify model receives the exact block
    provider = CountingProvider()
    exec_ctx = task_context(
        record,
        library,
        protection_service=service,
        target_provider="openai",
        target_model="gpt-4o",
    )
    assert exec_ctx is not None
    assert exec_ctx["block"] == prepared["block"]
    assert exec_ctx["meta"]["protected"] is True
    assert exec_ctx["meta"]["plaintext_persisted"] is False
    assert exec_ctx["meta"]["target_provider"] == "openai"
    assert exec_ctx["meta"]["target_model"] == "gpt-4o"

    ws = tmp_path / "ws"
    ws.mkdir()
    engine = build_engine(
        agent=chat_agent(),
        workspace=ws,
        model="gpt-4o",
        mode=Mode.AUTO,
        provider=provider,
        kdna_task_context=exec_ctx,
    )
    assert engine.kdna_active["protected"] is True
    assert engine.kdna_active["authorization_receipt_id"] == receipt["authorization_receipt_id"]

    # Target model drift at execution time -> 100% fail-closed, 0 model calls!
    with pytest.raises(KdnaTaskBindingError) as drift:
        task_context(
            record,
            library,
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o-mini",
        )
    assert drift.value.code == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    with pytest.raises(KdnaTaskBindingError) as provider_drift:
        context_from_binding(
            binding,
            library,
            protection_service=service,
            target_provider="anthropic",
            target_model="claude-3-7-sonnet",
        )
    assert provider_drift.value.code == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    assert provider.calls == []

    # ZERO plaintext or secret residue anywhere on disk or in logs
    forbidden = (*SENTINELS, recovery_code, device_key)
    assert _scan_dir_for_leaks(state_dir, forbidden) == []
    assert _scan_dir_for_leaks(tmp_path / "library", forbidden) == []
    assert _scan_dir_for_leaks(tmp_path / "work", forbidden) == []
    assert list((tmp_path / "work").iterdir()) == []
    for needle in forbidden:
        assert needle not in caplog.text, f"leaked {needle!r} into logs"

    # Cold restart: reload tasks.json, library, and protection service from scratch
    cold_store = DispatchedTaskStore(tasks_path)
    reloaded = cold_store.get("tprotected001")
    assert reloaded is not None
    detail = task_detail_view(reloaded)
    assert detail["judgment"]["mode"] == "selected"
    assert detail["judgment"]["protected"] is True
    cold_receipt = detail["judgment"]["protected_authorization"]
    assert cold_receipt == receipt
    assert cold_receipt["plaintext_persisted"] is False

    cold_library = KdnaLibrary(tmp_path / "library")
    cold_service = KdnaProtectionService(
        cold_library, key_store=store, work_root=tmp_path / "work-cold"
    )
    cold_block, cold_meta, _ = verify_selected(
        reloaded.judgment_binding,
        cold_library,
        protection_service=cold_service,
        target_provider="openai",
        target_model="gpt-4o",
    )
    assert cold_block == prepared["block"]
    assert cold_meta["authorization_receipt_id"] == receipt["authorization_receipt_id"]
    assert _scan_dir_for_leaks(tmp_path / "work-cold", forbidden) == []


@requires_cli
def test_recovery_code_authorized_task_never_persists_code_and_refuses_silent_reread(tmp_path):
    library, store, service, created, entry, spec = _make_protected_env(tmp_path, recovery=True)
    recovery_code = created["recovery_code"]
    assert recovery_code

    auth = _auth_payload(
        spec,
        entry,
        target_provider="anthropic",
        target_model="claude-3-7-sonnet",
        unlock_method="recovery_code",
        recovery_code=recovery_code,
    )
    binding, prepared = prepare_selected_binding(
        spec,
        library,
        protected_authorization=auth,
        protection_service=service,
        target_provider="anthropic",
        target_model="claude-3-7-sonnet",
    )
    assert binding["protected_authorization"]["unlock_method"] == "recovery_code"
    assert binding["protected_authorization"]["plaintext_persisted"] is False
    assert recovery_code not in json.dumps(binding, ensure_ascii=False)
    assert recovery_code not in json.dumps(binding_detail(binding), ensure_ascii=False)

    # Without re-supplying the transient recovery code, execution MUST fail closed
    with pytest.raises(KdnaTaskBindingError) as missing_cred:
        verify_selected(
            binding,
            library,
            protection_service=service,
            target_provider="anthropic",
            target_model="claude-3-7-sonnet",
        )
    assert missing_cred.value.code == "KDNA_TASK_PROTECTED_CREDENTIAL_REQUIRED"

    # Re-supplying the transient recovery code in memory succeeds and matches hashes
    block, _, _ = verify_selected(
        binding,
        library,
        protection_service=service,
        target_provider="anthropic",
        target_model="claude-3-7-sonnet",
        credential={"recovery_code": recovery_code},
    )
    assert block == prepared["block"]


@requires_cli
def test_public_asset_rejects_protected_authorization(tmp_path):
    library = KdnaLibrary(tmp_path / "library")
    created = create_from_draft(
        {
            "id": "public-check",
            "title": "Public Asset",
            "summary": "Public summary",
            "domain": "work",
            "relation": "mine",
            "version": "1.0",
            "issues": [{
                "id": "pub1",
                "question": "Q?",
                "judgment": "J.",
                "why": "W.",
                "conditions": "internal",
                "source": "draft",
            }],
        },
        language="zh",
        library=library,
        now=NOW,
    )
    assert created["ok"] is True
    spec = {
        "asset_id": created["asset_id"],
        "asset_version": created["version"],
        "judgment_ids": ["pub1"],
    }
    with pytest.raises(KdnaTaskBindingError) as exc:
        build_selected_binding(
            spec,
            library,
            protected_authorization=_auth_payload(spec, created["entry"]),
        )
    assert exc.value.code == "KDNA_TASK_PROTECTED_ASSET_NOT_PROTECTED"


@requires_cli
def test_protected_task_routes_preview_and_verify(tmp_path, monkeypatch):
    library, store, service, created, entry, spec = _make_protected_env(tmp_path)
    recovery_code = created["recovery_code"]
    device_key = store.get(SERVICE, f"{created['asset_id']}@{created['version']}:slot0")
    manager = SimpleNamespace(model="anthropic:claude-3-7-sonnet", provider=SimpleNamespace(_default="openai"))

    app = FastAPI()
    register_protected_task_routes(
        app,
        manager,
        library=library,
        protection_service=service,
    )
    client = TestClient(app)

    # Preview must NEVER invoke decryption host
    real_host = service._run_host
    host_calls = 0

    def spy_host(req):
        nonlocal host_calls
        host_calls += 1
        return real_host(req)

    monkeypatch.setattr(service, "_run_host", spy_host)

    preview = client.post(
        "/v1/tasks/protected-authorization/preview",
        json={"selection": spec},
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["ok"] is True
    assert preview_body["target_provider"] == "anthropic"
    assert preview_body["target_model"] == "claude-3-7-sonnet"
    assert preview_body["asset"]["asset_sha256"] == entry["asset_sha256"]
    assert preview_body["unlock"]["device_key_available"] is True
    assert preview_body["disclosure"]["plaintext_persisted"] is False
    assert host_calls == 0
    for secret in (*SENTINELS, recovery_code, device_key):
        assert secret not in preview.text

    # Verify fails closed on missing authorization
    missing = client.post(
        "/v1/tasks/protected-authorization/verify",
        json={"selection": spec},
    )
    assert missing.status_code == 400
    assert missing.json()["code"] == "KDNA_TASK_PROTECTED_AUTHORIZATION_REQUIRED"
    assert host_calls == 0

    # Verify fails closed when authorization targets a different model than manager.model
    wrong_target = client.post(
        "/v1/tasks/protected-authorization/verify",
        json={
            "selection": spec,
            "protected_authorization": _auth_payload(
                spec, entry, target_provider="openai", target_model="gpt-4o"
            ),
        },
    )
    assert wrong_target.status_code == 400
    assert wrong_target.json()["code"] == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    assert host_calls == 0

    # Verify succeeds with matching target and explicit disclosure; zero plaintext in HTTP response
    ok_resp = client.post(
        "/v1/tasks/protected-authorization/verify",
        json={
            "selection": spec,
            "protected_authorization": _auth_payload(
                spec,
                entry,
                target_provider="anthropic",
                target_model="claude-3-7-sonnet",
            ),
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    ok_body = ok_resp.json()
    assert ok_body["ok"] is True
    assert ok_body["verified"] is True
    assert ok_body["protected_authorization"]["target_provider"] == "anthropic"
    assert ok_body["protected_authorization"]["target_model"] == "claude-3-7-sonnet"
    assert ok_body["protected_authorization"]["plaintext_persisted"] is False
    assert ok_body["hashes"]["format"] == HUMAN_BLOCK_FORMAT
    for secret in (*SENTINELS, recovery_code, device_key):
        assert secret not in ok_resp.text
    assert _scan_dir_for_leaks(tmp_path / "library", (*SENTINELS, recovery_code, device_key)) == []
    assert _scan_dir_for_leaks(tmp_path / "work", (*SENTINELS, recovery_code, device_key)) == []


@requires_cli
def test_multi_asset_custom_selection_allows_authorized_protected_asset_with_domain_asset(tmp_path):
    """Multi-asset Custom selection may combine an authorized protected asset alongside a
    normal domain asset, while failing closed if per-asset authorization is missing."""
    from coworker.tools.kdna_authoring import create_from_draft

    library, store, service, created, entry, prot_spec = _make_protected_env(tmp_path)
    recovery_code = created["recovery_code"]
    device_key = store.get(SERVICE, f"{created['asset_id']}@{created['version']}:slot0")

    # Create a second non-protected domain asset in the same library.
    domain_draft = {
        "id": "domain-companion-draft",
        "title": "Domain Engineering Rules",
        "summary": "Standard domain judgment rules.",
        "domain": "engineering",
        "relation": "mine",
        "version": "1.0",
        "issues": [
            {
                "id": "domain-rule-1",
                "question": "How should pull requests be checked?",
                "judgment": "Verify tests and error boundaries before merge.",
                "why": "Prevent regressions.",
                "conditions": "all engineering PRs",
                "source": "team-handbook",
                "answer_kind": "guidance",
            }
        ],
    }
    domain_created = create_from_draft(domain_draft, language="en", library=library)
    assert domain_created["ok"] is True, domain_created
    domain_spec = {
        "asset_id": domain_created["asset_id"],
        "asset_version": domain_created["version"],
        "judgment_ids": ["domain-rule-1"],
    }
    multi_spec = {"selections": [prot_spec, domain_spec]}

    # 1. Missing protected_authorization -> fail closed!
    with pytest.raises(KdnaTaskBindingError) as missing_exc:
        prepare_selected_binding(
            multi_spec,
            library,
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o",
        )
    assert missing_exc.value.code == "KDNA_TASK_SELECTION_PROTECTED_UNSUPPORTED"

    # 2. Explicit per-asset protected_authorization -> succeeds cleanly with zero secret/plaintext residue!
    auth = _auth_payload(
        prot_spec,
        entry,
        target_provider="openai",
        target_model="gpt-4o",
        unlock_method="device_key",
    )
    binding, prepared = prepare_selected_binding(
        multi_spec,
        library,
        protected_authorization=[auth],
        protection_service=service,
        target_provider="openai",
        target_model="gpt-4o",
    )
    assert binding["mode"] == "selected"
    assert binding.get("multi") is True
    assert len(binding["items"]) == 2
    prot_item = next(it for it in binding["items"] if it["asset"]["asset_id"] == prot_spec["asset_id"])
    dom_item = next(it for it in binding["items"] if it["asset"]["asset_id"] == domain_spec["asset_id"])
    assert prot_item["protected_authorization"]["authorized"] is True
    assert prot_item["protected_authorization"]["plaintext_persisted"] is False
    assert "protected_authorization" not in dom_item
    assert "content" not in _all_keys(binding)
    assert "password" not in _all_keys(binding)
    assert "recovery_code" not in _all_keys(binding)

    # Prepared block includes both the protected rule and the domain rule.
    assert SENTINELS[3] in prepared["block"]
    assert "Verify tests and error boundaries before merge." in prepared["block"]
    assert prepared["meta"]["protected"] is True

    # Execution-time context re-verification succeeds with matching target and fails closed on drift.
    ctx = context_from_binding(
        binding,
        library,
        protection_service=service,
        target_provider="openai",
        target_model="gpt-4o",
    )
    assert ctx["block"] == prepared["block"]
    with pytest.raises(KdnaTaskBindingError) as drift_exc:
        context_from_binding(
            binding,
            library,
            protection_service=service,
            target_provider="openai",
            target_model="gpt-4o-mini",
        )
    assert drift_exc.value.code == "KDNA_TASK_PROTECTED_TARGET_MISMATCH"
    assert _scan_dir_for_leaks(tmp_path / "library", (*SENTINELS, recovery_code, device_key)) == []
    assert _scan_dir_for_leaks(tmp_path / "work", (*SENTINELS, recovery_code, device_key)) == []
