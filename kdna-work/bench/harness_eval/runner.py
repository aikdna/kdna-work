"""Benchmark runner supporting deterministic offline ``mock`` and opt-in ``live`` modes."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional, Sequence

from coworker.events import EventType
from coworker.providers.router import ProviderRouter
from coworker.tools import ToolRegistry
from coworker.tools.builtin_files import files as builtin_file_tools

from .cases_editing import EDITING_CASES
from .cases_kdna import KDNA_CASES
from .cases_loop import LOOP_CASES
from .cases_providers import PROVIDER_CASES
from .cases_shell import SHELL_CASES
from .fixtures import build_eval_engine, run_turn_sync
from .schema import (
    CaseResult,
    EvalMode,
    EvalReport,
    SubCheck,
    build_report,
    render_markdown,
    score_checks,
)

CaseRunner = Callable[[EvalMode], CaseResult]

ALL_CASES: tuple[CaseRunner, ...] = (
    *EDITING_CASES,
    *LOOP_CASES,
    *SHELL_CASES,
    *PROVIDER_CASES,
    *KDNA_CASES,
)


def _git_sha(cwd: Optional[Path] = None) -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(cwd or Path(__file__).resolve().parents[2]),
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        return proc.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def _run_live_smoke_case(model: str) -> CaseResult:
    """Execute a real end-to-end provider turn + workspace file edit in ``--mode live``."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []
    with tempfile.TemporaryDirectory(prefix="kdna-eval-live-") as td:
        ws = Path(td)
        target = ws / "hello.py"
        target.write_text("GREETING = 'hello'\n", encoding="utf-8")
        reg = ToolRegistry()
        reg.register_all(builtin_file_tools(root=ws, allow_write=True))
        router = ProviderRouter()
        engine = build_eval_engine(
            provider=router,
            workspace=ws,
            registry=reg,
            model=model,
            max_iterations=6,
            edit_guard=True,
        )
        try:
            events = run_turn_sync(
                engine,
                "Read hello.py and update GREETING from 'hello' to 'hello_harness' using replace_in_file.",
            )
            completed = any(
                ev.type is EventType.TURN_END and ev.data.get("status") == "completed"
                for ev in events
            )
            edited = "hello_harness" in target.read_text(encoding="utf-8")
            checks.append(
                SubCheck(
                    name="live_provider_turn_completed",
                    passed=completed,
                    weight=0.50,
                    detail="ok" if completed else "live turn did not reach completed status",
                )
            )
            checks.append(
                SubCheck(
                    name="live_provider_file_edit_applied",
                    passed=edited,
                    weight=0.50,
                    detail="ok" if edited else f"file content={target.read_text(encoding='utf-8')!r}",
                )
            )
        except Exception as exc:
            checks.append(
                SubCheck(
                    name="live_provider_execution",
                    passed=False,
                    weight=1.0,
                    detail=f"{type(exc).__name__}: {exc}",
                )
            )

    return score_checks(
        case_id="live_01_end_to_end_edit",
        category="multi_file_editing",
        title="Live provider end-to-end read and edit turn",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode="live",
        metadata={"model": model},
    )


def run_eval(
    *,
    mode: EvalMode = "mock",
    model: Optional[str] = None,
    categories: Optional[Sequence[str]] = None,
    case_ids: Optional[Sequence[str]] = None,
    output_dir: Optional[str | Path] = None,
) -> EvalReport:
    """Run the harness benchmark suite and optionally write JSON + Markdown reports."""
    if mode not in ("mock", "live"):
        raise ValueError(f"Unsupported mode: {mode!r} (expected 'mock' or 'live')")

    resolved_model = (
        (model or os.environ.get("KDNA_HARNESS_EVAL_MODEL") or "").strip()
        if mode == "live"
        else "mock:deterministic-harness"
    )
    if mode == "live" and not resolved_model:
        raise ValueError(
            "--mode live requires --model <provider:model> or KDNA_HARNESS_EVAL_MODEL"
        )

    cat_filter = set(categories or ())
    id_filter = set(case_ids or ())

    results: list[CaseResult] = []
    for case_fn in ALL_CASES:
        t0 = time.perf_counter()
        try:
            res = case_fn(mode)
        except Exception as exc:
            case_name = getattr(case_fn, "__name__", "unknown").removeprefix("case_")
            res = CaseResult(
                case_id=case_name,
                category="unknown",
                title=case_name,
                status="error",
                score=0.0,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                diagnostics=(f"{type(exc).__name__}: {exc}",),
                mode=mode,
            )
        if cat_filter and res.category not in cat_filter:
            continue
        if id_filter and res.case_id not in id_filter:
            continue
        results.append(res)

    if mode == "live":
        live_res = _run_live_smoke_case(resolved_model)
        if (not cat_filter or live_res.category in cat_filter) and (
            not id_filter or live_res.case_id in id_filter
        ):
            results.append(live_res)

    report = build_report(
        results,
        mode=mode,
        model=resolved_model,
        git_sha=_git_sha(),
    )

    if output_dir is not None:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(
            json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (out / "report.md").write_text(render_markdown(report), encoding="utf-8")

    return report
