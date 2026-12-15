"""Negative-first taste distillation into pure Container 0.6.0 ``kdna.draft/1``.

Distills pure-text traces into:
- Negative-first judgments (``boundaries``, ``misuse``, ``exceptions`` prioritized
  ahead of positive phrasing so platitudes cannot slip through);
- Native Container 0.6.0 contrastive before/after taste samples via ``judgment.example``
  (compiled into ``payload.examples[]`` — zero experimental extensions);
- Unresolved open tensions (``open | declined | conflicted``) and optional passive
  premise notes isolated in ``authoring_notes`` and Stage A/B human triage
  (never placed in ``relationships[]`` and never emitted as ``asset.extensions``).
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Optional

from ..kdna_studio_corpus import AUTHORITY_RANK_NOTES_TASKS, reduce_claims_by_authority
from ._common import (
    DRAFT_FORMAT,
    _DIGEST_RE,
    _FORBIDDEN_MEDIA_TYPE_RE,
    _PLACEHOLDER_TEXT_RE,
    _build_open_question_note,
    _coerce_utc_iso,
    _meaningful_char_count,
    _normalize_for_compare,
    _normalize_premise_note,
    _now_utc_iso,
    _sanitize_locator,
    _slugify_id,
    _text,
    _today_ymd,
    _truncate_text,
)
from .ingest import (
    extract_git_diff_traces,
    ingest_extra_traces,
    ingest_feedback_and_postmortem_traces,
    parse_document_redlines,
    parse_pr_review_comments,
)
from .lint_bridge import _normalize_judgment_for_trace, detect_exemplar_prose_contradiction, run_local_trace_check
from .triage import build_triage_packet

_NEGATIVE_GUARDRAIL_CUE_RE = re.compile(
    r"(?:\b(?:never|do\s+not|don't|must\s+not|avoid|forbid|prohibit|ban|stop|reject|anti-?pattern|misuse|"
    r"boundary|limit|except|unless|instead\s+of|rather\s+than|fail[- ]closed)\b"
    r"|(?:严禁|禁止|不得|不要|绝不|避免|切忌|反例|误用|边界|例外|除非|而不是|宁可))",
    re.IGNORECASE,
)


def _extract_negative_guardrails_from_trace(trace: dict[str, Any], lang: str) -> dict[str, Any]:
    """Prioritize concrete boundaries, misuse warnings, and exceptions before positive prose."""
    zh = _text(lang).lower().startswith("zh")
    rationale, before, after, raw = _text(trace.get("rationale")), _text(trace.get("rejected_before")), _text(trace.get("accepted_after")), _text(trace.get("raw_text"))
    sentences = [s.strip() for s in re.split(r"(?<=[。！？.!?\n])\s*", rationale or raw) if s and len(s.strip()) >= 6]
    boundaries_parts = [_text(trace.get("boundaries_hint"))] if _text(trace.get("boundaries_hint")) else []
    misuse_parts = [str(m).strip() for m in (trace.get("misuse_hint") or []) if isinstance(m, str) and m.strip()]
    exceptions: list[dict[str, Any]] = []
    primary_statement = _text(trace.get("statement_hint"))

    for sent in sentences:
        low = sent.lower()
        if any(k in low for k in ("unless", "except", "除非", "除了", "例外")):
            m_exc = re.search(r"(?:unless|except|除非|除了|例外).*", sent, re.IGNORECASE)
            if m_exc:
                cond = _truncate_text(m_exc.group(0).strip(), 180)
                if cond and not any(e.get("when") == cond for e in exceptions):
                    exceptions.append({"when": cond, "statement": cond, "then": "waive"})
        if any(k in low for k in ("boundary:", "limit:", "only when", "not applicable", "边界", "仅适用于", "不适用")):
            cleaned_b = re.sub(r"^(?:boundary|limit|边界|适用边界)\s*[:：]\s*", "", sent, flags=re.IGNORECASE).strip()
            if cleaned_b and cleaned_b not in boundaries_parts:
                boundaries_parts.append(_truncate_text(cleaned_b, 220))
        if _NEGATIVE_GUARDRAIL_CUE_RE.search(sent):
            primary_statement = primary_statement or _truncate_text(sent, 260)
            if any(k in low for k in ("misuse", "anti-pattern", "never ", "do not ", "avoid ", "严禁", "禁止", "不要", "误用", "反例")):
                if sent not in misuse_parts and len(misuse_parts) < 3:
                    misuse_parts.append(_truncate_text(sent, 220))

    if not primary_statement:
        if rationale:
            primary_statement = _truncate_text(sentences[0] if sentences else rationale, 260)
        elif before and after:
            primary_statement = (f"改用「{_truncate_text(after, 70)}」，避免沿用「{_truncate_text(before, 70)}」。" if zh
                                 else f"Prefer '{_truncate_text(after, 70)}' instead of rejected pattern '{_truncate_text(before, 70)}'.")
        else:
            primary_statement = _truncate_text(raw, 260)

    if before and not misuse_parts:
        first_before = _truncate_text(" ".join(before.splitlines()[:2]).strip(), 140)
        if first_before:
            misuse_parts.append(f"禁止保留被退回写法：{first_before}" if zh else f"Avoid reverting to rejected pattern: {first_before}")

    if not boundaries_parts:
        ctx = _text(trace.get("context")) or _text(trace.get("title"))
        boundaries_parts.append(
            f"仅适用于与「{_truncate_text(ctx, 80)}」同类决策场景；不替代显式合规底线。" if zh
            else f"Applies strictly to decisions matching '{_truncate_text(ctx, 80)}'; does not override explicit security or compliance floors."
        )

    title_head = re.sub(r"^(?:Git Diff|PR Review|Document Redline|Postmortem|Live Correction|ADR)\s*[·:-]\s*", "", _text(trace.get("title")))
    focus = _text(trace.get("focus_hint"))
    if not focus:
        if zh:
            focus = f"处理「{_truncate_text(re.sub(r'[，。；！？：:]+.*$', '', title_head or primary_statement), 18)}」时应守住什么边界？"
        else:
            focus = f"What guardrail governs {' '.join(re.findall(r'[A-Za-z0-9._-]+', title_head or primary_statement)[:5]) or 'this change'}?"

    return {
        "focus": focus, "statement": primary_statement,
        "form": "rule" if _NEGATIVE_GUARDRAIL_CUE_RE.search(primary_statement) else "conclusion",
        "boundaries": ("；".join(boundaries_parts) if zh else "; ".join(boundaries_parts)),
        "exceptions": exceptions, "misuse": misuse_parts[:3],
    }


def _build_contrast_note(trace: dict[str, Any], lang: str) -> str:
    zh, rationale = _text(lang).lower().startswith("zh"), _text(trace.get("rationale"))
    if rationale and not _PLACEHOLDER_TEXT_RE.match(rationale) and _meaningful_char_count(rationale) >= 12:
        return _truncate_text(rationale, 600)
    b, a = _truncate_text(_text(trace.get("rejected_before")), 100), _truncate_text(_text(trace.get("accepted_after")), 100)
    ctx = _truncate_text(_text(trace.get("context") or trace.get("title")), 100)
    return (f"在「{ctx}」中淘汰「{b}」，改用「{a}」以守住负向边界并减少误用。" if zh
            else f"In {ctx}, replaced rejected pattern ({b}) with accepted form ({a}) to preserve the guardrail.")


def _build_native_example(trace: dict[str, Any], contrast_note: str, lang: str) -> dict[str, str]:
    """Build a pure Container 0.6.0 ``kdna.draft/1`` judgment ``example`` representing a before/after pair."""
    zh = _text(lang).lower().startswith("zh")
    ctx = _truncate_text(_text(trace.get("context")) or _text(trace.get("title")) or "Observed trace", 320)
    anchor = trace.get("artifact_anchor") if isinstance(trace.get("artifact_anchor"), dict) else {}
    locator, digest = _sanitize_locator(_text(anchor.get("locator_note")), fallback=""), _text(anchor.get("digest"))
    if locator and _DIGEST_RE.match(digest) and not _FORBIDDEN_MEDIA_TYPE_RE.match(_text(anchor.get("media_type")) or "text/plain"):
        ctx = f"{ctx} [trace: {locator}, {digest[:19]}]"
    return {
        "summary": _truncate_text(_text(trace.get("title")) or ctx, 120),
        "context": _truncate_text(ctx, 480),
        "input": f"{'改前（退回写法）：' if zh else 'Rejected before: '}{_truncate_text(_text(trace.get('rejected_before')), 1200)}",
        "application": _truncate_text(contrast_note, 600),
        "result": f"{'改后（采用写法）：' if zh else 'Accepted after: '}{_truncate_text(_text(trace.get('accepted_after')), 1200)}",
    }


def _collect_inputs(
    *, repo_paths: Optional[list[str | Path]], pr_review_comments: Optional[list[dict[str, Any]] | str],
    document_redlines: Optional[list[dict[str, Any]] | str], feedback_state_root: Optional[str | Path],
    postmortems: Optional[list[dict[str, Any]] | str], extra_traces: Optional[list[dict[str, Any]]],
    explicit_open_questions: Optional[list[dict[str, Any]]], explicit_premises: Optional[list[dict[str, Any]]],
    max_commits_per_repo: int, timestamp: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    traces, rejected, open_qs, prems = [], [], [], []
    for rp in repo_paths or []:
        out = extract_git_diff_traces(rp, max_commits=max_commits_per_repo, default_recorded_at=timestamp)
        if out.get("ok"):
            traces.extend(out.get("traces") or [])
            rejected.extend(out.get("rejected_non_text") or [])
    if pr_review_comments is not None:
        out = parse_pr_review_comments(pr_review_comments, default_recorded_at=timestamp)
        traces.extend(out["traces"]); open_qs.extend(out["open_questions"]); rejected.extend(out["rejected_non_text"])
    if document_redlines is not None:
        out = parse_document_redlines(document_redlines, default_recorded_at=timestamp)
        traces.extend(out["traces"]); rejected.extend(out["rejected_non_text"])
    if feedback_state_root is not None or postmortems is not None:
        out = ingest_feedback_and_postmortem_traces(state_root=feedback_state_root, postmortems=postmortems, default_recorded_at=timestamp)
        traces.extend(out["traces"]); open_qs.extend(out["open_questions"]); prems.extend(out["premises"]); rejected.extend(out["rejected_non_text"])
    if extra_traces:
        out = ingest_extra_traces(extra_traces, default_recorded_at=timestamp)
        traces.extend(out["traces"]); rejected.extend(out["rejected_non_text"])
    for idx, raw_oq in enumerate(explicit_open_questions or [], 1):
        if isinstance(raw_oq, dict):
            bi = raw_oq.get("basis") if isinstance(raw_oq.get("basis"), dict) else {}
            oq = _build_open_question_note(
                raw_id=_text(raw_oq.get("id")) or f"oq:explicit-{idx}", question=_text(raw_oq.get("question")),
                state=_text(raw_oq.get("state") or bi.get("kind") or "open").lower(), recorded_at=_coerce_utc_iso(raw_oq.get("recorded_at"), timestamp),
                scope_note=_text(raw_oq.get("scope_note")), source_refs=bi.get("source_refs") or raw_oq.get("source_refs"),
                context_note=_text(bi.get("context_note") or raw_oq.get("context_note")), declined_by=bi.get("declined_by") or raw_oq.get("declined_by"),
                declined_at=bi.get("declined_at") or raw_oq.get("declined_at"), decline_note=_text(bi.get("decline_note") or raw_oq.get("decline_note")),
                conflicting_source_refs=bi.get("conflicting_source_refs") or raw_oq.get("conflicting_source_refs"),
                conflict_summary=_text(bi.get("conflict_summary") or raw_oq.get("conflict_summary")), related_judgment_ids=raw_oq.get("related_judgment_ids"),
            )
            if oq:
                open_qs.append(oq)
    for idx, raw_prem in enumerate(explicit_premises or [], 1):
        if isinstance(raw_prem, dict):
            p = _normalize_premise_note(raw_prem, default_id=f"prem:explicit-{idx}", default_as_of=_today_ymd(timestamp))
            if p:
                prems.append(p)
    return traces, rejected, open_qs, prems


def _dedup_authoring_notes(
    open_qs: list[dict[str, Any]], prems: list[dict[str, Any]], additional_examples: list[dict[str, Any]],
    valid_jids: set[str], fallback_jid: str, trace_to_jid: dict[str, str],
) -> dict[str, Any]:
    dedup_oqs, seen_oqs = [], set()
    for oq in open_qs:
        oq_copy, oid = copy.deepcopy(oq), oq["id"]
        while oid in seen_oqs or oid in valid_jids:
            oid = f"{oid}-{len(dedup_oqs) + 1}"
        oq_copy["id"] = oid
        seen_oqs.add(oid)
        if "related_judgment_ids" in oq_copy:
            rel = [r for r in oq_copy["related_judgment_ids"] if r in valid_jids]
            if rel:
                oq_copy["related_judgment_ids"] = rel
            else:
                oq_copy.pop("related_judgment_ids", None)
        dedup_oqs.append(oq_copy)

    dedup_prems, seen_prems = [], set()
    for prem in prems:
        p_copy = {k: v for k, v in prem.items() if not k.startswith("_")}
        target_jid = _text(p_copy.get("judgment_id"))
        p_copy["judgment_id"] = target_jid if target_jid in valid_jids else trace_to_jid.get(prem.get("_source_trace_id", ""), fallback_jid)
        pid = p_copy["id"]
        while pid in seen_prems:
            pid = f"{pid}-{len(dedup_prems) + 1}"
        p_copy["id"] = pid
        seen_prems.add(pid)
        dedup_prems.append(p_copy)
    return {"open_questions": dedup_oqs, "additional_examples": additional_examples, "premise_notes": dedup_prems}


def crystallize_traces_to_draft(
    *, repo_paths: Optional[list[str | Path]] = None, pr_review_comments: Optional[list[dict[str, Any]] | str] = None,
    document_redlines: Optional[list[dict[str, Any]] | str] = None, feedback_state_root: Optional[str | Path] = None,
    postmortems: Optional[list[dict[str, Any]] | str] = None, extra_traces: Optional[list[dict[str, Any]]] = None,
    explicit_open_questions: Optional[list[dict[str, Any]]] = None, explicit_premises: Optional[list[dict[str, Any]]] = None,
    asset_id: Optional[str] = None, title: str = "Trace-Crystallized Taste Standards", summary: str = "",
    domain: str = "engineering-taste", language: str = "en", version: str = "0.1.0", author_name: str = "Author",
    max_commits_per_repo: int = 20, max_exemplars_per_judgment: int = 3, now: Optional[str] = None,
) -> dict[str, Any]:
    """Deterministically crystallize pure-text traces into a pure 0.6.0 ``kdna.draft/1`` + Stage A/B triage packet."""
    timestamp, zh = _now_utc_iso(now), _text(language).lower().startswith("zh")
    lang_tag = "zh" if zh else (_text(language) or "en")

    traces, rejected_non_text, open_question_pool, premise_pool = _collect_inputs(
        repo_paths=repo_paths, pr_review_comments=pr_review_comments, document_redlines=document_redlines,
        feedback_state_root=feedback_state_root, postmortems=postmortems, extra_traces=extra_traces,
        explicit_open_questions=explicit_open_questions, explicit_premises=explicit_premises,
        max_commits_per_repo=max_commits_per_repo, timestamp=timestamp,
    )
    if not traces:
        return {"ok": False, "code": "KDNA_TRACE_NO_PURE_TEXT_TRACES",
                "error": "No valid pure-text traces were ingested; cannot emit a zero-judgment KDNA draft.",
                "sovereignty": "human_only", "auto_apply_allowed": False, "auto_sign_allowed": False,
                "action_authorized": False, "rejected_non_text": rejected_non_text}

    trace_by_claim_id, claims, sources_map = {}, [], {}
    for tr in traces:
        sref = _text(tr.get("source_ref"))
        if sref and sref not in sources_map:
            sources_map[sref] = {"id": sref, "identity": _sanitize_locator(_text(tr.get("source_identity")) or sref), "title": _truncate_text(_text(tr.get("title")) or sref, 120)}
        neg, cid = _extract_negative_guardrails_from_trace(tr, lang_tag), f"claim-{tr['trace_id']}"
        trace_by_claim_id[cid] = tr
        claims.append({
            "claim_id": cid, "unit_id": tr["trace_id"], "source_ref": sref, "source_title": tr["title"],
            "authority_rank": int(tr.get("authority_rank") or AUTHORITY_RANK_NOTES_TASKS), "focus_hint": neg["focus"],
            "stance": neg["statement"], "form": neg["form"], "applies_when": _truncate_text(_text(tr.get("context")) or tr["title"], 240),
            "boundaries": neg["boundaries"], "exceptions": neg["exceptions"], "misuse": neg["misuse"],
            "quotes": [_truncate_text(tr["rationale"] or tr["raw_text"], 220)] if (tr.get("rationale") or tr.get("raw_text")) else [],
        })
        if isinstance(tr.get("premise_hint"), dict):
            prem = _normalize_premise_note(tr["premise_hint"], default_id=f"prem:{tr['trace_id']}", default_as_of=_today_ymd(tr.get("recorded_at")))
            if prem:
                prem["_source_trace_id"] = tr["trace_id"]
                premise_pool.append(prem)

    reduced_topics = reduce_claims_by_authority(claims, lang=lang_tag).get("topics") or []
    draft_judgments, additional_examples, filtered_contradictions, topic_records = [], [], [], []
    trace_to_jid, used_jids = {}, set()

    for idx, topic in enumerate(reduced_topics, 1):
        stmt = _truncate_text(_text(topic.get("stance")), 1200)
        if not stmt:
            continue
        jid = f"j:{idx}-{_slugify_id(topic.get('focus') or f'rule-{idx}', f'rule-{idx}')[:32]}"
        while jid in used_jids:
            jid = f"{jid}-{idx}"
        used_jids.add(jid)

        form = "rule" if topic.get("form") == "rule" else "conclusion"
        boundaries = _text(topic.get("boundaries"))
        exceptions = [e for e in (topic.get("exceptions") or []) if isinstance(e, dict) and _text(e.get("when"))]
        misuse = [m for m in (topic.get("misuse") or []) if isinstance(m, str) and m.strip()]
        srefs = [r for r in (topic.get("source_refs") or []) if r in sources_map]
        obs_basis = _truncate_text(
            (f"从轨迹来源（{', '.join(srefs[:4])}）直接观测提炼" if zh else f"Directly observed from local pure-text traces ({', '.join(srefs[:4])}).")
            if srefs else ("从本地纯文本轨迹直接观测提炼" if zh else "Directly observed from supplied pure-text traces."), 240,
        )
        jdoc: dict[str, Any] = {
            "id": jid, "focus": _truncate_text(_text(topic.get("focus")) or f"Judgment {idx}", 140), "form": form,
            "statement": stmt, "applies_when": _truncate_text(_text(topic.get("applies_when")) or (summary or title), 260),
            "answer_kind": "guidance" if form == "rule" else "preference",
            "method": {"term": "observation", "roles": {"observed_basis": obs_basis}},
        }
        if form == "rule":
            jdoc["formation_rule"] = stmt
        if boundaries:
            jdoc["boundaries"] = _truncate_text(boundaries, 800)
        elif exceptions:
            jdoc["boundaries"] = "仅适用于所述范围，例外情形按例外条款处理。" if zh else "Applies within stated scope subject to declared conditional exceptions."
        if exceptions:
            jdoc["exceptions"] = exceptions[:4]
        if misuse:
            jdoc["misuse"] = [_truncate_text(m, 300) for m in misuse[:4]]
        if srefs:
            jdoc["source_refs"] = srefs[:16]
        reasons = [q for q in (topic.get("quotes") or []) if isinstance(q, str) and q.strip()][:2]
        if reasons:
            jdoc["reasons"] = [_truncate_text(r, 320) for r in reasons]

        if topic.get("has_conflict"):
            top_rank = int(topic.get("highest_rank") or AUTHORITY_RANK_NOTES_TASKS)
            peer_refs = list(dict.fromkeys(
                trace_by_claim_id[cid]["source_ref"] for cid in (topic.get("claim_ids") or [])
                if cid in trace_by_claim_id and int(trace_by_claim_id[cid].get("authority_rank") or 3) == top_rank and trace_by_claim_id[cid].get("source_ref")
            ))
            if len(peer_refs) >= 2:
                oq = _build_open_question_note(
                    raw_id=f"oq:conflict-{idx}",
                    question=(f"同级来源在「{jdoc['focus']}」上存在分歧，最终以哪条为准？" if zh else f"Peer traces disagree on '{jdoc['focus']}'; which standard should govern?"),
                    state="conflicted", recorded_at=timestamp, scope_note=f"Detected across equal-authority traces (Rank {top_rank})",
                    conflicting_source_refs=peer_refs, conflict_summary=_text(topic.get("conflict_summary")) or "Equal-rank traces hold opposing stances.",
                    related_judgment_ids=[jid],
                )
                if oq:
                    open_question_pool.append(oq)

        norm_parent, per_j = _normalize_judgment_for_trace(jdoc, is_draft=True), 0
        for cid in topic.get("claim_ids") or []:
            tr = trace_by_claim_id.get(cid)
            if not tr:
                continue
            trace_to_jid[tr["trace_id"]] = jid
            if per_j >= max_exemplars_per_judgment:
                continue
            before, after = _text(tr.get("rejected_before")), _text(tr.get("accepted_after"))
            nb, na = _normalize_for_compare(before), _normalize_for_compare(after)
            if not nb or not na or nb == na or _meaningful_char_count(nb) < 3 or _meaningful_char_count(na) < 3 or _PLACEHOLDER_TEXT_RE.match(before) or _PLACEHOLDER_TEXT_RE.match(after):
                continue
            contrast_note = _build_contrast_note(tr, lang_tag)
            contra = detect_exemplar_prose_contradiction({"accepted_after": after}, norm_parent) if norm_parent else None
            if contra:
                filtered_contradictions.append({"id": f"cand:{tr['trace_id'][-6:]}", "judgment_id": jid, "rejected_before": before,
                                                "accepted_after": after, "contrast_note": contrast_note, "contradiction_reason": contra["reason"]})
                continue
            native_ex = _build_native_example(tr, contrast_note, lang_tag)
            if "example" not in jdoc:
                jdoc["example"] = native_ex
            else:
                additional_examples.append({"id": f"ex-alt:{tr['trace_id'][-6:]}", "judgment_id": jid, "example": native_ex})
            per_j += 1

        draft_judgments.append(jdoc)
        topic_records.append({**topic, "judgment_id": jid})

    authoring_notes = _dedup_authoring_notes(open_question_pool, premise_pool, additional_examples, {j["id"] for j in draft_judgments}, draft_judgments[0]["id"], trace_to_jid)
    summary_text = _text(summary) or (
        f"从 {len(traces)} 条纯文本工程与审稿轨迹中提炼的负向护栏与对比品味草稿。" if zh
        else f"Trace-crystallized negative guardrails and contrastive taste standards distilled from {len(traces)} pure-text traces."
    )
    draft_doc: dict[str, Any] = {
        "format": DRAFT_FORMAT,
        "asset": {
            "id": _slugify_id(asset_id or title, "trace-crystallized-taste"), "type": "domain",
            "title": _text(title) or "Trace-Crystallized Taste Standards", "summary": _truncate_text(summary_text, 400),
            "language": lang_tag, "version": version if re.match(r"^\d+\.\d+\.\d+$", _text(version)) else "0.1.0",
            "provenance_mode": "works", "keywords": list(dict.fromkeys([_text(domain) or "engineering-taste", "trace-first"])),
        },
        "scope": _truncate_text(summary_text, 400),
        "actors": [{"id": "author", "name": _text(author_name) or "Author", "kind": "person"}],
        "creator": "author",
        "highest_question": draft_judgments[0]["focus"],
        "boundaries": (
            "本草稿仅基于已导入的纯文本轨迹提炼，须经人工审阅签收后才可编译发布。" if zh
            else "Distilled strictly from supplied pure-text traces; requires explicit human triage before compiling or publishing."
        ),
        "judgments": draft_judgments, "sources": list(sources_map.values()), "timestamp": timestamp,
    }
    trace_check = run_local_trace_check(draft_doc, allow_read=True, open_question_ids=[o["id"] for o in authoring_notes["open_questions"]])
    counts_by_kind: dict[str, int] = {}
    for tr in traces:
        counts_by_kind[str(tr.get("trace_kind") or "unknown")] = counts_by_kind.get(str(tr.get("trace_kind") or "unknown"), 0) + 1
    ingestion_summary = {"accepted_count": len(traces), "rejected_non_text_count": len(rejected_non_text),
                         "counts_by_kind": counts_by_kind, "accepted_traces": traces, "rejected_non_text": rejected_non_text}
    triage_packet = build_triage_packet(draft_doc=draft_doc, topics=topic_records, trace_check=trace_check,
                                        authoring_notes=authoring_notes, filtered_contradictions=filtered_contradictions,
                                        ingestion_summary=ingestion_summary, lang=lang_tag)
    return {
        "ok": True, "sovereignty": "human_only", "auto_apply_allowed": False, "auto_sign_allowed": False,
        "action_authorized": False, "draft": draft_doc, "authoring_notes": authoring_notes, "trace_check": trace_check,
        "triage_packet": triage_packet, "ingestion": ingestion_summary, "filtered_contradictory_pairs": filtered_contradictions,
    }
