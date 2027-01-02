"""Structured result schema and JSON/Markdown formatters for ``bench.harness_eval``."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Sequence

EvalMode = Literal["mock", "live"]
CaseStatus = Literal["pass", "partial", "fail", "error", "skipped"]

CATEGORY_LABELS: dict[str, str] = {
    "multi_file_editing": "Multi-file precision editing",
    "long_context_compaction": "Long-conversation context compaction",
    "oversized_spill_slice": "Oversized tool output spill & slice retrieval",
    "doom_loop_brake": "Doom-loop detection & corrective braking",
    "streaming_terminal_exec": "Streaming terminal execution, timeout & cancellation",
    "multi_model_resilience": "Multi-model provider resilience & contract invariants",
    "kdna_native_attribution": "Mounted .kdna zero-overhead & brake attribution",
}


@dataclass(frozen=True)
class SubCheck:
    """Single weighted assertion inside a benchmark case."""

    name: str
    passed: bool
    weight: float
    detail: str = ""


@dataclass(frozen=True)
class CaseResult:
    """Outcome of a single harness benchmark case."""

    case_id: str
    category: str
    title: str
    status: CaseStatus
    score: float
    latency_ms: float
    checks: tuple[SubCheck, ...] = ()
    diagnostics: tuple[str, ...] = ()
    mode: EvalMode = "mock"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "category": self.category,
            "title": self.title,
            "status": self.status,
            "score": round(self.score, 4),
            "latency_ms": round(self.latency_ms, 2),
            "mode": self.mode,
            "checks": [asdict(check) for check in self.checks],
            "diagnostics": list(self.diagnostics),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class CategoryRollup:
    """Per-category aggregate metrics."""

    category: str
    label: str
    cases: int
    passed: int
    partial: int
    failed: int
    avg_score: float
    avg_latency_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "label": self.label,
            "cases": self.cases,
            "passed": self.passed,
            "partial": self.partial,
            "failed": self.failed,
            "avg_score": round(self.avg_score, 4),
            "avg_latency_ms": round(self.avg_latency_ms, 2),
        }


@dataclass(frozen=True)
class EvalReport:
    """Complete harness evaluation report."""

    schema_version: str
    mode: EvalMode
    model: str
    git_sha: str
    timestamp_utc: str
    total_cases: int
    passed: int
    partial: int
    failed: int
    aggregate_score: float
    total_latency_ms: float
    categories: tuple[CategoryRollup, ...]
    cases: tuple[CaseResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "mode": self.mode,
            "model": self.model,
            "git_sha": self.git_sha,
            "timestamp_utc": self.timestamp_utc,
            "total_cases": self.total_cases,
            "passed": self.passed,
            "partial": self.partial,
            "failed": self.failed,
            "aggregate_score": round(self.aggregate_score, 4),
            "total_latency_ms": round(self.total_latency_ms, 2),
            "categories": [cat.to_dict() for cat in self.categories],
            "cases": [case.to_dict() for case in self.cases],
        }


def score_checks(
    *,
    case_id: str,
    category: str,
    title: str,
    checks: Sequence[SubCheck],
    latency_ms: float,
    mode: EvalMode = "mock",
    metadata: dict[str, Any] | None = None,
) -> CaseResult:
    """Compute normalized weighted score (0.0–1.0) and status from sub-checks."""
    total_weight = sum(max(0.0, float(c.weight)) for c in checks)
    earned = sum(max(0.0, float(c.weight)) for c in checks if c.passed)
    score = round(earned / total_weight, 4) if total_weight > 0.0 else 0.0
    if score >= 0.9999:
        status: CaseStatus = "pass"
    elif score > 0.0:
        status = "partial"
    else:
        status = "fail"
    diagnostics = tuple(
        f"{c.name}: {c.detail}" if c.detail else f"{c.name}: failed"
        for c in checks
        if not c.passed
    )
    return CaseResult(
        case_id=case_id,
        category=category,
        title=title,
        status=status,
        score=score,
        latency_ms=round(latency_ms, 2),
        checks=tuple(checks),
        diagnostics=diagnostics,
        mode=mode,
        metadata=dict(metadata or {}),
    )


def build_report(
    cases: Sequence[CaseResult],
    *,
    mode: EvalMode,
    model: str,
    git_sha: str,
) -> EvalReport:
    """Aggregate case results into category rollups and an ``EvalReport``."""
    by_cat: dict[str, list[CaseResult]] = {}
    for case in cases:
        by_cat.setdefault(case.category, []).append(case)

    ordered_cats = [c for c in CATEGORY_LABELS if c in by_cat]
    for c in by_cat:
        if c not in ordered_cats:
            ordered_cats.append(c)

    rollups: list[CategoryRollup] = []
    for cat in ordered_cats:
        rows = by_cat[cat]
        passed = sum(1 for r in rows if r.status == "pass")
        partial = sum(1 for r in rows if r.status == "partial")
        failed = sum(1 for r in rows if r.status in ("fail", "error"))
        avg_score = sum(r.score for r in rows) / len(rows) if rows else 0.0
        avg_lat = sum(r.latency_ms for r in rows) / len(rows) if rows else 0.0
        rollups.append(
            CategoryRollup(
                category=cat,
                label=CATEGORY_LABELS.get(cat, cat),
                cases=len(rows),
                passed=passed,
                partial=partial,
                failed=failed,
                avg_score=round(avg_score, 4),
                avg_latency_ms=round(avg_lat, 2),
            )
        )

    total = len(cases)
    total_passed = sum(1 for r in cases if r.status == "pass")
    total_partial = sum(1 for r in cases if r.status == "partial")
    total_failed = sum(1 for r in cases if r.status in ("fail", "error"))
    agg_score = sum(r.score for r in cases) / total if total else 0.0
    total_latency = sum(r.latency_ms for r in cases)

    return EvalReport(
        schema_version="kdna.harness_eval/1.0",
        mode=mode,
        model=model,
        git_sha=git_sha,
        timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        total_cases=total,
        passed=total_passed,
        partial=total_partial,
        failed=total_failed,
        aggregate_score=round(agg_score, 4),
        total_latency_ms=round(total_latency, 2),
        categories=tuple(rollups),
        cases=tuple(cases),
    )


def render_markdown(report: EvalReport) -> str:
    """Render an ``EvalReport`` as a concise Markdown summary table."""
    lines: list[str] = [
        "# KDNA Work Harness Evaluation Report",
        "",
        f"- **Mode**: `{report.mode}` (`{report.model}`)",
        f"- **Commit**: `{report.git_sha}`",
        f"- **Timestamp (UTC)**: `{report.timestamp_utc}`",
        (
            f"- **Aggregate Score**: **{report.aggregate_score:.4f}** "
            f"({report.passed} pass / {report.partial} partial / {report.failed} fail "
            f"across {report.total_cases} cases, {report.total_latency_ms:.1f} ms)"
        ),
        "",
        "## Category Rollups",
        "",
        "| Category | Cases | Pass | Partial | Fail | Avg Score | Avg Latency (ms) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for cat in report.categories:
        lines.append(
            f"| `{cat.category}` — {cat.label} | {cat.cases} | {cat.passed} | "
            f"{cat.partial} | {cat.failed} | {cat.avg_score:.4f} | {cat.avg_latency_ms:.1f} |"
        )
    lines.extend(
        [
            "",
            "## Case Breakdown",
            "",
            "| Case ID | Category | Status | Score | Latency (ms) | Diagnostics |",
            "| :--- | :--- | :---: | ---: | ---: | :--- |",
        ]
    )
    for case in report.cases:
        diag = "; ".join(case.diagnostics) if case.diagnostics else "all checks passed"
        diag = diag.replace("|", "\\|").replace("\n", " ")
        if len(diag) > 180:
            diag = diag[:177] + "..."
        lines.append(
            f"| `{case.case_id}` | `{case.category}` | `{case.status}` | "
            f"{case.score:.4f} | {case.latency_ms:.1f} | {diag} |"
        )
    lines.append("")
    return "\n".join(lines)
