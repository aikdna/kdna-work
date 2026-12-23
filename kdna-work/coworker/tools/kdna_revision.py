"""F2c-1 — revise a real library asset through source-open/source-pack.

The source of truth for a revision is the installed asset, not a rebuilt draft:

1. resolve the exact ``(asset_id, base_version)`` entry in the library;
2. run the fixed native ``source-open`` on that file with the entry's real A
   digest, and take the complete authored ``{manifest, payload}`` edits;
3. apply the Studio draft changes to those returned edits, preserving every
   field the draft does not explicitly change and preserving judgments the
   draft does not mention;
4. run ``source-pack`` with the original asset, the same expected A, and a new
   output filename;
5. install the exact new version; the original file and index entry stay put.

No UI is wired here (F2c-2). Identical bytes are never overwritten.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import kdna_native as _native
from .kdna_authoring import (
    AuthoringError,
    _apply_replacement_limit,
    _judgment,
    _normalize_timestamp,
    _text,
    normalize_version,
)
from .kdna_library import KdnaLibrary

EDITS_NAME = "revision-edits.json"
OUTPUT_NAME = "revised.kdna"
_DECLARATION_KEYS = ("boundaries", "exceptions", "misuse")
_WITHDRAWAL_FIELD = "draft.withdrawn_judgment_ids"


class RevisionError(Exception):
    def __init__(self, code: str, message: str, *, stage: str = "revision",
                 field: Optional[str] = None, detail: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.stage = stage
        self.field = field
        self.detail = detail or {}

    def as_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.message,
                "stage": self.stage, "field": self.field, "detail": self.detail}


def _error(code: str, message: str, *, stage: str = "revision",
           field: Optional[str] = None, detail: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return RevisionError(code, message, stage=stage, field=field, detail=detail).as_dict()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _write_private(path: Path, data: dict[str, Any]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2))
    os.chmod(path, 0o600)


def _expected_a(entry: dict[str, Any]) -> str:
    value = _text(entry.get("asset_sha256") or entry.get("sha256"))
    if not value:
        return ""
    return value if value.startswith("sha256:") else f"sha256:{value}"


def _library_path(library: KdnaLibrary, entry: dict[str, Any]) -> Path:
    relative = _text(entry.get("file"))
    if not relative:
        raise RevisionError(
            "KDNA_REVISION_BASE_FILE_MISSING",
            "the library entry has no file",
            field="entry.file",
        )
    root = library.root.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise RevisionError(
            "KDNA_REVISION_BASE_OUTSIDE_LIBRARY",
            "the library entry resolves outside the library root",
            field="entry.file",
        )
    if not path.is_file():
        raise RevisionError(
            "KDNA_REVISION_BASE_FILE_MISSING",
            "the installed base file does not exist",
            field="entry.file",
            detail={"file": relative},
        )
    return path


def _open_historical_version(library: KdnaLibrary, asset_id: str, version: str) -> dict[str, Any] | None:
    indexed = library.entry(asset_id, version)
    if not indexed.get("ok"):
        return None
    entry = indexed["entry"]
    expected_a = _expected_a(entry)
    if not expected_a:
        return None
    try:
        path = _library_path(library, entry)
        opened = _native.source_open(str(path), expected_a)
    except (RevisionError, _native.KdnaNativeError, OSError):
        return None
    return (opened.get("result") or {}).get("edits") if opened.get("ok") else None


def _declaration(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("state") not in ("none", "provided"):
        raise RevisionError(
            "KDNA_REVISION_DECLARATION_INVALID",
            f"{field} must be a {{state, value}} declaration",
            field=field,
        )
    if value.get("state") == "none" and value.get("value") is not None:
        raise RevisionError(
            "KDNA_REVISION_DECLARATION_INVALID",
            f"{field} state 'none' must carry a null value",
            field=field,
        )
    return copy.deepcopy(value)


def _update_existing(
    existing: dict[str, Any],
    issue: dict[str, Any],
    *,
    language: str,
) -> tuple[dict[str, Any], bool, list[str]]:
    """Apply one draft issue to an existing judgment; preserve what is not stated."""
    judgment = copy.deepcopy(existing)
    changed = False
    notes: list[str] = []
    question = _text(issue.get("question"))
    text = _text(issue.get("judgment"))
    if not question or not text:
        raise RevisionError(
            "KDNA_REVISION_JUDGMENT_INVALID",
            "each draft issue needs a question and a judgment",
            field=f"draft.issues[{issue.get('_index', '?')}]",
        )
    if judgment.get("focus") != question:
        judgment["focus"] = question
        changed = True
    core = judgment.get("core_expression")
    if isinstance(core, dict) and core.get("kind") == "authored":
        if core.get("statement") != text:
            core["statement"] = text
            changed = True
    if judgment.get("form") == "conclusion":
        result = judgment.get("result")
        if not isinstance(result, dict):
            raise RevisionError(
                "KDNA_REVISION_RESULT_UNSUPPORTED",
                "the existing conclusion has no result to revise",
                field="source.payload.judgments.result",
            )
        value = result.get("value")
        if not isinstance(value, dict) or value.get("kind") != "text":
            raise RevisionError(
                "KDNA_REVISION_RESULT_UNSUPPORTED",
                "the existing result is not a text scalar; a Studio text edit cannot replace it",
                field="source.payload.judgments.result",
            )
        if value.get("value") != text:
            value["value"] = text
            changed = True
    elif judgment.get("form") == "rule":
        rule = judgment.get("formation_rule")
        if not isinstance(rule, dict):
            raise RevisionError(
                "KDNA_REVISION_RESULT_UNSUPPORTED",
                "the existing rule has no formation rule to revise",
                field="source.payload.judgments.formation_rule",
            )
        if rule.get("statement") != text:
            rule["statement"] = text
            changed = True
    else:
        raise RevisionError(
            "KDNA_REVISION_FORM_UNSUPPORTED",
            "the existing judgment form is not conclusion or rule",
            field="source.payload.judgments.form",
        )
    conditions = _text(issue.get("conditions"))
    scope = judgment.get("scope")
    if conditions and isinstance(scope, dict) and scope.get("statement") != conditions:
        scope["statement"] = conditions
        changed = True
    elif not conditions and isinstance(scope, dict) and _text(scope.get("statement")):
        notes.append(f"scope_preserved:{judgment.get('id')}")
    why = _text(issue.get("why"))
    method = judgment.get("method")
    term = ""
    if isinstance(method, dict):
        term = _text((method.get("method") or {}).get("term"))
        if term == "other" and why:
            for component in method.get("components") or []:
                if component.get("role") in ("basis", "判断依据") and component.get("statement") != why:
                    component["statement"] = why
                    changed = True
        elif term and term != "other" and why:
            notes.append(f"method_preserved:{term}")
    for key in _DECLARATION_KEYS:
        if key in issue:
            value = _declaration(issue[key], f"draft.issues[{issue.get('_index', '?')}].{key}")
            if judgment.get(key) != value:
                judgment[key] = value
                changed = True
    if issue.get("form") and issue["form"] != judgment.get("form"):
        notes.append(f"form_preserved:{judgment.get('form')}")
    if issue.get("answer_kind") and issue["answer_kind"] != judgment.get("answer_kind"):
        notes.append(f"answer_kind_preserved:{judgment.get('answer_kind')}")
    return judgment, changed, notes


def _prepare(draft: Any, *, asset_id: str, base_version: str, language: Any,
             choice: Any, now: Any, note: Any = None, allow_withdrawal: bool = False) -> dict[str, Any]:
    if not isinstance(draft, dict):
        raise RevisionError("KDNA_REVISION_DRAFT_INVALID", "draft must be an object", field="draft")
    lang = _text(language)
    if not lang:
        raise RevisionError("KDNA_REVISION_LANGUAGE_REQUIRED", "language must be explicit")
    if not _text(asset_id):
        raise RevisionError("KDNA_REVISION_ASSET_ID_REQUIRED", "asset_id is required")
    if not _text(base_version):
        raise RevisionError("KDNA_REVISION_BASE_VERSION_REQUIRED", "base_version is required")
    title = _text(draft.get("title"))
    if not title:
        raise RevisionError("KDNA_REVISION_TITLE_REQUIRED", "draft.title must be non-empty", field="draft.title")
    new_version, version_note = normalize_version(draft.get("version"))
    base_text = _text(base_version)
    try:
        base_tuple = tuple(int(part) for part in base_text.split("."))
        new_tuple = tuple(int(part) for part in new_version.split("."))
    except ValueError as exc:
        raise RevisionError(
            "KDNA_REVISION_BASE_VERSION_INVALID",
            "base_version must be a numeric version",
            field="base_version",
        ) from exc
    if new_tuple <= base_tuple:
        raise RevisionError(
            "KDNA_REVISION_VERSION_NOT_NEW",
            "a revision must use a greater version than the base",
            field="draft.version",
            detail={"base_version": base_text, "version": new_version},
        )
    issues = draft.get("issues")
    if not isinstance(issues, list):
        raise RevisionError("KDNA_REVISION_JUDGMENT_INVALID", "draft.issues must be an array", field="draft.issues")
    withdrawn = draft.get("withdrawn_judgment_ids", [])
    if (not isinstance(withdrawn, list) or any(not _text(jid) or jid != _text(jid) for jid in withdrawn)
            or len(withdrawn) != len(set(withdrawn))):
        raise RevisionError("KDNA_REVISION_WITHDRAWAL_INVALID", "withdrawal requires unique saved judgment ids",
                            field=_WITHDRAWAL_FIELD)
    if withdrawn and not allow_withdrawal:
        raise RevisionError("KDNA_REVISION_WITHDRAWAL_UNSUPPORTED", "this revision path cannot withdraw judgments",
                            field=_WITHDRAWAL_FIELD)
    limit_edits = draft.get("replacement_limit_edits", [])
    if (not isinstance(limit_edits, list) or any(not _text(jid) or jid != _text(jid) for jid in limit_edits)
            or len(limit_edits) != len(set(limit_edits))):
        raise RevisionError("KDNA_AUTHORING_REPLACEMENT_LIMIT_INVALID", "replacement edits require unique saved judgment ids",
                            field="draft.replacement_limit_edits")
    summary = _text(draft.get("summary"))
    timestamp = _normalize_timestamp(now)
    return {
        "draft_id": _text(draft.get("id")) or "draft",
        "title": title,
        "summary": summary,
        "version": new_version,
        "version_note": version_note,
        "issues": issues,
        "withdrawn_judgment_ids": withdrawn,
        "replacement_limit_edits": limit_edits,
        "language": lang,
        "choice": _text(choice) or _text(draft.get("choice")),
        "now": timestamp,
        "note": _text(note),
    }


def _withdrawn_records(judgment: dict[str, Any]) -> set[tuple[str, str]]:
    """Typed records physically inside a single judgment in the native payload."""
    jid = judgment["id"]
    records = {("judgment", jid), ("result", jid)}

    def add(kind: str, entries: list[dict[str, Any]]) -> None:
        records.update((kind, item["id"]) for item in entries if item and item.get("id"))

    add("contract", [judgment.get("result_contract")])
    method = judgment.get("method") or {}
    add("component", method.get("components", []))
    add("unit", method.get("units", []))
    plan = method.get("plan") or {}
    add("plan", [plan])
    add("plan_node", plan.get("nodes", []))
    policy = (judgment.get("formation_rule") or {}).get("policy") or {}
    add("policy", [policy])
    add("branch_entry", policy.get("entries", []))
    add("candidate", policy.get("candidates", []))
    for declaration, kind in [("boundaries", "boundary"), ("exceptions", "exception"), ("misuse", "misuse")]:
        entries = (judgment.get(declaration) or {}).get("value") or []
        add(kind, entries)
        if kind == "exception":
            add("boundary", [(entry.get("effect") or {}).get("replacement") for entry in entries])
    return records


def _qualified_reference(value: Any, identity: dict[str, str], removed: set[tuple[str, str]]) -> tuple[str, str] | None:
    """Find a reference local to the base that would become external on the version bump."""
    if isinstance(value, dict):
        if value.get("asset") == identity:
            target = (_text(value.get("kind")), _text(value.get("id")))
            if target in removed:
                return target
            judgment = ("judgment", _text(value.get("judgment_id")))
            if judgment in removed:
                return judgment
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        found = _qualified_reference(child, identity, removed)
        if found:
            return found
    return None


def _verified_history_anchor(
    revision: dict[str, Any], target: dict[str, Any], manifest: dict[str, Any],
    historical_version: Callable[[str], dict[str, Any] | None] | None,
) -> dict[str, str] | None:
    """Resolve an unqualified Work history reference in the version that recorded it."""
    asset_id = manifest["asset_id"]
    asset_uid = _text(manifest.get("asset_uid"))
    version = _text(revision.get("version"))
    if (historical_version is None or not asset_uid or not version or target.get("kind") != "judgment"
            or revision.get("id") != f"revision:{asset_id}:{version}"):
        return None
    try:
        origin = tuple(int(part) for part in version.split("."))
        base = tuple(int(part) for part in manifest["version"].split("."))
    except ValueError:
        return None
    if origin > base:
        return None
    authored = historical_version(version)
    if not isinstance(authored, dict):
        return None
    historical_manifest = authored.get("manifest") or {}
    historical_payload = authored.get("payload") or {}
    judgment_version = revision["judgment_version"]
    identity = {"asset_id": asset_id, "asset_version": version, "judgment_version": judgment_version}
    if (historical_manifest.get("asset_uid") != asset_uid
            or historical_manifest.get("asset_id") != asset_id or historical_manifest.get("version") != version
            or historical_manifest.get("judgment_version") != judgment_version
            or historical_payload.get("asset") != identity
            or not any(judgment.get("id") == target["id"] for judgment in historical_payload.get("judgments", []))):
        return None
    original = next((entry for entry in (historical_manifest.get("history") or {}).get("entries", [])
                     if entry.get("id") == revision["id"]), None)
    if original is None or target not in original["affected_refs"]:
        return None
    original_metadata = {key: value for key, value in original.items() if key != "affected_refs"}
    carried_metadata = {key: value for key, value in revision.items() if key != "affected_refs"}
    if original_metadata != carried_metadata:
        return None
    original_refs, current_refs = original["affected_refs"], revision["affected_refs"]
    # Earlier withdrawals may have qualified another reference in this entry.
    if len(original_refs) != len(current_refs) or any(
        current != original_ref and ("asset" in original_ref or current != {**original_ref, "asset": identity})
        for original_ref, current in zip(original_refs, current_refs)
    ):
        return None
    return identity


def _prune_withdrawal(payload: dict[str, Any], manifest: dict[str, Any],
                      existing: dict[str, dict[str, Any]], withdrawn: list[str],
                      historical_version: Callable[[str], dict[str, Any] | None] | None) -> None:
    """Remove known owned records, preserving independent declarations and old history."""
    ids = set(withdrawn)
    base_identity = payload["asset"]
    removed = set().union(*(_withdrawn_records(existing[jid]) for jid in withdrawn))

    def prune(collection: str, kind: str, should_remove) -> None:
        kept = []
        for item in payload.get(collection, []):
            if should_remove(item):
                removed.add((kind, item["id"]))
            else:
                kept.append(item)
        if collection in payload:
            payload[collection] = kept

    def condition_is_owned(item: dict[str, Any]) -> bool:
        owner = item.get("owner_ref") or {}
        return owner.get("asset") in (None, base_identity) and (owner.get("kind"), owner.get("id")) in removed

    prune("conditions", "condition", condition_is_owned)
    prune("reasons", "reason", lambda item: item.get("judgment_ref") in ids)
    prune("source_uses", "source_use", lambda item: (
        "component" if item.get("target_kind") == "method_component" else item.get("target_kind"),
        item.get("target_ref"),
    ) in removed)

    for entry in (manifest.get("history") or {}).get("entries", []):
        for target in entry.get("affected_refs", []):
            if "asset" not in target and (target.get("kind"), target.get("id")) in removed:
                anchor = _verified_history_anchor(entry, target, manifest, historical_version)
                if anchor is None:
                    raise RevisionError(
                        "KDNA_REVISION_WITHDRAWAL_HISTORY_REFERENCE",
                        "the original version of an unqualified history reference could not be verified",
                        field=_WITHDRAWAL_FIELD, detail={"history_id": entry["id"], "target": target},
                    )
                target["asset"] = anchor
    for field, document in (("payload", payload), ("manifest", {k: v for k, v in manifest.items() if k != "history"})):
        referenced = _qualified_reference(document, base_identity, removed)
        if referenced:
            raise RevisionError(
                "KDNA_REVISION_WITHDRAWAL_REFERENCED", "a retained record refers to the withdrawn judgment or its records",
                field=_WITHDRAWAL_FIELD, detail={"source": field, "target": {"kind": referenced[0], "id": referenced[1]}},
            )


def _merge_edits(edits: dict[str, Any], prepared: dict[str, Any],
                 *, asset_id: str, base_version: str,
                 allow_material_exceptions: bool = False,
                 historical_version: Callable[[str], dict[str, Any] | None] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    if set(edits) != {"manifest", "payload"} or not isinstance(edits.get("manifest"), dict) \
            or not isinstance(edits.get("payload"), dict):
        raise RevisionError("KDNA_REVISION_EDITS_INVALID",
                            "source-open edits must contain exactly manifest and payload",
                            field="source.edits")
    manifest = copy.deepcopy(edits["manifest"])
    payload = copy.deepcopy(edits["payload"])
    if _text(manifest.get("asset_id")) != _text(asset_id):
        raise RevisionError("KDNA_REVISION_SOURCE_ID_MISMATCH",
                            "the source asset id does not match the library entry",
                            field="manifest.asset_id")
    if _text(manifest.get("version")) != _text(base_version):
        raise RevisionError("KDNA_REVISION_SOURCE_VERSION_MISMATCH",
                            "the source asset version does not match the library entry",
                            field="manifest.version")
    original_judgments = payload.get("judgments")
    if not isinstance(original_judgments, list):
        raise RevisionError("KDNA_REVISION_EDITS_INVALID",
                            "source payload.judgments must be an array",
                            field="payload.judgments")
    existing: dict[str, dict[str, Any]] = {}
    for judgment in original_judgments:
        jid = _text(judgment.get("id")) if isinstance(judgment, dict) else ""
        if not jid or jid in existing:
            raise RevisionError("KDNA_REVISION_EDITS_INVALID",
                                "source judgments must have unique ids",
                                field="payload.judgments")
        existing[jid] = judgment
    withdrawn = prepared["withdrawn_judgment_ids"]
    withdrawn_set = set(withdrawn)
    if missing := [jid for jid in withdrawn if jid not in existing]:
        raise RevisionError("KDNA_REVISION_WITHDRAWAL_UNKNOWN", "withdrawal ids must belong to the exact base version",
                            field=_WITHDRAWAL_FIELD, detail={"judgment_ids": missing})
    original_order = payload.get("reading_order")
    if not isinstance(original_order, list):
        original_order = list(existing)
    original_order = [jid for jid in original_order if jid in existing]
    for jid in existing:
        if jid not in original_order:
            original_order.append(jid)

    draft_ids: list[str] = []
    seen: set[str] = set()
    changed_ids: list[str] = []
    added_ids: list[str] = []
    notes: list[str] = []
    issue_by_id: dict[str, dict[str, Any]] = {}
    for index, issue in enumerate(prepared["issues"]):
        if not isinstance(issue, dict):
            raise RevisionError("KDNA_REVISION_JUDGMENT_INVALID",
                                "each draft issue must be an object",
                                field=f"draft.issues[{index}]")
        jid = _text(issue.get("id")) or f"new:{index + 1}"
        if jid in seen:
            raise RevisionError("KDNA_REVISION_JUDGMENT_ID_DUPLICATE",
                                "draft issue ids must be unique",
                                field=f"draft.issues[{index}].id",
                                detail={"id": jid})
        if not _text(issue.get("id")):
            suffix = index + 1
            while jid in existing or jid in seen:
                suffix += 1
                jid = f"new:{suffix}"
        seen.add(jid)
        if jid in withdrawn_set:
            continue
        draft_ids.append(jid)
        issue_by_id[jid] = {**issue, "id": jid, "_index": index}
    limit_edits = set(prepared["replacement_limit_edits"])
    if limit_edits and (not allow_material_exceptions or any(
        jid not in existing or "replacement_limit" not in issue_by_id.get(jid, {}) for jid in limit_edits
    )):
        raise RevisionError(
            "KDNA_AUTHORING_REPLACEMENT_LIMIT_INVALID", "an amendment must name a saved judgment and its replacement",
            field="draft.replacement_limit_edits",
        )
    final: list[dict[str, Any]] = []
    for jid in draft_ids:
        issue = issue_by_id[jid]
        if jid in existing:
            judgment, changed, local_notes = _update_existing(existing[jid], issue,
                                                              language=prepared["language"])
            notes.extend(local_notes)
        else:
            judgment, _form = _judgment(
                issue,
                index=issue.get("_index", 0),
                language=prepared["language"],
                choice=prepared["choice"],
                draft_summary=prepared["summary"],
                title=prepared["title"],
                actor_ids=[],
            )
            added_ids.append(jid)
            changed = True
        if allow_material_exceptions and _apply_replacement_limit(
            payload, judgment, issue, index=issue["_index"], amending=jid in limit_edits,
        ):
            changed = True
        if changed:
            changed_ids.append(jid)
        final.append(judgment)
    preserved_ids = [jid for jid in original_order if jid not in seen and jid not in withdrawn_set]
    for jid in preserved_ids:
        final.append(copy.deepcopy(existing[jid]))
    final_order = draft_ids + preserved_ids
    if not final and withdrawn:
        raise RevisionError("KDNA_REVISION_WITHDRAWAL_EMPTY", "a new KDNA version needs at least one judgment",
                            field=_WITHDRAWAL_FIELD)

    forms = [j.get("form") for j in final]
    if forms and all(form == "conclusion" for form in forms):
        capability = "asserted_answers"
    elif forms and all(form == "rule" for form in forms):
        capability = "result_forming_rules"
    elif forms:
        capability = "mixed"
    else:
        capability = payload.get("asset_capability") or "asserted_answers"
    asset = payload.get("asset")
    if not isinstance(asset, dict):
        raise RevisionError("KDNA_REVISION_EDITS_INVALID", "payload.asset must be an object",
                            field="payload.asset")
    payload["judgments"] = final
    payload["reading_order"] = final_order
    payload["asset_capability"] = capability
    base_identity = dict(asset)
    if withdrawn:
        _prune_withdrawal(payload, manifest, existing, withdrawn, historical_version)
    asset["asset_version"] = prepared["version"]
    asset["judgment_version"] = prepared["version"]
    declarations = payload.get("declarations")
    if isinstance(declarations, dict):
        highest = declarations.get("highest_question")
        if isinstance(highest, dict) and highest.get("state") == "provided":
            value = _text(final[0].get("focus")) if final else ""
            if value:
                highest["value"] = value
    title_changed = _text(prepared["title"]) != _text(manifest.get("title"))
    summary_changed = bool(prepared["summary"]) and prepared["summary"] != _text(manifest.get("summary"))
    if prepared["summary"]:
        payload["scope"] = {**(payload.get("scope") or {}), "statement": prepared["summary"]}
        manifest["summary"] = prepared["summary"]
    content_changed = bool(changed_ids or withdrawn) or title_changed or summary_changed
    manifest["title"] = prepared["title"]
    manifest["version"] = prepared["version"]
    manifest["judgment_version"] = prepared["version"]
    manifest["updated_at"] = prepared["now"]
    history = manifest.get("history")
    if not isinstance(history, dict):
        history = {"coverage": "complete", "statement": "Initial authored asset.", "entries": []}
        manifest["history"] = history
    entries = history.get("entries")
    if not isinstance(entries, list):
        entries = []
        history["entries"] = entries
    affected = [{"kind": "judgment", "id": jid} for jid in changed_ids]
    affected.extend({"kind": "judgment", "id": jid, "asset": base_identity} for jid in withdrawn)
    if not affected:
        affected = [{"kind": "asset", "id": manifest["asset_uid"]}]
    revision_id = f"revision:{asset_id}:{prepared['version']}"
    summary = prepared["note"] or f"Revision from Work Studio draft {prepared['draft_id']}."
    if withdrawn:
        joined = ", ".join(withdrawn)
        withdrawal = (f"已从新版本撤回判断 {joined}。" if prepared["language"].lower().startswith("zh")
                      else f"Withdrew judgments {joined} from the new version.")
        summary = f"{prepared['note']}\n{withdrawal}" if prepared["note"] else withdrawal
    entries.append({
        "id": revision_id,
        "version": prepared["version"],
        "judgment_version": prepared["version"],
        "at": prepared["now"],
        "summary": summary,
        "affected_refs": affected,
        "actor_refs": [],
    })
    notes.extend([
        f"revision:{base_version}->{prepared['version']}",
        f"changed_judgments:{','.join(changed_ids) or '-'}",
        f"added_judgments:{','.join(added_ids) or '-'}",
        f"preserved_judgments:{','.join(preserved_ids) or '-'}",
        "source_note:issue.source is free text and is not mapped to structured KDNA sources",
        f"history:appended:{revision_id}",
    ])
    if withdrawn:
        notes.append(f"withdrawn_judgments:{','.join(withdrawn)}")
    if prepared["version_note"]:
        notes.append(prepared["version_note"])
    mapping = {
        "draft_id": prepared["draft_id"],
        "asset_id": asset_id,
        "base_version": base_version,
        "version": prepared["version"],
        "changed_judgment_ids": changed_ids,
        "added_judgment_ids": added_ids,
        "preserved_judgment_ids": preserved_ids,
        "withdrawn_judgment_ids": withdrawn,
        "asset_capability": capability,
        "content_changed": content_changed,
        "notes": notes,
    }
    return {"manifest": manifest, "payload": payload}, mapping


def _observation(opened: dict[str, Any]) -> dict[str, Any]:
    result = opened.get("result") or {}
    observation = result.get("observation") or {}
    return {
        "status": opened.get("status"),
        "contract": observation.get("contract"),
        "capture_id": observation.get("capture_id"),
        "input_profile": observation.get("input_profile"),
        "tuple": observation.get("tuple"),
        "digests": observation.get("digests"),
        "inventory": observation.get("inventory"),
        "proof": observation.get("proof"),
        "states": result.get("states"),
        "action_authorized": result.get("action_authorized"),
    }


def _pack_evidence(packed: dict[str, Any]) -> dict[str, Any]:
    result = packed.get("result") or {}
    evidence = result.get("evidence") or {}
    return {
        "status": packed.get("status"),
        "contract": evidence.get("contract"),
        "source_A": evidence.get("source_A"),
        "source_profile": evidence.get("source_profile"),
        "output_profile": evidence.get("output_profile"),
        "output": evidence.get("output"),
        "E_profile": evidence.get("E_profile"),
        "payload_source": evidence.get("payload_source"),
        "payload_digest": evidence.get("payload_digest"),
        "member_actions": evidence.get("member_actions"),
        "affected_by_change": result.get("affected_by_change"),
        "proof": evidence.get("proof"),
        "output_delivery": evidence.get("output_delivery"),
        "states": result.get("states"),
        "action_authorized": result.get("action_authorized"),
        "creation_accepted": result.get("creation_accepted"),
        "adoption": result.get("adoption"),
    }


def revise_from_draft(
    draft: dict[str, Any],
    *,
    asset_id: str,
    base_version: str,
    language: Optional[str],
    library: Optional[KdnaLibrary] = None,
    choice: Optional[str] = None,
    note: Optional[str] = None,
    now: Optional[str] = None,
    work_dir: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Revise one installed library asset into a new version through the fixed CLI."""
    try:
        prepared = _prepare(draft, asset_id=asset_id, base_version=base_version,
                            language=language, choice=choice, now=now, note=note, allow_withdrawal=True)
    except RevisionError as exc:
        return exc.as_dict()
    except AuthoringError as exc:
        return exc.as_dict()

    lib = library or KdnaLibrary()
    base = lib.entry(asset_id, base_version)
    if not base.get("ok"):
        return _error("KDNA_REVISION_BASE_NOT_FOUND",
                      "the base asset/version is not in the library",
                      field="base_version", detail={"library": base})
    entry = base["entry"]
    expected_a = _expected_a(entry)
    if not expected_a:
        return _error("KDNA_REVISION_EXPECTED_A_MISSING",
                      "the library entry has no asset_sha256 to bind the source",
                      field="expected_a")
    try:
        asset_path = _library_path(lib, entry)
    except RevisionError as exc:
        return exc.as_dict()
    source_size = asset_path.stat().st_size
    source_sha = _sha256(asset_path)
    if f"sha256:{source_sha}" != expected_a:
        return _error("KDNA_REVISION_EXPECTED_A_MISMATCH",
                      "the installed file does not match the entry's expected A",
                      field="expected_a",
                      detail={"expected": expected_a, "actual": f"sha256:{source_sha}"})

    opened = _native.source_open(str(asset_path), expected_a)
    if not opened.get("ok"):
        return _error("KDNA_REVISION_SOURCE_OPEN_FAILED",
                      "source-open rejected the installed asset",
                      stage="source-open",
                      detail={"source_open": opened})
    opened_result = opened.get("result") or {}
    edits = opened_result.get("edits")
    if not isinstance(edits, dict):
        return _error("KDNA_REVISION_EDITS_INVALID",
                      "source-open returned no edits object",
                      stage="source-open")
    historical_versions: dict[str, dict[str, Any] | None] = {base_version: edits}

    def historical_version(version: str) -> dict[str, Any] | None:
        if version not in historical_versions:
            historical_versions[version] = _open_historical_version(lib, asset_id, version)
        return historical_versions[version]

    try:
        authored, mapping = _merge_edits(edits, prepared,
                                        asset_id=asset_id, base_version=base_version,
                                        allow_material_exceptions=True, historical_version=historical_version)
    except RevisionError as exc:
        return exc.as_dict()
    except AuthoringError as exc:
        return exc.as_dict()
    if not mapping.get("content_changed"):
        return _error(
            "KDNA_REVISION_NO_CHANGES",
            "the draft has no effective title, summary, judgment, or declaration changes",
            stage="revision",
            detail={"mapping": mapping},
        )

    temp_context: Optional[tempfile.TemporaryDirectory[str]] = None
    try:
        if work_dir is None:
            temp_context = tempfile.TemporaryDirectory(prefix="kdna-work-revision-")
            base_dir = Path(temp_context.name)
            retained = False
        else:
            base_dir = Path(work_dir).expanduser()
            base_dir.mkdir(parents=True, exist_ok=True)
            retained = True
        edits_path = base_dir / EDITS_NAME
        output_path = base_dir / OUTPUT_NAME
        if output_path.exists():
            return _error("KDNA_REVISION_OUTPUT_EXISTS",
                          "the revision output already exists; never overwrite",
                          stage="source-pack", field="output",
                          detail={"name": OUTPUT_NAME})
        try:
            _write_private(edits_path, authored)
            packed = _native.source_pack(str(asset_path), str(edits_path),
                                         expected_a, str(output_path))
        except _native.KdnaNativeError as exc:
            _unlink(output_path)
            return _error("KDNA_REVISION_SOURCE_PACK_FAILED",
                          "source-pack could not run", stage="source-pack",
                          detail={"source_pack": exc.as_dict(), "mapping": mapping})
        except Exception as exc:  # noqa: BLE001 - a write/launch failure is a pack failure
            _unlink(output_path)
            return _error("KDNA_REVISION_SOURCE_PACK_FAILED",
                          "source-pack failed before producing an asset",
                          stage="source-pack",
                          detail={"error": str(exc), "mapping": mapping})
        if not packed.get("ok"):
            _unlink(output_path)
            rejected = packed.get("result") or {}
            if (mapping["withdrawn_judgment_ids"] and rejected.get("status") == "core_rejected"
                    and rejected.get("stage") == "output" and (rejected.get("core") or {}).get("reason") == "READ_CORE_INVALID"):
                return _error("KDNA_REVISION_WITHDRAWAL_REFERENCED", "retained content could not be validated after withdrawal",
                              stage="source-pack", field=_WITHDRAWAL_FIELD,
                              detail={"diagnostics": rejected["core"].get("diagnostics", [])})
            return _error("KDNA_REVISION_SOURCE_PACK_FAILED",
                          "source-pack rejected the edits", stage="source-pack",
                          detail={"source_pack": packed, "mapping": mapping})
        if not output_path.is_file():
            _unlink(output_path)
            return _error("KDNA_REVISION_SOURCE_PACK_FAILED",
                          "source-pack reported success without an output file",
                          stage="source-pack", detail={"source_pack": packed})
        digest = _sha256(output_path)
        result = packed.get("result") or {}
        output = result.get("output") if isinstance(result, dict) else {}
        evidence = result.get("evidence") if isinstance(result, dict) else {}
        expected_output = output.get("sha256") if isinstance(output, dict) else None
        if expected_output and expected_output != digest:
            _unlink(output_path)
            return _error("KDNA_REVISION_OUTPUT_MISMATCH",
                          "the packed file does not match the source-pack digest",
                          stage="source-pack",
                          detail={"expected": expected_output, "actual": digest})
        evidence_output = evidence.get("output") if isinstance(evidence, dict) else {}
        expected_a_out = evidence_output.get("A") if isinstance(evidence_output, dict) else None
        if expected_a_out and expected_a_out != f"sha256:{digest}":
            _unlink(output_path)
            return _error("KDNA_REVISION_OUTPUT_MISMATCH",
                          "the packed file does not match the source-pack evidence A",
                          stage="source-pack",
                          detail={"expected": expected_a_out, "actual": f"sha256:{digest}"})
        source_a = evidence.get("source_A") if isinstance(evidence, dict) else None
        if source_a and source_a != expected_a:
            _unlink(output_path)
            return _error("KDNA_REVISION_OUTPUT_MISMATCH",
                          "the source-pack evidence does not bind the expected source A",
                          stage="source-pack",
                          detail={"expected": expected_a, "source_A": source_a})

        try:
            installed = lib.install(str(output_path), source="work-revision", validator="native")
        except Exception as exc:  # noqa: BLE001 - any install exception is a failure
            _unlink(output_path)
            return _error("KDNA_REVISION_INSTALL_FAILED",
                          "the revised asset could not be installed",
                          stage="install",
                          detail={"error": str(exc),
                                  "source_pack": _pack_evidence(packed),
                                  "mapping": mapping})
        if not installed.get("ok"):
            _unlink(output_path)
            return _error("KDNA_REVISION_INSTALL_FAILED",
                          "the library rejected the revised asset",
                          stage="install",
                          detail={"install": installed,
                                  "source_pack": _pack_evidence(packed),
                                  "mapping": mapping})
        installed_entry = installed.get("entry") or {}
        expected_asset = f"sha256:{digest}"
        if (installed_entry.get("asset_id") != asset_id
                or installed_entry.get("version") != prepared["version"]
                or installed_entry.get("asset_sha256") != expected_asset):
            _unlink(output_path)
            try:
                rollback = lib.uninstall(asset_id, version=prepared["version"])
            except Exception as exc:  # noqa: BLE001 - surfaced below
                rollback = {"ok": False, "error": str(exc)}
            detail = {"entry": installed_entry, "expected_sha256": expected_asset,
                      "rollback": rollback, "mapping": mapping}
            if not rollback.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_REVISION_INSTALL_PARTIAL",
                    "error": "the library entry mismatched and could not be rolled back",
                    "stage": "install",
                    "installed_partial": True,
                    "entry": installed_entry,
                    "rollback": rollback,
                    "detail": detail,
                }
            return {
                "ok": False,
                "code": "KDNA_REVISION_INSTALL_MISMATCH",
                "error": "the library entry did not match the revised file; rolled back",
                "stage": "install",
                "installed_partial": False,
                "rollback": rollback,
                "detail": detail,
            }

        original_after = _sha256(asset_path)
        if original_after != source_sha:
            _unlink(output_path)
            try:
                rollback = lib.uninstall(asset_id, version=prepared["version"])
            except Exception as exc:  # noqa: BLE001 - surfaced below
                rollback = {"ok": False, "error": str(exc)}
            detail = {
                "entry": installed_entry,
                "original_before": f"sha256:{source_sha}",
                "original_after": f"sha256:{original_after}",
                "rollback": rollback,
                "mapping": mapping,
            }
            if not rollback.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_REVISION_INSTALL_PARTIAL",
                    "error": "the original changed after install and the new version could not be rolled back",
                    "stage": "post-check",
                    "installed_partial": True,
                    "entry": installed_entry,
                    "rollback": rollback,
                    "detail": detail,
                }
            return {
                "ok": False,
                "code": "KDNA_REVISION_ORIGINAL_CHANGED",
                "error": "the original asset changed during the revision; the new version was rolled back",
                "stage": "post-check",
                "installed_partial": False,
                "rollback": rollback,
                "detail": detail,
            }
        if not isinstance(result, dict):
            result = {}
        bytes_out = output.get("bytes") if isinstance(output, dict) else None
        return {
            "ok": True,
            "asset_id": asset_id,
            "base_version": base_version,
            "version": prepared["version"],
            "entry": installed_entry,
            "library_root": str(lib.root),
            "file": installed_entry.get("file"),
            "original": {
                "file": entry.get("file"),
                "sha256": expected_a,
                "bytes": source_size,
            },
            "source_open": _observation(opened),
            "created": {
                "status": packed.get("status"),
                "bytes": bytes_out if bytes_out is not None else output_path.stat().st_size,
                "sha256": digest,
                "retained": retained,
                **({"work_file": str(output_path)} if retained else {}),
            },
            "source_pack": _pack_evidence(packed),
            "mapping": mapping,
        }
    finally:
        if temp_context is not None:
            temp_context.cleanup()
