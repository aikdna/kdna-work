"""KDNA Creation & Revision Studio Engine (Container 0.6.0, ``kdna.draft/1``).

Provides:
1. ``CreationStudioStore``: SQLite-persisted creation sessions surviving restarts.
2. Multi-format lossless material ingestion (``.md``/``.txt``, ``.pdf``, ``.docx``,
   ``.xlsx``, ``.pptx``, folder batches, chunked paste >4K, Obsidian vaults,
   Feishu docs, organized Notes buckets, completed Work sessions, and authorized
   public web URLs) with SHA-256 digests, explicit ``works`` vs ``research``
   ownership separation, and exact substring quote verification.
3. Bounded 5-tool ``CreationAgent`` (``read_material``, ``ask_author``,
   ``propose_judgment``, ``revise_judgment``, ``search_public``) supporting all
   6 starting paths mapped to the 3 canonical ``kdna.draft/1`` modes
   (``interview | works | research``), blank-start interviews, K05 research
   scope-only authorization gates, private-text query stripping, and
   multi-provider LLM safety.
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
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from .secrets import SecretStore, state_dir as default_state_dir
from .tools import kdna_authoring as _authoring
from .tools import kdna_native as _native
from .tools import kdna_notes as _notes
from .tools import kdna_revision as _revision
from .tools.kdna_library import KdnaLibrary, _native_manifest

CompleteFn = Callable[..., Any]
EventEmitFn = Callable[[str, dict[str, Any]], None]

STUDIO_DB_FILENAME = "kdna_creation_studio.sqlite3"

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


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    cleaned = _strip_reasoning_and_fences(text)
    if not cleaned:
        return None
    fence = _CODE_FENCE_RE.search(cleaned)
    candidate = fence.group(1) if fence else cleaned
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(candidate[start : end + 1])
    except (ValueError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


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
            "quotes": [],
            "quote_verified": False,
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
            return loaded if isinstance(loaded, dict) else None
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
            summary_copy = copy.deepcopy(sess)
            summary_copy["judgment_count"] = len(judgments)
            summary_copy["adopted_count"] = len(adopted)
            summary_copy["material_count"] = len(materials)
            out.append(summary_copy)
        return out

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
            return cur.rowcount > 0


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
    return msg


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
) -> dict[str, Any]:
    """Attach a lossless material + provenance source entry onto ``session``."""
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

    material: dict[str, Any] = {
        "material_id": mat_id,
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
    id_parts.append(digest)

    source_entry: dict[str, Any] = {
        "id": src_id,
        "title": clean_title[:200],
        "identity": " | ".join(id_parts),
        "sha256": digest,
        "origin": resolved_origin,
        "ownership": resolved_ownership,
        "material_id": mat_id,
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
        "messages": [],
        "pending_question_card": None,
        "judgments": [],
        "published_asset": None,
        "created_at": now,
        "updated_at": now,
    }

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
            if rev_mode == "derive":
                for j in loaded_judgments:
                    j["untouched_from_source"] = False
            session["judgments"] = loaded_judgments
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
# Bounded 5-Tool CreationAgent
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
            "name": "ask_author",
            "description": (
                "Present ONE concrete trade-off or dilemma card (Option A / Option B / Neither) "
                "to clarify the author's real stance, boundary, or exception. Never output raw JSON "
                "to the user. In research mode (K05), ONLY ask about source scope or inquiry direction — "
                "NEVER ask a non-expert to certify domain truth."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "Concise human question framing one real dilemma or boundary."},
                    "context": {"type": "string", "description": "Optional brief context or tension observed across materials."},
                    "option_a_label": {"type": "string", "description": "Concrete Option A stance label."},
                    "option_a_description": {"type": "string", "description": "Short explanation of Option A."},
                    "option_b_label": {"type": "string", "description": "Concrete Option B contrasting stance label."},
                    "option_b_description": {"type": "string", "description": "Short explanation of Option B."},
                    "neither_label": {"type": "string", "description": "Label for the third 'neither / depends' option."},
                    "target_judgment_id": {"type": "string", "description": "Optional judgment id this question refines."},
                },
                "required": ["prompt", "option_a_label", "option_b_label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_judgment",
            "description": (
                "Propose one structured candidate KDNA judgment for explicit user review (starts pending). "
                "Cite only real source_refs from session sources[] and supply literal verbatim quotes from materials."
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
                    "reasons": {"type": "array", "items": {"type": "string"}, "description": "Supporting rationales."},
                    "boundaries": {"type": "string", "description": "Explicit limits / when NOT to apply."},
                    "exceptions": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Optional exceptions: [{when, statement?, then: 'waive'|'replace_boundary', replace_boundary?}].",
                    },
                    "misuse": {"type": "array", "items": {"type": "string"}, "description": "Foreseeable misuse warnings."},
                    "source_refs": {"type": "array", "items": {"type": "string"}, "description": "Exact source ids from session sources[]."},
                    "quotes": {"type": "array", "items": {"type": "string"}, "description": "Exact literal substrings from ingested materials or author turns."},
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
                },
                "required": ["judgment_id"],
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

    path_guidance = {
        "interview": (
            "Pathway: Blank-start Interview (`mode: interview`). No pre-extracted candidates are needed. "
            "Ask ONE sharp trade-off dilemma card at a time via `ask_author` (Option A vs Option B vs Neither) "
            "to surface the author's real criteria, boundaries, exceptions, and priorities, then capture "
            "each confirmed stance via `propose_judgment`."
        ),
        "materials": (
            f"Pathway: Materials Distillation (`mode: {mode}`). Inspect ingested materials using `read_material`, "
            "propose grounded judgments via `propose_judgment` with exact literal quotes and real `source_refs`, "
            "and use `ask_author` only to resolve ambiguities or missing boundaries."
        ),
        "data_interview": (
            "Pathway: Materials + Targeted Interview (`mode: works`). Read the author's materials first via "
            "`read_material`, spot cross-period tensions or missing boundaries/exceptions, propose initial "
            "grounded judgments, and use `ask_author` specifically for unresolved tensions or current stance."
        ),
        "research": (
            "Pathway: Authorized Public Research (`mode: research`). STRICT K05 RULE: You may use "
            "`search_public` ONLY when research_authorized is true (never include private user text in queries). "
            "When calling `ask_author`, ask ONLY about research scope, source selection, or angle preference — "
            "NEVER ask a non-expert user to certify unfamiliar domain truth. Every proposed judgment MUST carry "
            "verified `source_refs` and literal quotes."
        ),
        "work_records": (
            "Pathway: Distill from Completed Work Records (`mode: works`). Read ingested Work conversation "
            "transcripts/deliverables/corrections via `read_material`, extract reusable standards via "
            "`propose_judgment` for Adopt/Revise/Reject review, and confirm boundaries via `ask_author`."
        ),
        "revise_or_derive": (
            "Pathway: Revise or Derive Existing Work. Existing judgments from the base asset are already loaded. "
            "Only call `revise_judgment` on judgments the user actually wants to change so untouched judgments "
            "stay byte-identical; use `propose_judgment` for genuinely new judgments."
        ),
    }.get(path, "")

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
        "You are KDNA Creation Studio's bounded co-authoring agent. Your goal is to help the user "
        "build a high-signal, lossless Container 0.6.0 judgment asset (`kdna.draft/1`).\n\n"
        f"{path_guidance}\n\n"
        "Core Discipline:\n"
        "1. Authority stays with the user: every proposed judgment enters `pending` review — never claim it is published.\n"
        "2. Never output raw JSON blocks or tool schemas in user-facing replies. Speak naturally in "
        f"{'Chinese' if zh else 'English'}.\n"
        "3. Never guess a specific method term if the user/material didn't state one — leave `method_term: \"other\"`.\n"
        "4. Quotes must be EXACT verbatim substrings from materials or user utterances; never paraphrase a quote.\n"
        "5. Cite ONLY source IDs listed in Available Sources.\n"
        f"6. research_authorized={bool(session.get('research_authorized'))}.\n\n"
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
        "ask_author": ("正在生成权衡问题卡", "Crafting trade-off question card"),
        "propose_judgment": ("正在提炼候选判断", "Proposing candidate judgment"),
        "revise_judgment": ("正在修订判断草稿", "Revising judgment draft"),
        "search_public": ("正在执行授权公开调研", "Running authorized public research"),
    }
    pair = labels.get(name, (name, name))
    return pair[0] if zh else pair[1]


class CreationAgent:
    """Bounded 5-tool LLM co-authoring engine for Creation Studio."""

    def __init__(
        self,
        store: CreationStudioStore,
        *,
        complete: Optional[CompleteFn] = None,
        model: str = "",
        emit_event: Optional[EventEmitFn] = None,
        fetch_tool: Optional[Callable[..., Any]] = None,
        search_tool: Optional[Callable[..., Any]] = None,
        secrets: Optional[SecretStore] = None,
    ) -> None:
        self.store = store
        self.complete = complete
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

    def _execute_tool(
        self,
        session: dict[str, Any],
        name: str,
        args: dict[str, Any],
        proposed_judgments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        draft_id = str(session["draft_id"])
        lang = _normalize_language(session.get("language"))
        zh = lang == "zh"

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
            prompt = _text(args.get("prompt"))
            opt_a = _text(args.get("option_a_label"))
            opt_b = _text(args.get("option_b_label"))
            if not prompt or not opt_a or not opt_b:
                return {"ok": False, "error": "ask_author requires prompt, option_a_label, and option_b_label"}
            k05_scope = session.get("epistemic_mode") == "research" or session.get("starting_path") == "research"
            card = {
                "question_id": f"q-{uuid.uuid4().hex[:10]}",
                "prompt": prompt[:500],
                "context": _text(args.get("context"))[:500],
                "option_a": {
                    "label": opt_a[:160],
                    "description": _text(args.get("option_a_description"))[:320],
                },
                "option_b": {
                    "label": opt_b[:160],
                    "description": _text(args.get("option_b_description"))[:320],
                },
                "neither_label": _text(args.get("neither_label")) or ("视情况而定 / 以上都不是" if zh else "Neither / It depends"),
                "allow_rationale": True,
                "target_judgment_id": _text(args.get("target_judgment_id")) or None,
                "k05_scope_only": k05_scope,
            }
            session["pending_question_card"] = card
            self._emit("studio_question_card", {"draft_id": draft_id, "card": card})
            return {"ok": True, "question_id": card["question_id"], "card": card}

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
            idx = len(existing_ids) + 1
            jid = f"j:{idx}"
            while jid in existing_ids:
                idx += 1
                jid = f"j:{idx}"

            judgment: dict[str, Any] = {
                "id": jid,
                "focus": focus[:300],
                "statement": statement[:1500],
                "form": form,
                "answer_kind": answer_kind,
                "method": _normalize_method_arg(args.get("method_term"), args.get("method_roles")),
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
                "untouched_from_source": False,
            }
            session.setdefault("judgments", []).append(judgment)
            if not session.get("title"):
                session["title"] = focus[:48]
            proposed_judgments.append(judgment)
            self._emit("studio_candidate_proposed", {"draft_id": draft_id, "judgment": judgment, "action": "proposed"})
            return {"ok": True, "judgment_id": jid, "quote_verified": quote_verified, "source_refs": clean_refs}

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
            target["untouched_from_source"] = False
            target["adoption"] = "pending"
            proposed_judgments.append(copy.deepcopy(target))
            self._emit("studio_candidate_proposed", {"draft_id": draft_id, "judgment": target, "action": "revised"})
            return {"ok": True, "judgment_id": jid, "quote_verified": target.get("quote_verified", False)}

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
    ) -> dict[str, Any]:
        """Run one persistent co-authoring turn (works cleanly from blank start!)."""
        session = self.store.get_session(draft_id)
        if session is None:
            return {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"}

        lang = _normalize_language(session.get("language"))
        zh = lang == "zh"

        # 1. Record incoming user message or dilemma card response cleanly.
        user_text = _text(message)
        if isinstance(answer_card, dict) and _text(answer_card.get("choice")):
            choice = _text(answer_card.get("choice"))
            qid = _text(answer_card.get("question_id"))
            rationale = _text(answer_card.get("rationale"))
            pending = session.get("pending_question_card")
            chosen_label = choice
            if isinstance(pending, dict) and (not qid or pending.get("question_id") == qid):
                if choice.upper() == "A":
                    chosen_label = f"A: {(pending.get('option_a') or {}).get('label', 'A')}"
                elif choice.upper() == "B":
                    chosen_label = f"B: {(pending.get('option_b') or {}).get('label', 'B')}"
                else:
                    chosen_label = pending.get("neither_label") or "Neither"
                session["pending_question_card"] = None
            card_reply = f"选择：{chosen_label}" if zh else f"Choice: {chosen_label}"
            if rationale:
                card_reply += f"\n补充理由：{rationale}" if zh else f"\nRationale: {rationale}"
            if user_text:
                card_reply += f"\n{user_text}"
            session["messages"].append(_new_message("user", card_reply, kind="answer_card"))
        elif user_text:
            session["messages"].append(_new_message("user", user_text))
            if not session.get("title"):
                session["title"] = user_text.splitlines()[0][:48]
        elif not session.get("messages"):
            # Blank start turn with no message yet — seed a clean initial prompt so interview starts immediately.
            starter = (
                "我想从空白开始共创一份判断资产，请先帮我梳理第一个关键权衡问题。"
                if zh
                else "Let's start from a blank slate and co-author a judgment asset. Please ask the first key trade-off question."
            )
            session["messages"].append(_new_message("user", starter))

        session = self.store.save_session(session)

        # 2. Honest offline / no-model fallback (never fabricate AI outputs!).
        if self.complete is None or not self.model:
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
                "pending_question_card": session.get("pending_question_card"),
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

        for _step in range(MAX_AGENT_TOOL_STEPS):
            try:
                turn = self.complete(self.model, llm_messages, tools=_STUDIO_TOOL_SCHEMAS)
            except TypeError:
                # Backward-compatible 2-arg complete(model, messages) mock/provider.
                try:
                    turn = self.complete(self.model, llm_messages)
                except Exception as exc:  # noqa: BLE001
                    return {
                        "ok": False,
                        "code": "llm_call_failed",
                        "error": f"LLM call failed: {exc}",
                        "source": "error",
                        "session": session,
                        "tool_events": tool_events,
                    }
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "code": "llm_call_failed",
                    "error": f"LLM call failed: {exc}",
                    "source": "error",
                    "session": session,
                    "tool_events": tool_events,
                }

            raw_text = _strip_reasoning_and_fences(getattr(turn, "text", None) or "")
            raw_calls = list(getattr(turn, "tool_calls", None) or [])

            if not raw_calls:
                assistant_text = raw_text
                break

            # Record assistant tool call turn in OpenAI-compatible wire shape.
            llm_messages.append({
                "role": "assistant",
                "content": raw_text or "",
                "tool_calls": [
                    {
                        "id": getattr(tc, "id", f"tc-{uuid.uuid4().hex[:8]}"),
                        "type": "function",
                        "function": {
                            "name": getattr(tc, "name", ""),
                            "arguments": json.dumps(getattr(tc, "arguments", {}) or {}, ensure_ascii=False),
                        },
                    }
                    for tc in raw_calls
                ],
            })

            asked_author = False
            for tc in raw_calls:
                tname = str(getattr(tc, "name", "") or "")
                targs = getattr(tc, "arguments", None)
                if not isinstance(targs, dict):
                    targs = {}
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
                    "detail": res.get("error") or res.get("judgment_id") or res.get("question_id") or "",
                }
                tool_events.append(done_ev)
                self._emit("studio_tool_status", {"draft_id": draft_id, **done_ev})

                llm_messages.append({
                    "role": "tool",
                    "tool_call_id": getattr(tc, "id", ""),
                    "name": tname,
                    "content": json.dumps(res, ensure_ascii=False),
                })
                if tname == "ask_author" and res.get("ok"):
                    asked_author = True

            if asked_author and raw_text:
                assistant_text = raw_text
                break
            if asked_author:
                card = session.get("pending_question_card") or {}
                assistant_text = _text(card.get("prompt")) or (
                    "请先确认下面这个关键权衡问题。" if zh else "Please weigh in on this key trade-off card."
                )
                break

        if not assistant_text:
            if proposed_judgments:
                assistant_text = (
                    f"已整理出 {len(proposed_judgments)} 条候选判断，请在右侧草稿区逐条审阅并选择采纳、修订或搁置。"
                    if zh
                    else f"Proposed {len(proposed_judgments)} candidate judgment(s). Review and adopt, revise, or set aside each card on the right."
                )
            elif session.get("pending_question_card"):
                assistant_text = _text((session["pending_question_card"] or {}).get("prompt"))
            else:
                assistant_text = (
                    "已记录您的想法，您可以继续补充具体案例、边界条件或附加材料。"
                    if zh
                    else "Noted. Feel free to share a concrete example, boundary, or attach materials."
                )

        assistant_msg = _new_message(
            "assistant",
            assistant_text,
            kind="question_card" if session.get("pending_question_card") else "message",
            card=session.get("pending_question_card"),
            tool_events=tool_events,
        )
        session["messages"].append(assistant_msg)
        saved = self.store.save_session(session)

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
            },
        )

        return {
            "ok": True,
            "source": "llm",
            "session": saved,
            "assistant_message": assistant_msg,
            "pending_question_card": saved.get("pending_question_card"),
            "tool_events": tool_events,
            "proposed_judgments": proposed_judgments,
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

        draft_judgments.append(jdoc)

    if not draft_judgments:
        return None, warnings, {
            "ok": False,
            "code": "KDNA_STUDIO_NO_JUDGMENTS",
            "error": "at least one judgment with a non-empty statement is required",
        }

    doc: dict[str, Any] = {
        "format": _authoring.DRAFT_FORMAT,
        "asset": asset_block,
        "scope": scope_text,
        "actors": actors,
        "creator": creator["id"],
        "highest_question": draft_judgments[0]["focus"],
        "boundaries": None,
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
    if now:
        doc["timestamp"] = _authoring._normalize_timestamp(now)

    return doc, warnings, None


def _summarize_diff(diff_result: dict[str, Any]) -> dict[str, Any]:
    """Produce a concise, human-friendly summary from ``kdna diff --format json``."""
    raw = diff_result.get("diff") if isinstance(diff_result, dict) else None
    if not isinstance(raw, dict):
        return {"ok": False, "error": (diff_result or {}).get("error", "diff unavailable")}
    judgments = raw.get("judgments") if isinstance(raw.get("judgments"), dict) else {}
    added = judgments.get("added") if isinstance(judgments.get("added"), list) else []
    removed = judgments.get("removed") if isinstance(judgments.get("removed"), list) else []
    changed = judgments.get("changed") if isinstance(judgments.get("changed"), list) else []
    if isinstance(judgments.get("unchanged_count"), int):
        unchanged_count = int(judgments["unchanged_count"])
    elif isinstance(judgments.get("unchanged"), list):
        unchanged_count = len(judgments["unchanged"])
    else:
        unchanged_count = 0
    summary_block = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    return {
        "ok": True,
        "format": raw.get("format"),
        "left": raw.get("left"),
        "right": raw.get("right"),
        "summary": summary_block,
        "added_count": len(added),
        "removed_count": len(removed),
        "changed_count": len(changed),
        "unchanged_count": unchanged_count,
        "added": added,
        "removed": removed,
        "changed": changed,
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


def _build_same_work_revision_file(
    session: dict[str, Any],
    *,
    library: KdnaLibrary,
    out_dir: Path,
    include_pending_for_preview: bool,
    source_passphrase: Optional[str] = None,
    revision_note: Optional[str] = None,
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Compile a same-work ``1.0.N`` revision via ``source-open`` + ``source-pack``.

    Preserves ``asset_id``, ``asset_uid``, ``judgment:<id>``, and EVERY untouched
    judgment byte-identically, then generates ``kdna diff`` against the base asset.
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

    lang = _normalize_language(session.get("language"))
    zh = lang == "zh"
    all_judgments = [j for j in (session.get("judgments") or []) if isinstance(j, dict)]
    if include_pending_for_preview:
        kept_studio = [j for j in all_judgments if j.get("adoption") != "set_aside"]
    else:
        kept_studio = [j for j in all_judgments if j.get("adoption") in ("personal", "research")]
        if not kept_studio:
            return {
                "ok": False,
                "code": "KDNA_STUDIO_NO_ADOPTED_JUDGMENTS",
                "error": "at least 1 adopted judgment is required to publish a revision",
            }

    kept_ids = {str(j.get("id")) for j in kept_studio if _text(j.get("id"))}
    withdrawn_ids = [
        jid for jid in existing_by_id
        if jid not in kept_ids
    ]

    # Compile any brand-new judgments through kdna.draft/1 -> compile_draft so they have full 0.6.0 structure.
    new_studio_items = [j for j in kept_studio if _text(j.get("id")) not in existing_by_id]
    compiled_new_by_id: dict[str, dict[str, Any]] = {}
    if new_studio_items:
        temp_session = copy.deepcopy(session)
        temp_session["judgments"] = [{**j, "adoption": "personal"} for j in new_studio_items]
        temp_session["source_asset"] = None
        temp_draft, _, err = build_session_kdna_draft(
            temp_session,
            include_pending_for_preview=True,
            version_override=opened["next_version"],
            now=now,
        )
        if err or temp_draft is None:
            return err or {"ok": False, "code": "KDNA_STUDIO_COMPILE_FAILED", "error": "could not build new judgment draft"}
        temp_draft_path = out_dir / "new-judgments-draft.json"
        _authoring._write_private(temp_draft_path, temp_draft)
        comp = _native.compile_draft(str(temp_draft_path))
        if not comp.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_STUDIO_COMPILE_FAILED",
                "error": "failed to compile added judgments via kdna.draft/1",
                "detail": {"compile": comp},
            }
        comp_payload = (comp.get("authored") or {}).get("payload") or {}
        for cj in comp_payload.get("judgments") or []:
            if isinstance(cj, dict) and cj.get("id"):
                compiled_new_by_id[str(cj["id"])] = cj
        # Carry over conditions/reasons generated for new judgments.
        existing_cond_ids = {c.get("id") for c in (payload.get("conditions") or []) if isinstance(c, dict)}
        for cond in comp_payload.get("conditions") or []:
            if isinstance(cond, dict) and cond.get("id") not in existing_cond_ids:
                payload.setdefault("conditions", []).append(cond)
        existing_reason_ids = {r.get("id") for r in (payload.get("reasons") or []) if isinstance(r, dict)}
        for r in comp_payload.get("reasons") or []:
            if isinstance(r, dict) and r.get("id") not in existing_reason_ids:
                payload.setdefault("reasons", []).append(r)

    final_judgments: list[dict[str, Any]] = []
    changed_ids: list[str] = []
    added_ids: list[str] = []
    preserved_ids: list[str] = []

    for j in kept_studio:
        jid = _text(j.get("id"))
        if jid in existing_by_id:
            if j.get("untouched_from_source"):
                # BYTE-IDENTICAL preservation of untouched judgment!
                final_judgments.append(copy.deepcopy(existing_by_id[jid]))
                preserved_ids.append(jid)
            else:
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
                if did_change:
                    changed_ids.append(jid)
                else:
                    preserved_ids.append(jid)
                final_judgments.append(updated_j)
        elif jid in compiled_new_by_id:
            final_judgments.append(compiled_new_by_id[jid])
            added_ids.append(jid)
            changed_ids.append(jid)

    if not final_judgments:
        return {"ok": False, "code": "KDNA_STUDIO_NO_JUDGMENTS", "error": "revision must keep at least one judgment"}

    base_identity = dict(payload.get("asset") or {})
    payload["judgments"] = final_judgments
    payload["reading_order"] = [j["id"] for j in final_judgments]
    forms = [j.get("form") for j in final_judgments]
    if all(f == "conclusion" for f in forms):
        payload["asset_capability"] = "asserted_answers"
    elif all(f == "rule" for f in forms):
        payload["asset_capability"] = "result_forming_rules"
    else:
        payload["asset_capability"] = "mixed"

    if withdrawn_ids:
        _revision._prune_withdrawal(payload, manifest, existing_by_id, withdrawn_ids, None)

    next_version = opened["next_version"]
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

    diff_raw = _native.diff(str(pack_base), str(out_path))
    return {
        "ok": True,
        "output_path": out_path,
        "asset_id": base_asset_id,
        "base_version": base_version,
        "version": next_version,
        "diff": diff_raw.get("diff") if diff_raw.get("ok") else None,
        "diff_summary": _summarize_diff(diff_raw),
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

        return {
            "ok": bool(val_sys.get("ok") and closure_smoke.get("ok")),
            "bytes": raw_bytes,
            "bytes_b64": base64.b64encode(raw_bytes).decode("ascii"),
            "filename": filename,
            "sha256": sha,
            "byte_size": len(raw_bytes),
            "asset_id": asset_id,
            "version": version,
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


__all__ = [
    "ADOPTION_STATES",
    "CreationAgent",
    "CreationStudioStore",
    "DRAFT_ANSWER_KINDS",
    "EPISTEMIC_MODES",
    "K05_NOTICE_EN",
    "K05_NOTICE_ZH",
    "MATERIAL_ORIGINS",
    "STARTING_PATHS",
    "STUDIO_DB_FILENAME",
    "authorize_research",
    "build_allowed_quote_text",
    "build_session_kdna_draft",
    "compile_preview_kdna",
    "create_studio_session",
    "delete_material",
    "extract_text_from_bytes",
    "extract_text_from_file",
    "format_work_session_transcript",
    "ingest_material",
    "is_online_licensed_entry",
    "publish_session",
    "sanitize_public_query",
    "update_studio_judgment",
    "verify_quotes",
]
