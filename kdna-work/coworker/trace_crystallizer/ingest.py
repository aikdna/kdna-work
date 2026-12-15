"""Pure-text trace ingestion for Trace-First Taste Crystallization.

Ingests local read-only engineering and editorial traces:
- Local Git diffs & ADRs (``shell=False``, ``-c core.fsmonitor=false``)
- PR review comments (structured dicts, suggestion blocks, or markdown)
- Before/after document redlines (structured, unified diff, or inline markup)
- Rank 1 persisted feedback overrides and structured postmortem records

Strictly rejects video/audio/image media types, binary file extensions, NUL
bytes, and embedded base64 data URIs.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Optional

from .. import kdna_studio_corpus as _corpus
from ..kdna_studio_corpus import (
    AUTHORITY_RANK_AUTHOR,
    AUTHORITY_RANK_FEEDBACK,
    assign_authority_rank,
    extract_feedback_history_corpus,
    extract_git_repo_corpus,
)
from ._common import (
    CODE_NON_TEXT_REJECTED,
    DRAFT_FORMAT,
    _BINARY_FILE_EXTENSIONS,
    _build_open_question_note,
    _check_pure_text_payload,
    _coerce_utc_iso,
    _first_question_or_line,
    _normalize_premise_note,
    _now_utc_iso,
    _sanitize_locator,
    _sha256_text,
    _slugify_id,
    _text,
    _today_ymd,
    _truncate_text,
)

_OPEN_QUESTION_CUE_RE = re.compile(
    r"(?:\b(?:open\s+question|unresolved|tbd|to\s+be\s+decided|still\s+debating|not\s+decided\s+yet|needs\s+decision|undecided)\b"
    r"|(?:未决|待定|存疑|尚未定论|待确认|待讨论))",
    re.IGNORECASE,
)
_DECLINED_CUE_RE = re.compile(
    r"(?:\b(?:explicitly\s+declined|declined\s+to\s+decide|out\s+of\s+scope\s+for\s+now|deferred\s+by)\b|(?:明确拒答|暂不表态|显式拒绝定论))",
    re.IGNORECASE,
)


def _make_trace_record(
    *, digest_seed: str, trace_kind: str, origin: str, authority_rank: int, title: str,
    source_ref: str, source_identity: str, recorded_at: str, context: str, before: str, after: str,
    rationale: str, raw_text: str, media_type: str, locator_note: str, trace_id: str = "",
    artifact_anchor: Optional[dict[str, Any]] = None, boundaries_hint: str = "",
    misuse_hint: Any = None, premise_hint: Any = None, focus_hint: str = "", statement_hint: str = "",
) -> dict[str, Any]:
    digest = _sha256_text(digest_seed)
    rec: dict[str, Any] = {
        "trace_id": trace_id or f"trace-{digest.split(':')[-1][:12]}",
        "trace_kind": trace_kind, "origin": origin, "authority_rank": authority_rank,
        "title": title, "source_ref": source_ref, "source_identity": _sanitize_locator(source_identity),
        "recorded_at": recorded_at, "context": context,
        "rejected_before": _truncate_text(before), "accepted_after": _truncate_text(after),
        "rationale": _truncate_text(rationale), "raw_text": raw_text,
        "artifact_anchor": artifact_anchor if isinstance(artifact_anchor, dict) else {
            "media_type": media_type or "text/plain", "digest": digest, "locator_note": _sanitize_locator(locator_note),
        },
        "boundaries_hint": boundaries_hint, "misuse_hint": misuse_hint if isinstance(misuse_hint, list) else [],
    }
    if isinstance(premise_hint, dict):
        rec["premise_hint"] = premise_hint
    if focus_hint:
        rec["focus_hint"] = focus_hint
    if statement_hint:
        rec["statement_hint"] = statement_hint
    return rec


def _parse_unified_diff_files(diff_text: str) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    cur_path, is_binary, removed, added, hunks = "", False, [], [], []

    def _flush() -> None:
        nonlocal cur_path, is_binary, removed, added, hunks
        if cur_path and not is_binary and (removed or added):
            files.append({"path": cur_path, "hunks": list(hunks), "removed": "\n".join(removed).strip(), "added": "\n".join(added).strip()})
        cur_path, is_binary, removed, added, hunks = "", False, [], [], []

    for line in (diff_text or "").splitlines():
        if line.startswith("diff --git "):
            _flush()
            m = re.match(r"^diff --git a/(.+?) b/(.+)$", line)
            cur_path = m.group(2).strip() if m else ""
            is_binary = Path(cur_path).suffix.lower() in _BINARY_FILE_EXTENSIONS
        elif line.startswith(("Binary files ", "GIT binary patch")):
            is_binary = True
        elif line.startswith(("--- ", "+++ ")):
            cand = re.sub(r"^[ab]/", "", line[4:].strip())
            if cand != "/dev/null" and (line.startswith("+++ ") or not cur_path):
                cur_path = cand
                is_binary = is_binary or Path(cur_path).suffix.lower() in _BINARY_FILE_EXTENSIONS
        elif is_binary:
            continue
        elif line.startswith("@@ "):
            hunks.append(line.strip())
        elif line.startswith("-") and not line.startswith("--- "):
            removed.append(line[1:])
        elif line.startswith("+") and not line.startswith("+++ "):
            added.append(line[1:])
    _flush()
    return files


def extract_git_diff_traces(
    repo_path: str | Path, *, max_commits: int = 20, max_patch_chars: int = 8_000,
    default_recorded_at: Optional[str] = None, _base_corpus: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Read-only pure-text Git diff trace extractor (``shell=False``, ``core.fsmonitor=false``)."""
    root = Path(repo_path).expanduser().resolve()
    base_corpus = (
        _base_corpus if isinstance(_base_corpus, dict)
        else extract_git_repo_corpus(root, include_commits=True, include_prs=True, include_adrs=True, max_commits=max_commits)
    )
    if not base_corpus.get("ok"):
        return base_corpus

    limit, rec_sep, field_sep = max(1, min(int(max_commits or 20), 60)), "\x1e", "\x1f"
    fmt = f"{rec_sep}%H{field_sep}%cI{field_sep}%an{field_sep}%s{field_sep}%b{field_sep}"
    try:
        diff_res = _corpus.subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), "log", f"-n{limit}",
             "--no-color", "--no-ext-diff", "--no-renames", "-p", "--unified=1", f"--format={fmt}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "code": "KDNA_GIT_DIFF_FAILED", "error": f"git diff log failed: {exc}"}

    traces, rejected, fallback_ts = [], [], _now_utc_iso(default_recorded_at)
    if diff_res.returncode == 0 and diff_res.stdout:
        for raw_rec in diff_res.stdout.split(rec_sep):
            parts = raw_rec.split(field_sep)
            if not raw_rec.strip() or len(parts) < 6:
                continue
            full_sha, short_sha = parts[0].strip(), parts[0].strip()[:10]
            recorded_at = _coerce_utc_iso(parts[1].strip(), fallback_ts)
            subject, body = parts[3].strip(), parts[4].strip()
            rationale = f"{subject}\n{body}".strip() if body else subject
            origin = "git_pr" if re.search(r"(?:Merge pull request #\d+|Reviewed-by:|PR #\d+|\(#\d+\))", rationale, re.IGNORECASE) else "git_commit"
            for pf in _parse_unified_diff_files(parts[5][:max_patch_chars]):
                rel_path = _sanitize_locator(pf["path"], fallback="diff-file")
                before, after = pf["removed"], pf["added"]
                err = _check_pure_text_payload(text=f"{before}\n{after}\n{rationale}", media_type="text/x-diff", path_hint=rel_path)
                if err:
                    rejected.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"git:{short_sha} {rel_path}", "reason": err})
                    continue
                if not before and not after:
                    continue
                raw_text = "\n".join(p for p in (f"Commit {short_sha} ({rel_path}): {subject}", body,
                                                 f"Before:\n{before}" if before else "", f"After:\n{after}" if after else "") if p)
                traces.append(_make_trace_record(
                    digest_seed=f"{full_sha}:{rel_path}:{before}\n---\n{after}", trace_kind="git_diff", origin=origin,
                    authority_rank=assign_authority_rank(origin=origin, ownership="works"),
                    title=f"Git Diff · {rel_path} ({short_sha})", source_ref=f"src:git-{short_sha}",
                    source_identity=f"git:{root.name}:{short_sha}:{rel_path}", recorded_at=recorded_at,
                    context=f"Git revision {short_sha} touching {rel_path}: {subject}", before=before, after=after,
                    rationale=rationale, raw_text=raw_text, media_type="text/x-diff", locator_note=f"git:{root.name}@{short_sha} {rel_path}",
                ))

    for item in base_corpus.get("items") or []:
        if item.get("origin") != "git_adr":
            continue
        body, title = _text(item.get("text")), _text(item.get("title")) or "ADR"
        err = _check_pure_text_payload(text=body, media_type="text/markdown")
        if err:
            rejected.append({"code": CODE_NON_TEXT_REJECTED, "locator": title, "reason": err})
            continue
        rel_name = Path(str(item.get("local_path") or title)).name
        traces.append(_make_trace_record(
            digest_seed=f"adr:{title}:{body}", trace_kind="git_adr", origin="git_adr", authority_rank=AUTHORITY_RANK_AUTHOR,
            title=title, source_ref=f"src:adr-{_slugify_id(rel_name, 'adr')}", source_identity=f"adr:{root.name}:{rel_name}",
            recorded_at=fallback_ts, context=f"Architecture decision record {rel_name}", before="", after="",
            rationale=body[:1600], raw_text=body, media_type="text/markdown", locator_note=f"adr:{root.name}/{rel_name}",
        ))
    return {"ok": True, "repo_name": root.name, "traces": traces, "rejected_non_text": rejected, "corpus": base_corpus}


def _extract_before_after_from_text(text: str) -> tuple[str, str, str]:
    raw = text or ""
    m = re.search(
        r"(?:^|\n)\s*(?:Before|Rejected|Old|原稿|改前)\s*[:：]\s*(.+?)\n+\s*(?:After|Accepted|New|定稿|改后)\s*[:：]\s*(.+?)"
        r"(?:\n+\s*(?:Why|Reason|Contrast|Note|原因|说明)\s*[:：]\s*(.+))?$",
        raw, re.DOTALL | re.IGNORECASE,
    )
    if m:
        return m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()
    for pat in (r"~~(.+?)~~\s*(?:->|=>|→)\s*(?:\*\*(.+?)\*\*|(.+?)(?:\n|$))", r"\[-(.+?)-\]\s*\{\+(.+?)\+\}"):
        ms = re.search(pat, raw, re.DOTALL)
        if ms:
            after = (ms.group(2) or (ms.group(3) if ms.lastindex and ms.lastindex >= 3 else "") or "").strip()
            return ms.group(1).strip(), after, (raw[: ms.start()] + "\n" + raw[ms.end() :]).strip()
    return "", "", raw.strip()


def parse_pr_review_comments(comments: list[dict[str, Any]] | str, *, default_recorded_at: Optional[str] = None) -> dict[str, Any]:
    """Parse structured or markdown PR review comments into pure-text trace records."""
    fallback_ts = _now_utc_iso(default_recorded_at)
    entries = (
        [{"id": f"pr-comment-{i}", "body": b.strip()} for i, b in enumerate(re.split(r"\n\s*---+\s*\n", comments), 1) if b.strip()]
        if isinstance(comments, str) else ([c for c in comments if isinstance(c, dict)] if isinstance(comments, list) else [])
    )
    traces, rejected, open_questions = [], [], []
    for idx, entry in enumerate(entries, 1):
        pr_id = _text(entry.get("pr_id") or entry.get("id") or f"pr-{idx}")
        rel_path = _sanitize_locator(str(entry.get("path") or entry.get("file") or f"pr/{pr_id}"))
        media_type = _text(entry.get("media_type")) or "text/markdown"
        body, diff_hunk = _text(entry.get("body") or entry.get("comment") or entry.get("text")), _text(entry.get("diff_hunk"))
        before = _text(entry.get("rejected_before") or entry.get("before"))
        after = _text(entry.get("accepted_after") or entry.get("after") or entry.get("suggestion"))
        contrast_note = _text(entry.get("contrast_note") or entry.get("reason"))
        combined = "\n".join(p for p in (body, diff_hunk, before, after, contrast_note) if p)

        err = _check_pure_text_payload(text=combined, media_type=media_type, path_hint=rel_path)
        if err:
            rejected.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"pr:{pr_id} {rel_path}", "reason": err})
            continue
        rationale = contrast_note or body
        if not before and not after:
            sug_m = re.search(r"```suggestion\s*\n(.*?)```", body, re.DOTALL | re.IGNORECASE)
            suggestion = sug_m.group(1).strip() if sug_m else ""
            parsed = _parse_unified_diff_files(f"--- a/{rel_path}\n+++ b/{rel_path}\n{diff_hunk}") if diff_hunk else []
            if suggestion and diff_hunk:
                before = (parsed[0]["removed"] or parsed[0]["added"]) if parsed else "\n".join(
                    (ln[1:] if ln.startswith(" ") else ln) for ln in diff_hunk.splitlines() if not ln.startswith("@@")
                ).strip()
                after = suggestion
                rationale = re.sub(r"```suggestion.*?```", "", body, flags=re.DOTALL | re.IGNORECASE).strip() or contrast_note
            elif parsed:
                before, after = parsed[0]["removed"], parsed[0]["added"]
            else:
                b_txt, a_txt, rem = _extract_before_after_from_text(body)
                if b_txt and a_txt:
                    before, after, rationale = b_txt, a_txt, (rem if rem and not contrast_note else rationale)

        recorded_at = _coerce_utc_iso(entry.get("created_at") or entry.get("recorded_at"), fallback_ts)
        source_ref = f"src:pr-{_slugify_id(pr_id, f'pr-{idx}')}"
        explicit_state = _text(entry.get("open_question_state") or entry.get("state")).lower()
        inferred = ("declined" if _DECLINED_CUE_RE.search(body) else "open") if (
            not before and not after and (_OPEN_QUESTION_CUE_RE.search(body) or _DECLINED_CUE_RE.search(body))
        ) else ""
        oq_state = explicit_state if explicit_state in ("open", "declined", "conflicted") else inferred
        if oq_state:
            oq = _build_open_question_note(
                raw_id=_text(entry.get("open_question_id")) or f"oq:pr-{_slugify_id(pr_id, str(idx))}",
                question=_text(entry.get("question")) or _first_question_or_line(body, fallback=f"Unresolved review question in {pr_id}"),
                state=oq_state, recorded_at=recorded_at, scope_note=_text(entry.get("scope_note")) or f"Raised during PR review {pr_id} ({rel_path})",
                source_refs=[source_ref], context_note=_text(entry.get("context_note")) or body[:320],
                declined_by=entry.get("declined_by") or _text(entry.get("reviewer") or entry.get("author") or "author"),
                declined_at=_coerce_utc_iso(entry.get("declined_at"), recorded_at), decline_note=_text(entry.get("decline_note")) or body[:320],
                conflicting_source_refs=entry.get("conflicting_source_refs"), conflict_summary=_text(entry.get("conflict_summary")) or body[:320],
            )
            if oq:
                open_questions.append(oq)
        if not combined:
            continue

        line_note = f":{entry['line']}" if isinstance(entry.get("line"), int) else ""
        traces.append(_make_trace_record(
            digest_seed=f"pr:{pr_id}:{rel_path}:{before}\n---\n{after}\n---\n{rationale}", trace_kind="pr_review", origin="git_pr",
            authority_rank=assign_authority_rank(origin="correction" if entry.get("is_author_override") else "git_pr", ownership="works", explicit_rank=entry.get("authority_rank")),
            title=_text(entry.get("title")) or f"PR Review · {pr_id} ({rel_path}{line_note})", source_ref=source_ref,
            source_identity=f"pr:{pr_id}:{rel_path}{line_note}", recorded_at=recorded_at,
            context=_text(entry.get("context")) or f"PR review on {pr_id} ({rel_path}{line_note})", before=before, after=after,
            rationale=rationale, raw_text=combined, media_type=media_type, locator_note=f"pr:{pr_id} {rel_path}{line_note}",
            boundaries_hint=_text(entry.get("boundaries")), misuse_hint=entry.get("misuse"), premise_hint=entry.get("premise"),
        ))
    return {"ok": True, "traces": traces, "open_questions": open_questions, "rejected_non_text": rejected}


def parse_document_redlines(redlines: list[dict[str, Any]] | str, *, default_recorded_at: Optional[str] = None) -> dict[str, Any]:
    """Parse before/after document redlines (structured dicts, unified diff, or inline markup)."""
    fallback_ts, entries = _now_utc_iso(default_recorded_at), []
    if isinstance(redlines, str):
        if "diff --git " in redlines or ("--- " in redlines and "+++ " in redlines):
            entries = [{"id": f"redline-diff-{i}", "path": pf["path"], "rejected_before": pf["removed"], "accepted_after": pf["added"],
                        "reason": f"Document redline in {pf['path']}"} for i, pf in enumerate(_parse_unified_diff_files(redlines), 1)]
        else:
            for i, blk in enumerate(re.split(r"\n\s*---+\s*\n", redlines), 1):
                if blk.strip():
                    b, a, rem = _extract_before_after_from_text(blk.strip())
                    entries.append({"id": f"redline-{i}", "rejected_before": b, "accepted_after": a, "reason": rem, "raw_text": blk.strip()})
    elif isinstance(redlines, list):
        entries = [r for r in redlines if isinstance(r, dict)]

    traces, rejected = [], []
    for idx, entry in enumerate(entries, 1):
        rid = _text(entry.get("id") or f"redline-{idx}")
        rel_path = _sanitize_locator(str(entry.get("path") or entry.get("document") or f"docs/{rid}.md"))
        media_type = _text(entry.get("media_type")) or "text/markdown"
        before, after = _text(entry.get("rejected_before") or entry.get("before")), _text(entry.get("accepted_after") or entry.get("after"))
        rationale = _text(entry.get("contrast_note") or entry.get("reason") or entry.get("comment") or entry.get("note"))
        raw_text = _text(entry.get("raw_text")) or "\n".join(p for p in (rationale, before, after) if p)
        err = _check_pure_text_payload(text=raw_text, media_type=media_type, path_hint=rel_path)
        if err:
            rejected.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"redline:{rid} {rel_path}", "reason": err})
            continue
        if not raw_text:
            continue
        traces.append(_make_trace_record(
            digest_seed=f"redline:{rid}:{rel_path}:{before}\n---\n{after}\n---\n{rationale}", trace_kind="doc_redline", origin="curated",
            authority_rank=assign_authority_rank(origin="curated", ownership="works", explicit_rank=entry.get("authority_rank") or AUTHORITY_RANK_AUTHOR),
            title=_text(entry.get("title")) or f"Document Redline · {rel_path}", source_ref=f"src:redline-{_slugify_id(rid, f'redline-{idx}')}",
            source_identity=f"redline:{rid}:{rel_path}", recorded_at=_coerce_utc_iso(entry.get("recorded_at"), fallback_ts),
            context=_text(entry.get("context")) or f"Editorial redline in {rel_path}", before=before, after=after,
            rationale=rationale, raw_text=raw_text, media_type=media_type, locator_note=f"redline:{rid} {rel_path}",
            boundaries_hint=_text(entry.get("boundaries")), misuse_hint=entry.get("misuse"), premise_hint=entry.get("premise"),
        ))
    return {"ok": True, "traces": traces, "rejected_non_text": rejected}


def ingest_feedback_and_postmortem_traces(
    *, state_root: Optional[str | Path] = None, postmortems: Optional[list[dict[str, Any]] | str] = None,
    proposal_ids: Optional[list[str]] = None, asset_id: Optional[str] = None, default_recorded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Ingest Rank 1 persisted feedback proposals + structured postmortem records."""
    fallback_ts = _now_utc_iso(default_recorded_at)
    traces, open_questions, premises, rejected = [], [], [], []

    if state_root is not None:
        for idx, item in enumerate(extract_feedback_history_corpus(Path(state_root), proposal_ids=proposal_ids, asset_id=asset_id).get("items") or [], 1):
            body = _text(item.get("text"))
            err = _check_pure_text_payload(text=body, media_type="text/plain")
            if err:
                rejected.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"feedback:{idx}", "reason": err})
                continue
            pid, fb_draft = _text(item.get("proposal_id")) or f"fb-{idx}", item.get("feedback_draft") if isinstance(item.get("feedback_draft"), dict) else {}
            b_txt, a_txt, _ = _extract_before_after_from_text(body)
            traces.append(_make_trace_record(
                digest_seed=f"feedback:{pid}:{body}", trace_kind="feedback", origin="feedback", authority_rank=AUTHORITY_RANK_FEEDBACK,
                title=_text(item.get("title")) or f"Live Correction · {pid[:8]}", source_ref=f"src:feedback-{_slugify_id(pid, str(idx))}",
                source_identity=f"feedback:{pid}", recorded_at=fallback_ts, context=f"Live author feedback override ({pid[:12]})",
                before=b_txt, after=a_txt, rationale=body, raw_text=body, media_type="text/plain", locator_note=f"feedback:{pid[:16]}",
                boundaries_hint=_text(fb_draft.get("boundaries")), misuse_hint=fb_draft.get("misuse"),
                focus_hint=_text(fb_draft.get("focus")), statement_hint=_text(fb_draft.get("statement")),
            ))

    pm_list = ([{"id": "postmortem-1", "summary": postmortems.strip()}] if isinstance(postmortems, str) and postmortems.strip()
               else ([p for p in postmortems if isinstance(p, dict)] if isinstance(postmortems, list) else []))
    for idx, pm in enumerate(pm_list, 1):
        pmid, media_type = _text(pm.get("id") or f"pm-{idx}"), _text(pm.get("media_type")) or "text/markdown"
        title = _text(pm.get("title")) or f"Postmortem · {pmid}"
        before = _text(pm.get("rejected_before") or pm.get("what_went_wrong") or pm.get("before"))
        after = _text(pm.get("accepted_after") or pm.get("fix") or pm.get("after"))
        lesson = _text(pm.get("lesson") or pm.get("guardrail") or pm.get("contrast_note") or pm.get("summary"))
        raw_text = "\n".join(p for p in (title, lesson, before, after) if p)
        err = _check_pure_text_payload(text=raw_text, media_type=media_type)
        if err:
            rejected.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"postmortem:{pmid}", "reason": err})
            continue
        if not raw_text:
            continue
        recorded_at, source_ref = _coerce_utc_iso(pm.get("recorded_at"), fallback_ts), f"src:pm-{_slugify_id(pmid, str(idx))}"
        origin = "correction" if pm.get("is_live_correction") else "curated"
        traces.append(_make_trace_record(
            digest_seed=f"pm:{pmid}:{raw_text}", trace_kind="postmortem", origin=origin,
            authority_rank=assign_authority_rank(origin=origin, ownership="works", explicit_rank=pm.get("authority_rank") or AUTHORITY_RANK_AUTHOR),
            title=title, source_ref=source_ref, source_identity=f"postmortem:{pmid}", recorded_at=recorded_at,
            context=_text(pm.get("context")) or f"Postmortem incident record {pmid}", before=before, after=after,
            rationale=lesson, raw_text=raw_text, media_type=media_type, locator_note=f"postmortem:{pmid}",
            boundaries_hint=_text(pm.get("boundaries") or pm.get("boundary")), misuse_hint=pm.get("misuse"),
        ))
        for oq_idx, raw_oq in enumerate(pm.get("open_questions") or [], 1):
            if isinstance(raw_oq, dict):
                oq = _build_open_question_note(
                    raw_id=_text(raw_oq.get("id")) or f"oq:{_slugify_id(pmid, str(idx))}-{oq_idx}",
                    question=_text(raw_oq.get("question")), state=_text(raw_oq.get("state") or "open").lower(),
                    recorded_at=_coerce_utc_iso(raw_oq.get("recorded_at"), recorded_at), scope_note=_text(raw_oq.get("scope_note")),
                    source_refs=raw_oq.get("source_refs") or [source_ref], context_note=_text(raw_oq.get("context_note")),
                    declined_by=raw_oq.get("declined_by"), declined_at=_coerce_utc_iso(raw_oq.get("declined_at"), recorded_at),
                    decline_note=_text(raw_oq.get("decline_note")), conflicting_source_refs=raw_oq.get("conflicting_source_refs"),
                    conflict_summary=_text(raw_oq.get("conflict_summary")), related_judgment_ids=raw_oq.get("related_judgment_ids"),
                )
                if oq:
                    open_questions.append(oq)
        for p_idx, raw_prem in enumerate(pm.get("premises") or [], 1):
            if isinstance(raw_prem, dict):
                prem = _normalize_premise_note(raw_prem, default_id=f"prem:{_slugify_id(pmid, str(idx))}-{p_idx}", default_as_of=_today_ymd(recorded_at))
                if prem:
                    premises.append(prem)
    return {"ok": True, "traces": traces, "open_questions": open_questions, "premises": premises, "rejected_non_text": rejected}


def ingest_extra_traces(extra_traces: Optional[list[dict[str, Any]]], *, default_recorded_at: Optional[str] = None) -> dict[str, Any]:
    """Validate and normalize ad-hoc pure-text trace records."""
    fallback_ts, traces, rejected = _now_utc_iso(default_recorded_at), [], []
    for idx, raw_t in enumerate(extra_traces or [], 1):
        if not isinstance(raw_t, dict):
            continue
        body, mt = _text(raw_t.get("raw_text") or raw_t.get("rationale") or raw_t.get("accepted_after")), _text(raw_t.get("media_type")) or "text/plain"
        before, after = _text(raw_t.get("rejected_before")), _text(raw_t.get("accepted_after"))
        combined = "\n".join(p for p in (body, before, after) if p)
        err = _check_pure_text_payload(text=combined, media_type=mt, path_hint=_text(raw_t.get("path")))
        if err:
            rejected.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"extra:{idx}", "reason": err})
            continue
        if not combined:
            continue
        traces.append(_make_trace_record(
            digest_seed=f"extra:{idx}:{body}", trace_id=_text(raw_t.get("trace_id")), trace_kind=_text(raw_t.get("trace_kind")) or "extra_trace",
            origin=_text(raw_t.get("origin")) or "record",
            authority_rank=assign_authority_rank(origin=raw_t.get("origin"), ownership=raw_t.get("ownership") or "works", explicit_rank=raw_t.get("authority_rank")),
            title=_text(raw_t.get("title")) or f"Trace {idx}", source_ref=_text(raw_t.get("source_ref")) or f"src:trace-{idx}",
            source_identity=_text(raw_t.get("source_identity")) or f"trace:{idx}", recorded_at=_coerce_utc_iso(raw_t.get("recorded_at"), fallback_ts),
            context=_text(raw_t.get("context")) or _text(raw_t.get("title")) or f"Trace {idx}", before=before, after=after,
            rationale=_text(raw_t.get("rationale")) or body, raw_text=body, media_type=mt, locator_note=f"trace:{idx}",
            artifact_anchor=raw_t.get("artifact_anchor"), boundaries_hint=_text(raw_t.get("boundaries")),
            misuse_hint=raw_t.get("misuse"), premise_hint=raw_t.get("premise"),
        ))
    return {"ok": True, "traces": traces, "rejected_non_text": rejected}
