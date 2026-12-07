"""True Container 0.6.0 hybrid graph normalization, Tier 1/2/3 restraint, and Stage A/B triage.

Bridges KDNA Creation Studio directly into ``kdna_authoring.py`` (``_compile_relationships`` /
``_compile_reading_sections``) and bundled ``@aikdna/kdna-cli@0.47.5`` (``validate-input``,
``create --draft``, ``validate --system``):

1. Tier 1 / 2 / 3 classification & anti-bloat restraint (MP4):
   - Tier 1 (lightweight taste/craft, 1–15 judgments): NEVER fabricates reading sections or
     forced relationships; degrades unstated methods honestly to ``"other"``.
   - Tier 2/3 (structured domain system / full methodology): compiles real ``relationships``
     (``conflict`` / ``qualify`` / ``support`` / ``complement``), ``worldview``, ``value_order``,
     1-to-1 partitioned ``reading_sections``, ``examples``, explicit ``highest_question``, and
     asset-level ``boundaries``.
2. Stage A (Topic Blueprint Lock):
   - Produces blind-readable topic map (15–25 char ``focus`` + 1-line stance + source count +
     Authority Rank + conflict / missing-brake flags + Tier 1/2/3 suggestion) with delete,
     edit, merge, single-topic "back to interview", and lock-to-expand workflow.
3. Stage B (Exception-First Triage Review):
   - Deterministic 100% verbatim quote substring verification (rejects fabricated quotes).
   - Surfaces bundled ``CLI 0.47.5`` ``validate-input`` (13 craft advisories) and
     ``validate --system`` (5 graph system checks).
   - Splits judgments into pinned ``needs_decision`` (⚡ 需要你拍板) vs default-ready
     ``ready_to_review`` (✅ 清晰待览) so authors never manually check off 20 clear items.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

from .kdna_studio_corpus import (
    AUTHORITY_RANK_AUTHOR,
    authority_label,
    quote_exists_in_corpus,
)
from .tools import kdna_authoring as _authoring
from .tools import kdna_native as _native

RELATIONSHIP_KIND_ALIASES: dict[str, str] = {
    "support": "support",
    "supports": "support",
    "qualify": "qualify",
    "qualifies": "qualify",
    "conflict": "conflict",
    "conflicts_with": "conflict",
    "conflicts": "conflict",
    "complement": "complement",
    "complements": "complement",
    "depends_on": "complement",
    "depends": "complement",
}

_STRONG_RULE_RE = re.compile(
    r"(?:必须|不得|严禁|禁止|一律|永远|绝对|务必|优先|总是|"
    r"\bmust\b|\bnever\b|\balways\b|\bforbid\b|\bstrictly\b|\brequire\b)",
    re.IGNORECASE,
)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _str_list(raw: Any) -> list[str]:
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if isinstance(x, str) and x.strip()]
    return []


def normalize_relationship_kind(kind: Any) -> Optional[str]:
    raw = _text(kind).lower()
    return RELATIONSHIP_KIND_ALIASES.get(raw)


def normalize_relationships(
    raw_rels: Any,
    valid_judgment_ids: set[str],
    *,
    tier: int = 2,
) -> list[dict[str, Any]]:
    """Normalize and validate hybrid-graph relationships against valid compiled judgment IDs.

    - Maps aliases (``conflicts_with`` -> ``conflict``, ``qualifies`` -> ``qualify``,
      ``supports`` -> ``support``, ``depends_on`` -> ``complement``).
    - Drops self-loops, unknown endpoints, duplicates, and contradictory ``support`` + ``conflict``
      pairs so ``CLI 0.47.5 validate --system`` stays clean.
    - Respects Tier 1 anti-bloat restraint: returns ``[]`` for Tier 1 unless explicitly upgraded.
    """
    if tier <= 1 or not isinstance(raw_rels, list) or not valid_judgment_ids:
        return []
    out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    pair_kinds: dict[tuple[str, str], set[str]] = {}
    used_ids: set[str] = set()

    for idx, rel in enumerate(raw_rels):
        if not isinstance(rel, dict):
            continue
        # Support both draft shape {kind, from, to, statement} and Core shape {kind:{term}, participants:[...]}
        if isinstance(rel.get("kind"), dict) and isinstance(rel.get("participants"), list) and len(rel["participants"]) == 2:
            kind = normalize_relationship_kind((rel.get("kind") or {}).get("term"))
            src = _text((rel["participants"][0] or {}).get("judgment_ref"))
            dst = _text((rel["participants"][1] or {}).get("judgment_ref"))
        else:
            kind = normalize_relationship_kind(rel.get("kind") or rel.get("operator"))
            src = _text(rel.get("from") or rel.get("source") or rel.get("from_id"))
            dst = _text(rel.get("to") or rel.get("target") or rel.get("to_id"))
        stmt = _text(rel.get("statement") or rel.get("rationale") or rel.get("note"))
        if not kind or not src or not dst or src == dst or not stmt:
            continue
        if src not in valid_judgment_ids or dst not in valid_judgment_ids:
            continue
        unordered = (min(src, dst), max(src, dst))
        existing_for_pair = pair_kinds.setdefault(unordered, set())
        # Prevent CLI validate --system contradiction: same pair cannot both support and conflict
        if (kind == "conflict" and "support" in existing_for_pair) or (
            kind == "support" and "conflict" in existing_for_pair
        ):
            continue
        dedup_key = (kind, unordered[0], unordered[1]) if kind == "conflict" else (kind, src, dst)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        existing_for_pair.add(kind)
        rid = _text(rel.get("id")) or f"rel:{len(out) + 1}:{kind}"
        if rid in used_ids:
            rid = f"rel:{idx + 1}:{kind}:{len(out) + 1}"
        used_ids.add(rid)
        out.append(
            {
                "id": rid,
                "kind": kind,
                "from": src,
                "to": dst,
                "statement": stmt,
            }
        )
    return out


def normalize_reading_sections(
    raw_sections: Any,
    ordered_judgment_ids: list[str],
    *,
    tier: int = 2,
    lang: str = "zh",
) -> list[dict[str, Any]]:
    """Normalize ``sections[]`` into a 1-to-1 partition for Tier 2/3, and strictly omit for Tier 1."""
    if tier <= 1 or not isinstance(raw_sections, list) or not raw_sections or not ordered_judgment_ids:
        return []
    valid_set = set(ordered_judgment_ids)
    assigned: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    used_sec_ids: set[str] = set()

    for idx, sec in enumerate(raw_sections):
        if not isinstance(sec, dict):
            continue
        title = _text(sec.get("title"))
        raw_jids = sec.get("judgments") if isinstance(sec.get("judgments"), list) else sec.get("judgment_ids")
        if not title or not isinstance(raw_jids, list):
            continue
        jids: list[str] = []
        for raw_jid in raw_jids:
            jid = _text(raw_jid)
            if jid and jid in valid_set and jid not in assigned:
                assigned.add(jid)
                jids.append(jid)
        if not jids:
            continue
        sid = _text(sec.get("id")) or f"section:{len(cleaned) + 1}"
        if sid in used_sec_ids:
            sid = f"section:{len(cleaned) + 1}:{idx + 1}"
        used_sec_ids.add(sid)
        cleaned.append(
            {
                "id": sid,
                "number": str(len(cleaned) + 1),
                "title": title,
                "judgments": jids,
            }
        )

    if not cleaned:
        return []

    # Complete 1-to-1 coverage cleanly if any compiled judgment wasn't assigned yet
    uncovered = [jid for jid in ordered_judgment_ids if jid not in assigned]
    if uncovered:
        zh = _text(lang).lower().startswith("zh")
        cleaned.append(
            {
                "id": f"section:{len(cleaned) + 1}",
                "number": str(len(cleaned) + 1),
                "title": "其他判断" if zh else "Additional Judgments",
                "judgments": uncovered,
            }
        )

    # Recompute sequential number & human range (#01–#03)
    cursor = 1
    for idx, sec in enumerate(cleaned, start=1):
        start = cursor
        end = cursor + len(sec["judgments"]) - 1
        cursor = end + 1
        sec["number"] = str(idx)
        sec["range"] = f"#{start:02d}" if start == end else f"#{start:02d}–#{end:02d}"
    return cleaned


def normalize_example_obj(raw: Any) -> Optional[dict[str, str]]:
    """Normalize a per-judgment ``example`` strictly matching ``CLI 0.47.5`` allowed keys."""
    if not isinstance(raw, dict):
        return None
    summary = _text(raw.get("summary"))
    context = _text(raw.get("context"))
    application = _text(raw.get("application"))
    result = _text(raw.get("result"))
    inp = _text(raw.get("input"))
    if not (summary and context and application and result):
        return None
    # Guard against accidental TODO placeholders
    for val in (summary, context, application, result, inp):
        if val and val.upper().startswith("TODO"):
            return None
    obj: dict[str, str] = {
        "summary": summary,
        "context": context,
        "application": application,
        "result": result,
    }
    if inp:
        obj["input"] = inp
    return obj


def recommend_asset_tier(
    *,
    judgment_count: int,
    has_conflicts: bool = False,
    has_relationships: bool = False,
    has_sections: bool = False,
    has_value_order: bool = False,
    lang: str = "zh",
) -> dict[str, Any]:
    """Recommend Tier 1 / 2 / 3 with anti-bloat MP4 restraint."""
    zh = _text(lang).lower().startswith("zh")
    if judgment_count >= 16 or (judgment_count >= 10 and has_sections and (has_relationships or has_value_order)):
        return {
            "tier": 3,
            "rationale": (
                "判断条目丰富且具备多章节与冲突裁决结构，建议 Tier 3（完整方法论与混合图谱）。"
                if zh
                else "Rich multi-section rule set with trade-off structure; Tier 3 (full methodology & hybrid graph) recommended."
            ),
        }
    if judgment_count >= 6 or has_conflicts or has_relationships or (has_sections and judgment_count >= 4):
        return {
            "tier": 2,
            "rationale": (
                "包含跨议题取舍或刹车冲突，建议 Tier 2（启用关系边、价值优先序与分章组织）。"
                if zh
                else "Contains cross-topic trade-offs or conflicts; Tier 2 (relationships, value order & reading sections) recommended."
            ),
        }
    return {
        "tier": 1,
        "rationale": (
            "轻量品味/标准（1–15 条），建议 Tier 1 克制输出：聚焦清晰判断与刹车边界，不强凑章节与关系边。"
            if zh
            else "Lightweight craft/taste standard; Tier 1 restraint recommended — crisp judgments & brakes without forced sections or edges."
        ),
    }


def _extract_quote_strings_any(raw_quotes: Any) -> list[str]:
    out: list[str] = []
    if not isinstance(raw_quotes, list):
        return out
    for item in raw_quotes:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict) and _text(item.get("text")):
            out.append(_text(item.get("text")))
    return out


def collect_session_corpus_texts(session: dict[str, Any], raw_claims: Optional[list[dict[str, Any]]] = None) -> list[str]:
    """Collect every authoritative local text source for 100% literal substring quote verification."""
    texts: list[str] = []
    for mat in session.get("materials") or []:
        if isinstance(mat, dict):
            if _text(mat.get("original_text")):
                texts.append(str(mat["original_text"]))
            for ch in mat.get("chunks") or []:
                if isinstance(ch, str) and ch.strip():
                    texts.append(ch)
    for msg in session.get("messages") or []:
        if isinstance(msg, dict) and msg.get("role") == "user":
            for key in ("raw_text", "text", "polished_text"):
                if _text(msg.get(key)):
                    texts.append(str(msg[key]))
    for cl in raw_claims or []:
        if isinstance(cl, dict):
            for q in cl.get("quotes") or []:
                if isinstance(q, str) and q.strip():
                    texts.append(q)
    return texts


def verify_all_judgment_quotes(
    session: dict[str, Any],
    *,
    raw_claims: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Deterministically verify 100% of quotes across all session judgments (zero hallucination tolerance)."""
    corpus = collect_session_corpus_texts(session, raw_claims=raw_claims)
    total_quotes = 0
    verified_quotes = 0
    rejected_quotes = 0
    per_judgment: dict[str, dict[str, Any]] = {}

    for j in session.get("judgments") or []:
        if not isinstance(j, dict):
            continue
        jid = _text(j.get("id"))
        quotes = _extract_quote_strings_any(j.get("quotes"))
        valid: list[str] = []
        fabricated: list[str] = []
        for q in quotes:
            total_quotes += 1
            if quote_exists_in_corpus(q, corpus):
                verified_quotes += 1
                valid.append(q)
            else:
                rejected_quotes += 1
                fabricated.append(q)
        # Update judgment fields honestly so UI & compiler know exact verification status
        j["quotes"] = [{"text": q, "verified": True} for q in valid]
        j["fabricated_quotes"] = fabricated
        j["quote_verified"] = len(fabricated) == 0 and (len(valid) > 0 or not quotes)
        per_judgment[jid] = {
            "verified_quotes": valid,
            "fabricated_quotes": fabricated,
            "all_verified": len(fabricated) == 0,
        }

    return {
        "total_quotes": total_quotes,
        "verified_quotes": verified_quotes,
        "rejected_quotes": rejected_quotes,
        "all_verified": rejected_quotes == 0,
        "per_judgment": per_judgment,
    }


def _short_focus(text: str, lang: str) -> str:
    cleaned = _text(text)
    if not cleaned:
        return "核心判断如何取舍？" if _text(lang).lower().startswith("zh") else "What is the core trade-off?"
    zh = _text(lang).lower().startswith("zh")
    if zh:
        if len(cleaned) > 25:
            cleaned = cleaned[:24].rstrip("，。；、 ") + "？"
        elif not cleaned.endswith(("？", "?")):
            cleaned = cleaned.rstrip("。.") + "？"
        return cleaned
    return cleaned if cleaned.endswith("?") else cleaned.rstrip(".") + "?"


def build_stage_a_blueprint(
    session: dict[str, Any],
    *,
    reduced_topics: Optional[list[dict[str, Any]]] = None,
    map_reduce_meta: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Construct Stage A Topic Blueprint from Map-Reduce reduced topics and/or existing draft judgments."""
    lang = _text(session.get("language")) or "zh"
    zh = lang.lower().startswith("zh")
    topics: list[dict[str, Any]] = []
    seen_focus: set[str] = set()

    # 1. Include existing studio judgments first (preserving user edits & IDs)
    for idx, j in enumerate(session.get("judgments") or [], start=1):
        if not isinstance(j, dict) or j.get("adoption") == "set_aside":
            continue
        focus = _short_focus(_text(j.get("focus")) or f"议题 {idx}", lang)
        seen_focus.add(focus.lower())
        has_brake = bool(_text(j.get("boundaries")) or (j.get("exceptions") or []) or (j.get("misuse") or []))
        rank = int(j.get("authority_rank") or AUTHORITY_RANK_AUTHOR)
        srefs = _str_list(j.get("source_refs"))
        topics.append(
            {
                "topic_id": f"topic-{j.get('id') or idx}",
                "judgment_id": _text(j.get("id")) or f"j:{idx}",
                "focus": focus,
                "stance": _text(j.get("statement"))[:140],
                "form": _text(j.get("form")) or "conclusion",
                "applies_when": _text(j.get("applies_when")),
                "boundaries": _text(j.get("boundaries")),
                "exceptions": j.get("exceptions") if isinstance(j.get("exceptions"), list) else [],
                "misuse": _str_list(j.get("misuse")),
                "source_refs": srefs,
                "source_count": max(1, len(srefs)),
                "quotes": _extract_quote_strings_any(j.get("quotes")),
                "highest_rank": rank,
                "authority_label": authority_label(rank, lang),
                "has_conflict": bool(j.get("has_conflict")),
                "conflict_summary": _text(j.get("conflict_summary")),
                "missing_brake": not has_brake,
                "section_title": _text(j.get("section_title")) or "",
            }
        )

    # 2. Merge reduced Map-Reduce topics (avoid duplicating already-captured focuses)
    for rt in reduced_topics or []:
        if not isinstance(rt, dict):
            continue
        focus = _short_focus(_text(rt.get("focus")), lang)
        if focus.lower() in seen_focus:
            continue
        seen_focus.add(focus.lower())
        topics.append(
            {
                "topic_id": _text(rt.get("topic_id")) or f"topic-mr-{len(topics) + 1}",
                "judgment_id": None,
                "focus": focus,
                "stance": _text(rt.get("stance"))[:160],
                "form": _text(rt.get("form")) or "conclusion",
                "applies_when": _text(rt.get("applies_when")),
                "boundaries": _text(rt.get("boundaries")),
                "exceptions": rt.get("exceptions") if isinstance(rt.get("exceptions"), list) else [],
                "misuse": _str_list(rt.get("misuse")),
                "source_refs": _str_list(rt.get("source_refs")),
                "source_count": int(rt.get("source_count") or max(1, len(_str_list(rt.get("source_refs"))))),
                "quotes": _str_list(rt.get("quotes")),
                "highest_rank": int(rt.get("highest_rank") or 3),
                "authority_label": _text(rt.get("authority_label")) or authority_label(int(rt.get("highest_rank") or 3), lang),
                "has_conflict": bool(rt.get("has_conflict")),
                "conflict_summary": _text(rt.get("conflict_summary")),
                "missing_brake": bool(rt.get("missing_brake")),
                "section_title": _text(rt.get("section_title")) or "",
            }
        )

    has_conflicts = any(t.get("has_conflict") for t in topics)
    has_rels = bool(session.get("relationships"))
    has_secs = bool(session.get("reading_sections"))
    has_vo = bool(session.get("value_order"))
    rec = recommend_asset_tier(
        judgment_count=len(topics),
        has_conflicts=has_conflicts,
        has_relationships=has_rels,
        has_sections=has_secs,
        has_value_order=has_vo,
        lang=lang,
    )
    selected_tier = session.get("tier") if session.get("tier") in (1, 2, 3) else rec["tier"]

    # Auto-assign clean section grouping ONLY when selected_tier >= 2 and no section_title yet
    if selected_tier >= 2 and topics:
        for idx, topic in enumerate(topics):
            if not _text(topic.get("section_title")):
                if topic.get("has_conflict") or not topic.get("missing_brake"):
                    topic["section_title"] = "边界与冲突裁决" if zh else "Boundaries & Trade-offs"
                else:
                    topic["section_title"] = "核心取舍标准" if zh else "Core Standards"

    highest_q = _text(session.get("highest_question")) or (topics[0]["focus"] if topics else "")
    return {
        "status": "draft",
        "recommended_tier": rec["tier"],
        "selected_tier": selected_tier,
        "tier_rationale": rec["rationale"],
        "highest_question": highest_q,
        "asset_boundaries": _text(session.get("asset_boundaries")),
        "map_reduce_used": bool((map_reduce_meta or {}).get("ran")),
        "raw_claims_count": int((map_reduce_meta or {}).get("total_claims") or 0),
        "conflicts_resolved": int((map_reduce_meta or {}).get("conflicts_resolved") or 0),
        "topics": topics,
    }


def apply_stage_a_patch(
    blueprint: dict[str, Any],
    *,
    topics: Optional[list[dict[str, Any]]] = None,
    delete_topic_ids: Optional[list[str]] = None,
    merge_topic_ids: Optional[list[str]] = None,
    merged_focus: Optional[str] = None,
    merged_stance: Optional[str] = None,
    selected_tier: Optional[int] = None,
    highest_question: Optional[str] = None,
    asset_boundaries: Optional[str] = None,
    lang: str = "zh",
) -> dict[str, Any]:
    """Edit, delete, merge topics, or adjust Tier 1/2/3 on a Stage A blueprint."""
    bp = dict(blueprint)
    cur_topics = [dict(t) for t in (bp.get("topics") or []) if isinstance(t, dict)]

    if isinstance(topics, list):
        cur_topics = [dict(t) for t in topics if isinstance(t, dict) and _text(t.get("focus"))]

    if delete_topic_ids:
        del_set = {str(x).strip() for x in delete_topic_ids if str(x).strip()}
        cur_topics = [t for t in cur_topics if _text(t.get("topic_id")) not in del_set]

    if merge_topic_ids and len(merge_topic_ids) >= 2:
        merge_set = [str(x).strip() for x in merge_topic_ids if str(x).strip()]
        matched = [t for t in cur_topics if _text(t.get("topic_id")) in merge_set]
        if len(matched) >= 2:
            matched.sort(key=lambda t: int(t.get("highest_rank") or 3))
            primary = matched[0]
            all_srefs = list(dict.fromkeys(r for t in matched for r in _str_list(t.get("source_refs"))))
            all_quotes = list(dict.fromkeys(q for t in matched for q in _str_list(t.get("quotes"))))
            all_bounds = [b for t in matched if (b := _text(t.get("boundaries")))]
            all_excs = [e for t in matched for e in (t.get("exceptions") or []) if isinstance(e, dict)]
            all_misuse = list(dict.fromkeys(m for t in matched for m in _str_list(t.get("misuse"))))
            zh = _text(lang).lower().startswith("zh")
            merged_entry = {
                **primary,
                "focus": _text(merged_focus) or primary.get("focus"),
                "stance": _text(merged_stance) or primary.get("stance"),
                "source_refs": all_srefs,
                "source_count": max(1, len(all_srefs)),
                "quotes": all_quotes[:8],
                "boundaries": ("；" if zh else "; ").join(dict.fromkeys(all_bounds)),
                "exceptions": all_excs,
                "misuse": all_misuse,
                "has_conflict": any(bool(t.get("has_conflict")) for t in matched),
                "missing_brake": not bool(all_bounds or all_excs or all_misuse),
            }
            first_idx = next(i for i, t in enumerate(cur_topics) if _text(t.get("topic_id")) in merge_set)
            remaining = [t for t in cur_topics if _text(t.get("topic_id")) not in merge_set]
            remaining.insert(min(first_idx, len(remaining)), merged_entry)
            cur_topics = remaining

    if selected_tier in (1, 2, 3):
        bp["selected_tier"] = int(selected_tier)
    if highest_question is not None:
        bp["highest_question"] = _text(highest_question)
    if asset_boundaries is not None:
        bp["asset_boundaries"] = _text(asset_boundaries)
    bp["topics"] = cur_topics
    return bp


def expand_locked_stage_a_into_session(
    session: dict[str, Any],
    *,
    complete: Optional[Callable[..., Any]] = None,
    model: str = "",
    parse_json_fn: Optional[Callable[[str], tuple[Any, int]]] = None,
) -> dict[str, Any]:
    """Lock Stage A blueprint and expand locked topics into full judgments + Tier-aware 0.6.0 graph."""
    lang = _text(session.get("language")) or "zh"
    zh = lang.lower().startswith("zh")
    bp = session.get("stage_a_blueprint")
    if not isinstance(bp, dict) or not (bp.get("topics") or []):
        bp = build_stage_a_blueprint(session)

    tier = bp.get("selected_tier") if bp.get("selected_tier") in (1, 2, 3) else int(bp.get("recommended_tier") or 1)
    session["tier"] = tier
    if _text(bp.get("highest_question")):
        session["highest_question"] = _text(bp["highest_question"])
    if _text(bp.get("asset_boundaries")):
        session["asset_boundaries"] = _text(bp["asset_boundaries"])

    existing_by_id = {
        _text(j.get("id")): j for j in (session.get("judgments") or []) if isinstance(j, dict) and _text(j.get("id"))
    }
    valid_source_ids = {
        _text(s.get("id")) for s in (session.get("sources") or []) if isinstance(s, dict) and _text(s.get("id"))
    }

    expanded_judgments: list[dict[str, Any]] = []
    section_buckets: dict[str, list[str]] = {}

    for idx, topic in enumerate(bp.get("topics") or [], start=1):
        if not isinstance(topic, dict):
            continue
        existing_jid = _text(topic.get("judgment_id"))
        if existing_jid and existing_jid in existing_by_id:
            j = dict(existing_by_id[existing_jid])
            j["focus"] = _text(topic.get("focus")) or j.get("focus")
            if _text(topic.get("stance")):
                j["statement"] = _text(topic.get("stance"))
            if _text(topic.get("boundaries")) and not _text(j.get("boundaries")):
                j["boundaries"] = _text(topic.get("boundaries"))
            j["has_conflict"] = bool(topic.get("has_conflict") or j.get("has_conflict"))
            if _text(topic.get("conflict_summary")):
                j["conflict_summary"] = _text(topic.get("conflict_summary"))
            j["authority_rank"] = int(topic.get("highest_rank") or j.get("authority_rank") or AUTHORITY_RANK_AUTHOR)
            jid = j["id"]
        else:
            slug = hashlib.sha256(f"{idx}:{topic.get('focus', '')}".encode("utf-8")).hexdigest()[:6]
            jid = f"j:{idx}-{slug}"
            topic["judgment_id"] = jid
            srefs = [r for r in _str_list(topic.get("source_refs")) if not valid_source_ids or r in valid_source_ids]
            quotes = [{"text": q, "verified": True} for q in _str_list(topic.get("quotes"))]
            form = "rule" if _text(topic.get("form")) == "rule" or _STRONG_RULE_RE.search(_text(topic.get("stance"))) else "conclusion"
            j = {
                "id": jid,
                "focus": _text(topic.get("focus")) or (f"议题 {idx}" if zh else f"Topic {idx}"),
                "statement": _text(topic.get("stance")),
                "form": form,
                "answer_kind": "guidance" if form == "rule" else "preference",
                "method": "other",
                "applies_when": _text(topic.get("applies_when")) or _text(session.get("summary")) or _text(session.get("domain")) or ("常规适用场景" if zh else "General applicable context"),
                "reasons": [],
                "boundaries": _text(topic.get("boundaries")),
                "exceptions": topic.get("exceptions") if isinstance(topic.get("exceptions"), list) else [],
                "misuse": _str_list(topic.get("misuse")),
                "source_refs": srefs,
                "quotes": quotes,
                "quote_verified": True,
                "adoption": "pending",
                "origin": "material_extracted",
                "authority_rank": int(topic.get("highest_rank") or 3),
                "has_conflict": bool(topic.get("has_conflict")),
                "conflict_summary": _text(topic.get("conflict_summary")),
            }
        sec_title = _text(topic.get("section_title"))
        if tier >= 2 and sec_title:
            section_buckets.setdefault(sec_title, []).append(jid)
        expanded_judgments.append(j)

    # Keep any set_aside judgments untouched at the tail for history transparency
    set_aside = [
        j for j in (session.get("judgments") or [])
        if isinstance(j, dict) and j.get("adoption") == "set_aside"
    ]
    session["judgments"] = expanded_judgments + set_aside
    active_ids = [j["id"] for j in expanded_judgments]
    active_id_set = set(active_ids)

    # Tier 1 strict anti-bloat restraint: NO forced sections or relationships!
    if tier <= 1:
        session["reading_sections"] = []
        session["relationships"] = []
    else:
        # Tier 2/3: materialize real reading_sections + relationships + value_order
        if not session.get("reading_sections") and section_buckets:
            raw_secs = [
                {"id": f"section:{idx}", "title": sec_title, "judgments": jids}
                for idx, (sec_title, jids) in enumerate(section_buckets.items(), start=1)
            ]
            session["reading_sections"] = normalize_reading_sections(raw_secs, active_ids, tier=tier, lang=lang)
        elif session.get("reading_sections"):
            session["reading_sections"] = normalize_reading_sections(
                session["reading_sections"], active_ids, tier=tier, lang=lang
            )

        # Optionally let LLM enrich Tier 2/3 graph relations/value_order/worldview when configured
        if callable(complete) and _text(model) and callable(parse_json_fn) and len(expanded_judgments) >= 2:
            if not session.get("relationships") or not session.get("value_order"):
                _maybe_enrich_tier23_graph_with_llm(
                    session,
                    expanded_judgments,
                    complete=complete,
                    model=model,
                    parse_json_fn=parse_json_fn,
                )

        # Deterministic Tier 2/3 relationship synthesis if LLM was offline / didn't produce edges yet
        if not session.get("relationships") and len(expanded_judgments) >= 2:
            synth_rels: list[dict[str, Any]] = []
            braked = [j for j in expanded_judgments if _text(j.get("boundaries")) or (j.get("exceptions") or [])]
            conflicting = [j for j in expanded_judgments if j.get("has_conflict")]
            if conflicting and len(expanded_judgments) >= 2:
                a = conflicting[0]
                b = next((x for x in expanded_judgments if x["id"] != a["id"]), None)
                if b:
                    synth_rels.append(
                        {
                            "kind": "conflict",
                            "from": a["id"],
                            "to": b["id"],
                            "statement": (
                                f"「{a['focus']}」与「{b['focus']}」在资源或优先级紧张时存在张力，需按价值优先序裁决。"
                                if zh
                                else f"“{a['focus']}” and “{b['focus']}” are in tension under resource limits; resolve via value_order."
                            ),
                        }
                    )
            if braked and len(expanded_judgments) >= 2:
                q_src = braked[0]
                q_dst = next((x for x in expanded_judgments if x["id"] != q_src["id"] and not any(r["from"] == q_src["id"] and r["to"] == x["id"] for r in synth_rels)), None)
                if q_dst:
                    synth_rels.append(
                        {
                            "kind": "qualify",
                            "from": q_src["id"],
                            "to": q_dst["id"],
                            "statement": (
                                f"「{q_src['focus']}」给出的边界与例外约束了「{q_dst['focus']}」的适用范围。"
                                if zh
                                else f"Boundaries in “{q_src['focus']}” qualify the scope of “{q_dst['focus']}”."
                            ),
                        }
                    )
            session["relationships"] = normalize_relationships(synth_rels, active_id_set, tier=tier)
        else:
            session["relationships"] = normalize_relationships(session.get("relationships"), active_id_set, tier=tier)

        if not session.get("value_order"):
            session["value_order"] = (
                ["高权威实证与刹车底线优先", "清晰可复核的取舍立场", "覆盖面与表达效率"]
                if zh
                else ["Safety brakes & high-authority stance first", "Clear verifiable trade-offs", "Coverage & brevity"]
            )

    bp["status"] = "locked"
    bp["selected_tier"] = tier
    session["stage_a_blueprint"] = bp
    session["stage"] = "stage_b"
    return session


def _maybe_enrich_tier23_graph_with_llm(
    session: dict[str, Any],
    judgments: list[dict[str, Any]],
    *,
    complete: Callable[..., Any],
    model: str,
    parse_json_fn: Callable[[str], tuple[Any, int]],
) -> None:
    lang = _text(session.get("language")) or "zh"
    catalog_lines = [f"- {j['id']}: {j['focus']} => {j['statement'][:100]}" for j in judgments[:30]]
    sys_msg = (
        "You are compiling a Tier 2/3 KDNA 0.6.0 hybrid judgment graph. "
        "Given the locked judgments, propose ONLY genuine non-redundant graph structure in JSON: "
        '{"worldview": ["..."], "value_order": ["..."], "highest_question": "...", "asset_boundaries": "...", '
        '"relationships": [{"kind": "qualify"|"conflict"|"support"|"complement", "from": "<id>", "to": "<id>", "statement": "..."}]}. '
        "Never link a judgment to itself or emit both support and conflict on the same pair. "
        "Write in the same language the user used."
    )
    try:
        turn = complete(
            model,
            [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": "\n".join(catalog_lines)},
            ],
        )
        raw_out = getattr(turn, "text", None) or (turn if isinstance(turn, str) else "")
        parsed, _tier = parse_json_fn(str(raw_out))
    except Exception:  # noqa: BLE001
        return
    if not isinstance(parsed, dict):
        return
    valid_ids = {j["id"] for j in judgments}
    tier = int(session.get("tier") or 2)
    if not session.get("worldview") and _str_list(parsed.get("worldview")):
        session["worldview"] = _str_list(parsed.get("worldview"))[:6]
    if not session.get("value_order") and _str_list(parsed.get("value_order")):
        session["value_order"] = _str_list(parsed.get("value_order"))[:6]
    if not _text(session.get("highest_question")) and _text(parsed.get("highest_question")):
        session["highest_question"] = _text(parsed.get("highest_question"))
    if not _text(session.get("asset_boundaries")) and _text(parsed.get("asset_boundaries")):
        session["asset_boundaries"] = _text(parsed.get("asset_boundaries"))
    if not session.get("relationships") and isinstance(parsed.get("relationships"), list):
        session["relationships"] = normalize_relationships(parsed.get("relationships"), valid_ids, tier=tier)


def compute_stage_b_triage(
    session: dict[str, Any],
    *,
    build_draft_fn: Callable[..., tuple[Optional[dict[str, Any]], list[str], Optional[dict[str, Any]]]],
    raw_claims: Optional[list[dict[str, Any]]] = None,
    auto_ready_clear: bool = True,
) -> dict[str, Any]:
    """Run Stage B verification and exception-first triage:

    1. 100% literal substring quote verification across all judgments.
    2. Real bundled ``CLI 0.47.5`` ``validate-input`` (13 craft advisories) and
       ``validate --system`` (5 system graph checks).
    3. Partition active judgments into:
       - ``needs_decision`` (⚡ 需要你拍板): conflicts, missing brakes, unverified/fabricated quotes, CLI errors.
       - ``ready_to_review`` (✅ 清晰待览): grounded, quote-verified, brake-complete items (auto-marked ready!).
    """
    lang = _text(session.get("language")) or "zh"
    zh = lang.lower().startswith("zh")
    quote_audit = verify_all_judgment_quotes(session, raw_claims=raw_claims)

    # Run real bundled CLI 0.47.5 validate-input (13 craft advisories) & validate --system (5 graph checks)
    cli_validate_input: dict[str, Any] = {"ok": None, "advisories": [], "diagnostics": [], "available": False}
    cli_validate_system: dict[str, Any] = {
        "ok": None,
        "status": None,
        "warnings": [],
        "checks": [],
        "diagnostics": [],
        "available": False,
    }
    cli_error_jids: set[str] = set()

    draft_doc, _build_warnings, build_err = build_draft_fn(session, include_pending_for_preview=True)
    if draft_doc is not None and not build_err:
        with tempfile.TemporaryDirectory(prefix="kdna-stageb-triage-") as tmpdir:
            os.chmod(tmpdir, 0o700)
            base = Path(tmpdir)
            draft_path = base / "stage-b.draft.json"
            out_path = base / "stage-b.kdna"
            _authoring._write_private(draft_path, draft_doc)

            val_in = _native.validate_input(str(draft_path))
            if isinstance(val_in, dict) and val_in.get("error") != "KDNA_CLI_UNAVAILABLE":
                cli_validate_input["available"] = True
                cli_validate_input["ok"] = bool(val_in.get("ok"))
                res_obj = val_in.get("result") if isinstance(val_in.get("result"), dict) else {}
                raw_adv = val_in.get("advisories") or res_obj.get("advisories") or []
                raw_diag = val_in.get("diagnostics") or res_obj.get("diagnostics") or res_obj.get("errors") or []
                cli_validate_input["advisories"] = raw_adv if isinstance(raw_adv, list) else []
                cli_validate_input["diagnostics"] = raw_diag if isinstance(raw_diag, list) else []
                for d in cli_validate_input["diagnostics"]:
                    if isinstance(d, dict):
                        field = _text(d.get("field") or d.get("path"))
                        m = re.search(r"judgments\[(\d+)\]", field)
                        if m:
                            j_idx = int(m.group(1))
                            jlist = draft_doc.get("judgments") or []
                            if 0 <= j_idx < len(jlist):
                                cli_error_jids.add(str(jlist[j_idx].get("id")))

                if cli_validate_input["ok"]:
                    created = _native.create(str(draft_path), str(out_path), draft=True)
                    if isinstance(created, dict) and created.get("ok") and out_path.is_file():
                        val_sys = _native.validate(str(out_path), system=True)
                        if isinstance(val_sys, dict):
                            cli_validate_system["available"] = True
                            cli_validate_system["ok"] = bool(val_sys.get("ok"))
                            sys_block = val_sys.get("system") if isinstance(val_sys.get("system"), dict) else {}
                            raw_warnings = sys_block.get("warnings") if isinstance(sys_block.get("warnings"), list) else []
                            raw_checks = sys_block.get("checks") or val_sys.get("checks") or []
                            raw_sdiag = val_sys.get("diagnostics") or []
                            cli_validate_system["status"] = _text(sys_block.get("status")) or ("clean" if not raw_warnings else "warnings")
                            cli_validate_system["warnings"] = raw_warnings
                            cli_validate_system["checks"] = raw_checks if isinstance(raw_checks, list) else []
                            cli_validate_system["diagnostics"] = raw_sdiag if isinstance(raw_sdiag, list) else []

    needs_decision: list[dict[str, Any]] = []
    ready_to_review: list[dict[str, Any]] = []
    default_adoption = "research" if session.get("epistemic_mode") == "research" else "personal"

    for j in session.get("judgments") or []:
        if not isinstance(j, dict) or j.get("adoption") == "set_aside":
            continue
        jid = _text(j.get("id"))
        reasons_for_decision: list[dict[str, str]] = []

        # 1. Fabricated / unverified quote (100% hard check!)
        fab = j.get("fabricated_quotes") or []
        if fab:
            reasons_for_decision.append(
                {
                    "code": "unverified_quote",
                    "label": (
                        f"已拦截 {len(fab)} 条未在原语料中找到的引文，请核对出处"
                        if zh
                        else f"Rejected {len(fab)} quote(s) not found verbatim in local sources"
                    ),
                }
            )

        # 2. Unresolved authority or peer conflict
        if j.get("has_conflict"):
            reasons_for_decision.append(
                {
                    "code": "conflict",
                    "label": _text(j.get("conflict_summary"))
                    or ("不同来源存在立场冲突，请确认拍板" if zh else "Conflicting stances across sources — confirm decision"),
                }
            )

        # 3. Missing brake on rule / strong statement
        has_brake = bool(_text(j.get("boundaries")) or (j.get("exceptions") or []) or (j.get("misuse") or []))
        is_strong = j.get("form") == "rule" or bool(_STRONG_RULE_RE.search(_text(j.get("statement"))))
        if is_strong and not has_brake:
            reasons_for_decision.append(
                {
                    "code": "missing_brake",
                    "label": "强规则缺少刹车边界、例外或防误用警示" if zh else "Strong rule lacks brake boundaries, exceptions, or misuse warning",
                }
            )

        # 4. CLI validate-input field error referencing this judgment
        if jid in cli_error_jids:
            reasons_for_decision.append(
                {
                    "code": "cli_diagnostic",
                    "label": "CLI 0.47.5 结构校验提示该条目需补充字段" if zh else "CLI 0.47.5 validate-input flagged a missing/invalid field",
                }
            )

        summary_item = {
            "judgment_id": jid,
            "focus": _text(j.get("focus")),
            "statement": _text(j.get("statement")),
            "authority_rank": int(j.get("authority_rank") or AUTHORITY_RANK_AUTHOR),
            "quote_verified": bool(j.get("quote_verified", True)),
            "fabricated_quotes": fab,
            "reasons": reasons_for_decision,
            "adoption": _text(j.get("adoption")) or "pending",
        }

        if reasons_for_decision:
            j["triage_bucket"] = "needs_decision"
            j["triage_reasons"] = reasons_for_decision
            needs_decision.append(summary_item)
        else:
            # Exception-first: clear, quote-verified, brake-complete items default to ready (no 20x manual checkbox grind!)
            if auto_ready_clear and j.get("adoption") == "pending":
                j["adoption"] = default_adoption
                summary_item["adoption"] = default_adoption
            j["triage_bucket"] = "ready_to_review"
            j["triage_reasons"] = []
            ready_to_review.append(summary_item)

    triage = {
        "needs_decision": needs_decision,
        "ready_to_review": ready_to_review,
        "needs_decision_count": len(needs_decision),
        "ready_to_review_count": len(ready_to_review),
        "quote_audit": {
            "total_quotes": quote_audit["total_quotes"],
            "verified_quotes": quote_audit["verified_quotes"],
            "rejected_quotes": quote_audit["rejected_quotes"],
            "all_verified": quote_audit["all_verified"],
        },
        "cli_validate_input": cli_validate_input,
        "cli_validate_system": cli_validate_system,
        "tier": int(session.get("tier") or 1),
    }
    session["stage_b_triage"] = triage
    return triage


__all__ = [
    "RELATIONSHIP_KIND_ALIASES",
    "apply_stage_a_patch",
    "build_stage_a_blueprint",
    "collect_session_corpus_texts",
    "compute_stage_b_triage",
    "expand_locked_stage_a_into_session",
    "normalize_example_obj",
    "normalize_reading_sections",
    "normalize_relationship_kind",
    "normalize_relationships",
    "recommend_asset_tier",
    "verify_all_judgment_quotes",
]
