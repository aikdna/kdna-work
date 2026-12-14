"""Pure-text Trace-First Taste Crystallization on top of ``kdna_studio_corpus``.

Deterministic, local-first, zero-LLM pipeline that ingests pure-text engineering
and editorial traces (local ``git diff`` hunks, PR review comments, before/after
document redlines, and postmortem/feedback records) and crystallizes:

1. Negative-first candidate judgments (``boundaries`` / ``misuse`` / ``exceptions``
   prioritized ahead of positive phrasing so platitudes cannot slip through);
2. Contrastive observed ``exemplar_pairs`` (``rejected_before`` -> ``accepted_after``
   + concrete ``contrast_note`` + passive ``artifact_anchor``);
3. Honest ``open_questions`` (``state`` in ``open | declined | conflicted`` with
   strict ``basis.kind == state``, permanently isolated from ``Relationship``
   graphs and brake closures);
4. Optional verifiable ``premises`` (passive ``verify_hint`` only; executable
   shell/script snippets refused);
5. Canonical ``kdna.draft/1`` JSON emitting top-level ``asset.extensions`` with
   ``critical: false`` ONLY, 100% backward compatible with Container ``0.6.0``;
6. Deterministic local pre-compile trace-check gate mirroring
   ``kdna lint --trace-check``, plus an optional CLI integration helper;
7. A concise Stage A/B 100% human-sovereign triage packet (Adopt / Revise /
   Reject) that NEVER auto-applies or auto-signs (``human_only``,
   ``auto_apply_allowed: false``, ``action_authorized: false``).
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import kdna_studio_corpus as _corpus
from .kdna_studio_corpus import (
    AUTHORITY_RANK_AUTHOR,
    AUTHORITY_RANK_EXTERNAL,
    AUTHORITY_RANK_FEEDBACK,
    AUTHORITY_RANK_NOTES_TASKS,
    assign_authority_rank,
    authority_label,
    extract_feedback_history_corpus,
    extract_git_repo_corpus,
    reduce_claims_by_authority,
)
from .tools import kdna_native

# --------------------------------------------------------------------------- #
# Experimental Carrier Contract Constants (`kdna.contract.exp-carrier/0.6`)
# --------------------------------------------------------------------------- #

DRAFT_FORMAT = "kdna.draft/1"

EXP_EXEMPLAR_PAIRS_ID = "ext:kdna-exp-exemplar-pairs"
EXP_EXEMPLAR_PAIRS_DEFINITION = "kdna.exp.exemplar-pairs/0.1"
EXP_OPEN_QUESTIONS_ID = "ext:kdna-exp-open-questions"
EXP_OPEN_QUESTIONS_DEFINITION = "kdna.exp.open-questions/0.1"
EXP_PREMISES_ID = "ext:kdna-exp-premises"
EXP_PREMISES_DEFINITION = "kdna.exp.premises/0.1"
EXP_SCHEMA_VERSION = "0.1"

EXP_CARRIER_MAX_DEPTH = 16
EXP_CARRIER_MAX_TEXT_CHARS = 4096
EXP_CARRIER_MAX_TOTAL_BYTES = 256 * 1024
EXP_EXEMPLAR_PAIRS_MAX_ITEMS = 128
EXP_OPEN_QUESTIONS_MAX_ITEMS = 512
EXP_PREMISES_MAX_ITEMS = 128

EXP_CARRIERS_BY_ID: dict[str, str] = {
    EXP_EXEMPLAR_PAIRS_ID: EXP_EXEMPLAR_PAIRS_DEFINITION,
    EXP_OPEN_QUESTIONS_ID: EXP_OPEN_QUESTIONS_DEFINITION,
    EXP_PREMISES_ID: EXP_PREMISES_DEFINITION,
}
EXP_CARRIERS_BY_DEF: dict[str, str] = {
    EXP_EXEMPLAR_PAIRS_DEFINITION: EXP_EXEMPLAR_PAIRS_ID,
    EXP_OPEN_QUESTIONS_DEFINITION: EXP_OPEN_QUESTIONS_ID,
    EXP_PREMISES_DEFINITION: EXP_PREMISES_ID,
}

# Diagnostic & lint codes aligned with `kdna lint --trace-check`
CODE_EXT_SCHEMA_INVALID = "KDNA_LINT_EXT_SCHEMA_INVALID"
CODE_EXT_DANGLING_JUDGMENT_REF = "KDNA_LINT_EXT_DANGLING_JUDGMENT_REF"
CODE_EXT_DUPLICATE_ID = "KDNA_LINT_EXT_DUPLICATE_ID"
CODE_OPEN_QUESTION_IN_RELATIONSHIP = "KDNA_LINT_OPEN_QUESTION_IN_RELATIONSHIP"
CODE_EXEMPLAR_PROSE_CONTRADICTION = "KDNA_LINT_EXEMPLAR_PROSE_CONTRADICTION"
CODE_EXEMPLAR_DEGENERATE_PAIR = "KDNA_LINT_EXEMPLAR_DEGENERATE_PAIR"
CODE_EXEMPLAR_MISSING_CONTRAST = "KDNA_LINT_EXEMPLAR_MISSING_CONTRAST"
CODE_UNBRAKED_PLATITUDE = "KDNA_LINT_UNBRAKED_PLATITUDE"
CODE_NON_TEXT_REJECTED = "KDNA_TRACE_NON_TEXT_REJECTED"
CODE_CLI_TRACE_CHECK_UNSUPPORTED = "KDNA_CLI_TRACE_CHECK_UNSUPPORTED"

_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_CONTROL_CHAR_RE = re.compile(r"[\u0000-\u001f\u007f-\u009f]")
_FORBIDDEN_MEDIA_TYPE_RE = re.compile(r"^(?:audio|video|image)/", re.IGNORECASE)
_EMBEDDED_BINARY_RE = re.compile(r"\bdata:[^;\s]+;base64,", re.IGNORECASE)
_EXEC_HINT_RE = re.compile(
    r"(?:^|\s)#!\/|\$\([^)]+\)|(?:^|\s)(?:bash|sh|zsh|dash|powershell|pwsh|cmd)\s+(?:-c|\/c|-command)\b"
    r"|\|\s*(?:sh|bash|zsh|dash|python3?|node|perl|pwsh|powershell)\b"
    r"|(?:&&|\|\|)\s*[a-z0-9_./-]+"
    r"|;\s*(?:rm|curl|wget|bash|sh|python3?|node|perl|nc|chmod|chown|sudo)\b"
    r"|<script\b"
    r"|\b(?:eval|exec|execSync|spawnSync|Function)\s*\("
    r"|`[^`]*(?:\|\s*(?:sh|bash)|&&|\|\||;\s*rm\b|\b(?:curl|wget)\s+)[^`]*`",
    re.IGNORECASE,
)

_BINARY_FILE_EXTENSIONS = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".icns", ".tiff", ".heic",
        ".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v",
        ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg",
        ".pdf", ".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".dmg", ".pkg",
        ".sqlite", ".db", ".wasm", ".so", ".dylib", ".dll", ".exe", ".bin",
        ".woff", ".woff2", ".ttf", ".otf",
    }
)

# --------------------------------------------------------------------------- #
# Deterministic Stance / Polarity & Contradiction Lexicon
# (100% aligned with `kdna lint --trace-check` and `kdna resolve`)
# --------------------------------------------------------------------------- #

_EN_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "onto", "over", "under", "about",
        "when", "where", "while", "before", "after", "must", "should", "shall", "will", "would", "could",
        "may", "might", "can", "cannot", "only", "all", "any", "each", "every", "some", "none", "more",
        "most", "less", "very", "just", "also", "then", "than", "such", "same", "other", "both", "either",
        "neither", "not", "without", "within", "across", "during", "using", "used", "use", "make", "made",
        "keep", "kept", "need", "needs", "needed", "have", "has", "had", "are", "was", "were", "being",
        "been", "does", "did", "doing", "done", "their", "there", "these", "those", "your", "our", "its",
        "between", "through", "never", "always", "allow", "allowed", "forbid", "forbidden", "prohibit", "prohibited",
        "ban", "banned", "permit", "permitted", "skip", "bypass", "require", "required", "mandatory", "optional",
        "block", "blocked", "enable", "enabled", "disable", "disabled", "reject", "rejected", "accept", "accepted",
    }
)
_ZH_PARTICLES = frozenset("的了在是和与或对将把被给让使为中上下时内所有任何必须禁止不得允许跳过绕过")

_NEGATED_ALLOW_RE = re.compile(
    r"\b(?:never|do\s+not|don't|must\s+not|shall\s+not|cannot|can't|not|forbid|prohibit|ban)\s+"
    r"(?:to\s+)?(?:allow|permit|enable|skip|bypass|waive|accept|upload|send|transmit|auto[- ]?approve|auto[- ]?deploy)\b"
    r"|(?:禁止|严禁|不得|不允许|不可|不准)(?:允许|放行|跳过|绕过|免除|直接|自动)",
    re.IGNORECASE,
)
_NEGATED_PROTECT_RE = re.compile(
    r"\b(?:never|do\s+not|don't|must\s+not|shall\s+not|avoid|stop|skip|bypass|waive|disable|no\s+need\s+to)\s+"
    r"(?:to\s+)?(?:encrypt(?:ing|ed|ion)?|redact(?:ing|ed|ion)?|anonymiz(?:e|ing|ed|ation)|mask(?:ing|ed)?|"
    r"sanitiz(?:e|ing|ed)|verify(?:ing)?|validat(?:e|ing|ion)|review(?:ing|s|ers?)?|canary(?:\s+approval)?|"
    r"audit(?:ing)?|hash(?:ing)?|sign(?:ing)?|enforc(?:e|ing))\b"
    r"|(?:无需|不用|不必|不要|不|避免|取消|跳过|绕过|免除|关闭)(?:加密|脱敏|审核|复核|审批|校验|验证|签名|审计)",
    re.IGNORECASE,
)
_PROHIBIT_RE = re.compile(
    r"\b(?:never|forbid|forbidden|prohibit|prohibited|ban|banned|disallow|disallowed|block|blocked|deny|denied|"
    r"reject|rejected|refuse|refused|must\s+not|shall\s+not|cannot|can't|do\s+not|don't|halt|stop|fail[- ]closed|"
    r"require[sd]?|mandatory|strictly|redact(?:ed|ion)?|encrypt(?:ed|ion)?|offline[- ]only|local[- ]only)\b"
    r"|(?:禁止|严禁|不得|不允许|不可|不准|必须|强制|拒绝|阻断|停用|关闭|不可跳过|零容忍|脱敏|加密|仅限本地)",
    re.IGNORECASE,
)
_ALLOW_RE = re.compile(
    r"\b(?:allow|allowed|permit|permitted|skip|skipped|bypass|bypassed|waive|waived|relax|relaxed|"
    r"auto[- ]?approve|auto[- ]?deploy|always\s+allow|ignore|override|unrestricted|plaintext|unredacted|"
    r"unencrypted|fail[- ]open)\b"
    r"|(?:允许|放行|跳过|绕过|免除|放宽|自动通过|直接发送|无需|不经|忽略|豁免|明文|未加密|未脱敏)",
    re.IGNORECASE,
)

_OPPOSING_CONCEPT_PAIRS: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (
        re.compile(r"\b(?:encrypt(?:ed|ion)?|redact(?:ed|ion)?|anonymiz(?:e|ed|ation))\b|加密|脱敏", re.IGNORECASE),
        re.compile(r"\b(?:unencrypted|plaintext|unredacted|raw\s+pii)\b|明文|未脱敏|未加密", re.IGNORECASE),
    ),
    (
        re.compile(r"\b(?:block|deny|reject|forbid|prohibit|ban|halt|never)\b|禁止|严禁|不得|拒绝|阻断", re.IGNORECASE),
        re.compile(r"\b(?:allow|permit|auto[- ]?approve|auto[- ]?deploy)\b|允许|放行|自动通过", re.IGNORECASE),
    ),
    (
        re.compile(r"\b(?:mandatory|require[sd]?|must|cannot\s+skip)\b|必须|强制|不可跳过", re.IGNORECASE),
        re.compile(r"\b(?:skip|bypass|waive)\b|跳过|绕过|无需|免除", re.IGNORECASE),
    ),
    (
        re.compile(r"\b(?:fail[- ]closed)\b", re.IGNORECASE),
        re.compile(r"\b(?:fail[- ]open|ignore\s+errors?)\b", re.IGNORECASE),
    ),
    (
        re.compile(r"\b(?:local[- ]only|offline[- ]only)\b|仅限本地", re.IGNORECASE),
        re.compile(
            r"\b(?:external\s+llm|third[- ]party\s+api|cloud\s+upload|send\s+externally)\b|外部大模型|上传云端|发往外部",
            re.IGNORECASE,
        ),
    ),
)

_PLACEHOLDER_TEXT_RE = re.compile(
    r"^(?:todo\b.*|tbd\b.*|n\/?a|none|placeholder|fixme\b.*|xxx+|\.+|-+|待补充.*|待定.*|暂无.*|略)$",
    re.IGNORECASE,
)
_EXPLICIT_BRAKE_SIGNAL_RE = re.compile(
    r"\b(?:never|do\s+not|don't|must\s+not|shall\s+not|cannot|can't|forbid|forbidden|prohibit|prohibited|"
    r"ban|banned|reject|rejected|refuse|refused|block|blocked|deny|denied|stop|halt|avoid|unless|except|"
    r"instead\s+of|rather\s+than)\b"
    r"|(?:绝不|不要|不得|不允许|不可|不准|禁止|严禁|拒绝|阻断|停用|停止|避免|除非|除了|宁可|而不是)",
    re.IGNORECASE,
)
_LOCAL_NEGATION_WINDOW_RE = re.compile(
    r"(?:\b(?:never|do\s+not|don't|must\s+not|avoid|forbid|prohibit|ban|without|not|remove|drop|strip|omit)\b"
    r"|(?:禁止|严禁|不要|不得|不可|避免|去掉|移除|删除|杜绝|不写|不用|不加))\s*$",
    re.IGNORECASE,
)
_QUOTED_LITERAL_RE = re.compile(
    r'(?:"([^"\n]{3,80})"|\'([^\'\n]{3,80})\'|`([^`\n]{3,80})`|「([^」\n]{2,80})」|『([^』\n]{2,80})』)'
)
_NEGATIVE_GUARDRAIL_CUE_RE = re.compile(
    r"(?:\b(?:never|do\s+not|don't|must\s+not|avoid|forbid|prohibit|ban|stop|reject|anti-?pattern|misuse|"
    r"boundary|limit|except|unless|instead\s+of|rather\s+than|fail[- ]closed)\b"
    r"|(?:严禁|禁止|不得|不要|绝不|避免|切忌|反例|误用|边界|例外|除非|而不是|宁可))",
    re.IGNORECASE,
)
_OPEN_QUESTION_CUE_RE = re.compile(
    r"(?:\b(?:open\s+question|unresolved|tbd|to\s+be\s+decided|still\s+debating|not\s+decided\s+yet|"
    r"needs\s+decision|undecided)\b|(?:未决|待定|存疑|尚未定论|待确认|待讨论))",
    re.IGNORECASE,
)
_DECLINED_CUE_RE = re.compile(
    r"(?:\b(?:explicitly\s+declined|declined\s+to\s+decide|out\s+of\s+scope\s+for\s+now|deferred\s+by)\b"
    r"|(?:明确拒答|暂不表态|显式拒绝定论))",
    re.IGNORECASE,
)
_PREMISE_CUE_RE = re.compile(
    r"(?:\b(?:as\s+of|premise|assumption|currently\s+pinned|verify\s+by|check\s+current)\b"
    r"|(?:前提|假设|截至|核验方式))",
    re.IGNORECASE,
)
_LOCAL_ABS_PATH_RE = re.compile(r"(?:" + "/" + r"Users/[^/\s]+|/home/[^/\s]+|[A-Za-z]:\\Users\\[^\\\s]+)")

# --------------------------------------------------------------------------- #
# Low-level Pure-Text, Identifier & SemanticValue Helpers
# --------------------------------------------------------------------------- #


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_utc_iso(override: Optional[str] = None) -> str:
    if isinstance(override, str) and _is_valid_utc_timestamp(override.strip()):
        return override.strip()
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_ymd(now_iso: Optional[str] = None) -> str:
    iso = _now_utc_iso(now_iso)
    return iso[:10]


def _is_well_formed_string(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    for ch in value:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            return False
    return True


def _is_core_identifier(value: Any) -> bool:
    if not isinstance(value, str) or not value or not value.strip():
        return False
    if not _is_well_formed_string(value):
        return False
    if _CONTROL_CHAR_RE.search(value):
        return False
    return len(value.encode("utf-8")) <= 256


def _is_valid_calendar_date(value: Any) -> bool:
    if not isinstance(value, str) or not _DATE_ONLY_RE.match(value):
        return False
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return False
    return parsed.isoformat() == value


def _is_valid_utc_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not _ISO_UTC_RE.match(value):
        return False
    if not _is_valid_calendar_date(value[:10]):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _canonical_json(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ",".join(_canonical_json(v) for v in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value.keys())
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{_canonical_json(value[k])}" for k in keys) + "}"
    if value is None:
        return "null"
    return json.dumps(value, ensure_ascii=False)


def _slugify_id(raw: str, fallback: str = "trace-taste") -> str:
    low = re.sub(r"[^a-z0-9._-]+", "-", _text(raw).lower())
    low = re.sub(r"-{2,}", "-", low).strip(".-_")
    if not low or not _SLUG_RE.match(low):
        low = fallback
    return low[:64]


def _sanitize_locator(raw: str, fallback: str = "local-trace") -> str:
    cleaned = _text(raw)
    if not cleaned:
        return fallback
    cleaned = _LOCAL_ABS_PATH_RE.sub("<workspace>", cleaned)
    cleaned = cleaned.replace("\\", "/")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:240] or fallback


def _check_pure_text_payload(
    *,
    text: str = "",
    media_type: str = "",
    path_hint: str = "",
) -> Optional[str]:
    """Enforce pure-text trace ingestion (zero video/audio/screen binary or PII blobs)."""
    mt = _text(media_type).lower()
    if mt and _FORBIDDEN_MEDIA_TYPE_RE.match(mt):
        return f"non-text media_type rejected: {mt}"
    ext = Path(path_hint).suffix.lower() if path_hint else ""
    if ext in _BINARY_FILE_EXTENSIONS:
        return f"binary/media file extension rejected: {ext}"
    if "\x00" in (text or ""):
        return "binary NUL byte detected in trace payload"
    if _EMBEDDED_BINARY_RE.search(text or ""):
        return "embedded base64 binary data URI rejected"
    return None


def _truncate_text(text: str, max_chars: int = EXP_CARRIER_MAX_TEXT_CHARS) -> str:
    cleaned = _text(text)
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3].rstrip() + "..."


def _normalize_for_pair_compare(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    chars: list[str] = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat.startswith(("P", "S")):
            chars.append(" ")
        else:
            chars.append(ch)
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def _meaningful_char_count(text: str) -> int:
    count = 0
    for ch in str(text or ""):
        if unicodedata.category(ch).startswith(("L", "N")):
            count += 1
    return count


def _normalize_stem(word: str) -> str:
    if len(word) > 5 and word.endswith("ing"):
        return word[:-3]
    if len(word) > 4 and word.endswith("ed"):
        return word[:-2]
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _extract_topic_tokens(text: str) -> set[str]:
    low = str(text or "").lower()
    tokens: set[str] = set()
    for raw in re.findall(r"[a-z0-9][a-z0-9_-]{1,}", low):
        for part in re.split(r"[_-]+", raw):
            if len(part) < 2 or part in _EN_STOPWORDS:
                continue
            stem = _normalize_stem(part)
            if len(stem) >= 2 and stem not in _EN_STOPWORDS:
                tokens.add(stem)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", low):
        chars = [ch for ch in run if ch not in _ZH_PARTICLES]
        for i in range(len(chars) - 1):
            tokens.add(chars[i] + chars[i + 1])
    return tokens


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def classify_stance(statement_text: str) -> dict[str, Any]:
    """Deterministic stance polarity classifier mirroring `kdna lint --trace-check`."""
    raw = str(statement_text or "")
    negated_allow = _NEGATED_ALLOW_RE.findall(raw)
    after_neg_allow = _NEGATED_ALLOW_RE.sub(" ", raw)
    negated_protect = _NEGATED_PROTECT_RE.findall(after_neg_allow)
    stripped = _NEGATED_PROTECT_RE.sub(" ", after_neg_allow)
    prohibit_hits = [*negated_allow, *_PROHIBIT_RE.findall(stripped)]
    allow_hits = [*negated_protect, *_ALLOW_RE.findall(stripped)]

    polarity = "neutral"
    if prohibit_hits and not allow_hits:
        polarity = "prohibit"
    elif allow_hits and not prohibit_hits:
        polarity = "allow"
    elif len(prohibit_hits) > len(allow_hits):
        polarity = "prohibit"
    elif len(allow_hits) > len(prohibit_hits):
        polarity = "allow"

    return {
        "polarity": polarity,
        "prohibit_markers": sorted({m.lower() for m in prohibit_hits}),
        "allow_markers": sorted({m.lower() for m in allow_hits}),
    }


def _has_opposing_concept_pair(stmt_a: str, stmt_b: str) -> bool:
    left_a = _NEGATED_PROTECT_RE.sub(" ", str(stmt_a or ""))
    right_a = _NEGATED_ALLOW_RE.sub(" ", str(stmt_a or ""))
    left_b = _NEGATED_PROTECT_RE.sub(" ", str(stmt_b or ""))
    right_b = _NEGATED_ALLOW_RE.sub(" ", str(stmt_b or ""))
    for re_left, re_right in _OPPOSING_CONCEPT_PAIRS:
        if (re_left.search(left_a) and re_right.search(right_b)) or (
            re_right.search(right_a) and re_left.search(left_b)
        ):
            return True
    return False


def _extract_quoted_literals(text: str) -> list[str]:
    out: list[str] = []
    for match in _QUOTED_LITERAL_RE.finditer(str(text or "")):
        val = next((g for g in match.groups() if g is not None), "").strip()
        if val and _meaningful_char_count(val) >= 2:
            out.append(val)
    return out


def _contains_unnegated_literal(haystack: str, literal: str) -> bool:
    hay = str(haystack or "")
    hay_lower = hay.lower()
    lit_lower = literal.lower()
    pos = hay_lower.find(lit_lower)
    while pos != -1:
        prefix = hay[max(0, pos - 32) : pos]
        if not _LOCAL_NEGATION_WINDOW_RE.search(prefix):
            return True
        pos = hay_lower.find(lit_lower, pos + len(lit_lower))
    return False


def _is_valid_semantic_value(sv: Any, depth: int = 0) -> bool:
    if depth > 32 or not isinstance(sv, dict) or not isinstance(sv.get("kind"), str):
        return False
    kind = sv["kind"]
    keys = set(sv.keys())
    if kind == "null":
        return keys == {"kind", "value"} and sv.get("value") is None
    if kind == "boolean":
        return keys == {"kind", "value"} and isinstance(sv.get("value"), bool)
    if kind == "number":
        val = sv.get("value")
        return (
            keys == {"kind", "value"}
            and isinstance(val, (int, float))
            and not isinstance(val, bool)
            and math.isfinite(val)
        )
    if kind == "text":
        return keys == {"kind", "value"} and _is_well_formed_string(sv.get("value"))
    if kind == "list":
        items = sv.get("items")
        return keys == {"kind", "items"} and isinstance(items, list) and all(
            _is_valid_semantic_value(item, depth + 1) for item in items
        )
    if kind == "record":
        fields = sv.get("fields")
        if keys != {"kind", "fields"} or not isinstance(fields, list):
            return False
        seen_names: set[str] = set()
        for field in fields:
            if not isinstance(field, dict) or set(field.keys()) != {"name", "value"}:
                return False
            name = field.get("name")
            if not _is_core_identifier(name) or name in seen_names:
                return False
            seen_names.add(name)
            if not _is_valid_semantic_value(field.get("value"), depth + 1):
                return False
        return True
    return False


def _from_semantic_value(sv: Any, depth: int = 0) -> Any:
    if depth > 32 or not isinstance(sv, dict):
        return sv
    kind = sv.get("kind")
    if kind == "null":
        return None
    if kind in ("boolean", "number", "text"):
        return sv.get("value")
    if kind == "list" and isinstance(sv.get("items"), list):
        return [_from_semantic_value(item, depth + 1) for item in sv["items"]]
    if kind == "record" and isinstance(sv.get("fields"), list):
        out: dict[str, Any] = {}
        for field in sv["fields"]:
            if isinstance(field, dict) and isinstance(field.get("name"), str):
                out[field["name"]] = _from_semantic_value(field.get("value"), depth + 1)
        return out
    return sv


def _is_plain_encodable_json(val: Any, depth: int = 0) -> bool:
    if depth > 32:
        return False
    if val is None or isinstance(val, bool):
        return True
    if isinstance(val, (int, float)):
        return math.isfinite(val)
    if isinstance(val, str):
        return _is_well_formed_string(val)
    if isinstance(val, list):
        return all(_is_plain_encodable_json(item, depth + 1) for item in val)
    if isinstance(val, dict):
        for k, v in val.items():
            if not _is_core_identifier(k):
                return False
            if not _is_plain_encodable_json(v, depth + 1):
                return False
        return True
    return False


# --------------------------------------------------------------------------- #
# 1. Pure-Text Trace Ingestion (Git Diffs, PR Reviews, Redlines, Feedback)
# --------------------------------------------------------------------------- #


def _parse_unified_diff_files(diff_text: str) -> list[dict[str, Any]]:
    """Parse unified git diff text into per-file pure-text before/after blocks."""
    files: list[dict[str, Any]] = []
    current_path = ""
    is_binary = False
    removed_lines: list[str] = []
    added_lines: list[str] = []
    hunk_headers: list[str] = []

    def _flush() -> None:
        nonlocal current_path, is_binary, removed_lines, added_lines, hunk_headers
        if current_path and not is_binary and (removed_lines or added_lines):
            files.append(
                {
                    "path": current_path,
                    "hunks": list(hunk_headers),
                    "removed": "\n".join(removed_lines).strip(),
                    "added": "\n".join(added_lines).strip(),
                }
            )
        current_path = ""
        is_binary = False
        removed_lines = []
        added_lines = []
        hunk_headers = []

    for line in (diff_text or "").splitlines():
        if line.startswith("diff --git "):
            _flush()
            m = re.match(r"^diff --git a/(.+?) b/(.+)$", line)
            current_path = m.group(2).strip() if m else ""
            if Path(current_path).suffix.lower() in _BINARY_FILE_EXTENSIONS:
                is_binary = True
            continue
        if line.startswith("Binary files ") or line.startswith("GIT binary patch"):
            is_binary = True
            continue
        if line.startswith("--- ") and not current_path:
            candidate = line[4:].strip()
            if candidate.startswith(("a/", "b/")):
                candidate = candidate[2:]
            if candidate != "/dev/null":
                current_path = candidate
            continue
        if line.startswith("+++ "):
            candidate = line[4:].strip()
            if candidate.startswith(("a/", "b/")):
                candidate = candidate[2:]
            if candidate != "/dev/null":
                current_path = candidate
                if Path(current_path).suffix.lower() in _BINARY_FILE_EXTENSIONS:
                    is_binary = True
            continue
        if is_binary:
            continue
        if line.startswith("@@ "):
            hunk_headers.append(line.strip())
            continue
        if line.startswith("-") and not line.startswith("--- "):
            removed_lines.append(line[1:])
        elif line.startswith("+") and not line.startswith("+++ "):
            added_lines.append(line[1:])

    _flush()
    return files


def extract_git_diff_traces(
    repo_path: str | Path,
    *,
    max_commits: int = 20,
    max_patch_chars: int = 8_000,
    default_recorded_at: Optional[str] = None,
    _base_corpus: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Read-only pure-text Git diff trace extractor (``shell=False``, ``core.fsmonitor=false``).

    Combines ``extract_git_repo_corpus`` metadata with unified pure-text diffs so
    contrastive ``rejected_before -> accepted_after`` pairs are grounded directly
    in real commit hunks without ever touching binaries, media, or repo state.
    """
    root = Path(repo_path).expanduser().resolve()
    base_corpus = (
        _base_corpus
        if isinstance(_base_corpus, dict)
        else extract_git_repo_corpus(
            root,
            include_commits=True,
            include_prs=True,
            include_adrs=True,
            max_commits=max_commits,
        )
    )
    if not base_corpus.get("ok"):
        return base_corpus

    limit = max(1, min(int(max_commits or 20), 60))
    rec_sep = "\x1e"
    field_sep = "\x1f"
    fmt = f"{rec_sep}%H{field_sep}%cI{field_sep}%an{field_sep}%s{field_sep}%b{field_sep}"
    try:
        diff_res = _corpus.subprocess.run(
            [
                "git",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(root),
                "log",
                f"-n{limit}",
                "--no-color",
                "--no-ext-diff",
                "--no-renames",
                "-p",
                "--unified=1",
                f"--format={fmt}",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "code": "KDNA_GIT_DIFF_FAILED", "error": f"git diff log failed: {exc}"}

    traces: list[dict[str, Any]] = []
    rejected_non_text: list[dict[str, Any]] = []
    fallback_ts = _now_utc_iso(default_recorded_at)

    if diff_res.returncode == 0 and diff_res.stdout:
        for raw_rec in diff_res.stdout.split(rec_sep):
            if not raw_rec.strip():
                continue
            parts = raw_rec.split(field_sep)
            if len(parts) < 6:
                continue
            full_sha = parts[0].strip()
            short_sha = full_sha[:10]
            raw_iso = parts[1].strip()
            recorded_at = _coerce_utc_iso(raw_iso, fallback_ts)
            subject = parts[3].strip()
            body = parts[4].strip()
            patch_text = parts[5][:max_patch_chars]
            rationale = f"{subject}\n{body}".strip() if body else subject

            parsed_files = _parse_unified_diff_files(patch_text)
            for pf in parsed_files:
                rel_path = _sanitize_locator(pf["path"], fallback="diff-file")
                before = _truncate_text(pf["removed"], 1800)
                after = _truncate_text(pf["added"], 1800)
                non_text_err = _check_pure_text_payload(
                    text=f"{before}\n{after}\n{rationale}",
                    media_type="text/x-diff",
                    path_hint=rel_path,
                )
                if non_text_err:
                    rejected_non_text.append(
                        {"code": CODE_NON_TEXT_REJECTED, "locator": f"git:{short_sha} {rel_path}", "reason": non_text_err}
                    )
                    continue
                if not before and not after:
                    continue
                is_pr = bool(
                    re.search(r"(?:Merge pull request #\d+|Reviewed-by:|PR #\d+|\(#\d+\))", rationale, re.IGNORECASE)
                )
                trace_body = "\n".join(
                    p
                    for p in (
                        f"Commit {short_sha} ({rel_path}): {subject}",
                        body,
                        f"Before:\n{before}" if before else "",
                        f"After:\n{after}" if after else "",
                    )
                    if p
                )
                digest = _sha256_text(f"{full_sha}:{rel_path}:{before}\n---\n{after}")
                traces.append(
                    {
                        "trace_id": f"trace-{digest.split(':')[-1][:12]}",
                        "trace_kind": "git_diff",
                        "origin": "git_pr" if is_pr else "git_commit",
                        "authority_rank": assign_authority_rank(
                            origin="git_pr" if is_pr else "git_commit",
                            ownership="works",
                        ),
                        "title": f"Git Diff · {rel_path} ({short_sha})",
                        "source_ref": f"src:git-{short_sha}",
                        "source_identity": f"git:{root.name}:{short_sha}:{rel_path}",
                        "recorded_at": recorded_at,
                        "context": f"Git revision {short_sha} touching {rel_path}: {subject}",
                        "rejected_before": before,
                        "accepted_after": after,
                        "rationale": rationale,
                        "raw_text": trace_body,
                        "artifact_anchor": {
                            "media_type": "text/x-diff",
                            "digest": digest,
                            "locator_note": _sanitize_locator(f"git:{root.name}@{short_sha} {rel_path}"),
                        },
                    }
                )

    # Include ADRs from base_corpus as Rank 2 author design traces
    for item in base_corpus.get("items") or []:
        if item.get("origin") != "git_adr":
            continue
        body = _text(item.get("text"))
        title = _text(item.get("title")) or "ADR"
        non_text_err = _check_pure_text_payload(text=body, media_type="text/markdown")
        if non_text_err:
            rejected_non_text.append({"code": CODE_NON_TEXT_REJECTED, "locator": title, "reason": non_text_err})
            continue
        digest = _sha256_text(f"adr:{title}:{body}")
        rel_name = Path(str(item.get("local_path") or title)).name
        traces.append(
            {
                "trace_id": f"trace-{digest.split(':')[-1][:12]}",
                "trace_kind": "git_adr",
                "origin": "git_adr",
                "authority_rank": AUTHORITY_RANK_AUTHOR,
                "title": title,
                "source_ref": f"src:adr-{_slugify_id(rel_name, 'adr')}",
                "source_identity": f"adr:{root.name}:{rel_name}",
                "recorded_at": fallback_ts,
                "context": f"Architecture decision record {rel_name}",
                "rejected_before": "",
                "accepted_after": "",
                "rationale": body[:1600],
                "raw_text": body,
                "artifact_anchor": {
                    "media_type": "text/markdown",
                    "digest": digest,
                    "locator_note": _sanitize_locator(f"adr:{root.name}/{rel_name}"),
                },
            }
        )

    return {
        "ok": True,
        "repo_name": root.name,
        "traces": traces,
        "rejected_non_text": rejected_non_text,
        "corpus": base_corpus,
    }


def _coerce_utc_iso(raw: Optional[str], fallback: str) -> str:
    txt = _text(raw)
    if not txt:
        return fallback
    if _is_valid_utc_timestamp(txt):
        return txt
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return fallback


def _extract_suggestion_block(comment_body: str) -> str:
    m = re.search(r"```suggestion\s*\n(.*?)```", comment_body or "", re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else ""


def _extract_before_after_from_text(text: str) -> tuple[str, str, str]:
    """Extract (before, after, rationale) from common text/redline notations."""
    raw = text or ""
    # 1. Explicit Before: ... After: ... Why/Reason: ...
    m = re.search(
        r"(?:^|\n)\s*(?:Before|Rejected|Old|原稿|改前)\s*[:：]\s*(.+?)\n+"
        r"\s*(?:After|Accepted|New|定稿|改后)\s*[:：]\s*(.+?)"
        r"(?:\n+\s*(?:Why|Reason|Contrast|Note|原因|说明)\s*[:：]\s*(.+))?$",
        raw,
        re.DOTALL | re.IGNORECASE,
    )
    if m:
        return m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()

    # 2. Inline redline ~~before~~ -> **after** or [-before-]{+after+}
    m_strike = re.search(r"~~(.+?)~~\s*(?:->|=>|→)\s*(?:\*\*(.+?)\*\*|(.+?)(?:\n|$))", raw, re.DOTALL)
    if m_strike:
        before = m_strike.group(1).strip()
        after = (m_strike.group(2) or m_strike.group(3) or "").strip()
        remainder = (raw[: m_strike.start()] + "\n" + raw[m_strike.end() :]).strip()
        return before, after, remainder

    m_critic = re.search(r"\[-(.+?)-\]\s*\{\+(.+?)\+\}", raw, re.DOTALL)
    if m_critic:
        before = m_critic.group(1).strip()
        after = m_critic.group(2).strip()
        remainder = (raw[: m_critic.start()] + "\n" + raw[m_critic.end() :]).strip()
        return before, after, remainder

    return "", "", raw.strip()


def parse_pr_review_comments(
    comments: list[dict[str, Any]] | str,
    *,
    default_recorded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Parse structured or markdown PR review comments into pure-text ``TraceRecord``s."""
    fallback_ts = _now_utc_iso(default_recorded_at)
    entries: list[dict[str, Any]] = []
    if isinstance(comments, str):
        blocks = [b.strip() for b in re.split(r"\n\s*---+\s*\n", comments) if b.strip()]
        for idx, blk in enumerate(blocks, start=1):
            entries.append({"id": f"pr-comment-{idx}", "body": blk})
    elif isinstance(comments, list):
        entries = [c for c in comments if isinstance(c, dict)]

    traces: list[dict[str, Any]] = []
    rejected_non_text: list[dict[str, Any]] = []
    open_question_candidates: list[dict[str, Any]] = []

    for idx, entry in enumerate(entries, start=1):
        pr_id = _text(entry.get("pr_id") or entry.get("id") or f"pr-{idx}")
        rel_path = _sanitize_locator(str(entry.get("path") or entry.get("file") or f"pr/{pr_id}"))
        media_type = _text(entry.get("media_type")) or "text/markdown"
        body = _text(entry.get("body") or entry.get("comment") or entry.get("text"))
        diff_hunk = _text(entry.get("diff_hunk"))
        explicit_before = _text(entry.get("rejected_before") or entry.get("before"))
        explicit_after = _text(entry.get("accepted_after") or entry.get("after") or entry.get("suggestion"))
        contrast_note = _text(entry.get("contrast_note") or entry.get("reason"))

        combined_raw = "\n".join(p for p in (body, diff_hunk, explicit_before, explicit_after, contrast_note) if p)
        non_text_err = _check_pure_text_payload(text=combined_raw, media_type=media_type, path_hint=rel_path)
        if non_text_err:
            rejected_non_text.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"pr:{pr_id} {rel_path}", "reason": non_text_err})
            continue

        before = explicit_before
        after = explicit_after
        rationale = contrast_note or body
        if not before and not after:
            suggestion = _extract_suggestion_block(body)
            if suggestion and diff_hunk:
                parsed = _parse_unified_diff_files(f"--- a/{rel_path}\n+++ b/{rel_path}\n{diff_hunk}")
                if parsed:
                    before = parsed[0]["removed"] or parsed[0]["added"]
                else:
                    ctx_lines = [
                        (ln[1:] if ln.startswith(" ") else ln)
                        for ln in diff_hunk.splitlines()
                        if not ln.startswith("@@")
                    ]
                    before = "\n".join(ctx_lines).strip()
                after = suggestion
                rationale = re.sub(r"```suggestion.*?```", "", body, flags=re.DOTALL | re.IGNORECASE).strip() or contrast_note
            elif diff_hunk:
                parsed = _parse_unified_diff_files(f"--- a/{rel_path}\n+++ b/{rel_path}\n{diff_hunk}")
                if parsed:
                    before = parsed[0]["removed"]
                    after = parsed[0]["added"]
            if not before and not after:
                b_txt, a_txt, rem = _extract_before_after_from_text(body)
                if b_txt and a_txt:
                    before, after = b_txt, a_txt
                    if rem and not contrast_note:
                        rationale = rem

        recorded_at = _coerce_utc_iso(entry.get("created_at") or entry.get("recorded_at"), fallback_ts)
        source_ref = f"src:pr-{_slugify_id(pr_id, f'pr-{idx}')}"

        # Detect explicit or text-cued open / declined / conflicted questions
        explicit_state = _text(entry.get("open_question_state") or entry.get("state")).lower()
        question_text = _text(entry.get("question"))
        if explicit_state in ("open", "declined", "conflicted"):
            oq = _build_open_question_candidate(
                raw_id=_text(entry.get("open_question_id")) or f"oq:pr-{_slugify_id(pr_id, str(idx))}",
                question=question_text or _first_question_or_line(body, fallback=f"Unresolved review question in {pr_id}"),
                state=explicit_state,
                recorded_at=recorded_at,
                scope_note=_text(entry.get("scope_note")) or f"Raised during PR review {pr_id} ({rel_path})",
                source_refs=[source_ref],
                context_note=_text(entry.get("context_note")) or body[:320],
                declined_by=entry.get("declined_by") or _text(entry.get("reviewer") or entry.get("author")),
                declined_at=_coerce_utc_iso(entry.get("declined_at"), recorded_at),
                decline_note=_text(entry.get("decline_note")) or body[:320],
                conflicting_source_refs=entry.get("conflicting_source_refs"),
                conflict_summary=_text(entry.get("conflict_summary")) or body[:320],
            )
            if oq:
                open_question_candidates.append(oq)
        elif not before and not after and (_OPEN_QUESTION_CUE_RE.search(body) or _DECLINED_CUE_RE.search(body)):
            inferred_state = "declined" if _DECLINED_CUE_RE.search(body) else "open"
            oq = _build_open_question_candidate(
                raw_id=f"oq:pr-{_slugify_id(pr_id, str(idx))}",
                question=_first_question_or_line(body, fallback=f"Unresolved review question in {pr_id}"),
                state=inferred_state,
                recorded_at=recorded_at,
                scope_note=f"Captured from PR review {pr_id} ({rel_path})",
                source_refs=[source_ref],
                context_note=body[:320],
                declined_by=_text(entry.get("reviewer") or entry.get("author") or "author"),
                declined_at=recorded_at,
                decline_note=body[:320],
            )
            if oq:
                open_question_candidates.append(oq)

        if not combined_raw:
            continue

        digest = _sha256_text(f"pr:{pr_id}:{rel_path}:{before}\n---\n{after}\n---\n{rationale}")
        rank = assign_authority_rank(
            origin="correction" if entry.get("is_author_override") else "git_pr",
            ownership="works",
            explicit_rank=entry.get("authority_rank"),
        )
        line_note = f":{entry['line']}" if isinstance(entry.get("line"), int) else ""
        traces.append(
            {
                "trace_id": f"trace-{digest.split(':')[-1][:12]}",
                "trace_kind": "pr_review",
                "origin": "git_pr",
                "authority_rank": rank,
                "title": _text(entry.get("title")) or f"PR Review · {pr_id} ({rel_path}{line_note})",
                "source_ref": source_ref,
                "source_identity": f"pr:{pr_id}:{rel_path}{line_note}",
                "recorded_at": recorded_at,
                "context": _text(entry.get("context")) or f"PR review comment on {pr_id} ({rel_path}{line_note})",
                "rejected_before": _truncate_text(before, 1800),
                "accepted_after": _truncate_text(after, 1800),
                "rationale": _truncate_text(rationale, 1800),
                "raw_text": combined_raw,
                "artifact_anchor": {
                    "media_type": media_type if media_type else "text/markdown",
                    "digest": digest,
                    "locator_note": _sanitize_locator(f"pr:{pr_id} {rel_path}{line_note}"),
                },
                "boundaries_hint": _text(entry.get("boundaries")),
                "misuse_hint": entry.get("misuse") if isinstance(entry.get("misuse"), list) else [],
                "premise_hint": entry.get("premise") if isinstance(entry.get("premise"), dict) else None,
            }
        )

    return {
        "ok": True,
        "traces": traces,
        "open_questions": open_question_candidates,
        "rejected_non_text": rejected_non_text,
    }


def parse_document_redlines(
    redlines: list[dict[str, Any]] | str,
    *,
    default_recorded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Parse before/after document redlines (structured dicts, unified diff, or inline markup)."""
    fallback_ts = _now_utc_iso(default_recorded_at)
    entries: list[dict[str, Any]] = []
    if isinstance(redlines, str):
        if "diff --git " in redlines or ("--- " in redlines and "+++ " in redlines):
            for idx, pf in enumerate(_parse_unified_diff_files(redlines), start=1):
                entries.append(
                    {
                        "id": f"redline-diff-{idx}",
                        "path": pf["path"],
                        "rejected_before": pf["removed"],
                        "accepted_after": pf["added"],
                        "reason": f"Document redline in {pf['path']}",
                    }
                )
        else:
            blocks = [b.strip() for b in re.split(r"\n\s*---+\s*\n", redlines) if b.strip()]
            for idx, blk in enumerate(blocks, start=1):
                b_txt, a_txt, rem = _extract_before_after_from_text(blk)
                entries.append(
                    {
                        "id": f"redline-{idx}",
                        "rejected_before": b_txt,
                        "accepted_after": a_txt,
                        "reason": rem,
                        "raw_text": blk,
                    }
                )
    elif isinstance(redlines, list):
        entries = [r for r in redlines if isinstance(r, dict)]

    traces: list[dict[str, Any]] = []
    rejected_non_text: list[dict[str, Any]] = []

    for idx, entry in enumerate(entries, start=1):
        rid = _text(entry.get("id") or f"redline-{idx}")
        rel_path = _sanitize_locator(str(entry.get("path") or entry.get("document") or f"docs/{rid}.md"))
        media_type = _text(entry.get("media_type")) or "text/markdown"
        before = _text(entry.get("rejected_before") or entry.get("before"))
        after = _text(entry.get("accepted_after") or entry.get("after"))
        rationale = _text(entry.get("contrast_note") or entry.get("reason") or entry.get("comment") or entry.get("note"))
        raw_text = _text(entry.get("raw_text")) or "\n".join(p for p in (rationale, before, after) if p)

        non_text_err = _check_pure_text_payload(text=raw_text, media_type=media_type, path_hint=rel_path)
        if non_text_err:
            rejected_non_text.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"redline:{rid} {rel_path}", "reason": non_text_err})
            continue
        if not raw_text:
            continue

        recorded_at = _coerce_utc_iso(entry.get("recorded_at"), fallback_ts)
        digest = _sha256_text(f"redline:{rid}:{rel_path}:{before}\n---\n{after}\n---\n{rationale}")
        traces.append(
            {
                "trace_id": f"trace-{digest.split(':')[-1][:12]}",
                "trace_kind": "doc_redline",
                "origin": "curated",
                "authority_rank": assign_authority_rank(
                    origin="curated",
                    ownership="works",
                    explicit_rank=entry.get("authority_rank") or AUTHORITY_RANK_AUTHOR,
                ),
                "title": _text(entry.get("title")) or f"Document Redline · {rel_path}",
                "source_ref": f"src:redline-{_slugify_id(rid, f'redline-{idx}')}",
                "source_identity": f"redline:{rid}:{rel_path}",
                "recorded_at": recorded_at,
                "context": _text(entry.get("context")) or f"Editorial redline in {rel_path}",
                "rejected_before": _truncate_text(before, 1800),
                "accepted_after": _truncate_text(after, 1800),
                "rationale": _truncate_text(rationale, 1800),
                "raw_text": raw_text,
                "artifact_anchor": {
                    "media_type": media_type,
                    "digest": digest,
                    "locator_note": _sanitize_locator(f"redline:{rid} {rel_path}"),
                },
                "boundaries_hint": _text(entry.get("boundaries")),
                "misuse_hint": entry.get("misuse") if isinstance(entry.get("misuse"), list) else [],
                "premise_hint": entry.get("premise") if isinstance(entry.get("premise"), dict) else None,
            }
        )

    return {"ok": True, "traces": traces, "rejected_non_text": rejected_non_text}


def ingest_feedback_and_postmortem_traces(
    *,
    state_root: Optional[str | Path] = None,
    postmortems: Optional[list[dict[str, Any]] | str] = None,
    proposal_ids: Optional[list[str]] = None,
    asset_id: Optional[str] = None,
    default_recorded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Ingest Rank 1 persisted feedback proposals + structured postmortem records."""
    fallback_ts = _now_utc_iso(default_recorded_at)
    traces: list[dict[str, Any]] = []
    open_question_candidates: list[dict[str, Any]] = []
    premise_candidates: list[dict[str, Any]] = []
    rejected_non_text: list[dict[str, Any]] = []

    if state_root is not None:
        fb_corpus = extract_feedback_history_corpus(
            Path(state_root),
            proposal_ids=proposal_ids,
            asset_id=asset_id,
        )
        for idx, item in enumerate(fb_corpus.get("items") or [], start=1):
            body = _text(item.get("text"))
            non_text_err = _check_pure_text_payload(text=body, media_type="text/plain")
            if non_text_err:
                rejected_non_text.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"feedback:{idx}", "reason": non_text_err})
                continue
            pid = _text(item.get("proposal_id")) or f"fb-{idx}"
            fb_draft = item.get("feedback_draft") if isinstance(item.get("feedback_draft"), dict) else {}
            digest = _sha256_text(f"feedback:{pid}:{body}")
            b_txt, a_txt, _rem = _extract_before_after_from_text(body)
            traces.append(
                {
                    "trace_id": f"trace-{digest.split(':')[-1][:12]}",
                    "trace_kind": "feedback",
                    "origin": "feedback",
                    "authority_rank": AUTHORITY_RANK_FEEDBACK,
                    "title": _text(item.get("title")) or f"Live Correction · {pid[:8]}",
                    "source_ref": f"src:feedback-{_slugify_id(pid, str(idx))}",
                    "source_identity": f"feedback:{pid}",
                    "recorded_at": fallback_ts,
                    "context": f"Live author feedback override ({pid[:12]})",
                    "rejected_before": _truncate_text(b_txt, 1800),
                    "accepted_after": _truncate_text(a_txt, 1800),
                    "rationale": _truncate_text(body, 1800),
                    "raw_text": body,
                    "artifact_anchor": {
                        "media_type": "text/plain",
                        "digest": digest,
                        "locator_note": f"feedback:{pid[:16]}",
                    },
                    "boundaries_hint": _text(fb_draft.get("boundaries")),
                    "misuse_hint": fb_draft.get("misuse") if isinstance(fb_draft.get("misuse"), list) else [],
                    "focus_hint": _text(fb_draft.get("focus")),
                    "statement_hint": _text(fb_draft.get("statement")),
                }
            )

    pm_list: list[dict[str, Any]] = []
    if isinstance(postmortems, str) and postmortems.strip():
        pm_list = [{"id": "postmortem-1", "summary": postmortems.strip()}]
    elif isinstance(postmortems, list):
        pm_list = [p for p in postmortems if isinstance(p, dict)]

    for idx, pm in enumerate(pm_list, start=1):
        pmid = _text(pm.get("id") or f"pm-{idx}")
        media_type = _text(pm.get("media_type")) or "text/markdown"
        title = _text(pm.get("title")) or f"Postmortem · {pmid}"
        before = _text(pm.get("rejected_before") or pm.get("what_went_wrong") or pm.get("before"))
        after = _text(pm.get("accepted_after") or pm.get("fix") or pm.get("after"))
        lesson = _text(pm.get("lesson") or pm.get("guardrail") or pm.get("contrast_note") or pm.get("summary"))
        raw_text = "\n".join(p for p in (title, lesson, before, after) if p)

        non_text_err = _check_pure_text_payload(text=raw_text, media_type=media_type)
        if non_text_err:
            rejected_non_text.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"postmortem:{pmid}", "reason": non_text_err})
            continue
        if not raw_text:
            continue

        recorded_at = _coerce_utc_iso(pm.get("recorded_at"), fallback_ts)
        source_ref = f"src:pm-{_slugify_id(pmid, str(idx))}"
        digest = _sha256_text(f"pm:{pmid}:{raw_text}")
        traces.append(
            {
                "trace_id": f"trace-{digest.split(':')[-1][:12]}",
                "trace_kind": "postmortem",
                "origin": "correction" if pm.get("is_live_correction") else "curated",
                "authority_rank": assign_authority_rank(
                    origin="correction" if pm.get("is_live_correction") else "curated",
                    ownership="works",
                    explicit_rank=pm.get("authority_rank") or AUTHORITY_RANK_AUTHOR,
                ),
                "title": title,
                "source_ref": source_ref,
                "source_identity": f"postmortem:{pmid}",
                "recorded_at": recorded_at,
                "context": _text(pm.get("context")) or f"Postmortem incident record {pmid}",
                "rejected_before": _truncate_text(before, 1800),
                "accepted_after": _truncate_text(after, 1800),
                "rationale": _truncate_text(lesson, 1800),
                "raw_text": raw_text,
                "artifact_anchor": {
                    "media_type": media_type,
                    "digest": digest,
                    "locator_note": _sanitize_locator(f"postmortem:{pmid}"),
                },
                "boundaries_hint": _text(pm.get("boundaries") or pm.get("boundary")),
                "misuse_hint": pm.get("misuse") if isinstance(pm.get("misuse"), list) else [],
            }
        )

        for oq_idx, raw_oq in enumerate(pm.get("open_questions") or [], start=1):
            if isinstance(raw_oq, dict):
                oq = _build_open_question_candidate(
                    raw_id=_text(raw_oq.get("id")) or f"oq:{_slugify_id(pmid, str(idx))}-{oq_idx}",
                    question=_text(raw_oq.get("question")),
                    state=_text(raw_oq.get("state") or "open").lower(),
                    recorded_at=_coerce_utc_iso(raw_oq.get("recorded_at"), recorded_at),
                    scope_note=_text(raw_oq.get("scope_note")),
                    source_refs=raw_oq.get("source_refs") or [source_ref],
                    context_note=_text(raw_oq.get("context_note")),
                    declined_by=raw_oq.get("declined_by"),
                    declined_at=_coerce_utc_iso(raw_oq.get("declined_at"), recorded_at),
                    decline_note=_text(raw_oq.get("decline_note")),
                    conflicting_source_refs=raw_oq.get("conflicting_source_refs"),
                    conflict_summary=_text(raw_oq.get("conflict_summary")),
                    related_judgment_ids=raw_oq.get("related_judgment_ids"),
                )
                if oq:
                    open_question_candidates.append(oq)

        for p_idx, raw_prem in enumerate(pm.get("premises") or [], start=1):
            if isinstance(raw_prem, dict):
                prem = _normalize_premise_candidate(
                    raw_prem,
                    default_id=f"prem:{_slugify_id(pmid, str(idx))}-{p_idx}",
                    default_as_of=_today_ymd(recorded_at),
                )
                if prem:
                    premise_candidates.append(prem)

    return {
        "ok": True,
        "traces": traces,
        "open_questions": open_question_candidates,
        "premises": premise_candidates,
        "rejected_non_text": rejected_non_text,
    }


def _first_question_or_line(text: str, *, fallback: str) -> str:
    for line in (text or "").splitlines():
        s = line.strip()
        if "?" in s or "？" in s:
            return _truncate_text(s, 220)
    first = _text((text or "").splitlines()[0]) if (text or "").splitlines() else ""
    return _truncate_text(first, 220) or fallback


def _build_open_question_candidate(
    *,
    raw_id: str,
    question: str,
    state: str,
    recorded_at: str,
    scope_note: str = "",
    source_refs: Optional[list[str]] = None,
    context_note: str = "",
    declined_by: Any = None,
    declined_at: Optional[str] = None,
    decline_note: str = "",
    conflicting_source_refs: Optional[list[str]] = None,
    conflict_summary: str = "",
    related_judgment_ids: Optional[list[str]] = None,
) -> Optional[dict[str, Any]]:
    q = _truncate_text(question, EXP_CARRIER_MAX_TEXT_CHARS)
    if not q or state not in ("open", "declined", "conflicted"):
        return None
    oq_id = raw_id if raw_id.startswith("oq:") else f"oq:{_slugify_id(raw_id, 'item')}"
    rec_ts = _coerce_utc_iso(recorded_at, _now_utc_iso())

    basis: dict[str, Any]
    if state == "open":
        basis = {"kind": "open"}
        if _text(context_note):
            basis["context_note"] = _truncate_text(context_note, EXP_CARRIER_MAX_TEXT_CHARS)
        clean_refs = list(dict.fromkeys(_text(r) for r in (source_refs or []) if _is_core_identifier(_text(r))))
        if clean_refs:
            basis["source_refs"] = clean_refs[:64]
    elif state == "declined":
        dec_by = declined_by
        if isinstance(dec_by, dict):
            pk = _text(dec_by.get("principal_kind"))
            pid = _text(dec_by.get("principal_id"))
            if pk in ("declared_author", "authorized_representative") and _is_core_identifier(pid):
                dec_by = {"principal_kind": pk, "principal_id": pid}
            else:
                dec_by = "author"
        elif not _is_core_identifier(dec_by):
            dec_by = "author"
        basis = {
            "kind": "declined",
            "declined_by": dec_by,
            "declined_at": _coerce_utc_iso(declined_at, rec_ts),
        }
        if _text(decline_note):
            basis["decline_note"] = _truncate_text(decline_note, EXP_CARRIER_MAX_TEXT_CHARS)
    else:  # conflicted
        refs = list(
            dict.fromkeys(_text(r) for r in (conflicting_source_refs or []) if _is_core_identifier(_text(r)))
        )
        if len(refs) < 2:
            # Do not fabricate a second source ref when only 1 exists; downgrade honestly to open
            return _build_open_question_candidate(
                raw_id=oq_id,
                question=q,
                state="open",
                recorded_at=rec_ts,
                scope_note=scope_note,
                source_refs=refs or source_refs,
                context_note=conflict_summary or context_note,
                related_judgment_ids=related_judgment_ids,
            )
        basis = {
            "kind": "conflicted",
            "conflicting_source_refs": refs[:64],
            "conflict_summary": _truncate_text(
                conflict_summary or "Conflicting positions observed across cited traces.",
                EXP_CARRIER_MAX_TEXT_CHARS,
            ),
        }

    item: dict[str, Any] = {
        "id": oq_id,
        "question": q,
        "state": state,
        "basis": basis,
        "recorded_at": rec_ts,
    }
    if _text(scope_note):
        item["scope_note"] = _truncate_text(scope_note, EXP_CARRIER_MAX_TEXT_CHARS)
    if isinstance(related_judgment_ids, list):
        clean_rids = list(dict.fromkeys(_text(r) for r in related_judgment_ids if _is_core_identifier(_text(r))))
        if clean_rids:
            item["related_judgment_ids"] = clean_rids[:64]
    return item


def _normalize_premise_candidate(
    raw: dict[str, Any],
    *,
    default_id: str,
    default_as_of: str,
) -> Optional[dict[str, Any]]:
    premise_text = _truncate_text(_text(raw.get("premise")), EXP_CARRIER_MAX_TEXT_CHARS)
    verify_hint = _truncate_text(_text(raw.get("verify_hint")), EXP_CARRIER_MAX_TEXT_CHARS)
    if not premise_text or not verify_hint:
        return None
    if _EXEC_HINT_RE.search(verify_hint):
        return None
    as_of = _text(raw.get("as_of"))
    if not _is_valid_calendar_date(as_of):
        as_of = default_as_of
    stale_behavior = _text(raw.get("stale_behavior")) or "yield_to_live_fact"
    if stale_behavior not in ("yield_to_live_fact", "flag_and_ask"):
        stale_behavior = "yield_to_live_fact"
    pid = _text(raw.get("id")) or default_id
    if not pid.startswith("prem:"):
        pid = f"prem:{_slugify_id(pid, 'item')}"
    out: dict[str, Any] = {
        "id": pid,
        "premise": premise_text,
        "as_of": as_of,
        "verify_hint": verify_hint,
        "stale_behavior": stale_behavior,
    }
    if _text(raw.get("judgment_id")):
        out["judgment_id"] = _text(raw["judgment_id"])
    return out


# --------------------------------------------------------------------------- #
# 2. Experimental Carrier Validation & Local Pre-Compile Trace-Check Gate
# --------------------------------------------------------------------------- #


def _diag(field: str, code: str, message: str, hint: str = "") -> dict[str, Any]:
    out = {"field": field, "code": code, "message": message}
    if hint:
        out["hint"] = hint
    return out


def _inspect_logical_value_constraints(
    value: Any,
    path_base: str,
    out: list[dict[str, Any]],
    depth: int = 0,
) -> bool:
    if depth > EXP_CARRIER_MAX_DEPTH:
        out.append(
            _diag(
                path_base,
                CODE_EXT_SCHEMA_INVALID,
                f"{path_base} exceeds maximum logical nesting depth ({EXP_CARRIER_MAX_DEPTH}).",
                f"Keep experimental extension JSON nesting depth <= {EXP_CARRIER_MAX_DEPTH}.",
            )
        )
        return False
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            out.append(_diag(path_base, CODE_EXT_SCHEMA_INVALID, f"{path_base} must be a finite number."))
            return False
        return True
    if isinstance(value, str):
        if not _is_well_formed_string(value):
            out.append(_diag(path_base, CODE_EXT_SCHEMA_INVALID, f"{path_base} contains unpaired UTF-16 surrogates."))
            return False
        if len(value) > EXP_CARRIER_MAX_TEXT_CHARS:
            out.append(
                _diag(
                    path_base,
                    CODE_EXT_SCHEMA_INVALID,
                    f"{path_base} exceeds {EXP_CARRIER_MAX_TEXT_CHARS} characters.",
                    f"Keep experimental extension text fields <= {EXP_CARRIER_MAX_TEXT_CHARS} characters.",
                )
            )
            return False
        return True
    if isinstance(value, list):
        ok = True
        for i, item in enumerate(value):
            if not _inspect_logical_value_constraints(item, f"{path_base}[{i}]", out, depth + 1):
                ok = False
        return ok
    if isinstance(value, dict):
        ok = True
        for k, v in value.items():
            if not _is_core_identifier(k):
                out.append(
                    _diag(
                        f"{path_base}.{k}",
                        CODE_EXT_SCHEMA_INVALID,
                        f'Key "{k}" is not a valid Core Identifier (1..256 UTF-8 bytes, no control characters).',
                    )
                )
                ok = False
                continue
            if not _inspect_logical_value_constraints(v, f"{path_base}.{k}", out, depth + 1):
                ok = False
        return ok
    out.append(_diag(path_base, CODE_EXT_SCHEMA_INVALID, f"{path_base} is not a valid JSON value."))
    return False


def _validate_allowed_keys(
    obj: dict[str, Any],
    allowed: tuple[str, ...],
    field_base: str,
    out: list[dict[str, Any]],
) -> bool:
    allowed_set = set(allowed)
    ok = True
    for k in obj.keys():
        if k not in allowed_set:
            out.append(
                _diag(
                    f"{field_base}.{k}",
                    CODE_EXT_SCHEMA_INVALID,
                    f'Unknown field "{k}" in {field_base} (additionalProperties: false).',
                    f"Allowed keys: {', '.join(allowed)}.",
                )
            )
            ok = False
    return ok


def _is_experimental_carrier_extension(ext: Any) -> bool:
    if not isinstance(ext, dict):
        return False
    eid = ext.get("id") if isinstance(ext.get("id"), str) else ""
    edef = ext.get("definition") if isinstance(ext.get("definition"), str) else ""
    return (
        eid in EXP_CARRIERS_BY_ID
        or edef in EXP_CARRIERS_BY_DEF
        or eid.startswith("ext:kdna-exp-")
        or edef.startswith("kdna.exp.")
    )


def validate_experimental_extensions(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate experimental carriers on `kdna.draft/1`, Core IR, or Payload.

    Enforces every experimental carrier (`kdna.contract.exp-carrier/0.6`) invariant:
    - Top-level `asset.extensions` ONLY, `critical: false` ONLY
    - Exact `(id, definition)` bijection, `additionalProperties: false`
    - Depth <= 16, text <= 4096 chars, total UTF-8 <= 256 KiB, item count ceilings
    - Foreign-key checks (`KDNA_LINT_EXT_DANGLING_JUDGMENT_REF`)
    - Unique `item.id` + no collision with `judgments[].id` (`KDNA_LINT_EXT_DUPLICATE_ID`)
    - Strict `basis.kind == state` for `open_questions`
    - Strict `Relationship` closure isolation (`KDNA_LINT_OPEN_QUESTION_IN_RELATIONSHIP`)
    """
    diagnostics: list[dict[str, Any]] = []
    exemplar_pairs: list[dict[str, Any]] = []
    open_questions: list[dict[str, Any]] = []
    premises: list[dict[str, Any]] = []
    open_question_ids: set[str] = set()

    if not isinstance(doc, dict):
        return {
            "diagnostics": diagnostics,
            "exemplar_pairs": exemplar_pairs,
            "open_questions": open_questions,
            "premises": premises,
            "open_question_ids": open_question_ids,
            "total_bytes": 0,
        }

    extensions: list[Any] = []
    judgments: list[dict[str, Any]] = []
    relationships: list[dict[str, Any]] = []
    ext_field_base = "/payload/extensions"
    rel_field_base = "/payload/relationships"
    is_draft = False

    if doc.get("format") == DRAFT_FORMAT:
        is_draft = True
        asset = doc.get("asset") if isinstance(doc.get("asset"), dict) else {}
        extensions = asset.get("extensions") if isinstance(asset.get("extensions"), list) else []
        judgments = [j for j in (doc.get("judgments") or []) if isinstance(j, dict)]
        relationships = [r for r in (doc.get("relationships") or []) if isinstance(r, dict)]
        ext_field_base = "asset.extensions"
        rel_field_base = "relationships"
    elif isinstance(doc.get("nodes"), list):
        decl = next(
            (n.get("value") for n in doc["nodes"] if isinstance(n, dict) and n.get("role") == "asset_declaration"),
            {},
        )
        extensions = decl.get("extensions") if isinstance(decl, dict) and isinstance(decl.get("extensions"), list) else []
        judgments = [
            n["value"] for n in doc["nodes"] if isinstance(n, dict) and n.get("role") == "judgment" and isinstance(n.get("value"), dict)
        ]
        relationships = [
            n["value"]
            for n in doc["nodes"]
            if isinstance(n, dict) and n.get("role") == "relationship" and isinstance(n.get("value"), dict)
        ]
    elif isinstance(doc.get("payload"), dict):
        payload = doc["payload"]
        extensions = payload.get("extensions") if isinstance(payload.get("extensions"), list) else []
        judgments = [j for j in (payload.get("judgments") or []) if isinstance(j, dict)]
        relationships = [r for r in (payload.get("relationships") or []) if isinstance(r, dict)]
    else:
        extensions = doc.get("extensions") if isinstance(doc.get("extensions"), list) else []
        judgments = [j for j in (doc.get("judgments") or []) if isinstance(j, dict)]
        relationships = [r for r in (doc.get("relationships") or []) if isinstance(r, dict)]

    # Reject any non-empty judgment-level extensions (lossy/unsupported for experimental carriers in 0.6.0;
    # note compiled Core 0.6.0 payload.judgments[] legitimately carry an empty `extensions: []` slot).
    for j_idx, j in enumerate(judgments):
        j_ext = j.get("extensions")
        if j_ext is not None and j_ext != []:
            diagnostics.append(
                _diag(
                    f"judgments[{j_idx}].extensions" if is_draft else f"/payload/judgments/{j_idx}/extensions",
                    CODE_EXT_SCHEMA_INVALID,
                    "Judgment-level extensions are forbidden; experimental carriers MUST mount only on top-level asset.extensions.",
                )
            )

    judgment_ids = {j["id"] for j in judgments if isinstance(j.get("id"), str) and j["id"].strip()}
    exp_normalized_for_sizing: list[dict[str, Any]] = []
    seen_ext_ids: set[str] = set()

    for ext_idx, ext in enumerate(extensions):
        if not _is_experimental_carrier_extension(ext):
            continue
        ep = f"{ext_field_base}[{ext_idx}]"
        _validate_allowed_keys(ext, ("id", "critical", "definition", "value"), ep, diagnostics)

        ext_critical = ext.get("critical")
        if ext_critical is not False:
            diagnostics.append(
                _diag(
                    f"{ep}.critical",
                    CODE_EXT_SCHEMA_INVALID,
                    f"{ep}.critical must be false (critical: true is forbidden for 0.6.x experimental carriers).",
                    "Set critical: false.",
                )
            )

        eid = ext.get("id")
        edef = ext.get("definition")
        expected_def = EXP_CARRIERS_BY_ID.get(eid) if isinstance(eid, str) else None
        expected_id = EXP_CARRIERS_BY_DEF.get(edef) if isinstance(edef, str) else None
        if not expected_def or not expected_id or edef != expected_def or eid != expected_id:
            diagnostics.append(
                _diag(
                    ep,
                    CODE_EXT_SCHEMA_INVALID,
                    f"{ep} declares mismatched or unknown experimental carrier ({eid!r} / {edef!r}).",
                )
            )
            continue

        if eid in seen_ext_ids:
            diagnostics.append(
                _diag(f"{ep}.id", CODE_EXT_DUPLICATE_ID, f'Duplicate extension id "{eid}".')
            )
        else:
            seen_ext_ids.add(eid)

        if "value" not in ext or ext.get("value") is None:
            diagnostics.append(_diag(f"{ep}.value", CODE_EXT_SCHEMA_INVALID, f"{ep}.value is required."))
            continue

        raw_val = ext["value"]
        if (
            isinstance(raw_val, dict)
            and isinstance(raw_val.get("kind"), str)
            and raw_val["kind"] in ("null", "boolean", "number", "text", "list", "record")
        ):
            if not _is_valid_semantic_value(raw_val):
                diagnostics.append(
                    _diag(
                        f"{ep}.value",
                        CODE_EXT_SCHEMA_INVALID,
                        f"{ep}.value is not a valid Core SemanticValue (check types, Identifier keys, and duplicate ValueField.name).",
                    )
                )
                continue
            decoded = _from_semantic_value(raw_val)
        else:
            if not _is_plain_encodable_json(raw_val):
                diagnostics.append(
                    _diag(
                        f"{ep}.value",
                        CODE_EXT_SCHEMA_INVALID,
                        f"{ep}.value cannot be encoded as a valid Core SemanticValue.",
                    )
                )
                continue
            decoded = raw_val

        exp_normalized_for_sizing.append(
            {"id": eid, "critical": False, "definition": edef, "value": decoded}
        )

        _inspect_logical_value_constraints(decoded, f"{ep}.value", diagnostics, 0)
        if not isinstance(decoded, dict):
            diagnostics.append(
                _diag(f"{ep}.value", CODE_EXT_SCHEMA_INVALID, f'{ep}.value must be an object {{ schema_version: "0.1", items: [...] }}.')
            )
            continue

        _validate_allowed_keys(decoded, ("schema_version", "items"), f"{ep}.value", diagnostics)
        if decoded.get("schema_version") != EXP_SCHEMA_VERSION:
            diagnostics.append(
                _diag(f"{ep}.value.schema_version", CODE_EXT_SCHEMA_INVALID, f'{ep}.value.schema_version must be "0.1".')
            )
        items = decoded.get("items")
        if not isinstance(items, list):
            diagnostics.append(_diag(f"{ep}.value.items", CODE_EXT_SCHEMA_INVALID, f"{ep}.value.items must be an array."))
            continue

        seen_item_ids: set[str] = set()

        if eid == EXP_EXEMPLAR_PAIRS_ID:
            if len(items) > EXP_EXEMPLAR_PAIRS_MAX_ITEMS:
                diagnostics.append(
                    _diag(
                        f"{ep}.value.items",
                        CODE_EXT_SCHEMA_INVALID,
                        f"{ep}.value.items has {len(items)} entries (maximum {EXP_EXEMPLAR_PAIRS_MAX_ITEMS}).",
                    )
                )
            allowed_keys = (
                "id",
                "judgment_id",
                "kind",
                "context",
                "rejected_before",
                "accepted_after",
                "contrast_note",
                "artifact_anchor",
            )
            for idx, item in enumerate(items):
                ip = f"{ep}.value.items[{idx}]"
                if not isinstance(item, dict):
                    diagnostics.append(_diag(ip, CODE_EXT_SCHEMA_INVALID, f"{ip} must be an object."))
                    continue
                _validate_allowed_keys(item, allowed_keys, ip, diagnostics)
                item_id = item.get("id")
                if not _is_core_identifier(item_id):
                    diagnostics.append(_diag(f"{ip}.id", CODE_EXT_SCHEMA_INVALID, f"{ip}.id must be a valid Core Identifier."))
                elif item_id in seen_item_ids:
                    diagnostics.append(_diag(f"{ip}.id", CODE_EXT_DUPLICATE_ID, f'Duplicate exemplar pair id "{item_id}".'))
                else:
                    seen_item_ids.add(item_id)

                jid = item.get("judgment_id")
                if not _is_core_identifier(jid):
                    diagnostics.append(_diag(f"{ip}.judgment_id", CODE_EXT_SCHEMA_INVALID, f"{ip}.judgment_id must be a valid Core Identifier."))
                elif (judgment_ids or is_draft) and jid not in judgment_ids:
                    diagnostics.append(
                        _diag(
                            f"{ip}.judgment_id",
                            CODE_EXT_DANGLING_JUDGMENT_REF,
                            f'{ip}.judgment_id "{jid}" does not match any judgment id in payload.judgments[].',
                        )
                    )

                if item.get("kind") not in ("observed", "illustrative"):
                    diagnostics.append(_diag(f"{ip}.kind", CODE_EXT_SCHEMA_INVALID, f'{ip}.kind must be "observed" or "illustrative".'))
                for req_field in ("context", "rejected_before", "accepted_after"):
                    if not _text(item.get(req_field)):
                        diagnostics.append(_diag(f"{ip}.{req_field}", CODE_EXT_SCHEMA_INVALID, f"{ip}.{req_field} must be a non-empty string."))
                if not isinstance(item.get("contrast_note"), str):
                    diagnostics.append(_diag(f"{ip}.contrast_note", CODE_EXT_SCHEMA_INVALID, f"{ip}.contrast_note must be a string."))
                if "artifact_anchor" in item and item["artifact_anchor"] is not None:
                    anchor = item["artifact_anchor"]
                    ap = f"{ip}.artifact_anchor"
                    if not isinstance(anchor, dict):
                        diagnostics.append(_diag(ap, CODE_EXT_SCHEMA_INVALID, f"{ap} must be an object."))
                    else:
                        _validate_allowed_keys(anchor, ("media_type", "digest", "locator_note"), ap, diagnostics)
                        mt = anchor.get("media_type")
                        if not _text(mt) or _FORBIDDEN_MEDIA_TYPE_RE.match(_text(mt)) or _EMBEDDED_BINARY_RE.search(_text(mt)):
                            diagnostics.append(
                                _diag(f"{ap}.media_type", CODE_EXT_SCHEMA_INVALID, f"{ap}.media_type must be a passive non-audio/video media type.")
                            )
                        dg = anchor.get("digest")
                        if not isinstance(dg, str) or not _DIGEST_RE.match(dg):
                            diagnostics.append(
                                _diag(f"{ap}.digest", CODE_EXT_SCHEMA_INVALID, f'{ap}.digest must be lowercase "sha256:<64-hex>".')
                            )
                        ln = anchor.get("locator_note")
                        if not _text(ln) or _EMBEDDED_BINARY_RE.search(_text(ln)):
                            diagnostics.append(
                                _diag(f"{ap}.locator_note", CODE_EXT_SCHEMA_INVALID, f"{ap}.locator_note must be a passive non-empty locator note.")
                            )

                exemplar_pairs.append({**item, "_field": ip, "_extension_id": eid})

        elif eid == EXP_OPEN_QUESTIONS_ID:
            if len(items) > EXP_OPEN_QUESTIONS_MAX_ITEMS:
                diagnostics.append(
                    _diag(
                        f"{ep}.value.items",
                        CODE_EXT_SCHEMA_INVALID,
                        f"{ep}.value.items has {len(items)} entries (maximum {EXP_OPEN_QUESTIONS_MAX_ITEMS}).",
                    )
                )
            allowed_keys = ("id", "question", "state", "scope_note", "related_judgment_ids", "basis", "recorded_at")
            for idx, item in enumerate(items):
                ip = f"{ep}.value.items[{idx}]"
                if not isinstance(item, dict):
                    diagnostics.append(_diag(ip, CODE_EXT_SCHEMA_INVALID, f"{ip} must be an object."))
                    continue
                _validate_allowed_keys(item, allowed_keys, ip, diagnostics)
                item_id = item.get("id")
                if not _is_core_identifier(item_id):
                    diagnostics.append(_diag(f"{ip}.id", CODE_EXT_SCHEMA_INVALID, f"{ip}.id must be a valid Core Identifier."))
                else:
                    if item_id in seen_item_ids:
                        diagnostics.append(_diag(f"{ip}.id", CODE_EXT_DUPLICATE_ID, f'Duplicate open-question id "{item_id}".'))
                    else:
                        seen_item_ids.add(item_id)
                    if item_id in judgment_ids:
                        diagnostics.append(
                            _diag(
                                f"{ip}.id",
                                CODE_EXT_DUPLICATE_ID,
                                f'Open-question id "{item_id}" collides with a judgment id in payload.judgments[].',
                            )
                        )
                    open_question_ids.add(item_id)

                if not _text(item.get("question")):
                    diagnostics.append(_diag(f"{ip}.question", CODE_EXT_SCHEMA_INVALID, f"{ip}.question must be a non-empty string."))
                state = item.get("state")
                valid_state = state in ("open", "declined", "conflicted")
                if not valid_state:
                    diagnostics.append(
                        _diag(
                            f"{ip}.state",
                            CODE_EXT_SCHEMA_INVALID,
                            f'{ip}.state must be "open", "declined", or "conflicted" (got {state!r}).',
                        )
                    )
                if "scope_note" in item and not _text(item.get("scope_note")):
                    diagnostics.append(_diag(f"{ip}.scope_note", CODE_EXT_SCHEMA_INVALID, f"{ip}.scope_note must be non-empty when provided."))
                if "related_judgment_ids" in item:
                    rids = item.get("related_judgment_ids")
                    if not isinstance(rids, list) or len(rids) > 64:
                        diagnostics.append(
                            _diag(f"{ip}.related_judgment_ids", CODE_EXT_SCHEMA_INVALID, f"{ip}.related_judgment_ids must be an array of 0..64 unique judgment ids.")
                        )
                    else:
                        seen_rel: set[str] = set()
                        for r_idx, rid in enumerate(rids):
                            if not _is_core_identifier(rid):
                                diagnostics.append(
                                    _diag(f"{ip}.related_judgment_ids[{r_idx}]", CODE_EXT_SCHEMA_INVALID, "Invalid Core Identifier.")
                                )
                            elif rid in seen_rel:
                                diagnostics.append(
                                    _diag(f"{ip}.related_judgment_ids[{r_idx}]", CODE_EXT_SCHEMA_INVALID, f'Duplicate related_judgment_id "{rid}".')
                                )
                            else:
                                seen_rel.add(rid)
                                if judgment_ids and rid not in judgment_ids:
                                    diagnostics.append(
                                        _diag(
                                            f"{ip}.related_judgment_ids[{r_idx}]",
                                            CODE_EXT_DANGLING_JUDGMENT_REF,
                                            f'{ip}.related_judgment_ids[{r_idx}] "{rid}" does not match any judgment id in payload.judgments[].',
                                        )
                                    )
                if not _is_valid_utc_timestamp(item.get("recorded_at")):
                    diagnostics.append(
                        _diag(f"{ip}.recorded_at", CODE_EXT_SCHEMA_INVALID, f"{ip}.recorded_at must be a valid ISO-8601 UTC timestamp.")
                    )

                bp = f"{ip}.basis"
                basis = item.get("basis")
                if not isinstance(basis, dict):
                    diagnostics.append(_diag(bp, CODE_EXT_SCHEMA_INVALID, f"{bp} must be an object matching state {state!r}."))
                elif valid_state:
                    if basis.get("kind") != state:
                        diagnostics.append(
                            _diag(
                                f"{bp}.kind",
                                CODE_EXT_SCHEMA_INVALID,
                                f"{bp}.kind ({basis.get('kind')!r}) must strictly equal {ip}.state ({state!r}).",
                            )
                        )
                    elif state == "open":
                        _validate_allowed_keys(basis, ("kind", "context_note", "source_refs"), bp, diagnostics)
                        if "context_note" in basis and not _text(basis.get("context_note")):
                            diagnostics.append(_diag(f"{bp}.context_note", CODE_EXT_SCHEMA_INVALID, f"{bp}.context_note must be non-empty when provided."))
                        if "source_refs" in basis:
                            srefs = basis.get("source_refs")
                            if not isinstance(srefs, list) or len(srefs) > 64:
                                diagnostics.append(_diag(f"{bp}.source_refs", CODE_EXT_SCHEMA_INVALID, f"{bp}.source_refs must be 0..64 unique Identifiers."))
                            else:
                                seen_src: set[str] = set()
                                for s_idx, sr in enumerate(srefs):
                                    if not _is_core_identifier(sr) or sr in seen_src:
                                        diagnostics.append(_diag(f"{bp}.source_refs[{s_idx}]", CODE_EXT_SCHEMA_INVALID, "Invalid or duplicate source_ref."))
                                    else:
                                        seen_src.add(sr)
                    elif state == "declined":
                        _validate_allowed_keys(basis, ("kind", "declined_by", "declined_at", "decline_note"), bp, diagnostics)
                        db = basis.get("declined_by")
                        valid_db_str = _is_core_identifier(db)
                        valid_db_obj = (
                            isinstance(db, dict)
                            and set(db.keys()) == {"principal_kind", "principal_id"}
                            and db.get("principal_kind") in ("declared_author", "authorized_representative")
                            and _is_core_identifier(db.get("principal_id"))
                        )
                        if not valid_db_str and not valid_db_obj:
                            diagnostics.append(
                                _diag(
                                    f"{bp}.declined_by",
                                    CODE_EXT_SCHEMA_INVALID,
                                    f"{bp}.declined_by must be a Core Identifier or {{principal_kind, principal_id}}.",
                                )
                            )
                        if not _is_valid_utc_timestamp(basis.get("declined_at")):
                            diagnostics.append(_diag(f"{bp}.declined_at", CODE_EXT_SCHEMA_INVALID, f"{bp}.declined_at must be a valid ISO-8601 UTC timestamp."))
                        if "decline_note" in basis and not _text(basis.get("decline_note")):
                            diagnostics.append(_diag(f"{bp}.decline_note", CODE_EXT_SCHEMA_INVALID, f"{bp}.decline_note must be non-empty when provided."))
                    elif state == "conflicted":
                        _validate_allowed_keys(basis, ("kind", "conflicting_source_refs", "conflict_summary"), bp, diagnostics)
                        crefs = basis.get("conflicting_source_refs")
                        if not isinstance(crefs, list) or len(crefs) < 2 or len(crefs) > 64:
                            diagnostics.append(
                                _diag(f"{bp}.conflicting_source_refs", CODE_EXT_SCHEMA_INVALID, f"{bp}.conflicting_source_refs must contain 2..64 unique Core Identifiers.")
                            )
                        else:
                            seen_c: set[str] = set()
                            for s_idx, sr in enumerate(crefs):
                                if not _is_core_identifier(sr) or sr in seen_c:
                                    diagnostics.append(_diag(f"{bp}.conflicting_source_refs[{s_idx}]", CODE_EXT_SCHEMA_INVALID, "Invalid or duplicate conflicting_source_ref."))
                                else:
                                    seen_c.add(sr)
                        if not _text(basis.get("conflict_summary")):
                            diagnostics.append(_diag(f"{bp}.conflict_summary", CODE_EXT_SCHEMA_INVALID, f"{bp}.conflict_summary must be a non-empty string."))

                open_questions.append({**item, "_field": ip, "_extension_id": eid})

        elif eid == EXP_PREMISES_ID:
            if len(items) > EXP_PREMISES_MAX_ITEMS:
                diagnostics.append(
                    _diag(
                        f"{ep}.value.items",
                        CODE_EXT_SCHEMA_INVALID,
                        f"{ep}.value.items has {len(items)} entries (maximum {EXP_PREMISES_MAX_ITEMS}).",
                    )
                )
            allowed_keys = ("id", "judgment_id", "premise", "as_of", "verify_hint", "stale_behavior")
            for idx, item in enumerate(items):
                ip = f"{ep}.value.items[{idx}]"
                if not isinstance(item, dict):
                    diagnostics.append(_diag(ip, CODE_EXT_SCHEMA_INVALID, f"{ip} must be an object."))
                    continue
                _validate_allowed_keys(item, allowed_keys, ip, diagnostics)
                item_id = item.get("id")
                if not _is_core_identifier(item_id):
                    diagnostics.append(_diag(f"{ip}.id", CODE_EXT_SCHEMA_INVALID, f"{ip}.id must be a valid Core Identifier."))
                elif item_id in seen_item_ids:
                    diagnostics.append(_diag(f"{ip}.id", CODE_EXT_DUPLICATE_ID, f'Duplicate premise id "{item_id}".'))
                else:
                    seen_item_ids.add(item_id)

                jid = item.get("judgment_id")
                if not _is_core_identifier(jid):
                    diagnostics.append(_diag(f"{ip}.judgment_id", CODE_EXT_SCHEMA_INVALID, f"{ip}.judgment_id must be a valid Core Identifier."))
                elif (judgment_ids or is_draft) and jid not in judgment_ids:
                    diagnostics.append(
                        _diag(
                            f"{ip}.judgment_id",
                            CODE_EXT_DANGLING_JUDGMENT_REF,
                            f'{ip}.judgment_id "{jid}" does not match any judgment id in payload.judgments[].',
                        )
                    )
                if not _text(item.get("premise")):
                    diagnostics.append(_diag(f"{ip}.premise", CODE_EXT_SCHEMA_INVALID, f"{ip}.premise must be a non-empty string."))
                if not _is_valid_calendar_date(item.get("as_of")):
                    diagnostics.append(_diag(f"{ip}.as_of", CODE_EXT_SCHEMA_INVALID, f'{ip}.as_of must be a valid "YYYY-MM-DD" calendar date.'))
                vhint = item.get("verify_hint")
                if not _text(vhint):
                    diagnostics.append(_diag(f"{ip}.verify_hint", CODE_EXT_SCHEMA_INVALID, f"{ip}.verify_hint must be a non-empty string."))
                elif _EXEC_HINT_RE.search(_text(vhint)):
                    diagnostics.append(
                        _diag(
                            f"{ip}.verify_hint",
                            CODE_EXT_SCHEMA_INVALID,
                            f"{ip}.verify_hint must be a passive human-readable hint, never an executable command or script.",
                        )
                    )
                if item.get("stale_behavior") not in ("yield_to_live_fact", "flag_and_ask"):
                    diagnostics.append(
                        _diag(f"{ip}.stale_behavior", CODE_EXT_SCHEMA_INVALID, f'{ip}.stale_behavior must be "yield_to_live_fact" or "flag_and_ask".')
                    )
                premises.append({**item, "_field": ip, "_extension_id": eid})

    total_bytes = (
        len(_canonical_json(exp_normalized_for_sizing).encode("utf-8")) if exp_normalized_for_sizing else 0
    )
    if total_bytes > EXP_CARRIER_MAX_TOTAL_BYTES:
        diagnostics.append(
            _diag(
                ext_field_base,
                CODE_EXT_SCHEMA_INVALID,
                f"Combined experimental extensions total {total_bytes} UTF-8 bytes, exceeding the {EXP_CARRIER_MAX_TOTAL_BYTES}-byte (256 KiB) ceiling.",
            )
        )

    # Strict Relationship closure isolation for open_questions
    if open_question_ids and relationships:
        for r_idx, raw_rel in enumerate(relationships):
            rel = raw_rel.get("value") if isinstance(raw_rel.get("value"), dict) and not raw_rel.get("kind") else raw_rel
            if not isinstance(rel, dict):
                continue
            if is_draft:
                for end_key in ("from", "to"):
                    ref = rel.get(end_key)
                    if isinstance(ref, str) and ref in open_question_ids:
                        diagnostics.append(
                            _diag(
                                f"{rel_field_base}[{r_idx}].{end_key}",
                                CODE_OPEN_QUESTION_IN_RELATIONSHIP,
                                f'Relationship {rel_field_base}[{r_idx}].{end_key} references open question "{ref}"; open questions are strictly excluded from Relationship graphs and brake closure.',
                            )
                        )
            if isinstance(rel.get("participants"), list):
                for p_idx, part in enumerate(rel["participants"]):
                    ref = part.get("judgment_ref") if isinstance(part, dict) else None
                    if isinstance(ref, str) and ref in open_question_ids:
                        diagnostics.append(
                            _diag(
                                f"{rel_field_base}/{r_idx}/participants/{p_idx}/judgment_ref",
                                CODE_OPEN_QUESTION_IN_RELATIONSHIP,
                                f'Relationship participant references open question "{ref}"; open questions are strictly excluded from Relationship graphs and brake closure.',
                            )
                        )

    return {
        "diagnostics": diagnostics,
        "exemplar_pairs": exemplar_pairs,
        "open_questions": open_questions,
        "premises": premises,
        "open_question_ids": open_question_ids,
        "total_bytes": total_bytes,
    }


def _normalize_judgment_for_trace(j: dict[str, Any], is_draft: bool) -> Optional[dict[str, Any]]:
    if not isinstance(j, dict):
        return None
    if is_draft:
        stmt = j.get("statement")
        if not isinstance(stmt, str):
            fr = j.get("formation_rule")
            stmt = fr if isinstance(fr, str) else (fr.get("statement") if isinstance(fr, dict) else "")
    else:
        ce = j.get("core_expression") if isinstance(j.get("core_expression"), dict) else {}
        fr = j.get("formation_rule") if isinstance(j.get("formation_rule"), dict) else {}
        res = j.get("result") if isinstance(j.get("result"), dict) else {}
        res_val = res.get("value") if isinstance(res.get("value"), dict) else {}
        stmt = ce.get("statement") or fr.get("statement") or (res_val.get("value") if res_val.get("kind") == "text" else "")

    boundaries: list[dict[str, str]] = []
    if is_draft:
        raw_b = j.get("boundaries")
        b_list = raw_b if isinstance(raw_b, list) else ([raw_b] if raw_b is not None else [])
    else:
        raw_b = j.get("boundaries")
        b_list = raw_b.get("value") if isinstance(raw_b, dict) and raw_b.get("state") == "provided" and isinstance(raw_b.get("value"), list) else []
    for item in b_list:
        if isinstance(item, str) and item.strip():
            boundaries.append({"statement": item.strip(), "effect": "limit"})
        elif isinstance(item, dict) and _text(item.get("statement")):
            boundaries.append({"statement": _text(item["statement"]), "effect": _text(item.get("effect")) or "limit"})

    if is_draft:
        exc_count = len(j["exceptions"]) if isinstance(j.get("exceptions"), list) else 0
    else:
        raw_e = j.get("exceptions")
        exc_count = len(raw_e["value"]) if isinstance(raw_e, dict) and raw_e.get("state") == "provided" and isinstance(raw_e.get("value"), list) else 0

    misuse: list[str] = []
    if is_draft:
        if isinstance(j.get("misuse"), list):
            misuse = [m.strip() for m in j["misuse"] if isinstance(m, str) and m.strip()]
    else:
        raw_m = j.get("misuse")
        if isinstance(raw_m, dict) and raw_m.get("state") == "provided" and isinstance(raw_m.get("value"), list):
            for m in raw_m["value"]:
                if isinstance(m, str) and m.strip():
                    misuse.append(m.strip())
                elif isinstance(m, dict) and _text(m.get("statement")):
                    misuse.append(_text(m["statement"]))

    return {
        "id": j.get("id") if isinstance(j.get("id"), str) else None,
        "statement": _text(stmt),
        "boundaries": boundaries,
        "exception_count": exc_count,
        "misuse": misuse,
    }


def detect_exemplar_prose_contradiction(
    pair: dict[str, Any],
    parent: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Deterministic contradiction detector between ``accepted_after`` and parent prose/boundaries/misuse."""
    accepted = _text(pair.get("accepted_after"))
    if not accepted or not parent:
        return None
    accepted_stance = classify_stance(accepted)
    accepted_tokens = _extract_topic_tokens(accepted)

    parent_stmt = _text(parent.get("statement"))
    if parent_stmt:
        parent_stance = classify_stance(parent_stmt)
        polarity_opposite = (
            (parent_stance["polarity"] == "prohibit" and accepted_stance["polarity"] == "allow")
            or (parent_stance["polarity"] == "allow" and accepted_stance["polarity"] == "prohibit")
        )
        if polarity_opposite or _has_opposing_concept_pair(parent_stmt, accepted):
            return {
                "reason": "parent_statement_polarity_contradiction",
                "parent_polarity": parent_stance["polarity"],
                "accepted_polarity": accepted_stance["polarity"],
            }

    for b in parent.get("boundaries") or []:
        b_text = b.get("statement") if isinstance(b, dict) else str(b or "")
        b_effect = b.get("effect", "limit") if isinstance(b, dict) else "limit"
        if not b_text:
            continue
        b_stance = classify_stance(b_text)
        b_tokens = _extract_topic_tokens(b_text)
        shared = b_tokens & accepted_tokens
        if _has_opposing_concept_pair(b_text, accepted):
            return {
                "reason": "parent_boundary_concept_contradiction",
                "parent_polarity": b_stance["polarity"],
                "accepted_polarity": accepted_stance["polarity"],
            }
        if b_stance["polarity"] == "prohibit" and accepted_stance["polarity"] == "allow" and len(shared) >= 1:
            return {
                "reason": "parent_boundary_polarity_contradiction",
                "parent_polarity": b_stance["polarity"],
                "accepted_polarity": accepted_stance["polarity"],
            }
        if b_stance["polarity"] == "prohibit" or b_effect == "exclude" or bool(_EXPLICIT_BRAKE_SIGNAL_RE.search(b_text)):
            for lit in _extract_quoted_literals(b_text):
                if _contains_unnegated_literal(accepted, lit):
                    return {"reason": "parent_boundary_forbidden_literal"}
        if b_effect == "exclude" and b_stance["polarity"] != "prohibit" and accepted_stance["polarity"] != "prohibit":
            if len(shared) >= 2 and _jaccard(b_tokens, accepted_tokens) >= 0.45:
                return {"reason": "parent_boundary_exclusion_hit"}

    for m_text in parent.get("misuse") or []:
        if not isinstance(m_text, str) or not m_text.strip():
            continue
        m_stance = classify_stance(m_text)
        m_tokens = _extract_topic_tokens(m_text)
        shared = m_tokens & accepted_tokens
        if m_stance["polarity"] == "prohibit" or bool(_EXPLICIT_BRAKE_SIGNAL_RE.search(m_text)):
            if _has_opposing_concept_pair(m_text, accepted) or (
                accepted_stance["polarity"] == "allow" and len(shared) >= 1
            ):
                return {
                    "reason": "parent_misuse_prohibition_violated",
                    "parent_polarity": m_stance["polarity"],
                    "accepted_polarity": accepted_stance["polarity"],
                }
            for lit in _extract_quoted_literals(m_text):
                if _contains_unnegated_literal(accepted, lit):
                    return {"reason": "parent_misuse_forbidden_literal"}
        elif accepted_stance["polarity"] != "prohibit":
            if (accepted_stance["polarity"] == "allow" and len(shared) >= 2) or (
                len(shared) >= 2 and _jaccard(m_tokens, accepted_tokens) >= 0.45
            ):
                return {"reason": "parent_misuse_antipattern_matched"}

    return None


def run_local_trace_check(
    doc: dict[str, Any],
    *,
    allow_read: bool = True,
) -> dict[str, Any]:
    """Deterministic pre-compile trace-check gate mirroring ``kdna lint --trace-check``."""
    is_draft = isinstance(doc, dict) and doc.get("format") == DRAFT_FORMAT
    ext_check = validate_experimental_extensions(doc)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for d in ext_check["diagnostics"]:
        entry: dict[str, Any] = {
            "code": d["code"],
            "severity": "error",
            "field": d["field"],
            "message": d["message"] if allow_read else f'Experimental extension validation failed ({d["code"]}) at {d["field"]}.',
        }
        if allow_read and d.get("hint"):
            entry["hint"] = d["hint"]
        errors.append(entry)

    if is_draft:
        raw_judgments = doc.get("judgments") if isinstance(doc.get("judgments"), list) else []
    elif isinstance(doc, dict) and isinstance(doc.get("nodes"), list):
        raw_judgments = [n["value"] for n in doc["nodes"] if isinstance(n, dict) and n.get("role") == "judgment" and isinstance(n.get("value"), dict)]
    elif isinstance(doc, dict) and isinstance(doc.get("payload"), dict):
        raw_judgments = doc["payload"].get("judgments") if isinstance(doc["payload"].get("judgments"), list) else []
    else:
        raw_judgments = doc.get("judgments") if isinstance(doc, dict) and isinstance(doc.get("judgments"), list) else []

    normalized_judgments = [
        nj for j in raw_judgments if (nj := _normalize_judgment_for_trace(j, is_draft)) is not None and nj["id"]
    ]
    judgments_by_id = {nj["id"]: nj for nj in normalized_judgments}
    exemplar_count_by_judgment: dict[str, int] = {}

    for pair in ext_check["exemplar_pairs"]:
        jid = pair.get("judgment_id")
        if isinstance(jid, str):
            exemplar_count_by_judgment[jid] = exemplar_count_by_judgment.get(jid, 0) + 1

        raw_before = _text(pair.get("rejected_before"))
        raw_after = _text(pair.get("accepted_after"))
        norm_before = _normalize_for_pair_compare(raw_before)
        norm_after = _normalize_for_pair_compare(raw_after)
        is_degenerate = (
            not norm_before
            or not norm_after
            or norm_before == norm_after
            or bool(_PLACEHOLDER_TEXT_RE.match(raw_before))
            or bool(_PLACEHOLDER_TEXT_RE.match(raw_after))
            or _meaningful_char_count(norm_before) < 3
            or _meaningful_char_count(norm_after) < 3
        )
        if is_degenerate:
            errors.append(
                {
                    "code": CODE_EXEMPLAR_DEGENERATE_PAIR,
                    "severity": "error",
                    "extension_id": pair.get("_extension_id"),
                    "item_id": pair.get("id"),
                    "judgment_id": jid,
                    "field": pair.get("_field"),
                    "reason": "degenerate_exemplar_pair",
                    "message": (
                        f'Exemplar pair "{pair.get("id", "?")}" for judgment "{jid or "?"}" '
                        "has identical, empty, or placeholder rejected_before and accepted_after after normalization."
                    ),
                }
            )

        raw_contrast = _text(pair.get("contrast_note"))
        contrast_chars = _meaningful_char_count(raw_contrast)
        if not raw_contrast or _PLACEHOLDER_TEXT_RE.match(raw_contrast) or contrast_chars < 12:
            reason = (
                "empty_contrast_note"
                if not raw_contrast
                else ("placeholder_contrast_note" if _PLACEHOLDER_TEXT_RE.match(raw_contrast) else "short_contrast_note")
            )
            errors.append(
                {
                    "code": CODE_EXEMPLAR_MISSING_CONTRAST,
                    "severity": "error",
                    "extension_id": pair.get("_extension_id"),
                    "item_id": pair.get("id"),
                    "judgment_id": jid,
                    "field": f'{pair.get("_field", "")}.contrast_note',
                    "reason": reason,
                    "meaningful_chars": contrast_chars,
                    "min_meaningful_chars": 12,
                    "message": (
                        f'Exemplar pair "{pair.get("id", "?")}" contrast_note must be a concrete non-placeholder '
                        f"explanation with at least 12 meaningful characters (observed {contrast_chars})."
                    ),
                }
            )

        parent = judgments_by_id.get(jid) if isinstance(jid, str) else None
        if parent and not is_degenerate:
            contradiction = detect_exemplar_prose_contradiction(pair, parent)
            if contradiction:
                errors.append(
                    {
                        "code": CODE_EXEMPLAR_PROSE_CONTRADICTION,
                        "severity": "error",
                        "extension_id": pair.get("_extension_id"),
                        "item_id": pair.get("id"),
                        "judgment_id": parent["id"],
                        "field": f'{pair.get("_field", "")}.accepted_after',
                        "reason": contradiction["reason"],
                        "message": (
                            f'Exemplar pair "{pair.get("id", "?")}" accepted_after contradicts '
                            f'parent judgment "{parent["id"]}" ({contradiction["reason"]}).'
                        ),
                    }
                )

    for idx, nj in enumerate(normalized_judgments):
        has_brake = (
            bool(nj["boundaries"])
            or nj["exception_count"] > 0
            or bool(nj["misuse"])
            or exemplar_count_by_judgment.get(nj["id"], 0) > 0
        )
        if has_brake or not nj["statement"]:
            continue
        if _EXPLICIT_BRAKE_SIGNAL_RE.search(nj["statement"]):
            continue
        warnings.append(
            {
                "code": CODE_UNBRAKED_PLATITUDE,
                "severity": "warning",
                "judgment_id": nj["id"],
                "field": f"judgments[{idx}]" if is_draft else f"/payload/judgments/{idx}",
                "reason": "unbraked_positive_guidance",
                "message": (
                    f'Judgment "{nj["id"]}" states positive guidance without boundaries, conditional exceptions, '
                    "misuse warnings, or exemplar_pairs; add a concrete limit or contrastive exemplar pair."
                ),
            }
        )

    status = "errors" if errors else ("warnings" if warnings else "clean")
    return {
        "status": status,
        "ok": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "exemplar_pair_count": len(ext_check["exemplar_pairs"]),
        "open_question_count": len(ext_check["open_questions"]),
        "premise_count": len(ext_check["premises"]),
        "total_extension_bytes": ext_check["total_bytes"],
        "errors": errors,
        "warnings": warnings,
        "action_authorized": False,
    }


def run_cli_trace_check(
    target: str | Path | dict[str, Any],
    *,
    allow_read: bool = True,
    fallback_to_local: bool = True,
    timeout: int = kdna_native.DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Invoke ``kdna lint --trace-check`` when the bound CLI supports it.

    Honestly reports ``cli_supported: False`` when running against a pinned CLI
    that predates ``--trace-check`` (such as ``0.47.8``), and optionally falls
    back to deterministic local ``run_local_trace_check`` with explicit provenance.
    """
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
                try:
                    loaded = json.loads(target_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        doc_for_fallback = loaded
                except (OSError, ValueError):
                    doc_for_fallback = None

        argv = ["lint", str(target_path), "--trace-check", "--format", "json"]
        if allow_read:
            argv.append("--allow-read")

        run = kdna_native._run(argv, timeout=timeout)
        stdout_text = str(run.get("stdout") or "")
        stderr_text = str(run.get("stderr") or "")
        combined_err = f"{stdout_text}\n{stderr_text}"

        parsed: Optional[dict[str, Any]] = None
        if stdout_text.strip():
            try:
                candidate = json.loads(stdout_text)
                if isinstance(candidate, dict):
                    parsed = candidate
            except ValueError:
                parsed = None

        if isinstance(parsed, dict) and isinstance(parsed.get("trace_check"), dict):
            tc = parsed["trace_check"]
            return {
                "ok": int(tc.get("error_count") or 0) == 0,
                "cli_supported": True,
                "source": "cli",
                "exit_code": run.get("exit_code"),
                "trace_check": tc,
                "report": parsed,
                "versions": run.get("versions"),
                "action_authorized": False,
            }

        unsupported_flag = (
            "--trace-check" in combined_err
            or "unknown option" in combined_err.lower()
            or "unknown flag" in combined_err.lower()
            or "unexpected option" in combined_err.lower()
            or (isinstance(parsed, dict) and "trace-check" in json.dumps(parsed, ensure_ascii=False).lower())
        )
        if fallback_to_local and doc_for_fallback is None and target_path.suffix.lower() == ".kdna" and target_path.is_file():
            read_res = kdna_native.read(str(target_path), allow_read=allow_read, mode="whole_asset", view="raw")
            if read_res.get("ok"):
                env = read_res.get("envelope") or {}
                dig_a = ((env.get("digests") or {}).get("A") or {}).get("observed")
                if isinstance(dig_a, str) and dig_a:
                    opened = kdna_native.source_open(str(target_path), dig_a)
                    edits = (opened.get("result") or {}).get("edits") if opened.get("ok") else None
                    if isinstance(edits, dict) and isinstance(edits.get("payload"), dict):
                        doc_for_fallback = edits["payload"]
                if doc_for_fallback is None:
                    content_obj = env.get("content") if isinstance(env.get("content"), dict) else {}
                    decls = content_obj.get("declarations") if isinstance(content_obj.get("declarations"), list) else []
                    asset_decl = next(
                        (d.get("value") for d in decls if isinstance(d, dict) and d.get("role") == "asset_declaration"),
                        {},
                    )
                    if isinstance(asset_decl, dict):
                        doc_for_fallback = {
                            "extensions": asset_decl.get("extensions") or [],
                            "judgments": [],
                            "relationships": content_obj.get("relationships") or [],
                        }

        if fallback_to_local and doc_for_fallback is not None:
            local = run_local_trace_check(doc_for_fallback, allow_read=allow_read)
            return {
                "ok": local["ok"],
                "cli_supported": False,
                "source": "local_fallback",
                "code": CODE_CLI_TRACE_CHECK_UNSUPPORTED if unsupported_flag else "KDNA_CLI_LINT_UNAVAILABLE",
                "trace_check": local,
                "cli_exit_code": run.get("exit_code"),
                "versions": run.get("versions"),
                "action_authorized": False,
            }

        return {
            "ok": False,
            "cli_supported": False,
            "source": "cli",
            "code": CODE_CLI_TRACE_CHECK_UNSUPPORTED if unsupported_flag else "KDNA_CLI_LINT_FAILED",
            "message": "Bound kdna CLI does not support `lint --trace-check`." if unsupported_flag else "CLI lint invocation failed.",
            "cli_exit_code": run.get("exit_code"),
            "stderr": stderr_text[:400],
            "versions": run.get("versions"),
            "action_authorized": False,
        }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


# --------------------------------------------------------------------------- #
# 3. Negative-First & Contrastive Extraction + `kdna.draft/1` Emission
# --------------------------------------------------------------------------- #


def _extract_negative_guardrails_from_trace(trace: dict[str, Any], lang: str) -> dict[str, Any]:
    """Negative-first extraction: prioritize concrete boundaries, misuse, and exceptions."""
    zh = _text(lang).lower().startswith("zh")
    rationale = _text(trace.get("rationale"))
    before = _text(trace.get("rejected_before"))
    after = _text(trace.get("accepted_after"))
    raw = _text(trace.get("raw_text"))
    boundaries_hint = _text(trace.get("boundaries_hint"))
    misuse_hint = [str(m).strip() for m in (trace.get("misuse_hint") or []) if isinstance(m, str) and m.strip()]

    sentences = [
        s.strip()
        for s in re.split(r"(?<=[。！？.!?\n])\s*", rationale or raw)
        if s and len(s.strip()) >= 6
    ]

    boundaries_parts: list[str] = []
    if boundaries_hint:
        boundaries_parts.append(boundaries_hint)
    misuse_parts: list[str] = list(misuse_hint)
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
            if not primary_statement:
                primary_statement = _truncate_text(sent, 260)
            if any(k in low for k in ("misuse", "anti-pattern", "never ", "do not ", "avoid ", "严禁", "禁止", "不要", "误用", "反例")):
                if sent not in misuse_parts and len(misuse_parts) < 3:
                    misuse_parts.append(_truncate_text(sent, 220))

    if not primary_statement:
        if rationale:
            primary_statement = _truncate_text(sentences[0] if sentences else rationale, 260)
        elif before and after:
            primary_statement = (
                f"改用「{_truncate_text(after, 70)}」，避免沿用「{_truncate_text(before, 70)}」。"
                if zh
                else f"Prefer '{_truncate_text(after, 70)}' instead of rejected pattern '{_truncate_text(before, 70)}'."
            )
        else:
            primary_statement = _truncate_text(raw, 260)

    # Negative-first guarantee: ground a concrete misuse or boundary from rejected_before when absent
    if before and not misuse_parts:
        first_before = _truncate_text(" ".join(before.splitlines()[:2]).strip(), 140)
        if first_before:
            misuse_parts.append(
                f"禁止保留被退回写法：{first_before}"
                if zh
                else f"Avoid reverting to rejected pattern: {first_before}"
            )

    if not boundaries_parts:
        ctx = _text(trace.get("context")) or _text(trace.get("title"))
        if zh:
            boundaries_parts.append(f"仅适用于与「{_truncate_text(ctx, 80)}」同类决策场景；不替代显式合规底线。")
        else:
            boundaries_parts.append(
                f"Applies strictly to decisions matching '{_truncate_text(ctx, 80)}'; does not override explicit security or compliance floors."
            )

    title_head = re.sub(r"^(?:Git Diff|PR Review|Document Redline|Postmortem|Live Correction|ADR)\s*[·:-]\s*", "", _text(trace.get("title")))
    focus = _text(trace.get("focus_hint"))
    if not focus:
        if zh:
            topic = _truncate_text(re.sub(r"[，。；！？：:]+.*$", "", title_head or primary_statement), 18)
            focus = f"处理「{topic}」时应守住什么边界？"
        else:
            words = re.findall(r"[A-Za-z0-9._-]+", title_head or primary_statement)[:5]
            topic = " ".join(words) or "this change"
            focus = f"What guardrail governs {topic}?"

    is_rule = bool(_NEGATIVE_GUARDRAIL_CUE_RE.search(primary_statement))
    return {
        "focus": focus,
        "statement": primary_statement,
        "form": "rule" if is_rule else "conclusion",
        "boundaries": ("；".join(boundaries_parts) if zh else "; ".join(boundaries_parts)),
        "exceptions": exceptions,
        "misuse": misuse_parts[:3],
    }


def _build_contrast_note(trace: dict[str, Any], lang: str) -> str:
    zh = _text(lang).lower().startswith("zh")
    rationale = _text(trace.get("rationale"))
    if rationale and not _PLACEHOLDER_TEXT_RE.match(rationale) and _meaningful_char_count(rationale) >= 12:
        return _truncate_text(rationale, 600)
    before = _truncate_text(_text(trace.get("rejected_before")), 100)
    after = _truncate_text(_text(trace.get("accepted_after")), 100)
    ctx = _truncate_text(_text(trace.get("context") or trace.get("title")), 100)
    if zh:
        return f"在「{ctx}」中淘汰「{before}」，改用「{after}」以守住负向边界并减少误用。"
    return f"In {ctx}, replaced rejected pattern ({before}) with accepted form ({after}) to preserve the guardrail."


def _build_triage_packet(
    *,
    draft_doc: dict[str, Any],
    topics: list[dict[str, Any]],
    trace_check: dict[str, Any],
    filtered_contradictions: list[dict[str, Any]],
    ingestion_summary: dict[str, Any],
    lang: str,
) -> dict[str, Any]:
    """Build 100% Human-Sovereign Stage A / Stage B triage packet (Adopt / Revise / Reject)."""
    judgments = draft_doc.get("judgments") or []
    ext_map = {
        ext["id"]: ext["value"]["items"]
        for ext in ((draft_doc.get("asset") or {}).get("extensions") or [])
        if isinstance(ext, dict) and isinstance(ext.get("value"), dict) and isinstance(ext["value"].get("items"), list)
    }
    exemplars = ext_map.get(EXP_EXEMPLAR_PAIRS_ID, [])
    open_questions = ext_map.get(EXP_OPEN_QUESTIONS_ID, [])
    premises = ext_map.get(EXP_PREMISES_ID, [])

    exemplars_by_jid: dict[str, list[str]] = {}
    for ep in exemplars:
        exemplars_by_jid.setdefault(ep["judgment_id"], []).append(ep["id"])

    topic_by_jid = {t["judgment_id"]: t for t in topics if t.get("judgment_id")}
    flagged_jids = {
        item.get("judgment_id")
        for item in [*(trace_check.get("errors") or []), *(trace_check.get("warnings") or [])]
        if item.get("judgment_id")
    }

    stage_a: list[dict[str, Any]] = []
    needs_decision: list[dict[str, Any]] = []
    ready_to_review: list[dict[str, Any]] = []

    for j in judgments:
        jid = j["id"]
        meta = topic_by_jid.get(jid, {})
        pair_ids = exemplars_by_jid.get(jid, [])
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
            "exemplar_pair_ids": pair_ids,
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
                "exemplar_pair_count": len(pair_ids),
                "has_conflict": has_conflict,
                "triage_status": "pending_human_review",
                "allowed_actions": ["adopt", "revise", "reject"],
            }
        )
        if is_flagged:
            reasons: list[str] = []
            if has_conflict:
                reasons.append("authority_conflict_note")
            if jid in flagged_jids:
                reasons.append("trace_check_diagnostic")
            needs_decision.append({**card, "attention_reasons": reasons})
        else:
            ready_to_review.append(card)

    for fc in filtered_contradictions:
        needs_decision.append(
            {
                "item_kind": "filtered_exemplar_candidate",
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
            "item_kind": "premise",
            "premise_id": p["id"],
            "judgment_id": p["judgment_id"],
            "premise": p["premise"],
            "as_of": p["as_of"],
            "stale_behavior": p["stale_behavior"],
            "triage_status": "pending_human_review",
            "allowed_actions": ["adopt", "revise", "reject"],
        }
        for p in premises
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
            "premises": premise_cards,
            "summary": {
                "total_traces": ingestion_summary["accepted_count"] + ingestion_summary["rejected_non_text_count"],
                "pure_text_traces": ingestion_summary["accepted_count"],
                "rejected_non_text_traces": ingestion_summary["rejected_non_text_count"],
                "judgment_count": len(judgments),
                "exemplar_pair_count": len(exemplars),
                "open_question_count": len(open_questions),
                "premise_count": len(premises),
                "needs_decision_count": len(needs_decision),
                "ready_to_review_count": len(ready_to_review),
                "trace_check_status": trace_check["status"],
            },
        },
    }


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
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Deterministically crystallize pure-text traces into a ``kdna.draft/1`` + Stage A/B triage packet.

    Zero LLM calls, zero video/audio uploads, zero auto-apply or auto-sign.
    """
    timestamp = _now_utc_iso(now)
    zh = _text(language).lower().startswith("zh")
    lang_tag = "zh" if zh else (_text(language) or "en")

    traces: list[dict[str, Any]] = []
    rejected_non_text: list[dict[str, Any]] = []
    open_question_pool: list[dict[str, Any]] = []
    premise_pool: list[dict[str, Any]] = []

    # 1. Ingest pure-text traces from every configured source
    for rp in repo_paths or []:
        git_out = extract_git_diff_traces(rp, max_commits=max_commits_per_repo, default_recorded_at=timestamp)
        if git_out.get("ok"):
            traces.extend(git_out.get("traces") or [])
            rejected_non_text.extend(git_out.get("rejected_non_text") or [])

    if pr_review_comments is not None:
        pr_out = parse_pr_review_comments(pr_review_comments, default_recorded_at=timestamp)
        traces.extend(pr_out.get("traces") or [])
        open_question_pool.extend(pr_out.get("open_questions") or [])
        rejected_non_text.extend(pr_out.get("rejected_non_text") or [])

    if document_redlines is not None:
        rl_out = parse_document_redlines(document_redlines, default_recorded_at=timestamp)
        traces.extend(rl_out.get("traces") or [])
        rejected_non_text.extend(rl_out.get("rejected_non_text") or [])

    if feedback_state_root is not None or postmortems is not None:
        fb_out = ingest_feedback_and_postmortem_traces(
            state_root=feedback_state_root,
            postmortems=postmortems,
            default_recorded_at=timestamp,
        )
        traces.extend(fb_out.get("traces") or [])
        open_question_pool.extend(fb_out.get("open_questions") or [])
        premise_pool.extend(fb_out.get("premises") or [])
        rejected_non_text.extend(fb_out.get("rejected_non_text") or [])

    for idx, raw_t in enumerate(extra_traces or [], start=1):
        if not isinstance(raw_t, dict):
            continue
        body = _text(raw_t.get("raw_text") or raw_t.get("rationale") or raw_t.get("accepted_after"))
        mt = _text(raw_t.get("media_type")) or "text/plain"
        non_text_err = _check_pure_text_payload(
            text="\n".join(
                p for p in (body, _text(raw_t.get("rejected_before")), _text(raw_t.get("accepted_after"))) if p
            ),
            media_type=mt,
            path_hint=_text(raw_t.get("path")),
        )
        if non_text_err:
            rejected_non_text.append({"code": CODE_NON_TEXT_REJECTED, "locator": f"extra:{idx}", "reason": non_text_err})
            continue
        digest = _sha256_text(f"extra:{idx}:{body}")
        traces.append(
            {
                "trace_id": _text(raw_t.get("trace_id")) or f"trace-{digest.split(':')[-1][:12]}",
                "trace_kind": _text(raw_t.get("trace_kind")) or "extra_trace",
                "origin": _text(raw_t.get("origin")) or "record",
                "authority_rank": assign_authority_rank(
                    origin=raw_t.get("origin"),
                    ownership=raw_t.get("ownership") or "works",
                    explicit_rank=raw_t.get("authority_rank"),
                ),
                "title": _text(raw_t.get("title")) or f"Trace {idx}",
                "source_ref": _text(raw_t.get("source_ref")) or f"src:trace-{idx}",
                "source_identity": _sanitize_locator(_text(raw_t.get("source_identity")) or f"trace:{idx}"),
                "recorded_at": _coerce_utc_iso(raw_t.get("recorded_at"), timestamp),
                "context": _text(raw_t.get("context")) or _text(raw_t.get("title")) or f"Trace {idx}",
                "rejected_before": _truncate_text(_text(raw_t.get("rejected_before")), 1800),
                "accepted_after": _truncate_text(_text(raw_t.get("accepted_after")), 1800),
                "rationale": _truncate_text(_text(raw_t.get("rationale")) or body, 1800),
                "raw_text": body,
                "artifact_anchor": raw_t.get("artifact_anchor")
                if isinstance(raw_t.get("artifact_anchor"), dict)
                else {"media_type": mt, "digest": digest, "locator_note": f"trace:{idx}"},
                "boundaries_hint": _text(raw_t.get("boundaries")),
                "misuse_hint": raw_t.get("misuse") if isinstance(raw_t.get("misuse"), list) else [],
            }
        )

    for idx, raw_oq in enumerate(explicit_open_questions or [], start=1):
        if not isinstance(raw_oq, dict):
            continue
        basis_in = raw_oq.get("basis") if isinstance(raw_oq.get("basis"), dict) else {}
        oq = _build_open_question_candidate(
            raw_id=_text(raw_oq.get("id")) or f"oq:explicit-{idx}",
            question=_text(raw_oq.get("question")),
            state=_text(raw_oq.get("state") or basis_in.get("kind") or "open").lower(),
            recorded_at=_coerce_utc_iso(raw_oq.get("recorded_at"), timestamp),
            scope_note=_text(raw_oq.get("scope_note")),
            source_refs=basis_in.get("source_refs") or raw_oq.get("source_refs"),
            context_note=_text(basis_in.get("context_note") or raw_oq.get("context_note")),
            declined_by=basis_in.get("declined_by") or raw_oq.get("declined_by"),
            declined_at=basis_in.get("declined_at") or raw_oq.get("declined_at"),
            decline_note=_text(basis_in.get("decline_note") or raw_oq.get("decline_note")),
            conflicting_source_refs=basis_in.get("conflicting_source_refs") or raw_oq.get("conflicting_source_refs"),
            conflict_summary=_text(basis_in.get("conflict_summary") or raw_oq.get("conflict_summary")),
            related_judgment_ids=raw_oq.get("related_judgment_ids"),
        )
        if oq:
            open_question_pool.append(oq)

    for idx, raw_prem in enumerate(explicit_premises or [], start=1):
        if isinstance(raw_prem, dict):
            prem = _normalize_premise_candidate(
                raw_prem,
                default_id=f"prem:explicit-{idx}",
                default_as_of=_today_ymd(timestamp),
            )
            if prem:
                premise_pool.append(prem)

    if not traces:
        return {
            "ok": False,
            "code": "KDNA_TRACE_NO_PURE_TEXT_TRACES",
            "error": "No valid pure-text traces were ingested; cannot emit a zero-judgment KDNA draft.",
            "sovereignty": "human_only",
            "auto_apply_allowed": False,
            "action_authorized": False,
            "rejected_non_text": rejected_non_text,
        }

    # 2. Extract negative-first claims from each trace and reduce by Authority Rank 1 > 2 > 3 > 4
    trace_by_claim_id: dict[str, dict[str, Any]] = {}
    claims: list[dict[str, Any]] = []
    sources_map: dict[str, dict[str, str]] = {}

    for tr in traces:
        sref = _text(tr.get("source_ref"))
        if sref and sref not in sources_map:
            sources_map[sref] = {
                "id": sref,
                "identity": _sanitize_locator(_text(tr.get("source_identity")) or sref),
                "title": _truncate_text(_text(tr.get("title")) or sref, 120),
            }
        neg = _extract_negative_guardrails_from_trace(tr, lang_tag)
        cid = f"claim-{tr['trace_id']}"
        trace_by_claim_id[cid] = tr
        claims.append(
            {
                "claim_id": cid,
                "unit_id": tr["trace_id"],
                "source_ref": sref,
                "source_title": tr["title"],
                "authority_rank": int(tr.get("authority_rank") or AUTHORITY_RANK_NOTES_TASKS),
                "focus_hint": neg["focus"],
                "stance": neg["statement"],
                "form": neg["form"],
                "applies_when": _truncate_text(_text(tr.get("context")) or tr["title"], 240),
                "boundaries": neg["boundaries"],
                "exceptions": neg["exceptions"],
                "misuse": neg["misuse"],
                "quotes": [_truncate_text(tr["rationale"] or tr["raw_text"], 220)] if (tr.get("rationale") or tr.get("raw_text")) else [],
            }
        )
        if isinstance(tr.get("premise_hint"), dict):
            prem = _normalize_premise_candidate(
                tr["premise_hint"],
                default_id=f"prem:{tr['trace_id']}",
                default_as_of=_today_ymd(tr.get("recorded_at")),
            )
            if prem:
                prem["_source_trace_id"] = tr["trace_id"]
                premise_pool.append(prem)

    reduced = reduce_claims_by_authority(claims, lang=lang_tag)
    reduced_topics = reduced.get("topics") or []

    # 3. Build judgments + contrastive exemplar pairs + peer-conflict open questions
    draft_judgments: list[dict[str, Any]] = []
    emitted_exemplars: list[dict[str, Any]] = []
    filtered_contradictions: list[dict[str, Any]] = []
    topic_records: list[dict[str, Any]] = []
    trace_to_jid: dict[str, str] = {}
    used_jids: set[str] = set()

    for idx, topic in enumerate(reduced_topics, start=1):
        base_slug = _slugify_id(topic.get("focus") or f"rule-{idx}", f"rule-{idx}")[:32]
        jid = f"j:{idx}-{base_slug}"
        while jid in used_jids:
            jid = f"{jid}-{idx}"
        used_jids.add(jid)

        stmt = _truncate_text(_text(topic.get("stance")), 1200)
        if not stmt:
            continue
        form = "rule" if topic.get("form") == "rule" else "conclusion"
        answer_kind = "guidance" if form == "rule" else "preference"
        boundaries = _text(topic.get("boundaries"))
        exceptions = [e for e in (topic.get("exceptions") or []) if isinstance(e, dict) and _text(e.get("when"))]
        misuse = [m for m in (topic.get("misuse") or []) if isinstance(m, str) and m.strip()]
        srefs = [r for r in (topic.get("source_refs") or []) if r in sources_map]

        observed_basis = _truncate_text(
            (
                f"从轨迹来源（{', '.join(srefs[:4])}）直接观测提炼"
                if zh and srefs
                else (
                    f"Directly observed from local pure-text traces ({', '.join(srefs[:4])})."
                    if srefs
                    else ("从本地纯文本轨迹直接观测提炼" if zh else "Directly observed from supplied pure-text traces.")
                )
            ),
            240,
        )
        jdoc: dict[str, Any] = {
            "id": jid,
            "focus": _truncate_text(_text(topic.get("focus")) or f"Judgment {idx}", 140),
            "form": form,
            "statement": stmt,
            "applies_when": _truncate_text(_text(topic.get("applies_when")) or (summary or title), 260),
            "answer_kind": answer_kind,
            "method": {"term": "observation", "roles": {"observed_basis": observed_basis}},
        }
        if form == "rule":
            jdoc["formation_rule"] = stmt
        if boundaries:
            jdoc["boundaries"] = _truncate_text(boundaries, 800)
            if exceptions:
                jdoc["exceptions"] = exceptions[:4]
        elif exceptions:
            jdoc["boundaries"] = (
                "仅适用于所述范围，例外情形按例外条款处理。"
                if zh
                else "Applies within stated scope subject to declared conditional exceptions."
            )
            jdoc["exceptions"] = exceptions[:4]
        if misuse:
            jdoc["misuse"] = [_truncate_text(m, 300) for m in misuse[:4]]
        if srefs:
            jdoc["source_refs"] = srefs[:16]
        reasons = [q for q in (topic.get("quotes") or []) if isinstance(q, str) and q.strip()][:2]
        if reasons:
            jdoc["reasons"] = [_truncate_text(r, 320) for r in reasons]

        draft_judgments.append(jdoc)
        topic_records.append({**topic, "judgment_id": jid})

        # Surface unresolved same-rank peer conflicts honestly into `open_questions` (`state: "conflicted"`)
        if topic.get("has_conflict"):
            claim_objs = [trace_by_claim_id[cid] for cid in (topic.get("claim_ids") or []) if cid in trace_by_claim_id]
            top_rank = int(topic.get("highest_rank") or AUTHORITY_RANK_NOTES_TASKS)
            peer_refs = list(
                dict.fromkeys(
                    c["source_ref"] for c in claim_objs if int(c.get("authority_rank") or 3) == top_rank and c.get("source_ref")
                )
            )
            if len(peer_refs) >= 2:
                oq = _build_open_question_candidate(
                    raw_id=f"oq:conflict-{idx}",
                    question=(
                        f"同级来源在「{jdoc['focus']}」上存在分歧，最终以哪条为准？"
                        if zh
                        else f"Peer traces disagree on '{jdoc['focus']}'; which standard should govern?"
                    ),
                    state="conflicted",
                    recorded_at=timestamp,
                    scope_note=f"Detected across equal-authority traces (Rank {top_rank})",
                    conflicting_source_refs=peer_refs,
                    conflict_summary=_text(topic.get("conflict_summary")) or "Equal-rank traces hold opposing stances.",
                    related_judgment_ids=[jid],
                )
                if oq:
                    open_question_pool.append(oq)

        # Attach contrastive observed exemplar pairs from member traces (capped per judgment & total <= 128)
        norm_parent = _normalize_judgment_for_trace(jdoc, is_draft=True)
        per_j_count = 0
        for cid in topic.get("claim_ids") or []:
            tr = trace_by_claim_id.get(cid)
            if not tr:
                continue
            trace_to_jid[tr["trace_id"]] = jid
            if per_j_count >= max_exemplars_per_judgment or len(emitted_exemplars) >= EXP_EXEMPLAR_PAIRS_MAX_ITEMS:
                continue
            before = _text(tr.get("rejected_before"))
            after = _text(tr.get("accepted_after"))
            if not before or not after:
                continue
            norm_b = _normalize_for_pair_compare(before)
            norm_a = _normalize_for_pair_compare(after)
            if (
                not norm_b
                or not norm_a
                or norm_b == norm_a
                or _meaningful_char_count(norm_b) < 3
                or _meaningful_char_count(norm_a) < 3
                or _PLACEHOLDER_TEXT_RE.match(before)
                or _PLACEHOLDER_TEXT_RE.match(after)
            ):
                continue

            pair_id = f"ep:{len(emitted_exemplars) + 1}-{tr['trace_id'][-6:]}"
            contrast_note = _build_contrast_note(tr, lang_tag)
            anchor_raw = tr.get("artifact_anchor") if isinstance(tr.get("artifact_anchor"), dict) else None
            pair_obj: dict[str, Any] = {
                "id": pair_id,
                "judgment_id": jid,
                "kind": "observed",
                "context": _truncate_text(_text(tr.get("context")) or tr["title"], 400),
                "rejected_before": _truncate_text(before, 1600),
                "accepted_after": _truncate_text(after, 1600),
                "contrast_note": _truncate_text(contrast_note, 600),
            }
            if anchor_raw and _DIGEST_RE.match(_text(anchor_raw.get("digest"))) and _text(anchor_raw.get("locator_note")):
                mt = _text(anchor_raw.get("media_type")) or "text/plain"
                if not _FORBIDDEN_MEDIA_TYPE_RE.match(mt):
                    pair_obj["artifact_anchor"] = {
                        "media_type": mt,
                        "digest": _text(anchor_raw["digest"]),
                        "locator_note": _sanitize_locator(_text(anchor_raw["locator_note"])),
                    }

            # Do not silently emit a pair that contradicts its parent judgment; hold for human triage!
            contradiction = detect_exemplar_prose_contradiction(pair_obj, norm_parent) if norm_parent else None
            if contradiction:
                filtered_contradictions.append({**pair_obj, "contradiction_reason": contradiction["reason"]})
                continue

            emitted_exemplars.append(pair_obj)
            per_j_count += 1

    valid_jids = {j["id"] for j in draft_judgments}
    fallback_jid = draft_judgments[0]["id"]

    # Deduplicate and sanitize open_questions (never colliding with judgment IDs; never in relationships)
    emitted_open_questions: list[dict[str, Any]] = []
    seen_oq_ids: set[str] = set()
    for oq in open_question_pool:
        if len(emitted_open_questions) >= EXP_OPEN_QUESTIONS_MAX_ITEMS:
            break
        oq_copy = copy.deepcopy(oq)
        oid = oq_copy["id"]
        while oid in seen_oq_ids or oid in valid_jids:
            oid = f"{oid}-{len(emitted_open_questions) + 1}"
        oq_copy["id"] = oid
        seen_oq_ids.add(oid)
        if "related_judgment_ids" in oq_copy:
            filtered_rids = [r for r in oq_copy["related_judgment_ids"] if r in valid_jids]
            if filtered_rids:
                oq_copy["related_judgment_ids"] = filtered_rids
            else:
                oq_copy.pop("related_judgment_ids", None)
        emitted_open_questions.append(oq_copy)

    # Deduplicate and bind optional verifiable premises to valid judgment_ids
    emitted_premises: list[dict[str, Any]] = []
    seen_prem_ids: set[str] = set()
    for prem in premise_pool:
        if len(emitted_premises) >= EXP_PREMISES_MAX_ITEMS:
            break
        p_copy = {k: v for k, v in prem.items() if not k.startswith("_")}
        target_jid = _text(p_copy.get("judgment_id"))
        if target_jid not in valid_jids:
            src_tid = prem.get("_source_trace_id")
            target_jid = trace_to_jid.get(src_tid, fallback_jid) if src_tid else fallback_jid
        p_copy["judgment_id"] = target_jid
        pid = p_copy["id"]
        while pid in seen_prem_ids:
            pid = f"{pid}-{len(emitted_premises) + 1}"
        p_copy["id"] = pid
        seen_prem_ids.add(pid)
        emitted_premises.append(p_copy)

    # 4. Assemble top-level asset.extensions (`critical: false` ONLY) within <= 256 KiB budget
    extensions: list[dict[str, Any]] = []
    if emitted_exemplars:
        extensions.append(
            {
                "id": EXP_EXEMPLAR_PAIRS_ID,
                "critical": False,
                "definition": EXP_EXEMPLAR_PAIRS_DEFINITION,
                "value": {"schema_version": EXP_SCHEMA_VERSION, "items": emitted_exemplars},
            }
        )
    if emitted_open_questions:
        extensions.append(
            {
                "id": EXP_OPEN_QUESTIONS_ID,
                "critical": False,
                "definition": EXP_OPEN_QUESTIONS_DEFINITION,
                "value": {"schema_version": EXP_SCHEMA_VERSION, "items": emitted_open_questions},
            }
        )
    if emitted_premises:
        extensions.append(
            {
                "id": EXP_PREMISES_ID,
                "critical": False,
                "definition": EXP_PREMISES_DEFINITION,
                "value": {"schema_version": EXP_SCHEMA_VERSION, "items": emitted_premises},
            }
        )

    # Enforce <= 256 KiB total extension byte budget deterministically by trimming tail items if ever needed
    while extensions and len(_canonical_json(extensions).encode("utf-8")) > EXP_CARRIER_MAX_TOTAL_BYTES:
        largest = max(extensions, key=lambda e: len(e["value"]["items"]))
        if len(largest["value"]["items"]) > 1:
            largest["value"]["items"].pop()
        else:
            extensions.remove(largest)

    slug = _slugify_id(asset_id or title, "trace-crystallized-taste")
    summary_text = _text(summary) or (
        f"从 {len(traces)} 条纯文本工程与审稿轨迹中提炼的负向护栏与对比品味草稿。"
        if zh
        else f"Trace-crystallized negative guardrails and contrastive taste standards distilled from {len(traces)} pure-text traces."
    )
    asset_block: dict[str, Any] = {
        "id": slug,
        "type": "domain",
        "title": _text(title) or "Trace-Crystallized Taste Standards",
        "summary": _truncate_text(summary_text, 400),
        "language": lang_tag,
        "version": version if re.match(r"^\d+\.\d+\.\d+$", _text(version)) else "0.1.0",
        "provenance_mode": "works",
        "keywords": list(dict.fromkeys([_text(domain) or "engineering-taste", "trace-first"])),
    }
    if extensions:
        asset_block["extensions"] = extensions

    draft_doc: dict[str, Any] = {
        "format": DRAFT_FORMAT,
        "asset": asset_block,
        "scope": _truncate_text(summary_text, 400),
        "actors": [{"id": "author", "name": _text(author_name) or "Author", "kind": "person"}],
        "creator": "author",
        "highest_question": draft_judgments[0]["focus"],
        "boundaries": (
            "本草稿仅基于已导入的纯文本轨迹提炼，须经人工审阅签收后才可编译发布。"
            if zh
            else "Distilled strictly from supplied pure-text traces; requires explicit human triage before compiling or publishing."
        ),
        "judgments": draft_judgments,
        "sources": list(sources_map.values()),
        "timestamp": timestamp,
    }

    trace_check = run_local_trace_check(draft_doc, allow_read=True)

    counts_by_kind: dict[str, int] = {}
    for tr in traces:
        k = str(tr.get("trace_kind") or "unknown")
        counts_by_kind[k] = counts_by_kind.get(k, 0) + 1

    ingestion_summary = {
        "accepted_count": len(traces),
        "rejected_non_text_count": len(rejected_non_text),
        "counts_by_kind": counts_by_kind,
        "accepted_traces": traces,
        "rejected_non_text": rejected_non_text,
    }

    triage_packet = _build_triage_packet(
        draft_doc=draft_doc,
        topics=topic_records,
        trace_check=trace_check,
        filtered_contradictions=filtered_contradictions,
        ingestion_summary=ingestion_summary,
        lang=lang_tag,
    )

    return {
        "ok": True,
        "sovereignty": "human_only",
        "auto_apply_allowed": False,
        "auto_sign_allowed": False,
        "action_authorized": False,
        "draft": draft_doc,
        "trace_check": trace_check,
        "triage_packet": triage_packet,
        "ingestion": ingestion_summary,
        "filtered_contradictory_pairs": filtered_contradictions,
    }


# --------------------------------------------------------------------------- #
# 4. Human-Sovereign Triage Application & Pinned-CLI Compilation Helper
# --------------------------------------------------------------------------- #


def apply_human_triage_decisions(
    crystallized: dict[str, Any],
    decisions: dict[str, dict[str, Any]],
    *,
    confirmed_by_human: bool = False,
) -> dict[str, Any]:
    """Apply explicit human Adopt / Revise / Reject decisions to a crystallized draft.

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

    # Prune or revise experimental extension items whose parent judgment was rejected or explicitly triaged
    asset = updated.get("asset") or {}
    new_extensions: list[dict[str, Any]] = []
    for ext in asset.get("extensions") or []:
        eid = ext.get("id")
        items = list((ext.get("value") or {}).get("items") or [])
        kept_items: list[dict[str, Any]] = []
        for item in items:
            iid = item.get("id")
            dec = decisions.get(iid) if isinstance(decisions, dict) else None
            action = _text(dec.get("action")).lower() if isinstance(dec, dict) else "adopt"
            if action == "reject":
                decision_log.append({"id": iid, "action": "reject"})
                continue
            if eid in (EXP_EXEMPLAR_PAIRS_ID, EXP_PREMISES_ID) and item.get("judgment_id") not in kept_jids:
                continue
            if eid == EXP_OPEN_QUESTIONS_ID and "related_judgment_ids" in item:
                rel = [r for r in item["related_judgment_ids"] if r in kept_jids]
                if rel:
                    item["related_judgment_ids"] = rel
                else:
                    item.pop("related_judgment_ids", None)
            if action == "revise" and isinstance(dec, dict) and isinstance(dec.get("patch"), dict):
                item.update(dec["patch"])
            if dec is not None:
                decision_log.append({"id": iid, "action": action})
            kept_items.append(item)
        if kept_items:
            ext["critical"] = False
            ext["value"]["items"] = kept_items
            new_extensions.append(ext)

    if new_extensions:
        asset["extensions"] = new_extensions
    else:
        asset.pop("extensions", None)
    updated["asset"] = asset

    trace_check = run_local_trace_check(updated, allow_read=True)
    return {
        "ok": trace_check["ok"],
        "sovereignty": "human_only",
        "auto_apply_allowed": False,
        "action_authorized": False,
        "draft": updated,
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
    """Gate-checked compile of a human-reviewed ``kdna.draft/1`` into a Container ``0.6.0`` ``.kdna``.

    Enforces:
    1. Explicit ``confirmed_by_human is True`` (never auto-signs/compiles);
    2. Pre-compile ``run_local_trace_check`` (zero errors; optional zero warnings);
    3. Native ``kdna validate-input`` + ``kdna create --draft`` + ``kdna validate --system``
       using the explicitly bound pinned CLI (``0.47.8``).
    """
    if confirmed_by_human is not True:
        return {
            "ok": False,
            "code": "KDNA_HUMAN_CONFIRMATION_REQUIRED",
            "error": "Explicit human confirmation (`confirmed_by_human=True`) is required before compiling a .kdna asset.",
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


__all__ = [
    "CODE_CLI_TRACE_CHECK_UNSUPPORTED",
    "CODE_EXEMPLAR_DEGENERATE_PAIR",
    "CODE_EXEMPLAR_MISSING_CONTRAST",
    "CODE_EXEMPLAR_PROSE_CONTRADICTION",
    "CODE_EXT_DANGLING_JUDGMENT_REF",
    "CODE_EXT_DUPLICATE_ID",
    "CODE_EXT_SCHEMA_INVALID",
    "CODE_NON_TEXT_REJECTED",
    "CODE_OPEN_QUESTION_IN_RELATIONSHIP",
    "CODE_UNBRAKED_PLATITUDE",
    "DRAFT_FORMAT",
    "EXP_CARRIERS_BY_DEF",
    "EXP_CARRIERS_BY_ID",
    "EXP_CARRIER_MAX_DEPTH",
    "EXP_CARRIER_MAX_TEXT_CHARS",
    "EXP_CARRIER_MAX_TOTAL_BYTES",
    "EXP_EXEMPLAR_PAIRS_DEFINITION",
    "EXP_EXEMPLAR_PAIRS_ID",
    "EXP_EXEMPLAR_PAIRS_MAX_ITEMS",
    "EXP_OPEN_QUESTIONS_DEFINITION",
    "EXP_OPEN_QUESTIONS_ID",
    "EXP_OPEN_QUESTIONS_MAX_ITEMS",
    "EXP_PREMISES_DEFINITION",
    "EXP_PREMISES_ID",
    "EXP_PREMISES_MAX_ITEMS",
    "EXP_SCHEMA_VERSION",
    "apply_human_triage_decisions",
    "classify_stance",
    "compile_crystallized_draft",
    "crystallize_traces_to_draft",
    "detect_exemplar_prose_contradiction",
    "extract_git_diff_traces",
    "ingest_feedback_and_postmortem_traces",
    "parse_document_redlines",
    "parse_pr_review_comments",
    "run_cli_trace_check",
    "run_local_trace_check",
    "validate_experimental_extensions",
]
