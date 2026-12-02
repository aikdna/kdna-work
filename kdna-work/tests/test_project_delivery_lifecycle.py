"""Host entry/receipt/restart/reader contracts with real engines and scripted providers."""
import asyncio
import os
from copy import deepcopy
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from coworker.engine import ApprovalOutcome
from coworker.providers import AssistantTurn, ToolCall
from coworker.server import SessionManager, create_app
from test_project_member_conversations import direct_member  # noqa: F401


async def approve(_request):
    return ApprovalOutcome.ONCE


def scripted(provider, turns):
    queue = list(turns)

    def complete(*, model, messages, tools=None, **settings):
        provider.inputs.append(deepcopy(messages))
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    provider.complete = complete


def write_then_reply(text="first bytes", filename="note.md"):
    return [AssistantTurn(tool_calls=[ToolCall(id="write-one", name="write_file",
             arguments={"path": filename, "content": text})]),
            AssistantTurn(text=f"[Deliverable](artifact:{filename})", finish_reason="stop")]


def setup_chat(fixture):
    client, manager, provider, pid, member = fixture
    sid = manager.project_member_conversation(pid, member)["session_id"]
    engine = manager.get_engine(sid)
    engine.approver = approve
    return client, manager, provider, pid, member, sid, engine


def send(client, sid, *, receipt=True):
    with client.websocket_connect(f"/ws/session/{quote(sid, safe='')}") as ws:
        assert ws.receive_json()["data"]["session_id"] == sid
        payload = {"type": "user_message", "text": "Write the requested deliverable."}
        if receipt:
            payload["client_message_id"] = "delivery-message"
        ws.send_json(payload)
        frames = []
        while True:
            frame = ws.receive_json()
            frames.append(frame)
            if frame["type"] == "permission_required":
                ws.send_json({"type": "approval", "decision": "once",
                              "prompt_id": frame["data"]["prompt_id"]})
            if frame["type"] == "turn_done":
                return frames


def close(manager):
    for engine in manager._engines.values():
        if getattr(engine, "executor", None):
            engine.executor.close()


def test_member_delivery_same_filename_keeps_old_bytes_after_restart(direct_member):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    scripted(provider, write_then_reply())
    frames = send(client, sid)
    assert frames[0]["type"] == "user_message_accepted"
    project = manager.project_service().store.get(pid)
    assert project.tasks == []
    assert len(project.artifacts) == 1
    first = project.artifacts[0]
    assert first.produced_by == member and first.source_session_id == sid
    assert manager.read_artifact(sid, first.path)["content"] == "first bytes"
    assert not any("_project_delivery" in msg for request in provider.inputs for msg in request)
    scripted(provider, [AssistantTurn(tool_calls=[ToolCall(id="read-before-change", name="read_file",
                      arguments={"path": "note.md"})]), *write_then_reply("second bytes")])
    send(client, sid, receipt=False)
    artifacts = manager.project_service().store.get(pid).artifacts
    assert len(artifacts) == 2 and artifacts[0].id != artifacts[1].id
    assert artifacts[0].source_path == artifacts[1].source_path
    assert Path(first.source_path).read_text() == "second bytes"
    assert manager.read_artifact(sid, first.path)["content"] == "first bytes"
    restarted = SessionManager(data_dir=manager.data_dir, provider=provider)
    try:
        assert restarted.read_artifact(sid, artifacts[0].path)["content"] == "first bytes"
        assert restarted.read_artifact(sid, artifacts[1].path)["content"] == "second bytes"
        # Archived workers keep historical access, without borrowing a current assignee.
        project = restarted.project_service().store.get(pid)
        project.agent(member).archived = True
        restarted.project_service().store.save(project)
        assert restarted.read_artifact(sid, first.path)["content"] == "first bytes"
    finally:
        close(restarted)


@pytest.mark.parametrize("receipt", [False, True])
def test_initial_project_checkpoint_failure_never_calls_provider_or_acks(direct_member, monkeypatch, receipt):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    original = manager.save

    def fail_first(sid_, engine_):
        if any(m.get("_project_delivery", {}).get("state") == "started" for m in engine_.messages):
            raise OSError("synthetic initial checkpoint refusal")
        return original(sid_, engine_)

    monkeypatch.setattr(manager, "save", fail_first)
    frames = send(client, sid, receipt=receipt)
    assert provider.inputs == []
    assert not any(f["type"] == "user_message_accepted" for f in frames)
    assert manager.project_service().store.get(pid).artifacts == []
    assert not manager.is_running(sid) and not manager.is_running(f"{pid}#{member}")


def test_registered_reader_stream_download_share_verified_bytes(direct_member):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    scripted(provider, write_then_reply())
    send(client, sid)
    artifact = manager.project_service().store.get(pid).artifacts[0]
    endpoint = f"/v1/sessions/{quote(sid, safe='')}/artifacts/stream"
    for query in ({"path": artifact.path}, {"path": artifact.path, "download": True}):
        response = client.get(endpoint, params=query)
        assert response.status_code == 200 and response.content == b"first bytes"
    head = client.head(endpoint, params={"path": artifact.path})
    assert head.status_code == 200 and head.content == b"" and head.headers["content-length"] == "11"
    coordinator = manager.project_service().store.get(pid).coordinator_agent_id
    wrong_sid = manager.project_member_conversation(pid, coordinator)["session_id"]
    assert not manager.read_artifact(wrong_sid, artifact.path)["ok"]
    alias = Path(artifact.source_path).with_name("alias.md")
    alias.symlink_to(artifact.path)
    assert not manager.read_artifact(sid, str(alias))["ok"]
    # 930 交付完整性: the registered snapshot lands read-only — clearing the bit is the actor
    # that got past the tool-layer refusal, which is what the digest check answers for.
    os.chmod(artifact.path, 0o600)
    Path(artifact.path).write_text("tampered bytes")
    assert not manager.read_artifact(sid, artifact.path)["ok"]
    assert client.get(endpoint, params={"path": artifact.path, "download": True}).status_code == 404


def test_stream_does_not_reopen_snapshot_after_hash_check(direct_member, monkeypatch):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    scripted(provider, write_then_reply())
    send(client, sid)
    artifact = manager.project_service().store.get(pid).artifacts[0]
    original = manager.checked_project_artifact

    def replace_after_check(*args):
        checked = original(*args)
        os.chmod(artifact.path, 0o600)
        Path(artifact.path).write_text("late replacement")
        return checked

    monkeypatch.setattr(manager, "checked_project_artifact", replace_after_check)
    response = client.get(f"/v1/sessions/{quote(sid, safe='')}/artifacts/stream", params={"path": artifact.path})
    assert response.status_code == 200 and response.content == b"first bytes"


def test_unproven_declaration_records_failure_without_fake_task(direct_member):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    (Path(manager.session_store.load(sid).workspace) / "old.md").write_text("unrelated old file")
    scripted(provider, [AssistantTurn(text="[Result](artifact:old.md)", finish_reason="stop")])
    send(client, sid)
    assert manager.project_service().store.get(pid).tasks == []
    assert manager.project_service().store.get(pid).artifacts == []
    turn = next(m["_project_delivery"] for m in engine.messages if "_project_delivery" in m)
    assert turn["state"] == "registration_failed" and turn["terminal_status"] == "completed"
    assert any(m.get("kind") == "project_delivery" for m in engine.messages)


def test_commit_then_sidecar_save_failure_finalizes_without_model_again(direct_member, monkeypatch):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    scripted(provider, write_then_reply())
    source = manager.project_delivery_source(sid)

    async def run():
        events = engine.run("write", project_delivery=source)
        async for _ in manager.project_delivery_events(sid, engine, events, source["source_turn_id"]):
            pass

    asyncio.run(run())
    real_save = manager.save

    def fail_registered(sid_, engine_):
        if engine_.project_delivery_turn(source["source_turn_id"])["state"] == "registered":
            raise OSError("synthetic outcome checkpoint failure")
        real_save(sid_, engine_)

    monkeypatch.setattr(manager, "save", fail_registered)
    outcome = asyncio.run(manager.finalize_project_delivery(sid, engine, source["source_turn_id"]))
    assert outcome["status"] == "registered" and outcome["audit_status"] == "incomplete"
    assert any(m.get("kind") == "project_delivery" and "已登记" in m.get("text", "") for m in engine.messages)
    assert len(manager.project_service().store.get(pid).artifacts) == 1
    saved = next(m["_project_delivery"] for m in manager.session_store.load(sid).messages if "_project_delivery" in m)
    assert saved["state"] == "prepared"
    calls = len(provider.inputs)
    restarted = SessionManager(data_dir=manager.data_dir, provider=provider)
    try:
        result = asyncio.run(restarted.retry_project_delivery(sid, source["source_turn_id"]))
        assert result["status"] == "registered"
        assert len(restarted.project_service().store.get(pid).artifacts) == 1
        assert len(provider.inputs) == calls
    finally:
        close(restarted)


def test_task_holds_member_claim_until_report_and_delivery_commit(direct_member, monkeypatch):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    service = manager.project_service()
    dispatched = service.dispatch(pid, frm=service.store.get(pid).coordinator_agent_id,
                                  to=member, title="Create report", instructions="Write a report")
    task = dispatched["task"]
    scripted(provider, [AssistantTurn(text="Completed report", finish_reason="stop")])
    original = service.commit_delivery
    checked = []

    def at_commit(**kwargs):
        assert manager.is_running(f"{pid}#{member}")
        assert not manager.try_mark_running(sid)
        checked.append(True)
        return original(**kwargs)

    monkeypatch.setattr(service, "commit_delivery", at_commit)
    result = asyncio.run(manager.run_project_task(pid, task.id))
    assert result["ok"] and checked == [True]
    assert manager.try_mark_running(sid)
    manager.mark_idle(sid)
    project = service.store.get(pid)
    report = project.artifacts[0]
    assert report.source_kind == "task_attempt" and report.task_id == task.id
    assert project.task(task.id).runs[-1]["artifact"] == report.source_path
    assert Path(result["artifact"]).read_text() == "Completed report"


def test_source_revoked_after_completion_has_visible_durable_notice(direct_member, monkeypatch):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    scripted(provider, write_then_reply())
    original = manager.finalize_project_delivery

    async def pause_before_finalizing(*args, **kwargs):
        project = manager.project_service().store.get(pid)
        project.status = "paused"
        manager.project_service().store.save(project)
        return await original(*args, **kwargs)

    monkeypatch.setattr(manager, "finalize_project_delivery", pause_before_finalizing)
    frames = send(client, sid)
    notices = [f["data"] for f in frames if f["type"] == "project_delivery_notice"]
    assert len(notices) == 1 and notices[0]["delivery_status"] == "registration_failed"
    assert "尚未完成登记" in notices[0]["text"]
    assert manager.project_service().store.get(pid).artifacts == []
    assert any(m.get("kind") == "project_delivery" for m in manager.session_store.load(sid).messages)


@pytest.mark.parametrize("steering", [False, True])
def test_retry_never_borrows_an_unmarked_later_user_turn(direct_member, steering):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    source = manager.project_delivery_source(sid)

    async def suspend():
        events = engine.run("canonical", project_delivery=source)
        await anext(events)
        if steering:
            engine.queue_steering("same request supplement")
            engine._inject_steering()
        else:
            engine.messages.append({"role": "user", "content": "unmarked later request"})
        await events.aclose()

    asyncio.run(suspend())
    engine._append_notice("error", "synthetic provider failure")
    assert manager.restore_project_delivery(sid, engine) == (source["source_turn_id"] if steering else "")
    assert provider.inputs == []


def test_pending_question_resume_registers_under_original_turn(direct_member):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    source = manager.project_delivery_source(sid)

    async def suspend():
        events = engine.run("canonical request", project_delivery=source)
        await anext(events)
        await events.aclose()

    asyncio.run(suspend())
    engine.messages.append({"role": "assistant", "content": None, "tool_calls": [{
        "id": "original-question", "type": "function", "function": {
            "name": "ask_user", "arguments": '{"question":"Proceed?","options":["Yes","No"]}'}}]})
    manager.save(sid, engine)
    item = manager.inbox.add_question(sid, "Proceed?", options=["Yes", "No"], tool_call_id="original-question")
    manager._engines.pop(sid)
    engine.executor.close()
    restored = manager.get_engine(sid)
    restored.approver = approve
    scripted(provider, write_then_reply())
    asyncio.run(manager.resolve_inbox(item.id, "Yes"))
    project = manager.project_service().store.get(pid)
    assert len(project.artifacts) == 1
    assert project.artifacts[0].source_turn_id == source["source_turn_id"]
    assert len(provider.inputs) == 2 and project.tasks == []
    assert not manager.is_running(sid) and not manager.is_running(f"{pid}#{member}")
