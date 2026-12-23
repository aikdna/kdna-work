"""F6 — 1-Click feedback-to-judgment loop (K14-compliant) and asset-task attribution.

Core invariants:
1. K14 hard red line: ``propose_judgment_from_feedback`` ONLY generates and stores
   a structured ``draft_proposal`` in the user's state directory. It NEVER writes a
   ``.kdna`` file or mutates the judgment library.
2. Explicit user confirmation: ``confirm_judgment_proposal`` refuses unless
   ``confirmed_by_user is True`` (strict boolean), then routes exclusively through
   the existing ``kdna_authoring.create_from_draft`` or ``kdna_revision.revise_from_draft``
   channels so new versions (e.g. ``1.0.0 -> 1.0.1``) are created cleanly while
   older versions stay untouched.
3. Bidirectional attribution: ``list_tasks_using_asset`` scans persisted task
   bindings and accurately distinguishes ``exact_read_effective`` (verified exact
   read delivered to execution) from ``authorized_only`` (selected/authorized
   without an effective exact-read execution attempt), returning timestamps and
   one-click rerun comparison metadata.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .kdna_creation_studio import (
    DRAFT_ANSWER_KINDS,
    CreationStudioStore,
    _extract_json_object,
    _normalize_exceptions_arg,
    _normalize_string_list,
    create_studio_session,
    ingest_material,
)
from .secrets import state_dir as default_state_dir
from .tools import kdna_native as _native
from .tools.kdna_authoring import ANSWER_KINDS, FORM_CAPABILITY, create_from_draft, normalize_version
from .tools.kdna_library import KdnaLibrary
from .tools.kdna_revision import revise_from_draft

CompleteFn = Callable[..., Any]

TRIAGE_FIX_ONCE = "fix_once"
TRIAGE_ONE_TIME_EXCEPTION = "one_time_exception"
TRIAGE_PERSIST_KDNA = "persist_kdna"
TRIAGE_OPTIONS = (TRIAGE_FIX_ONCE, TRIAGE_ONE_TIME_EXCEPTION, TRIAGE_PERSIST_KDNA)

_FEEDBACK_DISTILL_SYSTEM = """You are a KDNA judgment distillation compiler.
The user just gave corrective feedback on a task output. Distill the feedback into
one crisp, reusable candidate judgment (preserving the user's exact stance — never
inventing opinions they did not express).

Return ONLY a JSON object (no prose, no markdown fences) with keys:
  title                 string   short work/standard title
  focus                 string   the specific question this judgment answers
  statement             string   clear, crisp judgment conclusion or rule
  applies_when          string   conditions where this judgment applies
  boundaries            string   explicit limits / when NOT to apply ("" if none)
  exceptions            array    optional [{when, statement, then: "waive"|"replace_boundary", replace_boundary?}]
  reasons               array    1-3 concise rationales grounded in the feedback
  form                  string   "conclusion" or "rule"
  answer_kind           string   Core AnswerKind (guidance, preference, determination, evaluation, diagnosis, stance, applicability, etc.)
  triage_recommendation string   one of "fix_once", "one_time_exception", "persist_kdna"
  triage_reason         string   brief human explanation of the triage recommendation

Write in the same language as the user's feedback."""

PROPOSALS_FILENAME = "kdna_feedback_proposals.json"
PROPOSALS_SCHEMA_VERSION = 1

STATUS_DRAFT_PROPOSAL = "draft_proposal"
STATUS_CONFIRMING = "confirming"
STATUS_CONFIRMED = "confirmed"
STATUS_DISCARDED = "discarded"

MODE_REVISE_EXISTING = "revise_existing"
MODE_CREATE_NEW = "create_new"

ATTRIBUTION_EFFECTIVE = "exact_read_effective"
ATTRIBUTION_AUTHORIZED_ONLY = "authorized_only"

_STORE_LOCK = threading.RLock()

_RULE_CUES = re.compile(
    r"(?:必须|应当|应该|不要|不得|禁止|优先|先写|先给|一律|务必|总是|永远|"
    r"\bmust\b|\bshould\b|\bnever\b|\balways\b|\bdo not\b|\bdon't\b|\bavoid\b)",
    re.IGNORECASE,
)
_CONFLICT_CUES = re.compile(
    r"(?:不要再|不再|改为|改成|推翻|纠正|别再|取消|替换成|相反|不能再|"
    r"\binstead of\b|\bstop\b|\bno longer\b|\boverride\b|\breplace\b|\bdon't\b)",
    re.IGNORECASE,
)
_EXCEPTION_CUES = re.compile(
    r"(?:除非|除了|例外|仅在|只有在|但当|特殊情况|"
    r"\bunless\b|\bexcept\b|\bonly when\b|\bedge case\b|\bexception\b)",
    re.IGNORECASE,
)
_WHY_SPLIT = re.compile(r"(?:因为|由于|理由是|原因是|\bbecause\b|\bsince\b)", re.IGNORECASE)
_CONDITION_SPLIT = re.compile(
    r"(?:当|如果|在.+?时|适用于|针对|\bwhen\b|\bif\b|\bfor\b)",
    re.IGNORECASE,
)
_POSITIVE_POLARITY = re.compile(r"(?:必须|总是|优先|保留|先写|先给|始终|\balways\b|\bmust\b|\bkeep\b)", re.IGNORECASE)
_NEGATIVE_POLARITY = re.compile(r"(?:不要|不得|禁止|删除|省去|跳过|别|\bnever\b|\bdo not\b|\bdon't\b|\bavoid\b|\bskip\b)", re.IGNORECASE)


def _now_iso(override: Optional[str] = None) -> str:
    if isinstance(override, str) and override.strip():
        return override.strip()
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _resolve_state_dir(state_dir: Optional[str | Path]) -> Path:
    if state_dir is None:
        return default_state_dir()
    return Path(state_dir).expanduser()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_proposals_file(state_root: Path) -> dict[str, Any]:
    path = state_root / PROPOSALS_FILENAME
    if not path.is_file():
        return {"schema_version": PROPOSALS_SCHEMA_VERSION, "proposals": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("proposals"), list):
            return raw
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return {"schema_version": PROPOSALS_SCHEMA_VERSION, "proposals": []}


def _save_proposals_file(state_root: Path, data: dict[str, Any]) -> None:
    data["schema_version"] = PROPOSALS_SCHEMA_VERSION
    data["updated_at"] = _now_iso()
    _atomic_write_json(state_root / PROPOSALS_FILENAME, data)


def _version_tuple(version: str) -> tuple[int, int, int]:
    normalized, _ = normalize_version(version)
    major, minor, patch = (int(part) for part in normalized.split("."))
    return (major, minor, patch)


def _bump_patch_version(base_version: str, existing_versions: Optional[set[str]] = None) -> str:
    major, minor, patch = _version_tuple(base_version)
    taken = set(existing_versions or ())
    patch += 1
    candidate = f"{major}.{minor}.{patch}"
    while candidate in taken:
        patch += 1
        candidate = f"{major}.{minor}.{patch}"
    return candidate


def _extract_existing_judgment_snapshot(
    library: KdnaLibrary,
    entry: dict[str, Any],
    judgment_id: Optional[str],
) -> dict[str, Any]:
    """Best-effort read of existing judgment fields from an installed asset (read-only)."""
    asset_id = _text(entry.get("asset_id"))
    version = _text(entry.get("version"))
    result: dict[str, Any] = {
        "asset_title": _text(entry.get("title")) or asset_id,
        "asset_summary": _text(entry.get("summary")),
        "judgment_id": _text(judgment_id),
        "question": "",
        "judgment": "",
        "why": "",
        "conditions": "",
        "form": "",
        "answer_kind": "",
    }
    if entry.get("protected") or entry.get("requires_decryption"):
        return result

    rel_file = _text(entry.get("file"))
    expected_a = _text(entry.get("asset_sha256") or entry.get("sha256"))
    if rel_file and expected_a:
        asset_path = (library.root / rel_file).resolve()
        if asset_path.is_file():
            try:
                opened = _native.source_open(str(asset_path), expected_a)
            except Exception:  # noqa: BLE001 — optional enrichment when CLI unavailable
                opened = {"ok": False}
            if opened.get("ok"):
                edits = (opened.get("result") or {}).get("edits") or {}
                manifest = edits.get("manifest") or {}
                payload = edits.get("payload") or {}
                result["asset_title"] = _text(manifest.get("title")) or result["asset_title"]
                result["asset_summary"] = _text(manifest.get("summary")) or result["asset_summary"]
                judgments = payload.get("judgments") if isinstance(payload.get("judgments"), list) else []
                chosen = None
                if judgment_id:
                    chosen = next((j for j in judgments if isinstance(j, dict) and j.get("id") == judgment_id), None)
                elif judgments:
                    chosen = judgments[0]
                if isinstance(chosen, dict):
                    result["judgment_id"] = _text(chosen.get("id")) or result["judgment_id"]
                    result["question"] = _text(chosen.get("focus"))
                    core = chosen.get("core_expression") or {}
                    rule = chosen.get("formation_rule") or {}
                    res_val = ((chosen.get("result") or {}).get("value") or {})
                    result["judgment"] = (
                        _text(core.get("statement"))
                        or _text(rule.get("statement"))
                        or (_text(res_val.get("value")) if res_val.get("kind") == "text" else "")
                    )
                    result["conditions"] = _text((chosen.get("scope") or {}).get("statement"))
                    result["form"] = _text(chosen.get("form"))
                    result["answer_kind"] = _text(chosen.get("answer_kind"))
                    comps = (chosen.get("method") or {}).get("components") or []
                    for comp in comps:
                        if isinstance(comp, dict) and comp.get("role") in ("basis", "判断依据"):
                            result["why"] = _text(comp.get("statement"))
                            break
                    return result

    # Fallback: read catalog + exact_selection if source-open was unavailable.
    try:
        cat = library.native_read(asset_id, version, mode="catalog")
    except Exception:  # noqa: BLE001
        cat = {"ok": False}
    if cat.get("ok"):
        rows = cat.get("catalog") or []
        chosen_id = _text(judgment_id) or (rows[0].get("judgment_id") if rows and isinstance(rows[0], dict) else "")
        if chosen_id:
            result["judgment_id"] = chosen_id
            matched_row = next((r for r in rows if isinstance(r, dict) and r.get("judgment_id") == chosen_id), None)
            if matched_row:
                result["question"] = _text(matched_row.get("focus"))
            try:
                exact = library.native_read(
                    asset_id,
                    version,
                    mode="exact_selection",
                    selection={"asset_id": asset_id, "asset_version": version, "judgment_ids": [chosen_id]},
                )
            except Exception:  # noqa: BLE001
                exact = {"ok": False}
            if exact.get("ok"):
                closure = ((exact.get("envelope") or {}).get("content") or {}).get("closure") or []
                for node in closure:
                    if isinstance(node, dict) and node.get("role") == "judgment" and (node.get("target") or {}).get("id") == chosen_id:
                        jval = node.get("value") or {}
                        result["question"] = _text(jval.get("focus")) or result["question"]
                        result["judgment"] = (
                            _text((jval.get("core_expression") or {}).get("statement"))
                            or _text((jval.get("formation_rule") or {}).get("statement"))
                        )
                        result["conditions"] = _text((jval.get("scope") or {}).get("statement"))
                        result["form"] = _text(jval.get("form"))
                        result["answer_kind"] = _text(jval.get("answer_kind"))
                        break
    return result


def _derive_structured_fields(
    feedback_text: str,
    *,
    existing: Optional[dict[str, Any]],
    language: str,
    title: Optional[str],
    question: Optional[str],
    why: Optional[str],
    conditions: Optional[str],
    form: Optional[str],
    answer_kind: Optional[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cleaned = " ".join(feedback_text.strip().split())
    zh = language.lower().startswith("zh")

    extracted_why = _text(why)
    main_clause = cleaned
    if not extracted_why:
        why_match = _WHY_SPLIT.search(cleaned)
        if why_match:
            candidate_main = cleaned[: why_match.start()].strip(" ，,;；。.")
            candidate_why = cleaned[why_match.start() :].strip(" ，,;；")
            if candidate_main and candidate_why:
                main_clause = candidate_main
                extracted_why = candidate_why

    extracted_exception: Optional[str] = None
    exc_match = _EXCEPTION_CUES.search(cleaned)
    if exc_match:
        extracted_exception = cleaned[exc_match.start() :].strip(" ，,;；")

    extracted_conditions = _text(conditions)
    if not extracted_conditions and existing and _text(existing.get("conditions")):
        extracted_conditions = _text(existing.get("conditions"))
    elif not extracted_conditions:
        cond_match = _CONDITION_SPLIT.search(cleaned)
        if cond_match:
            segment = cleaned[cond_match.start() :].split("，")[0].split(",")[0].strip()
            if 2 <= len(segment) <= 60:
                extracted_conditions = segment

    inferred_form = _text(form)
    if inferred_form not in FORM_CAPABILITY:
        if existing and _text(existing.get("form")) in FORM_CAPABILITY:
            inferred_form = _text(existing.get("form"))
        elif _RULE_CUES.search(cleaned):
            inferred_form = "rule"
        else:
            inferred_form = "conclusion"

    inferred_kind = _text(answer_kind)
    if inferred_kind not in ANSWER_KINDS:
        if existing and _text(existing.get("answer_kind")) in ANSWER_KINDS:
            inferred_kind = _text(existing.get("answer_kind"))
        elif inferred_form == "rule":
            inferred_kind = "guidance"
        else:
            inferred_kind = "preference"

    short_summary = main_clause[:48].rstrip("，,;；。")
    derived_title = (
        _text(title)
        or (existing and _text(existing.get("asset_title")))
        or (f"来自反馈的判断：{short_summary}" if zh else f"Judgment from feedback: {short_summary}")
    )
    derived_question = (
        _text(question)
        or (existing and _text(existing.get("question")))
        or (f"遇到「{short_summary[:28]}」场景时应如何处理？" if zh else f"How should we handle: {short_summary[:40]}?")
    )
    derived_judgment = main_clause or cleaned
    if not extracted_why and existing and _text(existing.get("why")):
        extracted_why = _text(existing.get("why"))

    conflicts: list[dict[str, Any]] = []
    if existing and _text(existing.get("judgment")):
        old_stmt = _text(existing.get("judgment"))
        polarity_flip = (
            bool(_POSITIVE_POLARITY.search(old_stmt)) and bool(_NEGATIVE_POLARITY.search(cleaned))
        ) or (
            bool(_NEGATIVE_POLARITY.search(old_stmt)) and bool(_POSITIVE_POLARITY.search(cleaned))
        )
        if _CONFLICT_CUES.search(cleaned) or polarity_flip:
            conflicts.append({
                "kind": "potential_conflict",
                "severity": "warning",
                "message": (
                    "该反馈可能与原版本判断方向冲突或构成改写，请核对旧版与新版差异后再确认。"
                    if zh
                    else "This feedback may contradict or reverse the existing judgment; review the diff before confirming."
                ),
            })

    if extracted_exception:
        conflicts.append({
            "kind": "exception_detected",
            "severity": "info",
            "message": (
                f"检测到例外/限定条件线索（「{extracted_exception}」），建议核对是否写入适用条件或例外条款。"
                if zh
                else f"Detected exception/caveat wording ('{extracted_exception}'); verify scope or exception limits before saving."
            ),
        })

    reasons_list = [extracted_why] if extracted_why else []
    exceptions_list: list[dict[str, Any]] = (
        [{"when": extracted_exception, "statement": extracted_exception, "then": "waive"}]
        if extracted_exception
        else []
    )
    triage_rec = (
        TRIAGE_ONE_TIME_EXCEPTION
        if extracted_exception and not _RULE_CUES.search(cleaned)
        else TRIAGE_PERSIST_KDNA
    )
    fields = {
        "title": derived_title,
        "summary": (existing and _text(existing.get("asset_summary"))) or derived_title,
        "question": derived_question,
        "focus": derived_question,
        "judgment": derived_judgment,
        "statement": derived_judgment,
        "why": extracted_why,
        "reasons": reasons_list,
        "conditions": extracted_conditions,
        "applies_when": extracted_conditions,
        "boundaries": "",
        "exceptions": exceptions_list,
        "form": inferred_form,
        "answer_kind": inferred_kind,
        "exception_hint": extracted_exception,
        "triage_recommendation": triage_rec,
        "triage_reason": (
            "该反馈包含例外情形线索，请确认是本次一次性例外还是写入长期判断。"
            if zh and triage_rec == TRIAGE_ONE_TIME_EXCEPTION
            else (
                "该反馈表达了可复用的长期标准，建议沉淀进 .kdna 资产。"
                if zh
                else (
                    "Feedback mentions an exception; decide whether this is a one-time exception or reusable standard."
                    if triage_rec == TRIAGE_ONE_TIME_EXCEPTION
                    else "Feedback captures a reusable standard worth persisting into a .kdna asset."
                )
            )
        ),
        "distillation_source": "deterministic",
    }
    return fields, conflicts


def _distill_feedback_with_llm(
    feedback_text: str,
    *,
    existing: Optional[dict[str, Any]],
    language: str,
    complete: Optional[CompleteFn],
    model: str,
    fallback_fields: dict[str, Any],
) -> dict[str, Any]:
    """Run LLM-assisted distillation when configured; fall back honestly when unavailable."""
    if complete is None or not _text(model):
        return fallback_fields
    existing_ctx = ""
    if isinstance(existing, dict) and (_text(existing.get("question")) or _text(existing.get("judgment"))):
        existing_ctx = (
            f"\nExisting judgment being revised:\n"
            f"- Title: {_text(existing.get('asset_title'))}\n"
            f"- Focus: {_text(existing.get('question'))}\n"
            f"- Statement: {_text(existing.get('judgment'))}\n"
            f"- Applies when: {_text(existing.get('conditions'))}\n"
            f"- Rationale: {_text(existing.get('why'))}\n"
        )
    user_prompt = (
        f"Language: {language}\n"
        f"User feedback:\n{feedback_text}\n"
        f"{existing_ctx}\n"
        "Distill this feedback into the JSON object."
    )
    try:
        resp = complete(
            model,
            [
                {"role": "system", "content": _FEEDBACK_DISTILL_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
        )
    except Exception:  # noqa: BLE001 — honest deterministic fallback
        return fallback_fields

    raw = _extract_json_object(getattr(resp, "text", None) or "")
    if not isinstance(raw, dict):
        return fallback_fields

    focus = _text(raw.get("focus") or raw.get("question")) or fallback_fields["focus"]
    statement = _text(raw.get("statement") or raw.get("judgment")) or fallback_fields["statement"]
    if not focus or not statement:
        return fallback_fields

    applies_when = _text(raw.get("applies_when") or raw.get("conditions")) or fallback_fields["applies_when"]
    boundaries = _text(raw.get("boundaries"))
    exceptions = _normalize_exceptions_arg(raw.get("exceptions"))
    if not exceptions and fallback_fields.get("exceptions"):
        exceptions = list(fallback_fields["exceptions"])
    reasons = _normalize_string_list(raw.get("reasons"))
    why_text = _text(raw.get("why")) or ("; ".join(reasons) if reasons else fallback_fields["why"])
    if not reasons and why_text:
        reasons = [why_text]

    form = _text(raw.get("form"))
    if form not in FORM_CAPABILITY:
        form = fallback_fields["form"]
    answer_kind = _text(raw.get("answer_kind"))
    if answer_kind not in DRAFT_ANSWER_KINDS:
        answer_kind = fallback_fields["answer_kind"]
    triage = _text(raw.get("triage_recommendation"))
    if triage not in TRIAGE_OPTIONS:
        triage = fallback_fields["triage_recommendation"]
    triage_reason = _text(raw.get("triage_reason")) or fallback_fields["triage_reason"]
    title_val = _text(raw.get("title")) or fallback_fields["title"]

    return {
        **fallback_fields,
        "title": title_val,
        "summary": (existing and _text(existing.get("asset_summary"))) or title_val,
        "question": focus,
        "focus": focus,
        "judgment": statement,
        "statement": statement,
        "why": why_text,
        "reasons": reasons,
        "conditions": applies_when,
        "applies_when": applies_when,
        "boundaries": boundaries,
        "exceptions": exceptions,
        "form": form,
        "answer_kind": answer_kind,
        "exception_hint": (exceptions[0].get("when") if exceptions else fallback_fields.get("exception_hint")),
        "triage_recommendation": triage,
        "triage_reason": triage_reason,
        "distillation_source": "llm",
    }


def _build_field_diff(
    before: Optional[dict[str, Any]],
    after: dict[str, Any],
    *,
    language: str,
) -> list[dict[str, Any]]:
    zh = language.lower().startswith("zh")
    specs = (
        ("title", "作品名称" if zh else "Title"),
        ("question", "判断问题" if zh else "Focus question"),
        ("judgment", "判断结论" if zh else "Judgment statement"),
        ("conditions", "适用范围与条件" if zh else "Scope & conditions"),
        ("why", "判断依据" if zh else "Rationale"),
        ("form", "判断形态" if zh else "Form"),
        ("answer_kind", "回答类型" if zh else "Answer kind"),
        ("version", "版本号" if zh else "Version"),
    )
    rows: list[dict[str, Any]] = []
    for field, label in specs:
        old_val = before.get(field) if isinstance(before, dict) else None
        new_val = after.get(field)
        rows.append({
            "field": field,
            "label": label,
            "before": old_val,
            "after": new_val,
            "changed": old_val != new_val,
        })
    return rows


def propose_judgment_from_feedback(
    state_dir: str | Path,
    *,
    task_id: str,
    turn_id: str,
    feedback_text: str,
    asset_id: Optional[str] = None,
    asset_version: Optional[str] = None,
    judgment_id: Optional[str] = None,
    library: Optional[KdnaLibrary] = None,
    language: str = "zh",
    title: Optional[str] = None,
    question: Optional[str] = None,
    why: Optional[str] = None,
    conditions: Optional[str] = None,
    boundaries: Optional[str] = None,
    exceptions: Optional[list[dict[str, Any]]] = None,
    reasons: Optional[list[str]] = None,
    form: Optional[str] = None,
    answer_kind: Optional[str] = None,
    existing_judgment: Optional[dict[str, Any]] = None,
    complete: Optional[CompleteFn] = None,
    model: str = "",
    handoff_to_studio: bool = False,
    studio_store: Optional[CreationStudioStore] = None,
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Build a structured KDNA draft proposal from task/turn feedback.

    K14 invariant: writes ONLY a ``draft_proposal`` record to the local state
    directory. Never writes ``.kdna`` files or modifies the KDNA library.
    """
    tid = _text(task_id)
    turn = _text(turn_id)
    feedback = _text(feedback_text)
    if not tid:
        return {"ok": False, "code": "KDNA_FEEDBACK_TASK_REQUIRED", "error": "task_id is required"}
    if not turn:
        return {"ok": False, "code": "KDNA_FEEDBACK_TURN_REQUIRED", "error": "turn_id is required"}
    if not feedback:
        return {"ok": False, "code": "KDNA_FEEDBACK_TEXT_REQUIRED", "error": "feedback_text must be non-empty"}

    lang = _text(language) or "zh"
    recorded_at = _now_iso(now)
    lib = library or KdnaLibrary()
    requested_asset_id = _text(asset_id)
    requested_version = _text(asset_version)
    requested_judgment_id = _text(judgment_id)

    mode = MODE_CREATE_NEW
    base_entry: Optional[dict[str, Any]] = None
    all_versions_for_asset: set[str] = set()
    existing_snapshot: Optional[dict[str, Any]] = None

    if requested_asset_id:
        entries = [
            row for row in lib.assets(include_disabled=True, include_hidden=True)
            if isinstance(row, dict) and row.get("asset_id") == requested_asset_id
        ]
        all_versions_for_asset = {_text(row.get("version")) for row in entries if _text(row.get("version"))}
        if requested_version:
            found = lib.entry(requested_asset_id, requested_version)
            if found.get("ok"):
                base_entry = found.get("entry")
            else:
                return {
                    "ok": False,
                    "code": "KDNA_FEEDBACK_ASSET_NOT_FOUND",
                    "error": f"asset {requested_asset_id}@{requested_version} was not found in the library",
                }
        elif entries:
            def _sort_key(item: dict[str, Any]) -> tuple[int, int, int]:
                try:
                    return _version_tuple(_text(item.get("version")))
                except Exception:  # noqa: BLE001
                    return (0, 0, 0)
            base_entry = sorted(entries, key=_sort_key, reverse=True)[0]
        else:
            return {
                "ok": False,
                "code": "KDNA_FEEDBACK_ASSET_NOT_FOUND",
                "error": f"asset {requested_asset_id} was not found in the library",
            }

        mode = MODE_REVISE_EXISTING
        if isinstance(existing_judgment, dict):
            existing_snapshot = {
                "asset_title": _text(existing_judgment.get("title")) or _text(base_entry.get("title")) or requested_asset_id,
                "asset_summary": _text(existing_judgment.get("summary")) or _text(base_entry.get("summary")),
                "judgment_id": _text(existing_judgment.get("judgment_id") or existing_judgment.get("id")) or requested_judgment_id,
                "question": _text(existing_judgment.get("question") or existing_judgment.get("focus")),
                "judgment": _text(existing_judgment.get("judgment") or existing_judgment.get("statement")),
                "why": _text(existing_judgment.get("why")),
                "conditions": _text(existing_judgment.get("conditions") or existing_judgment.get("scope")),
                "form": _text(existing_judgment.get("form")),
                "answer_kind": _text(existing_judgment.get("answer_kind")),
            }
        else:
            existing_snapshot = _extract_existing_judgment_snapshot(lib, base_entry, requested_judgment_id or None)

    derived, conflicts = _derive_structured_fields(
        feedback,
        existing=existing_snapshot,
        language=lang,
        title=title,
        question=question,
        why=why,
        conditions=conditions,
        form=form,
        answer_kind=answer_kind,
    )
    if complete is not None and _text(model):
        derived = _distill_feedback_with_llm(
            feedback,
            existing=existing_snapshot,
            language=lang,
            complete=complete,
            model=model,
            fallback_fields=derived,
        )
        # Re-apply explicit caller overrides so human-supplied fields always win.
        if _text(title):
            derived["title"] = _text(title)
        if _text(question):
            derived["question"] = _text(question)
            derived["focus"] = _text(question)
        if _text(why):
            derived["why"] = _text(why)
            if _text(why) not in derived["reasons"]:
                derived["reasons"] = [_text(why), *derived["reasons"]]
        if _text(conditions):
            derived["conditions"] = _text(conditions)
            derived["applies_when"] = _text(conditions)
        if _text(form) in FORM_CAPABILITY:
            derived["form"] = _text(form)
        if _text(answer_kind) in ANSWER_KINDS:
            derived["answer_kind"] = _text(answer_kind)

    if _text(boundaries):
        derived["boundaries"] = _text(boundaries)
    if isinstance(exceptions, list) and exceptions:
        derived["exceptions"] = _normalize_exceptions_arg(exceptions)
    if isinstance(reasons, list) and reasons:
        clean_reasons = _normalize_string_list(reasons)
        if clean_reasons:
            derived["reasons"] = clean_reasons
            if not derived.get("why"):
                derived["why"] = "; ".join(clean_reasons)

    if mode == MODE_REVISE_EXISTING and base_entry is not None:
        base_version = _text(base_entry.get("version"))
        target_version = _bump_patch_version(base_version, all_versions_for_asset)
        target_asset_id = _text(base_entry.get("asset_id"))
        target_judgment_id = (
            requested_judgment_id
            or (existing_snapshot and _text(existing_snapshot.get("judgment_id")))
            or f"feedback-{uuid.uuid4().hex[:8]}"
        )
        is_protected = bool(base_entry.get("protected") or base_entry.get("requires_decryption"))
        if is_protected:
            conflicts.append({
                "kind": "protected_asset",
                "severity": "warning",
                "message": (
                    "该资产为个人加密资产，确认修订时需在个人加密面板提供解锁凭据。"
                    if lang.lower().startswith("zh")
                    else "This asset is protected; revising it requires unlocking credentials."
                ),
            })
        before_fields: Optional[dict[str, Any]] = {
            "title": (existing_snapshot or {}).get("asset_title") or _text(base_entry.get("title")),
            "question": (existing_snapshot or {}).get("question") or "",
            "judgment": (existing_snapshot or {}).get("judgment") or "",
            "conditions": (existing_snapshot or {}).get("conditions") or "",
            "why": (existing_snapshot or {}).get("why") or "",
            "form": (existing_snapshot or {}).get("form") or "",
            "answer_kind": (existing_snapshot or {}).get("answer_kind") or "",
            "version": base_version,
        }
    else:
        base_version = None
        target_version = "1.0.0"
        target_asset_id = f"asset:work:feedback-{uuid.uuid4().hex[:10]}"
        target_judgment_id = requested_judgment_id or "judgment-1"
        is_protected = False
        before_fields = None

    draft_fields = {
        **derived,
        "version": target_version,
        "judgment_id": target_judgment_id,
    }
    diff = _build_field_diff(before_fields, draft_fields, language=lang)
    proposal_id = f"prop-{uuid.uuid4().hex[:12]}"
    proposal: dict[str, Any] = {
        "proposal_id": proposal_id,
        "status": STATUS_DRAFT_PROPOSAL,
        "mode": mode,
        "k14_requires_user_confirmation": True,
        "persisted_to_kdna": False,
        "language": lang,
        "created_at": recorded_at,
        "provenance": {
            "task_id": tid,
            "turn_id": turn,
            "recorded_at": recorded_at,
            "feedback_text": feedback,
        },
        "target": {
            "asset_id": target_asset_id,
            "base_version": base_version,
            "target_version": target_version,
            "judgment_id": target_judgment_id,
            "asset_title": draft_fields["title"],
            "protected": is_protected,
        },
        "before": before_fields,
        "draft": draft_fields,
        "diff": diff,
        "conflicts": conflicts,
    }

    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        store = _load_proposals_file(state_root)
        store["proposals"].append(proposal)
        _save_proposals_file(state_root, store)

    out: dict[str, Any] = {"ok": True, "proposal": copy.deepcopy(proposal)}
    if handoff_to_studio:
        handoff = handoff_proposal_to_studio(
            state_root,
            proposal_id,
            library=lib,
            studio_store=studio_store,
        )
        if handoff.get("ok"):
            out["proposal"] = handoff["proposal"]
            out["studio_session"] = handoff["session"]
    return out


def handoff_proposal_to_studio(
    state_dir: str | Path,
    proposal_id: str,
    *,
    library: Optional[KdnaLibrary] = None,
    studio_store: Optional[CreationStudioStore] = None,
) -> dict[str, Any]:
    """Seed a persisted Creation Studio session from a feedback draft proposal (K14-safe)."""
    pid = _text(proposal_id)
    state_root = _resolve_state_dir(state_dir)
    proposal = get_judgment_proposal(state_root, pid)
    if proposal is None:
        return {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": f"proposal {pid} not found"}

    store = studio_store or CreationStudioStore(state_root)
    lib = library or KdnaLibrary()
    draft = proposal.get("draft") or {}
    target = proposal.get("target") or {}
    provenance = proposal.get("provenance") or {}
    feedback_text = _text(provenance.get("feedback_text"))
    lang = _text(proposal.get("language")) or "zh"

    session: Optional[dict[str, Any]] = None
    if proposal.get("mode") == MODE_REVISE_EXISTING and _text(target.get("asset_id")) and not target.get("protected"):
        created = create_studio_session(
            store,
            starting_path="revise_or_derive",
            epistemic_mode="works",
            title=_text(draft.get("title")),
            summary=_text(draft.get("summary")),
            language=lang,
            opening_text=feedback_text,
            source_asset_id=_text(target.get("asset_id")),
            source_asset_version=_text(target.get("base_version")) or None,
            revision_mode="revise",
            library=lib,
        )
        if created.get("ok"):
            session = created["session"]

    if session is None:
        created = create_studio_session(
            store,
            starting_path="work_records",
            epistemic_mode="works",
            title=_text(draft.get("title")),
            summary=_text(draft.get("summary")),
            language=lang,
            opening_text=feedback_text,
            library=lib,
        )
        if not created.get("ok"):
            return created
        session = created["session"]

    if feedback_text:
        ing = ingest_material(
            store,
            session["draft_id"],
            ownership="works",
            origin="record",
            title=f"任务反馈 ({_text(provenance.get('task_id')) or pid})",
            text=feedback_text,
        )
        if ing.get("ok"):
            session = ing["session"]

    target_jid = _text(draft.get("judgment_id") or target.get("judgment_id")) or "j:1"
    focus = _text(draft.get("focus") or draft.get("question")) or _text(draft.get("title"))
    statement = _text(draft.get("statement") or draft.get("judgment")) or feedback_text
    applies_when = _text(draft.get("applies_when") or draft.get("conditions")) or _text(draft.get("summary")) or focus
    boundaries_str = _text(draft.get("boundaries"))
    exceptions_list = _normalize_exceptions_arg(draft.get("exceptions"))
    reasons_list = _normalize_string_list(draft.get("reasons"))
    if not reasons_list and _text(draft.get("why")):
        reasons_list = [_text(draft.get("why"))]
    form = _text(draft.get("form")) if _text(draft.get("form")) in ("conclusion", "rule") else "conclusion"
    ak = _text(draft.get("answer_kind")) if _text(draft.get("answer_kind")) in DRAFT_ANSWER_KINDS else (
        "guidance" if form == "rule" else "preference"
    )
    src_refs = [s["id"] for s in (session.get("sources") or []) if isinstance(s, dict) and s.get("origin") == "record"][-1:]

    existing_j = next((j for j in (session.get("judgments") or []) if j.get("id") == target_jid), None)
    if existing_j is not None:
        existing_j.update({
            "focus": focus,
            "statement": statement,
            "form": form,
            "answer_kind": ak,
            "applies_when": applies_when,
            "boundaries": boundaries_str or existing_j.get("boundaries") or "",
            "exceptions": exceptions_list or existing_j.get("exceptions") or [],
            "reasons": reasons_list or existing_j.get("reasons") or [],
            "source_refs": list(dict.fromkeys([*(existing_j.get("source_refs") or []), *src_refs])),
            "adoption": "pending",
            "origin": "feedback",
            "untouched_from_source": False,
        })
    else:
        session.setdefault("judgments", []).append({
            "id": target_jid,
            "focus": focus,
            "statement": statement,
            "form": form,
            "answer_kind": ak,
            "method": "other",
            "reasons": reasons_list,
            "applies_when": applies_when,
            "boundaries": boundaries_str,
            "exceptions": exceptions_list,
            "misuse": [],
            "source_refs": src_refs,
            "quotes": (
                [{"text": feedback_text[:600], "material_id": session["materials"][-1]["material_id"], "verified": True}]
                if feedback_text and session.get("materials")
                else []
            ),
            "quote_verified": bool(feedback_text and session.get("materials")),
            "adoption": "pending",
            "origin": "feedback",
            "untouched_from_source": False,
        })

    saved_session = store.save_session(session)

    # Record studio_draft_id on the proposal without mutating its K14 draft_proposal status.
    updated_proposal = proposal
    with _STORE_LOCK:
        prop_store = _load_proposals_file(state_root)
        for row in prop_store.get("proposals", []):
            if isinstance(row, dict) and row.get("proposal_id") == pid:
                row["studio_draft_id"] = saved_session["draft_id"]
                updated_proposal = copy.deepcopy(row)
                break
        _save_proposals_file(state_root, prop_store)

    return {"ok": True, "proposal": updated_proposal, "session": saved_session}


def list_judgment_proposals(
    state_dir: str | Path,
    *,
    status: Optional[str] = None,
    task_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        proposals = list(_load_proposals_file(state_root).get("proposals", []))
    out = []
    for row in proposals:
        if not isinstance(row, dict):
            continue
        if status and row.get("status") != status:
            continue
        if task_id and (row.get("provenance") or {}).get("task_id") != task_id:
            continue
        out.append(copy.deepcopy(row))
    out.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return out


def get_judgment_proposal(state_dir: str | Path, proposal_id: str) -> Optional[dict[str, Any]]:
    pid = _text(proposal_id)
    if not pid:
        return None
    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        for row in _load_proposals_file(state_root).get("proposals", []):
            if isinstance(row, dict) and row.get("proposal_id") == pid:
                return copy.deepcopy(row)
    return None


def discard_judgment_proposal(state_dir: str | Path, proposal_id: str, *, now: Optional[str] = None) -> dict[str, Any]:
    pid = _text(proposal_id)
    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        store = _load_proposals_file(state_root)
        for row in store.get("proposals", []):
            if isinstance(row, dict) and row.get("proposal_id") == pid:
                if row.get("status") == STATUS_CONFIRMED:
                    return {
                        "ok": False,
                        "code": "KDNA_PROPOSAL_ALREADY_CONFIRMED",
                        "error": "a confirmed proposal cannot be discarded",
                    }
                row["status"] = STATUS_DISCARDED
                row["discarded_at"] = _now_iso(now)
                _save_proposals_file(state_root, store)
                return {"ok": True, "proposal": copy.deepcopy(row)}
    return {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": f"proposal {pid} not found"}


def confirm_judgment_proposal(
    proposal_id: str,
    *,
    confirmed_by_user: bool = False,
    edited_fields: Optional[dict[str, Any]] = None,
    state_dir: Optional[str | Path] = None,
    library: Optional[KdnaLibrary] = None,
    language: Optional[str] = None,
    note: Optional[str] = None,
    now: Optional[str] = None,
    create_fn: Optional[Callable[..., dict[str, Any]]] = None,
    revise_fn: Optional[Callable[..., dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Explicitly confirm a draft proposal and persist it as a real KDNA version.

    Enforces K14: ``confirmed_by_user`` MUST be strictly ``True``. Any other value
    fails closed without modifying the proposal or writing any ``.kdna`` file.
    """
    if confirmed_by_user is not True:
        return {
            "ok": False,
            "code": "KDNA_K14_USER_CONFIRMATION_REQUIRED",
            "error": "K14 requires explicit user confirmation (confirmed_by_user=True) before writing a KDNA judgment",
        }

    pid = _text(proposal_id)
    if not pid:
        return {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": "proposal_id is required"}

    state_root = _resolve_state_dir(state_dir)
    with _STORE_LOCK:
        store = _load_proposals_file(state_root)
        proposal = next(
            (row for row in store.get("proposals", []) if isinstance(row, dict) and row.get("proposal_id") == pid),
            None,
        )
        if proposal is None:
            return {"ok": False, "code": "KDNA_PROPOSAL_NOT_FOUND", "error": f"proposal {pid} not found"}
        if proposal.get("status") != STATUS_DRAFT_PROPOSAL:
            return {
                "ok": False,
                "code": "KDNA_PROPOSAL_ALREADY_FINALIZED",
                "error": f"proposal {pid} is already {proposal.get('status')}",
                "status": proposal.get("status"),
            }
        working = copy.deepcopy(proposal)
        # Atomically claim the proposal under the store lock so concurrent
        # `/confirm` requests cannot both pass the draft check (TOCTOU guard).
        proposal["status"] = STATUS_CONFIRMING
        _save_proposals_file(state_root, store)

    def _rollback_confirming() -> None:
        with _STORE_LOCK:
            current_store = _load_proposals_file(state_root)
            changed = False
            for row in current_store.get("proposals", []):
                if isinstance(row, dict) and row.get("proposal_id") == pid and row.get("status") == STATUS_CONFIRMING:
                    row["status"] = STATUS_DRAFT_PROPOSAL
                    changed = True
                    break
            if changed:
                _save_proposals_file(state_root, current_store)

    committed = False
    try:
        edits = edited_fields if isinstance(edited_fields, dict) else {}
        draft_fields = dict(working.get("draft") or {})
        alias_map = {
            "focus": "question",
            "statement": "judgment",
            "applies_when": "conditions",
        }
        for alias_key, canonical_key in alias_map.items():
            if alias_key in edits and edits[alias_key] is not None and canonical_key not in edits:
                draft_fields[canonical_key] = _text(edits[alias_key]) if isinstance(edits[alias_key], str) else edits[alias_key]
        for key in ("title", "summary", "question", "judgment", "why", "conditions", "boundaries", "exceptions", "reasons", "form", "answer_kind", "version", "judgment_id"):
            if key in edits and edits[key] is not None:
                draft_fields[key] = _text(edits[key]) if isinstance(edits[key], str) else edits[key]

        title = _text(draft_fields.get("title"))
        question = _text(draft_fields.get("question"))
        judgment_stmt = _text(draft_fields.get("judgment"))
        form = _text(draft_fields.get("form")) or "conclusion"
        answer_kind = _text(draft_fields.get("answer_kind")) or ("guidance" if form == "rule" else "preference")
        if not title or not question or not judgment_stmt:
            return {
                "ok": False,
                "code": "KDNA_PROPOSAL_FIELDS_REQUIRED",
                "error": "title, question, and judgment must be non-empty before confirmation",
            }
        if form not in FORM_CAPABILITY:
            return {"ok": False, "code": "KDNA_AUTHORING_FORM_INVALID", "error": f"unsupported form: {form}"}
        if answer_kind not in ANSWER_KINDS:
            return {"ok": False, "code": "KDNA_AUTHORING_ANSWER_KIND_INVALID", "error": f"unsupported answer_kind: {answer_kind}"}

        lib = library or KdnaLibrary()
        lang = _text(language) or _text(working.get("language")) or "zh"
        timestamp = _now_iso(now)
        provenance = working.get("provenance") or {}
        target = working.get("target") or {}
        mode = working.get("mode")
        asset_id = _text(edits.get("asset_id")) or _text(target.get("asset_id"))
        judgment_id = _text(draft_fields.get("judgment_id")) or _text(target.get("judgment_id")) or "judgment-1"
        user_note = _text(note) or _text(edits.get("note"))
        provenance_tag = (
            f"[feedback task:{provenance.get('task_id', '')} "
            f"turn:{provenance.get('turn_id', '')} at:{provenance.get('recorded_at', '')}]"
        )
        revision_note = f"{user_note} {provenance_tag}".strip() if user_note else f"Confirmed from task feedback {provenance_tag}"

        issue: dict[str, Any] = {
            "id": judgment_id,
            "question": question,
            "judgment": judgment_stmt,
            "why": _text(draft_fields.get("why")),
            "conditions": _text(draft_fields.get("conditions")),
            "form": form,
            "answer_kind": answer_kind,
            "source": provenance_tag,
        }
        if answer_kind == "other":
            issue["answer_other"] = edits.get("answer_other") or {
                "name": "反馈待补充类别" if lang.lower().startswith("zh") else "Custom feedback judgment",
                "definition": judgment_stmt,
                "exclusion_reason": (
                    "来自任务纠偏反馈，由作者确认保留为独立类别。"
                    if lang.lower().startswith("zh")
                    else "Confirmed by the user from task feedback as a distinct category."
                ),
            }

        if mode == MODE_REVISE_EXISTING:
            base_version = _text(target.get("base_version"))
            if not base_version:
                return {"ok": False, "code": "KDNA_REVISION_BASE_VERSION_REQUIRED", "error": "base_version is missing"}
            requested_version = _text(draft_fields.get("version")) or _text(target.get("target_version"))
            try:
                normalized_target, _ = normalize_version(requested_version)
                if _version_tuple(normalized_target) <= _version_tuple(base_version):
                    return {
                        "ok": False,
                        "code": "KDNA_REVISION_VERSION_NOT_NEW",
                        "error": f"target version {normalized_target} must be greater than base_version {base_version}",
                    }
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "code": "KDNA_AUTHORING_VERSION_INVALID", "error": str(exc)}

            studio_draft = {
                "id": pid,
                "title": title,
                "summary": _text(draft_fields.get("summary")) or title,
                "relation": "mine",
                "version": normalized_target,
                "issues": [issue],
            }
            result = (revise_fn or revise_from_draft)(
                studio_draft,
                asset_id=asset_id,
                base_version=base_version,
                language=lang,
                library=lib,
                note=revision_note,
                now=timestamp,
            )
        else:
            requested_version = _text(draft_fields.get("version")) or "1.0.0"
            try:
                normalized_target, _ = normalize_version(requested_version)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "code": "KDNA_AUTHORING_VERSION_INVALID", "error": str(exc)}
            studio_draft = {
                "id": pid,
                "title": title,
                "summary": _text(draft_fields.get("summary")) or title,
                "relation": "mine",
                "version": normalized_target,
                "issues": [issue],
            }
            base_version = None
            result = (create_fn or create_from_draft)(
                studio_draft,
                language=lang,
                library=lib,
                asset_id=asset_id,
                now=timestamp,
            )

        if not isinstance(result, dict) or not result.get("ok"):
            return {
                "ok": False,
                "code": (result or {}).get("code") if isinstance(result, dict) else "KDNA_PROPOSAL_PERSIST_FAILED",
                "error": (result or {}).get("error") if isinstance(result, dict) else "failed to persist KDNA version",
                "proposal_id": pid,
                "detail": result if isinstance(result, dict) else {},
            }

        saved_version = _text(result.get("version")) or normalized_target
        saved_asset_id = _text(result.get("asset_id")) or asset_id
        entry = result.get("entry") if isinstance(result.get("entry"), dict) else {}

        with _STORE_LOCK:
            store = _load_proposals_file(state_root)
            updated_proposal = None
            for row in store.get("proposals", []):
                if isinstance(row, dict) and row.get("proposal_id") == pid:
                    row["status"] = STATUS_CONFIRMED
                    row["persisted_to_kdna"] = True
                    row["confirmed_at"] = timestamp
                    row["draft"] = {**draft_fields, "version": saved_version}
                    row["result"] = {
                        "asset_id": saved_asset_id,
                        "version": saved_version,
                        "base_version": base_version,
                        "entry": entry,
                        "note": revision_note,
                    }
                    updated_proposal = copy.deepcopy(row)
                    break
            _save_proposals_file(state_root, store)
        committed = True

        return {
            "ok": True,
            "status": STATUS_CONFIRMED,
            "proposal_id": pid,
            "mode": mode,
            "asset_id": saved_asset_id,
            "base_version": base_version,
            "version": saved_version,
            "entry": entry,
            "provenance": copy.deepcopy(provenance),
            "proposal": updated_proposal,
        }
    finally:
        if not committed:
            _rollback_confirming()


def _is_effective_attempt(attempt: Any, binding: dict[str, Any]) -> bool:
    if not isinstance(attempt, dict):
        return False
    if attempt.get("mode") != "selected":
        return False
    read = attempt.get("read")
    if isinstance(read, dict):
        status = _text(read.get("status"))
        if status and status != "ready":
            return False
    has_hash = bool(_text(attempt.get("prepared_block_sha256")) or _text(attempt.get("content_sha256")))
    if not has_hash:
        return False
    binding_read_status = _text((binding.get("read") or {}).get("status"))
    if binding_read_status and binding_read_status != "ready":
        return False
    return True


def list_tasks_using_asset(
    state_dir: str | Path,
    asset_id: str,
    asset_version: Optional[str] = None,
) -> dict[str, Any]:
    """Scan persisted task bindings for bidirectional asset -> task attribution.

    Accurately distinguishes:
    - ``exact_read_effective``: the task actually ran with a verified ``ready``
      exact-selection read of this asset version;
    - ``authorized_only``: the task carries a selection/authorization binding for
      this asset version without an effective exact-read execution attempt.
    """
    target_asset_id = _text(asset_id)
    if not target_asset_id:
        return {"ok": False, "code": "KDNA_ATTRIBUTION_ASSET_REQUIRED", "error": "asset_id is required"}
    target_version = _text(asset_version) or None

    tasks_path = _resolve_state_dir(state_dir) / "tasks.json"
    raw_tasks: list[dict[str, Any]] = []
    if tasks_path.is_file():
        try:
            loaded = json.loads(tasks_path.read_text(encoding="utf-8") or "{}")
            if isinstance(loaded, dict) and isinstance(loaded.get("tasks"), list):
                raw_tasks = [row for row in loaded["tasks"] if isinstance(row, dict)]
        except (OSError, ValueError, UnicodeDecodeError):
            raw_tasks = []

    matched: list[dict[str, Any]] = []
    for task in raw_tasks:
        # Never leak private assistant task attribution on the ordinary asset surface.
        if task.get("assistant_binding"):
            continue
        binding = task.get("judgment_binding")
        if not isinstance(binding, dict) or binding.get("mode") != "selected":
            continue
        selection = binding.get("selection") if isinstance(binding.get("selection"), dict) else {}
        asset = binding.get("asset") if isinstance(binding.get("asset"), dict) else {}
        bound_asset_id = _text(selection.get("asset_id")) or _text(asset.get("asset_id"))
        bound_version = _text(selection.get("asset_version")) or _text(asset.get("version"))
        if bound_asset_id != target_asset_id:
            continue
        if target_version is not None and bound_version != target_version:
            continue

        attempts = binding.get("attempts") if isinstance(binding.get("attempts"), list) else []
        effective_attempts = [att for att in attempts if _is_effective_attempt(att, binding)]
        failed_binding = _text(task.get("failure_kind")) == "kdna_binding_unavailable"
        is_effective = bool(effective_attempts) and not (failed_binding and not _text(task.get("result_text")))
        attribution_kind = ATTRIBUTION_EFFECTIVE if is_effective else ATTRIBUTION_AUTHORIZED_ONLY

        latest_attempt = effective_attempts[-1] if effective_attempts else (attempts[-1] if attempts else None)
        read_meta = binding.get("read") if isinstance(binding.get("read"), dict) else {}
        receipt = read_meta.get("receipt") if isinstance(read_meta.get("receipt"), dict) else {}
        hashes = binding.get("hashes") if isinstance(binding.get("hashes"), dict) else {}
        judgment_ids = [jid for jid in (selection.get("judgment_ids") or []) if isinstance(jid, str)]
        body_judgment_ids = [jid for jid in (read_meta.get("body_judgment_ids") or []) if isinstance(jid, str)]

        last_used_at = (
            _text((latest_attempt or {}).get("at"))
            or _text(task.get("finished_at"))
            or _text(task.get("started_at"))
            or _text(binding.get("created_at"))
            or _text(task.get("created_at"))
        )
        result_text = _text(task.get("result_text"))
        task_text = _text(task.get("text"))
        item = {
            "task_id": _text(task.get("task_id")),
            "text": task_text,
            "state": _text(task.get("state")) or "queued",
            "source": _text(task.get("source")) or "desktop",
            "asset_id": bound_asset_id,
            "asset_version": bound_version,
            "asset_title": _text(asset.get("title")),
            "asset_sha256": _text(asset.get("asset_sha256")) or _text(read_meta.get("asset_sha256")),
            "judgment_ids": judgment_ids,
            "body_judgment_ids": body_judgment_ids,
            "attribution_kind": attribution_kind,
            "effective": is_effective,
            "attempt_count": len(attempts),
            "effective_attempt_count": len(effective_attempts),
            "created_at": _text(task.get("created_at")),
            "started_at": _text(task.get("started_at")),
            "finished_at": _text(task.get("finished_at")),
            "last_used_at": last_used_at,
            "snapshot_id": (
                _text(((latest_attempt or {}).get("read") or {}).get("snapshot_id"))
                or _text(read_meta.get("snapshot_id"))
            ),
            "receipt_id": (
                _text(((latest_attempt or {}).get("read") or {}).get("receipt_id"))
                or _text(receipt.get("receipt_id"))
            ),
            "content_sha256": _text(hashes.get("content_sha256")),
            "prepared_block_sha256": _text(hashes.get("prepared_block_sha256")),
            "block_format": _text(hashes.get("format")) or "kdna-task-judgment/1",
            "block_bytes": hashes.get("bytes") if isinstance(hashes.get("bytes"), int) else 0,
            "result_preview": result_text[:240],
            "rerun_payload": {
                "text": task_text,
                "selection": {
                    "asset_id": bound_asset_id,
                    "asset_version": bound_version,
                    "judgment_ids": list(judgment_ids),
                },
                "baseline_task_id": _text(task.get("task_id")),
                "baseline_version": bound_version,
            },
        }
        matched.append(item)

    matched.sort(key=lambda row: (row["last_used_at"], row["created_at"], row["task_id"]), reverse=True)
    effective_tasks = [row for row in matched if row["effective"]]
    authorized_only_tasks = [row for row in matched if not row["effective"]]

    return {
        "ok": True,
        "asset_id": target_asset_id,
        "asset_version": target_version,
        "summary": {
            "total_tasks": len(matched),
            "effective_count": len(effective_tasks),
            "authorized_only_count": len(authorized_only_tasks),
            "versions": sorted({row["asset_version"] for row in matched if row["asset_version"]}),
        },
        "effective_tasks": effective_tasks,
        "authorized_only_tasks": authorized_only_tasks,
        "tasks": matched,
    }


__all__ = [
    "ATTRIBUTION_AUTHORIZED_ONLY",
    "ATTRIBUTION_EFFECTIVE",
    "MODE_CREATE_NEW",
    "MODE_REVISE_EXISTING",
    "PROPOSALS_FILENAME",
    "STATUS_CONFIRMED",
    "STATUS_DISCARDED",
    "STATUS_DRAFT_PROPOSAL",
    "TRIAGE_FIX_ONCE",
    "TRIAGE_ONE_TIME_EXCEPTION",
    "TRIAGE_OPTIONS",
    "TRIAGE_PERSIST_KDNA",
    "confirm_judgment_proposal",
    "discard_judgment_proposal",
    "get_judgment_proposal",
    "handoff_proposal_to_studio",
    "list_judgment_proposals",
    "list_tasks_using_asset",
    "propose_judgment_from_feedback",
]
