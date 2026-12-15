"""Pure-text trace ingestion delegates backed by ``@aikdna/kdna-cli`` (>=0.47.9).

Delegates Git diff/ADR extraction, PR review comment parsing, document redline
parsing, postmortem/feedback ingestion, and extra trace validation to the bound
native CLI's ``extract-trace`` implementation (single source of truth).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from ..kdna_studio_corpus import extract_feedback_history_corpus
from ._common import CODE_NON_TEXT_REJECTED, DRAFT_FORMAT, _call_cli_helper

_EXTRACT_MODULE = "./extract-trace.js"


def _helper_failure(res: dict[str, Any], default_key: str = "traces") -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "code": str(res.get("error") or "KDNA_CLI_TRACE_UNSUPPORTED"),
        "error": str(res.get("message") or "Bound kdna CLI does not support native trace extraction."),
        default_key: [],
        "rejected_non_text": [],
    }
    if res.get("versions"):
        out["versions"] = res["versions"]
    return out


def extract_git_diff_traces(
    repo_path: str | Path,
    *,
    max_commits: int = 20,
    max_patch_chars: int = 8_000,
    default_recorded_at: Optional[str] = None,
    since: Optional[str] = None,
    include_adrs: bool = True,
    _base_corpus: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Delegate read-only pure-text Git diff & ADR extraction to ``@aikdna/kdna-cli``."""
    root = str(Path(repo_path).expanduser().resolve())
    opts = {
        "maxCommits": int(max_commits or 20),
        "maxPatchChars": int(max_patch_chars or 8_000),
        "defaultRecordedAt": default_recorded_at,
        "since": since,
        "includeAdrs": bool(include_adrs),
    }
    res = _call_cli_helper(_EXTRACT_MODULE, "extractGitDiffTraces", [root, opts])
    if res.get("ok") is not True or not isinstance(res.get("result"), dict):
        return _helper_failure(res)
    out = dict(res["result"])
    if isinstance(_base_corpus, dict):
        out["corpus"] = _base_corpus
    return out


def parse_pr_review_comments(
    comments: list[dict[str, Any]] | str,
    *,
    default_recorded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Delegate PR review comment parsing to ``@aikdna/kdna-cli``."""
    res = _call_cli_helper(
        _EXTRACT_MODULE,
        "parsePrReviewComments",
        [comments, {"defaultRecordedAt": default_recorded_at}],
    )
    if res.get("ok") is not True or not isinstance(res.get("result"), dict):
        out = _helper_failure(res)
        out["open_questions"] = []
        return out
    return dict(res["result"])


def parse_document_redlines(
    redlines: list[dict[str, Any]] | str,
    *,
    default_recorded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Delegate before/after document redline parsing to ``@aikdna/kdna-cli``."""
    res = _call_cli_helper(
        _EXTRACT_MODULE,
        "parseDocumentRedlines",
        [redlines, {"defaultRecordedAt": default_recorded_at}],
    )
    if res.get("ok") is not True or not isinstance(res.get("result"), dict):
        return _helper_failure(res)
    return dict(res["result"])


def ingest_feedback_and_postmortem_traces(
    *,
    state_root: Optional[str | Path] = None,
    postmortems: Optional[list[dict[str, Any]] | str] = None,
    proposal_ids: Optional[list[str]] = None,
    asset_id: Optional[str] = None,
    default_recorded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Load persisted Work feedback proposals and delegate ingestion to ``@aikdna/kdna-cli``."""
    traces: list[dict[str, Any]] = []
    open_questions: list[dict[str, Any]] = []
    premises: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    opts = {"defaultRecordedAt": default_recorded_at}

    if state_root is not None:
        fb_items = extract_feedback_history_corpus(
            Path(state_root), proposal_ids=proposal_ids, asset_id=asset_id
        ).get("items") or []
        if fb_items:
            fb_res = _call_cli_helper(_EXTRACT_MODULE, "ingestFeedbackTraces", [fb_items, opts])
            if fb_res.get("ok") is not True or not isinstance(fb_res.get("result"), dict):
                out = _helper_failure(fb_res)
                out.update({"open_questions": [], "premises": []})
                return out
            fb_out = fb_res["result"]
            traces.extend(fb_out.get("traces") or [])
            rejected.extend(fb_out.get("rejected_non_text") or [])

    if postmortems is not None:
        pm_res = _call_cli_helper(_EXTRACT_MODULE, "ingestPostmortemTraces", [postmortems, opts])
        if pm_res.get("ok") is not True or not isinstance(pm_res.get("result"), dict):
            out = _helper_failure(pm_res)
            out.update({"open_questions": [], "premises": []})
            return out
        pm_out = pm_res["result"]
        traces.extend(pm_out.get("traces") or [])
        open_questions.extend(pm_out.get("open_questions") or [])
        premises.extend(pm_out.get("premises") or [])
        rejected.extend(pm_out.get("rejected_non_text") or [])

    return {
        "ok": True,
        "traces": traces,
        "open_questions": open_questions,
        "premises": premises,
        "rejected_non_text": rejected,
    }


def ingest_extra_traces(
    extra_traces: Optional[list[dict[str, Any]]],
    *,
    default_recorded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Delegate ad-hoc pure-text trace normalization to ``@aikdna/kdna-cli``."""
    res = _call_cli_helper(
        _EXTRACT_MODULE,
        "ingestExtraTraces",
        [list(extra_traces or []), {"defaultRecordedAt": default_recorded_at}],
    )
    if res.get("ok") is not True or not isinstance(res.get("result"), dict):
        return _helper_failure(res)
    return dict(res["result"])


__all__ = [
    "CODE_NON_TEXT_REJECTED",
    "DRAFT_FORMAT",
    "extract_git_diff_traces",
    "ingest_extra_traces",
    "ingest_feedback_and_postmortem_traces",
    "parse_document_redlines",
    "parse_pr_review_comments",
]
