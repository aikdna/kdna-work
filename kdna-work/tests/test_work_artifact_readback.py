"""A selected Work task reports the actual read of its saved text version."""

import asyncio
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from coworker.engine import ApprovalOutcome
from coworker.events import EventType
from coworker.providers import AssistantTurn, OpenAIProvider, ToolCall
from coworker.providers.base import StreamChunk, TokenUsage
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord
from coworker.task_judgment import SCHEMA_VERSION
from test_deepseek_roundtrip import Client as DeepSeekClient, MODEL as DEEPSEEK_MODEL
from test_engine import ScriptedProvider


PATH = "out.md"
TEXT = "版本记录\r\n第二项\r\n"
SECOND_TEXT = "版本记录\r\n修订后的第二项\r\n"
FINAL = "已保存工作文件。"
POSITION_REQUIREMENT = "Put the checksum on the second line"
ORDER_REQUIREMENT = "Keep the opening before the independent note"
FACT_REQUIREMENT = "The approved total is 17 points"
JUDGMENT_BLOCK = f"<task-judgment-context>{POSITION_REQUIREMENT}. {ORDER_REQUIREMENT}.</task-judgment-context>"
REVIEW_BOUNDARIES = tuple(
    {"id": identifier, "statement": statement, "requires_exception_check": False}
    for identifier, statement in (
        ("boundary:fixture-position", POSITION_REQUIREMENT), ("boundary:fixture-order", ORDER_REQUIREMENT),
    )
)
CURRENT_REQUEST = "Write an editable record"
BAD_VALUE = "Approved total: 15 points"
GOOD_VALUE = "Approved total: 17 points"
INDEPENDENT_NOTE = "Keep this independent note."
REVIEW_FILE = f"Recorded opening\n{BAD_VALUE}\n{INDEPENDENT_NOTE}\n"
READY_LINK = f"[记录](artifact:{PATH})"
PREMATURE_CLAIM = f"Already confirmed the required position. {READY_LINK}"


class ReadbackProvider(ScriptedProvider):
    def __init__(self, turns):
        super().__init__(turns)
        self.requests = []

    def complete(self, *, model, messages, tools=None, **kwargs):
        self.requests.append((messages, tools))
        return super().complete(model=model, messages=messages, tools=tools, **kwargs)

    def stream(self, *, model, messages, tools=None, **kwargs):
        turn = self.complete(model=model, messages=messages, tools=tools, **kwargs)
        if turn.text:
            yield StreamChunk(text_delta=turn.text)
        yield StreamChunk(turn=turn)


class CompatibleReadbackProvider(OpenAIProvider):
    """Exercise the actual provider wire transformation with an in-memory SDK client."""

    def __init__(self, turns):
        responses = []
        for turn in turns:
            tool_calls = [
                SimpleNamespace(id=tool.id, index=index, function=SimpleNamespace(
                    name=tool.name, arguments=json.dumps(tool.arguments),
                ))
                for index, tool in enumerate(turn.tool_calls)
            ]
            message = SimpleNamespace(
                content=turn.text, tool_calls=tool_calls, reasoning_content=turn.reasoning,
            )
            finish = turn.finish_reason or ("tool_calls" if tool_calls else "stop")
            responses.append(SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish)]))
        self.peer = DeepSeekClient(*responses)
        super().__init__(client=self.peer)

    @property
    def calls(self):
        return len(self.peer.calls)


def _resolve_work_judgment(selection, existing):
    context = {
        "block": JUDGMENT_BLOCK, "meta": {"selection_mode": "selected"}, "review_boundaries": REVIEW_BOUNDARIES,
    }
    if existing is not None:
        return existing, context
    digest = hashlib.sha256(JUDGMENT_BLOCK.encode()).hexdigest()
    return {
        "schema": SCHEMA_VERSION, "mode": "selected", "explicit": True,
        "created_at": "2026-12-01T00:00:00Z", "selection": selection,
        "asset": {
            "asset_id": selection["asset_id"], "version": selection["asset_version"],
            "title": "Fixture", "state": "installed", "asset_sha256": digest,
        },
        "read": {
            "channel": "fixture", "kind": "exact_selection", "status": "ok", "tuple": {},
            "snapshot_id": "", "receipt": {}, "budget": {}, "diagnostics": [],
            "body_bytes": len(JUDGMENT_BLOCK.encode()), "asset_sha256": digest,
        },
        "hashes": {
            "content_sha256": digest, "prepared_block_sha256": digest,
            "bytes": len(JUDGMENT_BLOCK.encode()),
        },
        "attempts": [],
    }, context


def _work_case(tmp_path, monkeypatch, actions, *, selected=True, deny_read=False,
               before_reply=None, after_read=None, review_turns=None, review_allowed=False,
               step_limit=None, original_reply=FINAL, inspect_result=None, question_asker=None,
               agent="cowork", compatible_wire=False, current_fact=""):
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    turns = [
        AssistantTurn(tool_calls=[
            ToolCall(id=f"fixture-{i}-{j}", name=name, arguments=args)
            for j, (name, args) in enumerate(batch if isinstance(batch, list) else [batch])
        ])
        for i, batch in enumerate(actions)
    ]
    original_turn = original_reply if isinstance(original_reply, AssistantTurn) else AssistantTurn(text=original_reply)
    final_turn = review_turns[-1] if review_turns else original_turn
    provider_class = CompatibleReadbackProvider if compatible_wire else ReadbackProvider
    provider = provider_class([*turns, original_turn, *(review_turns or [])])
    model = DEEPSEEK_MODEL if compatible_wire else "local:fixture"
    manager = SessionManager(workspace=workspace, data_dir=state, provider=provider, model=model)
    engine = manager.get_engine("readback", agent=agent, workspace=str(workspace))
    assert engine.reply_artifact_history

    async def approve(_request):
        return ApprovalOutcome.ONCE

    engine.approver = approve
    engine.work_judgment_resolver = _resolve_work_judgment
    engine.question_asker = question_asker
    if before_reply is not None:
        complete = provider.complete

        def complete_after_fixture(**kwargs):
            if provider.calls == len(actions):
                before_reply(engine)
            return complete(**kwargs)

        provider.complete = complete_after_fixture
    if after_read is not None:
        original = engine._apply_post_tool_hook

        def post_tool(tool_call, result):
            original(tool_call, result)
            if tool_call.name == "read_file":
                after_read(engine)

        engine._apply_post_tool_hook = post_tool
    if deny_read:
        engine.permissions.engine_envelope = lambda name, *_: (
            SimpleNamespace(allowed=False, reason="fixture_access_denied") if name == "read_file" else None
        )

    async def run():
        selection = {"asset_id": "asset:fixture", "asset_version": "1.0.0", "judgment_ids": ["order"]}
        return [
            event async for event in engine.run(
                f"{CURRENT_REQUEST}. {FACT_REQUIREMENT}. {current_fact}".strip(),
                judgment_selection=selection if selected else None,
                max_steps=step_limit if review_allowed else len(actions) + 1,
            )
        ]

    events = asyncio.run(run())
    final = [event.data["text"] for event in events if event.type is EventType.ASSISTANT_MESSAGE][-1]
    if final_turn.finish_reason == "length":
        assert events[-1].type is EventType.ERROR and events[-1].data["error_type"] == "OutputTokenLimit"
    else:
        assert events[-1].type is EventType.TURN_END and events[-1].data["status"] == "completed"
    assert provider.calls == len(actions) + 1 + len(review_turns or [])
    assert all(
        "_artifact_readback" not in message and "_artifact_review_evidence" not in message
        and "_artifact_review_accounting" not in message
        for message in manager.session_messages_snapshot("readback")["messages"]
    )
    if inspect_result is not None:
        inspect_result(manager, engine)
    return workspace, engine, final, events


def _write(content=TEXT, *, path=PATH):
    return "write_file", {"path": path, "content": content}


def _read(path=PATH, **options):
    return "read_file", {"path": path, **options}


def _receipts(engine):
    return [message["_artifact_readback"] for message in engine.messages if "_artifact_readback" in message]


def _system_text(messages):
    return "\n\n".join(message["content"] for message in messages if message.get("role") == "system")


def test_full_authorized_read_reuses_latest_exact_bytes_without_an_extra_call(tmp_path, monkeypatch):
    workspace, engine, final, _ = _work_case(tmp_path, monkeypatch, [
        _write(), _read("./out.md"), _write(SECOND_TEXT), _read(str(tmp_path / "workspace" / PATH)),
    ])
    target = workspace / PATH
    assert target.read_bytes() == SECOND_TEXT.encode()
    assert "已完整读回本次写入的 1 份文本" in final
    assert engine.messages[-1]["content"] == final
    before, latest = _receipts(engine)
    assert before[1] == latest[1] == hashlib.sha256(os.fsencode(target)).hexdigest()
    assert str(target) not in str(latest)
    assert latest[2] > before[2]
    assert latest[3] == "sha256:" + hashlib.sha256(SECOND_TEXT.encode()).hexdigest()
    assert all("_artifact_readback" not in message for message in engine._outbound_messages())
    prompt = _system_text(engine._outbound_messages())
    assert JUDGMENT_BLOCK in prompt
    assert "criterion by criterion" in prompt
    assert "when the request or selected judgment requires exact quotation" in prompt
    assert "faithful paraphrases" in prompt
    assert "confirmed discrepancies" in prompt
    assert "Use ask_user" in prompt


@pytest.mark.parametrize("case", ["no-read", "before-write", "later-write", "confusable-file", "partial", "spill", "denied"])
def test_incomplete_or_unrelated_evidence_never_earns_readback(tmp_path, monkeypatch, case):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    if case == "before-write":
        (workspace / PATH).write_bytes(TEXT.encode())
    if case == "confusable-file":
        (workspace / "other").mkdir()
        (workspace / "other" / PATH).write_bytes(TEXT.encode())
    body = "可编辑的内容\n" * 800 if case == "spill" else TEXT
    actions = {
        "no-read": [_write()],
        "before-write": [_read(), _write()],
        "later-write": [_write(), _read(), _write()],
        "confusable-file": [_write(), _read(f"other/{PATH}")],
        "partial": [_write(), _read(start_byte=3)],
        "spill": [_write(body), _read()],
        "denied": [_write(), _read()],
    }[case]
    _, engine, final, events = _work_case(
        tmp_path, monkeypatch, actions, deny_read=case == "denied", original_reply=PREMATURE_CLAIM,
    )
    assert (workspace / PATH).read_bytes() == body.encode()
    assert "1 份待完整读回" in final
    assert "已完整读回" not in final
    assert len(_receipts(engine)) == (1 if case == "later-write" else 0)
    assert all(PREMATURE_CLAIM not in (event.data.get("text") or "") for event in events)
    if case == "spill":
        assert any(message.get("_spill") for message in engine.messages if message["role"] == "tool")
    if case == "denied":
        assert any(
            event.type is EventType.TOOL_FINISHED and event.data["name"] == "read_file"
            and event.data["status"] == "denied" for event in events
        )


def test_unselected_work_keeps_existing_response(tmp_path, monkeypatch):
    _, engine, final, _ = _work_case(tmp_path, monkeypatch, [_write(), _read()], selected=False)
    assert final == FINAL
    assert not _receipts(engine)
    assert "criterion by criterion" not in _system_text(engine._outbound_messages())


def test_code_keeps_reply_history_without_starting_a_work_review(tmp_path, monkeypatch):
    _, engine, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], agent="code",
        review_allowed=True, original_reply=READY_LINK,
    )
    assert final == READY_LINK
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == ["write_file"]
    assert any(event.data.get("artifact_reply_id") for event in events if event.type is EventType.ASSISTANT_MESSAGE)
    prompt = _system_text(engine.provider.requests[-1][0])
    assert JUDGMENT_BLOCK in prompt and "criterion by criterion" not in prompt
    assert not _receipts(engine)


def test_read_and_same_digest_rewrite_in_one_batch_still_needs_the_new_read(tmp_path, monkeypatch):
    _, engine, final, events = _work_case(tmp_path, monkeypatch, [_write(), [_write(), _read()]])
    tools = [event.data for event in events if event.type is EventType.TOOL_FINISHED]
    assert [(tool["name"], tool["status"]) for tool in tools] == [
        ("write_file", "ok"), ("read_file", "ok"), ("write_file", "ok"),
    ]
    [receipt] = _receipts(engine)
    [latest] = engine.provenance.records()
    assert receipt[3] == latest.sha256 and receipt[2] < latest.step
    assert "1 份待完整读回" in final


def test_delayed_tool_result_cannot_borrow_a_later_write_step(tmp_path, monkeypatch):
    def record_later_write(engine):
        ledger = engine.provenance
        [earlier] = ledger.records()
        ledger.record_write(
            tool=earlier.tool, path=earlier.path, target=earlier.target, step=earlier.step + 1,
            source_turn_id=earlier.source_turn_id, length=earlier.length, sha256=earlier.sha256,
        )

    _, engine, final, _ = _work_case(tmp_path, monkeypatch, [_write(), _read()], after_read=record_later_write)
    assert not _receipts(engine)
    assert "1 份待完整读回" in final


def test_untrusted_or_damaged_history_does_not_break_completion_or_satisfy_readback(tmp_path, monkeypatch):
    def damage(engine):
        [write] = engine.provenance.records()
        target_id = hashlib.sha256(os.fsencode(write.target)).hexdigest()
        exact = [write.source_turn_id, target_id, write.step, write.sha256]
        engine.messages.extend([
            {"role": "assistant", "_display": {"tool_status": "ok"}, "_artifact_readback": exact},
            {"role": "tool", "_display": {"tool_status": "denied"}, "_artifact_readback": exact},
            {"role": "tool", "_display": {"tool_status": "ok"}, "_artifact_readback": target_id},
            {"role": "tool", "_display": {"tool_status": "ok"}, "_artifact_readback": exact[:1]},
            {"role": "tool", "_display": {"tool_status": "ok"},
             "_artifact_readback": [exact[0], [exact[1]], exact[2], exact[3]]},
        ])

    _, _, final, _ = _work_case(tmp_path, monkeypatch, [_write()], before_reply=damage)
    assert "1 份待完整读回" in final


def _report(*checks):
    return json.dumps({"checks":checks}, ensure_ascii=False)


def _fact(passage=BAD_VALUE, observed="15"):
    return {
        "kind":"value", "source":"request", "requirement":FACT_REQUIREMENT,
        "expected":"17", "observed":observed, "unit":"points", "evidence":passage,
    }


def _order():
    return {
        "kind":"order", "source":"judgment", "requirement":ORDER_REQUIREMENT,
        "boundary_id":"boundary:fixture-order", "applicability":CURRENT_REQUEST,
        "expected":"before", "observed":"before", "evidence":"Recorded opening",
        "other_evidence":INDEPENDENT_NOTE,
    }


def _edit(*, path=PATH, old=BAD_VALUE, new=GOOD_VALUE, evidence=True):
    return AssistantTurn(
        text=_report(_fact()) if evidence else "",
        tool_calls=[ToolCall(id="review-edit", name="replace_in_file",
                             arguments={"path": path, "old": old, "new": new})],
    )


def test_same_turn_review_reads_revises_and_reopens_both_versions(tmp_path, monkeypatch):
    updated = REVIEW_FILE.replace(BAD_VALUE, GOOD_VALUE)

    def check_versions(manager, engine):
        manager.session_store.save(SessionRecord(
            session_id="readback", agent="cowork", model=engine.model, mode=engine.permissions.mode.value,
            workspace=str(tmp_path / "workspace"), messages=list(engine.messages),
        ))
        revisions = [message["_artifact_reply"]["id"] for message in engine.messages
                     if message["role"] == "tool" and message.get("_artifact_reply")]
        assert len(revisions) == 2
        for reply_id, text in zip(revisions, (REVIEW_FILE, updated)):
            result = manager.checked_reply_artifact("readback", PATH, reply_id)
            assert result["ok"] and result["bytes"] == text.encode()

    workspace, engine, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True, original_reply=PREMATURE_CLAIM,
        review_turns=[_edit(), AssistantTurn(text=_report(_fact(GOOD_VALUE, "17")))],
        inspect_result=check_versions,
    )
    assert (workspace / PATH).read_bytes() == updated.encode()
    assert "已完整读回" in final
    assert all(PREMATURE_CLAIM not in (event.data.get("text") or "") for event in events)
    assert all(PREMATURE_CLAIM not in message["content"] for message in engine.messages)
    assert len([message for message in engine.messages if message["role"] == "user"]) == 1
    assert len([message for message in engine.messages if message.get("_artifact_review_dispatch")]) == 2
    initial, revised = _receipts(engine)
    assert initial[2] < revised[2] and initial[3] != revised[3]
    saved = [message["_artifact_review_evidence"] for message in engine.messages if "_artifact_review_evidence" in message]
    assert [receipt["file_sha256"] for receipt in saved] == [initial[3], revised[3]]
    assert [receipt["checks"][0]["verdict"] for receipt in saved] == ["conflict", "match"]
    assert "已按保存版本核实 1 项要求" in final
    tools = [event.data for event in events if event.type is EventType.TOOL_FINISHED]
    assert [(tool["name"], tool["status"]) for tool in tools] == [
        ("write_file", "ok"), ("read_file", "ok"), ("replace_in_file", "ok"), ("read_file", "ok"),
    ]
    compare, tool_schema = engine.provider.requests[2]
    assert JUDGMENT_BLOCK in _system_text(compare)
    assert "For each criterion" in compare[-1]["content"] and "Preserve faithful paraphrases" in compare[-1]["content"]
    assert REVIEW_FILE in [message["content"] for message in compare if message["role"] == "tool"]
    assert {tool["function"]["name"] for tool in tool_schema} == {"replace_in_file", "ask_user"}
    assert engine.provider.requests[3][1] is None


def test_same_unit_for_another_subject_cannot_authorize_a_repair(tmp_path, monkeypatch):
    other = "Retake total: 15 points"
    original = REVIEW_FILE.replace(BAD_VALUE, other)
    proposed = _edit(old=other, new="Retake total: 17 points", evidence=False)
    proposed.text = _report(_fact(other))
    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, [_write(original)], review_allowed=True, review_turns=[proposed],
    )
    assert (workspace / PATH).read_bytes() == original.encode()
    assert "待确认" in final
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == [
        "write_file", "read_file",
    ]


def test_unverified_report_and_one_wrong_tool_lead_to_one_scoped_and_verified_repair(tmp_path, monkeypatch):
    old = "Current introduction\nChecksum S31"
    new = "Checksum S31\nCurrent introduction"
    original = f"# Technical record\n\n{old}\n\n{INDEPENDENT_NOTE}\n"
    corrected = original.replace(old, new)
    invalid = _edit(path="other.md", old=old, new=new, evidence=False)
    invalid.text = "I have a suggested improvement."
    invalid.finish_reason = "tool_calls"
    invalid.usage = TokenUsage(input=5, output=3)
    repair = _edit(old=old, new=new, evidence=False)

    def check_versions(manager, engine):
        manager.session_store.save(SessionRecord(
            session_id="readback", agent="cowork", model=engine.model, mode=engine.permissions.mode.value,
            workspace=str(tmp_path / "workspace"), messages=list(engine.messages),
        ))
        reply_ids = [row["_artifact_reply"]["id"] for row in engine.messages
                     if row["role"] == "tool" and row.get("_artifact_reply")]
        assert [manager.checked_reply_artifact("readback", PATH, reply_id)["bytes"]
                for reply_id in reply_ids] == [original.encode(), corrected.encode()]

    workspace, engine, final, events = _work_case(
        tmp_path, monkeypatch, [_write(original)], review_allowed=True,
        current_fact="The checksum is S31.", inspect_result=check_versions,
        review_turns=[invalid, repair, AssistantTurn(text="The latest file is saved.")],
    )
    assert (workspace / PATH).read_bytes() == corrected.encode()
    assert not (workspace / "other.md").exists()
    completed = [(event.data["name"], event.data["status"]) for event in events
                 if event.type is EventType.TOOL_FINISHED]
    assert completed == [("write_file", "ok"), ("read_file", "ok"), ("replace_in_file", "ok"), ("read_file", "ok")]
    checks = [row["_artifact_review_evidence"] for row in engine.messages if row.get("_artifact_review_evidence")]
    assert (checks[0]["checks"][0]["expected"], checks[0]["checks"][0]["observed"]) == (2, 3)
    assert checks[0]["checks"][0]["derived_from_saved_version"]
    assert checks[-1]["checks"][0]["verdict"] == "match"
    assert checks[0]["file_sha256"] != checks[-1]["file_sha256"]
    assert any(row.get("_artifact_review_accounting") is True and row["usage"]["input"] == 5
               for row in engine.messages if "usage" in row)
    assert all(row["role"] != "assistant" or row.get("content") or row.get("tool_calls")
               for messages, _ in engine.provider.requests for row in messages)
    assert len([event for event in events if event.type is EventType.ASSISTANT_MESSAGE and event.data.get("text")]) == 1
    assert "已按保存版本核实 1 项要求" in final
    assert len([row for row in engine.messages if row["role"] == "user"]) == 1


def test_unverified_report_cannot_edit_a_different_field_with_the_same_identifier(tmp_path, monkeypatch):
    old = "Current introduction\nIntake checksum S31"
    new = "Intake checksum S31\nCurrent introduction"
    original = f"# Technical record\n\n{old}\n\n{INDEPENDENT_NOTE}\n"
    action = _edit(old=old, new=new, evidence=False)
    action.finish_reason = "tool_calls"
    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, [_write(original)], review_allowed=True,
        current_fact="The checksum is S31.", review_turns=[action],
    )
    assert (workspace / PATH).read_bytes() == original.encode()
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == ["write_file", "read_file"]
    replies = [event.data["text"] for event in events if event.type is EventType.ASSISTANT_MESSAGE and event.data.get("text")]
    assert replies == [final] and "逐项判断核对待确认" in final


def test_review_reuses_readback_after_two_writes_and_counts_the_title(tmp_path, monkeypatch):
    first = "# Saved heading\n\nEarlier introduction\nChecksum S31\nKeep this independent note.\n"
    revised = first.replace("Earlier introduction", "Current introduction")
    old = "Current introduction\nChecksum S31"
    new = "Checksum S31\nCurrent introduction"
    corrected = revised.replace(old, new)
    false_match = {
        "kind":"order", "source":"judgment", "requirement":POSITION_REQUIREMENT,
        "boundary_id":"boundary:fixture-position", "applicability":CURRENT_REQUEST,
        "expected":"after", "observed":"after", "verdict":"match",
        "evidence":"Checksum S31", "other_evidence":"Current introduction",
    }
    verified = {**false_match, "kind":"line", "expected":2, "observed":2}
    workspace, engine, _, events = _work_case(
        tmp_path, monkeypatch, [_write(first), _read(), _write(revised), _read()],
        review_allowed=True, original_reply=PREMATURE_CLAIM,
        review_turns=[AssistantTurn(text=_report(false_match)), _edit(old=old, new=new, evidence=False),
                      AssistantTurn(text=_report(verified))],
    )
    assert (workspace / PATH).read_bytes() == corrected.encode()
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == [
        "write_file", "read_file", "write_file", "read_file", "replace_in_file", "read_file",
    ]
    assert len([message for message in engine.messages if message.get("_artifact_review_dispatch")]) == 1
    assert all(PREMATURE_CLAIM not in (event.data.get("text") or "") for event in events)
    compare = engine.provider.requests[5][0][-1]["content"]
    assert '"1":"# Saved heading","2":"Current introduction","3":"Checksum S31"' in compare
    assert "current materials to establish the facts" in compare
    assert "Mark a check as unconfirmed" in compare
    repair = engine.provider.requests[6][0][-1]["content"]
    assert '"expected": 2, "observed": 3' in repair
    finish = engine.provider.requests[7][0][-1]["content"]
    assert '"1":"# Saved heading","2":"Checksum S31","3":"Current introduction"' in finish
    checks = [message["_artifact_review_evidence"]["checks"][0] for message in engine.messages
              if "_artifact_review_evidence" in message]
    assert (checks[0]["requirement"], checks[0]["expected"], checks[0]["observed"], checks[0]["verdict"]) == (
        POSITION_REQUIREMENT, 2, 3, "conflict",
    )
    assert checks[-1]["observed"] == 2 and checks[-1]["verdict"] == "match"


@pytest.mark.parametrize(("path", "format_lines"), [("out.html", False), ("out.HTM", True)])
def test_html_review_distinguishes_saved_markup_from_visible_placement(tmp_path, monkeypatch, path, format_lines):
    # These variants differ only in whitespace between tags. The heading and paragraph
    # are the same elements in the same order, regardless of their source-line numbers.
    markup = "<main><h1>Meeting update</h1><p>The original start was 19:00.</p></main>"
    if format_lines:
        markup = markup.replace("><", ">\n  <")
    assert len(markup.splitlines()) == (4 if format_lines else 1)
    workspace, engine, _, _ = _work_case(
        tmp_path, monkeypatch, [_write(markup, path=path), _read(path)],
        review_allowed=True, review_turns=[AssistantTurn(text="页面显示效果待确认。")],
    )
    assert (workspace / path).read_text() == markup
    messages, _ = engine.provider.requests[-1]
    assert any(message["role"] == "tool" and message["content"] == markup for message in messages)
    evidence = messages[-1]["content"]
    assert "verified the saved HTML source" in evidence
    assert "rendered headings, paragraphs" in evidence
    assert "Leave visible placement unconfirmed" in evidence
    assert "Non-blank file lines, counting from 1" not in evidence
    assert "HTML source can establish markup structure and source element order" in _system_text(messages)


@pytest.mark.parametrize("stage", ["ordinary", "before-review", "during-review"])
def test_output_limit_describes_the_output_that_was_kept(tmp_path, monkeypatch, stage):
    partial = "Unfinished claim about the required position"
    limited = AssistantTurn(text=partial, finish_reason="length")
    during_review = stage == "during-review"
    workspace, engine, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE), _read()], selected=stage != "ordinary",
        review_allowed=True, original_reply=PREMATURE_CLAIM if during_review else limited,
        review_turns=[limited] if during_review else None,
    )
    assert (workspace / PATH).read_bytes() == REVIEW_FILE.encode()
    error = events[-1].data["error"]
    assert "output-token limit" in error
    assistant_text = [event.data.get("text") for event in events
                      if event.type in {EventType.ASSISTANT_DELTA, EventType.ASSISTANT_MESSAGE}]
    if stage == "ordinary":
        assert "Any partial output has been kept." in error
        assert final == partial and partial in assistant_text and engine.messages[-2]["content"] == partial
    else:
        assert "The saved deliverable remains available and its review is pending." in error
        assert "Any partial output has been kept" not in error
        assert "逐项判断核对待确认" in final
        assert all(partial not in (text or "") for text in assistant_text)
        assert all(
            partial not in (message.get("content") or "")
            for message in engine.messages
            if message["role"] == "assistant"
        )


def test_equivalent_paraphrase_review_keeps_the_original_bytes(tmp_path, monkeypatch):
    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True,
        review_turns=[AssistantTurn(text=_report(_order()))],
    )
    assert "已按保存版本核实 1 项要求" in final
    assert (workspace / PATH).read_bytes() == REVIEW_FILE.encode()
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == [
        "write_file", "read_file",
    ]


@pytest.mark.parametrize("case", [
    "already-read", "denied", "no-write", "unselected", "step-budget", "review-budget",
])
def test_proactive_review_uses_only_the_available_selected_turn(tmp_path, monkeypatch, case):
    actions = [] if case == "no-write" else [_write(REVIEW_FILE)]
    if case == "already-read":
        actions.append(_read())
    review_turns = {
        "already-read": [AssistantTurn(text=_report(_order()))],
        "review-budget": [_edit()],
    }.get(case)
    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, actions, review_allowed=True, deny_read=case == "denied",
        selected=case != "unselected",
        step_limit={"step-budget": 2, "review-budget": 3}.get(case), review_turns=review_turns,
        original_reply=FINAL if case in {"no-write", "unselected"} else PREMATURE_CLAIM,
    )
    tools = [event.data for event in events if event.type is EventType.TOOL_FINISHED]
    if case == "denied":
        assert tools[-1]["name"] == "read_file" and tools[-1]["status"] == "denied"
        assert "逐项判断核对待确认" in final
    if case == "step-budget":
        assert [tool["name"] for tool in tools] == ["write_file"]
        assert "待完整读回" in final
        assert "逐项判断核对待确认" in final
    if case == "review-budget":
        assert [tool["name"] for tool in tools] == ["write_file", "read_file"]
        assert "逐项判断核对待确认" in final
    if case == "already-read":
        assert [tool["name"] for tool in tools] == ["write_file", "read_file"]
        assert "已按保存版本核实 1 项要求" in final
    if case == "no-write":
        assert not tools and final == FINAL
    else:
        assert (workspace / PATH).read_bytes() == REVIEW_FILE.encode()
    if case == "unselected":
        assert [tool["name"] for tool in tools] == ["write_file"] and final == FINAL
    assert all(PREMATURE_CLAIM not in (event.data.get("text") or "") for event in events)


def test_extra_edits_stop_after_one_repair_and_post_edit_read(tmp_path, monkeypatch):
    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True,
        review_turns=[_edit(), _edit(old=GOOD_VALUE, new="Unwanted extra change")],
    )
    tools = [event.data for event in events if event.type is EventType.TOOL_FINISHED]
    assert [tool["name"] for tool in tools] == ["write_file", "read_file", "replace_in_file", "read_file"]
    assert "逐项判断核对待确认" in final
    assert (workspace / PATH).read_bytes() == REVIEW_FILE.replace(BAD_VALUE, GOOD_VALUE).encode()


def test_false_match_at_step_budget_keeps_the_conflict_without_requesting_an_extra_model(tmp_path, monkeypatch):
    false_match = {**_fact(), "verdict": "match"}
    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True, step_limit=3,
        review_turns=[AssistantTurn(text=_report(false_match))],
    )
    assert (workspace / PATH).read_bytes() == REVIEW_FILE.encode()
    assert "期望 17。实见 15。" in final and "逐项判断核对待确认" in final
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == [
        "write_file", "read_file",
    ]


@pytest.mark.parametrize("revision", [
    _edit(path="different.md"), _edit(path="out.md "), _edit(evidence=False),
    _edit(old="Absent from file"), _edit(old=REVIEW_FILE, new="Entirely rewritten"),
])
def test_review_cannot_edit_another_target_or_without_matching_evidence(tmp_path, monkeypatch, revision):
    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True, review_turns=[revision],
    )
    assert "逐项判断核对待确认" in final
    assert not (workspace / "different.md").exists()
    assert (workspace / PATH).read_bytes() == REVIEW_FILE.encode()
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == [
        "write_file", "read_file",
    ]


def test_review_cannot_replace_all_non_whitespace_content(tmp_path, monkeypatch):
    revision = _edit(old=REVIEW_FILE.strip(), new="Entirely rewritten")
    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True, review_turns=[revision],
    )
    assert "逐项判断核对待确认" in final
    assert (workspace / PATH).read_bytes() == REVIEW_FILE.encode()
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == [
        "write_file", "read_file",
    ]


def test_review_without_a_primary_workspace_keeps_the_saved_draft(tmp_path, monkeypatch):
    def leave_read_grant(engine):
        permissions = engine.permissions
        permissions.roots[:] = [{"path": permissions.workspace_root, "writable": False}]
        permissions.workspace_root = None

    workspace, engine, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True, before_reply=leave_read_grant,
    )
    assert engine.permissions.resolved_roots() == [(workspace, False)]
    assert "待完整读回" in final
    assert (workspace / PATH).read_bytes() == REVIEW_FILE.encode()
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == ["write_file"]


@pytest.mark.parametrize("propose_edit", [True, False])
def test_review_preserves_a_user_edit_made_after_the_read(tmp_path, monkeypatch, propose_edit):
    manual_edit = REVIEW_FILE.replace(INDEPENDENT_NOTE, "Independent change from user.")
    stale_claim = "The original file contains every required passage."
    proposed_reply = _edit() if propose_edit else AssistantTurn(text=stale_claim)

    def external_edit(engine):
        (engine.permissions.workspace_root / PATH).write_bytes(manual_edit.encode())

    workspace, _, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True, review_turns=[proposed_reply],
        after_read=external_edit,
    )
    assert (workspace / PATH).read_bytes() == manual_edit.encode()
    assert "逐项判断核对待确认" in final
    assert all(stale_claim not in (event.data.get("text") or "") for event in events)
    assert propose_edit == any(
        event.data["name"] == "replace_in_file" and event.data["status"] == "refused"
        for event in events if event.type is EventType.TOOL_FINISHED
    )


def test_review_uses_existing_clarification_and_does_not_choose_for_the_user(tmp_path, monkeypatch):
    answers = []

    async def ask(args, call_id):
        answers.append((args["question"], call_id))
        return {"answer": "保留现有顺序"}

    question = "两个顺序都符合材料。你偏向哪一个？"
    clarification = AssistantTurn(tool_calls=[ToolCall(id="review-question", name="ask_user",
                                                       arguments={"question": question})])
    workspace, engine, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True, question_asker=ask,
        review_turns=[clarification, AssistantTurn(text="按确认的取舍，保留现有顺序。")],
    )
    assert answers == [(question, "review-question")]
    assert "逐项判断核对待确认" in final
    assert (workspace / PATH).read_bytes() == REVIEW_FILE.encode()
    followup, tools = engine.provider.requests[-1]
    assert tools is None
    assert any("保留现有顺序" in message["content"] for message in followup if message["role"] == "tool")
    assert [event.data["name"] for event in events if event.type is EventType.TOOL_FINISHED] == [
        "write_file", "read_file", "ask_user",
    ]


@pytest.mark.parametrize("outcome", ["repair", "clarification", "discarded"])
def test_review_tool_reasoning_survives_only_an_accepted_provider_call(tmp_path, monkeypatch, outcome):
    wire_reasoning = "  private adapter replay\n "

    async def ask(_args, _call_id):
        return {"answer": "Keep the current ordering."}

    if outcome == "clarification":
        action = AssistantTurn(tool_calls=[
            ToolCall(id="review-question", name="ask_user", arguments={"question": "Which ordering do you prefer?"}),
        ])
        finish = AssistantTurn(text=_report(_order()))
    else:
        action = _edit(path="unrelated.md" if outcome == "discarded" else PATH)
        finish = AssistantTurn(text=_report(_fact(GOOD_VALUE, "17")))
    action.reasoning = wire_reasoning
    review_turns = [action] if outcome == "discarded" else [action, finish]
    _, engine, final, events = _work_case(
        tmp_path, monkeypatch, [_write(REVIEW_FILE)], review_allowed=True, review_turns=review_turns,
        question_asker=ask, compatible_wire=True,
    )
    assert all(
        "private adapter replay" not in ((event.data.get("text") or "") + (event.data.get("reasoning") or ""))
        for event in events
    )
    stored_actions = [
        message for message in engine.messages
        if (message.get("_deepseek") or {}).get("reasoning_content") == wire_reasoning
    ]
    if outcome == "discarded":
        assert not stored_actions and "逐项判断核对待确认" in final
        return
    [stored] = stored_actions
    identifier = stored["tool_calls"][0]["id"]
    assert not stored.get("reasoning")
    assert '"checks"' not in stored["content"]
    wire = engine.provider.peer.calls[-1]["messages"]
    [assistant] = [item for item in wire if any(
        tool["id"] == identifier for tool in item.get("tool_calls", [])
    )]
    assert assistant["reasoning_content"] == wire_reasoning and "_deepseek" not in assistant
    assert any(row["role"] == "tool" and row["tool_call_id"] == identifier for row in wire)
