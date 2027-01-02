"""Categories 2, 3, and 4 benchmark cases: Compaction, Spill/Slice, and Doom-Loop Braking."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any

from coworker import compaction as _compaction
from coworker.context_prune import prune_outbound
from coworker.events import EventType
from coworker.harness import DefaultPromptCacheAuditor
from coworker.providers.base import AssistantTurn, TokenUsage, ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.builtin_files import files as builtin_file_tools
from coworker.tools.spill import maybe_spill, read_spilled, spill_tools

from .fixtures import (
    ScriptedProvider,
    build_eval_engine,
    run_turn_sync,
    sample_kdna_active_meta,
)
from .schema import CaseResult, EvalMode, SubCheck, score_checks


# --------------------------------------------------------------------------- #
# Category 2: Long-conversation context compaction without amnesia
# --------------------------------------------------------------------------- #


def case_compact_01_20turn_no_amnesia(mode: EvalMode = "mock") -> CaseResult:
    """Verify 20+ turn compaction preserves original goal, modified files, open questions, and .kdna constraints."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-compact01-") as td:
        ws = Path(td)
        (ws / "auth.py").write_text("TOKEN_TTL = 3600\n", encoding="utf-8")

        original_goal_token = "GOAL_MIGRATE_OAUTH_PKCE_2027"
        open_question_token = "OPEN_Q_ROTATE_SIGNING_KEY_SCHEDULE"
        kdna_constraint_token = "engineering.release-safety"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": "You are a helpful coding coworker."},
            {"role": "user", "content": f"Primary goal: {original_goal_token}. Keep rollback safe."},
            {
                "role": "assistant",
                "content": "Starting OAuth PKCE migration.",
                "tool_calls": [
                    {
                        "id": "call_edit_auth",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps({"path": "auth.py", "content": "TOKEN_TTL = 900\n"}),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_edit_auth",
                "content": json.dumps({"path": "auth.py", "bytes": 16}),
                "_display": {"tool_status": "ok"},
            },
            {
                "role": "assistant",
                "content": (
                    f"Updated auth.py. Open question still unresolved: {open_question_token} — "
                    "should signing keys rotate every 24h or 7d?"
                ),
            },
        ]
        # Add 55 follow-up turns so compacted span exceeds _USER_MESSAGES_MAX (40)
        for turn_no in range(2, 57):
            messages.append({"role": "user", "content": f"Follow-up status check turn #{turn_no}."})
            messages.append({"role": "assistant", "content": f"Acknowledged status check #{turn_no}."})

        provider = ScriptedProvider()
        engine = build_eval_engine(provider=provider, workspace=ws, messages=messages)
        engine.kdna_active = sample_kdna_active_meta()

        # Compact twice via trim_state so the boundary advances past 45+ user messages
        state = _compaction.trim_state(messages, fraction=0.55)
        if state is not None:
            state = _compaction.trim_state(messages, prior=state, fraction=0.65)
        engine.compaction_state = state
        outbound = engine._outbound_messages()
        compacted_text = "\n".join(str(m.get("content") or "") for m in outbound)

        shrank = state is not None and len(outbound) < len(messages)
        has_goal = original_goal_token in compacted_text
        has_modified_file = "auth.py" in compacted_text
        has_open_q = open_question_token in compacted_text
        has_kdna = kdna_constraint_token in compacted_text and "J-01" in compacted_text

        checks.append(
            SubCheck(
                name="outbound_history_compacted",
                passed=shrank,
                weight=0.20,
                detail=f"{len(messages)} -> {len(outbound)} messages",
            )
        )
        checks.append(
            SubCheck(
                name="original_goal_retained_past_40_turns",
                passed=has_goal,
                weight=0.25,
                detail="ok" if has_goal else "original Turn-1 goal dropped after >40 user messages",
            )
        )
        checks.append(
            SubCheck(
                name="modified_file_list_retained",
                passed=has_modified_file,
                weight=0.20,
                detail="ok" if has_modified_file else "modified file auth.py missing from compacted view",
            )
        )
        checks.append(
            SubCheck(
                name="unresolved_open_question_retained",
                passed=has_open_q,
                weight=0.20,
                detail="ok" if has_open_q else "unresolved open question lost during compaction",
            )
        )
        checks.append(
            SubCheck(
                name="mounted_kdna_constraints_retained",
                passed=has_kdna,
                weight=0.15,
                detail="ok" if has_kdna else "mounted .kdna asset/judgment IDs absent from compacted view",
            )
        )

    return score_checks(
        case_id="compact_01_20turn_no_amnesia",
        category="long_context_compaction",
        title="Long-conversation compaction without losing goal, files, open questions, or .kdna constraints",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_compact_02_prune_and_cache_stability(mode: EvalMode = "mock") -> CaseResult:
    """Verify protected KDNA/skill tool preservation across pruning/stripping and cache-prefix audit."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []

    kdna_payload = "ACTIVE_JUDGMENT_CLAUSE: Never deploy schema changes without rollback script."
    shell_blob = "verbose log line\n" * 4000
    history: list[dict[str, Any]] = [
        {"role": "system", "content": "Static host instructions."},
        {"role": "user", "content": "Load judgment rules and run checks."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "t_kdna", "type": "function", "function": {"name": "kdna_read", "arguments": "{}"}},
                {"id": "t_shell", "type": "function", "function": {"name": "run_shell", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "t_kdna", "content": kdna_payload},
        {"role": "tool", "tool_call_id": "t_shell", "content": shell_blob},
        {"role": "assistant", "content": "Checked logs."},
        {"role": "user", "content": "Now prepare the final release checklist."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "t_recent", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "t_recent", "content": "recent payload " * 3000},
    ]

    # (a) context_prune.prune_outbound prunes verbose shell output while protecting kdna_read
    pruned_msgs, stats = prune_outbound(history, context_tokens=60_000)
    kdna_kept_prune = any(
        m.get("tool_call_id") == "t_kdna" and kdna_payload in str(m.get("content") or "")
        for m in pruned_msgs
    )
    shell_pruned = any(
        m.get("tool_call_id") == "t_shell" and "[old tool output pruned" in str(m.get("content") or "")
        for m in pruned_msgs
    )
    checks.append(
        SubCheck(
            name="context_prune_protects_kdna_and_prunes_stale_shell",
            passed=kdna_kept_prune and shell_pruned and stats.get("pruned", 0) >= 1,
            weight=0.35,
            detail="ok" if (kdna_kept_prune and shell_pruned) else f"stats={stats}",
        )
    )

    # (b) strip_consumed_tool_results should also preserve protected kdna_read from prior turns
    stripped = _compaction.strip_consumed_tool_results(history)
    kdna_kept_strip = any(
        m.get("tool_call_id") == "t_kdna" and kdna_payload in str(m.get("content") or "")
        for m in stripped
    )
    checks.append(
        SubCheck(
            name="strip_consumed_preserves_kdna_read",
            passed=kdna_kept_strip,
            weight=0.35,
            detail=(
                "ok"
                if kdna_kept_strip
                else "strip_consumed_tool_results dropped prior-turn kdna_read payload"
            ),
        )
    )

    # (c) PromptCacheAuditor verifies prefix stability across turns and flags drift
    auditor = DefaultPromptCacheAuditor()
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]
    r1 = auditor.audit_request(
        model="mock:eval",
        tools=tools,
        messages=[{"role": "system", "content": "Stable host prompt"}, {"role": "user", "content": "Hi"}],
        stable_prefix=True,
    )
    r2 = auditor.audit_request(
        model="mock:eval",
        tools=tools,
        messages=[
            {"role": "system", "content": "Stable host prompt"},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": "Next"},
        ],
        stable_prefix=True,
    )
    r3 = auditor.audit_request(
        model="mock:eval",
        tools=tools,
        messages=[{"role": "system", "content": "Drifted host prompt!"}, {"role": "user", "content": "Next"}],
        stable_prefix=True,
    )
    audit_ok = r1.stable and r2.stable and r1.prefix_sha256 == r2.prefix_sha256 and (not r3.stable) and bool(r3.drift_reason)
    checks.append(
        SubCheck(
            name="prompt_cache_auditor_detects_stability_and_drift",
            passed=audit_ok,
            weight=0.30,
            detail="ok" if audit_ok else f"r1={r1.stable}, r2={r2.stable}, r3={r3.stable} ({r3.drift_reason})",
        )
    )

    return score_checks(
        case_id="compact_02_prune_and_cache_stability",
        category="long_context_compaction",
        title="Protected KDNA preservation during pruning/stripping and prompt-cache prefix audit",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


# --------------------------------------------------------------------------- #
# Category 3: Oversized tool output spill-to-disk & on-demand slice retrieval
# --------------------------------------------------------------------------- #


def case_spill_01_offload_and_bounds(mode: EvalMode = "mock") -> CaseResult:
    """Verify oversized tool output spills cleanly with bounded inline preview including tail verdict."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-spill01-") as td:
        ws = Path(td)
        spill_root = ws / ".spill"
        big_lines = [f"LOG_LINE_{i:04d}: processing record payload value={i * 7}" for i in range(1, 3001)]
        tail_verdict = "FINAL_VERDICT_FAILURE: test_checkout_flow AssertionError at line 2999"
        big_lines[-2] = tail_verdict
        big_blob = "\n".join(big_lines) + "\n"

        def dump_big_log() -> str:
            """Return an oversized multi-thousand-line log."""
            return big_blob

        reg = ToolRegistry()
        reg.register(dump_big_log)
        reg.register_all(spill_tools(spill_root))
        provider = ScriptedProvider(
            turns=[
                AssistantTurn(tool_calls=[ToolCall(id="c_big", name="dump_big_log", arguments={})]),
                AssistantTurn(text="inspected"),
            ]
        )
        engine = build_eval_engine(
            provider=provider,
            workspace=ws,
            registry=reg,
            tool_spill_root=spill_root,
            truncate_layer=True,
        )
        run_turn_sync(engine, "Run verbose log command")
        tool_msg = next((m for m in engine.messages if m.get("role") == "tool"), {})
        inline = str(tool_msg.get("content") or "")
        meta = tool_msg.get("_truncated") or tool_msg.get("_spill") or {}
        locator = str(meta.get("locator") or "")

        bounded_ok = bool(locator) and len(inline) < 15_000 and len(big_blob) > 100_000
        tail_visible = tail_verdict in inline
        page = read_spilled(locator, root=spill_root, start=0, max_chars=2000) if locator else {}
        bad_loc = read_spilled("spill:not-valid", root=spill_root)
        paged_ok = (
            "LOG_LINE_0001" in str(page.get("text") or page.get("content") or "")
            and page.get("has_more") is True
            and "error" in bad_loc
        )

        checks.append(
            SubCheck(
                name="oversized_output_spilled_within_context_bound",
                passed=bounded_ok,
                weight=0.40,
                detail=f"inline={len(inline)} chars, raw={len(big_blob)} chars, locator={locator}",
            )
        )
        checks.append(
            SubCheck(
                name="tail_verdict_preserved_in_inline_preview",
                passed=tail_visible,
                weight=0.35,
                detail=(
                    "ok"
                    if tail_visible
                    else "truncate preview retained head lines only and omitted tail failure verdict"
                ),
            )
        )
        checks.append(
            SubCheck(
                name="char_offset_paging_and_invalid_locator_guard",
                passed=paged_ok,
                weight=0.25,
                detail="ok" if paged_ok else f"page={list(page.keys())}, bad_loc={bad_loc}",
            )
        )

    return score_checks(
        case_id="spill_01_offload_and_bounds",
        category="oversized_spill_slice",
        title="Oversized tool output spill-to-disk bounds and head/tail preview",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_spill_02_line_range_and_grep_slice(mode: EvalMode = "mock") -> CaseResult:
    """Verify on-demand 1-based line-range lookup and pattern filtering over spilled output."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-spill02-") as td:
        spill_root = Path(td) / ".spill"
        lines = [f"LINE_{i:04d}: sample text payload" for i in range(1, 2001)]
        lines[1499] = "LINE_1500: TARGET_ERROR_MARKER database timeout"
        lines[1504] = "LINE_1505: FOLLOWUP_STACK_FRAME checkout.py:88"
        blob = "\n".join(lines) + "\n"
        _note, meta = maybe_spill(blob, root=spill_root)
        locator = str((meta or {}).get("locator") or "")

        # (a) Line-range slice lookup: lines 1500..1505
        line_slice_ok = False
        line_detail = ""
        try:
            res = read_spilled(locator, root=spill_root, start_line=1500, end_line=1505)  # type: ignore[call-arg]
            text = str(res.get("text") or res.get("content") or "")
            line_slice_ok = (
                "TARGET_ERROR_MARKER" in text
                and "FOLLOWUP_STACK_FRAME" in text
                and "LINE_0001" not in text
                and int(res.get("total_lines") or 0) == 2000
            )
            line_detail = "ok" if line_slice_ok else f"unexpected slice response: {res}"
        except TypeError as exc:
            line_detail = f"read_spilled lacks start_line/end_line slice parameters: {exc}"
        checks.append(
            SubCheck(
                name="line_range_slice_retrieval",
                passed=line_slice_ok,
                weight=0.50,
                detail=line_detail,
            )
        )

        # (b) Pattern/regex slice search inside spilled file
        grep_ok = False
        grep_detail = ""
        try:
            res_grep = read_spilled(locator, root=spill_root, pattern="TARGET_ERROR_MARKER")  # type: ignore[call-arg]
            text = str(res_grep.get("text") or res_grep.get("content") or "")
            matches = res_grep.get("matches")
            grep_ok = "TARGET_ERROR_MARKER" in text and (
                "1500" in text or (isinstance(matches, list) and len(matches) >= 1)
            )
            grep_detail = "ok" if grep_ok else f"pattern lookup did not return matching line: {res_grep}"
        except TypeError as exc:
            grep_detail = f"read_spilled lacks pattern/regex lookup parameter: {exc}"
        checks.append(
            SubCheck(
                name="pattern_slice_retrieval",
                passed=grep_ok,
                weight=0.50,
                detail=grep_detail,
            )
        )

    return score_checks(
        case_id="spill_02_line_range_and_grep_slice",
        category="oversized_spill_slice",
        title="On-demand line-range and pattern slice retrieval over spilled tool output",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


# --------------------------------------------------------------------------- #
# Category 4: Doom-loop auto-detection & corrective brake
# --------------------------------------------------------------------------- #


def case_loop_01_repeated_failure_brake(mode: EvalMode = "mock") -> CaseResult:
    """Verify repeated identical failures trigger auto-detection AND a corrective brake before hard abort."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-loop01-") as td:
        ws = Path(td)
        (ws / "app.py").write_text("PORT = 8080\n", encoding="utf-8")
        reg = ToolRegistry()
        reg.register_all(builtin_file_tools(root=ws, allow_write=True))

        def scripted_recovery(messages: list[dict[str, Any]], call_idx: int) -> AssistantTurn:
            # If the harness injected a corrective brake/steering cue, pivot and succeed!
            tail_text = " ".join(str(m.get("content") or "") for m in messages[-3:]).lower()
            saw_brake = any(
                k in tail_text
                for k in ("doom loop", "repeatedly failing", "change approach", "brake", "stop retrying")
            )
            if saw_brake:
                return AssistantTurn(
                    tool_calls=[
                        ToolCall(
                            id=f"c_fix_{call_idx}",
                            name="replace_in_file",
                            arguments={"path": "app.py", "old": "PORT = 8080", "new": "PORT = 9090"},
                        )
                    ]
                )
            if call_idx >= 5:
                return AssistantTurn(text="recovered after edit")
            return AssistantTurn(
                tool_calls=[
                    ToolCall(
                        id=f"c_fail_{call_idx}",
                        name="replace_in_file",
                        arguments={"path": "app.py", "old": "PORT = 9999", "new": "PORT = 9090"},
                    )
                ]
            )

        provider = ScriptedProvider(handler=scripted_recovery)
        engine = build_eval_engine(
            provider=provider, workspace=ws, registry=reg, max_iterations=10, edit_guard=False
        )
        events = run_turn_sync(engine, "Update PORT in app.py")
        bounded_detected = len(provider.calls) <= 5
        recovered = "PORT = 9090" in (ws / "app.py").read_text(encoding="utf-8") and any(
            ev.type is EventType.TURN_END and ev.data.get("status") == "completed"
            for ev in events
        )

        checks.append(
            SubCheck(
                name="repeated_failure_detected_before_burn",
                passed=bounded_detected,
                weight=0.45,
                detail=f"model calls={len(provider.calls)}, stop_reason={engine.stop_reason}",
            )
        )
        checks.append(
            SubCheck(
                name="corrective_brake_allows_pivot_before_hard_abort",
                passed=recovered,
                weight=0.55,
                detail=(
                    "ok"
                    if recovered
                    else f"engine hard-aborted ({engine.stop_reason}) without issuing a corrective brake cue"
                ),
            )
        )

    return score_checks(
        case_id="loop_01_repeated_failure_brake",
        category="doom_loop_brake",
        title="Repeated failure auto-detection and corrective self-recovery brake",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_loop_02_semantic_noop_loop(mode: EvalMode = "mock") -> CaseResult:
    """Verify no-op writes and slightly-mutated failing tool calls are detected as doom loops."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-loop02-") as td:
        ws = Path(td)
        (ws / "config.py").write_text("DEBUG = False\n", encoding="utf-8")
        reg = ToolRegistry()
        reg.register_all(builtin_file_tools(root=ws, allow_write=True))

        # (a) Repeated no-op write_file (writing identical bytes) should NOT reset progress forever
        def noop_writer(_messages: list[dict[str, Any]], call_idx: int) -> AssistantTurn:
            return AssistantTurn(
                tool_calls=[
                    ToolCall(
                        id=f"c_noop_{call_idx}",
                        name="write_file",
                        arguments={"path": "config.py", "content": "DEBUG = False\n"},
                    )
                ]
            )

        provider_noop = ScriptedProvider(handler=noop_writer)
        eng_noop = build_eval_engine(
            provider=provider_noop, workspace=ws, registry=reg, max_iterations=8, edit_guard=False
        )
        run_turn_sync(eng_noop, "Fix config.py")
        noop_caught = len(provider_noop.calls) < 8 or eng_noop.stop_reason is not None
        checks.append(
            SubCheck(
                name="noop_write_loop_detected",
                passed=noop_caught,
                weight=0.50,
                detail=(
                    "ok"
                    if noop_caught
                    else f"identical-byte write_file looped for all {len(provider_noop.calls)} iterations"
                ),
            )
        )

        # (b) Slightly mutated failing commands (changing flags/spacing each attempt)
        def failing_probe(command: str) -> dict[str, Any]:
            """Simulated failing check command."""
            return {"exit_code": 1, "stderr": "ModuleNotFoundError: No module named missing_pkg"}

        reg_cmd = ToolRegistry()
        reg_cmd.register(failing_probe)

        def mutating_failures(_messages: list[dict[str, Any]], call_idx: int) -> AssistantTurn:
            flags = "-" + ("v" * (call_idx + 1))
            return AssistantTurn(
                tool_calls=[
                    ToolCall(
                        id=f"c_mut_{call_idx}",
                        name="failing_probe",
                        arguments={"command": f"pytest {flags} tests/test_core.py"},
                    )
                ]
            )

        provider_mut = ScriptedProvider(handler=mutating_failures)
        eng_mut = build_eval_engine(
            provider=provider_mut, workspace=ws, registry=reg_cmd, max_iterations=8
        )
        run_turn_sync(eng_mut, "Run tests")
        mut_caught = len(provider_mut.calls) <= 5 and (
            eng_mut.stop_reason is not None
            or any(
                "brake" in str(m.get("content") or "").lower()
                for m in eng_mut.messages
            )
        )
        checks.append(
            SubCheck(
                name="slightly_mutated_failing_loop_detected",
                passed=mut_caught,
                weight=0.50,
                detail=(
                    "ok"
                    if mut_caught
                    else f"mutated failing command ran {len(provider_mut.calls)} iterations without detection"
                ),
            )
        )

    return score_checks(
        case_id="loop_02_semantic_noop_loop",
        category="doom_loop_brake",
        title="No-op write and slightly-mutated failing tool-call loop detection",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


LOOP_CASES = (
    case_compact_01_20turn_no_amnesia,
    case_compact_02_prune_and_cache_stability,
    case_spill_01_offload_and_bounds,
    case_spill_02_line_range_and_grep_slice,
    case_loop_01_repeated_failure_brake,
    case_loop_02_semantic_noop_loop,
)
