"""The current user request survives an outbound cut inside its tool loop."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from coworker.compaction import (
    CompactionState,
    apply_to_outbound,
    build_state,
    compacted_block,
    trim_state,
)


class SummaryProvider:
    def complete(self, **kwargs):
        return SimpleNamespace(text="Earlier work was summarized.")


def history(content):
    latest = {
        "role": "user", "content": content, "ts": 12.5,
        "source": {"kind": "local"},
        "_display": {"kind": "user_attachments", "text": "original prompt"},
    }
    messages = [
        {"role": "system", "content": "Current instructions"},
        {"role": "user", "content": "An earlier request"},
        {"role": "assistant", "content": "Earlier answer"},
        latest,
    ]
    for index, result in enumerate(("large result " * 4000, "small result")):
        call_id = f"read-{index}"
        messages.extend([
            {"role": "assistant", "content": None, "tool_calls": [{
                "id": call_id, "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": call_id, "content": result},
        ])
    messages.append({"role": "assistant", "content": "Continue working"})
    return messages, latest


LONG_REQUEST = "material " * 300 + "\nLATEST: keep version one; do not publish."
PARTS = [
    {"type": "text", "text": LONG_REQUEST},
    {"type": "image_url", "image_url": {"url": "data:image/png;base64,aW1n"}},
    {"type": "file", "file": {
        "filename": "material.pdf", "file_data": "data:application/pdf;base64,cGRm",
    }},
]


@pytest.mark.parametrize("content", [LONG_REQUEST, PARTS], ids=["text", "parts"])
@pytest.mark.parametrize("mode", ["summary", "trim", "old_checkpoint"])
def test_latest_user_is_verbatim_between_block_and_legal_tail(content, mode):
    messages, latest = history(deepcopy(content))
    original = deepcopy(messages)
    if mode == "summary":
        state = build_state(messages, provider=SummaryProvider(), model="offline", keep_tokens=200)
    elif mode == "trim":
        state = trim_state(messages, fraction=0.6)
    else:
        state = CompactionState.from_dict({
            "boundary_index": 6, "summary_text": "Old summary without the request tail",
            "working_state": "", "user_messages": ["clipped original request"],
        })
    assert state is not None and state.boundary_index > 3
    assert messages[state.boundary_index]["role"] == "assistant"
    saved_state = deepcopy(state.as_dict())

    outbound = apply_to_outbound(messages, state)

    assert outbound[0] is messages[0]
    # Complete canonical records recover facts even when the old saved block is empty.
    # Compare equal projections with equal context; all verbatim-user assertions stay.
    assert outbound[1] == {"role": "user", "content": compacted_block(
        state, canonical_prefix=messages[:state.boundary_index])}
    assert outbound[2] is latest
    assert outbound[2]["content"] == content
    assert outbound[3:] == messages[state.boundary_index:]
    assert sum(message is latest for message in outbound) == 1
    assert messages == original
    assert state.as_dict() == saved_state
    assert apply_to_outbound(messages, state) == outbound
    if mode == "old_checkpoint":
        assert '"call_id": "read-0"' in outbound[1]["content"]
        assert '"execution": "unknown"' in outbound[1]["content"]
    # The retained assistant's calls still immediately precede their tool result.
    assert outbound[3]["tool_calls"][0]["id"] == outbound[4]["tool_call_id"]


@pytest.mark.parametrize("boundary", [3, 2])
def test_latest_user_already_in_tail_is_not_duplicated(boundary):
    messages, latest = history(LONG_REQUEST)
    state = CompactionState(boundary, "summary", "")
    outbound = apply_to_outbound(messages, state)
    assert outbound[2:] == messages[boundary:]
    assert sum(message is latest for message in outbound) == 1


def test_newer_user_replaces_the_verbatim_anchor_without_reviving_older_requests():
    messages, old_latest = history(LONG_REQUEST)
    newest = {"role": "user", "content": "A new task"}
    messages.append(newest)
    state = CompactionState(6, "summary", "")
    outbound = apply_to_outbound(messages, state)
    assert outbound[2:] == messages[6:]
    assert outbound[-1] is newest
    assert not any(message is old_latest for message in outbound)


@pytest.mark.parametrize("boundary", [None, -1, 0, 9, 100])
def test_missing_or_invalid_state_keeps_existing_noop(boundary):
    messages, _ = history(LONG_REQUEST)
    state = None if boundary is None else CompactionState(boundary, "summary", "")
    assert apply_to_outbound(messages, state) is messages


def test_no_user_does_not_invent_a_verbatim_request():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "assistant", "content": "old"},
        {"role": "assistant", "content": "recent"},
    ]
    state = CompactionState(2, "summary", "")
    assert apply_to_outbound(messages, state) == [
        messages[0], {"role": "user", "content": compacted_block(state)}, messages[2],
    ]


def test_latest_user_at_index_zero_survives_without_a_system_message():
    latest = {"role": "user", "content": LONG_REQUEST}
    messages = [latest, {"role": "assistant", "content": "recent"}]
    state = CompactionState(1, "summary", "")
    assert apply_to_outbound(messages, state) == [
        {"role": "user", "content": compacted_block(state)}, latest, messages[1],
    ]
