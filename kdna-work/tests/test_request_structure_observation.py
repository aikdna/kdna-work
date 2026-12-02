"""Request evidence controls: real engine/router/adapter, injected SDK only.

The baseline RED targets below import only existing modules and reach FakeSDK
before checking the new audit. Missing imports are not the RED evidence.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import importlib
import importlib.util
import json
import threading
from types import SimpleNamespace as NS

import pytest

from coworker import usage
from coworker.audit import AuditStore
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import OpenAIProvider, ProviderRouter
from coworker.tools import ToolRegistry


MODEL = "deepseek:deepseek-flash"
FRESH = "call_fresh_write"
SECOND = "call_newer_same_target"
SENTINEL = "PRIVATE-CONTENT-AND-ARGS-SENTINEL"


def proposal(call_id, name="write_file", path="outputs/work/generator.py"):
    return {"id": call_id, "type": "function", "function": {
        "name": name, "arguments": json.dumps({"path": path, "text": SENTINEL}),
    }}


def receipt(call_id, status, text):
    return {"role": "tool", "tool_call_id": call_id, "content": text,
            "_display": {"tool_status": status}}


def seeded_history():
    active = {"role": "user", "content": "Continue from the saved work."}
    # Distinct targets in one old batch cannot lend one another a receipt.
    # The fresh calls share a target with an old denied generator and each other.
    return [
        {"role": "system", "content": "Keep original files and verify outputs."},
        {"role": "user", "content": "Earlier request"},
        {"role": "assistant", "content": None, "tool_calls": [
            proposal("call_old_generator", "run_shell", "generator.py"),
            proposal("call_old_selfcheck", "run_shell", "selfcheck.py"),
        ]},
        receipt("call_old_generator", "denied", "old denied " + SENTINEL),
        receipt("call_old_selfcheck", "interrupted", "old interrupted " + SENTINEL),
        {"role": "assistant", "content": "The earlier request stopped."},
        active,
        {"role": "assistant", "content": None, "tool_calls": [proposal(FRESH)]},
        receipt(FRESH, "ok", json.dumps({"written_bytes": 11790, "note": SENTINEL})),
        {"role": "assistant", "content": None, "tool_calls": [proposal(SECOND)]},
        receipt(SECOND, "ok", json.dumps({"written_bytes": 11800, "note": SENTINEL})),
    ], active


def reply_chunks():
    return [NS(model="deepseek-flash", choices=[NS(
        delta=NS(content="answer", tool_calls=None), finish_reason="stop")], usage=None),
        NS(model="deepseek-flash", choices=[],
           usage=NS(prompt_tokens=50, completion_tokens=3))]


class FakeSDK:
    def __init__(self):
        self.calls = []
        self.chat = NS(completions=NS(create=self.create))

    def create(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return iter(reply_chunks())


@pytest.fixture
def rig(tmp_path):
    sdk = FakeSDK()
    ledger = usage.UsageLedger(tmp_path / "ledger.sqlite3")
    router = ProviderRouter(usage_ledger=ledger)
    router._clients["deepseek"] = OpenAIProvider(client=sdk)
    audit = AuditStore(tmp_path / "audit.sqlite3")
    events = []

    def sink(event):
        events.append(deepcopy(event))
        audit.append(event)

    messages, active = seeded_history()
    engine = TurnEngine(provider=router, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model=MODEL, messages=messages, audit_sink=sink)
    engine.audit_context = {"session_id": "request-evidence-sid"}
    engine._tool_evidence_user = engine.messages[6]
    engine.compaction_settings = lambda: {"enabled": False, "context_window": 128000}
    yield NS(engine=engine, sdk=sdk, ledger=ledger, audit=audit, events=events, router=router)
    audit.close()


def run_stream(engine):
    async def collect():
        return [chunk async for chunk in engine._astream()]
    return asyncio.run(collect())


def run_second_user(engine):
    async def collect():
        return [event async for event in engine.run("The deliverables are still missing. Continue.")]
    return asyncio.run(collect())


def observations(rig, *, phase, call_id=None):
    saved = [json.loads(row[0])["observation"] for row in rig.audit._conn.execute(
        "SELECT args FROM audit_events WHERE stage='model_request_structure' ORDER BY id")]
    rows = [row for row in saved if row["phase"] == phase
            and (call_id is None or row["call_id"] == call_id)]
    assert rows, "actual SDK call occurred, but structured request evidence is absent"
    return rows


def header(rows, attempt=0):
    found = [row for row in rows if row["section"] == "header" and row["attempt"] == attempt]
    assert len(found) == 1
    return found[0]


def assert_emission(rows, attempt=0):
    rows = [row for row in rows if row["attempt"] == attempt]
    h = header(rows, attempt)
    endings = [row for row in rows if row["section"] == "completion"]
    assert len(endings) == 1, "missing or duplicated completion marker is incomplete evidence"
    end = endings[0]
    assert end["emission_complete"] is True and end["failed_count"] == 0
    assert end["success_count"] == end["expected_count"] == h["chunks"]["records"]
    for section, count_key in (("messages", "message_rows"), ("receipts", "receipt_rows")):
        pages = [row for row in rows if row["section"] == section]
        assert [row["chunk_index"] for row in pages] == list(range(h["chunks"][section]))
        assert all(row["chunk_count"] == h["chunks"][section] for row in pages)
        assert sum(len(row["rows"]) for row in pages) == h["chunks"][count_key]


def watched(rows, call_id, attempt=0):
    found = [watch for row in rows if row["section"] == "receipts" and row["attempt"] == attempt
             for watch in row["rows"] if watch["tool_call_id"] == call_id]
    assert len(found) == 1
    return found[0]


def actual_receipt_ids(kwargs):
    return [m["tool_call_id"] for m in kwargs["messages"] if m["role"] == "tool"]


def test_active_request_watch_is_retained_at_both_boundaries(rig):
    original = deepcopy(rig.engine.messages)
    chunks = run_stream(rig.engine)
    assert FRESH in actual_receipt_ids(rig.sdk.calls[0])
    assert SECOND in actual_receipt_ids(rig.sdk.calls[0])
    assert "call_old_generator" not in actual_receipt_ids(rig.sdk.calls[0])
    call_id = rig.ledger.rows()[0]["call_id"]
    assert chunks[-1].turn.model_source.call_id == call_id
    for phase in ("assembled", "sdk_kwargs"):
        rows = observations(rig, phase=phase, call_id=call_id)
        assert_emission(rows)
        assert watched(rows, FRESH)["presence"] == "retained"
        assert watched(rows, SECOND)["presence"] == "retained"
        assert watched(rows, "call_old_generator")["host_status"] == "denied"
        assert watched(rows, "call_old_selfcheck")["host_status"] == "interrupted"
        assert watched(rows, "call_old_generator")["presence"] == "missing"
        assert header(rows)["projection_complete"] is True
    assert rig.engine.messages == original
    assert set(rig.sdk.calls[0]) == {"model", "messages", "stream", "stream_options"}


@pytest.mark.parametrize("strip,expected", [(True, "missing"), (False, "retained")])
def test_second_user_old_success_is_missing_or_retained_by_actual_strip_setting(rig, strip, expected):
    rig.engine.compaction_settings = lambda: {
        "enabled": False, "context_window": 128000, "strip_tool_results": strip,
    }
    run_stream(rig.engine)
    run_second_user(rig.engine)
    assert len(rig.sdk.calls) == 2 and len(rig.ledger.rows()) == 2
    second = rig.ledger.rows()[1]["call_id"]
    assert (FRESH in actual_receipt_ids(rig.sdk.calls[1])) is (not strip)
    for phase in ("assembled", "sdk_kwargs"):
        rows = observations(rig, phase=phase, call_id=second)
        assert watched(rows, FRESH)["presence"] == expected
        assert watched(rows, FRESH)["host_status"] == "ok"
    cfg = header(observations(rig, phase="assembled", call_id=second))["configuration"]
    assert cfg["strip_tool_results"] is strip


@pytest.mark.parametrize("change,expected", [("drop", "receipt_missing"),
                                             ("payload", "payload_changed")])
def test_adapter_only_loss_or_same_id_payload_change_is_distinguished(rig, change, expected):
    class ChangingAdapter(OpenAIProvider):
        def _messages_for(self, model, messages):
            actual = super()._messages_for(model, messages)
            if change == "drop":
                return [m for m in actual if m.get("tool_call_id") != FRESH]
            return [{**m, "content": "[cleared]"} if m.get("tool_call_id") == FRESH else m
                    for m in actual]
    rig.router._clients["deepseek"] = ChangingAdapter(client=rig.sdk)
    run_stream(rig.engine)
    call_id = rig.ledger.rows()[0]["call_id"]
    assert watched(observations(rig, phase="assembled", call_id=call_id), FRESH)["presence"] == "retained"
    assert watched(observations(rig, phase="sdk_kwargs", call_id=call_id), FRESH)["presence"] == expected
    actual = [m for m in rig.sdk.calls[0]["messages"] if m.get("tool_call_id") == FRESH]
    if change == "drop":
        assert actual == []
    else:
        assert actual[0]["content"] == "[cleared]"


def test_persisted_projection_has_no_content_args_or_secret_values(rig):
    rig.engine.model_settings = {"extra_body": {"private_test_value": SENTINEL}}
    run_stream(rig.engine)
    assert SENTINEL in json.dumps(rig.sdk.calls[0])  # privacy must not alter the request
    rows = observations(rig, phase="sdk_kwargs")
    assert SENTINEL not in json.dumps(rows)
    assert "arguments" not in json.dumps(rows)
    message_rows = [message for row in rows if row["section"] == "messages" for message in row["rows"]]
    assert any(message["payload_sha256"] for message in message_rows)
    assert all(len(row.get("rows", [])) <= 10 and len(row) <= 20 for row in rows)


def feature():
    # Supplemental unit controls fail as assertions on an absent baseline feature;
    # the actual baseline RED proof is the engine-to-SDK tests above.
    assert importlib.util.find_spec("coworker.request_observation") is not None
    return importlib.import_module("coworker.request_observation")


def prepared(rig, *, sink=None, canonical=None, messages=None):
    obs = feature()
    return obs.prepare_request(
        canonical=rig.engine.messages if canonical is None else canonical,
        messages=rig.engine.messages if messages is None else messages,
        configuration={"strip_tool_results": False, "context_prune": False,
                       "context_window": 128000, "threshold_pct": 75},
        settings={}, summary_text=SENTINEL, working_state=SENTINEL,
        sink=sink or (lambda row: rig.audit.append({"stage": "model_request_structure",
                                                  "arguments": {"observation": row}})),
    )


def test_three_sdk_attempts_share_one_logical_id_and_record_final_parameters(rig):
    attempts = []

    def create(**kwargs):
        attempts.append(deepcopy(kwargs))
        if len(attempts) == 1:
            raise ValueError("'max_tokens' is not supported")
        if len(attempts) == 2:
            raise ValueError("stream_options is not supported")
        return iter(reply_chunks())

    rig.sdk.chat.completions.create = create
    rig.engine.model_settings = {"max_tokens": 1024}
    run_stream(rig.engine)
    meter, = rig.ledger.rows()
    rows = observations(rig, phase="sdk_kwargs", call_id=meter["call_id"])
    assert len(attempts) == 3 and meter["outcome"] == "ok"
    assert [header(rows, i)["controls"]["output_parameter"] for i in range(3)] == [
        "max_tokens", "max_completion_tokens", "max_completion_tokens"]
    assert "stream_options" in attempts[1] and "stream_options" not in attempts[2]
    assert header(rows, 1)["controls"]["stream_options_sha256"] != header(rows, 2)["controls"]["stream_options_sha256"]
    for attempt in range(3):
        assert_emission(rows, attempt)
        assert watched(rows, FRESH, attempt)["presence"] == "retained"


def test_lazy_interleaved_streams_and_direct_adapter_call_do_not_leak_id(rig):
    obs = feature()
    with obs.use_prepared(prepared(rig)):
        first = rig.router.stream(model=MODEL, messages=rig.engine.messages)
        second = rig.router.stream(model=MODEL, messages=rig.engine.messages)
    assert rig.sdk.calls == []  # creating a lazy stream is not an SDK create
    assert rig.audit._conn.execute(
        "SELECT count(*) FROM audit_events WHERE args LIKE '%sdk_kwargs%'"
    ).fetchone()[0] == 0
    assert obs._call.get() is None
    assert next(first).text_delta == "answer"
    assert obs._call.get() is None
    # A direct adapter invocation between outward yields has no Router ID.
    direct = list(rig.router._clients["deepseek"].stream(model="deepseek-flash", messages=[]))
    assert direct[-1].turn is not None and obs._call.get() is None
    assert next(second).text_delta == "answer" and obs._call.get() is None
    first.close()
    second.close()
    assert obs._call.get() is None
    meters = rig.ledger.rows()
    assert len(meters) == 2 and meters[0]["call_id"] != meters[1]["call_id"]
    assert all(row["outcome"] == "closed_early" for row in meters)
    rows = observations(rig, phase="sdk_kwargs")
    ids = {row["call_id"] for row in rows}
    assert ids == {row["call_id"] for row in meters}
    assert len([row for row in rows if row["section"] == "header"]) == 2


def test_unadvanced_stream_and_usage_gate_refusal_do_not_forge_sdk_receipt(rig, monkeypatch):
    obs = feature()
    with obs.use_prepared(prepared(rig)):
        stream = rig.router.stream(model=MODEL, messages=rig.engine.messages)
    stream.close()
    assert rig.sdk.calls == [] and rig.ledger.rows() == []
    assert rig.audit._conn.execute(
        "SELECT count(*) FROM audit_events WHERE args LIKE '%sdk_kwargs%'"
    ).fetchone()[0] == 0
    monkeypatch.setattr(rig.router, "_usage_gate", lambda scope: (_ for _ in ()).throw(RuntimeError("ceiling")))
    with obs.use_prepared(prepared(rig)), pytest.raises(RuntimeError, match="ceiling"):
        rig.router.complete(model=MODEL, messages=[])
    assert obs._call.get() is None and rig.sdk.calls == []


def test_extra_body_messages_makes_effective_message_retention_unknown(rig):
    rig.engine.model_settings = {"extra_body": {"messages": [{"role": "user", "content": SENTINEL}]}}
    run_stream(rig.engine)
    rows = observations(rig, phase="sdk_kwargs")
    assert FRESH in actual_receipt_ids(rig.sdk.calls[0])
    assert header(rows)["sdk_messages_override"] is True
    assert watched(rows, FRESH)["presence"] == "unknown_override"
    assert SENTINEL not in json.dumps(rows)


def test_many_rows_and_watches_reconstruct_after_real_audit_sanitization(rig):
    obs = feature()
    canonical = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
    for index in range(25):
        call_id = f"call_watch_{index}"
        canonical.extend([
            {"role": "assistant", "content": None, "tool_calls": [proposal(call_id)]},
            receipt(call_id, "ok", "success " + str(index)),
        ])
    with obs.use_prepared(prepared(rig, canonical=canonical, messages=canonical)):
        list(rig.router.stream(model=MODEL, messages=canonical))
    rows = observations(rig, phase="assembled")
    assert_emission(rows)
    h = header(rows)
    assert h["message_count"] == h["chunks"]["message_rows"] == 52
    assert h["watch_count"] == 25 and h["watches_recorded"] == 20 and h["watch_overflow"] == 5
    assert h["watch_complete"] is False and h["projection_complete"] is True
    assert h["chunks"]["messages"] == 6 and h["chunks"]["receipts"] == 2
    assert all(len(row) <= 20 and len(row.get("rows", [])) <= 10 for row in rows)


def test_truncated_view_is_explicit_and_does_not_certify_absence(rig):
    obs = feature()
    canonical, _ = seeded_history()
    messages = [{"role": "user", "content": "padding"} for _ in range(130)]
    with obs.use_prepared(prepared(rig, canonical=canonical, messages=messages)):
        list(rig.router.stream(model=MODEL, messages=messages))
    rows = observations(rig, phase="assembled")
    assert_emission(rows)
    assert header(rows)["message_count"] == 130 and header(rows)["rows_recorded"] == 120
    assert header(rows)["message_overflow"] == 10 and header(rows)["projection_complete"] is False
    assert watched(rows, FRESH)["presence"] == "unknown_incomplete"


@pytest.mark.parametrize("failure", ["middle_page", "completion_marker"])
def test_mid_page_sink_failure_cannot_leave_a_complete_emission(rig, failure):
    obs = feature()
    received = []

    def sink(row):
        if ((failure == "middle_page" and row["section"] == "messages" and row["chunk_index"] == 1)
                or (failure == "completion_marker" and row["section"] == "completion")):
            raise RuntimeError(SENTINEL)
        received.append(row)
        rig.audit.append({"stage": "model_request_structure", "arguments": {"observation": row}})

    messages = [{"role": "user", "content": SENTINEL} for _ in range(21)]
    with obs.use_prepared(prepared(rig, sink=sink, messages=messages)):
        list(rig.router.stream(model=MODEL, messages=messages))
    rows = observations(rig, phase="assembled")
    assert header(rows)["projection_complete"] is True  # view differs from delivery
    endings = [row for row in rows if row["section"] == "completion"]
    if failure == "middle_page":
        end, = endings
        assert end["emission_complete"] is False and end["failed_count"] == 1
        assert end["success_count"] == end["expected_count"] - 1
    else:
        assert endings == []
    with pytest.raises(AssertionError):
        assert_emission(rows)
    assert rig.ledger.rows()[0]["outcome"] == "ok" and SENTINEL not in json.dumps(received)


def test_invalid_payload_and_identity_are_unknown_without_stringifying_or_mutation(rig):
    obs = feature()

    class Hostile:
        def __str__(self):
            raise AssertionError("no arbitrary stringification")

    invalid = Hostile()
    messages = [{"role": "user", "content": invalid},
                {"role": "assistant", "content": None, "tool_calls": [proposal("bad\n" + SENTINEL)]},
                receipt("bad\n" + SENTINEL, "ok", SENTINEL)]
    rows = []
    original = messages[0]["content"]

    def create(**kwargs):
        assert kwargs["messages"][0]["content"] is invalid
        return iter(reply_chunks())

    with obs.use_prepared(prepared(rig, sink=rows.append, canonical=messages, messages=messages)):
        # SDK receives its original objects; this injected create does no copying.
        rig.sdk.chat.completions.create = create
        list(rig.router.stream(model=MODEL, messages=messages))
    assert messages[0]["content"] is original
    assert header([row for row in rows if row["phase"] == "assembled"])["projection_complete"] is False
    assert SENTINEL not in json.dumps(rows)
    receipt_rows = [watch for row in rows if row["section"] == "receipts" for watch in row["rows"]]
    assert all(watch["tool_call_id"] is None and watch["presence"] == "unknown" for watch in receipt_rows)


def completion_reply():
    return NS(model="deepseek-flash", choices=[NS(
        message=NS(content="answer", tool_calls=None), finish_reason="stop")],
        usage=NS(prompt_tokens=20, completion_tokens=3))


def test_concurrent_main_stream_and_unobserved_compaction_share_no_observer_or_id(rig):
    obs = feature()
    entered, release = threading.Event(), threading.Event()

    def create(**kwargs):
        rig.sdk.calls.append(deepcopy(kwargs))
        if kwargs.get("stream"):
            entered.set()
            assert release.wait(2), "bounded fake stream was not released"
            return iter(reply_chunks())
        return completion_reply()

    rig.sdk.chat.completions.create = create
    snapshot = prepared(rig)

    def main():
        with usage.scope(purpose=usage.PURPOSE_MAIN), obs.use_prepared(snapshot):
            list(rig.router.stream(model=MODEL, messages=rig.engine.messages))
        assert obs._call.get() is None and obs._prepared.get() is None

    def compaction():
        with usage.scope(purpose=usage.PURPOSE_COMPACTION):
            turn = rig.router.complete(model=MODEL, messages=[{"role": "user", "content": "summary input"}])
        assert obs._call.get() is None and obs._prepared.get() is None
        return turn

    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(main)
        assert entered.wait(2)
        try:
            summary = pool.submit(compaction).result(timeout=2)
        finally:
            release.set()
        running.result(timeout=2)
    meters = rig.ledger.rows()
    assert len(meters) == 2
    main_row, = [row for row in meters if row["purpose"] == usage.PURPOSE_MAIN]
    summary_row, = [row for row in meters if row["purpose"] == usage.PURPOSE_COMPACTION]
    assert summary.model_source.call_id == summary_row["call_id"] != main_row["call_id"]
    rows = observations(rig, phase="sdk_kwargs")
    assert {row["call_id"] for row in rows} == {main_row["call_id"]}
    assert_emission(rows)


def test_stop_while_producer_is_queued_has_no_dispatch_or_observer_leak(rig):
    obs = feature()
    queued, release = threading.Event(), threading.Event()

    class QueuedExecutor(ThreadPoolExecutor):
        def submit(self, fn, *args, **kwargs):
            future = super().submit(fn, *args, **kwargs)
            if getattr(fn, "__name__", "") == "produce":
                queued.set()
            return future

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(QueuedExecutor(max_workers=1))
        blocker = loop.run_in_executor(None, release.wait, 2)
        stream = rig.engine._astream()
        task = asyncio.create_task(stream.__anext__())
        while not queued.is_set():
            await asyncio.sleep(0)
        rig.engine.request_interrupt()
        try:
            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(task, 2)
        finally:
            release.set()
        await blocker
        # This probe runs on the same single worker after the queued producer.
        assert await loop.run_in_executor(None, obs._call.get) is None
        assert await loop.run_in_executor(None, obs._prepared.get) is None

    asyncio.run(asyncio.wait_for(run(), 3))
    assert rig.sdk.calls == [] and rig.ledger.rows() == []
    assert not [event for event in rig.events if event["stage"] == "model_request_structure"]


def test_complete_failure_and_observer_failure_leave_original_result_and_context(rig):
    obs = feature()

    def failed_sink(row):
        raise RuntimeError(SENTINEL)

    def failed_sdk(**kwargs):
        raise ValueError("original SDK failure")

    rig.sdk.chat.completions.create = failed_sdk
    with obs.use_prepared(prepared(rig, sink=failed_sink)), pytest.raises(ValueError, match="original SDK failure"):
        rig.router.complete(model=MODEL, messages=[])
    assert obs._call.get() is None and rig.ledger.rows()[0]["outcome"] == "error"
    rig.sdk.chat.completions.create = lambda **kwargs: completion_reply()
    with obs.use_prepared(prepared(rig, sink=failed_sink)):
        turn = rig.router.complete(model=MODEL, messages=[])
    assert turn.text == "answer" and obs._call.get() is None
    assert len(rig.ledger.rows()) == 2 and rig.ledger.rows()[1]["outcome"] == "ok"


def test_orphan_receipt_and_duplicate_identity_never_become_retained(rig):
    obs = feature()
    canonical, _ = seeded_history()
    orphan = [receipt(FRESH, "ok", canonical[8]["content"])]
    rows = []
    with obs.use_prepared(prepared(rig, sink=rows.append, canonical=canonical, messages=orphan)):
        list(rig.router.stream(model=MODEL, messages=orphan))
    assert watched([row for row in rows if row["phase"] == "assembled"], FRESH)["presence"] == "proposal_missing"
    duplicate = [{"role": "assistant", "content": None,
                  "tool_calls": [proposal(FRESH), proposal(FRESH)]},
                 receipt(FRESH, "ok", canonical[8]["content"])]
    rows.clear()
    with obs.use_prepared(prepared(rig, sink=rows.append, canonical=canonical, messages=duplicate)):
        list(rig.router.stream(model=MODEL, messages=duplicate))
    assert watched([row for row in rows if row["phase"] == "assembled"], FRESH)["presence"] == "ambiguous"


def test_reused_id_across_canonical_batches_cannot_borrow_new_same_payload_receipt(rig):
    obs = feature()
    call_id = "call_reused_identity"
    canonical = [
        {"role": "user", "content": "old request"},
        {"role": "assistant", "content": None, "tool_calls": [proposal(call_id)]},
        receipt(call_id, "ok", "same receipt bytes"),
        {"role": "user", "content": "new request"},
        {"role": "assistant", "content": None, "tool_calls": [proposal(call_id)]},
        receipt(call_id, "ok", "same receipt bytes"),
    ]
    # The old batch has been cleared; only the new pair actually reaches SDK.
    feed = canonical[3:]
    with obs.use_prepared(prepared(rig, canonical=canonical, messages=feed)):
        list(rig.router.stream(model=MODEL, messages=feed))
    assert actual_receipt_ids(rig.sdk.calls[0]) == [call_id]
    for phase in ("assembled", "sdk_kwargs"):
        rows = observations(rig, phase=phase)
        watches = [watch for row in rows if row["section"] == "receipts"
                   for watch in row["rows"] if watch["tool_call_id"] == call_id]
        assert [watch["canonical_batch_index"] for watch in watches] == [1, 4]
        assert len(watches) == 2
        assert all(watch["presence"] == "ambiguous" for watch in watches)
