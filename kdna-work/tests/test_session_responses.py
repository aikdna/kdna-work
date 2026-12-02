"""Latest response identity uses canonical prose, independently of context compaction."""
from __future__ import annotations

from copy import deepcopy

import pytest

from coworker.compaction import CompactionState, apply_to_outbound
from coworker.session_responses import session_response


@pytest.mark.parametrize("messages", [
    [],
    [{"role": "user", "content": "请生成报告"}],
    [{"role": "tool", "content": "done"}],
    [{"role": "notice", "content": "compacted", "text": "Context compacted"}],
    [{"role": "assistant", "content": "", "reasoning": "still thinking"}],
    [{"role": "assistant", "content": " \n\t"}],
    [{"role": "assistant", "tool_calls": [{"id": "call-1"}]}],
    [{"role": "assistant", "content": [{"type": "text", "text": "not canonical prose"}]}],
])
def test_no_assistant_prose_has_no_response_identity(messages):
    assert session_response(messages) == {"response_revision": None, "latest_response": None}


def test_user_tools_notices_and_assistant_metadata_do_not_change_response():
    original = [
        {"role": "user", "content": "first request"},
        {"role": "assistant", "content": "报告已完成。", "ts": 123.5,
         "reasoning": "first reasoning", "usage": {"output_tokens": 10}},
    ]
    expected = session_response(original)
    changed = deepcopy(original)
    changed[0]["content"] = "corrected request metadata"
    changed[1].update(reasoning="different reasoning", usage={"output_tokens": 99},
                      _model_source={"model": "other"}, _display={"note": "updated"})
    changed.extend([
        {"role": "user", "content": "next request", "ts": 200},
        {"role": "assistant", "tool_calls": [{"id": "call-1"}]},
        {"role": "tool", "tool_call_id": "call-1", "content": "new result"},
        {"role": "notice", "kind": "compacted", "text": "Context compacted"},
        {"role": "assistant", "content": "", "reasoning": "new thinking"},
    ])
    before = deepcopy(changed)
    assert session_response(changed) == expected
    assert changed == before  # Identity projection must not alter the canonical records.


def test_repeated_identical_legacy_responses_without_timestamps_have_distinct_identity():
    messages = [{"role": "assistant", "content": "好的。"}]
    first = session_response(messages)
    messages.extend([
        {"role": "user", "content": "再确认一次"},
        {"role": "assistant", "content": "好的。"},
    ])
    second = session_response(messages)
    assert first["latest_response"] == second["latest_response"] == {"text": "好的。", "ts": None}
    assert first["response_revision"] != second["response_revision"]
    assert session_response(deepcopy(messages)) == second


def test_assistant_body_with_tool_calls_is_a_real_response():
    messages = [{"role": "assistant", "content": "正在整理材料。", "ts": 12,
                 "tool_calls": [{"id": "write", "function": {"name": "write_file"}}]}]
    result = session_response(messages)
    assert result["response_revision"] is not None
    assert result["latest_response"] == {"text": "正在整理材料。", "ts": 12}


@pytest.mark.parametrize("change", [{"content": "更正后的回复。"}, {"ts": 124}])
def test_latest_text_or_timestamp_change_changes_revision(change):
    messages = [{"role": "assistant", "content": "原回复。", "ts": 123}]
    before = session_response(messages)
    messages[0].update(change)
    after = session_response(messages)
    assert after["response_revision"] != before["response_revision"]
    assert after["latest_response"] == {"text": messages[0]["content"], "ts": messages[0]["ts"]}


def test_editing_older_response_text_does_not_change_latest_revision():
    messages = [
        {"role": "assistant", "content": "older response", "ts": 10},
        {"role": "user", "content": "next request"},
        {"role": "assistant", "content": "latest response", "ts": 20},
    ]
    before = session_response(messages)
    messages[0].update(content="corrected older response", ts=11)
    assert session_response(messages) == before


@pytest.mark.parametrize("trimmed", [False, True])
def test_real_compaction_view_preserves_canonical_response_identity(trimmed):
    canonical = [
        {"role": "system", "content": "system rules"},
        {"role": "user", "content": "earlier request"},
        {"role": "assistant", "content": "earlier response", "ts": 10},
        {"role": "user", "content": "current request"},
        {"role": "assistant", "content": "最新回复。", "ts": 20},
    ]
    original = deepcopy(canonical)
    expected = session_response(canonical)
    state = CompactionState(boundary_index=3, summary_text="" if trimmed else "Earlier summary",
                            working_state="", user_messages=["earlier request"], trimmed=trimmed)
    checkpoint = deepcopy(state.as_dict())

    outbound = apply_to_outbound(canonical, state)

    assert len(outbound) < len(canonical)
    assert "<compacted-history>" in outbound[1]["content"]
    assert canonical == original
    assert state.as_dict() == checkpoint
    assert session_response(canonical) == expected
    # The provider view loses older assistant ordinals; it is deliberately not the
    # source of response identity even though it retains the same latest prose.
    assert session_response(outbound)["latest_response"] == expected["latest_response"]
    assert session_response(outbound)["response_revision"] != expected["response_revision"]
    canonical.append({"role": "notice", "kind": "compacted", "text": "Context compacted"})
    assert session_response(canonical) == expected
