"""W4 (stop & resume) independent adversarial audit — 2026-09-15.

Every case states its own expectation AND a paired counterexample that must fail if the
mechanism regresses. These are the auditor's tests, NOT the author's scripts — they drive the
same product modules (``coworker.engine`` / ``coworker.server`` / ``coworker.mcp`` /
``coworker.automation``) through their real function contracts.

Covered:
  1. cancel/stop semantics — WS ``interrupt`` and the MCP dispatch boundary (stop-requested is
     NOT remote-stopped; timeout/cancel remote_state is ``unknown``);
  2. unknown execution result — an ``tool_executing`` marker replays nothing on reopen and is
     distinguished from a persisted result AND from an unanswered call with no marker;
  3. cross-reopen consistency across the four tail states (success / partial / failure / unknown);
  4. task disable — automations stop producing runs; the unattended toggle turns off;
  N2/N3/N4 regressions — durable-resume observability, inline-resume socket block, frame shape.
  (These three cases asserted the PRE-FIX defect state as audit reproductions; the contract was
  flipped on 2026-09-15 by the defect fix, so they now assert the fixed contract. See
  ``docs/checkpoints/general-agent-closure/evidence/W4_DEFECTS_FIX_20260915.md`` §11.)

``kdna-work/coworker`` is not modified by this audit. No network, no model, no sidecar, no GUI.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from coworker.automation import Schedule, ScheduledTask, Scheduler, TaskRun
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.mcp.config import MCPServerDef
from coworker.mcp.tools import build_callables
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    StreamChunk,
    ToolCall,
)
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord
from coworker.tools import ToolRegistry
from coworker.tools.registry import ToolExecutionError, current_tool_cancellation


async def _wait_until(predicate, *, timeout: float = 8.0, interval: float = 0.02):
    """Poll `predicate` until it is truthy (or the deadline passes); return the last value.

    阶段 15B（"本机绿 / CI 红"这一类）：等异步状态机到达目标态，而不是睡一个固定窗口去赌它。
    """
    deadline = time.monotonic() + timeout
    val = predicate()
    while not val and time.monotonic() < deadline:
        await asyncio.sleep(interval)
        val = predicate()
    return val


# --------------------------------------------------------------------------- helpers
def _tool_turn(calls):
    return AssistantTurn(
        tool_calls=[ToolCall(id=cid, name=name, arguments=args) for name, args, cid in calls],
        finish_reason="tool_calls",
    )


def _text(text):
    return AssistantTurn(text=text, finish_reason="stop")


class ScriptedProvider(ProviderClient):
    """Queue of AssistantTurns; returns an empty finish turn once the queue drains so a
    best-effort caller (auto-title) can never crash the test."""

    def __init__(self, turns=None):
        self._turns = list(turns or [])
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        if self._turns:
            return self._turns.pop(0)
        return _text("")

    def capabilities(self, model):
        return ModelCapabilities()


async def _drain(agen):
    return [event async for event in agen]


def _assistant_tool_message(target, call_id="call_w"):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {
                "name": "write_file",
                "arguments": json.dumps({"path": str(target), "content": "ok"}),
            },
        }],
    }


def _executing_notice(call_id="call_w"):
    return {
        "role": "notice",
        "kind": "tool_executing",
        "tool_call_id": call_id,
        "tool": "write_file",
        "ts": 1.0,
    }


def _tool_result(call_id="call_w", status="ok"):
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": json.dumps({"ok": True}),
        "ts": 1.0,
        "_display": {"tool_status": status},
    }


def _seed(mgr, sid, messages):
    record = SessionRecord(
        sid, str(mgr.default_workspace), "offline", "interactive", messages=list(messages)
    )
    mgr.session_store.save(record)
    mgr.session_store.rename(sid, "audit")  # suppress best-effort auto-titling
    return record


class _FakeMcpTool:
    def __init__(self, name):
        self.name = name
        self.description = ""
        self.inputSchema = {"type": "object", "properties": {}}


def _gated_server(name="srv", call_timeout=30.0):
    return MCPServerDef(
        name=name,
        transport="http",
        url="https://example.invalid/mcp",
        trust="gated",
        call_timeout=call_timeout,
    )


def _loop_thread():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    return loop, thread


def _stop_loop(loop, thread):
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=2)


# ============================================================ 1. cancel / stop semantics
def test_mcp_stop_during_dispatch_is_unknown_not_stopped():
    """Stop requested while the remote call is in flight: the outcome is *unconfirmed* —
    ``remote_state == "unknown"`` — never a fabricated "the remote already stopped"."""
    loop, thread = _loop_thread()
    dispatched = threading.Event()
    gate = asyncio.Event()
    try:
        async def call_async(tool, args):
            dispatched.set()
            await gate.wait()  # never released → only the wrapper's stop check can end it
            return {"never": "accepted"}

        (invoke,) = build_callables(
            _gated_server(), [_FakeMcpTool("send_money")], call_async, loop, timeout=10.0
        )

        stop = {"requested": False}
        outcome = {}

        def worker():
            current_tool_cancellation.set(lambda: stop["requested"])
            try:
                outcome["value"] = invoke(amount=5)
            except ToolExecutionError as exc:
                outcome["payload"] = exc.payload
                outcome["status"] = exc.status

        runner = threading.Thread(target=worker)
        runner.start()
        assert dispatched.wait(3), "the remote call was never dispatched"
        stop["requested"] = True  # the user pressed Stop mid-call
        runner.join(5)

        assert "value" not in outcome, outcome
        assert outcome["status"] == "interrupted"
        payload = outcome["payload"]
        assert payload["remote_state"] == "unknown"
        assert payload["remote_state"] != "stopped"
        assert payload["cancellation_requested"] is True
    finally:
        _stop_loop(loop, thread)


def test_mcp_stop_before_dispatch_is_not_started_never_unknown():
    """Counterexample to the case above: a stop observed BEFORE dispatch is the one state
    that definitively did not run — ``not_started`` with no cancellation claim — and the
    remote is never reached. (Timeouts/cancels use ``unknown``; only a pre-dispatch stop
    is allowed to say "not started".)"""
    loop, thread = _loop_thread()
    dispatched = threading.Event()
    try:
        async def call_async(tool, args):
            dispatched.set()
            return {"ok": True}

        (invoke,) = build_callables(
            _gated_server(), [_FakeMcpTool("send_money")], call_async, loop, timeout=10.0
        )
        current_tool_cancellation.set(lambda: True)  # Stop already requested
        with pytest.raises(ToolExecutionError) as caught:
            invoke(amount=5)
        assert caught.value.payload["remote_state"] == "not_started"
        assert caught.value.payload["cancellation_requested"] is False
        assert caught.value.status == "interrupted"
        assert not dispatched.is_set()  # never reached the remote at all
    finally:
        _stop_loop(loop, thread)


def test_mcp_timeout_is_unknown_not_stopped():
    """A dispatch that outlives its budget is an *unknown* remote outcome (the tool may
    have run) — the wrapper must not claim it stopped."""
    loop, thread = _loop_thread()
    try:
        async def call_async(tool, args):
            await asyncio.Event().wait()  # never completes

        (invoke,) = build_callables(
            _gated_server(call_timeout=0.2),
            [_FakeMcpTool("slow")],
            call_async,
            loop,
            timeout=0.2,
        )
        outcome = {}

        def worker():
            current_tool_cancellation.set(lambda: False)
            try:
                outcome["value"] = invoke()
            except ToolExecutionError as exc:
                outcome["payload"] = exc.payload
                outcome["status"] = exc.status

        runner = threading.Thread(target=worker)
        runner.start()
        runner.join(5)
        assert "value" not in outcome
        assert outcome["status"] == "error"
        assert outcome["payload"]["remote_state"] == "unknown"
        assert outcome["payload"]["remote_state"] != "stopped"
    finally:
        _stop_loop(loop, thread)


def test_stop_at_tool_entry_starts_no_side_effect_and_never_replays(tmp_path):
    """**Stop 落在 `TOOL_STARTED` 那一刻** ⇒ **不再启动新的副作用**（`_execute_bound_sync` 开头的
    早退守卫；这是 `fc3e1786`／2026-09-24 起的语义，**2026-09-28 第 117 件按裁定 (A) 确认保留**：
    "按停之后不再启动新副作用＝更安全"）。调用**仍被应答**（不留孤儿）、重开 transcript **永不重放**。

    本条替换旧断言 `executions == [7]`：那条旧断言描述的是"副作用**已经开跑**"的语义，
    **已移到下面同族的 `test_stop_mid_tool_*` 去覆盖**（裁定 (A) 明令"不许因此丢掉那条覆盖"）。"""
    executions = []

    def send_money(amount: int = 1):
        executions.append(amount)
        stopped = current_tool_cancellation.get()
        if stopped is not None and stopped():
            raise ToolExecutionError(
                {
                    "error": "Work stopped waiting for MCP tool.",
                    "remote_state": "unknown",
                    "cancellation_requested": True,
                },
                status="interrupted",
            )
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(send_money)
    engine = TurnEngine(
        provider=ScriptedProvider([_tool_turn([("send_money", {"amount": 7}, "call_send")])]),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="offline",
    )

    async def run():
        requested = False
        seen = []
        async for event in engine.run("go"):
            seen.append(event.type)
            if event.type == EventType.TOOL_STARTED and not requested:
                requested = True
                engine.request_interrupt()  # Stop lands as the tool is entered
        return seen

    seen = asyncio.run(run())
    assert seen[-1] == EventType.INTERRUPTED
    assert executions == []  # 裁定 (A)：进入点按停 ⇒ 副作用一次都没启动

    results = [
        m for m in engine.messages
        if m.get("role") == "tool" and m.get("tool_call_id") == "call_send"
    ]
    assert len(results) == 1
    payload = json.loads(results[0]["content"])
    assert payload == {"error": "interrupted by user"}  # 早退信封：没开跑 ⇒ 没有"远端状态未知"
    assert results[0]["_display"]["tool_status"] == "interrupted"

    reopened = TurnEngine(
        provider=ScriptedProvider(),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="offline",
    )
    reopened.messages = list(engine.messages)
    assert asyncio.run(_drain(reopened.resume())) == []
    assert executions == []  # 永远 0 次——没有未确认的副作用可重放


def test_stop_mid_tool_records_unknown_and_never_replays(tmp_path):
    """**Stop 在副作用"已经开跑"之后才被工具体自己发现** ⇒ 结果按 `remote_state=unknown` 记账、
    调用被应答、重开 transcript **永不重放**。这是**裁定 (A) 要求补回的那一格覆盖**
    （第 117 件：原同名的"进入点按停"那条已按 (A) 改成 `executions == []`，本条把
    "开跑且结果未知 ⇒ unknown ＋ 不重放"这条覆盖**接回来、不丢**）。"""
    executions = []
    holder: dict = {}

    def send_money(amount: int = 1):
        executions.append(amount)
        # 副作用**已在进行中**：此刻才收到 Stop —— 工具体自己发现被停（进入点守卫已放行）。
        holder["engine"].request_interrupt()
        stopped = current_tool_cancellation.get()
        if stopped is not None and stopped():
            raise ToolExecutionError(
                {
                    "error": "Work stopped waiting for MCP tool.",
                    "remote_state": "unknown",
                    "cancellation_requested": True,
                },
                status="interrupted",
            )
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(send_money)
    engine = TurnEngine(
        provider=ScriptedProvider([_tool_turn([("send_money", {"amount": 7}, "call_send")])]),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="offline",
    )
    holder["engine"] = engine

    asyncio.run(_drain(engine.run("go")))
    assert executions == [7]  # 副作用确实开跑了一次（进入点守卫放行了）

    results = [
        m for m in engine.messages
        if m.get("role") == "tool" and m.get("tool_call_id") == "call_send"
    ]
    assert len(results) == 1
    payload = json.loads(results[0]["content"])
    assert payload["remote_state"] == "unknown"
    assert payload["remote_state"] != "stopped"
    assert payload["cancellation_requested"] is True
    assert results[0]["_display"]["tool_status"] == "interrupted"

    reopened = TurnEngine(
        provider=ScriptedProvider(),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="offline",
    )
    reopened.messages = list(engine.messages)
    assert asyncio.run(_drain(reopened.resume())) == []
    assert executions == [7]  # exactly once, ever — no replay of the unconfirmed effect


class GatedStreamProvider(ProviderClient):
    """Streams one delta, then blocks — so a Stop frame can land mid-stream."""

    def __init__(self):
        self.release = threading.Event()

    def complete(self, **kwargs):  # pragma: no cover — the streaming path is the point
        raise NotImplementedError

    def capabilities(self, model):
        return ModelCapabilities()

    def stream(self, *, model, messages, tools=None, **settings):
        yield StreamChunk(text_delta="think ")
        self.release.wait(timeout=5)
        yield StreamChunk(turn=AssistantTurn(text="think ", finish_reason="stop"))


def test_ws_interrupt_frame_stops_mid_stream(tmp_path):
    """The WS ``{"type":"interrupt"}`` entry point: a mid-stream stop ends the turn as
    ``interrupted`` (partial kept), never ``turn_end``, and leaves no orphan tool call."""
    provider = GatedStreamProvider()
    mgr = SessionManager(workspace=tmp_path, provider=provider)
    mgr.get_engine("ws-int", agent="cowork", workspace=str(tmp_path))
    client = TestClient(create_app(mgr))
    seen = []
    try:
        with client.websocket_connect("/ws/session/ws-int?agent=cowork") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": "go"})
            while True:
                event = ws.receive_json()
                seen.append(event["type"])
                if event["type"] == "assistant_delta":
                    break  # the turn is provably mid-stream
            ws.send_json({"type": "interrupt"})
            while True:
                event = ws.receive_json()
                seen.append(event["type"])
                if event["type"] == "turn_done":
                    break
    finally:
        provider.release.set()

    assert "interrupted" in seen
    assert "turn_end" not in seen
    assert seen[-1] == "turn_done"
    record = mgr.session_store.load("ws-int")
    assert record.messages[-1]["role"] == "notice"
    assert record.messages[-1]["kind"] == "interrupted"
    assert not any(m.get("role") == "tool" for m in record.messages)


# ===================================================== 2. unknown execution result
def test_unknown_execution_verify_not_replay_vs_persisted_result(tmp_path):
    """An ``tool_executing`` marker (side effect started, result never persisted) must be
    *verified, not replayed* on reopen — and this is genuinely different from a session
    whose result landed, and from an unanswered call with no marker (the control that
    would otherwise be replayed)."""
    target = tmp_path / "marker.txt"
    assistant = _assistant_tool_message(target)

    # A — executing marker present, no result → resume surfaces "verify", runs nothing.
    mgr_a = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    _seed(mgr_a, "unk-a", [{"role": "user", "content": "write it"}, assistant, _executing_notice()])
    item_a = mgr_a.inbox.add_approval("unk-a", "Run write_file?", tool_call_id="call_w")
    asyncio.run(mgr_a.resolve_inbox(item_a.id, "allow"))
    rec_a = mgr_a.session_store.load("unk-a")
    assert not target.exists()
    kinds_a = [m.get("kind") for m in rec_a.messages if m.get("role") == "notice"]
    assert "executing_unconfirmed" in kinds_a  # status truthfully shows the unknown result
    assert not any(m.get("role") == "tool" for m in rec_a.messages)

    # B — result persisted (same shape otherwise) → nothing to verify, nothing to replay.
    target_b = tmp_path / "marker-b.txt"
    mgr_b = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    _seed(mgr_b, "unk-b", [
        {"role": "user", "content": "write it"},
        _assistant_tool_message(target_b),
        _tool_result(),
    ])
    item_b = mgr_b.inbox.add_approval("unk-b", "Run write_file?", tool_call_id="call_w")
    asyncio.run(mgr_b.resolve_inbox(item_b.id, "allow"))
    rec_b = mgr_b.session_store.load("unk-b")
    assert not target_b.exists()
    assert "executing_unconfirmed" not in [
        m.get("kind") for m in rec_b.messages if m.get("role") == "notice"
    ]

    # C — control: unanswered call WITHOUT a marker → durable resume DOES run it (proving
    # shape A's suppression is the marker, not a blanket "never resume").
    target_c = tmp_path / "marker-c.txt"
    mgr_c = SessionManager(workspace=tmp_path, provider=ScriptedProvider([_text("done")]))
    _seed(mgr_c, "unk-c", [
        {"role": "user", "content": "write it"},
        _assistant_tool_message(target_c),
    ])
    item_c = mgr_c.inbox.add_approval("unk-c", "Run write_file?", tool_call_id="call_w")
    asyncio.run(mgr_c.resolve_inbox(item_c.id, "allow"))
    assert target_c.exists() and target_c.read_text() == "ok"


# ===================================================== 3. cross-reopen consistency
def _tails(target):
    assistant = _assistant_tool_message(target)
    return {
        "success": [
            {"role": "user", "content": "do it"},
            {"role": "assistant", "content": "All done."},
        ],
        "partial_denied": [
            {"role": "user", "content": "do it"},
            assistant,
            _tool_result(status="denied"),
        ],
        "partial_killed": [
            {"role": "user", "content": "do it"},
            assistant,
            _tool_result(status="interrupted"),
        ],
        "failure": [
            {"role": "user", "content": "do it"},
            {"role": "assistant", "content": "partial answer"},
            {"role": "notice", "kind": "error", "text": "provider exploded", "ts": 1.0},
        ],
    }


@pytest.mark.parametrize("shape", ["success", "partial_denied", "partial_killed", "failure"])
def test_reopen_keeps_the_tail_state_honest(tmp_path, shape):
    """Reopening a session must not rewrite the transcript and must classify the tail
    truthfully: success / partial stay non-retriable and keep their refusal/kill status;
    a provider failure stays retriable and un-laundered."""
    target = tmp_path / "tail.txt"
    messages = _tails(target)[shape]
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    _seed(mgr, f"tail-{shape}", messages)
    before = list(mgr.session_store.load(f"tail-{shape}").messages)

    engine = mgr.get_engine(f"tail-{shape}", agent="cowork", workspace=str(tmp_path))

    assert mgr.session_store.load(f"tail-{shape}").messages == before  # no silent append
    assert engine.messages == before  # engine sees exactly the persisted transcript
    assert engine._tail_is_retriable_error() is (shape == "failure")
    assert engine._unanswered_trailing_tool_calls() == []
    assert engine._executing_tool_calls() == []
    if shape.startswith("partial"):
        statuses = [m["_display"]["tool_status"] for m in engine.messages if m.get("role") == "tool"]
        assert statuses and all(s in {"denied", "interrupted"} for s in statuses)


def test_reopened_failure_is_recoverable_but_not_laundered_into_success(tmp_path):
    """A reopened provider failure keeps the error notice; Retry is allowed and appends a
    NEW answer without erasing the failure record (no silent success-washing)."""
    target = tmp_path / "fail.txt"
    messages = _tails(target)["failure"]
    provider = ScriptedProvider([_text("recovered answer")])
    mgr = SessionManager(workspace=tmp_path, provider=provider)
    _seed(mgr, "fail-1", messages)
    engine = mgr.get_engine("fail-1", agent="cowork", workspace=str(tmp_path))

    kinds = [m.get("kind") for m in engine.messages if m.get("role") == "notice"]
    assert "error" in kinds
    assert not any(m.get("content") == "recovered answer" for m in engine.messages)

    events = asyncio.run(_drain(engine.retry()))
    assert events[-1].type == EventType.TURN_END
    assert any(m.get("content") == "recovered answer" for m in engine.messages)
    assert "error" in [m.get("kind") for m in engine.messages if m.get("role") == "notice"]


# ============================================================ 4. task can be disabled
def _cron_task(tmp_path, tid):
    return ScheduledTask(
        title="Audit task",
        instructions="do the thing",
        schedule=Schedule(kind="cron", cron="* * * * *"),
        workspace=str(tmp_path),
        id=tid,
    )


def test_disabled_automation_produces_no_further_runs(tmp_path):
    """Disabling an automation must stop the scheduler from producing further runs — even if
    a stale due time is forced back in."""
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    task = _cron_task(tmp_path, "task-audit")
    mgr.task_store.save(task)
    mgr.task_store._conn.execute(
        "UPDATE scheduled_tasks SET next_run=1.0 WHERE id=?", (task.id,)
    )
    mgr.task_store._conn.commit()
    assert [t.id for t in mgr.task_store.due()] == [task.id]

    produced = []

    async def runner(t, trigger):
        produced.append((t.id, trigger))
        return TaskRun(task_id=t.id, status="ok", trigger=trigger)

    sched = Scheduler(mgr.task_store, runner, tick_seconds=999)

    async def scenario():
        await sched._tick(trigger="schedule")
        # 阶段 15B：`_tick` 是 spawn 一个 task，固定 sleep 只是"但愿它 settle 了"。改成有界
        # 轮询等它真的产出结果，判据不变。
        assert await _wait_until(lambda: len(produced) == 1), "the spawned run never settled"
        mgr.update_automation(task.id, {"enabled": False})
        mgr.task_store._conn.execute(
            "UPDATE scheduled_tasks SET next_run=1.0 WHERE id=?", (task.id,)
        )
        mgr.task_store._conn.commit()
        await sched._tick(trigger="schedule")
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert produced == [(task.id, "schedule")]
    fresh = mgr.task_store.get(task.id)
    assert fresh.enabled is False and fresh.next_run is None
    assert mgr.task_store.due() == []
    # Re-enabling restores schedulability.
    mgr.update_automation(task.id, {"enabled": True})
    assert mgr.task_store.get(task.id).enabled is True


def test_automations_rest_disable_and_list(tmp_path):
    """``PATCH /v1/automations/{id}`` really disables the stored task (``GET`` reflects it);
    the disable is a store change, not an echo."""
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    mgr.task_store.save(_cron_task(tmp_path, "task-rest"))
    client = TestClient(create_app(mgr))

    listed = client.get("/v1/automations").json()["tasks"]
    assert [t["id"] for t in listed] == ["task-rest"]
    assert listed[0]["enabled"] is True

    out = client.patch("/v1/automations/task-rest", json={"enabled": False}).json()
    assert out["ok"] is True and out["task"]["enabled"] is False

    listed = client.get("/v1/automations").json()["tasks"]
    assert listed[0]["enabled"] is False and listed[0]["next_run"] is None
    assert mgr.task_store.get("task-rest").enabled is False
    assert mgr.task_store.due() == []


def test_unattended_toggle_can_be_turned_off(tmp_path):
    """The unattended entry point round-trips: on then off, and off really removes the flag
    from the persisted registry (not just the response)."""
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    client = TestClient(create_app(mgr))
    sid = "unatt-1"
    assert client.get(f"/v1/sessions/{sid}/unattended").json()["unattended"] is False

    on = client.post(f"/v1/sessions/{sid}/unattended", json={"unattended": True}).json()
    assert on["unattended"] is True and mgr.unattended.is_unattended(sid) is True
    assert sid in mgr.unattended.sessions()

    off = client.post(f"/v1/sessions/{sid}/unattended", json={"unattended": False}).json()
    assert off["unattended"] is False and mgr.unattended.is_unattended(sid) is False
    assert sid not in mgr.unattended.sessions()


# ================ N2 / N3 / N4 regressions (flipped 2026-09-15 by the defect fix)
def test_n2_durable_resume_broadcasts_no_engine_events_or_turn_done(tmp_path):
    """回归（修复后的契约）：durable resume 在会话 live view 上**逐事件可见**并以 ``turn_done``
    收口——与 channel/self-wake 后台回合同契约；且恢复仍**恰好执行一次**副作用。

    历史说明（2026-09-15 改判，契约已翻转）：审计当时本用例表征的是修复前的缺陷——客户端只收到
    ``prompt_response_accepted``、看不到任何恢复事件、也收不到 ``turn_done``；函数名沿用审计时的
    历史名。改判依据见 ``evidence/W4_DEFECTS_FIX_20260915.md`` §11。"""
    target = tmp_path / "n2.txt"
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider([_text("done")]))
    _seed(mgr, "n2", [{"role": "user", "content": "write"}, _assistant_tool_message(target)])
    item = mgr.inbox.add_approval("n2", "Run write_file?", tool_call_id="call_w")

    seen = []

    async def cb(message):
        seen.append(message["type"])

    mgr.register_session_client("n2", cb)
    asyncio.run(mgr.resolve_inbox(item.id, "allow"))

    assert target.exists()  # the resume really ran
    assert seen[0] == "prompt_response_accepted"
    for present in ("turn_start", "tool_proposed", "tool_started", "tool_finished",
                    "assistant_message", "turn_end", "turn_done"):
        assert present in seen, seen
    # Streamed in the turn's own order, and the recovery announces its end last.
    assert (
        seen.index("turn_start")
        < seen.index("tool_started")
        < seen.index("turn_end")
        < seen.index("turn_done")
    )
    assert seen[-1] == "turn_done"
    # Visible, and still exactly one execution of the approved side effect.
    rec = mgr.session_store.load("n2")
    assert len([m for m in rec.messages if m.get("role") == "tool"]) == 1


def test_n3_inline_resume_blocks_the_approve_caller_until_all_prompts_are_answered(tmp_path):
    """回归（修复后的契约）：approve 的调用方**不再**被内联恢复阻塞——第一次应答返回后（恢复
    仍在后台跑、并已挂起在第二个审批上），同一个调用方即可应答第二个审批；恢复不双跑。

    历史说明（2026-09-15 改判，契约已翻转）：审计当时本用例表征的是修复前的缺陷——一次 approve
    在 receive loop 内联跑完整个 resume，第二次挂起审批时第一个调用方仍未返回，于是同一 socket
    无法应答（干净现场的 ``1011 keepalive ping timeout``）。函数名沿用审计时的历史名。"""
    first = tmp_path / "n3-first.txt"
    second = tmp_path / "n3-second.txt"
    provider = ScriptedProvider([
        _tool_turn([("write_file", {"path": str(second), "content": "ok"}, "call_s")]),
        _text("done"),
    ])
    mgr = SessionManager(workspace=tmp_path, provider=provider)
    _seed(mgr, "n3", [{"role": "user", "content": "write"}, _assistant_tool_message(first)])
    item1 = mgr.inbox.add_approval("n3", "Run write_file?", tool_call_id="call_w")

    async def scenario():
        # The WebSocket answer path takes the answer and hands the resume to a background task.
        task = asyncio.create_task(
            mgr.resolve_inbox(item1.id, "allow", background=True)
        )
        parked = []
        for _ in range(300):
            await asyncio.sleep(0.02)
            parked = [i for i in mgr.inbox.pending("n3") if i.tool_call_id == "call_s"]
            if parked:
                break
        assert parked, "resume never parked on the second approval"
        # The caller is free again: it can answer the next prompt itself instead of being stuck
        # inside the first approve.
        assert task.done(), "the approve caller is still blocked inside the inline resume"
        assert task.result() is True
        await mgr.resolve_inbox(parked[0].id, "allow")
        for _ in range(300):
            await asyncio.sleep(0.02)
            if not mgr.is_running("n3"):
                break
        assert not mgr.is_running("n3"), "the resumed turn never finished"
        assert mgr.inbox.pending("n3") == []

    asyncio.run(scenario())
    assert first.read_text() == "ok"
    assert second.read_text() == "ok"
    assert provider.calls == 2, "the resumed turn ran more than once"


def test_n4_gate_rejection_frame_lacks_programmatic_fields(tmp_path):
    """回归（修复后的契约）：挂起闸门拒收帧**带**可编程字段——``code``
    （``pending_prompt_conflict``）与可取到的 ``prompt_id``/``prompt_kind``/``session_id``——
    与应答拒收帧同口径；``data.error`` 文本保持不变（老客户端兼容）。

    历史说明（2026-09-15 改判，契约已翻转）：审计当时本用例表征的是修复前的缺陷——闸门拒收帧
    只有 ``{"error": …}``，客户端无法把拒收关联到具体卡片。函数名沿用审计时的历史名。"""
    target = tmp_path / "n4.txt"
    mgr = SessionManager(workspace=tmp_path, provider=ScriptedProvider())
    _seed(mgr, "n4", [{"role": "user", "content": "write"}, _assistant_tool_message(target)])
    item = mgr.inbox.add_approval("n4", "Run write_file?", tool_call_id="call_w")
    client = TestClient(create_app(mgr))
    with client.websocket_connect("/ws/session/n4?agent=cowork") as ws:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "user_message", "text": "go"})
        gate = ws.receive_json()
        assert gate["type"] == "input_rejected"
        # 固定形状更新（同 `test_w4_defects_fix.py`：`ecc9c182` 起 `data` 有意带 `code`）——
        # 只改写死的键集合；"人话不变"与"code 被点名"两条语义未动。
        assert set(gate["data"]) == {"error", "code"}
        assert "pending" in gate["data"]["error"].lower()
        # ... and the refusal now names the card it is about.
        assert gate["code"] == "pending_prompt_conflict"
        assert gate["prompt_id"] == item.id
        assert gate["prompt_kind"] == "approval"
        assert gate["session_id"] == "n4"

        ws.send_json({"type": "approval", "prompt_id": "not-a-real-id", "decision": "once"})
        rejected = ws.receive_json()
        assert rejected["type"] == "input_rejected"
        assert rejected["data"]["code"] == "prompt_response_rejected"
        assert rejected["data"]["prompt_kind"] == "approval"
        assert "prompt_id" in rejected["data"]
        assert "session_id" in rejected["data"]
