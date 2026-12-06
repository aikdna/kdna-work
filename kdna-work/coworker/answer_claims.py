"""Final-answer artifact-claim check (答复产物清单的盘上事实核对).

Defect this closes (evidence: docs/checkpoints/general-agent-closure/evidence/
WORK_SATELLITE_INTEGRATION_20260916.md §4.5, WORK_SATELLITE_MP4_20260916.md §8.3):
a Work agent's *final answer* is free model text — ``engine._loop`` persists
``AssistantTurn.text`` verbatim and yields it as ``ASSISTANT_MESSAGE``. An
"artifact list" in that text is therefore an unverified self-report. In the
recorded satellite runs the agent invented whole lists (file names that were
never on disk, sha256 prefixes that match nothing), and the only thing that
caught it was an executor re-hashing the disk afterwards.

This module is the deterministic, disk-backed check for that text:

1. extract path-like and digest-like claims from the answer;
2. resolve each path against the session roots and check existence on disk;
3. for a claimed digest, re-hash the file and compare (prefix-aware);
4. render a compact, clearly labelled block that is appended to the visible
   answer, so the user's artifact list carries disk facts next to it.

Deliberate boundaries:

* existence + byte digest ONLY. Nothing here proves that a render *passed*, that
  a claim's semantics are true, or that the answer is complete. The rendered
  block says so, and unverifiable claims are labelled instead of being dropped
  or silently accepted.
* a complete Unicode path counts as a "list item" only when it carries a locally
  declared digest or a directory separator; a bare ``foo.png`` mentioned as prose
  example is not treated as a delivery promise. Tool locators and task/session
  identities are not digests, and JSON fields/evidence references stay separate.
* an absolute path outside the session roots is NOT judged — the honest answer
  is "unchecked", never a fabricated pass or fail. A *relative* path is judged
  inside the session only, and the render says so ("会话目录里没有这个文件",
  with the number of files scanned): an artifact the agent left outside the
  session is reported as not in the session, not as absent from the machine.
* a token that does not resolve at the session root (the recorded failure wrote
  ``image.png`` for ``out/jpg-r0/output/image.png``) is NOT called missing before
  a bounded same-name search under the roots: the verdict is "found elsewhere",
  "ambiguous", or — only when nothing of that name exists at all — "missing".
  A false "not found" would be the same class of defect this module closes.

Pure stdlib, no model calls, never raises. The rendering is Chinese to match the
surfaces this was raised from; the machine payload stays language-free.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .risk import RiskClass, classify

# Bound the work: an answer is scanned once, at most this many claims are
# verified, and a file bigger than this is not re-hashed (the check is a trust
# backstop, not a delivery gate).
MAX_CLAIMS = 40
MAX_DIGEST_BYTES = 256 * 1024 * 1024
# Same-name search bounds: how many files we walk, and how many same-name
# candidates we are willing to hash/talk about for one claim.
MAX_SCAN_FILES = 20000
MAX_CANDIDATES = 5
_SCAN_SKIP_DIRS = frozenset(
    {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
)

_LABEL = "[Work 产物核对 · 盘上事实]"
_FOOTER = (
    "本块由 Work 直接读盘生成，只核对文件存在性与 sha256；"
    "其他说法（如“verify 通过”“已渲染”）不在本块范围内。"
)

# File suffixes that make a token an artifact claim. Media / document / data
# deliverables only — not every dotted word in prose.
_ARTIFACT_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff",
    ".svg", ".pdf", ".html", ".htm",
    ".mp4", ".mov", ".webm", ".m4v", ".mkv",
    ".pptx", ".ppt", ".xlsx", ".docx",
    ".json", ".jsonl", ".ndjson", ".yaml", ".yml", ".xml", ".csv", ".tsv",
    ".txt", ".md", ".srt", ".vtt", ".sha256", ".zip", ".tar", ".gz", ".kdna",
)

_TOKEN_RE = re.compile(r"[\w.~\-/]+")
_DIGEST_RE = re.compile(r"\b([0-9a-fA-F]{8,64})\b")
_FULL_SHA256_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")
_DIGEST_CONTEXT_RE = re.compile(r"(?:sha-?256|sha-?1|md5|hash|artifact_digest|\bdigest\b|摘要|哈希)", re.IGNORECASE)
_READ_MATERIAL_TOOLS = frozenset({"read_file", "read_file_lines"})
_WRITE_MATERIAL_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "replace_in_file",
        "apply_patch",
        "apply_unified_diff",
        "office_document",
        "create_file",
        "append_file",
        "patch_file",
        "multi_edit",
        "move_file",
        "rename_file",
        "copy_file",
    }
)
_PRE_EXEC_REFUSED_STATUSES = frozenset({"denied", "refused", "hook_blocked", "interrupted"})
_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$", re.M)
_PATCH_MOVE_RE = re.compile(r"^\*\*\* Move to: (.+?)\s*$", re.M)
_DIFF_HEADER_RE = re.compile(r"^(?:\+\+\+|---)\s+(.+?)\s*$", re.M)
_HOST_ENVELOPE_PREFIXES = (
    "<compacted-history>",
    "<system-context>",
    "[Synthesis output budget]",
)
# A tool-output locator is an identity, never a claimed file digest. Do not mask
# prefixes of a larger token, a malformed locator, or an ordinary sha256 label.
_SPILL_LOCATOR_RE = re.compile(r"(?<![\w:/.-])spill:[0-9a-f]{16}(?![\w:/-]|\.[\w])")
_IDENTITY_RE = re.compile(
    r"(?<![\w#/.\-])(?:[\w.\-]+#[\w.\-]+#[\w.\-]+#[\w.\-]+|[tj]-[A-Za-z0-9-]+)(?![\w#/.\-])"
)
_MAX_DECLARATION_GAP = 128
_JSON_START_RE = re.compile(r"[\[{]")
_JSON_PATH_KEYS = frozenset({"path", "file", "filename"})
_JSON_DIGEST_KEYS = frozenset({"sha256", "sha-256", "hash", "digest"})
_CLAUSE_BREAK_RE = re.compile(r"[。；;！？!?]|\.(?=\s)")
_DELIVERY_WORD_RE = re.compile(
    r"交付|产物|另存|保存(?:至|到|为)?|存盘|存入|存放|存至|存为|存于|放至|放到|写至|写入|"
    r"输出(?:至|到)?|生成|导出|产出|落盘|落至|新文件|新稿|成稿|"
    r"\b(?:deliver(?:ed|y|able)?|output|artifacts?|saved|stored|persisted|"
    r"generated|written|exported|dumped)\b",
    re.IGNORECASE,
)
_CLAIM_CONTEXT_GUARD_RE = re.compile(
    r"sha-?256|sha-?1|md5|\b(?:hash|digest|checksum)\b|哈希|摘要|校验|核验|文件|路径|磁盘",
    re.IGNORECASE,
)
_EDITING_DRAFT_PHRASE_RE = re.compile(
    r"(?:改写|润色|整理|编辑|撰写|修订|重构|打磨|编写)(?:为)?成稿"
    r"(?!.*(?:sha-?256|sha-?1|md5|\b(?:hash|digest|checksum)\b|哈希|摘要|校验|核验|"
    r"文件|路径|磁盘|存盘|存入|存放|存至|存为|存于|放至|放到|写至|写入|保存|另存|导出|落盘|落至|交付|输出|生成))",
    re.IGNORECASE,
)
_JUDGMENT_SOURCE_RE = re.compile(r"判断(?:系统|资产|依据)|\b(?:KDNA|(?:judgment|source) asset)\b", re.IGNORECASE)
_ORIGINAL_DIGEST_RE = re.compile(
    r"(?:原件(?:的)?|\boriginal(?:\s+file)?)\s*(?:sha-?256|哈希|摘要)\s*[为是=:：`'\"\s]*\Z", re.IGNORECASE,
)


def _is_artifact_token(line: str, match: re.Match[str]) -> bool:
    token = match.group(0)
    if len(token) < 5 or token.startswith("//") or token.startswith("/."):
        return False
    # An elided path (".../renders/output.mp4", "…/site/out/deck.pptx") is not a
    # checkable claim: the answer itself did not write a resolvable location.
    if "..." in token or token.startswith(".."):
        return False
    # A URL path fragment (`https://host/x.png`) is not a local artifact claim.
    if match.start() > 0 and line[match.start() - 1] == ":" and not line[:match.start()].endswith("artifact:"):
        return False
    lowered = token.lower()
    return lowered.endswith(_ARTIFACT_SUFFIXES)


def _digests(line: str) -> list[dict[str, Any]]:
    """Digest candidates with a context flag.

    An 8-hex run is far too common to treat as a digest on its own (dates,
    counts, ids), so a candidate needs either a hash word within the preceding
    16 characters, an assignment/ellipsis right next to it, or an adjacent path
    token (resolved by the caller).
    """
    out: list[dict[str, Any]] = []
    identities = [*_SPILL_LOCATOR_RE.finditer(line), *_IDENTITY_RE.finditer(line)]
    for m in _DIGEST_RE.finditer(line):
        if any(identity.start() <= m.start() and m.end() <= identity.end() for identity in identities):
            continue
        value = m.group(1)
        if len(value) < 8:
            continue
        if not re.search(r"[a-f]", value, re.IGNORECASE):
            continue  # all digits: "20260916", "12345678" — not a digest claim
        before = line[max(0, m.start() - 16): m.start()]
        after = line[m.end(): m.end() + 3]
        labelled = bool(_DIGEST_CONTEXT_RE.search(before))
        abbreviated = after.startswith("…") or after.startswith("...")
        context = labelled or bool(
            re.search(r"[=:：]|\bsha(?:-?256)?\s*$", before, re.IGNORECASE)
        ) or abbreviated
        out.append({"start": m.start(), "end": m.end(), "digest": value.lower(),
                    "context": context, "labelled": labelled, "abbreviated": abbreviated})
    return out


def _path_tokens(line: str) -> list[re.Match[str]]:
    return [m for m in _TOKEN_RE.finditer(line) if _is_artifact_token(line, m)]


def _claim_worthy(path: str, digest: Optional[str]) -> bool:
    return bool(digest) or "/" in path


def _local_digest_owner(line: str, path: re.Match[str], digest: dict[str, Any]) -> bool:
    """Only a bounded declaration gap links a path and hash, never intervening prose."""
    if path.end() <= digest["start"]:
        gap = line[path.end():digest["start"]]
    elif digest["end"] <= path.start():
        gap = line[digest["end"]:path.start()]
    else:
        return False
    if len(gap) > _MAX_DECLARATION_GAP:
        return False
    explicit = bool(_DIGEST_CONTEXT_RE.search(gap) or re.search(r"[=:：]", gap))
    # A full sha256sum value may sit directly before/after its path. Short
    # prefixes need a label, assignment or ellipsis, not just proximity.
    if not (explicit or digest["labelled"] or digest["abbreviated"] or len(digest["digest"]) == 64):
        return False
    gap = _DIGEST_CONTEXT_RE.sub("", gap)
    gap = re.sub(r"[0-9][0-9,]*\s*(?:bytes|B|字节)", "", gap, flags=re.IGNORECASE)
    gap = re.sub(r"(?:的|为|是|值)", "", gap)
    gap = re.sub(r"\bis\b", "", gap, flags=re.IGNORECASE)
    return re.fullmatch(r"[\s`*_~\"'|=:：,，;；()（）—–-]*", gap) is not None


def _clause_around(
    line: str, digest_start: int, digest_end: Optional[int] = None
) -> tuple[str, str]:
    """Return ``(before_clause, after_clause)`` within the same clause around a digest."""
    before = line[max(0, digest_start - _MAX_DECLARATION_GAP):digest_start]
    before_clause = _CLAUSE_BREAK_RE.split(before)[-1]
    if digest_end is None:
        m = _DIGEST_RE.match(line, digest_start)
        digest_end = m.end() if m else digest_start
    after = line[digest_end:min(len(line), digest_end + _MAX_DECLARATION_GAP)]
    after_clause = _CLAUSE_BREAK_RE.split(after)[0]
    return before_clause, after_clause


def _is_delivery_clause(
    line: str, digest_start: int, digest_end: Optional[int] = None
) -> bool:
    before_clause, after_clause = _clause_around(line, digest_start, digest_end)
    return bool(
        _DELIVERY_WORD_RE.search(before_clause)
        or _DELIVERY_WORD_RE.search(after_clause)
    )


def _cites_selected_source(
    line: str,
    digest_start: int,
    asset_id: str,
    digest_end: Optional[int] = None,
) -> bool:
    before_clause, after_clause = _clause_around(line, digest_start, digest_end)
    asset_match = (
        re.search(
            rf"(?<![\w:./-]){re.escape(asset_id)}[`'\"\s,，、]+sha-?256(?:\s*[:：=]\s*|\s+)[`'\"]?\s*\Z",
            before_clause,
            re.IGNORECASE,
        )
        if asset_id
        else None
    )
    original_match = (
        _ORIGINAL_DIGEST_RE.search(before_clause)
        if _JUDGMENT_SOURCE_RE.search(before_clause)
        else None
    )
    citation_match = asset_match or original_match
    if citation_match is None:
        return False
    # Prose editing actions (e.g. "改写成稿/润色成稿/整理成稿") around a verified
    # selected-source citation are not disk-delivery promises; keep 100% strict
    # interception on real delivery words (生成/写入/导出/交付/落盘/保存/存盘/存入/放至/新文件...),
    # checksum/file/path words anywhere before or after the phrase, and bare "成稿" claims.
    before_prefix = before_clause[: citation_match.start()]
    has_claim_context = bool(
        _CLAIM_CONTEXT_GUARD_RE.search(before_prefix)
        or _CLAIM_CONTEXT_GUARD_RE.search(after_clause)
        or _path_tokens(before_prefix)
        or _path_tokens(after_clause)
    )
    if has_claim_context:
        before_check = before_clause
        after_check = after_clause
    else:
        before_check = _EDITING_DRAFT_PHRASE_RE.sub("", before_clause)
        after_check = _EDITING_DRAFT_PHRASE_RE.sub("", after_clause)
    if _DELIVERY_WORD_RE.search(before_check) or _DELIVERY_WORD_RE.search(after_check):
        return False
    return True


def _extract_digests_from_text(text: str, out: set[str]) -> None:
    """Collect sha256 / explicitly-labelled hex digests present in user-supplied input text."""
    for line in text.splitlines():
        if not line:
            continue
        identities = [*_SPILL_LOCATOR_RE.finditer(line), *_IDENTITY_RE.finditer(line)]
        for m in _FULL_SHA256_RE.finditer(line):
            if any(identity.start() <= m.start() and m.end() <= identity.end() for identity in identities):
                continue
            val = m.group(1)
            if re.search(r"[a-fA-F]", val):
                out.add(val.lower())
        for d in _digests(line):
            if d["labelled"] or d["abbreviated"]:
                out.add(d["digest"])


def _user_message_text(content: Any) -> str:
    if isinstance(content, str):
        return "" if content.lstrip().startswith(_HOST_ENVELOPE_PREFIXES) else content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str) and text.strip() and not text.lstrip().startswith(_HOST_ENVELOPE_PREFIXES):
                    parts.append(text)
        return "\n".join(parts)
    return ""


def _parse_tool_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            pass
    return {}


def _normalize_material_path(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip().strip('"').strip("'").replace("\\", "/")
    if not cleaned:
        return ""
    norm = posixpath.normpath(cleaned)
    return "" if norm in {"", "."} else norm


def _clean_diff_header_path(raw: str) -> str:
    token = raw.strip().strip('"').split("\t", 1)[0].strip()
    if token in {"/dev/null", "dev/null"}:
        return ""
    for prefix in ("a/", "b/"):
        if token.startswith(prefix):
            token = token[len(prefix):]
            break
    return _normalize_material_path(token)


def _extract_write_paths_from_args(tool_name: str, args: dict[str, Any]) -> list[str]:
    found: list[str] = []

    def _add(val: Any) -> None:
        norm = _normalize_material_path(val)
        if norm and norm not in found:
            found.append(norm)

    if tool_name == "office_document":
        for key in ("path", "output_path", "file_path"):
            _add(args.get(key))
        return found

    if tool_name in {"apply_patch", "apply_unified_diff"}:
        for key in ("patch", "diff", "input", "content"):
            blob = args.get(key)
            if not isinstance(blob, str) or not blob:
                continue
            for m in _PATCH_FILE_RE.finditer(blob):
                _add(m.group(1))
            for m in _PATCH_MOVE_RE.finditer(blob):
                _add(m.group(1))
            for m in _DIFF_HEADER_RE.finditer(blob):
                cleaned = _clean_diff_header_path(m.group(1))
                if cleaned and cleaned not in found:
                    found.append(cleaned)
        for key in ("path", "file_path", "filepath"):
            _add(args.get(key))
        return found

    for key in (
        "path",
        "file_path",
        "filepath",
        "target_path",
        "target",
        "filename",
        "destination",
        "dest",
        "dst",
        "to",
        "new_path",
        "output_path",
    ):
        _add(args.get(key))
    for list_key in ("edits", "files"):
        entries = args.get(list_key)
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    for key in ("path", "file_path", "filepath", "target"):
                        _add(entry.get(key))
    return found


def _path_was_written(candidate: str, written_paths: set[str]) -> bool:
    cand = _normalize_material_path(candidate)
    if not cand or not written_paths:
        return False
    if cand in written_paths:
        return True
    for w in written_paths:
        if cand.startswith("/") and not w.startswith("/") and cand.endswith("/" + w):
            return True
        if w.startswith("/") and not cand.startswith("/") and w.endswith("/" + cand):
            return True
    return False


def _collect_material_io(messages: list[Any]) -> tuple[dict[str, str], set[str], bool]:
    """Return ``(read_call_paths, written_paths, has_untargeted_write)`` for the session."""
    read_call_paths: dict[str, str] = {}
    write_call_paths: dict[str, list[str]] = {}
    tool_results_by_id: dict[str, dict[str, Any]] = {}

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "assistant":
            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                cid = tc.get("id")
                fn = tc.get("function") or {}
                name = str(
                    (fn.get("name") if isinstance(fn, dict) else "")
                    or tc.get("name")
                    or ""
                ).strip().lower()
                if not isinstance(cid, str) or not cid or not name:
                    continue
                raw_args = (
                    fn.get("arguments")
                    if isinstance(fn, dict) and "arguments" in fn
                    else tc.get("arguments")
                )
                args = _parse_tool_args(raw_args)
                if name in _READ_MATERIAL_TOOLS:
                    rpath = _normalize_material_path(
                        args.get("path") or args.get("file_path") or args.get("filepath") or ""
                    )
                    read_call_paths[cid] = rpath
                elif name in _WRITE_MATERIAL_TOOLS:
                    if (
                        name == "office_document"
                        and classify(name, arguments=args) is RiskClass.READ
                    ):
                        continue
                    write_call_paths[cid] = _extract_write_paths_from_args(name, args)
        elif role == "tool":
            cid = msg.get("tool_call_id")
            if isinstance(cid, str) and cid:
                tool_results_by_id[cid] = msg

    written_paths: set[str] = set()
    has_untargeted_write = False
    for cid, paths in write_call_paths.items():
        result_msg = tool_results_by_id.get(cid)
        if isinstance(result_msg, dict):
            display = result_msg.get("_display")
            if isinstance(display, dict):
                status = str(display.get("tool_status") or "").strip().lower()
                if status in _PRE_EXEC_REFUSED_STATUSES:
                    continue
            raw = result_msg.get("content")
            if isinstance(raw, str) and raw.lstrip().startswith("{"):
                try:
                    parsed = json.loads(raw)
                except (TypeError, ValueError):
                    parsed = None
                if isinstance(parsed, dict):
                    for key in ("path", "output_path", "file_path", "written"):
                        norm = _normalize_material_path(parsed.get(key))
                        if norm and norm not in paths:
                            paths.append(norm)
        if paths:
            written_paths.update(paths)
        else:
            has_untargeted_write = True
    return read_call_paths, written_paths, has_untargeted_write


def _tool_read_text(
    msg: dict[str, Any],
    read_call_paths: dict[str, str],
    written_paths: set[str],
    has_untargeted_write: bool,
) -> str:
    call_id = msg.get("tool_call_id")
    if not read_call_paths or not isinstance(call_id, str) or call_id not in read_call_paths:
        return ""
    if has_untargeted_write:
        return ""
    display = msg.get("_display")
    if isinstance(display, dict):
        status = display.get("tool_status")
        if status is not None and status != "ok":
            return ""
    call_path = read_call_paths[call_id]
    if call_path and _path_was_written(call_path, written_paths):
        return ""
    raw = msg.get("content")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    payload_path = ""
    if raw.lstrip().startswith("{"):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            if "exit_code" in parsed or "error" in parsed:
                return ""
            payload_path = _normalize_material_path(
                parsed.get("path") or parsed.get("file_path") or ""
            )
            if payload_path and _path_was_written(payload_path, written_paths):
                return ""
            if written_paths and not call_path and not payload_path:
                return ""
            extracted = parsed.get("content") or parsed.get("text")
            return extracted if isinstance(extracted, str) else ""
    if written_paths and not call_path:
        return ""
    return raw


def extract_input_digests(sources: Any) -> frozenset[str]:
    """Extract sha256/labelled digests already present in user messages, attachments, or read-only materials.

    Deliberately excludes ``assistant`` messages (so the model cannot self-launder a
    fabricated hash across turns), shell/write tool receipts, and ``read_file`` receipts
    for files written or modified by write tools earlier/elsewhere in the same session.
    """
    if not sources:
        return frozenset()
    out: set[str] = set()
    if isinstance(sources, str):
        _extract_digests_from_text(sources, out)
        return frozenset(out)
    items = list(sources)
    read_call_paths, written_paths, has_untargeted_write = _collect_material_io(items)
    for item in items:
        if isinstance(item, str):
            _extract_digests_from_text(item, out)
        elif isinstance(item, dict):
            role = item.get("role")
            if role == "user":
                text = _user_message_text(item.get("content"))
                if text:
                    _extract_digests_from_text(text, out)
            elif role == "tool":
                text = _tool_read_text(
                    item, read_call_paths, written_paths, has_untargeted_write
                )
                if text:
                    _extract_digests_from_text(text, out)
    return frozenset(out)


def _normalize_digest_set(digests: Optional[Iterable[str]]) -> frozenset[str]:
    if not digests:
        return frozenset()
    out: set[str] = set()
    for raw in digests:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip().lower().removeprefix("sha256:").removeprefix("sha256=").strip()
        if len(cleaned) >= 8 and re.fullmatch(r"[0-9a-f]{8,64}", cleaned) and re.search(r"[a-f]", cleaned):
            out.add(cleaned)
    return frozenset(out)


def _matches_known_input_digest(claimed: str, known: frozenset[str]) -> bool:
    c = claimed.lower()
    if c in known:
        return True
    if len(c) >= 8:
        return any(len(k) == 64 and k.startswith(c) for k in known)
    return False


def _text_claims(
    text: str,
    *,
    source: tuple[str, str] | None = None,
    known_input_digests: Optional[frozenset[str]] = None,
) -> list[dict[str, Any]]:
    """Path/digest claims, in answer order, deduped and noise-filtered.

    A digest binds only through a bounded declaration gap to a path on its line,
    or through an explicitly labelled Markdown table column. An explicit digest
    with no local owner remains unbound so the render can say it was not checkable,
    unless it is a non-delivery citation of a digest already present in the user's
    input materials/attachments or verified selected KDNA source.
    """
    claims: list[dict[str, Any]] = []
    seen: set[tuple[Optional[str], Optional[str]]] = set()
    table: Optional[tuple[int, list[int]]] = None
    for lineno, line in enumerate(text.splitlines(), start=1):
        paths = _path_tokens(line)
        bound: set[str] = set()
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")] if line.count("|") >= 2 else []
        if cells:
            file_columns = [index for index, cell in enumerate(cells)
                            if re.fullmatch(r"(?:path|file|filename|file path|文件|文件名|路径|产物)", cell, re.IGNORECASE)]
            hash_columns = [index for index, cell in enumerate(cells)
                            if _DIGEST_CONTEXT_RE.fullmatch(cell.strip("`* "))]
            if len(file_columns) == 1 and hash_columns:
                table = (file_columns[0], hash_columns)
                continue
        else:
            table = None
        if table and cells and table[0] < len(cells):
            file_tokens = _path_tokens(cells[table[0]])
            if len(file_tokens) == 1:
                token = file_tokens[0].group(0)
                for column in table[1]:
                    if column >= len(cells):
                        continue
                    for digest in _digests("sha256: " + cells[column]):
                        key = (token, digest["digest"])
                        if key not in seen:
                            seen.add(key)
                            claims.append({"path": token, "digest": digest["digest"],
                                           "line": lineno, "quote": line.strip()[:200]})
                            bound.add(token)
        for d in _digests(line):
            owner: Optional[str] = None
            for m in paths:
                if m.end() <= d["start"] and _local_digest_owner(line, m, d):
                    owner = m.group(0)
            if owner is None:
                for m in paths:
                    if m.start() >= d["end"] and _local_digest_owner(line, m, d):
                        owner = m.group(0)
                        break
            if owner is None and not (d["labelled"] or d["abbreviated"]):
                continue  # an unrelated id/hex run is not a hash declaration
            if (owner is None and source and d["digest"] == source[0]
                    and _cites_selected_source(line, d["start"], source[1], digest_end=d["end"])):
                continue  # A later delivery can still claim the same digest.
            if (owner is None and known_input_digests
                    and _matches_known_input_digest(d["digest"], known_input_digests)
                    and not _is_delivery_clause(line, d["start"], digest_end=d["end"])):
                continue  # Quoting an input/attachment hash is not a fabricated artifact digest.
            if owner is not None:
                bound.add(owner)
            key = (owner, d["digest"])
            if key in seen:
                continue
            seen.add(key)
            claims.append(
                {
                    "path": owner,
                    "digest": d["digest"],
                    "line": lineno,
                    "quote": line.strip()[:200],
                }
            )
        for m in paths:
            token = m.group(0)
            if token in bound:
                continue  # already reported with its digest
            if not _claim_worthy(token, None):
                continue
            key = (token, None)
            if key in seen:
                continue
            seen.add(key)
            claims.append({"path": token, "digest": None, "line": lineno, "quote": line.strip()[:200]})
    return claims


_REVIEW_ANALYSIS_FIELDS = frozenset({"criterion", "method", "expected", "observed", "evidence_ids"})


def _is_review_analysis(value: dict[str, Any]) -> bool:
    """Recognize the existing formal review shape, not a pass/acceptance verdict.

    Analysis text and evidence references in this contract describe a review;
    they do not declare newly delivered files. An incomplete or wrong-shaped
    object keeps the normal claim extraction rules. Additional fields still get
    inspected, including explicit artifacts and file/hash declarations.
    """
    verdict = value.get("verdict")
    checks = value.get("checks")
    findings = value.get("findings")
    if not (isinstance(verdict, str) and verdict in {"pass", "fail", "unverified"}
            and isinstance(checks, list) and checks
            and isinstance(findings, list) and all(isinstance(item, str) for item in findings)):
        return False
    for check in checks:
        if not isinstance(check, dict):
            return False
        if not all(isinstance(check.get(key), str) and check[key].strip()
                   for key in ("criterion", "expected", "observed")):
            return False
        method = check.get("method")
        evidence = check.get("evidence_ids")
        if not (isinstance(method, str) and method in {"inspection", "execution"}
                and isinstance(evidence, list) and evidence
                and all(isinstance(item, str) and item.strip() for item in evidence)):
            return False
    return True


def _json_claims(value: Any, line: int, quote: str) -> list[dict[str, Any]]:
    """Pair explicit file/digest siblings; preserve formal review analysis scope.

    In particular, evidence_ids is a list of independent references. Neither a
    spill locator nor a hash in one element can borrow a path from another.
    """
    claims: list[dict[str, Any]] = []
    if isinstance(value, dict):
        review_analysis = _is_review_analysis(value)
        paths = [(key, token) for key, token in value.items()
                 if key.lower() in _JSON_PATH_KEYS and isinstance(token, str)
                 and any(m.group(0) == token for m in _path_tokens(token))]
        digests = [(key, _digests(f"{key}: {token}")) for key, token in value.items()
                   if key.lower() in _JSON_DIGEST_KEYS and isinstance(token, str)]
        paired: set[str] = set()
        # Multiple different file fields do not identify one owner; leave their
        # hashes unbound rather than guess. Duplicate aliases naming one file do.
        if paths and len({token for _, token in paths}) == 1:
            for key, candidates in digests:
                for digest in candidates:
                    claims.append({"path": paths[0][1], "digest": digest["digest"],
                                   "line": line, "quote": quote})
                if candidates:
                    paired.add(key)
            if paired:
                paired.update(key for key, _ in paths)
        for key, item in value.items():
            if key in paired:
                continue
            if review_analysis and key == "findings":
                continue
            if review_analysis and key == "checks":
                for check in item:
                    declarations = {name: entry for name, entry in check.items()
                                    if name not in _REVIEW_ANALYSIS_FIELDS}
                    claims.extend(_json_claims(declarations, line, quote))
                continue
            if key.lower() in _JSON_DIGEST_KEYS and isinstance(item, str):
                claims.extend(_text_claims(f"{key}: {item}"))
            else:
                claims.extend(_json_claims(item, line, quote))
    elif isinstance(value, list):
        for item in value:
            claims.extend(_json_claims(item, line, quote))
    elif isinstance(value, str):
        claims.extend(_text_claims(value))
    for claim in claims:
        claim["line"], claim["quote"] = line, quote
    return claims


def find_claims(
    text: str,
    *,
    source: tuple[str, str] | None = None,
    known_input_digests: Optional[Iterable[str]] = None,
) -> list[dict[str, Any]]:
    """Keep prose heuristics, but isolate complete JSON documents/fragments.

    The same minified JSON line can contain many unrelated fields and references;
    proximity on that line does not constitute a path/digest declaration.
    """
    normalized_known = _normalize_digest_set(known_input_digests) or None
    decoder = json.JSONDecoder()
    claims: list[dict[str, Any]] = []
    cursor = search = 0
    while match := _JSON_START_RE.search(text, search):
        start = match.start()
        try:
            value, end = decoder.raw_decode(text, start)
        except (ValueError, RecursionError):
            search = start + 1
            continue
        for claim in _text_claims(
            text[cursor:start], source=source, known_input_digests=normalized_known
        ):
            claim["line"] += text.count("\n", 0, cursor)
            claims.append(claim)
        line = text.count("\n", 0, start) + 1
        claims.extend(_json_claims(value, line, text[start:end].strip()[:200]))
        cursor = search = end
    for claim in _text_claims(
        text[cursor:], source=source, known_input_digests=normalized_known
    ):
        claim["line"] += text.count("\n", 0, cursor)
        claims.append(claim)
    seen: set[tuple[Optional[str], Optional[str]]] = set()
    unique = []
    for claim in claims:
        key = (claim["path"], claim["digest"])
        if key not in seen:
            seen.add(key)
            unique.append(claim)
    return unique


def _roots_list(roots: Any) -> list[Path]:
    value = roots() if callable(roots) else roots
    out: list[Path] = []
    for entry in value or []:
        raw = getattr(entry, "path", entry)
        try:
            path = Path(raw).expanduser()
        except TypeError:
            continue
        out.append(path if path.is_absolute() else path.resolve())
    return out


def _inside(candidate: Path, roots: list[Path]) -> bool:
    for root in roots:
        try:
            resolved_root = root.resolve()
            candidate.relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        return True
    return False


def _locate(token: str, roots: list[Path]) -> tuple[Optional[Path], bool]:
    """(candidate path, is it inside a session root?)."""
    try:
        raw = Path(token).expanduser()
    except (OSError, ValueError):
        return None, False
    if raw.is_absolute():
        try:
            resolved = raw.resolve()
        except OSError:
            resolved = raw
        return resolved, _inside(resolved, roots)
    if not roots:
        return None, False
    for root in roots:
        candidate = root / raw
        if _inside(candidate, roots):
            return candidate, True
    return None, False


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _digest_matches(claimed: str, actual: str) -> bool:
    c = claimed.strip().lower().removeprefix("sha256:").removeprefix("sha256=")
    if len(c) >= 64:
        return c[:64] == actual
    return actual.startswith(c)


def _readable_digest(path: Path) -> Optional[str]:
    """sha256 of a regular file, or None when it can't legitimately be hashed."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_DIGEST_BYTES:
            return None
        return _sha256_file(path)
    except OSError:
        return None


class _SameNameIndex:
    """Bounded same-name lookup under the session roots (built on first use).

    Only feeds the "the answer wrote a bare name / a different base dir" case.
    ``truncated`` means the walk hit ``MAX_SCAN_FILES``: a zero-match result is
    then NOT evidence of absence, so the caller must say "unchecked".
    """

    def __init__(self, roots: list[Path]) -> None:
        self._roots = roots
        self._names: Optional[dict[str, list[Path]]] = None
        self.truncated = False
        self.scanned = 0

    def _build(self) -> dict[str, list[Path]]:
        names: dict[str, list[Path]] = {}
        for root in self._roots:
            stack = [root]
            while stack:
                current = stack.pop()
                try:
                    entries = list(current.iterdir())
                except OSError:
                    continue
                for entry in entries:
                    if self.scanned >= MAX_SCAN_FILES:
                        self.truncated = True
                        self._names = names
                        return names
                    self.scanned += 1
                    try:
                        if entry.is_dir():
                            if entry.name not in _SCAN_SKIP_DIRS:
                                stack.append(entry)
                            continue
                    except OSError:
                        continue
                    names.setdefault(entry.name, []).append(entry)
        self._names = names
        return names

    def lookup(self, token: str) -> list[Path]:
        """Paths under the roots matching the claim.

        A bare name matches by basename; a token that carries directories must also
        match as a path suffix (``output/receipt.json``), so a same-name file in an
        unrelated directory is not reported as the answer's artifact.
        """
        if self._names is None:
            self._build()
        assert self._names is not None
        found = sorted(self._names.get(token.rsplit("/", 1)[-1], []))
        if "/" in token:
            return [p for p in found if p.as_posix().endswith("/" + token)]
        return found


def _verify_one(
    claim: dict[str, Any],
    roots: list[Path],
    index: _SameNameIndex,
) -> dict[str, Any]:
    token = claim.get("path")
    digest = claim.get("digest")
    verdict: dict[str, Any] = {
        "path": token,
        "digest_claimed": digest,
        "line": claim.get("line"),
    }
    if not token:
        verdict.update(status="unchecked", reason="只给了哈希，没给文件")
        return verdict
    if not roots:
        verdict.update(status="unchecked", reason="本次会话没有可读目录")
        return verdict

    target, inside = _locate(token, roots)
    if target is not None and not inside:
        # Absolute path outside every session root: we never read it, so we never judge it.
        verdict.update(status="unchecked", reason="不在本次会话的目录范围内")
        return verdict
    if target is not None and target.exists():
        if not target.is_file():
            verdict.update(status="unchecked", reason="不是普通文件")
            return verdict
        verdict["resolved"] = str(target)
        verdict["resolved_as"] = "written"
        if not digest:
            verdict["status"] = "exists"
            return verdict
        actual = _readable_digest(target)
        if actual is None:
            verdict.pop("resolved", None)
            verdict.pop("resolved_as", None)
            verdict.update(status="unchecked", reason="文件无法复算（读取失败或超出大小上限）")
            return verdict
        verdict["digest_actual"] = actual
        verdict["status"] = "ok" if _digest_matches(digest, actual) else "digest_mismatch"
        return verdict

    candidates = index.lookup(token)
    if candidates:
        verdict["candidates"] = [str(c) for c in candidates[:MAX_CANDIDATES]]
    if not digest:
        if not candidates:
            if index.truncated:
                verdict.update(status="unchecked", reason="会话文件索引已达扫描上限")
            else:
                verdict.update(status="missing", reason="盘上没有这个文件")
            return verdict
        verdict.update(
            status="unchecked",
            reason="按答复所写解析不到，会话内另有同名文件（无法确定指哪一个）",
        )
        return verdict

    hashed: list[tuple[Path, str]] = []
    for candidate in candidates[:MAX_CANDIDATES]:
        actual = _readable_digest(candidate)
        if actual:
            hashed.append((candidate, actual))
    matched = next((pair for pair in hashed if _digest_matches(digest, pair[1])), None)
    if matched is not None:
        verdict["resolved"] = str(matched[0])
        verdict["resolved_as"] = "same-name"
        verdict["digest_actual"] = matched[1]
        verdict["status"] = "ok"
        return verdict
    if hashed:
        verdict["resolved"] = str(hashed[0][0])
        verdict["resolved_as"] = "same-name"
        verdict["digest_actual"] = hashed[0][1]
        verdict["status"] = "digest_mismatch"
        return verdict
    if candidates:
        verdict.update(status="unchecked", reason="会话内的同名文件无法复算")
        return verdict
    if index.truncated:
        verdict.update(status="unchecked", reason="会话文件索引已达扫描上限")
        return verdict
    verdict.update(status="missing", reason="盘上没有这个文件")
    return verdict


def verify_claims(claims: Iterable[dict[str, Any]], roots: Any) -> list[dict[str, Any]]:
    root_paths = _roots_list(roots)
    index = _SameNameIndex(root_paths)
    return [_verify_one(claim, root_paths, index) for claim in claims]


def _short(value: str) -> str:
    return value[:8] + "…" if len(value) > 8 else value


def _display(value: Optional[str], roots: list[Path]) -> str:
    """Show a resolved path relative to its session root (absolute only as a fallback)."""
    if not value:
        return ""
    path = Path(value)
    variants = [path]
    try:
        variants.append(path.resolve())
    except OSError:
        pass
    for variant in variants:
        for root in roots:
            for base in (root, _resolved(root)):
                try:
                    return variant.relative_to(base).as_posix()
                except (OSError, ValueError):
                    continue
    return str(path)


def _resolved(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def _display_claim(token: Optional[str], roots: list[Path]) -> str:
    """An absolute claim inside a root is shown relative, as the model meant it."""
    if not token:
        return ""
    if Path(token).is_absolute():
        return _display(token, roots)
    return token


def counts_of(verdicts: Iterable[dict[str, Any]]) -> dict[str, Any]:
    items = list(verdicts)
    return {
        "claims": len(items),
        "ok": sum(1 for v in items if v.get("status") in ("exists", "ok")),
        "mismatch": sum(1 for v in items if v.get("status") in ("missing", "digest_mismatch")),
        "unchecked": sum(1 for v in items if v.get("status") == "unchecked"),
    }


def render_block(
    verdicts: list[dict[str, Any]],
    *,
    roots: Optional[list[Path]] = None,
    truncated: bool = False,
    scanned: int = 0,
    scan_truncated: bool = False,
    now: Optional[datetime] = None,
) -> Optional[str]:
    """The block appended to the visible answer, or None when there is nothing to say.

    Silence rules: a purely existing path list with no digest claim is ordinary
    prose and gets no block; anything else (a mismatch, an unverifiable claim, or
    any digest claim — the case the user cannot check by eye) renders.
    """
    if not verdicts:
        return None
    mismatches = [v for v in verdicts if v.get("status") in ("missing", "digest_mismatch")]
    unchecked = [v for v in verdicts if v.get("status") == "unchecked"]
    confirmed = [v for v in verdicts if v.get("status") in ("exists", "ok")]
    if not (mismatches or unchecked or any(v.get("digest_claimed") for v in verdicts)):
        return None

    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"{_LABEL} {stamp}"]
    for v in mismatches:
        path = _display_claim(v.get("path"), roots or [])
        if v.get("status") == "missing":
            where = f"；已扫会话内 {scanned} 个文件" if scanned else ""
            lines.append(f"- ✗ 会话目录里没有这个文件：{path}{where}")
        else:
            where = ""
            if v.get("resolved_as") == "same-name" and v.get("resolved"):
                where = f"，会话内同名文件 {_display(v.get('resolved'), roots or [])} 也不是此值"
            lines.append(
                f"- ✗ 哈希不符：{path}（答复 {_short(v.get('digest_claimed') or '')}"
                f"、盘上 {_short(v.get('digest_actual') or '')}{where}）"
            )
    for v in unchecked:
        shown = _display_claim(v.get("path"), roots or []) or "（答复里的哈希）"
        extra = ""
        if v.get("candidates"):
            extra = "；会话内同名文件：" + "、".join(
                _display(c, roots or []) for c in v["candidates"]
            )
        lines.append(f"- ？ 未核对：{shown}（{v.get('reason')}{extra}）")
    for v in confirmed:
        path = _display_claim(v.get("path"), roots or [])
        if v.get("digest_actual"):
            where = ""
            if v.get("resolved_as") == "same-name":
                where = f"；盘上实际位置 {_display(v.get('resolved'), roots or [])}"
            lines.append(
                f"- ✓ 存在且 sha256 相符：{path}（{_short(v['digest_actual'])}{where}）"
            )
        elif v.get("resolved_as") == "same-name":
            lines.append(f"- ✓ 存在：{path}（盘上实际位置 {_display(v.get('resolved'), roots or [])}）")
        else:
            lines.append(f"- ✓ 存在：{path}（答复未给哈希，未复算字节）")
    totals = counts_of(verdicts)
    summary = f"共核对 {totals['claims']} 项：✓ {totals['ok']} / ✗ {totals['mismatch']} / ？ {totals['unchecked']}。"
    if truncated:
        summary += f" 答复中的产物说法超过 {MAX_CLAIMS} 项，仅核对前 {MAX_CLAIMS} 项。"
    if scan_truncated:
        summary += f" 同名文件扫描达到上限（{MAX_SCAN_FILES} 个文件），“没找到”不再等于不存在。"
    lines.append(summary)
    lines.append(_FOOTER)
    return "\n".join(lines)


def check_answer(
    text: str,
    roots: Any,
    *,
    max_claims: int = MAX_CLAIMS,
    now: Optional[datetime] = None,
    selected_source_sha256: str = "",
    selected_source_asset_id: str = "",
    input_messages: Any = None,
    input_digests: Optional[Iterable[str]] = None,
) -> dict[str, Any]:
    source_sha = selected_source_sha256.lower().removeprefix("sha256:")
    source = (source_sha, selected_source_asset_id) if re.fullmatch(r"[0-9a-f]{64}", source_sha) else None
    known_digests = extract_input_digests(input_messages) | _normalize_digest_set(input_digests)
    claims = find_claims(text or "", source=source, known_input_digests=known_digests or None)
    truncated = len(claims) > max_claims
    root_paths = _roots_list(roots)
    index = _SameNameIndex(root_paths)
    verdicts = [_verify_one(claim, root_paths, index) for claim in claims[:max_claims]]
    return {
        "block": render_block(
            verdicts,
            roots=root_paths,
            truncated=truncated,
            scanned=index.scanned,
            scan_truncated=index.truncated,
            now=now,
        ),
        "verdicts": verdicts,
        "counts": counts_of(verdicts),
        "truncated": truncated,
        "scanned_files": index.scanned,
        "scan_truncated": index.truncated,
    }


def annotate_answer(
    text: str,
    roots: Any,
    *,
    max_claims: int = MAX_CLAIMS,
    now: Optional[datetime] = None,
    selected_source_sha256: str = "",
    selected_source_asset_id: str = "",
    input_messages: Any = None,
    input_digests: Optional[Iterable[str]] = None,
) -> tuple[str, Optional[dict[str, Any]]]:
    """(visible text, machine payload). Payload is None when nothing was checked."""
    result = check_answer(text, roots, max_claims=max_claims, now=now,
                          selected_source_sha256=selected_source_sha256,
                          selected_source_asset_id=selected_source_asset_id,
                          input_messages=input_messages,
                          input_digests=input_digests)
    block = result["block"]
    if not block:
        return text, None
    annotated = f"{(text or '').rstrip()}\n\n{block}"
    return annotated, {
        "counts": result["counts"],
        "verdicts": result["verdicts"],
        "truncated": result["truncated"],
        "scanned_files": result["scanned_files"],
        "scan_truncated": result["scan_truncated"],
        "basis": "existence+sha256",
    }


def make_answer_auditor(
    roots: Any,
    *,
    selected_judgment: Optional[Callable[[], Optional[dict[str, Any]]]] = None,
    input_messages: Optional[Callable[[], Any]] = None,
) -> Callable[[str], Optional[tuple[str, Optional[dict[str, Any]]]]]:
    """Bind an auditor to a session's roots (an iterable of paths/RootDirs, or a
    zero-arg callable returning a live one, so a folder added mid-session counts).

    Never raises: a broken claim check must not be able to break a turn — it
    degrades to "no annotation" (the pre-fix behavior) rather than a failed turn.
    """

    def auditor(text: str) -> Optional[tuple[str, Optional[dict[str, Any]]]]:
        try:
            attribution = selected_judgment() if selected_judgment else None
            source_sha256 = ""
            source_asset_id = ""
            if attribution and attribution.get("selection_mode") == "selected":
                digest = attribution.get("asset_sha256")
                if isinstance(digest, str):
                    source_sha256 = digest
                asset_id = attribution.get("asset_id")
                if isinstance(asset_id, str):
                    source_asset_id = asset_id
            messages = input_messages() if input_messages else None
            return annotate_answer(text, roots, selected_source_sha256=source_sha256,
                                   selected_source_asset_id=source_asset_id,
                                   input_messages=messages)
        except Exception:  # noqa: BLE001 — best-effort backstop, never a turn breaker
            return None

    return auditor
