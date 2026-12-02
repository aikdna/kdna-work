"""Provider-declared model provenance only; fake SDK, no network or credentials."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from coworker import usage
from coworker.audit import AuditStore
from coworker.engine import TurnEngine, _assistant_message
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, OpenAIProvider, ProviderClient, ProviderRouter, StreamChunk
from coworker.providers.base import ProviderModelSource, TokenUsage
from coworker.providers.vertex_provider import VertexProvider
from coworker.tools import ToolRegistry


CANONICAL = "deepseek:deepseek-flash"
WIRE = "deepseek-flash"
REPORTED = "provider-build-20261001"


class FakeSDK:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []
        self.chat = NS(completions=NS(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.reply, Exception):
            raise self.reply
        return iter(self.reply) if kwargs.get("stream") else self.reply


def response(model=REPORTED):
    return NS(model=model, choices=[NS(
        message=NS(content="answer", tool_calls=None), finish_reason="stop",
    )], usage=NS(prompt_tokens=20, completion_tokens=3))


def chunk(model=REPORTED, *, text=None, empty=False, usage_on=False):
    return NS(
        model=model,
        choices=[] if empty else [NS(delta=NS(content=text, tool_calls=None), finish_reason="stop")],
        usage=NS(prompt_tokens=20, completion_tokens=3) if usage_on else None,
    )


def router_for(tmp_path, reply, monkeypatch=None):
    sdk = FakeSDK(reply)
    ledger = usage.UsageLedger(tmp_path / "isolated-ledger.sqlite3")
    router = ProviderRouter(usage_ledger=ledger)
    router._clients["deepseek"] = OpenAIProvider(client=sdk)
    if monkeypatch is not None:
        monkeypatch.setattr("coworker.providers.router.uuid.uuid4", lambda: NS(hex="host-call-id"))
    return router, ledger, sdk


def final_turn(router):
    return list(router.stream(model=CANONICAL, messages=[]))[-1].turn


def test_old_assistant_turn_fields_and_usage_default_id_remain_compatible(tmp_path):
    turn = AssistantTurn("old answer", [], "stop", None, None, {}, TokenUsage(input=1))
    assert turn.model_source is None
    assert "_model_source" not in _assistant_message(turn, model="old-model")
    ledger = usage.UsageLedger(tmp_path / "ledger.sqlite3")
    old = ledger.record(provider="stub", model="old-model")
    explicit = ledger.record(provider="stub", model="old-model", call_id="host-selected-id")
    assert len(old.call_id) == 32 and old.call_id != explicit.call_id
    assert explicit.call_id == "host-selected-id"
    assert [row["model"] for row in ledger.rows()] == ["old-model", "old-model"]


def test_complete_keeps_canonical_wire_and_reported_names_independent(tmp_path):
    router, ledger, sdk = router_for(tmp_path, response())
    with usage.scope(session_id="sid", purpose=usage.PURPOSE_MAIN):
        turn = router.complete(model=CANONICAL, messages=[])
    source = turn.model_source.as_dict()
    row, = ledger.rows()
    assert source["request_model"] == row["model"] == CANONICAL
    assert source["request_wire_model"] == sdk.calls[0]["model"] == WIRE
    assert source["reported_model"] == REPORTED
    assert source["source"] == "chat_completion.model"
    assert source["call_id"] == row["call_id"]
    assert row["session_id"] == "sid" and row["provider"] == source["provider"] == "deepseek"
    assert row["outcome"] == "ok" and row["input_tokens"] == 20


def test_complete_absent_model_attribute_is_missing_not_requested_fallback(tmp_path):
    reply = response()
    del reply.model
    router, _, _ = router_for(tmp_path, reply)
    source = router.complete(model=CANONICAL, messages=[]).model_source.as_dict()
    assert source["status"] == "missing" and source["missing_observed"] is True
    assert source["reported_model"] is None and source["reported_models"] == []


@pytest.mark.parametrize("field,status", [(None, "missing"), ("", "missing"), (42, "invalid"),
                                          ("name\nraw-body", "invalid"), ("x" * 129, "invalid")])
def test_complete_missing_or_invalid_response_name_is_never_request_fallback(field, status, tmp_path):
    router, ledger, _ = router_for(tmp_path, response(field))
    turn = router.complete(model=CANONICAL, messages=[])
    source = turn.model_source.as_dict()
    assert source["status"] == status
    assert source["reported_model"] is None and source["reported_models"] == []
    assert source["request_model"] == CANONICAL
    assert ledger.rows()[0]["model"] == CANONICAL
    assert "raw-body" not in json.dumps(source)


def test_stream_reads_model_on_no_choices_only_chunk(tmp_path):
    router, ledger, sdk = router_for(tmp_path, [chunk(empty=True, usage_on=True)])
    turn = final_turn(router)
    row, = ledger.rows()
    source = turn.model_source.as_dict()
    assert turn.text is None
    assert source["reported_model"] == REPORTED and source["status"] == "reported"
    assert source["source"] == "chat_completion_chunk.model"
    assert source["call_id"] == row["call_id"]
    assert sdk.calls[0]["model"] == WIRE and row["model"] == CANONICAL
    assert bool(row["usage_known"]) is True and bool(row["streamed"]) is True


def test_stream_missing_field_stays_visible_without_erasing_known_name(tmp_path):
    router, _, _ = router_for(tmp_path, [chunk(None, text="answer"), chunk(empty=True, usage_on=True)])
    source = final_turn(router).model_source.as_dict()
    assert source["reported_model"] == REPORTED
    assert source["missing_observed"] is True and source["invalid_observed"] is False


def test_stream_entirely_missing_model_does_not_inherit_requested_model(tmp_path):
    router, ledger, _ = router_for(tmp_path, [chunk(None, text="answer"), chunk(None, empty=True)])
    source = final_turn(router).model_source.as_dict()
    assert source["status"] == "missing" and source["reported_model"] is None
    assert source["reported_models"] == [] and source["request_wire_model"] == WIRE
    row, = ledger.rows()
    assert bool(row["usage_known"]) is False and row["input_tokens"] is None


def test_stream_conflict_in_usage_only_chunk_is_not_first_or_last_name_success(tmp_path):
    router, ledger, _ = router_for(tmp_path, [chunk("build-A", text="answer"), chunk("build-B", empty=True)])
    source = final_turn(router).model_source.as_dict()
    assert source["status"] == "conflict" and source["reported_model"] is None
    assert source["reported_models"] == ["build-A", "build-B"]
    assert len(ledger.rows()) == 1 and ledger.rows()[0]["outcome"] == "ok"


def test_stream_collection_is_bounded_and_control_characters_never_persist(tmp_path):
    router, _, _ = router_for(tmp_path, [chunk("build-A"), chunk("build-B"), chunk("build-C"),
                                       chunk("secret\x00body"), chunk("x" * 129), chunk({"raw": "body"})])
    source = final_turn(router).model_source.as_dict()
    assert source["status"] == "conflict" and source["reported_models"] == ["build-A", "build-B"]
    assert source["names_overflow"] is True and source["invalid_observed"] is True
    encoded = json.dumps(source)
    assert "secret" not in encoded and "body" not in encoded and "build-C" not in encoded


def test_arbitrary_model_object_is_not_compared_or_stringified(tmp_path):
    class BadModel:
        def __eq__(self, other):
            raise AssertionError("do not compare arbitrary response data")
        def __str__(self):
            raise AssertionError("do not stringify arbitrary response data")
    router, _, _ = router_for(tmp_path, response(BadModel()))
    source = router.complete(model=CANONICAL, messages=[]).model_source.as_dict()
    assert source["status"] == "invalid" and source["reported_models"] == []


def test_stream_invalid_field_with_valid_name_is_explicitly_invalid(tmp_path):
    router, _, _ = router_for(tmp_path, [chunk(REPORTED), chunk("model\rforged-row", empty=True)])
    source = final_turn(router).model_source.as_dict()
    assert source["status"] == "invalid" and source["reported_model"] is None
    assert source["reported_models"] == [REPORTED] and source["invalid_observed"] is True


def test_cancel_records_one_unknown_call_with_the_allocated_id(tmp_path, monkeypatch):
    router, ledger, _ = router_for(tmp_path, [chunk(text="partial"), chunk(empty=True, usage_on=True)], monkeypatch)
    stream = router.stream(model=CANONICAL, messages=[])
    first = next(stream)
    assert first.text_delta == "partial" and first.turn is None
    stream.close()
    row, = ledger.rows()
    assert row["call_id"] == "host-call-id" and row["model"] == CANONICAL
    assert row["outcome"] == "closed_early" and bool(row["usage_known"]) is False
    assert row["input_tokens"] is None


def test_stream_exception_is_not_swallowed_or_recorded_as_success(tmp_path, monkeypatch):
    def broken_chunks():
        yield chunk(text="partial")
        raise RuntimeError("fake stream failure")
    router, ledger, _ = router_for(tmp_path, broken_chunks(), monkeypatch)
    stream = router.stream(model=CANONICAL, messages=[])
    assert next(stream).text_delta == "partial"
    with pytest.raises(RuntimeError, match="fake stream failure"):
        next(stream)
    row, = ledger.rows()
    assert row["call_id"] == "host-call-id" and row["outcome"] == "error"
    assert bool(row["usage_known"]) is False and row["model"] == CANONICAL


def test_complete_exception_keeps_one_error_call_and_the_original_exception(tmp_path, monkeypatch):
    router, ledger, _ = router_for(tmp_path, RuntimeError("fake completion failure"), monkeypatch)
    with pytest.raises(RuntimeError, match="fake completion failure"):
        router.complete(model=CANONICAL, messages=[])
    row, = ledger.rows()
    assert row["call_id"] == "host-call-id" and row["outcome"] == "error"
    assert bool(row["usage_known"]) is False and row["model"] == CANONICAL


def test_final_metadata_and_finally_row_share_id_even_when_stream_closed_after_turn(tmp_path):
    router, ledger, _ = router_for(tmp_path, [chunk(empty=True, usage_on=True)])
    stream = router.stream(model=CANONICAL, messages=[])
    turn = next(stream).turn
    assert ledger.rows() == []  # finally has not run; ID already available on turn
    stream.close()
    row, = ledger.rows()
    assert row["call_id"] == turn.model_source.call_id and row["outcome"] == "closed_early"
    assert bool(row["usage_known"]) is True  # counts arrived; no second or fabricated call


def test_engine_audit_and_canonical_sidecar_are_structured_and_never_replayed(tmp_path):
    router, ledger, sdk = router_for(tmp_path, [chunk(text="answer"), chunk(empty=True, usage_on=True)])
    audit = AuditStore(tmp_path / "audit.sqlite3")
    seen = []
    def sink(event):
        seen.append(event)
        audit.append(event)
    engine = TurnEngine(provider=router, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model=CANONICAL, audit_sink=sink)
    engine.audit_context = {"session_id": "sid"}
    async def run():
        return [event async for event in engine.run("hello")]
    asyncio.run(run())
    source = engine.messages[-1]["_model_source"]
    row, = ledger.rows()
    event, = [item for item in seen if item["stage"] == "model_response_source"]
    assert event["arguments"]["model_source"] == source
    assert source["call_id"] == row["call_id"] and source["request_model"] == row["model"] == CANONICAL
    persisted, = audit._conn.execute("SELECT args FROM audit_events WHERE stage='model_response_source'").fetchall()
    assert json.loads(persisted[0])["model_source"] == source
    assert all("_model_source" not in message for message in engine._outbound_messages())
    assert all("_model_source" not in message for message in sdk.calls[0]["messages"])
    audit.close()


def test_other_provider_without_metadata_keeps_existing_behavior(tmp_path):
    class OldClient(ProviderClient):
        def complete(self, **kwargs):
            return AssistantTurn(text="old provider")
        def stream(self, **kwargs):
            yield StreamChunk(turn=self.complete(**kwargs))
        def capabilities(self, model):
            return None
    ledger = usage.UsageLedger(tmp_path / "ledger.sqlite3")
    router = ProviderRouter(usage_ledger=ledger)
    router._clients["openai"] = OldClient()
    turn = router.complete(model="old-model", messages=[])
    assert turn.text == "old provider" and turn.model_source is None
    row, = ledger.rows()
    assert row["model"] == "old-model" and row["outcome"] == "ok"


def test_multiple_calls_never_reuse_the_same_source_or_meter_id(tmp_path):
    router, ledger, _ = router_for(tmp_path, response())
    first = router.complete(model=CANONICAL, messages=[])
    second = router.complete(model=CANONICAL, messages=[])
    rows = ledger.rows()
    assert len(rows) == 2
    assert first.model_source.call_id == rows[0]["call_id"]
    assert second.model_source.call_id == rows[1]["call_id"]
    assert first.model_source.call_id != second.model_source.call_id


def test_failed_meter_write_does_not_change_a_valid_provider_response(tmp_path, monkeypatch):
    router, ledger, _ = router_for(tmp_path, response())
    def failed_record(**kwargs):
        raise RuntimeError("fake ledger write failure")
    monkeypatch.setattr(ledger, "record", failed_record)
    turn = router.complete(model=CANONICAL, messages=[])
    assert turn.text == "answer" and turn.model_source.call_id
    assert turn.model_source.as_dict()["reported_model"] == REPORTED
    assert ledger.rows() == []  # correlation ID does not claim successful persistence


@pytest.mark.parametrize("streamed", [False, True])
def test_vertex_openweight_records_actual_inner_sdk_wire_model(streamed, tmp_path):
    # Two real routing layers, injected SDK only: neither credentials nor network.
    wire = "meta/llama-4-maverick-17b-128e-instruct-maas"
    canonical = f"vertex:openweight/{wire}"
    reply = [chunk(text="answer"), chunk(empty=True, usage_on=True)] if streamed else response()
    sdk = FakeSDK(reply)
    vertex = VertexProvider(openweight_client=OpenAIProvider(client=sdk))
    ledger = usage.UsageLedger(tmp_path / "vertex-ledger.sqlite3")
    router = ProviderRouter(usage_ledger=ledger)
    router._clients["vertex"] = vertex
    if streamed:
        turn = list(router.stream(model=canonical, messages=[]))[-1].turn
    else:
        turn = router.complete(model=canonical, messages=[])
    source = turn.model_source.as_dict()
    row, = ledger.rows()
    assert source["provider"] == row["provider"] == "vertex"
    assert source["request_model"] == row["model"] == canonical
    assert source["request_wire_model"] == sdk.calls[0]["model"] == wire
    assert source["request_wire_model"] != f"openweight/{wire}"
    assert source["reported_model"] == REPORTED and source["status"] == "reported"
    assert source["call_id"] == row["call_id"]
    assert bool(row["streamed"]) is streamed
    assert bool(row["usage_known"]) is True and row["outcome"] == "ok"
