"""Trace-First Taste Crystallization delegating directly to native ``kdna extract-trace``.

All pure-text trace ingestion, authority-rank conflict reduction, negative-first
guardrail distillation, native Container 0.6.0 contrastive example emission,
in-process ``runTraceCheck`` linting, and human-only Stage A/B triage packet
construction run inside the pinned ``@aikdna/kdna-cli`` (>=0.47.9) binary.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from ..kdna_studio_corpus import extract_feedback_history_corpus
from ..tools import kdna_native
from ._common import _text


def _split_pr_comments_str(raw: str) -> list[dict[str, Any]]:
    return [
        {"id": f"pr-comment-{idx}", "body": block.strip()}
        for idx, block in enumerate(re.split(r"\n\s*---+\s*\n", raw), 1)
        if block.strip()
    ]


def crystallize_traces_to_draft(
    *,
    repo_paths: Optional[list[str | Path]] = None,
    pr_review_comments: Optional[list[dict[str, Any]] | str] = None,
    document_redlines: Optional[list[dict[str, Any]] | str] = None,
    feedback_state_root: Optional[str | Path] = None,
    postmortems: Optional[list[dict[str, Any]] | str] = None,
    extra_traces: Optional[list[dict[str, Any]]] = None,
    explicit_open_questions: Optional[list[dict[str, Any]]] = None,
    explicit_premises: Optional[list[dict[str, Any]]] = None,
    asset_id: Optional[str] = None,
    title: str = "Trace-Crystallized Taste Standards",
    summary: str = "",
    domain: str = "engineering-taste",
    language: str = "en",
    version: str = "0.1.0",
    author_name: str = "Author",
    max_commits_per_repo: int = 20,
    max_exemplars_per_judgment: int = 3,
    max_judgments: Optional[int] = None,
    now: Optional[str] = None,
    timeout: int = kdna_native.DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Crystallize pure-text traces via native ``kdna extract-trace --input - --format json``."""
    request: dict[str, Any] = {
        "title": title,
        "domain": domain,
        "language": language,
        "version": version,
        "author_name": author_name,
        "max_commits_per_repo": int(max_commits_per_repo or 20),
        "max_exemplars_per_judgment": int(max_exemplars_per_judgment or 3),
    }
    if asset_id is not None:
        request["asset_id"] = asset_id
    if _text(summary):
        request["summary"] = _text(summary)
    if now is not None:
        request["now"] = now
    if isinstance(max_judgments, int) and not isinstance(max_judgments, bool) and max_judgments > 0:
        request["max_judgments"] = max_judgments

    if repo_paths:
        request["repo_paths"] = [str(Path(rp).expanduser().resolve()) for rp in repo_paths]
    if pr_review_comments is not None:
        request["pr_review_comments"] = (
            _split_pr_comments_str(pr_review_comments)
            if isinstance(pr_review_comments, str)
            else pr_review_comments
        )
    if document_redlines is not None:
        request["document_redlines"] = document_redlines
    if feedback_state_root is not None:
        fb = extract_feedback_history_corpus(Path(feedback_state_root))
        fb_items = fb.get("items") or []
        if fb_items:
            request["feedback_traces"] = fb_items
    if postmortems is not None:
        request["postmortems"] = postmortems
    if extra_traces:
        request["extra_traces"] = extra_traces
    if explicit_open_questions:
        request["explicit_open_questions"] = explicit_open_questions
    if explicit_premises:
        request["explicit_premises"] = explicit_premises

    cli_res = kdna_native.extract_trace(request=request, format="json", timeout=timeout)
    payload = cli_res.get("result") if isinstance(cli_res.get("result"), dict) else None

    if cli_res.get("ok") is not True or payload is None:
        if isinstance(payload, dict):
            refused = dict(payload)
            refused["ok"] = False
            refused.setdefault("sovereignty", "human_only")
            refused.setdefault("auto_apply_allowed", False)
            refused.setdefault("auto_sign_allowed", False)
            refused.setdefault("action_authorized", False)
            if cli_res.get("versions"):
                refused["versions"] = cli_res["versions"]
            return refused
        return {
            "ok": False,
            "code": str(cli_res.get("error") or "KDNA_EXTRACT_TRACE_FAILED"),
            "error": str(cli_res.get("message") or "kdna extract-trace failed."),
            "sovereignty": "human_only",
            "auto_apply_allowed": False,
            "auto_sign_allowed": False,
            "action_authorized": False,
            "rejected_non_text": [],
            **({"versions": cli_res["versions"]} if cli_res.get("versions") else {}),
        }

    triage_packet = payload.get("triage") if isinstance(payload.get("triage"), dict) else {}
    raw_ingestion = payload.get("ingestion") if isinstance(payload.get("ingestion"), dict) else {}
    accepted_traces = payload.get("traces") if isinstance(payload.get("traces"), list) else []
    rejected_non_text = (
        payload.get("rejected_non_text") if isinstance(payload.get("rejected_non_text"), list) else []
    )
    ingestion_summary = {
        **raw_ingestion,
        "accepted_count": int(raw_ingestion.get("accepted_count", len(accepted_traces))),
        "rejected_non_text_count": int(raw_ingestion.get("rejected_non_text_count", len(rejected_non_text))),
        "counts_by_kind": raw_ingestion.get("counts_by_kind") or {},
        "accepted_traces": accepted_traces,
        "rejected_non_text": rejected_non_text,
    }

    return {
        "ok": True,
        "status": payload.get("status") or "extracted",
        "schema": payload.get("schema") or "kdna.trace-crystallization/1",
        "sovereignty": "human_only",
        "auto_apply_allowed": False,
        "auto_sign_allowed": False,
        "action_authorized": False,
        "draft": payload["draft"],
        "authoring_notes": payload.get("authoring_notes") or {},
        "trace_check": payload.get("trace_check") or {},
        "triage": triage_packet,
        "triage_packet": triage_packet,
        "ingestion": ingestion_summary,
        "filtered_contradictory_pairs": payload.get("filtered_contradictory_pairs") or [],
        "summary": payload.get("summary") or {},
        **({"versions": cli_res["versions"]} if cli_res.get("versions") else {}),
    }
