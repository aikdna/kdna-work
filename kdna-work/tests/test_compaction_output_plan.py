"""Provider-boundary controls for a bounded summary output plan.

Authored externally, NOT_RUN. Imports use APIs already present in b6f5c01b.
The three plan cases expect behavior RED after a real fake-provider call on
that baseline, not collection failure. Other controls may pass the baseline.
These establish wiring and mechanical carry, not model summary faithfulness.
"""

from copy import deepcopy
import json

import pytest

from coworker import compaction
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient


class CaptureSummary(ProviderClient):
    def __init__(self):
        self.calls = []
        self.message_objects = []

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        self.message_objects.append(messages)
        self.calls.append({"model": model, "messages": deepcopy(messages),
                           "tools": tools, "settings": deepcopy(settings)})
        return AssistantTurn(text="MOCK_ONLY: no semantic verdict.", finish_reason="stop")


def user(text):
    return {"role": "user", "content": text}


def assistant(text="ack"):
    return {"role": "assistant", "content": text}


@pytest.mark.parametrize("requested,allowance,target", [
    pytest.param(None, 3000, 2000, id="public-default-3000"),
    pytest.param(6000, 6000, 4000, id="expanded-6000"),
    pytest.param(4500, 4500, 3000, id="nondefault-4500"),
])
def test_provider_receives_this_calls_output_plan(requested, allowance, target):
    provider = CaptureSummary()
    canonical = [user("Keep the current permission boundary."), assistant()]
    before = deepcopy(canonical)
    settings = {} if requested is None else {"max_tokens": requested}
    result = compaction.summarize_span(provider, "offline-summary", canonical, **settings)

    assert len(provider.calls) == 1  # baseline reaches this real fake-provider boundary
    call = provider.calls[0]
    assert result == "MOCK_ONLY: no semantic verdict."
    assert call["model"] == "offline-summary" and call["tools"] is None
    assert call["settings"] == {"max_tokens": allowance}
    assert call["messages"][0] == {"role": "system", "content": compaction.SUMMARY_SYSTEM_PROMPT}
    expected = (
        f"[Synthesis output budget]\nConfigured output allowance: {allowance} tokens. "
        f"Aim for at most {target} output tokens, leaving room to complete all eight sections.\n\n"
        "[Conversation material]\n"
    )
    assert call["messages"][1]["content"].startswith(expected)
    assert call["messages"][1]["content"][len(expected):] == (
        "[user] Keep the current permission boundary.\n[assistant] ack"
    )
    assert canonical == before


@pytest.mark.parametrize("allowance", [3000, 6000])
def test_actual_messages_are_estimated_then_dispatched_at_exact_window(monkeypatch, allowance):
    provider = CaptureSummary()
    span = [user("Continue using existing permissions."), assistant()]
    prior = "OLDER_UNIQUE_CONSTRAINT: do not send without approval."
    before = deepcopy(span)
    # First capture an actually prepared provider request with this allowance.
    compaction._summarize_span(provider, "offline-summary", span,
                              prior_summary=prior, max_tokens=allowance)
    first_messages = provider.calls[0]["messages"]
    real_estimate = compaction.estimate_tokens
    exact_window = real_estimate(first_messages) + allowance
    estimated_objects = []

    def observe_estimate(messages):
        estimated_objects.append(messages)
        return real_estimate(messages)

    monkeypatch.setattr(compaction, "estimate_tokens", observe_estimate)
    text, reason = compaction._summarize_span(
        provider, "offline-summary", span, prior_summary=prior,
        max_tokens=allowance, context_window=exact_window,
    )
    assert text == "MOCK_ONLY: no semantic verdict." and reason == "stop"
    assert len(provider.calls) == 2 and len(estimated_objects) == 1
    assert estimated_objects[0] is provider.message_objects[1]
    assert provider.calls[1]["messages"] == first_messages
    assert provider.calls[1]["settings"] == {"max_tokens": allowance}
    assert real_estimate(provider.calls[1]["messages"]) + allowance == exact_window

    with pytest.raises(compaction.SummaryFailure) as rejected:
        compaction._summarize_span(
            provider, "offline-summary", span, prior_summary=prior,
            max_tokens=allowance, context_window=exact_window - 1,
        )
    assert rejected.value.code == "summary_context_limit"
    assert len(provider.calls) == 2  # one token less rejects before a third dispatch
    assert len(estimated_objects) == 2 and estimated_objects[1] == first_messages
    assert span == before


def test_prior_constraints_same_batch_facts_and_bounded_users_still_carry():
    provider = CaptureSummary()
    old_users = ["OLDER_UNIQUE_CONSTRAINT: never send without owner approval."] + [
        f"Historical distinct request {i:02d}." for i in range(1, 40)
    ]
    prefix = [message for text in old_users for message in (user(text), assistant())]
    prior = compaction.CompactionState(
        boundary_index=len(prefix),
        summary_text="OLDER_UNIQUE_CONSTRAINT: never send without owner approval.",
        working_state="", user_messages=list(old_users), user_messages_dropped=7,
        summary_finish_reason="stop",
    )
    generator, selfcheck = "process/generator.py", "process/selfcheck.py"

    def proposal(call_id, path):
        return {"id": call_id, "type": "function", "function": {
            "name": "write_file", "arguments": json.dumps({"path": path, "content": "x"}),
        }}

    def receipt(call_id, status, content=None):
        return {"role": "tool", "tool_call_id": call_id, "content": content,
                "_display": {"tool_status": status, "private_note": "PRIVATE_METADATA"}}

    long_user = "Distinct corrected requirement: " + "x" * 700
    new_users = ["Resume after checking saved effects.", long_user, "Keep all earlier files."]
    span = [
        user(new_users[0]),
        {"role": "assistant", "content": None, "tool_calls": [
            proposal("old-generator-denied", generator),
            proposal("old-selfcheck-interrupted", selfcheck),
        ]},
        receipt("old-generator-denied", "denied", "permission denied"),
        receipt("old-selfcheck-interrupted", "interrupted"),
        user(new_users[1]),
        {"role": "assistant", "content": None, "tool_calls": [
            proposal("fresh-generator-completed", generator),
        ]},
        receipt("fresh-generator-completed", "ok", "write completed"),
        user(new_users[2]), assistant(),
    ]
    tail = [user("ACTIVE_USER: continue within current permissions."), assistant()]
    canonical = prefix + span + tail
    before, prior_before = deepcopy(canonical), deepcopy(prior.as_dict())
    state = compaction.build_state(
        canonical, provider=provider, model="offline-summary", prior=prior,
        keep_tokens=compaction.estimate_tokens(tail), max_tokens=6000,
    )
    assert state is not None and state.boundary_index == len(prefix) + len(span)
    assert len(provider.calls) == 1 and provider.calls[0]["settings"] == {"max_tokens": 6000}
    body = provider.calls[0]["messages"][1]["content"]
    assert prior.summary_text in body and long_user in body
    assert "PRIVATE_METADATA" not in body
    assert all(identity in body for identity in (
        "old-generator-denied", "old-selfcheck-interrupted", "fresh-generator-completed",
    ))

    expected_new_users = [new_users[0], long_user[:599] + "…", new_users[2]]
    assert state.user_messages == old_users[3:] + expected_new_users
    assert state.user_messages_dropped == 10 and len(state.user_messages) == 40
    assert not any("OLDER_UNIQUE_CONSTRAINT" in text for text in state.user_messages)
    data = compaction.parse_working_state(state.working_state)
    facts = {fact["call_id"]: fact for row in data["executions"]
             for fact in [json.loads(row)]}
    assert set(facts) == {
        "old-generator-denied", "old-selfcheck-interrupted", "fresh-generator-completed",
    }
    old, check, fresh = (facts[key] for key in (
        "old-generator-denied", "old-selfcheck-interrupted", "fresh-generator-completed",
    ))
    assert old["batch_index"] == check["batch_index"] < fresh["batch_index"]
    assert old["host_status"] == "denied" and old["execution"] == "unknown"
    assert check["host_status"] == "interrupted" and check["execution"] == "unknown"
    assert fresh["host_status"] == "ok" and fresh["execution"] == "host_completed"
    assert generator in data["files"] and generator in data["unconfirmed"]
    assert selfcheck in data["unconfirmed"]
    assert compaction.apply_to_outbound(canonical, state)[-len(tail):] == tail
    assert canonical == before and prior.as_dict() == prior_before
