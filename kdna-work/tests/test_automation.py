"""Tests for automation — models, store, next-run math, scheduler loop, tools, REST.

No network and no LLM: the scheduler's runner is injected with a fake; the agent-facing tools
operate on a real SQLite store; execution policy (catch-up, overlap) is exercised directly.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import pytest

from coworker.automation import (
    Schedule,
    ScheduledTask,
    Scheduler,
    TaskRun,
    TaskStore,
    compute_next_run,
)
from coworker.automation.tools import scheduling_tools


async def _wait_until(predicate, *, timeout: float = 8.0, interval: float = 0.02):
    """Poll `predicate` until it is truthy (or the deadline passes); return the last value.

    阶段 15B（"本机绿 / CI 红"这一类）：调度器是**异步状态机**，固定的 `asyncio.sleep(x)`
    只是"但愿 x 秒里它跑到了"——在负载高的 runner 上会红。改成有界轮询后，断言等的是它真正
    要等的那个状态，判据本身一个字没放宽。
    """
    deadline = time.monotonic() + timeout
    val = predicate()
    while not val and time.monotonic() < deadline:
        await asyncio.sleep(interval)
        val = predicate()
    return val


def _task(**kw) -> ScheduledTask:
    kw.setdefault("title", "Daily brief")
    kw.setdefault("instructions", "search the web and brief me")
    kw.setdefault("schedule", Schedule(kind="cron", cron="10 19 * * *"))
    kw.setdefault("workspace", "/tmp/cw-auto")
    return ScheduledTask(**kw)


# -- model / schedule ----------------------------------------------------------
def test_schedule_human():
    assert Schedule("cron", cron="10 19 * * *").human() == "Every day at ~7:10 PM"
    assert "Monday" in Schedule("cron", cron="0 9 * * 0").human()
    assert Schedule("cron", cron="0 9 5 * *").human() == "Monthly on day 5 at ~9:00 AM"
    assert Schedule("once", fire_at="2026-07-01T09:00:00").human().startswith("Once at")


def test_task_gets_own_thread_id():
    t = _task()
    assert t.task_session_id == f"__task__{t.id}"
    assert t.public()["schedule"] == "Every day at ~7:10 PM"


def test_compute_next_run_cron_explicit_utc():
    t = _task(schedule=Schedule(kind="cron", cron="10 19 * * *", timezone="UTC"))
    after = datetime(2026, 6, 5, 18, 0, tzinfo=timezone.utc).timestamp()
    nxt = compute_next_run(t, after=after)
    assert datetime.fromtimestamp(nxt, tz=timezone.utc) == datetime(
        2026, 6, 5, 19, 10, tzinfo=timezone.utc
    )


def test_compute_next_run_defaults_to_local_time():
    """Default 'local' tz: '7:10pm' fires at 19:10 on the *machine's* clock, not UTC."""
    t = _task()  # Schedule default timezone == "local"
    assert t.schedule.timezone == "local"
    nxt = compute_next_run(t)
    local = datetime.fromtimestamp(nxt).astimezone()
    assert (local.hour, local.minute) == (19, 10)


def test_compute_next_run_once_in_past_is_none():
    past = "2020-01-01T00:00:00+00:00"
    t = _task(schedule=Schedule(kind="once", fire_at=past))
    assert compute_next_run(t) is None


# -- store ---------------------------------------------------------------------
def test_store_crud_and_due(tmp_path):
    store = TaskStore(tmp_path / "auto.db")
    t = _task(
        schedule=Schedule(kind="cron", cron="* * * * *")
    )  # every minute → due soon
    store.save(t)
    assert store.get(t.id).title == "Daily brief"
    assert [x.id for x in store.list()] == [t.id]
    # next_run computed + due() finds it once we're past next_run
    due = store.due(now=t.next_run + 1)
    assert [x.id for x in due] == [t.id]
    # disabled tasks are not due
    t.enabled = False
    store.save(t)
    assert store.due(now=t.next_run + 1 if t.next_run else 9e9) == []
    assert store.delete(t.id) is True and store.get(t.id) is None


def test_store_runs_history(tmp_path):
    store = TaskStore(tmp_path / "auto.db")
    t = _task()
    store.save(t)
    store.add_run(TaskRun(task_id=t.id, status="ok", result_text="hi"))
    store.add_run(TaskRun(task_id=t.id, status="error", error="boom"))
    runs = store.runs(t.id)
    assert len(runs) == 2 and runs[0].status in ("ok", "error")


# -- scheduler loop ------------------------------------------------------------
async def test_scheduler_runs_due_task_and_advances(tmp_path):
    store = TaskStore(tmp_path / "auto.db")
    t = _task(schedule=Schedule(kind="cron", cron="* * * * *"))
    store.save(t)
    # force it due now
    t.next_run = 1.0
    store.save(t)
    t.next_run = 1.0  # save() recomputes; push it into the past again
    store._conn.execute("UPDATE scheduled_tasks SET next_run=1.0 WHERE id=?", (t.id,))
    store._conn.commit()

    ran: list[str] = []

    async def runner(task, trigger):
        ran.append(task.id)
        return TaskRun(task_id=task.id, status="ok", trigger=trigger)

    sched = Scheduler(store, runner, tick_seconds=0.05)
    sched.start()
    assert await _wait_until(lambda: bool(ran)), "the due task never ran"
    await sched.stop()
    assert ran == [t.id]
    advanced = store.get(t.id)
    assert advanced.run_count == 1 and advanced.last_status == "ok"
    assert (
        advanced.next_run is not None and advanced.next_run > 1.0
    )  # moved to the future


async def test_scheduler_skips_overlapping_run(tmp_path):
    store = TaskStore(tmp_path / "auto.db")
    t = _task()
    store.save(t)
    gate = asyncio.Event()
    started = 0

    async def slow_runner(task, trigger):
        nonlocal started
        started += 1
        await gate.wait()
        return TaskRun(task_id=task.id, status="ok")

    sched = Scheduler(store, slow_runner)
    first = asyncio.create_task(sched.run_task(t, trigger="manual"))
    # 等第一次运行真的**开始**（runner 已经 await 在 gate 上），而不是睡 20ms 但愿它开始了。
    assert await _wait_until(lambda: started == 1), "the first run never started"
    second = await sched.run_task(t, trigger="manual")  # overlaps → skipped
    assert second is None and started == 1
    gate.set()
    await first


# -- agent-facing tools --------------------------------------------------------
def test_create_and_list_tools(tmp_path):
    store = TaskStore(tmp_path / "auto.db")
    origin = {
        "surface": "cowork",
        "session_id": "s1",
        "workspace": "/tmp/ws",
        "agent": "cowork",
    }
    tools = {
        t.__name__: t
        for t in scheduling_tools(store, origin=origin, default_workspace="/tmp/ws")
    }

    out = tools["create_scheduled_task"](
        title="Brief", instructions="brief me", cron="10 19 * * *"
    )
    assert out["ok"] and out["schedule"] == "Every day at ~7:10 PM"
    # create surfaces a confirm card → gated
    assert (
        tools["create_scheduled_task"].__aisuite_tool_metadata__.requires_approval
        is True
    )

    listed = tools["list_scheduled_tasks"]()["tasks"]
    assert (
        len(listed) == 1
        and listed[0]["origin_session_id" if False else "title"] == "Brief"
    )
    saved = store.list()[0]
    assert saved.origin_session_id == "s1" and saved.workspace == "/tmp/ws"

    bad = tools["create_scheduled_task"](title="x", instructions="y", cron="not-a-cron")
    assert "invalid cron" in bad["error"]
    none = tools["create_scheduled_task"](title="x", instructions="y")
    assert "error" in none  # neither cron nor fire_at


def test_update_and_delete_tools(tmp_path):
    store = TaskStore(tmp_path / "auto.db")
    tools = {
        t.__name__: t
        for t in scheduling_tools(
            store, origin={"workspace": "/tmp/ws"}, default_workspace="/tmp/ws"
        )
    }
    tid = tools["create_scheduled_task"](
        title="X", instructions="do", cron="0 9 * * *"
    )["id"]
    assert (
        tools["update_scheduled_task"](id=tid, enabled=False)["task"]["enabled"]
        is False
    )
    assert store.get(tid).next_run is None  # disabled → no next run
    assert tools["delete_scheduled_task"](id=tid)["ok"] is True
    assert tools["update_scheduled_task"](id=tid)["error"]


# -- run persists as a continuable session -------------------------------------
async def test_scheduled_run_persists_continuable_session(tmp_path, monkeypatch):
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.server.manager import SessionManager, _last_assistant_text

    class ScriptedProvider(ProviderClient):
        def __init__(self, turns):
            self._turns = list(turns)

        def complete(self, *, model, messages, tools=None, **settings):
            return self._turns.pop(0)

        def capabilities(self, model):
            return ModelCapabilities()

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    # two turns: the scheduled run, then a follow-up question
    provider = ScriptedProvider(
        [
            AssistantTurn(text="Daily brief: all quiet.", finish_reason="stop"),
            AssistantTurn(text="Sure — here is more detail.", finish_reason="stop"),
        ]
    )
    manager = SessionManager(data_dir=tmp_path / "data", provider=provider)
    task = _task(workspace=str(ws), agent="cowork")
    manager.task_store.save(task)

    run = await manager._run_scheduled_task(task, trigger="manual")
    assert run.status == "ok" and run.session_id == f"__run__{run.run_id}"
    assert run.result_text == "Daily brief: all quiet."

    # the run is now a real, reopenable session with the transcript
    record = manager.session_store.load(run.session_id)
    assert (
        record is not None
        and record.workspace
        and any("Scheduled run" in (m.get("content") or "") for m in record.messages)
    )
    # …and it is continuable: a follow-up turn reuses the same thread
    engine = manager.get_engine(run.session_id, workspace=str(ws), agent="cowork")
    async for _ in engine.run("tell me more"):
        pass
    assert _last_assistant_text(engine.messages) == "Sure — here is more detail."


def test_task_engine_has_no_scheduling_tools(tmp_path, monkeypatch):
    """A scheduled run executes its instructions — it must not be able to (re)schedule. With
    instructions like 'every day at 5:32pm, prepare…', an agent holding create_scheduled_task
    creates another automation instead of doing the task."""
    from coworker.providers import (
        AssistantTurn as _AT,
        ModelCapabilities,
        ProviderClient,
    )
    from coworker.server import SessionManager

    class _Provider(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            return _AT(text="ok", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities()

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(data_dir=tmp_path / "data", provider=_Provider())
    task = _task(workspace=str(ws), agent="cowork")
    manager.task_store.save(task)

    engine = manager._build_task_engine(task, session_id="__run__test")
    names = set(engine.registry.names())
    assert "create_scheduled_task" not in names
    assert "update_scheduled_task" not in names
    assert "write_file" in names  # the deliverable tools are still there


def test_manual_run_prepare_and_finalize(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    class ScriptedProvider(ProviderClient):
        def __init__(self, turns):
            self._turns = list(turns)

        def complete(self, *, model, messages, tools=None, **settings):
            return self._turns.pop(0)

        def capabilities(self, model):
            return ModelCapabilities()

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(
        data_dir=tmp_path / "data",
        provider=ScriptedProvider(
            [AssistantTurn(text="Done — briefing ready.", finish_reason="stop")]
        ),
    )
    task = _task(workspace=str(ws), agent="cowork")
    manager.task_store.save(task)

    # prepare: a "running" run + a session to open live (NOT executed yet)
    prep = manager.prepare_manual_run(task.id)
    assert prep["ok"] and prep["session_id"] == f"__run__{prep['run_id']}"
    # The prompt wraps the instructions in execute-now framing (so the live agent runs the task
    # instead of re-scheduling it) and carries them verbatim.
    assert prep["agent"] == "cowork"
    assert task.instructions in prep["prompt"]
    assert "do not create or modify any scheduled tasks" in prep["prompt"]
    assert manager.task_store.runs(task.id)[0].status == "running"

    # Only the real server event observer may close the run, not a caller that
    # drains engine events and guesses completion from persisted assistant text.
    client = TestClient(create_app(manager))
    with client.websocket_connect(f"/ws/session/{prep['session_id']}?agent=cowork") as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json({"type": "user_message", "text": prep["prompt"]})
        while socket.receive_json()["type"] != "turn_done":
            pass

    out = manager.finalize_manual_run(task.id, prep["run_id"])
    assert out["ok"] and out["run"]["status"] == "ok"
    assert out["run"]["result_text"] == "Done — briefing ready."
    assert manager.task_store.get(task.id).run_count == 1


@pytest.mark.parametrize("outcome", [
    "stop", "length", "provider_error", "interrupted", "max_iterations_exceeded",
    "no_terminal", "exception", "error_then_completed",
])
@pytest.mark.parametrize("manual", [False, True])
def test_automation_outcome_comes_from_engine_events(tmp_path, monkeypatch, outcome, manual):
    from fastapi.testclient import TestClient

    from coworker.events import Event, EventType
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, StreamChunk
    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    class OutcomeProvider(ProviderClient):
        calls = 0

        def capabilities(self, model):
            return ModelCapabilities()

        def complete(self, **kwargs):
            raise AssertionError("stream expected")

        def stream(self, **kwargs):
            self.calls += 1
            yield StreamChunk(text_delta="partial answer")
            if outcome == "provider_error":
                raise RuntimeError("provider unavailable")
            yield StreamChunk(turn=AssistantTurn(text="partial answer", finish_reason=outcome))

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    provider = OutcomeProvider()
    manager = SessionManager(data_dir=tmp_path / "data", provider=provider)
    task = _task(workspace=str(workspace), agent="cowork", notify_on_completion=True)
    manager.task_store.save(task)
    notified = []

    async def notify(_task, run):
        notified.append(run.status)

    monkeypatch.setattr(manager, "_notify_task_done", notify)
    injected = outcome not in {"stop", "length", "provider_error"}

    def inject_outcome(engine):
        async def run(content, **kwargs):
            engine.messages.extend([
                {"role": "user", "content": content},
                {"role": "assistant", "content": "partial answer"},
            ])
            yield Event(EventType.ASSISTANT_MESSAGE, {"text": "partial answer"})
            if outcome == "interrupted":
                yield Event(EventType.INTERRUPTED, {})
            elif outcome == "max_iterations_exceeded":
                yield Event(EventType.TURN_END, {"status": outcome})
            elif outcome == "exception":
                raise RuntimeError("unexpected engine failure")
            elif outcome == "error_then_completed":
                yield Event(EventType.ERROR, {"error": "original failure"})
                yield Event(EventType.TURN_END, {"status": "completed"})
            # no_terminal deliberately exhausts without an outcome.
        engine.run = run
        return engine

    if manual:
        prep = manager.prepare_manual_run(task.id)
        # An early client acknowledgement is not a completion claim.
        early = manager.finalize_manual_run(task.id, prep["run_id"])
        assert early["run"]["status"] == "running"
        assert manager.task_store.get(task.id).run_count == 0
        if injected:
            inject_outcome(manager.get_engine(prep["session_id"], agent="cowork"))
        client = TestClient(create_app(manager))
        with client.websocket_connect(f"/ws/session/{prep['session_id']}?agent=cowork") as socket:
            assert socket.receive_json()["type"] == "ready"
            socket.send_json({"type": "user_message", "text": prep["prompt"]})
            while socket.receive_json()["type"] != "turn_done":
                pass
        # No client finalize is needed for the server to persist the outcome.
        assert manager.task_store.find_run(prep["run_id"]).status != "running"
        # Even the old GUI's explicit finalize must not convert an ERROR to ok.
        manager.finalize_manual_run(task.id, prep["run_id"])
        manager.finalize_manual_run(task.id, prep["run_id"])
        assert manager.task_store.get(task.id).run_count == 1
        run = manager.task_store.find_run(prep["run_id"])
    else:
        if injected:
            build = manager._build_task_engine
            monkeypatch.setattr(manager, "_build_task_engine", lambda *a, **kw: inject_outcome(build(*a, **kw)))
        run = asyncio.run(manager._run_scheduled_task(task, trigger="cron"))
    assert run.status == ("ok" if outcome == "stop" else "error")
    assert run.result_text == "partial answer"
    assert run.finished_at is not None
    assert provider.calls == (0 if injected else 1)
    assert bool(run.error) == (outcome != "stop")
    assert notified == (["ok"] if not manual and outcome == "stop" else [])
    record = manager.session_store.load(run.session_id)
    assert any(m.get("content") == "partial answer" for m in record.messages)
    reloaded = SessionManager(data_dir=tmp_path / "data", provider=provider)
    assert reloaded.task_store.find_run(run.run_id).to_dict() == run.to_dict()


@pytest.mark.parametrize("finish_reason", ["stop", "length"])
def test_manual_followup_cannot_rewrite_original_run(tmp_path, monkeypatch, finish_reason):
    from fastapi.testclient import TestClient

    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    class Provider(ProviderClient):
        calls = 0

        def capabilities(self, model):
            return ModelCapabilities()

        def complete(self, **kwargs):
            self.calls += 1
            return AssistantTurn(
                text="original output" if self.calls == 1 else "followup output",
                finish_reason=finish_reason if self.calls == 1 else "stop",
            )

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "data", provider=Provider())
    task = _task(workspace=str(tmp_path / "workspace"), agent="cowork")
    manager.task_store.save(task)
    prep = manager.prepare_manual_run(task.id)
    client = TestClient(create_app(manager))
    with client.websocket_connect(f"/ws/session/{prep['session_id']}?agent=cowork") as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json({"type": "user_message", "text": prep["prompt"]})
        while socket.receive_json()["type"] != "turn_done":
            pass
        original = manager.task_store.find_run(prep["run_id"]).to_dict()
        assert original["status"] == ("ok" if finish_reason == "stop" else "error")
        socket.send_json({"type": "user_message", "text": "a different followup task"})
        while socket.receive_json()["type"] != "turn_done":
            pass
    manager.finalize_manual_run(task.id, prep["run_id"])
    assert manager.task_store.find_run(prep["run_id"]).to_dict() == original
    assert manager.task_store.get(task.id).run_count == 1
    assert manager.session_store.load(prep["session_id"]).messages[-1]["content"] == "followup output"


async def test_scheduler_cancellation_records_error_summary_once(tmp_path, monkeypatch):
    from coworker.events import Event, EventType
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.server.manager import SessionManager

    class Provider(ProviderClient):
        def capabilities(self, model):
            return ModelCapabilities()

        def complete(self, **kwargs):
            return AssistantTurn(text="next run completed", finish_reason="stop")

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = SessionManager(data_dir=tmp_path / "data", provider=Provider())
    task = _task(workspace=str(workspace), agent="cowork", run_count=5, last_status="ok")
    manager.task_store.save(task)
    build = manager._build_task_engine
    started = asyncio.Event()

    def blocked_engine(*args, **kwargs):
        engine = build(*args, **kwargs)

        async def run(content):
            engine.messages.extend([
                {"role": "user", "content": content},
                {"role": "assistant", "content": "partial before shutdown"},
            ])
            yield Event(EventType.ASSISTANT_MESSAGE, {"text": "partial before shutdown"})
            started.set()
            await asyncio.Event().wait()

        engine.run = run
        return engine

    monkeypatch.setattr(manager, "_build_task_engine", blocked_engine)
    scheduler = Scheduler(manager.task_store, manager._run_scheduled_task)
    running = asyncio.create_task(scheduler.run_task(task, trigger="schedule"))
    await asyncio.wait_for(started.wait(), timeout=3)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    (failed,) = manager.task_store.runs(task.id)
    assert failed.status == "error" and "interrupted" in failed.error
    assert failed.result_text == "partial before shutdown"
    summary = manager.task_store.get(task.id)
    assert summary.last_status == "error" and summary.run_count == 6
    assert summary.last_run == failed.started_at
    assert not scheduler._running_ids
    original = failed.to_dict()
    manager.finalize_manual_run(task.id, failed.run_id)
    assert manager.task_store.get(task.id).run_count == 6
    # A later successful scheduled run increments once through the existing scheduler.
    monkeypatch.setattr(manager, "_build_task_engine", build)
    completed = await scheduler.run_task(task, trigger="schedule")
    assert completed.status == "ok"
    assert manager.task_store.get(task.id).run_count == 7
    assert manager.task_store.find_run(failed.run_id).to_dict() == original


# -- REST ----------------------------------------------------------------------
def test_automations_rest(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "data")
    # seed a task directly via the store
    t = _task(workspace=str(tmp_path / "ws"))
    manager.task_store.save(t)
    client = TestClient(create_app(manager))

    tasks = client.get("/v1/automations").json()["tasks"]
    assert (
        tasks[0]["title"] == "Daily brief"
        and tasks[0]["schedule"] == "Every day at ~7:10 PM"
    )
    assert (
        client.patch(f"/v1/automations/{t.id}", json={"enabled": False}).json()["task"][
            "enabled"
        ]
        is False
    )
    assert client.get(f"/v1/automations/{t.id}").json()["task"]["id"] == t.id
    assert client.delete(f"/v1/automations/{t.id}").json()["ok"] is True


# -- unseen-run tracking (UX-023 sidebar badges) --------------------------------
def test_unseen_runs_counted_and_cleared_by_mark_seen(tmp_path, monkeypatch):
    """list_automations surfaces unseen counts (runs after the seen mark), with
    unseen_failed keyed to the NEWEST unseen run; mark_automation_seen clears them
    and later runs count fresh."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    from coworker.server.manager import SessionManager

    manager = SessionManager(data_dir=tmp_path / "data")
    t = manager.task_store.save(_task())
    manager.task_store.add_run(TaskRun(task_id=t.id, status="ok"))
    manager.task_store.add_run(TaskRun(task_id=t.id, status="error"))

    row = manager.list_automations()["tasks"][0]
    assert row["unseen_runs"] == 2
    assert row["unseen_failed"] is True  # newest unseen run errored

    assert manager.mark_automation_seen(t.id)["ok"]
    row = manager.list_automations()["tasks"][0]
    assert row["unseen_runs"] == 0 and row["unseen_failed"] is False

    time.sleep(0.01)  # a run strictly after the seen mark
    manager.task_store.add_run(TaskRun(task_id=t.id, status="ok"))
    row = manager.list_automations()["tasks"][0]
    assert row["unseen_runs"] == 1 and row["unseen_failed"] is False

    assert not manager.mark_automation_seen("task-nope")["ok"]


@pytest.mark.asyncio
async def test_scheduled_run_broadcasts_run_started_event(tmp_path, monkeypatch):
    """UX-026: the moment a scheduled run starts, every /ws/events socket hears
    automation_run_started (the top-right toast). Dead sockets drop silently."""
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.server.manager import SessionManager

    class ScriptedProvider(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            return AssistantTurn(text="done", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities()

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(data_dir=tmp_path / "data", provider=ScriptedProvider())
    task = _task(workspace=str(ws), agent="cowork")
    manager.task_store.save(task)

    heard: list = []

    async def listener(message):
        heard.append(message)

    async def dead(message):
        raise RuntimeError("socket gone")

    manager.register_event_client(listener)
    manager.register_event_client(dead)
    run = await manager._run_scheduled_task(task, trigger="schedule")

    (event,) = [m for m in heard if m["type"] == "automation_run_started"]
    assert event["data"]["task_id"] == task.id
    assert event["data"]["task_title"] == task.title
    assert event["data"]["session_id"] == run.session_id
    assert event["data"]["trigger"] == "schedule"
    assert dead not in manager._event_clients  # dropped, not fatal
