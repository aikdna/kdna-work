"""KDNA Creation & Revision Studio Engine (Container 0.6.0, ``kdna.draft/1``).

Provides:
1. ``CreationStudioStore``: SQLite-persisted creation sessions surviving restarts.
2. Multi-format lossless material ingestion (``.md``/``.txt``, ``.pdf``, ``.docx``,
   ``.xlsx``, ``.pptx``, folder batches, chunked paste >4K, Obsidian vaults,
   Feishu docs, organized Notes buckets, completed Work sessions, and authorized
   public web URLs) with SHA-256 digests, explicit ``works`` vs ``research``
   ownership separation, and exact substring quote verification.
3. Tool-enabled ``CreationAgent`` (``read_material``, ``propose_judgment``,
   ``revise_judgment``, ``set_asset_structure``, ``link_judgments``, ``search_public``) acting as KDNA Creation Assistant
   with deterministic 6-dimension ``InterviewProbeCoverage``, concise reply
   discipline, true streaming + persist-before-broadcast, 4-tier JSON recovery,
   local offline voice audio + silent ASR polish guard, K05 research scope-only
   authorization gates, private-text query stripping, and multi-provider safety.
4. Single-source ``kdna.draft/1`` compilation, live Container ``0.6.0`` preview
   (``validate-input`` -> ``create --draft`` -> ``validate --system`` ->
   ``review`` -> 2-case honest closure smoke check), same-work ``1.0.N``
   byte-preserving revision with ``kdna diff``, and library publish with
   optional RFC-0018 AEAD password protection.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from .secrets import SecretStore, state_dir as default_state_dir
from .kdna_studio_corpus import (
    AUTHORITY_RANK_AUTHOR,
    AUTHORITY_RANK_FEEDBACK,
    assign_authority_rank,
    enrich_material_unit,
    extract_feedback_history_corpus,
    extract_git_repo_corpus,
    run_map_reduce_corpus,
    should_run_map_reduce,
)
from .kdna_studio_graph import (
    apply_stage_a_patch,
    build_stage_a_blueprint,
    compute_stage_b_triage,
    expand_locked_stage_a_into_session,
    normalize_example_obj,
    normalize_reading_sections,
    normalize_relationships,
)
from .kdna_studio_sandbox import (
    apply_sandbox_counterexample_to_session,
    compute_asset_health_metrics,
    run_sandbox_ab,
    suggest_sandbox_questions,
)
from .kdna_studio_vault import (
    MasterVaultManager,
    PrivateStagingBlockedError,
    derive_asset_uid,
    should_allow_disk_staging,
)
from .memory.privacy import is_privacy_namespace
from .tools import kdna_authoring as _authoring
from .tools import kdna_native as _native
from .tools import kdna_notes as _notes
from .tools import kdna_revision as _revision
from .tools.kdna_library import KdnaLibrary, _native_manifest

CompleteFn = Callable[..., Any]
StreamCompleteFn = Callable[..., Any]
EventEmitFn = Callable[[str, dict[str, Any]], None]

STUDIO_DB_FILENAME = "kdna_creation_studio.sqlite3"
STUDIO_AUDIO_DIRNAME = "kdna-studio-audio"
STUDIO_QUOTES_EXTENSION_DEF = "kdna.studio.quotes/1"

# Process-local RAM-only claim & audio caches for private/locked forging sessions
# (`allow_disk_staging=False`). NEVER written to SQLite, `staging/raw_claims.jsonl`,
# or `kdna-studio-audio/<draft_id>/`.
_EPHEMERAL_CLAIMS_LOCK = threading.RLock()
_SESSION_EPHEMERAL_CLAIMS: dict[tuple[str, str], list[dict[str, Any]]] = {}
_EPHEMERAL_AUDIO_LOCK = threading.RLock()
_SESSION_EPHEMERAL_AUDIO: dict[tuple[str, str], dict[str, tuple[bytes, str]]] = {}


def _ephemeral_session_key(store: CreationStudioStore, draft_id: str) -> tuple[str, str]:
    try:
        root_key = str(Path(store.state_dir).resolve())
    except OSError:
        root_key = str(store.state_dir)
    return (root_key, _text(draft_id))


def _get_ephemeral_claims(store: CreationStudioStore, draft_id: str) -> list[dict[str, Any]]:
    key = _ephemeral_session_key(store, draft_id)
    with _EPHEMERAL_CLAIMS_LOCK:
        return [dict(c) for c in _SESSION_EPHEMERAL_CLAIMS.get(key, [])]


def _set_ephemeral_claims(store: CreationStudioStore, draft_id: str, claims: list[dict[str, Any]]) -> None:
    key = _ephemeral_session_key(store, draft_id)
    with _EPHEMERAL_CLAIMS_LOCK:
        _SESSION_EPHEMERAL_CLAIMS[key] = [dict(c) for c in claims if isinstance(c, dict)]


def _clear_ephemeral_claims(store: CreationStudioStore, draft_id: str) -> None:
    key = _ephemeral_session_key(store, draft_id)
    with _EPHEMERAL_CLAIMS_LOCK:
        _SESSION_EPHEMERAL_CLAIMS.pop(key, None)


def _store_ephemeral_audio(store: CreationStudioStore, draft_id: str, audio_id: str, raw_bytes: bytes, mime: str) -> None:
    key = _ephemeral_session_key(store, draft_id)
    with _EPHEMERAL_AUDIO_LOCK:
        _SESSION_EPHEMERAL_AUDIO.setdefault(key, {})[audio_id] = (bytes(raw_bytes), mime)


def _get_ephemeral_audio(store: CreationStudioStore, draft_id: str, audio_id: str) -> Optional[tuple[bytes, str]]:
    key = _ephemeral_session_key(store, draft_id)
    with _EPHEMERAL_AUDIO_LOCK:
        entry = _SESSION_EPHEMERAL_AUDIO.get(key, {}).get(audio_id)
        return (entry[0], entry[1]) if entry is not None else None


def _clear_ephemeral_audio(store: CreationStudioStore, draft_id: str) -> None:
    key = _ephemeral_session_key(store, draft_id)
    with _EPHEMERAL_AUDIO_LOCK:
        _SESSION_EPHEMERAL_AUDIO.pop(key, None)
MAX_AUDIO_BYTES = 25 * 1024 * 1024  # 25 MiB per local offline audio clip
SUPPORTED_AUDIO_MIMES: dict[str, str] = {
    "m4a": "audio/mp4",
    "wav": "audio/wav",
    "webm": "audio/webm",
    "ogg": "audio/ogg",
}
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,96}$")
ASR_POLISH_MIN_RATIO = 0.65
ASR_POLISH_MAX_RATIO = 1.45
MAX_INTERVIEW_REPLY_ZH_CHARS = 60
MAX_INTERVIEW_ACK_ZH_CHARS = 25
MAX_INTERVIEW_QUESTION_ZH_CHARS = 35
MAX_INTERVIEW_REPLY_EN_CHARS = 180

STARTING_PATHS = (
    "interview",
    "materials",
    "data_interview",
    "research",
    "work_records",
    "revise_or_derive",
)
EPISTEMIC_MODES = ("interview", "works", "research")
MATERIAL_ORIGINS = (
    "record",
    "file",
    "paste",
    "obsidian",
    "feishu",
    "web",
    "asset",
    "work_session",
    "git_commit",
    "git_pr",
    "git_adr",
    "feedback",
)
ADOPTION_STATES = ("pending", "personal", "research", "set_aside")

# Official kdna.draft/1 answer kinds (Container 0.6.0; composite requires full authored JSON).
DRAFT_ANSWER_KINDS = frozenset(_authoring.ANSWER_KINDS - {"composite"})

# Supported local file extensions for lossless extraction (no 10 x 4K hard wall).
SUPPORTED_TEXT_EXTENSIONS = frozenset({
    ".md",
    ".markdown",
    ".txt",
    ".rst",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".log",
})
SUPPORTED_RICH_EXTENSIONS = frozenset({".pdf", ".docx", ".xlsx", ".pptx"})
SUPPORTED_EXTENSIONS = SUPPORTED_TEXT_EXTENSIONS | SUPPORTED_RICH_EXTENSIONS

DEFAULT_CHUNK_SIZE = 3600
DEFAULT_CHUNK_OVERLAP = 200
MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MiB per ingested file
MAX_BATCH_FILES = 120
MAX_AGENT_TOOL_STEPS = 6

K05_NOTICE_ZH = (
    "K05 授权说明：您仅确认公开调研范围、目标网址与调研方向；"
    "系统不会要求非专家背书陌生领域的专业结论，所有判断将清晰标注公开来源与摘要。"
)
K05_NOTICE_EN = (
    "K05 Authorization Notice: You are confirming research scope, target public URLs, "
    "and inquiry direction only; you are never asked to certify unfamiliar domain truth. "
    "Every proposed judgment will carry explicit external source citations."
)

_IGNORED_WALK_DIRS = frozenset({
    ".git",
    ".obsidian",
    ".trash",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
    "target",
})

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json|markdown|md|text)?\s*(.*?)\s*```", re.DOTALL)
_SECRET_LIKE_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{12,}|ghp_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|"
    r"AIza[0-9A-Za-z_\-]{20,}|Bearer\s+[A-Za-z0-9._\-]{12,}|"
    r"-----BEGIN [A-Z ]+PRIVATE KEY-----)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_LOCAL_PATH_RE = re.compile(r"(?:/Users/[^\s\"']+|/home/[^\s\"']+|[A-Za-z]:\\[^\s\"']+)")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _strip_reasoning_and_fences(raw: str) -> str:
    """Strip ``<think>...</think>`` tags and outer markdown fences safely."""
    if not raw:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", raw).strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        match = _CODE_FENCE_RE.fullmatch(cleaned)
        if match:
            cleaned = match.group(1).strip()
    return cleaned


_CTRL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _escape_raw_string_newlines(raw: str) -> str:
    """Escape unescaped CR/LF/TAB characters inside JSON string literals."""
    out: list[str] = []
    in_str = False
    escaped = False
    for ch in raw:
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\":
            out.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            continue
        if in_str and ch == "\n":
            out.append("\\n")
        elif in_str and ch == "\r":
            out.append("\\r")
        elif in_str and ch == "\t":
            out.append("\\t")
        else:
            out.append(ch)
    return "".join(out)


def _extract_balanced_json(raw: str) -> Optional[str]:
    """Extract the outermost balanced ``{...}`` block, auto-closing truncation if needed."""
    start = raw.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    escaped = False
    end = -1
    for i in range(start, len(raw)):
        ch = raw[i]
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i
                break
    if end != -1:
        return raw[start : end + 1]
    # Truncated object: repair unclosed string / brackets / braces cleanly.
    fragment = raw[start:]
    if in_str:
        fragment += '"'
    stack: list[str] = []
    in_s = False
    esc = False
    for ch in fragment:
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_s = not in_s
            continue
        if in_s:
            continue
        if ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack and stack[-1] == ch:
            stack.pop()
    fragment = _TRAILING_COMMA_RE.sub(r"\1", fragment).rstrip(" ,:\t\r\n")
    return fragment + "".join(reversed(stack))


def _repair_unescaped_inner_quotes(raw: str) -> str:
    """Heuristically escape stray double quotes inside JSON string values."""
    out: list[str] = []
    n = len(raw)
    in_str = False
    escaped = False
    for i, ch in enumerate(raw):
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\":
            out.append(ch)
            escaped = True
            continue
        if ch == '"':
            if not in_str:
                in_str = True
                out.append(ch)
            else:
                # Look ahead past whitespace: a valid closing quote precedes :, ,, }, or ] (or EOF).
                j = i + 1
                while j < n and raw[j] in " \t\r\n":
                    j += 1
                if j >= n or raw[j] in ":,}]":
                    in_str = False
                    out.append(ch)
                else:
                    out.append('\\"')
            continue
        out.append(ch)
    return "".join(out)


_TIER4_STRING_KEYS = (
    "judgment_id",
    "focus",
    "statement",
    "applies_when",
    "boundaries",
    "form",
    "answer_kind",
    "method_term",
    "material_id",
    "query",
    "polished_text",
)
_TIER4_LIST_KEYS = ("reasons", "misuse", "source_refs", "quotes", "urls")


def _regex_recover_known_fields(raw: str) -> Optional[dict[str, Any]]:
    """Tier-4 deterministic field recovery when structural JSON parsing fails."""
    recovered: dict[str, Any] = {}
    for key in _TIER4_STRING_KEYS:
        m = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:[^"\\]|\\.)*)"', raw, re.DOTALL)
        if not m:
            # Handle truncated trailing string value without closing quote.
            m = re.search(rf'"{re.escape(key)}"\s*:\s*"([^"\n}}]+)', raw)
        if m:
            val = m.group(1).replace('\\"', '"').replace("\\n", "\n").strip()
            if val:
                recovered[key] = val
    for key in _TIER4_LIST_KEYS:
        m = re.search(rf'"{re.escape(key)}"\s*:\s*\[([^\]]*)\]', raw, re.DOTALL)
        if m:
            items = [
                s.replace('\\"', '"').strip()
                for s in re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))
                if s.strip()
            ]
            if items:
                recovered[key] = items
    return recovered or None


def parse_json_resilient(raw: Any) -> tuple[Optional[dict[str, Any]], int]:
    """4-tier JSON & control-char resilient parser returning ``(dict_or_none, tier_used)``.

    Tier 1: direct ``json.loads``.
    Tier 2: strip reasoning/fences + illegal control chars + raw string newlines.
    Tier 3: balanced-brace extraction + trailing-comma & unescaped-quote repair + auto-close.
    Tier 4: deterministic regex recovery of known Studio tool/polish fields.
    """
    if isinstance(raw, dict):
        return raw, 1
    if not isinstance(raw, str) or not raw.strip():
        return None, 0

    # Tier 1: strict direct parse
    try:
        direct = json.loads(raw)
        if isinstance(direct, dict):
            return direct, 1
    except (ValueError, json.JSONDecodeError):
        pass

    # Tier 2: strip reasoning/fences + control characters + literal newlines in strings
    cleaned = _strip_reasoning_and_fences(raw)
    fence = _CODE_FENCE_RE.search(cleaned)
    if fence:
        cleaned = fence.group(1).strip()
    sanitized = _escape_raw_string_newlines(_CTRL_CHAR_RE.sub("", cleaned))
    try:
        parsed2 = json.loads(sanitized)
        if isinstance(parsed2, dict):
            return parsed2, 2
    except (ValueError, json.JSONDecodeError):
        pass

    # Tier 3: balanced-brace extraction + trailing comma / unescaped quote repair / auto-close
    balanced = _extract_balanced_json(sanitized)
    if balanced:
        repaired = _TRAILING_COMMA_RE.sub(r"\1", balanced)
        for candidate in (repaired, _repair_unescaped_inner_quotes(repaired)):
            try:
                parsed3 = json.loads(candidate)
                if isinstance(parsed3, dict):
                    return parsed3, 3
            except (ValueError, json.JSONDecodeError):
                continue

    # Tier 4: deterministic regex recovery of known fields
    fallback = _regex_recover_known_fields(sanitized)
    if fallback:
        return fallback, 4
    return None, 0


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    parsed, _tier = parse_json_resilient(text)
    return parsed


# --------------------------------------------------------------------------- #
# Deterministic 6-Dimension InterviewProbeCoverage & Concise Reply Guard
# --------------------------------------------------------------------------- #

PROBE_DIMENSIONS: tuple[dict[str, str], ...] = (
    {
        "id": "core_tradeoff",
        "label_zh": "核心取舍",
        "label_en": "Core trade-off",
        "hint_zh": "追问用户在这类场景里真正优先保什么、宁愿舍什么（形成 focus + statement）。",
        "hint_en": "Ask what the author prioritizes and deliberately trades off here (focus + statement).",
    },
    {
        "id": "anchor_example",
        "label_zh": "真实锚点案例",
        "label_en": "Real anchor case",
        "hint_zh": "追问一个最近亲历的具体案例或触发瞬间（形成真实案例与核心理由）。",
        "hint_en": "Ask for one concrete recent incident or real example anchoring this stance.",
    },
    {
        "id": "method_basis",
        "label_zh": "形成依据",
        "label_en": "Formation basis",
        "hint_zh": "追问这条判断靠什么验证或怎么比较出来的（经验、对照标准、证据还是直觉）。",
        "hint_en": "Ask what basis or comparison method led to this judgment (evidence, criteria, experience, or instinct).",
    },
    {
        "id": "stage_and_preconditions",
        "label_zh": "生效阶段与前提",
        "label_en": "Stage & preconditions",
        "hint_zh": "追问这条判断在哪个阶段、什么具体前提下才生效，避免笼统适用。",
        "hint_en": "Ask at which workflow stage and under what concrete preconditions this judgment applies.",
    },
    {
        "id": "brakes_and_exceptions",
        "label_zh": "刹车边界与例外",
        "label_en": "Brakes & exceptions",
        "hint_zh": "追问什么情况下必须踩刹车不按这条做，或有哪些明确例外。",
        "hint_en": "Ask when to hit the brakes and NOT apply this judgment, or what explicit exceptions override it.",
    },
    {
        "id": "misuse_warning",
        "label_zh": "防误用警示",
        "label_en": "Anti-misuse warning",
        "hint_zh": "追问如果别人或 AI 机械套用这条判断，最容易走偏成什么样。",
        "hint_en": "Ask how someone or an AI could mechanically misapply this judgment if taken too literally.",
    },
)


def _is_specific_applies_when(judgment: dict[str, Any], session: dict[str, Any]) -> bool:
    applies = _text(judgment.get("applies_when"))
    if not applies or len(applies) < 4:
        return False
    generic = {
        _text(session.get("title")),
        _text(session.get("summary")),
        _text(session.get("domain")),
        _text(judgment.get("focus")),
        "通用场景",
        "general",
    }
    return applies not in generic


def _has_method_basis(judgment: dict[str, Any]) -> bool:
    raw_method = judgment.get("method")
    if isinstance(raw_method, dict) and _text(raw_method.get("term")) not in ("", "other"):
        return True
    if isinstance(raw_method, str) and raw_method.strip() not in ("", "other"):
        return True
    reasons = _normalize_string_list(judgment.get("reasons"))
    return len(reasons) >= 2


def compute_probe_coverage(session: dict[str, Any]) -> dict[str, Any]:
    """Deterministically compute 6-dimension probe coverage and the single best next probe."""
    active_judgments = [
        j for j in (session.get("judgments") or [])
        if isinstance(j, dict) and j.get("adoption") != "set_aside"
    ]
    total_active = len(active_judgments)

    def _slot_covered(j: dict[str, Any], dim_id: str) -> bool:
        if dim_id == "core_tradeoff":
            return bool(_text(j.get("focus")) and _text(j.get("statement")))
        if dim_id == "anchor_example":
            return bool(_normalize_string_list(j.get("reasons")) or _extract_quote_strings(j.get("quotes")))
        if dim_id == "method_basis":
            return _has_method_basis(j)
        if dim_id == "stage_and_preconditions":
            return _is_specific_applies_when(j, session)
        if dim_id == "brakes_and_exceptions":
            return bool(_text(j.get("boundaries")) or _normalize_exceptions_arg(j.get("exceptions")))
        if dim_id == "misuse_warning":
            return bool(_normalize_string_list(j.get("misuse")))
        return False

    dimensions_out: list[dict[str, Any]] = []
    next_probe: Optional[dict[str, Any]] = None

    for spec in PROBE_DIMENSIONS:
        dim_id = spec["id"]
        if total_active == 0:
            covered_j = 0
            covered = False
            missing_target = None
        else:
            covered_j = sum(1 for j in active_judgments if _slot_covered(j, dim_id))
            covered = covered_j == total_active
            missing_target = next((j for j in active_judgments if not _slot_covered(j, dim_id)), None)

        dimensions_out.append({
            "id": dim_id,
            "label_zh": spec["label_zh"],
            "label_en": spec["label_en"],
            "covered": covered,
            "covered_count": covered_j,
            "total_count": total_active,
        })

        if next_probe is None and not covered:
            next_probe = {
                "dimension": dim_id,
                "label_zh": spec["label_zh"],
                "label_en": spec["label_en"],
                "target_judgment_id": _text(missing_target.get("id")) if isinstance(missing_target, dict) else None,
                "target_focus": _text(missing_target.get("focus")) if isinstance(missing_target, dict) else None,
                "prompt_hint_zh": spec["hint_zh"],
                "prompt_hint_en": spec["hint_en"],
            }

    covered_dims = sum(1 for d in dimensions_out if d["covered"])
    return {
        "dimensions": dimensions_out,
        "covered_count": covered_dims,
        "total_dimensions": len(PROBE_DIMENSIONS),
        "next_probe": next_probe,
    }


def _clean_reply_prose(text: str) -> str:
    cleaned = _strip_reasoning_and_fences(text)
    cleaned = re.sub(r"^\s*[-*•]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s*#+\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def enforce_concise_interview_reply(text: str, *, lang: str = "zh") -> str:
    """Keep live interview replies focused on at most 1 ack + 1 complete question.

    Never truncates a sentence or Chinese word by raw character index: only drops
    *extra* sentences beyond the first complete acknowledgment and first complete
    question. If a single sentence alone exceeds the soft target, it is returned
    intact rather than chopped mid-clause.
    """
    cleaned = _clean_reply_prose(text)
    if not cleaned:
        return ""
    zh = _normalize_language(lang) == "zh"
    if not zh:
        parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", cleaned) if p.strip()]
        acks = [p for p in parts if "?" not in p]
        questions = [p for p in parts if "?" in p]
        first_q = questions[0] if questions else ""
        first_ack = acks[0] if acks else ""
        if first_ack and first_q:
            combined = f"{first_ack} {first_q}"
            return combined if len(combined) <= MAX_INTERVIEW_REPLY_EN_CHARS else first_q
        return first_q or first_ack or cleaned

    # Chinese: split strictly on complete sentence terminators (never slice inside a sentence).
    segments = [s.strip() for s in re.split(r"(?<=[。！？!?])", cleaned) if s.strip()]
    acks = [s for s in segments if "？" not in s and "?" not in s]
    questions = [s for s in segments if "？" in s or "?" in s]

    first_q = questions[0].replace("?", "？") if questions else ""
    if first_q:
        # Keep only the first complete question sentence if multiple '?' were glued together.
        q_idx = first_q.find("？")
        if q_idx != -1:
            first_q = first_q[: q_idx + 1]
    first_ack = acks[0] if acks else ""

    if first_ack and first_q:
        combined = f"{first_ack}{first_q}"
        if len(combined) <= MAX_INTERVIEW_REPLY_ZH_CHARS:
            return combined
        return first_q
    if first_q:
        return first_q
    return first_ack or cleaned


# --------------------------------------------------------------------------- #
# Silent Same-Turn ASR Auto-Polish with 0.65-1.45 Anti-Truncation Guard
# --------------------------------------------------------------------------- #


def guard_asr_polish(
    raw_text: str,
    candidate_text: str,
    *,
    min_ratio: float = ASR_POLISH_MIN_RATIO,
    max_ratio: float = ASR_POLISH_MAX_RATIO,
) -> dict[str, Any]:
    """Deterministic anti-truncation / anti-inflation guard for ASR transcript polish.

    Accepts ``candidate_text`` ONLY when its effective length ratio relative to
    ``raw_text`` lies within ``[0.65, 1.45]``; otherwise rejects polish and keeps
    the immutable ``raw_text`` untouched.
    """
    raw = raw_text.strip()
    cand = _strip_reasoning_and_fences(candidate_text or "").strip()
    raw_eff = len(re.sub(r"\s+", "", raw))
    cand_eff = len(re.sub(r"\s+", "", cand))
    if raw_eff == 0:
        return {
            "text": raw,
            "raw_text": raw,
            "polished_text": None,
            "applied": False,
            "rejected": False,
            "length_ratio": 1.0,
        }
    if cand_eff == 0:
        return {
            "text": raw,
            "raw_text": raw,
            "polished_text": None,
            "applied": False,
            "rejected": True,
            "length_ratio": 0.0,
        }
    ratio = cand_eff / raw_eff
    if ratio < min_ratio or ratio > max_ratio:
        return {
            "text": raw,
            "raw_text": raw,
            "polished_text": None,
            "applied": False,
            "rejected": True,
            "length_ratio": round(ratio, 4),
        }
    changed = cand != raw
    return {
        "text": cand,
        "raw_text": raw,
        "polished_text": cand if changed else None,
        "applied": changed,
        "rejected": False,
        "length_ratio": round(ratio, 4),
    }


def polish_asr_transcript(
    raw_text: str,
    *,
    complete: Optional[CompleteFn],
    model: str,
    lang: str = "zh",
) -> dict[str, Any]:
    """Silently fix ASR homophones/typos/punctuation with deterministic 0.65-1.45 guard."""
    raw = raw_text.strip()
    if not raw or len(raw) < 4 or complete is None or not _text(model):
        return {
            "text": raw,
            "raw_text": raw,
            "polished_text": None,
            "applied": False,
            "rejected": False,
            "length_ratio": 1.0,
        }
    zh = _normalize_language(lang) == "zh"
    prompt = (
        "你是语音转写轻校对助手。仅修正明显的同音错别字和标点断句，"
        "严禁缩写、删减、总结或改写原意，保留全部细节和语气。"
        '只输出 JSON：{"polished_text": "..."}。'
        if zh
        else (
            "Fix only obvious ASR typos, homophones, and punctuation. "
            "Do NOT summarize, shorten, expand, or alter meaning. "
            'Return ONLY JSON: {"polished_text": "..."}.'
        )
    )
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": raw},
    ]
    try:
        try:
            turn = complete(model, messages, tools=None)
        except TypeError:
            turn = complete(model, messages)
        reply_text = getattr(turn, "text", None) or ""
        parsed, _tier = parse_json_resilient(reply_text)
        candidate = _text((parsed or {}).get("polished_text")) if isinstance(parsed, dict) else _strip_reasoning_and_fences(reply_text)
    except Exception:  # noqa: BLE001
        return {
            "text": raw,
            "raw_text": raw,
            "polished_text": None,
            "applied": False,
            "rejected": False,
            "length_ratio": 1.0,
        }
    return guard_asr_polish(raw, candidate)


def _encode_quotes_extension(jid: str, quotes: list[str]) -> Optional[dict[str, Any]]:
    clean = [q.strip() for q in quotes if isinstance(q, str) and q.strip()]
    if not clean:
        return None
    return {
        "id": f"extension:quotes:{jid}",
        "critical": False,
        "definition": STUDIO_QUOTES_EXTENSION_DEF,
        "value": {
            "kind": "list",
            "items": [{"kind": "text", "value": q} for q in clean],
        },
    }


def _extract_quotes_from_extensions(raw_extensions: Any) -> list[str]:
    if not isinstance(raw_extensions, list):
        return []
    out: list[str] = []
    for ext in raw_extensions:
        if not isinstance(ext, dict) or ext.get("definition") != STUDIO_QUOTES_EXTENSION_DEF:
            continue
        val = ext.get("value")
        if isinstance(val, dict) and val.get("kind") == "list":
            for item in val.get("items") or []:
                if isinstance(item, dict) and item.get("kind") == "text":
                    t = _text(item.get("value"))
                    if t:
                        out.append(t)
    return list(dict.fromkeys(out))


def _default_epistemic_mode(starting_path: str, explicit: Optional[str] = None) -> str:
    if explicit in EPISTEMIC_MODES:
        return str(explicit)
    if starting_path == "interview":
        return "interview"
    if starting_path == "research":
        return "research"
    return "works"


def _normalize_language(lang: Optional[str]) -> str:
    raw = _text(lang)
    if not raw:
        return "zh"
    low = raw.lower()
    if low.startswith("en"):
        return "en"
    if low.startswith("zh"):
        return "zh"
    return raw


def _normalize_creator(raw: Any, language: str = "zh") -> dict[str, str]:
    default_name = "作者" if language.lower().startswith("zh") else "Author"
    if isinstance(raw, str) and raw.strip():
        return {"id": "author", "name": raw.strip()[:120], "kind": "person"}
    if isinstance(raw, dict):
        cid = _text(raw.get("id")) or "author"
        name = _text(raw.get("name")) or default_name
        kind = _text(raw.get("kind")) or "person"
        if kind not in _authoring.ACTOR_KINDS:
            kind = "person"
        return {"id": cid[:64], "name": name[:120], "kind": kind}
    return {"id": "author", "name": default_name, "kind": "person"}


def _slugify_asset_id(title: str, draft_id: str) -> str:
    slug = _authoring._slug(title or draft_id, "work-asset")
    if not _authoring._DRAFT_SLUG_RE.match(slug):
        slug = f"a-{slug}"
    return slug[:64]


def _chunk_text(
    text: str,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[dict[str, Any]]:
    """Split arbitrarily large text into paragraph-aware indexed chunks."""
    if not text:
        return []
    total = len(text)
    if total <= chunk_size:
        return [{"chunk_index": 0, "start": 0, "end": total, "text": text}]

    chunks: list[dict[str, Any]] = []
    pos = 0
    idx = 0
    step_min = max(256, chunk_size - overlap)
    while pos < total:
        end = min(total, pos + chunk_size)
        if end < total:
            # Prefer a clean paragraph or sentence boundary in the last quarter.
            window_start = pos + int(chunk_size * 0.72)
            split_at = text.rfind("\n\n", window_start, end)
            if split_at == -1:
                split_at = text.rfind("\n", window_start, end)
            if split_at == -1:
                for sep in ("。", ". ", "！", "!", "？", "?"):
                    found = text.rfind(sep, window_start, end)
                    if found != -1:
                        split_at = found + len(sep)
                        break
            if split_at != -1 and split_at > pos + 200:
                end = split_at
        chunks.append({
            "chunk_index": idx,
            "start": pos,
            "end": end,
            "text": text[pos:end],
        })
        idx += 1
        if end >= total:
            break
        next_pos = max(pos + step_min, end - overlap)
        pos = next_pos if next_pos > pos else end
    return chunks


# --------------------------------------------------------------------------- #
# Lossless Multi-Format File Extraction
# --------------------------------------------------------------------------- #


def extract_text_from_bytes(filename: str, raw: bytes) -> tuple[str, Optional[str]]:
    """Extract lossless text from ``.md/.txt/.pdf/.docx/.xlsx/.pptx`` bytes.

    Returns ``(text, error_message)``.
    """
    if len(raw) > MAX_FILE_BYTES:
        return "", f"file '{filename}' exceeds {MAX_FILE_BYTES // (1024 * 1024)} MiB limit"
    ext = Path(filename).suffix.lower()

    if ext in SUPPORTED_TEXT_EXTENSIONS or ext == "":
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
        return text, None

    if ext == ".pdf":
        try:
            import pypdf  # type: ignore[import-not-found]

            reader = pypdf.PdfReader(io.BytesIO(raw))
            pages: list[str] = []
            for idx, page in enumerate(reader.pages, start=1):
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    pages.append(f"--- Page {idx} ---\n{page_text}")
            return "\n\n".join(pages), None
        except Exception as exc:  # noqa: BLE001
            return "", f"failed to extract PDF '{filename}': {exc}"

    if ext == ".docx":
        try:
            import docx  # type: ignore[import-not-found]

            document = docx.Document(io.BytesIO(raw))
            parts: list[str] = []
            for para in document.paragraphs:
                line = para.text.strip()
                if line:
                    parts.append(line)
            for table in document.tables:
                for row in table.rows:
                    cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                    if any(cells):
                        parts.append(" | ".join(cells))
            return "\n".join(parts), None
        except Exception as exc:  # noqa: BLE001
            return "", f"failed to extract DOCX '{filename}': {exc}"

    if ext == ".xlsx":
        try:
            import openpyxl  # type: ignore[import-not-found]

            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            sheets: list[str] = []
            try:
                for name in wb.sheetnames:
                    ws = wb[name]
                    rows_out: list[str] = []
                    for row in ws.iter_rows(values_only=True):
                        vals = ["" if v is None else str(v).strip() for v in row]
                        if any(vals):
                            rows_out.append(" | ".join(vals))
                    if rows_out:
                        sheets.append(f"--- Sheet: {name} ---\n" + "\n".join(rows_out))
            finally:
                wb.close()
            return "\n\n".join(sheets), None
        except Exception as exc:  # noqa: BLE001
            return "", f"failed to extract XLSX '{filename}': {exc}"

    if ext == ".pptx":
        try:
            import pptx  # type: ignore[import-not-found]

            pres = pptx.Presentation(io.BytesIO(raw))
            slides: list[str] = []
            for idx, slide in enumerate(pres.slides, start=1):
                slide_lines: list[str] = []
                for shape in slide.shapes:
                    if getattr(shape, "has_text_frame", False) and shape.text_frame is not None:
                        txt = shape.text_frame.text.strip()
                        if txt:
                            slide_lines.append(txt)
                    if getattr(shape, "has_table", False) and shape.table is not None:
                        for row in shape.table.rows:
                            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                            if any(cells):
                                slide_lines.append(" | ".join(cells))
                if slide_lines:
                    slides.append(f"--- Slide {idx} ---\n" + "\n".join(slide_lines))
            return "\n\n".join(slides), None
        except Exception as exc:  # noqa: BLE001
            return "", f"failed to extract PPTX '{filename}': {exc}"

    return "", f"unsupported material file extension '{ext}' for '{filename}'"


def extract_text_from_file(path: str | Path) -> tuple[str, Optional[str]]:
    candidate = Path(path).expanduser()
    if candidate.is_symlink():
        return "", f"refusing to read symbolic link '{path}'"
    if not candidate.is_file():
        return "", f"file not found: {path}"
    try:
        size = candidate.stat().st_size
        if size > MAX_FILE_BYTES:
            return "", f"file '{candidate.name}' exceeds {MAX_FILE_BYTES // (1024 * 1024)} MiB limit"
        raw = candidate.read_bytes()
    except OSError as exc:
        return "", f"failed to read '{path}': {exc}"
    return extract_text_from_bytes(candidate.name, raw)


# --------------------------------------------------------------------------- #
# Quote Verification & Privacy Sanitization
# --------------------------------------------------------------------------- #


def build_allowed_quote_text(session: dict[str, Any]) -> str:
    """Assemble the immutable corpus against which literal quotes are verified."""
    parts: list[str] = []
    for mat in session.get("materials") or []:
        if isinstance(mat, dict):
            orig = mat.get("original_text")
            if isinstance(orig, str) and orig:
                parts.append(orig)
    for msg in session.get("messages") or []:
        if isinstance(msg, dict) and msg.get("role") == "user":
            txt = msg.get("text")
            if isinstance(txt, str) and txt:
                parts.append(txt)
    return "\n\n".join(parts)


def verify_quotes(
    quotes: Any,
    session: dict[str, Any],
) -> tuple[list[dict[str, Any]], bool]:
    """Verify exact substring membership against immutable material / author text."""
    materials = [m for m in (session.get("materials") or []) if isinstance(m, dict)]
    allowed_all = build_allowed_quote_text(session)
    allowed_norm = re.sub(r"\s+", " ", allowed_all)
    entries: list[dict[str, Any]] = []
    if not isinstance(quotes, list):
        return entries, False
    for item in quotes:
        if isinstance(item, str):
            qtext = item.strip()
            hint_mat = None
        elif isinstance(item, dict):
            qtext = _text(item.get("text"))
            hint_mat = _text(item.get("material_id")) or None
        else:
            continue
        if not qtext:
            continue
        matched_material_id: Optional[str] = None
        verified = False
        qnorm = re.sub(r"\s+", " ", qtext)
        for mat in materials:
            orig = str(mat.get("original_text") or "")
            if qtext in orig or (len(qnorm) >= 6 and qnorm in re.sub(r"\s+", " ", orig)):
                verified = True
                matched_material_id = str(mat.get("material_id") or "") or hint_mat
                break
        if not verified and allowed_all:
            if qtext in allowed_all or (len(qnorm) >= 6 and qnorm in allowed_norm):
                verified = True
                matched_material_id = hint_mat
        entries.append({
            "text": qtext[:600],
            "material_id": matched_material_id,
            "verified": verified,
        })
    all_verified = bool(entries) and all(e["verified"] for e in entries)
    return entries, all_verified


def sanitize_public_query(query: str, session: dict[str, Any]) -> str:
    """Strip secrets, emails, local paths, and private user material spans from search queries."""
    cleaned = _text(query)
    if not cleaned:
        return ""
    cleaned = _SECRET_LIKE_RE.sub("", cleaned)
    cleaned = _EMAIL_RE.sub("", cleaned)
    cleaned = _LOCAL_PATH_RE.sub("", cleaned)

    # Strip any verbatim long spans from private/works materials or private user turns.
    private_texts: list[str] = []
    for mat in session.get("materials") or []:
        if not isinstance(mat, dict):
            continue
        if mat.get("origin") != "web" and mat.get("ownership") != "research":
            txt = str(mat.get("original_text") or "").strip()
            if txt:
                private_texts.append(txt)
    for txt in private_texts:
        # Remove exact line matches or long phrases (>= 10 chars) copied from private docs.
        for line in txt.splitlines():
            frag = line.strip()
            if len(frag) >= 10 and frag in cleaned:
                cleaned = cleaned.replace(frag, " ")
        # Also remove sliding-window 16-char phrases if present verbatim.
        if len(cleaned) >= 16:
            words = re.findall(r"[\u4e00-\u9fff]{6,}|[A-Za-z0-9_\-]{4,}(?:\s+[A-Za-z0-9_\-]{3,}){2,}", cleaned)
            for span in words:
                if len(span) >= 10 and span in txt:
                    cleaned = cleaned.replace(span, " ")

    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,;，；\"'")
    return cleaned[:220]


def _is_public_https_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return False
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.endswith(".local"):
        return False
    return True


# --------------------------------------------------------------------------- #
# Online-Licensed Asset Guard & Asset Loading for Revise / Derive
# --------------------------------------------------------------------------- #


def is_online_licensed_entry(entry: dict[str, Any], manifest: Optional[dict[str, Any]] = None) -> bool:
    """Return True if an asset is online-licensed / DRM-gated (excluded from revise/derive)."""
    if not isinstance(entry, dict):
        return False
    if entry.get("online_licensed") or entry.get("remote_licensed"):
        return True
    source = _text(entry.get("source")).lower()
    if source in ("online-licensed", "licensed-online", "remote-license", "remote-licensed"):
        return True
    prot = entry.get("protection") if isinstance(entry.get("protection"), dict) else {}
    prot_kind = _text(prot.get("kind")).lower()
    if prot_kind in ("online", "online_license", "remote", "remote_license", "license", "drm"):
        return True
    for obj in (entry, manifest or {}):
        if not isinstance(obj, dict):
            continue
        access = obj.get("access")
        if isinstance(access, dict):
            mode = _text(access.get("mode") or access.get("kind") or access.get("type")).lower()
            if any(tok in mode for tok in ("online", "remote", "license_server", "entitlement", "drm")):
                return True
            if access.get("online_required") or access.get("license_server"):
                return True
    return False


def _bump_patch_version(base_version: str, existing_versions: set[str]) -> str:
    normalized, _ = _authoring.normalize_version(base_version or "1.0.0")
    major, minor, patch = (int(part) for part in normalized.split("."))
    patch += 1
    candidate = f"{major}.{minor}.{patch}"
    while candidate in existing_versions:
        patch += 1
        candidate = f"{major}.{minor}.{patch}"
    return candidate


def _extract_method_for_studio(raw_method: Any) -> Any:
    if not isinstance(raw_method, dict):
        return "other"
    term = _text((raw_method.get("method") or {}).get("term")) or "other"
    if term == "other":
        return "other"
    roles: dict[str, str] = {}
    for comp in raw_method.get("components") or []:
        if not isinstance(comp, dict):
            continue
        role = _text(comp.get("role"))
        stmt = _text(comp.get("statement"))
        if role and stmt:
            roles[role] = stmt
    if term == "feeling" and not roles:
        return "feeling"
    if roles:
        return {"term": term, "roles": roles}
    return "other"


def _studio_judgments_from_authored_payload(
    payload: dict[str, Any],
    *,
    default_adoption: str = "personal",
) -> list[dict[str, Any]]:
    """Map native Container 0.6.0 ``payload.judgments[]`` into Studio judgment cards."""
    reasons_by_jid: dict[str, list[str]] = {}
    for r in payload.get("reasons") or []:
        if isinstance(r, dict):
            jref = _text(r.get("judgment_ref"))
            stmt = _text(r.get("statement"))
            if jref and stmt:
                reasons_by_jid.setdefault(jref, []).append(stmt)

    cond_by_id: dict[str, str] = {}
    for c in payload.get("conditions") or []:
        if isinstance(c, dict) and _text(c.get("id")):
            expr = c.get("expression") or {}
            stmt = _text(expr.get("statement")) if isinstance(expr, dict) else ""
            if stmt:
                cond_by_id[_text(c.get("id"))] = stmt

    source_uses_by_jid: dict[str, list[str]] = {}
    for su in payload.get("source_uses") or []:
        if isinstance(su, dict) and su.get("target_kind") == "judgment":
            tref = _text(su.get("target_ref"))
            sref = _text(su.get("source_ref"))
            if tref and sref:
                source_uses_by_jid.setdefault(tref, []).append(sref)

    out: list[dict[str, Any]] = []
    for raw_j in payload.get("judgments") or []:
        if not isinstance(raw_j, dict):
            continue
        jid = _text(raw_j.get("id"))
        if not jid:
            continue
        focus = _text(raw_j.get("focus")) or jid
        form = _text(raw_j.get("form")) or "conclusion"
        if form not in ("conclusion", "rule"):
            form = "conclusion"
        core = raw_j.get("core_expression") or {}
        rule = raw_j.get("formation_rule") or {}
        res_val = (raw_j.get("result") or {}).get("value") or {}
        statement = (
            _text(core.get("statement"))
            or _text(rule.get("statement"))
            or (_text(res_val.get("value")) if isinstance(res_val, dict) and res_val.get("kind") == "text" else "")
        )
        applies_when = _text((raw_j.get("scope") or {}).get("statement"))
        answer_kind = _text(raw_j.get("answer_kind")) or ("guidance" if form == "rule" else "preference")
        if answer_kind not in DRAFT_ANSWER_KINDS:
            answer_kind = "other"

        boundaries_text = ""
        raw_b = raw_j.get("boundaries")
        if isinstance(raw_b, dict) and raw_b.get("state") == "provided":
            b_stmts = [_text(item.get("statement")) for item in (raw_b.get("value") or []) if isinstance(item, dict) and _text(item.get("statement"))]
            boundaries_text = "; ".join(b_stmts)

        exceptions_list: list[dict[str, Any]] = []
        raw_e = raw_j.get("exceptions")
        if isinstance(raw_e, dict) and raw_e.get("state") == "provided":
            for exc_item in raw_e.get("value") or []:
                if not isinstance(exc_item, dict):
                    continue
                when_obj = exc_item.get("when") or {}
                when_stmt = cond_by_id.get(_text(when_obj.get("id")), "") or _text(exc_item.get("statement"))
                effect = exc_item.get("effect") or {}
                if effect.get("kind") == "replace_limit":
                    repl = _text((effect.get("replacement") or {}).get("statement"))
                    exceptions_list.append({
                        "when": when_stmt or _text(exc_item.get("statement")),
                        "statement": _text(exc_item.get("statement")),
                        "then": "replace_boundary",
                        "replace_boundary": repl or _text(exc_item.get("statement")),
                    })
                else:
                    exceptions_list.append({
                        "when": when_stmt or _text(exc_item.get("statement")),
                        "statement": _text(exc_item.get("statement")),
                        "then": "waive",
                    })

        misuse_list: list[str] = []
        raw_m = raw_j.get("misuse")
        if isinstance(raw_m, dict) and raw_m.get("state") == "provided":
            for m_item in raw_m.get("value") or []:
                if isinstance(m_item, dict) and _text(m_item.get("statement")):
                    misuse_list.append(_text(m_item.get("statement")))
                elif isinstance(m_item, str) and m_item.strip():
                    misuse_list.append(m_item.strip())

        quotes_from_ext = _extract_quotes_from_extensions(raw_j.get("extensions"))
        out.append({
            "id": jid,
            "focus": focus,
            "statement": statement,
            "form": form,
            "answer_kind": answer_kind,
            "method": _extract_method_for_studio(raw_j.get("method")),
            "reasons": list(reasons_by_jid.get(jid, [])),
            "applies_when": applies_when,
            "boundaries": boundaries_text,
            "exceptions": exceptions_list,
            "misuse": misuse_list,
            "source_refs": list(dict.fromkeys(source_uses_by_jid.get(jid, []))),
            "quotes": quotes_from_ext,
            "quote_verified": bool(quotes_from_ext),
            "adoption": default_adoption,
            "origin": "source_asset",
            "untouched_from_source": True,
        })
    return out


def _open_library_asset_for_studio(
    library: KdnaLibrary,
    asset_id: str,
    version: Optional[str] = None,
    *,
    passphrase: Optional[str] = None,
) -> dict[str, Any]:
    """Open an installed library asset (public or locally password-protected) via ``source-open``."""
    entries = [
        row for row in library.assets(include_disabled=True, include_hidden=True)
        if isinstance(row, dict) and row.get("asset_id") == asset_id
    ]
    if not entries:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_SOURCE_ASSET_NOT_FOUND",
            "error": f"asset '{asset_id}' was not found in the library",
        }
    all_versions = {_text(row.get("version")) for row in entries if _text(row.get("version"))}
    if version:
        found = library.entry(asset_id, version)
        if not found.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_STUDIO_SOURCE_ASSET_NOT_FOUND",
                "error": f"asset '{asset_id}@{version}' was not found in the library",
            }
        entry = found["entry"]
    else:
        def _ver_key(item: dict[str, Any]) -> tuple[int, int, int]:
            try:
                norm, _ = _authoring.normalize_version(_text(item.get("version")))
                return tuple(int(p) for p in norm.split("."))  # type: ignore[return-value]
            except Exception:  # noqa: BLE001
                return (0, 0, 0)
        entry = sorted(entries, key=_ver_key, reverse=True)[0]

    rel_file = _text(entry.get("file"))
    if not rel_file:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_SOURCE_FILE_MISSING",
            "error": "library entry has no file path",
        }
    asset_path = (library.root.resolve() / rel_file).resolve()
    if not asset_path.is_relative_to(library.root.resolve()) or not asset_path.is_file():
        return {
            "ok": False,
            "code": "KDNA_STUDIO_SOURCE_FILE_MISSING",
            "error": f"installed file for '{asset_id}' is missing",
        }

    outer_manifest = _native_manifest(asset_path)
    if is_online_licensed_entry(entry, outer_manifest):
        return {
            "ok": False,
            "code": "KDNA_STUDIO_ONLINE_LICENSED_FORBIDDEN",
            "error": "online-licensed assets cannot be revised or derived in Creation Studio",
        }

    is_protected = bool(
        entry.get("protected")
        or entry.get("requires_decryption")
        or (outer_manifest.get("payload") or {}).get("encrypted")
    )
    base_version = _text(entry.get("version"))
    next_version = _bump_patch_version(base_version, all_versions)

    if is_protected:
        if not passphrase:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_PASSPHRASE_REQUIRED",
                "error": "locally password-protected asset requires source_passphrase to unlock for revision/derivation",
            }
        with tempfile.TemporaryDirectory(prefix="kdna-studio-unlock-") as tmpdir:
            os.chmod(tmpdir, 0o700)
            plain_path = Path(tmpdir) / "unlocked.kdna"
            unprot = _native.unprotect(str(asset_path), str(plain_path), passphrase=passphrase)
            if not unprot.get("ok") or not plain_path.is_file():
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_UNLOCK_FAILED",
                    "error": "could not unlock protected asset with the supplied passphrase",
                    "detail": {"unprotect": unprot},
                }
            plain_a = _sha256_bytes(plain_path.read_bytes())
            opened = _native.source_open(str(plain_path), plain_a)
            if not opened.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_SOURCE_OPEN_FAILED",
                    "error": "source-open failed on unlocked asset",
                    "detail": {"source_open": opened},
                }
            edits = (opened.get("result") or {}).get("edits") or {}
    else:
        expected_a = _text(entry.get("asset_sha256") or entry.get("sha256")) or _sha256_bytes(asset_path.read_bytes())
        if not expected_a.startswith("sha256:"):
            expected_a = f"sha256:{expected_a}"
        opened = _native.source_open(str(asset_path), expected_a)
        if not opened.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_STUDIO_SOURCE_OPEN_FAILED",
                "error": "source-open failed on base asset",
                "detail": {"source_open": opened},
            }
        edits = (opened.get("result") or {}).get("edits") or {}

    return {
        "ok": True,
        "entry": entry,
        "asset_path": asset_path,
        "protected": is_protected,
        "asset_id": _text(entry.get("asset_id")) or asset_id,
        "version": base_version,
        "next_version": next_version,
        "sha256": _text(entry.get("asset_sha256") or entry.get("sha256")) or _sha256_bytes(asset_path.read_bytes()),
        "edits": edits,
    }


# --------------------------------------------------------------------------- #
# SQLite-Persisted Creation Sessions Store
# --------------------------------------------------------------------------- #


class CreationStudioStore:
    """SQLite-persisted store for Creation & Revision Studio sessions."""

    def __init__(self, state_dir: Optional[str | Path] = None) -> None:
        root = Path(state_dir).expanduser() if state_dir is not None else default_state_dir()
        root.mkdir(parents=True, exist_ok=True)
        self.state_dir = root
        self.db_path = root / STUDIO_DB_FILENAME
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            if os.name != "nt" and self.db_path.exists():
                os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS studio_sessions (
                    draft_id TEXT PRIMARY KEY,
                    starting_path TEXT NOT NULL,
                    epistemic_mode TEXT NOT NULL,
                    title TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_studio_sessions_updated ON studio_sessions(updated_at DESC)"
            )
            self._conn.commit()
        try:
            if os.name != "nt" and self.db_path.exists():
                os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    def save_session(self, session: dict[str, Any]) -> dict[str, Any]:
        stored = copy.deepcopy(session)
        stored["probe_coverage"] = compute_probe_coverage(stored)
        stored["updated_at"] = _utc_now()
        payload = json.dumps(stored, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO studio_sessions (
                    draft_id, starting_path, epistemic_mode, title, domain, updated_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(draft_id) DO UPDATE SET
                    starting_path = excluded.starting_path,
                    epistemic_mode = excluded.epistemic_mode,
                    title = excluded.title,
                    domain = excluded.domain,
                    updated_at = excluded.updated_at,
                    payload_json = excluded.payload_json
                """,
                (
                    str(stored["draft_id"]),
                    str(stored.get("starting_path") or "interview"),
                    str(stored.get("epistemic_mode") or "interview"),
                    str(stored.get("title") or ""),
                    str(stored.get("domain") or ""),
                    str(stored["updated_at"]),
                    payload,
                ),
            )
            self._conn.commit()
        return stored

    def get_session(self, draft_id: str) -> Optional[dict[str, Any]]:
        did = _text(draft_id)
        if not did:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM studio_sessions WHERE draft_id = ?",
                (did,),
            ).fetchone()
        if row is None:
            return None
        try:
            loaded = json.loads(row["payload_json"])
            if not isinstance(loaded, dict):
                return None
            if "probe_coverage" not in loaded:
                loaded["probe_coverage"] = compute_probe_coverage(loaded)
            return loaded
        except (ValueError, TypeError):
            return None

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM studio_sessions ORDER BY updated_at DESC"
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                sess = json.loads(row["payload_json"])
            except (ValueError, TypeError):
                continue
            if not isinstance(sess, dict):
                continue
            judgments = sess.get("judgments") if isinstance(sess.get("judgments"), list) else []
            adopted = [j for j in judgments if isinstance(j, dict) and j.get("adoption") in ("personal", "research")]
            materials = sess.get("materials") if isinstance(sess.get("materials"), list) else []
            messages = sess.get("messages") if isinstance(sess.get("messages"), list) else []
            voice_msgs = [
                m for m in messages
                if isinstance(m, dict)
                and m.get("role") == "user"
                and (m.get("kind") == "voice" or bool(_text(m.get("audio_id"))) or bool(_text(m.get("raw_text"))))
            ]
            summary_copy = copy.deepcopy(sess)
            summary_copy["judgment_count"] = len(judgments)
            summary_copy["adopted_count"] = len(adopted)
            summary_copy["material_count"] = len(materials)
            summary_copy["voice_message_count"] = len(voice_msgs)
            summary_copy["has_voice_messages"] = len(voice_msgs) > 0
            out.append(summary_copy)
        return out

    def audio_dir(self, draft_id: str) -> Path:
        did = _text(draft_id)
        if not _SAFE_ID_RE.match(did):
            raise ValueError("invalid draft_id for local audio storage")
        root = (self.state_dir / STUDIO_AUDIO_DIRNAME).resolve()
        target = (root / did).resolve()
        if not target.is_relative_to(root):
            raise ValueError("audio directory escapes local state root")
        return target

    def save_audio(
        self,
        draft_id: str,
        raw_bytes: bytes,
        *,
        ext: str = "m4a",
        duration_ms: int = 0,
        private_forging: bool = False,
    ) -> dict[str, Any]:
        """Persist a local-only offline audio clip, or keep strictly in RAM when private forging is active."""
        clean_ext = _text(ext).lower().lstrip(".") or "m4a"
        if clean_ext not in SUPPORTED_AUDIO_MIMES:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_AUDIO_FORMAT_UNSUPPORTED",
                "error": f"unsupported audio format '.{clean_ext}'",
            }
        if not raw_bytes:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_AUDIO_EMPTY",
                "error": "audio payload is empty",
            }
        if len(raw_bytes) > MAX_AUDIO_BYTES:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_AUDIO_TOO_LARGE",
                "error": f"audio clip exceeds {MAX_AUDIO_BYTES // (1024 * 1024)} MiB local cap",
            }
        session = self.get_session(draft_id)
        if session is None:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_SESSION_NOT_FOUND",
                "error": f"session '{draft_id}' not found",
            }
        audio_id = f"aud-{uuid.uuid4().hex[:12]}.{clean_ext}"
        mime = SUPPORTED_AUDIO_MIMES[clean_ext]
        if not should_allow_disk_staging(session, private_forging=private_forging):
            if session.get("private_forging") is not True:
                session["private_forging"] = True
                self.save_session(session)
            _store_ephemeral_audio(self, draft_id, audio_id, raw_bytes, mime)
            return {
                "ok": True,
                "audio_id": audio_id,
                "mime": mime,
                "byte_size": len(raw_bytes),
                "sha256": _sha256_bytes(raw_bytes),
                "duration_ms": max(0, int(duration_ms or 0)),
                "audio_url": f"/v1/kdna/studio/sessions/{draft_id}/audio/{audio_id}",
                "disk_staging_disabled": True,
            }
        directory = self.audio_dir(draft_id)
        directory.mkdir(parents=True, exist_ok=True)
        try:
            if os.name != "nt":
                os.chmod(directory, 0o700)
        except OSError:
            pass
        path = (directory / audio_id).resolve()
        if not path.is_relative_to(directory):
            return {"ok": False, "code": "KDNA_STUDIO_AUDIO_INVALID_ID", "error": "invalid audio id"}
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw_bytes)
        return {
            "ok": True,
            "audio_id": audio_id,
            "mime": mime,
            "byte_size": len(raw_bytes),
            "sha256": _sha256_bytes(raw_bytes),
            "duration_ms": max(0, int(duration_ms or 0)),
            "audio_url": f"/v1/kdna/studio/sessions/{draft_id}/audio/{audio_id}",
            "disk_staging_disabled": False,
        }

    def read_ephemeral_audio(self, draft_id: str, audio_id: str) -> Optional[tuple[bytes, str]]:
        """Return RAM-only audio clip bytes & MIME for private/locked sessions."""
        did = _text(draft_id)
        aid = _text(audio_id)
        if not _SAFE_ID_RE.match(did) or not _SAFE_ID_RE.match(aid):
            return None
        return _get_ephemeral_audio(self, did, aid)

    def resolve_audio_path(self, draft_id: str, audio_id: str) -> Optional[tuple[Path, str]]:
        did = _text(draft_id)
        aid = _text(audio_id)
        if not _SAFE_ID_RE.match(did) or not _SAFE_ID_RE.match(aid):
            return None
        ext = Path(aid).suffix.lower().lstrip(".")
        if ext not in SUPPORTED_AUDIO_MIMES:
            return None
        try:
            directory = self.audio_dir(did)
        except ValueError:
            return None
        path = (directory / aid).resolve()
        if path.is_relative_to(directory) and path.is_file():
            return path, SUPPORTED_AUDIO_MIMES[ext]
        # Fallback to persistent Master Vault audio archive for published/iterated sessions
        sess = self.get_session(did)
        vault_uid = _text((sess or {}).get("vault_uid"))
        if vault_uid:
            vault_hit = MasterVaultManager().resolve_audio_path(vault_uid, aid)
            if vault_hit is not None:
                return vault_hit
        return None

    def delete_session(self, draft_id: str) -> bool:
        did = _text(draft_id)
        if not did:
            return False
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM studio_sessions WHERE draft_id = ?",
                (did,),
            )
            self._conn.commit()
            deleted = cur.rowcount > 0
        if deleted:
            _clear_ephemeral_claims(self, did)
            _clear_ephemeral_audio(self, did)
            try:
                adir = self.audio_dir(did)
                if adir.is_dir():
                    shutil.rmtree(adir, ignore_errors=True)
            except ValueError:
                pass
        return deleted


# --------------------------------------------------------------------------- #
# Session Lifecycle & Material Ingestion Helpers
# --------------------------------------------------------------------------- #


def _new_message(
    role: str,
    text: str,
    *,
    kind: str = "message",
    card: Optional[dict[str, Any]] = None,
    tool_events: Optional[list[dict[str, Any]]] = None,
    raw_text: Optional[str] = None,
    polished_text: Optional[str] = None,
    polish_guard: Optional[dict[str, Any]] = None,
    audio_id: Optional[str] = None,
    audio_url: Optional[str] = None,
    audio_duration_ms: Optional[int] = None,
    restored_raw: bool = False,
    private: bool = False,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "id": f"msg-{uuid.uuid4().hex[:10]}",
        "role": role,
        "text": text,
        "kind": kind,
        "created_at": _utc_now(),
    }
    if card is not None:
        msg["card"] = card
    if tool_events:
        msg["tool_events"] = tool_events
    if raw_text is not None:
        msg["raw_text"] = raw_text
    if polished_text is not None:
        msg["polished_text"] = polished_text
    if polish_guard is not None:
        msg["polish_guard"] = polish_guard
    if audio_id:
        msg["audio_id"] = audio_id
    if audio_url:
        msg["audio_url"] = audio_url
    if audio_duration_ms is not None:
        msg["audio_duration_ms"] = max(0, int(audio_duration_ms))
    if restored_raw:
        msg["restored_raw"] = True
    if private:
        msg["private"] = True
    return msg


def restore_message_raw_text(
    store: CreationStudioStore,
    draft_id: str,
    message_id: str,
    *,
    restore: bool = True,
) -> dict[str, Any]:
    """Toggle/restore the immutable raw ASR transcript on a voice message."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    mid = _text(message_id)
    target = next((m for m in (session.get("messages") or []) if isinstance(m, dict) and m.get("id") == mid), None)
    if target is None:
        return {"ok": False, "code": "KDNA_STUDIO_MESSAGE_NOT_FOUND", "error": f"message '{mid}' not found"}
    raw = _text(target.get("raw_text"))
    if not raw:
        return {"ok": False, "code": "KDNA_STUDIO_RAW_TEXT_MISSING", "error": "message has no raw ASR transcript"}
    if restore:
        target["text"] = raw
        target["restored_raw"] = True
    else:
        polished = _text(target.get("polished_text"))
        target["text"] = polished or raw
        target["restored_raw"] = False
    saved = store.save_session(session)
    return {"ok": True, "message": target, "session": saved}


def _append_material_to_session(
    session: dict[str, Any],
    *,
    title: str,
    original_text: str,
    origin: str,
    ownership: Optional[str] = None,
    uri: Optional[str] = None,
    filename: Optional[str] = None,
    fetched_at: Optional[str] = None,
    authority_rank: Optional[int] = None,
    local_path: Optional[str] = None,
) -> dict[str, Any]:
    """Attach a lossless material + provenance source entry onto ``session`` with Authority Rank 1..4."""
    resolved_origin = origin if origin in MATERIAL_ORIGINS else "paste"
    resolved_ownership = (
        ownership
        if ownership in ("works", "research")
        else ("research" if resolved_origin == "web" or session.get("epistemic_mode") == "research" else "works")
    )
    digest = _sha256_text(original_text)
    chunks = _chunk_text(original_text)
    mat_id = f"mat-{uuid.uuid4().hex[:10]}"
    now = _utc_now()
    clean_title = _text(title) or filename or uri or f"Material {len(session.get('materials') or []) + 1}"
    lang = _normalize_language(session.get("language"))

    material: dict[str, Any] = {
        "material_id": mat_id,
        "source_id": f"src:{mat_id}",
        "title": clean_title[:200],
        "origin": resolved_origin,
        "ownership": resolved_ownership,
        "sha256": digest,
        "char_count": len(original_text),
        "chunk_count": len(chunks),
        "original_text": original_text,
        "chunks": chunks,
        "added_at": now,
    }
    if uri:
        material["uri"] = uri
    if filename:
        material["filename"] = filename
    if fetched_at:
        material["fetched_at"] = fetched_at
    if local_path:
        material["local_path"] = local_path
    material = enrich_material_unit(material, lang=lang, explicit_rank=authority_rank)

    session.setdefault("materials", []).append(material)

    # Maintain explicit creator vs sources separation.
    src_id = f"src:{mat_id}"
    id_parts = [clean_title]
    if uri:
        id_parts.append(uri)
    elif filename:
        id_parts.append(filename)
    if fetched_at:
        id_parts.append(f"fetched {fetched_at}")
    id_parts.append(f"ownership={resolved_ownership}")
    id_parts.append(f"rank={material['authority_rank']}")
    id_parts.append(digest)

    source_entry: dict[str, Any] = {
        "id": src_id,
        "title": clean_title[:200],
        "identity": " | ".join(id_parts),
        "sha256": digest,
        "origin": resolved_origin,
        "ownership": resolved_ownership,
        "material_id": mat_id,
        "unit_id": material["unit_id"],
        "authority_rank": material["authority_rank"],
    }
    if uri:
        source_entry["uri"] = uri
    if fetched_at:
        source_entry["fetched_at"] = fetched_at
    session.setdefault("sources", []).append(source_entry)

    # If user explicitly chose research ownership on materials path, reflect cleanly.
    if session.get("starting_path") == "materials" and resolved_ownership == "research":
        session["epistemic_mode"] = "research"
    return material


def create_studio_session(
    store: CreationStudioStore,
    *,
    starting_path: str = "interview",
    epistemic_mode: Optional[str] = None,
    title: Optional[str] = None,
    summary: Optional[str] = None,
    domain: Optional[str] = None,
    language: str = "zh",
    creator: Any = None,
    opening_text: Optional[str] = None,
    source_asset_id: Optional[str] = None,
    source_asset_version: Optional[str] = None,
    revision_mode: str = "revise",
    source_passphrase: Optional[str] = None,
    note_items: Optional[list[dict[str, Any]]] = None,
    session_ids: Optional[list[str]] = None,
    conversation_loader: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
    library: Optional[KdnaLibrary] = None,
    private_forging: bool = False,
) -> dict[str, Any]:
    """Create and persist a new Creation & Revision Studio session."""
    path = _text(starting_path) or "interview"
    if path not in STARTING_PATHS:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_INVALID_PATH",
            "error": f"starting_path must be one of {STARTING_PATHS}",
        }
    if epistemic_mode is not None and epistemic_mode not in EPISTEMIC_MODES:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_INVALID_MODE",
            "error": f"epistemic_mode must be one of {EPISTEMIC_MODES}",
        }

    lang = _normalize_language(language)
    mode = _default_epistemic_mode(path, epistemic_mode)
    draft_id = f"studio-{uuid.uuid4().hex[:12]}"
    now = _utc_now()

    session: dict[str, Any] = {
        "draft_id": draft_id,
        "starting_path": path,
        "epistemic_mode": mode,
        "title": _text(title),
        "summary": _text(summary),
        "domain": _text(domain),
        "language": lang,
        "keywords": [],
        "worldview": [],
        "value_order": [],
        "creator": _normalize_creator(creator, lang),
        "sources": [],
        "materials": [],
        "research_authorized": False,
        "research_plan": (
            {
                "approved": False,
                "scope_summary": "",
                "urls": [],
                "queries": [],
                "k05_notice": K05_NOTICE_ZH if lang == "zh" else K05_NOTICE_EN,
            }
            if path == "research"
            else None
        ),
        "source_asset": None,
        "tier": 1,
        "highest_question": "",
        "asset_boundaries": "",
        "relationships": [],
        "reading_sections": [],
        "stage": "interview",
        "stage_a_blueprint": None,
        "stage_b_triage": None,
        "vault_uid": None,
        "messages": [],
        "pending_question_card": None,
        "judgments": [],
        "published_asset": None,
        "created_at": now,
        "updated_at": now,
    }
    if private_forging or _text(source_passphrase) or is_privacy_namespace(source_asset_id):
        session["private_forging"] = True

    # Pathway 6: revise_or_derive — attach existing library asset (revise first, or derive).
    if path == "revise_or_derive" or _text(source_asset_id):
        lib = library or KdnaLibrary()
        resolved_source_id = _text(source_asset_id)
        resolved_source_ver = _text(source_asset_version) or None
        # Prioritize matching existing unlocked work in the same domain if source_asset_id not passed.
        if not resolved_source_id and session["domain"]:
            candidates = [
                row for row in lib.assets(include_disabled=True, include_hidden=False)
                if isinstance(row, dict)
                and not is_online_licensed_entry(row)
                and (
                    _text(row.get("domain")).lower() == session["domain"].lower()
                    or session["domain"].lower() in _text(row.get("title")).lower()
                )
            ]
            if candidates:
                resolved_source_id = _text(candidates[0].get("asset_id"))
                resolved_source_ver = _text(candidates[0].get("version")) or None

        if resolved_source_id:
            opened = _open_library_asset_for_studio(
                lib,
                resolved_source_id,
                resolved_source_ver,
                passphrase=source_passphrase,
            )
            if not opened.get("ok"):
                return opened
            rev_mode = "derive" if _text(revision_mode) == "derive" else "revise"
            edits = opened["edits"]
            manifest = edits.get("manifest") or {}
            payload = edits.get("payload") or {}
            src_title = _text(manifest.get("title")) or _text(opened["entry"].get("title")) or resolved_source_id
            src_summary = _text(manifest.get("summary"))
            src_keywords = [str(k).strip() for k in (manifest.get("keywords") or []) if str(k).strip()]
            # Preserve existing worldview / value_order from shared_declarations if any.
            for sd in payload.get("shared_declarations") or []:
                if not isinstance(sd, dict):
                    continue
                if sd.get("kind") == "worldview" and isinstance(sd.get("value"), list):
                    session["worldview"] = [str(x).strip() for x in sd["value"] if str(x).strip()]
                elif sd.get("kind") == "value_order" and isinstance(sd.get("value"), list):
                    session["value_order"] = [str(x).strip() for x in sd["value"] if str(x).strip()]
            # Preserve highest_question, asset_boundaries, relationships & reading_sections from payload.
            hq_block = payload.get("highest_question")
            if isinstance(hq_block, dict) and hq_block.get("state") == "provided" and _text(hq_block.get("value")):
                session["highest_question"] = _text(hq_block["value"])
            ab_block = payload.get("boundaries")
            if isinstance(ab_block, dict) and ab_block.get("state") == "provided" and isinstance(ab_block.get("value"), list):
                ab_stmts = [_text(b.get("statement")) for b in ab_block["value"] if isinstance(b, dict) and _text(b.get("statement"))]
                if ab_stmts:
                    session["asset_boundaries"] = ("；" if lang == "zh" else "; ").join(ab_stmts)
            # Extract reading sections from kdna.reading-sections/1 extension if present.
            loaded_sections: list[dict[str, Any]] = []
            for ext in payload.get("extensions") or []:
                if not isinstance(ext, dict) or ext.get("definition") != "kdna.reading-sections/1":
                    continue
                fields = ((ext.get("value") or {}).get("fields") or []) if isinstance(ext.get("value"), dict) else []
                for fld in fields:
                    if isinstance(fld, dict) and fld.get("name") == "sections":
                        for item in ((fld.get("value") or {}).get("items") or []):
                            if not isinstance(item, dict):
                                continue
                            fmap = {
                                f.get("name"): f.get("value")
                                for f in (item.get("fields") or [])
                                if isinstance(f, dict)
                            }
                            s_title = _text((fmap.get("title") or {}).get("value") if isinstance(fmap.get("title"), dict) else "")
                            s_id = _text((fmap.get("id") or {}).get("value") if isinstance(fmap.get("id"), dict) else "")
                            s_jids = [
                                _text(j_it.get("value"))
                                for j_it in ((fmap.get("judgment_ids") or {}).get("items") or [])
                                if isinstance(j_it, dict) and _text(j_it.get("value"))
                            ]
                            if s_title and s_jids:
                                loaded_sections.append({"id": s_id or f"section:{len(loaded_sections) + 1}", "title": s_title, "judgments": s_jids})
            # Map base sources so existing source_refs stay valid.
            for src in payload.get("sources") or []:
                if isinstance(src, dict) and _text(src.get("id")):
                    session["sources"].append({
                        "id": _text(src.get("id")),
                        "title": _text(src.get("title") or src.get("name")) or _text(src.get("id")),
                        "identity": _text(src.get("identity")) or _text(src.get("id")),
                        **({"uri": _text(src.get("uri"))} if _text(src.get("uri")) else {}),
                        "origin": "asset",
                        "ownership": "works",
                    })
            loaded_judgments = _studio_judgments_from_authored_payload(
                payload,
                default_adoption="personal" if rev_mode == "revise" else "pending",
            )
            # Attach per-judgment examples from payload.examples if present.
            ex_by_jid: dict[str, dict[str, str]] = {}
            for ex in payload.get("examples") or []:
                if not isinstance(ex, dict):
                    continue
                target_jids = [
                    _text(ref)
                    for ref in (ex.get("judgment_refs") or [])
                    if _text(ref)
                ]
                norm_ex = normalize_example_obj(ex)
                if norm_ex:
                    for tjid in target_jids:
                        ex_by_jid.setdefault(tjid, norm_ex)
            for lj in loaded_judgments:
                if lj["id"] in ex_by_jid:
                    lj["example"] = ex_by_jid[lj["id"]]
            if rev_mode == "derive":
                for j in loaded_judgments:
                    j["untouched_from_source"] = False
            session["judgments"] = loaded_judgments
            loaded_jid_list = [j["id"] for j in loaded_judgments]
            loaded_jid_set = set(loaded_jid_list)
            loaded_rels = normalize_relationships(payload.get("relationships"), loaded_jid_set, tier=2)
            if loaded_rels or loaded_sections or len(loaded_judgments) >= 6:
                session["tier"] = 3 if len(loaded_judgments) >= 16 else 2
                session["relationships"] = loaded_rels
                session["reading_sections"] = normalize_reading_sections(
                    loaded_sections, loaded_jid_list, tier=session["tier"], lang=lang
                )
            else:
                session["tier"] = 1
            session["title"] = session["title"] or (
                src_title if rev_mode == "revise" else (f"{src_title}（派生版）" if lang == "zh" else f"{src_title} (Derived)")
            )
            session["summary"] = session["summary"] or src_summary
            session["keywords"] = src_keywords
            session["source_asset"] = {
                "asset_id": opened["asset_id"],
                "version": opened["version"],
                "title": src_title,
                "sha256": opened["sha256"],
                "mode": rev_mode,
                "next_version": opened["next_version"] if rev_mode == "revise" else "1.0.0",
                "protected": bool(opened["protected"]),
                "original_judgment_ids": [j["id"] for j in loaded_judgments],
            }
            if opened["protected"] or _text(source_passphrase):
                session["private_forging"] = True
            # Inherit persistent Master Vault (audio/*.m4a, sources/*, staging/raw_claims.jsonl) on unprotected revise!
            if rev_mode == "revise" and should_allow_disk_staging(session, source_passphrase=source_passphrase):
                vault_mgr = MasterVaultManager()
                vproj = vault_mgr.find_by_asset_id(opened["asset_id"])
                if vproj:
                    vuid = _text(vproj.get("asset_uid"))
                    session["vault_uid"] = vuid
                    if vproj.get("tier") in (1, 2, 3):
                        session["tier"] = int(vproj["tier"])
                    # Restore archived sources into session materials (without touching originals on disk)
                    existing_digests = {_text(m.get("sha256")) for m in session["materials"]}
                    for am in vault_mgr.load_archived_materials(vuid):
                        if _text(am.get("sha256")) and _text(am.get("sha256")) in existing_digests:
                            continue
                        if _text(am.get("original_text")):
                            _append_material_to_session(
                                session,
                                title=_text(am.get("title")) or _text(am.get("unit_id")),
                                original_text=str(am["original_text"]),
                                origin=_text(am.get("origin")) or "paste",
                                ownership=_text(am.get("ownership")) or "works",
                                uri=_text(am.get("uri")) or None,
                                authority_rank=int(am.get("authority_rank") or 3),
                                local_path=_text(am.get("original_path")) or None,
                            )
                            existing_digests.add(_text(am.get("sha256")))
                    # Restore archived offline audio clips into this iteration draft so bubbles play cleanly
                    vault_mgr.restore_audio_to_dir(vuid, store.audio_dir(draft_id))
                    for vh in vproj.get("voice_history") or []:
                        if isinstance(vh, dict) and _text(vh.get("audio_id")) and _text(vh.get("text")):
                            aid_clip = _text(vh["audio_id"])
                            session["messages"].append(
                                _new_message(
                                    "user",
                                    _text(vh["text"]),
                                    kind="voice",
                                    raw_text=_text(vh.get("raw_text")) or _text(vh["text"]),
                                    audio_id=aid_clip,
                                    audio_url=f"/v1/kdna/studio/sessions/{draft_id}/audio/{aid_clip}",
                                    audio_duration_ms=vh.get("audio_duration_ms"),
                                )
                            )
            if rev_mode == "revise":
                hint = (
                    f"已载入《{src_title}》v{opened['version']}（共 {len(loaded_judgments)} 条判断）。"
                    f"将按同作修订发布为 v{opened['next_version']}，未修改的判断保持字节一致。"
                    if lang == "zh"
                    else f"Loaded '{src_title}' v{opened['version']} ({len(loaded_judgments)} judgments) "
                    f"for same-work revision to v{opened['next_version']}; untouched judgments remain byte-identical."
                )
            else:
                hint = (
                    f"已基于《{src_title}》v{opened['version']} 创建派生草稿（记录 derived_from 血缘）。"
                    if lang == "zh"
                    else f"Created derivation draft from '{src_title}' v{opened['version']} (records derived_from lineage)."
                )
            session["messages"].append(_new_message("system", hint, kind="notice"))

    # Optional seed from organized Notes buckets (`note_items`).
    if isinstance(note_items, list) and note_items:
        ownership = "research" if session["epistemic_mode"] == "research" else "works"
        for idx, item in enumerate(note_items, start=1):
            if not isinstance(item, dict):
                continue
            orig = _text(item.get("original_text") or item.get("originalText") or item.get("text"))
            edited = _text(item.get("text"))
            combined = orig if not edited or edited == orig else f"{edited}\n\n[原始记录]\n{orig}"
            if not combined:
                continue
            note_title = _text(item.get("title") or item.get("domainName") or item.get("domain_name")) or f"记录 {idx}"
            _append_material_to_session(
                session,
                title=note_title,
                original_text=combined,
                origin="record",
                ownership=ownership,
            )

    # Pathway 5: work_records — ingest completed Work conversations/deliverables.
    if isinstance(session_ids, list) and session_ids and callable(conversation_loader):
        for sid in session_ids:
            clean_sid = _text(sid)
            if not clean_sid:
                continue
            rec = conversation_loader(clean_sid)
            if not isinstance(rec, dict):
                continue
            rec_title = _text(rec.get("title")) or f"Work session {clean_sid}"
            rec_text = _text(rec.get("transcript"))
            if rec_text:
                _append_material_to_session(
                    session,
                    title=rec_title,
                    original_text=rec_text,
                    origin="work_session",
                    ownership="works",
                )

    if _text(opening_text):
        session["messages"].append(_new_message("user", _text(opening_text)))
        if not session["title"]:
            session["title"] = _text(opening_text).splitlines()[0][:48]

    saved = store.save_session(session)
    return {"ok": True, "session": saved}


def ingest_material(
    store: CreationStudioStore,
    draft_id: str,
    *,
    ownership: Optional[str] = None,
    origin: Optional[str] = None,
    title: Optional[str] = None,
    text: Optional[str] = None,
    local_paths: Optional[list[str]] = None,
    uploaded_files: Optional[list[tuple[str, bytes]]] = None,
    obsidian: Optional[dict[str, Any]] = None,
    feishu: Optional[dict[str, Any]] = None,
    notes: Optional[list[dict[str, Any]]] = None,
    urls: Optional[list[str]] = None,
    fetch_tool: Optional[Callable[..., Any]] = None,
    secrets: Optional[SecretStore] = None,
) -> dict[str, Any]:
    """Ingest one or more lossless materials into a Studio session."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    if ownership is not None and ownership not in ("works", "research"):
        return {
            "ok": False,
            "code": "KDNA_STUDIO_INVALID_OWNERSHIP",
            "error": "ownership must be 'works' or 'research'",
        }

    added: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    # 1. Pasted text (>4K supported cleanly via chunking; preserves full original_text).
    if isinstance(text, str) and text.strip():
        mat = _append_material_to_session(
            session,
            title=_text(title) or "粘贴文本",
            original_text=text,
            origin=origin or "paste",
            ownership=ownership,
        )
        added.append(mat)

    # 2. Multipart uploaded files.
    if uploaded_files:
        for fname, raw_bytes in uploaded_files:
            extracted, err = extract_text_from_bytes(fname, raw_bytes)
            if err:
                errors.append({"filename": fname, "error": err})
                continue
            if not extracted.strip():
                errors.append({"filename": fname, "error": "extracted text was empty"})
                continue
            mat = _append_material_to_session(
                session,
                title=_text(title) if (len(uploaded_files) == 1 and _text(title)) else Path(fname).stem,
                original_text=extracted,
                origin=origin or "file",
                ownership=ownership,
                filename=fname,
            )
            added.append(mat)

    # 3. Local file or folder batch paths.
    if isinstance(local_paths, list) and local_paths:
        files_to_read: list[Path] = []
        for raw_p in local_paths:
            p_str = _text(raw_p)
            if not p_str or "\x00" in p_str:
                errors.append({"path": str(raw_p), "error": "invalid path"})
                continue
            cand = Path(p_str).expanduser()
            if cand.is_symlink():
                errors.append({"path": p_str, "error": "refusing symbolic link"})
                continue
            if cand.is_file():
                files_to_read.append(cand)
            elif cand.is_dir():
                count = 0
                for child in sorted(cand.rglob("*")):
                    if count >= MAX_BATCH_FILES:
                        break
                    if any(part in _IGNORED_WALK_DIRS for part in child.parts):
                        continue
                    if child.is_symlink() or not child.is_file():
                        continue
                    if child.suffix.lower() in SUPPORTED_EXTENSIONS:
                        files_to_read.append(child)
                        count += 1
            else:
                errors.append({"path": p_str, "error": "path not found"})

        for fp in files_to_read[:MAX_BATCH_FILES]:
            extracted, err = extract_text_from_file(fp)
            if err:
                errors.append({"path": str(fp), "error": err})
                continue
            if not extracted.strip():
                errors.append({"path": str(fp), "error": "extracted text was empty"})
                continue
            mat = _append_material_to_session(
                session,
                title=fp.stem,
                original_text=extracted,
                origin=origin or "file",
                ownership=ownership,
                filename=fp.name,
            )
            added.append(mat)

    # 4. Obsidian vault notes (`kdna_notes.py`).
    if isinstance(obsidian, dict):
        vault_raw = _text(obsidian.get("vault"))
        vault_dir, v_err = _notes._resolve_vault(vault_raw)
        if v_err or vault_dir is None:
            errors.append({"source": "obsidian", "error": (v_err or {}).get("error", "vault not found")})
        else:
            note_paths: list[str] = []
            if isinstance(obsidian.get("paths"), list):
                note_paths.extend(_text(p) for p in obsidian["paths"] if _text(p))
            if _text(obsidian.get("path")):
                note_paths.append(_text(obsidian.get("path")))
            if not note_paths:
                folder = _text(obsidian.get("folder")) or None
                limit = int(obsidian.get("limit") or 30)
                listed = _notes.list_markdown_notes(vault_dir, folder=folder, limit=min(limit, MAX_BATCH_FILES))
                note_paths = [row["path"] for row in listed if isinstance(row, dict) and row.get("path")]
            for rel_note in note_paths[:MAX_BATCH_FILES]:
                res = _notes.read_note(vault_dir, rel_note, max_bytes=2 * 1024 * 1024)
                if not res.get("ok"):
                    errors.append({"source": "obsidian", "path": rel_note, "error": res.get("error", "read failed")})
                    continue
                content = str(res.get("content") or "")
                if not content.strip():
                    continue
                mat = _append_material_to_session(
                    session,
                    title=Path(rel_note).stem,
                    original_text=content,
                    origin="obsidian",
                    ownership=ownership,
                    filename=rel_note,
                )
                added.append(mat)

    # 5. Feishu docs (`kdna_notes.py`).
    if isinstance(feishu, dict):
        docs: list[str] = []
        if _text(feishu.get("doc")):
            docs.append(_text(feishu.get("doc")))
        if isinstance(feishu.get("docs"), list):
            docs.extend(_text(d) for d in feishu["docs"] if _text(d))
        for doc_ref in docs:
            fetched = _notes.feishu_fetch_doc(doc_ref, doc_format=str(feishu.get("doc_format") or "markdown"))
            if not fetched.get("ok"):
                errors.append({"source": "feishu", "doc": doc_ref, "error": fetched.get("error") or fetched.get("stderr") or "feishu fetch failed"})
                continue
            body_text = ""
            if isinstance(fetched.get("json"), dict):
                body_text = _text(
                    fetched["json"].get("markdown")
                    or fetched["json"].get("content")
                    or fetched["json"].get("body")
                    or json.dumps(fetched["json"], ensure_ascii=False)
                )
            if not body_text:
                body_text = _text(fetched.get("stdout"))
            if not body_text:
                errors.append({"source": "feishu", "doc": doc_ref, "error": "empty feishu document"})
                continue
            mat = _append_material_to_session(
                session,
                title=_text(feishu.get("title")) or doc_ref[:60],
                original_text=body_text,
                origin="feishu",
                ownership=ownership,
                uri=doc_ref if doc_ref.startswith("http") else None,
            )
            added.append(mat)

    # 6. Organized Notes bucket payloads.
    if isinstance(notes, list) and notes:
        for idx, item in enumerate(notes, start=1):
            if not isinstance(item, dict):
                continue
            orig = _text(item.get("original_text") or item.get("originalText") or item.get("text"))
            edited = _text(item.get("text"))
            body_text = orig if not edited or edited == orig else f"{edited}\n\n[原始记录]\n{orig}"
            if not body_text:
                continue
            mat = _append_material_to_session(
                session,
                title=_text(item.get("title") or item.get("domain_name") or item.get("domainName")) or f"碎片记录 {idx}",
                original_text=body_text,
                origin="record",
                ownership=ownership,
            )
            added.append(mat)

    # 7. Public HTTPS URLs (strictly gated on research_authorized!).
    if isinstance(urls, list) and urls:
        if not session.get("research_authorized"):
            return {
                "ok": False,
                "code": "KDNA_STUDIO_RESEARCH_NOT_AUTHORIZED",
                "error": "public URL fetching requires explicit user research authorization via /authorize-research",
            }
        fetcher = fetch_tool
        if fetcher is None:
            from .web.fetch import make_web_fetch_tool

            fetcher = make_web_fetch_tool(secrets)
        for raw_url in urls:
            url = _text(raw_url)
            if not _is_public_https_url(url):
                errors.append({"url": url, "error": "only public HTTPS URLs are permitted"})
                continue
            fres = fetcher(url)
            if not isinstance(fres, dict) or "error" in fres:
                errors.append({"url": url, "error": (fres or {}).get("error", "fetch failed")})
                continue
            page_text = _text(fres.get("text"))
            if not page_text:
                errors.append({"url": url, "error": "fetched page had no readable text"})
                continue
            mat = _append_material_to_session(
                session,
                title=_text(fres.get("title")) or urlparse(url).netloc,
                original_text=page_text,
                origin="web",
                ownership="research",
                uri=url,
                fetched_at=_utc_now(),
            )
            added.append(mat)

    if not added:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_NO_MATERIAL_INGESTED",
            "error": errors[0].get("error", "no readable material provided") if errors else "no material provided",
            "errors": errors,
        }

    saved = store.save_session(session)
    return {
        "ok": True,
        "material": added[0],
        "materials": added,
        "errors": errors,
        "session": saved,
    }


def delete_material(store: CreationStudioStore, draft_id: str, material_id: str) -> dict[str, Any]:
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    mid = _text(material_id)
    before = len(session.get("materials") or [])
    session["materials"] = [m for m in (session.get("materials") or []) if m.get("material_id") != mid]
    if len(session["materials"]) == before:
        return {"ok": False, "code": "KDNA_STUDIO_MATERIAL_NOT_FOUND", "error": f"material '{mid}' not found"}
    src_id = f"src:{mid}"
    session["sources"] = [s for s in (session.get("sources") or []) if s.get("material_id") != mid and s.get("id") != src_id]
    for j in session.get("judgments") or []:
        if isinstance(j, dict):
            j["source_refs"] = [r for r in (j.get("source_refs") or []) if r != src_id]
            quotes, verified = verify_quotes(j.get("quotes") or [], session)
            j["quotes"] = quotes
            j["quote_verified"] = verified
    saved = store.save_session(session)
    return {"ok": True, "deleted": True, "material_id": mid, "session": saved}


def authorize_research(
    store: CreationStudioStore,
    draft_id: str,
    *,
    approved: bool,
    scope_summary: str,
    urls: Optional[list[str]] = None,
    queries: Optional[list[str]] = None,
    fetch_now: bool = True,
    fetch_tool: Optional[Callable[..., Any]] = None,
    search_tool: Optional[Callable[..., Any]] = None,
    secrets: Optional[SecretStore] = None,
) -> dict[str, Any]:
    """Record explicit user authorization for public web research (K05 scope-only)."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    if approved is not True:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_RESEARCH_APPROVAL_REQUIRED",
            "error": "approved must be strictly true to authorize public research",
        }
    clean_scope = _text(scope_summary)
    clean_urls = [_text(u) for u in (urls or []) if _text(u)]
    clean_queries = [_text(q) for q in (queries or []) if _text(q)]
    invalid_urls = [u for u in clean_urls if not _is_public_https_url(u)]
    if invalid_urls:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_INVALID_RESEARCH_URL",
            "error": "all research URLs must be public HTTPS URLs",
            "detail": {"invalid_urls": invalid_urls},
        }
    if not clean_scope and not clean_urls and not clean_queries:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_RESEARCH_SCOPE_REQUIRED",
            "error": "scope_summary, urls, or queries is required",
        }

    lang = _normalize_language(session.get("language"))
    now = _utc_now()
    session["research_authorized"] = True
    session["epistemic_mode"] = "research"
    session["research_plan"] = {
        "approved": True,
        "scope_summary": clean_scope or (", ".join(clean_urls[:3]) if clean_urls else ", ".join(clean_queries[:3])),
        "urls": clean_urls,
        "queries": clean_queries,
        "authorized_at": now,
        "k05_notice": K05_NOTICE_ZH if lang == "zh" else K05_NOTICE_EN,
    }
    session["messages"].append(
        _new_message(
            "system",
            (
                f"已授权公开调研（K05：仅确认调研范围与来源路径）：{session['research_plan']['scope_summary']}"
                if lang == "zh"
                else f"Public research authorized (K05 scope & route confirmation only): {session['research_plan']['scope_summary']}"
            ),
            kind="notice",
        )
    )
    saved = store.save_session(session)

    fetched_materials: list[dict[str, Any]] = []
    research_errors: list[str] = []
    if fetch_now and (clean_urls or clean_queries):
        if clean_urls:
            ing = ingest_material(
                store,
                draft_id,
                ownership="research",
                urls=clean_urls,
                fetch_tool=fetch_tool,
                secrets=secrets,
            )
            if ing.get("ok"):
                fetched_materials.extend(ing.get("materials") or [])
                saved = ing["session"]
            for err in ing.get("errors") or []:
                if isinstance(err, dict):
                    prefix = err.get("url") or err.get("query") or "research"
                    research_errors.append(f"{prefix}: {err.get('error') or err.get('reason') or 'failed'}")
                elif isinstance(err, str) and err.strip():
                    research_errors.append(err.strip())
        if clean_queries:
            from .web.research import make_research_tool

            rtool = make_research_tool(
                secrets,
                fetch_tool=fetch_tool,
                search_tool=search_tool,
            )
            cur = store.get_session(draft_id) or saved
            for raw_q in clean_queries[:3]:
                safe_q = sanitize_public_query(raw_q, cur)
                if not safe_q:
                    research_errors.append(f"{raw_q}: query emptied after private-text stripping")
                    continue
                rres = rtool(safe_q, max_results=4)
                if not isinstance(rres, dict) or "error" in rres:
                    research_errors.append(f"{safe_q}: {(rres or {}).get('error', 'research failed')}")
                    continue
                digest_lines = rres.get("digest") or []
                for src in rres.get("sources") or []:
                    if not isinstance(src, dict) or not _text(src.get("url")):
                        continue
                    snippet = _text(src.get("snippet")) or "\n".join(str(x) for x in digest_lines[:6])
                    if not snippet:
                        continue
                    mat = _append_material_to_session(
                        cur,
                        title=_text(src.get("title")) or urlparse(_text(src.get("url"))).netloc,
                        original_text=snippet,
                        origin="web",
                        ownership="research",
                        uri=_text(src.get("url")),
                        fetched_at=_text(src.get("fetched_at")) or _utc_now(),
                    )
                    fetched_materials.append(mat)
            saved = store.save_session(cur)

    return {
        "ok": True,
        "session": saved,
        "fetched_materials": fetched_materials,
        "research_errors": research_errors,
    }


# --------------------------------------------------------------------------- #
# Bounded 4-Tool CreationAgent (KDNA Creation Assistant)
# --------------------------------------------------------------------------- #


_STUDIO_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_material",
            "description": (
                "Read a specific chunk or search within an ingested material by material_id. "
                "Use this to inspect large documents and extract literal verbatim quotes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "material_id": {"type": "string", "description": "Material id from the session manifest."},
                    "chunk_index": {"type": "integer", "description": "0-based chunk index to read (default 0)."},
                    "query": {"type": "string", "description": "Optional substring filter to find matching chunks."},
                },
                "required": ["material_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_judgment",
            "description": (
                "Propose one structured candidate KDNA judgment for explicit user review (starts pending). "
                "When the author mentions multiple points in one turn, call this silently for each distinct point "
                "without interrupting the interview flow. Cite only real source_refs from session sources[] "
                "and supply literal verbatim quotes from materials or author turns."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "focus": {"type": "string", "description": "The specific question or focus this judgment answers."},
                    "statement": {"type": "string", "description": "Clear, actionable judgment statement or rule."},
                    "applies_when": {"type": "string", "description": "Conditions under which this judgment applies."},
                    "form": {"type": "string", "enum": ["conclusion", "rule"], "description": "conclusion or rule."},
                    "answer_kind": {
                        "type": "string",
                        "description": "Core AnswerKind (guidance, preference, determination, evaluation, diagnosis, stance, applicability, etc.).",
                    },
                    "method_term": {
                        "type": "string",
                        "description": "Official 16-term method (tradeoff, criteria_comparison, evidence_analysis, experience, feeling, other, etc.). Leave 'other' when unstated.",
                    },
                    "method_roles": {
                        "type": "object",
                        "description": "Optional role map when method_term is a specific non-other term.",
                    },
                    "reasons": {"type": "array", "items": {"type": "string"}, "description": "Supporting rationales or real anchor cases."},
                    "boundaries": {"type": "string", "description": "Explicit brake limits / when NOT to apply."},
                    "exceptions": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Optional exceptions: [{when, statement?, then: 'waive'|'replace_boundary', replace_boundary?}].",
                    },
                    "misuse": {"type": "array", "items": {"type": "string"}, "description": "Foreseeable misuse warnings."},
                    "source_refs": {"type": "array", "items": {"type": "string"}, "description": "Exact source ids from session sources[]."},
                    "quotes": {"type": "array", "items": {"type": "string"}, "description": "Exact literal substrings from ingested materials or author turns."},
                    "example": {
                        "type": "object",
                        "description": "Optional concrete anchor case: {summary, context, input?, application, result}.",
                    },
                },
                "required": ["focus", "statement", "applies_when"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "revise_judgment",
            "description": "Update fields on an existing candidate or loaded judgment by judgment_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "judgment_id": {"type": "string", "description": "Existing judgment id to revise."},
                    "focus": {"type": "string"},
                    "statement": {"type": "string"},
                    "applies_when": {"type": "string"},
                    "form": {"type": "string", "enum": ["conclusion", "rule"]},
                    "answer_kind": {"type": "string"},
                    "method_term": {"type": "string"},
                    "method_roles": {"type": "object"},
                    "reasons": {"type": "array", "items": {"type": "string"}},
                    "boundaries": {"type": "string"},
                    "exceptions": {"type": "array", "items": {"type": "object"}},
                    "misuse": {"type": "array", "items": {"type": "string"}},
                    "source_refs": {"type": "array", "items": {"type": "string"}},
                    "quotes": {"type": "array", "items": {"type": "string"}},
                    "example": {"type": "object"},
                },
                "required": ["judgment_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_asset_structure",
            "description": (
                "Update asset-level 0.6.0 structure: highest_question, asset_boundaries, worldview, "
                "value_order, reading_sections, and tier (1|2|3). Respect Tier 1 restraint: NEVER invent "
                "sections or forced worldview for lightweight 1-15 item taste assets unless Tier 2/3 is warranted."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tier": {"type": "integer", "enum": [1, 2, 3]},
                    "highest_question": {"type": "string"},
                    "asset_boundaries": {"type": "string"},
                    "worldview": {"type": "array", "items": {"type": "string"}},
                    "value_order": {"type": "array", "items": {"type": "string"}},
                    "reading_sections": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Tier 2/3 reading sections: [{title, judgments: [judgment_id, ...]}].",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "link_judgments",
            "description": (
                "Declare a typed Container 0.6.0 hybrid-graph relationship between two distinct judgments "
                "(Tier 2/3 only). Allowed kinds: conflict (conflicts_with), qualify (qualifies), "
                "support (supports), complement (depends_on)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["conflict", "qualify", "support", "complement", "conflicts_with", "qualifies", "supports", "depends_on"],
                    },
                    "from_id": {"type": "string", "description": "Source judgment_id."},
                    "to_id": {"type": "string", "description": "Target judgment_id."},
                    "statement": {"type": "string", "description": "Why/how the two judgments relate."},
                },
                "required": ["kind", "from_id", "to_id", "statement"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_public",
            "description": (
                "Search public web sources or fetch specified public HTTPS URLs. "
                "Strictly blocked unless the user has authorized research. Never pass private user text."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Public, privacy-free search query."},
                    "urls": {"type": "array", "items": {"type": "string"}, "description": "Optional public HTTPS URLs to fetch."},
                    "max_results": {"type": "integer", "description": "Max search results (default 4, max 6)."},
                },
                "required": ["query"],
            },
        },
    },
]


def _normalize_method_arg(method_term: Any, method_roles: Any) -> Any:
    term = _text(method_term) or "other"
    if term not in _authoring.METHOD_ROLES:
        return "other"
    if term == "other":
        return "other"
    if term == "feeling":
        if isinstance(method_roles, dict) and any(_text(v) for v in method_roles.values()):
            cleaned = {str(k): _text(v) for k, v in method_roles.items() if _text(v)}
            return {"term": "feeling", "roles": cleaned}
        return "feeling"
    req_roles, opt_roles = _authoring.METHOD_ROLES[term]
    allowed = set(req_roles) | set(opt_roles)
    cleaned_roles = (
        {str(k): _text(v) for k, v in method_roles.items() if str(k) in allowed and _text(v)}
        if isinstance(method_roles, dict)
        else {}
    )
    if all(r in cleaned_roles for r in req_roles):
        return {"term": term, "roles": cleaned_roles}
    # Never fabricate missing required method roles; degrade honestly to "other".
    return "other"


def _normalize_exceptions_arg(raw_exceptions: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_exceptions, list):
        return out
    for item in raw_exceptions:
        if isinstance(item, str) and item.strip():
            out.append({"when": item.strip(), "statement": item.strip(), "then": "waive"})
        elif isinstance(item, dict):
            when = _text(item.get("when")) or _text(item.get("statement"))
            if not when:
                continue
            then = _text(item.get("then")) or ("replace_boundary" if _text(item.get("replace_boundary")) else "waive")
            if then not in ("waive", "replace_boundary"):
                then = "waive"
            entry: dict[str, Any] = {
                "when": when,
                "statement": _text(item.get("statement")) or when,
                "then": then,
            }
            if then == "replace_boundary":
                rb = _text(item.get("replace_boundary"))
                if rb:
                    entry["replace_boundary"] = rb
                else:
                    entry["then"] = "waive"
            out.append(entry)
    return out


def _normalize_string_list(raw: Any) -> list[str]:
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if isinstance(x, str) and x.strip()]
    return []


def _build_studio_system_prompt(session: dict[str, Any]) -> str:
    path = session.get("starting_path") or "interview"
    mode = session.get("epistemic_mode") or "interview"
    lang = session.get("language") or "zh"
    zh = lang.lower().startswith("zh")
    coverage = compute_probe_coverage(session)
    next_probe = coverage.get("next_probe")

    path_guidance = {
        "interview": (
            "Pathway: Voice/Text Interview (`mode: interview`). No pre-extracted candidates are needed. "
            "Follow the single highest-value missing probe slot below, ask ONE concise open question directly "
            "(never present forced A/B/Neither multiple-choice cards), and silently capture each clear stance via `propose_judgment`."
        ),
        "materials": (
            f"Pathway: Local Materials Distillation (`mode: {mode}`). Inspect ingested materials via `read_material`, "
            "propose grounded judgments via `propose_judgment` with exact literal quotes and real `source_refs`, "
            "then ask ONE focused open question targeting the single missing probe slot."
        ),
        "data_interview": (
            "Pathway: Materials + Targeted Interview (`mode: works`). Read the author's materials via `read_material`, "
            "propose grounded judgments silently, and ask ONE crisp open question targeting unresolved tension or missing brakes."
        ),
        "research": (
            "Pathway: Authorized Public Research (`mode: research`). STRICT K05 RULE: You may use "
            "`search_public` ONLY when research_authorized is true (never include private user text in queries). "
            "Ask ONLY about research scope, source selection, or angle preference — NEVER ask a non-expert user to certify "
            "unfamiliar domain truth. Every proposed judgment MUST carry verified `source_refs` and literal quotes."
        ),
        "work_records": (
            "Pathway: Distill from Ideas & Work History (`mode: works`). Read ingested notes and Work transcripts via "
            "`read_material`, capture reusable standards silently via `propose_judgment`, and ask ONE concise open question "
            "for the highest-value missing boundary or exception."
        ),
        "revise_or_derive": (
            "Pathway: Revise or Derive Existing Judgment File. Existing judgments from the base judgment file are loaded. "
            "Only call `revise_judgment` on judgments the user explicitly wants to change so untouched judgments stay "
            "byte-identical; use `propose_judgment` for genuinely new judgments."
        ),
    }.get(path, "")

    if isinstance(next_probe, dict):
        target_note = (
            f" (target: {next_probe.get('target_judgment_id')} - {next_probe.get('target_focus')})"
            if next_probe.get("target_judgment_id")
            else ""
        )
        probe_block = (
            f"Next Single Probe Slot ({coverage['covered_count']}/{coverage['total_dimensions']} covered): "
            f"{next_probe['dimension']} [{next_probe['label_zh']} / {next_probe['label_en']}]{target_note}\n"
            f"Probe Goal: {next_probe['prompt_hint_zh'] if zh else next_probe['prompt_hint_en']}\n"
            "Focus ONLY on this single slot this turn. Do NOT stack multiple questions."
        )
    else:
        probe_block = (
            f"Probe Coverage: {coverage['covered_count']}/{coverage['total_dimensions']} dimensions covered. "
            "Acknowledge briefly and invite the author to review candidates on the right or add another topic."
        )

    materials_summary = []
    for m in session.get("materials") or []:
        if isinstance(m, dict):
            materials_summary.append(
                f"- material_id={m.get('material_id')} | source_ref=src:{m.get('material_id')} | "
                f"title={m.get('title')} | origin={m.get('origin')} | ownership={m.get('ownership')} | "
                f"chars={m.get('char_count')} | chunks={m.get('chunk_count')}"
            )

    sources_summary = []
    for s in session.get("sources") or []:
        if isinstance(s, dict):
            sources_summary.append(f"- {s.get('id')}: {s.get('title')} ({s.get('identity')})")

    judgments_summary = []
    for j in session.get("judgments") or []:
        if isinstance(j, dict):
            judgments_summary.append(
                f"- {j.get('id')} [{j.get('adoption')}] focus={j.get('focus')} | statement={str(j.get('statement') or '')[:120]}"
            )

    return (
        "You are KDNA 创建助手 (KDNA Creation Assistant), helping the author co-create a high-signal, "
        "lossless Container 0.6.0 Judgment File (判断文件, `kdna.draft/1`).\n"
        "Never use 'book' / 'bookshelf' metaphors — always refer to it as a Judgment File (判断文件).\n\n"
        f"{path_guidance}\n\n"
        f"{probe_block}\n\n"
        "Strict Reply & Co-Creation Discipline:\n"
        "1. Write in the same language the user used "
        f"(default: {'Chinese' if zh else 'English'}).\n"
        "2. HARD LENGTH LIMIT: Keep your user-facing reply ultra-concise — at most 60 Chinese characters total "
        "(1 short acknowledgment <= 25 chars + 1 focused open question <= 35 chars; max 1 question per turn). "
        "Never write essays, bullet lists, or lecture the author.\n"
        "3. ZERO forced A/B/Neither option cards — always ask a natural, open-ended question.\n"
        "4. Multi-point capture: if the user shares 2-4 distinct stances in one turn, silently call `propose_judgment` "
        "for each point (updating the top candidate counter) without interrupting their flow.\n"
        "5. Authority stays with the user: proposed judgments enter `pending` review — never claim they are published.\n"
        "6. Judgment focus quality (`kdna.quality-contract/1`): write each `focus` as ONE natural human question "
        "(single `?`/`？`, never imperative+`?`, never strawman false binaries, never duplicate typos/phrases). "
        "Keep Chinese `focus` around 10–28 weighted units (warn >30, error >38 or >64 chars) and English around "
        "6–16 words (warn >18w or >115c, error >24w or >150c), excluding punctuation/whitespace. Put trigger "
        "context inside `applies_when` (projects to catalog `when`) instead of stuffing `focus`. Outside "
        "engineering domains, avoid lawyerese (`严禁`/`核实`), customer-support jargon (`用户`/`当事人`), "
        "and boilerplate prefixes (`说明性情境：`). Never fabricate empty-graph edges or inject jargon `value_order`.\n"
        "7. Never output raw JSON blocks or tool schemas in replies. Leave `method_term: \"other\"` unless stated.\n"
        "8. Quotes must be EXACT verbatim substrings from materials or author turns; cite ONLY Available Sources.\n"
        f"9. research_authorized={bool(session.get('research_authorized'))}.\n\n"
        f"Session metadata: title={session.get('title') or '(untitled)'} | domain={session.get('domain') or '(general)'} | "
        f"epistemic_mode={mode}\n"
        "Ingested Materials:\n"
        + ("\n".join(materials_summary) if materials_summary else "(none yet)")
        + "\n\nAvailable Sources:\n"
        + ("\n".join(sources_summary) if sources_summary else "(none yet)")
        + "\n\nCurrent Judgments:\n"
        + ("\n".join(judgments_summary) if judgments_summary else "(none yet)")
    )


def _tool_label(name: str, zh: bool) -> str:
    labels = {
        "read_material": ("正在阅读材料片段", "Reading material chunk"),
        "propose_judgment": ("正在静默收入候选判断", "Capturing candidate judgment"),
        "revise_judgment": ("正在更新判断草稿", "Updating judgment draft"),
        "set_asset_structure": ("正在更新结构与价值序", "Updating asset structure"),
        "link_judgments": ("正在关联判断关系", "Linking judgment relationships"),
        "search_public": ("正在执行授权公开调研", "Running authorized public research"),
    }
    pair = labels.get(name, (name, name))
    return pair[0] if zh else pair[1]


class _ThinkStreamFilter:
    """Incremental filter suppressing ``<think>...</think>`` tags during live token streaming."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def feed(self, delta: str) -> str:
        if not delta:
            return ""
        self._buf += delta
        out: list[str] = []
        while self._buf:
            if self._in_think:
                idx = self._buf.lower().find("</think>")
                if idx == -1:
                    if len(self._buf) > 16:
                        self._buf = self._buf[-16:]
                    break
                self._buf = self._buf[idx + len("</think>") :]
                self._in_think = False
            else:
                idx = self._buf.lower().find("<think>")
                if idx != -1:
                    if idx > 0:
                        out.append(self._buf[:idx])
                    self._buf = self._buf[idx + len("<think>") :]
                    self._in_think = True
                else:
                    # Keep a small suffix in case "<think>" spans chunks.
                    safe_len = max(0, len(self._buf) - 7)
                    if safe_len > 0:
                        out.append(self._buf[:safe_len])
                        self._buf = self._buf[safe_len:]
                    break
        return "".join(out)

    def flush(self) -> str:
        if self._in_think or not self._buf:
            self._buf = ""
            return ""
        rem = self._buf
        self._buf = ""
        return rem


class CreationAgent:
    """Tool-enabled KDNA Creation Assistant engine with persist-before-broadcast & SSE streaming."""

    def __init__(
        self,
        store: CreationStudioStore,
        *,
        complete: Optional[CompleteFn] = None,
        stream_complete: Optional[StreamCompleteFn] = None,
        model: str = "",
        emit_event: Optional[EventEmitFn] = None,
        fetch_tool: Optional[Callable[..., Any]] = None,
        search_tool: Optional[Callable[..., Any]] = None,
        secrets: Optional[SecretStore] = None,
    ) -> None:
        self.store = store
        self.complete = complete
        self.stream_complete = stream_complete
        self.model = _text(model)
        self.emit_event = emit_event
        self.fetch_tool = fetch_tool
        self.search_tool = search_tool
        self.secrets = secrets

    def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        if callable(self.emit_event):
            try:
                self.emit_event(event_type, data)
            except Exception:  # noqa: BLE001
                pass

    def _call_model_step(
        self,
        llm_messages: list[dict[str, Any]],
        *,
        draft_id: str,
        message_id: str,
    ) -> tuple[Any, bool]:
        """Run one provider step, emitting real-time ``studio_token_delta`` when streaming is available."""
        streamed_any = False
        if callable(self.stream_complete):
            try:
                stream_iter = self.stream_complete(self.model, llm_messages, tools=_STUDIO_TOOL_SCHEMAS)
            except TypeError:
                stream_iter = self.stream_complete(self.model, llm_messages)
            final_turn = None
            text_parts: list[str] = []
            think_filter = _ThinkStreamFilter()
            for chunk in stream_iter:
                delta = getattr(chunk, "text_delta", None)
                if isinstance(delta, str) and delta:
                    text_parts.append(delta)
                    visible = think_filter.feed(delta)
                    if visible:
                        streamed_any = True
                        self._emit(
                            "studio_token_delta",
                            {"draft_id": draft_id, "message_id": message_id, "delta": visible},
                        )
                turn_obj = getattr(chunk, "turn", None)
                if turn_obj is not None:
                    final_turn = turn_obj
            tail = think_filter.flush()
            if tail:
                streamed_any = True
                self._emit(
                    "studio_token_delta",
                    {"draft_id": draft_id, "message_id": message_id, "delta": tail},
                )
            if final_turn is not None:
                return final_turn, streamed_any
            from .providers.base import AssistantTurn

            return AssistantTurn(text="".join(text_parts)), streamed_any

        assert self.complete is not None
        try:
            turn = self.complete(self.model, llm_messages, tools=_STUDIO_TOOL_SCHEMAS)
        except TypeError:
            turn = self.complete(self.model, llm_messages)
        return turn, False

    def _execute_tool(
        self,
        session: dict[str, Any],
        name: str,
        args: dict[str, Any],
        proposed_judgments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        draft_id = str(session["draft_id"])

        if name == "read_material":
            mid = _text(args.get("material_id"))
            mat = next((m for m in (session.get("materials") or []) if m.get("material_id") == mid), None)
            if mat is None:
                return {"ok": False, "error": f"material '{mid}' not found"}
            chunks = mat.get("chunks") or _chunk_text(str(mat.get("original_text") or ""))
            query = _text(args.get("query")).lower()
            if query:
                hits = [c for c in chunks if query in str(c.get("text") or "").lower()]
                selected = hits[:2] if hits else chunks[:1]
                return {
                    "ok": True,
                    "material_id": mid,
                    "source_ref": f"src:{mid}",
                    "title": mat.get("title"),
                    "total_chunks": len(chunks),
                    "matched_chunks": len(hits),
                    "chunks": selected,
                }
            idx = int(args.get("chunk_index") or 0)
            if idx < 0 or idx >= len(chunks):
                return {"ok": False, "error": f"chunk_index {idx} out of range (0..{max(0, len(chunks) - 1)})"}
            return {
                "ok": True,
                "material_id": mid,
                "source_ref": f"src:{mid}",
                "title": mat.get("title"),
                "total_chunks": len(chunks),
                "chunk": chunks[idx],
            }

        if name == "ask_author":
            # Anti-pattern permanently retired: never create forced A/B/Neither option cards.
            session["pending_question_card"] = None
            return {
                "ok": False,
                "error": "ask_author_retired",
                "message": (
                    "Forced A/B/Neither option cards are disabled. "
                    "Ask ONE natural open-ended question directly in your reply (<= 60 Chinese chars total)."
                ),
            }

        if name == "propose_judgment":
            focus = _text(args.get("focus"))
            statement = _text(args.get("statement"))
            applies_when = _text(args.get("applies_when")) or session.get("summary") or focus
            if not focus or not statement:
                return {"ok": False, "error": "propose_judgment requires non-empty focus and statement"}
            form = _text(args.get("form")) or "conclusion"
            if form not in ("conclusion", "rule"):
                form = "conclusion"
            answer_kind = _text(args.get("answer_kind")) or ("guidance" if form == "rule" else "preference")
            if answer_kind not in DRAFT_ANSWER_KINDS:
                answer_kind = "guidance" if form == "rule" else "preference"

            valid_source_ids = {str(s.get("id")) for s in (session.get("sources") or []) if isinstance(s, dict) and s.get("id")}
            supplied_refs = _normalize_string_list(args.get("source_refs"))
            clean_refs = list(dict.fromkeys(r for r in supplied_refs if r in valid_source_ids))

            verified_quotes, quote_verified = verify_quotes(args.get("quotes") or [], session)
            existing_ids = {str(j.get("id")) for j in (session.get("judgments") or []) if isinstance(j, dict)}
            requested_id = _text(args.get("id"))
            if requested_id and re.fullmatch(r"[A-Za-z0-9:._-]{2,64}", requested_id) and requested_id not in existing_ids:
                jid = requested_id
            else:
                idx = len(existing_ids) + 1
                jid = f"j:{idx}"
                while jid in existing_ids:
                    idx += 1
                    jid = f"j:{idx}"

            raw_method = args.get("method")
            method_term_arg = args.get("method_term")
            method_roles_arg = args.get("method_roles")
            if method_term_arg is None and isinstance(raw_method, str):
                method_term_arg = raw_method
            elif method_term_arg is None and isinstance(raw_method, dict):
                method_term_arg = raw_method.get("term")
                if method_roles_arg is None:
                    method_roles_arg = raw_method.get("roles")

            judgment: dict[str, Any] = {
                "id": jid,
                "focus": focus,
                "statement": statement[:1500],
                "form": form,
                "answer_kind": answer_kind,
                "method": _normalize_method_arg(method_term_arg, method_roles_arg),
                "reasons": _normalize_string_list(args.get("reasons")),
                "applies_when": applies_when[:600],
                "boundaries": _text(args.get("boundaries"))[:600],
                "exceptions": _normalize_exceptions_arg(args.get("exceptions")),
                "misuse": _normalize_string_list(args.get("misuse")),
                "source_refs": clean_refs,
                "quotes": verified_quotes,
                "quote_verified": quote_verified,
                "adoption": "pending",
                "origin": "ai_proposed",
                "authority_rank": AUTHORITY_RANK_AUTHOR,
                "untouched_from_source": False,
            }
            norm_ex = normalize_example_obj(args.get("example"))
            if norm_ex:
                judgment["example"] = norm_ex
            session.setdefault("judgments", []).append(judgment)
            if not session.get("title"):
                session["title"] = focus[:48]
            # PERSIST BEFORE BROADCAST: guarantee zero card loss if a later step errors!
            saved = self.store.save_session(session)
            session["probe_coverage"] = saved.get("probe_coverage")
            session["updated_at"] = saved.get("updated_at")
            proposed_judgments.append(judgment)
            self._emit("studio_candidate_proposed", {"draft_id": draft_id, "judgment": judgment, "action": "proposed"})
            from .kdna_quality_contract import check_judgment_craft

            craft_findings = check_judgment_craft(judgment, lang_hint=_text(session.get("language")) or None)
            return {
                "ok": True,
                "judgment_id": jid,
                "quote_verified": quote_verified,
                "source_refs": clean_refs,
                "craft_errors": [f for f in craft_findings if f.get("severity") == "error"],
                "craft_warnings": [f for f in craft_findings if f.get("severity") != "error"],
            }

        if name == "revise_judgment":
            jid = _text(args.get("judgment_id"))
            target = next((j for j in (session.get("judgments") or []) if j.get("id") == jid), None)
            if target is None:
                return {"ok": False, "error": f"judgment '{jid}' not found"}
            valid_source_ids = {str(s.get("id")) for s in (session.get("sources") or []) if isinstance(s, dict) and s.get("id")}
            for field in ("focus", "statement", "applies_when", "boundaries"):
                if field in args and _text(args.get(field)):
                    target[field] = _text(args.get(field))
            if "form" in args and _text(args.get("form")) in ("conclusion", "rule"):
                target["form"] = _text(args.get("form"))
            if "answer_kind" in args and _text(args.get("answer_kind")) in DRAFT_ANSWER_KINDS:
                target["answer_kind"] = _text(args.get("answer_kind"))
            if "method_term" in args or "method_roles" in args:
                target["method"] = _normalize_method_arg(args.get("method_term"), args.get("method_roles"))
            if "reasons" in args and args["reasons"] is not None:
                target["reasons"] = _normalize_string_list(args["reasons"])
            if "exceptions" in args and args["exceptions"] is not None:
                target["exceptions"] = _normalize_exceptions_arg(args["exceptions"])
            if "misuse" in args and args["misuse"] is not None:
                target["misuse"] = _normalize_string_list(args["misuse"])
            if "source_refs" in args and args["source_refs"] is not None:
                target["source_refs"] = list(
                    dict.fromkeys(r for r in _normalize_string_list(args["source_refs"]) if r in valid_source_ids)
                )
            if "quotes" in args and args["quotes"] is not None:
                verified_quotes, quote_verified = verify_quotes(args["quotes"], session)
                target["quotes"] = verified_quotes
                target["quote_verified"] = quote_verified
            if "example" in args:
                norm_ex = normalize_example_obj(args.get("example"))
                if norm_ex:
                    target["example"] = norm_ex
                elif args.get("example") is None:
                    target.pop("example", None)
            target["untouched_from_source"] = False
            target["adoption"] = "pending"
            # PERSIST BEFORE BROADCAST: guarantee revised draft survives mid-turn failure!
            saved = self.store.save_session(session)
            session["probe_coverage"] = saved.get("probe_coverage")
            session["updated_at"] = saved.get("updated_at")
            proposed_judgments.append(copy.deepcopy(target))
            self._emit("studio_candidate_proposed", {"draft_id": draft_id, "judgment": target, "action": "revised"})
            from .kdna_quality_contract import check_judgment_craft

            craft_findings = check_judgment_craft(target, lang_hint=_text(session.get("language")) or None)
            return {
                "ok": True,
                "judgment_id": jid,
                "quote_verified": target.get("quote_verified", False),
                "craft_errors": [f for f in craft_findings if f.get("severity") == "error"],
                "craft_warnings": [f for f in craft_findings if f.get("severity") != "error"],
            }

        if name == "set_asset_structure":
            cur_tier = int(session.get("tier") or 1)
            if args.get("tier") in (1, 2, 3):
                cur_tier = int(args["tier"])
                session["tier"] = cur_tier
            if _text(args.get("highest_question")):
                session["highest_question"] = _text(args["highest_question"])[:300]
            if _text(args.get("asset_boundaries")):
                session["asset_boundaries"] = _text(args["asset_boundaries"])[:800]
            if "worldview" in args and args["worldview"] is not None:
                session["worldview"] = _normalize_string_list(args["worldview"])[:8]
            if "value_order" in args and args["value_order"] is not None:
                session["value_order"] = _normalize_string_list(args["value_order"])[:8]
            if "reading_sections" in args and args["reading_sections"] is not None:
                if cur_tier <= 1:
                    session["reading_sections"] = []
                else:
                    active_jids = [
                        str(j.get("id"))
                        for j in (session.get("judgments") or [])
                        if isinstance(j, dict) and j.get("adoption") != "set_aside" and _text(j.get("id"))
                    ]
                    session["reading_sections"] = normalize_reading_sections(
                        args["reading_sections"],
                        active_jids,
                        tier=cur_tier,
                        lang=_normalize_language(session.get("language")),
                    )
            saved = self.store.save_session(session)
            session["updated_at"] = saved.get("updated_at")
            self._emit(
                "studio_draft_updated",
                {
                    "draft_id": draft_id,
                    "title": session.get("title"),
                    "tier": session.get("tier"),
                    "updated_at": session.get("updated_at"),
                },
            )
            return {"ok": True, "tier": session.get("tier"), "sections": len(session.get("reading_sections") or [])}

        if name == "link_judgments":
            cur_tier = int(session.get("tier") or 1)
            if cur_tier <= 1:
                cur_tier = 2
                session["tier"] = 2
            all_jids = {
                str(j.get("id"))
                for j in (session.get("judgments") or [])
                if isinstance(j, dict) and _text(j.get("id"))
            }
            candidate_edge = {
                "kind": args.get("kind"),
                "from": args.get("from_id") or args.get("from"),
                "to": args.get("to_id") or args.get("to"),
                "statement": args.get("statement"),
            }
            combined = list(session.get("relationships") or []) + [candidate_edge]
            normalized = normalize_relationships(combined, all_jids, tier=cur_tier)
            if len(normalized) == len(session.get("relationships") or []):
                return {
                    "ok": False,
                    "error": "relationship rejected (invalid kind/endpoints, self-loop, duplicate, or support/conflict contradiction)",
                }
            session["relationships"] = normalized
            saved = self.store.save_session(session)
            session["updated_at"] = saved.get("updated_at")
            self._emit(
                "studio_draft_updated",
                {
                    "draft_id": draft_id,
                    "title": session.get("title"),
                    "tier": session.get("tier"),
                    "relationship_count": len(normalized),
                    "updated_at": session.get("updated_at"),
                },
            )
            return {"ok": True, "relationship": normalized[-1], "total_relationships": len(normalized)}

        if name == "search_public":
            if not session.get("research_authorized"):
                return {
                    "ok": False,
                    "error": "research_not_authorized",
                    "message": "Public web search is strictly blocked until the user explicitly authorizes research via /authorize-research.",
                }
            raw_query = _text(args.get("query"))
            safe_query = sanitize_public_query(raw_query, session)
            raw_urls = [u for u in (args.get("urls") or []) if isinstance(u, str) and _is_public_https_url(u)]
            if not safe_query and not raw_urls:
                return {
                    "ok": False,
                    "error": "query_blocked_private_content",
                    "message": "Search query contained no safe public terms after stripping private user text.",
                }

            fetched_refs: list[dict[str, Any]] = []
            errors: list[dict[str, Any]] = []
            fetcher = self.fetch_tool
            if fetcher is None:
                from .web.fetch import make_web_fetch_tool

                fetcher = make_web_fetch_tool(self.secrets)

            for url in raw_urls[:4]:
                fres = fetcher(url)
                if not isinstance(fres, dict) or "error" in fres:
                    errors.append({"url": url, "reason": (fres or {}).get("error", "fetch failed")})
                    continue
                body = _text(fres.get("text"))
                if not body:
                    continue
                mat = _append_material_to_session(
                    session,
                    title=_text(fres.get("title")) or urlparse(url).netloc,
                    original_text=body,
                    origin="web",
                    ownership="research",
                    uri=url,
                    fetched_at=_utc_now(),
                )
                fetched_refs.append({
                    "material_id": mat["material_id"],
                    "source_ref": f"src:{mat['material_id']}",
                    "url": url,
                    "title": mat["title"],
                    "sha256": mat["sha256"],
                    "excerpt": body[:600],
                })

            if safe_query:
                from .web.research import make_research_tool

                max_r = min(max(1, int(args.get("max_results") or 4)), 6)
                rtool = make_research_tool(
                    self.secrets,
                    fetch_tool=fetcher,
                    search_tool=self.search_tool,
                )
                rres = rtool(safe_query, max_results=max_r)
                if isinstance(rres, dict) and "error" not in rres:
                    digest_text = "\n".join(str(x) for x in (rres.get("digest") or []))
                    for src in rres.get("sources") or []:
                        if not isinstance(src, dict) or not _text(src.get("url")):
                            continue
                        url = _text(src.get("url"))
                        text_val = _text(src.get("snippet")) or digest_text
                        if not text_val:
                            continue
                        mat = _append_material_to_session(
                            session,
                            title=_text(src.get("title")) or urlparse(url).netloc,
                            original_text=text_val,
                            origin="web",
                            ownership="research",
                            uri=url,
                            fetched_at=_text(src.get("fetched_at")) or _utc_now(),
                        )
                        fetched_refs.append({
                            "material_id": mat["material_id"],
                            "source_ref": f"src:{mat['material_id']}",
                            "url": url,
                            "title": mat["title"],
                            "sha256": mat["sha256"],
                            "excerpt": text_val[:600],
                        })
                elif isinstance(rres, dict) and "error" in rres:
                    errors.append({"query": safe_query, "reason": str(rres["error"])})

            if fetched_refs:
                self.store.save_session(session)

            return {
                "ok": bool(fetched_refs) or not errors,
                "sanitized_query": safe_query,
                "sources": fetched_refs,
                "errors": errors,
            }

        return {"ok": False, "error": f"unknown tool '{name}'"}

    def run_turn(
        self,
        draft_id: str,
        *,
        message: Optional[str] = None,
        answer_card: Optional[dict[str, Any]] = None,
        focused_judgment_id: Optional[str] = None,
        voice: Optional[dict[str, Any]] = None,
        retry_last_user_turn: bool = False,
    ) -> dict[str, Any]:
        """Run one persistent co-authoring turn (works cleanly from blank start & offline voice!)."""
        session = self.store.get_session(draft_id)
        if session is None:
            return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

        lang = _normalize_language(session.get("language"))
        zh = lang == "zh"
        session["pending_question_card"] = None

        # 1. Record incoming user message unless idempotently retrying an already-persisted pending user turn.
        existing_msgs = session.get("messages") or []
        can_reuse_last_user = bool(
            retry_last_user_turn
            and existing_msgs
            and existing_msgs[-1].get("role") == "user"
        )
        user_text = _text(message)
        voice_payload = voice if isinstance(voice, dict) else None
        if can_reuse_last_user:
            pass
        elif voice_payload is not None:
            raw_utterance = _text(voice_payload.get("raw_text")) or user_text
            if raw_utterance:
                polish_res = polish_asr_transcript(
                    raw_utterance,
                    complete=self.complete,
                    model=self.model,
                    lang=lang,
                )
                audio_id = _text(voice_payload.get("audio_id")) or None
                audio_url = _text(voice_payload.get("audio_url")) or (
                    f"/v1/kdna/studio/sessions/{draft_id}/audio/{audio_id}" if audio_id else None
                )
                duration_ms = voice_payload.get("duration_ms")
                voice_private = bool(
                    voice_payload.get("private") is True
                    or voice_payload.get("private_forging") is True
                    or voice_payload.get("privateForging") is True
                )
                if voice_private:
                    session["private_forging"] = True
                user_msg = _new_message(
                    "user",
                    polish_res["text"],
                    kind="voice",
                    raw_text=raw_utterance,
                    polished_text=polish_res.get("polished_text"),
                    polish_guard={
                        "applied": bool(polish_res.get("applied")),
                        "rejected": bool(polish_res.get("rejected")),
                        "length_ratio": polish_res.get("length_ratio", 1.0),
                    },
                    audio_id=audio_id,
                    audio_url=audio_url,
                    audio_duration_ms=int(duration_ms) if isinstance(duration_ms, (int, float)) else None,
                    private=voice_private,
                )
                session["messages"].append(user_msg)
                if not session.get("title"):
                    session["title"] = polish_res["text"].splitlines()[0][:48]
        elif isinstance(answer_card, dict) and _text(answer_card.get("choice")):
            # Legacy answer_card text passthrough (no A/B cards emitted anymore).
            choice = _text(answer_card.get("choice"))
            rationale = _text(answer_card.get("rationale"))
            parts = [p for p in (choice, rationale, user_text) if p]
            session["messages"].append(_new_message("user", "\n".join(parts)))
        elif user_text:
            session["messages"].append(_new_message("user", user_text))
            if not session.get("title"):
                session["title"] = user_text.splitlines()[0][:48]
        elif not session.get("messages"):
            # Blank start or material-seeded entry with no user turn yet -> seed opening prompt immediately.
            has_materials = bool(session.get("materials"))
            if has_materials:
                starter = (
                    "我已导入相关材料，请帮我提炼判断并问第一个最关键的问题。"
                    if zh
                    else "I have added materials. Please extract initial judgments and ask the single most important question."
                )
            else:
                starter = (
                    "我想开始共创这份判断文件，请直接问第一个关键取舍问题。"
                    if zh
                    else "Let's start co-creating this Judgment File. Please ask the first key trade-off question."
                )
            session["messages"].append(_new_message("user", starter))

        session = self.store.save_session(session)

        # 2. Honest offline / no-model fallback (never fabricate AI outputs!).
        if (self.complete is None and self.stream_complete is None) or not self.model:
            note = (
                "当前未配置可用的 AI 模型，已保存您的输入与草稿进度。请在设置中配置模型后继续共创，或直接手动编辑右侧判断卡片。"
                if zh
                else "No LLM is currently configured. Your message and draft are saved; configure a model in Settings to run AI co-authoring or edit judgment cards manually."
            )
            return {
                "ok": False,
                "code": "no_llm_configured",
                "error": "no_llm_configured",
                "source": "no_llm_configured",
                "note": note,
                "session": session,
                "pending_question_card": None,
                "tool_events": [],
            }

        # 3. Build multi-provider safe LLM conversation (tools ONLY, never tools + json_schema!).
        sys_prompt = _build_studio_system_prompt(session)
        if _text(focused_judgment_id):
            sys_prompt += f"\n\nUser is currently focused on judgment_id={_text(focused_judgment_id)}."
        llm_messages: list[dict[str, Any]] = [
            {"role": "system", "content": sys_prompt},
        ]
        for msg in (session.get("messages") or [])[-24:]:
            role = msg.get("role")
            if role in ("user", "assistant"):
                llm_messages.append({"role": role, "content": str(msg.get("text") or "")})

        tool_events: list[dict[str, Any]] = []
        proposed_judgments: list[dict[str, Any]] = []
        assistant_text = ""
        assistant_msg_id = f"msg-{uuid.uuid4().hex[:10]}"
        streamed_live = False

        for _step in range(MAX_AGENT_TOOL_STEPS):
            try:
                turn, did_stream = self._call_model_step(
                    llm_messages,
                    draft_id=draft_id,
                    message_id=assistant_msg_id,
                )
            except Exception as exc:  # noqa: BLE001
                # Return freshly persisted session so already-saved candidates from earlier steps are NEVER lost!
                persisted = self.store.get_session(draft_id) or session
                return {
                    "ok": False,
                    "code": "llm_call_failed",
                    "error": f"LLM call failed: {exc}",
                    "source": "error",
                    "session": persisted,
                    "tool_events": tool_events,
                    "proposed_judgments": proposed_judgments,
                }

            raw_text = _strip_reasoning_and_fences(getattr(turn, "text", None) or "")
            raw_calls = list(getattr(turn, "tool_calls", None) or [])

            if not raw_calls:
                assistant_text = raw_text
                streamed_live = did_stream
                break

            # Normalize tool arguments with 4-tier JSON/control-char recovery before wire replay & execution.
            parsed_calls: list[tuple[Any, str, dict[str, Any]]] = []
            for tc in raw_calls:
                tname = str(getattr(tc, "name", "") or "")
                raw_args = getattr(tc, "arguments", None)
                if isinstance(raw_args, dict):
                    targs = raw_args
                elif isinstance(raw_args, str):
                    recovered, _tier = parse_json_resilient(raw_args)
                    targs = recovered if isinstance(recovered, dict) else {}
                else:
                    targs = {}
                parsed_calls.append((tc, tname, targs))

            llm_messages.append({
                "role": "assistant",
                "content": raw_text or "",
                "tool_calls": [
                    {
                        "id": getattr(tc, "id", f"tc-{uuid.uuid4().hex[:8]}"),
                        "type": "function",
                        "function": {
                            "name": tname,
                            "arguments": json.dumps(targs, ensure_ascii=False),
                        },
                    }
                    for tc, tname, targs in parsed_calls
                ],
            })

            for tc, tname, targs in parsed_calls:
                label = _tool_label(tname, zh)
                start_ev = {"tool": tname, "status": "running", "label": label}
                self._emit("studio_tool_status", {"draft_id": draft_id, **start_ev})

                res = self._execute_tool(session, tname, targs, proposed_judgments)
                status = (
                    "blocked"
                    if res.get("error") in ("research_not_authorized", "query_blocked_private_content")
                    else ("done" if res.get("ok") else "error")
                )
                done_ev = {
                    "tool": tname,
                    "status": status,
                    "label": label,
                    "detail": res.get("error") or res.get("judgment_id") or "",
                }
                tool_events.append(done_ev)
                self._emit("studio_tool_status", {"draft_id": draft_id, **done_ev})

                llm_messages.append({
                    "role": "tool",
                    "tool_call_id": getattr(tc, "id", ""),
                    "name": tname,
                    "content": json.dumps(res, ensure_ascii=False),
                })

            # Refresh probe coverage into the system message for the next step so the model sees updated slots.
            llm_messages[0] = {"role": "system", "content": _build_studio_system_prompt(session)}

        if not assistant_text:
            coverage_after = compute_probe_coverage(session)
            np = coverage_after.get("next_probe")
            if proposed_judgments:
                if isinstance(np, dict):
                    assistant_text = (
                        f"已记下 {len(proposed_judgments)} 条候选。什么情况下你会踩刹车不按这条做？"
                        if zh
                        else f"Captured {len(proposed_judgments)} candidate(s). When would you hit the brakes on this?"
                    )
                else:
                    assistant_text = (
                        f"已记下 {len(proposed_judgments)} 条候选，可直接审阅或继续补充。"
                        if zh
                        else f"Captured {len(proposed_judgments)} candidate(s). Review them on the right or add another angle."
                    )
            else:
                assistant_text = (
                    "记下了。这类场景里你最常踩过的坑或底线是什么？"
                    if zh
                    else "Noted. What trade-off or hard boundary matters most here?"
                )

        # Enforce hard <= 60 Chinese char / max 1 open question discipline.
        assistant_text = enforce_concise_interview_reply(assistant_text, lang=lang)

        assistant_msg = _new_message(
            "assistant",
            assistant_text,
            kind="message",
            tool_events=tool_events,
        )
        assistant_msg["id"] = assistant_msg_id
        session["pending_question_card"] = None
        session["messages"].append(assistant_msg)
        saved = self.store.save_session(session)

        if not streamed_live:
            self._emit(
                "studio_token_delta",
                {"draft_id": draft_id, "message_id": assistant_msg["id"], "delta": assistant_text},
            )
        judgments = saved.get("judgments") or []
        adopted_count = sum(1 for j in judgments if j.get("adoption") in ("personal", "research"))
        self._emit(
            "studio_draft_updated",
            {
                "draft_id": draft_id,
                "updated_at": saved["updated_at"],
                "judgment_count": len(judgments),
                "adopted_count": adopted_count,
                "title": saved.get("title") or "",
                "probe_coverage": saved.get("probe_coverage"),
            },
        )

        return {
            "ok": True,
            "source": "llm",
            "session": saved,
            "assistant_message": assistant_msg,
            "pending_question_card": None,
            "tool_events": tool_events,
            "proposed_judgments": proposed_judgments,
            "probe_coverage": saved.get("probe_coverage"),
        }


# --------------------------------------------------------------------------- #
# Judgment Card Editing & Adoption
# --------------------------------------------------------------------------- #


def update_studio_judgment(
    store: CreationStudioStore,
    draft_id: str,
    judgment_id: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Update a Studio judgment card's fields or adoption state."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    jid = _text(judgment_id)
    target = next((j for j in (session.get("judgments") or []) if j.get("id") == jid), None)
    if target is None:
        return {"ok": False, "code": "KDNA_STUDIO_JUDGMENT_NOT_FOUND", "error": f"judgment '{jid}' not found"}

    content_modified = False
    if "adoption" in updates and updates["adoption"] is not None:
        adoption = _text(updates["adoption"])
        if adoption not in ADOPTION_STATES:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_INVALID_ADOPTION",
                "error": f"adoption must be one of {ADOPTION_STATES}",
            }
        target["adoption"] = adoption

    for field in ("focus", "statement", "applies_when", "boundaries"):
        if field in updates and updates[field] is not None:
            new_val = _text(updates[field])
            if new_val != target.get(field):
                target[field] = new_val
                content_modified = True

    if "form" in updates and updates["form"] is not None:
        form = _text(updates["form"])
        if form not in ("conclusion", "rule"):
            return {"ok": False, "code": "KDNA_AUTHORING_FORM_INVALID", "error": "form must be 'conclusion' or 'rule'"}
        if form != target.get("form"):
            target["form"] = form
            content_modified = True

    if "answer_kind" in updates and updates["answer_kind"] is not None:
        ak = _text(updates["answer_kind"])
        if ak not in DRAFT_ANSWER_KINDS:
            return {"ok": False, "code": "KDNA_AUTHORING_ANSWER_KIND_INVALID", "error": f"unsupported answer_kind '{ak}'"}
        if ak != target.get("answer_kind"):
            target["answer_kind"] = ak
            content_modified = True

    if "method" in updates:
        m = updates["method"]
        if isinstance(m, str):
            new_m = _normalize_method_arg(m, None)
        elif isinstance(m, dict):
            new_m = _normalize_method_arg(m.get("term"), m.get("roles"))
        else:
            new_m = "other"
        if new_m != target.get("method"):
            target["method"] = new_m
            content_modified = True

    if "reasons" in updates and updates["reasons"] is not None:
        new_r = _normalize_string_list(updates["reasons"])
        if new_r != target.get("reasons"):
            target["reasons"] = new_r
            content_modified = True

    if "exceptions" in updates and updates["exceptions"] is not None:
        new_e = _normalize_exceptions_arg(updates["exceptions"])
        if new_e != target.get("exceptions"):
            target["exceptions"] = new_e
            content_modified = True

    if "misuse" in updates and updates["misuse"] is not None:
        new_m = _normalize_string_list(updates["misuse"])
        if new_m != target.get("misuse"):
            target["misuse"] = new_m
            content_modified = True

    if "source_refs" in updates and updates["source_refs"] is not None:
        valid_source_ids = {str(s.get("id")) for s in (session.get("sources") or []) if isinstance(s, dict) and s.get("id")}
        new_sr = list(dict.fromkeys(r for r in _normalize_string_list(updates["source_refs"]) if r in valid_source_ids))
        if new_sr != target.get("source_refs"):
            target["source_refs"] = new_sr
            content_modified = True

    if "quotes" in updates and updates["quotes"] is not None:
        verified_quotes, quote_verified = verify_quotes(updates["quotes"], session)
        target["quotes"] = verified_quotes
        target["quote_verified"] = quote_verified
        content_modified = True

    if "example" in updates:
        raw_ex = updates["example"]
        new_ex = normalize_example_obj(raw_ex) if raw_ex is not None else None
        if new_ex != target.get("example"):
            if new_ex is not None:
                target["example"] = new_ex
            else:
                target.pop("example", None)
            content_modified = True

    if content_modified:
        target["untouched_from_source"] = False
        target["origin"] = "user_edited"

    saved = store.save_session(session)
    updated_j = next((j for j in saved["judgments"] if j.get("id") == jid), target)
    return {"ok": True, "judgment": updated_j, "session": saved}


# --------------------------------------------------------------------------- #
# Single-Source kdna.draft/1 Compilation, Preview & Publish
# --------------------------------------------------------------------------- #


def build_session_kdna_draft(
    session: dict[str, Any],
    *,
    include_pending_for_preview: bool = False,
    version_override: Optional[str] = None,
    now: Optional[str] = None,
) -> tuple[Optional[dict[str, Any]], list[str], Optional[dict[str, Any]]]:
    """Compile a Creation Studio session into a canonical ``kdna.draft/1`` JSON doc.

    Returns ``(draft_doc, warnings, error_dict)``.
    Protocol neutrality: ``asset.type`` is strictly ``"domain"``.
    """
    warnings: list[str] = []
    lang = _normalize_language(session.get("language"))
    zh = lang == "zh"
    all_judgments = [j for j in (session.get("judgments") or []) if isinstance(j, dict)]
    adopted = [j for j in all_judgments if j.get("adoption") in ("personal", "research")]

    if adopted:
        selected = adopted
        pending_count = sum(1 for j in all_judgments if j.get("adoption") == "pending")
        if include_pending_for_preview and pending_count:
            warnings.append(
                f"预览当前包含 {len(adopted)} 条已采纳判断；另有 {pending_count} 条待确认判断尚未纳入。"
                if zh
                else f"Preview includes {len(adopted)} adopted judgment(s); {pending_count} pending judgment(s) are not yet included."
            )
    elif include_pending_for_preview:
        selected = [j for j in all_judgments if j.get("adoption") != "set_aside"]
        if selected:
            warnings.append(
                "尚未采纳任何判断；当前预览暂使用待确认草稿，正式发布前需至少采纳 1 条判断。"
                if zh
                else "No judgment adopted yet; previewing pending drafts. Adopt at least 1 judgment before publishing."
            )
    else:
        return None, warnings, {
            "ok": False,
            "code": "KDNA_STUDIO_NO_ADOPTED_JUDGMENTS",
            "error": (
                "发布前请至少显式采纳 1 条判断（选择「个人采纳」或「调研采纳」）。"
                if zh
                else "At least 1 explicitly adopted judgment (personal or research) is required to publish."
            ),
        }

    if not selected:
        return None, warnings, {
            "ok": False,
            "code": "KDNA_STUDIO_NO_JUDGMENTS",
            "error": (
                "草稿中还没有可编译的判断，请先通过对话或手动添加至少 1 条判断。"
                if zh
                else "No judgments available to compile yet."
            ),
        }

    title = _text(session.get("title")) or _text(selected[0].get("focus")) or ("我的判断资产" if zh else "Judgment Asset")
    summary = _text(session.get("summary")) or title
    domain = _text(session.get("domain"))
    scope_text = summary if not domain or domain in summary else f"{domain}：{summary}" if zh else f"{domain}: {summary}"

    creator = _normalize_creator(session.get("creator"), lang)
    actors = [{"id": creator["id"], "name": creator["name"], "kind": creator["kind"]}]

    source_asset = session.get("source_asset") if isinstance(session.get("source_asset"), dict) else None
    if version_override:
        version, _ = _authoring.normalize_version(version_override)
    elif source_asset and source_asset.get("mode") == "revise" and _text(source_asset.get("next_version")):
        version, _ = _authoring.normalize_version(_text(source_asset.get("next_version")))
    else:
        version = "1.0.0"

    if source_asset and source_asset.get("mode") == "revise" and _text(source_asset.get("asset_id")):
        raw_id = _text(source_asset["asset_id"])
        slug = raw_id[len("asset:") :] if raw_id.startswith("asset:") else raw_id
    else:
        slug = _slugify_asset_id(title, str(session.get("draft_id") or "studio"))

    keywords = list(dict.fromkeys([k for k in ([domain] + list(session.get("keywords") or [])) if _text(k)]))
    epistemic_mode = _text(session.get("epistemic_mode"))
    if epistemic_mode not in ("interview", "works", "research"):
        epistemic_mode = "interview"

    asset_block: dict[str, Any] = {
        "id": slug,
        "type": "domain",  # Strict Core enum neutrality — never invent custom asset types.
        "title": title,
        "summary": summary,
        "language": lang,
        "version": version,
        "provenance_mode": epistemic_mode,
    }
    if keywords:
        asset_block["keywords"] = keywords
    if source_asset and source_asset.get("mode") == "derive" and _text(source_asset.get("asset_id")) and _text(source_asset.get("version")):
        asset_block["lineage"] = [{
            "source_asset_id": _text(source_asset["asset_id"]),
            "source_version": _text(source_asset["version"]),
            "relationship": "derived_from",
        }]

    # Map session sources to strict kdna.draft/1 allowed source keys.
    draft_sources: list[dict[str, Any]] = []
    valid_source_ids: set[str] = set()
    for src in session.get("sources") or []:
        if not isinstance(src, dict):
            continue
        sid = _text(src.get("id"))
        identity = _text(src.get("identity"))
        if not sid or not identity or sid in valid_source_ids:
            continue
        valid_source_ids.add(sid)
        sdoc: dict[str, Any] = {"id": sid, "identity": identity}
        if _text(src.get("title")):
            sdoc["title"] = _text(src.get("title"))
        if _text(src.get("uri")):
            sdoc["uri"] = _text(src.get("uri"))
        draft_sources.append(sdoc)

    draft_judgments: list[dict[str, Any]] = []
    for idx, j in enumerate(selected, start=1):
        jid = _text(j.get("id")) or f"j:{idx}"
        focus = _text(j.get("focus")) or f"Judgment {idx}"
        statement = _text(j.get("statement"))
        if not statement:
            continue
        form = _text(j.get("form")) or "conclusion"
        if form not in ("conclusion", "rule"):
            form = "conclusion"
        answer_kind = _text(j.get("answer_kind")) or ("guidance" if form == "rule" else "preference")
        if answer_kind not in DRAFT_ANSWER_KINDS:
            answer_kind = "other"
        applies_when = _text(j.get("applies_when")) or scope_text

        jdoc: dict[str, Any] = {
            "id": jid,
            "focus": focus,
            "form": form,
            "statement": statement,
            "applies_when": applies_when,
            "answer_kind": answer_kind,
        }
        if form == "rule":
            jdoc["formation_rule"] = statement
        if answer_kind == "other":
            jdoc["answer_other"] = _authoring._answer_other(lang)

        raw_method = j.get("method")
        if isinstance(raw_method, dict) and _text(raw_method.get("term")):
            jdoc["method"] = _normalize_method_arg(raw_method.get("term"), raw_method.get("roles"))
        elif isinstance(raw_method, str) and raw_method in ("feeling", "other"):
            jdoc["method"] = raw_method
        else:
            jdoc["method"] = "other"

        boundaries_str = _text(j.get("boundaries"))
        excs = _normalize_exceptions_arg(j.get("exceptions"))
        if boundaries_str:
            jdoc["boundaries"] = boundaries_str
            if excs:
                jdoc["exceptions"] = excs
        elif excs:
            # kdna.draft/1 requires a non-empty boundaries declaration when exceptions are present.
            jdoc["boundaries"] = (
                "默认仅适用于所述条件，以下例外情形按例外条款处理。"
                if zh
                else "Applies within stated scope subject to the declared exceptions."
            )
            jdoc["exceptions"] = excs

        misuse = _normalize_string_list(j.get("misuse"))
        if misuse:
            jdoc["misuse"] = misuse
        reasons = _normalize_string_list(j.get("reasons"))
        if reasons:
            jdoc["reasons"] = reasons
        srefs = list(dict.fromkeys(r for r in _normalize_string_list(j.get("source_refs")) if r in valid_source_ids))
        if srefs:
            jdoc["source_refs"] = srefs
        norm_ex = normalize_example_obj(j.get("example"))
        if norm_ex:
            jdoc["example"] = norm_ex

        draft_judgments.append(jdoc)

    if not draft_judgments:
        return None, warnings, {
            "ok": False,
            "code": "KDNA_STUDIO_NO_JUDGMENTS",
            "error": "at least one judgment with a non-empty statement is required",
        }

    compiled_jid_list = [j["id"] for j in draft_judgments]
    compiled_jid_set = set(compiled_jid_list)
    asset_tier = session.get("tier") if session.get("tier") in (1, 2, 3) else 1
    highest_q = _text(session.get("highest_question")) or draft_judgments[0]["focus"]
    asset_bounds = _text(session.get("asset_boundaries")) or None

    doc: dict[str, Any] = {
        "format": _authoring.DRAFT_FORMAT,
        "asset": asset_block,
        "scope": scope_text,
        "actors": actors,
        "creator": creator["id"],
        "highest_question": highest_q,
        "boundaries": asset_bounds,
        "judgments": draft_judgments,
    }
    if draft_sources:
        doc["sources"] = draft_sources
    worldview = _normalize_string_list(session.get("worldview"))
    if worldview:
        doc["worldview"] = worldview
    value_order = _normalize_string_list(session.get("value_order"))
    if value_order:
        doc["value_order"] = value_order
    # Tier 1 anti-bloat restraint (MP4): strictly omit reading_sections and relationships on Tier 1;
    # emit full hybrid-graph relationships + 1-to-1 partitioned sections on Tier 2 / Tier 3.
    if asset_tier >= 2:
        clean_rels = normalize_relationships(session.get("relationships"), compiled_jid_set, tier=asset_tier)
        if clean_rels:
            doc["relationships"] = clean_rels
        clean_secs = normalize_reading_sections(
            session.get("reading_sections"),
            compiled_jid_list,
            tier=asset_tier,
            lang=lang,
        )
        if clean_secs:
            doc["sections"] = clean_secs
    if now:
        doc["timestamp"] = _authoring._normalize_timestamp(now)

    return doc, warnings, None


def _extract_judgment_readable_fields(j: Optional[dict[str, Any]]) -> dict[str, str]:
    """Extract clean human-readable field text from a Core IR judgment node for field-level diffs."""
    if not isinstance(j, dict):
        return {}
    out: dict[str, str] = {}
    if _text(j.get("focus")):
        out["focus"] = _text(j.get("focus"))
    core_expr = j.get("core_expression") if isinstance(j.get("core_expression"), dict) else {}
    stmt = _text(core_expr.get("statement") or j.get("statement"))
    if stmt:
        out["statement"] = stmt
    scope = j.get("scope") if isinstance(j.get("scope"), dict) else {}
    if _text(scope.get("statement")):
        out["applies_when"] = _text(scope.get("statement"))
    bounds = j.get("boundaries")
    if isinstance(bounds, dict) and isinstance(bounds.get("value"), list):
        b_lines = [_text(x.get("statement")) for x in bounds["value"] if isinstance(x, dict) and _text(x.get("statement"))]
        if b_lines:
            out["boundaries"] = "；".join(b_lines)
    excs = j.get("exceptions")
    if isinstance(excs, dict) and isinstance(excs.get("value"), list):
        e_lines = [_text(x.get("statement") or x.get("when")) for x in excs["value"] if isinstance(x, dict) and _text(x.get("statement") or x.get("when"))]
        if e_lines:
            out["exceptions"] = "；".join(e_lines)
    misuse = j.get("misuse")
    if isinstance(misuse, dict) and isinstance(misuse.get("value"), list):
        m_lines = [_text(x.get("statement")) for x in misuse["value"] if isinstance(x, dict) and _text(x.get("statement"))]
        if m_lines:
            out["misuse"] = "；".join(m_lines)
    return out


def _summarize_diff(
    diff_result: dict[str, Any],
    *,
    base_judgments_by_id: Optional[dict[str, dict[str, Any]]] = None,
    new_judgments_by_id: Optional[dict[str, dict[str, Any]]] = None,
    pack_affected_by_change: Optional[list[Any]] = None,
) -> dict[str, Any]:
    """Produce a complete field-level summary from ``kdna diff --verbose --format json``."""
    raw = diff_result.get("diff") if isinstance(diff_result, dict) else None
    if not isinstance(raw, dict):
        return {"ok": False, "error": (diff_result or {}).get("error", "diff unavailable")}
    judgments = raw.get("judgments") if isinstance(raw.get("judgments"), dict) else {}
    added = judgments.get("added") if isinstance(judgments.get("added"), list) else []
    removed = judgments.get("removed") if isinstance(judgments.get("removed"), list) else []
    raw_changed = judgments.get("changed") if isinstance(judgments.get("changed"), list) else []

    enriched_changed: list[dict[str, Any]] = []
    for item in raw_changed:
        entry = dict(item) if isinstance(item, dict) else {"id": str(item)}
        jid = _text(entry.get("id") or entry.get("judgment_id"))
        old_j = (base_judgments_by_id or {}).get(jid)
        new_j = (new_judgments_by_id or {}).get(jid)
        old_fields = _extract_judgment_readable_fields(old_j)
        new_fields = _extract_judgment_readable_fields(new_j)
        field_diffs: list[dict[str, str]] = []
        for fkey in ("focus", "statement", "applies_when", "boundaries", "exceptions", "misuse"):
            before_v = old_fields.get(fkey, "")
            after_v = new_fields.get(fkey, "")
            if before_v != after_v:
                field_diffs.append({"field": fkey, "before": before_v, "after": after_v})
        if field_diffs:
            entry["field_diffs"] = field_diffs
            entry["fields"] = [fd["field"] for fd in field_diffs]
            if not _text(entry.get("before")):
                entry["before"] = field_diffs[0]["before"]
            if not _text(entry.get("after")):
                entry["after"] = field_diffs[0]["after"]
        if not _text(entry.get("focus")):
            entry["focus"] = new_fields.get("focus") or old_fields.get("focus") or jid
        enriched_changed.append(entry)

    if isinstance(judgments.get("unchanged_count"), int):
        unchanged_count = int(judgments["unchanged_count"])
    elif isinstance(judgments.get("unchanged"), list):
        unchanged_count = len(judgments["unchanged"])
    else:
        unchanged_count = 0

    raw_affected = raw.get("affected_by_change")
    affected_by_change: list[dict[str, Any]] = []
    for src_list in (raw_affected, pack_affected_by_change):
        if not isinstance(src_list, list):
            continue
        for aff in src_list:
            if isinstance(aff, dict):
                affected_by_change.append(dict(aff))
            elif isinstance(aff, str) and aff.strip():
                affected_by_change.append({"id": aff.strip()})
        if affected_by_change:
            break

    summary_block = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    return {
        "ok": True,
        "format": raw.get("format"),
        "left": raw.get("left"),
        "right": raw.get("right"),
        "summary": summary_block,
        "added_count": len(added),
        "removed_count": len(removed),
        "changed_count": len(enriched_changed),
        "unchanged_count": unchanged_count,
        "added": added,
        "removed": removed,
        "changed": enriched_changed,
        "affected_by_change": affected_by_change,
        "raw": raw,
    }


def _run_closure_smoke_check(kdna_path: Path) -> dict[str, Any]:
    """2-case honest closure smoke check against compiled Container 0.6.0 bytes."""
    # Case 1: Catalog admission read
    catalog_res = _native.read(str(kdna_path), mode="catalog")
    if not catalog_res.get("ok"):
        return {
            "ok": False,
            "cases_passed": 0,
            "cases_total": 2,
            "catalog": {"ok": False, "error": catalog_res.get("error") or catalog_res.get("status")},
            "exact_selection": {"ok": False, "skipped": True},
        }
    rows = catalog_res.get("catalog") or []
    asset_info = catalog_res.get("asset") or {}
    asset_id = _text(asset_info.get("asset_id"))
    asset_ver = _text(asset_info.get("asset_version") or asset_info.get("version"))
    first_jid = _text(rows[0].get("judgment_id")) if rows and isinstance(rows[0], dict) else ""

    if not asset_id or not asset_ver or not first_jid:
        return {
            "ok": False,
            "cases_passed": 1,
            "cases_total": 2,
            "catalog": {"ok": True, "judgment_count": len(rows)},
            "exact_selection": {"ok": False, "error": "missing catalog judgment coordinate"},
        }

    # Case 2: Exact-selection closure read on first judgment
    exact_res = _native.read(
        str(kdna_path),
        mode="exact_selection",
        selection={
            "asset_id": asset_id,
            "asset_version": asset_ver,
            "judgment_ids": [first_jid],
        },
    )
    closure = ((exact_res.get("envelope") or {}).get("content") or {}).get("closure") or []
    case2_ok = bool(exact_res.get("ok") and exact_res.get("status") == "ready" and len(closure) >= 1)
    return {
        "ok": case2_ok,
        "cases_passed": 2 if case2_ok else 1,
        "cases_total": 2,
        "catalog": {"ok": True, "status": catalog_res.get("status"), "judgment_count": len(rows)},
        "exact_selection": {
            "ok": case2_ok,
            "status": exact_res.get("status"),
            "judgment_id": first_jid,
            "closure_nodes": len(closure),
        },
    }


def _remap_boundary_declarer(
    boundaries_decl: Any,
    exceptions_decl: Any,
    actor_id: str,
) -> tuple[Any, Any]:
    """Ensure ``declared_by`` references an actor already present in ``payload.actors``."""
    b_copy = copy.deepcopy(boundaries_decl)
    e_copy = copy.deepcopy(exceptions_decl)
    if isinstance(b_copy, dict) and b_copy.get("state") == "provided":
        for item in b_copy.get("value") or []:
            if isinstance(item, dict) and item.get("declared_by"):
                item["declared_by"] = actor_id
    if isinstance(e_copy, dict) and e_copy.get("state") == "provided":
        for item in e_copy.get("value") or []:
            if not isinstance(item, dict):
                continue
            repl = (item.get("effect") or {}).get("replacement")
            if isinstance(repl, dict) and repl.get("declared_by"):
                repl["declared_by"] = actor_id
    return b_copy, e_copy


def _reconcile_core_expression_refs(judgment: dict[str, Any]) -> None:
    """Keep ``core_expression.qualification_refs`` consistent with current boundary/exception IDs.

    Container 0.6.0 assets (e.g., AIKDNA Whitepaper 2.2.2 and official exemplars) attach
    ``core_expression.qualification_refs`` entries pointing at judgment-level ``boundary:*`` /
    ``exception:*`` IDs. When a Studio edit replaces a judgment's boundaries or exceptions with
    newly compiled IDs, stale refs must be remapped to the replacement IDs (or dropped if cleared)
    so ``kdna-core`` never rejects the revised asset with ``READ_CORE_INVALID``.
    """
    ce = judgment.get("core_expression")
    if not isinstance(ce, dict):
        return
    qrefs = ce.get("qualification_refs")
    if not isinstance(qrefs, list) or not qrefs:
        return

    b_decl = judgment.get("boundaries")
    valid_b_ids: list[str] = []
    if isinstance(b_decl, dict) and b_decl.get("state") == "provided":
        for item in b_decl.get("value") or []:
            if isinstance(item, dict) and _text(item.get("id")):
                valid_b_ids.append(_text(item.get("id")))
    valid_b_set = set(valid_b_ids)

    e_decl = judgment.get("exceptions")
    valid_e_ids: list[str] = []
    if isinstance(e_decl, dict) and e_decl.get("state") == "provided":
        for item in e_decl.get("value") or []:
            if isinstance(item, dict) and _text(item.get("id")):
                valid_e_ids.append(_text(item.get("id")))
    valid_e_set = set(valid_e_ids)

    reconciled: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    replaced_b = False
    replaced_e = False

    def _add(kind: str, ref_id: str) -> None:
        key = (kind, ref_id)
        if ref_id and key not in seen:
            seen.add(key)
            reconciled.append({"kind": kind, "id": ref_id})

    for qr in qrefs:
        if not isinstance(qr, dict):
            continue
        kind = _text(qr.get("kind"))
        ref_id = _text(qr.get("id"))
        if kind == "boundary":
            if ref_id in valid_b_set:
                _add("boundary", ref_id)
            elif not replaced_b:
                replaced_b = True
                for nid in valid_b_ids:
                    _add("boundary", nid)
        elif kind == "exception":
            if ref_id in valid_e_set:
                _add("exception", ref_id)
            elif not replaced_e:
                replaced_e = True
                for nid in valid_e_ids:
                    _add("exception", nid)
        elif kind and ref_id:
            _add(kind, ref_id)

    ce["qualification_refs"] = reconciled


def _extract_asset_boundaries_text(payload: dict[str, Any], lang: str) -> str:
    """Extract asset-level ``payload.boundaries`` into the Studio display string."""
    ab_block = payload.get("boundaries")
    if isinstance(ab_block, dict) and ab_block.get("state") == "provided" and isinstance(ab_block.get("value"), list):
        ab_stmts = [
            _text(b.get("statement"))
            for b in ab_block["value"]
            if isinstance(b, dict) and _text(b.get("statement"))
        ]
        if ab_stmts:
            return ("；" if lang == "zh" else "; ").join(ab_stmts)
    return ""


def _normalize_studio_exceptions_for_diff(raw_excs: Any) -> list[dict[str, str]]:
    """Canonicalize Studio exception entries for lossless change detection."""
    out: list[dict[str, str]] = []
    for item in _normalize_exceptions_arg(raw_excs):
        if isinstance(item, dict):
            out.append({
                "when": _text(item.get("when")),
                "statement": _text(item.get("statement")),
                "then": _text(item.get("then")) or "waive",
                "replace_boundary": _text(item.get("replace_boundary")),
            })
    return out


def _extract_quote_strings(raw_quotes: Any) -> list[str]:
    """Normalize Studio ``quotes`` entries (either bare strings or ``verify_quotes`` dicts)."""
    if isinstance(raw_quotes, str) and raw_quotes.strip():
        return [raw_quotes.strip()]
    if not isinstance(raw_quotes, list):
        return []
    out: list[str] = []
    for item in raw_quotes:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            txt = _text(item.get("text") or item.get("quote"))
            if txt:
                out.append(txt)
    return list(dict.fromkeys(out))


def _apply_quotes_extension(judgment: dict[str, Any], jid: str, quotes: Any) -> bool:
    """Sync the non-critical ``kdna.studio.quotes/1`` extension on ``judgment``."""
    existing_exts = [
        ext for ext in (judgment.get("extensions") or [])
        if isinstance(ext, dict) and ext.get("definition") != STUDIO_QUOTES_EXTENSION_DEF
    ]
    new_ext = _encode_quotes_extension(jid, _extract_quote_strings(quotes))
    next_exts = [*existing_exts, new_ext] if new_ext is not None else existing_exts
    if (judgment.get("extensions") or []) != next_exts:
        judgment["extensions"] = next_exts
        return True
    return False


def _attach_quotes_to_compiled_kdna(
    kdna_path: Path,
    selected_judgments: list[dict[str, Any]],
    out_dir: Path,
) -> Path:
    """Attach verified Studio quotes onto a freshly compiled Container 0.6.0 file via source-pack."""
    quotes_by_jid = {
        _text(j.get("id")): _extract_quote_strings(j.get("quotes"))
        for j in selected_judgments
        if isinstance(j, dict) and _text(j.get("id")) and _extract_quote_strings(j.get("quotes"))
    }
    if not quotes_by_jid:
        return kdna_path
    expected_a = _sha256_bytes(kdna_path.read_bytes())
    opened = _native.source_open(str(kdna_path), expected_a)
    if not opened.get("ok"):
        return kdna_path
    edits = copy.deepcopy((opened.get("result") or {}).get("edits") or {})
    payload = edits.get("payload") or {}
    changed = False
    for raw_j in payload.get("judgments") or []:
        if not isinstance(raw_j, dict):
            continue
        jid = _text(raw_j.get("id"))
        if jid in quotes_by_jid and _apply_quotes_extension(raw_j, jid, quotes_by_jid[jid]):
            changed = True
    if not changed:
        return kdna_path
    edits_path = out_dir / "quotes-edits.json"
    packed_path = out_dir / "with-quotes.kdna"
    _authoring._write_private(edits_path, edits)
    packed = _native.source_pack(str(kdna_path), str(edits_path), expected_a, str(packed_path))
    if packed.get("ok") and packed_path.is_file():
        return packed_path
    return kdna_path


def _build_same_work_revision_file(
    session: dict[str, Any],
    *,
    library: KdnaLibrary,
    out_dir: Path,
    include_pending_for_preview: bool,
    source_passphrase: Optional[str] = None,
    revision_note: Optional[str] = None,
    version_override: Optional[str] = None,
    withdrawn_judgment_ids: Optional[list[str]] = None,
    replacement_limits: Optional[dict[str, dict[str, str]]] = None,
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Compile a same-work ``1.0.N`` revision via ``source-open`` + ``source-pack``.

    Preserves ``asset_id``, ``asset_uid``, ``judgment:<id>``, and EVERY untouched
    judgment byte-identically, while losslessly applying edits to ALL Studio fields
    (``boundaries``, ``exceptions``, ``misuse``, ``method``, ``source_refs``, ``quotes``,
    ``reasons``, ``replacement_limits``, and ``withdrawn_judgment_ids``).
    """
    source_asset = session.get("source_asset") or {}
    base_asset_id = _text(source_asset.get("asset_id"))
    base_version = _text(source_asset.get("version"))
    opened = _open_library_asset_for_studio(
        library,
        base_asset_id,
        base_version,
        passphrase=source_passphrase,
    )
    if not opened.get("ok"):
        return opened

    base_path: Path = opened["asset_path"]
    base_protected = bool(opened["protected"])
    base_edits = copy.deepcopy(opened["edits"])
    manifest = base_edits.get("manifest") or {}
    payload = base_edits.get("payload") or {}
    existing_list = [j for j in (payload.get("judgments") or []) if isinstance(j, dict) and j.get("id")]
    existing_by_id = {str(j["id"]): j for j in existing_list}

    next_version = opened["next_version"]
    if _text(version_override):
        try:
            norm_ver, _ = _authoring.normalize_version(_text(version_override))
            base_tuple = tuple(int(p) for p in base_version.split("."))
            new_tuple = tuple(int(p) for p in norm_ver.split("."))
            if new_tuple <= base_tuple:
                return {
                    "ok": False,
                    "code": "KDNA_REVISION_VERSION_NOT_NEW",
                    "error": f"revision version '{norm_ver}' must be greater than base '{base_version}'",
                }
            next_version = norm_ver
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "code": "KDNA_REVISION_VERSION_INVALID",
                "error": f"invalid revision version '{version_override}': {exc}",
            }

    explicit_withdrawals = {
        _text(jid)
        for jid in (withdrawn_judgment_ids or [])
        if _text(jid)
    }
    unknown_withdrawals = [jid for jid in explicit_withdrawals if jid not in existing_by_id]
    if unknown_withdrawals:
        return {
            "ok": False,
            "code": "KDNA_REVISION_WITHDRAWAL_UNKNOWN",
            "error": f"withdrawal ids not found in base version: {unknown_withdrawals}",
        }

    repl_map: dict[str, dict[str, str]] = {}
    if isinstance(replacement_limits, dict):
        for rjid, rval in replacement_limits.items():
            clean_jid = _text(rjid)
            if not clean_jid or not isinstance(rval, dict):
                continue
            scope_v = _text(rval.get("scope"))
            trigger_v = _text(rval.get("trigger"))
            limit_v = _text(rval.get("limit"))
            repl_v = _text(rval.get("replacement"))
            if not (scope_v and trigger_v and limit_v and repl_v):
                return {
                    "ok": False,
                    "code": "KDNA_AUTHORING_REPLACEMENT_LIMIT_INVALID",
                    "error": f"replacement_limit for '{clean_jid}' requires scope, trigger, limit, and replacement",
                }
            repl_map[clean_jid] = {
                "scope": scope_v,
                "trigger": trigger_v,
                "limit": limit_v,
                "replacement": repl_v,
            }

    lang = _normalize_language(session.get("language"))
    zh = lang == "zh"
    all_judgments = [j for j in (session.get("judgments") or []) if isinstance(j, dict)]
    if include_pending_for_preview:
        kept_studio = [
            j for j in all_judgments
            if j.get("adoption") != "set_aside" and _text(j.get("id")) not in explicit_withdrawals
        ]
    else:
        kept_studio = [
            j for j in all_judgments
            if j.get("adoption") in ("personal", "research") and _text(j.get("id")) not in explicit_withdrawals
        ]
        if not kept_studio:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_NO_ADOPTED_JUDGMENTS",
                "error": "at least 1 adopted judgment is required to publish a revision",
            }

    kept_ids = {str(j.get("id")) for j in kept_studio if _text(j.get("id"))}
    withdrawn_ids = [
        jid for jid in existing_by_id
        if jid not in kept_ids or jid in explicit_withdrawals
    ]

    # Compile ALL brand-new AND edited existing judgments through canonical kdna.draft/1 -> compile_draft
    # so boundaries, exceptions, misuse, method, reasons, conditions, sources, and source_uses are 100% lossless!
    to_compile_items = [
        j for j in kept_studio
        if (_text(j.get("id")) not in existing_by_id) or (not j.get("untouched_from_source"))
    ]
    compiled_by_id: dict[str, dict[str, Any]] = {}
    comp_payload: dict[str, Any] = {}
    if to_compile_items:
        temp_session = copy.deepcopy(session)
        # Merge base payload sources so existing source_refs resolve during compile_draft.
        merged_sources: list[dict[str, Any]] = []
        seen_src_ids: set[str] = set()
        for src in list(payload.get("sources") or []) + list(session.get("sources") or []):
            if not isinstance(src, dict):
                continue
            sid = _text(src.get("id"))
            ident = _text(src.get("identity")) or _text(src.get("name")) or sid
            if not sid or sid in seen_src_ids:
                continue
            seen_src_ids.add(sid)
            srec: dict[str, Any] = {"id": sid, "identity": ident}
            title_s = _text(src.get("title") or src.get("name"))
            if title_s:
                srec["title"] = title_s
            if _text(src.get("uri")):
                srec["uri"] = _text(src.get("uri"))
            merged_sources.append(srec)
        temp_session["sources"] = merged_sources
        temp_session["judgments"] = [{**j, "adoption": "personal"} for j in to_compile_items]
        temp_session["source_asset"] = None
        temp_draft, _, err = build_session_kdna_draft(
            temp_session,
            include_pending_for_preview=True,
            version_override=next_version,
            now=now,
        )
        if err or temp_draft is None:
            return err or {"ok": False, "code": "KDNA_STUDIO_COMPILE_FAILED", "error": "could not build revision judgment draft"}
        temp_draft_path = out_dir / "revision-judgments-draft.json"
        _authoring._write_private(temp_draft_path, temp_draft)
        comp = _native.compile_draft(str(temp_draft_path))
        if not comp.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_STUDIO_COMPILE_FAILED",
                "error": "failed to compile revised judgments via kdna.draft/1",
                "detail": {"compile": comp},
            }
        comp_payload = (comp.get("authored") or {}).get("payload") or {}
        for cj in comp_payload.get("judgments") or []:
            if isinstance(cj, dict) and cj.get("id"):
                compiled_by_id[str(cj["id"])] = cj

    base_actors = payload.setdefault("actors", [])
    base_actor_id = (
        _text(base_actors[0].get("id"))
        if base_actors and isinstance(base_actors[0], dict) and _text(base_actors[0].get("id"))
        else "actor:author"
    )
    if not base_actors:
        creator_meta = _normalize_creator(session.get("creator"), lang)
        base_actor_id = f"actor:{creator_meta['id']}" if not creator_meta["id"].startswith("actor:") else creator_meta["id"]
        base_actors.append({"id": base_actor_id, "kind": creator_meta["kind"], "name": creator_meta["name"]})

    # Merge any newly introduced sources into payload["sources"] (never clobber existing source objects).
    existing_source_ids = {str(s.get("id")) for s in (payload.get("sources") or []) if isinstance(s, dict) and s.get("id")}
    for csrc in comp_payload.get("sources") or []:
        if isinstance(csrc, dict) and _text(csrc.get("id")) and str(csrc["id"]) not in existing_source_ids:
            payload.setdefault("sources", []).append(copy.deepcopy(csrc))
            existing_source_ids.add(str(csrc["id"]))

    comp_conditions = [c for c in (comp_payload.get("conditions") or []) if isinstance(c, dict)]
    comp_reasons = [r for r in (comp_payload.get("reasons") or []) if isinstance(r, dict)]
    comp_source_uses = [su for su in (comp_payload.get("source_uses") or []) if isinstance(su, dict)]

    orig_studio_by_id = {
        sj["id"]: sj
        for sj in _studio_judgments_from_authored_payload(payload)
        if isinstance(sj, dict) and sj.get("id")
    }
    orig_asset_boundaries_text = _extract_asset_boundaries_text(payload, lang)

    final_judgments: list[dict[str, Any]] = []
    changed_ids: list[str] = []
    added_ids: list[str] = []
    preserved_ids: list[str] = []

    for j in kept_studio:
        jid = _text(j.get("id"))
        if jid in existing_by_id:
            if j.get("untouched_from_source") and jid not in repl_map:
                # BYTE-IDENTICAL preservation of untouched judgment!
                final_judgments.append(copy.deepcopy(existing_by_id[jid]))
                preserved_ids.append(jid)
                continue

            orig_card = orig_studio_by_id.get(jid) or {}
            issue = {
                "id": jid,
                "question": _text(j.get("focus")),
                "judgment": _text(j.get("statement")),
                "conditions": _text(j.get("applies_when")),
                "why": "; ".join(_normalize_string_list(j.get("reasons"))),
                "form": _text(j.get("form")),
                "answer_kind": _text(j.get("answer_kind")),
            }
            updated_j, did_change, _notes_list = _revision._update_existing(
                existing_by_id[jid], issue, language=lang
            )

            compiled_j = compiled_by_id.get(jid)
            if isinstance(compiled_j, dict):
                # 1. Boundaries & Exceptions: preserve original IDs/structures losslessly unless edited!
                boundaries_changed = _text(j.get("boundaries")) != _text(orig_card.get("boundaries"))
                exceptions_changed = (
                    _normalize_studio_exceptions_for_diff(j.get("exceptions"))
                    != _normalize_studio_exceptions_for_diff(orig_card.get("exceptions"))
                )
                if boundaries_changed or exceptions_changed:
                    remapped_b, remapped_e = _remap_boundary_declarer(
                        compiled_j.get("boundaries"),
                        compiled_j.get("exceptions"),
                        base_actor_id,
                    )
                    if updated_j.get("boundaries") != remapped_b:
                        updated_j["boundaries"] = remapped_b
                        did_change = True
                    if updated_j.get("exceptions") != remapped_e:
                        updated_j["exceptions"] = remapped_e
                        did_change = True
                    _reconcile_core_expression_refs(updated_j)

                    # Sync exception-owned conditions for this judgment (preserve formation_rule condition_refs).
                    kept_rule_cids = {
                        _text(ref.get("id"))
                        for ref in ((updated_j.get("formation_rule") or {}).get("condition_refs") or [])
                        if isinstance(ref, dict) and _text(ref.get("id"))
                    }
                    existing_conds = payload.get("conditions") or []
                    filtered_conds = [
                        c for c in existing_conds
                        if not (
                            isinstance(c, dict)
                            and isinstance(c.get("owner_ref"), dict)
                            and c["owner_ref"].get("kind") == "judgment"
                            and c["owner_ref"].get("id") == jid
                            and _text(c.get("id")) not in kept_rule_cids
                        )
                    ]
                    new_j_conds = [
                        copy.deepcopy(c) for c in comp_conditions
                        if isinstance(c.get("owner_ref"), dict)
                        and c["owner_ref"].get("kind") == "judgment"
                        and c["owner_ref"].get("id") == jid
                    ]
                    next_conds = filtered_conds + new_j_conds
                    if next_conds != existing_conds:
                        payload["conditions"] = next_conds
                        did_change = True

                # 2. Misuse (only overwrite if edited vs source)
                if _normalize_string_list(j.get("misuse")) != _normalize_string_list(orig_card.get("misuse")):
                    comp_misuse = copy.deepcopy(compiled_j.get("misuse"))
                    if comp_misuse is not None and updated_j.get("misuse") != comp_misuse:
                        updated_j["misuse"] = comp_misuse
                        did_change = True

                # 3. Method (only overwrite if edited vs source)
                method_changed = j.get("method") != orig_card.get("method")
                if method_changed:
                    comp_method = copy.deepcopy(compiled_j.get("method"))
                    if isinstance(comp_method, dict) and updated_j.get("method") != comp_method:
                        updated_j["method"] = comp_method
                        did_change = True

                # 4. Reasons (preserve original IDs & calibration roles unless reasons or method changed,
                # since reason.component_refs can bind to the judgment's method components)
                reasons_changed = _normalize_string_list(j.get("reasons")) != _normalize_string_list(orig_card.get("reasons"))
                if reasons_changed or method_changed:
                    new_j_reasons = [copy.deepcopy(r) for r in comp_reasons if r.get("judgment_ref") == jid]
                    existing_reasons = payload.get("reasons") or []
                    filtered_reasons = [
                        r for r in existing_reasons
                        if not (isinstance(r, dict) and r.get("judgment_ref") == jid)
                    ]
                    next_reasons = filtered_reasons + new_j_reasons
                    new_reason_refs = [str(r["id"]) for r in new_j_reasons if r.get("id")]
                    if next_reasons != existing_reasons or (updated_j.get("reason_refs") or []) != new_reason_refs:
                        payload["reasons"] = next_reasons
                        updated_j["reason_refs"] = new_reason_refs
                        did_change = True

                # 5. Source refs (preserve original source_uses unless edited vs source)
                if _normalize_string_list(j.get("source_refs")) != _normalize_string_list(orig_card.get("source_refs")):
                    new_j_uses = [
                        copy.deepcopy(su) for su in comp_source_uses
                        if su.get("target_kind") == "judgment" and su.get("target_ref") == jid
                    ]
                    existing_uses = payload.get("source_uses") or []
                    filtered_uses = [
                        su for su in existing_uses
                        if not (isinstance(su, dict) and su.get("target_kind") == "judgment" and su.get("target_ref") == jid)
                    ]
                    next_uses = filtered_uses + new_j_uses
                    if next_uses != existing_uses:
                        payload["source_uses"] = next_uses
                        did_change = True

            # 6. Quotes (non-critical Core 0.6.0 extension kdna.studio.quotes/1)
            if _apply_quotes_extension(updated_j, jid, j.get("quotes")):
                did_change = True

            # 7. Explicit replacement_limit override from SavePanel (Studio mode)
            if jid in repl_map:
                rvals = repl_map[jid]
                if isinstance(updated_j.get("scope"), dict):
                    updated_j["scope"]["statement"] = rvals["scope"]
                else:
                    updated_j["scope"] = {"statement": rvals["scope"]}
                repl_declarer = dict(_authoring._REPLACEMENT_DECLARER)
                if not any(isinstance(a, dict) and a.get("id") == repl_declarer["id"] for a in base_actors):
                    base_actors.append(repl_declarer)
                r_boundary, r_exc, r_cond = _authoring._replacement_records(
                    jid,
                    {
                        "trigger": rvals["trigger"],
                        "limit": rvals["limit"],
                        "replacement": rvals["replacement"],
                    },
                )
                kept_rule_cids = {
                    _text(ref.get("id"))
                    for ref in ((updated_j.get("formation_rule") or {}).get("condition_refs") or [])
                    if isinstance(ref, dict) and _text(ref.get("id"))
                }
                payload["conditions"] = [
                    c for c in (payload.get("conditions") or [])
                    if not (
                        isinstance(c, dict)
                        and isinstance(c.get("owner_ref"), dict)
                        and c["owner_ref"].get("kind") == "judgment"
                        and c["owner_ref"].get("id") == jid
                        and _text(c.get("id")) not in kept_rule_cids
                    )
                ] + [r_cond]
                updated_j["boundaries"] = {"state": "provided", "value": [r_boundary]}
                updated_j["exceptions"] = {"state": "provided", "value": [r_exc]}
                _reconcile_core_expression_refs(updated_j)
                did_change = True

            if did_change:
                changed_ids.append(jid)
            else:
                preserved_ids.append(jid)
            final_judgments.append(updated_j)
        elif jid in compiled_by_id:
            new_j = copy.deepcopy(compiled_by_id[jid])
            new_j["boundaries"], new_j["exceptions"] = _remap_boundary_declarer(
                new_j.get("boundaries"),
                new_j.get("exceptions"),
                base_actor_id,
            )
            _apply_quotes_extension(new_j, jid, j.get("quotes"))
            # Carry over conditions, reasons, and source_uses generated for this new judgment.
            existing_cond_ids = {c.get("id") for c in (payload.get("conditions") or []) if isinstance(c, dict)}
            for cond in comp_conditions:
                if (
                    isinstance(cond.get("owner_ref"), dict)
                    and cond["owner_ref"].get("id") == jid
                    and cond.get("id") not in existing_cond_ids
                ):
                    payload.setdefault("conditions", []).append(copy.deepcopy(cond))
                    existing_cond_ids.add(cond.get("id"))
            existing_reason_ids = {r.get("id") for r in (payload.get("reasons") or []) if isinstance(r, dict)}
            for r in comp_reasons:
                if r.get("judgment_ref") == jid and r.get("id") not in existing_reason_ids:
                    payload.setdefault("reasons", []).append(copy.deepcopy(r))
                    existing_reason_ids.add(r.get("id"))
            existing_su_ids = {su.get("id") for su in (payload.get("source_uses") or []) if isinstance(su, dict)}
            for su in comp_source_uses:
                if su.get("target_ref") == jid and su.get("id") not in existing_su_ids:
                    payload.setdefault("source_uses", []).append(copy.deepcopy(su))
                    existing_su_ids.add(su.get("id"))
            final_judgments.append(new_j)
            added_ids.append(jid)
            changed_ids.append(jid)

    if not final_judgments:
        return {"ok": False, "code": "KDNA_STUDIO_NO_JUDGMENTS", "error": "revision must keep at least one judgment"}

    base_identity = dict(payload.get("asset") or {})
    payload["judgments"] = final_judgments
    payload["reading_order"] = [j["id"] for j in final_judgments]

    # M2 Hybrid Graph preservation/update on same-work revision:
    # highest_question, asset_boundaries, worldview, value_order, relationships, reading_sections, examples
    final_jid_list = [j["id"] for j in final_judgments]
    final_jid_set = set(final_jid_list)
    rev_tier = session.get("tier") if session.get("tier") in (1, 2, 3) else 1
    if _text(session.get("highest_question")):
        payload["highest_question"] = {"state": "provided", "value": _text(session["highest_question"])}
    if _text(session.get("asset_boundaries")) != orig_asset_boundaries_text:
        if _text(session.get("asset_boundaries")):
            payload["boundaries"] = {
                "state": "provided",
                "value": [
                    {
                        "id": "boundary:asset:1",
                        "effect": "limit",
                        "statement": _text(session["asset_boundaries"]),
                        "declared_by": base_actor_id,
                        "applies_to": {"kind": "asset"},
                        "exception_refs": [],
                    }
                ],
            }
        else:
            payload["boundaries"] = {"state": "none", "value": None}
    rev_wv = _normalize_string_list(session.get("worldview"))
    rev_vo = _normalize_string_list(session.get("value_order"))
    if rev_wv or rev_vo:
        existing_sd = [
            sd for sd in (payload.get("shared_declarations") or [])
            if isinstance(sd, dict) and sd.get("kind") not in (
                ({"worldview"} if rev_wv else set()) | ({"value_order"} if rev_vo else set())
            )
        ]
        if rev_wv:
            existing_sd.append({
                "id": "shared:worldview",
                "kind": "worldview",
                "name": "共同认识" if zh else "Worldview",
                "subject": {"actor_ids": [base_actor_id], "statement": manifest.get("title") or base_asset_id},
                "applies_to": {"kind": "asset"},
                "value": rev_wv,
            })
        if rev_vo:
            existing_sd.append({
                "id": "shared:value-order",
                "kind": "value_order",
                "name": "取舍优先序" if zh else "Value Order",
                "subject": {"actor_ids": [base_actor_id], "statement": manifest.get("title") or base_asset_id},
                "applies_to": {"kind": "asset"},
                "value": rev_vo,
            })
        payload["shared_declarations"] = existing_sd
    if rev_tier <= 1:
        # Downgrading to Tier 1 or keeping Tier 1 restraint must actively clear stale graph edges & sections
        payload["relationships"] = []
        if isinstance(payload.get("extensions"), list):
            payload["extensions"] = [
                ext for ext in payload["extensions"]
                if not (isinstance(ext, dict) and ext.get("definition") == "kdna.reading-sections/1")
            ]
    else:
        clean_rels = normalize_relationships(session.get("relationships"), final_jid_set, tier=rev_tier)
        payload["relationships"] = (
            _authoring._compile_relationships(clean_rels, final_jid_set) if clean_rels else []
        )
        clean_secs = normalize_reading_sections(
            session.get("reading_sections"),
            final_jid_list,
            tier=rev_tier,
            lang=lang,
        )
        non_sec_exts = [
            ext for ext in (payload.get("extensions") or [])
            if not (isinstance(ext, dict) and ext.get("definition") == "kdna.reading-sections/1")
        ]
        if clean_secs:
            sec_exts, sec_order, sec_ordered_js = _authoring._compile_reading_sections(
                clean_secs, final_judgments, lang
            )
            payload["judgments"] = sec_ordered_js
            payload["reading_order"] = sec_order
            payload["extensions"] = non_sec_exts + sec_exts
        else:
            payload["extensions"] = non_sec_exts
    # Sync per-judgment examples compiled via temp draft
    comp_examples = comp_payload.get("examples") or []
    if comp_examples:
        existing_ex = [
            ex for ex in (payload.get("examples") or [])
            if isinstance(ex, dict)
            and not any(r in compiled_by_id for r in (ex.get("judgment_refs") or []))
        ]
        valid_comp_ex = [
            copy.deepcopy(ex) for ex in comp_examples
            if isinstance(ex, dict)
            and all(r in final_jid_set for r in (ex.get("judgment_refs") or []))
        ]
        payload["examples"] = existing_ex + valid_comp_ex

    forms = [j.get("form") for j in payload["judgments"]]
    if all(f == "conclusion" for f in forms):
        payload["asset_capability"] = "asserted_answers"
    elif all(f == "rule" for f in forms):
        payload["asset_capability"] = "result_forming_rules"
    else:
        payload["asset_capability"] = "mixed"

    if withdrawn_ids:
        try:
            _revision._prune_withdrawal(
                payload,
                manifest,
                existing_by_id,
                withdrawn_ids,
                lambda v: _revision._open_historical_version(library, base_asset_id, v),
            )
        except _revision.RevisionError as exc:
            return exc.as_dict()

    timestamp = _authoring._normalize_timestamp(now)
    payload["asset"]["asset_version"] = next_version
    payload["asset"]["judgment_version"] = next_version
    if _text(session.get("title")):
        manifest["title"] = _text(session.get("title"))
    if _text(session.get("summary")):
        manifest["summary"] = _text(session.get("summary"))
        payload["scope"] = {**(payload.get("scope") or {}), "statement": _text(session.get("summary"))}
    manifest["version"] = next_version
    manifest["judgment_version"] = next_version
    manifest["updated_at"] = timestamp

    history = manifest.get("history")
    if not isinstance(history, dict):
        history = {"coverage": "complete", "statement": "Initial authored asset.", "entries": []}
        manifest["history"] = history
    entries = history.setdefault("entries", [])
    affected = [{"kind": "judgment", "id": jid} for jid in changed_ids]
    affected.extend({"kind": "judgment", "id": jid, "asset": base_identity} for jid in withdrawn_ids)
    if not affected:
        affected = [{"kind": "asset", "id": manifest["asset_uid"]}]
    entries.append({
        "id": f"revision:{base_asset_id}:{next_version}",
        "version": next_version,
        "judgment_version": next_version,
        "at": timestamp,
        "summary": _text(revision_note) or (
            f"在创作工坊中修订至 v{next_version}。" if zh else f"Revised to v{next_version} in Creation Studio."
        ),
        "affected_refs": affected,
        "actor_refs": [],
    })

    # For protected base, unprotect into out_dir to run source-pack & diff cleanly.
    pack_base = base_path
    if base_protected:
        pack_base = out_dir / "base-unlocked.kdna"
        unprot = _native.unprotect(str(base_path), str(pack_base), passphrase=source_passphrase)
        if not unprot.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_STUDIO_UNLOCK_FAILED",
                "error": "failed to unlock protected base asset for revision",
                "detail": {"unprotect": unprot},
            }

    expected_a = _sha256_bytes(pack_base.read_bytes())
    edits_path = out_dir / "revision-edits.json"
    out_path = out_dir / "revised.kdna"
    _authoring._write_private(edits_path, {"manifest": manifest, "payload": payload})
    packed = _native.source_pack(str(pack_base), str(edits_path), expected_a, str(out_path))
    if not packed.get("ok") or not out_path.is_file():
        return {
            "ok": False,
            "code": "KDNA_STUDIO_REVISION_PACK_FAILED",
            "error": "native source-pack failed for same-work revision",
            "detail": {"source_pack": packed},
        }

    diff_raw = _native.diff(str(pack_base), str(out_path), verbose=True)
    new_judgments_by_id = {
        str(j.get("id")): j
        for j in (payload.get("judgments") or [])
        if isinstance(j, dict) and _text(j.get("id"))
    }
    pack_affected = packed.get("affected_by_change") or (packed.get("result") or {}).get("affected_by_change")
    return {
        "ok": True,
        "output_path": out_path,
        "asset_id": base_asset_id,
        "base_version": base_version,
        "version": next_version,
        "diff": diff_raw.get("diff") if diff_raw.get("ok") else None,
        "diff_summary": _summarize_diff(
            diff_raw,
            base_judgments_by_id=existing_by_id,
            new_judgments_by_id=new_judgments_by_id,
            pack_affected_by_change=pack_affected if isinstance(pack_affected, list) else None,
        ),
        "preserved_judgment_ids": preserved_ids,
        "changed_judgment_ids": changed_ids,
        "added_judgment_ids": added_ids,
        "withdrawn_judgment_ids": withdrawn_ids,
        "warnings": [],
    }


def compile_preview_kdna(
    store: CreationStudioStore,
    draft_id: str,
    *,
    library: Optional[KdnaLibrary] = None,
    source_passphrase: Optional[str] = None,
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Compile session to temporary Container 0.6.0 ``.kdna`` bytes + diagnostics + diff."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    source_asset = session.get("source_asset") if isinstance(session.get("source_asset"), dict) else None
    is_same_work_revision = bool(source_asset and source_asset.get("mode") == "revise" and _text(source_asset.get("asset_id")))

    with tempfile.TemporaryDirectory(prefix="kdna-studio-preview-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        base_dir = Path(tmpdir)
        warnings: list[str] = []
        errors: list[str] = []
        diff_summary: Optional[dict[str, Any]] = None
        validate_input_res: Optional[dict[str, Any]] = None

        if is_same_work_revision:
            rev = _build_same_work_revision_file(
                session,
                library=library or KdnaLibrary(),
                out_dir=base_dir,
                include_pending_for_preview=True,
                source_passphrase=source_passphrase,
                now=now,
            )
            if not rev.get("ok"):
                return rev
            out_path = rev["output_path"]
            asset_id = rev["asset_id"]
            version = rev["version"]
            diff_summary = rev["diff_summary"]
            warnings.extend(rev.get("warnings") or [])
        else:
            draft_doc, build_warnings, build_err = build_session_kdna_draft(
                session,
                include_pending_for_preview=True,
                now=now,
            )
            warnings.extend(build_warnings)
            if build_err or draft_doc is None:
                return build_err or {"ok": False, "code": "KDNA_STUDIO_DRAFT_INVALID", "error": "could not build draft"}

            draft_path = base_dir / "draft.json"
            out_path = base_dir / "preview.kdna"
            _authoring._write_private(draft_path, draft_doc)

            # Stage 1: validate-input
            validate_input_res = _native.validate_input(str(draft_path))
            if not validate_input_res.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_VALIDATE_INPUT_FAILED",
                    "error": "kdna.draft/1 validate-input rejected the draft",
                    "diagnostics": {"validate_input": validate_input_res, "warnings": warnings, "errors": ["validate-input failed"]},
                }

            # Stage 2: create --draft
            created = _native.create(str(draft_path), str(out_path), draft=True)
            if not created.get("ok") or not out_path.is_file():
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_CREATE_FAILED",
                    "error": "native kdna create --draft failed",
                    "diagnostics": {
                        "validate_input": validate_input_res,
                        "create": created,
                        "warnings": warnings,
                        "errors": ["create --draft failed"],
                    },
                }
            asset_slug = _text((draft_doc.get("asset") or {}).get("id"))
            asset_id = f"asset:{asset_slug}" if asset_slug and not asset_slug.startswith("asset:") else asset_slug
            version = _text((draft_doc.get("asset") or {}).get("version")) or "1.0.0"

        # Stage 3: validate --system
        val_sys = _native.validate(str(out_path), system=True)
        if not val_sys.get("ok"):
            errors.append("validate --system reported errors")
        sys_block = val_sys.get("system") if isinstance(val_sys.get("system"), dict) else {}
        for w in sys_block.get("warnings") or []:
            if isinstance(w, dict) and _text(w.get("message")):
                warnings.append(_text(w.get("message")))
            elif isinstance(w, str) and w.strip():
                warnings.append(w.strip())

        # Stage 4: review
        rev_res = _native.review(str(out_path), format="json")

        # Stage 5: 2-case honest closure smoke check
        closure_smoke = _run_closure_smoke_check(out_path)
        if not closure_smoke.get("ok"):
            errors.append("closure smoke check failed")

        raw_bytes = out_path.read_bytes()
        sha = _sha256_bytes(raw_bytes)
        safe_slug = _authoring._slug(asset_id.replace("asset:", ""), "preview")
        filename = f"{safe_slug}-{version}.kdna"

        raw_advisories: list[dict[str, Any]] = []
        if isinstance(validate_input_res, dict):
            res_obj = validate_input_res.get("result") if isinstance(validate_input_res.get("result"), dict) else {}
            adv = validate_input_res.get("advisories") or res_obj.get("advisories") or []
            if isinstance(adv, list):
                raw_advisories = [a for a in adv if isinstance(a, dict)]
        health_metrics = compute_asset_health_metrics(
            session,
            compiled_kdna_path=out_path,
            validate_input_advisories=raw_advisories,
        )

        return {
            "ok": bool(val_sys.get("ok") and closure_smoke.get("ok")),
            "bytes": raw_bytes,
            "bytes_b64": base64.b64encode(raw_bytes).decode("ascii"),
            "filename": filename,
            "sha256": sha,
            "byte_size": len(raw_bytes),
            "asset_id": asset_id,
            "version": version,
            "health_metrics": health_metrics,
            "diagnostics": {
                "validate_input": validate_input_res,
                "validate_system": {
                    "ok": val_sys.get("ok"),
                    "status": val_sys.get("status"),
                    "diagnostics": val_sys.get("diagnostics") or [],
                    "system": val_sys.get("system"),
                },
                "review": rev_res.get("review") if rev_res.get("ok") else None,
                "closure_smoke": closure_smoke,
                "warnings": warnings,
                "errors": errors,
            },
            "diff_summary": diff_summary,
        }


def publish_session(
    store: CreationStudioStore,
    draft_id: str,
    *,
    library: Optional[KdnaLibrary] = None,
    protect_password: Optional[str] = None,
    confirm_diff: bool = False,
    source_passphrase: Optional[str] = None,
    revision_note: Optional[str] = None,
    version_override: Optional[str] = None,
    withdrawn_judgment_ids: Optional[list[str]] = None,
    replacement_limits: Optional[dict[str, dict[str, str]]] = None,
    now: Optional[str] = None,
    on_library_changed: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Publish a Creation Studio session as a verified Container 0.6.0 asset in ``~/kdna-library``."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    # Gate strictly on >= 1 explicitly adopted judgment.
    adopted = [
        j for j in (session.get("judgments") or [])
        if isinstance(j, dict) and j.get("adoption") in ("personal", "research")
    ]
    if not adopted:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_NO_ADOPTED_JUDGMENTS",
            "error": "at least 1 explicitly adopted judgment (personal or research) is required before publishing",
        }

    if protect_password is not None:
        if not isinstance(protect_password, str) or len(protect_password) < 8 or "\x00" in protect_password:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_PROTECT_PASSWORD_INVALID",
                "error": "protect_password must be a string of at least 8 characters without NUL bytes",
            }

    lib = library or KdnaLibrary()
    source_asset = session.get("source_asset") if isinstance(session.get("source_asset"), dict) else None
    is_same_work_revision = bool(source_asset and source_asset.get("mode") == "revise" and _text(source_asset.get("asset_id")))
    # Also support revising a previously published Studio asset directly from SavePanel.
    published_prev = session.get("published_asset") if isinstance(session.get("published_asset"), dict) else None
    if not is_same_work_revision and published_prev and _text(published_prev.get("asset_id")) and _text(published_prev.get("version")):
        if version_override or withdrawn_judgment_ids or replacement_limits or confirm_diff:
            session = copy.deepcopy(session)
            session["source_asset"] = {
                "asset_id": _text(published_prev["asset_id"]),
                "version": _text(published_prev["version"]),
                "title": _text(session.get("title")),
                "mode": "revise",
            }
            is_same_work_revision = True

    allow_disk_staging = should_allow_disk_staging(
        session,
        protect_password=protect_password,
        source_passphrase=source_passphrase,
    )
    if not allow_disk_staging:
        precheck_uid = _text(session.get("vault_uid")) or derive_asset_uid(
            _text((source_asset or {}).get("asset_id")) or _text((published_prev or {}).get("asset_id")) or None,
            draft_id,
        )
        # Fail closed BEFORE any compilation or library mutation if plaintext staging exists on disk.
        MasterVaultManager(allow_disk_staging=False).assert_no_plaintext_staging(precheck_uid)

    with tempfile.TemporaryDirectory(prefix="kdna-studio-publish-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        base_dir = Path(tmpdir)
        diff_obj: Optional[dict[str, Any]] = None
        diff_summary: Optional[dict[str, Any]] = None
        install_source = "work-authoring"

        if is_same_work_revision:
            install_source = "work-revision"
            rev = _build_same_work_revision_file(
                session,
                library=lib,
                out_dir=base_dir,
                include_pending_for_preview=False,
                source_passphrase=source_passphrase,
                revision_note=revision_note,
                version_override=version_override,
                withdrawn_judgment_ids=withdrawn_judgment_ids,
                replacement_limits=replacement_limits,
                now=now,
            )
            if not rev.get("ok"):
                return rev
            out_path = rev["output_path"]
            asset_id = rev["asset_id"]
            version = rev["version"]
            diff_obj = rev.get("diff")
            diff_summary = rev.get("diff_summary")
        else:
            draft_doc, _warnings, build_err = build_session_kdna_draft(
                session,
                include_pending_for_preview=False,
                version_override=version_override,
                now=now,
            )
            if build_err or draft_doc is None:
                return build_err or {"ok": False, "code": "KDNA_STUDIO_DRAFT_INVALID", "error": "invalid draft"}

            # Disambiguate slug cleanly if a different asset already owns asset:<slug>@1.0.0.
            asset_slug = _text((draft_doc.get("asset") or {}).get("id"))
            candidate_aid = f"asset:{asset_slug}" if asset_slug and not asset_slug.startswith("asset:") else asset_slug
            candidate_ver = _text((draft_doc.get("asset") or {}).get("version")) or "1.0.0"
            if candidate_aid and lib.entry(candidate_aid, candidate_ver).get("ok"):
                suffix = _authoring._slug(draft_id[-8:], uuid.uuid4().hex[:6])
                new_slug = f"{asset_slug[:48]}-{suffix}"
                draft_doc["asset"]["id"] = new_slug
                asset_slug = new_slug

            draft_path = base_dir / "draft.json"
            out_path = base_dir / "published.kdna"
            _authoring._write_private(draft_path, draft_doc)

            val_in = _native.validate_input(str(draft_path))
            if not val_in.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_VALIDATE_INPUT_FAILED",
                    "error": "kdna.draft/1 validate-input failed before publish",
                    "detail": {"validate_input": val_in},
                }

            created = _native.create(str(draft_path), str(out_path), draft=True)
            if not created.get("ok") or not out_path.is_file():
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_CREATE_FAILED",
                    "error": "native create --draft failed during publish",
                    "detail": {"create": created},
                }
            # Preserve literal quotes natively inside the published Container 0.6.0 file too.
            out_path = _attach_quotes_to_compiled_kdna(out_path, adopted, base_dir)
            asset_id = f"asset:{asset_slug}" if asset_slug and not asset_slug.startswith("asset:") else asset_slug
            version = candidate_ver

        # Verify compiled output before touching library!
        val_sys = _native.validate(str(out_path), system=True)
        if not val_sys.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_STUDIO_VALIDATE_FAILED",
                "error": "compiled asset failed kdna validate --system",
                "detail": {"validate": val_sys},
            }
        smoke = _run_closure_smoke_check(out_path)
        if not smoke.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_STUDIO_SMOKE_CHECK_FAILED",
                "error": "compiled asset failed honest closure smoke check",
                "detail": {"closure_smoke": smoke},
            }

        is_protected = False
        final_vault_uid_preinstall = _text(session.get("vault_uid")) or derive_asset_uid(asset_id, draft_id)
        if not allow_disk_staging or bool(protect_password) or is_privacy_namespace(asset_id):
            # Fail closed BEFORE mutating KdnaLibrary on disk if plaintext staging exists under the final asset UID!
            MasterVaultManager(allow_disk_staging=False).assert_no_plaintext_staging(final_vault_uid_preinstall)
        if protect_password:
            protected_path = base_dir / "published-protected.kdna"
            prot_res = _native.protect(str(out_path), str(protected_path), passphrase=protect_password)
            if not prot_res.get("ok") or not protected_path.is_file():
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_PROTECT_FAILED",
                    "error": "RFC-0018 AEAD password protection failed",
                    "detail": {"protect": prot_res},
                }
            # Offline readback verification with the passphrase!
            readback = _native.read(str(protected_path), mode="catalog", passphrase=protect_password)
            if not readback.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_PROTECT_VERIFY_FAILED",
                    "error": "protected asset failed offline readback verification",
                    "detail": {"readback": readback},
                }
            outer_manifest = _native_manifest(protected_path)
            installed = lib.install_protected(
                str(protected_path),
                manifest=outer_manifest,
                read_result=readback,
                source="work-protected",
                visibility="visible",
                index_title=_text(session.get("title")) or asset_id,
                index_summary=_text(session.get("summary")),
                index_domain=_text(session.get("domain")),
                index_keywords=list(session.get("keywords") or []),
                slots=[{"index": 0, "slot": "user", "kdf_profile": "scrypt-sha256"}],
            )
            if not installed.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_INSTALL_FAILED",
                    "error": installed.get("error") or "failed to install protected asset",
                    "detail": {"install": installed},
                }
            final_sha = _sha256_bytes(protected_path.read_bytes())
            entry = installed.get("entry") or {}
            is_protected = True
        else:
            installed = lib.install(str(out_path), source=install_source, validator="native")
            if not installed.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_STUDIO_INSTALL_FAILED",
                    "error": installed.get("error") or "failed to install asset to library",
                    "detail": {"install": installed},
                }
            final_sha = _sha256_bytes(out_path.read_bytes())
            entry = installed.get("entry") or {}

    published_meta = {
        "asset_id": entry.get("asset_id") or asset_id,
        "version": entry.get("version") or version,
        "sha256": final_sha,
        "file": entry.get("file"),
        "protected": is_protected,
        "published_at": _utc_now(),
    }

    # Persistent local Master Vault (NEVER deleted after publish for unprotected sessions!).
    # Under private/locked/protected forging (`allow_disk_staging=False` or `is_protected=True`),
    # NEVER persist plaintext audio, `sources/*.txt`, `staging/raw_claims.jsonl`, or `releases/*.draft.json`.
    vault_uid = _text(session.get("vault_uid")) or derive_asset_uid(published_meta["asset_id"], draft_id)
    effective_vault_persist = bool(allow_disk_staging and not is_protected)
    vault_rec: dict[str, Any]
    if effective_vault_persist:
        vault_mgr = MasterVaultManager(allow_disk_staging=True)
        release_draft_doc, _rw, _rerr = build_session_kdna_draft(
            session,
            include_pending_for_preview=False,
            version_override=published_meta["version"],
            now=now,
        )
        vault_mgr.ensure_vault(
            vault_uid,
            asset_id=published_meta["asset_id"],
            title=_text(session.get("title")) or _text(entry.get("title")),
            domain=_text(session.get("domain")),
            language=_normalize_language(session.get("language")),
            tier=session.get("tier") if session.get("tier") in (1, 2, 3) else 1,
            draft_id=draft_id,
            now=now,
        )
        try:
            vault_mgr.archive_audio_from_dir(vault_uid, store.audio_dir(draft_id), now=now)
        except ValueError:
            pass
        vault_mgr.archive_sources(vault_uid, session.get("materials") or [], now=now)
        vault_rec = vault_mgr.record_release(
            vault_uid,
            version=published_meta["version"],
            draft_doc=release_draft_doc,
            asset_id=published_meta["asset_id"],
            sha256=final_sha,
            file_rel=entry.get("file"),
            session=session,
            now=now,
        )
        published_meta["vault_uid"] = vault_rec["asset_uid"]
        published_meta["vault_dir"] = vault_rec["vault_dir"]
        published_meta["disk_staging_disabled"] = False
        session["vault_uid"] = vault_rec["asset_uid"]
    else:
        MasterVaultManager(allow_disk_staging=False).assert_no_plaintext_staging(vault_uid)
        session["private_forging"] = True
        _clear_ephemeral_claims(store, draft_id)
        _clear_ephemeral_audio(store, draft_id)
        try:
            adir = store.audio_dir(draft_id)
            if adir.is_dir():
                shutil.rmtree(adir, ignore_errors=True)
        except (ValueError, OSError):
            pass
        vault_rec = {
            "asset_uid": None,
            "vault_dir": None,
            "release_draft_file": None,
            "disk_staging_disabled": True,
        }
        published_meta["vault_uid"] = None
        published_meta["vault_dir"] = None
        published_meta["disk_staging_disabled"] = True
    session["published_asset"] = published_meta
    saved = store.save_session(session)

    if callable(on_library_changed):
        try:
            on_library_changed({
                "reason": "studio_publish",
                "asset_id": published_meta["asset_id"],
                "version": published_meta["version"],
                "protected": is_protected,
            })
        except Exception:  # noqa: BLE001
            pass

    return {
        "ok": True,
        "asset_id": published_meta["asset_id"],
        "version": published_meta["version"],
        "sha256": final_sha,
        "file": entry.get("file"),
        "library_root": str(lib.root),
        "vault_uid": vault_rec["asset_uid"],
        "vault_dir": vault_rec["vault_dir"],
        "release_draft_file": vault_rec.get("release_draft_file"),
        "disk_staging_disabled": not effective_vault_persist,
        "entry": entry,
        "library_entry": entry,
        "diff": diff_obj,
        "diff_summary": diff_summary,
        "protected": is_protected,
        "confirm_diff": bool(confirm_diff),
        "session": saved,
    }


def format_work_session_transcript(record: Any) -> Optional[dict[str, str]]:
    """Extract a clean transcript (user turns, corrections, assistant deliverables) from a Work SessionRecord."""
    if record is None:
        return None
    title = _text(getattr(record, "title", None) or (record.get("title") if isinstance(record, dict) else ""))
    sid = _text(getattr(record, "session_id", None) or (record.get("session_id") if isinstance(record, dict) else ""))
    messages = getattr(record, "messages", None)
    if messages is None and isinstance(record, dict):
        messages = record.get("messages")
    if not isinstance(messages, list) or not messages:
        return None

    lines: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = _text(msg.get("role"))
        if role not in ("user", "assistant"):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            parts = [
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") in ("text", "input_text", "output_text")
            ]
            text_val = "\n".join(p.strip() for p in parts if p.strip())
        else:
            text_val = str(content or "").strip()
        if not text_val:
            continue
        speaker = "User" if role == "user" else "Assistant"
        lines.append(f"[{speaker}]\n{text_val}")
    if not lines:
        return None
    return {
        "session_id": sid,
        "title": title or f"Work session {sid}",
        "transcript": "\n\n".join(lines),
    }


# --------------------------------------------------------------------------- #
# M2 Facade: Git/PR/ADR & Feedback Ingest, Map-Reduce, Stage A/B, Master Vault
# --------------------------------------------------------------------------- #


def ingest_git_materials(
    store: CreationStudioStore,
    draft_id: str,
    repo_path: str | Path,
    *,
    include_commits: bool = True,
    include_prs: bool = True,
    include_adrs: bool = True,
    max_commits: int = 40,
) -> dict[str, Any]:
    """Extract local Git Commits / PR Reviews / ADRs (read-only) and ingest into a Studio session."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    extracted = extract_git_repo_corpus(
        repo_path,
        include_commits=include_commits,
        include_prs=include_prs,
        include_adrs=include_adrs,
        max_commits=max_commits,
    )
    if not extracted.get("ok"):
        return extracted

    added: list[dict[str, Any]] = []
    for item in extracted.get("items") or []:
        if not _text(item.get("text")):
            continue
        mat = _append_material_to_session(
            session,
            title=_text(item.get("title")) or "Git corpus",
            original_text=str(item["text"]),
            origin=_text(item.get("origin")) or "git_commit",
            ownership="works",
            authority_rank=int(item.get("authority_rank") or 3),
            local_path=_text(item.get("local_path")) or None,
        )
        added.append(mat)

    if not added:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_NO_GIT_CORPUS",
            "error": "no readable commits, PR notes, or ADR markdown files found in repository",
        }
    saved = store.save_session(session)
    return {
        "ok": True,
        "repo_name": extracted.get("repo_name"),
        "counts": extracted.get("counts"),
        "materials": added,
        "session": saved,
    }


def ingest_feedback_materials(
    store: CreationStudioStore,
    draft_id: str,
    *,
    proposal_ids: Optional[list[str]] = None,
    asset_id: Optional[str] = None,
) -> dict[str, Any]:
    """Import persisted user corrections from ``kdna_feedback_loop.py`` as Rank 1 material units."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    if is_privacy_namespace(asset_id):
        session["private_forging"] = True

    extracted = extract_feedback_history_corpus(
        store.state_dir,
        proposal_ids=proposal_ids,
        asset_id=asset_id,
    )
    added: list[dict[str, Any]] = []
    existing_digests = {_text(m.get("sha256")) for m in (session.get("materials") or []) if isinstance(m, dict)}
    for item in extracted.get("items") or []:
        body = _text(item.get("text"))
        if not body:
            continue
        digest = _sha256_text(body)
        if digest in existing_digests:
            continue
        mat = _append_material_to_session(
            session,
            title=_text(item.get("title")) or "现场纠偏",
            original_text=body,
            origin="feedback",
            ownership="works",
            authority_rank=AUTHORITY_RANK_FEEDBACK,
        )
        item_aid = _text(item.get("asset_id"))
        if item_aid:
            mat["asset_id"] = item_aid
            if is_privacy_namespace(item_aid):
                session["private_forging"] = True
        added.append(mat)
        existing_digests.add(digest)

    saved = store.save_session(session)
    return {
        "ok": True,
        "imported_count": len(added),
        "materials": added,
        "session": saved,
    }


def run_studio_map_reduce(
    store: CreationStudioStore,
    draft_id: str,
    *,
    complete: Optional[Callable[..., Any]] = None,
    model: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Run or resume conditional on-device concurrent Map-Reduce over a Studio session's corpus."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    allow_disk_staging = should_allow_disk_staging(session)
    vault_mgr = MasterVaultManager(allow_disk_staging=allow_disk_staging)
    vault_uid = _text(session.get("vault_uid")) or derive_asset_uid(
        _text((session.get("source_asset") or {}).get("asset_id")) or None,
        draft_id,
    )
    if not allow_disk_staging:
        cached = _get_ephemeral_claims(store, draft_id)
        if cached:
            vault_mgr.append_raw_claims(vault_uid, cached, allow_disk_staging=False)
    else:
        session["vault_uid"] = vault_uid
    res = run_map_reduce_corpus(
        session,
        vault=vault_mgr,
        asset_uid=vault_uid,
        complete=complete,
        model=model,
        parse_json_fn=parse_json_resilient,
        force=force,
        allow_disk_staging=allow_disk_staging,
    )
    if not allow_disk_staging:
        _set_ephemeral_claims(store, draft_id, vault_mgr.read_raw_claims(vault_uid, allow_disk_staging=False))
    saved = store.save_session(session)
    return {**res, "vault_uid": vault_uid if allow_disk_staging else None, "session": saved}


def generate_stage_a(
    store: CreationStudioStore,
    draft_id: str,
    *,
    complete: Optional[Callable[..., Any]] = None,
    model: str = "",
    force_map_reduce: bool = False,
) -> dict[str, Any]:
    """Generate Stage A Topic Blueprint (auto-running concurrent Map-Reduce if >12K chars or >=5 files)."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    allow_disk_staging = should_allow_disk_staging(session)
    vault_mgr = MasterVaultManager(allow_disk_staging=allow_disk_staging)
    vault_uid = _text(session.get("vault_uid")) or derive_asset_uid(
        _text((session.get("source_asset") or {}).get("asset_id")) or None,
        draft_id,
    )
    if not allow_disk_staging:
        cached = _get_ephemeral_claims(store, draft_id)
        if cached:
            vault_mgr.append_raw_claims(vault_uid, cached, allow_disk_staging=False)
    else:
        session["vault_uid"] = vault_uid

    mr_trigger = should_run_map_reduce(session)
    has_materials_no_judgments = bool(session.get("materials")) and not bool(session.get("judgments"))
    mr_meta = run_map_reduce_corpus(
        session,
        vault=vault_mgr,
        asset_uid=vault_uid,
        complete=complete,
        model=model,
        parse_json_fn=parse_json_resilient,
        force=bool(force_map_reduce or mr_trigger["should_run"] or has_materials_no_judgments),
        allow_disk_staging=allow_disk_staging,
    )
    if not allow_disk_staging:
        _set_ephemeral_claims(store, draft_id, vault_mgr.read_raw_claims(vault_uid, allow_disk_staging=False))
    bp = build_stage_a_blueprint(
        session,
        reduced_topics=mr_meta.get("topics") or [],
        map_reduce_meta=mr_meta,
    )
    session["stage_a_blueprint"] = bp
    session["stage"] = "stage_a"
    session["tier"] = bp["selected_tier"]
    saved = store.save_session(session)
    return {
        "ok": True,
        "blueprint": bp,
        "map_reduce": {
            "ran": mr_meta.get("ran", False),
            "total_claims": mr_meta.get("total_claims", 0),
            "conflicts_resolved": mr_meta.get("conflicts_resolved", 0),
            "resumed_material_count": mr_meta.get("resumed_material_count", 0),
            "disk_staging_disabled": bool(mr_meta.get("disk_staging_disabled", not allow_disk_staging)),
            "trigger": mr_meta.get("trigger"),
        },
        "vault_uid": vault_uid if allow_disk_staging else None,
        "session": saved,
    }


def patch_stage_a(
    store: CreationStudioStore,
    draft_id: str,
    *,
    topics: Optional[list[dict[str, Any]]] = None,
    delete_topic_ids: Optional[list[str]] = None,
    merge_topic_ids: Optional[list[str]] = None,
    merged_focus: Optional[str] = None,
    merged_stance: Optional[str] = None,
    selected_tier: Optional[int] = None,
    highest_question: Optional[str] = None,
    asset_boundaries: Optional[str] = None,
) -> dict[str, Any]:
    """Edit, delete, or merge Stage A blueprint topics and Tier 1/2/3 setting."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    current_bp = session.get("stage_a_blueprint")
    if not isinstance(current_bp, dict):
        current_bp = build_stage_a_blueprint(session)
    updated_bp = apply_stage_a_patch(
        current_bp,
        topics=topics,
        delete_topic_ids=delete_topic_ids,
        merge_topic_ids=merge_topic_ids,
        merged_focus=merged_focus,
        merged_stance=merged_stance,
        selected_tier=selected_tier,
        highest_question=highest_question,
        asset_boundaries=asset_boundaries,
        lang=_normalize_language(session.get("language")),
    )
    session["stage_a_blueprint"] = updated_bp
    if updated_bp.get("selected_tier") in (1, 2, 3):
        session["tier"] = int(updated_bp["selected_tier"])
    if _text(updated_bp.get("highest_question")):
        session["highest_question"] = _text(updated_bp["highest_question"])
    if updated_bp.get("asset_boundaries") is not None:
        session["asset_boundaries"] = _text(updated_bp.get("asset_boundaries"))
    saved = store.save_session(session)
    return {"ok": True, "blueprint": updated_bp, "session": saved}


def lock_stage_a(
    store: CreationStudioStore,
    draft_id: str,
    *,
    complete: Optional[Callable[..., Any]] = None,
    model: str = "",
    auto_ready_clear: bool = False,
) -> dict[str, Any]:
    """Lock Stage A blueprint -> expand into full judgments + Tier-aware 0.6.0 graph -> run Stage B triage."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    vault_uid = _text(session.get("vault_uid"))
    allow_disk_staging = should_allow_disk_staging(session)
    if not allow_disk_staging:
        check_uid = vault_uid or derive_asset_uid(
            _text((session.get("source_asset") or {}).get("asset_id")) or None,
            draft_id,
        )
        # Fail closed BEFORE running any LLM expansion or mutating session state.
        MasterVaultManager(allow_disk_staging=False).assert_no_plaintext_staging(check_uid)
    expand_locked_stage_a_into_session(
        session,
        complete=complete,
        model=model,
        parse_json_fn=parse_json_resilient,
    )
    if allow_disk_staging:
        raw_claims = MasterVaultManager().read_raw_claims(vault_uid) if vault_uid else []
    else:
        raw_claims = _get_ephemeral_claims(store, draft_id)
    triage = compute_stage_b_triage(
        session,
        build_draft_fn=build_session_kdna_draft,
        raw_claims=raw_claims,
        auto_ready_clear=auto_ready_clear,
    )
    saved = store.save_session(session)
    return {
        "ok": True,
        "blueprint": saved.get("stage_a_blueprint"),
        "triage": triage,
        "session": saved,
    }


def run_stage_b_triage(
    store: CreationStudioStore,
    draft_id: str,
    *,
    auto_ready_clear: bool = False,
) -> dict[str, Any]:
    """Run Stage B 100% quote check + KDNA CLI validate-input & validate --system + exception split."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    vault_uid = _text(session.get("vault_uid"))
    allow_disk_staging = should_allow_disk_staging(session)
    if allow_disk_staging:
        raw_claims = MasterVaultManager().read_raw_claims(vault_uid) if vault_uid else []
    else:
        check_uid = vault_uid or derive_asset_uid(
            _text((session.get("source_asset") or {}).get("asset_id")) or None,
            draft_id,
        )
        MasterVaultManager(allow_disk_staging=False).assert_no_plaintext_staging(check_uid)
        raw_claims = _get_ephemeral_claims(store, draft_id)
    triage = compute_stage_b_triage(
        session,
        build_draft_fn=build_session_kdna_draft,
        raw_claims=raw_claims,
        auto_ready_clear=auto_ready_clear,
    )
    session["stage"] = "stage_b"
    saved = store.save_session(session)
    return {"ok": True, "triage": triage, "session": saved}


def update_session_graph(
    store: CreationStudioStore,
    draft_id: str,
    *,
    tier: Optional[int] = None,
    highest_question: Optional[str] = None,
    asset_boundaries: Optional[str] = None,
    worldview: Optional[list[str]] = None,
    value_order: Optional[list[str]] = None,
    relationships: Optional[list[dict[str, Any]]] = None,
    reading_sections: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Directly edit hybrid-graph structure (Tier 1/2/3, worldview, value_order, relationships, sections)."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    cur_tier = int(tier) if tier in (1, 2, 3) else int(session.get("tier") or 1)
    session["tier"] = cur_tier
    if highest_question is not None:
        session["highest_question"] = _text(highest_question)[:300]
    if asset_boundaries is not None:
        session["asset_boundaries"] = _text(asset_boundaries)[:800]
    if worldview is not None:
        session["worldview"] = _normalize_string_list(worldview)[:8]
    if value_order is not None:
        session["value_order"] = _normalize_string_list(value_order)[:8]

    active_jids = [
        str(j.get("id"))
        for j in (session.get("judgments") or [])
        if isinstance(j, dict) and j.get("adoption") != "set_aside" and _text(j.get("id"))
    ]
    active_jid_set = set(active_jids)
    lang = _normalize_language(session.get("language"))

    if cur_tier <= 1:
        # Enforce Tier 1 restraint cleanly when user downgrades back to Tier 1
        session["relationships"] = []
        session["reading_sections"] = []
    else:
        if relationships is not None:
            session["relationships"] = normalize_relationships(relationships, active_jid_set, tier=cur_tier)
        if reading_sections is not None:
            session["reading_sections"] = normalize_reading_sections(
                reading_sections, active_jids, tier=cur_tier, lang=lang
            )

    saved = store.save_session(session)
    return {"ok": True, "session": saved}


def iterate_from_vault(
    store: CreationStudioStore,
    asset_uid: str,
    *,
    library: Optional[KdnaLibrary] = None,
    source_passphrase: Optional[str] = None,
    private_forging: bool = False,
) -> dict[str, Any]:
    """One-click load a persistent Master Vault into a fresh Studio revision session (v0.1.0 -> v0.2.0)."""
    vault_mgr = MasterVaultManager()
    proj = vault_mgr.read_project(asset_uid)
    if not proj:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_VAULT_NOT_FOUND",
            "error": f"Master Vault '{asset_uid}' was not found",
        }
    asset_id = _text(proj.get("asset_id"))
    is_private_iter = bool(private_forging) or bool(_text(source_passphrase)) or is_privacy_namespace(asset_id)
    lib = library or KdnaLibrary()
    if asset_id and lib.entry(asset_id, _text(proj.get("current_version")) or None).get("ok"):
        res = create_studio_session(
            store,
            starting_path="revise_or_derive",
            epistemic_mode="works",
            title=_text(proj.get("title")),
            domain=_text(proj.get("domain")),
            language=_text(proj.get("language")) or "zh",
            source_asset_id=asset_id,
            source_asset_version=_text(proj.get("current_version")) or None,
            source_passphrase=source_passphrase,
            revision_mode="revise",
            library=lib,
            private_forging=is_private_iter,
        )
        return res

    # Fallback: reconstruct directly from latest release draft + archived vault sources/audio if library entry absent
    if is_private_iter:
        # Fail closed if plaintext vault artifacts exist when iterating under a private/passphrase context!
        MasterVaultManager(allow_disk_staging=False).assert_no_plaintext_staging(asset_uid)
    res = create_studio_session(
        store,
        starting_path="materials",
        epistemic_mode="works",
        title=_text(proj.get("title")),
        domain=_text(proj.get("domain")),
        language=_text(proj.get("language")) or "zh",
        library=lib,
        private_forging=is_private_iter,
    )
    if not res.get("ok"):
        return res
    session = res["session"]
    draft_id = session["draft_id"]
    if not is_private_iter:
        session["vault_uid"] = proj["asset_uid"]
    session["tier"] = int(proj.get("tier") or 1)
    struct = proj.get("structure") if isinstance(proj.get("structure"), dict) else {}
    for k in ("highest_question", "asset_boundaries", "worldview", "value_order", "relationships", "reading_sections", "keywords", "summary"):
        if struct.get(k):
            session[k] = copy.deepcopy(struct[k])
    rel_draft = vault_mgr.read_release_draft(asset_uid)
    if isinstance(rel_draft, dict):
        for j in rel_draft.get("judgments") or []:
            if isinstance(j, dict) and _text(j.get("statement")):
                session["judgments"].append({
                    "id": _text(j.get("id")) or f"j:{len(session['judgments']) + 1}",
                    "focus": _text(j.get("focus")),
                    "statement": _text(j.get("statement")),
                    "form": _text(j.get("form")) or "conclusion",
                    "answer_kind": _text(j.get("answer_kind")) or "guidance",
                    "method": j.get("method") or "other",
                    "reasons": _normalize_string_list(j.get("reasons")),
                    "applies_when": _text(j.get("applies_when")),
                    "boundaries": _text(j.get("boundaries")),
                    "exceptions": _normalize_exceptions_arg(j.get("exceptions")),
                    "misuse": _normalize_string_list(j.get("misuse")),
                    "source_refs": _normalize_string_list(j.get("source_refs")),
                    "quotes": [],
                    "quote_verified": True,
                    "adoption": "personal",
                    "origin": "source_asset",
                })
    if not is_private_iter:
        for am in vault_mgr.load_archived_materials(asset_uid):
            if _text(am.get("original_text")):
                _append_material_to_session(
                    session,
                    title=_text(am.get("title")) or _text(am.get("unit_id")),
                    original_text=str(am["original_text"]),
                    origin=_text(am.get("origin")) or "paste",
                    ownership=_text(am.get("ownership")) or "works",
                    uri=_text(am.get("uri")) or None,
                    authority_rank=int(am.get("authority_rank") or 3),
                    local_path=_text(am.get("original_path")) or None,
                )
        vault_mgr.restore_audio_to_dir(asset_uid, store.audio_dir(draft_id))
        for vh in proj.get("voice_history") or []:
            if isinstance(vh, dict) and _text(vh.get("audio_id")) and _text(vh.get("text")):
                aid_clip = _text(vh["audio_id"])
                session["messages"].append(
                    _new_message(
                        "user",
                        _text(vh["text"]),
                        kind="voice",
                        raw_text=_text(vh.get("raw_text")) or _text(vh["text"]),
                        audio_id=aid_clip,
                        audio_url=f"/v1/kdna/studio/sessions/{draft_id}/audio/{aid_clip}",
                        audio_duration_ms=vh.get("audio_duration_ms"),
                    )
                )
    saved = store.save_session(session)
    return {"ok": True, "session": saved}


# --------------------------------------------------------------------------- #
# M3 Facade: 4-Metric Deterministic Health Meter & Real KDNA CLI Sandbox A/B
# --------------------------------------------------------------------------- #


def get_studio_health(
    store: CreationStudioStore,
    draft_id: str,
    *,
    library: Optional[KdnaLibrary] = None,
    source_passphrase: Optional[str] = None,
    probe_cli: bool = True,
) -> dict[str, Any]:
    """Compute 4 deterministic brake health metrics (including CLI floor_bytes) + 3 exam questions."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    questions = suggest_sandbox_questions(session)
    if probe_cli and any(
        isinstance(j, dict) and j.get("adoption") != "set_aside" and _text(j.get("statement"))
        for j in (session.get("judgments") or [])
    ):
        preview = compile_preview_kdna(
            store,
            draft_id,
            library=library,
            source_passphrase=source_passphrase,
        )
        if preview.get("ok") and isinstance(preview.get("health_metrics"), dict):
            return {
                "ok": True,
                "health_metrics": preview["health_metrics"],
                "suggested_questions": questions,
            }

    return {
        "ok": True,
        "health_metrics": compute_asset_health_metrics(session),
        "suggested_questions": questions,
    }


def run_studio_sandbox_ab(
    store: CreationStudioStore,
    draft_id: str,
    *,
    prompt: Optional[str] = None,
    case_kind: str = "custom",
    local_file_path: Optional[str] = None,
    complete: Optional[CompleteFn] = None,
    model: str = "",
    library: Optional[KdnaLibrary] = None,
    source_passphrase: Optional[str] = None,
) -> dict[str, Any]:
    """Compile the draft to a real Container 0.6.0 .kdna and execute Bare vs New .kdna A/B via KDNA CLI."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

    clean_prompt = _text(prompt)
    resolved_kind = _text(case_kind) or "custom"
    if not clean_prompt:
        suggested = suggest_sandbox_questions(session)
        picked = next((q for q in suggested if q["kind"] == resolved_kind), None) or (suggested[0] if suggested else None)
        if not picked:
            return {
                "ok": False,
                "code": "KDNA_SANDBOX_PROMPT_REQUIRED",
                "error": "Add at least one judgment or supply a test prompt before running Sandbox A/B",
            }
        clean_prompt = picked["prompt"]
        resolved_kind = picked["kind"]

    file_excerpt = ""
    if _text(local_file_path):
        fpath = Path(_text(local_file_path)).expanduser()
        if not fpath.is_file():
            return {
                "ok": False,
                "code": "KDNA_SANDBOX_FILE_NOT_FOUND",
                "error": f"local file not found: {local_file_path}",
            }
        ext_res = extract_text_from_file(fpath)
        if isinstance(ext_res, tuple) and ext_res:
            file_excerpt = _text(ext_res[0])[:4000]
        elif isinstance(ext_res, dict) and ext_res.get("ok"):
            file_excerpt = _text(ext_res.get("text"))[:4000]

    preview = compile_preview_kdna(
        store,
        draft_id,
        library=library,
        source_passphrase=source_passphrase,
    )
    if not preview.get("ok") or not isinstance(preview.get("bytes"), (bytes, bytearray)):
        return {
            "ok": False,
            "code": preview.get("code") or "KDNA_SANDBOX_COMPILE_FAILED",
            "error": preview.get("error") or "could not compile Container 0.6.0 preview for Sandbox A/B",
            "diagnostics": preview.get("diagnostics"),
        }

    with tempfile.TemporaryDirectory(prefix="kdna-sandbox-ab-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        kdna_path = Path(tmpdir) / (preview.get("filename") or "sandbox.kdna")
        kdna_path.write_bytes(bytes(preview["bytes"]))
        os.chmod(kdna_path, 0o600)

        return run_sandbox_ab(
            session,
            compiled_kdna_path=kdna_path,
            asset_id=_text(preview.get("asset_id")),
            version=_text(preview.get("version")) or "1.0.0",
            sha256=_text(preview.get("sha256")),
            byte_size=int(preview.get("byte_size") or len(preview["bytes"])),
            prompt=clean_prompt,
            case_kind=resolved_kind,
            local_file_excerpt=file_excerpt,
            complete=complete,
            model=model,
        )


def writeback_sandbox_counterexample(
    store: CreationStudioStore,
    draft_id: str,
    *,
    judgment_id: Optional[str] = None,
    field: str = "boundaries",
    note: str = "",
    prompt: str = "",
) -> dict[str, Any]:
    """Persist a 1-click Sandbox A/B failure counterexample back onto the Studio draft session."""
    session = store.get_session(draft_id)
    if session is None:
        return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}
    res = apply_sandbox_counterexample_to_session(
        session,
        judgment_id=judgment_id,
        field=field,
        note=note,
        prompt=prompt,
    )
    if not res.get("ok"):
        return res
    saved = store.save_session(session)
    return {
        **res,
        "session": saved,
        "health_metrics": compute_asset_health_metrics(saved),
    }


__all__ = [
    "ADOPTION_STATES",
    "ASR_POLISH_MAX_RATIO",
    "ASR_POLISH_MIN_RATIO",
    "CreationAgent",
    "CreationStudioStore",
    "DRAFT_ANSWER_KINDS",
    "EPISTEMIC_MODES",
    "K05_NOTICE_EN",
    "K05_NOTICE_ZH",
    "MATERIAL_ORIGINS",
    "PROBE_DIMENSIONS",
    "STARTING_PATHS",
    "STUDIO_DB_FILENAME",
    "authorize_research",
    "build_allowed_quote_text",
    "build_session_kdna_draft",
    "compile_preview_kdna",
    "compute_probe_coverage",
    "create_studio_session",
    "delete_material",
    "enforce_concise_interview_reply",
    "extract_text_from_bytes",
    "extract_text_from_file",
    "format_work_session_transcript",
    "generate_stage_a",
    "get_studio_health",
    "guard_asr_polish",
    "ingest_feedback_materials",
    "ingest_git_materials",
    "ingest_material",
    "is_online_licensed_entry",
    "iterate_from_vault",
    "lock_stage_a",
    "parse_json_resilient",
    "patch_stage_a",
    "polish_asr_transcript",
    "publish_session",
    "restore_message_raw_text",
    "run_stage_b_triage",
    "run_studio_map_reduce",
    "run_studio_sandbox_ab",
    "writeback_sandbox_counterexample",
    "sanitize_public_query",
    "update_session_graph",
    "update_studio_judgment",
    "verify_quotes",
]
