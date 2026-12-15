"""Human-sovereign Stage A/B triage and fail-closed compilation for pure 0.6.0 drafts.

Invariants:
- 100% ``human_only`` sovereignty: ``auto_apply_allowed: False``,
  ``auto_sign_allowed: False``, ``action_authorized: False``.
- Both ``apply_human_triage_decisions`` and ``compile_crystallized_draft`` fail
  closed unless ``confirmed_by_human is True`` (strict bool).
- Triage construction, decision application, trace-check, structural validation,
  and binary compilation delegate to pinned ``@aikdna/kdna-cli`` (>=0.47.9).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..tools import kdna_native
from ._common import DRAFT_FORMAT, _call_cli_helper
from .lint_bridge import run_cli_trace_check, run_local_trace_check

_EXTRACT_MODULE = "./extract-trace.js"


def build_triage_packet(
    *,
    draft_doc: dict[str, Any],
    topics: list[dict[str, Any]],
    trace_check: dict[str, Any],
    authoring_notes: dict[str, Any],
    filtered_contradictions: list[dict[str, Any]],
    ingestion_summary: dict[str, Any],
    lang: str,
) -> dict[str, Any]:
    """Delegate Stage A/B human-sovereign triage packet construction to ``@aikdna/kdna-cli``."""
    payload = {
        "draftDoc": draft_doc,
        "topics": topics,
        "traceCheck": trace_check,
        "authoringNotes": authoring_notes,
        "filteredContradictions": filtered_contradictions,
        "ingestionSummary": ingestion_summary,
        "lang": lang,
    }
    res = _call_cli_helper(_EXTRACT_MODULE, "buildTriagePacket", [payload])
    if res.get("ok") is True and isinstance(res.get("result"), dict):
        return dict(res["result"])
    return {
        "schema": "kdna.triage-packet/0.1",
        "ok": False,
        "code": str(res.get("error") or "KDNA_CLI_TRACE_UNSUPPORTED"),
        "error": str(res.get("message") or "Bound kdna CLI does not support native triage packet generation."),
        "sovereignty": "human_only",
        "auto_apply_allowed": False,
        "auto_sign_allowed": False,
        "action_authorized": False,
        "requires_explicit_human_confirmation": True,
        "decision_options": ["adopt", "revise", "reject"],
    }


def apply_human_triage_decisions(
    crystallized: dict[str, Any],
    decisions: dict[str, dict[str, Any]],
    *,
    confirmed_by_human: bool = False,
) -> dict[str, Any]:
    """Apply explicit human Adopt / Revise / Reject decisions via ``@aikdna/kdna-cli``.

    Fail-closed: refuses unless ``confirmed_by_human is True`` (strict bool).
    Never writes or signs a ``.kdna`` file on its own.
    """
    if confirmed_by_human is not True:
        return {
            "ok": False,
            "code": "KDNA_HUMAN_CONFIRMATION_REQUIRED",
            "error": "Explicit human confirmation (`confirmed_by_human=True`) is required; auto-apply is forbidden.",
            "sovereignty": "human_only",
            "auto_apply_allowed": False,
            "action_authorized": False,
        }
    draft = crystallized.get("draft") if isinstance(crystallized, dict) else None
    if not isinstance(draft, dict) or draft.get("format") != DRAFT_FORMAT:
        return {"ok": False, "code": "KDNA_DRAFT_INVALID", "error": "Missing valid kdna.draft/1 document."}

    res = _call_cli_helper(
        _EXTRACT_MODULE,
        "applyHumanTriageDecisions",
        [crystallized, decisions if isinstance(decisions, dict) else {}, {"confirmedByHuman": True}],
    )
    if res.get("ok") is not True or not isinstance(res.get("result"), dict):
        return {
            "ok": False,
            "code": str(res.get("error") or "KDNA_CLI_TRACE_UNSUPPORTED"),
            "error": str(res.get("message") or "Bound kdna CLI does not support native human triage."),
            "sovereignty": "human_only",
            "auto_apply_allowed": False,
            "auto_sign_allowed": False,
            "action_authorized": False,
        }
    out = dict(res["result"])
    out["sovereignty"] = "human_only"
    out["auto_apply_allowed"] = False
    out["auto_sign_allowed"] = False
    out["action_authorized"] = False
    return out


def compile_crystallized_draft(
    draft_doc: dict[str, Any],
    output_path: str | Path,
    *,
    confirmed_by_human: bool = False,
    allow_warnings: bool = True,
    run_cli_lint: bool = False,
) -> dict[str, Any]:
    """Fail-closed compile of a human-confirmed pure 0.6.0 ``kdna.draft/1`` via pinned ``kdna-cli``."""
    if confirmed_by_human is not True:
        return {
            "ok": False,
            "code": "KDNA_HUMAN_CONFIRMATION_REQUIRED",
            "error": "Explicit human confirmation (`confirmed_by_human=True`) is required before compiling a .kdna asset.",
            "auto_apply_allowed": False,
            "action_authorized": False,
        }

    trace_check = run_local_trace_check(draft_doc, allow_read=True)
    if not trace_check["ok"] or (not allow_warnings and trace_check["warning_count"] > 0):
        return {
            "ok": False,
            "code": "KDNA_TRACE_CHECK_FAILED",
            "error": "Pre-compile trace-check gate rejected the draft.",
            "trace_check": trace_check,
            "action_authorized": False,
        }

    abs_out = Path(output_path).expanduser().resolve()
    abs_out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="kdna-trace-compile-") as td:
        draft_file = Path(td) / "draft.json"
        fd = os.open(draft_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(draft_doc, ensure_ascii=False, indent=2))

        val_in = kdna_native.validate_input(str(draft_file))
        if not val_in.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_VALIDATE_INPUT_FAILED",
                "error": "Pinned CLI validate-input rejected the draft.",
                "trace_check": trace_check,
                "validate_input": val_in,
                "action_authorized": False,
            }

        created = kdna_native.create(str(draft_file), str(abs_out), draft=True)
        if not created.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_CREATE_FAILED",
                "error": "Pinned CLI create --draft failed.",
                "trace_check": trace_check,
                "create": created,
                "action_authorized": False,
            }

        val_sys = kdna_native.validate(str(abs_out), system=True)
        cli_trace = run_cli_trace_check(abs_out, allow_read=True) if run_cli_lint else None
        return {
            "ok": bool(val_sys.get("ok")),
            "output_path": str(abs_out),
            "trace_check": trace_check,
            "validate_input": val_in,
            "create": created,
            "validate_system": val_sys,
            "cli_trace_check": cli_trace,
            "action_authorized": False,
        }
