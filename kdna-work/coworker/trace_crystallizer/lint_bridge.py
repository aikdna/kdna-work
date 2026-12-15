"""Thin lint bridge delegating all trace-check and stance/contradiction logic to ``@aikdna/kdna-cli``.

Zero duplicated stance, contradiction, platitude, or tokenization regexes remain
in Python: ``@aikdna/kdna-cli`` (>=0.47.9) ``lint --trace-check`` and
``lint-core.js`` are the single source of truth.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

from ..tools import kdna_native
from ._common import DRAFT_FORMAT, _call_cli_helper, _text

CODE_EXEMPLAR_PROSE_CONTRADICTION = "KDNA_LINT_EXEMPLAR_PROSE_CONTRADICTION"
CODE_EXEMPLAR_DEGENERATE_PAIR = "KDNA_LINT_EXEMPLAR_DEGENERATE_PAIR"
CODE_EXEMPLAR_MISSING_CONTRAST = "KDNA_LINT_EXEMPLAR_MISSING_CONTRAST"
CODE_UNBRAKED_PLATITUDE = "KDNA_LINT_UNBRAKED_PLATITUDE"
CODE_FORBIDDEN_EXTENSION = "KDNA_LINT_FORBIDDEN_EXTENSION"
CODE_OPEN_QUESTION_IN_RELATIONSHIP = "KDNA_LINT_OPEN_QUESTION_IN_RELATIONSHIP"
CODE_CLI_TRACE_CHECK_UNSUPPORTED = "KDNA_CLI_TRACE_CHECK_UNSUPPORTED"

_LINT_CORE_MODULE = "./lint-core.js"


def classify_stance(statement_text: str) -> dict[str, Any]:
    """Delegate deterministic stance polarity classification to ``@aikdna/kdna-cli/lint-core``."""
    res = _call_cli_helper(_LINT_CORE_MODULE, "classifyStance", [str(statement_text or "")])
    if res.get("ok") is True and isinstance(res.get("result"), dict):
        return dict(res["result"])
    return {
        "polarity": "neutral",
        "prohibit_markers": [],
        "allow_markers": [],
        "error": str(res.get("error") or CODE_CLI_TRACE_CHECK_UNSUPPORTED),
    }


def _normalize_parent_shape(parent: dict[str, Any]) -> dict[str, Any]:
    """Normalize structural parent dict shape (zero regexes) for ``lint-core.js``."""
    raw_b = parent.get("boundaries")
    b_list = raw_b if isinstance(raw_b, list) else ([raw_b] if raw_b is not None else [])
    boundaries = [
        ({"statement": item.strip(), "effect": "limit"} if isinstance(item, str) else {
            "statement": _text(item.get("statement")),
            "effect": _text(item.get("effect")) or "limit",
        })
        for item in b_list
        if (isinstance(item, str) and item.strip()) or (isinstance(item, dict) and _text(item.get("statement")))
    ]
    raw_m = parent.get("misuse")
    misuse = [
        (m.strip() if isinstance(m, str) else _text(m.get("statement")))
        for m in (raw_m if isinstance(raw_m, list) else [])
        if (isinstance(m, str) and m.strip()) or (isinstance(m, dict) and _text(m.get("statement")))
    ]
    return {
        "id": _text(parent.get("id")),
        "statement": _text(parent.get("statement")),
        "boundaries": boundaries,
        "misuse": misuse,
    }


def detect_exemplar_prose_contradiction(
    pair_or_example: dict[str, Any],
    parent: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Delegate exemplar-vs-parent contradiction check to ``@aikdna/kdna-cli/lint-core``."""
    if not isinstance(pair_or_example, dict) or not isinstance(parent, dict):
        return None
    res = _call_cli_helper(
        _LINT_CORE_MODULE,
        "detectExemplarProseContradiction",
        [pair_or_example, _normalize_parent_shape(parent)],
    )
    if res.get("ok") is True and isinstance(res.get("result"), dict):
        return dict(res["result"])
    return None


def run_local_trace_check(
    doc: dict[str, Any],
    *,
    allow_read: bool = True,
    open_question_ids: Optional[Iterable[str]] = None,
) -> dict[str, Any]:
    """Run pure Container 0.6.0 trace-check via bound ``@aikdna/kdna-cli/lint-core``."""
    opts: dict[str, Any] = {
        "checkPure060": True,
        "allowRead": bool(allow_read),
    }
    if open_question_ids is not None:
        opts["openQuestionIds"] = [str(x).strip() for x in open_question_ids if str(x).strip()]

    res = _call_cli_helper(_LINT_CORE_MODULE, "runTraceCheck", [doc, opts])
    if res.get("ok") is not True or not isinstance(res.get("result"), dict):
        return {
            "status": "errors",
            "ok": False,
            "code": str(res.get("error") or CODE_CLI_TRACE_CHECK_UNSUPPORTED),
            "error_count": 1,
            "warning_count": 0,
            "example_count": 0,
            "errors": [
                {
                    "code": str(res.get("error") or CODE_CLI_TRACE_CHECK_UNSUPPORTED),
                    "severity": "error",
                    "message": str(res.get("message") or "Bound kdna CLI does not support native trace-check."),
                }
            ],
            "warnings": [],
            "action_authorized": False,
            **({"versions": res["versions"]} if res.get("versions") else {}),
        }

    tc = dict(res["result"])
    error_count = int(tc.get("error_count") or 0)
    tc["ok"] = error_count == 0
    tc["action_authorized"] = False
    if res.get("versions"):
        tc["versions"] = res["versions"]
    return tc


def _parse_json_dict(raw: str) -> Optional[dict[str, Any]]:
    try:
        obj = json.loads(raw) if raw and raw.strip() else None
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def run_cli_trace_check(
    target: str | Path | dict[str, Any],
    *,
    allow_read: bool = True,
    fallback_to_local: bool = True,
    timeout: int = kdna_native.DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Delegate directly to native ``kdna lint <target> --trace-check --format json``."""
    temp_ctx: Optional[tempfile.TemporaryDirectory[str]] = None
    try:
        if isinstance(target, dict):
            temp_ctx = tempfile.TemporaryDirectory(prefix="kdna-trace-check-")
            target_path = Path(temp_ctx.name) / "draft.json"
            target_path.write_text(json.dumps(target, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            target_path = Path(target).expanduser().resolve()

        read_flag = ["--allow-read"] if allow_read else []
        run = kdna_native._run(
            ["lint", str(target_path), "--trace-check", "--format", "json", *read_flag],
            timeout=timeout,
        )
        parsed = _parse_json_dict(str(run.get("stdout") or ""))
        if parsed and isinstance(parsed.get("trace_check"), dict):
            tc = dict(parsed["trace_check"])
            tc.setdefault("ok", int(tc.get("error_count") or 0) == 0)
            return {
                "ok": int(tc.get("error_count") or 0) == 0,
                "cli_supported": True,
                "source": "cli",
                "exit_code": run.get("exit_code"),
                "trace_check": tc,
                "report": parsed,
                "versions": run.get("versions"),
                "action_authorized": False,
            }

        combined = f'{run.get("stdout") or ""}\n{run.get("stderr") or ""}'.lower()
        unsupported = any(
            tok in combined
            for tok in ("--trace-check", "unknown option", "unknown flag", "unexpected option")
        )
        cli_lint_run = (
            kdna_native._run(["lint", str(target_path), "--format", "json", *read_flag], timeout=timeout)
            if unsupported
            else None
        )
        cli_lint_report = (
            _parse_json_dict(str((cli_lint_run or {}).get("stdout") or "")) if cli_lint_run else None
        )
        return {
            "ok": False,
            "cli_supported": False,
            "source": "cli",
            "code": CODE_CLI_TRACE_CHECK_UNSUPPORTED if unsupported else "KDNA_CLI_LINT_FAILED",
            "message": (
                "Bound kdna CLI does not support `lint --trace-check` (requires >=0.47.9)."
                if unsupported
                else "CLI lint invocation failed."
            ),
            "cli_lint": cli_lint_report,
            "cli_exit_code": run.get("exit_code"),
            "stderr": str(run.get("stderr") or "")[:400],
            "versions": run.get("versions"),
            "action_authorized": False,
            "fallback_requested": bool(fallback_to_local),
        }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


__all__ = [
    "CODE_CLI_TRACE_CHECK_UNSUPPORTED",
    "CODE_EXEMPLAR_DEGENERATE_PAIR",
    "CODE_EXEMPLAR_MISSING_CONTRAST",
    "CODE_EXEMPLAR_PROSE_CONTRADICTION",
    "CODE_FORBIDDEN_EXTENSION",
    "CODE_OPEN_QUESTION_IN_RELATIONSHIP",
    "CODE_UNBRAKED_PLATITUDE",
    "DRAFT_FORMAT",
    "classify_stance",
    "detect_exemplar_prose_contradiction",
    "run_cli_trace_check",
    "run_local_trace_check",
]
