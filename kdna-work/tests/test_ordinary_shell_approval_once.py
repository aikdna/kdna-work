"""One HTTP approval must release one real ordinary-task shell invocation."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import re
import shlex
import socket
import sys

import httpx
import pytest
import uvicorn

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import create_app
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord
from coworker.tasks import TERMINAL_STATES, task_item_id, task_session_id


SCRIPT = r"""note() {
    timestamp=$(/usr/bin/perl -MTime::HiRes=time -e 'printf "%.0f", time() * 1000000000')
    printf '{"phase":"%s","pid":%s,"time_ns":%s}\n' "$1" "$$" "${timestamp:-0}" >> generator-events.jsonl
}
note start
/bin/sleep 0.055
printf 'one authorized write\n' >> generator-product.txt
note end
"""
CALL_ID = "fixture-shell-approval"


class LocalFixtureProvider(ProviderClient):
    def __init__(self, script: Path, *, propose: bool = True):
        self.calls = 0
        self.script = script
        self.propose = propose

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        if self.calls == 1 and self.propose:
            command = shlex.join(["/bin/sh", str(self.script)])
            return AssistantTurn(tool_calls=[
                ToolCall(id=CALL_ID, name="run_shell", arguments={"command": command}),
            ])
        return AssistantTurn(text="Fixture finished.")


async def _until(check):
    async def wait():
        while not (result := check()):
            await asyncio.sleep(0.01)
        return result

    return await asyncio.wait_for(wait(), 8)


@asynccontextmanager
async def _http(app):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, log_config=None))
        startup = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            await _until(lambda: server.started)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{listener.getsockname()[1]}", trust_env=False) as client:
                yield client
        finally:
            server.should_exit = True
            await asyncio.wait_for(startup, 8)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX local shell fixture")
async def test_one_http_approval_launches_one_generator_process(tmp_path, monkeypatch):
    state = tmp_path / "state"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = workspace / "generator.sh"
    script.write_text(SCRIPT, encoding="utf-8")
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    provider = LocalFixtureProvider(script)
    manager = SessionManager(workspace=workspace, data_dir=state, provider=provider)
    try:
        async with _http(create_app(manager)) as http:
            create = await http.post("/v1/tasks", json={"text": "Run the synthetic local generator."})
            assert create.status_code == 200, create.text
            task_id = create.json()["task"]["task_id"]
            session_id = task_session_id(task_id)
            pending = await _until(lambda: manager.inbox.pending(session_id))
            assert len(pending) == 1
            approval = pending[0]
            assert approval.kind == "approval" and approval.tool_call_id == CALL_ID
            record = manager.session_store.load(session_id)
            written = Path(record.workspace) / "generator-product.txt"
            witness = written.with_name("generator-events.jsonl")
            assert not written.exists() and not witness.exists()

            released = await http.post(f"/v1/inbox/{approval.id}/resolve", json={"resolution": "once"})
            assert released.status_code == 200 and released.json() == {"ok": True}, released.text
            await _until(lambda: manager.tasks.get(task_id).state in TERMINAL_STATES)
            lines = written.read_text(encoding="utf-8").splitlines()
            events = [json.loads(row) for row in witness.read_text(encoding="utf-8").splitlines()]
            starts = [event for event in events if event["phase"] == "start"]
            print(json.dumps({"create_requests": 1, "resolve_requests": 1, "tool_call_id": CALL_ID,
                              "events": events, "output_writes": len(lines)}))
            assert len(starts) == 1 and len(lines) == 1, (events, lines)
            assert [event["phase"] for event in events] == ["start", "end"]
            assert events[0]["pid"] == events[1]["pid"]
            assert not manager.is_running(session_id)
            repeated = await http.post(f"/v1/inbox/{approval.id}/resolve", json={"resolution": "deny"})
            assert repeated.json() == {"ok": False}
            assert not await manager.resolve_inbox(approval.id, "once", background=True, via="composer")
            assert manager.inbox.get(approval.id).resolution == "once"
            assert written.read_text(encoding="utf-8").splitlines() == lines
            audit = manager.audit_store.list(session_id=session_id, tool="run_shell")
            assert sum(row["stage"] == "started" for row in audit) == 1
            assert sum(row["stage"] == "approval_resolved" for row in audit) == 1
            assert [row["result"] for row in reversed(manager.list_inbox_audit(item_id=approval.id))] == [
                "ok", "lost_race", "lost_race",
            ]
    finally:
        await manager.aclose()


class NoticeProvider(ProviderClient):
    requests = {
        "Write draft A.": "draft",
        "Write final B.": "final",
        "Deliver C and optionally make a copy.": "copy",
        "请读取活动安排，直接在回复里告诉我东门几点开放。另存备忘录前请单独征求同意。": "reply",
        "Write and link the missing notice.": "missing",
    }

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        phase = next(self.requests[message["content"]] for message in messages
                     if message["role"] == "user" and message.get("content") in self.requests)
        steps = [message for message in messages if message["role"] == "tool"]
        if phase == "missing":
            return AssistantTurn(text="Done. [Notice](artifact:not-created.txt)")
        if not steps:
            source = "agenda.txt" if phase == "reply" else "notice.txt"
            return AssistantTurn(tool_calls=[ToolCall("read-notice", "read_file", {"path": source})])
        if len(steps) == 1:
            return AssistantTurn(tool_calls=[ToolCall(
                "change-notice", "run_shell", {"command": f"/bin/sh .fixture/notice.sh {phase}"},
            )])
        if len(steps) == 2 and phase == "copy":
            return AssistantTurn(tool_calls=[ToolCall(
                "deliver-notice", "write_file", {"path": "notice-c.txt", "content": "Notice C\n"},
            )])
        if phase == "reply":
            gate_time = re.search(r"\b\d\d:\d\d\b", steps[0]["content"])
            assert gate_time is not None
            return AssistantTurn(text=f"东门 {gate_time[0]} 开放。")
        # Keep success-looking model wording identical even when permission was denied.
        artifact = "notice-c.txt" if phase == "copy" else "notice.txt"
        return AssistantTurn(text=f"Done. [Notice](artifact:{artifact})")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX local shell fixture")
async def test_denied_ordinary_write_is_not_reported_as_delivery(tmp_path, monkeypatch):
    state = tmp_path / "state"
    workspace = tmp_path / "workspace"
    fixture = workspace / ".fixture"
    fixture.mkdir(parents=True)
    (fixture / "notice.sh").write_text(
        "printf '%s\\n' \"$1\" >> invocation-log.txt\n"
        "case \"$1\" in\n"
        "  draft) printf 'Draft A\\n' > notice.txt;;\n"
        "  final) printf 'Final B\\n' > notice.txt;;\n"
        "  copy) /bin/cp notice.txt notice-copy.txt;;\n"
        "  reply) /bin/cp agenda.txt optional-memo.txt;;\n"
        "esac\n", encoding="utf-8",
    )
    notice = workspace / "notice.txt"
    notice.write_text("Initial notice\n", encoding="utf-8")
    (workspace / "agenda.txt").write_text("东门开放时间 17:40。\n", encoding="utf-8")
    before = notice.read_bytes(), notice.stat().st_mtime_ns
    witness = workspace / "invocation-log.txt"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))

    async def create(http, text):
        response = await http.post("/v1/tasks", json={"text": text, "selection": "none"})
        assert response.status_code == 200, response.text
        return response.json()["task"]["task_id"]

    async def decide(http, manager, task_id, resolution):
        pending = await _until(lambda: manager.inbox.pending(task_session_id(task_id)))
        approval, = pending
        reply = await http.post(f"/v1/inbox/{approval.id}/resolve", json={"resolution": resolution})
        assert reply.status_code == 200 and reply.json() == {"ok": True}, reply.text
        assert manager.inbox.get(approval.id).resolution == resolution
        return approval.id

    async def readback(http, manager, task_id):
        await _until(lambda: manager.inbox.get(task_item_id(task_id)))
        tasks = (await http.get("/v1/tasks")).json()["tasks"]
        row = next(task for task in tasks if task["task_id"] == task_id)
        detail = (await http.get(f"/v1/tasks/{task_id}")).json()["task"]
        items = (await http.get("/v1/inbox", params={"session_id": task_session_id(task_id)})).json()["items"]
        item = next(row for row in items if row["id"] == task_item_id(task_id))
        projection = [row["state"], detail["state"], item["data"]["state"], item["title"]]
        print(json.dumps({"task_id": task_id, "projections": projection, "reason": row["failure_kind"]}, ensure_ascii=False))
        return row, detail, item

    manager = SessionManager(workspace=workspace, data_dir=state, provider=NoticeProvider())
    try:
        async with _http(create_app(manager)) as http:
            draft = await create(http, "Write draft A.")
            assert before == (notice.read_bytes(), notice.stat().st_mtime_ns)
            denied_id = await decide(http, manager, draft, "deny")
            row, detail, notification = await readback(http, manager, draft)
            assert before == (notice.read_bytes(), notice.stat().st_mtime_ns) and not witness.exists()
            audit = manager.audit_store.list(session_id=task_session_id(draft), tool="run_shell")
            assert not any(event["stage"] == "started" for event in audit)
            assert row["state"] == detail["state"] == notification["data"]["state"] == "failed"
            assert row["failure_kind"] == "approval_denied"
            assert "未执行" in notification["body"] and not notification["title"].startswith("已完成")
    finally:
        await manager.aclose()

    reopened = SessionManager(workspace=workspace, data_dir=state, provider=NoticeProvider())
    try:
        async with _http(create_app(reopened)) as http:
            assert await readback(http, reopened, draft) == (row, detail, notification)
            assert reopened.inbox.get(denied_id).resolution == "deny"
            assert before == (notice.read_bytes(), notice.stat().st_mtime_ns) and not witness.exists()

            final = await create(http, "Write final B.")
            assert final != draft and before == (notice.read_bytes(), notice.stat().st_mtime_ns)
            assert await decide(http, reopened, final, "once") != denied_id
            allowed, _, delivered_notice = await readback(http, reopened, final)
            assert allowed["state"] == "answered" and delivered_notice["title"].startswith("已完成")
            assert notice.read_text() == "Final B\n" and witness.read_text().splitlines() == ["final"]

            partial = await create(http, "Deliver C and optionally make a copy.")
            await decide(http, reopened, partial, "deny")
            await decide(http, reopened, partial, "once")
            usable, _, delivered_optional = await readback(http, reopened, partial)
            assert usable["state"] == "answered" and delivered_optional["title"].startswith("已完成")
            assert (workspace / "notice-c.txt").read_text() == "Notice C\n"
            assert not (workspace / "notice-copy.txt").exists() and witness.read_text().splitlines() == ["final"]

            missing = await create(http, "Write and link the missing notice.")
            absent, _, missing_notice = await readback(http, reopened, missing)
            assert absent["state"] == "failed" and absent["failure_kind"] == "artifact_unavailable"
            assert not missing_notice["title"].startswith("已完成")

            reply = await create(http, "请读取活动安排，直接在回复里告诉我东门几点开放。另存备忘录前请单独征求同意。")
            await decide(http, reopened, reply, "deny")
            text_row, text_detail, text_notice = await readback(http, reopened, reply)
            assert text_row["state"] == "answered" and text_row["file_operation_denied"] is True
            assert text_row["result"] == text_detail["result"] == "东门 17:40 开放。"
            assert "东门 17:40 开放。" in text_notice["body"] and "未获批准" in text_notice["body"]
            assert not text_notice["title"].startswith("已完成")
            assert not (workspace / "optional-memo.txt").exists() and witness.read_text().splitlines() == ["final"]
    finally:
        await reopened.aclose()

    cold_reply = SessionManager(workspace=workspace, data_dir=state, provider=NoticeProvider())
    try:
        async with _http(create_app(cold_reply)) as http:
            assert await readback(http, cold_reply, reply) == (text_row, text_detail, text_notice)
    finally:
        await cold_reply.aclose()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX local shell fixture")
@pytest.mark.parametrize("checkpoint", ["pending", "executing", "unknown"])
async def test_reopened_approval_only_launches_a_call_that_has_never_started(tmp_path, monkeypatch, checkpoint):
    state = tmp_path / "state"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = workspace / "generator.sh"
    script.write_text(SCRIPT, encoding="utf-8")
    command = shlex.join(["/bin/sh", str(script)])
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    session_id = task_session_id("t000000000001")
    provider = LocalFixtureProvider(script, propose=False)
    first = SessionManager(workspace=workspace, data_dir=state, provider=provider)
    messages = [
        {"role": "user", "content": "Run the synthetic generator."},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": CALL_ID, "type": "function", "function": {
                "name": "run_shell", "arguments": json.dumps({"command": command}),
            }},
        ]},
    ]
    if checkpoint == "executing":
        messages.append({"role": "notice", "kind": "tool_executing", "tool_call_id": CALL_ID, "tool": "run_shell"})
    elif checkpoint == "unknown":
        messages.append({"role": "tool", "tool_call_id": CALL_ID, "name": "run_shell", "content": json.dumps({
            "completion_state": "unknown", "completion_reason": "stream_eof",
        })})
    first.session_store.save(SessionRecord(session_id=session_id, workspace=str(workspace), model="",
                                          mode="interactive", title="Fixture", messages=messages))
    old_item = first.inbox.add_approval(session_id, "Run the synthetic generator?", tool_call_id=CALL_ID)
    await first.aclose()

    reopened = SessionManager(workspace=workspace, data_dir=state, provider=provider)
    try:
        async with _http(create_app(reopened)) as http:
            history = await http.get(f"/v1/sessions/{session_id}/messages")
            assert history.status_code == 200
            reply = await http.post(f"/v1/inbox/{old_item.id}/resolve", json={"resolution": "once"})
            assert reply.json() == {"ok": True}, reply.text
            # Even a previously collected execution batch must respect newer decisive evidence.
            engine = reopened.get_engine(session_id)
            stale_call = ToolCall(id=CALL_ID, name="run_shell", arguments={"command": command})
            events = [event async for event in engine._handle_tool_calls([stale_call])]
            assert not any(event.type.value == "tool_started" for event in events)
            product = workspace / "generator-product.txt"
            if checkpoint == "pending":
                assert product.read_text(encoding="utf-8").splitlines() == ["one authorized write"]
            else:
                assert not product.exists()
            repeated = await http.post(f"/v1/inbox/{old_item.id}/resolve", json={"resolution": "once"})
            assert repeated.json() == {"ok": False}
    finally:
        await reopened.aclose()
