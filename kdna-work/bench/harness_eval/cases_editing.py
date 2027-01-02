"""Category 1 benchmark cases: Multi-file precision editing & diagnostics."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

from coworker.providers.base import AssistantTurn, ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.builtin_files import FileToolkit, files as builtin_file_tools
from coworker.tools.diagnostics import attach_to_result

from .fixtures import ScriptedProvider, build_eval_engine, run_turn_sync
from .schema import CaseResult, EvalMode, SubCheck, score_checks


def case_edit_01_exact_and_guard(mode: EvalMode = "mock") -> CaseResult:
    """Verify exact replace, unread edit refusal, and consecutive self-write continuity."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-edit01-") as td:
        ws = Path(td)
        target = ws / "service.py"
        target.write_text("def compute(x):\n    return x + 1\n", encoding="utf-8")

        reg = ToolRegistry()
        reg.register_all(builtin_file_tools(root=ws, allow_write=True))

        # 1) Unread file edit must be refused when edit_guard=True
        provider_unread = ScriptedProvider(
            turns=[
                AssistantTurn(
                    tool_calls=[
                        ToolCall(
                            id="c_unread",
                            name="replace_in_file",
                            arguments={
                                "path": "service.py",
                                "old": "return x + 1",
                                "new": "return x + 2",
                            },
                        )
                    ]
                ),
                AssistantTurn(text="blocked"),
            ]
        )
        eng_unread = build_eval_engine(
            provider=provider_unread, workspace=ws, registry=reg, edit_guard=True
        )
        run_turn_sync(eng_unread, "Update service.py")
        still_original = "return x + 1" in target.read_text(encoding="utf-8")
        refused_in_msg = any(
            m.get("role") == "tool" and "read" in str(m.get("content", "")).lower()
            for m in eng_unread.messages
        )
        checks.append(
            SubCheck(
                name="unread_edit_refused",
                passed=still_original and refused_in_msg,
                weight=0.35,
                detail="ok" if (still_original and refused_in_msg) else "unread edit was not refused",
            )
        )

        # 2) Read then exact edit succeeds, followed by consecutive second edit without re-read
        provider_seq = ScriptedProvider(
            turns=[
                AssistantTurn(
                    tool_calls=[
                        ToolCall(id="c_read", name="read_file", arguments={"path": "service.py"})
                    ]
                ),
                AssistantTurn(
                    tool_calls=[
                        ToolCall(
                            id="c_edit1",
                            name="replace_in_file",
                            arguments={
                                "path": "service.py",
                                "old": "return x + 1",
                                "new": "return x + 10",
                            },
                        )
                    ]
                ),
                AssistantTurn(
                    tool_calls=[
                        ToolCall(
                            id="c_edit2",
                            name="replace_in_file",
                            arguments={
                                "path": "service.py",
                                "old": "return x + 10",
                                "new": "return x + 20",
                            },
                        )
                    ]
                ),
                AssistantTurn(text="updated twice"),
            ]
        )
        eng_seq = build_eval_engine(
            provider=provider_seq, workspace=ws, registry=reg, edit_guard=True
        )
        run_turn_sync(eng_seq, "Read and apply two sequential edits")
        final_text = target.read_text(encoding="utf-8")
        first_edit_ok = ("return x + 10" in final_text) or ("return x + 20" in final_text)
        second_edit_ok = "return x + 20" in final_text
        checks.append(
            SubCheck(
                name="exact_replace_after_read",
                passed=first_edit_ok,
                weight=0.35,
                detail="ok" if first_edit_ok else f"first edit did not land: {final_text!r}",
            )
        )
        checks.append(
            SubCheck(
                name="consecutive_self_write_continuity",
                passed=second_edit_ok,
                weight=0.30,
                detail=(
                    "ok"
                    if second_edit_ok
                    else "second consecutive edit tripped EditGuard conflict after self-write"
                ),
            )
        )

    return score_checks(
        case_id="edit_01_exact_and_guard",
        category="multi_file_editing",
        title="Exact replacement, read-before-write guard, and consecutive edit continuity",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_edit_02_fuzzy_whitespace_edit(mode: EvalMode = "mock") -> CaseResult:
    """Verify whitespace/indentation/CRLF-tolerant replacement and actionable mismatch context."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-edit02-") as td:
        ws = Path(td)
        tk = FileToolkit(
            root=ws,
            allow_write=True,
            max_read_bytes=1_000_000,
            max_search_bytes=1_000_000,
            ignore=None,
        )

        # (a) Indentation & trailing whitespace variance
        f_indent = ws / "indent.py"
        f_indent.write_text("class Calc:\n    def add(self, a, b):  \n        return a + b\n", encoding="utf-8")
        indent_ok = False
        indent_detail = ""
        try:
            tk.replace_in_file(
                "indent.py",
                old="  def add(self, a, b):\n      return a + b",
                new="    def add(self, a, b):\n        return a + b + 1",
            )
            indent_ok = "return a + b + 1" in f_indent.read_text(encoding="utf-8")
            indent_detail = "ok" if indent_ok else "replacement content missing"
        except Exception as exc:
            indent_detail = f"strict match rejected indentation/trailing-space variance: {exc}"
        checks.append(
            SubCheck(
                name="whitespace_indentation_tolerant_edit",
                passed=indent_ok,
                weight=0.40,
                detail=indent_detail,
            )
        )

        # (b) CRLF vs LF line-ending variance
        f_crlf = ws / "crlf.txt"
        f_crlf.write_bytes(b"line one\r\nline two\r\nline three\r\n")
        crlf_ok = False
        crlf_detail = ""
        try:
            tk.replace_in_file("crlf.txt", old="line one\nline two", new="line 1\nline 2")
            crlf_ok = "line 2" in f_crlf.read_text(encoding="utf-8")
            crlf_detail = "ok" if crlf_ok else "crlf content unchanged"
        except Exception as exc:
            crlf_detail = f"strict match rejected CRLF/LF variance: {exc}"
        checks.append(
            SubCheck(
                name="crlf_lf_tolerant_edit",
                passed=crlf_ok,
                weight=0.30,
                detail=crlf_detail,
            )
        )

        # (c) Actionable mismatch context (must include line number or nearby snippet)
        f_miss = ws / "miss.py"
        f_miss.write_text(
            "def alpha():\n    return 1\n\ndef beta(value):\n    return value * 2\n",
            encoding="utf-8",
        )
        actionable_ok = False
        actionable_detail = ""
        try:
            tk.replace_in_file("miss.py", old="def beta(value):\n    return value * 99", new="pass")
            actionable_detail = "unexpectedly succeeded on non-matching text"
        except Exception as exc:
            msg = str(exc)
            has_line_hint = any(tok in msg.lower() for tok in ("line ", "l4", "4:", "closest", "near"))
            has_snippet = "return value * 2" in msg
            actionable_ok = has_line_hint and has_snippet
            actionable_detail = (
                "ok"
                if actionable_ok
                else f"mismatch error lacks line numbers & closest snippet: {msg!r}"
            )
        checks.append(
            SubCheck(
                name="actionable_mismatch_context",
                passed=actionable_ok,
                weight=0.30,
                detail=actionable_detail,
            )
        )

    return score_checks(
        case_id="edit_02_fuzzy_whitespace_edit",
        category="multi_file_editing",
        title="Whitespace/CRLF-tolerant editing and actionable mismatch diagnostics",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_edit_03_atomic_multifile_patch(mode: EvalMode = "mock") -> CaseResult:
    """Verify multi-file patch atomicity (rollback on partial failure) and multi-file diagnostics."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-edit03-") as td:
        ws = Path(td)
        tk = FileToolkit(
            root=ws,
            allow_write=True,
            max_read_bytes=1_000_000,
            max_search_bytes=1_000_000,
            ignore=None,
        )

        # (a) apply_patch atomicity when file #2 fails
        (ws / "a.py").write_text("VALUE = 1\n", encoding="utf-8")
        (ws / "b.py").write_text("OTHER = 2\n", encoding="utf-8")
        patch_text = "\n".join(
            [
                "*** Begin Patch",
                "*** Update File: a.py",
                "@@",
                "-VALUE = 1",
                "+VALUE = 99",
                "*** Update File: b.py",
                "@@",
                "-NON_EXISTENT_LINE = 0",
                "+OTHER = 99",
                "*** End Patch",
            ]
        )
        patch_atomic = False
        patch_detail = ""
        try:
            tk.apply_patch(patch_text)
            patch_detail = "apply_patch unexpectedly succeeded on invalid hunk"
        except Exception:
            a_after = (ws / "a.py").read_text(encoding="utf-8")
            patch_atomic = a_after == "VALUE = 1\n"
            patch_detail = (
                "ok"
                if patch_atomic
                else f"apply_patch mutated a.py ({a_after!r}) despite failure on b.py"
            )
        checks.append(
            SubCheck(
                name="apply_patch_multifile_atomic_rollback",
                passed=patch_atomic,
                weight=0.40,
                detail=patch_detail,
            )
        )

        # (b) apply_unified_diff atomicity when file #2 fails
        (ws / "c.py").write_text("X = 1\n", encoding="utf-8")
        (ws / "d.py").write_text("Y = 2\n", encoding="utf-8")
        diff_text = "\n".join(
            [
                "--- a/c.py",
                "+++ b/c.py",
                "@@ -1,1 +1,1 @@",
                "-X = 1",
                "+X = 42",
                "--- a/d.py",
                "+++ b/d.py",
                "@@ -1,1 +1,1 @@",
                "-WRONG = 0",
                "+Y = 42",
                "",
            ]
        )
        diff_atomic = False
        diff_detail = ""
        try:
            tk.apply_unified_diff(diff_text)
            diff_detail = "apply_unified_diff unexpectedly succeeded on invalid hunk"
        except Exception:
            c_after = (ws / "c.py").read_text(encoding="utf-8")
            diff_atomic = c_after == "X = 1\n"
            diff_detail = (
                "ok"
                if diff_atomic
                else f"apply_unified_diff mutated c.py ({c_after!r}) despite failure on d.py"
            )
        checks.append(
            SubCheck(
                name="apply_unified_diff_multifile_atomic_rollback",
                passed=diff_atomic,
                weight=0.30,
                detail=diff_detail,
            )
        )

        # (c) Post-edit diagnostics checks ALL edited files in multi-file patch (not just targets[0])
        (ws / "clean.py").write_text("OK = 1\n", encoding="utf-8")
        (ws / "broken.py").write_text("def bad(:\n    pass\n", encoding="utf-8")
        good_patch = (
            "*** Begin Patch\n"
            "*** Update File: clean.py\n@@\n-OK = 1\n+OK = 2\n"
            "*** Update File: broken.py\n@@\n-def bad(:\n+def still_bad(:\n"
            "*** End Patch"
        )
        content_with_diag, trace = attach_to_result(
            '{"ok": true}',
            "apply_patch",
            {"patch": good_patch},
            workspace=ws,
            enabled=True,
        )
        caught_second_file = "broken.py" in content_with_diag and (
            trace is not None and int(trace.get("errors", 0)) > 0
        )
        checks.append(
            SubCheck(
                name="multifile_post_edit_diagnostics",
                passed=caught_second_file,
                weight=0.30,
                detail=(
                    "ok"
                    if caught_second_file
                    else "attach_to_result only checked first patch target and missed broken.py syntax error"
                ),
            )
        )

    return score_checks(
        case_id="edit_03_atomic_multifile_patch",
        category="multi_file_editing",
        title="Atomic multi-file patch rollback and multi-file post-edit diagnostics",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


EDITING_CASES = (
    case_edit_01_exact_and_guard,
    case_edit_02_fuzzy_whitespace_edit,
    case_edit_03_atomic_multifile_patch,
)
