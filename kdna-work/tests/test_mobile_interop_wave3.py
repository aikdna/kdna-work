"""Wave 3 mobile companion interop & packaging hygiene verification suite.

Covers:
  1. Task judgment provenance & mid-task isolation (dispatch-time freeze across
     mid-task workspace switches during ``ask_user``, structured provenance in
     both HPKE-sealed relay completion frames and direct-body responses, zero
     ``"legacy"`` mislabeling).
  2. Pairing completeness (all 4 fields + ``desktop_fingerprint`` in invite/QR
     bundle), dual pairing ID formats (32-char hex Python relay AND 16-char
     base64url Cloudflare Worker), persistent desktop identity across normal
     restarts, proactive signed encrypted welcome/identity frame immediately on
     approval, and concise Ed25519-signed ``ask_user`` consumption receipts.
  3. Structured material-handoff envelope (validation, target conflict refusal,
     superseded-attachment rejection/stripping, stale-version refusal, and
     HPKE-sealed handoff round-trip).
  4. Updater endpoint & one-shot hygiene (``tauri.conf.json`` / ``updater.rs``)
     and cross-platform ``kdna-native-pins.json`` target declarations.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from coworker.devices import DeviceRegistry
from coworker.edge import (
    DIRECTION_TO_DESKTOP,
    DIRECTION_TO_DEVICE,
    IDENTITY_KEY_FILENAME,
    OUTCOME_ANSWERED_ELSEWHERE,
    OUTCOME_APPLIED,
    OUTCOME_EXPIRED,
    PAIRING_BUNDLE_SCHEMA,
    PAIRING_FORMAT_B64U16,
    PAIRING_FORMAT_HEX32,
    SOURCE_KIND_NONE,
    SOURCE_KIND_PHONE_SELECTED,
    SOURCE_KIND_WORKSPACE_ACTIVE,
    AskUserReceiptError,
    EdgeKeyRing,
    EdgeParty,
    JudgmentProvenanceError,
    MaterialHandoffError,
    PairingBundleError,
    SealedRefused,
    TaskJudgmentIsolationRegistry,
    TaskJudgmentProvenance,
    attach_provenance_to_direct_body,
    attach_provenance_to_relay_completion,
    build_pairing_invite_bundle,
    classify_pairing_id,
    desktop_identity_fingerprint,
    is_valid_pairing_id,
    open_content_frame,
    parse_material_handoff,
    parse_pairing_invite_bundle,
    party_from_ring,
    persisted_identity_fingerprint,
    reconcile_material_handoff,
    seal_content_frame,
    sign_ask_user_receipt,
    verify_ask_user_receipt,
    verify_welcome_identity_frame,
)
from coworker.edge.mode import EDGE_MODE_SEALED
from coworker.edge.service import EdgeService, encode_bundle
from coworker.edge.wire import is_sealed

REPO = Path(__file__).resolve().parents[1]
SHA_A = "sha256:" + "a" * 64
SHA_B = "sha256:" + "b" * 64


class _Clock:
    def __init__(self, now: float = 1_750_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _setup_sealed_pair(tmp_path: Path, *, clock: _Clock | None = None):
    clk = clock or _Clock()
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    registry = DeviceRegistry(state / "devices.json", clock=clk)
    phone_ring = EdgeKeyRing(identity_ikm=b"P" * 32, clock=clk, window_seconds=96 * 3600.0)
    bundle = encode_bundle(phone_ring.identity_public, phone_ring.primary.public)
    device = registry.register(
        device_name="Mobile Companion",
        platform="ios",
        public_key=bundle,
        account_id="acct-demo-01",
        device_id="dev-mobile-1",
    )
    service = EdgeService(
        registry=registry,
        clock=clk,
        mode=EDGE_MODE_SEALED,
        window_seconds=96 * 3600.0,
        queue_ttl_seconds=72 * 3600.0,
        task_provenance_path=state / "task_provenance.json",
    )
    return state, registry, service, phone_ring, device


# --------------------------------------------------------------------------- #
# 1. Task Judgment Provenance & Mid-Task Isolation
# --------------------------------------------------------------------------- #


def test_dispatch_freeze_isolates_running_task_from_mid_task_workspace_switches(tmp_path: Path) -> None:
    state, _reg, service, phone_ring, device = _setup_sealed_pair(tmp_path)
    clock = _Clock()

    workspace_initial = {
        "asset_id": "asset:code-review-system",
        "version": "1.0.2",
        "file_sha256": SHA_A,
        "adopted": [
            {"section": "judgments", "index": 1, "digest": "111111111111", "judgment_id": "cr:correctness"},
            {"section": "judgments", "index": 2, "digest": "222222222222", "judgment_id": "cr:boundaries"},
        ],
    }
    workspace_switched_during_ask_user = {
        "asset_id": "asset:unrelated-writing-system",
        "version": "2.0.0",
        "file_sha256": SHA_B,
        "adopted": [
            {"section": "judgments", "index": 1, "digest": "333333333333", "judgment_id": "wr:tone"},
        ],
    }

    # Freeze snapshot at mobile dispatch.
    frozen = service.freeze_task_judgment(
        "t0123456789ab",
        session_id="__task__t0123456789ab",
        workspace_active=workspace_initial,
    )
    assert frozen.provenance.source_kind == SOURCE_KIND_WORKSPACE_ACTIVE
    assert frozen.provenance.asset_id == "asset:code-review-system"
    assert frozen.provenance.version == "1.0.2"
    assert frozen.provenance.file_sha256 == SHA_A
    assert frozen.provenance.judgment_ids == ("cr:correctness", "cr:boundaries")

    # Attempting to re-freeze or resolve after a mid-task workspace switch during ask_user
    # MUST return the original dispatch-time snapshot unchanged.
    re_frozen = service.freeze_task_judgment(
        "t0123456789ab",
        session_id="__task__t0123456789ab",
        workspace_active=workspace_switched_during_ask_user,
    )
    assert re_frozen == frozen

    resolved = service.task_provenance.resolve_for_task(
        "t0123456789ab",
        current_workspace_active=workspace_switched_during_ask_user,
    )
    assert resolved == frozen.provenance

    # Verify reload from disk preserves frozen snapshot with 0o600 permissions.
    prov_file = state / "task_provenance.json"
    assert prov_file.is_file()
    if sys.platform != "win32":
        assert stat.S_IMODE(prov_file.stat().st_mode) == 0o600
    reloaded = TaskJudgmentIsolationRegistry(path=prov_file)
    assert reloaded.get("t0123456789ab") == frozen

    # Both HPKE-sealed relay completion frame AND direct-body response emit identical structured provenance.
    completion_plain = {
        "provider": "mobile",
        "kind": "inbox_item",
        "device_id": device.device_id,
        "item": {
            "item_id": "task:t0123456789ab",
            "revision": 1,
            "kind": "notification",
            "state": "resolved",
            "title_short": "已完成：代码审查",
        },
    }
    sealed_completion = service.seal_task_completion_frame(
        completion_plain,
        device.device_id,
        task_id="t0123456789ab",
        current_workspace_active=workspace_switched_during_ask_user,
    )
    assert sealed_completion is not None and is_sealed(sealed_completion)
    # Plaintext provenance must not leak outside ciphertext on the relay wire.
    assert "asset:code-review-system" not in json.dumps(sealed_completion)

    opened_completion = open_content_frame(
        sealed_completion,
        ring=phone_ring,
        direction=DIRECTION_TO_DEVICE,
        now=clock.now,
        trust_identity=lambda pub: desktop_identity_fingerprint(pub) == service.fingerprint(),
    )
    relay_prov = opened_completion["judgment_provenance"]

    direct_body = service.enrich_direct_body_response(
        {"ok": True, "item_id": "task:t0123456789ab", "revision": 1, "body": "审查结论", "source": "desktop"},
        task_id="t0123456789ab",
        current_workspace_active=workspace_switched_during_ask_user,
        include_judgment_compat=True,
    )
    body_prov = direct_body["judgment_provenance"]

    expected_prov = {
        "source_kind": "workspace_active",
        "asset_id": "asset:code-review-system",
        "version": "1.0.2",
        "file_sha256": SHA_A,
        "judgment_ids": ["cr:correctness", "cr:boundaries"],
    }
    assert relay_prov == expected_prov
    assert body_prov == expected_prov
    assert direct_body["judgment"]["mode"] == "workspace_active"
    assert direct_body["judgment"]["mode"] != "legacy"


def test_phone_selected_and_none_provenance_never_mislabel_as_legacy() -> None:
    # Phone selection takes precedence over workspace active asset.
    reg = TaskJudgmentIsolationRegistry()
    snap = reg.freeze_at_dispatch(
        "t111111111111",
        session_id="__task__t111111111111",
        phone_selection={
            "asset_id": "asset:mobile-chosen",
            "version": "1.3.0",
            "file_sha256": SHA_B,
            "judgment_ids": ["m:1", "m:2"],
        },
        workspace_active={"asset_id": "asset:workspace-other", "version": "1.0.0"},
    )
    assert snap.provenance.to_dict() == {
        "source_kind": SOURCE_KIND_PHONE_SELECTED,
        "asset_id": "asset:mobile-chosen",
        "version": "1.3.0",
        "file_sha256": SHA_B,
        "judgment_ids": ["m:1", "m:2"],
    }

    # Explicit mobile mode="none" suppresses workspace fallback cleanly.
    snap_none = reg.freeze_at_dispatch(
        "t222222222222",
        session_id="__task__t222222222222",
        phone_selection={"mode": "none"},
        workspace_active={"asset_id": "asset:workspace-other", "version": "1.0.0"},
    )
    assert snap_none.provenance.to_dict() == {
        "source_kind": SOURCE_KIND_NONE,
        "asset_id": None,
        "version": None,
        "file_sha256": None,
        "judgment_ids": [],
    }

    # "legacy" is strictly rejected by TaskJudgmentProvenance.
    with pytest.raises(JudgmentProvenanceError) as exc:
        TaskJudgmentProvenance(source_kind="legacy", asset_id="asset:x", version="1.0.0")
    assert exc.value.code == "legacy_provenance_forbidden"

    # Both relay and direct helpers mirror exact provenance for phone_selected.
    relay_doc = attach_provenance_to_relay_completion({"kind": "inbox_item"}, snap)
    direct_doc = attach_provenance_to_direct_body({"ok": True, "body": "ok"}, snap, include_judgment_compat=True)
    assert relay_doc["judgment_provenance"] == direct_doc["judgment_provenance"]
    assert direct_doc["judgment"]["mode"] == SOURCE_KIND_PHONE_SELECTED


# --------------------------------------------------------------------------- #
# 2. Pairing Completeness, Dual IDs, Persistent Identity, Proactive Welcome & Receipts
# --------------------------------------------------------------------------- #


def test_dual_pairing_id_formats_and_complete_invite_qr_bundle(tmp_path: Path) -> None:
    _state, _reg, service, _phone_ring, _device = _setup_sealed_pair(tmp_path)
    fp = service.fingerprint()
    assert len(fp) == 16

    python_relay_pid = "0123456789abcdef0123456789abcdef"  # 32-char hex
    cf_worker_pid = "AbCdEf0123_-XyZ9"  # 16-char base64url

    assert classify_pairing_id(python_relay_pid) == PAIRING_FORMAT_HEX32
    assert classify_pairing_id(cf_worker_pid) == PAIRING_FORMAT_B64U16
    assert is_valid_pairing_id(python_relay_pid) is True
    assert is_valid_pairing_id(cf_worker_pid) is True

    for bad_pid in (
        "",
        "short",
        "0" * 31,
        "0" * 33,
        "A" * 15,
        "A" * 17,
        "invalid+char/123",
        "0123456789abcdef0123456789abcdeg",  # 'g' not hex, len 32
        "../escape1234567",
    ):
        assert is_valid_pairing_id(bad_pid) is False, bad_pid

    for pid, expected_fmt in (
        (python_relay_pid, PAIRING_FORMAT_HEX32),
        (cf_worker_pid, PAIRING_FORMAT_B64U16),
    ):
        invite = service.build_pairing_invite(
            relay_url="https://relay.example.invalid/",
            account_id="acct-demo-01",
            pairing_id=pid,
            code="482-915",
            expires_in=300,
        )
        bundle = invite.to_copy_bundle()
        assert bundle["schema"] == PAIRING_BUNDLE_SCHEMA
        assert bundle["relay_url"] == "https://relay.example.invalid"
        assert bundle["account_id"] == "acct-demo-01"
        assert bundle["pairing_id"] == pid
        assert bundle["pairing_id_format"] == expected_fmt
        assert bundle["code"] == "482-915"
        assert bundle["desktop_fingerprint"] == fp
        assert bundle["qr_uri"].startswith("kdna-pair://invite?p=")

        # Round-trip from QR URI and from JSON string.
        from_uri = parse_pairing_invite_bundle(bundle["qr_uri"])
        from_json = parse_pairing_invite_bundle(json.dumps(invite.to_dict()))
        assert from_uri == invite
        assert from_json == invite

    # Reject missing required fields (e.g. missing desktop_fingerprint or invalid relay_url).
    with pytest.raises(PairingBundleError):
        build_pairing_invite_bundle(
            relay_url="ftp://bad.example.invalid",
            account_id="acct-1",
            pairing_id=cf_worker_pid,
            code="123456",
            desktop_fingerprint=fp,
        )
    with pytest.raises(PairingBundleError):
        build_pairing_invite_bundle(
            relay_url="https://relay.example.invalid",
            account_id="acct-1",
            pairing_id=cf_worker_pid,
            code="123456",
            desktop_fingerprint="",
            require_fingerprint=True,
        )


def test_desktop_identity_persists_across_restarts_and_epoch_rotations(tmp_path: Path) -> None:
    clock = _Clock()
    state = tmp_path / "persist-state"
    state.mkdir()
    key_path = state / IDENTITY_KEY_FILENAME
    assert persisted_identity_fingerprint(key_path) is None

    s1 = EdgeService(registry=DeviceRegistry(state / "devices.json"), clock=clock, mode=EDGE_MODE_SEALED)
    fp1 = s1.fingerprint()
    epoch1 = s1.ring.primary.epoch
    assert persisted_identity_fingerprint(key_path) == fp1

    # Epoch rotation must NOT rotate the pinned desktop identity fingerprint.
    epoch2 = s1.rotate()
    assert epoch2 != epoch1
    assert s1.fingerprint() == fp1

    # Multiple normal restarts MUST keep the exact same identity fingerprint.
    for _ in range(3):
        restarted = EdgeService(
            registry=DeviceRegistry(state / "devices.json"), clock=clock, mode=EDGE_MODE_SEALED
        )
        assert restarted.fingerprint() == fp1
        assert restarted.ring.identity_public == s1.ring.identity_public


def test_proactive_welcome_frame_pushed_on_approval_enables_immediate_sealed_task(tmp_path: Path) -> None:
    clock = _Clock()
    _state, _reg, service, phone_ring, device = _setup_sealed_pair(tmp_path, clock=clock)
    sent_frames: list[dict[str, Any]] = []

    async def _send(frame: dict[str, Any]) -> bool:
        sent_frames.append(frame)
        return True

    cf_pairing_id = "Wk9_AbCdEf012345"
    pushed = asyncio.run(
        service.push_welcome_identity_frame(
            device.device_id,
            pairing_id=cf_pairing_id,
            send_frame=_send,
            account_id="acct-demo-01",
        )
    )
    assert pushed["ok"] is True
    assert pushed["status"] == "sent"
    assert pushed["desktop_fingerprint"] == service.fingerprint()
    assert len(sent_frames) == 1

    welcome_frame = sent_frames[0]
    assert is_sealed(welcome_frame)
    assert welcome_frame["kds"] and welcome_frame["kdh"] and welcome_frame["ksig"]

    # Mobile companion opens & authenticates the proactive welcome frame immediately.
    verified = verify_welcome_identity_frame(
        welcome_frame,
        phone_ring=phone_ring,
        now=clock.now,
        expected_fingerprint=service.fingerprint(),
        expected_pairing_id=cf_pairing_id,
    )
    assert verified["ok"] is True
    assert verified["desktop_fingerprint"] == service.fingerprint()
    assert verified["welcome"]["proactive"] is True
    assert verified["desktop_dh_public"] == service.ring.primary.public

    # Wrong pinned fingerprint MUST be rejected immediately.
    with pytest.raises(SealedRefused) as bad_fp:
        verify_welcome_identity_frame(
            welcome_frame,
            phone_ring=phone_ring,
            now=clock.now,
            expected_fingerprint="AAAAAAAAAAAAAAAA",
        )
    assert bad_fp.value.code == "edge_unauthenticated"

    # Using the learned desktop_dh_public, the phone can immediately seal its first task (zero stall!).
    inner_answer = {
        "kind": "answer",
        "device_id": device.device_id,
        "device_token": "tok-immediate",
        "item_id": "task:taabbccddeeff",
        "resolution": json.dumps({"v": 1, "task_id": "taabbccddeeff", "text": "立即执行首条任务"}),
        "revision": 1,
    }
    sealed_from_phone = seal_content_frame(
        inner_answer,
        {
            "provider": "mobile",
            "device_id": device.device_id,
            "device_token": "tok-immediate",
            "item_id": "task:taabbccddeeff",
            "revision": 1,
        },
        party=party_from_ring(phone_ring, signer_id="mobile"),
        recipient_public=verified["desktop_dh_public"],
        direction=DIRECTION_TO_DESKTOP,
    )
    opened_by_desktop = service.open_inbound(sealed_from_phone)
    assert opened_by_desktop == inner_answer


@pytest.mark.parametrize("outcome", [OUTCOME_APPLIED, OUTCOME_ANSWERED_ELSEWHERE, OUTCOME_EXPIRED])
def test_signed_ask_user_consumption_receipts_bind_all_fields_and_detect_tamper(
    tmp_path: Path, outcome: str
) -> None:
    _state, _reg, service, _phone_ring, _device = _setup_sealed_pair(tmp_path)
    receipt = service.issue_ask_user_receipt(
        question_id="q_ask_001",
        revision=2,
        session_id="sess-42",
        client_request_id="req-mobile-99",
        outcome=outcome,
    )
    data = receipt.to_dict()
    assert data["question_id"] == "q_ask_001"
    assert data["revision"] == 2
    assert data["session_id"] == "sess-42"
    assert data["client_request_id"] == "req-mobile-99"
    assert data["outcome"] == outcome
    assert data["desktop_fingerprint"] == service.fingerprint()

    ok, code, reason = service.verify_ask_user_receipt(data)
    assert ok is True and code == "" and reason == ""

    # Offline verification on mobile companion using pinned desktop fingerprint.
    ok_phone, code_phone, _ = verify_ask_user_receipt(
        data, expected_fingerprint=service.fingerprint()
    )
    assert ok_phone is True and code_phone == ""

    # Tampering with ANY bound field must fail signature verification.
    for field, mutated in (
        ("question_id", "q_ask_999"),
        ("revision", 3),
        ("session_id", "sess-other"),
        ("client_request_id", "req-other"),
        ("outcome", OUTCOME_EXPIRED if outcome != OUTCOME_EXPIRED else OUTCOME_APPLIED),
    ):
        tampered = {**data, field: mutated}
        t_ok, t_code, _ = verify_ask_user_receipt(tampered, expected_fingerprint=service.fingerprint())
        assert t_ok is False and t_code == "receipt_invalid_signature", field

    # Wrong desktop identity fails identity check.
    other_seed = b"Z" * 32
    foreign = sign_ask_user_receipt(
        identity_ikm=other_seed,
        question_id="q_ask_001",
        revision=2,
        session_id="sess-42",
        client_request_id="req-mobile-99",
        outcome=outcome,
    )
    f_ok, f_code, _ = service.verify_ask_user_receipt(foreign)
    assert f_ok is False and f_code == "receipt_identity_mismatch"


def test_ask_user_receipt_rejects_invalid_outcome_and_revision(tmp_path: Path) -> None:
    _state, _reg, service, _phone_ring, _device = _setup_sealed_pair(tmp_path)
    with pytest.raises(AskUserReceiptError) as bad_out:
        service.issue_ask_user_receipt(
            question_id="q1", revision=1, session_id="s1", client_request_id="r1", outcome="unknown"
        )
    assert bad_out.value.code == "invalid_outcome"

    with pytest.raises(AskUserReceiptError) as bad_rev:
        service.issue_ask_user_receipt(
            question_id="q1", revision=0, session_id="s1", client_request_id="r1", outcome=OUTCOME_APPLIED
        )
    assert bad_rev.value.code == "invalid_revision"


# --------------------------------------------------------------------------- #
# 3. Structured Material Handoff
# --------------------------------------------------------------------------- #


def test_structured_material_handoff_strips_superseded_attachments_and_guards_target(tmp_path: Path) -> None:
    clock = _Clock()
    _state, _reg, service, phone_ring, device = _setup_sealed_pair(tmp_path, clock=clock)

    # First confirmed handoff targets an existing conversation with 2 attachments.
    first_raw = {
        "handoff_id": "ho-note-001",
        "original_text": "原始语音记录：先看附件 A 和 B",
        "edited_text": "整理后笔记：核对附件 A 和 B",
        "draft_text": "请基于附件 A 和 B 起草纪要",
        "selected_sources": [
            {"source_id": "att-a", "kind": "attachment", "label": "报价单A.pdf", "sha256": SHA_A},
            {"source_id": "att-b", "kind": "attachment", "label": "合同B.docx", "sha256": SHA_B},
        ],
        "confirmed_version": 1,
        "target_conversation_id": "conv-100",
        "new_conversation_only": False,
    }
    first = service.accept_material_handoff(first_raw)
    assert first["ok"] is True
    assert first["confirmed_version"] == 1
    assert first["active_source_ids"] == ["att-a", "att-b"]
    assert first["requires_new_conversation"] is False
    assert first["target_conversation_id"] == "conv-100"

    # Revision 2 removes superseded att-a and adds att-c; conv-100 still has att-a in history!
    # Reconciliation MUST NOT retain att-a and MUST require a new conversation so history never silently keeps att-a.
    second_raw = {
        "handoff_id": "ho-note-001",
        "original_text": "原始语音记录：先看附件 A 和 B",
        "edited_text": "修订笔记：移除旧报价单 A，仅保留 B 和新版 C",
        "draft_text": "仅基于附件 B 和 C 输出结论",
        "selected_sources": [
            {"source_id": "att-b", "kind": "attachment", "label": "合同B.docx", "sha256": SHA_B},
            {"source_id": "att-c", "kind": "attachment", "label": "报价单C.pdf"},
        ],
        "confirmed_version": 2,
        "target_conversation_id": "conv-100",
        "new_conversation_only": False,
    }
    second = service.accept_material_handoff(
        second_raw, conversation_attachments=["att-a", "att-b"]
    )
    assert second["ok"] is True
    assert second["confirmed_version"] == 2
    assert second["active_source_ids"] == ["att-b", "att-c"]
    assert "att-a" not in second["active_source_ids"]
    assert second["dropped_source_ids"] == ["att-a"]
    assert second["history_purge_required"] is True
    assert second["requires_new_conversation"] is True
    assert second["target_conversation_id"] is None

    # Stale/replayed version is refused.
    with pytest.raises(MaterialHandoffError) as stale:
        service.accept_material_handoff(second_raw)
    assert stale.value.code == "stale_handoff_version"

    # new_conversation_only=True with target_conversation_id fails closed.
    with pytest.raises(MaterialHandoffError) as conflict:
        parse_material_handoff(
            {
                "original_text": "test",
                "edited_text": "",
                "draft_text": "",
                "selected_sources": [],
                "confirmed_version": 1,
                "target_conversation_id": "conv-existing",
                "new_conversation_only": True,
            }
        )
    assert conflict.value.code == "handoff_target_conflict"

    # Superseded source smuggled into selected_sources is rejected.
    with pytest.raises(MaterialHandoffError) as sup_err:
        parse_material_handoff(
            {
                "original_text": "test",
                "edited_text": "",
                "draft_text": "",
                "selected_sources": [{"source_id": "att-old", "superseded": True}],
                "confirmed_version": 1,
            }
        )
    assert sup_err.value.code == "handoff_superseded_source_rejected"

    # Sealed mobile -> desktop material handoff round-trip.
    handoff_rev3 = {
        "handoff_id": "ho-note-001",
        "original_text": "orig",
        "edited_text": "edited",
        "draft_text": "fresh conversation draft",
        "selected_sources": [{"source_id": "att-c", "kind": "attachment", "label": "C"}],
        "confirmed_version": 3,
        "new_conversation_only": True,
    }
    sealed_handoff = seal_content_frame(
        {
            "kind": "answer",
            "device_id": device.device_id,
            "device_token": "tok-ho",
            "item_id": "handoff:ho-note-001",
            "revision": 3,
            "material_handoff": handoff_rev3,
        },
        {
            "provider": "mobile",
            "device_id": device.device_id,
            "device_token": "tok-ho",
            "item_id": "handoff:ho-note-001",
            "revision": 3,
        },
        party=party_from_ring(phone_ring, signer_id="mobile"),
        recipient_public=service.ring.primary.public,
        direction=DIRECTION_TO_DESKTOP,
    )
    opened_handoff = service.open_material_handoff(sealed_handoff)
    assert opened_handoff["ok"] is True
    assert opened_handoff["confirmed_version"] == 3
    assert opened_handoff["active_source_ids"] == ["att-c"]
    assert opened_handoff["dropped_source_ids"] == ["att-b"]
    assert opened_handoff["requires_new_conversation"] is True


# --------------------------------------------------------------------------- #
# 4. Updater & Cross-Platform Native Pins Hygiene (CDN Mirrors & Zero Cloud Heartbeat)
# --------------------------------------------------------------------------- #


def test_updater_requires_a_build_time_feed_and_is_strictly_one_shot() -> None:
    tauri_conf_path = REPO / "surfaces" / "gui" / "src-tauri" / "tauri.conf.json"
    updater_rs_path = REPO / "surfaces" / "gui" / "src-tauri" / "src" / "updater.rs"

    conf = json.loads(tauri_conf_path.read_text(encoding="utf-8"))
    assert conf["plugins"]["updater"]["endpoints"] == []

    src = updater_rs_path.read_text(encoding="utf-8")
    # Zero Cloud Heartbeat: zero periodic polling timers or infinite loops in updater.rs.
    assert "setInterval" not in src
    assert "tokio::time::interval" not in src
    assert "loop {" not in src
    assert 'option_env!("KDNAWORK_UPDATE_FEED_BASE_URL")' in src
    assert "https://github.com/aikdna/kdna-work/releases/latest/download" not in src


def test_native_pins_declare_all_cross_platform_targets_and_fail_closed_when_unpinned() -> None:
    pins_path = REPO / "packaging" / "kdna-native-pins.json"
    doc = json.loads(pins_path.read_text(encoding="utf-8"))
    targets = doc["targets"]
    assert set(targets.keys()) >= {"darwin-arm64", "darwin-x64", "linux-x64", "win32-x64"}

    # darwin-arm64 remains fully pinned with real SHA-256 digests.
    arm64 = targets["darwin-arm64"]
    assert arm64["pin_status"] == "pinned"
    assert str(arm64["node_sha256"]).startswith("sha256:")
    assert str(arm64["node_archive_sha256"]).startswith("sha256:")

    # All 4 cross-platform targets declare lockstep Node 22 LTS + native CLI package versions with verified SHA-256 pins.
    for target_name in ("darwin-x64", "linux-x64", "win32-x64"):
        row = targets[target_name]
        assert row["cli_version"] == arm64["cli_version"]
        assert row["core_version"] == arm64["core_version"]
        assert row["read_version"] == arm64["read_version"]
        assert row["node_version"] == arm64["node_version"]
        assert row["pin_status"] == "pinned"
        assert str(row["node_sha256"]).startswith("sha256:") and len(str(row["node_sha256"])) == 71
        assert str(row["node_archive_sha256"]).startswith("sha256:") and len(str(row["node_archive_sha256"])) == 71


def test_contract_b_pairing_invite_desktop_tls_pin_and_revoke_http(tmp_path: Path) -> None:
    """Contract B §2.2 & §4.3: optional all-or-nothing desktop_url + SPKI pin & dual WS+HTTP revoke."""
    valid_spki = "A" * 43
    bundle = build_pairing_invite_bundle(
        relay_url="https://relay.example.com",
        account_id="acct-1",
        pairing_id="0123456789abcdef0123456789abcdef",
        code="123456",
        desktop_fingerprint="0123456789abcdef",
        desktop_url="https://192.168.1.25:8789",
        desktop_tls_spki_sha256=valid_spki,
    )
    as_dict = bundle.to_dict()
    assert as_dict["pairing_id_format"] == PAIRING_FORMAT_HEX32
    assert as_dict["desktop_url"] == "https://192.168.1.25:8789"
    assert as_dict["desktop_tls_spki_sha256"] == valid_spki

    reparsed = parse_pairing_invite_bundle(bundle.to_qr_uri())
    assert reparsed == bundle

    # Half-present desktop_url / desktop_tls_spki_sha256 MUST fail closed with invalid_pairing_bundle.
    with pytest.raises(PairingBundleError) as half1:
        parse_pairing_invite_bundle({**as_dict, "desktop_tls_spki_sha256": ""})
    assert half1.value.code == "invalid_pairing_bundle"

    with pytest.raises(PairingBundleError) as half2:
        parse_pairing_invite_bundle({**as_dict, "desktop_url": ""})
    assert half2.value.code == "invalid_pairing_bundle"

    # Plaintext http:// desktop_url MUST fail closed.
    with pytest.raises(PairingBundleError) as plain_http:
        build_pairing_invite_bundle(
            relay_url="https://relay.example.com",
            account_id="acct-1",
            pairing_id="0123456789abcdef0123456789abcdef",
            code="123456",
            desktop_fingerprint="0123456789abcdef",
            desktop_url="http://192.168.1.25:8787",
            desktop_tls_spki_sha256=valid_spki,
        )
    assert plain_http.value.code == "invalid_pairing_bundle"

    # Mismatched pairing_id_format MUST fail closed.
    with pytest.raises(PairingBundleError) as bad_fmt:
        parse_pairing_invite_bundle({**as_dict, "pairing_id_format": PAIRING_FORMAT_B64U16})
    assert bad_fmt.value.code == "invalid_pairing_bundle"

    # Base64url16 pairing_id accepted identically.
    b64_bundle = build_pairing_invite_bundle(
        relay_url="https://relay.example.com",
        account_id="acct-1",
        pairing_id="AbCdEf01234567_-",
        code="654321",
        desktop_fingerprint="0123456789abcdef",
    )
    assert b64_bundle.pairing_id_format == PAIRING_FORMAT_B64U16
    assert parse_pairing_invite_bundle(b64_bundle.to_qr_uri()) == b64_bundle

    # Manager revoke_device issues retryable HTTP POST /devices/{id}/revoke alongside WS frame.
    from coworker.providers import ModelCapabilities, ProviderClient
    from coworker.server import SessionManager

    class _NoopProvider(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            raise AssertionError("no turns")
        def capabilities(self, model):
            return ModelCapabilities()

    mgr = SessionManager(data_dir=tmp_path / "mgr-data", provider=_NoopProvider())
    mgr.devices.register(device_name="iPhone", platform="ios", device_id="dev-contract-b")
    calls: list[tuple[str, dict[str, Any] | None]] = []

    def _fake_relay_http(path: str, *, payload=None, timeout=5.0, base=None):
        calls.append((path, payload))
        if len(calls) == 1:
            return 0, {"ok": False, "code": "unreachable"}
        return 200, {"ok": True, "status": "revoked", "device_id": "dev-contract-b"}

    mgr._relay_base = lambda: "https://relay.example.com"  # type: ignore[method-assign]
    mgr._relay_http = _fake_relay_http  # type: ignore[method-assign]
    revoked = asyncio.run(mgr.revoke_device("dev-contract-b", reason="lost phone"))
    assert revoked["ok"] is True
    assert revoked["device"]["state"] == "revoked"
    assert revoked["cloud_http_notice"]["ok"] is True
    assert revoked["cloud_http_notice"]["attempts"] == 2
    assert calls == [
        ("/devices/dev-contract-b/revoke", {"reason": "lost phone"}),
        ("/devices/dev-contract-b/revoke", {"reason": "lost phone"}),
    ]
