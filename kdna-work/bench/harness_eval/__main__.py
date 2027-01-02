"""CLI entrypoint for ``python3 -m bench.harness_eval``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

# Ensure kdna-work package root is importable when invoked from repo root or kdna-work/.
_WORK_PKG_ROOT = Path(__file__).resolve().parents[2]
if str(_WORK_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_WORK_PKG_ROOT))

from bench.harness_eval.runner import run_eval
from bench.harness_eval.schema import render_markdown


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m bench.harness_eval",
        description="Reproducible offline (mock) and live evaluation suite for the KDNA Work agent harness.",
    )
    parser.add_argument(
        "--mode",
        choices=("mock", "live"),
        default="mock",
        help="Execution mode: deterministic offline 'mock' (default) or opt-in 'live' provider run.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Provider-prefixed model ID for --mode live (or set KDNA_HARNESS_EVAL_MODEL).",
    )
    parser.add_argument(
        "--category",
        action="append",
        dest="categories",
        default=None,
        help="Filter to one or more benchmark category keys (repeatable).",
    )
    parser.add_argument(
        "--case",
        action="append",
        dest="case_ids",
        default=None,
        help="Filter to one or more specific case IDs (repeatable).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Optional directory to write report.json and report.md.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print structured JSON report to stdout instead of Markdown summary.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = run_eval(
            mode=args.mode,
            model=args.model,
            categories=args.categories,
            case_ids=args.case_ids,
            output_dir=args.output_dir,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
