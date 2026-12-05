"""A paired Companion Edge decision releases only the original local file creation."""

import asyncio
import hashlib
import json
import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

from coworker.edge import EdgeKeyRing, open_content_frame, party_from_ring, seal_content_frame
from coworker.edge.sealed import DIRECTION_TO_DESKTOP, DIRECTION_TO_DEVICE
from coworker.edge.service import encode_bundle
from coworker.edge.write_approval import FileCreateSnapshot, WRITE_APPROVAL_SCHEMA
from coworker.mobile_relay import encode_task_payload, inbox_item_frame
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server.direct_body import serve_item_body
from coworker.server.manager import SessionManager
from coworker.tasks import FAILURE_APPROVAL_DENIED, STATE_FAILED, TERMINAL_STATES, new_task_id, task_item_id, task_session_id


pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires descriptor-relative file publishing")
CONTENT = "# Private review fixture\nA new report.\n"
FILE = "review.md"


class ReviewProvider(ProviderClient):
    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        if not any(message["role"] == "tool" for message in messages):
            return AssistantTurn(tool_calls=[ToolCall(
                "create-review", "write_file", {"path": FILE, "content": CONTENT},
            )])
        return AssistantTurn(text="Review completed. [Review](artifact:review.md)")


class Phone:
    async def pair(self, manager):
        self.ring = EdgeKeyRing(clock=time.time, window_seconds=300)
        invitation = manager.begin_device_pairing()
        pairing_id = invitation["pairing_id"]
        submitted = manager.submit_device_pairing(pairing_id=pairing_id, code=invitation["code"],
                                                  device_name="Fixture iPhone", platform="ios",
                                                  public_key=encode_bundle(self.ring.identity_public, self.ring.primary.public))
        assert submitted["ok"], submitted
        approved = await manager.decide_device_pairing(pairing_id, approve=True)
        assert approved["ok"], approved
        self.device_id = approved["device"]["device_id"]
        self.token = approved["credentials"]["access_token"]
        return self

    def frame(self, manager, item_id, resolution, *, revision=1, seal=True):
        route = {"device_id": self.device_id, "device_token": self.token, "item_id": item_id}
        if revision is not None:
            route["revision"] = revision
        payload = {**route, "kind": "answer", "resolution": resolution}
        if not seal:
            return payload
        return seal_content_frame(
            payload, {**route, "provider": "mobile"}, party=party_from_ring(self.ring, signer_id=self.device_id),
            recipient_public=manager.edge.ring.primary.public, direction=DIRECTION_TO_DESKTOP,
        )


class RelayCapture:
    def __init__(self):
        self.frames = []

    def state(self):
        return "live"

    async def send(self, frame):
        self.frames.append(frame)
        return True

    async def stop(self):
        pass


async def until(predicate):
    async def wait():
        while not (value := predicate()):
            await asyncio.sleep(0.01)
        return value

    return await asyncio.wait_for(wait(), timeout=8)


@pytest.fixture
async def manager(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    monkeypatch.setenv("KDNWORK_EDGE_MODE", "sealed")
    runtime = SessionManager(workspace=workspace, data_dir=state, provider=ReviewProvider())
    runtime._mobile_relay_hub = RelayCapture()
    yield runtime
    for task_id in runtime.task_runner.running():
        task = runtime._task_jobs.get(task_id)
        if task is not None:
            runtime.task_runner.stop(task_id)
            await asyncio.gather(task, return_exceptions=True)
    await runtime.aclose()


async def start(manager, phone):
    task_id = new_task_id()
    session_id = task_session_id(task_id)
    dispatch = phone.frame(manager, task_item_id(task_id), encode_task_payload(task_id=task_id, text="Save my review."))
    accepted = await manager.accept_mobile_frame(dispatch)
    assert accepted["ok"] and accepted["created"], accepted
    item, = await until(lambda: manager.inbox.pending(session_id))
    offer = manager._companion_write_approvals[item.id]
    workspace = Path(manager.session_store.load(session_id).workspace)
    return task_id, item, offer, workspace / FILE


def decision(offer, value="once", **changes):
    return json.dumps({"schema": WRITE_APPROVAL_SCHEMA, "binding_id": offer.binding_id,
                       "decision": value, **changes})


@pytest.mark.parametrize("value", ["once", "deny"])
async def test_live_paired_decision_creates_exactly_one_file_or_none(manager, value):
    origin = await Phone().pair(manager)
    other = await Phone().pair(manager)
    task_id, item, offer, target = await start(manager, origin)
    assert not target.exists()
    assert [route.target for route in manager._inbox_device_routes(item)] == [origin.device_id]
    for phone in (origin, other):
        assert serve_item_body(manager, item.id, "Bearer " + phone.token).status_code == 404

    plain = inbox_item_frame(item, device_id=origin.device_id)
    delivered = await until(lambda: [frame for frame in manager._mobile_relay_hub.frames
                                    if frame["kind"] == "inbox_item" and frame.get("item_id") == item.id])
    sealed, = delivered
    assert sealed["device_id"] == origin.device_id
    assert "write_approval" not in plain["item"] and f'"{FILE}"' not in json.dumps(sealed)
    inner = open_content_frame(sealed, ring=origin.ring, direction=DIRECTION_TO_DEVICE,
                               now=time.time(), peer_identity=manager.edge.ring.identity_public)
    assert inner["item"]["write_approval"] == offer.view()
    assert inner["item"]["write_approval"]["relative_path"] == FILE
    assert "Private review fixture" not in json.dumps(inner)

    answer = origin.frame(manager, item.id, decision(offer, value))
    responses = await asyncio.gather(*(manager.accept_mobile_frame(answer) for _ in range(3)))
    assert sum(reply.get("resolved", False) for reply in responses) == 1, responses
    final = await until(lambda: (task if (task := manager.tasks.get(task_id)).state in TERMINAL_STATES else None))
    notification = await until(lambda: manager.inbox.get(task_item_id(task_id)))
    readback = serve_item_body(manager, notification.id, "Bearer " + origin.token, include_delivery=True)
    assert readback.status_code == 200 and readback.headers["cache-control"] == "no-store"
    available = json.loads(readback.body)
    assert serve_item_body(manager, notification.id, "Bearer " + other.token, include_delivery=True).status_code == 404
    assert item.resolution == value
    assert item.resolved_by_device == origin.device_id
    repeated = await manager.accept_mobile_frame(answer)
    assert not repeated.get("resolved", False)
    rows = manager.audit_store.list(session_id=item.session_id, tool="write_file")
    assert sum(row["stage"] == "started" for row in rows) == int(value == "once")
    grants = manager.session_grants(item.session_id)
    assert not grants["tools"] and not grants["commands"]
    bindings = manager._engines[item.session_id].approvals.bindings
    if value == "once":
        assert target.read_text(encoding="utf-8") == CONTENT
        assert list(target.parent.iterdir()) == [target]
        binding, = bindings
        assert binding.token == offer.binding_id and binding.consumed
        expected = {
            "name": FILE, "sha256": hashlib.sha256(CONTENT.encode("utf-8")).hexdigest(),
            "markdown": CONTENT, "citations": [],
        }
        assert available["delivery"] == expected
        target.write_text("A later local edit", encoding="utf-8")
        reopened = SessionManager(workspace=target.parent, data_dir=manager.data_dir, provider=ReviewProvider())
        try:
            original = serve_item_body(reopened, notification.id, "Bearer " + origin.token, include_delivery=True)
            assert original.status_code == 200 and json.loads(original.body)["delivery"] == expected
        finally:
            await reopened.aclose()
    else:
        assert not bindings
        assert final.state == STATE_FAILED and final.failure_kind == FAILURE_APPROVAL_DENIED
        assert "delivery" not in available and not list(target.parent.iterdir())


async def test_wrong_target_device_stale_or_plain_decisions_leave_the_file_pending(manager, monkeypatch):
    origin = await Phone().pair(manager)
    other = await Phone().pair(manager)
    _, item, offer, target = await start(manager, origin)
    question = manager.inbox.add_question("another-conversation", "A regular question")
    attempts = [
        (other.frame(manager, item.id, decision(offer)), "write_approval_unavailable"),
        (origin.frame(manager, item.id, decision(offer, binding_id="another")), "invalid_write_approval"),
        (origin.frame(manager, item.id, decision(offer, "always_tool")), "invalid_write_approval"),
        (origin.frame(manager, item.id, decision(offer), revision=2), "stale_revision"),
        (origin.frame(manager, item.id, decision(offer), revision=None), "invalid_write_approval"),
        (origin.frame(manager, item.id, decision(offer), seal=False), "invalid_write_approval"),
        (origin.frame(manager, item.id, "once"), "invalid_write_approval"),
        (origin.frame(manager, question.id, decision(offer)), "write_approval_unavailable"),
    ]
    for frame, reason in attempts:
        reply = await manager.accept_mobile_frame(frame)
        assert not reply["ok"] and reply["code"] == reason, reply
        assert item.state == "pending" and not target.exists()
    assert question.state == "pending"
    assert (await manager.accept_mobile_frame(origin.frame(manager, question.id, "Ordinary reply", seal=False)))["resolved"]
    assert question.resolution == "Ordinary reply"

    monkeypatch.setitem(manager._companion_write_approvals, item.id, replace(offer, deadline=0))
    expired = await manager.accept_mobile_frame(origin.frame(manager, item.id, decision(offer)))
    assert expired == {"ok": False, "code": "write_approval_expired"}
    assert item.state == "pending" and not target.exists()


async def test_new_file_appearing_after_offer_is_preserved(manager):
    origin = await Phone().pair(manager)
    _, item, offer, target = await start(manager, origin)
    target.write_text("New user work\n", encoding="utf-8")
    reply = await manager.accept_mobile_frame(origin.frame(manager, item.id, decision(offer)))
    assert reply == {"ok": False, "code": "write_approval_changed"}
    assert target.read_text(encoding="utf-8") == "New user work\n"


async def test_worker_rechecks_the_approved_bytes_before_writing(manager, monkeypatch):
    origin = await Phone().pair(manager)
    task_id, item, offer, target = await start(manager, origin)
    engine = manager._engines[item.session_id]
    execute = engine._execute_tool_call

    def replace_content(call):
        call.arguments["content"] = "Changed after approval\n"
        return execute(call)

    monkeypatch.setattr(engine, "_execute_tool_call", replace_content)
    answer = await manager.accept_mobile_frame(origin.frame(manager, item.id, decision(offer)))
    assert answer["resolved"]
    await until(lambda: manager.tasks.get(task_id).state in TERMINAL_STATES)
    assert not target.exists() and not list(target.parent.iterdir())
    record = manager.session_store.load(item.session_id)
    assert any(message.get("role") == "tool" and "action_changed" in message.get("content", "")
               for message in record.messages)


async def test_persisted_prompt_never_reuses_a_previous_desktop_process_offer(manager):
    origin = await Phone().pair(manager)
    task_id, item, offer, target = await start(manager, origin)
    current = manager._task_jobs[task_id]
    assert manager.task_runner.stop(task_id)
    await asyncio.gather(current, return_exceptions=True)
    restarted = SessionManager(workspace=target.parent, data_dir=manager.data_dir, provider=ReviewProvider())
    try:
        persisted = restarted.inbox.get(item.id)
        assert persisted.state == "pending" and persisted.data["companion_write_approval"] is True
        reply = await restarted.accept_mobile_frame(origin.frame(restarted, item.id, decision(offer)))
        assert reply == {"ok": False, "code": "write_approval_unavailable"}
        assert persisted.state == "pending" and not target.exists()
    finally:
        await restarted.aclose()


def test_exclusive_publish_cannot_overwrite_a_target_that_arrived_after_capture(tmp_path):
    permissions = PermissionEngine(tmp_path)
    captured = FileCreateSnapshot.capture(permissions, {"path": FILE, "content": CONTENT, "overwrite": False})
    assert captured is not None
    target = tmp_path / FILE
    target.write_text("user file", encoding="utf-8")
    with pytest.raises(FileExistsError):
        captured.create(CONTENT)
    assert target.read_text(encoding="utf-8") == "user file"
    assert list(tmp_path.iterdir()) == [target]


def test_gate_declines_workspace_instructions_existing_links_and_wider_changes(tmp_path):
    permissions = PermissionEngine(tmp_path)
    (tmp_path / "linked.md").symlink_to(tmp_path / "missing.md")
    for path in ("AGENTS.md", "linked.md", "subfolder/review.md", "../review.md", ".hidden.md"):
        assert FileCreateSnapshot.capture(permissions, {"path": path, "content": CONTENT}) is None
    assert FileCreateSnapshot.capture(permissions, {"path": FILE, "content": CONTENT, "overwrite": True}) is None
