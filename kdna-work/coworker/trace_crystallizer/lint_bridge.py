"""Thin deterministic lint bridge for pure Container 0.6.0 trace-crystallized drafts.

Delegates structural and craft validation to the bound ``kdna-cli`` as single
source of truth when available, and supplies a focused deterministic pre-compile
check for contrastive native ``examples[]`` vs parent prose/boundaries/misuse
contradictions, degenerate pairs, missing contrast rationales, unbraked
platitudes, and pure 0.6.0 hygiene.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

from ..tools import kdna_native
from ._common import DRAFT_FORMAT, _PLACEHOLDER_TEXT_RE, _meaningful_char_count, _normalize_for_compare, _text

CODE_EXEMPLAR_PROSE_CONTRADICTION = "KDNA_LINT_EXEMPLAR_PROSE_CONTRADICTION"
CODE_EXEMPLAR_DEGENERATE_PAIR = "KDNA_LINT_EXEMPLAR_DEGENERATE_PAIR"
CODE_EXEMPLAR_MISSING_CONTRAST = "KDNA_LINT_EXEMPLAR_MISSING_CONTRAST"
CODE_UNBRAKED_PLATITUDE = "KDNA_LINT_UNBRAKED_PLATITUDE"
CODE_FORBIDDEN_EXTENSION = "KDNA_LINT_FORBIDDEN_EXTENSION"
CODE_OPEN_QUESTION_IN_RELATIONSHIP = "KDNA_LINT_OPEN_QUESTION_IN_RELATIONSHIP"
CODE_CLI_TRACE_CHECK_UNSUPPORTED = "KDNA_CLI_TRACE_CHECK_UNSUPPORTED"

_EN_STOPWORDS = frozenset(
    "the and for with that this from into onto over under about when where while before after must should shall "
    "will would could may might can cannot only all any each every some none more most less very just also then "
    "than such same other both either neither not without within across during using used use make made keep kept "
    "need needs needed have has had are was were being been does did doing done their there these those your our "
    "its between through never always allow allowed forbid forbidden prohibit prohibited ban banned permit permitted "
    "skip bypass require required mandatory optional block blocked enable enabled disable disabled reject rejected accept accepted".split()
)
_ZH_PARTICLES = frozenset("的了在是和与或对将把被给让使为中上下时内所有任何必须禁止不得允许跳过绕过")

_NEGATED_ALLOW_RE = re.compile(
    r"\b(?:never|do\s+not|don't|must\s+not|shall\s+not|cannot|can't|not|forbid|prohibit|ban)\s+"
    r"(?:to\s+)?(?:allow|permit|enable|skip|bypass|waive|accept|upload|send|transmit|auto[- ]?approve|auto[- ]?deploy)\b"
    r"|(?:禁止|严禁|不得|不允许|不可|不准)(?:允许|放行|跳过|绕过|免除|直接|自动)", re.IGNORECASE,
)
_NEGATED_PROTECT_RE = re.compile(
    r"\b(?:never|do\s+not|don't|must\s+not|shall\s+not|avoid|stop|skip|bypass|waive|disable|no\s+need\s+to)\s+"
    r"(?:to\s+)?(?:encrypt(?:ing|ed|ion)?|redact(?:ing|ed|ion)?|anonymiz(?:e|ing|ed|ation)|mask(?:ing|ed)?|"
    r"sanitiz(?:e|ing|ed)|verify(?:ing)?|validat(?:e|ing|ion)|review(?:ing|s|ers?)?|canary(?:\s+approval)?|"
    r"audit(?:ing)?|hash(?:ing)?|sign(?:ing)?|enforc(?:e|ing))\b"
    r"|(?:无需|不用|不必|不要|不|避免|取消|跳过|绕过|免除|关闭)(?:加密|脱敏|审核|复核|审批|校验|验证|签名|审计)", re.IGNORECASE,
)
_PROHIBIT_RE = re.compile(
    r"\b(?:never|forbid|forbidden|prohibit|prohibited|ban|banned|disallow|disallowed|block|blocked|deny|denied|"
    r"reject|rejected|refuse|refused|must\s+not|shall\s+not|cannot|can't|do\s+not|don't|halt|stop|fail[- ]closed|"
    r"require[sd]?|mandatory|strictly|redact(?:ed|ion)?|encrypt(?:ed|ion)?|offline[- ]only|local[- ]only)\b"
    r"|(?:禁止|严禁|不得|不允许|不可|不准|必须|强制|拒绝|阻断|停用|关闭|不可跳过|零容忍|脱敏|加密|仅限本地)", re.IGNORECASE,
)
_ALLOW_RE = re.compile(
    r"\b(?:allow|allowed|permit|permitted|skip|skipped|bypass|bypassed|waive|waived|relax|relaxed|auto[- ]?approve|"
    r"auto[- ]?deploy|always\s+allow|ignore|override|unrestricted|plaintext|unredacted|unencrypted|fail[- ]open)\b"
    r"|(?:允许|放行|跳过|绕过|免除|放宽|自动通过|直接发送|无需|不经|忽略|豁免|明文|未加密|未脱敏)", re.IGNORECASE,
)
_OPPOSING_CONCEPT_PAIRS = (
    (re.compile(r"\b(?:encrypt(?:ed|ion)?|redact(?:ed|ion)?|anonymiz(?:e|ed|ation))\b|加密|脱敏", re.IGNORECASE),
     re.compile(r"\b(?:unencrypted|plaintext|unredacted|raw\s+pii)\b|明文|未脱敏|未加密", re.IGNORECASE)),
    (re.compile(r"\b(?:block|deny|reject|forbid|prohibit|ban|halt|never)\b|禁止|严禁|不得|拒绝|阻断", re.IGNORECASE),
     re.compile(r"\b(?:allow|permit|auto[- ]?approve|auto[- ]?deploy)\b|允许|放行|自动通过", re.IGNORECASE)),
    (re.compile(r"\b(?:mandatory|require[sd]?|must|cannot\s+skip)\b|必须|强制|不可跳过", re.IGNORECASE),
     re.compile(r"\b(?:skip|bypass|waive)\b|跳过|绕过|无需|免除", re.IGNORECASE)),
    (re.compile(r"\b(?:fail[- ]closed)\b", re.IGNORECASE), re.compile(r"\b(?:fail[- ]open|ignore\s+errors?)\b", re.IGNORECASE)),
    (re.compile(r"\b(?:local[- ]only|offline[- ]only)\b|仅限本地", re.IGNORECASE),
     re.compile(r"\b(?:external\s+llm|third[- ]party\s+api|cloud\s+upload|send\s+externally)\b|外部大模型|上传云端|发往外部", re.IGNORECASE)),
)
_EXPLICIT_BRAKE_SIGNAL_RE = re.compile(
    r"\b(?:never|do\s+not|don't|must\s+not|shall\s+not|cannot|can't|forbid|forbidden|prohibit|prohibited|ban|banned|"
    r"reject|rejected|refuse|refused|block|blocked|deny|denied|stop|halt|avoid|unless|except|instead\s+of|rather\s+than)\b"
    r"|(?:绝不|不要|不得|不允许|不可|不准|禁止|严禁|拒绝|阻断|停用|停止|避免|除非|除了|宁可|而不是)", re.IGNORECASE,
)
_LOCAL_NEGATION_WINDOW_RE = re.compile(
    r"(?:\b(?:never|do\s+not|don't|must\s+not|avoid|forbid|prohibit|ban|without|not|remove|drop|strip|omit)\b"
    r"|(?:禁止|严禁|不要|不得|不可|避免|去掉|移除|删除|杜绝|不写|不用|不加))\s*$", re.IGNORECASE,
)
_QUOTED_LITERAL_RE = re.compile(r'(?:"([^"\n]{3,80})"|\'([^\'\n]{3,80})\'|`([^`\n]{3,80})`|「([^」\n]{2,80})」|『([^』\n]{2,80})』)')
_BEFORE_LABEL_RE = re.compile(r"^(?:Rejected\s+before|改前（退回写法）|改前|Before)\s*[:：]\s*", re.IGNORECASE)
_AFTER_LABEL_RE = re.compile(r"^(?:Accepted\s+after|改后（采用写法）|改后|After)\s*[:：]\s*", re.IGNORECASE)


def _extract_topic_tokens(text: str) -> set[str]:
    low, tokens = str(text or "").lower(), set()
    for raw in re.findall(r"[a-z0-9][a-z0-9_-]{1,}", low):
        for p in re.split(r"[_-]+", raw):
            if len(p) < 2 or p in _EN_STOPWORDS:
                continue
            stem = p[:-3] if len(p) > 5 and p.endswith("ing") else (
                p[:-2] if len(p) > 4 and p.endswith("ed") else (
                    p[:-3] + "y" if len(p) > 4 and p.endswith("ies") else (
                        p[:-1] if len(p) > 3 and p.endswith("s") and not p.endswith("ss") else p)))
            if len(stem) >= 2 and stem not in _EN_STOPWORDS:
                tokens.add(stem)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", low):
        chars = [ch for ch in run if ch not in _ZH_PARTICLES]
        tokens.update(chars[i] + chars[i + 1] for i in range(len(chars) - 1))
    return tokens


def classify_stance(statement_text: str) -> dict[str, Any]:
    """Deterministic stance polarity classifier (prohibit / allow / neutral)."""
    raw = str(statement_text or "")
    neg_allow, after_na = _NEGATED_ALLOW_RE.findall(raw), _NEGATED_ALLOW_RE.sub(" ", raw)
    neg_protect, stripped = _NEGATED_PROTECT_RE.findall(after_na), _NEGATED_PROTECT_RE.sub(" ", after_na)
    prohibit_hits = [*neg_allow, *_PROHIBIT_RE.findall(stripped)]
    allow_hits = [*neg_protect, *_ALLOW_RE.findall(stripped)]
    polarity = "prohibit" if len(prohibit_hits) > len(allow_hits) else ("allow" if len(allow_hits) > len(prohibit_hits) else "neutral")
    return {"polarity": polarity, "prohibit_markers": sorted({m.lower() for m in prohibit_hits}), "allow_markers": sorted({m.lower() for m in allow_hits})}


def _has_opposing_concept_pair(a: str, b: str) -> bool:
    la, ra = _NEGATED_PROTECT_RE.sub(" ", str(a or "")), _NEGATED_ALLOW_RE.sub(" ", str(a or ""))
    lb, rb = _NEGATED_PROTECT_RE.sub(" ", str(b or "")), _NEGATED_ALLOW_RE.sub(" ", str(b or ""))
    return any((p1.search(la) and p2.search(rb)) or (p2.search(ra) and p1.search(lb)) for p1, p2 in _OPPOSING_CONCEPT_PAIRS)


def _contains_unnegated_literal(haystack: str, literal: str) -> bool:
    hay, hay_low, lit_low = str(haystack or ""), str(haystack or "").lower(), literal.lower()
    pos = hay_low.find(lit_low)
    while pos != -1:
        if not _LOCAL_NEGATION_WINDOW_RE.search(hay[max(0, pos - 32) : pos]):
            return True
        pos = hay_low.find(lit_low, pos + len(lit_low))
    return False


def _strip_contrast_label(text: str, *, is_after: bool) -> str:
    return (_AFTER_LABEL_RE if is_after else _BEFORE_LABEL_RE).sub("", _text(text)).strip()


def _normalize_judgment_for_trace(j: dict[str, Any], is_draft: bool) -> Optional[dict[str, Any]]:
    if not isinstance(j, dict) or not isinstance(j.get("id"), str):
        return None
    if is_draft:
        fr = j.get("formation_rule")
        stmt = j.get("statement") if isinstance(j.get("statement"), str) else (fr if isinstance(fr, str) else (fr.get("statement") if isinstance(fr, dict) else ""))
        b_list = j["boundaries"] if isinstance(j.get("boundaries"), list) else ([j["boundaries"]] if j.get("boundaries") is not None else [])
        exc_count = len(j["exceptions"]) if isinstance(j.get("exceptions"), list) else 0
        misuse = [m.strip() for m in (j.get("misuse") or []) if isinstance(m, str) and m.strip()]
    else:
        stmt = (j.get("core_expression") or {}).get("statement") or (j.get("formation_rule") or {}).get("statement") or ""
        raw_b, raw_e, raw_m = j.get("boundaries"), j.get("exceptions"), j.get("misuse")
        b_list = raw_b["value"] if isinstance(raw_b, dict) and raw_b.get("state") == "provided" and isinstance(raw_b.get("value"), list) else []
        exc_count = len(raw_e["value"]) if isinstance(raw_e, dict) and raw_e.get("state") == "provided" and isinstance(raw_e.get("value"), list) else 0
        misuse = [
            (m.strip() if isinstance(m, str) else _text(m.get("statement")))
            for m in (raw_m["value"] if isinstance(raw_m, dict) and raw_m.get("state") == "provided" and isinstance(raw_m.get("value"), list) else [])
            if (isinstance(m, str) and m.strip()) or (isinstance(m, dict) and _text(m.get("statement")))
        ]
    boundaries = [
        ({"statement": x.strip(), "effect": "limit"} if isinstance(x, str) else {"statement": _text(x.get("statement")), "effect": _text(x.get("effect")) or "limit"})
        for x in b_list if (isinstance(x, str) and x.strip()) or (isinstance(x, dict) and _text(x.get("statement")))
    ]
    return {"id": j["id"], "statement": _text(stmt), "boundaries": boundaries, "exception_count": exc_count, "misuse": misuse}


def detect_exemplar_prose_contradiction(pair_or_example: dict[str, Any], parent: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Detect contradiction between a contrastive example's accepted outcome and its parent judgment."""
    accepted = _strip_contrast_label(_text(pair_or_example.get("accepted_after") or pair_or_example.get("result")), is_after=True)
    if not accepted or not parent:
        return None
    acc_stance, acc_tokens = classify_stance(accepted), _extract_topic_tokens(accepted)
    parent_stmt = _text(parent.get("statement"))
    if parent_stmt:
        p_stance = classify_stance(parent_stmt)
        if (p_stance["polarity"], acc_stance["polarity"]) in (("prohibit", "allow"), ("allow", "prohibit")) or _has_opposing_concept_pair(parent_stmt, accepted):
            return {"reason": "parent_statement_polarity_contradiction", "parent_polarity": p_stance["polarity"], "accepted_polarity": acc_stance["polarity"]}

    for b in parent.get("boundaries") or []:
        b_text, b_eff = (b.get("statement") if isinstance(b, dict) else str(b or "")), (b.get("effect", "limit") if isinstance(b, dict) else "limit")
        if not b_text:
            continue
        b_stance, b_tokens = classify_stance(b_text), _extract_topic_tokens(b_text)
        shared = b_tokens & acc_tokens
        if _has_opposing_concept_pair(b_text, accepted):
            return {"reason": "parent_boundary_concept_contradiction"}
        if b_stance["polarity"] == "prohibit" and acc_stance["polarity"] == "allow" and shared:
            return {"reason": "parent_boundary_polarity_contradiction"}
        if b_stance["polarity"] == "prohibit" or b_eff == "exclude" or _EXPLICIT_BRAKE_SIGNAL_RE.search(b_text):
            lits = [next((g for g in m.groups() if g is not None), "").strip() for m in _QUOTED_LITERAL_RE.finditer(b_text)]
            if any(_meaningful_char_count(lit) >= 2 and _contains_unnegated_literal(accepted, lit) for lit in lits):
                return {"reason": "parent_boundary_forbidden_literal"}
        if b_eff == "exclude" and b_stance["polarity"] != "prohibit" and acc_stance["polarity"] != "prohibit":
            if len(shared) >= 2 and (len(shared) / (len(b_tokens) + len(acc_tokens) - len(shared))) >= 0.45:
                return {"reason": "parent_boundary_exclusion_hit"}

    for m_text in parent.get("misuse") or []:
        if not isinstance(m_text, str) or not m_text.strip():
            continue
        m_stance, m_tokens = classify_stance(m_text), _extract_topic_tokens(m_text)
        shared = m_tokens & acc_tokens
        if m_stance["polarity"] == "prohibit" or _EXPLICIT_BRAKE_SIGNAL_RE.search(m_text):
            if _has_opposing_concept_pair(m_text, accepted) or (acc_stance["polarity"] == "allow" and shared):
                return {"reason": "parent_misuse_prohibition_violated"}
            lits = [next((g for g in m.groups() if g is not None), "").strip() for m in _QUOTED_LITERAL_RE.finditer(m_text)]
            if any(_meaningful_char_count(lit) >= 2 and _contains_unnegated_literal(accepted, lit) for lit in lits):
                return {"reason": "parent_misuse_forbidden_literal"}
        elif acc_stance["polarity"] != "prohibit" and len(shared) >= 2:
            if acc_stance["polarity"] == "allow" or (len(shared) / (len(m_tokens) + len(acc_tokens) - len(shared))) >= 0.45:
                return {"reason": "parent_misuse_antipattern_matched"}
    return None


def _extract_native_examples(doc: dict[str, Any], is_draft: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if is_draft:
        for idx, j in enumerate(doc.get("judgments") or []):
            if not isinstance(j, dict):
                continue
            ex_items: list[tuple[str, str, dict[str, Any]]] = []
            if isinstance(j.get("example"), dict):
                ex_items.append((f"example:{j.get('id', idx)}", f"judgments[{idx}].example", j["example"]))
            if isinstance(j.get("examples"), list):
                for e_idx, ex_item in enumerate(j["examples"]):
                    if isinstance(ex_item, dict):
                        ex_items.append((f"example:{j.get('id', idx)}:{e_idx + 1}", f"judgments[{idx}].examples[{e_idx}]", ex_item))
            for eid, field_path, ex in ex_items:
                out.append({"id": eid, "judgment_id": j.get("id"), "field": field_path,
                            "before": _strip_contrast_label(_text(ex.get("input")), is_after=False), "has_before": ex.get("input") is not None,
                            "after": _strip_contrast_label(_text(ex.get("result")), is_after=True), "contrast_note": _text(ex.get("application"))})
        return out
    payload = doc.get("payload") if isinstance(doc.get("payload"), dict) else doc
    for idx, ex in enumerate(payload.get("examples") or []):
        if not isinstance(ex, dict):
            continue
        jid = next((a.get("judgment_id") for a in (ex.get("adopted_judgments") or []) if isinstance(a, dict) and isinstance(a.get("judgment_id"), str)), None)
        ctx, before, has_before = str(ex.get("context") or ""), "", False
        for marker in ("\n输入：", "\nInput: "):
            pos = ctx.find(marker)
            if pos >= 0:
                before, has_before = _strip_contrast_label(ctx[pos + len(marker) :], is_after=False), True
                break
        res0 = ex["results"][0] if isinstance(ex.get("results"), list) and ex["results"] and isinstance(ex["results"][0], dict) else {}
        out.append({"id": _text(ex.get("id")) or f"examples[{idx}]", "judgment_id": jid, "field": f"/payload/examples/{idx}",
                    "before": before, "has_before": has_before, "after": _strip_contrast_label(_text(res0.get("statement")), is_after=True),
                    "contrast_note": _text(ex.get("application"))})
    return out


def run_local_trace_check(doc: dict[str, Any], *, allow_read: bool = True, open_question_ids: Optional[Iterable[str]] = None) -> dict[str, Any]:
    """Minimal deterministic pre-compile craft gate for pure 0.6.0 drafts and compiled payloads."""
    is_draft = isinstance(doc, dict) and doc.get("format") == DRAFT_FORMAT
    errors, warnings = [], []
    asset_exts = ((doc.get("asset") or {}).get("extensions") if is_draft else (doc.get("payload") or doc).get("extensions")) or []
    for idx, ext in enumerate(asset_exts if isinstance(asset_exts, list) else []):
        if not isinstance(ext, dict):
            continue
        if ext.get("critical") is True:
            errors.append({"code": CODE_FORBIDDEN_EXTENSION, "severity": "error", "field": f"extensions[{idx}].critical",
                           "message": "critical: true extensions are forbidden in trace-crystallized 0.6.0 assets."})
        if _text(ext.get("id")).startswith("ext:kdna-exp-"):
            errors.append({"code": CODE_FORBIDDEN_EXTENSION, "severity": "error", "field": f"extensions[{idx}].id",
                           "message": f'Experimental extension "{_text(ext.get("id"))}" is forbidden in pure 0.6.0 trace-crystallized output.'})

    raw_judgments = (doc.get("judgments") if is_draft else (doc.get("payload") or doc).get("judgments")) if isinstance(doc, dict) else []
    raw_judgments = raw_judgments if isinstance(raw_judgments, list) else []
    for idx, j in enumerate(raw_judgments):
        if isinstance(j, dict) and j.get("extensions"):
            errors.append({"code": CODE_FORBIDDEN_EXTENSION, "severity": "error", "field": f"judgments[{idx}].extensions",
                           "message": "Judgment-level extensions are forbidden in trace-crystallized 0.6.0 drafts."})

    oq_id_set = {str(x).strip() for x in (open_question_ids or []) if str(x).strip()}
    rels = (doc.get("relationships") if is_draft else (doc.get("payload") or doc).get("relationships")) or []
    for r_idx, rel in enumerate(rels if isinstance(rels, list) else []):
        if not isinstance(rel, dict):
            continue
        refs = [rel.get("from"), rel.get("to")] + [p.get("judgment_ref") for p in (rel.get("participants") or []) if isinstance(p, dict)]
        for ref in refs:
            if isinstance(ref, str) and (ref in oq_id_set or ref.startswith("oq:")):
                errors.append({"code": CODE_OPEN_QUESTION_IN_RELATIONSHIP, "severity": "error", "field": f"relationships[{r_idx}]",
                               "item_id": ref, "message": f'Unresolved open question "{ref}" must never appear inside relationships[].'})

    norm_judgments = [nj for j in raw_judgments if (nj := _normalize_judgment_for_trace(j, is_draft)) is not None]
    judgments_by_id = {nj["id"]: nj for nj in norm_judgments}
    examples = _extract_native_examples(doc, is_draft) if isinstance(doc, dict) else []
    ex_count_by_jid: dict[str, int] = {}

    for ex in examples:
        jid = ex.get("judgment_id")
        if isinstance(jid, str):
            ex_count_by_jid[jid] = ex_count_by_jid.get(jid, 0) + 1
        nb, na = _normalize_for_compare(ex["before"]), _normalize_for_compare(ex["after"])
        is_degen = (
            not na or bool(_PLACEHOLDER_TEXT_RE.match(ex["after"])) or _meaningful_char_count(na) < 3
            or (ex["has_before"] and (not nb or nb == na or bool(_PLACEHOLDER_TEXT_RE.match(ex["before"])) or _meaningful_char_count(nb) < 3))
        )
        if is_degen:
            errors.append({"code": CODE_EXEMPLAR_DEGENERATE_PAIR, "severity": "error", "item_id": ex["id"], "judgment_id": jid,
                           "field": ex["field"], "reason": "degenerate_exemplar_pair",
                           "message": f'Example "{ex["id"]}" has empty, placeholder, or identical before/after text.'})
        note, note_chars = ex["contrast_note"], _meaningful_char_count(ex["contrast_note"])
        if not note or _PLACEHOLDER_TEXT_RE.match(note) or note_chars < 12:
            reason = "empty_contrast_note" if not note else ("placeholder_contrast_note" if _PLACEHOLDER_TEXT_RE.match(note) else "short_contrast_note")
            errors.append({"code": CODE_EXEMPLAR_MISSING_CONTRAST, "severity": "error", "item_id": ex["id"], "judgment_id": jid,
                           "field": f'{ex["field"]}.application', "reason": reason, "meaningful_chars": note_chars, "min_meaningful_chars": 12,
                           "message": f'Example "{ex["id"]}" contrast rationale requires >= 12 meaningful characters (got {note_chars}).'})
        parent = judgments_by_id.get(jid) if isinstance(jid, str) else None
        if parent and not is_degen:
            contra = detect_exemplar_prose_contradiction({"accepted_after": ex["after"]}, parent)
            if contra:
                errors.append({"code": CODE_EXEMPLAR_PROSE_CONTRADICTION, "severity": "error", "item_id": ex["id"], "judgment_id": parent["id"],
                               "field": f'{ex["field"]}.result', "reason": contra["reason"],
                               "message": f'Example "{ex["id"]}" contradicts parent judgment "{parent["id"]}" ({contra["reason"]}).' if allow_read else f'Example "{ex["id"]}" contradicts its parent judgment.'})

    for idx, nj in enumerate(norm_judgments):
        if not (nj["boundaries"] or nj["exception_count"] > 0 or nj["misuse"] or ex_count_by_jid.get(nj["id"], 0) > 0) and nj["statement"] and not _EXPLICIT_BRAKE_SIGNAL_RE.search(nj["statement"]):
            warnings.append({"code": CODE_UNBRAKED_PLATITUDE, "severity": "warning", "judgment_id": nj["id"],
                             "field": f"judgments[{idx}]" if is_draft else f"/payload/judgments/{idx}", "reason": "unbraked_positive_guidance",
                             "message": f'Judgment "{nj["id"]}" states positive guidance without boundaries, exceptions, misuse, or a contrastive example.'})

    status = "errors" if errors else ("warnings" if warnings else "clean")
    return {"status": status, "ok": not errors, "error_count": len(errors), "warning_count": len(warnings),
            "example_count": len(examples), "errors": errors, "warnings": warnings, "action_authorized": False}


def _parse_json_dict(raw: str) -> Optional[dict[str, Any]]:
    try:
        obj = json.loads(raw) if raw and raw.strip() else None
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def _load_compiled_payload_for_fallback(kdna_path: Path, allow_read: bool) -> Optional[dict[str, Any]]:
    read_res = kdna_native.read(str(kdna_path), allow_read=allow_read, mode="whole_asset", view="raw")
    dig_a = (((read_res.get("envelope") or {}).get("digests") or {}).get("A") or {}).get("observed") if read_res.get("ok") else None
    if isinstance(dig_a, str) and dig_a:
        opened = kdna_native.source_open(str(kdna_path), dig_a)
        edits = (opened.get("result") or {}).get("edits") if opened.get("ok") else None
        if isinstance(edits, dict) and isinstance(edits.get("payload"), dict):
            return edits["payload"]
    return None


def run_cli_trace_check(
    target: str | Path | dict[str, Any], *, allow_read: bool = True, fallback_to_local: bool = True,
    timeout: int = kdna_native.DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Delegate to ``kdna lint --trace-check`` when supported; otherwise combine ``kdna lint`` + minimal local fallback."""
    temp_ctx: Optional[tempfile.TemporaryDirectory[str]] = None
    doc_for_fallback: Optional[dict[str, Any]] = None
    try:
        if isinstance(target, dict):
            doc_for_fallback = target
            temp_ctx = tempfile.TemporaryDirectory(prefix="kdna-trace-check-")
            target_path = Path(temp_ctx.name) / "draft.json"
            target_path.write_text(json.dumps(target, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            target_path = Path(target).expanduser().resolve()
            if target_path.suffix.lower() == ".json" and target_path.is_file():
                doc_for_fallback = _parse_json_dict(target_path.read_text(encoding="utf-8"))

        read_flag = ["--allow-read"] if allow_read else []
        run = kdna_native._run(["lint", str(target_path), "--trace-check", "--format", "json", *read_flag], timeout=timeout)
        parsed = _parse_json_dict(str(run.get("stdout") or ""))
        if parsed and isinstance(parsed.get("trace_check"), dict):
            tc = parsed["trace_check"]
            return {"ok": int(tc.get("error_count") or 0) == 0, "cli_supported": True, "source": "cli",
                    "exit_code": run.get("exit_code"), "trace_check": tc, "report": parsed,
                    "versions": run.get("versions"), "action_authorized": False}

        combined = f'{run.get("stdout") or ""}\n{run.get("stderr") or ""}'.lower()
        unsupported = any(tok in combined for tok in ("--trace-check", "unknown option", "unknown flag", "unexpected option"))
        cli_lint_run = kdna_native._run(["lint", str(target_path), "--format", "json", *read_flag], timeout=timeout) if unsupported else None
        cli_lint_report = _parse_json_dict(str((cli_lint_run or {}).get("stdout") or "")) if cli_lint_run else None
        cli_lint_ok = True if cli_lint_run is None else bool(cli_lint_run.get("ok"))

        if fallback_to_local and doc_for_fallback is None and target_path.suffix.lower() == ".kdna" and target_path.is_file():
            doc_for_fallback = _load_compiled_payload_for_fallback(target_path, allow_read=allow_read)
        if fallback_to_local and doc_for_fallback is not None:
            local = run_local_trace_check(doc_for_fallback, allow_read=allow_read)
            return {"ok": bool(local["ok"] and cli_lint_ok), "cli_supported": False, "source": "local_fallback",
                    "code": CODE_CLI_TRACE_CHECK_UNSUPPORTED if unsupported else "KDNA_CLI_LINT_UNAVAILABLE",
                    "trace_check": local, "cli_lint": cli_lint_report, "cli_exit_code": run.get("exit_code"),
                    "versions": run.get("versions"), "action_authorized": False}

        return {"ok": False, "cli_supported": False, "source": "cli",
                "code": CODE_CLI_TRACE_CHECK_UNSUPPORTED if unsupported else "KDNA_CLI_LINT_FAILED",
                "message": "Bound kdna CLI does not support `lint --trace-check`." if unsupported else "CLI lint invocation failed.",
                "cli_exit_code": run.get("exit_code"), "stderr": str(run.get("stderr") or "")[:400],
                "versions": run.get("versions"), "action_authorized": False}
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()
