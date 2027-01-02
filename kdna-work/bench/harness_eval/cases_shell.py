"""Category 5 benchmark cases: Streaming terminal execution, timeout, and clean cancellation."""

from __future__ import annotations

import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from coworker.events import EventType
from coworker.providers.base import AssistantTurn, ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.shell import LocalExecutor, shell_tools

from .fixtures import ScriptedProvider, build_eval_engine, run_turn_sync
from .schema import CaseResult, EvalMode, SubCheck, score_checks


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _cleanup_pid(pid: int) -> None:
    if pid <= 0:
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def case_shell_01_streaming_output_deltas(mode: EvalMode = "mock") -> CaseResult:
    """Verify real-time TOOL_OUTPUT_DELTA streaming arrives before TOOL_FINISHED."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-shell01-") as td:
        ws = Path(td)
        executor = LocalExecutor(cwd=ws)
        try:
            reg = ToolRegistry()
            reg.register_all(shell_tools(executor))
            cmd = (
                f"{sys.executable} -u -c "
                "\"import time; print('CHUNK_1', flush=True); time.sleep(0.15); "
                "print('CHUNK_2', flush=True); time.sleep(0.15); print('CHUNK_3', flush=True)\""
            )
            provider = ScriptedProvider(
                turns=[
                    AssistantTurn(
                        tool_calls=[
                            ToolCall(id="c_stream", name="run_shell", arguments={"command": cmd})
                        ]
                    ),
                    AssistantTurn(text="streamed"),
                ]
            )
            engine = build_eval_engine(provider=provider, workspace=ws, registry=reg)
            events = run_turn_sync(engine, "Run streaming shell command")

            deltas: list[str] = []
            saw_finish = False
            deltas_before_finish = 0
            final_stdout = ""
            exit_ok = False
            for ev in events:
                if ev.type is EventType.TOOL_OUTPUT_DELTA:
                    chunk = str((ev.data or {}).get("text") or "")
                    deltas.append(chunk)
                    if not saw_finish:
                        deltas_before_finish += 1
                elif ev.type is EventType.TOOL_FINISHED:
                    saw_finish = True
                    exit_ok = (ev.data or {}).get("status") == "ok"
            tool_msg = next((m for m in engine.messages if m.get("role") == "tool"), {})
            final_stdout = str(tool_msg.get("content") or "")
            cmd_ok = exit_ok and "CHUNK_1" in final_stdout and "CHUNK_3" in final_stdout
            combined_deltas = "".join(deltas)
            streamed_multi = deltas_before_finish >= 2
            matches_final = "CHUNK_1" in combined_deltas and "CHUNK_3" in combined_deltas

            checks.append(
                SubCheck(
                    name="shell_command_executes_cleanly",
                    passed=cmd_ok,
                    weight=0.30,
                    detail="ok" if cmd_ok else f"exit_ok={exit_ok}, content={final_stdout[:120]!r}",
                )
            )
            checks.append(
                SubCheck(
                    name="incremental_tool_output_deltas_before_finish",
                    passed=streamed_multi,
                    weight=0.50,
                    detail=(
                        f"{deltas_before_finish} deltas before TOOL_FINISHED"
                        if streamed_multi
                        else "LocalExecutor did not emit live TOOL_OUTPUT_DELTA chunks during execution"
                    ),
                )
            )
            checks.append(
                SubCheck(
                    name="streamed_deltas_cover_final_output",
                    passed=matches_final,
                    weight=0.20,
                    detail="ok" if matches_final else f"delta_text={combined_deltas!r}",
                )
            )
        finally:
            executor.close()

    return score_checks(
        case_id="shell_01_streaming_output_deltas",
        category="streaming_terminal_exec",
        title="Real-time streaming terminal output deltas before tool completion",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_shell_02_timeout_cancel_zero_zombies(mode: EvalMode = "mock") -> CaseResult:
    """Verify shell timeout and cancellation terminate grandchild processes cleanly without zombies."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-shell02-") as td:
        ws = Path(td)
        pid_file_to = ws / "grandchild_timeout.pid"
        pid_file_cancel = ws / "grandchild_cancel.pid"
        gc_to_pid = 0
        gc_cancel_pid = 0
        executor = LocalExecutor(cwd=ws)
        try:
            # (a) & (b): Timeout termination + zero surviving grandchild
            spawn_script = (
                "import pathlib, subprocess, sys, time; "
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                f"pathlib.Path({str(pid_file_to)!r}).write_text(str(p.pid)); "
                "time.sleep(30)"
            )
            res_to = executor.run(f"{sys.executable} -c {spawn_script!r}", timeout=1.0)
            timed_out = bool(res_to.get("timed_out"))
            if pid_file_to.is_file():
                try:
                    gc_to_pid = int(pid_file_to.read_text(encoding="utf-8").strip())
                except ValueError:
                    gc_to_pid = 0
            time.sleep(0.25)
            to_reaped = gc_to_pid > 0 and not _pid_alive(gc_to_pid)
            checks.append(
                SubCheck(
                    name="timeout_terminates_command",
                    passed=timed_out,
                    weight=0.30,
                    detail="ok" if timed_out else f"timed_out={res_to.get('timed_out')}",
                )
            )
            checks.append(
                SubCheck(
                    name="timeout_leaves_zero_grandchild_processes",
                    passed=to_reaped,
                    weight=0.35,
                    detail=(
                        "ok"
                        if to_reaped
                        else f"grandchild pid={gc_to_pid} alive={_pid_alive(gc_to_pid)}"
                    ),
                )
            )
        finally:
            executor.close()
            _cleanup_pid(gc_to_pid)

        # (c): Mid-run interrupt_now() cancels promptly (<1.5s) and reaps backgrounded grandchild
        executor2 = LocalExecutor(cwd=ws)
        try:
            spawn_cancel = (
                "import pathlib, signal, subprocess, sys, time; "
                "signal.signal(signal.SIGINT, signal.SIG_IGN); "
                "p = subprocess.Popen([sys.executable, '-c', "
                "'import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); time.sleep(30)']); "
                f"pathlib.Path({str(pid_file_cancel)!r}).write_text(str(p.pid)); "
                "time.sleep(30)"
            )

            def _trigger_cancel() -> None:
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not pid_file_cancel.is_file():
                    time.sleep(0.05)
                time.sleep(0.05)
                executor2.interrupt_now()

            t_cancel = threading.Thread(target=_trigger_cancel, daemon=True)
            t_cancel.start()
            t_start = time.perf_counter()
            res_cancel = executor2.run(f"{sys.executable} -c {spawn_cancel!r}", timeout=10.0)
            cancel_elapsed = time.perf_counter() - t_start
            t_cancel.join(timeout=2.0)

            if pid_file_cancel.is_file():
                try:
                    gc_cancel_pid = int(pid_file_cancel.read_text(encoding="utf-8").strip())
                except ValueError:
                    gc_cancel_pid = 0
            time.sleep(0.25)
            was_interrupted = bool(
                res_cancel.get("interrupted")
                or res_cancel.get("aborted")
                or "interrupted" in str(res_cancel.get("error") or "").lower()
            )
            cancel_clean = (
                was_interrupted
                and cancel_elapsed < 1.5
                and gc_cancel_pid > 0
                and not _pid_alive(gc_cancel_pid)
            )
            checks.append(
                SubCheck(
                    name="cancel_prompt_and_zero_grandchild_processes",
                    passed=cancel_clean,
                    weight=0.35,
                    detail=(
                        f"ok ({cancel_elapsed:.2f}s)"
                        if cancel_clean
                        else (
                            f"interrupted={was_interrupted}, elapsed={cancel_elapsed:.2f}s, "
                            f"grandchild_alive={_pid_alive(gc_cancel_pid)}"
                        )
                    ),
                )
            )
        finally:
            executor2.close()
            _cleanup_pid(gc_cancel_pid)

    return score_checks(
        case_id="shell_02_timeout_cancel_zero_zombies",
        category="streaming_terminal_exec",
        title="Shell timeout and cancellation with zero surviving grandchild processes",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


SHELL_CASES = (
    case_shell_01_streaming_output_deltas,
    case_shell_02_timeout_cancel_zero_zombies,
)
