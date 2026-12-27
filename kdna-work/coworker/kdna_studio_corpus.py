"""Authority Rank 1..4, conditional concurrent Map-Reduce, and Git/PR/Feedback corpus ingest.

Provides M2 heavy-corpus distillation primitives for KDNA Creation Studio:
1. ``assign_authority_rank`` & ``enrich_material_unit``:
   - Rank 1: Live author corrections / feedback loop overrides (``feedback``, ``correction``)
   - Rank 2: Author voice utterances, curated drafts, own works, ADRs (``voice``, ``works``, ``git_adr``)
   - Rank 3: Raw notes, completed Work sessions, Git commits & PR reviews (``record``, ``work_session``, ``git_commit``, ``git_pr``)
   - Rank 4: External public research, web URLs, third-party reports (``research``, ``url``, ``public_search``)
2. Conditional on-device concurrent Map-Reduce (``> 12,000`` chars OR ``>= 5`` materials):
   - Runs bounded ``ThreadPoolExecutor`` map passes extracting structured claims with ``unit_id``
     and 100%-verified literal quotes into ``staging/raw_claims.jsonl`` (resumable by material SHA-256).
   - Reduce phase clusters claims, enforces strict ``Rank 1 > Rank 2 > Rank 3 > Rank 4`` precedence
     when contradictions exist, and preserves conflicting lower-rank notes for Stage A/B human triage.
3. Local Git Commit / PR Review / ADR extractor (strict ``shell=False``, zero repo mutation)
   and ``kdna_feedback_loop.py`` Rank 1 correction importer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Optional

from .kdna_studio_vault import MasterVaultManager, should_allow_disk_staging

AUTHORITY_RANK_FEEDBACK = 1
AUTHORITY_RANK_AUTHOR = 2
AUTHORITY_RANK_NOTES_TASKS = 3
AUTHORITY_RANK_EXTERNAL = 4

AUTHORITY_LABELS_ZH = {
    1: "Rank 1 · 现场纠偏",
    2: "Rank 2 · 作者原述/精修",
    3: "Rank 3 · 笔记/任务/Git记录",
    4: "Rank 4 · 外部资料",
}
AUTHORITY_LABELS_EN = {
    1: "Rank 1 · Live Correction",
    2: "Rank 2 · Author Voice / Curated",
    3: "Rank 3 · Notes / Tasks / Git",
    4: "Rank 4 · External Source",
}

MAP_REDUCE_CHAR_THRESHOLD = 12_000
MAP_REDUCE_FILE_THRESHOLD = 5
_MAP_CHUNK_MAX_CHARS = 5_500
_MAP_MAX_WORKERS = 4
_MAX_GIT_COMMITS_CAP = 80
_MAX_ADR_FILES = 30

_RULE_CUE_RE = re.compile(
    r"(?:必须|应当|应该|不要|不得|禁止|严禁|优先|先给|先写|一律|务必|总是|永远|宁可|绝不|"
    r"\bmust\b|\bshould\b|\bnever\b|\balways\b|\bdo not\b|\bdon't\b|\bavoid\b|\bprefer\b|\bforbid\b)",
    re.IGNORECASE,
)
_BRAKE_CUE_RE = re.compile(
    r"(?:除非|除了|例外|不适用|仅在|只有在|但当|严禁用于|切忌|注意不要|避免误用|"
    r"\bunless\b|\bexcept\b|\bonly when\b|\bnot applicable\b|\bdo not use when\b|\blimit\b|\bboundary\b)",
    re.IGNORECASE,
)
_POSITIVE_POLARITY_RE = re.compile(
    r"(?:必须|总是|优先|保留|先写|先给|允许|支持|采用|坚持|默认开启|强制|"
    r"\balways\b|\bmust\b|\bkeep\b|\ballow\b|\brequire\b|\bprefer\b|\benable\b)",
    re.IGNORECASE,
)
_NEGATIVE_POLARITY_RE = re.compile(
    r"(?:不要|不得|禁止|严禁|删除|省去|跳过|拒绝|反对|取消|不再|别再|切忌|不能|"
    r"\bnever\b|\bdo not\b|\bdon't\b|\bforbid\b|\bavoid\b|\breject\b|\bno longer\b|\bstop\b|\bdisable\b)",
    re.IGNORECASE,
)
_STOPWORDS_RE = re.compile(
    r"(?:必须|应当|应该|不要|不得|禁止|严禁|优先|总是|永远|可以|就是|我们|他们|如果|时候|一个|进行|使用|默认|要求|规定|判断|原则|标准|"
    r"\bthe\b|\band\b|\bfor\b|\bthat\b|\bthis\b|\bwith\b|\bfrom\b|\bwhen\b|\bmust\b|\bshould\b|\bnever\b|\balways\b|\bnot\b|\bdo\b|\bdon't\b|\ball\b|\bare\b|\bis\b|\bin\b|\bon\b|\bto\b|\bof\b|\ba\b|\ban\b)",
    re.IGNORECASE,
)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def assign_authority_rank(
    *,
    origin: Optional[str] = None,
    ownership: Optional[str] = None,
    explicit_rank: Optional[int] = None,
) -> int:
    """Deterministically assign Authority Rank 1..4 for a material unit."""
    if isinstance(explicit_rank, int) and explicit_rank in (1, 2, 3, 4):
        return explicit_rank
    orig = _text(origin).lower()
    own = _text(ownership).lower()
    if orig in ("feedback", "correction", "author_override", "live_correction"):
        return AUTHORITY_RANK_FEEDBACK
    if own == "research" or orig in ("url", "public_search", "external", "web"):
        return AUTHORITY_RANK_EXTERNAL
    if orig in ("voice", "interview", "git_adr", "adr", "curated"):
        return AUTHORITY_RANK_AUTHOR
    if orig in ("record", "notes", "note", "work_session", "git_commit", "git_pr", "git_diff"):
        return AUTHORITY_RANK_NOTES_TASKS
    # Author's own uploaded/pasted works (ownership == "works") default to Rank 2
    if own == "works" and orig in ("file", "paste", "obsidian", "feishu", "works"):
        return AUTHORITY_RANK_AUTHOR
    return AUTHORITY_RANK_NOTES_TASKS


def authority_label(rank: int, lang: str = "zh") -> str:
    table = AUTHORITY_LABELS_ZH if _text(lang).lower().startswith("zh") else AUTHORITY_LABELS_EN
    return table.get(int(rank), table[3])


def enrich_material_unit(
    material: dict[str, Any],
    *,
    lang: str = "zh",
    explicit_rank: Optional[int] = None,
) -> dict[str, Any]:
    """Attach canonical ``CreationMaterialUnit`` fields (``unit_id``, ``authority_rank``, ``authority_label``)."""
    out = dict(material)
    rank = assign_authority_rank(
        origin=out.get("origin"),
        ownership=out.get("ownership"),
        explicit_rank=explicit_rank if explicit_rank is not None else out.get("authority_rank"),
    )
    digest = _text(out.get("sha256"))
    if not digest:
        digest = _sha256_text(str(out.get("original_text") or out.get("title") or uuid.uuid4().hex))
        out["sha256"] = digest
    if not _text(out.get("unit_id")):
        hex_part = digest.split(":")[-1][:12]
        out["unit_id"] = f"unit-{hex_part}"
    out["authority_rank"] = rank
    out["authority_label"] = authority_label(rank, lang)
    return out


def should_run_map_reduce(session: dict[str, Any]) -> dict[str, Any]:
    """Return trigger status for conditional on-device Map-Reduce."""
    materials = [m for m in (session.get("materials") or []) if isinstance(m, dict)]
    total_chars = sum(int(m.get("char_count") or len(str(m.get("original_text") or ""))) for m in materials)
    file_count = len(materials)
    triggered = total_chars > MAP_REDUCE_CHAR_THRESHOLD or file_count >= MAP_REDUCE_FILE_THRESHOLD
    return {
        "should_run": triggered,
        "total_chars": total_chars,
        "file_count": file_count,
        "char_threshold": MAP_REDUCE_CHAR_THRESHOLD,
        "file_threshold": MAP_REDUCE_FILE_THRESHOLD,
    }


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def quote_exists_in_corpus(quote: str, corpus_texts: list[str]) -> bool:
    """Deterministic 100% literal substring check (exact or whitespace-normalized)."""
    q = _text(quote)
    if not q or len(q) < 4:
        return False
    q_norm = _normalize_ws(q)
    for body in corpus_texts:
        if not body:
            continue
        if q in body or q_norm in _normalize_ws(body):
            return True
    return False


def _split_for_map(text: str, max_chars: int = _MAP_CHUNK_MAX_CHARS) -> list[str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]
    chunks: list[str] = []
    paragraphs = re.split(r"\n\s*\n", cleaned)
    buf: list[str] = []
    cur_len = 0
    for para in paragraphs:
        p = para.strip()
        if not p:
            continue
        if len(p) > max_chars:
            if buf:
                chunks.append("\n\n".join(buf))
                buf, cur_len = [], 0
            for start in range(0, len(p), max_chars):
                chunks.append(p[start : start + max_chars])
            continue
        if cur_len + len(p) + 2 > max_chars and buf:
            chunks.append("\n\n".join(buf))
            buf, cur_len = [p], len(p)
        else:
            buf.append(p)
            cur_len += len(p) + 2
    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


def _deterministic_extract_claims_from_chunk(
    chunk_text: str,
    *,
    unit_id: str,
    material_id: str,
    material_sha256: str,
    source_ref: str,
    title: str,
    authority_rank: int,
    lang: str,
) -> list[dict[str, Any]]:
    """Deterministic 0-LLM fallback claim extractor with 100% literal quotes."""
    zh = _text(lang).lower().startswith("zh")
    sentences = [
        s.strip()
        for s in re.split(r"(?<=[。！？.!?\n])\s*", chunk_text)
        if s and len(s.strip()) >= 8
    ]
    claims: list[dict[str, Any]] = []
    seen_quotes: set[str] = set()
    for sent in sentences:
        if len(claims) >= 6:
            break
        # Prefer sentences carrying explicit normative / trade-off / brake language
        is_rule = bool(_RULE_CUE_RE.search(sent))
        has_brake = bool(_BRAKE_CUE_RE.search(sent))
        if not is_rule and not has_brake and len(sentences) > 3:
            continue
        norm_q = _normalize_ws(sent)
        if norm_q in seen_quotes:
            continue
        seen_quotes.add(norm_q)
        snippet = sent[:220].strip()
        # Preserve the raw untruncated topic label as an explicit draft placeholder
        # instead of mechanically chopping Chinese characters or minting templated questions.
        topic_head = re.sub(r"^[#*\-\d.\s]+", "", snippet).split("：")[0].split(":")[0].strip()
        if zh:
            raw_label = re.sub(r"[，。；！？、]+.*$", "", topic_head).strip() or title.strip()
            focus = raw_label
        else:
            focus = topic_head or title.strip()

        boundaries = ""
        exceptions: list[dict[str, Any]] = []
        if has_brake:
            m = _BRAKE_CUE_RE.search(snippet)
            if m:
                tail = snippet[m.start() :].strip()
                if any(k in tail.lower() for k in ("除非", "除了", "例外", "unless", "except")):
                    exceptions = [{"when": tail[:120], "statement": tail[:140], "then": "waive"}]
                else:
                    boundaries = tail[:160]

        claims.append(
            {
                "claim_id": f"claim-{hashlib.sha256(f'{unit_id}:{snippet}'.encode('utf-8')).hexdigest()[:10]}",
                "unit_id": unit_id,
                "material_id": material_id,
                "material_sha256": material_sha256,
                "source_ref": source_ref,
                "source_title": title,
                "authority_rank": authority_rank,
                "focus_hint": focus,
                "focus_needs_authoring": True,
                "stance": snippet,
                "form": "rule" if is_rule else "conclusion",
                "applies_when": "",
                "boundaries": boundaries,
                "exceptions": exceptions,
                "misuse": [],
                "quotes": [snippet],
                "quote_verified": True,
                "extractor": "deterministic",
            }
        )
    # Guarantee at least 1 grounded claim per non-empty material unit so large corpora never drop a file silently.
    if not claims and sentences:
        first = sentences[0][:220].strip()
        claims.append(
            {
                "claim_id": f"claim-{hashlib.sha256(f'{unit_id}:{first}'.encode('utf-8')).hexdigest()[:10]}",
                "unit_id": unit_id,
                "material_id": material_id,
                "material_sha256": material_sha256,
                "source_ref": source_ref,
                "source_title": title,
                "authority_rank": authority_rank,
                "focus_hint": title.strip(),
                "focus_needs_authoring": True,
                "stance": first,
                "form": "conclusion",
                "applies_when": "",
                "boundaries": "",
                "exceptions": [],
                "misuse": [],
                "quotes": [first],
                "quote_verified": True,
                "extractor": "deterministic",
            }
        )
    return claims


def _llm_extract_claims_from_chunk(
    chunk_text: str,
    *,
    unit_id: str,
    material_id: str,
    material_sha256: str,
    source_ref: str,
    title: str,
    authority_rank: int,
    lang: str,
    complete: Callable[..., Any],
    model: str,
    parse_json_fn: Callable[[str], tuple[Any, int]],
) -> list[dict[str, Any]]:
    """Map-stage LLM extraction with strict verbatim quote substring verification."""
    sys_msg = (
        "You are the Map extractor for KDNA Creation Studio. Extract ONLY genuine reusable judgments, "
        "trade-offs, boundaries, exceptions, and anti-patterns actually stated in the supplied text chunk. "
        "NEVER invent quotes. Every quote MUST be an exact literal substring from the chunk. "
        "Write in the same language the user used. "
        'Return ONLY JSON: {"claims": [{"focus_hint": "...", "stance": "...", "form": "rule"|"conclusion", '
        '"applies_when": "...", "boundaries": "...", "exceptions": [{"when": "...", "then": "waive"}], '
        '"misuse": ["..."], "quotes": ["exact substring"]}]}'
    )
    user_msg = (
        f"[unit_id={unit_id} | rank={authority_rank} | title={title}]\n\n"
        f"{chunk_text}"
    )
    try:
        turn = complete(
            model,
            [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": user_msg},
            ],
        )
        raw_out = getattr(turn, "text", None) or (turn if isinstance(turn, str) else "")
        parsed, _tier = parse_json_fn(str(raw_out))
    except Exception:  # noqa: BLE001
        parsed = None

    raw_claims = parsed.get("claims") if isinstance(parsed, dict) and isinstance(parsed.get("claims"), list) else []
    verified_claims: list[dict[str, Any]] = []
    for item in raw_claims[:8]:
        if not isinstance(item, dict):
            continue
        stance = _text(item.get("stance")) or _text(item.get("statement"))
        focus = _text(item.get("focus_hint")) or _text(item.get("focus"))
        if not stance or not focus:
            continue
        raw_quotes = [str(q).strip() for q in (item.get("quotes") or []) if isinstance(q, str) and q.strip()]
        valid_quotes = [q for q in raw_quotes if quote_exists_in_corpus(q, [chunk_text])]
        rejected_quotes = [q for q in raw_quotes if q not in valid_quotes]
        verified_claims.append(
            {
                "claim_id": f"claim-{hashlib.sha256(f'{unit_id}:{focus}:{stance}'.encode('utf-8')).hexdigest()[:10]}",
                "unit_id": unit_id,
                "material_id": material_id,
                "material_sha256": material_sha256,
                "source_ref": source_ref,
                "source_title": title,
                "authority_rank": authority_rank,
                "focus_hint": focus,
                "stance": stance,
                "form": "rule" if _text(item.get("form")) == "rule" else "conclusion",
                "applies_when": _text(item.get("applies_when")),
                "boundaries": _text(item.get("boundaries")),
                "exceptions": item.get("exceptions") if isinstance(item.get("exceptions"), list) else [],
                "misuse": [str(x).strip() for x in (item.get("misuse") or []) if isinstance(x, str) and x.strip()],
                "quotes": valid_quotes,
                "rejected_quotes": rejected_quotes,
                "quote_verified": bool(valid_quotes) and not rejected_quotes,
                "extractor": "llm",
            }
        )
    if not verified_claims:
        return _deterministic_extract_claims_from_chunk(
            chunk_text,
            unit_id=unit_id,
            material_id=material_id,
            material_sha256=material_sha256,
            source_ref=source_ref,
            title=title,
            authority_rank=authority_rank,
            lang=lang,
        )
    return verified_claims


def _topic_tokens(text: str) -> set[str]:
    cleaned = _STOPWORDS_RE.sub(" ", text or "").lower()
    en_words = {w for w in re.findall(r"[a-z0-9_]{3,}", cleaned)}
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", cleaned)
    cjk_grams: set[str] = set()
    for run in cjk_runs:
        if len(run) <= 4:
            cjk_grams.add(run)
        for i in range(len(run) - 1):
            cjk_grams.add(run[i : i + 2])
    return en_words | cjk_grams


def _polarity(text: str) -> int:
    pos = bool(_POSITIVE_POLARITY_RE.search(text or ""))
    neg = bool(_NEGATIVE_POLARITY_RE.search(text or ""))
    if neg and not pos:
        return -1
    if pos and not neg:
        return 1
    return 0


def _token_jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def reduce_claims_by_authority(
    claims: list[dict[str, Any]],
    *,
    lang: str = "zh",
) -> dict[str, Any]:
    """Cluster claims and enforce strict ``Rank 1 > Rank 2 > Rank 3 > Rank 4`` precedence.

    Higher-authority claims (lower integer rank) win the primary stance; conflicting
    lower-authority claims are preserved in ``conflict_notes`` and flagged for Stage A/B review.
    """
    zh = _text(lang).lower().startswith("zh")
    valid_claims = [c for c in (claims or []) if isinstance(c, dict) and _text(c.get("stance"))]
    # Sort strictly by authority rank ascending (1 beats 2 beats 3 beats 4), then stable id
    ordered = sorted(
        valid_claims,
        key=lambda c: (int(c.get("authority_rank") or 3), str(c.get("claim_id") or "")),
    )

    clusters: list[dict[str, Any]] = []
    for claim in ordered:
        focus_txt = _text(claim.get("focus_hint")) or _text(claim.get("focus"))
        toks = _topic_tokens(f"{focus_txt} {claim.get('stance', '')}")
        best_idx = -1
        best_score = 0.0
        for idx, cl in enumerate(clusters):
            score = _token_jaccard(toks, cl["tokens"])
            if score > best_score:
                best_score = score
                best_idx = idx
        if best_idx >= 0 and best_score >= 0.22:
            cl = clusters[best_idx]
            cl["claims"].append(claim)
            cl["tokens"] = cl["tokens"] | toks
        else:
            clusters.append({"tokens": toks, "claims": [claim]})

    reduced_topics: list[dict[str, Any]] = []
    conflicts_resolved = 0
    for idx, cl in enumerate(clusters, start=1):
        items = sorted(cl["claims"], key=lambda c: int(c.get("authority_rank") or 3))
        primary = items[0]
        primary_rank = int(primary.get("authority_rank") or 3)
        primary_pol = _polarity(primary.get("stance") or "")

        source_refs: list[str] = []
        quotes: list[str] = []
        boundaries_parts: list[str] = []
        exceptions_all: list[dict[str, Any]] = []
        misuse_all: list[str] = []
        conflict_notes: list[str] = []
        has_conflict = False

        for item in items:
            sref = _text(item.get("source_ref"))
            if sref and sref not in source_refs:
                source_refs.append(sref)
            for q in item.get("quotes") or []:
                if isinstance(q, str) and q.strip() and q.strip() not in quotes:
                    quotes.append(q.strip())
            b = _text(item.get("boundaries"))
            if b and b not in boundaries_parts:
                boundaries_parts.append(b)
            for exc in item.get("exceptions") or []:
                if isinstance(exc, dict) and exc not in exceptions_all:
                    exceptions_all.append(exc)
            for mu in item.get("misuse") or []:
                if isinstance(mu, str) and mu.strip() and mu.strip() not in misuse_all:
                    misuse_all.append(mu.strip())

            if item is primary:
                continue
            item_rank = int(item.get("authority_rank") or 3)
            item_pol = _polarity(item.get("stance") or "")
            opposite_pol = primary_pol != 0 and item_pol != 0 and primary_pol != item_pol
            stance_sim = _token_jaccard(
                _topic_tokens(primary.get("stance") or ""),
                _topic_tokens(item.get("stance") or ""),
            )
            correction_cue = bool(
                re.search(
                    r"(?:不要|不能|严禁|改为|推翻|相反|而非|不是|不再|instead|override|no longer|deprecated|do not|don't|never)",
                    str(primary.get("stance") or ""),
                    re.IGNORECASE,
                )
            )
            distinct_lower_stance = (
                item_rank > primary_rank
                and _normalize_ws(item.get("stance") or "") != _normalize_ws(primary.get("stance") or "")
                and (opposite_pol or correction_cue or (primary_rank == AUTHORITY_RANK_FEEDBACK and stance_sim < 0.7))
            )
            if opposite_pol or distinct_lower_stance:
                has_conflict = True
                if item_rank > primary_rank:
                    conflicts_resolved += 1
                    note = (
                        f"已按权威优先（Rank {primary_rank} > Rank {item_rank}）采纳高权威立场；低权威冲突原述：「{str(item.get('stance') or '')[:80]}」"
                        if zh
                        else f"Resolved by authority (Rank {primary_rank} > Rank {item_rank}); lower-rank conflicting note: “{str(item.get('stance') or '')[:80]}”"
                    )
                else:
                    note = (
                        f"同级来源（Rank {primary_rank}）存在立场分歧：「{str(item.get('stance') or '')[:80]}」"
                        if zh
                        else f"Peer conflict at Rank {primary_rank}: “{str(item.get('stance') or '')[:80]}”"
                    )
                conflict_notes.append(note)

        merged_boundaries = "；".join(boundaries_parts) if zh else "; ".join(boundaries_parts)
        missing_brake = not bool(merged_boundaries or exceptions_all or misuse_all)
        reduced_topics.append(
            {
                "topic_id": f"topic-{idx}",
                "focus": _text(primary.get("focus_hint")) or _text(primary.get("focus")) or (f"议题 {idx}" if zh else f"Topic {idx}"),
                "stance": _text(primary.get("stance")),
                "form": primary.get("form") or "conclusion",
                "applies_when": _text(primary.get("applies_when")),
                "boundaries": merged_boundaries,
                "exceptions": exceptions_all,
                "misuse": misuse_all,
                "source_refs": source_refs,
                "source_count": max(1, len(source_refs)),
                "quotes": quotes[:6],
                "highest_rank": primary_rank,
                "authority_label": authority_label(primary_rank, lang),
                "has_conflict": has_conflict,
                "conflict_notes": conflict_notes,
                "conflict_summary": conflict_notes[0] if conflict_notes else "",
                "missing_brake": missing_brake,
                "claim_ids": [str(c.get("claim_id")) for c in items if c.get("claim_id")],
            }
        )

    return {
        "topics": reduced_topics,
        "total_claims": len(valid_claims),
        "conflicts_resolved": conflicts_resolved,
    }


def run_map_reduce_corpus(
    session: dict[str, Any],
    *,
    vault: MasterVaultManager,
    asset_uid: str,
    complete: Optional[Callable[..., Any]] = None,
    model: str = "",
    parse_json_fn: Optional[Callable[[str], tuple[Any, int]]] = None,
    force: bool = False,
    allow_disk_staging: Optional[bool] = None,
    private_forging: bool = False,
) -> dict[str, Any]:
    """Run conditional concurrent on-device Map-Reduce with crash-resumable ``raw_claims.jsonl``.

    When private forging or locked/encrypted material is present (or ``allow_disk_staging=False``),
    claims stay strictly in-memory for the session, zero plaintext files are written to disk,
    and any pre-existing plaintext staging artifact fails closed.
    """
    lang = _text(session.get("language")) or "zh"
    trigger = should_run_map_reduce(session)
    materials = [
        enrich_material_unit(m, lang=lang)
        for m in (session.get("materials") or [])
        if isinstance(m, dict)
    ]

    policy_allows_disk = should_allow_disk_staging(
        session,
        materials=materials,
        private_forging=private_forging,
    )
    effective_allow_disk = (
        policy_allows_disk
        and bool(getattr(vault, "allow_disk_staging", True))
        and (True if allow_disk_staging is None else bool(allow_disk_staging))
    )

    if effective_allow_disk:
        # Archive sources into the persistent Master Vault before mapping (normal unprotected session)
        vault.ensure_vault(
            asset_uid,
            asset_id=_text((session.get("source_asset") or {}).get("asset_id")) or None,
            title=_text(session.get("title")),
            domain=_text(session.get("domain")),
            language=lang,
            tier=session.get("tier"),
            draft_id=_text(session.get("draft_id")),
        )
        if materials:
            vault.archive_sources(asset_uid, materials)
    else:
        # Fail closed if plaintext staging/sources already exist on disk under a private/locked session!
        vault.assert_no_plaintext_staging(asset_uid)

    # Also treat user voice/text messages as Rank 2 author units when mapping
    author_units: list[dict[str, Any]] = []
    for idx, msg in enumerate(session.get("messages") or [], start=1):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        txt = _text(msg.get("text"))
        if len(txt) < 12:
            continue
        author_units.append(
            enrich_material_unit(
                {
                    "material_id": f"msg-unit-{msg.get('id') or idx}",
                    "source_id": f"src:author-turn-{idx}",
                    "title": f"作者口述 #{idx}" if msg.get("kind") == "voice" else f"作者对话 #{idx}",
                    "origin": "voice" if msg.get("kind") == "voice" else "interview",
                    "ownership": "works",
                    "original_text": txt,
                    "sha256": _sha256_text(txt),
                    "char_count": len(txt),
                },
                lang=lang,
                explicit_rank=AUTHORITY_RANK_AUTHOR,
            )
        )

    all_units = materials + author_units
    if not trigger["should_run"] and not force:
        existing_claims = vault.read_raw_claims(asset_uid, allow_disk_staging=effective_allow_disk)
        return {
            "ok": True,
            "ran": False,
            "trigger": trigger,
            "resumed_material_count": 0,
            "mapped_material_count": 0,
            "total_claims": len(existing_claims),
            "conflicts_resolved": 0,
            "topics": [],
            "disk_staging_disabled": not effective_allow_disk,
            "raw_claims_path": (
                str(vault.vault_dir(asset_uid) / "staging" / "raw_claims.jsonl")
                if effective_allow_disk
                else None
            ),
        }

    already_mapped = vault.completed_material_digests(asset_uid, allow_disk_staging=effective_allow_disk)
    pending_units = [u for u in all_units if _text(u.get("sha256")) not in already_mapped]
    resumed_count = len(all_units) - len(pending_units)

    use_llm = callable(complete) and bool(_text(model)) and callable(parse_json_fn)

    def _map_single_unit(unit: dict[str, Any]) -> list[dict[str, Any]]:
        body = str(unit.get("original_text") or "")
        chunks = _split_for_map(body)
        if not chunks:
            return []
        unit_claims: list[dict[str, Any]] = []
        for chunk in chunks:
            if use_llm:
                assert complete is not None and parse_json_fn is not None
                extracted = _llm_extract_claims_from_chunk(
                    chunk,
                    unit_id=str(unit["unit_id"]),
                    material_id=str(unit.get("material_id") or unit["unit_id"]),
                    material_sha256=str(unit["sha256"]),
                    source_ref=str(unit.get("source_id") or unit.get("title") or unit["unit_id"]),
                    title=str(unit.get("title") or unit["unit_id"]),
                    authority_rank=int(unit["authority_rank"]),
                    lang=lang,
                    complete=complete,
                    model=model,
                    parse_json_fn=parse_json_fn,
                )
            else:
                extracted = _deterministic_extract_claims_from_chunk(
                    chunk,
                    unit_id=str(unit["unit_id"]),
                    material_id=str(unit.get("material_id") or unit["unit_id"]),
                    material_sha256=str(unit["sha256"]),
                    source_ref=str(unit.get("source_id") or unit.get("title") or unit["unit_id"]),
                    title=str(unit.get("title") or unit["unit_id"]),
                    authority_rank=int(unit["authority_rank"]),
                    lang=lang,
                )
            unit_claims.extend(extracted)
        # Incremental checkpoint per unit (disk when allowed, RAM-only when private/locked)
        if unit_claims:
            vault.append_raw_claims(asset_uid, unit_claims, allow_disk_staging=effective_allow_disk)
        return unit_claims

    if pending_units:
        workers = min(_MAP_MAX_WORKERS, max(1, len(pending_units)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_map_single_unit, u) for u in pending_units]
            for fut in as_completed(futures):
                fut.result()

    all_claims = vault.read_raw_claims(asset_uid, allow_disk_staging=effective_allow_disk)
    reduced = reduce_claims_by_authority(all_claims, lang=lang)
    return {
        "ok": True,
        "ran": True,
        "trigger": trigger,
        "resumed_material_count": resumed_count,
        "mapped_material_count": len(pending_units),
        "total_claims": reduced["total_claims"],
        "conflicts_resolved": reduced["conflicts_resolved"],
        "topics": reduced["topics"],
        "disk_staging_disabled": not effective_allow_disk,
        "raw_claims_path": (
            str(vault.vault_dir(asset_uid) / "staging" / "raw_claims.jsonl")
            if effective_allow_disk
            else None
        ),
    }


def extract_git_repo_corpus(
    repo_path: str | Path,
    *,
    include_commits: bool = True,
    include_prs: bool = True,
    include_adrs: bool = True,
    include_diffs: bool = False,
    max_commits: int = 40,
) -> dict[str, Any]:
    """Read-only extraction of Git Commits, PR Merge/Review notes, and ADRs (strict ``shell=False``)."""
    root = Path(repo_path).expanduser().resolve()
    if not root.is_dir():
        return {"ok": False, "code": "KDNA_GIT_REPO_NOT_FOUND", "error": f"directory not found: {repo_path}"}

    # Verify it is a real Git working tree without touching repo state or running fsmonitor hooks
    try:
        probe = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "code": "KDNA_GIT_UNAVAILABLE", "error": f"git check failed: {exc}"}

    if probe.returncode != 0 or probe.stdout.strip().lower() != "true":
        return {"ok": False, "code": "KDNA_NOT_A_GIT_REPO", "error": f"not a git repository: {repo_path}"}

    items: list[dict[str, Any]] = []
    limit = max(1, min(int(max_commits or 40), _MAX_GIT_COMMITS_CAP))

    if include_commits or include_prs:
        sep = "\x1e"
        field_sep = "\x1f"
        fmt = f"%H{field_sep}%cs{field_sep}%an{field_sep}%s{field_sep}%b{sep}"
        log_res = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), "log", f"-n{limit}", f"--format={fmt}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if log_res.returncode == 0 and log_res.stdout:
            commit_lines: list[str] = []
            pr_lines: list[str] = []
            for raw_rec in log_res.stdout.split(sep):
                raw_rec = raw_rec.strip()
                if not raw_rec:
                    continue
                parts = raw_rec.split(field_sep)
                if len(parts) < 4:
                    continue
                sha, date_s, author_s, subj = parts[0][:10], parts[1], parts[2], parts[3].strip()
                body = parts[4].strip() if len(parts) > 4 else ""
                is_pr = bool(
                    re.search(r"(?:Merge pull request #\d+|Reviewed-by:|PR #\d+|\(#\d+\))", f"{subj}\n{body}", re.IGNORECASE)
                )
                entry_text = f"[{date_s} · {sha} · {author_s}] {subj}"
                if body:
                    entry_text += f"\n{body[:1200]}"
                if is_pr and include_prs:
                    pr_lines.append(entry_text)
                elif include_commits:
                    commit_lines.append(entry_text)

            if include_commits and commit_lines:
                items.append(
                    {
                        "title": f"Git Commits · {root.name}",
                        "origin": "git_commit",
                        "ownership": "works",
                        "authority_rank": AUTHORITY_RANK_NOTES_TASKS,
                        "local_path": str(root),
                        "text": "\n\n".join(commit_lines),
                    }
                )
            if include_prs and pr_lines:
                items.append(
                    {
                        "title": f"PR Merge & Review Notes · {root.name}",
                        "origin": "git_pr",
                        "ownership": "works",
                        "authority_rank": AUTHORITY_RANK_NOTES_TASKS,
                        "local_path": str(root),
                        "text": "\n\n".join(pr_lines),
                    }
                )

    if include_adrs:
        adr_dirs = [
            root / "docs" / "adr",
            root / "docs" / "adrs",
            root / "docs" / "decisions",
            root / "adr",
            root / "ADR",
            root / "decisions",
        ]
        found_adrs: list[Path] = []
        for ad in adr_dirs:
            if ad.is_dir():
                for md in sorted(ad.glob("*.md")):
                    if md.is_file() and len(found_adrs) < _MAX_ADR_FILES:
                        found_adrs.append(md)
        for md in found_adrs:
            try:
                content = md.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if not content:
                continue
            items.append(
                {
                    "title": f"ADR · {md.stem}",
                    "origin": "git_adr",
                    "ownership": "works",
                    "authority_rank": AUTHORITY_RANK_AUTHOR,
                    "local_path": str(md),
                    "text": content,
                }
            )

    diff_traces: list[dict[str, Any]] = []
    if include_diffs:
        from .kdna_trace_crystallizer import extract_git_diff_traces

        diff_out = extract_git_diff_traces(
            root,
            max_commits=limit,
            _base_corpus={"ok": True, "repo_name": root.name, "repo_path": str(root), "items": list(items)},
        )
        if diff_out.get("ok"):
            for tr in diff_out.get("traces") or []:
                if tr.get("trace_kind") != "git_diff":
                    continue
                diff_traces.append(tr)
                items.append(
                    {
                        "title": tr["title"],
                        "origin": "git_diff",
                        "ownership": "works",
                        "authority_rank": tr["authority_rank"],
                        "local_path": str(root),
                        "text": tr["raw_text"],
                        "trace": tr,
                    }
                )

    counts: dict[str, int] = {
        "commits": sum(1 for i in items if i["origin"] == "git_commit"),
        "prs": sum(1 for i in items if i["origin"] == "git_pr"),
        "adrs": sum(1 for i in items if i["origin"] == "git_adr"),
    }
    if include_diffs:
        counts["diffs"] = len(diff_traces)

    result: dict[str, Any] = {
        "ok": True,
        "repo_name": root.name,
        "repo_path": str(root),
        "items": items,
        "counts": counts,
    }
    if include_diffs:
        result["diff_traces"] = diff_traces
    return result


def extract_feedback_history_corpus(
    state_root: Path,
    *,
    proposal_ids: Optional[list[str]] = None,
    asset_id: Optional[str] = None,
) -> dict[str, Any]:
    """Load persisted user feedback corrections from ``kdna_feedback_loop.py`` as Rank 1 units."""
    from .kdna_feedback_loop import STATUS_DISCARDED, _load_proposals_file

    data = _load_proposals_file(state_root)
    proposals = [p for p in (data.get("proposals") or []) if isinstance(p, dict)]
    wanted_ids = {str(pid).strip() for pid in (proposal_ids or []) if str(pid).strip()}
    wanted_asset = _text(asset_id)

    items: list[dict[str, Any]] = []
    for prop in proposals:
        if prop.get("status") == STATUS_DISCARDED:
            continue
        pid = _text(prop.get("proposal_id"))
        if wanted_ids and pid not in wanted_ids:
            continue
        target_aid = _text((prop.get("target_asset") or {}).get("asset_id"))
        if wanted_asset and target_aid and target_aid != wanted_asset:
            continue
        feedback_text = _text(prop.get("feedback_text"))
        draft = prop.get("draft") if isinstance(prop.get("draft"), dict) else {}
        if not feedback_text and not _text(draft.get("statement")):
            continue
        parts: list[str] = []
        if feedback_text:
            parts.append(feedback_text)
        if _text(draft.get("statement")) and _text(draft.get("statement")) not in feedback_text:
            parts.append(f"提炼立场：{_text(draft.get('statement'))}")
        if _text(draft.get("boundaries")):
            parts.append(f"适用边界：{_text(draft.get('boundaries'))}")
        title = _text(draft.get("focus")) or _text(draft.get("title")) or f"现场纠偏 {pid[:8]}"
        entry: dict[str, Any] = {
            "proposal_id": pid,
            "title": f"现场纠偏 · {title[:40]}",
            "origin": "feedback",
            "ownership": "works",
            "authority_rank": AUTHORITY_RANK_FEEDBACK,
            "text": "\n".join(parts),
            "feedback_draft": draft,
        }
        if target_aid:
            entry["asset_id"] = target_aid
        items.append(entry)
    return {
        "ok": True,
        "items": items,
        "count": len(items),
    }


def crystallize_trace_corpus(**kwargs: Any) -> dict[str, Any]:
    """Run deterministic pure-text Trace-First Taste Crystallization on top of studio corpus extractors."""
    from .kdna_trace_crystallizer import crystallize_traces_to_draft

    return crystallize_traces_to_draft(**kwargs)


__all__ = [
    "AUTHORITY_RANK_AUTHOR",
    "AUTHORITY_RANK_EXTERNAL",
    "AUTHORITY_RANK_FEEDBACK",
    "AUTHORITY_RANK_NOTES_TASKS",
    "MAP_REDUCE_CHAR_THRESHOLD",
    "MAP_REDUCE_FILE_THRESHOLD",
    "assign_authority_rank",
    "authority_label",
    "crystallize_trace_corpus",
    "enrich_material_unit",
    "extract_feedback_history_corpus",
    "extract_git_repo_corpus",
    "quote_exists_in_corpus",
    "reduce_claims_by_authority",
    "run_map_reduce_corpus",
    "should_run_map_reduce",
]
