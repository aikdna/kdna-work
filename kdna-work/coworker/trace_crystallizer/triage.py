"""Human-sovereign Stage A/B triage and fail-closed compilation for pure 0.6.0 drafts.

Invariants:
- 100% ``human_only`` sovereignty: ``auto_apply_allowed: False``,
  ``auto_sign_allowed: False``, ``action_authorized: False``.
- Both ``apply_human_triage_decisions`` and ``compile_crystallized_draft`` fail
  closed unless ``confirmed_by_human is True`` (strict bool).
- Compilation delegates structural validation and binary creation to pinned
  ``kdna-cli`` via ``kdna_native`` after passing pre-compile trace-check.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..kdna_studio_corpus import AUTHORITY_RANK_NOTES_TASKS, authority_label
from ..tools import kdna_native
from ._common import DRAFT_FORMAT, _text
from .lint_bridge import run_cli_trace_check, run_local_trace_check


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
    """Build a 100% human-sovereign Stage A/B triage packet (Adopt / Revise / Reject)."""
    judgments = draft_doc.get("judgments") or []
    open_questions = list(authoring_notes.get("open_questions") or [])
    additional_examples = list(authoring_notes.get("additional_examples") or [])
    premise_notes = list(authoring_notes.get("premise_notes") or [])

    topic_by_jid = {t["judgment_id"]: t for t in topics if t.get("judgment_id")}
    flagged_jids = {
        item.get("judgment_id")
        for item in [*(trace_check.get("errors") or []), *(trace_check.get("warnings") or [])]
        if item.get("judgment_id")
    }

    stage_a: list[dict[str, Any]] = []
    needs_decision: list[dict[str, Any]] = []
    ready_to_review: list[dict[str, Any]] = []
    example_count = 0

    for j in judgments:
        jid = j["id"]
        meta = topic_by_jid.get(jid, {})
        has_example = isinstance(j.get("example"), dict)
        if has_example:
            example_count += 1
        has_conflict = bool(meta.get("has_conflict"))
        is_flagged = jid in flagged_jids or has_conflict
        card = {
            "item_kind": "judgment",
            "judgment_id": jid,
            "focus": j["focus"],
            "statement": j["statement"],
            "highest_rank": meta.get("highest_rank", AUTHORITY_RANK_NOTES_TASKS),
            "authority_label": meta.get("authority_label") or authority_label(AUTHORITY_RANK_NOTES_TASKS, lang),
            "boundaries": j.get("boundaries") or "",
            "misuse": j.get("misuse") or [],
            "has_contrastive_example": has_example,
            "has_conflict": has_conflict,
            "conflict_summary": meta.get("conflict_summary") or "",
            "triage_status": "pending_human_review",
            "allowed_actions": ["adopt", "revise", "reject"],
        }
        stage_a.append(
            {
                "judgment_id": jid,
                "focus": j["focus"],
                "highest_rank": card["highest_rank"],
                "authority_label": card["authority_label"],
                "negative_guardrail_present": bool(j.get("boundaries") or j.get("misuse") or j.get("exceptions")),
                "has_contrastive_example": has_example,
                "has_conflict": has_conflict,
                "triage_status": "pending_human_review",
                "allowed_actions": ["adopt", "revise", "reject"],
            }
        )
        if is_flagged:
            reasons = [
                r
                for cond, r in ((has_conflict, "authority_conflict_note"), (jid in flagged_jids, "trace_check_diagnostic"))
                if cond
            ]
            needs_decision.append({**card, "attention_reasons": reasons})
        else:
            ready_to_review.append(card)

    for fc in filtered_contradictions:
        needs_decision.append(
            {
                "item_kind": "filtered_example_candidate",
                "candidate_id": fc.get("id"),
                "judgment_id": fc.get("judgment_id"),
                "reason": fc.get("contradiction_reason"),
                "rejected_before": fc.get("rejected_before"),
                "accepted_after": fc.get("accepted_after"),
                "contrast_note": fc.get("contrast_note"),
                "triage_status": "pending_human_review",
                "allowed_actions": ["adopt", "revise", "reject"],
            }
        )

    oq_cards: list[dict[str, Any]] = []
    for oq in open_questions:
        oq_card = {
            "item_kind": "open_question",
            "open_question_id": oq["id"],
            "question": oq["question"],
            "state": oq["state"],
            "basis_kind": oq["basis"]["kind"],
            "related_judgment_ids": oq.get("related_judgment_ids") or [],
            "excluded_from_relationships": True,
            "triage_status": "pending_human_review",
            "allowed_actions": ["adopt", "revise", "reject"],
        }
        oq_cards.append(oq_card)
        needs_decision.append({**oq_card, "attention_reasons": [f"open_question_{oq['state']}"]})

    premise_cards = [
        {
            "item_kind": "premise_note",
            "premise_id": p["id"],
            "judgment_id": p["judgment_id"],
            "premise": p["premise"],
            "as_of": p["as_of"],
            "verify_hint": p["verify_hint"],
            "stale_behavior": p["stale_behavior"],
            "triage_status": "pending_human_review",
            "allowed_actions": ["adopt", "revise", "reject"],
        }
        for p in premise_notes
    ]

    return {
        "schema": "kdna.triage-packet/0.1",
        "sovereignty": "human_only",
        "auto_apply_allowed": False,
        "auto_sign_allowed": False,
        "action_authorized": False,
        "requires_explicit_human_confirmation": True,
        "decision_options": ["adopt", "revise", "reject"],
        "stage_a": stage_a,
        "stage_b": {
            "needs_decision": needs_decision,
            "ready_to_review": ready_to_review,
            "open_questions": oq_cards,
            "additional_examples": additional_examples,
            "premise_notes": premise_cards,
            "summary": {
                "total_traces": ingestion_summary["accepted_count"] + ingestion_summary["rejected_non_text_count"],
                "pure_text_traces": ingestion_summary["accepted_count"],
                "rejected_non_text_traces": ingestion_summary["rejected_non_text_count"],
                "judgment_count": len(judgments),
                "example_count": example_count,
                "additional_example_count": len(additional_examples),
                "open_question_count": len(open_questions),
                "premise_note_count": len(premise_notes),
                "needs_decision_count": len(needs_decision),
                "ready_to_review_count": len(ready_to_review),
                "trace_check_status": trace_check["status"],
            },
        },
    }


def apply_human_triage_decisions(
    crystallized: dict[str, Any],
    decisions: dict[str, dict[str, Any]],
    *,
    confirmed_by_human: bool = False,
) -> dict[str, Any]:
    """Apply explicit human Adopt / Revise / Reject decisions to a crystallized 0.6.0 draft.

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

    updated = copy.deepcopy(draft)
    notes = copy.deepcopy(crystallized.get("authoring_notes") or {}) if isinstance(crystallized, dict) else {}
    kept_judgments: list[dict[str, Any]] = []
    decision_log: list[dict[str, Any]] = []

    for j in updated.get("judgments") or []:
        jid = j["id"]
        dec = decisions.get(jid) if isinstance(decisions, dict) else None
        action = _text(dec.get("action")).lower() if isinstance(dec, dict) else "adopt"
        if action not in ("adopt", "revise", "reject"):
            return {
                "ok": False,
                "code": "KDNA_TRIAGE_ACTION_INVALID",
                "error": f'Invalid triage action "{action}" for {jid}; allowed: adopt, revise, reject.',
            }
        decision_log.append({"id": jid, "action": action})
        if action == "reject":
            continue
        if action == "revise" and isinstance(dec, dict):
            for field in ("focus", "statement", "applies_when", "boundaries"):
                if _text(dec.get(field)):
                    j[field] = _text(dec[field])
                    if field == "statement" and j.get("form") == "rule":
                        j["formation_rule"] = j[field]
            if isinstance(dec.get("misuse"), list):
                j["misuse"] = [str(x).strip() for x in dec["misuse"] if isinstance(x, str) and x.strip()]
            if dec.get("drop_example") is True:
                j.pop("example", None)
            elif isinstance(dec.get("example"), dict):
                j["example"] = {**(j.get("example") or {}), **dec["example"]}
        kept_judgments.append(j)

    if not kept_judgments:
        return {
            "ok": False,
            "code": "KDNA_TRIAGE_ZERO_JUDGMENTS",
            "error": "At least one judgment must be adopted or revised; KDNA assets cannot have zero judgments.",
            "decisions": decision_log,
        }

    updated["judgments"] = kept_judgments
    kept_jids = {j["id"] for j in kept_judgments}
    if updated.get("highest_question") not in {j["focus"] for j in kept_judgments}:
        updated["highest_question"] = kept_judgments[0]["focus"]

    # Triage authoring notes (open questions, premise notes, additional examples) without touching asset.extensions
    kept_oqs: list[dict[str, Any]] = []
    for oq in notes.get("open_questions") or []:
        if not isinstance(oq, dict):
            continue
        oid = oq.get("id")
        dec = decisions.get(oid) if isinstance(decisions, dict) and isinstance(oid, str) else None
        action = _text(dec.get("action")).lower() if isinstance(dec, dict) else "adopt"
        if action == "reject":
            decision_log.append({"id": oid, "action": "reject"})
            continue
        if action == "revise" and isinstance(dec, dict) and isinstance(dec.get("patch"), dict):
            oq.update(dec["patch"])
        if dec is not None:
            decision_log.append({"id": oid, "action": action})
        if "related_judgment_ids" in oq:
            rel = [r for r in (oq.get("related_judgment_ids") or []) if r in kept_jids]
            if rel:
                oq["related_judgment_ids"] = rel
            else:
                oq.pop("related_judgment_ids", None)
        kept_oqs.append(oq)

    kept_prems = [
        p
        for p in (notes.get("premise_notes") or [])
        if isinstance(p, dict)
        and p.get("judgment_id") in kept_jids
        and _text((decisions.get(p.get("id")) or {}).get("action") if isinstance(decisions, dict) else "").lower() != "reject"
    ]
    kept_extra_ex = [
        ex
        for ex in (notes.get("additional_examples") or [])
        if isinstance(ex, dict) and ex.get("judgment_id") in kept_jids
    ]
    updated_notes = {
        "open_questions": kept_oqs,
        "additional_examples": kept_extra_ex,
        "premise_notes": kept_prems,
    }

    trace_check = run_local_trace_check(
        updated,
        allow_read=True,
        open_question_ids=[o["id"] for o in kept_oqs if isinstance(o.get("id"), str)],
    )
    return {
        "ok": trace_check["ok"],
        "sovereignty": "human_only",
        "auto_apply_allowed": False,
        "auto_sign_allowed": False,
        "action_authorized": False,
        "draft": updated,
        "authoring_notes": updated_notes,
        "trace_check": trace_check,
        "decisions": decision_log,
    }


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
        cli_trace = run_cli_trace_check(abs_out, allow_read=True, fallback_to_local=True) if run_cli_lint else None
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
