"""Lightweight clearing must not erase evidence inside the active user request."""
from copy import deepcopy

from coworker.compaction import CompactionState, strip_consumed_tool_results
from coworker.engine import ephemeral_context_message, is_ephemeral_context
from test_compaction import assistant, tool_turn, user
from test_prompt_cache_layout import ScriptedProvider, _drive, _engine


def test_validation_then_goal_read_keeps_prior_execution_receipt():
    messages = [user("Implement and verify the requested program"),
                *tool_turn("write_file", {"path": "core.py"}, {"ok": True}),
                *tool_turn("run_shell", {"command": "pytest"}, {"exit_code": 0}),
                *tool_turn("get_goal", {}, {"status": "active"})]
    before = deepcopy(messages)
    assert strip_consumed_tool_results(messages) == messages
    assert messages == before


def test_plain_assistant_progress_is_not_a_new_user_boundary():
    messages = [user("do the whole task"), *tool_turn("run_shell", {}, {"exit_code": 0}),
                assistant("The test passed; next I will inspect the deliverable.")]
    assert strip_consumed_tool_results(messages) == messages


def test_unknown_user_boundary_retains_tool_evidence():
    messages = [{"role": "system", "content": "restored instructions"},
                *tool_turn("read_file", {}, {"content": "saved evidence"}), assistant("continuing")]
    assert strip_consumed_tool_results(messages) == messages
    assert strip_consumed_tool_results(messages[:1]) == messages[:1]


def test_ephemeral_tail_does_not_clear_active_evidence():
    messages = [user("verify"), *tool_turn("run_shell", {}, {"exit_code": 0}),
                assistant("working"), ephemeral_context_message("new clock")]
    assert strip_consumed_tool_results(messages) == messages


def test_pending_tool_batch_is_preserved_across_new_user_message():
    pending = assistant(tool_calls=[("read_file", {"path": "pending"})])
    messages = [user("old"), *tool_turn("run_shell", {}, {"exit_code": 0}),
                pending, user("additional request")]
    out = strip_consumed_tool_results(messages)
    assert pending in out and out[-1] == messages[-1]
    assert not any(m.get("role") == "tool" for m in out)


def test_real_engine_keeps_all_steps_by_default_and_old_turns_still_clear(tmp_path):
    provider = ScriptedProvider(rounds=3)
    engine = _engine(tmp_path, provider)
    engine.compaction_settings = lambda: {"enabled": False}  # default strip=True
    provider.rounds_left = 3
    _drive(engine, "finish and verify this task")
    assert [len([m for m in call if m["role"] == "tool"]) for call in provider.calls] == [0, 1, 2, 3]
    assert len([m for m in engine.messages if m["role"] == "tool"]) == 3
    assert not any(is_ephemeral_context(m) for m in engine.messages)
    _drive(engine, "a new request")
    assert not any(m["role"] == "tool" for m in provider.calls[-1])


def test_active_turn_anchor_preserves_evidence_before_steering(tmp_path):
    provider = ScriptedProvider(rounds=3)
    engine = _engine(tmp_path, provider)
    engine.compaction_settings = lambda: {"enabled": False}
    complete = provider.complete

    def steer(**kwargs):
        if len(provider.calls) == 1:
            engine.queue_steering("also check the result")
        return complete(**kwargs)

    provider.complete = steer
    provider.rounds_left = 3
    _drive(engine, "finish the task")
    assert sum(m["role"] == "user" for m in engine.messages) == 2
    assert len([m for m in provider.calls[-1] if m["role"] == "tool"]) == 3


def test_threshold_compaction_still_summarizes_active_turn_head(tmp_path):
    engine = _engine(tmp_path, ScriptedProvider(rounds=0))
    engine.compaction_settings = lambda: {"enabled": False}
    start = user("implement the complete program")
    engine.messages = [start,
                       *tool_turn("write_file", {}, {"content": "large old payload"}),
                       user("also verify"),
                       *tool_turn("run_shell", {}, {"exit_code": 0}),
                       *tool_turn("get_goal", {}, {"status": "active"})]
    engine._tool_evidence_user = start
    before = deepcopy(engine.messages)
    engine.compaction_state = CompactionState(
        boundary_index=4, summary_text="Saved the source file; verification remains.",
        working_state="write_file succeeded", user_messages=[start["content"]])
    out = engine._outbound_messages()
    assert "large old payload" not in str(out)
    assert "Saved the source file" in str(out)
    assert [m["tool_call_id"] for m in out if m["role"] == "tool"] == [
        m["tool_call_id"] for m in engine.messages[4:] if m["role"] == "tool"]
    assert engine.messages == before
