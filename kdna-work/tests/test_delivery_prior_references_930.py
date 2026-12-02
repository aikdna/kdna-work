"""Automatic delivery may retain proven old links without claiming a new write.

The real manager, durable ledger, restart and actual shell copy reproduce the
930 journey. Strict declaration preparation remains an all-or-nothing gate.
No model, external service or private acceptance state is used.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.projects.artifact_chain import chain_path_for, verify_chain
from coworker.projects.delivery import prepare_delivery
from coworker.providers import AssistantTurn, ToolCall
from coworker.server import SessionManager, create_app

from test_project_delivery_lifecycle import approve, close, scripted, send, setup_chat
from test_project_member_conversations import direct_member  # noqa: F401


ORIGINAL = "公告原稿.md"
CHECKLIST = "待确认清单.md"
ARCHIVE = "归档/公告归档.md"
FINAL = (f"[原稿](artifact:{ORIGINAL}) [本轮归档](artifact:{ARCHIVE}) "
         f"[旧清单](artifact:{CHECKLIST})")


def _turns(engine):
    return [m["_project_delivery"] for m in engine.messages if "_project_delivery" in m]


def _prior_and_restart(fixture):
    client, manager, provider, pid, member, sid, engine = setup_chat(fixture)
    scripted(provider, [
        AssistantTurn(tool_calls=[
            ToolCall(id="old-notice", name="write_file",
                     arguments={"path": ORIGINAL, "content": "原稿保留\n"}),
            ToolCall(id="old-checklist", name="write_file",
                     arguments={"path": CHECKLIST, "content": "确认时间与人数\n"}),
        ]),
        RuntimeError("synthetic interruption after the durable writes"),
    ])
    send(client, sid)
    prior = deepcopy(_turns(engine)[-1])
    assert prior["terminal_status"] != "completed"
    assert manager.project_service().store.get(pid).artifacts == []
    workspace = Path(manager.session_store.load(sid).workspace)
    old_bytes = {name: (workspace / name).read_bytes() for name in (ORIGINAL, CHECKLIST)}
    assert engine._provenance_ledger().path.is_file()
    close(manager)

    restarted = SessionManager(data_dir=manager.data_dir, provider=provider)
    restarted._maybe_autotitle = lambda *_: None
    rebuilt = restarted.get_engine(sid)
    rebuilt.approver = approve
    assert rebuilt is not engine and rebuilt.project_delivery_turn(prior["source_turn_id"])
    return (TestClient(create_app(restarted)), restarted, provider, pid, member,
            sid, rebuilt, workspace, prior, old_bytes)


def _copy_then_reply(provider, text=FINAL):
    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(
            id="new-copy", name="run_shell",
            arguments={"command": f"mkdir -p 归档 && cp {ORIGINAL} {ARCHIVE}"},
        )]),
        AssistantTurn(text=text, finish_reason="stop"),
    ])


def test_restored_manager_registers_only_new_observed_copy_and_keeps_three_links(direct_member):
    client, manager, provider, pid, member, sid, engine, workspace, prior, old_bytes = _prior_and_restart(direct_member)
    try:
        _copy_then_reply(provider)
        frames = send(client, sid, receipt=False)
        current = _turns(engine)[-1]
        artifacts = manager.project_service().store.get(pid).artifacts
        assert current["state"] == "registered", current
        assert len(artifacts) == 1
        artifact = artifacts[0]
        assert artifact.source_path == str(workspace / ARCHIVE)
        assert artifact.source_turn_id == current["source_turn_id"] != prior["source_turn_id"]
        assert artifact.source_session_id == sid and artifact.produced_by == member
        assert current["raw_final_text"] == FINAL
        assert current["prepared_files"][0]["evidence_kind"] == "shell_write"
        writes = engine._provenance_ledger().durable_writes_for_turn(
            session_id=sid, source_turn_id=current["source_turn_id"],
            start_write_step=current["start_write_step"], end_write_step=current["end_write_step"])
        assert len(writes["writes"]) == 1 and writes["writes"][0]["observed_change"] is True
        assert not any(f["type"] == "project_delivery_notice" for f in frames)
        for name, expected in old_bytes.items():
            assert (workspace / name).read_bytes() == expected
            assert manager.read_artifact(sid, name)["content"].encode() == expected
        assert manager.read_artifact(sid, artifact.path)["content"].encode() == old_bytes[ORIGINAL]
        assert verify_chain(chain_path_for(manager.project_service().store.root, pid)) == []
        ids = [a.id for a in artifacts]
        assert asyncio.run(manager.retry_project_delivery(sid, current["source_turn_id"]))["artifact_ids"] == ids
        assert [a.id for a in manager.project_service().store.get(pid).artifacts] == ids
    finally:
        close(manager)


@pytest.mark.parametrize("kind", ["unknown_file", "changed_old_file", "missing_old_file"])
def test_new_copy_does_not_hide_unknown_or_changed_references(direct_member, kind):
    client, manager, provider, pid, _, sid, engine, workspace, _, old_bytes = _prior_and_restart(direct_member)
    try:
        text = FINAL
        if kind == "unknown_file":
            (workspace / "claimed-second-new.md").write_text("not written by this session")
            text += " [第二份新成果](artifact:claimed-second-new.md)"
        elif kind == "changed_old_file":
            (workspace / CHECKLIST).write_text("external replacement")
        else:
            (workspace / CHECKLIST).unlink()
        _copy_then_reply(provider, text)
        send(client, sid, receipt=False)
        assert (workspace / ARCHIVE).read_bytes() == old_bytes[ORIGINAL]
        assert _turns(engine)[-1]["state"] == "registration_failed"
        assert manager.project_service().store.get(pid).artifacts == []
        assert not (workspace / ".project-artifacts").exists()
    finally:
        close(manager)


def test_bad_last_current_fact_is_not_dropped_or_replaced_by_old_proof(direct_member, monkeypatch):
    client, manager, provider, pid, _, sid, engine, workspace, _, _ = _prior_and_restart(direct_member)
    original_note = engine._note_shell_writes

    def append_bad_last_fact(call, result):
        write_step = original_note(call, result)
        ledger = engine._provenance_ledger()
        rows = [json.loads(line) for line in ledger.path.read_text().splitlines()]
        current = deepcopy(rows[-1])
        current["target"] = str(workspace / ORIGINAL)  # also has genuine prior-turn proof
        current["path"] = ORIGINAL
        current["sha256"] = "sha256:bad"
        with ledger.path.open("a") as handle:
            handle.write(json.dumps(current) + "\n")
        return write_step

    monkeypatch.setattr(engine, "_note_shell_writes", append_bad_last_fact)
    try:
        _copy_then_reply(provider)
        send(client, sid, receipt=False)
        current = _turns(engine)[-1]
        writes = engine._provenance_ledger().durable_writes_for_turn(
            session_id=sid, source_turn_id=current["source_turn_id"],
            start_write_step=current["start_write_step"], end_write_step=current["end_write_step"],
        )
        assert any(fact["target"] == str(workspace / ORIGINAL) and fact["sha256"] == "sha256:bad"
                   for fact in writes["writes"])
        assert current["state"] == "registration_failed"
        assert current["failure_code"] == "delivery_digest_invalid"
        assert manager.project_service().store.get(pid).artifacts == []
        assert not (workspace / ".project-artifacts").exists()
    finally:
        close(manager)


@pytest.mark.parametrize("field", ["member_id", "project_id", "source_session_id", "source_turn_id"])
def test_prior_ledger_without_matching_host_author_binding_cannot_exempt_a_link(direct_member, field):
    client, manager, provider, pid, _, sid, engine, workspace, _, _ = _prior_and_restart(direct_member)
    try:
        old = _turns(engine)[0]
        old[field] = "e" * 32 if field == "source_turn_id" else "unbound-host-coordinate"
        manager.save(sid, engine)
        _copy_then_reply(provider)
        send(client, sid, receipt=False)
        assert (workspace / ARCHIVE).is_file()
        assert _turns(engine)[-1]["state"] == "registration_failed"
        assert manager.project_service().store.get(pid).artifacts == []
    finally:
        close(manager)


def test_old_references_alone_never_register_a_new_delivery(direct_member):
    client, manager, provider, pid, _, sid, engine, _, prior, _ = _prior_and_restart(direct_member)
    try:
        scripted(provider, [AssistantTurn(text=f"[原稿](artifact:{ORIGINAL}) [清单](artifact:{CHECKLIST})",
                                          finish_reason="stop")])
        send(client, sid, receipt=False)
        assert _turns(engine)[-1]["source_turn_id"] != prior["source_turn_id"]
        assert _turns(engine)[-1]["state"] == "completed"
        assert _turns(engine)[-1]["failure_code"] == "no_delivery"
        assert manager.project_service().store.get(pid).artifacts == []
    finally:
        close(manager)


def test_bad_latest_prior_fact_cannot_fall_back_to_earlier_good_bytes(direct_member):
    client, manager, provider, pid, _, sid, engine, workspace, _, old_bytes = _prior_and_restart(direct_member)
    try:
        ledger = engine._provenance_ledger()
        rows = [json.loads(line) for line in ledger.path.read_text().splitlines()]
        good = next(row for row in rows if row["target"] == str(workspace / ORIGINAL))
        bad = dict(good, sha256="sha256:bad")
        with ledger.path.open("a") as handle:
            handle.write(json.dumps(bad) + "\n")
        _copy_then_reply(provider)
        send(client, sid, receipt=False)
        assert (workspace / ORIGINAL).read_bytes() == old_bytes[ORIGINAL]
        assert (workspace / ARCHIVE).read_bytes() == old_bytes[ORIGINAL]
        assert _turns(engine)[-1]["state"] == "registration_failed"
        assert manager.project_service().store.get(pid).artifacts == []
        assert not (workspace / ".project-artifacts").exists()
    finally:
        close(manager)


def test_default_strict_preparation_still_rejects_mixed_old_and_new_links(direct_member):
    client, manager, provider, _, _, sid, engine, workspace, _, _ = _prior_and_restart(direct_member)
    try:
        _copy_then_reply(provider)
        send(client, sid, receipt=False)
        current = _turns(engine)[-1]
        writes = engine._provenance_ledger().durable_writes_for_turn(
            session_id=sid, source_turn_id=current["source_turn_id"],
            start_write_step=current["start_write_step"], end_write_step=current["end_write_step"])
        result = prepare_delivery(turn=current, writes=writes, workspace=workspace, readable_roots=(workspace,))
        assert result["status"] == "failed"
        assert result["failure_code"] == "delivery_write_evidence_missing"
        assert result["prepared_files"] == []
    finally:
        close(manager)
