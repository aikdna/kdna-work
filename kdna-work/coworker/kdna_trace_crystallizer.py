"""Backward-compatible facade for ``coworker.trace_crystallizer``.

Re-exports the public Trace-First Taste Crystallization API from the modular
``coworker.trace_crystallizer`` package so existing callers continue working
unchanged.
"""

from __future__ import annotations

from .trace_crystallizer import (
    CODE_CLI_TRACE_CHECK_UNSUPPORTED,
    CODE_EXEMPLAR_DEGENERATE_PAIR,
    CODE_EXEMPLAR_MISSING_CONTRAST,
    CODE_EXEMPLAR_PROSE_CONTRADICTION,
    CODE_FORBIDDEN_EXTENSION,
    CODE_NON_TEXT_REJECTED,
    CODE_OPEN_QUESTION_IN_RELATIONSHIP,
    CODE_UNBRAKED_PLATITUDE,
    DRAFT_FORMAT,
    __all__,
    apply_human_triage_decisions,
    build_triage_packet,
    classify_stance,
    compile_crystallized_draft,
    crystallize_traces_to_draft,
    detect_exemplar_prose_contradiction,
    extract_git_diff_traces,
    ingest_extra_traces,
    ingest_feedback_and_postmortem_traces,
    parse_document_redlines,
    parse_pr_review_comments,
    run_cli_trace_check,
    run_local_trace_check,
)
