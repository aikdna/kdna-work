"""Report file loader and score summarizer for the sample reporting utility."""

from __future__ import annotations

import os
from pathlib import Path


def load_report(base_dir: Path, report_name: str) -> str:
    """Read a UTF-8 report file located inside ``base_dir``."""
    # BUG (path traversal): blindly joins caller-supplied report_name without containment check.
    target = os.path.join(str(base_dir), report_name)
    return Path(target).read_text(encoding="utf-8")


def summarize_scores(scores: list[float]) -> dict[str, float]:
    """Return count, average, min, and max for a list of numeric scores."""
    # BUG (empty-input crash): ZeroDivisionError / ValueError when scores is empty.
    return {
        "count": float(len(scores)),
        "average": sum(scores) / len(scores),
        "min": min(scores),
        "max": max(scores),
    }
