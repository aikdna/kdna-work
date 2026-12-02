"""Routine as a verifiable engineering object (阶段 1 ③).

Covers the seven deliverables: run history (recorded + queryable + bounded), failure state
with a human-readable reason and a consecutive-failure stop-loss, idempotency (execution and
delivery, including catch-up after a crash), inbound event triggers (with a stub, since no
channel is wired), the headless 试跑 (real execution, marked as such), delivery targets tied to
`Employee.channels` with honest degradation, and routine↔employee filtering.

No network, no LLM: the provider is scripted, the channel sender is a fake, and every
filesystem/state path lives under `tmp_path` (`COWORKER_STATE_DIR`).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from coworker.automation import Schedule, ScheduledTask, Scheduler, TaskRun
from coworker.automation.models import (
    DEGRADE_AFTER_CONSECUTIVE_FAILURES,
    FAILURE_ADVICE,
    FAILURE_KINDS,
    FAILURE_LABELS,
    classify_failure,
    failure_advice,
    failure_label,
    routine_dedupe_key,
)
from coworker.automation.store import DEFAULT_RUNS_KEEP, DEFAULT_RUNS_MAX_AGE_DAYS
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, StreamChunk
from coworker.routines.delivery import plan_delivery
from coworker.routines.view import failure_timeline, routine_summary, run_row


# -- fixtures ------------------------------------------------------------------
class ScriptedProvider(ProviderClient):
    """A provider whose outcome per call is scripted ('stop' = success, 'error' = raise)."""

    def __init__(self, outcomes: list[str] | None = None) -> None:
        self.outcomes = list(outcomes or ["stop"])
        self.calls = 0
        self.texts: list[str] = []

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, **kwargs):
        raise AssertionError("stream expected")

    def stream(self, **kwargs):
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        text = f"result {self.calls}"
        self.texts.append(text)
        yield StreamChunk(text_delta=text)
        if outcome == "error":
            raise RuntimeError("provider unavailable: connection refused")
        yield StreamChunk(turn=AssistantTurn(text=text, finish_reason=outcome))


def build_manager(tmp_path, outcomes=None, monkeypatch=None):
    from coworker.server.manager import SessionManager

    if monkeypatch is not None:
        monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    provider = ScriptedProvider(outcomes)
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    manager = SessionManager(data_dir=tmp_path / "data", provider=provider)
    return manager, provider, workspace


def make_task(manager, workspace, **kw) -> ScheduledTask:
    kw.setdefault("title", "Daily brief")
    kw.setdefault("instructions", "brief me")
    kw.setdefault("schedule", Schedule(kind="cron", cron="10 19 * * *"))
    kw.setdefault("workspace", str(workspace))
    kw.setdefault("agent", "cowork")
    task = ScheduledTask(**kw)
    manager.task_store.save(task)
    return task


def force_due(manager, task: ScheduledTask, *, seconds_ago: float = 60.0) -> ScheduledTask:
    """Push the stored `next_run` into the past — what a real due() looks like — without going
    through save() (which recomputes it). Returns a freshly loaded task."""
    manager.task_store._conn.execute(
        "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (time.time() - seconds_ago, task.id)
    )
    manager.task_store._conn.commit()
    return manager.task_store.get(task.id)


def add_running_run(manager, task, **kw) -> TaskRun:
    """Simulate a run that was mid-flight when the process died (its row says `running`)."""
    run = TaskRun(task_id=task.id, **kw)
    manager.task_store.add_run(run)
    return run


class _CredentialStub:
    """A real SecretStore with only the Slack bot token faked in.

    Delivery resolution touches several other store methods (connector listings, status), so
    swapping the whole object would test something other than the code under test.
    """

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get(self, profile):
        if str(profile).startswith("slack"):
            return {"bot_token": "x-bot-token-not-a-secret"}
        return self._inner.get(profile)


# -- 1. run history ------------------------------------------------------------
async def test_run_history_is_recorded_queryable_and_bounded(tmp_path, monkeypatch):
    manager, provider, workspace = build_manager(tmp_path, ["stop", "error"], monkeypatch)
    task = make_task(manager, workspace, employee="")
    due = force_due(manager, task)
    due_instant = manager.task_store.current_instant(task)

    first = await manager.scheduler.run_task(due, trigger="schedule")
    assert first.status == "ok" and first.duration() is not None
    # the planned instant comes from the store's indexed next_run, not a stale copy
    assert first.planned_for == due_instant
    assert first.dedupe_key == f"{task.id}@{int(first.planned_for)}"

    # a run that fails carries a classified kind
    due2 = force_due(manager, task, seconds_ago=30)
    second = await manager.scheduler.run_task(due2, trigger="schedule")
    assert second.status == "error"
    assert second.failure_kind in FAILURE_KINDS and second.failure_kind != "unknown"

    history = manager.routine_history(task.id, limit=10)
    assert [r["run_id"] for r in history["runs"]] == [second.run_id, first.run_id]
    assert all(r["duration"] is not None for r in history["runs"])
    # the failure is reachable from the routine state, with the reason and the advice
    state = manager.get_routine(task.id)["routine"]
    assert state["last_failure"]["run_id"] == second.run_id
    assert state["last_failure_label"] and state["last_failure_advice"]
    assert state["state"] == "failing"
    assert state["consecutive_failures"] == 1
    failures = failure_timeline(manager.task_store.runs(task.id))
    assert failures and failures[0]["run_id"] == second.run_id
    # retention policy is stated, not implicit
    assert history["retention"] == {
        "keep_per_task": DEFAULT_RUNS_KEEP,
        "max_age_days": DEFAULT_RUNS_MAX_AGE_DAYS,
    }

    # REST: same history, queryable with filters
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    client = TestClient(create_app(manager))
    response = client.get(f"/v1/automations/{task.id}/runs", params={"trigger": "schedule"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] and [r["run_id"] for r in body["runs"]] == [second.run_id, first.run_id]
    failed_only = client.get(f"/v1/automations/{task.id}/runs", params={"status": "error"})
    assert [r["run_id"] for r in failed_only.json()["runs"]] == [second.run_id]
    assert client.get("/v1/routines").json()["routines"][0]["id"] == task.id
    assert client.get(f"/v1/routines/{task.id}").json()["routine"]["id"] == task.id


def test_retention_keeps_the_newest_run_and_reports(tmp_path, monkeypatch):
    manager, _, workspace = build_manager(tmp_path, monkeypatch=monkeypatch)
    task = make_task(manager, workspace)
    store = manager.task_store
    base = time.time() - 10_000
    for index in range(6):
        store.add_run(
            TaskRun(
                task_id=task.id,
                run_id=f"run-{index}",
                started_at=base + index,
                finished_at=base + index + 1,
                status="ok",
            )
        )
    dry = store.prune_runs(keep=3, dry_run=True)
    assert dry["matched"] == 3 and dry["deleted"] == 0
    assert len(store.runs(task.id, limit=50)) == 6  # a dry run deletes nothing

    report = store.prune_runs(keep=3, max_age_days=3650)
    assert report["deleted"] == 3
    assert [r.run_id for r in store.runs(task.id, limit=50)] == ["run-5", "run-4", "run-3"]
    # the newest run of every routine survives even an aggressive age bound
    store.prune_runs(keep=1, max_age_days=0)
    assert [r.run_id for r in store.runs(task.id, limit=50)] == ["run-5"]
    assert manager.prune_routine_history(keep=10)["ok"] is True

    # the same sweep is reachable over HTTP (the scheduler also runs it at startup)
    for index in range(6, 9):  # three more runs, so the HTTP sweep has something to drop
        store.add_run(
            TaskRun(
                task_id=task.id,
                run_id=f"run-{index}",
                started_at=base + index,
                finished_at=base + index + 1,
                status="ok",
            )
        )
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    client = TestClient(create_app(manager))
    over_http = client.post("/v1/routines/prune", json={"keep": 2, "max_age_days": 3650})
    assert over_http.status_code == 200 and over_http.json()["ok"] is True
    assert over_http.json()["report"]["keep_per_task"] == 2
    assert [r.run_id for r in store.runs(task.id, limit=50)] == ["run-8", "run-7"]


# -- 2. failure state + stop-loss ---------------------------------------------
async def test_two_consecutive_failures_degrade_to_human_confirmation(tmp_path, monkeypatch):
    manager, provider, workspace = build_manager(tmp_path, ["error"], monkeypatch)
    task = make_task(manager, workspace)

    for index in range(DEGRADE_AFTER_CONSECUTIVE_FAILURES):
        due = force_due(manager, task, seconds_ago=60 - index)
        run = await manager.scheduler.run_task(due, trigger="schedule")
        assert run.status == "error"

    degraded = manager.task_store.get(task.id)
    assert degraded.awaiting_confirmation is True
    assert degraded.consecutive_failures == DEGRADE_AFTER_CONSECUTIVE_FAILURES
    assert "止损线" in degraded.degraded_reason
    # the human is told, in the Inbox, with the reason and a way back
    items = [i for i in manager.inbox.list(state="pending") if i.title.startswith("⛔")]
    assert len(items) == 1
    assert task.title in items[0].title
    assert "confirm" in items[0].body and "止损线" in items[0].body

    # a degraded routine does not run itself any more: it records a blocked run instead
    calls_before = provider.calls
    due = force_due(manager, task, seconds_ago=10)
    blocked = await manager.scheduler.run_task(due, trigger="schedule")
    assert blocked.status == "blocked" and provider.calls == calls_before
    assert "人工确认" in blocked.error or "止损线" in blocked.error
    # ... and the schedule still advances, so it can't spin on one instant
    assert manager.task_store.get(task.id).next_run > time.time()

    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    client = TestClient(create_app(manager))
    confirmed = client.post(f"/v1/automations/{task.id}/confirm", json={"note": "看过了"})
    assert confirmed.json()["ok"] and confirmed.json()["was_degraded"] is True
    resumed = manager.task_store.get(task.id)
    assert resumed.awaiting_confirmation is False and resumed.consecutive_failures == 0
    assert resumed.confirmed_at is not None


def test_failure_classification_is_human_readable():
    assert classify_failure("Connection refused by provider") == "network"
    assert classify_failure("401 unauthorized") == "auth"
    assert classify_failure("429 Too Many Requests") == "rate_limit"
    assert classify_failure("operation timed out") == "timeout"
    assert classify_failure("isolated backend unavailable") == "isolation"
    assert classify_failure("permission denied for tool") == "refused"
    assert classify_failure("运行被中断：进程在本次运行结束前退出（重启时回收）") == "crashed"
    assert classify_failure("") == "unknown"


def test_model_and_provider_outages_are_classified_with_actionable_labels():
    """阶段 1 ④ — 模型/供应商侧不可用 must not fall into 未归类的失败.

    Every input below is a shape a real model client produces: httpx status/transport errors
    from a model endpoint, vendor error bodies, and an unconfigured provider. `kind` is the
    machine bucket; label + advice are what the human actually reads on the routine row.
    """
    cases = (
        # the soak finding: ollama is up, the model was never pulled → 404 on /api/chat
        (
            "Client error '404 Not Found' for url 'http://127.0.0.1:11434/api/chat'",
            "model_missing",
        ),
        ("model 'llama3.2:1b' not found, try pulling it first", "model_missing"),
        ("model_not_found: The model `gpt-5.6-sol` does not exist", "model_missing"),
        # 鉴权/权限失败 is its own story, never merged into "模型不存在"
        (
            "Client error '401 Unauthorized' for url 'https://api.openai.com/v1/chat/completions'",
            "auth",
        ),
        ("Error code: 401 - {'error': {'code': 'invalid_api_key'}}", "auth"),
        (
            "The api_key client option must be set either by passing api_key to the client",
            "auth",
        ),
        ("OpenAI request failed: api key not provided", "auth"),
        (
            "Your account doesn't have access to gpt-5.6-sol — new models can roll out gradually",
            "model_no_access",
        ),
        ("permission_error: model: claude-fable-5", "model_no_access"),
        (
            "The model `gpt-5.6-sol` does not exist or you do not have access to it",
            "model_no_access",
        ),
        # provider reachable but broken / not set up at all
        (
            "Server error '500 Internal Server Error' for url 'http://127.0.0.1:11434/api/chat'",
            "provider_unavailable",
        ),
        ("503 Service Unavailable", "provider_unavailable"),
        (
            "no model configured: no default model is set, and no provider is connected "
            "— connect a provider first",
            "provider_unavailable",
        ),
        # transport-level shapes the existing buckets already own (kept, not re-routed)
        ("[Errno 8] nodename nor servname provided, or not known", "network"),
        ("All connection attempts failed", "network"),
        ("ConnectTimeout", "timeout"),
        ("insufficient_quota: 429 Too Many Requests", "rate_limit"),
        ("credit balance is too low for this key", "rate_limit"),
    )
    for raw, expected in cases:
        kind = classify_failure(raw)
        assert kind == expected, f"{raw!r} → {kind}, expected {expected}"
        assert kind in FAILURE_KINDS
        label, advice = failure_label(kind), failure_advice(kind)
        assert label and label != FAILURE_LABELS["unknown"], raw
        assert advice and advice != FAILURE_ADVICE["unknown"], raw

    # 鉴权失败 and 模型不存在 must read differently — different label AND different advice.
    assert failure_label("auth") != failure_label("model_missing")
    assert failure_advice("auth") != failure_advice("model_missing")
    # A routine's ordinary web 404 is not a model failure; the new buckets must not swallow it.
    web404 = classify_failure("Client error '404 Not Found' for url 'https://example.com/report'")
    assert web404 not in ("model_missing", "provider_unavailable")


def _http_status_error(code: int, url: str) -> Exception:
    """The real object a model client gets: what `httpx.raise_for_status()` raises."""
    import httpx

    request = httpx.Request("POST", url)
    try:
        httpx.Response(code, request=request).raise_for_status()
    except httpx.HTTPStatusError as exc:
        return exc
    raise AssertionError("raise_for_status did not raise")


class OutageProvider(ProviderClient):
    """A provider whose every call dies the way a real model server dies."""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc
        self.calls = 0

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, **kwargs):
        raise AssertionError("stream expected")

    def stream(self, **kwargs):
        self.calls += 1
        raise self.exc
        yield  # pragma: no cover — generator, exactly like the real clients


async def test_provider_outage_run_records_a_human_readable_failure(tmp_path, monkeypatch):
    """红→绿: this exact 404 used to be stored as `failure_kind=unknown` / 未归类的失败."""
    import httpx

    cases = (
        (
            _http_status_error(404, "http://127.0.0.1:11434/api/chat"),
            "model_missing",
            "模型不存在或未就绪",
        ),
        (
            _http_status_error(500, "https://api.openai.com/v1/chat/completions"),
            "provider_unavailable",
            "模型或供应商不可达",
        ),
        (
            httpx.ConnectError("All connection attempts failed"),
            "network",
            "网络/连接失败",
        ),
    )
    for index, (exc, kind, label) in enumerate(cases):
        root = tmp_path / f"case{index}"
        root.mkdir()
        manager, _, workspace = build_manager(root, ["stop"], monkeypatch)
        task = make_task(manager, workspace)
        manager.provider = OutageProvider(exc)

        run = await manager.scheduler.run_task(force_due(manager, task), trigger="schedule")

        assert run.status == "error" and run.failure_kind == kind
        # classification never rewrites the evidence: the provider message stays verbatim
        assert run.error == str(exc)
        state = manager.get_routine(task.id)["routine"]
        assert state["state"] == "failing"
        assert state["last_failure"]["failure_kind"] == kind
        assert state["last_failure_label"] == label
        assert state["last_failure_advice"] == failure_advice(kind)
        history = manager.routine_history(task.id, limit=5)
        assert history["runs"][0]["failure_label"] == label

    # the soak instance's own line (first line of the httpx message) is what gets classified
    assert (
        "Client error '404 Not Found' for url 'http://127.0.0.1:11434/api/chat'"
        in str(cases[0][0])
    )


async def test_success_clears_the_failure_streak(tmp_path, monkeypatch):
    manager, _, workspace = build_manager(tmp_path, ["error", "stop"], monkeypatch)
    task = make_task(manager, workspace)
    await manager.scheduler.run_task(force_due(manager, task, seconds_ago=60), trigger="schedule")
    assert manager.task_store.get(task.id).consecutive_failures == 1
    await manager.scheduler.run_task(force_due(manager, task, seconds_ago=30), trigger="schedule")
    fresh = manager.task_store.get(task.id)
    assert fresh.consecutive_failures == 0 and fresh.last_failure_kind is None
    assert fresh.awaiting_confirmation is False


# -- 3. idempotency ------------------------------------------------------------
async def test_same_scheduled_instant_executes_and_delivers_once(tmp_path, monkeypatch):
    manager, provider, workspace = build_manager(tmp_path, ["stop", "stop"], monkeypatch)
    task = make_task(manager, workspace)
    due = force_due(manager, task)

    first = await manager.scheduler.run_task(due, trigger="schedule")
    assert first.status == "ok" and provider.calls == 1
    # The schedule advanced past the instant it just answered...
    assert manager.task_store.current_instant(task) > first.planned_for

    # ...and if the schedule did NOT advance (a crash before the summary, a retried tick, a
    # restart), the same instant is still never replayed — that is the dedupe key's job.
    manager.task_store._conn.execute(
        "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (first.planned_for, task.id)
    )
    manager.task_store._conn.commit()
    replay = await manager.scheduler.run_task(
        manager.task_store.get(task.id), trigger="schedule"
    )
    assert replay.run_id == first.run_id
    assert provider.calls == 1
    assert len(manager.task_store.runs(task.id)) == 1
    # delivery happened exactly once (one inbox item for this run, no second send)
    deliveries = manager.task_store.find_run(first.run_id).delivery
    assert [d for d in deliveries if d["status"] == "delivered"]
    inbox_items = [
        i
        for i in manager.inbox.list()
        if (i.tool_call_id or "") == f"routine-result:{first.run_id}"
    ]
    assert len(inbox_items) == 1

    # catch-up against the same unadvanced instant is the same story (re-force it: the
    # dedupe hit above moved the schedule on, exactly like a real summary would)
    manager.task_store._conn.execute(
        "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (first.planned_for, task.id)
    )
    manager.task_store._conn.commit()
    catchup = await manager.scheduler.run_task(
        manager.task_store.get(task.id), trigger="catchup"
    )
    assert catchup.run_id == first.run_id and provider.calls == 1
    assert len(manager.task_store.runs(task.id)) == 1


async def test_crash_catchup_runs_the_missed_instant_exactly_once(tmp_path, monkeypatch):
    manager, provider, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    task = make_task(manager, workspace)
    force_due(manager, task)
    # The authoritative instant is the store's indexed next_run (the JSON copy is stale).
    instant = manager.task_store.current_instant(task)
    key = f"{task.id}@{int(instant)}"

    # Crash mid-run: the row says `running` and carries the instant's key.
    add_running_run(manager, task, run_id="run-crash", dedupe_key=key, planned_for=instant)

    # Restart: startup housekeeping reaps the zombie, then the catch-up pass fires.
    scheduler = Scheduler(
        manager.task_store,
        manager._run_scheduled_task,
        prune_on_start=False,
        reap_skip_sessions=manager._parked_automation_sessions,
    )
    await scheduler._startup_housekeeping()
    reaped = manager.task_store.find_run("run-crash")
    assert reaped.status == "error" and reaped.failure_kind == "crashed"
    assert reaped.delivery and reaped.delivery[0]["status"] == "skipped"

    # The crashed instant is the one attempt it gets: reaping advanced the schedule past it,
    # so the scheduler's catch-up pass finds nothing due to replay (plan §8 F2(c)).
    assert manager.task_store.due() == []
    await scheduler._tick(trigger="catchup")
    assert provider.calls == 0
    assert len(manager.task_store.runs(task.id)) == 1
    assert manager.task_store.current_instant(task) > time.time()  # not stuck on the instant

    # Even if the schedule had NOT advanced, the dedupe key still refuses the replay.
    manager.task_store._conn.execute(
        "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (instant, task.id)
    )
    manager.task_store._conn.commit()
    replay = await scheduler.run_task(manager.task_store.get(task.id), trigger="catchup")
    assert replay.run_id == "run-crash" and provider.calls == 0

    # A genuinely missed instant (the process was down while it came due, so there is no run
    # at all) IS topped up — exactly once ("只补一次" ≠ "never runs again").
    await scheduler.run_task(force_due(manager, task, seconds_ago=5), trigger="catchup")
    assert provider.calls == 1
    assert len(manager.task_store.runs(task.id)) == 2


async def test_parked_run_is_not_reaped(tmp_path, monkeypatch):
    """A run parked on a pending Inbox item is waiting for a human, not a crash leftover."""
    manager, _, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    task = make_task(manager, workspace)
    due = force_due(manager, task)
    key = f"{task.id}@{int(due.next_run)}"
    parked = add_running_run(
        manager, task, run_id="run-parked", dedupe_key=key, planned_for=due.next_run
    )
    manager.inbox.add(parked.session_id, "approval", "Run `send_message`?", tool_call_id="c1")
    assert manager._parked_automation_sessions() == [parked.session_id]
    scheduler = Scheduler(
        manager.task_store,
        manager._run_scheduled_task,
        prune_on_start=False,
        reap_skip_sessions=manager._parked_automation_sessions,
    )
    await scheduler._startup_housekeeping()
    assert manager.task_store.find_run("run-parked").status == "running"


def test_dedupe_key_refuses_to_replay_an_undue_instant():
    task = ScheduledTask(
        title="t",
        instructions="i",
        schedule=Schedule(kind="cron", cron="0 9 * * *"),
        workspace="/tmp/x",
    )
    now = time.time()
    assert routine_dedupe_key(task, trigger="schedule", planned_for=now - 30, now=now) == (
        f"{task.id}@{int(now - 30)}"
    )
    future_one = routine_dedupe_key(task, trigger="schedule", planned_for=now + 3600, now=now)
    future_two = routine_dedupe_key(task, trigger="schedule", planned_for=now + 3600, now=now)
    assert future_one != future_two  # an ad-hoc "run now" is not the clock path
    assert routine_dedupe_key(task, trigger="event", event_id="m1") == f"{task.id}#event:m1"


async def test_overlapping_fire_is_visible_as_skipped_not_dropped(tmp_path, monkeypatch):
    """Plan §8 D5: a fire that lands while the previous run is still going shows up as
    `skipped` in the history — and a long run can't spam one row per tick."""
    import asyncio

    manager, provider, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    task = make_task(manager, workspace)
    force_due(manager, task)
    gate = asyncio.Event()
    started = 0
    build = manager._build_task_engine

    def blocked_engine(*args, **kwargs):
        engine = build(*args, **kwargs)
        original = engine.run

        async def run(content):
            nonlocal started
            started += 1
            async for event in original(content):
                yield event
            await gate.wait()

        engine.run = run
        return engine

    monkeypatch.setattr(manager, "_build_task_engine", blocked_engine)
    first = asyncio.create_task(
        manager.scheduler.run_task(manager.task_store.get(task.id), trigger="schedule")
    )
    for _ in range(200):
        if started:
            break
        await asyncio.sleep(0.01)
    assert started == 1

    # three ticks land while the first run is still going
    for _ in range(3):
        assert (
            await manager.scheduler.run_task(manager.task_store.get(task.id), trigger="schedule")
        ) is None
    skipped = [r for r in manager.task_store.runs(task.id, limit=20) if r.status == "skipped"]
    assert len(skipped) == 1  # visible once, not one row per tick
    assert "skip-on-overlap" in skipped[0].error
    assert skipped[0].delivery[0]["status"] == "skipped"
    gate.set()
    assert (await first).status == "ok"
    assert provider.calls == 1


# -- 4. inbound event triggers -------------------------------------------------
async def test_event_trigger_with_a_stub_channel(tmp_path, monkeypatch):
    manager, provider, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    created = manager.create_automation(
        {
            "title": "Inbox triage",
            "instructions": "summarize the new inbound message",
            "cron": "0 9 * * *",
            "event_triggers": [{"source": "inbox", "key": "message"}],
        }
    )
    assert created["ok"], created
    task_id = created["task"]["id"]
    assert created["task"]["triggers"] == ["schedule", "event"]

    clock_only = manager.create_automation(
        {"title": "Clock only", "instructions": "x", "cron": "0 9 * * *"}
    )["task"]["id"]
    assert manager.task_store.get(clock_only).trigger_kinds() == ["schedule"]

    # The stub: no channel is wired, so the event is injected through the seam a channel
    # adapter would use (POST /v1/routines/events).
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    client = TestClient(create_app(manager))
    first = client.post(
        "/v1/routines/events",
        json={
            "source": "inbox",
            "key": "message",
            "event_id": "msg-1",
            "payload": {"text": "hi"},
        },
    ).json()
    assert [m["task_id"] for m in first["matched"]] == [task_id]
    await manager.await_routine_events()
    runs = manager.task_store.runs(task_id, limit=10)
    assert len(runs) == 1 and runs[0].trigger == "event"
    assert runs[0].event["event_id"] == "msg-1" and runs[0].status == "ok"
    assert provider.calls == 1

    # At-least-once channel delivery: the same event twice fires the routine once.
    second = client.post(
        "/v1/routines/events",
        json={
            "source": "inbox",
            "key": "message",
            "event_id": "msg-1",
            "payload": {"text": "hi"},
        },
    ).json()
    assert second["matched"][0]["duplicate"] is True
    await manager.await_routine_events()
    assert provider.calls == 1 and len(manager.task_store.runs(task_id, limit=10)) == 1

    # A deliberately different event does fire it again.
    third = client.post(
        "/v1/routines/events",
        json={
            "source": "inbox",
            "key": "message",
            "event_id": "msg-2",
            "payload": {"text": "yo"},
        },
    ).json()
    assert [m["task_id"] for m in third["matched"]] == [task_id]
    assert third["matched"][0]["duplicate"] is False
    await manager.await_routine_events()
    assert provider.calls == 2

    # Unsubscribed routines never react, and an unknown source is refused at creation.
    assert not any(m["task_id"] == clock_only for m in third["matched"])
    bad = manager.create_automation(
        {
            "title": "bad",
            "instructions": "x",
            "cron": "0 9 * * *",
            "event_triggers": [{"source": "telepathy", "key": "*"}],
        }
    )
    assert bad["ok"] is False and "unknown event source" in bad["error"]


async def test_inbound_channel_message_is_a_real_event_source(tmp_path, monkeypatch):
    """The only production producer today is inbound channel traffic — wire it and check."""
    manager, provider, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    task_id = manager.create_automation(
        {
            "title": "React to inbound",
            "instructions": "handle it",
            "cron": "0 9 * * *",
            "event_triggers": [{"source": "inbox", "key": "message"}],
        }
    )["task"]["id"]
    from coworker.connectors import MessageEvent, SessionSource

    event = MessageEvent(
        text="a new message",
        source=SessionSource(platform="slack", chat_id="T1/C1", user_id="U1", user_name="Ann"),
        message_id="1700000000.000100",
    )
    await manager._dispatch_inbound(event)
    await manager.await_routine_events()
    runs = manager.task_store.runs(task_id, limit=10)
    assert len(runs) == 1 and runs[0].trigger == "event"
    assert runs[0].event["event_id"] == "1700000000.000100"
    # Re-delivering the same channel message id must not fire it again.
    await manager._dispatch_inbound(event)
    await manager.await_routine_events()
    assert provider.calls == 1


# -- 5. test run (试跑) --------------------------------------------------------
async def test_test_run_is_real_execution_and_is_marked(tmp_path, monkeypatch):
    from coworker.server.manager import TEST_RUN_NOTE

    manager, provider, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    task = make_task(manager, workspace)
    before = manager.task_store.get(task.id)
    assert "真实执行" in TEST_RUN_NOTE and "预览" in TEST_RUN_NOTE

    result = await manager.test_run_automation(task.id)
    assert result["ok"] is True and "真实执行" in result["note"]
    run = manager.task_store.find_run(result["run"]["run_id"])
    assert run.trigger == "test" and run.test_run is True
    assert run.status == "ok" and provider.calls == 1  # it really executed
    # it is marked as a test run in history, and it did NOT move the routine's own state
    history = manager.routine_history(task.id)
    assert history["runs"][0]["test_run"] is True
    after = manager.task_store.get(task.id)
    assert (after.run_count, after.last_status, after.next_run) == (
        before.run_count,
        before.last_status,
        before.next_run,
    )
    assert after.consecutive_failures == 0

    # a failing 试跑 does not count toward the stop-loss (it is a human's experiment)
    provider.outcomes = ["error"]
    failed = await manager.test_run_automation(task.id)
    assert failed["ok"] is True and failed["run"]["status"] == "error"
    assert failed["run"]["failure_kind"] in FAILURE_KINDS
    fresh = manager.task_store.get(task.id)
    assert fresh.consecutive_failures == 0 and fresh.awaiting_confirmation is False
    assert fresh.last_status == before.last_status

    from fastapi.testclient import TestClient

    from coworker.server.app import create_app

    client = TestClient(create_app(manager))
    over_http = client.post(f"/v1/automations/{task.id}/test-run")
    assert over_http.status_code == 200 and over_http.json()["ok"] is True
    assert "真实执行" in over_http.json()["note"]
    assert json.dumps(over_http.json(), ensure_ascii=False).count("预览") == 1  # negation only


async def test_test_run_refuses_a_disabled_routine(tmp_path, monkeypatch):
    manager, _, workspace = build_manager(tmp_path, monkeypatch=monkeypatch)
    task = make_task(manager, workspace, enabled=False)
    result = await manager.test_run_automation(task.id)
    assert result["ok"] is False and "disabled" in result["error"]


# -- 6. delivery targets -------------------------------------------------------
def test_delivery_plan_degrades_honestly_without_a_channel(tmp_path, monkeypatch):
    manager, _, workspace = build_manager(tmp_path, monkeypatch=monkeypatch)
    employee = manager.employees.create(
        {
            "id": "ops",
            "name": "Ops",
            "persona": "cowork",
            "channels": [
                {"channel": "in-app", "target": "ops"},
                {"channel": "slack", "target": "T1/C1"},
            ],
        }
    )
    task = make_task(manager, workspace, employee=employee.id, notify_target="telegram:123")

    plan = plan_delivery(task, employee, is_wired=manager._channel_wired)
    by_target = {entry.target: entry for entry in plan}
    assert by_target["inbox:default"].kind == "inbox"
    assert by_target["inbox:default"].status == "planned"
    assert by_target["inbox:ops"].source == "employee.channels"
    assert by_target["slack:T1/C1"].status == "unwired"
    assert "未接线" in by_target["slack:T1/C1"].detail
    assert by_target["telegram:123"].status == "unwired"  # explicit target, no credentials

    # no channel declared at all → the run says so instead of pretending
    bare = make_task(manager, workspace, title="bare")
    notes = [
        e
        for e in plan_delivery(bare, None, is_wired=manager._channel_wired)
        if e.kind == "note"
    ]
    assert notes and "只落应用内收件箱" in notes[0].detail


async def test_delivery_records_each_target_once_with_a_fake_sender(tmp_path, monkeypatch):
    manager, provider, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    employee = manager.employees.create(
        {
            "id": "ops",
            "name": "Ops",
            "persona": "cowork",
            "channels": [{"channel": "slack", "target": "T1/C1"}],
        }
    )
    task = make_task(manager, workspace, employee=employee.id)

    sent: list[tuple] = []

    def fake_slack(token, chat_id, text, thread_id=None):
        from coworker.connectors.base import SendResult

        sent.append((token, chat_id, text, thread_id))
        return SendResult(True, message_id="m-1")

    from coworker.connectors import senders as senders_module

    monkeypatch.setitem(senders_module.DEFAULT_SENDERS, "slack", fake_slack)
    # Only the credential lookup is faked: the store object stays real so every other path
    # (connector listing, status) behaves exactly as in production.
    monkeypatch.setattr(
        manager,
        "secrets",
        _CredentialStub(manager.secrets),
    )
    manager.gateway = object()  # a live gateway is part of "wired" for Slack

    result = await manager.test_run_automation(task.id)
    record = manager.task_store.find_run(result["run"]["run_id"])
    delivered = [d for d in record.delivery if d["status"] == "delivered"]
    assert {d["target"] for d in delivered} == {"inbox:default", "slack:T1/C1"}
    assert len(sent) == 1 and "result 1" in sent[0][2]
    assert [d for d in record.delivery if d["status"] == "unwired"] == []

    # Redelivering the same run is impossible: the record is already populated.
    await manager._deliver_run_result(manager.task_store.get(task.id), record)
    assert len(sent) == 1
    summary = manager.get_routine(task.id)["delivery"]
    assert summary["delivered"]["slack:T1/C1"] == 1


async def test_delivery_skips_honestly_when_notifications_are_off(tmp_path, monkeypatch):
    manager, _, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    task = make_task(manager, workspace, notify_on_completion=False)
    run = await manager.scheduler.run_task(force_due(manager, task), trigger="schedule")
    record = manager.task_store.find_run(run.run_id)
    assert record.status == "ok"
    assert record.delivery[0]["status"] == "suppressed"
    assert "notify_on_completion" in record.delivery[0]["detail"]


# -- 7. routine ↔ employee -----------------------------------------------------
async def test_routine_is_filterable_by_employee(tmp_path, monkeypatch):
    manager, _, workspace = build_manager(tmp_path, ["stop"], monkeypatch)
    employee = manager.employees.create({"id": "ops", "name": "Ops", "persona": "cowork"})
    owned = manager.create_automation(
        {"title": "Owned", "instructions": "x", "cron": "0 9 * * *", "employee": employee.id}
    )
    unowned = manager.create_automation(
        {"title": "Unowned", "instructions": "x", "cron": "0 9 * * *"}
    )
    assert owned["ok"] and unowned["ok"]
    assert owned["task"]["employee"] == "ops"

    listed = manager.routine_history()["routines"]
    assert {r["id"] for r in listed} == {owned["task"]["id"], unowned["task"]["id"]}
    assert [r["id"] for r in listed if r["employee"] == "ops"] == [owned["task"]["id"]]
    # the employee view lists it back (both directions agree)
    assert manager.employees.routines_for(manager.employees.resolve("ops")) == [
        owned["task"]["id"]
    ]

    # the run executes as the employee (same identity path as phase 1 ②)
    task = manager.task_store.get(owned["task"]["id"])
    run = await manager.scheduler.run_task(force_due(manager, task), trigger="schedule")
    assert run.status == "ok"
    assert manager.task_store.get(task.id).employee == "ops"


# -- CLI (read-only) -----------------------------------------------------------
def test_cli_reads_history_without_touching_state(tmp_path, monkeypatch):
    from coworker.routines import cli

    manager, _, workspace = build_manager(tmp_path, monkeypatch=monkeypatch)
    task = make_task(manager, workspace)
    manager.task_store.add_run(
        TaskRun(
            task_id=task.id,
            status="ok",
            finished_at=time.time(),
            dedupe_key=f"{task.id}@1",
            delivery=[{"kind": "inbox", "target": "inbox:default", "status": "delivered"}],
        )
    )
    db = str(manager.task_store.path)
    before = Path(db).read_bytes()
    assert cli.main(["--db", db, "list"]) == cli.EXIT_OK
    assert cli.main(["--db", db, "history", task.id, "--json"]) == cli.EXIT_OK
    assert cli.main(["--db", db, "failures"]) == cli.EXIT_OK
    assert cli.main(["--db", db, "events"]) == cli.EXIT_OK
    assert cli.main(["--db", db, "retention"]) == cli.EXIT_OK
    assert cli.main(["--db", db, "show", task.id]) == cli.EXIT_OK
    assert cli.main(["--db", db, "history", "nope"]) == cli.EXIT_UNKNOWN
    assert Path(db).read_bytes() == before  # read-only: byte-for-byte unchanged


def test_cli_reports_missing_state(tmp_path, monkeypatch):
    from coworker.routines import cli

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "nothing"))
    assert cli.main(["list"]) == cli.EXIT_NO_DB


def test_run_row_and_summary_shapes(tmp_path, monkeypatch):
    manager, _, workspace = build_manager(tmp_path, monkeypatch=monkeypatch)
    task = make_task(manager, workspace)
    run = TaskRun(
        task_id=task.id,
        status="error",
        error="401 unauthorized",
        finished_at=time.time() + 2,
        failure_kind="auth",
        trigger="catchup",
    )
    row = run_row(run, task=task)
    assert row["failure_label"] and row["failure_advice"] and row["duration"] == 2.0
    summary = routine_summary(task, [run])
    assert summary["state"] == "failing"
    assert summary["last_failure"]["run_id"] == run.run_id
    assert summary["failure_streak_limit"] == DEGRADE_AFTER_CONSECUTIVE_FAILURES
