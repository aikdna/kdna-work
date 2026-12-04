"""Cross-device Soul KDNA parser & 4-bucket semantic/canonical diff engine.

Decrypts and inspects incoming ``.kdna`` files strictly in ephemeral memory/0700
temp directories (supports both passphrase-protected Container 0.6.0 AEAD
``.kdna`` and plaintext ``.kdna`` across Desktop and iOS ``kdna.draft/1`` shapes).

Diff buckets:
* ``added`` — no matching local topic/judgment
* ``identical`` — matching judgment conclusion with no new boundaries
* ``boundary_enrichment`` — matching conclusion plus >=1 genuinely new boundary
* ``conflict`` — matching local topic with a substantively different conclusion
"""

from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import unicodedata
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional

from .memory.bitemporal import clean_text, is_near_duplicate, tokenize_bilingual
from .tools import kdna_native as _native
from .tools.kdna_protection import _remove_tree

MAX_IMPORT_KDNA_BYTES = 24 * 1024 * 1024

_GENESIS_IDS = frozenset({"genesis:mirror", "soul:genesis"})
_GENESIS_PHRASES = (
    "本文件为本机加密的个人认知底稿初始版本",
    "Soul KDNA 不把大模型的输出当作本人观点",
    "Soul KDNA never treats model replies as your own views",
    "个人认知底稿初始声明",
    "这份 Soul KDNA 如何演进并代表我的判断",
    "How does this Soul KDNA evolve and represent my judgments",
)

_BOUNDARY_SPLIT_RE = re.compile(r"[；;\n]+")
_PUNCT_STRIP_RE = re.compile(r"[^\w\u3400-\u9fff\uf900-\ufaff]+", re.UNICODE)


class SoulImportError(Exception):
    """Structured error raised while parsing/decrypting an incoming ``.kdna``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _norm_compare(text: str) -> str:
    norm = unicodedata.normalize("NFKC", clean_text(text)).lower()
    return _PUNCT_STRIP_RE.sub("", norm)


def _split_boundaries(raw: Any) -> list[str]:
    """Normalize boundary string or list into deduplicated concise boundary items."""
    items: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        for piece in _BOUNDARY_SPLIT_RE.split(clean_text(val)):
            cleaned = piece.strip()
            if not cleaned:
                continue
            key = _norm_compare(cleaned)
            if key and key not in seen:
                seen.add(key)
                items.append(cleaned)

    if isinstance(raw, str):
        _add(raw)
    elif isinstance(raw, list):
        for elem in raw:
            if isinstance(elem, str):
                _add(elem)
            elif isinstance(elem, dict) and elem.get("statement"):
                _add(str(elem["statement"]))
    return items


def _topic_similarity(q_a: str, q_b: str) -> float:
    na, nb = _norm_compare(q_a), _norm_compare(q_b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if is_near_duplicate(q_a, q_b):
        return 0.92
    if len(min(na, nb, key=len)) >= 4 and (na in nb or nb in na):
        return 0.85
    ta, tb = tokenize_bilingual(q_a), tokenize_bilingual(q_b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if not inter:
        return 0.0
    jaccard = inter / len(ta | tb)
    contain = inter / min(len(ta), len(tb))
    return max(jaccard, contain * 0.78)


def _conclusions_match(stmt_a: str, stmt_b: str) -> bool:
    na, nb = _norm_compare(stmt_a), _norm_compare(stmt_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    return bool(is_near_duplicate(stmt_a, stmt_b))


def _is_genesis_judgment(jid: str, focus: str, statement: str) -> bool:
    if clean_text(jid).lower() in _GENESIS_IDS:
        return True
    combined = f"{focus}\n{statement}"
    return any(phrase in combined for phrase in _GENESIS_PHRASES)


def _extract_sections_map(extensions: Any) -> dict[str, str]:
    """Parse ``kdna.reading-sections/1`` extension -> ``{judgment_id: section_title}``."""
    out: dict[str, str] = {}
    if not isinstance(extensions, list):
        return out

    def _field_val(fields: Any, name: str) -> Any:
        if not isinstance(fields, list):
            return None
        for f in fields:
            if isinstance(f, dict) and f.get("name") == name:
                return f.get("value")
        return None

    for ext in extensions:
        if not isinstance(ext, dict):
            continue
        if ext.get("definition") != "kdna.reading-sections/1":
            continue
        val = ext.get("value")
        if not isinstance(val, dict):
            continue
        sec_list = _field_val(val.get("fields"), "sections")
        if not isinstance(sec_list, dict) or not isinstance(sec_list.get("items"), list):
            continue
        for item in sec_list["items"]:
            if not isinstance(item, dict):
                continue
            fields = item.get("fields")
            title_v = _field_val(fields, "title")
            jids_v = _field_val(fields, "judgment_ids")
            title = str(title_v.get("value") or "").strip() if isinstance(title_v, dict) else ""
            if not title or not isinstance(jids_v, dict):
                continue
            for j_item in jids_v.get("items") or []:
                if isinstance(j_item, dict) and j_item.get("value"):
                    out[str(j_item["value"]).strip()] = title
    return out


def _detect_source_terminal(
    manifest: dict[str, Any],
    decl_val: dict[str, Any],
    closure: list[dict[str, Any]],
    filename: str,
) -> str:
    # 1. Check asset keywords for `terminal:<label>`
    for kw_src in (decl_val.get("keywords"), manifest.get("keywords")):
        if isinstance(kw_src, list):
            for kw in kw_src:
                s = clean_text(str(kw or ""))
                if s.lower().startswith("terminal:") and len(s) > len("terminal:"):
                    return s.split(":", 1)[1].strip()[:48]

    # 2. Check source nodes (`identity` containing `origin_terminal=...` or iOS markers)
    ios_hint = False
    for node in closure:
        if not isinstance(node, dict):
            continue
        role = node.get("role")
        val = node.get("value") if isinstance(node.get("value"), dict) else {}
        if role == "source":
            identity = str(val.get("identity") or "")
            for line in identity.splitlines():
                if line.strip().lower().startswith("origin_terminal="):
                    candidate = line.split("=", 1)[1].strip()
                    if candidate:
                        return candidate[:48]
            if "device_fingerprint=" in identity or str(val.get("id") or "").startswith("source:fork-"):
                ios_hint = True
        elif role == "actor":
            if str(val.get("name") or "") in ("Soul Owner", "本人"):
                ios_hint = True

    if ios_hint:
        return "iOS 端"
    stem = Path(filename or "").stem.strip()
    if stem:
        return stem[:48]
    return "外部设备"


def parse_kdna_bytes(
    raw_bytes: bytes,
    *,
    passphrase: Optional[str] = None,
    filename: str = "",
) -> dict[str, Any]:
    """Decrypt (when protected) and parse a Container 0.6.0 ``.kdna`` into structured Soul records."""
    if not raw_bytes:
        raise SoulImportError("SOUL_IMPORT_INVALID", "Imported .kdna payload is empty")
    if len(raw_bytes) > MAX_IMPORT_KDNA_BYTES:
        raise SoulImportError(
            "SOUL_IMPORT_TOO_LARGE",
            f"Imported .kdna exceeds {MAX_IMPORT_KDNA_BYTES // (1024 * 1024)} MB limit",
        )

    tmp_root = Path(tempfile.mkdtemp(prefix="kdna-soul-import-"))
    try:
        os.chmod(tmp_root, 0o700)
        incoming_path = tmp_root / "incoming.kdna"
        incoming_path.write_bytes(raw_bytes)
        os.chmod(incoming_path, 0o600)

        plain_path = incoming_path
        clean_pass = passphrase if isinstance(passphrase, str) and passphrase != "" else None

        # Detect whether incoming .kdna is plaintext or passphrase-protected Container 0.6.0 AEAD.
        # Protected containers are still zip archives containing an outer envelope, so always probe
        # with unauthenticated `_native.inspect` first.
        unauth_insp = _native.inspect(str(incoming_path))
        if unauth_insp.get("ok"):
            plain_path = incoming_path
        else:
            if not clean_pass:
                if zipfile.is_zipfile(incoming_path):
                    raise SoulImportError(
                        "SOUL_IMPORT_PASSPHRASE_REQUIRED",
                        "This .kdna file is encrypted; please supply its passphrase to preview",
                    )
                raise SoulImportError(
                    "SOUL_IMPORT_UNREADABLE",
                    str(unauth_insp.get("message") or unauth_insp.get("error") or "Invalid .kdna file"),
                )
            decrypted_path = tmp_root / "decrypted.kdna"
            unprot = _native.unprotect(
                str(incoming_path),
                str(decrypted_path),
                passphrase=clean_pass,
            )
            if not unprot.get("ok") or not decrypted_path.is_file():
                raise SoulImportError(
                    "SOUL_IMPORT_DECRYPT_FAILED",
                    "Could not decrypt .kdna with the provided passphrase",
                )
            plain_path = decrypted_path

        manifest: dict[str, Any] = {}
        try:
            with zipfile.ZipFile(plain_path) as zf:
                if "kdna.json" in zf.namelist():
                    manifest = json.loads(zf.read("kdna.json").decode("utf-8"))
        except Exception:
            manifest = {}

        whole = _native.read(str(plain_path), "whole_asset", 2_000_000, view="body")
        if not whole.get("ok"):
            raise SoulImportError(
                "SOUL_IMPORT_UNREADABLE",
                str(whole.get("message") or whole.get("error") or "Unable to read .kdna container"),
            )

        whole_content = (
            whole.get("content")
            if isinstance(whole.get("content"), dict)
            else (whole.get("envelope") or {}).get("content") or {}
        )
        decls = whole_content.get("declarations") or []
        decl_val: dict[str, Any] = {}
        for d in decls:
            if isinstance(d, dict) and isinstance(d.get("value"), dict):
                decl_val = d["value"]
                break

        fp_asset = whole.get("asset") if isinstance(whole.get("asset"), dict) else {}
        source_asset_id = str(
            fp_asset.get("asset_id")
            or decl_val.get("asset_id")
            or manifest.get("asset_id")
            or "asset:unknown"
        )
        source_version = str(
            fp_asset.get("asset_version")
            or decl_val.get("version")
            or manifest.get("version")
            or "1.0.0"
        )

        # Hydrate all catalog judgments via exact_selection to retrieve full bodies,
        # per-judgment boundaries, and reasons (both string and {statement, role}).
        catalog = whole_content.get("catalog") or whole.get("catalog") or []
        catalog_ids = [
            str(row["judgment_id"])
            for row in catalog
            if isinstance(row, dict) and row.get("judgment_id")
        ]

        detail_closure: list[dict[str, Any]] = []
        if catalog_ids:
            exact = _native.read(
                str(plain_path),
                "exact_selection",
                4_000_000,
                view="body",
                selection={
                    "asset_id": source_asset_id,
                    "asset_version": source_version,
                    "judgment_ids": catalog_ids,
                },
            )
            if exact.get("ok"):
                ex_content = (
                    exact.get("content")
                    if isinstance(exact.get("content"), dict)
                    else (exact.get("envelope") or {}).get("content") or {}
                )
                detail_closure = ex_content.get("closure") or []

        whole_closure = whole_content.get("closure") or []
        all_nodes = detail_closure if detail_closure else whole_closure
        combined_nodes = [*whole_closure, *detail_closure]

        section_title_by_jid = _extract_sections_map(decl_val.get("extensions"))
        source_terminal = _detect_source_terminal(manifest, decl_val, combined_nodes, filename)

        # Collect per-judgment boundaries and reasons
        boundaries_by_jid: dict[str, list[str]] = {}
        reasons_by_jid: dict[str, list[str]] = {}
        judgments_by_id: dict[str, dict[str, Any]] = {}
        judgment_order: list[str] = []

        for node in combined_nodes:
            if not isinstance(node, dict):
                continue
            role = node.get("role")
            val = node.get("value") if isinstance(node.get("value"), dict) else {}
            owner_jid = node.get("owner_judgment_id")

            if role == "boundary":
                stmt = clean_text(str(val.get("statement") or ""))
                if not stmt:
                    continue
                applies_to = val.get("applies_to") if isinstance(val.get("applies_to"), dict) else {}
                target_jids: list[str] = []
                if applies_to.get("kind") == "judgments":
                    target_jids.extend(
                        str(j) for j in (applies_to.get("judgment_refs") or []) if j
                    )
                elif owner_jid:
                    target_jids.append(str(owner_jid))
                for tj in target_jids:
                    boundaries_by_jid.setdefault(tj, [])
                    for piece in _split_boundaries(stmt):
                        if piece not in boundaries_by_jid[tj]:
                            boundaries_by_jid[tj].append(piece)

            elif role == "reason":
                stmt = clean_text(str(val.get("statement") or ""))
                if not stmt:
                    continue
                jref = str(val.get("judgment_ref") or owner_jid or "").strip()
                if jref:
                    reasons_by_jid.setdefault(jref, [])
                    if stmt not in reasons_by_jid[jref]:
                        reasons_by_jid[jref].append(stmt)

        for node in all_nodes:
            if not isinstance(node, dict) or node.get("role") != "judgment":
                continue
            val = node.get("value") if isinstance(node.get("value"), dict) else {}
            jid = str(
                val.get("id")
                or (node.get("target") or {}).get("id")
                or node.get("owner_judgment_id")
                or node.get("id")
                or ""
            ).strip()
            if not jid or jid in judgments_by_id:
                continue
            core_expr = val.get("core_expression") if isinstance(val.get("core_expression"), dict) else {}
            statement = clean_text(str(core_expr.get("statement") or val.get("statement") or ""))
            focus = clean_text(str(val.get("focus") or ""))
            scope_raw = val.get("scope")
            applies_when = clean_text(
                str(scope_raw.get("statement") if isinstance(scope_raw, dict) else (scope_raw or ""))
            )
            if not statement or _is_genesis_judgment(jid, focus, statement):
                continue

            # Recover true topic title (prefer section title so iOS multi-judgment ` · snippet` collapses cleanly)
            topic_title = section_title_by_jid.get(jid) or focus or "未命名议题"
            if jid not in section_title_by_jid and " · " in topic_title:
                topic_title = topic_title.split(" · ", 1)[0].strip() or topic_title

            # Inline reasons fallback if present directly on judgment value
            inline_reasons: list[str] = []
            for r in val.get("reasons") or []:
                if isinstance(r, str) and clean_text(r):
                    inline_reasons.append(clean_text(r))
                elif isinstance(r, dict) and clean_text(str(r.get("statement") or "")):
                    inline_reasons.append(clean_text(str(r.get("statement") or "")))
            merged_reasons = list(dict.fromkeys([*(reasons_by_jid.get(jid) or []), *inline_reasons]))

            judgments_by_id[jid] = {
                "judgment_id": jid,
                "topic_title": topic_title,
                "conclusion": statement,
                "applies_when": applies_when,
                "boundaries": list(boundaries_by_jid.get(jid) or []),
                "reasons": merged_reasons,
            }
            judgment_order.append(jid)

        ordered_records: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for jid in catalog_ids:
            if jid in judgments_by_id and jid not in seen_ids:
                ordered_records.append(judgments_by_id[jid])
                seen_ids.add(jid)
        for jid in judgment_order:
            if jid not in seen_ids:
                ordered_records.append(judgments_by_id[jid])
                seen_ids.add(jid)

        return {
            "source_asset_id": source_asset_id,
            "source_terminal": source_terminal,
            "source_version": source_version,
            "records": ordered_records,
        }
    finally:
        _remove_tree(tmp_root)


def decode_kdna_b64(content_b64: str) -> bytes:
    if not isinstance(content_b64, str) or not content_b64.strip():
        raise SoulImportError("SOUL_IMPORT_INVALID", "content_b64 is required")
    try:
        return base64.b64decode(content_b64.strip(), validate=False)
    except Exception as exc:
        raise SoulImportError("SOUL_IMPORT_INVALID", "content_b64 is not valid base64") from exc


def compute_soul_diff(
    incoming: dict[str, Any],
    local_topics: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute a 4-bucket semantic + canonical diff against live confirmed Soul topics."""
    counts = {
        "added": 0,
        "identical": 0,
        "boundary_enrichment": 0,
        "conflict": 0,
    }
    items: list[dict[str, Any]] = []

    for idx, rec in enumerate(incoming.get("records") or [], start=1):
        topic_title = clean_text(rec.get("topic_title") or "")
        inc_conclusion = clean_text(rec.get("conclusion") or "")
        inc_boundaries = _split_boundaries(rec.get("boundaries") or [])
        inc_reasons = [clean_text(r) for r in (rec.get("reasons") or []) if clean_text(r)]
        inc_applies = clean_text(rec.get("applies_when") or "")
        if not topic_title or not inc_conclusion:
            continue

        # 1. Search for exact/near-duplicate conclusion match across all local topics first
        matched_topic: Optional[dict[str, Any]] = None
        matched_judgment: Optional[dict[str, Any]] = None

        for topic in local_topics:
            for j in topic.get("judgments") or []:
                if _conclusions_match(j.get("statement") or "", inc_conclusion):
                    matched_topic = topic
                    matched_judgment = j
                    break
            if matched_judgment is not None:
                break

        # 2. If no conclusion match, look for best matching local topic by question similarity
        if matched_judgment is None:
            best_score = 0.0
            best_topic: Optional[dict[str, Any]] = None
            for topic in local_topics:
                score = _topic_similarity(topic.get("question") or "", topic_title)
                if score > best_score:
                    best_score = score
                    best_topic = topic
            if best_topic is not None and best_score >= 0.55:
                matched_topic = best_topic
                local_judgments = best_topic.get("judgments") or []
                if local_judgments:
                    matched_judgment = local_judgments[0]

        if matched_topic is None or matched_judgment is None:
            bucket = "added"
            local_topic_id = None
            local_topic_title = None
            local_judgment_id = None
            local_conclusion = None
            local_boundaries: list[str] = []
        else:
            local_topic_id = str(matched_topic.get("id") or "") or None
            local_topic_title = clean_text(matched_topic.get("question") or "") or None
            local_judgment_id = str(matched_judgment.get("id") or "") or None
            local_conclusion = clean_text(matched_judgment.get("statement") or "") or None
            raw_local_bounds = matched_judgment.get("boundaries") or matched_judgment.get("boundary") or ""
            local_boundaries = _split_boundaries(raw_local_bounds)

            if _conclusions_match(local_conclusion or "", inc_conclusion):
                # Check if incoming brings any genuinely new boundaries not already present locally
                local_norm_bounds = {_norm_compare(b) for b in local_boundaries}
                new_bounds = [
                    b
                    for b in inc_boundaries
                    if _norm_compare(b)
                    and not any(
                        _norm_compare(b) == lb or _norm_compare(b) in lb or lb in _norm_compare(b)
                        for lb in local_norm_bounds
                    )
                ]
                bucket = "boundary_enrichment" if new_bounds else "identical"
            else:
                bucket = "conflict"

        counts[bucket] += 1
        item: dict[str, Any] = {
            "item_id": f"item-{idx}-{uuid.uuid4().hex[:6]}",
            "bucket": bucket,
            "topic_title": topic_title,
            "incoming_conclusion": inc_conclusion,
            "incoming_boundaries": inc_boundaries,
            "incoming_reasons": inc_reasons,
            "incoming_applies_when": inc_applies,
        }
        if local_topic_id is not None:
            item["local_topic_id"] = local_topic_id
        if local_topic_title is not None:
            item["local_topic_title"] = local_topic_title
        if local_judgment_id is not None:
            item["local_judgment_id"] = local_judgment_id
        if local_conclusion is not None:
            item["local_conclusion"] = local_conclusion
        if local_boundaries or local_topic_id is not None:
            item["local_boundaries"] = local_boundaries
        items.append(item)

    return {
        "preview_id": f"imp-{uuid.uuid4().hex[:12]}",
        "source_asset_id": incoming["source_asset_id"],
        "source_terminal": incoming["source_terminal"],
        "source_version": incoming["source_version"],
        "counts": counts,
        "items": items,
    }
